"""CRT (Candle Range Theory) с подтверждением и конfluence AMD / Power of Three.

Логика не пытается давать направление на каждом скане: используется только
закрытый H1 range, подтверждённый sweep одной границы, возврат внутрь и
последующий displacement через 50% диапазона. M15/H4 и сила валют фильтруют
ложные развороты. Совпавший завершённый AMD повышает качество, но не является
обязательным: CRT остаётся самостоятельным модулем.
"""
from __future__ import annotations
from score_wording_28d import score_line
from chart_snapshot import freeze_by_tf
import hashlib, io, json, logging, math, os
from datetime import timedelta
from pathlib import Path

import config as cfg
import stage27a_event_integrity as stage27a
import module_evidence_bus
import ohlc_movement
from analysis import Candle, analyze_tf, atr, closed_candles, split_pair
import amd_power_of_three

log = logging.getLogger("fxbot.crt")
TF_MINUTES = {"H4": 240, "H1": 60, "M15": 15}
_PENDING_CARDS: dict[str, tuple[dict, dict]] = {}
_STALE_LOGGED: set[str] = set()


def _confirm_close_utc(event: dict) -> str:
    """Real close of the H1 confirmation candle (not the latest H1)."""
    opened = stage27a._parse(event.get("confirm_dt"))
    return (opened + timedelta(hours=1)).isoformat() if opened else ""


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "crt_candle_range_state.json"

def _load() -> dict:
    try:
        d = json.loads(_path().read_text()); return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError, OSError): return {}

def _save(d: dict) -> None:
    p = _path(); p.parent.mkdir(parents=True, exist_ok=True); t = p.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False, indent=2)); t.replace(p)

def _bias(tf: str, bars: list[Candle]) -> int:
    v = analyze_tf(tf, tf, bars) if len(bars) >= 20 else None
    return v.bias if v else 0

def _strength(symbol: str, side: str, strength: dict[str, float]) -> tuple[bool, float]:
    base, quote = split_pair(symbol); gap = strength.get(base, 0.0) - strength.get(quote, 0.0)
    need = float(getattr(cfg, "CRT_MIN_STRENGTH_GAP", .04))
    return (gap >= need if side == "LONG" else gap <= -need), gap

def _invalid_crt_path(h1: list[Candle], sweep_i: int, confirm_i: int,
                      side: str, ref: Candle, sweep: Candle, av: float) -> str:
    """Causal integrity of the sweep -> H1 confirmation path (inclusive)."""
    if not getattr(cfg, "STAGE27B_CRT_SETUP_INTEGRITY", True):
        return ""
    if confirm_i <= sweep_i:
        return "no_later_confirmation"
    age_limit = max(1, int(getattr(cfg, "CRT_MAX_CONFIRM_AFTER_SWEEP_H1", 3)))
    if confirm_i - sweep_i > age_limit:
        return "sweep_confirmation_too_late"
    path = h1[sweep_i + 1:] if getattr(cfg, "STAGE28_CRT_PATH_TO_LAST_H1", True) else h1[sweep_i + 1:confirm_i + 1]
    # Do not accept a fresh 'reclaim' after a still deeper break of the sweep.
    if side == "LONG" and any(b.low < sweep.low for b in path):
        return "sweep_invalidated"
    if side == "SHORT" and any(b.high > sweep.high for b in path):
        return "sweep_invalidated"
    # Opposite range border touched any time BEFORE OR DURING confirmation.
    # Stage58: the manipulation candle itself counts too - a sweep bar that
    # tags the opposite border (but stays under the double-sweep buffer)
    # has already delivered the TR1 of this CRT.
    if getattr(cfg, "STAGE58_CRT_SWEEP_BAR_TARGET_CHECK", True):
        if (side == "LONG" and sweep.high >= ref.high) or (side == "SHORT" and sweep.low <= ref.low):
            return "target_touched_by_sweep_bar"
    if side == "LONG" and any(b.high >= ref.high for b in path):
        return "target_already_touched"
    if side == "SHORT" and any(b.low <= ref.low for b in path):
        return "target_already_touched"
    target = ref.high if side == "LONG" else ref.low
    anchor_close = h1[-1].close if getattr(cfg, "STAGE28_CRT_PATH_TO_LAST_H1", True) else h1[confirm_i].close
    remaining = (target - anchor_close) * (1 if side == "LONG" else -1)
    if remaining < max(0.0, float(getattr(cfg, "CRT_MIN_REMAINING_ATR", .35))) * av:
        return "insufficient_remaining_distance"
    return ""


