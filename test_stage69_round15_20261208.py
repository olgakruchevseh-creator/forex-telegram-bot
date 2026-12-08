"""Stage69 · раунд 15: consolidation_zone, accumulation_distribution, chain_entries, retest_confirmation."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

import pytest

import accumulation_distribution as ad
import chain_entries as chain
import config as cfg
import consolidation_zone as cz
import ohlc_movement
import retest_confirmation as rc
from analysis import Candle

T0 = datetime(2026, 11, 2, tzinfo=timezone.utc)


def _dt(minutes):
    return (T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _bar(minutes, o, h, l, c):
    return Candle(_dt(minutes), o, h, l, c)


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(ohlc_movement, "guard_event", lambda *a, **k: {"allow": True})
    monkeypatch.setattr(ohlc_movement, "early_entry_check", lambda *a, **k: {"allow": True})


# ------------------------------------------------------------ Consolidation ----
def _flat_m15(n, start=0):
    return [_bar(start + 15 * i, 1.1000, 1.1003, 1.0997, 1.1001 if i % 2 else 1.0999) for i in range(n)]


def _flat_h1(last_hour, n=30):
    return [_bar(60 * (last_hour - n + 1 + i), 1.1000, 1.1004, 1.0996, 1.1001 if i % 2 else 1.0999)
            for i in range(n)]


def _zone():
    return cz.Zone("EUR/USD|H1|z", "EUR/USD", "H1", 1.0995, 1.1005, 80, 3, 3, 1.5, .1, _dt(0), _dt(0))


def _break_market(stage):
    """stage 0: M15 breaks out at 10:00 (first M15 of the hour), H1 10:00 still open.
    stage 1: three more M15 above the box, H1 10:00 closed above the box."""
    m15 = _flat_m15(40)                                         # 00:00 … 09:45
    m15.append(_bar(600, 1.1002, 1.1022, 1.1001, 1.1020))       # 10:00 breakout
    h1 = _flat_h1(9)
    if stage:
        m15 += [_bar(615 + 15 * i, 1.1020, 1.1026, 1.1018, 1.1024) for i in range(3)]
        h1.append(_bar(600, 1.1002, 1.1028, 1.1001, 1.1025))
    return {"M15": m15, "M5": m15, "H1": h1}


def test_cz_breakout_early_in_hour_waits_for_its_h1(monkeypatch):
    monkeypatch.setattr(cz, "_bias", lambda tf, bars: 1)
    z = _zone()
    assert cz.detect_breakout(z, _break_market(0), {}) is False
    assert z.armed_side == "LONG" and z.armed_hour == _dt(600)
    assert cz.detect_breakout(z, _break_market(1), {}) is True
    assert z.breakout_side == "LONG" and z.breakout_dt == _dt(600)
    assert z.breakout_price == pytest.approx(1.1020)


def test_cz_old_logic_lost_breakout_early_in_hour(monkeypatch):
    monkeypatch.setattr(cz, "_bias", lambda tf, bars: 1)
    monkeypatch.setattr(cfg, "STAGE69_CZ_ARMED_H1_CONFIRM", False)
    z = _zone()
    assert cz.detect_breakout(z, _break_market(0), {}) is False
    assert cz.detect_breakout(z, _break_market(1), {}) is False


def test_cz_armed_breakout_dropped_when_h1_closes_inside(monkeypatch):
    monkeypatch.setattr(cz, "_bias", lambda tf, bars: 1)
    z = _zone()
    cz.detect_breakout(z, _break_market(0), {})
    market = _break_market(1)
    market["H1"][-1] = _bar(600, 1.1002, 1.1028, 1.0999, 1.1003)   # closed back inside
    assert cz.detect_breakout(z, market, {}) is False
    assert z.armed_side == "" and not z.breakout_sent


def test_cz_age_counts_from_last_rescan():
    z = _zone()
    bars = _flat_m15(150)
    z.seen_dt = _dt(15 * 120)
    assert cz._age_in_tf_bars(z, bars) == 29
    cfg_old = cfg.STAGE69_CZ_AGE_FROM_LAST_SEEN
    try:
        cfg.STAGE69_CZ_AGE_FROM_LAST_SEEN = False
        assert cz._age_in_tf_bars(z, bars) == 149
    finally:
        cfg.STAGE69_CZ_AGE_FROM_LAST_SEEN = cfg_old


def test_cz_rejected_attempt_does_not_keep_liquidity_bonus(monkeypatch):
    monkeypatch.setattr(cz, "_bias", lambda tf, bars: 1)
    monkeypatch.setattr(cz, "_liquidity_lifecycle", lambda *a: {
        "source": "x", "sweep_price": 1.0990, "reclaim_dt": _dt(0), "retest_dt": _dt(15)})
    monkeypatch.setattr(ohlc_movement, "guard_event", lambda *a, **k: {"allow": False})
    z = _zone(); z.raw_quality = 80
    cz.detect_breakout(z, _break_market(0), {})
    assert cz.detect_breakout(z, _break_market(1), {}) is False
    assert (z.quality, z.raw_quality) == (80, 80)


def _broken_zone_market(h1_close):
    z = _zone()
    z.breakout_sent, z.breakout_side, z.breakout_dt = True, "LONG", _dt(600)
    m15 = _flat_m15(40) + [_bar(600, 1.1002, 1.1022, 1.1001, 1.1020)]
    m15 += [_bar(615, 1.1010, 1.1012, 1.1000, 1.1002), _bar(630, 1.1002, 1.1004, 1.0999, 1.1003)]
    h1 = _flat_h1(9) + [_bar(600, 1.1002, 1.1022, 1.1000, h1_close)]
    return z, {"M15": m15, "H1": h1}


def test_cz_retest_of_edge_does_not_rearm_zone():
    z, market = _broken_zone_market(1.1015)          # H1 after breakout stayed above
    cz._refresh_broken_state(z, market)
    assert z.breakout_sent and z.reset_epoch == 0
    z, market = _broken_zone_market(1.1002)          # H1 closed back inside → failed breakout
    cz._refresh_broken_state(z, market)
    assert not z.breakout_sent and z.reset_epoch == 1


def test_cz_retest_rearmed_zone_in_old_logic(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE69_CZ_REARM_H1_INSIDE", False)
    z, market = _broken_zone_market(1.1015)
    cz._refresh_broken_state(z, market)
    assert not z.breakout_sent


def test_cz_overlapping_boxes_give_one_card(monkeypatch, tmp_path):
    a = _zone(); b = _zone()
    b.zone_id, b.low, b.high, b.quality = "EUR/USD|H1|z2", 1.0996, 1.1006, 85
    cz._save({"logic_version": 2, "bootstrapped": True, "pending": {},
              "zones": {a.zone_id: asdict(a), b.zone_id: asdict(b)}})

    def fire(zone, by_tf, strength):
        zone.breakout_sent, zone.breakout_side, zone.breakout_dt, zone.breakout_price = True, "LONG", _dt(600), 1.102
        return True
    monkeypatch.setattr(cz, "detect_breakout", fire)
    monkeypatch.setattr(cz, "detect_zone", lambda *a: None)
    monkeypatch.setattr(cfg, "PAIRS", ["EUR/USD"])
    assert len(cz.process_market({"EUR/USD": _break_market(1)}, {})) == 1
    monkeypatch.setattr(cfg, "STAGE69_CZ_ONE_CARD_PER_EXIT", False)
    for p in tmp_path.iterdir():
        p.unlink()
    cz._save({"logic_version": 2, "bootstrapped": True, "pending": {},
              "zones": {a.zone_id: asdict(_zone()), b.zone_id: asdict(b)}})
    b.breakout_sent = False
    assert len(cz.process_market({"EUR/USD": _break_market(1)}, {})) == 2


# ----------------------------------------------- Accumulation/Distribution ----
def _phase():
    return ad.Phase("p", "EUR/USD", "H1", "accumulation", "LONG", 1.0990, 1.1010, 80, 75, 3, 3, .1, -2.5,
                    _dt(0), last_dt=_dt(0), seen_dt=_dt(0))


def _h1_path(closes):
    out = [_bar(60 * i, 1.1000, 1.1004, 1.0996, 1.1001 if i % 2 else 1.0999) for i in range(-30, 1)]
    prev = out[-1].close
    for k, c in enumerate(closes, start=1):
        out.append(_bar(60 * k, prev, max(prev, c) + .0002, min(prev, c) - .0002, c))
        prev = c
    return out


def _run_phase(phase, closes, monkeypatch):
    monkeypatch.setattr(ad, "_bias", lambda tf, bars: 1)
    bars = _h1_path(closes)
    fired = False
    for i in range(32, len(bars) + 1):
        view = bars[:i]
        fired = ad.detect_exit(phase, view, {"H1": view, "M15": view, "M5": view}, {}) or fired
    return fired


def test_phase_broken_down_does_not_fire_long_exit(monkeypatch):
    # three H1 closes below the accumulation low, then a rally through the high
    p = _phase()
    assert _run_phase(p, [1.0985, 1.0982, 1.0980, 1.0995, 1.1005, 1.1018], monkeypatch) is False
    assert p.invalid and p.invalid_reason


def test_phase_spring_keeps_phase_alive(monkeypatch):
    p = _phase()   # one close below (spring), back inside, then exit
    assert _run_phase(p, [1.0985, 1.0998, 1.1005, 1.1018], monkeypatch) is True
    assert not p.invalid


def test_phase_old_logic_fired_from_broken_box(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE69_PHASE_INVALIDATE_OPPOSITE", False)
    p = _phase()
    assert _run_phase(p, [1.0985, 1.0982, 1.0980, 1.0995, 1.1005, 1.1018], monkeypatch) is True


def test_phase_not_seen_for_long_expires(monkeypatch):
    monkeypatch.setattr(cfg, "PHASE_MAX_AGE_H1", 3)
    p = _phase()
    assert _run_phase(p, [1.1000, 1.1001, 1.1000, 1.1002, 1.1018], monkeypatch) is False
    assert p.invalid


# ------------------------------------------------------------ Chain / Retest ----
def _bos_bars(already_closed_above: bool):
    """Pivot high 1.1030 (3+3 fractal) then BOS. Optionally one earlier close above it."""
    rows = []
    for i in range(40):
        b = 1.1000 + (i % 4) * .0002
        rows.append((b, b + .0004, b - .0004, b + .0001))
    rows += [(1.1010, 1.1022, 1.1008, 1.1020), (1.1020, 1.1030, 1.1015, 1.1018),
             (1.1018, 1.1020, 1.1005, 1.1008), (1.1008, 1.1012, 1.1002, 1.1005),
             (1.1005, 1.1010, 1.1001, 1.1004)]
    if already_closed_above:
        rows += [(1.1004, 1.1040, 1.1003, 1.1038), (1.1038, 1.1039, 1.1010, 1.1012)]
    else:
        rows += [(1.1004, 1.1015, 1.1003, 1.1012), (1.1012, 1.1016, 1.1008, 1.1010)]
    rows.append((1.1010, 1.1046, 1.1009, 1.1045))     # strong close above the pivot
    return [_bar(60 * i, *r) for i, r in enumerate(rows)]


@pytest.mark.parametrize("module", [chain, rc])
def test_bos_must_be_first_close_beyond_swing(module, monkeypatch):
    fresh = module.detect_bos("EUR/USD", "H1", _bos_bars(False))
    assert fresh is not None and fresh.side == "LONG" and fresh.level == pytest.approx(1.1030)
    assert module.detect_bos("EUR/USD", "H1", _bos_bars(True)) is None
    flag = "STAGE69_CHAIN_BOS_FIRST_CLOSE" if module is chain else "STAGE69_RETEST_BOS_FIRST_CLOSE"
    monkeypatch.setattr(cfg, flag, False)
    assert module.detect_bos("EUR/USD", "H1", _bos_bars(True)) is not None


def _h1_inside_h4_bos():
    # H4 BOS bar opened 08:00; H1 08:00..11:00 are inside it
    return [_bar(60 * i, 1.1000, 1.1004, 1.0996, 1.1001) for i in range(-20, 12)]


def test_chain_h4_retest_not_inside_bos_candle(monkeypatch):
    setup = chain.Setup("s", "EUR/USD", "H4", "LONG", 1.1000, _dt(480), _dt(480), quality_contract_version=1)
    h1 = _h1_inside_h4_bos()
    assert chain.confirm_entry(setup, h1, {"H1": h1}, {}) is None
    assert setup.last_dt == _dt(480) and setup.age == 0
    monkeypatch.setattr(cfg, "STAGE69_CHAIN_RETEST_AFTER_BOS_CLOSE", False)
    chain.confirm_entry(setup, h1, {"H1": h1}, {})
    assert setup.last_dt == _dt(660)


def test_retest_h4_hold_not_inside_bos_candle(monkeypatch):
    setup = rc.RetestSetup("s", "EUR/USD", "H4", "LONG", 1.0990, _dt(480), _dt(480), bos_atr=.001,
                           quality_contract_version=1)
    h1 = _h1_inside_h4_bos()
    assert rc.confirm_retest(setup, h1, {"H1": h1}, {}) is None
    assert setup.last_h1_dt == _dt(480) and setup.age == 0
    monkeypatch.setattr(cfg, "STAGE69_RETEST_AFTER_BOS_CLOSE", False)
    rc.confirm_retest(setup, h1, {"H1": h1}, {})
    assert setup.last_h1_dt == _dt(660) and setup.age == 1


def test_retest_pending_setup_not_reconfirmed(monkeypatch):
    setup = rc.RetestSetup("sid", "EUR/USD", "H1", "LONG", 1.0990, _dt(0), _dt(0))
    rc._save({"bootstrapped": True, "setups": {"EUR/USD|H1": asdict(setup)},
              "pending": {"d": {"setup_id": "sid", "text": "card", "saved_h1": ""}}})
    calls = []
    monkeypatch.setattr(rc, "confirm_retest", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(rc, "detect_bos", lambda *a, **k: None)
    monkeypatch.setattr(rc.stage27a, "prune", lambda *a, **k: None)
    monkeypatch.setattr(cfg, "PAIRS", ["EUR/USD"])
    rc.process_market({"EUR/USD": {}}, {})
    assert calls == []
    monkeypatch.setattr(cfg, "STAGE69_RETEST_ONE_PENDING", False)
    rc.process_market({"EUR/USD": {}}, {})
    assert calls == [1]
