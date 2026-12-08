"""Stage73 · раунд 18: C72-1 (M15-only trigger), Trading Intelligence,
Baskerville, Pump/Dump, Pattern Failure."""
import random
from datetime import datetime, timedelta

import pytest

import config as cfg
from analysis import Candle

T0 = datetime(2026, 3, 2, 0, 0)


def _bars(closes, wick=0.0004, start=T0, step=timedelta(hours=1), opens=None):
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = opens[i] if opens else prev
        out.append(Candle((start + i * step).strftime('%Y-%m-%d %H:%M:%S'), o,
                          max(o, c) + wick, min(o, c) - wick, c))
        prev = c
    return out


# ── C72-1 · Multi-TF Narrative ────────────────────────────────────────────
import multi_tf_narrative as mtn


def _narr(monkeypatch, views):
    # Stage76 (C72-2): these tests check the state-based score that Stage73
    # protected from M5; with the W1-only score M5 has no say at all.
    monkeypatch.setattr(cfg, 'STAGE76_NARRATIVE_W1_ONLY', False, raising=False)
    monkeypatch.setattr(mtn, '_view', lambda by_tf, tf, mins: views[tf])
    monkeypatch.setattr(mtn.pullback_regime, 'classify',
                        lambda *a, **k: type('P', (), {'mode': 'LOCAL'})())
    return mtn.analyze_symbol('EUR/USD', {}, 1)


def test_narrative_m5_alone_cannot_create_cascade(monkeypatch):
    v = {'W1': 1, 'D1': 1, 'H4': -1, 'H1': -1, 'M15': 0, 'M5': -1}
    ctx = _narr(monkeypatch, v)
    assert ctx.state != 'CASCADE_CONFLICT' and mtn.score_delta(ctx, 1) == 0
    monkeypatch.setattr(cfg, 'STAGE73_NARRATIVE_M15_TRIGGER_ONLY', False)
    assert _narr(monkeypatch, v).state == 'CASCADE_CONFLICT'  # old: −5 from one M5


def test_narrative_m5_alone_cannot_make_coherent(monkeypatch):
    v = {'W1': 1, 'D1': 1, 'H4': 1, 'H1': 0, 'M15': 0, 'M5': 1}
    ctx = _narr(monkeypatch, v)
    assert ctx.state == 'HTF_OK_TRIGGER_PENDING' and mtn.score_delta(ctx, 1) == 0
    text = mtn.describe(ctx)
    assert 'M15 0/1' in text and 'M5 по ходу (без балла)' in text
    v['M15'] = 1
    assert _narr(monkeypatch, v).state == 'COHERENT'


def test_narrative_m15_still_confirms_cascade(monkeypatch):
    v = {'W1': 1, 'D1': 1, 'H4': -1, 'H1': -1, 'M15': -1, 'M5': 0}
    assert _narr(monkeypatch, v).state == 'CASCADE_CONFLICT'


def test_narrative_weighted_balance_ignores_m5(monkeypatch):
    v = {'W1': 0, 'D1': 0, 'H4': 0, 'H1': 0, 'M15': 0, 'M5': 1}
    assert _narr(monkeypatch, v).weighted_score == 0


# ── Trading Intelligence: no double count with Candle/Auction ─────────────
import trading_intelligence_context as ti


def _ti(monkeypatch, strong):
    C = type('C', (), {})
    c = C()
    c.wick_reclaim = c.pattern_failure = c.balance_shift = strong
    c.extended = False
    a = type('A', (), {'alignment': 1 if strong else 0})()
    monkeypatch.setattr(ti.candle_context, 'analyze_symbol', lambda *a_, **k: c)
    monkeypatch.setattr(ti.auction_context, 'analyze_symbol', lambda *a_, **k: a)
    monkeypatch.setattr(ti.market_regime, 'analyze_symbol', lambda *a_, **k: type('R', (), {'name': 'TREND'})())
    monkeypatch.setattr(ti.ohlc_movement, 'guard_event', lambda *a_, **k: {'score': 50})
    rnd = random.Random(3)
    closes = [1.1]
    for _ in range(59):
        closes.append(closes[-1] + rnd.gauss(0, 0.0006))
    return ti.analyze_symbol('EUR/USD', {'H1': _bars(closes)}, 1, 'H1')


def test_ti_candle_and_auction_facts_not_paid_twice(monkeypatch):
    weak, strong = _ti(monkeypatch, False), _ti(monkeypatch, True)
    assert strong.price_action_quality > weak.price_action_quality      # still visible in text
    assert any('аукцион' in f for f in strong.facts)
    assert strong.delta == weak.delta and strong.score == weak.score
    monkeypatch.setattr(cfg, 'STAGE73_TI_NO_DOUBLE_COUNT', False)
    assert _ti(monkeypatch, True).delta > weak.delta                     # old: paid again


