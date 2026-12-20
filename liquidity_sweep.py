"""Снятие ликвидности: pool → sweep/reclaim → structure → PD-array confluence.

FVG/Order Block здесь не являются отдельным голосом или самостоятельным сигналом:
они только описывают качество реакции после уже подтверждённого liquidity+structure lifecycle.
"""
from __future__ import annotations
from score_wording_28d import score_line
from chart_snapshot import freeze_by_tf

import json
import hashlib
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from datetime import timedelta
from stage27a_event_integrity import _parse as _utc_parse, _h1_ends

import config as cfg
import stage27a_event_integrity as stage27a
import ohlc_movement
import liquidity_map
from analysis import Candle, analyze_tf, atr, closed_candles, split_pair, zigzag

_LAST_CHART_CARDS: dict[str, tuple[dict, dict]] = {}


log = logging.getLogger("fxbot.liquidity_sweep")
TF_MINUTES = {"D1": 1440, "H4": 240, "H1": 60, "M15": 15}


@dataclass
class SweepSetup:
    setup_id: str
    symbol: str
    side: str
    source: str
    level: float
    sweep_price: float
    sweep_dt: str
    confirm_level: float
    age: int = 0
    last_dt: str = ""
    sent: bool = False
    invalid: bool = False
    pool_rank: int = 0
    pool_timeframe: str = ""
    pool_hierarchy: str = ""
    pool_distance_atr: float = 0.0
    sweep_depth_atr: float = 0.0
    reclaim_depth_atr: float = 0.0
    rejection_wick_pct: float = 0.0


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "liquidity_sweep_state.json"


def _load() -> dict:
    try:
        data = json.loads(_path().read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(data: dict) -> None:
    dest = _path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(dest)


def _bars(by_tf: dict, tf: str) -> list[Candle]:
    return closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])


def _bias(tf: str, bars: list[Candle]) -> int:
    view = analyze_tf(tf, tf, bars) if len(bars) >= 20 else None
    return view.bias if view else 0


def _strength(symbol: str, side: str, strength: dict[str, float]) -> tuple[bool, float]:
    base, quote = split_pair(symbol)
    gap = strength.get(base, 0.0) - strength.get(quote, 0.0)
    need = float(getattr(cfg, "LIQUIDITY_MIN_STRENGTH_GAP", .05))
    return (gap >= need if side == "LONG" else gap <= -need), gap


def _local_pivots(bars: list[Candle], n: int = 2) -> list[tuple[int, float, str]]:
    out = []
    for i in range(n, len(bars)-n):
        area = bars[i-n:i+n+1]
        if bars[i].high >= max(c.high for c in area):
            out.append((i, bars[i].high, "high"))
        if bars[i].low <= min(c.low for c in area):
            out.append((i, bars[i].low, "low"))
    return out[-20:]


def liquidity_levels(symbol: str, d1: list[Candle], h4: list[Candle], h1: list[Candle], av: float) -> list[dict]:
    levels = []
    if d1:
        ref = d1[-1]
        levels.extend([
            {"kind": "high", "level": ref.high, "source": "максимум предыдущего дня", "rank": 3},
            {"kind": "low", "level": ref.low, "source": "минимум предыдущего дня", "rank": 3},
        ])
    for swing in zigzag(h4, float(cfg.ZIGZAG_PCT.get("H4", .35)), int(cfg.ZIGZAG_MIN_BARS))[-6:]:
        levels.append({"kind": swing.kind, "level": swing.price, "source": "подтверждённый экстремум H4", "rank": 2})

    pivots = _local_pivots(h1[:-1], 2)
    tolerance = av * float(getattr(cfg, "LIQUIDITY_EQUAL_TOLERANCE_ATR", .20))
    for kind, label in (("high", "одинаковые максимумы H1"), ("low", "одинаковые минимумы H1")):
        same = [(i, price) for i, price, pkind in pivots if pkind == kind]
        if len(same) >= 2 and same[-1][0]-same[-2][0] >= 3 and abs(same[-1][1]-same[-2][1]) <= tolerance:
            levels.append({"kind": kind, "level": (same[-1][1]+same[-2][1])/2, "source": label, "rank": 2})
    # Близкие источники — одна ликвидность; оставляем наиболее старший.
    levels.sort(key=lambda x: x["rank"], reverse=True)
    unique = []
    for item in levels:
        if not any(x["kind"] == item["kind"] and abs(x["level"]-item["level"]) <= tolerance for x in unique):
            unique.append(item)
    return unique


