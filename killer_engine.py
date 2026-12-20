"""KILLER meta-selector: rare, high-convergence trade candidates.

KILLER is not another detector. It consumes already confirmed module events and
selects only exceptional same-side convergence. Correlated modules are grouped
into families so FVG/BPR/Imbalance or ZigZag/MSS/BOS cannot inflate the score.
"""
from __future__ import annotations
import hashlib, io, json, logging, math, os, re, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from collections import defaultdict

import config as cfg
import signal_contract
import market_regime
import ohlc_movement
import candle_context
import trading_intelligence_context
import path_quality_context
import decision_quality_context
import turtle_breakout_context
import pattern_failure_context
import correlated_context_score
import liquidity_context
import continuation_liquidity_context
import po3_fvg_context
import structure_context
import precision_entry
import market_maker_model
import inside_bar_context
import demand_supply_context
import pump_dump_context
import divergence_context
import baskerville_context
import auction_context
import multi_tf_narrative
import setup_memory
import evidence_families
import killer_audit
import killer_trap_guard
import stage27a_event_integrity as stage27a
import news as newsmod
from analysis import analyze_tf, atr, closed_candles

log = logging.getLogger("fxbot.killer")

_PENDING: dict[str, dict] = {}
# Stage39: KILLER-3/4 observation cards of the current run and their send log.
_TIER_OUT: list[str] = []
_TIER_SENT: dict[str, dict] = {}
# Stage42: delivered full KILLER cards (pair|side -> ts, family count).
_FULL_SENT: dict[str, dict] = {}
# Fresh confirmed facts survive across scan cycles so KILLER can recognize a real
# sequence (sweep -> structure -> zone reaction) instead of requiring same-tick alerts.
_FACT_MEMORY: dict[tuple[str,str,str], dict] = {}
_MEMORY_LOADED = False
_LAST_REVIEW_H1 = None
_LAST_HUNTER_SCAN_H1 = None
_TF_MIN={"D1":1440,"H4":240,"H1":60,"M15":15,"M5":5}

# Stage37: W1 (Patterns) was read as H1 and lived 4 h; it gets the D1 lifetime.
_TF_FRESH_SECONDS={"W1":36*3600,"D1":36*3600,"H4":12*3600,"H1":4*3600,"M15":90*60,"M5":30*60}

def _tf_of(t):
 m=re.search(r"(?:TF|Таймфрейм):\s*(W1|D1|H4|H1|M15|M5)\b",t or "",re.I)
 if m: return m.group(1).upper()
 # Stage36 K3: the first TF word anywhere in the card is not the event TF.
 # A ZigZag H1 card mentioning «D1» kept its fact alive 36 h instead of 4 h.
 if getattr(cfg,"STAGE36_KILLER_TF_CONTRACT",True):
  try:
   import signal_release_guard as _guard
   source=_guard.infer_source(t or "")
   if source:
    tf=signal_contract.source_timeframe(t or "",source)
    if tf in _TF_FRESH_SECONDS: return tf
  except Exception:
   log.exception("KILLER_TF_CONTRACT_FAILED")
  return "H1"
 m=re.search(r"\b(D1|H4|H1|M15|M5)\b",t or "",re.I)
 return m.group(1).upper() if m else "H1"

def _fresh_seconds(tf):
 custom=getattr(cfg,"KILLER_FAMILY_FRESHNESS_SECONDS",None)
 if isinstance(custom,dict) and tf in custom:
  try:return max(60,int(custom[tf]))
  except Exception:pass
 return _TF_FRESH_SECONDS.get(tf,4*3600)

def _state_path():
 root=os.getenv("STATE_DIR","").strip()
 return (Path(root) if root else Path(__file__).resolve().parent) / "killer_state.json"

def _ensure_memory_loaded():
 global _MEMORY_LOADED
 if _MEMORY_LOADED: return
 _MEMORY_LOADED=True
 if not getattr(cfg,"KILLER_PERSIST_MEMORY",True): return
 try:
  raw=json.loads(_state_path().read_text())
 except (FileNotFoundError, ValueError, OSError):
  return
 rows=raw.get("facts") if isinstance(raw,dict) else raw
 if not isinstance(rows,list): return
 now=time.time()
 for row in rows:
  if not isinstance(row,dict): continue
  pair,side,fam=row.get("pair"),row.get("side"),row.get("family")
  if not pair or not side or not fam: continue
  try:
   seen_at=float(row.get("seen_at") or 0)
   quality=int(row.get("quality") or 70)
  except (TypeError,ValueError,OverflowError):
   # A single malformed persisted fact must not abort recovery of valid facts.
   continue
  if not math.isfinite(seen_at) or seen_at <= 0: continue
  tf=row.get("tf") or "H1"
  if not isinstance(tf,str): continue
  if now-seen_at > _fresh_seconds(tf): continue
  fact={"text":row.get("text") or "","seen_at":seen_at,"tf":tf,"quality":quality,"fingerprint":row.get("fingerprint") or ""}
  _FACT_MEMORY[(str(pair),str(side),str(fam))]=fact
 sent=raw.get("tier_sent") if isinstance(raw,dict) else None
 if isinstance(sent,dict):
  for key,val in sent.items():
   if isinstance(val,dict) and now-float(val.get("ts") or 0) < 48*3600: _TIER_SENT[str(key)]=val
 sent=raw.get("full_sent") if isinstance(raw,dict) else None
 if isinstance(sent,dict):
  for key,val in sent.items():
   try:
    if isinstance(val,dict) and now-float(val.get("ts") or 0) < 48*3600: _FULL_SENT[str(key)]=val
   except (TypeError,ValueError): continue

def _save_memory():
 if not getattr(cfg,"KILLER_PERSIST_MEMORY",True): return
 rows=[{"pair":p,"side":s,"family":f,"text":v.get("text",""),"seen_at":v.get("seen_at",0),"tf":v.get("tf","H1"),"quality":v.get("quality",70),"fingerprint":v.get("fingerprint","")} for (p,s,f),v in _FACT_MEMORY.items()]
 try:
  dest=_state_path(); dest.parent.mkdir(parents=True,exist_ok=True)
  tmp=dest.with_suffix(".tmp")
  tmp.write_text(json.dumps({"facts":rows,"tier_sent":_TIER_SENT,"full_sent":_FULL_SENT},ensure_ascii=False))
  tmp.replace(dest)
 except OSError:
  log.exception("KILLER_MEMORY_SAVE_FAILED")

def _expire_memory(now=None):
 _ensure_memory_loaded()
 now=float(now if now is not None else time.time())
 changed=False
 for key,fact in list(_FACT_MEMORY.items()):
  if now-float(fact.get("seen_at",0)) > _fresh_seconds(fact.get("tf","H1")):
   _FACT_MEMORY.pop(key,None); changed=True
 if changed: _save_memory()

def _fact_time(t, fp, pair, side, fams, now):
 """Stage38: a fact lives from its confirmed close, not from its last sighting.
 The same pending card is re-admitted on every poll of the release window and
 each time restarted its 4-hour life. Use the card's verified close time; if it
 has none, keep the first sighting of the identical card."""
 if not getattr(cfg,"STAGE38_KILLER_EVENT_TIME_FRESHNESS",True): return now
 for fam in fams:
  old=_FACT_MEMORY.get((pair,side,fam))
  if old and old.get("fingerprint")==fp:
   try: return min(now,float(old.get("seen_at") or now))
   except (TypeError,ValueError): break
 try:
  closed=signal_contract.event_close_utc(t,signal_contract.infer_source_header(t))
  if closed is not None:
   ts=closed.timestamp()
   if math.isfinite(ts) and ts<=now: return ts
 except Exception:
  log.exception("KILLER_FACT_TIME_FAILED")
 return now

def _remember_alerts(alerts, now=None):
 """Store one freshest fact per pair/side/family; structure flip invalidates opposite setup."""
 now=float(now if now is not None else time.time()); _expire_memory(now)
 before=len(_FACT_MEMORY)
 for t in alerts:
  pair,side=_pair(t),_side(t)
  if not pair or not side: continue
  fams=_families(t)
  if not fams: continue
  tf=_tf_of(t); q=_quality(t); fp=hashlib.sha1(t.encode()).hexdigest()[:12]
  seen_at=_fact_time(t,fp,pair,side,fams,now)
  if now-seen_at > _fresh_seconds(tf): continue  # already expired by its own close time
  if "structure" in fams:
   opposite="SHORT" if side=="LONG" else "LONG"
   # A fresh opposite structural confirmation invalidates the accumulated thesis.
   for key in [k for k in _FACT_MEMORY if k[0]==pair and k[1]==opposite]: _FACT_MEMORY.pop(key,None)
  for fam in fams:
   _FACT_MEMORY[(pair,side,fam)]={"text":t,"seen_at":seen_at,"tf":tf,"quality":q,"fingerprint":fp}
 if len(_FACT_MEMORY)!=before or alerts:
  _save_memory()

def _memory_texts(pair,side,now=None):
 _ensure_memory_loaded()
 _expire_memory(now)
 facts=[v for (p,s,_f),v in _FACT_MEMORY.items() if p==pair and s==side]
 # De-duplicate a single source text that legitimately maps to more than one family.
 seen=set(); out=[]
 for f in sorted(facts,key=lambda x:x.get("seen_at",0)):
  fp=f.get("fingerprint")
  if fp in seen: continue
  seen.add(fp); out.append(f["text"])
 return out

_FAMILY_RU={"structure":"структура","liquidity":"ликвидность","imbalance":"FVG/имбаланс",
 "po3_fvg_scenario":"PO3×FVG","blocks":"OB/Breaker","levels":"уровни","smc_fib":"Fib/SMC",
 "session_setup":"сессия/CRT","reversal":"разворот","entry_location_execution":"точка входа",
 "demand_supply_pd_array":"спрос/предложение"}

def family_tally(pair, now=None):
 """Stage90 · display only: fresh KILLER families per side for one pair.

 Reads the same fact memory KILLER votes from, with the same per-TF freshness,
 but never mutates or saves it (no expiry write, no new facts). One family is
 counted once per side; the opposite side is counted separately, so the chart
 can say «ЛОНГ 3 семейства · ШОРТ 1»."""
 _ensure_memory_loaded()
 now=float(now if now is not None else time.time())
 out={"LONG":set(),"SHORT":set()}
 for (p,side,fam),fact in list(_FACT_MEMORY.items()):
  if p!=pair or side not in out: continue
  try:
   if now-float(fact.get("seen_at",0)) > _fresh_seconds(fact.get("tf","H1")): continue
  except (TypeError,ValueError): continue
  out[side].add(fam)
 longs,shorts=sorted(out["LONG"]),sorted(out["SHORT"])
 lead=("LONG" if len(longs)>len(shorts) else "SHORT" if len(shorts)>len(longs) else None)
 return {"LONG":longs,"SHORT":shorts,"long_n":len(longs),"short_n":len(shorts),"lead":lead,
         "labels":{f:_FAMILY_RU.get(f,f) for f in longs+shorts}}

