"""Stage47: photo + reply must never tear a card apart or lose its safety label."""
from pathlib import Path

import pytest

import briefing_delivery as bd
import card_caption

SEP = "━━━━━━━━━━━━━━━━━━"
STAMP = "🕐 Время закрытия: 03.12.2026 · 17:00 (Europe/Amsterdam) · H1 закрыта"
ZIGZAG = (Path(__file__).parent / "fixture_stage47_usdjpy_zigzag_info.txt").read_text(encoding="utf8")

INFO = "📖 АНАЛИТИКА · НЕ ТОРГОВЫЙ СИГНАЛ\n"
IMBALANCE = INFO + "\n".join([SEP, "📍 IMBALANCE — НОВАЯ FVG · ЗОНА ИНТЕРЕСА", SEP, "", "Пара: EUR/USD",
    "Таймфрейм: H1", "Направление: LONG", "Классификация FVG: BISI", "Structural shift: обычный FVG без повышенного structural-веса",
    "Зона FVG: 1.08310–1.08390", "Состояние: ACTIVE", "Жизненный цикл: NEW", "Тестов зоны: 0",
    "Согласованные ТФ: H4 · H1", "Разница силы валют: +0.42", "Размер FVG: 0.61 ATR · импульс: 1.80 ATR",
    "Заполнение зоны: 0%", "Подтверждение зоны: —", "Качество: 71/100", "Уверенность модели: 64%", "",
    "Факт: Трёхсвечная неэффективность сформирована закрытой свечой и подтверждена направлением таймфреймов.", STAMP] * 1)
CRT = INFO + "\n".join([SEP, "🕯 CRT — CANDLE RANGE THEORY · SHORT · КОНТЕКСТ · НЕ ТОРГОВЫЙ СИГНАЛ", SEP, "",
    "💱 Пара: GBP/USD", "📊 Рабочий диапазон: H1", "Направление: SHORT 🔴", "📦 CRT Range: 1.26010–1.26550",
    "50% диапазона: 1.26280", "🧹 Манипуляция: снят максимум до 1.26610",
    "✅ Подтверждение: возврат + displacement через 50% · 1.26240",
    "Фаза: P3_DELIVERY_CONFIRMED · возврат внутрь 80% · sweep 11% диапазона",
    "🎯 Противоположная граница CRT: 1.26010", "Вход: 1.26240", "Отмена: 1.26640", "TR1: 1.26010",
    "Риск/цель до границы CRT: 1:0.58", "🔗 Связка AMD: нет", "Разница силы валют: -0.31", "Качество: 66/100",
    "Уверенность модели: 58%", "",
    "Факт: геометрия CRT подтверждена, но риск/цель до собственной TR1 недостаточен — только наблюдение.", STAMP])
WEEKLY = INFO + "\n".join(["📅 РИТМ НЕДЕЛИ — КОНТЕКСТ", SEP, "Пара: AUD/USD", "Фаза: РАСШИРЕНИЕ",
    "Направление: ЛОНГ"] + [f"Поле {i}: значение номер {i} " + "x" * 60 for i in range(18)] + [
    "Факт: это недельный контекст и вероятностная проекция, а не самостоятельный сигнал на вход.",
    "⚠️ РАННИЙ КАНДИДАТ — НЕ ВХОД. Финальное H4/структурное подтверждение ещё не получено.", STAMP])
KILLER3 = "\n".join([SEP, "🔭 KILLER-3 · НАБЛЮДЕНИЕ · НЕ ВХОД", SEP, "", "💱 Пара: USD/JPY",
    "Сторона сценария: SHORT", "Сошлись семейства (H1 и старше): 3 из 5 · Структура · Ликвидность · Паттерны",
    "До полного KILLER не хватает: 2", "Старшие ТФ: H4 ✅ · H1 ✅ · D1 ❌", "M15/M5: подтверждают (на решение не влияют)",
    "Балл модели: 71/100 · порог KILLER-3: 68 · полного KILLER: 84", "Цена подтверждения: 160.210",
    "Ориентир TR1: 159.880 · TR2: 159.400", "Уровень отмены сценария: 160.640 · TR1/риск 0.77", "",
    "Ловушки, новости, поздний вход и исчерпанный маршрут проверены так же, как у полного KILLER.",
    "Это наблюдение, а не вход: сигнал к сделке — полный KILLER или подтверждённая карточка модуля.", STAMP])

CARDS = {"zigzag": ZIGZAG, "imbalance": IMBALANCE, "crt": CRT, "weekly": WEEKLY, "killer3": KILLER3}


def _lines(text):
    return [l.strip() for l in text.splitlines() if l.strip() and not card_caption._is_sep(l)]


