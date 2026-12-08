from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import config as cfg


@dataclass
class Candle:
    dt: str
    open: float
    high: float
    low: float
    close: float
    # Optional provider volume. Physical FX from Twelve Data normally has no volume;
    # keep None rather than manufacturing tick/exchange volume.
    volume: float | None = None


class SeriesByTF(dict):
    """Ordinary ``{tf: [Candle, ...]}`` mapping of ONE pair plus provenance.

    ``request_started_by_tf[tf]`` is the epoch when the provider request for
    that series started. A bar whose close is later than that moment was
    still forming when downloaded (see patterns.final_by_tf). Behaves exactly
    like a dict for every existing consumer.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.request_started_by_tf: dict[str, float] = {}


@dataclass
class Swing:
    index: int
    price: float
    kind: str
    # The newest swing of a ZigZag is still extendable: a later, more extreme
    # pivot of the same kind replaces it. Every earlier swing is final.
    # Default True keeps every existing constructor call unchanged.
    final: bool = True


@dataclass
class FVG:
    kind: str
    top: float
    bottom: float
    dt: str
    # Index of the third (confirming) candle inside the list passed to
    # ``find_fvgs``; -1 when unknown. Needed to check later fills causally.
    index: int = -1


@dataclass
class TfView:
    key: str
    label: str
    last: float
    structure: str
    phase: str
    adx: float
    bias: int  # +1 вверх, -1 вниз, 0 нейтрально
    nearby_fvg: Optional[FVG]


@dataclass
class PairStack:
    symbol: str
    last: float
    strength_gap: float
    views: dict[str, TfView]
    htf_bias: int
    ltf_bias: int


def _sma(values: list[float], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= period:
            s -= values[i - period]
        if i >= period - 1:
            out[i] = s / period
    return out


def _ema(values: list[float], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    k = 2 / (period + 1)
    sma = _sma(values, period)
    started = False
    prev = 0.0
    for i, v in enumerate(values):
        if not started:
            if sma[i] is None:
                continue
            prev = sma[i]
            out[i] = prev
            started = True
        else:
            prev = v * k + prev * (1 - k)
            out[i] = prev
    return out


def _true_range(candles: list[Candle]) -> list[float]:
    tr = [candles[0].high - candles[0].low]
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        tr.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
    return tr


def atr(candles: list[Candle], period: int = 14) -> float:
    tr = _true_range(candles)
    a = _sma(tr, period)
    return a[-1] or tr[-1]


def adx(candles: list[Candle], period: int = 14) -> float:
    if len(candles) < period + 2:
        return 0.0
    plus_dm, minus_dm, tr = [], [], []
    for i in range(1, len(candles)):
        up = candles[i].high - candles[i - 1].high
        down = candles[i - 1].low - candles[i].low
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
        c, p = candles[i], candles[i - 1]
        tr.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))

    def wilder(vals: list[float]) -> list[float]:
        out = []
        s = sum(vals[:period])
        out.append(s)
        for v in vals[period:]:
            s = s - s / period + v
            out.append(s)
        return out

    if len(tr) < period:
        return 0.0
    atr_w = wilder(tr)
    pdi = [100 * a / b if b else 0 for a, b in zip(wilder(plus_dm), atr_w)]
    mdi = [100 * a / b if b else 0 for a, b in zip(wilder(minus_dm), atr_w)]
    dx = [100 * abs(a - b) / (a + b) if (a + b) else 0 for a, b in zip(pdi, mdi)]
    if len(dx) < period:
        return dx[-1] if dx else 0.0
    adx_vals = wilder(dx)
    return adx_vals[-1] / period


def swing_character(candles: list[Candle], tf: str) -> dict | None:
    """HH/HL vs LH/LL по тем же ZigZag-свингам, что использует сканер."""
    import config as _cfg
    if len(candles) < 20:
        return None
    pct = float((_cfg.ZIGZAG_PCT or {}).get(tf, 0.18))
    min_bars = int(getattr(_cfg, "ZIGZAG_MIN_BARS", 3))
    swings = zigzag(candles, pct, min_bars)
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return None
    last_high, prev_high = highs[-1].price, highs[-2].price
    last_low, prev_low = lows[-1].price, lows[-2].price
    # An exactly equal extreme is neither higher nor lower (same rule as the
    # ZigZag scanner's EQH/EQL since stage 15): EQH + LL or HH + EQL is not a
    # confirmed trend, otherwise BOS/CHoCH/MSS saw a trend ZigZag called 0.
    bullish = last_high > prev_high and last_low > prev_low
    bearish = last_high < prev_high and last_low < prev_low
    # Stage51: the protected swing must be CONFIRMED. The newest ZigZag swing
    # is still extendable (final=False): during a pullback after HH it is the
    # moving bottom of that pullback, not the low that produced the BOS. Using
    # it made ~49% of MSS levels identical to the CHoCH (internal) level and
    # let the level slide with the pullback.  Take the last FINAL swing.
    if getattr(_cfg, "STAGE51_PROTECTED_SWING_FINAL_ONLY", True):
        final_lows = [s for s in lows if s.final]
        final_highs = [s for s in highs if s.final]
        protected_low_price = final_lows[-1].price if final_lows else None
        protected_high_price = final_highs[-1].price if final_highs else None
    else:
        protected_low_price, protected_high_price = last_low, last_high
    return {
        "prior_bearish": bearish,
        "prior_bullish": bullish,
        "last_high": float(last_high),
        "last_low": float(last_low),
        # Protected swing belongs to the already established structure:
        # bullish HH/HL protects the latest confirmed HL; bearish LH/LL
        # protects the latest confirmed LH.  It is context, not a new signal.
        "protected_low": (float(protected_low_price)
                          if bullish and protected_low_price is not None else None),
        "protected_high": (float(protected_high_price)
                           if bearish and protected_high_price is not None else None),
    }


def already_closed_beyond(pre: list[Candle], level: float, side: int, buffer: float,
                          fallback_bars: int = 5) -> bool:
    """Stage53: was ``level`` already broken by a CLOSE before the current bar?

    A ZigZag swing above/below the break bar is registered only after
    ``ZIGZAG_MIN_BARS`` closed bars, so for 3–4 bars after a real MSS/CHOCH
    the structure still looks «bearish» with the same protected level and
    every further displacement close was reported as a NEW break (35% of MSS
    on a random walk were such repeats). The break belongs to the FIRST close.
    The search starts after the bar that printed the level (its own high/low);
    if that bar is not found, the last ``fallback_bars`` closed bars are used.
    """
    if not pre or side not in (-1, 1):
        return False
    tol = abs(float(level)) * 1e-9
    start = None
    for i in range(len(pre) - 1, -1, -1):
        extreme = pre[i].high if side > 0 else pre[i].low
        if abs(float(extreme) - float(level)) <= tol:
            start = i + 1
            break
    if start is None:
        start = max(0, len(pre) - int(fallback_bars))
    for bar in pre[start:]:
        if side > 0 and bar.close > level + buffer:
            return True
        if side < 0 and bar.close < level - buffer:
            return True
    return False


def zigzag(candles: list[Candle], pct: float, min_bars: int, scale: float = 1.0) -> list[Swing]:
    """Подтверждённые экстремумы без использования незакрытых будущих свечей.

    Старый алгоритм начинал поиск от первой свечи выборки и на спокойном рынке
    мог месяцами не завершать первый разворот. Теперь сначала находятся локальные
    pivot-точки, после чего шум фильтруется адаптивным порогом процент + ATR.

    ``scale`` — множитель ансамбля (быстрый/базовый/медленный). Он масштабирует
    и процентную часть, и пол ATR, иначе при доминировании ATR три масштаба
    схлопываются в один и тот же набор точек.
    """
    pivot_bars = max(2, int(min_bars))
    if len(candles) < pivot_bars * 2 + 8:
        return []
    candidates: list[Swing] = []
    for i in range(pivot_bars, len(candles) - pivot_bars):
        area = candles[i-pivot_bars:i+pivot_bars+1]
        high = candles[i].high >= max(c.high for c in area)
        low = candles[i].low <= min(c.low for c in area)
        # Редкая внешняя свеча может быть одновременно high и low. Берём ту
        # сторону, которая дальше от середины соседнего диапазона.
        if high and low:
            neighbour_mid = (max(c.high for c in area if c is not candles[i]) + min(c.low for c in area if c is not candles[i])) / 2
            up_reach = abs(candles[i].high-neighbour_mid)
            down_reach = abs(candles[i].low-neighbour_mid)
            # Float noise (~1e-16) must not decide a tie differently for the
            # market and its mirror; 1e-9 of price is far below one pip.
            if abs(up_reach - down_reach) <= abs(candles[i].close) * 1e-9:
                # Exact tie used to always pick the high (bearish bias). The
                # extreme printed LAST inside the bar is the high for a bullish
                # body and the low for a bearish one; a doji stays ambiguous.
                high = candles[i].close > candles[i].open
                low = candles[i].close < candles[i].open
            else:
                high = up_reach > down_reach
                low = not high
        if high:
            candidates.append(Swing(i, candles[i].high, "high"))
        elif low:
            candidates.append(Swing(i, candles[i].low, "low"))
    if not candidates:
        return []

    factor = float(getattr(cfg, "ZIGZAG_ADAPTIVE_PCT_FACTOR", 0.55))
    atr_factor = float(getattr(cfg, "ZIGZAG_MIN_MOVE_ATR", 0.55))
    scale = max(0.35, float(scale or 1.0))
    pct_value = max(float(pct), 0.01) / 100.0

    # Causal threshold: each candidate is judged with the ATR(14) and close
    # known on its CONFIRMATION bar (i + pivot_bars). The old single
    # threshold used the newest close and the ATR of the whole window, so one
    # new bar could retroactively erase or add swings months back (repaint),
    # which then flipped HH/HL structure and bias for every consumer.
    tr = _true_range(candles)
    atr_at = _sma(tr, 14)

    def need_at(point: Swing) -> float:
        confirm = min(len(candles) - 1, point.index + pivot_bars)
        av = atr_at[confirm] if len(candles) >= 15 and atr_at[confirm] is not None else 0.0
        pct_part = candles[confirm].close * pct_value
        return max(pct_part * factor, av * atr_factor) * scale

    def normalize(mult: float) -> list[Swing]:
        out: list[Swing] = []
        for point in candidates:
            if not out:
                out.append(point)
                continue
            last = out[-1]
            if point.kind == last.kind:
                more_extreme = point.price > last.price if point.kind == "high" else point.price < last.price
                if more_extreme:
                    out[-1] = point
                continue
            if abs(point.price - last.price) >= need_at(point) * mult:
                out.append(point)
        return out

    swings = normalize(1.0)
    if len(swings) < 4 and getattr(cfg, "ZIGZAG_QUIET_FALLBACK_ENABLED", False):
        # Legacy quiet-market fallback (off by default). Switching between the
        # 0.65 and 1.0 chains is NOT causal: the bar on which the 1.0 chain
        # reaches its 4th swing replaces the whole 0.65 chain (seen: 9 swings
        # -> 4), i.e. history is repainted. A quiet window honestly has fewer
        # swings; bias_of() then uses the EMA/ADX phase.
        swings = normalize(0.65)
    swings = _snap_to_leg_extremes(candles, swings, len(candles) - pivot_bars)
    swings = swings[-12:]
    if swings:
        last = swings[-1]
        swings[-1] = Swing(last.index, last.price, last.kind, final=False)
    return swings


def _snap_to_leg_extremes(candles: list[Candle], swings: list[Swing], confirmed_end: int) -> list[Swing]:
    """Each swing must be the true extreme of its own leg.

    A ±N pivot test can mask the real top/bottom of a leg: when an outside bar
    or a fast V reversal within N bars carries a higher high (lower low) that
    belongs to the NEIGHBOUR swing, the real extreme of this leg is not a
    pivot and a lower point was kept instead (seen: a swing high 12 pips below
    the actual high between its two lows).  HH/LH labels, protected swings and
    MSS levels then used a wrong price.

    The search is strictly between the two neighbour swings (never their own
    bars, whose in-bar order is unknown) and, for the newest swing, only over
    bars already confirmed by ``pivot_bars`` closed bars to the right - the
    same causal horizon as the pivot candidates, so no future bar is read.
    Moving a swing only makes it more extreme, so alternation and the
    minimum-move threshold to both neighbours still hold.
    """
    if len(swings) < 2:
        return swings
    out = list(swings)
    for k, point in enumerate(out):
        left = out[k - 1].index if k > 0 else point.index - 1
        right = out[k + 1].index if k + 1 < len(out) else confirmed_end
        best_i, best_p = point.index, point.price
        for j in range(left + 1, min(right, len(candles))):
            value = candles[j].high if point.kind == "high" else candles[j].low
            if (value > best_p) if point.kind == "high" else (value < best_p):
                best_i, best_p = j, value
        if best_i != point.index:
            out[k] = Swing(best_i, best_p, point.kind, point.final)
    return out


def structure_from_swings(swings: list[Swing]) -> str:
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    hh = len(highs) >= 2 and highs[-1].price > highs[-2].price
    lh = len(highs) >= 2 and highs[-1].price < highs[-2].price
    hl = len(lows) >= 2 and lows[-1].price > lows[-2].price
    ll = len(lows) >= 2 and lows[-1].price < lows[-2].price
    if hh and hl:
        return "бычья (HH + HL)"
    if lh and ll:
        return "медвежья (LH + LL)"
    if hh and ll:
        return "расширение / смена"
    if lh and hl:
        return "сужение / сжатие"
    if hh:
        return "Higher High"
    if ll:
        return "Lower Low"
    if hl:
        return "Higher Low"
    if lh:
        return "Lower High"
    return "неясно"


def find_fvgs(candles: list[Candle], last_n: int = 40,
              unfilled_only: bool = False) -> list[FVG]:
    """Three-candle gaps of the last ``last_n`` bars, newest six.

    ``unfilled_only`` drops filled gaps BEFORE the newest-six cut; filtering
    afterwards lost an older open gap whenever the six newest were filled.
    """
    out: list[FVG] = []
    start = max(2, len(candles) - last_n)
    for i in range(start, len(candles)):
        a, c = candles[i - 2], candles[i]
        b = candles[i - 1]
        if a.high < c.low:
            out.append(FVG("bull", c.low, a.high, b.dt, i))
        if a.low > c.high:
            out.append(FVG("bear", a.low, c.high, b.dt, i))
    if unfilled_only:
        out = [g for g in out if not is_fvg_filled(g, candles)]
    return out[-6:]


def is_fvg_filled(gap: FVG, candles: list[Candle]) -> bool:
    """True when a candle AFTER the gap's third bar traded through it fully.

    Bull gap [bottom, top] is filled once a later low reaches ``bottom``;
    bear gap once a later high reaches ``top``. Uses only bars that already
    exist in ``candles`` (closed bars), so it never looks ahead.
    """
    if gap.index < 0:
        return False
    for bar in candles[gap.index + 1:]:
        if gap.kind == "bull" and bar.low <= gap.bottom:
            return True
        if gap.kind == "bear" and bar.high >= gap.top:
            return True
    return False


def nearest_unfilled(fvgs: list[FVG], price: float) -> Optional[FVG]:
    best = None
    best_d = 10**9
    for g in fvgs:
        mid = (g.top + g.bottom) / 2
        if g.bottom <= price <= g.top:
            continue
        d = abs(price - mid)
        if d < best_d:
            best, best_d = g, d
    return best


def _ema_gap_is_flat(fast: float, slow: float, candles: list[Candle]) -> bool:
    """EMA(21)–EMA(50) gap small enough to call the market flat.

    The old fixed 0.08 % of price is not scale-invariant: on D1/W1 it is a
    small fraction of one bar's range (flat almost never fired), on M5 it is
    several bars' range (flat fired on directional drift). The gap is now
    measured in ATR(14) of the SAME timeframe; 0.8 ATR reproduces the old
    0.08 % on a typical EUR/USD H1. PHASE_FLAT_ATR_MULT <= 0 restores 0.08 %.
    """
    mult = float(getattr(cfg, "PHASE_FLAT_ATR_MULT", 0.8))
    if mult <= 0:
        return abs(fast - slow) / slow * 100 < 0.08
    a = atr(candles, cfg.ATR_PERIOD)
    if not a or not math.isfinite(a):
        return abs(fast - slow) / slow * 100 < 0.08
    return abs(fast - slow) < mult * a


def phase(candles: list[Candle]) -> tuple[str, float]:
    closes = [c.close for c in candles]
    fast = _ema(closes, cfg.EMA_FAST)
    slow = _ema(closes, cfg.EMA_SLOW)
    a = adx(candles, cfg.ADX_PERIOD)
    f, s = fast[-1], slow[-1]
    if f is None or s is None:
        return "недостаточно данных", a
    trending = a >= cfg.ADX_TREND
    if trending and f > s:
        return "импульс / тренд вверх", a
    if trending and f < s:
        return "импульс / тренд вниз", a
    if not trending and s and _ema_gap_is_flat(f, s, candles):
        return "флэт / консолидация", a
    if f > s:
        return "коррекция в бычьем контексте", a
    return "коррекция в медвежьем контексте", a


def bias_of(structure: str, ph: str) -> int:
    # ZigZag needs several completed swings and can legitimately be ``неясно``
    # while EMA/ADX already give a usable direction. Do not let the missing
    # ZigZag label erase that confirmed phase direction.
    if "флэт" in ph or structure == "сужение / сжатие":
        return 0
    # Mirror-symmetric: «коррекция в бычьем контексте» counts as up exactly as
    # «коррекция в медвежьем контексте» counts as down (it used to be ignored,
    # which gave every bearish correction a neutral 0 but a bullish one +1).
    up = "быч" in structure or structure in ("Higher High", "Higher Low") or "вверх" in ph or "бычь" in ph
    down = "медвеж" in structure or structure in ("Lower High", "Lower Low") or "вниз" in ph or "медвеж" in ph
    if up and not down:
        return 1
    if down and not up:
        return -1
    if "вверх" in ph:
        return 1
    if "вниз" in ph:
        return -1
    return 0


def split_pair(symbol: str) -> tuple[str, str]:
    base, quote = symbol.split("/")
    return base, quote


def bar_close_utc(opened: datetime, timeframe_minutes: int) -> datetime:
    """Close moment of a bar that opened (by vendor label) at ``opened``.

    Stage79 (C75-6): Twelve Data's D1 bar labelled day X covers
    20:00 UTC of X-1 .. 20:00 UTC of X (checked with /ohlc_timebase on all
    seven pairs, H4 is plain UTC). The label is therefore the END date and the
    bar is final at 20:00 UTC of its label day, not 24 h after midnight.
    Only a midnight-labelled D1 is shifted; anything else keeps open+length.
    Naive datetimes stay naive (treated as UTC), aware ones are returned in UTC.
    """
    minutes = max(1, int(timeframe_minutes or 60))
    if (minutes == 1440 and bool(getattr(cfg, "STAGE79_D1_VENDOR_CLOSE_20UTC", True))):
        u = opened.astimezone(timezone.utc) if opened.tzinfo is not None else opened
        if (u.hour, u.minute, u.second, u.microsecond) == (0, 0, 0, 0):
            return u.replace(hour=int(getattr(cfg, "STAGE79_D1_VENDOR_CLOSE_HOUR_UTC", 20)))
    return opened + timedelta(minutes=minutes)


def bar_open_utc(opened: datetime, timeframe_minutes: int) -> datetime:
    """Real start of a vendor bar (Stage79: D1 labelled X starts 20:00 UTC X-1)."""
    minutes = max(1, int(timeframe_minutes or 60))
    return bar_close_utc(opened, minutes) - timedelta(minutes=minutes)


def closed_candles(candles: list[Candle], timeframe_minutes: int = 60) -> list[Candle]:
    """Return closed candles without blindly deleting a valid last bar.

    Twelve Data may either include or omit the currently forming candle. The
    old ``candles[:-1]`` rule therefore shifted every DXY component back one
    extra hour and made the exact-H1 validation reject the result. ``levels``
    also passes its timeframe length here, so keep this helper shared by every
    scanner.
    """
    if not candles:
        return []
    out = list(candles)
    raw = str(out[-1].dt or "").strip().replace("Z", "+00:00")
    try:
        opened = datetime.fromisoformat(raw)
        # Twelve Data's timezone-naive Forex H1 timestamps are UTC.
        opened = (opened.replace(tzinfo=timezone.utc) if opened.tzinfo is None
                  else opened.astimezone(timezone.utc))
    except (ValueError, TypeError, OverflowError):
        # An unknown timestamp is never evidence of a fully closed last bar.
        return out[:-1] if len(out) >= 2 else []
    minutes = max(1, int(timeframe_minutes or 60))
    if bar_close_utc(opened, minutes) > datetime.now(timezone.utc):
        return out[:-1]
    return out


def _pair_returns_pct(series: dict[str, list[Candle]], lookback: int) -> list[tuple[str, str, float]]:
    edges = []
    for symbol, candles in series.items():
        bars = closed_candles(candles)
        if len(bars) <= lookback:
            continue
        base, quote = split_pair(symbol)
        end = bars[-1].close
        start = bars[-1 - lookback].close
        if start <= 0:
            continue
        edges.append((base, quote, (end / start - 1) * 100))
    return edges


def _solve_linear(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting (8x8, no numpy needed)."""
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        a[col], a[pivot] = a[pivot], a[col]
        p = a[col][col]
        for r in range(n):
            if r != col and a[r][col]:
                f = a[r][col] / p
                for k in range(col, n + 1):
                    a[r][k] -= f * a[col][k]
    return [a[i][n] / a[i][i] for i in range(n)]


