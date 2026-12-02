"""Stage35 (02.12.2026): исход реальной карточки, байесовский вес модулей, антиспам.

Все цены и ряды СИНТЕТИЧЕСКИЕ. Боевой движок не вызывается.
"""
import inspect
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import module_weights as mw
import notification_guard as ng
import signal_journal as sj
from analysis import Candle

BASE = datetime(2026, 11, 16, 0, tzinfo=timezone.utc)  # понедельник


def bar(h, *, o=1.1, high=1.1005, low=1.0995, close=1.1):
    return Candle((BASE + timedelta(hours=h)).isoformat(), o, high, low, close)


def card_record(side="LONG", entry=1.1, stop=1.095, tp1=1.105):
    rec = {"id": "x", "side": side, "entry_dt": bar(10).dt, "entry": entry,
           "target": entry + (0.003 if side == "LONG" else -0.003),
           "invalidation": entry - (0.002 if side == "LONG" else -0.002), "atr": 0.003,
           "status": "OPEN", "resolved_dt": "", "horizons": {}}
    rec.update(sj._card_levels(side, entry, None, None, None) if stop is None else {})
    if stop is not None:
        wanted = 1 if side == "LONG" else -1
        rr = (tp1 - entry) * wanted / ((entry - stop) * wanted)
        rec.update(card_stop=stop, card_tp1=tp1, card_levels_status="OK", card_status="OPEN",
                   card_r=None, card_rr=round(rr, 3), card_resolved_dt="", card_bars=0)
    return rec


# ---------- A. уровни карточки ----------

ROUTE_LONG = "🟢 LONG EUR/USD\nУровень отмены: 1.09500\n• TR1 (H4): 1.10600\n• TR2 (D1): 1.11000\n"
SOURCE_LONG = "ORDER BLOCK\nНаправление: LONG\nПара: EUR/USD\nКлючевой уровень: 1.09600\n"


def test_card_levels_take_navigator_stop_and_route_tr1():
    out = sj._card_levels("LONG", 1.1, SOURCE_LONG, ROUTE_LONG, [])
    # Ближайшая граница источника (как в lifecycle Навигатора), TR1 маршрута.
    assert out["card_stop"] == pytest.approx(1.096)
    assert out["card_tp1"] == pytest.approx(1.106)
    assert out["card_levels_status"] == "OK" and out["card_status"] == "OPEN"
    assert out["card_rr"] == pytest.approx(0.006 / 0.004, abs=1e-3)


def test_card_levels_fallback_to_source_otmena_line():
    src = "SMART MONEY 62-26\nНаправление: SHORT\nОтмена: закрытие H1 выше 1.10400 · до отмены 1.3 ATR\nTR1: 1.09500\n"
    out = sj._card_levels("SHORT", 1.1, src, None, [])
    assert out["card_stop"] == pytest.approx(1.104)
    assert out["card_tp1"] == pytest.approx(1.095)
    assert out["card_levels_status"] == "OK"


def test_wrong_side_levels_are_never_evaluated():
    route = "🔴 SHORT EUR/USD\nУровень отмены: 1.10400\n• TR1 (H4): 1.10800\n"  # TR1 выше входа шорта
    out = sj._card_levels("SHORT", 1.1, "x", route, [])
    assert out["card_levels_status"] == "INVALID_TARGETS"
    assert out["card_status"] == "NOT_EVALUATED"


def test_missing_levels_marked_no_levels():
    out = sj._card_levels("LONG", 1.1, "nothing", None, [])
    assert out["card_levels_status"] == "NO_LEVELS"


# ---------- A. исход карточки ----------

def test_long_tp_hit_scores_reward_to_risk():
    rec = card_record()
    sj._update_card_outcome(rec, [bar(10), bar(11), bar(12, high=1.1052)])
    assert rec["card_status"] == "TP"
    assert rec["card_resolved_dt"] == bar(12).dt
    assert rec["card_r"] == pytest.approx(1.0)


def test_short_stop_by_close_ignores_wick_beyond_stop():
    rec = card_record("SHORT", stop=1.104, tp1=1.096)
    sj._update_card_outcome(rec, [bar(10), bar(11, high=1.1045, close=1.1030)])
    assert rec["card_status"] == "OPEN"  # тень за отменой, закрытие внутри
    sj._update_card_outcome(rec, [bar(10), bar(11, high=1.1045, close=1.1030),
                                  bar(12, high=1.1050, close=1.1048)])
    assert rec["card_status"] == "SL"
    assert rec["card_r"] == pytest.approx(-1.2, abs=1e-3)  # закрытие дальше отмены