def _pool_already_swept(pool, history: list[Candle], upper: float, lower: float, buffer: float) -> bool:
    """Stage59: a pool whose level was already traded through is not liquidity.

    A sweep is the FIRST raid on resting stops.  The detector used to accept
    any closed H1 that wicked through a pool and closed back, even when an
    earlier H1 of the same pool's life had already gone through it (on the
    replay 85% of «previous-day high» sweeps were the 2nd-nth poke of the day).
    Only bars opened at/after the pool's formation are read; pools without a
    known formation time (S/R zones) keep the old behaviour.
    """
    formed = str(getattr(pool, "formed_dt", "") or "")
    if not formed:
        return False
    start = _utc_parse(formed)
    if start is None:
        return False
    for bar in history:
        opened = _utc_parse(bar.dt)
        if opened is None or opened < start:
            continue
        if pool.side == "BSL" and bar.high > upper + buffer:
            return True
        if pool.side == "SSL" and bar.low < lower - buffer:
            return True
    return False


def detect_new_sweep(symbol: str, d1: list[Candle], h4: list[Candle], h1: list[Candle], by_tf: dict | None = None) -> SweepSetup | None:
    lookback = int(getattr(cfg, "LIQUIDITY_CHOCH_LOOKBACK", 5))
    if len(h1) < max(25, lookback+2) or len(h4) < 20:
        return None
    current=h1[-1]; av=atr(h1,14)
    if av<=0:return None
    buffer=av*float(getattr(cfg,"LIQUIDITY_MIN_SWEEP_ATR",.08))
    prior=h1[-lookback-1:-1]; choices=[]
    # One shared Liquidity + Levels Context: PDH/PDL, EQH/EQL, Old High/Low,
    # Liquidity Pools and significant S/R zones.  No source is an independent vote.
    if by_tf is None:
        by_tf={"D1":d1,"H4":h4,"H1":h1}
    pools=liquidity_map.build_map(symbol,by_tf)
    fresh_only=getattr(cfg,"STAGE59_LIQUIDITY_FRESH_POOL_ONLY",True)
    for pool in pools:
        level=pool.level; upper=pool.zone_high if pool.zone_high is not None else level; lower=pool.zone_low if pool.zone_low is not None else level
        if fresh_only and _pool_already_swept(pool, h1[:-1], upper, lower, buffer):
            continue
        candle_range=max(current.high-current.low, 1e-12)
        if pool.side=="BSL" and current.high>upper+buffer and current.close<upper:
            side,swept,confirm="SHORT",current.high,min(c.low for c in prior); key_level=upper
            sweep_depth=(current.high-upper)/av
            reclaim_depth=(upper-current.close)/av
            rejection_wick=max(0.0,current.high-max(current.open,current.close))/candle_range
        elif pool.side=="SSL" and current.low<lower-buffer and current.close>lower:
            side,swept,confirm="LONG",current.low,max(c.high for c in prior); key_level=lower
            sweep_depth=(lower-current.low)/av
            reclaim_depth=(current.close-lower)/av
            rejection_wick=max(0.0,min(current.open,current.close)-current.low)/candle_range
        else:
            continue
        # Geometry is evidence quality, not a new veto: preserve existing thresholds.
        geometry=min(4.0,sweep_depth*4.0)+min(4.0,reclaim_depth*4.0)+min(4.0,rejection_wick*8.0)
        pool_quality=float(pool.rank)*4.0 + (3.0 if pool.hierarchy=="HTF" else 1.5 if pool.hierarchy=="STRUCTURAL" else 0.0)
        # Prefer a strong, fresh, nearby pool only after the existing hierarchy/rank.
        selection=(pool.rank, pool_quality+geometry-max(0.0,float(pool.distance_atr)-2.0))
        precision=3 if "JPY" in symbol else 5
        setup_id=f"{symbol}|{side}|{pool.source}|{key_level:.{precision}f}|{current.dt}"
        choices.append((selection,SweepSetup(
            setup_id,symbol,side,pool.source,key_level,swept,current.dt,confirm,last_dt=current.dt,
            pool_rank=int(pool.rank),pool_timeframe=str(pool.timeframe),pool_hierarchy=str(pool.hierarchy),
            pool_distance_atr=float(pool.distance_atr),sweep_depth_atr=float(sweep_depth),
            reclaim_depth_atr=float(reclaim_depth),rejection_wick_pct=float(rejection_wick),
        )))
    return max(choices,key=lambda x:x[0],default=((0,0),None))[1]


