"""Stage90 · брифинг без повторов + единый график сессии (ATR / QM / тренд / KILLER).

Всё проверяемое здесь — только отображение. Торговые решения не меняются.
"""
import random
import time
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import briefing
import briefing_strength_verified as bsv
import killer_engine
import session_projection_reports as spr
from analysis import Candle


# ── helpers ─────────────────────────────────────────────────────────────────

def _h1(n=120, seed=7, start=1.1000, end=None):
    r = random.Random(seed)
    end = end or datetime(2026, 12, 9, 17, tzinfo=timezone.utc)
    p = start
    out = []
    for i in range(n):
        t = end - timedelta(hours=n - 1 - i)
        o = p
        c = o + r.gauss(0, 0.0007)
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), o, max(o, c) + 0.0003, min(o, c) - 0.0003, c))
        p = c
    return out


def _d1(n=40, rng=0.0100):
    out = []
    for i in range(n):
        day = datetime(2026, 10, 1) + timedelta(days=i)
        out.append(Candle(day.strftime("%Y-%m-%d"), 1.10, 1.10 + rng / 2, 1.10 - rng / 2, 1.10))
    return out


# ── 1. Briefing text ─────────────────────────────────────────────────────────

def test_strength_method_is_two_lines_not_five():
    report = bsv.StrengthCheck(ok=True, scores={c: 0.0 for c in cfg.CURRENCIES},
                               last_closed_at=datetime(2026, 12, 9, 18, tzinfo=timezone.utc))
    text = "\n".join(bsv.format_block(report))
    assert "Источник:" not in text and "Стрелка:" not in text
    assert "Twelve Data · 7/7 пар" in text and "не вероятность" in text


def test_snapshot_line_is_not_repeated_when_strength_block_has_it():
    ok = bsv.StrengthCheck(ok=True, last_closed_at=datetime(2026, 12, 9, 18, tzinfo=timezone.utc))
    assert briefing._head_snapshot_lines(ok) == []
    bad = bsv.StrengthCheck(ok=False)
    assert briefing._head_snapshot_lines(bad) == ["Срез H1: общая закрытая свеча не подтверждена"]


def test_session_cycle_part_keeps_numbers():
    src = "Азия: НАКОПЛЕНИЕ (диапазон 2.66 ATR · 44-й перцентиль для 9 H1 · эффективность 0.29)"
    assert briefing._short_cycle_part(src) == "Азия: НАКОПЛЕНИЕ (2.66 ATR · p44 · эфф. 0.29)"
    assert briefing._short_cycle_part("Азия: без данных") == "Азия: без данных"


def _brief(symbol="EUR/USD", **kw):
    base = dict(symbol=symbol, stack=None, d1="LONG", h4="RANGE", h1="RANGE", m15="LONG",
                zigzag="H4: HL → HH · ЛОНГ · Эллиотт H4: волна 3 (вверх, гипотеза; не торговый сигнал)",
                agree="1/3", agree_n=1, gap=0.0, state="СМЕШАННО", side=None, score=0.0, news_near=False)
    base.update(kw)
    return briefing.PairBrief(**base)


def test_board_has_no_repeated_direction_and_agreement_lines():
    text = "\n".join(briefing.format_board([_brief()]))
    assert "Направление текущей сессии" not in text
    assert "\nСогласие D1/H4/H1" not in text
    assert "Состояние: СМЕШАННО · согласие D1/H4/H1 1/3" in text
    assert "не торговый сигнал" not in text and "гипотеза)" in text
    assert "нейтрально · нет направленного сценария" not in text
    assert "Сила: почти равная (+0.00 п.п.)" in text


