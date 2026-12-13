"""Stage93 · H4 OPEN DRIVE: рывок от линии открытия H4 → удержание → вход по продолжению."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import config as cfg
import h4_open_drive as m
import h4_open_sweep as sweep
from analysis import Candle

T0 = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)   # Лондон
ATR = 0.0020                                              # 20 п. EUR/USD → рывок ≥ 10 п.
LINE = 1.10000


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S")


def _flat(start, n, px, step_min=15, rng=0.0003):
    return [Candle(_iso(start + timedelta(minutes=step_min * i)), px, px + rng / 2, px - rng / 2, px)
            for i in range(n)]


def _market(window, *, after=None, t0=T0):
    pre = _flat(t0 - timedelta(hours=24), 96, LINE)
    pre[-1] = Candle(pre[-1].dt, LINE, LINE + .00015, LINE - .00015, LINE)
    bars = list(pre) + [Candle(_iso(t0 + timedelta(minutes=15 * k)), *r)
                        for k, r in enumerate(window + (after or []))]
    return bars, _flat(t0 - timedelta(hours=60), 60, LINE, 60), []


# LONG: рывок +13 п. во 2-й M15, откат до 1.10060 (линия цела), продолжение.
DRIVE = [
    (1.10000, 1.10060, 1.09995, 1.10050),   # 08:00
    (1.10050, 1.10140, 1.10045, 1.10130),   # 08:15 закрытие +0.65 ATR → рывок
]
PULL = [
    (1.10130, 1.10150, 1.10090, 1.10100),   # 08:30 максимум рывка 1.10150
    (1.10100, 1.10105, 1.10060, 1.10075),   # 08:45 откат до 1.10060 (60 %)
]
GO = [(1.10075, 1.10135, 1.10070, 1.10128)]  # 09:00 закрытие выше 1.10105 → вход
LONG_WIN = DRIVE + PULL + GO
mirror = lambda rows: [(2 * LINE - o, 2 * LINE - l, 2 * LINE - h, 2 * LINE - c) for o, h, l, c in rows]


def _eval(win, *, bias=(1, 0), events=None, after=None, **kw):
    m15, h1, h4 = _market(win, after=after)
    with patch.object(m, "atr", return_value=ATR), \
            patch.object(m, "_bias", side_effect=lambda tf, bars: bias[0] if tf == "H1" else bias[1]):
        return m.evaluate_drive("EUR/USD", m15, h1, h4, T0, events, **kw)


def test_drive_found_is_wait():
    e, reason = _eval(DRIVE)
    assert reason == "ok" and e["state"] == "WAIT" and e["side"] == "LONG"
    assert e["line"] == LINE and e["drive_dt"] == _iso(T0 + timedelta(minutes=15))
    assert math.isclose(e["drive_atr"], 0.65, abs_tol=1e-6)
    assert e["window_end_utc"] == (T0 + timedelta(hours=2)).isoformat()


def test_entry_geometry():
    e, reason = _eval(LONG_WIN)
    assert reason == "ok" and e["state"] == "ENTRY"
    assert e["entry"] == 1.10128 and e["pull_price"] == 1.10060 and e["drive_extreme"] == 1.10150
    assert math.isclose(e["pullback_frac"], 0.6, abs_tol=1e-6)
    buf = 1.2 * 0.0001 + cfg.H4OD_STOP_BUFFER_ATR * ATR
    assert math.isclose(e["stop"], 1.10060 - buf)
    assert math.isclose(e["tp1"], e["entry"] + e["risk"])
    assert e["tp2_src"].startswith("2R")                        # flat prev H4
    assert e["trigger_close_utc"] == (T0 + timedelta(minutes=75)).isoformat()


def test_short_is_mirror():
    e, reason = _eval(mirror(LONG_WIN), bias=(-1, 0))
    assert reason == "ok" and e["side"] == "SHORT" and e["state"] == "ENTRY"
    assert math.isclose(e["entry"], 2 * LINE - 1.10128)
    assert e["stop"] > e["entry"] > e["tp1"] > e["tp2"]


def test_counter_sweep_first_belongs_to_sweep():
    # Low swept 0.4 ATR first, then the rally: Sweep LONG fires, Drive does not.
    win = sweep_win = [(1.10000, 1.10010, 1.09990, 1.09995), (1.09995, 1.10000, 1.09920, 1.09930),
                       (1.09930, 1.09990, 1.09925, 1.09980), (1.09980, 1.10140, 1.09975, 1.10130)]
    e, reason = _eval(win)
    assert e is None and reason == "no_drive"
    m15, h1, h4 = _market(sweep_win)
    with patch.object(sweep, "atr", return_value=ATR), patch.object(sweep, "_bias", return_value=1):
        se, sr = sweep.evaluate_window("EUR/USD", m15, h1, h4, T0)
    assert se is not None and se["side"] == "LONG"            # Sweep sees the setup


def test_drive_after_first_hour_is_ignored():
    slow = [(1.10000, 1.10010, 1.09995, 1.10005)] * 4 + [(1.10005, 1.10200, 1.10000, 1.10190)]
    e, reason = _eval(slow)
    assert e is None and reason == "no_drive"


def test_partial_first_hour_waits():
    e, reason = _eval(DRIVE[:1])
    assert e is None and reason == "waiting"


def test_touch_of_line_cancels():
    e, reason = _eval(DRIVE + [(1.10130, 1.10150, 1.10000, 1.10020)])
    assert e["state"] == "CANCEL" and e["cancel_dt"] == _iso(T0 + timedelta(minutes=30))


def test_shallow_pullback_no_entry_then_expired():
    shallow = DRIVE + [(1.10130, 1.10150, 1.10125, 1.10140), (1.10140, 1.10145, 1.10130, 1.10135),
                       (1.10135, 1.10160, 1.10130, 1.10155)]      # откат 20 % < 25 %
    assert _eval(shallow)[0]["state"] == "WAIT"
    full = shallow + [(1.10155, 1.10158, 1.10150, 1.10152)] * 3    # 8 M15 = окно закрыто
    assert _eval(full)[0]["state"] == "EXPIRED"


def test_no_repaint():
    e1, _ = _eval(LONG_WIN)
    e2, _ = _eval(LONG_WIN, after=[(1.10128, 1.10300, 1.09800, 1.09850)] * 4)
    keys = ("side", "state", "entry", "stop", "tp1", "tp2", "pull_price", "drive_dt", "trigger_dt")
    assert {k: e1[k] for k in keys} == {k: e2[k] for k in keys}
    w, _ = _eval(DRIVE)
    assert w["drive_dt"] == e1["drive_dt"] and w["drive_price"] == e1["drive_price"]


def test_filters():
    assert _eval(LONG_WIN, bias=(0, 0))[1] == "h1_not_aligned"
    assert _eval(DRIVE, bias=(0, 0))[1] == "h1_not_aligned"        # no ⏳ card against H1
    assert _eval(LONG_WIN, bias=(1, -1))[1] == "h4_against"
    with patch.object(cfg, "H4OD_H1_FILTER", "soft"):
        assert _eval(LONG_WIN, bias=(0, 0))[1] == "ok"
    with patch.object(cfg, "H4OD_MAX_STOP_ATR", 0.2):
        assert _eval(LONG_WIN)[1] == "stop_too_wide"
    cpi = SimpleNamespace(impact="HIGH", currency="USD", dt_utc=T0 + timedelta(minutes=90), title="CPI")
    assert _eval(LONG_WIN, events=[cpi])[1] == "news"
    e, reason = _eval(LONG_WIN, bias=(0, 0), apply_filters=False)
    assert reason == "ok" and e["rejects"] == ["h1_not_aligned"]


def test_texts_fit_photo_caption():
    w, _ = _eval(DRIVE); e, _ = _eval(LONG_WIN)
    wt, et = m.format_wait(w), m.format_entry(e)
    assert "⏳ ЖДЁМ ПОКУПКУ" in wt and "Отмена: возврат к 1.10000" in wt
    assert "ПОКУПКА 🟢" in et and "Вход: 1.10128" in et and "не дошёл до линии ✅" in et
    assert len(wt) < 1000 and len(et) < 1000
    c, _ = _eval(DRIVE + [(1.10130, 1.10150, 1.10000, 1.10020)])
    assert "ОТМЕНЕНО" in m.format_resolution(c) and "Sweep" in m.format_resolution(c)


# ── живой скан ──
def _live(tmp_path, monkeypatch, now, win, mode="send"):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "H4_OPEN_DRIVE_MODE", mode)
    monkeypatch.setattr(cfg, "H4OD_PAIRS", ["EUR/USD"])
    m15, h1, h4 = _market(win)
    market = {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}
    with patch.object(m, "atr", return_value=ATR), patch.object(m, "_bias", return_value=1), \
            patch.object(m, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        return m.process_market(market, [], now), market


def _followups(market):
    with patch.object(m, "atr", return_value=ATR), patch.object(m, "_bias", return_value=1), \
            patch.object(m, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        return m.followups(market, T0 + timedelta(hours=3))


def test_live_wait_then_entry_with_images(tmp_path, monkeypatch):
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=31), DRIVE)
    assert len(msgs) == 1 and "⏳ ЖДЁМ" in msgs[0]
    img = m.image_for_alert(msgs[0])
    assert img is not None and img.read(8) == b"\x89PNG\r\n\x1a\n"
    assert m.mark_delivered(msgs[0])
    again, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=32), DRIVE)
    assert again == []
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=76), LONG_WIN)
    assert len(msgs) == 1 and "ПОКУПКА 🟢" in msgs[0]
    assert m.image_for_alert(msgs[0]).read(4) == b"\x89PNG"
    assert m.mark_delivered(msgs[0])
    st = m._load()
    assert st["watch"] == {} and list(st["active"]) == ["EUR/USD|" + T0.isoformat()]
    assert "открытых сделок: 1" in m.stats_text()


def test_undelivered_wait_is_replaced_by_entry(tmp_path, monkeypatch):
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=31), DRIVE)
    assert "ЖДЁМ" in msgs[0]                                  # not delivered
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=76), LONG_WIN)
    assert len(msgs) == 1 and "ПОКУПКА" in msgs[0]


def test_entry_found_late_sends_no_wait(tmp_path, monkeypatch):
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=76), LONG_WIN)
    assert len(msgs) == 1 and "ЖДЁМ" not in msgs[0]
    late, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=110), LONG_WIN)
    assert late == []                                          # undelivered entry expired after 20 min


def test_cancel_after_delivered_wait(tmp_path, monkeypatch):
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=31), DRIVE)
    m.mark_delivered(msgs[0])
    cancel_win = DRIVE + [(1.10130, 1.10150, 1.10000, 1.10020)]
    msgs, market = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=46), cancel_win)
    assert msgs == []
    f = _followups(market)
    assert len(f) == 1 and "ОТМЕНЕНО" in f[0][1]
    m.mark_followup_delivered(f[0][0])
    assert _followups(market) == [] and m._load()["watch"] == {}
    assert "ложные (возврат к линии) 1" in m.stats_text()


def test_observe_mode_and_late(tmp_path, monkeypatch):
    assert _live(tmp_path, monkeypatch, T0 + timedelta(minutes=76), LONG_WIN, mode="observe")[0] == []
    assert _live(tmp_path / "b", monkeypatch, T0 + timedelta(minutes=75 + 25), LONG_WIN)[0] == []


def test_trade_followup_tp1(tmp_path, monkeypatch):
    msgs, market = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=76), LONG_WIN)
    m.mark_delivered(msgs[0])
    e = m._load()["active"]["EUR/USD|" + T0.isoformat()]["event"]
    start = m._dt(e["trigger_close_utc"])
    tp1 = Candle(_iso(start), e["entry"], e["tp1"] + 1e-5, e["entry"] + 1e-5, e["tp1"])
    market["EUR/USD"]["M15"] = market["EUR/USD"]["M15"] + [tp1]
    f = _followups(market)
    assert len(f) == 1 and "TP1" in f[0][1]
    m.mark_followup_delivered(f[0][0])
    assert _followups(market) == []


def test_sweep_never_fires_against_open_drive(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    m._save({"active": {"EUR/USD|" + T0.isoformat(): {"event": {"side": "SHORT"}}}})
    assert m.active_side("EUR/USD", T0.isoformat()) == "SHORT"
    monkeypatch.setattr(cfg, "H4OS_PAIRS", ["EUR/USD"])
    monkeypatch.setattr(cfg, "H4_OPEN_SWEEP_MODE", "send")
    long_win = [(1.10000, 1.10010, 1.09990, 1.09995), (1.09995, 1.10000, 1.09920, 1.09930),
                (1.09930, 1.09990, 1.09925, 1.09980), (1.09980, 1.10040, 1.09975, 1.10030)]
    m15, h1, h4 = _market(long_win)
    market = {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}
    with patch.object(sweep, "atr", return_value=ATR), patch.object(sweep, "_bias", return_value=1), \
            patch.object(sweep, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        assert sweep.process_market(market, [], T0 + timedelta(minutes=61)) == []
    assert sweep._load()["sent"]["EUR/USD|" + T0.isoformat()] == "skip:drive_open_opposite"


def test_backtest_report():
    m15, h1, h4 = _market(LONG_WIN)
    with patch.object(m, "atr", return_value=ATR), patch.object(m, "_bias", return_value=1):
        rows = m.backtest("EUR/USD", m15, h1, h4)
    hits = [r for r in rows if r["event"]]
    assert len(hits) == 1 and hits[0]["event"]["state"] == "ENTRY" and "outcome" in hits[0]
    text = m.backtest_report(rows)
    assert "БЭКТЕСТ" in text and "вход 1" in text and "Лондон" in text
    assert m.backtest_csv(rows).decode().count("\n") == 2


def test_bot_wiring():
    src = open("bot.py", encoding="utf-8").read()
    assert "import h4_open_drive" in src
    assert "await _deliver_h4_open_drive(context.application" in src
    assert 'CommandHandler("h4drive", ' in src and 'CommandHandler("h4drive_backtest", ' in src
    assert "(h4_open_drive, \"_PENDING_CARDS\")" in src
    assert cfg.H4_OPEN_DRIVE_ENABLED is True and cfg.H4_OPEN_DRIVE_MODE in ("send", "observe")


def test_wait_then_entry_filtered_tells_no_entry(tmp_path, monkeypatch):
    msgs, _ = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=31), DRIVE)
    m.mark_delivered(msgs[0])
    monkeypatch.setattr(cfg, "H4OD_MAX_STOP_ATR", 0.2)          # entry stop now "too wide"
    msgs, market = _live(tmp_path, monkeypatch, T0 + timedelta(minutes=76), LONG_WIN)
    assert msgs == []
    f = _followups(market)
    assert len(f) == 1 and "БЕЗ ВХОДА" in f[0][1] and "отсеян: стоп шире лимита" in f[0][1]
    m.mark_followup_delivered(f[0][0])
    assert m._load()["watch"] == {}


# ── Sweep · «⏳ ЖДЁМ РАЗВОРОТ» ──
SW_SWEPT = [(1.10000, 1.10010, 1.09990, 1.09995), (1.09995, 1.10000, 1.09920, 1.09930)]
SW_ENTRY = SW_SWEPT + [(1.09930, 1.09990, 1.09925, 1.09980), (1.09980, 1.10040, 1.09975, 1.10030)]
SW_NOREV = SW_SWEPT + [(1.09930, 1.09960, 1.09925, 1.09950)] * 6       # 8 M15, no close above 1.10010


def _sweep_live(tmp_path, monkeypatch, now, win):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "H4OS_PAIRS", ["EUR/USD"])
    monkeypatch.setattr(cfg, "H4_OPEN_SWEEP_MODE", "send")
    m15, h1, h4 = _market(win)
    market = {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}
    with patch.object(sweep, "atr", return_value=ATR), patch.object(sweep, "_bias", return_value=1), \
            patch.object(sweep, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        return sweep.process_market(market, [], now), market


def _sweep_follow(market, now):
    with patch.object(sweep, "atr", return_value=ATR), patch.object(sweep, "_bias", return_value=1), \
            patch.object(sweep, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        return sweep.followups(market, now)


def test_sweep_wait_card_then_entry(tmp_path, monkeypatch):
    msgs, _ = _sweep_live(tmp_path, monkeypatch, T0 + timedelta(minutes=31), SW_SWEPT)
    assert len(msgs) == 1 and "⏳ ЖДЁМ РАЗВОРОТ ВВЕРХ" in msgs[0] and "выше 1.10010" in msgs[0]
    assert len(msgs[0]) < 1000
    assert sweep.image_for_alert(msgs[0]).read(4) == b"\x89PNG"
    assert sweep.mark_delivered(msgs[0])
    assert _sweep_live(tmp_path, monkeypatch, T0 + timedelta(minutes=32), SW_SWEPT)[0] == []
    msgs, _ = _sweep_live(tmp_path, monkeypatch, T0 + timedelta(minutes=61), SW_ENTRY)
    assert len(msgs) == 1 and "ПОКУПКА 🟢" in msgs[0]
    sweep.mark_delivered(msgs[0])
    st = sweep._load()
    assert st["watch"] == {} and len(st["active"]) == 1


def test_sweep_undelivered_wait_replaced_by_entry(tmp_path, monkeypatch):
    _sweep_live(tmp_path, monkeypatch, T0 + timedelta(minutes=31), SW_SWEPT)
    msgs, _ = _sweep_live(tmp_path, monkeypatch, T0 + timedelta(minutes=61), SW_ENTRY)
    assert len(msgs) == 1 and "ПОКУПКА" in msgs[0]


def test_sweep_wait_against_h1_not_sent(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "H4OS_PAIRS", ["EUR/USD"])
    m15, h1, h4 = _market(SW_SWEPT)
    with patch.object(sweep, "atr", return_value=ATR), patch.object(sweep, "_bias", return_value=-1), \
            patch.object(sweep, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        assert sweep.process_market({"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}, [], T0 + timedelta(minutes=31)) == []


def test_sweep_wait_no_reversal_message(tmp_path, monkeypatch):
    msgs, _ = _sweep_live(tmp_path, monkeypatch, T0 + timedelta(minutes=31), SW_SWEPT)
    sweep.mark_delivered(msgs[0])
    msgs, market = _sweep_live(tmp_path, monkeypatch, T0 + timedelta(minutes=121), SW_NOREV)
    assert msgs == []
    f = _sweep_follow(market, T0 + timedelta(minutes=121))
    assert len(f) == 1 and "РАЗВОРОТА НЕ БЫЛО" in f[0][1]
    sweep.mark_followup_delivered(f[0][0])
    assert _sweep_follow(market, T0 + timedelta(minutes=122)) == []
    assert "разворота не было 1" in sweep.stats_text()


# ── итог закрытой свечи H4 ──
def test_h4_close_report_once(tmp_path, monkeypatch):
    import h4_open_report as rep
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "H4OS_PAIRS", ["EUR/USD"]); monkeypatch.setattr(cfg, "H4OD_PAIRS", ["EUR/USD"])
    rest = [(1.10128, 1.10140, 1.10120, 1.10130)] * 11              # until 12:00, closes +0.65 ATR
    m15, h1, h4 = _market(LONG_WIN + rest)
    market = {"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}
    with patch.object(m, "atr", return_value=ATR), patch.object(sweep, "atr", return_value=ATR), \
            patch.object(m, "_bias", return_value=1), patch.object(sweep, "_bias", return_value=1), \
            patch.object(rep, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        assert rep.due_reports(market, T0 + timedelta(hours=3, minutes=50)) == []   # not closed yet
        out = rep.due_reports(market, T0 + timedelta(hours=4, minutes=5))
        assert len(out) == 1
        text = out[0][1]
        assert text.startswith(rep.HEADER) and "09:00–13:00 (Лондон)" in text
        assert "EUR/USD · линия 1.10000 · закрытие +0.6 ATR ↑" in text
        assert "Open Sweep" not in text                         # the drive is not a sweep
        assert "Open Drive ↑: рывок" in text and "удержан → покупка 1.10128" in text
        rep.mark_sent(out[0][0])
        assert rep.due_reports(market, T0 + timedelta(hours=4, minutes=10)) == []
    from telegram_locale import localize_telegram
    assert localize_telegram(text) == text


def test_module_names_survive_localization():
    from telegram_locale import localize_telegram
    assert localize_telegram("🕓 H4 OPEN SWEEP · ПОКУПКА 🟢") == "🕓 H4 OPEN SWEEP · ПОКУПКА 🟢"
    assert localize_telegram("LIQUIDITY SWEEP") == "СНЯТИЕ ЛИКВИДНОСТИ"      # other modules unchanged


def test_report_wiring():
    src = open("bot.py", encoding="utf-8").read()
    assert "h4_open_report.due_reports(market)" in src and "h4_open_report.mark_sent(t0_iso)" in src
    assert cfg.H4_OPEN_REPORT_ENABLED is True and cfg.H4OS_WAIT_CARDS is True


def test_sweep_wait_not_sent_during_drive(tmp_path, monkeypatch):
    # Drive up takes the high by 0.75 ATR: no «ждём разворот вниз».
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "H4OS_PAIRS", ["EUR/USD"])
    m15, h1, h4 = _market(DRIVE + PULL[:1])
    with patch.object(sweep, "atr", return_value=ATR), patch.object(m, "atr", return_value=ATR), \
            patch.object(sweep, "_bias", return_value=-1), patch.object(m, "_bias", return_value=-1), \
            patch.object(sweep, "closed_candles", side_effect=lambda bars, tf: list(bars)):
        assert sweep.process_market({"EUR/USD": {"M15": m15, "H1": h1, "H4": h4}}, [], T0 + timedelta(minutes=46)) == []


def test_shallow_sweep_no_wait_card(tmp_path, monkeypatch):
    shallow = [(1.10000, 1.10010, 1.09990, 1.09995), (1.09995, 1.10000, 1.09970, 1.09975)]   # 0.15 ATR
    assert _sweep_live(tmp_path, monkeypatch, T0 + timedelta(minutes=31), shallow)[0] == []
