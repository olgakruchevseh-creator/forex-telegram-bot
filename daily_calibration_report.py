"""One compact end-of-day Decision Journal calibration report.

OBSERVE_ONLY: reads journal/replay files and reports statistics. It never changes
scanner thresholds, LONG/SHORT decisions, routing, or Navigator state.
"""
from __future__ import annotations
import json, os, logging
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import config as cfg
from journal_tail import tail_jsonl, tail_jsonl_fields
log = logging.getLogger("fxbot.daily_calibration")

# Stage82 (F82-2): the report reads 12,000 candidate rows, 10,000 SENT rows and
# 12,000 replay rows. A candidate row carries context_gate, market_state,
# tf_snapshot … (8–20 KB); holding them all parsed took hundreds of MB once a
# day inside the scan. Only the fields the report reads are kept (the same
# Stage 8B projection replay_calibration and system_validation_brain use).
_DECISION_FIELDS = (
    'event_id', 'recorded_utc', 'status', 'reason', 'pair', 'side', 'source',
    'timeframe', 'session', 'entry_timing', 'residual_potential_pct',
    'confirmation_price', 'trigger_price', 'targets', 'target_source',
    'probability', 'quality', 'master_snapshot', 'calibration',
    'confirmation_families', 'final_significance_snapshot', 'observed_h1_dt',
    'h1_close_price', 'verified_h1_close_utc',
)
_REPLAY_FIELDS = (
    'decision_id', 'targets_hit_8h', 'horizons_h1', 'efficiency_3h',
    'timing_class', 'regime', 'atr_h1', 'atr_source', 'entry', 'entry_source',
    'entry_gap_atr', 'manipulation_projection_observations',
)


def _root():
    raw=os.getenv('STATE_DIR','').strip(); return Path(raw) if raw else Path(__file__).resolve().parent
def _journal(): return _root()/'decision_journal.jsonl'
def _replay(): return _root()/'decision_replay.jsonl'
def _state(): return _root()/'daily_calibration_report_state.json'
def _read_jsonl(path, limit=12000):
    return tail_jsonl(path,limit)

def _read_rows(path, limit, fields):
    return tail_jsonl_fields(path, limit, fields)

_WEEKDAY_RU=('Пн','Вт','Ср','Чт','Пт','Сб','Вс')

def _report_window(now_local, hm):
    """Stage82 (F82-3): (start_utc, end_utc] — from the previous working day's
    report time to today's. Decisions after 22:35 (the market is open until
    23:00 Amsterdam) previously fell between two calendar-day reports."""
    from datetime import timedelta
    h,m=hm
    end=now_local.replace(hour=h,minute=m,second=0,microsecond=0)
    active=set(getattr(cfg,'AUTOMATIC_ACTIVE_WEEKDAYS',(0,1,2,3,4))) or {0,1,2,3,4}
    start=end-timedelta(days=1)
    for _ in range(7):
        if start.weekday() in active: break
        start-=timedelta(days=1)
    # Wall-clock 22:35 on both days, so a DST switch inside the window is exact.
    start=start.replace(hour=h,minute=m)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)

def _in_window(raw, window):
    try:
        d=datetime.fromisoformat(str(raw).replace('Z','+00:00')); d=d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError,ValueError): return False
    return window[0] < d <= window[1]

def _window_label(window):
    zone=ZoneInfo(getattr(cfg,'LOCAL_TZ_NAME','Europe/Amsterdam'))
    a,b=(x.astimezone(zone) for x in window)
    return (f"Окно: {_WEEKDAY_RU[a.weekday()]} {a:%d.%m %H:%M} → {_WEEKDAY_RU[b.weekday()]} {b:%d.%m %H:%M} · Europe/Amsterdam")

def _dedupe(rows):
    out=[]; seen=set()
    for r in rows:
        eid=r.get('event_id') if isinstance(r,dict) else None
        if eid:
            if eid in seen: continue
            seen.add(eid)
        out.append(r)
    return out

def _load_state():
    try:return json.loads(_state().read_text(encoding='utf-8'))
    except Exception:return {}
def _save_state(v):
    p=_state(); p.parent.mkdir(parents=True,exist_ok=True); t=p.with_suffix('.tmp')
    t.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf-8'); t.replace(p)
