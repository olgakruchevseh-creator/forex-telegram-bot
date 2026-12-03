"""Stage46b: candle invalidation line, RR gate, one-line market picture."""
from types import SimpleNamespace
from pathlib import Path

import patterns as P
import signal_navigator as nav

_RAW = (Path(__file__).parent / "fixture_stage46_nzdusd_belt_hold.txt").read_text(encoding="utf8").splitlines()
SOURCE = "\n".join(_RAW[23:46])


def test_candle_card_has_invalidation():
    p = P.Pattern("Медвежий Belt Hold", "SHORT", "H1", 78, 75, "x", 0.54052, "2026-12-03T13:00:00Z")
    text = P._fmt("NZD/USD", p, "SHORT", "", {}, [])
    assert "Отмена: закрытие H1 выше 0.54052" in text


def test_real_nzdusd_case_rr_below_one():
    rr = nav._risk_reward("NZD/USD", "SHORT", 0.53955, 0.53866, [SOURCE])
    assert round(rr["risk_pips"], 1) == 9.7 and round(rr["reward_pips"], 1) == 8.9
    assert rr["rr"] < 1.0
    line = nav._rr_card_lines("NZD/USD", "SHORT", {"current": 0.53955}, [{"price": 0.53866}], [SOURCE])[0]
    assert "RR 0.92" in line and "⚠️ цель ближе отмены" in line


def test_rr_gate_blocks_pattern_and_only_observes_other(monkeypatch):
    card = ("💱 Пара: NZD/USD\nНаправление: SHORT 🔴\nРежим: ЛОКАЛЬНОЕ ДВИЖЕНИЕ\n"
            "Начало маршрута H1: 0.53955\n• TR1 (H1 ATR): 0.53866 · на 100% общего маршрута\n")
    bar = SimpleNamespace(dt="2026-12-03 14:00:00", close=0.53955)
    monkeypatch.setattr(nav.movement_progress, "_bars", lambda by_tf, tf: [bar])
    monkeypatch.setattr(nav, "_load", lambda: {})
    blocked = nav.validate_final_trade_route(SOURCE, {"NZD/USD": {"H1": [bar]}}, (card, []))
    assert blocked["reason"] == "final_rr_too_low" and not blocked["eligible"]
    other = SOURCE.replace("🧩 ПАТТЕРН ПОДТВЕРЖДЁН", "🧱 РЕТЕСТ ORDER BLOCK")
    passed = nav.validate_final_trade_route(other, {"NZD/USD": {"H1": [bar]}}, (card, []))
    assert passed["eligible"] and passed["rr_tr1"] < 1.0


def test_picture_line_reconciles_trend_words():
    line = nav._picture_line("SHORT", ["• Стадия старшего движения SHORT: ЗРЕЛЫЙ · совпадают W1/D1/H4/H1: 3/4"],
                             "RANGE", "ЛОКАЛЬНОЕ ДВИЖЕНИЕ")
    assert line == "📌 Картина: старшее движение SHORT (3/4 ТФ за) · волна H4 без направления · сигнал: локальное движение"
