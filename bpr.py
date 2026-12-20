"""Balanced Price Range (BPR) — confirmed reaction from overlapping opposite FVGs.

BPR is created internally when bullish and bearish FVGs overlap. Formation alone
is NEVER a Telegram trade event. A LONG/SHORT event exists only after price
returns to the overlap, reacts/holds outside it on closed candles and the shared
OHLC Movement layer confirms meaningful movement. State is event based, so an
unchanged zone/reaction cannot spam Navigator.
"""
from __future__ import annotations
from score_wording_28d import score_line
from dataclasses import asdict, dataclass
import io, json, logging, os
from pathlib import Path

import config as cfg
import stage27a_event_integrity as stage27a
import module_evidence_bus
import ohlc_movement
from zone_reaction_confirmation import confirm_zone_reaction
from analysis import Candle, atr, closed_candles
from chart_snapshot import freeze_by_tf

log = logging.getLogger("fxbot.bpr")
TF_MINUTES = {"H1": 60, "M15": 15, "M5": 5}
_PENDING_CARDS: dict[str, tuple["BPRZone", dict]] = {}

@dataclass
class BPRZone:
    zone_id: str
    symbol: str
    tf: str
    low: float
    high: float
    created_dt: str
    bull_fvg_dt: str
    bear_fvg_dt: str
    width_atr: float
    status: str = "ЗОНА СФОРМИРОВАНА"
    last_seen_dt: str = ""
    touch_dt: str = ""
    delivered_side: str = ""
    expected_side: str = ""
    clean: bool = True
    invalid: bool = False


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "bpr_state.json"


