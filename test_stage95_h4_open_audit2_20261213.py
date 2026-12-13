"""Stage95 · второй аудит H4 Open Sweep / H4 Open Drive / итога свечи H4."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import config as cfg
import h4_open_drive as drive
import h4_open_report as report
import h4_open_sweep as sweep
from analysis import Candle
from test_stage93_h4_open_drive_20261212 import DRIVE, T0, _iso, _market
from test_stage94_h4_open_audit_20261212 import KEY, _env, _run


def _mk(m15, h1, h4):
    return {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}


# ── 1. Drive отсеял рывок по H1 → это снятие против тренда, Sweep шлёт ⏳ ──
def test_counter_trend_drive_gets_sweep_wait_card(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(DRIVE)                      # рывок вверх 0.65 ATR, H1 вниз
    now = T0 + timedelta(minutes=31)
    owned, dv = _run(drive.claims_move, "EUR/USD", m15, h1, h4, T0, "SHORT", bias=-1)
    assert dv["side"] == "LONG" and not owned
    s = _run(sweep.process_market, _mk(m15, h1, h4), [], now, bias=-1)
    d = _run(drive.process_market, _mk(m15, h1, h4), [], now, bias=-1)
    assert len(s) == 1 and "ЖДЁМ РАЗВОРОТ ВНИЗ" in s[0] and d == []


def test_trend_drive_owned_by_drive_only(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    monkeypatch.setattr(cfg, "H4OS_H1_FILTER", "off")
    monkeypatch.setattr(cfg, "H4OS_H4_NOT_AGAINST", False)
    m15, h1, h4 = _market(DRIVE)                      # H1 вверх: Drive говорит сам
    now = T0 + timedelta(minutes=31)
    assert _run(sweep.process_market, _mk(m15, h1, h4), [], now, bias=1) == []
    d = _run(drive.process_market, _mk(m15, h1, h4), [], now, bias=1)
    assert len(d) == 1 and "ЖДЁМ ПОКУПКУ" in d[0]


def test_drive_disabled_never_blocks_sweep(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    monkeypatch.setattr(cfg, "H4_OPEN_DRIVE_ENABLED", False)
    m15, h1, h4 = _market(DRIVE)
    assert _run(drive.claims_move, "EUR/USD", m15, h1, h4, T0, "SHORT", bias=1) == (False, None)


# ── 2. Разворотная свеча проколола глубже: точка снятия = точка стопа ──
def test_outside_trigger_bar_is_the_sweep_point():
    win = [(1.10000, 1.10010, 1.09990, 1.10000), (1.10000, 1.10005, 1.09970, 1.09980),
           (1.09980, 1.10030, 1.09940, 1.10025)]
    m15, h1, h4 = _market(win)
    e, reason = _run(sweep.evaluate_window, "EUR/USD", m15, h1, h4, T0, None, apply_filters=False)
    assert reason == "ok" and e["side"] == "LONG"
    assert e["sweep_price"] == 1.09940 and e["sweep_dt"] == e["trigger_dt"]
    assert e["stop"] < e["sweep_price"]


# ── 3. Пятница: сделка не переносится через выходные ──
def _fri_trade(side="LONG"):
    t = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)          # пятница
    return {"side": side, "entry": 1.1, "stop": 1.099, "risk": 0.001, "tp1": 1.101, "tp2": 1.103,
            "trigger_close_utc": t.isoformat()}


def _bars(start, n, px):
    return [Candle(_iso(start + timedelta(minutes=15 * i)), px, px + .0002, px - .0002, px) for i in range(n)]


def test_friday_trade_closed_before_weekend():
    e = _fri_trade()
    t = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
    after = _bars(t, 36, 1.1004)                                    # до 21:45 включительно
    sunday = _bars(datetime(2026, 12, 13, 22, 0, tzinfo=timezone.utc), 4, 1.0950)   # гэп вниз
    o = sweep.simulate(e, after + sunday)
    assert o["result"] == "TIMEOUT" and o.get("weekend") and o["closed_dt"] == after[-1].dt
    assert abs(o["r"] - 0.4) < 1e-6                                 # по пятнице, не по гэпу


def test_friday_missing_last_bars_closes_at_last_known():
    e = _fri_trade()
    t = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
    after = _bars(t, 20, 1.1003)                                    # данные обрываются в 17:45
    sunday = _bars(datetime(2026, 12, 13, 22, 0, tzinfo=timezone.utc), 4, 1.0950)
    o = sweep.simulate(e, after + sunday)
    assert o["result"] == "TIMEOUT" and o["closed_dt"] == after[-1].dt and abs(o["r"] - 0.3) < 1e-6


def test_weekday_trade_unchanged_and_switch_off(monkeypatch):
    e = _fri_trade()
    t = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
    bars = _bars(t, 36, 1.1004) + _bars(datetime(2026, 12, 13, 22, 0, tzinfo=timezone.utc), 4, 1.0950)
    monkeypatch.setattr(cfg, "H4OS_CLOSE_BEFORE_WEEKEND", False)
    o = sweep.simulate(e, bars)                                     # как раньше: закрытие по воскресному гэпу
    assert o["result"] == "TIMEOUT" and not o.get("weekend") and o["r"] < -4
    e2 = dict(e, trigger_close_utc=datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc).isoformat())
    monkeypatch.setattr(cfg, "H4OS_CLOSE_BEFORE_WEEKEND", True)
    assert sweep.simulate(e2, _bars(datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc), 10, 1.1004))["result"] == "OPEN"


def test_weekend_note_in_followup_text(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    e = dict(_fri_trade(), key="EUR/USD|2026-12-11T12:00:00+00:00", symbol="EUR/USD",
             t0="2026-12-11T12:00:00+00:00", session="Нью-Йорк")
    (tmp_path / "h4_open_sweep_state.json").write_text(json.dumps(
        {"active": {e["key"]: {"event": e, "tp1": False, "notified": []}}}))
    t = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)
    m15 = _bars(t, 36, 1.1004)
    out = sweep.followups({"EUR/USD": {"M15": m15}}, now=datetime(2026, 12, 11, 22, 5, tzinfo=timezone.utc))
    assert any("пятница, перед выходными" in txt for _, txt in out)


# ── 4. Нерешённая свеча не висит в журнале «ждём» ──
def test_undecided_sweep_watch_cleared_after_8h(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    win = [(1.10000, 1.10010, 1.09990, 1.10000), (1.10000, 1.10005, 1.09950, 1.09960),
           (1.09960, 1.10030, 1.09955, 1.10025)]                     # снятие + разворот
    m15, h1, h4 = _market(win)
    wt = {"key": KEY, "symbol": "EUR/USD", "side": "LONG", "t0": T0.isoformat(),
          "sweep_price": 1.0995, "line": 1.1}
    (tmp_path / "h4_open_sweep_state.json").write_text(json.dumps({"watch": {KEY: {"event": wt}}, "sent": {}}))
    _run(sweep.followups, _mk(m15, h1, h4), T0 + timedelta(hours=2))
    assert KEY in json.loads((tmp_path / "h4_open_sweep_state.json").read_text())["watch"]
    _run(sweep.followups, _mk(m15, h1, h4), T0 + timedelta(hours=9))
    assert KEY not in json.loads((tmp_path / "h4_open_sweep_state.json").read_text())["watch"]


# ── 5. Итог свечи: считаются только реально отправленные входы ──
def test_report_counts_sent_entries_only(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    win = [(1.10000, 1.10010, 1.09990, 1.10000), (1.10000, 1.10005, 1.09950, 1.09960),
           (1.09960, 1.10030, 1.09955, 1.10025)] + [(1.10025, 1.10030, 1.10020, 1.10025)] * 13
    m15, h1, h4 = _market(win)
    (tmp_path / "h4_open_sweep_state.json").write_text(json.dumps({"sent": {KEY: "skip:h1_not_aligned"}}))
    txt = _run(report.build_report, _mk(m15, h1, h4), T0)
    assert "вход отсеян" in txt and "входов отправлено 0" in txt
    (tmp_path / "h4_open_sweep_state.json").write_text(json.dumps({"sent": {KEY: "sent"}}))
    assert "входов отправлено 1" in _run(report.build_report, _mk(m15, h1, h4), T0)


def test_report_incomplete_pair_not_misread(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market([(1.10000, 1.10010, 1.09990, 1.10000)] * 10)   # только 2.5 ч из 4
    txt = _run(report.build_report, _mk(m15, h1, h4), T0)
    assert "ещё не полная" in txt and "закрытие" not in txt.split("\n")[1]
