"""Stage31 audit (30.11.2026): signal-delivery fixes found by full-pipeline replay."""
import inspect
from datetime import datetime, timedelta, timezone

import config as cfg
import signal_contract
import signal_context
import stage27a_event_integrity as stage27a
from analysis import Candle


KILLER_CARD = "\n".join([
    "━━━━━━━━━━━━━━━━━━", "🏹🎯 KILLER — ВЫСОКАЯ КОНВЕРГЕНЦИЯ", "━━━━━━━━━━━━━━━━━━", "",
    "💱 Пара: EUR/USD", "Направление: LONG", "Killer Score: 88/100",
    "Цена подтверждения: 1.08000", "TR1: 1.08300", "Отмена: 1.07800",
])


def test_killer_card_without_stamp_has_no_event_time():
    # This is exactly why every KILLER card was blocked as event_timestamp_missing.
    assert signal_contract.event_close_utc(KILLER_CARD, "killer_engine") is None


def test_killer_stamp_gives_verifiable_close():
    close = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
    stamped = stage27a.stamp(KILLER_CARD, close.isoformat())
    assert signal_contract.event_close_utc(stamped, "killer_engine") == close
    assert signal_contract.infer_source_header(stamped) == "killer_engine"


def test_killer_engine_stamps_its_cards():
    import killer_engine
    src = inspect.getsource(killer_engine.process_candidates)
    assert "stage27a.stamp(" in src and "STAGE31_KILLER_EVENT_TIME" in src
    assert getattr(cfg, "STAGE31_KILLER_EVENT_TIME") is True


def test_killer_stamped_card_passes_event_time_gate(monkeypatch):
    import signal_release_guard as guard
    import killer_trap_guard
    now = datetime(2026, 11, 30, 10, 3, tzinfo=timezone.utc)
    start = now.replace(minute=0) - timedelta(hours=60)
    h1 = []
    price = 1.08
    for i in range(60):
        t = start + timedelta(hours=i)
        h1.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), price, price + .0008, price - .0008, price + .0001))
        price += .0001
    market = {"EUR/USD": {"H1": h1}}
    monkeypatch.setattr(killer_trap_guard, "inspect", lambda *a, **k: {"blocked": False, "checks": []})
    stamped = stage27a.stamp(KILLER_CARD, (start + timedelta(hours=60)).isoformat())
    before = guard.review(KILLER_CARD, market, (), {}, now=now)
    after = guard.review(stamped, market, (), {}, now=now)
    assert before.reason == "event_timestamp_missing"
    assert after.reason != "event_timestamp_missing"


def test_signal_context_names_every_trade_source():
    for header, name in (("⚖️ BPR — BALANCED PRICE RANGE · РЕАКЦИЯ ПОДТВЕРЖДЕНА", "BPR"),
                         ("📌 УДЕРЖАНИЕ ПОДТВЕРЖДЕНО", "Levels"),
                         ("🔄 СТРУКТУРНЫЙ РЕТТЕСТ ПОДТВЕРЖДЁН", "Retest")):
        assert signal_context.source_name("━━\n" + header + "\n━━") == name


def test_existing_source_names_unchanged():
    assert signal_context.source_name("🏹🎯 KILLER — X") == "Killer"
    assert signal_context.source_name("📍 IMBALANCE — НОВАЯ FVG") == "Imbalance/FVG"
    assert signal_context.source_name("🔄 СТРУКТУРНЫЙ РЕТЕСТ ПОДТВЕРЖДЁН") == "Retest"


def test_master_require_flag_is_wired(monkeypatch):
    import bot
    monkeypatch.setattr(cfg, "MASTER_REQUIRE_FOR_DELIVERY", True)
    assert bot._master_allows_delivery("EUR/USD", "LONG", []) is False
    monkeypatch.setattr(cfg, "MASTER_REQUIRE_FOR_DELIVERY", False)
    assert bot._master_allows_delivery("EUR/USD", "LONG", []) is True
    assert bot._master_allows_delivery("", "LONG", []) is False


