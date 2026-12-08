"""Stage79: C75-6 (vendor D1 closes 20:00 UTC of its label day) + round 22."""
from __future__ import annotations

import asyncio
import inspect
import math
from datetime import datetime, timedelta, timezone

import pytest

import analysis
import config as cfg
from analysis import Candle

UTC = timezone.utc


class _FixedNow(datetime):
    fixed = datetime(2026, 12, 8, 20, 30, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.fixed if tz is None else cls.fixed.astimezone(tz)


def _d1(day0: datetime, n: int) -> list[Candle]:
    return [Candle((day0 + timedelta(days=i)).strftime("%Y-%m-%d"), 1.1, 1.2, 1.0, 1.1 + i * 1e-4)
            for i in range(n)]


# ── C75-6: one rule for the close of a vendor D1 ──

def test_bar_close_utc_d1_is_20utc_of_label_day():
    assert analysis.bar_close_utc(datetime(2026, 12, 8), 1440) == datetime(2026, 12, 8, 20)
    aware = analysis.bar_close_utc(datetime(2026, 12, 8, tzinfo=UTC), 1440)
    assert aware == datetime(2026, 12, 8, 20, tzinfo=UTC) and aware.tzinfo is not None
    # Other TFs and non-midnight labels keep open + length.
    assert analysis.bar_close_utc(datetime(2026, 12, 8, 4), 240) == datetime(2026, 12, 8, 8)
    assert analysis.bar_close_utc(datetime(2026, 12, 8, 3), 1440) == datetime(2026, 12, 9, 3)
    assert analysis.bar_open_utc(datetime(2026, 12, 8), 1440) == datetime(2026, 12, 7, 20)


def test_bar_close_utc_flag_off_restores_24h(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE79_D1_VENDOR_CLOSE_20UTC", False)
    assert analysis.bar_close_utc(datetime(2026, 12, 8), 1440) == datetime(2026, 12, 9)


def test_closed_candles_keeps_d1_closed_at_20utc(monkeypatch):
    monkeypatch.setattr(analysis, "datetime", _FixedNow)
    bars = _d1(datetime(2026, 11, 29), 10)          # last label 08.12
    assert bars[-1].dt == "2026-12-08"
    _FixedNow.fixed = datetime(2026, 12, 8, 20, 30, tzinfo=UTC)
    assert analysis.closed_candles(bars, 1440)[-1].dt == "2026-12-08"   # old rule: dropped until 24:00
    _FixedNow.fixed = datetime(2026, 12, 8, 19, 30, tzinfo=UTC)
    assert analysis.closed_candles(bars, 1440)[-1].dt == "2026-12-07"   # forming bar never counts
    # Next-day label already emitted at 20:30 is still forming.
    _FixedNow.fixed = datetime(2026, 12, 8, 20, 30, tzinfo=UTC)
    nxt = bars + [Candle("2026-12-09", 1.1, 1.2, 1.0, 1.1)]
    assert analysis.closed_candles(nxt, 1440)[-1].dt == "2026-12-08"


def test_bot_d1_cache_refreshes_at_vendor_close():
    import bot
    hit = {"candles": _d1(datetime(2026, 11, 29), 10),
           "request_started_at": datetime(2026, 12, 8, 19, 0, tzinfo=UTC).timestamp()}
    now = datetime(2026, 12, 8, 20, 5, tzinfo=UTC).timestamp()
    # A 19:00 copy of the 08.12 bar is partial: it must be refetched at 20:00,
    # otherwise closed_candles would now treat the partial bar as closed.
    assert bot._cache_outlived_bar_close(hit, "D1", now) is True


def test_live_briefing_anchor_includes_d1_closed_at_20():
    import live_briefing
    market = {p: {"D1": _d1(datetime(2026, 11, 29), 10)} for p in cfg.PAIRS}
    frozen = live_briefing.anchored_market(market, datetime(2026, 12, 8, 20, 0, tzinfo=UTC))
    assert frozen[cfg.PAIRS[0]]["D1"][-1].dt == "2026-12-08"
    frozen = live_briefing.anchored_market(market, datetime(2026, 12, 8, 19, 0, tzinfo=UTC))
    assert frozen[cfg.PAIRS[0]]["D1"][-1].dt == "2026-12-07"


def test_consumers_use_vendor_close():
    import liquidity_map, chain_entries, multi_tf_currency_strength as mts
    assert liquidity_map._close_iso(Candle("2026-12-08", 1, 1, 1, 1), 1440) == "2026-12-08T20:00:00"
    # Last H1 inside the D1 labelled 08.12 is 19:00, not 23:00 (that one is in 09.12).
    assert chain_entries._last_h1_inside([], "2026-12-08 00:00:00", 1440) == "2026-12-08 19:00:00"
    closed = mts._closed(_d1(datetime(2026, 11, 29), 10), 1440, datetime(2026, 12, 8, 20, 0, tzinfo=UTC))
    assert closed[-1][0].date().isoformat() == "2026-12-08"


def test_market_data_coherence_d1_closed_list():
    import market_data_coherence as mdc
    bars = [Candle((datetime(2026, 11, 29) + timedelta(days=i)).strftime("%Y-%m-%d %H:%M:%S"),
                   1.1, 1.2, 1.0, 1.1) for i in range(10)]
    closed, err = mdc.validated_closed(bars, "D1", datetime(2026, 12, 8, 20, 0, tzinfo=UTC))
    assert not err and closed[-1].dt.startswith("2026-12-08")


def _h1_and_vendor_d1(days: int = 12):
    """H1 path and D1 built the way Twelve Data does: 20:00-20:00, label = end day."""
    start = datetime(2026, 11, 2, 20, tzinfo=UTC)   # Monday 20:00
    h1 = []
    for k in range(days * 24):
        t = start + timedelta(hours=k)
        base = 1.10 + 0.002 * math.sin(k / 3.0) + 0.0007 * math.sin(k * 1.7)
        h1.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), base, base + 3e-4 + 1e-5 * (k % 5),
                         base - 3e-4 - 1e-5 * (k % 7), base))
    d1 = []
    for d in range(days):
        win = h1[d * 24:(d + 1) * 24]
        label = (start + timedelta(days=d, hours=4)).strftime("%Y-%m-%d")
        d1.append(Candle(label, win[0].open, max(b.high for b in win), min(b.low for b in win), win[-1].close))
    return h1, d1