def reset_memory():
 """Test/maintenance hook; clears RAM and skips reloading a leftover state file."""
 global _MEMORY_LOADED, _LAST_HUNTER_SCAN_H1
 _FACT_MEMORY.clear(); _PENDING.clear(); _TIER_OUT.clear(); _TIER_SENT.clear(); _FULL_SENT.clear(); _MEMORY_LOADED=True
 _LAST_HUNTER_SCAN_H1=None

# Stage38: the old local _FAMILIES keyword table was never read (classification
# lives in evidence_families) and listed PDH/AMD/OTE differently; removed.
_LABELS=dict(evidence_families.LABELS)
# Stage38: module of origin -> KILLER family, used only when the card title gave
# no family. Same one-source-one-family table as the unified release guard.
_SOURCE_TO_KILLER={"structure":"structure","liquidity":"liquidity","imbalance":"imbalance",
 "blocks":"blocks","levels":"levels","smc":"smc_fib","session":"session_setup","reversal":"reversal"}
_WEIGHTS={"structure":13,"liquidity":12,"imbalance":10,"po3_fvg_scenario":10,"blocks":9,"levels":9,"smc_fib":8,"session_setup":8,"reversal":7,"entry_location_execution":7,"demand_supply_pd_array":9}

def _pair(t):
 return signal_contract.pair_of(t)

def _side(t):
 return signal_contract.side_of(t)

def _quality(t):
 vals=[int(x) for x in re.findall(r"(?:Качество|Уверенность модели|Вероятность|Оценка сценария):\s*(\d{1,3})",t or "",re.I)]
 return max(vals) if vals else 70
def _families(t):
 # One source card is one family. Title beats incidental MSS/FVG/CHOCH words.
 fams=evidence_families.families_of(t)
 # Stage36 K2: a confirmed breakout of an accumulation/distribution range had
 # no family at all, so it never voted in KILLER. It is the same range-breakout
 # fact as Consolidation Zone -> Levels. (Master keeps its own vote for it.)
 if (not fams and getattr(cfg,"STAGE36_RANGE_PHASE_FAMILY",True)
     and "ВЫХОД ИЗ ФАЗЫ" in evidence_families._title_line(t)):
  return {"levels"}
 # Stage38: Levels «📌 УДЕРЖАНИЕ ПОДТВЕРЖДЕНО», «ЛОЖНЫЙ ПРОБОЙ …» and
 # «🔄 СМЕНА РОЛИ УРОВНЯ» are trade cards of the Levels module, but no title
 # word matched, so they never voted in KILLER. The module of origin decides.
 if not fams and getattr(cfg,"STAGE38_KILLER_SOURCE_FAMILY",True):
  try:
   import signal_release_guard as _guard
   source=signal_contract.infer_source_header(t)
   # Range-phase exit is owned by STAGE36_RANGE_PHASE_FAMILY (its rollback must hold).
   fam="" if source=="accumulation_distribution" else _SOURCE_TO_KILLER.get(_guard.SOURCE_FAMILIES.get(source,""),"")
   if fam: return {fam}
  except Exception:
   log.exception("KILLER_SOURCE_FAMILY_FAILED")
 return fams
def _fib_smc_components(t):
 """Families a FIB + SMC card is built on (its «SMC-подтверждение» line)."""
 if "FIB + SMC" not in evidence_families._title_line(t): return None
 m=re.search(r"SMC-подтверждение:\s*([^\n]+)",t or "",re.I)
 line=(m.group(1) if m else "").upper()
 comp=set()
 if "СНЯТИЕ ЛИКВИДНОСТИ" in line: comp.add("liquidity")
 if "ORDER BLOCK" in line: comp.add("blocks")
 return comp

def _absorb_fib_smc(families,texts):
 """Stage37: FIB + SMC needs an Order Block OR a liquidity sweep. When that
 very component is already a separate family (Liquidity Sweep / OB card or
 the Hunter's reclaimed sweep), the FIB + SMC card is the same market fact
 and must not add a second vote. Without such a card it stays Fib/SMC."""
 if "smc_fib" not in families or not getattr(cfg,"STAGE37_KILLER_FIB_SMC_DEDUP",True): return families
 donors=[t for t in texts if "smc_fib" in _families(t)]
 for t in donors:
  comp=_fib_smc_components(t)
  if comp is None or not comp or not (comp & families):
   return families  # an independent Fib/SMC source keeps the family
 out=set(families); out.discard("smc_fib")
 log.info("KILLER_FIB_SMC_ABSORBED donors=%s",len(donors))
 return out

def _views(by_tf, direction):
 out={}
 for tf,m in _TF_MIN.items():
  b=closed_candles((by_tf or {}).get(tf) or [],m)
  out[tf]=analyze_tf(tf,tf,b).bias if len(b)>=20 else 0
 return out

def _utc_open(bar):
 """Twelve Data opening timestamp; naive Forex timestamps are UTC."""
 try:
  d=datetime.fromisoformat(str(bar.dt).strip().replace("Z","+00:00"))
  return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)
 except (ValueError,TypeError,OverflowError,AttributeError):
  return None


def _h1_scan_anchors(market):
 anchors=[]
 for pair,by_tf in (market or {}).items():
  if not isinstance(pair,str) or "/" not in pair or not isinstance(by_tf,dict):continue
  h1=closed_candles(by_tf.get("H1") or [],60)
  if len(h1)<25:continue
  opened=_utc_open(h1[-1])
  if opened is not None:anchors.append((pair,opened.isoformat()))
 return tuple(sorted(anchors))


def hunter_scan_due(market):
 """True only for a new CLOSED-H1 market snapshot; does not mutate state."""
 return (bool(getattr(cfg,"KILLER_HUNTER_ENABLED",True))
         and bool(_h1_scan_anchors(market))
         and _h1_scan_anchors(market)!=_LAST_HUNTER_SCAN_H1)


def _ltf_confirmation(by_tf, direction, views=None):
 """Require both LTF feeds anchored to the new H1 and a directional LTF vote.

 A latest M15/M5 bar may close up to 15 minutes AFTER the H1 close while the
 H1 release window is still open. Older, unclosed and malformed bars never
 count. This helper never substitutes LTF for a CLOSED H1 trade decision.
 """
 h1=closed_candles((by_tf or {}).get("H1") or [],60)
 anchor=_utc_open(h1[-1]) if h1 else None
 if anchor is None:return {"fresh":False,"aligned":False,"reason":"missing_h1_timestamp"}
 h1_end=anchor+timedelta(hours=1)
 sides=views if views is not None else _views(by_tf,direction)
 latest={}
 for tf,mins in (("M15",15),("M5",5)):
  bars=closed_candles((by_tf or {}).get(tf) or [],mins)
  if len(bars)<20:return {"fresh":False,"aligned":False,"reason":f"insufficient_{tf.lower()}"}
  opened=_utc_open(bars[-1])
  if opened is None:return {"fresh":False,"aligned":False,"reason":f"invalid_{tf.lower()}_timestamp"}
  closed=opened+timedelta(minutes=mins)
  # Tolerate the next (already CLOSED) M15/M5 within the 16-minute H1 gate.
  if not (h1_end<=closed<=h1_end+timedelta(minutes=15)):
   return {"fresh":False,"aligned":False,"reason":f"{tf.lower()}_not_on_h1","h1_end":h1_end.isoformat(),"ltf_end":closed.isoformat()}
  latest[tf]=closed.isoformat()
 votes={tf:int(sides.get(tf) or 0) for tf in ("M15","M5")}
 aligned=any(v==direction for v in votes.values())
 return {"fresh":True,"aligned":aligned,"reason":"confirmed" if aligned else "ltf_direction_unconfirmed","votes":votes,"ltf_end":latest,"h1_end":h1_end.isoformat()}


def _h1_fresh(h1, now_utc=None):
 """Stage41: the last CLOSED H1 is still inside the unified release window."""
 opened=_utc_open(h1[-1]) if h1 else None
 if opened is None: return False
 now=now_utc or datetime.now(timezone.utc)
 age=(now-(opened+timedelta(hours=1))).total_seconds()
 return 0<=age<=60*int(getattr(cfg,"UNIFIED_H1_RELEASE_WINDOW_MINUTES",16))


_SOFT_RU={"score_below_threshold":"балл ниже порога полного KILLER",
          "ltf_direction_unconfirmed":"M15/M5 не подтвердили направление",
          "ltf_not_fresh":"M15/M5 ещё не обновились после закрытия H1"}


def _shadow_diagnostics(families, fam_best, by_tf, direction, strength, pair):
 """Partial OBSERVE_ONLY metrics, NOT an execution score/probability."""
 try:
  views=_views(by_tf,direction)
  senior=sum(views[t]==direction for t in ("D1","H4","H1"))
  junior=sum(views[t]==direction for t in ("M15","M5"))
  a,b=pair.split("/")
  gap=(float(strength.get(a,0))-float(strength.get(b,0)))*direction
  if not math.isfinite(gap):gap=0.0
  quality=sum(fam_best.values())/max(1,len(fam_best))
  # Deliberately excludes OHLC, traps, risk, maturity and analog adjustments.
  partial=sum(_WEIGHTS.get(f,0) for f in families)+min(14,senior*3+junior*1.5)
  partial+=max(-4,min(6,(quality-70)*.18))+max(-3,min(4,gap*18))
  return {"shadow_partial_points":max(0,min(100,int(round(partial)))),
          "shadow_complete":False,"shadow_senior":senior,"shadow_ltf_votes":junior,
          "shadow_ltf":_ltf_confirmation(by_tf,direction,views)}
 except (TypeError,ValueError,OverflowError,KeyError,ZeroDivisionError):
  return {"shadow_complete":False,"shadow_error":"unavailable"}


def _news_guard(pair, events=None, now_utc=None, before_minutes=None):
 """Hard veto for NEW KILLER entries around HIGH-impact news on either pair currency.
 Stage49: before_minutes widens the forward window to the scenario horizon."""
 if not getattr(cfg,"KILLER_NEWS_GUARD_ENABLED",True):
  return {"blocked":False}
 try: base,quote=pair.split("/")
 except ValueError: return {"blocked":False}
 now=now_utc or datetime.now(timezone.utc)
 before=int(before_minutes if before_minutes is not None else getattr(cfg,"KILLER_NEWS_BLOCK_BEFORE_MINUTES",120))
 after=int(getattr(cfg,"KILLER_NEWS_BLOCK_AFTER_MINUTES",90))
 relevant=[]
 for event in events or []:
  if str(getattr(event,"impact","")).upper() != "HIGH": continue
  if str(getattr(event,"currency","")).upper() not in (base,quote): continue
  try: minutes=(event.dt_utc-now).total_seconds()/60.0
  except Exception: continue
  if -after <= minutes <= before:
   relevant.append((abs(minutes),minutes,event))
 if not relevant: return {"blocked":False}
 _,minutes,event=min(relevant,key=lambda x:x[0])
 return {"blocked":True,"currency":event.currency,"title":getattr(event,"title","") or "HIGH-impact",
         "minutes":round(minutes,1),"event_id":getattr(event,"event_id","")}

