"""Stage80: round 23 — telemetry / observers (OBSERVE_ONLY)."""
from __future__ import annotations

import json
from pathlib import Path

import config as cfg
import robustness_audit
import system_validation_brain
import volume_status


def _row(i, decided_h, evaluated_h, value, status="SENT", source="ZigZag"):
    return {"decision_id": f"d{i}", "status": status, "source": source, "pair": "EUR/USD",
            "observed_h1_dt": f"2026-12-0{1 + decided_h // 24} {decided_h % 24:02d}:00:00",
            "evaluated_utc": f"2026-12-0{1 + evaluated_h // 24}T{evaluated_h % 24:02d}:00:00+00:00",
            "horizons_h1": {"3": {"mfe_atr": max(0.0, value), "mae_atr": max(0.0, -value)}},
            "targets_hit_8h": {"TR1": value > 0}, "probability": 70}


def _late_archive_rows():
    # 30 live rows evaluated 8 h after the decision; the 5 oldest decisions
    # were matured by the archive sweep much later (evaluated last).
    rows = [_row(i, i, i + 8, 0.5 if i % 2 else -0.3) for i in range(5, 35)]
    rows += [_row(i, i, 90 + i, -2.0) for i in range(5)]
    return rows


def test_f80_1_chrono_follows_decision_time(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE80_ROBUST_DECISION_ORDER", True, raising=False)
    ordered = robustness_audit._chrono(_late_archive_rows())
    assert [r["decision_id"] for r in ordered[:5]] == [f"d{i}" for i in range(5)]


def test_f80_1_rollback_keeps_evaluation_order(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE80_ROBUST_DECISION_ORDER", False, raising=False)
    ordered = robustness_audit._chrono(_late_archive_rows())
    assert [r["decision_id"] for r in ordered[-5:]] == [f"d{i}" for i in range(5)]


def test_f80_1_build_oos_uses_decision_order(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE80_ROBUST_DECISION_ORDER", True, raising=False)
    rep = robustness_audit.build(_late_archive_rows())
    # The five -2.0 outcomes are the OLDEST decisions: they belong to the
    # training part, so the last OOS slice no longer contains them.
    assert rep["dual_oos"]["oos_2"]["expectancy_proxy_atr"] > 0
    monkeypatch.setattr(cfg, "STAGE80_ROBUST_DECISION_ORDER", False, raising=False)
    old = robustness_audit.build(_late_archive_rows())
    assert old["dual_oos"]["oos_2"]["expectancy_proxy_atr"] < 0


def test_f80_2_validation_excludes_blocked(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    rows = [_row(i, i, i + 8, 0.8, source="ZigZag") for i in range(10)]
    rows += [_row(100 + i, i, i + 8, -0.8, status="BLOCKED", source="ZigZag") for i in range(30)]
    (tmp_path / "decision_replay.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    monkeypatch.setattr(cfg, "STAGE80_VALIDATION_SENT_ONLY", True, raising=False)
    rep = system_validation_brain.build()
    assert rep["signal_attribution"]["ZigZag"]["n"] == 10
    assert rep["signal_attribution"]["ZigZag"]["success_rate"] == 1.0
    monkeypatch.setattr(cfg, "STAGE80_VALIDATION_SENT_ONLY", False, raising=False)
    old = system_validation_brain.build()
    assert old["signal_attribution"]["ZigZag"]["n"] == 40


def test_f80_2_walk_forward_in_decision_order(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE80_VALIDATION_SENT_ONLY", True, raising=False)
    rows = system_validation_brain._validation_rows(_late_archive_rows())
    assert [r["decision_id"] for r in rows[:5]] == [f"d{i}" for i in range(5)]


def test_f80_3_storage_survives_vanished_archive_part(monkeypatch, tmp_path):
    import journal_storage
    (tmp_path / "x.txt").write_text("1", encoding="utf-8")
    ghost = tmp_path / "decision_journal.20261209T000000000000Z.jsonl"
    monkeypatch.setattr(journal_storage, "archive_files",
                        lambda path: [ghost] if Path(path).name == "decision_journal.jsonl" else [])
    text = volume_status.report_ru(tmp_path)
    assert "ХРАНИЛИЩЕ" in text and "Ничего не удалено" in text
