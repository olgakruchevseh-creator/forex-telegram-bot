"""Passive Decision Journal / Calibration layer.

Records candidate, allowed, blocked and delivered signal decisions.  It is deliberately
read-only with respect to trading logic: failures are swallowed by callers and this
module never sends Telegram messages or changes a scanner verdict.
"""
from __future__ import annotations
import hashlib, json, logging, math, os, re
from collections import deque
from journal_tail import tail_jsonl_fields
from journal_storage import append_text
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import config as cfg
import stage29c_quality_observer as quality_observer
import market_state
import evidence_families
import numerical_parameter_registry
import pair_character_matrix
import multi_tf_currency_strength
from analysis import closed_candles, atr, bar_close_utc

log=logging.getLogger('fxbot.decision_journal')
TF_MIN={'W1':10080,'D1':1440,'H4':240,'H1':60,'M15':15,'M5':5}
FAMILY={
 'Imbalance/FVG':'imbalance','Disbalance':'imbalance','BPR':'imbalance','Fib+SMC':'confluence','Fibonacci':'levels',
 'Order Block':'supply_demand','Mitigation Block':'supply_demand','Breaker Block':'supply_demand','Levels':'levels','Daily High/Low':'levels','POC':'levels',
 'Liquidity Sweep':'liquidity','CRT':'liquidity','AMD':'liquidity','Silver Bullet':'liquidity','Inducement':'liquidity',
 'ZigZag':'structure','CISD':'structure','MSS':'structure','Quasimodo':'structure','Patterns':'pattern','Retest':'structure','Chain Entries':'structure',
 'Accumulation/Distribution':'phase','Consolidation':'phase','ATS':'reversal','Smart Money 62-26':'smc'}

def _path():
 root=os.getenv('STATE_DIR','').strip(); return (Path(root) if root else Path(__file__).resolve().parent)/'decision_journal.jsonl'
def _now(): return datetime.now(timezone.utc)
def _local(dt): return dt.astimezone(ZoneInfo(getattr(cfg,'LOCAL_TZ_NAME','Europe/Amsterdam'))).isoformat(timespec='seconds')
def _score(text, labels):
 # Only use an explicit numerical score from a labelled source-card line;
 # explanatory mentions elsewhere must not impersonate measured scores.
 for label in labels:
  m=re.search(rf"^\s*[^\w\n]*{re.escape(label)}:\s*(\d{{1,3}})(?:/100|%)?(?!\d)",text or '',re.M|re.I)
  if m and 0 <= int(m.group(1)) <= 100:
   return int(m.group(1)),label
 return None,''

def _num(text,label):
 return _score(text,[label])[0]

def _price(text, labels):
 for label in labels:
  m=re.search(rf"^\s*[^\w\n]*{label}:\s*(\d+(?:\.\d+))",text or '',re.M|re.I)
  if m:
   try:return float(m.group(1))
   except ValueError:pass
 return None

_TARGET_LINE=re.compile(r"^[ \t]*[•*\-]?[ \t]*(TR[123])(?:[ \t]*\([^\n)]*\))?(?:[ \t]*[:：=→][ \t]*|[ \t]+)(\d+(?:[.,]\d+)?)(?![\d.,])",re.I|re.M)

def _targets(text, ctx=None):
 # Match complete target lines. Never read a 'до TR3 пройден' sentence or
 # accidentally skip `TR1 (H4): 1.10250` because H4 contains a digit.
 out={}
 for n,p in _TARGET_LINE.findall(text or ''):
  try:
   price=float(p.replace(',','.'))
   if math.isfinite(price) and price>0:out[n.upper()]=price
  except ValueError:pass
 route=(ctx or {}).get('route') or {}
 if not isinstance(route,dict):route={}
 for i,item in enumerate(route.get('targets') or [],start=1):
  if not isinstance(item,dict): continue
  name=str(item.get('name') or f'TR{i}').upper()
  if name in ('TR1','TR2','TR3'):
   try:
    price=float(item.get('price'))
    if math.isfinite(price) and price>0:
     if (ctx or {}).get('route_authoritative'):out[name]=price
     else:out.setdefault(name,price)
   except (TypeError,ValueError):pass
 return out

