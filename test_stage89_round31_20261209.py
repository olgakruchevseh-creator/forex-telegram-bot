"""Stage89 · раунд 31: последние служебные модули (PDH/PDL-аудит, календарь FX,
источник Patterns-истории, основа времени D1, окно структуры, отчёты покрытия)."""
from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import config as cfg
from analysis import Candle

UTC = timezone.utc


# ── F89-1 · /pdh_pdl_audit: сессия NY «OK» только при всех 24 H1 ─────────────
def _session_bars(close_utc, missing_first=0, missing_last=0, high_first=1.20):
    start = close_utc - timedelta(hours=24)
    out = []
    for i in range(missing_first, 24 - missing_last):
        hi = high_first if i == 0 else 1.11
        out.append(Candle((start + timedelta(hours=i)).isoformat(), 1.1, hi, 1.09, 1.1))
    return out


def _pdh_inspect(prior):
    import pdh_pdl_audit_28g as pdh
    close = datetime(2026, 12, 8, 22, tzinfo=UTC)          # NY 17:00 EST, Tue 08.12
    current = [Candle((close + timedelta(hours=i)).isoformat(), 1.1, 1.11, 1.09, 1.1) for i in range(3)]
    d1 = [Candle('2026-12-08 00:00:00', 1.1, 1.20, 1.09, 1.1)]
    return pdh.inspect_pair({'H1': prior + current, 'D1': d1}, as_of=datetime(2026, 12, 9, 2, tzinfo=UTC))


def test_pdh_session_without_first_hours_is_partial():
    close = datetime(2026, 12, 8, 22, tzinfo=UTC)
    r = _pdh_inspect(_session_bars(close, missing_first=3))
    assert r['status'] == 'PARTIAL_H1_SESSION'
    assert r['missing_h1_edges'] == 3 and r['missing_h1_gaps'] == 0
    r = _pdh_inspect(_session_bars(close, missing_last=2))
    assert r['status'] == 'PARTIAL_H1_SESSION' and r['missing_h1_edges'] == 2


def test_pdh_full_session_is_ok_and_matches_vendor():
    r = _pdh_inspect(_session_bars(datetime(2026, 12, 8, 22, tzinfo=UTC)))
    assert r['status'] == 'OK' and r['h1_bars'] == 24 and r['missing_h1_edges'] == 0
    assert r['max_abs_difference'] == pytest.approx(0.0)


def test_pdh_summer_session_is_24_h1_too():
    import pdh_pdl_audit_28g as pdh
    close = datetime(2026, 7, 7, 21, tzinfo=UTC)            # NY 17:00 EDT, Tue 07.07
    prior = _session_bars(close)
    cur = [Candle((close + timedelta(hours=i)).isoformat(), 1.1, 1.11, 1.09, 1.1) for i in range(2)]
    d1 = [Candle('2026-07-07 00:00:00', 1.1, 1.20, 1.09, 1.1)]
    r = pdh.inspect_pair({'H1': prior + cur, 'D1': d1}, as_of=datetime(2026, 7, 8, 1, tzinfo=UTC))
    assert r['status'] == 'OK' and r['h1_bars'] == 24


def test_pdh_legacy_rule_called_partial_session_ok(monkeypatch):
    monkeypatch.setattr(cfg, 'STAGE89_PDH_AUDIT_FULL_SESSION', False)
    r = _pdh_inspect(_session_bars(datetime(2026, 12, 8, 22, tzinfo=UTC), missing_first=3))
    # the bug: OK, while the reconstructed NY high misses the real one
    assert r['status'] == 'OK' and r['ny_high'] == pytest.approx(1.11)


# ── F89-3 · календарь «точно закрыто / точно торгуется» для обоих сезонов ────
@pytest.mark.parametrize('dt,closed,trading', [
    (datetime(2026, 12, 4, 20, tzinfo=UTC), False, True),   # Пт 20:00 — торгуется и летом, и зимой
    (datetime(2026, 12, 4, 21, tzinfo=UTC), False, False),  # Пт 21:00 — зависит от сезона
    (datetime(2026, 12, 4, 22, tzinfo=UTC), True, False),   # Пт 22:00 — закрыто всегда
    (datetime(2026, 12, 4, 23, tzinfo=UTC), True, False),
    (datetime(2026, 12, 5, 12, tzinfo=UTC), True, False),   # суббота
    (datetime(2026, 12, 6, 20, tzinfo=UTC), True, False),   # Вс 20:00 — закрыто всегда
    (datetime(2026, 12, 6, 21, tzinfo=UTC), False, False),  # Вс 21:00 — зависит от сезона
    (datetime(2026, 12, 6, 22, tzinfo=UTC), False, True),
])
def test_fx_calendar_both_dst(dt, closed, trading):
    import patterns_history_integrity as phi
    assert phi.definitely_closed_fx(dt) is closed
    assert phi.definitely_trading_fx(dt) is trading