_HTF=("W1","D1","H4","H1")
_TF_ORDER=("W1","D1","H4","H1","M15","M5")

def _junior_tf(*tfs):
 """Stage42: the lowest TF of a chain is the TF it was confirmed on."""
 known=[str(t).upper() for t in tfs if str(t or "").upper() in _TF_ORDER]
 return max(known,key=_TF_ORDER.index) if known else ""

def _structure_tf(ctx):
 """Stage42: a SHIFT_CONFIRMED structure is decided by its CISD -> MSS chain,
 which may run on M15/M5. It was labelled with the swing TF (H4) and counted
 as an H1+ family in KILLER-3/4/5."""
 base=str(getattr(ctx,"timeframe","") or "H4").upper()
 if getattr(cfg,"STAGE42_STRUCTURE_SHIFT_TF",True) and getattr(ctx,"state","")=="SHIFT_CONFIRMED":
  return _junior_tf(getattr(ctx,"cisd_timeframe",""),getattr(ctx,"mss_timeframe",""),base) or base
 return base

def _precision_tf(ctx, texts, side):
 """Stage42: OTE + CE + IOFED is located on H1, but its zone (and CE) comes
 from a module card. An M15/M5 zone card made it an H1+ family anyway."""
 base=str(getattr(ctx,"tf","") or "H1").upper()
 if not getattr(cfg,"STAGE42_PRECISION_ZONE_TF",True): return base
 zl,zh=float(getattr(ctx,"zone_low",0) or 0),float(getattr(ctx,"zone_high",0) or 0)
 if not (zl>0 and zh>zl): return base
 try:
  for t in reversed(precision_entry._same_side(texts,side)):
   if precision_entry._zone_from_texts([t])==(zl,zh):
    return _junior_tf(base,_tf_of(t)) or base
 except Exception:
  log.exception("KILLER_PRECISION_TF_FAILED")
 return base

def _ltf_votes(views, direction):
 return sum(int((views or {}).get(tf) or 0)==direction for tf in ("M15","M5"))

# Stage40: what each matched family is drawn as on the KILLER chart.
_PRICE=r"(\d+[.,]\d{2,6})"
_ZONE_RE=re.compile(r"^[^\n]*?(?:Зона|Zone|зона|Диапазон|Range|Value Area|Пул|OTE)[^:\n]*:\s*"+_PRICE+r"\s*[–—-]\s*"+_PRICE,re.M)
_LEVEL_RE=re.compile(r"^[^\n]*?(Ключевой уровень|Пробитый уровень BOS|Исходный BOS|MSS/BOS level|MSS: закрытие через|"
                     r"Уровень подтверждения CHOCH/BOS|Структурное подтверждение H1|Экстремум снятия|Sweep-экстремум|"
                     r"Снятая ликвидность|Экстремум разворота|Liquidity extreme|Опорная value-точка|POC|"
                     r"Слом структуры \(trigger\)|Противоположная граница CRT)[^:\n]*:[^\n]*?"+_PRICE,re.M)
_FAM_COLORS={"structure":"#4da3ff","liquidity":"#ffb020","imbalance":"#b06cff","po3_fvg_scenario":"#c58bff",
             "blocks":"#ff6fae","levels":"#3fd0c9","smc_fib":"#ffd84d","session_setup":"#9be564",
             "reversal":"#ff8a5c","entry_location_execution":"#7fd1ff","demand_supply_pd_array":"#ff5fd2"}
_SOURCE_SHORT={"zigzag_scanner":"ZigZag","patterns":"Паттерн","quasimodo_engine":"Quasimodo","retest_confirmation":"Ретест BOS",
               "liquidity_sweep":"Снятие ликвидности","daily_high_low":"PDH/PDL","imbalance":"FVG","bpr":"BPR",
               "disbalance":"Дисбаланс","order_block":"Order Block","breaker_block":"Breaker","chain_entries":"Chain Entry",
               "levels":"Уровень","consolidation_zone":"Консолидация","poc_profile":"POC","accumulation_distribution":"Фаза",
               "fib_smc":"Fib+SMC","fibonacci_grid":"Фибоначчи","smart_money_62_26":"SM 62-26",
               "silver_bullet_ict":"Silver Bullet","amd_power_of_three":"AMD","crt_candle_range":"CRT",
               "ats_reversal_point":"ATS"}

def _num(x):
 return float(str(x).replace(",","."))

def _card_geometry(t):
 """First zone (a–b) and first key level printed in a source card."""
 zone=level=None
 m=_ZONE_RE.search(t or "")
 if m:
  a,b=_num(m.group(1)),_num(m.group(2))
  if a>0 and b>0: zone=(min(a,b),max(a,b))
 m=_LEVEL_RE.search(t or "")
 if m:
  v=_num(m.group(2))
  if v>0: level=(m.group(1),v)
 return zone,level

def _family_marks(families, fam_tf, fam_src, side, structure_ctx, liquidity_ctx, precision_ctx, demand_supply_ctx):
 """Stage40: one legend row (+ zone/level when known) per counted family."""
 marks=[]
 for fam in sorted(families):
  tfs=sorted(set(fam_tf.get(fam) or ()),key=lambda x:("W1","D1","H4","H1","M15","M5").index(x) if x in ("W1","D1","H4","H1","M15","M5") else 9)
  row={"family":fam,"label":_LABELS.get(fam,fam),"tf":"/".join(tfs),"color":_FAM_COLORS.get(fam,"#d8dde8"),
       "source":"","zone":None,"level":None,"level_name":"","htf":bool(set(tfs)&set(_HTF))}
  cards=list(fam_src.get(fam) or [])
  if fam=="po3_fvg_scenario":
   cards=list(fam_src.get("session_setup") or [])+list(fam_src.get("imbalance") or [])
  if cards:
   srcs=[_SOURCE_SHORT.get(signal_contract.infer_source_header(t),"") for t in cards]
   row["source"]=" + ".join(dict.fromkeys(x for x in srcs if x)) or "карточка модуля"
   for t in cards:
    zone,level=_card_geometry(t)
    row["zone"]=row["zone"] or zone
    if level and not row["level"]: row["level"]=level[1]; row["level_name"]=level[0]
  elif fam=="structure" and structure_ctx is not None:
   row["source"]=f"структура {getattr(structure_ctx,'timeframe','')} · {str(getattr(structure_ctx,'sequence','') or '')[-11:]}".strip(" ·")
  elif fam=="liquidity" and liquidity_ctx is not None:
   lvl=liquidity_ctx.ssl_level if side=="LONG" else liquidity_ctx.bsl_level
   row["source"]=("SSL снята и возвращена" if side=="LONG" else "BSL снята и возвращена")+f" · {liquidity_ctx.timeframe}"
   if lvl: row["level"]=float(lvl); row["level_name"]="SSL" if side=="LONG" else "BSL"
  elif fam=="entry_location_execution" and precision_ctx is not None:
   row["source"]="OTE + CE + IOFED"
   if precision_ctx.ote_low and precision_ctx.ote_high:
    row["zone"]=(min(precision_ctx.ote_low,precision_ctx.ote_high),max(precision_ctx.ote_low,precision_ctx.ote_high))
   if precision_ctx.ce: row["level"]=float(precision_ctx.ce); row["level_name"]="CE"
  elif fam=="demand_supply_pd_array" and demand_supply_ctx is not None:
   row["source"]=f"{demand_supply_ctx.zone_type} {demand_supply_ctx.timeframe}".strip()
   if demand_supply_ctx.low and demand_supply_ctx.high:
    row["zone"]=(float(demand_supply_ctx.low),float(demand_supply_ctx.high))
  marks.append(row)
 return marks

def _stop_side_zones(marks, direction, entry):
 """Stage49: HTF zones/levels of counted families lying on the STOP side
 (above price for a SHORT, below for a LONG) — where the thesis was born."""
 out=[]
 for m in marks or []:
  if not m.get("htf"): continue
  z=m.get("zone"); lv=m.get("level")
  lo,hi=(float(z[0]),float(z[1])) if z else ((float(lv),float(lv)) if lv else (None,None))
  if lo is None or not (math.isfinite(lo) and math.isfinite(hi)) or lo<=0: continue
  near=entry if lo<=entry<=hi else (lo if direction<0 else hi)  # edge closest to price
  if (direction<0 and hi>entry) or (direction>0 and lo<entry):
   out.append({"family":m.get("family"),"low":lo,"high":hi,"near":near})
 return out

def _tier_geometry(result, direction):
 """Stage49 (AUD/USD 04.12.2026 12:00): KILLER-3 SHORT at 0.65611 printed a
 cancel level 0.65746 INSIDE its own Levels/POC zone 0.65700–0.65815, and the
 entry sat at the bottom of the sell-off, far below the zones that formed the
 thesis. A normal retest of the very zone cancelled the scenario.
 1) price farther than STAGE49_TIER_MAX_ZONE_DISTANCE_ATR from the nearest
    stop-side zone -> no card (convergence is AT the zone, not at the low);
 2) the cancel level is moved beyond the zone(s) touching the stop corridor
    (+ buffer) and TR1/risk is recomputed honestly."""
 entry=float(result.get("entry") or 0); av=float(result.get("atr") or 0)
 inv=float(result.get("invalidation") or 0); tr=list(result.get("targets") or [])
 if entry<=0 or av<=0 or not tr: return {"ok":True}
 zones=_stop_side_zones(result.get("family_marks"),direction,entry)
 info={"ok":True,"zones":len(zones)}
 if not zones: return info
 dist=min(abs(z["near"]-entry) for z in zones)/av
 info["zone_distance_atr"]=round(dist,2)
 if dist>float(getattr(cfg,"STAGE49_TIER_MAX_ZONE_DISTANCE_ATR",1.0)):
  info.update(ok=False,reason="tier_far_from_zone"); return info
 buf=float(getattr(cfg,"STAGE49_TIER_STOP_BUFFER_ATR",0.25))*av
 new_inv=inv
 for z in sorted(zones,key=lambda z:abs(z["near"]-entry)):
  if direction<0 and z["low"]<=new_inv:   new_inv=max(new_inv,z["high"]+buf)
  if direction>0 and z["high"]>=new_inv:  new_inv=min(new_inv,z["low"]-buf)
 if new_inv!=inv:
  info["invalidation_moved_from"]=inv; info["invalidation"]=new_inv
 risk=abs(entry-new_inv); rr=abs(tr[0]-entry)/max(1e-12,risk)
 info["rr_tr1"]=round(rr,2)
 if rr<float(getattr(cfg,"STAGE49_TIER_MIN_RR_TR1",0.6)):
  info.update(ok=False,reason="tier_rr_below_min")
 return info

