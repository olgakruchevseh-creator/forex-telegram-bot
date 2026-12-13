"""Stage 100: аудит переноса Блока отказа D1 — без пересчёта задним числом."""
from datetime import datetime, timedelta, timezone

import rejection_block_d1 as rb
from test_rejection_block_d1 import _bar, _m15_c_day, _setup_bars

UTC = timezone.utc
T = lambda h, m=0: datetime(2026, 12, 11, h, m, tzinfo=UTC)


def _cut(bars, t):
    return [b for b in bars if datetime.fromisoformat(b.dt).replace(tzinfo=UTC) + timedelta(minutes=15) <= t]


def _volatile_after(m15, start, n=16):
    prev, out = m15[-1].close, []
    for i in range(n):
        p = prev + (0.004 if i % 2 else -0.004)
        out.append(_bar(start + timedelta(minutes=15 * i), prev, max(prev, p) + 0.001, min(prev, p) - 0.001, p))
        prev = p
    return out


def test_entry_does_not_vanish_when_later_bars_inflate_atr():
    s = rb.detect("EUR/USD", _setup_bars(), T(7))
    m15 = _m15_c_day()
    first = rb.evaluate(s, _cut(m15, T(11)), T(11))
    assert first["status"] == "ENTRY"
    later = rb.evaluate(s, m15 + _volatile_after(m15, T(12)), T(16))
    assert later["status"] == "ENTRY"
    assert later["entry"]["dt"] == first["entry"]["dt"]
    assert later["entry"]["stop"] == first["entry"]["stop"]


def test_h1_atr_frozen_at_rejection_close():
    h1 = _setup_bars()
    s1 = rb.detect("EUR/USD", h1, T(7))
    wild = [_bar(datetime(2026, 12, 10, 22, tzinfo=UTC) + timedelta(hours=i), 1.085, 1.095, 1.075, 1.085)
            for i in range(14)]
    s2 = rb.detect("EUR/USD", h1 + wild, T(12, 30))
    assert s1["h1_atr"] == s2["h1_atr"]


def test_no_retest_waits_for_data():
    s = rb.detect("EUR/USD", _setup_bars(), T(7))
    stale = _cut(_m15_c_day(), T(8))
    assert rb.evaluate(s, stale, T(11, 5))["status"] == "WAIT"
    # данных нет слишком долго — решение по часам
    assert rb.evaluate(s, stale, T(12, 31))["status"] == "CANCELLED"


def test_sent_entry_is_sticky_and_no_cancel_after_it(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    h1, m15 = _setup_bars(), _m15_c_day()
    market = {"EUR/USD": {"H1": h1, "M15": _cut(m15, T(11))}}
    monkeypatch.setattr(rb, "_pairs", lambda: ["EUR/USD"])
    monkeypatch.setattr(rb, "_m15", lambda by: by["M15"])
    for txt in rb.process_market(market, now=T(11)):
        rb.mark_delivered(txt)
    st = rb._load()["setups"]
    row = next(iter(st.values()))
    assert row["sent"].get("ENTRY") == "sent"
    # Позже: волатильность раздувает ATR, при старом коде это давало NO_REACTION и отмену
    market["EUR/USD"]["M15"] = m15 + _volatile_after(m15, T(12))
    rb.process_market(market, now=T(16))
    fu = rb.followups(market, now=T(16))
    assert not any(fid.endswith("|CANCEL") for fid, _ in fu)
    assert rb._load()["setups"][row["setup"]["key"]]["status"] == "ENTRY"
