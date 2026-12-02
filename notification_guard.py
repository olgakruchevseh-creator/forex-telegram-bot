"""Stage35: антиспам торговых карточек поверх существующих защит.

Уже было до этапа 35 и здесь не дублируется:
* точные повторы — постоянные event ID (_event_already_delivered);
* кулдаун одного семейства модулей на пару+направление (cooldown_ok, 1.5 ч).

Добавлено (идея — notification_noise.py из ZhuLinsen/daily_stock_analysis, MIT):
* PAIR_SIDE  — та же пара и то же направление от ЛЮБОГО модуля чаще,
               чем раз в STAGE35_NOISE_PAIR_SIDE_COOLDOWN_MIN минут;
* FLIP       — противоположное направление по той же паре в пределах
               STAGE35_NOISE_FLIP_GUARD_MIN минут (LONG, потом сразу SHORT);
* HOURLY_CAP — больше STAGE35_NOISE_MAX_CARDS_PER_HOUR карточек за скользящий час;
* TEXT_DUP   — тот же текст карточки (без времени и текущей цены) в пределах
               STAGE35_NOISE_TEXT_DEDUP_HOURS часов.

По умолчанию режим наблюдения: verdict считается и пишется в лог
NOISE_GUARD_OBSERVE, карточка уходит как раньше. Запрет включается флагом
STAGE35_NOISE_GUARD_ENFORCE = True.
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass, field

import config as cfg

log = logging.getLogger("fxbot.notification_guard")

STATE_KEY = "noise_guard_35"
_VOLATILE = re.compile(
    r"^(?:[^\w\n]*)(?:Текущая цена|Время|Цена сейчас|Обновлено|Закрытие H1|Свеча)[^\n]*$", re.M | re.I)
_CLOCK = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_ISO = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ][\d:+.Z-]+\b")


@dataclass
class Verdict:
    allowed: bool = True
    reasons: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)

    @property
    def reason(self) -> str:
        return ",".join(self.reasons) or "ok"


def text_hash(text: str) -> str:
    body = _VOLATILE.sub("", text or "")
    body = _ISO.sub("", body)
    body = _CLOCK.sub("", body)
    body = re.sub(r"\s+", " ", body).strip().lower()
    return hashlib.sha256(body.encode()).hexdigest()[:20]


def _sent(state: dict, now: float) -> list[dict]:
    keep_s = 3600 * max(48.0, float(getattr(cfg, "STAGE35_NOISE_TEXT_DEDUP_HOURS", 24)))
    items = [x for x in (state.get(STATE_KEY) or {}).get("sent", [])
             if isinstance(x, dict) and now - float(x.get("ts", 0)) <= keep_s]
    state.setdefault(STATE_KEY, {})["sent"] = items
    return items


def _exempt_from_rate(text: str) -> bool:
    return bool(getattr(cfg, "KILLER_BYPASS_HOURLY_CAP", True)) and "🏹🎯 KILLER" in (text or "")


def check(state: dict, pair: str, side: str, text: str, now: float | None = None) -> Verdict:
    now = time.time() if now is None else now
    verdict = Verdict()
    if not getattr(cfg, "STAGE35_NOISE_GUARD_ENABLED", True) or not pair or not side:
        return verdict
    sent = _sent(state, now)
    side_cd = 60 * float(getattr(cfg, "STAGE35_NOISE_PAIR_SIDE_COOLDOWN_MIN", 60))
    flip_cd = 60 * float(getattr(cfg, "STAGE35_NOISE_FLIP_GUARD_MIN", 120))
    cap = int(getattr(cfg, "STAGE35_NOISE_MAX_CARDS_PER_HOUR", 4) or 0)
    dup_s = 3600 * float(getattr(cfg, "STAGE35_NOISE_TEXT_DEDUP_HOURS", 24))
    digest = text_hash(text)
    exempt = _exempt_from_rate(text)

    same = [x for x in sent if x.get("pair") == pair and x.get("side") == side]
    if side_cd > 0 and not exempt:
        recent = [x for x in same if now - float(x["ts"]) < side_cd]
        if recent:
            last = max(recent, key=lambda x: x["ts"])
            verdict.reasons.append("PAIR_SIDE")
            verdict.details["pair_side_min_ago"] = round((now - float(last["ts"])) / 60, 1)
            verdict.details["pair_side_last_source"] = last.get("source", "")
    if flip_cd > 0:
        opposite = [x for x in sent if x.get("pair") == pair and x.get("side") not in ("", side)
                    and now - float(x["ts"]) < flip_cd]
        if opposite:
            last = max(opposite, key=lambda x: x["ts"])
            verdict.reasons.append("FLIP")
            verdict.details["flip_min_ago"] = round((now - float(last["ts"])) / 60, 1)
            verdict.details["flip_last_side"] = last.get("side", "")
    if cap > 0 and not exempt:
        hour = [x for x in sent if now - float(x["ts"]) < 3600 and not x.get("exempt")]
        if len(hour) >= cap:
            verdict.reasons.append("HOURLY_CAP")
            verdict.details["cards_last_hour"] = len(hour)
    if dup_s > 0 and any(x.get("hash") == digest and now - float(x["ts"]) < dup_s for x in sent):
        verdict.reasons.append("TEXT_DUP")
    verdict.allowed = not verdict.reasons
    return verdict


def enforce() -> bool:
    return bool(getattr(cfg, "STAGE35_NOISE_GUARD_ENFORCE", False))


def log_verdict(verdict: Verdict, pair: str, side: str, source: str) -> None:
    if verdict.allowed:
        return
    log.info("NOISE_GUARD_%s pair=%s side=%s source=%s reasons=%s details=%s",
             "BLOCK" if enforce() else "OBSERVE", pair, side, source, verdict.reason, verdict.details)


def remember(state: dict, pair: str, side: str, source: str, text: str, now: float | None = None) -> None:
    """Вызывать только после успешной доставки карточки в Telegram."""
    if not getattr(cfg, "STAGE35_NOISE_GUARD_ENABLED", True) or not pair:
        return
    now = time.time() if now is None else now
    _sent(state, now).append({"ts": now, "pair": pair, "side": side or "", "source": source or "",
                              "hash": text_hash(text), "exempt": _exempt_from_rate(text)})
