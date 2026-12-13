"""Итог закрытой свечи H4 для модулей H4 Open Sweep и H4 Open Drive (Stage93).

После закрытия свечи H4 Лондона (13:00 Амстердам) и Нью-Йорка (17:00) — одно
сообщение по всем парам: линия открытия, где свеча закрылась относительно
линии (направление), что увидел каждый модуль и чем закончились входы.

Только чтение: решения модулей не меняются. Те же функции evaluate_window /
sweep_watch / evaluate_drive (apply_filters=False) и журналы модулей.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config as cfg
import h4_open_drive as drive
import h4_open_sweep as sweep
from analysis import closed_candles
from h4_open_sweep import AMSTERDAM, _dt, _final_m15, _window_ctx, fmt, session_opens_between

log = logging.getLogger("fxbot.h4_open_report")
HEADER = "📋 H4 ОТКРЫТИЕ · ИТОГ СВЕЧИ"
_SKIP = {"h1_not_aligned": "H1 не по направлению", "h1_against": "H1 против", "h4_against": "H4 против",
         "stop_too_wide": "стоп шире 1 ATR", "news": "новости", "late": "найден поздно",
         "moved": "цена ушла до отправки", "observe": "режим наблюдения",
         "drive_open_opposite": "против открытой сделки Drive",
         "sweep_open_opposite": "против открытой сделки Sweep"}
_RES = {"SL": "стоп ❌", "TP2": "TP2 🎯", "TP1_BE": "TP1 ✅, остаток в безубыток", "TIMEOUT": "закрыто по времени"}


def _c(name: str, default):
    return getattr(cfg, name, default)


def _arrow(side: str) -> str:
    return "↑" if side == "LONG" else "↓"


def _trade(module_state: dict, key: str, decision: str) -> str:
    """How the module's own entry on this candle went (from its journal)."""
    for r in reversed(module_state.get("results", [])):
        if r.get("key") == key:
            rr = f" {r['r']:+.2f}R" if isinstance(r.get("r"), (int, float)) else ""
            return _RES.get(r["result"], r["result"]) + rr
    item = (module_state.get("active") or {}).get(key)
    if item:
        o = item.get("outcome") or {}
        return "TP1 ✅, остаток в работе" if o.get("tp1") else "сделка открыта"
    if decision.startswith("skip:"):
        return "вход отсеян: " + _SKIP.get(decision[5:], decision[5:])
    if decision in _SKIP:
        return "без карточки: " + _SKIP[decision]
    return "карточка отправлена" if decision == "sent" else ""


def _sweep_line(symbol, m15, h1, h4, t0, st) -> str:
    key = f"{symbol}|{t0.isoformat()}"
    e, _ = sweep.evaluate_window(symbol, m15, h1, h4, t0, None, apply_filters=False)
    if e is not None:
        s = e["symbol"]
        what = "покупка" if e["side"] == "LONG" else "продажа"
        tail = _trade(st, key, str((st.get("sent") or {}).get(key, "")))
        return (f"Open Sweep {_arrow(e['side'])}: снят {'минимум' if e['side'] == 'LONG' else 'максимум'} "
                f"{fmt(s, e['sweep_price'])} → разворот, {what} {fmt(s, e['entry'])}" + (f" · {tail}" if tail else ""))
    w = sweep.sweep_watch(symbol, m15, h1, h4, t0)
    if w is not None and drive.claims_move(symbol, m15, h1, h4, t0, w["side"])[0]:
        w = None      # the "swept" side is Drive's own drive (same rule as the live ⏳ card)
    # DONE = a reversal close exists but the entry could not be built (no
    # previous H4 / bad risk): "разворота не было" would be false there.
    if w is not None and w["state"] != "DONE" and \
            w["sweep_depth_atr"] >= float(_c("H4OS_WAIT_MIN_SWEEP_ATR", 0.25)):
        return (f"Open Sweep {_arrow(w['side'])}: снят {'минимум' if w['side'] == 'LONG' else 'максимум'} "
                f"{fmt(symbol, w['sweep_price'])}, разворота не было")
    return ""


def _drive_line(symbol, m15, h1, h4, t0, st) -> str:
    key = f"{symbol}|{t0.isoformat()}"
    e, _ = drive.evaluate_drive(symbol, m15, h1, h4, t0, None, apply_filters=False)
    if e is None:
        return ""
    head = f"Open Drive {_arrow(e['side'])}: рывок {e['drive_atr']:.1f} ATR"
    if e["state"] == "CANCEL":
        return head + ", вернулся к линии — ложный"
    if e["state"] in ("EXPIRED", "WAIT"):
        return head + ", линия удержана, входа не было"
    tail = _trade(st, key, str((st.get("sent") or {}).get(key + "|entry", "")))
    what = "покупка" if e["side"] == "LONG" else "продажа"
    return head + f" удержан → {what} {fmt(symbol, e['entry'])}" + (f" · {tail}" if tail else "")


