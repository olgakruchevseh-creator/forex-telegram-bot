"""Единый выход: модульный триггер -> Master Direction -> маршрут Навигатора."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import config as cfg
import signal_contract
import ohlc_movement
import movement_progress
import market_state
import market_regime
import pullback_regime
import pair_character_matrix
import zigzag_scanner
import structure_context
import precision_entry
import market_maker_model
import demand_supply_context
import decision_quality_context
import turtle_breakout_context
import pattern_failure_context
import next_pivot_projection
import trade_lifecycle
import news as newsmod
from chart_snapshot import freeze_by_tf
from analysis import analyze_tf, currency_strength_dynamics, closed_candles

log = logging.getLogger(__name__)


def _safe_next_pivot(symbol: str, by_tf: dict) -> dict | None:
    """Next Pivot — необязательный контекст, который не может остановить сигнал."""
    if not getattr(cfg, "NEXT_PIVOT_ENABLED", True):
        return None
    try:
        result = next_pivot_projection.analyze_symbol(symbol, by_tf)
        if not result:
            return None
        if (int(result.get("probability") or 0) < int(getattr(cfg, "NEXT_PIVOT_MIN_PROBABILITY", 65))
                or int(result.get("samples") or 0) < int(getattr(cfg, "NEXT_PIVOT_MIN_SAMPLES", 8))
                or not result.get("near")):
            return None
        return result
    except Exception:
        log.exception("NEXT_PIVOT_CONTEXT_SKIPPED symbol=%s", symbol)
        return None


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "signal_navigator_state.json"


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


def _pair(text: str) -> str:
    return signal_contract.pair_of(text)


def _side(text: str) -> str:
    return signal_contract.side_of(text)


# Этап 27A: human-readable names derive from the SAME source ids as Release Guard.
_SOURCE_LABELS = {
    "silver_bullet_ict": "Silver Bullet ICT", "amd_power_of_three": "AMD",
    "liquidity_sweep": "Liquidity Sweep", "daily_high_low": "Daily High/Low",
    "order_block": "Order Block", "breaker_block": "Breaker Block",
    "accumulation_distribution": "Accumulation/Distribution",
    "chain_entries": "Chain Entries", "patterns": "Patterns",
    "quasimodo_engine": "Quasimodo", "bpr": "BPR", "disbalance": "Disbalance",
    "imbalance": "Imbalance/FVG", "fibonacci_grid": "Fibonacci",
    "zigzag_scanner": "ZigZag", "levels": "Levels",
    "retest_confirmation": "Retest", "crt_candle_range": "CRT",
    "poc_profile": "POC", "smart_money_62_26": "SMC 62-26",
    "ats_reversal_point": "ATS", "fib_smc": "Fib+SMC",
    "edge_estimator": "Edge", "weekly_rhythm_context": "Weekly Rhythm",
    "consolidation_zone": "Consolidation", "killer_engine": "Killer",
}


def _source_name(text: str, source_id: str = "") -> str:
    if getattr(cfg, "STAGE27A_SOURCE_IDENTITY_SINGLE_TABLE", True):
        return _SOURCE_LABELS.get(source_id or signal_contract.infer_source_header(text), "Другой модуль")
    return _SOURCE_LABELS.get(signal_contract.infer_source_header(text), "Другой модуль")


def remember_candidates(alerts: list[str], h1_dt: str = "", source_ids: dict | None = None) -> list[str]:
    """Хранит неотправленные события, пока Навигатор не подтвердит или не истечёт TTL."""
    state = _load()
    source_ids = source_ids or {}
    now = time.time()
    ttl = max(1.0, float(getattr(cfg, "SIGNAL_CANDIDATE_TTL_HOURS", 1.5))) * 3600
    candidates = {
        key: item for key, item in (state.get("candidates") or {}).items()
        if now - float(item.get("saved_at") or 0) <= ttl
    }
    for text in alerts:
        symbol, side = _pair(text), _side(text)
        if not symbol or not side:
            continue
        source = _source_name(text, source_ids.get(text, ""))
        # Новое противоположное событие того же модуля заменяет старый сценарий.
        for key, old in list(candidates.items()):
            if old.get("symbol") == symbol and old.get("source") == source and old.get("side") != side:
                candidates.pop(key, None)
        digest = hashlib.sha256(text.encode()).hexdigest()[:20]
        candidates[digest] = {
            "text": text, "symbol": symbol, "side": side, "source": source,
            "h1_dt": h1_dt, "saved_at": now,
        }
    state["logic_version"] = 1
    state["candidates"] = candidates
    state["pending_cards"] = {
        key: item for key, item in (state.get("pending_cards") or {}).items()
        if now - float(item.get("saved_at") or 0) <= ttl
    }
    _save(state)
    return [item["text"] for item in candidates.values()]


def candidate_age_minutes(text: str) -> float | None:
    """Age of a remembered candidate when the source card has no close-time."""
    if not text:
        return None
    digest = hashlib.sha256(text.encode()).hexdigest()[:20]
    item = (_load().get("candidates") or {}).get(digest)
    if not item:
        return None
    try:
        return max(0.0, (time.time() - float(item.get("saved_at") or 0)) / 60.0)
    except (TypeError, ValueError):
        return None


def matching_sources(symbol: str, side: str, alerts: list[str]) -> list[str]:
    """Только реальные исходные события той же пары и направления."""
    return [text for text in alerts if _pair(text) == symbol and _side(text) == side]


def _scale_route(route: dict) -> dict:
    """Проценты единой шкалы: anchor=0%, последняя доступная TR=100%."""
    scaled = dict(route)
    targets = [dict(item) for item in (route.get("targets") or [])]
    if not targets:
        targets = [{"price": route["target"], "tf": route["target_tf"]}]
    anchor = float(route["anchor"])
    current = float(route["current"])
    final = float(targets[-1]["price"])
    total = abs(final - anchor)
    if total <= 0:
        return scaled
    direction = 1 if route.get("side") == "LONG" else -1
    progress = max(0, min(100, int(round((current-anchor) * direction / total * 100))))
    for item in targets:
        item["route_pct"] = max(0, min(100, int(round(abs(float(item["price"]) - anchor) / total * 100))))
    scaled["targets"] = targets
    scaled["progress"] = progress
    tr1_total = abs(float(targets[0]["price"]) - anchor)
    tr1_progress = (100 if tr1_total <= 0 else
                    max(0, min(100, int(round((current-anchor) * direction / tr1_total * 100)))))
    scaled["tr1_progress"] = tr1_progress
    scaled["remaining"] = max(0, 100 - tr1_progress)
    scaled["final_target_name"] = f"TR{len(targets)}"
    return scaled


def _pivot_min_distance(by_tf: dict | None) -> float:
    """Stage63: the same TR1 minimum distance as every other Navigator target."""
    if not by_tf or not getattr(cfg, "STAGE63_NAV_PIVOT_MIN_TR1", True):
        return 0.0
    try:
        av = movement_progress.atr(movement_progress._bars(by_tf, "H1"), 14)
    except Exception:
        return 0.0
    return av * float(getattr(cfg, "NAVIGATOR_MIN_TR1_ATR", 0.6)) if av and math.isfinite(av) else 0.0


def _route_with_next_pivot(route: dict, pivot: dict | None, by_tf: dict | None = None) -> dict:
    """Использует Pivot как цель/ограничитель, но никогда как veto сигнала."""
    result = _route_with_next_pivot_raw(route, pivot, _pivot_min_distance(by_tf))
    cap = result.get("senior_cap") if isinstance(result, dict) else None
    if cap and getattr(cfg, "STAGE30B_NAVIGATOR_PULLBACK_CAP", True):
        # Stage30B П3: Next Pivot may shorten a pullback, never extend it past
        # the senior figure's limit.
        direction = 1 if result.get("side") == "LONG" else -1
        kept = [dict(t) for t in (result.get("targets") or [])
                if (float(cap) - float(t["price"])) * direction >= -1e-9]
        if not kept:
            original = [dict(t) for t in (route.get("targets") or [])]
            kept = original[:1] or [{"price": float(cap), "tf": "предел отката"}]
        result = dict(result)
        result["targets"] = kept[:1]
        result["target"], result["target_tf"] = kept[0]["price"], kept[0]["tf"]
    return result


def _route_with_next_pivot_raw(route: dict, pivot: dict | None, min_distance: float = 0.0) -> dict:
    if not pivot or pivot.get("side") != route.get("side"):
        return route
    current = float(route.get("current") or 0)
    low, high = float(pivot.get("zone_low") or 0), float(pivot.get("zone_high") or 0)
    if not current or not low or not high or low > high:
        return route
    direction = 1 if route["side"] == "LONG" else -1
    inside = low <= current <= high
    route = dict(route)
    route["next_pivot"] = pivot
    route["pivot_inside"] = inside

    # Для отката зона вероятного разворота ограничивает весь локальный маршрут.
    if route.get("mode") == "PULLBACK":
        ordered = [low, (low + high) / 2, high] if direction > 0 else [high, (low + high) / 2, low]
        # Stage63: a pivot point closer than the TR1 minimum is not a target.
        # «near» means ≤0.55 ATR, the significance gate needs ≥0.60 ATR: the
        # pivot TR1 vetoed the signal although Pivot «never vetoes».
        floor = max(abs(current)*1e-7, 1e-9, float(min_distance or 0.0))
        prices = [price for price in ordered
                  if (price-current)*direction > floor]
        if prices:
            targets = [{"price": price, "tf": "Next Pivot H1"} for price in prices]
            route.update({"targets": targets, "target": targets[0]["price"],
                          "target_tf": targets[0]["tf"]})
        return route

    # Для основного импульса Pivot становится ближайшим этапом, а не отменяет
    # более дальние структурные цели H4/D1.
    entry = low if direction > 0 else high
    if (entry-current)*direction > max(abs(current)*1e-7, 1e-9, float(min_distance or 0.0)):
        targets = [{"price": entry, "tf": "Next Pivot H1"}]
        targets.extend(dict(item) for item in (route.get("targets") or [])
                       if (float(item["price"])-entry)*direction > 0)
        route["targets"] = targets[:3]
        route["target"], route["target_tf"] = targets[0]["price"], targets[0]["tf"]
    return route


def _source_number(text: str, label: str, default: int) -> int:
    match = re.search(rf"^{re.escape(label)}:\s*(\d+)", text or "", re.M | re.I)
    return int(match.group(1)) if match else default


def _source_event_dt(text: str) -> str:
    """Return the source event time as ISO Europe/Amsterdam when present."""
    match = re.search(
        r"^🕐\s*Время закрытия:\s*(\d{2}\.\d{2}\.\d{4})\s*[·•]\s*(\d{2}:\d{2})",
        text or "", re.M,
    )
    if not match:
        return ""
    try:
        dt = datetime.strptime(f"{match.group(1)} {match.group(2)}", "%d.%m.%Y %H:%M")
        return dt.replace(tzinfo=ZoneInfo("Europe/Amsterdam")).isoformat()
    except (TypeError, ValueError):
        return ""


def _source_price(text: str) -> float:
    """Best event-time price printed by the source module.

    Different modules name the same concept differently.  Prefer the actual
    close when present, then the confirmed event price, then the explicit entry.
    Do not use a later generic market price as the route anchor.
    """
    for label in ("Цена закрытия", "Цена подтверждения", "Вход"):
        value = _float_line(text, label)
        if value > 0:
            return value
    return 0.0


def _route_geometrically_compatible(active: dict, source_price: float) -> bool:
    """Whether a new same-side event still belongs to the active price route."""
    if not active or source_price <= 0:
        return False
    try:
        anchor = float(active.get("anchor") or 0)
        targets = active.get("targets") or []
        prices = [float(item.get("price") or 0) for item in targets if float(item.get("price") or 0) > 0]
        side = str(active.get("side") or "")
    except (TypeError, ValueError):
        return False
    if anchor <= 0 or not prices or side not in {"LONG", "SHORT"}:
        return False
    first_span = abs(prices[0] - anchor)
    multiplier = max(1.0, float(getattr(cfg, "NAVIGATOR_ROUTE_MERGE_SPAN_MULTIPLIER", 1.50)))
    tolerance = max(anchor * 1e-7, first_span * (multiplier - 1.0))
    far = max(prices) if side == "LONG" else min(prices)
    if side == "LONG":
        return anchor - tolerance <= source_price <= far + tolerance
    return far - tolerance <= source_price <= anchor + tolerance



def _card_tf(text: str) -> str:
    match = re.search(r"Таймфрейм:\s*([WDMH][0-9]*)", text or "")
    return match.group(1) if match else "H1"


def _append_target(targets: list[dict], price: float, label: str, anchor: float, direction: int, tolerance: float) -> None:
    if (price - anchor) * direction <= max(abs(anchor) * 1e-7, 1e-9):
        return
    if any(abs(price - float(item["price"])) <= tolerance for item in targets):
        return
    targets.append({"price": float(price), "tf": label})


def _module_targets(symbol: str, side: str, by_tf: dict, source_text: str, anchor: float, h1_atr: float) -> list[dict]:
    """Цель из геометрии источника, а не из общей лестницы всех модулей."""
    direction = 1 if side == "LONG" else -1
    family = _source_name(source_text)
    tf = _card_tf(source_text)
    bars = movement_progress._bars(by_tf, tf) or movement_progress._bars(by_tf, "H1")
    if len(bars) < 20:
        return []
    local_atr = movement_progress.atr(bars, 14) or h1_atr
    tolerance = local_atr * float(getattr(cfg, "NAVIGATOR_TARGET_MIN_GAP_ATR", .35))
    key = _float_line(source_text, "Ключевой уровень")
    targets: list[dict] = []
    # If the source module owns an explicit TR1, preserve it.  The old code
    # discarded Daily High/Low TR1 and silently substituted a farther H4/D1
    # ladder, which could make a tiny local reaction pass the fresh-entry gate.
    explicit_tr1 = _float_line(source_text, "TR1")
    if explicit_tr1 > 0:
        _append_target(targets, explicit_tr1, f"TR1 источника {tf}", anchor, direction, tolerance)
    swings = movement_progress._swings(tf, bars)
    ahead = [s for s in swings if (s.kind == ("high" if direction > 0 else "low")) and (s.price - anchor) * direction > 0]
    if movement_progress.fresh_targets_enabled():
        # Stage64: «встречный пул» is the NEAREST pool ahead that price has not
        # already traded through; swings are chronological, so ahead[0] was the
        # oldest one, often far away or already swept.
        tf_bars = bars if movement_progress._bars(by_tf, tf) else movement_progress._bars(by_tf, "H1")
        tf_key = tf if movement_progress._bars(by_tf, tf) else "H1"
        ahead = sorted((s for s in ahead
                        if not movement_progress.level_taken(by_tf, tf_key, tf_bars, s, direction)),
                       key=lambda s: abs(s.price - anchor))
    behind = [s for s in swings if (s.price - anchor) * direction < 0]
    if family == "Patterns" and key > 0:
        label = source_text.upper()
        measured_shape = any(name in label for name in (
            "ДВОЙНОЕ ДНО", "ДВОЙНОЕ ОСНОВАНИЕ", "ДВОЙНАЯ ВЕРШИНА",
            "ГОЛОВА И ПЛЕЧИ", "ПЕРЕВЁРНУТАЯ ГОЛОВА И ПЛЕЧИ"))
        source_anchors = re.search(
            r"^Опоры фигуры:\s*([0-9]+(?:\.[0-9]+)?)\s*·\s*шея\s*"
            r"([0-9]+(?:\.[0-9]+)?)\s*·\s*высота\s*([0-9]+(?:\.[0-9]+)?)"
            r"(?:\s*·\s*шея под головой\s*([0-9]+(?:\.[0-9]+)?))?\s*$",
            source_text, re.M)
        extreme = 0.0
        height = 0.0
        if (getattr(cfg, "STAGE27B_PATTERN_ANCHORS_FROM_CARD", True)
                and measured_shape and source_anchors):
            extreme, neckline, stated_height = map(float, source_anchors.groups()[:3])
            under_head = source_anchors.group(4)
            vertical_neck = float(under_head) if under_head is not None else neckline
            # Reject corrupt or contradictory source geometry: no invented TR.
            rounding_tolerance = .002 if 'JPY' in symbol else .00002
            if (not all(math.isfinite(v) and v > 0 for v in (extreme, neckline, stated_height, vertical_neck))
                    or abs(neckline - key) > rounding_tolerance
                    or abs(abs(vertical_neck - extreme) - stated_height) > rounding_tolerance
                    or (vertical_neck - extreme) * direction <= 0):
                height = 0.0
            else:
                height = stated_height
        elif not getattr(cfg, "STAGE27B_PATTERN_ANCHORS_FROM_CARD", True) or (
                "ДВОЙНОЕ ОСНОВАНИЕ" in label and direction > 0):
            # Stage 26 historic alias is kept for saved cards and its regression
            # test; REAL stage-27B cards require an actual detector anchor line.
            # The deprecated name never comes from patterns._fmt today.
            if getattr(cfg, "NAVIGATOR_PATTERN_MEASURED_FROM_EXTREME", True):
                lookback = int((getattr(cfg, "PATTERN_LOOKBACK", {'W1': 80, 'D1': 150, 'H4': 180, 'H1': 180, 'M15': 160, 'M5': 140}) or {}).get(tf, 160))
                recent = [s for s in swings if s.kind == ("low" if direction > 0 else "high")
                          and getattr(s, "final", True)
                          and 0 <= s.index < len(bars) and s.index >= max(0, len(bars)-lookback)
                          and (key - s.price)*direction > 0]
                if measured_shape and len(recent) >= 2 and abs(recent[-1].price - recent[-2].price) <= local_atr*.35:
                    extreme = (min(recent[-1].price, recent[-2].price) if direction > 0
                               else max(recent[-1].price, recent[-2].price))
            else:
                extreme = max((s.price for s in behind), default=0.0) if direction > 0 else min((s.price for s in behind), default=0.0)
            height = abs(extreme - key) if extreme else 0.0
        if height >= local_atr * .35:
            _append_target(targets, key + direction * height, f"измеренная фигура {tf}", anchor, direction, tolerance)
            _append_target(targets, key + direction * height * 1.272, f"расширение 1.272 {tf}", anchor, direction, tolerance)
    elif family == "Fibonacci":
        projection = re.search(r"^Проекция A[–-]B[–-]C:\s*(.+)$", source_text or "", re.M)
        if getattr(cfg, "STAGE27B_FIB_TARGETS_FROM_CARD", True) and projection:
            # Projection A-B-C belongs to the original closed H1 event, including
            # pullback point C; do not recalculate it from a different ZigZag.
            ratios = {float(r): float(v) for r, v in re.findall(
                r"(?<![\w.])(1\.272|1\.618)\s*=\s*([0-9]+(?:\.[0-9]+)?)", projection.group(1))}
            if len(ratios) == 2 and all(math.isfinite(v) and v > 0 for v in ratios.values()):
                _append_target(targets, ratios[1.272], f"Фибо A-B-C 1.272 {tf}", anchor, direction, tolerance)
                _append_target(targets, ratios[1.618], f"Фибо A-B-C 1.618 {tf}", anchor, direction, tolerance)
            # If the line exists but is invalid, FAIL CLOSED; no fake fallback.
        elif len(swings) >= 2:
            # Compatibility for pre-stage-26 cards without their own A-B-C line.
            # Unconfirmed final swings cannot produce an exact geometric TR.
            pair = ([s for s in swings if getattr(s, "final", True)]
                    if getattr(cfg, "STAGE27B_FIB_TARGETS_FROM_CARD", True) else swings)
            if len(pair) >= 2:
                leg = abs(pair[-1].price - pair[-2].price)
                if getattr(cfg, "NAVIGATOR_FIB_BASE_FROM_LEG_ORIGIN", True):
                    base = min(pair[-1].price, pair[-2].price) if direction > 0 else max(pair[-1].price, pair[-2].price)
                else:
                    base = pair[-2].price
                if leg >= local_atr * .35:
                    _append_target(targets, base + direction * leg * 1.272, f"Фибо 1.272 {tf}", anchor, direction, tolerance)
                    _append_target(targets, base + direction * leg * 1.618, f"Фибо 1.618 {tf}", anchor, direction, tolerance)
    elif family in {"Liquidity Sweep", "Daily High/Low"} and ahead:
        _append_target(targets, ahead[0].price, f"встречный пул {tf}", anchor, direction, tolerance)
    elif family in {"Order Block", "Breaker Block", "Imbalance/FVG", "BPR", "Disbalance"} and key > 0:
        _append_target(targets, key, f"граница модуля {tf}", anchor, direction, tolerance)
    return targets


def _trigger_route(symbol: str, side: str, by_tf: dict, source_text: str) -> dict | None:
    """Строит маршрут от цены свежего модульного события без повторного veto."""
    h1 = movement_progress._bars(by_tf, "H1")
    if len(h1) < 20:
        return None
    direction = 1 if side == "LONG" else -1
    h1_close = float(h1[-1].close)
    source_close = _source_price(source_text)
    # У M15-события цена подтверждения свежее последней закрытой H1. Маршрут
    # начинается именно от факта сигнала, поэтому первая карточка честно имеет
    # 0% пройденного пути, а не считает старую H1-цену движением назад/вперёд.
    anchor = source_close if source_close > 0 else h1_close
    current = anchor
    av = movement_progress.atr(h1, 14)
    if av <= 0:
        return None

    # Determine the route class before selecting targets.  A pullback against
    # D1/H4 is not allowed to inherit the same deep H4/D1 ladder as an impulse.
    d1 = movement_progress._bars(by_tf, "D1")
    h4 = movement_progress._bars(by_tf, "H4")
    d1_view = movement_progress._view("D1", d1)
    h4_view = movement_progress._view("H4", h4)
    mode = movement_progress._movement_mode(
        direction, d1_view.bias if d1_view else 0, h4_view.bias if h4_view else 0, by_tf, symbol)

    frames = [(tf, movement_progress._bars(by_tf, tf)) for tf in ("H4", "D1")]
    # Stage64: the same senior ladder as movement_progress, without pools
    # that price already traded through after they formed.
    candidates = [(d, float(p), tf) for d, p, tf in movement_progress._target_candidates(
        by_tf, [(tf, bars) for tf, bars in frames if len(bars) >= 20], direction, current)]
    candidates.sort(key=lambda item: item[0])
    targets = []
    # Navigator targets must be meaningfully separated. Very close structural
    # levels are one reaction area, not separate TR1/TR2 milestones.
    merge_atr = max(
        float(getattr(cfg, "MOVEMENT_TARGET_MERGE_ATR", .15)),
        float(getattr(cfg, "NAVIGATOR_TARGET_MIN_GAP_ATR", .35)),
    )
    tolerance = av * merge_atr
    min_target_distance = av * float(getattr(cfg, "NAVIGATOR_MIN_TR1_ATR", 0.6))
    source_targets = _module_targets(symbol, side, by_tf, source_text, anchor, av)
    explicit_tr1 = None
    if getattr(cfg, "STAGE29_NAVIGATOR_SOURCE_TR1_WINS", True):
        explicit_tr1 = next((item for item in source_targets
                             if str(item.get("tf", "")).startswith("TR1 источника")), None)
        if explicit_tr1 is not None:
            targets.append(dict(explicit_tr1))
    for _distance, price, tf in candidates:
        # An explicit source TR1 is the first route milestone. Senior H4/D1
        # swings at or before it may provide context but cannot replace it.
        if explicit_tr1 is not None and (price - float(explicit_tr1["price"])) * direction <= tolerance:
            continue
        # A structural extremum almost at the entry is part of the reaction
        # zone, not a useful TR1 milestone.  Skip it so Navigator cannot emit
        # an immediate "TR1 reached" card a few ticks after entry.
        if abs(price - anchor) < min_target_distance:
            continue
        if any(abs(price-item["price"]) <= tolerance for item in targets):
            continue
        targets.append({"price": price, "tf": tf})
        # For a counter-trend pullback the first senior structural level is a
        # reaction/invalidation boundary.  Deeper old H4/D1 extrema belong to
        # a possible structure-break scenario and must not be advertised as
        # continuation targets of the same pullback.
        if mode == "PULLBACK" or len(targets) == 3:
            break

    # Сначала геометрия самого сигнала и его таймфрейма. Общая лестница H4/D1
    # только дополняет её отдельными уровнями. Третья цель не добирается ATR.
    for item in source_targets:
        if explicit_tr1 is not None and item is explicit_tr1:
            continue
        if explicit_tr1 is not None and (float(item["price"]) - float(explicit_tr1["price"])) * direction <= tolerance:
            continue
        # Keep explicit source TR1 unchanged: this is the source's reported
        # target, not a Navigator-invented milestone. All other module targets
        # obey the same TR1 minimum distance as senior swing targets.
        if (getattr(cfg, "NAVIGATOR_MODULE_TARGETS_MIN_DISTANCE", True)
                and not str(item.get("tf", "")).startswith("TR1 источника")
                and abs(float(item["price"]) - anchor) < min_target_distance):
            continue
        if not any(abs(item["price"] - float(old["price"])) <= tolerance for old in targets):
            targets.append(item)
    targets.sort(key=lambda item: abs(float(item["price"]) - anchor))
    senior_cap = 0.0
    if getattr(cfg, "STAGE30B_NAVIGATOR_PULLBACK_CAP", True):
        senior_cap = _float_line(source_text, "Предел отката")
        if senior_cap > 0:
            role = re.search(r"^Роль: ОТКАТ внутри (W1|D1|H4|H1)\b", source_text or "", re.M)
            senior_tf = role.group(1) if role else "старшей фигуры"
            if (senior_cap - anchor) * direction <= 0:
                # The limit is already behind the entry: nothing is left of
                # this pullback. Do not invent a target beyond the senior level.
                log.info("NAVIGATOR_PULLBACK_CAP_BEHIND pair=%s side=%s anchor=%.5f cap=%.5f",
                         symbol, side, anchor, senior_cap)
                return None
            if abs(senior_cap - anchor) < min_target_distance:
                log.info("NAVIGATOR_PULLBACK_TOO_SHORT pair=%s side=%s anchor=%.5f cap=%.5f min=%.5f",
                         symbol, side, anchor, senior_cap, min_target_distance)
                return None
            # П3: no target beyond the senior figure's limit; the limit itself
            # is the single TR of a PULLBACK route.
            targets = [{"price": float(senior_cap), "tf": f"предел отката {senior_tf}"}]
            mode = "PULLBACK"
    if mode == "PULLBACK":
        targets = targets[:1] or targets
    else:
        targets = targets[:3]
    if not targets:
        price = anchor + direction * av
        targets.append({"price": price, "tf": f"{_card_tf(source_text)} ATR"})

    gap = movement_progress._strength_ok(symbol, side, {})[1]
    try:
        shared_state = market_state.build(symbol, by_tf, direction).as_dict()
    except Exception:
        log.exception("MARKET_STATE_NAVIGATOR_SKIPPED symbol=%s", symbol)
        shared_state = None
    return {
        "key": f"{symbol}|{side}|{h1[-1].dt}|trigger", "symbol": symbol, "side": side,
        "anchor": anchor, "current": current, "target": targets[0]["price"],
        "target_tf": targets[0]["tf"], "targets": targets,
        "progress": 0, "remaining": 100,
        "mode": mode,
        "gap": gap, "h1_dt": h1[-1].dt,
        # For M15/other fresh triggers the latest closed H1 can be older than
        # the actual signal. Time horizon must never point into the past.
        "horizon_base_dt": _source_event_dt(source_text),
        "market_state": shared_state,
        "senior_cap": float(senior_cap) if senior_cap > 0 else None,
    }



def _correlated_route_snapshot(active: dict, detail: str, observed_h1: str = "") -> dict:
    """Frozen OBSERVE_ONLY evidence; never affects the lifecycle decision.

    The lifecycle gate already decided the conflicting pair and puts its
    identity into ``detail``. Do not reimplement its USD-correlation policy.
    """
    parts = str(detail or "").split()
    other_pair = parts[0] if len(parts) == 2 else ""
    other_side = parts[1] if len(parts) == 2 else ""
    route = (active or {}).get(other_pair) if other_pair else None
    if not isinstance(route, dict) or route.get("status") != "ACTIVE" or route.get("side") != other_side:
        return {"status": "COUNTERPART_NOT_RESOLVED", "detail": str(detail or "")[:120],
                "observed_h1_dt": observed_h1, "observe_only": True}
    keys = ("status", "side", "start_h1", "last_h1", "created_at", "updated_at",
            "anchor", "target", "reached_count")
    return {"status": "CAPTURED", "pair": other_pair,
            "active_route": {key: route[key] for key in keys if key in route
                             and isinstance(route[key], (str, int, float, bool, type(None)))},
            "observed_h1_dt": observed_h1, "observe_only": True}


def assess_new_signal_significance(source_text: str, market: dict, strength: dict) -> dict:
    """Estimate whether a fresh module event has enough *remaining* trade value.

    This is a delivery gate, not a detector.  A rejected event remains available
    to internal candidate/confluence logic.  Candle count is deliberately not
    sufficient: we also require useful H1 price amplitude so five tiny range
    candles cannot outrank three meaningful directional candles.
    """
    result = {"eligible": True, "reason": "not_directional"}
    if not getattr(cfg, "SIGNAL_SIGNIFICANCE_GATE_ENABLED", True):
        return result
    symbol, side = _pair(source_text), _side(source_text)
    if not symbol or not side:
        return result
    by_tf = market.get(symbol) or {}
    route = _trigger_route(symbol, side, by_tf, source_text)
    if not route:
        # Нет маршрута — новый вход в чат не выпускаем. Событие остаётся внутренним.
        return {"eligible": False, "reason": "insufficient_data"}
    # Entry quality must be evaluated on the SAME final route Navigator will show.
    # Previously the significance gate saw a synthetic ATR TR1, then Next Pivot
    # could replace it with a target only a few pips away after the gate passed.
    pivot = _safe_next_pivot(symbol, by_tf)
    route = _route_with_next_pivot(route, pivot, by_tf)

    direction = 1 if side == "LONG" else -1
    views = {}
    for tf in ("D1", "H4", "H1", "M15", "M5"):
        minutes = {"D1": 1440, "H4": 240, "H1": 60, "M15": 15, "M5": 5}[tf]
        bars = movement_progress.closed_candles(by_tf.get(tf) or [], minutes)
        views[tf] = analyze_tf(tf, tf, bars).bias if len(bars) >= 20 else 0
    try:
        base, quote = symbol.split("/")
        gap = float(strength.get(base, 0)) - float(strength.get(quote, 0))
    except (TypeError, ValueError):
        gap = 0.0
    try:
        structure_ctx = structure_context.analyze_symbol(symbol, by_tf, direction)
        structure_text = structure_context.describe(structure_ctx)
    except Exception:
        structure_text = ""
    master = {
        "gap": gap,
        "senior_n": sum(views[tf] == direction for tf in ("D1", "H4", "H1")),
        "junior_n": sum(views[tf] == direction for tf in ("H1", "M15", "M5")),
    }
    horizon = _time_horizon(symbol, side, by_tf, route, master)
    remaining_h1 = int(horizon.get("high") or 0)

    h1 = movement_progress.closed_candles(by_tf.get("H1") or [], 60)
    av = movement_progress.atr(h1, 14) if h1 else 0.0
    if not math.isfinite(av) or av <= 0:
        return {"eligible": False, "reason": "invalid_atr"}
    try:
        anchor = float(route.get("anchor") or 0)
        tr1 = float(route.get("target") or anchor)
        final_targets = route.get("targets") or []
        final_price = float(final_targets[-1].get("price")) if final_targets else tr1
    except (TypeError, ValueError, OverflowError, IndexError, AttributeError):
        return {"eligible": False, "reason": "invalid_route"}
    if (not all(math.isfinite(v) and v > 0 for v in (anchor, tr1, final_price))
            or min((tr1-anchor)*direction, (final_price-anchor)*direction) <= 0):
        return {"eligible": False, "reason": "invalid_route"}
    route_atr = abs(tr1-anchor)/av
    final_route_atr = abs(final_price-anchor)/av
    if not all(math.isfinite(v) for v in (route_atr, final_route_atr)):
        return {"eligible": False, "reason": "invalid_route"}
    source_disp = None
    m_disp = re.search(r"Размер тела:\s*([0-9]+(?:[.,][0-9]+)?)\s*ATR", source_text or "", re.I)
    if m_disp:
        try: source_disp=float(m_disp.group(1).replace(",","."))
        except ValueError: source_disp=None

    recent = h1[-8:]
    body_ratios = sorted(abs(float(b.close) - float(b.open)) / av for b in recent) if recent else []
    if not all(math.isfinite(v) for v in body_ratios):
        return {"eligible": False, "reason": "invalid_h1_prices"}
    median_body_atr = body_ratios[len(body_ratios)//2] if body_ratios else 0.0
    if len(recent) >= 2:
        path = sum(abs(float(recent[i].close) - float(recent[i-1].close)) for i in range(1, len(recent)))
        net = abs(float(recent[-1].close) - float(recent[0].close))
        efficiency = net / path if path > 0 else 0.0
    else:
        efficiency = 0.0

    if not math.isfinite(efficiency) or not math.isfinite(gap):
        return {"eligible": False, "reason": "invalid_market_math"}
    min_h1 = int(getattr(cfg, "SIGNAL_MIN_REMAINING_H1", 2))
    min_route = float(getattr(cfg, "SIGNAL_MIN_ROUTE_ATR", .75))
    min_body = float(getattr(cfg, "SIGNAL_MIN_MEDIAN_H1_BODY_ATR", .18))
    strong_route = float(getattr(cfg, "SIGNAL_STRONG_ROUTE_ATR_OVERRIDE", 1.25))
    eff_floor = float(getattr(cfg, "SIGNAL_RANGE_EFFICIENCY_FLOOR", .18))

    ohlc = ohlc_movement.combine([
        (tf, movement_progress.closed_candles(by_tf.get(tf) or [], minutes))
        for tf, minutes in (("H4",240),("H1",60),("M15",15),("M5",5))
    ], direction) if getattr(cfg, "OHLC_MOVEMENT_FILTER_ENABLED", True) else {"available": False}

    # Latency guard. When a module prints the candle close time, infer the
    # execution timeframe and reject a NEW Telegram entry once that fact is
    # already older than roughly one candle. This does not erase the event:
    # it remains internal and can update an already active route.
    source_age_min = None
    source_tf = None
    if getattr(cfg, "SIGNAL_SOURCE_FRESHNESS_ENABLED", True):
        source_iso = _source_event_dt(source_text)
        if source_iso:
            upper = (source_text or "").upper()
            m = re.search(r"(?:ПОДТВЕРЖДЕНИЕ(?:\s+ПРОБОЯ)?|ЗАКРЫТ(?:АЯ|ОЙ)?)[^\n]{0,45}\b(M5|M15|H1|H4|D1)\b", upper)
            if not m and "ПАТТЕРН ПОДТВЕРЖДЁН" in upper:
                m = re.search(r"^ТАЙМФРЕЙМ:\s*(M5|M15|H1|H4|D1)\b", upper, re.M)
            source_tf = m.group(1) if m else None
            tf_min = {"M5":5,"M15":15,"H1":60,"H4":240,"D1":1440}.get(source_tf or "")
            if tf_min:
                try:
                    event_dt = datetime.fromisoformat(source_iso)
                    now_local = datetime.now(ZoneInfo("Europe/Amsterdam"))
                    source_age_min = max(0.0, (now_local-event_dt).total_seconds()/60.0)
                    max_age = tf_min * float(getattr(cfg, "SIGNAL_SOURCE_MAX_CANDLES_AGE", 1.25))
                    if source_age_min > max_age:
                        return {"eligible": False, "reason": "stale_source",
                                "source_tf": source_tf, "source_age_min": round(source_age_min,1),
                                "remaining_h1": remaining_h1, "route_atr": round(route_atr,3),
                                "median_body_atr": round(median_body_atr,3),
                                "efficiency": round(efficiency,3), "ohlc": ohlc}
                except (TypeError, ValueError):
                    pass
        if source_age_min is None:
            queued = candidate_age_minutes(source_text)
            if queued is not None:
                source_age_min = queued
                max_queued = 60.0 * float(getattr(cfg, "SIGNAL_SOURCE_MAX_CANDLES_AGE", 1.25))
                if queued > max_queued:
                    return {"eligible": False, "reason": "stale_source",
                            "source_tf": source_tf or "H1", "source_age_min": round(queued, 1),
                            "remaining_h1": remaining_h1, "route_atr": round(route_atr, 3),
                            "median_body_atr": round(median_body_atr, 3),
                            "efficiency": round(efficiency, 3), "ohlc": ohlc}

    early_ohlc = bool(ohlc.get("available") and float(ohlc.get("score", 50)) >=
                      float(getattr(cfg, "SIGNAL_EARLY_OHLC_SCORE", 68)) and
                      not ohlc.get("weak_reversal") and not ohlc.get("range_like"))

    early = ohlc_movement.early_entry_check(by_tf, direction)
    min_final_tr1 = float(getattr(cfg, "SIGNAL_MIN_FINAL_TR1_ATR", .60))
    min_final_route = float(getattr(cfg, "SIGNAL_MIN_FINAL_ROUTE_ATR", 1.35))
    max_source_disp = float(getattr(cfg, "SIGNAL_MAX_SOURCE_DISPLACEMENT_ATR", 1.80))
    # weak_reversal is contextual unless a real structural reversal is confirmed.
    # A weak local tail may reduce quality, but must not be an automatic veto.
    structural_opposite = bool(structure_ctx and structure_context.alignment(structure_ctx, direction) < 0 and
                               getattr(structure_ctx, "state", "") in ("CONFIRMED", "SHIFT_CONFIRMED"))
    if structural_opposite and ohlc.get("weak_reversal"):
        eligible, reason = False, "confirmed_structural_reversal"
    elif not early.get("allow", True):
        eligible, reason = False, early.get("reason") or "late_after_impulse"
    elif route_atr < min_final_tr1:
        eligible, reason = False, "insufficient_room_to_tr1"
    elif final_route_atr < min_final_route:
        eligible, reason = False, "insufficient_room_to_route"
    elif source_disp is not None and source_disp > max_source_disp and route_atr < strong_route:
        eligible, reason = False, "displacement_already_consumed"
    elif remaining_h1 < min_h1 and not early_ohlc:
        eligible, reason = False, "short_horizon"
    elif route_atr < min_route:
        eligible, reason = False, "small_route"
    elif route_atr < strong_route and median_body_atr < min_body and efficiency < eff_floor:
        eligible, reason = False, "small_range_candles"
    else:
        eligible, reason = True, "significant"
    result = {
        "eligible": eligible, "reason": reason, "remaining_h1": remaining_h1,
        "route_atr": round(route_atr, 3), "final_route_atr": round(final_route_atr, 3),
        "source_displacement_atr": source_disp, "median_body_atr": round(median_body_atr, 3),
        "efficiency": round(efficiency, 3), "ohlc": ohlc,
        "early_ohlc": early_ohlc, "source_tf": source_tf, "source_age_min": source_age_min,
        "early_entry": early,
    }
    if getattr(cfg, "TRADE_LIFECYCLE_ENABLED", True):
        try:
            events = newsmod.load_events()
        except Exception:
            events = []
        try:
            active = (_load().get("active") or {}) if getattr(cfg, "TRADE_LIFECYCLE_CORRELATED_USD", True) else {}
        except Exception:
            active = {}
        try:
            life = trade_lifecycle.evaluate(
                symbol, direction, by_tf, events, significance=result,
                active_routes=active,
                now_local=datetime.now(ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))),
            )
            result["trade_lifecycle"] = life.describe()
            result["trade_lifecycle_status"] = life.status
            result["trade_lifecycle_reason"] = life.reason
            if life.reason in ("correlated_usd_exposure", "opposite_active_route"):
                # Capture the conflicting ACTIVE route as it appeared when the
                # gate rejected the candidate; never fetch it at replay time.
                result["correlated_route_snapshot"] = _correlated_route_snapshot(
                    active, life.detail, str(h1[-1].dt) if h1 else "")
            if not life.allow_new_entry:
                result["eligible"] = False
                result["reason"] = life.reason
        except Exception:
            log.exception("TRADE_LIFECYCLE_GATE %s", symbol)
    return result

def build_source_companion(source_text: str, market: dict, strength: dict) -> tuple[str, list[str]] | None:
    """Немедленно принимает доставляемый модульный сигнал на сопровождение."""
    symbol, side = _pair(source_text), _side(source_text)
    if not symbol or not side:
        return None
    # One immutable event-time snapshot feeds route, TF counters, ZigZag and
    # Market State.  Do not mix candles fetched/closed at different moments.
    by_tf = freeze_by_tf(market.get(symbol) or {})
    active = (_load().get("active") or {}).get(symbol) or {}
    source_price = _source_price(source_text)
    same_active = bool(
        active.get("status") == "ACTIVE" and active.get("side") == side
        and _route_geometrically_compatible(active, source_price)
    )
    route = None
    if same_active and active.get("anchor") and active.get("targets"):
        h1 = movement_progress._bars(by_tf, "H1")
        current = source_price if source_price > 0 else (float(h1[-1].close) if h1 else float(active["anchor"]))
        route = {
            "symbol": symbol, "side": side, "anchor": float(active["anchor"]),
            "current": current, "target": float(active.get("target") or active["targets"][0]["price"]),
            "target_tf": active.get("target_tf") or active["targets"][0].get("tf", ""),
            "targets": [dict(item) for item in active["targets"]],
            "mode": active.get("mode") or "LOCAL",
        }
    if not route:
        route = _trigger_route(symbol, side, by_tf, source_text)
    if not route:
        return None
    pivot = _safe_next_pivot(symbol, by_tf)
    route = _route_with_next_pivot(route, pivot, by_tf)
    direction = 1 if side == "LONG" else -1
    views = {}
    for tf in ("D1", "H4", "H1", "M15", "M5"):
        minutes = {"D1": 1440, "H4": 240, "H1": 60, "M15": 15, "M5": 5}[tf]
        bars = movement_progress.closed_candles(by_tf.get(tf) or [], minutes)
        views[tf] = analyze_tf(tf, tf, bars).bias if len(bars) >= 20 else 0
    try:
        base, quote = symbol.split("/")
        gap = float(strength.get(base, 0)) - float(strength.get(quote, 0))
    except (TypeError, ValueError):
        gap = 0.0
    try:
        zz = zigzag_scanner.analyze_symbol(symbol, by_tf)
        zz_dirs = zz.get("zigzag_directions") or {}
        zz_side = int(zz_dirs.get("H4", 0))
        zz_text = "LONG" if zz_side > 0 else ("SHORT" if zz_side < 0 else "RANGE")
        # For a ZigZag source card, the confirmation counters must describe
        # the same ZigZag timeframe states shown in that card.  Mixing the
        # generic trend analyser with ZigZag directions produced impossible
        # displays such as D1/H4/H1=3/3 SHORT while H4 ZigZag was LONG.
        if _source_name(source_text) == "ZigZag":
            # The ZigZag card prints `directions` (ensemble decision).  Counters
            # must use those exact same states; raw base-swing directions can
            # disagree and previously produced e.g. visible H1/M15/M5 LONG but 2/3.
            displayed_dirs = zz.get("directions") or {}
            for tf in ("D1", "H4", "H1", "M15", "M5"):
                if tf in displayed_dirs:
                    views[tf] = int(displayed_dirs.get(tf) or 0)
    except Exception:
        zz_text = "RANGE"
    try:
        structure_ctx = structure_context.analyze_symbol(symbol, by_tf, direction)
        structure_text = structure_context.describe(structure_ctx)
    except Exception:
        structure_text = ""
    try:
        source_regime = market_regime.analyze_symbol(symbol, by_tf)
        source_regime_name = source_regime.name if source_regime else "UNKNOWN"
    except Exception:
        source_regime_name = "UNKNOWN"
    master = {
        "symbol": symbol, "side": side,
        "quality": _source_number(source_text, "💪 Качество", _source_number(source_text, "Качество", 75)),
        "confidence": _source_number(source_text, "📈 Уверенность модели", _source_number(source_text, "Оценка сценария", _source_number(source_text, "📈 Вероятность", _source_number(source_text, "Вероятность", 70)))),
        "gap": gap,
        "senior_n": sum(views[tf] == direction for tf in ("D1", "H4", "H1")),
        "junior_n": sum(views[tf] == direction for tf in ("H1", "M15", "M5")),
        "structure_context": structure_text,
        "zigzag_h4": zz_text, "evidence": [f"{_source_name(source_text)} подтвердил событие"],
        "source_accepted": True, "tf_biases": views,
        "next_pivot": pivot, "by_tf": by_tf, "market": market,
        "regime": source_regime_name,
    }
    if same_active:
        previous_names = [part.strip() for part in str(active.get("sources") or "").split("·") if part.strip()]
        master["source_names_override"] = list(dict.fromkeys(previous_names + [_source_name(source_text)]))
        master["evidence"] = [f"{_source_name(source_text)} дополнительно подтвердил действующий маршрут"]
    scaled = _scale_route(route)
    max_initial = int(getattr(cfg, "SIGNAL_INITIAL_MAX_PROGRESS_PCT", 35))
    # A fresh module event may be valid, but Navigator must not present it as a
    # new entry after most of TR1 has already been consumed. Existing routes
    # continue through lifecycle updates instead.
    if not same_active and scaled.get("tr1_progress", scaled.get("progress", 100)) > max_initial:
        return None
    return format_confirmed(master, scaled, [source_text]), [source_text]


def _time_horizon(symbol: str, side: str, by_tf: dict, route: dict, master: dict | None = None) -> dict:
    """Вероятностное окно сценария. Не является таймером выхода или новым сигналом."""
    master = master or {}
    low, high, samples = 1, 3, 0
    try:
        zz = zigzag_scanner.analyze_symbol(symbol, by_tf)
        if int(zz.get("duration_samples") or 0) >= int(getattr(cfg, "NAVIGATOR_TIME_MIN_SAMPLES", 5)):
            low = max(1, int(zz.get("duration_low") or low))
            high = max(low, int(zz.get("duration_high") or high))
            samples = int(zz.get("duration_samples") or 0)
    except Exception:
        pass
    mode = route.get("mode") or "LOCAL"
    if str(master.get("regime") or "").upper() in ("RANGE", "COMPRESSION"):
        mode = "LOCAL"
    if mode == "PULLBACK":
        high = min(high, int(getattr(cfg, "NAVIGATOR_TIME_PULLBACK_MAX_H1", 4)))
    elif mode == "LOCAL":
        high = min(high, int(getattr(cfg, "NAVIGATOR_TIME_LOCAL_MAX_H1", 3)))
    else:
        high = min(high, int(getattr(cfg, "NAVIGATOR_TIME_IMPULSE_MAX_H1", 6)))
    low = min(low, high)
    direction = 1 if side == "LONG" else -1
    directed_gap = float(master.get("gap") or 0) * direction
    senior = int(master.get("senior_n") or 0)
    junior = int(master.get("junior_n") or 0)
    # Сильное согласие допускает верхнюю часть окна; конфликт сжимает горизонт.
    if (directed_gap < 0 and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True)) or senior <= 1 or junior <= 1:
        high = max(low, min(high, 2))
    h1 = movement_progress.closed_candles(by_tf.get("H1") or [], 60)
    end_low = end_high = ""
    if h1:
        try:
            raw_base = route.get("horizon_base_dt")
            raw = str(raw_base or h1[-1].dt).replace("Z", "+00:00")
            dt = datetime.fromisoformat(raw)
            amsterdam = ZoneInfo("Europe/Amsterdam")
            if dt.tzinfo is None:
                # Twelve Data candle timestamps in this project are treated as
                # Europe/Amsterdam when no offset is supplied.
                dt = dt.replace(tzinfo=amsterdam)
            else:
                dt = dt.astimezone(amsterdam)
            # Source cards such as ZigZag do not carry an explicit close time.
            # In that case an old provider H1 timestamp must not make the
            # displayed horizon end in the past. Anchor the estimate to the
            # current Amsterdam hour when it is newer than the last H1 stamp.
            if not raw_base:
                now = datetime.now(amsterdam).replace(minute=0, second=0, microsecond=0)
                if now > dt:
                    dt = now
            end_low = (dt + timedelta(hours=low)).strftime("%H:%M")
            end_high = (dt + timedelta(hours=high)).strftime("%H:%M")
        except (TypeError, ValueError):
            pass
    label = {"PULLBACK": "отката", "IMPULSE": "импульса", "LOCAL": "локальной реакции"}.get(mode, "сценария")
    return {"low": low, "high": high, "samples": samples, "end_low": end_low, "end_high": end_high, "label": label}



_SOURCE_LEVEL_LABELS = (("Отмена / SL", "отмены"), ("Отмена (H1)", "отмены"), ("Отмена (H4)", "отмены"),
                        ("Уровень отмены", "отмены"), ("Отмена:", "отмены"), ("Ключевой уровень:", "ключевым"))


def _ote_beyond_source_level(pe_ctx, side: str, sources) -> tuple[str, float] | None:
    """(label, level) when the whole OTE zone is past the source invalidation /
    key level in the losing direction (SHORT: above it, LONG: below it)."""
    try:
        lo, hi = float(pe_ctx.ote_low), float(pe_ctx.ote_high)
    except (TypeError, ValueError, AttributeError):
        return None
    if not (lo > 0 and hi > 0):
        return None
    for label, word in _SOURCE_LEVEL_LABELS:
        for text in sources or []:
            for raw in str(text or "").splitlines():
                line = re.sub(r"^[^\wА-Яа-яЁё]+", "", raw.strip())
                if not line.startswith(label) or "гипотез" in line or "ранее подтверждённого" in line:
                    continue
                nums = re.findall(r"(?<![\d.])(\d{1,4}\.\d{2,6})(?![\d.])", line.split(":", 1)[-1])
                if not nums:
                    continue
                level = float(nums[0])
                if (side == "SHORT" and lo > level) or (side == "LONG" and hi < level):
                    return word, level
                return None
    return None


def _picture_line(side: str, macro_lines: list[str], zz_h4: str, display_mode: str) -> str:
    m = re.search(r"(?:совпадают|Согласование) W1/D1/H4/H1:\s*(\d)/4", "\n".join(macro_lines or []))
    if not m:
        return ""
    aligned = int(m.group(1))
    older = (f"старшее движение {side} ({aligned}/4 ТФ за)" if aligned >= 2 else
             f"старшие ТФ {side} не подтверждают ({aligned}/4)")
    wave = {"RANGE": "волна H4 без направления", side: f"волна H4 тоже {side}"}.get(
        zz_h4, f"волна H4 против ({zz_h4})")
    return f"📌 Картина: {older} · {wave} · сигнал: {str(display_mode or '').lower()}"

def _time_horizon_lines(h: dict) -> list[str]:
    # Stage46: a degenerate range («3–3», «18:00–18:00») is printed as one value.
    span = (f"около {h['low']}" if h['low'] == h['high'] else f"{h['low']}–{h['high']}")
    lines = [f"⏱ Вероятное окно {h['label']}: ещё {span} закрытых H1 ({span} ч)"]
    if h.get("end_low") and h.get("end_high"):
        when = (f"около {h['end_low']}" if h['end_low'] == h['end_high'] else f"{h['end_low']}–{h['end_high']}")
        lines.append(f"• Ориентир по времени: {when} · Europe/Amsterdam")
    if h.get("samples"):
        lines.append(f"• Статистическая база: {h['samples']} завершённых ZigZag-волн")
    lines.append("• После каждой закрытой H1 окно пересчитывается; истечение окна само по себе не отменяет сценарий")
    return lines



def _macro_horizon_lines(side: str, by_tf: dict, symbol: str = "") -> list[str]:
    """Dynamic HTF direction horizon, enriched by book-derived persistence context.

    This is deliberately a *range*, never a promised expiry date.  HTF alignment
    sets the base window; Kaufman-style movement efficiency/trend maturity and
    Turtle acceptance/failure context then widen or compress it.
    """
    direction = 1 if side == "LONG" else -1
    aligned = 0
    for tf, mins in (("W1",10080),("D1",1440),("H4",240),("H1",60)):
        bars = movement_progress.closed_candles((by_tf or {}).get(tf) or [], mins)
        if len(bars) >= 20 and analyze_tf(tf, tf, bars).bias == direction:
            aligned += 1

    # Base ranges in hours.  They are intentionally broad because this is a
    # macro scenario horizon, not a trade timer.
    ranges = {4:(72,240), 3:(24,120), 2:(12,48)}
    if aligned < 2:
        return ["🧭 Горизонт основного направления: локальный сценарий; старший горизонт не подтверждён",
                f"• Согласование W1/D1/H4/H1: {aligned}/4 · пересчёт после каждой закрытой H1 и при структурной смене"]
    low, high = ranges[aligned]
    notes = []

    dq = decision_quality_context.analyze_symbol(symbol, by_tf, direction) if symbol else None
    if dq:
        if dq.state == "РАЗВИВАЮЩИЙСЯ ТРЕНД" and dq.efficiency >= .36:
            high = int(round(high * 1.20)); notes.append("тренд развивается, движение сохраняет эффективность")
        elif "РАСТЯНУТЫЙ" in dq.state:
            low = max(6, int(round(low * .55))); high = max(low, int(round(high * .55)))
            notes.append("тренд зрелый/растянутый — горизонт сокращён")
        elif dq.state == "ЗРЕЛЫЙ ТРЕНД":
            high = max(low, int(round(high * .75))); notes.append("тренд уже зрелый")
        elif dq.efficiency <= .18:
            low = max(6, int(round(low * .60))); high = max(low, int(round(high * .65)))
            notes.append("низкая эффективность движения — повышен риск боковика")

    tc = turtle_breakout_context.analyze_symbol(symbol, by_tf, direction) if symbol else None
    if tc:
        if tc.invalidated or tc.alignment < 0:
            low = max(4, int(round(low * .50))); high = max(low, int(round(high * .55)))
            notes.append("пробой/принятие цены против сценария сокращает горизонт")
        elif tc.alignment > 0:
            high = int(round(high * 1.10)); notes.append("breakout/reclaim-контекст поддерживает направление")

    pf = pattern_failure_context.analyze_symbol(symbol, by_tf, direction) if symbol else None
    if pf and pf.state == "ПРОВАЛ ПАТТЕРНА ПОДТВЕРЖДЁН":
        notes.append(f"провал {pf.original_pattern} подтверждает {pf.failure_side}")

    # Keep estimates useful and bounded for an intraday FX system.
    low, high = max(4, min(low, 168)), max(low, min(high, 336))
    def human(hours:int) -> str:
        if hours < 24: return f"{hours} ч"
        days = hours / 24
        return f"{int(days)} дн." if days.is_integer() else f"{days:.1f} дн."
    stage = dq.state if dq else ("СИЛЬНОЕ HTF-СОГЛАСОВАНИЕ" if aligned >= 3 else "ПЕРЕХОДНЫЙ HTF-КОНТЕКСТ")
    lines = [f"🧭 Горизонт основного направления {side}: ориентировочно {human(low)}–{human(high)}",
             f"• Стадия старшего движения {side}: {stage} · совпадают W1/D1/H4/H1: {aligned}/4"]
    if dq:
        lines.append(f"• Эффективность движения: {dq.efficiency:.2f} · зрелость: {dq.trend_age_atr:.2f} ATR")
    if notes:
        lines.append("• Корректировка горизонта: " + "; ".join(notes[:2]))
    lines.append("• Это вероятностный диапазон, не обещание срока; пересчитывается после каждой закрытой H1 и при structural shift")
    return lines

def _strength_dynamics_context(symbol: str, side: str, by_tf: dict) -> dict:
    """Translate basket-gap dynamics into Navigator context, never a hard veto."""
    h1_series = {}
    # Strength is a basket measure, therefore this helper is normally fed the
    # whole market via ``master['market']``. Keep a safe empty fallback.
    market = by_tf if all('/' in str(k) for k in (by_tf or {})) else {}
    for pair, frames in market.items():
        h1_series[pair] = (frames or {}).get("H1") or []
    raw = currency_strength_dynamics(
        h1_series, symbol, int(getattr(cfg, "STRENGTH_LOOKBACK", 4)),
        int(getattr(cfg, "NAVIGATOR_STRENGTH_DYNAMICS_SAMPLES", 4)),
    ) if h1_series else {"gaps": [], "state": "UNKNOWN", "delta": 0.0, "crossed": False}
    direction = 1 if side == "LONG" else -1
    gaps = list(raw.get("gaps") or [])
    directed = [g * direction for g in gaps]
    delta = float(raw.get("delta") or 0.0) * direction
    state = str(raw.get("state") or "UNKNOWN")
    if direction < 0:
        state = {"RISING": "FALLING", "FALLING": "RISING"}.get(state, state)
    risk_cross = bool(raw.get("crossed")) and len(directed) >= 2 and directed[-1] < 0 and directed[-2] < 0
    if risk_cross:
        label = "⚠️ устойчиво перешла против направления · риск маршрута вырос"
        adjustment = -3
    elif state == "RISING" and delta > 0:
        label = "🟢 преимущество усиливается"
        adjustment = 2
    elif state == "FALLING" and delta < 0:
        label = "🟡 относительная сила последовательно ослабевает"
        adjustment = -2
    else:
        label = "⚪ без устойчивого изменения"
        adjustment = 0
    return {**raw, "directed_delta": delta, "label": label, "adjustment": adjustment, "risk_cross": risk_cross}

def format_confirmed(master: dict, route: dict, sources: list[str], reversal: bool = False) -> str:
    side = master["side"]
    icon = "🟢" if side == "LONG" else "🔴"
    mode_names = {
        "IMPULSE": "ОСНОВНОЙ ИМПУЛЬС", "LOCAL": "ЛОКАЛЬНОЕ ДВИЖЕНИЕ",
        "PULLBACK": "ПОДТВЕРЖДЁННЫЙ ОТКАТ",
    }
    evidence = list(master.get("evidence") or [])[:3]
    echo = master.get("echo")
    next_pivot = master.get("next_pivot")
    source_names = (list(master.get("source_names_override") or [])
                    or list(dict.fromkeys(_source_name(text) for text in sources)))
    local_early = bool(master.get("local_early"))
    source_accepted = bool(master.get("source_accepted"))
    direction = 1 if side == "LONG" else -1
    raw_gap = float(master.get("gap") or 0)
    directed_gap = raw_gap * direction
    symbol = str(master.get("symbol") or _pair(sources[0] if sources else "") or "")
    pair_label = symbol.replace("/", "−") if symbol else "BASE−QUOTE"
    tf_biases = master.get("tf_biases") or {}
    h1_bias = int(tf_biases.get("H1") or 0)
    zz_value = master.get("zigzag_h4")
    zz_opposite = zz_value not in (None, "", "RANGE", side)
    if directed_gap >= .03:
        strength_line = f"• Разница силы {pair_label}: {raw_gap:+.2f} · 🟢 поддерживает {side}"
    elif directed_gap <= -.03:
        strength_line = f"• Разница силы {pair_label}: {raw_gap:+.2f} · 🔴 против направления {side}"
    else:
        strength_line = f"• Разница силы {pair_label}: {raw_gap:+.2f} · 🟡 почти равная"
    strength_dynamic = _strength_dynamics_context(symbol, side, master.get("market") or {})
    strength_dynamic_line = f"• Динамика силы: {strength_dynamic['label']}"
    character = pair_character_matrix.analyze(symbol, (master.get("market") or {}).get(symbol) or master.get("by_tf") or {}, {})
    if character.get("ready"):
        character = dict(character); character["strength_gap"] = round(raw_gap, 4); character["strength_known"] = True
        character = pair_character_matrix.attach_interaction(character, master.get("regime"), (master.get("market") or {}).get(symbol) or master.get("by_tf") or {})
    # Stage46b: this is HOW the pair usually trades (history), not the current trend.
    character_line = (f"• Характер пары по истории: {character.get('label')} · склонность к тренду {character.get('trend_persistence', 0):.0f}/100 · "
                      f"шум {character.get('noise', 0):.0f}/100" if character.get("ready") else "• Характер пары: статистика накапливается")
    mx = character.get('interaction_matrix') or {}
    if mx.get('ready'):
        character_line += f" · матрица {mx.get('score', 50):.0f}/100"
    adjustment = (0 if getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True) else int(strength_dynamic.get("adjustment") or 0))
    if adjustment:
        master = dict(master)
        master["quality"] = max(0, min(100, int(master.get("quality") or 0) + adjustment))
        master["confidence"] = max(0, min(100, int(master.get("confidence") or 0) + adjustment))
    navigator_status = ""
    pending_reversal = bool(master.get("pending_reversal"))
    assessment = f"{icon} направление {side} подтверждено по закрытой H1-свече."
    regime_name = str(master.get("regime") or "UNKNOWN").upper()
    nondirectional_regime = regime_name in ("RANGE", "COMPRESSION")
    display_mode = mode_names.get(route["mode"], route["mode"])
    if nondirectional_regime:
        regime_label = "БОКОВИК" if regime_name == "RANGE" else "СЖАТИЕ / БОКОВИК"
        bias_label = "ВНИЗ" if side == "SHORT" else "ВВЕРХ"
        display_mode = f"{regime_label} · ЛОКАЛЬНЫЙ УКЛОН {bias_label}"
    # H4 ZigZag remains structural context, but it cannot promote a local
    # reaction to PULLBACK by itself.  Only the shared route classifier may
    # use that label after closed-H1 geometry confirms it.
    if source_accepted and zz_opposite and not nondirectional_regime:
        if route.get("mode") == "PULLBACK":
            display_mode = "ПОДТВЕРЖДЁННЫЙ ОТКАТ ПРОТИВ ОСНОВНОГО " + str(zz_value)
        else:
            display_mode = "ЛОКАЛЬНАЯ РЕАКЦИЯ ПРОТИВ ОСНОВНОГО " + str(zz_value)
    if source_accepted:
        # HTF hierarchy: D1/H4 are structural parents. An opposite LTF event is
        # tracked as a local reaction/pullback and must never be presented as a
        # confirmed reversal of the higher-timeframe route.
        d1_bias = int(tf_biases.get("D1") or 0)
        h4_bias = int(tf_biases.get("H4") or 0)
        htf_opposite = (h4_bias == -direction or d1_bias == -direction)
        no_tf_confirmation = (int(master.get("senior_n") or 0) == 0
                              and int(master.get("junior_n") or 0) == 0)
        conflicts = htf_opposite or h1_bias == -direction or (directed_gap <= -.03 and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True)) or zz_opposite
        fully_confirmed = (not htf_opposite and int(master.get("senior_n") or 0) == 3
                           and int(master.get("junior_n") or 0) == 3
                           and h1_bias == direction and (directed_gap >= .03 or getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True))
                           and not zz_opposite)
        if fully_confirmed:
            navigator_status = "✅ ПОЛНОСТЬЮ ПОДТВЕРЖДЁН"
            assessment = f"✅ направление {side} подтверждено закрытыми таймфреймами и принято на сопровождение."
        elif htf_opposite:
            if nondirectional_regime:
                navigator_status = f"↔ {('БОКОВИК' if regime_name == 'RANGE' else 'СЖАТИЕ / БОКОВИК')} · ЛОКАЛЬНАЯ РЕАКЦИЯ {side} · РАЗВОРОТ НЕ ПОДТВЕРЖДЁН"
                assessment = (f"↔ рынок остаётся ненаправленным; локальная реакция {side} принята на сопровождение, "
                              "а D1/H4 и ZigZag показаны только как старший контекст. Направленный откат не объявляется.")
            else:
                navigator_status = "⚠️ ЛОКАЛЬНОЕ ДВИЖЕНИЕ ПРОТИВ HTF · РАЗВОРОТ НЕ ПОДТВЕРЖДЁН"
                assessment = f"⚠️ локальное {side} принято на сопровождение, но D1/H4 имеют приоритет; смена старшего маршрута не подтверждена."
                display_mode = ("ПОДТВЕРЖДЁННЫЙ ОТКАТ ПРОТИВ HTF"
                                if route.get("mode") == "PULLBACK"
                                else "ЛОКАЛЬНАЯ РЕАКЦИЯ ПРОТИВ HTF")
        elif no_tf_confirmation:
            navigator_status = "🔴 ЛОКАЛЬНАЯ РЕАКЦИЯ · ОСНОВНОЙ МАРШРУТ НЕ ПОДТВЕРЖДЁН"
            assessment = (f"🔴 зафиксирована локальная реакция {side}, но закрытые "
                          "таймфреймы ещё не подтвердили продолжение маршрута.")
            display_mode = "ЛОКАЛЬНАЯ РЕАКЦИЯ"
            # A confirmed Levels/retest reaction with zero TF continuation is
            # not a full route. Keep only the nearest valid target; TR2/TR3
            # become eligible only after the Navigator promotes the event to
            # a TF-confirmed continuation on a later closed-candle cycle.
            local_targets = list(route.get("targets") or [])[:1]
            if local_targets:
                route = dict(route)
                route["mode"] = "LOCAL"
                route["targets"] = local_targets
                route["target"] = local_targets[0]["price"]
                route["target_tf"] = local_targets[0]["tf"]
                route = _scale_route(route)
        elif conflicts:
            navigator_status = "⚠️ ПРИНЯТ НА СОПРОВОЖДЕНИЕ · ЕСТЬ ВСТРЕЧНЫЕ ФАКТОРЫ"
            assessment = f"⚠️ сигнал {side} принят на сопровождение, но подтверждение пока частичное."
        else:
            navigator_status = "🟡 ПРИНЯТ НА СОПРОВОЖДЕНИЕ · ПОДТВЕРЖДЕНИЕ ЧАСТИЧНОЕ"
            assessment = f"🟡 сигнал {side} принят на сопровождение; часть таймфреймов пока нейтральна."
            if int(master.get("junior_n") or 0) < 2:
                display_mode = "РАННЯЯ СТАДИЯ ИМПУЛЬСА"
    if pending_reversal:
        navigator_status = "⚠️ CHoCH / СТРУКТУРНАЯ СМЕНА · НОВЫЙ BOS ЕЩЁ НЕ ПОДТВЕРЖДЁН"
        assessment = f"⚠️ ранняя смена структуры в {side} есть, но полноценный разворот будет подтверждён только после BOS нового направления."
        display_mode = "ПОТЕНЦИАЛЬНАЯ СМЕНА / РАЗВОРОТ НЕ ПОДТВЕРЖДЁН"
    # A source can pass its own checks while H1 Direction is opposite or
    # fewer than two junior frames agree. Do not describe this as full H1
    # direction confirmation; this is a caption-only clarification.
    partial_h1 = (not source_accepted and not local_early and
                  (h1_bias == -direction or int(master.get('junior_n') or 0) < 2))
    if partial_h1 and not pending_reversal:
        navigator_status = '⚠️ НЕПОЛНОЕ ПОДТВЕРЖДЕНИЕ МЛАДШИХ TF'
        assessment = (f'⚠️ событие {side} зафиксировано после закрытия H1, '
                      'но направление H1/M15/M5 подтверждено не большинством; '
                      'это не подтверждение единого тренда H1.')
    title = ("🧭 НАВИГАТОР СОПРОВОЖДАЕТ СИГНАЛ" if source_accepted else
             ("⚡ РАННИЙ ЛОКАЛЬНЫЙ СИГНАЛ" if local_early else
              ("🔄 НАПРАВЛЕНИЕ СМЕНИЛОСЬ" if reversal else ("🧭 НАВИГАТОР · ЧАСТИЧНОЕ СОГЛАСОВАНИЕ" if partial_h1 else "🧭 ПОДТВЕРЖДЁННЫЙ НАВИГАТОР"))))
    zz_h4 = master.get("zigzag_h4", side)
    zz_line = ("• Старший тренд ещё не подтверждён полностью" if local_early else
               ("• Текущая волна H4 (ZigZag): без направления" if zz_h4 == "RANGE" else
                (f"• ZigZag H4: {side}" if zz_h4 == side else
                 (f"• ZigZag H4: {zz_h4} · текущее {side} — локальный уклон внутри боковика, не направленный откат"
                  if nondirectional_regime else
                  f"• ZigZag H4: {zz_h4} · текущее {side} является откатом"))))
    lines = [
        "━━━━━━━━━━━━━━━━━━", title, "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {master['symbol']}", f"Направление: {side} {icon}",
        f"Режим: {display_mode}",
        f"💪 Качество: {master['quality']}/100",
        f"📈 Уверенность модели: {master['confidence']}/100", "",
        *([f"Статус Навигатора: {navigator_status}", ""] if navigator_status else []),
        f"Источники модулей: {' · '.join(source_names)}",
        "Подтверждено:",
        f"• D1/H4/H1: {master['senior_n']} из 3",
        f"• H1/M15/M5: {master['junior_n']} из 3",
        zz_line,
        strength_line,
        strength_dynamic_line,
        character_line,
    ]
    if master.get("liquidity_context"):
        lines.append(f"• {master['liquidity_context']}")
    if master.get("structure_context"):
        lines.append(f"• {master['structure_context']}")
    try:
        ds_ctx = demand_supply_context.analyze_symbol(master.get("symbol", ""), master.get("by_tf") or {}, direction)
        if ds_ctx and ds_ctx.available:
            lines.append(f"• {demand_supply_context.describe(ds_ctx)}")
    except Exception:
        log.exception("DEMAND_SUPPLY_NAVIGATOR_SKIPPED symbol=%s", master.get("symbol", ""))
    try:
        pe_ctx = precision_entry.analyze(master.get("symbol", ""), side, master.get("by_tf") or {}, sources)
        if pe_ctx.available:
            pe_line = f"• {precision_entry.describe(pe_ctx)}"
            beyond = _ote_beyond_source_level(pe_ctx, side, sources)
            if beyond:
                # Stage46: an OTE retrace that lies past the card's own
                # invalidation/key level is not an entry for THIS signal.
                pe_line += (f" · ⚠️ зона за уровнем {beyond[0]} сигнала "
                            f"({movement_progress._price(master.get('symbol', ''), beyond[1])}) — "
                            "для этой карточки не вход")
            lines.append(pe_line)
    except Exception:
        log.exception("PRECISION_ENTRY_NAVIGATOR_SKIPPED symbol=%s", master.get("symbol", ""))
    try:
        mmm_ctx = market_maker_model.analyze(master.get("symbol", ""), side, master.get("by_tf") or {}, sources, precision_ctx=locals().get("pe_ctx"))
        if mmm_ctx.available and mmm_ctx.stage_no >= 2:
            lines.append(f"• {market_maker_model.describe(mmm_ctx)}")
    except Exception:
        log.exception("MMM_NAVIGATOR_SKIPPED symbol=%s", master.get("symbol", ""))
    if master.get("po3_fvg_confirmed") and master.get("po3_fvg_context"):
        lines.append(f"• {master['po3_fvg_context']}")
    elif master.get("htf_irl"):
        lines.append(f"• {master['htf_irl']}")
    if master.get("imd"):
        lines.append(f"• {master['imd']}")
    if master.get("idm"):
        lines.append(f"• {master['idm']}")
    if master.get("pdh_pdl"):
        lines.append(f"• {master['pdh_pdl']}")
    # Keep the aggregate H1 Direction state separate from an H1 pattern event.
    # A closed bullish/bearish pattern is evidence for the source event, but it
    # must not silently rewrite the broader H1 direction model.
    if source_accepted and h1_bias == -direction:
        lines.append(f"• H1: коррекция против маршрута {side} · H1 Direction")
    elif source_accepted and h1_bias == 0:
        lines.append("• H1 Direction: NEUTRAL · общее направление H1 ещё не подтверждено")
    if source_accepted and "Patterns" in source_names:
        lines.append(f"• H1 Pattern: {side} · закрытый паттерн подтверждает раннее событие, но не заменяет H1 Direction")
    lines.extend(f"• {item}" for item in evidence)
    if echo:
        horizons = echo.get("horizons") or {}
        forecast = " · ".join(f"{h}ч {horizons.get(str(h), 0)}%" for h in (1, 2, 4, 8))
        lines.append(f"• 🔭 Echo: {echo['side']} {echo['confidence']}% · {forecast} · аналогов {echo['sample']}")
    if next_pivot:
        lines.append(f"• 🎯 Следующий pivot: {next_pivot_projection.compact_line(next_pivot)}")
        if route.get("pivot_inside"):
            lines.append("• 📍 Цена уже находится внутри ожидаемой Pivot-зоны; потенциал текущего движения ограничен")
    horizon = _time_horizon(master["symbol"], side, master.get("by_tf") or {}, route, master)
    macro_lines = _macro_horizon_lines(side, master.get("by_tf") or {}, master.get("symbol") or "")
    lines.extend(["", *_time_horizon_lines(horizon), *macro_lines])
    # Stage46b: one plain sentence that reconciles the different «trend» words
    # (older-TF move, current H4 wave, this signal) before the detail lines.
    summary = _picture_line(side, macro_lines, zz_h4, display_mode)
    if summary:
        at = next((i for i, l in enumerate(lines) if l.startswith("Режим:")), None)
        if at is not None:
            lines.insert(at + 1, summary)
    targets = route.get("targets") or [{"price": route["target"], "tf": route["target_tf"]}]
    final_fact = ("Факт: подтверждённое событие исходного модуля принято Навигатором; таймфреймы, сила валют и ZigZag показаны как контекст сопровождения, а не как повторный запрет."
                  if source_accepted else
                  ("Факт: завершённый AMD, закрытые M15/M5, сила валют и структурная цель подтверждают раннее локальное движение."
                  if local_early else
                  ("Факт: исходный модуль принят; младшие TF подтверждают лишь "
                   f"{int(master.get('junior_n') or 0)}/3; сила валют и маршрут учтены, "
                   "но это НЕ большинство младших TF. Старший контекст, ZigZag и DXY показаны отдельно."
                   if int(master.get("junior_n") or 0) < 2 else
                   "Факт: исходный модуль, большинство H1/M15/M5, сила валют и структурная цель подтверждены; старший контекст, ZigZag и DXY учтены в режиме и качестве.")))
    lines.extend([
        "", f"Начало маршрута H1: {movement_progress._price(master['symbol'], route['anchor'])}",
        f"Текущая цена: {movement_progress._price(master['symbol'], route['current'])}",
        "", "🎯 Цели маршрута:",
    ])
    # During an early impulse the nearest target is actionable, while deeper
    # HTF targets remain conditional until LTF continuation is confirmed.
    early_impulse = (display_mode == "РАННЯЯ СТАДИЯ ИМПУЛЬСА"
                     and int(master.get("junior_n") or 0) < 2)
    for index, item in enumerate(targets, 1):
        state = " · АКТИВНАЯ ЦЕЛЬ" if early_impulse and index == 1 else (
            " · УСЛОВНАЯ · после подтверждения импульса" if early_impulse and index > 1 else "")
        lines.append(
            f"• TR{index} ({item['tf']}): {movement_progress._price(master['symbol'], item['price'])} "
            f"· на {item.get('route_pct', 100)}% общего маршрута{state}"
        )
    lines.extend([
        f"Общий маршрут до {route.get('final_target_name', 'TR1')} пройден: {route['progress']}%",
        f"Путь от старта до TR1 пройден: {route.get('tr1_progress', route['progress'])}%",
        f"Осталось до TR1: {route['remaining']}%",
        *_rr_card_lines(master.get("symbol", ""), side, route, targets, sources), "",
        f"Оценка: {assessment}",
        final_fact,
        "Цели Навигатора рассчитаны отдельно от целей исходного модуля (в том числе Killer); TR1 этих двух карточек может различаться.",
        "Процент показывает долю пути до последней цели этого сигнала. Цена берётся из геометрии модуля и его таймфрейма, а не из общей сетки. Это не гарантия движения.",
        "", "━━━━━━━━━━━━━━━━━━",
    ])
    return "\n".join(lines)




def _risk_reward(symbol: str, side: str, entry: float, tr1: float, sources) -> dict | None:
    """Stage46b: distance to the source invalidation vs distance to Navigator TR1.

    The invalidation is the SAME level the lifecycle cancels at
    (_source_invalidation: zone far edge / key level). None when unknown."""
    try:
        inval = float(_source_invalidation(list(sources or []), side) or 0.0)
        entry, tr1 = float(entry), float(tr1)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (inval > 0 and entry > 0 and tr1 > 0):
        return None
    direction = 1 if side == "LONG" else -1
    risk = (entry - inval) * direction
    reward = (tr1 - entry) * direction
    pip = 0.01 if "JPY" in (symbol or "") else 0.0001
    return {"invalidation": inval, "risk": risk, "reward": reward,
            "risk_pips": risk / pip, "reward_pips": reward / pip,
            "rr": (reward / risk) if risk > 0 else 0.0, "beyond": risk <= 0}


def _rr_gate_mode(source_text: str) -> str:
    """enforce / observe / off for this source (config FINAL_RR_GATE_*)."""
    mode = str(getattr(cfg, "FINAL_RR_GATE_MODE", "enforce") or "off").lower()
    if mode not in ("enforce", "observe", "off"):
        return "off"
    enforced = tuple(getattr(cfg, "FINAL_RR_ENFORCE_SOURCES", ("ПАТТЕРН ПОДТВЕРЖДЁН",)))
    if mode == "enforce" and enforced and not any(tag in (source_text or "") for tag in enforced):
        return "observe"
    return mode


def _rr_card_lines(symbol: str, side: str, route: dict, targets: list, sources) -> list[str]:
    try:
        rr = _risk_reward(symbol, side, route.get("current"), targets[0]["price"], sources)
    except (KeyError, IndexError, TypeError):
        rr = None
    if not rr:
        return []
    px = movement_progress._price(symbol, rr["invalidation"])
    if rr["beyond"]:
        return [f"⚖️ Цена уже за уровнем отмены {px} — вход не актуален"]
    mark = "" if rr["rr"] >= float(getattr(cfg, "FINAL_MIN_RR_TR1", 1.0)) else " ⚠️ цель ближе отмены"
    return [f"⚖️ До отмены {px}: {rr['risk_pips']:.1f} п. · до TR1: {rr['reward_pips']:.1f} п. · "
            f"RR {rr['rr']:.2f}{mark}"]

def validate_final_trade_route(source_text: str, market: dict, companion) -> dict:
    """Mandatory last-mile execution check on the EXACT Navigator card.

    Earlier context and significance gates may use another target ladder. Never
    let a pattern or an already-active same-side route bypass this check. Only
    closed H1 candles are used to establish the present price; no live quotes.
    """
    def verdict(eligible, reason, **extra):
        return {"eligible": eligible, "reason": reason, **extra}

    pair, side = _pair(source_text), _side(source_text)
    if not pair or side not in ("LONG", "SHORT"):
        return verdict(False, "invalid_source_identity")
    if not companion or not isinstance(companion, tuple) or not companion[0]:
        return verdict(False, "no_final_navigator_route")
    card = companion[0]
    if _pair(card) != pair or _side(card) != side:
        return verdict(False, "navigator_identity_mismatch")
    try:
        route = _scenario_from_card(card)
        targets = route.get("targets") or []
        if not targets:
            return verdict(False, "final_tr1_missing")
        prices = [float(item["price"]) for item in targets]
        anchor = float(route.get("anchor") or 0)
        h1 = movement_progress._bars((market.get(pair) or {}), "H1")
        if not h1:
            return verdict(False, "final_h1_missing")
        current = float(h1[-1].close)
    except (ValueError, TypeError, OverflowError, KeyError, IndexError, AttributeError):
        return verdict(False, "invalid_final_route")
    if (not math.isfinite(current) or current <= 0 or not math.isfinite(anchor)
            or anchor <= 0 or not all(math.isfinite(price) and price > 0 for price in prices)):
        return verdict(False, "invalid_final_route")
    direction = 1 if side == "LONG" else -1
    # Check each actual published TR, not the source module's older target.
    epsilon = max(current * 1e-8, 1e-9)
    if (prices[0] - current) * direction <= epsilon:
        return verdict(False, "final_tr1_already_passed", h1_close_price=current, tr1=prices[0])
    if any((prices[i] - prices[i-1]) * direction <= epsilon for i in range(1, len(prices))):
        return verdict(False, "final_targets_not_forward", h1_close_price=current, tr1=prices[0])
    span = (prices[0] - anchor) * direction
    if span <= epsilon:
        return verdict(False, "invalid_final_entry_anchor", h1_close_price=current, tr1=prices[0])
    progress = max(0.0, min(100.0, 100.0 * (current - anchor) * direction / span))
    # The card may have been constructed from an active route's event price.
    # Never let its printed progress (which can be newer than the source card)
    # contradict the observed H1-close entry geometry.
    printed = _float_line(card, "Путь от старта до TR1 пройден")
    effective = max(progress, printed)
    # Human-readable Navigator modes include translated pullback variants.
    pullback = (route.get("mode") == "PULLBACK" or
                "ОТКАТ" in _line(card, "Режим").upper())
    limit = float(getattr(cfg, "CONTEXT_PULLBACK_MAX_PROGRESS_PCT", 25) if pullback else
                  getattr(cfg, "SIGNAL_INITIAL_MAX_PROGRESS_PCT", 35))
    evidence = {"h1_close_price": current, "tr1": prices[0],
                "progress_pct": round(effective, 2), "max_progress_pct": limit,
                "final_route_targets": [round(v, 8) for v in prices],
                "h1_open_dt": str(h1[-1].dt)}
    if effective > limit:
        return verdict(False, "final_tr1_progress_late", **evidence)
    # Stage46b: a target closer than the invalidation is not a trade.
    rr_mode = _rr_gate_mode(source_text)
    if rr_mode != "off":
        rr = _risk_reward(pair, side, current, prices[0], [source_text])
        if rr:
            evidence.update({"rr_tr1": round(rr["rr"], 3), "invalidation": rr["invalidation"],
                             "risk_pips": round(rr["risk_pips"], 1), "reward_pips": round(rr["reward_pips"], 1)})
            minimum = float(getattr(cfg, "FINAL_MIN_RR_TR1", 1.0))
            reason = ("final_beyond_invalidation" if rr["beyond"] else
                      ("final_rr_too_low" if rr["rr"] < minimum else ""))
            if not reason and getattr(cfg, "STAGE109_PATTERN_MIN_STOP", True) and "ПАТТЕРН ПОДТВЕРЖДЁН" in source_text:
                # Stage109: карточка ждала следующую H1 и цена подошла к уровню отмены
                # вплотную — огромный RR при стопе меньше шума не сделка.
                import patterns as _patterns
                floor = _patterns.min_stop_distance(pair, market.get(pair) or {})
                if rr["risk"] < 0.8 * floor:
                    reason = "final_stop_too_close"
            if reason:
                log.info("FINAL_RR_%s pair=%s side=%s rr=%.2f risk=%.1f reward=%.1f mode=%s",
                         "BLOCK" if rr_mode == "enforce" else "OBSERVE", pair, side, rr["rr"],
                         rr["risk_pips"], rr["reward_pips"], rr_mode)
                if rr_mode == "enforce":
                    return verdict(False, reason, **evidence)
    # Two source events for the same still-active route are one trading idea,
    # not two fresh Telegram entries. Lifecycle updates remain independent.
    active = (_load().get("active") or {}).get(pair) or {}
    if active.get("status") == "ACTIVE" and active.get("side") == side:
        try:
            previous_targets = active.get("targets") or []
            old_tr1 = float(previous_targets[0]["price"])
            # Price quantization in cards can be 5 decimals for Forex, 3 for JPY.
            same_target = abs(old_tr1 - prices[0]) <= (0.000015 if "JPY" not in pair else 0.0015)
        except (TypeError, KeyError, ValueError, IndexError, OverflowError):
            same_target = False
        if same_target:
            return verdict(False, "existing_active_route_duplicate", **evidence)
    return verdict(True, "final_route_executable", **evidence)


def build_confirmed(master_results: list[dict], market: dict, strength: dict, alerts: list[str]) -> list[tuple[str, list[str]]]:
    """Не публикует сигнал, пока маршрут и Master Direction не совпали."""
    output = []
    active = (_load().get("active") or {})
    for result in master_results:
        symbol, side = result["symbol"], result["side"]
        sources = matching_sources(symbol, side, alerts)
        if not sources:
            continue
        pair_market = market.get(symbol) or {}
        route = (movement_progress.analyze_for_side(symbol, pair_market, strength, side)
                 if result.get("local_early") else
                 movement_progress.analyze_progress(symbol, pair_market, strength))
        # If H1 still lags, use a route explicitly constrained to the already
        # confirmed Master Direction.  Its M15 structure must still agree.
        if not result.get("local_early") and (not route or route.get("side") != side):
            route = movement_progress.analyze_for_side(symbol, pair_market, strength, side)
        if not route or route.get("side") != side:
            continue
        pivot = _safe_next_pivot(symbol, pair_market)
        route = _scale_route(_route_with_next_pivot(route, pivot, pair_market))
        max_initial = int(getattr(cfg, "SIGNAL_INITIAL_MAX_PROGRESS_PCT", 35))
        # Новый вход оценивается относительно ближайшей цели, а не далёкой
        # TR3: нельзя выдавать сигнал, когда почти вся TR1 уже пройдена.
        if route.get("tr1_progress", route.get("progress", 100)) > max_initial:
            continue
        if pivot:
            result = dict(result)
            result["next_pivot"] = pivot
        previous = active.get(symbol) or {}
        side_changed = bool(previous and previous.get("side") != side)
        # A side change is not automatically a confirmed reversal. CHoCH is an
        # early shift; Navigator promotes it only after the lifecycle reaches
        # a CLOSED BOS in the new direction.
        reversal = bool(side_changed and result.get("reversal_confirmed"))
        if side_changed and not reversal:
            result = dict(result)
            result["pending_reversal"] = True
        result = dict(result)
        result["by_tf"] = pair_market
        result["market"] = market
        output.append((format_confirmed(result, route, sources, reversal=reversal), sources))
    return output


def _utc(raw) -> datetime | None:
    """Provider bar time (UTC, naive or ISO) as aware UTC; None if unknown."""
    try:
        dt = datetime.fromisoformat(str(raw or "").strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _entry_after(start_h1: str, sources=()) -> str:
    """Stage63: first moment AFTER the signal, as a provider-style UTC string.

    ``start_h1`` is the OPEN of the H1 that was already closed when the card
    was built, so every M5 inside it and that H1 itself are pre-signal. An
    M15/M5 source can be later still: its own verified close wins.
    """
    opened = _utc(start_h1)
    if opened is None:
        return ""
    moment = opened + timedelta(hours=1)
    for text in sources or []:
        try:
            event = signal_contract.event_close_utc(text, signal_contract.infer_source_header(text))
        except Exception:
            event = None
        if event is not None and event > moment and event - moment <= timedelta(hours=2):
            moment = event
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _after_entry(bar, entry_after: str, minutes: int = 0) -> bool:
    """Bar belongs to the trade: it opens at/after entry (minutes=0) or, with
    ``minutes`` = bar length, at least closes after it."""
    if not entry_after:
        return True
    opened, boundary = _utc(getattr(bar, "dt", "")), _utc(entry_after)
    if opened is None or boundary is None:
        return True
    return opened + timedelta(minutes=minutes) > boundary if minutes else opened >= boundary


def register_card(text: str, sources: list[str], h1_dt: str = "") -> None:
    """Связывает итоговую карточку с кандидатами до фактической доставки."""
    state = _load()
    candidates = state.get("candidates") or {}
    source_hashes = {hashlib.sha256(item.encode()).hexdigest()[:20] for item in sources}
    digest = hashlib.sha256((text or "").encode()).hexdigest()[:20]
    scenario = _scenario_from_card(text)
    scenario["invalidation"] = _source_invalidation(sources, scenario.get("side", ""))
    scenario["start_h1"] = h1_dt
    scenario["last_h1"] = h1_dt
    if getattr(cfg, "STAGE63_NAV_POST_ENTRY_BARS", True):
        scenario["entry_after"] = _entry_after(h1_dt, sources)
    state.setdefault("pending_cards", {})[digest] = {
        "candidate_ids": [key for key in candidates if key in source_hashes],
        "saved_at": time.time(), "scenario": scenario,
    }
    _save(state)


def mark_delivered(text: str) -> bool:
    """Удаляет кандидатов только после успешной отправки итоговой карточки."""
    state = _load()
    digest = hashlib.sha256((text or "").encode()).hexdigest()[:20]
    card = (state.get("pending_cards") or {}).pop(digest, None)
    if not card:
        return False
    candidates = state.get("candidates") or {}
    for key in card.get("candidate_ids") or []:
        candidates.pop(key, None)
    state["candidates"] = candidates
    scenario = card.get("scenario") or {}
    if scenario.get("symbol"):
        symbol = scenario["symbol"]
        old = (state.get("active") or {}).get(symbol)
        if old and old.get("side") != scenario.get("side"):
            old["status"] = "REPLACED"
            old["resolved_at"] = time.time()
            state.setdefault("history", []).append(old)
        same_route = bool(
            old and old.get("side") == scenario.get("side") and old.get("status") == "ACTIVE"
            and _route_geometrically_compatible(old, float(scenario.get("anchor") or 0))
        )
        if (old and old.get("side") == scenario.get("side") and old.get("status") == "ACTIVE"
                and not same_route):
            # Same direction does not automatically mean the same trade.  A
            # fresh source behind/outside the old route gets its own anchor and
            # targets instead of inheriting stale H4/D1 geometry.
            old["status"] = "SUPERSEDED"
            old["resolved_at"] = time.time()
            state.setdefault("history", []).append(old)
        if same_route:
            # Повторный модуль подтверждает уже существующий маршрут. Не
            # сбрасываем anchor, цели и достигнутые TR новой поздней ценой.
            old_sources = [part.strip() for part in str(old.get("sources") or "").split("·") if part.strip()]
            new_sources = [part.strip() for part in str(scenario.get("sources") or "").split("·") if part.strip()]
            old["sources"] = " · ".join(dict.fromkeys(old_sources + new_sources))
            old["last_h1"] = max(str(old.get("last_h1") or ""), str(scenario.get("last_h1") or ""))
            old["last_progress"] = max(int(old.get("last_progress") or 0),
                                       int(scenario.get("last_progress") or 0))
            old["max_progress"] = max(int(old.get("max_progress") or 0),
                                      int(scenario.get("max_progress") or 0),
                                      int(old.get("last_progress") or 0))
            if not old.get("invalidation") and scenario.get("invalidation"):
                old["invalidation"] = scenario["invalidation"]
            old["updated_at"] = time.time()
        else:
            state.setdefault("active", {})[symbol] = scenario
        state["history"] = (state.get("history") or [])[-300:]
    _save(state)
    return True


def _line(text: str, label: str) -> str:
    # Строки исходных модулей часто начинаются с одного эмодзи: например,
    # «💵 Цена закрытия». Он не должен мешать извлечению фактической цены.
    match = re.search(rf"^[^\w\n]*{re.escape(label)}:\s*(.+)$", text or "", re.M | re.I)
    return match.group(1).strip() if match else ""


def _float_line(text: str, label: str) -> float:
    raw = _line(text, label)
    match = re.search(r"-?\d+(?:\.\d+)?", raw)
    return float(match.group(0)) if match else 0.0


def _source_invalidation(sources: list[str], side: str) -> float:
    """Извлекает реальную границу поломки идеи, а не цену входа."""
    levels = []
    if getattr(cfg, "STAGE63_NAV_SHARED_INVALIDATION", True):
        # Stage63: module's own stop first (the level its card tells the user),
        # then the far edge of its protective zone, then «Ключевой уровень».
        # Old parser ignored every «Отмена…» line and did not recognise
        # «Зона Order Block / Breaker Block / BPR», so SMC, ATS, CRT, Silver
        # Bullet, OB, Breaker and BPR routes had no cancel level and no RR line.
        for source in sources or []:
            explicit = signal_contract.card_invalidation(source)
            if explicit:
                levels.append(explicit)
                continue
            zone = signal_contract.card_protective_zone(source)
            if zone:
                levels.append(zone[0] if side == "LONG" else zone[1])
                continue
            value = _float_line(source, "Ключевой уровень")
            if value:
                levels.append(value)
        if not levels:
            return 0.0
        return max(levels) if side == "LONG" else min(levels)
    for source in sources or []:
        zone = re.search(r"^.*Зона(?: FVG| импульса)?:\s*([0-9.]+)[–-]([0-9.]+)", source, re.M)
        if zone:
            low, high = sorted((float(zone.group(1)), float(zone.group(2))))
            levels.append(low if side == "LONG" else high)
            continue
        value = _float_line(source, "Ключевой уровень")
        if value:
            levels.append(value)
    if not levels:
        return 0.0
    # Самая близкая подтверждённая граница защищает действующий маршрут.
    return max(levels) if side == "LONG" else min(levels)


def _route_progress_from_card(text: str) -> int:
    match = re.search(r"^Пройдено общего пути до TR[123]:\s*(\d+)%", text or "", re.M)
    if match:
        return int(match.group(1))
    if getattr(cfg, "STAGE63_NAV_CARD_FIELDS", True):
        # Stage63: format_confirmed prints «Общий маршрут до TR3 пройден: N%»;
        # the old pattern never matched it, so a new route started at 0%.
        match = re.search(r"^Общий маршрут до TR[123] пройден:\s*(\d+)%", text or "", re.M)
        if match:
            return int(match.group(1))
    return int(_float_line(text, "Пройдено расчётного пути"))


def _scenario_from_card(text: str) -> dict:
    symbol, side = _pair(text), _side(text)
    mode_text = _line(text, "Режим")
    mode = {
        "ОСНОВНОЙ ИМПУЛЬС": "IMPULSE",
        "ЛОКАЛЬНОЕ ДВИЖЕНИЕ": "LOCAL",
        "ПОДТВЕРЖДЁННЫЙ ОТКАТ": "PULLBACK",
        "ЛОКАЛЬНАЯ РЕАКЦИЯ": "LOCAL",
    }.get(mode_text, "LOCAL")
    if getattr(cfg, "STAGE63_NAV_CARD_FIELDS", True):
        # Stage63: the card prints decorated modes («ПОДТВЕРЖДЁННЫЙ ОТКАТ ПРОТИВ
        # HTF», «… ПРОТИВ ОСНОВНОГО SHORT»); an exact lookup stored them as
        # LOCAL and a merged route lost its 25% pullback limit.
        upper = mode_text.upper()
        if "ОТКАТ" in upper:
            mode = "PULLBACK"
        elif upper.startswith("ОСНОВНОЙ ИМПУЛЬС"):
            mode = "IMPULSE"
    target_matches = re.findall(r"^•\s*TR([123])\s*\(([^)]+)\):\s*([0-9.]+)", text or "", re.M)
    targets = [{"name": f"TR{number}", "tf": tf, "price": float(price)}
               for number, tf, price in target_matches]
    # Совместимость с одной целью из предыдущей версии.
    if not targets:
        old = re.search(r"^Ближайшая структурная цель\s+(H4|D1):\s*([0-9.]+)", text or "", re.M)
        if old:
            targets = [{"name": "TR1", "tf": old.group(1), "price": float(old.group(2))}]
    sources = _line(text, "Источники модулей")
    return {
        "key": f"{symbol}|{side}|{_line(text, 'Начало маршрута H1')}",
        "symbol": symbol, "side": side,
        "anchor": _float_line(text, "Начало маршрута H1"),
        "invalidation": _float_line(text, "Уровень отмены"),
        "target": targets[0]["price"] if targets else 0.0,
        "target_tf": targets[0]["tf"] if targets else "", "targets": targets,
        "mode": mode,
        "sources": sources, "start_h1": "", "last_h1": "",
        "last_target_dt": "",
        "last_progress": _route_progress_from_card(text),
        "max_progress": _route_progress_from_card(text),
        "reached_count": 0, "near_for": 0,
        "near_sent": False, "status": "ACTIVE", "created_at": time.time(),
    }


def _lifecycle_message(item: dict, action: str, current: float, progress: int,
                       reached_names: list[str] | None = None,
                       next_target: dict | None = None, problems: list[str] | None = None) -> str:
    side, symbol = item["side"], item["symbol"]
    icon = "🟢" if side == "LONG" else "🔴"
    source = item.get("sources") or "подтверждённые модули"
    reached_names, problems = reached_names or [], problems or []
    current_target = next_target or ((item.get("targets") or [{}])[-1])
    if action == "NEAR":
        title = f"⚠️ ПРИБЛИЖЕНИЕ К {current_target.get('name', 'ЦЕЛИ')}"
        fact = "Цель ещё не достигнута; риск остановки или коррекции постепенно повышается."
    elif action == "TARGET_CLEAR":
        passed_word = "ПРОЙДЕН" if len(reached_names) == 1 else "ПРОЙДЕНЫ"
        title = f"✅ {' И '.join(reached_names)} {passed_word}"
        fact = (f"Текущие фильтры не мешают продолжению {side}. "
                f"Маршрут остаётся активным к {next_target['name']}.")
    elif action == "TARGET_RISK":
        passed_word = "ПРОЙДЕН" if len(reached_names) == 1 else "ПРОЙДЕНЫ"
        title = f"⚠️ {' И '.join(reached_names)} {passed_word} — ПРОДОЛЖЕНИЕ ОСЛАБЛЕНО"
        fact = (f"{' и '.join(reached_names)} был достигнут по внутрисвечному экстремуму; "
                f"текущая цена могла уже вернуться за пройденный уровень. "
                f"До {next_target['name']} путь пока не подтверждён полностью. "
                f"Причина: {'; '.join(problems)}.")
    elif action == "COMPLETE":
        title = "🏆 МАРШРУТ ПОЛНОСТЬЮ ОТРАБОТАН"
        fact = (f"Достигнута последняя доступная структурная цель {reached_names[-1]}. "
                "Это завершение прежнего пути, а не автоматический сигнал разворота.")
    elif action == "M15_PULLBACK_RISK":
        title = f"⚠️ РАННИЙ M15-КОНТРОЛЬ — {side} ПОД ДАВЛЕНИЕМ"
        bars = int(item.get("m15_counter_bars") or 0)
        move_atr = float(item.get("m15_counter_atr") or 0)
        risk_bits = []
        if item.get("m15_entry_cross"):
            risk_bits.append("цена вернулась через исходный Entry")
        if item.get("m15_invalidation_risk"):
            risk_bits.append("цена приблизилась к защитному уровню")
        risk_text = (" Риск: " + "; ".join(risk_bits) + ".") if risk_bits else ""
        fact = (
            f"После подтверждённого {item.get('post_signal_source') or 'сигнала'} закрылись {bars} M15-свечи подряд против {side}; "
            f"совокупное встречное движение около {move_atr:.2f} ATR.{risk_text} "
            "Это раннее предупреждение, а не отмена сигнала. Отмена по-прежнему требует "
            "нарушения защитной границы на закрытии H1 либо согласованного разворота H1+M15."
        )
    elif action == "PULLBACK_HOLD":
        title = f"↩️ ОТКАТ ВНУТРИ {side} — СДЕЛКУ НЕ СНИМАЕМ"
        depth = item.get("pullback_depth") or "КОРРЕКЦИЯ"
        bars = int(item.get("pullback_bars") or 0)
        retrace = int(item.get("pullback_retrace") or 0)
        pb_atr = float(item.get("pullback_atr") or 0)
        zone = item.get("pullback_zone") or []
        max_h1 = int(getattr(cfg, "NAVIGATOR_TIME_PULLBACK_MAX_H1", 4))
        left = max(1, max_h1 - bars)
        zone_text = (f" Вероятная зона: {movement_progress._price(symbol, float(zone[0]))}–"
                     f"{movement_progress._price(symbol, float(zone[1]))}." if len(zone) == 2 else "")
        risk_bits = []
        if item.get("pullback_entry_risk"):
            risk_bits.append("высокий риск возврата через исходный Entry")
        if item.get("pullback_stop_risk"):
            risk_bits.append("зона отката затрагивает защитный уровень")
        if item.get("pullback_reversal_threat"):
            risk_bits.append("глубокое встречное движение + структурный конфликт: угроза разворота повышена")
        risk_text = (" Риск: " + "; ".join(risk_bits) + ".") if risk_bits else ""
        depth_change = item.get("pullback_depth_change") or ""
        memory_text = (f" Предыдущий завершённый откат → текущий: {depth_change}; это наблюдаемая последовательность, не прогноз следующего отката." if depth_change else "")
        fact = (
            f"По уже присланному {side} идёт откат {depth}: примерно {bars} H1-свечей, "
            f"глубина {retrace}% последнего импульса / {pb_atr:.2f} ATR.{zone_text}{risk_text}{memory_text} "
            f"По времени ориентир ещё около {left}–{max_h1} часов. "
            f"Пока подтверждённой отмены нет, исходный маршрут остаётся активным."
        )
    elif action == "PULLBACK_DONE":
        title = f"✅ ОТКАТ СНЯТ — {side} ПРОДОЛЖАЕТСЯ"
        fact = (
            f"Коррекция внутри {side} закончилась по закрытой часовой свече. "
            "Исходный сигнал жив, новый противоположный вход не открываем."
        )
    else:
        title = "❌ СЦЕНАРИЙ ОТМЕНЁН"
        boundary = float(item.get("invalidation") or 0)
        if boundary:
            fact = (f"Закрытая H1-свеча нарушила уровень отмены "
                    f"{movement_progress._price(symbol, boundary)} либо H1 и M15 подтвердили противоположное направление.")
        else:
            fact = "H1 и M15 подтвердили противоположное направление; обычный ретест цены входа не считается отменой."
    lines = [
        "━━━━━━━━━━━━━━━━━━", title, "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {symbol}", f"Исходное направление: {side} {icon}",
        f"Источники модулей: {source}",
        f"Текущая цена: {movement_progress._price(symbol, current)}",
    ]
    if action == "CANCEL" and item.get("invalidation"):
        lines.append(f"Уровень отмены: {movement_progress._price(symbol, float(item['invalidation']))}")
    lines.extend([
        f"Текущая цель: {current_target.get('name', 'TR')} ({current_target.get('tf', '')}) "
        f"{movement_progress._price(symbol, float(current_target.get('price') or item.get('target') or 0))}",
        f"Пройдено расчётного пути: {progress}%", "", f"Факт: {fact}", "", "━━━━━━━━━━━━━━━━━━",
    ])
    return "\n".join(lines)


def _opposite_confirmed(side: str, by_tf: dict) -> bool:
    wanted = -1 if side == "LONG" else 1
    values = []
    for tf, mins in (("H1", 60), ("M15", 15)):
        bars = movement_progress.closed_candles(by_tf.get(tf) or [], mins)
        view = analyze_tf(tf, tf, bars) if len(bars) >= 20 else None
        values.append(view.bias if view else 0)
    return values == [wanted, wanted]


def _post_signal_m15_pullback_risk(item: dict, by_tf: dict) -> dict | None:
    """Общий ранний M15-контроль подтверждённого маршрута без реакции на одну свечу.

    Применяется к Liquidity Sweep и Accumulation/Distribution (выходу из фазы).
    Это только предупреждение об устойчивом встречном откате; отмена маршрута
    остаётся за H1 invalidation либо согласованным разворотом H1+M15.
    """
    sources = str(item.get("sources") or "")
    watched = ("Liquidity Sweep", "Accumulation/Distribution")
    if not any(name in sources for name in watched):
        return None
    bars = movement_progress.closed_candles(by_tf.get("M15") or [], 15)
    if len(bars) < 20:
        return None
    last = bars[-1]
    if str(last.dt) == str(item.get("last_m15_check") or ""):
        return None
    direction = 1 if item.get("side") == "LONG" else -1
    needed = int(getattr(cfg, "LIQUIDITY_POST_SIGNAL_M15_COUNTER_BARS", 3))
    tail = bars[-needed:]
    if len(tail) < needed:
        return None
    if getattr(cfg, "STAGE63_NAV_POST_ENTRY_BARS", True):
        # Stage63: «после подтверждённого сигнала» — pre-entry M15 bars of the
        # signal hour are not a reaction to the signal.
        boundary = item.get("entry_after") or _entry_after(item.get("start_h1") or "")
        if boundary and not _after_entry(tail[0], boundary):
            return None
    opposite = all(((b.close < b.open) if direction > 0 else (b.close > b.open)) for b in tail)
    if not opposite:
        item["last_m15_check"] = str(last.dt)
        return None
    av = movement_progress.atr(bars, 14)
    if av <= 0:
        return None
    # Net movement from the first counter candle open to latest close; wicks alone do not trigger it.
    counter = max(0.0, ((tail[0].open - last.close) if direction > 0 else (last.close - tail[0].open)))
    move_atr = counter / av
    minimum = float(getattr(cfg, "LIQUIDITY_POST_SIGNAL_M15_MIN_ATR", 0.35))
    if move_atr < minimum:
        item["last_m15_check"] = str(last.dt)
        return None
    anchor = float(item.get("anchor") or 0)
    invalidation = float(item.get("invalidation") or 0)
    entry_cross = bool(anchor and ((last.close < anchor) if direction > 0 else (last.close > anchor)))
    invalidation_risk = False
    if invalidation:
        distance = ((last.close - invalidation) if direction > 0 else (invalidation - last.close))
        invalidation_risk = distance <= av * float(getattr(cfg, "LIQUIDITY_POST_SIGNAL_M15_STOP_NEAR_ATR", 0.25))
    return {"dt": str(last.dt), "bars": needed, "move_atr": move_atr,
            "entry_cross": entry_cross, "invalidation_risk": invalidation_risk}


def _continuation_check(item: dict, by_tf: dict, strength: dict[str, float]) -> list[str]:
    wanted = 1 if item["side"] == "LONG" else -1
    problems = []
    for tf, mins in (("H4", 240), ("H1", 60), ("M15", 15)):
        bars = movement_progress.closed_candles(by_tf.get(tf) or [], mins)
        view = analyze_tf(tf, tf, bars) if len(bars) >= 20 else None
        bias = view.bias if view else 0
        if tf == "H4" and bias == -wanted:
            problems.append("H4 развернулся против маршрута")
        elif tf in ("H1", "M15") and bias != wanted:
            problems.append(f"{tf} больше не подтверждает {item['side']}")
    try:
        base, quote = item["symbol"].split("/")
        gap = float(strength.get(base, 0)) - float(strength.get(quote, 0))
    except (TypeError, ValueError):
        gap = 0.0
    minimum = float(getattr(cfg, "MOVEMENT_PROGRESS_MIN_STRENGTH_GAP", .03))
    if gap * wanted < minimum and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True):
        problems.append("сила валют не поддерживает продолжение")
    try:
        zz = zigzag_scanner.analyze_symbol(item["symbol"], by_tf)
        h4_zz = int((zz.get("zigzag_directions") or {}).get("H4", 0))
        if h4_zz and h4_zz != wanted:
            problems.append("ZigZag H4 против следующей цели")
    except Exception:
        # Недоступный снимок не объявляется препятствием без фактического конфликта.
        pass
    return problems


def process_lifecycle(market: dict, strength: dict[str, float] | None = None) -> list[str]:
    """Следит за целями по M5, а отмену подтверждает только по закрытым H1/M15."""
    state = _load()
    # Stage107: недоставленное сообщение строится заново на следующем скане,
    # старые записи только копились в файле состояния.
    pending = {} if getattr(cfg, "STAGE107_NAV_RETRY", True) else state.setdefault("pending_lifecycle", {})
    messages = []
    for symbol, item in (state.get("active") or {}).items():
        if item.get("status") != "ACTIVE":
            continue
        by_tf = market.get(symbol) or {}
        h1 = movement_progress.closed_candles(by_tf.get("H1") or [], 60)
        if not h1:
            continue
        h1_bar = h1[-1]
        new_h1 = h1_bar.dt != item.get("last_h1")
        m15_risk = (_post_signal_m15_pullback_risk(item, by_tf)
                    if getattr(cfg, "POST_SIGNAL_M15_CONTROL_ENABLED",
                               getattr(cfg, "LIQUIDITY_POST_SIGNAL_M15_CONTROL_ENABLED", True)) else None)

        # Цель является объективным касанием цены, поэтому ждать закрытия H1
        # нельзя: за один час цена способна пройти сразу TR1 и TR2. Берём все
        # уже закрытые M5 после последней доставленной стадии маршрута. Новая
        # H1 остаётся запасной проверкой, если M5 временно недоступен.
        m5 = movement_progress.closed_candles(by_tf.get("M5") or [], 5)
        checkpoint = item.get("last_target_dt") or item.get("last_h1") or item.get("start_h1") or ""
        target_bars = [bar for bar in m5 if not checkpoint or bar.dt > checkpoint]
        post_entry = getattr(cfg, "STAGE63_NAV_POST_ENTRY_BARS", True)
        # Stage63: routes stored before this stage have no entry_after; their
        # start_h1 is the closed signal H1, so the boundary is its close.
        entry_after = ((item.get("entry_after") or _entry_after(item.get("start_h1") or ""))
                       if post_entry else "")
        if entry_after:
            # M5 bars inside the signal H1 are BEFORE the card: their wicks
            # used to «reach» TR1 at the first scan after delivery.
            target_bars = [bar for bar in target_bars if _after_entry(bar, entry_after)]
        if new_h1 and (_after_entry(h1_bar, entry_after)
                       or (not m5 and _after_entry(h1_bar, entry_after, 60))):
            target_bars.append(h1_bar)
        if not target_bars and not new_h1 and not m15_risk:
            continue
        current_bar = target_bars[-1] if target_bars else h1_bar
        targets = item.get("targets") or [{"name": "TR1", "tf": item.get("target_tf"), "price": item.get("target")}]
        reached_before = int(item.get("reached_count") or 0)
        if reached_before >= len(targets):
            continue
        anchor = float(item.get("anchor") or 0)
        target = float(targets[-1].get("price") or 0)
        if not anchor or not target or anchor == target:
            continue
        direction = 1 if item["side"] == "LONG" else -1
        total = abs(target - anchor)
        close_progress = max(0, min(100, int(round(((current_bar.close-anchor) * direction) / total * 100))))
        if target_bars:
            favorable_price = (max(bar.high for bar in target_bars) if direction > 0
                               else min(bar.low for bar in target_bars))
        else:
            # Stage63: only an M15 warning or a pre-entry H1 is pending; no
            # post-entry bar to measure (max() of nothing used to raise and
            # abort the lifecycle loop for every pair).
            favorable_price = anchor
        excursion_progress = max(0, min(100, int(round(
            ((favorable_price-anchor) * direction) / total * 100))))
        progress = max(int(item.get("max_progress") or 0), close_progress, excursion_progress)
        item["max_progress"] = progress
        highest_reached = reached_before
        for index in range(reached_before, len(targets)):
            price = float(targets[index]["price"])
            touched = (any(bar.high >= price for bar in target_bars) if direction > 0
                       else any(bar.low <= price for bar in target_bars))
            if touched:
                highest_reached = index + 1
            else:
                break
        reached = highest_reached > reached_before
        if highest_reached:
            reached_price = float(targets[highest_reached-1]["price"])
            reached_progress = max(0, min(100, int(round(
                abs(reached_price-anchor) / total * 100))))
            progress = max(progress, reached_progress)
            item["max_progress"] = progress
        # Касание цели фиксируется быстро по M5, но отмена маршрута никогда не
        # принимается по внутрисвечному шуму — только по новой закрытой H1.
        invalidation = float(item.get("invalidation") or 0)
        invalid = bool(new_h1 and invalidation and
                       (h1_bar.close <= invalidation if direction > 0
                        else h1_bar.close >= invalidation))
        reached_names = [targets[index]["name"] for index in range(reached_before, highest_reached)]
        next_target = targets[highest_reached] if highest_reached < len(targets) else targets[-1]
        problems = []
        action = ""
        # M15/M5 are observation-only here. They may record early counter-pressure
        # for diagnostics, but they MUST NOT create/change the official lifecycle
        # state. Pullback/continuation/cancellation decisions remain H1-close based.
        if m15_risk and not reached and not invalid:
            sources_text = str(item.get("sources") or "")
            item["post_signal_source"] = ("Liquidity Sweep" if "Liquidity Sweep" in sources_text
                                          else "выхода из фазы" if "Accumulation/Distribution" in sources_text
                                          else "сигнала")
            item["m15_counter_bars"] = m15_risk["bars"]
            item["m15_counter_atr"] = round(float(m15_risk["move_atr"]), 2)
            item["m15_entry_cross"] = bool(m15_risk["entry_cross"])
            item["m15_invalidation_risk"] = bool(m15_risk["invalidation_risk"])
        if reached:
            if highest_reached >= len(targets):
                action = "COMPLETE"
            else:
                problems = _continuation_check(item, by_tf, strength or {})
                action = "TARGET_RISK" if problems else "TARGET_CLEAR"
        elif not action:
            # Возврат к цене старта — обычный ретест, а не отмена. Без
            # структурной границы сценарий снимается только при согласованном
            # развороте H1 и M15.
            action = "CANCEL" if (new_h1 and (invalid or _opposite_confirmed(item["side"], by_tf))) else ""
        if (getattr(cfg, "SIGNAL_NEAR_TARGET_ALERTS", False) and not action
                and progress >= int(getattr(cfg, "SIGNAL_NEAR_TARGET_PCT", 85))
                and int(item.get("near_for") or 0) != reached_before + 1):
            action = "NEAR"
            next_target = targets[reached_before]
        if not action and getattr(cfg, "SIGNAL_PULLBACK_ALERTS", True) and not reached and new_h1:
            start_dt = item.get("start_h1") or ""
            if entry_after:
                # Stage63: the signal H1 itself (and its pre-entry wick) is not
                # part of the impulse after entry.
                h1_path = [bar for bar in h1 if _after_entry(bar, entry_after, 60)]
            else:
                h1_path = [bar for bar in h1 if not start_dt or bar.dt >= start_dt] or h1[-12:]
            if h1_path:
                h1_close_progress = max(0, min(100, int(round(
                    ((h1_bar.close - anchor) * direction) / total * 100))))
                if direction > 0:
                    h1_best = max(bar.high for bar in h1_path)
                else:
                    h1_best = min(bar.low for bar in h1_path)
                h1_best_progress = max(0, min(100, int(round(
                    ((h1_best - anchor) * direction) / total * 100))))
                max_prog = max(int(item.get("max_progress") or 0), h1_best_progress, progress)
                retrace = max(0, max_prog - h1_close_progress)
                # Depth is measured against the actual favourable impulse, not the
                # full TR ladder.  This makes the labels comparable with Fibonacci
                # retracement and lets us express the correction in ATR.
                impulse_size = abs(float(h1_best) - anchor)
                counter_size = abs(float(h1_best) - float(h1_bar.close))
                fib_retrace = int(round(100.0 * counter_size / impulse_size)) if impulse_size > 0 else 0
                min_retrace = int(getattr(cfg, "SIGNAL_PULLBACK_MIN_RETRACE_PCT", 8))
                deep_at = int(getattr(cfg, "SIGNAL_PULLBACK_DEEP_PCT", 35))
                recover_at = int(getattr(cfg, "SIGNAL_PULLBACK_DONE_RECOVER_PCT", 3))
                extreme = None
                for bar in reversed(h1_path):
                    if direction > 0 and bar.high >= h1_best - 1e-12:
                        extreme = bar
                        break
                    if direction < 0 and bar.low <= h1_best + 1e-12:
                        extreme = bar
                        break
                pullback_bars = 0
                if extreme:
                    pullback_bars = sum(1 for bar in h1_path if bar.dt > extreme.dt)
                av_pb=movement_progress.atr(h1_path,14) if len(h1_path)>=15 else 0.0
                counter_move=abs(float(h1_bar.close)-float(h1_best))
                # Lifecycle alerts must use exactly the same pullback/range decision
                # as Context/Movement/Briefing.  The counter-route is opposite to
                # the original signal; D1/H4 remain its structural parents.
                def _closed_bias(tf: str) -> int:
                    minutes = {"D1": 1440, "H4": 240}[tf]
                    bars_tf = closed_candles((by_tf or {}).get(tf) or [], minutes)
                    if len(bars_tf) < 20:
                        return 0
                    view = analyze_tf(symbol, tf, bars_tf)
                    return int(getattr(view, "bias", 0) or 0)
                pb_state = pullback_regime.classify(
                    symbol, -direction, _closed_bias("D1"), _closed_bias("H4"), by_tf
                )
                equivalent = bool(pb_state.bars >= 2 and pb_state.move_atr >= float(
                    getattr(cfg, "SIGNAL_PULLBACK_EQUIVALENT_MOVE_ATR", 0.85)))
                pullback_confirmed = pb_state.mode == "PULLBACK"
                if retrace >= min_retrace and pullback_confirmed and not item.get("pullback_open"):
                    item["pullback_open"] = True
                    item["pullback_retrace"] = fib_retrace
                    item["pullback_bars"] = pullback_bars
                    item["pullback_atr"] = round(counter_move / av_pb, 2) if av_pb > 0 else 0.0
                    if fib_retrace >= 79:
                        depth_name, band = "КРИТИЧЕСКИЙ", (0.786, 1.0)
                    elif fib_retrace >= 62:
                        depth_name, band = "ГЛУБОКИЙ", (0.618, 0.786)
                    elif fib_retrace >= 38:
                        depth_name, band = "СРЕДНИЙ", (0.382, 0.618)
                    else:
                        depth_name, band = "МЕЛКИЙ", (0.236, 0.382)
                    previous_depth = item.get("previous_pullback_depth")
                    item["pullback_depth"] = depth_name
                    item["pullback_depth_change"] = (f"{previous_depth} → {depth_name}" if previous_depth else "")
                    if impulse_size > 0:
                        if direction > 0:
                            z1, z2 = h1_best - impulse_size * band[1], h1_best - impulse_size * band[0]
                        else:
                            z1, z2 = h1_best + impulse_size * band[0], h1_best + impulse_size * band[1]
                        item["pullback_zone"] = [min(z1, z2), max(z1, z2)]
                    # Entry/protection risk is a fact about the existing signal,
                    # never a new opposite trade recommendation.
                    zone = item.get("pullback_zone") or []
                    inv = float(item.get("invalidation") or 0)
                    if zone:
                        zl, zh = map(float, zone)
                        item["pullback_entry_risk"] = bool(zl <= anchor <= zh or
                            (direction > 0 and zl < anchor) or (direction < 0 and zh > anchor))
                        item["pullback_stop_risk"] = bool(inv and (zl <= inv <= zh or
                            (direction > 0 and zl <= inv) or (direction < 0 and zh >= inv)))
                    else:
                        item["pullback_entry_risk"] = False
                        item["pullback_stop_risk"] = False
                    try:
                        st_ctx = structure_context.analyze_symbol(symbol, by_tf, direction)
                        opposite_structure = bool(st_ctx and structure_context.alignment(st_ctx, direction) < 0)
                    except Exception:
                        opposite_structure = False
                    item["pullback_reversal_threat"] = bool(
                        depth_name in ("ГЛУБОКИЙ", "КРИТИЧЕСКИЙ") and
                        opposite_structure and equivalent)
                    action = "PULLBACK_HOLD"
                elif item.get("pullback_open") and retrace <= recover_at:
                    item["pullback_open"] = False
                    item["previous_pullback_depth"] = item.get("pullback_depth")
                    item["previous_pullback_retrace"] = item.get("pullback_retrace")
                    action = "PULLBACK_DONE"
        if not action:
            continue
        message = _lifecycle_message(item, action, current_bar.close, progress,
                                     reached_names, next_target, problems)
        digest = hashlib.sha256(message.encode()).hexdigest()[:20]
        pending[digest] = {"symbol": symbol, "action": action, "h1_dt": h1_bar.dt,
                           "target_dt": current_bar.dt,
                           "progress": progress, "max_progress": progress,
                           "reached_count": highest_reached,
                           "near_for": reached_before + 1,
                           "m15_dt": (m15_risk or {}).get("dt", "")}
        if action in ("PULLBACK_HOLD", "PULLBACK_DONE") and getattr(cfg, "STAGE107_NAV_RETRY", True):
            # «ОТКАТ» считается объявленным только после доставки в Telegram.
            pending[digest]["pullback_open"] = item["pullback_open"]
            item["pullback_open"] = not item["pullback_open"]
        messages.append(message)
    state["pending_lifecycle"] = pending
    _save(state)
    return messages[:4]


def mark_lifecycle_delivered(text: str) -> bool:
    state = _load()
    digest = hashlib.sha256((text or "").encode()).hexdigest()[:20]
    event = (state.get("pending_lifecycle") or {}).pop(digest, None)
    if not event:
        return False
    active = state.get("active") or {}
    item = active.get(event["symbol"])
    if item:
        item["last_h1"] = event["h1_dt"]
        if event.get("m15_dt"):
            item["last_m15_check"] = event["m15_dt"]
        item["last_target_dt"] = event.get("target_dt") or item.get("last_target_dt", "")
        item["last_progress"] = event["progress"]
        if "pullback_open" in event:
            item["pullback_open"] = event["pullback_open"]
        item["max_progress"] = max(int(item.get("max_progress") or 0),
                                   int(event.get("max_progress") or event["progress"]))
        if event["action"] == "NEAR":
            item["near_for"] = event["near_for"]
            item["near_sent"] = True
        elif event["action"] in ("TARGET_CLEAR", "TARGET_RISK"):
            item["reached_count"] = event["reached_count"]
            item["near_for"] = 0
            item["near_sent"] = False
        elif (event["action"] in ("PULLBACK_HOLD", "PULLBACK_DONE", "M15_PULLBACK_RISK")
              and getattr(cfg, "STAGE63_NAV_PULLBACK_KEEPS_ROUTE", True)):
            # Stage63: «ОТКАТ ВНУТРИ … — СДЕЛКУ НЕ СНИМАЕМ» / «ОТКАТ СНЯТ» say
            # the route is alive. Before, delivering them closed the route as
            # status PULLBACK_HOLD: no TR hit, no cancel and no PULLBACK_DONE
            # were ever sent afterwards, and the USD-correlation guard lost it.
            pass
        else:
            item["status"] = event["action"]
            item["resolved_at"] = time.time()
            state.setdefault("history", []).append(item)
            active.pop(event["symbol"], None)
    state["history"] = (state.get("history") or [])[-300:]
    _save(state)
    return True
