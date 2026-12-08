"""Stage77 · Раунд 20: fibonacci_grid, edge_estimator, briefing_level_watch,
information_flow / layers 11–13 (телеметрия), livermore, precision_entry (класс F77-1)."""
import inspect
import math
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import config as cfg
import edge_estimator as ee
import fibonacci_grid as fg
import information_flow_context as ifc
import livermore_market_key as lmk
import signal_context
import briefing_level_watch as w
from analysis import Candle, Swing

# ── F77-1 Fibonacci: grid void beyond 100% ──────────────────────────────

T0 = datetime(2026, 11, 2, 0)


def _bar(i, o, h, l, c):
    return Candle((T0 + timedelta(hours=i)).strftime('%Y-%m-%d %H:%M:%S'), o, h, l, c)


def _fib_market(deep_low, mirror=False):
    """Impulse 1.1000 -> 1.1100 (bars 20..30), pullback, bullish reaction on the last bar."""
    f = (lambda p: 2.2 - p) if mirror else (lambda p: p)
    bars = []
    for i in range(40):
        if i <= 20:
            o = c = 1.1000 + 0.00002 * i
        elif i <= 30:
            o, c = 1.1000 + (i - 21) * 0.001, 1.1000 + (i - 20) * 0.001
        elif i < 39:
            o, c = 1.1100 - (i - 31) * 0.0007, 1.1100 - (i - 30) * 0.0007
        else:
            o, c = 1.1042, 1.1058
        h, l = max(o, c) + 0.0002, min(o, c) - 0.0002
        if i == 37:
            l = deep_low
        if i == 39:
            l, h = 1.1040, 1.1060
        if i == 20:
            l = 1.1000
        if i == 30:
            h = 1.1100
        if mirror:
            o, h, l, c = f(o), f(l), f(h), f(c)
        bars.append(_bar(i, o, h, l, c))
    return bars


@pytest.fixture
def fib_env(monkeypatch):
    def setup(bars, mirror=False):
        kinds = ("high", "low") if mirror else ("low", "high")
        price = (lambda p: 2.2 - p) if mirror else (lambda p: p)
        sw = [Swing(20, price(1.1000), kinds[0]), Swing(30, price(1.1100), kinds[1], final=False)]
        monkeypatch.setattr(fg, "zigzag", lambda *a, **k: sw)
        monkeypatch.setattr(fg, "atr", lambda *a, **k: 0.001)
        monkeypatch.setattr(fg, "_bars", lambda by_tf, tf: bars)
        want = -1 if mirror else 1
        monkeypatch.setattr(fg, "_bias", lambda tf, b: want)
        monkeypatch.setattr(fg.pullback_regime, "classify", lambda *a, **k: SimpleNamespace(
            mode="PULLBACK", bars=8, move_atr=4.0, efficiency=0.6, regime="TREND"))
        monkeypatch.setattr(fg.ohlc_movement, "guard_event", lambda *a, **k: {"allow": True})
        monkeypatch.setattr(fg.ohlc_movement, "capped_event_quality", lambda og, q, cap: q)
    return setup


@pytest.mark.parametrize("mirror", [False, True])
def test_fib_pullback_beyond_impulse_start_voids_grid(fib_env, monkeypatch, mirror):
    bars = _fib_market(1.0990, mirror)          # pullback low 10 pips below the impulse start
    fib_env(bars, mirror)
    assert fg.detect_reaction("EUR/USD", {}, {}) is None
    monkeypatch.setattr(cfg, "STAGE77_FIB_INVALIDATE_BEYOND_START", False)
    ev = fg.detect_reaction("EUR/USD", {}, {})
    assert ev and ev["side"] == ("SHORT" if mirror else "LONG")


@pytest.mark.parametrize("mirror", [False, True])
def test_fib_normal_deep_pullback_still_fires(fib_env, mirror):
    bars = _fib_market(1.1020, mirror)          # 80% pullback, start intact
    fib_env(bars, mirror)
    ev = fg.detect_reaction("EUR/USD", {}, {})
    assert ev and ev["side"] == ("SHORT" if mirror else "LONG")


# ── F77-1 class: Precision Entry ─────────────────────────────────────────

