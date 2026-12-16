"""Stage45/45b: M15 entry refinement for ALREADY DELIVERED H1/H4 trade cards
(patterns via register(); every other module via register_from_card()).

Hierarchy (never reversed):
  H4  — context: the entry is refused when the H4 swing structure is opposite.
  H1  — the pattern card itself (detector, gates, Master, Navigator unchanged).
  M15 — trigger only: after the card, price must come back into the retest
        zone of the pattern level, then a CLOSED M15 candle must turn in the
        card's direction with a body and a micro-break of the M15 bars since
        the touch. M15 never creates a direction of its own.

The watch is cancelled when an H1 closes beyond the pattern's invalidation
(the last opposite pivot before confirmation, the same origin the late-entry
guard and the senior-figure logic use), when it expires, when price runs away
without a retest, or when a newer card of the same pair+side replaces it.

PATTERN_M15_ENTRY_MODE:
  "off"     — nothing is registered or evaluated;
  "observe" — everything is evaluated and logged/journalled, nothing is sent;
  "send"    — the entry (and optionally cancel/expiry) messages are returned.
Only closed candles are used (patterns.final_by_tf + closed_candles).
"""
from __future__ import annotations

import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config as cfg
from analysis import atr, closed_candles, swing_character

log = logging.getLogger("fxbot.pattern_entry_m15")

TF_MINUTES = {"W1": 10080, "D1": 1440, "H4": 240, "H1": 60, "M15": 15}
_AMS = "Europe/Amsterdam"


# ───────────────────────── settings ─────────────────────────

def mode() -> str:
    value = str(getattr(cfg, "PATTERN_M15_ENTRY_MODE", "observe") or "off").strip().lower()
    return value if value in ("off", "observe", "send") else "off"


def _f(name: str, default: float) -> float:
    try:
        return float(getattr(cfg, name, default))
    except (TypeError, ValueError):
        return default


# ───────────────────────── state ─────────────────────────

def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "pattern_m15_state.json"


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


def _parse(raw) -> datetime | None:
    try:
        value = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _close_of(bar, tf: str) -> datetime | None:
    opened = _parse(bar.dt)
    from analysis import bar_close_utc  # Stage79 C75-6
    return bar_close_utc(opened, TF_MINUTES[tf]) if opened else None


