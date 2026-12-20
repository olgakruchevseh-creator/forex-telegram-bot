"""H4 OPEN DRIVE — рывок от линии открытия H4, удержание и вход по продолжению на M15.

Пара к модулю H4 Open Sweep (h4_open_sweep.py). Sweep ловит ложный уход за
линию и разворот; Drive — настоящий уход от линии, который держится.

Правила (LONG, SHORT — зеркально). Все свечи — закрытые M15.
 1. Линия = цена открытия свечи H4 Лондона / Нью-Йорка (те же сессии, что у
    Sweep: H4OS_SESSIONS_UTC). Гэп на открытии > H4OD_MAX_GAP_ATR × ATR(H1) —
    свеча пропускается.
 2. Рывок: в первые H4OD_DRIVE_MINUTES (60) минут M15 закрывается выше линии
    минимум на H4OD_MIN_DRIVE_ATR (0.5) × ATR(H1). До этого цена НЕ снимала
    противоположную сторону: минимум не уходил под линию на H4OS_MIN_SWEEP_ATR
    (0.1 ATR). Иначе это территория Sweep, а не Drive.
    → карточка «⏳ ЖДЁМ» (направление есть, входа ещё нет).
 3. Удержание: после максимума рывка — откат минимум на H4OD_MIN_PULLBACK
    (25 %) рывка, и минимум отката НЕ касается линии.
    Касание линии до входа → «❌ Отменено: рывок ложный».
 4. Вход: M15 закрывается выше максимума предыдущей M15 (бычья свеча) —
    продолжение. Вход по закрытию. Окно — первые H4OD_WINDOW_MINUTES (120).
    Окно закрылось без входа и без касания линии → «⌛ без входа».
 5. Стоп: за минимумом отката + спред + H4OD_STOP_BUFFER_ATR × ATR(H1).
    Стоп шире H4OD_MAX_STOP_ATR × ATR(H1) — вход пропускается.
 6. Цели как у Sweep: TP1 = 1R (половина, стоп в безубыток),
    TP2 = 1.618 прошлой H4, если она дальше TP1 + 0.5R, иначе 2R.
 7. Фильтры направления (на закрытии свечи рывка): H1 по направлению
    (H4OD_H1_FILTER), H4 не против. Новости HIGH ±30 мин от входа — нет входа.

Одна функция evaluate_drive() используется и в живом скане, и в бэктесте.
Решение принимается по первому событию в окне, поэтому новые свечи не меняют
уже найденный рывок, откат или вход (без перерисовки).
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config as cfg
from analysis import Candle, atr, closed_candles
from h4_open_sweep import (AMSTERDAM, REASON_RU, RESULT_RU, _bias, _bias_word, _dt, _final_m15,
                           _entry_block, close_note, with_costs, _h1_upto, _local, _news_hit, _prev_h4, _sessions, _summary, fmt,
                           pip_size, session_opens_between, side_ru, simulate, spread_price, targets, price_moved,
                           why_no_entry, hours_label)

log = logging.getLogger("fxbot.h4_open_drive")
HEADER = "🚀 H4 OPEN DRIVE"
_PENDING_CARDS: dict[str, tuple[dict, list[Candle]]] = {}
_SKIP_LOGGED: set[str] = set()



def _sess(e: dict) -> str:
    """Stage120: «14:00 (Нью-Йорк)» читалось как время Нью-Йорка; это сессия, время — по Амстердаму."""
    if getattr(cfg, "STAGE120_WHITE_TEXT_POLISH", True):
        return f" · сессия {e['session']}"
    return f" ({e['session']})"

def _c(name: str, default):
    return getattr(cfg, name, default)


# ───────────────────────────── ядро ─────────────────────────────
def find_drive(window: list[Candle], line: float, drive_need: float, counter_max: float,
               n_drive: int) -> dict | None:
    """First M15 (index < n_drive) that closes drive_need away from the line
    while the opposite side has NOT been swept by counter_max."""
    for k in range(min(n_drive, len(window))):
        part = window[:k + 1]
        lo = min(b.low for b in part)
        hi = max(b.high for b in part)
        c = window[k].close
        if c - line >= drive_need and lo > line - counter_max:
            return {"side": "LONG", "k": k}
        if line - c >= drive_need and hi < line + counter_max:
            return {"side": "SHORT", "k": k}
        # Both sides already taken: a sweep, not a drive (Sweep module's job).
        if lo <= line - counter_max and hi >= line + counter_max:
            return None
    return None


def follow_drive(window: list[Candle], line: float, side: str, k: int, cancel_buf: float,
                 min_pullback: float) -> dict:
    """What happened after the drive bar k, bar by bar, first event wins.

    Returns {"state": WAIT|CANCEL|EXPIRED|ENTRY, ...}. ENTRY carries
    j (trigger index), extreme_i/extreme (drive extreme before the pullback)
    and pull_i/pull (pullback extreme)."""
    w = 1 if side == "LONG" else -1
    for j in range(k + 1, len(window)):
        bar = window[j]
        # Return to the line (touch counts) before the entry = false drive.
        if (bar.low <= line + cancel_buf) if w > 0 else (bar.high >= line - cancel_buf):
            return {"state": "CANCEL", "j": j}
        seg = range(k, j)
        if w > 0:
            hx = max(seg, key=lambda i: (window[i].high, i))   # latest drive high
            ext = window[hx].high
        else:
            hx = max(seg, key=lambda i: (-window[i].low, i))
            ext = window[hx].low
        pull_bars = list(range(hx + 1, j))
        if not pull_bars:
            continue
        if w > 0:
            pi = min(pull_bars, key=lambda i: window[i].low)
            pull = window[pi].low
        else:
            pi = max(pull_bars, key=lambda i: window[i].high)
            pull = window[pi].high
        drive_size = (ext - line) * w
        depth = (ext - pull) * w
        if drive_size <= 0 or depth < min_pullback * drive_size:
            continue
        prev = window[j - 1]
        resumed = (bar.close > prev.high and bar.close > bar.open) if w > 0 else \
                  (bar.close < prev.low and bar.close < bar.open)
        if resumed:
            return {"state": "ENTRY", "j": j, "extreme_i": hx, "extreme": ext,
                    "pull_i": pi, "pull": pull, "pullback_frac": depth / drive_size}
    return {"state": "WAIT"}


def evaluate_drive(symbol: str, m15: list[Candle], h1: list[Candle], h4: list[Candle],
                   t0: datetime, events=None, *, apply_filters: bool = True) -> tuple[dict | None, str]:
    """Evaluate ONE session H4 candle. Returns (info, reason).

    info is None until a drive exists. info["state"] tells WAIT / CANCEL /
    EXPIRED / ENTRY. reason "ok" = passes filters; otherwise the first reject.
    With apply_filters=False the rejects are only reported (backtest)."""
    if t0.hour not in _sessions():
        return None, "not_session_candle"
    window_min = int(_c("H4OD_WINDOW_MINUTES", 120))
    n_win = max(2, window_min // 15)
    n_drive = max(1, int(_c("H4OD_DRIVE_MINUTES", 60)) // 15)
    idx = {_dt(b.dt): i for i, b in enumerate(m15)}
    i0 = idx.get(t0)
    if i0 is None:
        return None, "no_m15_at_open"
    window = []
    for a, b in enumerate(m15[i0:i0 + n_win]):
        if _dt(b.dt) != t0 + timedelta(minutes=15 * a):
            return None, "m15_gap_in_window"
        window.append(b)
    if i0 == 0 or _dt(m15[i0 - 1].dt) != t0 - timedelta(minutes=15):
        return None, "no_bar_before_open"
    h1_before = _h1_upto(h1, t0)
    if len(h1_before) < 20:
        return None, "not_enough_h1"
    av = atr(h1_before[-60:], int(_c("H4OD_ATR_PERIOD", _c("H4OS_ATR_PERIOD", 14))))
    if not av or av <= 0 or not math.isfinite(av):
        return None, "no_atr"
    line = window[0].open
    if abs(line - m15[i0 - 1].close) > float(_c("H4OD_MAX_GAP_ATR", 0.15)) * av:
        return None, "open_gap"
    counter = float(_c("H4OD_MAX_COUNTER_ATR", _c("H4OS_MIN_SWEEP_ATR", 0.10))) * av
    drv = find_drive(window, line, float(_c("H4OD_MIN_DRIVE_ATR", 0.5)) * av, counter, n_drive)
    if drv is None:
        return None, ("no_drive" if len(window) >= n_drive else "waiting")
    side, k = drv["side"], drv["k"]
    wanted = 1 if side == "LONG" else -1
    dbar = window[k]
    drive_close = _dt(dbar.dt) + timedelta(minutes=15)
    window_end = t0 + timedelta(minutes=15 * n_win)
    fol = follow_drive(window, line, side, k, float(_c("H4OD_CANCEL_BUFFER_ATR", 0.0)) * av,
                       float(_c("H4OD_MIN_PULLBACK", 0.25)))
    state = fol["state"]
    if state == "WAIT" and len(window) >= n_win:
        state = "EXPIRED"
    h1_bias = _bias("H1", _h1_upto(h1, drive_close))
    h4_closed = [b for b in (h4 or []) if (d := _dt(b.dt)) and d + timedelta(hours=4) <= drive_close]
    h4_bias = _bias("H4", h4_closed)
    info = {
        "key": f"{symbol}|{t0.isoformat()}", "symbol": symbol, "side": side, "state": state,
        "t0": t0.isoformat(), "session": _sessions()[t0.hour], "line": line, "atr_h1": av,
        "drive_dt": dbar.dt, "drive_close_utc": drive_close.isoformat(),
        "drive_price": dbar.close, "drive_atr": (dbar.close - line) * wanted / av,
        "drive_pips": (dbar.close - line) * wanted / pip_size(symbol),
        "window_end_utc": window_end.isoformat(),
        "h1_bias": h1_bias, "h4_bias": h4_bias,
    }
    if state == "CANCEL":
        cb = window[fol["j"]]
        info["cancel_dt"] = cb.dt
        info["cancel_close_utc"] = (_dt(cb.dt) + timedelta(minutes=15)).isoformat()
    rejects = []
    mode = str(_c("H4OD_H1_FILTER", "strict")).lower()
    if mode == "strict" and h1_bias != wanted:
        rejects.append("h1_not_aligned")
    elif mode == "soft" and h1_bias == -wanted:
        rejects.append("h1_against")
    if _c("H4OD_H4_NOT_AGAINST", True) and h4_bias == -wanted:
        rejects.append("h4_against")
    if state == "ENTRY":
        bar = window[fol["j"]]
        trig_close = _dt(bar.dt) + timedelta(minutes=15)
        entry = bar.close
        extreme = min(fol["pull"], bar.low) if wanted > 0 else max(fol["pull"], bar.high)
        buffer = spread_price(symbol) + float(_c("H4OD_STOP_BUFFER_ATR", 0.15)) * av
        stop = extreme - buffer if wanted > 0 else extreme + buffer
        risk = (entry - stop) * wanted
        if risk <= 0:
            return None, "bad_risk"
        prev_h4 = _prev_h4(h4, m15, t0)
        ext = float(_c("H4OD_FIB_EXTENSION", _c("H4OS_FIB_EXTENSION", 1.618)))
        tp1, tp1_src, tp2, tp2_src = targets(entry, risk, wanted, prev_h4, ext, tp1_from_prev=False)
        p_lo, p_hi = prev_h4 if prev_h4 is not None else (None, None)
        news = _news_hit(symbol, events, trig_close)
        info.update({
            "trigger_dt": bar.dt, "trigger_close_utc": trig_close.isoformat(),
            "extreme_dt": window[fol["extreme_i"]].dt, "drive_extreme": fol["extreme"],
            "pull_dt": window[fol["pull_i"]].dt, "pull_price": fol["pull"],
            "pullback_frac": fol["pullback_frac"],
            "hold_atr": (fol["pull"] - line) * wanted / av,
            "entry": entry, "stop": stop, "risk": risk, "risk_atr": risk / av,
            "tp1": tp1, "tp1_src": tp1_src, "tp2": tp2, "tp2_src": tp2_src,
            "rr_tp2": (tp2 - entry) * wanted / risk,
            "prev_h4_low": p_lo, "prev_h4_high": p_hi, "news": news,
            "minutes_from_open": int((trig_close - t0).total_seconds() // 60),
        })
        if risk > float(_c("H4OD_MAX_STOP_ATR", 1.0)) * av:
            rejects.append("stop_too_wide")
        if news:
            rejects.append("news")
    info["rejects"] = rejects
    if rejects and apply_filters:
        return info, rejects[0]
    return info, "ok"


# ───────────────────────────── бэктест ─────────────────────────────
def backtest(symbol: str, m15: list[Candle], h1: list[Candle], h4: list[Candle] | None = None) -> list[dict]:
    if not m15:
        return []
    start, end = _dt(m15[0].dt), _dt(m15[-1].dt)
    hold = float(_c("H4OD_MAX_HOLD_HOURS", 24))
    rows = []
    for t0 in session_opens_between(start + timedelta(hours=4), end):
        info, reason = evaluate_drive(symbol, m15, h1, h4 or [], t0, None, apply_filters=False)
        row = {"symbol": symbol, "t0": t0.isoformat(), "reason": reason, "event": info}
        if info is not None and info["state"] == "ENTRY":
            row["outcome"] = with_costs(info, simulate(info, m15, hold))
        rows.append(row)
    return rows


def backtest_report(rows: list[dict]) -> str:
    if not rows:
        return "Бэктест: нет данных."
    drives = [r for r in rows if r.get("event") is not None]
    if not drives:
        return f"{HEADER} · БЭКТЕСТ\nСвечей H4 Лондон/НЙ: {len(rows)} · рывков не найдено."
    by_state: dict[str, int] = {}
    for r in drives:
        by_state[r["event"]["state"]] = by_state.get(r["event"]["state"], 0) + 1
    aligned = [r for r in drives if not [x for x in r["event"]["rejects"] if x in ("h1_not_aligned", "h1_against", "h4_against")]]
    trades = [r for r in drives if r["event"]["state"] == "ENTRY"]
    filtered = [r for r in trades if not r["event"]["rejects"]]
    pairs = sorted({r["symbol"] for r in rows})
    first = min(r["t0"] for r in rows)[:10]; last = max(r["t0"] for r in rows)[:10]
    pct = lambda a, b: f"{a / b * 100:.0f}%" if b else "—"
    a_cancel = sum(1 for r in aligned if r["event"]["state"] == "CANCEL")
    reasons: dict[str, int] = {}
    for r in trades:
        for x in r["event"]["rejects"]:
            reasons[x] = reasons.get(x, 0) + 1
    names = {"stop_too_wide": "стоп шире лимита", "h1_not_aligned": "H1 не по направлению",
             "h1_against": "H1 против", "h4_against": "H4 против", "news": "новости"}
    lines = [f"{HEADER} · БЭКТЕСТ", f"Период: {first} – {last} · пар: {len(pairs)}",
             f"Свечей H4 Лондон/НЙ: {len(rows)} · рывков: {len(drives)}",
             "Чем закончились рывки: вход {0} · вернулись к линии {1} · окно без входа {2}".format(
                 by_state.get("ENTRY", 0), by_state.get("CANCEL", 0), by_state.get("EXPIRED", 0)),
             f"Ложные рывки (возврат к линии): все {pct(by_state.get('CANCEL', 0), len(drives))} · "
             f"по тренду H1/H4 {pct(a_cancel, len(aligned))}", "",
             "С фильтрами (как в живом модуле):", "  " + _summary(filtered)]
    for sess in _sessions().values():
        lines.append(f"  {sess}: " + _summary([r for r in filtered if r["event"]["session"] == sess]))
    lines += ["", "Без фильтров (все входы):", "  " + _summary(trades)]
    if reasons:
        lines.append("Отсеяно фильтрами: " + ", ".join(f"{names.get(k, k)} {v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])))
    lines += ["", "По парам (с фильтрами):"]
    for p in pairs:
        lines.append(f"  {p}: " + _summary([r for r in filtered if r["symbol"] == p]))
    lines += ["", "Внутри одной M15 сначала считается стоп. Новости в бэктесте не учитываются. "
              "Итог — за вычетом спреда."]
    return "\n".join(lines)


def backtest_csv(rows: list[dict]) -> bytes:
    cols = ["symbol", "t0", "session", "side", "state", "drive_atr", "entry", "stop", "tp1", "tp2",
            "risk_atr", "h1_bias", "h4_bias", "rejects", "result", "r", "closed_dt"]
    out = [",".join(cols)]
    for r in rows:
        e = r.get("event")
        if not e:
            continue
        o = r.get("outcome") or {}
        s = e["symbol"]
        num = lambda k: fmt(s, e[k]) if k in e else ""
        vals = [s, e["t0"], e["session"], e["side"], e["state"], f"{e['drive_atr']:.2f}",
                num("entry"), num("stop"), num("tp1"), num("tp2"),
                f"{e['risk_atr']:.2f}" if "risk_atr" in e else "", str(e["h1_bias"]), str(e["h4_bias"]),
                "|".join(e["rejects"]), o.get("result", ""), "" if o.get("r") is None else str(o.get("r")),
                o.get("closed_dt", "")]
        out.append(",".join(v.replace(",", ";") for v in vals))
    return ("\n".join(out) + "\n").encode("utf-8")


# ───────────────────────────── тексты ─────────────────────────────
def _hm(iso: str) -> str:
    d = _dt(iso)
    return d.astimezone(AMSTERDAM).strftime("%H:%M") if d else "?"


def _head(e: dict) -> str:
    return f"💱 {e['symbol']} · свеча H4 {_hm(e['t0'])}{_sess(e)} · линия {fmt(e['symbol'], e['line'])}"


def _drive_line(e: dict) -> str:
    sign = "+" if e["side"] == "LONG" else "−"
    return f"🚀 Рывок {'вверх' if e['side'] == 'LONG' else 'вниз'}: {sign}{e['drive_pips']:.0f} п. ({e['drive_atr']:.2f} ATR)"


def _trend_line(e: dict) -> str:
    return f"Тренд H1: {_bias_word(e['h1_bias'])} · H4: {_bias_word(e['h4_bias'])}"


def format_wait(e: dict) -> str:
    s = e["symbol"]; long_ = e["side"] == "LONG"
    lines = [
        f"{HEADER} · ⏳ ЖДЁМ {'ПОКУПКУ' if long_ else 'ПРОДАЖУ'}",
        _head(e),
        _drive_line(e),
        f"Направление {'вверх' if long_ else 'вниз'}, пока цена держится {'над' if long_ else 'под'} линией.",
        f"Вход — после отката, который не дойдёт до {fmt(s, e['line'])}, и закрытия M15 "
        f"{'выше' if long_ else 'ниже'} прошлой.",
        f"❌ Отмена: возврат к {fmt(s, e['line'])} · окно до {_hm(e['window_end_utc'])}",
        _trend_line(e),
    ]
    if _c("H4OD_TEST_LABEL", True):
        lines.append("🧪 Новый модуль — проверяем на демо · это ещё не вход")
    return "\n".join(lines)


def format_entry(e: dict) -> str:
    s = e["symbol"]; long_ = e["side"] == "LONG"
    pip = pip_size(s)
    lines = [
        f"{HEADER} · {'ПОКУПКА 🟢' if long_ else 'ПРОДАЖА 🔴'}",
        _head(e),
        _drive_line(e) + f", откат {e['pullback_frac'] * 100:.0f}% не дошёл до линии ✅",
        "",
        f"▶️ Вход: {fmt(s, e['entry'])} (закрытие M15 {_hm(e['trigger_close_utc'])})",
        f"⛔ Стоп: {fmt(s, e['stop'])} · {e['risk'] / pip:.1f} п. · {e['risk_atr']:.2f} ATR",
        f"🎯 TP1: {fmt(s, e['tp1'])} ({e['tp1_src']}) — половину закрыть, стоп в безубыток",
        f"🎯 TP2: {fmt(s, e['tp2'])} ({e['tp2_src']}) · 1:{e['rr_tp2']:.1f}",
        "",
        _trend_line(e),
        f"Новости ±{int(_c('H4OS_NEWS_MINUTES', 30))} мин: "
        + ("нет важных" if e.get("news_checked", True) else "календарь недоступен"),
    ]
    if _c("H4OD_TEST_LABEL", True):
        lines.append("🧪 Новый модуль — проверяем на демо")
    lines.append("🕐 " + _local(e["trigger_close_utc"]) + " (Europe/Amsterdam) · M15 закрыта")
    return "\n".join(lines)


def format_resolution(e: dict) -> str:
    s = e["symbol"]; long_ = e["side"] == "LONG"
    side = "ПОКУПКА" if long_ else "ПРОДАЖА"
    if e["state"] == "CANCEL":
        tail = ""
        if _c("H4_OPEN_SWEEP_ENABLED", True):
            tail = f"\nСмотрим H4 Open Sweep: возможен разворот {'вниз' if long_ else 'вверх'}."
        return (f"{HEADER} · {s} · ❌ ОТМЕНЕНО ({side})\n"
                f"Цена вернулась к линии {fmt(s, e['line'])} в {_hm(e['cancel_close_utc'])} — рывок ложный.{tail}")
    return (f"{HEADER} · {s} · ⌛ БЕЗ ВХОДА ({side})\n"
            f"Окно {hours_label(_c('H4OD_WINDOW_MINUTES', 120))} закрылось: линия {fmt(s, e['line'])} удержана, но сигнала продолжения не было.\n"
            f"Направление {'вверх' if long_ else 'вниз'} в силе, пока цена {'над' if long_ else 'под'} линией.")


# ───────────────────────────── картинка ─────────────────────────────

def _white_drive(e: dict, bars: list, entry_mode: bool):
    import white_card
    s = e["symbol"]; long_ = e["side"] == "LONG"
    t0 = _dt(e["t0"])
    i_open = next((i for i, b in enumerate(bars) if _dt(b.dt) == t0), 0)
    idx = {b.dt: i for i, b in enumerate(bars)}
    n_win = int(_c("H4OD_WINDOW_MINUTES", 120)) // 15
    extra = 0
    if not entry_mode and bars and e.get("window_end_utc"):
        left = _dt(e["window_end_utc"]) - (_dt(bars[-1].dt) + timedelta(minutes=15))
        extra = max(0, int(left.total_seconds() // 900)) + 1
    vlines = [{"index": i_open, "color": white_card.AMBER_T, "label": "открытие H4"}]
    if i_open + n_win < len(bars) + extra:
        vlines.append({"index": i_open + n_win, "color": "#8a8a8a", "label": "конец окна"})
    lines = [{"price": e["line"], "color": white_card.AMBER_T,
              "label": "открытие H4" if entry_mode else "отмена · открытие H4"}]
    di = idx.get(e.get("drive_dt"), i_open)
    legs = [{"i0": i_open, "p0": e["line"], "i1": di, "p1": e["drive_price"],
             "color": white_card.side_color(e["side"]), "width": 4}]
    dots = [{"index": di, "price": e["drive_price"], "color": white_card.side_color(e["side"]), "text": "рывок",
             "below": not long_}]
    marks = []
    if e.get("pull_dt") and e.get("pull_price") is not None:
        dots.append({"index": idx.get(e["pull_dt"], di), "price": e["pull_price"], "color": white_card.BLUE,
                     "text": "откат", "below": long_})
    if entry_mode:
        lines += [{"price": e["entry"], "color": white_card.INK, "style": "solid", "label": "вход"},
                  {"price": e["stop"], "color": white_card.RED, "label": "стоп"},
                  {"price": e["tp1"], "color": white_card.GREEN_T, "label": "TP1"},
                  {"price": e["tp2"], "color": white_card.GREEN_T, "label": "TP2"}]
        ti = idx.get(e.get("trigger_dt"), len(bars) - 1)
        marks.append(white_card.arrow_mark(bars, e["side"], f"вход → {white_card.ru_side(e['side'])}", ti))
    return white_card.candle_chart(s, bars, "M15", lines=lines, vlines=vlines, legs=legs, dots=dots, marks=marks,
                                   extra_slots=extra, name=f"h4od_{s.replace('/', '')}.png")

def render_chart(e: dict, m15: list[Candle]) -> io.BytesIO:
    from PIL import Image, ImageDraw, ImageFont
    s = e["symbol"]; long_ = e["side"] == "LONG"; w = 1 if long_ else -1
    entry_mode = e["state"] == "ENTRY"
    t0 = _dt(e["t0"])
    anchor = _dt(e["trigger_close_utc"] if entry_mode else e["drive_close_utc"])
    before = [b for b in m15 if (d := _dt(b.dt)) and t0 - timedelta(hours=3) <= d < t0]
    after = [b for b in m15 if (d := _dt(b.dt)) and t0 <= d < anchor + timedelta(hours=4)]
    bars = (before + after)[-60:]
    import white_card
    if white_card.native_all() and bars:  # Stage120: родной белый график
        return _white_drive(e, bars, entry_mode)
    W, H = 1200, 760
    im = Image.new("RGB", (W, H), "#10131d"); d = ImageDraw.Draw(im, "RGBA")
    try:
        path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        bold = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        f_big = ImageFont.truetype(bold, 24); f = ImageFont.truetype(path, 17); f_s = ImageFont.truetype(path, 14)
    except OSError:
        f_big = f = f_s = ImageFont.load_default()
    L, R, T, B = 70, 1010, 92, 660
    vals = [v for c in bars for v in (c.low, c.high)] + [e["line"]]
    if entry_mode:
        vals += [e["stop"], e["tp1"], e["tp2"]]
    lo, hi = min(vals), max(vals); pad = (hi - lo) * 0.06 or 1e-4; lo -= pad; hi += pad
    # ⏳ card: keep empty slots up to the end of the 2-hour window, so the
    # reader sees how much time is left for the pullback and the entry.
    extra = 0
    if not entry_mode and bars:
        left = _dt(e["window_end_utc"]) - (_dt(bars[-1].dt) + timedelta(minutes=15))
        extra = max(0, int(left.total_seconds() // 900)) + 1
    n = max(1, len(bars) + extra); step = (R - L) / n
    x = lambda i: L + step * (i + 0.5)
    y = lambda p: B - (p - lo) / (hi - lo) * (B - T)
    for k in range(6):
        yy = T + k * (B - T) / 5
        d.line((L, yy, R, yy), fill="#293143")
        d.text((R + 8, yy - 8), fmt(s, hi - k * (hi - lo) / 5), fill="#9aa4b5", font=f_s)
    idx = {b.dt: i for i, b in enumerate(bars)}
    i_open = next((i for i, b in enumerate(bars) if _dt(b.dt) == t0), 0)
    i_drive = idx.get(e["drive_dt"], i_open)
    x_open = x(i_open) - step / 2
    n_win = int(_c("H4OD_WINDOW_MINUTES", 120)) // 15
    n_drive = int(_c("H4OD_DRIVE_MINUTES", 60)) // 15
    d.rectangle((x_open, T, min(R, x_open + step * n_win), B), fill="#ffffff0b")
    d.rectangle((x_open, T, min(R, x_open + step * n_drive), B), fill="#ffffff08")
    d.text((x_open + 6, T + 4), f"окно {hours_label(_c('H4OD_WINDOW_MINUTES', 120))} · рывок — в течение {hours_label(_c('H4OD_DRIVE_MINUTES', 60))}", fill="#9aa4b5", font=f_s)
    yl = y(e["line"])
    # "Hold zone": the side of the line price must stay on.
    if not entry_mode:
        y_far = T if long_ else B
        d.rectangle((x_open, min(yl, y_far), R, max(yl, y_far)),
                    fill="#37d67a10" if long_ else "#ff5c6c10")
    xe = x(idx.get(e.get("trigger_dt", ""), len(bars) - 1))
    if entry_mode:
        def box(p1, p2, fill, outline):
            y1, y2 = sorted((y(p1), y(p2)))
            d.rectangle((xe, y1, R, y2), fill=fill, outline=outline)
        box(e["entry"], e["stop"], "#ff5c6c33", "#ff5c6c88")
        box(e["entry"], e["tp1"], "#37d67a2e", "#37d67a88")
        box(e["tp1"], e["tp2"], "#37d67a18", "#37d67a66")
    xx = x_open
    while xx < R:
        d.line((xx, yl, min(R, xx + 12), yl), fill="#f4dc4b", width=2); xx += 20
    d.line((x_open, T, x_open, B), fill="#f4dc4b66", width=1)
    cw = max(3, step * 0.6)
    for i, c in enumerate(bars):
        col = "#37d67a" if c.close >= c.open else "#ff5c6c"
        if i < i_open:
            col += "77"
        d.line((x(i), y(c.high), x(i), y(c.low)), fill=col, width=2)
        a, b = y(c.open), y(c.close)
        d.rectangle((x(i) - cw / 2, min(a, b), x(i) + cw / 2, max(a, b) + 1), fill=col)
    # Drive arrow left of the open, from the line to the drive close; the
    # drive bar gets a white outline so the arrow and the bar read together.
    dx, dy = x(i_drive), y(e["drive_price"])
    d.rectangle((dx - cw / 2 - 3, min(y(bars[i_drive].open), dy) - 3 if bars else dy,
                 dx + cw / 2 + 3, max(y(bars[i_drive].open), dy) + 3 if bars else dy),
                outline="#ffffff", width=2)
    ax = x_open - step * 0.5
    d.line((ax, yl, ax, dy), fill="#ffffff", width=3)
    d.line((ax, dy, dx - cw / 2 - 3, dy), fill="#ffffff88", width=1)
    d.polygon([(ax - 7, dy + 10 * w), (ax + 7, dy + 10 * w), (ax, dy)], fill="#ffffff")
    lab = f"рывок {e['drive_atr']:.2f} ATR"
    d.rounded_rectangle((ax - d.textlength(lab, font=f_s) - 18, (yl + dy) / 2 - 11, ax - 6, (yl + dy) / 2 + 11),
                        radius=5, fill="#161b27ee")
    d.text((ax - d.textlength(lab, font=f_s) - 12, (yl + dy) / 2 - 8), lab, fill="#ffffff", font=f_s)
    if entry_mode:
        px, py = x(idx.get(e["pull_dt"], i_drive)), y(e["pull_price"])
        d.ellipse((px - 9, py - 9, px + 9, py + 9), outline="#7fb2ff", width=3)
        ey = y(e["entry"])
        d.ellipse((xe - 8, ey - 8, xe + 8, ey + 8), fill="#42e889" if long_ else "#ff6575", outline="#ffffff", width=2)

    def label(price: float, text: str, color: str):
        yy = y(price); tw = d.textlength(text, font=f_s)
        d.rounded_rectangle((R - tw - 16, yy - 11, R - 2, yy + 11), radius=5, fill="#161b27ee", outline=color, width=2)
        d.text((R - tw - 9, yy - 8), text, fill=color, font=f_s)

    if entry_mode:
        label(e["tp2"], f"TP2 {fmt(s, e['tp2'])}", "#37d67a")
        label(e["tp1"], f"TP1 {fmt(s, e['tp1'])}", "#37d67a")
        label(e["entry"], f"Вход {fmt(s, e['entry'])}", "#ffffff")
        label(e["stop"], f"Стоп {fmt(s, e['stop'])}", "#ff5c6c")
    else:
        label(e["line"], f"Отмена {fmt(s, e['line'])}", "#f4dc4b")
        xw = min(R, x_open + step * n_win)
        d.line((xw, T, xw, B), fill="#9aa4b588", width=1)
        d.text((xw - d.textlength("конец окна", font=f_s) - 6, B - 22), "конец окна", fill="#9aa4b5", font=f_s)
    # The line label goes on the side away from the drive.
    d.text((L + 4, yl + 4 if long_ else yl - 22), f"открытие H4 {fmt(s, e['line'])}", fill="#f4dc4b", font=f_s)
    t0_local = t0.astimezone(AMSTERDAM).strftime("%d.%m %H:%M")
    d.text((L, 24), f"{s} · H4 OPEN DRIVE · M15", fill="#f1f5fb", font=f_big)
    d.text((L, 58), f"свеча H4 {t0_local}{_sess(e)} · тренд H1 {_bias_word(e['h1_bias'])}",
           fill="#aeb7c6", font=f)
    if entry_mode:
        plaque, pc = ("ПОКУПКА ↑", "#37d67a") if long_ else ("ПРОДАЖА ↓", "#ff5c6c")
    else:
        plaque, pc = ("ЖДЁМ ↑" if long_ else "ЖДЁМ ↓"), "#f4dc4b"
    tw = d.textlength(plaque, font=f_big)
    d.rounded_rectangle((W - 30 - tw - 24, 20, W - 30, 58), radius=9, fill="#161b27", outline=pc, width=3)
    d.text((W - 30 - tw - 12, 25), plaque, fill=pc, font=f_big)
    if entry_mode:
        foot = (f"Откат {e['pullback_frac'] * 100:.0f}% · линия удержана · риск {e['risk_atr']:.2f} ATR · "
                f"TP1 = {e['tp1_src']} · TP2 1:{e['rr_tp2']:.1f}")
        legend = "Жёлтый пунктир — открытие H4 · синий круг — откат, не дошедший до линии · закрытые M15"
    else:
        foot = f"Вход после отката, если цена удержится {'над' if long_ else 'под'} линией"
        legend = "Жёлтый пунктир — открытие H4 и уровень отмены · закрытые M15"
    d.text((L, 680), foot, fill="#f1f5fb", font=f)
    d.text((L, 712), legend, fill="#9aa4b5", font=f_s)
    out = io.BytesIO(); out.name = f"h4od_{s.replace('/', '')}_{e['side']}_{e['state']}.png"
    im.save(out, "PNG"); out.seek(0)
    return out


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not _c("H4OD_CHART_IMAGES", True):
        return None
    try:
        return render_chart(card[0], card[1])
    except Exception:
        log.exception("H4OD_CHART_FAILED")
        return None


# ───────────────────────────── состояние ─────────────────────────────
def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "h4_open_drive_state.json"


def _load() -> dict:
    try:
        d = json.loads(_path().read_text())
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(d: dict) -> None:
    p = _path(); p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_suffix(".tmp"); t.write_text(json.dumps(d, ensure_ascii=False, indent=1)); t.replace(p)


def _digest(text: str) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()[:20]


def spoke(symbol: str, t0_iso: str) -> bool:
    """Stage95: Drive delivered (or is about to deliver) a ⏳ / entry card on
    this H4 candle."""
    key = f"{symbol}|{t0_iso}"
    st = _load()
    sent = st.get("sent") or {}
    if sent.get(key + "|wait") == "sent" or sent.get(key + "|entry") == "sent":
        return True
    return any(((v or {}).get("event") or {}).get("key") == key for v in (st.get("pending") or {}).values())


def claims_move(symbol: str, m15: list[Candle], h1: list[Candle], h4: list[Candle],
                t0: datetime, sweep_side: str, now: datetime | None = None) -> tuple[bool, dict | None]:
    """Stage95: does Drive own the move that Sweep sees as a swept line?

    (claims, drive_info). Drive owns it only while the drive is alive (not
    ❌ CANCEL) AND Drive speaks about it: a ⏳/entry card was sent or is
    pending, or Drive can still send one (filters pass, send mode, the
    candle is not decided yet). A drive that Drive itself filtered out
    (H1/H4 against it) is NOT owned: a counter-trend push from the line is
    exactly the Sweep setup, and the user saw no Drive card that a Sweep
    card could contradict.
    Stage96: the same holds when Drive stays silent for another reason -
    observe mode, the candle already decided (late / moved / expired), or
    the entry found too late (older than H4OD_MAX_LATE_MINUTES at `now`).
    Before, any drive passing the filters blocked the Sweep ⏳ card even
    when Drive never sent anything about it.
    Drive switched off → never owns anything."""
    if not _c("H4_OPEN_DRIVE_ENABLED", True):
        return False, None
    dv, reason = evaluate_drive(symbol, m15, h1, h4, t0, None, apply_filters=True)
    if dv is None or dv["side"] == sweep_side or dv["state"] == "CANCEL":
        return False, dv
    if spoke(symbol, t0.isoformat()):
        return True, dv
    if reason != "ok" or str(_c("H4_OPEN_DRIVE_MODE", "send")).lower() != "send":
        return False, dv
    if f"{dv['key']}|entry" in (_load().get("sent") or {}):
        return False, dv            # decided without a card (late / moved / expired / skip)
    if dv["state"] == "WAIT":
        return True, dv             # alive: its ⏳ or its entry can still go out
    if dv["state"] == "ENTRY":
        ttl = timedelta(minutes=float(_c("H4OD_MAX_LATE_MINUTES", 20)))
        return (now is None or now - _dt(dv["trigger_close_utc"]) <= ttl), dv
    return False, dv                # EXPIRED: the window is over, Drive sends nothing


def active_side(symbol: str, t0_iso: str) -> str:
    """Side of a delivered, still-open Drive trade on this H4 candle ('' if none).
    Used by Sweep so it never fires the opposite way while Drive is open."""
    item = (_load().get("active") or {}).get(f"{symbol}|{t0_iso}")
    return ((item or {}).get("event") or {}).get("side", "")


# ───────────────────────────── живой скан ─────────────────────────────
def process_market(market: dict, events=None, now: datetime | None = None, *, news_ok: bool = True) -> list[str]:
    """Cards to send: ⏳ wait (drive found), 🟢/🔴 entry. Delivery → mark_delivered(text)."""
    now = now or datetime.now(timezone.utc)
    _PENDING_CARDS.clear()
    state = _load()
    sent = state.setdefault("sent", {}); pending = state.setdefault("pending", {})
    ttl = timedelta(minutes=float(_c("H4OD_MAX_LATE_MINUTES", 20)))
    msgs = []
    for digest, item in list(pending.items()):
        e = (item or {}).get("event") or {}
        kind = (item or {}).get("kind", "entry")
        anchor = _dt(e.get("trigger_close_utc") if kind == "entry" else e.get("drive_close_utc"))
        skey = f"{e.get('key')}|{kind}"
        # Stage94: an undelivered ⏳ card is dropped once the candle is decided
        # (❌ cancel / ⌛ expired / filtered): a retry must not announce a drive
        # that is already dead.
        decided = kind == "wait" and f"{e.get('key')}|entry" in sent
        if not anchor or now - anchor > ttl or skey in sent or decided:
            pending.pop(digest, None)
            if anchor and skey not in sent and not decided:
                log.warning("H4OD_EXPIRED_UNSENT key=%s", skey)
            continue
        bars = _final_m15(market.get(e["symbol"]) or {})
        if kind == "entry":
            # Stage96: a retried entry is re-checked like a new one.
            moved, run = price_moved(e, bars, float(_c("H4OD_MAX_RUN_R", 0.5)))
            if moved:
                pending.pop(digest, None)
                sent[skey] = "moved"
                log.info("H4OD_MOVED key=%s run_r=%.2f retry=1", skey, run)
                continue
            why = _entry_block(e, market, now, retry=True)
            if why:
                pending.pop(digest, None)
                sent[skey] = "skip:" + why
                continue
        text = format_entry(e) if kind == "entry" else format_wait(e)
        msgs.append(text)
        _PENDING_CARDS[text] = (e, bars)
    pkeys = {f"{(v or {}).get('event', {}).get('key')}|{(v or {}).get('kind', 'entry')}" for v in pending.values()}
    window = timedelta(minutes=int(_c("H4OD_WINDOW_MINUTES", 120))) + ttl
    send_mode = str(_c("H4_OPEN_DRIVE_MODE", "send")).lower() == "send"

    def drop_wait(key: str) -> None:
        """Undelivered ⏳ card of a candle that is decided now (entry, ❌, ⌛, skip)."""
        for dg, item in list(pending.items()):
            if (item or {}).get("kind") == "wait" and item["event"].get("key") == key:
                pending.pop(dg, None)
                stale = format_wait(item["event"])
                if stale in msgs:
                    msgs.remove(stale); _PENDING_CARDS.pop(stale, None)
    for symbol in _c("H4OD_PAIRS", None) or cfg.PAIRS:
        try:
            by = market.get(symbol) or {}
            m15 = _final_m15(by)
            h1 = closed_candles(by.get("H1") or [], 60)
            h4 = closed_candles(by.get("H4") or [], 240)
            for t0 in session_opens_between(now - window, now):
                key = f"{symbol}|{t0.isoformat()}"
                wkey, ekey = key + "|wait", key + "|entry"
                if ekey in sent or ekey in pkeys:
                    continue
                e, reason = evaluate_drive(symbol, m15, h1, h4, t0, events)
                if e is None:
                    continue
                if reason != "ok":
                    sent[ekey] = "skip:" + reason
                    drop_wait(key)
                    if key not in _SKIP_LOGGED:
                        _SKIP_LOGGED.add(key)
                        log.info("H4OD_SKIP key=%s side=%s state=%s reason=%s h1=%s",
                                 key, e["side"], e["state"], ",".join(e["rejects"]), e["h1_bias"])
                    continue
                st = e["state"]
                # Stage94: never the opposite way while a delivered H4 Open Sweep
                # trade on this same H4 candle is still open (mirror of Sweep's
                # drive_open_opposite guard).
                if st in ("WAIT", "ENTRY"):
                    try:
                        import h4_open_sweep
                        s_side = h4_open_sweep.active_side(symbol, t0.isoformat())
                    except Exception:
                        s_side = ""
                    if s_side and s_side != e["side"]:
                        sent[ekey] = "skip:sweep_open_opposite"
                        drop_wait(key)
                        log.info("H4OD_SKIP key=%s side=%s reason=sweep_open_opposite", key, e["side"])
                        continue
                # ⏳ wait card: only while the drive is fresh and still unresolved.
                if st == "WAIT" and wkey not in sent and wkey not in pkeys:
                    if now - _dt(e["drive_close_utc"]) > ttl:
                        sent[wkey] = "late"
                    elif not _c("H4OD_WAIT_CARDS", True) or not send_mode:
                        sent[wkey] = "off" if send_mode else "observe"
                        log.info("H4OD_WAIT key=%s side=%s drive_atr=%.2f", key, e["side"], e["drive_atr"])
                    else:
                        text = format_wait(e)
                        pending[_digest(text)] = {"event": e, "kind": "wait"}
                        pkeys.add(wkey); msgs.append(text)
                        _PENDING_CARDS[text] = (e, m15)
                        log.info("H4OD_WAIT_CARD key=%s side=%s drive_atr=%.2f", key, e["side"], e["drive_atr"])
                    continue
                if st in ("CANCEL", "EXPIRED"):
                    sent[ekey] = st.lower()
                    drop_wait(key)
                    log.info("H4OD_%s key=%s side=%s", st, key, e["side"])
                    continue
                if st != "ENTRY":
                    continue
                tc = _dt(e["trigger_close_utc"])
                if now - tc > ttl:
                    sent[ekey] = "late"
                    log.info("H4OD_LATE key=%s trigger_close=%s", key, e["trigger_close_utc"])
                    continue
                moved, run = price_moved(e, m15, float(_c("H4OD_MAX_RUN_R", 0.5)))
                if moved:
                    sent[ekey] = "moved"
                    log.info("H4OD_MOVED key=%s run_r=%.2f", key, run)
                    continue
                why = _entry_block(e, market, now, pending)
                if why:
                    sent[ekey] = "skip:" + why
                    log.info("H4OD_SKIP key=%s side=%s reason=%s", key, e["side"], why)
                    continue
                e["news_checked"] = bool(news_ok)
                if not send_mode:
                    sent[ekey] = "observe"
                    log.info("H4OD_OBSERVE key=%s side=%s entry=%s stop=%s tp1=%s tp2=%s",
                             key, e["side"], e["entry"], e["stop"], e["tp1"], e["tp2"])
                    continue
                # An undelivered wait card is superseded by the entry itself.
                drop_wait(key)
                text = format_entry(e)
                pending[_digest(text)] = {"event": e, "kind": "entry"}
                pkeys.add(ekey); msgs.append(text)
                _PENDING_CARDS[text] = (e, m15)
                log.info("H4OD_SIGNAL key=%s side=%s entry=%s", key, e["side"], e["entry"])
        except Exception:
            log.exception("H4OD %s", symbol)
    # Stage94: a ⏳ card whose candle got decided in THIS scan (entry sent,
    # ❌/⌛, filtered, late, moved, observe) must not go out with it.
    for dg, item in list(pending.items()):
        if (item or {}).get("kind") != "wait":
            continue
        key = (item.get("event") or {}).get("key")
        if f"{key}|entry" in sent:
            pending.pop(dg, None)
            stale = format_wait(item["event"])
            if stale in msgs:
                msgs.remove(stale); _PENDING_CARDS.pop(stale, None)
    if len(sent) > 1200:
        state["sent"] = dict(list(sent.items())[-900:])
    if len(_SKIP_LOGGED) > 3000:
        _SKIP_LOGGED.clear()
    _save(state)
    return msgs


def mark_delivered(text: str) -> bool:
    state = _load()
    item = (state.get("pending") or {}).pop(_digest(text), None)
    if not item:
        return False
    e, kind = item["event"], item.get("kind", "entry")
    state.setdefault("sent", {})[f"{e['key']}|{kind}"] = "sent"
    if kind == "wait":
        state.setdefault("watch", {})[e["key"]] = {"event": e}
    else:
        state.setdefault("watch", {}).pop(e["key"], None)
        state.setdefault("active", {})[e["key"]] = {"event": e, "tp1": False, "notified": []}
    _save(state)
    _PENDING_CARDS.pop(text, None)
    return True


# ───────────────────────────── сопровождение ─────────────────────────────
_RESULT_TEXT = {
    "SL": "❌ Стоп",
    "TP1": "✅ TP1 взят — половину закрыть, стоп в безубыток",
    "TP1_BE": "➖ Остаток закрыт в безубыток (после TP1)",
    "TP2": "🎯 TP2 взят",
    "TIMEOUT": "⏱ Закрыто по времени",
}


def followups(market: dict, now: datetime | None = None) -> list[tuple[str, str]]:
    """(id, text): ❌/⌛ for delivered wait cards, TP1/SL/BE/TP2/timeout for trades."""
    now = now or datetime.now(timezone.utc)
    state = _load(); out = []
    watch = state.setdefault("watch", {})
    for key, item in list(watch.items()):
        e = item.get("event") or {}
        if key in state.get("active", {}):
            watch.pop(key, None); continue
        if any((v or {}).get("kind") == "entry" and (v or {}).get("event", {}).get("key") == key
               for v in (state.get("pending") or {}).values()):
            continue   # the entry card itself is on its way
        by = market.get(e.get("symbol")) or {}
        m15 = _final_m15(by)
        t0 = _dt(e.get("t0"))
        if not m15 or not t0:
            if t0 and now - t0 > timedelta(hours=8):
                watch.pop(key, None)
            continue
        h1 = closed_candles(by.get("H1") or [], 60)
        h4 = closed_candles(by.get("H4") or [], 240)
        cur, _ = evaluate_drive(e["symbol"], m15, h1, h4, t0, None, apply_filters=False)
        if cur is None:
            if now - t0 > timedelta(hours=8):
                watch.pop(key, None)
            continue
        if cur["state"] in ("CANCEL", "EXPIRED"):
            out.append((f"{key}|{cur['state']}", format_resolution(cur)))
        elif cur["state"] == "ENTRY":
            # The entry itself was filtered or late: close the wait honestly.
            ek = (state.get("sent") or {}).get(f"{key}|entry", "")
            if ek and ek != "sent":
                why = why_no_entry(ek)
                out.append((f"{key}|NOENTRY", f"{HEADER} · {e['symbol']} · ⌛ БЕЗ ВХОДА ({side_ru(e['side'])})\n"
                                              f"Линия {fmt(e['symbol'], e['line'])} удержана, но {why}."))
            elif not ek and now - t0 > timedelta(hours=8):
                watch.pop(key, None)   # Stage95: never decided live - don't hang in /h4drive
    if _c("H4OD_FOLLOWUPS", True):
        hold = float(_c("H4OD_MAX_HOLD_HOURS", 24))
        for key, item in list(state.setdefault("active", {}).items()):
            e = item.get("event") or {}
            m15 = _final_m15(market.get(e.get("symbol")) or {})
            if not m15:
                continue
            o = with_costs(e, simulate(e, m15, hold))
            item["outcome"] = o
            events = (["TP1"] if o["tp1"] else []) + ([o["result"]] if o["result"] in ("SL", "TP1_BE", "TP2", "TIMEOUT") else [])
            for ev in events:
                fid = f"{key}|{ev}"
                if fid in item.get("notified", []):
                    continue
                s = e["symbol"]
                r = f" · итог {o['r']:+.2f}R" if ev != "TP1" and o.get("r") is not None else ""
                r = (close_note(o) if ev == "TIMEOUT" else "") + r
                out.append((fid, f"{HEADER} · {s} {'ПОКУПКА' if e['side'] == 'LONG' else 'ПРОДАЖА'}\n"
                                 f"{_RESULT_TEXT[ev]}{r}\nВход {fmt(s, e['entry'])} · свеча H4 {_local(e['t0'])}"))
    _save(state)
    return out


def mark_followup_delivered(fid: str) -> None:
    state = _load()
    key, ev = fid.rsplit("|", 1)
    if ev in ("CANCEL", "EXPIRED", "NOENTRY"):
        item = state.setdefault("watch", {}).pop(key, None)
        if item:
            e = item["event"]
            state.setdefault("drives", []).append({"key": key, "symbol": e["symbol"], "side": e["side"],
                                                   "session": e["session"], "result": ev, "t0": e["t0"]})
            state["drives"] = state["drives"][-300:]
        _save(state)
        return
    active = state.setdefault("active", {})
    item = active.get(key)
    if not item:
        return
    item.setdefault("notified", []).append(fid)
    if ev in ("SL", "TP1_BE", "TP2", "TIMEOUT"):
        e = item["event"]
        r = (item.get("outcome") or {}).get("r")
        state.setdefault("results", []).append({"key": key, "symbol": e["symbol"], "side": e["side"],
                                                "session": e["session"], "result": ev, "r": r, "t0": e["t0"]})
        state.setdefault("drives", []).append({"key": key, "symbol": e["symbol"], "side": e["side"],
                                               "session": e["session"], "result": "ENTRY", "t0": e["t0"]})
        state["drives"] = state["drives"][-300:]
        active.pop(key, None)
    state["results"] = state.get("results", [])[-300:]
    _save(state)


def stats_text() -> str:
    state = _load()
    res = state.get("results", []); active = state.get("active", {}); drives = state.get("drives", [])
    lines = [f"{HEADER} · ЖУРНАЛ",
             f"Режим: {_c('H4_OPEN_DRIVE_MODE', 'send')} · ждём сейчас: {len(state.get('watch', {}))} · "
             f"открытых сделок: {len(active)}"]
    if drives:
        c: dict[str, int] = {}
        for x in drives:
            c[x["result"]] = c.get(x["result"], 0) + 1
        lines.append(f"Рывки с карточкой: {len(drives)} · вход {c.get('ENTRY', 0)} · ложные (возврат к линии) "
                     f"{c.get('CANCEL', 0)} · без входа {c.get('EXPIRED', 0) + c.get('NOENTRY', 0)}")
    if not res:
        lines.append("Закрытых сделок пока нет.")
    else:
        counts: dict[str, int] = {}
        for r in res:
            counts[r["result"]] = counts.get(r["result"], 0) + 1
        rs = [r["r"] for r in res if isinstance(r.get("r"), (int, float))]
        total = f" · итого {sum(rs):+.1f}R" if rs else ""
        lines.append(f"Закрыто: {len(res)}{total} · " + " · ".join(f"{RESULT_RU.get(k, k)} {v}" for k, v in counts.items()))
        for r in res[-10:]:
            rr = f" {r['r']:+.2f}R" if isinstance(r.get("r"), (int, float)) else ""
            lines.append(f"  {_local(r['t0'])} {r['symbol']} {side_ru(r['side'])} {r['session']}: "
                         f"{RESULT_RU.get(r['result'], r['result'])}{rr}")
    skipped = [v for v in state.get("sent", {}).values() if str(v).startswith("skip:")]
    if skipped:
        by: dict[str, int] = {}
        for v in skipped:
            by[v[5:]] = by.get(v[5:], 0) + 1
        lines.append("Отсеяно фильтрами: " + ", ".join(f"{REASON_RU.get(k, k)} {v}" for k, v in by.items()))
    return "\n".join(lines)