@pytest.mark.parametrize("name", sorted(CARDS))
def test_no_card_is_torn(name):
    text = CARDS[name]
    caption, reply = card_caption.build_thread(text)
    assert bd._telegram_len(caption) <= 1000
    # Banner(s) are ON the photo, first.
    banner = card_caption._banner_lines(text.splitlines())
    assert banner and caption.splitlines()[:len(banner)] == banner
    # Every fact of the card is in the caption OR the reply; nothing vanishes.
    both = set(_lines(caption)) | set(_lines(reply))
    missing = [l for l in _lines(text) if l not in both]
    assert not missing, missing
    # Nothing printed twice.
    assert not (set(_lines(caption)) & set(_lines(reply)))
    # Pair and side are on the photo; observation cards don't promise escort.
    assert any(l.startswith(("Пара:", "💱 Пара:")) for l in caption.splitlines())
    assert card_caption.OBS_TAIL in caption and "сопровождение" not in caption


def test_zigzag_photo_is_labelled_not_a_bare_short():
    caption, reply = card_caption.build_thread(ZIGZAG)
    assert caption.startswith("📖 АНАЛИТИКА · НЕ ТОРГОВЫЙ СИГНАЛ\n↕️ ZIGZAG — ОТКАТ ПРОДОЛЖАЕТСЯ · НАБЛЮДЕНИЕ")
    for needle in ("Основное направление: ЛОНГ", "Факт: H1 подтвердил откат ШОРТ", "Последний максимум: 161.481"):
        assert needle in caption
    assert reply.startswith("📋 РАЗБОР · USD/JPY")


def test_safety_lines_survive_on_photo():
    caption, _ = card_caption.build_thread(WEEKLY)
    assert "⚠️ РАННИЙ КАНДИДАТ — НЕ ВХОД" in caption
    caption, _ = card_caption.build_thread(CRT)
    assert "НЕ ТОРГОВЫЙ СИГНАЛ" in caption.splitlines()[1]


def test_fit_lines_whole_lines_utf16_and_disclaimer():
    lines = ["🔄 H1 · ПЕРЕСМОТР", "Пара: EUR/USD"] + [f"🟢 строка {i} " + "я" * 80 for i in range(20)] + \
            ["Информационный вероятностный сценарий, не торговый сигнал."]
    text = "\n".join(lines)
    out = card_caption.fit_lines(text, 1000, keep_first=2)
    assert bd._telegram_len(out) <= 1000
    assert set(out.splitlines()) <= set(lines)          # no torn line
    assert out.splitlines()[:2] == lines[:2]
    assert out.splitlines()[-1] == lines[-1]            # disclaimer kept


def test_projection_compact_caption_never_cuts_a_line():
    import session_projection_reports as spr
    text = "\n".join(["🔭 ЭХО — ПРОГНОЗ ДО СЛЕДУЮЩЕЙ СЕССИИ"] +
                     [f"Ожидаемая зона {i}: 1.0{i:04d}–1.1{i:04d} " + "ж" * 90 for i in range(15)])
    out = spr.compact_photo_caption({"text": text}, "echo")
    assert bd._telegram_len(out) <= 1000
    src = set(text.splitlines()) | {"⚠️ Информационный сценарий, не торговый сигнал."}
    assert set(out.splitlines()) <= src
    assert out.endswith("не торговый сигнал.")


def test_bot_info_card_is_one_thread(monkeypatch):
    pytest.importorskip("telegram")
    import asyncio
    from io import BytesIO
    import bot
    sent = []

    class Msg:
        message_id = 77

    class FakeBot:
        async def send_photo(self, **kw):
            sent.append(("photo", kw["caption"]))
            return Msg()

        async def send_message(self, **kw):
            sent.append(("reply", kw["reply_parameters"].message_id, kw["text"]))
            return Msg()

    class FakeApp:
        bot = FakeBot()

    monkeypatch.setattr(bot, "localize_telegram", lambda x: x)
    monkeypatch.setattr(bot.cfg, "STAGE110_ZIGZAG_ONE_MESSAGE", False)  # запасной путь: фото + ответ
    raw = ZIGZAG.split("\n", 1)[1]  # bot itself adds the «📖 АНАЛИТИКА» label
    asyncio.run(bot._deliver_info_card(FakeApp(), 1, "📖 АНАЛИТИКА · НЕ ТОРГОВЫЙ СИГНАЛ\n" + raw, BytesIO(b"png")))
    assert [s[0] for s in sent] == ["photo", "reply"] and sent[1][1] == 77
    assert sent[0][1].startswith("📖 АНАЛИТИКА · НЕ ТОРГОВЫЙ СИГНАЛ")
    assert "↕️ ZIGZAG" in sent[0][1] and "↕️ ZIGZAG" not in sent[1][2]
