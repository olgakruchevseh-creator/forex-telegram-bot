"""Stage61: round 7 — Silver Bullet, Echo, Pair Character, AMD, Pullback/Regime."""
import datetime as dt
import types

import config as cfg
import amd_power_of_three as amd
import echo_projection as ep
import market_regime
import pair_character_matrix as pcm
import pullback_regime
import silver_bullet_ict as sb
from analysis import Candle


def _bars(rows, start, minutes):
    t0 = dt.datetime.fromisoformat(start)
    return [Candle((t0 + dt.timedelta(minutes=minutes * i)).strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c)
            for i, (o, h, l, c) in enumerate(rows)]


# ───────────────────────── Silver Bullet ─────────────────────────
def _flat(n, px=1.1000):
    return [(px, px + .0002, px - .0002, px + .00005) for _ in range(n)]


def test_sb_local_pool_already_taken_in_window_is_not_swept():
    # window starts at bar 30; bar 31 is the first poke under the pre-window low,
    # bar 33 a second poke of the same level.
    rows = _flat(30) + [(1.1000, 1.1002, 1.0999, 1.1000),
                        (1.1000, 1.1001, 1.0993, 1.1000),   # first raid, closes back
                        (1.1000, 1.1002, 1.0999, 1.1001),
                        (1.1001, 1.1002, 1.0994, 1.1000)]   # second poke
    m5 = _bars(rows, "2026-09-14 13:30:00", 5)
    idx = list(range(30, 34))
    pools = [("SSL", 1.0998, "локальный минимум до окна", 1, "")]
    hit = sb._find_sweep(m5, idx, pools, [], 0.0)
    assert hit[0] == 31                     # the first raid, not the 2nd poke
    cfg_old = cfg.STAGE61_SB_FRESH_POOL_ONLY
    try:
        cfg.STAGE61_SB_FRESH_POOL_ONLY = False
        assert sb._find_sweep(m5, idx, pools, [], 0.0)[0] == 33
    finally:
        cfg.STAGE61_SB_FRESH_POOL_ONLY = cfg_old


def test_sb_dated_pool_raided_on_h1_before_is_not_swept():
    m5 = _bars(_flat(30) + [(1.1000, 1.1002, 1.0990, 1.1000)], "2026-09-14 13:30:00", 5)
    h1 = _bars([(1.1000, 1.1003, 1.0997, 1.1000)] * 5 + [(1.1000, 1.1003, 1.0985, 1.1000)]
               + [(1.1000, 1.1003, 1.0997, 1.1000)] * 4, "2026-09-14 02:00:00", 60)
    pools = [("SSL", 1.0995, "Old Low H1", 2, "2026-09-14T03:00:00")]
    assert sb._find_sweep(m5, [30], pools, h1, 0.0) is None
    fresh = [("SSL", 1.0995, "Old Low H1", 2, "2026-09-14T08:00:00")]   # formed after the H1 raid
    assert sb._find_sweep(m5, [30], fresh, h1, 0.0)[0] == 30


def test_sb_pool_formed_after_sweep_bar_is_not_swept():
    m5 = _bars(_flat(30) + [(1.1000, 1.1002, 1.0990, 1.1000)], "2026-09-14 13:30:00", 5)
    pools = [("SSL", 1.0995, "EQL M15", 3, "2026-09-14T16:30:00")]   # sweep bar opens 16:00
    assert sb._find_sweep(m5, [30], pools, [], 0.0) is None


def test_sb_targets_skip_pool_already_reached(monkeypatch):
    pool = types.SimpleNamespace(side="BSL", status="swept", level=1.1020, source="Old High H1", rank=2)
    far = types.SimpleNamespace(side="BSL", status="intact", level=1.1060, source="PDH", rank=6)
    monkeypatch.setattr(sb.liquidity_map, "build_map", lambda s, b: [pool, far])
    t_new = sb._targets("EUR/USD", {}, "LONG", 1.1000, .0010, reached=1.1025)
    assert t_new[0][0] == 1.1060
    t_old = sb._targets("EUR/USD", {}, "LONG", 1.1000, .0010)
    assert t_old[0][0] == 1.1020