def _fmt(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def _pips(symbol: str, distance: float) -> float:
    return abs(distance) / (0.01 if "JPY" in symbol else 0.0001)


def _spread_price(symbol: str) -> float:
    """Stage103: forex stop sits beyond the extreme by buffer + SPREAD (a SHORT
    stop is hit at the ask).  Same table as the H4 Open / Rejection Block modules."""
    if not getattr(cfg, "STAGE103_M15_STOP_SPREAD", True) or not symbol:
        return 0.0
    pips = float(dict(getattr(cfg, "H4OS_SPREAD_PIPS", None) or {}).get(
        symbol, getattr(cfg, "H4OS_DEFAULT_SPREAD_PIPS", 1.2)))
    return max(0.0, pips) * (0.01 if "JPY" in symbol else 0.0001)


def _local(dt: datetime) -> str:
    from zoneinfo import ZoneInfo
    return dt.astimezone(ZoneInfo(_AMS)).strftime("%d.%m %H:%M")


def _journal(state: dict, watch: dict, outcome: str, **extra) -> None:
    history = state.setdefault("history", [])
    history.append({"id": watch.get("id"), "pair": watch.get("pair"), "side": watch.get("side"),
                    "tf": watch.get("tf"), "pattern": watch.get("pattern"),
                    "outcome": outcome, "at": datetime.now(timezone.utc).isoformat(), **extra})
    keep = max(50, int(_f("PATTERN_M15_HISTORY_MAX", 300)))
    if len(history) > keep:
        del history[:-keep]


# ───────────────────────── registration ─────────────────────────

def register(symbol: str, pattern, by_tf: dict) -> dict | None:
    """Start an M15 watch for a pattern card that was just DELIVERED."""
    if mode() == "off":
        return None
    import patterns as P  # lazy: patterns imports this module back
    tfs = tuple(getattr(cfg, "PATTERN_M15_ENTRY_TFS", ("H4", "H1")))
    if pattern.tf not in tfs or pattern.side not in ("LONG", "SHORT"):
        return None
    if pattern.name in P.CANDLE_PATTERN_NAMES and not getattr(cfg, "PATTERN_M15_INCLUDE_CANDLES", False):
        return None
    bars = closed_candles(by_tf.get(pattern.tf) or [], TF_MINUTES[pattern.tf])
    idx = next((i for i in range(len(bars) - 1, -1, -1) if str(bars[i].dt) == str(pattern.dt)), None)
    if idx is None or idx < 15:
        log.info("PATTERN_M15_SKIP pair=%s tf=%s reason=confirmation_not_found", symbol, pattern.tf)
        return None
    prefix = bars[:idx + 1]
    av = atr(prefix, 14) or 0.0
    if not (math.isfinite(av) and av > 0):
        return None
    direction = 1 if pattern.side == "LONG" else -1
    confirmed_at = _close_of(bars[idx], pattern.tf)
    harmonic = pattern.name.startswith("Гармонический")
    if harmonic:
        # Level of a harmonic is D (the stop side). The retest is the body
        # middle of the confirming closed H1, not a return to D itself.
        h1 = closed_candles(by_tf.get("H1") or [], 60)
        if not h1:
            return None
        anchor = (float(h1[-1].open) + float(h1[-1].close)) / 2.0
        invalidation = float(pattern.level) - direction * av * 0.10
        lim = P.harmonic_prz_limit(pattern, bars)
        if lim:
            # Stage103 — Carney: scenario breaks beyond the PRZ limit, not 0.1 ATR past D.
            invalidation = lim["limit"]
        confirmed_at = max(confirmed_at, _close_of(h1[-1], "H1"))
    else:
        anchor = float(pattern.level)
        origin = float(P._pattern_origin(pattern, prefix))
        if not math.isfinite(origin) or (anchor - origin) * direction <= 0:
            origin = anchor - direction * av
        invalidation = origin
    pocket = av * _f("PATTERN_M15_ZONE_ATR", 0.25)
    hours = dict(getattr(cfg, "PATTERN_M15_MAX_HOURS", {"H1": 6, "H4": 16})).get(pattern.tf, 6)
    watch = {
        "id": f"{symbol}|{pattern.tf}|{pattern.name}|{pattern.side}|{pattern.dt}",
        "pair": symbol, "side": pattern.side, "tf": pattern.tf, "pattern": pattern.name,
        "anchor": anchor, "zone_low": anchor - pocket, "zone_high": anchor + pocket,
        "invalidation": invalidation, "atr": av,
        "confirmed_at": confirmed_at.isoformat(),
        "expires_at": (confirmed_at + timedelta(hours=float(hours))).isoformat(),
        "state": "WAIT_RETEST",
    }
    return _store_watch(watch)


# ─────────────── stage45b: any delivered trade card ───────────────

import re

import signal_contract as _sc
_PRICE = _sc.PRICE_RE  # Stage63: one table for every invalidation consumer
# Explicit retest zones written by the source module (two prices on the line).
_ZONE_LABELS = ("Зона ретеста", "Зона Order Block", "Зона Breaker Block", "Зона FVG",
                "Зона BPR", "QML / QM Zone", "Зона импульса", "Зона коррекции", "Зона 61.8%",
                "Зона Pivot", "Зона:")
# Single entry/trigger levels, in priority order.
_LEVEL_LABELS = ("Цена подтверждения", "Вход:", "Вход CE 50%", "Ключевой уровень",
                 "Пробитый уровень BOS", "Исходный Order Block", "Уровень подтверждения",
                 "Уровень слома структуры", "POC:")
# Scenario invalidation. Hypothesis borders and «previous direction» are NOT stops.
_INVAL_LABELS = _sc.INVALIDATION_LABELS
_INVAL_EXCLUDE = _sc.INVALIDATION_EXCLUDE


# Stage104: cards of «sweep → structure» modules. The retest anchor is the BROKEN
# level (box edge / CHoCH level), the scenario dies beyond the swept extreme.
# Before: Liquidity Sweep waited at the swept low itself (usually > 1 ATR below
# the close -> RAN_AWAY on the first M15), AMD at the breakout close.
_SWEEP_ANCHORS = {
    "Liquidity Sweep": (("Уровень подтверждения CHOCH/BOS",), ("Экстремум снятия",)),
    "AMD": (("Экспансия",), ("Манипуляция",)),
}


def _lines(text: str) -> list[str]:
    # Drop leading emoji/bullets so «🔹 Отмена:» matches «Отмена:».
    return [re.sub(r"^[^\wА-Яа-яЁё]+", "", line.strip()) for line in (text or "").splitlines()]


def _prices(line: str) -> list[float]:
    after = line.split(":", 1)[1] if ":" in line else line
    return [float(x) for x in _PRICE.findall(after)]


def _find(lines: list[str], labels: tuple[str, ...], exclude: tuple[str, ...] = ()) -> list[float]:
    for label in labels:
        for line in lines:
            if line.startswith(label) and not any(word in line for word in exclude):
                values = _prices(line)
                if values:
                    return values
    return []


def _card_tf(lines: list[str]) -> str | None:
    """H1/H4 basis of the card; None for cards already built on M15/M5."""
    for line in lines:
        if line.startswith(("TF:", "Таймфрейм:")):
            words = line.split(":", 1)[1].strip().split()
            tokens = [t.upper() for t in (words[0].split("/") if words else [])]
            if tokens and tokens[0] in ("M15", "M5"):
                return None
            if "H1" in tokens:
                return "H1"  # e.g. Killer «TF: D1/H4/H1 …» is an H1 decision
            return "H4" if any(t in ("H4", "D1", "W1") for t in tokens) else "H1"
    return "H1"


def parse_card(text: str) -> dict | None:
    """Pair, side, retest zone, invalidation and basis TF of a trade card."""
    try:
        import signal_context
        pair, side = signal_context.pair_of(text), signal_context.side_of(text)
        source = signal_context.source_name(text)
    except Exception:
        return None
    side = {"ЛОНГ": "LONG", "ШОРТ": "SHORT"}.get(str(side).upper(), str(side).upper())
    if not pair or side not in ("LONG", "SHORT"):
        return None
    lines = _lines(text)
    tf = _card_tf(lines)
    if tf is None:
        return None
    zone = _find(lines, _ZONE_LABELS)
    level = _find(lines, _LEVEL_LABELS)
    if not zone and not level:
        # Range breakout (Accumulation/Distribution): the broken edge is the retest.
        rng = _find(lines, ("Диапазон",))
        if len(rng) >= 2:
            level = [max(rng[:2]) if side == "LONG" else min(rng[:2])]
    if not zone and not level:
        # Last resort: the closing price of the confirming candle.
        level = _find(lines, ("Цена закрытия",))
    inval = _find(lines, _INVAL_LABELS, _INVAL_EXCLUDE)
    inval_source = "из карточки"
    anchors = (_SWEEP_ANCHORS.get(source)
               if getattr(cfg, "STAGE104_M15_SWEEP_ANCHORS", True) else None)
    if anchors:
        broken, extreme = _find(lines, anchors[0]), _find(lines, anchors[1])
        if broken:
            zone, level = [], broken
        if extreme and not inval:
            inval, inval_source = extreme, "за экстремумом снятия"
    return {"pair": pair, "side": side, "tf": tf, "source": source,
            "zone": tuple(sorted(zone[:2])) if len(zone) >= 2 else None,
            "level": level[0] if level else None,
            "invalidation": inval[0] if inval else None,
            "invalidation_source": inval_source}


def register_from_card(text: str, market: dict, now_utc: datetime | None = None) -> dict | None:
    """Stage45b: M15 watch for ANY delivered trade card (patterns have their own path)."""
    if mode() == "off" or not getattr(cfg, "PATTERN_M15_ALL_SOURCES", True):
        return None
    if "🧩 ПАТТЕРН ПОДТВЕРЖДЁН" in (text or ""):
        return None  # registered precisely by patterns.mark_card_delivered
    card = parse_card(text)
    if not card:
        log.info("PATTERN_M15_SKIP reason=card_not_parsed")
        return None
    import patterns as P
    pair, side, tf = card["pair"], card["side"], card["tf"]
    by_tf = P.final_by_tf(market, pair)
    bars = closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])
    h1 = closed_candles(by_tf.get("H1") or [], 60)
    av = atr(bars, 14) if len(bars) >= 15 else None
    if not av or not h1:
        log.info("PATTERN_M15_SKIP pair=%s reason=no_closed_data", pair)
        return None
    direction = 1 if side == "LONG" else -1
    pocket = av * _f("PATTERN_M15_ZONE_ATR", 0.25)
    if card["zone"]:
        zone_low, zone_high = card["zone"]
    elif card["level"]:
        zone_low, zone_high = card["level"] - pocket, card["level"] + pocket
    else:
        log.info("PATTERN_M15_SKIP pair=%s source=%s reason=no_level", pair, card["source"])
        return None
    near_edge = zone_high if side == "LONG" else zone_low
    far_edge = zone_low if side == "LONG" else zone_high
    inval, inval_source = card["invalidation"], card.get("invalidation_source", "из карточки")
    if inval is None or (inval - far_edge) * direction >= 0:
        # Missing or on the wrong side of the zone: conservative 1 ATR beyond it.
        inval, inval_source = far_edge - direction * av, "расчётная, 1 ATR за зоной"
    confirmed_at = _close_of(h1[-1], "H1")
    hours = dict(getattr(cfg, "PATTERN_M15_MAX_HOURS", {"H1": 6, "H4": 16})).get(tf, 6)
    watch = {
        "id": f"{pair}|{tf}|{card['source']}|{side}|{h1[-1].dt}",
        "pair": pair, "side": side, "tf": tf, "pattern": card["source"],
        "anchor": near_edge, "zone_low": zone_low, "zone_high": zone_high,
        "invalidation": inval, "inval_source": inval_source, "atr": av,
        "confirmed_at": confirmed_at.isoformat(),
        "expires_at": (confirmed_at + timedelta(hours=float(hours))).isoformat(),
        "state": "WAIT_RETEST",
    }
    return _store_watch(watch)


