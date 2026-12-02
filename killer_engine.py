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

def _save_memory():
 if not getattr(cfg,"KILLER_PERSIST_MEMORY",True): return
 rows=[{"pair":p,"side":s,"family":f,"text":v.get("text",""),"seen_at":v.get("seen_at",0),"tf":v.get("tf","H1"),"quality":v.get("quality",70),"fingerprint":v.get("fingerprint","")} for (p,s,f),v in _FACT_MEMORY.items()]
 try:
  dest=_state_path(); dest.parent.mkdir(parents=True,exist_ok=True)
  tmp=dest.with_suffix(".tmp")
  tmp.write_text(json.dumps({"facts":rows},ensure_ascii=False))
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
  if "structure" in fams:
   opposite="SHORT" if side=="LONG" else "LONG"
   # A fresh opposite structural confirmation invalidates the accumulated thesis.
   for key in [k for k in _FACT_MEMORY if k[0]==pair and k[1]==opposite]: _FACT_MEMORY.pop(key,None)
  for fam in fams:
   _FACT_MEMORY[(pair,side,fam)]={"text":t,"seen_at":now,"tf":tf,"quality":q,"fingerprint":fp}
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

def reset_memory():
 """Test/maintenance hook; clears RAM and skips reloading a leftover state file."""
 global _MEMORY_LOADED, _LAST_HUNTER_SCAN_H1
 _FACT_MEMORY.clear(); _PENDING.clear(); _MEMORY_LOADED=True
 _LAST_HUNTER_SCAN_H1=None

_FAMILIES={
 "structure":("ZIGZAG","MSS","BOS","QUASIMODO","DOUBLE TOP","DOUBLE BOTTOM","ДВОЙН","ГОЛОВА И ПЛЕЧИ","1-2-3"),
 "liquidity":("СНЯТИЕ ЛИКВИДНОСТИ","LIQUIDITY SWEEP","PDH","PDL","EQH","EQL","INDUCEMENT","IDM"),
 "imbalance":("IMBALANCE","FVG","SIBI","BISI","ДИСБАЛАНС","BPR","BALANCED PRICE RANGE"),
 "blocks":("ORDER BLOCK","MITIGATION BLOCK","BREAKER BLOCK","PROPULSION"),
 "levels":("ПРОБОЙ УРОВНЯ","ОТБОЙ ОТ","РЕТТЕСТ УРОВНЯ", "РЕТЕСТ УРОВНЯ","CONSOLIDATION","КОНСОЛИДАЦ","POC"),
 "smc_fib":("FIB + SMC","ФИБОНАЧЧИ","SMART MONEY 62-26","PREMIUM","DISCOUNT"),
 "session_setup":("SILVER BULLET","POWER OF THREE","AMD","CRT —","CANDLE RANGE THEORY"),
 "reversal":("ATS REVERSAL","EXHAUSTION"),
 "entry_location_execution":("IOFED","OTE","CONSEQUENT ENCROACHMENT","PRECISION ENTRY"),
 "demand_supply_pd_array":("DEMAND ZONE","SUPPLY ZONE"),
}
_LABELS=dict(evidence_families.LABELS)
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


