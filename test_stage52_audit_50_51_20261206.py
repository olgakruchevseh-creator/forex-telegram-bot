"""Stage52 — audit fixes on top of Stage50/51 (2026-12-06)."""
import random
from datetime import datetime, timedelta, timezone

import cisd
import module_funnel
from analysis import Candle


def _rows(*items):
    return [{"day": "d", "utc": str(i), "source": "order_block", "event": "e",
             "stage": st, "reason": rs} for i, (st, rs) in enumerate(items)]


def test_second_last_mile_block_stays_after_filters():
    text = module_funnel.daily_digest("d", _rows(
        ("ALLOW", ""), ("GATES_PASSED", ""),
        ("BLOCKED", "final_route_final_rr_too_low"),
        ("BLOCKED", "final_noise_guard_x")))
    assert "фильтры 1" in text
    assert "после фильтров: антишум (x) 1" in text


def test_early_block_of_later_poll_does_not_hide_after_filters_stop():
    text = module_funnel.daily_digest("d", _rows(
        ("ALLOW", ""), ("GATES_PASSED", ""),
        ("BLOCKED", "final_route_final_rr_too_low"),
        ("BLOCKED", "final_significance_low")))
    assert "фильтры 1" in text
    assert "после фильтров: маршрут: RR до TR1 мал 1" in text


def test_sent_after_late_block_still_wins():
    text = module_funnel.daily_digest("d", _rows(
        ("ALLOW", ""), ("GATES_PASSED", ""),
        ("BLOCKED", "final_noise_guard_x"), ("SENT", "telegram_delivered")))
    assert "отправлено 1" in text


def test_plain_master_block_is_not_after_filters():
    text = module_funnel.daily_digest("d", _rows(("ALLOW", ""), ("BLOCKED", "final_master_x")))
    assert "фильтры 0" in text and "после фильтров" not in text


def test_cisd_anchor_age_matches_level_candle():
    r = random.Random(7)
    t = datetime(2026, 1, 5, tzinfo=timezone.utc)
    found = 0
    for seed in range(400):
        r.seed(seed)
        p, bars = 1.1, []
        for i in range(70):
            o = p
            c = o + r.gauss(0, 0.0012)
            bars.append(Candle((t + timedelta(hours=i)).isoformat(), o,
                               max(o, c) + abs(r.gauss(0, 0.0004)),
                               min(o, c) - abs(r.gauss(0, 0.0004)), c))
            p = c
        for side in (1, -1):
            ctx = cisd._detect({"H1": bars}, "H1", side)
            if ctx:
                prior = [b for b in bars][:-1]
                assert prior[-ctx.anchor_age].open == ctx.level
                found += 1
    assert found > 0
