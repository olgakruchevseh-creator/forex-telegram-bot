"""Отдельный ZigZag-сканер: структура, откат и подтверждённое нарушение."""
from __future__ import annotations
from chart_snapshot import freeze_by_tf

import json
import io
import logging
import math
import os
import re
from pathlib import Path
from statistics import median

import config as cfg
import stage27a_event_integrity as stage27a
import ohlc_movement

log = logging.getLogger("fxbot.zigzag")
TF_MINUTES = {"W1": 10080, "D1": 1440, "H4": 240, "H1": 60, "M15": 15, "M5": 5}
SCAN_TFS = ("D1", "H4", "H1", "M15", "M5")
_PENDING_CARDS: dict[str, tuple[dict, dict]] = {}


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "zigzag_state.json"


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


def _side(structure: str, phase: str) -> int:
    s, p = (structure or "").lower(), (phase or "").lower()
    if "флэт" in p or "сжатие" in s:
        return 0
    if "быч" in s or "higher high" in s or "higher low" in s:
        return 1
    if "медвеж" in s or "lower high" in s or "lower low" in s:
        return -1
    if "вверх" in p or "быч" in p:
        return 1
    if "вниз" in p or "медвеж" in p:
        return -1
    return 0


def _word(v: int) -> str:
    return "LONG" if v > 0 else "SHORT" if v < 0 else ""


def swing_label(kind: str, price: float, previous: float | None) -> str:
    """HH/LH/EQH for highs, HL/LL/EQL for lows; ``H``/``L`` for the first one.

    An exactly equal extreme is neither higher nor lower. It used to be labelled
    LH (high) and LL (low), i.e. always bearish: an equal-price double top plus
    a lower low gave SHORT, while the mirrored double bottom plus a higher high
    gave nothing. Equal is now neutral for both sides.
    """
    if previous is None:
        return "H" if kind == "high" else "L"
    if price == previous:
        return "EQH" if kind == "high" else "EQL"
    if kind == "high":
        return "HH" if price > previous else "LH"
    return "HL" if price > previous else "LL"


_HIGH_LABELS = ("HH", "LH", "EQH")
_LOW_LABELS = ("HL", "LL", "EQL")


def _structural_swings(swings: list) -> list:
    """Swings that may decide structure (Stage59).

    The newest ZigZag swing is still extendable (``final=False``): a later,
    more extreme pivot of the same kind replaces it.  A forming swing that
    already BREAKS the previous same-kind extreme (HH / LL) can only become
    more extreme, so its label is final.  A forming HL / LH / EQ is not: the
    pullback low labelled HL can still run below the previous low (LL).  On
    the synthetic replay 54% of ZigZag LONG/SHORT decisions rested on such a
    forming HL/LH, and 4.7% of them later turned into LL/HH, i.e. the side
    was repainted.  Such a swing is left out until it is confirmed.
    """
    items = list(swings or [])
    if not getattr(cfg, "STAGE59_ZIGZAG_TENTATIVE_BREAK_ONLY", True) or not items:
        return items
    last = items[-1]
    if bool(getattr(last, "final", True)):
        return items
    previous = next((x for x in reversed(items[:-1]) if x.kind == last.kind), None)
    if previous is None:
        return items[:-1]
    breaking = (last.price > previous.price if last.kind == "high"
                else last.price < previous.price)
    return items if breaking else items[:-1]


def _sequence(swings: list) -> str:
    """Convert completed extrema to a compact HH/HL/LH/LL(/EQH/EQL) sequence."""
    swings = _structural_swings(swings)
    prev_high = prev_low = None
    labels = []
    for point in swings:
        if point.kind == "high":
            if prev_high is not None:
                labels.append(swing_label("high", point.price, prev_high))
            prev_high = point.price
        else:
            if prev_low is not None:
                labels.append(swing_label("low", point.price, prev_low))
            prev_low = point.price
    return " → ".join(labels[-4:])


