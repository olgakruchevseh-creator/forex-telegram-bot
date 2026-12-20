"""Order Block: импульсный BOS, сохранение зоны и подтверждённый H1-ретест."""
from __future__ import annotations
from score_wording_28d import score_line
from chart_snapshot import freeze_by_tf

import json
import logging
import hashlib
import statistics
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config as cfg
import stage27a_event_integrity as stage27a
import module_evidence_bus
import ohlc_movement
import mitigation_block
import zone_reaction_confirmation as zrc
import choch
import cisd
import mss
import structure_shift_window
from analysis import Candle, analyze_tf, atr, closed_candles, split_pair

log = logging.getLogger("fxbot.order_block")
TF_MINUTES = {"H4": 240, "H1": 60, "M15": 15}
SCAN_TFS = ("H4", "H1")
_LAST_CHART_CARDS: dict[str, tuple[dict, dict]] = {}
_LAST_INVALIDATED: list[dict] = []


@dataclass
class OrderBlock:
    block_id: str
    symbol: str
    tf: str
    side: str
    low: float
    high: float
    bos_level: float
    created_dt: str
    quality: int
    fvg: bool = False
    age: int = 0
    last_dt: str = ""
    last_h1_dt: str = ""
    retest_sent: bool = False
    invalid: bool = False
    invalidation_reason: str = ""
    equilibrium: float = 0.0
    width_atr: float = 0.0
    thrust_atr: float = 0.0
    participation_ratio: float | None = None
    touch_count: int = 0
    first_touch_dt: str = ""
    invalidation_displacement_atr: float = 0.0


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "order_block_state.json"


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


def _bias(tf: str, bars: list[Candle]) -> int:
    view = analyze_tf(tf, tf, bars) if len(bars) >= 20 else None
    return view.bias if view else 0


def _pivots(bars: list[Candle], n: int = 3) -> list[tuple[int, float, str]]:
    out = []
    for i in range(n, len(bars)-n):
        area = bars[i-n:i+n+1]
        if bars[i].high >= max(c.high for c in area):
            out.append((i, bars[i].high, "high"))
        if bars[i].low <= min(c.low for c in area):
            out.append((i, bars[i].low, "low"))
    return out[-16:]


