"""Stage48: KILLER audit after the 03.12 journal (355 candidates, 0 passed)."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace

import config as cfg
import decision_journal
import killer_audit
import killer_engine

ROOT = Path(__file__).resolve().parent


def test_flags_present_and_on():
    for name in ("STAGE48_KILLER_NO_DOUBLE_COUNT", "STAGE48_KILLER_DS_SAME_SIDE",
                 "STAGE48_TIER_LINE_ALWAYS", "STAGE48_KILLER_ORIGIN_LINE",
                 "STAGE48_JOURNAL_REAL_PROGRESS"):
        assert getattr(cfg, name) is True


def test_score_uses_once_for_hunter_duplicates():
    src = (ROOT / "killer_engine.py").read_text()
    assert '_once(structure_context.score_delta(structure_ctx,direction),"structure")' in src
    assert '_once(precision_entry.score_delta(precision_ctx),"entry_location_execution")' in src
    assert '_once(demand_supply_context.score_delta(demand_supply_ctx,direction),"demand_supply_pd_array")' in src
    # liquidity residual bonus is a different fact (open target) and stays
    assert "score += liquidity_context.score_delta(liquidity_ctx)" in src


def _once_semantics(delta, fam, origin, families, nodup=True):
    return min(0, delta) if nodup and "hunter" in origin.get(fam, ()) and fam in families else delta


def test_once_semantics_keep_penalties_drop_second_bonus():
    origin = {"structure": {"hunter"}}
    assert _once_semantics(7, "structure", origin, {"structure"}) == 0
    assert _once_semantics(-6, "structure", origin, {"structure"}) == -6
    # a card-only family keeps the context bonus (context was not the family)
    assert _once_semantics(2, "structure", {"structure": {"card"}}, {"structure"}) == 2
    assert _once_semantics(7, "structure", origin, {"structure"}, nodup=False) == 7


def test_demand_supply_side_guard_in_source():
    src = (ROOT / "killer_engine.py").read_text()
    assert "ds_side_ok" in src and "demand_supply_ctx.confirmed and ds_side_ok" in src


def test_tier_line_shows_zero_tiers():
    line = killer_audit._tier_outcome_line([], [])
    assert "KILLER-5: 0" in line and "KILLER-4: 0" in line and "KILLER-3: 0" in line


def test_tier_line_legacy_empty(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE48_TIER_LINE_ALWAYS", False)
    assert killer_audit._tier_outcome_line([], []) == ""


def test_record_attempt_splits_card_and_hunter_families(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    killer_audit._CACHE.clear(); killer_audit._ORDER.clear()
    from analysis import Candle
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 12, 3, 0, tzinfo=timezone.utc)
    h1 = [Candle(dt=(t0 + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"), open=1.1, high=1.101,
                 low=1.099, close=1.1, volume=0) for i in range(30)]
    card = "━━━━\n🧱 ORDER BLOCK — РЕАКЦИЯ\nПара: EUR/USD\nНаправление: LONG\nTF: H1"
    meta = {"eligible": False, "reason": "not_enough_independent_families",
            "families": {"blocks", "structure", "liquidity"}}
    killer_audit.record_attempt("EUR/USD", "LONG", meta, {"H1": h1}, {}, [card], [],
                                datetime(2026, 12, 3, 6, 1, tzinfo=timezone.utc))
    row = json.loads((tmp_path / "killer_decisions.jsonl").read_text().splitlines()[-1])
    assert row["card_families"] == ["blocks"]
    assert row["hunter_only_families"] == ["liquidity", "structure"]


def test_route_snapshot_reads_overall_line_for_tr3():
    nav = ("TR1: 1.10100\nTR2: 1.10200\nTR3: 1.10300\n"
           "Общий маршрут до TR3 пройден: 12%\nПуть от старта до TR1 пройден: 0%\n")
    route = decision_journal.navigator_route_snapshot(nav)
    assert route.get("progress") == 12.0 and route.get("tr1_progress") == 0.0


def test_bot_no_longer_overwrites_progress_with_navigator_zero():
    src = (ROOT / "bot.py").read_text()
    assert 'journal_ctx["navigator_tr1_progress"] = route["tr1_progress"]' in src
    ast.parse(src)


def test_entry_timing_unknown_without_measurement():
    # Without a real measurement the row must be «unknown», not «early / 100%».
    assert decision_journal._observed_progress({"progress_observed": False, "progress": 0}) is None