def _swing_side(swings: list) -> int:
    swings = _structural_swings(swings)
    highs = [x.price for x in swings if x.kind == "high"]
    lows = [x.price for x in swings if x.kind == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return 0
    hh, lh = highs[-1] > highs[-2], highs[-1] < highs[-2]
    hl, ll = lows[-1] > lows[-2], lows[-1] < lows[-2]
    if hh and hl:
        return 1
    if lh and ll:
        return -1
    return 0


def _sequence_side(sequence: str) -> int:
    """Направление по последней паре подписей high/low."""
    labels = [x.strip() for x in (sequence or "").split("→") if x.strip()]
    # The LAST high/low label decides; an equal (EQH/EQL) one must not be
    # skipped in favour of an older HH/LH, otherwise a stale label decides.
    last_high = next((x for x in reversed(labels) if x in _HIGH_LABELS), "")
    last_low = next((x for x in reversed(labels) if x in _LOW_LABELS), "")
    if last_high == "HH" and last_low == "HL":
        return 1
    if last_high == "LH" and last_low == "LL":
        return -1
    return 0




def _usable_extreme(point) -> bool:
    if not getattr(cfg, "STAGE51_PROTECTED_SWING_FINAL_ONLY", True):
        return True
    return bool(getattr(point, "final", True))


def _last_final_price(swings: list, kind: str) -> float:
    return next((float(x.price) for x in reversed(swings or [])
                 if x.kind == kind and _usable_extreme(x)), 0.0)


def _last_final_dt(swings: list, bars: list, kind: str) -> str:
    point = next((x for x in reversed(swings or []) if x.kind == kind and _usable_extreme(x)), None)
    if point is None or not (0 <= int(point.index) < len(bars or [])):
        return ""
    return str(getattr(bars[int(point.index)], "dt", "") or "")


def _ensemble_zigzag(bars: list, tf: str, zigzag_fn) -> dict:
    """Три масштаба ZigZag: быстрый, базовый и медленный.

    Сигнальное направление существует только при согласии минимум двух
    независимых масштабов. Это оставляет быстрый ZigZag чувствительным, но
    не позволяет ему в одиночку перевернуть итоговую структуру.
    """
    base_pct = float(cfg.ZIGZAG_PCT.get(tf, 0.18))
    factors = tuple(getattr(cfg, "ZIGZAG_ENSEMBLE_FACTORS", (0.72, 1.0, 1.45)))
    names = ("fast", "base", "slow")
    variants = {}
    votes = []
    for name, factor in zip(names, factors):
        swings = zigzag_fn(bars, base_pct, cfg.ZIGZAG_MIN_BARS, float(factor))
        side = _swing_side(swings) or _sequence_side(_sequence(swings))
        variants[name] = {"swings": swings, "side": side, "sequence": _sequence(swings)}
        if side:
            votes.append(side)
    long_votes, short_votes = votes.count(1), votes.count(-1)
    side = 1 if long_votes >= 2 else (-1 if short_votes >= 2 else 0)
    agreement = max(long_votes, short_votes)
    return {"side": side, "agreement": agreement, "variants": variants}


def _ensemble_quality(ensemble: dict, adx_value: float = 0.0) -> int:
    """Консервативная оценка качества, не являющаяся вероятностью сделки."""
    agreement = int((ensemble or {}).get("agreement") or 0)
    if agreement < 2:
        return 0
    score = 72 if agreement == 2 else 88
    if adx_value >= 25:
        score += 7
    elif adx_value >= 22:
        score += 4
    return min(95, score)


def _candle_run(bars: list, need: int, min_body_atr: float = 0.0) -> tuple[int, str]:
    """Направление непрерывной серии закрытых свечей и время её начала."""
    if len(bars) < need:
        return 0, ""
    recent = bars[-need:]
    sides = [1 if b.close > b.open else (-1 if b.close < b.open else 0) for b in recent]
    if not sides[0] or any(side != sides[0] for side in sides):
        return 0, ""
    if min_body_atr > 0:
        from analysis import atr
        av = atr(bars, 14)
        if av <= 0 or sum(abs(b.close-b.open) for b in recent) < av * min_body_atr:
            return 0, ""
    # Идентификатор должен оставаться одним и тем же, пока серия продолжается.
    # Иначе скользящее окно из последних `need` свечей начиналось бы заново на
    # каждой M15 и создавало повторное уведомление об одном движении.
    run_start = len(bars) - need
    while run_start > 0:
        previous = bars[run_start - 1]
        previous_side = 1 if previous.close > previous.open else (-1 if previous.close < previous.open else 0)
        if previous_side != sides[0]:
            break
        run_start -= 1
    return sides[0], bars[run_start].dt


def analyze_symbol(symbol: str, by_tf: dict, strength: dict[str, float] | None = None) -> dict:
    # Lazy import avoids a circular import: analysis uses the same primitives.
    from analysis import analyze_tf, atr, closed_candles, zigzag

    views, swings_by_tf, bars_by_tf, ensembles_by_tf = {}, {}, {}, {}
    for tf in SCAN_TFS:
        bars = closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])
        if len(bars) < 20:
            continue
        view = analyze_tf(tf, tf, bars)
        if view:
            views[tf] = view
            bars_by_tf[tf] = bars
            ensemble = _ensemble_zigzag(bars, tf, zigzag)
            ensembles_by_tf[tf] = ensemble
            # Базовый путь сохраняется для графика/экстремумов; решение ниже
            # принимает только ансамбль, а не один чувствительный вариант.
            swings_by_tf[tf] = ensemble["variants"]["base"]["swings"]

    def direction(tf: str) -> int:
        ensemble = ensembles_by_tf.get(tf) or {}
        structural = int(ensemble.get("side") or 0)
        if structural:
            return structural
        # При наличии ZigZag-данных конфликт масштабов трактуется как RANGE,
        # а не маскируется индикаторной фазой. Это ключевой фильтр ложных входов.
        if ensemble:
            return 0
        view = views.get(tf)
        return _side(view.structure, view.phase) if view else 0

    from swing_profile import build_profiles, consensus as profile_consensus
    profiles = build_profiles(bars_by_tf, swings_by_tf)

    d1, h4, h1, m15, m5 = (direction("D1"), direction("H4"),
                            direction("H1"), direction("M15"), direction("M5"))
    main = d1 if d1 and d1 == h4 else h4 if h4 else d1
    event, side, main_side, early_key = "", 0, main, ""
    # No Repaint: решение строится только по уже закрытым свечам и
    # подтверждённым pivot-точкам. M15 подтверждает H1 либо остаётся RANGE.
    if main and h1 and h1 != main and (not m15 or m15 == h1):
        event, side = "ОТКАТ", h1
    elif d1 and h4 and h1 and d1 == h4 == h1 and (not m15 or m15 == h1):
        event, side = "СТРУКТУРА", d1
    elif h4 and h1 and h4 == h1 and (not m15 or m15 == h1):
        event, side = "СТРУКТУРА", h4

    # Раннее событие не ждёт, пока средний уклон H1 выйдет из RANGE. Нужны
    # минимум три однонаправленные закрытые M15, подтверждение серией M5 и
    # сила валют в ту же сторону. Одиночная M5-свеча сигнал не создаёт.
    if (getattr(cfg, "ZIGZAG_EARLY_LTF_EVENTS_ENABLED", False)
            and not event and main and not h1):
        m15_bars = bars_by_tf.get("M15") or []
        m5_bars = bars_by_tf.get("M5") or []
        early_side, run_dt = _candle_run(
            m15_bars, int(getattr(cfg, "ZIGZAG_EARLY_M15_BARS", 3)),
            float(getattr(cfg, "ZIGZAG_EARLY_MIN_BODY_ATR", .45)))
        m5_side, _ = _candle_run(
            m5_bars, int(getattr(cfg, "ZIGZAG_EARLY_M5_CONFIRM_BARS", 3)))
        try:
            base, quote = symbol.split("/")
            gap = float((strength or {}).get(base, 0)) - float((strength or {}).get(quote, 0))
        except (TypeError, ValueError):
            gap = 0.0
        min_gap = float(getattr(cfg, "ZIGZAG_EARLY_MIN_STRENGTH_GAP", .05))
        strength_ok = bool(early_side and (gap * early_side >= min_gap or getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True)))
        # Текст карточки использует направления analyze_tf, поэтому ранний
        # сигнал разрешён лишь когда эти же отображаемые M15/M5 не спорят с
        # сериями свечей. Это исключает формулировку «M15 подтвердил» при RANGE.
        displayed_ok = m15 == early_side and m5 == early_side
        if early_side and m5_side == early_side and strength_ok and displayed_ok:
            side, early_key = early_side, run_dt
            event = ("РАННИЙ ПОДТВЕРЖДЁННЫЙ ИМПУЛЬС" if early_side == main
                     else "РАННИЙ ПОДТВЕРЖДЁННЫЙ ОТКАТ")

    # Shared OHLC guard: ZigZag geometry remains primary; OHLC only rejects a
    # weak 1–2 candle counter-move and therefore cannot invent a new direction.
    ohlc_ctx = ohlc_movement.setup_adjustment(by_tf, side) if (side and getattr(cfg, "OHLC_MOVEMENT_FILTER_ENABLED", True)) else {"allow": True, "score": 50.0}
    if event in ("ОТКАТ", "РАННИЙ ПОДТВЕРЖДЁННЫЙ ОТКАТ") and not ohlc_ctx.get("allow", True):
        event, side, early_key = "", 0, ""

    # Показываем старший ТФ, на котором уже есть читаемая последовательность.
    key_tf = next((tf for tf in ("H4", "D1", "H1", "M15") if _sequence(swings_by_tf.get(tf) or [])), "")
    if not key_tf:
        key_tf = max(swings_by_tf, key=lambda tf: len(swings_by_tf[tf]), default="H4")
    key_view = views.get(key_tf)
    swings = swings_by_tf.get(key_tf) or []
    last_high = next((x.price for x in reversed(swings) if x.kind == "high"), 0.0)
    last_low = next((x.price for x in reversed(swings) if x.kind == "low"), 0.0)
    # Длительность угла берётся из того же масштаба, который дал публичную
    # сторону H1. При RANGE окно не публикуется: иначе подпись «нейтрально»
    # получает чужое статистическое окно базового пути.
    h1_ensemble = ensembles_by_tf.get("H1") or {}
    h1_variants = h1_ensemble.get("variants") or {}
    h1_side = int(h1_ensemble.get("side") or 0)
    h1_swings = []
    if h1_side:
        base_variant = h1_variants.get("base") or {}
        if int(base_variant.get("side") or 0) == h1_side:
            h1_swings = base_variant.get("swings") or []
        if len(h1_swings) < 2:
            for name in ("fast", "slow"):
                item = h1_variants.get(name) or {}
                if int(item.get("side") or 0) == h1_side and len(item.get("swings") or []) >= 2:
                    h1_swings = item["swings"]
                    break
    confirmed_h1 = (h1_variants.get("base") or {}).get("swings") or swings_by_tf.get("H1") or []
    # Stage59: the leg into a forming (non-final) swing is not completed yet;
    # it used to enter the «завершённых исторических волн» median.
    completed_source = list(h1_swings)
    if (getattr(cfg, "STAGE59_ZIGZAG_DURATION_FINAL_LEGS", True) and completed_source
            and not bool(getattr(completed_source[-1], "final", True))):
        completed_source = completed_source[:-1]
    completed_lengths = [b.index-a.index for a, b in zip(completed_source, completed_source[1:]) if b.index > a.index]
    duration_low = duration_high = duration_samples = 0
    if len(completed_lengths) >= 3:
        typical = float(median(completed_lengths[-10:]))
        elapsed = max(0, len(bars_by_tf.get("H1") or []) - 1 - h1_swings[-1].index) if h1_swings else 0
        # A projected structural corner must respect the same minimum-leg
        # contract as confirmed ZigZag geometry.  A 1–2 H1 remainder is noise,
        # not a new structural wave/corner.  Keep at least 3 *future* closed H1
        # bars before the projected turn, even when the historical median says
        # the current leg is statistically near completion.
        min_future = max(3, int(getattr(cfg, "ZIGZAG_MIN_BARS", 3)))
        raw_low = int(math.floor(typical * .65 - elapsed))
        raw_high = int(math.ceil(typical * 1.35 - elapsed))
        duration_low = max(min_future, raw_low)
        duration_high = max(duration_low, min_future, raw_high)
        duration_samples = min(10, len(completed_lengths))
    try:
        import pair_character_matrix
        character = pair_character_matrix.attach_interaction(pair_character_matrix.analyze(symbol, by_tf, strength or {}))
    except Exception:
        character = {}
    correction_structure = None
    if getattr(cfg, "ZIGZAG_CORRECTION_STRUCTURE_ENABLED", True):
        try:
            import zigzag_correction_structure
            h1_bars_for_structure = bars_by_tf.get("H1") or []
            h1_tolerance = (atr(h1_bars_for_structure, 14) or 0.0) * 0.05 if h1_bars_for_structure else 0.0
            correction_structure = zigzag_correction_structure.build(
                confirmed_h1, h1_bars_for_structure, main_side or main, h1_side,
                tolerance=h1_tolerance,
            )
        except Exception:
            log.exception("ZIGZAG_CORRECTION_STRUCTURE_FAILED symbol=%s", symbol)
    elliott = {}
    if getattr(cfg, "ELLIOTT_WAVES_OBSERVE_ONLY_ENABLED", True):
        try:
            import elliott_waves
            # Independent degrees: do not combine D1 pivots with H1 pivots.
            wave_swings = {tf: swings_by_tf[tf] for tf in ("D1", "H4", "H1")
                           if tf in swings_by_tf}
            wave_bars = {tf: bars_by_tf[tf] for tf in wave_swings}
            if by_tf.get("W1"):
                w1_bars = closed_candles(by_tf["W1"], TF_MINUTES["W1"])
                if len(w1_bars) >= 20:
                    wave_bars["W1"] = w1_bars
                    wave_swings["W1"] = zigzag(
                        w1_bars, cfg.ZIGZAG_PCT.get("W1", 1.20), cfg.ZIGZAG_MIN_BARS)
            elliott = elliott_waves.analyze_timeframes(wave_swings, wave_bars)
        except Exception:
            log.exception("ELLIOTT_OBSERVE_ONLY_FAILED symbol=%s", symbol)
    return {
        "symbol": symbol,
        "elliott_observation": elliott,
        "pair_character": character,
        "event": event,
        "side": side,
        "main_side": main_side,
        "early_key": early_key,
        "tf": key_tf,
        "structure": key_view.structure if key_view else "",
        "phase": key_view.phase if key_view else "",
        "adx": round(key_view.adx) if key_view else 0,
        "high": last_high,
        "low": last_low,
        "sequence": _sequence(swings),
        "duration_low": duration_low,
        "duration_high": duration_high,
        "duration_samples": duration_samples,
        "h1_confirmed_swings": [
            {"index": int(point.index), "price": float(point.price), "kind": point.kind}
            for point in confirmed_h1
        ],
        "directions": {tf: direction(tf) for tf in views},
        # Public structural direction MUST be the same 2-of-3 ensemble decision
        # used by this scanner itself.  Previously this field silently exposed
        # the single base path, so Master Direction / Echo / Navigator could
        # receive LONG/SHORT while the ZigZag scanner correctly held RANGE.
        "zigzag_directions": {
            tf: int((ensembles_by_tf.get(tf) or {}).get("side") or 0)
            for tf in views
        },
        "sequences": {tf: _sequence(swings_by_tf.get(tf) or []) for tf in views},
        # Stage32 B2: last confirmed swing high/low per TF for the briefing's
        # «Отмена сценария» line (display only).
        # Stage51: only FINAL swings. The newest swing is still extendable; as
        # an «Отмена сценария» / protected level it slid together with a
        # developing pullback (the level repainted on every new extreme).
        "last_extremes": {
            tf: {"high": _last_final_price(swings_by_tf.get(tf) or [], "high"),
                 "low": _last_final_price(swings_by_tf.get(tf) or [], "low")}
            for tf in views
        },
        # Stage51: when each of those swings formed (closed-bar time) so the
        # level's age can be shown/checked; '' when unknown.
        "last_extremes_dt": {
            tf: {kind: _last_final_dt(swings_by_tf.get(tf) or [], bars_by_tf.get(tf) or [], kind)
                 for kind in ("high", "low")}
            for tf in views
        },
        "extrema": {
            tf: {
                "high": next((x.price for x in reversed(swings_by_tf.get(tf) or []) if x.kind == "high"), 0.0),
                "low": next((x.price for x in reversed(swings_by_tf.get(tf) or []) if x.kind == "low"), 0.0),
            }
            for tf in views
        },
        "swing_profiles": profiles,
        "profile_confirmation": profile_consensus(profiles, side or main_side),
        "correction_structure": correction_structure,
        "zigzag_ensemble": {
            tf: {
                "side": int((ensembles_by_tf.get(tf) or {}).get("side") or 0),
                "agreement": int((ensembles_by_tf.get(tf) or {}).get("agreement") or 0),
                "quality": _ensemble_quality(ensembles_by_tf.get(tf) or {}, getattr(views.get(tf), "adx", 0.0)),
                "fast": ((ensembles_by_tf.get(tf) or {}).get("variants") or {}).get("fast", {}).get("sequence", ""),
                "base": ((ensembles_by_tf.get(tf) or {}).get("variants") or {}).get("base", {}).get("sequence", ""),
                "slow": ((ensembles_by_tf.get(tf) or {}).get("variants") or {}).get("slow", {}).get("sequence", ""),
            } for tf in views
        },
        "last_dt": max((bars[-1].dt for bars in bars_by_tf.values() if bars), default=""),
    }


