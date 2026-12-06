"""Stage55 — раунд 2: математические слои 21–24 и их вход (Layer 16)."""
import config as cfg
import module_evidence_bus
import layer16_structured_intelligence as l16
import layer19_evidence_independence as l19
import layer21_mathematical_core as l21
import layer22_mathematical_stability as l22
import layer24_mathematical_resilience as l24


class _X:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _l16(monkeypatch, pd_alignment=0, liq_alignment=1, bus=()):
    st = _X(side=1, timeframe='H1', state='CONFIRMED', sequence='HL → HH', hierarchy_state='SWING_ONLY',
            swing_side=1, swing_timeframe='H1', substructure_side=0, substructure_timeframe='')
    liq = _X(timeframe='H1', residual_state='OPEN' if liq_alignment > 0 else 'LOW', erl_target=1.2,
             route='→ ERL HIGH', erl_distance_atr=2.0, bsl_level=None, bsl_status='UNKNOWN',
             ssl_level=None, ssl_status='UNKNOWN', sweep_side='', sweep_reclaimed=False,
             alignment=liq_alignment)
    pd = _X(alignment=pd_alignment, position='PREMIUM' if pd_alignment < 0 else 'DISCOUNT',
            low=1.0, high=1.1, equilibrium=1.05, percentile=0.9)
    monkeypatch.setattr(l16.structure_context, 'analyze_symbol', lambda *a, **k: st)
    monkeypatch.setattr(l16.liquidity_context, 'analyze_symbol', lambda *a, **k: liq)
    monkeypatch.setattr(l16.premium_discount, 'analyze_symbol', lambda *a, **k: pd)
    monkeypatch.setattr(l16.market_regime, 'analyze_symbol', lambda *a, **k: None)
    for m in (l16.cisd, l16.choch, l16.mss):
        monkeypatch.setattr(m, 'analyze_symbol', lambda *a, **k: None)
    module_evidence_bus.clear()
    for src, side in bus:
        module_evidence_bus.publish(src, {'symbol': 'EUR/USD', 'side': side, 'tf': 'H1'})
    return l16.assess('EUR/USD', 'LONG', {})


def _fact(x, event):
    return next(f for f in x['facts'] if f['event'] == event)


def test_premium_is_against_long_not_a_free_vote(monkeypatch):
    x = _l16(monkeypatch, pd_alignment=-1)
    f = _fact(x, 'PREMIUM_DISCOUNT')
    assert f['side'] == -1 and f['timeframe'] == 'H1'


def test_low_residual_route_is_neutral(monkeypatch):
    x = _l16(monkeypatch, pd_alignment=1, liq_alignment=-1)
    assert _fact(x, 'IRL_ERL_ROUTE')['side'] == 0
    assert _fact(x, 'PREMIUM_DISCOUNT')['side'] == 1


def test_bus_keeps_opposing_specialists(monkeypatch):
    x = _l16(monkeypatch, pd_alignment=1, bus=(('ORDER_BLOCK', 'LONG'), ('DISBALANCE', 'SHORT')))
    sides = {f['event']: f['side'] for f in x['facts']}
    assert sides['ORDER_BLOCK'] == 1 and sides['DISBALANCE'] == -1
    module_evidence_bus.clear()


def test_structure_alone_is_no_longer_diverse(monkeypatch):
    # Before Stage55: STRUCTURE + free LIQUIDITY + free LOCATION = 3 families = DIVERSE.
    x = _l16(monkeypatch, pd_alignment=-1, liq_alignment=-1)
    ind = l19.assess('EUR/USD', 'LONG', x, {}, {})
    assert ind['independence'] == 'CONCENTRATED'
    assert 'LOCATION' in ind['opposed_families']


def test_l16_flags_restore_old_behaviour(monkeypatch):
    monkeypatch.setattr(cfg, 'STAGE55_L16_CONTEXT_SIDE_FROM_ALIGNMENT', False)
    monkeypatch.setattr(cfg, 'STAGE55_L16_BUS_BOTH_SIDES', False)
    x = _l16(monkeypatch, pd_alignment=-1, liq_alignment=-1, bus=(('DISBALANCE', 'SHORT'),))
    assert _fact(x, 'PREMIUM_DISCOUNT')['side'] == 1 and _fact(x, 'IRL_ERL_ROUTE')['side'] == 1
    assert not any(f['event'] == 'DISBALANCE' for f in x['facts'])
    module_evidence_bus.clear()


