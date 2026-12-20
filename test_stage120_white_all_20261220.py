"""Stage120 · белые картинки всех модулей (20.12.2026)."""
import io
import random
from datetime import datetime, timedelta

from PIL import Image

import config as cfg
import white_card
from analysis import Candle


def _bars(n=80, start=datetime(2024, 3, 4, 0, 0), minutes=60, base=1.1000, seed=7):
    r = random.Random(seed)
    out, p = [], base
    for i in range(n):
        t = start + timedelta(minutes=minutes * i)
        o = p
        c = o + r.gauss(0, .0008)
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), o, max(o, c) + abs(r.gauss(0, .0004)),
                          min(o, c) - abs(r.gauss(0, .0004)), c))
        p = c
    return out


def _img(buf):
    buf.seek(0)
    im = Image.open(io.BytesIO(buf.read()))
    im.load()
    return im


def test_retest_card_gets_image_route():
    import bot
    text = ("━━━━━━━━━━━━━━━━━━\n🔄 СТРУКТУРНЫЙ РЕТЕСТ ПОДТВЕРЖДЁН\n━━━━━━━━━━━━━━━━━━\n\n"
            "💱 Пара: USD/CHF\n🧭 Направление: LONG\n📍 Пробитый уровень BOS: 0.93602\n")
    module, _image = bot._source_image_raw(text, text)
    assert module == "retest"


def test_retest_route_flag_off_keeps_old_behaviour(monkeypatch):
    import bot
    monkeypatch.setattr(cfg, "STAGE120_RETEST_IMAGE_ROUTE", False)
    text = "🔄 СТРУКТУРНЫЙ РЕТЕСТ ПОДТВЕРЖДЁН\n💱 Пара: USD/CHF\n📍 Пробитый уровень BOS: 0.93602\n"
    module, _image = bot._source_image_raw(text, text)
    assert module != "retest"


def test_clean_title_no_duplicates():
    t = white_card._clean_title
    assert t("CRT · Candle Range Theory", "CRT — CANDLE RANGE THEORY · SHORT · КОНТЕКСТ · НЕ ТОРГОВЫЙ СИГНАЛ") == \
        "CRT — CANDLE RANGE THEORY"
    assert t("Квазимодо · QM", "QUASIMODO — QM · РЕАКЦИЯ ПОДТВЕРЖДЕНА") == "QUASIMODO — QM · РЕАКЦИЯ ПОДТВЕРЖДЕНА"
    assert t("Ретест Order Block", "РЕТЕСТ ORDER BLOCK — LONG") == "РЕТЕСТ ORDER BLOCK"
    assert t("Уровни", "ОТБОЙ ОТ ПОДДЕРЖКИ") == "Уровни · ОТБОЙ ОТ ПОДДЕРЖКИ"
    assert t("ZigZag", "ZIGZAG — ОТКАТ · НАБЛЮДЕНИЕ") == "ZIGZAG — ОТКАТ"


def test_polish_facts_dedup_and_codes():
    facts = white_card._polish_facts([
        ("Цена подтверждения", "0.65721"), ("Ключевой уровень", "0.65677"),
        ("", "PDH · максимум предыдущего закрытого дня: 0.65677"), ("Текущая цена", "0.65721"),
        ("Реакция зоны", "RECOVERY_CLOSURE"), ("Режим рынка", "TREND"),
        ("", "Структурная цепочка ZigZag/экстремум → sweep → MSS/BOS учитывается как одно семейство."),
        ("Продвижение от прошлой ступени", "0.00 ATR"), ("MSS/BOS level", "1.33418"),
    ])
    keys = [k for k, _ in facts]
    assert ("PDH", "0.65677") in facts
    assert "Ключевой уровень" not in keys and "Текущая цена" not in keys
    assert ("Реакция зоны", "возврат закрытием") in facts and ("Режим рынка", "тренд") in facts
    assert "Продвижение от прошлой ступени" not in keys
    assert ("Уровень слома MSS/BOS", "1.33418") in facts
    assert not any("Структурная цепочка" in v for _, v in facts)


def test_candle_chart_new_elements():
    bars = _bars()
    plain = _img(white_card.candle_chart("EUR/USD", bars, "H1"))
    full = _img(white_card.candle_chart(
        "EUR/USD", bars, "H1",
        zones=[{"low": bars[10].low, "high": bars[10].high, "color": white_card.AMBER_T, "label": "зона",
                "start": 10, "end": 20}],
        legs=[{"i0": 5, "p0": bars[5].low, "i1": 30, "p1": bars[30].high, "color": white_card.BLUE, "dash": True}],
        dots=[{"index": 30, "price": bars[30].high, "color": white_card.RED, "text": "точка"}],
        vlines=[{"index": 40, "color": white_card.BLUE, "label": "пробой"}],
        legend=[(white_card.BLUE, "семейство 1"), (white_card.RED, "семейство 2", True)],
        extra_slots=6))
    assert full.width == plain.width and full.height == plain.height + 40 + 60
    assert not white_card.is_dark(full)


