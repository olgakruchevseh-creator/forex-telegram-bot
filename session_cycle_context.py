"""Observed session-cycle classifier for the CURRENT local trading day.

Future sessions are never filled with candles from yesterday.  This prevents a
09:00 briefing from presenting the previous American session as if it had
already happened today.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import config as cfg
from analysis import _true_range, atr, closed_candles
TZ=ZoneInfo(getattr(cfg,"LOCAL_TZ_NAME","Europe/Amsterdam"))

@dataclass(frozen=True)
class SessionPhase:
    session:str; phase:str; direction:int=0; high:float=0; low:float=0; reason:str=""; status:str="OBSERVED"; bars:int=0

def _local_dt(raw):
    """Twelve Data candles are requested in UTC. Naive stamps are UTC, not local."""
    try:
        x=datetime.fromisoformat(str(raw).replace("Z","+00:00"))
        if x.tzinfo is None:
            x = x.replace(tzinfo=timezone.utc)
        return x.astimezone(TZ)
    except Exception:
        return None

def _key(h):
    if h>=15:return "AMERICA"
    if h>=9:return "EUROPE"
    return "ASIA"

def _started(key, now):
    return now.hour >= {"ASIA":0,"EUROPE":9,"AMERICA":15}[key]

def _range_history(b, n, end):
    """Stage75 (C75-3): ranges of every earlier window of ``n`` consecutive closed H1.

    Each window's high-low is divided by the SMA14 true range known at that
    window's last bar, i.e. the same normalisation the current session gets.
    Only windows that END before the current session's first bar are used, so
    the session never ranks against itself.
    """
    if n < 2 or end < n + 14:
        return []
    tr = _true_range(b[:end])
    out = []
    run = sum(tr[:14])
    for j in range(14, end):
        if j > 14:
            run += tr[j-1] - tr[j-15]
        # window b[j-n+1 .. j]; ATR = mean(tr[j-13 .. j])
        if j - n + 1 < 1:
            continue
        a = (run - tr[j-14] + tr[j]) / 14.0 if j >= 14 else 0.0
        if a <= 0:
            continue
        w = b[j-n+1:j+1]
        out.append((max(q.high for q in w) - min(q.low for q in w)) / a)
    return out


def _percentile_of(values, x):
    if not values:
        return None
    return sum(1 for v in values if v <= x) / len(values)


def analyze_symbol(symbol,by_tf,now=None):
    now=(now or datetime.now(TZ)).astimezone(TZ)
    b=closed_candles((by_tf or {}).get("H1") or [],60)
    if len(b)<20:return []
    av=atr(b,14) or 1e-12; groups=[]
    local=[(q,_local_dt(q.dt)) for q in b[-48:]]
    for key in ("ASIA","EUROPE","AMERICA"):
        if not _started(key,now):
            groups.append(SessionPhase(key,"ЕЩЁ НЕ НАЧАЛАСЬ",status="FUTURE")); continue
        x=[q for q,d in local if d and d.date()==now.date() and _key(d.hour)==key and d<=now]
        if len(x)<2:
            groups.append(SessionPhase(key,"НЕДОСТАТОЧНО ЗАКРЫТЫХ H1",status="FORMING")); continue
        hi=max(q.high for q in x); lo=min(q.low for q in x); rng=(hi-lo)/av; net=(x[-1].close-x[0].open)/av
        eff=abs(net)/max(rng,1e-9)
        pct=None
        if getattr(cfg,"STAGE75_SESSION_RANGE_BY_AGE",True):
            # C75-3: a fixed ATR threshold ignores how many H1 the session has
            # closed: 2 bars are "narrow" by construction, 8 bars almost never.
            # Rank the session range against the pair's own earlier ranges of
            # the SAME number of consecutive closed H1 instead.
            first = next((i for i,q in enumerate(b) if q is x[0]), None)
            hist = _range_history(b, len(x), first) if first is not None else []
            if len(hist) >= int(getattr(cfg,"SESSION_CYCLE_MIN_HISTORY_WINDOWS",60)):
                pct=_percentile_of(hist, rng)
        if pct is not None:
            acc = pct <= float(getattr(cfg,"SESSION_CYCLE_ACCUM_MAX_PCT",.25))
            exp = pct >= float(getattr(cfg,"SESSION_CYCLE_EXPANSION_MIN_PCT",.50))
            bal = pct >= float(getattr(cfg,"SESSION_CYCLE_BALANCE_MIN_PCT",.40))
        else:
            acc = rng<=float(getattr(cfg,"SESSION_CYCLE_ACCUM_MAX_ATR",1.05))
            exp = rng>=float(getattr(cfg,"SESSION_CYCLE_EXPANSION_MIN_ATR",1.35))
            bal = rng>=1.15
        if acc and eff<.45: phase="НАКОПЛЕНИЕ"; d=0
        elif exp and eff>=.48: phase="НАПРАВЛЕННОЕ РАСШИРЕНИЕ"; d=1 if net>0 else -1
        elif bal and eff<.35: phase="БАЛАНС / РАСПРЕДЕЛЕНИЕ"; d=0
        else: phase="ПЕРЕХОД"; d=1 if net>.25 else -1 if net<-.25 else 0
        rank = f" · {pct*100:.0f}-й перцентиль для {len(x)} H1" if pct is not None else ""
        groups.append(SessionPhase(key,phase,d,hi,lo,f"диапазон {rng:.2f} ATR{rank} · эффективность {eff:.2f}",bars=len(x)))
    return groups

def describe(phases):
    names={"ASIA":"Азия","EUROPE":"Европа","AMERICA":"Америка"}; out=[]
    for p in phases or []:
        d=" ВВЕРХ" if p.direction>0 else " ВНИЗ" if p.direction<0 else ""
        detail=f" ({p.reason})" if p.reason else ""
        out.append(f"{names.get(p.session,p.session)}: {p.phase}{d}{detail}")
    return out
