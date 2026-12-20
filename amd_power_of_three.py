"""AMD / Power of Three: накопление -> манипуляция -> направленный выход."""
from __future__ import annotations
from score_wording_28d import score_line
from chart_snapshot import freeze_by_tf

import json
import hashlib
import io
import logging
import os
from pathlib import Path

import config as cfg
import stage27a_event_integrity as stage27a
import module_evidence_bus
import ohlc_movement
import choch
import mss
from analysis import Candle, analyze_tf, atr, closed_candles, split_pair

log = logging.getLogger("fxbot.amd")
TF_MINUTES = {"H4": 240, "H1": 60, "M15": 15}
_PENDING_CARDS: dict[str, tuple[dict, dict]] = {}


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "amd_power_of_three_state.json"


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


def _bias(tf: str, bars: list[Candle]) -> int:
    view = analyze_tf(tf, tf, bars) if len(bars) >= 20 else None
    return view.bias if view else 0


def _strength(symbol: str, side: str, strength: dict[str, float]) -> tuple[bool, float]:
    base, quote = split_pair(symbol)
    gap = strength.get(base, 0.0) - strength.get(quote, 0.0)
    need = float(getattr(cfg, "AMD_MIN_STRENGTH_GAP", .06))
    return (gap >= need if side == "LONG" else gap <= -need), gap


def _range_stats(box: list[Candle], av: float) -> tuple[bool, float, float, int, int, float]:
    low, high = min(c.low for c in box), max(c.high for c in box)
    width = high - low
    path = sum(abs(box[i].close - box[i-1].close) for i in range(1, len(box)))
    efficiency = abs(box[-1].close - box[0].close) / max(path, 1e-12)
    edge = width * .18
    touches_low = len({c.dt for c in box if c.low <= low + edge})
    touches_high = len({c.dt for c in box if c.high >= high - edge})
    valid = (
        width > av
        and width <= av * float(getattr(cfg, "AMD_MAX_RANGE_ATR", 5.5))
        and efficiency <= float(getattr(cfg, "AMD_MAX_RANGE_EFFICIENCY", .35))
        and min(touches_low, touches_high) >= int(getattr(cfg, "AMD_MIN_EDGE_TOUCHES", 2))
    )
    return valid, low, high, touches_low, touches_high, efficiency


