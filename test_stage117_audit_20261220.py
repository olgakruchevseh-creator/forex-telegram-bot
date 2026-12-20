"""Stage117 · аудит Stage111–116: двойной зачёт outside, подписи паттернов, легенда сессии."""
import random
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import candle_context
from analysis import Candle


def C(i, o, h, l, c):
    t = datetime(2026, 10, 1, tzinfo=timezone.utc) + timedelta(hours=i)
    return Candle(t.isoformat(), o, h, l, c)


def _two_outside():
    """Свеча 38 — outside к 37, свеча 39 — outside к 38 и закрылась выше её максимума."""
    out = []
    p = 1.1000
    for i in range(38):
        o = p
        c = p + .00005
        out.append(C(i, o, c + .00015, o - .00015, c))
        p = c
    a = out[-1]
    p_bar = C(38, a.close, a.high + .00050, a.low - .00050, a.close + .00005)
    out.append(p_bar)
    out.append(C(39, p_bar.close, p_bar.high + .00080, p_bar.low - .00020, p_bar.high + .00070))
    return out


def _score(monkeypatch, flag):
    monkeypatch.setattr(cfg, "STAGE117_OUTSIDE_NO_DOUBLE_COUNT", flag)
    return candle_context.analyze_symbol("EUR/USD", {"H1": _two_outside()}, 1, "H1")


def test_same_close_not_counted_twice(monkeypatch):
    fixed = _score(monkeypatch, True)
    old = _score(monkeypatch, False)
    assert fixed.double_trap_state == old.double_trap_state == "RESOLVED"
    assert fixed.double_trap_direction == old.double_trap_direction == 1
    assert old.score - fixed.score == 6
    assert sum("закрылась за экстремумом" in f for f in fixed.facts) == 0
    assert any("ловушка разрешилась закрытием по направлению" in f for f in fixed.facts)


def test_single_outside_still_resolves():
    import test_stage116_outside_close_resolves_20261220 as s116
    ctx = candle_context.analyze_symbol("EUR/USD", {"H1": s116._bars("up")}, 1, "H1")
    assert ctx.double_trap_state == "RESOLVED" and ctx.double_trap_direction == 1


# ── график паттернов: плашки не закрывают свечи ──────────────────────────────

def _walk(seed, n=240):
    r = random.Random(seed)
    p, out, drift = 1.08, [], 0.0
    t = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for i in range(n):
        if i % 25 == 0:
            drift = r.uniform(-0.0004, 0.0004)
        o = p
        c = o + drift + r.gauss(0, 0.0012)
        out.append(Candle(t.isoformat(), o, max(o, c) + abs(r.gauss(0, .0006)),
                          min(o, c) - abs(r.gauss(0, .0006)), c))
        p = c
        t += timedelta(hours=1)
        while t.weekday() >= 5:
            t += timedelta(hours=1)
    return out


def _labels_on_candles(monkeypatch, flag, name):
    import patterns as P
    import pattern_chart_white as pcw
    monkeypatch.setattr(cfg, "STAGE117_PATTERN_LABELS_AVOID_CANDLES", flag)
    orig = pcw.render
    for seed in range(300):
        bars = _walk(seed)
        for k in (180, 200, 220, 240):
            bb = bars[:k]
            for det in P.DETECTORS:
                for p in det("H1", bb):
                    if p.dt == bb[-1].dt and p.name == name:
                        orig("EUR/USD", p, {"H1": bb})
                        return True
    return False


