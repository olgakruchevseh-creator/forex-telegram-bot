"""Stage107: доработки после полного аудита."""
import json
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import config as cfg
import entry_modules as em
import h4_open_drive as drive
import h4_open_sweep as sweep
import ict_entry_models as ict
import market_hours as mh
import rejection_block_d1 as rb
import signal_journal
import test_rejection_block_d1 as T
from analysis import Candle

U = timezone.utc
P = "EUR/USD"


def C(t, o, h, l, c):
    return Candle(t.strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c)


# ── праздники ──
def test_holiday_window_and_bars():
    eve, xmas = datetime(2026, 12, 24, 21, tzinfo=U), datetime(2026, 12, 25, 10, tzinfo=U)
    assert not mh.holiday_closed(eve) and mh.holiday_closed(eve + timedelta(hours=1)) and mh.holiday_closed(xmas)
    assert not mh.is_trading_h1("2026-12-25 10:00:00") and mh.is_trading_h1("2026-12-24 21:00:00")
    assert mh.is_weekend_bar("2026-12-25", "D1") and not mh.is_weekend_bar("2026-12-24", "D1")
    assert mh.is_weekend_bar("2026-12-25 20:00:00", "H4")          # праздник переходит в выходные
    assert not mh.is_weekend_bar("2026-12-24 20:00:00", "H4")      # ещё есть торговые часы
    assert mh.entries_blocked(datetime(2026, 12, 24, 18, tzinfo=U)) and mh.entries_blocked(xmas)
    assert not mh.entries_blocked(datetime(2026, 12, 24, 15, tzinfo=U))
    assert not mh.entries_blocked(datetime(2026, 12, 28, 9, tzinfo=U))


def test_holiday_does_not_age_the_data():
    # Чт 22:00 → Вс 21:00 UTC: рынок закрыт, возраст свечи почти не растёт.
    a, b = datetime(2026, 12, 24, 22, tzinfo=U), datetime(2026, 12, 27, 21, tzinfo=U)
    assert mh.trading_age_minutes(a, b) == 0
    assert mh.closure_minutes_between(datetime(2026, 12, 18, 22, tzinfo=U), datetime(2026, 12, 21, 0, tzinfo=U)) == 47 * 60
    # 25.12.2027 — суббота: выходные и праздник не считаются дважды.
    assert mh.closure_minutes_between(datetime(2027, 12, 24, 22, tzinfo=U), datetime(2027, 12, 26, 21, tzinfo=U)) == 47 * 60


def test_holiday_in_modules():
    assert sweep.session_opens_between(datetime(2026, 12, 25, tzinfo=U), datetime(2026, 12, 25, 23, tzinfo=U)) == []
    assert rb.next_trading_date(date(2026, 12, 24)) == date(2026, 12, 28)
    assert sweep.weekend_close_after(datetime(2026, 12, 24, 10, tzinfo=U)) == datetime(2026, 12, 24, 22, tzinfo=U)
    assert sweep.weekend_close_after(datetime(2026, 12, 16, 10, tzinfo=U)) == datetime(2026, 12, 18, 22, tzinfo=U)


def test_journal_matures_across_holiday_weekend():
    entry = datetime(2026, 12, 24, 20, tzinfo=U)
    bars = [C(entry + timedelta(hours=i), 1, 1, 1, 1) for i in range(0, 110)]
    got = signal_journal._future_bars({"entry_dt": entry.isoformat()}, bars, 8)
    assert len(got) == 8 and got[0].dt == "2026-12-24 21:00:00" and got[1].dt == "2026-12-27 21:00:00"


