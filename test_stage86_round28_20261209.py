"""Stage86 · round 28 — bot policies C64-3, C64-4, C65-4, C67-8 and PBO rows C85-1."""
from datetime import datetime, timedelta, timezone

import config as cfg
import ict_liquidity_route as ict
import research_edge_audit
import signal_context
import trade_lifecycle as tl

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def _neutral(monkeypatch, session="AMERICA", phase="", bars=0):
    monkeypatch.setattr(tl, "session_character", lambda *a, **k: {
        "session": session, "phase": phase, "status": "OBSERVED",
        "direction": 0, "reason": "", "bars": bars})


# ---------- C64-3 ----------
def test_opposite_active_route_same_pair_is_watch(monkeypatch):
    _neutral(monkeypatch)
    routes = {"EUR/USD": {"status": "ACTIVE", "side": "LONG"}}
    life = tl.evaluate("EUR/USD", "SHORT", {}, [], NOW, active_routes=routes)
    assert life.status == tl.WATCH and life.reason == "opposite_active_route"
    monkeypatch.setattr(cfg, "STAGE86_LIFECYCLE_OPPOSITE_ROUTE", False)
    assert tl.evaluate("EUR/USD", "SHORT", {}, [], NOW, active_routes=routes).reason == "ok_new_entry"


def test_surprise_with_waits_settle_window(monkeypatch):
    _neutral(monkeypatch)
    info = {"mode": tl.NEWS_SURPRISE_WITH, "event": None, "minutes_left": -5, "title": "CPI", "currency": "USD"}
    monkeypatch.setattr(tl, "classify_news", lambda *a, **k: dict(info))
    life = tl.evaluate("EUR/USD", "LONG", {}, [], NOW)
    assert life.status == tl.WATCH and life.reason == "post_surprise_settling"
    assert tl.news_blocks_new_entry("EUR/USD", [], NOW, side=1) is True
    info["minutes_left"] = -20
    assert tl.evaluate("EUR/USD", "LONG", {}, [], NOW).reason == "ok_new_entry"
    assert tl.news_blocks_new_entry("EUR/USD", [], NOW, side=1) is False


# ---------- C64-4 ----------
def test_europe_balance_applies_from_third_closed_h1(monkeypatch):
    _neutral(monkeypatch, "EUROPE", "НАКОПЛЕНИЕ", bars=2)
    assert tl.evaluate("EUR/USD", "LONG", {}, [], NOW).reason == "ok_new_entry"
    _neutral(monkeypatch, "EUROPE", "НАКОПЛЕНИЕ", bars=3)
    assert tl.evaluate("EUR/USD", "LONG", {}, [], NOW).reason == "session_balance"


def test_session_phase_reports_closed_bar_count():
    import session_cycle_context as scc
    assert scc.SessionPhase("EUROPE", "X", bars=4).bars == 4


# ---------- C65-4 ----------
def _ctx(level):
    return ict.ICTRouteContext(1, "ROUTE_CONFLICT", "PREMIUM", "NEUTRAL", "LOW", "CONFIRMED",
                               None, -1, False, conflict_level=level)


def test_ict_soft_conflict_costs_one_hard_costs_three():
    assert ict.conflict_penalty(_ctx("SOFT")) == 1
    assert ict.conflict_penalty(_ctx("HARD")) == 3
    assert ict.score_delta(_ctx("SOFT")) == -1


def test_ict_premium_against_alone_is_soft(monkeypatch):
    class O:  # minimal stand-ins for the shared detectors
        def __init__(self, **kw): self.__dict__.update(kw)
    monkeypatch.setattr(ict.premium_discount, "analyze_symbol", lambda *a: O(alignment=-1, position="PREMIUM"))
    monkeypatch.setattr(ict.idm, "analyze_symbol", lambda *a: None)
    monkeypatch.setattr(ict.liquidity_context, "analyze_symbol", lambda *a: O(
        residual_state="OPEN", sweep_side="", sweep_reclaimed=False, erl_target=None))
    monkeypatch.setattr(ict.structure_context, "analyze_symbol", lambda *a: O(state="CONFIRMED"))
    monkeypatch.setattr(ict.structure_context, "alignment", lambda s, side: 1)
    ctx = ict.analyze_symbol("EUR/USD", {}, 1)
    assert ctx.state == "ROUTE_CONFLICT" and ctx.conflict_level == "SOFT"
    monkeypatch.setattr(ict.structure_context, "alignment", lambda s, side: -1)
    assert ict.analyze_symbol("EUR/USD", {}, 1).conflict_level == "HARD"


# ---------- C67-8 ----------
def _vctx(progress):
    return {"progress": progress, "mode": "TRANSITION", "against_h4": False, "junior_n": 3,
            "directed_gap": 0.1, "weak_reversal": False, "structure_state": "", "side": "LONG", "h4_zz": -1}


def test_transition_checked_like_pullback():
    assert signal_context.verdict(_vctx(30)) == (False, "late_pullback")
    assert signal_context.verdict(_vctx(20)) == (True, "transition")
    assert "ПЕРЕХОД" in signal_context._mode_line(_vctx(20), "transition")


def test_transition_flag_off_restores_local(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE86_TRANSITION_AS_PULLBACK", False)
    assert signal_context.verdict(_vctx(30)) == (True, "local")


# ---------- C85-1 ----------
def test_pbo_rows_cluster_overlapping_pair_hours():
    t = datetime(2026, 11, 2, 10)
    keys = [("EUR/USD", t), ("EUR/USD", t + timedelta(hours=1)), ("EUR/USD", t + timedelta(hours=4)),
            ("GBP/USD", t)]
    rows = [[1.0, 0.0], [3.0, 2.0], [5.0, 5.0], [7.0, 7.0]]
    out = research_edge_audit.cluster_matrix_rows(keys, rows, 4)
    assert len(out) == 3
    assert [2.0, 1.0] in out and [5.0, 5.0] in out and [7.0, 7.0] in out
