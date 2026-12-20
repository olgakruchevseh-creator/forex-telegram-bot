"""Сессионный брифинг. Анализ пар и сила валют берутся из analysis.py."""
from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import requests

import config as cfg
from analysis import (
    Candle,
    PairStack,
    analyze_tf,
    build_stack,
    closed_candles,
    currency_strength,
    rank_currencies,
    split_pair,
)
import news as newsmod
import session_cycle_context
import pump_dump_context
import divergence_context
import market_regime
import pullback_regime
import market_direction_regime
import briefing_strength_verified
import direction_consistency
import weekly_bias_context
import weekly_rhythm_context

log = logging.getLogger("fxbot.briefing")
_LEVELS_BRIEF_CACHE: dict[str, dict] = {}  # Stage30A-fix B1, display-only
_DIVERGENCE_RU = {  # Stage30A-fix B4: no internal codes in Telegram text
    "MACD_H_REGULAR_BULLISH": "бычья дивергенция MACD-гистограммы",
    "MACD_H_REGULAR_BEARISH": "медвежья дивергенция MACD-гистограммы",
    "RSI_REGULAR_BULLISH": "бычья дивергенция RSI",
    "RSI_REGULAR_BEARISH": "медвежья дивергенция RSI",
    "RSI_HIDDEN_BULLISH": "скрытая бычья дивергенция RSI",
    "RSI_HIDDEN_BEARISH": "скрытая медвежья дивергенция RSI",
    # Stage30C C2: SMT was missing, so 4 of 7 pairs printed a generic
    # «дивергенция подтверждена» while the divergence went AGAINST the scenario.
    "SMT_BULLISH": "бычья SMT-дивергенция",
    "SMT_BEARISH": "медвежья SMT-дивергенция",
}


def _divergence_note(div, direction: int) -> str:
    """Forecast suffix: what the divergence is and whether it helps the scenario."""
    if not div or not getattr(div, "confirmed", False):
        return ""
    text = _divergence_ru(div.kind)
    if not getattr(cfg, "STAGE30C_DIVERGENCE_SIDE", True):
        return f" · {text}"
    peer = str(getattr(div, "peer", "") or "")
    if peer and str(div.kind).startswith("SMT_"):
        text += f" ({peer} не подтвердил экстремум)"
    side = int(getattr(div, "direction", 0) or 0)
    if side and direction:
        text += " · за сценарий" if side == direction else " · ПРОТИВ сценария"
    return f" · {text}"


def _levels_signature(snapshot: dict) -> tuple:
    """Zone bounds + status per side; used only to log a frozen-map difference."""
    def rows(key):
        out = []
        for z in (snapshot or {}).get(key) or ():
            if isinstance(z, dict):
                out.append((round(float(z.get("low") or 0), 6), round(float(z.get("high") or 0), 6),
                            str(z.get("status") or z.get("lifecycle") or "")))
            else:
                out.append(str(z))
        return tuple(out)
    return rows("current_zones"), rows("supports"), rows("resistances")


def _invalidation_levels(symbol: str, by_tf: dict, zz: dict) -> dict | None:
    """Stage32 B2: price that cancels a LONG/SHORT scenario per TF.

    LONG is cancelled by a closed H1 below the last confirmed ZigZag low of
    that TF minus a small ATR buffer; SHORT mirrors it above the last high.
    No confirmed swing -> no level (never invented).
    """
    if not getattr(cfg, "STAGE32_BRIEF_INVALIDATION", True):
        return None
    from analysis import atr as _atr
    bars = closed_candles((by_tf or {}).get("H1") or [], 60)
    if len(bars) < 15:
        return None
    av = float(_atr(bars, 14) or 0.0)
    buf = av * float(getattr(cfg, "STAGE32_INVALIDATION_BUFFER_ATR", 0.12))
    out: dict = {"close": float(bars[-1].close)}
    for tf, ext in ((zz or {}).get("last_extremes") or {}).items():
        lo, hi = float(ext.get("low") or 0.0), float(ext.get("high") or 0.0)
        out[tf] = {"LONG": lo - buf if lo > 0 else None, "SHORT": hi + buf if hi > 0 else None}
    return out


def invalidation_text(b: "PairBrief", side: Optional[str], tf: str) -> str:
    """One line «Отмена: …» for a LONG/SHORT scenario; '' when disabled."""
    if not side or not getattr(cfg, "STAGE32_BRIEF_INVALIDATION", True):
        return ""
    inv = getattr(b, "invalidation", None) or {}
    level = (inv.get(tf) or {}).get(side)
    if not inv:
        return ""  # no data at all (e.g. ZigZag failed): stay silent, do not guess
    if not level:
        return f"Отмена ({tf}): нет подтверждённого свинга ZigZag {tf} — уровень не задан"
    d = 3 if "JPY" in b.symbol else 5
    close = float(inv.get("close") or 0.0)
    word = "ниже" if side == "LONG" else "выше"
    broken = close and ((side == "LONG" and close < level) or (side == "SHORT" and close > level))
    if broken:
        return (f"Отмена ({tf}): закрытие H1 {word} {level:.{d}f} — УЖЕ произошло "
                f"(close {close:.{d}f}), сценарий под вопросом")
    return f"Отмена ({tf}): закрытие H1 {word} {level:.{d}f} (свинг ZigZag {tf} ± 0.12 ATR)"


def invalidation_broken(b: "PairBrief", side: Optional[str], tf: str) -> bool:
    """True, если последняя закрытая H1 уже за уровнем отмены сценария."""
    inv = getattr(b, "invalidation", None) or {}
    level = (inv.get(tf) or {}).get(side) if side else None
    close = float(inv.get("close") or 0.0)
    if not level or not close:
        return False
    return (side == "LONG" and close < level) or (side == "SHORT" and close > level)


def _divergence_ru(kind) -> str:
    if not getattr(cfg, "STAGE30A_DIVERGENCE_RU", True):
        return str(kind)
    return _DIVERGENCE_RU.get(str(kind or ""), "дивергенция подтверждена")
LOCAL_TZ = ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))
TD_URL = "https://api.twelvedata.com/time_series"

SESSION_ORDER = ["ASIA", "EUROPE", "AMERICA"]


@dataclass
class IndexView:
    symbol: str
    price: float
    change_pct: float
    structure: str
    phase: str
    adx: float
    bias: int
    available: bool = True
    cached: bool = False
    closed_h1: str = ""
    source: str = ""


@dataclass
class PairBrief:
    symbol: str
    stack: Optional[PairStack]
    d1: str
    h4: str
    h1: str
    m15: str
    zigzag: str
    agree: str
    agree_n: int
    gap: float
    state: str
    side: Optional[str]
    score: float
    news_near: bool
    confidence: int = 0
    zigzag_h4_side: int = 0
    zigzag_h4_mixed: bool = False
    w1: str = "нет данных"
    m5: str = "нет данных"
    position: str = "ФАЗА НЕ ПОДТВЕРЖДЕНА"
    amd: str = "ФАЗА НЕ ПОДТВЕРЖДЕНА"
    context_alignment: int = 0
    context_support: int = 0
    context_against: int = 0
    strength_relation: str = ""
    character_matrix_score: float = 50.0
    character_matrix_band: str = "СМЕШАННО"
    weekly_bias: dict | None = None
    adaptive_direction: dict | None = None
    weekly_rhythm: object | None = None
    levels_brief: dict | None = None
    # False when the verified H1 strength was unavailable: gap 0.0 is then
    # "unknown", not "equal strength".
    strength_known: bool = True
    # Stage32 B2: «what cancels the scenario» (display only). TF -> dict
    # {"LONG": level, "SHORT": level, "close": last closed H1 close}.
    invalidation: dict | None = None


def now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone(LOCAL_TZ)


def sessions() -> list[dict]:
    raw = getattr(cfg, "SESSIONS", None)
    if raw:
        return raw
    return [
        {"key": "ASIA", "name": "АЗИАТСКАЯ СЕССИЯ", "start_hm": "00:00"},
        {"key": "EUROPE", "name": "ЕВРОПЕЙСКАЯ СЕССИЯ", "start_hm": "09:00"},
        {"key": "AMERICA", "name": "АМЕРИКАНСКАЯ СЕССИЯ", "start_hm": "15:00"},
    ]


def session_by_key(key: str) -> dict:
    items = sessions()
    for s in items:
        if s["key"] == key:
            return s
    return items[0]


def current_session(now: Optional[datetime] = None) -> dict:
    now = now or now_local()
    hm = now.strftime("%H:%M")
    items = sessions()
    chosen = items[0]
    for s in items:
        if hm >= s["start_hm"]:
            chosen = s
    return chosen


