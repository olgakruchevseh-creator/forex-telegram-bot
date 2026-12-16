"""Historical analog context from mature Decision Journal records. No synthetic history.

Stage72: outcomes live in ``decision_replay.jsonl`` (replay_calibration writes a
row only after 8 uninterrupted closed H1 after the decision).  The decision
journal itself never carries ``mfe_atr`` — reading only the journal made the
module permanently "insufficient history" (score always 0).
"""
from dataclasses import dataclass, asdict
from contextlib import contextmanager
from contextvars import ContextVar
import math
from datetime import datetime, timedelta, timezone
import config as cfg
import decision_journal
from journal_tail import tail_jsonl_fields
@dataclass(frozen=True)
class SetupAnalog:
    available:bool=False; samples:int=0; favorable:int=0; unfavorable:int=0; effectiveness:float|None=None; alignment:int=0; reason:str=''
    family:str='SETUP_MEMORY'
    wilson_low:float|None=None; wilson_high:float|None=None; source:str=''
    def as_dict(self):return asdict(self)
_FROZEN_REPLAY = ContextVar("setup_memory_frozen_replay", default=None)

@contextmanager
def frozen_replay(snapshot):
    """Frozen journal-derived observation; never read today's journal in replay."""
    token=_FROZEN_REPLAY.set({"active":True,"snapshot":snapshot})
    try:
        yield
    finally:
        _FROZEN_REPLAY.reset(token)


_OUTCOME_CACHE={}


def _outcome_path():
    return decision_journal._path().with_name('decision_replay.jsonl')


def _outcome_rows():
    """Matured SENT outcomes, one per decision and per (pair, side, H1 anchor).

    Several cards of the same hour (Master + Killer + module) are ONE market
    outcome; counting them separately inflates n with perfectly correlated rows.
    Cached by (mtime, size): Master/Killer call this for every pair on every scan.
    """
    path=_outcome_path()
    try:
        st=path.stat()
    except OSError:
        return None
    key=(str(path),st.st_mtime_ns,st.st_size)
    if _OUTCOME_CACHE.get('key')==key:
        return _OUTCOME_CACHE['rows']
    horizon=str(getattr(cfg,'SETUP_MEMORY_HORIZON_H1','8'))
    raw=tail_jsonl_fields(path,int(getattr(cfg,'SETUP_MEMORY_OUTCOME_TAIL_ROWS',12000)),
                          ('decision_id','pair','side','status','session','regime','source',
                           'observed_h1_dt','horizons_h1','atr_source'))
    by_id={}
    for r in raw:
        if r.get('status')!='SENT':continue
        if r.get('atr_source')=='insufficient_history_fallback':continue
        h=(r.get('horizons_h1') or {}).get(horizon) or {}
        try:
            mfe=float(h.get('mfe_atr')); mae=float(h.get('mae_atr') or 0)
        except (TypeError,ValueError):
            continue
        if not (math.isfinite(mfe) and math.isfinite(mae)):continue
        did=r.get('decision_id') or f"anon:{len(by_id)}"
        by_id[did]={'pair':r.get('pair'),'side':r.get('side'),'session':r.get('session') or '',
                    'regime':r.get('regime') or '','anchor':r.get('observed_h1_dt') or '',
                    'mfe':mfe,'mae':mae,'sources':{str(r.get('source') or '')}}
    rows=[]; seen={}
    for row in by_id.values():
        if row['anchor']:
            k=(row['pair'],row['side'],row['anchor'])
            if k in seen:
                seen[k]['sources']|=row['sources']
                continue
            seen[k]=row
        rows.append(row)
    _OUTCOME_CACHE.clear(); _OUTCOME_CACHE.update({'key':key,'rows':rows})
    return rows


def _legacy_journal_rows(symbol,side,regime,session):
    path=decision_journal._path()
    if not path.exists():return None
    rows=[]
    for r in tail_jsonl_fields(path, 4000, (
            'pair', 'side', 'status', 'session', 'market_state',
            'mfe_atr', 'mae_atr', 'replay')):
        if r.get('pair')!=symbol or r.get('side')!=side or r.get('status') not in ('SENT','REPLAY'):continue
        ms=r.get('market_state') or {}; rn=((ms.get('regime') or {}).get('name') if isinstance(ms.get('regime'),dict) else '')
        if regime and rn and rn!=regime:continue
        if session and r.get('session') and r.get('session')!=session:continue
        mfe=r.get('mfe_atr'); mae=r.get('mae_atr')
        if mfe is None:
            replay=r.get('replay') or {}; mfe=replay.get('mfe_atr'); mae=replay.get('mae_atr')
        if mfe is not None:rows.append((float(mfe),float(mae or 0)))
    return rows


def _wilson(k,n,z):
    if n<=0:return 0.0,1.0
    p=k/n; den=1+z*z/n; centre=(p+z*z/(2*n))/den
    half=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/den
    return max(0.0,centre-half),min(1.0,centre+half)