# ── Baskerville ───────────────────────────────────────────────────────────
import baskerville_context as bc
import divergence_context as dc


def _div(low, high=1.2, direction=1, kind='MACD_H_REGULAR_BULLISH'):
    return dc.DivergenceContext(True, True, direction, kind, 'H1', '', 'x', trigger_high=high, trigger_low=low)


def _run(monkeypatch, closes, div_for_bar, from_bar=50):
    # live state machine from the first call; the Stage74 rebuild is tested separately
    monkeypatch.setattr(cfg, 'STAGE74_BASKERVILLE_RESTORE', False)
    bars = _bars(closes)
    out = []
    for i in range(from_bar, len(bars)):
        monkeypatch.setattr(dc, 'analyze_symbol', lambda *a, _d=div_for_bar(i, bars), **k: _d)
        out.append(bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars[:i + 1]}}, 1))
    return out


def _failing_closes():
    # flat, then a bullish divergence low at 1.0990, then a grinding decline below it
    closes = [1.1000 + 0.0001 * ((i % 4) - 2) for i in range(50)]
    closes += [1.0995, 1.0997, 1.0994, 1.0992]
    x = 1.0992
    for _ in range(10):
        x -= 0.0006
        closes.append(x)
    return closes


def test_baskerville_sliding_trigger_no_longer_rearms(monkeypatch):
    bc.reset_state()
    closes = _failing_closes()
    # the 12-bar low slides with every new low — exactly what divergence_context returns
    res = _run(monkeypatch, closes, lambda i, b: _div(min(x.low for x in b[max(0, i - 11):i + 1])))
    assert res[0].state == 'ARMED'
    assert [r.age_bars for r in res[1:4]] == [1, 2, 3]
    failed = [r for r in res if r.state == 'FAILED']
    assert failed and failed[0].confirmed and failed[0].direction == -1
    # the same divergence episode is not re-armed after the verdict
    after = res[res.index(failed[0]) + 1:]
    assert after and all(r.state == 'NONE' for r in after)
    bc.reset_state()


def test_baskerville_old_signature_swallowed_failure(monkeypatch):
    monkeypatch.setattr(cfg, 'STAGE73_BASKERVILLE_STABLE_ARM', False)
    bc.reset_state()
    res = _run(monkeypatch, _failing_closes(), lambda i, b: _div(min(x.low for x in b[max(0, i - 11):i + 1])))
    assert not any(r.state == 'FAILED' for r in res)
    bc.reset_state()


def test_baskerville_reaction_is_path_based_and_expiry(monkeypatch):
    bc.reset_state()
    closes = [1.1000 + 0.0001 * ((i % 4) - 2) for i in range(51)]
    closes += [1.1010, 1.1030, 1.1012]          # +3 ATR spike, then back
    res = _run(monkeypatch, closes, lambda i, b: _div(1.0990) if i == 50 else None)
    assert [r.state for r in res][:3] == ['ARMED', 'ARMED', 'REACTED']
    bc.reset_state()
    flat = [1.1000 + 0.0001 * ((i % 4) - 2) for i in range(80)]
    res = _run(monkeypatch, flat, lambda i, b: _div(1.0990) if i == 50 else None)
    states = [r.state for r in res]
    assert 'EXPIRED' in states and states.index('EXPIRED') == cfg.BASKERVILLE_MAX_AGE_H1 + 1
    bc.reset_state()


def test_baskerville_state_from_older_version_is_read(monkeypatch):
    bc.reset_state()
    closes = [1.1000 + 0.0001 * ((i % 4) - 2) for i in range(60)]
    bars = _bars(closes)
    bc._STATE['EUR/USD'] = {'sig': ('MACD_H_REGULAR_BULLISH', 1, 1.2, 1.0), 'side': 1, 'high': 1.2, 'low': 1.0,
                            'start': bars[55].dt, 'age': 1, 'start_close': bars[55].close}
    monkeypatch.setattr(dc, 'analyze_symbol', lambda *a, **k: None)
    r = bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars}}, 1)
    assert r.state == 'STALLED' and r.age_bars == 4
    bc.reset_state()


# ── Pump/Dump ─────────────────────────────────────────────────────────────
import pump_dump_context as pd


def _noise(n, seed=1, sd=0.0006):
    rnd = random.Random(seed)
    closes = [1.1]
    for _ in range(n - 1):
        closes.append(closes[-1] + rnd.gauss(0, sd))
    return closes


