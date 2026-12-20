"""Weekly Rhythm — shared weekly context, never a standalone LONG/SHORT strategy.

Combines time-in-week, Weekly Open/current WH-WL, H4/D1 dealing-range position,
liquidity sweep/reclaim and the existing structure/regime facts into one lifecycle.
It does not emit Telegram cards, create an evidence family or vote independently.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
from dataclasses import dataclass
import io
import statistics
import logging

log = logging.getLogger(__name__)

from chart_snapshot import freeze_by_tf
from datetime import datetime, timedelta, timezone

import config as cfg
from analysis import atr, closed_candles
import structure_context
import market_regime

_TF_MIN = {"D1":1440, "H4":240, "H1":60}

@dataclass(frozen=True)
class WeeklyRhythmContext:
    weekday: int
    day_name: str
    weekly_open: float
    weekly_high: float
    weekly_low: float
    price: float
    week_position: float
    h4_pd: str
    d1_pd: str
    phase: str
    expansion_side: int
    extreme_candidate: str
    extreme_confirmed: bool
    extreme_day: str
    rhythm_model: str
    sweep_reclaim: str
    realization: float
    target: float | None
    target_name: str
    structure_state: str
    regime: str
    confidence: int
    confidence_state: str
    conflict_penalty: int
    invalidated: bool
    baseline_range: float = 0.0
    range_ratio: float = 0.0
    range_z: float = 0.0
    weekly_trap: str = ""
    trap_quality: int = 0
    trap_side: int = 0
    acceptance_side: int = 0
    departure_bars: int = 0
    math_quality: int = 0
    # Anti-lag telemetry. Early candidate is observational only: it never sets
    # expansion_side, never votes, and never weakens strict extreme confirmation.
    early_candidate: str = ""
    early_candidate_day: str = ""
    early_departure_atr: float = 0.0
    detection_lag_hours: float = 0.0
    missed_move_pct: float = 0.0
    # Projection is downstream of confirmed weekly direction. It never participates
    # in extreme detection or direction voting, so it cannot add confirmation lag.
    projection_w1: float | None = None
    projection_w2: float | None = None
    projection_w3: float | None = None
    projection_remaining_atr: float = 0.0
    projection_depth: str = ""
    projection_window: str = ""
    projection_quality: int = 0
    family: str = "WEEKLY_CONTEXT"
    # Monday opening range is an independent weekly anchor. It is descriptive only:
    # no direction vote, no replacement for the existing Mon-Tue trap lifecycle.
    monday_high: float | None = None
    monday_low: float | None = None
    monday_mid: float | None = None
    monday_range_ratio: float = 0.0
    monday_state: str = ""
    monday_acceptance_side: int = 0
    # Independent maturity telemetry: current weekly range / robust normal range.
    maturity_state: str = ""


def _dt(value: str) -> datetime | None:
    raw=str(value or "").strip().replace("Z", "+00:00")
    try:
        d=datetime.fromisoformat(raw)
    except ValueError:
        try:d=datetime.strptime(raw.replace("T"," ")[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _pd(bars, lookback: int) -> str:
    if len(bars) < max(8, lookback//2): return "UNKNOWN"
    b=bars[-min(len(bars),lookback):]
    lo=min(x.low for x in b); hi=max(x.high for x in b); px=b[-1].close
    if hi <= lo:return "UNKNOWN"
    p=(px-lo)/(hi-lo); band=float(getattr(cfg,"WEEKLY_RHYTHM_EQ_BAND",0.08))
    if abs(p-.5)<=band:return "EQUILIBRIUM"
    return "DISCOUNT" if p<.5 else "PREMIUM"


def _mday(d: datetime) -> datetime:
    """Stage 17: Sunday-open bars belong to the new week (see market_hours.market_day)."""
    if getattr(cfg, "WEEKLY_RHYTHM_SUNDAY_OPEN_NEW_WEEK", True):
        import market_hours
        return market_hours.market_day(d)
    return d


def _opens_week(c) -> bool:
    """First bar of a market week: Sunday-evening open or Monday 00:00–04:00 UTC."""
    d=_dt(getattr(c,"dt",""))
    if not d:return False
    u=d.astimezone(timezone.utc)
    return (u.isoweekday()==7 and u.hour>=20) or (u.isoweekday()==1 and u.hour<4)


def _week_key(c):
    d=_dt(c.dt)
    if not d:return None
    iso=_mday(d).isocalendar()
    return iso.year, iso.week


def analyze_symbol(symbol: str, by_tf: dict, now_utc: datetime | None = None) -> WeeklyRhythmContext | None:
    if not getattr(cfg,"WEEKLY_RHYTHM_ENABLED",True): return None
    h4=closed_candles((by_tf or {}).get("H4") or [],240)
    h1=closed_candles((by_tf or {}).get("H1") or [],60)
    d1=closed_candles((by_tf or {}).get("D1") or [],1440)
    source=h4 if len(h4)>=8 else h1
    if len(source)<8:return None
    last_dt=_dt(source[-1].dt)
    if not last_dt:return None
    key=_week_key(source[-1]); current=[c for c in source if _week_key(c)==key]
    if not current:return None
    wo=float(current[0].open); wh=max(float(c.high) for c in current); wl=min(float(c.low) for c in current)
    px=float(current[-1].close); width=max(wh-wl,1e-12); pos=max(0.0,min(1.0,(px-wl)/width))
    iso=_mday(last_dt).isocalendar(); weekday=int(iso.weekday)
    names=("ПН","ВТ","СР","ЧТ","ПТ","СБ","ВС")

    # Previous completed week gives a stable realization yardstick and external targets.
    previous=[c for c in source if (_week_key(c) or (9999,99)) < key]
    prev_key=_week_key(previous[-1]) if previous else None
    prev_week=[c for c in previous if _week_key(c)==prev_key] if prev_key else []
    pwh=max((c.high for c in prev_week),default=None); pwl=min((c.low for c in prev_week),default=None)
    prev_range=(pwh-pwl) if pwh is not None and pwl is not None and pwh>pwl else width

    # Robust weekly range baseline. One previous week is too noisy (holiday/news weeks
    # distort realization badly), therefore use completed-week median + MAD.  This is
    # descriptive calibration only; it never creates direction.
    completed=[]
    # Stage72: the earliest week of the download is cut by the history limit
    # (H4 250 bars ≈ 8.3 weeks): its "range" is a fragment and drags the median
    # down / inflates realization.  Keep it only if its first bar opens the week.
    first_key=_week_key(source[0]) if source else None
    drop_first=bool(getattr(cfg,"STAGE72_WR_DROP_TRUNCATED_WEEK",True) and first_key and not _opens_week(source[0]))
    for wk in sorted({_week_key(c) for c in previous if _week_key(c) and not (drop_first and _week_key(c)==first_key)}, reverse=True)[:int(getattr(cfg,"WEEKLY_RHYTHM_BASELINE_WEEKS",8))]:
        wb=[c for c in previous if _week_key(c)==wk]
        if wb:
            r=max(float(c.high) for c in wb)-min(float(c.low) for c in wb)
            if r>0: completed.append(r)
    baseline_range=statistics.median(completed) if completed else prev_range
    mad=statistics.median([abs(x-baseline_range) for x in completed]) if len(completed)>=3 else 0.0
    range_ratio=width/max(baseline_range,1e-12)
    range_z=(width-baseline_range)/max(1.4826*mad,baseline_range*.12,1e-12)
    realization=min(2.0,range_ratio)

    av=atr(source[-min(40,len(source)):],14) if len(source)>=15 else width/max(1,len(current))
    reject=float(getattr(cfg,"WEEKLY_RHYTHM_RECLAIM_ATR",0.12))*max(av,1e-12)
    sweep=""
    if pwh is not None and max(c.high for c in current)>pwh and px < pwh-reject: sweep="BSL_RECLAIM"
    elif pwl is not None and min(c.low for c in current)<pwl and px > pwl+reject: sweep="SSL_RECLAIM"

    sctx=structure_context.analyze_symbol(symbol,by_tf,0)
    sside=getattr(sctx,"side",0); sstate=getattr(sctx,"state","FORMING")
    rctx=market_regime.analyze_symbol(symbol,by_tf); regime=getattr(rctx,"name","UNKNOWN")
    open_side=1 if px>wo+reject else -1 if px<wo-reject else 0

    # Direction is deliberately conservative: Weekly Open alone never confirms it.
    # Score is side-specific. This matters when a confirmed weekly extreme changes the
    # contextual side later: confidence must be recomputed for THAT side, never reused
    # from the earlier raw_side.
    h4pd=_pd(h4,int(getattr(cfg,"WEEKLY_RHYTHM_H4_PD_LOOKBACK",30)))
    d1pd=_pd(d1,int(getattr(cfg,"WEEKLY_RHYTHM_D1_PD_LOOKBACK",20)))

    def _score_side(side: int) -> tuple[int, int, int]:
        if side not in (-1,1): return 0, 0, 0
        score=0; side_penalty=0
        if sside == side and sstate in ("CONFIRMED","SHIFT_CONFIRMED"): score += 30
        elif sside and sstate in ("CONFIRMED","SHIFT_CONFIRMED") and sside != side: side_penalty += 30
        if open_side == side: score += 12
        elif open_side and open_side != side: side_penalty += 18
        favorable="DISCOUNT" if side > 0 else "PREMIUM"
        adverse="PREMIUM" if side > 0 else "DISCOUNT"
        if h4pd == favorable: score += 12
        elif h4pd == adverse: side_penalty += 8
        if d1pd == favorable: score += 16
        elif d1pd == adverse: side_penalty += 12
        if regime in ("TREND","EXPANSION"): score += 10
        elif regime in ("RANGE","COMPRESSION"): side_penalty += 10
        if realization >= float(getattr(cfg,"WEEKLY_RHYTHM_OVEREXTENDED_REALIZATION",1.15)): side_penalty += 12
        return max(0,min(100,score-side_penalty+20)), score, side_penalty

    raw_side = sside if sside and sstate in ("CONFIRMED","SHIFT_CONFIRMED") else open_side
    confidence, score, penalty = _score_side(raw_side)
    min_conf=int(getattr(cfg,"WEEKLY_RHYTHM_DIRECTION_MIN_CONFIDENCE",68))
    invalidated=bool(raw_side and ((sside and open_side and sside != open_side and penalty >= 18) or confidence < int(getattr(cfg,"WEEKLY_RHYTHM_INVALIDATED_CONFIDENCE",35))))
    # A score alone is not a confirmed weekly trend: require actual HTF structure.
    structure_confirmed = bool(sside == raw_side and sstate in ("CONFIRMED", "SHIFT_CONFIRMED"))
    expansion_side=raw_side if raw_side and structure_confirmed and confidence>=min_conf and not invalidated else 0
    confidence_state="ПОДТВЕРЖДЕНО" if expansion_side else ("ОТМЕНЕНО" if invalidated else "КАНДИДАТ")

    # Weekly rhythm: identify WHEN the current weekly extreme formed.  The weekday is
    # context, never a forced forecast.  Tue/Wed/Thu are common formation windows, but
    # confirmation still requires price delivery away from the extreme + HTF location + structure.
    candidate=""
    extreme_day=""
    rhythm_model=""
    recent_n=max(1,int(getattr(cfg,"WEEKLY_RHYTHM_EXTREME_RECENT_H4",6)))
    recent=current[-recent_n:]
    low_bar=min(current,key=lambda c: float(c.low))
    high_bar=max(current,key=lambda c: float(c.high))
    low_dt=_dt(low_bar.dt); high_dt=_dt(high_bar.dt)
    low_age=max(0,(last_dt-low_dt).total_seconds()/3600.0) if low_dt else 999
    high_age=max(0,(last_dt-high_dt).total_seconds()/3600.0) if high_dt else 999
    away_atr=float(getattr(cfg,"WEEKLY_RHYTHM_EXTREME_AWAY_ATR",0.35))*max(av,1e-12)
    low_departed=px >= wl + away_atr
    high_departed=px <= wh - away_atr
    # Distance alone can be produced by one news candle. Require persistence after the
    # extreme before it can participate in weekly-extreme confirmation.
    min_departure_bars=max(1,int(getattr(cfg,"WEEKLY_RHYTHM_EXTREME_MIN_DEPARTURE_H4",2)))
    def _bars_after(extreme_dt):
        if not extreme_dt:return 0
        return sum(1 for c in current if (_dt(c.dt) and _dt(c.dt)>extreme_dt))
    low_departure_bars=_bars_after(low_dt)
    high_departure_bars=_bars_after(high_dt)
    low_departed = low_departed and low_departure_bars >= min_departure_bars
    high_departed = high_departed and high_departure_bars >= min_departure_bars
    max_age=float(getattr(cfg,"WEEKLY_RHYTHM_EXTREME_MAX_AGE_HOURS",72))

    # Anti-lag stage: detect a plausible weekly extreme one closed H4 earlier, with a
    # smaller ATR departure. This is telemetry/context ONLY. It cannot set direction,
    # confidence to confirmed, or participate in Master Direction/KILLER voting.
    early_candidate=""; early_candidate_day=""; early_departure_atr=0.0
    early_age_limit=float(getattr(cfg,"WEEKLY_RHYTHM_EARLY_MAX_AGE_HOURS",48))
    early_away_atr=float(getattr(cfg,"WEEKLY_RHYTHM_EARLY_AWAY_ATR",0.18))
    early_min_bars=max(1,int(getattr(cfg,"WEEKLY_RHYTHM_EARLY_MIN_DEPARTURE_H4",1)))
    low_early_atr=max(0.0,(px-wl)/max(av,1e-12))
    high_early_atr=max(0.0,(wh-px)/max(av,1e-12))
    low_early=(low_age<=early_age_limit and low_departure_bars>=early_min_bars and
               low_early_atr>=early_away_atr and h4pd in ("DISCOUNT","EQUILIBRIUM"))
    high_early=(high_age<=early_age_limit and high_departure_bars>=early_min_bars and
                high_early_atr>=early_away_atr and h4pd in ("PREMIUM","EQUILIBRIUM"))
    if low_early: early_candidate="LOW"
    if high_early and (not early_candidate or high_early_atr>low_early_atr): early_candidate="HIGH"
    early_dt=low_dt if early_candidate=="LOW" else high_dt if early_candidate=="HIGH" else None
    if early_dt: early_candidate_day=names[_mday(early_dt).isocalendar().weekday-1]

    # Candidate is retained internally.  Merely printing a fresh WH/WL is not an event.
    if low_age <= max_age and low_departed: candidate="LOW"
    if high_age <= max_age and high_departed:
        if not candidate or (wh-px)>(px-wl): candidate="HIGH"

    ext_dt=low_dt if candidate=="LOW" else high_dt if candidate=="HIGH" else None
    if ext_dt:
        extreme_day=names[_mday(ext_dt).isocalendar().weekday-1]
        ed=_mday(ext_dt).isocalendar().weekday
        # Stage72: the mapping was written for 0-based weekday() (0=ПН) but `ed` is
        # ISO (1=ПН): a Monday extreme was labelled «ВТОРНИК», Wednesday «ЧЕТВЕРГ».
        if getattr(cfg,"STAGE72_WR_ISO_WEEKDAY",True): ed-=1
        if ed==1: rhythm_model="РАННИЙ_ЭКСТРЕМУМ_ВТОРНИК"
        elif ed==2: rhythm_model="РАЗВОРОТ_СЕРЕДИНЫ_НЕДЕЛИ"
        elif ed==3: rhythm_model="ПОЗДНИЙ_ЭКСТРЕМУМ_ЧЕТВЕРГ"
        elif ed==0: rhythm_model="РАННИЙ_ЭКСТРЕМУМ_ПОНЕДЕЛЬНИК"
        else: rhythm_model="НЕТИПИЧНОЕ_ОКНО"

    # Screenshot logic: an extreme can be confirmed either by an external liquidity reclaim
    # OR by a genuine departure from the weekly extreme while H4 is in the correct half of
    # its dealing range.  In both cases structural delivery in the new direction is mandatory.
    low_location=h4pd in ("DISCOUNT","EQUILIBRIUM")
    high_location=h4pd in ("PREMIUM","EQUILIBRIUM")
    low_reclaim=(sweep=="SSL_RECLAIM") or (low_departed and low_location)
    high_reclaim=(sweep=="BSL_RECLAIM") or (high_departed and high_location)
    strong_structure=sstate in ("CONFIRMED","SHIFT_CONFIRMED")
    confirmed=(candidate=="LOW" and low_reclaim and sside>0 and strong_structure) or \
              (candidate=="HIGH" and high_reclaim and sside<0 and strong_structure)

    # A confirmed weekly extreme is itself the directional rhythm.  This is context, not entry.
    if confirmed:
        extreme_side=1 if candidate=="LOW" else -1
        extreme_confidence, _, extreme_penalty = _score_side(extreme_side)
        # Never attach confidence calculated for the opposite hypothesis.
        confidence=extreme_confidence
        penalty=extreme_penalty
        if confidence >= int(getattr(cfg,"WEEKLY_RHYTHM_EXTREME_MIN_CONFIDENCE",58)):
            expansion_side=extreme_side
            confidence_state="ПОДТВЕРЖДЕНО"
            invalidated=False
        else:
            expansion_side=0
            confidence_state="КАНДИДАТ"

    # Weekly trap lifecycle around the Mon-Tue accumulation range. A wick alone is
    # never enough: require a close outside and then a closed-H4 reclaim. Two closes
    # outside mean acceptance, so the same move must not be mislabeled as a trap.
    weekly_trap=""; trap_quality=0; trap_side=0; acceptance_side=0
    mt=[c for c in current if (_dt(c.dt) and _mday(_dt(c.dt)).isocalendar().weekday in (1,2))]
    if mt and weekday>=(3 if getattr(cfg,"STAGE72_WR_ISO_WEEKDAY",True) else 2):
        mt_hi=max(float(c.high) for c in mt); mt_lo=min(float(c.low) for c in mt)
        tol=max(av,1e-12)*float(getattr(cfg,"WEEKLY_RHYTHM_TRAP_TOLERANCE_ATR",0.10))
        recent=current[-max(3,int(getattr(cfg,"WEEKLY_RHYTHM_TRAP_LOOKBACK_H4",8))):]
        up=[i for i,c in enumerate(recent[:-1]) if float(c.close)>mt_hi+tol]
        dn=[i for i,c in enumerate(recent[:-1]) if float(c.close)<mt_lo-tol]
        last=recent[-1]
        def run_after(indices, pred):
            if not indices:return 0
            i=indices[-1]; run=0
            for c in recent[i:]:
                if pred(c): run+=1
                else: break
            return run
        def run_before(indices, pred):
            # Stage72: closes outside BEFORE the last outside close.  Counting only
            # forward from it turned «3 closes above, then back inside» into a trap.
            if not indices:return 0
            run=0
            for c in reversed(recent[:indices[-1]+1]):
                if pred(c): run+=1
                else: break
            return run
        up_run=run_after(up,lambda c: float(c.close)>mt_hi+tol)
        dn_run=run_after(dn,lambda c: float(c.close)<mt_lo-tol)
        tolerance_atr=float(getattr(cfg,"WEEKLY_RHYTHM_TRAP_TOLERANCE_ATR",0.10))
        accepted_up=accepted_dn=False
        if getattr(cfg,"STAGE72_WR_TRAP_FULL_RUN",True):
            accepted_up=run_before(up,lambda c: float(c.close)>mt_hi+tol)>=2
            accepted_dn=run_before(dn,lambda c: float(c.close)<mt_lo-tol)>=2
        def trap_quality_from_depth(depth_atr, structure_agrees):
            # Zero at the noise boundary; smooth bounded growth thereafter.
            excess=max(0.0,float(depth_atr)-tolerance_atr)
            base=100.0*excess/(1.0+excess)
            structure_bonus=5.0 if structure_agrees and excess>0 else 0.0
            return max(0,min(100,int(round(base+structure_bonus))))
        if up and up_run<2 and accepted_up and float(last.close)<mt_hi-tol:
            pass  # accepted breakout that later failed: not a 1-close trap, no acceptance now
        elif dn and dn_run<2 and accepted_dn and float(last.close)>mt_lo+tol:
            pass
        elif up and up_run<2 and float(last.close)<mt_hi-tol:
            depth=max(float(c.high)-mt_hi for c in recent[max(0,up[-1]-1):])/max(av,1e-12)
            if depth>tolerance_atr:
                weekly_trap="ЛОВУШКА_ВЫШЕ_MON_TUE"; trap_side=-1
                trap_quality=trap_quality_from_depth(depth,sside<0)
        elif dn and dn_run<2 and float(last.close)>mt_lo+tol:
            depth=max(mt_lo-float(c.low) for c in recent[max(0,dn[-1]-1):])/max(av,1e-12)
            if depth>tolerance_atr:
                weekly_trap="ЛОВУШКА_НИЖЕ_MON_TUE"; trap_side=1
                trap_quality=trap_quality_from_depth(depth,sside>0)
        elif up_run>=2 or dn_run>=2:
            weekly_trap="ПРОБОЙ_ПРИНЯТ"; trap_quality=0
            acceptance_side=1 if up_run>=2 and up_run>=dn_run else -1

    # Monday Opening Range (MOR). Keep this separate from the Mon-Tue trap range:
    # MOR measures the first-day anchor; Mon-Tue lifecycle continues to detect traps.
    monday=[c for c in current if (_dt(c.dt) and _mday(_dt(c.dt)).isocalendar().weekday == 1)]
    monday_high=monday_low=monday_mid=None; monday_range_ratio=0.0
    monday_state="ФОРМИРУЕТСЯ" if weekday == 1 else "НЕТ_ДАННЫХ"
    monday_acceptance_side=0
    if monday:
        monday_high=max(float(c.high) for c in monday); monday_low=min(float(c.low) for c in monday)
        monday_mid=(monday_high+monday_low)/2.0
        monday_range=max(monday_high-monday_low,1e-12)
        monday_range_ratio=monday_range/max(baseline_range,1e-12)
        if weekday >= 2:
            tol=max(av,1e-12)*float(getattr(cfg,"WEEKLY_RHYTHM_MONDAY_TOLERANCE_ATR",0.10))
            post=[c for c in current if (_dt(c.dt) and _mday(_dt(c.dt)).isocalendar().weekday >= 2)]
            need=max(2,int(getattr(cfg,"WEEKLY_RHYTHM_MONDAY_ACCEPT_CLOSES",2)))
            up_run=dn_run=0
            for c in reversed(post):
                if float(c.close)>monday_high+tol: up_run+=1
                else: break
            for c in reversed(post):
                if float(c.close)<monday_low-tol: dn_run+=1
                else: break
            broke_up=any(float(c.high)>monday_high+tol for c in post)
            broke_dn=any(float(c.low)<monday_low-tol for c in post)
            if up_run>=need:
                monday_state="ПРИНЯТИЕ_ВЫШЕ"; monday_acceptance_side=1
            elif dn_run>=need:
                monday_state="ПРИНЯТИЕ_НИЖЕ"; monday_acceptance_side=-1
            elif broke_up and px < monday_high-tol:
                monday_state="ОТКЛОНЕНИЕ_ВЫШЕ"
            elif broke_dn and px > monday_low+tol:
                monday_state="ОТКЛОНЕНИЕ_НИЖЕ"
            elif px>monday_high+tol:
                monday_state="ТЕСТ_ВЫШЕ"
            elif px<monday_low-tol:
                monday_state="ТЕСТ_НИЖЕ"
            else:
                monday_state="ВНУТРИ_ДИАПАЗОНА"

    # Maturity is scale-only telemetry. Robust median+MAD remains the primary range
    # model; these labels make exhaustion/remaining-space explicit without direction.
    mature=float(getattr(cfg,"WEEKLY_RHYTHM_MATURE_REALIZATION",0.90))
    over=float(getattr(cfg,"WEEKLY_RHYTHM_OVEREXTENDED_REALIZATION",1.15))
    if range_ratio < 0.45: maturity_state="РАННЯЯ"
    elif range_ratio < mature: maturity_state="РАЗВИВАЕТСЯ"
    elif range_ratio < over: maturity_state="ЗРЕЛАЯ"
    else: maturity_state="ПЕРЕРАСТЯНУТА"

    # Trap/acceptance are contextual consistency checks, not votes. A confirmed trap
    # against the proposed weekly side prevents a false confirmation; accepted breakout
    # in the opposite direction does the same. Matching context is intentionally not
    # rewarded, avoiding double-counting liquidity/structure evidence.
    context_conflict = (trap_side and expansion_side and trap_side != expansion_side) or \
                       (acceptance_side and expansion_side and acceptance_side != expansion_side) or \
                       (monday_acceptance_side and expansion_side and monday_acceptance_side != expansion_side)
    if context_conflict:
        penalty += int(getattr(cfg,"WEEKLY_RHYTHM_TRAP_CONFLICT_PENALTY",18))
        confidence=max(0, confidence-int(getattr(cfg,"WEEKLY_RHYTHM_TRAP_CONFLICT_PENALTY",18)))
        if confidence < min_conf:
            expansion_side=0; confidence_state="КАНДИДАТ"; confirmed=False

    # Mathematical health is explicit: history depth + robust baseline + ATR + HTF
    # location. Low math quality cannot silently masquerade as high confidence.
    math_quality=0
    # ATR is a scale input, not evidence of mathematical completeness.
    math_quality += 45 if len(completed)>=6 else 28 if len(completed)>=3 else 10
    math_quality += 25 if h4pd!="UNKNOWN" else 0
    math_quality += 25 if d1pd!="UNKNOWN" else 0
    math_quality += 5 if len(current)>=4 else 0
    math_quality=max(0,min(100,math_quality))
    if len(completed)<6 or h4pd=="UNKNOWN" or d1pd=="UNKNOWN":
        confidence=min(confidence, int(getattr(cfg,"WEEKLY_RHYTHM_LOW_MATH_CONFIDENCE_CAP",57)))
    if math_quality < int(getattr(cfg,"WEEKLY_RHYTHM_MIN_MATH_QUALITY",65)):
        confidence=min(confidence, int(getattr(cfg,"WEEKLY_RHYTHM_LOW_MATH_CONFIDENCE_CAP",57)))
        if expansion_side and confidence < min_conf:
            expansion_side=0; confidence_state="КАНДИДАТ"

    if weekday<=1 and realization < float(getattr(cfg,"WEEKLY_RHYTHM_EXPANSION_REALIZATION",0.55)):
        phase="НАЧАЛО_НЕДЕЛИ"
    elif confirmed:
        phase="ЭКСТРЕМУМ_ПОДТВЕРЖДЁН"
    elif candidate:
        phase="ЭКСТРЕМУМ_КАНДИДАТ"
    elif expansion_side and (realization>=float(getattr(cfg,"WEEKLY_RHYTHM_EXPANSION_REALIZATION",0.55)) or regime in ("TREND","EXPANSION")):
        phase="НЕДЕЛЬНАЯ_ЭКСПАНСИЯ"
    else:
        phase="ПОИСК_ЭКСТРЕМУМА"
    if realization>=float(getattr(cfg,"WEEKLY_RHYTHM_MATURE_REALIZATION",0.90)) and phase=="НЕДЕЛЬНАЯ_ЭКСПАНСИЯ":
        phase="ДВИЖЕНИЕ_РЕАЛИЗОВАНО"
    if weekday==(5 if getattr(cfg,"STAGE72_WR_ISO_WEEKDAY",True) else 4) and expansion_side and realization>=float(getattr(cfg,"WEEKLY_RHYTHM_FRIDAY_MATURE_REALIZATION",0.70)):
        phase="ПЯТНИЦА_ПОДВЕДЕНИЕ_ИТОГА"

    target=None; target_name=""
    if expansion_side>0:
        candidates=[x for x in (pwh,wh) if x is not None and x>px]
        if candidates: target=min(candidates); target_name="PWH/WH"
    elif expansion_side<0:
        candidates=[x for x in (pwl,wl) if x is not None and x<px]
        if candidates: target=max(candidates); target_name="PWL/WL"

    # Weekly Projection Engine. This runs AFTER direction/extreme confirmation and is
    # descriptive only. Robust weekly range supplies scale; ATR supplies local pace;
    # structure/regime affect quality, not direction. Nearby external liquidity may
    # snap a statistical target to a real market level without double-counting modules.
    projection_w1=projection_w2=projection_w3=None
    projection_remaining_atr=0.0; projection_depth=""; projection_window=""; projection_quality=0
    if expansion_side in (-1,1) and baseline_range>0 and math_quality>=int(getattr(cfg,"WEEKLY_RHYTHM_PROJECTION_MIN_MATH_QUALITY",65)):
        origin=wl if expansion_side>0 else wh
        sign=1.0 if expansion_side>0 else -1.0
        ratios=(float(getattr(cfg,"WEEKLY_RHYTHM_W1_RANGE",0.55)),
                float(getattr(cfg,"WEEKLY_RHYTHM_W2_RANGE",0.85)),
                float(getattr(cfg,"WEEKLY_RHYTHM_W3_RANGE",1.15)))
        raw=[origin+sign*baseline_range*r for r in ratios]
        external=[v for v in ((pwh,) if expansion_side>0 else (pwl,)) if v is not None and sign*(float(v)-origin)>0]
        snap=float(getattr(cfg,"WEEKLY_RHYTHM_PROJECTION_SNAP_RANGE",0.12))*baseline_range
        def _snap(v):
            near=[float(x) for x in external if abs(float(x)-v)<=snap]
            return min(near,key=lambda x:abs(x-v)) if near else v
        vals=[_snap(v) for v in raw]
        # Preserve monotonic W1 < W2 < W3 (or inverse for SHORT) after liquidity snapping.
        if sign>0:
            vals[1]=max(vals[1],vals[0]); vals[2]=max(vals[2],vals[1])
        else:
            vals[1]=min(vals[1],vals[0]); vals[2]=min(vals[2],vals[1])
        projection_w1,projection_w2,projection_w3=vals
        projection_remaining_atr=max(0.0,sign*(projection_w2-px)/max(av,1e-12))
        projection_depth="МАЛАЯ" if projection_remaining_atr<0.45 else "СРЕДНЯЯ" if projection_remaining_atr<1.0 else "ГЛУБОКАЯ"
        bars_needed=projection_remaining_atr/max(float(getattr(cfg,"WEEKLY_RHYTHM_PROJECTION_ATR_PER_H4",0.28)),0.05)
        days=max(0.0,bars_needed*4.0/24.0)
        if days<=0.7: projection_window="БЛИЖАЙШИЕ 4–16 Ч"
        elif days<=1.6: projection_window="СЛЕДУЮЩИЕ 1–2 ДНЯ"
        else: projection_window="ДО КОНЦА НЕДЕЛИ"
        projection_quality=min(100,max(0,int(round(0.55*math_quality+0.35*confidence+(10 if regime in ("TREND","EXPANSION") else 0)))))

    return WeeklyRhythmContext(weekday,names[weekday-1],wo,wh,wl,px,pos,
        h4pd, d1pd,
        phase,expansion_side,candidate,bool(confirmed),extreme_day,rhythm_model,sweep,realization,target,target_name,sstate,regime,
        confidence,confidence_state,penalty,invalidated,baseline_range,range_ratio,range_z,weekly_trap,trap_quality,trap_side,acceptance_side,(low_departure_bars if candidate=="LOW" else high_departure_bars if candidate=="HIGH" else (low_departure_bars if early_candidate=="LOW" else high_departure_bars if early_candidate=="HIGH" else 0)),math_quality,
        early_candidate,early_candidate_day,(low_early_atr if early_candidate=="LOW" else high_early_atr if early_candidate=="HIGH" else 0.0),
        ((last_dt-(low_dt if (candidate or early_candidate)=="LOW" else high_dt)).total_seconds()/3600.0 if (candidate or early_candidate) and (low_dt if (candidate or early_candidate)=="LOW" else high_dt) else 0.0),
        (min(100.0,100.0*((px-wl) if (candidate or early_candidate)=="LOW" else (wh-px))/max(width,1e-12)) if (candidate or early_candidate) else 0.0),
        projection_w1,projection_w2,projection_w3,projection_remaining_atr,projection_depth,projection_window,projection_quality,
        "WEEKLY_CONTEXT",monday_high,monday_low,monday_mid,monday_range_ratio,monday_state,monday_acceptance_side,maturity_state)


def alignment(ctx: WeeklyRhythmContext | None, side: int) -> int:
    """Context agreement only. Callers decide how to use it; it is not a vote."""
    if not ctx or side not in (-1,1) or not ctx.expansion_side:return 0
    return 1 if ctx.expansion_side==side else -1


def describe(ctx: WeeklyRhythmContext | None) -> str:
    if not ctx:return "Ритм недели: данных недостаточно"
    direction="LONG" if ctx.expansion_side>0 else "SHORT" if ctx.expansion_side<0 else "НЕЙТРАЛЬНО"
    ext=(f" · экстремум {ctx.extreme_candidate}" + (" подтверждён" if ctx.extreme_confirmed else " кандидат")) if ctx.extreme_candidate else ""
    sweep=f" · {ctx.sweep_reclaim}" if ctx.sweep_reclaim else ""
    target=f" · цель {ctx.target:.5f}" if ctx.target is not None else ""
    return (f"Ритм недели {ctx.day_name}: {ctx.phase} · {direction} · WO {ctx.weekly_open:.5f} · "
            f"WH/WL {ctx.weekly_high:.5f}/{ctx.weekly_low:.5f} · позиция {ctx.week_position*100:.0f}% · "
            f"H4 {ctx.h4_pd} · D1 {ctx.d1_pd} · реализация {ctx.realization*100:.0f}% · математика {ctx.math_quality}/100 · уверенность {ctx.confidence}/100 ({ctx.confidence_state}){ext}{sweep}{target}")


_PENDING_CARDS: dict[str, tuple[dict, dict]] = {}

def _delivery_path() -> Path:
    root=os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "weekly_rhythm_delivery.json"

def _load_delivery() -> dict:
    try:
        data=json.loads(_delivery_path().read_text(encoding="utf-8"))
        return data if isinstance(data,dict) else {}
    except Exception:
        return {}

def _save_delivery(data: dict) -> None:
    try:
        path=_delivery_path(); path.parent.mkdir(parents=True,exist_ok=True)
        tmp=path.with_suffix(".tmp"); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8"); tmp.replace(path)
    except Exception:
        log.exception("Не удалось сохранить состояние Ритма недели")

def _confirmed_side(ctx: WeeklyRhythmContext) -> int:
    return int(ctx.expansion_side or 0)

def _event_kind(ctx: WeeklyRhythmContext, previous_side: int = 0) -> str:
    """Стабильное событие. Отмена использует последнее подтверждённое направление."""
    if ctx.invalidated and previous_side:
        return f"СЦЕНАРИЙ_ОТМЕНЁН:{previous_side}"
    if ctx.extreme_confirmed and ctx.expansion_side:
        return f"ЭКСТРЕМУМ_ПОДТВЕРЖДЁН:{ctx.extreme_candidate}:{ctx.expansion_side}"
    # Early candidates stay visible in briefing context, never as stand-alone alerts.
    if ctx.phase == "НЕДЕЛЬНАЯ_ЭКСПАНСИЯ" and ctx.expansion_side:
        return f"НЕДЕЛЬНАЯ_ЭКСПАНСИЯ:{ctx.expansion_side}"
    if ctx.phase == "ДВИЖЕНИЕ_РЕАЛИЗОВАНО" and ctx.expansion_side:
        return f"ДВИЖЕНИЕ_РЕАЛИЗОВАНО:{ctx.expansion_side}"
    return ""

def _event_key(symbol: str, kind: str, week: str = "") -> str:
    """Scope notifications to the actual ISO week, not the previous week's state."""
    return f"{week}:{symbol}:{kind}" if week else f"{symbol}:{kind}"


