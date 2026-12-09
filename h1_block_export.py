"""Stage85 · /h1_blocks — compact export of H1-release blocks for the audit.

Reads decision_journal.jsonl newest-first (bounded, never the whole file),
keeps the last N days of:
  * BLOCKED unified_h1_not_fresh / unified_h1_not_closed / unified_event_not_current_h1
  * SENT (for comparison: at which minute released cards actually go out)
and joins the 3-H1 replay proxy from decision_replay.jsonl when it exists.

Output: a short text summary + a small CSV (one row per decision).
OBSERVE_ONLY: reads files, changes nothing in trading logic.
"""
from __future__ import annotations

import csv
import io
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from journal_tail import iter_tail_lines_reverse

REASONS = ("unified_h1_not_fresh", "unified_h1_not_closed", "unified_event_not_current_h1")
BUCKETS = ((0, 16, "0–16"), (16, 30, "16–30"), (30, 45, "30–45"), (45, 60, "45–60"), (60, 10**9, ">60"))
COLUMNS = ("recorded_local", "status", "reason", "pair", "side", "source", "timeframe",
           "source_tf_contract", "observed_h1_dt", "min_after_h1_close", "event_close_utc",
           "event_min_after_h1_close", "m15_last_closed_utc", "mfe3_atr", "mae3_atr", "proxy",
           "echo", "first_status", "first_reason", "first_recorded_local", "first_min_after_h1_close",
           "event_id", "same_scan_n", "path", "card_sent")
# Stage88: стадии воронки после контекста (порядок = насколько далеко прошла карточка)
_PASSED = ("ALLOWED", "MASTER_CONFIRMED", "DELIVERY_GATES_PASSED")
_PATH_MAX = 8


def _root() -> Path:
    raw = os.getenv("STATE_DIR", "").strip()
    return Path(raw) if raw else Path(__file__).resolve().parent


def _utc(raw):
    try:
        d = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00").replace(" ", "T"))
    except (TypeError, ValueError):
        return None
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def _minutes(later, earlier):
    if later is None or earlier is None:
        return None
    return round((later - earlier).total_seconds() / 60, 1)


def _bucket(minutes):
    if minutes is None:
        return "?"
    for lo, hi, name in BUCKETS:
        if lo <= minutes < hi:
            return name
    return "<0"


def _proxy(outcome):
    h = ((outcome or {}).get("horizons_h1") or {}).get("3") or {}
    try:
        mf, ma = float(h.get("mfe_atr")), float(h.get("mae_atr") or 0)
    except (TypeError, ValueError):
        return None, None, "pending"
    # same thresholds as daily_calibration_report
    if mf < .35 or ma > mf:
        verdict = "unfavorable"
    elif mf >= .75 and mf > ma:
        verdict = "favorable"
    else:
        verdict = "ambiguous"
    return round(mf, 3), round(ma, 3), verdict


