"""Stage64 — раунд 10: movement_progress и trade_lifecycle (07.12.2026)."""
import datetime as dt
import random
from datetime import timezone
from types import SimpleNamespace

import pytest

import config as cfg
import movement_progress as mp
import signal_navigator as N
import trade_lifecycle as TL
from analysis import Candle, Swing


def _bars(rows, start="2026-06-01T00:00:00", minutes=60):
    t = dt.datetime.fromisoformat(start)
    out = []
    for o, h, l, c in rows:
        out.append(Candle(t.strftime("%Y-%m-%dT%H:%M:%S"), o, h, l, c))
        t += dt.timedelta(minutes=minutes)
    return out


# ---------------------------------------------------------------- level_taken

def test_level_exceeded_later_is_taken():
    bars = _bars([(1.0, 1.10, 0.99, 1.05), (1.05, 1.06, 1.00, 1.01), (1.01, 1.12, 1.0, 1.02)], minutes=240)
    assert mp.level_taken({}, "H4", bars, Swing(0, 1.10, "high"), 1)
    assert not mp.level_taken({}, "H4", bars, Swing(2, 1.12, "high"), 1)


def test_equal_high_is_not_taken():
    bars = _bars([(1.0, 1.10, 0.99, 1.05), (1.05, 1.10, 1.00, 1.01)], minutes=240)
    assert not mp.level_taken({}, "H4", bars, Swing(0, 1.10, "high"), 1)


def test_newer_h1_after_last_h4_close_counts():
    h4 = _bars([(1.0, 1.10, 0.99, 1.05)], minutes=240)
    # H1 inside the H4 swing bar must not count; the bar after its close does.
    h1_inside = _bars([(1.0, 1.10, 1.0, 1.0)], minutes=60)
    h1_after = _bars([(1.0, 1.101, 1.0, 1.0)], start="2026-06-01T04:00:00")
    assert not mp.level_taken({"H1": h1_inside}, "H4", h4, Swing(0, 1.10, "high"), 1)
    assert mp.level_taken({"H1": h1_after}, "H4", h4, Swing(0, 1.10, "high"), 1)


def test_short_side_mirror():
    bars = _bars([(1.0, 1.01, 0.90, 0.95), (0.95, 0.99, 0.89, 0.97)], minutes=240)
    assert mp.level_taken({}, "H4", bars, Swing(0, 0.90, "low"), -1)


def test_unknown_index_never_drops_level():
    assert not mp.level_taken({}, "H4", [], SimpleNamespace(price=1.0, kind="high"), 1)


# ------------------------------------------------------- replay: TR targets

def _m15(seed, days=70):
    rnd = random.Random(seed); t = dt.datetime(2026, 3, 2); p = 1.10; out = []; drift = 0; left = 0
    while len(out) < days * 96:
        if t.weekday() >= 5:
            t += dt.timedelta(minutes=15); continue
        if left <= 0:
            drift = rnd.choice([-1, 0, 0, 1]) * .00025 * rnd.uniform(.05, .5); left = rnd.randint(20, 300)
        left -= 1; o = p; c = o + drift + rnd.gauss(0, .00045)
        out.append(Candle(t.strftime("%Y-%m-%dT%H:%M:%S"), o, max(o, c) + abs(rnd.gauss(0, .00025)),
                          min(o, c) - abs(rnd.gauss(0, .00025)), c))
        p = c; t += dt.timedelta(minutes=15)
    return out


