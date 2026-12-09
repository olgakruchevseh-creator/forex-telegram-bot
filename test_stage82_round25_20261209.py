"""Stage82 · Round 25: daily_calibration_report, killer_audit, decision_journal.

Every test here fails on the Stage81 code.
"""
from __future__ import annotations

import gc
import json
import tracemalloc
from collections import deque
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import config as cfg
import daily_calibration_report as daily
import decision_journal as journal
import killer_audit as ka
import module_funnel


def _bar(dt, high=1.1005, low=1.0995):
    return SimpleNamespace(dt=dt, open=1.1, high=high, low=low, close=1.1)


LEVELS = {"entry": 1.1, "invalidation": 1.098, "tr1": 1.102, "tr2": 1.103, "tr3": 1.104}


def _fresh_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    ka._CACHE.clear(); ka._ORDER.clear()
    monkeypatch.setattr(ka, "closed_candles", lambda b, m: b)


def _heavy_decision(i, status="REJECTED", h1="2026-12-02 01:00:00", recorded="2026-12-02T10:00:00+00:00"):
    candles = [{"dt": f"2026-11-{1 + k % 28:02d} 00:00:00", "open": 1.08123, "high": 1.08345,
                "low": 1.07912, "close": 1.08234, "volume": 0.0} for k in range(520)]
    return {"id": f"d{i}", "recorded_utc": recorded, "pair": "EUR/USD", "side": "LONG", "h1_dt": h1,
            "status": status, "reason": "not_enough_independent_families", "score": 70.0,
            "family_count": 4, "families": ["a", "b", "c", "d"], "card_families": ["a"],
            "projection_observe_only": LEVELS, "snapshot": {"H1": candles},
            "source_fact_hashes": [], "source_input_mode": "NO_SOURCE_CARDS",
            "decision_now_utc": recorded}