def briefing_status(symbol: str, by_tf: dict, *, snapshot: dict | None = None) -> str:
    snap = snapshot if snapshot is not None else analyze_symbol(symbol, by_tf)
    seq = snap.get("sequence") or ""
    # Подпись рядом с HH/HL/LH/LL обязана описывать именно ZigZag,
    # а не противоположный краткосрочный импульс индикаторов.
    structural_dirs = snap.get("zigzag_directions") or {}
    direction = _word(structural_dirs.get(snap.get("tf"), 0))
    if seq:
        result = f"{snap['tf']}: {seq}" + (f" · {direction}" if direction else " · структура смешанная")
        if getattr(cfg, "ELLIOTT_WAVES_OBSERVE_ONLY_ENABLED", True):
            try:
                waves = snap.get("elliott_observation") or {}
                wave_tf = next((key for key in ("H1", "H4", "D1", "W1")
                                if (waves.get(key) or {}).get("available")), None)
                if wave_tf:
                    wave = waves[wave_tf]
                    movement = "вверх" if wave.get("current_side", 0) > 0 else (
                        "вниз" if wave.get("current_side", 0) < 0 else "неясно")
                    abc = wave.get("abc") or {}
                    if wave.get("current_wave") is None and abc.get("completed") == 3:
                        result += (f" · Эллиотт {wave_tf}: A–B–C, концы A/B/C подтверждены "
                                   f"({abc.get('geometry_hint', 'тип не определён')}; "
                                   "гипотеза; не торговый сигнал)")
                    else:
                        result += (f" · Эллиотт {wave_tf}: волна {wave.get('current_wave') or '—'} "
                                   f"({movement}, гипотеза; не торговый сигнал)")
            except (TypeError, ValueError, AttributeError):
                pass
        return result
    # Do not print the misleading combination "arrow + неясно". If fewer
    # than four confirmed extrema exist, state exactly what ZigZag has.
    swings_count = len((snap.get("sequence") or "").split(" → ")) if snap.get("sequence") else 0
    suffix = f" ({swings_count} элемента)" if swings_count else ""
    return f"{snap.get('tf') or 'H4'}: структура формируется{suffix}"