def _pd_array_confluence(h1: list[Candle], m15: list[Candle], side: str, av: float, since_dt: str = "") -> tuple[str, int]:
    """Read-only FVG/OB confluence after structure confirmation.

    It never creates direction and never vetoes an otherwise valid sweep. This keeps
    Liquidity, Structure and PD-array evidence correlated instead of double-counted.
    """
    labels=[]
    recent=m15[-12:] if len(m15)>=3 else []
    if since_dt and recent and getattr(cfg, "STAGE104_SWEEP_FVG_AFTER_EXTREME", True):
        # Stage104: «FVG after structure» must be born AFTER the sweep extreme.
        # The last 12 M15 also cover bars before the sweep: an old gap gave +2.
        start = _utc_parse(since_dt)
        pos = [i for i, c in enumerate(recent)
               if start is not None and (_utc_parse(c.dt) or start) >= start]
        if pos:
            low = side == "LONG"
            recent = recent[(min(pos, key=lambda i: recent[i].low) if low
                             else max(pos, key=lambda i: recent[i].high)):]
    # Confirmed three-candle imbalance in the same delivery direction.
    for i in range(2,len(recent)):
        a,c=recent[i-2],recent[i]
        if side=="LONG" and c.low>a.high+av*.015:
            labels.append("FVG"); break
        if side=="SHORT" and c.high<a.low-av*.015:
            labels.append("FVG"); break
    # Last opposite H1 candle is an OB proxy; require current structure close to
    # have moved away from its body in the expected direction.
    if len(h1)>=3:
        cur=h1[-1]
        for c in reversed(h1[-8:-1]):
            opposite=(c.close<c.open) if side=="LONG" else (c.close>c.open)
            if not opposite: continue
            lo,hi=sorted((c.open,c.close))
            reacted=(cur.close>hi) if side=="LONG" else (cur.close<lo)
            if reacted: labels.append("Order Block")
            break
    return (" + ".join(labels) if labels else "нет подтверждённой FVG/OB реакции", min(4,2*len(labels)))


