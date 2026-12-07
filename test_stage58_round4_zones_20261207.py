"""Stage58 / round 4: OB, Breaker, MB, BPR, Imbalance, CRT, Quasimodo."""
import random, datetime as dt
import config as cfg
from analysis import Candle
import zone_reaction_confirmation as zrc
import order_block as ob
import imbalance as im
import bpr
import crt_candle_range as crt
import quasimodo_engine as qm


def c(i, o, h, l, cl):
    return Candle(dt=f"2026-09-18T0{i}:00:00", open=o, high=h, low=l, close=cl)


RECOVERY = [c(0,10,10.3,9.8,10.1), c(1,10.1,10.4,9.9,10.2), c(2,10.2,10.5,10.0,10.3),
            c(3,10.25,10.28,9.92,9.96), c(4,9.95,10.20,9.94,10.14)]


def test_recovery_closure_reachable_without_persisted_touch():
    r = zrc.confirm_zone_reaction(RECOVERY, 9.9, 10.0, 1, created_dt=RECOVERY[2].dt,
                                  sweep_lookback=1, reclaim_buffer_atr=0)
    assert r.confirmed and r.path == "RECOVERY_CLOSURE" and r.touch_dt == RECOVERY[3].dt


def test_stateless_touch_flag_restores_old_behaviour(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE58_ZONE_REACTION_STATELESS_TOUCH", False, raising=False)
    r = zrc.confirm_zone_reaction(RECOVERY, 9.9, 10.0, 1, created_dt=RECOVERY[2].dt,
                                  sweep_lookback=1, reclaim_buffer_atr=0)
    assert not r.confirmed


def test_touch_window_never_reaches_before_created():
    r = zrc.confirm_zone_reaction(RECOVERY, 9.9, 10.0, 1, created_dt=RECOVERY[3].dt,
                                  sweep_lookback=1, reclaim_buffer_atr=0)
    assert not r.confirmed


def _h(start, n, minutes, price=1.10):
    t0 = dt.datetime.fromisoformat(start)
    return [Candle((t0 + dt.timedelta(minutes=minutes*i)).strftime("%Y-%m-%dT%H:%M:%S"),
                   price, price+.0005, price-.0005, price) for i in range(n)]


def test_order_block_h4_retest_clock_starts_at_impulse_close():
    block = ob.OrderBlock("id", "EUR/USD", "H4", "LONG", 1.099, 1.1, 1.101,
                          "2026-10-07T08:00:00", 80)
    h1 = _h("2026-10-06T15:00:00", 20, 60)          # last H1 opens 10:00, inside 08-12 H4
    h4 = _h("2026-10-03T08:00:00", 20, 240)
    m15 = _h("2026-10-07T06:00:00", 20, 15)
    assert ob.confirm_retest(block, h1, h4, m15, {}) is None
    assert block.age == 0 and block.last_h1_dt == ""


def _zone():
    return im.FvgZone("z", "EUR/USD", "H1", "LONG", 1.0990, 1.1000, "2026-10-07T00:00:00",
                      80, 76, [], 0.0, raw_quality=80, gap_atr=.3, impulse_atr=1.2)


def test_imbalance_quality_does_not_ratchet(monkeypatch):
    monkeypatch.setattr(cfg, "DISPLACEMENT_ENABLED", False, raising=False)
    monkeypatch.setattr(im, "_bias", lambda tf, bars: 1)
    monkeypatch.setattr(im.ohlc_movement, "combine", lambda *a, **k: {"available": True, "score": 75})
    bars = _h("2026-10-06T00:00:00", 30, 60)
    cm = {tf: bars for tf in ("W1", "D1", "H4", "H1", "M15", "M5")}
    z = _zone()
    assert im.validate_zone(z, cm, {})
    q1 = z.quality
    for _ in range(5):
        im.validate_zone(z, cm, {})
    assert z.quality == q1 and z.raw_quality == z.base_raw_quality + (q1 - z.base_quality)


def test_imbalance_stale_pending_reaction_expires():
    bars = [Candle((dt.datetime(2026,10,7)+dt.timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%S"),
                   1.105, 1.1055, 1.1045, 1.105) for i in range(1, 30)]
    z = _zone()
    z.reaction_dt = bars[-8].dt; z.reaction_path = "SWEEP_RECLAIM"; z.last_seen_dt = bars[-2].dt
    assert im._update_zone(z, bars) == ""
    assert z.reaction_dt == "" and not z.retest_sent


def test_bpr_zone_expires_after_lifetime():
    bars = _h("2026-10-01T00:00:00", 80, 60, 1.2)
    z = bpr.BPRZone("b", "EUR/USD", "H1", 1.1, 1.101, bars[5].dt, "", "", .2, expected_side="LONG")
    assert bpr._reaction(z, bars, {}) is None
    assert z.invalid and z.status == "ЗОНА УСТАРЕЛА"


def test_bpr_context_does_not_vote_against_zone_role(monkeypatch):
    bars = _h("2026-10-01T00:00:00", 30, 60, 1.1)
    last = bars[-1]
    bars[-1] = Candle(last.dt, 1.0995, 1.1030, 1.0990, 1.1025)   # touches, closes above, bullish
    zone = bpr.BPRZone("b", "EUR/USD", "H1", 1.0995, 1.1005, bars[-5].dt, "", "", .2, expected_side="SHORT")
    monkeypatch.setattr(bpr, "_newest_bpr", lambda *a, **k: zone)
    monkeypatch.setattr(cfg, "BPR_TIMEFRAMES", ("H1",), raising=False)
    ctx = bpr.analyze_symbol("EUR/USD", {"H1": bars}, 1)
    assert ctx is not None and ctx.alignment == 0
    zone.expected_side = "LONG"
    assert bpr.analyze_symbol("EUR/USD", {"H1": bars}, 1).alignment == 1


def test_crt_sweep_bar_touching_target_is_rejected():
    ref = Candle("r", 1.1000, 1.1100, 1.1000, 1.1050)
    sweep = Candle("s", 1.1020, 1.1102, 1.0990, 1.1040)      # LONG sweep that also tags ref.high
    h1 = [Candle(str(i), 1.104, 1.105, 1.103, 1.1045) for i in range(10)]
    h1[5] = sweep
    assert crt._invalid_crt_path(h1, 5, 6, "LONG", ref, sweep, .001) == "target_touched_by_sweep_bar"


def _walk(seed=3, n=2400):
    rnd = random.Random(seed); t = dt.datetime(2026, 6, 1); p = 1.1; out = []; drift = 0; left = 0
    while len(out) < n:
        if left <= 0:
            drift = rnd.choice([-1, 0, 0, 1]) * .0009 * rnd.uniform(.05, .35); left = rnd.randint(10, 60)
        left -= 1; o = p; cl = o + drift + rnd.gauss(0, .0009)
        out.append(Candle(t.strftime("%Y-%m-%dT%H:%M:%S"), o, max(o, cl)+abs(rnd.gauss(0, .0005)),
                          min(o, cl)-abs(rnd.gauss(0, .0005)), cl))
        p = cl; t += dt.timedelta(hours=1)
    return out


def test_quasimodo_head_is_extreme_until_break():
    bars_all = _walk(); seen = set(); checked = 0
    for k in range(100, len(bars_all), 2):
        bars = bars_all[:k+1][-100:]
        z = qm._newest_setup("EUR/USD", "H1", bars)
        if not z or z.setup_id in seen:
            continue
        seen.add(z.setup_id); checked += 1
        ci = next(i for i, x in enumerate(bars) if x.dt == z.created_dt)
        bi = next(i for i, x in enumerate(bars) if x.dt == z.break_dt)
        between = bars[ci+1:bi]
        assert not any((x.high > z.extreme) if z.side < 0 else (x.low < z.extreme) for x in between)
    assert checked >= 5
