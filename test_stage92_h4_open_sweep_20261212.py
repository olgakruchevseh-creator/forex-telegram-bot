"""Stage92 · H4 OPEN SWEEP: линия открытия H4 → снятие → разворот на M15."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import config as cfg
import h4_open_sweep as m
from analysis import Candle

T0 = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)   # Лондон
ATR = 0.0020                                              # 20 пунктов EUR/USD
LINE = 1.10000


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S")


def _flat(start: datetime, n: int, px: float, step_min: int = 15, rng: float = 0.0003) -> list[Candle]:
    return [Candle(_iso(start + timedelta(minutes=step_min * i)), px, px + rng / 2, px - rng / 2, px)
            for i in range(n)]


def _market(window: list[tuple[float, float, float, float]], *, after: list[tuple] | None = None,
            prev_close: float = LINE, t0: datetime = T0, sym_line: float = LINE):
    """M15: 24 h flat before t0 (prev H4 = flat range), then given window bars."""
    pre = _flat(t0 - timedelta(hours=24), 96, sym_line)
    pre[-1] = Candle(pre[-1].dt, sym_line, sym_line + .00015, sym_line - .00015, prev_close)
    bars = list(pre)
    for k, (o, h, l, c) in enumerate(window + (after or [])):
        bars.append(Candle(_iso(t0 + timedelta(minutes=15 * k)), o, h, l, c))
    h1 = _flat(t0 - timedelta(hours=60), 60, sym_line, 60)
    return bars, h1, []


# LONG: дип под линию на 0.4 ATR, затем закрытие выше максимума после открытия.
LONG_WIN = [
    (1.10000, 1.10010, 1.09990, 1.09995),   # 08:00 открытие = линия
    (1.09995, 1.10000, 1.09920, 1.09930),   # 08:15 снятие (−8 п. = 0.4 ATR)
    (1.09930, 1.09990, 1.09925, 1.09980),   # 08:30
    (1.09980, 1.10040, 1.09975, 1.10030),   # 08:45 закрытие выше 1.10010 → вход
]
SHORT_WIN = [(2 * LINE - o, 2 * LINE - l, 2 * LINE - h, 2 * LINE - c) for o, h, l, c in LONG_WIN]


def _eval(win, *, bias=(1, 0), events=None, after=None, prev_close=LINE, t0=T0, **kw):
    m15, h1, h4 = _market(win, after=after, prev_close=prev_close, t0=t0)
    with patch.object(m, "atr", return_value=ATR), \
            patch.object(m, "_bias", side_effect=lambda tf, bars: bias[0] if tf == "H1" else bias[1]):
        return m.evaluate_window("EUR/USD", m15, h1, h4, t0, events, **kw)


def test_long_setup_geometry():
    e, reason = _eval(LONG_WIN)
    assert reason == "ok" and e["side"] == "LONG"
    assert e["line"] == LINE
    assert e["entry"] == 1.10030                     # закрытие триггера
    assert e["break_level"] == 1.10010               # максимум после открытия
    assert e["sweep_price"] == 1.09920
    buffer = 1.2 * 0.0001 + cfg.H4OS_STOP_BUFFER_ATR * ATR
    assert math.isclose(e["stop"], 1.09920 - buffer)
    assert math.isclose(e["tp1"], e["entry"] + e["risk"])          # 1R
    assert e["trigger_close_utc"] == (T0 + timedelta(minutes=60)).isoformat()
    assert e["session"] == "Лондон" and e["minutes_from_open"] == 60


def test_short_is_mirror():
    e, reason = _eval(SHORT_WIN, bias=(-1, 0))
    assert reason == "ok" and e["side"] == "SHORT"
    assert math.isclose(e["entry"], 2 * LINE - 1.10030)
    assert e["stop"] > e["entry"] > e["tp1"] > e["tp2"]


def test_tp2_fib_or_2r_fallback():
    e, _ = _eval(LONG_WIN)
    # prev H4 is a flat ±1.5 п. range → 1.618 is behind the entry → 2R fallback
    assert e["tp2_src"].startswith("2R")
    assert math.isclose(e["tp2"], e["entry"] + 2 * e["risk"])


def test_only_session_candles():
    e, reason = _eval(LONG_WIN, t0=datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc))
    assert e is None and reason == "not_session_candle"


def test_trigger_after_two_hours_is_ignored():
    slow = LONG_WIN[:3] + [(1.09980, 1.09990, 1.09970, 1.09980)] * 5 + [(1.09980, 1.10060, 1.09975, 1.10050)]
    e, reason = _eval(slow)
    assert e is None and reason == "no_setup_window_closed"


def test_shallow_poke_is_not_a_sweep():
    shallow = [LONG_WIN[0], (1.09995, 1.10000, 1.09985, 1.09990),
               (1.09990, 1.09995, 1.09986, 1.09992), LONG_WIN[3]]
    e, reason = _eval(shallow)         # −1.5 п. < 0.1 ATR (2 п.)
    assert e is None


def test_open_gap_skips_candle():
    e, reason = _eval(LONG_WIN, prev_close=LINE - 0.0005)   # 0.25 ATR gap
    assert e is None and reason == "open_gap"


def test_no_repaint_future_bars_do_not_change_event():
    e1, _ = _eval(LONG_WIN)
    later = [(1.10030, 1.10100, 1.09800, 1.09850)] * 6   # violent bars after the trigger
    e2, _ = _eval(LONG_WIN, after=later)
    keys = ("side", "entry", "stop", "tp1", "tp2", "sweep_price", "break_level", "trigger_dt")
    assert {k: e1[k] for k in keys} == {k: e2[k] for k in keys}


def test_partial_window_waits():
    e, reason = _eval(LONG_WIN[:2])
    assert e is None and reason == "waiting"


def test_gap_inside_window_rejected():
    m15, h1, h4 = _market(LONG_WIN)
    del m15[-2]                                          # hole at 08:30
    with patch.object(m, "atr", return_value=ATR), patch.object(m, "_bias", return_value=1):
        e, reason = m.evaluate_window("EUR/USD", m15, h1, h4, T0)
    assert e is None and reason == "m15_gap_in_window"


def test_h1_strict_filter_and_off():
    e, reason = _eval(LONG_WIN, bias=(0, 0))
    assert reason == "h1_not_aligned" and e["rejects"] == ["h1_not_aligned"]
    with patch.object(cfg, "H4OS_H1_FILTER", "soft"):
        assert _eval(LONG_WIN, bias=(0, 0))[1] == "ok"
        assert _eval(LONG_WIN, bias=(-1, 0))[1] == "h1_against"
    with patch.object(cfg, "H4OS_H1_FILTER", "off"):
        assert _eval(LONG_WIN, bias=(-1, 0))[1] == "ok"


def test_h4_against_rejects():
    assert _eval(LONG_WIN, bias=(1, -1))[1] == "h4_against"


def test_stop_too_wide_rejects():
    deep = [LONG_WIN[0], (1.09995, 1.10000, 1.09790, 1.09800), (1.09800, 1.09990, 1.09795, 1.09980), LONG_WIN[3]]
    e, reason = _eval(deep)
    assert reason == "stop_too_wide" and e["risk_atr"] > 1.0


def test_news_window():
    ev_time = T0 + timedelta(minutes=80)                  # 20 min after the trigger close
    high = SimpleNamespace(impact="HIGH", currency="USD", dt_utc=ev_time, title="CPI")
    med = SimpleNamespace(impact="MEDIUM", currency="USD", dt_utc=ev_time, title="x")
    other = SimpleNamespace(impact="HIGH", currency="JPY", dt_utc=ev_time, title="BoJ")
    far = SimpleNamespace(impact="HIGH", currency="EUR", dt_utc=T0 + timedelta(hours=3), title="ECB")
    assert _eval(LONG_WIN, events=[high])[1] == "news"
    assert _eval(LONG_WIN, events=[med, other, far])[1] == "ok"


def test_backtest_mode_keeps_rejected_with_reasons():
    e, reason = _eval(LONG_WIN, bias=(0, 0), apply_filters=False)
    assert reason == "ok" and e["rejects"] == ["h1_not_aligned"]


# ── исход ──
def _event():
    e, _ = _eval(LONG_WIN)
    return e


def _after(e, rows):
    start = m._dt(e["trigger_close_utc"])
    return [Candle(_iso(start + timedelta(minutes=15 * i)), *r) for i, r in enumerate(rows)]


def test_simulate_stop_first_inside_one_bar():
    e = _event()
    bar = (e["entry"], e["tp2"] + .001, e["stop"] - .001, e["entry"])
    assert m.simulate(e, _after(e, [bar]))["result"] == "SL"


def test_simulate_tp1_then_breakeven_then_tp2():
    e = _event()
    tp1_bar = (e["entry"], e["tp1"] + 1e-5, e["entry"] + 1e-5, e["tp1"])
    be_bar = (e["tp1"], e["tp1"], e["entry"] - 1e-5, e["entry"])
    o = m.simulate(e, _after(e, [tp1_bar, be_bar]))
    assert o["result"] == "TP1_BE" and math.isclose(o["r"], 0.5, abs_tol=1e-3)
    tp2_bar = (e["tp1"], e["tp2"] + 1e-5, e["tp1"], e["tp2"])
    o = m.simulate(e, _after(e, [tp1_bar, tp2_bar]))
    assert o["result"] == "TP2" and math.isclose(o["r"], 0.5 + 0.5 * 2.0, abs_tol=1e-3)


# ── живой скан ──
def _live(tmp_path, monkeypatch, now, *, win=LONG_WIN, after=None, mode="send"):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "H4_OPEN_SWEEP_MODE", mode)
    monkeypatch.setattr(cfg, "H4OS_PAIRS", ["EUR/USD"])
    m15, h1, h4 = _market(win, after=after)
    market = {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}
    with patch.object(m, "atr", return_value=ATR), patch.object(m, "_bias", return_value=1), \
            patch.object(m, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        return m.process_market(market, [], now), market


def test_live_card_once_with_image(tmp_path, monkeypatch):
    now = T0 + timedelta(minutes=61)
    msgs, market = _live(tmp_path, monkeypatch, now)
    assert len(msgs) == 1 and msgs[0].startswith(m.HEADER) and "ПОКУПКА" in msgs[0]
    assert "Вход: 1.10030" in msgs[0] and "TP1" in msgs[0] and "Стоп" in msgs[0]
    img = m.image_for_alert(msgs[0])
    assert img is not None and img.read(8) == b"\x89PNG\r\n\x1a\n"
    assert len(msgs[0]) < 1000                         # fits a photo caption
    # undelivered → repeated next scan with the same text
    again, _ = _live(tmp_path, monkeypatch, now + timedelta(minutes=1))
    assert again == msgs
    assert m.mark_delivered(msgs[0])
    third, _ = _live(tmp_path, monkeypatch, now + timedelta(minutes=2))
    assert third == []
    assert "открытых сделок: 1" in m.stats_text()


def test_live_too_late_is_not_sent(tmp_path, monkeypatch):
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=60 + 25))
    assert msgs == []


def test_live_observe_mode_sends_nothing(tmp_path, monkeypatch):
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=61), mode="observe")
    assert msgs == []


def test_live_price_already_ran_is_late(tmp_path, monkeypatch):
    run = [(1.10030, 1.10200, 1.10030, 1.10190)]      # +8 R-ish in the next bar
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=76), after=run)
    assert msgs == []


def test_followup_tp1_once(tmp_path, monkeypatch):
    now = T0 + timedelta(minutes=61)
    msgs, market = _live(tmp_path, monkeypatch, now)
    m.mark_delivered(msgs[0])
    e = m._load()["active"]["EUR/USD|" + T0.isoformat()]["event"]
    tp1_bar = (e["entry"], e["tp1"] + 1e-5, e["entry"] + 1e-5, e["tp1"])
    m15 = market["EUR/USD"]["M15"] + _after(e, [tp1_bar])
    mk = {"EUR/USD": {"M15": m15, "H1": [], "H4": []}}
    with patch.object(m, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        f = m.followups(mk)
        assert len(f) == 1 and "TP1" in f[0][1]
        m.mark_followup_delivered(f[0][0])
        assert m.followups(mk) == []
        be_bar = (e["tp1"], e["tp1"], e["entry"] - 1e-5, e["entry"])
        mk["EUR/USD"]["M15"] = m15 + _after(e, [tp1_bar, be_bar])[1:]
        f = m.followups(mk)
        assert len(f) == 1 and "безубыток" in f[0][1]
        m.mark_followup_delivered(f[0][0])
    st = m._load()
    assert st["active"] == {} and st["results"][-1]["result"] == "TP1_BE"
    assert "+0.42R" in m.stats_text()                      # Stage107: 0.50R минус спред


def test_backtest_runs_same_rules():
    m15, h1, h4 = _market(LONG_WIN, after=_flat(T0 + timedelta(hours=1), 40, 1.10030)[:0])
    with patch.object(m, "atr", return_value=ATR), patch.object(m, "_bias", return_value=1):
        rows = m.backtest("EUR/USD", m15, h1, h4)
    hits = [r for r in rows if r["event"]]
    assert len(hits) == 1 and hits[0]["t0"] == T0.isoformat()
    text = m.backtest_report(rows)
    assert "БЭКТЕСТ" in text and "Лондон" in text
    assert m.backtest_csv(rows).decode().count("\n") == 2


def test_bot_wiring():
    src = open("bot.py", encoding="utf-8").read()
    assert "import h4_open_sweep" in src
    assert "await _deliver_h4_open_sweep(context.application" in src
    assert 'CommandHandler("h4sweep", ' in src and 'CommandHandler("h4sweep_backtest", ' in src
    assert cfg.H4_OPEN_SWEEP_ENABLED is True and cfg.H4_OPEN_SWEEP_MODE in ("send", "observe")