def confirm_sweep(setup: SweepSetup, h1: list[Candle], h4: list[Candle], m15: list[Candle], strength: dict[str, float]) -> dict | None:
    if setup.sent or setup.invalid or len(h1) < 20 or not h4 or not m15:
        return None
    # H1 Telegram Gate: снятие ликвидности и финальный CHOCH/BOS H1-сценария
    # подтверждаются только НОВОЙ закрытой H1. M15 остаётся внутренним фильтром
    # качества/направления, но больше не может самостоятельно выпустить H1-карточку.
    current = h1[-1]
    confirm_tf = "H1"
    if current.dt <= setup.sweep_dt or current.dt == setup.last_dt:
        return None
    setup.last_dt = current.dt
    setup.age += 1
    av = atr(h1, 14)
    if av <= 0:
        return None
    if setup.age > int(getattr(cfg, "LIQUIDITY_MAX_CONFIRM_BARS", 6)):
        setup.invalid = True
        return None
    invalid_buffer = av * float(getattr(cfg, "LIQUIDITY_INVALIDATION_ATR", .15))
    if (setup.side == "SHORT" and current.close > setup.level+invalid_buffer) or (setup.side == "LONG" and current.close < setup.level-invalid_buffer):
        setup.invalid = True
        return None
    break_buffer = av * float(getattr(cfg, "LIQUIDITY_CHOCH_BUFFER_ATR", .05))
    body_factor = float(getattr(cfg, "LIQUIDITY_CONFIRM_BODY_ATR", .35))
    body_need = av * body_factor
    wanted = 1 if setup.side == "LONG" else -1
    if wanted > 0:
        broken = current.close > setup.confirm_level+break_buffer and current.close > current.open
    else:
        broken = current.close < setup.confirm_level-break_buffer and current.close < current.open
    if not broken or abs(current.close-current.open) < body_need:
        return None
    if _bias("M15", m15) != wanted or _bias("H4", h4) == -wanted:
        return None
    strength_ok, gap = _strength(setup.symbol, setup.side, strength)
    if not strength_ok and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True):
        return None
    # delivery commit is deferred until Telegram acknowledgement
    source_points = 8 if "дня" in setup.source else 5
    pd_array, pd_bonus = _pd_array_confluence(h1, m15, setup.side, av, setup.sweep_dt)
    # Small bounded bonuses: geometry can strengthen a valid setup but cannot create one.
    geometry_bonus=min(6, int(setup.sweep_depth_atr*3 + setup.reclaim_depth_atr*3 + setup.rejection_wick_pct*6))
    hierarchy_bonus=2 if setup.pool_hierarchy=="HTF" else 1 if setup.pool_hierarchy=="STRUCTURAL" else 0
    quality = min(94, 72 + source_points + min(7, int(abs(current.close-current.open)/av*4)) + min(5, int(max(0.0, gap * wanted)*30)) + pd_bonus + geometry_bonus + hierarchy_bonus)
    lifecycle = "ПУЛ ЛИКВИДНОСТИ → SWEEP → ВОЗВРАТ → CHOCH/BOS → " + ("FVG/OB КОНФЛЮЭНС" if pd_bonus else "СТРУКТУРА ПОДТВЕРЖДЕНА")
    return {
        "symbol": setup.symbol, "side": setup.side, "source": setup.source,
        "level": setup.level, "sweep_price": setup.sweep_price,
        "confirm_level": setup.confirm_level, "close": current.close, "confirm_tf": confirm_tf,
        "gap": gap, "quality": quality, "confidence": min(90, quality-4),
        "pd_array_confluence": pd_array, "pd_array_bonus": pd_bonus, "lifecycle": lifecycle,
        "pool_rank": setup.pool_rank, "pool_timeframe": setup.pool_timeframe, "pool_hierarchy": setup.pool_hierarchy,
        "pool_distance_atr": setup.pool_distance_atr, "sweep_depth_atr": setup.sweep_depth_atr,
        "reclaim_depth_atr": setup.reclaim_depth_atr, "rejection_wick_pct": setup.rejection_wick_pct,
        "move_from_sweep_atr": abs(current.close-setup.sweep_price)/av,
    }


def _price(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def format_message(event: dict) -> str:
    where = "сверху" if event["side"] == "SHORT" else "снизу"
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", f"🧹 СНЯТИЕ ЛИКВИДНОСТИ — {event['side']}", "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {event['symbol']}", f"Направление: {event['side']}",
        f"Источник ликвидности: {event['source']}",
        f"Ключевой уровень: {_price(event['symbol'], event['level'])}",
        f"Экстремум снятия: {_price(event['symbol'], event['sweep_price'])}",
        f"Уровень подтверждения CHOCH/BOS: {_price(event['symbol'], event['confirm_level'])}",
        f"Цена закрытия {event.get('confirm_tf', 'H1')}: {_price(event['symbol'], event['close'])}",
        f"Подтверждение: более поздняя закрытая {event.get('confirm_tf', 'H1')}; H4 не противоречит",
        f"Геометрия sweep: прокол {event.get('sweep_depth_atr',0):.2f} ATR · возврат {event.get('reclaim_depth_atr',0):.2f} ATR · rejection wick {event.get('rejection_wick_pct',0)*100:.0f}%",
        f"Пул: {event.get('pool_hierarchy','—')} · TF {event.get('pool_timeframe','—')} · rank {event.get('pool_rank',0)}",
        f"Конфлюэнс после структуры: {event.get('pd_array_confluence', 'не оценён')}",
        f"Lifecycle: {event.get('lifecycle', 'SWEEP → ВОЗВРАТ → CHOCH/BOS')}",
        f"Разница силы валют: {event['gap']:+.2f}",
        f"Качество: {event['quality']}/100", score_line(event['confidence']), "",
        f"✅ Факт: ликвидность {where} уровня снята, цена вернулась обратно и последующей закрытой {event.get('confirm_tf', 'H1')}-свечой подтвердила {event['side']}.",
    ])