def _load() -> dict:
    try:
        raw = json.loads(_path().read_text())
        return raw if isinstance(raw, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(state: dict) -> None:
    dest = _path(); dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    tmp.replace(dest)


def _price(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def _fvgs(bars: list[Candle], av: float) -> list[tuple[int, int, float, float, str]]:
    """(index, side, low, high, completion_dt), closed three-candle FVGs."""
    out = []
    min_gap = float(getattr(cfg, "BPR_MIN_FVG_ATR", 0.06))
    for i in range(2, len(bars)):
        a, c = bars[i-2], bars[i]
        if c.low > a.high and (c.low-a.high)/av >= min_gap:
            out.append((i, 1, a.high, c.low, c.dt))
        elif c.high < a.low and (a.low-c.high)/av >= min_gap:
            out.append((i, -1, c.high, a.low, c.dt))
    return out


def _newest_bpr(symbol: str, tf: str, bars: list[Candle]) -> BPRZone | None:
    if len(bars) < 24: return None
    av = atr(bars[:-1], 14)
    if av <= 0: return None
    gaps = _fvgs(bars, av)
    require_clean = bool(getattr(cfg, "BPR_REQUIRE_CLEAN_FORMATION", True))
    min_disp = float(getattr(cfg, "BPR_MIN_DISPLACEMENT_BODY_ATR", 0.35))
    max_age = int(getattr(cfg, "BPR_MAX_AGE_BARS", 24))
    min_overlap = float(getattr(cfg, "BPR_MIN_OVERLAP_ATR", 0.04))
    candidates = []
    for i, g1 in enumerate(gaps):
        for g2 in gaps[i+1:]:
            if g1[1] == g2[1]: continue
            newest_i = max(g1[0], g2[0])
            age = len(bars)-1-newest_i
            if age > max_age: continue
            low, high = max(g1[2], g2[2]), min(g1[3], g2[3])
            if high <= low: continue
            width_atr = (high-low)/av
            if width_atr < min_overlap: continue
            older, newer = (g1, g2) if g1[0] < g2[0] else (g2, g1)
            # A true BPR is produced by an opposing displacement through an
            # untouched imbalance. If price already traded into the eventual
            # overlap before the second FVG completed, that geometry is closer
            # to mitigation/inversion and must not be relabelled as a fresh BPR.
            clean = True
            if require_clean:
                for bar in bars[older[0] + 1:max(older[0] + 1, newer[0] - 2)]:
                    if bar.low <= high and bar.high >= low:
                        clean = False
                        break
            if not clean:
                continue
            newer_bar = bars[newer[0] - 1] if newer[0] > 0 else bars[newer[0]]
            body_atr = abs(newer_bar.close - newer_bar.open) / av
            if body_atr < min_disp:
                continue
            bull = g1 if g1[1] > 0 else g2
            bear = g1 if g1[1] < 0 else g2
            created_dt = bars[newest_i].dt
            expected_side = "LONG" if newer[1] > 0 else "SHORT"
            candidates.append((age, -width_atr, low, high, created_dt, bull[4], bear[4], expected_side, clean))
    if not candidates: return None
    age, neg_width, low, high, created_dt, bull_dt, bear_dt, expected_side, clean = min(candidates)
    zid = f"{symbol}|{tf}|{round(low,6)}|{round(high,6)}|{created_dt[:19]}"
    return BPRZone(zid, symbol, tf, low, high, created_dt, bull_dt, bear_dt, -neg_width, expected_side=expected_side, clean=clean)


def _reaction(zone: BPRZone, bars: list[Candle], by_tf: dict) -> tuple[str, dict] | None:
    fresh = [c for c in bars if c.dt > zone.created_dt]
    if not fresh: return None
    c = fresh[-1]
    # Closed-candle acceptance through the far side retires the BPR. Wicks are
    # allowed; invalidation requires a close plus a small ATR-normalized buffer.
    av = atr(bars, 14)
    inv = float(getattr(cfg, "BPR_INVALIDATION_BUFFER_ATR", 0.03)) * max(av, 0.0)
    if (zone.expected_side == "LONG" and c.close < zone.low - inv) or (zone.expected_side == "SHORT" and c.close > zone.high + inv):
        zone.invalid = True
        zone.status = "ЗОНА ИНВАЛИДИРОВАНА"
        return None
    if c.dt == zone.last_seen_dt: return None
    zone.last_seen_dt = c.dt
    # Stage58: BPR_MAX_AGE_BARS limited only the FORMATION.  A stored zone
    # lived until a close through its far side, so 18% of replay reactions
    # arrived >48 bars after creation (max 557 H1 ≈ 3 weeks) as "fresh" BPR.
    max_life = int(getattr(cfg, "BPR_MAX_REACTION_AGE_BARS", 48))
    if getattr(cfg, "STAGE58_BPR_REACTION_LIFETIME", True) and max_life > 0 and len(fresh) > max_life:
        zone.invalid = True
        zone.status = "ЗОНА УСТАРЕЛА"
        return None

    # Touch is internal state only. Candle 2 sweep+reclaim OR Candle 3 recovery
    # closure may confirm the SAME reaction; they are never independent votes.
    reactions = []
    for side_i in (1, -1):
        r = confirm_zone_reaction(
            bars, zone.low, zone.high, side_i, created_dt=zone.created_dt,
            touch_dt=zone.touch_dt,
            max_touch_age=int(getattr(cfg, "ZONE_REACTION_MAX_TOUCH_AGE", 2)),
            sweep_lookback=int(getattr(cfg, "ZONE_REACTION_SWEEP_LOOKBACK", 3)),
            reclaim_buffer_atr=float(getattr(cfg, "ZONE_REACTION_RECLAIM_BUFFER_ATR", .03)),
            recovery_body_fraction=float(getattr(cfg, "ZONE_REACTION_RECOVERY_BODY_FRACTION", .50)),
        )
        if r.touch_dt and (not zone.touch_dt or r.touched):
            zone.touch_dt = r.touch_dt
            zone.status = "ZONE_TOUCHED"
        if r.confirmed:
            reactions.append((side_i, r))
    if len(reactions) != 1:
        return None
    side_i, reaction = reactions[0]

    guard = ohlc_movement.guard_event(by_tf, side_i, 76)
    if not guard.get("allow", True) or guard.get("range_like"):
        return None
    detail = (guard.get("details") or {}).get(zone.tf) or (guard.get("details") or {}).get("M15") or {}
    directional = int(detail.get("directional_bars", 0))
    net_atr = float(detail.get("net_atr", 0.0))
    score = float(guard.get("score", 50.0))
    multi_bar = directional >= int(getattr(cfg, "BPR_MIN_DIRECTIONAL_BARS", 3))
    equivalent_move = net_atr >= float(getattr(cfg, "BPR_EQUIVALENT_MOVE_ATR", 0.85)) and score >= 68
    if not (multi_bar or equivalent_move):
        return None
    early = ohlc_movement.early_entry_check(by_tf, side_i)
    if not early.get("allow", True):
        return None
    side = "LONG" if side_i > 0 else "SHORT"
    # The newer opposing displacement defines the expected support/resistance
    # role. A contrary reaction remains useful internally but is not promoted
    # into a standalone BPR event.
    if zone.expected_side and side != zone.expected_side:
        return None
    if zone.delivered_side == side: return None
    zone.delivered_side = side
    zone.status = f"РЕАКЦИЯ {side} ПОДТВЕРЖДЕНА"
    return side, {"guard": guard, "directional": directional, "net_atr": net_atr, "score": score,
                  "close": reaction.close, "dt": reaction.confirm_dt, "reaction_path": reaction.path}


def format_message(zone: BPRZone, side: str, meta: dict) -> str:
    module_evidence_bus.publish('BPR', zone, side=side, **meta)
    quality = max(74, min(96, int(round(72 + zone.width_atr*18 + max(0, meta['score']-50)*.22))))
    if getattr(cfg, 'STAGE28_QUALITY_CAP_REMAINING', True):
        quality = ohlc_movement.capped_event_quality(meta.get('guard') or {}, quality, 90)
    confidence = max(70, min(92, quality-4))
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", "⚖️ BPR — BALANCED PRICE RANGE · РЕАКЦИЯ ПОДТВЕРЖДЕНА", "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {zone.symbol}", f"📊 Таймфрейм BPR: {zone.tf}", f"Направление: {side}",
        f"📦 Зона BPR: {_price(zone.symbol, zone.low)}–{_price(zone.symbol, zone.high)}",
        f"Роль зоны: {'поддержка' if zone.expected_side == 'LONG' else 'сопротивление'} · по последнему displacement",
        "Основа: чистое пересечение противоположных FVG/Imbalance",
        f"🕯 Подтверждение зоны: {meta.get('reaction_path', 'REACTION')} → OHLC Movement",
        f"🕐 Время закрытия: {meta['dt']}", f"💵 Цена закрытия: {_price(zone.symbol, meta['close'])}",
        f"Движение OHLC: {meta['directional']} направл. свеч. · {meta['net_atr']:.2f} ATR · score {meta['score']:.0f}/100",
        f"Качество: {quality}/100", score_line(confidence), "",
        "Факт: образование BPR само по себе не является сигналом. Событие создано только после возврата цены, подтверждённой реакции/удержания и OHLC-фильтра."
    ])