def _store_watch(watch: dict) -> dict:
    state = _load()
    watches = state.setdefault("watches", {})
    for key, old in list(watches.items()):
        if old.get("pair") == watch["pair"] and old.get("side") == watch["side"]:
            _journal(state, old, "REPLACED")
            watches.pop(key, None)
    watches[watch["id"]] = watch
    _save(state)
    pair = watch["pair"]
    log.info("PATTERN_M15_WATCH pair=%s side=%s tf=%s source=%s zone=%s-%s inval=%s mode=%s",
             pair, watch["side"], watch["tf"], watch["pattern"], _fmt(pair, watch["zone_low"]),
             _fmt(pair, watch["zone_high"]), _fmt(pair, watch["invalidation"]), mode())
    return watch


# ───────────────────────── evaluation ─────────────────────────

def _h4_against(by_tf: dict, side: str) -> bool:
    if not getattr(cfg, "PATTERN_M15_REQUIRE_H4", True):
        return False
    h4 = closed_candles(by_tf.get("H4") or [], 240)
    structure = swing_character(h4, "H4") if len(h4) >= 20 else None
    if not structure:
        return False  # unknown H4 structure is not a veto
    return bool(structure.get("prior_bearish")) if side == "LONG" else bool(structure.get("prior_bullish"))


