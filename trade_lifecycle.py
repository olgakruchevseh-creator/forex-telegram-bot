"""Единый статус торгового решения: новый вход vs сопровождение vs тишина.

Не является самостоятельной стратегией и не добавляет KILLER-семейство.
Склеивает уже существующие факты: новости, сессия, режим, путь до цели.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import config as cfg
import news as newsmod
import market_regime
import session_cycle_context
from analysis import split_pair

_LOCAL_TZ = ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))


def _as_local(now_local: datetime | None = None) -> datetime:
    """Session clock is always Europe/Amsterdam, never the host machine TZ."""
    now = now_local or datetime.now(_LOCAL_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=_LOCAL_TZ)
    return now.astimezone(_LOCAL_TZ)

NEW_ENTRY = "NEW_ENTRY"
MANAGE = "MANAGE"
WATCH = "WATCH"
STAND_DOWN = "STAND_DOWN"

NEWS_CLEAR = "CLEAR"
NEWS_PRE_EVENT = "PRE_EVENT"
NEWS_POST_NO_SURPRISE = "POST_NO_SURPRISE"
NEWS_POST_UNCERTAIN = "POST_DIRECTION_UNCONFIRMED"
NEWS_SURPRISE_WITH = "SURPRISE_WITH"
NEWS_SURPRISE_AGAINST = "SURPRISE_AGAINST"

_REASON_RU = {
    "ok_new_entry": "новый вход разрешён",
    "pre_event_stand_down": "до важного события новые входы закрыты",
    "surprise_against": "сюрприз новости против сценария",
    "post_event_no_surprise": "после события нет подтверждённого сюрприза",
    "post_event_direction_unconfirmed": "после CPI направление не подтверждено реакцией цены",
    "asia_compression": "азиатское сжатие — не новый вход",
    "session_balance": "сессия в балансе/накоплении",
    "regime_compression": "рынок в сжатии",
    "insufficient_room_to_tr1": "слишком мало места до TR1",
    "insufficient_room_to_route": "маршрут TR1–TR3 уже короткий",
    "late_after_impulse": "импульс уже реализован, только сопровождение",
    "displacement_already_consumed": "смещение уже съедено",
    "confirmed_structural_reversal": "подтверждён структурный разворот против",
    "stale_source": "факт источника уже старый для нового входа",
    "short_horizon": "горизонт текущего импульса слишком короткий",
    "small_range_candles": "свечи слишком мелкие для нового входа",
    "correlated_usd_exposure": "та же ставка на USD уже открыта в другой паре",
    "manage_active_route": "направление живо, новый вход не нужен",
    "watch_context_only": "контекст есть, готового входа нет",
    # Stage64: reasons that ohlc_movement.early_entry_check passes through
    # the significance gate; they used to be shown as raw English codes.
    "fresh_impulse_already_extended": "свежий импульс уже растянут",
    "multi_bar_move_already_extended": "многосвечное движение уже растянуто",
    "small_route": "маршрут слишком короткий",
    # Stage86 (C64-3)
    "opposite_active_route": "по этой паре уже идёт активный маршрут в обратную сторону",
    "post_surprise_settling": "новость в нашу сторону, ждём 15 мин, пока уляжется спайк",
}


def reason_ru(code: str) -> str:
    return _REASON_RU.get(code or "", code or "")


def _usd_expected(symbol: str, side: int) -> int:
    base, quote = split_pair(symbol)
    if base == "USD":
        return side
    if quote == "USD":
        return -side
    return 0


def _print_usd_dir(event: newsmod.NewsEvent) -> int:
    """+1/-1: directional interpretation where justified; 0: no verified side.

    A hot/cold CPI print is a *numerical* surprise, not proof that a currency
    strengthened/weakened. Monetary-policy repricing and the price response
    must be observed before asserting a trading direction.
    """
    if newsmod.is_cpi_event(event):
        return 0
    verdict = newsmod.interpret_print(event)
    if verdict == "positive":
        return 1
    if verdict == "negative":
        return -1
    return 0


def classify_news(symbol: str, side: int, events: list, now_utc: datetime | None = None) -> dict:
    now_utc = now_utc or datetime.now(timezone.utc)
    base, quote = split_pair(symbol)
    before = int(getattr(cfg, "MASTER_NEWS_BLOCK_BEFORE_MINUTES", 60))
    after = int(getattr(cfg, "MASTER_NEWS_BLOCK_AFTER_MINUTES", 30))
    usd_exp = _usd_expected(symbol, side)
    best = {
        "mode": NEWS_CLEAR,
        "event": None,
        "minutes_left": None,
        "title": "",
        "currency": "",
    }
    rank = {
        NEWS_CLEAR: 0,
        NEWS_POST_NO_SURPRISE: 1,
        NEWS_POST_UNCERTAIN: 3,
        NEWS_SURPRISE_WITH: 2,
        NEWS_PRE_EVENT: 3,
        NEWS_SURPRISE_AGAINST: 4,
    }
    for event in newsmod.high_events(events or []):
        if event.currency not in (base, quote):
            continue
        if newsmod.is_speech_event(event) and not newsmod.has_actual(event):
            left = newsmod.minutes_left(event, now_utc)
            if -after <= left <= before and rank[NEWS_PRE_EVENT] > rank[best["mode"]]:
                best = {
                    "mode": NEWS_PRE_EVENT,
                    "event": event,
                    "minutes_left": left,
                    "title": event.title,
                    "currency": event.currency,
                }
            continue
        left = newsmod.minutes_left(event, now_utc)
        if not (-after <= left <= before):
            continue
        released = newsmod.has_released_actual(event, now_utc)
        # IMPORTANT: minutes_left() rounds to minutes; left==0 may still
        # mean the scheduled publication is seconds in the future.
        before_release = now_utc < event.dt_utc
        surprise_dir = _print_usd_dir(event) if released else 0
        if before_release:
            mode = NEWS_PRE_EVENT
        elif surprise_dir == 0:
            mode = NEWS_POST_UNCERTAIN if newsmod.is_cpi_event(event) else NEWS_POST_NO_SURPRISE
        else:
            event_usd = surprise_dir if event.currency == "USD" else (
                -surprise_dir if event.currency in (base, quote) and "USD" in (base, quote) else 0
            )
            if event.currency != "USD":
                # Усиление базовой валюты помогает LONG, котируемой — SHORT.
                pair_dir = surprise_dir if event.currency == base else -surprise_dir
                mode = NEWS_SURPRISE_WITH if pair_dir == side else NEWS_SURPRISE_AGAINST
            else:
                mode = NEWS_SURPRISE_WITH if event_usd == usd_exp and usd_exp else (
                    NEWS_SURPRISE_AGAINST if usd_exp and event_usd == -usd_exp else NEWS_POST_NO_SURPRISE
                )
        if rank[mode] >= rank[best["mode"]]:
            best = {
                "mode": mode,
                "event": event,
                "minutes_left": left,
                "title": event.title,
                "currency": event.currency,
            }
    return best


def current_session_key(now_local: datetime | None = None) -> str:
    hour = _as_local(now_local).hour
    if hour >= 15:
        return "AMERICA"
    if hour >= 9:
        return "EUROPE"
    return "ASIA"


def session_character(symbol: str, by_tf: dict, now_local: datetime | None = None) -> dict:
    now_local = _as_local(now_local)
    phases = session_cycle_context.analyze_symbol(symbol, by_tf, now_local)
    key = current_session_key(now_local)
    current = next((p for p in phases if p.session == key), None)
    return {
        "session": key,
        "phase": getattr(current, "phase", ""),
        "status": getattr(current, "status", ""),
        "direction": int(getattr(current, "direction", 0) or 0),
        "reason": getattr(current, "reason", ""),
        "bars": int(getattr(current, "bars", 0) or 0),
    }


def _same_usd_bet(symbol: str, side: str, other_symbol: str, other_side: str) -> bool:
    if not symbol or not side or not other_symbol or not other_side:
        return False
    if symbol == other_symbol:
        return True
    a_base, a_quote = split_pair(symbol)
    b_base, b_quote = split_pair(other_symbol)
    if "USD" not in (a_base, a_quote) or "USD" not in (b_base, b_quote):
        return False
    a_usd = 1 if (a_base == "USD" and side == "LONG") or (a_quote == "USD" and side == "SHORT") else -1
    if a_quote == "USD" and side == "LONG":
        a_usd = -1
    if a_base == "USD" and side == "SHORT":
        a_usd = -1
    b_usd = 1 if (b_base == "USD" and other_side == "LONG") or (b_quote == "USD" and other_side == "SHORT") else -1
    if b_quote == "USD" and other_side == "LONG":
        b_usd = -1
    if b_base == "USD" and other_side == "SHORT":
        b_usd = -1
    # Normalize via expected USD direction.
    def usd_dir(sym: str, sd: str) -> int:
        base, quote = split_pair(sym)
        side_i = 1 if sd == "LONG" else -1
        if base == "USD":
            return side_i
        if quote == "USD":
            return -side_i
        return 0
    return usd_dir(symbol, side) == usd_dir(other_symbol, other_side) and usd_dir(symbol, side) != 0


@dataclass
class Lifecycle:
    status: str
    reason: str
    news_mode: str
    session: str
    session_phase: str
    allow_new_entry: bool
    allow_manage: bool
    detail: str = ""

    def describe(self) -> str:
        status_ru = {
            NEW_ENTRY: "НОВЫЙ ВХОД",
            MANAGE: "СОПРОВОЖДЕНИЕ",
            WATCH: "НАБЛЮДЕНИЕ",
            STAND_DOWN: "ПАУЗА",
        }.get(self.status, self.status)
        line = f"Статус решения: {status_ru} · {reason_ru(self.reason)}"
        if self.detail:
            line += f" · {self.detail}"
        return line


def evaluate(
    symbol: str,
    side: int | str,
    by_tf: dict | None = None,
    events: list | None = None,
    now_utc: datetime | None = None,
    significance: dict | None = None,
    regime_name: str = "",
    active_routes: dict | None = None,
    now_local: datetime | None = None,
) -> Lifecycle:
    if isinstance(side, str):
        side_i = 1 if side.upper() == "LONG" else -1 if side.upper() == "SHORT" else 0
        side_s = side.upper()
    else:
        side_i = int(side or 0)
        side_s = "LONG" if side_i > 0 else "SHORT" if side_i < 0 else ""

    if (now_local is None and now_utc is not None and now_utc.tzinfo is not None
            and getattr(cfg, "STAGE64_LIFECYCLE_SNAPSHOT_CLOCK", True)):
        # Stage64 (C62-1): an explicit snapshot time also drives the session clock.
        now_local = now_utc.astimezone(_LOCAL_TZ)
    now_utc = now_utc or datetime.now(timezone.utc)
    news_info = classify_news(symbol, side_i, events or [], now_utc)
    sess = session_character(symbol, by_tf or {}, now_local)
    if not regime_name and by_tf:
        try:
            regime = market_regime.analyze_symbol(symbol, by_tf)
            regime_name = getattr(regime, "name", "") or ""
        except Exception:
            regime_name = ""

    sig = significance or {}
    sig_reason = str(sig.get("reason") or "")
    sig_eligible = bool(sig.get("eligible", True)) if significance is not None else True

    detail_bits = []
    if news_info.get("title"):
        detail_bits.append(f"{news_info['currency']} {news_info['title'][:48]}")
    if sess.get("phase"):
        detail_bits.append(f"{sess['session']}: {sess['phase']}")
    detail = " · ".join(detail_bits)

    # 1. News regimes
    mode = news_info["mode"]
    if mode == NEWS_SURPRISE_AGAINST:
        return Lifecycle(STAND_DOWN, "surprise_against", mode, sess["session"], sess["phase"], False, False, detail)
    if mode == NEWS_PRE_EVENT:
        return Lifecycle(STAND_DOWN, "pre_event_stand_down", mode, sess["session"], sess["phase"], False, True, detail)
    if mode in (NEWS_POST_NO_SURPRISE, NEWS_POST_UNCERTAIN):
        reason = "post_event_direction_unconfirmed" if mode == NEWS_POST_UNCERTAIN else "post_event_no_surprise"
        return Lifecycle(WATCH, reason, mode, sess["session"], sess["phase"], False, True, detail)
    if mode == NEWS_SURPRISE_WITH and getattr(cfg, "STAGE86_NEWS_SURPRISE_SETTLE", True):
        # Stage86 (C64-3): the first minutes after a release are the spike and
        # its first retrace. A surprise in our favour keeps the direction alive,
        # but a NEW entry waits until the print has settled.
        settle = int(getattr(cfg, "NEWS_SURPRISE_WITH_SETTLE_MINUTES", 15))
        left = news_info.get("minutes_left")
        if left is not None and -float(left) < settle:
            return Lifecycle(WATCH, "post_surprise_settling", mode, sess["session"], sess["phase"], False, True, detail)

    # 2. Hard significance reasons that mean "direction may live, entry is late"
    late_reasons = {
        "insufficient_room_to_tr1", "insufficient_room_to_route",
        "late_after_impulse", "displacement_already_consumed",
        "stale_source", "short_horizon",
    }
    if getattr(cfg, "STAGE64_LIFECYCLE_LATE_REASONS", True):
        # Stage64: an already-extended move means «direction may live, the
        # entry is late» exactly like late_after_impulse → MANAGE, not WATCH.
        late_reasons |= {"fresh_impulse_already_extended", "multi_bar_move_already_extended"}
    if significance is not None and not sig_eligible and sig_reason in late_reasons:
        return Lifecycle(MANAGE, sig_reason, mode, sess["session"], sess["phase"], False, True, detail)
    if significance is not None and not sig_eligible and sig_reason == "confirmed_structural_reversal":
        return Lifecycle(STAND_DOWN, sig_reason, mode, sess["session"], sess["phase"], False, False, detail)
    if significance is not None and not sig_eligible:
        return Lifecycle(WATCH, sig_reason or "watch_context_only", mode, sess["session"], sess["phase"], False, True, detail)

    # 3. Session / regime character
    phase = (sess.get("phase") or "").upper()
    if sess.get("session") == "ASIA" and any(x in phase for x in ("НАКОПЛЕНИЕ", "БАЛАНС")):
        return Lifecycle(WATCH, "asia_compression", mode, sess["session"], sess["phase"], False, True, detail)
    europe_exempt = sess.get("session") == "EUROPE"
    if europe_exempt and getattr(cfg, "STAGE86_EUROPE_BALANCE_AFTER_OPEN", True):
        # Stage86 (C64-4): the first two Europe H1 building a range are the
        # normal set-up before the London move. If Europe is still in
        # accumulation/balance after N closed H1, the session is dead → watch.
        europe_exempt = int(sess.get("bars") or 0) < int(getattr(cfg, "EUROPE_BALANCE_MIN_CLOSED_H1", 3))
    if any(x in phase for x in ("НАКОПЛЕНИЕ", "БАЛАНС / РАСПРЕДЕЛЕНИЕ")) and not europe_exempt:
        return Lifecycle(WATCH, "session_balance", mode, sess["session"], sess["phase"], False, True, detail)
    if "COMPRESSION" in (regime_name or "").upper() or "СЖАТИЕ" in (regime_name or "").upper():
        return Lifecycle(WATCH, "regime_compression", mode, sess["session"], sess["phase"], False, True, detail)

    # 4. Correlated USD exposure against already active routes
    if active_routes and side_s:
        for other_symbol, route in (active_routes or {}).items():
            if not isinstance(route, dict):
                continue
            if route.get("status") != "ACTIVE":
                continue
            other_side = str(route.get("side") or "")
            if other_symbol != symbol and _same_usd_bet(symbol, side_s, str(other_symbol), other_side):
                return Lifecycle(
                    WATCH, "correlated_usd_exposure", mode, sess["session"], sess["phase"],
                    False, True, f"{other_symbol} {other_side}",
                )
            if other_symbol == symbol and other_side == side_s:
                return Lifecycle(MANAGE, "manage_active_route", mode, sess["session"], sess["phase"], False, True, detail)
            if (other_symbol == symbol and other_side in ("LONG", "SHORT") and other_side != side_s
                    and getattr(cfg, "STAGE86_LIFECYCLE_OPPOSITE_ROUTE", True)):
                # Stage86 (C64-3): the bot's own ACTIVE route on this pair points
                # the other way. A new entry against it is a contradiction, not a
                # setup: watch until that route is closed or invalidated.
                return Lifecycle(
                    WATCH, "opposite_active_route", mode, sess["session"], sess["phase"],
                    False, True, f"{other_symbol} {other_side}",
                )

    return Lifecycle(NEW_ENTRY, "ok_new_entry", mode, sess["session"], sess["phase"], True, True, detail)


def news_blocks_new_entry(symbol: str, events: list, now_utc: datetime | None = None, side: int = 1) -> bool:
    info = classify_news(symbol, side, events or [], now_utc)
    if (info["mode"] == NEWS_SURPRISE_WITH and getattr(cfg, "STAGE86_NEWS_SURPRISE_SETTLE", True)
            and info.get("minutes_left") is not None
            and -float(info["minutes_left"]) < int(getattr(cfg, "NEWS_SURPRISE_WITH_SETTLE_MINUTES", 15))):
        return True  # Stage86 (C64-3): same settle window as evaluate().
    return info["mode"] in {NEWS_PRE_EVENT, NEWS_SURPRISE_AGAINST, NEWS_POST_NO_SURPRISE, NEWS_POST_UNCERTAIN}
