"""Stage63 — раунд 9: Navigator и Release Guard.

1. Доставка «ОТКАТ ВНУТРИ … — СДЕЛКУ НЕ СНИМАЕМ» больше не закрывает маршрут.
2. Цели, прогресс, откат и M15-контроль считаются только по свечам ПОСЛЕ входа
   (сигнальная H1 и M5 внутри неё — до карточки).
3. Пустой набор свечей после входа не роняет весь цикл сопровождения.
4. Один парсер уровня отмены для Release Guard, Navigator и M15-входа.
5. Next Pivot ближе минимума TR1 не становится TR1 (Pivot «никогда не veto»).
6. Прогресс и режим маршрута читаются из карточки Навигатора.
"""
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import config as cfg
import signal_navigator as N
import signal_release_guard as G
import signal_contract as SC
import pattern_entry_m15 as PE
from analysis import Candle


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))


def _route(**extra):
    item = {"key": "k", "symbol": "EUR/USD", "side": "LONG", "anchor": 1.1000,
            "targets": [{"name": "TR1", "tf": "H4", "price": 1.1100}], "target": 1.1100,
            "sources": "Levels", "start_h1": "2026-09-09 00:00:00",
            "last_h1": "2026-09-09 00:00:00", "last_target_dt": "", "reached_count": 0,
            "near_for": 0, "status": "ACTIVE", "invalidation": 1.0950}
    item.update(extra)
    return item


def _h1_day(rows, day="2026-09-09"):
    flat = [Candle(f"2026-09-08 {i:02d}:00:00", 1.1, 1.101, 1.099, 1.1) for i in range(20)]
    return flat + [Candle(f"{day} {i:02d}:00:00", *row) for i, row in enumerate(rows)]


def _run(data, m5=(), pb_mode="PULLBACK"):
    def closed(values, minutes):
        return data if minutes == 60 else (list(m5) if minutes == 5 else [])
    pb = SimpleNamespace(mode=pb_mode, bars=2, move_atr=1.0)
    with patch.object(N.movement_progress, "closed_candles", side_effect=closed), \
         patch.object(N, "closed_candles", side_effect=closed), \
         patch.object(N.pullback_regime, "classify", return_value=pb), \
         patch.object(N, "_opposite_confirmed", return_value=False), \
         patch.object(N.structure_context, "analyze_symbol", return_value=None), \
         patch.object(N, "_continuation_check", return_value=[]):
        return N.process_lifecycle({"EUR/USD": {"H1": data, "M5": list(m5)}}, {})


# ── 1. pullback alert keeps the route ──
def test_pullback_hold_keeps_route_and_tr_is_reported_later():
    N._save({"active": {"EUR/USD": _route()}})
    rows = [(1.1, 1.101, 1.099, 1.1)]
    sequence = [(1.1000, 1.1060, 1.0995, 1.1055), (1.1055, 1.1058, 1.1010, 1.1015),
                (1.1015, 1.1110, 1.1012, 1.1105)]
    titles = []
    for row in sequence:
        rows.append(row)
        for message in _run(_h1_day(rows)):
            titles.append(message.splitlines()[1])
            N.mark_lifecycle_delivered(message)
    assert titles == ["↩️ ОТКАТ ВНУТРИ LONG — СДЕЛКУ НЕ СНИМАЕМ", "🏆 МАРШРУТ ПОЛНОСТЬЮ ОТРАБОТАН"]


def test_pullback_hold_delivery_leaves_route_active():
    N._save({"active": {"EUR/USD": _route()}})
    rows = [(1.1, 1.101, 1.099, 1.1), (1.1000, 1.1060, 1.0995, 1.1055),
            (1.1055, 1.1058, 1.1010, 1.1015)]
    _run(_h1_day(rows[:2]))
    messages = _run(_h1_day(rows))
    assert messages and "СДЕЛКУ НЕ СНИМАЕМ" in messages[0]
    N.mark_lifecycle_delivered(messages[0])
    assert N._load()["active"]["EUR/USD"]["status"] == "ACTIVE"


