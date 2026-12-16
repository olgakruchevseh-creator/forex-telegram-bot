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

Stage37 (аудит этапа 35):
* окна PAIR_SIDE / FLIP / HOURLY_CAP считаются в H1-свечах, а не в секундах:
  карточки уходят в первые ~16 минут после закрытия H1, и секундное окно
  давало разный ответ для 11:02 и 11:06;
* обязательные карточки (AMD, обязательный пробой уровня, PDH/PDL) и KILLER
  не тратят часовой лимит и не получают PAIR_SIDE — как в старом лимите;
* FLIP срабатывает, только если Навигатор ещё ведёт АКТИВНЫЙ маршрут в
  противоположную сторону и новая карточка не является разворотной (ATS).
  Отменённый/завершённый маршрут — это уже не «дёрганье», а новый сценарий.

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


# Stage78 (N78-1): bot.py hashes the STAMPED primary. The appended
# «—— контекст соседних модулей ——» block carries the live currency gap
# («сила в сторону LONG: +0.37») and route progress, which change every scan,
# so TEXT_DUP could never match a re-emitted card. The score lines below are
# the same volatile set that signal_context.event_fingerprint ignores.
_CONTEXT_MARKER = "—— контекст соседних модулей ——"
_VOLATILE_SCORE = re.compile(
    r"^[^\w\n]*(?:Качество|Вероятность|Оценка сценария|Killer Score|Уверенность(?: модели)?|"
    r"Статус решения|Currency Strength|Контекст младших ТФ|Сила валют W1/D1/H4/H1)\s*:[^\n]*$",
    re.M | re.I)


def _stable_body(text: str) -> str:
    body = text or ""
    if getattr(cfg, "STAGE78_NOISE_HASH_STABLE", True):
        cut = body.find(_CONTEXT_MARKER)
        if cut >= 0:
            body = body[:cut]
        body = _VOLATILE_SCORE.sub("", body)
    return body


def text_hash(text: str) -> str:
    body = _VOLATILE.sub("", _stable_body(text))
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


_REVERSAL_MARKERS = ("ATS REVERSAL", "НАПРАВЛЕНИЕ СМЕНИЛОСЬ")
# Stage107 (C78-1): карточки, чей смысл и есть разворот. Ищутся только в заголовке.
_REVERSAL_TITLES = ("ЛОЖНЫЙ ПРОБОЙ", "QUASIMODO", "СНЯТИЕ ЛИКВИДНОСТИ", "СНЯТИЕ PDH", "СНЯТИЕ PDL",
                    "CRT — CANDLE RANGE", "TURTLE SOUP")


def _is_reversal(text: str) -> bool:
    upper = (text or "").upper()
    if any(m in upper for m in _REVERSAL_MARKERS):
        return True
    title = " ".join([x for x in upper.splitlines() if x.strip() and not x.strip().startswith("━")][:2])
    return any(m in title for m in _REVERSAL_TITLES)


def _h1(ts: float) -> int:
    """Номер часа UTC: карточки одного закрытия H1 попадают в один номер."""
    return int(float(ts) // 3600)


def _windows_h1(minutes: float) -> int:
    """60 мин -> 1 H1 (тот же час), 120 мин -> 2 H1 (этот и предыдущий)."""
    return max(0, -(-int(round(float(minutes))) // 60))


def _opposite_route_active(pair: str, side: str) -> bool:
    """Ведёт ли Навигатор ещё активный маршрут против этой карточки.
    При ошибке чтения считаем, что ведёт (флаг только пишется в лог)."""
    try:
        import signal_navigator
        item = (signal_navigator._load().get("active") or {}).get(pair) or {}
        return item.get("status") == "ACTIVE" and item.get("side") not in ("", None, side)
    except Exception:
        log.exception("NOISE_GUARD_NAVIGATOR_READ_FAILED pair=%s", pair)
        return True


def check(state: dict, pair: str, side: str, text: str, now: float | None = None,
          *, mandatory: bool = False, route_active=None) -> Verdict:
    """route_active(pair, side) -> bool; по умолчанию читает Навигатор."""
    now = time.time() if now is None else now
    verdict = Verdict()
    if not getattr(cfg, "STAGE35_NOISE_GUARD_ENABLED", True) or not pair or not side:
        return verdict
    sent = _sent(state, now)
    side_h1 = _windows_h1(getattr(cfg, "STAGE35_NOISE_PAIR_SIDE_COOLDOWN_MIN", 60))
    flip_h1 = _windows_h1(getattr(cfg, "STAGE35_NOISE_FLIP_GUARD_MIN", 120))
    cap = int(getattr(cfg, "STAGE35_NOISE_MAX_CARDS_PER_HOUR", 4) or 0)
    dup_s = 3600 * float(getattr(cfg, "STAGE35_NOISE_TEXT_DEDUP_HOURS", 24))
    digest = text_hash(text)
    exempt = _exempt_from_rate(text) or bool(mandatory)
    now_h1 = _h1(now)

    def age_h1(item):
        return now_h1 - int(item.get("h1", _h1(item.get("ts", 0))))

    same = [x for x in sent if x.get("pair") == pair and x.get("side") == side]
    if side_h1 > 0 and not exempt:
        recent = [x for x in same if age_h1(x) < side_h1]
        if recent:
            last = max(recent, key=lambda x: x["ts"])
            verdict.reasons.append("PAIR_SIDE")
            verdict.details["pair_side_min_ago"] = round((now - float(last["ts"])) / 60, 1)
            verdict.details["pair_side_last_source"] = last.get("source", "")
    if flip_h1 > 0 and not _is_reversal(text):
        opposite = [x for x in sent if x.get("pair") == pair and x.get("side") not in ("", side)
                    and age_h1(x) < flip_h1]
        if opposite and (route_active or _opposite_route_active)(pair, side):
            last = max(opposite, key=lambda x: x["ts"])
            verdict.reasons.append("FLIP")
            verdict.details["flip_min_ago"] = round((now - float(last["ts"])) / 60, 1)
            verdict.details["flip_last_side"] = last.get("side", "")
    if cap > 0 and not exempt:
        hour = [x for x in sent if age_h1(x) == 0 and not x.get("exempt")]
        if len(hour) >= cap:
            verdict.reasons.append("HOURLY_CAP")
            verdict.details["cards_this_h1"] = len(hour)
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


def remember(state: dict, pair: str, side: str, source: str, text: str, now: float | None = None,
             *, mandatory: bool = False) -> None:
    """Вызывать только после успешной доставки карточки в Telegram."""
    if not getattr(cfg, "STAGE35_NOISE_GUARD_ENABLED", True) or not pair:
        return
    now = time.time() if now is None else now
    _sent(state, now).append({"ts": now, "h1": _h1(now), "pair": pair, "side": side or "",
                              "source": source or "", "hash": text_hash(text),
                              "exempt": _exempt_from_rate(text) or bool(mandatory)})
