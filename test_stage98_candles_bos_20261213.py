"""Stage98 (13.12.2026): свечные фигуры со скриншотов + доработка BOS Stage97.

Каждое исправление проверяется в обе стороны: с флагом и в режиме отката.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import config as cfg
import patterns as P
import patterns_history as PH
from analysis import Candle, zigzag
from test_geometry_patterns_stage16_20261124 import _mirror

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _bars(rows):
    return [Candle((T0 + timedelta(hours=i)).isoformat(), *r) for i, r in enumerate(rows)]


def _names(bars):
    return [p.name for p in P.candlestick_patterns("H1", bars)]


def _loose(monkeypatch):
    monkeypatch.setattr(cfg, "PATTERN_MIN_QUALITY", 1)
    monkeypatch.setattr(cfg, "PATTERN_MIN_CONFIDENCE", 1)


def _decline(n=10, px=1.1100):
    rows = []
    for _ in range(n):
        rows.append((px, px + 0.0002, px - 0.0012, px - 0.0010))
        px -= 0.0010
    return rows, px


def _rise(n=10, px=1.1000):
    rows = []
    for _ in range(n):
        rows.append((px, px + 0.0012, px - 0.0002, px + 0.0010))
        px += 0.0010
    return rows, px


# ── 1. Медвежий харами-крест (доджи внутри тела) ─────────────────────────
def _harami_cross_top():
    rows, px = _rise()
    rows.append((px, px + 0.0022, px - 0.0001, px + 0.0020))           # big bull
    rows.append((px + 0.0012, px + 0.0016, px + 0.0006, px + 0.0012))  # doji inside body
    return _bars(rows)


def test_bearish_harami_cross_detected(monkeypatch):
    _loose(monkeypatch)
    bars = _harami_cross_top()
    names = _names(bars)
    assert "Медвежий харами-крест" in names
    assert "Медвежий харами" not in names  # one classification per bar
    assert "Бычий харами-крест" in _names(_mirror(bars))
    monkeypatch.setattr(cfg, "STAGE98_CANDLE_HARAMI_CROSS", False)
    assert not any("харами" in n for n in _names(bars))  # old blind spot


def test_harami_cross_needs_doji_and_inside_body(monkeypatch):
    _loose(monkeypatch)
    bars = _harami_cross_top()
    last = bars[-1]
    # body 30% of its range: not a doji → ordinary harami (bearish candle)
    small = Candle(last.dt, last.open + 0.0002, last.high, last.low, last.open - 0.0001)
    names = _names(bars[:-1] + [small])
    assert "Медвежий харами-крест" not in names and "Медвежий харами" in names
    # doji poking its body above the first body → not inside
    outside = Candle(last.dt, bars[-2].close + 0.0001, bars[-2].close + 0.0004,
                     bars[-2].close - 0.0004, bars[-2].close + 0.0001)
    assert "Медвежий харами-крест" not in _names(bars[:-1] + [outside])


def test_harami_cross_needs_prior_rally(monkeypatch):
    _loose(monkeypatch)
    rows, px = _decline()
    rows.append((px, px + 0.0022, px - 0.0001, px + 0.0020))
    rows.append((px + 0.0012, px + 0.0016, px + 0.0006, px + 0.0012))
    assert "Медвежий харами-крест" not in _names(_bars(rows))


# ── 2. Три внутри вверх / вниз ───────────────────────────────────────────
def _three_inside_up(c_close_off=0.0004):
    rows, px = _decline()
    rows.append((px, px + 0.0001, px - 0.0022, px - 0.0020))                     # a: big bear
    rows.append((px - 0.0016, px - 0.0008, px - 0.0018, px - 0.0010))            # b: inside
    rows.append((px - 0.0010, px + c_close_off + 0.0001, px - 0.0011, px + c_close_off))  # c
    return _bars(rows), px


def test_three_inside_up_and_down(monkeypatch):
    _loose(monkeypatch)
    bars, _ = _three_inside_up()
    assert "Три внутри вверх" in _names(bars)
    assert "Три внутри вниз" in _names(_mirror(bars))
    monkeypatch.setattr(cfg, "STAGE98_CANDLE_THREE_INSIDE", False)
    assert "Три внутри вверх" not in _names(bars)


def test_three_inside_up_needs_close_above_first_open(monkeypatch):
    _loose(monkeypatch)
    # closes above the 2nd candle's high but BELOW the 1st candle's open
    bars, _ = _three_inside_up(c_close_off=-0.0005)
    assert bars[-1].close > bars[-2].high and bars[-1].close < bars[-3].open
    assert "Три внутри вверх" not in _names(bars)


def test_three_inside_history_spans_three_bars():
    bars, _ = _three_inside_up()
    p = P.Pattern("Три внутри вверх", "LONG", "H1", 80, 80, "", 1.0, bars[-1].dt)
    assert PH._formation_start_index("H1", bars, p) == len(bars) - 3


# ── 3. Три чёрные вороны: закрытие у минимума, заметные тела ─────────────
def _crows(lower_shadow=0.0001, body=0.0014):
    """Rally; crow 1 opens AT the last white close (forex: no gap), its high
    stays under that white candle's wick; crows 2-3 open inside the prior body."""
    rows, px = _rise()
    o = px
    for k in range(3):
        c = o - body
        rows.append((o, o + 0.0001, c - lower_shadow, c))
        o = c + 0.0002  # next crow opens inside this crow's body
    return _bars(rows)