def _pool_memory_is_active(rec: dict, h1: list[Candle]) -> bool:
    sent = _utc_parse(rec.get("sent_dt"))
    if not sent or not h1:
        return True  # no reliable clock: never re-authorize a delivered pool
    closes = [(_utc_parse(b.dt) + timedelta(hours=1)) for b in h1 if _utc_parse(b.dt)]
    if not closes:
        return True
    if sent < closes[0]:
        return False  # outside our bounded H1 history
    age = sum(x > sent for x in closes)
    return age <= max(0, int(getattr(cfg, "LIQUIDITY_POOL_MEMORY_H1", 72)))


def _fresh_confirmed_pivot(h1: list[Candle], rec: dict) -> bool:
    """Re-arm only after a later, confirmed, more extreme H1 pivot."""
    sent = _utc_parse(rec.get("sent_dt"))
    if not sent:
        return False
    short = rec.get("side") == "SHORT"
    try:
        extreme = float(rec["sweep_price"])
    except (ValueError, TypeError, KeyError):
        return False
    for i, price, kind in _local_pivots(h1):
        opened = _utc_parse(h1[i].dt)
        if not opened or opened <= sent:
            continue
        if short and kind == "high" and price > extreme:
            return True
        if not short and kind == "low" and price < extreme:
            return True
    return False


def _pool_already_consumed(setup: SweepSetup, memory: list[dict], h1: list[Candle]) -> bool:
    if not getattr(cfg, "STAGE27C_LIQUIDITY_POOL_CONSUMED_ONCE", True):
        return False
    av = atr(h1, 14) if len(h1) >= 15 else 0.0
    tol = max(0.1 * max(0.0, av), 0.01 if "JPY" in setup.symbol else 0.0001)
    for rec in memory:
        if rec.get("symbol") != setup.symbol or rec.get("side") != setup.side:
            continue
        if not _pool_memory_is_active(rec, h1):
            continue
        try:
            close = abs(float(rec["level"]) - setup.level) <= tol
        except (KeyError, TypeError, ValueError):
            continue
        if close and not _fresh_confirmed_pivot(h1, rec):
            return True
    return False


def _stage28_pool_consumed(setup: SweepSetup, memory: list[dict], h1: list[Candle]) -> bool:
    """Block the SAME delivered liquidity pool even after a deeper sweep.

    A more extreme sweep candle/pivot is *not* a new pool. Re-arming inside
    the 72-closed-H1 memory requires a distinct pool LEVEL beyond the old
    sweep extreme. Unrelated pools on the other side of the original level
    remain independent; old stage-27C API is retained for backwards tests.
    """
    if not (getattr(cfg, "STAGE28_LIQUIDITY_REARM_BY_NEW_LEVEL", True)
            and getattr(cfg, "STAGE27C_LIQUIDITY_POOL_CONSUMED_ONCE", True)):
        return False
    av = atr(h1, 14) if len(h1) >= 15 else 0.0
    tolerance = max(0.1 * max(0.0, av), 0.01 if "JPY" in setup.symbol else 0.0001)
    for rec in memory:
        if not isinstance(rec, dict) or rec.get("symbol") != setup.symbol or rec.get("side") != setup.side:
            continue
        if not _pool_memory_is_active(rec, h1):
            continue
        try:
            level, sweep = float(rec["level"]), float(rec["sweep_price"])
        except (TypeError, ValueError, KeyError):
            continue
        if setup.side == "SHORT":
            # Existing high pool plus its swept area. Another higher high
            # is a *new* level only if it exceeds the old sweep extreme.
            same_consumed_area = level - tolerance <= setup.level <= sweep + tolerance
        else:
            same_consumed_area = sweep - tolerance <= setup.level <= level + tolerance
        if same_consumed_area:
            return True
    return False


