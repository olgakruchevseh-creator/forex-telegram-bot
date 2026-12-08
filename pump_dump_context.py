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

def analyze_symbol(symbol, by_tf, desired_side=0):
    if not getattr(cfg,"PUMP_DUMP_CONTEXT_ENABLED",True): return None
    b=closed_candles((by_tf or {}).get("H1") or [],60)
    if len(b)<25:return None
    av=atr(b[:-1],14)
    if av<=0:return None
    look=max(2,int(getattr(cfg,"PUMP_DUMP_IMPULSE_BARS",3)))
    prior=b[-(look+1):-1]; last=b[-1]
    up=max(x.high for x in prior)-prior[0].open
    down=prior[0].open-min(x.low for x in prior)
    min_atr=float(getattr(cfg,"PUMP_DUMP_MIN_IMPULSE_ATR",1.35))
    if getattr(cfg,"STAGE73_PUMP_DUMP_EMPIRICAL_IMPULSE",True):
        # Stage73: 1.35 ATR of open-to-extreme excursion over 3 H1 is the
        # pair's ORDINARY 3-hour swing (replay: met on ~50% of all hours), so
        # «abnormal impulse + reclaim» fired on ~12% of hours.  The impulse now
        # has to sit in the pair's own upper tail: above the empirical quantile
        # of the same statistic over recent history (fixed floor kept).
        min_atr=max(min_atr,_empirical_threshold(b[:-1],look))
    impulse_dir=1 if up>=down and up/av>=min_atr else -1 if down/av>=min_atr else 0
    if not impulse_dir:return PumpDumpContext(True,False,reason="no_abnormal_impulse")
    extent=(up if impulse_dir>0 else down)/av
    # Exhaustion needs a liquidity extension plus a close back through the prior
    # candle body. A large candle by itself is observation only.
    prev=prior[-1]
    if impulse_dir>0:
        raid=prev.high>=max(x.high for x in prior[:-1]) if len(prior)>1 else True
        reclaim=last.close < (prev.open+prev.close)/2 and last.close<last.open
    else:
        raid=prev.low<=min(x.low for x in prior[:-1]) if len(prior)>1 else True
        reclaim=last.close > (prev.open+prev.close)/2 and last.close>last.open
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
