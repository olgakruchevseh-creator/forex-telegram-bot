"""Stage83: decisions C81-5 (Disbalance D1 horizon), C82-1 (index surprise
in points), C82-7 (weekly signal journal on Monday morning)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import config as cfg
import disbalance_calibration_28f as dc
import news
import signal_journal


# ── C81-5: Disbalance D1 measured until the next vendor day close ───────────

def _h1(start, n, spike_at=None, high=1.1005, low=1.0995):
    out = {}
    for i in range(n):
        at = start + timedelta(hours=i)
        hi = 1.1060 if spike_at is not None and i == spike_at else high
        out[at] = SimpleNamespace(open=1.1, high=hi, low=low, close=1.1)
    return out


def test_c81_5_d1_window_is_next_day_not_overnight():
    anchor = datetime(2026, 12, 8, 19, tzinfo=timezone.utc)      # Tue D1 decided at 20:00 UTC
    bars = _h1(anchor + timedelta(hours=1), 24, spike_at=17)        # Wed 13:00 UTC
    unit = 0.0030 * (24 / 8) ** 0.5                                 # ≈ 0.0052
    assert dc._outcome(bars, anchor, 'LONG', 1.1, 0.0030) == 'OVERNIGHT_WINDOW'   # Stage81 rule
    assert dc._outcome(bars, anchor, 'LONG', 1.1, unit, dc.D1_HORIZON_H1) == 'TARGET'
    calm = _h1(anchor + timedelta(hours=1), 24)
    assert dc._outcome(calm, anchor, 'LONG', 1.1, unit, dc.D1_HORIZON_H1) == 'TIMEOUT_24H1'
    assert 'TIMEOUT_24H1' in dc.MATURE


def test_c81_5_friday_d1_crosses_weekend_and_is_excluded():
    anchor = datetime(2026, 12, 4, 19, tzinfo=timezone.utc)      # Fri D1 close 20:00 UTC
    bars = _h1(anchor + timedelta(hours=1), 60)
    assert dc._outcome(bars, anchor, 'LONG', 1.1, 0.005, dc.D1_HORIZON_H1) == 'WEEKEND_H1_WINDOW'


def test_c81_5_unit_keeps_random_walk_baseline():
    # sqrt-time scaling: the 24-H1 unit is √3 times the 8-H1 unit.
    assert abs((dc.D1_HORIZON_H1 / dc.HORIZON_H1) ** 0.5 - 3 ** 0.5) < 1e-12


def test_c81_5_new_cohort_and_purge(tmp_path, monkeypatch):
    path = tmp_path / 'cursor.json'
    path.write_text(json.dumps({'version': 29, 'cursor': 5}))
    assert dc._load_progress(path) == {}          # counted under the old D1 rule → restart
    assert dc._purge_h1() == 24
    monkeypatch.setattr(cfg, 'STAGE83_DISBALANCE_D1_NEXT_DAY_HORIZON', False)
    assert dc._load_progress(path)['cursor'] == 5 and dc._purge_h1() == 8


def test_c81_5_report_shows_outcomes_per_tf():
    result = {'tf_coverage_pairs': {}, 'shared_h1': 0, 'replayed_pair_hours': 0, 'raw_h1_candidates': 0,
              'module_candidates': 3, 'quality_histogram': {}, 'conclusion': 'X',
              'outcomes': {'TARGET': 2, 'TIMEOUT_24H1': 1},
              'outcomes_by_tf': {'H1:TARGET': 1, 'D1:TARGET': 1, 'D1:TIMEOUT_24H1': 1}}
    text = dc.format_ru(result)
    assert 'D1 — 24 H1' in text and 'D1: цель 1' in text and '24H1 1' in text


# ── C82-1: index releases in index points ───────────────────────────────────

def _event(title, actual, forecast):
    return news.NewsEvent(event_id='x', title=title, currency='USD', impact='HIGH',
                          dt_utc=datetime(2026, 12, 1, 15, tzinfo=timezone.utc), previous='',
                          forecast=forecast, actual=actual, economic_effect=news.classify_effect(title))


def test_c82_1_pmi_point_miss_is_a_surprise():
    assert news.interpret_print(_event('Flash Manufacturing PMI', '49.0', '50.1')) == 'negative'
    assert news.interpret_print(_event('ISM Manufacturing PMI', '49.5', '48.8')) is None   # 0.7 п.
    assert news.interpret_print(_event('ISM Services PMI', '54.0', '52.6')) == 'positive'  # Stage82: None (2.7%)


def test_c82_1_near_zero_index_is_not_a_huge_surprise():
    assert news.interpret_print(_event('Empire State Manufacturing Index', '-0.2', '0.1')) is None  # Stage82: «300%»
    assert news.interpret_print(_event('Philly Fed Manufacturing Index', '-5.0', '2.0')) == 'negative'


def test_c82_1_quantities_and_rates_keep_their_rules():
    assert news.interpret_print(_event('Unemployment Rate', '4.1%', '4.0%')) == 'negative'
    assert news.interpret_print(_event('Non-Farm Employment Change', '150K', '180K')) == 'negative'
    assert news._index_surprise_points(_event('Consumer Confidence', '1.2M', '1.0M')) is None


def test_c82_1_flag_off_restores_relative_rule(monkeypatch):
    monkeypatch.setattr(cfg, 'STAGE83_NEWS_INDEX_SURPRISE_POINTS', False)
    assert news.interpret_print(_event('Flash Manufacturing PMI', '49.0', '50.1')) is None
    assert news.interpret_print(_event('Empire State Manufacturing Index', '-0.2', '0.1')) == 'negative'


# ── C82-7: weekly signal journal for the previous full week on Monday ───────

def _state(tmp_path, monkeypatch, last_weekly='2026-W49'):
    monkeypatch.setenv('STATE_DIR', str(tmp_path))
    records = {
        'mon': {'local_date': '2026-12-07', 'status': 'TARGET', 'pair': 'EUR/USD', 'source': 'BPR'},
        'fri_late': {'local_date': '2026-12-11', 'status': 'CLOSED_8H', 'pair': 'EUR/USD', 'source': 'BPR'},
        'next_mon': {'local_date': '2026-12-14', 'status': 'OPEN', 'pair': 'EUR/USD', 'source': 'BPR'},
    }
    signal_journal._save({'records': records, 'last_weekly_report': last_weekly,
                          'last_daily_final_report': '2099-01-01'})


def _weekly(reports):
    return [r for r in reports if r[0].startswith('weekly:')]


def test_c82_7_no_weekly_on_friday_evening(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    friday = datetime(2026, 12, 11, 21, 40, tzinfo=timezone.utc)  # 22:40 Amsterdam
    assert _weekly(signal_journal.pending_reports(friday)) == []


def test_c82_7_monday_morning_closes_previous_week(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    early = datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)     # 08:00 Amsterdam
    assert _weekly(signal_journal.pending_reports(early)) == []
    monday = datetime(2026, 12, 14, 8, 20, tzinfo=timezone.utc)   # 09:20 Amsterdam
    weekly = _weekly(signal_journal.pending_reports(monday))
    assert [w[0] for w in weekly] == ['weekly:2026-W50']
    assert 'Записано сигналов: 2' in weekly[0][1]                 # Mon + Fri late, not next Monday
    signal_journal.mark_report_sent(weekly[0][0])
    assert _weekly(signal_journal.pending_reports(monday + timedelta(days=1))) == []


def test_c82_7_tuesday_catches_up_and_no_repeat_after_deploy(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    tuesday = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)
    assert [w[0] for w in _weekly(signal_journal.pending_reports(tuesday))] == ['weekly:2026-W50']
    _state(tmp_path, monkeypatch)                                 # W49 sent on Friday 4.12 (old way)
    wednesday = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)  # deploy week
    assert _weekly(signal_journal.pending_reports(wednesday)) == []


def test_c82_7_flag_off_keeps_friday_report(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, 'STAGE83_WEEKLY_JOURNAL_MONDAY', False)
    _state(tmp_path, monkeypatch)
    friday = datetime(2026, 12, 11, 21, 40, tzinfo=timezone.utc)
    assert [w[0] for w in _weekly(signal_journal.pending_reports(friday))] == ['weekly:2026-W50']
