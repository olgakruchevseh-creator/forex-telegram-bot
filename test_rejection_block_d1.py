"""Stage: Дневной блок отказа (D1 CRT + rejection block, Лондон, M30)."""
from datetime import datetime, timedelta, timezone

import pytest

import rejection_block_d1 as rb
from analysis import Candle

UTC = timezone.utc


def _bar(t, o, h, l, c):
    return Candle(t.strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c)


def _h1_day(start, o, h, l, c, n=24):
    """24 H1 bars: o → (high at bar 10) → (low at bar 18) → close c."""
    out, prev = [], o
    path = []
    for i in range(n):
        if i < 10:
            p = o + (h - o) * (i + 1) / 10
        elif i < 18:
            p = h + (l - h) * (i - 9) / 8
        else:
            p = l + (c - l) * (i - 17) / 6
        path.append(p)
    for i, p in enumerate(path):
        t = start + timedelta(hours=i)
        out.append(_bar(t, prev, max(prev, p) + 0.0001, min(prev, p) - 0.0001, p))
        prev = p
    out[-1] = _bar(start + timedelta(hours=n - 1), out[-1].open, out[-1].high, out[-1].low, c)
    return out


def _setup_bars():
    # Winter: NY 17:00 = 22:00 UTC. Days (session dates) Mon 7 .. Thu 10 Dec 2026.
    h1 = []
    d0 = datetime(2026, 12, 6, 22, tzinfo=UTC)  # session date Mon 7 Dec
    days = [(1.0800, 1.0840, 1.0780, 1.0830), (1.0830, 1.0850, 1.0800, 1.0810),
            (1.0810, 1.0870, 1.0805, 1.0865),          # A (Wed 9): bullish, high 1.0870
            (1.0865, 1.0905, 1.0835, 1.0850)]          # B (Thu 10): sweeps 1.0870, closes 1.0850 inside
    for k, (o, h, l, c) in enumerate(days):
        if k == 3:
            # B: high early (wick), close bearish 1.0850, low 1.0835
            start = d0 + timedelta(days=k)
            bars, prev = [], o
            path = [1.0870, 1.0885, 1.0895, 1.0904, 1.0890, 1.0875, 1.0866, 1.0860, 1.0855, 1.0850,
                    1.0845, 1.0840, 1.0838, 1.0836, 1.0840, 1.0845, 1.0848, 1.0846, 1.0850, 1.0852,
                    1.0849, 1.0851, 1.0850, 1.0850]
            for i, p in enumerate(path):
                bars.append(_bar(start + timedelta(hours=i), prev, max(prev, p), min(prev, p), p))
                prev = p
            h1 += bars
        else:
            h1 += _h1_day(d0 + timedelta(days=k), o, h, l, c)
    return h1


def _m15_c_day(touch=True, confirm=True, early_target=False):
    """Day C (Fri 11 Dec session) from Thu 22:00 UTC. London 08:00–11:00 UTC (winter)."""
    start = datetime(2026, 12, 10, 22, tzinfo=UTC)
    out, prev = [], 1.0850
    for i in range(int(14 * 4)):  # until 12:00 UTC
        t = start + timedelta(minutes=15 * i)
        hour = t.hour + t.minute / 60
        if early_target and hour < 8:
            p = 1.0850 - (i + 1) * 0.0004
        elif hour < 8:
            p = 1.0850 + 0.00006 * i
        elif hour < 9:
            p = prev + (0.0006 if touch else -0.0001)       # rally into block (> 1.0865)
        elif hour < 9.5 and confirm:
            p = prev - 0.0012                                 # strong bearish M30
        else:
            p = prev - 0.0002
        out.append(_bar(t, prev, max(prev, p), min(prev, p), p))
        prev = p
    return out


def test_day_boundary_new_york():
    t = datetime(2026, 12, 10, 22, tzinfo=UTC)        # 17:00 NY winter
    assert rb.session_date(t).isoformat() == "2026-12-11"
    t2 = datetime(2026, 7, 10, 21, tzinfo=UTC)        # 17:00 NY summer
    assert rb.session_date(t2).isoformat() == "2026-07-11"


