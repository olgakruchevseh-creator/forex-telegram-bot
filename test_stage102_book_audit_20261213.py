"""Stage102 — audit of the pattern modules against the books.

Carney (harmonics: defining B/D tolerance, AB=CD in the PRZ, TR1/TR2),
Sperandeo / Ross (1-2-3 needs a prior trend and a trendline break),
Frost & Prechter (zigzag C beyond A; wave-5 ceiling when wave 3 < wave 1).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import config as cfg
import patterns as P
import abc_correction_geometry as ABC
import elliott_waves as EW
from analysis import Candle
from test_geometry_patterns_stage16_20261124 import _zig

UNIT = 0.001
BASE = 1.1000


def _flat_bars(n: int, price: float) -> list[Candle]:
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    out = []
    for i in range(n):
        o = price
        c = price + 0.0002 if i == n - 1 else price
        out.append(Candle((t0 + timedelta(hours=i)).isoformat(), o, max(o, c) + 0.0001, min(o, c) - 0.0001, c))
    return out


def _xabcd_names(prices: list[float]) -> set[str]:
    """Run the XABCD classifier on an exact bullish window (prices in units)."""
    bars = _flat_bars(60, BASE + 12 * UNIT)
    idx = [30, 36, 42, 48, 56]
    kinds = ["L", "H", "L", "H", "L"]
    window = [(i, BASE + v * UNIT, k) for i, v, k in zip(idx, prices, kinds)]
    found = P._harmonic_xabcd_at("H1", bars, 2, window)
    return {p.name for p in found}


# ── 1. Carney: B and D define the pattern ──────────────────────────────────
# X 0, A 12; B 0.52 XA, C 0.94 AB, BC projection 1.66, D 0.8425 XA.
# Under the common FIB_TOL 0.06 this one D was BOTH a Gartley and a Bat.
OVERLAP = [0.0, 12.0, 12 - 0.52 * 12, 12 - 0.52 * 12 + 0.94 * 0.52 * 12,
           12 - 0.52 * 12 + 0.94 * 0.52 * 12 - 1.66 * 0.94 * 0.52 * 12]


def test_gartley_and_bat_no_longer_share_one_d(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    monkeypatch.setattr(cfg, "STAGE102_HARMONIC_DEFINING_TOL", None)
    old = _xabcd_names(OVERLAP)
    assert {"Гармонический паттерн Гартли", "Гармонический паттерн Летучая мышь"} <= old
    monkeypatch.setattr(cfg, "STAGE102_HARMONIC_DEFINING_TOL", 0.03)
    new = _xabcd_names(OVERLAP)
    assert "Гармонический паттерн Гартли" not in new      # B 0.52 < Carney's 0.618
    assert "Гармонический паттерн Летучая мышь" in new      # B < 0.618, D near 0.886


def test_textbook_gartley_still_found_and_shows_abcd(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    # B 0.618 XA, C 0.786 AB, D 0.786 XA → CD/AB ≈ 1.06 (AB=CD)
    ab = 0.618 * 12
    prices = [0.0, 12.0, 12 - ab, 12 - ab + 0.786 * ab, 12 - 0.786 * 12]
    bars = _flat_bars(60, BASE + 12 * UNIT)
    window = [(i, BASE + v * UNIT, k) for i, v, k in zip([30, 36, 42, 48, 56], prices, "LHLHL")]
    found = P._harmonic_xabcd_at("H1", bars, 2, window)
    gartley = next(p for p in found if p.name == "Гармонический паттерн Гартли")
    assert "CD/AB=" in gartley.fact and "1.0AB=CD" in gartley.fact


def test_defining_tolerance_only_tightens_b_and_d():
    assert P._harmonic_tol("gartley", "xb", 0.06) == 0.03
    assert P._harmonic_tol("gartley", "xd", 0.06) == 0.03
    assert P._harmonic_tol("gartley", "ac", 0.06) == 0.06
    assert P._harmonic_tol("gartley", "bd", 0.06) == 0.06
    assert P._harmonic_tol("five_o", "cd", 0.06) == 0.03
    assert P._harmonic_abcd_in_prz("shark", 1.0, 1.0) is None
    assert P._harmonic_abcd_in_prz("bat", 1.0, 1.27) == "1.27"
    assert P._harmonic_abcd_in_prz("bat", 1.0, 2.2) == ""


# ── 2. Carney: TR1 / TR2 on the card ───────────────────────────────────────
def test_harmonic_targets_are_0382_and_0618_of_ad(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    bars = _zig([-2, 10, 2.58, 7.17, 0.57, (2.6, 3), (1.9, 3), (3.4, 3)])[:67]
    g = next(p for p in P.harmonic_xabcd("H1", bars) if p.name == "Гармонический паттерн Гартли")
    t = P.harmonic_targets(g, bars)
    assert t and abs(t["d"] - g.level) < 1e-12
    assert abs(t["tr1"] - (t["d"] + 0.382 * (t["a"] - t["d"]))) < 1e-12
    assert abs(t["tr2"] - (t["d"] + 0.618 * (t["a"] - t["d"]))) < 1e-12
    text = P._fmt("EUR/USD", g, by_tf={"H1": bars})
    assert "TR1:" in text and "0.382 AD" in text and "TR2:" in text
    monkeypatch.setattr(cfg, "STAGE102_HARMONIC_TARGETS", False)
    assert "TR1:" not in P._fmt("EUR/USD", g, by_tf={"H1": bars})


# ── 3. Sperandeo / Ross: 1-2-3 is a change of an existing trend ─────────────
def _states(points, side):
    bars = _zig(points)
    out = []
    for k in range(40, len(bars) + 1):
        life = P.pattern_123_lifecycle("H1", bars[:k])
        if life.get("side") == side:
            out.append((life.get("state"), life.get("reason")))
    return out


def test_123_after_downtrend_with_trendline_break_confirms():
    assert ("CONFIRMED", None) in [(s, r or None) for s, r in _states([6, 2, 4, -2, 2, 0, (4, 3)], "LONG")]


def test_123_without_prior_trend_is_rejected(monkeypatch):
    pts = [-4, 4, -1, 3, 0.5, (4, 3)]  # P1 −1 is not the low of the move (−4 before it)
    assert ("REJECTED", "no_prior_trend") in _states(pts, "LONG")
    monkeypatch.setattr(cfg, "STAGE102_123_PRIOR_TREND", False)
    monkeypatch.setattr(cfg, "STAGE102_123_TRENDLINE_BREAK", False)
    assert any(s == "CONFIRMED" for s, _ in _states(pts, "LONG"))


def test_123_without_trendline_break_is_rejected(monkeypatch):
    pts = [6, 0, 5.8, -2, 2, 0, (4, 3)]  # flat line 6 → 5.8 stays above the P2 break
    states = _states(pts, "LONG")
    assert ("REJECTED", "no_trendline_break") in states
    assert not any(s == "CONFIRMED" for s, _ in states)
    monkeypatch.setattr(cfg, "STAGE102_123_TRENDLINE_BREAK", False)
    assert any(s == "CONFIRMED" for s, _ in _states(pts, "LONG"))


# ── 4. Frost & Prechter ─────────────────────────────────────────────────────
def test_zigzag_c_must_pass_end_of_a(monkeypatch):
    # up-trend correction: start 10, A 8 (len 2), B 9.5 (0.75), C 8.3 (C/A 0.6? no: 1.2/2=0.6)
    r = ABC.classify(10.0, 8.0, 9.5, 8.2, impulse_side=1)   # C/A 0.65, C above A end 8.0
    assert r["kind"] == "C_SHORT_OF_A"
    r2 = ABC.classify(10.0, 8.0, 9.5, 7.6, impulse_side=1)  # C beyond A end
    assert r2["kind"] == "ZIGZAG_LIKE"
    monkeypatch.setattr(cfg, "STAGE102_ABC_ZIGZAG_C_BEYOND_A", False)
    assert ABC.classify(10.0, 8.0, 9.5, 8.2, impulse_side=1)["kind"] == "ZIGZAG_LIKE"


def _sw(points):
    kinds = ["low", "high"] * 5
    return [{"index": i * 5, "price": p, "kind": kinds[n], "final": True}
            for n, (i, p) in enumerate(enumerate(points))]


class _B:
    def __init__(self, high, low):
        self.high, self.low = high, low


def test_wave5_cap_when_wave3_shorter_than_wave1():
    # 1: 1.00→1.10 (0.10), 2: →1.05, 3: →1.13 (0.08 < w1), 4: →1.11
    swings = _sw([1.00, 1.10, 1.05, 1.13, 1.11])
    bars = [_B(1.115, 1.105)] * 21 + [_B(1.118, 1.112)] * 2
    res = EW.analyze(swings, bars)
    assert res["current_wave"] == "5"
    cap = res["ratios"]["wave5_cap"]
    assert abs(cap - (1.11 + 0.08)) < 1e-12
    assert any("волна 5 не может уйти дальше" in line for line in EW.compact_lines({"H1": res}))
    broken = EW.analyze(swings, bars[:-1] + [_B(1.20, 1.15)])
    assert broken["status"] == "НАРУШЕНА ГРАНИЦА ВОЛНОВОЙ ГИПОТЕЗЫ"


def test_stage102_flags_defaults():
    assert cfg.STAGE102_HARMONIC_DEFINING_TOL == 0.03
    assert cfg.STAGE102_HARMONIC_TARGETS is True
    assert cfg.STAGE102_HARMONIC_T1_LATE is False
    assert cfg.STAGE102_123_PRIOR_TREND is True and cfg.STAGE102_123_TRENDLINE_BREAK is True
    assert cfg.STAGE102_ABC_ZIGZAG_C_BEYOND_A is True and cfg.STAGE102_ELLIOTT_W5_CAP is True
