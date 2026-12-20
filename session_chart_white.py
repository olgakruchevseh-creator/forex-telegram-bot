"""Stage111 · белая картинка сессии: Эхо (D1/H4/H1) + Next Pivot + Adaptive ZigZag.

Стиль как у «Дневного блока отказа» и «4 моделей ICT»: светлый фон, крупный
шрифт, пояснения прямо на картинке. Только отображение: ничего не пишет в
журналы, не голосует и не меняет сигналы. Цифры берутся из того же bundle,
что и подпись под фото, поэтому картинка и текст не расходятся.
"""
from __future__ import annotations

import io
import logging
import re
from datetime import datetime, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

import config as cfg

log = logging.getLogger(__name__)

BG, INK, GREY, LGREY, RED, WHITE = "#f1f1ef", "#121212", "#6b6b6b", "#dedede", "#e8401c", "#ffffff"
GREEN_T, RED_T, AMBER_T = "#1aa055", "#d9431e", "#c98a00"
NAVY = "#1f3b73"          # ZigZag
TEAL = "#0a9cad"          # линия тренда
ORANGE = "#e67700"        # ATR
VIOLET = "#7b3fb5"        # Quasimodo
BLUE = "#2f6fdb"          # Next Pivot
FUTURE_BG = "#f6f6f2"

# Эхо: один цвет стороны, три оттенка — D1 тёмный, H4 средний, H1 светлый.
ECHO_COLORS = {
    "LONG": {"D1": "#0b5d33", "H4": "#16934f", "H1": "#52c486"},
    "SHORT": {"D1": "#8c1c0a", "H4": "#d9431e", "H1": "#f0896b"},
    "WEAK": {"D1": "#7a7a7a", "H4": "#9a9a9a", "H1": "#b8b8b8"},
}
ECHO_STYLE = {"D1": (6, 20, 8), "H4": (5, 13, 8), "H1": (4, 7, 6)}   # толщина, штрих, пробел
TF_ORDER = ("D1", "H4", "H1")

_EMOJI_COLORS = (("🟢", GREEN_T), ("🔴", RED_T), ("🟡", AMBER_T), ("⚪", GREY))
_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")


def _font(size: int, bold: bool = False):
    import rejection_block_d1 as rb
    return rb._font(size, bold)


def _wrap(draw, text: str, font, width: int) -> list[str]:
    import rejection_block_d1 as rb
    return rb._wrap(draw, text, font, width)


def _local_tz():
    return ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))


def _utc(raw) -> datetime | None:
    try:
        dt = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _trading_hours(a: datetime, b: datetime) -> float:
    """Часы между a и b без закрытия рынка на выходные/праздники."""
    if b <= a:
        return 0.0
    import market_hours
    raw = (b - a).total_seconds() / 60.0
    return max(0.0, raw - market_hours.closure_minutes_between(a, b)) / 60.0


def _add_trading_hours(start: datetime, hours: float) -> datetime:
    """start + hours торгового времени (выходные/праздники перепрыгиваются)."""
    import market_hours
    t, left = start, float(hours) * 60.0
    for _ in range(5000):
        if left <= 1e-9:
            break
        step = min(60.0, left)
        nxt = t + timedelta(minutes=step)
        left -= step - market_hours.closure_minutes_between(t, nxt)
        t = nxt
    return t


def _target_time(row: dict, anchor: datetime, h: float) -> datetime:
    """Время цели Эхо через h свечей своего ТФ.

    D1: закрытие дня поставщика — 20:00 UTC; дни с меткой СБ/ВС пропускаются
    (их нет в дневном ряду). Остальные ТФ — торговые часы через выходные."""
    if row.get("tf") == "D1" and float(row.get("bar_hours") or 24) >= 24:
        t, left = anchor, int(round(h))
        while left > 0:
            t += timedelta(days=1)
            if t.weekday() < 5:
                left -= 1
        return t
    return _add_trading_hours(anchor, h * float(row.get("bar_hours") or 1))


def _price(symbol: str, value: float) -> str:
    return f"{float(value):.{3 if 'JPY' in symbol else 5}f}"


def _ru(side) -> str:
    return {"LONG": "ЛОНГ", "SHORT": "ШОРТ"}.get(str(side or "").upper(), "НЕЙТРАЛЬНО")


def _arrow(side) -> str:
    return {"LONG": "↑", "SHORT": "↓"}.get(str(side or "").upper(), "·")


def _clean(text: str) -> tuple[str, str]:
    """Строка подписи без эмодзи + цвет по её кружку (🟢/🔴/🟡/⚪)."""
    color = INK
    for emoji, col in _EMOJI_COLORS:
        if emoji in text:
            color = col
            break
    plain = _EMOJI_RE.sub("", text)
    plain = re.sub(r"\s{2,}", " ", plain).replace(": ·", ":").strip()
    return plain, color


# ── Эхо по ТФ ──────────────────────────────────────────────────────────────────

def echo_rows(bundle: dict) -> dict:
    """{tf: row} для D1/H4/H1. H1 — из основного Эхо (то же, что в подписи)."""
    rows = dict(bundle.get("echo_mtf") or {})
    er = ((bundle.get("echo") or {}).get("result") or {})
    if er.get("side") and er.get("current") is not None:
        share = er.get("raw_confidence", er.get("direction_probability"))
        try:
            pct = int(round(float(share)))
        except (TypeError, ValueError):
            pct = 0
        weak = bool(er.get("weak")) or pct < int(round(100 * float(getattr(cfg, "ECHO_MIN_CONFIDENCE", 0.62))))
        av = float(er.get("atr") or 0)
        cur = float(er["current"])
        exp = er.get("expected_by_horizon") or {}
        path = [(0, cur)] + [(int(h), cur + av * float(v)) for h, v in sorted(exp.items(), key=lambda kv: int(kv[0]))
                             if str(h).isdigit()]
        end_h = str(er.get("session_hours") or (path[-1][0] if path else ""))
        corr = (er.get("corridor_by_horizon") or {}).get(end_h) or {}
        rows["H1"] = {"tf": "H1", "side": er["side"], "pct": pct, "weak": weak,
                      "anchor_price": cur, "anchor_close_utc": None, "bar_hours": 1.0,
                      "path": path, "end_price": path[-1][1] if path else cur,
                      "end_q25": corr.get("q25_price"), "end_q75": corr.get("q75_price"),
                      "horizon_bars": path[-1][0] if path else 0}
    return rows


