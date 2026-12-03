"""Stage46: one signal = one Telegram thread (photo + one reply with Navigator)."""
import asyncio
import importlib.util
from io import BytesIO
from pathlib import Path

import pytest

import briefing_delivery as bd
import card_caption
import signal_navigator
from telegram_presentation import format_trade_card

_RAW = (Path(__file__).parent / "fixture_stage46_nzdusd_belt_hold.txt").read_text(encoding="utf8").splitlines()
SOURCE = "\n".join(_RAW[23:46])     # detector card as it left signal_context
NAV = "\n".join(_RAW[47:98])        # Navigator companion


def _thread():
    return card_caption.build_thread(format_trade_card(SOURCE), NAV)


def test_header_names_the_figure():
    disp = format_trade_card(SOURCE)
    assert "Основание: 🧩 Медвежий Belt Hold" in disp
    assert "Основание: 🧩 ПАТТЕРН ПОДТВЕРЖДЁН" not in disp


def test_caption_is_short_and_has_decision_facts():
    caption, _ = _thread()
    assert bd._telegram_len(caption) <= 1000
    for needle in ("⚡ РЕШЕНИЕ: 🔴 ШОРТ · NZD/USD", "Медвежий Belt Hold", "Качество 75/100",
                   "Статус Навигатора:", "Цена закрытия: 0.53955", "Ключевой уровень: 0.54052",
                   "🎯 TR1 (H1 ATR): 0.53866", "Новости: средний риск", card_caption.THREAD_TAIL):
        assert needle in caption


def test_reply_does_not_repeat_caption_and_carries_navigator():
    caption, reply = _thread()
    shared = {l.strip() for l in caption.splitlines() if l.strip()} & \
             {l.strip() for l in reply.splitlines() if l.strip()}
    assert not shared, shared
    assert reply.count("⚡ РЕШЕНИЕ") == 0 and "ДЕТАЛИ" not in reply
    assert "Факт: Сильная медвежья свеча" in reply
    assert "🧭 НАВИГАТОР СОПРОВОЖДАЕТ СИГНАЛ" in reply
    assert "Путь от старта до TR1 пройден" not in reply  # equal to «Общий маршрут» here
    assert "Текущая цена:" not in reply


def test_degenerate_time_range_is_one_value():
    lines = signal_navigator._time_horizon_lines(
        {"label": "локальной реакции", "low": 3, "high": 3, "end_low": "18:00", "end_high": "18:00", "samples": 10})
    assert "около 3 закрытых H1" in lines[0] and "3–3" not in lines[0]
    assert "около 18:00" in lines[1]


def test_ote_beyond_key_level_is_flagged():
    class Ctx:
        ote_low, ote_high = 0.54169, 0.54232
    assert signal_navigator._ote_beyond_source_level(Ctx, "SHORT", [SOURCE]) == ("ключевым", 0.54052)
    class Ok:
        ote_low, ote_high = 0.53990, 0.54030
    assert signal_navigator._ote_beyond_source_level(Ok, "SHORT", [SOURCE]) is None


@pytest.mark.skipif(importlib.util.find_spec("telegram") is None, reason="telegram not installed")
def test_photo_then_single_reply_with_navigator(monkeypatch):
    import bot
    sent = []

    class Msg:
        message_id = 901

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
    inline = asyncio.run(bot._deliver_trade_card(FakeApp(), 1, SOURCE, BytesIO(b"png"), companion_text=NAV))
    assert inline is True
    assert [item[0] for item in sent] == ["photo", "reply"]
    assert sent[1][1] == 901 and "🧭 НАВИГАТОР" in sent[1][2]


def test_bot_skips_separate_navigator_when_inline():
    src = (Path(__file__).parent / "bot.py").read_text(encoding="utf8")
    i = src.index("if navigator_inline:")
    assert src.index("_mark_navigator_inline_delivered(state, nav_text, source_event_id)", i) < \
        src.index("_enqueue_navigator(state, nav_text, source_event_id)", i)