def collect(days: int = 7, *, now=None, max_lines: int = 400000) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max(1, int(days)))
    rows, stale_streak, firsts = [], 0, {}
    chains = defaultdict(list)
    for line in iter_tail_lines_reverse(_root() / "decision_journal.jsonl", max_lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        rec = _utc(r.get("recorded_utc"))
        if rec is None:
            continue
        if rec < cutoff:
            stale_streak += 1
            if stale_streak > 2000:      # rotated/out-of-order tail: stop after a long old run
                break
            continue
        stale_streak = 0
        status, reason = r.get("status"), str(r.get("reason") or "")
        h1_open = _utc(r.get("observed_h1_dt"))
        h1_close = _utc(r.get("verified_h1_close_utc")) or (h1_open + timedelta(hours=1) if h1_open else None)
        # Stage87: первое решение по той же карточке (любой статус). Чтение идёт
        # от новых к старым, поэтому более старая запись перезаписывает ключ.
        key = _card_key(r)
        if key:
            firsts[key] = {"recorded_utc": rec, "status": status or "", "reason": reason,
                           "recorded_local": r.get("recorded_local") or rec.isoformat(),
                           "min_after_h1_close": _minutes(rec, h1_close)}
            if len(chains[key]) < 64:
                chains[key].append((rec, status or "", reason))
        if not (status == "SENT" or (status == "BLOCKED" and reason in REASONS)):
            continue
        event_close = _utc(r.get("source_event_close_utc"))
        m15 = ((r.get("ltf_close_evidence") or {}).get("M15") or {}).get("closed_at_utc")
        rows.append({
            "event_id": r.get("event_id"), "recorded_utc": rec,
            "recorded_local": r.get("recorded_local") or rec.isoformat(),
            "status": status, "reason": reason or ("SENT" if status == "SENT" else ""),
            "pair": r.get("pair") or "", "side": r.get("side") or "", "source": r.get("source") or "",
            "timeframe": r.get("timeframe") or "", "source_tf_contract": r.get("source_tf_contract") or "",
            "observed_h1_dt": r.get("observed_h1_dt") or "",
            "min_after_h1_close": _minutes(rec, h1_close),
            "event_close_utc": event_close.isoformat() if event_close else "",
            "event_min_after_h1_close": _minutes(event_close, h1_close),
            "m15_last_closed_utc": m15 or "",
            "_key": key,
        })
    _join_first(rows, firsts)
    _join_path(rows, chains)
    _join_replay(rows)
    rows.sort(key=lambda x: x["recorded_utc"])
    collect.last_chains = chains   # для сводки «ALLOWED без отправки»
    return rows


def _step(status, reason):
    return f"{status}:{reason}" if reason and reason != status else status


def _join_path(rows: list[dict], chains: dict) -> None:
    """Stage88: путь карточки (все решения по ней до этой строки) и было ли SENT.

    Одна строка CSV раньше показывала только первое решение, поэтому карточка
    «ALLOWED → BLOCKED final_…» выглядела как ALLOWED без отправки.
    """
    scan = Counter((r.get("_key"), r["recorded_utc"].replace(microsecond=0)) for r in rows if r.get("_key"))
    for r in rows:
        key = r.get("_key")
        chain = sorted(chains.get(key) or [], key=lambda x: x[0])
        steps = []
        for rec, status, reason in chain:
            if rec > r["recorded_utc"]:
                break
            step = _step(status, reason)
            if not steps or steps[-1] != step:
                steps.append(step)
        if len(steps) > _PATH_MAX:
            steps = steps[:2] + ["…"] + steps[-(_PATH_MAX - 3):]
        r["path"] = " → ".join(steps)
        r["card_sent"] = ("yes" if any(st == "SENT" for _, st, _ in chain) else "no") if chain else ""
        r["same_scan_n"] = scan.get((key, r["recorded_utc"].replace(microsecond=0)), 1) if key else 1


def passed_but_not_sent(chains: dict) -> tuple[int, Counter, list[str]]:
    """Карточки, прошедшие контекст (ALLOWED/MASTER/GATES), но без SENT.

    Возвращает: сколько, последняя причина остановки, и «тихие» — у которых
    после прохода нет ни одного решения (кандидаты на реальную потерю).
    """
    stops, silent, n = Counter(), [], 0
    for key, chain in chains.items():
        chain = sorted(chain, key=lambda x: x[0])
        statuses = [st for _, st, _ in chain]
        if "SENT" in statuses or not any(st in _PASSED for st in statuses):
            continue
        n += 1
        last_pass = max(i for i, st in enumerate(statuses) if st in _PASSED)
        after = [c for c in chain[last_pass + 1:] if c[1] == "BLOCKED"]
        passed_at = chain[last_pass][0]
        if after and not (after[0][2] in REASONS + ("unified_event_too_old",)
                          and (after[0][0] - passed_at).total_seconds() > 300):
            stops[after[0][2] or "BLOCKED"] += 1
        else:
            stops["нет решения после " + statuses[last_pass]] += 1
            silent.append(f"{key} @ {chain[last_pass][0].isoformat(timespec='minutes')}")
    return n, stops, silent

def _card_key(r: dict):
    """Одна карточка без привязки к часу: пара|сторона|источник|закрытие события."""
    ev = r.get("source_event_close_utc")
    if not ev or not r.get("pair") or not r.get("side"):
        return None
    return f"{r.get('pair')}|{r.get('side')}|{r.get('source') or ''}|{ev}"


def _join_first(rows: list[dict], firsts: dict) -> None:
    for r in rows:
        f = firsts.get(r.get("_key"))
        if not f or f["recorded_utc"] >= r["recorded_utc"]:
            r["echo"] = "no" if f else ""
            continue
        r["echo"] = "yes"
        r["first_status"] = f["status"]
        r["first_reason"] = f["reason"] or f["status"]
        r["first_recorded_local"] = f["recorded_local"]
        r["first_min_after_h1_close"] = f["min_after_h1_close"]


def _join_replay(rows: list[dict]) -> None:
    wanted = {r["event_id"] for r in rows if r.get("event_id")}
    found = {}
    if wanted:
        for line in iter_tail_lines_reverse(_root() / "decision_replay.jsonl", 200000):
            try:
                o = json.loads(line)
            except ValueError:
                continue
            did = o.get("decision_id") if isinstance(o, dict) else None
            if did in wanted and did not in found:
                found[did] = o
                if len(found) == len(wanted):
                    break
    for r in rows:
        r["mfe3_atr"], r["mae3_atr"], r["proxy"] = _proxy(found.get(r.get("event_id")))


def summary(rows: list[dict], days: int) -> str:
    if not rows:
        return f"/h1_blocks · {days} дн.: записей нет (журнал пуст или блокировок H1 не было)."
    by_reason = Counter(r["reason"] for r in rows)
    lines = [f"🔎 H1-БЛОКИРОВКИ · {days} дн. · OBSERVE_ONLY",
             "Причины: " + " · ".join(f"{k} {v}" for k, v in by_reason.most_common())]
    lines.append("Минута после закрытия H1 (когда пришла карточка):")
    for reason in [k for k, _ in by_reason.most_common()]:
        c = Counter(_bucket(r["min_after_h1_close"]) for r in rows if r["reason"] == reason)
        lines.append(f"  {reason}: " + " · ".join(f"{name} {c[name]}" for _, _, name in BUCKETS if c[name])
                     + (f" · ? {c['?']}" if c["?"] else ""))
    blocked = [r for r in rows if r["status"] == "BLOCKED"]
    src = defaultdict(Counter)
    for r in blocked:
        src[r["source"] or "—"][r["timeframe"] or "?"] += 1
    top = sorted(src.items(), key=lambda kv: -sum(kv[1].values()))[:8]
    lines.append("Блокировки по модулю (ТФ события): " + "; ".join(
        f"{name} {sum(c.values())} ({', '.join(f'{tf} {n}' for tf, n in c.most_common())})" for name, c in top))
    ltf = [r for r in blocked if r["timeframe"] in ("M15", "M5")]
    lines.append(f"Из них событие M15/M5: {len(ltf)}")
    echoes = [r for r in blocked if r.get("echo") == "yes"]
    if echoes:
        first = Counter(r.get("first_reason") or "?" for r in echoes)
        lines.append(f"Эхо (по этой карточке раньше уже было решение): {len(echoes)} из {len(blocked)}. "
                     "Первое решение: " + " · ".join(f"{k} {v}" for k, v in first.most_common(6)))
        late = [r for r in blocked if r.get("echo") == "no" and r["reason"] == "unified_h1_not_fresh"]
        lines.append(f"Настоящие опоздания (карточка впервые пришла позже 16 мин): {len(late)}")
    sibl = [r for r in blocked if (r.get("same_scan_n") or 1) > 1]
    if sibl:
        lines.append(f"Строк-«близнецов» (та же пара/сторона/модуль/событие в ту же секунду — "
                     f"разные зоны или уровни одного модуля, не копии): {len(sibl)}")
    chains = getattr(collect, "last_chains", None) or {}
    if chains:
        n, stops, silent = passed_but_not_sent(chains)
        if n:
            lines.append(f"Прошли контекст (ALLOWED/MASTER), но не отправлены: {n} карточек. Где остановились: "
                         + " · ".join(f"{k} {v}" for k, v in stops.most_common(6)))
            if silent:
                lines.append(f"⚠️ Без решения после прохода (проверить лог отправки): {len(silent)} — "
                             + "; ".join(silent[:5]))
    pv = Counter(r["proxy"] for r in blocked)
    lines.append("3H proxy блокировок: " + " · ".join(f"{k} {v}" for k, v in pv.most_common()))
    lines.append("Полные строки — в файле CSV.")
    return "\n".join(lines)


def to_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in COLUMNS})
    return buf.getvalue().encode("utf-8-sig")


def build(days: int = 7, *, now=None) -> tuple[str, bytes, int]:
    rows = collect(days, now=now)
    return summary(rows, days), to_csv(rows), len(rows)
