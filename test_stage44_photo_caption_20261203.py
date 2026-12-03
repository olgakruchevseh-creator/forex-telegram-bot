"""Stage44: long cards keep a meaningful caption and the full text as a reply."""
import asyncio
import importlib.util
from io import BytesIO

import pytest

import briefing_delivery as bd
import card_caption
import patterns as P
from telegram_presentation import format_trade_card


def _long_pattern_card() -> str:
    p = P.Pattern("Двойное дно", "LONG", "H1", 88, 84,
                  "Два сопоставимых минимума сформированы; последняя свеча впервые закрылась выше линии шеи.",
                  1.08512, "2026-12-02T10:00:00Z")
    extra = ["Старшая фигура: H4 Двойное дно LONG · совпадает",
             "На этой же свече также: BOS вверх, Паттерн 1-2-3",
             "⚠️ Конфликт направлений по паре: H1 Медвежий флаг SHORT"]
    text = P._fmt("EUR/USD", p, "LONG", "ВЫСОКИЙ РИСК · USD · NFP · через 40 мин", {}, extra)
    text += ("\n\n—— контекст соседних модулей ——\n📉 Режим: ОТКАТ, не новый импульс\n"
             "H4 ZigZag: LONG · младшие ТФ за LONG: 2/3\n"
             "Это коррекция внутри старшего движения. Новый тренд отсюда не объявляем.\n"
             "Подтверждают тот же факт: УРОВНИ · ORDER BLOCK\n"
             "Сила валют W1/D1/H4/H1: W1+ · D1= · H4+ · H1− (наблюдение, не запрет)")
    return format_trade_card(text)


def test_compact_caption_fits_and_keeps_decision_lines():
    card = _long_pattern_card()
    assert bd._telegram_len(card) > 1000  # the real-world case that used to split
    caption = card_caption.compact_caption(card)
    assert caption and bd._telegram_len(caption) <= 1000
    for needle in ("⚡ РЕШЕНИЕ", "Паттерн: Двойное дно", "Таймфрейм: H1",
                   "Ключевой уровень: 1.08512", "Новости: ВЫСОКИЙ", "⚠️ Конфликт", card_caption.TAIL):
        assert needle in caption
    # Whole lines only, never a truncated fact.
    assert all(line in card or line in ("", card_caption.TAIL) for line in caption.splitlines())


def test_unstructured_text_returns_none():
    assert card_caption.compact_caption("🧩" * 510) is None


@pytest.mark.skipif(importlib.util.find_spec("telegram") is None, reason="telegram not installed")
def test_trade_card_photo_then_full_text_as_reply(monkeypatch):
    import bot
    sent = []

    class Msg:
        message_id = 777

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
    card = _long_pattern_card()
    asyncio.run(bot._deliver_trade_card(FakeApp(), 1, card, BytesIO(b"png")))
    assert sent[0][0] == "photo" and "Двойное дно" in sent[0][1]  # stage46: in «Основание»
    assert sent[1][0] == "reply" and sent[1][1] == 777
    assert "Факт:" in "".join(item[2] for item in sent[1:])
