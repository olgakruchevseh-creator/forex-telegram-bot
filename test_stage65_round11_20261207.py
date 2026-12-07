"""Stage65 — раунд 11: ohlc_movement и контекстные кирпичики.

Каждый тест закрепляет одно исправление; на коде Stage64 они падают.
"""
from datetime import datetime, timedelta

import pytest

import config as cfg
import erl
import htf_irl
import idm
import inside_bar_context
import propulsion_block
from analysis import Candle, Swing


def _bars(rows, start=datetime(2025, 3, 3, 0, 0), minutes=60):
    out = []
    for k, (o, h, l, c) in enumerate(rows):
        out.append(Candle((start + timedelta(minutes=minutes * k)).strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c))
    return out


def _flat(n, px=1.1000, rng=0.0010):
    rows = []
    for k in range(n):
        o = px + (0.0002 if k % 2 else -0.0002)
        c = px - (0.0002 if k % 2 else -0.0002)
        rows.append((o, max(o, c) + rng / 2, min(o, c) - rng / 2, c))
    return rows


# ── F65-1 Propulsion ──────────────────────────────────────────────────────

def _propulsion_rows(tail):
    rows = _flat(40)
    rows.append((1.1000, 1.1032, 1.0998, 1.1030))   # impulse: breaks the 6-bar high
    rows.append((1.1030, 1.1046, 1.1028, 1.1044))   # block (continuation body)
    rows.extend(tail)
    return rows


def test_next_candle_is_not_a_retest():
    # the bar right after the block overlaps its body and closes higher:
    # this is continuation, not a retest of the block
    rows = _propulsion_rows([(1.1044, 1.1060, 1.1040, 1.1058)])
    ctx = propulsion_block._one_tf({"H1": _bars(rows)}, "H1", 1)
    assert ctx is not None and ctx.alignment == 0


def test_retest_after_departure_confirms():
    rows = _propulsion_rows([
        (1.1044, 1.1070, 1.1052, 1.1068),   # departure: low above block + 0.25 ATR
        (1.1068, 1.1072, 1.1050, 1.1055),
        (1.1055, 1.1062, 1.1040, 1.1058),   # back into the block, closes above it, bullish
    ])
    ctx = propulsion_block._one_tf({"H1": _bars(rows)}, "H1", 1)
    assert ctx is not None and ctx.alignment == 1


def test_failed_retest_is_opposite_reaction():
    rows = _propulsion_rows([
        (1.1044, 1.1070, 1.1052, 1.1068),
        (1.1068, 1.1072, 1.1050, 1.1055),
        (1.1055, 1.1058, 1.1015, 1.1018),   # retest closes through the block low
    ])
    ctx = propulsion_block._one_tf({"H1": _bars(rows)}, "H1", 1)
    assert ctx is not None and ctx.alignment == -1


def test_break_without_departure_drops_zone():
    rows = _propulsion_rows([(1.1044, 1.1046, 1.1010, 1.1012)])
    ctx = propulsion_block._one_tf({"H1": _bars(rows)}, "H1", 1)
    assert ctx is None or ctx.low != 1.1030


# ── F65-2 IDM ─────────────────────────────────────────────────────────────

def test_idm_ignores_forming_swing(monkeypatch):
    bars = _bars(_flat(40))
    swings = [Swing(10, 1.0950, "low", True), Swing(20, 1.1050, "high", True),
              Swing(39, 1.0990, "low", False)]
    monkeypatch.setattr(idm, "zigzag", lambda *a, **k: swings)
    point = idm._candidate_level(bars, "H1", 1)
    assert point.price == 1.0950 and point.final


def test_idm_broken_level_is_not_unswept(monkeypatch):
    rows = _flat(30, px=1.1000)
    rows += [(1.0995, 1.0997, 1.0975, 1.0978)] + _flat(5, px=1.0975, rng=0.0006)
    bars = _bars(rows)
    swings = [Swing(12, 1.0990, "low", True), Swing(20, 1.1010, "high", True)]
    monkeypatch.setattr(idm, "zigzag", lambda *a, **k: swings)
    ctx = idm.analyze_symbol("EUR/USD", {"H1": bars}, 1)
    assert ctx.state == "BROKEN"
    assert ctx.alignment == 0
    assert "пробит" in idm.describe(ctx)


def test_idm_sweep_reclaim_still_confirms(monkeypatch):
    rows = _flat(30, px=1.1000)
    rows += [(1.1000, 1.1004, 1.0980, 1.1001)] + _flat(5, px=1.1002, rng=0.0006)
    bars = _bars(rows)
    swings = [Swing(12, 1.0990, "low", True), Swing(20, 1.1010, "high", True)]
    monkeypatch.setattr(idm, "zigzag", lambda *a, **k: swings)
    ctx = idm.analyze_symbol("EUR/USD", {"H1": bars}, 1)
    assert ctx.alignment == 1 and ctx.state == "SWEPT_RECLAIMED"


