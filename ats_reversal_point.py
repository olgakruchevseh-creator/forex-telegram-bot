"""ATS Reversal Point — событийный поиск подтверждённых точек разворота.

Это собственная реализация логики reversal-point, а не копия закрытого индикатора ATS.
Кандидаты ведутся внутри; Telegram получает только подтверждённый разворот.
"""
from __future__ import annotations
from score_wording_28d import score_line
import io, json, logging, os, hashlib, statistics
from dataclasses import asdict, dataclass
from pathlib import Path
import config as cfg
import stage27a_event_integrity as stage27a
import ohlc_movement
import pullback_regime
from analysis import analyze_tf, atr, closed_candles, split_pair, zigzag
from chart_snapshot import freeze_by_tf

log=logging.getLogger('fxbot.ats_reversal')
TF_MINUTES={'D1':1440,'H4':240,'H1':60,'M15':15,'M5':5}
_LAST_CHART_CARDS={}

@dataclass
class Setup:
    id:str; symbol:str; side:str; extreme:float; trigger:float; created_dt:str
    age:int=0; last_dt:str=''; sent:bool=False; invalid:bool=False
    wick_anomaly:float=0.0; rejection_class:str='ОБЫЧНЫЙ REJECTION'
    structure:float=0.0; trigger_kind:str='STRUCTURE'

def _path():
    root=os.getenv('STATE_DIR','').strip()
    return (Path(root) if root else Path(__file__).resolve().parent)/'ats_reversal_state.json'
def _load():
    try: return json.loads(_path().read_text())
    except (OSError,ValueError): return {}
def _save(x):
    p=_path(); p.parent.mkdir(parents=True,exist_ok=True); t=p.with_suffix('.tmp')
    t.write_text(json.dumps(x,ensure_ascii=False,indent=2)); t.replace(p)
def _bars(by_tf,tf): return closed_candles(by_tf.get(tf) or [],TF_MINUTES[tf])
def _bias(tf,bars):
    v=analyze_tf(tf,tf,bars) if len(bars)>=25 else None
    return v.bias if v else 0

