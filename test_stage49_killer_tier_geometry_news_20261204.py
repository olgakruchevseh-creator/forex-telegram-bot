"""Stage49 (04.12.2026): KILLER-3 AUD/USD SHORT — cancel inside own zone, NFP in horizon."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import killer_engine as ke

AUD = {"entry": 0.65611, "atr": 0.00113, "invalidation": 0.65611 + 1.2 * 0.00113,
       "targets": [0.65611 - 0.00113, 0.65611 - 1.75 * 0.00113, 0.65611 - 2.5 * 0.00113],
       "family_marks": [{"family": "levels", "htf": True, "zone": (0.65700, 0.65815), "level": None}]}


def test_audusd_card_cancel_inside_zone_is_rejected():
    geo = ke._tier_geometry(AUD, -1)
    assert geo["invalidation"] > 0.65815          # stop moved beyond the zone
    assert geo["rr_tr1"] < 0.6 and not geo["ok"] and geo["reason"] == "tier_rr_below_min"


def test_price_far_from_zone_waits_for_retest():
    far = {**AUD, "entry": 0.65500, "targets": [0.65387, 0.653, 0.652], "invalidation": 0.65636}
    geo = ke._tier_geometry(far, -1)
    assert not geo["ok"] and geo["reason"] == "tier_far_from_zone"


def test_zone_below_cancel_keeps_original_levels():
    near = {**AUD, "family_marks": [{"family": "imbalance", "htf": True, "zone": (0.65620, 0.65640), "level": None}]}
    geo = ke._tier_geometry(near, -1)
    assert geo["ok"] and "invalidation" not in geo and geo["rr_tr1"] == 0.83


def test_nfp_inside_six_h1_blocks_observation():
    now = datetime(2026, 12, 4, 11, 5, tzinfo=timezone.utc)
    nfp = SimpleNamespace(impact="HIGH", currency="USD", title="Non-Farm Payrolls",
                          dt_utc=datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc), event_id="nfp")
    assert not ke._news_guard("AUD/USD", [nfp], now)["blocked"]          # old 120-min window missed it
    assert ke._news_guard("AUD/USD", [nfp], now, before_minutes=360)["blocked"]
    out = ke._tier_verdict({"levels", "imbalance", "structure"},
                           {"levels": {"H1"}, "imbalance": {"H1"}, "structure": {"H4"}},
                           {**AUD, "score": 80, "tf_views": {"H1": -1, "H4": -1}}, {}, -1,
                           ke._news_guard("AUD/USD", [nfp], now, before_minutes=360))
    assert out["tier"] is None and out["tier_reason"] == "tier_news_in_horizon"


def test_after_news_window_is_90_minutes():
    nfp = SimpleNamespace(impact="HIGH", currency="USD", title="Non-Farm Payrolls",
                          dt_utc=datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc), event_id="nfp")
    assert ke._news_guard("AUD/USD", [nfp], datetime(2026, 12, 4, 14, 50, tzinfo=timezone.utc))["blocked"]
    assert not ke._news_guard("AUD/USD", [nfp], datetime(2026, 12, 4, 15, 5, tzinfo=timezone.utc))["blocked"]
