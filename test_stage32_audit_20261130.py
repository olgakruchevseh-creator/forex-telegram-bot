"""Stage32 audit (30.11.2026): fixes to stage30C/31 + scenario cancellation."""
import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import briefing
import briefing_delivery
import config as cfg
import divergence_context as dc
import news
import session_projection_reports as spr
from analysis import Candle

PAST = datetime(2026, 11, 25, 0, 0)


def _bars(n, start=PAST, step_h=1, lo=1.099, hi=1.101, close=1.1):
    return [Candle((start + timedelta(hours=i * step_h)).strftime("%Y-%m-%d %H:%M:%S"),
                   1.1, hi, lo, close) for i in range(n)]


# ---------------- B1: calendar outage is not «no news» ----------------

def _calendar_down(monkeypatch):
    monkeypatch.setattr(news, "fetch_ff", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(news, "_load_cache", lambda: [])
    monkeypatch.setattr(news, "_MEM_EVENTS", [])
    monkeypatch.setattr(news, "_MEM_TS", 0.0)


def test_load_events_outage_returns_empty_without_exception(monkeypatch):
    _calendar_down(monkeypatch)
    assert news.load_events() == []
    assert news.calendar_status() == "unavailable"


def test_killer_rejects_eligible_candidate_when_calendar_unavailable(monkeypatch):
    import killer_engine
    _calendar_down(monkeypatch)
    killer_engine.reset_memory()
    seen = []
    monkeypatch.setattr(killer_engine, "evaluate",
                        lambda *a, **k: {"eligible": True, "families": ["a"], "score": 90})
    monkeypatch.setattr(killer_engine, "_diag", lambda p, s, meta: seen.append(meta))
    monkeypatch.setattr(killer_engine.killer_audit, "record_attempt", lambda *a, **k: None)
    monkeypatch.setattr(killer_engine.killer_audit, "review_rejections", lambda *a, **k: None)
    monkeypatch.setattr(killer_engine.killer_audit, "review_outcomes", lambda *a, **k: None)
    market = {"EUR/USD": {"H1": _bars(40)}}
    out = killer_engine.process_candidates([], market, {})
    assert out == []
    assert seen and all(m.get("reason") == "news_calendar_unavailable" for m in seen)


def test_bot_master_path_checks_calendar_status():
    import bot
    src = inspect.getsource(bot)
    i = src.index("master_events = newsmod.load_events()")
    block = src[i:i + 600]
    assert "calendar_status()" in block and "STAGE32_CALENDAR_FAIL_CLOSED" in block


def test_previous_week_cache_is_not_used():
    now = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)  # Monday
    last_week = [news.NewsEvent("x", "CPI", "USD", "HIGH", datetime(2026, 11, 27, 13, 30, tzinfo=timezone.utc),
                                "—", "—", "—", "higher_is_positive")]
    this_week = [news.NewsEvent("y", "GDP", "CAD", "HIGH", datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc),
                                "—", "—", "—", "higher_is_positive")]
    assert news._cache_is_previous_week(last_week, now) is True
    assert news._cache_is_previous_week(this_week, now) is False


# ---------------- A1: verified level map wins ----------------

def test_synced_level_map_replaces_unsynced_first(monkeypatch):
    import levels
    calls = iter([
        {"as_of_h1": "2026-11-30 07:00:00", "lifecycle_synced": False, "current_zones": [{"low": 1, "high": 2}]},
        {"as_of_h1": "2026-11-30 07:00:00", "lifecycle_synced": True, "current_zones": [{"low": 3, "high": 4}]},
    ])
    monkeypatch.setattr(levels, "briefing_levels_snapshot", lambda *a, **k: next(calls))
    monkeypatch.setattr(cfg, "PAIRS", ["EUR/USD"])
    briefing._LEVELS_BRIEF_CACHE.clear()
    now = datetime(2026, 11, 30, 8, 5, tzinfo=timezone.utc)
    first = briefing.build_pair_briefs({}, {}, [], now)[0]
    second = briefing.build_pair_briefs({}, {}, [], now)[0]
    assert first.levels_brief["lifecycle_synced"] is False
    assert second.levels_brief["lifecycle_synced"] is True
    assert second.levels_brief.get("upgraded_after_sync") is True


