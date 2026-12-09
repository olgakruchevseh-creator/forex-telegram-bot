"""Stage87 · эхо недоставленных карточек в журнале, воронке и /h1_blocks."""
from __future__ import annotations

import csv
import io
import json
from collections import deque
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import decision_journal as journal
import h1_block_export as hx
import module_funnel

CARD = ("━━━━\n🧱 ORDER BLOCK — РЕАКЦИЯ\nПара: EUR/USD\nНаправление: LONG\nTF: H1\n"
        "Зона Order Block: 1.10000–1.10100\nОтмена: 1.09900")
OTHER = CARD.replace("1.10000–1.10100", "1.11000–1.11100")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(journal, "_SEEN_PATH", None)
    monkeypatch.setattr(journal, "_SEEN_EVENT_IDS", set())
    monkeypatch.setattr(journal, "_SEEN_EVENT_ORDER", deque())
    monkeypatch.setattr(journal, "_ECHO_PATH", None)
    monkeypatch.setattr(journal, "_now", lambda: datetime(2026, 12, 9, 13, 23, tzinfo=timezone.utc))
    monkeypatch.setattr(journal, "_killer_gate_observation", lambda *a: None)
    hours = iter(range(10, 20))

    def light_base(text, market, strength, status, reason, *args):
        # Каждый вызов — новый час (как эхо в следующей H1).
        h = next(hours)
        return {"event_id": f"{h}|{status}|{reason}|{text[-20:]}", "status": status, "reason": reason}

    monkeypatch.setattr(journal, "_base", light_base)
    return tmp_path


def _lines(folder):
    p = folder / "decision_journal.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_echo_after_first_decision_is_not_journaled(folder):
    journal.record_stage(CARD, {}, {}, "BLOCKED", reason="final_master_not_ПОДТВЕРЖДЕНО")
    before = journal.echo_suppressed_total()
    for reason in ("unified_h1_not_fresh", "unified_event_not_current_h1", "unified_event_too_old"):
        journal.record_stage(CARD, {}, {}, "BLOCKED", reason=reason)
    rows = _lines(folder)
    assert [r["reason"] for r in rows] == ["final_master_not_ПОДТВЕРЖДЕНО"]
    assert journal.echo_suppressed_total() - before == 3


def test_first_late_card_is_still_journaled_once(folder):
    journal.record_stage(CARD, {}, {}, "BLOCKED", reason="unified_h1_not_fresh")
    journal.record_stage(CARD, {}, {}, "BLOCKED", reason="unified_h1_not_fresh")
    journal.record_stage(OTHER, {}, {}, "BLOCKED", reason="unified_h1_not_fresh")
    assert len(_lines(folder)) == 2           # настоящее опоздание + другая карточка


def test_other_reasons_are_never_suppressed(folder):
    journal.record_stage(CARD, {}, {}, "BLOCKED", reason="unified_h1_not_fresh")
    journal.record_stage(CARD, {}, {}, "BLOCKED", reason="unified_trap_x")
    journal.record_stage(CARD, {}, {}, "ALLOWED", reason="master_confirmed")
    assert [r["reason"] for r in _lines(folder)] == ["unified_h1_not_fresh", "unified_trap_x",
                                                      "master_confirmed"]


def test_flag_off_restores_old_behaviour(folder, monkeypatch):
    monkeypatch.setattr(cfg, "STAGE87_JOURNAL_ECHO_SUPPRESS", False)
    journal.record_stage(CARD, {}, {}, "BLOCKED", reason="final_x")
    journal.record_stage(CARD, {}, {}, "BLOCKED", reason="unified_event_not_current_h1")
    assert len(_lines(folder)) == 2


def test_echo_keys_restored_from_journal_tail_after_restart(folder):
    (folder / "decision_journal.jsonl").write_text(json.dumps({
        "event_id": "x", "status": "BLOCKED", "reason": "final_x", "pair": "EUR/USD", "side": "LONG",
        "source": "Order Block", "source_event_close_utc": "2026-12-09T13:00:00+00:00"}) + "\n")
    key = journal._echo_key_parts("EUR/USD", "LONG", "Order Block", "2026-12-09T13:00:00+00:00")
    journal._ensure_echo_keys(journal._path())
    assert key in journal._ECHO_KEYS


def test_funnel_echo_does_not_overwrite_first_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    module_funnel._SEEN.clear()
    module_funnel._SEEN_DAY = ""
    now = datetime(2026, 12, 9, 10, 1, tzinfo=timezone.utc)
    module_funnel.note(CARD, "BLOCK", "trap_sweep_against", now=now)
    module_funnel.note(CARD, "BLOCK", "h1_not_fresh", now=now + timedelta(minutes=16))
    module_funnel.note(CARD, "BLOCK", "event_not_current_h1", now=now + timedelta(hours=1))
    digest = module_funnel.daily_digest("2026-12-09")
    assert "ловушка (sweep_against)" in digest
    assert "опоздала" not in digest and "не на последней" not in digest


def _write(path, rows):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def test_h1_blocks_export_marks_echo_and_first_decision(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    now = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
    card = {"pair": "EUR/USD", "side": "LONG", "source": "Order Block", "timeframe": "H1",
            "source_event_close_utc": "2026-12-09T12:00:00+00:00"}
    _write(tmp_path / "decision_journal.jsonl", [
        {**card, "event_id": "a", "status": "BLOCKED", "reason": "final_master_not_ПОДТВЕРЖДЕНО",
         "observed_h1_dt": "2026-12-09 11:00:00", "recorded_utc": "2026-12-09T12:01:30+00:00"},
        {**card, "event_id": "b", "status": "BLOCKED", "reason": "unified_h1_not_fresh",
         "observed_h1_dt": "2026-12-09 11:00:00", "recorded_utc": "2026-12-09T12:17:00+00:00"},
        {**card, "event_id": "c", "status": "BLOCKED", "reason": "unified_event_not_current_h1",
         "observed_h1_dt": "2026-12-09 12:00:00", "recorded_utc": "2026-12-09T13:01:00+00:00"},
        {"pair": "GBP/USD", "side": "SHORT", "source": "Уровни", "timeframe": "H1",
         "source_event_close_utc": "2026-12-09T12:00:00+00:00", "event_id": "d", "status": "BLOCKED",
         "reason": "unified_h1_not_fresh", "observed_h1_dt": "2026-12-09 11:00:00",
         "recorded_utc": "2026-12-09T12:40:00+00:00"},
    ])
    text, payload, n = hx.build(7, now=now)
    rows = {r["recorded_local"][-14:]: r for r in csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))}
    assert n == 3
    by_id = {r["reason"] + r["pair"]: r for r in rows.values()}
    late = by_id["unified_h1_not_freshEUR/USD"]
    assert late["echo"] == "yes" and late["first_reason"] == "final_master_not_ПОДТВЕРЖДЕНО"
    assert late["first_min_after_h1_close"] == "1.5"
    assert by_id["unified_event_not_current_h1EUR/USD"]["echo"] == "yes"
    assert by_id["unified_h1_not_freshGBP/USD"]["echo"] == "no"
    assert "Эхо (по этой карточке раньше уже было решение): 2 из 3" in text
    assert "Настоящие опоздания (карточка впервые пришла позже 16 мин): 1" in text