def test_edge_cards_capped_per_h1(monkeypatch, tmp_path):
    import edge_estimator as edge
    monkeypatch.setattr(edge, "_state_path", lambda: tmp_path / "edge.json")
    monkeypatch.setattr(edge, "_observe_calibration", lambda *a, **k: None)
    values = {p: (i + 1) * 0.0001 for i, p in enumerate(cfg.PAIRS)}

    def fake(symbol, by_tf, state):
        e = values[symbol]
        return edge.EdgeView(symbol, "ЛОНГ", e, 0.0, e, 0.001, 1.0, 120, 0.1, 0.001,
                             1.0, 0.0, "2026-11-30 09:00:00", 1.0, 1.0)
    monkeypatch.setattr(edge, "analyze_symbol", fake)
    monkeypatch.setattr(cfg, "EDGE_MAX_CARDS_PER_H1", 2)
    out = edge.process_market({p: {} for p in cfg.PAIRS})
    assert len(out) == 2
    assert cfg.PAIRS[-1] in out[0] and cfg.PAIRS[-2] in out[1]


def _ats_fixture():
    import ats_reversal_point as ats
    start = datetime(2026, 11, 30, 0, 0)
    h1 = []
    for i in range(40):
        t = start + timedelta(hours=i)
        h1.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), 1.1000, 1.1010, 1.0990, 1.1002))
    # SHORT setup created on bar 38; bar 39 closes bearish through the trigger.
    last = h1[-1]
    h1[-1] = Candle(last.dt, 1.1005, 1.1008, 1.0960, 1.0962)
    setup = ats.Setup("EUR/USD|SHORT|x|1.1030", "EUR/USD", "SHORT", 1.1030, 1.0985, h1[-2].dt, last_dt=h1[-2].dt)
    return ats, setup, h1


def test_ats_confirms_without_full_h1_bias_flip(monkeypatch):
    ats, setup, h1 = _ats_fixture()
    monkeypatch.setattr(ats, "_bias", lambda tf, bars: 1 if tf == "H1" else 0)  # H1 still LONG
    monkeypatch.setattr(ats.ohlc_movement, "early_entry_check", lambda *a, **k: {"allow": True})
    monkeypatch.setattr(cfg, "ATS_REQUIRE_H1_BIAS_FLIP", False)
    monkeypatch.setattr(cfg, "ATS_VETO_OPPOSITE_H1_BIAS", False)
    assert ats._confirm(setup, h1[-30:], h1, [], [], {}, {"H1": h1}) is not None


def test_ats_legacy_strict_flag_restores_old_rule(monkeypatch):
    ats, setup, h1 = _ats_fixture()
    monkeypatch.setattr(ats, "_bias", lambda tf, bars: 1 if tf == "H1" else 0)
    monkeypatch.setattr(ats.ohlc_movement, "early_entry_check", lambda *a, **k: {"allow": True})
    monkeypatch.setattr(cfg, "ATS_REQUIRE_H1_BIAS_FLIP", True)
    assert ats._confirm(setup, h1[-30:], h1, [], [], {}, {"H1": h1}) is None


def test_locale_keeps_crt_name():
    from telegram_locale import localize_telegram as L
    out = L("🕯 CRT — CANDLE RANGE THEORY · LONG\nРежим: RANGE")
    assert "CANDLE RANGE THEORY" in out and "БОКОВИК THEORY" not in out
    assert "Режим: БОКОВИК" in out and "ЛОНГ" in out
    assert L(out) == out


def test_order_block_m15_bias_not_required_when_structure_confirms():
    import order_block
    src = inspect.getsource(order_block.confirm_retest)
    # H4 veto still first; M15 bias only vetoes without an LTF structure shift.
    assert 'if _bias("H4", h4) == -wanted:' in src
    assert "elif m15_bias == -wanted and not structural:" in src
    assert getattr(cfg, "ORDER_BLOCK_M15_BIAS_STRICT") is False
