"""Structure-reading audit 2026-12-06: ZigZag leg extremes, ensemble gate,
HTF protected-swing gate and CISD -> MSS memory in structure_context."""
import math
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from analysis import Candle, zigzag
import structure_context


def _walk(n, seed):
    r = random.Random(seed)
    p, out = 1.1, []
    t = datetime(2026, 11, 2, tzinfo=timezone.utc)
    for i in range(n):
        o = p
        path = [o]
        for _ in range(4):
            path.append(path[-1] + r.gauss(0.0002 * math.sin(i / 40) / 4, 0.0012))
        c = path[-1]
        out.append(Candle((t + timedelta(hours=i)).isoformat(), o, max(path), min(path), c))
        p = c
    return out


def test_every_swing_is_the_true_extreme_of_its_leg():
    # Before the fix ~2% of swings were not the highest high / lowest low
    # between their neighbour swings (up to 12 pips off on EUR/USD).
    for seed in range(60):
        cs = _walk(260, seed)
        sw = zigzag(cs, .18, 3)
        for k in range(1, len(sw) - 1):
            a, s, b = sw[k - 1], sw[k], sw[k + 1]
            inner = cs[a.index + 1:b.index]
            if s.kind == "high":
                assert max(c.high for c in inner) <= s.price + 1e-12, (seed, k)
            else:
                assert min(c.low for c in inner) >= s.price - 1e-12, (seed, k)


def test_confirmed_swings_do_not_repaint_when_a_bar_is_added():
    cs = _walk(260, 7)
    for n in range(150, 259, 5):
        a = zigzag(cs[:n], .18, 3)
        b = {(s.index, s.price, s.kind) for s in zigzag(cs[:n + 1], .18, 3)}
        lo = min(x[0] for x in b)
        assert all((s.index, s.price, s.kind) in b for s in a if s.final and s.index >= lo)


def _zz(seq_by_tf, tf="H4", directions=None, extremes=None):
    out = {"tf": tf, "sequence": seq_by_tf.get(tf, ""), "sequences": seq_by_tf}
    if directions is not None:
        out["zigzag_directions"] = directions
    if extremes is not None:
        out["last_extremes"] = extremes
    return out


def test_base_pair_without_ensemble_agreement_is_not_confirmed(monkeypatch):
    snap = _zz({"H4": "LH → LL → HH → HL"}, directions={"H4": 0})
    monkeypatch.setattr(structure_context.zigzag_scanner, "analyze_symbol", lambda *_: snap)
    monkeypatch.setattr(structure_context.cisd, "analyze_symbol", lambda *_: None)
    ctx = structure_context.analyze_symbol("EUR/USD", {}, 1)
    assert ctx.state != "CONFIRMED"


def test_h1_pullback_inside_d1_and_h4_uptrend_keeps_h4_confirmed(monkeypatch):
    snap = _zz({"D1": "LH → LL → HH → HL", "H4": "LH → LL → HH → HL", "H1": "HH → HL → LH → LL"})
    monkeypatch.setattr(structure_context.zigzag_scanner, "analyze_symbol", lambda *_: snap)
    ctx = structure_context.analyze_symbol("EUR/USD", {}, 1)
    assert (ctx.side, ctx.state, ctx.hierarchy_state) == (1, "CONFIRMED", "SUBSTRUCTURE")


def _h1(close):
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    return [Candle((now - timedelta(hours=i)).isoformat(), close, close + .001, close - .001, close)
            for i in range(40, -1, -1)]


def test_ltf_mss_inside_intact_h4_protected_low_is_not_a_shift(monkeypatch):
    # Bullish H4 threatened by a mixed LH/HL pair; M15 CISD + MSS fire, but the
    # last closed H1 is still above the H4 protected low -> no flip to SHORT.
    snap = _zz({"H4": "HH → HL → LH → HL"}, extremes={"H4": {"high": 1.12, "low": 1.08}})
    monkeypatch.setattr(structure_context.zigzag_scanner, "analyze_symbol", lambda *_: snap)
    monkeypatch.setattr(structure_context.cisd, "analyze_symbol", lambda *a: SimpleNamespace(side=-1, timeframe="M15"))
    monkeypatch.setattr(structure_context.mss, "analyze_symbol", lambda *a: SimpleNamespace(alignment=1, side=-1, timeframe="M15"))
    monkeypatch.setattr(structure_context.ohlc_movement, "guard_event", lambda *a, **k: {"allow": True})
    ctx = structure_context.analyze_symbol("EUR/USD", {"H1": _h1(1.09)}, -1)
    assert (ctx.side, ctx.state) == (1, "THREATENED")
    ctx = structure_context.analyze_symbol("EUR/USD", {"H1": _h1(1.07)}, -1)
    assert (ctx.side, ctx.state) == (-1, "SHIFT_CONFIRMED")


def test_cisd_before_mss_is_remembered_while_level_holds(monkeypatch):
    structure_context._SHIFT_CACHE.clear()
    bars = _h1(1.07)  # 41 closed-ish H1 bars, all closes 1.07
    n = len(structure_context.closed_candles(bars, 60))
    mss_cut, cisd_cut = n - 3, n - 5      # MSS 3 bars ago, CISD 2 bars before it
    monkeypatch.setattr(structure_context.cfg, "MSS_TIMEFRAMES", ("H1",))
    monkeypatch.setattr(structure_context.mss, "_confirmed_mss",
                        lambda by_tf, tf, side: SimpleNamespace(side=-1, level=1.075)
                        if len(by_tf[tf]) == mss_cut else None)
    monkeypatch.setattr(structure_context.cisd, "_detect",
                        lambda by_tf, tf, side: SimpleNamespace(side=-1)
                        if len(by_tf[tf]) == cisd_cut else None)
    assert structure_context._recent_delivery_shift("EUR/USD", {"H1": bars}, -1) == ("H1", "H1")
    # A later close back above the MSS level invalidates the remembered shift.
    structure_context._SHIFT_CACHE.clear()
    monkeypatch.setattr(structure_context.mss, "_confirmed_mss",
                        lambda by_tf, tf, side: SimpleNamespace(side=-1, level=1.065)
                        if len(by_tf[tf]) == mss_cut else None)
    assert structure_context._recent_delivery_shift("EUR/USD", {"H1": bars}, -1) is None
