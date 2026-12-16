"""Stage106: аудит «4 модели ICT» — покрытие M15, незакрытые H4/D1, пятница, тексты, бэктест."""
from datetime import datetime, timedelta, timezone

import pytest

import ict_entry_models as X
from analysis import Candle
from test_stage105_ict_entry_models_20261216 import PAIR, entry, env, ev, market, upto  # noqa: F401


def cut(k, first):
    return {**k, "M15": [b for b in k["M15"] if X._dt(b.dt) >= first]}


@pytest.mark.parametrize("model", [1, 2, 3, 4])
def test_setup_older_than_m15_history_is_not_judged(model):
    """Окно M15 начинается после слома: ни падения, ни чужого входа."""
    e, k = entry(model)
    brk = X._dt(e["break_close_utc"])
    for shift in range(0, 12):
        seen = ev(cut(k, brk + timedelta(minutes=15 * shift)))
        assert e["key"] not in {x["key"] for x in seen}
    ok = next(x for x in ev(cut(k, brk - timedelta(hours=12))) if x["key"] == e["key"])
    assert ok["state"] == "ENTRY"


MON, FRI = datetime(2026, 9, 14, tzinfo=timezone.utc), datetime(2026, 9, 11, 15, tzinfo=timezone.utc)


def test_hole_in_m15_is_not_a_weekend():
    start = FRI                                               # пятница 15:00
    h1 = [start + timedelta(hours=i) for i in range(-5, 6)]
    before = [start - timedelta(minutes=15 * i) for i in range(20, 0, -1)]
    assert not X._m15_covers(start, 20, before + [start + timedelta(hours=4)], h1)
    close = datetime(2026, 9, 11, 21, tzinfo=timezone.utc)    # настоящие выходные — данные целы
    assert X._m15_covers(close, 20, before + [datetime(2026, 9, 13, 21, tzinfo=timezone.utc)],
                         h1 + [datetime(2026, 9, 13, 21, tzinfo=timezone.utc)])


def test_backtest_survives_h1_deeper_than_m15():
    e, k = entry(1)
    first = X._dt(e["break_close_utc"]) + timedelta(hours=1)
    rows = X.backtest(PAIR, cut(k, first)["M15"], k["H1"], k["H4"], k["D1"])
    assert all(X._dt(r["t0"]) >= first for r in rows)


def test_backtest_uses_d1_and_says_when_it_is_missing():
    k = market(1)
    full = X.backtest(PAIR, k["M15"], k["H1"], k["H4"], k["D1"])
    live = {e["key"]: e for e in ev(k)}
    assert all(r["event"] == live[r["event"]["key"]] for r in full if r["event"])
    assert "D1 нет в кэше" not in X.backtest_report(full)
    assert "D1 нет в кэше" in X.backtest_report(X.backtest(PAIR, k["M15"], k["H1"], k["H4"]))


def test_bot_backtest_passes_cached_d1_only_to_this_module(monkeypatch):
    import bot
    k = market(1)
    monkeypatch.setattr(bot, "_h4_backtest_series", lambda: {PAIR: {t: k[t] for t in ("M15", "H1", "H4")}})
    monkeypatch.setattr(bot, "_cached_market_snapshot", lambda: {PAIR: {"D1": k["D1"]}})
    got = []
    real = X.backtest
    monkeypatch.setattr(X, "backtest", lambda *a: got.append(a) or real(*a))
    text, payload = bot._h4_backtest_rows(X)
    assert len(got[0]) == 5 and got[0][4] and "БЭКТЕСТ" in text and payload.startswith(b"symbol")
    monkeypatch.setattr(bot.h4_open_sweep, "backtest", lambda *a: got.append(a) or [])
    bot._h4_backtest_rows(bot.h4_open_sweep)
    assert len(got[1]) == 4


@pytest.mark.parametrize("tf,minutes", [("H4", 240), ("D1", 1440)])
def test_bar_downloaded_before_its_close_is_not_final(tf, minutes):
    class By(dict):
        request_started_by_tf: dict = {}
    bars = [Candle(f"2026-09-{d:02d} 00:00:00", 1.1, 1.2, 1.0, 1.1) for d in (8, 9, 10)]
    by = By({tf: bars})
    close = X.bar_close_utc(X._dt(bars[-1].dt), minutes).timestamp()
    by.request_started_by_tf = {tf: close - 60}
    assert len(X._series(by)[tf]) == 2
    by.request_started_by_tf = {tf: close + 1}
    assert len(X._series(by)[tf]) == 3


def test_no_entry_right_before_weekend(monkeypatch):
    e, k = entry(1)
    tc = X._dt(e["trigger_close_utc"])
    assert "weekend" not in e["rejects"]
    monkeypatch.setattr(X.h4os, "weekend_close_after", lambda t: tc + timedelta(hours=1))
    x = next(x for x in ev(k) if x["key"] == e["key"])
    assert "weekend" in x["rejects"] and "weekend" in X.SKIP_RU


def test_no_entry_text_keeps_timeframe_names(env):
    e, _ = entry(1)
    X._save({"watch": {e["key"]: {"event": e, "end": X.DEAD_RU["FVG_BROKEN"]}}})
    body = X.followups({})[0][1].splitlines()[1]
    assert body == "Зоны входа пробиты закрытием M15."


def test_entry_card_tells_that_zone_changed(env):
    e, k = entry(1)
    tc = X._dt(e["trigger_close_utc"])
    told = {**e, "poi": [1.2, 1.3], "poi_dt": "2026-09-01 00:00:00"}
    X._save({"watch": {e["key"]: {"event": told}}, "sent": {e["key"] + "|wait": "sent"}})
    text = X.process_market({PAIR: upto(k, tc)}, [], tc)[0]
    assert "Зона сменилась" in text and "1.20000–1.30000" in text
    assert X.mark_delivered(text)
    assert "Зона сменилась" not in X.format_entry(e)