def test_precision_entry_ote_void_after_start_is_passed(monkeypatch):
    import precision_entry as pe
    bars = [SimpleNamespace(dt=f"2026-09-19T{i:02d}:00:00+00:00", open=1.101, high=1.102,
                            low=1.1005, close=1.101) for i in range(30)]
    bars[25] = SimpleNamespace(dt=bars[25].dt, open=1.101, high=1.102, low=1.0990, close=1.101)
    bars[-1] = SimpleNamespace(dt=bars[-1].dt, open=1.1028, high=1.1034, low=1.1025, close=1.1030)
    piv = [SimpleNamespace(kind="low", price=1.1000, index=10), SimpleNamespace(kind="high", price=1.1100, index=20)]
    monkeypatch.setattr(pe, "closed_candles", lambda *a, **k: bars)
    monkeypatch.setattr(pe, "zigzag", lambda *a, **k: piv)
    monkeypatch.setattr(pe, "atr", lambda *a, **k: 0.001)
    x = pe.analyze("EUR/USD", "LONG", {"H1": bars}, ["LONG EUR/USD"])
    assert x.reason == "impulse_invalidated" and pe.score_delta(x) == 0.0
    monkeypatch.setattr(cfg, "STAGE77_PRECISION_OTE_INVALIDATE", False)
    assert pe.analyze("EUR/USD", "LONG", {"H1": bars}, ["LONG EUR/USD"]).reason != "impulse_invalidated"


# ── F77-2 EDGE: predict uses the fit's normalisation ─────────────────────

def test_edge_predict_scale_matches_fit():
    rets = [0.0004 * math.sin(i * 1.7) for i in range(60)] + [0.004]   # big last return
    a, b = 0.00001, 0.0002
    prior = ee._std(rets[-25:-1])
    assert ee.predict(rets, a, b) == pytest.approx(a + b * rets[-1] / prior)
    assert prior == pytest.approx(ee._historical_scale(rets, len(rets) - 1))


def test_edge_predict_old_scale_shrank_big_move(monkeypatch):
    rets = [0.0004 * math.sin(i * 1.7) for i in range(60)] + [0.004]
    new = ee.predict(rets, 0.0, 1.0)
    monkeypatch.setattr(cfg, "STAGE77_EDGE_CAUSAL_PREDICT_SCALE", False)
    old = ee.predict(rets, 0.0, 1.0)
    assert abs(new) > abs(old) * 1.3 and math.copysign(1, new) == math.copysign(1, old)


def test_edge_mirror_symmetry():
    rets = [0.0004 * math.sin(i * 1.3) + 0.0001 * math.cos(i) for i in range(200)]
    fa = ee.fit_edge(rets, 6, 120)
    fb = ee.fit_edge([-r for r in rets], 6, 120)
    assert fa[1] == pytest.approx(fb[1]) and fa[0] == pytest.approx(-fb[0])
    assert ee.predict(rets, *fa[:2]) == pytest.approx(-ee.predict([-r for r in rets], *fb[:2]))


# ── F77-3 briefing_level_watch: second close confirms, crossing kept ────

UTC = timezone.utc
BASE = datetime(2026, 11, 6, 8, tzinfo=UTC)
PUB = BASE + timedelta(hours=1, minutes=5)


def _c(hour, o, h, l, close):
    return Candle((BASE + timedelta(hours=hour)).strftime('%Y-%m-%d %H:%M:%S'), o, h, l, close)


def _watch(kind, low, high):
    dest = Path(tempfile.mkdtemp()) / 'w.sqlite3'
    key, label = ('supports', 'S1') if kind == 'support' else ('resistances', 'R1')
    snap = {'as_of_h1': _c(0, 1.1, 1.1, 1.1, 1.1).dt, 'current_price': 1.1004,
            'supports': [], 'resistances': [], 'current_zones': [],
            key: [{'label': label, 'low': low, 'high': high, 'status': 'РАСЧЁТНАЯ', 'tfs_text': 'H1'}]}
    assert w.register_briefing('s', 'EUR/USD', snap, published_at=PUB, path=dest) == 1
    return dest


def _events(dest, bars):
    w.observe_market({'EUR/USD': {'H1': bars}}, now=BASE + timedelta(hours=9), path=dest)
    out = w.claim_reports(path=dest, now=BASE + timedelta(hours=9), limit=8)
    return [next(l for l in e['report'].splitlines() if l.startswith('Событие')) for e in out]


SUPPORT_BARS = [_c(0, 1.101, 1.102, 1.1005, 1.101), _c(1, 1.101, 1.102, 1.1005, 1.1005),
                _c(2, 1.1005, 1.1008, 1.0969, 1.0975),   # crossing, bearish
                _c(3, 1.0975, 1.0981, 1.0970, 1.0978),   # small BULLISH bar, still below zone
                _c(4, 1.0978, 1.0980, 1.0955, 1.0960), _c(5, 1.0960, 1.0962, 1.0945, 1.0950)]


