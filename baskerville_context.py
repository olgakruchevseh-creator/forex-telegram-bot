"""Baskerville / failed-expectation context inspired by Elder.

Context only. It never creates a trade, veto, or independent KILLER family.
A failed strong divergence becomes useful only after closed-H1 structural failure
and opposite MACD-H/price follow-through. State is kept in-process per symbol.
"""
from __future__ import annotations
from dataclasses import dataclass
from analysis import closed_candles, atr
import config as cfg
import divergence_context

@dataclass(frozen=True)
class BaskervilleContext:
    available: bool=False
    confirmed: bool=False
    direction: int=0       # direction supported by the failure (opposite original setup)
    original_direction: int=0
    state: str="NONE"      # ARMED / REACTED / STALLED / FAILED
    age_bars: int=0
    reason: str=""
    family: str="DIVERGENCE_CONTEXT"  # deliberately correlated; never a new family

_STATE={}
_RESTORED=set()   # symbols whose scenario was rebuilt from H1 history in this process

def reset_state():
    _STATE.clear(); _RESTORED.clear()

def _regular(div):
    return bool(div and div.confirmed and (div.kind.startswith("MACD_H_REGULAR") or div.kind.startswith("RSI_REGULAR")))

def _analyze_stable(symbol, bars, div):
    """Stage73: one armed scenario per divergence episode.

    The old signature contained the 12-bar trigger high/low.  That window slides
    every hour, and a new lower low (exactly the failure the module waits for)
    changes it too, so the scenario was re-armed with age 0 and never reached
    FAILED while the divergence stayed confirmed.  Now the levels are frozen at
    arming, age is counted in closed H1 bars from the arming bar (not in calls),
    the reaction is the best close since arming in ATR, and the scenario expires.
    """
    stamp=str(getattr(bars[-1],"dt",""))
    st=_STATE.get(symbol) or {}
    active="side" in st
    regular=_regular(div)
    if not regular or div.direction!=st.get("consumed"):
        st.pop("consumed",None)
    if regular and (not active or int(st["side"])!=div.direction) and st.get("consumed")!=div.direction:
        av=atr(bars,14) or max(float(bars[-1].high)-float(bars[-1].low),1e-12)
        st={"sig":(div.kind,div.direction),"side":div.direction,"high":div.trigger_high,"low":div.trigger_low,
            "start":stamp,"age":0,"start_close":float(bars[-1].close),"atr":float(av)}
        _STATE[symbol]=st
        return BaskervilleContext(True,False,0,div.direction,"ARMED",0,"сильная дивергенция: ожидается подтверждённая реакция")
    if not active:
        if st: _STATE[symbol]=st
        else: _STATE.pop(symbol,None)
        return BaskervilleContext(True,False,0,0,"NONE",0,"нет активного сценария ожидаемой реакции")
    side=int(st["side"])
    idx=next((i for i in range(len(bars)-1,-1,-1) if str(bars[i].dt)==st["start"]),None)
    def _retire(state,age,reason,confirmed=False,direction=0):
        _STATE[symbol]={"consumed":side}
        return BaskervilleContext(True,confirmed,direction,side,state,age,reason)
    if idx is None:
        return _retire("EXPIRED",int(st.get("age",0)),"бар постановки вне истории — сценарий снят")
    age=len(bars)-1-idx; st["age"]=age; st["last_stamp"]=stamp
    since=bars[idx+1:]
    av=float(st.get("atr") or 0) or atr(bars[:idx+1],14) or 1e-12  # state armed by an older version has no ATR
    best=max(((float(x.close)-float(st["start_close"]))*side for x in since),default=0.0)
    if best>=av*float(getattr(cfg,"BASKERVILLE_REACTION_ATR",1.5)):
        return _retire("REACTED",age,"ожидаемая реакция состоялась")
    close=float(bars[-1].close)
    failed=(side>0 and close<float(st["low"])) or (side<0 and close>float(st["high"]))
    mh=divergence_context._macd_hist([float(x.close) for x in bars])
    hist=float(mh[-1]) if mh and mh[-1] is not None else 0.0
    momentum_against=(hist<0 if side>0 else hist>0)
    follow=sum(1 for x in bars[-3:] if (float(x.close)-float(x.open))*(-side)>0)>=2
    if age>=3 and failed and momentum_against and follow:
        return _retire("FAILED",age,
            "ожидаемая реакция не состоялась; экстремум нарушен закрытой H1; MACD-H и 2/3 H1 подтверждают противоположное движение",
            True,-side)
    if age>int(getattr(cfg,"BASKERVILLE_MAX_AGE_H1",24)):
        return _retire("EXPIRED",age,"ни реакции, ни провала за отведённое окно — сценарий снят")
    state="STALLED" if age>=3 else "ARMED"
    return BaskervilleContext(True,False,0,side,state,age,"реакция пока недостаточна; противоположное направление не подтверждено")

def _prefix_market(symbol, market, stamp):
    """Own H1 and SMT-peer H1 cut at `stamp` (same hours as the live call had)."""
    out={}
    names=[symbol]+[peer for peer,_ in divergence_context.SMT_PEERS.get(symbol,())]
    for name in names:
        h1=((market or {}).get(name) or {}).get("H1") or []
        cut=[x for x in h1 if str(getattr(x,"dt",""))<=stamp]
        if cut: out[name]={"H1":cut}
    return out