def _bar_open(bar):
    from datetime import datetime, timezone
    try:
        d = datetime.fromisoformat(str(bar.dt).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo is not None else d


def _structure_in_window(by_tf: dict, start, end, wanted: int):
    """Stage61: CHoCH/MSS that happened between the manipulation and the exit close.

    The model reads «sweep → return → structure → exit».  Before, only the
    LAST bar of H1/M15/M5 at the moment of the scan was asked: after Stage53
    (MSS/CHoCH only on the first close) a shift printed one M15/M5 earlier was
    already None, and the answer depended on which minute the scan ran.  Each
    closed bar of the window is now replayed through the same engines.
    Returns (aligned list, opposed_after_last_aligned).
    """
    from datetime import timedelta
    events = []
    engines = []
    if getattr(cfg, "MSS_ENABLED", True):
        engines.append(("MSS", mss._confirmed_mss, tuple(getattr(cfg, "MSS_TIMEFRAMES", ("H1", "M15", "M5")))))
    if getattr(cfg, "CHOCH_ENABLED", True):
        engines.append(("CHoCH", choch._confirmed_choch, tuple(getattr(cfg, "CHOCH_TIMEFRAMES", ("H1", "M15", "M5")))))
    for tf in ("H1", "M15", "M5"):
        mins = {"H1": 60, "M15": 15, "M5": 5}[tf]
        if not any(tf in tfs for _, _, tfs in engines):
            continue
        bars = closed_candles((by_tf or {}).get(tf) or [], mins)
        for k in range(len(bars)):
            opened = _bar_open(bars[k])
            if opened is None or opened < start:
                continue
            if opened + timedelta(minutes=mins) > end:
                break
            sub = {tf: bars[:k + 1]}
            for name, engine, tfs in engines:
                if tf not in tfs:
                    continue
                try:
                    ctx = engine(sub, tf, wanted)
                except Exception:
                    ctx = None
                if ctx is not None and ctx.alignment != 0:
                    events.append((opened + timedelta(minutes=mins), ctx.alignment, name, tf, ctx.level))
    events.sort(key=lambda x: x[0])
    aligned = [(n, tf, lvl) for _, a, n, tf, lvl in events if a > 0]
    last_aligned = max((t for t, a, *_ in events if a > 0), default=None)
    opposed = any(a < 0 and (last_aligned is None or t > last_aligned) for t, a, *_ in events)
    return aligned, opposed


def detect_amd(
    symbol: str,
    h1: list[Candle],
    h4: list[Candle],
    m15: list[Candle],
    strength: dict[str, float],
    by_tf: dict | None = None,
) -> dict | None:
    range_n = int(getattr(cfg, "AMD_RANGE_BARS", 20))
    max_age = int(getattr(cfg, "AMD_MAX_MANIPULATION_AGE_BARS", 6))
    if len(h1) < range_n + max_age + 2 or min(len(h4), len(m15)) < 20:
        return None
    av = atr(h1, 14)
    if av <= 0:
        return None
    sweep_buffer = av * float(getattr(cfg, "AMD_MIN_SWEEP_ATR", .08))
    break_buffer = av * float(getattr(cfg, "AMD_BREAK_BUFFER_ATR", .08))
    h1_body_need = av * float(getattr(cfg, "AMD_BREAK_BODY_ATR", .50))
    max_entry_age = int(getattr(cfg, "AMD_MAX_ENTRY_AGE_H1", 2))
    max_extension = float(getattr(cfg, "AMD_MAX_ENTRY_EXTENSION_ATR", 1.20))
    max_sweep = av * float(getattr(cfg, "AMD_MAX_SWEEP_ATR", 1.50))
    min_reclaim_depth = float(getattr(cfg, "AMD_MIN_RECLAIM_DEPTH", .08))
    min_body_ratio = float(getattr(cfg, "AMD_MIN_DISPLACEMENT_BODY_RATIO", .60))

    candidates = []
    first_j = max(range_n, len(h1) - 1 - max_age)
    for j in range(first_j, len(h1)):
        box = h1[j-range_n:j]
        valid, low, high, touches_low, touches_high, efficiency = _range_stats(box, av)
        if not valid:
            continue
        manipulation = h1[j]
        range_width = max(high - low, 1e-12)
        low_penetration = low - manipulation.low
        high_penetration = manipulation.high - high
        swept_low = (
            low_penetration >= sweep_buffer and low_penetration <= max_sweep
            and manipulation.close >= low + range_width * min_reclaim_depth
        )
        swept_high = (
            high_penetration >= sweep_buffer and high_penetration <= max_sweep
            and manipulation.close <= high - range_width * min_reclaim_depth
        )
        if swept_low == swept_high:
            continue
        side = "LONG" if swept_low else "SHORT"
        wanted = 1 if side == "LONG" else -1

        broken = high if side == "LONG" else low
        sweep_price = manipulation.low if side == "LONG" else manipulation.high

        # Основная AMD/PO3-карточка подтверждается только закрытой H1.
        # M15/M5 остаются подтверждающим контекстом и не запускают сигнал сами.
        current_h1 = h1[-1]
        h1_is_after = j < len(h1) - 1
        body = abs(current_h1.close - current_h1.open)
        candle_range = max(current_h1.high - current_h1.low, 1e-12)
        body_ratio = body / candle_range
        if side == "LONG":
            h1_exit = (h1_is_after and current_h1.close > high + break_buffer
                       and current_h1.close > current_h1.open
                       and body >= h1_body_need and body_ratio >= min_body_ratio)
        else:
            h1_exit = (h1_is_after and current_h1.close < low - break_buffer
                       and current_h1.close < current_h1.open
                       and body >= h1_body_need and body_ratio >= min_body_ratio)
        if not h1_exit:
            continue
        exit_bar, exit_tf = current_h1, "H1"
        between = h1[j+1:-1]
        if getattr(cfg, "STAGE61_AMD_FIRST_EXIT_ONLY", True):
            # Stage61: the expansion begins at the FIRST H1 close beyond the
            # opposite boundary; a later close (after the first one failed a
            # filter) is not a new exit (same rule as MSS/CHoCH, Stage53).
            if any((c.close > high + break_buffer) if side == "LONG" else (c.close < low - break_buffer)
                   for c in between):
                continue
        if getattr(cfg, "STAGE61_AMD_MANIPULATION_EXTREME_HELD", True):
            # Stage61: a deeper low (LONG) / higher high (SHORT) after the sweep
            # bar means the printed «manipulation» is not the extreme any more.
            if any((c.low < sweep_price) if side == "LONG" else (c.high > sweep_price)
                   for c in between + [current_h1]):
                continue
        # M15 подтверждает направление; H4 может быть нейтральным, но не противоположным.
        if _bias("M15", m15) != wanted or _bias("H4", h4) == -wanted:
            continue
        strength_ok, gap = _strength(symbol, side, strength)
        if not strength_ok and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True):
            continue

        # Последние PO3-правила: sweep и возврат внутрь диапазона — это ещё
        # только манипуляция. Финальная AMD-модель разрешена лишь после
        # подтверждённой структурной смены существующими CHoCH/MSS-движками.
        structure_name = "совместимый режим"
        structure_tf = exit_tf
        structure_level = broken
        window_mode = getattr(cfg, "STAGE61_AMD_STRUCTURE_IN_WINDOW", True)
        start_dt, exit_open = _bar_open(manipulation), _bar_open(current_h1)
        if by_tf is not None and window_mode and start_dt is not None and exit_open is not None:
            from datetime import timedelta
            aligned, opposed = _structure_in_window(by_tf, start_dt, exit_open + timedelta(minutes=60), wanted)
            if opposed or not aligned:
                continue
            structure_name, structure_tf, structure_level = max(
                aligned, key=lambda item: {"H1": 3, "M15": 2, "M5": 1}.get(item[1], 0)
            )
        elif by_tf is not None:
            choch_ctx = choch.analyze_symbol(symbol, by_tf, wanted)
            mss_ctx = mss.analyze_symbol(symbol, by_tf, wanted)
            aligned = []
            if choch_ctx is not None and choch_ctx.alignment > 0:
                aligned.append(("CHoCH", choch_ctx.timeframe, choch_ctx.level))
            if mss_ctx is not None and mss_ctx.alignment > 0:
                aligned.append(("MSS", mss_ctx.timeframe, mss_ctx.level))
            opposed = ((choch_ctx is not None and choch_ctx.alignment < 0) or
                       (mss_ctx is not None and mss_ctx.alignment < 0))
            if opposed or not aligned:
                continue
            structure_name, structure_tf, structure_level = max(
                aligned, key=lambda item: {"H1": 3, "M15": 2, "M5": 1}.get(item[1], 0)
            )

        quality = 74
        quality += min(8, touches_low + touches_high)
        quality += min(6, int(abs(exit_bar.close-exit_bar.open) / av * 3))
        quality += min(5, int(max(0.0, gap * wanted) * 30))
        if _bias("H4", h4) == wanted:
            quality += 4
        quality = min(95, quality)
        age_h1 = max(0, len(h1) - 1 - j)
        extension_atr = abs(exit_bar.close - broken) / av
        late = age_h1 > max_entry_age or extension_atr > max_extension
        candidates.append({
            "key": f"{symbol}|{side}|{manipulation.dt}|{low:.6f}|{high:.6f}",
            "symbol": symbol, "side": side, "low": low, "high": high,
            "manipulation": sweep_price, "broken": broken,
            "close": exit_bar.close, "exit_dt": exit_bar.dt, "exit_tf": exit_tf,
            "manipulation_dt": manipulation.dt,
            "touches_low": touches_low, "touches_high": touches_high,
            "gap": gap, "quality": quality, "confidence": min(91, quality - 4),
            "age_h1": age_h1, "extension_atr": extension_atr, "late": late,
            "reclaim_confirmed": True, "structure_confirmed": True,
            "structure_name": structure_name, "structure_tf": structure_tf,
            "structure_level": structure_level, "lifecycle": "ЭКСПАНСИЯ",
        })
    return max(candidates, key=lambda x: (not x["late"], x["quality"], x["manipulation_dt"]), default=None)