def process_market(market: dict, strength: dict[str, float] | None = None) -> list[str]:
    _PENDING_CARDS.clear()
    state = _load(); first = not bool(state.get("bootstrapped"))
    stored = {k: BPRZone(**v) for k,v in (state.get("zones") or {}).items()}
    pending = state.setdefault("pending_events", {})
    messages = []
    if getattr(cfg, "STAGE28_PENDING_TTL_ALL_SOURCES", True):
        # Keep original pending keys, including legacy rows without reaction_id.
        old_keys = {id(raw): key for key, raw in pending.items()}
        expired = []
        stage27a.prune(pending, market, "bpr", expired)
        for raw in expired:
            if not isinstance(raw, dict) or not isinstance(raw.get("zone"), dict):
                continue
            z = raw["zone"]
            # Retire exactly the original reaction key. A new confirmation at
            # another candle close remains a genuinely new event.
            reaction = raw.get("reaction_id") or old_keys.get(id(raw))
            if reaction:
                stage27a.retire_event(state, reaction, raw.get("saved_h1", ""))
    for raw in pending.values():
        z = BPRZone(**raw["zone"]); text = raw["text"]
        messages.append(text); _PENDING_CARDS[text] = (z, freeze_by_tf(market.get(z.symbol) or {}))
    for symbol in cfg.PAIRS:
        by_tf = market.get(symbol) or {}
        # Telegram events are H1-only. Lower TF BPRs remain available to the
        # internal confluence API, but can never become standalone alerts.
        for tf in getattr(cfg, "BPR_ALERT_TIMEFRAMES", ("H1",)):
            if tf not in TF_MINUTES: continue
            bars = closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])
            if len(bars) < 24: continue
            newest = _newest_bpr(symbol, tf, bars[-int(getattr(cfg,"BPR_LOOKBACK",80)):])
            if newest and newest.zone_id not in stored:
                stored[newest.zone_id] = newest
            for z in [x for x in stored.values() if x.symbol == symbol and x.tf == tf and not x.invalid]:
                result = _reaction(z, bars, by_tf)
                if result and not first:
                    side, meta = result
                    key = f"{z.zone_id}|{side}|{meta['dt'][:19]}"
                    if stage27a.is_retired_event(state, key):
                        continue
                    if key in pending:
                        text = pending[key]["text"]  # Never rewrite the original timestamp.
                    else:
                        saved_h1 = stage27a.closed_h1_iso(by_tf)
                        text = stage27a.stamp(format_message(z, side, meta), saved_h1)
                        pending[key] = {"zone": asdict(z), "text": text,
                                        "saved_h1": saved_h1, "reaction_id": key}
                    if text not in messages: messages.append(text)
                    _PENDING_CARDS[text] = (z, freeze_by_tf(by_tf))
    state["bootstrapped"] = True
    active = sorted(stored.values(), key=lambda z:z.created_dt)[-600:]
    state["zones"] = {z.zone_id:asdict(z) for z in active}
    state["pending_events"] = pending
    _save(state)
    return messages