def _overlaps(monkeypatch, flag, seed, k, name):
    import patterns as P
    import pattern_chart_white as pcw
    from PIL import ImageDraw
    monkeypatch.setattr(cfg, "STAGE117_PATTERN_LABELS_AVOID_CANDLES", flag)
    rects, labels = [], []
    real_r, real_rr = ImageDraw.ImageDraw.rectangle, ImageDraw.ImageDraw.rounded_rectangle

    def r_spy(self, xy, *a, **kw):
        if kw.get("outline") is None:      # тела свечей — заливка без рамки
            rects.append(tuple(xy))
        return real_r(self, xy, *a, **kw)

    def rr_spy(self, xy, *a, **kw):
        labels.append(tuple(xy))
        return real_rr(self, xy, *a, **kw)

    bars = _walk(seed)[:k]
    pat = next(p for det in P.DETECTORS for p in det("H1", bars) if p.dt == bars[-1].dt and p.name == name)
    monkeypatch.setattr(ImageDraw.ImageDraw, "rectangle", r_spy)
    monkeypatch.setattr(ImageDraw.ImageDraw, "rounded_rectangle", rr_spy)
    pcw.render("EUR/USD", pat, {"H1": bars})
    monkeypatch.setattr(ImageDraw.ImageDraw, "rectangle", real_r)
    monkeypatch.setattr(ImageDraw.ImageDraw, "rounded_rectangle", real_rr)
    rects = rects[1:]   # первый — белый фон холста
    return sum(1 for a in labels for b in rects
               if a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1])


def test_head_shoulders_labels_cover_fewer_candles(monkeypatch):
    """Г&П: плашка ПОДТВЕРЖДЕНИЕ в Stage115 закрывала тела нескольких свечей."""
    old = _overlaps(monkeypatch, False, 39, 200, "Голова и плечи")
    new = _overlaps(monkeypatch, True, 39, 200, "Голова и плечи")
    assert old >= 3 and new < old


def test_double_top_labels_cover_fewer_candles(monkeypatch):
    old = _overlaps(monkeypatch, False, 90, 220, "Двойная вершина")
    new = _overlaps(monkeypatch, True, 90, 220, "Двойная вершина")
    assert new < old


@pytest.mark.parametrize("flag", [True, False])
def test_pattern_chart_renders_with_and_without_flag(monkeypatch, flag):
    assert _labels_on_candles(monkeypatch, flag, "Двойная вершина")


# ── легенда сессионной картинки ──────────────────────────────────────────────

def _legend_names(monkeypatch, bundle, by_tf):
    import session_chart_white as scw
    from PIL import ImageDraw
    names = []
    real = ImageDraw.ImageDraw.text

    def spy(self, xy, text, *a, **k):
        names.append(str(text))
        return real(self, xy, text, *a, **k)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", spy)
    scw.render(bundle, by_tf)
    return names


def test_legend_hides_absent_layers(monkeypatch):
    import test_stage111_white_chart_echo_mtf_20261220 as s111
    by_tf = s111._by_tf()
    b = s111._bundle(by_tf)
    b["pivot"] = {}
    names = _legend_names(monkeypatch, b, by_tf)
    assert "ATR" not in names and "Pivot" not in names and "ZigZag" in names


def test_legend_shows_quasimodo_and_atr(monkeypatch):
    import test_stage111_white_chart_echo_mtf_20261220 as s111
    by_tf = s111._by_tf()
    b = s111._bundle(by_tf)
    cur = by_tf["H1"][-1].close
    b["atr_levels"] = {"upper": cur + .004, "lower": cur - .004, "atr_pips": 80, "used_pct": 40}
    b["quasimodo"] = {"zone_low": cur - .001, "zone_high": cur - .0005, "qml": cur - .0008,
                      "side": "LONG", "created_dt": by_tf["H1"][-20].dt}
    names = _legend_names(monkeypatch, b, by_tf)
    assert {"ATR", "Pivot", "Квазимодо"} <= set(names)


def test_legend_flag_off_keeps_full_list(monkeypatch):
    import test_stage111_white_chart_echo_mtf_20261220 as s111
    monkeypatch.setattr(cfg, "STAGE117_SESSION_LEGEND_PRESENT_ONLY", False)
    by_tf = s111._by_tf()
    names = _legend_names(monkeypatch, s111._bundle(by_tf), by_tf)
    assert "ATR" in names and "Pivot" in names