def test_london_window_dst():
    w0, _ = rb.london_window(datetime(2026, 12, 11).date())
    assert w0.hour == 8                                # winter 08:00 UTC
    s0, _ = rb.london_window(datetime(2026, 7, 10).date())
    assert s0.hour == 7                                # summer 07:00 UTC


def test_detect_short_block():
    now = datetime(2026, 12, 11, 0, 30, tzinfo=UTC)
    s = rb.detect("EUR/USD", _setup_bars(), now)
    assert s and s["side"] == "SHORT"
    assert s["zone_top"] == pytest.approx(1.0904)
    assert s["zone_bottom"] >= 1.0865 - 1e-9
    assert s["target2"] == pytest.approx(1.0805 - 0.0001, abs=2e-4)
    assert s["c_date"] == "2026-12-11"


def test_full_path_plan_touch_entry():
    h1 = _setup_bars()
    m15 = _m15_c_day()
    s = rb.detect("EUR/USD", h1, datetime(2026, 12, 11, 0, 30, tzinfo=UTC))
    st = rb.evaluate(s, [b for b in m15 if b.dt < "2026-12-11 07:00"], datetime(2026, 12, 11, 7, tzinfo=UTC))
    assert st["status"] == "PLAN"
    st = rb.evaluate(s, [b for b in m15 if b.dt < "2026-12-11 09:00"], datetime(2026, 12, 11, 9, tzinfo=UTC))
    assert st["status"] == "AT_BLOCK"
    st = rb.evaluate(s, m15, datetime(2026, 12, 11, 12, tzinfo=UTC))
    assert st["status"] == "ENTRY", st
    e = st["entry"]
    assert e["stop"] > s["zone_top"] and e["entry"] < s["zone_bottom"]


def test_no_reaction_cancels():
    h1 = _setup_bars()
    s = rb.detect("EUR/USD", h1, datetime(2026, 12, 11, 0, 30, tzinfo=UTC))
    st = rb.evaluate(s, _m15_c_day(confirm=False), datetime(2026, 12, 11, 12, tzinfo=UTC))
    assert st["status"] == "CANCELLED" and st["reason"] in ("NO_REACTION",)


def test_target_taken_in_asia_cancels():
    h1 = _setup_bars()
    s = rb.detect("EUR/USD", h1, datetime(2026, 12, 11, 0, 30, tzinfo=UTC))
    st = rb.evaluate(s, _m15_c_day(early_target=True), datetime(2026, 12, 11, 9, tzinfo=UTC))
    assert st["status"] == "CANCELLED" and st["reason"] == "TARGET_TAKEN_EARLY"


def test_briefing_conflict_line():
    h1 = _setup_bars()
    by = {"H1": h1, "M15": _m15_c_day()}
    lines = rb.briefing_lines("EUR/USD", by, "LONG", datetime(2026, 12, 11, 0, 30, tzinfo=UTC))
    assert lines[0].startswith("🧱 Блок отказа D1: ПРОДАЖИ")
    assert any(x.startswith("⚠️ Блок отказа против направления") for x in lines)
    same = rb.briefing_lines("EUR/USD", by, "SHORT", datetime(2026, 12, 11, 0, 30, tzinfo=UTC))
    assert len(same) == 1


def test_images_render():
    h1 = _setup_bars()
    m15 = _m15_c_day()
    by = {"H1": h1, "M15": m15}
    s = rb.detect("EUR/USD", h1, datetime(2026, 12, 11, 0, 30, tzinfo=UTC))
    assert rb.render_plan(s, by).getbuffer().nbytes > 10000
    st = rb.evaluate(s, m15, datetime(2026, 12, 11, 12, tzinfo=UTC))
    assert rb.render_m30(s, st, by, "ENTRY").getbuffer().nbytes > 10000