def newest_block(symbol: str, tf: str, bars: list[Candle]) -> OrderBlock | None:
    if len(bars) < 35:
        return None
    prev, current = bars[-2], bars[-1]
    av = atr(bars, 14)
    if av <= 0:
        return None
    pivots = _pivots(bars[:-1], int(getattr(cfg, "ORDER_BLOCK_PIVOT_BARS", 3)))
    highs = [price for _i, price, kind in pivots if kind == "high"]
    lows = [price for _i, price, kind in pivots if kind == "low"]
    buffer = av * float(getattr(cfg, "ORDER_BLOCK_BOS_BUFFER_ATR", .08))
    body = abs(current.close-current.open)
    if body < av * float(getattr(cfg, "ORDER_BLOCK_IMPULSE_BODY_ATR", .75)):
        return None
    side, bos_level = "", 0.0
    if highs and prev.close <= highs[-1]+buffer < current.close and current.close > current.open:
        side, bos_level = "LONG", highs[-1]
    elif lows and prev.close >= lows[-1]-buffer > current.close and current.close < current.open:
        side, bos_level = "SHORT", lows[-1]
    if not side:
        return None

    search = int(getattr(cfg, "ORDER_BLOCK_SEARCH_BACK", 7))
    candidates = bars[max(0, len(bars)-1-search):len(bars)-1]
    opposite = [c for c in candidates if (c.close < c.open if side == "LONG" else c.close > c.open)]
    if not opposite:
        return None
    origin = opposite[-1]
    # Трёхсвечная неэффективность рядом с импульсом повышает качество блока.
    fvg = False
    if len(bars) >= 3:
        fvg = bars[-3].high < current.low if side == "LONG" else bars[-3].low > current.high
    # Geometry/impulse diagnostics. Keep the historical full-candle zone for
    # backward compatibility, but measure its CE (50%), width and actual thrust.
    # This lets ranking prefer precise/fresh blocks without silently changing
    # the established zone definition.
    equilibrium = (origin.low + origin.high) / 2.0
    width_atr = (origin.high - origin.low) / av
    thrust_atr = abs(current.close - origin.close) / av
    min_thrust = float(getattr(cfg, "ORDER_BLOCK_MIN_THRUST_ATR", .90))
    if thrust_atr < min_thrust:
        return None

    # Optional provider-volume participation. Spot FX normally has no centralized
    # volume; when volume is absent we leave this None and award no volume points.
    participation_ratio = None
    vols = [float(c.volume) for c in bars[-22:-2] if getattr(c, "volume", None) is not None and float(c.volume) > 0]
    impulse_vols = [float(c.volume) for c in bars[-2:] if getattr(c, "volume", None) is not None and float(c.volume) > 0]
    if len(vols) >= 8 and impulse_vols:
        baseline = statistics.median(vols)
        if baseline > 0:
            participation_ratio = sum(impulse_vols) / len(impulse_vols) / baseline

    impulse_points = min(9, int(body/av*4))
    thrust_points = min(6, max(0, int((thrust_atr-min_thrust)*3)+2))
    precision_points = 2 if width_atr <= float(getattr(cfg, "ORDER_BLOCK_PRECISE_WIDTH_ATR", .80)) else 0
    volume_points = 0 if participation_ratio is None else min(3, max(0, int((participation_ratio-1.0)*3)))
    quality = min(94, 67 + impulse_points + thrust_points + precision_points + volume_points + (6 if fvg else 0) + (4 if tf == "H4" else 2))
    precision = 3 if "JPY" in symbol else 5
    block_id = f"{symbol}|{tf}|{side}|{origin.dt}|{origin.low:.{precision}f}|{origin.high:.{precision}f}"
    return OrderBlock(
        block_id, symbol, tf, side, origin.low, origin.high, bos_level,
        current.dt, quality, fvg=fvg, last_dt=current.dt, equilibrium=equilibrium,
        width_atr=width_atr, thrust_atr=thrust_atr, participation_ratio=participation_ratio,
    )


def _parse_dt(value: str):
    try:
        out = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return out.replace(tzinfo=None) if out.tzinfo is None else out.astimezone(timezone.utc).replace(tzinfo=None)


def _bar_close(opened: str, minutes: int):
    start = _parse_dt(opened)
    from analysis import bar_close_utc  # Stage79 C75-6
    return bar_close_utc(start, int(minutes)) if start is not None else None


def _strength(block: OrderBlock, strength: dict[str, float]) -> tuple[bool, float]:
    base, quote = split_pair(block.symbol)
    gap = strength.get(base, 0.0)-strength.get(quote, 0.0)
    need = float(getattr(cfg, "ORDER_BLOCK_MIN_STRENGTH_GAP", .05))
    return (gap >= need if block.side == "LONG" else gap <= -need), gap


