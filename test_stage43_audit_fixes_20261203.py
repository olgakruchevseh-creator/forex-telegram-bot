"""Stage43: fixes from the 03.12.2026 audit (news fallback, Master scoring)."""
import time
from datetime import datetime, timedelta, timezone

import config as cfg
import evidence_families as ef
import master_direction as md
import news


def _event(days_ago):
    return news.NewsEvent(
        event_id=f"e{days_ago}", title="Non-Farm Employment Change", currency="USD",
        impact="HIGH", dt_utc=datetime.now(timezone.utc) - timedelta(days=days_ago),
        previous="—", forecast="—", actual="—", economic_effect="labor")


def _reset(monkeypatch, fail_counter):
    def boom():
        fail_counter["n"] += 1
        raise RuntimeError("FF 429")
    monkeypatch.setattr(news, "fetch_ff", boom)
    monkeypatch.setattr(news, "_load_cache", lambda: [])


def test_memory_fallback_rejects_previous_week(monkeypatch):
    calls = {"n": 0}
    _reset(monkeypatch, calls)
    monkeypatch.setattr(news, "_MEM_EVENTS", [_event(9)])
    monkeypatch.setattr(news, "_MEM_TS", time.time() - 3 * 3600)
    monkeypatch.setattr(news, "_MEM_STATUS", "live")
    assert news.load_events() == []
    assert news.calendar_status() == "unavailable"


def test_memory_fallback_keeps_current_week(monkeypatch):
    calls = {"n": 0}
    _reset(monkeypatch, calls)
    now = datetime.now(timezone.utc)
    current = news.NewsEvent(event_id="c", title="CPI", currency="USD", impact="HIGH",
                             dt_utc=now, previous="—", forecast="—", actual="—",
                             economic_effect="inflation")
    monkeypatch.setattr(news, "_MEM_EVENTS", [current])
    monkeypatch.setattr(news, "_MEM_TS", time.time() - 3 * 3600)
    monkeypatch.setattr(news, "_MEM_STATUS", "live")
    assert len(news.load_events()) == 1
    assert news.calendar_status() == "cache"


def test_failed_fetch_backs_off_within_one_scan(monkeypatch):
    calls = {"n": 0}
    _reset(monkeypatch, calls)
    monkeypatch.setattr(news, "_MEM_EVENTS", [])
    monkeypatch.setattr(news, "_MEM_TS", 0.0)
    monkeypatch.setattr(news, "_MEM_STATUS", "unavailable")
    for _ in range(6):
        assert news.load_events() == []
    assert calls["n"] == 1
    assert news.calendar_status() == "unavailable"


def test_backoff_can_be_disabled(monkeypatch):
    calls = {"n": 0}
    _reset(monkeypatch, calls)
    monkeypatch.setattr(cfg, "STAGE43_NEWS_FAIL_BACKOFF", False)
    monkeypatch.setattr(news, "_MEM_EVENTS", [])
    monkeypatch.setattr(news, "_MEM_TS", 0.0)
    monkeypatch.setattr(news, "_MEM_STATUS", "unavailable")
    for _ in range(3):
        news.load_events()
    assert calls["n"] == 3


def _killer_card(families):
    labels = ", ".join(ef.LABELS[f] for f in families)
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", "🏹🎯 KILLER — ВЫСОКАЯ КОНВЕРГЕНЦИЯ", "━━━━━━━━━━━━━━━━━━", "",
        "💱 Пара: EUR/USD", "Направление: LONG", "Killer Score: 88/100", "Качество: 88",
        f"Независимые семейства: {len(families)} · {labels}",
        "Precision Entry: контекст пока не сформирован",
    ])


def test_killer_card_adds_no_phantom_family():
    card = _killer_card(["liquidity", "blocks", "session_setup", "smc_fib", "reversal"])
    assert md._evidence_family(card) == "entry_location_execution"  # the old phantom
    assert md._aligned_families("EUR/USD", 1, [card]) == set()


def test_killer_family_skip_rollback(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE43_MASTER_SKIP_KILLER_FAMILY", False)
    card = _killer_card(["liquidity", "blocks", "session_setup", "smc_fib", "reversal"])
    assert md._aligned_families("EUR/USD", 1, [card]) == {"entry_location_execution"}


def test_alt_bat_b_window_is_not_zero_width():
    lo, hi = cfg.HARMONIC_RATIOS["alt_bat"]["xb"]
    assert hi == 0.382 and lo < hi