def _candidate(symbol,h4,h1):
    if len(h1)<35 or len(h4)<25: return None
    c=h1[-1]; av=atr(h1,14)
    if av<=0:return None
    piv=zigzag(h1[:-1],float(cfg.ZIGZAG_PCT.get('H1',.18)),int(cfg.ZIGZAG_MIN_BARS))[-8:]
    highs=[p.price for p in piv if p.kind=='high']; lows=[p.price for p in piv if p.kind=='low']
    if not highs or not lows:return None
    wick_up=c.high-max(c.open,c.close); wick_dn=min(c.open,c.close)-c.low
    body=abs(c.close-c.open)
    buf=av*getattr(cfg,'ATS_REVERSAL_SWEEP_ATR',.08)
    wick_need=max(body*getattr(cfg,'ATS_REVERSAL_WICK_BODY_RATIO',1.25),av*.18)
    # Kangaroo-style context: compare the rejection wick with the normal H1 wick
    # distribution.  It is a quality feature only, never a standalone signal.
    sample=h1[-int(getattr(cfg,'ATS_REVERSAL_WICK_CONTEXT_BARS',20))-1:-1]
    prior_wicks=[]
    for b in sample:
        prior_wicks.extend((b.high-max(b.open,b.close), min(b.open,b.close)-b.low))
    typical_wick=statistics.median([w for w in prior_wicks if w>=0]) if prior_wicks else 0.0
    look=int(getattr(cfg,'ATS_REVERSAL_TRIGGER_LOOKBACK',5)); prior=h1[-look-1:-1]
    side=None; extreme=trigger=0.0; selected_wick=0.0
    stage33=getattr(cfg,'STAGE33_ATS_TRUE_EXTREME',True)
    hp=max((p for p in piv if p.kind=='high'),key=lambda p:p.price)
    lp=min((p for p in piv if p.kind=='low'),key=lambda p:p.price)
    # Stage33: ZigZag pivots need 3 bars on the right, so the last bars before
    # the sweep are NOT in `highs`. Without this check a bar could "sweep" an
    # old pivot while staying below a fresher high: the card then called a
    # non-extreme the reversal point and put invalidation inside the move.
    after_hp=h1[hp.index+1:-1]; after_lp=h1[lp.index+1:-1]
    true_high=(not stage33) or not after_hp or c.high>max(x.high for x in after_hp)
    true_low=(not stage33) or not after_lp or c.low<min(x.low for x in after_lp)
    def _window(pidx):
        # Stage33: trigger = internal structure formed AFTER the swept pivot
        # (max `look` bars). Older bars belong to the leg that built the pivot.
        if not stage33: return prior
        w=h1[max(pidx+1,len(h1)-1-look):-1]
        return w or prior
    if c.high>max(highs)+buf and c.close<max(highs) and wick_up>=wick_need and true_high:
        side='SHORT'; extreme=c.high; trigger=min(x.low for x in _window(hp.index)); selected_wick=wick_up
    elif c.low<min(lows)-buf and c.close>min(lows) and wick_dn>=wick_need and true_low:
        side='LONG'; extreme=c.low; trigger=max(x.high for x in _window(lp.index)); selected_wick=wick_dn
    if not side:return None
    structure=trigger; trigger_kind='STRUCTURE'
    if getattr(cfg,'STAGE71_ATS_REJECTION_BAR_TRIGGER',True):
        # Stage71 (C70-1): the structure level (extreme of the pullback after
        # the swept pivot) sat a median 1.8 ATR from the sweep close and had to
        # be closed through within 2 H1 — 0 of 46 replay candidates made it.
        # The classic confirmation of a rejection (kangaroo-tail) bar is a
        # close beyond the OPPOSITE edge of that bar; it is used when it is
        # nearer than the structure level. The structure level stays on the
        # card as the next milestone.
        bar_level=c.low if side=='SHORT' else c.high
        if (side=='SHORT' and bar_level>trigger) or (side=='LONG' and bar_level<trigger):
            trigger=bar_level; trigger_kind='REJECTION_BAR'
    # Разворот должен иметь смысл относительно H4: не принимаем сигнал,
    # если H4 уже движется в новую сторону — это скорее продолжение, не reversal point.
    wanted=1 if side=='LONG' else -1
    if _bias('H4',h4)==wanted:return None
    precision=3 if 'JPY' in symbol else 5
    sid=f'{symbol}|{side}|{c.dt}|{extreme:.{precision}f}'
    anomaly=(selected_wick/typical_wick) if typical_wick>0 else 0.0
    strong_at=float(getattr(cfg,'ATS_REVERSAL_WICK_ANOMALY_RATIO',1.8))
    rejection='ЭКСТРЕМАЛЬНЫЙ KANGAROO REJECTION' if anomaly>=strong_at else ('СИЛЬНЫЙ REJECTION' if anomaly>=1.25 else 'ОБЫЧНЫЙ REJECTION')
    return Setup(sid,symbol,side,extreme,trigger,c.dt,last_dt=c.dt,wick_anomaly=round(anomaly,2),rejection_class=rejection,
                 structure=structure,trigger_kind=trigger_kind)