def evaluate(watch: dict, by_tf: dict, now_utc: datetime) -> dict:
    """Pure decision for one watch: WAIT / ENTRY / CANCELLED / EXPIRED / MISSED / RAN_AWAY."""
    side = watch["side"]
    direction = 1 if side == "LONG" else -1
    confirmed_at = _parse(watch["confirmed_at"])
    expires_at = _parse(watch["expires_at"])
    inval = float(watch["invalidation"])

    h1 = closed_candles(by_tf.get("H1") or [], 60)
    for bar in h1:
        closed = _close_of(bar, "H1")
        if closed and confirmed_at and closed > confirmed_at and (float(bar.close) - inval) * direction < 0:
            return {"state": "CANCELLED", "reason": "h1_close_beyond_invalidation",
                    "at": closed, "price": float(bar.close)}

    m15_all = closed_candles(by_tf.get("M15") or [], 15)
    m15 = [b for b in m15_all if (_parse(b.dt) or confirmed_at) >= confirmed_at]
    if not m15:
        if expires_at and now_utc > expires_at:
            return {"state": "EXPIRED", "reason": "no_m15_data"}
        return {"state": "WAIT"}
    av15 = atr(m15_all, 14) or 0.0
    zone_far = float(watch["zone_high"]) if side == "LONG" else float(watch["zone_low"])
    max_dist = float(watch["atr"]) * _f("PATTERN_M15_MAX_DIST_ATR", 1.0)
    min_body = av15 * _f("PATTERN_M15_MIN_BODY_ATR", 0.30)
    fresh_s = 60 * _f("PATTERN_M15_FRESH_MINUTES", 20)

    touch_i = None
    for i, bar in enumerate(m15):
        if touch_i is None:
            touched = (float(bar.low) <= zone_far) if side == "LONG" else (float(bar.high) >= zone_far)
            if touched:
                touch_i = i
            elif (float(bar.close) - float(watch["anchor"])) * direction > max_dist:
                return {"state": "RAN_AWAY", "reason": "no_retest_price_left_zone"}
            else:
                continue
        # Candidate trigger: bar i at/after the touch.
        # Micro-structure of the retest itself: the bars from the touch up to
        # the candidate (the bar before it when the touch bar is the candidate).
        ref = m15[touch_i:i] or m15[max(0, i - 1):i]
        if not ref:
            continue
        body = (float(bar.close) - float(bar.open)) * direction
        broke = (float(bar.close) > max(float(x.high) for x in ref)) if side == "LONG" \
            else (float(bar.close) < min(float(x.low) for x in ref))
        near = (float(bar.close) - float(watch["anchor"])) * direction <= max_dist
        if body >= max(min_body, 1e-12) and broke and near:
            closed = _close_of(bar, "M15")
            is_last = i == len(m15) - 1
            if not is_last or closed is None or (now_utc - closed).total_seconds() > fresh_s:
                return {"state": "MISSED", "reason": "trigger_not_on_latest_fresh_m15"}
            if _h4_against(by_tf, side):
                return {"state": "CANCELLED", "reason": "h4_structure_against", "at": closed,
                        "price": float(bar.close)}
            swing = m15[touch_i:i + 1]
            buffer = av15 * _f("PATTERN_M15_STOP_BUFFER_ATR", 0.10)
            buffer += _spread_price(watch.get("pair", ""))
            stop = (min(float(x.low) for x in swing) - buffer) if side == "LONG" \
                else (max(float(x.high) for x in swing) + buffer)
            ref_level = max(float(x.high) for x in ref) if side == "LONG" else min(float(x.low) for x in ref)
            return {"state": "ENTRY", "entry": float(bar.close), "stop": stop,
                    "trigger_level": ref_level, "at": closed}
    if expires_at and now_utc > expires_at:
        return {"state": "EXPIRED", "reason": "no_m15_trigger_in_window",
                "touched": touch_i is not None}
    return {"state": "WAIT", "touched": touch_i is not None}