def _price(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def format_message(event: dict) -> str:
    module_evidence_bus.publish('AMD_PO3', event)
    icon = "🟢" if event["side"] == "LONG" else "🔴"
    swept = "нижней" if event["side"] == "LONG" else "верхней"
    opposite = "верхнюю" if event["side"] == "LONG" else "нижнюю"
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", f"🎯 AMD / POWER OF THREE — {event['side']}", "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {event['symbol']}", "📊 Таймфрейм модели: H1",
        f"Направление: {event['side']} {icon}",
        f"📦 Накопление: {_price(event['symbol'], event['low'])}–{_price(event['symbol'], event['high'])}",
        f"🧹 Манипуляция: снятие {swept} границы до {_price(event['symbol'], event['manipulation'])}",
        f"↩️ Возврат/закрепление: ПОДТВЕРЖДЕНО внутри диапазона после sweep",
        f"🧭 Структура: {event.get('structure_name', 'CHoCH/MSS/BOS')} {event.get('structure_tf', event.get('exit_tf', 'H1'))} ПОДТВЕРЖДЕНА",
        f"⚡ Экспансия: выход за {opposite} границу {_price(event['symbol'], event['broken'])}",
        f"💵 Цена подтверждения {event.get('exit_tf', 'H1')}: {_price(event['symbol'], event['close'])}",
        "Согласование: sweep → возврат → структура → закрытый выход; H4 не противоречит",
        f"Разница силы валют: {event['gap']:+.2f}",
        f"Качество: {event['quality']}/100", score_line(event['confidence']), "",
        f"Состояние: {event.get('lifecycle', 'ЭКСПАНСИЯ')}", "",
        f"✅ Факт: после накопления цена сняла ликвидность за {swept} границей, вернулась в диапазон, подтвердила структуру и только затем перешла в экспансию {event['side']}.",
    ])