def _market_week(by_tf: dict) -> str:
    """ISO week of the latest available *closed* H4/H1, never wall-clock week."""
    for tf, minutes in (("H4", 240), ("H1", 60)):
        bars = closed_candles((by_tf or {}).get(tf) or [], minutes)
        if bars:
            date = _dt(getattr(bars[-1], "dt", ""))
            if date:
                wk = _mday(date).isocalendar()
                return f"{wk.year}-W{wk.week:02d}"
    return ""

def _significant(ctx: WeeklyRhythmContext) -> bool:
    """Совместимость тестов: без предыдущего подтверждения отмена остаётся тихой."""
    return bool(_event_kind(ctx, 0))

def format_alert(symbol: str, ctx: WeeklyRhythmContext, previous_side: int = 0) -> str:
    display_side=ctx.expansion_side or (previous_side if ctx.invalidated else 0)
    side="ЛОНГ" if display_side>0 else "ШОРТ" if display_side<0 else "НАПРАВЛЕНИЕ НЕ ПОДТВЕРЖДЕНО"
    phase="СЦЕНАРИЙ ОТМЕНЁН" if ctx.invalidated and previous_side else ctx.phase
    return "\n".join([
        "📅 РИТМ НЕДЕЛИ — КОНТЕКСТ", "━━━━━━━━━━━━━━━━━━",
        f"Пара: {symbol}", f"Фаза: {phase}", f"Направление: {side}",
        f"Модель недели: {ctx.rhythm_model or 'формируется'}", f"День экстремума: {ctx.extreme_day or 'ещё не подтверждён'}",
        f"Уверенность контекста: {ctx.confidence}/100 · {ctx.confidence_state}",
        f"Weekly Open: {ctx.weekly_open:.5f}", f"WH / WL: {ctx.weekly_high:.5f} / {ctx.weekly_low:.5f}",
        f"Положение в недельном диапазоне: {ctx.week_position*100:.0f}%", f"H4: {ctx.h4_pd} · D1: {ctx.d1_pd}",
        f"Снятие ликвидности/возврат: {ctx.sweep_reclaim or 'нет подтверждения'}",
        f"Структура: {ctx.structure_state} · Режим: {ctx.regime}", f"Реализация недельного движения: {ctx.realization*100:.0f}%",
        f"Нормальный недельный диапазон (median): {ctx.baseline_range:.5f} · текущий {ctx.range_ratio*100:.0f}% · robust z {ctx.range_z:+.2f}",
        f"Зрелость недельного диапазона: {ctx.maturity_state or 'нет данных'}",
        *(([f"Monday Range H/L/M: {ctx.monday_high:.5f} / {ctx.monday_low:.5f} / {ctx.monday_mid:.5f}",
             f"Monday Range: {ctx.monday_range_ratio*100:.0f}% нормальной недели · состояние: {ctx.monday_state}"] if ctx.monday_high is not None else [])),
        f"Недельная ловушка: {ctx.weekly_trap or 'не подтверждена'}" + (f" · качество {ctx.trap_quality}/100" if ctx.weekly_trap else ""),
        f"Устойчивость ухода от экстремума: {ctx.departure_bars} закрытых H4",
        f"Раннее обнаружение: {ctx.early_candidate or 'нет'}" + (f" · {ctx.early_departure_atr:.2f} ATR · задержка {ctx.detection_lag_hours:.1f} ч · уже пройдено {ctx.missed_move_pct:.0f}% диапазона" if ctx.early_candidate else ""),
        *(([f"Проекция недели: W1 {ctx.projection_w1:.5f} · W2 {ctx.projection_w2:.5f} · W3 {ctx.projection_w3:.5f}",
             f"Остаточный потенциал до W2: {ctx.projection_remaining_atr:.2f} ATR · глубина: {ctx.projection_depth}",
             f"Вероятное окно развития: {ctx.projection_window} · качество проекции {ctx.projection_quality}/100"] if ctx.projection_w2 is not None else [])),
        f"Математическая полнота: {ctx.math_quality}/100 · штраф за конфликты: {ctx.conflict_penalty}", "Факт: это недельный контекст и вероятностная проекция, а не самостоятельный сигнал на вход.",
        *(["Отмена ранее подтверждённого направления: сценарий потерял условия подтверждения; "+
            f"структура {ctx.structure_state}, оценка {ctx.confidence}/100, штраф {ctx.conflict_penalty}."]
          if ctx.invalidated and previous_side else []),
        *(["⚠️ РАННИЙ КАНДИДАТ — НЕ ВХОД. Финальное H4/структурное подтверждение ещё не получено."]
          if getattr(ctx,"early_candidate","") and not ctx.extreme_candidate and not (ctx.invalidated and previous_side) else []),
    ])

