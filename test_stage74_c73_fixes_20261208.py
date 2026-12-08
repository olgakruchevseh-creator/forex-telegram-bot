"""Stage74 · C73-1..C73-4: Baskerville restore, TI pullback split, Pump/Dump
external raid + event life, Pattern Failure window in hours."""
import random
from datetime import datetime, timedelta

import config as cfg
from analysis import Candle

T0 = datetime(2026, 3, 2, 0, 0)


def _bars(closes, wick=0.0004, start=T0, step=timedelta(hours=1), opens=None, highs=None, lows=None):
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = opens[i] if opens else prev
        h = highs[i] if highs and highs[i] is not None else max(o, c) + wick
        lo = lows[i] if lows and lows[i] is not None else min(o, c) - wick
        out.append(Candle((start + i * step).strftime('%Y-%m-%d %H:%M:%S'), o, h, lo, c))
        prev = c
    return out


# ── C73-1 · Baskerville rebuilds its scenario after a restart ─────────────
import baskerville_context as bc
import divergence_context as dc


def _div(low=1.0990, high=1.2, direction=1):
    return dc.DivergenceContext(True, True, direction, 'MACD_H_REGULAR_BULLISH', 'H1', '', 'x',
                                trigger_high=high, trigger_low=low)


def _mock_div_at(monkeypatch, stamps):
    """Divergence reported only when the LAST bar handed in is one of `stamps`
    (the restore passes historical prefixes, so the mock must follow them)."""
    def fake(symbol, market, side=0):
        h1 = ((market or {}).get(symbol) or {}).get('H1') or []
        return _div() if h1 and str(h1[-1].dt) in stamps else None
    monkeypatch.setattr(dc, 'analyze_symbol', fake)


def _flat(n):
    return [1.1000 + 0.0001 * ((i % 4) - 2) for i in range(n)]


def test_baskerville_scenario_survives_restart(monkeypatch):
    bars = _bars(_flat(70))
    _mock_div_at(monkeypatch, {str(bars[50].dt)})
    bc.reset_state()
    live = [bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars[:i + 1]}}, 1) for i in range(50, 60)]
    assert live[0].state == 'ARMED' and live[-1].state == 'STALLED' and live[-1].age_bars == 9
    continuous = bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars[:61]}}, 1)
    bc.reset_state()                                        # deploy / restart
    restored = bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars[:61]}}, 1)
    assert (restored.state, restored.age_bars) == (continuous.state, continuous.age_bars) == ('STALLED', 10)
    bc.reset_state()
    monkeypatch.setattr(cfg, 'STAGE74_BASKERVILLE_RESTORE', False)
    assert bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars[:61]}}, 1).state == 'NONE'   # old: lost
    bc.reset_state()


def test_baskerville_judged_episode_not_rearmed_after_restart(monkeypatch):
    bars = _bars(_flat(66) + [1.1012, 1.1030, 1.1040])     # reaction ≥ 1.5 ATR after arming at bar 50
    stamps = {str(b.dt) for b in bars[50:]}                 # divergence stays confirmed all the way
    _mock_div_at(monkeypatch, stamps)
    bc.reset_state()
    states = [bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars[:i + 1]}}, 1).state for i in range(50, len(bars))]
    assert 'REACTED' in states and states[-1] == 'NONE'
    bc.reset_state()
    assert bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars}}, 1).state == 'NONE'      # consumed survives
    bc.reset_state()
    monkeypatch.setattr(cfg, 'STAGE74_BASKERVILLE_RESTORE', False)
    assert bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars}}, 1).state == 'ARMED'     # old: re-armed
    bc.reset_state()


def test_baskerville_restore_runs_once_per_symbol(monkeypatch):
    bars = _bars(_flat(70))
    calls = []

    def fake(symbol, market, side=0):
        calls.append(1)
        return None
    monkeypatch.setattr(dc, 'analyze_symbol', fake)
    bc.reset_state()
    bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars}}, 1)
    first = len(calls)
    bc.analyze_symbol('EUR/USD', {'EUR/USD': {'H1': bars}}, 1)
    assert first > 2 and len(calls) == first + 1
    bc.reset_state()


def test_killer_audit_isolation_still_holds(monkeypatch):
    import killer_audit
    bc.reset_state()
    bc._STATE['EUR/USD'] = {'side': 1, 'age': 3}
    with killer_audit._isolated_replay_state():
        assert not bc._STATE
    assert bc._STATE == {'EUR/USD': {'side': 1, 'age': 3}}
    bc.reset_state()


