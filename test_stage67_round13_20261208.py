"""Stage67 · раунд 13: next_pivot_projection, market_direction_regime, signal_context."""
import math
import random
import re
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import market_direction_regime as mdr
import next_pivot_projection as np_
import session_projection_reports as spr
import signal_context as sc
from analysis import Candle, closed_candles


# --- helpers ---------------------------------------------------------------

def _h1_series(seed, n=1400, start=1.1000):
    """Regime-switching H1 walk (range / trend / squeeze), closed bars only."""
    r = random.Random(seed)
    t = datetime(2026, 3, 2, tzinfo=timezone.utc)
    p, vol = start, 0.0007
    out = []
    regime, left, center, drift = "range", 0, p, 0.0
    for _ in range(n):
        if left <= 0:
            regime = r.choice(["range", "trend", "trend", "range"])
            left = r.randint(15, 100)
            center = p
            drift = r.choice([-1, 1]) * r.uniform(0.15, 0.5) * vol
        left -= 1
        mu = drift if regime == "trend" else (center - p) * 0.05
        o = p
        c = o + mu + r.gauss(0, vol)
        h = max(o, c) + abs(r.gauss(0, vol * 0.5))
        lo = min(o, c) - abs(r.gauss(0, vol * 0.5))
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), round(o, 5), round(h, 5), round(lo, 5), round(c, 5)))
        p = c
        t += timedelta(hours=1)
    return out


def _stale_case(flag_off_monkeypatch=None):
    """First window where the last close is already beyond the leg origin."""
    for seed in (11, 12, 13, 14, 15):
        series = _h1_series(seed)
        for end in range(300, len(series)):
            window = series[end - 250:end]
            bars = closed_candles(window, 60)
            points = np_._projection_swings("H1", bars)
            if len(points) < 12:
                continue
            origin = points[-1]
            close = bars[-1].close
            if (origin.kind == "low" and close < origin.price) or (origin.kind == "high" and close > origin.price):
                return window, origin
    raise AssertionError("no stale origin in the synthetic series")


# --- F67-1 Next Pivot origin --------------------------------------------------

def test_no_projection_while_price_closed_beyond_leg_origin(monkeypatch):
    window, origin = _stale_case()
    monkeypatch.setattr(cfg, "STAGE67_PIVOT_ORIGIN_INTACT", False, raising=False)
    old = np_._tf_projection("H1", window)
    if old is not None:
        # Old code projected AWAY from the broken origin: LONG to a high while
        # the close is under the origin low (or the mirror).
        assert old["side"] == ("LONG" if origin.kind == "low" else "SHORT")
    monkeypatch.setattr(cfg, "STAGE67_PIVOT_ORIGIN_INTACT", True, raising=False)
    assert np_._tf_projection("H1", window) is None


def test_intact_origin_still_projects():
    series = _h1_series(21)
    projected = 0
    for end in range(300, 700, 7):
        window = series[end - 250:end]
        bars = closed_candles(window, 60)
        points = np_._projection_swings("H1", bars)
        result = np_._tf_projection("H1", window)
        if result is None:
            continue
        projected += 1
        origin = points[-1]
        if result["side"] == "LONG":
            assert bars[-1].close >= origin.price
        else:
            assert bars[-1].close <= origin.price
    assert projected > 20


# --- F67-2 unified session chart -------------------------------------------

def _chart_bundle(pivot):
    return {"symbol": "EUR/USD", "pivot": {"result": pivot}, "echo": {"result": {}},
            "zigzag": {}, "levels_brief": {}}


def _red_route_pixels(image):
    from PIL import Image
    img = Image.open(image).convert("RGB")
    return sum(count for count, px in img.getcolors(maxcolors=1 << 24) if px == (255, 101, 117))