def currency_strength(series: dict[str, list[Candle]], lookback: int) -> dict[str, float]:
    """Zero-sum currency scores whose differences equal pair returns.

    Least squares over the pair graph: S[base] - S[quote] ≈ return(pair),
    sum(S) = 0. For the 7 USD majors (a star graph) the fit is exact, so
    S[EUR] - S[USD] is precisely the EUR/USD return. The legacy method
    averaged 7 pairs for USD but used ONE pair for every other currency,
    which added the basket-average USD move to every USD-pair gap
    (EUR/USD could fall while «EUR stronger than USD»). Thresholds keep
    their units (simple % change over ``lookback`` closed H1).
    """
    if str(getattr(cfg, "STRENGTH_METHOD", "usd_star")).lower() == "legacy":
        return _currency_strength_legacy(series, lookback)
    names = list(cfg.CURRENCIES)
    index = {c: i for i, c in enumerate(names)}
    n = len(names)
    lap = [[0.0] * n for _ in range(n)]
    rhs = [0.0] * n
    for base, quote, pct in _pair_returns_pct(series, lookback):
        if base not in index or quote not in index or not math.isfinite(pct):
            continue
        i, j = index[base], index[quote]
        lap[i][i] += 1; lap[j][j] += 1
        lap[i][j] -= 1; lap[j][i] -= 1
        rhs[i] += pct; rhs[j] -= pct
    # 11ᵀ/n pins the overall mean to 0; a tiny ridge keeps currencies with no
    # pair (or a disconnected partial basket) at 0 instead of a singular solve.
    matrix = [[lap[i][j] + 1.0 / n + (1e-9 if i == j else 0.0) for j in range(n)] for i in range(n)]
    solved = _solve_linear(matrix, rhs)
    mean = sum(solved) / n
    return {c: solved[index[c]] - mean for c in names}