def next_session(now: Optional[datetime] = None) -> tuple[dict, datetime]:
    now = now or now_local()
    cur = current_session(now)
    items = sessions()
    keys = [s["key"] for s in items]
    nxt = items[(keys.index(cur["key"]) + 1) % len(items)]
    h, m = map(int, nxt["start_hm"].split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if start <= now:
        start += timedelta(days=1)
    return nxt, start


def session_window(now: Optional[datetime] = None) -> tuple[dict, datetime, datetime]:
    now = now or now_local()
    cur = current_session(now)
    h, m = map(int, cur["start_hm"].split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if start > now:
        start -= timedelta(days=1)
    _, nxt_start = next_session(now)
    return cur, start.astimezone(timezone.utc), nxt_start.astimezone(timezone.utc)


def briefing_id(now: Optional[datetime] = None) -> str:
    now = now or now_local()
    sess = current_session(now)
    h, m = map(int, sess["start_hm"].split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if start > now:
        start -= timedelta(days=1)
    return f"{start.strftime('%Y-%m-%d')}:{sess['key']}"


def just_opened(now: Optional[datetime] = None, window_min: int = 12) -> bool:
    now = now or now_local()
    sess = current_session(now)
    h, m = map(int, sess["start_hm"].split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if start > now:
        return False
    return 0 <= (now - start).total_seconds() <= window_min * 60


def _dir_word(bias: int) -> str:
    if bias > 0:
        return "LONG"
    if bias < 0:
        return "SHORT"
    return "НЕЙТРАЛЬНО"


def _tf_status(stack: Optional[PairStack], key: str) -> str:
    """LONG / SHORT / RANGE только по валидному расчёту. Иначе «нет данных»."""
    if not stack or key not in stack.views:
        return "нет данных"
    v = stack.views[key]
    if v.bias > 0:
        return "LONG"
    if v.bias < 0:
        return "SHORT"
    phase = (v.phase or "").lower()
    struct = (v.structure or "").lower()
    if "флэт" in phase or "консолидац" in phase or "сжатие" in struct:
        return "RANGE"
    return "неясно"


def _arrow(bias: int) -> str:
    if bias > 0:
        return "↑"
    if bias < 0:
        return "↓"
    return "•"


def _tf_bias(stack: Optional[PairStack], key: str) -> int:
    if not stack:
        return 0
    v = stack.views.get(key)
    return v.bias if v else 0


def _tf_label(stack: Optional[PairStack], key: str) -> str:
    return _tf_status(stack, key)


def _zigzag_line(stack: Optional[PairStack]) -> str:
    if not stack:
        return "—"
    v = stack.views.get("H4") or stack.views.get("H1") or stack.views.get("D1")
    if not v:
        return "—"
    return f"{_arrow(v.bias)} {v.structure}"


def classify_state(stack: Optional[PairStack]) -> str:
    if not stack:
        return "НЕТ ДАННЫХ"
    have = [k for k in ("D1", "H4", "H1") if stack.views.get(k)]
    if len(have) < 2:
        return "НЕТ ДАННЫХ"
    d1, h4, h1, m15, m5 = (_tf_bias(stack, k) for k in ("D1", "H4", "H1", "M15", "M5"))
    majors = [d1, h4, h1]
    if d1 and h4 and d1 == h4 == h1:
        return f"ТРЕНД {_dir_word(d1)}"
    if d1 and h4 and d1 == h4 and h1 and h1 != d1:
        return f"ОТКАТ {'ВНИЗ' if h1 < 0 else 'ВВЕРХ'}"
    if d1 and h4 and h4 != d1 and h1 == h4:
        return f"ЛОКАЛЬНЫЙ ИМПУЛЬС {_dir_word(h4)}"
    if d1 and h4 and d1 == h4:
        struct = ""
        dv = stack.views.get("D1")
        if dv and "смена" in (dv.structure or ""):
            return f"ПОДТВЕРЖДЁННЫЙ РАЗВОРОТ {_dir_word(d1)}"
        return f"ТРЕНД {_dir_word(d1)}"
    if getattr(cfg, "BRIEFING_STATE_D1_NEUTRAL_BRANCHES", True):
        if not d1 and h4 and h1 == h4:
            return f"ИМПУЛЬС H4 {_dir_word(h4)} · D1 НЕЙТРАЛЕН"
        if d1 and not h4 and h1 == d1:
            return f"ТРЕНД D1 {_dir_word(d1)} · H4 НЕЙТРАЛЕН"
    # Один M15 среди нейтральных H1/M5 — ещё не локальный импульс.
    # Требуется настоящее большинство двух младших таймфреймов из трёх.
    lower = (h1, m15, m5)
    lower_up = sum(value > 0 for value in lower)
    lower_down = sum(value < 0 for value in lower)
    if not d1 and not h4 and lower_up >= 2 and lower_up > lower_down:
        return "ЛОКАЛЬНЫЙ ИМПУЛЬС LONG"
    if not d1 and not h4 and lower_down >= 2 and lower_down > lower_up:
        return "ЛОКАЛЬНЫЙ ИМПУЛЬС SHORT"
    flat = 0
    unclear = 0
    for k in ("D1", "H4", "H1"):
        st = _tf_status(stack, k)
        if st == "RANGE":
            flat += 1
        elif st in ("нет данных", "неясно"):
            unclear += 1
    if flat >= 2:
        return "RANGE"
    if unclear >= 2:
        return "НЕТ ДАННЫХ"
    return "СМЕШАННО"


def agree_score(stack: Optional[PairStack]) -> tuple[str, int]:
    if not stack:
        return "0/3", 0
    dirs = [_tf_bias(stack, k) for k in ("D1", "H4", "H1")]
    live = [d for d in dirs if d != 0]
    if not live:
        return "0/3", 0
    up = sum(1 for d in dirs if d > 0)
    down = sum(1 for d in dirs if d < 0)
    n = max(up, down)
    return f"{n}/3", n


def technical_pair_side(brief: PairBrief) -> Optional[str]:
    """Direction of D1/H4/H1 consensus without using currency strength."""
    d1 = _tf_bias(brief.stack, "D1")
    h4 = _tf_bias(brief.stack, "H4")
    h1 = _tf_bias(brief.stack, "H1")
    core = [d1, h4, h1]
    up = sum(1 for x in core if x > 0)
    down = sum(1 for x in core if x < 0)
    # Majority of D1/H4/H1 defines the active technical side.
    # A 2/3 split is still directional; the dissenting TF is reflected in agreement/state.
    if up >= 2:
        return "LONG"
    if down >= 2:
        return "SHORT"
    return None



def _side_int(side: Optional[str]) -> int:
    return 1 if side == "LONG" else (-1 if side == "SHORT" else 0)


def _strength_relation(gap: float, side: Optional[str]) -> str:
    if not side or abs(gap) <= 0.03:
        return "нейтрально"
    supports = (side == "LONG" and gap > 0) or (side == "SHORT" and gap < 0)
    return "поддерживает направление" if supports else "против направления"


def _briefing_context(symbol: str, by_tf: dict, side: Optional[str], strength: Optional[dict[str, float]] = None, events=None, now_utc=None) -> tuple[int, int, int]:
    """Grouped internal confluence. Related SMC tools are not counted as separate votes."""
    si = _side_int(side)
    if not si:
        return 0, 0, 0
    groups: list[int] = []
    # Group 1: impulse. One fresh displacement is one vote, regardless of timeframe.
    try:
        import displacement
        d = displacement.confirm_direction(by_tf or {}, side)
        groups.append(1 if d else 0)
    except Exception:
        log.exception("Displacement context %s", symbol)
    # Group 2: dealing range / liquidity. Collapse PD + IRL + ERL into one vote.
    liquidity=[]
    for mod_name in ("premium_discount", "htf_irl", "erl"):
        try:
            mod=__import__(mod_name)
            c=mod.analyze_symbol(symbol, by_tf or {}, si)
            if c is not None:
                liquidity.append(int(getattr(c,"alignment",0)))
        except Exception:
            log.exception("%s context %s", mod_name, symbol)
    if liquidity:
        total=sum(liquidity)
        groups.append(1 if total>0 else (-1 if total<0 else 0))
    # Group 3: BPR reaction. Kept separate because it requires a confirmed LTF reaction.
    try:
        import bpr
        c=bpr.analyze_symbol(symbol, by_tf or {}, si)
        if c is not None:
            groups.append(int(getattr(c,"alignment",0)))
    except Exception:
        log.exception("BPR context %s", symbol)
    # Group 4: value / execution confluence. POC and Fib+SMC are collapsed
    # into one vote because both describe where price is likely to react.
    value_votes=[]
    try:
        import poc_profile
        e=poc_profile.detect(symbol, by_tf or {}, strength or {})
        if e and e.get("side") in ("LONG", "SHORT"):
            value_votes.append(1 if e.get("side") == side else -1)
    except Exception:
        log.exception("POC context %s", symbol)
    try:
        import fib_smc
        e=fib_smc.detect_setup(symbol, by_tf or {}, strength or {}, events=events, now_utc=now_utc)
        if e and e.get("side") in ("LONG", "SHORT"):
            value_votes.append(1 if e.get("side") == side else -1)
    except Exception:
        log.exception("Fib+SMC context %s", symbol)
    if value_votes:
        total=sum(value_votes)
        groups.append(1 if total>0 else (-1 if total<0 else 0))

    # Group 5: confirmed impulse / range expansion. CRT and Disbalance are
    # one family here so the same expansion is never counted twice.
    impulse2=[]
    try:
        import crt_candle_range
        h1=closed_candles((by_tf or {}).get("H1") or [], 60)
        h4=closed_candles((by_tf or {}).get("H4") or [], 240)
        m15=closed_candles((by_tf or {}).get("M15") or [], 15)
        e=crt_candle_range.detect_crt(symbol, h1, h4, m15, strength or {})
        if e and e.get("side") in ("LONG", "SHORT"):
            impulse2.append(1 if e.get("side") == side else -1)
    except Exception:
        log.exception("CRT context %s", symbol)
    try:
        import disbalance
        e=disbalance.analyze_symbol(symbol, by_tf or {}, strength or {})
        if e and getattr(e, "side", None) in ("LONG", "SHORT"):
            impulse2.append(1 if e.side == side else -1)
    except Exception:
        log.exception("Disbalance context %s", symbol)
    if impulse2:
        total=sum(impulse2)
        groups.append(1 if total>0 else (-1 if total<0 else 0))
    # Shared Market State is one bounded context family. It is deliberately not
    # decomposed into regime/liquidity/exhaustion votes, preventing double weight.
    try:
        import market_state
        ms = market_state.build(symbol, by_tf or {}, si)
        ms_vote = 0
        if ms.exhaustion and ms.exhaustion.exhausted:
            ms_vote -= 1
        elif ms.liquidity and float(ms.liquidity.confidence or 0) >= 65:
            ms_vote += 1
        groups.append(ms_vote)
    except Exception:
        log.exception("Market State context %s", symbol)
    support=sum(v>0 for v in groups); against=sum(v<0 for v in groups)
    return support-against, support, against

def session_pair_side(brief: PairBrief) -> Optional[str]:
    """Текущее направление сессии: свежие H1/M15 + сила, H4 только как veto.

    D1 остаётся старшим контекстом и не может заставить брифинг показывать
    устаревшее направление текущей сессии.
    """
    h4 = _tf_bias(brief.stack, "H4")
    h1 = _tf_bias(brief.stack, "H1")
    m15 = _tf_bias(brief.stack, "M15")
    if not h1 or not m15 or h1 != m15:
        return None
    side = "LONG" if h1 > 0 else "SHORT"
    min_gap = float(getattr(cfg, "BRIEFING_SESSION_MIN_STRENGTH_GAP", 0.03))
    if side == "LONG" and brief.gap < min_gap:
        return None
    if side == "SHORT" and brief.gap > -min_gap:
        return None
    # H4 против свежей H1/M15 = переход, а не подтверждённое направление сессии.
    if h4 and h4 != h1:
        return None
    return side


def pair_side(brief: PairBrief) -> Optional[str]:
    return session_pair_side(brief)


def _stage27c_partial_trend(state: str) -> bool:
    return (getattr(cfg, "STAGE27C_BRIEFING_PARTIAL_TREND_BONUS", True)
            and str(state).startswith("ТРЕНД") and "НЕЙТРАЛЕН" in state)


def _stage27c_strength_rank(scores: dict[str, float], currency: str) -> int | None:
    """Use ranks only when ALL eight verified currency scores are available."""
    if not scores or not all(c in scores for c in cfg.CURRENCIES):
        return None
    try:
        ordered = sorted(cfg.CURRENCIES, key=lambda c: (-float(scores[c]), c))
    except (TypeError, ValueError):
        return None
    return ordered.index(currency) + 1 if currency in ordered else None


def leader_confidence(brief: PairBrief) -> int:
    conf = 58 + brief.agree_n * 7
    if abs(brief.gap) >= cfg.PAIR_STRENGTH_MIN:
        conf += 8
    elif abs(brief.gap) >= 0.05:
        conf += 4
    m15 = _tf_bias(brief.stack, "M15")
    if brief.side == "LONG" and m15 > 0:
        conf += 6
    elif brief.side == "SHORT" and m15 < 0:
        conf += 6
    if _stage27c_partial_trend(brief.state):
        conf += 2
    elif "ТРЕНД" in brief.state:
        conf += 5
    if brief.zigzag_h4_mixed:
        conf -= 8
    elif brief.zigzag_h4_side and ((brief.side == "LONG" and brief.zigzag_h4_side > 0) or (brief.side == "SHORT" and brief.zigzag_h4_side < 0)):
        conf += 4
    # При умеренной силе техническое согласие допустимо для лидера, но высокая
    # оценка 88–92% была бы вводящей в заблуждение.
    gap = abs(brief.gap)
    if gap < 0.10:
        conf = min(conf, 82)
    elif gap < cfg.PAIR_STRENGTH_MIN:
        conf = min(conf, 86)
    return max(62, min(92, int(round(conf))))


def current_position(stack: Optional[PairStack], zigzag_h4_side: int = 0, by_tf: Optional[dict] = None, symbol: str = "") -> str:
    """Старший маршрут против текущего движения; ZigZag защищает от ложного ярлыка отката."""
    if not stack:
        return "НЕТ ДАННЫХ"

    def consensus(keys: tuple[str, ...]) -> int:
        values = [_tf_bias(stack, key) for key in keys]
        up, down = sum(v > 0 for v in values), sum(v < 0 for v in values)
        if up >= 2 and up > down:
            return 1
        if down >= 2 and down > up:
            return -1
        return 0

    primary = consensus(("W1", "D1", "H4"))
    local = consensus(("H1", "M15", "M5"))
    # Pullback/range/transition labels come from one shared closed-H1 classifier.
    # M15/M5 and H4 ZigZag remain context only and cannot promote a move to PULLBACK.
    shared = None
    if primary and by_tf:
        candidate = -primary
        try:
            shared = pullback_regime.classify(
                symbol or getattr(stack, "symbol", ""), candidate,
                _tf_bias(stack, "D1"), _tf_bias(stack, "H4"), by_tf,
            )
        except Exception:
            log.exception("PULLBACK_REGIME briefing symbol=%s", symbol or getattr(stack, "symbol", ""))

    if primary and shared:
        if shared.mode == "RANGE":
            return f"БОКОВИК С УКЛОНОМ {_dir_word(local or -primary)} ВНУТРИ {_dir_word(primary)}"
        if shared.mode == "COMPRESSION":
            return f"СЖАТИЕ / БОКОВИК ВНУТРИ {_dir_word(primary)}"
        if shared.mode == "PULLBACK":
            return f"ОТКАТ {_dir_word(-primary)} ВНУТРИ {_dir_word(primary)}"
        if shared.mode == "TRANSITION" and (_tf_bias(stack, "H1") == -primary or local == -primary):
            return f"ПЕРЕХОД: ДВИЖЕНИЕ {_dir_word(-primary)} ПРОТИВ ОСНОВНОГО {_dir_word(primary)} · ОТКАТ НЕ ПОДТВЕРЖДЁН"

    # Compatibility path when candle data are unavailable (mainly legacy callers/tests).
    if not by_tf and primary and _tf_bias(stack, "H4") == -primary and _tf_bias(stack, "H1") == -primary and zigzag_h4_side == -primary:
        return f"ЛОКАЛЬНЫЙ ИМПУЛЬС {_dir_word(-primary)} ВНУТРИ СТАРШЕГО {_dir_word(primary)}"
    if not by_tf and primary and not local and _tf_bias(stack, "H1") == -primary:
        return (f"НАЧАЛО ОТКАТА {_dir_word(-primary)} ВНУТРИ {_dir_word(primary)}"
                " · M15/M5 ЕЩЁ НЕ ПОДТВЕРДИЛИ")
    if primary and zigzag_h4_side == -primary:
        return f"ПЕРЕХОД: ZIGZAG H4 ПРОТИВ ОСНОВНОГО {_dir_word(primary)}"
    if primary and local == primary:
        return f"ОСНОВНОЙ ИМПУЛЬС {_dir_word(primary)}"
    if primary and local == -primary:
        return f"ПЕРЕХОД: ДВИЖЕНИЕ {_dir_word(local)} ПРОТИВ ОСНОВНОГО {_dir_word(primary)} · ОТКАТ НЕ ПОДТВЕРЖДЁН"
    if primary and not local and _tf_bias(stack, "H1") == -primary:
        return f"ПЕРЕХОД: H1 {_dir_word(-primary)} ПРОТИВ ОСНОВНОГО {_dir_word(primary)} · ОТКАТ НЕ ПОДТВЕРЖДЁН"
    if primary and not local and _tf_bias(stack, "H4") == -primary:
        return "RANGE / ПЕРЕХОДНАЯ ФАЗА"
    if primary:
        return f"ОСНОВНОЙ {_dir_word(primary)} · ЛОКАЛЬНОЕ ДВИЖЕНИЕ НЕ ПОДТВЕРЖДЕНО"
    if local:
        return f"ЛОКАЛЬНЫЙ ИМПУЛЬС {_dir_word(local)} · СТАРШИЙ ТРЕНД НЕ ПОДТВЕРЖДЁН"
    return "RANGE / ПЕРЕХОДНАЯ ФАЗА"

def effective_dxy_bias(dxy: Optional[IndexView]) -> int:
    """Сильный подтверждённый импульс не становится NEUTRAL из-за сжатия ZigZag."""
    if not dxy or not dxy.available:
        return 0
    if dxy.bias:
        return dxy.bias
    phase = (dxy.phase or "").lower()
    enough = (
        abs(dxy.change_pct) >= float(getattr(cfg, "DXY_IMPULSE_MIN_CHANGE_PCT", 0.05))
        and dxy.adx >= float(getattr(cfg, "DXY_IMPULSE_MIN_ADX", 25))
    )
    if enough and dxy.change_pct < 0 and "вниз" in phase:
        return -1
    if enough and dxy.change_pct > 0 and "вверх" in phase:
        return 1
    return 0


def _parse_values(values: list) -> list[Candle]:
    candles = []
    for v in values or []:
        if not isinstance(v, dict):
            continue
        if not all(k in v for k in ("datetime", "open", "high", "low", "close")):
            continue
        try:
            candles.append(
                Candle(
                    dt=str(v["datetime"]),
                    open=float(v["open"]),
                    high=float(v["high"]),
                    low=float(v["low"]),
                    close=float(v["close"]),
                )
            )
        except (TypeError, ValueError):
            continue
    candles.sort(key=lambda x: x.dt)
    return candles


def fetch_index(api_key: str, symbol: str, interval: str = "1h", outputsize: int = 120) -> list[Candle]:
    if not symbol:
        raise RuntimeError("пустой символ")
    r = requests.get(
        TD_URL,
        params={
            "symbol": symbol,
            "interval": interval,
            "outputsize": outputsize,
            "apikey": api_key,
            "timezone": "UTC",
        },
        timeout=40,
    )
    if r.status_code != 200:
        raise RuntimeError(f"http {r.status_code}")
    data = r.json()
    if not isinstance(data, dict):
        raise RuntimeError("ответ не JSON-объект")
    if data.get("status") == "error":
        raise RuntimeError(str(data.get("message") or "status=error"))
    values = data.get("values")
    if not values and symbol in data and isinstance(data[symbol], dict):
        values = data[symbol].get("values")
    if not isinstance(values, list) or not values:
        raise RuntimeError("нет массива values")
    candles = _parse_values(values)
    if not candles:
        raise RuntimeError("свечи без datetime/OHLC")
    return candles


def analyze_index(symbol: str, candles: list[Candle]) -> IndexView:
    closed = closed_candles(candles, 60)
    if len(closed) < 21:
        return IndexView(symbol, 0.0, 0.0, "нет данных", "нет данных", 0.0, 0, False)
    view = analyze_tf("H1", "Час", closed)
    last = closed[-1].close
    prev = closed[-2].close if len(closed) >= 2 else last
    chg = (last / prev - 1) * 100 if prev else 0.0
    closed_h1 = closed[-1].dt
    if not view:
        return IndexView(symbol, last, chg, "неясно", "неясно", 0.0, 0, True, False, closed_h1)
    return IndexView(symbol, last, chg, view.structure, view.phase, view.adx, view.bias, True, False, closed_h1)


def dxy_context(usd_score: float, dxy: Optional[IndexView]) -> str:
    if not dxy or not dxy.available:
        return "DXY нет в данных, смотрим только относительную силу USD"
    dxy_bias = effective_dxy_bias(dxy)
    structure = (dxy.structure or "").lower()
    structure_side = 0
    if "быч" in structure or ("hh" in structure and "hl" in structure):
        structure_side = 1
    elif "медвеж" in structure or ("lh" in structure and "ll" in structure):
        structure_side = -1
    if structure_side and dxy_bias and structure_side != dxy_bias:
        if dxy.change_pct > 0.005:
            last_move = "растёт"
        elif dxy.change_pct < -0.005:
            last_move = "снижается"
        else:
            last_move = "почти не изменилась"
        return (f"смешанный контекст — расчётное направление {_dir_word(dxy_bias)}, "
                f"но структура {_dir_word(structure_side)}; последняя H1 DXY {last_move}")
    if usd_score < -0.03 and dxy_bias < 0:
        return "доллар ослабевает, DXY подтверждает"
    if usd_score > 0.03 and dxy_bias > 0:
        return "доллар усиливается, DXY подтверждает"
    if usd_score < -0.03 and dxy_bias > 0:
        if dxy.change_pct < 0:
            return "USD в корзине слабый; последняя H1 DXY снижается, но структура ещё LONG"
        return "USD в корзине слабый, рост DXY — локальная коррекция, не смена силы"
    if usd_score > 0.03 and dxy_bias < 0:
        if dxy.change_pct > 0:
            return "USD в корзине сильный; последняя H1 DXY растёт, но структура ещё SHORT"
        return "USD в корзине сильный, просадка DXY — локальная коррекция"
    return "DXY и корзина USD без явного подтверждения"


def build_pair_briefs(
    market: dict,
    strength: dict[str, float],
    events: list[newsmod.NewsEvent],
    now_utc: datetime,
) -> list[PairBrief]:
    soon = [
        e
        for e in newsmod.high_events(events)
        if 0 <= newsmod.minutes_left(e, now_utc) <= 90
    ]
    out: list[PairBrief] = []
    for symbol in cfg.PAIRS:
        try:
            stack = build_stack(symbol, market.get(symbol) or {}, strength)
        except Exception:
            log.exception("брифинг стек %s", symbol)
            stack = None
        agree, n = agree_score(stack)
        base, quote = split_pair(symbol)
        gap = strength.get(base, 0.0) - strength.get(quote, 0.0)
        news_near = any(e.currency in (base, quote) for e in soon)
        zigzag_text = _zigzag_line(stack)
        zigzag_h4_side = 0
        zigzag_h4_mixed = False
        invalidation = None
        try:
            import zigzag_scanner
            zz = zigzag_scanner.analyze_symbol(symbol, market.get(symbol) or {})
            zigzag_text = zigzag_scanner.briefing_status(symbol, market.get(symbol) or {}, snapshot=zz)
            zigzag_h4_side = int((zz.get("zigzag_directions") or {}).get("H4", 0))
            h4_sequence = (zz.get("sequences") or {}).get("H4", "")
            zigzag_h4_mixed = bool(h4_sequence and not zigzag_h4_side)
            invalidation = _invalidation_levels(symbol, market.get(symbol) or {}, zz)
        except Exception:
            log.exception("ZigZag для брифинга %s", symbol)
        amd_status = "ФАЗА НЕ ПОДТВЕРЖДЕНА"
        try:
            import amd_power_of_three
            amd_status = amd_power_of_three.briefing_status(symbol, market.get(symbol) or {}, strength)
        except Exception:
            log.exception("AMD для брифинга %s", symbol)
        try:
            adaptive_direction = market_direction_regime.analyze_symbol(symbol, market.get(symbol) or {}, strength)
        except Exception:
            log.exception("Adaptive Direction для брифинга %s", symbol)
            adaptive_direction = {}
        try:
            weekly_bias = weekly_bias_context.analyze_symbol(
                symbol, market.get(symbol) or {}, events=events, as_of=now_utc
            )
        except Exception:
            log.exception("Weekly Bias для брифинга %s", symbol)
            weekly_bias = {}
        try:
            weekly_rhythm = weekly_rhythm_context.analyze_symbol(symbol, market.get(symbol) or {})
        except Exception:
            log.exception("Weekly Rhythm для брифинга %s", symbol)
            weekly_rhythm = None
        # Informational Levels snapshot only: no effect on directional votes,
        # signal quality, scoring or guard thresholds.
        try:
            import levels as levels_module
            level_snapshot = levels_module.briefing_levels_snapshot(symbol, market.get(symbol) or {}, max_each=2)
        except Exception:
            log.exception("Levels snapshot для брифинга %s", symbol)
            level_snapshot = {}
        if level_snapshot and level_snapshot.get("as_of_h1"):
            # Stage30A-fix B1: one level map per pair and H1 cut-off for the
            # whole session message (board + Echo/Pivot block). Display only.
            cached_levels = _LEVELS_BRIEF_CACHE.get(symbol) or {}
            upgrade = (getattr(cfg, "STAGE32_LEVEL_MAP_PREFER_SYNCED", True) and cached_levels
                       and str(cached_levels.get("as_of_h1")) == str(level_snapshot.get("as_of_h1"))
                       and not cached_levels.get("lifecycle_synced")
                       and level_snapshot.get("lifecycle_synced"))
            if upgrade:
                # Stage32 A1: C1 used to freeze the FIRST snapshot even when the
                # Levels journal had not yet caught up with this H1 («СТАТУС НЕ
                # ПРОВЕРЕН»), discarding the verified map. A verified map wins.
                log.info("SESSION_LEVELS_UPGRADED pair=%s h1=%s", symbol, level_snapshot.get("as_of_h1"))
                level_snapshot = dict(level_snapshot, upgraded_after_sync=True)
                _LEVELS_BRIEF_CACHE[symbol] = level_snapshot
            elif (getattr(cfg, "STAGE30C_LEVEL_MAP_FREEZE", True) and cached_levels
                    and str(cached_levels.get("as_of_h1")) == str(level_snapshot.get("as_of_h1"))):
                # Stage30C C1: a second build_pair_briefs() for the SAME closed H1
                # (Echo/Pivot block) used to overwrite the board's snapshot, so
                # B1 compared the fresh map with itself and two maps were sent.
                if _levels_signature(cached_levels) != _levels_signature(level_snapshot):
                    log.info("SESSION_LEVELS_FROZEN pair=%s h1=%s synced_first=%s synced_now=%s",
                             symbol, level_snapshot.get("as_of_h1"),
                             cached_levels.get("lifecycle_synced"), level_snapshot.get("lifecycle_synced"))
                level_snapshot = cached_levels
            else:
                _LEVELS_BRIEF_CACHE[symbol] = level_snapshot
        brief = PairBrief(
            symbol=symbol,
            stack=stack,
            d1=_tf_label(stack, "D1"),
            h4=_tf_label(stack, "H4"),
            h1=_tf_label(stack, "H1"),
            m15=_tf_label(stack, "M15"),
            zigzag=zigzag_text,
            agree=agree,
            agree_n=n,
            gap=gap,
            state=classify_state(stack),
            side=None,
            score=0.0,
            news_near=news_near,
            zigzag_h4_side=zigzag_h4_side,
            zigzag_h4_mixed=zigzag_h4_mixed,
            w1=_tf_label(stack, "W1"),
            m5=_tf_label(stack, "M5"),
            position=current_position(stack, zigzag_h4_side, market.get(symbol) or {}, symbol),
            amd=amd_status,
            weekly_bias=weekly_bias,
            adaptive_direction=adaptive_direction,
            weekly_rhythm=weekly_rhythm,
            levels_brief=level_snapshot,
            strength_known=bool(strength),
            invalidation=invalidation,
        )
        technical_side = technical_pair_side(brief)
        brief.strength_relation = _strength_relation(brief.gap, technical_side)
        try:
            import pair_character_matrix
            pc = pair_character_matrix.analyze(symbol, market.get(symbol) or {}, strength)
            regime_hint = ("TREND" if "ТРЕНД" in brief.state and not _stage27c_partial_trend(brief.state)
                           else "RANGE" if "RANGE" in brief.state or "СМЕШАН" in brief.state else None)
            mx = pair_character_matrix.interaction_matrix(pc, regime_hint)
            brief.character_matrix_score = float(mx.get("score", 50.0))
            brief.character_matrix_band = str(mx.get("band", "СМЕШАННО"))
        except Exception:
            log.exception("Матрица характера для брифинга %s", symbol)
        ca, cs, cx = _briefing_context(symbol, market.get(symbol) or {}, technical_side, strength, events, now_utc)
        brief.context_alignment, brief.context_support, brief.context_against = ca, cs, cx
        brief.side = pair_side(brief)
        if technical_side and zigzag_h4_side and (
            (technical_side == "LONG" and zigzag_h4_side < 0)
            or (technical_side == "SHORT" and zigzag_h4_side > 0)
        ):
            brief.state = "КОНФЛИКТ СТРУКТУРЫ H4"
            brief.side = None
        elif brief.side and zigzag_h4_mixed and brief.state == "СМЕШАННО":
            brief.side = None
        if brief.state == "НЕТ ДАННЫХ":
            brief.side = None
        brief.confidence = leader_confidence(brief) if brief.side else 0
        m15 = _tf_bias(stack, "M15")
        score = n * 2.0 + abs(brief.gap) * 4
        if brief.side == "LONG" and brief.gap > 0:
            score += 2
        if brief.side == "SHORT" and brief.gap < 0:
            score += 2
        if brief.side == "LONG" and m15 > 0:
            score += 1
        if brief.side == "SHORT" and m15 < 0:
            score += 1
        if _stage27c_partial_trend(brief.state):
            score += 0.75
        elif "ТРЕНД" in brief.state:
            score += 1.5
        if "RANGE" in brief.state:
            score -= 1.5
        score += max(-1.5, min(1.5, brief.context_alignment * 0.75))
        brief.score = score
        out.append(brief)
    return out



def _currency_exposure(symbol: str, side: str) -> dict[str, int]:
    """Signed currency exposure for correlation-aware leader selection."""
    try: base, quote = split_pair(symbol)
    except Exception: return {}
    d = 1 if side == "LONG" else -1
    return {base:d, quote:-d}

def _same_currency_bet(a: PairBrief, b: PairBrief) -> bool:
    if not a.side or not b.side:return False
    ea, eb = _currency_exposure(a.symbol,a.side), _currency_exposure(b.symbol,b.side)
    # USD dominates this seven-pair universe; also catch another shared currency.
    return any(cur in eb and eb[cur]==sgn for cur,sgn in ea.items())

def pick_leaders(briefs: list[PairBrief]) -> list[PairBrief]:
    ranked = sorted(briefs, key=lambda b: b.score, reverse=True)
    chosen: list[PairBrief] = []
    for b in ranked:
        if not b.side:
            continue
        if b.agree_n < 2:
            continue
        if abs(b.gap) < float(getattr(cfg, "BRIEFING_LEADER_MIN_STRENGTH_GAP", 0.05)):
            continue
        if b.gap == 0 or (b.side == "LONG" and b.gap <= 0) or (b.side == "SHORT" and b.gap >= 0):
            continue
        if "RANGE" in b.state:
            continue
        if b.state in ("СМЕШАННО", "КОНФЛИКТ СТРУКТУРЫ H4"):
            continue
        # Two pairs can be the same underlying currency bet (e.g. both short USD).
        # Keep the stronger representative instead of presenting duplicates as diversification.
        if any(_same_currency_bet(b, old) for old in chosen):
            continue
        chosen.append(b)
        if len(chosen) >= 2:
            break
    if len(chosen) == 2 and chosen[1].score < chosen[0].score * 0.72:
        return chosen[:1]
    return chosen


def format_dxy_block(dxy: Optional[IndexView], usd_score: float | None) -> list[str]:
    lines = ["", "🇺🇸 DXY", ""]
    if not dxy or not getattr(dxy, "available", False):
        lines.append("нет данных")
        return lines
    lines.append(f"Цена: {dxy.price:.2f}")
    # round() + 0.0 turns -0.004 into 0.00 (not «-0.00%»), so the printed
    # change and the impulse word below can no longer contradict each other.
    shown_change = round(float(dxy.change_pct), 2) + 0.0
    lines.append(f"Изменение за последнюю закрытую H1: {shown_change:+.2f}%")
    dxy_direction = _dir_word(effective_dxy_bias(dxy))
    dxy_icon = "🟢" if dxy_direction == "LONG" else ("🔴" if dxy_direction == "SHORT" else "⚪")
    # «структурное» is only true when the ZigZag structure itself agrees.
    # bias_of() lets the EMA/ADX phase win a structure-vs-phase conflict, so a
    # bearish LH+LL with «тренд вверх» used to print «ЛОНГ · структурное».
    from analysis import structure_bias as _structure_bias
    s_bias = _structure_bias(dxy.structure)
    d_bias = effective_dxy_bias(dxy)
    if d_bias and s_bias == d_bias:
        basis = "структурное"
    elif d_bias and s_bias == -d_bias:
        basis = "по фазе EMA/ADX · структура против"
    elif d_bias:
        basis = "по фазе EMA/ADX · структура не подтверждена"
    else:
        basis = "нет согласия структуры и фазы"
    lines.append(f"Направление: {dxy_icon} {_ru_display(dxy_direction)} · {basis}")
    # Same precision as the printed change: «-0.00%» is not a SHORT impulse.
    shown = round(float(dxy.change_pct), 2)
    impulse = "LONG" if shown > 0 else ("SHORT" if shown < 0 else "НЕЙТРАЛЬНО")
    impulse_icon = "🟢" if impulse == "LONG" else ("🔴" if impulse == "SHORT" else "⚪")
    lines.append(f"Текущий импульс закрытой H1: {impulse_icon} {_ru_display(impulse)}")
    lines.append(f"Структура: {dxy.structure}")
    lines.append(f"Фаза: {dxy.phase}")
    lines.append(f"ADX: {dxy.adx:.0f}")
    lines.append("Контекст относительно силы USD: " + (
        dxy_context(usd_score, dxy) if usd_score is not None
        else "сила USD не подтверждена — с DXY не сравнивается"))
    if getattr(dxy, "source", "") == "synthetic":
        lines.append("Источник: синтетическая корзина")
    return lines


def _impact_ru(impact: str) -> str:
    raw = (impact or "").upper()
    return {
        "HIGH": "ВЫСОКАЯ ВАЖНОСТЬ",
        "MEDIUM": "СРЕДНЯЯ ВАЖНОСТЬ",
        "LOW": "НИЗКАЯ ВАЖНОСТЬ",
    }.get(raw, impact or "")


def format_news_block(events: list[newsmod.NewsEvent], strength: dict[str, float], now_utc: datetime) -> list[str]:
    high = [e for e in events if e.impact == "HIGH"]
    watched_low = [e for e in events if newsmod.is_briefing_low_watch(e)]
    medium = [e for e in events if e.impact == "MEDIUM"]
    # HIGH и отслеживаемый Trade Balance не теряются; MEDIUM заполняют остаток.
    selected = high + watched_low
    selected.extend(medium[:max(0, 8-len(selected))])
    selected = sorted(selected[:8], key=lambda event: event.dt_utc)
    lines = ["", "📰 НОВОСТИ ЭТОЙ СЕССИИ", ""]
    status = newsmod.calendar_status()
    if status == "live":
        lines.append("Источник календаря: актуальный")
    elif status == "cache":
        lines.append("Источник календаря: резервная копия")
    if not selected:
        if newsmod.calendar_status() == "unavailable":
            lines.append("Источник календаря временно недоступен, подтверждённых данных о событиях нет")
        else:
            lines.append("Событий высокой и средней важности до следующей сессии нет")
        return lines
    lines.append("")
    for e in selected:
        left = newsmod.minutes_left(e, now_utc)
        when = "уже вышла" if left < 0 else f"через {left} мин"
        icon = "🔴" if e.impact == "HIGH" else ("🟠" if e.impact == "MEDIUM" else "⚪")
        lines.append(f"{icon} {e.local_hm} · {e.currency} · {_impact_ru(e.impact)}")
        lines.append(newsmod.translate_title(e.title))
        lines.append(f"Предыдущее: {e.previous}")
        lines.append(f"Прогноз: {e.forecast}")
        lines.append(f"Факт: {e.actual}")
        lines.append(f"{when}")
        touched = newsmod.pairs_touched(e.currency)
        if touched:
            lines.append("Затрагивает: " + ", ".join(touched))
        if newsmod.is_briefing_low_watch(e):
            lines.append("Низкая важность по календарю; возможна локальная реакция при заметном отклонении факта.")
        score = strength.get(e.currency) if strength else None
        if left < 0 and newsmod.is_speech_event(e):
            lines.append("Выступление состоялось; числовой Actual для него не предусмотрен. Направление оцениваем только по реакции цены.")
        elif left < 0 and not newsmod.has_actual(e):
            lines.append("Время публикации прошло, фактическое значение источником ещё не получено.")
        else:
            lines.append(newsmod.scenario_before(
                e, score, rank_position=_stage27c_strength_rank(strength, e.currency)))
        lines.append("")
    completeness = newsmod.pmi_calendar_diagnostic(events)
    if completeness:
        lines.append(completeness)
    return lines



def events_until_next_briefing(events: list[newsmod.NewsEvent], now: Optional[datetime] = None) -> list[newsmod.NewsEvent]:
    """Значимые события от текущего брифинга до следующего.

    Помимо HIGH сохраняем MEDIUM заседания/выступления/решения ЦБ: календарь
    нередко маркирует их оранжевым, хотя для внутридневного FX-контекста их
    пропуск в 09:00 брифинге недопустим.
    """
    now_local_dt = now or now_local()
    _, next_start = next_session(now_local_dt)
    start_utc = now_local_dt.astimezone(timezone.utc)
    end_utc = next_start.astimezone(timezone.utc)
    window = newsmod.events_in_window(events, start_utc, end_utc)
    return [
        e for e in window
        if e.impact == "HIGH"
        or newsmod.is_briefing_context_event(e)
        or newsmod.is_briefing_macro_watch(e)
    ]

def format_until_next_briefing(events: list[newsmod.NewsEvent], now_utc: datetime) -> list[str]:
    lines=["", "⏭ ВАЖНЫЕ СОБЫТИЯ ДО СЛЕДУЮЩЕГО БРИФИНГА", ""]
    if not events:
        if newsmod.calendar_status() == "unavailable":
            lines.append("Календарь недоступен — список событий до следующего брифинга подтвердить нельзя")
        else:
            lines.append("Событий высокой важности до следующего брифинга нет")
        return lines
    for e in events:
        left=newsmod.minutes_left(e,now_utc)
        icon = "🔴" if e.impact == "HIGH" else "🟠"
        lines.append(f"{icon} {e.local_hm} · {e.currency} · {_impact_ru(e.impact)}")
        lines.append(newsmod.translate_title(e.title))
        lines.append(f"Предыдущее: {e.previous} · Прогноз: {e.forecast} · Факт: {e.actual}")
        lines.append("уже вышла" if left < 0 else f"через {left} мин")
        touched=newsmod.pairs_touched(e.currency)
        if touched: lines.append("Затрагивает: " + ", ".join(touched))
        lines.append("")
    return lines

def _ru_display(value: str) -> str:
    """Russian-only presentation; internal enum/side values stay unchanged."""
    out=str(value or "")
    for a,b in (("DISTRIBUTION/BALANCE","БАЛАНС / РАСПРЕДЕЛЕНИЕ"),("EXPANSION","РАСШИРЕНИЕ"),("TRANSITION","ПЕРЕХОД"),("ACCUMULATION","НАКОПЛЕНИЕ"),("RANGE","БОКОВИК"),("LONG","ЛОНГ"),("SHORT","ШОРТ")):
        out=out.replace(a,b)
    return out

def _position_direction_icon(position: str) -> str:
    """Colour the CURRENT leg, not the parent trend named after 'ВНУТРИ'."""
    up = str(position or "").upper()
    import re
    # 'ОТКАТ ЛОНГ ВНУТРИ ШОРТ' must be green, not short-coloured.
    match = re.search(r"(?:ОТКАТ|ИМПУЛЬС|ОСНОВНОЙ)\s+(LONG|SHORT|ЛОНГ|ШОРТ)", up)
    if match:
        word = match.group(1)
    else:
        match = re.search(r"\b(LONG|SHORT|ЛОНГ|ШОРТ)\b", up)
        word = match.group(1) if match else ""
    if word in ("LONG", "ЛОНГ"):
        return "🟢"
    if word in ("SHORT", "ШОРТ"):
        return "🔴"
    return "🟡" if "ПЕРЕХОД" in up else "⚪"


def _direction_method_disagreements(b: PairBrief) -> list[str]:
    """Display contradictions without adding/removing any confirmation votes."""
    adaptive = b.adaptive_direction or {}
    pairs = (("H4", b.h4, adaptive.get("main_direction")),
             ("H1", b.h1, adaptive.get("working_h1_direction")))
    conflicts = []
    for tf, table_side, adaptive_side in pairs:
        table_side = str(table_side or "").upper()
        adaptive_side = str(adaptive_side or "").upper()
        if table_side in ("LONG", "SHORT") and adaptive_side in ("LONG", "SHORT") and table_side != adaptive_side:
            conflicts.append(f"{tf}: таблица {_ru_display(table_side)} ≠ адаптивная {_ru_display(adaptive_side)}")
    return conflicts


def _snapshot_status_line(report: briefing_strength_verified.StrengthCheck) -> str:
    if not report.ok or not report.last_closed_at:
        return "Срез H1: общая закрытая свеча не подтверждена"
    stamp = report.last_closed_at.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    # The archival delay is only a settlement wait, not a data-finality guarantee.
    stage = ("первый закрытый снимок, до 5-минутной стабилизации архива"
             if report.age_minutes < 5 else "закрытый снимок, не гарантия неизменности поставщика")
    return f"Срез анализа: закрытие общей H1 {stamp} · {stage}; M15/M5 не позже этой H1"


def _head_snapshot_lines(report: briefing_strength_verified.StrengthCheck) -> list[str]:
    """Stage90: the verified strength block already prints the common H1 close.

    The separate «Срез анализа …» line repeated the same timestamp. It stays
    only when the strength block cannot print it (H1 not verified)."""
    line = _snapshot_status_line(report)
    if (getattr(cfg, "STAGE90_BRIEFING_CLEAN", True) and report.ok
            and report.last_closed_at):
        return []
    return [line]


def format_board(briefs: list[PairBrief]) -> list[str]:
    lines = ["📊 ДОСКА ПРИОРИТЕТОВ", ""]
    for b in briefs:
        base, quote = split_pair(b.symbol)
        if not b.strength_known:
            force = "нет подтверждённых данных по общей закрытой H1"
        elif b.gap > 0.03:
            force = f"{base} сильнее {quote} на {abs(b.gap):.2f} п.п."
        elif b.gap < -0.03:
            force = f"{quote} сильнее {base} на {abs(b.gap):.2f} п.п."
        else:
            force = f"сила почти равная ({b.gap:+.2f} п.п.)"
        # Отдельный крупный визуальный заголовок пары. Telegram не умеет менять
        # размер шрифта в plain-text caption, поэтому используем верхний регистр
        # и рамку-разделитель: пара не теряется между аналитическими строками.
        lines.append(f"━━━ 💱 {b.symbol.upper()} ━━━")
        direction = b.side or session_pair_side(b)
        vetoed_note = ""
        if (getattr(cfg, "STAGE30C_BOARD_NO_REVIVE", True) and not b.side and direction):
            # Stage30C C5: build_pair_briefs() deliberately removed this side
            # (ZigZag H4 conflict / mixed H4). The board used to revive it via
            # session_pair_side(), so «НАПРАВЛЕНИЕ СЕССИИ: ШОРТ» stood next to
            # «ЛИДЕР: НЕТ» without any reason.
            vetoed_note = (f" · H1/M15 {_ru_display(direction)}, но "
                           f"{_side_veto_reason(b)}")
            direction = None
        direction_icon = "🟢" if direction == "LONG" else ("🔴" if direction == "SHORT" else "⚪")
        direction_text = (_ru_display(direction) if direction else
                          ("НЕ ПОДТВЕРЖДЕНО" + vetoed_note if vetoed_note else "НЕЙТРАЛЬНО"))
        if getattr(cfg, "BRIEFING_RELATION_TO_HEADLINE", True):
            lines.append(f"{direction_icon} НАПРАВЛЕНИЕ СЕССИИ: {direction_text}")
        else:
            lines.append(f"{direction_icon} НАПРАВЛЕНИЕ: {direction_text}")
        cancel_line = invalidation_text(b, direction, "H1")  # Stage32 B2
        if cancel_line:
            lines.append(cancel_line)
        lines.append(f"W1 {_ru_display(b.w1)} · D1 {_ru_display(b.d1)} · H4 {_ru_display(b.h4)} · H1 {_ru_display(b.h1)} · M15 {_ru_display(b.m15)} · M5 {_ru_display(b.m5)}")
        disagreements = _direction_method_disagreements(b)
        if disagreements:
            lines.append("⚠️ РАСХОЖДЕНИЕ МЕТОДОВ: " + "; ".join(disagreements)
                         + " · разные модели, не второе подтверждение")
        lines.append(weekly_bias_context.compact_ru(b.weekly_bias))
        if b.weekly_rhythm:
            wr = b.weekly_rhythm
            wr_dir = "ЛОНГ" if getattr(wr, "expansion_side", 0) > 0 else ("ШОРТ" if getattr(wr, "expansion_side", 0) < 0 else "НЕЙТРАЛЬНО")
            wr_phase = str(getattr(wr, 'phase', '—'))
            if getattr(cfg, "STAGE111_BRIEFING_FIXES", True):
                wr_phase = wr_phase.replace("_", " ")  # «ЭКСТРЕМУМ_КАНДИДАТ» — внутренний код
            lines.append(f"📅 Ритм недели: {getattr(wr, 'day_name', '—')} · {wr_phase} · {wr_dir} · реализация {float(getattr(wr, 'realization', 0) or 0)*100:.0f}%")
        lines.append(f"🧠 Основа рынка (адаптивная модель): {market_direction_regime.compact_ru(b.adaptive_direction)}")
        zz_icon = "🟢" if b.zigzag_h4_side > 0 else ("🔴" if b.zigzag_h4_side < 0 else "🟡")
        position_icon = _position_direction_icon(b.position)
        amd_text = (b.amd or "").replace(
            "ИМПУЛЬСНОЕ РАСПРЕДЕЛЕНИЕ", "НАПРАВЛЕННЫЙ ВЫХОД"
        )
        amd_upper = amd_text.upper()
        if "НАПРАВЛЕННЫЙ ВЫХОД" in amd_upper and "ЕЩЁ НЕ ПОДТВЕРЖДЁН" not in amd_upper:
            amd_icon = "⚡"
        elif "МАНИПУЛЯЦ" in amd_upper:
            amd_icon = "🧹"
        elif "НАКОПЛЕНИ" in amd_upper:
            amd_icon = "📦"
        elif "РАСПРЕДЕЛЕНИ" in amd_upper:
            amd_icon = "⚡"
        else:
            amd_icon = "⚪"
        zigzag_text = _ru_display(b.zigzag)
        if getattr(cfg, "STAGE90_BRIEFING_CLEAN", True):
            # «гипотеза» already says it is not a signal.
            zigzag_text = zigzag_text.replace("гипотеза; не торговый сигнал)", "гипотеза)")
        lines.append(f"Зигзаг: {zz_icon} {zigzag_text}")
        lines.append(f"Текущее положение: {position_icon} {_ru_display(b.position)}")
        lines.append(f"AMD: {amd_icon} {amd_text}")
        technical_side = technical_pair_side(b)
        agree_label = f"{b.agree} {_ru_display(technical_side)}" if technical_side else b.agree
        if technical_side and b.zigzag_h4_side and b.zigzag_h4_side != _side_int(technical_side):
            agree_label += " · ⚠️ Зигзаг H4 против"
        clean = getattr(cfg, "STAGE90_BRIEFING_CLEAN", True)
        if not clean:
            lines.append(f"Согласие D1/H4/H1: {agree_label}")
        session_side = session_pair_side(b)
        if not clean:
            lines.append(f"Направление текущей сессии: {_ru_display(session_side) if session_side else 'НЕ ПОДТВЕРЖДЕНО'}")
        elif session_side and session_side != direction and not vetoed_note:
            # Only when it differs from the headline (otherwise it was a pure repeat).
            lines.append(f"H1+M15 текущей сессии: {_ru_display(session_side)}")
        if not b.strength_known:
            relation = "не оценивается"
        elif getattr(cfg, "BRIEFING_RELATION_TO_HEADLINE", True):
            # The displayed strength relation must refer to the displayed
            # session side, NOT the separate D1/H4/H1 majority used for scoring.
            if direction:
                relation = _strength_relation(b.gap, direction)
            elif technical_side:
                relation = (f"к D1/H4/H1 {_ru_display(technical_side)}: "
                            f"{_strength_relation(b.gap, technical_side)}")
            else:
                relation = "" if clean else "нейтрально · нет направленного сценария"
        else:
            relation = b.strength_relation or _strength_relation(b.gap, technical_side)
        if clean and force.startswith("сила почти равная"):
            force = force.replace("сила почти равная", "почти равная", 1)
        lines.append(f"Сила: {force} · {relation}" if relation else f"Сила: {force}")
        try:
            import session_projection_reports as projection_reports
            lines.extend(projection_reports._levels_lines(b.symbol, b.levels_brief))
        except Exception:
            log.exception("Не удалось сформировать текст Levels для %s", b.symbol)
        lines.append(f"Матрица среды: {b.character_matrix_score:.0f}/100 · {b.character_matrix_band}")
        if b.context_support or b.context_against:
            lines.append(f"Внутренний контекст: +{b.context_support} / -{b.context_against} групп подтверждения")
        if clean:
            lines.append(f"Состояние: {_ru_display(b.state)} · согласие D1/H4/H1 {_ru_display(agree_label)}")
        else:
            lines.append(f"Состояние: {_ru_display(b.state)}")
        lines.append("")
    return lines


def briefs_have_market(briefs: list[PairBrief]) -> bool:
    ok = 0
    for b in briefs:
        if b.stack and sum(1 for k in ("D1", "H4", "H1") if b.stack.views.get(k)) >= 2:
            ok += 1
    return ok >= 3



def _side_veto_reason(b: PairBrief) -> str:
    if b.state == "КОНФЛИКТ СТРУКТУРЫ H4":
        return "ZigZag H4 против"
    if getattr(b, "zigzag_h4_mixed", False):
        return "ZigZag H4 смешанный"
    if b.state == "НЕТ ДАННЫХ":
        return "нет данных"
    return "вето структуры"


def _leader_block_reasons(b: PairBrief) -> list[str]:
    """Mirror of pick_leaders() filters, in the same order. Display only."""
    reasons: list[str] = []
    if not b.side:
        if session_pair_side(b):
            reasons.append(f"направление сессии снято: {_side_veto_reason(b)}")
        else:
            reasons.append("направление сессии (H1+M15+сила) не подтверждено")
    if b.agree_n < 2:
        reasons.append(f"согласие D1/H4/H1 {b.agree}")
    min_gap = float(getattr(cfg, "BRIEFING_LEADER_MIN_STRENGTH_GAP", 0.05))
    if getattr(cfg, "STAGE111_BRIEFING_FIXES", True) and not getattr(b, "strength_known", True):
        reasons.append("сила валют не подтверждена")
    elif abs(b.gap) < min_gap:
        reasons.append(f"разница силы {abs(b.gap):.2f} < {min_gap:.2f}")
    if "RANGE" in b.state:
        reasons.append("состояние RANGE")
    elif b.state == "СМЕШАННО":
        reasons.append("состояние СМЕШАННО")
    return reasons


def _best_candidate(briefs: list[PairBrief]) -> Optional[PairBrief]:
    candidates=[]
    for b in briefs:
        tech=technical_pair_side(b)
        if not tech or b.agree_n < 2 or b.state == "НЕТ ДАННЫХ":
            continue
        if getattr(cfg, "STAGE30C_LEADER_REASONS", True):
            # Stage30C C6: a pair whose SESSION direction is confirmed and equals
            # the D1/H4/H1 side outranks a technical-only pair (board ⚪).
            confirmed = 1 if (b.side and b.side == tech) else 0
            candidates.append(((confirmed, b.score), b))
        else:
            candidates.append((b.score, b))
    return max(candidates, key=lambda x:x[0])[1] if candidates else None


def format_leaders(leaders: list[PairBrief], data_ok: bool = True, briefs: Optional[list[PairBrief]] = None) -> list[str]:
    lines = ["🏆 ЛИДЕР:"]
    ready = [b for b in leaders if b.side] if data_ok else []
    if not data_ok:
        lines.append("расчёт по рынку неполный")
        lines.append("")
        lines.append("🎯 ПРИОРИТЕТ СЕССИИ:")
        lines.append("расчёт по рынку неполный")
        return lines
    if not ready:
        lines.append("НЕТ ПОЛНОСТЬЮ ПОДТВЕРЖДЁННОГО")
        candidate = _best_candidate(briefs or [])
        if candidate:
            tech = technical_pair_side(candidate)
            reasons=[]
            if candidate.strength_relation == "против направления": reasons.append("сила валют против")
            if candidate.zigzag_h4_side and _side_int(tech) != candidate.zigzag_h4_side: reasons.append("ZigZag H4 против")
            if candidate.context_against: reasons.append(f"SMC-контекст против: {candidate.context_against}")
            if getattr(cfg, "STAGE30C_LEADER_REASONS", True):
                for extra in _leader_block_reasons(candidate):
                    if extra not in reasons:
                        reasons.append(extra)
            why = " · ".join(reasons) if reasons else "не хватает полного подтверждения"
            lines.append(f"Лучший технический кандидат: {candidate.symbol} {_ru_display(tech)} · {why}")
        lines.append("")
        lines.append("🎯 ПРИОРИТЕТ СЕССИИ:")
        lines.append("НЕТ")
        return lines
    first = ready[0]
    lines.append(f"{first.symbol} {_ru_display(first.side)} — оценка согласования {first.confidence}/100")
    if len(ready) > 1:
        second = ready[1]
        ea = _currency_exposure(first.symbol, first.side)
        eb = _currency_exposure(second.symbol, second.side)
        usd_opposite = ea.get("USD") and eb.get("USD") and ea["USD"] != eb["USD"]
        if usd_opposite:
            lines.append(
                f"Альтернатива, не второй лидер: {second.symbol} {_ru_display(second.side)} — {second.confidence}/100 · противоположная ставка на USD"
            )
        else:
            lines.append(
                f"Второй план: {second.symbol} {_ru_display(second.side)} — оценка согласования {second.confidence}/100"
            )
    lines.append("")
    lines.append("🎯 ПРИОРИТЕТ СЕССИИ:")
    top = next((b for b in ready if not b.news_near), None)
    if not top:
        lines.append("НЕТ")
    else:
        lines.append(f"{top.symbol} {_ru_display(top.side)} — оценка согласования {top.confidence}/100")
    return lines


def format_session_cycle_block(market: dict, now: Optional[datetime] = None) -> list[str]:
    if not getattr(cfg, "SESSION_CYCLE_CONTEXT_ENABLED", True):
        return []
    now = now or now_local()
    lines=["", "🔄 ЦИКЛ СЕССИЙ / AMD — ФАКТИЧЕСКАЯ ФАЗА ТЕКУЩЕГО ДНЯ", ""]
    for symbol in getattr(cfg,"PAIRS", list((market or {}).keys())):
        by_tf=(market or {}).get(symbol) or {}
        phases=session_cycle_context.analyze_symbol(symbol,by_tf,now)
        if not phases: continue
        parts=session_cycle_context.describe(phases)
        if getattr(cfg, "STAGE90_BRIEFING_CLEAN", True):
            parts=[_short_cycle_part(x) for x in parts]
        pd=pump_dump_context.analyze_symbol(symbol,by_tf)
        extra=f" · {pump_dump_context.describe(pd)}" if pd and pd.confirmed else ""
        lines.append(f"{symbol}: " + " → ".join(parts) + extra)
    if len(lines)==3: lines.append("Недостаточно закрытых H1 для классификации")
    if getattr(cfg, "STAGE90_BRIEFING_CLEAN", True):
        if len(lines) > 4:
            lines.append("В скобках: диапазон сессии в ATR · перцентиль · эффективность. Только закрытые H1 текущего дня.")
    else:
        lines.append("Будущие сессии не заполняются данными предыдущего дня; фазы показываются только по уже закрытым H1 текущего дня.")
    return lines


def _short_cycle_part(part: str) -> str:
    """Stage90: «(диапазон 2.66 ATR · 44-й перцентиль для 9 H1 · эффективность 0.29)»
    → «(2.66 ATR · p44 · эфф. 0.29)». Numbers unchanged; legend printed once."""
    import re as _re
    m = _re.search(r"\(диапазон ([\d.]+) ATR · (\d+)-й перцентиль для \d+ H1 · эффективность ([\d.]+)\)", part)
    if not m:
        return part
    return part[:m.start()] + f"({m.group(1)} ATR · p{m.group(2)} · эфф. {m.group(3)})" + part[m.end():]

def format_next_session_bias(briefs: list[PairBrief], market: dict) -> list[str]:
    lines=["", "🧭 ПРОГНОЗ НА СЛЕДУЮЩУЮ СЕССИЮ", ""]
    clean = getattr(cfg, "STAGE90_BRIEFING_CLEAN", True)
    neutral: list[str] = []
    cancelled: list[str] = []
    fixes = getattr(cfg, "STAGE111_BRIEFING_FIXES", True)
    for b in briefs:
        tech=technical_pair_side(b)
        if tech and fixes and invalidation_broken(b, tech, "H4"):
            # Stage111: уровень отмены H4 уже пробит закрытием H1 — сценарий не
            # печатается как направленный с баллом, а сразу помечается снятым.
            cancelled.append(f"{b.symbol} {_ru_display(tech)} — {invalidation_text(b, tech, 'H4').split(': ', 1)[-1].split(' — ')[0]}")
            continue
        if not tech:
            if clean:
                # State/agreement of each pair is printed in its own board block.
                neutral.append(b.symbol)
                continue
            lines.append(
                f"{b.symbol}: ⚪ нет направленного прогноза · согласие {b.agree} · состояние {_ru_display(b.state)}"
            )
            continue
        direction=1 if tech=="LONG" else -1
        directed=b.gap*direction
        if getattr(cfg, "STAGE30A_ONE_STRENGTH_GAP", True):
            # Stage30A-fix B7: the SAME threshold as the leader's
            # «сила валют против» (_strength_relation), not a second 0.05 one.
            relation = _strength_relation(b.gap, tech)
            strength_points = (7 if relation == "поддерживает направление" else
                               -7 if relation == "против направления" else 0)
        else:
            strength_points = (7 if directed>0.05 else -7 if directed<-.05 else 0)
        score=52 + min(18,b.agree_n*4) + strength_points
        div=divergence_context.analyze_symbol(b.symbol,market,direction)
        score += divergence_context.score_delta(div,direction)*2
        score=max(45,min(82,int(round(score))))
        note=_divergence_note(div, direction)
        if getattr(cfg, "STAGE32_FORECAST_VETO_NOTES", True):
            # Stage32 B3: the forecast used to stay directional and silent while
            # the board said «ZigZag H4 против». Keep the side, show the conflict.
            if getattr(b, "state", "") == "КОНФЛИКТ СТРУКТУРЫ H4":
                score = min(score, int(getattr(cfg, "STAGE32_FORECAST_CONFLICT_MAX", 55)))
                note += " · ZigZag H4 против — сценарий под вопросом"
            elif getattr(b, "zigzag_h4_mixed", False):
                note += " · ZigZag H4 смешанный"
            if getattr(b, "news_near", False):
                note += " · HIGH-новость в ближайшие 90 мин"
        tech_icon = "🟢" if tech == "LONG" else "🔴"
        strength_txt = f"текущая разница силы {b.gap:+.2f}"
        if fixes:
            if not getattr(b, "strength_known", True):
                strength_txt = "сила валют не подтверждена"  # 0.00 = «неизвестно», не «равны»
            elif _strength_relation(b.gap, tech) == "против направления":
                strength_txt += " · сила валют ПРОТИВ"
        lines.append(f"{b.symbol}: сценарий {tech_icon} {_ru_display(tech)} · балл прогноза сессии {score}/100 · {strength_txt}{note}")
        cancel_line = invalidation_text(b, tech, "H4")  # Stage32 B2
        if cancel_line:
            if clean and "сценарий под вопросом" in note:
                cancel_line = cancel_line.replace(", сценарий под вопросом", "")
            lines.append("   " + cancel_line)
    if cancelled:
        lines.append("❌ Сценарий снят — отмена H4 уже пробита: " + "; ".join(cancelled))
    if neutral:
        lines.append("⚪ Без направленного прогноза: " + ", ".join(neutral))
    if len(lines)==3: lines.append("Нет подтверждённого прогнозного направления")
    if clean:
        lines.append("Балл 0–100 — эвристическая шкала, не вероятность и не сигнал.")
    else:
        lines.append("Балл прогноза сессии 0–100 — отдельная эвристическая шкала, НЕ статистическая вероятность и НЕ сигнал.")
    return lines

def _rejection_block_lines(market: dict, b: "PairBrief", events=None) -> list[str]:
    """Дневной блок отказа: 1–2 строки по паре (только предупреждение, не голос в направлении)."""
    if not getattr(cfg, "RB_BRIEFING_LINES", True):
        return []
    try:
        import rejection_block_d1
        return rejection_block_d1.briefing_lines(b.symbol, (market or {}).get(b.symbol) or {},
                                                 session_pair_side(b), events=events)
    except Exception:
        log.exception("RB_BRIEFING_LINE_FAILED pair=%s", b.symbol)
        return []


def build_briefing_text(
    market: dict,
    strength: dict[str, float],
    rank: list[tuple[str, float]],
    dxy: Optional[IndexView],
    events: list[newsmod.NewsEvent],
    upcoming_events: list[newsmod.NewsEvent] | None = None,
) -> str:
    now = now_local()
    now_utc = datetime.now(timezone.utc)
    sess = current_session(now)
    verified_strength = briefing_strength_verified.calculate(market)
    briefing_scores = verified_strength.scores if verified_strength.ok else {}
    usd = briefing_scores.get("USD")  # None when strength is not verified
    briefs = build_pair_briefs(market, briefing_scores, events, now_utc)
    leaders = pick_leaders(briefs)
    lines = [
        "━━━━━━━━━━━━━━━━━━",
        f"🌍 БРИФИНГ — {sess['name']}",
        "━━━━━━━━━━━━━━━━━━",
        "",
        f"🕐 Время: {now.strftime('%H:%M')} · Europe/Amsterdam",
        *_head_snapshot_lines(verified_strength),
        "",
    ]
    try:
        lines.extend(briefing_strength_verified.format_block(verified_strength))
        consistency_note = direction_consistency.note(direction_consistency.inspect(market, verified_strength))
        if consistency_note:
            lines.extend(["", consistency_note])
    except Exception:
        log.exception("проверенный блок силы")
        lines.extend(["💱 СИЛА ВАЛЮТ", "НЕТ ДОСТОВЕРНЫХ ДАННЫХ — ошибка проверки"])
    try:
        lines.extend(format_dxy_block(dxy, usd))
    except Exception:
        log.exception("блок DXY")
        lines.extend(["", "🇺🇸 DXY", "", "нет данных"])
    try:
        lines.extend(format_news_block(events or [], briefing_scores, now_utc))
    except Exception:
        log.exception("блок новостей")
        lines.extend(["", "📰 НОВОСТИ ЭТОЙ СЕССИИ", "", "Календарь сейчас недоступен"])
    try:
        lines.extend(format_until_next_briefing(upcoming_events or [], now_utc))
    except Exception:
        log.exception("блок событий до следующего брифинга")
    try:
        lines.extend(format_session_cycle_block(market, now))
        lines.extend(format_next_session_bias(briefs, market))
    except Exception:
        log.exception("session cycle / next-session bias")
    try:
        lines.extend(format_board(briefs))
    except Exception:
        log.exception("доска пар")
    rb_rows = [row for b in briefs for row in _rejection_block_lines(market, b, events)]
    if rb_rows:
        lines.extend(["", "🧱 ДНЕВНЫЕ БЛОКИ ОТКАЗА"] + [f"{r}" for r in rb_rows])
    # Full text command keeps every distinct confirmed pattern name per TF;
    # compact session photo captions show two per TF due to Telegram's 1024 limit.
    # Strictly read-only: no new signals, no queue/sent mutations.
    if getattr(cfg, "PATTERNS_ENABLED", True):
        try:
            import patterns_mtf
            import patterns as _patterns
            lines.extend(["", "🧩 МУЛЬТИТАЙМФРЕЙМОВЫЕ ПАТТЕРНЫ · OBSERVE_ONLY"])
            for b in briefs:
                # Frozen bars only (no provisional, still-forming OHLC).
                observation = patterns_mtf.observe(b.symbol, _patterns.final_by_tf(market, b.symbol))
                lines.extend(["", patterns_mtf.format_observation(observation, max_per_tf=None)])
        except Exception:
            log.exception("PATTERN_MTF_FULL_BRIEFING_FAILED")
    try:
        lines.extend(format_leaders(leaders, briefs_have_market(briefs), briefs))
    except Exception:
        log.exception("лидеры")
        lines.extend(["🏆 ЛИДЕР:", "НЕТ", "", "🎯 ПРИОРИТЕТ СЕССИИ:", "НЕТ"])
    lines.append("")
    lines.append("━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines).strip()



def build_briefing_sections(
    market: dict,
    strength: dict[str, float],
    rank: list[tuple[str, float]],
    dxy: Optional[IndexView],
    events: list[newsmod.NewsEvent],
    upcoming_events: list[newsmod.NewsEvent] | None = None,
) -> tuple[str, list[tuple[str, str]], str]:
    """Собирает брифинг для последовательной Telegram-доставки.

    Общий контекст идёт первым, затем каждая валютная пара отдельным блоком
    (чтобы bot.py мог поставить её HTF-картинку непосредственно над описанием),
    а лидер/приоритет завершает брифинг. Расчёт PairBrief тот же, что и в
    build_briefing_text; торговая логика не меняется.
    """
    now = now_local()
    now_utc = datetime.now(timezone.utc)
    sess = current_session(now)
    verified_strength = briefing_strength_verified.calculate(market)
    briefing_scores = verified_strength.scores if verified_strength.ok else {}
    usd = briefing_scores.get("USD")  # None when strength is not verified
    briefs = build_pair_briefs(market, briefing_scores, events, now_utc)
    leaders = pick_leaders(briefs)
    head = [
        "━━━━━━━━━━━━━━━━━━", f"🌍 БРИФИНГ — {sess['name']}", "━━━━━━━━━━━━━━━━━━", "",
        f"🕐 Время: {now.strftime('%H:%M')} · Europe/Amsterdam",
        *_head_snapshot_lines(verified_strength), "",
    ]
    try:
        head.extend(briefing_strength_verified.format_block(verified_strength))
        consistency_note = direction_consistency.note(direction_consistency.inspect(market, verified_strength))
        if consistency_note:
            head.extend(["", consistency_note])
    except Exception:
        log.exception("проверенный блок силы")
        head.extend(["💱 СИЛА ВАЛЮТ", "НЕТ ДОСТОВЕРНЫХ ДАННЫХ — ошибка проверки"])
    try: head.extend(format_dxy_block(dxy, usd))
    except Exception:
        log.exception("блок DXY"); head.extend(["", "🇺🇸 DXY", "", "нет данных"])
    try: head.extend(format_news_block(events or [], briefing_scores, now_utc))
    except Exception:
        log.exception("блок новостей"); head.extend(["", "📰 НОВОСТИ ЭТОЙ СЕССИИ", "", "Календарь сейчас недоступен"])
    try: head.extend(format_until_next_briefing(upcoming_events or [], now_utc))
    except Exception: log.exception("блок событий до следующего брифинга")
    try:
        head.extend(format_session_cycle_block(market, now))
        head.extend(format_next_session_bias(briefs, market))
    except Exception: log.exception("session cycle / next-session bias")
    head.extend(["", "📊 ДОСКА ПРИОРИТЕТОВ", ""])

    pair_sections = []
    for b in briefs:
        block = format_board([b])
        if block[:2] == ["📊 ДОСКА ПРИОРИТЕТОВ", ""]:
            block = block[2:]
        block = block + _rejection_block_lines(market, b, events)
        pair_sections.append((b.symbol, "\n".join(block).strip()))

    tail = []
    try: tail.extend(format_leaders(leaders, briefs_have_market(briefs), briefs))
    except Exception:
        log.exception("лидеры"); tail.extend(["🏆 ЛИДЕР:", "НЕТ", "", "🎯 ПРИОРИТЕТ СЕССИИ:", "НЕТ"])
    tail.extend(["", "━━━━━━━━━━━━━━━━━━"])
    return "\n".join(head).strip(), pair_sections, "\n".join(tail).strip()

def format_news_warning(
    event: newsmod.NewsEvent,
    strength: dict[str, float],
    rank: list[tuple[str, float]],
    dxy: Optional[IndexView],
) -> str:
    verified = bool(rank) and all(c in strength for c in cfg.CURRENCIES)
    score = strength[event.currency] if verified and event.currency in strength else None
    place = next((i for i, (c, _) in enumerate(rank, 1) if c == event.currency), "—")
    left = max(1, newsmod.minutes_left(event))
    lines = [
        "━━━━━━━━━━━━━━━━━━",
        "⚠️ ВАЖНАЯ НОВОСТЬ",
        "━━━━━━━━━━━━━━━━━━",
        "",
        f"💱 {event.currency}",
        f"🕐 {event.local_hm}",
        f"⏳ Через ~{left} мин",
        "",
        f"📰 {newsmod.translate_title(event.title)}",
        "",
        f"Предыдущее: {event.previous}",
        f"Прогноз: {event.forecast}",
        f"Факт: {event.actual}",
        "",
        "💱 ТЕКУЩАЯ СИЛА",
        (f"{event.currency}: {briefing_strength_verified.display_index(score):.0f}/100 · условный индекс"
         if score is not None else "НЕТ ДОСТОВЕРНЫХ ДАННЫХ — оценка силы скрыта"),
        f"Место в рейтинге: {place}/{len(rank)}" if verified else "Рейтинг не публикуется",
        "",
    ]
    if dxy and dxy.available and event.currency == "USD":
        lines.extend(
            [
                "🇺🇸 DXY",
                f"Цена: {dxy.price:.2f}",
                f"Направление: {_ru_display(_dir_word(dxy.bias))}",
                f"ADX: {dxy.adx:.0f}",
                dxy_context(score, dxy) if score is not None else "Сила USD недоступна: DXY не сравнивается с корзиной",
                "",
            ]
        )
    lines.append("🧭 ЧТО МОЖЕТ ПРОИЗОЙТИ")
    lines.append("")
    if newsmod.is_cpi_event(event) or any(x in event.title.lower() for x in ("interest rate", "cash rate", "bank rate", "federal funds rate")):
        lines.append("Сюрприз по CPI/PCE/ставке может изменить ожидания политики ЦБ, но не задаёт направление автоматически.")
        lines.append("Сравним фактический релиз с предварительно зафиксированным прогнозом и реакцией H1.")
    elif event.economic_effect == "higher_is_negative":
        lines.append("Если факт существенно выше прогноза → отрицательно для валюты.")
        lines.append("Если факт существенно ниже прогноза → положительно для валюты.")
    elif event.economic_effect == "higher_is_positive":
        lines.append("Если факт существенно лучше прогноза → положительно для валюты.")
        lines.append("Если факт существенно хуже прогноза → отрицательно для валюты.")
    else:
        lines.append("До публикации возможна повышенная волатильность. Новость пока не используется как направляющий фактор.")
    lines.append("")
    if score is not None:
        lines.append(newsmod.scenario_before(
            event, score, rank_position=(place if verified and isinstance(place, int) else None)))
    else:
        lines.append("Текущую силу и направление нельзя подтвердить без единой закрытой H1 по всем семи парам.")
    lines.append("")
    lines.append("Если валюта усилится:")
    lines.extend(newsmod.pair_pressure(event.currency, True) or ["—"])
    lines.append("")
    lines.append("Если валюта ослабнет:")
    lines.extend(newsmod.pair_pressure(event.currency, False) or ["—"])
    return "\n".join(lines)


def format_actual_update(
    event: newsmod.NewsEvent,
    verdict: Optional[str],
    dxy: Optional[IndexView],
    usd_score: float | None,
    events: Optional[list[newsmod.NewsEvent]] = None,
) -> Optional[str]:
    cpi_consensus = None
    if newsmod.is_cpi_event(event):
        cpi_consensus = newsmod.cpi_release_consensus(events or [event], event.currency, event)
        cpi_verdict = cpi_consensus.get("verdict")
        if cpi_verdict in ("positive", "negative"):
            verdict = cpi_verdict
        elif cpi_verdict in ("mixed", "neutral"):
            verdict = cpi_verdict
    if verdict is None:
        return None
    tone = {
        "positive": "ПОЛОЖИТЕЛЬНО ДЛЯ ВАЛЮТЫ",
        "negative": "ОТРИЦАТЕЛЬНО ДЛЯ ВАЛЮТЫ",
        "mixed": "СМЕШАННЫЙ CPI — НАПРАВЛЕНИЕ НЕ УТВЕРЖДАЕМ",
        "neutral": "CPI БЕЗ ЗНАЧИМОГО СЮРПРИЗА",
    }.get(verdict, "КОНТЕКСТ ТРЕБУЕТ ПОДТВЕРЖДЕНИЯ ЦЕНОЙ")
    if newsmod.is_cpi_event(event):
        inflation_name = "PCE" if newsmod.is_pce_event(event) else "CPI"
        tone = {"positive": f"{inflation_name} ВЫШЕ ПРОГНОЗА — РЕАКЦИЯ ЗАВИСИТ ОТ ОЖИДАНИЙ СТАВОК",
                "negative": f"{inflation_name} НИЖЕ ПРОГНОЗА — РЕАКЦИЯ ЗАВИСИТ ОТ ОЖИДАНИЙ СТАВОК",
                "mixed": f"СМЕШАННЫЙ {inflation_name} — НАПРАВЛЕНИЕ НЕ УТВЕРЖДАЕМ",
                "neutral": f"{inflation_name} БЕЗ ЗНАЧИМОГО СЮРПРИЗА"}.get(verdict, tone)
    elif any(x in event.title.lower() for x in ("interest rate", "cash rate", "bank rate", "federal funds rate")):
        tone = "РЕШЕНИЕ ПО СТАВКЕ — НАПРАВЛЕНИЕ ТОЛЬКО ПО РЕАКЦИИ РЫНКА"
    lines = [
        "📰 ФАКТ ПО НОВОСТИ", "", f"{event.local_hm} · {event.currency}",
        newsmod.translate_title(event.title),
    ]
    if cpi_consensus and cpi_consensus.get("prints"):
        # Headline/Core показываем вместе: это предотвращает ложный вывод по одной цифре.
        for item in cpi_consensus["prints"]:
            family = "PCE" if newsmod.is_pce_event(event) else "CPI"
            kind = f"Core {family}" if item.get("core") else family
            lines.append(f"{kind}: факт {item['actual']:g} · прогноз {item['forecast']:g} · сюрприз {item['diff_pp']:+.2f} п.п.")
    else:
        lines.extend([
            f"Предыдущее: {event.previous}", f"Прогноз: {event.forecast}", f"Факт: {event.actual}",
        ])
    lines.extend(["", tone, ""])
    # Explicit provenance instead of hindsight: a revised/post-event forecast
    # is not proof that the bot knew the consensus at the original release.
    try:
        import macro_event_journal
        snapshot = macro_event_journal.provenance(event.event_id)
    except Exception:
        snapshot = None
    if snapshot and snapshot.get("forecast_before_release"):
        anchor = snapshot["forecast_before_release"]
        lines.append(f"Прогноз, зафиксированный до релиза: {anchor}")
        if anchor.strip() != (event.forecast or "").strip():
            lines.append("⚠️ Прогноз в календаре изменился после фиксации; сравнение требует проверки.")
    else:
        lines.append("Предрелизный прогноз не подтверждён журналом: историческая оценка сюрприза недостоверна.")
    lines.append("")
    if event.currency == "USD" and dxy and dxy.available:
        lines.append(f"DXY: {dxy.price:.2f} · {_dir_word(dxy.bias)}")
        lines.append(dxy_context(usd_score, dxy) if usd_score is not None
                     else "Нет проверенной силы USD на этой закрытой H1; вывод по DXY независим")
        lines.append("")
    if newsmod.is_cpi_event(event):
        family = "PCE" if newsmod.is_pce_event(event) else "CPI"
        lines.append(f"После {family} первый импульс не считаем самостоятельным входом: ждём пост-{family} стабилизацию и подтверждение цены.")
        lines.append("")
    lines.append("Это фундаментальный контекст, не самостоятельный торговый сигнал LONG/SHORT.")
    return "\n".join(lines)


_DXY_CACHE: dict = {"view": None, "h1": ""}
_SEK_CACHE: dict = {"h1": "", "candles": []}

DXY_BASKET_CONST = 50.14348112
DXY_BASKET = (
    ("EUR/USD", -0.576),
    ("USD/JPY", 0.136),
    ("GBP/USD", -0.119),
    ("USD/CAD", 0.091),
    ("USD/SEK", 0.042),
    ("USD/CHF", 0.036),
)
DXY_CORE = ("EUR/USD", "USD/JPY", "GBP/USD", "USD/CAD", "USD/CHF")
SEK_MAX_LAG_HOURS = 2


def parse_h1_dt(raw: str) -> Optional[datetime]:
    text = normalize_h1_ts(raw)
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def dxy_cache_path() -> Path:
    return state_dir() / "dxy_cache.json"


def normalize_h1_ts(raw: str) -> str:
    text = (raw or "").strip().replace("T", " ")[:19]
    if len(text) == 16:
        text += ":00"
    return text


def _h1_age_hours(closed_h1: str) -> float:
    """Time elapsed since the H1 *closed*, not since its opening timestamp.

    Twelve Data labels an H1 bar by its opening UTC timestamp, and the DXY
    cache key retains that timestamp for exact-bar alignment. This helper is
    diagnostic only; it does not change cache eligibility or trading decisions.
    """
    ts = parse_h1_dt(closed_h1)
    if not ts:
        return -1.0
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return (now - (ts + timedelta(hours=1))).total_seconds() / 3600.0


def dxy_matches_h1(view: Optional[IndexView], h1_dt: str) -> bool:
    if not view or not view.available:
        return False
    if not h1_dt:
        return True
    expected = normalize_h1_ts(h1_dt)
    actual = normalize_h1_ts(getattr(view, "closed_h1", "") or "")
    if expected != actual:
        log.warning(
            "DXY_ERROR reason=H1_TIME_MISMATCH expected=%s actual=%s",
            expected,
            actual,
        )
        return False
    return True


def synthetic_dxy_price(prices: dict[str, float]) -> float:
    value = DXY_BASKET_CONST
    for symbol, exp in DXY_BASKET:
        px = float(prices[symbol])
        if px <= 0:
            raise ValueError(f"некорректная цена {symbol}")
        value *= px ** exp
    return value


def _pair_h1_closed(market: Optional[dict], symbol: str) -> list[Candle]:
    if not market:
        return []
    raw = (market.get(symbol) or {}).get("H1") or []
    return closed_candles(raw, 60)


def build_synthetic_dxy_candles(by_symbol: dict[str, list[Candle]]) -> list[Candle]:
    maps: dict[str, dict[str, Candle]] = {}
    common: Optional[set[str]] = None
    for symbol, _exp in DXY_BASKET:
        # Inputs are already closed by _pair_h1_closed/_fetch_sek_h1. Closing
        # them a second time removed another valid hour and made synthetic DXY
        # fail the briefing-hour check.
        bars = by_symbol.get(symbol) or []
        mm = {c.dt[:19]: c for c in bars}
        maps[symbol] = mm
        keys = set(mm)
        common = keys if common is None else common & keys
    if not common:
        return []
    out: list[Candle] = []
    for dt in sorted(common):
        opens, highs, lows, closes = {}, {}, {}, {}
        for symbol, exp in DXY_BASKET:
            c = maps[symbol][dt]
            opens[symbol] = c.open
            closes[symbol] = c.close
            if exp < 0:
                highs[symbol] = c.low
                lows[symbol] = c.high
            else:
                highs[symbol] = c.high
                lows[symbol] = c.low
        hi = synthetic_dxy_price(highs)
        lo = synthetic_dxy_price(lows)
        if hi < lo:
            hi, lo = lo, hi
        out.append(
            Candle(
                dt=dt,
                open=synthetic_dxy_price(opens),
                high=hi,
                low=lo,
                close=synthetic_dxy_price(closes),
            )
        )
    return out


def _indexview_to_dict(view: IndexView) -> dict:
    return {
        "symbol": view.symbol,
        "price": view.price,
        "change_pct": view.change_pct,
        "structure": view.structure,
        "phase": view.phase,
        "adx": view.adx,
        "bias": view.bias,
        "available": view.available,
        "cached": True,
        "closed_h1": view.closed_h1,
        "source": view.source,
    }


def _indexview_from_dict(data: dict) -> Optional[IndexView]:
    if not isinstance(data, dict) or not data.get("available"):
        return None
    try:
        return IndexView(
            symbol=str(data.get("symbol") or "DXY"),
            price=float(data["price"]),
            change_pct=float(data.get("change_pct") or 0.0),
            structure=str(data.get("structure") or "неясно"),
            phase=str(data.get("phase") or "неясно"),
            adx=float(data.get("adx") or 0.0),
            bias=int(data.get("bias") or 0),
            available=True,
            cached=True,
            closed_h1=str(data.get("closed_h1") or ""),
            source=str(data.get("source") or ""),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _save_dxy_disk(view: IndexView, h1_dt: str) -> None:
    key = normalize_h1_ts(h1_dt)
    actual = normalize_h1_ts(view.closed_h1)
    if not key or key != actual:
        log.warning(
            "DXY_ERROR reason=H1_TIME_MISMATCH expected=%s actual=%s",
            key,
            actual,
        )
        return
    dest = dxy_cache_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {"h1": key, "view": _indexview_to_dict(view)}
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False))
    tmp.replace(dest)


def _load_dxy_disk(h1_dt: str) -> Optional[IndexView]:
    dest = dxy_cache_path()
    expected = normalize_h1_ts(h1_dt)
    if not dest.exists() or not expected:
        return None
    try:
        raw = json.loads(dest.read_text())
    except Exception as e:
        log.warning("DXY_ERROR symbol=cache reason=%s", e)
        return None
    if not isinstance(raw, dict) or normalize_h1_ts(str(raw.get("h1") or "")) != expected:
        return None
    view = _indexview_from_dict(raw.get("view") or {})
    if not dxy_matches_h1(view, expected):
        return None
    return view


def _store_dxy(view: IndexView, h1_dt: str) -> Optional[IndexView]:
    key = normalize_h1_ts(h1_dt or view.closed_h1)
    if not dxy_matches_h1(view, key):
        return None
    _DXY_CACHE["view"] = view
    _DXY_CACHE["h1"] = key
    try:
        _save_dxy_disk(view, key)
    except Exception as e:
        log.warning("DXY_ERROR symbol=cache_write reason=%s", e)
    return view


def parse_twelve_time_series(payload) -> list[Candle]:
    if not isinstance(payload, dict):
        raise RuntimeError("ответ не JSON-объект")
    if payload.get("status") == "error":
        raise RuntimeError(str(payload.get("message") or "status=error"))
    values = payload.get("values")
    if not isinstance(values, list) or not values:
        raise RuntimeError("нет массива values")
    candles = _parse_values(values)
    if not candles:
        raise RuntimeError("свечи без datetime/OHLC")
    return candles


def dxy_value_ok(price: float) -> bool:
    lo = float(getattr(cfg, "DXY_MIN_PRICE", 50.0))
    hi = float(getattr(cfg, "DXY_MAX_PRICE", 200.0))
    return math.isfinite(price) and lo <= price <= hi


def validate_dxy_view(view: Optional[IndexView], expected_h1: str, candle_count: int = 0) -> bool:
    if not view or not view.available:
        log.warning("DXY_REJECTED reason=unavailable expected=%s candles=%s", expected_h1, candle_count)
        return False
    if not math.isfinite(view.price) or not dxy_value_ok(view.price):
        log.warning(
            "DXY_REJECTED reason=BAD_PRICE price=%s expected=%s actual=%s",
            view.price,
            expected_h1,
            view.closed_h1,
        )
        return False
    if expected_h1 and not dxy_matches_h1(view, expected_h1):
        return False
    if candle_count and candle_count < 21:
        log.warning(
            "DXY_REJECTED reason=TOO_FEW_CANDLES expected=%s candles=%s",
            expected_h1,
            candle_count,
        )
        return False
    return True


def _fetch_direct_dxy(api_key: str) -> Optional[IndexView]:
    symbol = cfg.DXY_SYMBOL
    try:
        raw = fetch_index(api_key, symbol, "1h", 120)
    except Exception as e:
        err = str(e)
        status = "404" if "404" in err else err
        log.warning(
            "DXY_DIRECT_UNAVAILABLE symbol=%s status=%s",
            symbol,
            status,
        )
        return None
    dxy = analyze_index("DXY", raw)
    if dxy and dxy.available:
        dxy.source = "direct"
        log.info(
            "DXY_DIRECT_OK symbol=%s price=%s closed_h1=%s candles=%s",
            symbol,
            dxy.price,
            dxy.closed_h1,
            len(raw),
        )
        return dxy
    log.warning(
        "DXY_DIRECT_UNAVAILABLE symbol=%s status=few_closed expected=%s candles=%s",
        symbol,
        "",
        len(raw or []),
    )
    return None


def _fetch_sek_h1(api_key: str, target_h1: str = "") -> list[Candle]:
    symbol = getattr(cfg, "USDSEK_SYMBOL", "USD/SEK")
    want = normalize_h1_ts(target_h1)
    cached = _SEK_CACHE.get("candles") or []
    if cached and (not want or _SEK_CACHE.get("h1") == want or any(normalize_h1_ts(c.dt) == want for c in cached)):
        log.info(
            "DXY_USDSEK_OK symbol=%s closed_h1=%s candles=%s source=cache",
            symbol,
            _SEK_CACHE.get("h1") or (cached[-1].dt if cached else ""),
            len(cached),
        )
        return list(cached)
    last_err = ""
    for attempt in range(1, 3):
        try:
            raw = fetch_index(api_key, symbol, "1h", 120)
            closed = closed_candles(raw, 60)
            if closed:
                _SEK_CACHE["candles"] = closed
                _SEK_CACHE["h1"] = normalize_h1_ts(closed[-1].dt)
                log.info(
                    "DXY_USDSEK_OK symbol=%s closed_h1=%s candles=%s",
                    symbol,
                    _SEK_CACHE["h1"],
                    len(closed),
                )
                return closed
            last_err = "empty_closed"
        except Exception as e:
            last_err = str(e)
            log.warning(
                "DXY_USDSEK_ERROR symbol=%s status=%s expected=%s attempt=%s",
                symbol,
                last_err,
                want,
                attempt,
            )
        time.sleep(0.4 * attempt)
    log.warning(
        "DXY_USDSEK_ERROR symbol=%s status=%s expected=%s candles=0",
        symbol,
        last_err or "empty",
        want,
    )
    return []


def core_target_h1(by_core: dict[str, list[Candle]]) -> str:
    common: Optional[set[str]] = None
    for symbol in DXY_CORE:
        # by_core is produced by _pair_h1_closed and is already closed.
        keys = {normalize_h1_ts(c.dt) for c in (by_core.get(symbol) or [])}
        common = keys if common is None else common & keys
    if not common:
        return ""
    return max(common)


def align_usdsek(sek_candles: list[Candle], target_h1: str, max_lag: int = None):
    if max_lag is None:
        max_lag = int(getattr(cfg, "DXY_SEK_MAX_LAG_HOURS", SEK_MAX_LAG_HOURS))
    # The API and market paths pass an already closed H1 series here.
    closed = list(sek_candles or [])
    target = parse_h1_dt(target_h1)
    if not closed or not target:
        return [], None
    last = closed[-1]
    last_ts = parse_h1_dt(last.dt)
    if not last_ts:
        return [], None
    lag_hours = int(round((target - last_ts).total_seconds() / 3600.0))
    if lag_hours < 0:
        trimmed = [c for c in closed if normalize_h1_ts(c.dt) <= normalize_h1_ts(target_h1)]
        return trimmed, "exact"
    if lag_hours == 0:
        return closed, "exact"
    log.info(
        "DXY_USDSEK_LAG symbol=USD/SEK target_h1=%s actual_h1=%s lag_hours=%s",
        normalize_h1_ts(target_h1),
        normalize_h1_ts(last.dt),
        lag_hours,
    )
    if lag_hours > max_lag:
        log.warning(
            "DXY_REJECTED reason=STALE_COMPONENT symbol=USD/SEK target_h1=%s actual_h1=%s lag_hours=%s",
            normalize_h1_ts(target_h1),
            normalize_h1_ts(last.dt),
            lag_hours,
        )
        return [], None
    filled = list(closed)
    cursor = last_ts + timedelta(hours=1)
    while cursor <= target:
        filled.append(
            Candle(
                dt=cursor.strftime("%Y-%m-%d %H:%M:%S"),
                open=last.close,
                high=last.close,
                low=last.close,
                close=last.close,
            )
        )
        cursor += timedelta(hours=1)
    return filled, "forward_fill"


def _synthetic_dxy(api_key: str, market: Optional[dict], target_h1: str = "") -> Optional[IndexView]:
    by_symbol: dict[str, list[Candle]] = {}
    for symbol in DXY_CORE:
        by_symbol[symbol] = _pair_h1_closed(market, symbol)
    target = normalize_h1_ts(target_h1) or core_target_h1(by_symbol)
    if not target:
        log.warning("DXY_REJECTED reason=NO_CORE_H1 expected=%s", target_h1)
        return None
    core_last = core_target_h1(by_symbol)
    if core_last and target > core_last:
        log.warning(
            "DXY_REJECTED reason=CORE_OLDER expected=%s actual=%s",
            target,
            core_last,
        )
        target = core_last
    sek = _fetch_sek_h1(api_key, target) if api_key else _pair_h1_closed(market, "USD/SEK")
    if not sek:
        sek = _pair_h1_closed(market, "USD/SEK")
    aligned, sek_src = align_usdsek(sek, target)
    if not aligned or not sek_src:
        return None
    by_symbol["USD/SEK"] = aligned
    missing = [s for s, _e in DXY_BASKET if not by_symbol.get(s)]
    if missing:
        log.warning("DXY_REJECTED reason=MISSING_COMPONENT symbol=%s expected=%s", ",".join(missing), target)
        return None
    candles = build_synthetic_dxy_candles(by_symbol)
    if len(candles) < 21:
        log.warning(
            "DXY_REJECTED reason=TOO_FEW_CANDLES expected=%s actual=%s candles=%s",
            target,
            candles[-1].dt if candles else "",
            len(candles),
        )
        return None
    view = analyze_index("DXY", candles)
    if not view or not view.available:
        log.warning("DXY_REJECTED reason=ANALYZE_FAIL expected=%s candles=%s", target, len(candles))
        return None
    view.closed_h1 = target
    view.source = "synthetic"
    if not validate_dxy_view(view, target, len(candles)):
        return None
    log.info(
        "DXY_SYNTHETIC_OK price=%s closed_h1=%s usdsek_source=%s candles=%s",
        view.price,
        view.closed_h1,
        sek_src,
        len(candles),
    )
    return view


def collect_extras(
    api_key: str,
    force: bool = False,
    h1_dt: str = "",
    market: Optional[dict] = None,
) -> Optional[IndexView]:
    """Прямой DXY, иначе синтетика по корзине, иначе кэш той же H1."""
    expected = normalize_h1_ts(h1_dt)
    cached = _DXY_CACHE.get("view")
    cache_key = normalize_h1_ts(str(_DXY_CACHE.get("h1") or ""))
    if (
        cached
        and not force
        and dxy_matches_h1(cached, expected or cache_key)
        and (not expected or cache_key == expected)
    ):
        log.info(
            "DXY_CACHE_USED symbol=%s closed_h1=%s age_hours=%.1f",
            cfg.DXY_SYMBOL,
            expected or cache_key,
            _h1_age_hours(getattr(cached, "closed_h1", "") or cache_key),
        )
        cached.cached = True
        return cached
    if expected and not force:
        disk = _load_dxy_disk(expected)
        if disk and dxy_matches_h1(disk, expected):
            _DXY_CACHE["view"] = disk
            _DXY_CACHE["h1"] = expected
            log.info(
                "DXY_CACHE_USED symbol=%s closed_h1=%s age_hours=%.1f",
                cfg.DXY_SYMBOL,
                expected,
                _h1_age_hours(disk.closed_h1),
            )
            return disk
    dxy = _fetch_direct_dxy(api_key)
    if dxy and dxy.available and dxy_matches_h1(dxy, expected):
        stored = _store_dxy(dxy, expected or dxy.closed_h1)
        if stored:
            return stored
    elif dxy and dxy.available and expected:
        pass
    dxy = _synthetic_dxy(api_key, market, expected)
    if dxy and dxy.available and dxy_matches_h1(dxy, expected):
        stored = _store_dxy(dxy, expected or dxy.closed_h1)
        if stored:
            return stored
    if cached and dxy_matches_h1(cached, expected) and cache_key == expected:
        cached.cached = True
        log.info("DXY_CACHE_USED symbol=%s closed_h1=%s", cfg.DXY_SYMBOL, expected)
        return cached
    disk = _load_dxy_disk(expected) if expected else None
    if disk and dxy_matches_h1(disk, expected):
        log.info("DXY_CACHE_USED symbol=%s closed_h1=%s", cfg.DXY_SYMBOL, expected)
        return disk
    return None


def session_events(events: list[newsmod.NewsEvent]) -> list[newsmod.NewsEvent]:
    _, start, end = session_window()
    return newsmod.events_in_window(events, start, end)


def state_dir() -> Path:
    raw = os.getenv("STATE_DIR", "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent


def state_path() -> Path:
    return state_dir() / "state.json"


_MERGE_MAPS = (
    "briefing_sent",
    "briefing_locks",
    "news_warned",
    "news_actual_sent",
    "last_signals",
)


def _empty_state() -> dict:
    return {
        "chat_id": os.getenv("TELEGRAM_CHAT_ID") or None,
        "last_signals": {},
        "last_rank": [],
        "last_strength_ts": 0,
        "briefing_sent": {},
        "briefing_locks": {},
        "news_warned": {},
        "news_actual_sent": {},
    }


def _read_state_disk() -> dict:
    dest = state_path()
    if not dest.exists():
        return _empty_state()
    try:
        raw = dest.read_text()
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            raise ValueError("state.json не объект")
        data["_corrupt"] = False
        return data
    except Exception as e:
        log.exception("повреждён state.json: %s", e)
        return {**_empty_state(), "_corrupt": True}


def _atomic_write_state(data: dict) -> None:
    dest = state_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: v for k, v in data.items() if k != "_corrupt"}
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    tmp.replace(dest)


def _merge_record(disk_v, mem_v):
    if isinstance(disk_v, dict) and isinstance(mem_v, dict):
        out = dict(disk_v)
        out.update(mem_v)
        if disk_v.get("status") == "sent" or mem_v.get("status") == "sent":
            out["status"] = "sent"
        d_parts = list(disk_v.get("delivered") or [])
        m_parts = list(mem_v.get("delivered") or [])
        if d_parts or m_parts:
            out["delivered"] = sorted(set(int(x) for x in d_parts + m_parts))
        for key in ("ts", "parts"):
            dv, mv = disk_v.get(key), mem_v.get(key)
            if isinstance(dv, (int, float)) and isinstance(mv, (int, float)):
                out[key] = max(dv, mv)
        return out
    if isinstance(disk_v, (int, float)) and isinstance(mem_v, (int, float)):
        return max(disk_v, mem_v)
    return mem_v if mem_v is not None else disk_v


def _merge_live_briefing_state(disk_v, mem_v):
    """Never roll a published live revision backward on parallel job saves.

    Whole-dict last-write-wins used to resurrect stale baseline/reference when
    the scan and briefing schedulers saved two independently loaded states.
    """
    if not isinstance(disk_v, dict):
        return mem_v
    if not isinstance(mem_v, dict):
        return disk_v
    a, b = disk_v, mem_v
    if a.get('session') != b.get('session'):
        # Session labels are not sortable by themselves (ASIA/EUROPE/AMERICA).
        # Compare actual baseline H1 timestamps instead.
        a_close = str((a.get('baseline') or {}).get('h1_close') or '')
        b_close = str((b.get('baseline') or {}).get('h1_close') or '')
        return b if b_close > a_close else a
    out = dict(a)
    out.update(b)
    for key in ('last_checked_h1', 'last_sent_h1'):
        out[key] = max(str(a.get(key) or ''), str(b.get(key) or ''))
    out['last_report_ts'] = max(float(a.get('last_report_ts') or 0),
                                float(b.get('last_report_ts') or 0))
    # Reference and its scores must come from the SAME last delivered H1.
    ref_a, ref_b = a.get('reference') or {}, b.get('reference') or {}
    out['reference'] = ref_b if str(ref_b.get('h1_close') or '') > str(ref_a.get('h1_close') or '') else ref_a
    if a.get('baseline'):
        out['baseline'] = a['baseline']
    combined = list(a.get('history') or []) + list(b.get('history') or [])
    dedup = {}
    for rec in combined:
        if isinstance(rec, dict) and rec.get('h1_close'):
            dedup[(str(rec['h1_close']), str(rec.get('severity')))] = rec
    out['history'] = [dedup[k] for k in sorted(dedup)][-24:]
    return out


def merge_states(disk: dict, mem: dict) -> dict:
    out = dict(disk or {})
    for key, val in (mem or {}).items():
        if key == "_corrupt":
            continue
        if key == 'live_briefing' and isinstance(val, dict):
            out[key] = _merge_live_briefing_state(out.get(key), val)
        elif key in _MERGE_MAPS and isinstance(val, dict):
            base = dict(out.get(key) or {})
            incoming = dict(val)
            for ik, iv in incoming.items():
                base[ik] = _merge_record(base.get(ik), iv) if ik in base else iv
            out[key] = base
        else:
            out[key] = val
    return out


def _sync_store(store: dict, disk: dict) -> None:
    store.clear()
    store.update({k: v for k, v in disk.items() if k != "_corrupt"})


def persist_state(store: dict) -> dict:
    """Сохранить store, не затирая более новые поля с диска."""

    def _inner():
        disk = _read_state_disk()
        if disk.get("_corrupt"):
            log.error("persist_state: state.json повреждён, запись пропущена")
            return disk
        merged = merge_states(disk, store)
        # Stage107: отметки о новостях старше трёх недель не нужны и только копились.
        floor = time.time() - 21 * 86400
        for key in ("news_warned", "news_actual_sent"):
            if isinstance(merged.get(key), dict):
                merged[key] = {k: v for k, v in merged[key].items()
                               if not (isinstance(v, (int, float)) and 1e9 < v < floor)}
        _atomic_write_state(merged)
        _sync_store(store, merged)
        return merged

    return _with_file_lock(_inner)


def instance_id() -> str:
    return (
        os.getenv("RAILWAY_REPLICA_ID")
        or os.getenv("RAILWAY_REPLICA_ID".lower(), "")
        or str(os.getpid())
    )


def _session_slug(now: Optional[datetime] = None) -> str:
    sess = current_session(now)
    return {"ASIA": "asian", "EUROPE": "european", "AMERICA": "american"}.get(
        sess["key"], (sess["key"] or "session").lower()
    )


def issue_id(closed_h1: str, chat_id=None) -> str:
    raw = (closed_h1 or "")[:19]
    try:
        opened = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        slug = _session_slug()
        return f"briefing:{slug}:{raw or 'unknown'}:00:00"
    closed_local = (opened + timedelta(hours=1)).astimezone(LOCAL_TZ)
    slug = _session_slug(closed_local)
    return f"briefing:{slug}:{closed_local:%Y-%m-%d}:{closed_local:%H}:00"


def db_path() -> Path:
    return state_dir() / "briefing.db"


_DB_INIT_LOCK = threading.Lock()


def _connect_db() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20, isolation_level=None)
    # busy_timeout must be active before WAL/schema initialization.  The
    # process-local lock prevents parallel scan threads racing on PRAGMA
    # journal_mode; SQLite still provides the cross-process claim below.
    conn.execute("PRAGMA busy_timeout=15000")
    with _DB_INIT_LOCK:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS briefing_issues (
                briefing_key TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                pid TEXT,
                created_ts REAL,
                sent_ts REAL,
                parts INTEGER DEFAULT 0
            )
            """
        )
    return conn


def _sql_claim(key: str, reason: str = "scan_job", ttl_sec: int = 480) -> bool:
    pid = instance_id()
    now = time.time()
    conn = _connect_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "INSERT OR IGNORE INTO briefing_issues "
            "(briefing_key, status, pid, created_ts, parts) VALUES (?, 'claimed', ?, ?, 0)",
            (key, pid, now),
        )
        if cur.rowcount == 1:
            conn.execute("COMMIT")
            log.info(
                "LOCK_ACQUIRED briefing_key=%s pid=%s reason=%s",
                key,
                pid,
                reason,
            )
            return True
        row = conn.execute(
            "SELECT status, pid, created_ts FROM briefing_issues WHERE briefing_key=?",
            (key,),
        ).fetchone()
        if not row:
            conn.execute("COMMIT")
            log.info("DUPLICATE_SKIPPED briefing_key=%s pid=%s reason=empty_row", key, pid)
            return False
        status, owner, created = row
        if status == "sent":
            conn.execute("COMMIT")
            log.info(
                "DUPLICATE_SKIPPED briefing_key=%s pid=%s reason=already_sent owner=%s",
                key,
                pid,
                owner,
            )
            return False
        age = now - float(created or 0)
        if age < ttl_sec:
            conn.execute("COMMIT")
            log.info(
                "DUPLICATE_SKIPPED briefing_key=%s pid=%s reason=lock_held owner=%s age=%.0f",
                key,
                pid,
                owner,
                age,
            )
            return False
        cur = conn.execute(
            "UPDATE briefing_issues SET status='claimed', pid=?, created_ts=? "
            "WHERE briefing_key=? AND status!='sent' AND created_ts < ?",
            (pid, now, key, now - ttl_sec),
        )
        conn.execute("COMMIT")
        if cur.rowcount == 1:
            log.info(
                "LOCK_ACQUIRED briefing_key=%s pid=%s reason=stale_takeover",
                key,
                pid,
            )
            return True
        log.info("DUPLICATE_SKIPPED briefing_key=%s pid=%s reason=lost_takeover", key, pid)
        return False
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception as e:
            log.warning("sqlite rollback: %s", e)
        log.exception("sqlite claim_issue %s", key)
        return False
    finally:
        conn.close()


def _sql_mark_sent(key: str, parts: int = 1) -> None:
    conn = _connect_db()
    try:
        conn.execute(
            "UPDATE briefing_issues SET status='sent', sent_ts=?, parts=? WHERE briefing_key=?",
            (time.time(), int(parts), key),
        )
    finally:
        conn.close()


def _sql_is_sent(key: str) -> bool:
    conn = _connect_db()
    try:
        row = conn.execute(
            "SELECT status FROM briefing_issues WHERE briefing_key=?",
            (key,),
        ).fetchone()
        return bool(row and row[0] == "sent")
    finally:
        conn.close()


def h1_is_current(closed_dt: str, max_age_min: int = 70) -> bool:
    """Свеча открылась в UTC; закрытие = open+60м. Не старше max_age_min после закрытия."""
    raw = (closed_dt or "")[:19]
    if not raw:
        return False
    try:
        opened = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    closed_at = opened + timedelta(hours=1)
    age = (datetime.now(timezone.utc) - closed_at).total_seconds() / 60.0
    return 0 <= age <= max_age_min


def _lock_path() -> Path:
    p = state_dir() / "briefing.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _with_file_lock(fn):
    path = _lock_path()
    fh = open(path, "a+")
    try:
        try:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except Exception as e:
            log.warning("файловая блокировка: %s", e)
        return fn()
    finally:
        try:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        fh.close()


def claim_issue(store: dict, iid: str, ttl_sec: int = 480) -> bool:
    """Атомарный INSERT OR IGNORE в briefing.db, затем зеркало в state.json."""
    if not _sql_claim(iid, reason="claim_issue", ttl_sec=ttl_sec):
        disk = _read_state_disk()
        _sync_store(store, disk)
        return False

    def _inner() -> bool:
        disk = _read_state_disk()
        if disk.get("_corrupt"):
            log.error("claim_issue: state.json повреждён после LOCK_ACQUIRED %s", iid)
            _sync_store(store, disk)
            return True
        sent = disk.setdefault("briefing_sent", {})
        locks = disk.setdefault("briefing_locks", {})
        rec = sent.get(iid) if isinstance(sent.get(iid), dict) else {}
        now = time.time()
        locks[iid] = now
        sent[iid] = {
            "status": "claimed",
            "ts": now,
            "parts": int(rec.get("parts") or 0),
            "delivered": list(rec.get("delivered") or []),
        }
        _atomic_write_state(disk)
        _sync_store(store, disk)
        log.info("лок выпуска %s", iid)
        return True

    return _with_file_lock(_inner)


def mark_part_delivered(store: dict, iid: str, part_no: int, total: int) -> dict:
    def _inner():
        disk = _read_state_disk()
        sent = disk.setdefault("briefing_sent", {})
        rec = sent.get(iid) if isinstance(sent.get(iid), dict) else {}
        delivered = sorted(set(int(x) for x in (rec.get("delivered") or []) + [int(part_no)]))
        rec = dict(rec)
        rec["delivered"] = delivered
        rec["parts"] = int(total)
        rec["ts"] = time.time()
        if len(delivered) >= int(total) and total > 0:
            rec["status"] = "sent"
            disk.setdefault("briefing_locks", {}).pop(iid, None)
            _sql_mark_sent(iid, total)
            log.info("выпуск полностью отправлен %s parts=%s", iid, total)
        else:
            rec["status"] = rec.get("status") or "claimed"
            log.info("часть %s/%s выпуска %s сохранена", part_no, total, iid)
        sent[iid] = rec
        _atomic_write_state(disk)
        _sync_store(store, disk)
        return rec

    return _with_file_lock(_inner)


def mark_issue_sent(store: dict, iid: str, parts: int = 1) -> None:
    _sql_mark_sent(iid, parts)

    def _inner():
        disk = _read_state_disk()
        sent = disk.setdefault("briefing_sent", {})
        rec = sent.get(iid) if isinstance(sent.get(iid), dict) else {}
        delivered = list(rec.get("delivered") or [])
        if parts and not delivered:
            delivered = list(range(1, int(parts) + 1))
        sent[iid] = {
            "status": "sent",
            "ts": time.time(),
            "parts": int(parts),
            "delivered": delivered,
        }
        disk.setdefault("briefing_locks", {}).pop(iid, None)
        _atomic_write_state(disk)
        _sync_store(store, disk)
        log.info("выпуск отмечен отправленным %s parts=%s", iid, parts)

    _with_file_lock(_inner)


def _sql_release(key: str) -> None:
    conn = _connect_db()
    try:
        conn.execute(
            "UPDATE briefing_issues SET created_ts=0 WHERE briefing_key=? AND status!='sent'",
            (key,),
        )
    finally:
        conn.close()


def release_issue(store: dict, iid: str) -> None:
    _sql_release(iid)

    def _inner():
        disk = _read_state_disk()
        rec = (disk.get("briefing_sent") or {}).get(iid) or {}
        if isinstance(rec, dict) and rec.get("status") == "sent":
            _sync_store(store, disk)
            return
        disk.setdefault("briefing_locks", {}).pop(iid, None)
        if isinstance(rec, dict) and rec.get("status") != "sent":
            rec = dict(rec)
            rec["status"] = "partial" if rec.get("delivered") else "open"
            disk.setdefault("briefing_sent", {})[iid] = rec
        _atomic_write_state(disk)
        _sync_store(store, disk)
        log.info("лок выпуска снят %s", iid)

    _with_file_lock(_inner)


def issue_sent(store: dict, iid: str) -> bool:
    def _inner() -> bool:
        disk = _read_state_disk()
        rec = (disk.get("briefing_sent") or {}).get(iid) or {}
        ok = _sql_is_sent(iid) or (isinstance(rec, dict) and rec.get("status") == "sent")
        _sync_store(store, disk)
        return ok

    return _with_file_lock(_inner)


def delivered_parts(store: dict, iid: str) -> list[int]:
    rec = (store.get("briefing_sent") or {}).get(iid) or {}
    if isinstance(rec, dict):
        return [int(x) for x in rec.get("delivered") or []]
    return []


def split_telegram(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts, buf = [], []
    size = 0
    for line in text.split("\n"):
        add = len(line) + 1
        if size + add > limit and buf:
            parts.append("\n".join(buf))
            buf, size = [line], add
        else:
            buf.append(line)
            size += add
    if buf:
        parts.append("\n".join(buf))
    return parts


def prepare_telegram_parts(text: str, limit: int = 3900) -> list[str]:
    raw = split_telegram(text, limit)
    if len(raw) <= 1:
        return raw
    total = len(raw)
    out = []
    for i, part in enumerate(raw, 1):
        out.append(f"БРИФИНГ — ЧАСТЬ {i}/{total}\n\n{part}")
    return out
