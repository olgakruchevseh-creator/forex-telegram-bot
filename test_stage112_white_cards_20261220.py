"""Stage112 · белые карточки сигнальных модулей + правки аудита Stage111."""
import io
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PIL import Image

import config as cfg
import white_card as wc
import session_chart_white as scw
from analysis import Candle


def _bars(n=60, hours=1, end=datetime(2026, 12, 16, 12, tzinfo=timezone.utc), seed=3):
    r = random.Random(seed)
    p, out = 1.1, []
    for i in range(n):
        t = end - timedelta(hours=hours * (n - 1 - i))
        o = p
        c = o + r.gauss(0, .0006)
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), o, max(o, c) + .0002, min(o, c) - .0002, c))
        p = c
    return out


def _dark_png():
    im = Image.new("RGB", (1200, 720), "#10131d")
    from PIL import ImageDraw
    d = ImageDraw.Draw(im)
    d.rectangle((100, 100, 200, 300), fill="#37d67a")
    d.rectangle((300, 100, 400, 300), fill="#ff5c6c")
    d.text((50, 650), "BOS", fill="#f1f5fb")
    out = io.BytesIO()
    im.save(out, "PNG")
    out.seek(0)
    out.name = "dark.png"
    return out


CLASSIC = """━━━━━━━━━━━━━━━━━━
⚖️ ДИСБАЛАНС ПОДТВЕРЖДЁН
━━━━━━━━━━━━━━━━━━

Пара: EUR/USD
Таймфрейм импульса: H1
Направление: SHORT
Зона импульса: 1.12000–1.12100
Подтверждение зоны: —
Оценка сценария: 76/100 · эвристика
Факт: продавцы создали смещение вниз."""

EMOJI = """🕓 H4 OPEN SWEEP · ПОКУПКА 🟢
💱 EUR/USD · свеча H4 09:00 (Лондон)
📏 Линия открытия H4: 1.10000
▶️ Вход: 1.10030 (закрытие M15 10.12 10:00)
🧪 Новый модуль — проверяем на демо
🕐 10.12 10:00 (Europe/Amsterdam) · M15 закрыта"""


def test_parse_classic_card():
    info = wc.parse_card(CLASSIC)
    assert info["symbol"] == "EUR/USD" and info["side"] == "SHORT" and info["tf"] == "H1"
    keys = [k for k, _ in info["facts"]]
    assert "Зона импульса" in keys
    assert "Направление" not in keys and "Оценка сценария" not in keys and "Подтверждение зоны" not in keys
    assert info["explain"] == ["продавцы создали смещение вниз."]


def test_parse_emoji_card_keeps_time_colon():
    info = wc.parse_card(EMOJI)
    assert info["side"] == "LONG" and info["symbol"] == "EUR/USD"
    assert ("", "свеча H4 09:00 (Лондон)") in info["facts"]           # 09:00 не ключ
    assert ("Линия открытия H4", "1.10000") in info["facts"]
    assert ("Вход", "1.10030 (закрытие M15 10.12 10:00)") in info["facts"]
    assert info["when"].startswith("10.12 10:00")
    assert not any("проверяем на демо" in v for _, v in info["facts"])


def test_lighten_turns_background_white_and_keeps_hue():
    img = wc.lighten(Image.open(_dark_png()))
    assert img.getpixel((5, 5)) == (255, 255, 255)
    g = img.getpixel((150, 200))
    r = img.getpixel((350, 200))
    assert g[1] > g[0] and g[1] > g[2] and sum(g) < 600       # зелёный остался зелёным и не бледный
    assert r[0] > r[1] and r[0] > r[2]                         # красный остался красным


def test_apply_builds_white_card():
    out = wc.apply("disbalance", _dark_png(), CLASSIC)
    img = Image.open(out)
    assert img.width == 1080 and img.getpixel((5, 5)) == (0xf1, 0xf1, 0xef)
    assert out.name.endswith(".png")


def test_apply_is_idempotent_and_skips_native_white():
    once = wc.apply("disbalance", _dark_png(), CLASSIC)
    assert wc.apply("disbalance", once, CLASSIC) is once
    src = _dark_png()
    assert wc.apply("rejection_block_d1", src, CLASSIC) is src


def test_apply_falls_back_on_broken_image():
    bad = io.BytesIO(b"chart")
    assert wc.apply("patterns", bad, CLASSIC) is bad