@pytest.mark.parametrize("passed", [True, False])
def test_unified_chart_has_no_short_route_for_directionless_pivot(monkeypatch, passed):
    series = _h1_series(31, n=300)
    by_tf = {"H1": series}
    current = series[-1].close
    pivot = {"side": None, "kind": None, "zone_passed": passed, "zone_low": current - 0.0030,
             "zone_high": current - 0.0015, "current": current, "bars_low": 2, "bars_high": 6}
    if passed:
        pivot["passed_side"] = "LONG"
    monkeypatch.setattr(cfg, "STAGE67_UNIFIED_PIVOT_SIDE", False, raising=False)
    assert _red_route_pixels(spr.render_unified_scenario_chart(_chart_bundle(pivot), by_tf)) > 0
    monkeypatch.setattr(cfg, "STAGE67_UNIFIED_PIVOT_SIDE", True, raising=False)
    assert _red_route_pixels(spr.render_unified_scenario_chart(_chart_bundle(pivot), by_tf)) == 0


def test_unified_chart_keeps_directed_pivot_route():
    series = _h1_series(31, n=300)
    current = series[-1].close
    pivot = {"side": "SHORT", "kind": "low", "zone_passed": False, "zone_low": current - 0.0030,
             "zone_high": current - 0.0015, "current": current, "bars_low": 2, "bars_high": 6}
    assert _red_route_pixels(spr.render_unified_scenario_chart(_chart_bundle(pivot), {"H1": series})) > 0


# --- F67-3 Kaufman filter ---------------------------------------------------

def _bars_from_closes(closes, minutes=240):
    t = datetime(2026, 1, 5, tzinfo=timezone.utc)
    out, prev = [], closes[0]
    for c in closes:
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), prev, max(prev, c) + 0.0002, min(prev, c) - 0.0002, c))
        prev = c
        t += timedelta(minutes=minutes)
    return out


def test_kama_microscopic_slope_is_not_a_direction(monkeypatch):
    # Noisy sideways market that ends with a tiny up-tick: AMA slope is a few
    # 1e-6, far inside its own 20-bar change dispersion.
    r = random.Random(5)
    closes = [1.1000 + 0.0040 * math.sin(i / 3.0) + r.gauss(0, 0.0008) for i in range(150)]
    closes += [closes[-1] + 0.00005]
    bars = _bars_from_closes(closes)
    monkeypatch.setattr(cfg, "STAGE67_KAMA_FILTER", False, raising=False)
    old = mdr._adaptive_tf({"H4": bars}, "H4")
    monkeypatch.setattr(cfg, "STAGE67_KAMA_FILTER", True, raising=False)
    new = mdr._adaptive_tf({"H4": bars}, "H4")
    assert abs(new["kama_slope"]) <= new["kama_filter"]
    assert new["direction"] == "NEUTRAL"
    assert old["kama_filter"] == 0.0