def mark_delivered(text: str) -> None:
    state = _load(); pending = state.setdefault("pending_events", {})
    for key, raw in list(pending.items()):
        if raw.get("text") == text:
            pending.pop(key, None); break
    state["pending_events"] = pending; _save(state); _PENDING_CARDS.pop(text, None)


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not getattr(cfg, "BPR_CHART_IMAGES_ENABLED", True): return None
    zone, by_tf = card
    import white_card
    if white_card.native_all():  # Stage120: родной белый график
        bars = closed_candles(by_tf.get(zone.tf) or [], TF_MINUTES[zone.tf])[-56:]
        if not bars:
            return None
        side = zone.delivered_side or ("LONG" if "LONG" in text.upper() else "SHORT" if "SHORT" in text.upper() else "")
        start = white_card.index_of(bars, zone.created_dt, 0)
        dots = []
        for dt, word, up in ((zone.bull_fvg_dt, "FVG ↑", False), (zone.bear_fvg_dt, "FVG ↓", True)):
            if dt and str(dt)[:19] >= str(bars[0].dt)[:19]:
                j = white_card.index_of(bars, dt)
                dots.append({"index": j, "price": bars[j].high if up else bars[j].low,
                             "color": white_card.RED_T if up else white_card.GREEN_T})
        return white_card.candle_chart(
            zone.symbol, bars, zone.tf,
            zones=[{"low": zone.low, "high": zone.high, "color": white_card.AMBER_T, "label": "BPR",
                    "start": max(0, start - 1)}],
            dots=dots,
            marks=[white_card.arrow_mark(bars, side, f"реакция → {white_card.ru_side(side)}")] if side else [],
            name=f"bpr_{zone.symbol.replace('/', '')}_{zone.tf}.png")
    from PIL import Image, ImageDraw, ImageFont
    bars = closed_candles(by_tf.get(zone.tf) or [], TF_MINUTES[zone.tf])[-56:]
    if not bars: return None
    W,H=1200,720; im=Image.new("RGB",(W,H),"#10131d"); d=ImageDraw.Draw(im,"RGBA")
    try:
        font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",23); small=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",17)
    except OSError: font=small=ImageFont.load_default()
    L,R,T,B=75,1125,80,610; vals=[v for c in bars for v in (c.low,c.high)]+[zone.low,zone.high]
    lo,hi=min(vals),max(vals); pad=max((hi-lo)*.08,1e-9); lo-=pad; hi+=pad
    xa=lambda i:L+i/max(1,len(bars)-1)*(R-L); ya=lambda p:B-(p-lo)/max(1e-12,hi-lo)*(B-T)
    for r in range(6):
        y=T+r*(B-T)/5; d.line((L,y,R,y),fill="#293143",width=1)
    cw=max(4,int((R-L)/len(bars)*.55))
    for i,c in enumerate(bars):
        x=xa(i); col="#37d67a" if c.close>=c.open else "#ff5c6c"; d.line((x,ya(c.high),x,ya(c.low)),fill=col,width=2); d.rectangle((x-cw/2,min(ya(c.open),ya(c.close)),x+cw/2,max(ya(c.open),ya(c.close))+1),fill=col)
    start=next((i for i,c in enumerate(bars) if c.dt>=zone.created_dt),0); zx=xa(max(0,start-2))
    d.rectangle((zx,ya(zone.high),R,ya(zone.low)),fill="#f1c75b35",outline="#f1c75b",width=3)
    d.text((zx+8,ya(zone.high)-27),"BPR",fill="#f1c75b",font=small)
    d.text((L,25),f"{zone.symbol} · {zone.tf} · BPR · {zone.delivered_side}",fill="#f1f5fb",font=font)
    d.text((L,655),"Opposite FVG overlap · confirmed return/reaction · closed candles",fill="#c9d1df",font=small)
    out=io.BytesIO(); out.name=f"bpr_{zone.symbol.replace('/','')}_{zone.tf}.png"; im.save(out,format="PNG",optimize=True); out.seek(0); return out

