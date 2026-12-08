"""Stage70 · раунд 16: turtle_breakout_context (выбор уровня), macro_price_reaction (ATR по торговым часам, край окна)."""
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import config as cfg
import liquidity_map
import macro_event_journal as macro
import macro_price_reaction as reaction
import ohlc_history_journal as ohlc
import turtle_breakout_context as tb
from analysis import Candle

T0 = datetime(2026, 11, 2, tzinfo=timezone.utc)


def _bar(minutes, o, h, l, c):
    return Candle((T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c)


def _market():
    """Price drifts around 1.1000 for the last 40 M15; earlier it traded near 1.1100."""
    h1 = [_bar(60 * i, 1.1000, 1.1006, 1.0994, 1.1001) for i in range(30)]
    # Stage71: the lifecycle is judged on H1, so the last H1 carries the same sweep+reclaim
    h1[-1] = _bar(60 * 29, 1.0999, 1.1003, 1.0985, 1.1001)
    m15 = [_bar(15 * i, 1.1000, 1.1004, 1.0996, 1.1001 if i % 2 else 1.0999) for i in range(40)]
    # the last two M15 swept 1.0990 and closed back above it (reclaim)
    m15[-2] = _bar(15 * 38, 1.0999, 1.1000, 1.0986, 1.0993)
    m15[-1] = _bar(15 * 39, 1.0993, 1.1003, 1.0985, 1.1001)
    return {"H1": h1, "M15": m15}


def _pool(level, rank, dist):
    return liquidity_map.LiquidityPool("SSL", level, "swing", "H1", rank, "intact", dist)


@pytest.fixture
def pools(monkeypatch):
    holder = {}
    monkeypatch.setattr(liquidity_map, "build_map", lambda symbol, by_tf: holder["pools"])
    return holder


def test_turtle_judges_the_level_price_works_with(pools):
    # high-rank SSL far below, untouched; the swept 1.0990 has a lower rank
    pools["pools"] = [_pool(1.0900, 4, 8.0), _pool(1.0990, 2, 0.9)]
    ctx = tb.analyze_symbol("EUR/USD", _market(), 1)
    assert ctx.level == pytest.approx(1.0990)
    assert ctx.reclaims >= 1


def test_turtle_ignores_level_broken_before_memory_window(pools):
    # 1.1050 SSL: every close in the 32-bar window is already below it (stale break)
    pools["pools"] = [_pool(1.1050, 5, 4.0), _pool(1.0990, 2, 0.9)]
    ctx = tb.analyze_symbol("EUR/USD", _market(), 1)
    assert ctx.level == pytest.approx(1.0990)
    assert ctx.state != "ПРИНЯТИЕ ЦЕНЫ ЗА УРОВНЕМ"
    assert tb.score_delta(ctx, 1) >= 0


def test_turtle_only_stale_levels_is_neutral(pools):
    pools["pools"] = [_pool(1.1050, 5, 4.0)]
    ctx = tb.analyze_symbol("EUR/USD", _market(), 1)
    assert ctx.available and not ctx.level and tb.score_delta(ctx, 1) == 0


def test_turtle_flag_off_restores_rank_choice(pools, monkeypatch):
    monkeypatch.setattr(cfg, "STAGE70_TURTLE_ACTIVE_POOL", False)
    pools["pools"] = [_pool(1.1050, 5, 4.0), _pool(1.0990, 2, 0.9)]
    ctx = tb.analyze_symbol("EUR/USD", _market(), 1)
    assert ctx.level == pytest.approx(1.1050)
    assert ctx.state == "ПРИНЯТИЕ ЦЕНЫ ЗА УРОВНЕМ"


# ------------------------------------------------------------- Macro ATR ----
def _event(tag, title, release, ccy="USD", actual="—"):
    return SimpleNamespace(event_id=tag, title=title, currency=ccy, dt_utc=release,
                           actual=actual, forecast="100K", previous="90K")


def _h1_rows(start, end):
    rows, at, n = [], start, 0
    while at < end:
        if not (at.weekday() == 5 or (at.weekday() == 4 and at.hour >= 22)
                or (at.weekday() == 6 and at.hour < 21)):
            base = 1.1 + 0.0001 * n
            rows.append({"datetime": at.strftime("%Y-%m-%d %H:%M:%S"), "open": base,
                         "high": base + 0.0004, "low": base - 0.0004, "close": base + 0.0001})
            n += 1
        at += timedelta(hours=1)
    return rows


def _monday_setup(tmp_path):
    release = datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)          # Monday 08:00 UTC
    paths = [tmp_path / n for n in ("macro.sqlite", "ohlc.sqlite", "reaction.sqlite")]
    macro.observe([_event("m-1", "Monday release", release, ccy="EUR")],
                  observed_at=release - timedelta(hours=3), path=paths[0])
    macro.observe([_event("m-1", "Monday release", release, ccy="EUR", actual="120K")],
                  observed_at=release + timedelta(minutes=3), path=paths[0])
    as_of = release + timedelta(hours=6)
    with ohlc.init_db(paths[1]) as db:
        ohlc.put_rows(db, "EUR/USD", "H1", _h1_rows(release - timedelta(days=4), release + timedelta(hours=5)),
                      source=ohlc.PROVIDER, as_of=as_of)
    return paths, as_of


