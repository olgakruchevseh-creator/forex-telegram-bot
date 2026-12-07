"""Stage62 / round 8: Master Direction and KILLER (+ F53-1, F54-1, F59-5, F59-6)."""
import datetime as dt
import inspect

import config as cfg
import swing_profile
import liquidity_context as lc
import path_quality_context as pq
import demand_supply_context as ds
import killer_engine
import master_direction
from analysis import Candle


# ── F54-1: profile consensus for Master's side ──
SHORT_PROFILES = {"H4": {"side": -1, "confirmation": 1}, "H1": {"side": -1, "confirmation": 1}}


def test_profile_consensus_is_side_relative():
    assert swing_profile.consensus(SHORT_PROFILES, -1) == 1
    assert swing_profile.consensus(SHORT_PROFILES, 1) == -1


def test_master_recomputes_profile_for_its_side():
    src = inspect.getsource(master_direction.analyze_symbol)
    assert "swing_profile.consensus(zz.get(\"swing_profiles\") or {}, side)" in src
    assert "STAGE62_MASTER_PROFILE_FOR_SIDE" in src


# ── Liquidity Context: residual from the current price ──
def _bars(start, minutes, prices):
    t0 = dt.datetime.fromisoformat(start)
    return [Candle((t0 + dt.timedelta(minutes=minutes * i)).strftime("%Y-%m-%dT%H:%M:%S"), o, h, l, c)
            for i, (o, h, l, c) in enumerate(prices)]


def test_current_price_prefers_latest_closed_ltf():
    h4 = _bars("2025-03-03T00:00:00", 240, [(1.10, 1.101, 1.099, 1.100)] * 3)
    m15 = _bars("2025-03-03T08:00:00", 15, [(1.100, 1.105, 1.100, 1.104)] * 8)
    assert lc._current_price({"M15": m15}, h4[-1]) == 1.104


def test_current_price_ignores_older_ltf():
    h4 = _bars("2025-03-03T00:00:00", 240, [(1.10, 1.101, 1.099, 1.100)] * 3)
    m15 = _bars("2025-03-02T00:00:00", 15, [(1.100, 1.105, 1.100, 1.090)] * 4)
    assert lc._current_price({"M15": m15}, h4[-1]) == 1.100