def _tier_verdict(families, fam_tf, result, by_tf, direction, news_fwd=None):
 """Stage39: KILLER-3/4 observation tier. Only H1-and-higher facts count, and
 H1 AND H4 must both point the same way. M15/M5 inform but never decide."""
 views=result.get("tf_views") or _views(by_tf,direction)
 htf={f for f in families if set(fam_tf.get(f) or ()) & set(_HTF)}
 out={"tier":None,"tier_htf_families":sorted(htf),"tier_ltf_only_families":sorted(set(families)-htf)}
 n=len(htf)
 if n<int(getattr(cfg,"KILLER_TIER_MIN_FAMILIES",3)):
  out["tier_reason"]=f"htf_families_{n}"; return out
 if not (int(views.get("H1") or 0)==direction and int(views.get("H4") or 0)==direction):
  out["tier_reason"]="h1_h4_not_aligned"; return out
 need=int(getattr(cfg,"KILLER_TIER4_SCORE_MIN",50) if n>=4 else getattr(cfg,"KILLER_TIER3_SCORE_MIN",40))
 score=int(result.get("score") or 0)
 # Stage41: an uncounted M15/M5-only family must not lift the tier score.
 if getattr(cfg,"STAGE41_TIER_SCORE_HTF_ONLY",True):
  score=max(0,score-sum(_WEIGHTS.get(f,0) for f in set(families)-htf))
 # Stage42: «M15/M5 на решение не влияют» — their TF votes (+1.5 each) left too.
 if getattr(cfg,"STAGE42_TIER_SCORE_NO_LTF_VOTES",True):
  score=max(0,int(round(score-1.5*_ltf_votes(views,direction))))
 if score<need:
  out["tier_reason"]="tier_score_below"; out["tier_score_min"]=need; out["tier_score"]=score; return out
 # Stage49: an observation is judged on a 6H1 window. HIGH-impact news on
 # either currency inside that window (NFP 14:30 after a 12:00 card) makes
 # the TR1/cancel race a news coin-flip, not a test of the convergence.
 if news_fwd and news_fwd.get("blocked"):
  out.update(tier_reason="tier_news_in_horizon",tier_news=news_fwd,tier_score=score,tier_score_min=need); return out
 geo={"ok":True}
 if getattr(cfg,"STAGE49_TIER_GEOMETRY",True):
  try: geo=_tier_geometry(result,direction)
  except Exception:
   log.exception("KILLER_TIER_GEOMETRY_FAILED"); geo={"ok":True}
  if not geo.get("ok"):
   out.update(tier_reason=geo.get("reason"),tier_geometry=geo,tier_score=score,tier_score_min=need); return out
 full=int(getattr(cfg,"KILLER_MIN_FAMILIES",5))
 meta={k:result.get(k) for k in ("entry","atr","targets","invalidation","senior","junior",
                                  "regime","quality","ohlc","gap","tf_views","ltf_confirmation")}
 if geo.get("invalidation") is not None:
  meta["invalidation"]=geo["invalidation"]; meta["invalidation_moved_from"]=geo.get("invalidation_moved_from")
 meta["zone_distance_atr"]=geo.get("zone_distance_atr")
 out.update(tier=min(n,full),tier_reason="ok",tier_score=score,tier_score_min=need,tier_meta=meta,tier_geometry=geo)
 return out

