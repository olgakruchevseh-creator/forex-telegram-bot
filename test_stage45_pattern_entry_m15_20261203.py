"""Stage45: H4 context → H1 pattern card → M15 entry trigger."""
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import pattern_entry_m15 as M
import patterns as P
from analysis import Candle

T0 = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)  # Monday, all bars long closed


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _series(start, minutes, closes, spread=0.0006):
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        out.append(Candle(_iso(start + timedelta(minutes=minutes * i)), o,
                          max(o, c) + spread / 2, min(o, c) - spread / 2, c))
        prev = c
    return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "PATTERN_M15_ENTRY_MODE", "send")
    monkeypatch.setattr(cfg, "PATTERN_M15_REQUIRE_H4", True)
    # H1: decline, base, breakout to 1.1000 on the last (confirmation) bar.
    h1 = _series(T0, 60, [1.1050 - 0.0004 * i for i in range(15)]
                 + [1.0990, 1.0985, 1.0992, 1.0988, 1.0994, 1.1000])
    level = 1.0995
    pattern = P.Pattern("Двойное дно", "LONG", "H1", 88, 84, "факт", level, h1[-1].dt)
    h4 = _series(T0 - timedelta(hours=4 * 40), 240, [1.10 + 0.0003 * (i % 7) for i in range(40)])
    by_tf = {"H1": h1, "H4": h4, "M15": []}
    monkeypatch.setattr(M, "_h4_against", lambda by_tf, side: False)
    watch = M.register("EUR/USD", pattern, by_tf)
    assert watch and watch["zone_low"] < level < watch["zone_high"]
    confirmed = M._parse(watch["confirmed_at"])
    return {"by_tf": by_tf, "watch": watch, "level": level, "confirmed": confirmed}


def _m15(env, closes, spread=0.0004):
    return _series(env["confirmed"], 15, closes, spread)


def _now_after(bars, minutes=3):
    return M._parse(bars[-1].dt) + timedelta(minutes=15 + minutes)


def test_retest_then_bullish_m15_break_is_entry(env):
    bars = _m15(env, [1.1004, 1.1000, 1.0996, 1.0995, 1.1003])
    env["by_tf"]["M15"] = bars
    verdict = M.evaluate(env["watch"], env["by_tf"], _now_after(bars))
    assert verdict["state"] == "ENTRY"
    assert verdict["stop"] < min(b.low for b in bars[2:])  # below the retest swing
    assert verdict["stop"] > env["watch"]["invalidation"]  # tighter than the H1 figure stop


def test_trigger_on_older_bar_is_missed_not_late_entry(env):
    bars = _m15(env, [1.1004, 1.1000, 1.0996, 1.0995, 1.1003, 1.1004])
    env["by_tf"]["M15"] = bars
    assert M.evaluate(env["watch"], env["by_tf"], _now_after(bars))["state"] == "MISSED"


def test_no_retest_and_runaway(env):
    bars = _m15(env, [1.1010, 1.1030, 1.1060, 1.1090])
    env["by_tf"]["M15"] = bars
    assert M.evaluate(env["watch"], env["by_tf"], _now_after(bars))["state"] == "RAN_AWAY"


def test_h1_close_beyond_invalidation_cancels(env):
    inval = env["watch"]["invalidation"]
    extra = Candle(_iso(env["confirmed"]), 1.0990, 1.0992, inval - 0.0020, inval - 0.0010)
    env["by_tf"]["H1"] = env["by_tf"]["H1"] + [extra]
    env["by_tf"]["M15"] = _m15(env, [1.0990, 1.0980])
    verdict = M.evaluate(env["watch"], env["by_tf"], env["confirmed"] + timedelta(hours=2))
    assert verdict["state"] == "CANCELLED" and verdict["reason"] == "h1_close_beyond_invalidation"


def test_h4_against_blocks_entry(env, monkeypatch):
    monkeypatch.setattr(M, "_h4_against", lambda by_tf, side: True)
    bars = _m15(env, [1.1004, 1.1000, 1.0996, 1.0995, 1.1003])
    env["by_tf"]["M15"] = bars
    verdict = M.evaluate(env["watch"], env["by_tf"], _now_after(bars))
    assert verdict["state"] == "CANCELLED" and verdict["reason"] == "h4_structure_against"