def render_chart(event: dict, by_tf: dict) -> io.BytesIO:
    """Реальные H1-свечи с тремя фазами AMD и подтверждённым выходом."""
    import white_card
    if white_card.native_all():  # Stage120: родной белый график
        bars = closed_candles(by_tf.get("H1") or [], TF_MINUTES["H1"])[-max(35, int(getattr(cfg, "AMD_CHART_LOOKBACK", 48))):]
        if not bars:
            return None
        idx = {bar.dt: i for i, bar in enumerate(bars)}
        mi = idx.get(event.get("manipulation_dt"), max(1, len(bars) - 3))
        xi = idx.get(event.get("exit_dt"), len(bars) - 1)
        bs = max(0, mi - int(getattr(cfg, "AMD_RANGE_BARS", 20)))
        col = white_card.side_color(event["side"])
        return white_card.candle_chart(
            event["symbol"], bars, "H1",
            zones=[{"low": event["low"], "high": event["high"], "color": white_card.AMBER_T, "label": "накопление",
                    "start": bs, "end": max(bs, mi - 1)}],
            dots=[{"index": mi, "price": event["manipulation"], "color": white_card.RED, "text": "манипуляция",
                   "below": event["side"] == "LONG"}],
            legs=[{"i0": mi, "p0": event["manipulation"], "i1": xi, "p1": event["close"], "color": col, "width": 4}],
            marks=[white_card.arrow_mark(bars, event["side"], f"выход → {white_card.ru_side(event['side'])}", xi)],
            name=f"amd_{event['symbol'].replace('/', '')}_{event['side']}.png")
    from PIL import Image, ImageDraw, ImageFont

    all_bars = closed_candles(by_tf.get("H1") or [], TF_MINUTES["H1"])
    lookback = max(35, int(getattr(cfg, "AMD_CHART_LOOKBACK", 48)))
    bars = all_bars[-lookback:]
    width, height = 1200, 720
    image = Image.new("RGB", (width, height), "#10131d")
    draw = ImageDraw.Draw(image, "RGBA")
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 23)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17)
    except OSError:
        font, small = ImageFont.load_default(size=23), ImageFont.load_default(size=17)
    left, right, top, bottom = 72, 1135, 88, 610
    values = [value for bar in bars for value in (bar.low, bar.high)]
    values.extend((event["low"], event["high"], event["manipulation"], event["close"]))
    pmin, pmax = min(values), max(values)
    pad = max((pmax-pmin)*.09, abs(event["close"])*.0001)
    pmin, pmax = pmin-pad, pmax+pad
    def x_at(index: float) -> float:
        return left + index/max(1, len(bars)-1)*(right-left)
    def y_at(price: float) -> float:
        return bottom-(price-pmin)/max(1e-12, pmax-pmin)*(bottom-top)
    index_by_dt = {bar.dt: index for index, bar in enumerate(bars)}
    manipulation_i = index_by_dt.get(event.get("manipulation_dt"), max(1, len(bars)-3))
    exit_i = index_by_dt.get(event.get("exit_dt"), len(bars)-1)
    range_n = int(getattr(cfg, "AMD_RANGE_BARS", 20))
    box_start = max(0, manipulation_i-range_n)
    # Три цветные области расположены за свечами и не скрывают их.
    draw.rectangle((x_at(box_start), y_at(event["high"]), x_at(manipulation_i), y_at(event["low"])),
                   fill="#f4dc4b24", outline="#f4dc4b", width=3)
    manip_top = max(event["high"], event["manipulation"])
    manip_bottom = min(event["low"], event["manipulation"])
    draw.rectangle((x_at(manipulation_i)-16, y_at(manip_top), x_at(manipulation_i)+28, y_at(manip_bottom)),
                   fill="#ff657535", outline="#ff6575", width=3)
    side_color = "#42e889" if event["side"] == "LONG" else "#ff6575"
    draw.rectangle((x_at(manipulation_i), top, right, bottom), fill="#4aa3ff16")
    for n in range(6):
        y = top+n*(bottom-top)/5
        draw.line((left, y, right, y), fill="#293040", width=1)
    candle_w = max(4, int((right-left)/max(1, len(bars))*.55))
    for index, bar in enumerate(bars):
        x = x_at(index)
        color = "#37d67a" if bar.close >= bar.open else "#ff5c6c"
        draw.line((x, y_at(bar.high), x, y_at(bar.low)), fill=color, width=2)
        y1, y2 = y_at(bar.open), y_at(bar.close)
        draw.rectangle((x-candle_w/2, min(y1, y2), x+candle_w/2, max(y1, y2)+1), fill=color)
    # Границы накопления, sweep и подтверждённый выход.
    draw.line((x_at(box_start), y_at(event["high"]), x_at(exit_i), y_at(event["high"])), fill="#f4dc4b", width=2)
    draw.line((x_at(box_start), y_at(event["low"]), x_at(exit_i), y_at(event["low"])), fill="#f4dc4b", width=2)
    mx, my = x_at(manipulation_i), y_at(event["manipulation"])
    ex, ey = x_at(exit_i), y_at(event["close"])
    draw.ellipse((mx-9, my-9, mx+9, my+9), fill="#ff6575", outline="#ffffff", width=2)
    draw.line((mx, my, ex, ey), fill=side_color, width=5)
    direction = -1 if event["side"] == "LONG" else 1
    draw.polygon(((ex, ey), (ex-18, ey+direction*10), (ex-8, ey-direction*17)), fill=side_color)
    draw.text((x_at(box_start)+8, top+12), "НАКОПЛЕНИЕ", fill="#f4dc4b", font=small)
    draw.text((max(left, mx-75), bottom+10), "МАНИПУЛЯЦИЯ", fill="#ff8b98", font=small)
    draw.text((max(left, ex-210), max(top, ey-38)), "ПОДТВЕРЖДЁННЫЙ ВЫХОД", fill=side_color, font=small)
    draw.text((left, 26), f"{event['symbol']} · AMD / POWER OF THREE · {event['side']}", fill="#f1f5fb", font=font)
    draw.text((left, 657), "Реальные закрытые H1-свечи · M15/M5 только подтверждают контекст", fill="#aeb7c6", font=small)
    output = io.BytesIO()
    output.name = f"amd_{event['symbol'].replace('/', '')}_{event['side']}_{event['exit_dt'].replace(':', '-')}.png"
    image.save(output, format="PNG", optimize=True)
    output.seek(0)
    return output


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not getattr(cfg, "AMD_CHART_IMAGES_ENABLED", True):
        return None
    return render_chart(card[0], card[1])