def navigator_route_snapshot(text):
 """Exact targets printed in the matched Navigator companion, for SENT replay.

 The Navigator final route can differ from a module's original route due to
 Next Pivot. Do not calculate an unrelated fresh route in telemetry.
 """
 values=_targets(text)
 if not values:return {}
 route={'targets':[{'name':name,'price':values[name]} for name in ('TR1','TR2','TR3') if name in values]}
 for label,key in (('Путь от старта до TR1 пройден','tr1_progress'),('Общий маршрут до TR\\d пройден','progress')):
  # Stage48: the overall line names the LAST target («до TR3»); a literal TR1 never matched.
  pat=re.escape(label) if '\\d' not in label else label
  m=re.search(rf"^{pat}:\s*(\d+(?:\.\d+)?)%",text or '',re.M|re.I)
  if m:route[key]=float(m.group(1))
 return route

def _tf(text):
 # Prefer the instrument's *event* timeframe over incidental HTF context.
 for pattern in (
  r'^\s*[^\w\n]*Таймфрейм(?:\s+(?:паттерна|сигнала|события|подтверждения|импульса|формирования))?\s*:\s*(W1|D1|H4|H1|M15|M5)\b',
  r'^\s*[^\w\n]*(?:Рабочий TF|TF сигнала|TF паттерна|TF)\s*:\s*(W1|D1|H4|H1|M15|M5)\b(?!\s*/)',
  r'^\s*(?:[🕯📊]\s*)?Подтверждение (?:пробоя|реакции)\s*:\s*закрытая\s+(W1|D1|H4|H1|M15|M5)\b',
  r'^\s*Структура (W1|D1|H4|H1|M15|M5)\s*:',
 ):
  m=re.search(pattern,text or '',re.I|re.M)
  if m:return m.group(1).upper()
 # If there is no declared TF, an incidental D1/H4 background is NOT an
 # observed event timeframe. Mark unknown instead of fabricating a category.
 return ''

def _confirmation_tf(text):
 # Decision close is NOT necessarily the event TF (M15 pattern + H1 close).
 if re.search(r'(?im)^\s*[^\w\n]*(?:Подтверждено|Подтверждение|На закрытии|Закрытие|Подтверждающее закрытие)[^\n]{0,55}\bH1\b', text or ''):
  return 'H1'
 return ''

def _session(local_dt):
 h=local_dt.hour
 if 0 <= h < 8: return 'ASIA'
 if 8 <= h < 14: return 'EUROPE'
 if 14 <= h < 22: return 'US'
 return 'OFF_HOURS'
def _freshness(by_tf):
 out={}; now=_now()
 for tf,mins in TF_MIN.items():
  bars=closed_candles((by_tf or {}).get(tf) or [],mins)
  if not bars: out[tf]={'last_closed':'','age_min':None,'close':None}; continue
  raw=str(bars[-1].dt); dt=None
  try: dt=datetime.fromisoformat(raw.replace('Z','+00:00')); dt=dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
  except (ValueError,TypeError): pass
  if dt and getattr(cfg,'STAGE85_JOURNAL_AGE_FROM_CLOSE',True):
   # Stage85 (C82-2): age since the bar CLOSED (D1 vendor close 20:00 UTC), not since it opened.
   dt=bar_close_utc(dt,mins)
  out[tf]={'last_closed':raw,'age_min':round(max(0,(now-dt).total_seconds()/60),1) if dt else None,'close':bars[-1].close}
 return out
def _ltf_close_evidence(by_tf, direction):
 """Observed CLOSED lower-timeframe bars, not an invented pattern confirmation.

 A trend-bias vote is neither the identity nor the timestamp of a detector's
 M15/M5 trigger. Store actual times and bodies to make this distinction auditable.
 """
 out={}
 for tf,mins in (("M15",15),("M5",5)):
  candles=closed_candles((by_tf or {}).get(tf) or [],mins)
  if not candles:
   out[tf]={"available":False,"closed_at_utc":None,"body_aligned":None}
   continue
  last=candles[-1]
  close_utc=None
  try:
   stamp=datetime.fromisoformat(str(last.dt).replace('Z','+00:00'))
   if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
   from analysis import bar_close_utc  # Stage79 C75-6
   close_utc=bar_close_utc(stamp.astimezone(timezone.utc),mins).isoformat()
  except (TypeError,ValueError,OverflowError):pass
  try:
   op,cl=float(last.open),float(last.close)
   aligned=((cl-op)*direction>0) if all(math.isfinite(v) for v in (op,cl)) and direction else None
  except (TypeError,ValueError,OverflowError):aligned=None
  out[tf]={"available":True,"closed_at_utc":close_utc,"body_aligned":aligned}
 out['interpretation']='OBSERVED_BARS_NOT_DETECTOR_CONFIRMATION'
 return out