def detect_crt(symbol: str, h1: list[Candle], h4: list[Candle], m15: list[Candle], strength: dict[str, float],
               *, skip_keys=None, max_confirm_age: int | None = None) -> dict | None:
    """Best fresh CRT.

    Stage88: `skip_keys` (already sent / pending / retired) are excluded BEFORE
    choosing the best candidate, so an older, higher-quality CRT that was
    already handled can no longer hide a new one. `max_confirm_age` overrides
    CRT_MAX_CONFIRM_AGE_H1 (Telegram path: 0 = only the last closed H1).
    """
    if len(h1) < 22 or min(len(h4), len(m15)) < 20: return None
    av = atr(h1, 14)
    if av <= 0: return None
    lookback = int(getattr(cfg, "CRT_REFERENCE_LOOKBACK_H1", 8))
    min_range = av * float(getattr(cfg, "CRT_MIN_RANGE_ATR", .70))
    max_range = av * float(getattr(cfg, "CRT_MAX_RANGE_ATR", 2.80))
    sweep_need = av * float(getattr(cfg, "CRT_MIN_SWEEP_ATR", .06))
    confirm_buffer = av * float(getattr(cfg, "CRT_MID_CONFIRM_ATR", .05))
    body_need = av * float(getattr(cfg, "CRT_MIN_CONFIRM_BODY_ATR", .22))
    max_sweep_age = int(getattr(cfg, "CRT_MAX_SWEEP_AGE_H1", 3))
    strict_sequence = bool(getattr(cfg, "CRT_STRICT_THREE_CANDLE_SEQUENCE", True))
    candidates = []
    start = max(0, len(h1) - lookback - max_sweep_age - 2)
    for r in range(start, len(h1)-2):
        ref = h1[r]; width = ref.high-ref.low
        if not (min_range <= width <= max_range): continue
        mid = (ref.high+ref.low)/2
        sweep_stop = min(len(h1)-1, r+1+max_sweep_age)
        sweep_indices = range(r+1, min(sweep_stop, r+2)) if strict_sequence else range(r+1, sweep_stop)
        for s in sweep_indices:
            sweep = h1[s]
            low_sweep = sweep.low < ref.low-sweep_need and sweep.close > ref.low
            high_sweep = sweep.high > ref.high+sweep_need and sweep.close < ref.high
            if low_sweep == high_sweep: continue
            side = "LONG" if low_sweep else "SHORT"; wanted = 1 if side == "LONG" else -1
            # Только подтверждение ПОСЛЕ sweep; никогда не используем незакрытую свечу.
            confirmations = h1[s+1:]
            if side == "LONG":
                confirmations = [c for c in confirmations if c.close > mid+confirm_buffer and c.close > c.open and abs(c.close-c.open) >= body_need]
            else:
                confirmations = [c for c in confirmations if c.close < mid-confirm_buffer and c.close < c.open and abs(c.close-c.open) >= body_need]
            if not confirmations: continue
            confirm = confirmations[0]
            # Сигнал должен быть свежим: подтверждение — последняя закрытая H1 или
            # максимум одна H1 назад. Иначе это уже историческая картинка.
            confirm_i = next((i for i,c in enumerate(h1) if c.dt == confirm.dt), -99)
            age = len(h1)-1-confirm_i
            age_limit = (int(getattr(cfg, "CRT_MAX_CONFIRM_AGE_H1", 1)) if max_confirm_age is None
                         else max(0, int(max_confirm_age)))
            if age > age_limit: continue
            if _invalid_crt_path(h1, s, confirm_i, side, ref, sweep, av): continue
            if _bias("H4", h4) == -wanted or _bias("M15", m15) == -wanted: continue
            ok, gap = _strength(symbol, side, strength)
            if not ok and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True): continue
            amd = amd_power_of_three.detect_amd(symbol, h1, h4, m15, strength)
            amd_match = bool(amd and amd.get("side") == side and not amd.get("late"))
            sweep_raw = ref.low-sweep.low if side == "LONG" else sweep.high-ref.high
            sweep_depth = sweep_raw/av
            sweep_depth_range = sweep_raw/max(width, 1e-12)
            # How decisively the manipulation candle reclaimed the parent range.
            # 0 = only just back inside; 1 = closed at the opposite boundary.
            close_back = ((sweep.close-ref.low)/width if side == "LONG" else (ref.high-sweep.close)/width)
            close_back = max(0.0, min(1.0, close_back))
            rejection_wick = ((min(sweep.open,sweep.close)-sweep.low) if side == "LONG" else (sweep.high-max(sweep.open,sweep.close)))
            wick_ratio = max(0.0, rejection_wick/max(sweep.high-sweep.low, 1e-12))
            # A candle that purges both parent boundaries is ambiguous rather than a clean one-sided CRT.
            double_sweep = sweep.low < ref.low-sweep_need and sweep.high > ref.high+sweep_need
            if double_sweep: continue
            quality = 72 + min(8, int(max(0, sweep_depth_range)*30))
            quality += min(7, int(close_back*9))
            quality += min(4, int(wick_ratio*8))
            quality += 4 if _bias("M15", m15) == wanted else 0
            quality += 3 if _bias("H4", h4) == wanted else 0
            quality += min(4, int(max(0.0, gap * wanted)*25))
            quality += 6 if amd_match else 0
            quality = min(96, quality)
            candidates.append({
                "key": f"{symbol}|{side}|{ref.dt}|{sweep.dt}|{confirm.dt}", "symbol": symbol, "side": side,
                "ref_dt": ref.dt, "sweep_dt": sweep.dt, "confirm_dt": confirm.dt,
                "confirm_close_utc": _confirm_close_utc({"confirm_dt": confirm.dt}),
                "low": ref.low, "high": ref.high, "mid": mid,
                "sweep_price": sweep.low if side == "LONG" else sweep.high,
                "confirm_price": confirm.close, "target": ref.high if side == "LONG" else ref.low,
                "gap": gap, "quality": quality, "confidence": min(93, quality-4), "amd_match": amd_match,
                "sweep_depth_range": sweep_depth_range, "close_back": close_back, "wick_ratio": wick_ratio,
                "phase": "P3_DELIVERY_CONFIRMED",
            })
    if skip_keys:
        candidates = [e for e in candidates if e["key"] not in skip_keys]
    return max(candidates, key=lambda e: (e["amd_match"], e["quality"], e["confirm_dt"]), default=None)

