"""Stage103 — remaining book rules: Carney PRZ stop, spread in the M15 stop,
triangle breakout vs apex (Edwards & Magee / Bulkowski), variable flags."""
from __future__ import annotations

import config as cfg
import patterns as P
import pattern_entry_m15 as M
import analysis
from test_geometry_patterns_stage16_20261124 import _zig
from test_chart_figures_stage18_20261124 import _market

GARTLEY = [-2, 10, 2.58, 7.17, 0.57, (2.6, 3), (1.9, 3), (3.4, 3)]


def _gartley(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    bars = _zig(GARTLEY)[:67]
    return bars, next(p for p in P.harmonic_xabcd("H1", bars) if p.name == "Гармонический паттерн Гартли")


def test_gartley_stop_is_beyond_x(monkeypatch):
    bars, g = _gartley(monkeypatch)
    w = P.harmonic_d_window("H1", bars, g.geometry_id, 5)
    lim = P.harmonic_prz_limit(g, bars)
    assert lim["label"] == "X" and abs(lim["limit"] - w[0][1]) < 1e-12
    assert lim["limit"] < g.level
    text = P._fmt("EUR/USD", g, by_tf={"H1": bars})
    assert "Отмена: закрытие H1 ниже" in text and "за PRZ по Карни: X" in text
    import signal_contract
    assert abs(signal_contract.card_invalidation(text) - round(lim["limit"], 5)) < 1e-9
    monkeypatch.setattr(cfg, "STAGE103_HARMONIC_PRZ_STOP", False)
    assert P.harmonic_prz_limit(g, bars) is None


def test_bat_stop_is_113_xa(monkeypatch):
    bars, g = _gartley(monkeypatch)
    bat = P.Pattern("Гармонический паттерн Летучая мышь", g.side, g.tf, g.quality, g.confidence,
                    g.fact, g.level, g.dt, g.geometry_id)
    w = P.harmonic_d_window("H1", bars, g.geometry_id, 5)
    x, a = w[0][1], w[1][1]
    lim = P.harmonic_prz_limit(bat, bars)
    assert lim["label"] == "1.13 XA" and abs(lim["limit"] - (a - 1.13 * (a - x))) < 1e-12


def test_m15_stop_includes_spread(monkeypatch):
    assert abs(M._spread_price("GBP/USD") - 0.00015) < 1e-12
    assert abs(M._spread_price("USD/JPY") - 0.012) < 1e-12
    monkeypatch.setattr(cfg, "STAGE103_M15_STOP_SPREAD", False)
    assert M._spread_price("GBP/USD") == 0.0


def test_triangle_breakout_near_apex_is_rejected(monkeypatch):
    bars = _market(125)[:83]
    fig = P._chart_figure("H1", bars)
    assert fig and "пути к вершине" in fig["choice"][4]
    monkeypatch.setattr(cfg, "STAGE103_TRIANGLE_MAX_APEX_POS", 0.5)
    assert P._chart_figure("H1", bars) is None
    monkeypatch.setattr(cfg, "STAGE103_TRIANGLE_APEX_CHECK", False)
    assert P._chart_figure("H1", bars) is not None


def test_variable_length_flags_found_and_measured(monkeypatch):
    found = []
    for seed in range(12):
        bars = _market(seed, n=700)
        for k in range(60, 700):
            w = bars[:k + 1]
            for p in P._flag_pennant_patterns("H1", w, analysis.atr(w, 14)):
                found.append((p, w))
    assert len(found) >= 5
    var = [(p, w) for p, w in found if p.geometry_id.startswith("FLAG:")]
    assert var
    p, w = var[0]
    length = int(p.geometry_id.split(":")[1])
    pole = abs(w[-(length + 2)].close - w[-(length + 9)].close)
    assert abs(P._measured_height(p, w) - pole) < 1e-12
    monkeypatch.setattr(cfg, "STAGE103_FLAG_VARIABLE_LENGTH", False)
    assert P._flag_lengths() == [9]
