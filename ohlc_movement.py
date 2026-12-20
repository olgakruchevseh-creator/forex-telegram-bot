"""Единый OHLC-фильтр движения.

Не создаёт Telegram-сигналы. Даёт всем модулям одинаковую оценку закрытых
свечей: тело/диапазон/тени/позиция Close, ATR-нормализация, серия и суммарный
net/path. Главная задача — не принимать 1–2 слабые свечи за разворот и при
этом видеть накопленное направленное движение нескольких свечей.
"""
from __future__ import annotations
from dataclasses import dataclass, asdict
from analysis import atr
import math
import config as cfg

@dataclass(frozen=True)
class OHLCMovement:
    side: int
    score: float
    bars: int
    directional_bars: int
    strong_bars: int
    net_atr: float
    path_atr: float
    efficiency: float
    median_body_atr: float
    close_edge: float
    weak_reversal: bool
    range_like: bool

    def as_dict(self) -> dict:
        return asdict(self)


def _features(c, av: float, side: int) -> tuple[float, float, float, bool]:
    rng = max(float(c.high) - float(c.low), 1e-12)
    body = abs(float(c.close) - float(c.open))
    body_atr = body / av
    candle_side = 1 if c.close > c.open else (-1 if c.close < c.open else 0)
    # 1.0 means Close is at the useful edge for requested direction.
    edge = ((float(c.close)-float(c.low))/rng) if side > 0 else ((float(c.high)-float(c.close))/rng)
    wick_against = ((float(c.high)-max(c.open,c.close))/rng) if side > 0 else ((min(c.open,c.close)-float(c.low))/rng)
    useful = candle_side == side and edge >= .58 and wick_against <= .38
    return body_atr, edge, wick_against, useful


