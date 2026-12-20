"""Stage111 · белая картинка сессии + Эхо D1/H4/H1 + правки аудита брифинга."""
import io
import random
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import briefing
import echo_projection as ep
import session_chart_white as scw
import session_projection_reports as spr
from analysis import Candle


def _series(n, hours, seed=11, start=1.1000, end=None, daily=False):
    r = random.Random(seed)
    end = end or datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
    p, out = start, []
    for i in range(n):
        t = end - timedelta(hours=hours * (n - 1 - i))
        o = p
        c = o + r.gauss(0, 0.0007 * hours ** .5)
        out.append(Candle(t.strftime("%Y-%m-%d") if daily else t.strftime("%Y-%m-%d %H:%M:%S"),
                          o, max(o, c) + 0.0003, min(o, c) - 0.0003, c))
        p = c
    return out


def _by_tf():
    return {"H1": _series(250, 1), "H4": _series(250, 4, seed=12), "D1": _series(200, 24, seed=13, daily=True)}


# ── брифинг ──────────────────────────────────────────────────────────────────

def test_trend_side_reads_live_strings():
    # PairBrief.d1/h4/h1 — строки; раньше int("SHORT") падал и Stage109 молчал.
    assert spr._trend_side({"d1": "SHORT", "h4": "SHORT", "h1": "LONG"}) == "SHORT"
    assert spr._trend_side({"d1": "LONG", "h4": "LONG", "h1": "RANGE"}) == "LONG"
    assert spr._trend_side({"d1": -1, "h4": -1, "h1": 1}) == "SHORT"
    assert spr._trend_side({"d1": "RANGE", "h4": "неясно", "h1": "LONG"}) == ""


def test_live_trend_strings_make_counter_pivot_a_pullback():
    cap = spr.combined_pair_caption({
        "symbol": "EUR/USD", "trend": {"d1": "SHORT", "h4": "SHORT", "h1": "LONG"},
        "echo": {"result": {"side": "SHORT", "raw_confidence": 70}},
        "pivot": {"result": {"side": "LONG", "kind": "high", "current": 1.05,
                             "zone_low": 1.07282, "zone_high": 1.09006}}})
    assert "откат вверх к зоне вершин" in cap


def _brief(**kw):
    base = dict(symbol="GBP/USD", stack=None, d1="SHORT", h4="SHORT", h1="SHORT", m15="SHORT",
                zigzag="", agree="3/3", agree_n=3, gap=0.52, state="ТРЕНД SHORT", side=None, score=0.0,
                news_near=False)
    base.update(kw)
    return briefing.PairBrief(**base)


def test_forecast_drops_scenario_whose_cancel_level_is_already_broken(monkeypatch):
    monkeypatch.setattr(briefing, "technical_pair_side", lambda b: "SHORT")
    monkeypatch.setattr(briefing.divergence_context, "analyze_symbol", lambda *a, **k: None)
    b = _brief(invalidation={"close": 1.00953, "H4": {"SHORT": 0.99443, "LONG": 0.98}})
    text = "\n".join(briefing.format_next_session_bias([b], {}))
    assert "балл прогноза сессии" not in text
    assert "❌ Сценарий снят — отмена H4 уже пробита: GBP/USD ШОРТ" in text


def test_forecast_strength_unknown_and_against(monkeypatch):
    monkeypatch.setattr(briefing, "technical_pair_side", lambda b: "SHORT")
    monkeypatch.setattr(briefing.divergence_context, "analyze_symbol", lambda *a, **k: None)
    against = "\n".join(briefing.format_next_session_bias([_brief()], {}))
    assert "сила валют ПРОТИВ" in against
    unknown = "\n".join(briefing.format_next_session_bias([_brief(gap=0.0, strength_known=False)], {}))
    assert "сила валют не подтверждена" in unknown and "+0.00" not in unknown
    assert "сила валют не подтверждена" in briefing._leader_block_reasons(_brief(gap=0.0, strength_known=False))


def test_zero_distance_reads_at_zone():
    lines = spr._levels_lines("EUR/USD", {"current_price": 1.1, "lifecycle_synced": True,
                                          "resistances": [{"label": "R1", "low": 1.1001, "high": 1.1010,
                                                           "distance_pips": 0.3, "tfs_text": "H1",
                                                           "status": "УДЕРЖАНИЕ"}]})
    assert any("R1 1.10010–1.10100 · у зоны" in l for l in lines)
    assert not any("до зоны 0 п." in l for l in lines)


