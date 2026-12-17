"""Stage39 (02.12.2026): KILLER-3 / KILLER-4 — карточки-наблюдения по H1/H4."""
import json
from datetime import datetime, timezone

import config as cfg
import killer_audit
import killer_engine as k

LONG = 1
RESULT = {"eligible": True, "score": 80, "entry": 1.1, "atr": .001,
          "targets": [1.101, 1.10175, 1.1025], "invalidation": 1.0988,
          "senior": 3, "junior": 2, "regime": "TREND", "quality": 85, "ohlc": 70, "gap": .2,
          "tf_views": {"D1": 1, "H4": 1, "H1": 1, "M15": -1, "M5": 0},
          "ltf_confirmation": {"aligned": False}}


def test_tier4_needs_h1_facts_and_h1_h4_alignment():
    fams = {"structure", "liquidity", "imbalance", "blocks"}
    tfs = {f: {"H1"} for f in fams}
    v = k._tier_verdict(fams, tfs, RESULT, {}, LONG)
    assert v["tier"] == 4 and v["tier_reason"] == "ok"
    bad = dict(RESULT, tf_views={**RESULT["tf_views"], "H4": -1})
    assert k._tier_verdict(fams, tfs, bad, {}, LONG)["tier"] is None


def test_m5_m15_only_families_do_not_count():
    fams = {"structure", "liquidity", "imbalance", "session_setup"}
    tfs = {"structure": {"H4"}, "liquidity": {"H1"}, "imbalance": {"M15"}, "session_setup": {"M5"}}
    v = k._tier_verdict(fams, tfs, RESULT, {}, LONG)
    assert v["tier"] is None and v["tier_reason"] == "htf_families_2"
    tfs["imbalance"] = {"M15", "H1"}  # an H1 fact in the same family counts
    v = k._tier_verdict(fams, tfs, RESULT, {}, LONG)
    assert v["tier"] == 3 and v["tier_ltf_only_families"] == ["session_setup"]


def test_tier_score_floors(monkeypatch):
    # Stage109 снизил пороги в config; здесь проверяется сама арифметика на прежних числах.
    monkeypatch.setattr(cfg, "KILLER_TIER3_SCORE_MIN", 64); monkeypatch.setattr(cfg, "KILLER_TIER4_SCORE_MIN", 74)
    fams = {"structure", "liquidity", "imbalance"}
    tfs = {f: {"H1"} for f in fams}
    assert k._tier_verdict(fams, tfs, dict(RESULT, score=63), {}, LONG)["tier"] is None
    assert k._tier_verdict(fams, tfs, dict(RESULT, score=64), {}, LONG)["tier"] == 3
    fams4 = fams | {"blocks"}; tfs4 = {f: {"H1"} for f in fams4}
    assert k._tier_verdict(fams4, tfs4, dict(RESULT, score=73), {}, LONG)["tier"] is None


def _meta(tier, score=80):
    fams = ["blocks", "imbalance", "liquidity", "structure"][:tier]
    return {"tier": tier, "tier_score": score, "tier_score_min": 74, "tier_htf_families": fams,
            "tier_ltf_only_families": [], "tier_meta": {k2: RESULT[k2] for k2 in
            ("entry", "atr", "targets", "invalidation", "senior", "junior", "regime", "quality", "ohlc", "gap",
             "tf_views", "ltf_confirmation")}}


def test_card_is_observation_not_trade():
    import signal_contract
    text = k._tier_card("EUR/USD", "LONG", _meta(4), {})
    assert "🔭 KILLER-4 · НАБЛЮДЕНИЕ · НЕ ВХОД" in text
    assert "🏹🎯 KILLER" not in text and "KILLER —" not in text
    assert signal_contract.side_of(text) == ""  # no «Направление:» line -> never a trade card
    assert "M15/M5: не подтверждают (на решение не влияют)" in text


def test_selection_cap_cooldown_and_full_killer_priority():
    k.reset_memory()
    now = datetime(2026, 12, 2, 12, 5, tzinfo=timezone.utc)
    found = [("EUR/USD", "LONG", _meta(4)), ("GBP/USD", "LONG", _meta(3)), ("USD/JPY", "SHORT", _meta(3)),
             ("AUD/USD", "LONG", _meta(4, 90)), ("NZD/USD", "LONG", _meta(3))]
    k._select_tiers(found, {("EUR/USD", "LONG")}, {}, now)
    cards = k.take_tier_cards()
    assert len(cards) == 3                              # hourly cap
    assert not any("EUR/USD" in c for c in cards)       # full KILLER fired there
    assert "AUD/USD" in cards[0]                        # strongest first
    for c in cards: k.mark_tier_delivered(c, now.timestamp())
    k._TIER_OUT.clear(); k._PENDING.clear()
    later = datetime(2026, 12, 2, 14, 5, tzinfo=timezone.utc)
    k._select_tiers([("AUD/USD", "LONG", _meta(4))], set(), {}, later)
    assert k.take_tier_cards() == []                    # cooldown 4 H1
    k._select_tiers([("GBP/USD", "LONG", _meta(4))], set(), {}, later)
    assert len(k.take_tier_cards()) == 1                # 3 -> 4 is allowed
    k._TIER_OUT.clear(); k._PENDING.clear()
    k._select_tiers([("AUD/USD", "LONG", _meta(4))], set(), {},
                    datetime(2026, 12, 2, 16, 5, tzinfo=timezone.utc))
    assert len(k.take_tier_cards()) == 1                # after 4 H1 again
    k.reset_memory()


def test_tiers_flag_off(monkeypatch):
    monkeypatch.setattr(cfg, "KILLER_TIERS_ENABLED", False)
    k.reset_memory()
    k._select_tiers([("AUD/USD", "LONG", _meta(4))], set(), {}, datetime(2026, 12, 2, 12, 5, tzinfo=timezone.utc))
    assert k.take_tier_cards() == []


def test_daily_digest_tier_line(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    killer_audit._CACHE.clear(); killer_audit._ORDER.clear()
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc).isoformat()
    rows = [{"id": "a", "recorded_utc": now, "status": "REJECTED", "pair": "EUR/USD", "side": "LONG", "h1_dt": "h0",
             "reason": "not_enough_independent_families", "family_count": 4, "tier": 4},
            {"id": "b", "recorded_utc": now, "status": "REJECTED", "pair": "GBP/USD", "side": "LONG", "h1_dt": "h0",
             "reason": "not_enough_independent_families", "family_count": 3, "tier": 3}]
    reviews = [{"id": "a:outcome", "type": "FORWARD_OUTCOME_6H1", "candidate_id": "a", "verdict": "X",
                "tr_hit_at_h1": {}, "first_touch_6h1": "TR1", "rr_tr1": 0.833}]
    (tmp_path / "killer_decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "killer_reviews.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reviews))
    text = killer_audit.daily_digest("2026-12-02")
    assert "Наблюдения KILLER-3/4/5 (H1+H4, без повторов в окне 4 H1): " in text
    assert "KILLER-4: 1 · первым TR1 1" in text  # Stage48: KILLER-5: 0 goes first
    assert "KILLER-3: 1 · первым TR1 0 · первым стоп 0 · одна H1 0 · ничего 0 · ждут 6H1 1" in text