def confirm_retest(block: OrderBlock, h1: list[Candle], h4: list[Candle], m15: list[Candle], strength: dict[str, float]) -> dict | None:
    if block.retest_sent or block.invalid or len(h1) < 20 or len(h4) < 20 or len(m15) < 20:
        return None
    # M15 may confirm the reaction path, but a primary Order Block alert is
    # released only on a NEW CLOSED H1.  This prevents half-hour/quarter-hour
    # delivery and keeps the project-wide H1-close policy deterministic.
    current = h1[-1]
    confirm_tf = "H1"
    if current.dt <= block.created_dt or current.dt == block.last_h1_dt:
        return None
    # Stage58: created_dt is the OPEN of the impulse bar.  For an H4 block the
    # next three H1 (and its M15) are still inside that impulse candle, so the
    # retest clock and the zone-reaction window must start at its CLOSE.
    created_close = _bar_close(block.created_dt, TF_MINUTES.get(block.tf, 60))
    current_open = _parse_dt(current.dt)
    if (getattr(cfg, "STAGE58_OB_IMPULSE_CLOSE_TIMEBASE", True)
            and created_close is not None and current_open is not None
            and current_open < created_close):
        return None
    block.last_h1_dt = current.dt
    block.last_dt = current.dt
    block.age += 1
    touched_h1 = current.low <= block.high and current.high >= block.low
    if touched_h1:
        block.touch_count += 1
        if not block.first_touch_dt:
            block.first_touch_dt = current.dt
    av = atr(h1, 14)
    if av <= 0:
        return None
    if block.age > int(getattr(cfg, "ORDER_BLOCK_MAX_RETEST_H1_BARS", 24)):
        block.invalid = True
        block.invalidation_reason = "expired"
        return None
    invalid_buffer = av * float(getattr(cfg, "ORDER_BLOCK_INVALIDATION_ATR", .12))
    if block.side == "LONG":
        if current.close < block.low-invalid_buffer:
            block.invalid = True
            block.invalidation_reason = "price_break"
            block.invalidation_displacement_atr = abs(current.close-current.open) / av
            return None
        wanted = 1
    else:
        if current.close > block.high+invalid_buffer:
            block.invalid = True
            block.invalidation_reason = "price_break"
            block.invalidation_displacement_atr = abs(current.close-current.open) / av
            return None
        wanted = -1

    # A raw touch is never enough.  Reuse the shared zone-reaction engine so
    # an OB retest must show either sweep+reclaim or a recovery closure.
    reaction_created = block.created_dt
    if getattr(cfg, "STAGE58_OB_IMPULSE_CLOSE_TIMEBASE", True) and created_close is not None:
        inside = [c.dt for c in m15 if (_parse_dt(c.dt) or created_close) < created_close]
        if inside:
            reaction_created = inside[-1]
    reaction = zrc.confirm_zone_reaction(
        m15, block.low, block.high, block.side, created_dt=reaction_created,
        max_touch_age=int(getattr(cfg, "ORDER_BLOCK_REACTION_MAX_TOUCH_AGE", 3)),
        sweep_lookback=int(getattr(cfg, "ZONE_REACTION_SWEEP_LOOKBACK", 3)),
        reclaim_buffer_atr=float(getattr(cfg, "ZONE_REACTION_RECLAIM_BUFFER_ATR", .03)),
        recovery_body_fraction=float(getattr(cfg, "ZONE_REACTION_RECOVERY_BODY_FRACTION", .50)),
    )
    if not reaction.confirmed:
        return None

    body = abs(current.close-current.open)
    if body < av * float(getattr(cfg, "ORDER_BLOCK_REACTION_BODY_ATR", .30)):
        return None
    # Stage32 A4: only the body SIZE was checked, not its sign. A LONG retest
    # could be released on a large bearish reaction H1. Observe first.
    if (current.close - current.open) * wanted < 0:
        if getattr(cfg, "STAGE32_OB_BODY_DIRECTION_OBSERVE", True):
            log.warning("OB_REACTION_AGAINST_BODY pair=%s side=%s h1=%s body_atr=%.2f",
                        block.symbol, block.side, current.dt, body / av)
        if getattr(cfg, "STAGE32_OB_BODY_DIRECTION_BLOCK", True):
            return None
    # Preserve HTF structure: a local reaction cannot validate an OB while H4
    # has already turned against the original BOS direction.
    if _bias("H4", h4) == -wanted:
        return None

    # LTF delivery/structure confirmation after the zone reaction. CHOCH, CISD
    # and MSS are one correlated structure family: any one may confirm, but they
    # are never counted as three independent votes.
    by_tf_local = {"H4": h4, "H1": h1, "M15": m15}
    if structure_shift_window.enabled() and reaction.touch_dt:
        # Stage84 (F53-2/3/4 recheck): after Stage53 CHoCH/MSS/CISD exist only
        # on the FIRST close through the level.  Asking only the last M15/H1
        # missed a shift printed at :15/:30 after the touch.  Replay every
        # closed M15/H1 from the touch to this H1 close; an opposite shift at
        # or after the last aligned one cancels the confirmation.
        structural, _events = structure_shift_window.confirmed_after(
            by_tf_local, reaction.touch_dt,
            _bar_close(current.dt, 60) or current.dt, wanted)
    else:
        choch_ctx = choch.analyze_symbol(block.symbol, by_tf_local, wanted)
        cisd_ctx = cisd.analyze_symbol(block.symbol, by_tf_local, wanted)
        mss_ctx = mss.analyze_symbol(block.symbol, by_tf_local, wanted)
        structural = [
            name for name, ctx in (("CHOCH", choch_ctx), ("CISD", cisd_ctx), ("MSS", mss_ctx))
            if ctx is not None and getattr(ctx, "alignment", 0) > 0
        ]
    if getattr(cfg, "ORDER_BLOCK_REQUIRE_LTF_STRUCTURE", True) and not structural:
        return None
    # Stage31 audit: price arrives INTO a LONG block by falling (and into a
    # SHORT block by rising), so on the reaction H1 the M15 trend bias is
    # usually still the old one. Demanding M15 bias == side on top of a
    # confirmed CHOCH/CISD/MSS rejected 12 of ~20 real reactions in replay and
    # the module emitted 0 cards. The LTF structure shift above IS the M15
    # confirmation; an explicitly opposite M15 bias is now only a veto when no
    # structure shift exists (or with the legacy strict flag).
    m15_bias = _bias("M15", m15)
    if getattr(cfg, "ORDER_BLOCK_M15_BIAS_STRICT", False):
        if m15_bias != wanted:
            return None
    elif m15_bias == -wanted and not structural:
        return None
    strength_ok, gap = _strength(block, strength)
    if not strength_ok and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True):
        return None
    # Delivery is committed only after Telegram acknowledgement (mark_delivered).
    # Repeated mitigation weakens freshness; do not count it as extra evidence.
    freshness_penalty = max(0, block.touch_count - 1) * int(getattr(cfg, "ORDER_BLOCK_REPEAT_TOUCH_PENALTY", 3))
    quality = min(95, max(0, block.quality + 6 + min(5, int(body/av*3)) + min(4, int(max(0.0, gap * wanted)*25)) - freshness_penalty))
    if block.side == "LONG":
        penetration = max(0.0, min(1.0, (block.high-current.low) / max(block.high-block.low, 1e-12)))
    else:
        penetration = max(0.0, min(1.0, (current.high-block.low) / max(block.high-block.low, 1e-12)))
    return {
        "symbol": block.symbol, "side": block.side, "tf": block.tf,
        "low": block.low, "high": block.high, "bos_level": block.bos_level,
        "close": current.close, "fvg": block.fvg, "gap": gap,
        "quality": quality, "confidence": min(91, quality-4), "confirm_tf": confirm_tf,
        "reaction_path": reaction.path, "structure_confirmations": structural,
        "block_id": block.block_id, "equilibrium": block.equilibrium or (block.low+block.high)/2.0,
        "width_atr": block.width_atr, "thrust_atr": block.thrust_atr,
        "participation_ratio": block.participation_ratio, "touch_count": block.touch_count,
        "penetration": penetration,
    }


