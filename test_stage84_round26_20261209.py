"""Stage84 / round 26: consumers of MSS/CHoCH/CISD after Stage53 (F53-2/3/4).

Order Block, Breaker Block and Layer 16 asked the detectors only about the
LAST closed bar.  After Stage53 a shift exists only on its FIRST close, so an
M15 CHoCH printed at :30 was invisible at the H1 close.
"""
import datetime as dt
import random
import types

import config as cfg
import choch
import cisd
import mss
import structure_shift_window as ssw
import order_block as ob
import breaker_block as bb
import layer16_structured_intelligence as l16
import zone_reaction_confirmation as zrc
from analysis import Candle


def _gen(seed, hours=200):
    r = random.Random(seed); px = 1.10; m15 = []
    t0 = dt.datetime(2026, 3, 2)
    for i in range(hours * 4):
        o = px; path = [o]
        for _ in range(3):
            path.append(path[-1] + (r.random() - 0.5) * 0.0009)
        c = path[-1]
        m15.append(Candle((t0 + dt.timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%S"),
                          o, max(path), min(path), c))
        px = c
    h1 = [Candle(m15[j].dt, m15[j].open, max(x.high for x in m15[j:j + 4]),
                 min(x.low for x in m15[j:j + 4]), m15[j + 3].close) for j in range(0, len(m15), 4)]
    return m15, h1


def _real_case():
    m15, h1 = _gen(0)
    hi = 126
    by = {"H1": h1[:hi + 1], "M15": m15[:(hi + 1) * 4]}
    end = dt.datetime.fromisoformat(h1[hi].dt) + dt.timedelta(hours=1)
    return by, h1[hi].dt, end


# ───────── real engines: the case the old «last bar only» question missed ─────────
def test_m15_choch_inside_hour_missed_by_last_bar_question():
    by, start, end = _real_case()
    assert choch.analyze_symbol("EUR/USD", by, 1) is None
    assert mss.analyze_symbol("EUR/USD", by, 1) is None
    assert cisd.analyze_symbol("EUR/USD", by, 1) is None
    names, events = ssw.confirmed_after(by, start, end, 1)
    assert names == ["CHOCH"]
    assert events[0].timeframe == "M15" and events[0].closed_at == dt.datetime(2026, 3, 7, 6, 45)


def test_window_is_past_only_and_bounded():
    by, start, end = _real_case()
    # the window ending before the CHoCH close does not see it
    assert ssw.confirmed_after(by, start, dt.datetime(2026, 3, 7, 6, 30), 1)[0] == []
    # the window starting after it does not see it either
    assert ssw.confirmed_after(by, dt.datetime(2026, 3, 7, 6, 45), end, 1)[0] == []


# ───────── rule: opposite shift at/after the last aligned cancels ─────────
def _ev(name, tf, al, minute):
    return ssw.ShiftEvent(name, tf, al, al, 1.1, dt.datetime(2026, 3, 2, 10, minute), 1.0)


def test_opposite_after_aligned_cancels():
    names, opposed = ssw.confirmation([_ev("CHOCH", "M15", 1, 15), _ev("MSS", "M15", -1, 30)])
    assert names == ["CHOCH"] and opposed


def test_opposite_same_close_is_conflict():
    _, opposed = ssw.confirmation([_ev("MSS", "H1", -1, 0), _ev("CHOCH", "M15", 1, 0)])
    assert opposed


def test_aligned_after_opposite_confirms():
    names, opposed = ssw.confirmation([_ev("MSS", "M15", -1, 15), _ev("CHOCH", "M15", 1, 45)])
    assert names == ["CHOCH"] and not opposed


# ───────── Order Block integration ─────────
def _ob_setup(monkeypatch, by):
    h1 = by["H1"]; m15 = by["M15"]
    h4 = [Candle(h1[i].dt, h1[i].open, max(x.high for x in h1[i:i + 4]), min(x.low for x in h1[i:i + 4]),
                 h1[min(i + 3, len(h1) - 1)].close) for i in range(0, len(h1) - 3, 4)]
    cur = h1[-1]
    block = ob.OrderBlock("id", "EUR/USD", "H1", "LONG", cur.low, cur.high, cur.high,
                          h1[-10].dt, 80)
    touch = m15[-4].dt
    monkeypatch.setattr(zrc, "confirm_zone_reaction",
                        lambda *a, **k: zrc.ZoneReaction(True, True, "RECOVERY_CLOSURE", touch, m15[-1].dt, cur.close))
    monkeypatch.setattr(ob, "_bias", lambda tf, bars: 1 if tf == "H4" else 0)
    monkeypatch.setattr(cfg, "ORDER_BLOCK_REACTION_BODY_ATR", 0.0, raising=False)
    return block, h1, h4, m15


def test_order_block_sees_shift_inside_reaction_hour(monkeypatch):
    by, _, _ = _real_case()
    block, h1, h4, m15 = _ob_setup(monkeypatch, by)
    ev = ob.confirm_retest(block, h1, h4, m15, {})
    assert ev is not None and ev["structure_confirmations"] == ["CHOCH"]


def test_order_block_flag_off_restores_last_bar_rule(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE84_STRUCTURE_SHIFT_WINDOW", False, raising=False)
    by, _, _ = _real_case()
    block, h1, h4, m15 = _ob_setup(monkeypatch, by)
    assert ob.confirm_retest(block, h1, h4, m15, {}) is None


# ───────── Breaker Block integration ─────────
def _bb_setup(monkeypatch, by):
    h1 = by["H1"]; m15 = by["M15"]
    h4 = [Candle(h1[i].dt, h1[i].open, max(x.high for x in h1[i:i + 4]), min(x.low for x in h1[i:i + 4]),
                 h1[min(i + 3, len(h1) - 1)].close) for i in range(0, len(h1) - 3, 4)]
    cur = h1[-1]
    zone_hi = cur.close - 1e-5
    c = bb.BreakerCandidate("b", "s", "EUR/USD", "H1", "LONG", "SHORT", zone_hi - 0.0008, zone_hi,
                            h1[-5].dt, zone_hi, 80)
    touch = m15[-4].dt
    monkeypatch.setattr(zrc, "confirm_zone_reaction",
                        lambda *a, **k: zrc.ZoneReaction(True, True, "SWEEP_RECLAIM", touch, m15[-1].dt, cur.close))
    monkeypatch.setattr(cfg, "BREAKER_BLOCK_REACTION_BODY_ATR", 0.0, raising=False)
    import pullback_regime
    monkeypatch.setattr(pullback_regime, "classify", lambda *a, **k: types.SimpleNamespace(
        mode="LOCAL", bars=3, move_atr=1.0, efficiency=.5, regime="TREND"))
    return c, h1, h4, m15


def test_breaker_sees_shift_inside_reaction_hour(monkeypatch):
    by, _, _ = _real_case()
    c, h1, h4, m15 = _bb_setup(monkeypatch, by)
    ev = bb.confirm_breaker(c, [], h1, h4, m15, {})
    assert ev is not None and ev["structure_confirmations"] == ["CHOCH"]


def test_breaker_flag_off_restores_last_bar_rule(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE84_STRUCTURE_SHIFT_WINDOW", False, raising=False)
    by, _, _ = _real_case()
    c, h1, h4, m15 = _bb_setup(monkeypatch, by)
    assert bb.confirm_breaker(c, [], h1, h4, m15, {}) is None


# ───────── Layer 16 ─────────
def test_layer16_reports_shift_since_last_h1_open():
    by, _, _ = _real_case()
    out = l16.assess("EUR/USD", 1, by)
    shifts = [f for f in out["facts"] if f["family"] == "STRUCTURE_DELIVERY_SHIFT"]
    assert [f["event"] for f in shifts] == ["CHOCH"]
    assert shifts[0]["timeframe"] == "M15" and shifts[0]["state"] == "CONFIRMED"
    assert shifts[0]["event_closed_at"] == "2026-03-07T06:45:00"
    assert "CHOCH" in out["event_sequence"]


def test_layer16_flag_off_sees_nothing_after_first_close(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE84_STRUCTURE_SHIFT_WINDOW", False, raising=False)
    by, _, _ = _real_case()
    out = l16.assess("EUR/USD", 1, by)
    assert not [f for f in out["facts"] if f["family"] == "STRUCTURE_DELIVERY_SHIFT"]


# ───────── C84-1: Master penalty window (H1 + M15) ─────────
def test_master_window_sees_opposite_m15_choch_inside_hour():
    by, _, _ = _real_case()
    # the bullish M15 CHoCH at 06:30–06:45 is an OPPOSITE shift for SHORT
    assert choch.analyze_symbol("EUR/USD", by, -1) is None
    kind, events = ssw.opposing_shift(by, -1)
    assert kind == "CHOCH" and events[0].timeframe == "M15"
    # for LONG it is aligned, no penalty
    assert ssw.opposing_shift(by, 1)[0] == ""


def test_master_window_ignores_m5(monkeypatch):
    calls = []
    real = choch._confirmed_choch

    def spy(by_tf, tf, side):
        calls.append(tf)
        return real(by_tf, tf, side)
    monkeypatch.setattr(choch, "_confirmed_choch", spy)
    by, _, _ = _real_case()
    m15 = by["M15"]
    by = dict(by, M5=[Candle(b.dt, b.open, b.high, b.low, b.close) for b in m15])
    ssw.opposing_shift(by, -1)
    assert "M5" not in calls and "M15" in calls


def test_master_uses_window_penalty_with_flag():
    import inspect
    import master_direction
    src = inspect.getsource(master_direction.analyze_symbol)
    assert "structure_shift_window.opposing_shift(by_tf, side)" in src
    assert "STAGE84_MASTER_SHIFT_PENALTY_WINDOW" in src
