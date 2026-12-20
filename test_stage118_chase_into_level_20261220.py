"""Stage118: правило 5 Monxaiding_Traid — поздний вход за большими свечами у уровня."""
from datetime import datetime, timedelta
from analysis import Candle
import config as cfg
import ohlc_movement


def _bars(tail):
    t = datetime(2024, 1, 2)
    out, px = [], 1.1000
    for k in range(40):  # спокойный диапазон 1.0990–1.1010, ATR ≈ 0.0010
        o = px; c = px + (0.0004 if k % 2 else -0.0004)
        out.append(Candle((t + timedelta(hours=k)).isoformat(), o, max(o, c) + 0.0003, min(o, c) - 0.0003, c))
        px = c
    for k, (o, c) in enumerate(tail):
        out.append(Candle((t + timedelta(hours=40 + k)).isoformat(), o, max(o, c) + 0.0001, min(o, c) - 0.0001, c))
    return {"H1": out}


def test_big_run_into_resistance_blocks_long_only():
    # три зелёные свечи с телами ~0.0009 и закрытие прямо у верха диапазона-уровня
    by = _bars([(1.0982, 1.0991), (1.0991, 1.0999), (1.0999, 1.1007)])
    r = ohlc_movement.chase_into_level_check(by, "LONG")
    assert r["allow"] is False and r["reason"] == "chase_into_level"
    assert ohlc_movement.chase_into_level_check(by, "SHORT")["allow"] is True


def test_far_from_level_or_small_bodies_allowed():
    far = _bars([(1.1010, 1.1030), (1.1030, 1.1050), (1.1050, 1.1070)])
    assert ohlc_movement.chase_into_level_check(far, "LONG")["allow"] is True
    small = _bars([(1.1004, 1.1006), (1.1006, 1.1008), (1.1008, 1.1010)])
    assert ohlc_movement.chase_into_level_check(small, "LONG")["allow"] is True


def test_flag_rollback(monkeypatch):
    by = _bars([(1.0982, 1.0991), (1.0991, 1.0999), (1.0999, 1.1007)])
    monkeypatch.setattr(cfg, "STAGE118_PATTERN_CHASE_INTO_LEVEL", False)
    assert ohlc_movement.chase_into_level_check(by, "LONG")["allow"] is True


def test_wired_into_pattern_final_gate():
    src = open("bot.py", encoding="utf-8").read()
    assert "ohlc_movement.chase_into_level_check" in src
