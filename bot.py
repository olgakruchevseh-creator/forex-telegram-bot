#!/usr/bin/env python3
"""Личный FX-бот. Мультитаймфрейм W1→D1→H4→H1→M15→M5."""
from __future__ import annotations

import json
import math
import hashlib
import asyncio
import gc
import memory_runtime
import memory_scan_stage8
import logging
import os
import sys
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from telegram import Update, InputMediaPhoto
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

import config as cfg
import market_hours
from analysis import (
    Candle,
    SeriesByTF,
    PairStack,
    bias_word,
    build_stack,
    closed_candles,
    currency_strength,
    decide_signal,
    market_coverage,
    rank_currencies,
)
import briefing
import briefing_delivery
import card_caption
import live_briefing
import multi_tf_currency_strength
import news as newsmod
import levels
import briefing_level_watch
import zigzag_scanner
import disbalance
import imbalance
import bpr
import quasimodo_engine
import killer_engine
import module_funnel
import accumulation_distribution
import consolidation_zone
import amd_power_of_three
import weekly_rhythm_context
import crt_candle_range
import h4_open_sweep
import rejection_block_d1
import h4_open_drive
import h4_open_report
import ict_entry_models
import entry_modules
import ohlc_movement
import liquidity_sweep
import poc_profile
import order_block
import breaker_block
import smart_money_62_26
import silver_bullet_ict
import daily_high_low
import chain_entries
import retest_confirmation
import fibonacci_grid
import fib_smc
import ats_reversal_point
import market_schedule
import master_direction
import edge_estimator
import signal_navigator
import signal_journal
import decision_journal
import notification_guard
import module_weights
import replay_calibration
import robustness_audit
import daily_calibration_report
import signal_context
import signal_contract
import signal_release_guard
import session_projection_reports
from telegram_locale import localize_telegram
from telegram_presentation import format_trade_card
try:
    import patterns
except ImportError:
    patterns = None

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
# httpx logs full request URLs at INFO level; Telegram embeds the bot token in
# that URL. Keep transport chatter out of production logs so secrets are not
# copied into Railway Log Explorer.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
log = logging.getLogger("fxbot")

DEFAULT_STATE_FILE = Path(__file__).parent / "state.json"
STATE_FILE = DEFAULT_STATE_FILE


def state_file() -> Path:
    raw = os.getenv("STATE_DIR", "").strip()
    if raw:
        return Path(raw) / "state.json"
    return STATE_FILE
TD_URL = "https://api.twelvedata.com/time_series"

# cache[(symbol, tf_key)] = {"ts": float, "candles": list[Candle]}
CACHE: dict[tuple[str, str], dict] = {}


class MarketBasket(dict):
    """Normal market mapping with per-fetch transport provenance for OHLC OBSERVE_ONLY.

    This is a trace of the source used during *this* fetch, not independent
    vendor verification or proof that historical values were known in real time.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.source_by_series: dict[tuple[str, str], str] = {}
        # Timestamp when the original provider request *started*. The TTL cache
        # can outlive a candle's closing boundary; this lets the historical
        # journal reject a pre-close snapshot without changing live signals.
        self.request_started_by_series: dict[tuple[str, str], float] = {}
        # Raw vendor series for (pair, tf) whose live view dropped flat
        # weekend placeholders; the OHLC archive keeps storing the raw rows.
        self.raw_by_series: dict[tuple[str, str], list] = {}
        self.dropped_flat_weekend: dict[tuple[str, str], int] = {}
        self.dropped_weekend: dict[tuple[str, str], int] = {}


def _closed_market_hour(dt_str) -> bool:
    """Friday from 21:00 UTC to Sunday 22:00 UTC (covers both NY DST regimes).

    Used ONLY together with O=H=L=C: a flat bar at the weekly edge is a
    closed-market placeholder; a moving bar there is always kept.
    """
    try:
        opened = datetime.fromisoformat(str(dt_str).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    opened = opened.replace(tzinfo=timezone.utc) if opened.tzinfo is None else opened.astimezone(timezone.utc)
    wd, hour = opened.weekday(), opened.hour
    return (wd == 4 and hour >= 21) or wd == 5 or (wd == 6 and hour < 22)


def drop_flat_weekend_bars(candles: list) -> list:
    """Remove O=H=L=C bars that open in closed-market hours; keep everything else."""
    out = []
    for bar in candles or []:
        if (_closed_market_hour(bar.dt)
                and max(bar.open, bar.high, bar.low, bar.close) - min(bar.open, bar.high, bar.low, bar.close) <= 0):
            continue
        out.append(bar)
    return out
SENT_H1: set[str] = set()
LOCAL_TZ = ZoneInfo("Europe/Amsterdam")
# Serialize complete session briefing deliveries within each chat.
# Market scans and trade alerts do NOT acquire this lock.
_BRIEFING_SEND_LOCKS: dict[int, asyncio.Lock] = {}


def env(name: str) -> str:
    v = os.getenv(name, "").strip()
    if not v:
        raise SystemExit(f"Не задано {name}. Заполни .env")
    return v


def load_state() -> dict:
    dest = state_file()
    src = DEFAULT_STATE_FILE
    if not dest.exists() and src.exists() and src != dest:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(src.read_text())
        except Exception:
            log.exception("Не удалось перенести state.json")
    state = None
    if dest.exists():
        try:
            loaded = json.loads(dest.read_text())
            state = loaded if isinstance(loaded, dict) else None
        except Exception:
            log.exception("Повреждён state.json")
    if state is None:
        state = {
            "chat_id": None,
            "last_signals": {},
            "last_rank": [],
            "last_strength_ts": 0,
        }
    # Railway restart/redeploy must not leave a healthy process permanently
    # silent just because state.json was lost or an older state did not contain
    # chat_id.  TELEGRAM_CHAT_ID is an emergency durable fallback.
    fallback = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if fallback and getattr(cfg, "STAGE27A_OWNER_CHAT_GUARD", True):
        state["chat_id"] = fallback  # explicit owner always wins over old mutable state
    elif not state.get("chat_id") and fallback:
        state["chat_id"] = fallback
    return state


def save_state(state: dict) -> None:
    briefing.persist_state(state)


def _parse_values(values: list) -> list[Candle]:
    candles = []
    invalid = 0
    for v in values or []:
        try:
            o, h, l, c = (float(v[k]) for k in ("open", "high", "low", "close"))
            if (not all(math.isfinite(x) and x > 0 for x in (o, h, l, c))
                    or h < max(o, l, c) or l > min(o, h, c)):
                invalid += 1
                continue
            volume = v.get("volume")
            volume = float(volume) if volume not in (None, "", "null") else None
            if volume is not None and (not math.isfinite(volume) or volume < 0):
                volume = None  # Volume is optional; OHLC validity is mandatory.
            candles.append(Candle(dt=str(v["datetime"]), open=o, high=h, low=l, close=c, volume=volume))
        except (KeyError, TypeError, ValueError, OverflowError):
            invalid += 1
    if invalid:
        # Reject whole damaged series: removing an internal bar would hide a
        # missing H1 close and distort ATR / indicators / historical replay.
        log.warning("MARKET_DATA_INVALID removed=%s of=%s; series rejected", invalid, len(values or []))
        return []
    candles.sort(key=lambda x: x.dt)
    if len({b.dt for b in candles}) != len(candles):
        log.warning("MARKET_DATA_INVALID duplicate candle timestamps; series rejected")
        return []
    return candles


def _request_series(symbols: str, tf: dict, api_key: str) -> dict:
    r = requests.get(
        TD_URL,
        params={
            "symbol": symbols,
            "interval": tf["api"],
            "outputsize": tf["candles"],
            "apikey": api_key,
            "timezone": "UTC",
        },
        timeout=60,
    )
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict) and data.get("status") == "error":
        raise RuntimeError(str(data.get("message") or data))
    return data


def _extract_pairs(data: dict) -> dict[str, list[Candle]]:
    out: dict[str, list[Candle]] = {}
    if not isinstance(data, dict):
        return out
    if "values" in data and isinstance(data.get("values"), list):
        # одиночный ответ без имени пары
        return out
    for symbol in cfg.PAIRS:
        block = data.get(symbol)
        if isinstance(block, dict) and block.get("status") == "error":
            log.warning("%s: %s", symbol, block.get("message"))
            continue
        values = block.get("values") if isinstance(block, dict) else None
        if values:
            out[symbol] = _parse_values(values)
    return out


def fetch_tf_batch(tf: dict, api_key: str) -> dict[str, list[Candle]]:
    """Сначала пакет из 7 пар, затем точечно добрать недостающие символы.

    Twelve Data иногда возвращает валидный multi-symbol JSON только для части
    корзины. Раньше любой непустой ``out`` считался успехом, из-за чего одна
    пропавшая пара затем блокировала весь scan_job через MARKET_INCOMPLETE.
    """
    out: dict[str, list[Candle]] = {}
    try:
        data = _request_series(",".join(cfg.PAIRS), tf, api_key)
        out = _extract_pairs(data)
        missing = [symbol for symbol in cfg.PAIRS if not out.get(symbol)]
        if not missing:
            return out
        if out:
            log.warning(
                "PARTIAL_BATCH tf=%s present=%s/%s missing=%s",
                tf["key"], len(out), len(cfg.PAIRS), ",".join(missing),
            )
    except Exception as e:
        log.warning("Пакет %s не вышел: %s", tf["key"], e)

    if not getattr(cfg, "MARKET_RETRY_MISSING_SYMBOLS", True):
        return out
    missing = [symbol for symbol in cfg.PAIRS if not out.get(symbol)]
    for symbol in missing:
        try:
            data = _request_series(symbol, tf, api_key)
            if isinstance(data, dict) and isinstance(data.get("values"), list):
                out[symbol] = _parse_values(data["values"])
            else:
                part = _extract_pairs(data)
                if symbol in part:
                    out[symbol] = part[symbol]
        except Exception as e:
            log.warning("%s %s: %s", symbol, tf["key"], e)
        time.sleep(cfg.REQUEST_PAUSE_SEC)
    return out


def _cache_fallback(s: str, tf: dict, now: float) -> list[Candle]:
    """Reject stale cached quotes after API failure before market coverage."""
    hit = CACHE.get((s, tf["key"])) or {}
    candles = hit.get("candles") or []
    try:
        age = now - float(hit.get("ts"))
        max_age = float(getattr(cfg, "MARKET_CACHE_FALLBACK_MAX_AGE_MINUTES", {'M5': 20, 'M15': 45, 'H1': 90, 'H4': 300, 'D1': 2880, 'W1': 14400}).get(tf["key"], 0)) * 60
    except (TypeError, ValueError, OverflowError, AttributeError):
        return []
    if not candles or not math.isfinite(age) or not math.isfinite(max_age):
        return []
    if age < 0 or max_age <= 0 or age > max_age:
        log.warning("CACHE_EXPIRED symbol=%s tf=%s age_min=%.1f limit_min=%.1f",
                    s, tf["key"], age/60, max_age/60)
        return []
    return candles


_TF_MINUTES_FOR_CACHE = {"W1": 10080, "D1": 1440, "H4": 240, "H1": 60, "M15": 15, "M5": 5}


def _cache_outlived_bar_close(hit: dict, tf_key: str, now: float) -> bool:
    """True when the cached series holds a bar that was still FORMING at
    request time and has closed since (H4 cache 5 min, D1 15, W1 30).

    Every module reuses this cache; without a refresh they would treat that
    bar as closed with provisional High/Low/Close until the TTL expired.
    """
    candles = hit.get("candles") or []
    minutes = _TF_MINUTES_FOR_CACHE.get(tf_key)
    if not candles or not minutes:
        return False
    try:
        started = float(hit.get("request_started_at", hit.get("ts")))
        opened = datetime.fromisoformat(str(candles[-1].dt).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return False
    opened = opened.replace(tzinfo=timezone.utc) if opened.tzinfo is None else opened.astimezone(timezone.utc)
    from analysis import bar_close_utc  # Stage79 C75-6: кэш D1 обновляется в 20:00 UTC, иначе частичная D1 из кэша стала бы «закрытой»
    closes = bar_close_utc(opened, minutes).timestamp()
    return started < closes <= now


def fetch_market(api_key: str, force: bool = False) -> dict[str, dict[str, list[Candle]]]:
    """symbol -> {tf_key -> candles}. На платном плане — batch по каждому ТФ."""
    market: dict[str, dict[str, list[Candle]]] = MarketBasket({s: {} for s in cfg.PAIRS})
    now = time.time()
    for tf in cfg.TIMEFRAMES:
        stale = force or any(
            (s, tf["key"]) not in CACHE
            or now - CACHE[(s, tf["key"])]["ts"] >= tf["ttl_min"] * 60
            or not CACHE[(s, tf["key"])]["candles"]
            or _cache_outlived_bar_close(CACHE[(s, tf["key"])], tf["key"], now)
            for s in cfg.PAIRS
        )
        if not stale:
            for s in cfg.PAIRS:
                market[s][tf["key"]] = CACHE[(s, tf["key"])]["candles"]
                market.source_by_series[(s, tf["key"])] = "BOT_SCAN_IN_PROCESS_CACHE_TTL"
                hit = CACHE[(s, tf["key"])]
                market.request_started_by_series[(s, tf["key"])] = hit.get("request_started_at", hit.get("ts"))
            continue
        try:
            request_started_at = time.time()
            batch = fetch_tf_batch(tf, api_key)
            ts = time.time()
            for s in cfg.PAIRS:
                candles = batch.get(s) or []
                if candles:
                    CACHE[(s, tf["key"])] = {"ts": ts, "candles": candles,
                                              "request_started_at": request_started_at}
                    market[s][tf["key"]] = candles
                    market.source_by_series[(s, tf["key"])] = "BOT_SCAN_API_RESPONSE"
                    market.request_started_by_series[(s, tf["key"])] = request_started_at
                    continue
                # The targeted retry may still fail transiently. Preserve a
                # previously fetched series for this tick instead of dropping
                # the symbol from an otherwise usable basket. Exact freshness
                # guards inside signal modules still decide tradeability.
                cached = _cache_fallback(s, tf, time.time())
                if cached:
                    market[s][tf["key"]] = cached
                    market.source_by_series[(s, tf["key"])] = "BOT_SCAN_IN_PROCESS_CACHE_FALLBACK"
                    hit = CACHE.get((s, tf["key"])) or {}
                    market.request_started_by_series[(s, tf["key"])] = hit.get("request_started_at", hit.get("ts"))
                    log.warning("CACHE_FALLBACK symbol=%s tf=%s", s, tf["key"])
            time.sleep(cfg.REQUEST_PAUSE_SEC)
        except Exception as e:
            log.warning("Пакет %s: %s", tf["key"], e)
            for s in cfg.PAIRS:
                cached = _cache_fallback(s, tf, time.time())
                if cached:
                    market[s][tf["key"]] = cached
                    market.source_by_series[(s, tf["key"])] = "BOT_SCAN_IN_PROCESS_CACHE_FALLBACK"
                    hit = CACHE.get((s, tf["key"])) or {}
                    market.request_started_by_series[(s, tf["key"])] = hit.get("request_started_at", hit.get("ts"))
    # Flat closed-market placeholders (Friday 21:00 – Sunday 22:00 UTC with
    # O=H=L=C) carry no price information but enter ATR(14), EMA, ZigZag and
    # bar counts: on Monday morning ATR would be several times too small and
    # every ATR threshold hypersensitive. Drop them from the LIVE view only;
    # the raw vendor series stays in CACHE and in the OHLC archive.
    if getattr(cfg, "LIVE_DROP_FLAT_WEEKEND_BARS", True):
        for s in list(market):
            for tf_key, candles in list(market[s].items()):
                kept = drop_flat_weekend_bars(candles)
                if len(kept) != len(candles):
                    market.raw_by_series[(s, tf_key)] = candles
                    market.dropped_flat_weekend[(s, tf_key)] = len(candles) - len(kept)
                    market[s][tf_key] = kept
    # Stage 17 (by real /ohlc_timebase data): Twelve Data quotes Forex through
    # the weekend WITH price movement (80/249 H1, 58/200 D1 Sat/Sun, 0 flat), so
    # the flat filter above removed nothing. Drop intraday bars entirely inside
    # Fri 22:00 - Sun 21:00 UTC and D1 bars labelled Saturday/Sunday from the
    # LIVE view: they shrink Monday ATR, create fake pivots, and make Sunday
    # the "previous day" for PDH/PDL. W1 is unchanged. Raw rows stay in CACHE,
    # in /ohlc_timebase and in the OHLC archive.
    if getattr(cfg, "LIVE_DROP_WEEKEND_BARS", True):
        for s in list(market):
            for tf_key, candles in list(market[s].items()):
                kept = market_hours.drop_weekend_bars(candles, tf_key)
                if len(kept) != len(candles):
                    market.raw_by_series.setdefault((s, tf_key), candles)
                    market.dropped_weekend[(s, tf_key)] = len(candles) - len(kept)
                    market[s][tf_key] = kept
    # Let the per-pair series carry its request times, so modules that only
    # receive ``by_tf`` (MTF pattern view, pattern-failure context) can apply
    # the same "closed after request start = provisional" rule.
    for s in list(market):
        series = SeriesByTF(market[s])
        series.request_started_by_tf = {tf: t for (sym, tf), t in market.request_started_by_series.items()
                                        if sym == s and t is not None}
        market[s] = series
    return market


_FETCH_LOCK = threading.Lock()


async def _fetch_market_async(api_key: str, force: bool = False) -> dict:
    """Stage107 (C78-2): загрузка котировок в рабочем потоке. Раньше на всё время
    запросов Twelve Data бот не отвечал на команды. Блокировка не даёт скану и
    команде скачивать одну корзину одновременно."""
    if not getattr(cfg, "STAGE107_ASYNC_FETCH", True):
        return fetch_market(api_key, force=True) if force else fetch_market(api_key)

    def _run() -> dict:
        with _FETCH_LOCK:
            return fetch_market(api_key, force=True) if force else fetch_market(api_key)
    return await asyncio.to_thread(_run)


def h1_series(market: dict[str, dict[str, list[Candle]]]) -> dict[str, list[Candle]]:
    return {s: tfs.get("H1") or [] for s, tfs in market.items()}


def bars(score: float) -> str:
    n = max(0, min(10, int(round((score + 1.5) / 3 * 10))))
    return "█" * n + "░" * (10 - n)


def closed_bar_utc(dt_str: str | None) -> datetime | None:
    """Время последней закрытой H1 как UTC. Не часы хоста."""
    raw = str(dt_str or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def last_closed_h1_dt(h1: dict[str, list[Candle]]) -> str:
    """Most widely shared *closed* H1 open time across currency pairs.

    One pair arriving one hour ahead must not advance the common H1 clock.
    Datetimes are compared as UTC instants, never lexicographically by strings.
    On a tie, choose the older H1 to avoid claiming a fresh market-wide close.
    """
    from collections import Counter
    votes = Counter()
    for candles in (h1 or {}).values():
        closed = closed_candles(candles or [], 60)
        if closed:
            instant = closed_bar_utc(closed[-1].dt)
            if instant is not None:
                votes[instant] += 1
    if not votes:
        return ""
    best_count = max(votes.values())
    reference = min(dt for dt, count in votes.items() if count == best_count)
    return reference.strftime("%Y-%m-%d %H:%M:%S")


def h1_just_closed(dt_str: str, max_min: int = 12) -> bool:
    raw = (dt_str or "")[:19]
    if not raw:
        return False
    try:
        opened = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    closed_at = opened + timedelta(hours=1)
    age = (datetime.now(timezone.utc) - closed_at).total_seconds() / 60.0
    return 0 <= age <= max_min


def format_h1_time(dt_str: str) -> str:
    raw = (dt_str or "")[:19]
    try:
        utc = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        local = utc.astimezone(LOCAL_TZ)
        return f"{local:%H:%M} по Амстердаму ({utc:%H:%M} UTC)"
    except ValueError:
        return dt_str


def format_stack_block(stack: PairStack) -> list[str]:
    lines = ["Таймфреймы:"]
    for tf in cfg.TIMEFRAMES:
        v = stack.views.get(tf["key"])
        if not v:
            lines.append(f"• {tf['label']}: нет данных")
            continue
        arrow = "↑" if v.bias > 0 else "↓" if v.bias < 0 else "•"
        lines.append(f"• {tf['label']}: структура — {v.structure}; импульс — {v.phase}; итоговый уклон {arrow} (ADX {v.adx:.0f})")
    return lines


def format_signal(side: str, stack: PairStack, strength: dict[str, float]) -> str:
    base, quote = stack.symbol.split("/")
    icon = "🟢" if side == "LONG" else "🔴"
    wanted = 1 if side == "LONG" else -1
    senior = [stack.views[k].bias for k in cfg.HTF_KEYS if k in stack.views]
    junior = [stack.views[k].bias for k in cfg.LTF_KEYS if k in stack.views]
    senior_agree = sum(1 for value in senior if value == wanted)
    junior_agree = sum(1 for value in junior if value == wanted)
    facts = [
        f"{icon} {side} {stack.symbol}",
        "",
        "Факты:",
        f"• Старшие ТФ (W1/D1/H4): {senior_agree} из {len(senior)} подтверждают {side}",
        f"• Младшие ТФ (H1/M15/M5): {junior_agree} из {len(junior)} подтверждают {side}",
        f"• {base} {strength[base]:+.2f} vs {quote} {strength[quote]:+.2f} (разница {stack.strength_gap:+.2f})",
        f"• Цена: {stack.last}",
        "",
    ]
    facts.extend(format_stack_block(stack))
    h1 = stack.views.get("H1") or stack.views.get("M15")
    if h1 and h1.nearby_fvg:
        kind = "бычий FVG" if h1.nearby_fvg.kind == "bull" else "медвежий FVG"
        g = h1.nearby_fvg
        where = "Цена внутри" if g.bottom <= h1.last <= g.top else "Рядом"
        facts.append(f"\n• {where} {kind}: {g.bottom:.5f}–{g.top:.5f}")
    return "\n".join(facts)


def format_pair_now(stack: PairStack) -> str:
    lines = [f"📊 {stack.symbol}  {stack.last}", ""]
    lines.extend(format_stack_block(stack))
    lines.append(f"\nСтаршие: {bias_word(stack.htf_bias)}")
    lines.append(f"Младшие: {bias_word(stack.ltf_bias)}")
    return "\n".join(lines)


def rank_changed(old: list, new: list[tuple[str, float]]) -> bool:
    if not old:
        return True
    old_map = {c: i for i, c in enumerate(old)}
    for i, (cur, _) in enumerate(new):
        if cur not in old_map:
            return True
        if abs(old_map[cur] - i) >= cfg.STRENGTH_RANK_JUMP:
            return True
    return False


def cooldown_ok(state: dict, symbol: str, side: str, source: str = "") -> bool:
    """Anti-spam cooldown scoped to a setup family, not the whole pair+side.

    Exact repeats are handled by durable event IDs.  This guard only prevents a
    scanner family from re-presenting essentially the same idea too quickly, while
    allowing a genuinely independent setup on the same pair/direction.
    """
    family = (source or "GENERAL").strip().upper()
    key = f"{symbol}:{side}:{family}"
    last = state.get("last_setups", {}).get(key)
    if not last:
        return True
    hours = float(getattr(cfg, "SIGNAL_SETUP_COOLDOWN_HOURS", 1.5))
    return (time.time() - last) / 3600 >= hours


async def send(app: Application, chat_id: int, text: str):
    msg = await app.bot.send_message(chat_id=chat_id, text=text)
    mid = getattr(msg, "message_id", None)
    log.info("telegram_message_id=%s pid=%s", mid, briefing.instance_id())
    return mid



def _owner_allowed(update: Update) -> bool:
    """No TOFU: an unknown first /start cannot choose the delivery destination."""
    if not getattr(cfg, "STAGE27A_OWNER_CHAT_GUARD", True):
        return True
    incoming = getattr(getattr(update, "effective_chat", None), "id", None)
    owner = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not owner:
        owner = str(load_state().get("chat_id") or "").strip()
    return bool(owner and incoming is not None and str(incoming) == owner)


async def _owner_command(update: Update, context, handler):
    if not _owner_allowed(update):
        log.warning("TELEGRAM_UNAUTHORIZED_COMMAND chat=%s",
                    getattr(getattr(update, "effective_chat", None), "id", None))
        # Do not disclose state or allowed chat id.
        if getattr(update, "message", None) is not None:
            await update.message.reply_text("Команда недоступна этому чату. Для настройки владельца укажи TELEGRAM_CHAT_ID в Railway.")
        return
    await handler(update, context)


def _owner_handler(handler):
    from functools import wraps
    @wraps(handler)
    async def invoke(update, context):
        await _owner_command(update, context, handler)
    return invoke

def _remember_effective_chat(update: Update) -> dict:
    """Never let a manual command silently rewrite the owner chat."""
    state = load_state()
    if not _owner_allowed(update):
        return state
    incoming = getattr(getattr(update, "effective_chat", None), "id", None)
    if incoming and not state.get("chat_id"):
        state["chat_id"] = incoming
        save_state(state)
    return state


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _owner_allowed(update):
        await update.message.reply_text("Чат не авторизован. Настрой TELEGRAM_CHAT_ID в Railway.")
        return
    _remember_effective_chat(update)
    await update.message.reply_text(
        "Готово. Я запомнил тебя.\n"
        "Смотрю W1, D1, H4, H1, M15, M5.\n"
        "Пишу подтверждённые события по закрытым свечам; сила валют учитывается как контекст, "
        "включая её устойчивую динамику во времени.\n"
        "Полный брифинг — на открытии сессии (Азия / Европа / Америка), не каждый час. "
        "Новости high-impact идут отдельным потоком.\n\n"
        "/now — сила валют сейчас\n"
        "/pair EUR/USD — стек таймфреймов по паре\n"
        "/briefing — брифинг текущей сессии\n"
        "/status — жив ли я\n"
        "/storage — размеры файлов на Railway Volume (только чтение)\n"
        "/storage_archive status — статус архивации 27E (без удаления)\n"
        "/diagnostics — часовая диагностика данных и модулей (наблюдение)\n"
        "/module_weights — статистика и вес модулей по журналу (наблюдение)\n"
        "/module_replay, /strength_replay — исследовательский replay по OHLC-архиву\n"
        "/h1_blocks [дни] — CSV блокировок «H1 не свежая / не на последней H1» для аудита\n"
        "/disbalance_calibration — проверка Disbalance по реальной сохранённой истории\n"
        "/quality_calibration — распределение качества на реальных журналах (29E)\n"
        "/w1_finality — сверка финальности W1 (только наблюдение)\n"
        "/pdh_pdl_audit — проверка предыдущего торгового дня по NY17 и D1\n"
        "/storage_growth — динамика размера журналов между ручными проверками\n"
        "/h1_backfill ДАТА ДАТА — план дозагрузки H1 в архив"
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    state = _remember_effective_chat(update)
    lines = ["Статус worker: Telegram polling отвечает."]
    try:
        market = await _fetch_market_async(env("TWELVE_DATA_API_KEY"))
        coverage = market_coverage(market)
        h1 = h1_series(market)
        latest = last_closed_h1_dt(h1) or "—"
        lines.append(
            "Корзина Twelve Data: "
            + ("полная" if coverage["complete"] else f"НЕПОЛНАЯ {coverage['present']}/{coverage['expected']}")
        )
        if coverage["missing"]:
            lines.append("Нет: " + ", ".join(coverage["missing"][:8]))
        if coverage["short_h1"]:
            lines.append("Мало H1: " + ", ".join(coverage["short_h1"][:8]))
        if coverage.get("coherence_reasons"):
            lines.append("Согласованность: " + "; ".join(coverage["coherence_reasons"][:4]))
        lines.append(f"Последняя закрытая H1: {latest} UTC")
    except Exception as exc:
        log.exception("STATUS market health")
        lines.append(f"Twelve Data: ошибка {type(exc).__name__}")
    lines.append(f"Последний брифинг: {state.get('last_briefing_id') or '—'}")
    lines.append(f"STATE_DIR: {os.getenv('STATE_DIR', '').strip() or 'НЕ ЗАДАН'}")
    await update.message.reply_text("\n".join(lines))


async def cmd_storage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Read-only on-demand inventory. No OHLC, SQLite or journal mutation."""
    state = load_state()
    expected = state.get("chat_id")
    if expected and str(expected) != str(update.effective_chat.id):
        await update.message.reply_text("Эта диагностика доступна только основному чату бота.")
        return
    _remember_effective_chat(update)
    try:
        import volume_status
        output = await asyncio.wait_for(
            asyncio.to_thread(volume_status.report_ru), timeout=8.0)
        await _send_parts(context.application, int(update.effective_chat.id), output)
    except Exception:
        log.exception("STORAGE_STATUS_FAILED")
        await update.message.reply_text("Размеры Volume сейчас недоступны. Ничего не изменено.")


