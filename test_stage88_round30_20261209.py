"""Stage88 · раунд 30: CRT свежий кандидат, тихие выходы после ALLOWED, путь карточки в /h1_blocks."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

import config as cfg
import crt_candle_range as crt
import h1_block_export as hx
from analysis import Candle


def c(i, o=100.4, h=100.8, l=100.2, cl=100.5):
    return Candle(str(i), o, h, l, cl)


def _crt_bars(extra=0):
    h1 = [c(i) for i in range(25)]
    h1[22] = c(22, 100.4, 101.0, 100.0, 100.6)   # reference
    h1[23] = c(23, 100.3, 100.7, 99.8, 100.2)    # low sweep + return
    h1[24] = c(24, 100.3, 100.9, 100.2, 100.8)   # reclaim of midpoint (confirmation)
    for k in range(extra):
        h1.append(c(25 + k))                     # neutral bars after confirmation
    return h1


def _detect(h1, **kw):
    other = [c(i) for i in range(25)]
    with patch.object(crt, "atr", return_value=.5), patch.object(crt, "_bias", return_value=1), \
            patch.object(crt.amd_power_of_three, "detect_amd", return_value=None):
        return crt.detect_crt("EUR/USD", h1, other, other, {"EUR": .1, "USD": 0}, **kw)


def test_crt_skip_keys_filter_before_best_choice():
    e = _detect(_crt_bars())
    assert e is not None and e["side"] == "LONG"
    assert _detect(_crt_bars(), skip_keys={"other"})["key"] == e["key"]
    # an already handled CRT is no longer returned (and so cannot hide a new one)
    assert _detect(_crt_bars(), skip_keys={e["key"]}) is None


def test_crt_confirmation_one_h1_old_is_not_a_telegram_candidate():
    assert _detect(_crt_bars(extra=1)) is not None            # briefing / pivot keep age<=1
    assert _detect(_crt_bars(extra=1), max_confirm_age=0) is None
    assert _detect(_crt_bars(), max_confirm_age=0) is not None


def test_process_market_passes_handled_keys_and_age_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    (tmp_path / "crt_candle_range_state.json").write_text(json.dumps(
        {"bootstrapped": True, "sent": {"K-SENT": "K-SENT"}, "pending": {}, "expired_keys": {"K-OLD": ""}}))
    calls = []

    def fake(symbol, h1, h4, m15, strength, **kw):
        calls.append(kw)
        return None
    monkeypatch.setattr(crt, "detect_crt", fake)
    monkeypatch.setattr(cfg, "PAIRS", ["EUR/USD"])
    bars = [c(i) for i in range(30)]
    crt.process_market({"EUR/USD": {"H1": bars, "H4": bars, "M15": bars}}, {})
    assert calls[0]["max_confirm_age"] == 0
    assert {"K-SENT", "K-OLD"} <= calls[0]["skip_keys"]


def test_bot_journals_silent_exits():
    src = Path(__file__).with_name("bot.py").read_text(encoding="utf-8")
    assert 'reason="final_duplicate_event_already_delivered"' in src
    assert 'reason="final_telegram_send_failed_retry_queued"' in src


T0 = datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)


def _row(minutes, status, reason, pair="NZD/USD", side="SHORT", source="Patterns", eid=None):
    rec = T0 + timedelta(minutes=minutes)
    return {"recorded_utc": rec.isoformat(), "recorded_local": rec.isoformat(), "status": status,
            "reason": reason, "pair": pair, "side": side, "source": source, "timeframe": "H1",
            "observed_h1_dt": (T0 - timedelta(hours=1)).isoformat(),
            "source_event_close_utc": T0.isoformat(), "event_id": eid or f"{status}{minutes}{reason}"}


def _write(tmp_path, rows):
    with (tmp_path / "decision_journal.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def test_export_path_shows_stop_after_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    _write(tmp_path, [
        _row(1, "ALLOWED", "context"),
        _row(1.2, "BLOCKED", "final_significance_late_after_impulse"),
        _row(17, "BLOCKED", "unified_h1_not_fresh"),
        # second card: passed and then nothing but a later echo -> silent
        _row(2, "MASTER_CONFIRMED", "final_delivery_gates_passed", pair="EUR/USD"),
        _row(61, "BLOCKED", "unified_event_not_current_h1", pair="EUR/USD"),
        # third card: sent
        _row(1, "ALLOWED", "context", pair="USD/CAD", side="LONG"),
        _row(1.1, "SENT", "telegram_delivered", pair="USD/CAD", side="LONG"),
    ])
    rows = hx.collect(30, now=T0 + timedelta(hours=3))
    late = next(r for r in rows if r["pair"] == "NZD/USD" and r["reason"] == "unified_h1_not_fresh")
    assert late["path"].startswith("ALLOWED:context → BLOCKED:final_significance_late_after_impulse")
    assert late["card_sent"] == "no"
    n, stops, silent = hx.passed_but_not_sent(hx.collect.last_chains)
    assert n == 2
    assert stops["final_significance_late_after_impulse"] == 1
    assert len(silent) == 1 and silent[0].startswith("EUR/USD|SHORT")
    text = hx.summary(rows, 30)
    assert "Прошли контекст (ALLOWED/MASTER), но не отправлены: 2" in text
    assert "Без решения после прохода" in text


def test_export_marks_same_scan_siblings(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    rows = [_row(17, "BLOCKED", "unified_h1_not_fresh", source="Imbalance/FVG", eid=f"z{i}") for i in range(3)]
    _write(tmp_path, rows)
    out = hx.collect(30, now=T0 + timedelta(hours=3))
    assert [r["same_scan_n"] for r in out] == [3, 3, 3]
    assert len({r["event_id"] for r in out}) == 3
    assert "близнецов" in hx.summary(out, 30)
    assert b"same_scan_n" in hx.to_csv(out)