def evaluate(pair, side, texts, market, strength, events=None, now_utc=None):
 direction=1 if side=="LONG" else -1; by_tf=market.get(pair) or {}
 news_guard=_news_guard(pair,events,now_utc)
 if news_guard.get("blocked"):
  # A news veto ends the *trade* decision, not its forensic trap observation.
  try: trap_news=killer_trap_guard.inspect(pair,side,by_tf)
  except Exception:
   log.exception("KILLER_TRAP_AUDIT_NEWS_FAILED pair=%s",pair)
   trap_news={"blocked":True,"reason":"trap_inspection_error","risk":"UNKNOWN","checks":[]}
  return {"eligible":False,"reason":"high_impact_news_veto","families":set(),"news_guard":news_guard,
          "trap_review":trap_news,"module_trace":{"full_analysis":"SKIPPED_NEWS_VETO"}}
 families=set(); fam_best={}
 fam_tf={}  # Stage39: family -> timeframes of the facts behind it
 fam_src={}  # Stage40: family -> source cards (for the chart)
 fam_origin={}  # Stage48: family -> {"card","hunter"} (journal: who supplied it)
 for t in texts:
  for f in _families(t):
   fam_origin.setdefault(f,set()).add("card")
   families.add(f); fam_best[f]=max(fam_best.get(f,0),_quality(t))
   fam_tf.setdefault(f,set()).add(_tf_of(t))
   fam_src.setdefault(f,[]).append(t)
 # Stage49: HIGH news inside the scenario horizon (tiers 6H1, full 4H1).
 news_fwd=None
 if getattr(cfg,"STAGE49_NEWS_HORIZON",True):
  news_fwd=_news_guard(pair,events,now_utc,before_minutes=int(getattr(cfg,"KILLER_TIER_NEWS_HORIZON_MINUTES",360)))
 po3_ctx=po3_fvg_context.analyze(pair,side,by_tf,texts)
 # HUNTER scans live market context even when no detector emitted a card this tick.
 # Only already-confirmed shared contexts may become a family; forming/threatened
 # observations remain score/context only and cannot manufacture convergence.
 direction=1 if side=="LONG" else -1
 structure_ctx=structure_context.analyze_symbol(pair,by_tf,direction)
 liquidity_ctx=liquidity_context.analyze_symbol(pair,by_tf,direction,texts)
 continuation_liq_ctx=continuation_liquidity_context.analyze_symbol(pair,by_tf,direction,texts)
 if structure_ctx and structure_ctx.side==direction and structure_ctx.state in ("CONFIRMED","SHIFT_CONFIRMED"):
  families.add("structure"); fam_origin.setdefault("structure",set()).add("hunter")
  fam_best["structure"]=max(fam_best.get("structure",0),82 if structure_ctx.state=="CONFIRMED" else 88)
  fam_tf.setdefault("structure",set()).add(_structure_tf(structure_ctx))
 if liquidity_ctx and liquidity_ctx.sweep_reclaimed:
  # A reclaimed directional raid is confirmed liquidity evidence. It is still
  # exactly one Liquidity family, never BSL+SSL+sweep as several votes.
  families.add("liquidity"); fam_origin.setdefault("liquidity",set()).add("hunter")
  fam_best["liquidity"]=max(fam_best.get("liquidity",0),84)
  fam_tf.setdefault("liquidity",set()).add(str(getattr(liquidity_ctx,"timeframe","") or "H1").upper())
 families=_absorb_fib_smc(families,texts)
 raw_families=set(families)
 families=po3_fvg_context.collapse_families(families,po3_ctx,"session_setup","imbalance")
 if "po3_fvg_scenario" in families:
  fam_best["po3_fvg_scenario"]=max(fam_best.get("session_setup",70),fam_best.get("imbalance",70))
  fam_tf["po3_fvg_scenario"]=fam_tf.get("session_setup",set())|fam_tf.get("imbalance",set())
 precision_ctx=precision_entry.analyze(pair,side,by_tf,texts)
 # OTE + CE + IOFED are exactly ONE correlated execution family. They can
 # contribute one family only when the whole execution chain is READY.
 if precision_ctx.ready:
  families.add("entry_location_execution"); fam_origin.setdefault("entry_location_execution",set()).add("hunter")
  fam_best["entry_location_execution"]=max(fam_best.get("entry_location_execution",0),82)
  fam_tf.setdefault("entry_location_execution",set()).add(_precision_tf(precision_ctx,texts,side))
 demand_supply_ctx=demand_supply_context.analyze_symbol(pair,by_tf,direction)
 pump_dump_ctx=pump_dump_context.analyze_symbol(pair,by_tf,direction)
 divergence_ctx=divergence_context.analyze_symbol(pair,market,direction)
 baskerville_ctx=baskerville_context.analyze_symbol(pair,market,direction)
 auction_ctx=auction_context.analyze_symbol(pair,by_tf,direction)
 candle_ctx=candle_context.analyze_symbol(pair,by_tf,direction,"H1")
 trading_ctx=trading_intelligence_context.analyze_symbol(pair,by_tf,direction,"H1")
 path_ctx=path_quality_context.analyze_symbol(pair,by_tf,direction,texts)
 decision_quality_ctx=decision_quality_context.analyze_symbol(pair,by_tf,direction)
 turtle_ctx=turtle_breakout_context.analyze_symbol(pair,by_tf,direction)
 opposite_turtle_ctx=turtle_breakout_context.analyze_symbol(pair,by_tf,-direction)
 pattern_failure_ctx=pattern_failure_context.analyze_symbol(pair,by_tf,direction)
 narrative_ctx=multi_tf_narrative.analyze_symbol(pair,by_tf,direction)
 setup_ctx=setup_memory.analyze(pair,direction,own_source='KILLER')
 # Trace actual execution of the existing analytic contexts, not merely a list
 # of installed files. Missing data are explicitly NOT treated as confirmation.
 module_trace={name:("EVALUATED" if obj is not None else "NO_RESULT") for name,obj in {
  "po3_fvg":po3_ctx,"structure":structure_ctx,"liquidity":liquidity_ctx,
  "continuation_liquidity":continuation_liq_ctx,"precision_entry":precision_ctx,
  "demand_supply":demand_supply_ctx,"pump_dump":pump_dump_ctx,
  "divergence":divergence_ctx,"baskerville":baskerville_ctx,
  "auction":auction_ctx,"candle":candle_ctx,
  "trading_intelligence":trading_ctx,"path_quality":path_ctx,
  "decision_quality":decision_quality_ctx,"turtle_breakout":turtle_ctx,
  "opposite_turtle_breakout":opposite_turtle_ctx,
  "pattern_failure":pattern_failure_ctx,"multi_tf_narrative":narrative_ctx,
  "setup_memory":setup_ctx,
 }.items()}
 # Compute the market-maker scenario BEFORE the trap matrix; otherwise its
 # risk row was always UNKNOWN (and passing mmm_ctx caused UnboundLocalError).
 mmm_ctx=market_maker_model.analyze(pair,side,by_tf,texts,liquidity_ctx,precision_ctx)
 # Trap lifecycle reuses CLOSED-H1 and existing Nison/SMC/MMM contexts. Every
 # potential signal must pass this stage before the convergence threshold.
 try:
  trap_review=killer_trap_guard.inspect(pair,side,by_tf,candle=candle_ctx,
      liquidity=liquidity_ctx,market_maker=mmm_ctx,structure=structure_ctx,
      pattern_failure=pattern_failure_ctx,continuation_liquidity=continuation_liq_ctx,
      turtle=turtle_ctx,opposite_turtle=opposite_turtle_ctx)
 except Exception:
  log.exception("KILLER_TRAP_GUARD_FAILED pair=%s side=%s",pair,side)
  return {"eligible":False,"reason":"trap_inspection_error","families":families,
          "module_trace":module_trace,"trap_review":{"blocked":True,"risk":"UNKNOWN","checks":[]}}
 if trap_review["blocked"]:
  return {"eligible":False,"reason":"trap_"+trap_review["reason"],"families":families,"trap_review":trap_review,"module_trace":module_trace}
 # Demand/Supply and overlapping OB/MB/FVG are one correlated PD-array fact.
 # Collapse BEFORE the independent-family floor so a merged PD-array cannot
 # both inflate the count and later drop below the threshold silently.
 ds_side_ok=(not getattr(cfg,"STAGE48_KILLER_DS_SAME_SIDE",True)
            or int(getattr(demand_supply_ctx,"side",direction) or 0)==direction)
 if demand_supply_ctx and demand_supply_ctx.confirmed and ds_side_ok:
  fam_origin.setdefault("demand_supply_pd_array",set()).add("hunter")
  families.add("demand_supply_pd_array"); fam_best["demand_supply_pd_array"]=max(fam_best.get("demand_supply_pd_array",0),82)
  fam_tf.setdefault("demand_supply_pd_array",set()).add(str(getattr(demand_supply_ctx,"timeframe","") or "H1").upper())
  # 1:1 collapse: PD-array replaces the overlapping origin-block family.
  # FVG/imbalance stays — it is a separate inefficiency confirmation.
  families.discard("blocks")
 try:
  fam_marks=_family_marks(families,fam_tf,fam_src,side,structure_ctx,liquidity_ctx,precision_ctx,demand_supply_ctx)
 except Exception:
  log.exception("KILLER_FAMILY_MARKS_FAILED pair=%s",pair); fam_marks=[]
 min_families=int(getattr(cfg,"KILLER_MIN_FAMILIES",5))
 floor=None
 if len(families)<min_families:
  # SHADOW is partial diagnostic evidence only. Do NOT promote 4/5 to trade,
  # use this number as a probability, or change the original rejection reason.
  shadow=_shadow_diagnostics(families,fam_best,by_tf,direction,strength or {},pair)
  floor={"eligible":False,"reason":"not_enough_independent_families","families":families,"module_trace":module_trace,"po3_fvg_context":po3_ctx,"precision_entry":precision_ctx,"demand_supply_context":demand_supply_ctx,"trap_review":trap_review,
          "setup_memory_snapshot":setup_ctx.as_dict() if setup_ctx else None,"family_marks":fam_marks,**shadow}
  # Stage38: a candidate ONE family short runs the remaining (stateless) gates
  # in shadow, so the daily journal can tell whether a lower threshold would
  # really have produced a card. The verdict stays not_enough_independent_families.
  shadow_ok=getattr(cfg,"STAGE38_KILLER_SHADOW_NEXT_GATES",True) and len(families)==min_families-1
  # Stage39: 3–4 families may become an OBSERVATION card (KILLER-3/4), never a trade.
  tier_ok=(getattr(cfg,"KILLER_TIERS_ENABLED",True)
           and len(families)>=int(getattr(cfg,"KILLER_TIER_MIN_FAMILIES",3)))
  if not (shadow_ok or tier_ok):
   return floor
 soft=[]  # gates a full KILLER needs but an observation tier does not (M15/M5 vote, 84)
 # Stage41: 5+ families that fail ONLY a full-KILLER soft gate (M15/M5 vote,
 # score 84) were silently dropped, while a weaker 3–4 got an observation card.
 tier_mode=bool(getattr(cfg,"KILLER_TIERS_ENABLED",True)
                and getattr(cfg,"STAGE41_TIER_FOR_FULL_REJECTS",True)
                and len(families)>=int(getattr(cfg,"KILLER_TIER_MIN_FAMILIES",3)))
 soft_ok=floor is not None or tier_mode
 def _out(result):
  if floor is None:
   if result.get("eligible") and not soft and getattr(cfg,"STAGE49_NEWS_HORIZON",True):
    full_news=_news_guard(pair,events,now_utc,before_minutes=int(getattr(cfg,"KILLER_FULL_NEWS_HORIZON_MINUTES",240)))
    if full_news.get("blocked"):
     return {**result,"eligible":False,"reason":"high_impact_news_in_horizon","news_guard":full_news}
   if result.get("eligible") and soft:
    # The full trade verdict stays REJECTED with its original reason.
    rejected={**result,"eligible":False,"reason":soft[0],"full_soft_gates":list(soft)}
    rejected.update(_tier_verdict(families,fam_tf,result,by_tf,direction,news_fwd))
    return rejected
   return result
  nxt=(soft[0] if soft else "eligible") if result.get("eligible") else str(result.get("reason") or "unknown")
  merged={**floor,"shadow_next_gate":nxt,"shadow_next_score":result.get("score")}
  if result.get("eligible"):
   merged.update(_tier_verdict(families,fam_tf,result,by_tf,direction,news_fwd))
  return merged
 h1=closed_candles(by_tf.get("H1") or [],60)
 if len(h1)<25:return _out({"eligible":False,"reason":"insufficient_h1","families":families,"trap_review":trap_review,"module_trace":module_trace})
 views=_views(by_tf,direction); senior=sum(views[x]==direction for x in ("D1","H4","H1")); junior=sum(views[x]==direction for x in ("H1","M15","M5"))
 ltf=_ltf_confirmation(by_tf,direction,views)
 if not ltf["fresh"]:
  # Stage41: a lagging M15/M5 feed must not decide a tier card either, but
  # only while the closed H1 itself is still inside its release window.
  if soft_ok and getattr(cfg,"STAGE41_TIER_LTF_FRESH_SOFT",True) and _h1_fresh(h1,now_utc):
   soft.append("ltf_not_fresh")
  else:
   return _out({"eligible":False,"reason":"ltf_not_fresh","ltf_confirmation":ltf,"families":families,"trap_review":trap_review,"module_trace":module_trace})
 elif not ltf["aligned"]:
  if not soft_ok:return {"eligible":False,"reason":"ltf_direction_unconfirmed","ltf_confirmation":ltf,"families":families,"trap_review":trap_review,"module_trace":module_trace}
  soft.append("ltf_direction_unconfirmed")  # Stage39: M15/M5 do not decide a tier card
 try:
  base,quote=pair.split("/"); gap=(float(strength.get(base,0))-float(strength.get(quote,0)))*direction
 except Exception: gap=0.0
 guard=ohlc_movement.guard_event(by_tf,direction,82)
 early=ohlc_movement.early_entry_check(by_tf,direction)
 if not early.get("allow",True):return _out({"eligible":False,"reason":early.get("reason","late_entry"),"families":families,"trap_review":trap_review,"module_trace":module_trace})
 structural_opposite = bool(structure_ctx and structure_context.alignment(structure_ctx,direction)<0 and structure_ctx.state in ("CONFIRMED","SHIFT_CONFIRMED"))
 if (not guard.get("allow",True)) or (guard.get("weak_reversal") and structural_opposite):
  return _out({"eligible":False,"reason":"ohlc_contradiction","families":families,"trap_review":trap_review,"module_trace":module_trace})
 regime=market_regime.analyze_symbol(pair,by_tf); rname=regime.name if regime else "UNKNOWN"
 price_action_ctx=inside_bar_context.analyze_symbol(pair,by_tf,direction)
 # A KILLER entry cannot be exceptional if its external liquidity target is already consumed.
 if liquidity_ctx and liquidity_ctx.residual_state=="EXHAUSTED":
  return _out({"eligible":False,"reason":"erl_residual_exhausted","families":families,"trap_review":trap_review,"module_trace":module_trace,"liquidity_context":liquidity_ctx,"po3_fvg_context":po3_ctx,"structure_context":structure_ctx,"precision_entry":precision_ctx,"market_maker_model":mmm_ctx,"inside_bar_context":price_action_ctx,"demand_supply_context":demand_supply_ctx,"pump_dump_context":pump_dump_ctx,"divergence_context":divergence_ctx,"baskerville_context":baskerville_ctx,"continuation_liquidity_context":continuation_liq_ctx,"auction_context":auction_ctx,"candle_context":candle_ctx,"trading_intelligence_context":trading_ctx,"path_quality_context":path_ctx,"decision_quality_context":decision_quality_ctx,"turtle_breakout_context":turtle_ctx,"pattern_failure_context":pattern_failure_ctx,"multi_tf_narrative":narrative_ctx,"setup_memory":setup_ctx})
 # Hard contradiction only for genuinely poor context; soft disagreements reduce score.
 if senior==0 or junior==0:return _out({"eligible":False,"reason":"critical_tf_contradiction","families":families,"trap_review":trap_review,"module_trace":module_trace})
 family_score=sum(_WEIGHTS[f] for f in families)
 if getattr(cfg,"STAGE62_KILLER_QUALITY_COUNTED_FAMILIES",True):
  # Stage62: fam_best still held families collapsed away above (blocks under
  # a D/S PD-array, session_setup+imbalance inside po3_fvg_scenario, absorbed
  # smc_fib): the same card quality was averaged in two or three times.
  counted=[fam_best[f] for f in families if f in fam_best]
  quality=sum(counted)/max(1,len(counted))
 else:
  quality=sum(fam_best.values())/max(1,len(fam_best))
 ohlc_score=float(guard.get("score",50) or 50)
 if guard.get("weak_reversal") and not structural_opposite:
  ohlc_score=max(0.0,ohlc_score-8.0)
 # Mature/noisy movement is context, but KILLER also requires useful remaining path.
 if decision_quality_ctx and decision_quality_ctx.trend_age_atr >= float(getattr(cfg,"SIGNAL_MAX_TREND_MATURITY_ATR",3.2)) and path_ctx and path_ctx.score < 70:
  return _out({"eligible":False,"reason":"late_mature_trend","families":families,"trap_review":trap_review,"module_trace":module_trace,"decision_quality_context":decision_quality_ctx,"path_quality_context":path_ctx})
 score=family_score + min(14,senior*3+junior*1.5) + max(-4,min(6,(quality-70)*.18)) + max(-4,min(5,(ohlc_score-55)*.16)) + max(-3,min(4,gap*18))
 if rname in ("TREND","EXPANSION"):score+=3
 elif rname == "RANGE":score-=3
 elif rname == "COMPRESSION":
  # Inside Bar and Regime COMPRESSION are one correlated context family.
  # A confirmed Mother-Bar resolution can soften the compression penalty,
  # but never adds an independent KILLER family/vote.
  score += (-1 if price_action_ctx and price_action_ctx.confirmed and price_action_ctx.direction==direction else -3)
 correlated_pa_delta, correlated_pa_meta = correlated_context_score.score(price_action_ctx,auction_ctx,turtle_ctx,direction,pattern_failure_ctx)
 score += correlated_pa_delta
 # Stage48: a Hunter context that ALREADY became a family (its weight 13/9/7
 # is in family_score) must not add its positive bonus a second time
 # (+6/7 structure, +2 Demand/Supply, +4 OTE/CE). Penalties always stay.
 nodup=getattr(cfg,"STAGE48_KILLER_NO_DOUBLE_COUNT",True)
 def _once(delta, fam):
  return min(0,delta) if nodup and "hunter" in fam_origin.get(fam,()) and fam in families else delta
 score += _once(demand_supply_context.score_delta(demand_supply_ctx,direction),"demand_supply_pd_array")
 score += liquidity_context.score_delta(liquidity_ctx)  # residual target, not the sweep itself
 score += continuation_liquidity_context.score_delta(continuation_liq_ctx,direction)
 score += _once(structure_context.score_delta(structure_ctx,direction),"structure")
 score += _once(precision_entry.score_delta(precision_ctx),"entry_location_execution")
 score += market_maker_model.score_delta(mmm_ctx)
 # Pump/Dump and Divergence are correlated context only: bounded score adjustment, never families.
 score += pump_dump_context.score_delta(pump_dump_ctx,direction)
 score += divergence_context.score_delta(divergence_ctx,direction)
 # Same DIVERGENCE_CONTEXT family: bounded confirmation, never an independent KILLER family.
 score += baskerville_context.score_delta(baskerville_ctx,direction)
 score += candle_context.score_delta(candle_ctx,direction)
 score += trading_intelligence_context.score_delta(trading_ctx,direction)
 score += path_quality_context.score_delta(path_ctx,direction)
 score += decision_quality_context.score_delta(decision_quality_ctx,direction)
 score += multi_tf_narrative.score_delta(narrative_ctx,direction)
 setup_ctx=setup_memory.analyze(pair,direction,rname,own_source='KILLER')
 score += setup_memory.score_delta(setup_ctx)
 score=max(0,min(100,int(round(score))))
 threshold=int(getattr(cfg,"KILLER_SCORE_THRESHOLD",84))
 if score<threshold:
  if not soft_ok:return {"eligible":False,"reason":"score_below_threshold","score":score,"families":families,"trap_review":trap_review,"module_trace":module_trace}
  soft.append("score_below_threshold")  # Stage39: tiers have their own score floor
 av=atr(h1,14); entry=float(h1[-1].close); mult=(1 if direction>0 else -1)
 if not all(map(lambda x: isinstance(x,(int,float)) and math.isfinite(x), (av,entry))) or av<=0 or entry<=0:
  return _out({"eligible":False,"reason":"invalid_price_or_atr","families":families,"trap_review":trap_review,"module_trace":module_trace})
 targets=[entry+mult*av*x for x in (1.0,1.75,2.5)]
 invalidation=entry-mult*1.2*av
 return _out({"eligible":True,"score":score,"families":families,"family_marks":fam_marks,"tf_views":views,"ltf_confirmation":ltf,"module_trace":module_trace,"quality":round(quality),"ohlc":round(ohlc_score),"senior":senior,"junior":junior,"gap":gap,"regime":rname,"entry":entry,"atr":av,"targets":targets,"invalidation":invalidation,"early":early,"trap_review":trap_review,"liquidity_context":liquidity_ctx,"po3_fvg_context":po3_ctx,"structure_context":structure_ctx,"precision_entry":precision_ctx,"market_maker_model":mmm_ctx,"inside_bar_context":price_action_ctx,"demand_supply_context":demand_supply_ctx,"pump_dump_context":pump_dump_ctx,"divergence_context":divergence_ctx,"baskerville_context":baskerville_ctx,"continuation_liquidity_context":continuation_liq_ctx,"auction_context":auction_ctx,"candle_context":candle_ctx,"trading_intelligence_context":trading_ctx,"path_quality_context":path_ctx,"decision_quality_context":decision_quality_ctx,"turtle_breakout_context":turtle_ctx,"pattern_failure_context":pattern_failure_ctx,"multi_tf_narrative":narrative_ctx,"setup_memory":setup_ctx,"correlated_price_action_score":correlated_pa_meta})