def _families(source_cards):
 # Use the same one-card/one-family classifier that Master employs.
 fam={}
 for card in source_cards:
  try:
   import signal_context
   name=card if card in FAMILY else signal_context.source_name(card)
  except Exception:
   name='Модуль'
  family=FAMILY.get(card) or evidence_families.primary_family(card) or FAMILY.get(name,'unclassified')
  if family=='unclassified':
   family=f'unclassified:{name}'  # unclassified cards are NOT independent proof
  fam.setdefault(family,[]).append(name)
 return {'by_family':fam,'independent_family_count':len([k for k in fam if not k.startswith('unclassified:')]),
         'unclassified_source_count':sum(len(v) for k,v in fam.items() if k.startswith('unclassified:')),
         'source_count':len(source_cards),
         'correlated_source_count':sum(max(0,len(v)-1) for v in fam.values())}

def _master_snapshot(master):
 if not isinstance(master,dict):return {}
 out={}
 for field in ('quality','confidence','senior_n','junior_n'):
  value=master.get(field)
  if isinstance(value,(int,float)) and math.isfinite(value):out[field]=value
 families=master.get('evidence_families')
 if isinstance(families,(list,tuple,set)):
  out['evidence_families']=sorted({str(item) for item in families if item})
  out['independent_family_count']=len(out['evidence_families'])
 return out

def _observed_h1(by_tf):
 # Stable decision anchor: the last H1 candle that was already closed when the
 # candidate was evaluated. Candle.dt is the H1 opening timestamp; replay uses
 # bars strictly after it, so the first post-decision H1 is not skipped.
 bars=closed_candles((by_tf or {}).get('H1') or [],60)
 if not bars:
  return {'dt':'','close':None}
 bar=bars[-1]
 try: close=float(bar.close)
 except (TypeError,ValueError): close=None
 return {'dt':str(bar.dt or ''),'close':close}

_SEEN_PATH=None
_SEEN_EVENT_IDS=set()
_SEEN_EVENT_ORDER=deque()
_MAX_SEEN_EVENT_IDS=20000

def _remember_event(eid):
 if not eid or eid in _SEEN_EVENT_IDS:
  return
 if len(_SEEN_EVENT_ORDER)>=_MAX_SEEN_EVENT_IDS:
  _SEEN_EVENT_IDS.discard(_SEEN_EVENT_ORDER.popleft())
 _SEEN_EVENT_ORDER.append(eid)
 _SEEN_EVENT_IDS.add(eid)

def _ensure_seen_ids(path):
 global _SEEN_PATH,_SEEN_EVENT_IDS,_SEEN_EVENT_ORDER
 key=str(path)
 if _SEEN_PATH==key:
  return
 _SEEN_PATH=key; _SEEN_EVENT_IDS=set(); _SEEN_EVENT_ORDER=deque()
 try:
  for record in tail_jsonl_fields(path, _MAX_SEEN_EVENT_IDS, ('event_id',)):
   try:
    _remember_event(record.get('event_id'))
   except (TypeError, ValueError):
    continue
 except Exception:
  log.exception('DECISION_JOURNAL_DEDUP_LOAD_SKIPPED')

def _stage_event_id(text, market, status, reason):
 """Compute exactly the journal's stable event identity, without telemetry.

 This precheck can skip expensive OBSERVE_ONLY snapshots for a row already
 written during an earlier minute of the *same closed H1*. The full _base()
 remains authoritative for new rows, including SENT decisions.
 """
 import signal_context
 pair = signal_context.pair_of(text)
 side = signal_context.side_of(text)
 source = signal_context.source_name(text)
 by_tf = (market or {}).get(pair) or {}
 observed = _observed_h1(by_tf)
 basis = '|'.join([pair, side, source, observed.get('dt') or '',
                   signal_context.event_fingerprint(text)])
 scenario_id = hashlib.sha256(basis.encode()).hexdigest()[:24]
 return hashlib.sha256(f'{scenario_id}|{status}|{reason}'.encode()).hexdigest()[:24]


def _already_written_stage(text, market, status, reason):
 """Conservative, fail-open dedup *before* costly journal-only analysis.

 At an hour boundary the last closed bar may change between the lightweight
 check and the full snapshot. Keep the original slow path during this window.
 """
 try:
  now = _now()
  if (now.minute == 59 and now.second >= 50) or (now.minute == 0 and now.second < 10):
   return False
  path = _path()
  _ensure_seen_ids(path)
  event_id = _stage_event_id(text, market, status, reason)
  return event_id in _SEEN_EVENT_IDS
 except Exception:
  # A diagnostics optimization must not suppress records on unexpected input.
  return False


