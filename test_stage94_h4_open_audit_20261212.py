"""Stage94 · аудит H4 Open Sweep / H4 Open Drive / итога свечи H4."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import config as cfg
import h4_open_drive as drive
import h4_open_report as report
import h4_open_sweep as sweep
from test_stage93_h4_open_drive_20261212 import ATR, DRIVE, LINE, LONG_WIN, T0, _market

KEY = "EUR/USD|" + T0.isoformat()
# Line swept slowly: 0.125 ATR at 08:15, 0.3 ATR only at 09:00; no reversal yet.
SLOW_SWEEP = [(1.10000, 1.10020, 1.09990, 1.10000), (1.10000, 1.10010, 1.09975, 1.09980),
              (1.09980, 1.09990, 1.09970, 1.09980), (1.09980, 1.09990, 1.09960, 1.09970),
              (1.09970, 1.09980, 1.09940, 1.09950)]


def _patched(bias=1):
    return [patch.object(sweep, "atr", return_value=ATR), patch.object(drive, "atr", return_value=ATR),
            patch.object(sweep, "_bias", return_value=bias), patch.object(drive, "_bias", return_value=bias),
            patch.object(sweep, "closed_candles", side_effect=lambda bars, tf: list(bars)),
            patch.object(drive, "closed_candles", side_effect=lambda bars, tf: list(bars))]


def _run(fn, *a, bias=1, **kw):
    ps = _patched(bias)
    for p in ps:
        p.start()
    try:
        return fn(*a, **kw)
    finally:
        for p in ps:
            p.stop()


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    for k, v in {"H4OS_PAIRS": ["EUR/USD"], "H4OD_PAIRS": ["EUR/USD"],
                 "H4_OPEN_SWEEP_MODE": "send", "H4_OPEN_DRIVE_MODE": "send"}.items():
        monkeypatch.setattr(cfg, k, v)


def test_sweep_wait_fresh_from_the_deep_bar_not_the_first_poke(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(SLOW_SWEEP)
    wt = _run(sweep.sweep_watch, "EUR/USD", m15, h1, h4, T0)
    assert wt["state"] == "WAIT" and wt["sweep_depth_atr"] >= 0.25
    assert wt["sweep_close_utc"] == (T0 + timedelta(minutes=30)).isoformat()    # first 0.1-ATR poke
    assert wt["ready_close_utc"] == (T0 + timedelta(minutes=75)).isoformat()    # 0.25 ATR reached
    # 09:16 — 46 min after the first poke, 1 min after the depth: the card goes out.
    msgs = _run(sweep.process_market, {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}, [], T0 + timedelta(minutes=76))
    assert len(msgs) == 1 and "ЖДЁМ РАЗВОРОТ ВВЕРХ" in msgs[0]


def test_drive_pending_wait_dropped_after_cancel(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    m15, h1, h4 = _market(DRIVE)
    mk = {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}
    msgs = _run(drive.process_market, mk, [], T0 + timedelta(minutes=31))
    assert len(msgs) == 1 and "ЖДЁМ" in msgs[0]            # Telegram failed: not marked delivered
    m15, h1, h4 = _market(DRIVE + [(1.10130, 1.10150, 1.10000, 1.10020)])   # back to the line
    mk = {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}
    assert _run(drive.process_market, mk, [], T0 + timedelta(minutes=46)) == []
    st = drive._load()
    assert st["pending"] == {} and st["sent"][KEY + "|entry"] == "cancel"


def test_drive_never_against_open_sweep(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    sweep._save({"active": {KEY: {"event": {"side": "SHORT"}}}})
    assert sweep.active_side("EUR/USD", T0.isoformat()) == "SHORT"
    m15, h1, h4 = _market(LONG_WIN)
    mk = {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}
    assert _run(drive.process_market, mk, [], T0 + timedelta(minutes=76)) == []
    assert drive._load()["sent"][KEY + "|entry"] == "skip:sweep_open_opposite"
    # same side is fine
    sweep._save({"active": {KEY: {"event": {"side": "LONG"}}}})
    drive._save({})
    msgs = _run(drive.process_market, mk, [], T0 + timedelta(minutes=76))
    assert len(msgs) == 1 and "ПОКУПКА 🟢" in msgs[0]


def test_sweep_wait_allowed_after_drive_cancel(tmp_path, monkeypatch):
    # Drive down (0.6 ATR, lows 0.35 ATR under the line) → back to the line =
    # ❌ cancel → «смотрим Sweep»: the ⏳ «ждём разворот вверх» may now go out.
    _env(tmp_path, monkeypatch)
    win = [(1.10000, 1.10010, 1.09995, 1.10000), (1.10000, 1.10005, 1.09870, 1.09880),
           (1.09880, 1.10002, 1.09875, 1.09990)]
    m15, h1, h4 = _market(win)
    dv, _ = _run(drive.evaluate_drive, "EUR/USD", m15, h1, h4, T0, None, apply_filters=False)
    assert dv["side"] == "SHORT" and dv["state"] == "CANCEL"
    msgs = _run(sweep.process_market, {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}, [], T0 + timedelta(minutes=46))
    assert len(msgs) == 1 and "ЖДЁМ РАЗВОРОТ ВВЕРХ" in msgs[0]
    # Stage95: during a drive that Drive itself speaks about (H1 down = its
    # filters pass) - nothing from Sweep. H4OS_H1_FILTER off, so only the
    # Drive ownership can block the card here.
    _env(tmp_path / "b", monkeypatch)
    monkeypatch.setattr(cfg, "H4OS_H1_FILTER", "off")
    monkeypatch.setattr(cfg, "H4OS_H4_NOT_AGAINST", False)
    m15, h1, h4 = _market(win[:2])
    assert _run(sweep.process_market, {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}, [],
                T0 + timedelta(minutes=31), bias=-1) == []


def test_report_no_false_no_reversal_when_trigger_exists():
    win = [(1.10000, 1.10010, 1.09990, 1.09995), (1.09995, 1.10000, 1.09920, 1.09930),
           (1.09930, 1.09990, 1.09925, 1.09980), (1.09980, 1.10040, 1.09975, 1.10030)]
    m15, h1, h4 = _market(win + [(1.1003, 1.1004, 1.1002, 1.1003)] * 12)
    # entry cannot be built (no previous H4) - the report must not say "разворота не было"
    with patch.object(sweep, "_prev_h4", return_value=None):
        line = _run(report._sweep_line, "EUR/USD", m15, h1, h4, T0, {})
    assert "разворота не было" not in line


def test_journal_is_readable(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    st = {"sent": {"a": "skip:h1_not_aligned", "b": "skip:sweep_open_opposite"},
          "results": [{"key": KEY, "symbol": "EUR/USD", "side": "LONG", "session": "Лондон",
                       "result": "TP1_BE", "r": 0.5, "t0": T0.isoformat()}]}
    sweep._save(st)
    txt = sweep.stats_text()
    assert "H1 не по направлению" in txt and "ПОКУПКА" in txt and "TP1 + безубыток" in txt
    assert "h1_not_aligned" not in txt and " LONG " not in txt
    drive._save(st)
    txt = drive.stats_text()
    assert "против открытой сделки Sweep" in txt and "ПОКУПКА" in txt


def test_news_window_text_follows_config(monkeypatch):
    monkeypatch.setattr(cfg, "H4OS_NEWS_MINUTES", 45)
    m15, h1, h4 = _market(LONG_WIN)
    e, _ = _run(drive.evaluate_drive, "EUR/USD", m15, h1, h4, T0, None)
    assert "Новости ±45 мин" in drive.format_entry(e)
