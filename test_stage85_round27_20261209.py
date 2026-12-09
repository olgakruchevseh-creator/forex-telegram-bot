"""Stage85 · round 27 · statistics on small / overlapping samples + journal labels.

C67-1 Next Pivot probability shrink, C80-2 clustered edge statistics,
C82-2 / C82-3 decision-journal labels, C65-3 early-entry label.
"""
import inspect
import random
from datetime import datetime, timedelta, timezone

import pytest

import config as cfg
import decision_journal
import next_pivot_projection as pivot
import ohlc_movement
import research_edge_audit
import robustness_audit
from analysis import Candle


def _walk(n, seed):
    rnd = random.Random(seed)
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    px, out = 1.10, []
    for i in range(n):
        o = px
        c = px + rnd.gauss(0, .0012)
        h = max(o, c) + abs(rnd.gauss(0, .0006))
        low = min(o, c) - abs(rnd.gauss(0, .0006))
        out.append(Candle((start + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"), o, h, low, c))
        px = c
    return out


def _no_zone(*_a, **_k):
    return {"score": 50, "adjust": 0, "touches": 0, "violations": 0, "recency": 0.0, "confirmed": False}


# ───────── C67-1 ─────────
def _projections(monkeypatch, flag, seeds=range(12)):
    monkeypatch.setattr(pivot, "_zone_quality", _no_zone)
    monkeypatch.setattr(cfg, "STAGE85_PIVOT_PROBABILITY_SHRINK", flag, raising=False)
    out = []
    for seed in seeds:
        bars = _walk(900, seed)
        for t in range(300, 900, 15):
            res = pivot._tf_projection("H1", bars[t - 250:t])
            if res:
                out.append(res)
    return out


def test_pivot_probability_is_posterior_predictive(monkeypatch):
    old = _projections(monkeypatch, False, seeds=range(3))
    new = _projections(monkeypatch, True, seeds=range(3))
    assert len(old) == len(new) and old
    a = float(cfg.NEXT_PIVOT_PRIOR_STRENGTH)
    for o, n in zip(old, new):
        assert o["structure"] == n["structure"] and o["side"] == n["side"]   # side never flips
        k = round(o["probability"] / 100 * o["samples"])
        assert abs(n["probability"] - round((k + a) / (o["samples"] + 2 * a) * 100)) <= 1
        assert n["probability"] <= o["probability"]


def test_pivot_noise_rarely_passes_navigator_gate(monkeypatch):
    gate = int(cfg.NEXT_PIVOT_MIN_PROBABILITY)
    old = _projections(monkeypatch, False)
    new = _projections(monkeypatch, True)
    old_rate = sum(r["probability"] >= gate for r in old) / len(old)
    new_rate = sum(r["probability"] >= gate for r in new) / len(new)
    assert old_rate > 0.12          # the bug: ~1/5 of pure noise passed
    assert new_rate < 0.08


# ───────── C80-2 ─────────
def _sent(pair, hour, value):
    t = datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(hours=hour)
    return {"status": "SENT", "pair": pair, "observed_h1_dt": t.isoformat(),
            "horizons_h1": {"3": {"mfe_atr": max(value, 0) + .5, "mae_atr": max(-value, 0) + .5}}}


def test_cluster_overlapping_groups_by_pair_and_horizon():
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    pts = [("EUR/USD", t0, 1.0), ("EUR/USD", t0 + timedelta(hours=1), 3.0),
           ("EUR/USD", t0 + timedelta(hours=3), 5.0),          # 3 h after the start → new cluster
           ("GBP/USD", t0, 7.0), ("USD/JPY", None, 9.0), ("USD/JPY", t0, None)]
    assert sorted(research_edge_audit.cluster_overlapping(pts, 3)) == [2.0, 5.0, 7.0, 9.0]


def test_psr_counts_clusters_not_cards(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE85_EDGE_CLUSTERED_OUTCOMES", True, raising=False)
    rows = []
    for e in range(20):
        v = .4 if e % 3 else -.3
        rows += [_sent("EUR/USD", 6 * e, v), _sent("EUR/USD", 6 * e, v + .01), _sent("EUR/USD", 6 * e + 1, v)]
    psr = robustness_audit._probabilistic_sharpe(rows)
    assert psr["n"] == 20 and psr["n_outcomes"] == 60
    mtrl = robustness_audit._minimum_track_record(rows)
    assert mtrl["n"] == 20


def test_duplicated_cards_no_longer_inflate_psr(monkeypatch):
    rnd = random.Random(5)
    hits = {False: 0, True: 0}
    for trial in range(150):
        rows = []
        for e in range(60):
            pair = rnd.choice(["EUR/USD", "GBP/USD", "USD/JPY"])
            base = rnd.gauss(0, 1)
            for _ in range(rnd.choice([1, 2, 3, 4])):
                rows.append(_sent(pair, 7 * e + rnd.choice([0, 0, 1, 2]), base + rnd.gauss(0, .2)))
        for flag in (False, True):
            monkeypatch.setattr(cfg, "STAGE85_EDGE_CLUSTERED_OUTCOMES", flag, raising=False)
            hits[flag] += robustness_audit._probabilistic_sharpe(rows)["prob_edge_above_benchmark"] >= .95
    assert hits[False] / 150 > .12        # zero true edge, ~20% «устойчиво»
    assert hits[True] / 150 < .10


def test_research_and_direction_calibration_use_clusters():
    assert "research_verdict(_edge_values(rows)" in inspect.getsource(robustness_audit.build)
    import historical_direction_calibration as hdc
    assert "cluster_overlapping" in inspect.getsource(hdc)


# ───────── C82-2 / C82-3 ─────────
def test_journal_age_counts_from_bar_close(monkeypatch):
    now = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(decision_journal, "_now", lambda: now)
    d1 = [Candle("2026-12-07 00:00:00", 1, 1, 1, 1), Candle("2026-12-08 00:00:00", 1, 1, 1, 1)]
    h1 = [Candle("2026-12-08 19:00:00", 1, 1, 1, 1)]
    monkeypatch.setattr(cfg, "STAGE85_JOURNAL_AGE_FROM_CLOSE", True, raising=False)
    out = decision_journal._freshness({"D1": d1, "H1": h1})
    assert out["D1"]["age_min"] == 60.0       # D1 closed 20:00 UTC
    assert out["H1"]["age_min"] == 60.0       # H1 19:00 closed 20:00
    monkeypatch.setattr(cfg, "STAGE85_JOURNAL_AGE_FROM_CLOSE", False, raising=False)
    assert decision_journal._freshness({"D1": d1})["D1"]["age_min"] == 1260.0


def test_journal_h1_label_skips_forming_bar(monkeypatch):
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    h1 = [Candle((now - timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"), 1, 1, 1, 1) for i in (2, 1, 0)]
    monkeypatch.setattr(cfg, "STAGE85_JOURNAL_H1_CLOSED_LABEL", True, raising=False)
    assert decision_journal._last_closed_h1({"H1": h1}) == h1[1].dt
    monkeypatch.setattr(cfg, "STAGE85_JOURNAL_H1_CLOSED_LABEL", False, raising=False)
    assert decision_journal._last_closed_h1({"H1": h1}) == h1[2].dt


# ───────── C65-3 ─────────
def _impulse_then_collapse():
    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    bars, px = [], 1.1000
    for i in range(24):
        o = px; c = px + (.0002 if i % 2 else -.0002)
        bars.append(Candle((start + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"), o, max(o, c) + .0002, min(o, c) - .0002, c))
        px = c
    o = px; c = px + .0030                                    # bullish impulse
    bars.append(Candle((start + timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S"), o, c + .0001, o - .0001, c))
    low = o - .0001
    seq = [c - .0010, low - .0006, low - .0010, low - .0012]  # back through and well beyond the impulse low
    prev = c
    for j, cl in enumerate(seq):
        bars.append(Candle((start + timedelta(hours=25 + j)).strftime("%Y-%m-%d %H:%M:%S"),
                           prev, max(prev, cl) + .0001, min(prev, cl) - .0001, cl))
        prev = cl
    return bars


def test_early_entry_label_beyond_origin(monkeypatch):
    by = {"H1": _impulse_then_collapse()}
    monkeypatch.setattr(cfg, "STAGE85_EARLY_ENTRY_BEYOND_ORIGIN_LABEL", True, raising=False)
    res = ohlc_movement.early_entry_check(by, "LONG")
    assert res["allow"] is True and res["travel_atr"] < -cfg.EARLY_ORIGIN_RETEST_ATR
    assert res["reason"] == "beyond_origin"
    monkeypatch.setattr(cfg, "STAGE85_EARLY_ENTRY_BEYOND_ORIGIN_LABEL", False, raising=False)
    assert ohlc_movement.early_entry_check(by, "LONG")["reason"] == "retest_of_origin"


# ───────── C80-2 class: Setup Memory ─────────
def test_setup_memory_keeps_one_outcome_per_horizon(monkeypatch):
    import setup_memory
    t0 = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    rows = []
    for e in range(6):                     # 6 independent moves …
        for k in (0, 2, 5):                # … each re-signalled 2 and 5 H1 later
            rows.append({"pair": "EUR/USD", "side": "LONG", "session": "", "regime": "",
                         "anchor": (t0 + timedelta(hours=24 * e + k)).isoformat(), "mfe": 1.4, "mae": .3})
    monkeypatch.setattr(setup_memory, "_outcome_rows", lambda: rows)
    monkeypatch.setattr(cfg, "STAGE85_SETUP_MEMORY_HORIZON_CLUSTER", True, raising=False)
    ctx = setup_memory.analyze("EUR/USD", 1)
    assert ctx.samples == 6 and ctx.alignment == 1      # 6/6: Wilson low ≈ 0.69
    monkeypatch.setattr(cfg, "STAGE85_SETUP_MEMORY_HORIZON_CLUSTER", False, raising=False)
    assert setup_memory.analyze("EUR/USD", 1).samples == 18
    # 4 moves re-signalled 3× each: 12 «analogs» used to pass the Wilson gate
    rows[:] = rows[:12]
    monkeypatch.setattr(cfg, "STAGE85_SETUP_MEMORY_HORIZON_CLUSTER", True, raising=False)
    assert setup_memory.analyze("EUR/USD", 1).samples == 4
