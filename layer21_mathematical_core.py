"""Layer 21 — Unified Mathematical Core (OBSERVE_ONLY).

A common mathematical coordinate system for the existing expert stack.
It does NOT replace expert detectors and does NOT alter LONG/SHORT, vetoes,
thresholds, Telegram, or the printed live probability.

The layer separates:
- evidence diversity/effective independent evidence;
- directional conflict/entropy;
- scenario maturity/coherence;
- calibration reliability/sample maturity;
- a bounded shadow probability for later out-of-sample calibration.
"""
from __future__ import annotations
import math
import config as cfg
from mathematical_input_safety import safe_clip, safe_pct


def _side(v):
    if isinstance(v, str):
        u=v.upper(); return 1 if u in {"LONG","BUY","ЛОНГ"} else -1 if u in {"SHORT","SELL","ШОРТ"} else 0
    return 1 if v and v > 0 else -1 if v and v < 0 else 0


def _clip(x, lo=0.0, hi=1.0):
    return safe_clip(x, lo, hi)


def _entropy(a, b):
    n=a+b
    if n <= 0 or a <= 0 or b <= 0: return 0.0
    p=a/n; q=b/n
    return -(p*math.log(p,2)+q*math.log(q,2))


def _tf_weight(tf):
    # Same hierarchy as Layers 22–24: M15/M5 are confirmation, not equal votes.
    return {"W1":1.00,"D1":0.92,"H4":0.78,"H1":0.64,"M15":0.24,"M5":0.12}.get(str(tf or '').upper(),0.45)


def _num(v, default=None):
    try:
        x=float(v)
    except (TypeError, ValueError):
        return default
    return x if math.isfinite(x) else default


def _effective_n(counts):
    total=sum(counts.values())
    if total <= 0: return 0.0
    shares=[v/total for v in counts.values() if v > 0]
    den=sum(p*p for p in shares)
    return 1.0/den if den else 0.0


def _calibration_reliability(adaptive):
    a=adaptive if isinstance(adaptive,dict) else {}
    # Prefer mature local/regime/global metrics in the same order Layer 14 uses.
    metrics=[a.get('pair_metrics'),a.get('regime_metrics'),a.get('global_metrics')]
    chosen=None
    for m in metrics:
        if isinstance(m,dict) and m.get('state') not in {None,'INSUFFICIENT_HISTORY'}:
            chosen=m; break
    if chosen is None:
        for m in reversed(metrics):
            if isinstance(m,dict) and int(m.get('n') or 0)>0: chosen=m; break
    if not chosen: return 0.25,0,'INSUFFICIENT_HISTORY',None
    n=max(0,int(chosen.get('n') or 0)); min_n=max(4,int(getattr(cfg,'LAYER21_MIN_CALIBRATION_SAMPLES',30)))
    maturity=_clip(n/min_n)
    b=_num(chosen.get('brier'))
    brier=None if b is None else _clip(b,0,1)
    # Brier skill score. The honest "no skill" reference is climatology: always
    # forecasting the observed hit rate ybar gives Brier = ybar*(1-ybar), not 0.25.
    # With ybar=0.80 a constant 0.80 forecast scores 0.16 and used to earn skill 0.36.
    # Layer 14 reports ybar as 'coverage'; without it, fall back to the p=.5 reference.
    ref=0.25
    ybar=_num(chosen.get('coverage'))
    if getattr(cfg,'STAGE55_L21_BRIER_SKILL_BASE_RATE',True) and ybar is not None and 0.0<=ybar<=1.0:
        ref=ybar*(1.0-ybar)
    if brier is None:
        skill=0.5
    elif ref<=1e-9:
        skill=1.0 if brier<=1e-9 else 0.0
    else:
        skill=_clip(1.0-(brier/ref),0,1)
    reliability=_clip(0.20 + 0.45*maturity + 0.35*skill)
    return reliability,n,str(chosen.get('state') or 'UNKNOWN'),brier