def _news_guard(pair, events=None, now_utc=None):
 """Hard veto for NEW KILLER entries around HIGH-impact news on either pair currency."""
 if not getattr(cfg,"KILLER_NEWS_GUARD_ENABLED",True):
  return {"blocked":False}
 try: base,quote=pair.split("/")
 except ValueError: return {"blocked":False}
 now=now_utc or datetime.now(timezone.utc)
 before=int(getattr(cfg,"KILLER_NEWS_BLOCK_BEFORE_MINUTES",120))
 after=int(getattr(cfg,"KILLER_NEWS_BLOCK_AFTER_MINUTES",30))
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
 for t in texts:
  for f in _families(t):
   families.add(f); fam_best[f]=max(fam_best.get(f,0),_quality(t))
 po3_ctx=po3_fvg_context.analyze(pair,side,by_tf,texts)
 # HUNTER scans live market context even when no detector emitted a card this tick.
 # Only already-confirmed shared contexts may become a family; forming/threatened
 # observations remain score/context only and cannot manufacture convergence.
 direction=1 if side=="LONG" else -1
 structure_ctx=structure_context.analyze_symbol(pair,by_tf,direction)
 liquidity_ctx=liquidity_context.analyze_symbol(pair,by_tf,direction,texts)
 continuation_liq_ctx=continuation_liquidity_context.analyze_symbol(pair,by_tf,direction,texts)
 if structure_ctx and structure_ctx.side==direction and structure_ctx.state in ("CONFIRMED","SHIFT_CONFIRMED"):
  families.add("structure"); fam_best["structure"]=max(fam_best.get("structure",0),82 if structure_ctx.state=="CONFIRMED" else 88)
 if liquidity_ctx and liquidity_ctx.sweep_reclaimed:
  # A reclaimed directional raid is confirmed liquidity evidence. It is still
  # exactly one Liquidity family, never BSL+SSL+sweep as several votes.
  families.add("liquidity"); fam_best["liquidity"]=max(fam_best.get("liquidity",0),84)
 families=_absorb_fib_smc(families,texts)
 raw_families=set(families)
 families=po3_fvg_context.collapse_families(families,po3_ctx,"session_setup","imbalance")
 if "po3_fvg_scenario" in families:
  fam_best["po3_fvg_scenario"]=max(fam_best.get("session_setup",70),fam_best.get("imbalance",70))
 precision_ctx=precision_entry.analyze(pair,side,by_tf,texts)
 # OTE + CE + IOFED are exactly ONE correlated execution family. They can
 # contribute one family only when the whole execution chain is READY.
 if precision_ctx.ready:
  families.add("entry_location_execution")
  fam_best["entry_location_execution"]=max(fam_best.get("entry_location_execution",0),82)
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
 setup_ctx=setup_memory.analyze(pair,direction)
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
 if demand_supply_ctx and demand_supply_ctx.confirmed:
  families.add("demand_supply_pd_array"); fam_best["demand_supply_pd_array"]=max(fam_best.get("demand_supply_pd_array",0),82)
  # 1:1 collapse: PD-array replaces the overlapping origin-block family.
  # FVG/imbalance stays — it is a separate inefficiency confirmation.
  families.discard("blocks")
 if len(families)<int(getattr(cfg,"KILLER_MIN_FAMILIES",5)):
  # SHADOW is partial diagnostic evidence only. Do NOT promote 4/5 to trade,
  # use this number as a probability, or change the original rejection reason.
  shadow=_shadow_diagnostics(families,fam_best,by_tf,direction,strength or {},pair)
  return {"eligible":False,"reason":"not_enough_independent_families","families":families,"module_trace":module_trace,"po3_fvg_context":po3_ctx,"precision_entry":precision_ctx,"demand_supply_context":demand_supply_ctx,"trap_review":trap_review,
          "setup_memory_snapshot":setup_ctx.as_dict() if setup_ctx else None,**shadow}
 h1=closed_candles(by_tf.get("H1") or [],60)
 if len(h1)<25:return {"eligible":False,"reason":"insufficient_h1","families":families,"trap_review":trap_review,"module_trace":module_trace}
 views=_views(by_tf,direction); senior=sum(views[x]==direction for x in ("D1","H4","H1")); junior=sum(views[x]==direction for x in ("H1","M15","M5"))
 ltf=_ltf_confirmation(by_tf,direction,views)
 if not ltf["fresh"]:return {"eligible":False,"reason":"ltf_not_fresh","ltf_confirmation":ltf,"families":families,"trap_review":trap_review,"module_trace":module_trace}
 if not ltf["aligned"]:return {"eligible":False,"reason":"ltf_direction_unconfirmed","ltf_confirmation":ltf,"families":families,"trap_review":trap_review,"module_trace":module_trace}
 try:
  base,quote=pair.split("/"); gap=(float(strength.get(base,0))-float(strength.get(quote,0)))*direction
 except Exception: gap=0.0
 guard=ohlc_movement.guard_event(by_tf,direction,82)
 early=ohlc_movement.early_entry_check(by_tf,direction)
 if not early.get("allow",True):return {"eligible":False,"reason":early.get("reason","late_entry"),"families":families,"trap_review":trap_review,"module_trace":module_trace}
 structural_opposite = bool(structure_ctx and structure_context.alignment(structure_ctx,direction)<0 and structure_ctx.state in ("CONFIRMED","SHIFT_CONFIRMED"))
 if (not guard.get("allow",True)) or (guard.get("weak_reversal") and structural_opposite):
  return {"eligible":False,"reason":"ohlc_contradiction","families":families,"trap_review":trap_review,"module_trace":module_trace}
 regime=market_regime.analyze_symbol(pair,by_tf); rname=regime.name if regime else "UNKNOWN"
 price_action_ctx=inside_bar_context.analyze_symbol(pair,by_tf,direction)
 # A KILLER entry cannot be exceptional if its external liquidity target is already consumed.
 if liquidity_ctx and liquidity_ctx.residual_state=="EXHAUSTED":
  return {"eligible":False,"reason":"erl_residual_exhausted","families":families,"trap_review":trap_review,"module_trace":module_trace,"liquidity_context":liquidity_ctx,"po3_fvg_context":po3_ctx,"structure_context":structure_ctx,"precision_entry":precision_ctx,"market_maker_model":mmm_ctx,"inside_bar_context":price_action_ctx,"demand_supply_context":demand_supply_ctx,"pump_dump_context":pump_dump_ctx,"divergence_context":divergence_ctx,"baskerville_context":baskerville_ctx,"continuation_liquidity_context":continuation_liq_ctx,"auction_context":auction_ctx,"candle_context":candle_ctx,"trading_intelligence_context":trading_ctx,"path_quality_context":path_ctx,"decision_quality_context":decision_quality_ctx,"turtle_breakout_context":turtle_ctx,"pattern_failure_context":pattern_failure_ctx,"multi_tf_narrative":narrative_ctx,"setup_memory":setup_ctx}
 # Hard contradiction only for genuinely poor context; soft disagreements reduce score.
 if senior==0 or junior==0:return {"eligible":False,"reason":"critical_tf_contradiction","families":families,"trap_review":trap_review,"module_trace":module_trace}
 family_score=sum(_WEIGHTS[f] for f in families)
 quality=sum(fam_best.values())/max(1,len(fam_best))
 ohlc_score=float(guard.get("score",50) or 50)
 if guard.get("weak_reversal") and not structural_opposite:
  ohlc_score=max(0.0,ohlc_score-8.0)
 # Mature/noisy movement is context, but KILLER also requires useful remaining path.
 if decision_quality_ctx and decision_quality_ctx.trend_age_atr >= float(getattr(cfg,"SIGNAL_MAX_TREND_MATURITY_ATR",3.2)) and path_ctx and path_ctx.score < 70:
  return {"eligible":False,"reason":"late_mature_trend","families":families,"trap_review":trap_review,"module_trace":module_trace,"decision_quality_context":decision_quality_ctx,"path_quality_context":path_ctx}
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
 score += demand_supply_context.score_delta(demand_supply_ctx,direction)
 score += liquidity_context.score_delta(liquidity_ctx)
 score += continuation_liquidity_context.score_delta(continuation_liq_ctx,direction)
 score += structure_context.score_delta(structure_ctx,direction)
 score += precision_entry.score_delta(precision_ctx)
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
 setup_ctx=setup_memory.analyze(pair,direction,rname)
 score += setup_memory.score_delta(setup_ctx)
 score=max(0,min(100,int(round(score))))
 threshold=int(getattr(cfg,"KILLER_SCORE_THRESHOLD",84))
 if score<threshold:return {"eligible":False,"reason":"score_below_threshold","score":score,"families":families,"trap_review":trap_review,"module_trace":module_trace}
 av=atr(h1,14); entry=float(h1[-1].close); mult=(1 if direction>0 else -1)
 if not all(map(lambda x: isinstance(x,(int,float)) and math.isfinite(x), (av,entry))) or av<=0 or entry<=0:
  return {"eligible":False,"reason":"invalid_price_or_atr","families":families,"trap_review":trap_review,"module_trace":module_trace}
 targets=[entry+mult*av*x for x in (1.0,1.75,2.5)]
 invalidation=entry-mult*1.2*av
 return {"eligible":True,"score":score,"families":families,"module_trace":module_trace,"quality":round(quality),"ohlc":round(ohlc_score),"senior":senior,"junior":junior,"gap":gap,"regime":rname,"entry":entry,"atr":av,"targets":targets,"invalidation":invalidation,"early":early,"trap_review":trap_review,"liquidity_context":liquidity_ctx,"po3_fvg_context":po3_ctx,"structure_context":structure_ctx,"precision_entry":precision_ctx,"market_maker_model":mmm_ctx,"inside_bar_context":price_action_ctx,"demand_supply_context":demand_supply_ctx,"pump_dump_context":pump_dump_ctx,"divergence_context":divergence_ctx,"baskerville_context":baskerville_ctx,"continuation_liquidity_context":continuation_liq_ctx,"auction_context":auction_ctx,"candle_context":candle_ctx,"trading_intelligence_context":trading_ctx,"path_quality_context":path_ctx,"decision_quality_context":decision_quality_ctx,"turtle_breakout_context":turtle_ctx,"pattern_failure_context":pattern_failure_ctx,"multi_tf_narrative":narrative_ctx,"setup_memory":setup_ctx,"correlated_price_action_score":correlated_pa_meta}