def _local_date(raw):
    try:
        d=datetime.fromisoformat(str(raw).replace('Z','+00:00')); d=d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        return d.astimezone(ZoneInfo(getattr(cfg,'LOCAL_TZ_NAME','Europe/Amsterdam'))).date().isoformat()
    except Exception:return ''
def _pct(a,b): return f'{round(100*a/b)}%' if b else '—'
def _top(counter, n=6):
    if not counter:return '—'
    common=counter.most_common(n); shown=sum(v for _k,v in common); total=sum(counter.values())
    text=', '.join(f'{k} {v}' for k,v in common)
    return text + (f', прочие {total-shown}' if total>shown else '')
def _bucket(v):
    try:v=float(v)
    except (TypeError,ValueError):return '—'
    lo=int(v//10)*10; return f'{lo}–{min(100,lo+9)}'

def _named_bucket(v, cuts, labels):
    try:v=float(v)
    except (TypeError,ValueError):return '—'
    for i in range(len(cuts)-1):
        if cuts[i] <= v < cuts[i+1]: return labels[i]
    return labels[-1]

def _metric_eff(sent,outcomes,extract,bucket):
    groups=defaultdict(lambda:[0,0.0])
    for d in sent:
        o=outcomes.get(d.get('event_id'))
        if not o: continue
        val=extract(d)
        name=bucket(val)
        if name=='—': continue
        groups[name][0]+=1; groups[name][1]+=float(o.get('efficiency_3h') or 0)
    return ', '.join(f'{k}: n={v[0]}, eff={v[1]/v[0]*100:.0f}%' for k,v in groups.items()) or '—'

def _manipulation_summary(decisions, outcomes=None):
    latest={}
    outcomes=outcomes or {}
    for d in decisions:
        p=((d.get('calibration') or {}).get('manipulation_projection') or {}) if isinstance(d,dict) else {}
        if not isinstance(p,dict) or not p.get('confirmation_h1'): continue
        key=(str(d.get('pair') or ''),str(p.get('confirmation_h1')),str(p.get('direction') or ''))
        obs=p.get('observations') if isinstance(p.get('observations'),dict) else {}
        # Later replay (if available) reconstructs the same frozen setup from
        # closed candles; the initial signal-time snapshot is often immature.
        o=outcomes.get(d.get('event_id')) or {}
        replay_obs=o.get('manipulation_projection_observations') or {}
        if isinstance(replay_obs,dict) and replay_obs.get('closed_h1_after_confirmation') is not None:
            if int(replay_obs.get('closed_h1_after_confirmation') or 0) >= int(obs.get('closed_h1_after_confirmation') or 0):
                p=dict(p,observations=replay_obs)
                obs=replay_obs
        maturity=int(obs.get('closed_h1_after_confirmation') or 0)
        prev=latest.get(key) or {}
        prev_obs=prev.get('observations') if isinstance(prev.get('observations'),dict) else {}
        if not prev or maturity>=int(prev_obs.get('closed_h1_after_confirmation') or 0): latest[key]=p
    names=('-1','-1.5','-2','-2.25','-2.5','-4','-4.25','-4.5')
    levels={n:{'touched':0,'close_through':0,'reaction_ge_0_25_leg':0} for n in names}
    zones=Counter(); eligible=0; unobserved=0; matured=0
    for p in latest.values():
        obs=p.get('observations') if isinstance(p.get('observations'),dict) else {}
        age=int(obs.get('closed_h1_after_confirmation') or 0)
        if age: eligible+=1
        else: unobserved+=1
        if age>=8: matured+=1
        zones['primary_entered']+=int(bool(obs.get('primary_zone_entered')))
        zones['primary_completed']+=int(bool(obs.get('primary_zone_completed')))
        zones['extended_entered']+=int(bool(obs.get('extended_zone_entered')))
        zones['extended_completed']+=int(bool(obs.get('extended_zone_completed')))
        rows=obs.get('levels') if isinstance(obs.get('levels'),dict) else {}
        for n in names:
            r=rows.get(n) if isinstance(rows.get(n),dict) else {}
            levels[n]['touched']+=int(bool(r.get('touched')))
            levels[n]['close_through']+=int(bool(r.get('close_through')))
            levels[n]['reaction_ge_0_25_leg']+=int(bool(r.get('reaction_ge_0_25_leg')))
    return {'setups':len(latest),'levels':levels,'zones':dict(zones),'eligible':eligible,'unobserved':unobserved,'matured':matured}

def _level_progress_class(rec):
    """Stage50 OBSERVE_ONLY: share of the key-level→TR1 path already used at
    the confirmation price. Only a diagnostic for rows whose route progress was
    not measured; it never rewrites entry_timing."""
    try:
        side=1 if str(rec.get('side') or '').upper()=='LONG' else -1 if str(rec.get('side') or '').upper()=='SHORT' else 0
        conf=float(rec.get('confirmation_price')); trig=float(rec.get('trigger_price'))
        tr1=float((rec.get('targets') or {}).get('TR1'))
    except (TypeError,ValueError):
        return 'unknown'
    path=(tr1-trig)*side
    if not side or path<=0:
        return 'unknown'
    pct=max(0.0,(conf-trig)*side/path*100)
    late=float(getattr(cfg,'SIGNAL_INITIAL_MAX_PROGRESS_PCT',35))
    return 'early' if pct<=15 else 'timely' if pct<=late else 'late'

def _previous_cohorts(decisions, outcomes, day, lookback_days=10):
    """Show mature outcomes by original signal day, not by replay-write day.

    Especially Friday entries usually mature after the weekend.  They were
    invisible forever in the one-shot, same-day report without this section.
    """
    from datetime import date
    try:
        today=date.fromisoformat(day)
    except ValueError:
        return 'Дозревшие SENT предыдущих дней: —'
    grouped=defaultdict(list)
    for rec in decisions:
        if rec.get('status') != 'SENT':
            continue
        created=_local_date(rec.get('recorded_utc'))
        if not created or created>=day:
            continue
        try:
            age=(today-date.fromisoformat(created)).days
        except ValueError:
            continue
        if 1<=age<=lookback_days:
            grouped[created].append(rec)
    if not grouped:
        return 'Дозревшие SENT предыдущих дней: —'
    lines=[]
    for created, rows in sorted(grouped.items(), reverse=True):
        mature=[outcomes[r.get('event_id')] for r in rows if r.get('event_id') in outcomes]
        hits=Counter()
        for o in mature:
            for name, hit in (o.get('targets_hit_8h') or {}).items():
                if name in ('TR1','TR2','TR3'):
                    hits[name+'_known']+=1
                    hits[name]+=int(bool(hit))
        lines.append(f"{created}: replay {len(mature)}/{len(rows)} · " +
            ' · '.join(f"{t} {hits[t]}/{hits[t+'_known']}" for t in ('TR1','TR2','TR3')))
    return 'Дозревшие SENT предыдущих дней (окно 10 дней, дата исходного сигнала): ' + ' ; '.join(lines)

def _report(day, window=None):
    sent_history=_read_rows(_journal().with_name('decision_sent_history.jsonl'),10000,_DECISION_FIELDS)
    candidate_history=_read_rows(_journal(),12000,_DECISION_FIELDS)
    candidate_ids={r.get('event_id') for r in candidate_history if r.get('event_id')}
    # SENT rows already present in the main tail are not technical duplicates.
    joined=candidate_history+[r for r in sent_history if r.get('event_id') not in candidate_ids]
    all_recent_decisions=_dedupe(joined)
    if window is not None:
        raw_decisions=[r for r in joined if _in_window(r.get('recorded_utc'),window)]
    else:
        raw_decisions=[r for r in joined if _local_date(r.get('recorded_utc'))==day]
    decisions=_dedupe(raw_decisions)
    outcomes_all=_read_rows(_replay(),12000,_REPLAY_FIELDS)
    outcomes={r.get('decision_id'):r for r in outcomes_all if r.get('decision_id')}
    counts=Counter(r.get('status','?') for r in decisions)
    raw_counts=Counter(r.get('status','?') for r in raw_decisions)
    unique_counts=Counter()
    for status in ('ALLOWED','BLOCKED','MASTER_CONFIRMED','SENT'):
        unique_counts[status]=len({r.get('event_id') for r in decisions if r.get('status')==status and r.get('event_id')})
    sent=[r for r in decisions if r.get('status')=='SENT']
    sent_timing=Counter(r.get('entry_timing') or 'unknown' for r in sent)
    level_timing=Counter(_level_progress_class(r) for r in sent if (r.get('entry_timing') or 'unknown')=='unknown')
    sent_out=[outcomes.get(r.get('event_id')) for r in sent if outcomes.get(r.get('event_id'))]
    target=Counter(); only3=0; mfe=[]; mae=[]; mfe3=[]; mae3=[]; timing=Counter(); by_pair=defaultdict(list); by_src=defaultdict(list); by_tf=defaultdict(list); by_reg=defaultdict(list); by_session=defaultdict(list)
    for d in sent:
        o=outcomes.get(d.get('event_id'))
        if not o: continue
        hits=o.get('targets_hit_8h') or {}
        for t in ('TR1','TR2','TR3'):
            if t in hits: target[t]+=int(bool(hits[t])); target[t+'_known']+=1
        # Stage52: the «до 8 закрытых H1» line holds ONLY 8H windows. A 3H
        # fallback mixed shorter windows into the same average (and n=).
        h=(o.get('horizons_h1') or {}).get('8') or {}
        if h:
            mfe.append(float(h.get('mfe_atr') or 0)); mae.append(float(h.get('mae_atr') or 0))
        elif (o.get('horizons_h1') or {}).get('3'):
            only3+=1
        h3=(o.get('horizons_h1') or {}).get('3') or {}
        if h3:
            mfe3.append(float(h3.get('mfe_atr') or 0)); mae3.append(float(h3.get('mae_atr') or 0))
        timing[d.get('entry_timing') or o.get('timing_class') or 'unknown']+=1
        for key,val in ((by_pair,d.get('pair') or '—'),(by_src,d.get('source') or '—'),(by_tf,d.get('timeframe') or '—'),(by_reg,o.get('regime') or '—'),(by_session,d.get('session') or '—')): key[val].append(o)
    pending=len(sent)-len(sent_out)
    # Reveal the inputs behind extreme MAE without inferring a trade loss.
    mae_peak = None
    for d in sent:
        out = outcomes.get(d.get('event_id')) or {}
        h = (out.get('horizons_h1') or {}).get('8') or (out.get('horizons_h1') or {}).get('3') or {}
        if not h: continue
        try:
            value = float(h.get('mae_atr'))
        except (ValueError, TypeError): continue
        if not (value >= 0 and value < float('inf')): continue
        if mae_peak is None or value > mae_peak[0]:
            mae_peak = value, d, out, float(h.get('mfe_atr') or 0), ('8H' if (out.get('horizons_h1') or {}).get('8') else '3H')
    target_coverage=Counter(t for r in sent for t in (r.get('targets') or {}) if t in ('TR1','TR2','TR3'))
    residual=[float(r['residual_potential_pct']) for r in sent if r.get('residual_potential_pct') is not None]
    blocks=[r for r in decisions if r.get('status')=='BLOCKED']
    final_block_count=sum(str(r.get('reason') or '').startswith('final_') for r in blocks)
    useful=wrong=ambiguous=block_pending=0; block_reasons=Counter(); wrong_reasons=Counter()
    # Time-expired or not-closed H1 is a mandatory safety gate. Favorable
    # subsequent excursion does NOT prove an actionable missed trade.
    h1_guard_reasons = {
        'unified_h1_not_fresh', 'unified_h1_not_closed',
        'unified_h1_insufficient', 'unified_h1_time_invalid',
    }
    h1_guard_total = sum(str(r.get('reason') or '') in h1_guard_reasons for r in blocks)
    h1_guard_proxy_favorable = 0
    # A correlated-USD veto is legitimate risk control. Its *forensic* value
    # depends on knowing which active route was present at the exact decision.
    usd_correlation_blocks = [r for r in blocks
                              if r.get('reason') == 'final_significance_correlated_usd_exposure']
    captured_usd_routes = [((r.get('final_significance_snapshot') or {}).get('correlated_route_snapshot') or {})
                           for r in usd_correlation_blocks]
    usd_route_captured = [r for r in captured_usd_routes if r.get('status') == 'CAPTURED' and r.get('pair')]
    usd_counterpart_counts = Counter(r['pair'] for r in usd_route_captured)
    # Coarse *situations*, not independent detector events; multiple real
    # setups per pair/source/H1 are intentionally merged only for diagnostics.
    block_cohorts = {(r.get('pair'), r.get('side'), r.get('source'), r.get('observed_h1_dt'))
                     for r in blocks if r.get('pair') and r.get('side') and
                     r.get('source') and r.get('observed_h1_dt')}
    for d in blocks:
        block_reasons[d.get('reason') or 'unknown']+=1
        o=outcomes.get(d.get('event_id'))
        if not o:
            block_pending+=1
            continue
        h=(o.get('horizons_h1') or {}).get('3') or {}
        mf=float(h.get('mfe_atr') or 0); ma=float(h.get('mae_atr') or 0)
        if mf < .35 or ma > mf: useful+=1
        elif mf >= .75 and mf > ma:
            wrong+=1; wrong_reasons[d.get('reason') or 'unknown']+=1
            if str(d.get('reason') or '') in h1_guard_reasons:
                h1_guard_proxy_favorable += 1
        else: ambiguous+=1
    def _eff8(v):
        # Stage50: same 8H window as the «MFE/MAE (до 8 закрытых H1)» line.
        h=(v.get('horizons_h1') or {}).get('8') or {}
        f=float(h.get('mfe_atr') or 0); a=float(h.get('mae_atr') or 0)
        return f/(f+a) if f+a>0 else None
    def group_line(name, groups):
        scored=[]
        for k,vals in groups.items():
            if not vals: continue
            eff=sum(float(v.get('efficiency_3h') or 0) for v in vals)/len(vals)
            e8=[x for x in (_eff8(v) for v in vals) if x is not None]
            scored.append((len(vals),eff,k,(sum(e8)/len(e8) if e8 else None)))
        scored.sort(key=lambda x:(x[0],x[1]),reverse=True)
        return f'{name}: ' + (', '.join(f'{k} n={n} eff3H={eff*100:.0f}%' + (f'/8H={e8*100:.0f}%' if e8 is not None else '')
                                        for n,eff,k,e8 in scored[:3]) if scored else '—')
    cal=defaultdict(lambda:[0,0.0]); qcal=defaultdict(lambda:[0,0.0])
    for d in sent:
        o=outcomes.get(d.get('event_id'))
        if not o: continue
        if d.get('probability') is not None:
            b=_bucket(d['probability']); cal[b][0]+=1; cal[b][1]+=float(o.get('efficiency_3h') or 0)
        # Source quality and probability are independent: a module can report
        # the first but not the second (especially ZigZag/structure sources).
        if d.get('quality') is not None:
            qb=_bucket(d['quality']); qcal[qb][0]+=1; qcal[qb][1]+=float(o.get('efficiency_3h') or 0)
    caltxt=', '.join(f'{k}: n={v[0]}, факт-eff {v[1]/v[0]*100:.0f}%' for k,v in sorted(cal.items())) or '—'
    qcaltxt=', '.join(f'{k}: n={v[0]}, факт-eff {v[1]/v[0]*100:.0f}%' for k,v in sorted(qcal.items())) or '—'
    master_ranges=_metric_eff(sent,outcomes,lambda d:(d.get('master_snapshot') or {}).get('quality'),lambda v:_named_bucket(v,(0,78,81,85,101),('<78','78–80','81–84','85+','85+')))
    killer_sent=[r for r in sent if str(r.get('source') or '').strip().lower()=='killer']
    killer_scored=[r for r in killer_sent if (r.get('calibration') or {}).get('killer_score') is not None]
    killer_ranges=_metric_eff(killer_sent,outcomes,lambda d:(d.get('calibration') or {}).get('killer_score'),lambda v:_named_bucket(v,(0,84,87,91,101),('<84','84–86','87–90','91+','91+')))
    if not killer_sent:
        killer_ranges=f'— (отправленных Killer 0/{len(sent)}; кандидаты Killer не равны SENT)'
    elif not killer_scored:
        killer_ranges=f'— (отправлено Killer {len(killer_sent)}, но балл отсутствует в исходных SENT-карточках)'
    else:
        killer_ranges+=f' · отправленных Killer {len(killer_sent)}/{len(sent)} · балл сохранён {len(killer_scored)}/{len(killer_sent)}'

    progress_ranges=_metric_eff(sent,outcomes,lambda d:(d.get('calibration') or {}).get('progress_pct'),lambda v:_named_bucket(v,(0,20,35,45,101),('0–19%','20–34%','35–44%','45%+','45%+')))
    strength_ranges=_metric_eff(sent,outcomes,lambda d:(d.get('calibration') or {}).get('directed_strength_gap'),lambda v:_named_bucket(v,(-99,0,.03,.05,.12,99),('<0','0–0.02','0.03–0.04','0.05–0.11','≥0.12','≥0.12')))
    family_counts=[int(((r.get('confirmation_families') or {}).get('independent_family_count') or 0)) for r in sent]
    source_counts=[int(((r.get('confirmation_families') or {}).get('source_count') or 0)) for r in sent]
    unclassified_counts=[int(((r.get('confirmation_families') or {}).get('unclassified_source_count') or 0)) for r in sent]
    master_family_counts=[int((r['master_snapshot']).get('independent_family_count') or 0) for r in sent if (r.get('master_snapshot') or {}).get('independent_family_count') is not None]
    missing_tf=sum(not r.get('timeframe') for r in sent)
    manip=_manipulation_summary(decisions,outcomes)
    manip_levels=manip.get('levels') or {}
    manip_zones=manip.get('zones') or {}
    def _mh(name): return int(((manip_levels.get(name) or {}).get('touched') or 0))
    problems=[]
    if wrong: problems.append(f'proxy-благоприятных отказов {wrong} (не доказанные ошибки)')
    if ambiguous: problems.append(f'неоднозначных блокировок {ambiguous}')
    if block_pending: problems.append(f'BLOCKED ещё не созрели для replay {block_pending}')
    late=sum(v for k,v in timing.items() if k=='late')
    if late: problems.append(f'поздних входов {late}')
    if pending: problems.append(f'ещё не созрели для replay {pending}')
    if not problems: problems=['явных систематических проблем по доступной выборке не выявлено']
    report = '\n'.join([
      '━━━━━━━━━━━━━━━━━━','📊 DAILY CALIBRATION · OBSERVE_ONLY','━━━━━━━━━━━━━━━━━━',(f'Дата: {day} · {_window_label(window)}' if window is not None else f'Дата: {day} · Europe/Amsterdam'),'',
      f"Воронка (уникальные решения): CONTEXT_ALLOWED {counts['ALLOWED']} · MASTER_ПОДТВЕРЖДЕНО {counts['MASTER_CONFIRMED']} · SENT {counts['SENT']}",
      f"ЗАБЛОКИРОВАНО: {counts['BLOCKED']} уникальных решений",
      f'Блокировки по этапам: контекст {len(blocks)-final_block_count} · финальные фильтры {final_block_count}',
      (f"Технические повторные записи от повторных сканов: {len(raw_decisions)-len(decisions)}" if len(raw_decisions)>len(decisions) else "Технические повторные записи: 0"),
      f'Фактический replay SENT: {len(sent_out)} · ещё без полного окна: {pending}',
      _previous_cohorts(all_recent_decisions, outcomes, day),
      f"TR1: {target['TR1']}/{target['TR1_known']} · TR2: {target['TR2']}/{target['TR2_known']} · TR3: {target['TR3']}/{target['TR3_known']}",
      f"Покрытие целей в журнале SENT: TR1 {target_coverage['TR1']}/{len(sent)} · TR2 {target_coverage['TR2']}/{len(sent)} · TR3 {target_coverage['TR3']}/{len(sent)} (0/0 выше = нет проверенных данных)",
      f"Манипуляционная проекция: {manip.get('setups',0)} сетапов · касания -1/-1.5/-2/-2.25/-2.5: {_mh('-1')}/{_mh('-1.5')}/{_mh('-2')}/{_mh('-2.25')}/{_mh('-2.5')}",
      f"Дальняя зона -4/-4.25/-4.5: {_mh('-4')}/{_mh('-4.25')}/{_mh('-4.5')} · входов в -2…-2.5: {manip_zones.get('primary_entered',0)} · в -4…-4.5: {manip_zones.get('extended_entered',0)}",
      f"Наблюдение проекций: ≥1 закрытой H1 {manip.get('eligible',0)}/{manip.get('setups',0)} · ≥8 H1 {manip.get('matured',0)} · без последующей H1 {manip.get('unobserved',0)}",
      (f"MFE (8 закрытых H1): {sum(mfe)/len(mfe):.2f} ATR · MAE: {sum(mae)/len(mae):.2f} ATR · n={len(mfe)}" if mfe else 'MFE/MAE (8 H1): пока нет зрелых replay-данных')
      + (f" · ещё только 3H: {only3}" if only3 else ''),
      f"MFE/MAE (первые 3 H1): {sum(mfe3)/len(mfe3):.2f} / {sum(mae3)/len(mae3):.2f} ATR · n={len(mfe3)}" if mfe3 else 'MFE/MAE (первые 3 H1): —',
      (f"Пик MAE (replay): {mae_peak[0]:.2f} ATR · {mae_peak[1].get('pair') or '—'} · окно {mae_peak[4]} · MFE того же сценария {mae_peak[3]:.2f} ATR · "
       f"ATR={mae_peak[2].get('atr_h1','—')} · вход={mae_peak[2].get('entry','—')} · "
       f"ATR={mae_peak[2].get('atr_source') or 'СТАРЫЙ_ФОРМАТ'} · "
       f"вход={mae_peak[2].get('entry_source') or 'СТАРЫЙ_ФОРМАТ'} · "
       f"|вход−H1|={mae_peak[2].get('entry_gap_atr') if mae_peak[2].get('entry_gap_atr') is not None else '—'} ATR"
       if mae_peak else 'Пик MAE: —'),
      (f"Сценарий пиковой MAE: id={mae_peak[1].get('event_id') or '—'} · "
       f"{mae_peak[1].get('source') or '—'} {mae_peak[1].get('side') or '—'} · "
       f"TF={mae_peak[1].get('timeframe') or 'не указан'} · "
       f"опорная H1 (время открытия)={mae_peak[1].get('observed_h1_dt') or '—'} · "
       f"H1-close={mae_peak[1].get('h1_close_price') if mae_peak[1].get('h1_close_price') is not None else '—'} · "
       f"проверенное закрытие H1={mae_peak[1].get('verified_h1_close_utc') or '—'}"
       if mae_peak else 'Сценарий пиковой MAE: —'),
      f"Вход SENT: early {sent_timing['early']} · timely {sent_timing['timely']} · late {sent_timing['late']} · неизвестно {sent_timing['unknown']}" + (f" · residual avg {sum(residual)/len(residual):.0f}%" if residual else '')
      + (f" · из неизвестных по пути ключевой уровень→TR1: early {level_timing['early']} · timely {level_timing['timely']} · late {level_timing['late']} · нет уровней {level_timing['unknown']}" if level_timing else ''),
      'eff3H/8H = MFE/(MFE+MAE) за первые 3 / 8 закрытых H1; Quality/Probability/Master/Strength ranges ниже — eff3H.','',
      group_line('Пары',by_pair),group_line('Модули',by_src),group_line('TF',by_tf),group_line('Режим',by_reg),group_line('Сессии',by_session),'',
      f'Блокировки (уникальные stage-решения, 3H proxy): неблагоприятные {useful} · proxy-благоприятные {wrong} · неоднозначные {ambiguous} · ещё не созрели {block_pending} · причины: {_top(block_reasons)}',
      f'Proxy-благоприятные отказы (не доказанные ошибки фильтра) по причинам: {_top(wrong_reasons)}',
      f'Аудит USD-экспозиции: блокировок {len(usd_correlation_blocks)} · подтверждённых снимков конфликтующих маршрутов {len(usd_route_captured)}/{len(usd_correlation_blocks)} · пары-источники: {_top(usd_counterpart_counts, 4)} (старые записи могли не содержать снимков)',
      (f"Аудит H1: запретов по возрасту/закрытию {h1_guard_total}; из proxy-благоприятных "
       f"{h1_guard_proxy_favorable} — НЕ доказанные ошибки; групп пара/сторона/модуль/H1 {len(block_cohorts)}"),
      f'Quality → факт: {qcaltxt}',f'Probability → факт: {caltxt}',
      f'Master ranges: {master_ranges}',f'KILLER ranges: {killer_ranges}',
      f'Progress ranges: {progress_ranges}',f'Strength ranges: {strength_ranges}',
      (f'Подтверждения модулей: avg источников {sum(source_counts)/len(source_counts):.1f} · независимых семейств {sum(family_counts)/len(family_counts):.1f} · неклассифицированных {sum(unclassified_counts)}' if source_counts else 'Подтверждения модулей: —'),
      (f'Семейства Master: avg {sum(master_family_counts)/len(master_family_counts):.1f} · снимков {len(master_family_counts)}/{len(sent)}' if master_family_counts else f'Семейства Master: нет снимков · 0/{len(sent)}'),
      f'Снимки целей: Navigator {sum(r.get("target_source")=="navigator_snapshot" for r in sent)}/{len(sent)} · источник/контекст {sum(r.get("target_source")=="source_or_context" for r in sent)}/{len(sent)} · неопубликованы/старый формат {sum(r.get("target_source") not in ("navigator_snapshot","source_or_context") for r in sent)}/{len(sent)} (Navigator и источник/контекст — альтернативные источники опубликованных TR)',
      f'Таймфрейм события неизвестен: {missing_tf}/{len(sent)} (контракт TF источника не доказывает TF события)',
      f"Контроль: {'; '.join(problems)}",'',
      'Proxy-благоприятный отказ не является доказанной ошибкой фильтра. Количество stage-решений не равно числу сделок.',
      'Подтверждения модулей, семейства Master и порог 5 семейств Killer — разные измерения; неизвестный TF не приравнивается к D1/H4.',
      'OBSERVE_ONLY: отчёт ничего автоматически не меняет в торговой логике, порогах, ЛОНГ/ШОРТ или Navigator.'
    ])
    if window is not None:
        try:
            import entry_modules
            own_section = '\n'.join(entry_modules.report_lines(*window))
            if own_section:
                report += '\n\n' + own_section
        except Exception:
            log.exception('ENTRY_MODULES_REPORT_SKIPPED')
    try:
        import module_funnel
        funnel_section = (module_funnel.daily_digest(day, window=window) if window is not None
                          else module_funnel.daily_digest(day))
        if funnel_section:
            report += '\n\n' + funnel_section
    except Exception:
        log.exception('MODULE_FUNNEL_REPORT_SKIPPED')
    try:
        import killer_audit
        killer_section = (killer_audit.daily_digest(day, window=window) if window is not None
                          else killer_audit.daily_digest(day))
        if killer_section:
            # The caller _send_parts() uses briefing.split_telegram(), so
            # keeping the separate KILLER audit is safe even when the combined
            # text exceeds 4096 characters. Previously this silently dropped
            # the complete KILLER section on high-volume market days.
            report += '\n\n' + killer_section
    except Exception:
        log.exception('KILLER_DAILY_REPORT_SKIPPED')
    return report

def pending_reports(now_utc=None):
    if not getattr(cfg,'DAILY_CALIBRATION_REPORT_ENABLED',True): return []
    now=(now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo(getattr(cfg,'LOCAL_TZ_NAME','Europe/Amsterdam')))
    h,m=getattr(cfg,'DAILY_CALIBRATION_REPORT_HM',(22,35)); day=now.date().isoformat(); state=_load_state()
    if now.weekday()>=5 or (now.hour,now.minute)<(h,m) or state.get('last_sent')==day:return []
    window=_report_window(now,(h,m)) if getattr(cfg,'STAGE82_DAILY_REPORT_SESSION_WINDOW',True) else None
    return [(f'daily_calibration:{day}',_report(day,window))]
def mark_report_sent(report_id):
    state=_load_state(); state['last_sent']=report_id.split(':',1)[1]; _save_state(state)
