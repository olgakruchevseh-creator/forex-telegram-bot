"""Stage59 / round 5: ZigZag, Liquidity Sweep / map, Demand/Supply flip."""
import datetime as dt
import config as cfg
from analysis import Candle, Swing
import zigzag_scanner as zs
import liquidity_map as lm
import liquidity_sweep as ls
import demand_supply_context as ds


def _sw(*pts, last_final=False):
    out = [Swing(i, p, k) for i, (p, k) in enumerate(pts)]
    out[-1] = Swing(out[-1].index, out[-1].price, out[-1].kind, final=last_final)
    return out


# ── ZigZag ──
UP_THEN_FORMING_HL = _sw((1.00, "low"), (1.10, "high"), (1.02, "low"), (1.12, "high"), (1.05, "low"))
RANGE_THEN_FORMING_HL = _sw((1.00, "low"), (1.10, "high"), (0.98, "low"), (1.12, "high"), (1.01, "low"))


def test_forming_hl_does_not_decide_structure():
    # Older lows 1.00 → 0.98 are LL; the only HL is the forming 1.01.
    assert zs._swing_side(RANGE_THEN_FORMING_HL) == 0
    assert "HL" not in zs._sequence(RANGE_THEN_FORMING_HL).split(" → ")[-1:]


def test_forming_hl_ignored_but_confirmed_structure_still_long():
    assert zs._swing_side(UP_THEN_FORMING_HL) == 1          # decided by final HH/HL


def test_forming_break_is_kept():
    pts = _sw((1.00, "low"), (1.10, "high"), (1.02, "low"), (1.12, "high"), (1.04, "low"), (1.15, "high"))
    assert zs._structural_swings(pts) == pts
    assert zs._sequence(pts).endswith("HH")


