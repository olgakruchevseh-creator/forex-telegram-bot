"""Stage49: per-module daily funnel — what each module found and where it stopped.

OBSERVE_ONLY. Never changes a verdict. Every trade/info card of a detector is
followed through the same route:

  found → unified H1 check (ALLOW / BLOCK / PENDING_H1 / INFO)
        → later gates (Master, significance, RR, cooldown …) → SENT

One row per (event, stage, reason) and local day; the daily report keeps the
furthest stage each event reached and the reason it stopped there.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import config as cfg

log = logging.getLogger("fxbot.module_funnel")

FILE_NAME = "module_funnel.jsonl"
_ECHO_REASONS = ("h1_not_fresh", "event_not_current_h1", "event_too_old")
_SEEN: set[str] = set()
_SEEN_DAY = ""

# Furthest stage wins. INFO is a separate exit (analytics, never a trade).
_RANK = {"FOUND": 0, "INFO": 1, "PENDING_H1": 2, "BLOCK": 3, "ALLOW": 4,
         "BLOCKED": 5, "GATES_PASSED": 6, "SENT": 7}

_NAMES = {
    "zigzag_scanner": "ZigZag", "patterns": "Паттерны", "quasimodo_engine": "Quasimodo",
    "retest_confirmation": "Ретест BOS", "liquidity_sweep": "Снятие ликвидности",
    "daily_high_low": "PDH/PDL", "imbalance": "Imbalance/FVG", "bpr": "BPR",
    "disbalance": "Дисбаланс", "order_block": "Order Block", "breaker_block": "Breaker",
    "chain_entries": "Chain Entry", "levels": "Уровни", "consolidation_zone": "Консолидация",
    "poc_profile": "POC", "accumulation_distribution": "Фазы A/D", "fib_smc": "Fib+SMC",
    "fibonacci_grid": "Фибоначчи", "smart_money_62_26": "62-26",
    "silver_bullet_ict": "Silver Bullet", "amd_power_of_three": "AMD",
    "crt_candle_range": "CRT", "ats_reversal_point": "ATS",
    "weekly_rhythm_context": "Ритм недели", "edge_estimator": "Edge",
    "killer_engine": "KILLER",
}

_REASONS_RU = {
    "h1_not_fresh": "опоздала: позже 16 мин после закрытия H1",
    "event_not_current_h1": "событие не на последней закрытой H1",
    "event_too_old": "событие старше 90 мин",
    "event_timestamp_missing": "нет времени закрытия свечи события",
    "ltf_event_timestamp_unknown": "M15/M5 без времени события",
    "h4_h1_both_opposite": "H4 и H1 обе против",
    "stop_already_breached": "отмена уже пробита",
    "invalid_entry_stop_geometry": "вход/стоп с неправильной стороны",
    "unknown_source_timeframe": "неизвестный TF карточки",
    "h1_not_closed": "H1 ещё не закрыта",
    "h1_insufficient": "мало истории H1",
    "event_requires_later_closed_h1": "ждёт закрытия следующей H1",
    "analytics_not_order": "аналитика, не вход",
    # Stage50: last-mile gates after Master (bot.py → final_route_* / noise guard).
    "final_route_final_rr_too_low": "маршрут: RR до TR1 мал",
    "final_route_final_stop_too_close": "маршрут: стоп ближе шума",
    "final_route_final_beyond_invalidation": "маршрут: цена за отменой",
    "final_route_final_tr1_progress_late": "маршрут: путь к TR1 уже пройден",
    "final_route_final_tr1_already_passed": "маршрут: TR1 уже пройдена",
    "final_route_existing_active_route_duplicate": "маршрут уже активен (дубль)",
    "final_route_no_final_navigator_route": "нет маршрута Navigator",
    "final_route_final_tr1_missing": "маршрут без TR1",
    "final_unified_recheck": "повторная проверка H1",
}


# Stage52: reasons written by bot.py only AFTER MASTER_CONFIRMED / GATES_PASSED.
_LATE_PREFIXES = ("final_route_", "final_noise_guard_")


def _root() -> Path:
    raw = os.getenv("STATE_DIR", "").strip()
    return Path(raw) if raw else Path(__file__).resolve().parent


def _zone():
    return ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))


def _event_key(text: str, source: str) -> tuple[str, str, str]:
    import signal_context
    pair, side = signal_context.pair_of(text), signal_context.side_of(text)
    try:
        fp = signal_context.event_fingerprint(text)
    except Exception:
        fp = hashlib.sha256((text or "").encode()).hexdigest()[:24]
    return pair, side, hashlib.sha256(f"{source}|{fp}".encode()).hexdigest()[:20]


def note(text: str, stage: str, reason: str = "", *, now: datetime | None = None) -> None:
    """Record one funnel step. Fail-open: telemetry never affects delivery."""
    global _SEEN_DAY
    if not getattr(cfg, "STAGE49_MODULE_FUNNEL", True) or not text:
        return
    try:
        import signal_contract
        source = signal_contract.infer_source_header(text) or "unknown"
        pair, side, key = _event_key(text, source)
        now = now or datetime.now(timezone.utc)
        day = now.astimezone(_zone()).date().isoformat()
        if day != _SEEN_DAY:
            _SEEN.clear()
            _SEEN_DAY = day
        row_id = f"{day}|{key}|{stage}|{reason}"
        if row_id in _SEEN:
            return
        _SEEN.add(row_id)
        rec = {"day": day, "utc": now.isoformat(timespec="seconds"), "source": source,
               "pair": pair, "side": side, "event": key, "stage": stage, "reason": str(reason or "")}
        from journal_storage import append_text
        path = _root() / FILE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        append_text(path, json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception:
        log.exception("MODULE_FUNNEL_NOTE_FAILED")


def _reason_ru(reason: str) -> str:
    r = str(reason or "")
    for prefix in ("unified_",):
        if r.startswith(prefix):
            r = r[len(prefix):]
    if r.startswith("trap_"):
        return "ловушка (" + r[5:] + ")"
    if r.startswith("final_noise_guard_"):
        return "антишум (" + r[len("final_noise_guard_"):] + ")"
    return _REASONS_RU.get(r, r or "—")


def _in_window(row: dict, window) -> bool:
    try:
        at = datetime.fromisoformat(str(row.get("utc")).replace("Z", "+00:00"))
        at = at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at
    except (TypeError, ValueError):
        return False
    return window[0] < at <= window[1]


def daily_digest(day: str, rows: list[dict] | None = None, window=None) -> str:
    """``window`` (Stage82, F82-3) = (start_utc, end_utc] of the daily report;
    without it the local calendar day ``day`` is used as before."""
    if not getattr(cfg, "STAGE49_MODULE_FUNNEL", True):
        return ""
    if rows is None:
        try:
            from journal_tail import tail_jsonl
            rows = tail_jsonl(_root() / FILE_NAME, 40000)
        except OSError:
            return ""
    if window is not None:
        rows = [r for r in rows if _in_window(r, window)]
    else:
        rows = [r for r in rows if r.get("day") == day]
    if not rows:
        return ""
    best: dict[str, dict] = {}
    # Stage50: chronological order. bot.py writes MASTER_CONFIRMED /
    # DELIVERY_GATES_PASSED first and only then runs the last-mile gates
    # (final route RR, noise guard). A BLOCKED after GATES_PASSED is the real
    # stop; the plain rank kept GATES_PASSED and printed «прошла фильтры, не
    # отправлена» without the reason.
    late_override = getattr(cfg, "STAGE50_FUNNEL_LATE_BLOCK", True)
    for r in sorted(rows, key=lambda x: str(x.get("utc") or "")):
        ev = r.get("event")
        if not ev:
            continue
        cur = best.get(ev)
        stage = r.get("stage")
        # Stage52: GATES_PASSED of a later poll is deduplicated in memory, so
        # a second last-mile block arrives right after the first BLOCKED. It
        # is still "after filters"; a last-mile reason itself also proves it.
        late = late_override and stage == "BLOCKED" and (
            (cur or {}).get("stage") == "GATES_PASSED"
            or str(r.get("reason") or "").startswith(_LATE_PREFIXES))
        if cur is not None and cur.get("after_gates") and stage == "BLOCKED" and not late:
            continue  # an earlier-stage block never hides an after-filters stop
        # Stage87: эхо той же карточки (pending модуля выдаёт её каждую минуту)
        # с причиной «опоздала / не текущая H1 / старше 90 мин» не затирает
        # первую, настоящую причину блокировки (ранг BLOCK одинаковый).
        if (cur is not None and stage == "BLOCK"
                and getattr(cfg, "STAGE87_FUNNEL_ECHO_KEEPS_FIRST", True)
                and str(r.get("reason") or "").replace("unified_", "") in _ECHO_REASONS):
            continue
        if (cur is None or _RANK.get(stage, -1) >= _RANK.get(cur.get("stage"), -1)
                or (late and cur.get("stage") == "GATES_PASSED")):
            best[ev] = dict(r, after_gates=late)
    per = defaultdict(lambda: {"found": 0, "info": 0, "pending": 0, "unified_block": 0,
                               "admitted": 0, "gates": 0, "sent": 0, "reasons": Counter()})
    for r in best.values():
        s = per[r.get("source") or "unknown"]
        s["found"] += 1
        st = r.get("stage")
        if st == "INFO":
            s["info"] += 1
            continue
        if st == "PENDING_H1":
            s["pending"] += 1; s["reasons"]["ждёт следующей H1 (не дождалась)"] += 1
            continue
        if st == "BLOCK":
            s["unified_block"] += 1; s["reasons"][_reason_ru(r.get("reason"))] += 1
            continue
        s["admitted"] += 1
        if st == "BLOCKED" and r.get("after_gates"):
            # Passed Master/significance, stopped on the last-mile gate.
            s["gates"] += 1
            s["reasons"]["после фильтров: " + _reason_ru(r.get("reason"))] += 1
            continue
        if st == "BLOCKED":
            s["reasons"][_reason_ru(r.get("reason"))] += 1
            continue
        if st == "ALLOW":
            s["reasons"]["прошла проверку H1, дальше не дошла"] += 1
            continue
        s["gates"] += 1
        if st == "SENT":
            s["sent"] += 1
        else:
            s["reasons"]["прошла фильтры, не отправлена"] += 1
    lines = ["🔎 ВОРОНКА МОДУЛЕЙ ЗА ДЕНЬ (OBSERVE_ONLY)",
             "нашёл → прошёл проверку H1 → прошёл фильтры/Master → отправлено · где остановились"]
    order = sorted(per.items(), key=lambda kv: (-kv[1]["sent"], -kv[1]["found"], kv[0]))
    for source, s in order:
        name = _NAMES.get(source, source)
        trade = s["found"] - s["info"]
        head = (f"• {name}: нашёл {s['found']}"
                + (f" (аналитика {s['info']})" if s["info"] else "")
                + f" → H1 {s['admitted']}/{trade} → фильтры {s['gates']} → отправлено {s['sent']}")
        top = ", ".join(f"{k} {v}" for k, v in s["reasons"].most_common(3))
        lines.append(head + (f" · {top}" if top else ""))
    silent = [n for src, n in _NAMES.items() if src not in per and src not in ("edge_estimator",)]
    if silent:
        lines.append("Ничего не нашли за день: " + ", ".join(silent))
    lines.append("Считаются разные события модуля; повтор той же карточки в другом опросе не умножает счёт.")
    return "\n".join(lines)