# ───────────────────────── messages ─────────────────────────

def _entry_text(watch: dict, verdict: dict) -> str:
    pair, side = watch["pair"], watch["side"]
    icon, ru = ("🟢", "ЛОНГ") if side == "LONG" else ("🔴", "ШОРТ")
    confirmed = _parse(watch["confirmed_at"])
    risk = _pips(pair, verdict["entry"] - verdict["stop"])
    above = "выше" if side == "LONG" else "ниже"
    beyond = "ниже" if side == "LONG" else "выше"
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", "🎯 ВХОД M15 · УТОЧНЕНИЕ СИГНАЛА", "━━━━━━━━━━━━━━━━━━", "",
        f"Пара: {pair}",
        f"Сторона: {ru} {icon}",
        f"Основа: {watch['tf']} {watch['pattern']} (карточка {_local(confirmed) if confirmed else '—'})",
        f"Ретест зоны: {_fmt(pair, watch['zone_low'])}–{_fmt(pair, watch['zone_high'])}",
        f"Триггер M15: закрытие {_local(verdict['at'])} {above} {_fmt(pair, verdict['trigger_level'])}",
        f"Вход: {_fmt(pair, verdict['entry'])}",
        f"Стоп M15: {_fmt(pair, verdict['stop'])} ({risk:.1f} п.)",
        f"Отмена сценария: закрытие H1 {beyond} {_fmt(pair, watch['invalidation'])}"
        + (f" ({watch['inval_source']})" if watch.get("inval_source") else ""),
        "H4: структура не против",
        "",
        "Уточнение уже отправленной карточки, не новый независимый сигнал.",
    ])