def echo_summary(rows: dict) -> str:
    parts = []
    for tf in TF_ORDER:
        row = rows.get(tf)
        if not row:
            parts.append(f"{tf} мало похожих")
        elif row.get("weak") and row.get("weak_reason") == "few":
            parts.append(f"{tf} {_arrow(row['side'])} {row.get('pct', 0)}% мало случаев")
        elif row.get("weak"):
            parts.append(f"{tf} без перевеса ({row.get('pct', 0)}%)")
        else:
            parts.append(f"{tf} {_arrow(row['side'])} {_ru(row['side'])} {row.get('pct', 0)}%")
    return "Эхо: " + " · ".join(parts)


def echo_caption_line(bundle: dict) -> str:
    """Строка для подписи под фото: только старшие ТФ (H1 уже есть строкой «Эхо:»)."""
    if "echo_mtf" not in bundle:
        return ""
    rows = bundle.get("echo_mtf") or {}
    parts = []
    for tf in ("D1", "H4"):
        row = rows.get(tf)
        if not row:
            parts.append(f"{tf} мало похожих ситуаций")
        elif row.get("weak") and row.get("weak_reason") == "few":
            parts.append(f"{tf} ⚪ {_ru(row['side'])} {row.get('pct', 0)}%, мало независимых случаев")
        elif row.get("weak"):
            parts.append(f"{tf} ⚪ без перевеса {row.get('pct', 0)}%")
        else:
            parts.append(f"{tf} {'🟢' if row['side'] == 'LONG' else '🔴'} {_ru(row['side'])} {row.get('pct', 0)}%")
    return "Эхо старших ТФ: " + " · ".join(parts)


def _echo_color(row: dict) -> str:
    key = "WEAK" if row.get("weak") else row.get("side", "WEAK")
    return ECHO_COLORS.get(key, ECHO_COLORS["WEAK"])[row["tf"]]


# ── рисование ──────────────────────────────────────────────────────────────────

def _dash_line(draw, a, b, color, width=3, dash=12, gap=8):
    import math
    (x1, y1), (x2, y2) = a, b
    length = math.hypot(x2 - x1, y2 - y1)
    if length <= 0:
        return
    pos = 0.0
    while pos < length:
        t1, t2 = pos / length, min(length, pos + dash) / length
        draw.line((x1 + (x2 - x1) * t1, y1 + (y2 - y1) * t1, x1 + (x2 - x1) * t2, y1 + (y2 - y1) * t2),
                  fill=color, width=width)
        pos += dash + gap


def _arrowhead(draw, a, b, color, size=14):
    import math
    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    p1 = (b[0] - size * math.cos(ang - .45), b[1] - size * math.sin(ang - .45))
    p2 = (b[0] - size * math.cos(ang + .45), b[1] - size * math.sin(ang + .45))
    draw.polygon([b, p1, p2], fill=color)


def _pill(draw, x, y, text, color, size=20, fill=WHITE, bold=True, anchor_right=False):
    f = _font(size, bold)
    w = draw.textlength(text, font=f) + 18
    if anchor_right:
        x -= w
    draw.rounded_rectangle((x, y, x + w, y + size + 12), radius=8, fill=fill, outline=color, width=2)
    draw.text((x + 9, y + 5), text, fill=color, font=f)
    return x, w


def _place(occupied: list[tuple[float, float]], y: float, h: float, lo: float, hi: float) -> float:
    """Сдвинуть подпись по вертикали, чтобы не налезала на уже поставленные."""
    if getattr(cfg, "STAGE113_WHITE_CARD_FIXES", True):
        # Stage113 (F113-3): прежний цикл качался между двумя занятыми местами и при
        # 3–4 близких подписях (Эхо D1/H4/H1 + Pivot) клал одну прямо на другую.
        import white_card
        return white_card._place(occupied, y, h, lo, hi)
    y = max(lo, min(hi - h, y))
    for _ in range(40):
        clash = next(((a, b) for a, b in occupied if y < b + 3 and y + h > a - 3), None)
        if not clash:
            break
        y = clash[1] + 4 if clash[1] + 4 + h <= hi else clash[0] - h - 4
        y = max(lo, min(hi - h, y))
    occupied.append((y, y + h))
    return y


def _zz_projection(zz: dict, full_h1, current: float, av: float, future: int):
    """Та же схема следующего угла ZigZag, что на прежней картинке."""
    from analysis import zigzag
    raw = zz.get("h1_confirmed_swings") or []
    if not raw:
        raw = [{"index": p.index, "price": p.price, "kind": p.kind}
               for p in zigzag(full_h1, float(cfg.ZIGZAG_PCT.get("H1", .18)), cfg.ZIGZAG_MIN_BARS)]
    zz_low, zz_high = int(zz.get("duration_low") or 0), int(zz.get("duration_high") or 0)
    zz_mid = max(1, int(round((zz_low + zz_high) / 2))) if zz_high else 0
    proj = []
    if raw and zz_mid:
        amps = [abs(float(b["price"]) - float(a["price"])) for a, b in zip(raw, raw[1:])
                if int(b["index"]) > int(a["index"])]
        if amps:
            typical = float(median(amps[-10:]))
            last = raw[-1]
            sign = 1 if last["kind"] == "low" else -1
            corner = float(last["price"]) + sign * typical
            corner = max(corner, current + av * .35) if sign > 0 else min(corner, current - av * .35)
            ch = min(future - 3, max(1, zz_mid))
            rh = min(future, ch + max(3, min(6, int(round(ch * .55)))))
            rev = corner - sign * max(typical * .62, av * .55)
            proj = [(0, current), (ch, corner), (rh, rev)]
    return raw, proj, zz_low, zz_high


