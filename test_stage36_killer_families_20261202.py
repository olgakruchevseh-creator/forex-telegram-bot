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
    """Stage37: one row per pair/side/H1, only family rejects, exclusive first touch."""
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    killer_audit._CACHE.clear(); killer_audit._ORDER.clear()
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc).isoformat()
    def row(i, fc, h1, reason="not_enough_independent_families", side="LONG"):
        return {"id": f"c{i}", "recorded_utc": now, "status": "REJECTED", "pair": "EUR/USD", "side": side,
                "h1_dt": h1, "reason": reason, "family_count": fc}
    rows = [row(0, 4, "h0"), row(1, 4, "h0"),            # повтор того же H1 -> 1 случай
            row(2, 4, "h1"), row(3, 3, "h2"),
            row(4, 4, "h3", reason="high_impact_news_veto")]  # другая причина -> не считается
    def out(i, first, rr=1.5):
        return {"id": f"c{i}:outcome", "type": "FORWARD_OUTCOME_6H1", "candidate_id": f"c{i}",
                "verdict": "X", "tr_hit_at_h1": {}, "first_touch_6h1": first, "rr_tr1": rr}
    reviews = [out(0, "TR1"), out(1, "STOP"), out(2, "STOP"), out(3, "SAME_H1"), out(4, "TR1")]
    (tmp_path / "killer_decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "killer_reviews.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reviews))
    text = killer_audit.daily_digest("2026-12-02")
    assert "3 сем.: n=1 · первым TR1 0 · первым стоп 0 · одна H1 1" in text
    assert "4 сем.: n=2 · первым TR1 1 · первым стоп 1 · одна H1 0 · ничего 0 · TR1 50% при безубытке 40%" in text


def test_review_outcome_first_touch_same_window_stage37():
    # TR1 на 4-й H1 (вне старого окна 2 H1), стопа нет -> первым TR1
    class B:
        def __init__(self, dt, h, l): self.dt, self.high, self.low, self.close, self.open = dt, h, l, 1.1, 1.1
    import killer_audit as ka
    bars = [B(f"2026-12-01T{h:02d}:00:00+00:00", 1.1005, 1.0995) for h in range(10, 17)]
    bars[4] = B(bars[4].dt, 1.1035, 1.0995)
    row = {"id": "z1", "status": "REJECTED", "pair": "EUR/USD", "side": "LONG", "h1_dt": bars[0].dt,
           "projection_observe_only": {"entry": 1.1, "invalidation": 1.098, "tr1": 1.103, "tr2": 1.106, "tr3": 1.11}}
    written = []
    orig_tail, orig_write, orig_seen, orig_cc = ka._tail_fields, ka._write, ka._seen, ka.closed_candles
    try:
        ka._tail_fields = lambda *a, **k: [row]  # Stage82: projected reader (F82-1)
        ka._seen = lambda *a, **k: set()
        ka._write = lambda name, d: written.append(d) or True
        ka.closed_candles = lambda b, m: b
        assert ka.review_outcomes({"EUR/USD": {"H1": bars}}) == 1
    finally:
        ka._tail_fields, ka._write, ka._seen, ka.closed_candles = orig_tail, orig_write, orig_seen, orig_cc
    d = written[0]
    assert d["first_touch_6h1"] == "TR1" and d["tr1_h1"] == 4 and d["stop_h1"] is None
    assert d["tr_hit_at_h1"] == {} and d["rr_tr1"] == 1.5


def test_master_keeps_pre_stage36_families_stage37():
    import master_direction as md
    assert md._evidence_family(FIB_SMC) == "liquidity"
    assert ef.families_of(FIB_SMC) == {"smc_fib"}  # KILLER/телеметрия — по заголовку


def test_killer_fib_smc_not_second_vote_when_component_present_stage37():
    assert k._absorb_fib_smc({"smc_fib", "liquidity"}, [FIB_SMC, SWEEP]) == {"liquidity"}
    assert k._absorb_fib_smc({"smc_fib"}, [FIB_SMC]) == {"smc_fib"}
    only_ob = FIB_SMC.replace("Order Block + FVG + снятие ликвидности", "Order Block")
    assert k._absorb_fib_smc({"smc_fib", "liquidity"}, [only_ob, SWEEP]) == {"smc_fib", "liquidity"}


def test_w1_pattern_fact_lifetime_stage37():
    assert k._tf_of("Таймфрейм: W1\n") == "W1"
    assert k._fresh_seconds("W1") == 36 * 3600