def test_idm_rollback_flag(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE65_IDM_FINAL_LEVEL", False)
    bars = _bars(_flat(40))
    swings = [Swing(10, 1.0950, "low", True), Swing(39, 1.0990, "low", False)]
    monkeypatch.setattr(idm, "zigzag", lambda *a, **k: swings)
    assert idm._candidate_level(bars, "H1", 1).price == 1.0990


# ── F65-3 HTF IRL ─────────────────────────────────────────────────────────

def _h4_with_gap():
    rows = _flat(30, px=1.1000, rng=0.0030)
    rows += [(1.1000, 1.1012, 1.0996, 1.1010),     # a
             (1.1010, 1.1060, 1.1008, 1.1058),     # displacement
             (1.1058, 1.1080, 1.1040, 1.1075)]     # c: low 1.1040 > a.high 1.1012 → bullish FVG
    rows += [(1.1075, 1.1085, 1.1060, 1.1070)] * 3
    return _bars(rows, minutes=240)


def test_irl_fvg_filled_by_later_h1_is_not_fresh():
    h4 = _h4_with_gap()
    last_close = datetime.strptime(h4[-1].dt, "%Y-%m-%d %H:%M:%S") + timedelta(hours=4)
    h1 = _bars([(1.1070, 1.1072, 1.1050, 1.1052), (1.1052, 1.1054, 1.1005, 1.1020),
                (1.1020, 1.1030, 1.1015, 1.1025)], start=last_close)
    ctx = htf_irl.analyze_symbol("EUR/USD", {"H4": h4, "H1": h1}, -1)
    assert ctx is None or not (ctx.low == 1.1012 and ctx.high == 1.1040)


def test_irl_side_from_current_price():
    h4 = _h4_with_gap()
    last_close = datetime.strptime(h4[-1].dt, "%Y-%m-%d %H:%M:%S") + timedelta(hours=4)
    # price drifted into the gap's lower half: midpoint 1.1026 is now ABOVE price
    h1 = _bars([(1.1070, 1.1072, 1.1030, 1.1032), (1.1032, 1.1036, 1.1018, 1.1020)], start=last_close)
    ctx = htf_irl.analyze_symbol("EUR/USD", {"H4": h4, "H1": h1}, 1)
    assert ctx is not None and ctx.low == 1.1012
    assert ctx.alignment == 1           # unfilled IRL above price helps LONG
    assert ctx.distance_atr < 0.5


# ── F65-4 ERL ─────────────────────────────────────────────────────────────

def test_erl_target_taken_by_last_wick():
    rows = _flat(39, px=1.1000)
    top = max(r[1] for r in rows)
    rows.append((1.1000, top + 0.0008, 1.0995, 1.0999))  # wick above the range high, close back
    bars = _bars(rows)
    ctx = erl.analyze_symbol("EUR/USD", {"H1": bars}, 1)
    assert ctx is not None and ctx.alignment == 0
    assert "тенью" in ctx.reason


# ── F65-5 Inside Bar ──────────────────────────────────────────────────────

def test_inside_bar_freshness_uses_close_time(monkeypatch):
    def ctx(tf, dt):
        return inside_bar_context.InsideBarContext(tf, "BREAKOUT_CONFIRMED", 1, 1.1, 1.0, 1.0, 1,
                                                   False, True, "x", event_dt=dt)
    found = {"H4": ctx("H4", "2025-03-03 08:00:00"),     # closes 12:00
             "M5": ctx("M5", "2025-03-03 11:50:00")}     # closes 11:55
    monkeypatch.setattr(inside_bar_context, "_scan_tf", lambda bars, tf: found.get(tf))
    assert inside_bar_context.analyze_symbol("EUR/USD", {}).timeframe == "H4"


def test_inside_bar_newest_mother_within_tf():
    rows = _flat(20, px=1.1000, rng=0.0020)
    rows += [(1.1000, 1.1030, 1.0970, 1.1010),          # older mother (2 inside)
             (1.1010, 1.1020, 1.0980, 1.1000), (1.1000, 1.1015, 1.0985, 1.1005),
             (1.1005, 1.1040, 1.1001, 1.1035),          # breakout of the older mother
             (1.1035, 1.1050, 1.1020, 1.1030),          # newer mother (1 inside)
             (1.1030, 1.1045, 1.1025, 1.1040),
             (1.1040, 1.1060, 1.1038, 1.1058)]          # breakout of the newer mother
    ctx = inside_bar_context._scan_tf(_bars(rows), "H1")
    assert ctx.confirmed and ctx.mother_high == 1.1050
