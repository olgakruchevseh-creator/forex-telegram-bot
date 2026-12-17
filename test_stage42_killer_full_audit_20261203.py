"""Stage42 (03.12.2026): full KILLER audit — TF labels, tier score, full cooldown, journal."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import config as cfg
import killer_audit
import killer_engine as k

LONG = 1
RESULT = {"eligible": True, "score": 80, "entry": 1.1, "atr": .001,
          "targets": [1.101, 1.10175, 1.1025], "invalidation": 1.0988,
          "senior": 3, "junior": 3, "regime": "TREND", "quality": 85, "ohlc": 70, "gap": .2,
          "tf_views": {"D1": 1, "H4": 1, "H1": 1, "M15": 1, "M5": 1},
          "ltf_confirmation": {"aligned": True}}


def test_shift_structure_on_m5_is_not_an_h4_fact():
    ctx = SimpleNamespace(timeframe="H4", state="SHIFT_CONFIRMED", cisd_timeframe="M5", mss_timeframe="M15")
    assert k._structure_tf(ctx) == "M5"
    ctx = SimpleNamespace(timeframe="H4", state="SHIFT_CONFIRMED", cisd_timeframe="H1", mss_timeframe="H1")
    assert k._structure_tf(ctx) == "H1"
    ctx = SimpleNamespace(timeframe="H4", state="CONFIRMED", cisd_timeframe="", mss_timeframe="")
    assert k._structure_tf(ctx) == "H4"


def test_shift_structure_flag_off(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE42_STRUCTURE_SHIFT_TF", False)
    ctx = SimpleNamespace(timeframe="H4", state="SHIFT_CONFIRMED", cisd_timeframe="M5", mss_timeframe="M5")
    assert k._structure_tf(ctx) == "H4"


def test_structure_context_keeps_mss_timeframe_field():
    import structure_context
    assert "mss_timeframe" in structure_context.StructureContext.__dataclass_fields__


def test_precision_zone_from_m15_card_is_m15():
    card = ("🟢 LONG EUR/USD\n⚖️ BPR — BALANCED PRICE RANGE\nTF: M15\n"
            "Зона BPR: 1.10010 – 1.10050\n")
    ctx = SimpleNamespace(tf="H1", zone_low=1.1001, zone_high=1.1005)
    assert k._precision_tf(ctx, [card], "LONG") == "M15"
    card_h1 = card.replace("TF: M15", "TF: H1")
    assert k._precision_tf(ctx, [card_h1], "LONG") == "H1"


def test_tier_score_drops_m15_m5_votes(monkeypatch):
    # Stage109 снизил пороги в config; здесь проверяется сама арифметика на прежних числах.
    monkeypatch.setattr(cfg, "KILLER_TIER3_SCORE_MIN", 64); monkeypatch.setattr(cfg, "KILLER_TIER4_SCORE_MIN", 74)
    fams = {"structure", "liquidity", "imbalance"}
    tfs = {f: {"H1"} for f in fams}
    v = k._tier_verdict(fams, tfs, dict(RESULT, score=66), {}, LONG)
    assert v["tier"] is None and v["tier_score"] == 63           # 66 - 2*1.5
    v = k._tier_verdict(fams, tfs, dict(RESULT, score=67), {}, LONG)
    assert v["tier"] == 3 and v["tier_score"] == 64


def _pending_full(pair="EUR/USD", side="LONG", n=5):
    text = f"🏹🎯 KILLER — {pair} {side} {n}"
    k._PENDING[text] = {"pair": pair, "side": side, "event_id": "x",
                        "meta": {"families": {f"f{i}" for i in range(n)}}, "by_tf": {}}
    return text


def test_full_delivery_recorded_and_blocks_tier_after_full():
    k.reset_memory()
    sent = datetime(2026, 12, 3, 10, 5, tzinfo=timezone.utc)
    k.mark_delivered(_pending_full(), now=sent.timestamp())
    assert k._FULL_SENT["EUR/USD|LONG"]["n"] == 5
    meta = {"tier": 4, "tier_score": 80, "tier_htf_families": ["structure", "liquidity", "imbalance", "blocks"],
            "tier_meta": {"entry": 1.1, "targets": [1.101, 1.102, 1.103], "invalidation": 1.0988, "tf_views": {}}}
    k._select_tiers([("EUR/USD", "LONG", meta)], set(), {},
                    datetime(2026, 12, 3, 12, 5, tzinfo=timezone.utc))
    assert k.take_tier_cards() == []
    k._select_tiers([("EUR/USD", "LONG", meta)], set(), {},
                    datetime(2026, 12, 3, 14, 5, tzinfo=timezone.utc))
    assert len(k.take_tier_cards()) == 1
    k.reset_memory()


def test_tier_delivery_does_not_count_as_full():
    k.reset_memory()
    text = "tier"
    k._PENDING[text] = {"pair": "EUR/USD", "side": "LONG", "event_id": "t", "tier": 4, "meta": {}}
    k.mark_delivered(text)
    assert k._FULL_SENT == {}
    k.reset_memory()


def test_tier_stats_skip_overlapping_repeats(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    killer_audit._CACHE.clear(); killer_audit._ORDER.clear()
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc).isoformat()
    def row(i, h, tier):
        return {"id": f"r{i}", "recorded_utc": now, "status": "REJECTED", "pair": "EUR/USD", "side": "LONG",
                "h1_dt": f"2026-12-02 {h:02d}:00:00", "reason": "x", "family_count": tier, "tier": tier}
    rows = [row(1, 8, 3), row(2, 9, 3), row(3, 10, 4), row(4, 11, 4), row(5, 14, 4)]
    (tmp_path / "killer_decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp_path / "killer_reviews.jsonl").write_text("")
    text = killer_audit.daily_digest("2026-12-02")
    # 08 (K3) kept, 09 repeat skipped, 10 grows to K4 kept, 11 skipped, 14 = 4 H1 later kept
    assert "KILLER-4: 2 ·" in text and "KILLER-3: 1 ·" in text


def test_outcomes_measure_oldest_first(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    killer_audit._CACHE.clear(); killer_audit._ORDER.clear()
    Bar = lambda dt, o, h, l, c: SimpleNamespace(dt=dt, open=o, high=h, low=l, close=c)
    bars = [Bar(f"2026-12-02 {h:02d}:00:00", 1.1, 1.1005, 1.0995, 1.1) for h in range(0, 23)]
    lv = {"entry": 1.1, "invalidation": 1.098, "tr1": 1.102, "tr2": 1.103, "tr3": 1.104}
    rows = [{"id": f"o{h}", "status": "REJECTED", "pair": "EUR/USD", "side": "LONG",
             "h1_dt": f"2026-12-02 {h:02d}:00:00", "projection_observe_only": lv} for h in (1, 2, 3)]
    (tmp_path / "killer_decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(killer_audit, "closed_candles", lambda b, m: b, raising=False)
    import analysis
    monkeypatch.setattr(analysis, "closed_candles", lambda b, m: b)
    assert killer_audit.review_outcomes({"EUR/USD": {"H1": bars}}, limit=1) == 1
    reviewed = (tmp_path / "killer_reviews.jsonl").read_text()
    assert '"candidate_id": "o1"' in reviewed or '"candidate_id":"o1"' in reviewed
