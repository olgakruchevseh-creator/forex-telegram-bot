"""Stage36 (02.12.2026): подсчёт семейств KILLER. Тексты карточек повторяют
реальный формат модулей (сняты с их функций форматирования)."""
import json
import time
from datetime import datetime, timezone

import config as cfg
import evidence_families as ef
import killer_audit
import killer_engine as k

FIB_SMC = """━━━━━━━━━━━━━━━━━━
🧬 FIB + SMC — LONG ПОДТВЕРЖДЁН
━━━━━━━━━━━━━━━━━━

💱 Пара: EUR/USD
Направление: LONG
Импульс: H1 · основное подтверждение: закрытая H1
Маршрут коррекции: LOCAL · H1-свечей: 0
OTE-зона 50.0–70.5%: 1.10000–1.11000
Опорный уровень OTE: 70.5%
SMC-подтверждение: Order Block + FVG + снятие ликвидности
Структурное подтверждение H1: 1.11200
"""

RANGE_EXIT = """━━━━━━━━━━━━━━━━━━
🚀 ВЫХОД ИЗ ФАЗЫ — LONG
━━━━━━━━━━━━━━━━━━

Пара: EUR/USD
Таймфрейм: H1
Направление: LONG
Диапазон: 1.12600–1.13900
Качество: 87/100
"""

ZIGZAG = """━━━━━━━━━━━━━━━━━━
↕️ ZIGZAG — СТРУКТУРА
━━━━━━━━━━━━━━━━━━

Пара: EUR/USD
Направление: LONG
Основное направление: LONG
Таймфреймы: D1 · H4 · H1
Структура H1: бычья
"""

SWEEP = """━━━━━━━━━━━━━━━━━━
💧 СНЯТИЕ ЛИКВИДНОСТИ — LONG
━━━━━━━━━━━━━━━━━━
Пара: EUR/USD
Направление: LONG
"""


def test_fib_smc_is_fib_family_not_liquidity():
    assert ef.families_of(FIB_SMC) == {"smc_fib"}
    # and therefore no longer merges with a real Liquidity Sweep
    assert len(ef.families_of(FIB_SMC) | ef.families_of(SWEEP)) == 2


def test_fib_smc_legacy_flag(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE36_TITLE_FAMILY_FIRST", False)
    assert ef.families_of(FIB_SMC) == {"liquidity"}


def test_range_phase_exit_votes_as_levels_in_killer_only():
    assert k._families(RANGE_EXIT) == {"levels"}
    assert ef.families_of(RANGE_EXIT) == set()  # Master keeps its own named vote


def test_range_phase_flag_off(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE36_RANGE_PHASE_FAMILY", False)
    assert k._families(RANGE_EXIT) == set()


def test_zigzag_h1_fact_is_not_kept_as_d1():
    assert k._tf_of(ZIGZAG) == "H1"
    assert k._fresh_seconds(k._tf_of(ZIGZAG)) == 4 * 3600


def test_explicit_tf_line_still_wins():
    assert k._tf_of(RANGE_EXIT.replace("Таймфрейм: H1", "Таймфрейм: H4")) == "H4"


def test_tf_legacy_flag(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE36_KILLER_TF_CONTRACT", False)
    assert k._tf_of(ZIGZAG) == "D1"


def test_all_existing_title_rules_still_map_by_title():
    for family, marks in ef._TITLE_RULES:
        card = f"━━━━\n🔷 {marks[0]} — LONG\n━━━━\nПара: EUR/USD\nНаправление: LONG\n"
        assert ef.primary_family(card) == family, marks[0]


def test_daily_digest_outcome_by_family_count(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    killer_audit._CACHE.clear(); killer_audit._ORDER.clear()
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc).isoformat()
    rows = [{"id": f"c{i}", "recorded_utc": now, "status": "REJECTED", "pair": "EUR/USD", "side": "LONG",
             "h1_dt": f"h{i}", "reason": "not_enough_independent_families", "family_count": fc}
            for i, fc in enumerate([4, 4, 3])]
    reviews = [{"id": "c0:outcome", "type": "FORWARD_OUTCOME_6H1", "candidate_id": "c0",
                "verdict": "NO_STOP_IN_WINDOW", "tr_hit_at_h1": {"tr1": 2}},
               {"id": "c1:outcome", "type": "FORWARD_OUTCOME_6H1", "candidate_id": "c1",
                "verdict": "STOP_OR_INVALIDATION", "tr_hit_at_h1": {}},
               {"id": "c2:outcome", "type": "FORWARD_OUTCOME_6H1", "candidate_id": "c2",
                "verdict": "AMBIGUOUS_H1", "tr_hit_at_h1": {"tr1": 1}}]
    (tmp_path / "killer_decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "killer_reviews.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reviews))
    text = killer_audit.daily_digest("2026-12-02")
    assert "3 сем.: n=1 · TR1 1 · стоп 1" in text
    assert "4 сем.: n=2 · TR1 1 · стоп 1" in text