def _one_per_horizon(rows):
    """Stage85 (C80-2 class): one outcome per SETUP_MEMORY_HORIZON_H1 window.

    Cards of the same pair+side decided 1–7 H1 apart share most of the 8-H1
    outcome path; the exact-anchor dedupe kept them all, so n (and the Wilson
    bound) counted one move several times.  Keep the first decision of each
    window that starts at a kept decision.  Rows without an anchor stay.
    """
    span=timedelta(hours=max(1,int(str(getattr(cfg,'SETUP_MEMORY_HORIZON_H1','8')))))
    dated=[]; out=[]
    for r in rows:
        try:
            t=datetime.fromisoformat(str(r.get('anchor') or '').replace('Z','+00:00').replace(' ','T'))
            t=t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
            dated.append((t,r))
        except ValueError:
            out.append(r)
    dated.sort(key=lambda it:it[0]); start=None
    for t,r in dated:
        if start is None or t-start>=span:
            start=t; out.append(r)
    return out


def analyze(symbol,direction,regime='',session='',min_samples=None,own_source=''):
    replay=_FROZEN_REPLAY.get()
    if replay is not None:
        raw=replay.get("snapshot")
        if isinstance(raw,dict):
            try:return SetupAnalog(**{k:v for k,v in raw.items() if k in SetupAnalog.__dataclass_fields__})
            except (TypeError,ValueError):pass
        return SetupAnalog(reason='replay_journal_snapshot_missing')
    if min_samples is None:
        min_samples=int(getattr(cfg,'SETUP_MEMORY_MIN_SAMPLES',5))
    side='LONG' if direction in (1,'LONG') else 'SHORT'
    rows=None; source=''
    try:
        if getattr(cfg,'STAGE72_SETUP_MEMORY_REPLAY_OUTCOMES',True):
            outcomes=_outcome_rows()
            if outcomes:
                picked=[o for o in outcomes
                      if o['pair']==symbol and o['side']==side
                      and not (regime and o['regime'] and o['regime']!=regime)
                      and not (session and o['session'] and o['session']!=session)]
                cluster=(_one_per_horizon if getattr(cfg,'STAGE85_SETUP_MEMORY_HORIZON_CLUSTER',True) else list)
                # Stage107: KILLER сравнивается со СВОИМИ исходами, если их уже
                # хватает; до этого — общая история пары, как раньше.
                own=(cluster([o for o in picked if any(own_source.upper() in s.upper() for s in o['sources'])])
                     if own_source and getattr(cfg,'STAGE107_SETUP_MEMORY_OWN_SOURCE',True) else [])
                own_ok=len(own)>=max(min_samples,int(getattr(cfg,'SETUP_MEMORY_OWN_MIN_SAMPLES',20)))
                picked=own if own_ok else cluster(picked)
                rows=[(o['mfe'],o['mae']) for o in picked]
                source=f'decision_replay:{own_source}' if own_ok else 'decision_replay'
        if rows is None:
            rows=_legacy_journal_rows(symbol,side,regime,session)
            source='decision_journal'
            if rows is None:return SetupAnalog(reason='journal_missing')
    except Exception:return SetupAnalog(reason='journal_read_error')
    if len(rows)<min_samples:return SetupAnalog(False,len(rows),reason='insufficient_analogs',source=source)
    fav=sum(m>=1.0 and m>=a for m,a in rows); bad=sum(a>m and a>=1.0 for m,a in rows); eff=round(fav/len(rows)*100,1)
    lo,hi=_wilson(fav,len(rows),float(getattr(cfg,'SETUP_MEMORY_WILSON_Z',1.645)))
    if getattr(cfg,'STAGE72_SETUP_MEMORY_WILSON',True):
        # Point estimate AND a one-sided 95% Wilson bound: 4/5 = 80% is not
        # evidence (bound 0.35); 5/5 or ~13/16 is.
        align=1 if eff>=65 and lo>=0.5 else -1 if eff<=35 and hi<=0.5 else 0
    else:
        align=1 if eff>=65 else -1 if eff<=35 else 0
    return SetupAnalog(True,len(rows),fav,bad,eff,align,'mature_journal_analogs',
                       wilson_low=round(lo,3),wilson_high=round(hi,3),source=source)
def score_delta(ctx):return 2 if ctx and ctx.alignment>0 else -2 if ctx and ctx.alignment<0 else 0
def describe(ctx):
    if not ctx or not ctx.available:return f'Setup Memory: недостаточно истории ({getattr(ctx,"samples",0) if ctx else 0})'
    band=(f' (95%: {ctx.wilson_low*100:.0f}–{ctx.wilson_high*100:.0f}%)'
          if getattr(ctx,'wilson_low',None) is not None and getattr(ctx,'wilson_high',None) is not None else '')
    return f'Setup Memory: похожих {ctx.samples} · историческая эффективность {ctx.effectiveness:.0f}%{band}'