# ── блок отказа ──
def _rb(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(rb, "_pairs", lambda: [P])
    monkeypatch.setattr(cfg, "RB_MIN_RR", 1.0)
    h1, m = T._setup_bars(), T._m15_c_day()
    s = rb.detect(P, h1, datetime(2026, 12, 11, 9, tzinfo=U))
    e = rb.evaluate(s, m, datetime(2026, 12, 11, 12, tzinfo=U))["entry"]
    ct = rb._dt(e["close_utc"])
    return h1, [b for b in m if rb._dt(b.dt) < ct], s, e, ct


@pytest.mark.parametrize("kind", ["ok", "stop", "tp2", "run"])
def test_rb_price_checked_before_send(monkeypatch, tmp_path, kind):
    h1, keep, s, e, ct = _rb(monkeypatch, tmp_path)
    x, r = e["entry"], e["risk"]
    bar = {"ok": (x, x + r * .1, x - r * .1, x), "stop": (x, e["stop"] + .0001, x, x),
           "tp2": (x, x, e["tp2"] - .0001, x), "run": (x, x, x - r * .8, x - r * .7)}[kind]
    market = {P: {"H1": h1, "M15": keep + [C(ct, *bar)]}}
    out = rb.process_market(market, [], ct + timedelta(minutes=16))
    assert bool(out) == (kind == "ok")
    if kind != "ok":
        row = rb._load()["setups"][s["key"]]
        assert row["sent"]["ENTRY"] == "late" and row["late_why"]
        assert rb.process_market(market, [], ct + timedelta(minutes=17)) == []


def test_rb_calendar_warning(monkeypatch, tmp_path):
    h1, keep, _s, _e, ct = _rb(monkeypatch, tmp_path)
    market = {P: {"H1": h1, "M15": keep}}
    assert "календарь недоступен" in rb.process_market(market, [], ct + timedelta(minutes=1), news_ok=False)[0]
    assert "календарь недоступен" not in rb.process_market(market, [], ct + timedelta(minutes=2))[0]


# ── встречные сделки ──
def test_opposite_trade_seen_by_every_module(monkeypatch, tmp_path):
    h1, keep, s, e, ct = _rb(monkeypatch, tmp_path)
    market = {P: {"H1": h1, "M15": keep}}
    now = ct + timedelta(minutes=1)
    assert em.opposite(P, "LONG", market, now) == ""
    rb.mark_delivered(rb.process_market(market, [], now)[0])
    assert em.opposite(P, "LONG", market, now) == "Блок отказа D1" and em.opposite(P, "SHORT", market, now) == ""
    # Лондонская сделка Sweep видна и на свече Нью-Йорка.
    sweep._save({"active": {f"{P}|t": {"event": {"symbol": "GBP/USD", "side": "LONG"}}}})
    assert em.opposite("GBP/USD", "SHORT", market, now) == "H4 Open Sweep"
    monkeypatch.setattr(cfg, "STAGE107_OPPOSITE_GUARD", False)
    assert em.opposite("GBP/USD", "SHORT", market, now) == ""


def test_closed_trade_is_not_open(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    t = datetime(2026, 12, 15, 9, tzinfo=U)
    ev = {"symbol": P, "side": "LONG", "entry": 1.1, "stop": 1.099, "risk": .001, "tp1": 1.101, "tp2": 1.102,
          "trigger_close_utc": t.isoformat()}
    sweep._save({"active": {"k": {"event": ev}}})
    flat, hit = C(t, 1.1, 1.1002, 1.0998, 1.1), C(t, 1.1, 1.1, 1.0985, 1.0986)
    assert em.opposite(P, "SHORT", {P: {"M15": [flat]}}, t) == "H4 Open Sweep"
    assert em.opposite(P, "SHORT", {P: {"M15": [hit]}}, t) == ""


# ── журнал и спред ──
def test_module_entry_reaches_common_journal(monkeypatch, tmp_path):
    h1, keep, s, e, ct = _rb(monkeypatch, tmp_path)
    flat = [C(ct - timedelta(hours=k), 1.0862, 1.0866, 1.0858, 1.0862) for k in range(14, 0, -1)]
    market = {P: {"H1": h1 + flat, "M15": keep}}
    monkeypatch.setattr(rb, "detect", lambda *a, **k: s)
    text = rb.process_market(market, [], ct + timedelta(minutes=1))[0]
    event = em.entry_event(rb, text)
    rb.mark_delivered(text)
    assert em.journal_entry(rb, event, market) and not em.journal_entry(rb, event, market)
    rec = next(iter(signal_journal._load()["records"].values()))
    assert rec["source"] == "Блок отказа D1" and rec["card_status"] == "OPEN" and rec["status"] == "OPEN"
    bar = C(ct, e["entry"], e["stop"] + .0005, e["entry"], e["stop"])
    fid, txt = rb.followups({P: {"M15": keep + [bar]}}, ct + timedelta(minutes=16))[0]
    rb.mark_followup_delivered(fid)
    assert em.sync_results() == 1 and em.sync_results() == 0
    rec = next(iter(signal_journal._load()["records"].values()))
    want = round(-1 - sweep.spread_price(P) / e["risk"], 2)
    assert rec["card_status"] == "SL" and rec["card_r"] == want and want < -1 and f"{want:+.2f}R" in txt
    assert "входов 1 · закрыто 1" in "\n".join(em.report_lines(ct - timedelta(hours=1), ct + timedelta(hours=1)))
    import module_weights
    assert "Блок отказа D1" in module_weights.format_report(signal_journal._load()["records"])


# ── 4 модели ICT: свежесть зоны ──
def test_zone_visits_are_causal():
    t0 = datetime(2026, 12, 1, tzinfo=U)
    lows = [1.2, 1.2, 1.09, 1.2, 1.09, 1.08, 1.2, 1.09]
    bars = [C(t0 + timedelta(hours=4 * i), 1.21, 1.22, lo, 1.21) for i, lo in enumerate(lows)]
    v = ict._visits(bars, 0, 1.10, 240)
    assert v == [t0 + timedelta(hours=16), t0 + timedelta(hours=28)]       # последний заход ещё идёт
    z = {"tf": "H4", "kind": "FVG", "low": 1.08, "high": 1.10, "formed": t0, "dead": None, "visits": v}
    used = {**z, "low": 1.085}                                             # уже, но отработана
    fresh = {**z, "visits": []}
    assert ict._zone_at([used, fresh], t0 + timedelta(hours=30), 1.09, 0.05)["used"] == 0
    assert ict._zone_at([z], t0 + timedelta(hours=20), 1.09, 0.05)["used"] == 1
    assert not ict._zone_spent({"zone_visits": 1}) and ict._zone_spent({"zone_visits": 2})


# ── старые модули ──
def test_edge_recovers(monkeypatch):
    import edge_estimator as edge
    state = {"book": {"equity": .9, "peak": 1.0, "muted": True, "open": {}, "recent": [-.01] * 12}}
    t = datetime(2026, 12, 7, tzinfo=U)
    for i in range(20):
        assert edge.paper_snapshot(state)[2]
        state["book"].setdefault("shadow_open", {})[P] = {"dt": C(t, 1, 1, 1, 1).dt, "price": 1.0, "side": "ЛОНГ", "cost": 0}
        edge._settle_shadow(state, P, [C(t, 1, 1, 1, 1), C(t + timedelta(hours=1), 1, 1.01, 1, 1.01)])
        t += timedelta(hours=1)
    assert not edge.paper_snapshot(state)[2]


def test_levels_decay_by_hours(monkeypatch):
    import levels
    now = [1_000_000.0]
    monkeypatch.setattr(levels, "_now", lambda: now[0])
    z = levels.zone_from_dict(dict(zone_id="z", symbol=P, kind="support", low=1, high=1.1, mid=1.05, tfs=["H4"],
                                   strength=80, reactions=3, created_ts=now[0], last_test_ts=0, last_event="",
                                   last_event_ts=now[0], state="активна", sent_events=[]))
    for _ in range(60):
        out = levels.attach_existing({"z": z}, [])
        now[0] += 60
    assert out[0].strength == 80
    levels.attach_existing({"z": z}, [])
    assert z.strength == 76


def test_levels_note_keeps_card_contract():
    import levels
    import signal_contract
    z = SimpleNamespace(symbol=P, low=1.08, high=1.081)
    note = levels._other_events_note([(3, z, "break", "", "LONG")] * 5)
    assert "пробой зоны 1.08000–1.08100" in note and "и ещё 2" in note
    card = "⚡ ПРОБОЙ УРОВНЯ\nПара: EUR/USD\nНаправление: SHORT"
    assert signal_contract.side_of(card + "\n\n" + note) == "SHORT" == signal_contract.side_of(card)


def test_fvg_expires():
    import imbalance
    t = datetime(2026, 12, 1, tzinfo=U)
    bars = [C(t + timedelta(hours=i), 1.2, 1.21, 1.19, 1.2) for i in range(125)]
    z = imbalance.FvgZone("id", P, "H1", "LONG", 1.0, 1.01, bars[0].dt, 80, 76, [], 0.0)
    imbalance._update_zone(z, bars[:121]); assert not z.invalid
    imbalance._update_zone(z, bars[:122]); assert z.invalid and z.status == "ЗОНА УСТАРЕЛА"


def test_disbalance_d1_stale():
    import disbalance
    sig = SimpleNamespace(tf="D1", dt="2026-12-15")                       # закрылась 15.12 20:00 UTC
    h1 = lambda h, d=15: [C(datetime(2026, 12, d, h, tzinfo=U), 1, 1, 1, 1)]
    assert not disbalance._stale_impulse(sig, h1(20)) and not disbalance._stale_impulse(sig, h1(1, 16))
    assert disbalance._stale_impulse(sig, h1(6, 16))
    assert not disbalance._stale_impulse(SimpleNamespace(tf="H4", dt="2026-12-15"), h1(6, 16))


def test_setup_memory_own_source(monkeypatch):
    import setup_memory
    rows = [dict(pair=P, side="LONG", session="", regime="", anchor="", mfe=0.1, mae=1.5, sources={"Levels"})] * 40
    rows += [dict(pair=P, side="LONG", session="", regime="", anchor="", mfe=2, mae=0.1, sources={"Killer"})] * 20
    monkeypatch.setattr(setup_memory, "_outcome_rows", lambda: rows)
    assert setup_memory.analyze(P, 1).samples == 60
    own = setup_memory.analyze(P, 1, own_source="KILLER")
    assert own.samples == 20 and own.alignment == 1 and own.source.endswith("KILLER")
    monkeypatch.setattr(setup_memory, "_outcome_rows", lambda: rows[:50])
    assert setup_memory.analyze(P, 1, own_source="KILLER").samples == 50   # своих мало — общая история


def test_reversal_titles_not_flip():
    import notification_guard as g
    assert g._is_reversal("━━━\n↘️ ЛОЖНЫЙ ПРОБОЙ СОПРОТИВЛЕНИЯ\n━━━")
    assert not g._is_reversal("━━━\n⚡ ПРОБОЙ УРОВНЯ\n━━━\nПара: EUR/USD\nпосле снятие ликвидности")


def test_livermore_reads_only_tail(monkeypatch, tmp_path):
    import livermore_observer as lo
    p = tmp_path / "l.jsonl"
    monkeypatch.setenv("LIVERMORE_JOURNAL_PATH", str(p))
    p.write_text("".join(json.dumps({"symbol": P, "h1": f"2026-01-{i:06d}"}) + "\n" for i in range(20000)))
    assert not lo.journal({"available": True, "symbol": P, "h1": "2026-01-019999"})
    assert lo.journal({"available": True, "symbol": P, "h1": "2026-02-01"})


def test_news_marks_pruned(monkeypatch, tmp_path):
    import briefing
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    old, new = time.time() - 30 * 86400, time.time()
    out = briefing.persist_state({"news_warned": {"old": old, "new": new}})
    assert list(out["news_warned"]) == ["new"]


def test_retest_image_survives_retry(monkeypatch, tmp_path):
    import retest_confirmation as rc
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    bars = [C(datetime(2026, 12, 14, tzinfo=U) + timedelta(hours=i), 1.1, 1.101, 1.099, 1.1) for i in range(30)]
    monkeypatch.setattr(rc.stage27a, "prune", lambda *a, **k: None)
    ev = {"symbol": P, "side": "LONG", "level": 1.1, "confirm_tf": "H1", "tf": "H4"}
    rc._save({"bootstrapped": True, "setups": {}, "pending": {"d": {"setup_id": "s", "text": "КАРТОЧКА", "event": ev}}})
    rc._RETEST_CHART_CACHE.clear()
    assert "КАРТОЧКА" in rc.process_market({P: {"H1": bars}}, {})
    assert rc.image_for_alert("КАРТОЧКА") is not None and rc.image_for_alert("КАРТОЧКА") is not None


def test_fetch_does_not_block_loop(monkeypatch):
    import asyncio
    import bot
    monkeypatch.setattr(bot, "fetch_market", lambda key, force=False: time.sleep(.3) or {"force": force})

    async def run():
        ticks = 0
        task = asyncio.create_task(bot._fetch_market_async("k", force=True))
        while not task.done():
            await asyncio.sleep(.01); ticks += 1
        return ticks, task.result()
    ticks, res = asyncio.run(run())
    assert ticks > 10 and res == {"force": True}


def test_navigator_pullback_retried_until_delivered(monkeypatch, tmp_path):
    import signal_navigator as N
    import test_stage63_round9_navigator_guard_20261207 as T63
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    N._save({"active": {P: T63._route()}})
    rows = [(1.1, 1.101, 1.099, 1.1), (1.1000, 1.1060, 1.0995, 1.1055)]
    T63._run(T63._h1_day(rows))
    rows.append((1.1055, 1.1058, 1.1010, 1.1015))
    first = T63._run(T63._h1_day(rows))
    again = T63._run(T63._h1_day(rows))                       # Telegram не принял — сообщение строится снова
    assert first and first == again and "ОТКАТ" in first[0]
    assert N.mark_lifecycle_delivered(again[0])
    assert T63._run(T63._h1_day(rows)) == []
    assert N._load()["active"][P]["pullback_open"] is True
    assert N._load()["pending_lifecycle"] == {}


def test_old_levels_state_loads():
    import levels
    raw = dict(zone_id="z", symbol=P, kind="support", low=1, high=1.1, mid=1.05, tfs=["H4"], strength=80, reactions=3,
               created_ts=1.0, last_test_ts=0, last_event="", last_event_ts=1.0, state="активна", sent_events=[])
    assert levels.zone_from_dict(raw).decay_ts == 0.0