def _core(facts, adaptive=None):
    return l21.assess('EUR/USD', 1, {'facts': facts}, {'integrity': 'COHERENT'},
                      {'independence': 'MIXED'}, {'readiness': 'MATURE'}, adaptive or {})


def test_l21_m5_opposition_weighs_less_than_h4_support():
    x = _core([{'family': 'STRUCTURE', 'side': 1, 'timeframe': 'H4'},
               {'family': 'LIQUIDITY', 'side': -1, 'timeframe': 'M5'}])
    assert x['conflict_ratio'] < 0.2 and x['directional_entropy'] < 0.6
    y = _core([{'family': 'STRUCTURE', 'side': 1, 'timeframe': 'M5'},
               {'family': 'LIQUIDITY', 'side': -1, 'timeframe': 'H4'}])
    assert y['conflict_ratio'] > 0.8
    assert x['conflict_ratio'] + y['conflict_ratio'] == 1.0  # mirror symmetry


def test_l21_zero_skill_forecaster_gets_no_brier_skill():
    facts = [{'family': 'STRUCTURE', 'side': 1, 'timeframe': 'H1'}]
    climatology = {'pair_metrics': {'n': 60, 'state': 'CALIBRATED', 'brier': 0.16, 'coverage': 0.80}}
    skilled = {'pair_metrics': {'n': 60, 'state': 'CALIBRATED', 'brier': 0.08, 'coverage': 0.80}}
    a = _core(facts, climatology)['reliability']; b = _core(facts, skilled)['reliability']
    assert a == 65.0          # 0.20 + 0.45·maturity, skill 0
    assert b > a
    no_cov = {'pair_metrics': {'n': 60, 'state': 'CALIBRATED', 'brier': 0.12}}
    assert _core(facts, no_cov)['reliability'] == 83.2   # old 0.25 reference kept as fallback


def test_l22_zero_uncertainty_is_a_value_not_missing():
    facts = [{'family': 'A', 'side': 1, 'timeframe': 'H1'}, {'family': 'B', 'side': 1, 'timeframe': 'H4'}]
    z = l22.assess('EUR/USD', 1, {'facts': facts}, {'uncertainty': 0.0, 'reliability': 100, 'shadow_probability': 60})
    e = l22.assess('EUR/USD', 1, {'facts': facts}, {'uncertainty': 0.01, 'reliability': 100, 'shadow_probability': 60})
    assert abs((z['shadow_interval_high'] - z['shadow_interval_low']) - (e['shadow_interval_high'] - e['shadow_interval_low'])) < 0.1


def test_l24_evidence_against_candidate_is_not_resilience():
    c = {'reliability': 80}; s = {'stability_score': 60}; k = {'mathematical_confidence': 60}
    f_for = [{'family': 'A', 'side': 1, 'timeframe': 'M15'}] * 4 + [{'family': 'B', 'side': -1, 'timeframe': 'M15'}]
    f_against = [{'family': 'A', 'side': -1, 'timeframe': 'M15'}] * 4 + [{'family': 'B', 'side': 1, 'timeframe': 'M15'}]
    a = l24.assess('EUR/USD', 1, {'facts': f_for}, c, s, k)
    b = l24.assess('EUR/USD', 1, {'facts': f_against}, c, s, k)
    assert a['evidence_margin'] == 60.0 and b['evidence_margin'] == 0.0
    assert b['mathematical_resilience'] < a['mathematical_resilience']
    assert b['state'] == 'FRAGILE'


def test_layers_stay_observe_only():
    facts = [{'family': 'A', 'side': 1, 'timeframe': 'H1'}]
    for x in (_core(facts), l24.assess('EUR/USD', 1, {'facts': facts}, {}, {}, {})):
        assert x['trade_effect'] is False and x['probability_effect'] is False and x['threshold_effect'] is False