def test_board_flag_off_restores_old_lines(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE90_BRIEFING_CLEAN", False)
    text = "\n".join(briefing.format_board([_brief()]))
    assert "Направление текущей сессии: НЕ ПОДТВЕРЖДЕНО" in text
    assert "Согласие D1/H4/H1: 1/3" in text


def test_neutral_forecast_pairs_share_one_line():
    briefs = [_brief("EUR/USD"), _brief("GBP/USD")]
    text = "\n".join(briefing.format_next_session_bias(briefs, {}))
    assert text.count("нет направленного прогноза") == 0
    assert "⚪ Без направленного прогноза: EUR/USD, GBP/USD" in text


def test_levels_unverified_status_said_once():
    info = {"current_price": 1.1, "lifecycle_synced": False,
            "supports": [{"label": "S1", "low": 1.09, "high": 1.091, "status": "СТАТУС НЕ ПРОВЕРЕН", "tfs_text": "H1"},
                         {"label": "S2", "low": 1.08, "high": 1.081, "status": "СТАТУС НЕ ПРОВЕРЕН · роль под вопросом", "tfs_text": "H4"}],
            "resistances": [{"label": "R1", "low": 1.11, "high": 1.111, "status": "УДЕРЖАНИЕ", "tfs_text": "H1"}]}
    text = "\n".join(spr._levels_lines("EUR/USD", info))
    assert "СТАТУС НЕ ПРОВЕРЕН" not in text
    assert text.count("не проверен") == 1
    assert "S2 1.08000–1.08100 · H4 · роль под вопросом" in text
    assert "R1 1.11000–1.11100 · H1 · УДЕРЖАНИЕ" in text


# ── 2. ATR levels ────────────────────────────────────────────────────────────

def test_atr_day_levels_use_vendor_day_and_closed_d1():
    h1 = _h1()
    info = spr.atr_day_levels("EUR/USD", {"H1": h1, "D1": _d1(rng=0.0100)})
    assert info and abs(info["atr"] - 0.0100) < 1e-9
    # Vendor day starts 20:00 UTC of the previous day → 22 closed H1 up to 17:00.
    assert info["day_start_utc"] == "2026-12-08 20:00" and info["bars"] == 22
    today = h1[-22:]
    hod, lod = max(b.high for b in today), min(b.low for b in today)
    assert abs(info["upper"] - (lod + 0.0100)) < 1e-12
    assert abs(info["lower"] - (hod - 0.0100)) < 1e-12
    assert abs(info["used_pct"] - (hod - lod) / 0.0100 * 100) < 1e-9
    assert round(info["atr_pips"]) == 100


def test_atr_levels_off_by_flag(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE90_CHART_ATR_LEVELS", False)
    assert spr.atr_day_levels("EUR/USD", {"H1": _h1(), "D1": _d1()}) == {}


# ── 3. KILLER tally ──────────────────────────────────────────────────────────

def test_family_tally_counts_sides_without_touching_memory(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    killer_engine.reset_memory()
    now = time.time()
    mem = killer_engine._FACT_MEMORY
    for fam in ("structure", "liquidity", "levels"):
        mem[("EUR/USD", "LONG", fam)] = {"text": "x", "seen_at": now - 60, "tf": "H1", "quality": 80, "fingerprint": fam}
    mem[("EUR/USD", "SHORT", "imbalance")] = {"text": "y", "seen_at": now - 60, "tf": "H1", "quality": 80, "fingerprint": "i"}
    mem[("EUR/USD", "SHORT", "blocks")] = {"text": "old", "seen_at": now - 10 * 3600, "tf": "H1", "quality": 80, "fingerprint": "o"}
    mem[("GBP/USD", "LONG", "structure")] = {"text": "z", "seen_at": now - 60, "tf": "H1", "quality": 80, "fingerprint": "g"}
    before = dict(mem)
    tally = killer_engine.family_tally("EUR/USD", now=now)
    assert tally["long_n"] == 3 and tally["short_n"] == 1 and tally["lead"] == "LONG"
    assert tally["SHORT"] == ["imbalance"]  # the expired H1 fact is not counted
    assert mem == before  # read-only
    assert not (tmp_path / "killer_state.json").exists()
    line = spr.killer_line_text(tally, {"killer": {"LONG": 1, "SHORT": 2}})
    assert line.startswith("KILLER: ЛОНГ 3 · ШОРТ 1 сем. → перевес ЛОНГ")
    assert "прошлая сессия: ЛОНГ 1 / ШОРТ 2" in line
    killer_engine.reset_memory()


# ── 4. Session-to-session memory and trend wording ───────────────────────────

def test_session_history_rolls_previous_only_on_new_session():
    state = {}
    t1 = {"state": "ТРЕНД LONG", "d1": "LONG", "h4": "LONG", "h1": "LONG"}
    k1 = {"long_n": 2, "short_n": 0}
    assert spr.session_history(state, "EUR/USD", "2026-12-09:EUROPE", t1, k1) == {}
    # revision in the same session: no «previous» yet
    assert spr.session_history(state, "EUR/USD", "2026-12-09:EUROPE", t1, k1) == {}
    t2 = {"state": "ОТКАТ ВНИЗ", "d1": "LONG", "h4": "LONG", "h1": "SHORT"}
    prev = spr.session_history(state, "EUR/USD", "2026-12-09:AMERICA", t2, {"long_n": 1, "short_n": 3})
    assert prev["session"] == "2026-12-09:EUROPE" and prev["killer"] == {"LONG": 2, "SHORT": 0}
    text = spr.trend_line_text(t2, prev)
    assert text == "Тренд: ОТКАТ ВНИЗ · D1 ↑ H4 ↑ H1 ↓ · прошлая сессия: ЛОНГ (D1 ↑ H4 ↑ H1 ↑)"


def test_trend_word_never_doubles():
    text = spr.trend_line_text({"state": "ТРЕНД SHORT", "d1": "SHORT", "h4": "SHORT", "h1": "SHORT"},
                               {"trend": {"state": "ТРЕНД SHORT", "d1": "SHORT", "h4": "SHORT", "h1": "SHORT"}})
    assert "ТРЕНД ТРЕНД" not in text.upper()
    assert text == "Тренд: ШОРТ · D1 ↓ H4 ↓ H1 ↓ · без изменений с прошлой сессии"


# ── 5. Caption and chart ─────────────────────────────────────────────────────

def _bundle(**extra):
    b = {"symbol": "EUR/USD", "period": "АМЕРИКА → АЗИЯ · около 4 ч",
         "echo": {"result": {"side": "LONG", "raw_confidence": 70}},
         "pivot": {"result": {}}, "zigzag": {"zigzag_directions": {"H1": 1}},
         "levels_brief": {"current_price": 1.1, "lifecycle_synced": True,
                          "supports": [{"label": "S1", "low": 1.095, "high": 1.096, "status": "УДЕРЖАНИЕ", "tfs_text": "H1"}],
                          "resistances": [{"label": "R1", "low": 1.105, "high": 1.106, "status": "УДЕРЖАНИЕ", "tfs_text": "H1"}]}}
    b.update(extra)
    return b


def test_caption_puts_trend_and_killer_under_engines_and_keeps_levels():
    b = _bundle(trend_text="Тренд: ЛОНГ · D1 ↑ H4 ↑ H1 ↑",
                killer_text="KILLER: ЛОНГ 3 · ШОРТ 0 сем. → перевес ЛОНГ",
                atr_levels={"atr_pips": 90.0, "used_pct": 55.0, "upper": 1.11, "lower": 1.09, "exhausted": False},
                quasimodo={"side": "LONG", "zone_low": 1.0960, "zone_high": 1.0965, "extreme": 1.094})
    lines = spr.combined_pair_caption(b).splitlines()
    assert lines[4].startswith("Тренд:") and lines[5].startswith("KILLER:")
    text = "\n".join(lines)
    assert "Сопротивление: R1" in text and "Поддержка: S1" in text
    assert "ATR D1 90 п. · пройдено 55%" in text
    assert "QM H1 ЛОНГ: 1.09600–1.09650" in text
    assert "не торговый сигнал" in text


def _count(img_bytes, rgb):
    from PIL import Image
    img = Image.open(img_bytes).convert("RGB")
    return sum(n for n, px in img.getcolors(maxcolors=1 << 24) if px == rgb)


def test_chart_draws_atr_qm_and_badges():
    h1 = _h1()
    cur = h1[-1].close
    b = _bundle(trend={"state": "ТРЕНД LONG", "d1": "LONG", "h4": "LONG", "h1": "LONG"},
                killer={"long_n": 3, "short_n": 1, "lead": "LONG", "LONG": ["structure"], "labels": {}},
                trend_text="Тренд: ЛОНГ · D1 ↑ H4 ↑ H1 ↑", killer_text="KILLER: ЛОНГ 3 · ШОРТ 1",
                atr_levels={"atr_pips": 90.0, "used_pct": 55.0, "upper": cur + 0.002, "lower": cur - 0.002,
                            "exhausted": False, "atr": 0.009},
                quasimodo={"side": "LONG", "zone_low": cur - 0.0015, "zone_high": cur - 0.0010,
                           "qml": cur - 0.00125, "extreme": cur - 0.003, "created_dt": h1[-20].dt})
    from PIL import Image
    img = spr.render_unified_scenario_chart(b, {"H1": h1})
    assert Image.open(img).size == (1200, 790 + 30 * 4)
    img.seek(0)
    assert _count(img, (255, 169, 77)) > 50   # ATR orange
    img.seek(0)
    assert _count(img, (197, 139, 255)) > 50  # QM purple


def test_chart_without_stage90_keeps_old_size(monkeypatch):
    for flag in ("STAGE90_CHART_ATR_LEVELS", "STAGE90_CHART_QUASIMODO", "STAGE90_CHART_TREND", "STAGE90_CHART_KILLER"):
        monkeypatch.setattr(cfg, flag, False)
    from PIL import Image
    img = spr.render_unified_scenario_chart(_bundle(), {"H1": _h1()})
    assert Image.open(img).size == (1200, 790)