def briefing_status(symbol: str, by_tf: dict, strength: dict[str, float]) -> str:
    """Текущая подтверждённая стадия AMD для информационной строки брифинга."""
    h1 = closed_candles(by_tf.get("H1") or [], TF_MINUTES["H1"])
    h4 = closed_candles(by_tf.get("H4") or [], TF_MINUTES["H4"])
    m15 = closed_candles(by_tf.get("M15") or [], TF_MINUTES["M15"])
    range_n = int(getattr(cfg, "AMD_RANGE_BARS", 20))
    max_age = int(getattr(cfg, "AMD_MAX_MANIPULATION_AGE_BARS", 6))
    if len(h1) < range_n + 2:
        return "ФАЗА НЕ ПОДТВЕРЖДЕНА"

    # Полная модель имеет высший приоритет: накопление -> sweep -> выход.
    completed = detect_amd(symbol, h1, h4, m15, strength, by_tf)
    if completed:
        if completed.get("late"):
            return (f"ПОЗДНЯЯ СТАДИЯ {completed['side']} · ОСНОВНАЯ ЧАСТЬ ИМПУЛЬСА УЖЕ ПРОЙДЕНА · "
                    "НОВЫЙ ВХОД НЕ ПОДТВЕРЖДЁН")
        return f"ИМПУЛЬСНОЕ РАСПРЕДЕЛЕНИЕ {completed['side']} ПОСЛЕ МАНИПУЛЯЦИИ"

    av = atr(h1, 14)
    if av <= 0:
        return "ФАЗА НЕ ПОДТВЕРЖДЕНА"
    sweep_buffer = av * float(getattr(cfg, "AMD_MIN_SWEEP_ATR", .08))
    manipulations = []
    first_j = max(range_n, len(h1)-max_age)
    for j in range(first_j, len(h1)):
        box = h1[j-range_n:j]
        valid, low, high, *_rest = _range_stats(box, av)
        if not valid:
            continue
        candle = h1[j]
        swept_low = candle.low < low-sweep_buffer and candle.close >= low
        swept_high = candle.high > high+sweep_buffer and candle.close <= high
        if swept_low != swept_high:
            side = "LONG" if swept_low else "SHORT"
            edge = "НИЖНЯЯ" if swept_low else "ВЕРХНЯЯ"
            manipulations.append((j, f"SWEEP ПОДТВЕРЖДЁН: СНЯТА {edge} ГРАНИЦА И ВОЗВРАТ В ДИАПАЗОН · СЦЕНАРИЙ {side} ЕЩЁ НЕ ПОДТВЕРЖДЁН"))
    if manipulations:
        return max(manipulations, key=lambda item: item[0])[1]

    valid, *_rest = _range_stats(h1[-range_n:], av)
    if valid:
        return "НАКОПЛЕНИЕ H1 · НАПРАВЛЕННЫЙ ВЫХОД ЕЩЁ НЕ ПОДТВЕРЖДЁН"
    return "ФАЗА НЕ ПОДТВЕРЖДЕНА"


