"""Stage66 — раунд 12: жизненный цикл уровней (levels).

Каждый тест воспроизводит ошибку, найденную на синтетическом рынке, и падает
на коде Stage65.
"""
import pytest

import config as cfg
import levels
from analysis import Candle

ATR = 0.0010
SYM = "EUR/USD"


def _zone(kind="resistance", low=1.1000, high=1.1010, state="активна"):
    return levels.Zone("z1", SYM, kind, low, high, (low + high) / 2, ["H4", "H1"], 85.0, 4,
                       0, 0, "", 0, state, [])


def _bar(hour, o, h, l, c, day=8):
    return Candle(f"2026-12-{day:02d} {hour:02d}:00:00", o, h, l, c)


def _step(zone, bars):
    return levels.detect_events(zone, {"H1": bars}, bars[-1].close, {"H1": ATR},
                                {"H1": bars[-1].dt}, False)


def _run(zone, bars):
    """Feed closed H1 bars one by one, like the scanner does."""
    out = []
    for i in range(2, len(bars) + 1):
        out.append([e[0] for e in _step(zone, bars[:i])])
    return out


def _break_and_hold_up(zone):
    bars = [
        _bar(9, 1.0995, 1.1005, 1.0990, 1.1000),
        _bar(10, 1.1002, 1.1035, 1.1001, 1.1032),   # пробой вверх телом
        _bar(11, 1.1032, 1.1045, 1.1028, 1.1040),   # удержание
    ]
    evs = _run(zone, bars)
    assert "break" in evs[0] and "hold" in evs[1]
    return bars


def test_continuation_after_hold_does_not_invalidate_level():
    zone = _zone()
    bars = _break_and_hold_up(zone)
    bars.append(_bar(12, 1.1040, 1.1060, 1.1038, 1.1055))   # продолжение — норма пробоя
    evs = _run(zone, bars)
    assert "invalid" not in evs[-1]
    assert zone.state == "удержание подтверждено"
    # ...и ретест после продолжения снова возможен
    bars.append(_bar(13, 1.1050, 1.1052, 1.1008, 1.1030))
    assert "retest" in _run(zone, bars)[-1]


def test_close_back_below_after_hold_cancels_the_flip():
    zone = _zone()
    bars = _break_and_hold_up(zone)
    bars.append(_bar(12, 1.1040, 1.1042, 1.0975, 1.0980))   # вернулись ниже зоны с запасом
    evs = _step(zone, bars)
    assert ("invalid", "SHORT") in [(e[0], e[2]) for e in evs]
    assert zone.state == "недействительна"


def test_role_changed_level_is_invalidated_when_crossed_back():
    zone = _zone(kind="support", state="роль изменена")
    zone.original_kind, zone.broken_side = "resistance", "up"
    zone.break_dt, zone.hold_dt, zone.retest_dt = ("2026-12-08 05:00:00", "2026-12-08 06:00:00",
                                                   "2026-12-08 07:00:00")
    bars = [_bar(9, 1.1020, 1.1025, 1.1012, 1.1015), _bar(10, 1.1015, 1.1018, 1.0975, 1.0978)]
    evs = _step(zone, bars)
    assert ("invalid", "SHORT") in [(e[0], e[2]) for e in evs]
    assert zone.state == "недействительна"


def test_role_changed_level_gives_a_confirmed_bounce_and_keeps_its_role():
    zone = _zone(kind="support", state="роль изменена")
    zone.original_kind, zone.broken_side = "resistance", "up"
    zone.break_dt = zone.hold_dt = zone.retest_dt = "2026-12-08 05:00:00"
    bars = [
        _bar(8, 1.1030, 1.1035, 1.1018, 1.1020),
        _bar(9, 1.1020, 1.1028, 1.1004, 1.1025),   # тест поддержки сверху, закрытие выше
        _bar(10, 1.1025, 1.1040, 1.1022, 1.1038),  # продолжение роста
    ]
    evs = _run(zone, bars)
    assert "bounce_sup" in evs[-1]
    assert zone.state == "роль изменена" and zone.kind == "support"


def test_crossing_from_the_far_side_is_not_a_bounce():
    zone = _zone(kind="resistance")
    bars = [
        _bar(8, 1.1030, 1.1036, 1.1022, 1.1028),   # цена над «сопротивлением»
        _bar(9, 1.1026, 1.1030, 1.0984, 1.0988),   # пролёт сквозь зону сверху вниз
    ]
    _step(zone, bars)
    assert zone.pending_bounce_dt == ""
    bars.append(_bar(10, 1.0988, 1.0990, 1.0970, 1.0975))
    assert not any(e[0] == "bounce_res" for e in _step(zone, bars))


def test_ordinary_bounce_from_below_still_works():
    zone = _zone(kind="resistance")
    bars = [
        _bar(8, 1.0980, 1.0992, 1.0978, 1.0990),
        _bar(9, 1.0990, 1.1006, 1.0980, 1.0984),   # тест снизу, закрытие ниже
        _bar(10, 1.0984, 1.0986, 1.0968, 1.0972),  # продолжение
    ]
    assert "bounce_res" in _run(zone, bars)[-1]


def test_single_tf_cluster_does_not_chain_past_the_cap():
    d1 = [Candle(f"2026-0{1 + i // 28}-{1 + i % 28:02d} 00:00:00", 1.1, 1.101, 1.099, 1.1)
          for i in range(30)]
    tol = levels.merge_tol(SYM, "D1", d1, 1.1)
    # восемь swing-high, каждый в шаге 0.9 tol от предыдущего: цепочка, а не одна зона
    raw = [{"tf": "D1", "kind": "resistance", "price": 1.1 + k * tol * 0.9,
            "low": 1.1 + k * tol * 0.9 - 0.0005, "high": 1.1 + k * tol * 0.9 + 0.0005,
            "dt": f"2026-01-{k + 1:02d}", "idx": k, "impulse": 1.0} for k in range(8)]
    out = levels.cluster_tf(SYM, "D1", d1, raw)
    cap = 0.0001 * cfg.LEVEL_MAX_ZONE_PIPS
    assert len(out) > 1
    assert max(c["high"] - c["low"] for c in out) <= max(tol + 0.0010, cap) + 1e-12


@pytest.mark.parametrize("flag", ["STAGE66_LEVELS_NO_CONTINUATION_INVALID", "STAGE66_LEVELS_FLIP_FAILURE_INVALID",
                                  "STAGE66_LEVELS_ROLE_ZONE_LIVE", "STAGE66_LEVELS_BOUNCE_APPROACH_SIDE",
                                  "STAGE66_LEVELS_CLUSTER_SPAN"])
def test_stage66_flags_present_and_on(flag):
    assert getattr(cfg, flag) is True


def test_old_behaviour_restored_by_flag(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE66_LEVELS_NO_CONTINUATION_INVALID", False)
    zone = _zone()
    bars = _break_and_hold_up(zone)
    bars.append(_bar(12, 1.1040, 1.1060, 1.1038, 1.1055))
    assert "invalid" in _run(zone, bars)[-1]