def test_timebase_probe_judges_d1_against_bot_rule():
    import ohlc_timebase_probe as probe
    h1, d1 = _h1_and_vendor_d1()
    as_of = datetime(2026, 11, 20, tzinfo=UTC)
    r = probe.infer_offset(h1, d1, "D1", as_of=as_of, expected_h=-4)
    assert -4 in r["best_offsets_h"] and r["verdict"] == "UTC_ALIGNED"
    old = probe.infer_offset(h1, d1, "D1", as_of=as_of)
    assert old["verdict"] == "CONSERVATIVE_LAG" and old["closed_bar_ignored_h"] >= 3


# ── Round 22: delivery and live briefing ──

class _Bot:
    def __init__(self, fail_on: set[int]):
        self.fail_on, self.calls = fail_on, 0

    async def send_message(self, chat_id, text, **kw):
        self.calls += 1
        if self.calls in self.fail_on:
            raise RuntimeError("telegram down")
        return type("M", (), {"message_id": self.calls})()


class _App:
    def __init__(self, fail_on):
        self.bot = _Bot(fail_on)


def _long_card() -> str:
    return "\n".join(["⚡ РЕШЕНИЕ: 🟢 ЛОНГ · EUR/USD"] + [f"строка {i} " + "x" * 80 for i in range(120)])


def test_card_later_part_failure_counts_as_delivered():
    import bot
    app = _App({2})
    asyncio.run(bot._send_card_parts(app, 1, _long_card()))      # part 2 fails: no raise
    assert app.bot.calls >= 2


def test_card_first_part_failure_still_retries():
    import bot
    with pytest.raises(RuntimeError):
        asyncio.run(bot._send_card_parts(_App({1}), 1, _long_card()))


def test_card_after_photo_never_raises():
    import bot
    asyncio.run(bot._send_card_parts(_App({1}), 1, _long_card(), already_visible=True))


def test_leader_lost_is_flagged_and_used_by_rate_limit():
    import bot, live_briefing
    pairs = {p: {"side": "LONG", "h1": "LONG"} for p in cfg.PAIRS}
    lead = cfg.PAIRS[0]
    prev = {"session": "s", "h1_close": "2026-12-08T09:00:00+00:00", "pairs": pairs,
            "leader": lead, "leader_side": "LONG"}
    cur_pairs = {**pairs, lead: {"side": None, "h1": "LONG"}}
    cur = {"session": "s", "h1_close": "2026-12-08T10:00:00+00:00", "pairs": cur_pairs,
           "leader": cfg.PAIRS[1], "leader_side": "LONG"}
    delta = live_briefing.changes(prev, cur)
    assert delta["severity"] == "REVISION" and delta["leader_invalidated"] is True
    src = inspect.getsource(bot)
    assert 'change.get("leader_invalidated")' in src and "STAGE79_LIVE_LEADER_LOST_URGENT" in src
