"""Unified internal BSL/SSL liquidity map.

Read-only SMC context shared by scanners. It never sends Telegram alerts and
never consumes another module's anti-spam state. BSL = liquidity above price
(highs); SSL = liquidity below price (lows). Pools are built only from closed
candles and classified as intact/approached/swept/reclaimed/invalidated.
"""
from __future__ import annotations
from dataclasses import dataclass, asdict
import config as cfg
from analysis import atr, closed_candles, zigzag
import levels as levels_engine

TF_MIN={"D1":1440,"H4":240,"H1":60,"M15":15,"M5":5}

@dataclass(frozen=True)
class LiquidityPool:
    side:str                 # BSL / SSL
    level:float
    source:str
    timeframe:str
    rank:int
    status:str               # intact / approached / swept / reclaimed / invalidated
    distance_atr:float
    zone_low:float|None=None
    zone_high:float|None=None
    family:str="LIQUIDITY_LEVELS"
    liquidity_scope:str="EXTERNAL"  # external stop pool; FVG is deliberately NOT a liquidity pool
    hierarchy:str="LOCAL"           # HTF / STRUCTURAL / LOCAL
    post_event:str="UNTOUCHED"      # UNTOUCHED / APPROACH / SWEEP_RECLAIM / BREAK_ACCEPTED / BREAK_RETESTED
    # Stage59: close time of the bar that created the pool ('' = unknown, e.g.
    # S/R zones). Bars opened at/after it are the pool's own history: if one of
    # them already traded through the level, the stops there are gone.
    formed_dt:str=""


def _bars(by_tf,tf):
    return closed_candles((by_tf or {}).get(tf) or [],TF_MIN[tf])