def _confirm(s,h4,h1,m15,m5,strength,by_tf=None):
    """Confirm an ATS setup on a *later closed H1 candle*.

    M15/M5 are auxiliary evidence only.  They may strengthen or veto a weak
    microstructure picture, but can never independently release an ATS card.
    """
    if s.sent or s.invalid or len(h1) < 20:return None
    c=h1[-1]
    if c.dt<=s.created_dt or c.dt==s.last_dt:return None
    av=atr(h1,14)
    if av<=0:return None
    max_h1=int(getattr(cfg,'ATS_REVERSAL_MAX_H1_BARS',2))
    inv=av*getattr(cfg,'ATS_REVERSAL_INVALIDATION_ATR',.12)
    if getattr(cfg,'STAGE33_ATS_WALK_ALL_BARS',True):
        # Stage33: check EVERY closed H1 since the last scan. Old code saw only
        # h1[-1]: a restart/missed scan hid an invalidating close and let the
        # 3rd bar pass as "age 2". Age = real H1 bars after the sweep bar.
        fresh=[b for b in h1 if b.dt>max(s.last_dt or '',s.created_dt)]
        s.last_dt=c.dt; s.age=len([b for b in h1 if b.dt>s.created_dt])
        if s.age>max_h1: s.invalid=True; return None
        for b in fresh:
            # A deeper extreme than the frozen one (beyond the buffer) means
            # this was not the reversal point; a new candidate may replace it.
            if (s.side=='LONG' and (b.close<s.extreme-inv or b.low<s.extreme-inv)) or \
               (s.side=='SHORT' and (b.close>s.extreme+inv or b.high>s.extreme+inv)):
                s.invalid=True; return None
    else:
        s.last_dt=c.dt; s.age+=1
        if s.age>max_h1: s.invalid=True; return None
        if (s.side=='LONG' and c.close<s.extreme-inv) or (s.side=='SHORT' and c.close>s.extreme+inv):
            s.invalid=True; return None
    wanted=1 if s.side=='LONG' else -1

    # H1 owns the structural confirmation.  Trigger is the internal H1 level
    # frozen when the sweep candidate was created; a close through it prevents
    # an intrabar M15 poke from becoming a standalone signal.
    broken=(c.close>s.trigger and c.close>c.open) if wanted>0 else (c.close<s.trigger and c.close<c.open)
    body_atr=abs(c.close-c.open)/av
    if not broken or body_atr<getattr(cfg,'ATS_REVERSAL_CONFIRM_BODY_ATR',.12):return None
    # Stage33: distance from the confirmation close to invalidation beyond the
    # extreme. A reversal confirmed 3+ ATR away from its own point is a chase.
    risk_atr=(abs(c.close-s.extreme)+inv)/av
    if risk_atr>float(getattr(cfg,'ATS_REVERSAL_MAX_RISK_ATR',3.0)):
        log.info('ATS_RISK_WIDE %s %s risk=%.2fATR dt=%s',s.symbol,s.side,risk_atr,c.dt)
        if getattr(cfg,'STAGE33_ATS_RISK_GATE',False):
            s.invalid=True; return None
    # Stage31 audit: the close through the frozen H1 trigger IS the structural
    # confirmation. Additionally demanding that the whole H1 bias already
    # points the new way 1-2 bars after a fresh extreme was contradictory:
    # replay showed 0/186 candidates confirmed (28 of 28 trigger breaks died
    # here). By default an opposite H1 bias no longer vetoes (flag
    # ATS_VETO_OPPOSITE_H1_BIAS); Stage32 A2 lowers the score instead.
    h1_bias=_bias('H1',h1)
    if getattr(cfg,'ATS_REQUIRE_H1_BIAS_FLIP',False):
        if h1_bias!=wanted:return None
    elif h1_bias==-wanted and getattr(cfg,'ATS_VETO_OPPOSITE_H1_BIAS',False):return None

    # M15/M5 are confirmation-only.  Require no explicit opposite micro bias;
    # reward aligned M15, but never create direction from it.
    m15_bias=_bias('M15',m15) if len(m15)>=25 else 0
    m5_bias=_bias('M5',m5) if len(m5)>=25 else 0
    if m15_bias==-wanted or m5_bias==-wanted:return None

    # Reuse the project-wide pullback/range classifier so ATS cannot maintain a
    # private definition of a correction.  This is context, not direction.
    d1=_bars(by_tf or {},'D1') if by_tf else []
    d1_bias=_bias('D1',d1) if d1 else 0
    h4_bias=_bias('H4',h4)
    pb=pullback_regime.classify(s.symbol,wanted,d1_bias,h4_bias,by_tf or {})

    # Global anti-late geometry is mandatory for every new H1-confirmed entry.
    early=ohlc_movement.early_entry_check(by_tf or {},wanted)
    if not early.get('allow',True):return None

    base,quote=split_pair(s.symbol); gap=strength.get(base,0)-strength.get(quote,0)
    if getattr(cfg,'STAGE33_ATS_STRENGTH_NEEDS_DATA',True):
        # Stage33: gap==0 from missing data used to earn +6 ("gap>=0").
        have=base in strength and quote in strength
        strength_ok=have and gap*wanted>=float(getattr(cfg,'ATS_REVERSAL_MIN_STRENGTH_GAP',.05))
    else:
        strength_ok=gap>=0 if wanted>0 else gap<=0
    rejection_bonus=3 if s.rejection_class.startswith('ЭКСТРЕМАЛЬНЫЙ') else (1 if s.rejection_class.startswith('СИЛЬНЫЙ') else 0)
    micro_bonus=2 if m15_bias==wanted else 0
    if getattr(cfg,'STAGE32_ATS_H1_BIAS_SCORE',True):
        # Stage32 A2: the fixed +5 was the old aligned-H1 bonus; after stage31
        # it was paid even against H1 (91/87 for both cases).
        h1_points=5 if h1_bias==wanted else (0 if h1_bias==0 else -6)
    else:
        h1_points=5
    score=76 + (6 if strength_ok else 0) + h1_points + (4 if h4_bias==0 else 0) + rejection_bonus + micro_bonus
    score=min(94,score)
    # Stage34: the old floor of 70 lifted weak reversals (score 70 -> conf 70, not 66).
    conf=min(91,score-4) if getattr(cfg,'STAGE34_ATS_NO_CONF_FLOOR',True) else max(70,min(91,score-4))
    return {'symbol':s.symbol,'side':s.side,'extreme':s.extreme,'trigger':s.trigger,'close':c.close,'dt':c.dt,
            'trigger_kind':getattr(s,'trigger_kind','STRUCTURE'),'structure':float(getattr(s,'structure',0.0) or 0.0),
            'quality':score,'confidence':conf,'gap':gap,'strength_ok':strength_ok,'tf':'H1',
            'wick_anomaly':s.wick_anomaly,'rejection_class':s.rejection_class,
            'pullback_mode':pb.mode,'pullback_bars':pb.bars,'pullback_move_atr':pb.move_atr,
            'pullback_efficiency':pb.efficiency,'market_regime':pb.regime,
            'm15_bias':m15_bias,'m5_bias':m5_bias,'h1_bias':h1_bias,'early_reason':early.get('reason','ok'),
            'invalidation':s.extreme-inv if wanted>0 else s.extreme+inv,'risk_atr':round(risk_atr,2),
            'confirm_bar':s.age}