def test_process_send_vs_observe_and_cooldown(env, monkeypatch):
    bars = _m15(env, [1.1004, 1.1000, 1.0996, 1.0995, 1.1003])
    env["by_tf"]["M15"] = bars
    market = {"EUR/USD": env["by_tf"]}
    now = _now_after(bars)
    texts = M.process(market, now)
    assert len(texts) == 1 and "🎯 ВХОД M15" in texts[0] and "Стоп M15:" in texts[0]
    assert M.stats().get("ENTRY") == 1
    # Observe mode: evaluated and journalled, nothing sent.
    monkeypatch.setattr(cfg, "PATTERN_M15_ENTRY_MODE", "observe")
    state = M._load(); state["last_entry"] = {}; M._save(state)
    M.register("EUR/USD", P.Pattern("Двойное дно", "LONG", "H1", 88, 84, "факт",
                                    env["level"], env["by_tf"]["H1"][-1].dt), env["by_tf"])
    assert M.process(market, now) == []
    assert M.stats().get("ENTRY") == 2


def test_off_mode_registers_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "PATTERN_M15_ENTRY_MODE", "off")
    p = P.Pattern("Двойное дно", "LONG", "H1", 88, 84, "факт", 1.1, "2026-11-02T10:00:00Z")
    assert M.register("EUR/USD", p, {}) is None
    assert M.process({}) == []


def test_candles_and_m15_cards_are_not_watched(env):
    candle = P.Pattern("Бычье поглощение", "LONG", "H1", 80, 78, "факт", 1.0995, env["by_tf"]["H1"][-1].dt)
    junior = P.Pattern("Двойное дно", "LONG", "M15", 80, 78, "факт", 1.0995, env["by_tf"]["H1"][-1].dt)
    assert M.register("EUR/USD", candle, env["by_tf"]) is None
    assert M.register("EUR/USD", junior, env["by_tf"]) is None


def test_delivered_pattern_card_starts_watch(env):
    state = M._load(); state["watches"] = {}; M._save(state)
    p = P.Pattern("Двойное дно", "LONG", "H1", 88, 84, "факт", env["level"], env["by_tf"]["H1"][-1].dt)
    P._PENDING_CARDS["card-text"] = ("EUR/USD", p, env["by_tf"])
    P.mark_card_delivered("card-text")
    assert len(M._load()["watches"]) == 1


# ─────────── stage45b: cards of every module ───────────

KILLER = """━━━━━━━━━━━━━━━━━━
🏹🎯 KILLER — ВЫСОКАЯ КОНВЕРГЕНЦИЯ
━━━━━━━━━━━━━━━━━━

💱 Пара: EUR/USD
Направление: LONG
Killer Score: 84/100
TF: D1/H4/H1 3/3 · H1/M15/M5 2/3
Цена подтверждения: 1.10000
TR1: 1.10300
Отмена: 1.09800"""

ORDER_BLOCK = """🧱 РЕТЕСТ ORDER BLOCK
Пара: GBP/JPY
Направление: SHORT
Зона Order Block: 191.250–191.480
Цена закрытия: 191.100"""

M5_CARD = """ICT SILVER BULLET
Пара: EUR/USD
Направление: LONG
TF: M5
Вход CE 50%: 1.10000
Отмена / SL: 1.09900"""


def test_parse_killer_order_block_and_skip_m5():
    k = M.parse_card(KILLER)
    assert (k["pair"], k["side"], k["tf"], k["level"], k["invalidation"]) == ("EUR/USD", "LONG", "H1", 1.1, 1.098)
    ob = M.parse_card(ORDER_BLOCK)
    assert ob["side"] == "SHORT" and ob["zone"] == (191.25, 191.48) and ob["invalidation"] is None
    assert M.parse_card(M5_CARD) is None  # already an M15/M5 entry


def test_register_from_card_uses_card_invalidation_or_atr_fallback(env):
    market = {"EUR/USD": env["by_tf"]}
    w = M.register_from_card(KILLER, market)
    assert w["invalidation"] == 1.098 and w["inval_source"] == "из карточки"
    assert w["zone_low"] < 1.1 < w["zone_high"]
    wrong_side = KILLER.replace("Отмена: 1.09800", "Отмена: 1.10500")
    w2 = M.register_from_card(wrong_side, market)
    assert w2["invalidation"] < w2["zone_low"] and "расчётная" in w2["inval_source"]
    assert len(M._load()["watches"]) == 1  # one watch per pair+side


def test_pattern_cards_are_not_double_registered(env):
    assert M.register_from_card("━━\n🧩 ПАТТЕРН ПОДТВЕРЖДЁН\nПара: EUR/USD\nНаправление: LONG",
                                {"EUR/USD": env["by_tf"]}) is None
