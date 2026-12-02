"""Stage38 (02.12.2026): аудит KILLER после этапов 35–37."""
import json
import time
from datetime import datetime, timezone, timedelta

import config as cfg
import killer_audit
import killer_engine as k


def _level_card(title, side="LONG", direction_label="Направление реакции"):
    icon = "🟢" if side == "LONG" else "🔴"
    return (f"━━━━━━━━━━━━━━━━━━\n{title}\n━━━━━━━━━━━━━━━━━━\n\n💱 Пара: EUR/USD\n"
            f"🧱 Тип: БЫВШЕЕ СОПРОТИВЛЕНИЕ\n📊 Таймфреймы уровня: H4 · H1\n📍 Зона: 1.10000–1.10100\n"
            f"🧭 Класс уровня: РАБОЧИЙ · СВЕЖИЙ\n🧮 Надёжность уровня: 80/100\n"
            f"{icon} {direction_label}: {side}\n🕯 Подтверждение реакции: закрытая H1-свеча\n"
            f"💪 Качество реакции: 80/100\n")


def test_levels_hold_false_break_role_now_vote_as_levels():
    for title in ("📌 УДЕРЖАНИЕ ПОДТВЕРЖДЕНО", "↗️ ЛОЖНЫЙ ПРОБОЙ ПОДДЕРЖКИ", "🔄 СМЕНА РОЛИ УРОВНЯ"):
        assert k._families(_level_card(title)) == {"levels"}, title