def test_wick_basis_option(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE35_CARD_STOP_BASIS", "wick", raising=False)
    rec = card_record("SHORT", stop=1.104, tp1=1.096)
    sj._update_card_outcome(rec, [bar(10), bar(11, high=1.1045, close=1.1030)])
    assert rec["card_status"] == "SL" and rec["card_r"] == -1.0


def test_tp_touch_before_stop_close_is_tp_stage37():
    # Stop by CLOSE: the TR1 wick inside the same H1 happened before that close.
    rec = card_record()
    sj._update_card_outcome(rec, [bar(10), bar(11, high=1.1060, low=1.0940, close=1.0945)])
    assert rec["card_status"] == "TP" and rec["card_r"] == rec["card_rr"]


def test_tp_and_stop_wicks_in_one_h1_is_ambiguous_loss(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE35_CARD_STOP_BASIS", "wick")
    rec = card_record()
    sj._update_card_outcome(rec, [bar(10), bar(11, high=1.1060, low=1.0940, close=1.1000)])
    assert rec["card_status"] == "AMBIGUOUS" and rec["card_r"] == -1.0


def test_stage37_close_tp_flag_off_restores_stage35(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE37_CARD_CLOSE_TP_FIRST", False)
    rec = card_record()
    sj._update_card_outcome(rec, [bar(10), bar(11, high=1.1060, low=1.0940, close=1.0945)])
    assert rec["card_status"] == "AMBIGUOUS"


def test_timeout_records_realised_r(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE35_CARD_OUTCOME_MAX_H1", 3, raising=False)
    rec = card_record()
    sj._update_card_outcome(rec, [bar(10), bar(11), bar(12), bar(13, close=1.1025)])
    assert rec["card_status"] == "TIMEOUT"
    assert rec["card_r"] == pytest.approx(0.5)


def test_card_outcome_never_jumps_over_missing_hour():
    rec = card_record()
    sj._update_card_outcome(rec, [bar(10), bar(12, high=1.1060)])
    assert rec["card_status"] == "OPEN"


def test_standard_8h_test_is_unchanged_by_card_horizon():
    rec = card_record()
    sj._update_record(rec, [bar(n) for n in range(10, 30)])
    assert rec["status"] == "CLOSED_8H" and rec["resolved_dt"] == bar(18).dt
    assert rec["card_status"] == "OPEN"  # 19 H1 < 24 — карточка ещё в работе


def test_record_sent_stores_card_levels(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    bars = [bar(n, close=1.1) for n in range(0, 30)]
    monkeypatch.setattr(sj, "_h1", lambda by_tf: bars)
    monkeypatch.setattr(sj, "atr", lambda *a: 0.003)
    monkeypatch.setattr(sj.market_state, "build", lambda *a: None)
    text = "🟢 LONG EUR/USD\nНаправление: LONG\nПара: EUR/USD\n"
    assert sj.record_sent(text, {"EUR/USD": {}}, bars[-1].dt, source_text=SOURCE_LONG,
                          route_text=ROUTE_LONG, allies=[])
    rec = next(iter(sj._load()["records"].values()))
    assert rec["card_levels_status"] == "OK"
    assert rec["card_stop"] == pytest.approx(1.096) and rec["card_tp1"] == pytest.approx(1.106)


# ---------- B. байесовский вес ----------

def rows(source, wins, losses, ambiguous=0, closed=0, days_ago=1):
    dt = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    out = []
    for status, n in (("TARGET", wins), ("INVALIDATED", losses), ("AMBIGUOUS", ambiguous), ("CLOSED_8H", closed)):
        out += [{"source": source, "status": status, "entry_dt": dt} for _ in range(n)]
    return out


def test_breakeven_prior_is_asymmetric():
    assert mw.breakeven_p0() == pytest.approx(0.75 / 1.75)


def test_weight_is_one_below_min_samples():
    stats = mw.module_stats(rows("OB", 20, 0))
    assert stats["OB"]["n"] == 20 and stats["OB"]["weight"] == 1.0


def test_breakeven_module_gets_weight_one():
    # 30 из 70 = 42.86 % = точка безубытка → сглаживание не сдвигает
    stats = mw.module_stats(rows("OB", 30, 40))
    assert stats["OB"]["weight"] == pytest.approx(1.0, abs=1e-3)


def test_bayesian_smoothing_and_clamp():
    p0 = mw.breakeven_p0()
    s = mw.module_stats(rows("A", 25, 15))["A"]
    assert s["p_post"] == pytest.approx((25 + 30 * p0) / (40 + 30))
    assert s["weight"] == pytest.approx(min(1.2, s["p_post"] / p0), abs=1e-3)
    assert mw.module_stats(rows("B", 200, 10))["B"]["weight"] == 1.2
    assert mw.module_stats(rows("C", 2, 100))["C"]["weight"] == 0.83


def test_ambiguous_is_loss_and_8h_is_neutral():
    s = mw.module_stats(rows("A", 10, 10, ambiguous=5, closed=7))["A"]
    assert (s["wins"], s["losses"], s["neutral"], s["n"]) == (10, 15, 7, 25)


def test_lookback_window_drops_old_signals():
    s = mw.module_stats(rows("A", 40, 0, days_ago=200) + rows("A", 1, 1))
    assert s["A"]["n"] == 2


def test_report_lists_modules_and_card_r():
    recs = rows("Order Block", 31, 10)
    recs += [{"source": "Order Block", "status": "OPEN", "card_status": "TP", "card_r": 1.5,
              "entry_dt": recs[0]["entry_dt"]},
             {"source": "Order Block", "status": "OPEN", "card_status": "SL", "card_r": -1.0,
              "entry_dt": recs[0]["entry_dt"]}]
    text = mw.format_report(recs)
    assert "ВЕСА МОДУЛЕЙ" in text and "Order Block: n=41" in text
    assert "TR1 1 / отмена 1" in text and "+0.25R" in text


def test_weekly_journal_contains_weights(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    friday = datetime(2026, 11, 20, 22, 0, tzinfo=timezone.utc)  # 23:00 Амстердам
    reports = dict(sj.pending_reports(friday))
    weekly = next(v for k, v in reports.items() if k.startswith("weekly:"))
    assert "ВЕСА МОДУЛЕЙ" in weekly


# ---------- C. антиспам ----------

T0 = 1_800_000_000.0


def card(pair="EUR/USD", side="LONG", extra=""):
    return f"{'🟢' if side == 'LONG' else '🔴'} {side} {pair}\nНаправление: {side}\nТекущая цена: 1.1000\n{extra}"


def test_first_card_allowed_and_enforce_off_by_default():
    assert ng.check({}, "EUR/USD", "LONG", card(), T0).allowed
    assert getattr(cfg, "STAGE35_NOISE_GUARD_ENFORCE") is False


def test_pair_side_cooldown_across_modules():
    state = {}
    ng.remember(state, "EUR/USD", "LONG", "Order Block", card(extra="OB"), T0)
    v = ng.check(state, "EUR/USD", "LONG", card(extra="FVG"), T0 + 30 * 60)
    assert not v.allowed and v.reasons == ["PAIR_SIDE"]
    assert v.details["pair_side_last_source"] == "Order Block"
    assert ng.check(state, "EUR/USD", "LONG", card(extra="FVG"), T0 + 61 * 60).allowed
    assert ng.check(state, "GBP/USD", "LONG", card("GBP/USD"), T0 + 60).allowed


def test_flip_guard():
    state = {}
    ng.remember(state, "EUR/USD", "LONG", "OB", card(), T0)
    active = lambda pair, side: True  # Навигатор ещё ведёт LONG
    v = ng.check(state, "EUR/USD", "SHORT", card(side="SHORT"), T0 + 90 * 60, route_active=active)
    assert "FLIP" in v.reasons and v.details["flip_last_side"] == "LONG"
    assert ng.check(state, "EUR/USD", "SHORT", card(side="SHORT"), T0 + 121 * 60,
                    route_active=active).allowed


def test_flip_not_flagged_after_route_closed_or_for_reversal_stage37():
    state = {}
    ng.remember(state, "EUR/USD", "LONG", "OB", card(), T0)
    closed = lambda pair, side: False  # маршрут LONG отменён/завершён
    assert ng.check(state, "EUR/USD", "SHORT", card(side="SHORT"), T0 + 90 * 60,
                    route_active=closed).allowed
    ats = card(side="SHORT", extra="🎯 ATS REVERSAL POINT — РАЗВОРОТ ПОДТВЕРЖДЁН")
    assert ng.check(state, "EUR/USD", "SHORT", ats, T0 + 90 * 60,
                    route_active=lambda p, s: True).allowed


def test_windows_are_h1_buckets_not_seconds_stage37():
    state = {}
    ng.remember(state, "EUR/USD", "LONG", "OB", card(extra="A"), T0 + 5 * 60)      # 10:05
    # следующее закрытие H1: и 11:02, и 11:06 дают одинаковый ответ
    assert ng.check(state, "EUR/USD", "LONG", card(extra="B"), T0 + 62 * 60).allowed
    assert ng.check(state, "EUR/USD", "LONG", card(extra="B"), T0 + 66 * 60).allowed
    assert ng.check(state, "EUR/USD", "LONG", card(extra="B"), T0 + 14 * 60).reasons == ["PAIR_SIDE"]


def test_hourly_cap_and_killer_exemption():
    state = {}
    for i, pair in enumerate(["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD"]):
        ng.remember(state, pair, "LONG", "M", card(pair), T0 + i)
    ng.remember(state, "NZD/USD", "LONG", "K", card("NZD/USD", extra="🏹🎯 KILLER"), T0 + 5)
    v = ng.check(state, "USD/CAD", "SHORT", card("USD/CAD", "SHORT"), T0 + 10)
    assert v.reasons == ["HOURLY_CAP"] and v.details["cards_this_h1"] == 4
    assert ng.check(state, "USD/CAD", "SHORT", card("USD/CAD", "SHORT", "🏹🎯 KILLER"), T0 + 10).allowed
    # Stage37: обязательные AMD / пробой / PDH-PDL лимит не тратят и не блокируются им
    assert ng.check(state, "USD/CAD", "SHORT", card("USD/CAD", "SHORT"), T0 + 10, mandatory=True).allowed
    ng.remember(state, "EUR/GBP", "LONG", "AMD", card("EUR/GBP"), T0 + 11, mandatory=True)
    assert ng.check(state, "USD/CAD", "SHORT", card("USD/CAD", "SHORT"), T0 + 12).details["cards_this_h1"] == 4


def test_text_dup_ignores_price_and_clock():
    state = {}
    a = card(extra="Зона: 1.0950–1.0970\nСигнал 10:00")
    b = a.replace("Текущая цена: 1.1000", "Текущая цена: 1.1012").replace("10:00", "13:00")
    ng.remember(state, "EUR/USD", "LONG", "OB", a, T0)
    v = ng.check(state, "EUR/USD", "LONG", b, T0 + 5 * 3600)
    assert v.reasons == ["TEXT_DUP"]


def test_old_entries_pruned():
    state = {}
    ng.remember(state, "EUR/USD", "LONG", "OB", card(), T0)
    ng.check(state, "EUR/USD", "LONG", card(), T0 + 49 * 3600)
    assert state[ng.STATE_KEY]["sent"] == []


# ---------- подключение в bot.py ----------

def test_bot_wiring_observe_only():
    import bot
    src = inspect.getsource(bot)
    i_check = src.index("notification_guard.check(state, pair, direct_side, noise_text,")
    i_enqueue = src.index("_enqueue_source(state, source_text, source_ids.get(source_text)")
    i_deliver = src.index("await _deliver_trade_card(context.application, int(chat_id), text, source_image)")
    i_remember = src.index("notification_guard.remember(state, pair, direct_side, noise_source, noise_text,")
    assert i_check < i_enqueue < i_deliver < i_remember
    assert "and notification_guard.enforce():" in src
    assert "route_text=(companion[0] if companion else None)" in src
    assert "nav_sources=(list(companion[1] or []) if companion else None)" in src
    assert "mandatory_amd_alerts + mandatory_level_breakouts + mandatory_pdh_pdl" in src
    assert "asyncio.to_thread(module_weights.observe_delivery" in src
    assert 'CommandHandler("module_weights", _owner_handler(cmd_module_weights))' in src


# ---------- Stage37: исправления аудита ----------

def test_record_without_date_is_outside_lookback_stage37():
    import module_weights as mw
    recs = [{"source": "OB", "status": "TARGET", "entry_dt": ""},
            {"source": "OB", "status": "TARGET", "entry_dt": datetime.now(timezone.utc).isoformat()}]
    assert mw.module_stats(recs)["OB"]["wins"] == 1


def test_card_stop_uses_navigator_sources_stage37():
    nav = ["ORDER BLOCK\nНаправление: LONG\nПара: EUR/USD\nКлючевой уровень: 1.09700\n"]
    out = sj._card_levels("LONG", 1.1, SOURCE_LONG, ROUTE_LONG, None, nav_sources=nav)
    assert out["card_stop"] == 1.097


def test_weight_log_uses_journal_source_name_stage37():
    text = "🟢 LONG EUR/USD\nНаправление: LONG\n⚖️ ДИСБАЛАНС ПОДТВЕРЖДЁН\n"
    assert sj.source_label(text, None) == sj._source(text)