def _price(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def format_message(event: dict) -> str:
    module_evidence_bus.publish('ORDER_BLOCK', event)
    fvg = "есть" if event["fvg"] else "не является обязательным"
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", f"🧱 РЕТЕСТ ORDER BLOCK — {event['side']}", "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {event['symbol']}", f"Направление: {event['side']}",
        f"Таймфрейм блока: {event['tf']}",
        f"Зона Order Block: {_price(event['symbol'], event['low'])}–{_price(event['symbol'], event['high'])}",
        f"Пробитый уровень BOS: {_price(event['symbol'], event['bos_level'])}",
        f"50% зоны (CE): {_price(event['symbol'], event.get('equilibrium', (event['low']+event['high'])/2))}",
        f"Импульс от origin до BOS: {event.get('thrust_atr', 0):.2f} ATR · ширина блока {event.get('width_atr', 0):.2f} ATR",
        f"Глубина mitigation: {event.get('penetration', 0)*100:.0f}% · касание №{event.get('touch_count', 1)}",
        f"Цена закрытия H1: {_price(event['symbol'], event['close'])}",
        f"Сопутствующий FVG: {fvg}",
        f"Реакция зоны: {event.get('reaction_path', 'подтверждена')}",
        f"LTF структура: {' / '.join(event.get('structure_confirmations') or [])}",
        "Подтверждение реакции: закрытая H1; M15 только подтверждает реакцию/структуру; H4 не противоречит",
        *( [f"Участие provider-volume: {event['participation_ratio']:.2f}× медианы (контекст, не биржевой FX volume)"] if event.get("participation_ratio") is not None else [] ),
        f"Разница силы валют: {event['gap']:+.2f}",
        f"Качество: {event['quality']}/100", score_line(event['confidence']),
        *( [f"Mitigation Block: подтверждённый контекст · {event['mitigation_block']['tf']} · {event['mitigation_block']['reaction_path']} (то же семейство OB/MB, не отдельный голос)"] if event.get('mitigation_block') else [] ), "",
        f"✅ Факт: после импульсного BOS цена вернулась в Order Block; подтверждены реакция зоны и LTF structural shift ({' / '.join(event.get('structure_confirmations') or [])}) в сторону {event['side']}.",
    ])