def test_flag_restores_old_side(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE59_ZIGZAG_TENTATIVE_BREAK_ONLY", False)
    assert zs._swing_side(RANGE_THEN_FORMING_HL) == 1


def test_fingerprint_ignores_forming_extension():
    base = {"event": "СТРУКТУРА", "side": 1, "main_side": 1, "tf": "H4",
            "sequences": {"H4": "HH → HL"},
            "last_extremes": {"H4": {"high": 1.10, "low": 1.02}}}
    a = dict(base, extrema={"H4": {"high": 1.11, "low": 1.02}})
    b = dict(base, extrema={"H4": {"high": 1.13, "low": 1.02}})
    assert zs._fingerprint(a) == zs._fingerprint(b)


def test_fingerprint_flag_off_uses_forming_extrema(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE59_ZIGZAG_FINGERPRINT_FINAL", False)
    base = {"event": "СТРУКТУРА", "side": 1, "main_side": 1, "tf": "H4",
            "sequences": {"H4": "HH → HL"}, "last_extremes": {"H4": {"high": 1.10, "low": 1.02}}}
    assert (zs._fingerprint(dict(base, extrema={"H4": {"high": 1.11, "low": 1.02}}))
            != zs._fingerprint(dict(base, extrema={"H4": {"high": 1.13, "low": 1.02}})))


# ── Liquidity ──
def _h1(prices, start="2026-10-07T00:00:00"):
    t0 = dt.datetime.fromisoformat(start)
    return [Candle((t0 + dt.timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%S"), o, h, l, c)
            for i, (o, h, l, c) in enumerate(prices)]


def test_pool_already_swept_after_formation():
    pool = lm.LiquidityPool("BSL", 1.1000, "previous-day high", "D1", 6, "intact", .5,
                            formed_dt="2026-10-07T00:00:00")
    hist = _h1([(1.099, 1.0995, 1.098, 1.099), (1.099, 1.1010, 1.098, 1.0995)])
    assert ls._pool_already_swept(pool, hist, 1.1000, 1.1000, .0002)
    assert not ls._pool_already_swept(pool, hist[:1], 1.1000, 1.1000, .0002)


def test_bars_before_formation_are_ignored():
    pool = lm.LiquidityPool("BSL", 1.1000, "Old High H1", "H1", 2, "intact", .5,
                            formed_dt="2026-10-07T02:00:00")
    hist = _h1([(1.099, 1.1020, 1.098, 1.099), (1.099, 1.0995, 1.098, 1.0995),
                (1.099, 1.0996, 1.098, 1.0995)])
    assert not ls._pool_already_swept(pool, hist, 1.1000, 1.1000, .0002)


def test_zone_without_formation_time_keeps_old_behaviour():
    pool = lm.LiquidityPool("BSL", 1.1000, "Resistance zone", "H4", 4, "intact", .5, 1.099, 1.1)
    hist = _h1([(1.099, 1.1020, 1.098, 1.099)])
    assert not ls._pool_already_swept(pool, hist, 1.1000, 1.099, .0002)


def test_raw_pools_carry_formation_time():
    h1 = _h1([(1.10 + .001 * ((i % 7) - 3),) * 1 + (1.10 + .001 * ((i % 7) - 3) + .0006,
              1.10 + .001 * ((i % 7) - 3) - .0006, 1.10 + .001 * ((i % 7) - 3)) for i in range(60)])
    d1 = [Candle("2026-10-06T00:00:00", 1.1, 1.11, 1.09, 1.1)]
    pools = lm._raw_pools({"H1": h1, "D1": d1}, .001)
    assert all(len(p) == 6 for p in pools)
    pd = [p for p in pools if p[2] == "previous-day high"][0]
    # Stage79 (C75-6): vendor D1 labelled 06.10 closes at 20:00 UTC of 06.10.
    assert pd[5] == "2026-10-06T20:00:00"


def test_nearest_bsl_is_above_price(monkeypatch):
    px = 1.1000
    pools = [lm.LiquidityPool("BSL", 1.0990, "Old High H1", "H1", 2, "intact", .1),
             lm.LiquidityPool("BSL", 1.1030, "Old High H4", "H4", 4, "intact", .3)]
    monkeypatch.setattr(lm, "build_map", lambda s, b: pools)
    by_tf = {"M15": _h1([(px, px + .0001, px - .0001, px)], start="2026-10-01T00:00:00")}
    assert lm.nearest("EUR/USD", by_tf, "BSL").level == 1.1030
    monkeypatch.setattr(cfg, "STAGE59_LIQUIDITY_NEAREST_DIRECTIONAL", False)
    assert lm.nearest("EUR/USD", by_tf, "BSL").level == 1.0990


# ── Demand / Supply flip ──
def _ds_market():
    # 40 flat H1 bars, a demand origin at index 30, a strong bearish break at 36.
    rows = [(1.1000, 1.1006, 1.0994, 1.1000)] * 40
    rows[30] = (1.1000, 1.1002, 1.0990, 1.0992)
    rows[36] = (1.0998, 1.0999, 1.0970, 1.0972)
    h1 = _h1(rows, start="2026-10-05T00:00:00")
    t_break = dt.datetime.fromisoformat(h1[36].dt)
    m15 = []
    # inside the break candle: M15 bars cross the zone 1.0990–1.1002
    inside = [(1.0998, 1.0999, 1.0991, 1.0993), (1.0993, 1.0994, 1.0984, 1.0985),
              (1.0985, 1.0986, 1.0976, 1.0977), (1.0977, 1.0978, 1.0970, 1.0972)]
    after = [(1.0972, 1.0975, 1.0968, 1.0971)] * 30
    for i, (o, h, l, c) in enumerate(inside + after):
        m15.append(Candle((t_break + dt.timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%S"), o, h, l, c))
    return h1, m15


def test_flip_retest_not_found_inside_break_candle(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    h1, m15 = _ds_market()
    cand = (1.0990, 1.1002, h1[30].dt, 1.0)
    ctx = ds._flip_context("EUR/USD", {"H1": h1, "M15": m15}, -1, "H1", h1, cand)
    assert ctx.reason == "flipped_waiting_first_retest"
    assert ds._load_state() == {}


def test_flip_retest_old_rule_touches_inside_break(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "STAGE59_DS_FLIP_RETEST_AFTER_BREAK_CLOSE", False)
    h1, m15 = _ds_market()
    cand = (1.0990, 1.1002, h1[30].dt, 1.0)
    ds._flip_context("EUR/USD", {"H1": h1, "M15": m15}, -1, "H1", h1, cand)
    touch = next(iter(ds._load_state().values()))["touch_dt"]
    assert touch < (dt.datetime.fromisoformat(h1[36].dt) + dt.timedelta(hours=1)).isoformat()


def test_spent_flip_does_not_hide_zone(monkeypatch):
    spent = ds.DemandSupplyContext(True, False, 1, "H4", "DEMAND", 1, 2, "x", lifecycle_state="FLIP_RETEST_CONSUMED")
    monkeypatch.setattr(ds, "_flip_context", lambda *a, **k: spent)
    monkeypatch.setattr(ds, "_candidate", lambda bars, side, tf: (1.0, 2.0, "c", 1.0) if side == 1 else (1.0, 2.0, "c", 1.0))
    monkeypatch.setattr(ds.zrc, "confirm_zone_reaction", lambda *a, **k: ds.zrc.ZoneReaction())
    bars = _h1([(1.1, 1.101, 1.099, 1.1)] * 40)
    ctx = ds.analyze_symbol("EUR/USD", {"H4": bars, "H1": bars, "M15": bars}, 1)
    assert ctx.lifecycle_state == "ACTIVE" and ctx.reason == "zone_touched_or_waiting_reaction"
    monkeypatch.setattr(cfg, "STAGE59_DS_SPENT_FLIP_NOT_BLOCKING", False)
    assert ds.analyze_symbol("EUR/USD", {"H4": bars, "H1": bars, "M15": bars}, 1) is spent