# ── Эхо D1 / H4 ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tf", ["H4", "D1"])
def test_echo_tf_shape(tf):
    row = ep.analyze_tf("EUR/USD", _by_tf(), tf)
    if row is None:
        pytest.skip("мало похожих ситуаций на этой случайной серии")
    assert row["tf"] == tf and row["side"] in ("LONG", "SHORT") and 50 <= row["pct"] <= 100
    assert row["path"][0] == (0, row["anchor_price"])
    assert row["horizon_bars"] == max(cfg.STAGE111_ECHO_TF_HORIZONS[tf])
    assert row["weak"] or row["effective_sample"] >= cfg.STAGE111_ECHO_TF_MIN_EFFECTIVE


def test_echo_tf_needs_history():
    assert ep.analyze_tf("EUR/USD", {"D1": _series(40, 24, daily=True)}, "D1") is None
    assert ep.analyze_tf("EUR/USD", _by_tf(), "M5") is None


def test_echo_tf_never_touches_state(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    ep.analyze_tf("EUR/USD", _by_tf(), "H4")
    assert not any(tmp_path.iterdir())


def test_echo_caption_line():
    assert scw.echo_caption_line({}) == ""
    line = scw.echo_caption_line({"echo_mtf": {
        "D1": {"tf": "D1", "side": "LONG", "pct": 66, "weak": False},
        "H4": {"tf": "H4", "side": "SHORT", "pct": 81, "weak": True, "weak_reason": "few"}}})
    assert line == "Эхо старших ТФ: D1 🟢 ЛОНГ 66% · H4 ⚪ ШОРТ 81%, мало независимых случаев"
    assert "D1 мало похожих ситуаций" in scw.echo_caption_line({"echo_mtf": {}})


# ── картинка ─────────────────────────────────────────────────────────────────

def _bundle(by_tf):
    h1 = by_tf["H1"]
    cur = h1[-1].close
    return {"symbol": "EUR/USD", "period": "ЕВРОПЕЙСКАЯ СЕССИЯ → АМЕРИКАНСКАЯ СЕССИЯ · около 4 ч",
            "echo": {"result": {"side": "LONG", "raw_confidence": 70, "current": cur, "atr": 0.001,
                                "session_hours": 4, "expected_by_horizon": {"1": .2, "2": .4, "4": .7},
                                "corridor_by_horizon": {"4": {"q25_price": cur, "q75_price": cur + .002}}}},
            "pivot": {"result": {"side": "LONG", "kind": "high", "zone_low": cur + .002, "zone_high": cur + .003,
                                 "bars_low": 2, "bars_high": 5, "current": cur}},
            "zigzag": {"zigzag_directions": {"H1": 1}, "duration_low": 3, "duration_high": 5},
            "levels_brief": {"supports": [{"label": "S1", "low": cur - .003, "high": cur - .002, "price": cur - .0025}]},
            "trend": {"state": "ТРЕНД LONG", "d1": "LONG", "h4": "LONG", "h1": "LONG"},
            "killer": {"long_n": 2, "short_n": 0, "lead": "LONG"},
            "trend_text": "Тренд: ЛОНГ · D1 ↑ H4 ↑ H1 ↑", "killer_text": "KILLER: ЛОНГ 2 · ШОРТ 0 сем.",
            "echo_mtf": spr.echo_mtf_rows("EUR/USD", by_tf), "h1_closed_at": "16.12.2026 12:00 UTC",
            "caption": "Next Pivot: 🟢 ЛОНГ · ВЕРШИНЫ\nAdaptive ZigZag: 🟢 ЛОНГ · ≈ 3–5 H1 до вероятного угла"}


def test_white_chart_is_light_and_large():
    from PIL import Image
    by_tf = _by_tf()
    img = Image.open(scw.render(_bundle(by_tf), by_tf))
    assert img.width == 1080 and img.height > 1600
    assert img.getpixel((5, 5)) == (0xf1, 0xf1, 0xef)


def test_session_image_falls_back_to_dark(monkeypatch):
    by_tf = _by_tf()
    monkeypatch.setattr(scw, "render", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    from PIL import Image
    img = Image.open(spr.render_session_image(_bundle(by_tf), by_tf))
    assert img.width == 1200  # прежняя тёмная картинка


def test_flag_off_keeps_dark_chart(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE111_WHITE_SESSION_CHART", False)
    by_tf = _by_tf()
    from PIL import Image
    assert Image.open(spr.render_session_image(_bundle(by_tf), by_tf)).width == 1200


def test_summary_strips_emoji_and_keeps_color():
    text, col = scw._clean("Next Pivot: 🔴 ШОРТ · ОСНОВАНИЯ 1.1–1.2")
    assert text == "Next Pivot: ШОРТ · ОСНОВАНИЯ 1.1–1.2" and col == scw.RED_T