def _fmt_price(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def format_message(s: dict) -> str:
    side = _word(s["side"])
    main_side = _word(s.get("main_side", 0))
    dirs = s.get("directions") or {}
    tf_line = " · ".join(f"{tf} {_word(dirs.get(tf, 0)) or 'RANGE'}" for tf in SCAN_TFS if tf in dirs)
    lines = [
        "━━━━━━━━━━━━━━━━━━",
        (f"↕️ ZIGZAG — {s['event']} · НАБЛЮДЕНИЕ"
         if getattr(cfg, 'STAGE28_ZIGZAG_PULLBACK_INFO_ONLY', True)
         and s['event'] in ('ОТКАТ', 'ОТКАТ ПРОДОЛЖАЕТСЯ')
         else f"↕️ ZIGZAG — {s['event']}"),
        "━━━━━━━━━━━━━━━━━━",
        "",
        f"Пара: {s['symbol']}",
        f"Направление: {side}",
        f"Основное направление: {main_side or side}",
        f"Таймфреймы: {tf_line}",
        f"Структура {s['tf']}: {s['structure']}",
        (f"Фаза {s.get('tf') or 'H1'} по EMA/ADX: {s['phase']} · ADX {s['adx']}" +
         (" · расходится со структурой (EMA/ADX запаздывает)"
          if (s.get('directions') or {}).get(s.get('tf')) in (-1, 1)
          and ((s['phase'].lower().find('вверх') >= 0 and (s.get('directions') or {})[s.get('tf')] == -1)
               or (s['phase'].lower().find('вниз') >= 0 and (s.get('directions') or {})[s.get('tf')] == 1))
          else "")
         if getattr(cfg, 'STAGE28_ZIGZAG_PHASE_TF_LABEL', True)
         else f"Фаза: {s['phase']} · ADX {s['adx']}"),
    ]
    ensemble = (s.get("zigzag_ensemble") or {}).get(s.get("tf")) or {}
    if ensemble.get("agreement"):
        lines.append(f"Фильтр ZigZag: {ensemble['agreement']}/3 масштаба согласны · качество {ensemble.get('quality', 0)}/100")
    profile = (s.get("swing_profiles") or {}).get("H1") or (s.get("swing_profiles") or {}).get("H4")
    if profile:
        relation = "выше" if profile.get("current_relation", 0) > 0 else ("ниже" if profile.get("current_relation", 0) < 0 else "у")
        lines.append(f"Профиль свинга {profile['tf']}: контрольная цена {_fmt_price(s['symbol'], profile['control_price'])} · цена {relation} зоны")
        lines.append(f"Давление свечей: {profile['delta_proxy']:+.1f}% · это price/activity proxy, не биржевой объём")
    if s.get("correction_structure"):
        try:
            import zigzag_correction_structure
            lines.extend(zigzag_correction_structure.compact_lines(s.get("correction_structure")))
        except Exception:
            pass
    if getattr(cfg, "ELLIOTT_WAVES_OBSERVE_ONLY_ENABLED", True):
        try:
            import elliott_waves
            lines.extend(elliott_waves.compact_lines(s.get("elliott_observation")))
        except Exception:
            log.exception("ELLIOTT_CARD_FAILED symbol=%s", s.get("symbol"))
    if s.get("high"):
        lines.append(f"Последний максимум: {_fmt_price(s['symbol'], s['high'])}")
    if s.get("low"):
        lines.append(f"Последний минимум: {_fmt_price(s['symbol'], s['low'])}")
    if s.get("duration_samples"):
        lines.append(
            f"Вероятное окно движения: ещё {s['duration_low']}–{s['duration_high']} закрытых H1 "
            f"({s['duration_low']}–{s['duration_high']} ч)"
        )
        lines.append(f"Основа оценки: {s['duration_samples']} завершённых исторических ZigZag-волн")
    if s["event"] == "РАННИЙ ПОДТВЕРЖДЁННЫЙ ОТКАТ":
        lines.append(f"Факт: минимум три закрытые M15-свечи и M5 подтвердили локальный откат {side} внутри основной структуры {main_side}.")
    elif s["event"] == "РАННИЙ ПОДТВЕРЖДЁННЫЙ ИМПУЛЬС":
        lines.append(f"Факт: минимум три закрытые M15-свечи и M5 подтвердили раннее продолжение {side}; H1 ещё сохраняет RANGE.")
    elif s["event"] in ("ОТКАТ", "ОТКАТ ПРОДОЛЖАЕТСЯ"):
        lines.append(f"Факт: H1 подтвердил откат {side} против основной структуры {main_side}.")
    elif s["event"] == "ОТКАТ ЗАВЕРШЁН":
        lines.append(f"Факт: H1 вернулся в сторону основной структуры; откат завершён. Приоритет {side}.")
    elif s["event"] == "СТРУКТУРА ПРОДОЛЖЕНА":
        lines.append(f"Факт: сформирован новый подтверждённый экстремум в направлении {side}.")
    elif s["event"] == "РАЗВОРОТ ПОДТВЕРЖДЁН":
        lines.append(f"Факт: основная подтверждённая структура сменилась на {side}; это разворот, а не локальный откат.")
    else:
        lines.append(f"Факт: направление подтверждено минимум двумя рабочими таймфреймами.")
    return "\n".join(lines)


def render_chart(s: dict, by_tf: dict) -> io.BytesIO:
    """PNG со свечами, подтверждённым ZigZag и неподтверждённым хвостом."""
    import white_card
    if white_card.native_all():  # Stage120: родной белый график
        from analysis import closed_candles as _cc, zigzag as _zz
        tf = s.get("tf") if s.get("tf") in TF_MINUTES else "H1"
        bars = _cc(by_tf.get(tf) or [], TF_MINUTES[tf])[-48:]
        if len(bars) < 8:
            tf = "H1"
            bars = _cc(by_tf.get(tf) or [], 60)[-48:]
        if not bars:
            return None
        swings = _zz(bars, cfg.ZIGZAG_PCT.get(tf, .18), cfg.ZIGZAG_MIN_BARS)
        side = "LONG" if (s.get("side") or 0) > 0 else "SHORT"
        col = white_card.side_color(side)
        legs = [{"i0": a.index, "p0": a.price, "i1": b.index, "p1": b.price, "color": col, "width": 4}
                for a, b in zip(swings, swings[1:])]
        dots, ph, pl = [], None, None
        for p in swings:
            if p.kind == "high":
                lab = swing_label("high", p.price, ph); ph = p.price
            else:
                lab = swing_label("low", p.price, pl); pl = p.price
            dots.append({"index": p.index, "price": p.price, "color": col, "text": lab, "below": p.kind != "high"})
        if swings:
            legs.append({"i0": swings[-1].index, "p0": swings[-1].price, "i1": len(bars) - 1,
                         "p1": bars[-1].close, "color": "#9a9a9a", "width": 3, "dash": True})
        zones, lines = [], []
        profiles = s.get("swing_profiles") or {}
        ptf = "H1" if profiles.get("H1") else "H4"   # тот же профиль, что в тексте карточки
        profile = profiles.get(ptf)
        if profile:
            va_lo, va_hi = float(profile.get("value_low") or 0), float(profile.get("value_high") or 0)
            control = float(profile.get("control_price") or 0)
            if va_lo and va_hi:
                zones.append({"low": va_lo, "high": va_hi, "color": "#8a8a8a", "label": f"зона стоимости {ptf}"})
            if control:
                lines.append({"price": control, "color": white_card.AMBER_T, "label": f"контрольная цена {ptf}"})
        return white_card.candle_chart(s["symbol"], bars, tf, zones=zones, lines=lines, legs=legs, dots=dots,
                                       name=f"zigzag_{s['symbol'].replace('/', '')}_{tf}.png")
    from PIL import Image, ImageDraw, ImageFont
    from analysis import closed_candles, zigzag

    tf = s.get("tf") if s.get("tf") in TF_MINUTES else "H1"
    bars = closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])[-48:]
    if len(bars) < 8:
        tf = "H1"
        bars = closed_candles(by_tf.get(tf) or [], 60)[-48:]
    width, height = 1200, 720
    image = Image.new("RGB", (width, height), "#10131d")
    draw = ImageDraw.Draw(image, "RGBA")
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 24)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17)
    except OSError:
        font = ImageFont.load_default(size=24)
        small = ImageFont.load_default(size=17)
    left, right, top, bottom = 75, 1130, 80, 610
    prices = [value for bar in bars for value in (bar.low, bar.high)] or [0, 1]
    lo, hi = min(prices), max(prices)
    pad = max((hi-lo)*.08, 1e-8)
    lo, hi = lo-pad, hi+pad
    def x_at(index: float) -> float:
        return left + index/max(1, len(bars)-1)*(right-left)
    def y_at(price: float) -> float:
        return bottom-(price-lo)/max(1e-12, hi-lo)*(bottom-top)
    for row in range(6):
        y = top+row*(bottom-top)/5
        draw.line((left, y, right, y), fill="#293143", width=1)
    profile = (s.get("swing_profiles") or {}).get(tf)
    if profile:
        va_lo, va_hi = float(profile.get("value_low") or 0), float(profile.get("value_high") or 0)
        control = float(profile.get("control_price") or 0)
        if va_lo and va_hi:
            draw.rectangle((left, y_at(va_hi), right, y_at(va_lo)), fill="#77839a22")
        if control:
            py = y_at(control)
            draw.line((left, py, right, py), fill="#f2c94c", width=3)
            draw.text((right-235, py-25), "КОНТРОЛЬНАЯ ЦЕНА", fill="#f2c94c", font=small)
    candle_w = max(4, int((right-left)/max(1, len(bars))*.55))
    for index, bar in enumerate(bars):
        x = x_at(index)
        color = "#37d67a" if bar.close >= bar.open else "#ff5c6c"
        draw.line((x, y_at(bar.high), x, y_at(bar.low)), fill=color, width=2)
        y1, y2 = y_at(bar.open), y_at(bar.close)
        draw.rectangle((x-candle_w/2, min(y1, y2), x+candle_w/2, max(y1, y2)+1), fill=color)
    swings = zigzag(bars, cfg.ZIGZAG_PCT.get(tf, .18), cfg.ZIGZAG_MIN_BARS)
    confirmed = [(x_at(point.index), y_at(point.price), point) for point in swings]
    path_color = "#42e889" if s.get("side", 0) > 0 else "#ff6575"
    if len(confirmed) >= 2:
        draw.line([(x, y) for x, y, _ in confirmed], fill=path_color, width=5)
    previous_high = previous_low = None
    for x, y, point in confirmed:
        if point.kind == "high":
            label = swing_label("high", point.price, previous_high)
            previous_high = point.price
        else:
            label = swing_label("low", point.price, previous_low)
            previous_low = point.price
        draw.ellipse((x-6, y-6, x+6, y+6), fill=path_color, outline="#ffffff", width=2)
        draw.text((x-12, y-27 if point.kind == "high" else y+10), label, fill="#ffffff", font=small)
    if confirmed and bars:
        # Серый пунктир показывает лишь формирующийся участок; он не входит в
        # сигнал и может измениться до подтверждения следующего экстремума.
        start = confirmed[-1][:2]
        end = (x_at(len(bars)-1), y_at(bars[-1].close))
        for n in range(0, 12, 2):
            a, b = n/12, min(1, (n+1)/12)
            draw.line((start[0]+(end[0]-start[0])*a, start[1]+(end[1]-start[1])*a,
                       start[0]+(end[0]-start[0])*b, start[1]+(end[1]-start[1])*b),
                      fill="#aeb7c6", width=3)
        draw.text((max(left, end[0]-210), max(top, end[1]-35)), "ФОРМИРУЕТСЯ · НЕ СИГНАЛ", fill="#aeb7c6", font=small)
    title = str(s.get("event") or "СТРУКТУРА")
    draw.text((left, 25), f"{s['symbol']} · {tf} · ZIGZAG {title}", fill="#f1f5fb", font=font)
    if s.get("duration_samples"):
        draw.text((left, 655), f"Оценка: ещё {s['duration_low']}–{s['duration_high']} H1 · вероятностно, NO REPAINT",
                  fill="#c9d1df", font=small)
    else:
        draw.text((left, 655), "Только закрытые свечи и подтверждённые экстремумы · NO REPAINT",
                  fill="#c9d1df", font=small)
    output = io.BytesIO()
    output.name = f"zigzag_{s['symbol'].replace('/', '')}_{str(s.get('last_dt') or '').replace(':', '-')}.png"
    image.save(output, format="PNG", optimize=True)
    output.seek(0)
    return output


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not getattr(cfg, "ZIGZAG_CHART_IMAGES_ENABLED", True):
        return None
    return render_chart(card[0], card[1])