def _h1_bias_line(e):
    w=1 if e['side']=='LONG' else -1; b=int(e.get('h1_bias') or 0)
    if b==w: return "H1-уклон: ЗА"
    if b==0: return "H1-уклон: НЕЙТРАЛЬНО"
    return "H1-уклон: ПРОТИВ (разворот раньше смены уклона H1, балл снижен)"

def _micro_line(e):
    w=1 if e['side']=='LONG' else -1
    m15=int(e.get('m15_bias') or 0); m5=int(e.get('m5_bias') or 0)
    if getattr(cfg,'STAGE32_ATS_MICRO_WORDING',True):
        if -w in (m15,m5): word='ПРОТИВ'
        elif w in (m15,m5): word='СОГЛАСОВАНО'
        else: word='НЕЙТРАЛЬНО (не против)'
    else:
        word='СОГЛАСОВАНО' if m15 in (0,w) and m5 in (0,w) else 'НЕЙТРАЛЬНО'
    return f"M15/M5: {word} · только подтверждение"

def _rejection_bar(e): return e.get('trigger_kind')=='REJECTION_BAR'
def _trigger_lines(e):
    """Stage71: say honestly which level released the card."""
    if _rejection_bar(e):
        out=[f"Подтверждение: закрытая {e['tf']}-свеча за краем sweep-свечи (пробой rejection-свечи)"]
        if 'invalidation' in e:
            out.append(f"Край sweep-свечи (trigger): {_price(e['symbol'],e['trigger'])}")
            if e.get('structure'):
                out.append(f"Следующая отметка — слом H1-структуры: {_price(e['symbol'],e['structure'])}")
        return out
    out=[f"Подтверждение: закрытая {e['tf']}-свеча + слом внутренней H1-структуры"]
    if 'invalidation' in e: out.append(f"Слом структуры (trigger): {_price(e['symbol'],e['trigger'])}")
    return out

