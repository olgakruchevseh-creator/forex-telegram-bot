"""Stage116: outside-свеча, закрытая за экстремумом прошлой свечи, сама разрешает ловушку."""
from datetime import datetime, timedelta, timezone
import config as cfg
import candle_context, killer_trap_guard
from analysis import Candle


def C(i, o, h, l, c):
    t = datetime(2026, 10, 1, tzinfo=timezone.utc) + timedelta(hours=i)
    return Candle(t.isoformat(), o, h, l, c)


def _bars(kind):
    out = []; p = 1.1000
    for i in range(40):
        o = p; c = p + .00005
        out.append(C(i, o, c + .00015, o - .00015, c)); p = c
    prev = out[-2]
    if kind == "up":      # outside, закрытие выше максимума прошлой свечи
        out[-1] = C(39, prev.close, prev.high + .00060, prev.low - .00020, prev.high + .00050)
    elif kind == "down":  # outside, закрытие ниже минимума прошлой свечи
        out[-1] = C(39, prev.close, prev.high + .00020, prev.low - .00060, prev.low - .00050)
    else:                 # outside, закрытие внутри диапазона прошлой свечи
        out[-1] = C(39, prev.close, prev.high + .00050, prev.low - .00050, prev.close + .00002)
    return out


def test_close_above_resolves_long():
    b = _bars("up")
    lng = candle_context.analyze_symbol("EUR/USD", {"H1": b}, 1, "H1")
    sht = candle_context.analyze_symbol("EUR/USD", {"H1": b}, -1, "H1")
    assert lng.double_trap_state == "RESOLVED" and lng.double_trap_direction == 1
    assert sht.double_trap_state == "RESOLVED" and sht.double_trap_direction == 1
    assert lng.score > sht.score


def test_close_below_resolves_short():
    b = _bars("down")
    ctx = candle_context.analyze_symbol("EUR/USD", {"H1": b}, -1, "H1")
    assert ctx.double_trap_state == "RESOLVED" and ctx.double_trap_direction == -1


def test_close_inside_stays_pending():
    b = _bars("inside")
    ctx = candle_context.analyze_symbol("EUR/USD", {"H1": b}, 1, "H1")
    assert ctx.double_trap_state == "PENDING"


def _double_check(res):
    return next(x for x in res["checks"] if x["name"] == "outside_double_trap")


def test_guard_passes_with_signal_and_blocks_against():
    b = _bars("up")
    buy = killer_trap_guard.inspect("EUR/USD", "LONG", {"H1": b})
    sell = killer_trap_guard.inspect("EUR/USD", "SHORT", {"H1": b})
    assert _double_check(buy)["status"] == "PASS"
    assert buy["reason"] != "double_trap_unresolved"
    assert sell["blocked"] and sell["reason"] == "double_trap_opposite"


def test_flag_off_restores_old_behaviour(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE116_OUTSIDE_CLOSE_RESOLVES", False, raising=False)
    ctx = candle_context.analyze_symbol("EUR/USD", {"H1": _bars("up")}, 1, "H1")
    assert ctx.double_trap_state == "PENDING"
