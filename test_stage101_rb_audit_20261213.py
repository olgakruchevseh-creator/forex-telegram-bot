"""Stage 101: микроаудит Блока отказа D1 — неполный день, промежуточный H1, тишина после «цена в блоке»."""
from datetime import datetime, timedelta, timezone

import rejection_block_d1 as rb
from analysis import SeriesByTF
from test_rejection_block_d1 import _m15_c_day, _setup_bars

UTC = timezone.utc
T = lambda h, m=0: datetime(2026, 12, 11, h, m, tzinfo=UTC)


def _cut(bars, t):
    return [b for b in bars if datetime.fromisoformat(b.dt).replace(tzinfo=UTC) + timedelta(minutes=15) <= t]


def test_day_without_last_hour_is_not_closed():
    h1 = _setup_bars()[:-1]  # последний час дня B (21:00 UTC) ещё не пришёл
    assert rb.detect("EUR/USD", h1, datetime(2026, 12, 10, 22, 6, tzinfo=UTC)) is None
    # данных нет слишком долго — решение по часам, как раньше
    assert rb.detect("EUR/USD", h1, datetime(2026, 12, 10, 23, 31, tzinfo=UTC)) is not None


def test_day_settles_after_ny_close():
    h1 = _setup_bars()
    assert rb.detect("EUR/USD", h1, datetime(2026, 12, 10, 22, 1, tzinfo=UTC)) is None
    assert rb.detect("EUR/USD", h1, datetime(2026, 12, 10, 22, 5, tzinfo=UTC)) is not None


def test_h1_downloaded_before_close_is_provisional():
    h1 = _setup_bars()
    by = SeriesByTF({"H1": h1})
    by.request_started_by_tf = {"H1": datetime(2026, 12, 10, 21, 59, tzinfo=UTC).timestamp()}
    assert rb._h1(by)[-1].dt == "2026-12-10 20:00:00"
    assert rb.briefing_lines("EUR/USD", by, now=datetime(2026, 12, 10, 22, 6, tzinfo=UTC)) == []


def test_daily_range_excludes_rejection_candle():
    h1 = _setup_bars()
    now = T(7)
    days = rb.ny_days(h1, now)
    before = [d.high - d.low for d in days[:-1]]
    assert abs(rb.detect("EUR/USD", h1, now)["datr"] - sum(before) / len(before)) < 1e-12


def _deliver(market, now):
    for txt in rb.process_market(market, now=now):
        rb.mark_delivered(txt)


def test_cancel_after_wait_card_without_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(rb, "_pairs", lambda: ["EUR/USD"])
    monkeypatch.setattr(rb, "_m15", lambda by: by["M15"])
    m15 = _m15_c_day(confirm=False)
    market = {"EUR/USD": {"H1": _setup_bars(), "M15": _cut(m15, T(8, 31))}}
    _deliver(market, T(8, 31))  # бот увидел сетап уже в Лондоне: план пропущен, ушло «цена в блоке»
    row = next(iter(rb._load()["setups"].values()))
    assert row["sent"] == {"PLAN": "skipped", "AT_BLOCK": "sent"}
    market["EUR/USD"]["M15"] = m15
    rb.process_market(market, now=T(12, 5))
    fu = rb.followups(market, now=T(12, 5))
    assert any(fid.endswith("|CANCEL") for fid, _ in fu)


def test_late_entry_notice(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(rb, "_pairs", lambda: ["EUR/USD"])
    monkeypatch.setattr(rb, "_m15", lambda by: by["M15"])
    m15 = _m15_c_day()
    market = {"EUR/USD": {"H1": _setup_bars(), "M15": _cut(m15, T(7))}}
    _deliver(market, T(7))  # план ушёл
    market["EUR/USD"]["M15"] = _cut(m15, T(12))
    rb.process_market(market, now=T(12))  # бот был недоступен: подтверждение в 09:30, сейчас 12:00
    row = next(iter(rb._load()["setups"].values()))
    assert row["sent"]["ENTRY"] == "late"
    fu = rb.followups(market, now=T(12))
    late = [t for fid, t in fu if fid.endswith("|LATE")]
    assert late and ("не догоняем" in late[0] or "сделки нет" in late[0])
    for fid, _ in fu:
        rb.mark_followup_delivered(fid)
    line = rb.briefing_lines("EUR/USD", market["EUR/USD"], now=T(12))[0]
    assert "вход дан" not in line and "опоздала" in line
    assert not rb.followups(market, now=T(12, 1))
    assert not rb._load().get("journal")  # опоздание — не сделка, в журнал не идёт


def test_time_exit_waits_for_bars_up_to_hold_end():
    s = rb.detect("EUR/USD", _setup_bars(), T(7))
    m15 = _m15_c_day()
    st = rb.evaluate(s, _cut(m15, T(11)), T(11))
    e = st["entry"]
    import h4_open_sweep
    start = datetime.fromisoformat(e["close_utc"])
    hold_end = min(start + timedelta(hours=30), h4_open_sweep.weekend_close_after(start))
    # свечи только до 12:00, а «сейчас» — сразу после конца удержания: решать по времени рано
    ev = rb.track(s, e, m15, hold_end + timedelta(minutes=5))
    assert not any(x["kind"] == "TIME" for x in ev)
    ev = rb.track(s, e, m15, hold_end + timedelta(minutes=95))
    assert ev and ev[-1]["final"]
