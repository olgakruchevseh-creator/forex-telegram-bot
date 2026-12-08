"""Stage71 (08.12.2026): C70-1 ATS — подтверждение пробоем sweep-свечи; C70-2 Turtle — цикл пробоя по H1."""
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import ats_reversal_point as ats
import liquidity_map
import turtle_breakout_context as tb
from analysis import Candle, Swing


# ------------------------------------------------------------------ ATS ----
def _h1(n=40, hi=1.1010, lo=1.0990):
    start = datetime(2026, 11, 2, 0, 0)
    return [Candle((start + timedelta(hours=i)).isoformat(), 1.1000, hi, lo, 1.1000) for i in range(n)]


def _swings():
    return [Swing(20, 1.0960, 'low'), Swing(30, 1.1040, 'high')]


def _sweep_h1():
    h1 = _h1()
    h1[29] = Candle(h1[29].dt, 1.0950, 1.0990, 1.0900, 1.0985)
    h1[-1] = Candle(h1[-1].dt, 1.1030, 1.1060, 1.1020, 1.1025)     # sweeps 1.1040, closes back below
    return h1


def _cand(monkeypatch, h1):
    monkeypatch.setattr(ats, 'zigzag', lambda *a, **k: _swings())
    monkeypatch.setattr(ats, '_bias', lambda tf, bars: 0)
    return ats._candidate('EUR/USD', h1[-30:], h1)


def test_ats_trigger_is_sweep_bar_edge_when_nearer(monkeypatch):
    s = _cand(monkeypatch, _sweep_h1())
    assert s.trigger_kind == 'REJECTION_BAR'
    assert s.trigger == pytest.approx(1.1020) and s.structure == pytest.approx(1.0990)


def test_ats_structure_kept_when_it_is_nearer(monkeypatch):
    h1 = _sweep_h1()
    h1[-1] = Candle(h1[-1].dt, 1.1030, 1.1060, 1.0980, 1.1025)     # bar low below the structure low
    s = _cand(monkeypatch, h1)
    assert s.trigger_kind == 'STRUCTURE' and s.trigger == pytest.approx(1.0990)


def test_ats_flag_off_restores_structure_trigger(monkeypatch):
    monkeypatch.setattr(cfg, 'STAGE71_ATS_REJECTION_BAR_TRIGGER', False)
    s = _cand(monkeypatch, _sweep_h1())
    assert s.trigger_kind == 'STRUCTURE' and s.trigger == pytest.approx(1.0990)


def test_ats_old_saved_setup_still_loads():
    old = {'id': 'X', 'symbol': 'EUR/USD', 'side': 'SHORT', 'extreme': 1.1, 'trigger': 1.09,
           'created_dt': '2026-11-02T00:00:00'}
    s = ats.Setup(**old)
    assert s.trigger_kind == 'STRUCTURE' and s.structure == 0.0


def _confirm(monkeypatch, close):
    h1 = _sweep_h1()
    s = _cand(monkeypatch, h1)
    h1.append(Candle((datetime.fromisoformat(h1[-1].dt) + timedelta(hours=1)).isoformat(),
                     1.1025, 1.1028, close - 0.0002, close))
    monkeypatch.setattr(ats.ohlc_movement, 'early_entry_check', lambda *a, **k: {'allow': True})
    return ats._confirm(s, h1[-30:], h1, [], [], {'EUR': -0.3, 'USD': 0.2}, {'H1': h1})


def test_ats_confirms_on_close_below_sweep_bar(monkeypatch):
    e = _confirm(monkeypatch, 1.1012)                              # below 1.1020, far above 1.0990
    assert e and e['side'] == 'SHORT' and e['trigger_kind'] == 'REJECTION_BAR' and e['confirm_bar'] == 1
    text = ats._format(e)
    assert 'за краем sweep-свечи' in text and 'Следующая отметка' in text and '1.09900' in text


def test_ats_no_confirmation_inside_sweep_bar(monkeypatch):
    assert _confirm(monkeypatch, 1.1022) is None                   # still above the bar low


def test_ats_structure_card_wording_unchanged(monkeypatch):
    monkeypatch.setattr(cfg, 'STAGE71_ATS_REJECTION_BAR_TRIGGER', False)
    e = _confirm(monkeypatch, 1.0980)
    text = ats._format(e)
    assert 'слом внутренней H1-структуры' in text and 'Слом структуры (trigger)' in text
    assert 'Следующая отметка' not in text


# --------------------------------------------------------------- Turtle ----
T0 = datetime(2026, 11, 2, tzinfo=timezone.utc)


def _bar(minutes, o, h, l, c):
    return Candle((T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c)


def _pool(level, rank=3, dist=0.5):
    return liquidity_map.LiquidityPool("SSL", level, "swing", "H1", rank, "intact", dist)


@pytest.fixture
def pool_1099(monkeypatch):
    monkeypatch.setattr(liquidity_map, "build_map", lambda symbol, by_tf: [_pool(1.0990)])


def _market_m15_acceptance_only():
    """H1 never closed below 1.0990; the last two M15 of the current hour did."""
    h1 = [_bar(60 * i, 1.1000, 1.1006, 1.0994, 1.1001) for i in range(30)]
    m15 = [_bar(60 * 29 + 15 * i - 15 * 39, 1.1000, 1.1004, 1.0996, 1.1001) for i in range(40)]
    m15[-2] = _bar(60 * 29 + 15 * 2, 1.0995, 1.0996, 1.0975, 1.0978)
    m15[-1] = _bar(60 * 29 + 15 * 3, 1.0978, 1.0982, 1.0970, 1.0974)
    return {"H1": h1, "M15": m15}


def test_turtle_m15_poke_no_longer_cancels_reversal(pool_1099):
    ctx = tb.analyze_symbol("EUR/USD", _market_m15_acceptance_only(), 1)
    assert ctx.state != "ПРИНЯТИЕ ЦЕНЫ ЗА УРОВНЕМ" and tb.score_delta(ctx, 1) == 0


def test_turtle_flag_off_restores_m15_lifecycle(pool_1099, monkeypatch):
    monkeypatch.setattr(cfg, "STAGE71_TURTLE_H1_LIFECYCLE", False)
    ctx = tb.analyze_symbol("EUR/USD", _market_m15_acceptance_only(), 1)
    assert ctx.state == "ПРИНЯТИЕ ЦЕНЫ ЗА УРОВНЕМ" and tb.score_delta(ctx, 1) == -4


def test_turtle_h1_acceptance_still_counts(pool_1099):
    m = _market_m15_acceptance_only()
    m["H1"][-2] = _bar(60 * 28, 1.0995, 1.0996, 1.0970, 1.0975)
    m["H1"][-1] = _bar(60 * 29, 1.0975, 1.0980, 1.0965, 1.0970)
    ctx = tb.analyze_symbol("EUR/USD", m, 1)
    assert ctx.state == "ПРИНЯТИЕ ЦЕНЫ ЗА УРОВНЕМ" and tb.score_delta(ctx, 1) == -4


def test_turtle_needs_enough_h1(pool_1099):
    m = _market_m15_acceptance_only()
    m["H1"] = m["H1"][-8:]
    assert tb.analyze_symbol("EUR/USD", m, 1) is None
