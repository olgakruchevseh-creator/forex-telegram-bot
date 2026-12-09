"""Проекция зоны и времени следующего подтверждённого ZigZag-pivot."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
from pathlib import Path

import config as cfg
from analysis import Swing, atr, closed_candles

log = logging.getLogger(__name__)

TF_MINUTES = {"W1": 10080, "D1": 1440, "H4": 240, "H1": 60}


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "next_pivot_state.json"


def _load() -> dict:
    try:
        value = json.loads(_path().read_text())
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(value: dict) -> None:
    dest = _path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    tmp.replace(dest)


def _percentile(values: list[float], part: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    position = (len(ordered)-1)*part
    low, high = int(position), min(len(ordered)-1, int(position)+1)
    fraction = position-low
    return ordered[low]*(1-fraction)+ordered[high]*fraction


def _projection_swings(tf: str, bars: list) -> list[Swing]:
    """Расширенная история pivot только для статистики этого модуля."""
    width = max(2, int(cfg.ZIGZAG_MIN_BARS))
    candidates = []
    for index in range(width, len(bars)-width):
        area = bars[index-width:index+width+1]
        high = bars[index].high >= max(item.high for item in area)
        low = bars[index].low <= min(item.low for item in area)
        if high and low:
            others = [item for item in area if item is not bars[index]]
            neighbour_mid = ((max(item.high for item in others) + min(item.low for item in others)) / 2) if others else bars[index].close
            high = abs(bars[index].high-neighbour_mid) >= abs(bars[index].low-neighbour_mid)
            low = not high
        if high:
            candidates.append(Swing(index, bars[index].high, "high"))
        elif low:
            candidates.append(Swing(index, bars[index].low, "low"))
    threshold = max(
        bars[-1].close*float(cfg.ZIGZAG_PCT.get(tf, .18))/100*.55,
        atr(bars, 14)*float(getattr(cfg, "ZIGZAG_MIN_MOVE_ATR", .55)),
    )
    def _keep(need: float) -> list:
        kept = []
        for point in candidates:
            if not kept:
                kept.append(point)
            elif point.kind == kept[-1].kind:
                more_extreme = point.price > kept[-1].price if point.kind == "high" else point.price < kept[-1].price
                if more_extreme:
                    kept[-1] = point
            elif abs(point.price-kept[-1].price) >= need:
                kept.append(point)
        return kept

    points = _keep(threshold)
    if len(points) < 4:
        points = _keep(threshold * 0.65)
    return points[-80:]


def _zone_quality(bars: list, points: list[Swing], zone_low: float, zone_high: float,
                  target_kind: str, av: float) -> dict:
    """Score whether the projected Pivot overlaps a historically respected area.

    This is deliberately direction-neutral: it can only adjust confidence in the
    already projected zone. Recent confirmed swing touches count more than old
    ones; repeated closes through the far side of the area reduce its quality.
    """
    if not bars or not points or av <= 0:
        return {"score": 50, "adjust": 0, "touches": 0, "violations": 0,
                "recency": 0.0, "confirmed": False}
    middle = (zone_low + zone_high) / 2
    tolerance = max((zone_high-zone_low) * .60, av * float(getattr(cfg, "NEXT_PIVOT_ZONE_TOUCH_ATR", .35)))
    last_index = len(bars)-1
    decay_bars = max(24.0, float(getattr(cfg, "NEXT_PIVOT_ZONE_RECENCY_BARS", 96)))
    relevant = []
    for point in points[:-1]:  # current origin is not historical confirmation of the target zone
        if point.kind != target_kind or abs(point.price-middle) > tolerance:
            continue
        age = max(0, last_index-point.index)
        relevant.append(math.exp(-age/decay_bars))
    touches = len(relevant)
    recency = max(relevant, default=0.0)

    # A resistance-like high zone loses quality after repeated closes above it;
    # a support-like low zone loses quality after repeated closes below it.
    lookback = bars[-min(len(bars), int(decay_bars*1.5)):]
    buffer = av * .12
    if target_kind == "high":
        violations = sum(1 for b in lookback if b.close > zone_high + buffer)
    else:
        violations = sum(1 for b in lookback if b.close < zone_low - buffer)

    if touches == 0:
        return {"score": 50, "adjust": 0, "touches": 0, "violations": violations,
                "recency": 0.0, "confirmed": False}
    weighted = sum(relevant)
    raw = 50 + min(28, weighted*13) + min(10, touches*2) - min(28, violations*4)
    score = max(15, min(90, int(round(raw))))
    # Bounded evidence group: zone history must never choose/flip direction.
    adjust = max(-8, min(8, int(round((score-50)/5))))
    return {"score": score, "adjust": adjust, "touches": touches,
            "violations": violations, "recency": round(recency, 3), "confirmed": True}


def _tf_projection(tf: str, raw: list) -> dict | None:
    bars = closed_candles(raw or [], TF_MINUTES[tf])
    if len(bars) < 35:
        return None
    points = _projection_swings(tf, bars)
    minimum = int(getattr(cfg, "NEXT_PIVOT_MIN_SAMPLES", 8))
    if len(points) < minimum+3:
        return None
    origin, previous = points[-1], points[-2]
    previous_leg = abs(origin.price-previous.price)
    previous_bars = max(1, origin.index-previous.index)
    if previous_leg <= 0:
        return None
    ratios, bar_ratios, continuation = [], [], []
    for i in range(2, len(points)):
        start, pivot, end = points[i-2], points[i-1], points[i]
        if pivot.kind != origin.kind:
            continue
        base_leg = abs(pivot.price-start.price)
        if base_leg <= 0:
            continue
        ratios.append(abs(end.price-pivot.price)/base_leg)
        bar_ratios.append(max(1, end.index-pivot.index)/max(1, pivot.index-start.index))
        continuation.append(end.price > start.price if end.kind == "high" else end.price < start.price)
    if len(ratios) < minimum:
        return None
    direction = 1 if origin.kind == "low" else -1
    if getattr(cfg, "STAGE67_PIVOT_ORIGIN_INTACT", True):
        # Stage67: the leg starts at ``origin`` only while price has not closed
        # beyond it. A close below the origin LOW (above the origin HIGH) means
        # the extreme is still forming (no 3-bar fractal yet in a running
        # decline/advance): the «next HIGH» from that low would point LONG
        # while price is making new lows. No projection until a new origin.
        last_close = bars[-1].close
        if (direction > 0 and last_close < origin.price) or (direction < 0 and last_close > origin.price):
            return None
    zone_a = origin.price+direction*previous_leg*_percentile(ratios, .25)
    zone_b = origin.price+direction*previous_leg*_percentile(ratios, .75)
    zone_low, zone_high = sorted((zone_a, zone_b))
    av = atr(bars, 14)
    minimum_width = av*float(getattr(cfg, "NEXT_PIVOT_MIN_ZONE_ATR", .25))
    if zone_high-zone_low < minimum_width:
        middle = (zone_high+zone_low)/2
        zone_low, zone_high = middle-minimum_width/2, middle+minimum_width/2
    time_values = [previous_bars*value for value in bar_ratios]
    elapsed = max(0, len(bars)-1-origin.index)
    bars_low = max(0, int(round(_percentile(time_values, .25)))-elapsed)
    bars_high = max(bars_low, int(round(_percentile(time_values, .75)))-elapsed)
    continuation_probability = sum(continuation)/len(continuation)
    target_kind = "high" if direction > 0 else "low"
    structure = ("HH" if continuation_probability >= .5 else "LH") if target_kind == "high" else (
        "LL" if continuation_probability >= .5 else "HL")
    probability = int(round(max(continuation_probability, 1-continuation_probability)*100))
    if getattr(cfg, "STAGE85_PIVOT_PROBABILITY_SHRINK", True):
        # Stage85 (C67-1): max(p̂, 1−p̂) over 10–18 legs is biased up — at a true
        # 50% its mean is ≈59% and 21% of pure noise passed the Navigator gate
        # 65 (synthetic 250-H1 windows).  Posterior predictive with a symmetric
        # Beta(a, a) prior centred on 50%: (k + a)/(n + 2a).  a = 7 keeps the
        # noise pass rate below 5%; the side (HH/LH) is unchanged.
        prior = max(0.0, float(getattr(cfg, "NEXT_PIVOT_PRIOR_STRENGTH", 7.0)))
        hits = max(sum(continuation), len(continuation)-sum(continuation))
        probability = int(round((hits+prior)/(len(continuation)+2*prior)*100))
    current = bars[-1].close
    margin = av*float(getattr(cfg, "NEXT_PIVOT_NEAR_ATR", .55))
    distance = max(0.0, zone_low-current) if direction > 0 else max(0.0, current-zone_high)
    approaching = current <= zone_high+margin if direction > 0 else current >= zone_low-margin
    zone_quality = _zone_quality(bars, points, zone_low, zone_high, target_kind, av)
    probability = max(30, min(94, probability + int(zone_quality["adjust"])))
    return {
        "tf": tf, "side": "LONG" if direction > 0 else "SHORT",
        "kind": target_kind, "structure": structure, "zone_low": zone_low, "zone_high": zone_high,
        "bars_low": bars_low, "bars_high": bars_high, "samples": len(ratios),
        "probability": probability, "zone_quality": zone_quality,
        "near": approaching and distance <= margin,
        "distance_atr": round(distance/av, 2) if av else 0.0,
        "pivot_dt": bars[origin.index].dt, "current": current,
    }


def analyze_symbol(symbol: str, by_tf: dict) -> dict | None:
    projections = {tf: _tf_projection(tf, by_tf.get(tf) or []) for tf in ("H1", "H4", "D1", "W1")}
    primary = projections.get("H1")
    if not primary:
        return None
    available = [item for item in projections.values() if item]
    aligned = sum(item["side"] == primary["side"] for item in available)
    result = dict(primary)
    bars = closed_candles(by_tf.get("H1") or [], TF_MINUTES["H1"])
    result.update({"symbol": symbol, "aligned": aligned, "available": len(available),
                   "closed_h1": bars[-1].dt})
    recent = bars[-12:]
    path = sum(abs(b.close-a.close) for a, b in zip(recent, recent[1:]))
    efficiency = abs(recent[-1].close-recent[0].close)/path if len(recent) > 1 and path else 0.0
    weak_structure = result["structure"] in ("LH", "HL")
    result["main_score"] = int(result["probability"])
    result["flat_score"] = max(15, min(70, int(round((1-efficiency)*70))))
    result["reaction_score"] = (max(55, int(result["probability"])) if weak_structure
                                else max(15, min(55, 100-int(result["probability"]))))
    return result



def analyze_session_symbol(symbol: str, by_tf: dict, session_hours: int = 8, strength: dict | None = None) -> dict | None:
    """Сессионная версия Next Pivot: всегда даёт оценочный путь при наличии H1.

    Сначала используется полноценная статистическая Pivot-модель. Если истории
    недостаточно, строится консервативная оценка по закрытым H1/H4/D1 и ATR.
    Это не подменяет подтверждённый Pivot: поле ``estimated`` явно отделяет
    резервную оценку от статистической проекции.
    """
    result = analyze_symbol(symbol, by_tf)
    if result:
        result = dict(result)
        result["estimated"] = False
    else:
        bars = closed_candles(by_tf.get("H1") or [], TF_MINUTES["H1"])
        if len(bars) < 20:
            return None
        av = atr(bars, 14)
        if not av:
            return None
        # Закрытые свечи: H1 задаёт импульс, H4/D1 подтверждают режим.
        votes = []
        tf_signs = []
        for tf, lookback, weight in (("H1", 6, 3), ("H4", 4, 2), ("D1", 3, 1)):
            tfbars = closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])
            if len(tfbars) >= lookback + 1:
                delta = tfbars[-1].close - tfbars[-1-lookback].close
                if delta:
                    sign = 1 if delta > 0 else -1
                    votes.extend([sign] * weight)
                    tf_signs.append(sign)
        if not votes:
            delta = bars[-1].close - bars[-7].close
            sign = 1 if delta > 0 else (-1 if delta < 0 else 0)
            votes = [sign] if sign else []
            if sign:
                tf_signs.append(sign)
        score = sum(votes)
        # Ничья голосов не становится LONG. Направление есть только при перевесе.
        direction = 1 if score > 0 else (-1 if score < 0 else 0)
        agreement = sum(1 for vote in votes if vote == direction) / max(1, len(votes)) if direction else 0.0
        tf_available = 0
        tf_aligned = 0
        current = bars[-1].close
        # Цель ограничена горизонтом сессии: слабый сценарий рисуется ближе,
        # сильный — дальше, но не выдаётся за точную будущую цену.
        travel = av * (0.65 + 0.55 * agreement)
        middle = current + direction * travel
        half = max(av * float(getattr(cfg, "NEXT_PIVOT_MIN_ZONE_ATR", .25)) / 2, av * .18)
        zone_low, zone_high = sorted((middle-half, middle+half))
        estimate_score = int(round(51 + 10 * agreement)) if direction else 50
        inside = zone_low <= current <= zone_high if direction else False
        result = {
            "tf": "H1", "side": ("LONG" if direction > 0 else "SHORT") if direction else None,
            "kind": ("high" if direction > 0 else "low") if direction else None,
            "structure": "н/д",
            "zone_low": zone_low, "zone_high": zone_high,
            "bars_low": max(1, min(int(session_hours), 2)),
            "bars_high": max(3, int(session_hours)), "samples": 0,
            "probability": None, "estimate_score": estimate_score, "near": inside,
            "distance_atr": round(abs(middle-current)/av, 2),
            "pivot_dt": bars[-1].dt, "current": current, "symbol": symbol,
            "aligned": sum(1 for sign in tf_signs if sign == direction), "available": len(tf_signs),
            "closed_h1": bars[-1].dt, "estimated": True,
            "main_score": None, "flat_score": None,
            "reaction_score": None,
            "zone_quality": {"score": 50, "adjust": 0, "touches": 0, "violations": 0,
                             "recency": 0.0, "confirmed": False},
        }
    result["_strength"] = strength or {}
    result["zone_passed"] = False
    if getattr(cfg, "STAGE30A_PIVOT_SIDE_GUARD", True) and result.get("side"):
        # Stage30A-fix B5: a LONG target of «ВЕРШИНЫ» already below the last
        # closed H1 (or SHORT «ОСНОВАНИЯ» above it) is a PASSED zone, not a
        # direction. Inside the zone stays «цена в зоне» as before.
        current = float(result.get("current") or 0)
        low, high = float(result["zone_low"]), float(result["zone_high"])
        passed = (current > high) if result["side"] == "LONG" else (current < low)
        if passed:
            log.info("NEXT_PIVOT_ZONE_PASSED symbol=%s side=%s zone=%.5f-%.5f current=%.5f",
                     symbol, result["side"], low, high, current)
            result["zone_passed"] = True
            result["passed_side"] = result["side"]
            result["side"] = None
            result["kind"] = None
    try:
        import market_state
        si = 1 if result.get("side") == "LONG" else -1
        result["market_state"] = market_state.build(symbol, by_tf, si).as_dict()
    except Exception:
        result["market_state"] = None

    # Сессионный горизонт жёсткий: статистический Pivot за его пределами не
    # выдаём за цель текущей сессии. 0 H1 означает, что зона уже активна.
    session_hours = max(1, int(session_hours))
    result["pivot_active"] = int(result.get("bars_high", 0)) == 0 or (
        float(result["zone_low"]) <= float(result["current"]) <= float(result["zone_high"])
    )
    result["inside_session"] = bool(result["pivot_active"] or int(result.get("bars_low", 999)) <= session_hours)
    result["outside_session"] = not result["inside_session"]
    try:
        import classic_pivot_points
        result["classic_pivots"] = classic_pivot_points.build(
            symbol, by_tf, float(result.get("current") or 0), result.get("side")
        )
    except Exception:
        log.exception("NEXT_PIVOT_CLASSIC_LEVELS_FAILED symbol=%s", symbol)
        result["classic_pivots"] = {"available": False, "reason": "error"}
    if not result.get("side"):
        result["estimated"] = True
        result["probability"] = None
        result["zigzag_check"] = "нет направленного импульса"
        result["zigzag_conflict"] = False
        result["smc_confirmations"] = []
        result["smc_cautions"] = []
        result["smc_adjust"] = 0
        result["ohlc"] = {"available": False}
        result["ohlc_adjust"] = 0
        result["pair_character"] = {}
        return result

    # Независимая структурная сверка ZigZag. При 0/3 штраф теперь существенный:
    # статистическая гипотеза остаётся видимой, но не выглядит равной 2/3–3/3.
    try:
        import zigzag_scanner
        zz = zigzag_scanner.analyze_symbol(symbol, by_tf)
        directions = zz.get("zigzag_directions") or {}
        side_n = 1 if result["side"] == "LONG" else -1
        checks = [int(directions.get(tf) or 0) for tf in ("D1", "H4", "H1") if tf in directions]
        agree = sum(v == side_n for v in checks)
        oppose = sum(v == -side_n for v in checks)
        result["zigzag_check"] = f"{agree}/{len(checks)}" if checks else "нет данных"
        result["zigzag_conflict"] = bool(checks and agree == 0 and oppose >= 2)
        if checks:
            if len(checks) >= 3:
                # RANGE — не конфликт. Полный штраф только если против минимум два ТФ.
                if agree == 0 and oppose < 2:
                    zz_adjust = -6
                else:
                    zz_adjust = {0: -16, 1: -8, 2: 4, 3: 8}.get(agree, 0)
            else:
                directional = agree + oppose
                zz_adjust = int(round((agree/max(1, directional)-.5)*16)) if directional else 0
            if result.get("estimated"):
                result["estimate_score"] = max(0, min(100, int(result.get("estimate_score") or 0) + zz_adjust))
            else:
                result["probability"] = max(35, min(92, int(result["probability"]) + zz_adjust))
    except Exception:
        log.exception("NEXT_PIVOT_ZIGZAG_CONTEXT_FAILED symbol=%s", symbol)
        result["zigzag_check"] = "ошибка сверки"
        result["zigzag_conflict"] = False

    # Новые SMC-модули используются как независимые группы подтверждения, а не
    # как множество одинаковых голосов. Это защищает от двойного подсчёта FVG/SMC.
    confirmations, cautions = [], []
    side_n = 1 if result["side"] == "LONG" else -1
    try:
        import premium_discount, erl, bpr, inducement, displacement, order_block
        pd = premium_discount.analyze_symbol(symbol, by_tf, side_n)
        if pd and pd.alignment > 0: confirmations.append("Premium/Discount")
        elif pd and pd.alignment < 0: cautions.append("Premium/Discount")
        ec = erl.analyze_symbol(symbol, by_tf, side_n)
        if ec and ec.alignment > 0: confirmations.append("ERL")
        elif ec and ec.alignment < 0: cautions.append("ERL")
        bc = bpr.analyze_symbol(symbol, by_tf, side_n)
        if bc and bc.alignment > 0: confirmations.append("BPR")
        elif bc and bc.alignment < 0: cautions.append("BPR")
        ic = inducement.analyze_symbol(symbol, by_tf, side_n)
        if ic and ic.alignment > 0: confirmations.append("IDM")
        elif ic and ic.alignment < 0: cautions.append("IDM")
        dc = displacement.confirm_direction(by_tf, result["side"], "H1")
        opposite = displacement.confirm_direction(by_tf, "SHORT" if result["side"] == "LONG" else "LONG", "H1")
        if dc: confirmations.append("Displacement")
        elif opposite: cautions.append("Displacement")
        obs=[]
        for tf in ("H4", "H1"):
            bars_tf=closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])
            ob=order_block.newest_block(symbol, tf, bars_tf) if bars_tf else None
            if ob: obs.append(ob)
        if any(ob.side == result["side"] for ob in obs): confirmations.append("Order Block")
        elif any(ob.side != result["side"] for ob in obs): cautions.append("Order Block")
    except Exception:
        log.exception("NEXT_PIVOT_SMC_CONTEXT_FAILED symbol=%s", symbol)

    # POC и AMD+CRT — отдельные группы. Используем только свежие подтверждённые
    # состояния; отсутствие сетапа не штрафует прогноз.
    strength = result.pop("_strength", {}) if isinstance(result.get("_strength", {}), dict) else {}
    if strength:
        try:
            import poc_profile
            pc = poc_profile.detect(symbol, by_tf, strength)
            if pc and pc.get("side") == result["side"]: confirmations.append("POC")
            elif pc: cautions.append("POC")
        except Exception:
            log.exception("NEXT_PIVOT_POC_CONTEXT_FAILED symbol=%s", symbol)
        try:
            import amd_power_of_three, crt_candle_range
            h1=closed_candles(by_tf.get("H1") or [],60); h4=closed_candles(by_tf.get("H4") or [],240); m15=closed_candles(by_tf.get("M15") or [],15)
            amd=amd_power_of_three.detect_amd(symbol,h1,h4,m15,strength)
            crt=crt_candle_range.detect_crt(symbol,h1,h4,m15,strength)
            directional=[x for x in (amd,crt) if x and not x.get("late")]
            if directional:
                if any(x.get("side") == result["side"] for x in directional): confirmations.append("AMD/CRT")
                if any(x.get("side") != result["side"] for x in directional): cautions.append("AMD/CRT")
        except Exception:
            log.exception("NEXT_PIVOT_AMD_CRT_CONTEXT_FAILED symbol=%s", symbol)

    # Максимум ±12 пунктов от всех новых слоёв вместе: они уточняют статистику,
    # но не могут самостоятельно перевернуть Pivot-модель.
    smc_adjust = max(-12, min(12, len(set(confirmations))*2 - len(set(cautions))*3))
    # OHLC is a separate bounded movement-quality group. It may soften a weak
    # 1–2 candle counter projection, but never chooses the pivot direction.
    try:
        import ohlc_movement
        oc = ohlc_movement.setup_adjustment(by_tf, side_n)
        ohlc_adjust = int(oc.get("quality_delta", 0))
        if oc.get("weak_reversal"):
            ohlc_adjust = min(ohlc_adjust, -5)
    except Exception:
        oc, ohlc_adjust = {"available": False}, 0
    if result.get("estimated"):
        # Diagnostic score may absorb bounded context, but it is not a probability
        # and never enters the statistical Pivot probability field.
        estimate = int(result.get("estimate_score") or 0) + smc_adjust + ohlc_adjust
        if result["outside_session"]:
            estimate -= 12
        result["estimate_score"] = max(0, min(100, estimate))
        result["probability"] = None
    else:
        result["probability"] = max(30, min(94, int(result["probability"]) + smc_adjust + ohlc_adjust))
        if result["outside_session"]:
            result["probability"] = max(30, int(result["probability"]) - 12)
    result["smc_confirmations"] = sorted(set(confirmations))
    result["smc_cautions"] = sorted(set(cautions))
    result["smc_adjust"] = smc_adjust
    result["ohlc"] = oc
    result["ohlc_adjust"] = ohlc_adjust
    if result.get("estimated"):
        result["main_score"] = result["flat_score"] = result["reaction_score"] = None
    else:
        main = max(1, int(result["probability"]))
        flat = max(1, int(result.get("flat_score") or max(15, 100 - main)))
        react = max(1, int(result.get("reaction_score") or max(15, 90 - main)))
        total = main + flat + react
        result["main_score"] = int(round(100 * main / total))
        result["flat_score"] = int(round(100 * flat / total))
        result["reaction_score"] = max(0, 100 - result["main_score"] - result["flat_score"])
    try:
        import pair_character_matrix
        result["pair_character"] = pair_character_matrix.attach_interaction(pair_character_matrix.analyze(symbol, by_tf, strength or {}), by_tf=by_tf)
    except Exception:
        result["pair_character"] = {}
    return result

def _price(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def compact_line(result: dict | None) -> str:
    if not result:
        return "нет надёжной проекции"
    kind = "ВЕРШИНА" if result["kind"] == "high" else "ОСНОВАНИЕ"
    metric = (f"оценка, не вероятность · {int(result.get('estimate_score') or 0)}/100"
              if result.get("estimated") else
              f"частота исторической проекции · {int(result.get('probability') or 0)}%")
    return (f"{kind} {result['structure']} · {_price(result['symbol'], result['zone_low'])}–"
            f"{_price(result['symbol'], result['zone_high'])} · через {result['bars_low']}–"
            f"{result['bars_high']} H1 · {metric} · ТФ {result['aligned']}/{result['available']}")


def format_near(result: dict) -> str:
    icon = "🟢" if result["side"] == "LONG" else "🔴"
    reaction = "SHORT" if result["side"] == "LONG" else "LONG"
    reaction_icon = "🔴" if reaction == "SHORT" else "🟢"
    kind = "ВЕРШИНЫ" if result["kind"] == "high" else "ОСНОВАНИЯ"
    inside = float(result["zone_low"]) <= float(result["current"]) <= float(result["zone_high"])
    probability = result.get("probability")
    if probability is None:
        probability = int(result.get("estimate_score") or 0)
        probability_label = f"Оценка пути, не вероятность: {probability}/100"
    else:
        probability_label = f"Вероятность структуры: {probability}%"
    title = ("🔭 ЦЕНА В ЗОНЕ ВЕРОЯТНОГО PIVOT" if inside else
             ("🔭 ПРИБЛИЖЕНИЕ К ВЕРОЯТНОМУ PIVOT" if int(probability) >= 75 and not result.get("estimated")
              else "🔭 ПРИБЛИЖЕНИЕ К ЗОНЕ ВОЗМОЖНОГО PIVOT"))
    bars_low = max(1, int(result["bars_low"]))
    bars_high = max(bars_low+2, int(result["bars_high"]))
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", title, "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {result['symbol']}", f"Текущее движение: {result['side']} {icon}",
        f"Ожидаемая зона {kind}: {_price(result['symbol'], result['zone_low'])}–{_price(result['symbol'], result['zone_high'])}",
        f"Предполагаемая структура: {result['structure']}",
        *(([f"📍 Цена уже находится в ожидаемой Pivot-зоне",
             f"Возможная реакция может сформироваться в пределах ближайших {bars_low}–{bars_high} закрытых H1"])
          if inside else
          [f"Ожидаемое окно: в пределах ближайших {bars_low}–{bars_high} закрытых H1"]),
        f"Исторических сравнений: {result['samples']}", probability_label,
        f"Согласование проекций: {result['aligned']} из {result['available']} ТФ",
        f"🟢/🔴 Основной путь к Pivot: {result.get('main_score', probability)}%",
        f"🟡 Риск отката или флэта по пути: {result.get('flat_score', 0)}%",
        f"{reaction_icon} Вероятность реакции {reaction} после зоны: {result.get('reaction_score', 0)}%",
        f"Возможная следующая реакция: {reaction} {reaction_icon} · требует отдельного подтверждения H1/M15", "",
        "⚠️ Факт: цена приблизилась к статистической зоне следующего ZigZag-pivot. Это зона возможного отката или разворота, а не гарантированная точка.",
    ])


def _verified_h1_chart_bars(by_tf: dict, limit: int = 40):
    """Return only genuine H1 candles for charting; never relabel M15/other data as H1."""
    raw = by_tf.get("H1") or []
    bars = closed_candles(raw, 60)
    if len(bars) < 3:
        raise ValueError("H1 chart blocked: insufficient closed H1 candles")
    # closed_candles may validate closure but the visual layer additionally verifies
    # the timestamp cadence. Accept small feed jitter, reject M15/M30/H4 masquerading as H1.
    def _ts(bar):
        for name in ("time", "datetime", "timestamp", "date"):
            value = getattr(bar, name, None)
            if value is not None:
                return value
        return None
    stamps = [_ts(b) for b in bars[-8:]]
    stamps = [s for s in stamps if s is not None]
    if len(stamps) >= 3:
        from datetime import datetime
        def _seconds(v):
            if isinstance(v, datetime):
                return v.timestamp()
            if isinstance(v, (int, float)):
                x = float(v)
                return x / 1000.0 if x > 10_000_000_000 else x
            text = str(v).replace("Z", "+00:00")
            return datetime.fromisoformat(text).timestamp()
        vals = [_seconds(v) for v in stamps]
        gaps = [abs(b-a)/60.0 for a,b in zip(vals, vals[1:]) if b != a]
        regular = [g for g in gaps if g < 180]  # ignore weekend/session gaps
        if regular and not all(55 <= g <= 65 for g in regular):
            raise ValueError(f"H1 chart blocked: candle cadence is not H1 ({regular})")
    return bars[-limit:]


def render_chart(result: dict, by_tf: dict) -> io.BytesIO:
    """PNG: свечи, зона Pivot и три независимых сценария движения."""
    from PIL import Image, ImageDraw, ImageFont

    bars = _verified_h1_chart_bars(by_tf, 40)
    width, height = 1200, 720
    image = Image.new("RGB", (width, height), "#10131d")
    draw = ImageDraw.Draw(image, "RGBA")
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17)
    except OSError:
        # Pillow обычно содержит DejaVuSans и умеет найти его по имени.
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 22)
            small = ImageFont.truetype("DejaVuSans.ttf", 17)
        except OSError:
            font = ImageFont.load_default(size=22)
            small = ImageFont.load_default(size=17)
    # Правая колонка зарезервирована только для шкалы цены: это не даёт
    # 5-значным котировкам обрезаться краем PNG.
    left, right, top, bottom = 75, 1045, 70, 615
    price_label_x = right + 14
    current = float(result["current"])
    av = atr(bars, 14) if len(bars) >= 15 else max(abs(result["zone_high"]-result["zone_low"]), current*.0005)
    direction = 1 if result.get("side") == "LONG" else (-1 if result.get("side") == "SHORT" else 0)
    zone_mid = (float(result["zone_low"])+float(result["zone_high"]))/2
    reaction_price = zone_mid-direction*av*.9
    pullback_price = current-direction*av*.5
    prices = [current, result["zone_low"], result["zone_high"], reaction_price, pullback_price]
    prices += [v for bar in bars for v in (bar.low, bar.high)]
    pmin, pmax = min(prices), max(prices)
    pad = max((pmax-pmin)*.10, av*.25)
    pmin, pmax = pmin-pad, pmax+pad
    historical = max(1, len(bars))
    future = max(8, min(14, int(result["bars_high"])+4))
    total = historical+future
    def x_at(index: float) -> float:
        return left+index/max(1, total-1)*(right-left)
    def y_at(price: float) -> float:
        return bottom-(price-pmin)/max(1e-12, pmax-pmin)*(bottom-top)
    for i in range(6):
        y = top+i*(bottom-top)/5
        draw.line((left, y, right, y), fill="#2a3040", width=1)
        value = pmax-i*(pmax-pmin)/5
        decimals = 3 if "JPY" in result["symbol"] else 5
        draw.text((price_label_x, y-9), f"{value:.{decimals}f}", fill="#9aa4b5", font=small)
    candle_w = max(4, int((right-left)/total*.55))
    for i, bar in enumerate(bars):
        x = x_at(i)
        color = "#37d67a" if bar.close >= bar.open else "#ff5c6c"
        draw.line((x, y_at(bar.high), x, y_at(bar.low)), fill=color, width=2)
        y1, y2 = y_at(bar.open), y_at(bar.close)
        draw.rectangle((x-candle_w/2, min(y1,y2), x+candle_w/2, max(y1,y2)+1), fill=color)
    if direction == 0:
        draw.text((left, 22), f"{result['symbol']} · СЛЕДУЮЩИЙ PIVOT · НИЧЬЯ ИМПУЛЬСА", fill="#f1f5fb", font=font)
        draw.text((left, 52), "H1/H4/D1 не дали перевеса. Направление не выбрано.", fill="#b9c3d3", font=small)
        draw.text((left, 688), "Оценочный путь · не торговая гарантия", fill="#9aa4b5", font=small)
        output = io.BytesIO()
        output.name = f"next_pivot_{result['symbol'].replace('/', '')}_tie.png"
        image.save(output, format="PNG", optimize=True)
        output.seek(0)
        return output
    start_x = x_at(historical-1)
    zone_x1 = x_at(historical-1+max(1, int(result["bars_low"])))
    zone_x2 = x_at(historical-1+max(3, int(result["bars_high"])))
    draw.rectangle((zone_x1, y_at(result["zone_high"]), zone_x2, y_at(result["zone_low"])),
                   fill="#4aa3ff35", outline="#62b0ff", width=3)
    target_x = (zone_x1+zone_x2)/2
    display_probability = int(result.get("display_probability") if result.get("display_probability") is not None
                              else (result.get("estimate_score") if result.get("estimated") else result.get("probability") or 0))
    weak_projection = bool(result.get("weak_projection", display_probability < 50))
    main_color = "#ffd44d" if weak_projection else ("#42e889" if direction > 0 else "#ff6575")
    # Основной путь к зоне. Вместо безымянных технических маркеров
    # пользователь видит смысл каждой линии/точки.
    draw.line((start_x, y_at(current), target_x, y_at(zone_mid)), fill=main_color, width=5)
    tip_x, tip_y = target_x, y_at(zone_mid)
    ang = math.atan2(tip_y - y_at(current), tip_x - start_x)
    arrow = 16
    wing = 0.62
    draw.polygon([(tip_x, tip_y),
                  (tip_x-arrow*math.cos(ang-wing), tip_y-arrow*math.sin(ang-wing)),
                  (tip_x-arrow*math.cos(ang+wing), tip_y-arrow*math.sin(ang+wing))], fill=main_color)
    # Альтернатива: локальный откат/флэт, затем повторный подход к Pivot.
    alt_x = x_at(historical+1)
    draw.line((start_x, y_at(current), alt_x, y_at(pullback_price), target_x, y_at(zone_mid)),
              fill="#ffd44d", width=4)
    # Реакция после достижения зоны.
    end_x = x_at(historical-1+future)
    draw.line((target_x, y_at(zone_mid), end_x, y_at(reaction_price)), fill="#d889ff", width=4)
    decimals = 3 if "JPY" in result["symbol"] else 5
    reaction = "SHORT" if direction > 0 else "LONG"
    # Фиксированная легенда не перекрывается, даже когда три цены находятся
    # очень близко друг к другу или окно Pivot начинается уже на следующей H1.
    # Легенда вынесена в верхнюю левую часть будущей области. Без стрелочных
    # glyph-символов: так исключаем □□□□ на образах без расширенного шрифта.
    legend_x, legend_y = 610, 96
    legend_right = right - 10
    draw.rounded_rectangle((legend_x-14, legend_y-12, legend_right, legend_y+92), radius=10,
                           fill="#171c29dd", outline="#353d50", width=2)
    draw.text((legend_x, legend_y),
              (f"К Pivot: {zone_mid:.{decimals}f} · оценка {display_probability}/100" if result.get("estimated")
               else f"К Pivot: {zone_mid:.{decimals}f} · ист. частота {display_probability}%"),
              fill=main_color, font=small)
    draw.text((legend_x, legend_y+31),
              f"Через откат: {pullback_price:.{decimals}f} · {result.get('flat_score', 0)}%",
              fill="#ffd44d", font=small)
    draw.text((legend_x, legend_y+62),
              f"После Pivot {reaction}: {reaction_price:.{decimals}f} · {result.get('reaction_score', 0)}%",
              fill="#d889ff", font=small)
    mode = "ОЦЕНОЧНЫЙ" if result.get("estimated") else "СТАТИСТИЧЕСКИЙ"
    weak_label = " · СЛАБАЯ ГИПОТЕЗА" if weak_projection else ""
    draw.text((left, 22), f"{result['symbol']} · СЛЕДУЮЩИЙ PIVOT · {result['structure']} · {mode}{weak_label}", fill="#f1f5fb", font=font)
    # Визуальный слой MTF: свечной холст H1, зона уточняется старшими/рабочими TF.
    # Расчёт Pivot и его вероятность здесь не меняются.
    draw.text((left, 49), "График: H1 · MTF-анализ: D1 · H4 · H1 · M15", fill="#b9c3d3", font=small)
    draw.text((left, 73), "Зона Pivot: статистика H1. H4/D1 только сверяют сторону, M15 зону не строит", fill="#9aa4b5", font=small)
    # Отделяем историю от будущей сессионной проекции.
    draw.line((start_x, top, start_x, bottom), fill="#8b95a8", width=2)
    draw.text((max(left, start_x-88), bottom-28), "СТАРТ ПРОЕКЦИИ", fill="#c9d1df", font=small)
    zone_label = "ОЖИДАЕМАЯ ВЕРШИНА" if direction > 0 else "ОЖИДАЕМОЕ ОСНОВАНИЕ"
    zone_text = (f"{zone_label} · оценка {display_probability}/100" if result.get("estimated")
                 else f"{zone_label} · ист. частота {display_probability}%")
    zone_bbox = draw.textbbox((0, 0), zone_text, font=small)
    zone_w = zone_bbox[2] - zone_bbox[0]
    zone_text_x = max(left, min(right-zone_w-8, zone_x1))
    zone_text_y = max(top+135, min(bottom-55, y_at(result["zone_high"])-32))
    draw.rounded_rectangle((zone_text_x-6, zone_text_y-3, zone_text_x+zone_w+6, zone_text_y+24),
                           radius=6, fill="#10131ddd")
    draw.text((zone_text_x, zone_text_y), zone_text,
              fill=("#ffd44d" if weak_projection else "#8cc8ff"), font=small)
    # Новостной слой входит прямо в картинку: маркер предупреждает, что
    # траектория после публикации может измениться и должна пересчитываться.
    markers = result.get("news_markers") or []
    if markers:
        risk_color = "#ff6575" if any(m.get("impact") == "HIGH" for m in markers) else "#ffd44d"
        label = " · ".join(f"{m.get('time')} {m.get('currency')}" for m in markers[:3])
        draw.rounded_rectangle((left, 636, 700, 674), radius=10, fill="#171c29dd", outline=risk_color, width=2)
        draw.text((left+12, 644), f"НОВОСТИ СЕССИИ: {label}", fill=risk_color, font=small)
    footer = "Оценочный путь" if result.get("estimated") else "Статистическая проекция"
    draw.text((740 if markers else left, 688), f"{footer} · не торговая гарантия",
              fill="#9aa4b5", font=small)
    output = io.BytesIO()
    output.name = f"next_pivot_{result['symbol'].replace('/', '')}_{result['pivot_dt'].replace(':', '-')}.png"
    image.save(output, format="PNG", optimize=True)
    output.seek(0)
    return output


def process_market(market: dict) -> list[dict]:
    state = _load()
    logic_version = 3
    first = not bool(state.get("bootstrapped")) or int(state.get("logic_version") or 0) != logic_version
    if first:
        # Старые ключи могли быть записаны как доставленные ещё до реальной
        # отправки. Новая версия начинает чистую историю, но первый снимок
        # использует только как исходную точку и ничего не объявляет задним числом.
        state["delivered"] = {}
        state["bootstrapped"] = True
        state["logic_version"] = logic_version
        h1_values = []
        for symbol in cfg.PAIRS:
            result = analyze_symbol(symbol, market.get(symbol) or {})
            if result and result.get("closed_h1"):
                h1_values.append(result["closed_h1"])
        state["bootstrap_h1"] = max(h1_values) if h1_values else ""
        state["pending"] = {}
        _save(state)
        return []
    delivered, pending, candidates = state.setdefault("delivered", {}), {}, []
    analyzed, near_count = [], 0
    for symbol in cfg.PAIRS:
        result = analyze_symbol(symbol, market.get(symbol) or {})
        if not result:
            continue
        analyzed.append((symbol, int(result["probability"]), int(result["samples"]), bool(result["near"])))
        if result["near"]:
            near_count += 1
        if (not result["near"]
                or result["samples"] < int(getattr(cfg, "NEXT_PIVOT_MIN_SAMPLES", 8))
                or result["probability"] < int(getattr(cfg, "NEXT_PIVOT_MIN_PROBABILITY", 65))):
            continue
        # После обновления версии ждём следующую закрытую H1, но не помечаем
        # текущую проекцию доставленной: на новом часу она сможет честно пройти.
        if state.get("bootstrap_h1") == result["closed_h1"]:
            continue
        if state.get("last_sent_h1") == result["closed_h1"]:
            continue
        # Одна исходная pivot-точка — одно уведомление, даже если при следующей
        # H1 границы статистической зоны немного пересчитались.
        # Тот же Pivot разрешено переоценить на следующей закрытой H1: зона,
        # расстояние и статус могли существенно измениться.
        key = f"{symbol}|{result['pivot_dt']}|{result['kind']}|{result['closed_h1']}"
        if key in delivered:
            continue
        alignment_ratio = float(result["aligned"])/max(1, int(result["available"]))
        rank = (int(result["probability"]), alignment_ratio, int(result["samples"]),
                -float(result.get("distance_atr") or 0))
        candidates.append((rank, key, result, market.get(symbol) or {}))
    output = []
    if candidates:
        _rank, key, result, by_tf = max(candidates, key=lambda item: item[0])
        text = format_near(result)
        digest = hashlib.sha256(text.encode()).hexdigest()[:20]
        pending[digest] = {"key": key, "h1": result["closed_h1"]}
        try:
            image = render_chart(result, by_tf)
        except ValueError:
            # Never crash the projection pipeline when chart data is unavailable;
            # live runs still require verified H1 data for an actual image.
            image = None
        output.append({"text": text, "image": image})
        log.info("NEXT_PIVOT_CANDIDATE_SELECTED symbol=%s probability=%s samples=%s distance_atr=%s h1=%s",
                 result["symbol"], result["probability"], result["samples"],
                 result.get("distance_atr"), result["closed_h1"])
    elif analyzed:
        best = max(analyzed, key=lambda item: (item[1], item[2]))
        log.info("NEXT_PIVOT_NO_ALERT best_symbol=%s best_probability=%s samples=%s near=%s near_candidates=%s reason=FILTER_OR_ALREADY_SENT",
                 best[0], best[1], best[2], best[3], near_count)
    else:
        log.info("NEXT_PIVOT_NO_ALERT reason=NO_STATISTICAL_PROJECTION")
    state["bootstrapped"], state["logic_version"], state["pending"] = True, logic_version, pending
    if len(delivered) > 500:
        state["delivered"] = dict(list(delivered.items())[-350:])
    _save(state)
    return output


def mark_delivered(text: str) -> bool:
    state = _load()
    digest = hashlib.sha256((text or "").encode()).hexdigest()[:20]
    item = (state.get("pending") or {}).pop(digest, None)
    if not item:
        return False
    state.setdefault("delivered", {})[item["key"]] = True
    state["last_sent_h1"] = item.get("h1", "")
    _save(state)
    return True