# Этап 27E: защищённый ручной экспорт на внешнее хранилище.
# Не запускается на старте, не меняет торговую логику и архивы без команды.
_STORAGE_27E_RUNNING = False


async def cmd_storage_archive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global _STORAGE_27E_RUNNING
    # В дополнение к _owner_handler проверяем доступ прямо здесь.
    if not _owner_allowed(update):
        await update.message.reply_text("Доступ только основному Telegram-чату.")
        return
    import storage_archive_27e as archive
    args = list(getattr(context, 'args', None) or [])
    if not args or args == ['status']:
        await update.message.reply_text(archive.status())
        return
    if len(args) != 3 or args[0] not in ('export', 'compact') or args[1] not in ('decision', 'killer') or args[2] != 'CONFIRM':
        await update.message.reply_text(
            '27E · Команды:\n/storage_archive status\n'
            '/storage_archive export decision CONFIRM\n'
            '/storage_archive compact decision CONFIRM\n'
            'Вместо decision можно killer.\n'
            'Выполнять compact только ПОСЛЕ подтверждения export.')
        return
    if _STORAGE_27E_RUNNING:
        await update.message.reply_text('Операция 27E уже выполняется. Проверь логи Railway.')
        return
    _STORAGE_27E_RUNNING = True
    action, alias = args[:2]
    try:
        await update.message.reply_text(
            f'27E: {action} {alias} запущено вручную; это может занять длительное время. '
            'Торговые решения не изменяются. Не перезапускай worker во время операции.')
        result = await asyncio.to_thread(archive.run, action, alias)
        await update.message.reply_text(result)
    except archive.SafetyAbort as exc:
        await update.message.reply_text('27E: остановлено безопасно. ' + str(exc))
    except Exception as exc:
        log.error('STAGE27E_JOB_FAILED operation=%s alias=%s error_type=%s',
                  action, alias, type(exc).__name__)  # не раскрывать HTTPS-токены
        await update.message.reply_text('27E: операция не завершена; исходные данные не следует удалять.')
    finally:
        _STORAGE_27E_RUNNING = False