def test_fx_calendar_agrees_with_live_closure_except_season_hours():
    import market_hours
    import patterns_history_integrity as phi
    t = datetime(2026, 11, 30, tzinfo=UTC)
    for i in range(24 * 14):
        ts = t + timedelta(hours=i)
        live_closed = market_hours.inside_weekend_closure(ts, 60)
        if phi.definitely_closed_fx(ts):
            assert live_closed, ts                          # never stricter than the live bot
        if live_closed:
            assert phi.definitely_closed_fx(ts), ts         # live closure is closed in both seasons
        assert not (phi.definitely_closed_fx(ts) and phi.definitely_trading_fx(ts))


def test_fx_calendar_legacy(monkeypatch):
    import patterns_history_integrity as phi
    monkeypatch.setattr(cfg, 'STAGE89_FX_CALENDAR_BOTH_DST', False)
    assert not phi.definitely_closed_fx(datetime(2026, 12, 4, 22, tzinfo=UTC))
    assert not phi.definitely_trading_fx(datetime(2026, 12, 4, 20, tzinfo=UTC))


# ── C81-4 · выходные котировки архива больше не выкидывают весь архив ────────
def _bar(t, price=1.0):
    return Candle(t.isoformat(), price, price + .001, price - .001, price)


def test_archive_weekday_history_is_used_when_it_only_has_weekend_quotes():
    from patterns_history_sources import choose_replay_h1
    mon1 = datetime(2026, 11, 9, tzinfo=UTC)
    archive = [_bar(mon1 + timedelta(hours=i)) for i in range(24 * 5 + 2)]   # до Сб 00:00 + Сб 01:00
    cache = [_bar(datetime(2026, 11, 16, tzinfo=UTC) + timedelta(hours=i)) for i in range(30)]
    merged = sorted({c.dt: c for c in archive + cache}.values(), key=lambda c: c.dt)
    selected, origin, _ = choose_replay_h1(cache, archive, merged, set(), as_of=datetime(2026, 11, 20, tzinfo=UTC))
    assert origin == 'КЕШ_И_АРХИВ'
    stamps = {c.dt for c in selected}
    assert {c.dt for c in cache} <= stamps
    assert archive[0].dt in stamps                           # weekday history of the archive kept
    assert all(datetime.fromisoformat(d).weekday() != 5 for d in stamps)
    assert not any(datetime.fromisoformat(d) >= datetime(2026, 11, 13, 22, tzinfo=UTC)
                   and datetime.fromisoformat(d) < datetime(2026, 11, 15, 21, tzinfo=UTC) for d in stamps)


def test_archive_with_weekend_quotes_legacy_was_dropped_whole(monkeypatch):
    from patterns_history_sources import choose_replay_h1
    monkeypatch.setattr(cfg, 'STAGE89_REPLAY_WEEKEND_ONLY_IS_CLEAN', False)
    mon1 = datetime(2026, 11, 9, tzinfo=UTC)
    archive = [_bar(mon1 + timedelta(hours=i)) for i in range(24 * 5 + 2)]
    cache = [_bar(datetime(2026, 11, 16, tzinfo=UTC) + timedelta(hours=i)) for i in range(30)]
    selected, origin, _ = choose_replay_h1(cache, archive, archive + cache, set(),
                                           as_of=datetime(2026, 11, 20, tzinfo=UTC))
    assert origin == 'ТОЛЬКО_КЕШ' and archive[0].dt not in {c.dt for c in selected}


def test_hard_issue_still_rejects_source():
    from patterns_history_sources import choose_replay_h1
    mon = datetime(2026, 11, 16, tzinfo=UTC)
    cache = [_bar(mon + timedelta(hours=i)) for i in range(30)]
    broken = [_bar(mon + timedelta(hours=i, minutes=7)) for i in range(30)]   # off grid
    _, origin, _ = choose_replay_h1(cache, broken, cache, set(), as_of=datetime(2026, 11, 20, tzinfo=UTC))
    assert origin == 'ТОЛЬКО_КЕШ'