# ── C73-2 · Trading Intelligence: pullback vs controlled approach ─────────
import trading_intelligence_context as ti


def _ti_env(monkeypatch):
    c = type('C', (), {'wick_reclaim': False, 'pattern_failure': False, 'balance_shift': False, 'extended': False})()
    monkeypatch.setattr(ti.candle_context, 'analyze_symbol', lambda *a, **k: c)
    monkeypatch.setattr(ti.auction_context, 'analyze_symbol', lambda *a, **k: type('A', (), {'alignment': 0})())
    monkeypatch.setattr(ti.market_regime, 'analyze_symbol', lambda *a, **k: type('R', (), {'name': 'RANGE'})())
    monkeypatch.setattr(ti.ohlc_movement, 'guard_event', lambda *a, **k: {'score': 50})


def _pullback_series(to_level):
    """Rally with a clear swing low (fractal ≈ 1.1000), then a pullback whose
    last 5 H1 are staggered down with small mixed bodies: net drift slightly
    against the trade (directional ≈ −0.2 ATR), little overlap."""
    closes = [1.1040 - 0.0001 * i for i in range(25)]                     # 1.1040 → 1.1016
    closes += [1.1012, 1.1006, 1.1000, 1.1006, 1.1014]                    # fractal low ≈ 1.1000
    closes += [1.1014 + 0.0004 * i for i in range(1, 13)]                 # up to 1.1062
    bars = _bars(closes, wick=0.0002)
    top = 1.1018 if to_level else 1.1066                                  # high of the first tail bar
    r, d = 0.0008, 0.0003
    t0 = datetime.strptime(bars[-1].dt, '%Y-%m-%d %H:%M:%S')
    for k in range(5):
        hi = top - k * d; lo = hi - r; mid = (hi + lo) / 2
        o, c = (mid + 0.0001, mid - 0.0001) if k % 2 == 0 else (mid - 0.0001, mid + 0.0001)
        bars.append(Candle((t0 + timedelta(hours=k + 1)).strftime('%Y-%m-%d %H:%M:%S'), o, hi, lo, c))
    return bars


def test_ti_pullback_far_from_level_is_neutral(monkeypatch):
    _ti_env(monkeypatch)
    r = ti.analyze_symbol('EUR/USD', {'H1': _pullback_series(False)}, 1, 'H1')
    assert r.approach == 'ОТКАТ'
    monkeypatch.setattr(cfg, 'STAGE74_TI_PULLBACK_SPLIT', False)
    old = ti.analyze_symbol('EUR/USD', {'H1': _pullback_series(False)}, 1, 'H1')
    assert old.approach == 'КОНТРОЛИРУЕМЫЙ' and old.price_action_quality == r.price_action_quality + 5


def test_ti_pullback_at_entry_level_keeps_bonus(monkeypatch):
    _ti_env(monkeypatch)
    r = ti.analyze_symbol('EUR/USD', {'H1': _pullback_series(True)}, 1, 'H1')
    assert r.approach == 'ОТКАТ К УРОВНЮ'
    far = ti.analyze_symbol('EUR/USD', {'H1': _pullback_series(False)}, 1, 'H1')
    assert r.price_action_quality == far.price_action_quality + 5


def test_ti_with_trade_drift_still_controlled(monkeypatch):
    _ti_env(monkeypatch)
    closes = [1.1000 + 0.00012 * i + 0.0003 * ((i % 3) - 1) for i in range(60)]
    r = ti.analyze_symbol('EUR/USD', {'H1': _bars(closes)}, 1, 'H1')
    assert r.approach in ('КОНТРОЛИРУЕМЫЙ', 'ИМПУЛЬСНЫЙ', 'СЖАТЫЙ/БОКОВОЙ')
    assert not r.approach.startswith('ОТКАТ')


# ── C73-3 · Pump/Dump: external pool + event lifetime ─────────────────────
import pump_dump_context as pd


def _base_with_pool(pool_above):
    """60 flat-ish bars; optionally a fractal high at 1.1030 (an intact pool)."""
    closes = _flat(60)
    highs = [None] * 60
    if pool_above:
        highs[40] = 1.1030
    return closes, highs


def _pump(pool_above, tail=()):
    closes, highs = _base_with_pool(pool_above)
    x = closes[-1]
    closes += [x + 0.0015, x + 0.0030, x + 0.0045, x + 0.0020] + list(tail)   # 3-bar pump then reclaim
    highs += [None] * (len(closes) - len(highs))
    highs[63] = 1.1052
    return _bars(closes, highs=highs)