def _write_jsonl(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


# ── F82-4: 6H1 outcome only over 6 consecutive hours ─────────────────────────

def _friday_market():
    # Live view: no weekend bars. Fri 2026-12-04 17:00 UTC decision.
    hours = [datetime(2026, 12, 4, h, tzinfo=timezone.utc) for h in range(15, 22)]
    hours += [datetime(2026, 12, 6, h, tzinfo=timezone.utc) for h in range(21, 24)]
    bars = [_bar(d.strftime("%Y-%m-%d %H:%M:%S")) for d in hours]
    bars[-2] = _bar(bars[-2].dt, high=1.1030)  # Sunday-night spike reaches TR1
    return {"EUR/USD": {"H1": bars}}


def test_f82_4_weekend_window_is_gap_not_outcome(tmp_path, monkeypatch):
    _fresh_audit(tmp_path, monkeypatch)
    row = {"id": "fri", "status": "REJECTED", "pair": "EUR/USD", "side": "LONG",
           "h1_dt": "2026-12-04 17:00:00", "projection_observe_only": LEVELS}
    _write_jsonl(tmp_path / "killer_decisions.jsonl", [row])
    assert ka.review_outcomes(_friday_market()) == 1
    detail = json.loads((tmp_path / "killer_reviews.jsonl").read_text().splitlines()[0])
    assert detail["verdict"] == "WINDOW_GAP" and detail["first_touch_6h1"] == "GAP"


def test_f82_4_flag_off_keeps_stage81_measurement(tmp_path, monkeypatch):
    _fresh_audit(tmp_path, monkeypatch)
    monkeypatch.setattr(cfg, "STAGE82_KILLER_OUTCOME_CONSECUTIVE_H1", False)
    row = {"id": "fri", "status": "REJECTED", "pair": "EUR/USD", "side": "LONG",
           "h1_dt": "2026-12-04 17:00:00", "projection_observe_only": LEVELS}
    _write_jsonl(tmp_path / "killer_decisions.jsonl", [row])
    assert ka.review_outcomes(_friday_market()) == 1
    detail = json.loads((tmp_path / "killer_reviews.jsonl").read_text().splitlines()[0])
    assert detail["first_touch_6h1"] == "TR1"


def test_f82_4_consecutive_window_still_measured(tmp_path, monkeypatch):
    _fresh_audit(tmp_path, monkeypatch)
    bars = [_bar(f"2026-12-02 {h:02d}:00:00") for h in range(8, 16)]
    bars[3] = _bar(bars[3].dt, high=1.1030)
    row = {"id": "wed", "status": "REJECTED", "pair": "EUR/USD", "side": "LONG",
           "h1_dt": "2026-12-02 08:00:00", "projection_observe_only": LEVELS}
    _write_jsonl(tmp_path / "killer_decisions.jsonl", [row])
    assert ka.review_outcomes({"EUR/USD": {"H1": bars}}) == 1
    detail = json.loads((tmp_path / "killer_reviews.jsonl").read_text().splitlines()[0])
    assert detail["first_touch_6h1"] == "TR1" and detail["tr1_h1"] == 3


def test_f82_4_gap_is_not_counted_as_waiting_or_old():
    rows = [{"id": "t", "pair": "EUR/USD", "side": "LONG", "h1_dt": "2026-12-04 17:00:00", "tier": 4,
             "recorded_utc": "2026-12-04T17:05:00+00:00", "reason": "not_enough_independent_families",
             "family_count": 4}]
    reviews = [{"candidate_id": "t", "type": "FORWARD_OUTCOME_6H1", "first_touch_6h1": "GAP"}]
    tier = ka._tier_outcome_line(rows, reviews)
    assert "KILLER-4: 1" in tier and "ждут 6H1 0" in tier and "окно с разрывом 1" in tier
    fam = ka._family_outcome_line(rows, reviews)
    assert "старый формат" not in fam and "окно с разрывом 1" in fam


# ── F82-1: killer_audit memory ───────────────────────────────────────────────

def _peak(fn):
    gc.collect(); tracemalloc.start()
    try:
        fn(); return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_f82_1_reviews_do_not_hold_all_snapshot_rows(tmp_path, monkeypatch):
    _fresh_audit(tmp_path, monkeypatch)
    rows = [_heavy_decision(i) for i in range(300)]   # ~22 MB of JSON
    _write_jsonl(tmp_path / "killer_decisions.jsonl", rows)
    reviews = [{"id": f"d{i}:{kind}", "candidate_id": f"d{i}"} for i in range(299) for kind in ("replay", "outcome")]
    _write_jsonl(tmp_path / "killer_reviews.jsonl", reviews)
    bars = [_bar(f"2026-12-02 {h:02d}:00:00") for h in range(0, 9)]
    market = {"EUR/USD": {"H1": bars}}
    calls = []
    evaluator = lambda *a, **k: calls.append(1) or {"reason": "not_enough_independent_families", "score": 70}
    peak_outcomes = _peak(lambda: ka.review_outcomes(market))
    peak_replays = _peak(lambda: ka.review_rejections(market, evaluator))
    # Stage81 parsed and held all 300 rows (> 70 MB); now one row at a time.
    assert peak_outcomes < 8_000_000 and peak_replays < 8_000_000, (peak_outcomes, peak_replays)
    assert len(calls) == 1  # only the unreviewed row d299 was replayed
    written = (tmp_path / "killer_reviews.jsonl").read_text()
    assert '"id":"d299:outcome"' in written and '"id":"d299:replay"' in written


def test_f82_1_startup_dedup_reads_a_bounded_window(tmp_path, monkeypatch):
    _fresh_audit(tmp_path, monkeypatch)
    monkeypatch.setattr(cfg, "KILLER_AUDIT_DECISION_DEDUP_ROWS", 50)
    _write_jsonl(tmp_path / "killer_decisions.jsonl", [{"id": f"x{i}", "status": "REJECTED"} for i in range(200)])
    seen = ka._seen(tmp_path / "killer_decisions.jsonl")
    assert "x199" in seen and "x150" in seen and "x149" not in seen
    _write_jsonl(tmp_path / "killer_reviews.jsonl", [{"id": f"r{i}"} for i in range(200)])
    assert "r0" in ka._seen(tmp_path / "killer_reviews.jsonl")  # reviews keep the long window


def test_f82_1_daily_digest_projection(tmp_path, monkeypatch):
    _fresh_audit(tmp_path, monkeypatch)
    rows = [_heavy_decision(i, recorded="2026-12-02T10:00:00+00:00") for i in range(200)]
    _write_jsonl(tmp_path / "killer_decisions.jsonl", rows)
    text = []
    peak = _peak(lambda: text.append(ka.daily_digest("2026-12-02")))
    assert "Кандидаты: 200" in text[0]
    assert peak < 8_000_000, peak


# ── F82-2: daily report memory, identical text ───────────────────────────────

def _decision_rows():
    rows = []
    base = datetime(2026, 12, 2, 8, 0, tzinfo=timezone.utc)
    for i in range(160):
        at = base + timedelta(minutes=5 * i)
        rows.append({"event_id": f"e{i}", "recorded_utc": at.isoformat(timespec="seconds"),
                     "status": ("SENT", "BLOCKED", "ALLOWED", "MASTER_CONFIRMED")[i % 4],
                     "reason": ("telegram_delivered", "final_rr", "", "")[i % 4],
                     "pair": ("EUR/USD", "GBP/USD")[i % 2], "side": ("LONG", "SHORT")[i % 2],
                     "source": "BPR", "timeframe": "H1", "session": "EUROPE", "entry_timing": "timely",
                     "probability": 70 + i % 20, "quality": 60 + i % 30, "targets": {"TR1": 1.1},
                     "master_snapshot": {"quality": 80}, "calibration": {"progress_pct": 20},
                     "confirmation_families": {"source_count": 2, "independent_family_count": 2},
                     "context_gate": {"large": "Z" * 60000}, "market_state": {"x": "Y" * 20000}})
    replay = [{"decision_id": f"e{i}", "efficiency_3h": 0.6, "regime": "TREND",
               "horizons_h1": {"3": {"mfe_atr": 0.9, "mae_atr": 0.2}, "8": {"mfe_atr": 1.2, "mae_atr": 0.3}},
               "targets_hit_8h": {"TR1": True}, "heavy": "Q" * 5000} for i in range(0, 160, 3)]
    return rows, replay


def test_f82_2_daily_report_identical_with_projection_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    rows, replay = _decision_rows()
    _write_jsonl(tmp_path / "decision_journal.jsonl", rows)
    _write_jsonl(tmp_path / "decision_sent_history.jsonl", [r for r in rows if r["status"] == "SENT"])
    _write_jsonl(tmp_path / "decision_replay.jsonl", replay)
    monkeypatch.setattr(ka, "daily_digest", lambda *a, **k: "")
    monkeypatch.setattr(module_funnel, "daily_digest", lambda *a, **k: "")
    new_text = []
    peak = _peak(lambda: new_text.append(daily._report("2026-12-02")))
    from journal_tail import tail_jsonl
    monkeypatch.setattr(daily, "_read_rows", lambda path, limit, fields: tail_jsonl(path, limit))
    assert daily._report("2026-12-02") == new_text[0]   # same report, byte for byte
    # 160 rows × 80 KB: Stage81 held every full row (> 40 MB).
    assert peak < 10_000_000, peak


# ── F82-3: report window = previous working day 22:35 → today 22:35 ─────────

def test_f82_3_window_spans_the_late_evening(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    late_tuesday = {"event_id": "late", "recorded_utc": "2026-12-08T21:50:00+00:00",  # Tue 22:50 Amsterdam
                    "status": "SENT", "pair": "EUR/USD", "source": "BPR"}
    wednesday = {"event_id": "wed", "recorded_utc": "2026-12-09T10:00:00+00:00",
                 "status": "SENT", "pair": "EUR/USD", "source": "BPR"}
    _write_jsonl(tmp_path / "decision_journal.jsonl", [late_tuesday, wednesday])
    monkeypatch.setattr(ka, "daily_digest", lambda *a, **k: "")
    monkeypatch.setattr(module_funnel, "daily_digest", lambda *a, **k: "")
    now = datetime(2026, 12, 9, 21, 40, tzinfo=timezone.utc)  # Wed 22:40 Amsterdam
    report = daily.pending_reports(now)[0][1]
    assert "SENT 2" in report and "Окно: Вт 08.12 22:35 → Ср 09.12 22:35" in report
    # Tuesday's own report (22:35) could never see the 22:50 row.
    tuesday = daily._report("2026-12-08", daily._report_window(
        datetime(2026, 12, 8, 22, 40, tzinfo=daily.ZoneInfo("Europe/Amsterdam")), (22, 35)))
    assert "SENT 0" in tuesday


def test_f82_3_monday_window_starts_friday_evening():
    zone = daily.ZoneInfo("Europe/Amsterdam")
    start, end = daily._report_window(datetime(2026, 12, 7, 22, 40, tzinfo=zone), (22, 35))
    assert start.astimezone(zone) == datetime(2026, 12, 4, 22, 35, tzinfo=zone)
    assert end.astimezone(zone) == datetime(2026, 12, 7, 22, 35, tzinfo=zone)


def test_f82_3_window_crosses_dst_change_on_wall_clock():
    zone = daily.ZoneInfo("Europe/Amsterdam")
    start, end = daily._report_window(datetime(2026, 3, 30, 22, 40, tzinfo=zone), (22, 35))  # Mon after DST
    assert start.astimezone(zone).hour == 22 and start.astimezone(zone).minute == 35
    assert start.astimezone(zone).date().isoformat() == "2026-03-27"


def test_f82_3_killer_and_funnel_sections_use_the_same_window(tmp_path, monkeypatch):
    _fresh_audit(tmp_path, monkeypatch)
    late = _heavy_decision(1, recorded="2026-12-08T21:50:00+00:00")
    _write_jsonl(tmp_path / "killer_decisions.jsonl", [late])
    window = daily._report_window(datetime(2026, 12, 9, 22, 40, tzinfo=daily.ZoneInfo("Europe/Amsterdam")), (22, 35))
    assert "Кандидаты: 1" in ka.daily_digest("2026-12-09", window=window)
    assert ka.daily_digest("2026-12-09") == ""
    funnel_rows = [{"day": "2026-12-08", "utc": "2026-12-08T21:50:00+00:00", "event": "ev1",
                    "source": "BPR", "pair": "EUR/USD", "side": "LONG", "stage": "SENT", "reason": ""}]
    assert module_funnel.daily_digest("2026-12-09", rows=funnel_rows) == ""
    assert module_funnel.daily_digest("2026-12-09", rows=funnel_rows, window=window) != ""


def test_f82_3_flag_off_keeps_calendar_day(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "STAGE82_DAILY_REPORT_SESSION_WINDOW", False)
    _write_jsonl(tmp_path / "decision_journal.jsonl", [
        {"event_id": "late", "recorded_utc": "2026-12-08T21:50:00+00:00", "status": "SENT", "pair": "EUR/USD"}])
    monkeypatch.setattr(ka, "daily_digest", lambda *a, **k: "")
    monkeypatch.setattr(module_funnel, "daily_digest", lambda *a, **k: "")
    report = daily.pending_reports(datetime(2026, 12, 9, 21, 40, tzinfo=timezone.utc))[0][1]
    assert "SENT 0" in report and "Окно:" not in report


# ── F82-5: SENT history without hour-boundary duplicates ─────────────────────

def test_f82_5_hour_boundary_does_not_duplicate_sent_history(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(journal, "_SEEN_PATH", None)
    monkeypatch.setattr(journal, "_SEEN_EVENT_IDS", set())
    monkeypatch.setattr(journal, "_SEEN_EVENT_ORDER", deque())
    monkeypatch.setattr(journal, "_now", lambda: datetime(2026, 12, 9, 13, 59, 55, tzinfo=timezone.utc))
    monkeypatch.setattr(journal, "_killer_gate_observation", lambda *a: None)
    card = "Пара: EUR/USD\nНаправление: ЛОНГ"
    journal.record_sent(card, {})
    journal.record_sent(card, {})
    assert len((tmp_path / "decision_sent_history.jsonl").read_text().splitlines()) == 1
    assert len((tmp_path / "decision_journal.jsonl").read_text().splitlines()) == 1


# ── F82-6: replay_calibration rebuild on every scan reads projected rows ─────

def test_f82_6_calibration_rebuild_projected_and_identical(tmp_path, monkeypatch):
    import replay_calibration as rc
    from journal_tail import tail_jsonl
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    rows = [{"decision_id": f"r{i}", "source": "BPR", "pair": "EUR/USD", "status": ("SENT", "BLOCKED")[i % 2],
             "regime": "TREND", "session": "EUROPE", "timeframe": "H1", "efficiency_3h": 0.5,
             "horizons_h1": {"3": {"mfe_atr": 1.0, "mae_atr": 0.3}}, "targets_hit_8h": {"TR1": i % 3 == 0},
             "timing_class": "timely", "character_features": {"blob": "C" * 30000}} for i in range(400)]
    _write_jsonl(tmp_path / "decision_replay.jsonl", rows)
    monkeypatch.setattr(rc, "_records", lambda limit=4000: [])
    monkeypatch.setattr(rc.system_validation_brain, "update", lambda: None)
    peak = _peak(lambda: rc.update({}))
    new = json.loads((tmp_path / "decision_calibration.json").read_text())
    old = rc._build_calibration(tail_jsonl(tmp_path / "decision_replay.jsonl", 10000))
    for doc in (new, old):
        doc.pop("updated_utc")
    assert new == old
    assert peak < 6_000_000, peak   # Stage81 held all 400 × 30 KB rows (> 35 MB)
