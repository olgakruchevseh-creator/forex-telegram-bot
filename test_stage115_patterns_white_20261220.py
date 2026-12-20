"""Stage115 · родной белый график «Паттернов» + аудит паттернов."""
import io
import random
import re
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

import config as cfg
import patterns as P
import pattern_chart_white as pcw
import white_card as wc
from analysis import Candle


def _walk(seed, n=220):
    r = random.Random(seed)
    p, out, drift = 1.08, [], 0.0
    t = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for i in range(n):
        if i % 25 == 0:
            drift = r.uniform(-0.0004, 0.0004)
        o = p
        c = o + drift + r.gauss(0, 0.0012)
        h = max(o, c) + abs(r.gauss(0, 0.0006))
        lo = min(o, c) - abs(r.gauss(0, 0.0006))
        out.append(Candle(dt=t.isoformat(), open=o, high=h, low=lo, close=c))
        p = c
        t += timedelta(hours=1)
        while t.weekday() >= 5:
            t += timedelta(hours=1)
    return out


def _find(name_prefix, seeds=range(400)):
    for seed in seeds:
        bars = _walk(seed)
        for det in P.DETECTORS:
            for p in det("H1", bars):
                if p.dt == bars[-1].dt and p.name.startswith(name_prefix):
                    return p, {"H1": bars}
    pytest.skip(f"нет примера {name_prefix}")


def _img(buf):
    buf.seek(0)
    im = Image.open(io.BytesIO(buf.getvalue()))
    im.load()
    return im.convert("RGB")


@pytest.mark.parametrize("prefix", ["Двойная вершина", "Паттерн 1-2-3", "Гармонический", "Бычий флаг",
                                    "Утренняя звезда", "BOS"])
def test_pattern_chart_is_native_white(prefix):
    p, by_tf = _find(prefix)
    im = _img(P.render_pattern_chart("EUR/USD", p, by_tf))
    assert im.size == (pcw.W_CHART, pcw.H_CHART)
    assert not wc.is_dark(im)
    assert im.getpixel((3, 3)) == (255, 255, 255)


def test_rollback_flag_gives_old_dark_chart(monkeypatch):
    p, by_tf = _find("Двойная вершина")
    monkeypatch.setattr(cfg, "STAGE115_PATTERN_WHITE_CHART", False)
    assert wc.is_dark(_img(P.render_pattern_chart("EUR/USD", p, by_tf)))


def test_renderer_error_falls_back_to_dark(monkeypatch):
    p, by_tf = _find("Двойная вершина")

    def boom(*_a, **_k):
        raise RuntimeError("x")
    monkeypatch.setattr(pcw, "render", boom)
    assert wc.is_dark(_img(P.render_pattern_chart("EUR/USD", p, by_tf)))


def _card_stop(text):
    line = next((l for l in text.splitlines() if l.startswith("Отмена:")), "")
    m = re.search(r"\d+\.\d+", line)
    return float(m.group(0)) if m else None


@pytest.mark.parametrize("prefix", ["Двойная вершина", "Паттерн 1-2-3", "Гармонический", "Утренняя звезда",
                                    "Бычий флаг", "BOS"])
def test_chart_stop_equals_card_cancel_line(prefix):
    """Линия отмены на картинке — тот же уровень, что «Отмена:» в тексте карточки."""
    p, by_tf = _find(prefix)
    text = P._fmt("EUR/USD", p, "", "", by_tf)
    bars = P.closed_candles(by_tf[p.tf], P.TF_MINUTES[p.tf])
    tl = pcw.trade_lines("EUR/USD", p, by_tf, bars)
    card = _card_stop(text)
    if card is None:
        assert tl["stop"] is None
    else:
        assert tl["stop"] == pytest.approx(card, abs=1.5e-5)


def test_harmonic_targets_on_chart_match_card():
    p, by_tf = _find("Гармонический")
    text = P._fmt("EUR/USD", p, "", "", by_tf)
    bars = P.closed_candles(by_tf[p.tf], P.TF_MINUTES[p.tf])
    tl = dict((k.split()[0], v) for k, v in pcw.trade_lines("EUR/USD", p, by_tf, bars)["targets"])
    for key in ("TR1", "TR2"):
        line = next(l for l in text.splitlines() if l.startswith(key + ":"))
        assert tl[key] == pytest.approx(float(re.search(r"\d+\.\d+", line).group(0)), abs=1.5e-5)