# ---------------- A2/A3: ATS honesty ----------------

def _ats(monkeypatch, h1_bias):
    import ats_reversal_point as ats
    h1 = _bars(40)
    last = h1[-1]
    h1[-1] = Candle(last.dt, 1.1005, 1.1008, 1.0960, 1.0962)
    setup = ats.Setup("EUR/USD|SHORT|x|1.1030", "EUR/USD", "SHORT", 1.1030, 1.0985, h1[-2].dt, last_dt=h1[-2].dt)
    monkeypatch.setattr(ats, "_bias", lambda tf, bars: h1_bias if tf == "H1" else 0)
    monkeypatch.setattr(ats.ohlc_movement, "early_entry_check", lambda *a, **k: {"allow": True})
    return ats, ats._confirm(setup, h1[-30:], h1, [], [], {}, {"H1": h1})


def test_ats_quality_lower_when_h1_against(monkeypatch):
    _, against = _ats(monkeypatch, 1)   # SHORT reversal, H1 still LONG
    ats, aligned = _ats(monkeypatch, -1)
    assert against["quality"] < aligned["quality"]
    assert "H1-уклон: ПРОТИВ" in ats._format(against)
    assert "H1-уклон: ЗА" in ats._format(aligned)


def test_ats_micro_line_neutral_is_not_agreement(monkeypatch):
    ats, e = _ats(monkeypatch, -1)
    text = ats._format({**e, "m15_bias": 0, "m5_bias": 0})
    assert "M15/M5: НЕЙТРАЛЬНО (не против)" in text
    assert "M15/M5: СОГЛАСОВАНО" in ats._format({**e, "m15_bias": -1, "m5_bias": 0})


# ---------------- A4: Order Block reaction body direction ----------------

def test_order_block_checks_reaction_body_sign():
    import order_block
    src = inspect.getsource(order_block.confirm_retest)
    assert "(current.close - current.open) * wanted < 0" in src
    assert "OB_REACTION_AGAINST_BODY" in src
    assert cfg.STAGE32_OB_BODY_DIRECTION_OBSERVE is True
    assert cfg.STAGE32_OB_BODY_DIRECTION_BLOCK is True      # Stage107: наблюдение закончено, запрет включён


# ---------------- C1: SMT ----------------

def _smt_market(peer_shift_h=0, reclaim=False):
    own = _bars(40)
    i = len(own) - (2 if reclaim else 1)
    own[i] = Candle(own[i].dt, 1.1, 1.101, 1.096, 1.0995)   # new low, peer does not confirm
    if reclaim:
        own[-1] = Candle(own[-1].dt, 1.0995, 1.1008, 1.0985, 1.1002)
    peer = _bars(40, start=PAST + timedelta(hours=peer_shift_h))
    return {"EUR/USD": {"H1": own}, "GBP/USD": {"H1": peer}, "USD/CHF": {"H1": []}}


def test_smt_lagging_peer_is_not_compared():
    r = dc.analyze_symbol("EUR/USD", _smt_market(peer_shift_h=-5))
    assert not (r and r.kind.startswith("SMT_"))


def test_smt_without_reclaim_is_not_confirmed():
    r = dc.analyze_symbol("EUR/USD", _smt_market())
    assert not (r and r.kind.startswith("SMT_") and r.confirmed)


def test_smt_with_reclaim_is_confirmed():
    r = dc.analyze_symbol("EUR/USD", _smt_market(reclaim=True))
    assert r and r.kind == "SMT_BULLISH" and r.confirmed and r.peer == "GBP/USD"


# ---------------- B2/B3: what cancels a scenario ----------------

def _brief(**kw):
    base = dict(symbol="EUR/USD", agree="2/3", agree_n=2, gap=0.2, state="ТРЕНД", news_near=False,
                zigzag_h4_mixed=False,
                invalidation={"close": 1.1000, "H1": {"LONG": 1.0950, "SHORT": 1.1050},
                              "H4": {"LONG": 1.0900, "SHORT": 1.1100}})
    base.update(kw)
    return SimpleNamespace(**base)


