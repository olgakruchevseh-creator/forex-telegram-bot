"""Stage50: daily/weekly report consistency (funnel late block, eff windows, card R)."""
import module_funnel
import module_weights
import daily_calibration_report as dcr


def _row(ev, stage, utc, reason=""):
    return {"day": "2026-12-04", "utc": utc, "source": "patterns", "pair": "EUR/USD",
            "side": "LONG", "event": ev, "stage": stage, "reason": reason}


def test_block_after_gates_passed_shows_real_reason():
    rows = [_row("e1", "ALLOW", "2026-12-04T08:01:00+00:00"),
            _row("e1", "GATES_PASSED", "2026-12-04T08:02:00+00:00", "final_delivery_gates_passed"),
            _row("e1", "BLOCKED", "2026-12-04T08:02:05+00:00", "final_route_final_rr_too_low")]
    text = module_funnel.daily_digest("2026-12-04", rows)
    assert "прошла фильтры, не отправлена" not in text
    assert "после фильтров: маршрут: RR до TR1 мал 1" in text
    assert "фильтры 1 → отправлено 0" in text


def test_sent_still_wins_and_plain_block_unchanged():
    rows = [_row("e1", "GATES_PASSED", "2026-12-04T08:02:00+00:00"),
            _row("e1", "SENT", "2026-12-04T08:03:00+00:00"),
            _row("e2", "ALLOW", "2026-12-04T08:01:00+00:00"),
            _row("e2", "BLOCKED", "2026-12-04T08:02:00+00:00", "final_master_not_CONFIRMED")]
    text = module_funnel.daily_digest("2026-12-04", rows)
    assert "отправлено 1" in text and "фильтры 1" in text
    assert "после фильтров" not in text


def test_card_r_reports_median_and_atr_result():
    recs = [
        {"source": "Patterns", "status": "TARGET", "card_status": "TP", "card_r": 2.0,
         "entry": 1.1000, "card_stop": 1.0998, "atr": 0.0010, "entry_dt": ""},
        {"source": "Patterns", "status": "INVALIDATED", "card_status": "SL", "card_r": -8.0,
         "entry": 1.1000, "card_stop": 1.0999, "atr": 0.0010, "entry_dt": ""},
        {"source": "Patterns", "status": "INVALIDATED", "card_status": "NOT_EVALUATED",
         "card_levels_status": "NO_LEVELS", "entry_dt": ""},
    ]
    from datetime import datetime, timezone
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    for r in recs:
        r["entry_dt"] = "2026-12-04T08:00:00+00:00"
    s = module_weights.module_stats(recs, now=now)["Patterns"]
    assert s["card_avg_r"] == -3.0 and s["card_median_r"] == -3.0 and s["card_worst_r"] == -8.0
    # 2R × 0.2 ATR = +0.4 ATR; −8R × 0.1 ATR = −0.8 ATR → mean −0.2 ATR
    assert abs(s["card_avg_res_atr"] + 0.2) < 1e-9
    assert s["card_tight_stops"] == 2 and s["card_unscored"] == 1


def test_level_progress_class():
    base = {"side": "LONG", "trigger_price": 1.1000, "targets": {"TR1": 1.1100}}
    assert dcr._level_progress_class(dict(base, confirmation_price=1.1010)) == "early"
    assert dcr._level_progress_class(dict(base, confirmation_price=1.1030)) == "timely"
    assert dcr._level_progress_class(dict(base, confirmation_price=1.1060)) == "late"
    assert dcr._level_progress_class({"side": "LONG"}) == "unknown"