def _currency_strength_legacy(series: dict[str, list[Candle]], lookback: int) -> dict[str, float]:
    scores = {c: 0.0 for c in cfg.CURRENCIES}
    counts = {c: 0 for c in cfg.CURRENCIES}
    for symbol, candles in series.items():
        bars = closed_candles(candles)
        if len(bars) <= lookback:
            continue
        base, quote = split_pair(symbol)
        end = bars[-1].close
        start = bars[-1 - lookback].close
        if start <= 0:
            continue
        pct = (end / start - 1) * 100
        scores[base] += pct
        scores[quote] -= pct
        counts[base] += 1
        counts[quote] += 1
    for c in scores:
        if counts[c]:
            scores[c] /= counts[c]
    mean = sum(scores.values()) / len(scores)
    return {c: scores[c] - mean for c in scores}



def currency_strength_dynamics(
    series: dict[str, list[Candle]], symbol: str, lookback: int, samples: int = 4,
) -> dict:
    """Return noise-resistant H1 history of the relative strength gap for a pair.

    The current strength value remains the basket calculation used elsewhere.
    This helper repeats the same calculation on several *closed-candle* endpoints,
    so Navigator can distinguish a persistent change from one isolated jump.
    It is context only: it never vetoes a confirmed module event by itself.
    """
    try:
        base, quote = split_pair(symbol)
    except (TypeError, ValueError):
        return {"gaps": [], "state": "UNKNOWN", "delta": 0.0, "crossed": False}
    n = max(3, int(samples or 4))
    closed = {pair: closed_candles(candles) for pair, candles in (series or {}).items()}
    gaps: list[float] = []
    # Oldest -> newest. All basket members use the same endpoint offset.
    for offset in range(n - 1, -1, -1):
        snapshot = {pair: (bars[:-offset] if offset else bars) for pair, bars in closed.items()}
        strength = currency_strength(snapshot, lookback)
        if base not in strength or quote not in strength:
            continue
        gaps.append(float(strength[base]) - float(strength[quote]))
    if len(gaps) < 3:
        return {"gaps": gaps, "state": "UNKNOWN", "delta": 0.0, "crossed": False}

    noise = float(getattr(cfg, "NAVIGATOR_STRENGTH_DYNAMICS_NOISE", 0.015))
    cross = float(getattr(cfg, "NAVIGATOR_STRENGTH_CROSS_CONFIRM", 0.025))
    diffs = [gaps[i] - gaps[i - 1] for i in range(1, len(gaps))]
    meaningful = [d for d in diffs if abs(d) >= noise]
    delta = gaps[-1] - gaps[0]
    state = "STABLE"
    if len(meaningful) >= 2 and all(d > 0 for d in meaningful[-2:]):
        state = "RISING"
    elif len(meaningful) >= 2 and all(d < 0 for d in meaningful[-2:]):
        state = "FALLING"

    # A risk cross needs persistence: the previous and current samples must both
    # be beyond the opposite side of zero. A single zero-crossing spike is noise.
    crossed = ((gaps[-2] >= cross and gaps[-1] >= cross and gaps[0] <= -cross)
               or (gaps[-2] <= -cross and gaps[-1] <= -cross and gaps[0] >= cross))
    return {"gaps": gaps, "state": state, "delta": delta, "crossed": crossed}