def _fingerprint(snap: dict) -> str:
    """Stable identity of a confirmed ZigZag market event.

    Mutable context (control price, candle pressure, current price, ADX and LTF
    commentary) is intentionally excluded.  A continuation becomes a new event
    only when the confirmed extrema/sequence on the displayed structural TF
    actually changes, or when the event/side changes.
    """
    sequences = snap.get("sequences") or {}
    key_tf = str(snap.get("tf") or "H4")
    # Stage59: only FINAL extrema.  «extrema» includes the forming swing, whose
    # price moves with every new high/low, so each extension of the same leg
    # produced a new fingerprint → a new «СТРУКТУРА ПРОДОЛЖЕНА» card.  A new
    # HH/LL still changes the fingerprint through the sequence.
    source = ("last_extremes" if getattr(cfg, "STAGE59_ZIGZAG_FINGERPRINT_FINAL", True)
              and snap.get("last_extremes") is not None else "extrema")
    extrema = (snap.get(source) or {}).get(key_tf) or {}
    return "|".join([
        str(snap.get("event") or ""), str(snap.get("side") or 0),
        str(snap.get("main_side") or 0), str(snap.get("early_key") or ""),
        key_tf, str(sequences.get(key_tf) or ""),
        f"{float(extrema.get('high') or 0):.8f}", f"{float(extrema.get('low') or 0):.8f}",
    ])