def build_report(market: dict, t0: datetime) -> str:
    """Text for the session H4 candle that opened at t0 (must be closed)."""
    end = t0 + timedelta(hours=4)
    sweep_st, drive_st = sweep._load(), drive._load()
    pairs = list(dict.fromkeys(list(_c("H4OS_PAIRS", None) or cfg.PAIRS) + list(_c("H4OD_PAIRS", None) or cfg.PAIRS)))
    local = lambda d: d.astimezone(AMSTERDAM).strftime("%H:%M")
    lines = [f"{HEADER} {local(t0)}–{local(end)} ({sweep._sessions().get(t0.hour, '')})"]
    quiet, n_entries, n_false = [], 0, 0
    for symbol in pairs:
        by = market.get(symbol) or {}
        m15 = _final_m15(by)
        h1 = closed_candles(by.get("H1") or [], 60)
        h4 = closed_candles(by.get("H4") or [], 240)
        ctx, why = _window_ctx(m15, h1, t0)
        candle = [b for b in m15 if (d := _dt(b.dt)) and t0 <= d < end]
        if ctx is None:
            if why == "open_gap":
                quiet.append(f"{symbol} — гэп на открытии, свеча пропущена")
            else:
                quiet.append(f"{symbol} — нет данных")
            continue
        _, _, av, line = ctx
        # Stage95: the candle must be complete for THIS pair too - the report
        # is released when one pair is final, another may still lag a bar.
        if not candle or _dt(candle[-1].dt) < end - timedelta(minutes=15):
            quiet.append(f"{symbol} — свеча H4 в данных ещё не полная")
            continue
        close = candle[-1].close
        move = (close - line) / av
        arrow = "↑" if move > 0.05 else "↓" if move < -0.05 else "→"
        head = f"{symbol} · линия {fmt(symbol, line)} · закрытие {move:+.1f} ATR {arrow}"
        parts = [x for x in (_drive_line(symbol, m15, h1, h4, t0, drive_st),
                             _sweep_line(symbol, m15, h1, h4, t0, sweep_st)) if x]
        if not parts:
            quiet.append(head + " · сетапов нет")
            continue
        # Stage95: count only entries that really went out as cards (a filtered
        # setup also prints "→", but no one was told to enter).
        key = f"{symbol}|{t0.isoformat()}"
        n_entries += int((sweep_st.get("sent") or {}).get(key) == "sent")
        n_entries += int((drive_st.get("sent") or {}).get(key + "|entry") == "sent")
        n_false += sum(1 for x in parts if "ложный" in x)
        lines.append(head)
        lines += ["   " + x for x in parts]
    if quiet:
        lines += quiet
    lines.append("")
    lines.append(f"Итого: входов отправлено {n_entries} · ложных рывков {n_false}. "
                 "Закрытие = где свеча H4 закрылась от линии открытия.")
    return "\n".join(lines)


# ───────────────────────────── отправка ─────────────────────────────
def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "h4_open_report_state.json"


def _load() -> dict:
    try:
        d = json.loads(_path().read_text())
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(d: dict) -> None:
    p = _path(); p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_suffix(".tmp"); t.write_text(json.dumps(d, ensure_ascii=False)); t.replace(p)


def due_reports(market: dict, now: datetime | None = None) -> list[tuple[str, str]]:
    """(t0 iso, text) for session H4 candles that closed in the last
    H4OPEN_REPORT_MAX_LATE_MINUTES and were not reported yet."""
    if not _c("H4_OPEN_REPORT_ENABLED", True):
        return []
    now = now or datetime.now(timezone.utc)
    late = timedelta(minutes=float(_c("H4OPEN_REPORT_MAX_LATE_MINUTES", 60)))
    done = _load().get("sent", [])
    out = []
    for t0 in session_opens_between(now - timedelta(hours=4) - late, now - timedelta(hours=4)):
        if t0.isoformat() in done:
            continue
        # The candle's last M15 must be final in the data, otherwise wait a scan.
        any_final = any((lambda bars: bars and _dt(bars[-1].dt) >= t0 + timedelta(hours=4) - timedelta(minutes=15))(
            _final_m15(market.get(p) or {})) for p in (_c("H4OS_PAIRS", None) or cfg.PAIRS))
        if not any_final:
            continue
        try:
            out.append((t0.isoformat(), build_report(market, t0)))
        except Exception:
            log.exception("H4OPEN_REPORT_FAILED t0=%s", t0.isoformat())
    return out


def mark_sent(t0_iso: str) -> None:
    st = _load()
    st["sent"] = (st.get("sent", []) + [t0_iso])[-60:]
    _save(st)
