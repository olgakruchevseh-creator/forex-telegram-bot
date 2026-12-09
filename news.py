"""Экономический календарь для сессионного брифинга.

Источник — недельный JSON Forex Factory, без API-ключа.
Twelve Data здесь не используется: у него нет нормального FX-календаря.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import requests

import config as cfg

log = logging.getLogger("fxbot.news")
LOCAL_TZ = ZoneInfo("Europe/Amsterdam")

FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FF_URL_NEXT = "https://nfs.faireconomy.media/ff_calendar_nextweek.json"
_CALENDAR_STATUS = "unavailable"  # live / cache / unavailable
_MEM_EVENTS: list = []
_MEM_TS = 0.0
_MEM_STATUS = "unavailable"
_FF_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; FXBriefing/1.0; +https://forexfactory.com/calendar)",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.8",
    "Referer": "https://www.forexfactory.com/calendar",
}

COUNTRY_TO_CCY = {
    "US": "USD", "USA": "USD", "UNITED STATES": "USD", "USD": "USD",
    "EU": "EUR", "EMU": "EUR", "EZ": "EUR", "EUR": "EUR",
    "DE": "EUR", "GERMANY": "EUR", "FR": "EUR", "IT": "EUR", "ES": "EUR",
    "GB": "GBP", "UK": "GBP", "UNITED KINGDOM": "GBP", "GBP": "GBP",
    "JP": "JPY", "JAPAN": "JPY", "JPY": "JPY",
    "CH": "CHF", "SWITZERLAND": "CHF", "CHF": "CHF",
    "AU": "AUD", "AUSTRALIA": "AUD", "AUD": "AUD",
    "NZ": "NZD", "NEW ZEALAND": "NZD", "NZD": "NZD",
    "CA": "CAD", "CANADA": "CAD", "CAD": "CAD",
}

# higher_is_positive: Actual выше Forecast обычно плюс для валюты.
# higher_is_negative: Actual выше Forecast обычно минус (безработица, заявки).
HIGHER_NEGATIVE = (
    "unemployment", "jobless", "claims", "безработиц",
)
HIGHER_POSITIVE = (
    "payroll", "nfp", "employment change", "nonfarm", "gdp",
    "cpi", "inflation", "ppi", "retail", "pmi", "ism",
    "confidence", "sentiment", "production", "manufactur",
    "building permit", "housing start", "home sales",
    "trade balance", "wage", "average hourly", "interest rate",
    "cash rate", "bank rate", "refi",
)
CONTEXT_DEPENDENT = (
    "speech", "speaks", "fomc", "minutes", "statement", "testimony",
    "press conference", "decision", "auction",
)
SPEECH_MARKERS = ("speech", "speaks", "testimony", "press conference")
BRIEFING_LOW_WATCH_MARKERS = ("trade balance", "balance of trade")
# Нечисловые/институциональные события могут иметь MEDIUM в календаре, но
# для сессионного брифинга их нельзя терять: они способны менять ожидания
# по валюте даже без публикации Actual.
BRIEFING_CONTEXT_MARKERS = (
    "speech", "speaks", "testimony", "press conference",
    "minutes", "statement", "decision", "meeting", "hearing",
    "ecb", "boe", "snb", "rba", "rbnz", "boc", "boj", "fomc",
)

# Числовые MEDIUM-релизы, которые могут быть значимыми для внутридневного FX.
# Источник календаря не всегда одинаково маркирует предварительные инфляционные
# и другие ключевые макро-релизы, поэтому нельзя полагаться только на HIGH.
BRIEFING_MACRO_WATCH_MARKERS = (
    "inflation", "cpi", "consumer price", "pce", "price index",
    "gdp", "gross domestic product",
    "employment", "payroll", "unemployment", "jobless claims",
    "retail sales", "pmi", "ism", "ppi", "producer price",
    "interest rate", "cash rate", "bank rate",
)

TITLE_RU = (
    # Более специфичные названия должны идти раньше общих подстрок.
    ("core pce price index", "Базовый индекс цен расходов на личное потребление (Core PCE)"),
    ("core pce", "Базовый индекс цен расходов на личное потребление (Core PCE)"),
    ("pce price index", "Индекс цен расходов на личное потребление (PCE)"),
    ("core cpi", "Базовый CPI"),
    ("core consumer price", "Базовый CPI"),
    ("nonfarm payrolls", "Занятость вне сельского хозяйства (NFP)"),
    ("non-farm payrolls", "Занятость вне сельского хозяйства (NFP)"),
    ("unemployment rate", "Уровень безработицы"),
    ("initial jobless claims", "Первичные заявки на пособие по безработице"),
    ("continuing jobless claims", "Повторные заявки на пособие по безработице"),
    ("average hourly earnings", "Средняя почасовая оплата"),
    ("adp nonfarm", "Занятость ADP"),
    ("adp employment", "Занятость ADP"),
    ("interest rate decision", "Решение по процентной ставке"),
    ("cash rate", "Процентная ставка"),
    ("federal funds rate", "Ставка ФРС"),
    ("fomc statement", "Заявление FOMC"),
    ("fomc minutes", "Протокол FOMC"),
    ("fomc press conference", "Пресс-конференция FOMC"),
    ("core inflation rate", "Базовый уровень инфляции"),
    ("inflation rate yoy prel", "Предварительный годовой уровень инфляции"),
    ("inflation rate yoy", "Годовой уровень инфляции"),
    ("inflation rate", "Уровень инфляции"),
    ("cpi", "Индекс потребительских цен (CPI)"),
    ("consumer price index", "Индекс потребительских цен (CPI)"),
    ("core ppi", "Базовый PPI"),
    ("ppi", "Индекс цен производителей (PPI)"),
    ("gdp", "ВВП"),
    ("core retail sales", "Базовые розничные продажи"),
    ("retail sales", "Розничные продажи"),
    ("ism manufacturing", "ISM обрабатывающая промышленность"),
    ("ism services", "ISM сфера услуг"),
    ("pmi", "PMI"),
    ("trade balance", "Торговый баланс"),
    ("building permits", "Разрешения на строительство"),
    ("housing starts", "Закладки домов"),
    ("existing home sales", "Продажи жилья на вторичном рынке"),
    ("new home sales", "Продажи нового жилья"),
    ("consumer confidence", "Потребительская уверенность"),
    ("consumer sentiment", "Потребительские настроения"),
    ("durable goods", "Заказы на товары длительного пользования"),
    ("industrial production", "Промышленное производство"),
    ("crude oil inventories", "Запасы нефти"),
    ("jolt", "Открытые вакансии JOLTS"),
    ("michigan", "Индекс Мичигана"),
)


def _translate_pmi_title(raw: str) -> str:
    """Preserve scope and sub-index of Forex Factory PMI titles in Russian.

    A generic or ambiguous release keeps the vendor title verbatim; a missing
    country/index is never inferred from an event's currency.
    """
    low = raw.lower()
    if "pmi" not in low:
        return raw
    scopes = (
        ("french", "Франция"), ("france", "Франция"),
        ("german", "Германия"), ("germany", "Германия"),
        ("eurozone", "Еврозона"), ("euro area", "Еврозона"),
        ("euro-zone", "Еврозона"), ("european", "Европа"),
        ("uk ", "Великобритания"), ("british", "Великобритания"),
        ("united kingdom", "Великобритания"),
        ("us ", "США"), ("u.s.", "США"),
        ("canadian", "Канада"), ("japanese", "Япония"),
        ("australian", "Австралия"), ("new zealand", "Новая Зеландия"),
        ("swiss", "Швейцария"),
    )
    scope = next((ru for token, ru in scopes if token in low), "")
    if "manufacturing" in low or "mfg" in low:
        sector = "производства"
    elif "services" in low or "service " in low:
        sector = "сферы услуг"
    elif "composite" in low:
        sector = "составной"
    else:
        sector = ""
    early = "предварительный " if "flash" in low else ("окончательный " if "final" in low else "")
    if scope and sector:
        return f"{scope} · {early}PMI {sector}".strip()
    # No transformation can capture all nuances of an unfamiliar vendor title.
    return f"PMI · оригинал: {raw}"


def pmi_calendar_diagnostic(events: list[NewsEvent]) -> str:
    """Read-only completeness hint; never asserts that a missing release exists."""
    eur_pmi = [e for e in events if e.currency == "EUR" and "pmi" in (e.title or "").lower()]
    if not eur_pmi:
        return ""
    names = [(e.title or "").lower() for e in eur_pmi]
    france = any("french" in x or "france" in x for x in names)
    germany = any("german" in x or "germany" in x for x in names)
    if not (france and germany):
        return ""
    has_eurozone = any("eurozone" in x or "euro area" in x or "euro-zone" in x for x in names)
    # Forex Factory sometimes leaves the Eurozone flash PMI country implicit.
    has_unscoped = any(not any(k in x for k in ("french", "france", "german", "germany",
                    "italian", "italy", "spanish", "spain", "eurozone", "euro area", "euro-zone"))
                       for x in names)
    if has_eurozone or has_unscoped:
        return ""
    return ("⚠️ Проверка полноты календаря: в полученном списке PMI Франции и Германии "
            "есть, отдельный PMI еврозоны не найден. Это НЕ доказательство отсутствия релиза; "
            "проверь источник Forex Factory.")


def translate_title(title: str) -> str:
    raw = (title or "").strip()
    if not raw:
        return raw
    low = raw.lower()
    if "pmi" in low:
        return _translate_pmi_title(raw)
    for en, ru in TITLE_RU:
        if en in low:
            return ru
    return raw


@dataclass
class NewsEvent:
    event_id: str
    title: str
    currency: str
    impact: str  # HIGH / MEDIUM / LOW
    dt_utc: datetime
    previous: str
    forecast: str
    actual: str
    economic_effect: str  # higher_is_positive / higher_is_negative / context_dependent

    @property
    def local(self) -> datetime:
        return self.dt_utc.astimezone(LOCAL_TZ)

    @property
    def local_hm(self) -> str:
        return self.local.strftime("%H:%M")


CPI_MARKERS = ("cpi", "consumer price index")
CORE_CPI_MARKERS = ("core cpi", "core consumer price")

def is_pce_event(event: NewsEvent) -> bool:
    title = (event.title or "").lower()
    return (getattr(cfg, "STAGE27C_NEWS_EVENT_CLASSIFICATION", True)
            and any(k in title for k in ("pce", "personal consumption expenditures")))


def is_cpi_event(event: NewsEvent) -> bool:
    title = (event.title or "").lower()
    return any(marker in title for marker in CPI_MARKERS) or is_pce_event(event)

def is_core_cpi_event(event: NewsEvent) -> bool:
    title = (event.title or "").lower()
    return (any(marker in title for marker in CORE_CPI_MARKERS)
            or (getattr(cfg, "STAGE27C_NEWS_EVENT_CLASSIFICATION", True) and "core pce" in title))

def cpi_surprise(event: NewsEvent) -> Optional[dict]:
    """Оценивает CPI в процентных пунктах, а не относительным % от прогноза.

    Для CPI разница 3.2% против 3.1% (=0.1 п.п.) уже значима, хотя это лишь
    3.2% относительного отклонения и старый общий фильтр ошибочно её игнорировал.
    """
    if not is_cpi_event(event) or not has_actual(event):
        return None
    actual, forecast, previous = _num(event.actual), _num(event.forecast), _num(event.previous)
    if actual is None or forecast is None:
        return None
    diff = actual - forecast
    threshold = float(getattr(cfg, "CPI_MIN_SURPRISE_PP", 0.05))
    if abs(diff) + 1e-12 < threshold:
        verdict = "neutral"
    else:
        verdict = "positive" if diff > 0 else "negative"
    return {
        "verdict": verdict, "diff_pp": diff, "actual": actual, "forecast": forecast,
        "previous": previous, "core": is_core_cpi_event(event),
    }

def cpi_release_consensus(events: list[NewsEvent], currency: str, anchor: NewsEvent | None = None) -> dict:
    """Сводит одновременные headline/core CPI. Смешанный релиз не превращаем в направление."""
    if anchor is not None:
        center = anchor.dt_utc
    else:
        center = datetime.now(timezone.utc)
    cluster = [e for e in events if e.currency == currency and is_cpi_event(e)
               and abs((e.dt_utc-center).total_seconds()) <= 5*60 and has_actual(e)]
    prints = [cpi_surprise(e) for e in cluster]
    prints = [x for x in prints if x]
    directional = {x["verdict"] for x in prints if x["verdict"] in ("positive", "negative")}
    if len(directional) > 1:
        verdict = "mixed"
    elif directional:
        verdict = next(iter(directional))
    else:
        verdict = "neutral"
    return {"verdict": verdict, "prints": prints, "events": cluster}

def cpi_pair_guard(symbol: str, events: list[NewsEvent], now_utc: datetime | None = None) -> str:
    """Строгий CPI-слой для всех торговых карточек пары; факты не скрывает, но запрещает ранний вход."""
    now_utc = now_utc or datetime.now(timezone.utc)
    try:
        currencies = set(symbol.split("/"))
    except Exception:
        return ""
    before = int(getattr(cfg, "CPI_BLOCK_BEFORE_MINUTES", 60))
    after = int(getattr(cfg, "CPI_BLOCK_AFTER_MINUTES", 30))
    relevant = []
    for event in events or []:
        if event.currency not in currencies or not is_cpi_event(event) or event.impact != "HIGH":
            continue
        delta = int((event.dt_utc-now_utc).total_seconds()/60)
        if -after <= delta <= before:
            relevant.append((abs(delta), delta, event))
    if not relevant:
        return ""
    _, delta, event = min(relevant, key=lambda x: x[0])
    title = translate_title(event.title)
    family = "PCE" if is_pce_event(event) else "CPI"
    if now_utc < event.dt_utc:
        return f"⛔ {family}-ФИЛЬТР: вход запрещён до публикации {event.currency} {title} (через {delta} мин) и подтверждения реакции цены."
    consensus = cpi_release_consensus(events, event.currency, event)
    state = consensus.get("verdict")
    label = {"positive":"инфляция выше прогноза — реакция зависит от ожиданий ставок",
             "negative":"инфляция ниже прогноза — реакция зависит от ожиданий ставок",
             "mixed":"смешанный headline/core CPI", "neutral":"без значимого числового сюрприза"}.get(state, "неопределённый релиз")
    if is_pce_event(event):
        label = label.replace("CPI", "PCE")
    return f"⛔ {family}-ФИЛЬТР: {event.currency} · {label}. После релиза прошло {abs(delta)} мин; новый вход только после пост-{family} стабилизации и подтверждения цены."


def _cache_path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "news_calendar_cache.json"


def _event_to_dict(event: NewsEvent) -> dict:
    return {
        "event_id": event.event_id,
        "title": event.title,
        "currency": event.currency,
        "impact": event.impact,
        "dt_utc": event.dt_utc.astimezone(timezone.utc).isoformat(),
        "previous": event.previous,
        "forecast": event.forecast,
        "actual": event.actual,
        "economic_effect": event.economic_effect,
    }


def _save_cache(events: list[NewsEvent]) -> None:
    if not events:
        return
    dest = _cache_path()
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "saved_ts": time.time(),
            "events": [_event_to_dict(event) for event in events],
        }, ensure_ascii=False, indent=2))
        tmp.replace(dest)
    except OSError:
        log.exception("Не удалось сохранить резервный календарь")


def _load_cache() -> list[NewsEvent]:
    try:
        data = json.loads(_cache_path().read_text())
        age_hours = (time.time() - float(data.get("saved_ts") or 0)) / 3600
        max_age = float(getattr(cfg, "NEWS_CACHE_MAX_AGE_HOURS", 168))
        if age_hours < 0 or age_hours > max_age:
            return []
        events = []
        for raw in data.get("events") or []:
            dt = _parse_dt(raw.get("dt_utc"))
            if not dt:
                continue
            events.append(NewsEvent(
                event_id=str(raw.get("event_id") or event_id_of(raw.get("title", ""), raw.get("currency", ""), dt)),
                title=str(raw.get("title") or ""),
                currency=str(raw.get("currency") or ""),
                impact=str(raw.get("impact") or "LOW"),
                dt_utc=dt,
                previous=str(raw.get("previous") or "—"),
                forecast=str(raw.get("forecast") or "—"),
                actual=str(raw.get("actual") or "—"),
                economic_effect=str(raw.get("economic_effect") or classify_effect(raw.get("title", ""))),
            ))
        if events and getattr(cfg, "STAGE32_CALENDAR_FAIL_CLOSED", True) and _cache_is_previous_week(events):
            log.warning("NEWS_CACHE_PREVIOUS_WEEK: резервный календарь не содержит событий текущей недели")
            return []
        return events
    except (FileNotFoundError, ValueError, TypeError, OSError):
        return []


def _cache_is_previous_week(events: list[NewsEvent], now: Optional[datetime] = None) -> bool:
    """Stage32 B1: a weekly feed cached last week has no events of this week.

    Up to 168 h old cache passed the age check on Monday although it only held
    the previous week's releases, so the bot silently saw «no news».
    """
    from datetime import timedelta
    now = now or datetime.now(timezone.utc)
    week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    latest = max(e.dt_utc for e in events)
    return latest < week_start - timedelta(days=1)


def calendar_status() -> str:
    return _CALENDAR_STATUS


def event_id_of(title: str, currency: str, dt_utc: datetime) -> str:
    raw = f"{dt_utc.strftime('%Y-%m-%dT%H:%M')}|{currency}|{title.strip().lower()}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def map_currency(raw: str) -> str:
    key = (raw or "").strip().upper()
    return COUNTRY_TO_CCY.get(key, key if key in cfg.CURRENCIES else "")


def map_impact(raw: str) -> str:
    t = (raw or "").strip().lower()
    if t in ("high", "3", "red", "holiday"):
        if t == "holiday":
            return "LOW"
        return "HIGH"
    if t in ("medium", "2", "orange"):
        return "MEDIUM"
    return "LOW"


def classify_effect(title: str) -> str:
    t = (title or "").lower()
    if getattr(cfg, "STAGE28_NEWS_RATE_CLASSIFICATION", True):
        if any(word in t for word in ("funds rate", "policy rate", "overnight rate",
                                      "deposit facility rate", "durable goods", "ifo", "business climate")):
            return "higher_is_positive"
    if getattr(cfg, "STAGE27C_NEWS_EVENT_CLASSIFICATION", True):
        if "claimant count" in t:
            return "higher_is_negative"
        if any(x in t for x in ("jolts", "job openings", "pce", "personal consumption expenditures")):
            return "higher_is_positive"
    if any(k in t for k in CONTEXT_DEPENDENT) and not any(k in t for k in HIGHER_POSITIVE + HIGHER_NEGATIVE):
        return "context_dependent"
    if any(k in t for k in HIGHER_NEGATIVE):
        return "higher_is_negative"
    if any(k in t for k in HIGHER_POSITIVE):
        return "higher_is_positive"
    return "context_dependent"


def is_speech_event(event: NewsEvent) -> bool:
    title = (event.title or "").lower()
    return any(marker in title for marker in SPEECH_MARKERS)


def is_briefing_low_watch(event: NewsEvent) -> bool:
    """LOW-события, которые полезно видеть в брифинге без торговой блокировки."""
    title = (event.title or "").lower()
    return event.impact == "LOW" and any(marker in title for marker in BRIEFING_LOW_WATCH_MARKERS)


def is_briefing_context_event(event: NewsEvent) -> bool:
    """MEDIUM институциональные события, которые нельзя терять между брифингами."""
    if (event.impact or "").upper() != "MEDIUM":
        return False
    title = (event.title or "").lower()
    return any(marker in title for marker in BRIEFING_CONTEXT_MARKERS)


def is_briefing_macro_watch(event: NewsEvent) -> bool:
    """Значимый числовой MEDIUM-релиз, который нельзя терять из pre-news."""
    if (event.impact or "").upper() != "MEDIUM":
        return False
    title = (event.title or "").lower()
    return any(marker in title for marker in BRIEFING_MACRO_WATCH_MARKERS)


def needs_advance_warning(event: NewsEvent) -> bool:
    """События, для которых нужен отдельный ~60-минутный анонс."""
    return (
        (event.impact or "").upper() == "HIGH"
        or is_briefing_context_event(event)
        or is_briefing_macro_watch(event)
    )


def _parse_dt(value) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _num(text: str) -> Optional[float]:
    if text is None:
        return None
    s = str(text).strip().replace("−", "-").replace("–", "-")
    # K/M/B are actual units, not decorative letters. Do not silently turn
    # 1.2M and 950K into 1.2 and 950 and invert the surprise sign.
    m = re.fullmatch(r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([KkMmBb]?)\s*(%?)", s)
    if not m:
        return None
    try:
        result = float(m.group(1).replace(",", "")) * {"": 1.0, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()]
        return result if math.isfinite(result) else None
    except (ValueError, OverflowError):
        return None


def pairs_touched(currency: str) -> list[str]:
    c = (currency or "").upper()
    out = []
    for p in cfg.PAIRS:
        base, quote = p.split("/")
        if c in (base, quote):
            out.append(p)
    return out


def _calendar_value(value) -> str:
    """Keep a real numeric zero distinct from a missing calendar field."""
    return "—" if value is None or str(value).strip() == "" else str(value)


def _parse_ff_rows(data) -> list[NewsEvent]:
    events: list[NewsEvent] = []
    if not isinstance(data, list):
        return events
    for row in data:
        if not isinstance(row, dict):
            continue
        ccy = map_currency(row.get("country") or row.get("currency") or "")
        if ccy not in cfg.CURRENCIES:
            continue
        dt = _parse_dt(row.get("date") or row.get("datetime"))
        if not dt:
            continue
        title = str(row.get("title") or row.get("event") or "").strip()
        if not title:
            continue
        events.append(
            NewsEvent(
                event_id=event_id_of(title, ccy, dt),
                title=title,
                currency=ccy,
                impact=map_impact(row.get("impact")),
                dt_utc=dt,
                previous=_calendar_value(row.get("previous")),
                forecast=_calendar_value(row.get("forecast")),
                actual=_calendar_value(row.get("actual")),
                economic_effect=classify_effect(title),
            )
        )
    return events


def _dedupe_events(events: list[NewsEvent]) -> list[NewsEvent]:
    seen: set[str] = set()
    out: list[NewsEvent] = []
    for event in events:
        if event.event_id in seen:
            continue
        seen.add(event.event_id)
        out.append(event)
    out.sort(key=lambda item: item.dt_utc)
    return out


def _get_ff_json(url: str):
    r = requests.get(url, timeout=25, headers=_FF_HEADERS)
    if r.status_code == 429:
        raise RuntimeError("календарь Forex Factory ограничил частоту запросов (429)")
    r.raise_for_status()
    ctype = (r.headers.get("content-type") or "").lower()
    body = r.text.lstrip()
    if "html" in ctype or body.startswith("<!"):
        raise RuntimeError("календарь вернул HTML вместо JSON")
    data = r.json()
    if not isinstance(data, list):
        raise RuntimeError("календарь вернул неожиданный формат")
    return data


def fetch_ff() -> list[NewsEvent]:
    # Один URL за цикл: Forex Factory режет чаще двух выгрузок за 5 минут с IP.
    return _dedupe_events(_parse_ff_rows(_get_ff_json(FF_URL)))


def load_events() -> list[NewsEvent]:
    global _CALENDAR_STATUS, _MEM_EVENTS, _MEM_TS, _MEM_STATUS
    min_min = max(5.0, float(getattr(cfg, "NEWS_FETCH_MIN_MINUTES", 45)))
    if _MEM_EVENTS and (time.time() - _MEM_TS) < min_min * 60:
        _CALENDAR_STATUS = _MEM_STATUS
        return list(_MEM_EVENTS)
    # Stage43 A2: a recent failure is remembered for a few minutes; the status
    # stays "unavailable", so Master keeps failing closed during the pause.
    retry_min = float(getattr(cfg, "NEWS_FAIL_RETRY_MINUTES", 3))
    if (getattr(cfg, "STAGE43_NEWS_FAIL_BACKOFF", True) and not _MEM_EVENTS
            and _MEM_STATUS == "unavailable" and _MEM_TS
            and (time.time() - _MEM_TS) < retry_min * 60):
        _CALENDAR_STATUS = "unavailable"
        return []
    try:
        events = fetch_ff()
        if events:
            # OBSERVE_ONLY: write genuine live-fetch snapshots BEFORE caching.
            # Cached/backfilled calendars must never be mistaken for a prior
            # consensus forecast. Journal failure cannot stop news monitoring.
            if bool(getattr(cfg, "MACRO_EVENT_JOURNAL_ENABLED", True)):
                try:
                    import macro_event_journal
                    macro_event_journal.observe(events)
                except Exception:
                    log.exception("MACRO_EVENT_JOURNAL_UNAVAILABLE")
            _save_cache(events)
            _MEM_EVENTS = list(events)
            _MEM_TS = time.time()
            _MEM_STATUS = "live"
            _CALENDAR_STATUS = "live"
            return events
        raise RuntimeError("источник вернул пустой календарь")
    except Exception as e:
        log.warning("Forex Factory календарь: %s", e)
        # Stage43 A1: the in-memory fallback gets the SAME previous-week check
        # as the disk cache. Before, a process alive over the weekend served
        # last week's events as status "cache" on Monday (fail-open).
        memory = list(_MEM_EVENTS)
        if (memory and getattr(cfg, "STAGE43_MEMORY_CACHE_WEEK_CHECK", True)
                and getattr(cfg, "STAGE32_CALENDAR_FAIL_CLOSED", True)
                and _cache_is_previous_week(memory)):
            log.warning("NEWS_MEMORY_PREVIOUS_WEEK: события в памяти относятся к прошлой неделе")
            memory = []
        cached = _load_cache() or memory
        if cached:
            _MEM_EVENTS = list(cached)
            _MEM_TS = time.time()
            _MEM_STATUS = "cache"
            _CALENDAR_STATUS = "cache"
            log.info("Использован сохранённый экономический календарь: %s событий", len(cached))
            return cached
        _CALENDAR_STATUS = "unavailable"
        _MEM_STATUS = "unavailable"
        # Stage43 A2: back off after a failed fetch. Without a timestamp every
        # load_events() call in the same scan hit Forex Factory again (6 calls
        # = 6 requests), while FF throttles more than 2 requests per 5 minutes.
        _MEM_EVENTS = []
        _MEM_TS = time.time()
        return []


def high_events(events: list[NewsEvent]) -> list[NewsEvent]:
    return [e for e in events if e.impact == "HIGH"]


def events_in_window(events: list[NewsEvent], start: datetime, end: datetime) -> list[NewsEvent]:
    out = []
    for e in events:
        if start <= e.dt_utc < end:
            out.append(e)
    out.sort(key=lambda x: x.dt_utc)
    return out


def minutes_left(event: NewsEvent, now: Optional[datetime] = None) -> int:
    now = now or datetime.now(timezone.utc)
    return int((event.dt_utc - now).total_seconds() // 60)


def has_actual(event: NewsEvent) -> bool:
    a = (event.actual or "").strip()
    return a not in ("", "-", "—", "n/a", "NA", "None")


def has_released_actual(event: NewsEvent, now_utc: datetime | None = None) -> bool:
    """Не принимать наперёд появившийся Actual за состоявшийся релиз."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None or event.dt_utc.tzinfo is None:
        return False
    return now.astimezone(timezone.utc) >= event.dt_utc.astimezone(timezone.utc) and has_actual(event)