async def cmd_now(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _remember_effective_chat(update)
    await update.message.reply_text("Считаю силу валют по H1…")
    market = await _fetch_market_async(env("TWELVE_DATA_API_KEY"), force=True)
    checked = briefing.briefing_strength_verified.calculate(market)
    if not checked.ok:
        await update.message.reply_text(
            "💱 Сила валют · НЕТ ДОСТОВЕРНЫХ ДАННЫХ\nПричина: " + checked.reason
        )
        return
    await update.message.reply_text("\n".join(briefing.briefing_strength_verified.format_block(checked)))


async def cmd_pair(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _remember_effective_chat(update)
    raw = " ".join(context.args).upper().replace(" ", "")
    if not raw:
        await update.message.reply_text("Напиши так: /pair EUR/USD")
        return
    if "/" not in raw and len(raw) == 6:
        raw = raw[:3] + "/" + raw[3:]
    if raw not in cfg.PAIRS:
        await update.message.reply_text("Доступны: " + ", ".join(cfg.PAIRS))
        return
    await update.message.reply_text(f"Собираю стек по {raw}…")
    market = await _fetch_market_async(env("TWELVE_DATA_API_KEY"), force=True)
    got = {k: len(v) for k, v in (market.get(raw) or {}).items()}
    coverage = market_coverage(market)
    if not coverage['complete']:
        await update.message.reply_text(
            'Не могу достоверно сравнить направления: повреждённая или несинхронная корзина. '
            + '; '.join((coverage.get('coherence_reasons') or coverage.get('missing') or [])[:3])
        )
        return
    strength = currency_strength(h1_series(market), cfg.STRENGTH_LOOKBACK)
    stack = build_stack(raw, market.get(raw) or {}, strength)
    if not stack:
        detail = ", ".join(f"{k}:{n}" for k, n in got.items()) or "пусто"
        await update.message.reply_text(
            "Не хватает данных по таймфреймам.\n"
            f"Пришло свечей: {detail}\n"
            "Повтори команду через минуту."
        )
        return
    await update.message.reply_text(localize_telegram(format_pair_now(stack)))


_PATTERN_HISTORY_COMMAND_LOCK = asyncio.Lock()


async def cmd_patterns_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Run explicit, bounded OBSERVE_ONLY OHLC replay for one pair.

    It is intentionally never called by scan_job or session briefing, so
    historical detection cannot overload every minute's production cycle.
    """
    _remember_effective_chat(update)
    raw = "".join(getattr(context, "args", [])).upper().replace(" ", "")
    if "/" not in raw and len(raw) == 6:
        raw = raw[:3] + "/" + raw[3:]
    if raw not in cfg.PAIRS:
        await update.message.reply_text("Укажи валютную пару: /patterns_history EUR/USD")
        return
    if _PATTERN_HISTORY_COMMAND_LOCK.locked():
        await update.message.reply_text("Историческая проверка уже выполняется. Повтори команду после её завершения.")
        return
    async with _PATTERN_HISTORY_COMMAND_LOCK:
        await update.message.reply_text(f"Проверяю доступную историю закрытых свечей {raw} (наблюдение)…")
        try:
            from patterns_history import format_report
            # Fetch via the existing synchronous cache path, avoiding a
            # concurrent cache writer while scan_job is using the same source.
            # Only the pure CPU replay is offloaded from the polling loop.
            market = await _fetch_market_async(env("TWELVE_DATA_API_KEY"))
            rows = (market or {}).get(raw) or {}
            if not rows.get("H1"):
                await update.message.reply_text("Историческая проверка недоступна: нет H1 в данных Twelve Data.")
                return
            report = await asyncio.to_thread(format_report, raw, rows)
            await _send_parts(context.application, int(update.effective_chat.id), report)
        except Exception:
            log.exception("PATTERNS_HISTORY_COMMAND_FAILED pair=%s", raw)
            await update.message.reply_text("Историческая проверка сейчас недоступна: ошибка расчёта или источника данных.")


@_owner_handler
async def cmd_ohlc_sources(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Read-only source diagnosis; no Twelve Data calls and no trade effects."""
    _remember_effective_chat(update)
    raw = "".join(getattr(context, "args", [])).upper().replace(" ", "")
    if "/" not in raw and len(raw) == 6:
        raw = raw[:3] + "/" + raw[3:]
    if raw not in cfg.PAIRS:
        await update.message.reply_text("Укажи валютную пару: /ohlc_sources EUR/USD")
        return
    try:
        from ohlc_origin_report import format_report
        # Read existing in-process RAM cache, never initiate a vendor request.
        hit = CACHE.get((raw, "H1")) or {}
        observed = list(hit.get("candles") or [])
        report = await asyncio.to_thread(format_report, raw, cache=observed)
        await _send_parts(context.application, int(update.effective_chat.id), report)
    except Exception:
        log.exception("OHLC_SOURCES_COMMAND_FAILED pair=%s", raw)
        await update.message.reply_text("Диагностика источников OHLC временно недоступна.")


async def cmd_ohlc_conflicts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Read-only per-hour H1 conflict trail; no new API call."""
    _remember_effective_chat(update)
    raw = "".join(getattr(context, "args", [])).upper().replace(" ", "")
    if "/" not in raw and len(raw) == 6:
        raw = raw[:3] + "/" + raw[3:]
    if raw not in cfg.PAIRS:
        await update.message.reply_text("Укажи валютную пару: /ohlc_conflicts EUR/USD")
        return
    try:
        from ohlc_conflict_trace import format_report
        hit = CACHE.get((raw, "H1")) or {}
        observed = list(hit.get("candles") or [])
        report = await asyncio.to_thread(format_report, raw, cache=observed)
        await _send_parts(context.application, int(update.effective_chat.id), report)
    except Exception:
        log.exception("OHLC_CONFLICTS_COMMAND_FAILED pair=%s", raw)
        await update.message.reply_text("Диагностика отдельных H1 сейчас недоступна.")


def _cached_market_snapshot() -> dict:
    """Copy of the in-process candle cache as {pair: {tf: candles}}; no API calls."""
    out: dict[str, dict] = {s: {} for s in cfg.PAIRS}
    for (symbol, tf_key), hit in list(CACHE.items()):
        if symbol in out:
            out[symbol][tf_key] = list((hit or {}).get("candles") or [])
    return out


async def cmd_diagnostics(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Latest hourly OBSERVE_ONLY diagnostics; computes one now if none yet."""
    _remember_effective_chat(update)
    try:
        import diagnostics_observer
        record = diagnostics_observer.last_result()
        if record is None:
            market = _cached_market_snapshot()
            record = await asyncio.to_thread(diagnostics_observer.observe, market, force=True)
        await _send_parts(context.application, int(update.effective_chat.id),
                          diagnostics_observer.format_ru(record))
    except Exception:
        log.exception("DIAGNOSTICS_COMMAND_FAILED")
        await update.message.reply_text("Диагностика временно недоступна. Сигналы не затронуты.")


async def cmd_module_weights(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage35: статистика и байесовский вес модулей (только наблюдение)."""
    _remember_effective_chat(update)
    try:
        text = await asyncio.to_thread(module_weights.format_report)
        await _send_parts(context.application, int(update.effective_chat.id), text)
    except Exception:
        log.exception("MODULE_WEIGHTS_COMMAND_FAILED")
        await update.message.reply_text("Статистика модулей временно недоступна. Сигналы не затронуты.")


_RESEARCH_COMMAND_LOCK = asyncio.Lock()


def _export_archive(tmp: Path, timeframes: list[str]) -> None:
    """Read-only CSV export of the persistent OHLC archive (no API calls)."""
    import sqlite3
    from contextlib import closing
    from ohlc_history_journal import db_default, export
    db_path = db_default()
    if not db_path.is_file():
        raise ValueError("постоянный OHLC-архив не найден (нужен STATE_DIR и OHLC_JOURNAL_ENABLED)")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        export(db, tmp, timeframes=timeframes)


def _module_replay_report() -> str:
    import tempfile
    import historical_module_replay
    with tempfile.TemporaryDirectory(prefix="fx_replay_") as raw:
        tmp = Path(raw)
        _export_archive(tmp, ["H1", "H4", "D1", "M15", "M5"])
        report = historical_module_replay.evaluate(
            tmp, step=int(getattr(cfg, "MODULE_REPLAY_STEP_H1", 12)),
            max_points=int(getattr(cfg, "MODULE_REPLAY_MAX_POINTS", 24)))
    return historical_module_replay.format_ru(report)


def _strength_replay_report() -> str:
    import tempfile
    import historical_direction_calibration as hdc
    with tempfile.TemporaryDirectory(prefix="fx_strength_") as raw:
        tmp = Path(raw)
        _export_archive(tmp, ["H1"])
        report = hdc.evaluate(hdc.read_basket(tmp), tune=True)
    return hdc.format_report(report)


async def _run_research_command(update, context, title: str, builder) -> None:
    _remember_effective_chat(update)
    if _RESEARCH_COMMAND_LOCK.locked():
        await update.message.reply_text("Исследовательский прогон уже идёт. Повтори после его завершения.")
        return
    async with _RESEARCH_COMMAND_LOCK:
        await update.message.reply_text(f"{title}: считаю по OHLC-архиву (без API, OBSERVE_ONLY)…")
        try:
            report = await asyncio.to_thread(builder)
            await _send_parts(context.application, int(update.effective_chat.id), report)
        except ValueError as exc:
            await update.message.reply_text(f"{title} недоступен: {str(exc)[:200]}")
        except Exception as exc:
            log.error("RESEARCH_COMMAND_FAILED title=%s error_type=%s", title, type(exc).__name__, exc_info=True)
            await update.message.reply_text(f"{title} временно недоступен. Сигналы не затронуты.")


async def cmd_h1_blocks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage85: /h1_blocks [дни] — CSV блокировок «H1 не свежая / не на последней H1» + SENT."""
    if not _owner_allowed(update):
        await update.message.reply_text("Доступ только основному Telegram-чату.")
        return
    args = list(getattr(context, "args", None) or [])
    try:
        days = max(1, min(30, int(args[0]))) if args else 7
    except ValueError:
        await update.message.reply_text("Формат: /h1_blocks или /h1_blocks 7 (дней, 1–30).")
        return
    import io as _io
    import h1_block_export
    try:
        text, payload, count = await asyncio.to_thread(h1_block_export.build, days)
    except Exception:
        log.exception("H1_BLOCKS_EXPORT_FAILED")
        await update.message.reply_text("Не удалось собрать выгрузку /h1_blocks — подробности в логах Railway.")
        return
    await update.message.reply_text(text[:3900])
    if count:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
        doc = _io.BytesIO(payload)
        doc.name = f"h1_blocks_{days}d_{stamp}.csv"
        await update.message.reply_document(document=doc, filename=doc.name,
                                            caption=f"{count} строк · {days} дн.")


async def cmd_audit_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage108: /audit_export [дни] — журналы одним zip для разбора порогов."""
    args = list(getattr(context, "args", None) or [])
    try:
        days = max(1, min(60, int(args[0]))) if args else 14
    except ValueError:
        await update.message.reply_text("Формат: /audit_export или /audit_export 30 (дней, 1–60).")
        return
    await update.message.reply_text(f"Собираю журналы за {days} дн., это займёт до пары минут…")
    import io as _io
    import audit_export
    try:
        text, payload = await asyncio.to_thread(audit_export.build, days)
        await update.message.reply_text(text[:3900])
        name = f"audit_export_{days}d_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}.zip"
        doc = _io.BytesIO(payload)
        doc.name = name
        await update.message.reply_document(document=doc, filename=name, caption="Перешли этот файл для аудита")
    except Exception:
        log.exception("AUDIT_EXPORT_FAILED")
        await update.message.reply_text("Выгрузка не получилась — подробности в логах Railway (AUDIT_EXPORT_FAILED).")


async def cmd_unknown(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage108: на незнакомую команду бот молчал."""
    if getattr(update, "message", None) is not None:
        await update.message.reply_text("Такой команды в этой версии бота нет. Проверь написание или обнови бота.")


async def cmd_module_replay(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run_research_command(update, context, "Replay модулей", _module_replay_report)


async def cmd_strength_replay(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run_research_command(update, context, "Replay силы валют", _strength_replay_report)


def _disbalance_calibration_report_28f(pair: str | None = None, *, reset_progress: bool = False) -> str:
    """Read-only historical OHLC replay; no market fetch and no strategy writes."""
    import tempfile
    import disbalance_calibration_28f
    with tempfile.TemporaryDirectory(prefix="fx_disbalance_observe_") as raw:
        tmp = Path(raw)
        _export_archive(tmp, ["H1", "H4", "D1", "M15", "M5"])
        # Manual progressive replay: cursor is a small JSON under STATE_DIR.
        # Only the OHLC export is read; historical journals are never written.
        progressive = bool(getattr(cfg, "STAGE29_CALIBRATION_ALL_HOURS", True))
        raw_state = os.getenv("STATE_DIR", "").strip()
        progress = (Path(raw_state) / ("disbalance_replay_29b_" +
                    ((pair or "ALL").replace("/", "_")) + ".json")) if progressive and raw_state else None
        result = disbalance_calibration_28f.evaluate(
            tmp, max_anchors=int(getattr(cfg, "STAGE29_CALIBRATION_BATCH_ANCHORS", 96)
                                  if progress is not None else getattr(cfg, "STAGE28F_CALIBRATION_MAX_ANCHORS", 96)),
            pair_filter=pair, progress_path=progress, reset_progress=reset_progress)
        if progressive and progress is None:
            result.setdefault('notes', []).append('STATE_DIR не задан: нет постоянного курсора; используется ограниченная выборка.')
        manifest_path = tmp / "ohlc_manifest.json"
        if manifest_path.is_file():
            meta = json.loads(manifest_path.read_text(encoding="utf-8"))
            result["archive_sources"] = sorted({source for item in (meta.get("csv") or {}).values()
                                                 for source in (item.get("sources") or [])})
    return disbalance_calibration_28f.format_ru(result)


async def cmd_disbalance_calibration(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only manual read-only retrospective research, never changes parameters."""
    if not getattr(cfg, "STAGE28F_CALIBRATION_DIAGNOSTICS", True):
        await update.message.reply_text("Диагностика Disbalance 28F выключена в config.py.")
        return
    args = list(getattr(context, "args", []) or [])
    reset = bool(args and args[-1].lower() == "reset")
    if reset:
        args.pop()
    code = args[0].upper().replace(" ", "") if args else None
    if code and "/" not in code and len(code) == 6:
        code = code[:3] + "/" + code[3:]
    if len(args) > 1 or (code and code not in cfg.PAIRS):
        await update.message.reply_text("Формат: /disbalance_calibration [EUR/USD] [reset]. Без пары — вся корзина.")
        return
    await _run_research_command(update, context, "Историческая диагностика Disbalance",
                                lambda: _disbalance_calibration_report_28f(code, reset_progress=reset))


async def cmd_quality_calibration_29e(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only OBSERVE_ONLY. Small bounded read of current decision journal."""
    try:
        import quality_calibration_29e
        report = await asyncio.to_thread(quality_calibration_29e.current_report)
        await _send_parts(context.application, int(update.effective_chat.id), report)
    except Exception:
        log.exception("QUALITY_CALIBRATION_29E_FAILED")
        await update.message.reply_text("Диагностика качества недоступна; торговля не затронута.")


async def cmd_w1_finality(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Read-only current W1 timebase diagnostic, never marks candles as closed."""
    if not getattr(cfg, "STAGE28F_W1_FINALITY_DIAGNOSTICS", True):
        await update.message.reply_text("Диагностика W1 28F выключена в config.py.")
        return
    try:
        from w1_finality_audit_28f import format_report
        snapshot = _cached_market_snapshot()
        report = await asyncio.to_thread(format_report, snapshot, pairs=tuple(cfg.PAIRS))
        await _send_parts(context.application, int(update.effective_chat.id), report)
    except Exception:
        log.exception("W1_FINALITY_DIAGNOSTICS_FAILED")
        await update.message.reply_text("W1-диагностика сейчас недоступна. Торговые сигналы не затронуты.")




async def cmd_pdh_pdl_audit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Manual cached-only comparison; does not amend PDH/PDL signal logic."""
    if not getattr(cfg, 'STAGE28G_PDH_PDL_TIMEBASE_AUDIT', True):
        await update.message.reply_text('PDH/PDL-диагностика 28G отключена.')
        return
    try:
        from pdh_pdl_audit_28g import format_report
        snapshot = _cached_market_snapshot()
        report = await asyncio.to_thread(format_report, snapshot, pairs=tuple(cfg.PAIRS))
        await _send_parts(context.application, int(update.effective_chat.id), report)
    except Exception:
        log.exception('STAGE28G_PDH_AUDIT_FAILED')
        await update.message.reply_text('PDH/PDL-диагностика недоступна; сигналы не затронуты.')


async def cmd_storage_growth(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only, manual metadata growth observation; small bounded state file."""
    if not getattr(cfg, 'STAGE28G_STORAGE_GROWTH_AUDIT', True):
        await update.message.reply_text('Наблюдение за ростом хранилища 28G отключено.')
        return
    try:
        import storage_growth_28g
        result = await asyncio.wait_for(asyncio.to_thread(storage_growth_28g.observe), timeout=12.0)
        await _send_parts(context.application, int(update.effective_chat.id),
                          storage_growth_28g.format_ru(result))
    except Exception:
        log.exception('STAGE28G_STORAGE_GROWTH_FAILED')
        await update.message.reply_text('Динамика Volume пока недоступна. Исторические журналы не затронуты.')


_H1_BACKFILL_LOCK = asyncio.Lock()


async def cmd_h1_backfill(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/h1_backfill YYYY-MM-DD YYYY-MM-DD — plan only, zero API calls.
    /h1_backfill YYYY-MM-DD YYYY-MM-DD ПОДТВЕРЖДАЮ — up to 7 Twelve Data
    requests, owner's private chat only; never overwrites stored candles."""
    from datetime import date as _date
    import h1_backfill_pilot
    from ohlc_history_journal import db_default
    args = list(getattr(context, "args", []) or [])
    confirmed = len(args) == 3 and str(args[2]).upper() == "ПОДТВЕРЖДАЮ"
    try:
        if len(args) not in (2, 3) or (len(args) == 3 and not confirmed):
            raise ValueError
        start, end = _date.fromisoformat(args[0]), _date.fromisoformat(args[1])
    except ValueError:
        await update.message.reply_text("Формат: /h1_backfill 2026-11-17 2026-11-20 (план, без API). "
                                        "Для загрузки добавь ПОДТВЕРЖДАЮ.")
        return
    try:
        result = await asyncio.to_thread(h1_backfill_pilot.plan, start=start, end=end, db_path=db_default())
    except ValueError as exc:
        await update.message.reply_text(f"План H1-дозагрузки отклонён: {str(exc)[:200]}")
        return
    missing = {p: v["missing_core"] for p, v in result["preflight_core_coverage_by_pair"].items()}
    lines = [f"🗄 H1-ДОЗАГРУЗКА · {result['start']} — {result['end']} · ПЛАН",
             f"Не хватает основных торговых H1: " + ", ".join(f"{p} {n}" for p, n in missing.items()),
             f"Запросов Twelve Data при выполнении: до {result['max_api_requests']}. Сохранённые свечи не перезаписываются."]
    if not confirmed:
        lines.append(f"Для загрузки: /h1_backfill {args[0]} {args[1]} ПОДТВЕРЖДАЮ")
        await update.message.reply_text("\n".join(lines))
        return
    owner = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    chat = update.effective_chat
    if not owner or str(getattr(chat, "id", "")) != owner or getattr(chat, "type", "") != "private":
        await update.message.reply_text("Загрузка через API разрешена только из личного чата, совпадающего "
                                        "с TELEGRAM_CHAT_ID. Запросы не выполнены.")
        return
    if _H1_BACKFILL_LOCK.locked():
        await update.message.reply_text("Дозагрузка уже идёт. Повторные запросы не запущены.")
        return
    async with _H1_BACKFILL_LOCK:
        try:
            done = await asyncio.to_thread(
                h1_backfill_pilot.run, start=start, end=end, db_path=db_default(),
                api_key=os.getenv("TWELVE_DATA_API_KEY", ""), execute=True, approve_api_requests=True)
        except ValueError as exc:
            await update.message.reply_text(f"Дозагрузка отклонена до записи архива: {str(exc)[:200]}")
            return
        except Exception as exc:
            log.error("H1_BACKFILL_FAILED error_type=%s", type(exc).__name__, exc_info=True)
            await update.message.reply_text("Дозагрузка не выполнена; архив не изменён.")
            return
    await update.message.reply_text(
        f"🗄 H1-ДОЗАГРУЗКА ВЫПОЛНЕНА · получено {done['received']}, добавлено {done['inserted']}, "
        f"совпало {done['identical']}, в карантин (расхождения) {done['quarantined_conflicts']}. "
        "Сигналы не затронуты.")


@_owner_handler
async def cmd_ohlc_timebase(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Where do vendor H4/D1/W1 bars really start? Read-only, cache only."""
    _remember_effective_chat(update)
    try:
        from ohlc_timebase_probe import format_report
        report = await asyncio.to_thread(format_report, _cached_market_snapshot(), list(cfg.PAIRS))
        await _send_parts(context.application, int(update.effective_chat.id), report)
    except Exception:
        log.exception("OHLC_TIMEBASE_COMMAND_FAILED")
        await update.message.reply_text("Диагностика временной основы OHLC временно недоступна.")


async def cmd_ohlc_triplet(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Read-only comparison of archived, cached and previously rechecked H1."""
    _remember_effective_chat(update)
    raw = "".join(getattr(context, "args", [])).upper().replace(" ", "")
    if "/" not in raw and len(raw) == 6:
        raw = raw[:3] + "/" + raw[3:]
    if raw not in cfg.PAIRS:
        await update.message.reply_text("Укажи валютную пару: /ohlc_triplet EUR/USD")
        return
    try:
        from ohlc_triplet_report import format_report
        hit = CACHE.get((raw, "H1")) or {}
        observed = list(hit.get("candles") or [])
        report = await asyncio.to_thread(format_report, raw, cache=observed)
        await _send_parts(context.application, int(update.effective_chat.id), report)
    except Exception as exc:
        log.error("OHLC_TRIPLET_COMMAND_FAILED pair=%s error_type=%s",
                  raw, type(exc).__name__, exc_info=True)
        await update.message.reply_text("Сравнение OHLC временно недоступно. Данные не изменены.")


_OHLC_VERIFY_COMMAND_LOCK = asyncio.Lock()


@_owner_handler
async def cmd_ohlc_verify(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Explicit, owner-only, max-three H1 same-vendor rechecks; never automatic.

    /ohlc_verify EUR/USD -> local dry run, zero requests.
    /ohlc_verify EUR/USD ПОДТВЕРЖДАЮ -> at most three billable requests.
    """
    args = list(getattr(context, 'args', []) or [])
    raw = str(args[0]).upper().replace(' ', '') if args else ''
    if '/' not in raw and len(raw) == 6:
        raw = raw[:3] + '/' + raw[3:]
    confirmed = len(args) == 2 and str(args[1]).upper() == 'ПОДТВЕРЖДАЮ'
    if raw not in cfg.PAIRS or len(args) not in (1, 2) or (len(args) == 2 and not confirmed):
        await update.message.reply_text('Формат: /ohlc_verify EUR/USD (план без API). '
                                        'Для реальных запросов: /ohlc_verify EUR/USD ПОДТВЕРЖДАЮ')
        return
    phase = 'IMPORT_WORKFLOW'
    try:
        from ohlc_conflict_verify_workflow import plan, execute, format_plan
        phase = 'READ_H1_CACHE'
        hit = CACHE.get((raw, 'H1')) or {}
        observed = list(hit.get('candles') or [])
        phase = 'PLAN_READ_ONLY'
        preview = await asyncio.to_thread(plan, raw, cache=observed)
        if not confirmed:
            phase = 'SEND_PREVIEW'
            await update.message.reply_text(format_plan(preview) +
                '\nДля выполнения отправь /ohlc_verify ' + raw + ' ПОДТВЕРЖДАЮ'
                '\nКоманда может израсходовать до трёх запросов Twelve Data.')
            return
        # A Telegram group participant or an arbitrary /start must not be able
        # to spend the owner's Twelve Data credits. The owner chat is pinned
        # to an explicit environment variable, NOT mutable state.json.
        owner = os.getenv('TELEGRAM_CHAT_ID', '').strip()
        chat = update.effective_chat
        if not owner or str(getattr(chat, 'id', '')) != owner or getattr(chat, 'type', '') != 'private':
            await update.message.reply_text(
                'Ручная проверка API разрешена только из личного Telegram-чата, '
                'совпадающего с TELEGRAM_CHAT_ID в Railway. Запросы не выполнены.')
            return
        if _OHLC_VERIFY_COMMAND_LOCK.locked():
            await update.message.reply_text('Проверка уже идёт. Повторные запросы не запущены.')
            return
        async with _OHLC_VERIFY_COMMAND_LOCK:
            if preview.get('state') != 'OK' or not preview.get('selected'):
                await update.message.reply_text('Нет непроверенных конфликтов в текущем кеше; запросы не выполнены.')
                return
            key = os.getenv('TWELVE_DATA_API_KEY', '').strip()
            if not key:
                await update.message.reply_text('TWELVE_DATA_API_KEY не задан. Запросы не выполнены.')
                return
            # Re-evaluate the selection inside the lock, to avoid needless
            # repeat verification following another completed command.
            phase = 'EXECUTE_APPROVED_VENDOR_CHECK'
            result = await asyncio.to_thread(
                execute, raw, cache=observed, approve_api_requests=True, api_key=key)
            checked = result['result']
            lines = ['🔬 H1 · РУЧНАЯ СВЕРКА ЗАВЕРШЕНА · ' + raw,
                     f'Новых запросов: {checked["new_requests"]} из максимума {checked["max_api_requests"]}.',
                     'Исходные OHLC, сигналы и торговые параметры не изменены.']
            for item in checked['statuses']:
                lines.append(item['utc'] + ' · ' + item['status'])
            lines.append(f'Сохранено сопоставлений за разные запуски: {checked["saved_comparisons"]}.')
            lines.append('Теперь повтори /ohlc_conflicts ' + raw +
                         ' — там будет видно, к какой версии ближе поздний API.')
            phase = 'SEND_VENDOR_REPORT'
            await update.message.reply_text('\n'.join(lines))
    except Exception as exc:
        # Keep the diagnostic in ONE log line: searching this marker in Railway
        # often hides the multi-line traceback. Never log exception messages,
        # URLs or API keys, which can contain credentials.
        error_type = type(exc).__name__
        log.error('OHLC_VERIFY_COMMAND_FAILED pair=%s phase=%s error_type=%s',
                  raw, phase, error_type, exc_info=True)
        # No raw exception text in Telegram: it may include confidential paths.
        await update.message.reply_text(
            'Ручная сверка недоступна. Запросы API не подтверждены как выполненные.\n'
            f'Диагностика: этап {phase}; тип {error_type}.\n'
            'Передай эту строку для исправления; торговые данные не меняются.')


async def cmd_patterns_formation(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Bounded read-only per-pattern formation audit using existing RAM cache."""
    _remember_effective_chat(update)
    args = list(getattr(context, 'args', []) or [])
    if len(args) != 2:
        await update.message.reply_text('Формат: /patterns_formation EUR/USD D1')
        return
    raw = str(args[0]).upper().replace(' ', '')
    if '/' not in raw and len(raw) == 6:
        raw = raw[:3] + '/' + raw[3:]
    tf = str(args[1]).upper()
    if raw not in cfg.PAIRS or tf not in ('W1', 'D1', 'H4', 'H1', 'M15', 'M5'):
        await update.message.reply_text('Формат: /patterns_formation EUR/USD D1')
        return
    try:
        from patterns_history import format_formation_trace
        observed = {t: list((CACHE.get((raw, t)) or {}).get('candles') or [])
                    for t in ('H1', tf)}
        report = await asyncio.to_thread(format_formation_trace, raw, observed, tf=tf)
        await _send_parts(context.application, int(update.effective_chat.id), report)
    except Exception:
        log.exception('PATTERNS_FORMATION_COMMAND_FAILED pair=%s tf=%s', raw, tf)
        await update.message.reply_text('Диагностика формирования сейчас недоступна.')


async def cmd_briefing(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _remember_effective_chat(update)
    try:
        api_key = env("TWELVE_DATA_API_KEY")
        market = await _fetch_market_async(api_key)
        if not any(h1_series(market).values()):
            market = await _fetch_market_async(api_key, force=True)
        check = market_coverage(market)
        if not check['complete']:
            await update.message.reply_text(
                'Брифинг не собрался: несинхронные или устаревшие свечи. '
                + '; '.join((check.get('coherence_reasons') or check.get('missing') or check.get('short_h1') or [])[:3])
            )
            return
        strength = currency_strength(h1_series(market), cfg.STRENGTH_LOOKBACK)
        rank = rank_currencies(strength)
        if not rank:
            await update.message.reply_text(
                "Брифинг не собрался: нет закрытых H1. Напиши /now или повтори через минуту."
            )
            return
        # Same gate as the automatic session briefing: coverage allows an H1
        # up to 90 min old, verified strength only 45. Without this, minutes
        # :46–:59 produced a board with invented zero strength.
        strength_check = briefing.briefing_strength_verified.calculate(market)
        if not strength_check.ok:
            await update.message.reply_text(
                "Брифинг не собрался: сила валют по общей закрытой H1 не подтверждена ("
                + str(strength_check.reason) + "). Повтори после закрытия следующей H1."
            )
            return
        # One closed-H1 moment, exactly like the session briefing: no M15/M5
        # that closed after this H1 (the status line promises this).
        market = live_briefing.anchored_market(market, strength_check.last_closed_at)
        dxy = None
        try:
            dxy = briefing.collect_extras(
                api_key, force=True, h1_dt=last_closed_h1_dt(h1_series(market)), market=market
            )
        except Exception:
            log.exception("DXY для /briefing")
        events = []; upcoming_events = []
        all_events = []
        try:
            all_events = newsmod.load_events()
            events = briefing.session_events(all_events)
            upcoming_events = briefing.events_until_next_briefing(all_events)
        except Exception:
            log.exception("Новости для /briefing")
        if (getattr(update.message, "text", "") or "").strip().startswith("/briefing_full"):
            # Full-length text is calculated only on explicit request.
            try:
                text = briefing.build_briefing_text(market, strength, rank, dxy, events, upcoming_events)
            except Exception:
                log.exception("Сборка текста /briefing_full")
                # Fallback shows the SAME verified strength as the briefing
                # (conditional 0–100 index, not %), never a second formula.
                text = "\n".join(briefing.briefing_strength_verified.format_block(strength_check))
                text += "\n\nПолная доска пар сейчас недоступна."
            await _send_parts(context.application, int(update.effective_chat.id), text)
        else:
            await _send_briefing_sequence(
                context.application, int(update.effective_chat.id), market, strength, rank, dxy, events, upcoming_events
            )
    except Exception:
        log.exception("Ошибка /briefing")
        await update.message.reply_text(
            "Брифинг не собрался. /now работает отдельно. Повтори команду через минуту."
        )


async def _send_parts(app: Application, chat_id: int, text: str) -> None:
    # Переводим только готовый пользовательский вывод: внутренняя логика и парсеры
    # продолжают работать с исходными LONG/SHORT/enum.
    text = localize_telegram(text)
    for part in briefing.split_telegram(text):
        await send(app, chat_id, part)


async def _deliver_scheduled_reports(app: Application, chat_id: int) -> None:
    """Reports are operationally independent from trade-basket completeness."""
    if getattr(cfg, "SIGNAL_JOURNAL_ENABLED", True) and getattr(
        cfg, "SIGNAL_JOURNAL_REPORTS_ENABLED", True
    ):
        try:
            for report_id, report_text in await asyncio.to_thread(signal_journal.pending_reports, datetime.now(timezone.utc)):
                await _send_parts(app, int(chat_id), report_text)
                signal_journal.mark_report_sent(report_id)
        except Exception:
            log.exception("Отправка отчёта журнала")

    if getattr(cfg, "DAILY_CALIBRATION_REPORT_ENABLED", True):
        try:
            for report_id, report_text in await asyncio.to_thread(
                    daily_calibration_report.pending_reports, datetime.now(timezone.utc)):
                await _send_parts(app, int(chat_id), report_text)
                daily_calibration_report.mark_report_sent(report_id)
        except Exception:
            log.exception("Отправка Daily Calibration Report")


def _coverage_signature(coverage: dict) -> str:
    missing = ",".join(sorted(coverage.get("missing") or []))
    short_h1 = ",".join(sorted(coverage.get("short_h1") or []))
    return f"missing={missing}|short_h1={short_h1}"


async def _publish_market_health(app: Application, chat_id: int, state: dict, coverage: dict) -> None:
    """Expose a persistent data outage instead of silently returning forever."""
    if not getattr(cfg, "SYSTEM_HEALTH_ALERTS_ENABLED", True):
        return
    now_ts = time.time()
    health = state.setdefault("runtime_health", {})
    was_degraded = health.get("market_status") == "degraded"
    if coverage.get("complete"):
        if was_degraded:
            try:
                await _send_parts(
                    app,
                    int(chat_id),
                    "✅ ТЕХНИЧЕСКОЕ ВОССТАНОВЛЕНИЕ\n"
                    "Полная корзина Twelve Data снова доступна. Автоматические брифинги и торговые сканы возобновлены.",
                )
            except Exception:
                log.exception("SYSTEM_HEALTH_RECOVERY_SEND_FAILED")
        health.update({"market_status": "ok", "market_signature": "", "market_notice_ts": now_ts})
        return

    if market_hours.holiday_closed(datetime.now(timezone.utc)):
        return        # Stage107: в праздник котировок и не должно быть

    signature = _coverage_signature(coverage)
    repeat_sec = max(60, int(getattr(cfg, "SYSTEM_HEALTH_ALERT_REPEAT_MINUTES", 180)) * 60)
    last_notice = float(health.get("market_notice_ts") or 0)
    changed = signature != health.get("market_signature") or not was_degraded
    if changed or now_ts - last_notice >= repeat_sec:
        missing = ", ".join((coverage.get("missing") or [])[:10]) or "—"
        short_h1 = ", ".join((coverage.get("short_h1") or [])[:8]) or "—"
        coherence = "; ".join((coverage.get("coherence_reasons") or [])[:3]) or "—"
        try:
            await _send_parts(
                app,
                int(chat_id),
                "⚠️ ТЕХНИЧЕСКИЙ СТАТУС БОТА\n"
                "Worker отвечает, но полная рыночная корзина не собрана.\n"
                f"Данные: {coverage.get('present', 0)}/{coverage.get('expected', 0)} TF-серий.\n"
                f"Отсутствуют: {missing}\n"
                f"Недостаточно H1: {short_h1}\n"
                f"Согласованность свечей: {coherence}\n"
                "Торговые сигналы временно fail-safe заблокированы; журнальные отчёты продолжают отправляться.",
            )
        except Exception:
            log.exception("SYSTEM_HEALTH_DEGRADED_SEND_FAILED")
        health["market_notice_ts"] = now_ts
    health.update({"market_status": "degraded", "market_signature": signature})


def _register_briefing_level_watch(session_id: str, market: dict) -> None:
    """Snapshot only levels actually visible in a delivered briefing.

    Presentation telemetry is nonblocking and cannot affect trading rules.
    """
    if not getattr(cfg, "BRIEF_LEVEL_WATCH_ENABLED", True):
        return
    for symbol in cfg.PAIRS:
        try:
            snapshot = levels.briefing_levels_snapshot(symbol, (market or {}).get(symbol) or {}, max_each=2)
            recorded = briefing_level_watch.register_briefing(session_id, symbol, snapshot)
            if recorded:
                log.info("BRIEF_LEVEL_WATCH_REGISTERED pair=%s count=%s session=%s",
                         symbol, recorded, session_id)
        except Exception:
            log.exception("BRIEF_LEVEL_WATCH_REGISTER_FAILED pair=%s", symbol)


async def _observe_and_send_brief_levels(app: Application, chat_id: int, market: dict) -> None:
    """Informational H1 follow-ups; separate from trade-score and signal limits."""
    if not getattr(cfg, "BRIEF_LEVEL_WATCH_ENABLED", True):
        return
    per_pair = bool(getattr(cfg, "STAGE91_LEVEL_WATCH_PER_PAIR", True))
    try:
        briefing_level_watch.observe_market(market, settle_minutes=5)
        if per_pair:
            batch = briefing_level_watch.claim_pair_cards(market, limit=7)
        else:
            batch = briefing_level_watch.claim_short_digests(limit=7)
    except Exception:
        log.exception("BRIEF_LEVEL_WATCH_OBSERVE_FAILED")
        return
    if per_pair:
        await _send_level_pair_cards(app, int(chat_id), batch)
        return
    for event in batch:
        try:
            await send(app, int(chat_id), event["report"])
        except Exception:
            log.exception("BRIEF_LEVEL_WATCH_SEND_FAILED event_id=%s", event.get("ids"))
            try:
                briefing_level_watch.ack_digest(event["ids"], sent=False)
            except Exception:
                log.exception("BRIEF_LEVEL_WATCH_CLAIM_RELEASE_FAILED")
        else:
            try:
                briefing_level_watch.ack_digest(event["ids"], sent=True)
            except Exception:
                # An ACK failure can cause retry; keep this auditable in logs.
                log.exception("BRIEF_LEVEL_WATCH_ACK_FAILED event_id=%s", event.get("ids"))



async def _send_level_pair_cards(app: Application, chat_id: int, batch: list[dict]) -> None:
    """Stage91: one Levels card per pair — photo with caption, text if no photo."""
    for card in batch:
        sent = False
        image = card.get("image")
        text = card.get("report") or ""
        if image is not None and getattr(cfg, "STAGE112_WHITE_BRIEFING_IMAGES", True):
            try:
                import white_card
                image = white_card.lighten_only(image)
            except Exception:
                log.exception("STAGE112_LEVEL_CARD_LIGHTEN_FAILED")
        if image is not None:
            try:
                image.seek(0)
                caption = card_caption.fit_lines(text, 1000)
                await app.bot.send_photo(chat_id=int(chat_id), photo=image, caption=caption)
                sent = True
            except Exception:
                log.exception("BRIEF_LEVEL_CARD_PHOTO_FAILED pair=%s", card.get("symbol"))
        if not sent:
            try:
                await send(app, int(chat_id), text)
                sent = True
            except Exception:
                log.exception("BRIEF_LEVEL_WATCH_SEND_FAILED pair=%s ids=%s", card.get("symbol"), card.get("ids"))
        try:
            briefing_level_watch.ack_digest(card["ids"], sent=sent)
        except Exception:
            log.exception("BRIEF_LEVEL_WATCH_ACK_FAILED ids=%s", card.get("ids"))


async def _maybe_send_session_briefing(
    context: ContextTypes.DEFAULT_TYPE,
    state: dict,
    market: dict,
    strength: dict | None = None,
    rank: list | None = None,
) -> bool:
    """One deduplicated session briefing, callable from both scheduler jobs."""
    if not getattr(cfg, "BRIEFING_ENABLED", True):
        return False
    if market_hours.holiday_closed(datetime.now(timezone.utc)):
        return False
    chat_id = state.get("chat_id")
    if not chat_id:
        return False
    strength = strength if strength is not None else currency_strength(h1_series(market), cfg.STRENGTH_LOOKBACK)
    rank = rank if rank is not None else rank_currencies(strength)
    h1 = h1_series(market)
    closed_dt = last_closed_h1_dt(h1)
    empty = bool(rank) and (max(s for _, s in rank) - min(s for _, s in rank) < 1e-12)
    session_only = bool(getattr(cfg, "BRIEFING_SESSION_ONLY", True))
    session_due = briefing.just_opened(
        window_min=int(getattr(cfg, "BRIEFING_OPEN_WINDOW_MIN", 15))
    ) or bool(getattr(cfg, "BRIEFING_SESSION_CATCH_UP", True))
    if session_only:
        iid = briefing.briefing_id() if rank and not empty else ""
    else:
        iid = briefing.issue_id(closed_dt, chat_id) if closed_dt else ""
    log.info(
        "briefing_key=%s pid=%s reason=session_helper h1=%s session_only=%s due=%s empty=%s",
        iid, briefing.instance_id(), closed_dt, session_only, session_due, empty,
    )
    briefing_ok = bool(iid and not empty and rank)
    # A full set of H1 arrays is not sufficient: all seven FX pairs must
    # refer to the SAME closed H1 bar before publishing a strength table.
    strength_check = briefing.briefing_strength_verified.calculate(market)
    if not strength_check.ok:
        log.warning("BRIEFING_STRENGTH_REJECT reason=%s", strength_check.reason)
        return False
    if session_only:
        briefing_ok = briefing_ok and session_due
    else:
        briefing_ok = briefing_ok and closed_dt and briefing.h1_is_current(
            closed_dt, cfg.BRIEFING_OPEN_WINDOW_MIN
        )
    if not briefing_ok:
        return False
    if briefing.issue_sent(state, iid):
        log.info("DUPLICATE_SKIPPED briefing_key=%s pid=%s reason=already_sent", iid, briefing.instance_id())
        return False
    if not briefing.claim_issue(state, iid):
        log.info("DUPLICATE_SKIPPED briefing_key=%s pid=%s reason=claim_failed", iid, briefing.instance_id())
        save_state(state)
        return False
    save_state(state)
    sent_ok = False
    try:
        api_key = env("TWELVE_DATA_API_KEY")
        try:
            dxy = briefing.collect_extras(api_key, h1_dt=closed_dt, market=market)
        except Exception:
            log.exception("DXY сессионного брифинга")
            dxy = None
        try:
            all_events = newsmod.load_events()
            events = briefing.session_events(all_events)
            upcoming_events = briefing.events_until_next_briefing(all_events)
        except Exception:
            log.exception("новости сессионного брифинга")
            events = []
            upcoming_events = []
        # A delayed session delivery must still refer to ONE closed-H1 moment;
        # later M15/M5 candle closes cannot retroactively confirm that H1.
        delivery_market = live_briefing.anchored_market(market, strength_check.last_closed_at)
        delivered = await _send_briefing_sequence(
            context.application, int(chat_id), delivery_market, strength, rank, dxy, events, upcoming_events
        )
        briefing.mark_issue_sent(state, iid, delivered)
        # The single canonical source is a *fully delivered* main briefing.
        # Projection-card levels may have different numbering and must not win a race.
        if delivered >= len(cfg.PAIRS) + 1:
            _register_briefing_level_watch(iid, delivery_market)
        else:
            log.warning('BRIEF_LEVEL_WATCH_NOT_REGISTERED incomplete_delivery=%s', delivered)
        # The rank the user actually saw: verified briefing strength.
        state["last_rank"] = [c for c, _ in rank_currencies(strength_check.scores)]
        state["last_strength_h1"] = closed_dt
        state["last_strength_ts"] = time.time()
        state["last_briefing_id"] = briefing.briefing_id()
        state["last_briefing_sent_ts"] = time.time()
        # Record the *published* baseline only after a complete delivery.
        # A missing verified snapshot must never be replaced by invented zeros.
        try:
            baseline = live_briefing.snapshot(delivery_market, all_events)
            if baseline and baseline.get("session") == briefing.briefing_id():
                state["live_briefing"] = {
                    "session": baseline["session"], "baseline": baseline,
                    "reference": baseline, "last_checked_h1": baseline["h1_close"],
                    "last_sent_h1": "", "last_report_ts": 0,
                }
            else:
                log.warning("LIVE_BRIEFING_BASELINE_UNAVAILABLE")
        except Exception:
            log.exception("LIVE_BRIEFING_BASELINE_FAILED")
        if closed_dt:
            SENT_H1.add(closed_dt)
        sent_ok = True
        log.info("брифинг отправлен issue=%s parts=%s", iid, delivered)
    except Exception:
        log.exception("отправка сессионного брифинга")
        briefing.release_issue(state, iid)
    if not sent_ok:
        briefing.release_issue(state, iid)
    save_state(state)
    return sent_ok


async def _maybe_send_live_briefing(
    context: ContextTypes.DEFAULT_TYPE, state: dict, market: dict,
) -> bool:
    """Per closed-H1 recheck; side flips require the existing briefing consensus.

    Never changes trade decisions, even when an old priority is cancelled.
    """
    if not getattr(cfg, "LIVE_BRIEFING_ENABLED", True):
        return False
    if market_hours.holiday_closed(datetime.now(timezone.utc)):
        return False
    chat_id = state.get("chat_id")
    if not chat_id or not market_coverage(market)["complete"]:
        return False
    session_id = briefing.briefing_id()
    box = state.get("live_briefing") or {}
    if box.get("session") != session_id:
        # Session must have a published baseline before we claim a change.
        return False
    previous = box.get("reference")
    if not previous:
        return False
    # Cheap first-stage check: do not run the heavy briefing modules every minute.
    check = briefing.briefing_strength_verified.calculate(market)
    if not check.ok or not check.last_closed_at:
        log.info("LIVE_BRIEFING_H1_REJECT reason=%s", check.reason)
        return False
    closed_iso = check.last_closed_at.isoformat()
    if closed_iso <= str(box.get("last_checked_h1") or ""):
        return False
    try:
        all_events = newsmod.load_events()
    except Exception:
        log.exception("LIVE_BRIEFING_CALENDAR_UNAVAILABLE")
        all_events = []
    current = live_briefing.snapshot(market, all_events)
    if not current or current.get("session") != session_id:
        return False
    change = live_briefing.changes(previous, current)
    box["last_checked_h1"] = closed_iso
    if change is None:
        state["live_briefing"] = box
        save_state(state)
        return False
    # Strict once per new H1, plus rate limiting for non-critical revisions.
    if box.get("last_sent_h1") == closed_iso:
        return False
    interval = max(0, int(getattr(cfg, "LIVE_BRIEFING_MIN_REPORT_INTERVAL_MINUTES", 60))) * 60
    now_ts = time.time()
    urgent = change["severity"] == "REVERSAL" or (
        getattr(cfg, "STAGE79_LIVE_LEADER_LOST_URGENT", True) and bool(change.get("leader_invalidated")))
    if (not urgent
            and now_ts - float(box.get("last_report_ts") or 0) < interval):
        state["live_briefing"] = box
        save_state(state)
        return False
    # Use the same as-of-H1 basket for the summary, all renewed pair cards,
    # and revised Echo/Pivot/ZigZag images, even if fetch occurred 30m later.
    # Multiple Railway jobs may reach this H1 together. Reuse the existing
    # cross-process SQLite issue claim; the state-only last_sent_h1 is NOT an
    # atomic deduplication barrier. Never claim before a material revision.
    iid = f"live_briefing:{session_id}:{closed_iso}"
    if not briefing.claim_issue(state, iid):
        log.info("LIVE_BRIEFING_DUPLICATE_H1 session=%s h1=%s", session_id, closed_iso)
        return False
    box = state.get("live_briefing") or box
    # Another job could have advanced this session while we computed the
    # snapshot; do not emit a historical revision after a newer one.
    if (box.get('session') != session_id
            or str(box.get('last_sent_h1') or '') >= closed_iso
            or (box.get('reference') or {}).get('h1_close') != previous.get('h1_close')):
        briefing.release_issue(state, iid)
        return False
    delivery_market = live_briefing.anchored_market(market, check.last_closed_at)
    text_report = live_briefing.report(previous, current, change, all_events)
    try:
        await _send_parts(context.application, int(chat_id), text_report)
    except Exception:
        briefing.release_issue(state, iid)
        raise
    # A successful Telegram report advances the durable comparison point.
    box.update({"reference": current, "last_sent_h1": closed_iso, "last_report_ts": time.time()})
    history = list(box.get("history") or [])
    history.append({"h1_close": closed_iso, "severity": change["severity"],
                    "pairs": change["pairs"], "previous_h1": previous["h1_close"]})
    box["history"] = history[-24:]
    state["live_briefing"] = box
    save_state(state)
    briefing.mark_issue_sent(state, iid, parts=1)
    if getattr(cfg, "LIVE_BRIEFING_SEND_FULL", True):
        try:
            api_key = env("TWELVE_DATA_API_KEY")
            dxy = briefing.collect_extras(api_key, h1_dt=last_closed_h1_dt(h1_series(delivery_market)), market=delivery_market)
            strength = currency_strength(h1_series(delivery_market), cfg.STRENGTH_LOOKBACK)
            rank = rank_currencies(strength)
            upcoming = briefing.events_until_next_briefing(all_events)
            await _send_briefing_sequence(context.application, int(chat_id), delivery_market, strength, rank,
                                          dxy, briefing.session_events(all_events), upcoming)
        except Exception:
            log.exception("LIVE_BRIEFING_FULL_SEND_FAILED")
            try:
                await _send_parts(context.application, int(chat_id),
                                  "⚠️ Краткий пересмотр доставлен, но полный обновлённый брифинг не отправлен. "
                                  "Для проверки текущей картины: /briefing_full")
            except Exception:
                log.exception("LIVE_BRIEFING_FULL_FALLBACK_FAILED")
    if (getattr(cfg, "LIVE_BRIEFING_SEND_PROJECTIONS", True)
            and getattr(cfg, "SESSION_PROJECTIONS_ENABLED", True)):
        try:
            for bundle in session_projection_reports.pending_report_bundles(
                    delivery_market, all_events, state,
                    force_symbols=set(change["pairs"]), revision_id=closed_iso):
                try:
                    img = bundle.get("image")
                    if img is None:
                        raise ValueError("нет объединённой картинки")
                    img.seek(0)
                    caption = ("🔄 H1 · ПЕРЕСМОТР\n"
                               + localize_telegram(bundle["caption"]))
                    # Stage47: whole lines, UTF-16, the «не торговый сигнал»
                    # disclaimer at the END is kept (the old loop cut it off).
                    caption = card_caption.fit_lines(caption, 1000, keep_first=2)
                    await context.application.bot.send_photo(
                        chat_id=int(chat_id), photo=img, caption=caption)
                    session_projection_reports.mark_delivered(state, bundle["key"])
                    save_state(state)
                except Exception:
                    log.exception("LIVE_BRIEFING_REVISED_PROJECTION_FAILED pair=%s", bundle.get("symbol"))
                    try:
                        await _send_parts(context.application, int(chat_id),
                                          "⚠️ Обновлённая картинка " + str(bundle.get("symbol"))
                                          + " не доставлена. Базовый отчёт выше остаётся актуальным.")
                    except Exception:
                        log.exception("LIVE_BRIEFING_REVISED_PROJECTION_FALLBACK_FAILED")
        except Exception:
            log.exception("LIVE_BRIEFING_PROJECTIONS_FAILED")
    log.info("LIVE_BRIEFING_SENT session=%s h1=%s pairs=%s severity=%s",
             session_id, closed_iso, change["pairs"], change["severity"])
    return True


class ScanStats:
    def __init__(self) -> None:
        self.ran = 0
        self.failed = 0
        self.failed_names: list[str] = []

    def note_run(self, name: str) -> None:
        self.ran += 1

    def note_fail(self, name: str) -> None:
        self.failed += 1
        self.failed_names.append(name)

    def abort_delivery(self) -> bool:
        if self.ran <= 0:
            return False
        ratio = self.failed / self.ran
        limit = float(getattr(cfg, "SCAN_FAIL_ABORT_RATIO", 0.35))
        if ratio >= limit:
            log.error(
                "SCAN_ABORT_DELIVERY failed=%s/%s ratio=%.2f modules=%s",
                self.failed, self.ran, ratio, ",".join(self.failed_names),
            )
            return True
        if self.failed:
            log.warning(
                "SCAN_PARTIAL failed=%s/%s modules=%s",
                self.failed, self.ran, ",".join(self.failed_names),
            )
        return False


def _source_image_raw(text: str, source_text: str):
    """Единая точка картинки. Ключ всегда исходный source_text, не подпись с CPI.
    Возвращает (модуль, картинка)."""
    try:
        # Stage29D: source identity wins over displayed/allied module headers.
        if patterns is not None and "🧩 ПАТТЕРН ПОДТВЕРЖДЁН" in source_text:
            return "patterns", patterns.image_for_alert(source_text)
        if "⚖️ ДИСБАЛАНС ПОДТВЕРЖДЁН" in text:
            return "disbalance", disbalance.image_for_alert(source_text)
        if "⚖️ BPR — BALANCED PRICE RANGE" in text:
            return "bpr", bpr.image_for_alert(source_text)
        if "🔄 QUASIMODO — QM" in text:
            return "quasimodo", quasimodo_engine.image_for_alert(source_text)
        if "🏹🎯 KILLER" in source_text:
            return "killer", killer_engine.image_for_alert(source_text)
        if "IMBALANCE —" in text:
            return "imbalance", imbalance.image_for_alert(source_text)
        if "↕️ ZIGZAG —" in text:
            return "zigzag", zigzag_scanner.image_for_alert(source_text)
        if "🎯 AMD / POWER OF THREE" in text:
            return "amd", amd_power_of_three.image_for_alert(source_text)
        if "📅 РИТМ НЕДЕЛИ — КОНТЕКСТ" in text:
            return "weekly_rhythm", weekly_rhythm_context.image_for_alert(source_text)
        if "🕯 CRT — CANDLE RANGE THEORY" in text:
            return "crt", crt_candle_range.image_for_alert(source_text)
        if "📐 РЕАКЦИЯ ОТ СЕТКИ ФИБОНАЧЧИ" in text:
            return "fibonacci", fibonacci_grid.image_for_alert(source_text)
        if "🎯 ATS REVERSAL POINT" in text:
            return "ats", ats_reversal_point.image_for_alert(source_text)
        if "🧬 FIB + SMC —" in text:
            return "fib_smc", fib_smc.image_for_alert(source_text)
        if "🎯 POC —" in text:
            return "poc", poc_profile.image_for_alert(source_text)
        if "🧱 РЕТЕСТ ORDER BLOCK" in text:
            return "order_block", order_block.image_for_alert(source_text)
        if "🔄 BREAKER BLOCK ПОДТВЕРЖДЁН" in text:
            return "breaker", breaker_block.image_for_alert(source_text)
        if "ICT SILVER BULLET" in text:
            return "silver_bullet", silver_bullet_ict.image_for_alert(source_text)
        if "🏦 SMART MONEY 62-26" in text:
            return "smart_money_62_26", smart_money_62_26.image_for_alert(source_text)
        if "СНЯТИЕ ЛИКВИДНОСТИ" in text.upper():
            return "liquidity_sweep", liquidity_sweep.image_for_alert(source_text)
        if "🔄 СТРУКТУРНЫЙ РЕТЕСТ ПОДТВЕРЖДЁН" in text and getattr(cfg, "STAGE120_RETEST_IMAGE_ROUTE", True):
            # Stage120: в карточке есть «Пробитый уровень BOS» — слово «уровень» отсекало
            # её в ветке ниже, и «Ретест» уходил без картинки.
            return "retest", retest_confirmation.image_for_alert(source_text)
        if "РЕТЕСТ" in text.upper() and "ORDER BLOCK" not in text.upper() and "УРОВЕНЬ" not in text.upper() and "УРОВНЯ" not in text.upper():
            return "retest", retest_confirmation.image_for_alert(source_text)
        if "⛓️ CHAIN ENTRY" in text:
            return "chain_entries", chain_entries.image_for_alert(source_text)
        if ("📅 ПРОБОЙ PDH" in text or "📅 ПРОБОЙ PDL" in text or
                "📅 СНЯТИЕ PDH И ВОЗВРАТ" in text or "📅 СНЯТИЕ PDL И ВОЗВРАТ" in text):
            return "daily_high_low", daily_high_low.image_for_alert(source_text)
        if "📦 ВЫХОД ИЗ ЗОНЫ КОНСОЛИДАЦИИ" in text:
            return "consolidation", consolidation_zone.image_for_alert(source_text)
        if "🚀 ВЫХОД ИЗ ФАЗЫ" in text or "📦 ФАЗА " in text:
            return "accumulation_distribution", accumulation_distribution.image_for_alert(source_text)
        if any(tag in text for tag in (
            "📍 СИЛЬНЫЙ УРОВЕНЬ", "↘️ ОТБОЙ ОТ СОПРОТИВЛЕНИЯ",
            "↗️ ОТБОЙ ОТ ПОДДЕРЖКИ", "⚡ ПРОБОЙ УРОВНЯ",
            "📌 УДЕРЖАНИЕ ПОДТВЕРЖДЕНО", "↘️ ЛОЖНЫЙ ПРОБОЙ СОПРОТИВЛЕНИЯ",
            "↗️ ЛОЖНЫЙ ПРОБОЙ ПОДДЕРЖКИ", "🔄 РЕТТЕСТ УРОВНЯ", "🔄 РЕТЕСТ УРОВНЯ",
            "🔄 СМЕНА РОЛИ УРОВНЯ", "❌ УРОВЕНЬ НЕДЕЙСТВИТЕЛЕН",
        )):
            return "levels", levels.image_for_alert(source_text)
    except Exception:
        log.exception("Подготовка изображения карточки")
    return "", None


def _white(module: str, image, text: str, *, info: bool = False):
    """Stage112: белая карточка (крупный текст на картинке); ошибка → прежняя картинка.
    Stage113: info=True — поток аналитики, плашка «АНАЛИТИКА», а не «ПОКУПКА/ПРОДАЖА»."""
    if image is None:
        return None
    try:
        import white_card
        return white_card.apply(module, image, text, info=info)
    except Exception:
        log.exception("STAGE112_WHITE_CARD_FAILED module=%s", module)
        return image


def _source_image_for(text: str, source_text: str, *, info: bool = False):
    module, image = _source_image_raw(text, source_text)
    return _white(module, image, source_text, info=info)



async def _send_parts_reply(app: Application, chat_id: int, text: str, reply_to: int) -> bool:
    """Stage44/46: full card as a reply to its photo, so text and chart stay linked.

    Returns True when every part reached Telegram (as a reply, or — when the
    reply itself is refused — as a plain message right after the photo)."""
    from telegram import ReplyParameters
    text = localize_telegram(text)
    ok = True
    for part in briefing.split_telegram(text):
        try:
            msg = await app.bot.send_message(
                chat_id=int(chat_id), text=part,
                reply_parameters=ReplyParameters(message_id=int(reply_to),
                                                 allow_sending_without_reply=True))
            log.info("telegram_message_id=%s reply_to=%s pid=%s",
                     getattr(msg, "message_id", None), reply_to, briefing.instance_id())
        except TypeError:
            # Test doubles / older clients without reply_parameters.
            await send(app, int(chat_id), part)
        except Exception:
            # The photo is already in the chat: never let a failed reply make
            # the whole card look undelivered (that would resend the photo).
            log.exception("CARD_REPLY_FAILED reply_to=%s", reply_to)
            try:
                await send(app, int(chat_id), part)
            except Exception:
                log.exception("CARD_REPLY_FALLBACK_FAILED reply_to=%s", reply_to)
                ok = False
    return ok


async def _send_card_parts(app: Application, chat_id: int, text: str, *, already_visible: bool = False) -> None:
    """Stage79 (F79-1): a trade card counts as delivered once the user can see it.

    With Stage78 a failed send leaves the card in the outbox and the next scan
    sends it again. If part 1 (or the photo) already reached the chat and only
    a later part failed, that retry duplicated the visible signal. Now only a
    failure BEFORE anything is visible propagates; later parts are logged.
    """
    if not getattr(cfg, "STAGE79_CARD_PARTIAL_IS_DELIVERED", True):
        await _send_parts(app, chat_id, text)
        return
    text = localize_telegram(text)
    for i, part in enumerate(briefing.split_telegram(text)):
        if i == 0 and not already_visible:
            await send(app, chat_id, part)
            continue
        try:
            await send(app, chat_id, part)
        except Exception:
            log.exception("CARD_TAIL_PART_FAILED part=%d visible_already=True", i + 1)


def _thread_enabled() -> bool:
    return bool(getattr(cfg, "STAGE46_ONE_THREAD", True))


async def _photo_with_text(app: Application, chat_id: int, image, display_text: str, stub: str,
                           companion_text: str | None = None) -> bool:
    """One photo + its card.

    Stage46 (one signal = one thread): photo with a short decision caption and
    ONE reply carrying the details not already in the caption plus the
    Navigator escort. Returns True when ``companion_text`` was delivered inside
    that reply (the caller then skips the separate Navigator message)."""
    image.seek(0)
    nav_display = localize_telegram(companion_text) if companion_text else None
    # Telegram counts UTF-16 units, not Python codepoints (emoji = 2 units).
    if nav_display is None and briefing_delivery._telegram_len(display_text) <= 1000:
        await app.bot.send_photo(chat_id=int(chat_id), photo=image, caption=display_text)
        return False
    if nav_display is None and getattr(cfg, "STAGE110_ZIGZAG_ONE_MESSAGE", True):
        try:
            single = card_caption.build_zigzag_single(display_text)
        except Exception:
            single = None
            log.exception("STAGE110_ZIGZAG_SINGLE_FAILED")
        if single:
            await app.bot.send_photo(chat_id=int(chat_id), photo=image, caption=single[0])
            log.info("CARD_PHOTO_SINGLE source=zigzag len=%d dropped=%s",
                     briefing_delivery._telegram_len(single[0]), single[1])
            return False
    caption = reply = None
    if _thread_enabled():
        try:
            built = card_caption.build_thread(display_text, nav_display)
            if built:
                caption, reply = built
        except Exception:
            log.exception("STAGE46_THREAD_BUILD_FAILED")
    if caption is None and getattr(cfg, "STAGE44_COMPACT_PHOTO_CAPTION", True):
        try:
            caption = card_caption.compact_caption(display_text)
        except Exception:
            log.exception("STAGE44_COMPACT_CAPTION_FAILED")
    if reply is None:
        reply = display_text + (("\n\n" + nav_display) if nav_display else "")
    message = await app.bot.send_photo(chat_id=int(chat_id), photo=image, caption=caption or stub)
    mid = getattr(message, "message_id", None)
    log.info("CARD_PHOTO_SPLIT len=%d compact=%s thread=%s navigator_inline=%s reply_to=%s",
             briefing_delivery._telegram_len(display_text), bool(caption), _thread_enabled(),
             bool(nav_display), mid)
    if mid is not None and getattr(cfg, "STAGE44_DETAILS_AS_REPLY", True):
        delivered = await _send_parts_reply(app, int(chat_id), reply, int(mid))
    else:
        await _send_card_parts(app, int(chat_id), reply, already_visible=True)
        delivered = True
    return bool(nav_display) and delivered


async def _deliver_trade_card(app: Application, chat_id: int, text: str, image=None,
                              companion_text: str | None = None) -> bool:
    """Единственный выход торговой карточки в Telegram.

    Stage46: when ``companion_text`` (the frozen Navigator card) is given, it is
    delivered in the same thread. Returns True in that case."""
    display_text = format_trade_card(localize_telegram(text))
    if image is not None:
        return await _photo_with_text(app, chat_id, image, display_text,
                                      "📊 Сценарий подтверждён · полный разбор ответом на это фото",
                                      companion_text=companion_text)
    if companion_text:
        await _send_card_parts(app, int(chat_id), display_text.rstrip() + "\n\n"
                               + localize_telegram(companion_text))
        return True
    await _send_card_parts(app, int(chat_id), display_text)
    return False


async def _deliver_trade_card_isolated(app: Application, chat_id: int, text: str, image=None,
                                       companion_text: str | None = None) -> tuple[bool, bool]:
    """Stage78 (F78-1): one failed Telegram send must not abort the whole scan.

    Returns (delivered, navigator_inline). On failure the card stays in the
    durable source outbox (enqueued before the send) and is re-arbitrated by
    the next scan through the same gates; other pairs, Navigator lifecycle
    and session projections of THIS scan still run.
    """
    try:
        inline = await _deliver_trade_card(app, chat_id, text, image, companion_text=companion_text)
        return True, bool(inline)
    except Exception:
        log.exception("TRADE_CARD_SEND_FAILED pair=%s source=%s retry=outbox",
                      _alert_pair(text), signal_context.source_name(text))
        return False, False


def _m15_entry_outbox_fresh(state: dict, now: float) -> list[dict]:
    ttl = max(60, int(getattr(cfg, "STAGE78_M15_ENTRY_RETRY_TTL_SECONDS", 600)))
    fresh = []
    for item in state.get("m15_entry_outbox") or []:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"]:
            continue
        try:
            age = now - float(item.get("saved_at") or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 <= age <= ttl:
            fresh.append(item)
        else:
            log.warning("M15_ENTRY_RETRY_DISCARDED reason=stale age_s=%.0f", age)
    return fresh


async def _deliver_m15_entries(app: Application, chat_id: int, state: dict, texts: list[str],
                               now: float | None = None) -> int:
    """Stage78 (F78-4): pattern_entry_m15.process() resolves its watches BEFORE
    the caller sends. A Telegram error lost the ENTRY/CANCEL message for good.
    Failed and not-yet-tried messages wait in state for one more attempt
    (TTL STAGE78_M15_ENTRY_RETRY_TTL_SECONDS); order is preserved."""
    now = time.time() if now is None else now
    queue = _m15_entry_outbox_fresh(state, now)
    known = {item["text"] for item in queue}
    for text in texts or []:
        if text and text not in known:
            queue.append({"text": text, "saved_at": now})
            known.add(text)
    sent = 0
    while queue:
        try:
            await _send_parts(app, int(chat_id), queue[0]["text"])
        except Exception:
            log.exception("M15_ENTRY_SEND_FAILED pending=%d retry=next_scan", len(queue))
            break
        queue.pop(0)
        sent += 1
    state["m15_entry_outbox"] = queue[-20:]
    save_state(state)
    return sent


async def cmd_h4sweep(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage92: /h4sweep — журнал модуля H4 Open Sweep."""
    await update.message.reply_text(h4_open_sweep.stats_text()[:3900])


def _h4_backtest_series() -> dict[str, dict[str, list[Candle]]]:
    """Read-only: deep M15/H1/H4 for all pairs (shared by Sweep and Drive)."""
    api_key = env("TWELVE_DATA_API_KEY")
    series: dict[str, dict[str, list[Candle]]] = {s: {} for s in cfg.PAIRS}
    sizes = {"M15": ("15min", int(getattr(cfg, "H4OS_BACKTEST_M15_BARS", 5000))),
             "H1": ("1h", 1500), "H4": ("4h", 400)}
    for tf_key, (api, size) in sizes.items():
        data = _request_series(",".join(cfg.PAIRS), {"key": tf_key, "api": api, "candles": size}, api_key)
        for symbol, candles in _extract_pairs(data).items():
            series[symbol][tf_key] = market_hours.drop_weekend_bars(candles, tf_key)
        time.sleep(cfg.REQUEST_PAUSE_SEC)
    return series


def _h4_backtest_rows(module) -> tuple[str, bytes]:
    """Run one H4-open module (same code as live) over the deep history."""
    rows = []
    # Stage106: D1 берётся из живого кэша — вендор лишний раз не запрашивается.
    cached = _cached_market_snapshot() if getattr(module, "BACKTEST_WANTS_D1", False) else None
    for symbol, by in _h4_backtest_series().items():
        m15 = closed_candles(by.get("M15") or [], 15)
        if len(m15) < 200:
            continue
        extra = [] if cached is None else [closed_candles((cached.get(symbol) or {}).get("D1") or [], 1440)]
        rows += module.backtest(symbol, m15, closed_candles(by.get("H1") or [], 60),
                                closed_candles(by.get("H4") or [], 240), *extra)
    return module.backtest_report(rows), module.backtest_csv(rows)


def _h4sweep_backtest_run() -> tuple[str, bytes]:
    return _h4_backtest_rows(h4_open_sweep)


async def cmd_h4sweep_backtest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage92: /h4sweep_backtest — бэктест H4 Open Sweep на ~50 днях M15."""
    await update.message.reply_text("H4 Open Sweep: загружаю историю M15 и считаю, 1–2 минуты…")
    try:
        text, payload = await asyncio.to_thread(_h4sweep_backtest_run)
    except Exception:
        log.exception("H4OS_BACKTEST_FAILED")
        await update.message.reply_text("Бэктест не получился — подробности в логах Railway (H4OS_BACKTEST_FAILED).")
        return
    await update.message.reply_text(text[:3900])
    import io as _io
    doc = _io.BytesIO(payload)
    doc.name = "h4_open_sweep_backtest_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M") + ".csv"
    await update.message.reply_document(document=doc, filename=doc.name, caption="Все сетапы с исходами")


def _navigator_conflict_note(event: dict | None) -> str:
    """Stage107: карточка входа предупреждает о встречном маршруте Навигатора."""
    if not event:
        return ""
    try:
        route = (signal_navigator._load().get("active") or {}).get(event["symbol"]) or {}
    except Exception:
        log.exception("NAVIGATOR_CONFLICT_NOTE_FAILED")
        return ""
    if route.get("status") != "ACTIVE" or route.get("side") in (None, "", event["side"]):
        return ""
    side = "ПОКУПКУ" if route["side"] == "LONG" else "ПРОДАЖУ"
    return f"\n⚠️ Навигатор сейчас ведёт {side} по этой паре"


async def _follow_module_trades(app: Application, chat_id: int, market: dict) -> None:
    """Stage107: сопровождение открытых сделок без новых входов (праздник или
    неполная корзина). Раньше без одной пары молчали TP и стопы всех семи."""
    for enabled, deliver in (("H4_OPEN_SWEEP_ENABLED", _deliver_h4_open_sweep),
                             ("H4_OPEN_DRIVE_ENABLED", _deliver_h4_open_drive),
                             ("RB_ENABLED", _deliver_rejection_block),
                             ("ICT_MODELS_ENABLED", _deliver_ict_models)):
        if getattr(cfg, enabled, True):
            try:
                await deliver(app, int(chat_id), market, entries=False)
            except Exception:
                log.exception("MODULE_FOLLOWUPS_FAILED module=%s", enabled)


async def _send_holiday_notice(app: Application, chat_id: int, state: dict, now: datetime) -> None:
    """Одно сообщение на праздник: почему бот молчит."""
    window = market_hours.holiday_window(now)
    if not window or state.get("holiday_notice") == window[1].date().isoformat():
        return
    try:
        await _send_parts(app, int(chat_id), "🎄 ПРАЗДНИК · РЫНОК ЗАКРЫТ\nБрифинги и новые входы на паузе. "
                          "Открытые сделки закрой или проверь по расписанию брокера.")
    except Exception:
        log.exception("HOLIDAY_NOTICE_FAILED")
        return
    state["holiday_notice"] = window[1].date().isoformat()
    save_state(state)


async def _deliver_h4_open_sweep(app: Application, chat_id: int, market: dict, *, entries: bool = True) -> int:
    """Stage92: H4 Open Sweep is an M15-entry module with a 2-hour window.
    The unified admission holds M15 cards until the next CLOSED H1 (up to
    45 min) - that would deliver a stale entry. The module applies its own
    H1 trend, news, stop-size and anti-late filters, so its cards go straight
    out (like Stage45 M15 entries). Undelivered cards stay pending in the
    module and are retried on the next scan until H4OS_MAX_LATE_MINUTES."""
    try:
        events = newsmod.load_events()
        news_ok = newsmod.calendar_status() in ("live", "cache")
    except Exception:
        log.exception("H4OS_NEWS_UNAVAILABLE")
        events, news_ok = [], False
    sent = 0
    for text in (h4_open_sweep.process_market(market, events, news_ok=news_ok) if entries else []):
        image = _white("h4_open_sweep", h4_open_sweep.image_for_alert(text), text)
        event = entry_modules.entry_event(h4_open_sweep, text)
        display = localize_telegram(text) + _navigator_conflict_note(event)
        try:
            if image is not None:
                await _photo_with_text(app, chat_id, image, display,
                                       h4_open_sweep.HEADER + " · разбор ответом на это фото")
            else:
                await _send_parts(app, int(chat_id), display)
        except Exception:
            log.exception("H4OS_SEND_FAILED retry=next_scan")
            break
        h4_open_sweep.mark_delivered(text)
        entry_modules.journal_entry(h4_open_sweep, event, market)
        sent += 1
    for fid, text in h4_open_sweep.followups(market):
        try:
            await _send_parts(app, int(chat_id), localize_telegram(text))
        except Exception:
            log.exception("H4OS_FOLLOWUP_SEND_FAILED retry=next_scan")
            break
        h4_open_sweep.mark_followup_delivered(fid)
    return sent


async def _deliver_rejection_block(app: Application, chat_id: int, market: dict, *, entries: bool = True) -> int:
    """Дневной блок отказа: карточки с картинками (план / цена в блоке / вход)
    уходят сразу, как у H4 Open Sweep; неотправленные повторяются на следующем скане.
    Модуль только предупреждает и не входит в семьи KILLER."""
    try:
        events = newsmod.load_events()
        news_ok = newsmod.calendar_status() in ("live", "cache")
    except Exception:
        log.exception("RB_NEWS_UNAVAILABLE")
        events, news_ok = [], False
    sent = 0
    for text in (rejection_block_d1.process_market(market, events, news_ok=news_ok) if entries else []):
        image = rejection_block_d1.image_for_alert(text)
        event = entry_modules.entry_event(rejection_block_d1, text)
        display = localize_telegram(text) + _navigator_conflict_note(event)
        try:
            if image is not None:
                await _photo_with_text(app, chat_id, image, display,
                                       rejection_block_d1.HEADER + " · разбор ответом на это фото")
            else:
                await _send_parts(app, int(chat_id), display)
        except Exception:
            log.exception("RB_SEND_FAILED retry=next_scan")
            break
        rejection_block_d1.mark_delivered(text)
        entry_modules.journal_entry(rejection_block_d1, event, market)
        sent += 1
    for fid, text in rejection_block_d1.followups(market):
        try:
            await _send_parts(app, int(chat_id), localize_telegram(text))
        except Exception:
            log.exception("RB_FOLLOWUP_SEND_FAILED retry=next_scan")
            break
        rejection_block_d1.mark_followup_delivered(fid)
    return sent


async def _deliver_ict_models(app: Application, chat_id: int, market: dict, *, entries: bool = True) -> int:
    """Stage105: 4 модели ICT — «ждём откат» и вход с картинкой сразу, как H4 Open
    Sweep. Неотправленные карточки остаются в модуле до следующего скана."""
    try:
        events = newsmod.load_events()
        news_ok = newsmod.calendar_status() in ("live", "cache")
    except Exception:
        log.exception("ICT4_NEWS_UNAVAILABLE")
        events, news_ok = [], False
    sent = 0
    texts = (await asyncio.to_thread(ict_entry_models.process_market, market, events, news_ok=news_ok)
             if entries else [])
    for text in texts:
        image = await asyncio.to_thread(ict_entry_models.image_for_alert, text)
        event = entry_modules.entry_event(ict_entry_models, text)
        display = localize_telegram(text) + _navigator_conflict_note(event)
        try:
            if image is not None:
                await _photo_with_text(app, chat_id, image, display,
                                       ict_entry_models.HEADER + " · разбор ответом на это фото")
            else:
                await _send_parts(app, int(chat_id), display)
        except Exception:
            log.exception("ICT4_SEND_FAILED retry=next_scan")
            break
        ict_entry_models.mark_delivered(text)
        entry_modules.journal_entry(ict_entry_models, event, market)
        sent += 1
    for fid, text in ict_entry_models.followups(market):
        try:
            await _send_parts(app, int(chat_id), localize_telegram(text))
        except Exception:
            log.exception("ICT4_FOLLOWUP_SEND_FAILED retry=next_scan")
            break
        ict_entry_models.mark_followup_delivered(fid)
    return sent


async def cmd_ict4(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage105: /ict4 — журнал модуля «4 модели ICT»."""
    await update.message.reply_text(ict_entry_models.stats_text()[:3900])


async def cmd_ict4_backtest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage105: /ict4_backtest — те же правила на ~50 днях M15."""
    await update.message.reply_text("4 модели ICT: загружаю историю и считаю, 1–3 минуты…")
    try:
        text, payload = await asyncio.to_thread(_h4_backtest_rows, ict_entry_models)
    except Exception:
        log.exception("ICT4_BACKTEST_FAILED")
        await update.message.reply_text("Бэктест не получился — подробности в логах Railway (ICT4_BACKTEST_FAILED).")
        return
    await update.message.reply_text(text[:3900])
    import io as _io
    doc = _io.BytesIO(payload)
    doc.name = "ict4_backtest_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M") + ".csv"
    await update.message.reply_document(document=doc, filename=doc.name, caption="Все входы с исходами")


async def cmd_rb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/rb — дневные блоки отказа на сегодня по всем парам (из кэша, без запросов)."""
    try:
        events = newsmod.load_events()
    except Exception:
        events = []
    text = await asyncio.to_thread(rejection_block_d1.status_text, _cached_market_snapshot(), events)
    await update.message.reply_text(text[:3900])


async def cmd_rb_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/rb_stats — статистика блока отказа по уже загруженным D1 + живой журнал."""
    text = await asyncio.to_thread(rejection_block_d1.history_stats, _cached_market_snapshot())
    await update.message.reply_text(text[:3900])


async def cmd_h4drive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage93: /h4drive — журнал модуля H4 Open Drive."""
    await update.message.reply_text(h4_open_drive.stats_text()[:3900])


async def cmd_h4drive_backtest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stage93: /h4drive_backtest — бэктест H4 Open Drive на ~50 днях M15."""
    await update.message.reply_text("H4 Open Drive: загружаю историю M15 и считаю, 1–2 минуты…")
    try:
        text, payload = await asyncio.to_thread(_h4_backtest_rows, h4_open_drive)
    except Exception:
        log.exception("H4OD_BACKTEST_FAILED")
        await update.message.reply_text("Бэктест не получился — подробности в логах Railway (H4OD_BACKTEST_FAILED).")
        return
    await update.message.reply_text(text[:3900])
    import io as _io
    doc = _io.BytesIO(payload)
    doc.name = "h4_open_drive_backtest_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M") + ".csv"
    await update.message.reply_document(document=doc, filename=doc.name, caption="Все рывки с исходами")


async def _deliver_h4_open_drive(app: Application, chat_id: int, market: dict, *, entries: bool = True) -> int:
    """Stage93: H4 Open Drive — the pair of H4 Open Sweep. Same delivery path:
    own H1/H4/news/stop/anti-late filters, straight out like Stage45 M15
    entries. ⏳ wait and 🟢/🔴 entry cards come with a chart; ❌/⌛ and trade
    follow-ups are short texts. Undelivered cards are retried next scan."""
    try:
        events = newsmod.load_events()
        news_ok = newsmod.calendar_status() in ("live", "cache")
    except Exception:
        log.exception("H4OD_NEWS_UNAVAILABLE")
        events, news_ok = [], False
    sent = 0
    for text in (h4_open_drive.process_market(market, events, news_ok=news_ok) if entries else []):
        image = _white("h4_open_drive", h4_open_drive.image_for_alert(text), text)
        event = entry_modules.entry_event(h4_open_drive, text)
        display = localize_telegram(text) + _navigator_conflict_note(event)
        try:
            if image is not None:
                await _photo_with_text(app, chat_id, image, display,
                                       h4_open_drive.HEADER + " · разбор ответом на это фото")
            else:
                await _send_parts(app, int(chat_id), display)
        except Exception:
            log.exception("H4OD_SEND_FAILED retry=next_scan")
            break
        h4_open_drive.mark_delivered(text)
        entry_modules.journal_entry(h4_open_drive, event, market)
        sent += 1
    for fid, text in h4_open_drive.followups(market):
        try:
            await _send_parts(app, int(chat_id), localize_telegram(text))
        except Exception:
            log.exception("H4OD_FOLLOWUP_SEND_FAILED retry=next_scan")
            break
        h4_open_drive.mark_followup_delivered(fid)
    return sent


async def _deliver_observation_card(app: Application, chat_id: int, text: str, image=None) -> None:
    """Stage39: observation card as is — no «⚡ РЕШЕНИЕ» trade header."""
    display_text = localize_telegram(text)
    if image is not None:
        await _photo_with_text(app, chat_id, image, display_text,
                               "🔭 KILLER · наблюдение · не вход · разбор ответом на это фото")
        return
    await _send_parts(app, int(chat_id), display_text)


async def _deliver_info_card(app: Application, chat_id: int, text: str, image=None) -> None:
    """Stage41: analytics card (not an order) with its chart when one exists."""
    display_text = localize_telegram(text)
    if image is None:
        await _send_parts(app, int(chat_id), display_text)
        return
    await _photo_with_text(app, chat_id, image, display_text,
                           "📖 Аналитика · не торговый сигнал · разбор ответом на это фото")


# Stage41: sources that always have their own chart; a card without one is logged.
_CHART_SOURCES = {"imbalance", "disbalance", "bpr", "quasimodo_engine", "zigzag_scanner",
                  "order_block", "breaker_block", "liquidity_sweep", "levels", "patterns",
                  "crt_candle_range", "fib_smc", "poc_profile", "smart_money_62_26"}


def _log_missing_image(text: str, path: str) -> None:
    try:
        source = signal_release_guard.infer_source(text) or ""
    except Exception:
        source = ""
    if source in _CHART_SOURCES:
        log.warning("ALERT_IMAGE_MISSING source=%s path=%s pair=%s", source, path, _alert_pair(text))


def _source_event_id(text: str) -> str:
    """Stable routing identity. Module-specific IDs win over mutable message text."""
    if "📦 ВЫХОД ИЗ ЗОНЫ КОНСОЛИДАЦИИ" in (text or ""):
        try:
            event_id = consolidation_zone.event_id_for_alert(text)
            if event_id:
                return event_id
        except Exception:
            log.exception("CONSOLIDATION_EVENT_ID_FAILED")
    if "↕️ ZIGZAG —" in (text or ""):
        try:
            event_id = zigzag_scanner.event_id_for_alert(text)
            if event_id:
                return event_id
        except Exception:
            log.exception("ZIGZAG_EVENT_ID_FAILED")
    if "🏹🎯 KILLER" in (text or ""):
        try:
            event_id = killer_engine.event_id_for_alert(text)
            if event_id:
                return event_id
        except Exception:
            log.exception("KILLER_EVENT_ID_FAILED")
    return signal_context.event_fingerprint(text)


def _event_already_delivered(state: dict, event_id: str) -> bool:
    return bool(event_id and event_id in (state.get("delivered_event_ids") or {}))


def _mark_event_delivered(state: dict, event_id: str) -> None:
    if not event_id:
        return
    registry = state.setdefault("delivered_event_ids", {})
    registry[event_id] = time.time()
    # Bounded durable registry: enough history to survive restarts without state growth.
    if len(registry) > 1200:
        keep = sorted(registry.items(), key=lambda kv: kv[1])[-900:]
        state["delivered_event_ids"] = dict(keep)


def _enqueue_source(state: dict, text: str, source: str = "") -> None:
    """Durable source-card outbox: persist before Telegram I/O, remove only after success."""
    if not text:
        return
    outbox = state.setdefault("source_outbox", [])
    if not any(item.get("text") == text for item in outbox if isinstance(item, dict)):
        outbox.append({"text": text, "source": source, "saved_at": time.time()})
    state["source_outbox"] = outbox[-60:]


def _ack_source(state: dict, text: str) -> None:
    state["source_outbox"] = [item for item in state.get("source_outbox", [])
                              if not isinstance(item, dict) or item.get("text") != text]


async def _flush_source_outbox(app: Application, chat_id: int, state: dict) -> None:
    """Legacy API: intentionally never sends a trade without fresh re-arbitration.

    Live retries are merged into the next market scan BEFORE Master, H1 and
    trap gates. Calling this old helper directly is always fail-closed.
    """
    log.warning("UNIFIED_OUTBOX_DIRECT_FLUSH_BLOCKED")


def _navigator_key(text: str, event_id: str = "") -> str:
    return f"NAV:{event_id}" if event_id else hashlib.sha256(text.encode()).hexdigest()[:24]


def _mark_navigator_inline_delivered(state: dict, text: str, event_id: str = "") -> None:
    """Stage46: Navigator went out inside the signal thread — same bookkeeping
    as _flush_navigator_outbox after a successful send, without a 2nd message."""
    signal_navigator.mark_delivered(text)
    registry = state.setdefault("navigator_event_ids", {})
    registry[_navigator_key(text, event_id)] = time.time()
    if len(registry) > 1200:
        state["navigator_event_ids"] = dict(sorted(registry.items(), key=lambda kv: kv[1])[-900:])


def _enqueue_navigator(state: dict, text: str, event_id: str = "") -> None:
    """One Navigator launch per source market event, with durable retry semantics."""
    if not text:
        return
    nav_key = _navigator_key(text, event_id)
    if nav_key in (state.get("navigator_event_ids") or {}):
        return
    outbox = state.setdefault("navigator_outbox", [])
    if not any((item.get("event_id") == nav_key or item.get("text") == text)
               for item in outbox if isinstance(item, dict)):
        outbox.append({"text": text, "event_id": nav_key, "saved_at": time.time()})
    state["navigator_outbox"] = outbox[-30:]


async def _flush_navigator_outbox(app: Application, chat_id: int, state: dict, market: dict | None = None) -> None:
    """Deliver only fresh Navigator companions; never revive stale entries."""
    outbox = state.setdefault("navigator_outbox", [])
    while outbox:
        item = outbox[0]
        text = item.get("text", "") if isinstance(item, dict) else ""
        if not text:
            outbox.pop(0)
            continue
        if market is not None:
            try:
                age = time.time() - float(item.get("saved_at") or 0)
            except (TypeError, ValueError, OverflowError):
                age = float("inf")
            # A Navigator card is a companion to a verified, newly delivered
            # trade, not an independently tradable delayed alert.
            if age < 0 or age > max(60, int(getattr(cfg, "UNIFIED_OUTBOX_TTL_SECONDS", 900))):
                log.warning("NAVIGATOR_COMPANION_DISCARDED reason=stale")
                outbox.pop(0)
                save_state(state)
                continue
        try:
            await _send_parts(app, chat_id, text)
            signal_navigator.mark_delivered(text)
            nav_event_id = item.get("event_id", "") if isinstance(item, dict) else ""
            if nav_event_id:
                registry = state.setdefault("navigator_event_ids", {})
                registry[nav_event_id] = time.time()
                if len(registry) > 1200:
                    state["navigator_event_ids"] = dict(sorted(registry.items(), key=lambda kv: kv[1])[-900:])
            outbox.pop(0)
            save_state(state)
        except Exception:
            log.exception("Доставка обязательного сопровождения Навигатора")
            save_state(state)
            break


def is_context_alert(text: str) -> bool:
    """An informational ZigZag pullback is not an independent entry event.

    A structural ZigZag event is different and may be considered by the
    ordinary candidate pipeline; this helper alone does not grant delivery.
    """
    upper = str(text or "").upper()
    return "ZIGZAG" in upper and ("ОТКАТ" in upper or "PULLBACK" in upper) and "СТРУКТУРА" not in upper


def _alert_pair(text: str) -> str:
    return signal_contract.pair_of(text)


def _direct_signal_side(text: str) -> str:
    return signal_contract.side_of(text)


def signal_allowed_by_h4_zigzag(symbol: str, by_tf: dict, side: str) -> bool:
    """Use the same confirmed H4 ZigZag direction as the hourly briefing."""
    if not getattr(cfg, "SIGNAL_BLOCK_OPPOSITE_H4_ZIGZAG", True):
        return True
    try:
        snapshot = zigzag_scanner.analyze_symbol(symbol, by_tf)
        h4_side = int((snapshot.get("zigzag_directions") or {}).get("H4", 0))
    except Exception:
        log.exception("Не удалось проверить ZigZag H4 для %s", symbol)
        return False
    wanted = 1 if side == "LONG" else -1
    return not h4_side or h4_side == wanted


def _prepare_context_fail_closed(alerts: list[str], market: dict, strength: dict):
    """Keep the ordinary all-pairs path; isolate failures by PAIR only.

    A broken context for EUR/USD must not suppress GBP/USD.  Both directions
    for the same pair remain together so the opposite-side arbitration is not
    bypassed.  A failed group is never returned as a deliverable trade.
    """
    try:
        return signal_context.prepare(alerts, market, strength)
    except Exception as error:
        log.exception("SIGNAL_CONTEXT_FAILED stage=all_pairs retry=per_pair_fail_closed")
        groups = {}
        for card in alerts:
            # Unidentified cards are kept in one fail-closed group; this is
            # specifically not a way around context validation.
            key = _alert_pair(card) or "__unidentified__"
            groups.setdefault(key, []).append(card)
        bundles, dropped = [], []
        for pair, group in groups.items():
            if pair == "__unidentified__":
                failure = error
            else:
                try:
                    accepted, rejected = signal_context.prepare(group, market, strength)
                except Exception as pair_error:
                    failure = pair_error
                    log.exception("SIGNAL_CONTEXT_FAILED stage=pair pair=%s", pair)
                else:
                    bundles.extend(accepted)
                    dropped.extend(rejected)
                    continue
            for card in group:
                dropped.append(("context_error", card))
                try:
                    decision_journal.record_stage(
                        card, market, strength, "BLOCKED", [],
                        {"context_error_type": type(failure).__name__,
                         "context_error_stage": "pair_isolation"},
                        "context_error"
                    )
                except Exception:
                    log.exception("SIGNAL_GATE_AUDIT_SKIPPED pair=%s", pair)
        return bundles, dropped


def _master_result_for(pair: str, side: str, master_results: list[dict]):
    """Only a real, matching Master result counts as MASTER_CONFIRMED."""
    if not pair or side not in ("LONG", "SHORT"):
        return None
    return next((r for r in master_results
                 if r.get("symbol") == pair and r.get("side") == side), None)


def _master_allows_delivery(pair: str, side: str, master_results: list[dict]) -> bool:
    """Направленный вход обязан иметь реальное подтверждение Master."""
    if not pair or side not in ("LONG", "SHORT"):
        return False
    # Stage31: MASTER_REQUIRE_FOR_DELIVERY existed in config but was never
    # read, so the Master requirement could not be switched off for A/B tests.
    # Default True keeps the strict behaviour unchanged.
    if not getattr(cfg, "MASTER_REQUIRE_FOR_DELIVERY", True):
        return True
    return any(item.get("symbol") == pair and item.get("side") == side for item in master_results)


def _alert_metric(text: str, label: str) -> int | None:
    match = re.search(rf"(?:^|\n)[^\n]*{re.escape(label)}:\s*(\d{{1,3}})(?:/100|%)?", text or "", re.I)
    return max(0, min(100, int(match.group(1)))) if match else None


def _alert_rank(item: tuple[int, str]) -> tuple[float, int, int]:
    """Качество/вероятность главнее прежнего фиксированного порядка модулей."""
    priority, text = item
    quality = _alert_metric(text, "Качество")
    if quality is None:
        quality = _alert_metric(text, "Killer Score")
    probability = _alert_metric(text, "Уверенность модели")
    if probability is None:
        probability = _alert_metric(text, "Оценка сценария")
    if probability is None:
        probability = _alert_metric(text, "Вероятность")
    if probability is None:
        probability = _alert_metric(text, "Killer Score")
    # У ZigZag и некоторых структурных событий числовой оценки нет. Для них
    # сохраняется спокойный базовый балл и прежний приоритет как tie-breaker.
    default = {0: 78, 1: 75, 2: 70, 3: 68}.get(priority, 70)
    quality = quality if quality is not None else default
    probability = probability if probability is not None else quality
    combined = probability * .65 + quality * .35
    # sorted() идёт по возрастанию: отрицательные значения ставят лучший факт первым.
    return (-combined, priority, -probability)


def select_trade_alerts(items: list[tuple[int, str]], limit: int = 2, blocked_pairs=None) -> list[str]:
    """Лучшие числовые сигналы, максимум один на пару в часовом бюджете."""
    ranked = sorted(items, key=_alert_rank)
    chosen, pairs = [], set(blocked_pairs or [])
    for _priority, text in ranked:
        pair = _alert_pair(text)
        if pair and pair in pairs:
            continue
        chosen.append(text)
        if pair:
            pairs.add(pair)
        if len(chosen) >= limit:
            break
    return chosen


# Stage29D: in-process evidence of the most recent per-pair image delivery.
# Bounded to seven FX pairs; no Volume writes and no change to Master/Killer.
_PATTERN_BRIEFING_IMAGE_STATUS: dict[str, tuple[str, str]] = {}


def _stage29d_image_status(symbol: str, status: str, detail: str = "") -> None:
    if not getattr(cfg, "STAGE29D_BRIEFING_IMAGE_DIAGNOSTICS", True):
        return
    from datetime import datetime, timezone
    timestamp = datetime.now(timezone.utc).strftime("%d.%m %H:%M UTC")
    _PATTERN_BRIEFING_IMAGE_STATUS[symbol] = (timestamp, f"{status} {detail}".strip())
    while len(_PATTERN_BRIEFING_IMAGE_STATUS) > 10:
        _PATTERN_BRIEFING_IMAGE_STATUS.pop(next(iter(_PATTERN_BRIEFING_IMAGE_STATUS)))
    log.info("PATTERN_BRIEFING_IMAGE_STATUS pair=%s status=%s detail=%s",symbol,status,detail)


async def cmd_pattern_image_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only in-memory status of the most recent briefing pictures."""
    if not getattr(cfg, "STAGE29D_BRIEFING_IMAGE_DIAGNOSTICS", True):
        await update.message.reply_text("Диагностика картинок выключена")
        return
    if not _PATTERN_BRIEFING_IMAGE_STATUS:
        await update.message.reply_text("Картинки: пока нет наблюдений после запуска бота. Запусти /briefing после деплоя.")
        return
    rows = ["🧩 КАРТИНКИ ПАТТЕРНОВ · ПОСЛЕДНИЙ БРИФИНГ"]
    for symbol in getattr(cfg,"SYMBOLS",()) or _PATTERN_BRIEFING_IMAGE_STATUS:
        if symbol in _PATTERN_BRIEFING_IMAGE_STATUS:
            stamp, outcome = _PATTERN_BRIEFING_IMAGE_STATUS[symbol]
            rows.append(f"{symbol}: {outcome} · {stamp}")
    await update.message.reply_text("\n".join(rows))


async def _send_briefing_sequence(app: Application, chat_id: int, market: dict, strength: dict, rank: list, dxy, events: list, upcoming_events: list) -> int:
    """Build the whole briefing first; deliver one overview and one card per pair.

    All cards are prepared from a single data snapshot before any Telegram send.
    Send pacing affects briefing *delivery only*, never quote polling or H1 gates.
    """
    head, pair_sections, tail = briefing.build_briefing_sections(
        market, strength, rank, dxy, events, upcoming_events
    )
    overview = briefing_delivery.overview_leader_first(head, tail)
    outgoing = [("text", part) for part in briefing.split_telegram(localize_telegram(overview))]

    for symbol, pair_text in pair_sections:
        try:
            from livermore_observer import snapshot as livermore_snapshot, compact_ru as livermore_compact
            livermore = livermore_snapshot(symbol, (market or {}).get(symbol) or {})
            if livermore.get("available"):
                pair_text += "\n" + livermore_compact(livermore) + " (OBSERVE_ONLY)"
        except Exception:
            log.exception("LIVERMORE_FOREX_BRIEFING_FAILED symbol=%s", symbol)
        # Read-only independent W1/D1/H4/H1/M15/M5 pattern overview.
        # This does not enqueue M15/M5 trading alerts or change any signal gate.
        mtf_patterns_text = ""
        frozen_pattern_bars = None
        if patterns is not None and getattr(cfg, "PATTERNS_ENABLED", True):
            try:
                import patterns_mtf
                # Stage29D: one exact final-data snapshot for the text and image.
                frozen_pattern_bars = patterns.final_by_tf(market, symbol)
                mtf_patterns_text = patterns_mtf.briefing_summary(symbol, frozen_pattern_bars)
            except Exception as error:
                _stage29d_image_status(symbol, "MTF_ERROR", type(error).__name__)
                log.exception("PATTERN_MTF_BRIEFING_FAILED pair=%s", symbol)
        pair_text = localize_telegram(pair_text)
        card = None
        image_failure = ""
        if (patterns is not None and getattr(cfg, "PATTERNS_ENABLED", True)
                and getattr(cfg, "PATTERN_CHART_IMAGES_ENABLED", True)):
            if frozen_pattern_bars is None:
                try:
                    frozen_pattern_bars = patterns.final_by_tf(market, symbol)
                except Exception as error:
                    image_failure = "OHLC_ERROR:" + type(error).__name__
                    _stage29d_image_status(symbol, "OHLC_ERROR", type(error).__name__)
                    log.exception("PATTERN_BRIEFING_FINAL_DATA_FAILED pair=%s", symbol)
            if frozen_pattern_bars is not None:
                try:
                    card = patterns.briefing_htf_card(symbol, frozen_pattern_bars)
                except Exception as error:
                    image_failure = "RENDER_ERROR:" + type(error).__name__
                    _stage29d_image_status(symbol, "RENDER_ERROR", type(error).__name__)
                    log.exception("PATTERN_BRIEFING_IMAGE_FAILED pair=%s", symbol)
                if card is None and getattr(cfg,"STAGE29D_BRIEFING_OHLC_FALLBACK",True):
                    has_figure = any(line.startswith(("W1:", "D1:", "H4:", "H1:", "M15:", "M5:"))
                                     for line in mtf_patterns_text.splitlines())
                    try:
                        card = patterns.briefing_ohlc_overview(
                            symbol, frozen_pattern_bars, figure_in_text=has_figure,
                            detection_unavailable=not bool(mtf_patterns_text))
                    except Exception as error:
                        image_failure = "FALLBACK_ERROR:" + type(error).__name__
                        _stage29d_image_status(symbol, "FALLBACK_ERROR", type(error).__name__)
                        log.exception("PATTERN_BRIEFING_OHLC_FALLBACK_FAILED pair=%s", symbol)
        if card and card.get("image") is not None:
            try:
                card["image"].seek(0)
                caption = briefing_delivery.compact_pair_caption(
                    pair_text, localize_telegram("\n".join(filter(None, (mtf_patterns_text, card.get("caption") or ""))))
                )
                _stage29d_image_status(symbol, "PHOTO_READY", "OHLC" if card.get("fallback") else "PATTERN")
                outgoing.append(("photo", card["image"], caption, symbol,
                                 "OHLC" if card.get("fallback") else "PATTERN"))
                continue
            except Exception as error:
                image_failure = "CAPTION_ERROR:" + type(error).__name__
                _stage29d_image_status(symbol, "CAPTION_ERROR", type(error).__name__)
                log.exception("PATTERN_BRIEFING_CAPTION_FAILED pair=%s", symbol)
        # No image: never invent a confirmed pattern or hide the reason.
        _stage29d_image_status(symbol, "TEXT_ONLY", image_failure or "no_final_ohlc_or_image_disabled")
        outgoing.append(("text", briefing_delivery.compact_pair_caption(pair_text, localize_telegram(mtf_patterns_text))))

    try:
        pause = max(0.0, min(2.0, float(getattr(cfg, "BRIEFING_SEND_PAUSE_SEC", 0.6))))
    except (TypeError, ValueError):
        pause = 0.6
    sent = 0
    # Overlapping /briefing and session jobs must not interleave their cards.
    lock = _BRIEFING_SEND_LOCKS.setdefault(int(chat_id), asyncio.Lock())
    async with lock:
        for item in outgoing:
            if sent and pause:
                await asyncio.sleep(pause)
            if item[0] == "photo":
                _, photo, caption, symbol, image_kind = item
                if getattr(cfg, "STAGE112_WHITE_BRIEFING_IMAGES", True):
                    try:
                        import white_card
                        photo = white_card.lighten_only(photo)
                    except Exception:
                        log.exception("STAGE112_BRIEFING_LIGHTEN_FAILED")
                try:
                    photo.seek(0)
                    await app.bot.send_photo(chat_id=int(chat_id), photo=photo, caption=caption)
                    _stage29d_image_status(symbol, "PHOTO_SENT", image_kind)
                    sent += 1
                except Exception as error:
                    # Do not blindly retry a possibly delivered photo on a timeout:
                    # doing so duplicates the briefing. Deliver the text and log.
                    _stage29d_image_status(symbol, "SEND_FAILED", type(error).__name__)
                    log.exception("PATTERN_BRIEFING_IMAGE_SEND_FAILED pair=%s; fallback to text", symbol)
                    await send(app, int(chat_id), caption)
                    sent += 1
            else:
                await send(app, int(chat_id), item[1]); sent += 1
    log.info("BRIEFING_DELIVERY_PACKAGED messages=%s pairs=%s pause=%.2f", sent, len(pair_sections), pause)
    return sent


async def _briefing_job_impl(context: ContextTypes.DEFAULT_TYPE) -> None:
    # Выход до чтения API-ключа и запросов: в выходные нет расхода кредитов.
    if not market_schedule.automatic_jobs_allowed():
        return
    if not cfg.BRIEFING_ENABLED:
        return
    state = load_state()
    chat_id = state.get("chat_id")
    if not chat_id:
        return
    state.setdefault("news_warned", {})
    state.setdefault("news_actual_sent", {})
    api_key = env("TWELVE_DATA_API_KEY")
    try:
        market = await _fetch_market_async(api_key)
        coverage = market_coverage(market)
        await _publish_market_health(context.application, int(chat_id), state, coverage)
        save_state(state)
        strength = currency_strength(h1_series(market), cfg.STRENGTH_LOOKBACK)
        rank = rank_currencies(strength)
        # Independent scheduler path: even if scan_job later fails inside a
        # scanner, the session briefing still has its own chance to publish.
        if coverage["complete"]:
            try:
                await _maybe_send_session_briefing(context, state, market, strength, rank)
            except Exception:
                # Stage78 (F78-2): news warnings / released figures below must
                # still go out when the session briefing itself fails.
                if not getattr(cfg, "STAGE78_BRIEFING_ISOLATED", True):
                    raise
                log.exception("SESSION_BRIEFING_MONITOR_FAILED job=briefing")
            try:
                await _maybe_send_live_briefing(context, state, market)
            except Exception:
                log.exception("LIVE_BRIEFING_MONITOR_FAILED")
        dxy = briefing.collect_extras(api_key, market=market)
        # Macro release alerts stay informative even when the candle basket is
        # impaired, but never publish fabricated strength 0 or an 0/100 rank.
        event_strength = briefing.briefing_strength_verified.calculate(market)
        usd_score_for_news = event_strength.scores.get('USD') if event_strength.ok else None
        all_events = newsmod.load_events()
        now_utc = datetime.now(timezone.utc)
        fresh_snapshot = None
        for event in all_events:
            if not newsmod.needs_advance_warning(event):
                continue
            left = newsmod.minutes_left(event, now_utc)
            if 50 <= left <= cfg.NEWS_WARN_MINUTES + 8:
                if event.event_id in state["news_warned"]:
                    continue
                # Stage78 (F78-3): one forced refetch per job, not per event.
                # Three releases at 13:30 used to cost three full baskets of
                # Twelve Data credits within the same second.
                if fresh_snapshot is None or not getattr(cfg, "STAGE78_NEWS_ONE_FRESH_FETCH", True):
                    fresh_m = await _fetch_market_async(api_key, force=True)
                    fresh_check = briefing.briefing_strength_verified.calculate(fresh_m)
                    if not fresh_check.ok:
                        log.warning('NEWS_STRENGTH_UNAVAILABLE reason=%s', fresh_check.reason)
                    fresh_snapshot = (
                        fresh_check.scores if fresh_check.ok else {},
                        rank_currencies(fresh_check.scores) if fresh_check.ok else [],
                        briefing.collect_extras(api_key, market=fresh_m),
                    )
                fresh_s, fresh_r, fresh_dxy = fresh_snapshot
                await _send_parts(
                    context.application,
                    int(chat_id),
                    briefing.format_news_warning(event, fresh_s, fresh_r, fresh_dxy),
                )
                # Фиксируем предупреждение только после подтверждённой отправки.
                # При ошибке Telegram следующий скан повторит попытку.
                state["news_warned"][event.event_id] = time.time()
                save_state(state)
            if newsmod.has_released_actual(event, now_utc) and event.event_id not in state["news_actual_sent"]:
                verdict = newsmod.interpret_print(event)
                msg = briefing.format_actual_update(
                    event, verdict, dxy, usd_score_for_news, all_events
                )
                if msg:
                    await _send_parts(context.application, int(chat_id), msg)
                # Для одновременных headline/core CPI отправляем одну сводную карточку
                # и помечаем весь кластер, чтобы не получить два противоречивых сообщения.
                if newsmod.is_cpi_event(event):
                    cluster = newsmod.cpi_release_consensus(all_events, event.currency, event).get("events") or [event]
                    for cluster_event in cluster:
                        state["news_actual_sent"][cluster_event.event_id] = time.time()
                else:
                    state["news_actual_sent"][event.event_id] = time.time()
                save_state(state)
    except Exception:
        log.exception("Ошибка брифинга")


async def _scan_job_impl(context: ContextTypes.DEFAULT_TYPE) -> None:
    # Автоматические брифинги, новости и все модули молчат в субботу/воскресенье.
    if not market_schedule.automatic_jobs_allowed():
        return
    state = load_state()
    chat_id = state.get("chat_id")
    if not chat_id:
        log.info("Нет chat_id. Напиши боту /start.")
        return
    try:
        market = await _fetch_market_async(env("TWELVE_DATA_API_KEY"))
        memory_scan_stage8.mark("fetch_market")
        # Optional OHLC archive of ACTUALLY OBSERVED closed candles. No new API
        # requests; an archive failure cannot veto a trade or change signals.
        if os.getenv("OHLC_JOURNAL_ENABLED", "0").strip() == "1":
            try:
                from ohlc_history_journal import capture_market
                archived = await asyncio.to_thread(capture_market, market)
                if archived["inserted"]:
                    log.info("OHLC_JOURNAL inserted=%s by_tf=%s rejected_series=%s",
                             archived["inserted"],
                             {tf: v["inserted"] for tf, v in archived["by_tf"].items()},
                             archived["rejected_series"])
                if (archived.get("skipped_settling") or archived.get("skipped_preclose_snapshot")):
                    last_finality = getattr(_scan_job_impl, "_ohlc_finality_log_at", 0.0)
                    if time.time() - last_finality >= 3600:
                        log.info("OHLC_CAPTURE_FINALITY_OBSERVE_ONLY settling=%s preclose_snapshot=%s "
                                 "note=archive_only_no_trade_effect",
                                 archived.get("skipped_settling", 0),
                                 archived.get("skipped_preclose_snapshot", 0))
                        _scan_job_impl._ohlc_finality_log_at = time.time()
                if archived["rejected_series"]:
                    # Report first change and at most once/hour thereafter.
                    # A persistent copy of the full diagnostics is in SQLite.
                    issues = archived["rejections"]
                    signature = tuple(sorted((x["pair"], x["tf"], x["code"], x["reason"])
                                              for x in issues))
                    last = getattr(_scan_job_impl, "_ohlc_last_diagnostics", None)
                    if last is None or last[0] != signature or time.time() - last[1] >= 3600:
                        log.warning("OHLC_JOURNAL_REJECTED series=%s details=%s",
                                    archived["rejected_series"],
                                    json.dumps(issues, ensure_ascii=False))
                        _scan_job_impl._ohlc_last_diagnostics = (signature, time.time())
                # Observe later provider/cache revisions of ALREADY archived
                # closed bars. SQLite stays frozen. This tiny read-only comparison
                # runs in a separate thread so it never delays the H1 scanner.
                # A bounded JSON report is written to the mounted /data volume.
                try:
                    last_close_observe = getattr(_scan_job_impl, "_close_observe_at", 0.0)
                    observer_task = getattr(_scan_job_impl, "_close_observe_task", None)
                    if (time.time() - last_close_observe >= 60 and
                            (observer_task is None or observer_task.done())):
                        async def _observe_close_revisions(observed_market):
                            try:
                                from ohlc_close_revision_observe import observe
                                result = await asyncio.to_thread(observe, observed_market)
                                if result["new_unique"]:
                                    log.warning("OHLC_CLOSE_REVISION_OBSERVE_ONLY %s",
                                                json.dumps(result, ensure_ascii=False))
                            except Exception:
                                log.exception("OHLC_CLOSE_REVISION_OBSERVE_UNAVAILABLE")
                        _scan_job_impl._close_observe_task = asyncio.create_task(
                            _observe_close_revisions(market))
                        _scan_job_impl._close_observe_at = time.time()
                except Exception:
                    log.exception("OHLC_CLOSE_REVISION_SCHEDULE_UNAVAILABLE")
                # Macro surprise versus realized H1: observe only. It uses the
                # verified pre-release calendar and the persisted H1 archive,
                # never changes any trade, score or Telegram message. Run at
                # most once per hour after the archive has been updated.
                if bool(getattr(cfg, "MACRO_PRICE_REACTION_ENABLED", True)):
                    last_macro = getattr(_scan_job_impl, "_macro_reaction_at", 0.0)
                    if time.time() - last_macro >= 3600:
                        try:
                            from macro_price_reaction import update as update_macro_reactions
                            outcome = update_macro_reactions()
                            log.info("MACRO_H1_REACTION_OBSERVE_ONLY %s",
                                     json.dumps(outcome, ensure_ascii=False))
                            _scan_job_impl._macro_reaction_at = time.time()
                        except Exception:
                            log.exception("MACRO_H1_REACTION_UNAVAILABLE")
                # Lightweight coverage summary on startup and every six
                # hours, useful from Railway mobile without shell access.
                last_coverage = getattr(_scan_job_impl, "_ohlc_coverage_at", 0.0)
                if time.time() - last_coverage >= 6 * 3600:
                    from ohlc_history_journal import compact_status
                    summary = await asyncio.to_thread(compact_status)
                    log.info("OHLC_JOURNAL_COVERAGE %s",
                             json.dumps(summary, ensure_ascii=False))
                    # Read-only MTF/session audit: separate from live market
                    # validity and trade decisions; runs at most every 6h.
                    # Stage81 (F81-1): the audit streams the whole archive (seconds
                    # per year of history); run it in a worker thread so the
                    # event loop and Telegram commands are not frozen.
                    try:
                        quality_task = getattr(_scan_job_impl, "_ohlc_quality_task", None)
                        if quality_task is None or quality_task.done():
                            async def _run_ohlc_quality():
                                try:
                                    from ohlc_quality_audit import observe as observe_ohlc_quality
                                    quality = await asyncio.to_thread(observe_ohlc_quality)
                                    log.info("OHLC_QUALITY_OBSERVE_ONLY grade=%s flags=%s "
                                             "source_ambiguous=%s/weekend_h1=%s",
                                             quality["replay_quality_grade"],
                                             ",".join(quality["flags"]) or "NONE",
                                             quality["source_provenance"]["ambiguous_rows"],
                                             quality["weekend_open_utc"]["H1"]["rows"])
                                except Exception:
                                    log.exception("OHLC_QUALITY_OBSERVE_UNAVAILABLE")
                            _scan_job_impl._ohlc_quality_task = asyncio.create_task(_run_ohlc_quality())
                    except Exception:
                        log.exception("OHLC_QUALITY_OBSERVE_UNAVAILABLE")
                    # One bounded, direct Twelve Data re-query of eight
                    # historical examples. Runs in a worker thread so a slow
                    # vendor endpoint NEVER blocks the H1 scanner or briefing.
                    # No candle values, thresholds or SQLite rows are changed.
                    try:
                        from ohlc_vendor_probe import needs_probe, run_probe
                        current_task = getattr(_scan_job_impl, "_vendor_probe_task", None)
                        if (current_task is None or current_task.done()) and needs_probe():
                            async def _run_vendor_observer():
                                try:
                                    report = await asyncio.to_thread(run_probe)
                                    statuses = {}
                                    for case in report["cases"]:
                                        status = case["status"]
                                        statuses[status] = statuses.get(status, 0) + 1
                                    log.info("OHLC_VENDOR_PROBE_OBSERVE_ONLY cases=%s statuses=%s",
                                             len(report["cases"]), statuses)
                                except Exception:
                                    log.exception("OHLC_VENDOR_PROBE_UNAVAILABLE")
                            _scan_job_impl._vendor_probe_task = asyncio.create_task(_run_vendor_observer())
                    except Exception:
                        log.exception("OHLC_VENDOR_PROBE_SCHEDULE_UNAVAILABLE")
                    _scan_job_impl._ohlc_coverage_at = time.time()
            except Exception:
                log.exception("OHLC_JOURNAL_SAVE_FAILED")
        memory_scan_stage8.mark("ohlc_archive")
        # Vendor D1/W1 time basis check from the SAME fetched candles, every
        # 6h. OBSERVE_ONLY: logs whether "label = UTC open" holds for H4/D1/W1.
        try:
            if time.time() - getattr(_scan_job_impl, "_timebase_at", 0.0) >= 6 * 3600:
                from ohlc_timebase_probe import probe_pair
                summary = {}
                for pair in cfg.PAIRS:
                    r = probe_pair(market.get(pair) or {})
                    summary[pair] = {tf: [r[tf].get("verdict"), r[tf].get("best_offsets_h"),
                                          r[tf].get("match_ratio")] for tf in ("H4", "D1", "W1")}
                    summary[pair]["weekend_h1"] = r["weekend_h1"]
                log.info("OHLC_TIMEBASE_OBSERVE_ONLY %s", json.dumps(summary, ensure_ascii=False))
                _scan_job_impl._timebase_at = time.time()
        except Exception:
            log.exception("OHLC_TIMEBASE_OBSERVE_UNAVAILABLE")
        # Closed-H1 Livermore Market Key: isolated OBSERVE_ONLY. Never veto signals.
        try:
            from livermore_observer import observe_market
            observe_market(market)
        except Exception:
            log.exception("LIVERMORE_FOREX_OBSERVE_FAILED")
        # Stage 24: hourly OBSERVE_ONLY diagnostics (data quality, live ZigZag
        # repaint audit, volatility-regime detectors, pair-character cross-check).
        try:
            import diagnostics_observer
            diagnostics_observer.observe(market)
        except Exception:
            log.exception("DIAGNOSTICS_OBSERVE_FAILED")
        # Passive replay/calibration observes matured journal decisions only.
        # It cannot veto, rerank or modify any live signal.
        try:
            replay_calibration.update(market)
            memory_scan_stage8.mark("replay_calibration_done")
            robustness_audit.update()
            memory_scan_stage8.mark("robustness_audit_done")
        except Exception:
            log.exception("Replay/Calibration update skipped")
        # Journals must continue maturing and scheduled summaries must still be
        # delivered even when a market-data gap blocks live trading.
        memory_scan_stage8.mark("replay_robustness")
        if getattr(cfg, "SIGNAL_JOURNAL_ENABLED", True):
            try:
                entry_modules.sync_results()
                signal_journal.update_market(market)
            except Exception:
                log.exception("Обновление журнала сигналов")
        await _deliver_scheduled_reports(context.application, int(chat_id))
        coverage = market_coverage(market)
        await _publish_market_health(context.application, int(chat_id), state, coverage)
        save_state(state)
        # Monitor each available pair independently even when another pair's
        # quotes are incomplete. This is read-only, not a way around signal gates.
        await _observe_and_send_brief_levels(context.application, int(chat_id), market)
        memory_scan_stage8.mark("reports_levels")
        scan_now = datetime.now(timezone.utc)
        no_entries = market_hours.entries_blocked(scan_now)
        if no_entries:
            log.info("ENTRIES_BLOCKED reason=%s", no_entries)
            await _send_holiday_notice(context.application, int(chat_id), state, scan_now)
        if not coverage["complete"]:
            log.warning(
                "MARKET_INCOMPLETE present=%s/%s missing=%s short_h1=%s",
                coverage["present"], coverage["expected"],
                ",".join(coverage["missing"][:12]) or "-",
                ",".join(coverage["short_h1"][:8]) or "-",
            )
            if getattr(cfg, "MARKET_REQUIRE_COMPLETE", True):
                log.error("SCAN_SKIP_TRADE reason=incomplete_basket")
                await _follow_module_trades(context.application, int(chat_id), market)
                save_state(state)
                return
        strength = currency_strength(h1_series(market), cfg.STRENGTH_LOOKBACK)
        rank = rank_currencies(strength)
        h1 = h1_series(market)
        closed_dt = last_closed_h1_dt(h1)
        try:
            await _maybe_send_session_briefing(context, state, market, strength, rank)
        except Exception:
            # Stage78 (F78-2): a briefing failure OUTSIDE its own try (strength
            # check, SQLite issue claim) aborted every module scan of the minute.
            if not getattr(cfg, "STAGE78_BRIEFING_ISOLATED", True):
                raise
            log.exception("SESSION_BRIEFING_MONITOR_FAILED job=scan")
        try:
            await _maybe_send_live_briefing(context, state, market)
        except Exception:
            log.exception("LIVE_BRIEFING_MONITOR_FAILED")

        module_alerts: list[tuple[int, str]] = []
        source_ids: dict[str, str] = {}
        mandatory_pdh_pdl: list[str] = []
        scan_stats = ScanStats()
        enabled_flags = (
            "DISBALANCE_ENABLED", "IMBALANCE_ENABLED", "BPR_ENABLED", "QUASIMODO_ENABLED", "CONSOLIDATION_ZONE_ENABLED",
            "ACCUMULATION_DISTRIBUTION_ENABLED", "AMD_POWER_OF_THREE_ENABLED",
            "CRT_CANDLE_RANGE_ENABLED", "LIQUIDITY_SWEEP_ENABLED", "POC_ENABLED",
            "ORDER_BLOCK_ENABLED", "BREAKER_BLOCK_ENABLED", "SMART_MONEY_62_26_ENABLED",
            "SILVER_BULLET_ENABLED", "DAILY_HIGH_LOW_ENABLED", "CHAIN_ENTRIES_ENABLED",
            "RETEST_CONFIRMATION_ENABLED", "FIBONACCI_ENABLED", "ATS_REVERSAL_ENABLED",
            "FIB_SMC_ENABLED", "LEVELS_ENABLED", "ZIGZAG_SCANNER_ENABLED", "EDGE_ESTIMATOR_ENABLED", "PATTERNS_ENABLED",
            # Stage43 C1: these two report failures too, so they belong to the
            # denominator of SCAN_FAIL_ABORT_RATIO.
            "WEEKLY_RHYTHM_ENABLED", "KILLER_ENABLED",
        )
        for flag in enabled_flags:
            if getattr(cfg, flag, True):
                scan_stats.note_run(flag)
        # Полностью подтверждённый AMD — редкое завершённое событие. Оно имеет
        # собственный обязательный канал доставки и не расходует три места
        # часового рейтинга обычных кандидатов.
        mandatory_amd_alerts: list[str] = []

        memory_scan_stage8.mark("pre_scanners")
        if getattr(cfg, "DISBALANCE_ENABLED", True):
            try:
                for text in disbalance.process_market(market, strength):
                    source_ids[text] = "disbalance"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("disbalance"); log.exception("Ошибка модуля дисбаланса")

        memory_scan_stage8.mark("disbalance")
        if getattr(cfg, "IMBALANCE_ENABLED", True):
            try:
                for text in imbalance.process_market(market, strength):
                    source_ids[text] = "imbalance"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("imbalance"); log.exception("Ошибка модуля Imbalance/FVG")

        memory_scan_stage8.mark("imbalance")
        if getattr(cfg, "BPR_ENABLED", True):
            try:
                for text in bpr.process_market(market, strength):
                    source_ids[text] = "bpr"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("bpr"); log.exception("Ошибка модуля BPR")

        memory_scan_stage8.mark("bpr")
        if getattr(cfg, "QUASIMODO_ENABLED", True):
            try:
                for text in quasimodo_engine.process_market(market, strength):
                    source_ids[text] = "quasimodo_engine"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("quasimodo"); log.exception("Ошибка модуля Quasimodo")

        memory_scan_stage8.mark("quasimodo")
        if getattr(cfg, "CONSOLIDATION_ZONE_ENABLED", True):
            try:
                for text in consolidation_zone.process_market(market, strength):
                    source_ids[text] = "consolidation_zone"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("consolidation_zone"); log.exception("Ошибка модуля Consolidation Zone")

        memory_scan_stage8.mark("consolidation")
        if getattr(cfg, "ACCUMULATION_DISTRIBUTION_ENABLED", True):
            try:
                for text in accumulation_distribution.process_market(market, strength):
                    source_ids[text] = "accumulation_distribution"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("accumulation_distribution"); log.exception("Ошибка модуля накопления/распределения")

        memory_scan_stage8.mark("accumulation")
        if getattr(cfg, "AMD_POWER_OF_THREE_ENABLED", True):
            try:
                for text in amd_power_of_three.process_market(market, strength):
                    source_ids[text] = "amd_power_of_three"
                    mandatory_amd_alerts.append(text)
            except Exception:
                scan_stats.note_fail("amd"); log.exception("Ошибка модуля AMD / Power of Three")

        memory_scan_stage8.mark("amd")
        if getattr(cfg, "WEEKLY_RHYTHM_ENABLED", True):
            try:
                for text in weekly_rhythm_context.process_market(market, strength):
                    source_ids[text] = "weekly_rhythm_context"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("weekly_rhythm"); log.exception("Ошибка модуля Ритм недели")

        memory_scan_stage8.mark("weekly_rhythm")
        if getattr(cfg, "CRT_CANDLE_RANGE_ENABLED", True):
            try:
                for text in crt_candle_range.process_market(market, strength):
                    source_ids[text] = "crt_candle_range"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("crt"); log.exception("Ошибка модуля CRT / Candle Range Theory")

        memory_scan_stage8.mark("crt")
        if getattr(cfg, "LIQUIDITY_SWEEP_ENABLED", True):
            try:
                for text in liquidity_sweep.process_market(market, strength):
                    source_ids[text] = "liquidity_sweep"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("liquidity_sweep"); log.exception("Ошибка модуля снятия ликвидности")

        memory_scan_stage8.mark("liquidity")
        if getattr(cfg, "POC_ENABLED", True):
            try:
                for text in poc_profile.process_market(market, strength):
                    source_ids[text] = "poc_profile"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("poc"); log.exception("Ошибка модуля POC")

        invalidated_order_blocks = []
        memory_scan_stage8.mark("poc")
        if getattr(cfg, "ORDER_BLOCK_ENABLED", True):
            try:
                for text in order_block.process_market(market, strength):
                    source_ids[text] = "order_block"
                    module_alerts.append((1, text))
                invalidated_order_blocks = order_block.pop_invalidated_blocks()
            except Exception:
                scan_stats.note_fail("order_block"); log.exception("Ошибка модуля Order Block")

        memory_scan_stage8.mark("order_block")
        if getattr(cfg, "BREAKER_BLOCK_ENABLED", True):
            try:
                for text in breaker_block.process_market(market, strength, invalidated_order_blocks):
                    source_ids[text] = "breaker_block"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("breaker_block"); log.exception("Ошибка модуля Breaker Block")

        memory_scan_stage8.mark("breaker_block")
        if getattr(cfg, "SMART_MONEY_62_26_ENABLED", True):
            try:
                for text in smart_money_62_26.process_market(market, strength):
                    source_ids[text] = "smart_money_62_26"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("smart_money"); log.exception("Ошибка модуля Smart Money 62-26")

        memory_scan_stage8.mark("smart_money")
        if getattr(cfg, "SILVER_BULLET_ENABLED", True):
            try:
                try:
                    silver_events = newsmod.load_events()
                except Exception:
                    log.exception("Новости для ICT Silver Bullet")
                    silver_events = []
                for text in silver_bullet_ict.process_market(
                    market, strength, silver_events, datetime.now(timezone.utc)
                ):
                    source_ids[text] = "silver_bullet_ict"
                    module_alerts.append((0, text))
            except Exception:
                scan_stats.note_fail("silver_bullet"); log.exception("Ошибка модуля ICT Silver Bullet")

        memory_scan_stage8.mark("silver_bullet")
        if getattr(cfg, "DAILY_HIGH_LOW_ENABLED", True):
            try:
                for text in daily_high_low.process_market(market, strength):
                    # A confirmed closed-H1 PDH/PDL break/reclaim is an event the
                    # user explicitly wants to see. It bypasses the hourly ranking
                    # cap, but still passes the global entry/significance safety gate.
                    if "📅 ПРОБОЙ PDH" in text or "📅 ПРОБОЙ PDL" in text or "📅 СНЯТИЕ PDH" in text or "📅 СНЯТИЕ PDL" in text:
                        source_ids[text] = "daily_high_low"
                        mandatory_pdh_pdl.append(text)
                    else:
                        source_ids[text] = "daily_high_low"
                        module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("daily_high_low"); log.exception("Ошибка модуля дневного максимума/минимума")

        memory_scan_stage8.mark("daily_high_low")
        if getattr(cfg, "CHAIN_ENTRIES_ENABLED", True):
            try:
                for text in chain_entries.process_market(market, strength):
                    source_ids[text] = "chain_entries"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("chain_entries"); log.exception("Ошибка модуля Chain Entries")

        memory_scan_stage8.mark("chain_entries")
        if getattr(cfg, "RETEST_CONFIRMATION_ENABLED", True):
            try:
                for text in retest_confirmation.process_market(market, strength):
                    source_ids[text] = "retest_confirmation"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("retest"); log.exception("Ошибка модуля структурного ретеста")

        memory_scan_stage8.mark("retest")
        if getattr(cfg, "FIBONACCI_ENABLED", True):
            try:
                for text in fibonacci_grid.process_market(market, strength):
                    source_ids[text] = "fibonacci_grid"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("fibonacci"); log.exception("Ошибка модуля сетки Фибоначчи")

        memory_scan_stage8.mark("fibonacci")
        if getattr(cfg, "ATS_REVERSAL_ENABLED", True):
            try:
                for text in ats_reversal_point.process_market(market, strength):
                    source_ids[text] = "ats_reversal_point"
                    module_alerts.append((0, text))
            except Exception:
                scan_stats.note_fail("ats"); log.exception("Ошибка модуля ATS Reversal Point")

        memory_scan_stage8.mark("ats_reversal")
        if getattr(cfg, "FIB_SMC_ENABLED", True):
            try:
                try:
                    fib_smc_events = newsmod.load_events()
                except Exception:
                    log.exception("Новости для Fib+SMC")
                    fib_smc_events = []
                for text in fib_smc.process_market(
                    market, strength, fib_smc_events, closed_bar_utc(closed_dt)
                ):
                    source_ids[text] = "fib_smc"
                    module_alerts.append((0, text))
            except Exception:
                scan_stats.note_fail("fib_smc"); log.exception("Ошибка модуля Fib+SMC")

        mandatory_level_breakouts: list[str] = []
        memory_scan_stage8.mark("fib_smc")
        if getattr(cfg, "LEVELS_ENABLED", True):
            try:
                try:
                    level_events = newsmod.load_events()
                except Exception:
                    log.exception("Новости для Levels")
                    level_events = []
                for text in levels.process_market(market, strength, level_events):
                    if (getattr(cfg, "LEVEL_BREAKOUT_MANDATORY_DELIVERY", True)
                            and "⚡ ПРОБОЙ УРОВНЯ" in text):
                        source_ids[text] = "levels"
                        mandatory_level_breakouts.append(text)
                    else:
                        source_ids[text] = "levels"
                        module_alerts.append((0, text))
            except Exception:
                scan_stats.note_fail("levels"); log.exception("Ошибка модуля уровней")

        memory_scan_stage8.mark("levels")
        if getattr(cfg, "ZIGZAG_SCANNER_ENABLED", True):
            try:
                for text in zigzag_scanner.process_market(market, strength):
                    source_ids[text] = "zigzag_scanner"
                    module_alerts.append((2, text))
            except Exception:
                scan_stats.note_fail("zigzag"); log.exception("Ошибка отдельного ZigZag-сканера")

        memory_scan_stage8.mark("zigzag")
        if getattr(cfg, "EDGE_ESTIMATOR_ENABLED", True):
            try:
                for text in edge_estimator.process_market(market, strength):
                    source_ids[text] = "edge_estimator"
                    module_alerts.append((1, text))
            except Exception:
                scan_stats.note_fail("edge"); log.exception("Ошибка модуля короткого преимущества")

        memory_scan_stage8.mark("edge_estimator")
        if patterns is not None and getattr(cfg, "PATTERNS_ENABLED", True):
            try:
                for text in patterns.process_market(market, strength):
                    structural = patterns.card_is_structural(text)
                    source_ids[text] = "patterns"
                    module_alerts.append((1 if structural else 3, text))
            except Exception:
                scan_stats.note_fail("patterns"); log.exception("Ошибка сканера паттернов")
        # Stage45: M15 entry refinement of ALREADY delivered H1/H4 cards. Not a
        # new source: it bypasses admission and never votes. Stage46: runs even
        # when the Patterns scanner is off, because 45b watches cards of ALL modules.
        try:
            import pattern_entry_m15
            m15_texts = list(pattern_entry_m15.process(market))
            if getattr(cfg, "STAGE78_M15_ENTRY_RETRY", True):
                await _deliver_m15_entries(context.application, int(chat_id), state, m15_texts)
            else:
                for text in m15_texts:
                    await _send_parts(context.application, int(chat_id), text)
        except Exception:
            log.exception("PATTERN_M15_PROCESS_FAILED")

        memory_scan_stage8.mark("patterns")
        if getattr(cfg, "H4_OPEN_SWEEP_ENABLED", True):
            try:
                await _deliver_h4_open_sweep(context.application, int(chat_id), market, entries=not no_entries)
            except Exception:
                scan_stats.note_fail("h4_open_sweep"); log.exception("Ошибка модуля H4 Open Sweep")
        memory_scan_stage8.mark("h4_open_sweep")
        # Stage93: Drive runs AFTER Sweep in the same scan, so a Drive entry
        # opened now is visible to Sweep only from the next scan - Sweep and
        # Drive cannot both fire on one H4 candle in the same direction by
        # construction (Drive requires the opposite side NOT swept).
        if getattr(cfg, "H4_OPEN_DRIVE_ENABLED", True):
            try:
                await _deliver_h4_open_drive(context.application, int(chat_id), market, entries=not no_entries)
            except Exception:
                scan_stats.note_fail("h4_open_drive"); log.exception("Ошибка модуля H4 Open Drive")
        memory_scan_stage8.mark("h4_open_drive")
        # Дневной блок отказа: план на день + Лондон + подтверждение M30.
        if getattr(cfg, "RB_ENABLED", True):
            try:
                await _deliver_rejection_block(context.application, int(chat_id), market, entries=not no_entries)
            except Exception:
                scan_stats.note_fail("rejection_block_d1"); log.exception("Ошибка модуля Дневной блок отказа")
        memory_scan_stage8.mark("rejection_block_d1")
        # Stage105: 4 модели ICT — после H4 Open, чтобы видеть их открытые сделки.
        if getattr(cfg, "ICT_MODELS_ENABLED", True):
            try:
                await _deliver_ict_models(context.application, int(chat_id), market, entries=not no_entries)
            except Exception:
                scan_stats.note_fail("ict_entry_models"); log.exception("Ошибка модуля 4 модели ICT")
        memory_scan_stage8.mark("ict_entry_models")
        # Stage93: one summary per CLOSED London / New York H4 candle.
        if getattr(cfg, "H4_OPEN_REPORT_ENABLED", True):
            try:
                for t0_iso, report in h4_open_report.due_reports(market):
                    await _send_parts(context.application, int(chat_id), localize_telegram(report))
                    h4_open_report.mark_sent(t0_iso)
            except Exception:
                log.exception("H4OPEN_REPORT_SEND_FAILED retry=next_scan")
        # One admission route for ALL 26 detector sources, including mandatory
        # AMD / Levels / PDH and older retry cards. Unconfirmed M5/M15 cards
        # survive until the next CLOSED H1; stale cards never get a free retry.
        source_alerts = list(module_alerts) + [(0, text) for text in mandatory_amd_alerts + mandatory_level_breakouts + mandatory_pdh_pdl]
        now_epoch = time.time()
        retry_ttl = max(60, int(getattr(cfg, "UNIFIED_OUTBOX_TTL_SECONDS", 900)))
        # Corrupt/migrated state must not crash the whole one-minute scan.
        def _fresh_queue_item(item, ttl):
            if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"]:
                return False
            try:
                age = now_epoch - float(item.get("saved_at") or 0)
            except (TypeError, ValueError, OverflowError):
                return False
            if not 0 <= age <= ttl:
                return False
            # A pre-stage27A queued event without a verified closing H1 must
            # not regain trade eligibility by being restored from old state.
            if getattr(cfg, "STAGE27A_MODULE_EVENT_TIME", True):
                event_source = str(signal_release_guard.infer_source(item["text"]) or item.get("source") or "")
                timed_sources = {
                    "crt_candle_range", "liquidity_sweep", "daily_high_low",
                    "imbalance", "disbalance", "order_block", "breaker_block",
                    "smart_money_62_26", "chain_entries", "fib_smc",
                    "ats_reversal_point", "poc_profile", "retest_confirmation",
                }
                if event_source in timed_sources and signal_contract.event_close_utc(item["text"], event_source) is None:
                    return False
            return True

        restored_outbox = []
        for item in list(state.get("source_outbox") or []):
            if not _fresh_queue_item(item, retry_ttl):
                log.warning("UNIFIED_OUTBOX_DISCARDED reason=stale_or_corrupt")
                continue
            text = item["text"]
            source_ids[text] = signal_release_guard.infer_source(text) or item.get("source") or ""
            restored_outbox.append((0, text))
        state["source_outbox"] = [item for item in (state.get("source_outbox") or [])
                                  if _fresh_queue_item(item, retry_ttl)]
        pending_h1 = state.setdefault("unified_h1_pending", {})
        for key, item in list(pending_h1.items()):
            if not _fresh_queue_item(item, 7200):
                pending_h1.pop(key, None)
                continue
            text = item["text"]
            source_ids[text] = signal_release_guard.infer_source(text) or item.get("source") or ""
            restored_outbox.append((0, text))
        source_alerts += restored_outbox
        seen_raw = set()
        source_alerts = [(priority, text) for priority, text in source_alerts
                         if not (text in seen_raw or seen_raw.add(text))]
        trap_cache = {}
        # Stage one is an independent eligibility decision. A blocked, expired
        # or still-forming detector MUST NOT vote for another module.
        baseline = {raw: signal_release_guard.review(raw, market, (), source_ids, cache=trap_cache)
                    for _priority, raw in source_alerts}
        memory_scan_stage8.mark("admission_baseline_done")
        peers = [raw for raw, verdict in baseline.items() if verdict.status == "ALLOW"]
        admitted = []
        allowed_texts = set()
        # Keep every unique H1 decision in BOTH persistent journals. Suppress
        # only repetitive Railway INFO lines for the same stale H1 window.
        stale_h1_log = Counter()
        for priority, raw in source_alerts:
            ruling = (signal_release_guard.review(raw, market, peers, source_ids, cache=trap_cache)
                      if baseline[raw].allowed else baseline[raw])
            event_id = _source_event_id(raw)
            signal_release_guard.journal(ruling, event_id)
            # Stage49: per-module daily funnel (telemetry only).
            module_funnel.note(raw, ruling.status, ruling.reason)
            if ruling.status == "PENDING_H1":
                pending_h1[event_id] = {"text": raw, "source": ruling.source, "saved_at": now_epoch}
                log.info("UNIFIED_H1_PENDING source=%s pair=%s", ruling.source, ruling.pair)
                continue
            pending_h1.pop(event_id, None)
            if ruling.status == "INFO":
                # EDGE/weekly context is never a trade. Keep it in its own
                # visibly labelled information stream, once per actual H1.
                if h1_just_closed(closed_dt, int(getattr(cfg, "UNIFIED_H1_RELEASE_WINDOW_MINUTES", 16))):
                    info_id = "INFO:" + event_id
                    if not _event_already_delivered(state, info_id):
                        try:
                            info_text = "📖 АНАЛИТИКА · НЕ ТОРГОВЫЙ СИГНАЛ\n" + raw
                            # Stage41: INFO cards (Imbalance «НОВАЯ FVG», ZigZag
                            # pullback, CRT low R:R, Levels …) went out as text only.
                            info_image = (_source_image_for(raw, raw, info=True)
                                          if getattr(cfg, "STAGE41_INFO_CARD_IMAGES", True) else None)
                            if info_image is None and getattr(cfg, "STAGE41_INFO_CARD_IMAGES", True):
                                _log_missing_image(raw, "info")
                            await _deliver_info_card(context.application, int(chat_id), info_text, info_image)
                        except Exception:
                            log.exception("UNIFIED_INFO_SEND_FAILED source=%s", ruling.source)
                        else:
                            _mark_event_delivered(state, info_id)
                            if getattr(cfg, "STAGE29_ZIGZAG_INFO_ACK", True) and "↕️ ZIGZAG —" in raw:
                                try:
                                    zigzag_scanner.mark_delivered(raw)
                                except Exception:
                                    log.exception("ZIGZAG_INFO_ACK_FAILED")
                            if "IMBALANCE — НОВАЯ FVG" in raw:
                                try:
                                    imbalance.mark_delivered(raw)
                                except Exception:
                                    log.exception("IMBALANCE_INFO_ACK_FAILED")
                            if "📅 РИТМ НЕДЕЛИ — КОНТЕКСТ" in raw:
                                try:
                                    weekly_rhythm_context.mark_delivered(raw)
                                except Exception:
                                    log.exception("WEEKLY_RHYTHM_INFO_ACK_FAILED")
                            if (getattr(cfg, "STAGE29E_CRT_INFO_ACK", True)
                                    and "CRT — CANDLE RANGE THEORY" in raw):
                                try:
                                    crt_candle_range.mark_delivered(raw)
                                except Exception:
                                    log.exception("CRT_INFO_ACK_FAILED")
                            if (patterns is not None and "🧩 ПАТТЕРН ПОДТВЕРЖДЁН" in raw
                                    and "Роль: ВОЗМОЖНЫЙ СЛОМ" in raw):
                                # Stage30B: an INFO pattern card must leave PENDING
                                # once delivered (same bug class as 29-C1 ZigZag).
                                try:
                                    patterns.mark_card_delivered(raw)
                                except Exception:
                                    log.exception("PATTERN_INFO_ACK_FAILED")
                    elif getattr(cfg, "STAGE29_ZIGZAG_INFO_ACK", True) and "↕️ ZIGZAG —" in raw:
                        try:
                            zigzag_scanner.mark_delivered(raw)
                        except Exception:
                            log.exception("ZIGZAG_INFO_RECONCILE_FAILED")
                    elif "IMBALANCE — НОВАЯ FVG" in raw:
                        try:
                            imbalance.mark_delivered(raw)
                        except Exception:
                            log.exception("IMBALANCE_INFO_ACK_RECONCILE_FAILED")
                    elif "📅 РИТМ НЕДЕЛИ — КОНТЕКСТ" in raw:
                        # Legacy INFO was delivered globally before module ACK existed.
                        try:
                            weekly_rhythm_context.mark_delivered(raw)
                        except Exception:
                            log.exception("WEEKLY_RHYTHM_INFO_RECONCILE_FAILED")
                    elif (getattr(cfg, "STAGE29E_CRT_INFO_ACK", True)
                          and "CRT — CANDLE RANGE THEORY" in raw):
                        try:
                            crt_candle_range.mark_delivered(raw)
                        except Exception:
                            log.exception("CRT_INFO_RECONCILE_FAILED")
                    elif (patterns is not None and "🧩 ПАТТЕРН ПОДТВЕРЖДЁН" in raw
                          and "Роль: ВОЗМОЖНЫЙ СЛОМ" in raw):
                        try:
                            patterns.mark_card_delivered(raw)
                        except Exception:
                            log.exception("PATTERN_INFO_RECONCILE_FAILED")
                continue
            if ruling.status != "ALLOW":
                if ruling.reason == "h1_not_fresh":
                    stale_h1_log[(ruling.source, ruling.pair, ruling.h1_closed_at or "unknown")] += 1
                else:
                    log.info("UNIFIED_SIGNAL_BLOCK source=%s pair=%s side=%s reason=%s h1_closed_at=%s",
                             ruling.source, ruling.pair, ruling.side, ruling.reason,
                             ruling.h1_closed_at or "unknown")
                try:
                    decision_journal.record_stage(raw, market, strength, "BLOCKED",
                                                  reason="unified_" + ruling.reason)
                except Exception:
                    log.exception("UNIFIED_SIGNAL_DECISION_JOURNAL_FAILED")
                continue
            admitted.append((priority, raw))
            allowed_texts.add(raw)
        if stale_h1_log:
            by_source = Counter()
            for (source, _pair, _h1), count in stale_h1_log.items():
                by_source[source] += count
            log.info("UNIFIED_H1_STALE_SUMMARY raw_blocks=%d distinct_source_pair_h1=%d "
                     "pairs=%d sources=%s h1_ends=%s journal=preserved echo_suppressed_total=%d",
                     sum(stale_h1_log.values()), len(stale_h1_log),
                     len({key[1] for key in stale_h1_log}),
                     dict(by_source.most_common(8)),
                     sorted({key[2] for key in stale_h1_log})[:3],
                     decision_journal.echo_suppressed_total())
        memory_scan_stage8.mark("admission_unified_done")
        save_state(state)
        source_alerts = admitted
        module_alerts = [(priority, text) for priority, text in module_alerts if text in allowed_texts]
        # A retry not re-emitted by its detector still needs to reach the same
        # ordinary ranking and final gates; it must NEVER bypass them.
        already_queued = {text for _, text in module_alerts}
        for priority, text in restored_outbox:
            if text in allowed_texts and text not in already_queued:
                module_alerts.append((priority, text))
                already_queued.add(text)
        mandatory_amd_alerts = [text for text in mandatory_amd_alerts if text in allowed_texts]
        mandatory_level_breakouts = [text for text in mandatory_level_breakouts if text in allowed_texts]
        mandatory_pdh_pdl = [text for text in mandatory_pdh_pdl if text in allowed_texts]
        raw_alerts = [text for _priority, text in source_alerts]
        # A Hunter-only scan is due once per NEW closed H1 even with no admitted
        # detector card. All Killer cards still pass the SAME shared and Master
        # delivery gates; a bare memory fact cannot bypass them.
        if getattr(cfg, "KILLER_ENABLED", True) and (raw_alerts or killer_engine.hunter_scan_due(market)):
            try:
                killer_started = time.perf_counter()
                killer_candidates = killer_engine.process_candidates(raw_alerts, market, strength)
                killer_elapsed = time.perf_counter() - killer_started
                if killer_elapsed >= 2.0:
                    log.info("KILLER_TIMING_OBSERVE_ONLY elapsed_s=%.3f detector_cards=%d "
                             "candidate_cards=%d", killer_elapsed, len(raw_alerts), len(killer_candidates))
                for text in killer_candidates:
                    source_ids[text] = "killer_engine"
                    ruling = signal_release_guard.review(text, market, raw_alerts + [text], source_ids, cache=trap_cache)
                    signal_release_guard.journal(ruling, _source_event_id(text))
                    module_funnel.note(text, ruling.status, ruling.reason)
                    if ruling.status != "ALLOW":
                        log.info("UNIFIED_KILLER_BLOCK reason=%s", ruling.reason)
                        continue
                    module_alerts.append((-2, text))
                    source_alerts.append((-2, text))
                    raw_alerts.append(text)
            except Exception:
                scan_stats.note_fail("killer"); log.exception("Ошибка KILLER meta-engine")
            # Stage39: KILLER-3/4 observation cards. Never trades: they do not
            # enter Master, Navigator, journals of trades or the hourly trade cap.
            if getattr(cfg, "KILLER_TIERS_ENABLED", True) and not scan_stats.abort_delivery():
                for tier_text in killer_engine.take_tier_cards():
                    tier_id = killer_engine.tier_event_id(tier_text)
                    if not tier_id or _event_already_delivered(state, tier_id):
                        continue
                    try:
                        await _deliver_observation_card(context.application, int(chat_id), tier_text,
                                                        _white("killer", killer_engine.image_for_alert(tier_text),
                                                               tier_text))
                    except Exception:
                        log.exception("KILLER_TIER_SEND_FAILED")
                        continue
                    _mark_event_delivered(state, tier_id)
                    killer_engine.mark_tier_delivered(tier_text)
                    save_state(state)
        # Historical remembered candidates remain research-only; they must NOT
        # revive yesterday's setup or bypass today's H1/trap validation.
        memory_scan_stage8.mark("admission_killer_done")
        signal_navigator.remember_candidates(raw_alerts, closed_dt, source_ids)
        candidate_alerts = list(raw_alerts)
        navigator_sources: dict[str, list[str]] = {}
        confirmed_alerts: list[tuple[int, str]] = []
        master_results: list[dict] = []
        if getattr(cfg, "MASTER_DIRECTION_ENABLED", True):
            try:
                master_dxy = briefing.collect_extras(
                    env("TWELVE_DATA_API_KEY"), h1_dt=closed_dt, market=market
                )
                master_dxy_bias = briefing.effective_dxy_bias(master_dxy)
            except Exception:
                log.exception("DXY для Master Direction")
                master_dxy_bias = 0
            try:
                master_events = newsmod.load_events()
                calendar_ready = True
                # Stage32 B1: load_events() never raises; an outage returns []
                # with status 'unavailable'. Empty list must not mean "no news".
                if (getattr(cfg, "STAGE32_CALENDAR_FAIL_CLOSED", True)
                        and newsmod.calendar_status() == "unavailable"):
                    calendar_ready = False
                    log.warning("NEWS_CALENDAR_FAIL_CLOSED source=master")
            except Exception:
                log.exception("NEWS_UNAVAILABLE: calendar is not an empty event list")
                master_events = []
                calendar_ready = False
            try:
                mandatory_keys = {
                    (pair, side)
                    for text in (mandatory_amd_alerts + mandatory_level_breakouts + mandatory_pdh_pdl)
                    for pair, side in ((_alert_pair(text), _direct_signal_side(text)),)
                    if pair and side
                }
                # Fail closed on a broken calendar. A successfully loaded empty
                # event list is distinct from an unavailable source.
                if calendar_ready:
                    master_started = time.perf_counter()
                    master_results = master_direction.analyze_market(
                        market, strength, candidate_alerts,
                        dxy_bias=master_dxy_bias, events=master_events,
                        now_utc=datetime.now(timezone.utc), priority_keys=mandatory_keys,
                    )
                    master_elapsed = time.perf_counter() - master_started
                    if master_elapsed >= 2.0:
                        log.info("MASTER_GATE_TIMING_OBSERVE_ONLY elapsed_s=%.3f source_cards=%d "
                                 "confirmed=%d", master_elapsed, len(candidate_alerts), len(master_results))
                else:
                    master_results = []
                    log.error("MASTER_TRADE_BLOCK reason=news_calendar_unavailable")
            except Exception:
                log.exception("NAVIGATOR_CONTEXT_SKIPPED stage=master_direction")
                master_results = []
            # Локальный AMD-маршрут намеренно не добавляется как обход строгого
            # Master Direction. AMD, как и Levels и остальные модули, обязан
            # пройти единый финальный контроль перед Telegram-доставкой.
            try:
                built_navigator = signal_navigator.build_confirmed(
                    master_results, market, strength, candidate_alerts
                )
            except Exception:
                log.exception("NAVIGATOR_CONTEXT_SKIPPED stage=build_confirmed")
                built_navigator = []
            for text, sources in built_navigator:
                pair = _alert_pair(text)
                side = _direct_signal_side(text)
                if pair and side and cooldown_ok(state, pair, side, "NAVIGATOR"):
                    confirmed_alerts.append((-1, text))
                    navigator_sources[text] = sources
                    signal_navigator.register_card(text, sources, closed_dt)

        memory_scan_stage8.mark("admission_master_done")
        # Часовой лимит считает исходные торговые события. Навигатор является
        # обязательным сопровождением выбранного события и этот лимит не тратит.
        # AMD уже будет отправлен обязательным потоком ниже, поэтому повторно
        # не участвует в ранжировании и не может быть вытеснен/задублирован.

        # Верхний предел новых карточек за H1. 0 = без лимита.
        # AMD, обязательный пробой уровня и KILLER идут отдельно и лимит не едят.
        hourly_cap = int(getattr(cfg, "MAX_MODULE_ALERTS_PER_H1", 0) or 0)
        killer_cards = []
        trade_pool = list(module_alerts)
        if getattr(cfg, "KILLER_BYPASS_HOURLY_CAP", True):
            killer_cards = [(-2, text) for _p, text in module_alerts if "🏹🎯 KILLER" in text]
            trade_pool = [(p, text) for p, text in module_alerts if "🏹🎯 KILLER" not in text]
        if hourly_cap > 0:
            selected_alerts = [(0, text) for text in select_trade_alerts(trade_pool, limit=hourly_cap)]
        else:
            selected_alerts = list(trade_pool)
        selected_alerts = killer_cards + selected_alerts
        if scan_stats.abort_delivery():
            selected_alerts = []
            mandatory_amd_alerts = []
            mandatory_level_breakouts = []
            mandatory_pdh_pdl = []
            log.error("SCAN_TRADE_CARDS_SUPPRESSED reason=too_many_scanner_failures")
        if no_entries:
            selected_alerts = []
            mandatory_amd_alerts = []
            mandatory_level_breakouts = []
            mandatory_pdh_pdl = []
        # Повторяем карточки, чья предыдущая отправка временно не удалась.
        # Они не расходуют лимит новых исходных сигналов.
        # Source retries have been re-run through Unified Guard + Master above;
        # never deliver the old raw outbox independently of the current market.
        await _flush_navigator_outbox(context.application, int(chat_id), state, market)
        # ZIP 31: направленный факт модуля остаётся внутренним, пока его
        # не подтвердит Master. Navigator снова только сопровождает вход.
        proposed_delivery = mandatory_amd_alerts + mandatory_level_breakouts + mandatory_pdh_pdl + [
            text for _priority, text in selected_alerts
        ]
        delivery_alerts = list(dict.fromkeys(proposed_delivery))
        # Global significance gate: detectors/candidates keep every event internally,
        # but a fresh Telegram trade card needs both enough H1 life and enough
        # expected price amplitude. This prevents 1–2 H1 noise and five tiny
        # sideways candles from being presented as an actionable new signal.
        if getattr(cfg, "SIGNAL_SIGNIFICANCE_GATE_ENABLED", True):
            significant_alerts = []
            for source_text in delivery_alerts:
                if not (_alert_pair(source_text) and _direct_signal_side(source_text)):
                    significant_alerts.append(source_text)
                    continue
                # Паттерн не обходит запрет входа после крупного слива.
                # Остальной horizon-gate паттерну не нужен: важен первый close.
                if "🧩 ПАТТЕРН ПОДТВЕРЖДЁН" in source_text:
                    pair = _alert_pair(source_text)
                    side = _direct_signal_side(source_text)
                    early = ohlc_movement.early_entry_check(market.get(pair) or {}, side)
                    if early.get("allow", True):
                        # Stage118: разгон 1–3 большими свечами прямо в уровень.
                        _chase = ohlc_movement.chase_into_level_check(market.get(pair) or {}, side)
                        if not _chase.get("allow", True):
                            early = {**_chase, "impulse_age": _chase.get("run_bars"),
                                     "travel_atr": _chase.get("body_sum_atr")}
                    if early.get("allow", True):
                        significant_alerts.append(source_text)
                    else:
                        try:
                            decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                                reason="final_pattern_early_entry_" + str(early.get("reason") or "unknown"))
                        except Exception:
                            log.exception("SIGNAL_GATE_AUDIT_SKIPPED")
                        log.info(
                            "SIGNAL_INTERNAL_ONLY pair=%s side=%s reason=%s age=%s travel=%s",
                            pair, side, early.get("reason"), early.get("impulse_age"),
                            early.get("travel_atr"),
                        )
                    continue
                try:
                    significance = signal_navigator.assess_new_signal_significance(
                        source_text, market, strength
                    )
                except Exception:
                    log.exception("SIGNAL_SIGNIFICANCE_GATE_FAILED")
                    significance = {"eligible": False, "reason": "gate_error"}
                if significance.get("eligible", True):
                    significant_alerts.append(source_text)
                else:
                    try:
                        decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                            ctx=decision_journal.significance_observation_context(significance),
                            reason="final_significance_" + str(significance.get("reason") or "unknown"))
                    except Exception:
                        log.exception("SIGNAL_GATE_AUDIT_SKIPPED")
                    log.info(
                        "SIGNAL_INTERNAL_ONLY pair=%s side=%s reason=%s status=%s h1=%s route_atr=%s body_atr=%s eff=%s",
                        _alert_pair(source_text), _direct_signal_side(source_text),
                        significance.get("reason"),
                        significance.get("trade_lifecycle_status"),
                        significance.get("remaining_h1"),
                        significance.get("route_atr"), significance.get("median_body_atr"),
                        significance.get("efficiency"),
                    )
            delivery_alerts = significant_alerts
        memory_scan_stage8.mark("admission_and_gates")
        bundles, dropped_facts = _prepare_context_fail_closed(delivery_alerts, market, strength)
        for reason, raw in dropped_facts:
            log.info(
                "SIGNAL_CONTEXT_INTERNAL pair=%s side=%s reason=%s source=%s",
                _alert_pair(raw), _direct_signal_side(raw), reason, signal_context.source_name(raw),
            )
        # CPI — единый защитный слой поверх всех модулей: сам факт модуля не теряется,
        # но карточка явно запрещает трактовать новостной импульс как готовый вход.
        try:
            cpi_events = newsmod.load_events()
        except Exception:
            log.exception("CPI guard calendar")
            cpi_events = []
        # Stage37: AMD / обязательный пробой / PDH-PDL не тратят лимит антиспама.
        mandatory_noise_set = set(mandatory_amd_alerts + mandatory_level_breakouts + mandatory_pdh_pdl)
        for bundle in bundles:
            source_text = bundle.get("source_text") or bundle["primary"]
            allied_texts = [source_text] + list(bundle.get("allies") or [])
            if any(_event_already_delivered(state, _source_event_id(item)) for item in allied_texts):
                log.warning("DUPLICATE_EVENT_BLOCKED pair=%s side=%s", bundle.get("pair"), bundle.get("side"))
                if getattr(cfg, "STAGE88_JOURNAL_SILENT_EXITS", True):
                    # Stage88 (F88-2): after context ALLOWED this exit left no row.
                    try:
                        decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                            bundle.get("allies") or [], bundle.get("ctx") or {},
                            reason="final_duplicate_event_already_delivered")
                    except Exception:
                        log.exception("DUPLICATE_EVENT_JOURNAL_SKIPPED")
                if "📦 ВЫХОД ИЗ ЗОНЫ КОНСОЛИДАЦИИ" in source_text:
                    try: consolidation_zone.mark_delivered(source_text)
                    except Exception: log.exception("Consolidation duplicate ack")
                continue
            pair = bundle.get("pair") or _alert_pair(source_text)
            direct_side = bundle.get("side") or _direct_signal_side(source_text)
            if pair and direct_side and not cooldown_ok(state, pair, direct_side, signal_context.source_name(source_text)):
                log.info("SIGNAL_COOLDOWN_SKIP pair=%s side=%s", pair, direct_side)
                try:
                    decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                        bundle.get("allies") or [], bundle.get("ctx") or {}, "final_cooldown")
                except Exception:
                    log.exception("SIGNAL_GATE_AUDIT_SKIPPED")
                continue
            matching_master = _master_result_for(pair, direct_side, master_results)
            # A directional trade with an unparseable side must not silently
            # become a "neutral" card exempt from Master and ZigZag.
            if pair and not direct_side and re.search(r"(?im)^[^\w\n]*Направление(?:\s+\w+)?:", source_text):
                log.error("SIGNAL_UNRECOGNIZED_SIDE pair=%s source=%s", pair, signal_context.source_name(source_text))
                try:
                    decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                        bundle.get("allies") or [], bundle.get("ctx") or {}, "final_unrecognized_direction")
                except Exception:
                    log.exception("SIGNAL_GATE_AUDIT_SKIPPED")
                continue
            if not _master_allows_delivery(pair, direct_side, master_results):
                log.info("SIGNAL_MASTER_BLOCK pair=%s side=%s reason=no_master_confirmation", pair, direct_side)
                try:
                    decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                        bundle.get("allies") or [], bundle.get("ctx") or {}, "final_master_not_confirmed")
                except Exception:
                    log.exception("SIGNAL_GATE_AUDIT_SKIPPED")
                continue
            if pair and direct_side and not signal_allowed_by_h4_zigzag(pair, market.get(pair) or {}, direct_side):
                log.info("SIGNAL_H4_ZIGZAG_BLOCK pair=%s side=%s", pair, direct_side)
                try:
                    decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                        bundle.get("allies") or [], bundle.get("ctx") or {}, "final_h4_zigzag")
                except Exception:
                    log.exception("SIGNAL_GATE_AUDIT_SKIPPED")
                continue
            # Final source-specific revalidation: even the highest-ranked
            # primary and every attached allied source must still be eligible.
            try:
                final_reviews = [signal_release_guard.review(item, market, candidate_alerts, source_ids, cache=trap_cache)
                                 for item in allied_texts]
            except Exception:
                # Stage78 (F78-1, same class): a code error in ONE pair's final
                # recheck blocked every remaining pair of the scan. Fail closed
                # for this card only.
                if not getattr(cfg, "STAGE78_TRADE_SEND_ISOLATED", True):
                    raise
                log.exception("UNIFIED_FINAL_RECHECK_FAILED pair=%s", pair)
                try:
                    decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                                                  reason="final_unified_recheck_error")
                except Exception:
                    log.exception("UNIFIED_FINAL_JOURNAL_FAILED")
                continue
            if any(not verdict.allowed for verdict in final_reviews):
                for verdict in final_reviews:
                    signal_release_guard.journal(verdict, _source_event_id(source_text))
                log.warning("UNIFIED_FINAL_BLOCK pair=%s reasons=%s", pair,
                            ",".join(x.reason for x in final_reviews if not x.allowed))
                try:
                    decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                                                  reason="final_unified_recheck")
                except Exception:
                    log.exception("UNIFIED_FINAL_JOURNAL_FAILED")
                continue
            # Do not call this MASTER_CONFIRMED unless the Master actually
            # produced a matching verdict (e.g. it may be disabled in config).
            try:
                decision_journal.record_stage(
                    source_text, market, strength,
                    "MASTER_CONFIRMED" if matching_master is not None else "DELIVERY_GATES_PASSED",
                    bundle.get("allies") or [], bundle.get("ctx") or {},
                    "final_delivery_gates_passed",
                    master=matching_master,
                )
            except Exception:
                log.exception("Запись этапа MASTER_CONFIRMED пропущена")
            # LAST-MILE HARD GATE: validate the very Navigator targets that
            # will accompany this Telegram trade BEFORE any delivery or ACK.
            # Earlier context may have used another route, and Patterns skip
            # the general significance gate by design. Neither is an exemption.
            key = (pair, direct_side)
            companion = next((
                (card, navigator_sources[card]) for _p, card in confirmed_alerts
                if (_alert_pair(card), _direct_signal_side(card)) == key
            ), None)
            if not companion:
                try:
                    companion = signal_navigator.build_source_companion(source_text, market, strength)
                except Exception:
                    log.exception("FINAL_NAVIGATOR_BUILD_FAILED pair=%s", pair)
                    companion = None
            try:
                final_route_gate = signal_navigator.validate_final_trade_route(source_text, market, companion)
            except Exception:
                if not getattr(cfg, "STAGE78_TRADE_SEND_ISOLATED", True):
                    raise
                log.exception("FINAL_ROUTE_GATE_FAILED pair=%s", pair)
                final_route_gate = {"eligible": False, "reason": "gate_error"}
            if not final_route_gate.get("eligible"):
                log.warning("FINAL_ROUTE_BLOCK pair=%s side=%s reason=%s", pair, direct_side,
                            final_route_gate.get("reason"))
                try:
                    decision_journal.record_stage(
                        source_text, market, strength, "BLOCKED",
                        bundle.get("allies") or [],
                        {**(bundle.get("ctx") or {}), "final_entry_gate": final_route_gate},
                        "final_route_" + str(final_route_gate.get("reason") or "unknown"),
                        master=matching_master,
                    )
                except Exception:
                    log.exception("FINAL_ROUTE_DECISION_JOURNAL_FAILED")
                continue
            # Stage35: anti-noise over all modules (pair+side, LONG↔SHORT flip,
            # rolling hourly cap, same text). OBSERVE by default: log only.
            noise_text = bundle.get("primary") or source_text
            noise_mandatory = False
            noise_source = signal_context.source_name(source_text)
            try:
                noise_mandatory = any(item in mandatory_noise_set for item in allied_texts)
                noise_verdict = notification_guard.check(state, pair, direct_side, noise_text,
                                                         mandatory=noise_mandatory)
                notification_guard.log_verdict(noise_verdict, pair, direct_side, noise_source)
            except Exception:
                log.exception("NOISE_GUARD_FAILED pair=%s", pair)
                noise_verdict = None
            if noise_verdict is not None and not noise_verdict.allowed and notification_guard.enforce():
                try:
                    decision_journal.record_stage(
                        source_text, market, strength, "BLOCKED",
                        bundle.get("allies") or [], bundle.get("ctx") or {},
                        "final_noise_guard_" + noise_verdict.reason.lower(), master=matching_master)
                except Exception:
                    log.exception("NOISE_GUARD_JOURNAL_FAILED")
                continue
            source_event_id = _source_event_id(source_text)
            _enqueue_source(state, source_text, source_ids.get(source_text) or signal_release_guard.infer_source(source_text))
            save_state(state)
            text = bundle.get("primary") or source_text
            pair_for_cpi = pair or _alert_pair(text)
            cpi_note = newsmod.cpi_pair_guard(pair_for_cpi, cpi_events) if pair_for_cpi else ""
            if cpi_note and cpi_note not in text:
                text = text.rstrip() + "\n\n" + cpi_note
            try:
                mtf = ((bundle.get("ctx") or {}).get("currency_strength_mtf")
                       or multi_tf_currency_strength.inspect(
                           market, pair, direct_side,
                           as_of=multi_tf_currency_strength.signal_h1_close(market, pair)))
                text = text.rstrip() + "\n" + multi_tf_currency_strength.short_note(mtf)
            except Exception:
                log.exception("MULTI_TF_STRENGTH_CARD_FAILED pair=%s", pair)
            source_image = _source_image_for(text, source_text)
            if source_image is None:
                _log_missing_image(source_text, "trade")
            if (patterns is not None and "🧩 ПАТТЕРН ПОДТВЕРЖДЁН" in source_text
                    and source_image is None):
                log.warning("PATTERN_ALERT_IMAGE_UNAVAILABLE pair=%s source=original_pattern", pair)
            companion_inline = companion[0] if companion and _thread_enabled() else None
            if getattr(cfg, "STAGE78_TRADE_SEND_ISOLATED", True):
                card_delivered, navigator_inline = await _deliver_trade_card_isolated(
                    context.application, int(chat_id), text, source_image, companion_text=companion_inline)
                if not card_delivered:
                    # Outbox keeps the source; no ACK, cooldown or noise memory.
                    if getattr(cfg, "STAGE88_JOURNAL_SILENT_EXITS", True):
                        # Stage88 (F88-2): one row per H1 (journal dedup); a later
                        # successful retry still writes SENT.
                        try:
                            decision_journal.record_stage(source_text, market, strength, "BLOCKED",
                                bundle.get("allies") or [], bundle.get("ctx") or {},
                                reason="final_telegram_send_failed_retry_queued")
                        except Exception:
                            log.exception("SEND_FAILED_JOURNAL_SKIPPED")
                    save_state(state)
                    continue
            else:
                navigator_inline = await _deliver_trade_card(context.application, int(chat_id), text, source_image,
                                                             companion_text=companion_inline)
            # Stage45b: every delivered trade card (Killer, OB, Levels, QM …) gets
            # the same H4 → card → M15 entry watch. Patterns register themselves.
            try:
                import pattern_entry_m15
                pattern_entry_m15.register_from_card(source_text, market)
            except Exception:
                log.exception("PATTERN_M15_REGISTER_CARD_FAILED pair=%s", pair)
            if patterns is not None and "🧩 ПАТТЕРН ПОДТВЕРЖДЁН" in source_text:
                # Pattern state/cache is keyed by the original detector text. The
                # displayed primary may be enriched/combined by signal_context/CPI.
                patterns.mark_card_delivered(source_text)
            # Unified delivery acknowledgement: confirmed facts stay PENDING until
            # the exact Telegram card has been delivered successfully.
            for _module in (liquidity_sweep, order_block, breaker_block, smart_money_62_26, daily_high_low, retest_confirmation, ats_reversal_point):
                try:
                    _module.mark_delivered(source_text)
                except Exception:
                    log.exception("DELIVERY_ACK_FAILED module=%s", getattr(_module, "__name__", "unknown"))
            _mark_event_delivered(state, source_event_id)
            for extra in bundle.get("allies") or []:
                _mark_event_delivered(state, _source_event_id(extra))
            _ack_source(state, source_text)
            if pair and direct_side:
                state.setdefault("last_signals", {})[f"{pair}:{direct_side}"] = time.time()
                state.setdefault("last_setups", {})[f"{pair}:{direct_side}:{signal_context.source_name(source_text).strip().upper()}"] = time.time()
            try:
                notification_guard.remember(state, pair, direct_side, noise_source, noise_text,
                                            mandatory=noise_mandatory)
            except Exception:
                log.exception("NOISE_GUARD_REMEMBER_FAILED pair=%s", pair)
            # Stage37: same module name as the journal; file read off the event loop.
            try:
                await asyncio.to_thread(module_weights.observe_delivery,
                                        signal_journal.source_label(text, source_text))
            except Exception:
                log.exception("MODULE_WEIGHT_OBSERVE_FAILED")
            save_state(state)
            delivered_sources = list(allied_texts)
            for delivered_source_text in delivered_sources:
                if "↕️ ZIGZAG —" in delivered_source_text:
                    try:
                        zigzag_scanner.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного ZigZag")
                if "⚖️ ДИСБАЛАНС ПОДТВЕРЖДЁН" in delivered_source_text:
                    try:
                        disbalance.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Disbalance")
                if "⚖️ BPR — BALANCED PRICE RANGE" in delivered_source_text:
                    try:
                        bpr.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного BPR")
                if "🔄 QUASIMODO — QM" in delivered_source_text:
                    try:
                        quasimodo_engine.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Quasimodo")
                if "🏹🎯 KILLER" in delivered_source_text:
                    try:
                        killer_engine.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного KILLER")
                if "IMBALANCE —" in delivered_source_text:
                    try:
                        imbalance.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Imbalance/FVG")
                if getattr(cfg, "AMD_POWER_OF_THREE_ENABLED", True):
                    try:
                        amd_power_of_three.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного AMD")
                if "📅 РИТМ НЕДЕЛИ — КОНТЕКСТ" in delivered_source_text:
                    try:
                        weekly_rhythm_context.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Ритма недели")
                if "🕯 CRT — CANDLE RANGE THEORY" in delivered_source_text:
                    try:
                        crt_candle_range.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного CRT")
                if "📐 РЕАКЦИЯ ОТ СЕТКИ ФИБОНАЧЧИ" in delivered_source_text:
                    try:
                        fibonacci_grid.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Fibonacci")
                if "ICT SILVER BULLET" in delivered_source_text:
                    try:
                        silver_bullet_ict.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Silver Bullet")
                if "🧬 FIB + SMC —" in delivered_source_text:
                    try:
                        fib_smc.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Fib+SMC")
                if "⛓️ CHAIN ENTRY" in delivered_source_text:
                    try:
                        chain_entries.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Chain Entry")
                if "📦 ВЫХОД ИЗ ЗОНЫ КОНСОЛИДАЦИИ" in delivered_source_text:
                    try:
                        consolidation_zone.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленного Consolidation Zone")
                if "🚀 ВЫХОД ИЗ ФАЗЫ" in delivered_source_text or "📦 ФАЗА " in delivered_source_text:
                    try:
                        accumulation_distribution.mark_delivered(delivered_source_text)
                    except Exception:
                        log.exception("Фиксация доставленной фазы накопления/распределения")
            if getattr(cfg, "SIGNAL_JOURNAL_ENABLED", True):
                try:
                    signal_journal.record_sent(
                        text, market, closed_dt, source_text=source_text,
                        route_text=(companion[0] if companion else None),
                        allies=list(bundle.get("allies") or []),
                        nav_sources=(list(companion[1] or []) if companion else None))
                except Exception:
                    log.exception("Запись отправленного сигнала в журнал")
            # Preserve the primary delivered source: ACKs above visit its allies.
            # Find the exact route Navigator will send; it may replace source
            # targets with Pivot stages. Snapshot it BEFORE recording SENT.
            pair = _alert_pair(text)
            direct_side = _direct_signal_side(text)
            # The companion was frozen and checked BEFORE the source was sent.
            # Do not substitute a different route after Telegram delivery.
            matching_master = _master_result_for(pair, direct_side, master_results)
            # Telemetry must never prevent or veto a successfully delivered trade.
            try:
                journal_ctx = dict(bundle.get("ctx") or {})
                journal_ctx["final_entry_gate"] = final_route_gate
                if final_reviews:
                    journal_ctx["h1_release_close_utc"] = final_reviews[0].h1_closed_at
                    journal_ctx["source_release_checks"] = list(final_reviews[0].checks)
                if companion:
                    route = decision_journal.navigator_route_snapshot(companion[0])
                    if route:
                        journal_ctx["route"] = route
                        journal_ctx["route_authoritative"] = True
                        if "tr1_progress" in route:
                            if getattr(cfg, "STAGE48_JOURNAL_REAL_PROGRESS", True):
                                # Stage48: the Navigator trigger route starts AT the
                                # confirmation price (anchor == current), so its
                                # «Путь от старта» is 0% by construction. Writing it
                                # as progress made every SENT row «early, 100% left».
                                # Keep it separately; progress stays the measured
                                # movement_progress value from signal_context.
                                journal_ctx["navigator_tr1_progress"] = route["tr1_progress"]
                            else:
                                journal_ctx["progress"] = route["tr1_progress"]
                                journal_ctx["progress_observed"] = True
                decision_journal.record_sent(
                    source_text, market, strength, bundle.get("allies") or [],
                    journal_ctx, master=matching_master,
                )
            except Exception:
                log.exception("Запись Decision Journal пропущена")
            if companion:
                nav_text, nav_sources = companion
                # Регистрируем маршрут ДО Telegram: lifecycle не зависит от сетевой
                # отправки карточки и сможет сообщить TR1/TR2/TR3/отмену позже.
                signal_navigator.register_card(nav_text, nav_sources, closed_dt)
                if navigator_inline:
                    # Stage46: already delivered inside the signal thread.
                    _mark_navigator_inline_delivered(state, nav_text, source_event_id)
                    save_state(state)
                else:
                    _enqueue_navigator(state, nav_text, source_event_id)
                    save_state(state)
                    await _flush_navigator_outbox(context.application, int(chat_id), state, market)
                if pair and direct_side:
                    state.setdefault("last_signals", {})[f"{pair}:{direct_side}"] = time.time()
                state.setdefault("last_setups", {})[f"{pair}:{direct_side}:{signal_context.source_name(source_text).strip().upper()}"] = time.time()

        # Активные сценарии сопровождаются отдельно от лимита новых сигналов:
        # только близость к цели, завершение либо подтверждённая отмена.
        try:
            for text in signal_navigator.process_lifecycle(market, strength):
                await _send_parts(context.application, int(chat_id), text)
                signal_navigator.mark_lifecycle_delivered(text)
        except Exception:
            log.exception("Сопровождение активного сценария Навигатора")

        # Полные прогнозы от текущей сессии до следующей: семь пар Эхо и
        # семь пар Next Pivot. Это отдельный информационный поток, который не
        # расходует лимит торговых кандидатов и не проходит через Навигатор.
        session_projection_due = (
            briefing.just_opened(
                window_min=int(getattr(cfg, "SESSION_PROJECTIONS_OPEN_WINDOW_MIN", 20))
            )
            or bool(getattr(cfg, "SESSION_PROJECTIONS_CATCH_UP", True))
        )
        if (getattr(cfg, "SESSION_PROJECTIONS_ENABLED", True) and session_projection_due
                and not market_hours.holiday_closed(scan_now)):
            try:
                # Только начало новой сессии: расчёт использует последнюю
                # закрытую H1 и не догоняется произвольно через несколько часов.
                session_events = briefing.session_events(newsmod.load_events())
                for bundle in session_projection_reports.pending_report_bundles(
                        market, session_events, state):
                    try:
                        # Stage47: localisation runs AFTER the 1000-char compaction
                        # and may lengthen it; >1024 UTF-16 made Telegram reject the photo.
                        caption = card_caption.fit_lines(localize_telegram(bundle["caption"]), 1000)
                        image = bundle.get("image")
                        if image is None:
                            raise ValueError("Unified Echo/Pivot/ZigZag image is missing")
                        image.seek(0)
                        message = await context.application.bot.send_photo(
                            chat_id=int(chat_id), photo=image, caption=caption)
                        message_id = getattr(message, "message_id", None)
                        # Only the delivered main briefing freezes canonical Levels.
                        # This separate projection must not overwrite the published labels.
                        session_projection_reports.mark_delivered(state, bundle["key"])
                        save_state(state)
                        log.info("SESSION_ECHO_PIVOT_BUNDLE_SENT message_id=%s key=%s pid=%s",
                                 message_id, bundle["key"], briefing.instance_id())
                    except Exception:
                        # Вся пара считается недоставленной, если album не отправился целиком.
                        log.exception("SESSION_ECHO_PIVOT_BUNDLE_SEND_FAILED key=%s pid=%s",
                                      bundle.get("key", "unknown"), briefing.instance_id())
            except Exception:
                log.exception("SESSION_REPORT_SCAN_FAILED")

        memory_scan_stage8.mark("delivery_and_lifecycle")
        save_state(state)
        log.info(
            "Скан %s OK top=%s scanners_failed=%s/%s",
            datetime.now(timezone.utc).strftime("%H:%M"),
            rank[0][0] if rank else "-",
            scan_stats.failed,
            scan_stats.ran,
        )
    except Exception:
        log.exception("Ошибка скана")



_RUNTIME_JOB_LOCK: asyncio.Lock | None = None
_RUNTIME_CHART_CACHE_LIMIT = max(4, int(os.getenv("RUNTIME_CHART_CACHE_LIMIT", "16")))


def _job_lock() -> asyncio.Lock:
    global _RUNTIME_JOB_LOCK
    if _RUNTIME_JOB_LOCK is None:
        _RUNTIME_JOB_LOCK = asyncio.Lock()
    return _RUNTIME_JOB_LOCK


def _current_rss_mb() -> float | None:
    """Current Linux RSS for Railway telemetry; never affects trading logic."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(float(line.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    return None


def _trim_mapping(mapping: dict, limit: int) -> int:
    """Bound insertion-ordered runtime caches, evicting oldest presentation cards."""
    removed = 0
    while len(mapping) > limit:
        try:
            mapping.pop(next(iter(mapping)))
            removed += 1
        except (StopIteration, RuntimeError):
            break
    return removed


def _trim_runtime_chart_caches(limit: int | None = None) -> int:
    """Prevent blocked/duplicate chart snapshots from accumulating for days.

    These dicts are presentation-only caches. Durable lifecycle state stays in
    STATE_DIR JSON/SQLite and is not touched here.
    """
    cap = max(4, int(limit or _RUNTIME_CHART_CACHE_LIMIT))
    specs = (
        (silver_bullet_ict, "_PENDING_CARDS"),
        (liquidity_sweep, "_LAST_CHART_CARDS"),
        (bpr, "_PENDING_CARDS"),
        (quasimodo_engine, "_PENDING_CARDS"),
        (retest_confirmation, "_RETEST_CHART_CACHE"),
        (chain_entries, "_PENDING_CARDS"),
        (daily_high_low, "_PENDING_CARDS"),
        (accumulation_distribution, "_PENDING_CARDS"),
        (ats_reversal_point, "_LAST_CHART_CARDS"),
        (imbalance, "_PENDING_CARDS"),
        (crt_candle_range, "_PENDING_CARDS"),
        (smart_money_62_26, "_LAST_CHART_CARDS"),
        (breaker_block, "_LAST_CHART_CARDS"),
        (disbalance, "_PENDING_CARDS"),
        (order_block, "_LAST_CHART_CARDS"),
        (poc_profile, "_LAST_CHART_CARDS"),
        (fibonacci_grid, "_PENDING_CARDS"),
        (amd_power_of_three, "_PENDING_CARDS"),
        (zigzag_scanner, "_PENDING_CARDS"),
        (consolidation_zone, "_PENDING_CARDS"),
        (weekly_rhythm_context, "_PENDING_CARDS"),
        (levels, "_PENDING_CARDS"),
        (fib_smc, "_PENDING_CARDS"),
        (h4_open_sweep, "_PENDING_CARDS"),
        (h4_open_drive, "_PENDING_CARDS"),
        (rejection_block_d1, "_PENDING_CARDS"),
        (ict_entry_models, "_PENDING_CARDS"),
    )
    if patterns is not None:
        specs = specs + ((patterns, "_PENDING_CARDS"),)
    removed = 0
    for module, attr in specs:
        cache = getattr(module, attr, None)
        if isinstance(cache, dict):
            removed += _trim_mapping(cache, cap)
    return removed


async def _run_serialized_runtime_job(name: str, impl, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Run only one heavy Forex runtime pass at once.

    scan_job and briefing_job are offset by seconds but both build the full market
    snapshot. If one is still alive when the other starts, skip the duplicate pass
    instead of holding two full analysis trees/images in RAM simultaneously.
    """
    lock = _job_lock()
    if lock.locked():
        log.warning("RUNTIME_JOB_SKIPPED_BUSY name=%s", name)
        return
    async with lock:
        before = _current_rss_mb()
        if name == "scan_job":
            try:
                memory_scan_stage8.begin_scan()
            except Exception:
                log.exception("RUNTIME_SCAN_STAGE8_BEGIN_FAILED")
        try:
            await impl(context)
        finally:
            if name == "scan_job":
                try:
                    memory_scan_stage8.finish_scan()
                except Exception:
                    log.exception("RUNTIME_SCAN_STAGE8_END_FAILED")
            removed = _trim_runtime_chart_caches()
            gc.collect()
            after = _current_rss_mb()
            log.info(
                "RUNTIME_MEMORY name=%s rss_before_mb=%s rss_after_mb=%s chart_cache_evicted=%s",
                name, before, after, removed,
            )
            # Informational memory accounting and an optional, rate-limited
            # release of already-free glibc pages. Never touches signals.
            try:
                memory_runtime.post_job(name, before_mb=before, evicted=removed)
            except Exception:
                log.exception("RUNTIME_MEMORY_DETAIL_FAILED")


async def briefing_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run_serialized_runtime_job("briefing_job", _briefing_job_impl, context)


async def scan_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run_serialized_runtime_job("scan_job", _scan_job_impl, context)

def main() -> None:
    token = env("TELEGRAM_TOKEN")
    env("TWELVE_DATA_API_KEY")
    state_dir = os.getenv("STATE_DIR", "").strip()
    if state_dir:
        dest = Path(state_dir)
        dest.mkdir(parents=True, exist_ok=True)
        log.info("STATE_DIR=%s persist=%s", dest, dest / "state.json")
    else:
        log.warning(
            "STATE_DIR не задан: state.json рядом с кодом пропадёт после рестарта контейнера"
        )
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", _owner_handler(cmd_start)))
    app.add_handler(CommandHandler("status", _owner_handler(cmd_status)))
    app.add_handler(CommandHandler("storage", _owner_handler(cmd_storage)))
    app.add_handler(CommandHandler("storage_archive", _owner_handler(cmd_storage_archive)))
    app.add_handler(CommandHandler("now", _owner_handler(cmd_now)))
    app.add_handler(CommandHandler("pair", _owner_handler(cmd_pair)))
    app.add_handler(CommandHandler("briefing", _owner_handler(cmd_briefing)))
    app.add_handler(CommandHandler("briefing_full", _owner_handler(cmd_briefing)))
    app.add_handler(CommandHandler("patterns_history", _owner_handler(cmd_patterns_history)))
    app.add_handler(CommandHandler("pattern_image_status", _owner_handler(cmd_pattern_image_status)))
    app.add_handler(CommandHandler("ohlc_sources", cmd_ohlc_sources))
    app.add_handler(CommandHandler("ohlc_timebase", cmd_ohlc_timebase))
    app.add_handler(CommandHandler("ohlc_conflicts", _owner_handler(cmd_ohlc_conflicts)))
    app.add_handler(CommandHandler("ohlc_triplet", _owner_handler(cmd_ohlc_triplet)))
    app.add_handler(CommandHandler("ohlc_verify", cmd_ohlc_verify))
    app.add_handler(CommandHandler("patterns_formation", _owner_handler(cmd_patterns_formation)))
    app.add_handler(CommandHandler("diagnostics", _owner_handler(cmd_diagnostics)))
    app.add_handler(CommandHandler("module_weights", _owner_handler(cmd_module_weights)))
    app.add_handler(CommandHandler("module_replay", _owner_handler(cmd_module_replay)))
    app.add_handler(CommandHandler("h1_blocks", _owner_handler(cmd_h1_blocks)))
    app.add_handler(CommandHandler("strength_replay", _owner_handler(cmd_strength_replay)))
    app.add_handler(CommandHandler("disbalance_calibration", _owner_handler(cmd_disbalance_calibration)))
    app.add_handler(CommandHandler("quality_calibration", _owner_handler(cmd_quality_calibration_29e)))
    app.add_handler(CommandHandler("w1_finality", _owner_handler(cmd_w1_finality)))
    app.add_handler(CommandHandler("pdh_pdl_audit", _owner_handler(cmd_pdh_pdl_audit)))
    app.add_handler(CommandHandler("storage_growth", _owner_handler(cmd_storage_growth)))
    app.add_handler(CommandHandler("h1_backfill", _owner_handler(cmd_h1_backfill)))
    app.add_handler(CommandHandler("h4sweep", _owner_handler(cmd_h4sweep)))
    app.add_handler(CommandHandler("h4sweep_backtest", _owner_handler(cmd_h4sweep_backtest)))
    app.add_handler(CommandHandler("h4drive", _owner_handler(cmd_h4drive)))
    app.add_handler(CommandHandler("h4drive_backtest", _owner_handler(cmd_h4drive_backtest)))
    app.add_handler(CommandHandler("ict4", _owner_handler(cmd_ict4)))
    app.add_handler(CommandHandler("ict4_backtest", _owner_handler(cmd_ict4_backtest)))
    app.add_handler(CommandHandler("rb", _owner_handler(cmd_rb)))
    app.add_handler(CommandHandler("rb_stats", _owner_handler(cmd_rb_stats)))
    app.add_handler(CommandHandler("audit_export", _owner_handler(cmd_audit_export)))
    app.add_handler(MessageHandler(filters.COMMAND, _owner_handler(cmd_unknown)))     # последним
    app.job_queue.run_repeating(scan_job, interval=cfg.SCAN_EVERY_MINUTES * 60, first=20)
    app.job_queue.run_repeating(briefing_job, interval=cfg.SCAN_EVERY_MINUTES * 60, first=45)
    log.info("Бот запущен.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