def test_pump_dump_threshold_is_pair_tail_not_ordinary_swing():
    b = _bars(_noise(200))
    thr = pd._empirical_threshold(b, 3)
    assert thr > cfg.PUMP_DUMP_MIN_IMPULSE_ATR


def test_pump_dump_ordinary_hours_rarely_confirm(monkeypatch):
    b = _bars(_noise(400, seed=7))
    hits = sum(bool(pd.analyze_symbol('X', {'H1': b[:i]}).confirmed) for i in range(150, 400))
    monkeypatch.setattr(cfg, 'STAGE73_PUMP_DUMP_EMPIRICAL_IMPULSE', False)
    old = sum(bool(pd.analyze_symbol('X', {'H1': b[:i]}).confirmed) for i in range(150, 400))
    assert hits < old and hits <= 0.06 * 250


def test_pump_dump_real_spike_with_reclaim_confirms():
    closes = _noise(200, seed=5)
    x = closes[-1]
    closes += [x + 0.004, x + 0.008, x + 0.012, x + 0.006]   # pump ≈ 12 ATR, then close below the last body
    opens = None
    b = _bars(closes)
    r = pd.analyze_symbol('X', {'H1': b})
    assert r.confirmed and r.impulse == 'PUMP' and r.direction == -1


# ── Pattern Failure: consecutive run ──────────────────────────────────────
import pattern_failure_context as pf


def test_pattern_failure_counts_only_current_run(monkeypatch):
    closes = [1.1000 + 0.0001 * ((i % 4) - 2) for i in range(60)]
    level = 1.1000
    # pattern LONG confirmed at bar 52; after: below, back above (pattern resumed), below now
    closes[53:] = [1.0985, 1.1012, 1.1015, 1.1013, 1.1011, 1.1012, 1.0986]
    opens = [c for c in closes]
    opens[0] = closes[0]
    for i in range(1, len(closes)):
        opens[i] = closes[i - 1]
    opens[-1] = 1.0989                       # small body: no displacement
    bars = _bars(closes, opens=opens)
    P = type('P', (), {})

    def fake(tf, hist):
        if tf == 'H1' and str(hist[-1].dt) == str(bars[52].dt):
            p = P(); p.dt = hist[-1].dt; p.side = 'LONG'; p.level = level; p.name = 'BOS'
            return [p]
        return []
    monkeypatch.setattr(pf.patterns, 'structural_patterns', fake)
    ctx = pf.analyze_symbol('EUR/USD', {'H1': bars}, -1)
    assert ctx.reclaim_closes == 1 and ctx.state == 'ВОЗВРАТ ЗА ТРИГГЕР ПАТТЕРНА'
    assert pf.score_delta(ctx, -1) == 0
    monkeypatch.setattr(cfg, 'STAGE73_PF_CONSECUTIVE_RUN', False)
    old = pf.analyze_symbol('EUR/USD', {'H1': bars}, -1)
    assert old.reclaim_closes == 2 and pf.score_delta(old, -1) == 2


# ── C69-1 · retest tolerance in the shared break contract ─────────────────
import structure_break_quality as sbq
import inspect


def test_break_contract_accepts_module_tolerance():
    from test_structure_break_quality import _series
    bars, br, rt = _series(True)
    near = Candle(rt.dt, 1.10125, 1.1018, 1.10112, 1.10165)     # low 1.2 pip above the level
    bars = bars[:-1] + [near]
    strict = sbq.assess({'H1': bars}, 'LONG', 1.1010, br.dt, break_tf='H1', retest_dt=near.dt)
    assert not strict.retest_reclaim
    loose = sbq.assess({'H1': bars}, 'LONG', 1.1010, br.dt, break_tf='H1', retest_dt=near.dt,
                       retest_tolerance=0.00015)
    assert loose.retest_reclaim and loose.confirmed


def test_retest_modules_pass_their_tolerance():
    import chain_entries, retest_confirmation
    for m in (chain_entries, retest_confirmation):
        assert 'retest_tolerance=' in inspect.getsource(m)


def test_stage73_flags_present():
    for name in ('STAGE73_NARRATIVE_M15_TRIGGER_ONLY', 'STAGE73_TI_NO_DOUBLE_COUNT',
                 'STAGE73_BASKERVILLE_STABLE_ARM', 'STAGE73_PUMP_DUMP_EMPIRICAL_IMPULSE',
                 'STAGE73_PF_CONSECUTIVE_RUN', 'STAGE73_RETEST_TOLERANCE_IN_CONTRACT'):
        assert getattr(cfg, name) is True
