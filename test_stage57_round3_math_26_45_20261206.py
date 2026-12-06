"""Stage57 — round 3: mathematical layers 15, 26–45 (OBSERVE_ONLY telemetry)."""
import config as cfg
import layer15_event_sequence as l15
import layer21_mathematical_core as l21
import layer22_mathematical_stability as l22
import layer23_mathematical_confidence as l23
import layer24_mathematical_resilience as l24
import layer25_information_value as l25
import layer26_mathematical_coherence as l26
import layer27_uncertainty_budget as l27
import layer28_decision_margin as l28
import layer29_support_geometry as l29
import layer44_aggregator_agreement as l44
import layer45_final_mathematical_consensus as l45

FAM = ['STRUCTURE', 'LIQUIDITY', 'IMBALANCE', 'ORDERFLOW', 'MOMENTUM', 'PREMIUM_DISCOUNT', 'MACRO', 'PATTERN']


def _chain(facts, side=1, integrity='COHERENT', ind='DIVERSE', rd='MATURE'):
    si = {'facts': facts}
    o = {21: l21.assess('EUR/USD', side, si, {'integrity': integrity}, {'independence': ind}, {'readiness': rd}, {})}
    o[22] = l22.assess('EUR/USD', side, si, o[21])
    o[23] = l23.assess('EUR/USD', side, si, o[21], o[22])
    o[24] = l24.assess('EUR/USD', side, si, o[21], o[22], o[23])
    o[25] = l25.assess('EUR/USD', side, si, o[21], o[22], o[23], o[24])
    a = ('EUR/USD', o[21], o[22], o[23], o[24], o[25])
    o[26] = l26.assess(*a); a += (o[26],)
    o[27] = l27.assess(*a); a += (o[27],)
    o[28] = l28.assess(*a); a += (o[28],)
    o[29] = l29.assess(*a); a += (o[29],)
    o[44] = l44.assess(*a)
    o[45] = l45.assess(*a, o[44])
    return o


def _strong(n=8):
    tfs = ['H4', 'H1', 'H4', 'H1', 'H4', 'H1', 'D1', 'H1']
    return [{'family': f, 'side': 1, 'timeframe': t} for f, t in zip(FAM[:n], tfs[:n])]


def test_l26_strong_aligned_setup_is_not_incoherent():
    o = _chain(_strong())
    # Old: shadow 57.6 (shrunk to 0.5 by design) vs posterior 89.9 -> gap 32 -> INCOHERENT.
    assert o[26]['state'] == 'COHERENT'
    assert o[26]['cross_estimator_gap'] == 0.0
    assert o[26]['estimator_gap_basis'] == 'ALIGNED_SHARE_VS_POSTERIOR_OUTSIDE_80PCT_BAND'


def test_l26_still_flags_real_estimator_disagreement():
    core = {'state': 'MATHEMATICAL_CORE_READY', 'quality_coordinate': 70, 'shadow_probability': 55,
            'reliability': 60, 'conflict_ratio': 0.0}
    conf = {'state': 'CAUTIOUS', 'mathematical_confidence': 70, 'smoothed_directional_support': 30,
            'effective_family_sample': 8.0}
    x = {'state': 'S', 'stability_score': 70}
    res = {'state': 'S', 'mathematical_resilience': 70}
    info = {'state': 'INFORMATIVE', 'information_value': 70, 'information_sufficiency': 70, 'contradiction_index': 10}
    out = l26.assess('EUR/USD', core, x, conf, res, info)
    assert out['state'] == 'INCOHERENT' and out['cross_estimator_gap'] > 50


def test_l45_more_facts_for_never_score_below_the_mirror_against():
    sets = [
        [{'family': 'MACRO', 'side': 1, 'timeframe': 'M15'}],
        [{'family': 'STRUCTURE', 'side': 1, 'timeframe': 'H1'}, {'family': 'LIQUIDITY', 'side': 1, 'timeframe': 'H4'},
         {'family': 'MOMENTUM', 'side': -1, 'timeframe': 'M15'}],
        _strong(4),
    ]
    for facts in sets:
        mirror = [dict(f, side=-f['side']) for f in facts]
        for_, against = _chain(facts, integrity='PARTIAL', ind='MIXED', rd='DEVELOPING'), \
            _chain(mirror, integrity='PARTIAL', ind='MIXED', rd='DEVELOPING')
        assert for_[45]['final_consensus'] > against[45]['final_consensus'], facts


def test_l45_agreement_only_subtracts():
    o = _chain(_strong())
    assert 0.0 <= o[45]['agreement_penalty_pct'] <= 10.0
    assert o[45]['state'] == 'FINAL_CONSENSUS_STRONG'


def _stack(level):
    core = {'state': 'MATHEMATICAL_CORE_READY', 'quality_coordinate': level}
    return (core, {'state': 'S', 'stability_score': level}, {'state': 'S', 'mathematical_confidence': level},
            {'state': 'S', 'mathematical_resilience': level}, {'state': 'S', 'information_value': level},
            {'state': 'S', 'mathematical_coherence': level}, {'state': 'S', 'uncertainty_budget': 100 - level})


def test_l28_weak_stacks_keep_their_order_and_never_hit_zero():
    a = l28.assess('EUR/USD', *_stack(20))['decision_margin']
    b = l28.assess('EUR/USD', *_stack(30))['decision_margin']
    assert 0.0 < a < b      # old: both exactly 0.0
    mid = l28.assess('EUR/USD', *_stack(55))['decision_margin']
    assert abs(mid - 50.0) < 1e-6


def test_l27_weak_link_is_the_weakest_coordinate_not_the_largest_weighted_term():
    core = {'state': 'MATHEMATICAL_CORE_READY', 'quality_coordinate': 46}
    out = l27.assess('EUR/USD', core, {'state': 'S', 'stability_score': 90},
                     {'state': 'S', 'mathematical_confidence': 90}, {'state': 'S', 'mathematical_resilience': 90},
                     {'state': 'S', 'information_value': 38}, {'state': 'S', 'mathematical_coherence': 90})
    assert out['dominant_uncertainty_source'] == 'core_quality'   # largest weighted share
    assert out['weakest_source'] == 'information'
    assert out['state'] == 'LOCAL_WEAK_LINK'                     # old: CONTROLLED_UNCERTAINTY


def test_l15_exposes_setup_state_for_layer17():
    out = l15.assess('EUR/USD', 'LONG', [], {}, {})
    assert out['setup_state'] == out['state']


def test_stage57_flags_restore_old_behaviour(monkeypatch):
    for k in ('STAGE57_L26_SAME_QUANTITY_ESTIMATORS', 'STAGE57_L45_AGREEMENT_AS_PENALTY',
              'STAGE57_L28_SMOOTH_MARGIN', 'STAGE57_L27_TRUE_WEAKEST_LINK'):
        assert getattr(cfg, k) is True
        monkeypatch.setattr(cfg, k, False)
    assert l28.assess('EUR/USD', *_stack(20))['decision_margin'] == 0.0
    o = _chain(_strong())
    assert o[26]['estimator_gap_basis'] == 'RAW_PROBABILITY_GAP'
    assert o[45]['agreement_penalty_pct'] == 0.0


def test_layers_remain_observe_only():
    o = _chain(_strong())
    for n in (26, 27, 28, 29, 45):
        assert o[n]['trade_effect'] is False and o[n]['observe_only'] is True