def _pending_pool_records(pending: dict, setups: dict) -> list[dict]:
    """Uncommitted pools protect their queued card until Telegram ACK.

    Historical pending rows have only setup_id: fall back to an extant setup.
    New rows are self-contained even if the setup is replaced in the meantime.
    """
    records = []
    for item in pending.values():
        if not isinstance(item, dict):
            continue
        rec = item if all(item.get(k) is not None for k in
                          ("symbol", "side", "level", "sweep_price")) else setups.get(item.get("setup_id"))
        if rec is None:
            continue
        if isinstance(rec, SweepSetup):
            rec = asdict(rec)
        if not isinstance(rec, dict):
            continue
        if not all(rec.get(k) is not None for k in ("symbol", "side", "level", "sweep_price")):
            continue
        records.append({"symbol":rec["symbol"], "side":rec["side"],
                        "level":rec["level"], "sweep_price":rec["sweep_price"],
                        "sent_dt":item.get("saved_h1") or rec.get("sweep_dt")})
    return records


def process_market(market: dict, strength: dict[str, float]) -> list[str]:
    state = _load()
    first = not bool(state.get("bootstrapped"))
    setups = {k: SweepSetup(**v) for k, v in (state.get("setups") or {}).items()}
    pending=state.setdefault("pending", {})
    consumed=state.setdefault("consumed_pools", [])
    expired_items=[]; stage27a.prune(pending, market, "liquidity_sweep", expired_items)
    expired_ids={item.get("setup_id") for item in expired_items if isinstance(item,dict)}
    for setup in setups.values():
        if getattr(setup,"setup_id",None) in expired_ids: setup.invalid=True
    pending_setups={item.get("setup_id") for item in pending.values() if isinstance(item,dict)}
    messages=[item["text"] for item in pending.values() if isinstance(item,dict) and item.get("text")]
    for symbol in cfg.PAIRS:
        try:
            by_tf = market.get(symbol) or {}
            d1, h4, h1, m15 = (_bars(by_tf, tf) for tf in ("D1", "H4", "H1", "M15"))
            for key, setup in list(setups.items()):
                if setup.symbol != symbol or setup.sent or setup.invalid or setup.setup_id in pending_setups:
                    continue
                event = confirm_sweep(setup, h1, h4, m15, strength)
                if event and not first:
                    og=ohlc_movement.guard_event(by_tf,event.get('side'),event.get('quality'))
                    if not og.get('allow',True): continue
                    if 'quality' in og: event['quality']=ohlc_movement.capped_event_quality(og,event['quality'],94); event['confidence']=min(event.get('confidence',90),max(0,event['quality']-4))
                    saved_h1=stage27a.closed_h1_iso(by_tf)
                    message = stage27a.stamp(format_message(event), saved_h1)

                    digest=hashlib.sha256(message.encode()).hexdigest()[:20]
                    item = {"setup_id":setup.setup_id,"text":message,"saved_h1":saved_h1}
                    if getattr(cfg, "STAGE29_LIQUIDITY_RECORD_FROM_PENDING", True):
                        item.update({"symbol":setup.symbol,"side":setup.side,
                                     "level":setup.level,"sweep_price":setup.sweep_price})
                    pending[digest]=item; pending_setups.add(setup.setup_id)
                    messages.append(message)

                    _LAST_CHART_CARDS[message] = (event, freeze_by_tf(by_tf))
            fresh = detect_new_sweep(symbol, d1, h4, h1, by_tf)
            protected = (_pending_pool_records(pending, setups)
                         if getattr(cfg, "STAGE29_LIQUIDITY_RECORD_FROM_PENDING", True) else [])
            if (fresh and fresh.setup_id not in setups
                    and not _stage28_pool_consumed(fresh, consumed, h1)
                    and not _pool_already_consumed(fresh, consumed, h1)
                    and not _stage28_pool_consumed(fresh, protected, h1)):
                # Replace only uncommitted setups WITHOUT a pending delivery.
                # A distinct, more-extreme level can still create another setup.
                for old in setups.values():
                    if (old.symbol == symbol and old.side == fresh.side and not old.sent
                            and (not getattr(cfg, "STAGE29_LIQUIDITY_RECORD_FROM_PENDING", True)
                                 or old.setup_id not in pending_setups)):
                        old.invalid = True
                setups[fresh.setup_id] = fresh
        except Exception:
            log.exception("Снятие ликвидности %s", symbol)
    state["bootstrapped"] = True
    kept = [s for s in setups.values() if not s.invalid]
    kept.sort(key=lambda s: s.sweep_dt)
    state["setups"] = {s.setup_id: asdict(s) for s in kept[-500:]}
    # Bound the persistent memory and expire only after CLOSED H1 observations.
    if getattr(cfg, "STAGE27C_LIQUIDITY_POOL_CONSUMED_ONCE", True):
        state["consumed_pools"] = [r for r in consumed if isinstance(r, dict)
                                   and _pool_memory_is_active(r, _bars(market.get(r.get("symbol")) or {}, "H1"))][-500:]
    _save(state)
    return messages


