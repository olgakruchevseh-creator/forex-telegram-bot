"""Inside Bar / Mother Bar shared Price Action context.

Read-only context layer. It never emits LONG/SHORT by itself. Inside bars are
compression; only a closed break of the Mother Bar or a wick sweep with a close
back inside is classified as a directional *context* event. Downstream trade
logic still owns structure/MSS/BOS, zone reaction, OHLC and late-entry guards.
"""
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
import config as cfg
from analysis import atr, closed_candles

_TF_MIN={"D1":1440,"H4":240,"H1":60,"M15":15,"M5":5}

@dataclass(frozen=True)
class InsideBarContext:
    timeframe:str
    state:str                 # NONE / COMPRESSION / BREAKOUT_CONFIRMED / FALSE_BREAK
    direction:int             # context direction only; never a signal
    mother_high:float|None
    mother_low:float|None
    mother_atr_ratio:float|None
    inside_count:int
    nested:bool
    confirmed:bool
    reason:str
    family:str="COMPRESSION/PRICE_ACTION"
    event_dt:str=""
    def as_dict(self): return asdict(self)

def _inside(bar,mother):
    return bar.high < mother.high and bar.low > mother.low

def _scan_tf(bars,tf):
    mins=_TF_MIN[tf]; b=closed_candles(bars or [],mins)
    if len(b)<18:return None
    # Find the freshest Mother Bar followed by >=1 strict inside bar. Allow up
    # to six compressed bars, then inspect the next closed candle if present.
    start=max(0,len(b)-9)
    best=None
    for i in range(start,len(b)-1):
        mother=b[i]; j=i+1; count=0
        while j<len(b) and _inside(b[j],mother) and count<6:
            count+=1; j+=1
        if not count:continue
        av=atr(b[:i+1],14) if i>=14 else 0.0
        ratio=(mother.high-mother.low)/av if av>0 else None
        state="COMPRESSION"; direction=0; confirmed=False
        reason=f"{count} inside bar(s) внутри Mother Bar"
        if j<len(b):
            x=b[j]
            # Close outside is required for breakout classification. A wick
            # alone is explicitly not a breakout.
            if x.close>mother.high:
                state="BREAKOUT_CONFIRMED";direction=1;confirmed=True;reason="закрытие выше High Mother Bar"
            elif x.close<mother.low:
                state="BREAKOUT_CONFIRMED";direction=-1;confirmed=True;reason="закрытие ниже Low Mother Bar"
            elif x.high>mother.high and x.low<mother.low:
                # Both extremes swept and the close is back inside: an outside
                # bar. Which side was swept first is unknown inside one bar, so
                # it is NOT a directional false break (it used to be read as
                # a bearish sweep of the High only because that check came first).
                reason="outside bar: оба края Mother Bar пройдены, закрытие внутри; направление не определено"
            elif x.high>mother.high and x.close<=mother.high and x.close>=mother.low:
                state="FALSE_BREAK";direction=-1;confirmed=True;reason="sweep High Mother Bar + возврат закрытием внутрь"
            elif x.low<mother.low and x.close>=mother.low and x.close<=mother.high:
                state="FALSE_BREAK";direction=1;confirmed=True;reason="sweep Low Mother Bar + возврат закрытием внутрь"
            else:
                reason="выход не подтверждён закрытием; остаётся compression context"
        ctx=InsideBarContext(tf,state,direction,mother.high,mother.low,round(ratio,2) if ratio is not None else None,count,count>=2,confirmed,reason,event_dt=(b[j].dt if j<len(b) else b[-1].dt))
        if getattr(cfg,"STAGE65_INSIDE_BAR_CLOSE_TIME",True):
            # Stage65: «freshest» really means the newest event. The old rank
            # preferred more inside bars, so an older Mother Bar beat a newer one.
            rank=(1 if ctx.confirmed else 0,min(j,len(b)-1),count)
        else:
            rank=(1 if ctx.confirmed else 0,count,i)
        if best is None or rank>best[0]: best=(rank,ctx)
    return best[1] if best else None

def analyze_symbol(symbol,by_tf,direction=0):
    """Return freshest useful context, preferring confirmed events over compression."""
    found=[]
    for tf in ("H4","H1","M15","M5","D1"):
        c=_scan_tf((by_tf or {}).get(tf) or [],tf)
        if c:found.append(c)
    if not found:return None
    confirmed=[c for c in found if c.confirmed]
    pool=confirmed or found
    # Freshness wins. TF is only a tie-breaker, never a reason to return an older event.
    priority={"H4":5,"H1":4,"M15":3,"M5":2,"D1":1}
    if getattr(cfg,"STAGE65_INSIDE_BAR_CLOSE_TIME",True):
        # Stage65: compare when the event bar CLOSED. Bar dt is the OPEN time,
        # so an H4 and an M5 that close at the same minute differed by 3h55m
        # and M5 «won» (M5 was chosen in 55% of scans, H4 in 6%).
        return max(pool,key=lambda c:(_close_key(c),priority.get(c.timeframe,0)))
    return max(pool,key=lambda c:(str(c.event_dt or ""),priority.get(c.timeframe,0)))

def _close_key(ctx):
    raw=str(ctx.event_dt or "").strip().replace("Z","+00:00")
    try:
        t=datetime.fromisoformat(raw)
    except (ValueError,TypeError):
        return datetime.min.replace(tzinfo=timezone.utc)
    t=t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
    from analysis import bar_close_utc  # Stage79 C75-6
    m=_TF_MIN.get(ctx.timeframe,0)
    return bar_close_utc(t,m) if m else t

def score_delta(ctx,direction:int)->int:
    """Tiny bounded context adjustment; never an independent confirmation family."""
    if not ctx or not ctx.confirmed or not direction:return 0
    return 2 if ctx.direction==direction else -2

def describe(ctx):
    if not ctx:return "Inside Bar: нет актуального контекста"
    ratio="n/a" if ctx.mother_atr_ratio is None else f"{ctx.mother_atr_ratio:.2f} ATR"
    side="LONG-context" if ctx.direction>0 else "SHORT-context" if ctx.direction<0 else "neutral"
    return f"Inside Bar: {ctx.state} · {ctx.timeframe} · {side} · inside {ctx.inside_count} · Mother {ratio}"