def _price(sym,x): return f'{x:.3f}' if 'JPY' in sym else f'{x:.5f}'
def _format(e):
    return '\n'.join([
      '━━━━━━━━━━━━━━━━━━','🎯 ATS REVERSAL POINT — РАЗВОРОТ ПОДТВЕРЖДЁН','━━━━━━━━━━━━━━━━━━','',
      f"Пара: {e['symbol']}",f"Направление разворота: {e['side']}",
      f"Экстремум разворота: {_price(e['symbol'],e['extreme'])}",
      *_trigger_lines(e),
      *([f"Отмена: закрытие/экстремум за {_price(e['symbol'],e['invalidation'])} · до отмены {float(e.get('risk_atr') or 0):.2f} ATR"]
        if 'invalidation' in e else []),
      f"Цена подтверждения: {_price(e['symbol'],e['close'])}",
      f"Хвост H1: {e.get('rejection_class','ОБЫЧНЫЙ REJECTION')} · {float(e.get('wick_anomaly') or 0):.2f}× типичного хвоста",
      f"Режим рынка: {e.get('market_regime','UNKNOWN')} · маршрут: {e.get('pullback_mode','LOCAL')}",
      f"Геометрия возврата: {int(e.get('pullback_bars') or 0)} H1 · {float(e.get('pullback_move_atr') or 0):.2f} ATR · эффективность {float(e.get('pullback_efficiency') or 0):.0%}",
      *([_h1_bias_line(e)] if getattr(cfg,'STAGE32_ATS_H1_BIAS_SCORE',True) and 'h1_bias' in e else []),
      _micro_line(e),
      f"Разница силы валют: {e['gap']:+.2f}",f"Качество: {e['quality']}/100",score_line(e['confidence']),'',
      ('✅ Факт: цена сняла предыдущий H1-экстремум, вернулась за него и '+(f"{int(e['confirm_bar'])}-й закрытой H1-свечой после sweep" if e.get('confirm_bar') else 'следующей закрытой H1-свечой')+(' закрылась за краем sweep-свечи; слом H1-структуры ещё впереди.' if _rejection_bar(e) else ' подтвердила смену внутренней структуры.')),
      'ℹ️ ATS не создаёт сигнал принудительно: без подтверждённого разворота карточка не отправляется.'
    ])

def process_market(market,strength):
    st=_load(); first=not st.get('bootstrapped'); setups={k:Setup(**v) for k,v in (st.get('setups') or {}).items()}; pending=st.setdefault('pending',{}); expired_items=[]; stage27a.prune(pending, market, "ats_reversal_point", expired_items)
    expired_ids={item.get("id") for item in expired_items if isinstance(item,dict)}
    for setup in setups.values():
        if getattr(setup,"id",None) in expired_ids:
            setup.invalid = True
    out=[item['text'] for item in pending.values() if isinstance(item,dict) and item.get('text')]
    pending_ids={item.get('id') for item in pending.values() if isinstance(item,dict)}
    for symbol in cfg.PAIRS:
      try:
        by_tf=market.get(symbol) or {}; h4,h1,m15,m5=(_bars(by_tf,t) for t in ('H4','H1','M15','M5'))
        for s in list(setups.values()):
          if (s.symbol!=symbol or s.sent or s.invalid
                  or (getattr(cfg,'STAGE29_PENDING_SETUP_ACK_PROTECT',True) and s.id in pending_ids)):
            continue
          e=_confirm(s,h4,h1,m15,m5,strength,by_tf)
          if e and not first:
            og=ohlc_movement.guard_event(by_tf,e.get('side'),e.get('quality'))
            if not og.get('allow',True): continue
            if 'quality' in og: e['quality']=ohlc_movement.capped_event_quality(og,e['quality'],94); e['confidence']=min(e.get('confidence',90), max(0,e['quality']-3))
            saved_h1=stage27a.closed_h1_iso(by_tf); msg=stage27a.stamp(_format(e), saved_h1); digest=hashlib.sha256(msg.encode()).hexdigest()[:20]; pending[digest]={'id':s.id,'text':msg,'saved_h1':saved_h1}; pending_ids.add(s.id); out.append(msg); _LAST_CHART_CARDS[msg]=(e,freeze_by_tf(by_tf))
        fresh=_candidate(symbol,h4,h1)
        if fresh and fresh.id not in setups:
          for old in setups.values():
            if (old.symbol==symbol and old.side==fresh.side and not old.sent
                and (not getattr(cfg,'STAGE29_PENDING_SETUP_ACK_PROTECT',True)
                     or old.id not in pending_ids)): old.invalid=True
          setups[fresh.id]=fresh
      except Exception: log.exception('ATS Reversal Point %s',symbol)
    st['bootstrapped']=True
    kept=[s for s in setups.values() if not s.invalid][-500:]; st['setups']={s.id:asdict(s) for s in kept}; _save(st); return out

