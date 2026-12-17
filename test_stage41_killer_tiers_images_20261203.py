"""Stage41 (03.12.2026): KILLER-3/4/5 gaps and Imbalance/Disbalance images."""
import asyncio
import io
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import killer_engine as k
from analysis import Candle

LONG = 1
RESULT = {"eligible": True, "score": 80, "entry": 1.1, "atr": .001,
          "targets": [1.101, 1.10175, 1.1025], "invalidation": 1.0988,
          "senior": 3, "junior": 2, "regime": "TREND", "quality": 85, "ohlc": 70, "gap": .2,
          "tf_views": {"D1": 1, "H4": 1, "H1": 1, "M15": -1, "M5": 0},
          "ltf_confirmation": {"aligned": False}}
FAMS = ["structure", "liquidity", "imbalance", "blocks", "levels"]


def _bars(n=70, start=1.1, step=.0005):
    out = []
    for i in range(n):
        o = start + i * step; c = o + step * .8
        out.append(Candle(dt=f"2026-09-{1 + i // 24:02d}T{i % 24:02d}:00:00+00:00",
                          open=o, high=c + .0003, low=o - .0002, close=c))
    return out


def _cards(n):
    return [f"━━━━\nКАРТОЧКА {i}\n━━━━\nПара: EUR/USD\nНаправление: LONG\nКачество: 95\nTF: H1" for i in range(n)]


def _harness(monkeypatch, n_cards, ltf):
    import killer_trap_guard
    k.reset_memory()
    monkeypatch.setattr(killer_trap_guard, "inspect", lambda *a, **kw: {"blocked": False, "risk": "LOW", "checks": []})
    monkeypatch.setattr(k, "_families", lambda t: {FAMS[int(t.split("КАРТОЧКА ")[1][0])]} if "КАРТОЧКА" in t else set())
    monkeypatch.setattr(k, "_views", lambda by_tf, d: {"D1": d, "H4": d, "H1": d, "M15": -d, "M5": 0})
    monkeypatch.setattr(k, "_ltf_confirmation", lambda *a, **kw: dict(ltf))
    monkeypatch.setattr(k.ohlc_movement, "early_entry_check", lambda *a, **kw: {"allow": True})
    monkeypatch.setattr(k.ohlc_movement, "guard_event", lambda *a, **kw: {"allow": True, "score": 70})
    for name in ("structure_context", "liquidity_context", "demand_supply_context", "decision_quality_context"):
        monkeypatch.setattr(getattr(k, name), "analyze_symbol", lambda *a, **kw: None)
    market = {"EUR/USD": {tf: _bars() for tf in ("H1", "H4", "D1", "M15", "M5")}}
    return market


def test_five_families_failing_only_score_get_observation_tier(monkeypatch):
    market = _harness(monkeypatch, 5, {"fresh": True, "aligned": True})
    monkeypatch.setattr(cfg, "KILLER_SCORE_THRESHOLD", 101)   # full KILLER cannot pass
    monkeypatch.setattr(cfg, "KILLER_TIER4_SCORE_MIN", 0)
    r = k.evaluate("EUR/USD", "LONG", _cards(5), market, {"EUR": .2, "USD": 0})
    assert r["eligible"] is False and r["reason"] == "score_below_threshold"
    assert r["full_soft_gates"] == ["score_below_threshold"]
    assert r["tier"] == 5 and r["tier_reason"] == "ok"


def test_five_families_rollback_flag(monkeypatch):
    market = _harness(monkeypatch, 5, {"fresh": True, "aligned": True})
    monkeypatch.setattr(cfg, "KILLER_SCORE_THRESHOLD", 101)
    monkeypatch.setattr(cfg, "STAGE41_TIER_FOR_FULL_REJECTS", False)
    r = k.evaluate("EUR/USD", "LONG", _cards(5), market, {"EUR": .2, "USD": 0})
    assert r["reason"] == "score_below_threshold" and not r.get("tier")


def test_full_killer_unchanged_when_all_gates_pass(monkeypatch):
    market = _harness(monkeypatch, 5, {"fresh": True, "aligned": True})
    monkeypatch.setattr(cfg, "KILLER_SCORE_THRESHOLD", 0)
    r = k.evaluate("EUR/USD", "LONG", _cards(5), market, {"EUR": .2, "USD": 0})
    assert r["eligible"] is True and not r.get("tier")


def test_ltf_only_family_does_not_lift_tier_score(monkeypatch):
    # Stage109 снизил пороги в config; здесь проверяется сама арифметика на прежних числах.
    monkeypatch.setattr(cfg, "KILLER_TIER3_SCORE_MIN", 64); monkeypatch.setattr(cfg, "KILLER_TIER4_SCORE_MIN", 74)
    fams = {"structure", "liquidity", "imbalance", "session_setup"}
    tfs = {"structure": {"H4"}, "liquidity": {"H1"}, "imbalance": {"H1"}, "session_setup": {"M5"}}
    v = k._tier_verdict(fams, tfs, dict(RESULT, score=70), {}, LONG)
    assert v["tier"] is None and v["tier_score"] == 70 - k._WEIGHTS["session_setup"]
    monkeypatch.setattr(cfg, "STAGE41_TIER_SCORE_HTF_ONLY", False)
    assert k._tier_verdict(fams, tfs, dict(RESULT, score=70), {}, LONG)["tier"] == 3