def _close_iso(bar, minutes):
    """Close time of ``bar`` as naive-UTC ISO text ('' if unparsable)."""
    from datetime import datetime, timedelta, timezone
    try:
        opened=datetime.fromisoformat(str(getattr(bar,"dt","") or "").strip().replace("Z","+00:00"))
    except (TypeError, ValueError):
        return ""
    if opened.tzinfo is not None:
        opened=opened.astimezone(timezone.utc).replace(tzinfo=None)
    from analysis import bar_close_utc  # Stage79 C75-6
    return bar_close_utc(opened,int(minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _pivots(bars,left=2,right=2):
    out=[]
    for i in range(left,len(bars)-right):
        area=bars[i-left:i+right+1]
        if bars[i].high>=max(x.high for x in area): out.append((i,bars[i].high,"high"))
        if bars[i].low<=min(x.low for x in area): out.append((i,bars[i].low,"low"))
    return out


def _raw_pools(by_tf,av):
    out=[]
    d1,h4,h1,m15=(_bars(by_tf,t) for t in ("D1","H4","H1","M15"))
    # Previous CLOSED day, not the current forming day.
    if d1:
        c=d1[-1]
        f=_close_iso(c,1440)
        out += [("BSL",c.high,"previous-day high","D1",6,f),("SSL",c.low,"previous-day low","D1",6,f)]
    if len(h4)>=10:
        try:
            swings=zigzag(h4,float(cfg.ZIGZAG_PCT.get("H4",.35)),int(cfg.ZIGZAG_MIN_BARS))[-8:]
            for s in swings:
                f=_close_iso(h4[s.index],240) if 0<=s.index<len(h4) else ""
                out.append(("BSL" if s.kind=="high" else "SSL",s.price,"Old High H4" if s.kind=="high" else "Old Low H4", "H4",4,f))
        except Exception: pass
    # Multi-timeframe EQH/EQL. All inputs are already restricted to CLOSED candles
    # by _bars(); pivot confirmation itself requires candles to the right.
    # HTF pools deliberately carry more weight than local LTF pools.
    equal_specs=(("H4",h4,5,3),("H1",h1,4,3),("M15",m15,3,4))
    for tf,bars,rank,min_gap in equal_specs:
        piv=_pivots(bars)
        tol_mult=float(getattr(cfg,f"LIQUIDITY_MAP_EQUAL_TOLERANCE_ATR_{tf}",
                               getattr(cfg,"LIQUIDITY_MAP_EQUAL_TOLERANCE_ATR",.20)))
        eq_tol=av*tol_mult
        for kind,side,name in (("high","BSL","EQH"),("low","SSL","EQL")):
            vals=[(i,p) for i,p,k in piv if k==kind]
            for a,b in zip(vals,vals[1:]):
                if b[0]-a[0]>=min_gap and abs(b[1]-a[1])<=eq_tol:
                    out.append((side,(a[1]+b[1])/2,f"{name} {tf}",tf,rank,_close_iso(bars[b[0]],TF_MIN[tf])))

    # Confirmed recent H1 pivots provide local liquidity, below EQH/EQL rank.
    h1_piv=_pivots(h1)
    for i,p,k in h1_piv[-10:]: out.append(("BSL" if k=="high" else "SSL",p,"Old High H1" if k=="high" else "Old Low H1","H1",2,_close_iso(h1[i],60)))
    return out


def _significant_sr_zones(symbol, by_tf):
    """Read significant S/R as zones and expose them to the same liquidity family.

    This is context only.  A zone touch is never a LONG/SHORT event.
    """
    try:
        zones, _, _, _, _ = levels_engine.build_pair_zones(symbol, by_tf)
    except Exception:
        return []
    min_strength=float(getattr(cfg,"LIQUIDITY_LEVELS_MIN_STRENGTH",68))
    out=[]
    for z in zones:
        if float(getattr(z,"strength",0)) < min_strength:
            continue
        tfs=list(getattr(z,"tfs",[]) or [])
        tf=next((x for x in ("W1","D1","H4","H1","M15","M5") if x in tfs), tfs[0] if tfs else "H1")
        rank=5 if tf in ("W1","D1") else 4 if tf=="H4" else 3
        side="BSL" if z.kind=="resistance" else "SSL"
        source="Resistance zone" if z.kind=="resistance" else "Support zone"
        out.append((side,float(z.mid),source,tf,rank,float(z.low),float(z.high),""))
    return out


def build_map(symbol,by_tf):
    if not getattr(cfg, "LIQUIDITY_MAP_ENABLED", True):
        return []
    h1=_bars(by_tf,"H1"); m15=_bars(by_tf,"M15")
    ref=m15[-1] if m15 else (h1[-1] if h1 else None)
    if ref is None:return []
    av=atr(h1,14) if len(h1)>=15 else (atr(m15,14) if len(m15)>=15 else 0)
    if not av:return []
    tol=av*float(getattr(cfg,"LIQUIDITY_MAP_MERGE_ATR",.16))
    approach=av*float(getattr(cfg,"LIQUIDITY_MAP_APPROACH_ATR",.35))
    raw0=[(*x[:5], None, None, x[5] if len(x)>5 else "") for x in _raw_pools(by_tf,av)]
    raw=sorted(raw0+_significant_sr_zones(symbol,by_tf),key=lambda x:x[4],reverse=True)
    unique=[]
    for x in raw:
        # De-duplicate only the same semantic source here. Cross-source overlap is
        # intentionally retained for explainability, but every item belongs to the
        # same LIQUIDITY_LEVELS family and must never be counted as another vote.
        if not any(y[0]==x[0] and y[2]==x[2] and abs(y[1]-x[1])<=tol for y in unique):
            unique.append(x)
    recent=m15[-int(getattr(cfg,"LIQUIDITY_MAP_STATUS_LOOKBACK_M15",16)):] if m15 else []
    pools=[]
    for side,level,source,tf,rank,zone_low,zone_high,formed_dt in unique:
        status="intact"
        # A wick through + close back is a sweep/reclaim. A close through is invalidation.
        if recent:
            upper=zone_high if zone_high is not None else level
            lower=zone_low if zone_low is not None else level
            if side=="BSL":
                if any(c.close>upper+tol for c in recent): status="invalidated"
                elif any(c.high>upper and c.close<upper for c in recent): status="reclaimed"
                elif any(c.high>upper for c in recent): status="swept"
            else:
                if any(c.close<lower-tol for c in recent): status="invalidated"
                elif any(c.low<lower and c.close>lower for c in recent): status="reclaimed"
                elif any(c.low<lower for c in recent): status="swept"
        dist=abs(ref.close-level)/av
        if status=="intact" and abs(ref.close-level)<=approach: status="approached"
        hierarchy="HTF" if tf in ("W1","D1","H4") or source.startswith("previous-day") else ("STRUCTURAL" if rank>=3 else "LOCAL")
        post_event=("SWEEP_RECLAIM" if status=="reclaimed" else "BREAK_ACCEPTED" if status=="invalidated" else "APPROACH" if status=="approached" else "UNTOUCHED")
        # A confirmed close through the pool is acceptance, not a sweep/reversal.
        # If price later retests the broken level from the far side and holds, mark it separately.
        if post_event=="BREAK_ACCEPTED" and recent:
            upper=zone_high if zone_high is not None else level; lower=zone_low if zone_low is not None else level
            if side=="BSL":
                broke=next((i for i,c in enumerate(recent) if c.close>upper+tol),None)
                if broke is not None and any(c.low<=upper+approach and c.close>upper for c in recent[broke+1:]): post_event="BREAK_RETESTED"
            else:
                broke=next((i for i,c in enumerate(recent) if c.close<lower-tol),None)
                if broke is not None and any(c.high>=lower-approach and c.close<lower for c in recent[broke+1:]): post_event="BREAK_RETESTED"
        pools.append(LiquidityPool(side,level,source,tf,rank,status,dist,zone_low,zone_high,"LIQUIDITY_LEVELS","EXTERNAL",hierarchy,post_event,formed_dt))
    return pools


def nearest(symbol,by_tf,side,include_invalid=False):
    pools=build_map(symbol,by_tf)
    valid=[p for p in pools if p.side==side and (include_invalid or p.status!="invalidated")]
    if getattr(cfg,"STAGE59_LIQUIDITY_NEAREST_DIRECTIONAL",True):
        # Stage59: BSL is liquidity ABOVE price, SSL BELOW.  distance_atr is an
        # absolute distance, so an old high already left below price (its break
        # older than the 16-M15 status window) was returned as «nearest BSL» in
        # 16% of scans; IRL/ERL then skipped the real BSL ahead.
        h1=_bars(by_tf,"H1"); m15=_bars(by_tf,"M15")
        ref=m15[-1] if m15 else (h1[-1] if h1 else None)
        if ref is not None:
            px=float(ref.close)
            valid=[p for p in valid if (p.level>=px if side=="BSL" else p.level<=px)]
    return min(valid,key=lambda p:p.distance_atr,default=None)


def _naive_utc(text):
    from datetime import datetime, timezone
    try:
        d=datetime.fromisoformat(str(text or "").strip().replace("Z","+00:00"))
    except (TypeError, ValueError):
        return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo is not None else d


def _raided_before_status_window(pool,h1,window_open,buffer):
    """Stage60: the pool was already traded through BEFORE the current status window.

    Liquidity Sweep (Stage59) accepts only the FIRST raid of a pool.  The map
    status, however, looks only at the last 16 M15, so a 2nd–nth poke of an
    already raided high/low was still «swept/reclaimed» here and reached the
    ICT route (SWEPT_RECLAIMED → READY), Silver Bullet and Echo: 42% of picks
    on the replay.  Only H1 bars that opened at/after the pool's formation and
    closed before the status window are read; pools without a formation time
    (S/R zones) keep the old behaviour.
    """
    from datetime import timedelta
    start=_naive_utc(getattr(pool,"formed_dt","") or "")
    if start is None or window_open is None:
        return False
    upper=pool.zone_high if pool.zone_high is not None else pool.level
    lower=pool.zone_low if pool.zone_low is not None else pool.level
    for bar in h1:
        opened=_naive_utc(bar.dt)
        if opened is None or opened<start:
            continue
        if opened+timedelta(minutes=60)>window_open:
            break
        if pool.side=="BSL" and bar.high>upper+buffer:
            return True
        if pool.side=="SSL" and bar.low<lower-buffer:
            return True
    return False


def swept_context(symbol,by_tf,direction):
    """For LONG seek swept/reclaimed SSL; for SHORT seek BSL."""
    side="SSL" if direction in (1,"LONG") else "BSL"
    hits=[p for p in build_map(symbol,by_tf) if p.side==side and p.status in ("swept","reclaimed")]
    if hits and getattr(cfg,"STAGE60_SWEPT_CONTEXT_FRESH_POOL_ONLY",True):
        h1=_bars(by_tf,"H1"); m15=_bars(by_tf,"M15")
        look=int(getattr(cfg,"LIQUIDITY_MAP_STATUS_LOOKBACK_M15",16))
        recent=m15[-look:] if m15 else []
        window_open=_naive_utc(recent[0].dt) if recent else None
        av=atr(h1,14) if len(h1)>=15 else 0.0
        buffer=av*float(getattr(cfg,"LIQUIDITY_MIN_SWEEP_ATR",.08))
        hits=[p for p in hits if not _raided_before_status_window(p,h1,window_open,buffer)]
    return max(hits,key=lambda p:(p.rank,-p.distance_atr),default=None)


def snapshot(symbol,by_tf):
    return [asdict(x) for x in build_map(symbol,by_tf)]