def mark_delivered(text: str) -> bool:
    state=_load(); digest=hashlib.sha256((text or "").encode()).hexdigest()[:20]
    item=(state.get("pending") or {}).pop(digest,None)
    if not item: return False
    setups=state.get("setups") or {}; rec=setups.get(item.get("setup_id"))
    if rec:
        rec["sent"] = True
    if getattr(cfg, "STAGE27C_LIQUIDITY_POOL_CONSUMED_ONCE", True):
        from_pending = getattr(cfg, "STAGE29_LIQUIDITY_RECORD_FROM_PENDING", True)
        source = (item if from_pending and all(item.get(k) is not None for k in
                  ("symbol", "side", "level", "sweep_price")) else rec)
        if source:
            record = {"symbol":source.get("symbol"), "side":source.get("side"),
                      "level":source.get("level"), "sweep_price":source.get("sweep_price"),
                      "sent_dt":item.get("saved_h1") or source.get("sweep_dt")}
            if (record["sent_dt"] and record["level"] is not None
                    and record["sweep_price"] is not None
                    and record["symbol"] and record["side"] in ("LONG", "SHORT")):
                memory = state.setdefault("consumed_pools", [])
                memory.append(record)
                state["consumed_pools"] = memory[-500:]
                if from_pending and getattr(cfg, "STAGE28_LIQUIDITY_REARM_BY_NEW_LEVEL", True):
                    # Expire other *uncommitted* setups from this exact consumed area.
                    invalidated_ids = set()
                    for sid, raw in setups.items():
                        if not isinstance(raw, dict) or raw.get("sent") or sid == item.get("setup_id"):
                            continue
                        try:
                            candidate = SweepSetup(**raw)
                        except (TypeError, ValueError):
                            continue
                        if _stage28_pool_consumed(candidate, [record], []):
                            raw["invalid"] = True
                            invalidated_ids.add(sid)
                    # Also retire stale queued duplicates that already referenced
                    # the invalidated setup (e.g. migrated pre-29A state).
                    for other_digest, other in list((state.get("pending") or {}).items()):
                        if isinstance(other, dict) and other.get("setup_id") in invalidated_ids:
                            state["pending"].pop(other_digest, None)
            else:
                log.warning("LIQUIDITY_DELIVERY_METADATA_MISSING setup_id=%s", item.get("setup_id"))
        else:
            log.warning("LIQUIDITY_DELIVERY_METADATA_MISSING setup_id=%s", item.get("setup_id"))
    _save(state); _LAST_CHART_CARDS.pop(text,None); return True