def test_monday_release_gets_preevent_atr_across_weekend(tmp_path):
    (m, o, r), as_of = _monday_setup(tmp_path)
    out = reaction.update(macro_path=m, ohlc_path=o, result_path=r, as_of=as_of)
    assert out["records_new"] == 4
    with sqlite3.connect(r) as db:
        atrs = [x for (x,) in db.execute("SELECT atr14_pre FROM macro_h1_reactions")]
    assert all(a is not None and a > 0 for a in atrs)


def test_monday_atr_flag_off_restores_calendar_hours(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "STAGE70_MACRO_ATR_SKIP_WEEKEND", False)
    (m, o, r), as_of = _monday_setup(tmp_path)
    reaction.update(macro_path=m, ohlc_path=o, result_path=r, as_of=as_of)
    with sqlite3.connect(r) as db:
        assert {x for (x,) in db.execute("SELECT atr14_pre FROM macro_h1_reactions")} == {None}


def test_vendor_weekend_quote_does_not_enter_atr():
    release = datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)
    bars = {}
    for row in _h1_rows(release - timedelta(days=4), release):
        ts = datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        bars[ts] = (row["open"], row["high"], row["low"], row["close"], "x")
    clean = reaction._atr_pre(bars, release)
    spiky = dict(bars)
    spiky[datetime(2026, 11, 8, 12, tzinfo=timezone.utc)] = (1.1, 1.2, 1.0, 1.1, "x")  # Sunday noon quote
    assert reaction._atr_pre(spiky, release) == pytest.approx(clean)


def _edge_case(tmp_path):
    first_at = datetime(2026, 11, 6, 12, 30, tzinfo=timezone.utc)
    prior_at = first_at - timedelta(minutes=40)
    m, o, r = (tmp_path / n for n in ("macro.sqlite", "ohlc.sqlite", "reaction.sqlite"))
    macro.observe([_event("p-1", "Prior", prior_at, ccy="EUR"), _event("f-1", "First", first_at)],
                  observed_at=prior_at - timedelta(minutes=30), path=m)
    macro.observe([_event("f-1", "First", first_at, actual="110K")],
                  observed_at=first_at + timedelta(minutes=5), path=m)
    as_of = first_at + timedelta(days=1) - timedelta(minutes=15)      # window opens at 12:15: prior is outside
    with ohlc.init_db(o) as db:
        ohlc.put_rows(db, "EUR/USD", "H1", _h1_rows(first_at.replace(minute=0) - timedelta(hours=20), first_at.replace(minute=0) + timedelta(hours=6)),
                      source=ohlc.PROVIDER, as_of=as_of)
    out = reaction.update(macro_path=m, ohlc_path=o, result_path=r, as_of=as_of, days=1)
    with sqlite3.connect(r) as db:
        overlaps = {x for (x,) in db.execute("SELECT overlap_events FROM macro_h1_reactions")}
    return out, overlaps


def test_release_just_before_window_counts_as_overlap(tmp_path):
    out, overlaps = _edge_case(tmp_path)
    assert out["events_considered"] == 1 and out["records_new"] == 4
    assert overlaps == {1}


def test_window_edge_flag_off_restores_old_count(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "STAGE70_MACRO_OVERLAP_EDGE", False)
    out, overlaps = _edge_case(tmp_path)
    assert overlaps == {0}


# ------------------------------------------------------ Draw on Liquidity ----
def test_draw_on_liquidity_target_is_ahead_of_price(monkeypatch):
    import liquidity_narrative as ln
    bsl = lambda lv, rank, dist: liquidity_map.LiquidityPool("BSL", lv, "swing", "H1", rank, "intact", dist)
    # an old high BELOW price (passed before the 16-M15 status window) with the best rank
    monkeypatch.setattr(liquidity_map, "build_map", lambda s, b: [bsl(1.0960, 5, 0.8), bsl(1.1030, 2, 1.2)])
    x = ln.analyze_symbol("EUR/USD", _market(), 1)
    assert x.level == pytest.approx(1.1030)
    monkeypatch.setattr(liquidity_map, "build_map", lambda s, b: [bsl(1.0960, 5, 0.8)])
    assert ln.analyze_symbol("EUR/USD", _market(), 1) is None
    monkeypatch.setattr(cfg, "STAGE70_DOL_AHEAD_ONLY", False)
    assert ln.analyze_symbol("EUR/USD", _market(), 1).level == pytest.approx(1.0960)
