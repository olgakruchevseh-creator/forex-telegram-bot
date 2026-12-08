"""Pump/Dump exhaustion context. Internal only; never emits Telegram signals."""
from dataclasses import dataclass
import config as cfg
from analysis import atr, closed_candles, _true_range

@dataclass(frozen=True)
class PumpDumpContext:
    available: bool=False; confirmed: bool=False; impulse: str=""; direction: int=0
    timeframe: str="H1"; impulse_atr: float=0.0; reclaimed: bool=False; reason: str=""
    family: str="LIQUIDITY/DELIVERY"

def _empirical_threshold(bars, look):
    """Quantile of max(open→high, open→low)/ATR14 over past `look`-bar windows.

    Each window is normalised by the SMA-ATR14 ending at the window's last bar,
    exactly as the live impulse (atr(b[:-1])) is; closed bars only.
    """
    q=float(getattr(cfg,"PUMP_DUMP_IMPULSE_QUANTILE",0.90))
    hist_n=int(getattr(cfg,"PUMP_DUMP_QUANTILE_HISTORY",240))
    min_n=int(getattr(cfg,"PUMP_DUMP_QUANTILE_MIN_SAMPLE",60))
    tr=_true_range(bars)
    vals=[]
    first=max(15,len(bars)-2*look-hist_n)
    for k in range(first,len(bars)-look):   # window = bars[k:k+look], strictly before the live one
        e=k+look; a=sum(tr[e-14:e])/14.0
        if a<=0: continue
        w=bars[k:k+look]; o=w[0].open
        vals.append(max(max(x.high for x in w)-o, o-min(x.low for x in w))/a)
    if len(vals)<min_n: return 0.0
    vals.sort()
    return vals[min(len(vals)-1,int(q*(len(vals)-1)+0.5))]

def _intact_pools(bars, end, side, look):
    """Confirmed 2/2 fractal highs (side>0) / lows (side<0) formed before bar
    `end` and not traded through by any later bar before `end`: the external
    liquidity an impulse starting at `end` could raid."""
    out=[]
    for i in range(max(2,end-look),end-2):
        if side>0:
            lv=bars[i].high
            if all(lv>=bars[j].high for j in (i-2,i-1,i+1,i+2)) and all(x.high<lv for x in bars[i+1:end]):
                out.append(lv)
        else:
            lv=bars[i].low
            if all(lv<=bars[j].low for j in (i-2,i-1,i+1,i+2)) and all(x.low>lv for x in bars[i+1:end]):
                out.append(lv)
    return out

def _event_at(b, k, look, external):
    """Pump/dump evaluated with b[k] as the reclaim bar. Returns
    (impulse_dir, extent, raid, reclaim, pool) or None when there is no impulse."""
    av=atr(b[:k],14)
    if av<=0:return None
    prior=b[k-look:k]; last=b[k]
    up=max(x.high for x in prior)-prior[0].open
    down=prior[0].open-min(x.low for x in prior)
    min_atr=float(getattr(cfg,"PUMP_DUMP_MIN_IMPULSE_ATR",1.35))
    if getattr(cfg,"STAGE73_PUMP_DUMP_EMPIRICAL_IMPULSE",True):
        # Stage73: 1.35 ATR of open-to-extreme excursion over 3 H1 is the
        # pair's ORDINARY 3-hour swing (replay: met on ~50% of all hours), so
        # «abnormal impulse + reclaim» fired on ~12% of hours.  The impulse now
        # has to sit in the pair's own upper tail: above the empirical quantile
        # of the same statistic over recent history (fixed floor kept).
        min_atr=max(min_atr,_empirical_threshold(b[:k],look))
    impulse_dir=1 if up>=down and up/av>=min_atr else -1 if down/av>=min_atr else 0
    if not impulse_dir:return (0,0.0,False,False,None)
    extent=(up if impulse_dir>0 else down)/av
    prev=prior[-1]; pool=None
    if external:
        # Stage74 (C73-3): a raid takes out EXTERNAL liquidity, an intact swing
        # formed before the impulse, and the reclaim closes back under it.
        # The old check compared the impulse with its own bars only.
        pools=_intact_pools(b,k-look,impulse_dir,int(getattr(cfg,"PUMP_DUMP_POOL_LOOKBACK",48)))
        o=prior[0].open
        if impulse_dir>0:
            hi=max(x.high for x in prior); taken=[p for p in pools if o<p<hi]
            pool=max(taken) if taken else None
            raid=pool is not None
            reclaim=raid and last.close<pool and last.close<(prev.open+prev.close)/2 and last.close<last.open
        else:
            lo=min(x.low for x in prior); taken=[p for p in pools if lo<p<o]
            pool=min(taken) if taken else None
            raid=pool is not None
            reclaim=raid and last.close>pool and last.close>(prev.open+prev.close)/2 and last.close>last.open
    elif impulse_dir>0:
        raid=prev.high>=max(x.high for x in prior[:-1]) if len(prior)>1 else True
        reclaim=last.close < (prev.open+prev.close)/2 and last.close<last.open
    else:
        raid=prev.low<=min(x.low for x in prior[:-1]) if len(prior)>1 else True
        reclaim=last.close > (prev.open+prev.close)/2 and last.close>last.open
    return (impulse_dir,extent,bool(raid),bool(reclaim),pool)