def test_invalidation_text_long_short_and_broken():
    assert briefing.invalidation_text(_brief(), "LONG", "H1") == \
        "Отмена (H1): закрытие H1 ниже 1.09500 (свинг ZigZag H1 ± 0.12 ATR)"
    assert "выше 1.11000" in briefing.invalidation_text(_brief(), "SHORT", "H4")
    broken = _brief(invalidation={"close": 1.0940, "H1": {"LONG": 1.0950, "SHORT": None}})
    assert "УЖЕ произошло" in briefing.invalidation_text(broken, "LONG", "H1")
    assert "уровень не задан" in briefing.invalidation_text(broken, "SHORT", "H1")
    assert briefing.invalidation_text(_brief(invalidation=None), "LONG", "H1") == ""


def test_invalidation_levels_from_zigzag_extremes():
    h1 = _bars(30)
    inv = briefing._invalidation_levels("EUR/USD", {"H1": h1}, {"last_extremes": {"H1": {"high": 1.105, "low": 1.095}}})
    assert inv["H1"]["LONG"] < 1.095 < 1.105 < inv["H1"]["SHORT"]


def test_forecast_marks_h4_conflict_and_news(monkeypatch):
    monkeypatch.setattr(briefing, "technical_pair_side", lambda _b: "LONG")
    monkeypatch.setattr(briefing.divergence_context, "analyze_symbol", lambda *_: None)
    monkeypatch.setattr(briefing.divergence_context, "score_delta", lambda *_: 0)
    text = "\n".join(briefing.format_next_session_bias([_brief(state="КОНФЛИКТ СТРУКТУРЫ H4", news_near=True)], {}))
    assert "ZigZag H4 против — сценарий под вопросом" in text
    assert "HIGH-новость" in text
    score = int(text.split("балл прогноза сессии ")[1].split("/")[0])
    assert score <= cfg.STAGE32_FORECAST_CONFLICT_MAX
    assert "Отмена (H4): закрытие H1 ниже 1.09000" in text


def test_compact_caption_keeps_cancel_line():
    pair_text = "\n".join(["━━━ 💱 EUR/USD ━━━", "🟢 НАПРАВЛЕНИЕ СЕССИИ: ЛОНГ",
                           "Отмена (H1): закрытие H1 ниже 1.09500 (свинг ZigZag H1 ± 0.12 ATR)",
                           "W1 ЛОНГ · D1 ЛОНГ"] + [f"Состояние: {'x' * 60}"])
    visual = "\n".join(["🧩 EUR/USD · ПАТТЕРНЫ · H1"] + [f"H1: {'y' * 150}" for _ in range(6)])
    cap = briefing_delivery.compact_pair_caption(pair_text, visual)
    assert "Отмена (H1): закрытие H1 ниже 1.09500" in cap
    assert cap.index("НАПРАВЛЕНИЕ СЕССИИ") < cap.index("Отмена (H1)")


def test_pivot_caption_has_zone_cancel_line_below_stack():
    bundle = {"symbol": "EUR/USD", "echo": {"result": {"side": "SHORT", "direction_probability": 70}},
              "pivot": {"result": {"side": "SHORT", "kind": "low", "zone_low": 1.11140, "zone_high": 1.12291,
                                   "current": 1.13}},
              "zigzag": {"zigzag_directions": {"H1": -1}}}
    lines = spr.combined_pair_caption(bundle).splitlines()
    assert lines[2].startswith("Next Pivot: 🔴 ШОРТ")
    assert "Зона Next Pivot отменяется: закрытие H1 ниже 1.11140 (зона пройдена без реакции)" in lines[4:]


@pytest.mark.parametrize("flag", [
    "STAGE32_CALENDAR_FAIL_CLOSED", "STAGE32_LEVEL_MAP_PREFER_SYNCED", "STAGE32_ATS_H1_BIAS_SCORE",
    "STAGE32_ATS_MICRO_WORDING", "STAGE32_SMT_TIME_ALIGN", "STAGE32_SMT_REQUIRE_RECLAIM",
    "STAGE32_BRIEF_INVALIDATION", "STAGE32_FORECAST_VETO_NOTES"])
def test_stage32_flags_default_on(flag):
    assert getattr(cfg, flag) is True