def _sb_market(shift_bars=0, fill_low=1.1004):
    """Sweep → displacement in candle 2 → gap → CE fill (10:00–11:00 NY = 14–15 UTC)."""
    pre = _flat(30 + shift_bars)
    setup = [(1.1000, 1.1001, 1.0990, 1.0998),   # sweep under SSL 1.0995, close back
             (1.0998, 1.1001, 1.0997, 1.1000),   # candle 1
             (1.1000, 1.1013, 1.0999, 1.1012),   # candle 2: displacement through MSS 1.1005
             (1.1014, 1.1016, 1.1008, 1.1013),   # candle 3: small bear, leaves gap 1.1001–1.1008
             (1.1013, 1.1013, fill_low, 1.1007)]  # fill: touches CE 1.10045
    start = dt.datetime(2026, 9, 14, 14, 0) - dt.timedelta(minutes=5 * len(pre))
    m5 = _bars(pre + setup, start.strftime("%Y-%m-%d %H:%M:%S"), 5)
    dummy = lambda n, mins: _bars(_flat(n), "2026-09-10 00:00:00", mins)
    return {"M5": m5, "M15": dummy(30, 15), "H1": dummy(30, 60), "H4": dummy(30, 240)}


def _sb_patch(monkeypatch):
    monkeypatch.setattr(sb, "_candidate_liquidity", lambda *a: [("SSL", 1.0995, "test", 3, "")])
    monkeypatch.setattr(sb, "_bias", lambda tf, bars: 0)
    monkeypatch.setattr(sb, "_mss_level", lambda bars, i, side: 1.1005)
    monkeypatch.setattr(sb, "_context", lambda *a: ([], []))
    monkeypatch.setattr(sb.liquidity_map, "swept_context", lambda *a: None)
    monkeypatch.setattr(sb.liquidity_map, "build_map", lambda *a: [])
    monkeypatch.setattr(cfg, "SILVER_BULLET_MIN_TR1_RR", .1)


def _close_of_last(by):
    last = dt.datetime.fromisoformat(by["M5"][-1].dt).replace(tzinfo=dt.timezone.utc)
    return last + dt.timedelta(minutes=5, seconds=30)


def test_sb_middle_candle_displacement_fvg(monkeypatch):
    _sb_patch(monkeypatch)
    by = _sb_market()
    e = sb.detect("EUR/USD", by, {}, [], _close_of_last(by))
    assert e and e["side"] == "LONG" and abs(e["entry"] - 1.10045) < 1e-9
    monkeypatch.setattr(cfg, "STAGE61_SB_FVG_MIDDLE_DISPLACEMENT", False)
    assert sb.detect("EUR/USD", by, {}, [], _close_of_last(by)) is None


def test_sb_fill_bar_reaching_stop_is_not_sent(monkeypatch):
    _sb_patch(monkeypatch)
    by = _sb_market(fill_low=1.0985)        # dives through the sweep extreme, closes in FVG
    assert sb.detect("EUR/USD", by, {}, [], _close_of_last(by)) is None
    monkeypatch.setattr(cfg, "STAGE61_SB_FILL_BAR_STOP_GUARD", False)
    assert sb.detect("EUR/USD", by, {}, [], _close_of_last(by)) is not None


def test_sb_last_m5_of_window_is_evaluated(monkeypatch):
    _sb_patch(monkeypatch)
    # setup moved so the fill bar is 10:55 NY; the scan runs at 11:00:30 NY
    by = _sb_market()
    m5 = by["M5"]
    shift = dt.timedelta(minutes=35)
    by["M5"] = [Candle((dt.datetime.fromisoformat(c.dt) + shift).strftime("%Y-%m-%d %H:%M:%S"),
                       c.open, c.high, c.low, c.close) for c in m5]
    now = _close_of_last(by)
    assert sb.active_window(now) is None
    assert sb.detect("EUR/USD", by, {}, [], now) is not None
    monkeypatch.setattr(cfg, "STAGE61_SB_WINDOW_FROM_LAST_CLOSED_M5", False)
    assert sb.detect("EUR/USD", by, {}, [], now) is None