def process_market(market: dict, strength: dict[str, float]) -> list[str]:
    _PENDING_CARDS.clear()
    state = _load()
    if int(state.get("logic_version") or 0) != 4:
        # Старый pending содержал только ключ и не позволял восстановить
        # карточку/картинку после перезапуска. Историю доставленных сохраняем.
        state.setdefault("sent", {})
        state["pending"] = {}
        state["logic_version"] = 4
    first = not bool(state.get("bootstrapped"))
    sent = state.setdefault("sent", {})
    pending = state.setdefault("pending", {})
    if getattr(cfg, "STAGE28_PENDING_TTL_ALL_SOURCES", True):
        expired=[]
        stage27a.prune(pending, market, "amd_power_of_three", expired)
        for item in expired:
            if isinstance(item, dict):
                stage27a.retire_event(state, item.get("key"), item.get("saved_h1", ""))
    messages: list[str] = []

    # Сначала восстанавливаем все подтверждённые события, которые ещё не были
    # успешно доставлены. Они повторяются независимо от текущего детектора.
    for digest, item in list(pending.items()):
        event = item.get("event") if isinstance(item, dict) else None
        if not isinstance(event, dict) or not event.get("key"):
            pending.pop(digest, None)
            continue
        if event["key"] in sent:
            pending.pop(digest, None)
            continue
        text = stage27a.stamp(format_message(event), item.get("saved_h1", ""))
        messages.append(text)
        _PENDING_CARDS[text] = (event, freeze_by_tf(market.get(event.get("symbol")) or {}))

    pending_keys = {
        item.get("key") for item in pending.values() if isinstance(item, dict)
    }
    for symbol in cfg.PAIRS:
        try:
            by_tf = market.get(symbol) or {}
            h1 = closed_candles(by_tf.get("H1") or [], TF_MINUTES["H1"])
            h4 = closed_candles(by_tf.get("H4") or [], TF_MINUTES["H4"])
            m15 = closed_candles(by_tf.get("M15") or [], TF_MINUTES["M15"])
            event = detect_amd(symbol, h1, h4, m15, strength, by_tf)
            # Запоздалый AMD остаётся информационным статусом брифинга и не
            # передаётся Навигатору как новая торговая возможность.
            if (not event or event.get("late") or event["key"] in sent
                    or event["key"] in pending_keys or stage27a.is_retired_event(state, event["key"])):
                continue
            og = ohlc_movement.guard_event(by_tf, event.get("side"), event.get("quality"))
            if not og.get("allow", True): continue
            event["quality"] = ohlc_movement.capped_event_quality(og, event["quality"], 95); event["confidence"] = min(event.get("confidence",91), max(0,event["quality"]-4))
            saved_h1=stage27a.closed_h1_iso(by_tf)
            text = stage27a.stamp(format_message(event), saved_h1)
            digest = hashlib.sha256(text.encode()).hexdigest()[:20]
            if first:
                # При первом запуске не рассылаем старые рыночные события.
                sent[event["key"]] = event["key"]
            else:
                pending[digest] = {"key": event["key"], "event": event, "saved_h1": saved_h1}
                pending_keys.add(event["key"])
                messages.append(text)
                _PENDING_CARDS[text] = (event, freeze_by_tf(by_tf))
        except Exception:
            log.exception("AMD %s", symbol)
    state["bootstrapped"] = True
    # Защитное ограничение относится только к аварийной очереди, а не к
    # часовому лимиту уведомлений.
    if len(pending) > 50:
        state["pending"] = dict(list(pending.items())[-50:])
    if len(sent) > 600:
        state["sent"] = dict(list(sent.items())[-450:])
    _save(state)
    return messages


def mark_delivered(text: str) -> bool:
    """Помечает AMD отправленным только после успешной доставки в Telegram."""
    state = _load()
    digest = hashlib.sha256((text or "").encode()).hexdigest()[:20]
    item = (state.get("pending") or {}).get(digest)
    if not item:
        return False
    state.setdefault("sent", {})[item["key"]] = item["key"]
    state["pending"].pop(digest, None)
    _save(state)
    _PENDING_CARDS.pop(text, None)
    return True