# Backward-compatible internal confluence API used by any existing callers.
@dataclass(frozen=True)
class BPRContext:
    alignment:int; score:int; timeframe:str; low:float; high:float; age:int; reason:str

def analyze_symbol(symbol: str, by_tf: dict, candidate_side: int) -> BPRContext | None:
    if candidate_side not in (-1,1) or not getattr(cfg,"BPR_ENABLED",True): return None
    best=None
    for tf in getattr(cfg,"BPR_TIMEFRAMES",("H1","M15","M5")):
        if tf not in TF_MINUTES: continue
        bars=closed_candles((by_tf or {}).get(tf) or [],TF_MINUTES[tf])
        z=_newest_bpr(symbol,tf,bars[-int(getattr(cfg,"BPR_LOOKBACK",80)):]) if len(bars)>=24 else None
        if not z: continue
        av=atr(bars,14); last=bars[-1]; touch=last.low<=z.high and last.high>=z.low
        aligned=1 if touch and ((candidate_side>0 and last.close>z.high and last.close>last.open) or (candidate_side<0 and last.close<z.low and last.close<last.open)) else 0
        # Stage58: the Telegram path accepts a reaction only in the zone's role
        # (support after a bullish displacement, resistance after a bearish
        # one).  This context API voted for any side, so 42% of the Master /
        # briefing "BPR reaction aligned" votes were a close THROUGH the zone
        # against its role - the opposite of a BPR reaction.
        if (aligned and getattr(cfg, "STAGE58_BPR_CONTEXT_ROLE_ONLY", True) and z.expected_side
                and z.expected_side != ("LONG" if candidate_side > 0 else "SHORT")):
            aligned=0
        ctx=BPRContext(aligned,3 if aligned else 1,tf,z.low,z.high,max(0,len(bars)-1-next((i for i,c in enumerate(bars) if c.dt>=z.created_dt),len(bars)-1)),"BPR reaction aligned" if aligned else "BPR zone present; no confirmed reaction")
        if best is None or ctx.score>best.score: best=ctx
    return best

def describe(ctx: BPRContext | None) -> str:
    if ctx is None: return "BPR: актуального перекрытия противоположных FVG нет"
    return f"BPR {ctx.timeframe}: {ctx.reason} · зона {ctx.low:.5f}–{ctx.high:.5f} · возраст {ctx.age} свеч."