def _last_closed_h1(by_tf):
 """Stage85 (C82-3): label of the newest CLOSED H1 (the features use closed bars)."""
 raw=(by_tf or {}).get('H1') or []
 if not raw: return None
 if not getattr(cfg,'STAGE85_JOURNAL_H1_CLOSED_LABEL',True): return str(raw[-1].dt)
 bars=closed_candles(raw,60)
 return str(bars[-1].dt) if bars else None
def _character_snapshot(pair, by_tf, strength, ctx):
 # Frozen at signal time; these diagnostics never influence the verdict.
 if not pair:
  return {}
 try:
  p=pair_character_matrix.analyze(pair, by_tf or {}, strength or {})
  if not p.get('ready'):
   return {}
  return {
   'trend_persistence':p.get('trend_persistence'),
   'mean_reversion':p.get('mean_reversion'),
   'efficiency_ratio_blend':p.get('efficiency_ratio_blend'),
   'autocorr_1':p.get('autocorr_1'),
   'return_sign_entropy':p.get('return_sign_entropy'),
   'hurst_centered':p.get('hurst_centered'),
   'character_matrix_score':p.get('character_matrix_score'),
   'trend_voice':p.get('trend_voice'),
   'reversion_voice':p.get('reversion_voice'),
   'h1_closed_at':_last_closed_h1(by_tf),
   'layer45_summary':(ctx or {}).get('mathematical_consensus_summary') or {},
   'observe_only':True,
  }
 except Exception:
  log.exception('DECISION_JOURNAL_CHARACTER_SNAPSHOT_SKIPPED pair=%s',pair)
  return {}


def _manipulation_snapshot(ctx):
 p=(ctx or {}).get('manipulation_projection') or {}
 if not isinstance(p,dict): return {}
 levels=p.get('levels') if isinstance(p.get('levels'),dict) else {}
 obs=p.get('observations') if isinstance(p.get('observations'),dict) else {}
 obs_levels=obs.get('levels') if isinstance(obs.get('levels'),dict) else {}
 return {
  'direction':p.get('direction'),'confirmation_h1':p.get('confirmation_h1'),
  'confirmation_age_h1':int(p.get('confirmation_age_h1') or 0),
  'origin_h1':p.get('origin_h1'),'origin_price':p.get('origin_price'),
  'sweep_h1':p.get('sweep_h1'),'sweep_price':p.get('sweep_price'),
  'leg_size':p.get('leg_size'),'leg_atr':p.get('leg_atr'),
  'levels':{str(k):v for k,v in levels.items()},
  'observations':{
   'closed_h1_after_confirmation':int(obs.get('closed_h1_after_confirmation') or 0),
   'primary_zone_entered':bool(obs.get('primary_zone_entered')),
   'primary_zone_completed':bool(obs.get('primary_zone_completed')),
   'extended_zone_entered':bool(obs.get('extended_zone_entered')),
   'extended_zone_completed':bool(obs.get('extended_zone_completed')),
   'levels':{
    str(k):{
     'touched':bool(v.get('touched')),'first_touch_h1':v.get('first_touch_h1'),
     'close_through':bool(v.get('close_through')),'reaction_atr':v.get('reaction_atr'),
     'reaction_leg_fraction':v.get('reaction_leg_fraction'),
     'reaction_ge_0_25_leg':bool(v.get('reaction_ge_0_25_leg')),
    } for k,v in obs_levels.items() if isinstance(v,dict)
   },
  },
  'mode':'OBSERVE_ONLY','live_effect':'NONE',
 }


def _observed_progress(ctx):
 # inspect() retains progress=0 for its live decision path when no valid
 # route exists. Do not record that placeholder as a measured 0%/100%.
 ctx=ctx or {}
 if ctx.get('progress_observed',True) is False:return None
 v=ctx.get('progress')
 try:
  measured=float(v) if v is not None else None
  return measured if measured is not None and math.isfinite(measured) and measured >= 0 else None
 except (TypeError,ValueError,OverflowError):return None

def _json_safe(value):
 # OBSERVE_ONLY rows must be strict JSON. Never serialize NaN/Inf as phantom
 # coordinates; leave the corresponding diagnostic unknown instead.
 if isinstance(value,float):
  return value if math.isfinite(value) else None
 if isinstance(value,dict):
  return {str(k):_json_safe(v) for k,v in value.items()}
 if isinstance(value,(list,tuple)):
  return [_json_safe(v) for v in value]
 return value