def rank_currencies(strength: dict[str, float]) -> list[tuple[str, float]]:
    return sorted(strength.items(), key=lambda x: x[1], reverse=True)


def market_coverage(market: dict[str, dict[str, list]]) -> dict:
    """Синхронность корзины: все пары и рабочие ТФ должны быть на месте.

    Неполная корзина ломает силу валют (валюта без пары получает 0) и
    даёт ложные 2-из-3 на младших ТФ.
    """
    required_tfs = tuple(getattr(cfg, "MARKET_REQUIRED_TFS", ("H1", "M15", "M5", "H4")))
    min_h1 = int(getattr(cfg, "MARKET_MIN_CLOSED_H1", 26))
    missing: list[str] = []
    short_h1: list[str] = []
    present = 0
    expected = len(cfg.PAIRS) * len(required_tfs)
    for symbol in cfg.PAIRS:
        tfs = market.get(symbol) or {}
        for tf_key in required_tfs:
            candles = tfs.get(tf_key) or []
            if not candles:
                missing.append(f"{symbol}:{tf_key}")
                continue
            present += 1
            if tf_key == "H1":
                closed = closed_candles(candles)
                if len(closed) < min_h1:
                    short_h1.append(f"{symbol}:{len(closed)}")
    coherence = None
    if getattr(cfg, "MARKET_DATA_COHERENCE_ENABLED", True):
        import market_data_coherence
        coherence = market_data_coherence.inspect(market)
    complete = not missing and not short_h1 and (coherence is None or coherence["ok"])
    return {
        "coherence": coherence,
        "coherence_reasons": (coherence or {}).get("reasons", []),
        "complete": complete,
        "present": present,
        "expected": expected,
        "missing": missing,
        "short_h1": short_h1,
    }


