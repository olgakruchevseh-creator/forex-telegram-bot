"""Stage85 · /h1_blocks export (read-only)."""
import csv
import io
import json
from datetime import datetime, timedelta, timezone

import h1_block_export as hx


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_export_filters_reasons_minutes_and_joins_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    base = {"pair": "EUR/USD", "side": "LONG", "observed_h1_dt": "2026-12-09 10:00:00"}
    _write(tmp_path / "decision_journal.jsonl", [
        {**base, "event_id": "a", "status": "BLOCKED", "reason": "unified_h1_not_fresh", "source": "Уровни",
         "timeframe": "H1", "recorded_utc": "2026-12-09T11:35:00+00:00"},          # 35 min after 11:00
        {**base, "event_id": "b", "status": "BLOCKED", "reason": "unified_event_not_current_h1",
         "source": "Паттерны", "timeframe": "M15", "recorded_utc": "2026-12-09T11:05:00+00:00",
         "source_event_close_utc": "2026-12-09T10:30:00+00:00"},
        {**base, "event_id": "c", "status": "SENT", "reason": "", "source": "Master",
         "timeframe": "H1", "recorded_utc": "2026-12-09T11:03:00+00:00"},
        {**base, "event_id": "d", "status": "BLOCKED", "reason": "final_master_not_ПОДТВЕРЖДЕНО",
         "recorded_utc": "2026-12-09T11:04:00+00:00"},                               # other reason — skipped
        {**base, "event_id": "old", "status": "BLOCKED", "reason": "unified_h1_not_fresh",
         "recorded_utc": (now - timedelta(days=9)).isoformat()},                      # outside window
    ])
    _write(tmp_path / "decision_replay.jsonl", [
        {"decision_id": "a", "horizons_h1": {"3": {"mfe_atr": 1.0, "mae_atr": .2}}}])
    text, payload, n = hx.build(7, now=now)
    assert n == 3
    rows = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))
    by = {r["reason"]: r for r in rows}
    assert by["unified_h1_not_fresh"]["min_after_h1_close"] == "35.0"
    assert by["unified_h1_not_fresh"]["proxy"] == "favorable"
    assert by["unified_event_not_current_h1"]["event_min_after_h1_close"] == "-30.0"
    assert by["SENT"]["min_after_h1_close"] == "3.0"
    assert "30–45 1" in text and "Из них событие M15/M5: 1" in text


def test_export_empty_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    text, payload, n = hx.build(7)
    assert n == 0 and "записей нет" in text


def test_bot_registers_owner_command():
    src = open("bot.py", encoding="utf-8").read()
    assert 'CommandHandler("h1_blocks", _owner_handler(cmd_h1_blocks))' in src