def _append(rec):
 try:
  p=_path(); p.parent.mkdir(parents=True,exist_ok=True)
  _ensure_seen_ids(p)
  eid=rec.get('event_id') if isinstance(rec,dict) else None
  if eid and eid in _SEEN_EVENT_IDS:
   return False
  line=json.dumps(_json_safe(rec),ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n'
  saved=append_text(p,line,critical=str(rec.get('status'))=='SENT')
  if not saved: return False
  if eid:_remember_event(eid)
  return True
 except Exception:
  log.exception('DECISION_JOURNAL_WRITE_SKIPPED')
  return False
def _calibration_metrics(text, by_tf, direction, ctx):
 # Pure telemetry: calculations below cannot affect the caller's decision.
 route=(ctx or {}).get('route') or {}
 progress=_observed_progress(ctx)
 h1=closed_candles((by_tf or {}).get('H1') or [],60)
 av=atr(h1,int(getattr(cfg,'ATR_PERIOD',14))) if h1 else 0.0
 current=float(h1[-1].close) if h1 else None
 targets=(route or {}).get('targets') or []
 tr1=None
 if targets:
  try: tr1=float(targets[0].get('price'))
  except (TypeError,ValueError,AttributeError): tr1=None
 remaining_atr=(abs(tr1-current)/av if tr1 is not None and current is not None and av>0 else None)
 ohlc=(ctx or {}).get('ohlc') or {}
 killer=_num(text,'Killer Score')
 fam=None
 m=re.search(r'Независимые семейства:\s*(\d+)',text or '',re.I)
 if m: fam=int(m.group(1))
 return {
  'progress_pct':progress,
  'remaining_to_tr1_atr':round(remaining_atr,3) if remaining_atr is not None else None,
  'atr':round(av,8) if av else None,
  'directed_strength_gap':(ctx or {}).get('directed_gap'),
  'senior_agreement':(ctx or {}).get('senior_n'),
  'junior_agreement':(ctx or {}).get('junior_n'),
  'regime':(ctx or {}).get('regime'),
  'movement_mode':(ctx or {}).get('mode'),
  'ohlc_score':ohlc.get('score'),
  'weak_reversal':bool((ctx or {}).get('weak_reversal')),
  'killer_score':killer,
  'killer_family_count':fam,
  'pullback_depth':(ctx or {}).get('pullback_depth'),
  'pullback_atr':(ctx or {}).get('pullback_atr'),
  'pullback_retrace_pct':(ctx or {}).get('pullback_retrace'),
  'pullback_entry_risk':(ctx or {}).get('pullback_entry_risk'),
  'pullback_stop_risk':(ctx or {}).get('pullback_stop_risk'),
  'pullback_reversal_threat':(ctx or {}).get('pullback_reversal_threat'),
  # Terminal Layers 21-45 remain OBSERVE_ONLY. Persist their normalized final
  # conclusion so replay can test whether it has predictive value before any
  # future decision authority is considered.
  'mathematical_consensus':(ctx or {}).get('mathematical_consensus_summary') or {},
  'manipulation_projection':_manipulation_snapshot(ctx),
 }

def _base(text,market,strength,status,reason='',allies=None,ctx=None,master=None):
 # local import avoids a circular import at module load
 import signal_context
 pair=signal_context.pair_of(text); side=signal_context.side_of(text); source=signal_context.source_name(text)
 source_cards=list(dict.fromkeys([text]+list(allies or [])))
 sources=list(dict.fromkeys(signal_context.source_name(x) for x in source_cards)); by_tf=(market or {}).get(pair) or {}; direction=1 if side=='LONG' else -1 if side=='SHORT' else 0
 now=_now(); local_now=now.astimezone(ZoneInfo(getattr(cfg,'LOCAL_TZ_NAME','Europe/Amsterdam'))); snap={}
 ctx=dict(ctx or {})
 if pair and side in ('LONG','SHORT') and 'currency_strength_mtf' not in ctx:
  try:
   anchor=multi_tf_currency_strength.signal_h1_close(market,pair)
   ctx['currency_strength_mtf']=multi_tf_currency_strength.inspect(market,pair,side,as_of=anchor)
  except Exception:
   log.exception('MULTI_TF_STRENGTH_JOURNAL_FAILED pair=%s',pair)
   ctx['currency_strength_mtf']={'status':'НЕТ ДАННЫХ','decision_authority':False}

 # Diagnostic contract is NOT the same as an observed event timeframe.
 # Keep 'timeframe' UNKNOWN when a detector card does not declare its TF.
 try:
  from signal_contract import source_timeframe as _source_tf, event_close_utc as _source_close
  import signal_release_guard as _release
  source_id=_release.infer_source(text)
  inferred_tf=_source_tf(text, source_id) if source_id else "UNKNOWN"
  inferred_close=_source_close(text, source_id) if source_id else None
  inferred_close_utc=inferred_close.isoformat() if inferred_close is not None else None
 except Exception:
  inferred_tf='UNKNOWN'; inferred_close_utc=None
 quality,quality_label=_score(text,['Качество','Качество зоны','Качество реакции','Качество пробоя','Сходство фигуры'])
 probability,probability_label=_score(text,['Оценка сценария','Вероятность','Уверенность модели','Уверенность чертежа'])
 raw_quality = quality_observer.lookup(text, quality)
 progress=_observed_progress(ctx)
 obs=_observed_h1(by_tf)
 if pair and direction:
  try: snap=market_state.build(pair,by_tf,direction).as_dict()
  except Exception: log.exception('DECISION_JOURNAL_MARKET_STATE_SKIPPED pair=%s',pair)
 # scenario_id links the same market fact across ALLOWED/BLOCKED/MASTER/SENT,
 # while event_id remains stage-specific for replay and funnel accounting. H1 is
 # part of the identity so repeated scanner passes of the same closed candle do
 # not manufacture thousands of independent observations.
 scenario_basis='|'.join([pair,side,source,obs.get('dt') or '',signal_context.event_fingerprint(text)])
 scenario_id=hashlib.sha256(scenario_basis.encode()).hexdigest()[:24]
 event_basis=f'{scenario_id}|{status}|{reason}'
 return {'schema':2,'event_id':hashlib.sha256(event_basis.encode()).hexdigest()[:24],'scenario_id':scenario_id,
  'recorded_utc':now.isoformat(timespec='seconds'),'recorded_local':_local(now),'status':status,'reason':reason,
  'pair':pair,'side':side,'source':source,'sources':sources,'confirmation_families':_families(source_cards),
  'master_snapshot':_master_snapshot(master),
  'observed_h1_dt':obs.get('dt') or '','h1_close_price':obs.get('close'),
  'quality':quality,
  **_pattern_fields(text),
  **({'raw_quality':raw_quality} if raw_quality is not None else {}),
  'quality_label':quality_label,'probability':probability,'probability_label':probability_label,'timeframe':_tf(text),'confirmation_tf':('H1' if (ctx or {}).get('h1_release_close_utc') else _confirmation_tf(text)),'session':_session(local_now),
  'source_tf_contract':inferred_tf,'source_event_close_utc':inferred_close_utc,
  'verified_h1_close_utc':(ctx or {}).get('h1_release_close_utc'),
  'final_entry_gate':(ctx or {}).get('final_entry_gate') or {},
  'final_significance_snapshot':(ctx or {}).get('final_significance_snapshot') or {},
  'ltf_close_evidence':_ltf_close_evidence(by_tf,direction),
  'entry_timing':('late' if 'late_' in str(reason) or (progress is not None and progress > float(getattr(cfg,'SIGNAL_INITIAL_MAX_PROGRESS_PCT',35)) and (ctx or {}).get('mode') != 'PULLBACK') else 'unknown' if progress is None else 'early' if progress<=15 else 'timely'),
  'residual_potential_pct':(round(max(0.0,100.0-progress),1) if progress is not None else None),
  'confirmation_price':_price(text,['Цена подтверждения','Цена закрытия','Вход']),
  'trigger_price':_price(text,['Ключевой уровень','neckline','Уровень']), 'targets':_targets(text,ctx),
  'target_source':('navigator_snapshot' if (ctx or {}).get('route_authoritative') and _targets(text,ctx) else
                   'source_or_context' if _targets(text,ctx) else 'not_published'),
  'tf_snapshot':_freshness(by_tf),'context_gate':ctx or {},'market_state':snap,
  'character_features':(_character_snapshot(pair,by_tf,strength,ctx) if status=='SENT' and direction else {}),
  'calibration':_calibration_metrics(text,by_tf,direction,ctx) if getattr(cfg,'NUMERICAL_CALIBRATION_ENABLED',True) else {},
  **({'parameter_snapshot_ref':numerical_parameter_registry.snapshot_ref()} if getattr(cfg,'NUMERICAL_CALIBRATION_ENABLED',True) and getattr(cfg,'STAGE54_PARAMETER_SNAPSHOT_BY_ID',True) else
     {'parameter_snapshot':numerical_parameter_registry.snapshot() if getattr(cfg,'NUMERICAL_CALIBRATION_ENABLED',True) else {}}),
  'strength_snapshot':{k:strength.get(k) for k in pair.split('/') if k in (strength or {})} if pair else {}}
def _pattern_fields(text):
 """Stage108: имя фигуры и касание TR1 — для разбора гармоник по журналу."""
 m=re.search(r'(?m)^Паттерн:\s*(.+)$',text or '')
 if not m: return {}
 name=m.group(1).strip()
 return {'pattern_name':name,**({'harmonic_t1_touched':'вход поздний по Карни' in text} if name.startswith('Гармонический') else {})}
def significance_observation_context(significance):
 """Preserve final-gate provenance without changing decisions or log payload size.

 Uses only bounded scalar fields and the explicit correlated-route snapshot.
 Unknown keys (including credentials or large scanner objects) are ignored.
 """
 src=significance if isinstance(significance,dict) else {}
 keys=('eligible','reason','remaining_h1','route_atr','final_route_atr',
       'source_tf','source_age_min','median_body_atr','efficiency',
       'trade_lifecycle_status','trade_lifecycle_reason','trade_lifecycle')
 snap={key:src.get(key) for key in keys if isinstance(src.get(key),(str,int,float,bool,type(None))) and key in src}
 correlated=src.get('correlated_route_snapshot')
 if isinstance(correlated,dict):
  snap['correlated_route_snapshot']={k:v for k,v in correlated.items()
    if k in ('status','pair','detail','observed_h1_dt','observe_only')
       and isinstance(v,(str,int,float,bool,type(None)))}
  route=correlated.get('active_route')
  if isinstance(route,dict):
   allowed=('status','side','start_h1','last_h1','created_at','updated_at',
            'anchor','target','reached_count')
   snap['correlated_route_snapshot']['active_route']={k:v for k,v in route.items()
        if k in allowed and isinstance(v,(str,int,float,bool,type(None)))}
 return {'final_significance_snapshot':snap}


def record_decision(text,market,strength,status,reason='',allies=None,ctx=None):
 if not getattr(cfg,'DECISION_JOURNAL_ENABLED',True): return
 if _already_written_stage(text,market,status,reason): return
 _append(_base(text,market,strength,status,reason,allies,ctx))
def _killer_gate_observation(text, reason, market):
 # Audit-only: delivery verdicts from Master / ZigZag / significance / Telegram.
 # A failed journal append must not change the original decision.
 if '🏹🎯 KILLER' not in (text or ''): return
 try:
  import killer_audit
  killer_audit.record_delivery_gate(text,reason,market)
 except Exception:
  log.exception('KILLER_FINAL_GATE_DIAGNOSTIC_FAILED')

def _funnel(text,status,reason=''):
 # Stage49: per-module daily funnel. Unified-guard blocks are noted at the
 # guard itself; here only the later stages. Never affects a verdict.
 try:
  import module_funnel
  st=str(status or '')
  if st=='BLOCKED' and str(reason or '').startswith('unified_'): return
  stage={'BLOCKED':'BLOCKED','SENT':'SENT','MASTER_CONFIRMED':'GATES_PASSED',
         'DELIVERY_GATES_PASSED':'GATES_PASSED'}.get(st)
  if stage: module_funnel.note(text,stage,reason)
 except Exception:
  log.exception('MODULE_FUNNEL_HOOK_FAILED')

def record_sent(text,market,strength=None,allies=None,ctx=None,master=None):
 """Record delivery while preserving the Signal Context bundle."""
 _funnel(text,'SENT','telegram_delivered')
 if not getattr(cfg,'DECISION_JOURNAL_ENABLED',True): return
 _is_echo(text,'SENT','telegram_delivered')
 # Duplicate SENT rows were previously built in full and then discarded
 # by _append; preserve the Killer delivery-gate observation on that path.
 if _already_written_stage(text,market,'SENT','telegram_delivered'):
  _killer_gate_observation(text,'telegram_delivered',market)
  return
 rec=_base(text,market,strength or {},'SENT','telegram_delivered',allies,ctx,master)
 rec['delivery']=True
 # Stage82 (F82-5): the shortcut above is off for 20 s around each hour
 # boundary; a SENT already journaled then was rejected by _append but was
 # still appended to decision_sent_history a second time.
 try:
  _ensure_seen_ids(_path())
  if rec.get('event_id') and rec['event_id'] in _SEEN_EVENT_IDS:
   _killer_gate_observation(text,'telegram_delivered',market)
   return
 except Exception:
  log.exception('DECISION_JOURNAL_SENT_DEDUP_SKIPPED')
 _append(rec)
 # Record delivered decisions separately even when the large audit journal is
 # unavailable: this is a compact, high-priority replay history.
 try:
  sent_path=_path().with_name('decision_sent_history.jsonl')
  append_text(sent_path, json.dumps(_json_safe(rec),ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n', critical=True)
 except Exception:
  log.exception('DECISION_SENT_HISTORY_WRITE_SKIPPED')
 _killer_gate_observation(text,'telegram_delivered',market)

# Stage87: «эхо» — недоставленная карточка остаётся в pending модуля до 2 H1 и
# выдаётся каждую минуту. Первое решение по ней уже записано; повторные
# h1_not_fresh (после 16-й минуты) и event_not_current_h1 / event_too_old
# (в следующих часах) — не новые блокировки, а шум, раздувавший /h1_blocks.
# Ключ без H1: пара|сторона|источник|закрытие события (или отпечаток карточки).
_ECHO_REASONS=('unified_h1_not_fresh','unified_event_not_current_h1','unified_event_too_old')
_ECHO_KEYS=set(); _ECHO_ORDER=deque(); _ECHO_PATH=None; _ECHO_SUPPRESSED=[0]
def _echo_key_parts(pair,side,source,event_close,fingerprint=''):
 tail=str(event_close or '') or ('fp:'+str(fingerprint or ''))
 if not pair or not side or tail in ('','fp:'): return None
 return '|'.join([str(pair),str(side),str(source or ''),tail])
def _echo_key(text):
 try:
  import signal_context
  import signal_release_guard as _release
  from signal_contract import event_close_utc as _close
  sid=_release.infer_source(text)
  ev=_close(text,sid) if sid else None
  return _echo_key_parts(signal_context.pair_of(text),signal_context.side_of(text),
                         signal_context.source_name(text),ev.isoformat() if ev is not None else '',
                         signal_context.event_fingerprint(text))
 except Exception:
  return None
def _echo_remember(key):
 if not key or key in _ECHO_KEYS: return
 _ECHO_KEYS.add(key); _ECHO_ORDER.append(key)
 while len(_ECHO_ORDER)>_MAX_SEEN_EVENT_IDS:
  _ECHO_KEYS.discard(_ECHO_ORDER.popleft())
def _ensure_echo_keys(path):
 global _ECHO_PATH
 key=str(path)
 if _ECHO_PATH==key: return
 _ECHO_PATH=key; _ECHO_KEYS.clear(); _ECHO_ORDER.clear()
 try:
  # После рестарта: карточки с известным закрытием события восстанавливаются из
  # хвоста журнала (порядок — от старых к новым).
  for r in tail_jsonl_fields(path,_MAX_SEEN_EVENT_IDS,('pair','side','source','source_event_close_utc')):
   if r.get('source_event_close_utc'):
    _echo_remember(_echo_key_parts(r.get('pair'),r.get('side'),r.get('source'),r.get('source_event_close_utc')))
 except Exception:
  log.exception('DECISION_JOURNAL_ECHO_LOAD_SKIPPED')
def _is_echo(text,status,reason):
 """True — повтор уже записанной карточки с причиной «опоздала/не текущая H1».
 Любое другое решение только запоминает ключ. Fail-open: при ошибке пишем."""
 if not getattr(cfg,'STAGE87_JOURNAL_ECHO_SUPPRESS',True): return False
 try:
  _ensure_echo_keys(_path())
  key=_echo_key(text)
  if not key: return False
  if status=='BLOCKED' and str(reason or '') in _ECHO_REASONS and key in _ECHO_KEYS:
   _ECHO_SUPPRESSED[0]+=1
   return True
  _echo_remember(key)
 except Exception:
  return False
 return False
def echo_suppressed_total():
 return _ECHO_SUPPRESSED[0]

def record_stage(text,market,strength,status,allies=None,ctx=None,reason='',master=None):
 """Passive funnel marker; never participates in a trading verdict."""
 _funnel(text,status,reason)
 if not getattr(cfg,'DECISION_JOURNAL_ENABLED',True): return
 if not _is_echo(text,status,reason) and not _already_written_stage(text,market,status,reason):
  _append(_base(text,market,strength or {},status,reason,allies,ctx,master))
 _killer_gate_observation(text,f"{status}:{reason}",market)