def process_market(market: dict, strength: dict | None = None) -> list[str]:
    state=_load_delivery(); delivered=set(state.get("delivered") or []); last=state.get("last_event") or {}; confirmed=state.get("confirmed_side") or {}
    confirmed_week = state.get("confirmed_week") or {}
    out=[]
    for symbol, by_tf in (market or {}).items():
        week = _market_week(by_tf)
        if not week:
            continue  # never deduplicate against a guessed wall-clock week
        ctx=analyze_symbol(symbol,by_tf)
        if not ctx: continue
        # Legacy unscoped confirmed_side cannot authorize an invalidation in a new week.
        previous=int(confirmed.get(symbol,0) or 0) if confirmed_week.get(symbol)==week else 0
        kind=_event_kind(ctx,previous)
        if not kind: continue
        key=_event_key(symbol,kind,week)
        if last.get(symbol)==f"{week}:{kind}" or key in delivered: continue
        text=format_alert(symbol,ctx,previous)
        _PENDING_CARDS[text]=({"symbol":symbol,"ctx":ctx,"kind":kind,"previous_side":previous,"week":week},freeze_by_tf(by_tf))
        out.append(text)
    return out

def render_chart(event: dict, by_tf: dict) -> io.BytesIO | None:
    from PIL import Image, ImageDraw, ImageFont
    ctx=event["ctx"]; bars=closed_candles((by_tf or {}).get("H4") or [],240)[-42:]
    if len(bars)<8:return None
    import white_card
    if white_card.native_all():  # Stage120: родной белый график
        return white_card.candle_chart(event["symbol"], bars, "H4",
            lines=[{"price": ctx.weekly_open, "color": white_card.AMBER_T, "style": "solid", "label": "открытие недели"},
                   {"price": ctx.weekly_high, "color": white_card.BLUE, "label": "максимум недели"},
                   {"price": ctx.weekly_low, "color": white_card.BLUE, "label": "минимум недели"}],
            name=f"weekly_rhythm_{event['symbol'].replace('/', '')}.png")
    width,height=1200,720; left,right,top,bottom=70,1125,85,610
    vals=[v for b in bars for v in (b.low,b.high)]+[ctx.weekly_open,ctx.weekly_high,ctx.weekly_low,ctx.price]
    lo,hi=min(vals),max(vals); pad=max((hi-lo)*.08,abs(ctx.price)*.0001); lo-=pad; hi+=pad
    im=Image.new("RGB",(width,height),"#10131d"); d=ImageDraw.Draw(im,"RGBA")
    try:
        font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",22); small=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",17)
    except OSError: font=small=ImageFont.load_default()
    def x(i):return left+i/max(1,len(bars)-1)*(right-left)
    def y(p):return bottom-(p-lo)/max(1e-12,hi-lo)*(bottom-top)
    for i,b in enumerate(bars):
        xx=x(i); col="#37d67a" if b.close>=b.open else "#ff5c6c"; d.line((xx,y(b.high),xx,y(b.low)),fill=col,width=2); d.rectangle((xx-5,min(y(b.open),y(b.close)),xx+5,max(y(b.open),y(b.close))+1),fill=col)
    for price,label,col in ((ctx.weekly_open,"WO","#f4dc4b"),(ctx.weekly_high,"WH","#6db7ff"),(ctx.weekly_low,"WL","#6db7ff")):
        yy=y(price); d.line((left,yy,right,yy),fill=col,width=2); d.text((right-42,yy-22),label,fill=col,font=small)
    d.text((left,25),f"{event['symbol']} · РИТМ НЕДЕЛИ · {ctx.phase}",fill="#f1f5fb",font=font)
    d.text((left,650),f"Уверенность {ctx.confidence}/100 · {ctx.confidence_state} · закрытые H4 свечи",fill="#aeb7c6",font=small)
    out=io.BytesIO(); out.name=f"weekly_rhythm_{event['symbol'].replace('/','')}.png"; im.save(out,format="PNG",optimize=True); out.seek(0); return out