def analyze_tf(tf_key: str, label: str, candles: list[Candle]) -> Optional[TfView]:
    if len(candles) < 20:
        return None
    last = candles[-1].close
    pct = cfg.ZIGZAG_PCT.get(tf_key, 0.18)
    swings = zigzag(candles, pct, cfg.ZIGZAG_MIN_BARS)
    struct = structure_from_swings(swings)
    ph, adx_v = phase(candles)
    # «nearest_unfilled» used to skip only a gap containing the current price:
    # a gap fully traded through hours ago was still shown as «Рядом FVG».
    fvgs = find_fvgs(candles, unfilled_only=True)
    # An open gap that price is trading inside is the most relevant one;
    # nearest_unfilled() skips it by design, so it is checked first.
    inside = [g for g in fvgs if g.bottom <= last <= g.top]
    near = inside[-1] if inside else nearest_unfilled(fvgs, last)
    a = atr(candles, cfg.ATR_PERIOD)
    if near and a:
        mid = (near.top + near.bottom) / 2
        if abs(last - mid) > cfg.FVG_NEAR_ATR * a:
            near = None
    return TfView(tf_key, label, last, struct, ph, adx_v, bias_of(struct, ph), near)


def _vote(views: dict[str, TfView], keys: list[str]) -> int:
    votes = [views[k].bias for k in keys if k in views]
    up = sum(1 for v in votes if v > 0)
    down = sum(1 for v in votes if v < 0)
    if up and down:
        return 0
    if up >= cfg.HTF_MIN_AGREE if keys == cfg.HTF_KEYS else up >= cfg.LTF_MIN_AGREE:
        return 1
    if down >= cfg.HTF_MIN_AGREE if keys == cfg.HTF_KEYS else down >= cfg.LTF_MIN_AGREE:
        return -1
    return 0


