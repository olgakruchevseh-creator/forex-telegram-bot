"""Farley-style pattern-failure lifecycle, context only.

Replays recent HTF structural-pattern confirmations on historical prefixes and
checks whether price subsequently reclaimed the trigger in the opposite
direction. It never emits Telegram alerts and never forms a KILLER family.
"""
from __future__ import annotations
from dataclasses import dataclass, asdict
from analysis import atr, closed_candles
import config as cfg
import patterns

TF_MINUTES={"W1":10080,"D1":1440,"H4":240,"H1":60}

@dataclass(frozen=True)
class PatternFailureContext:
    available: bool=False
    state: str="NONE"
    original_pattern: str=""
    original_side: str=""
    failure_side: str=""
    timeframe: str=""
    trigger: float=0.0
    reclaim_closes: int=0
    displacement: bool=False
    alignment: int=0
    score: int=50
    reason: str=""
    family: str="CORRELATED_PRICE_ACTION_CONTEXT"
    def as_dict(self): return asdict(self)

def _naive(dt):
    from datetime import datetime, timezone
    try:
        d=datetime.fromisoformat(str(dt).strip().replace("Z","+00:00").replace(" ","T",1))
    except ValueError:
        return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d

def _age_h1(h1_dts, bar, tf):
    """Closed H1 bars (trading hours) since `bar` of `tf` closed; None if unknown."""
    from datetime import timedelta
    opened=_naive(getattr(bar,"dt",""))
    if opened is None or not h1_dts:return None
    from analysis import bar_close_utc  # Stage79 C75-6
    closed=bar_close_utc(opened,TF_MINUTES[tf])
    return sum(1 for d in h1_dts if d>=closed)

def _side(direction):
    return 1 if direction in (1,"LONG") else -1 if direction in (-1,"SHORT") else 0

def analyze_symbol(symbol, by_tf, direction):
    if not getattr(cfg,"PATTERN_FAILURE_CONTEXT_ENABLED",True): return None
    wanted=_side(direction)
    if not wanted:return None
    # Bars that closed after the provider request started are provisional.
    by_tf=patterns.final_by_tf(None,symbol,by_tf or {})
    lookback=int(getattr(cfg,"PATTERN_FAILURE_LOOKBACK_BARS",8))
    best=None
    per_tf={}  # strongest failure per timeframe; the old loop kept the LAST one
    rank={"H1":0,"H4":1,"D1":2,"W1":3}
    # Stage74 (C73-4): the window is measured in hours, not in bars of the
    # pattern's own TF.  8 W1 bars = 8 weeks: the failure of a two-month-old
    # weekly figure still gave +2 to an hourly decision.  Now the confirming
    # bar must have closed within PATTERN_FAILURE_MAX_AGE_H1 closed H1 (trading
    # hours, ≈ one trading week) — and within the old 8-bar window as well.
    max_age=int(getattr(cfg,"PATTERN_FAILURE_MAX_AGE_H1",120))
    use_hours=bool(getattr(cfg,"STAGE74_PF_WINDOW_HOURS",True))
    h1_dts=[]
    if use_hours:
        h1_raw=(by_tf or {}).get("H1") or []
        if h1_raw and hasattr(h1_raw[-1],"dt"):
            h1_dts=[d for d in (_naive(x.dt) for x in closed_candles(h1_raw,60)) if d is not None]
    for tf in ("H1","H4","D1","W1"):
        raw=(by_tf or {}).get(tf) or []
        if raw and not hasattr(raw[-1], "dt"):
            continue
        bars=closed_candles(raw,TF_MINUTES[tf])
        if len(bars)<35: continue
        start=max(30,len(bars)-lookback-1)
        for end in range(start,len(bars)-1):
            hist=bars[:end+1]
            if use_hours and tf!="H1":
                age=_age_h1(h1_dts,hist[-1],tf)
                if age is not None and age>max_age: continue
            for p in patterns.structural_patterns(tf,hist):
                if str(p.dt)!=str(hist[-1].dt): continue
                original=1 if p.side=="LONG" else -1
                failure=-original
                if failure!=wanted: continue
                after=bars[end+1:]
                if not after: continue
                av=atr(hist,14) or abs(hist[-1].high-hist[-1].low) or 1e-12
                tol=av*float(getattr(cfg,"PATTERN_FAILURE_RECLAIM_ATR",.08))
                trigger=float(p.level)
                beyond=[(x.close<trigger-tol if original>0 else x.close>trigger+tol) for x in after]
                if getattr(cfg,"STAGE73_PF_CONSECUTIVE_RUN",True):
                    # Stage73: «2 closes» must mean the failure HELD for two
                    # closes now.  The old total also counted an earlier
                    # reclaim that the pattern later overcame again, so one
                    # fresh close after a resumed pattern already read as a
                    # confirmed failure (+2 to Master/Killer).
                    closes=0
                    for b in reversed(beyond):
                        if not b: break
                        closes+=1
                else:
                    closes=sum(beyond)
                last=after[-1]
                body=abs(last.close-last.open)
                disp=body>=av*float(getattr(cfg,"PATTERN_FAILURE_DISPLACEMENT_ATR",.40)) and ((last.close-last.open)*failure>0)
                # The failure must still hold NOW: if price re-crossed the
                # trigger back in the pattern's direction, the pattern resumed
                # and an old reclaim is no longer a failure of it.
                still=(last.close<trigger-tol) if original>0 else (last.close>trigger+tol)
                if closes>=1 and still:
                    score=min(90,76+min(8,closes*3)+(6 if disp else 0))
                    state="ПРОВАЛ ПАТТЕРНА ПОДТВЕРЖДЁН" if closes>=2 or disp else "ВОЗВРАТ ЗА ТРИГГЕР ПАТТЕРНА"
                    cand=PatternFailureContext(True,state,p.name,p.side,"LONG" if failure>0 else "SHORT",tf,trigger,closes,disp,1,score,"ожидаемое продолжение паттерна не удержалось; цена вернулась за его trigger/neckline")
                    if tf not in per_tf or cand.score>per_tf[tf].score:
                        per_tf[tf]=cand
    if not per_tf: return None
    # Prefer the strongest failure; on equal score the HIGHER timeframe wins
    # (the module is HTF context). alignment = how many TFs agree.
    best=max(per_tf.values(),key=lambda c:(c.score,rank[c.timeframe]))
    from dataclasses import replace
    return replace(best,alignment=len(per_tf))

def score_delta(ctx,direction):
    if not ctx:return 0
    wanted=_side(direction)
    failure=1 if ctx.failure_side=="LONG" else -1 if ctx.failure_side=="SHORT" else 0
    if not wanted or failure!=wanted:return 0  # never boost the opposite side
    return 2 if ctx.alignment>0 and ctx.state=="ПРОВАЛ ПАТТЕРНА ПОДТВЕРЖДЁН" else 0

def describe(ctx):
    if not ctx:return "Провал паттерна: не подтверждён"
    return (f"Провал паттерна: {ctx.state} · {ctx.original_pattern} {ctx.timeframe} "
            f"{ctx.original_side} → {ctx.failure_side} · возвратов {ctx.reclaim_closes}.")
