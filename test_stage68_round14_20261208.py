"""Stage68 · раунд 14: smart_money_62_26, daily_high_low, disbalance, fib_smc."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import config as cfg
import daily_high_low as dhl
import disbalance
import fib_smc
import smart_money_62_26 as sm
from analysis import Candle, zigzag

T0 = datetime(2026, 11, 2, tzinfo=timezone.utc)


def _dt(i, minutes=60):
    return (T0 + timedelta(minutes=minutes * i)).strftime("%Y-%m-%d %H:%M:%S")


def _seq(rows, minutes=60):
    return [Candle(_dt(i, minutes), *r) for i, r in enumerate(rows)]


# ---------------------------------------------------------------- 62-26 ----
def _flat(n, c=1.1000):
    return [(c, c + .0005, c - .0005, c + .0001 * ((i % 3) - 1)) for i in range(n)]


def _smc_rows(pivot: bool, weak_bos: bool = False):
    rows = _flat(40)
    if pivot:  # swing low 1.0980 with two higher lows after it
        rows += [(1.0995, 1.0997, 1.0980, 1.0990), (1.0990, 1.0996, 1.0988, 1.0994),
                 (1.0994, 1.0998, 1.0989, 1.0993)]
    else:      # falling candles: the "pool" is the previous candle's low
        rows += [(1.0995, 1.0997, 1.0988, 1.0989), (1.0989, 1.0991, 1.0984, 1.0985),
                 (1.0985, 1.0987, 1.0980, 1.0981)]
    rows.append((1.0985, 1.0989, 1.0975, 1.0986))           # sweep: closes back above 1.0980
    if weak_bos:
        rows.append((1.1004, 1.1009, 1.1001, 1.1007))       # closes above MSS 1.1005, small body
    rows.append((1.0990, 1.1032, 1.0988, 1.1030))           # displacement through MSS
    return rows


def _smc_find(rows, monkeypatch):
    monkeypatch.setattr(sm, "_bias", lambda tf, bars: 1)
    h1 = _seq(rows)
    return sm._find_setup("EUR/USD", h1, h1, h1, h1)


def test_6226_previous_candle_low_is_not_liquidity(monkeypatch):
    assert _smc_find(_smc_rows(pivot=False), monkeypatch) is None
    monkeypatch.setattr(cfg, "STAGE68_SMC6226_POOL_PIVOT", False)
    assert _smc_find(_smc_rows(pivot=False), monkeypatch) is not None


def test_6226_confirmed_swing_low_sweep_still_builds_setup(monkeypatch):
    s = _smc_find(_smc_rows(pivot=True), monkeypatch)
    assert s is not None and s.side == "LONG" and s.sweep_level == pytest.approx(1.0980)


def test_6226_bos_already_closed_without_displacement(monkeypatch):
    assert _smc_find(_smc_rows(pivot=True, weak_bos=True), monkeypatch) is None
    monkeypatch.setattr(cfg, "STAGE68_SMC6226_BOS_FIRST_CLOSE", False)
    assert _smc_find(_smc_rows(pivot=True, weak_bos=True), monkeypatch) is not None


# --------------------------------------------------------------- PDH/PDL ----
def _pdh_market(earlier_high=1.1003):
    """D1 high 1.1000; one H1 after the day close pierced PDH already."""
    d1 = [Candle(_dt(0, 1440), 1.0950, 1.1000, 1.0900, 1.0960),
          Candle(_dt(1, 1440), 1.0960, 1.1000, 1.0900, 1.0970)]
    start = 48
    h1 = []
    for i in range(30):
        c = 1.0985
        h1.append(Candle(_dt(start + i), c, c + .0006, c - .0006, c + .0001))
    h1[20] = Candle(h1[20].dt, 1.0990, earlier_high, 1.0986, 1.0992)
    h1.append(Candle(_dt(start + 30), 1.0996, 1.1003, 1.0986, 1.0988))   # sweep + close back
    return {"D1": d1, "H1": h1, "M15": h1, "M5": h1}


def test_pdh_second_take_is_not_a_sweep(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE119_PDHL_NY_DAY", False)  # синтетическая D1 поставщика
    monkeypatch.setattr(dhl, "_bias", lambda tf, bars: -1)
    assert dhl.detect_event("EUR/USD", _pdh_market(), {}) is None
    fresh = dhl.detect_event("EUR/USD", _pdh_market(earlier_high=1.0995), {})
    assert fresh is not None and fresh["name"] == "СНЯТИЕ PDH И ВОЗВРАТ"
    monkeypatch.setattr(cfg, "STAGE68_PDHL_SWEEP_FIRST_TAKE", False)
    assert dhl.detect_event("EUR/USD", _pdh_market(), {}) is not None


def _break_market():
    m = _pdh_market(earlier_high=1.0995)
    h1 = m["H1"][:-1]
    h1.append(Candle(h1[-1].dt[:11] + "23:00:00", 1.0990, 1.1013, 1.0989, 1.1012))
    h1 = h1[:-1] + [Candle(_dt(48 + 30), 1.0990, 1.1013, 1.0989, 1.1012)]
    # H4: 1.1030 was later exceeded by 1.1040, then price came back down.
    h4 = [Candle(_dt(i, 240), 1.0990, 1.0995, 1.0985, 1.0990) for i in range(6)]
    h4 += [Candle(_dt(6, 240), 1.1000, 1.1030, 1.0995, 1.1020),
           Candle(_dt(7, 240), 1.1020, 1.1040, 1.1010, 1.1015),
           Candle(_dt(8, 240), 1.1015, 1.1012, 1.0990, 1.0992)]
    m.update({"H1": h1, "H4": h4, "M15": h1, "M5": h1})
    return m


def test_pdh_tr1_skips_extreme_already_traded_through(monkeypatch):
    monkeypatch.setattr(dhl, "_bias", lambda tf, bars: 1)
    e = dhl.detect_event("EUR/USD", _break_market(), {})
    assert e is not None and e["side"] == "LONG"
    assert e["tr1"] == pytest.approx(1.1040)
    monkeypatch.setattr(cfg, "STAGE68_PDHL_FRESH_TR1", False)
    assert dhl.detect_event("EUR/USD", _break_market(), {})["tr1"] == pytest.approx(1.1030)


def test_pdl_reclaim_lost_is_not_confirmation(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE119_PDHL_NY_DAY", False)  # синтетическая D1 поставщика
    d1 = [Candle(_dt(0, 1440), 1.0950, 1.1000, 1.0900, 1.0960),
          Candle(_dt(1, 1440), 1.0960, 1.1000, 1.0900, 1.0970)]
    h1 = [Candle(_dt(48 + i), 1.0915, 1.0921, 1.0909, 1.0916) for i in range(26)]
    h1.append(Candle(_dt(74), 1.0910, 1.0912, 1.0896, 1.0906))   # sweep under PDL, reclaim
    h1.append(Candle(_dt(75), 1.0906, 1.0907, 1.0880, 1.0884))   # closes back below PDL
    by = {"D1": d1, "H1": h1}
    ctx = dhl.analyze_pdh_pdl(by, 1)
    assert ctx.alignment == 0 and not ctx.reclaimed
    monkeypatch.setattr(cfg, "STAGE68_PDHL_CONTEXT_STATE", False)
    assert dhl.analyze_pdh_pdl(by, 1).alignment == 1


# ------------------------------------------------------------- Disbalance ----
def _leg(a, b, n):
    out, step = [], (b - a) / n
    for i in range(n):
        o = a + step * i
        c = o + step
        out.append((o, max(o, c) + .00008, min(o, c) - .00008, c))
    return out


def _disbalance_bars():
    rows = _leg(1.1000, 1.1000, 10) + _leg(1.1000, 1.1080, 12) + _leg(1.1080, 1.0980, 14)
    rows += _leg(1.0980, 1.1030, 8) + _leg(1.1030, 1.1022, 4)
    rows.append((1.1022, 1.1047, 1.1021, 1.1045))   # impulse: above the forming 1.1030, below 1.1080
    return _seq(rows)


def test_disbalance_forming_swing_is_not_bos(monkeypatch):
    bars = _disbalance_bars()
    sw = zigzag(bars[:-1], float(cfg.ZIGZAG_PCT["H1"]), int(cfg.ZIGZAG_MIN_BARS))
    assert sw[-1].kind == "high" and not sw[-1].final
    assert disbalance._candidate("EUR/USD", "H1", bars) is None
    monkeypatch.setattr(cfg, "STAGE68_DISBALANCE_FINAL_SWING_BOS", False)
    old = disbalance._candidate("EUR/USD", "H1", bars)
    assert old is not None and old.bos_level == pytest.approx(sw[-1].price)


# ---------------------------------------------------------------- Fib+SMC ----
def _fib_bars():
    rows = [(1.1000, 1.1004, 1.0996, 1.1000 + .00005 * ((i % 3) - 1)) for i in range(30)]
    up = _leg(1.1000, 1.1036, 4)
    up.append((1.1042, 1.1043, 1.1033, 1.1036))     # bearish candle inside the leg at OTE
    up += _leg(1.1036, 1.1120, 7)
    rows += up
    rows += [(1.1120, 1.1122, 1.1088, 1.1090), (1.1090, 1.1092, 1.1058, 1.1060)]
    rows += [(1.1060, 1.1062, 1.1042, 1.1048), (1.1048, 1.1056, 1.1043, 1.1052),
             (1.1052, 1.1056, 1.1046, 1.1050), (1.1050, 1.1055, 1.1047, 1.1051)]
    rows.append((1.1051, 1.1101, 1.1050, 1.1100))   # closed-H1 confirmation
    return _seq(rows)


def _fib_detect(monkeypatch, bars):
    monkeypatch.setattr(fib_smc, "_bias", lambda tf, b: 1)
    monkeypatch.setattr(fib_smc.pullback_regime, "classify",
                        lambda *a, **k: SimpleNamespace(mode="PULLBACK", bars=4))
    monkeypatch.setattr(fib_smc.ohlc_movement, "guard_event", lambda *a, **k: {"allow": True})
    by = {"H1": bars, "H4": bars, "D1": bars, "M15": bars, "M5": bars}
    return fib_smc.detect_setup("EUR/USD", by, {}, None, None)


def test_fib_smc_sees_impulse_once_pullback_is_a_zigzag_swing(monkeypatch):
    bars = _fib_bars()
    sw = zigzag(bars, float(cfg.ZIGZAG_PCT["H1"]), int(cfg.ZIGZAG_MIN_BARS))
    assert sw[-1].kind == "low" and sw[-2].kind == "high"
    e = _fib_detect(monkeypatch, bars)
    assert e is not None and e["side"] == "LONG"
    assert e["impulse_end"] == pytest.approx(sw[-2].price)
    # OB is the bearish candle inside the impulse, not a pullback candle
    assert (e["ob_low"], e["ob_high"]) == (pytest.approx(1.1036), pytest.approx(1.1042))
    # one setup = one confirming H1, independent of the M15 clock
    assert e["key"].endswith(bars[-1].dt)
    monkeypatch.setattr(cfg, "STAGE68_FIBSMC_CONFIRMED_PULLBACK_LEG", False)
    assert _fib_detect(monkeypatch, bars) is None


@pytest.mark.parametrize("flag", [
    "STAGE68_SMC6226_POOL_PIVOT", "STAGE68_SMC6226_BOS_FIRST_CLOSE",
    "STAGE68_PDHL_SWEEP_FIRST_TAKE", "STAGE68_PDHL_FRESH_TR1", "STAGE68_PDHL_CONTEXT_STATE",
    "STAGE68_DISBALANCE_FINAL_SWING_BOS", "STAGE68_FIBSMC_CONFIRMED_PULLBACK_LEG",
    "STAGE68_FIBSMC_DEEP_SINCE_END", "STAGE68_FIBSMC_OB_IN_LEG", "STAGE68_FIBSMC_H1_KEY",
])
def test_stage68_flags_present_and_on(flag):
    assert getattr(cfg, flag) is True