def test_three_black_crows_classic(monkeypatch):
    _loose(monkeypatch)
    bars = _crows()
    assert "Три чёрные вороны" in _names(bars)
    assert "Три белых солдата" in _names(_mirror(bars))


def test_crows_after_white_top_candle_not_lost(monkeypatch):
    """Stage97 at-extreme rule dropped this textbook case (top = white wick)."""
    _loose(monkeypatch)
    bars = _crows()
    assert max(x.high for x in bars[-3:]) < bars[-4].high
    monkeypatch.setattr(cfg, "STAGE98_THREE_LINE_EXTREME_WITH_PRIOR", False)
    assert "Три чёрные вороны" not in _names(bars)


def test_crows_must_close_near_low(monkeypatch):
    _loose(monkeypatch)
    # body 0.0014, lower shadow 0.0009 → 39% of range: buyers already defending
    bars = _crows(lower_shadow=0.0009)
    assert "Три чёрные вороны" not in _names(bars)
    monkeypatch.setattr(cfg, "STAGE98_THREE_LINE_STRICT", False)
    assert "Три чёрные вороны" in _names(bars)


def test_crows_need_real_bodies(monkeypatch):
    _loose(monkeypatch)
    monkeypatch.setattr(cfg, "PATTERN_CANDLE_MIN_BODY_ATR", 1.5)
    assert "Три чёрные вороны" not in _names(_crows())


# ── 4. Пинцет снизу: допуск только в ATR ─────────────────────────────────
def test_tweezer_tolerance_is_atr_only(monkeypatch):
    _loose(monkeypatch)
    base, px = _decline(n=18)  # ATR(14) needs 15+ bars

    def build(gap):
        rows = base + [(px, px + 0.0002, px - 0.0020, px - 0.0018),                 # bear
                       (px - 0.0018, px + 0.0040, px - 0.0020 - gap, px + 0.0038)]  # big bull
        return _bars(rows)

    gap = 0.0003
    for _ in range(5):  # gap = 0.14 × the ATR the detector itself sees
        gap = P.atr(build(gap), 14) * 0.14
    bars = build(gap)
    av = P.atr(bars, 14)
    assert 0.10 * av < gap <= max(0.10 * av, P._range(bars[-1]) * .08)
    assert "Пинцет снизу" not in _names(bars)
    monkeypatch.setattr(cfg, "STAGE98_TWEEZER_TOL_ATR", 0.0)              # old max(.10 ATR, 8% range)
    assert "Пинцет снизу" in _names(bars)


# ── 5. BOS: уровень только из подтверждённых свингов ZigZag ──────────────
def _walk(seed, n=700):
    r = random.Random(seed)
    px, out, drift = 1.10, [], 0.0
    for i in range(n):
        if i % 120 == 0:
            drift = r.choice([-1, 1]) * 0.00012
        o = px
        c = o + drift + r.gauss(0, 0.0010)
        h = max(o, c) + abs(r.gauss(0, 0.0004))
        lo = min(o, c) - abs(r.gauss(0, 0.0004))
        out.append(Candle((T0 + timedelta(hours=i)).isoformat(), o, h, lo, c))
        px = c
    return out


def _shallow_nonfinal(win, level):
    """Level is the still-growing newest swing AND price never pulled back a ZigZag leg."""
    pre = win[:-1]
    swings = zigzag(pre, float(cfg.ZIGZAG_PCT.get("H1", 0.18)), int(cfg.ZIGZAG_MIN_BARS))
    av = P.atr(win, 14)
    need = max(pre[-1].close * float(cfg.ZIGZAG_PCT.get("H1", 0.18)) / 100 * cfg.ZIGZAG_ADAPTIVE_PCT_FACTOR,
               av * cfg.ZIGZAG_MIN_MOVE_ATR)
    for s in swings:
        if abs(s.price - level) < 1e-12 and not s.final:
            after = pre[s.index + 1:]
            pulled = (s.price - min(x.low for x in after) if s.kind == "high"
                      else max(x.high for x in after) - s.price) if after else 0.0
            return pulled < need
    return False


def test_bos_never_breaks_a_still_extending_leg(monkeypatch):
    """Seed 7, bar 244: the newest ZigZag low is still extending and price
    never bounced a full leg from it — the close below it is the same
    decline, not a break of structure."""
    _loose(monkeypatch)
    win = _walk(7, 900)[244 - 160:244]
    bos = lambda: [p for p in P.structural_patterns("H1", win) if p.name == "BOS вниз"]
    assert not bos()
    monkeypatch.setattr(cfg, "STAGE98_BOS_FINAL_SWING", False)
    old = bos()
    assert old and _shallow_nonfinal(win, old[0].level)


def test_bos_new_rule_has_no_same_leg_breaks(monkeypatch):
    _loose(monkeypatch)
    total = bad = 0
    for seed in (0, 7):
        bars = _walk(seed, 900)
        for k in range(160, len(bars) + 1, 3):
            win = bars[k - 160:k]
            for p in P.structural_patterns("H1", win):
                if p.name.startswith("BOS"):
                    total += 1
                    bad += _shallow_nonfinal(win, p.level)
    assert total > 0 and bad == 0