def analyze_symbol(symbol, by_tf, desired_side=0):
    if not getattr(cfg,"PUMP_DUMP_CONTEXT_ENABLED",True): return None
    b=closed_candles((by_tf or {}).get("H1") or [],60)
    if len(b)<25:return None
    if atr(b[:-1],14)<=0:return None
    look=max(2,int(getattr(cfg,"PUMP_DUMP_IMPULSE_BARS",3)))
    external=bool(getattr(cfg,"STAGE74_PUMP_DUMP_EXTERNAL_RAID",True))
    n=len(b)
    live=_event_at(b,n-1,look,external)
    if live is None:return None
    if external:
        # Stage74 (C73-3): the event lives up to PUMP_DUMP_EVENT_LIFE_H1 closed
        # H1 while the return holds: every close since the reclaim bar stays
        # back across the raided pool and the impulse extreme is not retaken.
        life=max(1,int(getattr(cfg,"PUMP_DUMP_EVENT_LIFE_H1",2)))
        for age in range(0,life):
            k=n-1-age
            if k-look<25:break
            ev=live if age==0 else _event_at(b,k,look,external)
            if not ev or not ev[0] or not (ev[2] and ev[3]):continue
            d,extent,_,_,pool=ev
            ext=max(x.high for x in b[k-look:k]) if d>0 else min(x.low for x in b[k-look:k])
            after=b[k+1:]
            holds=all((x.close<pool and x.high<=ext) if d>0 else (x.close>pool and x.low>=ext) for x in after)
            if not holds:continue
            return PumpDumpContext(True,True,"PUMP" if d>0 else "DUMP",-d,"H1",round(extent,2),True,
                "liquidity_raid_reclaimed" if age==0 else f"liquidity_raid_reclaimed_{age}h_ago")
        d,extent=live[0],live[1]
        if not d:return PumpDumpContext(True,False,reason="no_abnormal_impulse")
        return PumpDumpContext(True,False,"PUMP" if d>0 else "DUMP",0,"H1",round(extent,2),False,
            "impulse_without_external_raid" if not live[2] else "impulse_without_confirmed_reclaim")
    impulse_dir,extent,raid,reclaim,_=live
    if not impulse_dir:return PumpDumpContext(True,False,reason="no_abnormal_impulse")
    confirmed=bool(raid and reclaim)
    ctx_dir=-impulse_dir if confirmed else 0
    return PumpDumpContext(True,confirmed,"PUMP" if impulse_dir>0 else "DUMP",ctx_dir,"H1",round(extent,2),confirmed,
        "liquidity_extension_reclaimed" if confirmed else "impulse_without_confirmed_reclaim")

def score_delta(ctx, side:int)->int:
    if not ctx or not ctx.confirmed or not side:return 0
    return 2 if ctx.direction==side else -2

def describe(ctx):
    if not ctx or not ctx.available:return "Pump/Dump: нет актуального контекста"
    state="exhaustion/reclaim" if ctx.confirmed else "impulse only"
    return f"Pump/Dump: {ctx.impulse or 'NONE'} · {state} · {ctx.impulse_atr:.2f} ATR"