def process_candidates(alerts, market, strength):
 """Active Hunter + strict Execution gate.

 Hunter evaluates every available pair in both directions on every scan and also
 keeps fresh event-memory. Execution remains unchanged: >= configured independent
 families, OHLC, late-entry, residual, TF alignment and score threshold.
 """
 global _LAST_HUNTER_SCAN_H1
 _PENDING.clear(); grouped=defaultdict(list)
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
  if not meta.get("eligible"):
   log.info(
    "KILLER_REJECT pair=%s side=%s reason=%s score=%s families=%s/%s names=%s",
    pair,side,meta.get("reason"),meta.get("score"),
    len(fams),int(getattr(cfg,"KILLER_MIN_FAMILIES",5)),",".join(fams) or "-",
   )
   continue
  log.info("KILLER_ELIGIBLE pair=%s side=%s score=%s families=%s names=%s",
           pair,side,meta.get("score"),len(fams),",".join(fams))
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
   killer_audit.review_outcomes(market,limit=20)
  except Exception:
   log.exception("KILLER_RECHECK_FAILED")
 # A new market H1 gets one autonomous audit scan. New module alerts still
 # trigger live evaluations at any permitted time in the same hour.
 _LAST_HUNTER_SCAN_H1=_h1_scan_anchors(market)
 return out