def test_h1_fresh_window():
    h1 = [Candle(dt="2026-12-03T10:00:00+00:00", open=1, high=1, low=1, close=1)]
    assert k._h1_fresh(h1, datetime(2026, 12, 3, 11, 5, tzinfo=timezone.utc))
    assert not k._h1_fresh(h1, datetime(2026, 12, 3, 11, 40, tzinfo=timezone.utc))


def test_tier5_card_explains_why_not_full():
    meta = {"tier": 5, "tier_score": 80, "tier_score_min": 74, "tier_htf_families": FAMS,
            "tier_ltf_only_families": [], "full_soft_gates": ["score_below_threshold"],
            "tier_meta": {x: RESULT[x] for x in ("entry", "atr", "targets", "invalidation", "tf_views", "ltf_confirmation")}}
    text = k._tier_card("EUR/USD", "LONG", meta, {})
    assert "KILLER-5 · НАБЛЮДЕНИЕ" in text and "не хватает" not in text
    assert "Полный KILLER не выдан: балл ниже порога полного KILLER" in text


def test_imbalance_image_fallback_from_state(tmp_path, monkeypatch):
    import imbalance
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    bars = _bars()
    zone = imbalance.FvgZone("z1", "EUR/USD", "H1", "LONG", 1.12, 1.121, bars[-10].dt, 80, 76, ["H1"], .1)
    from dataclasses import asdict
    imbalance._save({"pending_events": {"z1|new": {"zone": asdict(zone), "event": "new", "saved_h1": ""}}})
    text = imbalance.format_message(zone, "new")
    imbalance._PENDING_CARDS.clear()
    imbalance._LAST_MARKET.clear(); imbalance._LAST_MARKET["EUR/USD"] = {"H1": bars}
    img = imbalance.image_for_alert(text)
    assert img is not None and img.getvalue()[:4] == b"\x89PNG"
    monkeypatch.setattr(cfg, "STAGE41_MODULE_IMAGE_FALLBACK", False)
    assert imbalance.image_for_alert(text) is None


def test_disbalance_image_fallback_from_state(tmp_path, monkeypatch):
    import disbalance
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    bars = _bars()
    sig = disbalance.Signal("EUR/USD", "H1", "LONG", 1.12, 1.121, 1.5, .7, 1.1205, 80, 76, ["H1", "H4"], .1, bars[-3].dt)
    disbalance._save({"pending": {"k": sig.__dict__}})
    text = disbalance.format_message(sig)
    disbalance._PENDING_CARDS.clear()
    disbalance._LAST_MARKET.clear(); disbalance._LAST_MARKET["EUR/USD"] = {"H1": bars}
    img = disbalance.image_for_alert(text)
    assert img is not None and img.getvalue()[:4] == b"\x89PNG"


@pytest.mark.skipif(__import__('importlib').util.find_spec('telegram') is None, reason="telegram not installed")
def test_info_card_goes_with_photo(monkeypatch):
    import bot
    sent = []
    class FakeBot:
        async def send_photo(self, **kw): sent.append(("photo", kw.get("caption")))
    class FakeApp: bot = FakeBot()
    async def parts(app, chat_id, text): sent.append(("text", text))
    monkeypatch.setattr(bot, "_send_parts", parts)
    asyncio.run(bot._deliver_info_card(FakeApp(), 1, "📖 АНАЛИТИКА\nIMBALANCE — НОВАЯ FVG", io.BytesIO(b"png")))
    assert sent and sent[0][0] == "photo"
    sent.clear()
    asyncio.run(bot._deliver_info_card(FakeApp(), 1, "📖 АНАЛИТИКА", None))
    assert sent == [("text", "📖 АНАЛИТИКА")]


def test_lagging_ltf_feed_does_not_kill_tier_while_h1_fresh(monkeypatch):
    market = _harness(monkeypatch, 4, {"fresh": False, "aligned": False, "reason": "m5_not_on_h1"})
    monkeypatch.setattr(cfg, "KILLER_TIER4_SCORE_MIN", 0)
    last = market["EUR/USD"]["H1"][-1].dt
    opened = datetime.fromisoformat(last)
    fresh_now = opened + timedelta(hours=1, minutes=5)
    r = k.evaluate("EUR/USD", "LONG", _cards(4), market, {"EUR": .2, "USD": 0}, now_utc=fresh_now)
    assert r["reason"] == "not_enough_independent_families" and r["tier"] == 4
    late_now = opened + timedelta(hours=1, minutes=40)
    r = k.evaluate("EUR/USD", "LONG", _cards(4), market, {"EUR": .2, "USD": 0}, now_utc=late_now)
    assert not r.get("tier") and r["shadow_next_gate"] == "ltf_not_fresh"
