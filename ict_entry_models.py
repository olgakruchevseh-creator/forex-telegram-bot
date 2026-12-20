"""4 МОДЕЛИ ICT — зона старшего ТФ → снятие → слом → вход на ОТКАТЕ (H1 + M15).

Правила (ЛОНГ; ШОРТ — зеркально, тот же код на перевёрнутых ценах):
 1. Зона старшего ТФ (D1/H4): бычий FVG или Order Block, созданный ДО снятия и
    не закрытый телом, либо уровень (тень подтверждённого минимума). Экстремум снятия обязан попасть в зону.
 2. Снятие на H1: прокол подтверждённого минимума (фрактал 2+2) или дна коробки.
    Возврат закрытием той же свечой ИЛИ в течение ICT4_RETURN_BARS свечей.
 3. Слом: закрытие H1 выше максимума между двумя минимумами (у коробки — выше
    её верха). Новый минимум до слома отменяет сетап.
 4. Откат: модели 1–3 — в FVG импульса (не выше уровня слома), модель 4 — к верху
    коробки. FVG, закрытый телом M15, выбывает, ждём следующий ниже.
 5. Вход: закрытая M15 после касания — бычья, с телом, выше максимума прошлой M15.

Название по фактам на момент входа:
 4 «коробка» — равные минимумы и диапазон до снятия;  3 «FVG в OTE» — FVG лежит
 между 0,62 и 0,79;  2 «приманка IDM» — минимум маленького отката после слома
 снят перед входом;  1 «уровень + слом + FVG» — остальное.

Стоп — за минимумом отката и зоной входа (+ запас и спред). TP1 = 1R (половина,
стоп в безубыток), TP2 — максимум импульса или 1,27 импульса. Только закрытые
свечи. evaluate() одна для живого скана, картинок, тестов и бэктеста.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config as cfg
import h4_open_sweep as h4os
import rejection_block_d1 as rb
from analysis import Candle, analyze_tf, atr, bar_close_utc, closed_candles

log = logging.getLogger("fxbot.ict_entry_models")
HEADER = "🪤 4 МОДЕЛИ ICT"
MODEL_RU = {1: "уровень + слом + FVG", 2: "приманка IDM", 3: "FVG в зоне OTE", 4: "коробка"}
_PENDING_CARDS: dict[str, tuple[str, dict, dict]] = {}
_dt, fmt, _ams, side_ru = h4os._dt, h4os.fmt, h4os._local, h4os.side_ru
M15, H1 = timedelta(minutes=15), timedelta(hours=1)
SKIP_RU = {"stop_too_wide": "стоп шире лимита", "rr_too_small": "до цели меньше нужного",
           "senior_against": "D1 и H4 против", "news": "новости", "rollover": "ночной спред",
           "late": "найден поздно", "moved": "цена ушла до отправки", "observe": "наблюдение",
           "already_open": "по паре уже есть сделка", "weekend": "скоро закрытие рынка",
           "open_opposite": "против открытой сделки другого модуля",
           "usd_limit": "уже есть сделка на то же движение доллара", "zone_used": "зона уже отработана"}
DEAD_RU = {"NEW_EXTREME": "цена обновила экстремум снятия", "FVG_BROKEN": "зоны входа пробиты закрытием M15",
           "EXPIRED": "за отведённое время отката с реакцией не было", "RAN_AWAY": "цена ушла без отката"}


def _c(name: str, default):
    return getattr(cfg, name, default)


def _pairs() -> list[str]:
    return list(_c("ICT4_PAIRS", None) or cfg.PAIRS)


# ───────────────────────────── геометрия (всегда «как ЛОНГ») ─────────────────────────────
def _flip(bars: list[Candle], w: int) -> list[Candle]:
    if w > 0:
        return bars
    return [Candle(b.dt, -b.open, -b.low, -b.high, -b.close) for b in bars]


def senior_zones(bars: list[Candle], tf: str) -> list[dict]:
    """Бычьи FVG и Order Block старшего ТФ с временем создания и слома."""
    mins = {"H4": 240, "D1": 1440}[tf]
    out = []
    for c in range(16, len(bars)):
        a, mid, third = bars[c-2], bars[c-1], bars[c]
        if third.low <= a.high or mid.close <= mid.open:
            continue
        av = atr(bars[max(0, c-30):c-1], 14)          # до импульса
        if not av or mid.close - mid.open < float(_c("ICT4_ZONE_IMPULSE_ATR", 0.8)) * av:
            continue
        formed = bar_close_utc(_dt(third.dt), mins)
        found = [("FVG", a.high, third.low)]
        ob = next((b for b in (a, bars[c-3], bars[c-4]) if b.close < b.open), None)
        if ob is not None:
            found.append(("Order Block", ob.low, max(ob.open, ob.close)))
        for kind, lo, hi in found:
            if hi - lo < 0.05 * av:
                continue
            dead = next((bar_close_utc(_dt(b.dt), mins) for b in bars[c+1:] if b.close < lo), None)
            out.append({"tf": tf, "kind": kind, "low": lo, "high": hi, "formed": formed, "dead": dead,
                        "visits": _visits(bars, c + 1, hi, mins)})
    if _c("ICT4_ZONE_LEVELS", True):
        out += _senior_levels(bars, tf, mins)
    return out


def _visits(bars: list[Candle], start: int, high: float, mins: int) -> list[datetime]:
    """Stage107: когда цена ЗАКОНЧИЛА очередной заход в зону (снова целиком выше неё)."""
    out, inside = [], False
    for b in bars[start:]:
        if b.low <= high:
            inside = True
        elif inside:
            out.append(bar_close_utc(_dt(b.dt), mins))
            inside = False
    return out


def _senior_levels(bars: list[Candle], tf: str, mins: int) -> list[dict]:
    """Уровень старшего ТФ: тень подтверждённого минимума (H4 3+3, D1 2+2) до тела."""
    n = 3 if tf == "H4" else 2
    out = []
    for p in range(max(n, 16), len(bars) - n):
        b = bars[p]
        if b.low > min(x.low for x in bars[p-n:p+n+1]):
            continue
        av = atr(bars[max(0, p-30):p], 14)
        if not av:
            continue
        hi = max(min(b.open, b.close), b.low + 0.15 * av)
        dead = next((bar_close_utc(_dt(x.dt), mins) for x in bars[p+1:] if x.close < b.low), None)
        out.append({"tf": tf, "kind": "уровень", "low": b.low, "high": min(hi, b.low + 0.6 * av),
                    "formed": bar_close_utc(_dt(bars[p+n].dt), mins), "dead": dead,
                    "visits": _visits(bars, p + n + 1, min(hi, b.low + 0.6 * av), mins)})
    return out


def _zone_at(zones: list[dict], moment: datetime, extreme: float, av: float) -> dict | None:
    """Действующая зона, в которую пришёл экстремум снятия."""
    tol = float(_c("ICT4_ZONE_OVERSHOOT_ATR", 0.5)) * av
    cap = float(_c("ICT4_ZONE_MAX_WIDTH_ATR", 4.0)) * av
    age = timedelta(days=float(_c("ICT4_ZONE_MAX_AGE_DAYS", 45)))
    hits = [z for z in zones
            if z["formed"] <= moment and moment - z["formed"] <= age
            and (z["dead"] is None or z["dead"] > moment)
            and z["low"] - tol <= extreme <= z["high"] and z["high"] - z["low"] <= cap]
    # Свежая зона важнее отработанной, FVG / Order Block — простого уровня, затем самая узкая.
    limit = int(_c("ICT4_ZONE_MAX_VISITS", 1))
    used = lambda z: sum(t <= moment for t in z["visits"])
    z = min(hits, key=lambda z: (limit >= 0 and used(z) > limit, z["kind"] == "уровень", z["high"] - z["low"]), default=None)
    return {**z, "used": used(z)} if z else None


def find_box(h1: list[Candle], i: int, av: float) -> dict | None:
    """Диапазон с равными минимумами, который заканчивается прямо перед свечой i."""
    tol = float(_c("ICT4_EQUAL_TOL_ATR", 0.25)) * av
    for n in range(int(_c("ICT4_BOX_MAX_BARS", 36)), int(_c("ICT4_BOX_MIN_BARS", 10)) - 1, -1):
        if i - n < 0:
            continue
        part = h1[i-n:i]
        lo, hi = min(b.low for b in part), max(b.high for b in part)
        if not 0.8 * av <= hi - lo <= float(_c("ICT4_BOX_MAX_WIDTH_ATR", 3.5)) * av:
            continue

        def visits(test) -> int:
            count, last = 0, -9
            for j, b in enumerate(part):
                if test(b):
                    if j - last >= 3:
                        count += 1
                    last = j
            return count
        if (visits(lambda b: b.low <= lo + tol) >= int(_c("ICT4_BOX_MIN_LOWS", 3))
                and visits(lambda b: b.high >= hi - tol) >= 2):
            return {"low": lo, "high": hi, "start": i - n}
    return None


def _swing_low(h1: list[Candle], i: int) -> int | None:
    """Последний подтверждённый (2+2) и ещё не снятый минимум до свечи i."""
    floor = float("inf")
    for p in range(i - 1, max(1, i - int(_c("ICT4_SWING_LOOKBACK_H1", 40))), -1):
        low = h1[p].low
        if p + 2 < i and low <= floor and low < min(h1[p-1].low, h1[p-2].low) and low <= min(h1[p+1].low, h1[p+2].low):
            return p
        floor = min(floor, low)
    return None


def find_structures(h1: list[Candle], zones: list[dict], first: int = 20) -> list[dict]:
    """Снятие в зоне старшего ТФ → слом. Каждый экстремум используется один раз."""
    out, used = [], set()
    n = len(h1)
    for i in range(max(20, first), n):
        av = atr(h1[max(0, i-40):i], 14)
        if not av or av <= 0:
            continue
        need = float(_c("ICT4_MIN_SWEEP_ATR", 0.05)) * av
        box = find_box(h1, i, av)
        if box and h1[i].low < box["low"] - need:
            level, brk, pi = box["low"], box["high"], box["start"]
        else:
            box = None
            pi = _swing_low(h1, i)
            if pi is None or h1[i].low >= h1[pi].low - need:
                continue
            level, brk = h1[pi].low, max(b.high for b in h1[pi:i])
            if brk - level < float(_c("ICT4_MIN_SWING_ATR", 0.8)) * av:
                continue
        r = next((j for j in range(i, min(n, i + 1 + int(_c("ICT4_RETURN_BARS", 3)))) if h1[j].close > level), None)
        if r is None:
            continue
        x = min(range(i, r + 1), key=lambda j: h1[j].low)
        ext = h1[x].low
        if h1[x].dt in used or level - ext > float(_c("ICT4_MAX_SWEEP_ATR", 2.5)) * av:
            continue
        zone = _zone_at(zones, _dt(h1[i].dt), ext, av)
        if zone is None:
            continue
        k = None
        for j in range(r, min(n, x + 1 + int(_c("ICT4_MAX_BREAK_BARS", 16)))):
            if j > x and h1[j].low < ext:
                break
            if h1[j].close > brk + 0.03 * av:
                k = j
                break
        if k is None:
            continue
        used.add(h1[x].dt)
        gaps = []
        for c in range(max(2, x + 1), min(n, k + 2)):
            lo, hi = h1[c-2].high, h1[c].low
            if (hi - lo >= float(_c("ICT4_MIN_FVG_ATR", 0.10)) * av and h1[c-1].close > h1[c-1].open
                    and lo <= brk):
                gaps.append({"low": lo, "high": hi, "dt": h1[c-1].dt, "known": _dt(h1[c].dt) + H1})
        out.append({"atr": av, "level": level, "level_dt": h1[pi].dt, "sweep_first_dt": h1[i].dt,
                    "extreme": ext, "extreme_dt": h1[x].dt, "return_bars": r - i, "break": brk,
                    "break_dt": h1[k].dt, "break_close": _dt(h1[k].dt) + H1, "box": box,
                    "box_start_dt": h1[box["start"]].dt if box else "", "zone": zone, "gaps": gaps,
                    "leg_high": max(b.high for b in h1[x:k+1])})
    return out


def _find_idm(since: list[Candle], poi_high: float, av: float) -> dict | None:
    """Минимум маленького отката после слома (M15, фрактал 3+3), снятый по пути в зону."""
    last = since[-1]
    for j in range(len(since) - 5, 2, -1):
        low = since[j].low
        if low <= poi_high or low > min(b.low for b in since[j-3:j+4]):
            continue
        top = max(b.high for b in since[:j+1])
        rest = since[j+1:]
        hit = next((m for m, b in enumerate(rest) if b.low < low), None)
        if hit is None:
            continue
        bounce = max((b.high for b in rest[:hit]), default=low) - low
        if min(top - low, bounce) >= float(_c("ICT4_IDM_MIN_ATR", 0.35)) * av and last.low < low:
            return {"price": low, "dt": since[j].dt}
    return None


def _m15_covers(start: datetime, i0: int, opens: list[datetime], h1_opens: list[datetime] | None) -> bool:
    """Stage106: M15 есть с самого слома. Иначе путь цены неизвестен и судить о сетапе нельзя.

    Раньше при начале окна M15 в понедельник (или сломе в пятницу) старый сетап проходили
    с чужого места: бэктест падал, а в живом скане завершённый сетап получал новый исход."""
    if not _c("STAGE106_ICT4_M15_COVERAGE", True):
        return not (opens[i0] - start > H1 and not (start.weekday() == 4 or opens[i0].weekday() in (6, 0)))
    if i0 < 15:                                         # нужна и история для ATR(M15)
        return False
    if opens[i0] - start <= H1:
        return True
    # Пауза больше часа: выходные/праздник — только если и свечей H1 в ней нет.
    hours = h1_opens or []
    k = bisect_left(hours, start)
    return k >= len(hours) or hours[k] + H1 > opens[i0]


def _walk(s: dict, m15: list[Candle], opens: list[datetime], spread: float,
          h1_opens: list[datetime] | None = None) -> dict:
    """Путь цены по M15 после слома: откат в зону входа и реакция."""
    av, ext, start = s["atr"], s["extreme"], s["break_close"]
    i0 = bisect_left(opens, start)
    if i0 >= len(m15):
        return {"state": "WAIT" if opens and opens[-1] + M15 >= start else "NO_DATA", "poi": _poi(s, start, set()), "leg_high": s["leg_high"]}
    if not _m15_covers(start, i0, opens, h1_opens):
        return {"state": "NO_DATA"}
    top, dead, touched = s["leg_high"], set(), None
    limit = 4 * int(_c("ICT4_MAX_WAIT_H1", 24))
    poi = None
    for q in range(i0, len(m15)):
        b = m15[q]
        close_t = opens[q] + M15
        if b.low < ext:
            return {"state": "DEAD", "reason": "NEW_EXTREME", "at": close_t}
        if q - i0 >= limit:
            return {"state": "DEAD", "reason": "EXPIRED", "at": close_t}
        new = _poi(s, opens[q], dead)
        if new is None and not s["box"] and opens[q] >= start + H1:
            return {"state": "DEAD", "reason": "FVG_BROKEN" if dead else "NO_FVG", "at": close_t}
        if new != poi:
            poi, touched = new, None
        if poi is None:
            top = max(top, b.high)
            continue
        leg = top - ext
        if (touched is None and b.low <= poi["high"]
                and top - b.low >= float(_c("ICT4_MIN_PULLBACK_LEG", 0.20)) * leg):
            touched = q
        if touched is None:
            top = max(top, b.high)
            if top - poi["high"] > float(_c("ICT4_RAN_AWAY_ATR", 6.0)) * av:
                return {"state": "DEAD", "reason": "RAN_AWAY", "at": close_t}
            continue
        if b.close < poi["low"]:
            dead.add(poi["id"])
            if s["box"]:
                return {"state": "DEAD", "reason": "FVG_BROKEN", "at": close_t}
            continue
        prev = m15[q-1]
        av15 = atr(m15[max(0, q-40):q], 14) or av / 4
        if (b.close > b.open and b.close - b.open >= float(_c("ICT4_REACTION_BODY_ATR", 0.30)) * av15
                and b.close > prev.high and b.close - poi["high"] <= float(_c("ICT4_MAX_CHASE_ATR", 0.6)) * av):
            return _entry(s, poi, m15, i0, touched, q, close_t, top, spread)
        if b.high > top:                                # ушла на новый максимум без входа
            top, touched = b.high, None
    return {"state": "WAIT", "poi": poi, "leg_high": top}


def _poi(s: dict, moment: datetime, dead: set) -> dict | None:
    """Зона входа: верх коробки или самый верхний живой FVG не выше слома."""
    if s["box"]:
        av, b = s["atr"], s["box"]
        return {"id": "box", "low": b["high"] - 0.5 * min(av, b["high"] - b["low"]), "high": b["high"] + 0.35 * av}
    live = [g for g in s["gaps"] if g["known"] <= moment and g["dt"] not in dead]
    if not live:
        return None
    g = max(live, key=lambda g: g["high"])
    return {"id": g["dt"], "low": g["low"], "high": g["high"]}


def _entry(s, poi, m15, i0, touched, q, close_t, top, spread) -> dict:
    av, ext, entry = s["atr"], s["extreme"], m15[q].close
    leg = top - ext
    ote_hi, ote_lo = top - 0.62 * leg, top - 0.79 * leg
    inside = min(poi["high"], ote_hi) - max(poi["low"], ote_lo)
    in_ote = inside >= 0.5 * (poi["high"] - poi["low"])
    idm = _find_idm(m15[i0:q+1], poi["high"], av)
    model = 4 if s["box"] else 3 if in_ote else 2 if idm else 1
    low = min(b.low for b in m15[touched:q+1])
    stop = min(low, poi["low"]) - float(_c("ICT4_STOP_BUFFER_ATR", 0.15)) * av - spread
    stop = min(stop, entry - float(_c("ICT4_MIN_STOP_ATR", 0.35)) * av)
    risk = entry - stop
    need = float(_c("ICT4_MIN_RR", 1.5))
    tp2, src = top, "максимум импульса"
    if tp2 - entry < need * risk:
        tp2, src = top + 0.27 * leg, "1,27 импульса"
    rejects = []
    if risk > float(_c("ICT4_MAX_STOP_ATR", 2.0)) * av:
        rejects.append("stop_too_wide")
    if tp2 - entry < need * risk:
        rejects.append("rr_too_small")
    return {"state": "ENTRY", "poi": poi, "leg_high": top, "model": model, "idm": idm, "in_ote": in_ote,
            "ote_low": ote_lo, "ote_high": ote_hi, "touch_dt": m15[touched].dt, "trigger_dt": m15[q].dt,
            "trigger_close": close_t, "entry": entry, "stop": stop, "risk": risk, "tp1": entry + risk,
            "tp2": tp2, "tp2_src": src, "rejects": rejects}


# ───────────────────────────── событие в реальных ценах ─────────────────────────────
def _span(w: int, lo: float, hi: float) -> list[float]:
    return [lo, hi] if w > 0 else [-hi, -lo]


def _event(symbol: str, w: int, s: dict, r: dict) -> dict:
    side = "LONG" if w > 0 else "SHORT"
    z, idm, poi, box = s["zone"], r.get("idm"), r.get("poi"), s["box"]
    e = {"key": f"{symbol}|{side}|{s['extreme_dt']}", "symbol": symbol, "side": side, "state": r["state"],
         "reason": r.get("reason", ""), "atr_h1": s["atr"], "model": r.get("model") or (4 if box else 0),
         "zone": _span(w, z["low"], z["high"]), "zone_name": f"{z['kind']} {z['tf']}", "zone_visits": z["used"],
         "level": w * s["level"], "level_dt": s["level_dt"], "extreme": w * s["extreme"],
         "extreme_dt": s["extreme_dt"], "return_bars": s["return_bars"], "break_level": w * s["break"],
         "break_dt": s["break_dt"], "break_close_utc": s["break_close"].isoformat(),
         "leg_end": w * r.get("leg_high", s["leg_high"]), "rejects": list(r.get("rejects", []))}
    if box:
        e["box"], e["box_start_dt"] = _span(w, box["low"], box["high"]), s["box_start_dt"]
    if poi:
        e["poi"], e["poi_dt"] = _span(w, poi["low"], poi["high"]), "" if poi["id"] == "box" else poi["id"]
        known = [g["known"] for g in s["gaps"] if g["dt"] == poi["id"]]
        e["ready_utc"] = max([s["break_close"], *known]).isoformat()
    if r["state"] == "ENTRY":
        e.update({"trigger_dt": r["trigger_dt"], "trigger_close_utc": r["trigger_close"].isoformat(),
                  "touch_dt": r["touch_dt"], "entry": w * r["entry"], "stop": w * r["stop"], "risk": r["risk"],
                  "risk_atr": r["risk"] / s["atr"], "tp1": w * r["tp1"], "tp2": w * r["tp2"], "tp2_src": r["tp2_src"],
                  "rr_tp2": (r["tp2"] - r["entry"]) / r["risk"], "ote": _span(w, r["ote_low"], r["ote_high"]),
                  "in_ote": r["in_ote"], "idm": {"price": w * idm["price"], "dt": idm["dt"]} if idm else None})
    return e


def _zone_spent(e: dict) -> bool:
    limit = int(_c("ICT4_ZONE_MAX_VISITS", 1))
    return limit >= 0 and int(e.get("zone_visits") or 0) > limit


def _bias_at(tf: str, bars: list[Candle], moment: datetime) -> int:
    mins = {"D1": 1440, "H4": 240}[tf]
    done = [b for b in bars if bar_close_utc(_dt(b.dt), mins) <= moment][-200:]
    v = analyze_tf(tf, tf, done) if len(done) >= 20 else None
    return v.bias if v else 0


def evaluate(symbol: str, m15: list[Candle], h1: list[Candle], h4: list[Candle], d1: list[Candle] | None = None,
             events=None, *, recent_h1: int | None = None) -> list[dict]:
    """Все сетапы пары по закрытым свечам: WAIT / ENTRY / DEAD."""
    if len(h1) < 45 or len(m15) < 30:
        return []
    spread = h4os.spread_price(symbol)
    first = max(20, len(h1) - recent_h1) if recent_h1 else 20
    opens = [_dt(b.dt) for b in m15]
    h1_opens = [_dt(b.dt) for b in h1]
    out = []
    for w in (1, -1):
        zones = senior_zones(_flip(h4, w), "H4") + senior_zones(_flip(d1 or [], w), "D1")
        if not zones:
            continue
        fm15 = _flip(m15, w)
        for s in find_structures(_flip(h1, w), zones, first):
            r = _walk(s, fm15, opens, spread, h1_opens)
            if r["state"] == "NO_DATA" or r.get("reason") == "NO_FVG":
                continue
            e = _event(symbol, w, s, r)
            if e["state"] == "ENTRY":
                moment = r["trigger_close"]
                e["h4_bias"], e["d1_bias"] = _bias_at("H4", h4, moment), _bias_at("D1", d1 or [], moment)
                if _c("ICT4_SENIOR_FILTER", True) and e["h4_bias"] == -w and e["d1_bias"] == -w:
                    e["rejects"].append("senior_against")
                if moment.hour in tuple(_c("ICT4_SKIP_HOURS_UTC", (21, 22, 23))):
                    e["rejects"].append("rollover")
                # Stage106: модуль сам закрывает сделку перед выходными — вход перед самым закрытием бессмыслен.
                left = h4os.weekend_close_after(moment) - moment
                if left < timedelta(hours=float(_c("ICT4_MIN_HOURS_TO_WEEKEND", 3))):
                    e["rejects"].append("weekend")
                if _zone_spent(e):
                    e["rejects"].append("zone_used")
                if h4os._news_hit(symbol, events, moment):
                    e["rejects"].append("news")
            out.append(e)
    return sorted(out, key=lambda e: e["break_close_utc"])


# ───────────────────────────── карточки ─────────────────────────────
def _word(v: int) -> str:
    return "вверх" if v > 0 else "вниз" if v < 0 else "нейтрально"


def _title(e: dict) -> str:
    return f"Модель {e['model']} «{MODEL_RU[e['model']]}»" if e.get("model") else "Слом есть, ждём откат"


def _base_lines(e: dict) -> list[str]:
    s, long_ = e["symbol"], e["side"] == "LONG"
    back = "той же свечой" if not e["return_bars"] else f"через {e['return_bars']} св. H1"
    seen = e.get("zone_visits")
    fresh = "" if seen is None else " · первый заход" if not seen else f" · заходов до этого: {seen}"
    lines = [f"⬜ Зона старшего ТФ: {e['zone_name']} {fmt(s, e['zone'][0])}–{fmt(s, e['zone'][1])}{fresh}",
             f"🧹 Снят {'минимум' if long_ else 'максимум'} {fmt(s, e['level'])} → {fmt(s, e['extreme'])}, возврат {back}",
             f"💥 Слом: H1 закрылась {'выше' if long_ else 'ниже'} {fmt(s, e['break_level'])}"]
    if e.get("box"):
        lines.append(f"📦 Коробка: {fmt(s, e['box'][0])}–{fmt(s, e['box'][1])}")
    return lines


def format_entry(e: dict) -> str:
    s, long_ = e["symbol"], e["side"] == "LONG"
    pip = h4os.pip_size(s)
    lines = [f"{HEADER} · {side_ru(e['side'])} {'🟢' if long_ else '🔴'}", f"💱 {s} · {_title(e)}", *_base_lines(e)]
    if e.get("idm"):
        lines.append(f"🎣 Приманка IDM снята: {fmt(s, e['idm']['price'])}")
    if not e.get("box"):
        lines.append(f"🟨 FVG: {fmt(s, e['poi'][0])}–{fmt(s, e['poi'][1])}" + (" · внутри OTE 0,62–0,79" if e["in_ote"] else ""))
    lines += ["", f"▶️ Вход: {fmt(s, e['entry'])} (закрытие M15 {_ams(e['trigger_close_utc'])})",
              f"⛔ Стоп: {fmt(s, e['stop'])} · {e['risk'] / pip:.1f} п. · {e['risk_atr']:.2f} ATR",
              f"🎯 TP1: {fmt(s, e['tp1'])} (1R) — закрыть половину, стоп в безубыток",
              f"🎯 TP2: {fmt(s, e['tp2'])} ({e['tp2_src']}) · 1:{e['rr_tp2']:.1f}", "",
              f"Тренд H4: {_word(e['h4_bias'])} · D1: {_word(e['d1_bias'])}"]
    if not e.get("news_checked", True):
        lines.append("Новости: календарь недоступен")
    if e.get("wait_poi"):
        lines.append(f"ℹ️ Зона сменилась: в карточке «ждём откат» была {fmt(s, e['wait_poi'][0])}–{fmt(s, e['wait_poi'][1])}")
    if _c("ICT4_TEST_LABEL", True):
        lines.append("🧪 Новый модуль — проверяем на демо")
    return "\n".join(lines)


def format_wait(e: dict) -> str:
    s, long_ = e["symbol"], e["side"] == "LONG"
    what = "верху коробки" if long_ else "низу коробки"
    target = f"к {what}" if e.get("box") else "в FVG"
    return "\n".join([
        f"{HEADER} · ⏳ ЖДЁМ ОТКАТ ({side_ru(e['side']).lower()})", f"💱 {s}", *_base_lines(e),
        f"🟨 Ждём откат {target}: {fmt(s, e['poi'][0])}–{fmt(s, e['poi'][1])}",
        f"Вход — только после реакции закрытой M15. Отмена: {'ниже' if long_ else 'выше'} {fmt(s, e['extreme'])}.",
        "Это ещё не вход."])


# ───────────────────────────── картинка ─────────────────────────────
GOLD, GREYZ = "#f2cf2e", "#d9d9d6"
# Схемы моделей: линия цены (x, y) и индексы подписей; y вверх, для ШОРТ зеркало.
_SCHEMES = {
    1: [(0, 60), (14, 18), (27, 42), (41, 6), (57, 62), (69, 36), (92, 98)],
    2: [(0, 60), (13, 18), (25, 42), (38, 6), (52, 66), (59, 54), (65, 65), (74, 36), (94, 98)],
    3: [(0, 58), (14, 18), (26, 38), (39, 6), (56, 80), (70, 29), (90, 98)],
    4: [(0, 72), (8, 28), (17, 46), (26, 28), (35, 46), (44, 28), (53, 46), (61, 28), (67, 6), (81, 60), (87, 44), (97, 98)],
}


def _scheme(d, model: int, box: tuple, up: bool) -> None:
    x0, y0, x1, y1 = box
    X = lambda v: x0 + v / 100 * (x1 - x0)
    Y = lambda v: (y1 - v / 100 * (y1 - y0)) if up else (y0 + v / 100 * (y1 - y0))
    band = lambda a, b, lo, hi, col: d.rectangle((X(a), min(Y(lo), Y(hi)), X(b), max(Y(lo), Y(hi))), fill=col)
    f, fb = rb._font(22), rb._font(22, True)
    put = lambda x, v, t, col, font=f, dy=0: d.text((X(x), Y(v) + (dy if up else -dy) - 13), t, fill=col, font=font)
    pts = _SCHEMES[model]
    band(0, 72 if model == 4 else 48, 2 if model == 4 else 11, 12 if model == 4 else 20, GREYZ)
    if model == 4:
        band(8, 92, 28, 46, "#ecece4")
        rb._dashed(d, X(8), Y(28), X(64), rb.RED, 2, 8, 6)
        put(22, 22, "равные минимумы" if up else "равные максимумы", rb.RED)
        put(88, 34, "вход", rb.RED, fb)
    else:
        lo, hi = (25, 33) if model == 3 else (30, 40)
        band(48, 88, lo, hi, GOLD)
        rb._dashed(d, X(pts[1][0]), Y(18), X(43), rb.RED, 2, 8, 6)
        d.line((X(pts[2][0]), Y(pts[2][1]), X(54), Y(pts[2][1])), fill=rb.INK, width=2)
        put(pts[2][0] + 3, pts[2][1], "слом", rb.INK, f, -18)
        put(78 if model == 3 else 89, (lo + hi) / 2, "FVG", rb.INK, fb)
        put(pts[3][0] + 3, 4, "снятие", rb.RED)
        put(66, lo - 10, "вход", rb.RED, fb)
        if model == 2:
            rb._dashed(d, X(59), Y(54), X(72), rb.RED, 2, 6, 5)
            put(58, 47, "IDM", rb.RED, fb)
        if model == 3:
            for v, t in ((80, "0"), (34.1, "0,62"), (21.5, "0,79"), (6, "1")):
                rb._dashed(d, X(56), Y(v), X(94), "#9a9a9a", 2, 8, 6)
                put(95, v, t, rb.GREY)
    d.line([(X(a), Y(b)) for a, b in pts], fill=rb.INK, width=4, joint="curve")
    (ax, ay), (bx, by) = [(X(a), Y(b)) for a, b in pts[-2:]]
    L = max(1.0, ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5)
    ux, uy = (bx - ax) / L, (by - ay) / L
    for q in (1, -1):
        d.line((bx, by, bx - 20 * ux + q * 10 * uy, by - 20 * uy - q * 10 * ux), fill=rb.INK, width=4)


def _story(e: dict) -> tuple[str, str, list[tuple[str, bool]]]:
    long_ = e["side"] == "LONG"
    low, high = ("минимум", "максимум") if long_ else ("максимум", "минимум")
    over = "выше" if long_ else "ниже"
    if e["state"] != "ENTRY":
        place = ("верху" if long_ else "низу") + " коробки" if e.get("box") else "FVG"
        return "Ждём откат", f"{e['symbol']} · {side_ru(e['side']).lower()}", [
            (f"Цена сняла {low} в зоне старшего таймфрейма и закрылась {over} уровня слома.", False),
            (f"Вход только после возврата к {place} и реакции M15.", True)]
    m = e["model"]
    body = {
        1: [(f"Цена зашла в зону старшего таймфрейма и сняла {low}. Потом H1 закрылась {over} последнего {high}а и оставила FVG.", False),
            ("Вход на возврате в FVG.", True)],
        2: [(f"После слома цена сделала маленький откат: его {low} и есть приманка.", False),
            ("Сначала сняли приманку, потом цена дошла до FVG.", True)],
        3: [(f"Сетка Фибоначчи от экстремума снятия до {high}а после слома.", False),
            ("FVG лежит между уровнями 0,62 и 0,79 — откат зашёл в него.", True)],
        4: [(f"Цена стояла в диапазоне и оставила равные {low}ы, за ними зона старшего таймфрейма.", False),
            ("Их сняли, цена прошла весь диапазон. Вход на откате.", True)]}[m]
    return f"Модель {m}", MODEL_RU[m], body


def render_chart(e: dict, by_tf: dict) -> io.BytesIO:
    from PIL import Image, ImageDraw
    sym, long_, done = e["symbol"], e["side"] == "LONG", e["state"] == "ENTRY"
    bars = list(by_tf["H1"])
    if done:
        stop_t = _dt(e["trigger_close_utc"])
        bars = [b for b in bars if _dt(b.dt) + H1 <= stop_t]
        tail = [b for b in by_tf["M15"] if bars and _dt(bars[-1].dt) + H1 <= _dt(b.dt) < stop_t]
        if tail:       # незакрытый час до момента входа — из закрытых M15
            bars.append(Candle(tail[0].dt, tail[0].open, max(b.high for b in tail), min(b.low for b in tail), tail[-1].close))
    times = [_dt(b.dt) for b in bars]
    at = lambda raw: max(0, min(len(bars) - 1, bisect_left(times, _dt(raw) + timedelta(seconds=1)) - 1))
    begin = at(e.get("box_start_dt") or e["level_dt"])
    off = max(0, min(begin - 12, len(bars) - 45), len(bars) - 84)
    bars, times = bars[off:], times[off:]
    W = 1080
    im = Image.new("RGB", (W, 2400), rb.BG)
    d = ImageDraw.Draw(im, "RGBA")
    title, sub, body = _story(e)
    y0 = rb._header(im, d, title, sub, body)
    px0, py0, px1, py1 = 40, y0, W - 40, y0 + 760
    d.rounded_rectangle((px0, py0, px1, py1), radius=18, fill="#ffffff", outline=rb.LGREY, width=2)
    d.text((px0 + 24, py0 + 14), f"{sym} · H1 · {side_ru(e['side']).lower()}", fill=rb.GREY, font=rb._font(26, True))
    vals = [v for b in bars for v in (b.high, b.low)] + [e["extreme"], *e["poi"]]
    if done:
        vals += [e["stop"], e["tp2"]]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.07 or 1e-6
    lo, hi = lo - pad, hi + pad
    T, B, L, R = py0 + 96, py1 - 36, px0 + 24, px1 - 196
    Y = lambda p: B - (max(lo, min(hi, p)) - lo) / (hi - lo) * (B - T)
    step = (R - L) / (len(bars) + 3)
    X = lambda i: L + step * (i + 0.5)
    band = lambda x, xe, a, b, col, outline=None: d.rectangle((x, min(Y(a), Y(b)), xe, max(Y(a), Y(b), min(Y(a), Y(b)) + 3)), fill=col, outline=outline)
    f, fb = rb._font(23), rb._font(23, True)
    xi, ki, li = at(e["extreme_dt"]), at(e["break_dt"]), at(e["level_dt"])
    rows: list[tuple[float, str, str, bool]] = []      # подписи справа, без наложений
    # зона старшего ТФ
    band(L, X(min(len(bars) - 1, xi + 6)), *e["zone"], GREYZ)
    edge = e["zone"][0] if long_ else e["zone"][1]
    zone_lab = (L + 8, Y(edge) + (6 if long_ else -32), f"Зона старшего ТФ · {e['zone_name']}")
    if not getattr(cfg, "STAGE120_WHITE_TEXT_POLISH", True):
        d.text(zone_lab[:2], zone_lab[2], fill=rb.GREY, font=rb._font(20))
    if e.get("box"):
        bi = at(e["box_start_dt"])
        band(X(bi) - step / 2, X(xi) , *e["box"], (236, 236, 220, 150), "#a9a99a")
        d.text((X(bi), Y(e["box"][1]) - 32 if long_ else Y(e["box"][0]) + 6), "Исходный диапазон", fill=rb.INK, font=f)
        rows.append((e["break_level"], "верх коробки" if long_ else "низ коробки", "#77776a", False))
        rb._dashed(d, X(xi), Y(e["break_level"]), R, "#77776a", 2, 8, 6)
    else:
        gi = at(e["poi_dt"])
        band(X(gi) - step / 2, R, *e["poi"], GOLD)
        rows.append((sum(e["poi"]) / 2, "FVG", rb.INK, True))
    if done and e["in_ote"] and not e.get("box"):
        ext, end = e["extreme"], e["leg_end"]
        for q, name in ((0, "0"), (.62, "0,62"), (.79, "0,79"), (1, "1")):
            p = end + (ext - end) * q
            rb._dashed(d, X(ki), Y(p), R, "#8f8f8f", 2, 8, 6)
            rows.append((p, name, rb.GREY, False))
    cw = max(4, step * 0.58)
    for i, b in enumerate(bars):
        rb._candle(d, X(i), cw, b.open, b.high, b.low, b.close, Y)
    if getattr(cfg, "STAGE120_WHITE_TEXT_POLISH", True):
        # Stage120: подпись зоны поверх свечей на белой подложке (раньше свечи её перекрывали)
        zf = rb._font(20)
        zw = d.textlength(zone_lab[2], font=zf)
        d.rounded_rectangle((zone_lab[0] - 4, zone_lab[1] - 2, zone_lab[0] + zw + 6, zone_lab[1] + 26), radius=6,
                            fill=(255, 255, 255, 235))
        d.text(zone_lab[:2], zone_lab[2], fill=rb.GREY, font=zf)
    # снятие и слом
    rb._dashed(d, X(li), Y(e["level"]), X(xi) + step, rb.RED, 3, 10, 7)
    d.text((X(xi) + step * 0.6, Y(e["extreme"]) + (6 if long_ else -34)), "Снятие", fill=rb.RED, font=fb, stroke_width=4, stroke_fill="#ffffff")
    if not e.get("box"):
        seg = bars[li:xi] or bars[:1]
        hi_i = li + (max(range(len(seg)), key=lambda j: seg[j].high) if long_ else min(range(len(seg)), key=lambda j: seg[j].low))
        rb._dashed(d, X(hi_i), Y(e["break_level"]), X(ki) + step, rb.INK, 2, 10, 7)
        mid = (X(hi_i) + X(ki)) / 2 - d.textlength("Слом", font=fb) / 2
        d.text((mid, Y(e["break_level"]) + (-34 if long_ else 8)), "Слом", fill=rb.INK, font=fb, stroke_width=4, stroke_fill="#ffffff")
    if done:
        if e.get("idm"):
            mi = at(e["idm"]["dt"])
            rb._dashed(d, X(mi) - step, Y(e["idm"]["price"]), X(len(bars) - 1) + step, rb.RED, 2, 8, 6)
            d.text((X(mi) + step * 0.2, Y(e["idm"]["price"]) + (5 if long_ else -32)), "IDM", fill=rb.RED, font=fb, stroke_width=4, stroke_fill="#ffffff")
        xe, ye = X(len(bars) - 1), Y(e["entry"])
        d.ellipse((xe - 8, ye - 8, xe + 8, ye + 8), fill=rb.RED, outline="#ffffff", width=2)
        deep = Y(e["stop"])
        ty = deep + 12 if long_ else deep - 54
        rb._tag(d, min(xe - 46, R - 100), max(T, min(B - 42, ty)), "Вход")
        for p, col in ((e["stop"], rb.RED), (e["tp1"], rb.GREEN), (e["tp2"], rb.GREEN)):
            rb._dashed(d, xe + 10, Y(p), R, col, 3, 6, 5)
        rows += [(e["entry"], f"вход {fmt(sym, e['entry'])}", rb.INK, True), (e["stop"], f"стоп {fmt(sym, e['stop'])}", rb.RED, True),
                 (e["tp1"], f"TP1 {fmt(sym, e['tp1'])}", rb.GREEN, True), (e["tp2"], f"TP2 {fmt(sym, e['tp2'])}", rb.GREEN, True)]
    _right_labels(d, rows, Y, R, T, B)
    yy = py1 + 22
    facts = (f"Вход {fmt(sym, e['entry'])} · стоп {fmt(sym, e['stop'])} · TP2 {fmt(sym, e['tp2'])} · риск/цель 1:{e['rr_tp2']:.1f}" if done else
             f"Зона входа {fmt(sym, e['poi'][0])}–{fmt(sym, e['poi'][1])} · отмена за {fmt(sym, e['extreme'])}")
    for line in rb._wrap(d, facts, rb._font(27, True), W - 120):
        d.text((60, yy), line, fill=rb.INK, font=rb._font(27, True)); yy += 38
    if e.get("model"):
        yy += 12
        d.rounded_rectangle((px0, yy, px1, yy + 400), radius=18, fill="#ffffff", outline=rb.LGREY, width=2)
        d.text((px0 + 24, yy + 14), f"Схема модели {e['model']}", fill=rb.GREY, font=rb._font(26, True))
        _scheme(d, e["model"], (px0 + 50, yy + 74, px1 - 90, yy + 370), long_)
        yy += 400
    return rb._finish(im, d, yy, "Закрытые свечи H1 · вход по закрытой M15 · новый модуль, проверка на демо",
                      f"ict4_{sym.replace('/', '')}_{e['side']}_{e['model']}.png")


def _right_labels(d, rows, Y, x, T, B) -> None:
    rows = sorted(rows, key=lambda r: Y(r[0]))
    size, gap = 21, 27
    ys = []
    for r in rows:
        y = Y(r[0]) - 13
        ys.append(max(y, ys[-1] + gap) if ys else max(T - 10, y))
    over = (ys[-1] + gap - B - 20) if ys else 0
    if over > 0:
        ys[-1] -= over
        for i in range(len(ys) - 2, -1, -1):
            ys[i] = min(ys[i], ys[i+1] - gap)
    for (p, text, col, bold), y in zip(rows, ys):
        d.line((x + 2, Y(p), x + 12, y + 13), fill=col, width=1)
        d.text((x + 16, y), text, fill=col, font=rb._font(size, bold))


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not _c("ICT4_CHART_IMAGES", True):
        return None
    try:
        return render_chart(card[1], card[2])
    except Exception:
        log.exception("ICT4_RENDER_FAILED key=%s", card[1].get("key"))
        return None


# ───────────────────────────── состояние и скан ─────────────────────────────
def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "ict_entry_models_state.json"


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


def _final(by, tf: str, minutes: int) -> list[Candle]:
    """Stage106: закрытые H4/D1 без свечи, закрывшейся уже ПОСЛЕ начала загрузки
    (правило A8, как у M15 и H1): её high/low/close промежуточные, зона по ней сместится."""
    bars = closed_candles(by.get(tf) or [], minutes)
    started = getattr(by, "request_started_by_tf", {}).get(tf)
    if started and _c("STAGE106_ICT4_FINAL_HTF", True):
        while bars and bar_close_utc(_dt(bars[-1].dt), minutes).timestamp() > float(started):
            bars = bars[:-1]
    return bars


def _series(by_tf) -> dict:
    by = by_tf or {}
    return {"M15": h4os._final_m15(by), "H1": rb._h1(by), "H4": _final(by, "H4", 240), "D1": _final(by, "D1", 1440)}


def process_market(market: dict, events=None, now: datetime | None = None, *, news_ok: bool = True) -> list[str]:
    """Новые и ещё не доставленные карточки. После отправки — mark_delivered(text)."""
    now = now or datetime.now(timezone.utc)
    _PENDING_CARDS.clear()
    state = _load()
    sent, pending = state.setdefault("sent", {}), state.setdefault("pending", {})
    active, watch = state.setdefault("active", {}), state.setdefault("watch", {})
    ttl = timedelta(minutes=float(_c("ICT4_MAX_LATE_MINUTES", 20)))
    wait_ttl = timedelta(minutes=float(_c("ICT4_WAIT_LATE_MINUTES", 60)))
    max_run = float(_c("ICT4_MAX_RUN_R", 0.5))
    send = str(_c("ICT4_MODE", "send")).lower() == "send"
    series: dict[str, dict] = {}
    live: dict[str, dict] = {}
    for symbol in _pairs():
        try:
            by = series[symbol] = _series(market.get(symbol))
            for e in evaluate(symbol, by["M15"], by["H1"], by["H4"], by["D1"], events,
                              recent_h1=int(_c("ICT4_SCAN_H1", 64))):
                live[e["key"]] = e
        except Exception:
            log.exception("ICT4 %s", symbol)
    for digest, item in list(pending.items()):
        e, kind = item["event"], item["kind"]
        anchor = _dt(e["trigger_close_utc"] if kind == "entry" else e["ready_utc"])
        bars = (series.get(e["symbol"]) or {}).get("M15") or []
        if kind == "entry":
            moved = h4os.price_moved(e, bars, max_run)[0]
            if moved or now - anchor > ttl:
                pending.pop(digest); sent[e["key"]] = "moved" if moved else "late"
            elif why := h4os._entry_block(e, market, now, retry=True):
                pending.pop(digest); sent[e["key"]] = "skip:" + why
        elif now - anchor > wait_ttl or live.get(e["key"], {}).get("state") != "WAIT":
            pending.pop(digest)
            if now - anchor > wait_ttl:
                sent[e["key"] + "|wait"] = "late"
    queued = {(v["event"]["key"], v["kind"]) for v in pending.values()}
    busy = ({v["event"]["symbol"] for v in active.values()}
            | {v["event"]["symbol"] for v in pending.values() if v["kind"] == "entry"})
    for key, e in live.items():
        symbol, bars = e["symbol"], series[e["symbol"]]["M15"]
        if key in sent or (key, "entry") in queued:
            continue
        if e["state"] == "ENTRY":
            tc = _dt(e["trigger_close_utc"])
            verdict = ""
            if now - tc > ttl:
                verdict = "late"
            elif h4os.price_moved(e, bars, max_run)[0]:
                verdict = "moved"
            elif e["rejects"]:
                verdict = "skip:" + e["rejects"][0]
            elif symbol in busy:
                verdict = "skip:already_open"
            elif why := h4os._entry_block(e, market, now, pending):
                verdict = "skip:" + why
            elif not send:
                verdict = "observe"
            if verdict:
                sent[key] = verdict
                log.info("ICT4_%s key=%s model=%s entry=%s stop=%s", verdict.upper(), key, e["model"], e["entry"], e["stop"])
                continue
            e["news_checked"] = bool(news_ok)
            told = (watch.get(key) or {}).get("event") or {}
            if told.get("poi") and told.get("poi_dt") != e.get("poi_dt"):
                e["wait_poi"] = list(told["poi"])       # ждали один FVG, вход в другом
            pending[_digest(format_entry(e))] = {"event": e, "kind": "entry"}
            busy.add(symbol)
            log.info("ICT4_SIGNAL key=%s model=%s entry=%s", key, e["model"], e["entry"])
        elif e["state"] == "WAIT" and e.get("poi") and send and _c("ICT4_WAIT_CARDS", True):
            wk = key + "|wait"
            if wk in sent or (key, "wait") in queued or symbol in busy:
                continue
            if _zone_spent(e):
                sent[wk] = "zone_used"
                continue
            if now - _dt(e["ready_utc"]) > wait_ttl:
                sent[wk] = "late"
                continue
            pending[_digest(format_wait(e))] = {"event": e, "kind": "wait"}
    # Сетап с карточкой «ждём откат»: запомнить, чем кончилось.
    for key, item in watch.items():
        e = live.get(key)
        if e and e["state"] == "DEAD":
            item["end"] = DEAD_RU.get(e["reason"], e["reason"])
        elif e and e["state"] == "ENTRY" and key in sent and sent[key] != "sent":
            item["end"] = "вход был, но не отправлен: " + SKIP_RU.get(sent[key].replace("skip:", ""), sent[key])
        elif e is None and now - _dt(item["event"]["break_close_utc"]) > timedelta(days=4):
            item["end"] = DEAD_RU["EXPIRED"]
    if len(sent) > 800:
        state["sent"] = dict(list(sent.items())[-600:])
    _save(state)
    msgs = []
    for item in sorted(pending.values(), key=lambda v: v["kind"] != "entry"):
        e = item["event"]
        text = format_entry(e) if item["kind"] == "entry" else format_wait(e)
        msgs.append(text)
        _PENDING_CARDS[text] = (item["kind"], e, series.get(e["symbol"]) or {})
    return msgs


def mark_delivered(text: str) -> bool:
    state = _load()
    item = (state.get("pending") or {}).pop(_digest(text), None)
    if not item:
        return False
    e = item["event"]
    if item["kind"] == "wait":
        state.setdefault("sent", {})[e["key"] + "|wait"] = "sent"
        state.setdefault("watch", {})[e["key"]] = {"event": e}
    else:
        state.setdefault("sent", {})[e["key"]] = "sent"
        state.setdefault("watch", {}).pop(e["key"], None)
        state.setdefault("active", {})[e["key"]] = {"event": e, "notified": []}
    _save(state)
    _PENDING_CARDS.pop(text, None)
    return True


def _simulate(e: dict, m15: list[Candle]) -> dict:
    return h4os.with_costs(e, h4os.simulate(e, m15, float(_c("ICT4_MAX_HOLD_HOURS", 48))))


def followups(market: dict, now: datetime | None = None) -> list[tuple[str, str]]:
    """(id, текст): TP1 / стоп / безубыток / TP2 / по времени и «отката не было»."""
    state = _load(); out = []
    for key, item in (state.get("watch") or {}).items():
        if item.get("end"):
            e = item["event"]
            out.append((f"{key}|END", f"{HEADER} · {e['symbol']} · ⌛ БЕЗ ВХОДА ({side_ru(e['side']).lower()})\n{item['end'][:1].upper() + item['end'][1:]}."))
    for key, item in (state.get("active") or {}).items():
        e = item["event"]
        bars = _series(market.get(e["symbol"]))["M15"]
        if not bars:
            continue
        o = item["outcome"] = _simulate(e, bars)
        for ev in (["TP1"] if o["tp1"] else []) + ([o["result"]] if o["result"] != "OPEN" else []):
            fid = f"{key}|{ev}"
            if fid in item["notified"]:
                continue
            r = f" · итог {o['r']:+.2f}R" if ev != "TP1" and o.get("r") is not None else ""
            wk = h4os.close_note(o) if ev == "TIMEOUT" else ""
            out.append((fid, f"{HEADER} · {e['symbol']} {side_ru(e['side'])} · модель {e['model']}\n"
                             f"{h4os._RESULT_TEXT[ev]}{wk}{r}\nВход {fmt(e['symbol'], e['entry'])} · {_ams(e['trigger_close_utc'])}"))
    _save(state)
    return out


def mark_followup_delivered(fid: str) -> None:
    state = _load()
    key, ev = fid.rsplit("|", 1)
    if ev == "END":
        item = state.get("watch", {}).pop(key, None)
        if item:
            state["waits_lost"] = int(state.get("waits_lost", 0)) + 1
    item = state.get("active", {}).get(key)
    if item and ev != "END":
        item["notified"].append(fid)
        if ev != "TP1":
            e = item["event"]
            state.setdefault("results", []).append({"key": key, "symbol": e["symbol"], "side": e["side"], "model": e["model"],
                                                    "result": ev, "r": (item.get("outcome") or {}).get("r"), "at": e["trigger_close_utc"]})
            state["results"] = state["results"][-400:]
            state["active"].pop(key)
    _save(state)


def stats_text() -> str:
    state = _load()
    res = state.get("results", [])
    lines = [f"{HEADER} · ЖУРНАЛ", f"Режим: {_c('ICT4_MODE', 'send')} · ждём откат: {len(state.get('watch', {}))} · "
             f"открытых сделок: {len(state.get('active', {}))} · ожиданий без входа: {state.get('waits_lost', 0)}"]
    for m in (1, 2, 3, 4):
        rs = [r["r"] for r in res if r["model"] == m and isinstance(r.get("r"), (int, float))]
        lines.append(f"Модель {m} ({MODEL_RU[m]}): " + (f"{len(rs)} сд. · в плюс {sum(r > 0 for r in rs)} · итого {sum(rs):+.1f}R" if rs else "сделок нет"))
    for r in res[-8:]:
        rr = f" {r['r']:+.2f}R" if isinstance(r.get("r"), (int, float)) else ""
        lines.append(f"  {_ams(r['at'])} {r['symbol']} {side_ru(r['side'])} м{r['model']}: {h4os.RESULT_RU.get(r['result'], r['result'])}{rr}")
    by: dict[str, int] = {}
    for v in state.get("sent", {}).values():
        if v != "sent" and v != "late":
            name = SKIP_RU.get(v.replace("skip:", ""), v)
            by[name] = by.get(name, 0) + 1
    if by:
        lines.append("Не отправлено: " + ", ".join(f"{k} {v}" for k, v in by.items()))
    return "\n".join(lines)


# ───────────────────────────── бэктест ─────────────────────────────
BACKTEST_WANTS_D1 = True      # bot._h4_backtest_rows добавит D1 из живого кэша (без лишнего запроса)


def backtest(symbol: str, m15: list[Candle], h1: list[Candle], h4: list[Candle] | None = None,
             d1: list[Candle] | None = None) -> list[dict]:
    """Тот же evaluate(), что и вживую, с зонами H4 и D1 и фильтром «D1 и H4 против»."""
    rows = []
    for e in evaluate(symbol, m15, h1, h4 or [], d1 or []):
        row = {"symbol": symbol, "d1": bool(d1), "t0": e["break_close_utc"], "reason": e["reason"] or e["state"],
               "event": e if e["state"] == "ENTRY" else None}
        if row["event"]:
            row["outcome"] = _simulate(e, m15)
        rows.append(row)
    return rows


def backtest_report(rows: list[dict]) -> str:
    if not rows:
        return f"{HEADER} · БЭКТЕСТ\nСетапов не найдено."
    trig = [r for r in rows if r["event"]]
    good = [r for r in trig if not r["event"]["rejects"]]
    lines = [f"{HEADER} · БЭКТЕСТ", f"Период сетапов: {min(r['t0'] for r in rows)[:10]} – {max(r['t0'] for r in rows)[:10]}",
             f"Снятие + слом: {len(rows)} · с входом на откате: {len(trig)} · прошли фильтры: {len(good)}", "",
             "Всего: " + h4os._summary(sorted(good, key=lambda r: r["event"]["trigger_close_utc"]))]
    for m in (1, 2, 3, 4):
        lines.append(f"Модель {m} ({MODEL_RU[m]}): " + h4os._summary([r for r in good if r["event"]["model"] == m]))
    lines += ["", "Все входы без фильтров: " + h4os._summary(trig), "", "По парам:"]
    for p in sorted({r["symbol"] for r in rows}):
        lines.append(f"  {p}: " + h4os._summary([r for r in good if r["symbol"] == p]))
    gone = "" if all(r.get("d1") for r in rows) else "зоны D1 и фильтр «D1 и H4 против» (D1 нет в кэше), "
    lines += ["", f"Внутри одной M15 считается худший исход, итог — за вычетом спреда. Здесь не учтены: {gone}новости и правило «одна сделка на пару». "
              "Меньше 30 сделок на модель — выводов делать нельзя."]
    return "\n".join(lines)


def backtest_csv(rows: list[dict]) -> bytes:
    cols = ["symbol", "model", "side", "trigger_close_utc", "entry", "stop", "tp1", "tp2", "zone_name", "zone_visits", "rejects", "result", "r"]
    out = [",".join(cols)]
    for r in rows:
        if not r["event"]:
            continue
        e, o = r["event"], r["outcome"]
        out.append(",".join([e["symbol"], str(e["model"]), e["side"], e["trigger_close_utc"], *(fmt(e["symbol"], e[k]) for k in ("entry", "stop", "tp1", "tp2")),
                             e["zone_name"], str(e["zone_visits"]), "|".join(e["rejects"]), o["result"], "" if o["r"] is None else str(o["r"])]))
    return ("\n".join(out) + "\n").encode("utf-8")
