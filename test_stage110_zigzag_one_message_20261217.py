"""Stage110: аналитическая карточка ZigZag приходит одним сообщением (фото + весь разбор)."""
import asyncio
import itertools
import re
from io import BytesIO
from pathlib import Path

import pytest

import briefing_delivery as bd
import card_caption

HERE = Path(__file__).parent
AUD = (HERE / "fixture_stage110_audusd_zigzag_info.txt").read_text(encoding="utf8")
JPY = (HERE / "fixture_stage47_usdjpy_zigzag_info.txt").read_text(encoding="utf8")


@pytest.mark.parametrize("card", [AUD, JPY])
def test_real_cards_fit_without_losing_a_number(card):
    caption, dropped = card_caption.build_zigzag_single(card)
    assert dropped == [] and bd._telegram_len(caption) <= 1024
    assert "ответом на это фото" not in caption
    assert caption.startswith("📖 АНАЛИТИКА · НЕ ТОРГОВЫЙ СИГНАЛ\n↕️ ZIGZAG — ОТКАТ ПРОДОЛЖАЕТСЯ · НАБЛЮДЕНИЕ")
    assert set(re.findall(r"\d+\.\d+", card)) <= set(re.findall(r"\d+\.\d+", caption))
    assert next(l for l in card.splitlines() if l.startswith("🕐")) in caption


def test_exact_facts_of_the_audusd_card():
    caption, _ = card_caption.build_zigzag_single(AUD)
    for needle in ("Направление: ЛОНГ · основное: ШОРТ", "Максимум: 0.65398 · минимум: 0.63755",
                   "ещё около 3 закр. H1 (по 10 прошлым волнам)", "H4: медвежья (LH + LL) · импульс / тренд вниз · ADX 48",
                   "3/3 масштаба · качество 95/100", "+5.7%", "B/A 0.51 · C/A 1.89", "W1 B ↑ · H4 5 ↓"):
        assert needle in caption


def test_unknown_line_is_kept_and_other_cards_are_untouched():
    caption, _ = card_caption.build_zigzag_single(AUD.replace("Факт:", "⚠️ Новая строка: 7\nФакт:"))
    assert "⚠️ Новая строка: 7" in caption
    assert card_caption.build_zigzag_single("📖 АНАЛИТИКА\n📅 РИТМ НЕДЕЛИ — КОНТЕКСТ\nПара: AUD/USD") is None
    assert card_caption.build_zigzag_single("⚡ РЕШЕНИЕ: ЛОНГ · AUD/USD\nДЕТАЛИ\n↕️ ZIGZAG — ОТКАТ ЗАВЕРШЁН") is None
    assert card_caption.build_zigzag_single(AUD + "x" * 1100) is None      # не влезло → прежний путь


def test_longest_optional_lines_always_fit():
    extra = ["Граница отмены волновой гипотезы: 0.63755 · НЕ торговый стоп",
             "A–B–C H1 после предполагаемого 1–5: ПОХОЖА НА РАСШИРЕННЫЙ ФЛЭТ · B/A 1.21 · C/A 1.44",
             "A–B–C: выраженная асимметрия длительности A и C",
             "A–B–C: экстремумы подтверждены ZigZag; внутренняя волновая форма не доказана",
             "Волна 3 короче волны 1: волна 5 не может уйти дальше 0.66123 (иначе 3 станет самой короткой)"]
    base = AUD.replace("ADX 48", "ADX 48 · расходится со структурой (EMA/ADX запаздывает)").replace(
        "ЗИГЗАГ-ПОДОБНАЯ", "C НЕ ВЫШЛА ЗА КОНЕЦ A · ЗИГЗАГ НЕ ПОДТВЕРЖДЁН").replace(
        "W1 предполагаемая B ↑", "W1 предполагаемая A–B–C ↑ · D1 предполагаемая A–B–C ↓")
    for n in range(len(extra) + 1):
        for combo in itertools.combinations(extra, n):
            card = base.replace("Волна 5: возм", "\n".join(combo) + "\nВолна 5: возм")
            built = card_caption.build_zigzag_single(card)
            assert built is not None and bd._telegram_len(built[0]) <= 1024
            for needle in ("НЕ ТОРГОВЫЙ СИГНАЛ", "Факт:", "Максимум:", "Эллиотт: гипотеза, не сигнал"):
                assert needle in built[0]


@pytest.mark.parametrize("enabled,expected", [(True, ["photo"]), (False, ["photo", "reply"])])
def test_bot_sends_one_message(monkeypatch, enabled, expected):
    pytest.importorskip("telegram")
    import bot
    sent = []

    class Msg:
        message_id = 5

    class FakeBot:
        async def send_photo(self, **kw):
            sent.append(("photo", kw["caption"]))
            return Msg()

        async def send_message(self, **kw):
            sent.append(("reply", kw["text"]))
            return Msg()

    class FakeApp:
        bot = FakeBot()

    monkeypatch.setattr(bot.cfg, "STAGE110_ZIGZAG_ONE_MESSAGE", enabled)
    asyncio.run(bot._deliver_info_card(FakeApp(), 1, AUD, BytesIO(b"png")))
    assert [s[0] for s in sent] == expected
    if enabled:
        assert "Эллиотт H1:" in sent[0][1] and "🕐 Время закрытия: 17.12.2026 · 09:00" in sent[0][1]