def _p(symbol: str, v: float) -> str: return f"{v:.3f}" if "JPY" in symbol else f"{v:.5f}"

def format_message(e: dict) -> str:
    module_evidence_bus.publish('CRT', e)
    icon = "🟢" if e["side"] == "LONG" else "🔴"
    swept = "LOW" if e["side"] == "LONG" else "HIGH"
    amd = "ПОДТВЕРЖДЕНО — AMD совпадает" if e["amd_match"] else "CRT подтверждён самостоятельно"
    risk = abs(float(e['confirm_price']) - float(e['sweep_price']))
    reward = (float(e['target']) - float(e['confirm_price'])) * (1 if e['side'] == 'LONG' else -1)
    rr = reward/risk if risk > 0 else 0.0
    # Этап 29E: the parent range boundary is the real TR1, not a projected TR2.
    # Missing/invalid risk or less than 1:1 makes the same card observation only.
    low_rr = (getattr(cfg, "STAGE29E_CRT_LOW_RR_INFO", True)
              and (not math.isfinite(rr) or rr < float(getattr(cfg, "CRT_MIN_RR_TO_TR1", 1.0))))
    details = ([f"Отмена / SL: {_p(e['symbol'], e['sweep_price'])}",
                f"TR1: {_p(e['symbol'], e['target'])}",
                f"Риск/цель до границы CRT: 1:{rr:.2f}"]
               if getattr(cfg, 'STAGE28_CRT_EXPLICIT_TR1_SL', True) and risk > 0 and reward > 0 else [])
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", f"🕯 CRT — CANDLE RANGE THEORY · {e['side']}" + (" · КОНТЕКСТ · НЕ ТОРГОВЫЙ СИГНАЛ" if low_rr else ""), "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {e['symbol']}", "📊 Рабочий диапазон: H1", f"Направление: {e['side']} {icon}",
        f"📦 CRT Range: {_p(e['symbol'],e['low'])}–{_p(e['symbol'],e['high'])}",
        f"50% диапазона: {_p(e['symbol'],e['mid'])}", f"🧹 Манипуляция: снят {swept} до {_p(e['symbol'],e['sweep_price'])}",
        f"✅ Подтверждение: возврат + displacement через 50% · {_p(e['symbol'],e['confirm_price'])}",
        f"Фаза: {e.get('phase','P3_DELIVERY_CONFIRMED')} · возврат внутрь {e.get('close_back',0)*100:.0f}% · sweep {e.get('sweep_depth_range',0)*100:.0f}% диапазона",
        f"🎯 Противоположная граница CRT: {_p(e['symbol'],e['target'])}", *details, f"🔗 Связка AMD: {amd}",
        f"Разница силы валют: {e['gap']:+.2f}", f"Качество: {e['quality']}/100", score_line(e['confidence']), "",
        ("Факт: геометрия CRT подтверждена, но риск/цель до собственной TR1 недостаточен — только наблюдение."
         if low_rr else "Факт: CRT отправлен только после закрытого sweep, возврата в диапазон и подтверждённого движения через середину диапазона.")
    ])

