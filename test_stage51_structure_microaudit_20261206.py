"""Stage51 micro-audit of chart structure (2026-12-06).

1. Protected swing (MSS level, «Отмена сценария», HTF gate) uses only FINAL swings.
2. Newest HH/HL pair rejected by the 2-of-3 ensemble is FORMING, not the old opposite side.
3. Missing protected level / H1 does not open the HTF shift gate.
4. CISD level is the open of the FIRST candle of the opposing delivery series.
"""
import math
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import analysis
import cisd
import config as cfg
import structure_context
import zigzag_scanner
from analysis import Candle, swing_character, zigzag


def _walk(n, seed, drift=0.0003):
    r = random.Random(seed)
    p, out = 1.1, []
    t = datetime(2026, 1, 2, tzinfo=timezone.utc)
    for i in range(n):
        o = p
        path = [o]
        for _ in range(4):
            path.append(path[-1] + r.gauss(drift * math.sin(i / 40) / 4, 0.0012))
        c = path[-1]
        out.append(Candle((t + timedelta(hours=i)).isoformat(), o, max(path), min(path), c))
        p = c
    return out


def test_mss_protected_swing_is_never_the_provisional_newest_swing():
    checked = 0
    for seed in range(25):
        cs = _walk(320, seed)
        for end in range(120, 320, 3):
            bars = cs[end - 80:end]
            sw = zigzag(bars, cfg.ZIGZAG_PCT["H1"], cfg.ZIGZAG_MIN_BARS)
            zc = swing_character(bars, "H1")
            if not zc or not sw:
                continue
            finals = [s for s in sw if s.final]
            if zc["prior_bullish"] and zc["protected_low"] is not None:
                assert zc["protected_low"] == [s for s in finals if s.kind == "low"][-1].price
                checked += 1
            if zc["prior_bearish"] and zc["protected_high"] is not None:
                assert zc["protected_high"] == [s for s in finals if s.kind == "high"][-1].price
                checked += 1
    assert checked > 50


def test_last_extremes_skip_provisional_swing():
    sw = [analysis.Swing(1, 1.10, "low"), analysis.Swing(5, 1.12, "high"),
          analysis.Swing(9, 1.105, "low", final=False)]
    assert zigzag_scanner._last_final_price(sw, "low") == 1.10
    assert zigzag_scanner._last_final_price(sw, "high") == 1.12


def test_ensemble_rejected_newest_pair_is_forming_not_opposite(monkeypatch):
    snap = {"tf": "H4", "sequence": "LH → LL → HH → HL",
            "sequences": {"H4": "LH → LL → HH → HL"}, "zigzag_directions": {"H4": 0}}
    monkeypatch.setattr(structure_context.zigzag_scanner, "analyze_symbol", lambda *_: snap)
    monkeypatch.setattr(structure_context.cisd, "analyze_symbol", lambda *_: None)
    ctx = structure_context.analyze_symbol("EUR/USD", {}, 1)
    assert (ctx.side, ctx.state) == (0, "FORMING")
    assert structure_context.score_delta(ctx, 1) == 0
    assert structure_context.score_delta(ctx, -1) == 0


def test_missing_protected_level_keeps_structure_threatened(monkeypatch):
    structure_context._SHIFT_CACHE.clear()
    snap = {"tf": "H4", "sequence": "HH → HL → LH → HL",
            "sequences": {"H4": "HH → HL → LH → HL"}}  # no last_extremes
    monkeypatch.setattr(structure_context.zigzag_scanner, "analyze_symbol", lambda *_: snap)
    monkeypatch.setattr(structure_context.cisd, "analyze_symbol",
                        lambda *a: SimpleNamespace(side=-1, timeframe="M15"))
    monkeypatch.setattr(structure_context.mss, "analyze_symbol",
                        lambda *a: SimpleNamespace(alignment=1, side=-1, timeframe="M15"))
    monkeypatch.setattr(structure_context.ohlc_movement, "guard_event", lambda *a, **k: {"allow": True})
    ctx = structure_context.analyze_symbol("EUR/USD", {}, -1)
    assert (ctx.side, ctx.state) == (1, "THREATENED")


def _bar(t, o, h, l, c):
    return Candle(t.isoformat(), o, h, l, c)


def test_cisd_level_is_open_of_first_candle_of_delivery_series():
    t0 = datetime(2026, 1, 5, tzinfo=timezone.utc)
    bars, p = [], 1.1000
    for i in range(30):  # flat base
        o = p
        c = p + (0.0002 if i % 2 else -0.0002)
        bars.append(_bar(t0 + timedelta(hours=i), o, max(o, c) + .0004, min(o, c) - .0004, c))
        p = c
    # three down-closes sweeping the base low: opens 1.1000, 1.0985, 1.0970
    for k, (o, c) in enumerate(((1.1000, 1.0985), (1.0985, 1.0970), (1.0970, 1.0950))):
        bars.append(_bar(t0 + timedelta(hours=30 + k), o, o + .0002, c - .0010, c))
    # bullish close above freshest open (1.0970) but below series open (1.1000)
    bars.append(_bar(t0 + timedelta(hours=33), 1.0952, 1.0992, 1.0950, 1.0990))
    by_tf = {"H1": bars}
    old = cfg.STAGE51_CISD_SERIES_ANCHOR
    try:
        cfg.STAGE51_CISD_SERIES_ANCHOR = False
        legacy = cisd._detect(by_tf, "H1", 1)
        cfg.STAGE51_CISD_SERIES_ANCHOR = True
        fixed = cisd._detect(by_tf, "H1", 1)
    finally:
        cfg.STAGE51_CISD_SERIES_ANCHOR = old
    assert legacy is not None and abs(legacy.level - 1.0970) < 1e-9
    assert fixed is None
