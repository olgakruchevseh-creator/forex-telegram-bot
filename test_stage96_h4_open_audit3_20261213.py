"""Stage96 · третий аудит H4 Open Sweep / H4 Open Drive / итога свечи H4."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import config as cfg
import h4_open_drive as drive
import h4_open_report as report
import h4_open_sweep as sweep
from analysis import Candle
from test_stage93_h4_open_drive_20261212 import DRIVE, LONG_WIN, T0, _iso, _market
from test_stage94_h4_open_audit_20261212 import KEY, _env, _run


def _mk(m15, h1, h4):
    return {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}


# Small poke UP (0.125 ATR, SHORT side) first, then a DEEP wick sweep DOWN
# (0.30 ATR) that closes back - the classic sweep; no reversal close yet.
POKE_UP_THEN_DEEP_DOWN = [(1.10000, 1.10025, 1.09995, 1.10010),
                          (1.10010, 1.10015, 1.09940, 1.10000),
                          (1.10000, 1.10010, 1.09990, 1.10005)]


# ── 1. Сторона «ЖДЁМ РАЗВОРОТ» — по глубокому снятию, а не по первому уколу ──
def test_wait_side_is_the_deep_sweep_not_the_first_poke(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(POKE_UP_THEN_DEEP_DOWN)
    wt = _run(sweep.sweep_watch, "EUR/USD", m15, h1, h4, T0)
    assert wt["side"] == "LONG" and wt["state"] == "WAIT"
    assert abs(wt["sweep_depth_atr"] - 0.30) < 1e-6 and wt["sweep_price"] == 1.09940
    assert wt["ready_close_utc"] == (T0 + timedelta(minutes=30)).isoformat()
    msgs = _run(sweep.process_market, _mk(m15, h1, h4), [], T0 + timedelta(minutes=46))
    assert len(msgs) == 1 and "ЖДЁМ РАЗВОРОТ ВВЕРХ" in msgs[0]


def test_wait_side_without_deep_sweep_is_first_poke_and_sends_nothing(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(POKE_UP_THEN_DEEP_DOWN[:1] + [(1.10010, 1.10015, 1.09965, 1.10000)])  # 0.175 ATR
    wt = _run(sweep.sweep_watch, "EUR/USD", m15, h1, h4, T0)
    assert wt["side"] == "SHORT" and wt["sweep_depth_atr"] < 0.25
    assert _run(sweep.process_market, _mk(m15, h1, h4), [], T0 + timedelta(minutes=31)) == []


def test_wait_side_does_not_repaint_after_it_is_deep():
    win = POKE_UP_THEN_DEEP_DOWN + [(1.10005, 1.10070, 1.09990, 1.10010)]   # later deep UP wick as well
    m15, h1, h4 = _market(win)
    assert _run(sweep.sweep_watch, "EUR/USD", m15, h1, h4, T0)["side"] == "LONG"


# ── 2. Drive молчит (наблюдение / свеча решена) → Sweep не глушится ──
def test_silent_drive_does_not_own_the_move(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(DRIVE)
    assert _run(drive.claims_move, "EUR/USD", m15, h1, h4, T0, "SHORT")[0] is True
    monkeypatch.setattr(cfg, "H4_OPEN_DRIVE_MODE", "observe")
    assert _run(drive.claims_move, "EUR/USD", m15, h1, h4, T0, "SHORT")[0] is False
    monkeypatch.setattr(cfg, "H4_OPEN_DRIVE_MODE", "send")
    drive._save({"sent": {KEY + "|entry": "late"}})
    assert _run(drive.claims_move, "EUR/USD", m15, h1, h4, T0, "SHORT")[0] is False
    drive._save({"sent": {KEY + "|wait": "sent", KEY + "|entry": "late"}})   # it spoke: still owns
    assert _run(drive.claims_move, "EUR/USD", m15, h1, h4, T0, "SHORT")[0] is True


def test_late_drive_entry_does_not_own(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(LONG_WIN)
    tc = T0 + timedelta(minutes=75)
    assert _run(drive.claims_move, "EUR/USD", m15, h1, h4, T0, "SHORT", tc + timedelta(minutes=5))[0]
    assert not _run(drive.claims_move, "EUR/USD", m15, h1, h4, T0, "SHORT", tc + timedelta(minutes=40))[0]


# ── 3. Повтор неотправленной карточки: стоп уже задет → не повторять ──
def test_sweep_retry_dropped_when_stop_already_hit(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    win = [(1.10000, 1.10010, 1.09990, 1.10000), (1.10000, 1.10005, 1.09950, 1.09960),
           (1.09960, 1.10030, 1.09955, 1.10025)]                     # снятие + разворот → вход
    m15, h1, h4 = _market(win)
    msgs = _run(sweep.process_market, _mk(m15, h1, h4), [], T0 + timedelta(minutes=46))
    assert len(msgs) == 1 and "ПОКУПКА" in msgs[0]                   # Telegram failed - not delivered
    m15, h1, h4 = _market(win + [(1.10025, 1.10030, 1.09900, 1.09910)])   # stop touched
    assert _run(sweep.process_market, _mk(m15, h1, h4), [], T0 + timedelta(minutes=61)) == []
    st = sweep._load()
    assert st["pending"] == {} and st["sent"][KEY] == "moved"


def test_drive_retry_dropped_when_price_ran(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(LONG_WIN)
    msgs = _run(drive.process_market, _mk(m15, h1, h4), [], T0 + timedelta(minutes=76))
    assert len(msgs) == 1 and "ПОКУПКА" in msgs[0]
    m15, h1, h4 = _market(LONG_WIN + [(1.10128, 1.10300, 1.10120, 1.10290)])   # ran > 0.5R
    assert _run(drive.process_market, _mk(m15, h1, h4), [], T0 + timedelta(minutes=91)) == []
    assert drive._load()["sent"][KEY + "|entry"] == "moved"


def test_retry_kept_when_price_still_near_entry(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(LONG_WIN)
    first = _run(drive.process_market, _mk(m15, h1, h4), [], T0 + timedelta(minutes=76))
    m15, h1, h4 = _market(LONG_WIN + [(1.10128, 1.10135, 1.10120, 1.10130)])
    assert _run(drive.process_market, _mk(m15, h1, h4), [], T0 + timedelta(minutes=91)) == first


# ── 4. Нет прошлой H4 → вход строится с TP2 = 2R (раньше молча пропадал) ──
def test_no_previous_h4_falls_back_to_2r():
    win = [(1.10000, 1.10010, 1.09990, 1.10000), (1.10000, 1.10005, 1.09950, 1.09960),
           (1.09960, 1.10030, 1.09955, 1.10025)]
    m15, h1, h4 = _market(win)
    m15 = m15[-(len(win) + 4):]                                     # only 1 h before the open
    e, reason = _run(sweep.evaluate_window, "EUR/USD", m15, h1, h4, T0, None, apply_filters=False)
    assert reason == "ok" and e["tp1_src"] == "1R" and "прошлой H4 нет" in e["tp2_src"]
    assert abs(e["rr_tp2"] - 2.0) < 1e-9 and e["prev_h4_low"] is None
    m15, h1, h4 = _market(LONG_WIN)
    m15 = m15[-(len(LONG_WIN) + 4):]
    d, reason = _run(drive.evaluate_drive, "EUR/USD", m15, h1, h4, T0, None, apply_filters=False)
    assert reason == "ok" and d["state"] == "ENTRY" and abs(d["rr_tp2"] - 2.0) < 1e-9
    assert "БЕЗ" not in drive.format_entry(d) and "прошлой H4 нет" in drive.format_entry(d)


def test_targets_rule_unchanged_with_previous_h4():
    tp1, s1, tp2, s2 = sweep.targets(1.1, 0.001, 1, (1.0990, 1.1008), 1.618)
    assert tp1 == 1.1008 and s1 == "хай прошлой H4"                 # 0.8R - inside 0.6..1R
    assert abs(tp2 - (1.0990 + 1.618 * 0.0018)) < 1e-12 and s2 == "1.618 прошлой H4"
    tp1, s1, tp2, s2 = sweep.targets(1.1, 0.001, 1, (1.0990, 1.1008), 1.618, tp1_from_prev=False)
    assert tp1 == 1.101 and s1 == "1R"
    tp1, s1, tp2, s2 = sweep.targets(1.0970, 0.001, -1, (1.0990, 1.1008), 1.618)
    assert s1 == "1R" and s2.startswith("2R") and abs(tp2 - 1.095) < 1e-12   # 1.618 вниз уже позади


# ── 5. Закрытие перед выходными — по Нью-Йорку (летом 21:00 UTC) ──
def test_weekend_close_follows_new_york_time():
    w = sweep.weekend_close_after
    utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
    assert w(utc(2026, 12, 11, 13)) == utc(2026, 12, 11, 22)        # зима: как раньше
    assert w(utc(2026, 12, 9, 13)) == utc(2026, 12, 11, 22)
    assert w(utc(2026, 6, 12, 13)) == utc(2026, 6, 12, 21)          # лето: 17:00 NY = 21:00 UTC
    assert w(utc(2026, 3, 13, 13)) == utc(2026, 3, 13, 21)          # после перехода в США (8 марта)
    assert w(utc(2026, 11, 6, 13)) == utc(2026, 11, 6, 22)          # после перехода обратно (1 ноября)


def test_summer_friday_trade_closed_on_last_bar_not_on_monday():
    t = datetime(2026, 6, 12, 13, 0, tzinfo=timezone.utc)
    e = {"side": "LONG", "entry": 1.1, "stop": 1.099, "risk": 0.001, "tp1": 1.101, "tp2": 1.103,
         "trigger_close_utc": t.isoformat()}
    bars = [Candle(_iso(t + timedelta(minutes=15 * i)), 1.1004, 1.1006, 1.1002, 1.1004) for i in range(32)]
    o = sweep.simulate(e, bars)                                     # last bar 20:45, closes 21:00
    assert o["result"] == "TIMEOUT" and o.get("weekend") and o["closed_dt"] == bars[-1].dt


# ── 6. «⌛ БЕЗ ВХОДА» — точная причина ──
def test_no_entry_reason_is_exact():
    assert sweep.why_no_entry("late") == "сигнал найден поздно"
    assert sweep.why_no_entry("skip:news") == "вход отсеян: новости"
    assert sweep.why_no_entry("skip:drive_open_opposite") == "вход отсеян: против открытой сделки Drive"
    assert sweep.why_no_entry("observe") == "режим наблюдения"
    assert sweep.hours_label(120) == "2 ч" and sweep.hours_label(90) == "1 ч 30 мин" \
        and sweep.hours_label(45) == "45 мин"


def test_window_label_follows_config(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "H4OD_WINDOW_MINUTES", 90)
    e = {"symbol": "EUR/USD", "side": "LONG", "state": "EXPIRED", "line": 1.1}
    assert "Окно 1 ч 30 мин закрылось" in drive.format_resolution(e)


# ── 7. Итог свечи: выключенный модуль не попадает в итог ──
def test_report_skips_disabled_module(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    win = [(1.10000, 1.10010, 1.09990, 1.10000), (1.10000, 1.10005, 1.09950, 1.09960),
           (1.09960, 1.10030, 1.09955, 1.10025)] + [(1.10025, 1.10030, 1.10020, 1.10025)] * 13
    m15, h1, h4 = _market(win)
    assert "Open Sweep" in _run(report.build_report, _mk(m15, h1, h4), T0)
    monkeypatch.setattr(cfg, "H4_OPEN_SWEEP_ENABLED", False)
    assert "Open Sweep" not in _run(report.build_report, _mk(m15, h1, h4), T0)


def test_report_undecided_setup_not_shown_as_signal(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    win = [(1.10000, 1.10010, 1.09990, 1.10000), (1.10000, 1.10005, 1.09950, 1.09960),
           (1.09960, 1.10030, 1.09955, 1.10025)] + [(1.10025, 1.10030, 1.10020, 1.10025)] * 13
    m15, h1, h4 = _market(win)
    assert "карточки не было" in _run(report.build_report, _mk(m15, h1, h4), T0)


def test_report_filtered_drive_says_so(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    win = DRIVE + [(1.10130, 1.10150, 1.10000, 1.10020)] + [(1.10020, 1.10030, 1.10010, 1.10020)] * 13
    m15, h1, h4 = _market(win)
    drive._save({"sent": {KEY + "|entry": "skip:h1_not_aligned"}})
    txt = _run(report.build_report, _mk(m15, h1, h4), T0)
    assert "ложный · без карточки: H1 не по направлению" in txt