def render_chart(e: dict, by_tf: dict) -> io.BytesIO:
    import white_card
    if white_card.native_all():  # Stage120: родной белый график
        bars = closed_candles(by_tf.get("H1") or [], 60)[-48:]
        if not bars:
            return None
        idx = {c.dt: i for i, c in enumerate(bars)}
        ri = idx.get(e.get("ref_dt"), 0)
        si = idx.get(e["sweep_dt"], max(0, len(bars) - 2))
        ci = idx.get(e["confirm_dt"], len(bars) - 1)
        long_ = e["side"] == "LONG"
        return white_card.candle_chart(
            e["symbol"], bars, "H1",
            zones=[{"low": e["low"], "high": e["high"], "color": white_card.BLUE, "label": "диапазон CRT", "start": ri}],
            lines=[{"price": e["mid"], "color": white_card.AMBER_T, "style": "dot", "label": "50%"},
                   {"price": e["sweep_price"], "color": white_card.RED, "label": "отмена"}]
                  + ([{"price": e["target"], "color": white_card.VIOLET, "label": "TR1"}] if e.get("target") is not None else []),
            dots=[{"index": si, "price": e["sweep_price"], "color": white_card.RED}],
            marks=[white_card.arrow_mark(bars, e["side"], f"возврат → {white_card.ru_side(e['side'])}", ci)],
            name=f"crt_{e['symbol'].replace('/', '')}_{e['side']}.png")
    from PIL import Image, ImageDraw, ImageFont
    bars = closed_candles(by_tf.get("H1") or [], 60)[-48:]
    W,H=1200,720; im=Image.new("RGB",(W,H),"#10131d"); d=ImageDraw.Draw(im,"RGBA")
    try:
        f=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",22); s=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",16)
    except OSError: f=s=ImageFont.load_default()
    L,R,T,B=72,1135,88,610; vals=[v for c in bars for v in (c.low,c.high)]+[e["low"],e["high"],e["sweep_price"],e["confirm_price"]]
    lo,hi=min(vals),max(vals); pad=max((hi-lo)*.08,1e-6); lo-=pad; hi+=pad
    x=lambda i:L+i/max(1,len(bars)-1)*(R-L); y=lambda p:B-(p-lo)/max(1e-12,hi-lo)*(B-T)
    for n in range(6): d.line((L,T+n*(B-T)/5,R,T+n*(B-T)/5),fill="#293040",width=1)
    d.rectangle((L,y(e["high"]),R,y(e["low"])),fill="#4aa3ff18",outline="#4aa3ff",width=2)
    d.line((L,y(e["mid"]),R,y(e["mid"])),fill="#f4dc4b",width=2)
    cw=max(4,int((R-L)/max(1,len(bars))*.55)); idx={c.dt:i for i,c in enumerate(bars)}
    for i,c in enumerate(bars):
        xx=x(i); col="#37d67a" if c.close>=c.open else "#ff5c6c"; d.line((xx,y(c.high),xx,y(c.low)),fill=col,width=2)
        a,b=y(c.open),y(c.close); d.rectangle((xx-cw/2,min(a,b),xx+cw/2,max(a,b)+1),fill=col)
    si=idx.get(e["sweep_dt"],max(0,len(bars)-2)); ci=idx.get(e["confirm_dt"],len(bars)-1); col="#42e889" if e["side"]=="LONG" else "#ff6575"
    d.ellipse((x(si)-9,y(e["sweep_price"])-9,x(si)+9,y(e["sweep_price"])+9),fill="#ff6575",outline="#ffffff",width=2)
    d.line((x(si),y(e["sweep_price"]),x(ci),y(e["confirm_price"])),fill=col,width=5)
    d.text((L,26),f"{e['symbol']} · CRT · {e['side']} · AMD {'✓' if e['amd_match'] else '—'}",fill="#f1f5fb",font=f)
    d.text((L,650),"Закрытые H1-свечи · синяя зона CRT · жёлтая линия 50%",fill="#aeb7c6",font=s)
    out=io.BytesIO(); out.name=f"crt_{e['symbol'].replace('/','')}_{e['side']}.png"; im.save(out,"PNG",optimize=True); out.seek(0); return out