# ── C81-1 · основа времени D1 проверена (Stage79), W1 — нет ──────────────────
def test_vendor_probe_d1_basis_verified_w1_not(monkeypatch):
    import ohlc_vendor_probe as vp
    assert vp._time_basis('D1') == 'D1_VENDOR_20UTC_VERIFIED'
    assert vp._time_basis('W1') == 'LOCAL_DATE_UNVERIFIED'
    assert vp._time_basis('H1') == 'UTC_INTRADAY'
    assert not vp._basis_unverified('D1') and vp._basis_unverified('W1')
    monkeypatch.setattr(cfg, 'STAGE89_D1_TIME_BASIS_VERIFIED', False)
    assert vp._time_basis('D1') == 'LOCAL_DATE_UNVERIFIED'


def test_texts_no_longer_call_d1_unverified():
    import patterns_history as ph
    import ohlc_close_revision_observe as orv
    assert ph._d1_verified() and orv._d1_basis_verified()
    assert '20:00–20:00 UTC' in ph._D1_BASIS_TEXT and 'W1' in ph._D1_BASIS_TEXT


# ── структура: окно Stage84 — прошлое-только и видимые ошибки движков ─────────
def _walk(n, start, mins, vol, seed):
    rnd = random.Random(seed)
    out, p, t = [], 1.1, start
    for _ in range(n):
        path = [p]
        for _ in range(4):
            path.append(path[-1] + rnd.gauss(0, vol))
        out.append(Candle(t.strftime('%Y-%m-%d %H:%M:%S'), p, max(path) + abs(rnd.gauss(0, vol / 3)),
                          min(path) - abs(rnd.gauss(0, vol / 3)), path[-1]))
        p, t = path[-1], t + timedelta(minutes=mins)
    return out


def test_shift_window_events_equal_detection_on_truncated_history():
    import choch, cisd, mss
    import structure_shift_window as ssw
    t0 = datetime(2026, 11, 2)
    by = {'H1': _walk(300, t0, 60, .0008, 1), 'M15': _walk(400, t0, 15, .0005, 2), 'M5': _walk(600, t0, 5, .0003, 3)}
    engines = {'CHOCH': choch._confirmed_choch, 'CISD': cisd._detect, 'MSS': mss._confirmed_mss}
    minutes = {'H1': 60, 'M15': 15, 'M5': 5}
    n = 0
    for wanted in (1, -1):
        for e in ssw.events_in_window(by, datetime(2026, 11, 2, 20), None, wanted):
            bars = by[e.timeframe]
            k = next(i for i, b in enumerate(bars)
                     if datetime.fromisoformat(b.dt) + timedelta(minutes=minutes[e.timeframe]) == e.closed_at)
            ctx = engines[e.name]({e.timeframe: bars[:k + 1]}, e.timeframe, wanted)
            assert ctx is not None and ctx.alignment == e.alignment
            n += 1
    assert n > 20


def test_shift_window_engine_error_is_logged_once_and_fails_closed(monkeypatch, caplog):
    import structure_shift_window as ssw
    import choch

    def boom(*a, **k):
        raise RuntimeError('x')
    monkeypatch.setattr(choch, '_confirmed_choch', boom)
    monkeypatch.setattr(ssw, '_LOGGED_ERRORS', set())
    by = {'H1': _walk(80, datetime(2026, 11, 2), 60, .0008, 4)}
    with caplog.at_level(logging.ERROR, logger='structure_shift_window'):
        evs = ssw.events_in_window(by, datetime(2026, 11, 4), None, 1, names=('CHOCH',), timeframes=('H1',))
    assert evs == []
    assert sum('STRUCTURE_SHIFT_ENGINE_FAILED' in r.getMessage() for r in caplog.records) == 1


# ── отчёты покрытия ──────────────────────────────────────────────────────────
def test_coverage_report_branch_not_measured_is_not_no_branches():
    from forex_coverage_report import render
    from forex_module_audit import scan
    inv = scan(Path(__file__).resolve().parent)
    cov = {'meta': {'branch_coverage': False}, 'totals': {'percent_covered': 50},
           'files': {'analysis.py': {'summary': {'num_statements': 10, 'covered_lines': 5}}}}
    text = render(cov, inv)
    row = next(l for l in text.splitlines() if l.startswith('| `analysis.py` | 50.0%'))
    assert 'НЕ ИЗМЕРЕНО' in row and 'нет ветвей' not in row
    assert 'signal_context-1.py' not in text


def test_module_audit_skips_conftest():
    from forex_module_audit import scan
    inv = scan(Path(__file__).resolve().parent)
    assert 'conftest.py' not in {m['file'] for m in inv['modules']}