def event_id_for_alert(text: str) -> str:
    """Return the pending stable ZigZag event id for global routing/dedup."""
    card = _PENDING_CARDS.get(text or "")
    if card:
        return "ZIGZAG:" + _fingerprint(card[0])
    match = re.search(r"(?:^|\n)Пара:\s*([A-Z]{3}/[A-Z]{3})", text or "")
    hi = re.search(r"Последний максимум:\s*([0-9.]+)", text or "")
    lo = re.search(r"Последний минимум:\s*([0-9.]+)", text or "")
    side = re.search(r"(?:^|\n)Направление:\s*(LONG|SHORT)", text or "")
    event = re.search(r"ZIGZAG — ([^\n]+)", text or "")
    if match and side and event and (hi or lo):
        return "ZIGZAG:" + "|".join([match.group(1), event.group(1).strip(), side.group(1),
                                      hi.group(1) if hi else "", lo.group(1) if lo else ""])
    return ""


def mark_delivered(text: str) -> None:
    """Отмечает ZigZag обработанным только после успешной отправки Telegram."""
    if "↕️ ZIGZAG —" not in (text or ""):
        return
    match = re.search(r"(?:^|\n)Пара:\s*([A-Z]{3}/[A-Z]{3})", text)
    if not match:
        return
    symbol = match.group(1)
    state = _load()
    pending = state.setdefault("pending", {})
    item = pending.pop(symbol, None)
    if isinstance(item, dict) and item.get("fingerprint"):
        state.setdefault("delivered", {})[symbol] = item["fingerprint"]
        _save(state)
    _PENDING_CARDS.pop(text, None)