def test_pullback_flag_off_restores_old_closing(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE63_NAV_PULLBACK_KEEPS_ROUTE", False)
    N._save({"active": {"EUR/USD": _route()}})
    rows = [(1.1, 1.101, 1.099, 1.1), (1.1000, 1.1060, 1.0995, 1.1055),
            (1.1055, 1.1058, 1.1010, 1.1015)]
    _run(_h1_day(rows[:2]))
    messages = _run(_h1_day(rows))
    N.mark_lifecycle_delivered(messages[0])
    assert "EUR/USD" not in (N._load().get("active") or {})


# ── 2. only post-entry bars ──
def _signal_hour():
    h1 = [Candle(f"2026-09-09 {i:02d}:00:00", 1.1, 1.101, 1.099, 1.1) for i in range(10)]
    h1.append(Candle("2026-09-09 10:00:00", 1.0990, 1.1070, 1.0985, 1.1000))
    m5 = [Candle(f"2026-09-09 10:{m:02d}:00", 1.10, 1.1070 if m == 30 else 1.1005, 1.0995, 1.1)
          for m in range(0, 60, 5)]
    m5.append(Candle("2026-09-09 11:00:00", 1.1000, 1.1004, 1.0996, 1.1001))
    return h1, m5


def test_pre_signal_m5_wick_does_not_reach_tr1():
    h1, m5 = _signal_hour()
    item = _route(targets=[{"name": "TR1", "tf": "H4", "price": 1.1060},
                           {"name": "TR2", "tf": "D1", "price": 1.1120}], target=1.1060,
                  start_h1="2026-09-09 10:00:00", last_h1="2026-09-09 10:00:00")
    N._save({"active": {"EUR/USD": item}})
    assert _run(h1, m5) == []


def test_post_signal_m5_still_reaches_tr1():
    h1, m5 = _signal_hour()
    m5.append(Candle("2026-09-09 11:05:00", 1.1001, 1.1065, 1.1000, 1.1060))
    item = _route(targets=[{"name": "TR1", "tf": "H4", "price": 1.1060},
                           {"name": "TR2", "tf": "D1", "price": 1.1120}], target=1.1060,
                  start_h1="2026-09-09 10:00:00", last_h1="2026-09-09 10:00:00")
    N._save({"active": {"EUR/USD": item}})
    messages = _run(h1, m5)
    assert messages and "TR1 ПРОЙДЕН" in messages[0]


def test_signal_h1_wick_is_not_the_impulse_of_a_pullback():
    # Signal H1 (00:00) had a high of 1.1080 before entry at its close 1.1000.
    # After entry price drifts flat: no pullback of a move that never happened.
    N._save({"active": {"EUR/USD": _route(targets=[{"name": "TR1", "tf": "H4", "price": 1.1200}],
                                          target=1.1200)}})
    rows = [(1.0990, 1.1080, 1.0985, 1.1000), (1.1000, 1.1006, 1.0994, 1.1002)]
    assert _run(_h1_day(rows)) == []


def test_entry_after_takes_later_ltf_event_close():
    m15 = ("ORDER BLOCK\n💱 Пара: EUR/USD\nНаправление: LONG\nТаймфрейм: M15\n"
           "🕐 Время закрытия: 09.09.2026 · 13:15 (Europe/Amsterdam) · H1 закрыта")
    assert N._entry_after("2026-09-09 10:00:00", []) == "2026-09-09 11:00:00"
    assert N._entry_after("2026-09-09 10:00:00", [m15]) == "2026-09-09 11:15:00"


def test_register_card_stores_entry_after():
    master = {"symbol": "EUR/USD", "side": "LONG", "quality": 90, "confidence": 86, "gap": .1,
              "senior_n": 3, "junior_n": 3, "evidence": []}
    route = {"side": "LONG", "mode": "IMPULSE", "anchor": 1.10, "current": 1.10,
             "target": 1.12, "target_tf": "H4", "progress": 0, "remaining": 100}
    src = "🧩 ПАТТЕРН ПОДТВЕРЖДЁН\n💱 Пара: EUR/USD\nНаправление: LONG"
    card = N.format_confirmed(master, route, [src])
    N.register_card(card, [src], "2026-09-09 10:00:00")
    pending = next(iter(N._load()["pending_cards"].values()))
    assert pending["scenario"]["entry_after"] == "2026-09-09 11:00:00"


def test_m15_warning_ignores_pre_entry_bars():
    m15 = [Candle(f"2026-09-09 {6 + (i * 15) // 60:02d}:{(i * 15) % 60:02d}:00", 1.1, 1.1003, 1.099, 1.1)
           for i in range(20)]
    # last three M15 (10:15, 10:30, 10:45) fall hard — all inside the signal H1.
    for k in (-3, -2, -1):
        b = m15[k]
        m15[k] = Candle(b.dt, 1.1000 - .0006 * (k + 3), 1.1001 - .0006 * (k + 3),
                        1.0990 - .0006 * (k + 4), 1.0994 - .0006 * (k + 3))
    item = _route(sources="Liquidity Sweep", start_h1="2026-09-09 10:00:00")
    with patch.object(N.movement_progress, "closed_candles", return_value=m15):
        assert N._post_signal_m15_pullback_risk(item, {"M15": m15}) is None


# ── 3. empty post-entry bars ──
def test_m15_warning_without_post_entry_bars_does_not_raise():
    h1 = [Candle(f"2026-09-09 {i:02d}:00:00", 1.1, 1.101, 1.099, 1.1) for i in range(11)]
    item = _route(start_h1="2026-09-09 10:00:00", last_h1="2026-09-09 10:00:00")
    N._save({"active": {"EUR/USD": item}})
    risk = {"dt": "x", "bars": 3, "move_atr": .5, "entry_cross": False, "invalidation_risk": False}
    with patch.object(N, "_post_signal_m15_pullback_risk", return_value=risk):
        assert _run(h1, m5=[]) == []


# ── 4. one invalidation parser ──
SMC = ("SMART MONEY 62-26\n💱 Пара: EUR/USD\nНаправление: LONG\n"
       "Отмена: закрытие H1 ниже 1.09876 · до отмены 1.30 ATR")
ZZ = "ZIGZAG\nНаправление: LONG\nОтмена (H1): закрытие H1 ниже 1.09500 (свинг ZigZag H1 ± 0.12 ATR)"
OB = "ORDER BLOCK\nНаправление: LONG\nЗона Order Block: 1.09900–1.10000"
BPR = "BALANCED PRICE RANGE\nНаправление: SHORT\n📦 Зона BPR: 1.10010 – 1.10050"
LEVELS = "РЕТЕСТ УРОВНЯ\nНаправление: LONG\n📍 Зона: 1.0950–1.0970\nКлючевой уровень: 1.0960"
KEY = "СНЯТИЕ ЛИКВИДНОСТИ\nНаправление: LONG\nКлючевой уровень: 1.09420"


def test_shared_parser_reads_text_form_stops():
    assert SC.card_invalidation(SMC) == pytest.approx(1.09876)
    assert SC.card_invalidation(ZZ) == pytest.approx(1.095)
    assert SC.card_invalidation("Отмена (H1): нет подтверждённого свинга ZigZag H1 — уровень не задан") is None
    assert SC.card_invalidation("Отмена ранее подтверждённого сценария: 1.1000") is None


def test_guard_blocks_breached_text_form_stop():
    bars = [Candle("2026-09-09 10:00:00", 1.0990, 1.0995, 1.0975, 1.0980)]
    assert G._execution_check(SMC, "LONG", bars) == "stop_already_breached"
    assert G._execution_check(ZZ, "LONG", [Candle("t", 1.1, 1.1, 1.09, 1.0949)]) == "stop_already_breached"
    assert G._execution_check(SMC, "LONG", [Candle("t", 1.1, 1.1, 1.099, 1.1000)]) is None


def test_guard_flag_off_restores_old_regex(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE63_GUARD_SHARED_INVALIDATION", False)
    bars = [Candle("2026-09-09 10:00:00", 1.0990, 1.0995, 1.0975, 1.0980)]
    assert G._execution_check(SMC, "LONG", bars) is None


def test_navigator_invalidation_uses_module_stop_and_all_zones():
    assert N._source_invalidation([SMC], "LONG") == pytest.approx(1.09876)
    assert N._source_invalidation([OB], "LONG") == pytest.approx(1.099)
    assert N._source_invalidation([BPR], "SHORT") == pytest.approx(1.1005)
    # unchanged cases
    assert N._source_invalidation([LEVELS], "LONG") == pytest.approx(1.095)
    assert N._source_invalidation([KEY], "LONG") == pytest.approx(1.0942)


def test_rr_line_appears_for_smc_route():
    route = {"current": 1.1000}
    lines = N._rr_card_lines("EUR/USD", "LONG", route, [{"price": 1.1050}], [SMC])
    assert lines and "До отмены 1.09876" in lines[0]


def test_m15_entry_module_uses_the_same_tables():
    assert PE._INVAL_LABELS is SC.INVALIDATION_LABELS
    assert PE._INVAL_EXCLUDE is SC.INVALIDATION_EXCLUDE
    assert PE._PRICE is SC.PRICE_RE


# ── 5. Next Pivot ──
def _h1_atr_market(step=.0010):
    return {"H1": [Candle(f"2026-09-0{1 + i // 24} {i % 24:02d}:00:00", 1.1, 1.1 + step / 2,
                          1.1 - step / 2, 1.1) for i in range(40)]}


def _pivot(low, high, side="LONG"):
    return {"side": side, "zone_low": low, "zone_high": high, "probability": 70, "samples": 9}


def test_near_pivot_is_not_tr1():
    route = {"side": "LONG", "mode": "IMPULSE", "anchor": 1.1, "current": 1.1,
             "target": 1.1030, "target_tf": "H4", "targets": [{"price": 1.1030, "tf": "H4"}]}
    adjusted = N._route_with_next_pivot(route, _pivot(1.1003, 1.1008), _h1_atr_market())
    assert adjusted["targets"][0]["tf"] == "H4"
    far = N._route_with_next_pivot(route, _pivot(1.1012, 1.1016), _h1_atr_market())
    assert far["targets"][0]["tf"] == "Next Pivot H1"


def test_near_pivot_does_not_shrink_pullback():
    route = {"side": "LONG", "mode": "PULLBACK", "anchor": 1.1, "current": 1.1,
             "target": 1.1030, "target_tf": "H4", "targets": [{"price": 1.1030, "tf": "H4"}]}
    adjusted = N._route_with_next_pivot(route, _pivot(1.1002, 1.1005), _h1_atr_market())
    assert adjusted["targets"] == [{"price": 1.1030, "tf": "H4"}]


def test_pivot_without_market_keeps_old_behaviour():
    route = {"side": "LONG", "mode": "IMPULSE", "anchor": 1.1, "current": 1.1,
             "target": 1.1030, "target_tf": "H4", "targets": [{"price": 1.1030, "tf": "H4"}]}
    adjusted = N._route_with_next_pivot(route, _pivot(1.1003, 1.1008))
    assert adjusted["targets"][0]["tf"] == "Next Pivot H1"


# ── 6. card fields ──
def test_scenario_reads_decorated_pullback_mode_and_progress():
    card = ("🧭 НАВИГАТОР СОПРОВОЖДАЕТ СИГНАЛ\n💱 Пара: EUR/USD\nНаправление: LONG 🟢\n"
            "Режим: ПОДТВЕРЖДЁННЫЙ ОТКАТ ПРОТИВ HTF\nНачало маршрута H1: 1.10000\n"
            "• TR1 (H4): 1.10500 · на 100% общего маршрута\n"
            "Общий маршрут до TR1 пройден: 12%\n")
    scenario = N._scenario_from_card(card)
    assert scenario["mode"] == "PULLBACK"
    assert scenario["last_progress"] == 12


def test_stage63_flags_present():
    for name in ("STAGE63_NAV_PULLBACK_KEEPS_ROUTE", "STAGE63_NAV_POST_ENTRY_BARS",
                 "STAGE63_GUARD_SHARED_INVALIDATION", "STAGE63_NAV_SHARED_INVALIDATION",
                 "STAGE63_NAV_PIVOT_MIN_TR1", "STAGE63_NAV_CARD_FIELDS"):
        assert getattr(cfg, name) is True