def process_candidates(alerts, market, strength):
 """Active Hunter + strict Execution gate.

 Hunter evaluates every available pair in both directions on every scan and also
 keeps fresh event-memory. Execution remains unchanged: >= configured independent
 families, OHLC, late-entry, residual, TF alignment and score threshold.
 """
 global _LAST_HUNTER_SCAN_H1
 _PENDING.clear(); _TIER_OUT.clear(); grouped=defaultdict(list)
 tier_found=[]
 calendar_ready=True
 try: events=newsmod.load_events()
 except Exception:
  log.exception("KILLER_NEWS_CALENDAR_FAILED"); events=[]; calendar_ready=False
 # Stage32 B1: load_events() returns [] on outage instead of raising.
 if calendar_ready and getattr(cfg,"STAGE32_CALENDAR_FAIL_CLOSED",True) and newsmod.calendar_status()=="unavailable":
  calendar_ready=False; log.warning("NEWS_CALENDAR_FAIL_CLOSED source=killer")
 now_utc=datetime.now(timezone.utc)
 _remember_alerts(alerts)
 for t in alerts:
  p,s=_pair(t),_side(t)
  if p and s: grouped[(p,s)].append(t)
 # Active search: do not wait for a module alert to touch the pair this cycle.
 # Both sides are evaluated deliberately; structural/TF contradictions reject the
 # wrong thesis. This makes diagnostics show where every live candidate stops.
 keys=set(grouped)
 keys.update((p,s) for (p,s,_f) in _FACT_MEMORY)
 if getattr(cfg,"KILLER_HUNTER_ENABLED",True):
  for pair,by_tf in (market or {}).items():
   if not isinstance(pair,str) or "/" not in pair or not isinstance(by_tf,dict): continue
   if len(closed_candles(by_tf.get("H1") or [],60)) < 25: continue
   keys.add((pair,"LONG")); keys.add((pair,"SHORT"))
 out=[]
 for pair,side in sorted(keys):
  texts=_memory_texts(pair,side)
  meta=evaluate(pair,side,texts,market,strength,events=events,now_utc=now_utc)
  # Calendar outage is not the same as "no news". This veto applies to
  # KILLER's own publication path even if Master is disabled/unavailable.
  if not calendar_ready and meta.get("eligible"):
   meta={**meta,"eligible":False,"reason":"news_calendar_unavailable"}
  _diag(pair,side,meta)
  try:
   killer_audit.record_attempt(pair,side,meta,(market or {}).get(pair) or {},strength,texts,events,now_utc,market=market)
  except Exception:
   log.exception("KILLER_AUDIT_RECORD_FAILED pair=%s side=%s",pair,side)
  fams=sorted(meta.get("families") or [])
  if meta.get("tier") and calendar_ready:
   tier_found.append((pair,side,meta))
  if not meta.get("eligible"):
   log.info(
    "KILLER_REJECT pair=%s side=%s reason=%s score=%s families=%s/%s names=%s%s",
    pair,side,meta.get("reason"),meta.get("score"),
    len(fams),int(getattr(cfg,"KILLER_MIN_FAMILIES",5)),",".join(fams) or "-",
    (f" shadow_next={meta.get('shadow_next_gate')} shadow_score={meta.get('shadow_next_score')}"
     if meta.get("shadow_next_gate") else ""),
   )
   continue
  log.info("KILLER_ELIGIBLE pair=%s side=%s score=%s families=%s names=%s",
           pair,side,meta.get("score"),len(fams),",".join(fams))
  # Stage42: the same thesis lives 4 H1 (fact lifetime) and the shared
  # setup cooldown is only 1.5 h, so one full KILLER could repeat every
  # second H1. Repeat only after the cooldown or when the families grew.
  last=_FULL_SENT.get(f"{pair}|{side}")
  if (last and getattr(cfg,"STAGE42_KILLER_FULL_COOLDOWN",True)
      and _h1_no(now_utc.timestamp())-_h1_no(last.get("ts",0))<max(0,int(getattr(cfg,"KILLER_FULL_COOLDOWN_H1",4)))
      and len(fams)<=int(last.get("n") or 0)):
   log.info("KILLER_FULL_SKIP pair=%s side=%s reason=cooldown last_families=%s",pair,side,last.get("n"))
   continue
  sig="|".join(sorted(hashlib.sha1(t.encode()).hexdigest()[:10] for t in texts))
  event_id=hashlib.sha1(f"{pair}|{side}|{','.join(fams)}|{sig}".encode()).hexdigest()[:20]
  labels=" · ".join(_LABELS.get(f, f) for f in fams)
  def px(v):return f"{v:.3f}" if "JPY" in pair else f"{v:.5f}"
  tr=meta["targets"]
  text="\n".join(["━━━━━━━━━━━━━━━━━━","🏹🎯 KILLER — ВЫСОКАЯ КОНВЕРГЕНЦИЯ","━━━━━━━━━━━━━━━━━━","",f"💱 Пара: {pair}",f"Направление: {side}",f"Killer Score: {meta['score']}/100",f"Качество: {meta['score']}",f"Независимые семейства: {len(fams)} · {labels}",f"TF: D1/H4/H1 {meta['senior']}/3 · H1/M15/M5 {meta['junior']}/3",f"OHLC Movement: {meta['ohlc']}/100 · Regime: {meta['regime']}",f"Liquidity Context: {liquidity_context.describe(meta.get('liquidity_context'))}",f"{path_quality_context.describe(meta.get('path_quality_context'))}",f"{decision_quality_context.describe(meta.get('decision_quality_context'))}",f"{turtle_breakout_context.describe(meta.get('turtle_breakout_context'))}",f"{pattern_failure_context.describe(meta.get('pattern_failure_context'))}",f"{continuation_liquidity_context.describe(meta.get('continuation_liquidity_context'))}",f"{structure_context.describe(meta.get('structure_context'))}",f"{po3_fvg_context.describe(meta.get('po3_fvg_context'))}",f"{precision_entry.describe(meta.get('precision_entry'))}",f"{market_maker_model.describe(meta.get('market_maker_model'))}",f"{inside_bar_context.describe(meta.get('inside_bar_context'))}",f"{demand_supply_context.describe(meta.get('demand_supply_context'))}",f"Currency Strength по направлению: {meta['gap']:+.2f}",f"Цена подтверждения: {px(meta['entry'])}",f"TR1: {px(tr[0])}",f"TR2: {px(tr[1])}",f"TR3: {px(tr[2])}",f"Отмена: {px(meta['invalidation'])}",f"Контроль ловушек: {meta.get('trap_review',{}).get('risk','UNKNOWN')} (проверка закрытой H1)","","Факт: KILLER учитывает коррелированные подтверждения как одно семейство; одиночные совпадения score не раздувают.","Late-entry / OHLC / критическое TF-противоречие проверены до выпуска события."])
  # Presentation only: six independent families do not imply 2/3 junior TF.
  if int(meta.get('junior') or 0) < 2:
   text += ("\n⚠️ Младшие TF: " + str(int(meta.get('junior') or 0)) +
            "/3 · большинство H1/M15/M5 НЕ подтверждено; "
            "Killer Score — балл модели, не вероятность успеха.")
  # Stage31 audit fix: the unified release guard (STAGE29E_STRICT_EVENT_TIME)
  # blocks every trade card without a verifiable closed-H1 timestamp. KILLER
  # never printed one, so each eligible KILLER card died with
  # event_timestamp_missing. Stamp the closed H1 the decision was made on.
  if getattr(cfg,"STAGE31_KILLER_EVENT_TIME",True):
   text=stage27a.stamp(text,stage27a.closed_h1_iso((market or {}).get(pair) or {}))
  out.append(text);_PENDING[text]={"pair":pair,"side":side,"meta":meta,"event_id":event_id,"by_tf":by_tf if (by_tf:=market.get(pair)) else {}}
 try:
  _select_tiers(tier_found,{(_pair(t),_side(t)) for t in out},market,now_utc)
 except Exception:
  log.exception("KILLER_TIER_SELECT_FAILED")
 # Audit replays are strictly informational: NEVER feed old candidates into
 # the live signal pipeline. Limit work to one bounded batch per new closed H1.
 global _LAST_REVIEW_H1
 def _recheck_anchor(pair_tf):
  try:
   b=closed_candles(pair_tf.get("H1") or [],60)
   return str(getattr(b[-1],"dt","")) if b else ""
  except (TypeError,ValueError,AttributeError):return ""
 anchors=tuple(sorted((p,_recheck_anchor(x)) for p,x in (market or {}).items()
                     if isinstance(x,dict) and _recheck_anchor(x)))
 if anchors and anchors != _LAST_REVIEW_H1:
  _LAST_REVIEW_H1=anchors
  try:
   killer_audit.review_rejections(market,evaluate,limit=int(getattr(cfg,"KILLER_REPLAY_BATCH_PER_H1",16)))
   killer_audit.review_outcomes(market,limit=int(getattr(cfg,"KILLER_OUTCOME_BATCH_PER_H1",40)))
  except Exception:
   log.exception("KILLER_RECHECK_FAILED")
 # A new market H1 gets one autonomous audit scan. New module alerts still
 # trigger live evaluations at any permitted time in the same hour.
 _LAST_HUNTER_SCAN_H1=_h1_scan_anchors(market)
 return out

