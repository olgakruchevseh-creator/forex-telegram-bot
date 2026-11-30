"""Stage30C: audit of the 30.11.2026 09:00 European briefing (display only)."""
from types import SimpleNamespace

import briefing
import config as cfg
import session_projection_reports as spr
import session_pullback_consensus as spc


# ---------- C1: one level map per (pair, closed H1) ----------

def test_c1_second_build_does_not_overwrite_board_levels(monkeypatch):
    import levels
    snaps = iter([
        {"as_of_h1": "2026-11-30 07:00", "lifecycle_synced": False,
         "current_zones": [{"low": 0.54441, "high": 0.54656, "status": "СТАТУС НЕ ПРОВЕРЕН"}],
         "supports": [], "resistances": []},
        {"as_of_h1": "2026-11-30 07:00", "lifecycle_synced": True,
         "current_zones": [{"low": 0.54279, "high": 0.54493, "status": "ОТБОЙ ПОДТВЕРЖДЁН"}],
         "supports": [], "resistances": []},
    ])
    monkeypatch.setattr(levels, "briefing_levels_snapshot", lambda *a, **k: next(snaps))
    briefing._LEVELS_BRIEF_CACHE.clear()
    first = levels.briefing_levels_snapshot("NZD/USD", {})
    briefing._LEVELS_BRIEF_CACHE["NZD/USD"] = first
    # emulate the code path of build_pair_briefs for the second call
    second = levels.briefing_levels_snapshot("NZD/USD", {})
    cached = briefing._LEVELS_BRIEF_CACHE.get("NZD/USD")
    assert str(cached["as_of_h1"]) == str(second["as_of_h1"])
    assert briefing._levels_signature(cached) != briefing._levels_signature(second)
    # _one_level_map must return the board's (first) snapshot
    assert spr._one_level_map("NZD/USD", cached) is cached


def test_c1_real_build_pair_briefs_twice(monkeypatch):
    import levels
    from datetime import datetime, timezone
    calls = [0]

    def snap(*a, **k):
        calls[0] += 1
        return {"as_of_h1": "H1-X", "current_zones": [{"low": calls[0], "high": calls[0] + 1, "status": "s"}],
                "supports": [], "resistances": []}

    monkeypatch.setattr(levels, "briefing_levels_snapshot", snap)
    briefing._LEVELS_BRIEF_CACHE.clear()
    market = {p: {} for p in cfg.PAIRS}
    first = briefing.build_pair_briefs(market, {}, [], datetime.now(timezone.utc))
    second = briefing.build_pair_briefs(market, {}, [], datetime.now(timezone.utc))
    assert first[0].levels_brief == second[0].levels_brief
    assert spr._one_level_map(first[0].symbol, second[0].levels_brief) == first[0].levels_brief
    briefing._LEVELS_BRIEF_CACHE.clear()


# ---------- C2: divergence wording ----------

def _div(kind, direction, peer=""):
    return SimpleNamespace(confirmed=True, kind=kind, direction=direction, peer=peer)


def test_c2_smt_against_scenario_is_named():
    note = briefing._divergence_note(_div("SMT_BULLISH", 1, "EUR/USD"), -1)
    assert "бычья SMT-дивергенция" in note
    assert "EUR/USD не подтвердил" in note
    assert "ПРОТИВ сценария" in note
    assert "дивергенция подтверждена" not in note


def test_c2_supporting_divergence():
    note = briefing._divergence_note(_div("RSI_HIDDEN_BEARISH", -1), -1)
    assert note == " · скрытая медвежья дивергенция RSI · за сценарий"


def test_c2_flag_off_keeps_old_text(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE30C_DIVERGENCE_SIDE", False)
    assert briefing._divergence_note(_div("RSI_HIDDEN_BEARISH", -1), -1) == " · скрытая медвежья дивергенция RSI"


# ---------- C3: price already inside Next Pivot zone ----------

def _bundle(current, low, high, side="SHORT", kind="low"):
    return {"symbol": "AUD/USD",
            "echo": {"result": {"side": None}},
            "pivot": {"result": {"side": side, "kind": kind, "zone_low": low,
                                 "zone_high": high, "current": current}},
            "zigzag": {}, "levels_brief": {}, "period": "", "h1_closed_at": ""}


def test_c3_inside_zone_has_no_arrow():
    text = spr.combined_pair_caption(_bundle(0.6628, 0.66215, 0.66324))
    line = next(x for x in text.splitlines() if x.startswith("Next Pivot:"))
    assert "цена уже в зоне ОСНОВАНИЙ" in line and "ШОРТ" not in line and "🔴" not in line


def test_c3_outside_zone_keeps_direction():
    text = spr.combined_pair_caption(_bundle(0.6650, 0.66215, 0.66324))
    line = next(x for x in text.splitlines() if x.startswith("Next Pivot:"))
    assert "ОСНОВАНИЯ 0.66215–0.66324" in line


# ---------- C4: weak Echo is not the «основной» side ----------

def test_c4_weak_echo_not_thesis(monkeypatch):
    seen = {}

    def fake_classify(symbol, correction, d1, h4, by_tf):
        seen["called"] = True
        return SimpleNamespace(mode="NONE", move_atr=0.0)

    monkeypatch.setattr(spc.pullback_regime, "classify", fake_classify)
    bundle = {"echo": {"result": {"side": "LONG", "raw_confidence": 53}},
              "pivot": {"result": {}}, "zigzag": {"main_side": 0}}
    out = spc.analyze("USD/JPY", bundle, {}, {"stage": "ACTIVE", "continuation": 1})
    assert out["stage"] == "NONE" and out["continuation"] == 0
    assert "called" not in seen


def test_c4_strong_echo_still_thesis(monkeypatch):
    monkeypatch.setattr(spc.pullback_regime, "classify",
                        lambda *a, **k: SimpleNamespace(mode="NONE", move_atr=0.0))
    bundle = {"echo": {"result": {"side": "LONG", "raw_confidence": 70}},
              "pivot": {"result": {}}, "zigzag": {}}
    out = spc.analyze("USD/JPY", bundle, {}, None)
    assert out["continuation"] == 1


# ---------- C5/C6: board and leader ----------

def _brief(**kw):
    b = briefing.PairBrief.__new__(briefing.PairBrief)
    defaults = dict(symbol="EUR/USD", side=None, state="КОНФЛИКТ СТРУКТУРЫ H4", agree="2/3",
                    agree_n=2, gap=-0.17, zigzag_h4_mixed=False, score=5.0)
    defaults.update(kw)
    for k, v in defaults.items():
        setattr(b, k, v)
    return b


def test_c5_veto_reason_and_block_reasons(monkeypatch):
    monkeypatch.setattr(briefing, "session_pair_side", lambda b: "SHORT")
    b = _brief()
    assert briefing._side_veto_reason(b) == "ZigZag H4 против"
    reasons = briefing._leader_block_reasons(b)
    assert reasons and reasons[0] == "направление сессии снято: ZigZag H4 против"


def test_c6_session_confirmed_candidate_wins(monkeypatch):
    a = _brief(symbol="AUD/USD", side=None, state="ТРЕНД", score=9.0)
    e = _brief(symbol="EUR/USD", side="SHORT", state="ТРЕНД", score=6.0)
    monkeypatch.setattr(briefing, "technical_pair_side", lambda b: "SHORT")
    assert briefing._best_candidate([a, e]) is e
    monkeypatch.setattr(cfg, "STAGE30C_LEADER_REASONS", False)
    assert briefing._best_candidate([a, e]) is a