def test_kama_real_trend_keeps_direction(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE67_KAMA_FILTER", True, raising=False)
    closes = [1.1000 + 0.0012 * i for i in range(120)]
    up = mdr._adaptive_tf({"H4": _bars_from_closes(closes)}, "H4")
    down = mdr._adaptive_tf({"H4": _bars_from_closes([2.2 - c for c in closes])}, "H4")
    assert up["direction"] == "LONG" and down["direction"] == "SHORT"


# --- F67-4 / F67-5 Signal Context opposite arbitration ------------------------

_LONG = "⚖️ ДИСБАЛАНС ПОДТВЕРЖДЁН\n💱 Пара: EUR/USD\nНаправление: LONG\nКачество: 80/100"
_SHORT = "⚖️ ДИСБАЛАНС ПОДТВЕРЖДЁН\n💱 Пара: EUR/USD\nНаправление: SHORT\nКачество: 80/100"
_SHORT_ALLY = "🧱 ORDER BLOCK\n💱 Пара: EUR/USD\nНаправление: SHORT\nКачество: 60/100"


def _quiet_prepare(monkeypatch, ctx_by_side):
    import decision_journal
    import mathematical_consensus_bridge
    import multi_tf_currency_strength
    source = open(sc.__file__, encoding="utf-8").read()
    for name in set(re.findall(r'getattr\(cfg, "([A-Z0-9_]+_ENABLED)"', source)):
        if name != "SIGNAL_CONTEXT_ENABLED":
            monkeypatch.setattr(cfg, name, False, raising=False)
    for name in re.findall(r'"(LAYER\d+_[A-Z_]+_ENABLED)"', source):
        monkeypatch.setattr(cfg, name, False, raising=False)
    monkeypatch.setattr(sc, "inspect", lambda pair, side, by_tf, strength: dict(ctx_by_side[side]))
    monkeypatch.setattr(mathematical_consensus_bridge, "summarize", lambda ctx: {})
    monkeypatch.setattr(multi_tf_currency_strength, "signal_h1_close", lambda market, pair: None)
    monkeypatch.setattr(multi_tf_currency_strength, "inspect", lambda *a, **k: {})
    journal = []
    monkeypatch.setattr(decision_journal, "record_decision",
                        lambda text, market, strength, status, reason="", allies=None, ctx=None:
                        journal.append((sc.side_of(text), sc.source_name(text), status, reason)))
    return journal


def _ctx(side, against=False, senior=2, junior=2):
    return {"symbol": "EUR/USD", "side": side, "mode": "LOCAL", "regime": "TREND", "gap": 0.0,
            "directed_gap": 0.1, "h4_zz": 0, "against_h4": against, "views": {}, "junior_n": junior,
            "senior_n": senior, "progress": 5, "weak_reversal": False}


def test_exact_opposite_tie_publishes_neither_side(monkeypatch):
    _quiet_prepare(monkeypatch, {"LONG": _ctx("LONG"), "SHORT": _ctx("SHORT")})
    monkeypatch.setattr(cfg, "STAGE67_CONTEXT_OPPOSITE_TIE", False, raising=False)
    keep, _dropped = sc.prepare([_LONG, _SHORT], {}, {})
    assert [b["side"] for b in keep] == ["LONG"]          # first emitted side won
    keep, _dropped = sc.prepare([_SHORT, _LONG], {}, {})
    assert [b["side"] for b in keep] == ["SHORT"]         # ... order decided direction
    monkeypatch.setattr(cfg, "STAGE67_CONTEXT_OPPOSITE_TIE", True, raising=False)
    keep, dropped = sc.prepare([_LONG, _SHORT], {}, {})
    assert keep == []
    assert sorted(reason for reason, _t in dropped) == ["opposite_tie", "opposite_tie"]


def test_stronger_side_still_wins(monkeypatch):
    _quiet_prepare(monkeypatch, {"LONG": _ctx("LONG", senior=3), "SHORT": _ctx("SHORT", senior=1)})
    keep, dropped = sc.prepare([_SHORT, _LONG], {}, {})
    assert [b["side"] for b in keep] == ["LONG"]
    assert ("opposite_weaker", _SHORT) in dropped


def test_replaced_side_allies_are_journaled_as_blocked(monkeypatch):
    journal = _quiet_prepare(monkeypatch, {"LONG": _ctx("LONG", senior=3), "SHORT": _ctx("SHORT", senior=1)})
    sc.prepare([_SHORT, _SHORT_ALLY, _LONG], {}, {})
    blocked = {(side, src) for side, src, status, reason in journal
               if status == "BLOCKED" and reason == "opposite_weaker"}
    assert ("SHORT", "Disbalance") in blocked and ("SHORT", "Order Block") in blocked


@pytest.mark.parametrize("flag", ["STAGE67_PIVOT_ORIGIN_INTACT", "STAGE67_UNIFIED_PIVOT_SIDE",
                                  "STAGE67_KAMA_FILTER", "STAGE67_CONTEXT_OPPOSITE_TIE",
                                  "STAGE67_CONTEXT_OPPOSITE_JOURNAL"])
def test_stage67_flags_present_and_on(flag):
    assert getattr(cfg, flag) is True
    assert cfg.KAMA_FILTER_F == 0.5
