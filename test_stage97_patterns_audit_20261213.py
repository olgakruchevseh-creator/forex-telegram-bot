"""Stage97 (13.12.2026): аудит модуля «Паттерны».

Каждое исправление проверяется в обе стороны: с флагом Stage97 и в режиме
отката (флаг выключен = поведение до аудита).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import config as cfg
import patterns as P
from analysis import Candle
from test_geometry_patterns_stage16_20261124 import _hits, _mirror, _zig


def _bars(rows, start=datetime(2026, 12, 1, tzinfo=timezone.utc)):
    return [Candle((start + timedelta(hours=i)).isoformat(), *r) for i, r in enumerate(rows)]


def _names(found):
    return [p.name for p in found]


# ── 1. Свечные развороты — только на экстремуме движения (Нисон) ──────────
def _decline_then_hammer(spike_before: bool):
    rows, px = [], 1.1100
    for _ in range(12):
        rows.append((px, px + 0.0002, px - 0.0022, px - 0.0020))
        px -= 0.0020
    if spike_before:
        # the decline already printed a deeper wick low one bar earlier
        rows[-1] = (rows[-1][0], rows[-1][1], px - 0.0060, rows[-1][3])
    o, c = px - 0.0002, px + 0.0001
    rows.append((o, c + 0.0001, px - 0.0040, c))   # hammer: long lower shadow
    return _bars(rows)


def test_hammer_must_mark_the_low(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    hammer = "Молот / бычий Pin Bar"
    assert hammer in _names(P.candlestick_patterns("H1", _decline_then_hammer(False)))
    above = _decline_then_hammer(True)   # its low sits ABOVE the decline's low
    assert hammer not in _names(P.candlestick_patterns("H1", above))
    monkeypatch.setattr(cfg, "STAGE97_CANDLE_AT_EXTREME", False)
    assert hammer in _names(P.candlestick_patterns("H1", above))


# ── 2. Двойная вершина: пробой с буфером и медвежьим телом; есть тренд до неё ──
def test_double_top_needs_bearish_body_through_neck(monkeypatch):
    bars = _zig([8, 3, 8, (-4, 10)])
    k = _hits(P.structural_patterns, bars, "Двойная вершина")[0][0]
    prefix = bars[:k]
    dt = next(p for p in P.structural_patterns("H1", prefix) if p.name == "Двойная вершина")
    last = prefix[-1]
    # bullish candle that only pokes its close under the neck
    fake = Candle(last.dt, dt.level - 0.0006, dt.level + 0.0001, dt.level - 0.0007, dt.level - 0.00001)
    probe = prefix[:-1] + [fake]
    assert "Двойная вершина" not in _names(P.structural_patterns("H1", probe))
    monkeypatch.setattr(cfg, "STAGE97_DOUBLE_STRICT_BREAK", False)
    assert "Двойная вершина" in _names(P.structural_patterns("H1", probe))


def test_double_top_without_rise_into_it_is_not_a_reversal(monkeypatch):
    flat_start = _zig([3, -3, 3, (-9, 10)])   # price never was below the neck before top 1
    assert not _hits(P.structural_patterns, flat_start, "Двойная вершина")
    assert not _hits(P.structural_patterns, _mirror(flat_start), "Двойное дно")
    monkeypatch.setattr(cfg, "STAGE97_DOUBLE_REQUIRE_PRIOR_TREND", False)
    assert _hits(P.structural_patterns, flat_start, "Двойная вершина")
    assert _hits(P.structural_patterns, _mirror(flat_start), "Двойное дно")
    # the normal rise-into-top case is unaffected
    monkeypatch.setattr(cfg, "STAGE97_DOUBLE_REQUIRE_PRIOR_TREND", True)
    assert _hits(P.structural_patterns, _zig([8, 3, 8, (-4, 10)]), "Двойная вершина")


# ── 3. BOS: уровень — свинг ZigZag той же структуры, не микро-фрактал ─────
def test_bos_breaks_the_structural_high_not_an_internal_one(monkeypatch):
    # HH 10 → pullback to 7 with a tiny 7.6 bounce → rally to 11
    bars = _zig([4, 2, 7, 5, 10, 7, (7.6, 3), (7.2, 3), (11, 6)])
    new = [(k, round((lvl - 1.1) / 0.001, 2)) for k, _s, _q, lvl in _hits(P.structural_patterns, bars, "BOS вверх")]
    assert (77, 10.15) in new                    # the real HH break
    assert all(level != 7.75 for _k, level in new)  # no «BOS» at the internal high
    monkeypatch.setattr(cfg, "STAGE97_BOS_ZIGZAG_LEVEL", False)
    old = [(k, round((lvl - 1.1) / 0.001, 2)) for k, _s, _q, lvl in _hits(P.structural_patterns, bars, "BOS вверх")]
    assert (73, 7.75) in old and (77, 10.15) not in old   # documented old defect


# ── 4. Треугольники: касания верхней и нижней границ чередуются ──────────
def test_chart_figure_rejects_lines_from_disjoint_time_spans(monkeypatch):
    rows = [(1.1000, 1.1010, 1.0990, 1.1000)] * 70 + [(1.1000, 1.1045, 1.0999, 1.1042)]
    bars = _bars(rows)
    fake = [(5, 1.1010, "H"), (12, 1.1010, "H"), (40, 1.0990, "L"), (50, 1.0990, "L")]
    monkeypatch.setattr(P, "_pivots", lambda *_a, **_k: list(fake))
    assert P._chart_figure("H1", bars) is None
    monkeypatch.setattr(cfg, "STAGE97_CHART_REQUIRE_INTERLEAVE", False)
    figure = P._chart_figure("H1", bars)
    assert figure and figure["choice"][0] == "Бычий прямоугольник"


# ── 5. Гармоники: пивоты реакции после D не теряют фигуру ────────────────
def test_harmonic_survives_reaction_pivots_after_d(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    # Stage102: a Carney Gartley (B 0.618 XA, C 0.618 AB, D 0.786 XA).  The old
    # numbers (B 0.515, D 0.655) were a Gartley only through FIB_TOL 0.06.
    # X -2, A 10, B 2.58, C 7.17, D 0.57 → reaction 2.6 → pullback 1.9 → up
    bars = _zig([-2, 10, 2.58, 7.17, 0.57, (2.6, 3), (1.9, 3), (3.4, 3)])
    found = P.harmonic_xabcd("H1", bars[:67])
    assert "Гармонический паттерн Гартли" in _names(found)
    gartley = next(p for p in found if p.name == "Гармонический паттерн Гартли")
    anchors = P._chart_geometry_anchors(gartley, bars[:67])
    assert [a[2] for a in anchors] == ["X", "A", "B", "C", "D"]
    assert abs(anchors[-1][1] - gartley.level) < 1e-12
    monkeypatch.setattr(cfg, "STAGE97_HARMONIC_TRAILING_PIVOTS", 0)
    assert "Гармонический паттерн Гартли" not in _names(P.harmonic_xabcd("H1", bars[:67]))


# ── 6. Измеренная цель: высота фигуры у начала / флагшток ─────────────────
def test_chart_measured_height_uses_figure_start(monkeypatch):
    p = P.Pattern("Симметричный треугольник", "LONG", "H1", 85, 80, "", 1.1010, "x", "CHART:x")
    monkeypatch.setattr(P, "_chart_boundaries", lambda *_a: [(10, 1.1050, 60, 1.1010), (10, 1.0950, 60, 1.0990)])
    bars = _bars([(1.1, 1.101, 1.099, 1.1)] * 61)
    assert abs(P._measured_height(p, bars) - 0.0100) < 1e-12
    monkeypatch.setattr(cfg, "STAGE97_MEASURED_MOVE_CHARTS", False)
    assert P._measured_height(p, bars) is None


def test_flag_measured_height_is_the_pole():
    rows = [(1.1, 1.1005, 1.0995, 1.1)] * 20
    rows[-18] = (1.1000, 1.1005, 1.0995, 1.1000)
    rows[-11] = (1.1060, 1.1085, 1.1055, 1.1080)
    p = P.Pattern("Бычий флаг", "LONG", "H1", 85, 80, "", 1.1080, "x")
    assert abs(P._measured_height(p, _bars(rows)) - 0.0080) < 1e-12


def test_stage97_flags_exist_with_safe_defaults():
    for name in ("STAGE97_CANDLE_AT_EXTREME", "STAGE97_DOUBLE_STRICT_BREAK",
                 "STAGE97_DOUBLE_REQUIRE_PRIOR_TREND", "STAGE97_HS_STRICT_BREAK",
                 "STAGE97_HS_REQUIRE_PRIOR_TREND", "STAGE97_BOS_ZIGZAG_LEVEL",
                 "STAGE97_BOS_BUFFER_INSIDE", "STAGE97_CHART_CONVERGENCE_OWN_SPAN",
                 "STAGE97_CHART_REQUIRE_INTERLEAVE", "STAGE97_MEASURED_MOVE_CHARTS"):
        assert getattr(cfg, name) is True
    assert cfg.STAGE97_HARMONIC_TRAILING_PIVOTS == 2
    assert cfg.STAGE97_FLAG_MAX_RETRACE == 0.50