def _h1_no(ts):
 return int(float(ts)//3600)

def _select_tiers(found, full_keys, market, now_utc):
 """Stage39: at most KILLER_TIER_MAX_PER_H1 observation cards per H1, the
 strongest first; none where a full KILLER fired; one per pair/side within
 the cooldown unless the tier went up (3 -> 4)."""
 if not found or not getattr(cfg,"KILLER_TIERS_ENABLED",True): return
 now=now_utc.timestamp(); this_h1=_h1_no(now)
 cooldown=max(0,int(getattr(cfg,"KILLER_TIER_COOLDOWN_H1",4)))
 cap=max(0,int(getattr(cfg,"KILLER_TIER_MAX_PER_H1",3)))
 used=sum(1 for v in _TIER_SENT.values() if _h1_no(v.get("ts",0))==this_h1)
 for pair,side,meta in sorted(found,key=lambda x:(-int(x[2].get("tier") or 0),-int(x[2].get("tier_score") or 0),x[0],x[1])):
  if used>=cap: log.info("KILLER_TIER_SKIP pair=%s side=%s reason=hourly_cap",pair,side); continue
  if (pair,side) in full_keys: continue
  # Stage42: a weaker observation right after a delivered full KILLER is noise.
  full_last=_FULL_SENT.get(f"{pair}|{side}")
  if full_last and getattr(cfg,"STAGE42_KILLER_FULL_COOLDOWN",True) and this_h1-_h1_no(full_last.get("ts",0))<cooldown:
   log.info("KILLER_TIER_SKIP pair=%s side=%s reason=after_full_killer",pair,side); continue
  last=_TIER_SENT.get(f"{pair}|{side}")
  if last and this_h1-_h1_no(last.get("ts",0))<cooldown and int(meta["tier"])<=int(last.get("tier") or 0):
   log.info("KILLER_TIER_SKIP pair=%s side=%s reason=cooldown last_tier=%s",pair,side,last.get("tier")); continue
  text=_tier_card(pair,side,meta,market)
  if not text: continue
  tm=meta["tier_meta"]
  eid=hashlib.sha1(f"TIER|{pair}|{side}|{meta['tier']}|{','.join(meta['tier_htf_families'])}|{stage27a.closed_h1_iso((market or {}).get(pair) or {})}".encode()).hexdigest()[:20]
  _PENDING[text]={"pair":pair,"side":side,"event_id":eid,"tier":int(meta["tier"]),
                  "label":f"KILLER-{meta['tier']} · наблюдение",
                  "meta":{"score":meta.get("tier_score"),"entry":tm["entry"],"targets":tm["targets"],"invalidation":tm["invalidation"],
                          "atr":tm.get("atr"),"family_marks":meta.get("family_marks") or [],
                          "ltf_only":meta.get("tier_ltf_only_families") or [],"missing":max(0,int(getattr(cfg,"KILLER_MIN_FAMILIES",5))-int(meta["tier"])),
                          "why":"; ".join(_SOFT_RU.get(g,g) for g in (meta.get("full_soft_gates") or []))},
                  "by_tf":(market or {}).get(pair) or {}}
  _TIER_OUT.append(text); used+=1
  log.info("KILLER_TIER_CARD pair=%s side=%s tier=%s score=%s families=%s",pair,side,meta["tier"],
           meta.get("tier_score"),",".join(meta["tier_htf_families"]))

def _tier_card(pair, side, meta, market):
 tm=meta.get("tier_meta") or {}
 if not tm.get("targets") or not tm.get("entry"): return ""
 def px(v):return f"{v:.3f}" if "JPY" in pair else f"{v:.5f}"
 views=tm.get("tf_views") or {}; d=1 if side=="LONG" else -1
 mark=lambda tf:"✅" if int(views.get(tf) or 0)==d else ("❌" if int(views.get(tf) or 0)==-d else "➖")
 full=int(getattr(cfg,"KILLER_MIN_FAMILIES",5)); n=int(meta["tier"])
 fams=" · ".join(_LABELS.get(f,f) for f in meta["tier_htf_families"])
 ltf=tm.get("ltf_confirmation") or {}
 ltf_text="подтверждают" if ltf.get("aligned") else "не подтверждают"
 tr=tm["targets"]; entry=float(tm["entry"])
 rr=abs(tr[0]-entry)/max(1e-12,abs(entry-float(tm["invalidation"])))
 lines=["━━━━━━━━━━━━━━━━━━",f"🔭 KILLER-{n} · НАБЛЮДЕНИЕ · НЕ ВХОД","━━━━━━━━━━━━━━━━━━","",
  f"💱 Пара: {pair}",f"Сторона сценария: {side}",
  f"Сошлись семейства (H1 и старше): {n} из {full} · {fams}"]
 if n<full:
  lines.append(f"До полного KILLER не хватает: {full-n}")
 # Stage41: why a 5-family candidate is an observation, not a full KILLER.
 why=[_SOFT_RU.get(g,g) for g in (meta.get("full_soft_gates") or [])]
 if n>=full and not why: why=["не все семейства засчитаны полным KILLER"]
 if why:
  lines.append("Полный KILLER не выдан: "+"; ".join(why))
 lines+=[
  f"Старшие ТФ: H4 {mark('H4')} · H1 {mark('H1')} · D1 {mark('D1')}",
  f"M15/M5: {ltf_text} (на решение не влияют)"]
 if meta.get("tier_ltf_only_families"):
  lines.append("Не засчитаны (только M15/M5): "+" · ".join(_LABELS.get(f,f) for f in meta["tier_ltf_only_families"]))
 lines+=[f"Балл модели: {meta.get('tier_score')}/100 · порог KILLER-{n}: {meta.get('tier_score_min')} · полного KILLER: {int(getattr(cfg,'KILLER_SCORE_THRESHOLD',84))}",
  f"Цена подтверждения: {px(entry)}",
  f"Ориентир TR1: {px(tr[0])} · TR2: {px(tr[1])}",
  f"Уровень отмены сценария: {px(float(tm['invalidation']))} · TR1/риск {rr:.2f}"
  +(" · за зоной семейств" if tm.get("invalidation_moved_from") else ""),
  "",
  "Ловушки, новости, поздний вход и исчерпанный маршрут проверены так же, как у полного KILLER.",
  "Это наблюдение, а не вход: сигнал к сделке — полный KILLER или подтверждённая карточка модуля."]
 return stage27a.stamp("\n".join(lines),stage27a.closed_h1_iso((market or {}).get(pair) or {})) if getattr(cfg,"STAGE31_KILLER_EVENT_TIME",True) else "\n".join(lines)

def take_tier_cards():
 """Stage39: observation cards selected by the last process_candidates()."""
 return list(_TIER_OUT)

def tier_event_id(text):
 c=_PENDING.get(text); return f"KILLER_TIER:{c['event_id']}" if c and c.get("tier") else ""

def mark_tier_delivered(text, now=None):
 c=_PENDING.pop(text,None)
 if not c or not c.get("tier"): return
 _TIER_SENT[f"{c['pair']}|{c['side']}"]={"ts":float(now if now is not None else time.time()),"tier":c["tier"]}
 _save_memory()

def event_id_for_alert(text):
 c=_PENDING.get(text);return f"KILLER:{c['event_id']}" if c else ""
def mark_delivered(text, now=None):
 c=_PENDING.pop(text,None)
 if not c or c.get("tier"): return
 # Stage42: remember the delivered full KILLER for its own cooldown.
 _FULL_SENT[f"{c['pair']}|{c['side']}"]={"ts":float(now if now is not None else time.time()),
                                        "n":len((c.get("meta") or {}).get("families") or [])}
 _save_memory()
_FAM_COLORS_WHITE={"#4da3ff":"#2f6fdb","#ffb020":"#c98a00","#b06cff":"#7b3fb5","#c58bff":"#8e5cc4",
    "#ff6fae":"#d63c82","#3fd0c9":"#1a948e","#ffd84d":"#a88600","#9be564":"#4f9a1f","#ff8a5c":"#d9602e",
    "#7fd1ff":"#2a8fc4","#ff5fd2":"#c0359f","#d8dde8":"#6b6b6b"}


def _white_chart(c, pair, meta, bars):
    """Stage120: KILLER на белом графике: вход/отмена/цели, зоны и уровни семейств, список семейств."""
    import white_card
    marks = list(meta.get("family_marks") or []) if getattr(cfg, "STAGE40_KILLER_FAMILY_CHART", True) else []
    ltf_only = set(meta.get("ltf_only") or [])
    try:
        av = float(meta.get("atr") or 0) or atr(bars, 14)
    except Exception:
        av = 0.0
    near = lambda p: av <= 0 or abs(float(p) - float(meta["entry"])) <= 4 * av
    px = (lambda v: f"{v:.3f}") if "JPY" in pair else (lambda v: f"{v:.5f}")
    zones, lines, legend = [], [], []
    for m in marks:
        col = _FAM_COLORS_WHITE.get(m.get("color") or "", m.get("color") or "#6b6b6b")
        dim = m["family"] in ltf_only
        if m.get("zone") and near(m["zone"][0]) and near(m["zone"][1]):
            zones.append({"low": min(m["zone"]), "high": max(m["zone"]), "color": col,
                          "label": "" if dim else m["label"]})
        if m.get("level") and near(m["level"]):
            lines.append({"price": m["level"], "color": col, "style": "dot",
                          "label": "" if dim else (m.get("level_name") or m["label"])})
        geo = []
        if m.get("zone"):
            geo.append(f"зона {px(m['zone'][0])}–{px(m['zone'][1])}")
        if m.get("level"):
            geo.append(f"{m.get('level_name') or 'уровень'} {px(m['level'])}")
        if (m.get("zone") and not (near(m["zone"][0]) and near(m["zone"][1]))) or (m.get("level") and not near(m["level"])):
            geo.append("за пределами графика")
        parts = [m["label"], m.get("tf") or "", m.get("source") or ""] + geo + (["M15/M5 — не засчитано"] if dim else [])
        legend.append((col, " · ".join(x for x in parts if x), dim))
    if meta.get("missing"):
        legend.append((white_card.AMBER_T, f"До полного KILLER не хватает семейств: {meta['missing']}"))
    if meta.get("why"):
        legend.append((white_card.AMBER_T, f"Полный KILLER не выдан: {meta['why']}"))
    t = list(meta.get("targets") or [])
    lines += [{"price": meta["entry"], "color": white_card.INK, "style": "solid", "label": "вход"},
              {"price": meta["invalidation"], "color": white_card.RED, "style": "dash", "label": "отмена"}]
    lines += [{"price": p, "color": white_card.BLUE, "style": "dash", "label": f"TR{k + 1}"} for k, p in enumerate(t[:3])]
    side = c.get("side") or ""
    return white_card.candle_chart(pair, bars, "H1", zones=zones, lines=lines, legend=legend,
                                   marks=[white_card.arrow_mark(bars, side, white_card.ru_side(side))] if side else [],
                                   name=f"killer_{pair.replace('/', '')}.png")


def image_for_alert(text):
 c=_PENDING.get(text)
 if not c or not getattr(cfg,"KILLER_CHART_IMAGES_ENABLED",True):return None
 from PIL import Image,ImageDraw,ImageFont
 pair=c["pair"];meta=c["meta"]; bars=closed_candles(c["by_tf"].get("H1") or [],60)[-55:]
 if not bars:return None
 import white_card
 if white_card.native_all():  # Stage120: родной белый график + список семейств под ним
  return _white_chart(c, pair, meta, bars)
 marks=list(meta.get("family_marks") or []) if getattr(cfg,"STAGE40_KILLER_FAMILY_CHART",True) else []
 ltf_only=set(meta.get("ltf_only") or [])
 rows=len(marks)+(1 if meta.get("missing") else 0)+(1 if meta.get("why") else 0)
 W=1200; B=610; LEG=B+40; H=max(720,LEG+30+rows*30+10)
 im=Image.new("RGB",(W,H),"#10131d");d=ImageDraw.Draw(im,"RGBA")
 try:font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',22);small=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',16)
 except OSError:font=small=ImageFont.load_default()
 L,R,T=70,1080,70
 vals=[v for x in bars for v in (x.low,x.high)]+list(meta["targets"])+[meta["entry"],meta["invalidation"]]
 try: av=float(meta.get("atr") or 0) or atr(bars,14)
 except Exception: av=0.0
 near=lambda p: av<=0 or abs(float(p)-float(meta["entry"]))<=4*av  # far zones go to the legend only
 for m in marks:
  if m.get("zone") and near(m["zone"][0]) and near(m["zone"][1]): vals+=list(m["zone"])
  if m.get("level") and near(m["level"]): vals.append(m["level"])
 lo,hi=min(vals),max(vals);pad=max((hi-lo)*.07,1e-9);lo-=pad;hi+=pad
 X=lambda i:L+i/max(1,len(bars)-1)*(R-L);Y=lambda p:B-(p-lo)/max(1e-12,hi-lo)*(B-T);cw=max(4,int((R-L)/len(bars)*.55))
 def rgba(hexcol,a): return tuple(int(hexcol[i:i+2],16) for i in (1,3,5))+(a,)
 # family zones and levels under the candles; captions collected, then de-overlapped
 captions=[]
 for n,m in enumerate(marks):
  col=m.get("color") or "#d8dde8"; dim=m["family"] in ltf_only
  if m.get("zone") and near(m["zone"][0]) and near(m["zone"][1]):
   y1,y2=Y(m["zone"][1]),Y(m["zone"][0])
   d.rectangle((L,y1,R,max(y2,y1+2)),fill=rgba(col,22 if dim else 42),outline=rgba(col,90 if dim else 170))
   captions.append([y1+2,m["label"],rgba(col,160 if dim else 255)])
  if m.get("level") and near(m["level"]):
   y=Y(m["level"])
   for x0 in range(L,R,18): d.line((x0,y,min(R,x0+10),y),fill=rgba(col,120 if dim else 230),width=2)
   captions.append([y-19,f"{m['label']}{(' · '+m['level_name']) if m.get('level_name') else ''}",rgba(col,160 if dim else 255)])
 for i,b in enumerate(bars):
  x=X(i);col='#37d67a' if b.close>=b.open else '#ff5c6c';d.line((x,Y(b.high),x,Y(b.low)),fill=col,width=2);d.rectangle((x-cw/2,min(Y(b.open),Y(b.close)),x+cw/2,max(Y(b.open),Y(b.close))+1),fill=col)
 last_y=-1e9
 for cap in sorted(captions,key=lambda c:c[0]):
  cap[0]=max(cap[0],last_y+19); last_y=cap[0]
  tw=d.textlength(cap[1],font=small) if hasattr(d,"textlength") else 8*len(cap[1])
  d.rectangle((L+3,cap[0]-1,L+9+tw,cap[0]+18),fill=(16,19,29,200))
  d.text((L+6,cap[0]),cap[1],fill=cap[2],font=small)
 for label,p in [("ENTRY",meta["entry"]),("TR1",meta["targets"][0]),("TR2",meta["targets"][1]),("TR3",meta["targets"][2]),("CANCEL",meta["invalidation"])]:d.line((L,Y(p),R,Y(p)),fill='#d8dde8',width=2);d.text((R+8,Y(p)-10),label,fill='#f1f5fb',font=small)
 d.text((L,22),f"{pair} · H1 · {c.get('label') or 'KILLER'} {c['side']} · {meta['score']}/100",fill='#f1f5fb',font=font)
 # legend: which families matched, from what, on which TF
 if marks:
  d.line((L,B+20,R+110,B+20),fill='#2a3142',width=1)
  d.text((L,LEG-14),f"Совпавшие семейства: {len([m for m in marks if m['family'] not in ltf_only])}",fill='#f1f5fb',font=small)
  y=LEG+12
  def px(v): return f"{v:.3f}" if "JPY" in pair else f"{v:.5f}"
  for m in marks:
   dim=m["family"] in ltf_only; col=m.get("color") or "#d8dde8"
   d.rectangle((L,y+3,L+16,y+19),fill=rgba(col,110 if dim else 255))
   geo=[]
   if m.get("zone"): geo.append(f"зона {px(m['zone'][0])}–{px(m['zone'][1])}")
   if m.get("level"): geo.append(f"{m.get('level_name') or 'уровень'} {px(m['level'])}")
   if (m.get("zone") and not (near(m['zone'][0]) and near(m['zone'][1]))) or (m.get("level") and not near(m["level"])):
    geo.append("за пределами графика")
   parts=[m["label"],m.get("tf") or "",m.get("source") or ""]+geo+(["M15/M5 — не засчитано"] if dim else [])
   d.text((L+26,y+1)," · ".join(x for x in parts if x),fill=(150,156,170) if dim else (241,245,251),font=small)
   y+=30
  if meta.get("missing"):
   d.text((L+26,y+1),f"До полного KILLER не хватает семейств: {meta['missing']}",fill=(255,176,32),font=small); y+=30
  if meta.get("why"):
   d.text((L+26,y+1),f"Полный KILLER не выдан: {meta['why']}",fill=(255,176,32),font=small)
 out=io.BytesIO();out.name=f"killer_{pair.replace('/','')}.png";im.save(out,format='PNG',optimize=True);out.seek(0);return out


