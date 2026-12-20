"""ДНЕВНОЙ БЛОК ОТКАЗА (Daily CRT + rejection block) — план на день и вход в Лондон.

Модель (ПРОДАЖИ, покупки — зеркально):
 1. День считается по закрытию Нью-Йорка 17:00 (как у брокера, AvaTrade),
    свечи D1 собираются из закрытых H1. D1 Twelve Data (20:00–20:00 UTC) для
    этой модели НЕ используется — это другая свеча, чем в терминале.
 2. Свеча 1 (A) — позавчерашний день, свеча отказа (B) — вчерашний.
    B снимает максимум A минимум на RB_MIN_SWEEP_DATR × ATR(D1) и закрывается
    ВНУТРИ диапазона A. Верхняя тень B — не меньше RB_MIN_WICK_SHARE её
    диапазона. Свеча, снявшая обе границы A, — неоднозначна, пропуск.
 3. Блок отказа = зона от верха тела B до конца её тени. 50% тени — лучшая
    зона для продажи. Отмена — закрытие M30 выше тени.
 4. Цель 1 — середина свечи A, цель 2 — минимум свечи A.
 5. Сегодня ждём Лондон: 08:00–11:00 по местному времени Лондона
    (зимой 08:00–11:00 UTC, летом 07:00–10:00 UTC — переход автоматический).
    Если до Лондона цель 2 уже взята или блок пробит — сделки нет.
 6. Подтверждение на M30 (M30 собирается из двух закрытых M15, без новых
    запросов к Twelve Data): цена зашла в блок → медвежья M30 закрылась НИЖЕ
    блока телом не меньше RB_CONFIRM_BODY_ATR × ATR(M30). Вход — закрытие этой
    M30. Нет возврата в блок или нет реакции до конца окна — сделки нет.

Модуль — ПРЕДУПРЕЖДЕНИЕ И ПЛАН. Он не входит в семьи KILLER и не влияет на
направление брифинга: та же дневная свеча уже учтена в D1-тренде брифинга,
двойной счёт запрещён (layer19). Только закрытые свечи, без перерисовки;
одна функция evaluate() — и для живого скана, и для тестов, и для брифинга.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import config as cfg
import market_hours
from analysis import Candle, analyze_tf, atr, closed_candles, split_pair

log = logging.getLogger("fxbot.rejection_block_d1")
NY = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
AMS = ZoneInfo("Europe/Amsterdam")
HEADER = "🧱 ДНЕВНОЙ БЛОК ОТКАЗА"
_PENDING_CARDS: dict[str, tuple[str, dict, dict, dict]] = {}

CANCEL_RU = {
    "TARGET_TAKEN_EARLY": "цель уже взята до Лондона — сделку не догоняем",
    "BROKEN_EARLY": "блок пробит ещё до Лондона (закрытие M30 за тенью)",
    "BROKEN": "блок пробит: M30 закрылась за тенью — это уже пробой, а не отказ",
    "NO_RETEST": "в Лондон цена не вернулась в блок — сделки нет",
    "NO_REACTION": "цена была в блоке, но реакции с импульсом не было — сделки нет",
    "MOVED_WITHOUT_ENTRY": "цена ушла к цели без подтверждения — вход не догоняем",
}


# ───────────────────────────── настройки и мелочи ─────────────────────────────
def _c(name: str, default):
    return getattr(cfg, name, default)


def pip_size(symbol: str) -> float:
    return 0.01 if "JPY" in symbol else 0.0001


def spread_price(symbol: str) -> float:
    table = dict(_c("H4OS_SPREAD_PIPS", {}))
    pips = float(table.get(symbol, _c("H4OS_DEFAULT_SPREAD_PIPS", 1.2)))
    return max(0.0, pips) * pip_size(symbol)


def fmt(symbol: str, v) -> str:
    try:
        return f"{float(v):.3f}" if "JPY" in symbol else f"{float(v):.5f}"
    except (TypeError, ValueError):
        return "—"


def _dt(value) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    raw = str(value or "").strip().replace("Z", "+00:00")
    if not raw:
        return None
    try:
        d = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def _ams(iso_or_dt) -> str:
    d = _dt(iso_or_dt)
    return d.astimezone(AMS).strftime("%H:%M") if d else "—"


_WD = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")


def day_ru(s: dict, now: datetime | None = None) -> str:
    """«сегодня» / «понедельник 14.12» — для какого дня план."""
    d = date.fromisoformat(s["c_date"])
    today = (now or datetime.now(timezone.utc)).astimezone(LONDON).date()
    return "сегодня" if d == today else f"{_WD[d.weekday()]} {d.strftime('%d.%m')}"


def side_ru(side: str) -> str:
    return "ПРОДАЖИ" if side == "SHORT" else "ПОКУПКИ"


def _pairs() -> list[str]:
    raw = _c("RB_PAIRS", None)
    return list(raw) if raw else list(cfg.PAIRS)


# ───────────────────────────── дни по закрытию Нью-Йорка ─────────────────────────────
@dataclass
class Day:
    date: str
    start: datetime
    end: datetime
    open: float
    high: float
    low: float
    close: float
    bars: int

    def as_dict(self) -> dict:
        return {"date": self.date, "start": self.start.isoformat(), "end": self.end.isoformat(),
                "open": self.open, "high": self.high, "low": self.low, "close": self.close,
                "bars": self.bars}


def session_date(opened_utc: datetime) -> date:
    """FX-день заканчивается в 17:00 Нью-Йорка; бар, открытый в 17:00 NY, — уже следующий день."""
    return (opened_utc.astimezone(NY) + timedelta(hours=7)).date()


def day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime.combine(d - timedelta(days=1), dtime(17, 0), NY).astimezone(timezone.utc)
    end = datetime.combine(d, dtime(17, 0), NY).astimezone(timezone.utc)
    return start, end


def ny_days(h1: list[Candle], now: datetime) -> list[Day]:
    """Только ЗАВЕРШЁННЫЕ FX-дни из закрытых H1 (частичный первый день отбрасывается)."""
    groups: dict[date, list[Candle]] = {}
    for c in h1:
        t = _dt(c.dt)
        if t is None:
            continue
        groups.setdefault(session_date(t), []).append(c)
    need = int(_c("RB_MIN_DAY_H1_BARS", 18))
    complete = _c("STAGE101_RB_DAY_COMPLETE", True)
    settle = timedelta(minutes=float(_c("STAGE101_RB_DAY_SETTLE_MINUTES", 5)))
    stale = timedelta(minutes=float(_c("STAGE100_RB_STALE_DATA_MINUTES", 90)))
    out = []
    for d in sorted(groups):
        bars = groups[d]
        start, end = day_bounds(d)
        if end > now or len(bars) < need or market_hours.is_holiday_date(d):
            continue
        if complete:
            # Stage101: день закрыт, только когда пришёл его ПОСЛЕДНИЙ час (16:00 NY) и прошло
            # несколько минут после 17:00 NY. Иначе в 22:01 UTC при лаге Twelve Data день из
            # 23 часов считался готовым — карточка плана уходила по неполной свече отказа.
            last = _dt(bars[-1].dt)
            if now < end + settle:
                continue
            if (last is None or last < end - timedelta(hours=1)) and now < end + stale:
                continue
        # Первый бар должен начинать день (иначе это обрезанное начало истории).
        first = _dt(bars[0].dt)
        if first is None or first > start + timedelta(hours=3):
            continue
        out.append(Day(d.isoformat(), start, end, bars[0].open, max(b.high for b in bars),
                       min(b.low for b in bars), bars[-1].close, len(bars)))
    return out


def next_trading_date(d: date) -> date:
    n = d + timedelta(days=1)
    while n.weekday() >= 5 or market_hours.is_holiday_date(n):  # выходные и праздники — FX-дня нет
        n += timedelta(days=1)
    return n


def london_window(c_date: date) -> tuple[datetime, datetime]:
    start = datetime.combine(c_date, dtime(int(_c("RB_LONDON_START_LOCAL", 8)), 0), LONDON).astimezone(timezone.utc)
    return start, start + timedelta(hours=float(_c("RB_WINDOW_HOURS", 3)))


# ───────────────────────────── геометрия блока ─────────────────────────────
def geometry(a, b, datr: float) -> dict | None:
    """Общие правила блока отказа для живого скана и статистики.

    a, b — объекты с open/high/low/close (свеча 1 и свеча отказа)."""
    if datr <= 0:
        return None
    width_a = a.high - a.low
    if width_a < datr * float(_c("RB_MIN_REF_RANGE_DATR", 0.40)):
        return None
    need = datr * float(_c("RB_MIN_SWEEP_DATR", 0.05))
    up = b.high > a.high + need and a.low < b.close < a.high
    down = b.low < a.low - need and a.low < b.close < a.high
    if up == down:  # ничего не снято или сняты обе границы
        return None
    rng = max(b.high - b.low, 1e-12)
    min_wick = float(_c("RB_MIN_WICK_SHARE", 0.30))
    if up:
        body_edge = max(b.open, b.close)
        wick = b.high - body_edge
        if wick / rng < min_wick:
            return None
        g = {"side": "SHORT", "zone_top": b.high, "zone_bottom": body_edge,
             "stop_level": b.high, "target1": (a.high + a.low) / 2, "target2": a.low,
             "swept_level": a.high, "sweep_datr": (b.high - a.high) / datr}
    else:
        body_edge = min(b.open, b.close)
        wick = body_edge - b.low
        if wick / rng < min_wick:
            return None
        g = {"side": "LONG", "zone_top": body_edge, "zone_bottom": b.low,
             "stop_level": b.low, "target1": (a.high + a.low) / 2, "target2": a.high,
             "swept_level": a.low, "sweep_datr": (a.low - b.low) / datr}
    g["zone_mid"] = (g["zone_top"] + g["zone_bottom"]) / 2
    g["wick_share"] = wick / rng
    # Насколько глубоко свеча отказа закрылась внутри свечи 1 (0 — у границы, 1 — у противоположной).
    g["close_depth"] = ((a.high - b.close) / width_a if g["side"] == "SHORT" else (b.close - a.low) / width_a)
    g["rejection_body"] = (b.close < b.open) if g["side"] == "SHORT" else (b.close > b.open)
    return g


def entry_edge(s: dict) -> float:
    """Граница блока со стороны цены: для продаж — низ (верх тела), для покупок — верх."""
    return s["zone_bottom"] if s["side"] == "SHORT" else s["zone_top"]


def detect(symbol: str, h1: list[Candle], now: datetime) -> dict | None:
    """Блок отказа на последнем завершённом FX-дне (или None)."""
    days = ny_days(h1, now)
    if len(days) < 2:
        return None
    a, b = days[-2], days[-1]
    if next_trading_date(date.fromisoformat(a.date)) != date.fromisoformat(b.date):
        return None  # между свечами пропущен день — пара несравнима
    # Stage101: средний дневной диапазон — по дням ДО свечи отказа (как в /rb_stats):
    # порог не должен зависеть от самой проверяемой свечи.
    recent = days[:-1][-10:] if _c("STAGE101_RB_DATR_BEFORE_B", True) else days[-10:]
    datr = sum(d.high - d.low for d in recent) / len(recent)
    g = geometry(a, b, datr)
    if not g:
        return None
    c_date = next_trading_date(date.fromisoformat(b.date))
    w0, w1 = london_window(c_date)
    _, c_end = day_bounds(c_date)
    if now >= c_end:
        return None
    g.update({
        "key": f"{symbol}|{b.date}|{g['side']}", "symbol": symbol,
        "a": a.as_dict(), "b": b.as_dict(), "datr": datr,
        "h1_atr": _h1_atr_before(h1, b.end, datr),
        "c_date": c_date.isoformat(), "c_start": b.end.isoformat(), "c_end": c_end.isoformat(),
        "window_start": w0.isoformat(), "window_end": w1.isoformat(),
    })
    return g


def _h1_atr_before(h1: list[Candle], end: datetime, datr: float) -> float:
    """ATR(H1) только по барам до закрытия свечи отказа — стоп не плавает в течение дня (STAGE100)."""
    if _c("STAGE100_RB_FROZEN_ATR", True):
        h1 = [c for c in h1 if (_dt(c.dt) or end) < end]
    return atr(h1[-60:], 14) if len(h1) >= 16 else datr / 5


# ───────────────────────────── M30 из M15 ─────────────────────────────
def m30_from_m15(m15: list[Candle]) -> list[Candle]:
    """Склейка закрытых M15 в M30 (сетка :00/:30 UTC). Незавершённая последняя M30 отбрасывается."""
    buckets: dict[datetime, list[Candle]] = {}
    for c in m15:
        t = _dt(c.dt)
        if t is None:
            continue
        key = t.replace(minute=0 if t.minute < 30 else 30, second=0, microsecond=0)
        buckets.setdefault(key, []).append(c)
    keys = sorted(buckets)
    out = []
    for i, k in enumerate(keys):
        bars = buckets[k]
        complete = len(bars) >= 2 or i < len(keys) - 1  # одиночная M15 в середине = пропуск данных
        if not complete:
            continue
        out.append(Candle(k.strftime("%Y-%m-%d %H:%M:%S"), bars[0].open, max(x.high for x in bars),
                          min(x.low for x in bars), bars[-1].close))
    return out


def _news_hit(symbol: str, events, moment: datetime) -> str:
    if not events:
        return ""
    base, quote = split_pair(symbol)
    span = float(_c("RB_NEWS_MINUTES", 30)) * 60
    for ev in events:
        try:
            if str(getattr(ev, "impact", "")).upper() != "HIGH" or getattr(ev, "currency", "") not in (base, quote):
                continue
            if abs((_dt(getattr(ev, "dt_utc")) - moment).total_seconds()) <= span:
                return f"{ev.currency} {getattr(ev, 'title', '')}".strip()
        except Exception:
            continue
    return ""


def news_in_window(symbol: str, events, s: dict) -> list[str]:
    """HIGH-новости по валютам пары от начала Лондона до конца FX-дня — для советов."""
    if not events:
        return []
    base, quote = split_pair(symbol)
    w0, c_end = _dt(s["window_start"]), _dt(s["c_end"])
    out = []
    for ev in events:
        try:
            t = _dt(getattr(ev, "dt_utc"))
            if (str(getattr(ev, "impact", "")).upper() == "HIGH" and getattr(ev, "currency", "") in (base, quote)
                    and w0 - timedelta(hours=1) <= t <= c_end):
                out.append(f"{_ams(t)} {ev.currency} {getattr(ev, 'title', '')}".strip())
        except Exception:
            continue
    return out[:3]


# ───────────────────────────── состояние сетапа ─────────────────────────────
def evaluate(s: dict, m15: list[Candle], now: datetime, events=None) -> dict:
    """Детерминированный статус по закрытым свечам: PLAN / WAIT / AT_BLOCK / ENTRY / CANCELLED."""
    sym, side = s["symbol"], s["side"]
    sign = -1 if side == "SHORT" else 1
    c_start, w0, w1 = _dt(s["c_start"]), _dt(s["window_start"]), _dt(s["window_end"])
    grace = timedelta(minutes=float(_c("RB_CONFIRM_GRACE_MIN", 30)))
    all_m30 = m30_from_m15(m15)
    m30 = [b for b in all_m30 if _dt(b.dt) >= c_start]
    base30 = ([b for b in all_m30 if _dt(b.dt) < w0] if _c("STAGE100_RB_FROZEN_ATR", True) else all_m30)
    atr30 = atr(base30[-40:], 14) if len(base30) >= 16 else s["h1_atr"] * 0.7
    edge, stop_level, t2 = entry_edge(s), s["stop_level"], s["target2"]

    def beyond_stop(b):  # закрытие за тенью
        return b.close > stop_level if side == "SHORT" else b.close < stop_level

    def hit_target(b):
        return b.low <= t2 if side == "SHORT" else b.high >= t2

    def in_block(b):
        return b.high >= edge if side == "SHORT" else b.low <= edge

    res = {"status": "PLAN", "m30": m30, "atr30": atr30, "touch": None, "entry": None, "reason": ""}
    for b in m30:
        if _dt(b.dt) >= w0:
            break
        if hit_target(b):
            res.update(status="CANCELLED", reason="TARGET_TAKEN_EARLY", at=b.dt)
            return res
        if beyond_stop(b):
            res.update(status="CANCELLED", reason="BROKEN_EARLY", at=b.dt)
            return res
    touch = None
    extreme = None
    body_need = float(_c("RB_CONFIRM_BODY_ATR", 0.6)) * atr30
    for b in m30:
        t = _dt(b.dt)
        if t < w0:
            continue
        if t >= w1 + (grace if touch else timedelta(0)):
            break
        if beyond_stop(b):
            res.update(status="CANCELLED", reason="BROKEN", at=b.dt, touch=touch)
            return res
        if touch is None and in_block(b):
            touch = {"dt": b.dt, "price": b.high if side == "SHORT" else b.low}
            extreme = touch["price"]
        if touch is None:
            if hit_target(b):
                res.update(status="CANCELLED", reason="MOVED_WITHOUT_ENTRY", at=b.dt)
                return res
            continue
        extreme = max(extreme, b.high) if side == "SHORT" else min(extreme, b.low)
        body = (b.open - b.close) * (-sign)
        closed_out = (b.close < edge) if side == "SHORT" else (b.close > edge)
        if body >= body_need and closed_out:
            if (b.close <= t2) if side == "SHORT" else (b.close >= t2):
                res.update(status="CANCELLED", reason="MOVED_WITHOUT_ENTRY", at=b.dt, touch=touch)
                return res
            entry = b.close
            buf = float(_c("RB_STOP_BUFFER_ATR", 0.15)) * s["h1_atr"] + spread_price(sym)
            stop = (max(stop_level, extreme) + buf) if side == "SHORT" else (min(stop_level, extreme) - buf)
            risk = abs(entry - stop)
            t1 = s["target1"]
            tp1 = t1 if risk > 0 and (entry - t1) * (-sign) >= 0.3 * risk else None
            rr = abs(t2 - entry) / risk if risk > 0 else 0.0
            close_utc = t + timedelta(minutes=30)
            news = _news_hit(sym, events, close_utc)
            ok = rr >= float(_c("RB_MIN_RR", 1.5)) and not news
            why = ("новость HIGH рядом: " + news) if news else (
                f"риск/цель 1:{rr:.2f} меньше 1:{float(_c('RB_MIN_RR', 1.5)):.1f}" if not ok else "")
            res.update(status="ENTRY", touch=touch, entry={
                "dt": b.dt, "close_utc": close_utc.isoformat(), "entry": entry, "stop": stop,
                "tp1": tp1, "tp2": t2, "risk": risk, "rr": rr, "ok": ok, "why_not": why,
                "body_atr": body / atr30 if atr30 > 0 else 0.0})
            return res
        if hit_target(b):
            res.update(status="CANCELLED", reason="MOVED_WITHOUT_ENTRY", at=b.dt, touch=touch)
            return res
    covered = (_dt(all_m30[-1].dt) + timedelta(minutes=30)) if all_m30 else None
    stale = timedelta(minutes=float(_c("STAGE100_RB_STALE_DATA_MINUTES", 90)))

    def passed(deadline: datetime) -> bool:
        # Решение «по времени» — только когда свечи до дедлайна уже пришли (или данных нет слишком долго).
        if not _c("STAGE100_RB_DATA_COVERAGE", True):
            return now >= deadline
        return now >= deadline and ((covered is not None and covered >= deadline) or now >= deadline + stale)

    if passed(w1 + grace) or (touch is None and passed(w1)):
        res.update(status="CANCELLED", reason="NO_REACTION" if touch else "NO_RETEST", touch=touch)
        return res
    if now < w0:
        res["status"] = "PLAN"
    else:
        res["status"] = "AT_BLOCK" if touch else "WAIT"
        res["touch"] = touch
    return res


def track(s: dict, entry: dict, m15: list[Candle], now: datetime) -> list[dict]:
    """Сопровождение по закрытым M15: TP1 (половина + безубыток), TP2, стоп, время."""
    side = s["side"]
    sign = -1 if side == "SHORT" else 1
    start = _dt(entry["close_utc"])
    hold_end = start + timedelta(hours=float(_c("RB_MAX_HOLD_HOURS", 30)))
    try:
        import h4_open_sweep
        if _c("H4OS_CLOSE_BEFORE_WEEKEND", True):
            hold_end = min(hold_end, h4_open_sweep.weekend_close_after(start))
    except Exception:
        pass
    stop, risk = entry["stop"], entry["risk"] or 1e-12
    tp1, tp2 = entry.get("tp1"), entry["tp2"]
    events, half, realized = [], False, 0.0
    last = None
    for c in m15:
        t = _dt(c.dt)
        if t is None or t < start:
            continue
        close_t = t + timedelta(minutes=15)
        if close_t > hold_end:
            break
        last = c
        hit_stop = c.high >= stop if side == "SHORT" else c.low <= stop
        if hit_stop:  # консервативно: стоп раньше цели внутри одной M15
            r = 0.0 if half else -1.0
            events.append({"kind": "BE" if half else "SL", "dt": c.dt, "price": stop,
                           "r": round(realized + (0.5 * r if half else r), 2), "final": True})
            return events
        if not half and tp1 is not None and ((c.low <= tp1) if side == "SHORT" else (c.high >= tp1)):
            half = True
            realized = 0.5 * abs(tp1 - entry["entry"]) / risk
            stop = entry["entry"]
            events.append({"kind": "TP1", "dt": c.dt, "price": tp1, "r": round(realized, 2), "final": False})
        if (c.low <= tp2) if side == "SHORT" else (c.high >= tp2):
            part = 0.5 if half else 1.0
            r = realized + part * abs(tp2 - entry["entry"]) / risk
            events.append({"kind": "TP2", "dt": c.dt, "price": tp2, "r": round(r, 2), "final": True})
            return events
    if now >= hold_end and last is not None:
        if _c("STAGE101_RB_TIME_COVERAGE", True):
            # Stage101: «закрытие по времени» — по свече у конца удержания, а не по
            # последней пришедшей (при лаге Twelve Data цена была бы на часы старше).
            last_close = _dt(last.dt) + timedelta(minutes=15)
            stale = timedelta(minutes=float(_c("STAGE100_RB_STALE_DATA_MINUTES", 90)))
            if last_close < hold_end - timedelta(minutes=15) and now < hold_end + stale:
                return events
        part = 0.5 if half else 1.0
        r = realized + part * (last.close - entry["entry"]) * sign / risk
        events.append({"kind": "TIME", "dt": last.dt, "price": last.close, "r": round(r, 2), "final": True})
    return events


# ───────────────────────────── контекст D1 / брифинг ─────────────────────────────
def d1_bias(by_tf: dict) -> int:
    bars = closed_candles((by_tf or {}).get("D1") or [], 1440)
    v = analyze_tf("D1", "D1", bars) if len(bars) >= 20 else None
    return int(v.bias) if v else 0


def conflict_note(s: dict, brief_side: str | None = None, d1: int = 0) -> str:
    want = 1 if s["side"] == "LONG" else -1
    parts = []
    if brief_side in ("LONG", "SHORT") and (1 if brief_side == "LONG" else -1) != want:
        parts.append(f"брифинг даёт {side_ru(brief_side)}")
    if d1 and d1 != want:
        parts.append("тренд D1 " + ("вверх" if d1 > 0 else "вниз"))
    if not parts:
        return ""
    opp = "покупками" if s["side"] == "SHORT" else "продажами"
    return (f"⚠️ Блок отказа против направления: {' и '.join(parts)}, а блок — {side_ru(s['side'])}. "
            f"Осторожно с {opp} до Лондона; по блоку — только после подтверждения M30.")


def _status_short(s: dict, st: dict) -> str:
    sym = s["symbol"]
    status = st["status"]
    w0, w1 = _ams(s["window_start"]), _ams(s["window_end"])
    if status == "PLAN":
        return f"ждём Лондон {w0}–{w1}"
    if status == "WAIT":
        return f"Лондон идёт, цена ещё не в блоке (до {w1})"
    if status == "AT_BLOCK":
        return "цена в блоке — ждём реакцию M30"
    if status == "ENTRY":
        e = st["entry"]
        if st.get("late"):
            return f"подтверждение было в {_ams(e['close_utc'])}, карточка опоздала — вход не догоняем"
        tag = "вход дан" if e["ok"] else "подтверждение без входа"
        return f"{tag} в {_ams(e['close_utc'])} по {fmt(sym, e['entry'])} · стоп {fmt(sym, e['stop'])}"
    if status == "CANCELLED":
        return "отменён: " + CANCEL_RU.get(st.get("reason"), st.get("reason", ""))
    return status


def briefing_lines(symbol: str, by_tf: dict, brief_side: str | None = None,
                   now: datetime | None = None, events=None) -> list[str]:
    """1–2 строки для брифинга. Пусто, если блока нет. Только наблюдение."""
    if not (_c("RB_ENABLED", True) and _c("RB_BRIEFING_LINES", True)) or symbol not in _pairs():
        return []
    now = now or datetime.now(timezone.utc)
    h1 = _h1(by_tf)
    s = detect(symbol, h1, now)
    if not s:
        return []
    st = evaluate(s, _m15(by_tf), now, events)
    st = _sticky(s["key"], st)
    lines = [f"🧱 Блок отказа D1: {side_ru(s['side'])} · зона {fmt(symbol, s['zone_bottom'])}–{fmt(symbol, s['zone_top'])}"
             f" · цель {fmt(symbol, s['target2'])} · {_status_short(s, st)}"]
    if st["status"] in ("PLAN", "WAIT", "AT_BLOCK", "ENTRY") and not st.get("late"):
        note = conflict_note(s, brief_side, d1_bias(by_tf))
        if note:
            lines.append(note)
    return lines


# ───────────────────────────── тексты карточек ─────────────────────────────
def _context_line(s: dict, by_tf: dict) -> str:
    d1 = d1_bias(by_tf)
    want = 1 if s["side"] == "LONG" else -1
    if d1 == want:
        return "Тренд D1 по направлению блока — сценарий по тренду."
    if d1 == -want:
        return "⚠️ Тренд D1 против блока — это контртренд: фиксируй часть на цели 1."
    return "Тренд D1 нейтрален."


def format_plan(s: dict, by_tf: dict) -> str:
    sym = s["symbol"]
    which = "максимум" if s["side"] == "SHORT" else "минимум"
    return "\n".join([
        f"{HEADER} · {sym} · {side_ru(s['side'])} {'🔴' if s['side'] == 'SHORT' else '🟢'}",
        f"План на {day_ru(s)} · день закрыт в {_ams(s['c_start'])} (Амстердам)",
        "",
        f"Вчера цена сняла {which} позавчерашней свечи ({fmt(sym, s['swept_level'])}) и закрылась обратно внутри её диапазона.",
        f"🧱 Блок: {fmt(sym, s['zone_bottom'])}–{fmt(sym, s['zone_top'])} · 50% тени: {fmt(sym, s['zone_mid'])}",
        f"⛔ Отмена: закрытие M30 за {fmt(sym, s['stop_level'])}",
        f"🎯 Цель 1: {fmt(sym, s['target1'])} · Цель 2: {fmt(sym, s['target2'])}",
        f"🕘 Окно: Лондон {_ams(s['window_start'])}–{_ams(s['window_end'])} (Амстердам)",
        _context_line(s, by_tf),
        "Вход — только после реакции на M30, бот пришлёт отдельную карточку.",
        "🧪 Новый модуль — проверяем на демо",
    ])


def format_at_block(s: dict, st: dict, by_tf: dict) -> str:
    sym = s["symbol"]
    return "\n".join([
        f"⏳ {HEADER} · {sym} · цена в блоке",
        f"M30 {_ams(st['touch']['dt'])} зашла в блок {fmt(sym, s['zone_bottom'])}–{fmt(sym, s['zone_top'])}.",
        f"Ждём реакцию: {'медвежья' if s['side'] == 'SHORT' else 'бычья'} M30 с сильным телом и закрытием "
        f"{'ниже' if s['side'] == 'SHORT' else 'выше'} {fmt(sym, entry_edge(s))}.",
        f"Отмена: закрытие M30 за {fmt(sym, s['stop_level'])} · окно до {_ams(s['window_end'])}.",
        "Пока подтверждения нет — не входить.",
    ])


def format_entry(s: dict, st: dict, by_tf: dict) -> str:
    sym, e = s["symbol"], st["entry"]
    head = (f"✅ {HEADER} · {sym} · ВХОД {side_ru(s['side'])}" if e["ok"]
            else f"👁 {HEADER} · {sym} · ТОЛЬКО НАБЛЮДЕНИЕ")
    lines = [head,
             f"Подтверждение M30 {_ams(e['close_utc'])}: реакция от блока и импульс "
             f"{'вниз' if s['side'] == 'SHORT' else 'вверх'} ({e['body_atr']:.1f} ATR M30).",
             f"Вход: {fmt(sym, e['entry'])} · Стоп: {fmt(sym, e['stop'])}",
             (f"Цель 1: {fmt(sym, e['tp1'])} — закрыть половину, стоп в безубыток" if e.get("tp1") else
              "Цель 1: середина свечи уже позади — работаем сразу на цель 2"),
             f"Цель 2: {fmt(sym, e['tp2'])} · риск/цель 1:{e['rr']:.2f}"]
    if not e["ok"]:
        lines.append("Почему без входа: " + e["why_not"])
    lines.append(_context_line(s, by_tf))
    if not st.get("news_checked", True):
        lines.append("⚠️ Новости: календарь недоступен — проверь вручную")
    lines.append("🧪 Новый модуль — проверяем на демо")
    return "\n".join(lines)


def advice(s: dict, kind: str, by_tf: dict, events=None, st: dict | None = None) -> list[str]:
    short = s["side"] == "SHORT"
    sym = s["symbol"]
    tips = []
    if kind == "PLAN":
        tips.append(f"Не {'продавай' if short else 'покупай'} на открытии: ждём, пока цена сама зайдёт в блок.")
        tips.append(f"Лучшая зона — от 50% тени ({fmt(sym, s['zone_mid'])}) и {'выше' if short else 'ниже'}.")
        tips.append(f"Подтверждение: {'медвежья' if short else 'бычья'} M30 закрывается "
                    f"{'под' if short else 'над'} блоком сильным телом.")
        tips.append("Если до Лондона цель уже взята — сделки нет, не догоняем.")
    elif kind == "AT_BLOCK":
        tips.append("Цена в зоне — не входи заранее, дождись закрытия M30.")
        tips.append(f"Закрытие M30 за тенью ({fmt(sym, s['stop_level'])}) — блок сломан, сценарий отменён.")
        tips.append("Если реакции нет до конца окна — пропускаем день.")
    else:
        e = (st or {}).get("entry") or {}
        if e.get("ok"):
            tips.append("Риск на сделку — не больше 1% депозита (на демо — отработка правил).")
            tips.append("На цели 1 закрой половину и переведи стоп в безубыток.")
            tips.append("Цель 2 может занять 1–2 дня; в пятницу бот закроет до выходных.")
        else:
            tips.append("Картинка верная, но условия входа не выполнены — только наблюдаем.")
    d1 = d1_bias(by_tf)
    if d1 and d1 != (1 if s["side"] == "LONG" else -1):
        tips.append("Тренд D1 против блока — контртренд: бери частичную прибыль раньше.")
    news = news_in_window(sym, events, s)
    if news:
        tips.append("Новости HIGH: " + "; ".join(news) + " — за 30 мин до них стоп в безубыток или без входа.")
    return tips[:5]


# ───────────────────────────── картинки (стиль поста) ─────────────────────────────
_FONT_CACHE: dict = {}
BG, INK, GREY, RED, PINK, GREEN, LGREY = "#f1f1ef", "#121212", "#6b6b6b", "#e8401c", "#f4d4cc", "#1aa055", "#dedede"


def _font(size: int, bold: bool = False):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    from PIL import ImageFont
    paths = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else
             "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    try:  # matplotlib всегда несёт DejaVu — запасной путь для Railway
        from matplotlib import font_manager
        paths.append(font_manager.findfont(font_manager.FontProperties(
            family="DejaVu Sans", weight="bold" if bold else "normal"), fallback_to_default=True))
    except Exception:
        pass
    font = None
    for p in paths:
        try:
            font = ImageFont.truetype(p, size)
            break
        except (OSError, TypeError):
            continue
    if font is None:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _wrap(draw, text: str, font, width: int) -> list[str]:
    out = []
    for para in text.split("\n"):
        words, line = para.split(" "), ""
        for w in words:
            test = (line + " " + w).strip()
            if draw.textlength(test, font=font) <= width:
                line = test
            else:
                if line:
                    out.append(line)
                line = w
        out.append(line)
    return out


def _dashed(draw, x0, y, x1, color, width=2, dash=12, gap=8):
    x = x0
    while x < x1:
        draw.line((x, y, min(x + dash, x1), y), fill=color, width=width)
        x += dash + gap


def _tag(draw, x, y, text, fill=RED, color="#ffffff", size=26):
    f = _font(size, True)
    w = draw.textlength(text, font=f)
    draw.rounded_rectangle((x, y, x + w + 24, y + size + 16), radius=8, fill=fill)
    draw.text((x + 12, y + 6), text, fill=color, font=f)


def _header(im, draw, title: str, subtitle: str, body: list[tuple[str, bool]]) -> int:
    W = im.width
    y = 44
    for line in _wrap(draw, title, _font(60, True), W - 120):
        draw.text((60, y), line, fill=INK, font=_font(60, True)); y += 70
    for line in _wrap(draw, subtitle, _font(56, True), W - 120):
        draw.text((60, y), line, fill=RED, font=_font(56, True)); y += 66
    y += 14
    for text, bold in body:
        f = _font(30, bold)
        for line in _wrap(draw, text, f, W - 120):
            draw.text((60, y), line, fill=INK if bold else "#333333", font=f); y += 40
    return y + 18


def _footer_advice(draw, W, y, tips: list[str], H: int = 0) -> int:
    """Блок «СОВЕТЫ» точной высоты; возвращает нижнюю границу."""
    if not tips:
        return y
    f = _font(27)
    wrapped = [_wrap(draw, tip, f, W - 180) for tip in tips]
    height = 86 + sum(36 * len(w) + 12 for w in wrapped) + 14
    draw.rounded_rectangle((40, y, W - 40, y + height), radius=18, fill="#ffffff", outline=LGREY, width=2)
    draw.rectangle((40, y + 18, 48, y + 64), fill=RED)
    draw.text((70, y + 20), "СОВЕТЫ", fill=INK, font=_font(32, True))
    yy = y + 80
    for lines in wrapped:
        draw.ellipse((74, yy + 12, 86, yy + 24), fill=RED)
        for line in lines:
            draw.text((104, yy), line, fill="#222222", font=f); yy += 36
        yy += 12
    return y + height


def _finish(im, draw, bottom: int, note: str, name: str) -> io.BytesIO:
    h = min(im.height, bottom + 70)
    draw.text((60, h - 40), note, fill="#9a9a9a", font=_font(18))
    return _png(im.crop((0, 0, im.width, h)), name)


def _candle(draw, x, w, o, h, l, c, y, color=None, faded=False):
    col = color or (INK if c >= o else RED)
    if faded:
        col = "#b9b9b9"
    draw.line((x, y(h), x, y(l)), fill=col, width=3)
    top, bot = sorted((y(o), y(c)))
    draw.rectangle((x - w / 2, top, x + w / 2, max(bot, top + 2)), fill=col)


def render_plan(s: dict, by_tf: dict, events=None) -> io.BytesIO:
    from PIL import Image, ImageDraw
    sym = s["symbol"]
    W, H = 1080, 2600
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im, "RGBA")
    short = s["side"] == "SHORT"
    which = "максимум" if short else "минимум"
    y0 = _header(im, d, "Дневной блок отказа",
                 f"{sym} · ждём {'продаж' if short else 'покупок'}",
                 [(f"Вчерашняя свеча сняла {which} позавчерашней и закрылась внутри её диапазона.", False),
                  ("Зона от тела до конца тени — блок отказа.", True),
                  (f"{day_ru(s).capitalize()} в Лондон {_ams(s['window_start'])}–{_ams(s['window_end'])} (Амстердам) "
                   f"ждём возврат в блок и реакцию на M30.", False)])
    # панель графика
    px0, py0, px1, py1 = 40, y0, W - 40, y0 + 580
    d.rounded_rectangle((px0, py0, px1, py1), radius=18, fill="#ffffff", outline=LGREY, width=2)
    h1 = _h1(by_tf)
    a_date, b_date = s["a"]["date"], s["b"]["date"]
    days = [dd for dd in ny_days(h1, _dt(s["c_end"]) + timedelta(days=1)) if dd.date <= b_date]
    days = days[-6:]
    vals = [v for dd in days for v in (dd.high, dd.low)] + [s["target2"], s["stop_level"]]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.10 or 1e-6
    lo, hi = lo - pad, hi + pad
    T, B = py0 + 40, py1 - 70
    y = lambda p: B - (p - lo) / (hi - lo) * (B - T)
    n = max(1, len(days))
    step = min(120, (px1 - px0 - 420) / n)
    xs = [px0 + 80 + i * step for i in range(n)]
    cw = step * 0.55
    xb = xs[-1] if days else px0 + 200
    zone_right = px1 - 30
    # блок
    d.rectangle((xb - cw / 2 - 6, y(s["zone_top"]), zone_right, y(s["zone_bottom"])), fill=PINK)
    _dashed(d, xb - cw / 2, y(s["zone_mid"]), zone_right, "#d08a7a", width=2, dash=6, gap=6)
    # уровень снятия
    xa = xs[-2] if len(days) >= 2 else xb - step
    _dashed(d, xa - cw / 2, y(s["swept_level"]), zone_right, INK, width=2)
    # цели и отмена
    d.line((xa, y(s["target2"]), zone_right - 90, y(s["target2"])), fill=GREEN, width=4)
    d.polygon([(zone_right - 90, y(s["target2"]) - 12), (zone_right - 60, y(s["target2"])),
               (zone_right - 90, y(s["target2"]) + 12)], fill=GREEN)
    _dashed(d, xa, y(s["target1"]), zone_right - 60, GREEN, width=2, dash=8, gap=8)
    _dashed(d, xb - cw / 2, y(s["stop_level"]) - (6 if short else -6), zone_right, RED, width=2, dash=4, gap=6)
    # свечи
    for i, dd in enumerate(days):
        faded = dd.date not in (a_date, b_date)
        _candle(d, xs[i], cw, dd.open, dd.high, dd.low, dd.close, y, faded=faded)
        if dd.date in (a_date, b_date):
            for j, lab in enumerate(("свеча 1" if dd.date == a_date else "отказ",
                                     "бычья" if dd.close >= dd.open else "медвежья")):
                tw = d.textlength(lab, font=_font(21))
                d.text((xs[i] - tw / 2, B + 14 + j * 26), lab, fill=GREY if j else INK, font=_font(21, not j))
    # подписи справа
    lx = xb + cw / 2 + 40
    zy = (y(s["zone_top"]) + y(s["zone_bottom"])) / 2
    d.text((lx, zy - 34), "блок отказа", fill=RED, font=_font(30, True))
    d.text((lx, zy + 2), "цену отбросили", fill=GREY, font=_font(24))
    d.text((zone_right - 210, y(s["zone_mid"]) - 28), "50% тени", fill="#b0604f", font=_font(22, True))
    d.text((zone_right - 250, y(s["stop_level"]) + (-34 if short else 10)), "отмена за тенью", fill=RED, font=_font(22))
    d.text((lx, y(s["target2"]) + (-40 if short else 10)), f"цель: {'минимум' if short else 'максимум'} свечи 1",
           fill=GREEN, font=_font(26, True))
    d.text((lx, y(s["target1"]) + (-32 if short else 8)), "цель 1: середина", fill=GREEN, font=_font(22))
    # цифры
    yy = py1 + 26
    rows = [("Блок", f"{fmt(sym, s['zone_bottom'])}–{fmt(sym, s['zone_top'])}"),
            ("50% тени", fmt(sym, s["zone_mid"])),
            ("Отмена", f"M30 за {fmt(sym, s['stop_level'])}"),
            ("Цель 1 / 2", f"{fmt(sym, s['target1'])} / {fmt(sym, s['target2'])}")]
    for i, (k, v) in enumerate(rows):
        cx = 60 + (i % 2) * 500
        ry = yy + (i // 2) * 50
        d.text((cx, ry), k + ":", fill=GREY, font=_font(26))
        d.text((cx + d.textlength(k + ": ", font=_font(26)), ry), v, fill=INK, font=_font(26, True))
    bottom = _footer_advice(d, W, yy + 116, advice(s, "PLAN", by_tf, events))
    return _finish(im, d, bottom, "Свечи D1 по закрытию Нью-Йорка 17:00 · только закрытые свечи",
                   f"rb_plan_{sym.replace('/', '')}.png")


def _png(im, name: str) -> io.BytesIO:
    out = io.BytesIO()
    out.name = name
    im.save(out, "PNG")
    out.seek(0)
    return out


def render_m30(s: dict, st: dict, by_tf: dict, kind: str, events=None) -> io.BytesIO:
    """«Подтверждение на M30»: слева две свечи D1, справа M30 с Лондоном, реакцией и импульсом."""
    from PIL import Image, ImageDraw
    sym = s["symbol"]
    short = s["side"] == "SHORT"
    W, H = 1080, 2600
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im, "RGBA")
    e = st.get("entry")
    if kind == "AT_BLOCK":
        title, sub = "Цена у блока", "ждём реакцию на M30"
        body = [(f"{sym}: M30 зашла в блок отказа в Лондон.", False),
                (f"Нужна {'медвежья' if short else 'бычья'} M30 с сильным телом и закрытием "
                 f"{'ниже' if short else 'выше'} блока.", True)]
    else:
        title = "Подтверждение"
        sub = f"на M30 · {'вход ' + side_ru(s['side']).lower() if e and e['ok'] else 'только наблюдение'}"
        body = [(f"{sym}: нашли дневной блок, в Лондон цена пришла к нему.", False),
                (f"Реакция {'вниз' if short else 'вверх'} и сильный импульс подтверждают ход к цели.", True)]
    y0 = _header(im, d, title, sub, body)
    px0, py0, px1, py1 = 40, y0, W - 40, y0 + 700
    d.rounded_rectangle((px0, py0, px1, py1), radius=18, fill="#ffffff", outline=LGREY, width=2)
    m30 = list(st.get("m30") or [])
    w0, w1 = _dt(s["window_start"]), _dt(s["window_end"])
    last_t = _dt(m30[-1].dt) if m30 else w1
    show = [b for b in m30 if _dt(b.dt) >= w0 - timedelta(hours=7)][-36:]
    a, b = s["a"], s["b"]
    vals = [a["high"], a["low"], b["high"], b["low"], s["target2"], s["stop_level"]]
    vals += [v for c in show for v in (c.high, c.low)]
    if e:
        vals += [e["stop"]]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or 1e-6
    lo, hi = lo - pad, hi + pad
    T, B = py0 + 140, py1 - 50
    y = lambda p: B - (p - lo) / (hi - lo) * (B - T)
    # левая часть: D1
    split = px0 + 230
    d.text((px0 + 70, py0 + 22), "День", fill=GREY, font=_font(24))
    d.text((split + 260, py0 + 22), "M30", fill=GREY, font=_font(24))
    for x in range(int(py0 + 20), int(py1 - 20), 16):
        d.line((split, x, split, x + 8), fill="#9a9a9a", width=2)
    d.rectangle((px0 + 132, y(s["zone_top"]), px1 - 20, y(s["zone_bottom"])), fill=PINK)
    _candle(d, px0 + 70, 46, a["open"], a["high"], a["low"], a["close"], y)
    _candle(d, px0 + 160, 46, b["open"], b["high"], b["low"], b["close"], y)
    d.text((split + 16, (y(s["zone_top"]) + y(s["zone_bottom"])) / 2 - 16), "блок отказа",
           fill=RED, font=_font(26, True))
    _dashed(d, px0 + 40, y(s["target2"]), px1 - 20, GREEN, width=3)
    d.text((px1 - 120, y(s["target2"]) + (6 if short else -34)), "цель", fill=GREEN, font=_font(26, True))
    # правая часть: M30
    rx0, rx1 = split + 30, px1 - 30
    n = max(1, len(show))
    stepx = (rx1 - rx0) / n
    xof = lambda i: rx0 + stepx * (i + 0.5)
    idx = {c.dt: i for i, c in enumerate(show)}
    # Лондон
    li = [i for i, c in enumerate(show) if w0 <= _dt(c.dt) < w1]
    if li:
        lx0, lx1 = xof(li[0]) - stepx / 2, xof(li[-1]) + stepx / 2
    else:
        lx0 = rx0 + (w0 - _dt(show[0].dt)).total_seconds() / 1800 * stepx if show else rx0
        lx1 = min(rx1, lx0 + 6 * stepx)
    lx0, lx1 = max(rx0, lx0), min(rx1, max(lx1, lx0 + stepx))
    d.rectangle((lx0, py0 + 60, lx1, py1 - 20), fill=(150, 150, 150, 45))
    ltw = d.textlength("Лондон", font=_font(26, True))
    lxt = (lx0 + lx1) / 2 - ltw / 2
    if getattr(cfg, "STAGE120_WHITE_TEXT_POLISH", True):
        lxt = max(rx0, min(rx1 - ltw, lxt))  # Stage120: узкое окно у правого края — подпись не вылезает за панель
    d.text((lxt, py0 + 58), "Лондон", fill=INK, font=_font(26, True))
    cw = max(4, stepx * 0.55)
    for i, c in enumerate(show):
        _candle(d, xof(i), cw, c.open, c.high, c.low, c.close, y)
    touch = st.get("touch")
    if touch and touch["dt"] in idx:
        tx = xof(idx[touch["dt"]])
        _tag(d, min(max(tx - 60, rx0), rx1 - 170),
             (y(s["zone_top"]) - 58) if short else (y(s["zone_bottom"]) + 14), "реакция")
    if e:
        if e["dt"] in idx:
            ex = xof(idx[e["dt"]])
            _tag(d, min(ex + 14, rx1 - 220), y(e["entry"]) + (14 if short else -60),
                 "импульс " + ("вниз" if short else "вверх"))
        for price, label, col in ((e["entry"], "вход", INK), (e["stop"], "стоп", RED)):
            _dashed(d, split + 10, y(price), px1 - 20, col, width=2, dash=6, gap=6)
            d.text((split + 14, y(price) - 28), f"{label} {fmt(sym, price)}", fill=col, font=_font(20, True))
        if e.get("tp1"):
            _dashed(d, split + 10, y(e["tp1"]), px1 - 20, GREEN, width=2, dash=6, gap=8)
            d.text((split + 14, y(e["tp1"]) - 26), f"цель 1 {fmt(sym, e['tp1'])}", fill=GREEN, font=_font(20, True))
    yy = py1 + 24
    if e:
        txt = (f"Вход {fmt(sym, e['entry'])} · стоп {fmt(sym, e['stop'])} · цель 2 {fmt(sym, e['tp2'])} · "
               f"риск/цель 1:{e['rr']:.2f}")
    else:
        txt = (f"Блок {fmt(sym, s['zone_bottom'])}–{fmt(sym, s['zone_top'])} · отмена за {fmt(sym, s['stop_level'])}"
               f" · окно до {_ams(s['window_end'])}")
    for line in _wrap(d, txt, _font(27, True), W - 120):
        d.text((60, yy), line, fill=INK, font=_font(27, True)); yy += 38
    bottom = _footer_advice(d, W, yy + 20, advice(s, kind, by_tf, events, st))
    return _finish(im, d, bottom, f"M30 из двух закрытых M15 · последняя M30 закрыта в {_ams(last_t + timedelta(minutes=30))} (Амстердам)",
                   f"rb_{kind.lower()}_{sym.replace('/', '')}.png")


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not _c("RB_CHART_IMAGES", True):
        return None
    kind, s, st, by_tf = card
    try:
        if kind == "PLAN":
            return render_plan(s, by_tf, st.get("_events"))
        return render_m30(s, st, by_tf, kind, st.get("_events"))
    except Exception:
        log.exception("RB_RENDER_FAILED kind=%s key=%s", kind, s.get("key"))
        return None


# ───────────────────────────── состояние и доставка ─────────────────────────────
def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "rejection_block_d1_state.json"


def _load() -> dict:
    try:
        d = json.loads(_path().read_text())
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(d: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False, indent=2))
    t.replace(p)


def _digest(text: str) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()[:20]


def _frozen(by_tf: dict) -> dict:
    return {k: list(v) for k, v in (by_tf or {}).items() if k in ("D1", "H1", "M15")}


def _h1(by_tf: dict) -> list[Candle]:
    """Закрытые H1 без бара, закрывшегося ПОСЛЕ начала его загрузки (Stage101, правило A8).

    Скан идёт каждую минуту: H1, скачанный в 21:59 UTC, в 22:00 выглядит «закрытым»,
    хотя его high/low/close — промежуточные. Для свечи отказа это последний час дня."""
    bars = closed_candles((by_tf or {}).get("H1") or [], 60)
    if not _c("STAGE101_RB_FINAL_H1", True):
        return bars
    started = getattr(by_tf, "request_started_by_tf", {}).get("H1") if by_tf is not None else None
    while bars and started:
        last = _dt(bars[-1].dt)
        if last is None or (last + timedelta(hours=1)).timestamp() <= float(started):
            break
        bars = bars[:-1]
    return bars


def _m15(by_tf: dict) -> list[Candle]:
    try:
        import h4_open_sweep
        return h4_open_sweep._final_m15(by_tf)
    except Exception:
        return closed_candles((by_tf or {}).get("M15") or [], 15)


def _not_tradable(s: dict, e: dict, m15: list[Candle], market: dict, now: datetime,
                  queued: list[dict] | None = None) -> str:
    """Stage107: почему уже подтверждённый вход нельзя отправлять ('' — можно).

    Тот же контроль, что у H4 Open (Stage96): за минуты до отправки цена могла
    задеть стоп, взять цель 2 или уйти дальше RB_MAX_RUN_R."""
    if not _c("STAGE107_RB_PRICE_CHECK", True):
        return ""
    w = 1 if s["side"] == "LONG" else -1
    start = _dt(e["close_utc"])
    after = [b for b in m15 if (t := _dt(b.dt)) and t >= start]
    if after:
        worst = min(b.low for b in after) if w > 0 else max(b.high for b in after)
        best = max(b.high for b in after) if w > 0 else min(b.low for b in after)
        if (worst - e["stop"]) * w <= 0:
            return "цена уже задела стоп"
        if (best - e["tp2"]) * w >= 0:
            return "цель 2 уже взята"
        if (after[-1].close - e["entry"]) * w > float(_c("RB_MAX_RUN_R", 0.5)) * e["risk"]:
            return "цена уже ушла к цели"
    import entry_modules
    other = entry_modules.opposite(s["symbol"], s["side"], market, now)
    if other:
        return f"открыта встречная сделка модуля «{other}»"
    usd = entry_modules.usd_limit(s["symbol"], s["side"], market, now, queued)
    return f"уже есть сделка на то же движение доллара ({usd})" if usd else ""


def _queued_entries(state: dict, key: str) -> list[dict]:
    """Входы этого модуля, выданные в этом скане раньше и ещё не доставленные."""
    out = []
    for item in (state.get("pending") or {}).values():
        row = (state.get("setups") or {}).get(item.get("key")) or {}
        if item.get("kind") == "ENTRY" and item.get("key") != key and "ENTRY" not in (row.get("sent") or {}):
            s, e = row.get("setup") or {}, row.get("entry") or {}
            if e.get("ok") and s.get("symbol"):
                out.append({"module": "rejection_block_d1", "symbol": s["symbol"], "side": s["side"],
                            "key": item["key"], "opened": e.get("close_utc")})
    return out


def process_market(market: dict, events=None, now: datetime | None = None, *, news_ok: bool = True) -> list[str]:
    """Карточки с картинками: ПЛАН → ЦЕНА В БЛОКЕ → ВХОД. Неотправленные повторяются на следующем скане."""
    _PENDING_CARDS.clear()
    if not _c("RB_ENABLED", True):
        return []
    now = now or datetime.now(timezone.utc)
    state = _load()
    setups = state.setdefault("setups", {})
    state.setdefault("pending", {})
    late = timedelta(minutes=float(_c("RB_MAX_LATE_MINUTES", 30)))
    observe = str(_c("RB_MODE", "send")).lower() == "observe"
    out = []
    for symbol in _pairs():
        try:
            by = (market or {}).get(symbol) or {}
            h1 = _h1(by)
            s = detect(symbol, h1, now)
            if not s:
                continue
            row = setups.setdefault(s["key"], {"setup": s, "sent": {}, "created": now.isoformat()})
            row["setup"] = s
            st = evaluate(s, _m15(by), now, events)
            if _c("STAGE100_RB_STICKY", True):
                fu = set(row.get("fu_sent") or [])
                if f"{s['key']}|CANCEL" in fu:
                    continue  # отмена уже отправлена — по этому дню больше ничего не шлём
                if row.get("sent", {}).get("ENTRY") == "sent" and row.get("entry"):
                    # Вход уже отправлен — он не пересчитывается задним числом (стоп, цели, статус).
                    st = {**st, "status": "ENTRY", "entry": row["entry"],
                          "touch": row.get("touch") or st.get("touch"), "reason": ""}
            st["_events"], st["news_checked"] = events, bool(news_ok)
            row["status"] = st["status"]
            if st["status"] == "CANCELLED":
                row["reason"] = st["reason"]
            if st["status"] == "ENTRY":
                e = st["entry"]
                row["entry"] = e
                row["touch"] = st.get("touch")
            sent = row["sent"]
            want = []
            if st["status"] in ("PLAN", "WAIT") and _c("RB_PLAN_CARDS", True):
                want.append(("PLAN", format_plan(s, by)))
            elif st["status"] in ("AT_BLOCK", "ENTRY", "CANCELLED"):
                sent.setdefault("PLAN", "skipped")  # план устарел — не шлём задним числом
            if st["status"] == "AT_BLOCK" and _c("RB_WAIT_CARDS", True):
                tt = _dt(st["touch"]["dt"]) + timedelta(minutes=30)
                if now - tt <= late:
                    want.append(("AT_BLOCK", format_at_block(s, st, by)))
                else:
                    sent.setdefault("AT_BLOCK", "late")
            if st["status"] == "ENTRY":
                sent.setdefault("AT_BLOCK", "skipped")
                if "ENTRY" not in sent and st["entry"].get("ok") and not observe:
                    stop_why = _not_tradable(s, st["entry"], _m15(by), market, now, _queued_entries(state, s["key"]))
                    if stop_why:
                        sent["ENTRY"], row["late_why"] = "late", stop_why
                        log.info("RB_ENTRY_SKIPPED key=%s reason=%s", s["key"], stop_why)
                if now - _dt(st["entry"]["close_utc"]) <= late:
                    want.append(("ENTRY", format_entry(s, st, by)))
                else:
                    if "ENTRY" not in sent:
                        log.info("RB_ENTRY_LATE key=%s", s["key"])
                    sent.setdefault("ENTRY", "late")
            for kind, text in want:
                if kind in sent:
                    continue
                if observe:
                    log.info("RB_OBSERVE kind=%s key=%s", kind, s["key"])
                    sent[kind] = "observe"
                    continue
                state["pending"][_digest(text)] = {"key": s["key"], "kind": kind}
                _PENDING_CARDS[text] = (kind, s, st, _frozen(by))
                out.append(text)
        except Exception:
            log.exception("RB %s", symbol)
    _prune(state, now)
    _save(state)
    return out


def _prune(state: dict, now: datetime) -> None:
    setups = state.get("setups") or {}
    keep_after = now - timedelta(days=12)
    for k in list(setups):
        created = _dt(setups[k].get("created"))
        if created and created < keep_after:
            setups.pop(k, None)
    pend = state.get("pending") or {}
    if len(pend) > 60:
        state["pending"] = dict(list(pend.items())[-40:])
    j = state.get("journal") or []
    if len(j) > 400:
        state["journal"] = j[-300:]


def _sticky(key: str, st: dict) -> dict:
    """Брифинг и /rb показывают то же, что уже ушло карточкой (вход не «исчезает» задним числом)."""
    if not _c("STAGE100_RB_STICKY", True):
        return st
    row = (_load().get("setups") or {}).get(key) or {}
    if (row.get("sent") or {}).get("ENTRY") == "sent" and row.get("entry"):
        return {**st, "status": "ENTRY", "entry": row["entry"], "reason": ""}
    if (_c("STAGE101_RB_LATE_NOTICE", True) and st.get("status") == "ENTRY"
            and (row.get("sent") or {}).get("ENTRY") == "late"):
        return {**st, "late": True}  # карточка входа не ушла — брифинг не пишет «вход дан»
    if f"{key}|CANCEL" in set(row.get("fu_sent") or []) and row.get("status") == "CANCELLED":
        return {**st, "status": "CANCELLED", "reason": row.get("reason", st.get("reason", ""))}
    return st


def mark_delivered(text: str) -> bool:
    state = _load()
    item = (state.get("pending") or {}).pop(_digest(text), None)
    if not item:
        return False
    row = (state.get("setups") or {}).get(item["key"])
    if row is not None:
        row.setdefault("sent", {})[item["kind"]] = "sent"
    _save(state)
    _PENDING_CARDS.pop(text, None)
    return True


def followups(market: dict, now: datetime | None = None) -> list[tuple[str, str]]:
    """Текстовые сообщения: отмена сетапа (если план был отправлен) и сопровождение входа."""
    if not _c("RB_ENABLED", True):
        return []
    now = now or datetime.now(timezone.utc)
    state = _load()
    out = []
    dirty = False
    for key, row in (state.get("setups") or {}).items():
        s = row.get("setup") or {}
        sym = s.get("symbol", "")
        done = set(row.get("fu_sent") or [])
        sent = row.get("sent") or {}
        # Stage101: отмену получает и тот, кому ушла только карточка «⏳ цена в блоке»
        # (план пропущен — бот увидел сетап уже в Лондоне). Раньше после неё была тишина.
        told = sent.get("PLAN") == "sent" or (_c("STAGE101_RB_CANCEL_AFTER_WAIT", True)
                                               and sent.get("AT_BLOCK") == "sent")
        if (row.get("status") == "ENTRY" and sent.get("ENTRY") == "late" and told
                and _c("STAGE101_RB_LATE_NOTICE", True) and _c("RB_CANCEL_MESSAGES", True)):
            fid = f"{key}|LATE"
            le = row.get("entry") or {}
            if fid not in done:
                tail = ((row.get("late_why") or "карточка опоздала") + " — вход не даём" if row.get("late_why")
                        else "карточка опоздала — вход не догоняем" if le.get("ok")
                        else "условия входа не выполнены (" + str(le.get("why_not") or "—") + ") — сделки нет")
                out.append((fid, f"🧱 Блок отказа · {sym} · {side_ru(s.get('side', ''))}: подтверждение M30 было в "
                                  f"{_ams(le.get('close_utc'))} по {fmt(sym, le.get('entry'))}, {tail}"))
        if row.get("status") == "CANCELLED" and told and _c("RB_CANCEL_MESSAGES", True):
            fid = f"{key}|CANCEL"
            if fid not in done:
                out.append((fid, f"🧱 Блок отказа · {sym} · {side_ru(s.get('side', ''))}: "
                                  + CANCEL_RU.get(row.get("reason"), row.get("reason", "отменён"))))
        e = row.get("entry")
        if e and e.get("ok") and sent.get("ENTRY") == "sent" and _c("RB_FOLLOWUPS", True):
            by = (market or {}).get(sym) or {}
            for ev in track(s, e, _m15(by), now):
                fid = f"{key}|{ev['kind']}"
                if fid in done:
                    continue
                if ev.get("final"):
                    import entry_modules
                    ev["r"] = round(entry_modules.net_r(sym, e.get("risk"), ev["r"]), 2)
                    row.setdefault("fu_r", {})[fid] = ev["r"]
                    dirty = True
                words = {"TP1": "🎯 Цель 1 взята — половина закрыта, стоп в безубыток",
                         "TP2": "🏁 Цель 2 взята — сделка закрыта",
                         "SL": "⛔ Стоп — сделка закрыта",
                         "BE": "⚪ Безубыток — остаток закрыт",
                         "TIME": "⌛ Закрытие по времени"}[ev["kind"]]
                out.append((fid, f"🧱 Блок отказа · {sym}: {words} · {fmt(sym, ev['price'])} · итог {ev['r']:+.2f}R"
                            if ev.get("final") else f"🧱 Блок отказа · {sym}: {words} · {fmt(sym, ev['price'])}"))
    if dirty:
        _save(state)
    return out


def mark_followup_delivered(fid: str) -> None:
    state = _load()
    key, kind = fid.rsplit("|", 1)
    row = (state.get("setups") or {}).get(key)
    if row is None:
        return
    row.setdefault("fu_sent", []).append(fid)
    if kind in ("TP2", "SL", "BE", "TIME", "CANCEL"):
        s = row.get("setup") or {}
        rec = {"key": key, "symbol": s.get("symbol"), "side": s.get("side"), "outcome": kind,
               "reason": row.get("reason", ""), "at": datetime.now(timezone.utc).isoformat()}
        if kind != "CANCEL":
            rec["r"] = (row.get("fu_r") or {}).get(fid)
        state.setdefault("journal", []).append(rec)
    _save(state)


# ───────────────────────────── /rb и /rb_stats ─────────────────────────────
def status_text(market: dict, events=None, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    lines = [HEADER + " · СЕЙЧАС", ""]
    found = False
    for symbol in _pairs():
        by = (market or {}).get(symbol) or {}
        rows = briefing_lines(symbol, by, None, now, events)
        if rows:
            found = True
            lines.append(f"{symbol}: " + rows[0].split(": ", 1)[-1])
            lines.extend(rows[1:])
    if not found:
        lines.append("Сегодня блоков отказа на D1 нет ни по одной паре.")
    return "\n".join(lines)


def history_stats(market: dict) -> str:
    """Оценка модели на уже загруженных свечах (без запросов к Twelve Data).

    Вариант 1 — D1 поставщика (~200 дней, граница 20:00 UTC — приближение).
    Вариант 2 — дни по закрытию Нью-Йорка из H1 (точно как в живом модуле, ~9 дней)."""
    tot = {"n": 0, "retest": 0, "win": 0, "loss": 0, "unclear": 0, "none": 0}
    per = []
    for symbol in _pairs():
        by = (market or {}).get(symbol) or {}
        d1 = closed_candles(by.get("D1") or [], 1440)
        n = retest = win = loss = 0
        for i in range(11, len(d1) - 2):
            a, b = d1[i - 1], d1[i]
            datr = sum(x.high - x.low for x in d1[i - 10:i]) / 10
            g = geometry(a, b, datr)
            if not g:
                continue
            n += 1
            nxt = d1[i + 1:i + 3]
            short = g["side"] == "SHORT"
            if (nxt[0].high >= g["zone_bottom"]) if short else (nxt[0].low <= g["zone_top"]):
                retest += 1
            outcome = None
            for c in nxt:
                hit_t = c.low <= g["target2"] if short else c.high >= g["target2"]
                hit_s = c.high > g["stop_level"] if short else c.low < g["stop_level"]
                if hit_t and hit_s:
                    outcome = "unclear"; break
                if hit_t:
                    outcome = "win"; break
                if hit_s:
                    outcome = "loss"; break
            tot[outcome or "none"] += 1
            win += outcome == "win"
            loss += outcome == "loss"
        tot["n"] += n
        tot["retest"] += retest
        if n:
            per.append(f"{symbol}: {n} блоков · возврат в блок {retest * 100 // n}% · "
                       f"цель раньше отмены {win} / отмена раньше {loss}")
    state = _load()
    journal = state.get("journal") or []
    lines = [HEADER + " · СТАТИСТИКА", "",
             "История (D1 поставщика, ~200 дней, цель 2 за 1–2 дня, без M30-фильтра):"]
    if tot["n"]:
        decided = tot["win"] + tot["loss"]
        lines += per + ["",
                        f"Всего: {tot['n']} · возврат в блок на следующий день {tot['retest'] * 100 // tot['n']}%",
                        f"Цель раньше отмены: {tot['win']} · отмена раньше: {tot['loss']} · "
                        f"в один день неясно: {tot['unclear']} · ни то ни другое: {tot['none']}",
                        (f"Доля целей среди решённых: {tot['win'] * 100 // decided}%" if decided else "")]
    else:
        lines.append("нет данных D1 в кэше")
    lines += ["", "⚠️ Это грубая оценка: D1 поставщика режется в 20:00 UTC, не по Нью-Йорку, "
                  "и без подтверждения M30. Настоящая проверка — живой журнал ниже.", "",
              "Живой журнал модуля:"]
    entries = [j for j in journal if j.get("outcome") != "CANCEL"]
    cancels = [j for j in journal if j.get("outcome") == "CANCEL"]
    if entries:
        rs = [float(j["r"]) for j in entries if isinstance(j.get("r"), (int, float))]
        wins = sum(1 for r in rs if r > 0)
        lines.append(f"Сделок: {len(entries)} · в плюс: {wins} · сумма {sum(rs):+.2f}R")
    else:
        lines.append("Сделок пока нет — копим с понедельника.")
    if cancels:
        by_reason: dict[str, int] = {}
        for j in cancels:
            by_reason[j.get("reason") or "?"] = by_reason.get(j.get("reason") or "?", 0) + 1
        lines.append("Отмены: " + ", ".join(f"{CANCEL_RU.get(k, k).split(' —')[0]} — {v}"
                                            for k, v in by_reason.items()))
    return "\n".join(x for x in lines if x is not None)
