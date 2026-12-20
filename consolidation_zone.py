"""Consolidation Zone — тихо фиксирует подтверждённый флэт и сообщает только подтверждённый выход."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path

import config as cfg
import stage29c_quality_observer as quality_observer
import stage27a_event_integrity as stage27a
import ohlc_movement
from analysis import Candle, analyze_tf, atr, closed_candles, split_pair
from chart_snapshot import freeze_by_tf

log = logging.getLogger("fxbot.consolidation")
TF_MINUTES = {"H4": 240, "H1": 60, "M15": 15, "M5": 5}
SCAN_TFS = ("H4", "H1")
TF_RANK = {"H4": 2, "H1": 1}
_PENDING_CARDS: dict[str, tuple["Zone", dict]] = {}


@dataclass
class Zone:
    zone_id: str
    symbol: str
    tf: str
    low: float
    high: float
    quality: int
    touches_low: int
    touches_high: int
    width_atr: float
    efficiency: float
    created_dt: str
    last_dt: str = ""
    breakout_sent: bool = False
    breakout_side: str = ""
    breakout_dt: str = ""
    breakout_price: float = 0.0
    reset_epoch: int = 0
    liquidity_lifecycle: str = "STANDARD_BREAKOUT"
    compression_ratio: float = 1.0
    expansion_ratio: float = 1.0
    breakout_body_ratio: float = 0.0
    liquidity_source: str = ""
    sweep_price: float = 0.0
    reclaim_dt: str = ""
    retest_dt: str = ""
    compression_percentile: float = 100.0
    boundary_score: float = 0.0
    age_bars: int = 0
    failed_breakouts: int = 0
    failed_breakout_side: str = ""
    failed_breakout_dt: str = ""
    failed_reclaim_dt: str = ""
    raw_quality: int = 0  # Этап 29C, только журнал, не сигнальная шкала.
    # Stage69: последнее подтверждение зоны сканером (dt последней свечи коробки)
    # и M15-выход, ожидающий закрытия своей H1.
    seen_dt: str = ""
    armed_side: str = ""
    armed_dt: str = ""
    armed_price: float = 0.0
    armed_hour: str = ""
    armed_body_ratio: float = 0.0
    armed_expansion: float = 0.0


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "consolidation_zone_state.json"


def _load() -> dict:
    try:
        data = json.loads(_path().read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(data: dict) -> None:
    dest = _path(); dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(dest)


def _bars(by_tf: dict, tf: str) -> list[Candle]:
    return closed_candles(by_tf.get(tf) or [], TF_MINUTES[tf])


def _zone_id(symbol: str, tf: str, low: float, high: float) -> str:
    precision = 3 if "JPY" in symbol else 5
    return f"{symbol}|{tf}|{low:.{precision}f}|{high:.{precision}f}"


def detect_zone(symbol: str, tf: str, bars: list[Candle]) -> Zone | None:
    window = int(getattr(cfg, "CONSOLIDATION_RANGE_BARS", 14))
    if len(bars) < window + 20:
        return None
    box = bars[-window:]
    av = atr(bars[-(window + 25):], 14)
    if av <= 0:
        return None
    low, high = min(c.low for c in box), max(c.high for c in box)
    width_atr = (high - low) / av
    max_width = float(getattr(cfg, "CONSOLIDATION_MAX_WIDTH_ATR", 3.2))
    min_width = float(getattr(cfg, "CONSOLIDATION_MIN_WIDTH_ATR", 0.65))
    if not min_width <= width_atr <= max_width:
        return None
    path = sum(abs(box[i].close - box[i-1].close) for i in range(1, len(box)))
    efficiency = abs(box[-1].close - box[0].close) / max(path, 1e-12)
    max_eff = float(getattr(cfg, "CONSOLIDATION_MAX_EFFICIENCY", 0.28))
    if efficiency > max_eff:
        return None
    edge = (high - low) * 0.18
    touches_low = len({c.dt for c in box if c.low <= low + edge})
    touches_high = len({c.dt for c in box if c.high >= high - edge})
    min_touches = int(getattr(cfg, "CONSOLIDATION_MIN_EDGE_TOUCHES", 2))
    if min(touches_low, touches_high) < min_touches:
        return None
    # Большинство закрытий должно оставаться внутри центральной части диапазона:
    # так одиночный импульс не маскируется под консолидацию.
    inner_low, inner_high = low + edge * .35, high - edge * .35
    contained = sum(inner_low <= c.close <= inner_high for c in box) / len(box)
    if contained < float(getattr(cfg, "CONSOLIDATION_MIN_CONTAINMENT", 0.72)):
        return None
    compression = max(0, int((max_width - width_atr) * 5))
    touch_pts = min(18, (touches_low + touches_high) * 2)
    eff_pts = min(15, int((max_eff - efficiency) * 45))
    compression_ratio = _compression_ratio(bars, window)
    compression_percentile = _compression_percentile(bars, window)
    max_compression_ratio = float(getattr(cfg, "CONSOLIDATION_MAX_COMPRESSION_RATIO", 0.92))
    if compression_ratio > max_compression_ratio:
        return None
    if compression_percentile > float(getattr(cfg, "CONSOLIDATION_MAX_COMPRESSION_PERCENTILE", 35.0)):
        return None
    compression_pts = min(8, max(0, int((1.0 - compression_ratio) * 25)))
    balance = min(touches_low, touches_high) / max(touches_low, touches_high, 1)
    rejection = sum((c.low <= low + edge and c.close > low + edge*.35) or (c.high >= high-edge and c.close < high-edge*.35) for c in box) / len(box)
    boundary_score = 100.0 * (0.65*balance + 0.35*min(1.0, rejection/.35))
    if boundary_score < float(getattr(cfg, "CONSOLIDATION_MIN_BOUNDARY_SCORE", 55.0)):
        return None
    boundary_pts = min(6, int(max(0.0, boundary_score-50.0)/8.0))
    raw_quality = 52 + compression + touch_pts + eff_pts + compression_pts + boundary_pts
    quality = min(95, raw_quality)
    if quality < int(getattr(cfg, "CONSOLIDATION_MIN_QUALITY", 76)):
        return None
    z = Zone(_zone_id(symbol, tf, low, high), symbol, tf, low, high, quality,
             touches_low, touches_high, width_atr, efficiency, box[-1].dt, box[-1].dt)
    z.compression_ratio = compression_ratio
    z.compression_percentile = compression_percentile
    z.boundary_score = boundary_score
    z.raw_quality = raw_quality
    return z


def _true_range(c: Candle, prev_close: float | None = None) -> float:
    if prev_close is None:
        return max(0.0, c.high - c.low)
    return max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close))


def _compression_ratio(bars: list[Candle], window: int) -> float:
    """Recent ATR versus its preceding baseline; <1 means genuine contraction."""
    if len(bars) < window * 2 + 2:
        return 1.0
    recent = atr(bars[-window:], min(14, max(2, window - 1)))
    baseline = atr(bars[-window * 2:-window], min(14, max(2, window - 1)))
    return recent / baseline if baseline > 0 else 1.0



def _compression_percentile(bars: list[Candle], window: int) -> float:
    """Percentile rank of current ATR among recent rolling ATRs; low = unusually compressed."""
    lookback = int(getattr(cfg, "CONSOLIDATION_COMPRESSION_PERCENTILE_LOOKBACK", 100))
    period = min(14, max(2, window - 1))
    if len(bars) < max(window*2, period+lookback//2):
        return 0.0  # insufficient history: do not veto otherwise valid legacy behaviour
    start=max(period+1, len(bars)-lookback)
    vals=[]
    for end in range(start, len(bars)+1):
        v=atr(bars[max(0,end-window):end], period)
        if v>0: vals.append(v)
    if len(vals)<10: return 0.0
    cur=vals[-1]
    return 100.0*sum(v <= cur for v in vals)/len(vals)

def _age_in_tf_bars(zone: Zone, bars: list[Candle]) -> int:
    # Stage69 F69-1: зона, которую сканер снова подтвердил, не «стареет» с момента
    # первого обнаружения — иначе выход из длинного флэта всегда отсекался.
    anchor = zone.created_dt
    if getattr(cfg, "STAGE69_CZ_AGE_FROM_LAST_SEEN", True) and zone.seen_dt:
        anchor = max(anchor, zone.seen_dt)
    return sum(1 for c in bars if c.dt > anchor)


def _hour_key(dt: str) -> str:
    return f"{dt[:13]}:00:00" if len(dt) >= 13 else dt


def _disarm(zone: Zone) -> None:
    zone.armed_side = ""; zone.armed_dt = ""; zone.armed_price = 0.0
    zone.armed_hour = ""; zone.armed_body_ratio = 0.0; zone.armed_expansion = 0.0

def _track_failed_breakout_reclaim(zone: Zone, bars: list[Candle], buffer: float) -> None:
    """Record fast failed excursions/reclaims as internal evidence; never emits a separate alert."""
    if len(bars)<3: return
    a,b=bars[-2],bars[-1]
    max_reclaim=int(getattr(cfg,"CONSOLIDATION_FAILED_RECLAIM_MAX_BARS",2))
    # closed excursion outside followed immediately by close back inside; current pair covers <=1 bar,
    # state fields preserve the event for later scoring/diagnostics.
    if a.close > zone.high+buffer and b.close <= zone.high:
        zone.failed_breakouts += 1; zone.failed_breakout_side="LONG"; zone.failed_breakout_dt=a.dt; zone.failed_reclaim_dt=b.dt
    elif a.close < zone.low-buffer and b.close >= zone.low:
        zone.failed_breakouts += 1; zone.failed_breakout_side="SHORT"; zone.failed_breakout_dt=a.dt; zone.failed_reclaim_dt=b.dt


def _closed_h1_break_confirm(zone: Zone, by_tf: dict, wanted: int, buffer: float, hour: str = "") -> bool:
    """Primary alert confirmation: a CLOSED H1 candle must accept outside the box."""
    h1 = _bars(by_tf, "H1")
    if len(h1) < 20:
        return False
    cur = h1[-1]
    if cur.dt <= zone.created_dt:
        return False
    if hour and cur.dt != hour:
        return False
    if wanted > 0:
        return cur.close > zone.high + buffer and cur.close > cur.open and _bias("H1", h1) == wanted
    return cur.close < zone.low - buffer and cur.close < cur.open and _bias("H1", h1) == wanted


def _bias(tf: str, bars: list[Candle]) -> int:
    view = analyze_tf(tf, tf, bars) if len(bars) >= 20 else None
    return view.bias if view else 0


def _event_id(zone: Zone) -> str:
    """Stable identity of one confirmed market event; exit price is deliberately excluded."""
    raw = f"CONSOLIDATION|{zone.zone_id}|{zone.breakout_side}|{zone.breakout_dt}|{zone.reset_epoch}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _refresh_broken_state(zone: Zone, by_tf: dict) -> None:
    """Re-arm a broken zone only after a real re-entry, never because the rolling box moved."""
    if not zone.breakout_sent:
        return
    bars = _bars(by_tf, "M15")
    if len(bars) < 2:
        return
    # Two closed M15 candles back inside the original box are a deliberate reset.
    inside = all(zone.low <= c.close <= zone.high for c in bars[-2:])
    if inside and getattr(cfg, "STAGE69_CZ_REARM_H1_INSIDE", True):
        # Stage69 F69-4: две M15 внутри — обычный ретест границы после выхода.
        # Выход считается несостоявшимся, только когда H1 после него закрылась
        # обратно в коробке.
        h1 = _bars(by_tf, "H1")
        out_hour = _hour_key(zone.breakout_dt)
        inside = any(c.dt >= out_hour and zone.low <= c.close <= zone.high for c in h1[-48:])
    if inside:
        zone.breakout_sent = False
        zone.breakout_side = ""
        zone.breakout_dt = ""
        zone.breakout_price = 0.0
        zone.reset_epoch += 1
        zone.last_dt = bars[-1].dt



def _liquidity_lifecycle(zone: Zone, by_tf: dict, wanted: int):
    """Recognise the ICT box lifecycle without creating a new signal family.

    LONG: EQL/SSL-like lower-edge sweep -> close back in box -> retest/hold -> upper expansion.
    SHORT mirrors this from EQH/BSL at the upper edge. Only CLOSED M15 candles are used.
    The box edge itself is treated as the local EQH/EQL pool; liquidity_map remains the
    authoritative map for broader external pools.
    """
    bars = _bars(by_tf, "M15")
    if len(bars) < 8:
        return None
    av = atr(bars, 14) or max(zone.high-zone.low, 1e-12)
    tol = av * float(getattr(cfg, "CONSOLIDATION_LIQUIDITY_EDGE_TOL_ATR", 0.12))
    lookback = bars[-int(getattr(cfg, "CONSOLIDATION_LIQUIDITY_LOOKBACK_M15", 24)):]
    # exclude the current breakout candle; lifecycle must pre-exist expansion
    hist = lookback[:-1]
    if wanted > 0:
        sweeps=[(i,c) for i,c in enumerate(hist) if c.low < zone.low-tol and c.close > zone.low]
        source="EQL/SSL нижней границы"
    else:
        sweeps=[(i,c) for i,c in enumerate(hist) if c.high > zone.high+tol and c.close < zone.high]
        source="EQH/BSL верхней границы"
    if not sweeps:
        return None
    si, sw = sweeps[-1]
    after=hist[si+1:]
    if not after:
        return None
    # Reclaim is already encoded by sweep candle close; require a later closed candle
    # to hold/retest the swept edge instead of treating the wick itself as confirmation.
    if wanted > 0:
        retests=[c for c in after if c.low <= zone.low+tol and c.close >= zone.low]
        sweep_price=sw.low
    else:
        retests=[c for c in after if c.high >= zone.high-tol and c.close <= zone.high]
        sweep_price=sw.high
    if not retests:
        return None
    return {"source":source,"sweep_price":sweep_price,"reclaim_dt":sw.dt,"retest_dt":retests[-1].dt}

def detect_breakout(zone: Zone, by_tf: dict, strength: dict[str, float]) -> bool:
    bars = _bars(by_tf, "M15")
    if len(bars) < 20:
        return False
    _refresh_broken_state(zone, by_tf)
    if zone.breakout_sent:
        return False
    prev, cur = bars[-2], bars[-1]
    if cur.dt <= zone.created_dt or cur.dt == zone.last_dt:
        return False
    zone.last_dt = cur.dt
    av = atr(bars, 14) or max(zone.high-zone.low, 1e-12)
    buffer = av * float(getattr(cfg, "CONSOLIDATION_BREAK_BUFFER_ATR", 0.08))
    _track_failed_breakout_reclaim(zone, bars, buffer)
    zone.age_bars = _age_in_tf_bars(zone, bars)
    max_age = int(getattr(cfg, "CONSOLIDATION_MAX_AGE_M15_BARS", 96))
    if zone.age_bars > max_age:
        _disarm(zone)
        return False
    armed_mode = bool(getattr(cfg, "STAGE69_CZ_ARMED_H1_CONFIRM", True))
    h1_buffer = av * float(getattr(cfg, "CONSOLIDATION_H1_BREAK_BUFFER_ATR", 0.04))
    if armed_mode and zone.armed_side:
        # Stage69 F69-2: M15-выход уже найден раньше в этом часе; решает закрытие
        # именно этой H1. Новые M15 не создают второй выход.
        side = zone.armed_side; wanted = 1 if side == "LONG" else -1
        h1 = _bars(by_tf, "H1")
        last_h1 = h1[-1].dt if h1 else ""
        if last_h1 < zone.armed_hour:
            return False
        if last_h1 != zone.armed_hour or not _closed_h1_break_confirm(zone, by_tf, wanted, h1_buffer, zone.armed_hour):
            _disarm(zone)
            return False
        cross_dt, cross_price = zone.armed_dt, zone.armed_price
        body_ratio, expansion_ratio = zone.armed_body_ratio, zone.armed_expansion
        _disarm(zone)
    else:
        body = abs(cur.close-cur.open) / max(av, 1e-12)
        if body < float(getattr(cfg, "CONSOLIDATION_BREAK_MIN_BODY_ATR", 0.35)):
            return False
        if prev.close <= zone.high + buffer and cur.close > zone.high + buffer and cur.close > cur.open:
            side, wanted = "LONG", 1
        elif prev.close >= zone.low - buffer and cur.close < zone.low - buffer and cur.close < cur.open:
            side, wanted = "SHORT", -1
        else:
            return False
        candle_range = max(cur.high - cur.low, 1e-12)
        body_ratio = abs(cur.close - cur.open) / candle_range
        if body_ratio < float(getattr(cfg, "CONSOLIDATION_BREAK_MIN_BODY_RATIO", 0.60)):
            return False
        prev_trs = [_true_range(bars[i], bars[i-1].close) for i in range(max(1, len(bars)-9), len(bars)-1)]
        baseline_tr = sum(prev_trs) / len(prev_trs) if prev_trs else av
        expansion_ratio = _true_range(cur, prev.close) / max(baseline_tr, 1e-12)
        if expansion_ratio < float(getattr(cfg, "CONSOLIDATION_BREAK_MIN_EXPANSION_RATIO", 1.15)):
            return False
        cross_dt, cross_price = cur.dt, cur.close
        # M15 is the early detector only. The actual alert requires acceptance by a CLOSED H1 candle.
        hour = _hour_key(cur.dt)
        h1 = _bars(by_tf, "H1")
        if armed_mode and (not h1 or h1[-1].dt < hour):
            # Своя H1 ещё не закрыта: запоминаем выход и ждём её закрытия.
            zone.armed_side = side; zone.armed_dt = cur.dt; zone.armed_price = cur.close
            zone.armed_hour = hour; zone.armed_body_ratio = body_ratio
            zone.armed_expansion = expansion_ratio
            return False
        if not _closed_h1_break_confirm(zone, by_tf, wanted, h1_buffer):
            return False
    confirms = 0
    for tf in ("H1", "M15", "M5"):
        tb = _bars(by_tf, tf)
        if len(tb) >= 20 and _bias(tf, tb) == wanted:
            confirms += 1
    if confirms < 2:
        return False
    base, quote = split_pair(zone.symbol)
    gap = strength.get(base, 0.0) - strength.get(quote, 0.0)
    need = float(getattr(cfg, "CONSOLIDATION_MIN_STRENGTH_GAP", 0.05))
    if not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True) and ((wanted > 0 and gap < need) or (wanted < 0 and gap > -need)):
        return False
    zone.expansion_ratio = expansion_ratio
    zone.breakout_body_ratio = body_ratio
    lifecycle = _liquidity_lifecycle(zone, by_tf, wanted)
    on_success = bool(getattr(cfg, "STAGE69_CZ_QUALITY_ON_SUCCESS", True))
    base_quality, base_raw = zone.quality, zone.raw_quality
    if lifecycle:
        zone.liquidity_lifecycle = "SWEEP_RECLAIM_RETEST_EXPANSION"
        zone.liquidity_source = lifecycle["source"]
        zone.sweep_price = lifecycle["sweep_price"]
        zone.reclaim_dt = lifecycle["reclaim_dt"]
        zone.retest_dt = lifecycle["retest_dt"]
        bonus = int(getattr(cfg, "CONSOLIDATION_LIQUIDITY_LIFECYCLE_BONUS", 3))
        if zone.raw_quality:
            zone.raw_quality += bonus
        cap = 95 if getattr(cfg, "STAGE29E_CONSOLIDATION_QUALITY_CAP95", True) else 100
        zone.quality = min(cap, zone.quality + bonus)
    else:
        zone.liquidity_lifecycle = "STANDARD_BREAKOUT"
        zone.liquidity_source = ""
        zone.sweep_price = 0.0
        zone.reclaim_dt = ""
        zone.retest_dt = ""
    og = ohlc_movement.guard_event(by_tf, side, zone.quality)
    if not og.get("allow", True):
        if on_success:
            # Stage69 F69-3: отклонённая попытка не меняет качество хранимой зоны.
            zone.quality, zone.raw_quality = base_quality, base_raw
        return False
    cap = 95 if getattr(cfg, "STAGE29E_CONSOLIDATION_QUALITY_CAP95", True) else 100
    zone.quality = min(cap, ohlc_movement.capped_event_quality(og, zone.quality, cap))
    zone.breakout_sent = True
    zone.breakout_side = side
    zone.breakout_dt = cross_dt
    zone.breakout_price = cross_price
    return True


def _price(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def format_message(zone: Zone) -> str:
    message = "\n".join([
        "━━━━━━━━━━━━━━━━━━", "📦 ВЫХОД ИЗ ЗОНЫ КОНСОЛИДАЦИИ", "━━━━━━━━━━━━━━━━━━", "",
        f"Пара: {zone.symbol}", f"Направление: {zone.breakout_side}",
        f"Таймфрейм зоны: {zone.tf}",
        f"Зона: {_price(zone.symbol, zone.low)}–{_price(zone.symbol, zone.high)}",
        f"Касания границ: {zone.touches_low}/{zone.touches_high}",
        f"Ширина: {zone.width_atr:.2f} ATR", f"Качество зоны: {zone.quality}/100",
        "Подтверждение: закрытая H1 + M15/M5 только подтверждение + сила валют",
        *([f"Ликвидность: {zone.liquidity_source}",
           f"Цепочка: SWEEP → ВОЗВРАТ → РЕТЕСТ → ЭКСПАНСИЯ",
           f"Экстремум Sweep: {_price(zone.symbol, zone.sweep_price)}",
           f"Возврат: {zone.reclaim_dt} · ретест: {zone.retest_dt}"]
          if zone.liquidity_lifecycle == "SWEEP_RECLAIM_RETEST_EXPANSION" else []),
        f"Цена выхода: {_price(zone.symbol, zone.breakout_price)}",
        f"Свеча подтверждения: {zone.breakout_dt}", "",
        f"Факт: подтверждённый выход {zone.breakout_side} из ранее зафиксированной зоны консолидации."
    ])

    return quality_observer.register(message, zone.raw_quality or None, zone.quality, "consolidation_zone")

def render_chart(zone: Zone, by_tf: dict) -> io.BytesIO:
    import white_card
    if white_card.native_all():  # Stage120: родной белый график
        bars = _bars(by_tf, "M15")[-int(getattr(cfg, "CONSOLIDATION_CHART_LOOKBACK", 100)):]
        if not bars:
            return None
        # Stage121: breakout_dt — это сама M15, закрывшаяся за зоной (детектор на M15)
        bi = white_card.last_ltf_index(bars, _bars(by_tf, "H1"), zone.breakout_dt, 15) if zone.breakout_dt else len(bars) - 1
        return white_card.candle_chart(
            zone.symbol, bars, "M15",
            zones=[{"low": zone.low, "high": zone.high, "color": white_card.AMBER_T,
                    "label": f"зона консолидации · {zone.tf}"}],
            marks=[white_card.arrow_mark(bars, zone.breakout_side, f"выход → {white_card.ru_side(zone.breakout_side)}", bi)],
            name=f"consolidation_{zone.symbol.replace('/', '')}_{zone.breakout_side}.png")
    from PIL import Image, ImageDraw, ImageFont
    bars = _bars(by_tf, "M15")[-int(getattr(cfg, "CONSOLIDATION_CHART_LOOKBACK", 100)):]
    width, height = 1200, 720
    image = Image.new("RGB", (width, height), "#10131d")
    draw = ImageDraw.Draw(image, "RGBA")
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 23)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17)
    except OSError:
        font, small = ImageFont.load_default(), ImageFont.load_default()
    left, right, top, bottom = 72, 1135, 88, 610
    vals = [v for c in bars for v in (c.low, c.high)] + [zone.low, zone.high, zone.breakout_price]
    pmin, pmax = min(vals), max(vals); pad = max((pmax-pmin)*.08, 1e-6); pmin -= pad; pmax += pad
    def x(i): return left + i/max(1, len(bars)-1)*(right-left)
    def y(p): return bottom-(p-pmin)/max(1e-12, pmax-pmin)*(bottom-top)
    for n in range(6):
        yy = top+n*(bottom-top)/5; draw.line((left, yy, right, yy), fill="#293040", width=1)
    draw.rectangle((left, y(zone.high), right, y(zone.low)), fill="#e6c84a30", outline="#e6c84a", width=3)
    cw = max(3, int((right-left)/max(1, len(bars))*.55))
    for i, c in enumerate(bars):
        xx=x(i); col="#37d67a" if c.close>=c.open else "#ff5c6c"
        draw.line((xx,y(c.high),xx,y(c.low)), fill=col, width=2)
        y1,y2=y(c.open),y(c.close); draw.rectangle((xx-cw/2,min(y1,y2),xx+cw/2,max(y1,y2)+1), fill=col)
    idx = {c.dt:i for i,c in enumerate(bars)}.get(zone.breakout_dt, len(bars)-1)
    ex,ey=x(max(0,idx)),y(zone.breakout_price); col="#42e889" if zone.breakout_side=="LONG" else "#ff6575"
    draw.ellipse((ex-10,ey-10,ex+10,ey+10), fill=col, outline="#ffffff", width=2)
    dy=-95 if zone.breakout_side=="LONG" else 95
    ax,ay=min(right-15,ex+80),max(top+20,min(bottom-20,ey+dy)); draw.line((ex,ey,ax,ay),fill=col,width=5)
    draw.text((left,26), f"{zone.symbol} · CONSOLIDATION ZONE · {zone.breakout_side}", fill="#f1f5fb", font=font)
    draw.text((left+8,y(zone.high)+7), f"ЗОНА КОНСОЛИДАЦИИ · {zone.tf}", fill="#e6c84a", font=small)
    draw.text((max(left,ex-170),max(top,ey-38)), "ПОДТВЕРЖДЁННЫЙ ВЫХОД", fill=col, font=small)
    draw.text((left,657), "Реальные закрытые M15-свечи · снимок зафиксирован в момент сигнала", fill="#aeb7c6", font=small)
    out=io.BytesIO(); out.name=f"consolidation_{zone.symbol.replace('/','')}_{zone.breakout_side}.png"
    image.save(out, format="PNG", optimize=True); out.seek(0); return out


def image_for_alert(text: str) -> io.BytesIO | None:
    card = _PENDING_CARDS.get(text)
    if not card or not getattr(cfg, "CONSOLIDATION_CHART_IMAGES_ENABLED", True): return None
    return render_chart(card[0], card[1])


def process_market(market: dict, strength: dict[str, float]) -> list[str]:
    _PENDING_CARDS.clear(); state=_load()
    if int(state.get("logic_version") or 0) != 2:
        # Keep compatible stored zones, but discard legacy text-hash pending entries:
        # a legacy retry must not resurrect the same breakout after this migration.
        old_zones = state.get("zones") if isinstance(state, dict) else {}
        state={"logic_version":2,"zones":old_zones or {},"pending":{},"bootstrapped":bool((state or {}).get("bootstrapped"))}
    first=not bool(state.get("bootstrapped")); pending=state.setdefault("pending",{})
    if getattr(cfg, "STAGE28_PENDING_TTL_ALL_SOURCES", True):
        expired = []
        stage27a.prune(pending, market, "consolidation_zone", expired)
        for item in expired:
            if isinstance(item, dict):
                stage27a.retire_event(state, item.get('event_id'), item.get('saved_h1', ''))
    stored={}
    for k,v in (state.get("zones") or {}).items():
        if isinstance(v,dict):
            try: stored[k]=Zone(**v)
            except TypeError:
                allowed={f.name for f in __import__('dataclasses').fields(Zone)}
                stored[k]=Zone(**{x:y for x,y in v.items() if x in allowed})
    messages=[]
    for event_id,item in list(pending.items()):
        raw=item.get("zone") if isinstance(item,dict) else None
        if not isinstance(raw,dict): pending.pop(event_id,None); continue
        z=Zone(**raw); text=stage27a.stamp(format_message(z), item.get("saved_h1", "")); messages.append(text)
        _PENDING_CARDS[text]=(z, freeze_by_tf(market.get(z.symbol) or {}))
    for symbol in cfg.PAIRS:
        try:
            by_tf=market.get(symbol) or {}
            # Broken zones remain authoritative and are allowed to reset only after
            # two closed M15 candles re-enter the original box.
            for z in [z for z in stored.values() if z.symbol==symbol]:
                _refresh_broken_state(z, by_tf)
            fired=[z for z in stored.values() if z.symbol==symbol and not z.breakout_sent
                   and detect_breakout(z, by_tf, strength)]
            if getattr(cfg, "STAGE69_CZ_ONE_CARD_PER_EXIT", True) and len(fired) > 1:
                # Stage69 F69-5: перекрывающиеся коробки одного и того же выхода —
                # одна карточка; остальные зоны помечены пробитыми без отправки.
                best={}
                for z in fired:
                    key=(z.breakout_side, z.breakout_dt)
                    if key not in best or (TF_RANK[z.tf], z.quality) > (TF_RANK[best[key].tf], best[key].quality):
                        best[key]=z
                fired=list(best.values())
            for z in fired:
                if not first:
                    saved_h1=stage27a.closed_h1_iso(by_tf)
                    text=stage27a.stamp(format_message(z), saved_h1); event_id=_event_id(z)
                    if (event_id not in pending
                            and not stage27a.is_retired_event(state, event_id)):
                        pending[event_id]={"event_id":event_id,"zone":asdict(z),"saved_h1":saved_h1}
                        messages.append(text); _PENDING_CARDS[text]=(z,freeze_by_tf(by_tf))
            candidates=[]
            for tf in SCAN_TFS:
                z=detect_zone(symbol,tf,_bars(by_tf,tf))
                if z: candidates.append(z)
            if candidates:
                z=max(candidates,key=lambda q:(TF_RANK[q.tf],q.quality))
                # Match against BOTH active and already-broken zones. A rolling-window
                # boundary drift is still the same market box and cannot create a new event.
                same=next((q for q in stored.values() if q.symbol==symbol and q.tf==z.tf and
                           abs(q.low-z.low)<=max(q.high-q.low,z.high-z.low,1e-12)*.30 and
                           abs(q.high-z.high)<=max(q.high-q.low,z.high-z.low,1e-12)*.30),None)
                if same:
                    same.seen_dt = max(same.seen_dt or same.created_dt, z.created_dt)
                    if not same.breakout_sent and not same.armed_side:
                        same.low=z.low; same.high=z.high; same.quality=max(same.quality,z.quality)
                        same.touches_low=z.touches_low; same.touches_high=z.touches_high
                        same.width_atr=z.width_atr; same.efficiency=z.efficiency
                        same.compression_ratio=z.compression_ratio; same.compression_percentile=z.compression_percentile
                        same.boundary_score=max(same.boundary_score,z.boundary_score)
                    same.last_dt=max(same.last_dt, z.last_dt)
                else:
                    z.seen_dt = z.created_dt
                    stored[z.zone_id]=z
        except Exception:
            log.exception("Consolidation Zone %s",symbol)
    state["bootstrapped"]=True
    zones=sorted(stored.values(),key=lambda z:z.created_dt)[-250:]
    state["zones"]={z.zone_id:asdict(z) for z in zones}; _save(state); return list(dict.fromkeys(messages))


def event_id_for_alert(text: str) -> str:
    state=_load()
    for event_id,item in (state.get("pending") or {}).items():
        raw=item.get("zone") if isinstance(item,dict) else None
        if isinstance(raw,dict):
            try:
                if stage27a.stamp(format_message(Zone(**raw)), item.get("saved_h1", "")) == text:
                    return str(item.get("event_id") or event_id)
            except Exception:
                continue
    return ""


def mark_delivered(text: str) -> bool:
    state=_load(); event_id=event_id_for_alert(text)
    if not event_id or event_id not in (state.get("pending") or {}): return False
    state["pending"].pop(event_id,None); _save(state); _PENDING_CARDS.pop(text,None); return True