def test_sb_stale_m5_data_is_refused(monkeypatch):
    _sb_patch(monkeypatch)
    by = _sb_market()
    assert sb.detect("EUR/USD", by, {}, [], _close_of_last(by) + dt.timedelta(minutes=30)) is None


# ───────────────────────── Echo ─────────────────────────
def test_echo_effective_analogs_counts_non_overlapping_clusters():
    assert ep._effective_analogs([10, 11, 12, 30, 31, 50], 8) == 3
    assert ep._effective_analogs([10, 19, 28], 8) == 3
    assert ep._effective_analogs([], 8) == 0


def _echo_walk(n=250, seed=3):
    import random
    r = random.Random(seed); px = 1.1; out = []
    for i in range(n):
        o = px; c = o + r.gauss(0, .001)
        out.append((o, max(o, c) + .0004, min(o, c) - .0004, c)); px = c
    return _bars(out, "2026-06-01 00:00:00", 60)


def _echo_stub(monkeypatch):
    monkeypatch.setattr(ep, "_context_score", lambda *a, **k: {"score": 0, "tf_sides": {}, "zigzag_h4": 0})
    monkeypatch.setattr(ep, "_smc_overlay", lambda *a, **k: {"score": 0, "notes": []})
    import sys
    monkeypatch.setitem(sys.modules, "next_pivot_projection", types.SimpleNamespace(analyze_symbol=lambda *a, **k: None))


def test_echo_share_without_effective_sample_is_weak(monkeypatch):
    _echo_stub(monkeypatch)
    monkeypatch.setattr(ep, "_effective_analogs", lambda idx, h: 1)
    r = ep.analyze("EUR/USD", {"H1": _echo_walk()}, minimum_confidence_override=0.0)
    assert r and r.get("side") and r["share_significant"] is False and r["weak"] is True
    monkeypatch.setattr(cfg, "STAGE61_ECHO_EFFECTIVE_SAMPLE", False)
    r2 = ep.analyze("EUR/USD", {"H1": _echo_walk()}, minimum_confidence_override=0.0)
    assert r2["share_significant"] is True


def test_echo_alert_names_the_real_horizon():
    r = {"side": "LONG", "symbol": "EUR/USD", "confidence": 70, "raw_confidence": 66,
         "horizons": {"1": 60, "2": 62, "4": 64, "8": 66}, "sample": 40, "expected_atr": 1.1,
         "session_hours": 8}
    text = ep.format_alert(r)
    assert "к 8ч" in text and "к 4ч" not in text


# ───────────────────────── Pair Character ─────────────────────────
def test_pcm_er_blend_drops_missing_horizon():
    closes = [1.0 + .001 * i for i in range(50)]          # monotone: every ER = 1
    assert abs(pcm._er_blend(closes) - 1.0) < 1e-9          # was .75 (ER72 = 0)


def test_pcm_autocorr_uses_rolling_window():
    rows = _echo_walk(180, seed=11)
    p = pcm.analyze("EUR/USD", {"H1": rows})
    import math
    closes = [b.close for b in rows]
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])][-cfg.STAGE61_PCM_AC_WINDOW:]
    assert abs(p["autocorr_1"] - round(pcm._corr(rets[:-1], rets[1:]), 3)) < 1e-9


# ───────────────────────── AMD ─────────────────────────
def _amd_h1(exit_rows):
    pre = [(1.1015, 1.1022, 1.1008, 1.1015)] * 7
    rng = []
    for i in range(20):
        rng.append((1.1012, 1.1030, 1.1008, 1.1020) if i % 2 else (1.1020, 1.1022, 1.1000, 1.1010))
    manip = [(1.1010, 1.1015, 1.0990, 1.1010)]
    return _bars(pre + rng + manip + exit_rows, "2026-09-14 00:00:00", 60)


def _amd_patch(monkeypatch):
    monkeypatch.setattr(amd, "_bias", lambda tf, bars: 1 if tf == "M15" else 0)
    monkeypatch.setattr(amd, "_structure_in_window", lambda *a: ([("MSS", "H1", 1.1030)], False))


