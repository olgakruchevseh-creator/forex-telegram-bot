"""Stage72 · раунд 17: setup_memory / multi_tf_narrative / weekly_rhythm_context."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import setup_memory
import weekly_rhythm_context as w
from analysis import Candle


# ───────────────────────────── Setup Memory ─────────────────────────────
def _outcome(i, mfe, mae, status='SENT', pair='EUR/USD', side='LONG', anchor=None, regime='TREND'):
    return {'schema': 1, 'decision_id': f'd{i}', 'pair': pair, 'side': side, 'status': status,
            'session': 'ЛОНДОН', 'regime': regime, 'atr_source': 'prior_closed_h1',
            # Stage85: decisions 8 H1 apart = independent 8-H1 outcomes (closer ones share a path)
            'observed_h1_dt': anchor or f'2026-11-{1 + i // 3:02d}T{(i % 3) * 8:02d}:00:00Z',
            'horizons_h1': {'1': {'mfe_atr': 0.1, 'mae_atr': 0.1},
                            '3': {'mfe_atr': 0.2, 'mae_atr': 0.2},
                            '8': {'mfe_atr': mfe, 'mae_atr': mae}}}


def _write(path, rows):
    path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')


@pytest.fixture
def journal(tmp_path, monkeypatch):
    jp = tmp_path / 'decision_journal.jsonl'
    jp.write_text('', encoding='utf-8')
    monkeypatch.setattr(setup_memory.decision_journal, '_path', lambda: jp)
    setup_memory._OUTCOME_CACHE.clear()
    return tmp_path


def test_setup_memory_reads_matured_replay_outcomes(journal):
    rows = [_outcome(i, 1.4, 0.3) for i in range(6)]
    rows += [_outcome(100 + i, 3.0, 0.0, status='BLOCKED') for i in range(10)]  # not trades
    rows += [_outcome(200, 1.4, 0.3, pair='GBP/USD')]
    _write(journal / 'decision_replay.jsonl', rows)
    ctx = setup_memory.analyze('EUR/USD', 'LONG')
    assert ctx.available and ctx.samples == 6 and ctx.favorable == 6
    assert ctx.source == 'decision_replay'
    assert setup_memory.score_delta(ctx) == 2


def test_setup_memory_same_hour_cards_are_one_outcome(journal):
    anchor = '2026-11-20T09:00:00Z'
    rows = [_outcome(i, 1.5, 0.2, anchor=anchor) for i in range(4)]  # Master+Killer+modules
    rows += [_outcome(10 + i, 1.5, 0.2) for i in range(3)]
    _write(journal / 'decision_replay.jsonl', rows)
    ctx = setup_memory.analyze('EUR/USD', 'LONG')
    assert ctx.samples == 4


def test_setup_memory_wilson_requires_evidence(journal, monkeypatch):
    rows = [_outcome(i, 1.5, 0.2) for i in range(4)] + [_outcome(9, 0.3, 1.2)]
    _write(journal / 'decision_replay.jsonl', rows)
    ctx = setup_memory.analyze('EUR/USD', 'LONG')
    assert ctx.effectiveness == 80.0 and ctx.alignment == 0  # 4/5: lower bound ≈ 0.35
    monkeypatch.setattr(cfg, 'STAGE72_SETUP_MEMORY_WILSON', False)
    assert setup_memory.analyze('EUR/USD', 'LONG').alignment == 1
    monkeypatch.setattr(cfg, 'STAGE72_SETUP_MEMORY_WILSON', True)
    rows = [_outcome(i, 0.2, 1.3) for i in range(12)]
    _write(journal / 'decision_replay.jsonl', rows)
    assert setup_memory.analyze('EUR/USD', 'LONG').alignment == -1


def test_setup_memory_regime_filter_and_cache_refresh(journal):
    path = journal / 'decision_replay.jsonl'
    _write(path, [_outcome(i, 1.5, 0.2, regime='RANGE') for i in range(6)])
    assert setup_memory.analyze('EUR/USD', 'LONG', 'TREND').samples == 0
    assert setup_memory.analyze('EUR/USD', 'LONG', 'RANGE').samples == 6
    _write(path, [_outcome(i, 1.5, 0.2, regime='RANGE') for i in range(8)])
    assert setup_memory.analyze('EUR/USD', 'LONG', 'RANGE').samples == 8


def test_setup_memory_legacy_journal_fallback(journal):
    _write(journal / 'decision_journal.jsonl',
           [{'pair': 'EUR/USD', 'side': 'LONG', 'status': 'SENT', 'mfe_atr': 1.2, 'mae_atr': .2}] * 5)
    ctx = setup_memory.analyze('EUR/USD', 'LONG')
    assert ctx.available and ctx.source == 'decision_journal'


def test_setup_memory_old_frozen_snapshot_still_loads():
    with setup_memory.frozen_replay({'available': True, 'samples': 7, 'favorable': 6, 'unfavorable': 0,
                                     'effectiveness': 85.7, 'alignment': 1, 'reason': 'x'}):
        ctx = setup_memory.analyze('EUR/USD', 'LONG')
    assert ctx.samples == 7 and ctx.wilson_low is None
    assert 'похожих 7' in setup_memory.describe(ctx)


# ─────────────────────────── Weekly Rhythm ───────────────────────────
def _h4(seq, start):
    out = []
    for i, (o, h, l, c) in enumerate(seq):
        dt = start + timedelta(hours=4 * i)
        out.append(Candle(dt=dt.strftime('%Y-%m-%dT%H:%M:%S'), open=o, high=h, low=l, close=c))
    return out


def _stub(monkeypatch, side=0, state='FORMING', regime='RANGE'):
    monkeypatch.setattr(w.structure_context, 'analyze_symbol',
                        lambda *a, **k: type('S', (), {'side': side, 'state': state})())
    monkeypatch.setattr(w.market_regime, 'analyze_symbol', lambda *a, **k: type('R', (), {'name': regime})())


def _history(weeks=3):
    """Flat completed weeks before 2026-11-30 (Monday)."""
    start = datetime(2026, 11, 30, tzinfo=timezone.utc) - timedelta(days=7 * weeks)
    seq = []
    for _ in range(weeks):
        seq += [(1.10, 1.1030, 1.0970, 1.10)] * 30 + [(1.10, 1.10, 1.10, 1.10)] * 12  # 5 days + weekend filler
    bars = _h4(seq, start)
    return [b for b in bars if datetime.fromisoformat(b.dt).isoweekday() <= 5]


def test_rhythm_model_uses_iso_weekday(monkeypatch):
    _stub(monkeypatch)
    mon = datetime(2026, 11, 30, tzinfo=timezone.utc)
    seq = [(1.10, 1.1005, 1.0995, 1.10)] * 3 + [(1.10, 1.1002, 1.0900, 1.0910)] + \
          [(1.0910, 1.0920, 1.0905, 1.0915)] * 2  # Monday low
    seq += [(1.0915 + .0004 * i, 1.0922 + .0004 * i, 1.0912 + .0004 * i, 1.0919 + .0004 * i) for i in range(10)]
    bars = _history() + _h4(seq, mon)
    ctx = w.analyze_symbol('EUR/USD', {'H4': bars})
    assert ctx.extreme_candidate == 'LOW' and ctx.extreme_day == 'ПН'
    assert ctx.rhythm_model == 'РАННИЙ_ЭКСТРЕМУМ_ПОНЕДЕЛЬНИК'
    monkeypatch.setattr(cfg, 'STAGE72_WR_ISO_WEEKDAY', False)
    assert w.analyze_symbol('EUR/USD', {'H4': bars}).rhythm_model == 'РАННИЙ_ЭКСТРЕМУМ_ВТОРНИК'  # old bug


def _trap_week(closes_above):
    mon = datetime(2026, 11, 30, tzinfo=timezone.utc)
    seq = [(1.10, 1.1020, 1.0980, 1.10)] * 12  # Mon–Tue range 1.0980–1.1020
    seq += [(1.10, 1.1010, 1.0990, 1.1000)] * 2  # Wednesday inside
    seq += [(1.1010, 1.1045, 1.1008, 1.1040)] * closes_above  # closes above the range
    seq += [(1.1035, 1.1038, 1.0995, 1.1000)]  # back inside
    return _history() + _h4(seq, mon)


def test_trap_after_acceptance_is_not_a_trap(monkeypatch):
    _stub(monkeypatch)
    ctx = w.analyze_symbol('EUR/USD', {'H4': _trap_week(3)})
    assert ctx.weekday >= 3
    assert not ctx.weekly_trap.startswith('ЛОВУШКА')
    monkeypatch.setattr(cfg, 'STAGE72_WR_TRAP_FULL_RUN', False)
    assert w.analyze_symbol('EUR/USD', {'H4': _trap_week(3)}).weekly_trap == 'ЛОВУШКА_ВЫШЕ_MON_TUE'


def test_single_close_outside_is_still_a_trap(monkeypatch):
    _stub(monkeypatch)
    ctx = w.analyze_symbol('EUR/USD', {'H4': _trap_week(1)})
    assert ctx.weekly_trap == 'ЛОВУШКА_ВЫШЕ_MON_TUE' and ctx.trap_side == -1


def test_truncated_first_week_excluded_from_baseline(monkeypatch):
    _stub(monkeypatch)
    mon = datetime(2026, 11, 30, tzinfo=timezone.utc)
    full = _history(1)
    # A fragment of an older week (starts Thursday) with a tiny range in front of the data.
    frag_start = mon - timedelta(days=7 * 1 + 4)
    frag = _h4([(1.10, 1.1001, 1.0999, 1.10)] * 10, frag_start)
    cur = _h4([(1.10, 1.1010, 1.0990, 1.10)] * 8, mon)
    ctx = w.analyze_symbol('EUR/USD', {'H4': frag + full + cur})
    assert ctx.baseline_range == pytest.approx(0.006, abs=1e-9)
    monkeypatch.setattr(cfg, 'STAGE72_WR_DROP_TRUNCATED_WEEK', False)
    old = w.analyze_symbol('EUR/USD', {'H4': frag + full + cur})
    assert old.baseline_range < ctx.baseline_range


def test_opens_week_helper():
    assert w._opens_week(Candle(dt='2026-11-29T20:00:00', open=1, high=1, low=1, close=1))
    assert w._opens_week(Candle(dt='2026-11-30T00:00:00', open=1, high=1, low=1, close=1))
    assert not w._opens_week(Candle(dt='2026-11-26T08:00:00', open=1, high=1, low=1, close=1))


def test_stage72_flags_present():
    for name in ('STAGE72_SETUP_MEMORY_REPLAY_OUTCOMES', 'STAGE72_SETUP_MEMORY_WILSON',
                 'STAGE72_WR_ISO_WEEKDAY', 'STAGE72_WR_TRAP_FULL_RUN', 'STAGE72_WR_DROP_TRUNCATED_WEEK'):
        assert getattr(cfg, name) is True
