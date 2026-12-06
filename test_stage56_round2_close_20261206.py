"""Stage56 — раунд 2 (завершение): Эллиотт, A-B-C H1, Layer 25, новости, подпись брифинга."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import config as cfg
import briefing_delivery
import elliott_waves
import layer25_information_value as l25
import news
import zigzag_correction_structure as zcs
from analysis import Swing


def _bars(pivots, n):
    """Linear path through (index, price) pivots with tight wicks."""
    out = []
    for i in range(n):
        for (i0, p0), (i1, p1) in zip(pivots, pivots[1:]):
            if i0 <= i <= i1:
                price = p0 + (p1 - p0) * (i - i0) / max(1, i1 - i0)
                break
        else:
            price = pivots[-1][1]
        out.append(SimpleNamespace(high=price + 0.00005, low=price - 0.00005, open=price, close=price))
    return out


# --- Elliott: extending wave 3 is not «wave 4 forming» ----------------------
def _wave3_extending():
    piv = [(0, 1.0000), (10, 1.0100), (20, 1.0050), (35, 1.0200)]
    swings = [Swing(0, 1.0000 - 0.00005, "low"), Swing(10, 1.0100 + 0.00005, "high"),
              Swing(20, 1.0050 - 0.00005, "low"), Swing(35, 1.0200 + 0.00005, "high", final=False)]
    return swings, _bars(piv, 36)


def test_elliott_extending_last_swing_is_wave_3_not_4():
    swings, bars = _wave3_extending()
    res = elliott_waves.analyze(swings, bars, tf="H1")
    assert res["available"]
    assert res["current_wave"] == "3"
    assert res["current_side"] == 1          # price is still rising
    assert res["confirmed_waves"] == 2


def test_elliott_rollback_flag(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE56_ELLIOTT_FINAL_PIVOTS_ONLY", False)
    swings, bars = _wave3_extending()
    assert elliott_waves.analyze(swings, bars, tf="H1")["current_wave"] == "4"


def test_elliott_jpy_invalidation_three_decimals():
    waves = {"H1": {"available": True, "side": 1, "current_side": 1, "phase": "x",
                    "invalidation": 151.2345678}}
    text = "\n".join(elliott_waves.compact_lines(waves))
    assert "151.235" in text and "151.23457" not in text


# --- H1 A-B-C: extending C is a candidate, not a confirmed endpoint --------
def test_abc_with_extending_c_is_candidate():
    piv = [(0, 1.0200), (10, 1.0000), (20, 1.0120), (30, 0.9980)]
    swings = [Swing(0, 1.0200, "high"), Swing(10, 1.0000, "low"),
              Swing(20, 1.0120, "high"), Swing(30, 0.9980, "low", final=False)]
    out = zcs.build(swings, _bars(piv, 31), 1)
    corr = out["correction"]
    assert corr["available"]
    assert corr["status"] == "C_FORMING_CANDIDATE"
    assert corr["endpoint_confirmed"] is False
    assert all(p["confirmed"] for p in out["confirmed_pivots"])
    assert out["candidate_pivot"]["kind"] == "low"
    assert "C ФОРМИРУЕТСЯ" in "\n".join(zcs.compact_lines(out))


# --- Layer 25: opposing evidence is not «informative» for the candidate ----
_STACK = ({"reliability": 70}, {"stability_score": 70},
          {"mathematical_confidence": 70}, {"mathematical_resilience": 70})
_SHORT_FACTS = [{"side": "SHORT", "family": f, "timeframe": t}
                for f in ("STRUCTURE", "LIQUIDITY", "LOCATION") for t in ("D1", "H4", "H1")]


def test_l25_all_opposed_is_not_informative():
    long_ = l25.assess("EUR/USD", "LONG", {"facts": _SHORT_FACTS}, *_STACK)
    short = l25.assess("EUR/USD", "SHORT", {"facts": _SHORT_FACTS}, *_STACK)
    assert short["state"] == "INFORMATIVE"
    assert long_["state"] == "OPPOSED_INFORMATION"
    assert long_["information_value"] < short["information_value"] - 50
    assert long_["family_count"] == 0 and long_["opposed_family_count"] == 3


def test_l25_mirror_symmetry():
    facts_long = [{**f, "side": "LONG"} for f in _SHORT_FACTS]
    a = l25.assess("EUR/USD", "SHORT", {"facts": _SHORT_FACTS}, *_STACK)
    b = l25.assess("EUR/USD", "LONG", {"facts": facts_long}, *_STACK)
    assert a["information_value"] == b["information_value"] and a["state"] == b["state"]


# --- News -------------------------------------------------------------------
@pytest.mark.parametrize("title,expected", [
    ("Core PPI m/m", "Базовый PPI"),
    ("Core Retail Sales m/m", "Базовые розничные продажи"),
    ("PPI m/m", "Индекс цен производителей (PPI)"),
    ("Retail Sales m/m", "Розничные продажи"),
])
def test_news_specific_title_before_generic(title, expected):
    assert news.translate_title(title) == expected


def _ev(title, actual, forecast):
    return news.NewsEvent("x", title, "USD", "HIGH", datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc),
                          "—", forecast, actual, news.classify_effect(title))


def test_news_percent_print_measured_in_pp():
    assert news.interpret_print(_ev("Unemployment Rate", "4.1%", "4.0%")) == "negative"
    assert news.interpret_print(_ev("Unemployment Rate", "3.9%", "4.0%")) == "positive"
    assert news.interpret_print(_ev("Retail Sales m/m", "0.21%", "0.20%")) is None
    # Non-% values keep the relative rule.
    assert news.interpret_print(_ev("Unemployment Claims", "230K", "220K")) == "negative"


# --- Briefing caption: one zone, one status ---------------------------------
def test_caption_keeps_one_current_zone_row():
    pair = "💱 EUR/USD ━━\nНАПРАВЛЕНИЕ СЕССИИ: LONG\nТекущая зона: R1 1.1000–1.1010 · H1 · УДЕРЖАНИЕ"
    visual = "Текущая зона: R1 1.1000–1.1010 · H1 · ПРОБОЙ"
    cap = briefing_delivery.compact_pair_caption(pair, visual)
    assert sum(1 for line in cap.splitlines() if line.startswith("Текущая зона:")) == 1