def test_last_ltf_index_points_to_last_m15_of_the_hour():
    h1 = _bars(10)
    m15 = _bars(40, minutes=15)
    i = white_card.last_ltf_index(m15, h1, h1[2].dt)
    assert m15[i].dt == (datetime.fromisoformat(h1[2].dt) + timedelta(minutes=45)).strftime("%Y-%m-%d %H:%M:%S")
    assert white_card.last_ltf_index(m15, h1, m15[5].dt) == 5   # не час H1 — та же свеча


def test_daily_high_low_native_white():
    import daily_high_low as dhl
    bars = _bars(80)
    by_tf = {"H1": bars}
    ev = {"symbol": "EUR/USD", "side": "LONG", "name": "ПРОБОЙ PDH — МАКСИМУМА ПРЕДЫДУЩЕГО ДНЯ",
          "level_kind": "HIGH", "level": max(b.high for b in bars[30:54]), "h1_dt": bars[-1].dt,
          "reference_dt": bars[30].dt, "day_high": max(b.high for b in bars[30:54]),
          "day_low": min(b.low for b in bars[30:54]), "tr1": bars[-1].close + .003,
          "confirm_close": bars[-1].close, "current_price": bars[-1].close}
    im = _img(dhl.render_chart(ev, by_tf))
    assert im.width == 1000 and not white_card.is_dark(im)


def test_daily_high_low_flag_off_old_dark(monkeypatch):
    import daily_high_low as dhl
    monkeypatch.setattr(cfg, "STAGE120_WHITE_NATIVE_ALL", False)
    bars = _bars(80)
    ev = {"symbol": "EUR/USD", "side": "LONG", "name": "ПРОБОЙ PDH", "level_kind": "HIGH", "level": 1.1,
          "h1_dt": bars[-1].dt, "reference_dt": bars[30].dt, "day_high": 1.102, "day_low": 1.098,
          "tr1": 1.104, "confirm_close": bars[-1].close, "current_price": bars[-1].close}
    im = _img(dhl.render_chart(ev, {"H1": bars}))
    assert white_card.is_dark(im)


def test_crt_native_white_without_target():
    import crt_candle_range as crt
    bars = _bars(60)
    e = {"symbol": "EUR/USD", "side": "SHORT", "ref_dt": bars[40].dt, "sweep_dt": bars[45].dt,
         "confirm_dt": bars[47].dt, "low": bars[40].low, "high": bars[40].high,
         "mid": (bars[40].low + bars[40].high) / 2, "sweep_price": bars[45].high, "confirm_price": bars[47].close,
         "amd_match": False}
    im = _img(crt.render_chart(e, {"H1": bars}))
    assert not white_card.is_dark(im)


def test_h4_open_session_wording():
    import h4_open_sweep as h
    assert h._sess({"session": "Нью-Йорк"}) == " · сессия Нью-Йорк"


def test_white_card_compose_on_native_chart():
    bars = _bars()
    chart = white_card.candle_chart("EUR/USD", bars, "H1")
    text = ("🕯 CRT — CANDLE RANGE THEORY · SHORT · КОНТЕКСТ · НЕ ТОРГОВЫЙ СИГНАЛ\n"
            "Пара: EUR/USD\nОтмена / SL: 1.10200\nTR1: 1.09800\n")
    out = white_card.apply("crt", chart, text)
    im = _img(out)
    assert im.width == white_card.W


def test_killer_native_white_legend_rows(monkeypatch):
    import killer_engine as k
    k.reset_memory()
    bars = _bars(60, base=1.1040)
    marks = [{"family": f, "label": k._LABELS[f], "tf": "H1", "color": "#4da3ff", "source": "x",
              "zone": (1.1040, 1.1046), "level": 1.1050, "level_name": "BOS", "htf": True}
             for f in ("structure", "liquidity", "imbalance", "blocks")]
    meta = {"score": 80, "entry": 1.1061, "targets": [1.107, 1.108, 1.109], "invalidation": 1.105,
            "atr": 0.0008, "family_marks": marks, "missing": 1}
    k._PENDING["T"] = {"pair": "EUR/USD", "side": "LONG", "meta": meta, "by_tf": {"H1": bars}, "label": "KILLER-4"}
    tall = _img(k.image_for_alert("T"))
    monkeypatch.setattr(cfg, "STAGE40_KILLER_FAMILY_CHART", False)
    plain = _img(k.image_for_alert("T"))
    assert not white_card.is_dark(tall)
    assert tall.height == plain.height + 4 * 30
    k.reset_memory()