_UNIT_SUFFIX = re.compile(r"[KkMmBb%]\s*$")


def _index_surprise_points(event: NewsEvent) -> Optional[float]:
    """Stage83 (C82-1): point threshold for survey/diffusion indices, else None.

    Only plain index levels qualify: a value with K/M/B or % is a quantity or a
    rate (e.g. «Consumer Confidence» never prints with units, «PMI» neither).
    """
    if not getattr(cfg, "STAGE83_NEWS_INDEX_SURPRISE_POINTS", True):
        return None
    if any(_UNIT_SUFFIX.search(str(v or "").strip()) for v in (event.actual, event.forecast)):
        return None
    title = (event.title or "").lower()
    try:
        table = cfg.NEWS_INDEX_SURPRISE_POINTS
    except AttributeError:
        return None
    for marker, points in table:
        if marker in title:
            try:
                value = float(points)
            except (TypeError, ValueError):
                return None
            return value if math.isfinite(value) and value > 0 else None
    return None


def interpret_print(event: NewsEvent) -> Optional[str]:
    """
    Возвращает 'positive' / 'negative' / None.
    None = нет цифр, смысл неопределён или отклонение мелкое.
    """
    if is_cpi_event(event):
        surprise = cpi_surprise(event)
        if not surprise or surprise["verdict"] == "neutral":
            return None
        return surprise["verdict"]
    if event.economic_effect == "context_dependent":
        return None
    act = _num(event.actual)
    fc = _num(event.forecast)
    if act is None or fc is None:
        return None
    diff = act - fc
    # A zero forecast is common for jobs / growth. Keep its SIGN: taking
    # abs(actual) here reversed negative surprises to positive ones.
    rel = abs(diff) if fc == 0 else abs(diff / fc)
    # Stage56: a print in % is measured in percentage points, as CPI already
    # is. A relative 4% made unemployment 4.1% vs 4.0% (0.1 п.п.) «no surprise»
    # but 0.21% vs 0.20% a surprise. Rollback: STAGE56_NEWS_PCT_SURPRISE_PP.
    percent = ("%" in str(event.actual or "") and "%" in str(event.forecast or ""))
    index_points = None if percent else _index_surprise_points(event)
    if index_points is not None:
        # Stage83 (C82-1): a diffusion / survey index is read in index points.
        # Relative 4% needed ~2 points for a PMI near 50 (a 1.1-point ISM miss
        # was «no surprise») but only 0.004 points for a forecast of 0.1.
        if abs(diff) + 1e-12 < index_points:
            return None
    elif percent and getattr(cfg, "STAGE56_NEWS_PCT_SURPRISE_PP", True):
        threshold = float(getattr(cfg, "NEWS_PCT_MIN_SURPRISE_PP", 0.05))
        if abs(diff) + 1e-12 < threshold:
            return None
    # Слишком маленькое отклонение не комментируем направленно.
    elif abs(diff) < 1e-9 or rel < 0.04:
        return None
    better = diff > 0
    if event.economic_effect == "higher_is_negative":
        better = not better
    return "positive" if better else "negative"