def _cancel_text(watch: dict, verdict: dict) -> str:
    pair = watch["pair"]
    ru = "ЛОНГ" if watch["side"] == "LONG" else "ШОРТ"
    reason = {"h1_close_beyond_invalidation":
              f"H1 закрылась за отменой {_fmt(pair, watch['invalidation'])}",
              "h4_structure_against": "структура H4 против входа"}.get(verdict.get("reason"), verdict.get("reason", ""))
    return (f"❌ СЦЕНАРИЙ СНЯТ · {pair} {ru}\n"
            f"Основа: {watch['tf']} {watch['pattern']}\n"
            f"Причина: {reason}. Вход по M15 не ищем.")


def _expiry_text(watch: dict, verdict: dict) -> str:
    ru = "ЛОНГ" if watch["side"] == "LONG" else "ШОРТ"
    what = {"RAN_AWAY": "цена ушла без ретеста зоны",
            "EXPIRED": "за отведённое время не было подтверждения M15"}.get(verdict["state"], verdict["state"])
    return (f"⌛ ВХОД M15 НЕ СОСТОЯЛСЯ · {watch['pair']} {ru}\n"
            f"Основа: {watch['tf']} {watch['pattern']} · {what}.")


# ───────────────────────── scan ─────────────────────────

def process(market: dict, now_utc: datetime | None = None) -> list[str]:
    """Evaluate all watches once per scan. Returns texts only in «send» mode."""
    current = mode()
    if current == "off":
        return []
    import patterns as P
    now_utc = now_utc or datetime.now(timezone.utc)
    state = _load()
    watches = state.setdefault("watches", {})
    if not watches:
        return []
    last_entry = state.setdefault("last_entry", {})
    cooldown = 60 * _f("PATTERN_M15_COOLDOWN_MINUTES", 120)
    out: list[str] = []
    for key, watch in list(watches.items()):
        try:
            by_tf = P.final_by_tf(market, watch["pair"])
            verdict = evaluate(watch, by_tf, now_utc)
        except Exception:
            log.exception("PATTERN_M15_EVAL_FAILED id=%s", key)
            continue
        status = verdict["state"]
        if status == "WAIT":
            if verdict.get("touched") and watch.get("state") != "IN_ZONE":
                watch["state"] = "IN_ZONE"
                log.info("PATTERN_M15_IN_ZONE pair=%s side=%s", watch["pair"], watch["side"])
            continue
        pair_side = f"{watch['pair']}|{watch['side']}"
        if status == "ENTRY":
            previous = _parse(last_entry.get(pair_side))
            if previous and (now_utc - previous).total_seconds() < cooldown:
                status = "COOLDOWN"
            else:
                last_entry[pair_side] = now_utc.isoformat()
        log.info("PATTERN_M15_%s pair=%s side=%s tf=%s pattern=%s reason=%s entry=%s stop=%s mode=%s",
                 status, watch["pair"], watch["side"], watch["tf"], watch["pattern"],
                 verdict.get("reason", ""), verdict.get("entry", ""), verdict.get("stop", ""), current)
        _journal(state, watch, status, reason=verdict.get("reason", ""),
                 entry=verdict.get("entry"), stop=verdict.get("stop"))
        watches.pop(key, None)
        if current != "send":
            continue
        if status == "ENTRY":
            out.append(_entry_text(watch, verdict))
        elif status == "CANCELLED" and getattr(cfg, "PATTERN_M15_NOTIFY_CANCEL", True):
            out.append(_cancel_text(watch, verdict))
        elif status in ("EXPIRED", "RAN_AWAY") and getattr(cfg, "PATTERN_M15_NOTIFY_EXPIRY", False):
            out.append(_expiry_text(watch, verdict))
    _save(state)
    return out


def stats() -> dict:
    """Outcome counts from the journal — for comparing «4h+1h» vs «+15m»."""
    counts: dict[str, int] = {}
    for item in _load().get("history", []):
        counts[item.get("outcome", "?")] = counts.get(item.get("outcome", "?"), 0) + 1
    return counts