def _agg(bars, minutes):
    out = []; key = None
    for b in bars:
        d = dt.datetime.fromisoformat(b.dt)
        k = d.replace(hour=0, minute=0) if minutes >= 1440 else d.replace(
            hour=(d.hour * 60 + d.minute) // minutes * minutes // 60,
            minute=(d.hour * 60 + d.minute) // minutes * minutes % 60)
        if k != key:
            key = k; out.append(Candle(k.strftime("%Y-%m-%dT%H:%M:%S"), b.open, b.high, b.low, b.close))
        else:
            c = out[-1]; out[-1] = Candle(c.dt, c.open, max(c.high, b.high), min(c.low, b.low), b.close)
    return out


def _market(m15, i):
    sub = m15[:i + 1]; end = dt.datetime.fromisoformat(sub[-1].dt) + dt.timedelta(minutes=15)
    res = {"M15": sub[-400:]}
    for tf, mins in (("H1", 60), ("H4", 240), ("D1", 1440)):
        a = _agg(sub[-mins // 15 * 320:] if mins < 1440 else sub, mins)
        if dt.datetime.fromisoformat(a[-1].dt) + dt.timedelta(minutes=mins) > end:
            a = a[:-1]
        res[tf] = a[-300:]
    return res


def _taken_share():
    routes = taken = 0
    m15 = _m15(3)
    for i in range(96 * 40, len(m15), 24):
        mk = _market(m15, i)
        r = mp.analyze_progress("EUR/USD", mk, {})
        if not r:
            continue
        routes += 1
        d = 1 if r["side"] == "LONG" else -1
        t = r["targets"][0]
        bars = mk[t["tf"]]
        sw = next(s for s in mp._swings(t["tf"], bars) if s.price == t["price"])
        taken += any((b.high > sw.price) if d > 0 else (b.low < sw.price) for b in bars[sw.index + 1:])
    return routes, taken


def test_replay_tr1_is_never_an_already_swept_pool():
    routes, taken = _taken_share()
    assert routes >= 20 and taken == 0


def test_replay_flag_off_restores_old_targets(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE64_MOVEMENT_FRESH_TARGETS", False, raising=False)
    routes, taken = _taken_share()
    assert taken > 0


# ------------------------------------------------- navigator «встречный пул»

def test_navigator_counter_pool_is_nearest_untaken(monkeypatch):
    h1 = _bars([(1.10, 1.1010, 1.0990, 1.1000)] * 30)
    # chronological swings ahead of anchor 1.1000: old far pool 1.1200,
    # pool 1.1050 that a later bar exceeded, and fresh nearest 1.1080.
    rows = [(1.10, 1.1010, 1.0990, 1.1000)] * 30
    rows[5] = (1.10, 1.1200, 1.0990, 1.1000)
    rows[10] = (1.10, 1.1050, 1.0990, 1.1000)
    rows[12] = (1.10, 1.1060, 1.0990, 1.1000)   # trades through 1.1050
    rows[20] = (1.10, 1.1080, 1.0990, 1.1000)
    h1 = _bars(rows)
    swings = [Swing(5, 1.1200, "high"), Swing(10, 1.1050, "high"), Swing(20, 1.1080, "high")]
    monkeypatch.setattr(mp, "_swings", lambda tf, bars: swings)
    monkeypatch.setattr(N, "_source_name", lambda *a, **k: "Liquidity Sweep")
    out = N._module_targets("EUR/USD", "LONG", {"H1": h1}, "Таймфрейм: H1", 1.1000, .0010)
    assert out and abs(out[0]["price"] - 1.1080) < 1e-9
    monkeypatch.setattr(cfg, "STAGE64_MOVEMENT_FRESH_TARGETS", False, raising=False)
    old = N._module_targets("EUR/USD", "LONG", {"H1": h1}, "Таймфрейм: H1", 1.1000, .0010)
    assert abs(old[0]["price"] - 1.1200) < 1e-9


# ------------------------------------------------------------ trade_lifecycle

def _capture_session(monkeypatch):
    seen = {}
    def fake(symbol, by_tf, now):
        seen["now"] = now
        return []
    monkeypatch.setattr(TL.session_cycle_context, "analyze_symbol", fake)
    return seen


def test_lifecycle_session_follows_snapshot_time(monkeypatch):
    seen = _capture_session(monkeypatch)
    snap = dt.datetime(2026, 9, 9, 1, 30, tzinfo=timezone.utc)   # 03:30 Amsterdam → ASIA
    life = TL.evaluate("EUR/USD", "LONG", {}, [], now_utc=snap, regime_name="TREND")
    assert seen["now"].astimezone(timezone.utc) == snap
    assert life.session == "ASIA"


def test_lifecycle_snapshot_flag_off_uses_wall_clock(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE64_LIFECYCLE_SNAPSHOT_CLOCK", False, raising=False)
    seen = _capture_session(monkeypatch)
    snap = dt.datetime(2020, 1, 1, 1, 30, tzinfo=timezone.utc)
    TL.evaluate("EUR/USD", "LONG", {}, [], now_utc=snap, regime_name="TREND")
    assert seen["now"].year != 2020


def test_explicit_now_local_still_wins(monkeypatch):
    seen = _capture_session(monkeypatch)
    local = dt.datetime(2026, 9, 9, 16, 0, tzinfo=TL._LOCAL_TZ)
    snap = dt.datetime(2026, 9, 9, 1, 30, tzinfo=timezone.utc)
    life = TL.evaluate("EUR/USD", "LONG", {}, [], now_utc=snap, regime_name="TREND", now_local=local)
    assert seen["now"] == local and life.session == "AMERICA"


@pytest.mark.parametrize("code", ["fresh_impulse_already_extended", "multi_bar_move_already_extended"])
def test_extended_move_is_manage_with_russian_text(monkeypatch, code):
    _capture_session(monkeypatch)
    life = TL.evaluate("EUR/USD", "LONG", {}, [], significance={"eligible": False, "reason": code},
                       regime_name="TREND")
    assert life.status == TL.MANAGE and not life.allow_new_entry and life.allow_manage
    assert code not in life.describe()


def test_extended_move_flag_off_old_watch(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE64_LIFECYCLE_LATE_REASONS", False, raising=False)
    _capture_session(monkeypatch)
    life = TL.evaluate("EUR/USD", "LONG", {}, [], significance={
        "eligible": False, "reason": "fresh_impulse_already_extended"}, regime_name="TREND")
    assert life.status == TL.WATCH