def assess(pair: str, side, structured: dict|None, integrity: dict|None,
           independence: dict|None, readiness: dict|None,
           adaptive_confidence: dict|None=None) -> dict:
    if not getattr(cfg,'LAYER21_MATHEMATICAL_CORE_ENABLED',True):
        return {'layer':21,'observe_only':True,'state':'DISABLED','trade_effect':False}
    st=structured if isinstance(structured,dict) else {}; candidate=_side(side)
    facts=st.get('facts') if isinstance(st.get('facts'),list) else []
    aligned=[]; opposed=[]; neutral=[]; aw=0.0; ow=0.0
    for f in facts:
        if not isinstance(f,dict): continue
        s=_side(f.get('side')); fam=str(f.get('family') or 'UNKNOWN')
        w=_tf_weight(f.get('timeframe'))
        if candidate and s==candidate: aligned.append(fam); aw+=w
        elif candidate and s==-candidate: opposed.append(fam); ow+=w
        else: neutral.append(fam)
    ac={}; oc={}
    for f in aligned: ac[f]=ac.get(f,0)+1
    for f in opposed: oc[f]=oc.get(f,0)+1
    eff=_effective_n(ac)
    af=len(ac); of=len(oc); directional=len(aligned)+len(opposed)
    if getattr(cfg,'STAGE55_L21_TF_WEIGHTED_CONFLICT',True):
        # Stage55: conflict and entropy use the same TF weights as Layers 22–24, so an
        # M5 confirmation fact no longer weighs as much as an H4 structure fact.
        conflict=(ow/(aw+ow)) if (aw+ow)>0 else 0.0
        ent=_entropy(aw,ow)
    else:
        conflict=(len(opposed)/directional) if directional else 0.0
        ent=_entropy(len(aligned),len(opposed))

    it=integrity if isinstance(integrity,dict) else {}
    ind=independence if isinstance(independence,dict) else {}
    rd=readiness if isinstance(readiness,dict) else {}
    integrity_state=str(it.get('integrity') or 'UNKNOWN')
    diversity=str(ind.get('independence') or 'UNKNOWN')
    ready=str(rd.get('readiness') or 'UNKNOWN')
    coherence={'COHERENT':1.0,'PARTIAL':0.62,'CONFLICTED':0.15}.get(integrity_state,0.35)
    diversity_score={'DIVERSE':1.0,'MIXED':0.72,'CONCENTRATED':0.38}.get(diversity,0.30)
    maturity={'MATURE':1.0,'DEVELOPING':0.62,'CONFLICTED':0.15}.get(ready,0.30)
    evidence_strength=_clip(eff/max(1.0,float(getattr(cfg,'LAYER21_TARGET_EFFECTIVE_FAMILIES',3.0))))
    directional_consistency=_clip(1.0-conflict)
    structural_score=(0.28*coherence+0.22*diversity_score+0.20*maturity+
                      0.18*evidence_strength+0.12*directional_consistency)
    rel,n,cal_state,brier=_calibration_reliability(adaptive_confidence)
    uncertainty=_clip(0.42*ent + 0.28*(1.0-coherence) + 0.18*(1.0-diversity_score) + 0.12*(1.0-rel))

    # Shadow probability is deliberately conservative and shrunk toward 0.5 when
    # calibration history is weak. It is NOT the live signal probability.
    raw=0.50 + 0.32*(structural_score-0.50) - 0.16*conflict
    shrink=0.30 + 0.70*rel
    shadow=_clip(0.50 + (raw-0.50)*shrink,0.05,0.95)
    state='MATHEMATICAL_CORE_READY' if facts else 'NO_FACTS'
    return {'layer':21,'observe_only':True,'state':state,'pair':pair,'candidate_side':candidate,
            'quality_coordinate':round(structural_score*100,2),
            'shadow_probability':round(shadow*100,2),'shadow_probability_is_live':False,
            'reliability':round(rel*100,2),'uncertainty':round(uncertainty*100,2),
            'effective_evidence_families':round(eff,3),'aligned_family_count':af,
            'opposed_family_count':of,'conflict_ratio':round(conflict,4),
            'directional_entropy':round(ent,4),'calibration_samples':n,
            'calibration_state':cal_state,'calibration_brier':brier,
            'scenario_integrity':integrity_state,'evidence_independence':diversity,
            'decision_readiness':ready,'closed_h1_policy_preserved':True,
            'm15_m5_confirmation_only':True,'trade_effect':False,'direction_claim':False,
            'threshold_effect':False,'probability_effect':False,'veto_effect':False,
            'telegram_effect':False,
            'basis':'UNIFIED_MATH_COORDINATES_EFFECTIVE_EVIDENCE_CONFLICT_CALIBRATION'}