def test_pump_without_external_pool_is_impulse_only(monkeypatch):
    monkeypatch.setattr(pd, '_empirical_threshold', lambda *a, **k: 0.0)
    r = pd.analyze_symbol('X', {'H1': _pump(False)})
    assert not r.confirmed and r.reason == 'impulse_without_external_raid'
    monkeypatch.setattr(cfg, 'STAGE74_PUMP_DUMP_EXTERNAL_RAID', False)
    assert pd.analyze_symbol('X', {'H1': _pump(False)}).confirmed          # old: own-bar «raid»


def test_pump_raiding_pool_and_reclaim_confirms(monkeypatch):
    monkeypatch.setattr(pd, '_empirical_threshold', lambda *a, **k: 0.0)
    r = pd.analyze_symbol('X', {'H1': _pump(True)})
    assert r.confirmed and r.impulse == 'PUMP' and r.direction == -1


def test_pump_event_lives_while_return_holds(monkeypatch):
    monkeypatch.setattr(pd, '_empirical_threshold', lambda *a, **k: 0.0)
    held = pd.analyze_symbol('X', {'H1': _pump(True, tail=(1.1012, 1.1008))})
    assert held.confirmed and held.reason.endswith('h_ago')   # older reclaim bar, return still holds
    lost = pd.analyze_symbol('X', {'H1': _pump(True, tail=(1.1012, 1.1035))})   # closed back above the pool
    assert not lost.confirmed
    old_life = pd.analyze_symbol('X', {'H1': _pump(True, tail=(1.1012, 1.1008, 1.1006, 1.1004, 1.1002))})
    assert not old_life.confirmed                                         # beyond PUMP_DUMP_EVENT_LIFE_H1


# ── C73-4 · Pattern Failure window in hours ───────────────────────────────
import pattern_failure_context as pf


def _pf_market(weeks_ago):
    h1 = _bars(_flat(400), start=datetime(2026, 2, 2))                    # ≈ 16 days of H1
    last = datetime.strptime(h1[-1].dt, '%Y-%m-%d %H:%M:%S')
    # the newest W1 opened 2 days before the last H1; the one before it closed then
    w1 = _bars([1.1100] * 60, start=last - timedelta(days=2) - timedelta(weeks=59), step=timedelta(weeks=1))
    conf = len(w1) - 2 - weeks_ago
    return {'H1': h1, 'W1': w1}, w1[conf]


def _fake_patterns(monkeypatch, bar):
    P = type('P', (), {})

    def fake(tf, hist):
        if tf == 'W1' and str(hist[-1].dt) == str(bar.dt):
            p = P(); p.dt = bar.dt; p.side = 'SHORT'; p.level = 1.1050; p.name = 'BOS'
            return [p]
        return []
    monkeypatch.setattr(pf.patterns, 'structural_patterns', fake)
    monkeypatch.setattr(pf.patterns, 'final_by_tf', lambda _s, _sym, by_tf: by_tf)


def test_pattern_failure_old_weekly_figure_ignored(monkeypatch):
    market, bar = _pf_market(weeks_ago=5)
    _fake_patterns(monkeypatch, bar)
    assert pf.analyze_symbol('EUR/USD', market, 1) is None
    monkeypatch.setattr(cfg, 'STAGE74_PF_WINDOW_HOURS', False)
    old = pf.analyze_symbol('EUR/USD', market, 1)
    assert old and old.timeframe == 'W1' and pf.score_delta(old, 1) == 2   # old: five-week-old W1 → +2


def test_pattern_failure_recent_weekly_figure_kept(monkeypatch):
    market, bar = _pf_market(weeks_ago=0)
    _fake_patterns(monkeypatch, bar)
    ctx = pf.analyze_symbol('EUR/USD', market, 1)
    assert ctx and ctx.timeframe == 'W1'


def test_pattern_failure_age_counts_trading_hours():
    h1 = _bars(_flat(30), start=datetime(2026, 3, 6, 12))                 # Fri 12:00 → Mon (no weekend gap modelled)
    dts = [pf._naive(x.dt) for x in h1]
    bar = Candle('2026-03-06 00:00:00', 1, 1, 1, 1)
    assert pf._age_h1(dts, bar, 'D1') == 22                               # Stage79: vendor D1 closes Fri 20:00 UTC
    assert pf._age_h1([], bar, 'D1') is None


def test_stage74_flags_present():
    for name in ('STAGE74_BASKERVILLE_RESTORE', 'STAGE74_TI_PULLBACK_SPLIT',
                 'STAGE74_PUMP_DUMP_EXTERNAL_RAID', 'STAGE74_PF_WINDOW_HOURS'):
        assert getattr(cfg, name) is True
