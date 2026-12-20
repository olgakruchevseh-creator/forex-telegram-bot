"""H4 OPEN SWEEP — снятие ликвидности у линии открытия H4 и разворотный вход на M15.

Форекс-версия идеи «каждые 4 часа: линия открытия → снятие лоу → разворот».

Правила (LONG, SHORT — зеркально):
 1. Линия = цена открытия свечи H4. Берутся только свечи начала Лондона и
    Нью-Йорка (по умолчанию 08:00 и 12:00 UTC; у Twelve Data сетка H4 — UTC).
    Азия и вечер пропускаются. Если открытие отличается от закрытия прошлой
    M15 больше чем на H4OS_MAX_GAP_ATR × ATR(H1) — гэп, свеча пропускается.
 2. Снятие: минимум M15 уходит под линию минимум на H4OS_MIN_SWEEP_ATR × ATR(H1).
 3. Разворот: закрытая M15 закрывается ВЫШЕ максимума, сделанного после открытия
    H4 (максимум всех M15 этой H4 до свечи-триггера). Вход — закрытие триггера.
 4. Окно: снятие и разворот — в первые H4OS_WINDOW_MINUTES (120) минут свечи H4.
    Не успели — сетап отменён. Одна свеча H4 = максимум один сигнал на пару.
 5. Фильтр направления: структура H1 (тот же analyze_tf, что во всём боте) по
    H1, закрытым к моменту триггера. strict: LONG только при бычьей H1.
    Опционально H4 не против.
 6. Стоп: за снятым экстремумом + спред + H4OS_STOP_BUFFER_ATR × ATR(H1).
    Стоп шире H4OS_MAX_STOP_ATR × ATR(H1) — сделка пропускается.
 7. Цели: TP1 = 1R (или хай/лоу прошлой H4, если он между 0.6R и 1R) —
    закрыть половину и стоп в безубыток; TP2 = 1.618 прошлой H4
    (0 на её минимуме, 1 на максимуме; для SHORT зеркально). Если 1.618 уже
    позади или ближе TP1 + 0.5R — TP2 = 2R.
 8. Новости: HIGH по любой валюте пары ±H4OS_NEWS_MINUTES (30) от триггера — нет входа.

Только закрытые свечи (M15 с проверкой «закрылась после начала запроса»),
поэтому сигнал не перерисовывается. Одна и та же функция evaluate_window()
используется и в живом скане, и в бэктесте.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import config as cfg
import market_hours
from analysis import Candle, analyze_tf, atr, closed_candles, split_pair

log = logging.getLogger("fxbot.h4_open_sweep")
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
HEADER = "🕓 H4 OPEN SWEEP"
_PENDING_CARDS: dict[str, tuple[dict, list[Candle]]] = {}
_SKIP_LOGGED: set[str] = set()


# ───────────────────────────── настройки ─────────────────────────────

def _sess(e: dict) -> str:
    """Stage120: «14:00 (Нью-Йорк)» читалось как время Нью-Йорка; это сессия, время — по Амстердаму."""
    if getattr(cfg, "STAGE120_WHITE_TEXT_POLISH", True):
        return f" · сессия {e['session']}"
    return f" ({e['session']})"

def _c(name: str, default):
    return getattr(cfg, name, default)


def _sessions() -> dict[int, str]:
    raw = _c("H4OS_SESSIONS_UTC", {8: "Лондон", 12: "Нью-Йорк"})
    return {int(k): str(v) for k, v in dict(raw).items()}


def pip_size(symbol: str) -> float:
    return 0.01 if "JPY" in symbol else 0.0001


def spread_price(symbol: str) -> float:
    table = dict(_c("H4OS_SPREAD_PIPS", {}))
    pips = float(table.get(symbol, _c("H4OS_DEFAULT_SPREAD_PIPS", 1.2)))
    return max(0.0, pips) * pip_size(symbol)


def fmt(symbol: str, v: float) -> str:
    return f"{v:.3f}" if "JPY" in symbol else f"{v:.5f}"


# ───────────────────────────── время ─────────────────────────────
def _dt(value) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    try:
        v = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError, OverflowError):
        return None
    return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)


def _final_m15(by_tf: dict) -> list[Candle]:
    """Closed M15, minus a bar that closed after its download started."""
    bars = closed_candles((by_tf or {}).get("M15") or [], 15)
    started = getattr(by_tf, "request_started_by_tf", {}).get("M15")
    if bars and started:
        last = _dt(bars[-1].dt)
        if last and (last + timedelta(minutes=15)).timestamp() > float(started):
            bars = bars[:-1]
    return bars


def session_opens_between(start: datetime, end: datetime) -> list[datetime]:
    """Session H4 opens t0 (UTC) with start <= t0 <= end, oldest first."""
    out = []
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day <= end:
        for hour in sorted(_sessions()):
            t0 = day.replace(hour=hour)
            if start <= t0 <= end and t0.weekday() < 5 and not market_hours.holiday_closed(t0):
                out.append(t0)
        day += timedelta(days=1)
    return out


# ───────────────────────────── ядро ─────────────────────────────
def _prev_h4(h4: list[Candle], m15: list[Candle], t0: datetime) -> tuple[float, float] | None:
    """(low, high) of the H4 candle that closed at t0: vendor H4, else 16 M15."""
    want = t0 - timedelta(hours=4)
    for bar in reversed(h4 or []):
        d = _dt(bar.dt)
        if d == want:
            return bar.low, bar.high
        if d and d < want:
            break
    part = [b for b in m15 if (d := _dt(b.dt)) and want <= d < t0]
    if len(part) < 16:
        return None
    return min(b.low for b in part), max(b.high for b in part)


def _h1_upto(h1: list[Candle], moment: datetime) -> list[Candle]:
    """H1 bars that had CLOSED by `moment` (causal)."""
    out = []
    for b in h1:
        d = _dt(b.dt)
        if d and d + timedelta(hours=1) <= moment:
            out.append(b)
    return out


def _bias(tf: str, bars: list[Candle]) -> int:
    v = analyze_tf(tf, tf, bars[-250:]) if len(bars) >= 20 else None
    return v.bias if v else 0


def _news_hit(symbol: str, events, moment: datetime) -> str:
    if not events:
        return ""
    base, quote = split_pair(symbol)
    span = float(_c("H4OS_NEWS_MINUTES", 30)) * 60
    for ev in events:
        try:
            if str(getattr(ev, "impact", "")).upper() != "HIGH":
                continue
            if getattr(ev, "currency", "") not in (base, quote):
                continue
            if abs((_dt(getattr(ev, "dt_utc")) - moment).total_seconds()) <= span:
                return f"{ev.currency} {getattr(ev, 'title', '')}".strip()
        except Exception:
            continue
    return ""


def find_trigger(window: list[Candle], line: float, sweep_need: float) -> dict | None:
    """First closed M15 in the window that confirms a sweep + reversal.

    LONG at bar k (k>=1): min low of bars[0..k-1] < line - sweep_need and
    close[k] > max high of bars[0..k-1] (the high made after the H4 open).
    """
    for k in range(1, len(window)):
        prior = window[:k]
        lo = min(b.low for b in prior)
        hi = max(b.high for b in prior)
        bar = window[k]
        # Stage95: the swept point is the deepest one, the trigger bar
        # included (an outside reversal bar can pierce deeper than the
        # sweep before it) - the same point the stop is placed behind.
        if lo < line - sweep_need and bar.close > hi:
            j = k if bar.low < lo else min(range(k), key=lambda i: prior[i].low)
            return {"side": "LONG", "k": k, "sweep_i": j, "break_level": hi,
                    "extreme": min(lo, bar.low)}
        if hi > line + sweep_need and bar.close < lo:
            j = k if bar.high > hi else max(range(k), key=lambda i: prior[i].high)
            return {"side": "SHORT", "k": k, "sweep_i": j, "break_level": lo,
                    "extreme": max(hi, bar.high)}
    return None


def _window_ctx(m15: list[Candle], h1: list[Candle], t0: datetime, *, min_bars: int = 2):
    """(window, n_win, atr, line) for a session H4 candle, or (None, reason)."""
    if t0.hour not in _sessions():
        return None, "not_session_candle"
    window_min = int(_c("H4OS_WINDOW_MINUTES", 120))
    idx = {(_dt(b.dt)): i for i, b in enumerate(m15)}
    i0 = idx.get(t0)
    if i0 is None:
        return None, "no_m15_at_open"
    n_win = max(2, window_min // 15)
    # Contiguity: a hole inside the window would fake a sweep or hide it.
    window = []
    for a, b in enumerate(m15[i0:i0 + n_win]):
        if _dt(b.dt) != t0 + timedelta(minutes=15 * a):
            return None, "m15_gap_in_window"
        window.append(b)
    if len(window) < min_bars:
        return None, "window_not_started"
    h1_before = _h1_upto(h1, t0)
    if len(h1_before) < 20:
        return None, "not_enough_h1"
    av = atr(h1_before[-60:], int(_c("H4OS_ATR_PERIOD", 14)))
    if not av or av <= 0 or not math.isfinite(av):
        return None, "no_atr"
    line = window[0].open
    if i0 == 0:
        return None, "no_bar_before_open"
    prev = m15[i0 - 1]
    if _dt(prev.dt) != t0 - timedelta(minutes=15):
        return None, "no_bar_before_open"
    if abs(line - prev.close) > float(_c("H4OS_MAX_GAP_ATR", 0.15)) * av:
        return None, "open_gap"
    return (window, n_win, av, line), "ok"


def sweep_watch(symbol: str, m15: list[Candle], h1: list[Candle], h4: list[Candle],
                t0: datetime) -> dict | None:
    """Stage93 «⏳ ЖДЁМ РАЗВОРОТ»: the line was swept, the reversal close is
    still pending. state: WAIT (window open, no trigger), DONE (a trigger
    exists - evaluate_window owns it), EXPIRED (window closed, no reversal).

    Stage96: the side is the side swept DEEP first (H4OS_WAIT_MIN_SWEEP_ATR),
    not the first 0.1-ATR poke. A small poke up followed by a deep sweep down
    is a long setup; the old «first poke wins» rule picked SHORT (too shallow
    for a card) and the real sweep never got its ⏳ card. With no deep side
    yet, the first poke decides (a card is never sent from a shallow poke).
    Once a side is deep it never changes (no repaint of the card side)."""
    ctx, _ = _window_ctx(m15, h1, t0, min_bars=1)
    if ctx is None:
        return None
    window, n_win, av, line = ctx
    need = float(_c("H4OS_MIN_SWEEP_ATR", 0.10)) * av
    deep = float(_c("H4OS_WAIT_MIN_SWEEP_ATR", 0.25)) * av

    def first(pred) -> int | None:
        return next((i for i, b in enumerate(window) if pred(b)), None)

    poke = {"LONG": first(lambda b: b.low < line - need), "SHORT": first(lambda b: b.high > line + need)}
    deep_i = {"LONG": first(lambda b: b.low <= line - deep), "SHORT": first(lambda b: b.high >= line + deep)}
    src = deep_i if any(v is not None for v in deep_i.values()) else poke
    sides = [s for s in ("LONG", "SHORT") if src[s] is not None]
    if not sides:
        return None
    # Earliest bar wins; one bar on both sides - LONG (find_trigger's order).
    side = min(sides, key=lambda s: (src[s], s != "LONG"))
    w = 1 if side == "LONG" else -1
    sweep_close = _dt(window[poke[side]].dt) + timedelta(minutes=15)
    trig = find_trigger(window, line, need)
    state = "DONE" if trig else ("EXPIRED" if len(window) >= n_win else "WAIT")
    # Deepest point so far on the swept side (the sweep can still deepen).
    xi = min(range(len(window)), key=lambda i: window[i].low) if w > 0 else \
        max(range(len(window)), key=lambda i: window[i].high)
    ext = window[xi].low if w > 0 else window[xi].high
    # Stage94: the ⏳ card exists only once the sweep is deep enough. Its
    # freshness and the H1/H4 trend are taken at THAT M15, not at the first
    # 0.1-ATR poke - otherwise a slowly deepening sweep was always "late".
    ri = deep_i[side]
    ready_close = (_dt(window[ri].dt) + timedelta(minutes=15)) if ri is not None else None
    moment = ready_close or sweep_close
    h1_bias = _bias("H1", _h1_upto(h1, moment))
    h4_bias = _bias("H4", [b for b in (h4 or []) if (d := _dt(b.dt)) and d + timedelta(hours=4) <= moment])
    rejects = []
    mode = str(_c("H4OS_H1_FILTER", "strict")).lower()
    if mode == "strict" and h1_bias != w:
        rejects.append("h1_not_aligned")
    elif mode == "soft" and h1_bias == -w:
        rejects.append("h1_against")
    if _c("H4OS_H4_NOT_AGAINST", True) and h4_bias == -w:
        rejects.append("h4_against")
    return {
        "key": f"{symbol}|{t0.isoformat()}", "symbol": symbol, "side": side, "state": state,
        "t0": t0.isoformat(), "session": _sessions()[t0.hour], "line": line, "atr_h1": av,
        "sweep_dt": window[xi].dt, "sweep_close_utc": sweep_close.isoformat(), "sweep_price": ext,
        "ready_close_utc": ready_close.isoformat() if ready_close else "",
        "sweep_depth_atr": abs(ext - line) / av,
        # the level a closed M15 must break (it can still move until the reversal)
        "break_level": max(b.high for b in window) if w > 0 else min(b.low for b in window),
        "window_end_utc": (t0 + timedelta(minutes=15 * n_win)).isoformat(),
        "h1_bias": h1_bias, "h4_bias": h4_bias, "rejects": rejects,
    }


def targets(entry: float, risk: float, wanted: int, prev_h4: tuple[float, float] | None,
            ext: float, *, tp1_from_prev: bool = True) -> tuple[float, str, float, str]:
    """(tp1, tp1_src, tp2, tp2_src) - one rule for Sweep and Drive.

    TP1 = 1R, or (Sweep) the previous H4 extreme when it sits between 0.6R
    and 1R. TP2 = `ext` (1.618) of the previous H4 (0 at its low, 1 at its
    high; SHORT mirrored); if that is behind or closer than TP1 + 0.5R - 2R.
    Stage96: no previous H4 in the data (vendor H4 and its 16 M15 missing)
    is not a dead end any more - the entry used to vanish silently while a
    delivered ⏳ card waited forever. TP2 is then 2R and the card says why."""
    tp1, tp1_src = entry + wanted * risk, "1R"
    if prev_h4 is None:
        return tp1, tp1_src, entry + wanted * 2 * risk, "2R: прошлой H4 нет в данных"
    p_lo, p_hi = prev_h4
    if tp1_from_prev:
        ref = p_hi if wanted > 0 else p_lo
        if 0.6 * risk <= (ref - entry) * wanted <= risk:
            tp1, tp1_src = ref, ("хай прошлой H4" if wanted > 0 else "лоу прошлой H4")
    tp2 = p_lo + ext * (p_hi - p_lo) if wanted > 0 else p_hi - ext * (p_hi - p_lo)
    tp2_src = f"{ext:g} прошлой H4"
    if (tp2 - tp1) * wanted < 0.5 * risk:
        tp2, tp2_src = entry + wanted * 2 * risk, f"2R: {ext:g} уже позади или слишком близко"
    return tp1, tp1_src, tp2, tp2_src


def evaluate_window(symbol: str, m15: list[Candle], h1: list[Candle], h4: list[Candle],
                    t0: datetime, events=None, *, apply_filters: bool = True) -> tuple[dict | None, str]:
    """Evaluate ONE session H4 candle. Returns (event, reason).

    `event` is returned only with reason "ok". With apply_filters=False the
    H1/H4/news/max-stop filters are reported in the event but do not reject
    (used by the backtest to compare with/without filters).
    """
    ctx, why = _window_ctx(m15, h1, t0)
    if ctx is None:
        return None, why
    window, n_win, av, line = ctx
    trig = find_trigger(window, line, float(_c("H4OS_MIN_SWEEP_ATR", 0.10)) * av)
    if trig is None:
        return None, ("no_setup_window_closed" if len(window) >= n_win else "waiting")
    side = trig["side"]
    wanted = 1 if side == "LONG" else -1
    bar = window[trig["k"]]
    trig_open = _dt(bar.dt)
    trig_close = trig_open + timedelta(minutes=15)
    entry = bar.close
    buffer = spread_price(symbol) + float(_c("H4OS_STOP_BUFFER_ATR", 0.15)) * av
    stop = trig["extreme"] - buffer if side == "LONG" else trig["extreme"] + buffer
    risk = (entry - stop) * wanted
    if risk <= 0:
        return None, "bad_risk"
    ext = float(_c("H4OS_FIB_EXTENSION", 1.618))
    prev_h4 = _prev_h4(h4, m15, t0)
    tp1, tp1_src, tp2, tp2_src = targets(entry, risk, wanted, prev_h4, ext)
    p_lo, p_hi = prev_h4 if prev_h4 is not None else (None, None)
    h1_closed = _h1_upto(h1, trig_close)
    h1_bias = _bias("H1", h1_closed)
    h4_closed = [b for b in (h4 or []) if (d := _dt(b.dt)) and d + timedelta(hours=4) <= trig_close]
    h4_bias = _bias("H4", h4_closed)
    news = _news_hit(symbol, events, trig_close)
    sweep_bar = window[trig["sweep_i"]]
    sweep_price = sweep_bar.low if side == "LONG" else sweep_bar.high
    e = {
        "key": f"{symbol}|{t0.isoformat()}", "symbol": symbol, "side": side,
        "t0": t0.isoformat(), "session": _sessions()[t0.hour], "line": line,
        "sweep_dt": sweep_bar.dt, "sweep_price": sweep_price,
        "sweep_depth_atr": abs(sweep_price - line) / av,
        "break_level": trig["break_level"], "trigger_dt": bar.dt,
        "trigger_close_utc": trig_close.isoformat(), "entry": entry, "stop": stop,
        "risk": risk, "risk_atr": risk / av, "atr_h1": av,
        "tp1": tp1, "tp1_src": tp1_src, "tp2": tp2, "tp2_src": tp2_src,
        "rr_tp2": (tp2 - entry) * wanted / risk,
        "prev_h4_low": p_lo, "prev_h4_high": p_hi,
        "h1_bias": h1_bias, "h4_bias": h4_bias, "news": news,
        "minutes_from_open": int((trig_close - t0).total_seconds() // 60),
    }
    # Filters, in the order a trader would read them.
    rejects = []
    if risk > float(_c("H4OS_MAX_STOP_ATR", 1.0)) * av:
        rejects.append("stop_too_wide")
    mode = str(_c("H4OS_H1_FILTER", "strict")).lower()
    if mode == "strict" and h1_bias != wanted:
        rejects.append("h1_not_aligned")
    elif mode == "soft" and h1_bias == -wanted:
        rejects.append("h1_against")
    if _c("H4OS_H4_NOT_AGAINST", True) and h4_bias == -wanted:
        rejects.append("h4_against")
    if news:
        rejects.append("news")
    e["rejects"] = rejects
    if rejects and apply_filters:
        return e, rejects[0]
    return e, "ok"


# ───────────────────────────── исход сделки ─────────────────────────────
NEW_YORK = ZoneInfo("America/New_York")


def weekend_close_after(start: datetime) -> datetime:
    """First Friday forex close (17:00 New York) after `start`, in UTC.

    Stage96: the close follows New York daylight time - 22:00 UTC in winter
    (the same as market_hours.closure_start), 21:00 UTC in summer. A fixed
    22:00 UTC left a summer Friday trade «open» through the weekend: the
    last M15 closes at 21:00 UTC, nothing arrives until Sunday and the
    «закрыто перед выходными» message came only on Monday night."""
    local = start.astimezone(NEW_YORK)
    friday = local.date() + timedelta(days=(4 - local.weekday()) % 7)
    close = datetime.combine(friday, dtime(17, 0), NEW_YORK).astimezone(timezone.utc)
    if close <= start:
        close = datetime.combine(friday + timedelta(days=7), dtime(17, 0), NEW_YORK).astimezone(timezone.utc)
    # Stage107: Christmas / New Year close the market earlier than the weekend.
    return market_hours.next_close_after(start, close)


def simulate(e: dict, after: list[Candle], max_hold_h: float | None = None) -> dict:
    """Outcome on M15 bars AFTER the trigger. Pessimistic inside one bar:
    stop before target. Half closed at TP1, rest to TP2 or breakeven."""
    side = 1 if e["side"] == "LONG" else -1
    entry, stop, risk = e["entry"], e["stop"], e["risk"]
    tp1_r = (e["tp1"] - entry) * side / risk
    tp2_r = (e["tp2"] - entry) * side / risk
    hold = timedelta(hours=float(max_hold_h if max_hold_h is not None else _c("H4OS_MAX_HOLD_HOURS", 24)))
    start = _dt(e["trigger_close_utc"])
    tp1_done = False
    # Stage95: no trade is carried through the weekend - it is closed at the
    # close of the last M15 before the Friday close, not at Sunday's gap.
    weekend = _c("H4OS_CLOSE_BEFORE_WEEKEND", True)
    wk_close = weekend_close_after(start)
    prev = None

    def _timeout(px: float, dt, why_weekend: bool) -> dict:
        r_now = (px - entry) * side / risk
        r = 0.5 * tp1_r + 0.5 * max(0.0, r_now) if tp1_done else r_now
        out = {"result": "TIMEOUT", "r": round(r, 3), "closed_dt": dt, "tp1": tp1_done}
        if why_weekend:
            out["weekend"] = True
        return out

    for b in after:
        d = _dt(b.dt)
        if not d or d < start:
            continue
        if weekend and d >= wk_close:
            # Friday's last bars are missing in the data: close at the last one we have.
            return _timeout(prev.close if prev is not None else entry, prev.dt if prev is not None else b.dt, True)
        if d + timedelta(minutes=15) - start > hold:
            return _timeout(b.open, b.dt, False)
        prev = b
        hit_stop = (b.low <= stop) if side > 0 else (b.high >= stop)
        if not tp1_done:
            if hit_stop:
                return {"result": "SL", "r": -1.0, "closed_dt": b.dt, "tp1": False}
            if (b.high >= e["tp1"]) if side > 0 else (b.low <= e["tp1"]):
                tp1_done = True
                stop = entry  # breakeven for the second half
                if (b.high >= e["tp2"]) if side > 0 else (b.low <= e["tp2"]):
                    return {"result": "TP2", "r": round(0.5 * tp1_r + 0.5 * tp2_r, 3), "closed_dt": b.dt, "tp1": True}
            if weekend and d + timedelta(minutes=15) >= wk_close:
                return _timeout(b.close, b.dt, True)
            continue
        if (b.low <= stop) if side > 0 else (b.high >= stop):
            return {"result": "TP1_BE", "r": round(0.5 * tp1_r, 3), "closed_dt": b.dt, "tp1": True}
        if (b.high >= e["tp2"]) if side > 0 else (b.low <= e["tp2"]):
            return {"result": "TP2", "r": round(0.5 * tp1_r + 0.5 * tp2_r, 3), "closed_dt": b.dt, "tp1": True}
        if weekend and d + timedelta(minutes=15) >= wk_close:
            return _timeout(b.close, b.dt, True)
    return {"result": "OPEN", "r": None, "closed_dt": "", "tp1": tp1_done}


def with_costs(e: dict, o: dict) -> dict:
    """Stage107: итог закрытой сделки за вычетом спреда пары (сырой — в r_gross).
    simulate() остаётся чистой геометрией."""
    if o.get("r") is None:
        return o
    import entry_modules
    return {**o, "r_gross": o["r"], "r": entry_modules.net_r(e["symbol"], e["risk"], o["r"])}


def close_note(o: dict) -> str:
    """Пояснение к закрытию перед выходными или праздником."""
    if not (o.get("result") == "TIMEOUT" and o.get("weekend")):
        return ""
    d = _dt(o.get("closed_dt"))
    return WEEKEND_NOTE if d is None or d.weekday() == 4 else " (перед праздником)"


# ───────────────────────────── бэктест ─────────────────────────────
def backtest(symbol: str, m15: list[Candle], h1: list[Candle], h4: list[Candle] | None = None) -> list[dict]:
    """Every session H4 candle in the history, same code path as live."""
    if not m15:
        return []
    start, end = _dt(m15[0].dt), _dt(m15[-1].dt)
    rows = []
    for t0 in session_opens_between(start + timedelta(hours=4), end):
        e, reason = evaluate_window(symbol, m15, h1, h4 or [], t0, None, apply_filters=False)
        row = {"symbol": symbol, "t0": t0.isoformat(), "reason": reason, "event": e}
        if e is not None:
            row["outcome"] = with_costs(e, simulate(e, m15))
        rows.append(row)
    return rows


def _summary(trades: list[dict]) -> str:
    done = [t for t in trades if t["outcome"]["r"] is not None]
    if not done:
        return "сделок нет"
    rs = [t["outcome"]["r"] for t in done]
    wins = sum(1 for r in rs if r > 0)
    eq = peak = dd = 0.0
    for r in rs:
        eq += r; peak = max(peak, eq); dd = max(dd, peak - eq)
    sl = sum(1 for t in done if t["outcome"]["result"] == "SL")
    tp2 = sum(1 for t in done if t["outcome"]["result"] == "TP2")
    return (f"{len(done)} сд. · в плюс {wins / len(done) * 100:.0f}% · итого {sum(rs):+.1f}R · "
            f"средн. {sum(rs) / len(done):+.2f}R · просадка {dd:.1f}R · стоп {sl} · TP2 {tp2}")


def backtest_report(rows: list[dict]) -> str:
    """Telegram text: with filters vs. raw, per session and per pair."""
    if not rows:
        return "Бэктест: нет данных."
    trig = [r for r in rows if r.get("event") is not None]
    filtered = [r for r in trig if not r["event"]["rejects"]]
    pairs = sorted({r["symbol"] for r in rows})
    first = min(r["t0"] for r in rows)[:10]; last = max(r["t0"] for r in rows)[:10]
    reasons: dict[str, int] = {}
    for r in trig:
        for x in r["event"]["rejects"]:
            reasons[x] = reasons.get(x, 0) + 1
    names = {"stop_too_wide": "стоп шире лимита", "h1_not_aligned": "H1 не по направлению",
             "h1_against": "H1 против", "h4_against": "H4 против", "news": "новости"}
    lines = [f"{HEADER} · БЭКТЕСТ", f"Период: {first} – {last} · пар: {len(pairs)}",
             f"Свечей H4 Лондон/НЙ: {len(rows)} · сетапов (снятие + разворот): {len(trig)}", "",
             "С фильтрами (как в живом модуле):", "  " + _summary(filtered)]
    for sess in _sessions().values():
        part = [r for r in filtered if r["event"]["session"] == sess]
        lines.append(f"  {sess}: " + _summary(part))
    lines += ["", "Без фильтров (все сетапы):", "  " + _summary(trig)]
    if reasons:
        lines.append("Отсеяно фильтрами: " + ", ".join(f"{names.get(k, k)} {v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])))
    lines += ["", "По парам (с фильтрами):"]
    for p in pairs:
        lines.append(f"  {p}: " + _summary([r for r in filtered if r["symbol"] == p]))
    lines += ["", "Исход внутри одной M15 считается худшим (сначала стоп). Новости в бэктесте не учитываются: "
              "живой модуль их режет дополнительно. Итог — за вычетом спреда."]
    return "\n".join(lines)


def backtest_csv(rows: list[dict]) -> bytes:
    cols = ["symbol", "t0", "session", "side", "entry", "stop", "tp1", "tp2", "risk_atr",
            "h1_bias", "h4_bias", "rejects", "result", "r", "closed_dt"]
    out = [",".join(cols)]
    for r in rows:
        e = r.get("event")
        if not e:
            continue
        o = r.get("outcome") or {}
        vals = [e["symbol"], e["t0"], e["session"], e["side"], fmt(e["symbol"], e["entry"]),
                fmt(e["symbol"], e["stop"]), fmt(e["symbol"], e["tp1"]), fmt(e["symbol"], e["tp2"]),
                f"{e['risk_atr']:.2f}", str(e["h1_bias"]), str(e["h4_bias"]), "|".join(e["rejects"]),
                o.get("result", ""), "" if o.get("r") is None else str(o.get("r")), o.get("closed_dt", "")]
        out.append(",".join(v.replace(",", ";") for v in vals))
    return ("\n".join(out) + "\n").encode("utf-8")


# ───────────────────────────── карточка ─────────────────────────────
def _local(iso: str) -> str:
    d = _dt(iso)
    return d.astimezone(AMSTERDAM).strftime("%d.%m %H:%M") if d else "?"


def _bias_word(v: int) -> str:
    return "вверх" if v > 0 else "вниз" if v < 0 else "нейтрально"


def format_message(e: dict) -> str:
    s = e["symbol"]
    long_ = e["side"] == "LONG"
    pip = pip_size(s)
    t0_local = _dt(e["t0"]).astimezone(AMSTERDAM).strftime("%H:%M")
    lines = [
        f"{HEADER} · {'ПОКУПКА 🟢' if long_ else 'ПРОДАЖА 🔴'}",
        f"💱 {s} · свеча H4 {t0_local}{_sess(e)}",
        f"📏 Линия открытия H4: {fmt(s, e['line'])}",
        f"🧹 Снят {'минимум' if long_ else 'максимум'}: {fmt(s, e['sweep_price'])} "
        f"({e['sweep_depth_atr']:.2f} ATR {'под' if long_ else 'над'} линией)",
        f"↩️ Разворот: M15 закрылась {'выше максимума' if long_ else 'ниже минимума'} после открытия "
        f"{fmt(s, e['break_level'])}",
        "",
        f"▶️ Вход: {fmt(s, e['entry'])} (закрытие M15 {_local(e['trigger_close_utc'])})",
        f"⛔ Стоп: {fmt(s, e['stop'])} · {e['risk'] / pip:.1f} п. · {e['risk_atr']:.2f} ATR",
        f"🎯 TP1: {fmt(s, e['tp1'])} ({e['tp1_src']}) — закрыть половину, стоп в безубыток",
        f"🎯 TP2: {fmt(s, e['tp2'])} ({e['tp2_src']}) · 1:{e['rr_tp2']:.1f}",
        "",
        f"Тренд H1: {_bias_word(e['h1_bias'])} · H4: {_bias_word(e['h4_bias'])}",
        f"Новости ±{int(_c('H4OS_NEWS_MINUTES', 30))} мин: "
        + ("нет важных" if e.get("news_checked", True) else "календарь недоступен"),
    ]
    if _c("H4OS_TEST_LABEL", True):
        lines.append("🧪 Новый модуль — проверяем на демо")
    lines.append("🕐 " + _local(e["trigger_close_utc"]) + " (Europe/Amsterdam) · M15 закрыта")
    return "\n".join(lines)


# ───────────────────────────── картинка ─────────────────────────────

def _white_entry(e: dict, bars: list, wait: bool = False):
    """Stage120: родной белый график H4 Open Sweep / Drive (время, цены, подписи у линий)."""
    import white_card
    s = e["symbol"]; long_ = e["side"] == "LONG"
    t0 = _dt(e["t0"])
    i_open = next((i for i, b in enumerate(bars) if _dt(b.dt) == t0), 0)
    n_win = int(_c("H4OS_WINDOW_MINUTES", 120)) // 15
    extra = 0
    if wait and bars and e.get("window_end_utc"):
        left = _dt(e["window_end_utc"]) - (_dt(bars[-1].dt) + timedelta(minutes=15))
        extra = max(0, int(left.total_seconds() // 900)) + 1
    vlines = [{"index": i_open, "color": white_card.AMBER_T, "label": "открытие H4"}]
    if i_open + n_win < len(bars) + extra:
        vlines.append({"index": i_open + n_win, "color": "#8a8a8a", "label": "конец окна"})
    lines = [{"price": e["line"], "color": white_card.AMBER_T, "label": "открытие H4"}]
    marks, dots = [], []
    if e.get("break_level") is not None:
        word = ("закрытие выше" if long_ else "закрытие ниже") if wait else ("максимум после открытия" if long_ else "минимум после открытия")
        lines.append({"price": e["break_level"], "color": white_card.BLUE, "style": "solid", "label": word})
    if e.get("sweep_price") is not None:
        si = next((i for i, b in enumerate(bars) if b.dt == e.get("sweep_dt")), i_open)
        dots.append({"index": si, "price": e["sweep_price"], "color": white_card.RED})
    if not wait and e.get("entry") is not None:
        lines += [{"price": e["entry"], "color": white_card.INK, "style": "solid", "label": "вход"},
                  {"price": e["stop"], "color": white_card.RED, "label": "стоп"},
                  {"price": e["tp1"], "color": white_card.GREEN_T, "label": "TP1"},
                  {"price": e["tp2"], "color": white_card.GREEN_T, "label": "TP2"}]
        ti = next((i for i, b in enumerate(bars) if b.dt == e.get("trigger_dt")), len(bars) - 1)
        marks.append(white_card.arrow_mark(bars, e["side"], f"вход → {white_card.ru_side(e['side'])}", ti))
    return white_card.candle_chart(s, bars, "M15", lines=lines, vlines=vlines, dots=dots, marks=marks,
                                   extra_slots=extra, name=f"h4os_{s.replace('/', '')}.png")

def render_chart(e: dict, m15: list[Candle]) -> io.BytesIO:
    from PIL import Image, ImageDraw, ImageFont
    s = e["symbol"]; long_ = e["side"] == "LONG"
    t0 = _dt(e["t0"]); trig_close = _dt(e["trigger_close_utc"])
    # 12 M15 before the open (context), the window, then whatever closed after.
    before = [b for b in m15 if (d := _dt(b.dt)) and t0 - timedelta(hours=3) <= d < t0]
    after = [b for b in m15 if (d := _dt(b.dt)) and t0 <= d < trig_close + timedelta(hours=4)]
    bars = (before + after)[-60:]
    import white_card
    if white_card.native_all():  # Stage120
        return _white_entry(e, bars)
    W, H = 1200, 760
    im = Image.new("RGB", (W, H), "#10131d"); d = ImageDraw.Draw(im, "RGBA")
    try:
        path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        bold = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        f_big = ImageFont.truetype(bold, 24); f = ImageFont.truetype(path, 17); f_s = ImageFont.truetype(path, 14)
    except OSError:
        f_big = f = f_s = ImageFont.load_default()
    L, R, T, B = 70, 1010, 92, 660
    tp_far = e["tp2"]
    vals = [v for c in bars for v in (c.low, c.high)] + [e["stop"], e["tp1"], tp_far, e["line"]]
    lo, hi = min(vals), max(vals); pad = (hi - lo) * 0.06 or 1e-4; lo -= pad; hi += pad
    n = max(1, len(bars))
    step = (R - L) / n
    x = lambda i: L + step * (i + 0.5)
    y = lambda p: B - (p - lo) / (hi - lo) * (B - T)
    for k in range(6):
        yy = T + k * (B - T) / 5
        d.line((L, yy, R, yy), fill="#293143")
        d.text((R + 8, yy - 8), fmt(s, hi - k * (hi - lo) / 5), fill="#9aa4b5", font=f_s)
    idx = {b.dt: i for i, b in enumerate(bars)}
    i_open = idx.get(next((b.dt for b in bars if _dt(b.dt) == t0), ""), 0)
    i_trig = idx.get(e["trigger_dt"], n - 1)
    i_sweep = idx.get(e["sweep_dt"], i_open)
    win_end = x(i_open) - step / 2 + step * (int(_c("H4OS_WINDOW_MINUTES", 120)) // 15)
    # 2h window shading
    d.rectangle((x(i_open) - step / 2, T, min(R, win_end), B), fill="#ffffff0d")
    d.text((x(i_open) - step / 2 + 6, T + 4), "окно " + hours_label(_c("H4OS_WINDOW_MINUTES", 120)), fill="#9aa4b5", font=f_s)
    # risk / reward boxes from the entry bar to the right edge
    xe = x(i_trig)

    def box(p1: float, p2: float, fill: str, outline: str):
        y1, y2 = sorted((y(p1), y(p2)))
        d.rectangle((xe, y1, R, y2), fill=fill, outline=outline)

    box(e["entry"], e["stop"], "#ff5c6c33", "#ff5c6c88")
    box(e["entry"], e["tp1"], "#37d67a2e", "#37d67a88")
    box(e["tp1"], e["tp2"], "#37d67a18", "#37d67a66")
    # H4 open line (dashed)
    yl = y(e["line"]); xx = x(i_open) - step / 2
    while xx < R:
        d.line((xx, yl, min(R, xx + 12), yl), fill="#f4dc4b", width=2); xx += 20
    # candles
    cw = max(3, step * 0.6)
    for i, c in enumerate(bars):
        col = "#37d67a" if c.close >= c.open else "#ff5c6c"
        if i < i_open:
            col = col + "77"
        d.line((x(i), y(c.high), x(i), y(c.low)), fill=col, width=2)
        a, b = y(c.open), y(c.close)
        d.rectangle((x(i) - cw / 2, min(a, b), x(i) + cw / 2, max(a, b) + 1), fill=col)
    # H4 open marker
    d.line((x(i_open) - step / 2, T, x(i_open) - step / 2, B), fill="#f4dc4b66", width=1)
    # break level (high/low after the open) up to the trigger
    yb = y(e["break_level"])
    d.line((x(i_open) - step / 2, yb, xe, yb), fill="#7fb2ff", width=2)
    # sweep marker + arrow
    sx, sy = x(i_sweep), y(e["sweep_price"])
    d.ellipse((sx - 9, sy - 9, sx + 9, sy + 9), outline="#ffffff", width=3)
    ay = sy + (34 if long_ else -34)
    d.line((sx, ay, sx, sy + (12 if long_ else -12)), fill="#ffffff", width=3)
    d.polygon([(sx - 7, sy + (16 if long_ else -16)), (sx + 7, sy + (16 if long_ else -16)), (sx, sy + (10 if long_ else -10))], fill="#ffffff")
    st = f"снятие {fmt(s, e['sweep_price'])}"
    if i_sweep == i_trig:
        # Stage95: sweep on the entry bar - the label goes left of the marker,
        # clear of the stop / entry labels on the right edge.
        d.text((sx - d.textlength(st, font=f_s) - 16, sy - 8), st, fill="#ffffff", font=f_s)
    else:
        d.text((sx - d.textlength(st, font=f_s) / 2, ay + (4 if long_ else -22)), st, fill="#ffffff", font=f_s)
    # entry marker
    ey = y(e["entry"])
    d.ellipse((xe - 8, ey - 8, xe + 8, ey + 8), fill="#42e889" if long_ else "#ff6575", outline="#ffffff", width=2)

    def label(price: float, text: str, color: str):
        yy = y(price)
        tw = d.textlength(text, font=f_s)
        d.rounded_rectangle((R - tw - 16, yy - 11, R - 2, yy + 11), radius=5, fill="#161b27ee", outline=color, width=2)
        d.text((R - tw - 9, yy - 8), text, fill=color, font=f_s)

    label(e["tp2"], f"TP2 {fmt(s, e['tp2'])}", "#37d67a")
    label(e["tp1"], f"TP1 {fmt(s, e['tp1'])}", "#37d67a")
    label(e["entry"], f"Вход {fmt(s, e['entry'])}", "#ffffff")
    label(e["stop"], f"Стоп {fmt(s, e['stop'])}", "#ff5c6c")
    # Break level sits above the line for LONG, below for SHORT: its label goes
    # on the far side, the line label on the near side, so they never overlap.
    d.text((L + 4, yl + 4 if long_ else yl - 22), f"открытие H4 {fmt(s, e['line'])}", fill="#f4dc4b", font=f_s)
    d.text((L + 4, yb - 22 if long_ else yb + 4),
           f"{'максимум' if long_ else 'минимум'} после открытия {fmt(s, e['break_level'])}",
           fill="#7fb2ff", font=f_s)
    # header + side plaque
    t0_local = t0.astimezone(AMSTERDAM).strftime("%d.%m %H:%M")
    d.text((L, 24), f"{s} · H4 OPEN SWEEP · M15", fill="#f1f5fb", font=f_big)
    d.text((L, 58), f"свеча H4 {t0_local}{_sess(e)} · тренд H1 {_bias_word(e['h1_bias'])}", fill="#aeb7c6", font=f)
    plaque = "ПОКУПКА ↑" if long_ else "ПРОДАЖА ↓"; pc = "#37d67a" if long_ else "#ff5c6c"
    tw = d.textlength(plaque, font=f_big)
    d.rounded_rectangle((W - 30 - tw - 24, 20, W - 30, 58), radius=9, fill="#161b27", outline=pc, width=3)
    d.text((W - 30 - tw - 12, 25), plaque, fill=pc, font=f_big)
    d.text((L, 680), f"Риск {e['risk_atr']:.2f} ATR · TP1 = {e['tp1_src']} · TP2 1:{e['rr_tp2']:.1f}",
           fill="#f1f5fb", font=f)
    d.text((L, 712), "Жёлтый пунктир — открытие H4 · синяя — уровень разворота · закрытые M15", fill="#9aa4b5", font=f_s)
    out = io.BytesIO(); out.name = f"h4os_{s.replace('/', '')}_{e['side']}.png"
    im.save(out, "PNG"); out.seek(0)
    return out


def format_wait(e: dict) -> str:
    s = e["symbol"]; long_ = e["side"] == "LONG"
    t0_local = _dt(e["t0"]).astimezone(AMSTERDAM).strftime("%H:%M")
    end = _dt(e["window_end_utc"]).astimezone(AMSTERDAM).strftime("%H:%M")
    lines = [
        f"{HEADER} · ⏳ ЖДЁМ РАЗВОРОТ {'ВВЕРХ' if long_ else 'ВНИЗ'}",
        f"💱 {s} · свеча H4 {t0_local}{_sess(e)} · линия {fmt(s, e['line'])}",
        f"🧹 Снят {'минимум' if long_ else 'максимум'}: {fmt(s, e['sweep_price'])} "
        f"({e['sweep_depth_atr']:.2f} ATR {'под' if long_ else 'над'} линией)",
        f"Вход ({'покупка' if long_ else 'продажа'}) — если M15 закроется "
        f"{'выше' if long_ else 'ниже'} {fmt(s, e['break_level'])} "
        f"({'максимум' if long_ else 'минимум'} после открытия).",
        f"⌛ Окно до {end}. Нет закрытия — разворота нет.",
        f"Тренд H1: {_bias_word(e['h1_bias'])} · H4: {_bias_word(e['h4_bias'])}",
    ]
    if _c("H4OS_TEST_LABEL", True):
        lines.append("🧪 Новый модуль — проверяем на демо · это ещё не вход")
    return "\n".join(lines)


def render_wait(e: dict, m15: list[Candle]) -> io.BytesIO:
    """⏳ card picture: line, the sweep, the level to close beyond, time left."""
    from PIL import Image, ImageDraw, ImageFont
    s = e["symbol"]; long_ = e["side"] == "LONG"
    t0 = _dt(e["t0"]); end = _dt(e["window_end_utc"])
    bars = [b for b in m15 if (d := _dt(b.dt)) and t0 - timedelta(hours=3) <= d < end][-60:]
    import white_card
    if white_card.native_all() and bars:  # Stage120
        return _white_entry(e, bars, wait=True)
    W, H = 1200, 760
    im = Image.new("RGB", (W, H), "#10131d"); d = ImageDraw.Draw(im, "RGBA")
    try:
        path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        bold = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        f_big = ImageFont.truetype(bold, 24); f = ImageFont.truetype(path, 17); f_s = ImageFont.truetype(path, 14)
    except OSError:
        f_big = f = f_s = ImageFont.load_default()
    L, R, T, B = 70, 1010, 92, 660
    extra = 0
    if bars:
        left = end - (_dt(bars[-1].dt) + timedelta(minutes=15))
        extra = max(0, int(left.total_seconds() // 900)) + 1
    vals = [v for c in bars for v in (c.low, c.high)] + [e["line"], e["break_level"], e["sweep_price"]]
    lo, hi = min(vals), max(vals); pad = (hi - lo) * 0.08 or 1e-4; lo -= pad; hi += pad
    n = max(1, len(bars) + extra); step = (R - L) / n
    x = lambda i: L + step * (i + 0.5)
    y = lambda p: B - (p - lo) / (hi - lo) * (B - T)
    for k in range(6):
        yy = T + k * (B - T) / 5
        d.line((L, yy, R, yy), fill="#293143")
        d.text((R + 8, yy - 8), fmt(s, hi - k * (hi - lo) / 5), fill="#9aa4b5", font=f_s)
    i_open = next((i for i, b in enumerate(bars) if _dt(b.dt) == t0), 0)
    i_sweep = next((i for i, b in enumerate(bars) if b.dt == e["sweep_dt"]), i_open)
    x_open = x(i_open) - step / 2
    n_win = int(_c("H4OS_WINDOW_MINUTES", 120)) // 15
    xw = min(R, x_open + step * n_win)
    d.rectangle((x_open, T, xw, B), fill="#ffffff0b")
    d.text((x_open + 6, T + 4), "окно " + hours_label(_c("H4OS_WINDOW_MINUTES", 120)), fill="#9aa4b5", font=f_s)
    d.line((xw, T, xw, B), fill="#9aa4b588", width=1)
    d.text((xw - d.textlength("конец окна", font=f_s) - 6, B - 22), "конец окна", fill="#9aa4b5", font=f_s)
    yl = y(e["line"]); xx = x_open
    while xx < R:
        d.line((xx, yl, min(R, xx + 12), yl), fill="#f4dc4b", width=2); xx += 20
    cw = max(3, step * 0.6)
    for i, c in enumerate(bars):
        col = "#37d67a" if c.close >= c.open else "#ff5c6c"
        if i < i_open:
            col += "77"
        d.line((x(i), y(c.high), x(i), y(c.low)), fill=col, width=2)
        a, b = y(c.open), y(c.close)
        d.rectangle((x(i) - cw / 2, min(a, b), x(i) + cw / 2, max(a, b) + 1), fill=col)
    # the level a closed M15 must break: solid up to now, dashed to the window end
    yb = y(e["break_level"]); xn = x(len(bars) - 1) + step / 2
    d.line((x_open, yb, xn, yb), fill="#7fb2ff", width=2)
    xx = xn
    while xx < xw:
        d.line((xx, yb, min(xw, xx + 10), yb), fill="#7fb2ff", width=2); xx += 16
    sx, sy = x(i_sweep), y(e["sweep_price"])
    d.ellipse((sx - 9, sy - 9, sx + 9, sy + 9), outline="#ffffff", width=3)
    st = f"снятие {fmt(s, e['sweep_price'])}"
    d.text((sx - d.textlength(st, font=f_s) / 2, sy + (14 if long_ else -32)), st, fill="#ffffff", font=f_s)

    def label(price: float, text: str, color: str):
        yy = y(price); tw = d.textlength(text, font=f_s)
        d.rounded_rectangle((R - tw - 16, yy - 11, R - 2, yy + 11), radius=5, fill="#161b27ee", outline=color, width=2)
        d.text((R - tw - 9, yy - 8), text, fill=color, font=f_s)

    label(e["break_level"], f"{'закрытие выше' if long_ else 'закрытие ниже'} {fmt(s, e['break_level'])}", "#7fb2ff")
    d.text((L + 4, yl + 4 if long_ else yl - 22), f"открытие H4 {fmt(s, e['line'])}", fill="#f4dc4b", font=f_s)
    t0_local = t0.astimezone(AMSTERDAM).strftime("%d.%m %H:%M")
    d.text((L, 24), f"{s} · H4 OPEN SWEEP · M15", fill="#f1f5fb", font=f_big)
    d.text((L, 58), f"свеча H4 {t0_local}{_sess(e)} · тренд H1 {_bias_word(e['h1_bias'])}", fill="#aeb7c6", font=f)
    plaque = "ЖДЁМ РАЗВОРОТ ↑" if long_ else "ЖДЁМ РАЗВОРОТ ↓"
    tw = d.textlength(plaque, font=f_big)
    d.rounded_rectangle((W - 30 - tw - 24, 20, W - 30, 58), radius=9, fill="#161b27", outline="#f4dc4b", width=3)
    d.text((W - 30 - tw - 12, 25), plaque, fill="#f4dc4b", font=f_big)
    d.text((L, 680), f"Линия снята на {e['sweep_depth_atr']:.2f} ATR · вход, если M15 закроется за синей линией до конца окна",
           fill="#f1f5fb", font=f)
    d.text((L, 712), "Жёлтый пунктир — открытие H4 · синяя — уровень разворота · круг — снятие · закрытые M15",
           fill="#9aa4b5", font=f_s)
    out = io.BytesIO(); out.name = f"h4os_{s.replace('/', '')}_{e['side']}_WAIT.png"
    im.save(out, "PNG"); out.seek(0)
    return out


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not _c("H4OS_CHART_IMAGES", True):
        return None
    try:
        if card[0].get("state") == "WAIT":
            return render_wait(card[0], card[1])
        return render_chart(card[0], card[1])
    except Exception:
        log.exception("H4OS_CHART_FAILED")
        return None


# ───────────────────────────── состояние ─────────────────────────────
def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "h4_open_sweep_state.json"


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


# ───────────────────────────── живой скан ─────────────────────────────
def price_moved(e: dict, m15: list[Candle], max_run_r: float) -> tuple[bool, float]:
    """Anti-late on CLOSED M15 after the entry: (moved, run_r). Moved = the
    stop was already touched, or price ran more than max_run_r toward the
    target. Shared by the first send and (Stage96) every retry, so a card
    that Telegram refused is not re-sent for a trade that is already over."""
    tc = _dt(e.get("trigger_close_utc"))
    after = [b for b in m15 if tc and (d := _dt(b.dt)) and d >= tc]
    if not after:
        return False, 0.0
    w = 1 if e["side"] == "LONG" else -1
    worst = min(b.low for b in after) if w > 0 else max(b.high for b in after)
    run = (after[-1].close - e["entry"]) * w / e["risk"]
    return ((worst - e["stop"]) * w <= 0 or run > max_run_r), run


def _entry_block(e: dict, market: dict, now: datetime, pending: dict | None = None, *, retry: bool = False) -> str:
    """Stage107/109: встречная открытая сделка или вторая ставка на то же движение доллара."""
    try:
        import entry_modules
        return entry_modules.entry_block(e, market, now, pending, retry=retry)
    except Exception:
        log.exception("ENTRY_BLOCK_CHECK_FAILED")
        return ""


def process_market(market: dict, events=None, now: datetime | None = None, *, news_ok: bool = True) -> list[str]:
    """New + still-undelivered cards. Delivery calls mark_delivered(text)."""
    now = now or datetime.now(timezone.utc)
    _PENDING_CARDS.clear()
    state = _load()
    sent = state.setdefault("sent", {}); pending = state.setdefault("pending", {})
    ttl = timedelta(minutes=float(_c("H4OS_MAX_LATE_MINUTES", 20)))
    msgs = []
    for digest, item in list(pending.items()):
        e = (item or {}).get("event") or {}
        kind = (item or {}).get("kind", "entry")
        tc = _dt(e.get("trigger_close_utc") if kind == "entry"
                 else (e.get("card_anchor_utc") or e.get("sweep_close_utc")))
        skey = e.get("key") if kind == "entry" else f"{e.get('key')}|wait"
        if not tc or now - tc > ttl or skey in sent or (kind == "wait" and e.get("key") in sent):
            pending.pop(digest, None)
            if tc and skey not in sent:
                log.warning("H4OS_EXPIRED_UNSENT key=%s", skey)
            continue
        by = market.get(e["symbol"]) or {}
        bars = _final_m15(by)
        if kind == "entry":
            moved, run = price_moved(e, bars, float(_c("H4OS_MAX_RUN_R", 0.5)))
            if moved:
                pending.pop(digest, None)
                sent[skey] = "moved"
                log.info("H4OS_MOVED key=%s run_r=%.2f retry=1", skey, run)
                continue
            why = _entry_block(e, market, now, retry=True)
            if why:
                pending.pop(digest, None)
                sent[skey] = "skip:" + why
                continue
        text = format_message(e) if kind == "entry" else format_wait(e)
        msgs.append(text)
        _PENDING_CARDS[text] = (e, bars)
    pkeys = {(v or {}).get("event", {}).get("key") for v in pending.values()
             if (v or {}).get("kind", "entry") == "entry"}
    wkeys = {(v or {}).get("event", {}).get("key") for v in pending.values()
             if (v or {}).get("kind") == "wait"}
    window = timedelta(minutes=int(_c("H4OS_WINDOW_MINUTES", 120))) + ttl
    opens = session_opens_between(now - window, now)
    for symbol in getattr(cfg, "H4OS_PAIRS", None) or cfg.PAIRS:
        try:
            by = market.get(symbol) or {}
            m15 = _final_m15(by)
            h1 = closed_candles(by.get("H1") or [], 60)
            h4 = closed_candles(by.get("H4") or [], 240)
            for t0 in opens:
                key = f"{symbol}|{t0.isoformat()}"
                if key in sent or key in pkeys:
                    continue
                e, reason = evaluate_window(symbol, m15, h1, h4, t0, events)
                if e is None:
                    # Stage93 «⏳ ЖДЁМ РАЗВОРОТ»: the line is swept, no reversal yet.
                    wk = key + "|wait"
                    if wk in sent or key in wkeys or not _c("H4OS_WAIT_CARDS", True):
                        continue
                    wt = sweep_watch(symbol, m15, h1, h4, t0)
                    if not wt or wt["state"] != "WAIT":
                        continue
                    if wt["sweep_depth_atr"] < float(_c("H4OS_WAIT_MIN_SWEEP_ATR", 0.25)):
                        continue        # not recorded: the sweep may still deepen
                    anchor = _dt(wt.get("ready_close_utc")) or _dt(wt["sweep_close_utc"])
                    # A move that H4 Open Drive counts as a drive is not a sweep -
                    # until that drive returns to the line (❌ «смотрим Sweep»):
                    # from then on the card is fresh from the cancel moment.
                    # Stage95: only a drive Drive actually speaks about blocks
                    # the card; a drive Drive filtered out (H1 against it) is
                    # the classic counter-trend sweep and gets its ⏳ card.
                    try:
                        import h4_open_drive
                        owned, dv = h4_open_drive.claims_move(symbol, m15, h1, h4, t0, wt["side"], now)
                    except Exception:
                        owned, dv = False, None
                    if owned:
                        continue
                    if dv is not None and dv["side"] != wt["side"] and dv["state"] == "CANCEL":
                        anchor = max(anchor, _dt(dv["cancel_close_utc"]))
                    if wt["rejects"]:
                        sent[wk] = "filtered"
                        continue
                    wt["card_anchor_utc"] = anchor.isoformat()
                    if now - anchor > ttl:
                        sent[wk] = "late"
                        continue
                    if str(_c("H4_OPEN_SWEEP_MODE", "send")).lower() != "send":
                        sent[wk] = "observe"
                        log.info("H4OS_WAIT key=%s side=%s", key, wt["side"])
                        continue
                    text = format_wait(wt)
                    pending[_digest(text)] = {"event": wt, "kind": "wait"}
                    wkeys.add(key); msgs.append(text)
                    _PENDING_CARDS[text] = (wt, m15)
                    log.info("H4OS_WAIT_CARD key=%s side=%s depth_atr=%.2f", key, wt["side"], wt["sweep_depth_atr"])
                    continue
                if reason != "ok":
                    sent[key] = "skip:" + reason  # one decision per H4 candle
                    if key not in _SKIP_LOGGED:
                        _SKIP_LOGGED.add(key)
                        log.info("H4OS_SKIP key=%s side=%s reason=%s risk_atr=%.2f h1=%s",
                                 key, e["side"], ",".join(e["rejects"]), e["risk_atr"], e["h1_bias"])
                    continue
                tc = _dt(e["trigger_close_utc"])
                if now - tc > ttl:
                    sent[key] = "late"
                    log.info("H4OS_LATE key=%s trigger_close=%s", key, e["trigger_close_utc"])
                    continue
                # Anti-late: price after the trigger already hit the stop or
                # ran more than H4OS_MAX_RUN_R toward the target.
                moved, run = price_moved(e, m15, float(_c("H4OS_MAX_RUN_R", 0.5)))
                if moved:
                    sent[key] = "moved"
                    log.info("H4OS_MOVED key=%s run_r=%.2f", key, run)
                    continue
                # Stage93: never the opposite way while a delivered H4 Open
                # Drive trade on this same H4 candle is still open.
                try:
                    import h4_open_drive
                    d_side = h4_open_drive.active_side(symbol, t0.isoformat())
                except Exception:
                    d_side = ""
                if d_side and d_side != e["side"]:
                    sent[key] = "skip:drive_open_opposite"
                    log.info("H4OS_SKIP key=%s side=%s reason=drive_open_opposite", key, e["side"])
                    continue
                why = _entry_block(e, market, now, pending)
                if why:
                    sent[key] = "skip:" + why
                    log.info("H4OS_SKIP key=%s side=%s reason=%s", key, e["side"], why)
                    continue
                e["news_checked"] = bool(news_ok)
                mode = str(_c("H4_OPEN_SWEEP_MODE", "send")).lower()
                if mode != "send":
                    sent[key] = "observe"
                    log.info("H4OS_OBSERVE key=%s side=%s entry=%s stop=%s tp1=%s tp2=%s",
                             key, e["side"], e["entry"], e["stop"], e["tp1"], e["tp2"])
                    continue
                # An undelivered ⏳ card is superseded by the entry itself.
                for dg, item in list(pending.items()):
                    if (item or {}).get("kind") == "wait" and item["event"].get("key") == key:
                        pending.pop(dg, None)
                        stale = format_wait(item["event"])
                        if stale in msgs:
                            msgs.remove(stale); _PENDING_CARDS.pop(stale, None)
                text = format_message(e)
                pending[_digest(text)] = {"event": e, "kind": "entry"}
                pkeys.add(key)
                msgs.append(text)
                _PENDING_CARDS[text] = (e, m15)
                log.info("H4OS_SIGNAL key=%s side=%s entry=%s", key, e["side"], e["entry"])
        except Exception:
            log.exception("H4OS %s", symbol)
    # Stage94: a ⏳ card whose candle got decided in THIS scan (entry sent,
    # ❌/⌛, filtered, late, moved, observe) must not go out with it.
    for dg, item in list(pending.items()):
        if (item or {}).get("kind") != "wait":
            continue
        key = (item.get("event") or {}).get("key")
        if key in sent:
            pending.pop(dg, None)
            stale = format_wait(item["event"])
            if stale in msgs:
                msgs.remove(stale); _PENDING_CARDS.pop(stale, None)
    if len(sent) > 800:
        state["sent"] = dict(list(sent.items())[-600:])
    if len(_SKIP_LOGGED) > 3000:
        _SKIP_LOGGED.clear()
    _save(state)
    return msgs


def mark_delivered(text: str) -> bool:
    state = _load()
    item = (state.get("pending") or {}).pop(_digest(text), None)
    if not item:
        return False
    e = item["event"]
    if item.get("kind") == "wait":
        state.setdefault("sent", {})[e["key"] + "|wait"] = "sent"
        state.setdefault("watch", {})[e["key"]] = {"event": e}
        _save(state)
        _PENDING_CARDS.pop(text, None)
        return True
    state.setdefault("sent", {})[e["key"]] = "sent"
    state.setdefault("watch", {}).pop(e["key"], None)
    state.setdefault("active", {})[e["key"]] = {"event": e, "tp1": False, "notified": []}
    _save(state)
    _PENDING_CARDS.pop(text, None)
    return True


def active_side(symbol: str, t0_iso: str) -> str:
    """Stage94: side of a delivered, still-open Sweep trade on this H4 candle
    ('' if none). Drive uses it, so the two modules never hold opposite
    trades on one candle - the same guard Sweep already applies to Drive."""
    item = (_load().get("active") or {}).get(f"{symbol}|{t0_iso}")
    return ((item or {}).get("event") or {}).get("side", "")


# Человеческие названия для журнала /h4sweep и /h4drive.
REASON_RU = {"stop_too_wide": "стоп шире лимита", "h1_not_aligned": "H1 не по направлению",
             "h1_against": "H1 против", "h4_against": "H4 против", "news": "новости",
             "drive_open_opposite": "против открытой сделки Drive",
             "sweep_open_opposite": "против открытой сделки Sweep",
             "open_opposite": "против открытой сделки другого модуля",
             "usd_limit": "уже есть сделка на то же движение доллара"}
RESULT_RU = {"SL": "стоп", "TP1_BE": "TP1 + безубыток", "TP2": "TP2", "TIMEOUT": "по времени"}


def side_ru(side: str) -> str:
    return "ПОКУПКА" if side == "LONG" else "ПРОДАЖА"


def why_no_entry(decision: str) -> str:
    """Stage96: the exact reason in «⌛ БЕЗ ВХОДА» (was «отсеян фильтрами»
    for every case, even late / observe / an opposite open trade)."""
    d = str(decision or "")
    fixed = {"late": "сигнал найден поздно", "moved": "цена ушла до отправки",
             "observe": "режим наблюдения"}
    if d in fixed:
        return fixed[d]
    if d.startswith("skip:"):
        return "вход отсеян: " + REASON_RU.get(d[5:], d[5:])
    return "вход не отправлен"


def hours_label(minutes) -> str:
    """«2 ч», «1 ч 30 мин», «45 мин» - window labels follow the config."""
    m = int(minutes)
    h, r = divmod(m, 60)
    if not h:
        return f"{r} мин"
    return f"{h} ч" + (f" {r} мин" if r else "")


# ───────────────────────────── сопровождение ─────────────────────────────
_RESULT_TEXT = {
    "SL": "❌ Стоп",
    "TP1": "✅ TP1 взят — половину закрыть, стоп в безубыток",
    "TP1_BE": "➖ Остаток закрыт в безубыток (после TP1)",
    "TP2": "🎯 TP2 взят",
    "TIMEOUT": "⏱ Закрыто по времени",
}
WEEKEND_NOTE = " (пятница, перед выходными)"


def followups(market: dict, now: datetime | None = None) -> list[tuple[str, str]]:
    """(id, text) messages for delivered trades: TP1 / SL / BE / TP2 / timeout."""
    now = now or datetime.now(timezone.utc)
    state = _load(); active = state.setdefault("active", {}); out = []
    out += _watch_followups(state, market, now)
    try:
        _shadow_update(state, market, now)
    except Exception:
        log.exception("H4OS_SHADOW_FAILED")
    if not _c("H4OS_FOLLOWUPS", True):
        _save(state)
        return out
    for key, item in list(active.items()):
        e = item.get("event") or {}
        by = market.get(e.get("symbol")) or {}
        m15 = _final_m15(by)
        if not m15:
            continue
        o = with_costs(e, simulate(e, m15))
        item["outcome"] = o
        events = []
        if o["tp1"]:
            events.append("TP1")
        if o["result"] in ("SL", "TP1_BE", "TP2", "TIMEOUT"):
            events.append(o["result"])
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


def _shadow_update(state: dict, market: dict, now: datetime) -> None:
    """Stage109: чем закончились бы развороты, которые остановил фильтр.

    Только журнал: ни карточек, ни влияния на входы. Итог считает тот же
    simulate() и с тем же спредом, что у отправленных сделок."""
    if not _c("STAGE109_SWEEP_SHADOW", True):
        return
    sent, open_ = state.get("sent", {}), state.setdefault("shadow", {})
    done = state.setdefault("shadow_results", [])
    known = {r["key"] for r in done} | set(open_)
    for symbol in _c("H4OS_PAIRS", None) or cfg.PAIRS:
        by = market.get(symbol) or {}
        m15 = _final_m15(by)
        if not m15:
            continue
        h1 = closed_candles(by.get("H1") or [], 60)
        h4 = closed_candles(by.get("H4") or [], 240)
        for t0 in session_opens_between(_dt(m15[0].dt) + timedelta(hours=4), now):
            key = f"{symbol}|{t0.isoformat()}"
            why = str(sent.get(key, ""))
            if key in known or not why.startswith("skip:"):
                continue
            e, _ = evaluate_window(symbol, m15, h1, h4, t0, None, apply_filters=False)
            if e is not None:
                open_[key] = {"why": why[5:], "event": {k: e[k] for k in (
                    "key", "symbol", "side", "t0", "session", "entry", "stop", "tp1", "tp2", "risk", "risk_atr",
                    "sweep_depth_atr", "rejects", "trigger_close_utc")}}
        for key, item in list(open_.items()):
            e = item["event"]
            if e["symbol"] != symbol:
                continue
            start = _dt(e["trigger_close_utc"])
            if start < _dt(m15[0].dt):
                open_.pop(key)  # свечи сделки уже ушли из загрузки — итог не выдумываем
                continue
            o = with_costs(e, simulate(e, m15))
            if o["result"] != "OPEN":
                open_.pop(key)
                done.append({"key": key, "symbol": symbol, "side": e["side"], "t0": e["t0"], "session": e["session"],
                             "why": item["why"], "rejects": "+".join(e["rejects"]), "risk_atr": round(e["risk_atr"], 2),
                             "sweep_depth_atr": round(e["sweep_depth_atr"], 2), "result": o["result"], "r": o["r"],
                             "closed": o["closed_dt"]})
    state["shadow_results"] = done[-600:]


def shadow_lines(state: dict) -> list[str]:
    """Строки для /h4sweep и выгрузки: итог отсеянных по причине."""
    by: dict[str, list[float]] = {}
    for r in state.get("shadow_results") or []:
        if isinstance(r.get("r"), (int, float)):
            by.setdefault(r["why"], []).append(r["r"])
    return [f"  {REASON_RU.get(k, k)}: {len(v)} · в плюс {sum(x > 0 for x in v)} · было бы {sum(v):+.1f}R"
            for k, v in sorted(by.items(), key=lambda kv: -len(kv[1]))]


def _watch_followups(state: dict, market: dict, now: datetime) -> list[tuple[str, str]]:
    """Resolve delivered ⏳ cards: no reversal in the window, or the reversal
    came but the entry was filtered / late. A delivered entry closes the
    watch itself (mark_delivered)."""
    out = []
    watch = state.setdefault("watch", {})
    sent = state.get("sent", {})
    for key, item in list(watch.items()):
        e = item.get("event") or {}
        t0 = _dt(e.get("t0"))
        if key in state.get("active", {}) or not t0:
            watch.pop(key, None); continue
        if any((v or {}).get("kind", "entry") == "entry" and (v or {}).get("event", {}).get("key") == key
               for v in (state.get("pending") or {}).values()):
            continue
        by = market.get(e.get("symbol")) or {}
        m15 = _final_m15(by)
        h1 = closed_candles(by.get("H1") or [], 60)
        h4 = closed_candles(by.get("H4") or [], 240)
        ev, reason = evaluate_window(e["symbol"], m15, h1, h4, t0, None, apply_filters=False) if m15 else (None, "")
        s = e["symbol"]; side = "ПОКУПКА" if e["side"] == "LONG" else "ПРОДАЖА"
        if ev is not None:
            dec = str(sent.get(key, ""))
            if dec == "sent":
                watch.pop(key, None); continue
            if not dec:
                # Stage95: the live scan never decided this candle (bot down /
                # data late past the scan range) - don't keep it in /h4sweep
                # «ждём разворот» forever.
                if now - t0 > timedelta(hours=8):
                    watch.pop(key, None)
                continue
            why = why_no_entry(dec)
            if ev["side"] != e["side"]:
                why = "разворот случился в обратную сторону — " + why
            out.append((f"{key}|NOENTRY", f"{HEADER} · {s} · ⌛ БЕЗ ВХОДА ({side})\n"
                                          f"Разворот был, но {why}."))
        elif reason == "no_setup_window_closed":
            out.append((f"{key}|NOREV", f"{HEADER} · {s} · ⌛ РАЗВОРОТА НЕ БЫЛО ({side})\n"
                                        f"Окно {hours_label(_c('H4OS_WINDOW_MINUTES', 120))} закрылось: после снятия {fmt(s, e['sweep_price'])} M15 не закрылась "
                                        f"{'выше максимума' if e['side'] == 'LONG' else 'ниже минимума'} после открытия."))
        elif now - t0 > timedelta(hours=8):
            watch.pop(key, None)
    return out


def mark_followup_delivered(fid: str) -> None:
    state = _load(); active = state.setdefault("active", {})
    key, ev = fid.rsplit("|", 1)
    if ev in ("NOENTRY", "NOREV"):
        item = state.setdefault("watch", {}).pop(key, None)
        if item:
            e = item["event"]
            state.setdefault("waits", []).append({"key": key, "symbol": e["symbol"], "side": e["side"],
                                                  "result": ev, "t0": e["t0"]})
            state["waits"] = state["waits"][-300:]
        _save(state)
        return
    item = active.get(key)
    if not item:
        return
    item.setdefault("notified", []).append(fid)
    if ev in ("SL", "TP1_BE", "TP2", "TIMEOUT"):
        e = item["event"]
        r = (item.get("outcome") or {}).get("r")
        state.setdefault("results", []).append({"key": key, "symbol": e["symbol"], "side": e["side"],
                                                "session": e["session"], "result": ev, "r": r,
                                                "t0": e["t0"]})
        active.pop(key, None)
    state["results"] = state.get("results", [])[-300:]
    _save(state)


def stats_text() -> str:
    state = _load()
    res = state.get("results", [])
    active = state.get("active", {})
    lines = [f"{HEADER} · ЖУРНАЛ", f"Режим: {_c('H4_OPEN_SWEEP_MODE', 'send')} · ждём разворот: "
             f"{len(state.get('watch', {}))} · открытых сделок: {len(active)}"]
    waits = state.get("waits", [])
    if waits:
        nr = sum(1 for w in waits if w["result"] == "NOREV")
        lines.append(f"«Ждём разворот» без входа: {len(waits)} (разворота не было {nr})")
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
        lines.append("Сетапы, отсеянные фильтрами: " + ", ".join(f"{REASON_RU.get(k, k)} {v}" for k, v in by.items()))
    shadow = shadow_lines(state)
    if shadow:
        lines += ["Чем закончились бы отсеянные (за вычетом спреда):", *shadow]
    return "\n".join(lines)