def assess(bars: list, side: int, lookback: int = 6, atr_period: int = 14) -> OHLCMovement | None:
    if side not in (-1, 1) or len(bars) < max(atr_period, 6):
        return None
    av = float(atr(bars, atr_period))
    if av <= 0:
        return None
    recent = list(bars[-max(3, lookback):])
    bodies, edges = [], []
    directional = strong = 0
    signed_body = 0.0
    for c in recent:
        body_atr, edge, _wick, useful = _features(c, av, side)
        bodies.append(body_atr); edges.append(edge)
        candle_side = 1 if c.close > c.open else (-1 if c.close < c.open else 0)
        if candle_side == side:
            directional += 1
            signed_body += body_atr
            if useful and body_atr >= .22:
                strong += 1
        elif candle_side == -side:
            signed_body -= body_atr
    path = sum(abs(float(recent[i].close)-float(recent[i-1].close)) for i in range(1,len(recent))) / av
    net_signed = side * (float(recent[-1].close)-float(recent[0].close)) / av
    efficiency = abs(net_signed) / path if path > 0 else 0.0
    median_body = sorted(bodies)[len(bodies)//2]
    close_edge = sum(edges[-3:]) / min(3, len(edges))

    # Is the requested side only a tiny 1–2 candle counter-move against the
    # preceding multi-candle move? This is the global false-reversal guard.
    tail = recent[-2:]
    tail_move = side * (float(tail[-1].close)-float(tail[0].open)) / av
    prior = recent[:-2]
    prior_move = side * (float(prior[-1].close)-float(prior[0].open)) / av if len(prior) >= 2 else 0.0
    weak_tail = directional <= 2 and strong <= 1 and tail_move < .55
    weak_reversal = bool(weak_tail and prior_move <= -.70)
    range_like = bool(path >= .45 and abs(net_signed) < .28 and efficiency < .24 and median_body < .22)

    score = 50 + net_signed*18 + signed_body*7 + (close_edge-.5)*20 + strong*3
    score = round(max(0.0, min(100.0, score)), 1)
    return OHLCMovement(side, score, len(recent), directional, strong,
                        round(net_signed,3), round(path,3), round(efficiency,3),
                        round(median_body,3), round(close_edge,3), weak_reversal, range_like)


def combine(timeframes: list[tuple[str, list]], side: int) -> dict:
    """Aggregate H1/M15/etc. without allowing one tiny TF to dominate."""
    items = []
    weights = {"D1": 4.0, "H4": 3.0, "H1": 2.0, "M15": 1.0, "M5": .5}
    for tf, bars in timeframes:
        item = assess(bars, side)
        if item:
            items.append((tf, item, weights.get(tf, 1.0)))
    if not items:
        return {"available": False, "weak_reversal": False, "range_like": False, "score": 50.0, "details": {}}
    total = sum(w for _,_,w in items)
    score = sum(x.score*w for _,x,w in items)/total
    # A local H1 weak counter-move is diagnostic evidence, not by itself a hard veto.
    h1 = next((x for tf,x,_ in items if tf == "H1"), None)
    m15 = next((x for tf,x,_ in items if tf == "M15"), None)
    local_weak = bool(h1 and h1.weak_reversal and (not m15 or m15.score < 62))
    # Hard weak_reversal requires confirmation beyond the local H1 tail: H4 must
    # also be materially hostile to the requested side. This prevents one weak
    # local reversal from blocking an otherwise valid structural setup.
    h4 = next((x for tf,x,_ in items if tf == "H4"), None)
    weak = bool(local_weak and h4 and h4.score <= 42 and h4.net_atr < 0)
    ranges = sum(1 for _,x,_ in items if x.range_like)
    return {"available": True, "score": round(score,1), "weak_reversal": weak,
            "local_weak_reversal": local_weak, "range_like": ranges >= 2,
            "details": {tf:x.as_dict() for tf,x,_ in items}}


def market_context(by_tf: dict, side: int, tfs=("D1","H4","H1","M15","M5")) -> dict:
    """Canonical adapter used by modules. Only closed candles are evaluated.

    The layer is evidence, not a signal generator: it can veto a weak counter-move,
    flag range/noise and add bounded support to an already existing setup.
    """
    if side not in (-1, 1):
        return {"available": False, "score": 50.0, "weak_reversal": False, "range_like": False, "details": {}}
    from analysis import closed_candles
    minutes = {"W1":10080,"D1":1440,"H4":240,"H1":60,"M15":15,"M5":5}
    frames=[]
    for tf in tfs:
        raw=(by_tf or {}).get(tf) or []
        bars=closed_candles(raw, minutes[tf])
        if bars:
            frames.append((tf,bars))
    return combine(frames, side)


def setup_adjustment(by_tf: dict, side: int) -> dict:
    """Small bounded adjustment for an existing setup; never invents direction."""
    ctx=market_context(by_tf, side)
    if not ctx.get("available"):
        return {**ctx, "allow": True, "quality_delta": 0}
    score=float(ctx.get("score",50.0))
    delta=0
    if score >= 72: delta=4
    elif score >= 62: delta=2
    elif score <= 35: delta=-4
    elif score <= 44: delta=-2
    if ctx.get("range_like"): delta=min(delta, -2)
    # weak_reversal is a bounded quality penalty here. A hard veto belongs
    # only to confirmed structural reversal / late-entry gates, not a local tail.
    if ctx.get("weak_reversal"):
        delta = min(delta, -4)
    return {**ctx, "allow": True, "quality_delta": delta}


def early_entry_check(by_tf: dict, side) -> dict:
    """Final anti-late gate for a NEW H1-confirmed entry.

    The gate distinguishes an early confirmed start from a move that has already
    spent too much distance.  A fresh H1 impulse is *not* automatically early:
    an oversized close near the candle extreme can already be an exhausted entry.
    A multi-candle directional expansion is also caught even when no single bar
    is large enough to qualify as the anchor impulse.
    """
    import config as cfg
    from analysis import closed_candles
    if isinstance(side, str):
        side_i = 1 if side.upper() == "LONG" else -1 if side.upper() == "SHORT" else 0
    else:
        side_i = 1 if side == 1 else -1 if side == -1 else 0
    empty = {"allow": True, "reason": "disabled", "impulse_age": None, "travel_atr": 0.0}
    if not getattr(cfg, "EARLY_ENTRY_GATE_ENABLED", True) or side_i not in (-1, 1):
        return empty
    bars = closed_candles((by_tf or {}).get("H1") or [], 60)
    lookback = int(getattr(cfg, "EARLY_IMPULSE_LOOKBACK_H1", 10))
    if len(bars) < max(16, lookback + 4):
        return {"allow": True, "reason": "insufficient_data", "impulse_age": None, "travel_atr": 0.0}
    av = float(atr(bars[:-1], 14))
    if av <= 0:
        return {"allow": True, "reason": "insufficient_atr", "impulse_age": None, "travel_atr": 0.0}

    min_body = float(getattr(cfg, "EARLY_IMPULSE_MIN_BODY_ATR", 1.15))
    min_range = float(getattr(cfg, "EARLY_IMPULSE_MIN_RANGE_ATR", 1.30))
    max_age = int(getattr(cfg, "EARLY_IMPULSE_MAX_AGE_BARS", 1))
    max_travel = float(getattr(cfg, "EARLY_MAX_TRAVEL_ATR", 2.0))
    retest = float(getattr(cfg, "EARLY_ORIGIN_RETEST_ATR", 0.40))
    fresh_exhaust_body = float(getattr(cfg, "EARLY_FRESH_EXHAUST_BODY_ATR", 1.55))
    fresh_exhaust_range = float(getattr(cfg, "EARLY_FRESH_EXHAUST_RANGE_ATR", 1.80))
    close_edge = float(getattr(cfg, "EARLY_FRESH_CLOSE_EDGE_PCT", 0.22))

    # A just-closed oversized displacement can itself be a late entry.  We still
    # require a directional close near its extreme, so a wick-heavy rejection is
    # not confused with consumed directional travel.
    last = bars[-1]
    last_body = abs(float(last.close) - float(last.open)) / av
    last_range = (float(last.high) - float(last.low)) / av
    last_side = 1 if last.close > last.open else (-1 if last.close < last.open else 0)
    edge_dist = ((float(last.high) - float(last.close)) if side_i > 0 else
                 (float(last.close) - float(last.low))) / max(float(last.high) - float(last.low), 1e-12)
    if (last_side == side_i and last_body >= fresh_exhaust_body and
            last_range >= fresh_exhaust_range and edge_dist <= close_edge):
        return {"allow": False, "reason": "fresh_impulse_already_extended", "impulse_age": 0,
                "travel_atr": round(last_body, 3), "impulse_body_atr": round(last_body, 3),
                "impulse_range_atr": round(last_range, 3)}

    # Catch a staircase move: several same-direction H1 closes may consume the
    # route without producing one spectacular candle.
    run_bars = max(3, int(getattr(cfg, "EARLY_RUN_BARS_H1", 4)))
    run = bars[-run_bars:]
    run_net = ((float(run[-1].close) - float(run[0].open)) * side_i) / av
    directional = sum(1 for c in run if ((c.close - c.open) * side_i) > 0)
    run_min_dir = max(2, int(getattr(cfg, "EARLY_RUN_MIN_DIRECTIONAL_BARS", 3)))
    run_max = float(getattr(cfg, "EARLY_RUN_MAX_TRAVEL_ATR", 2.2))
    if directional >= run_min_dir and run_net >= run_max:
        return {"allow": False, "reason": "multi_bar_move_already_extended", "impulse_age": run_bars - 1,
                "travel_atr": round(run_net, 3), "directional_bars": directional}

    # Use the most recent qualifying impulse, not the largest historical one.
    # Recency is what matters for deciding whether the current setup is late.
    window = bars[-lookback:]
    found = None
    for offset in range(len(window) - 1, -1, -1):
        c = window[offset]
        age = len(window) - 1 - offset
        candle_side = 1 if c.close > c.open else (-1 if c.close < c.open else 0)
        if candle_side != side_i:
            continue
        body_atr = abs(float(c.close) - float(c.open)) / av
        range_atr = (float(c.high) - float(c.low)) / av
        if body_atr >= min_body and range_atr >= min_range:
            found = (age, c, body_atr, range_atr)
            break
    if not found:
        return {"allow": True, "reason": "no_prior_impulse", "impulse_age": None, "travel_atr": 0.0}
    age, impulse, body_atr, range_atr = found
    origin = float(impulse.high) if side_i < 0 else float(impulse.low)
    travel = ((origin - float(last.close)) / av) if side_i < 0 else ((float(last.close) - origin) / av)
    if age <= max_age and travel < max_travel:
        return {"allow": True, "reason": "impulse_is_fresh", "impulse_age": age,
                "travel_atr": round(travel, 3), "impulse_body_atr": round(body_atr, 3)}
    if travel <= retest:
        # Stage85 (C65-3): a close far beyond the impulse origin is not a retest
        # of it.  Same decision (allow), honest journal label.
        reason = ("beyond_origin" if getattr(cfg, "STAGE85_EARLY_ENTRY_BEYOND_ORIGIN_LABEL", True)
                  and travel < -retest else "retest_of_origin")
        return {"allow": True, "reason": reason, "impulse_age": age,
                "travel_atr": round(travel, 3), "impulse_body_atr": round(body_atr, 3)}
    if travel >= max_travel or age > max_age:
        return {"allow": False, "reason": "late_after_impulse", "impulse_age": age,
                "travel_atr": round(travel, 3), "impulse_body_atr": round(body_atr, 3)}
    return {"allow": True, "reason": "travel_still_early", "impulse_age": age,
            "travel_atr": round(travel, 3), "impulse_body_atr": round(body_atr, 3)}


def guard_event(by_tf: dict, side, quality: int | float | None = None) -> dict:
    """Canonical final OHLC gate for an event produced by another module.

    It never creates direction. A local weak 1–2 candle counter-move is context;
    hard veto requires confirming H4 contradiction.
    range/noise and movement quality only make a small bounded quality change.
    """
    if isinstance(side, str):
        side_i = 1 if side.upper() == "LONG" else -1 if side.upper() == "SHORT" else 0
    else:
        side_i = 1 if side == 1 else -1 if side == -1 else 0
    adj = setup_adjustment(by_tf, side_i) if side_i else {"allow": True, "quality_delta": 0, "available": False, "score": 50.0}
    out = dict(adj)
    if quality is not None:
        out["quality"] = int(max(0, min(100, round(float(quality) + int(adj.get("quality_delta", 0))))))
    return out


def capped_event_quality(guard: dict, source_quality: int | float, module_cap: int) -> int:
    """Этап 27B: do not exceed the module's OWN quality ceiling after OHLC guard.

    Only call for modules with an explicit local cap. The old behavior remains
    available through config rollback; OHLC gate veto is not changed.
    """
    proposed = guard.get("quality", source_quality)
    if not getattr(cfg, "STAGE27B_MODULE_QUALITY_CAP_AFTER_GUARD", True):
        return proposed
    try:
        value = float(proposed)
        if not math.isfinite(value):
            value = float(source_quality)
        return max(0, min(int(module_cap), int(round(value))))
    except (ValueError, TypeError, OverflowError):
        return max(0, min(int(module_cap), int(source_quality)))


def chase_into_level_check(by_tf: dict, side) -> dict:
    """Stage118: «поздний вход за большими свечами» (Monxaiding_Traid, правило 5).

    Блок нового входа, если последние 1–3 закрытые H1 подряд идут в сторону
    сделки, их тела вместе больше STAGE118_CHASE_BODY_SUM_ATR × ATR и цена
    закрылась в пределах STAGE118_CHASE_LEVEL_ATR × ATR от ближайшего
    сопротивления (LONG) / поддержки (SHORT) — экстремума H1 до этой серии.
    Дополняет early_entry_check: тот ловит растянутый ход без учёта уровня,
    этот — разгон прямо в уровень. Только закрытые свечи, направление не создаёт.
    """
    from analysis import closed_candles
    if isinstance(side, str):
        side_i = 1 if side.upper() == "LONG" else -1 if side.upper() == "SHORT" else 0
    else:
        side_i = 1 if side == 1 else -1 if side == -1 else 0
    if not getattr(cfg, "STAGE118_PATTERN_CHASE_INTO_LEVEL", True) or side_i not in (-1, 1):
        return {"allow": True, "reason": "disabled"}
    bars = closed_candles((by_tf or {}).get("H1") or [], 60)
    look = max(6, int(getattr(cfg, "STAGE118_CHASE_LEVEL_LOOKBACK_H1", 18)))
    if len(bars) < look + 16:
        return {"allow": True, "reason": "insufficient_data"}
    av = float(atr(bars, 14) or 0)
    if not math.isfinite(av) or av <= 0:
        return {"allow": True, "reason": "insufficient_atr"}
    run_body = 0.0
    run_bars = 0
    for c in reversed(bars[-3:]):
        move = (float(c.close) - float(c.open)) * side_i
        if move <= 0:
            break
        run_body += move
        run_bars += 1
    body_atr = run_body / av
    # Уровень — экстремум до последних трёх свечей (сама серия его не рисует).
    ref = bars[-(look + 3):-3]
    level = max(float(c.high) for c in ref) if side_i > 0 else min(float(c.low) for c in ref)
    dist_atr = abs(level - float(bars[-1].close)) / av
    out = {"allow": True, "reason": "no_chase", "run_bars": run_bars,
           "body_sum_atr": round(body_atr, 3), "level": level, "level_dist_atr": round(dist_atr, 3)}
    if (body_atr > float(getattr(cfg, "STAGE118_CHASE_BODY_SUM_ATR", 2.0))
            and dist_atr <= float(getattr(cfg, "STAGE118_CHASE_LEVEL_ATR", 0.5))):
        out.update(allow=False, reason="chase_into_level")
    return out
