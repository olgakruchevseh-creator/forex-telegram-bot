"""Stage33 (2026-11-30): ATS Reversal Point audit."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import config as cfg
import ats_reversal_point as ats
from analysis import Candle, Swing


def _h1(n=40, hi=1.1010, lo=1.0990):
    start = datetime(2026, 11, 2, 0, 0)
    return [Candle((start + timedelta(hours=i)).isoformat(), 1.1000, hi, lo, 1.1000) for i in range(n)]


def _cand(monkeypatch, h1, swings):
    monkeypatch.setattr(ats, 'zigzag', lambda *a, **k: swings)
    monkeypatch.setattr(ats, '_bias', lambda tf, bars: 0)
    return ats._candidate('EUR/USD', h1[-30:], h1)


def _swings():
    return [Swing(20, 1.0960, 'low'), Swing(30, 1.1040, 'high')]


def test_sweep_must_be_true_extreme(monkeypatch):
    h1 = _h1()
    h1[36] = Candle(h1[36].dt, 1.1040, 1.1080, 1.1035, 1.1070)    # fresher high after the pivot
    h1[-1] = Candle(h1[-1].dt, 1.1030, 1.1060, 1.1020, 1.1025)    # pokes 1.1040 pivot, below 1.1080
    assert _cand(monkeypatch, h1, _swings()) is None
    monkeypatch.setattr(cfg, 'STAGE33_ATS_TRUE_EXTREME', False)
    assert _cand(monkeypatch, h1, _swings()) is not None            # old behaviour: false reversal point


def test_true_sweep_is_accepted_and_trigger_from_structure_after_pivot(monkeypatch):
    h1 = _h1()
    h1[29] = Candle(h1[29].dt, 1.0950, 1.0990, 1.0900, 1.0985)    # leg that BUILT the pivot (older structure)
    h1[-1] = Candle(h1[-1].dt, 1.1030, 1.1060, 1.1020, 1.1025)
    s = _cand(monkeypatch, h1, _swings())
    assert s and s.side == 'SHORT' and s.extreme == 1.1060
    assert s.structure == 1.0990                                    # internal low after pivot, not 1.0900
    # Stage71: the nearer opposite edge of the sweep bar releases the card
    assert s.trigger_kind == 'REJECTION_BAR' and s.trigger == 1.1020


def _setup(h1, created=-3):
    return ats.Setup('S', 'EUR/USD', 'SHORT', 1.1030, 1.0985, h1[created].dt, last_dt=h1[created].dt)


def test_missed_scan_new_extreme_invalidates(monkeypatch):
    h1 = _h1()
    s = _setup(h1)
    h1[-2] = Candle(h1[-2].dt, 1.1010, 1.1060, 1.1000, 1.1005)     # new higher high, missed scan
    h1[-1] = Candle(h1[-1].dt, 1.1005, 1.1008, 1.0960, 1.0962)
    assert ats._confirm(s, h1[-30:], h1, [], [], {}, {'H1': h1}) is None
    assert s.invalid and s.age == 2


def test_age_counts_real_bars(monkeypatch):
    h1 = _h1()
    s = _setup(h1, created=-4)                                     # 3 bars later, scans missed
    h1[-1] = Candle(h1[-1].dt, 1.1005, 1.1008, 1.0960, 1.0962)
    assert ats._confirm(s, h1[-30:], h1, [], [], {}, {'H1': h1}) is None
    assert s.invalid and s.age == 3


def _confirm_ok(monkeypatch, strength):
    h1 = _h1()
    s = _setup(h1, created=-2)
    h1[-1] = Candle(h1[-1].dt, 1.1005, 1.1008, 1.0960, 1.0962)
    monkeypatch.setattr(ats, '_bias', lambda tf, bars: 0)
    monkeypatch.setattr(ats.ohlc_movement, 'early_entry_check', lambda *a, **k: {'allow': True})
    return ats._confirm(s, h1[-30:], h1, [], [], strength, {'H1': h1})


def test_missing_strength_gets_no_bonus(monkeypatch):
    none = _confirm_ok(monkeypatch, {})
    real = _confirm_ok(monkeypatch, {'EUR': -0.3, 'USD': 0.2})
    assert none['strength_ok'] is False and real['strength_ok'] is True
    assert real['quality'] - none['quality'] == 6


def test_card_shows_trigger_invalidation_risk(monkeypatch):
    e = _confirm_ok(monkeypatch, {'EUR': -0.3, 'USD': 0.2})
    text = ats._format(e)
    assert 'Слом структуры (trigger): 1.09850' in text
    assert 'Отмена:' in text and 'ATR' in text
    assert '1-й закрытой H1-свечой после sweep' in text


def test_risk_gate_is_observe_by_default(monkeypatch):
    assert cfg.STAGE33_ATS_RISK_GATE is False
    e = _confirm_ok(monkeypatch, {})
    assert e['risk_atr'] > cfg.ATS_REVERSAL_MAX_RISK_ATR           # fixture is wide -> logged, not blocked
    monkeypatch.setattr(cfg, 'STAGE33_ATS_RISK_GATE', True)
    assert _confirm_ok(monkeypatch, {}) is None


def test_chart_cache_survives_until_delivery():
    ats._LAST_CHART_CARDS['x'] = ({'symbol': 'EUR/USD', 'side': 'LONG', 'extreme': 1.0, 'trigger': 1.1, 'close': 1.05}, {'H1': []})
    ats.image_for_alert('x')
    assert 'x' in ats._LAST_CHART_CARDS
    ats._LAST_CHART_CARDS.pop('x')