def mark_delivered(text: str) -> bool:
    st=_load(); digest=hashlib.sha256((text or "").encode()).hexdigest()[:20]; item=(st.get("pending") or {}).pop(digest,None)
    if not item: return False
    rec=(st.get("setups") or {}).get(item.get("id"))
    if rec: rec["sent"]=True
    _save(st); _LAST_CHART_CARDS.pop(text,None); return True

def render_chart(e,by_tf):
    import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    bars=(_bars(by_tf,'H1')[-72:] if getattr(cfg,'STAGE33_ATS_H1_CHART',True) else list(by_tf.get('M15') or [])[-72:])
    if not bars:return None
    import white_card
    if white_card.native_on():  # Stage112: белый график
        lines=[{"price":e['extreme'],"color":white_card.side_color(e['side']),"label":"экстремум разворота"}]
        if e.get('trigger'):
            lines.append({"price":e['trigger'],"color":white_card.BLUE,"style":"dot",
                          "label":("край свечи снятия" if _rejection_bar(e) else "триггер H1")})
        if _rejection_bar(e) and e.get('structure'):
            lines.append({"price":e['structure'],"color":white_card.GREY,"style":"dot","label":"структура H1 (впереди)"})
        tf='H1' if getattr(cfg,'STAGE33_ATS_H1_CHART',True) else 'M15'
        return white_card.candle_chart(e['symbol'],bars,tf,lines=lines,
            marks=[white_card.arrow_mark(bars,e['side'],white_card.ru_side(e['side']))],
            name=f"ats_{str(e['symbol']).replace('/','')}.png")
    fig,ax=plt.subplots(figsize=(10,5.4))
    for i,c in enumerate(bars):
      ax.vlines(i,c.low,c.high,linewidth=1); b=min(c.open,c.close); h=max(abs(c.close-c.open),(c.high-c.low)*.015)
      ax.add_patch(Rectangle((i-.32,b),.64,h,fill=False,linewidth=1.1))
    ax.axhline(e['extreme'],linestyle='--',linewidth=1.3,label='ATS reversal extreme')
    if e.get('trigger'): ax.axhline(e['trigger'],linestyle=':',linewidth=1.1,label=('sweep-bar edge (trigger)' if _rejection_bar(e) else 'H1 trigger'))
    if _rejection_bar(e) and e.get('structure'): ax.axhline(e['structure'],linestyle='-.',linewidth=.9,alpha=.7,label='H1 structure (next)')
    ax.annotate(e['side'],(len(bars)-1,e['close']),xytext=(-55,25),textcoords='offset points',arrowprops={'arrowstyle':'->'})
    ax.set_title(f"{e['symbol']} · ATS REVERSAL POINT · {e['side']}"+(" · H1" if getattr(cfg,'STAGE33_ATS_H1_CHART',True) else "")); ax.grid(True,alpha=.2); ax.legend(); fig.tight_layout()
    buf=io.BytesIO(); fig.savefig(buf,format='png',dpi=150,bbox_inches='tight'); plt.close(fig); buf.seek(0); return buf

def image_for_alert(text):
    # Stage33: keep the snapshot until mark_delivered(); a Telegram retry used to get no image.
    card=_LAST_CHART_CARDS.get(text) if getattr(cfg,'STAGE33_ATS_H1_CHART',True) else _LAST_CHART_CARDS.pop(text,None)
    return render_chart(*card) if card else None