def _amd_detect(h1):
    dummy = _bars(_flat(30), "2026-09-10 00:00:00", 15)
    return amd.detect_amd("EUR/USD", h1, dummy, dummy, {}, {"H1": h1})


def test_amd_second_close_beyond_is_not_a_new_exit(monkeypatch):
    _amd_patch(monkeypatch)
    weak_first = (1.1031, 1.1040, 1.1029, 1.1036)       # first close above, doji-like body
    strong = (1.1036, 1.1052, 1.1035, 1.1050)
    assert _amd_detect(_amd_h1([strong])) is not None    # first exit itself is fine
    assert _amd_detect(_amd_h1([weak_first, strong])) is None
    monkeypatch.setattr(cfg, "STAGE61_AMD_FIRST_EXIT_ONLY", False)
    assert _amd_detect(_amd_h1([weak_first, strong])) is not None


def test_amd_manipulation_extreme_must_hold(monkeypatch):
    _amd_patch(monkeypatch)
    deeper = (1.1010, 1.1018, 1.0984, 1.1015)            # new low under the sweep bar
    strong = (1.1015, 1.1052, 1.1014, 1.1050)
    assert _amd_detect(_amd_h1([deeper, strong])) is None
    monkeypatch.setattr(cfg, "STAGE61_AMD_MANIPULATION_EXTREME_HELD", False)
    assert _amd_detect(_amd_h1([deeper, strong])) is not None


def test_amd_structure_found_inside_window(monkeypatch):
    m15 = _bars(_flat(40), "2026-09-14 00:00:00", 15)
    shift_bar = m15[30].dt

    def fake_mss(sub, tf, wanted):
        bars = sub.get(tf) or []
        if tf == "M15" and bars and bars[-1].dt == shift_bar:
            return types.SimpleNamespace(alignment=1, level=1.1030)
        return None
    monkeypatch.setattr(amd.mss, "_confirmed_mss", fake_mss)
    monkeypatch.setattr(amd.choch, "_confirmed_choch", lambda *a: None)
    start = dt.datetime.fromisoformat(m15[28].dt)
    end = dt.datetime.fromisoformat(m15[-1].dt) + dt.timedelta(minutes=15)
    aligned, opposed = amd._structure_in_window({"M15": m15}, start, end, 1)
    assert aligned and aligned[0][:2] == ("MSS", "M15") and not opposed
    # the old last-bar question at the end of the window sees nothing
    assert fake_mss({"M15": m15}, "M15", 1) is None


def test_amd_opposite_shift_after_aligned_blocks(monkeypatch):
    m15 = _bars(_flat(40), "2026-09-14 00:00:00", 15)

    def fake_mss(sub, tf, wanted):
        last = (sub.get(tf) or [])[-1].dt
        if last == m15[30].dt:
            return types.SimpleNamespace(alignment=1, level=1.1030)
        if last == m15[34].dt:
            return types.SimpleNamespace(alignment=-1, level=1.1000)
        return None
    monkeypatch.setattr(amd.mss, "_confirmed_mss", fake_mss)
    monkeypatch.setattr(amd.choch, "_confirmed_choch", lambda *a: None)
    start = dt.datetime.fromisoformat(m15[28].dt)
    end = dt.datetime.fromisoformat(m15[-1].dt) + dt.timedelta(minutes=15)
    aligned, opposed = amd._structure_in_window({"M15": m15}, start, end, 1)
    assert aligned and opposed


# ───────────────────────── Pullback / Regime ─────────────────────────
def test_pullback_balance_zero_is_a_value():
    regime = types.SimpleNamespace(balance_state="DIRECTIONAL", balance_score=0.0)
    st = pullback_regime._state("IMPULSE", 3, 1.0, .8, "TREND", False, "x", regime)
    assert st.balance_score == 0.0


def test_regime_quality_ohlc_zero_score_is_a_value():
    regime = types.SimpleNamespace(name="EXPANSION")
    assert market_regime.quality_adjustment(regime, 1, {"score": 0})["delta"] == -2