def render_chart(event: dict, by_tf: dict):
    """Render PNG for an already-confirmed liquidity sweep.

    Presentation-only: does not alter detection, confirmation, scoring or anti-spam.
    """
    import io
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    def _get(obj, *names, default=None):
        for name in names:
            if isinstance(obj, dict) and name in obj:
                return obj[name]
            if hasattr(obj, name):
                return getattr(obj, name)
        return default

    tf = _get(event, "tf", "confirm_tf", default="H1")
    bars = by_tf.get(tf) if isinstance(by_tf, dict) else None
    if not bars:
        for fallback in ("M15", "H1", "M5", "H4"):
            if isinstance(by_tf, dict) and by_tf.get(fallback):
                tf, bars = fallback, by_tf[fallback]
                break
    bars = list(bars or [])[-int(getattr(cfg, "LIQUIDITY_SWEEP_CHART_LOOKBACK", 72)):]
    if not bars:
        return None

    def cv(c, key):
        if isinstance(c, dict):
            return float(c[key])
        return float(getattr(c, key))

    level = _get(event, "level", "liquidity_level", "sweep_level")
    direction = str(_get(event, "direction", "side", default="")).upper()
    kind = str(_get(event, "type", "kind", "sweep_type", default="LIQUIDITY SWEEP"))

    import white_card
    if white_card.native_on():  # Stage112: белый график
        symbol = str(_get(event, "symbol", "pair", default=""))
        side = "LONG" if direction in ("LONG", "BUY") else "SHORT" if direction in ("SHORT", "SELL") else ""
        lines = ([{"price": float(level), "color": white_card.BLUE, "label": "ликвидность"}]
                 if level is not None else [])
        marks = ([white_card.arrow_mark(bars, side, f"снятие → {white_card.ru_side(side)}")] if side else [])
        return white_card.candle_chart(symbol, bars, tf, lines=lines, marks=marks,
                                       name=f"liquidity_sweep_{symbol.replace('/', '')}.png")

    fig, ax = plt.subplots(figsize=(10, 5.4))
    for i, c in enumerate(bars):
        o,h,l,cl = cv(c,"open"),cv(c,"high"),cv(c,"low"),cv(c,"close")
        ax.vlines(i, l, h, linewidth=1)
        bottom=min(o,cl)
        height=max(abs(cl-o), max(h-l,1e-8)*0.015)
        ax.add_patch(Rectangle((i-.32,bottom),.64,height,fill=False,linewidth=1.1))

    if level is not None:
        level=float(level)
        ax.axhline(level, linestyle="--", linewidth=1.4)
        ax.text(len(bars)-1, level, f" LIQUIDITY  {level:.5f}",
                ha="right", va="bottom", fontsize=9)

    idx=len(bars)-1
    y=cv(bars[-1],"high") if direction in ("SHORT","SELL") else cv(bars[-1],"low")
    ax.annotate(f"SWEEP → {direction or 'CONFIRMED'}", (idx,y),
                xytext=(-85, 20 if direction in ("LONG","BUY") else -28),
                textcoords="offset points", arrowprops={"arrowstyle":"->"}, fontsize=9)
    symbol=str(_get(event,"symbol","pair",default=""))
    ax.set_title(f"{symbol} · {kind} · {direction}".strip(" ·"))
    ax.set_xlabel("Closed candles")
    ax.set_ylabel("Price")
    ax.grid(True, alpha=.2)
    fig.tight_layout()
    buf=io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


def image_for_alert(text: str):
    """Return one chart for the exact emitted liquidity-sweep alert."""
    if not getattr(cfg, "LIQUIDITY_SWEEP_CHART_IMAGES_ENABLED", True):
        return None
    card=_LAST_CHART_CARDS.pop(text, None)
    if not card:
        return None
    return render_chart(card[0], card[1])