def process_market(market: dict, strength: dict[str, float] | None = None) -> list[str]:
    _PENDING_CARDS.clear()
    state = _load()
    # Новая схема запускается тихо, чтобы после обновления не прислать историю.
    first = not bool(state.get("bootstrapped")) or state.get("schema_version") != 4
    # Миграция старого состояния: ранее найденное ошибочно считалось доставленным.
    delivered = state.setdefault("delivered", dict(state.get("signals") or {}))
    pending = state.setdefault("pending", {})
    observed = state.setdefault("observed", {})
    if getattr(cfg, "STAGE28_PENDING_TTL_ALL_SOURCES", True):
        expired = []
        stage27a.prune(pending, market, "zigzag_scanner", expired)
        # A declined structural event is retired by its original fingerprint;
        # it may be emitted again only after an actual structural change.
        for old in expired:
            if isinstance(old, dict) and old.get("fingerprint") and old.get("symbol"):
                state.setdefault("retired", {})[old["symbol"]] = old["fingerprint"]
    messages = []
    for symbol in cfg.PAIRS:
        try:
            by_tf = market.get(symbol) or {}
            snap = analyze_symbol(symbol, by_tf, strength)
            if not snap["event"] or not snap["side"]:
                continue
            fingerprint = _fingerprint(snap)
            base_event = snap["event"]
            previous = observed.get(symbol) or {}
            previous_event = previous.get("event") if isinstance(previous, dict) else ""
            previous_fp = previous.get("fingerprint") if isinstance(previous, dict) else ""
            previous_main = int(previous.get("main_side") or 0) if isinstance(previous, dict) else 0
            observed[symbol] = {"event": base_event, "fingerprint": fingerprint,
                                "main_side": int(snap.get("main_side") or 0)}
            if first:
                delivered[symbol] = fingerprint
                pending.pop(symbol, None)
                continue
            if delivered.get(symbol) != fingerprint:
                display_event = base_event
                if (previous_main and snap.get("main_side") and previous_main != snap["main_side"]
                        and base_event == "СТРУКТУРА"):
                    display_event = "РАЗВОРОТ ПОДТВЕРЖДЁН"
                elif previous_event == "ОТКАТ" and base_event == "СТРУКТУРА":
                    display_event = "ОТКАТ ЗАВЕРШЁН"
                elif previous_event == base_event == "ОТКАТ" and previous_fp != fingerprint:
                    display_event = "ОТКАТ ПРОДОЛЖАЕТСЯ"
                elif previous_event == base_event == "СТРУКТУРА" and previous_fp != fingerprint:
                    display_event = "СТРУКТУРА ПРОДОЛЖЕНА"
                snap["event"] = display_event
                current = pending.get(symbol) if isinstance(pending.get(symbol), dict) else {}
                if (getattr(cfg, "STAGE28_PENDING_TTL_ALL_SOURCES", True)
                        and state.setdefault("retired", {}).get(symbol) == fingerprint):
                    continue
                if current.get("fingerprint") != fingerprint:
                    saved_h1 = stage27a.closed_h1_iso(by_tf)
                    pending[symbol] = {"fingerprint": fingerprint, "symbol": symbol,
                                       "saved_h1": saved_h1,
                                       "message": stage27a.stamp(format_message(snap), saved_h1)}
                messages.append(pending[symbol]["message"])
                _PENDING_CARDS[pending[symbol]["message"]] = (dict(snap), freeze_by_tf(by_tf))
        except Exception:
            log.exception("ZigZag %s", symbol)
    state["bootstrapped"] = True
    state["schema_version"] = 4
    _save(state)
    return messages