def _mirror(bars):
    m = lambda p: round(2.2 - p, 6)
    return [Candle(b.dt, m(b.open), m(b.low), m(b.high), m(b.close)) for b in bars]


def test_level_watch_bullish_second_close_still_confirms_break():
    ev = _events(_watch('support', 1.099, 1.100), SUPPORT_BARS)
    assert any('Подтверждённый новый пробой' in e for e in ev)
    assert not any('Удержание' in e for e in ev)


def test_level_watch_mirror_resistance():
    ev = _events(_watch('resistance', 1.100, 1.101), _mirror(SUPPORT_BARS))
    assert any('Подтверждённый новый пробой' in e for e in ev)
    assert not any('Удержание' in e for e in ev)


def test_level_watch_crossing_memory_survives_non_confirming_bar(monkeypatch):
    bars = list(SUPPORT_BARS)
    bars[3] = _c(3, 1.0975, 1.0990, 1.0972, 1.0988)   # below zone but inside the buffer: not a confirmation
    ev = _events(_watch('support', 1.099, 1.100), bars)
    assert any('Подтверждённый новый пробой' in e for e in ev)
    assert not any('Удержание' in e for e in ev)


def test_level_watch_legacy_flag_reports_hold(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE77_LEVEL_WATCH_CLOSE_CONFIRM", False)
    ev = _events(_watch('support', 1.099, 1.100), SUPPORT_BARS)
    assert any('Удержание' in e for e in ev)


def test_level_watch_return_clears_crossing_memory():
    import sqlite3
    bars = [SUPPORT_BARS[0], SUPPORT_BARS[1], SUPPORT_BARS[2],
            _c(3, 1.0975, 1.0990, 1.0972, 1.0988),     # below the zone, inside the buffer
            _c(4, 1.0988, 1.0999, 1.0984, 1.0995)]     # back inside the zone
    dest = _watch('support', 1.099, 1.100)
    w.observe_market({'EUR/USD': {'H1': bars[:4]}}, now=BASE + timedelta(hours=5), path=dest)
    with sqlite3.connect(dest) as conn:
        assert conn.execute('SELECT candidate_crossed, candidate_h1 FROM watched').fetchone() == (1, '')
    w.observe_market({'EUR/USD': {'H1': bars}}, now=BASE + timedelta(hours=6), path=dest)
    with sqlite3.connect(dest) as conn:
        assert conn.execute('SELECT candidate_crossed FROM watched').fetchone()[0] == 0


# ── F77-4 telemetry per side ─────────────────────────────────────────────

def test_information_flow_history_per_side(monkeypatch, tmp_path):
    monkeypatch.setattr(ifc, "_state_path", lambda: tmp_path / "if.json")
    for _ in range(5):
        ifc.observe("EUR/USD", "LONG", ["LONG EUR/USD\nORDER BLOCK\nКачество: 80/100"])
        ifc.observe("EUR/USD", "SHORT", ["SHORT EUR/USD\nFVG\nКачество: 70/100"])
    pairs = ifc._load()["pairs"]
    assert set(pairs) == {"EUR/USD|LONG", "EUR/USD|SHORT"}
    assert all(len(v["history"]) == 1 for v in pairs.values())


def test_layers_11_13_get_pair_side_key():
    src = inspect.getsource(signal_context)
    assert 'tele_key = f"{pair}|{side}"' in src
    for name in ("layer11_change_point_context.assess(\n                    tele_key",
                 "layer12_regime_memory.assess(tele_key",
                 "layer13_drift_attribution.assess(\n                    tele_key"):
        assert name in src


# ── Livermore: JPY digits ────────────────────────────────────────────────

def test_livermore_jpy_digits():
    rec = {"available": True, "symbol": "USD/JPY", "state_ru": "ВОСХОДЯЩИЙ ТРЕНД",
           "pivot_up": 156.1234567, "two_pivots_ready": True}
    assert "верх 156.123" in lmk.compact_ru(rec) and "156.12346" not in lmk.compact_ru(rec)
    rec["symbol"] = "EUR/USD"; rec["pivot_up"] = 1.1234567
    assert "верх 1.12346" in lmk.compact_ru(rec)


def test_flags_present():
    for f in ("STAGE77_FIB_INVALIDATE_BEYOND_START", "STAGE77_EDGE_CAUSAL_PREDICT_SCALE",
              "STAGE77_LEVEL_WATCH_CLOSE_CONFIRM", "STAGE77_TELEMETRY_PER_SIDE",
              "STAGE77_PRECISION_OTE_INVALIDATE"):
        assert getattr(cfg, f) is True
