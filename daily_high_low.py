"""Максимум/минимум последнего закрытого дня и подтверждённые реакции цены."""
from __future__ import annotations
from score_wording_28d import score_line
from chart_snapshot import freeze_by_tf

import io
import json
import hashlib
import logging
import os
from pathlib import Path
from dataclasses import dataclass

import config as cfg
import stage27a_event_integrity as stage27a
import ohlc_movement
from analysis import Candle, analyze_tf, atr, closed_candles, split_pair

log = logging.getLogger("fxbot.daily_high_low")
TF_MINUTES = {"D1": 1440, "H4": 240, "H1": 60, "M15": 15, "M5": 5}

@dataclass(frozen=True)
class PDContext:
    alignment: int  # +1 PDH/PDL liquidity action confirms candidate, -1 nearby target opposes/risks entry
    level_name: str
    level: float
    swept: bool
    reclaimed: bool
    distance_atr: float

_PENDING_CARDS: dict[str, tuple[dict, dict]] = {}


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "daily_high_low_state.json"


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


def _bars(by_tf: dict, tf: str) -> list[Candle]:
    return closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])


def _utcnow():
    """Текущее время UTC (отдельная функция — тесты подменяют её без freezegun)."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


def _reference_day(by_tf: dict, hourly: list[Candle]):
    """Опорный день для PDH/PDL → (свеча-день, функция «H1 уже после этого дня») или None.

    Stage119: день как в терминале AvaTrade — закрытие Нью-Йорка 17:00, собран из
    закрытых H1 (тот же ny_days, что у «Дневного блока отказа»). D1 Twelve Data
    закрывается в 20:00 UTC — это другая свеча: на истории 2012–2022 в 10–16% дней
    её максимум или минимум не совпадает с терминальным.
    Если только что закрытый NY-день ещё не собран (лаг последнего часа) — None:
    лучше пропустить скан, чем взять позавчерашний день за вчерашний.
    """
    if getattr(cfg, "STAGE119_PDHL_NY_DAY", True):
        import market_hours
        import rejection_block_d1 as rb
        now = _utcnow()
        days = rb.ny_days(hourly, now)
        # Stage121: «вчера» — относительно проверяемой H1, а не часов сервера.
        # Последняя H1 дня (16:00 NY) закрывается ровно в 17:00 NY: по часам её
        # день уже «закрыт», и Stage119 брал этот же день как PDH/PDL — пробой и
        # снятие в последний час были невозможны, контекст Master — от своего дня.
        cur_sd = None
        if getattr(cfg, "STAGE121_PDHL_DAY_OF_BAR", True) and hourly:
            t_cur = rb._dt(hourly[-1].dt)
            cur_sd = rb.session_date(t_cur) if t_cur is not None else None
            if cur_sd is not None:
                days = [d for d in days if d.date < cur_sd.isoformat()]
        if not days:
            return None
        need = int(getattr(cfg, "RB_MIN_DAY_H1_BARS", 18))
        counts: dict = {}
        for c in hourly:
            t = rb._dt(c.dt)
            if t is not None:
                d = rb.session_date(t)
                counts[d] = counts.get(d, 0) + 1
        closed = [d for d, n in counts.items() if n >= need and rb.day_bounds(d)[1] <= now
                  and not market_hours.is_holiday_date(d) and (cur_sd is None or d < cur_sd)]
        last = days[-1]
        if closed and max(closed).isoformat() != last.date:
            return None
        ref = Candle(last.date, float(last.open), float(last.high), float(last.low), float(last.close))
        end = last.end

        def after(c, _end=end):
            t = rb._dt(c.dt)
            return t is not None and t >= _end
        return ref, after
    daily = _bars(by_tf, "D1")
    if not daily:
        return None
    ref = daily[-1]
    return ref, (lambda c, _dt=ref.dt: c.dt > _dt)


def _bias(tf: str, bars: list[Candle]) -> int:
    view = analyze_tf(tf, tf, bars) if len(bars) >= 20 else None
    return view.bias if view else 0


def _strength_ok(symbol: str, side: str, strength: dict[str, float]) -> bool:
    base, quote = split_pair(symbol)
    gap = strength.get(base, 0.0) - strength.get(quote, 0.0)
    need = float(getattr(cfg, "DAILY_LEVEL_MIN_STRENGTH_GAP", 0.05))
    return gap >= need if side == "LONG" else gap <= -need


def analyze_pdh_pdl(by_tf: dict, candidate_side: int) -> PDContext | None:
    """Internal ICT/SMC context from Previous Day High/Low using closed candles only."""
    if not getattr(cfg, "PDH_PDL_CONTEXT_ENABLED", True) or candidate_side not in (-1, 1):
        return None
    hourly = _bars(by_tf, "H1")
    if len(hourly) < 5:
        return None
    picked = _reference_day(by_tf, hourly)
    if picked is None:
        return None
    ref, after_ref = picked
    av = atr(hourly, 14)
    if av <= 0:
        return None
    current = hourly[-1]
    lookback = max(2, int(getattr(cfg, "PDH_PDL_SWEEP_LOOKBACK_H1", 12)))
    recent = hourly[-lookback:]
    # LONG confirmation: sell-side liquidity below PDL is swept and H1 reclaims PDL.
    # SHORT confirmation: buy-side liquidity above PDH is swept and H1 closes back below PDH.
    sweep_buf = av * float(getattr(cfg, "DAILY_LEVEL_SWEEP_BUFFER_ATR", 0.04))
    reclaim_buf = av * float(getattr(cfg, "DAILY_LEVEL_RECLAIM_BUFFER_ATR", 0.04))
    max_sweep = av * float(getattr(cfg, "DAILY_LEVEL_MAX_SWEEP_DEPTH_ATR", 0.65))
    if candidate_side > 0:
        level, name = ref.low, "PDL"
        swept = any(sweep_buf <= (level-c.low) <= max_sweep for c in recent)
        reclaimed = any(sweep_buf <= (level-c.low) <= max_sweep and c.close > level + reclaim_buf for c in recent)
        distance = abs(current.close - level) / av
    else:
        level, name = ref.high, "PDH"
        swept = any(sweep_buf <= (c.high-level) <= max_sweep for c in recent)
        reclaimed = any(sweep_buf <= (c.high-level) <= max_sweep and c.close < level - reclaim_buf for c in recent)
        distance = abs(current.close - level) / av
    if getattr(cfg, "STAGE68_PDHL_CONTEXT_STATE", True):
        # Stage68: «возвращён» only while the current close is still back on
        # the reclaim side (37% of +1 had already lost the level again), and a
        # level already traded through since the day closed is not «unswept».
        held = current.close > level if candidate_side > 0 else current.close < level
        reclaimed = reclaimed and held
        today = [c for c in hourly if after_ref(c)]
        taken = any(((level - c.low) if candidate_side > 0 else (c.high - level)) >= sweep_buf for c in today)
        beyond = current.close < level if candidate_side > 0 else current.close > level
        swept = swept or taken or beyond
    if reclaimed:
        return PDContext(1, name, level, swept, True, distance)
    near = float(getattr(cfg, "PDH_PDL_NEAR_ATR", 1.0))
    # An unswept nearby external-liquidity target is a caution, never a standalone reversal command.
    return PDContext(-1 if (not swept and distance <= near) else 0, name, level, swept, False, distance)


def describe_pdh_pdl(ctx: PDContext | None) -> str:
    if ctx is None:
        return "PDH/PDL: контекст не определён"
    if ctx.alignment > 0:
        state = "ликвидность снята и уровень возвращён — подтверждает сценарий"
    elif ctx.alignment < 0:
        state = "близкая внешняя ликвидность ещё не снята — риск раннего входа"
    else:
        state = "нейтрально"
    return f"{ctx.level_name}: {state} · {ctx.level:.5f} · {ctx.distance_atr:.2f} ATR"


def detect_event(symbol: str, by_tf: dict, strength: dict[str, float]) -> dict | None:
    """Возвращает только событие на новой закрытой H1 относительно закрытой D1."""
    hourly = _bars(by_tf, "H1")
    if len(hourly) < 20:
        return None
    if not getattr(cfg, "STAGE119_PDHL_NY_DAY", True) and len(_bars(by_tf, "D1")) < 2:
        return None
    picked = _reference_day(by_tf, hourly)
    if picked is None:
        return None
    reference, after_ref = picked
    prev, current = hourly[-2], hourly[-1]
    av = atr(hourly, 14)
    if av <= 0:
        return None
    break_buffer = av * float(getattr(cfg, "DAILY_LEVEL_BREAK_BUFFER_ATR", 0.08))
    sweep_buffer = av * float(getattr(cfg, "DAILY_LEVEL_SWEEP_BUFFER_ATR", 0.04))
    reclaim_buffer = av * float(getattr(cfg, "DAILY_LEVEL_RECLAIM_BUFFER_ATR", 0.04))
    max_sweep = av * float(getattr(cfg, "DAILY_LEVEL_MAX_SWEEP_DEPTH_ATR", 0.65))
    event = None

    # Geometry is deliberately asymmetric:
    # * breakout = CLOSED H1 acceptance beyond the level by a volatility buffer;
    # * sweep = an actual excursion THROUGH the level, followed by a buffered close back inside.
    # A near-touch from the inside is never a liquidity sweep.
    pdh_pen = current.high - reference.high
    pdl_pen = reference.low - current.low
    if prev.close <= reference.high + break_buffer < current.close and current.close > current.open:
        event = ("HIGH", "ПРОБОЙ PDH — МАКСИМУМА ПРЕДЫДУЩЕГО ДНЯ", "LONG", reference.high)
    elif prev.close >= reference.low - break_buffer > current.close and current.close < current.open:
        event = ("LOW", "ПРОБОЙ PDL — МИНИМУМА ПРЕДЫДУЩЕГО ДНЯ", "SHORT", reference.low)
    elif sweep_buffer <= pdh_pen <= max_sweep and current.close < reference.high - reclaim_buffer and current.close < current.open:
        event = ("HIGH", "СНЯТИЕ PDH И ВОЗВРАТ", "SHORT", reference.high)
    elif sweep_buffer <= pdl_pen <= max_sweep and current.close > reference.low + reclaim_buffer and current.close > current.open:
        event = ("LOW", "СНЯТИЕ PDL И ВОЗВРАТ", "LONG", reference.low)
    if event and "СНЯТИЕ" in event[1] and getattr(cfg, "STAGE68_PDHL_SWEEP_FIRST_TAKE", True):
        # Stage68: the liquidity beyond PDH/PDL is taken once. 79% of sweep
        # cards came after an earlier H1 of the same day had already gone
        # through the level (breakout or previous pierce).
        lvl = event[3]
        earlier = [c for c in hourly[:-1] if after_ref(c)]
        if event[0] == "HIGH":
            taken = any(c.high - lvl >= sweep_buffer for c in earlier)
        else:
            taken = any(lvl - c.low >= sweep_buffer for c in earlier)
        if taken:
            event = None
    if not event:
        return None

    level_kind, name, side, level = event
    wanted = 1 if side == "LONG" else -1
    confirmations = 0
    for tf in ("H1", "M15", "M5"):
        bars = _bars(by_tf, tf)
        if len(bars) >= 20 and _bias(tf, bars) == wanted:
            confirmations += 1
    # The closed-H1 cross/reclaim is the event fact. Lower-TF bias and currency
    # strength are context and may adjust quality, but must not erase a real
    # PDH/PDL event from Telegram. A mere wick still never qualifies above.
    strength_ok = _strength_ok(symbol, side, strength)
    body_atr = abs(current.close - current.open) / av
    min_conf = max(0, int(getattr(cfg, "DAILY_LEVEL_MIN_CONFIRMATIONS", 2)))
    confirmation_delta = max(-2, min(2, confirmations - min_conf))
    quality = min(94, 72 + confirmation_delta * 3 + min(7, int(body_atr * 7)) + (3 if strength_ok else -3))
    og = ohlc_movement.guard_event(by_tf, side, quality)
    if og.get("weak_reversal"):
        return None
    quality = ohlc_movement.capped_event_quality(og, quality, 94)
    confidence = min(91, quality - 4)
    # TR1 for the PDH/PDL card: nearest meaningful senior extremum in the
    # breakout direction; if none is available, use a conservative 0.75 H1 ATR
    # extension. This is display context only and does not create another alert.
    # Latest closed M5 is the freshest safe display price; H1 close remains
    # the immutable confirmation price of the PDH/PDL event.
    m5_bars = _bars(by_tf, "M5")
    current_price = float(m5_bars[-1].close) if m5_bars else float(current.close)
    target_candidates = []
    fresh_tr = bool(getattr(cfg, "STAGE68_PDHL_FRESH_TR1", True))
    if fresh_tr:
        import movement_progress
        from types import SimpleNamespace
    for tf in ("H4", "D1"):
        tf_bars = _bars(by_tf, tf)
        base = max(0, len(tf_bars) - 40)
        for n, c in enumerate(tf_bars[-40:]):
            px = float(c.high if side == "LONG" else c.low)
            if (side == "LONG" and px > current_price + av * .35) or (side == "SHORT" and px < current_price - av * .35):
                # Stage68: an H4/D1 extreme that price already traded through
                # is not a target (60% of TR1 were such levels).
                if fresh_tr and movement_progress.level_taken(
                        by_tf, tf, tf_bars, SimpleNamespace(price=px, index=base + n), wanted):
                    continue
                target_candidates.append(px)
    if target_candidates:
        tr1 = min(target_candidates, key=lambda px: abs(px-current_price))
    else:
        tr1 = current_price + (av * .75 if side == "LONG" else -av * .75)
    return {
        "event_id": f"{symbol}|{reference.dt}|{level_kind}|{name}",
        "symbol": symbol,
        "reference_dt": reference.dt,
        "h1_dt": current.dt,
        "name": name,
        "side": side,
        "level_kind": level_kind,
        "level": level,
        "day_high": reference.high,
        "day_low": reference.low,
        "confirmations": confirmations,
        "min_confirmations": min_conf,
        "strength_ok": strength_ok,
        "penetration_atr": max(0.0, (pdh_pen if level_kind == "HIGH" else pdl_pen) / av),
        "reclaim_atr": abs(float(current.close) - float(level)) / av,
        "quality": quality,
        "confidence": confidence,
        "current_price": current_price,
        "confirm_close": float(current.close),
        "tr1": float(tr1),
    }


def _price(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def format_message(event: dict) -> str:
    is_break = "ПРОБОЙ" in event["name"]
    if event["level_kind"] == "HIGH":
        action = "Цена закрылась выше PDH." if is_break else "Цена сняла ликвидность над PDH и закрылась обратно ниже уровня."
    else:
        action = "Цена закрылась ниже PDL." if is_break else "Цена сняла ликвидность под PDL и закрылась обратно выше уровня."
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", f"📅 {event['name']}", "━━━━━━━━━━━━━━━━━━", "",
        f"Пара: {event['symbol']}", f"Направление: {event['side']}",
        f"PDH · максимум предыдущего закрытого дня: {_price(event['symbol'], event['day_high'])}",
        f"PDL · минимум предыдущего закрытого дня: {_price(event['symbol'], event['day_low'])}",
        f"Ключевой уровень: {_price(event['symbol'], event['level'])}",
        f"Цена подтверждения: {_price(event['symbol'], event['confirm_close'])}",
        f"Текущая цена: {_price(event['symbol'], event['current_price'])}",
        f"TR1: {_price(event['symbol'], event['tr1'])}",
        f"Контекст TF: {event['confirmations']}/3 (ориентир ≥{event.get('min_confirmations', 2)}) · Currency Strength: {'поддерживает' if event.get('strength_ok') else 'не подтверждает'}",
        f"Геометрия уровня: выход {event.get('penetration_atr', 0):.2f} ATR · дистанция закрытия {event.get('reclaim_atr', 0):.2f} ATR",
        f"Качество: {event['quality']}/100", score_line(event['confidence']), "",
        f"Факт: {action} Реакция подтверждена закрытой H1-свечой.",
    ])



def render_chart(event: dict, by_tf: dict) -> io.BytesIO:
    """Readable H1 chart: candles stay unobstructed and the full price scale remains visible."""
    import white_card
    if white_card.native_all():  # Stage120: родной белый график
        from datetime import datetime as _dt, timedelta as _td
        bars = _bars(by_tf, "H1")[-max(36, int(getattr(cfg, "DAILY_LEVEL_CHART_LOOKBACK", 60))):]
        i = white_card.index_of(bars, event.get("h1_dt"))
        zones = []
        try:
            raw_ref = str(event.get("reference_dt") or "")
            if len(raw_ref) == 10 and getattr(cfg, "STAGE121_PDHL_CHART_NY_DAY", True) \
                    and getattr(cfg, "STAGE119_PDHL_NY_DAY", True):
                # Stage121: reference_dt после Stage119 — дата NY-дня, а не D1-свеча.
                # День идёт с 17:00 NY накануне до 17:00 NY (22:00–22:00 UTC зимой),
                # а не с полуночи UTC: иначе в серый блок попадали 2 часа уже нового дня.
                import rejection_block_d1 as rb
                from datetime import date as _date
                d_s, d_e = rb.day_bounds(_date.fromisoformat(raw_ref))
                start_key = d_s.replace(tzinfo=None).isoformat(sep=" ")
                end_key = d_e.replace(tzinfo=None).isoformat(sep=" ")
            else:
                ref = _dt.fromisoformat(raw_ref[:19].replace("T", " "))
                start_key = ref.isoformat(sep=" ")
                end_key = (ref + _td(days=1)).isoformat(sep=" ")
            s_i = white_card.index_of(bars, start_key, 0)
            e_i = white_card.index_of(bars, end_key, len(bars)) - 1
            if e_i >= s_i:
                zones.append({"low": event["day_low"], "high": event["day_high"], "color": "#8a8a8a",
                              "label": "вчерашний день", "start": s_i, "end": e_i})
        except (TypeError, ValueError):
            pass
        word = "пробой" if "ПРОБОЙ" in str(event.get("name", "")).upper() else "снятие"
        lvl = "PDH" if event.get("level_kind") == "HIGH" else "PDL"
        return white_card.candle_chart(
            event["symbol"], bars, "H1", zones=zones,
            lines=[{"price": event["day_high"], "color": white_card.AMBER_T, "style": "solid", "label": "PDH"},
                   {"price": event["day_low"], "color": white_card.BLUE, "style": "solid", "label": "PDL"},
                   {"price": event["tr1"], "color": white_card.VIOLET, "style": "dash", "label": "TR1"}],
            marks=[white_card.arrow_mark(bars, event["side"], f"{word} {lvl} → {white_card.ru_side(event['side'])}", i)],
            name=f"daily_high_low_{event['symbol'].replace('/', '')}_{event['side']}.png")
    from PIL import Image, ImageDraw, ImageFont

    bars = _bars(by_tf, "H1")[-max(36, int(getattr(cfg, "DAILY_LEVEL_CHART_LOOKBACK", 60))):]
    width, height = 1280, 720
    image = Image.new("RGB", (width, height), "#10131d")
    draw = ImageDraw.Draw(image, "RGBA")
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 23)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17)
    except OSError:
        font, small = ImageFont.load_default(), ImageFont.load_default()

    # Reserve a dedicated right gutter for complete price labels.
    left, plot_right, scale_x, top, bottom = 72, 1030, 1050, 88, 610
    values = [v for c in bars for v in (c.low, c.high)] + [event["day_high"], event["day_low"], event["tr1"]]
    pmin, pmax = min(values), max(values)
    pad = max((pmax-pmin)*.10, abs(event["level"])*.0001)
    pmin, pmax = pmin-pad, pmax+pad

    def x_at(i: float) -> float:
        return left + i/max(1, len(bars)-1)*(plot_right-left)
    def y_at(price: float) -> float:
        return bottom-(price-pmin)/max(1e-12, pmax-pmin)*(bottom-top)

    for n in range(6):
        price = pmax - n*(pmax-pmin)/5
        y = y_at(price)
        draw.line((left, y, plot_right, y), fill="#293040", width=1)
        draw.text((scale_x, y-10), _price(event["symbol"], price), fill="#c8d0dc", font=small)
    draw.line((1040, top, 1040, bottom), fill="#596273", width=1)

    candle_w = max(3, int((plot_right-left)/max(1, len(bars))*.55))
    for i, c in enumerate(bars):
        x = x_at(i)
        color = "#37d67a" if c.close >= c.open else "#ff5c6c"
        draw.line((x, y_at(c.high), x, y_at(c.low)), fill=color, width=2)
        y1, y2 = y_at(c.open), y_at(c.close)
        draw.rectangle((x-candle_w/2, min(y1,y2), x+candle_w/2, max(y1,y2)+1), fill=color)

    # Keep labels at the left edge; never place boxes over the latest candles.
    for label, price, color in (("PDH", event["day_high"], "#f4c542"), ("PDL", event["day_low"], "#4aa3ff")):
        y = y_at(price)
        draw.line((left, y, plot_right, y), fill=color, width=3)
        draw.text((left+8, max(top, y-24)), f"{label}  {_price(event['symbol'], price)}", fill=color, font=small)

    tr1_y = y_at(event["tr1"])
    draw.line((left, tr1_y, plot_right, tr1_y), fill="#b995ff", width=2)
    draw.text((left+8, max(top, tr1_y-24)), f"TR1  {_price(event['symbol'], event['tr1'])}", fill="#d7c5ff", font=small)

    idx = next((i for i,c in enumerate(bars) if c.dt == event.get("h1_dt")), len(bars)-1)
    x = x_at(max(0, idx))
    close_y = y_at(event["confirm_close"])
    side_color = "#42e889" if event["side"] == "LONG" else "#ff6575"
    # Compact marker beside the confirming candle, without a text box over price action.
    draw.ellipse((x-7, close_y-7, x+7, close_y+7), fill=side_color, outline="#ffffff", width=2)
    arrow_end = close_y - 58 if event["side"] == "LONG" else close_y + 58
    arrow_end = max(top+12, min(bottom-12, arrow_end))
    draw.line((x, close_y, x, arrow_end), fill=side_color, width=4)
    draw.text((left, 26), f"{event['symbol']} · {event['name']} · {event['side']}", fill="#f1f5fb", font=font)
    draw.text((left, 640), f"Подтверждение H1: {_price(event['symbol'], event['confirm_close'])} · Текущая: {_price(event['symbol'], event['current_price'])} · TR1: {_price(event['symbol'], event['tr1'])}", fill="#d9e0ea", font=small)
    draw.text((left, 670), "PDH/PDL последнего закрытого D1 · только закрытые свечи", fill="#aeb7c6", font=small)
    output = io.BytesIO()
    output.name = f"daily_high_low_{event['symbol'].replace('/', '')}_{event['side']}.png"
    image.save(output, format="PNG", optimize=True)
    output.seek(0)
    return output


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not getattr(cfg, "DAILY_HIGH_LOW_CHART_IMAGES_ENABLED", True):
        return None
    return render_chart(card[0], card[1])



def mark_delivered(text: str) -> bool:
    state = _load(); digest = hashlib.sha256((text or "").encode()).hexdigest()[:20]
    item = (state.get("pending") or {}).pop(digest, None)
    if not item: return False
    state.setdefault("sent", {})[item["event_id"]] = item.get("h1_dt", "")
    _save(state); _PENDING_CARDS.pop(text, None); return True

def process_market(market: dict, strength: dict[str, float]) -> list[str]:
    _PENDING_CARDS.clear()
    state = _load()
    first = not bool(state.get("bootstrapped"))
    sent = state.setdefault("sent", {})
    pending = state.setdefault("pending", {})
    expired = []
    stage27a.prune(pending, market, "daily_high_low", expired)
    for row in expired:
        if isinstance(row, dict):
            stage27a.retire_event(state, row.get("event_id"), row.get("saved_h1", ""))
    last_h1 = state.setdefault("last_h1", {})
    messages = []
    for digest,item in list(pending.items()):
        if not isinstance(item,dict) or item.get("event_id") in sent or not item.get("text"):
            pending.pop(digest,None); continue
        messages.append(item["text"])
    pending_ids={item.get("event_id") for item in pending.values() if isinstance(item,dict)}
    for symbol in cfg.PAIRS:
        try:
            by_tf = market.get(symbol) or {}
            hourly = _bars(by_tf, "H1")
            if not hourly:
                continue
            h1_dt = hourly[-1].dt
            if last_h1.get(symbol) == h1_dt:
                continue
            last_h1[symbol] = h1_dt
            event = detect_event(symbol, by_tf, strength)
            if (event and event["event_id"] not in sent and event["event_id"] not in pending_ids
                    and not stage27a.is_retired_event(state, event["event_id"])):
                if first:
                    sent[event["event_id"]] = h1_dt
                else:
                    saved_h1=stage27a.closed_h1_iso(by_tf)
                    text = stage27a.stamp(format_message(event), saved_h1)
                    digest=hashlib.sha256(text.encode()).hexdigest()[:20]
                    pending[digest]={"event_id":event["event_id"],"h1_dt":h1_dt,"text":text,"saved_h1":saved_h1}
                    pending_ids.add(event["event_id"])
                    messages.append(text)
                    _PENDING_CARDS[text] = (event, freeze_by_tf(by_tf))
        except Exception:
            log.exception("Дневной максимум/минимум %s", symbol)
    state["bootstrapped"] = True
    # Сохраняем только свежую историю; ключ содержит дату опорной D1-свечи.
    state["sent"] = dict(list(sent.items())[-300:])
    _save(state)
    return messages