def test_flag_off_returns_original(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE112_WHITE_MODULE_CARDS", False)
    src = _dark_png()
    assert wc.apply("disbalance", src, CLASSIC) is src


def test_lighten_only_for_briefing():
    out = wc.lighten_only(_dark_png())
    assert Image.open(out).getpixel((5, 5)) == (255, 255, 255)


def _by_tf():
    h1 = _bars(120)
    m5 = _bars(80, hours=1 / 12)
    return {"H1": h1, "M15": _bars(80, hours=.25), "M5": m5}


def _white_png(buf):
    img = Image.open(buf)
    return img.getpixel((3, 3)) == (255, 255, 255) and img.width == 1000


def test_native_charts_for_former_matplotlib_modules():
    import fib_smc, poc_profile, breaker_block, silver_bullet_ict, smart_money_62_26
    import ats_reversal_point, order_block, liquidity_sweep
    by_tf = _by_tf()
    c = by_tf["H1"][-1].close
    S = "EUR/USD"
    charts = [
        fib_smc.render_chart({"symbol": S, "side": "LONG", "zone_low": c - .002, "zone_high": c - .001,
                              "fvg_ote_low": c - .0018, "fvg_ote_high": c - .0014, "ob_ok": True,
                              "ob_low": c - .0025, "ob_high": c - .002, "bos_level": c + .001, "close": c}, by_tf),
        poc_profile.render_chart({"symbol": S, "side": "SHORT", "val": c - .001, "vah": c + .0015, "poc": c,
                                  "profile": SimpleNamespace(vwap=c), "close": c}, by_tf),
        breaker_block.render_chart({"symbol": S, "side": "LONG", "tf": "H4", "low": c - .0015, "high": c - .0005,
                                    "source_bos_level": c + .001}, by_tf),
        silver_bullet_ict.render_chart({"symbol": S, "side": "SHORT", "window": "London", "fvg_low": c,
                                        "fvg_high": c + .0004, "liquidity": c + .001, "entry": c + .0002,
                                        "stop": c + .0012, "tr1": c - .0005, "tr2": None, "tr3": None}, by_tf),
        smart_money_62_26.render_chart({"symbol": S, "side": "LONG", "zone_low": c - .002, "zone_high": c - .001,
                                        "fvg_low": 0, "fvg_high": 0, "sweep_level": c - .003,
                                        "mss_level": c + .0008}, by_tf),
        ats_reversal_point.render_chart({"symbol": S, "side": "LONG", "extreme": c - .003, "trigger": c - .0005,
                                         "close": c}, by_tf),
        order_block.render_chart({"symbol": S, "side": "LONG", "tf": "H1", "confirm_tf": "M15", "low": c - .0015,
                                  "high": c - .0008, "bos_level": c + .0006}, by_tf),
        liquidity_sweep.render_chart({"symbol": S, "tf": "M15", "level": c - .002, "direction": "LONG"}, by_tf),
    ]
    assert all(ch is not None and _white_png(ch) for ch in charts)


def test_retest_native_chart(tmp_path):
    import retest_confirmation
    rows = _bars(60)
    path = retest_confirmation.render_retest_chart("EUR/USD", rows, {"level": rows[-1].close, "direction": "LONG",
                                                                     "retest_index": 55, "tf": "M15"},
                                                   str(tmp_path / "r.png"))
    assert Image.open(path).getpixel((3, 3)) == (255, 255, 255)


def test_native_flag_off_keeps_old_matplotlib(monkeypatch):
    pytest.importorskip("matplotlib")
    import order_block
    monkeypatch.setattr(cfg, "STAGE112_WHITE_NATIVE_CHARTS", False)
    by_tf = _by_tf()
    c = by_tf["M15"][-1].close
    buf = order_block.render_chart({"symbol": "EUR/USD", "side": "LONG", "tf": "H1", "confirm_tf": "M15",
                                    "low": c - .0015, "high": c - .0008, "bos_level": c + .0006}, by_tf)
    assert Image.open(buf).width != 1000


@pytest.mark.skipif(__import__("importlib").util.find_spec("telegram") is None, reason="нет python-telegram-bot")
def test_bot_dispatch_wraps_into_white_card(monkeypatch):
    import bot
    import disbalance
    monkeypatch.setattr(disbalance, "image_for_alert", lambda text: _dark_png())
    out = bot._source_image_for(CLASSIC, CLASSIC)
    assert Image.open(out).width == 1080


# ── Stage111: время целей Эхо через выходные ─────────────────────────────────

def test_d1_target_is_next_vendor_close_after_weekend():
    fri = datetime(2026, 12, 11, 20, tzinfo=timezone.utc)
    assert scw._target_time({"tf": "D1", "bar_hours": 24}, fri, 1) == datetime(2026, 12, 14, 20, tzinfo=timezone.utc)
    wed = datetime(2026, 12, 16, 20, tzinfo=timezone.utc)
    assert scw._target_time({"tf": "D1", "bar_hours": 24}, wed, 1) == datetime(2026, 12, 17, 20, tzinfo=timezone.utc)


def test_trading_hours_skip_weekend():
    fri = datetime(2026, 12, 11, 20, tzinfo=timezone.utc)
    # 2 ч до закрытия в пятницу 22:00 + 47 ч закрыто + 2 ч с воскресенья 21:00.
    assert scw._add_trading_hours(fri, 4) == datetime(2026, 12, 13, 23, tzinfo=timezone.utc)
    assert scw._trading_hours(fri, datetime(2026, 12, 13, 23, tzinfo=timezone.utc)) == pytest.approx(4)