def test_measured_target_is_height_from_neck():
    p, by_tf = _find("Двойная вершина")
    bars = P.closed_candles(by_tf[p.tf], P.TF_MINUTES[p.tf])
    tl = pcw.trade_lines("EUR/USD", p, by_tf, bars)
    h = P._measured_height(p, bars)
    assert tl["targets"][0][1] == pytest.approx(p.level - h)


def test_zoom_keeps_small_figure_wide():
    p, by_tf = _find("Паттерн 1-2-3")
    bars = P.closed_candles(by_tf["H1"], 60)
    anchors = P._chart_geometry_anchors(p, bars[-160:])
    span = len(bars[-160:]) - min(i for i, _, _ in anchors)
    window = max(30, span + 5 + max(12, int((span + 5) * .6)))
    assert window < 55  # раньше всегда 55 свечей: фигура занимала узкую полосу справа


def test_flag_geometry_matches_detector():
    p, by_tf = _find("Бычий флаг")
    bars = P.closed_candles(by_tf["H1"], 60)
    g = pcw._flag_geometry(p, bars, P)
    assert g is not None
    ps, pe, c0, c1, ch, cl = g
    assert ps < pe < c0 <= c1 == len(bars) - 2
    assert ch == pytest.approx(p.level)          # верх паузы = уровень пробоя бычьего флага


def test_white_card_for_pattern_has_no_tf_duplicate():
    text = ("🧩 ПАТТЕРН ПОДТВЕРЖДЁН\nПара: EUR/USD\nПаттерн: Двойная вершина\nТаймфрейм: H1 (час)\n"
            "Направление: SHORT 🔴\nКлючевой уровень: 1.07011")
    keys = [k for k, _ in wc.parse_card(text)["facts"]]
    assert "Таймфрейм" not in keys


def test_tf_dedup_rollback(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE115_CARD_TF_DEDUP", False)
    text = "🧩 ПАТТЕРН ПОДТВЕРЖДЁН\nПара: EUR/USD\nТаймфрейм: H1 (час)\nНаправление: SHORT"
    assert "Таймфрейм" in [k for k, _ in wc.parse_card(text)["facts"]]


def test_full_white_card_for_pattern():
    p, by_tf = _find("Двойная вершина")
    text = P._fmt("EUR/USD", p, "", "", by_tf)
    card = _img(wc.apply("patterns", P.render_pattern_chart("EUR/USD", p, by_tf), text))
    assert card.width == wc.W and not wc.is_dark(card)


# ── гармоники: точки Карни (флаг выключен по умолчанию) ─────────────────────

BASE, UNIT = 1.1, 0.001


def _xabcd(prices):
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    bars = []
    for i in range(60):
        o = BASE + 12 * UNIT
        c = o + (0.0002 if i == 59 else 0)
        bars.append(Candle((t0 + timedelta(hours=i)).isoformat(), o, max(o, c) + 1e-4, min(o, c) - 1e-4, c))
    window = [(i, BASE + v * UNIT, k) for i, v, k in zip([30, 36, 42, 48, 56], prices, "LHLHL")]
    return {p.name for p in P._harmonic_xabcd_at("H1", bars, 2, window)}


def _gartley_with_d(xd):
    ab = 0.618 * 12
    return [0.0, 12.0, 12 - ab, 12 - ab + 0.786 * ab, 12 - xd * 12]


def test_carney_points_off_by_default_keeps_wide_gartley(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    assert getattr(cfg, "STAGE115_HARMONIC_CARNEY_POINTS") is False
    assert "Гармонический паттерн Гартли" in _xabcd(_gartley_with_d(0.86))


def test_carney_points_on_requires_d_near_0786(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)
    monkeypatch.setattr(cfg, "STAGE115_HARMONIC_CARNEY_POINTS", True)
    assert "Гармонический паттерн Гартли" not in _xabcd(_gartley_with_d(0.86))
    assert "Гармонический паттерн Гартли" in _xabcd(_gartley_with_d(0.786))


def test_carney_points_need_tight_defining_tol(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE115_HARMONIC_CARNEY_POINTS", True)
    monkeypatch.setattr(cfg, "STAGE102_HARMONIC_DEFINING_TOL", None)
    rules = {"xd": (0.72, 0.85)}
    assert P._harmonic_rules("gartley", rules) == rules