def process_market(market: dict, strength: dict[str, float]) -> list[str]:
    global _LAST_INVALIDATED
    _LAST_INVALIDATED = []
    state = _load()
    first = not bool(state.get("bootstrapped"))
    blocks = {k: OrderBlock(**v) for k, v in (state.get("blocks") or {}).items()}
    pending = state.setdefault("pending", {})
    expired_items=[]; stage27a.prune(pending, market, "order_block", expired_items)
    expired_ids={item.get("block_id") for item in expired_items if isinstance(item,dict)}
    for setup in blocks.values():
        if getattr(setup,"block_id",None) in expired_ids: setup.invalid=True
    pending_block_ids = {v.get("block_id") for v in pending.values() if isinstance(v, dict)}
    messages = [v["text"] for v in pending.values() if isinstance(v, dict) and v.get("text")]
    for symbol in cfg.PAIRS:
        try:
            by_tf = market.get(symbol) or {}
            h1, h4, m15 = (_bars(by_tf, tf) for tf in ("H1", "H4", "M15"))
            confirmed = []
            for block in blocks.values():
                if block.symbol != symbol or block.retest_sent or block.invalid or block.block_id in pending_block_ids:
                    continue
                was_invalid = block.invalid
                event = confirm_retest(block, h1, h4, m15, strength)
                if not was_invalid and block.invalid and block.invalidation_reason == "price_break":
                    _LAST_INVALIDATED.append(asdict(block))
                if event:
                    og=ohlc_movement.guard_event(by_tf,event.get('side'),event.get('quality'))
                    if og.get('allow',True):
                        if 'quality' in og: event['quality']=ohlc_movement.capped_event_quality(og,event['quality'],95); event['confidence']=min(event.get('confidence',90),max(0,event['quality']-4))
                        event=mitigation_block.annotate_event(event,by_tf)
                        if (getattr(cfg, 'STAGE28_ORDER_BLOCK_QUALITY_FLOOR', True)
                                and event.get('quality', 0) < int(getattr(cfg, 'ORDER_BLOCK_MIN_EVENT_QUALITY', 74))):
                            continue
                        confirmed.append(event)
            if confirmed and not first:
                best = max(confirmed, key=lambda e: (e["quality"], e["tf"] == "H4"))
                saved_h1=stage27a.closed_h1_iso(by_tf)
                message = stage27a.stamp(format_message(best), saved_h1)
                digest = hashlib.sha256(message.encode()).hexdigest()[:20]
                pending[digest] = {"block_id": best["block_id"], "text": message,"saved_h1":saved_h1}
                pending_block_ids.add(best["block_id"])
                messages.append(message)
                _LAST_CHART_CARDS[message] = (best, freeze_by_tf(by_tf))
            for tf in SCAN_TFS:
                source_bars = h4 if tf == "H4" else h1
                block = newest_block(symbol, tf, source_bars)
                if block and block.block_id not in blocks:
                    blocks[block.block_id] = block
        except Exception:
            log.exception("Order Block %s", symbol)
    state["bootstrapped"] = True
    kept = [b for b in blocks.values() if not b.invalid]
    kept.sort(key=lambda b: b.created_dt)
    state["blocks"] = {b.block_id: asdict(b) for b in kept[-500:]}
    _save(state)
    return messages