def test_levels_source_family_flag_off(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE38_KILLER_SOURCE_FAMILY", False)
    assert k._families(_level_card("📌 УДЕРЖАНИЕ ПОДТВЕРЖДЕНО")) == set()


def test_title_family_still_wins_over_source():
    card = _level_card("⚡ ПРОБОЙ УРОВНЯ", direction_label="Направление пробоя")
    assert k._families(card) == {"levels"}
    sweep = "━━━━\n🧹 СНЯТИЕ ЛИКВИДНОСТИ — LONG\n━━━━\n\n💱 Пара: EUR/USD\nНаправление: LONG\n"
    assert k._families(sweep) == {"liquidity"}


def test_information_or_unknown_card_still_no_family():
    assert k._families("━━━━\n📦 ФАЗА НАКОПЛЕНИЯ\n━━━━\nПара: EUR/USD\nНаправление: LONG\n") == set()


def test_repeated_card_does_not_restart_fact_life():
    k.reset_memory()
    card = _level_card("📌 УДЕРЖАНИЕ ПОДТВЕРЖДЕНО")
    t0 = 1_000_000.0
    k._remember_alerts([card], now=t0)
    k._remember_alerts([card], now=t0 + 900)   # same pending card re-admitted 15 min later
    fact = k._FACT_MEMORY[("EUR/USD", "LONG", "levels")]
    assert fact["seen_at"] == t0
    # after 4 h from the FIRST sighting the fact is gone
    assert k._memory_texts("EUR/USD", "LONG", now=t0 + 4 * 3600 + 60) == []
    k.reset_memory()


def test_fact_time_uses_verified_close(monkeypatch):
    k.reset_memory()
    closed = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    card = _level_card("📌 УДЕРЖАНИЕ ПОДТВЕРЖДЕНО") + "🕐 Время закрытия: 2026-12-02 10:00 · H1 закрыта\n"
    now = (closed + timedelta(minutes=12)).timestamp()
    k._remember_alerts([card], now=now)
    assert k._FACT_MEMORY[("EUR/USD", "LONG", "levels")]["seen_at"] == closed.timestamp()
    k.reset_memory()


def test_event_time_flag_off(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE38_KILLER_EVENT_TIME_FRESHNESS", False)
    k.reset_memory()
    card = _level_card("📌 УДЕРЖАНИЕ ПОДТВЕРЖДЕНО")
    k._remember_alerts([card], now=1_000_000.0)
    k._remember_alerts([card], now=1_000_900.0)
    assert k._FACT_MEMORY[("EUR/USD", "LONG", "levels")]["seen_at"] == 1_000_900.0
    k.reset_memory()


def _bars(n=70, start=1.1, step=.0005):
    from analysis import Candle
    out = []
    for i in range(n):
        o = start + i * step; c = o + step * .8
        out.append(Candle(dt=f"2026-09-{1 + i // 24:02d}T{i % 24:02d}:00:00+00:00",
                          open=o, high=c + .0003, low=o - .0002, close=c))
    return out


def _four_cards():
    return ["━━━━\n↕️ ZIGZAG — СТРУКТУРА\n━━━━\nПара: EUR/USD\nНаправление: LONG\nКачество: 95",
            "━━━━\n🧹 СНЯТИЕ ЛИКВИДНОСТИ — LONG\n━━━━\nПара: EUR/USD\nНаправление: LONG\nКачество: 95",
            "━━━━\n🔄 IMBALANCE — РЕТЕСТ ПОДТВЕРЖДЁН\n━━━━\nПара: EUR/USD\nНаправление: LONG\nКачество: 95",
            "━━━━\n🧱 РЕТЕСТ ORDER BLOCK — LONG\n━━━━\nПара: EUR/USD\nНаправление: LONG\nКачество: 95"]


def test_one_family_short_gets_shadow_gate_but_stays_rejected(monkeypatch):
    import killer_trap_guard
    monkeypatch.setattr(killer_trap_guard, "inspect",
                        lambda *a, **kw: {"blocked": False, "risk": "LOW", "checks": []})
    market = {"EUR/USD": {tf: _bars() for tf in ("H1", "H4", "D1", "M15", "M5")}}
    r = k.evaluate("EUR/USD", "LONG", _four_cards(), market, {"EUR": .2, "USD": 0})
    assert len(r["families"]) == 4
    assert r["eligible"] is False and r["reason"] == "not_enough_independent_families"
    assert r.get("shadow_next_gate")  # some later gate or "eligible"


def test_shadow_not_run_two_families_short(monkeypatch):
    import killer_trap_guard
    monkeypatch.setattr(cfg, "KILLER_TIERS_ENABLED", False)  # Stage39 tiers also shadow 3 families
    monkeypatch.setattr(killer_trap_guard, "inspect",
                        lambda *a, **kw: {"blocked": False, "risk": "LOW", "checks": []})
    market = {"EUR/USD": {tf: _bars() for tf in ("H1", "H4", "D1", "M15", "M5")}}
    r = k.evaluate("EUR/USD", "LONG", _four_cards()[:3], market, {"EUR": .2, "USD": 0})
    assert r["reason"] == "not_enough_independent_families" and "shadow_next_gate" not in r


def test_shadow_flag_off(monkeypatch):
    import killer_trap_guard
    monkeypatch.setattr(cfg, "STAGE38_KILLER_SHADOW_NEXT_GATES", False)
    monkeypatch.setattr(cfg, "KILLER_TIERS_ENABLED", False)
    monkeypatch.setattr(killer_trap_guard, "inspect",
                        lambda *a, **kw: {"blocked": False, "risk": "LOW", "checks": []})
    market = {"EUR/USD": {tf: _bars() for tf in ("H1", "H4", "D1", "M15", "M5")}}
    r = k.evaluate("EUR/USD", "LONG", _four_cards(), market, {"EUR": .2, "USD": 0})
    assert r["reason"] == "not_enough_independent_families" and "shadow_next_gate" not in r


def test_daily_digest_shows_four_families_that_passed_all_other_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    killer_audit._CACHE.clear(); killer_audit._ORDER.clear()
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc).isoformat()
    def row(i, h1, gate):
        return {"id": f"c{i}", "recorded_utc": now, "status": "REJECTED", "pair": "EUR/USD", "side": "LONG",
                "h1_dt": h1, "reason": "not_enough_independent_families", "family_count": 4,
                "shadow_next_gate": gate}
    rows = [row(0, "h0", "eligible"), row(1, "h1", "score_below_threshold"), row(2, "h2", "eligible")]
    def out(i, first):
        return {"id": f"c{i}:outcome", "type": "FORWARD_OUTCOME_6H1", "candidate_id": f"c{i}",
                "verdict": "X", "tr_hit_at_h1": {}, "first_touch_6h1": first, "rr_tr1": 0.833}
    reviews = [out(0, "TR1"), out(1, "STOP"), out(2, "STOP")]
    (tmp_path / "killer_decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "killer_reviews.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reviews))
    text = killer_audit.daily_digest("2026-12-02")
    assert "4 сем.: n=3 · первым TR1 1 · первым стоп 2" in text
    assert "4 сем. и прошли бы ВСЕ остальные фильтры: n=2 · первым TR1 1 · первым стоп 1" in text
    assert "безубытке 55%" in text


def test_dead_family_table_removed():
    assert not hasattr(k, "_FAMILIES")