def build_stack(
    symbol: str,
    by_tf: dict[str, list[Candle]],
    strength: dict[str, float],
) -> Optional[PairStack]:
    views: dict[str, TfView] = {}
    last = 0.0
    tf_minutes = {"W1": 10080, "D1": 1440, "H4": 240, "H1": 60, "M15": 15, "M5": 5}
    for tf in cfg.TIMEFRAMES:
        candles = closed_candles(
            by_tf.get(tf["key"]) or [], tf_minutes.get(tf["key"], 60)
        )
        view = analyze_tf(tf["key"], tf["label"], candles)
        if view:
            views[tf["key"]] = view
            last = view.last
    if len(views) < 2:
        return None
    base, quote = split_pair(symbol)
    gap = strength.get(base, 0) - strength.get(quote, 0)
    return PairStack(
        symbol=symbol,
        last=last,
        strength_gap=gap,
        views=views,
        htf_bias=_vote(views, cfg.HTF_KEYS),
        ltf_bias=_vote(views, cfg.LTF_KEYS),
    )


def decide_signal(stack: PairStack) -> Optional[str]:
    strong = stack.strength_gap >= cfg.PAIR_STRENGTH_MIN
    weak = stack.strength_gap <= -cfg.PAIR_STRENGTH_MIN
    if stack.htf_bias == 0 or stack.ltf_bias == 0:
        return None
    if stack.htf_bias != stack.ltf_bias:
        return None
    # Два старших голоса не должны маскировать противоположную структуру H4.
    if getattr(cfg, "SIGNAL_BLOCK_OPPOSITE_H4_ZIGZAG", True):
        h4 = stack.views.get("H4")
        structural = structure_bias(h4.structure) if h4 else 0
        if structural and structural != stack.htf_bias:
            return None
    if stack.htf_bias > 0 and (strong or getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True)):
        return "LONG"
    if stack.htf_bias < 0 and (weak or getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True)):
        return "SHORT"
    return None


def bias_word(v: int) -> str:
    if v > 0:
        return "вверх"
    if v < 0:
        return "вниз"
    return "нет согласия"


def structure_bias(structure: str) -> int:
    """Направление только структуры, без подмены текущим импульсом/EMA."""
    text = (structure or "").lower()
    if "быч" in text or ("hh" in text and "hl" in text) or "higher high" in text:
        return 1
    if "медвеж" in text or ("lh" in text and "ll" in text) or "lower low" in text:
        return -1
    return 0