def render(bundle: dict, by_tf: dict) -> io.BytesIO:
    from PIL import Image, ImageDraw
    from analysis import closed_candles, atr
    import zigzag_scanner
    import session_projection_reports as spr

    symbol = str(bundle.get("symbol") or "")
    full_h1 = closed_candles((by_tf or {}).get("H1") or [], 60)
    hist_n = int(getattr(cfg, "STAGE111_CHART_H1_BARS", 48))
    bars = full_h1[-hist_n:]
    if len(bars) < 8:
        raise ValueError("Белая картинка сессии: мало закрытых H1")
    offset = len(full_h1) - len(bars)
    echo = ((bundle.get("echo") or {}).get("result") or {})
    pivot = dict((bundle.get("pivot") or {}).get("result") or {})
    zz = bundle.get("zigzag") or zigzag_scanner.analyze_symbol(symbol, by_tf)
    levels_brief = bundle.get("levels_brief") or {}
    atr_info = bundle.get("atr_levels") or {}
    qm_info = bundle.get("quasimodo") or {}
    trend_info = bundle.get("trend") or {}
    killer_info = bundle.get("killer") or {}
    rows = echo_rows(bundle)
    current = float(bars[-1].close)
    av = float(echo.get("atr") or atr(bars, 14) or max(current * .0005, 1e-8))

    # Время → индекс свечи на графике (закрытие H1 i = открытие i + 1 ч).
    closes = [(_utc(b.dt) or datetime(1970, 1, 1, tzinfo=timezone.utc)) + timedelta(hours=1) for b in bars]
    last_close = closes[-1]

    def idx_of(t: datetime | None) -> float | None:
        if t is None:
            return float(len(bars) - 1)
        if t >= last_close:
            # Stage112 (F112-1): вперёд считаем торговые часы, выходные не занимают места на оси.
            return len(bars) - 1 + _trading_hours(last_close, t)
        for i in range(len(closes) - 1, -1, -1):
            if closes[i] <= t:
                return float(i)
        return None

    # Пути Эхо в координатах (индекс, цена).
    echo_paths = {}
    need_future = 0.0
    for tf in TF_ORDER:
        row = rows.get(tf)
        if not row or len(row.get("path") or []) < 2:
            continue
        anchor_t = _utc(row["anchor_close_utc"]) if row.get("anchor_close_utc") else None
        start = idx_of(anchor_t)
        if start is None:
            continue
        step_h = float(row.get("bar_hours") or 1)
        if anchor_t is not None and getattr(cfg, "STAGE112_CHART_TRADING_TIME", True):
            # Stage112 (F112-1): цель D1/H4 = закрытие через h свечей ТОРГОВОГО времени.
            # Раньше брали индекс + h·24 «свечей H1», а в окне с выходными это ~47 ч мимо.
            pts = [(idx_of(_target_time(row, anchor_t, h)), p) for h, p in row["path"]]
            if any(i is None for i, _ in pts):
                continue
        else:
            pts = [(start + h * step_h, p) for h, p in row["path"]]
        echo_paths[tf] = pts
        need_future = max(need_future, pts[-1][0] - (len(bars) - 1))

    session_future = max(8, min(14, int(echo.get("session_hours") or 8)))
    zz_high_guess = int(zz.get("duration_high") or 0)
    zz_future = max(session_future, min(18, zz_high_guess + 4)) if zz_high_guess else session_future
    raw_swings, zz_proj, zz_low, zz_high = _zz_projection(zz, full_h1, current, av, zz_future)
    future = max(session_future, int(round(need_future)) + 1, (zz_proj[-1][0] + 1) if zz_proj else 0)
    future = min(int(getattr(cfg, "STAGE111_CHART_MAX_FUTURE_H1", 30)), future)
    total = len(bars) + future

    # Pivot: сторона/пройдена — как в подписи (Stage67/Stage109).
    pivot_directed = pivot.get("side") in ("LONG", "SHORT")
    pivot_passed = bool(pivot and not pivot_directed and pivot.get("zone_passed"))
    if pivot and not pivot_directed and not pivot_passed:
        pivot = {}
    tside = spr._trend_side(trend_info)
    pivot_against = bool(pivot_directed and tside and tside != pivot.get("side")
                         and getattr(cfg, "STAGE109_PIVOT_PULLBACK_TEXT", True))
    pivot_in_zone = False
    if pivot_directed:
        lo_z, hi_z = sorted((float(pivot.get("zone_low") or 0), float(pivot.get("zone_high") or 0)))
        pivot_in_zone = lo_z > 0 and lo_z <= current <= hi_z

    # Ценовая шкала.
    prices = [v for b in bars for v in (b.low, b.high)]
    for tf, pts in echo_paths.items():
        prices += [p for _, p in pts]
        row = rows[tf]
        prices += [v for v in (row.get("end_q25"), row.get("end_q75")) if v is not None]
    prices += [p for _, p in zz_proj]
    shown_levels = (list(levels_brief.get("supports") or [])[:2] + list(levels_brief.get("resistances") or [])[:2]
                    + list(levels_brief.get("current_zones") or [])[:1])
    for r in shown_levels:
        try:
            prices += [float(r["low"]), float(r["high"])]
        except (KeyError, TypeError, ValueError):
            pass
    if pivot:
        prices += [float(pivot.get("zone_low", current)), float(pivot.get("zone_high", current))]
        if pivot_directed:
            mid = (float(pivot["zone_low"]) + float(pivot["zone_high"])) / 2
            prices.append(mid - (1 if pivot["side"] == "LONG" else -1) * av * .9)
    if qm_info:
        prices += [float(qm_info["zone_low"]), float(qm_info["zone_high"])]
    atr_rows = []
    if atr_info:
        span = max(prices) - min(prices)
        for key, tag in (("upper", "ATR↑"), ("lower", "ATR↓")):
            value = float(atr_info[key])
            near = (min(prices) - span * .35) <= value <= (max(prices) + span * .35)
            atr_rows.append((tag, value, near))
            if near:
                prices.append(value)
    lo, hi = min(prices), max(prices)
    pad = max((hi - lo) * .07, av * .25)
    lo, hi = lo - pad, hi + pad

    # ── холст ──
    W = 1080
    im = Image.new("RGB", (W, 3000), BG)
    d = ImageDraw.Draw(im, "RGBA")
    y = 40
    d.text((60, y), f"{symbol} · сессия", fill=INK, font=_font(58, True)); y += 72
    period = str(bundle.get("period") or "").replace("СЕССИЯ", "").replace("  ", " ").strip()
    for line in _wrap(d, period.lower().capitalize() if period else "Эхо · Next Pivot · ZigZag", _font(34, True), W - 120):
        d.text((60, y), line, fill=RED, font=_font(34, True)); y += 44
    y += 8
    # Плашки: тренд · KILLER · ATR.
    x = 60
    if trend_info:
        word = spr._trend_word(trend_info.get("state") or "")
        col = GREEN_T if any(s in word for s in ("ЛОНГ", "ВВЕРХ")) else RED_T if any(s in word for s in ("ШОРТ", "ВНИЗ")) else AMBER_T
        _, w = _pill(d, x, y, f"ТРЕНД {word}", col, 24); x += w + 12
    if killer_info:
        kl, ks = int(killer_info.get("long_n", 0)), int(killer_info.get("short_n", 0))
        lead = killer_info.get("lead")
        col = GREEN_T if lead == "LONG" else RED_T if lead == "SHORT" else GREY
        _, w = _pill(d, x, y, f"KILLER Л{kl} / Ш{ks}", col, 24); x += w + 12
    if atr_info:
        used = float(atr_info.get("used_pct") or 0)
        _, w = _pill(d, x, y, f"ATR D1 {used:.0f}%" + (" · исчерпан" if atr_info.get("exhausted") else ""), ORANGE, 24)
    y += 56

    # Сводка: строки подписи без эмодзи, тот же текст, что под фото.
    caption = str(bundle.get("caption") or "")
    summary: list[tuple[str, str]] = []
    echo_line = echo_summary(rows)
    side_set = {r["side"] for r in rows.values() if r and not r.get("weak")}
    summary.append((echo_line, GREEN_T if side_set == {"LONG"} else RED_T if side_set == {"SHORT"} else AMBER_T if side_set else GREY))
    for prefix in ("Next Pivot:", "Adaptive ZigZag:"):
        line = next((l for l in caption.splitlines() if l.startswith(prefix)), "")
        if line:
            summary.append(_clean(line.replace("Adaptive ZigZag:", "ZigZag H1:")))
    for text in (bundle.get("trend_text"), bundle.get("killer_text")):
        if text:
            summary.append((str(text), INK))
    for text, col in summary:
        f = _font(27, True)
        first = True
        for line in _wrap(d, text, f, W - 150):
            if first:
                d.ellipse((64, y + 9, 80, y + 25), fill=col)
                first = False
            d.text((96, y), line, fill=INK if col == INK else col, font=f); y += 37
        y += 4
    y += 12

    # ── панель графика ──
    px0, px1 = 40, W - 40
    py0 = y
    left, right = px0 + 20, px1 - 118
    top, bottom = py0 + 62, py0 + 880
    py1 = bottom + 64
    d.rounded_rectangle((px0, py0, px1, py1), radius=18, fill=WHITE, outline=LGREY, width=2)

    def x_at(i):
        return left + i / max(1, total - 1) * (right - left)

    def y_at(v):
        return bottom - (v - lo) / max(1e-12, hi - lo) * (bottom - top)

    boundary = x_at(len(bars) - 1)
    d.rectangle((boundary, top, right, bottom), fill=FUTURE_BG)
    d.text((right - d.textlength("ПРОГНОЗ", font=_font(20, True)) - 8, top + 6), "ПРОГНОЗ", fill="#9a9a9a", font=_font(20, True))
    small = _font(19)
    for r in range(7):
        yy = top + r * (bottom - top) / 6
        d.line((left, yy, right, yy), fill="#ececea", width=1)
        d.text((right + 10, yy - 11), _price(symbol, hi - r * (hi - lo) / 6), fill=GREY, font=small)

    # Легенда вверху панели.
    lx, ly = left, py0 + 16
    polish = getattr(cfg, "STAGE114_WHITE_POLISH", True)

    def _legend_col(tf):
        # Stage114 (F114-5): легенда всегда рисовала Эхо зелёным, даже когда все три
        # линии на графике красные/серые. Теперь — цвет той линии, что нарисована.
        row = rows.get(tf)
        if not polish:
            return ECHO_COLORS["LONG"][tf]
        return _echo_color(row) if row and tf in echo_paths else ECHO_COLORS["WEAK"][tf]

    legend = [("Эхо D1", _legend_col("D1"), "echo"), ("Эхо H4", _legend_col("H4"), "echo"),
              ("Эхо H1", _legend_col("H1"), "echo"), ("ZigZag", NAVY, "line"),
              ("Pivot", BLUE, "box"), ("ATR", ORANGE, "dash")]
    if getattr(cfg, "STAGE117_SESSION_LEGEND_PRESENT_ONLY", True):
        # Stage117: в легенде только то, что реально нарисовано на этой картинке.
        legend = [it for it in legend
                  if not ((it[0] == "Pivot" and not pivot) or (it[0] == "ATR" and not atr_rows))]
        if qm_info:
            legend.append(("Квазимодо", VIOLET, "box"))
    for name, col, kind in legend:
        if kind == "box":
            d.rectangle((lx, ly + 6, lx + 26, ly + 22), fill=col + "40", outline=col, width=2)
        elif kind in ("dash", "echo"):
            _dash_line(d, (lx, ly + 14), (lx + 30, ly + 14), col, 4 if kind == "echo" else 3, 8, 5)
        else:
            d.line((lx, ly + 14, lx + 30, ly + 14), fill=col, width=4)
        d.text((lx + 36, ly + 2), name, fill=INK, font=_font(19, True))
        lx += 36 + d.textlength(name, font=_font(19, True)) + 24

    left_tags: list[tuple[float, float]] = []
    right_tags: list[tuple[float, float]] = []
    late: list[tuple] = []   # подписи рисуются последними, поверх всех линий

    def pill_later(*args, **kw):
        late.append((args, kw))

    # Уровни S/R/Z.
    specs = ([(r, GREEN_T) for r in (levels_brief.get("supports") or [])[:2]]
             + [(r, RED_T) for r in (levels_brief.get("resistances") or [])[:2]]
             + [(r, AMBER_T) for r in (levels_brief.get("current_zones") or [])[:1]])
    if getattr(cfg, "STAGE28E_ADJACENT_ZONES_DISPLAY_ONLY", True):
        groups = [g for g in (levels_brief.get("visual_zone_groups") or [])
                  if isinstance(g, dict) and g.get("display_only") and len(g.get("members") or []) >= 2]
        if groups:
            members = {m for g in groups for m in g["members"]}
            specs = [(r, c) for r, c in specs if r.get("label") not in members]
            for g in groups:
                specs.append((g, AMBER_T if g.get("kind") == "current" else GREEN_T if g.get("kind") == "support" else RED_T))
    for row, col in specs:
        try:
            low, high = float(row["low"]), float(row["high"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 < low <= high):
            continue
        y1, y2 = y_at(high), y_at(low)
        d.rectangle((left, y1, right, y2), fill=col + "1c")
        d.line((left, y1, right, y1), fill=col + "88", width=1)
        d.line((left, y2, right, y2), fill=col + "88", width=1)
        price = float(row.get("price", (low + high) / 2))
        label = f"{row.get('label', 'Z')} {_price(symbol, price)}" + (" !" if row.get("status") == "ОСЛАБЛЕНА" else "")
        ty = _place(left_tags, y_at(price) - 15, 30, top + 2, bottom - 2)
        pill_later(left + 6, ty, label, col, 18)

    def hdash(yv, col, width=2, dash=14, gap=9):
        _dash_line(d, (left, yv), (right, yv), col, width, dash, gap)

    # Quasimodo.
    if qm_info:
        start_i = 0
        for i, b in enumerate(bars):
            if str(b.dt) >= str(qm_info.get("created_dt") or ""):
                start_i = i
                break
        qx = x_at(start_i)
        qy1, qy2 = y_at(float(qm_info["zone_high"])), y_at(float(qm_info["zone_low"]))
        d.rectangle((qx, qy1, right, qy2), fill=VIOLET + "22", outline=VIOLET, width=2)
        _dash_line(d, (qx, y_at(float(qm_info["qml"]))), (right, y_at(float(qm_info["qml"]))), VIOLET, 1, 6, 6)
        pill_later(qx + 6, max(top + 2, qy1 - 34), f"Квазимодо {_ru(qm_info['side'])} {_price(symbol, float(qm_info['qml']))}", VIOLET, 18)

    # ATR.
    for tag, value, near in atr_rows:
        if near:
            yv = y_at(value)
            hdash(yv, ORANGE + "dd", 2)
            ty = _place(right_tags, yv - 15, 30, top + 30, bottom - 2)
            pill_later(right - 4, ty, f"{tag} {_price(symbol, value)}", ORANGE, 18, anchor_right=True)
        else:
            yv = top + 34 if tag == "ATR↑" else bottom - 30
            d.text((left + 8, yv), f"{tag} {_price(symbol, value)} · за краем графика", fill=ORANGE, font=_font(18, True))

    # Свечи: рост — пустые, падение — закрашенные (цвета оставлены линиям анализа).
    cw = max(4, int((right - left) / total * .6))
    for i, b in enumerate(bars):
        xc = x_at(i)
        d.line((xc, y_at(b.high), xc, y_at(b.low)), fill="#3a3a3a", width=2)
        y1, y2 = sorted((y_at(b.open), y_at(b.close)))
        y2 = max(y2, y1 + 2)
        if b.close >= b.open:
            d.rectangle((xc - cw / 2, y1, xc + cw / 2, y2), fill=WHITE, outline="#3a3a3a", width=2)
        else:
            d.rectangle((xc - cw / 2, y1, xc + cw / 2, y2), fill="#3a3a3a")

    # Линия тренда H1 (как на прежней картинке).
    zdir = int((zz.get("zigzag_directions") or {}).get("H1", 0) or 0)
    swings = [(int(p["index"]) - offset, float(p["price"]), p["kind"]) for p in raw_swings]
    if getattr(cfg, "STAGE90_CHART_TREND", True) and zdir:
        kind = "low" if zdir > 0 else "high"
        same = [s for s in swings if s[2] == kind]
        if len(same) >= 2:
            a, b = same[-2], same[-1]
            if b[0] > a[0] and ((zdir > 0 and b[1] > a[1]) or (zdir < 0 and b[1] < a[1])):
                slope = (b[1] - a[1]) / (b[0] - a[0])
                s_i, e_i = max(0, a[0]), min(total - 1, len(bars) + 2)
                p1 = (x_at(s_i), y_at(a[1] + slope * (s_i - a[0])))
                p2 = (x_at(e_i), y_at(a[1] + slope * (e_i - a[0])))
                d.line((p1, p2), fill=TEAL, width=3)
                tx = p1[0] + .2 * (p2[0] - p1[0]); tyv = p1[1] + .2 * (p2[1] - p1[1])
                pill_later(max(left + 150, min(right - 230, tx)), max(top + 34, min(bottom - 34, tyv + (12 if zdir > 0 else -40))),
                           "линия тренда H1 " + ("↑" if zdir > 0 else "↓"), TEAL, 17)

    # ZigZag: подтверждённая структура.
    import zigzag_scanner as zs
    zpts = [(x_at(i), y_at(p), k, p) for i, p, k in swings if i >= 0]
    if len(zpts) >= 2:
        d.line([(xx, yy) for xx, yy, _, _ in zpts], fill=NAVY, width=4)
    ph = pl = None
    for xx, yy, k, p in zpts:
        if k == "high":
            lab = zs.swing_label("high", p, ph); ph = p
        else:
            lab = zs.swing_label("low", p, pl); pl = p
        d.ellipse((xx - 6, yy - 6, xx + 6, yy + 6), fill=NAVY)
        f = _font(19, True)
        tw = d.textlength(lab, font=f)
        d.text((xx - tw / 2, yy - 30 if k == "high" else yy + 9), lab, fill=NAVY, font=f)
    if zpts:
        _dash_line(d, zpts[-1][:2], (boundary, y_at(current)), "#8a94a8", 2, 6, 6)
    if len(zz_proj) >= 3:
        zp = [(x_at(len(bars) - 1 + h), y_at(v)) for h, v in zz_proj]
        _dash_line(d, zp[0], zp[1], NAVY, 3, 6, 7)
        _dash_line(d, zp[1], zp[2], NAVY, 3, 6, 7)
        cx, cy = zp[1]
        d.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), outline=NAVY, width=3, fill=WHITE)
        if zz_low and zz_high:
            win = str(zz_low) if zz_low == zz_high else f"{zz_low}–{zz_high}"
            lab = f"угол ZigZag ≈ {win} H1"
            tw = d.textlength(lab, font=_font(17, True)) + 18
            want = cy - 40 if zz_proj[1][1] >= current else cy + 12
            ty = _place(right_tags, want, 30, top + 30, bottom - 2)
            pill_later(min(right - tw - 4, max(boundary + 6, cx - tw / 2)), ty, lab, NAVY, 17)

    # Next Pivot.
    if pivot_passed:
        zl, zh = float(pivot["zone_low"]), float(pivot["zone_high"])
        zx1, zx2 = x_at(len(bars)), x_at(len(bars) - 1 + min(future, 4))
        d.rectangle((zx1, y_at(zh), zx2, y_at(zl)), fill="#9a9a9a33", outline="#9a9a9a", width=2)
        ty = _place(right_tags, y_at(zh) - 36, 30, top + 30, bottom - 2)
        pill_later(max(left + 4, min(right - 230, zx1)), ty, "Pivot-зона пройдена", GREY, 19)
    elif pivot_directed:
        zl, zh = float(pivot["zone_low"]), float(pivot["zone_high"])
        mid = (zl + zh) / 2
        lb = max(1, int(pivot.get("bars_low") or 1))
        hb = min(future, max(lb, int(pivot.get("bars_high") or lb + 2)))
        zx1 = x_at(len(bars) - 1 + min(future, lb))
        zx2 = x_at(len(bars) - 1 + max(min(future, hb), min(future, lb) + 1))
        d.rectangle((zx1, y_at(zh), zx2, y_at(zl)), fill=BLUE + "33", outline=BLUE, width=3)
        kind = "ВЕРШИНА" if pivot.get("kind") == "high" else "ОСНОВАНИЕ"
        if not pivot_in_zone:
            start = (boundary, y_at(current)); target = ((zx1 + zx2) / 2, y_at(mid))
            d.line((start, target), fill=BLUE, width=4)
            _arrowhead(d, start, target, BLUE, 16)
        sign = 1 if pivot["side"] == "LONG" else -1
        end = (x_at(min(total - 1, len(bars) - 1 + hb + 3)), y_at(mid - sign * av * .9))
        _dash_line(d, ((zx1 + zx2) / 2, y_at(mid)), end, BLUE, 3, 9, 6)
        _arrowhead(d, ((zx1 + zx2) / 2, y_at(mid)), end, BLUE, 14)
        lab = (f"Pivot {kind.lower()} · " + ("цена уже в зоне" if pivot_in_zone else
                                              "откат к зоне, не вход" if pivot_against else "цель движения"))
        tw = d.textlength(lab, font=_font(19, True)) + 18
        want = y_at(zh) - 36 if pivot.get("kind") == "high" else y_at(zl) + 6
        ty = _place(right_tags, want, 30, top + 30, bottom - 2)
        pill_later(max(left + 4, min(right - tw - 4, zx1)), ty, lab, BLUE, 19)

    # Эхо D1 / H4 / H1.
    for tf in TF_ORDER:
        pts = echo_paths.get(tf)
        if not pts:
            continue
        row = rows[tf]
        col = _echo_color(row)
        width, dash, gap = ECHO_STYLE[tf]
        max_i = total - 1
        xy = []
        for (i1, p1), (i2, p2) in zip(pts, pts[1:]):
            if i1 > max_i:
                break
            if i2 > max_i:  # обрезка у края графика
                t = (max_i - i1) / (i2 - i1)
                i2, p2 = max_i, p1 + (p2 - p1) * t
            a, b = (x_at(i1), y_at(p1)), (x_at(i2), y_at(p2))
            _dash_line(d, a, b, col, width, dash, gap)
            xy.append(b)
        sx, sy = x_at(pts[0][0]), y_at(pts[0][1])
        d.ellipse((sx - 7, sy - 7, sx + 7, sy + 7), fill=WHITE, outline=col, width=3)
        if not xy:
            continue
        ex, ey = xy[-1]
        q25, q75 = row.get("end_q25"), row.get("end_q75")
        if q25 is not None and q75 is not None and pts[-1][0] <= max_i:
            ya, yb = y_at(float(q25)), y_at(float(q75))
            d.line((ex, ya, ex, yb), fill=col + "aa", width=3)
            d.line((ex - 8, ya, ex + 8, ya), fill=col + "aa", width=3)
            d.line((ex - 8, yb, ex + 8, yb), fill=col + "aa", width=3)
        d.ellipse((ex - 7, ey - 7, ex + 7, ey + 7), fill=col)
        if row.get("weak") and row.get("weak_reason") == "few":
            lab = f"Эхо {tf} {_arrow(row['side'])} {row.get('pct', 0)}% мало случаев · {_price(symbol, pts[-1][1])}"
        else:
            word = "без перевеса" if row.get("weak") else _arrow(row["side"])
            lab = f"Эхо {tf} {word} {row.get('pct', 0)}% · {_price(symbol, pts[-1][1])}"
        if pts[-1][0] > max_i:
            lab += " (за краем)"
        f = _font(19, True)
        tw = d.textlength(lab, font=f) + 18
        tx = ex + 12 if ex + 12 + tw <= right else ex - 12 - tw
        tx = max(left + 4, min(right - tw - 4, tx))
        want_y = ey - 15
        if polish and tx < ex:
            # Stage114 (F114-6): у правого края подпись вставала слева от конца линии
            # на той же высоте и закрывала саму линию Эхо (почти горизонтальная D1/H4
            # пропадала под своей плашкой). Теперь плашка над концом, если линия
            # пришла снизу, и под ним, если сверху.
            prev_y = y_at(pts[-2][1]) if len(pts) >= 2 else ey
            want_y = ey - 30 - 12 if prev_y >= ey else ey + 12
            tx = max(left + 4, min(right - tw - 4, ex - tw + 10))
        ty = _place(right_tags, want_y, 30, top + 30, bottom - 2)
        if abs(ty - want_y) > 2:
            d.line((ex, ey, tx + (0 if tx > ex else tw), ty + 15), fill=col + "99", width=1)
        pill_later(tx, ty, lab, col, 19)

    # «Сейчас» и время.
    _dash_line(d, (boundary, top), (boundary, bottom), "#555555", 2, 8, 6)
    for args, kw in late:
        _pill(d, *args, **kw)
    _pill(d, boundary - 6, bottom - 36, "СЕЙЧАС", "#555555", 18, anchor_right=True)
    tz = _local_tz()
    step = 6
    last_open = last_close - timedelta(hours=1)
    ticks = []
    for i in range(0, total, step):
        if i < len(bars):
            t = _utc(bars[i].dt) or (closes[i] - timedelta(hours=1))
        elif getattr(cfg, "STAGE112_CHART_TRADING_TIME", True):
            # Stage112 (F112-1): будущие подписи — от последней свечи, через выходные.
            t = _add_trading_hours(last_open, i - (len(bars) - 1))
        else:
            t = closes[0] + timedelta(hours=i) - timedelta(hours=1)
        loc = t.astimezone(tz)
        lab = loc.strftime("%H:%M")
        if loc.hour < step or (i == 0 and polish):  # Stage114: первая метка — с днём
            lab = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"][loc.weekday()] + " " + lab
        ticks.append((x_at(i), lab))
    f = _font(17)
    spans = []
    for xx, lab in ticks:
        lx_t = xx - d.textlength(lab, font=f) / 2
        if polish:
            lx_t = max(px0 + 6, lx_t)  # первая метка не вылезает за левый край панели
        spans.append((lx_t, lx_t + d.textlength(lab, font=f)))
    if polish and len(spans) >= 2 and spans[0][1] + 8 > spans[1][0]:
        # Stage114: «СР 21:00» налезал на «ЧТ 03:00» — первая метка уступает (у второй свой день).
        ticks[0] = (ticks[0][0], "")
    for (xx, lab), (lx_t, _) in zip(ticks, spans):
        d.line((xx, bottom, xx, bottom + 6), fill=GREY, width=2)
        if lab:
            d.text((lx_t, bottom + 10), lab, fill=GREY, font=f)
    d.text((left, bottom + 36), "время Амстердам · свеча = 1 час (H1)", fill="#9a9a9a", font=_font(17))

    # ── цифры под графиком ──
    y = py1 + 26
    data: list[tuple[str, str]] = []
    for tf in TF_ORDER:
        row = rows.get(tf)
        if not row:
            continue
        val = _price(symbol, row["end_price"])
        if row.get("end_q25") is not None and row.get("end_q75") is not None:
            a, b = sorted((float(row["end_q25"]), float(row["end_q75"])))
            val += f" ({_price(symbol, a)}–{_price(symbol, b)})"
        hours = float(row.get("horizon_bars") or 0) * float(row.get("bar_hours") or 1)
        if getattr(cfg, "STAGE112_CHART_TRADING_TIME", True):
            # Stage112 (F112-2): «через 24 ч» читалось как «от сейчас», а считается от закрытия
            # D1/H4. Пишем время цели по Амстердаму.
            anchor_t = _utc(row["anchor_close_utc"]) if row.get("anchor_close_utc") else last_close
            loc = _target_time(row, anchor_t, float(row.get("horizon_bars") or 0)).astimezone(_local_tz())
            when = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"][loc.weekday()] + loc.strftime(" %H:%M")
            data.append((f"Эхо {tf} к {when}", val))
        else:
            data.append((f"Эхо {tf} через {int(round(hours))} ч", val))
    if pivot_directed or pivot_passed:
        data.append(("Pivot-зона", f"{_price(symbol, float(pivot['zone_low']))}–{_price(symbol, float(pivot['zone_high']))}"))
    if zz_low and zz_high:
        data.append(("Угол ZigZag", f"≈ {zz_low if zz_low == zz_high else f'{zz_low}–{zz_high}'} H1"))
    if atr_info:
        data.append(("ATR D1", f"{atr_info['atr_pips']:.0f} п. · пройдено {float(atr_info.get('used_pct') or 0):.0f}%"))
    sup = (levels_brief.get("supports") or [])[:1]
    res = (levels_brief.get("resistances") or [])[:1]
    if sup:
        data.append(("Поддержка", f"{sup[0].get('label', 'S1')} {_price(symbol, float(sup[0].get('price', sup[0].get('low', 0))))}"))
    if res:
        data.append(("Сопротивление", f"{res[0].get('label', 'R1')} {_price(symbol, float(res[0].get('price', res[0].get('low', 0))))}"))
    if qm_info:
        data.append(("Квазимодо", f"{_price(symbol, float(qm_info['zone_low']))}–{_price(symbol, float(qm_info['zone_high']))}"))
    f_k, f_v = _font(25), _font(25, True)
    for k, v in data:
        d.text((60, y), k + ":", fill=GREY, font=f_k)
        kx = 60 + max(300, d.textlength(k + ": ", font=f_k))
        for line in _wrap(d, v, f_v, W - kx - 60):
            d.text((kx, y), line, fill=INK, font=f_v); y += 34
        y += 4

    # ── «КАК ЧИТАТЬ» ──
    tips = reading_tips(bundle, rows, pivot_against=pivot_against, pivot_in_zone=pivot_in_zone,
                        pivot_passed=pivot_passed, pivot_directed=pivot_directed)
    y += 14
    f = _font(25)
    wrapped = [_wrap(d, t, f, W - 180) for t in tips]
    height = 80 + sum(34 * len(w) + 10 for w in wrapped) + 14
    d.rounded_rectangle((40, y, W - 40, y + height), radius=18, fill=WHITE, outline=LGREY, width=2)
    d.rectangle((40, y + 18, 48, y + 62), fill=RED)
    d.text((70, y + 20), "КАК ЧИТАТЬ", fill=INK, font=_font(30, True))
    yy = y + 76
    for lines in wrapped:
        d.ellipse((74, yy + 11, 86, yy + 23), fill=RED)
        for line in lines:
            d.text((104, yy), line, fill="#222222", font=f); yy += 34
        yy += 10
    bottom_y = y + height
    h1_close = str(levels_brief.get("as_of_h1") or bars[-1].dt)
    try:
        import levels
        closed_txt = levels.candle_close_time(h1_close, "H1")
    except Exception:
        closed_txt = h1_close
    note = f"Закрытие H1: {closed_txt} · только закрытые свечи · не торговый сигнал"
    d.text((60, bottom_y + 22), note, fill="#9a9a9a", font=_font(18))
    out = io.BytesIO()
    out.name = f"echo_pivot_zigzag_{symbol.replace('/', '')}.png"
    im.crop((0, 0, W, min(im.height, bottom_y + 64))).save(out, "PNG")
    out.seek(0)
    return out


