"""Stage104: аудит ICT-цепочки «снятие → слом → FVG → откат». Синтетические свечи."""
from datetime import datetime, timedelta, timezone

import pytest

import amd_power_of_three as amd
import config as cfg
import fib_smc
import liquidity_sweep as ls
import pattern_entry_m15 as M
import signal_context
import smart_money_62_26 as sm
from analysis import Candle

T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


def bars(rows, minutes=60, start=T0):
    return [Candle((start + timedelta(minutes=minutes * i)).strftime("%Y-%m-%d %H:%M:%S"), *r)
            for i, r in enumerate(rows)]


def ls_card():
    return ls.format_message({"symbol": "EUR/USD", "side": "LONG", "source": "Old Low H1", "level": 1.0999,
                              "sweep_price": 1.0991, "confirm_level": 1.1041, "close": 1.1044, "gap": .1,
                              "quality": 88, "confidence": 84})


def amd_card(side="LONG"):
    long = side == "LONG"
    return amd.format_message({"symbol": "EUR/USD", "side": side, "low": 1.1000, "high": 1.1024,
                               "manipulation": 1.0991 if long else 1.1033, "broken": 1.1024 if long else 1.1000,
                               "close": 1.1030 if long else 1.0994, "gap": .1, "quality": 88, "confidence": 84})


def fib_event(**extra):
    e = {"symbol": "EUR/USD", "side": "LONG", "fib_min": .618, "fib_max": .786, "zone_low": 1.101,
         "zone_high": 1.103, "ob_ok": False, "smc_zone": "", "sweep_ok": True, "bos_level": 1.105,
         "close": 1.106, "d1_bias": 1, "gap": .1, "quality": 88, "confidence": 85}
    return {**e, **extra}


def test_source_name_comes_from_title():
    name = signal_context.source_name
    assert name(fib_smc.format_message(fib_event())) == "Fib+SMC"
    assert name(fib_smc.format_message(fib_event(ob_ok=True, sweep_ok=False, smc_zone="Order Block",
                                                 ob_low=1.1, ob_high=1.2))) == "Fib+SMC"
    assert name("━━\n🔄 BREAKER BLOCK ПОДТВЕРЖДЁН — LONG\n━━\nИсходный Order Block: SHORT") == "Breaker Block"
    assert name("━━\n⚖️ BPR — BALANCED PRICE RANGE\n━━\nПересечение: IMBALANCE") == "BPR"
    assert name(ls_card()) == "Liquidity Sweep" and name(amd_card()) == "AMD"


def test_m15_waits_at_broken_level_not_at_swept_low():
    card = M.parse_card(ls_card())
    assert card["level"] == pytest.approx(1.1041) and card["invalidation"] == pytest.approx(1.0991)
    assert "экстремум" in card["invalidation_source"]


@pytest.mark.parametrize("side,edge,stop", [("LONG", 1.1024, 1.0991), ("SHORT", 1.1000, 1.1033)])
def test_m15_amd_waits_at_box_edge(side, edge, stop):
    card = M.parse_card(amd_card(side))
    assert card["level"] == pytest.approx(edge) and card["invalidation"] == pytest.approx(stop)


def test_old_sweep_anchor_ran_away_on_first_bar(monkeypatch):
    def verdict():
        c = M.parse_card(ls_card())
        pocket, av = .00025, .0010
        watch = {"pair": "EUR/USD", "side": "LONG", "tf": "H1", "pattern": "x", "atr": av,
                 "anchor": c["level"] + pocket, "zone_low": c["level"] - pocket, "zone_high": c["level"] + pocket,
                 "invalidation": 1.0991, "confirmed_at": (T0 + timedelta(hours=10)).isoformat(),
                 "expires_at": (T0 + timedelta(hours=16)).isoformat()}
        m15 = bars([(1.1044, 1.1046, 1.10437, 1.1045)] * 42, 15)
        return M.evaluate(watch, {"H1": [], "H4": [], "M15": m15}, T0 + timedelta(hours=10, minutes=31))["state"]
    assert verdict() == "WAIT"
    monkeypatch.setattr(cfg, "STAGE104_M15_SWEEP_ANCHORS", False)
    assert verdict() == "RAN_AWAY"


def _setup(side, h1):
    return sm.Setup("id", "EUR/USD", side, 0, 0, 0, 0, 0, 0, 0, 0.0, 0.0, h1[1].dt, 78, displacement_dt=h1[1].dt)


def test_6226_classic_fvg_around_displacement():
    up = bars([(1.100, 1.101, 1.099, 1.1005), (1.1005, 1.105, 1.1004, 1.1048), (1.1048, 1.106, 1.103, 1.1055)])
    s = _setup("LONG", up)
    sm._late_fvg(s, up[:2])
    assert s.fvg_high == 0.0            # свеча 3 ещё не закрыта
    sm._late_fvg(s, up)
    assert (s.fvg_low, s.fvg_high, s.quality) == (1.101, 1.103, 86)
    sm._late_fvg(s, up)
    assert s.quality == 86              # бонус один раз
    down = bars([(1.1, 1.101, 1.099, 1.0995), (1.0995, 1.0996, 1.095, 1.0952), (1.0952, 1.097, 1.094, 1.0945)])
    s = _setup("SHORT", down)
    sm._late_fvg(s, down)
    assert (s.fvg_low, s.fvg_high) == (1.097, 1.099)


def test_fib_fvg_must_lie_in_ote_and_stay_open():
    leg = [(1.100, 1.101, 1.0995, 1.1008), (1.1008, 1.104, 1.1007, 1.1038), (1.1038, 1.108, 1.103, 1.1079),
           (1.1079, 1.110, 1.1078, 1.1098)]
    h1 = bars(leg + [(1.1098, 1.1099, 1.1040, 1.1045)])
    assert fib_smc._fvg_in_ote(h1, 0, 3, "LONG", 1.1020, 1.1038, .002) == (1.101, 1.103)
    assert fib_smc._fvg_in_ote(h1, 0, 3, "LONG", 1.0990, 1.1005, .002) is None
    broken = bars(leg + [(1.1098, 1.1099, 1.1000, 1.1005)])
    assert fib_smc._fvg_in_ote(broken, 0, 3, "LONG", 1.1020, 1.1038, .002) is None
    assert "FVG внутри OTE: 1.10100–1.10300" in fib_smc.format_message(fib_event(fvg_ote_low=1.101, fvg_ote_high=1.103))
    assert "FVG" not in fib_smc.format_message(fib_event())


def test_sweep_fvg_only_after_extreme():
    flat = (1.1050, 1.1052, 1.1048, 1.1050)
    old_gap = [flat, (1.1050, 1.1062, 1.1049, 1.1060), (1.1060, 1.1064, 1.1058, 1.1060)]
    tail = [(1.1060, 1.1061, 1.1030, 1.1031), (1.1031, 1.1032, 1.0990, 1.1010)] + [(1.1010, 1.1014, 1.1000, 1.1010)] * 7
    m15 = bars(old_gap + tail, 15)
    h1 = bars([(1.1, 1.1, 1.1, 1.1)])
    since = m15[3].dt
    assert ls._pd_array_confluence(h1, m15, "LONG", .002) == ("FVG", 2)
    assert ls._pd_array_confluence(h1, m15, "LONG", .002, since)[1] == 0
    fresh = m15[:-2] + bars([(1.1012, 1.1030, 1.1012, 1.1029), (1.1029, 1.1035, 1.1025, 1.1033)], 15,
                            T0 + timedelta(minutes=150))
    assert ls._pd_array_confluence(h1, fresh, "LONG", .002, since) == ("FVG", 2)
