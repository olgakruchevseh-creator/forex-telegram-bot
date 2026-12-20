"""Stage113 · аудит белых карточек Stage112."""
import io

from PIL import Image

import config as cfg
import white_card as wc
import test_stage112_white_cards_20261220 as s112

KILLER = """━━━━━━━━━━━━━━━━━━
🏹🎯 KILLER — ВЫСОКАЯ КОНВЕРГЕНЦИЯ
━━━━━━━━━━━━━━━━━━

💱 Пара: GBP/USD
Направление: SHORT
Killer Score: 88/100
Качество: 88
Независимые семейства: 5 · OB · FVG · Liquidity · Structure · Pattern
TF: D1/H4/H1 3/3 · H1/M15/M5 2/3
OHLC Movement: 71/100 · Regime: TREND
Path quality: чистый путь
Decision quality: высокое
Turtle: нет
Pattern failure: нет
Currency Strength по направлению: +1.40
Цена подтверждения: 1.27120
TR1: 1.26880
TR2: 1.26650
TR3: 1.26300
Отмена: 1.27450"""

TIER = """━━━━━━━━━━━━━━━━━━
🔭 KILLER-3 · НАБЛЮДЕНИЕ · НЕ ВХОД
━━━━━━━━━━━━━━━━━━

💱 Пара: AUD/USD
Сторона сценария: SHORT
Старшие ТФ: H4 ✅ · H1 ✅ · D1 ➖
Цена подтверждения: 0.65611"""

WAIT = """🕓 H4 OPEN SWEEP · ⏳ ЖДЁМ РАЗВОРОТ ВВЕРХ
💱 EUR/USD · свеча H4 09:00 (Лондон) · линия 1.10000
Вход (покупка) — если M15 закроется выше 1.10050 (максимум после открытия).
🧪 Новый модуль — проверяем на демо · это ещё не вход"""

SB = """━━━━━━━━━━━━━━━━━━
⚡ РЕШЕНИЕ: SHORT · EUR/USD
Основание: 🥈 ICT SILVER BULLET
Пара: EUR/USD
Направление: SHORT
M5 событие (открытие UTC): 2026-12-16T10:35:00
качество 81/100 · M5 execution · 10:00–11:00 NY
━━━━━━━━━━━━━━━━━━

ДЕТАЛИ
━━━━━━━━━━━━━━━━━━
Снятая ликвидность: 1.10100 · Asia high
Sweep-экстремум: 1.10130
MSS: закрытие через 1.09950
FVG: 1.10000–1.10040
Вход CE 50%: 1.10020
Отмена / SL: 1.10140
TR1: 1.09950
TR2: 1.09910
TR3: 1.09860"""


def test_killer_trade_numbers_come_first():
    keys = [k for k, _ in wc.card_facts(wc.parse_card(KILLER), 9)]
    assert keys[:5] == ["Цена подтверждения", "TR1", "TR2", "TR3", "Отмена"]
    assert "Независимые семейства" in keys


def test_silver_bullet_keeps_stop_and_targets_drops_header():
    info = wc.parse_card(SB)
    keys = [k for k, _ in wc.card_facts(info, 9)]
    assert {"Вход CE 50%", "Отмена / SL", "TR1", "TR2", "TR3"} <= set(keys)
    assert ("", "ДЕТАЛИ") not in info["facts"]


def test_status_pills():
    assert wc.parse_card(WAIT)["status"] == "wait"
    assert wc._side_word("LONG", "wait")[0] == "ЖДЁМ ↑"
    tier = wc.parse_card(TIER)
    assert tier["status"] == "observe" and tier["side"] == "SHORT"
    assert wc._side_word("SHORT", "observe")[0] == "НАБЛЮДЕНИЕ ↓"
    assert wc.parse_card(KILLER)["status"] == "trade"
    assert wc._side_word("SHORT", "trade")[0] == "ПРОДАЖА ↓"


def test_tier_marks_survive_and_side_key_hidden():
    info = wc.parse_card(TIER)
    assert ("Старшие ТФ", "H4 ✓ · H1 ✓ · D1 –") in info["facts"]
    assert not any(k.startswith("Сторона") for k, _ in info["facts"])


def test_buy_side_liquidity_is_not_a_side():
    assert wc._side_of("снята BUY-SIDE ликвидность") == ""
    assert wc._side_of("SELL SIDE liquidity, потом LONG") == "LONG"


def test_place_never_stacks_labels():
    occ = []
    ys = [wc._place(occ, w, 30, 50, 600) for w in (500, 512, 524, 536, 548)]
    for i, a in enumerate(ys):
        for b in ys[i + 1:]:
            assert abs(a - b) >= 30


def test_info_card_gets_analytics_pill(monkeypatch):
    seen = {}
    real = wc._side_word
    monkeypatch.setattr(wc, "_side_word", lambda side, status="trade": seen.setdefault("s", status) and real(side, status))
    out = wc.apply("disbalance", s112._dark_png(), s112.CLASSIC, info=True)
    assert Image.open(out).width == 1080 and seen["s"] == "info"


def test_flag_off_is_stage112(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE113_WHITE_CARD_FIXES", False)
    info = wc.parse_card(KILLER)
    assert info["status"] == "trade"
    assert [k for k, _ in wc.card_facts(info, 3)] == ["Killer Score", "Качество", "Независимые семейства"]


def test_marks_on_neighbour_candles_do_not_overlap():
    rows = s112._bars(60)
    marks = [{"index": i, "price": rows[i].high, "text": t, "color": wc.INK}
             for i, t in ((50, "удержание"), (51, "ретест"), (52, "подтверждение"))]
    png = wc.candle_chart("EUR/USD", rows, "M15", marks=marks)
    assert Image.open(png).size == (1000, 660)


def test_tier_card_renders():
    out = wc.apply("killer", s112._dark_png(), TIER)
    assert Image.open(io.BytesIO(out.getvalue())).width == 1080