def image_for_alert(text: str) -> io.BytesIO | None:
    card=_PENDING_CARDS.get(text)
    return render_chart(card[0],card[1]) if card and getattr(cfg,"CRT_CHART_IMAGES_ENABLED",True) else None

def process_market(market: dict, strength: dict[str,float]) -> list[str]:
    _PENDING_CARDS.clear(); state=_load(); sent=state.setdefault("sent",{}); pending=state.setdefault("pending",{}); first=not state.get("bootstrapped"); msgs=[]
    expired_items=[]
    stage27a.prune(pending, market, "crt_candle_range", expired_items)
    expired_keys=state.setdefault("expired_keys", {})
    for item in expired_items:
        if isinstance(item, dict) and item.get("key"):
            expired_keys[item["key"]] = item.get("saved_h1", "")
    if len(expired_keys)>600:
        state["expired_keys"]=dict(list(expired_keys.items())[-450:])
    for digest,item in list(pending.items()):
        e=item.get("event") if isinstance(item,dict) else None
        if not e or e.get("key") in sent: pending.pop(digest,None); continue
        if getattr(cfg, "STAGE29_CRT_EVENT_TIME_FROM_CONFIRM", True):
            # Old persisted rows might have been stamped with a later H1.
            # Fail closed instead of re-delivering a falsely fresh card.
            true_close = _confirm_close_utc(e)
            if not true_close or stage27a._parse(item.get("saved_h1")) != stage27a._parse(true_close):
                pending.pop(digest, None)
                expired_keys[e["key"]] = true_close
                log.warning("CRT_LEGACY_EVENT_TIME_RETIRED key=%s", e["key"])
                continue
        text=stage27a.stamp(format_message(e), item.get("saved_h1", ""))
        # Этап 29E: existing undelivered 29A/29D rows used the old CRT text
        # as hash key.  Migrate ONLY the pending key when our INFO label changes,
        # so Telegram delivery can still ACK the exact sent card.
        new_digest = hashlib.sha256(text.encode()).hexdigest()[:20]
        if new_digest != digest:
            pending.pop(digest, None)
            pending[new_digest] = item
        msgs.append(text); _PENDING_CARDS[text]=(e,freeze_by_tf(market.get(e["symbol"]) or {}))
    pkeys={v.get("key") for v in pending.values() if isinstance(v,dict)}
    for symbol in cfg.PAIRS:
        try:
            by=market.get(symbol) or {}; h1=closed_candles(by.get("H1") or [],60); h4=closed_candles(by.get("H4") or [],240); m15=closed_candles(by.get("M15") or [],15)
            if getattr(cfg, "STAGE88_CRT_FRESH_CANDIDATE", True):
                # Stage88: the H1 gate accepts a CRT only when its confirmation
                # is the LAST closed H1. A confirmation one H1 old was always
                # blocked as event_not_current_h1, and the old best-of-all
                # choice let an already handled CRT mask the new one.
                skip=set(sent)|pkeys|set(expired_keys)
                e=detect_crt(symbol,h1,h4,m15,strength,skip_keys=skip,
                             max_confirm_age=int(getattr(cfg,"CRT_TELEGRAM_MAX_CONFIRM_AGE_H1",0)))
                if e is None and h1:
                    stale=detect_crt(symbol,h1,h4,m15,strength,skip_keys=skip)
                    if stale and stale["key"] not in _STALE_LOGGED:
                        if len(_STALE_LOGGED)>2000: _STALE_LOGGED.clear()
                        _STALE_LOGGED.add(stale["key"])
                        # Diagnostic only: confirmed one H1 ago but not seen as
                        # fresh on the previous hour (filters/data changed).
                        log.info("CRT_CONFIRM_NOT_CURRENT key=%s confirm=%s last_h1=%s",
                                 stale["key"], stale["confirm_dt"], h1[-1].dt)
            else:
                e=detect_crt(symbol,h1,h4,m15,strength)
            if not e or e["key"] in sent or e["key"] in pkeys or e["key"] in expired_keys: continue
            og=ohlc_movement.guard_event(by,e.get("side"),e.get("quality"))
            if not og.get("allow",True): continue
            e["quality"]=ohlc_movement.capped_event_quality(og,e["quality"],96); e["confidence"]=min(e.get("confidence",93),max(0,e["quality"]-4))
            saved_h1 = (_confirm_close_utc(e) if getattr(cfg, "STAGE29_CRT_EVENT_TIME_FROM_CONFIRM", True)
                        else stage27a.closed_h1_iso(by))
            if not saved_h1:
                continue  # Cannot prove the source candle closed; fail closed.
            text=stage27a.stamp(format_message(e), saved_h1); digest=hashlib.sha256(text.encode()).hexdigest()[:20]
            if first: sent[e["key"]]=e["key"]
            else: pending[digest]={"key":e["key"],"event":e,"saved_h1":saved_h1}; msgs.append(text); _PENDING_CARDS[text]=(e,freeze_by_tf(by)); pkeys.add(e["key"])
        except Exception: log.exception("CRT %s",symbol)
    state["bootstrapped"]=True
    if len(sent)>600: state["sent"]=dict(list(sent.items())[-450:])
    if len(pending)>50: state["pending"]=dict(list(pending.items())[-50:])
    _save(state); return msgs

def mark_delivered(text: str) -> bool:
    state=_load(); digest=hashlib.sha256((text or "").encode()).hexdigest()[:20]; item=(state.get("pending") or {}).get(digest)
    if not item: return False
    state.setdefault("sent",{})[item["key"]]=item["key"]; state["pending"].pop(digest,None); _save(state); _PENDING_CARDS.pop(text,None); return True