def event_id_for_alert(text):
 c=_PENDING.get(text);return f"KILLER:{c['event_id']}" if c else ""
def mark_delivered(text):_PENDING.pop(text,None)
def image_for_alert(text):
 c=_PENDING.get(text)
 if not c or not getattr(cfg,"KILLER_CHART_IMAGES_ENABLED",True):return None
 from PIL import Image,ImageDraw,ImageFont
 pair=c["pair"];meta=c["meta"]; bars=closed_candles(c["by_tf"].get("H1") or [],60)[-55:]
 if not bars:return None
 W,H=1200,720;im=Image.new("RGB",(W,H),"#10131d");d=ImageDraw.Draw(im,"RGBA")
 try:font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',22);small=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',16)
 except OSError:font=small=ImageFont.load_default()
 L,R,T,B=70,1080,70,610; vals=[v for x in bars for v in (x.low,x.high)]+meta["targets"]+[meta["entry"]];lo,hi=min(vals),max(vals);pad=max((hi-lo)*.07,1e-9);lo-=pad;hi+=pad
 X=lambda i:L+i/max(1,len(bars)-1)*(R-L);Y=lambda p:B-(p-lo)/max(1e-12,hi-lo)*(B-T);cw=max(4,int((R-L)/len(bars)*.55))
 for i,b in enumerate(bars):
  x=X(i);col='#37d67a' if b.close>=b.open else '#ff5c6c';d.line((x,Y(b.high),x,Y(b.low)),fill=col,width=2);d.rectangle((x-cw/2,min(Y(b.open),Y(b.close)),x+cw/2,max(Y(b.open),Y(b.close))+1),fill=col)
 for label,p in [("ENTRY",meta["entry"]),("TR1",meta["targets"][0]),("TR2",meta["targets"][1]),("TR3",meta["targets"][2]),("CANCEL",meta["invalidation"])]:d.line((L,Y(p),R,Y(p)),fill='#d8dde8',width=2);d.text((R+8,Y(p)-10),label,fill='#f1f5fb',font=small)
 d.text((L,22),f"{pair} · H1 · KILLER {c['side']} · {meta['score']}/100",fill='#f1f5fb',font=font)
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
       "families":sorted(meta.get("families") or []),"family_count":len(meta.get("families") or []),"trap_review":meta.get("trap_review") or {}}
  path.parent.mkdir(parents=True,exist_ok=True)
  from journal_storage import append_text
  append_text(path, json.dumps(rec,ensure_ascii=False,separators=(",",":"))+"\n")
 except Exception: log.exception("KILLER_DIAGNOSTIC_WRITE_FAILED")