def reading_tips(bundle: dict, rows: dict, *, pivot_against=False, pivot_in_zone=False,
                 pivot_passed=False, pivot_directed=False) -> list[str]:
    tips = ["Эхо — путь цены в похожих прошлых ситуациях. Тёмная линия — D1, средняя — H4, "
            "светлая — H1. Зелёная — вверх, красная — вниз, серая — перевеса нет. Кружок — откуда считали, "
            "усы на конце — где оказалась половина похожих случаев. «Мало случаев» — похожих эпизодов "
            "слишком мало, процент ненадёжен."]
    strong = {tf: r["side"] for tf, r in rows.items() if r and not r.get("weak")}
    senior = strong.get("D1") or strong.get("H4")
    if senior and strong.get("H1") and strong["H1"] != senior:
        tips.append(f"Старший ТФ смотрит {'вверх' if senior == 'LONG' else 'вниз'}, H1 — "
                    f"{'вверх' if strong['H1'] == 'LONG' else 'вниз'}: скорее откат внутри старшего движения, "
                    "фон задаёт старший ТФ.")
    elif len(set(strong.values())) == 1 and len(strong) >= 2:
        tips.append(f"Эхо {', '.join(tf for tf in TF_ORDER if tf in strong)} смотрят в одну сторону — "
                    f"{'вверх' if senior == 'LONG' or (not senior and strong.get('H1') == 'LONG') else 'вниз'}.")
    if pivot_passed:
        tips.append("Серая зона — расчётный Pivot уже пройден, направления от него нет.")
    elif pivot_in_zone:
        tips.append("Цена уже внутри синей зоны Pivot: движение к ней сделано, ждём реакцию на M15/H1.")
    elif pivot_against:
        tips.append("Синяя зона — Next Pivot против тренда: это возможный откат к зоне, не вход.")
    elif pivot_directed:
        tips.append("Синяя зона — где вероятен следующий разворот H1 (Next Pivot). Стрелка — путь к ней, "
                    "пунктир после неё — возможная реакция.")
    tips.append("Тёмно-синяя ломаная — подтверждённые вершины и основания ZigZag H1; пунктир после «СЕЙЧАС» — "
                "схема следующего угла, не прогноз цены.")
    lb = bundle.get("levels_brief") or {}
    if not lb.get("lifecycle_synced"):
        tips.append("Статус зон S/R не проверен: журнал Levels не сверен с этой H1.")
    if not str(bundle.get("h1_closed_at") or "").strip():
        tips.append("Срез H1 не подтверждён по всем 7 парам — картина может отставать.")
    return tips[:6]
