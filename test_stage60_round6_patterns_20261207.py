"""Stage60: control audit of Stage53–59 + round 6 (Patterns)."""
import datetime as dt
import logging

import config as cfg
import analysis
import liquidity_map as lm
import patterns as P
from analysis import Candle


def _bars(prices, start="2026-10-05 00:00:00", minutes=60):
    t0 = dt.datetime.fromisoformat(start)
    return [Candle((t0 + dt.timedelta(minutes=minutes * i)).strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c)
            for i, (o, h, l, c) in enumerate(prices)]


# ── Liquidity map: swept_context must use a FRESH pool (like Stage59 card) ──
def _sweep_market():
    # 30 H1: pool high 1.1050 formed at bar 2, raided at bar 10, then a new
    # poke in the last 16 M15 that closes back below.
    h1 = []
    for i in range(30):
        hi = 1.1060 if i == 10 else 1.1030
        h1.append((1.1000, hi, 1.0990, 1.1010))
    h1 = _bars(h1)
    m15 = []
    for i in range(40):
        hi = 1.1056 if i == 38 else 1.1030
        m15.append((1.1000, hi, 1.0990, 1.1010))
    m15 = _bars(m15, start="2026-10-05 20:00:00", minutes=15)
    return {"H1": h1, "M15": m15}


def _pool(formed):
    return lm.LiquidityPool("BSL", 1.1050, "Old High H1", "H1", 2, "reclaimed", .5,
                            formed_dt=formed)


def test_swept_context_skips_pool_raided_before_window(monkeypatch):
    by = _sweep_market()
    monkeypatch.setattr(lm, "build_map", lambda s, b: [_pool("2026-10-05T03:00:00")])
    assert lm.swept_context("EUR/USD", by, -1) is None


def test_swept_context_keeps_fresh_pool(monkeypatch):
    by = _sweep_market()
    # formed after the earlier raid → the poke inside the window is the first
    monkeypatch.setattr(lm, "build_map", lambda s, b: [_pool("2026-10-05T12:00:00")])
    assert lm.swept_context("EUR/USD", by, -1) is not None


def test_swept_context_flag_off_restores_old(monkeypatch):
    by = _sweep_market()
    monkeypatch.setattr(lm, "build_map", lambda s, b: [_pool("2026-10-05T03:00:00")])
    monkeypatch.setattr(cfg, "STAGE60_SWEPT_CONTEXT_FRESH_POOL_ONLY", False)
    assert lm.swept_context("EUR/USD", by, -1) is not None


# ── Patterns: BOS without established structure ──
def _bos_bars():
    rows = []
    for i in range(40):
        base = 1.1000 + (0.0004 if i % 2 else 0.0)
        hi = base + 0.0006
        if i == 30:
            hi = 1.1040
        rows.append((base, hi, base - 0.0006, base + 0.0002))
    rows.append((1.1005, 1.1070, 1.1003, 1.1065))  # bullish close far above 1.1040
    return _bars(rows)


def test_bos_not_emitted_without_structure(monkeypatch):
    monkeypatch.setattr(analysis, "swing_character", lambda bars, tf: None)
    names = [p.name for p in P.structural_patterns("H1", _bos_bars())]
    assert "BOS вверх" not in names


def test_bos_without_structure_old_rule(monkeypatch):
    monkeypatch.setattr(analysis, "swing_character", lambda bars, tf: None)
    monkeypatch.setattr(cfg, "STAGE60_PATTERN_BOS_REQUIRES_STRUCTURE", False)
    names = [p.name for p in P.structural_patterns("H1", _bos_bars())]
    assert "BOS вверх" in names


# ── Patterns: three soldiers is one unit ──
def _soldier_bars():
    rows, px = [], 1.1100
    for _ in range(10):                      # decline
        rows.append((px, px + 0.0002, px - 0.0022, px - 0.0020)); px -= 0.0020
    for _ in range(4):                       # 4 soldiers, opens inside prior body
        o = px - 0.0004
        rows.append((o, o + 0.0026, o - 0.0001, o + 0.0025)); px = o + 0.0025
    return _bars(rows)


def test_three_soldiers_first_unit_only(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    bars = _soldier_bars()
    third = [p.name for p in P.candlestick_patterns("H1", bars[:-1])]
    fourth = [p.name for p in P.candlestick_patterns("H1", bars)]
    assert "Три белых солдата" in third
    assert "Три белых солдата" not in fourth
    monkeypatch.setattr(cfg, "STAGE60_PATTERN_SOLDIERS_FIRST_ONLY", False)
    # Stage97 location rule also rejects the 4th-bar repeat (it is not at the low).
    monkeypatch.setattr(cfg, "STAGE97_CANDLE_AT_EXTREME", False)
    assert "Три белых солдата" in [p.name for p in P.candlestick_patterns("H1", bars)]


# ── Patterns: one measured height for card, late guard and senior target ──
def _flat_bars(n=40):
    return _bars([(1.1, 1.1010, 1.0990, 1.1) for _ in range(n)])


def test_residual_potential_uses_card_height(monkeypatch):
    bars = _flat_bars()
    p = P.Pattern("Голова и плечи", "SHORT", "H1", 90, 85, "", 1.1000, bars[-3].dt, "HS:x:y")
    by = {"H1": bars}
    monkeypatch.setattr(P, "_measured_height", lambda pat, b: 0.0100)
    r = P._residual_potential(p, by)
    assert abs(r["remaining"] + r["realized"] - 0.0100) < 1e-9


def test_senior_state_uses_card_height(monkeypatch):
    bars = _flat_bars()
    p = P.Pattern("Двойная вершина", "SHORT", "H1", 90, 85, "", 1.0990, bars[-1].dt, "DT:a:b")
    monkeypatch.setattr(P, "_measured_height", lambda pat, b: 0.0050)
    st = P.senior_figure_state(p, {"H1": bars})
    assert st["active"] and abs(st["target"] - (1.0990 - 0.0050)) < 1e-9


def test_harmonic_is_not_a_senior_figure():
    bars = _flat_bars()
    p = P.Pattern("Гармонический паттерн Гартли", "LONG", "H4", 90, 85, "", 1.0990,
                  bars[-1].dt, f"XABCD:{bars[-4].dt}:1.09900000")
    st = P.senior_figure_state(p, {"H4": bars})
    assert not st["active"] and st["reason"] == "harmonic_reaction_not_figure"


# ── Harmonics: confirmation from D is on; missing strength is logged ──
def test_harmonic_confirm_from_d_enabled():
    assert cfg.HARMONIC_CONFIRM_FROM_D is True


def test_missing_strength_is_logged(caplog):
    with caplog.at_level(logging.WARNING):
        assert P._strength_confirms("EUR/USD", "LONG", {}) is False
    assert "PATTERN_HARMONIC_NO_STRENGTH" in caplog.text