def image_for_alert(text: str):
    card=_PENDING_CARDS.get(text)
    if not card or not getattr(cfg,"WEEKLY_RHYTHM_CHART_IMAGES_ENABLED",True):return None
    return render_chart(card[0],card[1])

def mark_delivered(text: str) -> None:
    card=_PENDING_CARDS.pop(text,None)
    if not card: return
    event=card[0]; symbol=event["symbol"]; ctx=event["ctx"]; kind=event.get("kind") or _event_kind(ctx,event.get("previous_side",0))
    week=event.get("week", "")
    if not week:
        return  # never persist an unscoped notification from an older caller
    state=_load_delivery(); delivered=set(state.get("delivered") or []); delivered.add(_event_key(symbol,kind,week))
    state["delivered"]=sorted(delivered)[-500:]; state.setdefault("last_event",{})[symbol]=f"{week}:{kind}"
    if ctx.expansion_side:
        state.setdefault("confirmed_side",{})[symbol]=int(ctx.expansion_side)
        state.setdefault("confirmed_week",{})[symbol]=week
    elif ctx.invalidated and event.get("previous_side"):
        state.setdefault("confirmed_side",{}).pop(symbol,None)
        state.setdefault("confirmed_week",{}).pop(symbol,None)
    _save_delivery(state)
