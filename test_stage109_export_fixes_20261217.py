"""Stage109: стопы «Паттернов», журнал, лимит доллара, тень Sweep, KILLER-3/4, Next Pivot."""
import csv
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import audit_export
import config as cfg
import entry_modules
import h4_open_drive
import h4_open_sweep as sweep
import ict_entry_models
import killer_engine
import patterns
import rejection_block_d1 as rb
import session_projection_reports as spr
import signal_contract
import signal_journal
import signal_navigator
from analysis import Candle

UTC = timezone.utc


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))


def _h1(n=60, close=1.1000, rng=0.0010, start=datetime(2026, 12, 14, tzinfo=UTC)):
    return [Candle((start + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"), close, close + rng / 2, close - rng / 2, close)
            for i in range(n)]


# ── стоп «Паттернов» ─────────────────────────────────────────────
@pytest.mark.parametrize("name", ["Двойное дно", "Бычье поглощение"])
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_pattern_stop_is_never_closer_than_half_atr(side, name, monkeypatch):
    w = 1 if side == "LONG" else -1
    by = {"H1": _h1()}
    monkeypatch.setattr(patterns, "_trigger_close", lambda p, b: 1.1000)
    p = patterns.Pattern(name, side, "H1", 90, 90, "факт", 1.1000 - w * 0.00005, by["H1"][-1].dt)
    card = patterns._fmt("EUR/USD", p, by_tf=by)
    stop = signal_contract.card_invalidation(card)
    assert stop == pytest.approx(1.1000 - w * 0.0005, abs=1e-5)           # 0.5 × ATR 10 п.
    assert signal_navigator._source_invalidation([card], side) == stop     # Навигатор и журнал берут его же
    assert card.count("Отмена:") == 1
    assert f"Ключевой уровень: {p.level:.5f}" in card                      # геометрия не меняется


def test_wide_and_wrong_side_stops_are_untouched():
    by = {"H1": _h1()}
    assert patterns.widened_stop("EUR/USD", "LONG", 1.1, 1.0990, by) is None
    assert patterns.widened_stop("EUR/USD", "LONG", 1.1, 1.1001, by) is None
    assert patterns.widened_stop("EUR/USD", "LONG", 1.1, 1.0999, {}) is None
    quiet = {"H1": _h1(rng=0.0002)}                                        # ATR 2 п.: действует 3 спреда
    assert patterns.min_stop_distance("EUR/USD", quiet) == pytest.approx(3 * sweep.spread_price("EUR/USD"))


def test_flag_off_restores_old_card(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE109_PATTERN_MIN_STOP", False)
    assert patterns.widened_stop("EUR/USD", "LONG", 1.1, 1.09995, {"H1": _h1()}) is None


def test_final_gate_blocks_stop_inside_noise(monkeypatch):
    card = "🧩 ПАТТЕРН ПОДТВЕРЖДЁН\nПара: EUR/USD\nНаправление: LONG\nОтмена: закрытие H1 ниже 1.09990\n"
    companion = ("Пара: EUR/USD\nНаправление: LONG\nНачало маршрута H1: 1.09980\n• TR1 (H1): 1.10100\n", [card])
    monkeypatch.setattr(signal_navigator.movement_progress, "_bars", lambda by, tf: _h1())
    v = signal_navigator.validate_final_trade_route(card, {"EUR/USD": {"H1": _h1()}}, companion)
    assert (v["eligible"], v["reason"]) == (False, "final_stop_too_close")
    ok = card.replace("1.09990", "1.09945")
    assert signal_navigator.validate_final_trade_route(ok, {"EUR/USD": {"H1": _h1()}}, companion)["eligible"]


# ── журнал ───────────────────────────────────────────────────────
@pytest.mark.parametrize("card", [
    "⚡ ПРОБОЙ УРОВНЯ\n💱 Пара: USD/CAD\n🟢 Направление пробоя: LONG\n💪 Качество пробоя: 83/100",
    "ATS\nПара: USD/CAD\nНаправление разворота: LONG\nКачество: 83/100",
    "━━━\n⚡ РЕШЕНИЕ: LONG · USD/CAD\nICT SILVER BULLET\nКачество: 83/100",
    "💱 Пара: USD/CAD\nНаправление: LONG\nКачество: 83/100",
])
def test_every_card_format_reaches_the_journal(card):
    assert signal_journal.record_sent(card, {"USD/CAD": {"H1": _h1(close=1.38)}}, "", source_text=card)
    rows = list(signal_journal._load()["records"].values())
    assert [(r["symbol"], r["side"], r["quality"]) for r in rows] == [("USD/CAD", "LONG", 83)]


# ── лимит доллара ────────────────────────────────────────────────
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)


def _ev(symbol, side, opened=NOW, key=None):
    return {"key": key or f"{symbol}|x", "symbol": symbol, "side": side, "trigger_close_utc": opened.isoformat()}


def _open(mod, *events):
    mod._save({"active": {e["key"]: {"event": e} for e in events}})


def test_usd_side():
    assert entry_modules.usd_side("EUR/USD", "SHORT") == entry_modules.usd_side("USD/CHF", "LONG") == 1
    assert entry_modules.usd_side("EUR/USD", "LONG") == entry_modules.usd_side("USD/JPY", "SHORT") == -1


def test_three_dollar_bets_of_16_december_become_one():
    pend = {}
    got = []
    for s, side in (("EUR/USD", "SHORT"), ("GBP/USD", "SHORT"), ("USD/CHF", "LONG")):
        why = entry_modules.entry_block(_ev(s, side), {}, NOW, pend)
        got.append(why)
        if not why:
            pend[s] = {"event": _ev(s, side), "kind": "entry"}
    assert got == ["", "usd_limit", "usd_limit"]


@pytest.mark.parametrize("mod", [sweep, h4_open_drive, ict_entry_models])
def test_limit_sees_open_trades_of_every_module(mod):
    _open(mod, _ev("EUR/USD", "SHORT", NOW - timedelta(hours=1)))
    assert entry_modules.entry_block(_ev("USD/CHF", "LONG"), {}, NOW) == "usd_limit"
    assert entry_modules.entry_block(_ev("USD/CHF", "SHORT"), {}, NOW) == ""        # другая сторона доллара
    assert entry_modules.entry_block(_ev("EUR/USD", "LONG"), {}, NOW) == "open_opposite"


def test_later_trade_allowed_until_total_cap():
    old = NOW - timedelta(hours=6)
    _open(sweep, _ev("EUR/USD", "SHORT", old))
    assert entry_modules.entry_block(_ev("USD/CHF", "LONG"), {}, NOW) == ""
    _open(h4_open_drive, _ev("AUD/USD", "SHORT", old))
    assert entry_modules.entry_block(_ev("USD/CHF", "LONG"), {}, NOW) == "usd_limit"


def test_undelivered_cards_do_not_cancel_each_other_on_retry():
    e = _ev("EUR/USD", "SHORT")
    sweep._save({"pending": {"a": {"event": _ev("GBP/USD", "SHORT"), "kind": "entry"}}})
    assert entry_modules.entry_block(e, {}, NOW) == "usd_limit"
    assert entry_modules.entry_block(e, {}, NOW, retry=True) == ""
    sweep._save({"pending": {"a": {"event": _ev("GBP/USD", "SHORT", NOW - timedelta(hours=3)), "kind": "entry"}}})
    assert entry_modules.entry_block(e, {}, NOW) == ""                                # забытая очередь не держит


def test_rejection_block_uses_the_same_limit():
    _open(sweep, _ev("EUR/USD", "SHORT", NOW - timedelta(hours=1)))
    e = {"entry": .88, "stop": .878, "tp2": .89, "risk": .002, "close_utc": NOW.isoformat()}
    s = {"symbol": "USD/CHF", "side": "LONG", "key": "k"}
    assert "движение доллара" in rb._not_tradable(s, e, [], {}, NOW)
    state = {"pending": {"d": {"key": "a", "kind": "ENTRY"}},
             "setups": {"a": {"setup": {"symbol": "AUD/USD", "side": "LONG"}, "sent": {},
                              "entry": {"ok": True, "close_utc": NOW.isoformat()}}}}
    assert [q["symbol"] for q in rb._queued_entries(state, "k")] == ["AUD/USD"]
    assert rb._queued_entries(state, "a") == []


def test_limit_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE109_USD_LIMIT", False)
    _open(sweep, _ev("EUR/USD", "SHORT"))
    assert entry_modules.entry_block(_ev("USD/CHF", "LONG"), {}, NOW) == ""
    assert "usd_limit" in sweep.REASON_RU and "usd_limit" in ict_entry_models.SKIP_RU


# ── тень Sweep ───────────────────────────────────────────────────
def test_filtered_sweep_gets_an_outcome_and_reaches_export(monkeypatch):
    freeze_time = pytest.importorskip("freezegun").freeze_time   # нет в GitHub Actions: пропуск только этого теста
    t0 = datetime(2026, 12, 16, 8, tzinfo=UTC)
    m15 = [Candle((t0 + timedelta(minutes=15 * i)).strftime("%Y-%m-%d %H:%M:%S"), 1.1, 1.1005, 1.0995, 1.1)
           for i in range(-40, 12)]
    m15.append(Candle((t0 + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S"), 1.1, 1.1200, 1.0999, 1.119))
    key = f"EUR/USD|{t0.isoformat()}"
    e = {"key": key, "symbol": "EUR/USD", "side": "LONG", "t0": t0.isoformat(), "session": "Лондон", "entry": 1.1,
         "stop": 1.098, "tp1": 1.102, "tp2": 1.104, "risk": .002, "risk_atr": 1.6, "sweep_depth_atr": .3,
         "rejects": ["stop_too_wide"], "trigger_close_utc": (t0 + timedelta(hours=1)).isoformat()}
    monkeypatch.setattr(sweep, "evaluate_window", lambda s, *a, **k: (e, "ok") if s == "EUR/USD" else (None, ""))
    monkeypatch.setattr(cfg, "H4OS_PAIRS", ["EUR/USD"])
    sweep._save({"sent": {key: "skip:stop_too_wide"}})
    with freeze_time("2026-12-16 11:20:00"):
        assert sweep.followups({"EUR/USD": {"M15": m15}}) == []            # только журнал, без сообщений
        sweep.followups({"EUR/USD": {"M15": m15}})                        # повтор не дублирует
        rows = sweep._load()["shadow_results"]
        assert [(r["why"], r["result"]) for r in rows] == [("stop_too_wide", "TP2")]
        assert rows[0]["r"] == entry_modules.net_r("EUR/USD", .002, 1.5)
        assert "стоп шире лимита: 1 · в плюс 1" in sweep.stats_text()
        text, blob = audit_export.build(14)
    assert "чем закончились бы отсеянные" in text
    z = zipfile.ZipFile(io.BytesIO(blob))
    got = list(csv.DictReader(io.StringIO(z.read("sweep_отсев.csv").decode("utf-8-sig"))))
    assert got[0]["why"] == "stop_too_wide"


# ── KILLER-3/4 ───────────────────────────────────────────────────
def test_tier_threshold_is_reachable():
    fams = {"structure", "liquidity", "levels"}
    res = {"score": 46, "tf_views": {"H1": 1, "H4": 1, "D1": 1, "M15": 0, "M5": 0}, "entry": 1.1, "atr": .001,
           "targets": [1.101, 1.10175, 1.1025], "invalidation": 1.0988}
    out = killer_engine._tier_verdict(fams, {f: {"H1"} for f in fams}, res, {}, 1)
    assert (out["tier"], out["tier_reason"]) == (3, "ok")
    res["tf_views"]["H4"] = -1                                                # H4 против — как и раньше, нет
    assert killer_engine._tier_verdict(fams, {f: {"H1"} for f in fams}, res, {}, 1)["tier_reason"] == "h1_h4_not_aligned"
    assert cfg.KILLER_SCORE_THRESHOLD == 84 and cfg.KILLER_MIN_FAMILIES == 5  # торговый KILLER не менялся


# ── Next Pivot в брифинге ────────────────────────────────────────
def _caption(trend, side="LONG", kind="high"):
    return spr.combined_pair_caption({"symbol": "EUR/USD", "trend": trend, "echo": {"result": {"side": "SHORT", "raw_confidence": 70}},
                                      "pivot": {"result": {"side": side, "kind": kind, "current": 1.05,
                                                           "zone_low": 1.07282, "zone_high": 1.09006}}})


def test_counter_trend_pivot_reads_as_pullback():
    down = {"d1": -1, "h4": -1, "h1": 1}
    line = _caption(down).splitlines()[2]
    assert line == "Next Pivot: 🟡 откат вверх к зоне вершин 1.07282–1.09006 · против тренда, не вход"
    assert "Pivot (откат вверх) — локальный крюк" in _caption(down)
    assert _caption({"d1": 1, "h4": 1, "h1": 0}).splitlines()[2].startswith("Next Pivot: 🟢 ЛОНГ · ВЕРШИНЫ")
    assert _caption({}).splitlines()[2].startswith("Next Pivot: 🟢 ЛОНГ")
    up = _caption({"d1": 0, "h4": 1, "h1": 1}, "SHORT", "low").splitlines()[2]
    assert up.startswith("Next Pivot: 🟡 откат вниз к зоне оснований")
