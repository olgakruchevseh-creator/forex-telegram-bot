"""Stage91 · Levels-сопровождение брифинга: карточка на каждую пару + картинка + направление."""
import random
from datetime import datetime, timedelta, timezone

import briefing_level_watch as w
from analysis import Candle


def _h1(n=80, seed=3, start=1.1000, drift=0.0):
    r = random.Random(seed)
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    p, out = start, []
    for i in range(n):
        t = end - timedelta(hours=n - 1 - i)
        o = p
        c = o + drift + r.gauss(0, 0.0006)
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), o, max(o, c) + 0.0003, min(o, c) - 0.0003, c))
        p = c
    return out


def test_event_direction_reads_each_event_as_long_or_short():
    assert w.event_direction("support", "touch1")[0] == 1
    assert w.event_direction("resistance", "touch1")[0] == -1
    assert w.event_direction("support", "break")[0] == -2
    assert w.event_direction("resistance", "break")[0] == 2
    assert w.event_direction("support", "false_break")[0] == 2
    assert w.event_direction("resistance", "role")[0] == 2
    assert w.event_direction("support", "hold")[0] == -1
    assert w.event_direction("current", "touch1")[0] == 0
    assert w.event_direction("support", "hold_end", "Возврат в зону после удержания")[0] == 0
    assert w.event_direction("support", "hold_end", "Возврат на исходную сторону после удержания")[0] == 1


def _zones(p):
    return [{"id": "s1", "label": "S1", "kind": "support", "low": p - 0.0010, "high": p + 0.0002, "published_at": ""},
            {"id": "r1", "label": "R1", "kind": "resistance", "low": p + 0.0030, "high": p + 0.0036, "published_at": ""},
            {"id": "s2", "label": "S2", "kind": "support", "low": p - 0.0050, "high": p - 0.0044, "published_at": ""}]


def test_outlook_long_has_target_and_invalidation(monkeypatch):
    bars = _h1()
    p = bars[-1].close
    monkeypatch.setattr(w, "_h1_bias", lambda by_tf: 1)
    out = w.pair_outlook("EUR/USD", [{"vote": 1}], _zones(p), {"H1": bars})
    assert out["side"] == "LONG" and out["score"] == 2
    assert out["target"]["label"] == "R1"
    assert abs(out["invalid"] - (p - 0.0010)) < 1e-12  # far edge of the support price is in


def test_outlook_neutral_gives_both_triggers(monkeypatch):
    bars = _h1()
    p = bars[-1].close
    monkeypatch.setattr(w, "_h1_bias", lambda by_tf: -1)
    out = w.pair_outlook("EUR/USD", [{"vote": 1}], _zones(p), {"H1": bars})
    assert out["side"] is None
    assert abs(out["break_up"] - (p + 0.0002)) < 1e-12 and abs(out["break_down"] - (p - 0.0010)) < 1e-12
    text = w.format_pair_card("EUR/USD", datetime(2026, 12, 9, 18, tzinfo=timezone.utc),
                              [{"label": "S1", "kind": "support", "low": p - .001, "high": p + .0002,
                                "title": "Первое касание после брифинга", "vote": 1,
                                "reading": "цена у поддержки: ждём отскок вверх"}], out)
    assert "НЕЙТРАЛЬНО" in text and "→ 🟢 ЛОНГ" in text and "→ 🔴 ШОРТ" in text
    assert "S1 поддержка" in text and "первое касание после брифинга" in text
    assert "не торговый сигнал" in text


def _insert_zone(c, ident, session, sym, label, kind, low, high, now):
    c.execute("INSERT INTO watched (id,session,symbol,label,kind,low,high,as_of_h1,published_at,expires_at)"
              " VALUES (?,?,?,?,?,?,?,?,?,?)",
              (ident, session, sym, label, kind, low, high, "2026-12-09T13:00:00+00:00",
               "2026-12-09T14:00:24+00:00", (now + timedelta(hours=5)).isoformat()))


def _seed_db(path, market):
    now = datetime.now(timezone.utc)
    with w._open(path) as c:
        for sym, kind, label in (("EUR/USD", "support", "S1"), ("AUD/USD", "current", "Z1")):
            bars = market[sym]["H1"]
            p = bars[-2].close
            _insert_zone(c, sym + label, "s", sym, label, kind, p - .0005, p + .0005, now)
            h1 = datetime.fromisoformat(bars[-2].dt).replace(tzinfo=timezone.utc).isoformat(timespec="seconds")
            c.execute("INSERT INTO watch_events (id,watch_id,symbol,h1,event,report,created_at) VALUES (?,?,?,?,?,?,?)",
                      ("ev" + sym, sym + label, sym, h1, "touch1", "x\nСобытие: Первое касание после брифинга",
                       now.isoformat()))
    return now


def test_claim_pair_cards_one_card_per_pair_with_image(tmp_path):
    market = {"EUR/USD": {"H1": _h1(seed=1)}, "AUD/USD": {"H1": _h1(seed=2, start=0.66)}}
    db = tmp_path / "w.sqlite3"
    _seed_db(db, market)
    cards = w.claim_pair_cards(market, path=db)
    assert sorted(c["symbol"] for c in cards) == ["AUD/USD", "EUR/USD"]
    for card in cards:
        assert len(card["ids"]) == 1
        assert card["report"].startswith(f"📍 LEVELS · {card['symbol']} · ")
        assert any(x in card["report"] for x in ("ЛОНГ", "ШОРТ", "НЕЙТРАЛЬНО"))
        assert card["image"] is not None and card["image"].getvalue()[:4] == b"\x89PNG"
    # leased: a second claim within 10 minutes returns nothing
    assert w.claim_pair_cards(market, path=db) == []
    # ACK one pair, release the other → only the released one comes back
    w.ack_digest(cards[0]["ids"], path=db, sent=True)
    w.ack_digest(cards[1]["ids"], path=db, sent=False)
    again = w.claim_pair_cards(market, path=db)
    assert [c["symbol"] for c in again] == [cards[1]["symbol"]]


def test_zones_of_an_older_briefing_are_not_used_as_target(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "_h1_bias", lambda by_tf: 1)
    market = {"EUR/USD": {"H1": _h1(seed=1)}}
    db = tmp_path / "w.sqlite3"
    now = _seed_db(db, {"EUR/USD": market["EUR/USD"], "AUD/USD": {"H1": _h1(seed=2, start=0.66)}})
    p = market["EUR/USD"]["H1"][-1].close
    with w._open(db) as c:
        # older briefing, still active, much closer resistance
        _insert_zone(c, "old_r1", "old", "EUR/USD", "R1", "resistance", p + .0004, p + .0006, now)
        # same briefing, the proper target
        _insert_zone(c, "new_r1", "s", "EUR/USD", "R1", "resistance", p + .0030, p + .0036, now)
    card = next(c for c in w.claim_pair_cards(market, path=db) if c["symbol"] == "EUR/USD")
    assert card["outlook"]["side"] == "LONG"
    assert abs(card["outlook"]["target"]["low"] - (p + .0030)) < 1e-12


def test_flag_off_keeps_the_old_digest(monkeypatch):
    import inspect, bot
    src = inspect.getsource(bot._observe_and_send_brief_levels)
    assert "claim_short_digests" in src and "STAGE91_LEVEL_WATCH_PER_PAIR" in src
