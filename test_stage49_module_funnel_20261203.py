"""Stage49: per-module daily funnel."""
import json
from datetime import datetime, timezone

import config as cfg
import decision_journal
import module_funnel

OB = ("━━━━\n🧱 ORDER BLOCK — РЕАКЦИЯ\nПара: EUR/USD\nНаправление: LONG\nTF: H1\n"
      "Зона Order Block: 1.10000–1.10100\nОтмена: 1.09900")
FVG = ("━━━━\n⚡ IMBALANCE — FVG\nПара: GBP/USD\nНаправление: SHORT\nTF: H1\n"
       "Зона FVG: 1.27000–1.27100")
NOW = datetime(2026, 12, 4, 10, 5, tzinfo=timezone.utc)


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    module_funnel._SEEN.clear()
    module_funnel._SEEN_DAY = ""


def _rows(tmp_path):
    p = tmp_path / module_funnel.FILE_NAME
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_note_dedups_same_event_stage(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    for _ in range(5):
        module_funnel.note(OB, "BLOCK", "h1_not_fresh", now=NOW)
    rows = _rows(tmp_path)
    assert len(rows) == 1 and rows[0]["source"] == "order_block" and rows[0]["day"] == "2026-12-04"


def test_digest_furthest_stage_and_reasons(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    module_funnel.note(OB, "BLOCK", "event_not_current_h1", now=NOW)
    module_funnel.note(OB, "ALLOW", "confirmed", now=NOW)
    module_funnel.note(OB, "GATES_PASSED", "", now=NOW)
    module_funnel.note(OB, "SENT", "telegram_delivered", now=NOW)
    module_funnel.note(FVG, "BLOCK", "h1_not_fresh", now=NOW)
    text = module_funnel.daily_digest("2026-12-04", _rows(tmp_path))
    assert "• Order Block: нашёл 1 → H1 1/1 → фильтры 1 → отправлено 1" in text
    assert "• Imbalance/FVG: нашёл 1 → H1 0/1 → фильтры 0 → отправлено 0 · опоздала" in text
    assert "Ничего не нашли за день:" in text and "Паттерны" in text


def test_digest_later_block_reason(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    module_funnel.note(OB, "ALLOW", "", now=NOW)
    module_funnel.note(OB, "BLOCKED", "master_quality_below", now=NOW)
    text = module_funnel.daily_digest("2026-12-04", _rows(tmp_path))
    assert "H1 1/1 → фильтры 0 → отправлено 0 · master_quality_below 1" in text


def test_info_is_separate_exit(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    module_funnel.note(FVG, "INFO", "analytics_not_order", now=NOW)
    text = module_funnel.daily_digest("2026-12-04", _rows(tmp_path))
    assert "• Imbalance/FVG: нашёл 1 (аналитика 1) → H1 0/0" in text


def test_decision_journal_hook_skips_unified_and_maps_stages(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    decision_journal._funnel(OB, "BLOCKED", "unified_h1_not_fresh")
    assert _rows(tmp_path) == []
    decision_journal._funnel(OB, "MASTER_CONFIRMED", "")
    decision_journal._funnel(OB, "BLOCKED", "final_rr_too_low")
    stages = {r["stage"] for r in _rows(tmp_path)}
    assert stages == {"GATES_PASSED", "BLOCKED"}


def test_flag_off(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(cfg, "STAGE49_MODULE_FUNNEL", False)
    module_funnel.note(OB, "BLOCK", "x", now=NOW)
    assert _rows(tmp_path) == [] and module_funnel.daily_digest("2026-12-04", []) == ""


def test_hooks_wired():
    from pathlib import Path
    root = Path(__file__).resolve().parent
    bot = (root / "bot.py").read_text()
    assert bot.count("module_funnel.note(") == 2
    assert "module_funnel.daily_digest(day)" in (root / "daily_calibration_report.py").read_text()