def test_residual_uses_current_price(monkeypatch):
    # H4 range 1.0900–1.1000, last H4 closes 1.0950 (2.5 ATR-ish below the high).
    rows = [(1.095, 1.1000, 1.0900, 1.095)] * 30
    h4 = _bars("2025-01-01T00:00:00", 240, rows)
    last_open = dt.datetime.fromisoformat(h4[-1].dt)
    # Since then price rallied to 1.0995: the ERL HIGH 1.1000 is now very close.
    m15 = _bars((last_open + dt.timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%S"), 15,
                [(1.095, 1.0996, 1.0950, 1.0995)] * 30)
    by_tf = {"H4": h4, "M15": m15}
    monkeypatch.setattr(lc.liquidity_map, "nearest", lambda *a, **k: None)
    monkeypatch.setattr(lc.liquidity_map, "swept_context", lambda *a, **k: None)
    monkeypatch.setattr(lc.htf_irl, "analyze_symbol", lambda *a, **k: None)
    monkeypatch.setattr(cfg, "LIQUIDITY_CONTEXT_TIMEFRAMES", ("H4",))
    new = lc.analyze_symbol("EUR/USD", by_tf, 1)
    assert new.residual_state == "LOW"
    monkeypatch.setattr(cfg, "STAGE62_LIQUIDITY_CURRENT_PRICE", False)
    assert lc.analyze_symbol("EUR/USD", by_tf, 1).residual_state == "OPEN"


# ── Path Quality: ERL residual is not a second penalty ──
def _pq(delta, delta_ex):
    return pq.PathQuality(1, 60, delta, 1.1, (1.11, 1.12, 1.13), True, 1.2, 0, None, "", "LOW", (),
                          delta_ex_residual=delta_ex)


def test_path_delta_excludes_residual():
    assert pq.score_delta(_pq(-2, 1), 1) == 1
    assert pq.score_delta(_pq(-2, 1), -1) == 0


def test_path_delta_flag_off(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE62_PATH_DELTA_NO_RESIDUAL", False)
    assert pq.score_delta(_pq(-2, 1), 1) == -2


def test_path_quality_reports_both_deltas(monkeypatch):
    monkeypatch.setattr(pq.liquidity_context, "analyze_symbol",
                        lambda *a, **k: type("L", (), {"residual_state": "EXHAUSTED"})())
    monkeypatch.setattr(pq.liquidity_map, "build_map", lambda *a, **k: [])
    h1 = _bars("2025-01-01T00:00:00", 60, [(1.1, 1.101, 1.099, 1.1)] * 30)
    ctx = pq.analyze_symbol("EUR/USD", {"H1": h1}, 1)
    # 72 +10 +6 −28 = 60 → −2 ; without the residual 88 → +3
    assert ctx.delta == -2 and ctx.delta_ex_residual == 3


# ── Demand/Supply flip: confirmation lives for its closed bar ──
def test_flip_confirmation_repeats_on_same_bar(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    src = inspect.getsource(ds._flip_context)
    assert "confirmed_bar" in src and "STAGE62_DS_FLIP_CONFIRM_SAME_BAR" in src


def test_flip_same_bar_replay(monkeypatch, tmp_path):
    """Drive _flip_context to confirmation, then call it again on the same bar."""
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    calls = {"n": 0}

    class ZR:
        confirmed = True; path = "TOUCH_REJECT"; touch_dt = ""

    monkeypatch.setattr(ds.zrc, "confirm_zone_reaction", lambda *a, **k: ZR())
    monkeypatch.setattr(ds.cisd, "analyze_symbol", lambda *a, **k: object())
    monkeypatch.setattr(ds.ohlc_movement, "guard_event", lambda *a, **k: {"allow": True})
    monkeypatch.setattr(ds.ohlc_movement, "early_entry_check", lambda *a, **k: {"allow": True})
    # Demand zone 1.0950–1.1000 created at bar 2, broken by a bearish close at bar 5.
    rows = [(1.10, 1.101, 1.099, 1.10)] * 20
    rows[5] = (1.098, 1.0985, 1.090, 1.091)
    h1 = _bars("2025-01-01T00:00:00", 60, rows)
    m15 = _bars("2025-01-01T06:00:00", 15, [(1.094, 1.0960, 1.0930, 1.094)] * 30)
    by_tf = {"H1": h1, "M15": m15}
    cand = (1.0950, 1.1000, h1[2].dt, 1.2)
    first = ds._flip_context("EUR/USD", by_tf, -1, "H1", h1, cand)
    second = ds._flip_context("EUR/USD", by_tf, -1, "H1", h1, cand)
    assert first and first.confirmed and first.lifecycle_state == "FLIP_CONFIRMED"
    assert second and second.confirmed and second.lifecycle_state == "FLIP_CONFIRMED"
    # Next closed M15: the first retest is history.
    m15b = m15 + _bars("2025-01-01T13:30:00", 15, [(1.094, 1.0950, 1.0930, 1.094)])
    third = ds._flip_context("EUR/USD", {"H1": h1, "M15": m15b}, -1, "H1", h1, cand)
    assert third and not third.confirmed and third.lifecycle_state == "FLIP_RETEST_CONSUMED"


def test_flip_same_bar_flag_off(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "STAGE62_DS_FLIP_CONFIRM_SAME_BAR", False)

    class ZR:
        confirmed = True; path = "TOUCH_REJECT"; touch_dt = ""

    monkeypatch.setattr(ds.zrc, "confirm_zone_reaction", lambda *a, **k: ZR())
    monkeypatch.setattr(ds.cisd, "analyze_symbol", lambda *a, **k: object())
    monkeypatch.setattr(ds.ohlc_movement, "guard_event", lambda *a, **k: {"allow": True})
    monkeypatch.setattr(ds.ohlc_movement, "early_entry_check", lambda *a, **k: {"allow": True})
    rows = [(1.10, 1.101, 1.099, 1.10)] * 20
    rows[5] = (1.098, 1.0985, 1.090, 1.091)
    h1 = _bars("2025-01-01T00:00:00", 60, rows)
    m15 = _bars("2025-01-01T06:00:00", 15, [(1.094, 1.0960, 1.0930, 1.094)] * 30)
    cand = (1.0950, 1.1000, h1[2].dt, 1.2)
    assert ds._flip_context("EUR/USD", {"H1": h1, "M15": m15}, -1, "H1", h1, cand).confirmed
    assert not ds._flip_context("EUR/USD", {"H1": h1, "M15": m15}, -1, "H1", h1, cand).confirmed


# ── KILLER: card quality averaged over counted families only ──
def test_killer_quality_counted_families_only():
    src = inspect.getsource(killer_engine.evaluate)
    assert "STAGE62_KILLER_QUALITY_COUNTED_FAMILIES" in src
    assert "counted=[fam_best[f] for f in families if f in fam_best]" in src


def test_stage62_flags_present():
    for name in ("STAGE62_MASTER_PROFILE_FOR_SIDE", "STAGE62_DS_FLIP_CONFIRM_SAME_BAR",
                 "STAGE62_LIQUIDITY_CURRENT_PRICE", "STAGE62_PATH_DELTA_NO_RESIDUAL",
                 "STAGE62_KILLER_QUALITY_COUNTED_FAMILIES"):
        assert getattr(cfg, name) is True