def mark_delivered(text: str) -> bool:
    """Commit a confirmed OB only after the exact Telegram card was delivered."""
    state = _load()
    digest = hashlib.sha256((text or "").encode()).hexdigest()[:20]
    item = (state.get("pending") or {}).pop(digest, None)
    if not item:
        return False
    rec = (state.get("blocks") or {}).get(item.get("block_id"))
    if rec:
        rec["retest_sent"] = True
    _save(state)
    _LAST_CHART_CARDS.pop(text, None)
    return True


def pop_invalidated_blocks() -> list[dict]:
    """Return Order Blocks invalidated by a real price break in the latest scan.

    Breaker Block consumes these candidates immediately after Order Block processing.
    Expired blocks are deliberately excluded.
    """
    global _LAST_INVALIDATED
    out = list(_LAST_INVALIDATED)
    _LAST_INVALIDATED = []
    return out


def render_chart(event: dict, by_tf: dict):
    """PNG chart for an already-confirmed Order Block retest.

    Presentation only: this function never changes Order Block signal logic.
    """
    import io
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    tf = event.get("confirm_tf", "M15")
    bars = _bars(by_tf, tf)
    lookback = max(40, int(getattr(cfg, "ORDER_BLOCK_CHART_LOOKBACK", 72)))
    bars = bars[-lookback:]
    if not bars:
        return None

    import white_card
    if white_card.native_on():  # Stage112: белый график, время по Амстердаму
        col = white_card.side_color(event["side"])
        return white_card.candle_chart(
            event["symbol"], bars, tf,
            zones=[{"low": event["low"], "high": event["high"], "color": col,
                    "label": f"Order Block {event['tf']}"}],
            lines=[{"price": event["bos_level"], "color": white_card.BLUE, "label": "BOS"}],
            marks=[white_card.arrow_mark(bars, event["side"], f"ретест {white_card.ru_side(event['side'])}")],
            name=f"order_block_{str(event['symbol']).replace('/', '')}.png")

    fig, ax = plt.subplots(figsize=(10, 5.4))
    for i, c in enumerate(bars):
        ax.vlines(i, c.low, c.high, linewidth=1)
        bottom = min(c.open, c.close)
        height = max(abs(c.close-c.open), max(c.high-c.low, 1e-8)*0.015)
        ax.add_patch(Rectangle((i-.32, bottom), .64, height, fill=False, linewidth=1.1))

    low, high = float(event["low"]), float(event["high"])
    ax.axhspan(low, high, alpha=.12)
    ax.axhline(float(event["bos_level"]), linestyle="--", linewidth=1.2)
    ax.text(len(bars)-1, high, " ORDER BLOCK", ha="right", va="bottom", fontsize=9)
    ax.text(len(bars)-1, float(event["bos_level"]), " BOS", ha="right", va="bottom", fontsize=9)

    # Mark the latest closed confirmation candle.
    idx = len(bars)-1
    y = bars[-1].high if event["side"] == "LONG" else bars[-1].low
    ax.annotate(f"RETEST {event['side']}", (idx, y), xytext=(-55, 18 if event["side"]=="LONG" else -28),
                textcoords="offset points", arrowprops={"arrowstyle": "->"}, fontsize=9)

    ax.set_title(f"{event['symbol']} · ORDER BLOCK · {event['side']} · {event['tf']} → {tf}")
    ax.set_ylabel("Price")
    ax.set_xlabel("Closed candles")
    ax.grid(True, alpha=.2)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


def image_for_alert(text: str):
    """Return chart for the exact emitted Order Block alert, if available."""
    if not getattr(cfg, "ORDER_BLOCK_CHART_IMAGES_ENABLED", True):
        return None
    card = _LAST_CHART_CARDS.pop(text, None)
    if not card:
        return None
    return render_chart(card[0], card[1])