def _restore(symbol, market, bars, desired_side):
    """Stage74 (C73-1): rebuild the scenario after a restart from closed H1.

    Arming, frozen levels, age, reaction and verdict are all functions of
    closed H1 bars, so the state machine is replayed bar by bar over the last
    BASKERVILLE_MAX_AGE_H1+BASKERVILLE_RESTORE_EXTRA_H1 hours before the live
    bar.  A deploy no longer drops an armed scenario (or re-arms an episode
    that was already judged).
    """
    span=int(getattr(cfg,"BASKERVILLE_MAX_AGE_H1",24))+int(getattr(cfg,"BASKERVILLE_RESTORE_EXTRA_H1",48))
    first=max(45,len(bars)-1-span)
    for end in range(first,len(bars)-1):
        hist=bars[:end+1]
        stamp=str(getattr(hist[-1],"dt",""))
        div=divergence_context.analyze_symbol(symbol,_prefix_market(symbol,market,stamp),desired_side)
        _analyze_stable(symbol,hist,div)

def analyze_symbol(symbol, market, desired_side=0):
    by_tf=(market or {}).get(symbol) or {}
    bars=closed_candles(by_tf.get("H1") or [],60)
    if len(bars)<45:return BaskervilleContext()
    div=divergence_context.analyze_symbol(symbol,market,desired_side)
    if getattr(cfg,"STAGE73_BASKERVILLE_STABLE_ARM",True):
        if (getattr(cfg,"STAGE74_BASKERVILLE_RESTORE",True) and symbol not in _RESTORED
                and symbol not in _STATE):
            _RESTORED.add(symbol)
            try:
                _restore(symbol,market,bars,desired_side)
            except Exception:  # context only: a failed rebuild must not block Killer
                _STATE.pop(symbol,None)
        _RESTORED.add(symbol)
        return _analyze_stable(symbol,bars,div)
    stamp=str(getattr(bars[-1],"dt",""))
    st=_STATE.get(symbol)
    if st is not None and "side" not in st: st=None
    # Arm only a confirmed regular divergence. SMT/hidden divergence remains ordinary context.
    if div and div.confirmed and (div.kind.startswith("MACD_H_REGULAR") or div.kind.startswith("RSI_REGULAR")):
        sig=(div.kind,div.direction,round(div.trigger_high,8),round(div.trigger_low,8))
        if not st or st.get("sig")!=sig:
            st={"sig":sig,"side":div.direction,"high":div.trigger_high,"low":div.trigger_low,
                "start":stamp,"age":0,"start_close":float(bars[-1].close)}
            _STATE[symbol]=st
            return BaskervilleContext(True,False,0,div.direction,"ARMED",0,"сильная дивергенция: ожидается подтверждённая реакция")
    if not st:return BaskervilleContext(True,False,0,0,"NONE",0,"нет активного сценария ожидаемой реакции")
    if st.get("last_stamp")!=stamp:
        st["age"]+=1; st["last_stamp"]=stamp
    side=int(st["side"]); close=float(bars[-1].close)
    # A meaningful response before failure retires the setup; require 0.35% relative move or boundary progress.
    base=max(abs(float(st["start_close"])),1e-12)
    response=(close-float(st["start_close"]))/base*side
    if response>=0.0035:
        _STATE.pop(symbol,None)
        return BaskervilleContext(True,False,0,side,"REACTED",st["age"],"ожидаемая реакция состоялась")
    # Do not call 1-2 candles a failure. Require >=3 closed H1 bars plus boundary violation.
    failed=(side>0 and close<float(st["low"])) or (side<0 and close>float(st["high"]))
    mh=divergence_context._macd_hist([float(x.close) for x in bars])
    hist=float(mh[-1]) if mh and mh[-1] is not None else 0.0
    momentum_against=(hist<0 if side>0 else hist>0)
    recent=bars[-3:]
    follow=sum(1 for x in recent if (float(x.close)-float(x.open))*(-side)>0)>=2
    if st["age"]>=3 and failed and momentum_against and follow:
        opposite=-side; _STATE.pop(symbol,None)
        return BaskervilleContext(True,True,opposite,side,"FAILED",st["age"],
            "ожидаемая реакция не состоялась; экстремум нарушен закрытой H1; MACD-H и 2/3 H1 подтверждают противоположное движение")
    state="STALLED" if st["age"]>=3 else "ARMED"
    return BaskervilleContext(True,False,0,side,state,st["age"],"реакция пока недостаточна; противоположное направление не подтверждено")

def score_delta(ctx,side:int)->int:
    if not ctx or not ctx.confirmed:return 0
    return 2 if ctx.direction==(1 if side>0 else -1) else -2

def describe(ctx):
    if not ctx or not ctx.available:return "Баскервиль: данных недостаточно"
    if ctx.confirmed:return f"Баскервиль: ПРОВАЛ СИЛЬНОГО СЦЕНАРИЯ · {ctx.reason}"
    return f"Баскервиль: {ctx.state} · {ctx.reason}"