def test_m30_aggregation_drops_forming():
    t = datetime(2026, 12, 11, 8, tzinfo=UTC)
    m15 = [_bar(t, 1, 2, 0.5, 1.5), _bar(t + timedelta(minutes=15), 1.5, 3, 1, 2),
           _bar(t + timedelta(minutes=30), 2, 2.5, 1.8, 2.2)]
    m30 = rb.m30_from_m15(m15)
    assert len(m30) == 1 and m30[0].high == 3 and m30[0].close == 2


def test_delivery_cycle_and_followups(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    h1 = _setup_bars()
    m15 = _m15_c_day()
    pair = "EUR/USD"
    monkeypatch.setattr(rb, "_pairs", lambda: [pair])
    # Ночь: план
    market = {pair: {"H1": h1, "M15": [b for b in m15 if b.dt < "2026-12-11 00:00"]}}
    texts = rb.process_market(market, now=datetime(2026, 12, 11, 0, 5, tzinfo=UTC))
    assert len(texts) == 1 and "План на " in texts[0]
    assert rb.image_for_alert(texts[0]) is not None
    assert rb.mark_delivered(texts[0])
    assert rb.process_market(market, now=datetime(2026, 12, 11, 0, 20, tzinfo=UTC)) == []
    # Лондон: цена в блоке
    market[pair]["M15"] = [b for b in m15 if b.dt < "2026-12-11 08:30"]
    texts = rb.process_market(market, now=datetime(2026, 12, 11, 8, 31, tzinfo=UTC))
    assert len(texts) == 1 and "цена в блоке" in texts[0]
    rb.mark_delivered(texts[0])
    # Без реакции до конца окна → отмена отдельным сообщением
    monkeypatch.setattr(rb, "evaluate", lambda s, m, now, ev=None: {
        "status": "CANCELLED", "reason": "NO_REACTION", "m30": [], "touch": None, "entry": None})
    rb.process_market(market, now=datetime(2026, 12, 11, 12, tzinfo=UTC))
    fu = rb.followups(market, now=datetime(2026, 12, 11, 12, tzinfo=UTC))
    assert len(fu) == 1 and "реакции" in fu[0][1]
    rb.mark_followup_delivered(fu[0][0])
    assert rb.followups(market, now=datetime(2026, 12, 11, 12, 5, tzinfo=UTC)) == []
    assert "Отмены" in rb.history_stats(market)


def test_track_tp1_then_be():
    s = {"side": "SHORT", "symbol": "EUR/USD"}
    e = {"close_utc": "2026-12-11T10:00:00+00:00", "entry": 1.0860, "stop": 1.0900,
         "risk": 0.0040, "tp1": 1.0830, "tp2": 1.0790}
    t = datetime(2026, 12, 11, 10, tzinfo=UTC)
    bars = [_bar(t, 1.0860, 1.0862, 1.0828, 1.0835),
            _bar(t + timedelta(minutes=15), 1.0835, 1.0865, 1.0833, 1.0860)]
    ev = rb.track(s, e, bars, t + timedelta(hours=1))
    assert [x["kind"] for x in ev] == ["TP1", "BE"]
    assert ev[-1]["r"] == pytest.approx(0.5 * 30 / 40, abs=0.01)


def test_wiring_sources():
    src = open("bot.py", encoding="utf-8").read()
    assert "await _deliver_rejection_block(context.application" in src
    assert '(rejection_block_d1, "_PENDING_CARDS")' in src
    assert 'CommandHandler("rb_stats"' in src
    import briefing_delivery
    cap = briefing_delivery.compact_pair_caption(
        "━━ 💱 EUR/USD ━━\n📈 НАПРАВЛЕНИЕ: ПОКУПКИ\n🧱 Блок отказа D1: ПРОДАЖИ · зона 1–2\n"
        "⚠️ Блок отказа против направления: брифинг даёт ПОКУПКИ", "W1: " + "x" * 900)
    assert "🧱 Блок отказа D1" in cap and "⚠️ Блок отказа против" in cap