def scenario_before(event: NewsEvent, ccy_score: float | None,
                    rank_position: int | None = None, rank_total: int = 8) -> str:
    if is_speech_event(event):
        return (
            f"Для выступления нет числового Actual. Жёсткий тон комментариев может усилить {event.currency}; "
            f"мягкий тон — ослабить. До подтверждённой реакции цены направление не утверждаем."
        )
    if event.economic_effect == "context_dependent":
        return (
            f"У события нет однозначного числового сценария. Возможна повышенная волатильность {event.currency}; "
            f"направление определяем только после подтверждённой реакции цены."
        )
    # The same CPI/interest-rate surprise can strengthen or weaken a currency
    # depending on repricing and positioning. Never promise a causal direction.
    title = (event.title or "").lower()
    existing_rate = any(x in title for x in ("interest rate", "cash rate", "bank rate", "federal funds rate"))
    new_rate = (getattr(cfg, 'STAGE28_NEWS_RATE_CLASSIFICATION', True)
                and any(x in title for x in ("funds rate", "policy rate", "overnight rate", "deposit facility rate", "refinancing rate")))
    if is_cpi_event(event) or existing_rate or new_rate:
        return (f"Сравниваем факт и прогноз по {event.currency}, но направление не выводим автоматически. "
                "Оцениваем ожидания ставок, другие показатели релиза и реакцию цены после закрытой H1.")
    # None = no verified strength: never claim a rank position.
    # Stage 27C: the verified basket rank, not an arbitrary absolute score,
    # determines the word «сильная/слабая». Old callers without rank keep the
    # previous two-argument API for backwards compatibility.
    if getattr(cfg, "STAGE27C_STRENGTH_RANK_WORDING", True) and ccy_score is not None and rank_position is not None:
        valid = rank_total == 8 and 1 <= rank_position <= rank_total
        current = (
            f"{event.currency} сейчас сильная ({rank_position}/{rank_total}). " if valid and rank_position <= 2 else
            f"{event.currency} сейчас слабая ({rank_position}/{rank_total}). " if valid and rank_position >= 7 else
            f"{event.currency} в середине рейтинга ({rank_position}/{rank_total}). " if valid else
            "Место валюты в рейтинге не подтверждено. "
        )
    else:
        weak = ccy_score is not None and ccy_score <= -0.03
        strong = ccy_score is not None and ccy_score >= 0.03
        current = (
            "Сила валюты сейчас не подтверждена. " if ccy_score is None else
            f"{event.currency} сейчас слабая. " if weak else
            f"{event.currency} сейчас сильная. " if strong else
            f"{event.currency} в середине рейтинга. "
        )
    if event.economic_effect == "higher_is_negative":
        scenario = (
            f"Факт выше прогноза — отрицательно для {event.currency}; "
            f"факт ниже прогноза — положительно для {event.currency}."
        )
    else:
        scenario = (
            f"Факт выше прогноза — положительно для {event.currency}; "
            f"факт ниже прогноза — отрицательно для {event.currency}."
        )
    return current + scenario + " Направление подтверждаем только после публикации и реакции цены."


def pair_pressure(currency: str, usd_positive: bool) -> list[str]:
    """Давление на пары, если валюта усиливается (usd_positive=True) или ослабевает."""
    lines = []
    for pair in pairs_touched(currency):
        base, quote = pair.split("/")
        if usd_positive:
            if base == currency:
                lines.append(f"{pair} ↑")
            elif quote == currency:
                lines.append(f"{pair} ↓")
        else:
            if base == currency:
                lines.append(f"{pair} ↓")
            elif quote == currency:
                lines.append(f"{pair} ↑")
    return lines