def _diag(pair, side, meta):
 try:
  root=os.getenv("STATE_DIR","").strip(); path=(Path(root) if root else Path(__file__).resolve().parent)/"killer_diagnostics.jsonl"
  reason=str(meta.get("reason") or "eligible")
  stage={
   "not_enough_independent_families":"families", "insufficient_h1":"ohlc",
   "late_entry":"late_entry", "late_impulse":"late_entry", "ohlc_contradiction":"ohlc",
   "erl_residual_exhausted":"residual", "critical_tf_contradiction":"htf_ltf",
   "score_below_threshold":"score", "high_impact_news_veto":"news_guard",
   "news_calendar_unavailable":"news_guard", "ltf_not_fresh":"ltf_freshness",
   "ltf_direction_unconfirmed":"ltf_confirmation", "invalid_price_or_atr":"mathematics",
  }.get(reason,"telegram_ready" if meta.get("eligible") else reason)
  if reason.startswith("trap_"):stage="trap_guard"
  rec={"utc":datetime.now(timezone.utc).isoformat(timespec="seconds"),"pair":pair,"side":side,
       "stage":stage,"reason":reason,"eligible":bool(meta.get("eligible")),"score":meta.get("score"),
       "shadow_partial_points":meta.get("shadow_partial_points"),"shadow_complete":meta.get("shadow_complete"),
       "ltf_confirmation":meta.get("ltf_confirmation") or meta.get("shadow_ltf") or {},
       "families":sorted(meta.get("families") or []),"family_count":len(meta.get("families") or []),"trap_review":meta.get("trap_review") or {},
       "shadow_next_gate":meta.get("shadow_next_gate")}
  path.parent.mkdir(parents=True,exist_ok=True)
  from journal_storage import append_text
  append_text(path, json.dumps(rec,ensure_ascii=False,separators=(",",":"))+"\n")
 except Exception: log.exception("KILLER_DIAGNOSTIC_WRITE_FAILED")
