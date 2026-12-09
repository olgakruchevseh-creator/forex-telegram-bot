"""Единый финальный LONG/SHORT после согласования всех доступных модулей."""
from __future__ import annotations

import re
import logging
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import config as cfg
import signal_contract
import news as newsmod
import zigzag_scanner
import htf_irl
import ltf_confirmation
import bpr
import propulsion_block
import choch
import mss
import structure_shift_window
import erl
import liquidity_context
import continuation_liquidity_context
import po3_fvg_context
import structure_context
import weekly_rhythm_context
import premium_discount
import market_regime
import market_direction_regime
import weekly_bias_context
import strategy_book_policy
import market_state
import imd
import auction_context
import multi_tf_narrative
import setup_memory
import idm
import ict_liquidity_route
import daily_high_low
import ohlc_movement
import candle_context
import trading_intelligence_context
import path_quality_context
import decision_quality_context
import turtle_breakout_context
import pattern_failure_context
import evidence_families
import trade_lifecycle
from analysis import PairStack, build_stack, split_pair

log = logging.getLogger("fxbot.master_direction")


def _lower_timeframes_fresh(by_tf: dict) -> bool:
    """Check that the latest CLOSED M15 and M5 belong to the H1 just closed.

    This helper is intentionally read-only, relative to the verified H1
    candle rather than the wall clock.  It must not mistake a cached M5 from
    an earlier hour for a new H1 confirmation.
    """
    from analysis import closed_candles
    from datetime import timedelta

    durations = {"H1": 60, "M15": 15, "M5": 5}
    def latest(tf: str):
        candles = closed_candles((by_tf or {}).get(tf) or [], durations[tf])
        if not candles:
            return None
        raw = str(candles[-1].dt or "").replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    h1 = latest("H1")
    m15 = latest("M15")
    m5 = latest("M5")
    if h1 is None or m15 is None or m5 is None:
        return False
    end = h1 + timedelta(hours=1)
    # A candle is valid only if its close ends at the reference H1 close.
    return (m15 + timedelta(minutes=15) == end
            and m5 + timedelta(minutes=5) == end)


def _consensus(stack: PairStack, keys: tuple[str, ...], minimum: int) -> int:
    """Master majority of HTF votes, not analysis._vote unanimity.

    A dissenting TF does not silently disappear: Master still checks the
    individual timeframe context and veto layers after this majority vote.
    Keep both policies distinct; changing one to match the other would alter
    signal admission, not just display.
    """
    votes = [stack.views[k].bias for k in keys if k in stack.views]
    up = sum(v > 0 for v in votes)
    down = sum(v < 0 for v in votes)
    if up >= minimum and up > down:
        return 1
    if down >= minimum and down > up:
        return -1
    return 0


def _pair(text: str) -> str:
    return signal_contract.pair_of(text)


def _side(text: str) -> int:
    direct = signal_contract.side_of(text)
    if direct:
        return 1 if direct == "LONG" else -1
    # Master can also read its own non-source banner.
    match = re.search(r"(?:^|\n)[🟢🔴]?\s*MASTER DIRECTION\s*[—-]\s*(LONG|SHORT)\b", text or "", re.I)
    return (1 if match.group(1).upper() == "LONG" else -1) if match else 0


def _evidence_name(text: str) -> str:
    upper = text.upper()
    if "ICT SILVER BULLET" in upper:
        return "подтверждён ICT Silver Bullet: liquidity sweep → MSS → displacement → FVG"
    if "POWER OF THREE" in upper or "AMD /" in upper:
        return "подтверждена модель AMD / Power of Three"
    if "СНЯТИЕ ЛИКВИДНОСТИ" in upper:
        return "подтверждено снятие ликвидности и CHOCH/BOS"
    if "ORDER BLOCK" in upper:
        return "подтверждён ретест Order Block"
    if "ВЫХОД ИЗ ФАЗЫ" in upper:
        return "подтверждён выход из накопления/распределения"
    if "CHAIN" in upper or "ЦЕПОЧ" in upper:
        return "подтверждена цепочка входа"
    if "ПАТТЕРН" in upper:
        match = re.search(r"Паттерн:\s*([^\n]+)", text)
        return f"паттерн {match.group(1).strip()}" if match else "подтверждён паттерн"
    if any(word in upper for word in ("ПРОБОЙ УРОВНЯ", "ОТБОЙ ОТ", "УДЕРЖАНИЕ", "РЕТТЕСТ", "РЕТЕСТ")):
        title = next((line.strip("━ ") for line in text.splitlines() if any(w in line.upper() for w in ("ПРОБОЙ", "ОТБОЙ", "УДЕРЖАНИЕ", "РЕТТЕСТ", "РЕТЕСТ"))), "уровень подтверждён")
        return title.lower()
    if "ДИСБАЛАНС" in upper:
        return "подтверждён дисбаланс"
    if "ИМБАЛАНС" in upper or "FVG" in upper:
        return "подтверждён имбаланс/FVG"
    if "ФИБОНАЧЧИ" in upper:
        return "подтверждена реакция из зоны Фибоначчи 50–61.8%"
    if "МАКСИМУМ" in upper or "МИНИМУМ" in upper:
        return "подтверждена реакция дневного уровня"
    if "ZIGZAG" in upper or "СТРУКТУР" in upper:
        return "подтверждено структурное событие"
    return "подтверждён направленный фактор"


def _module_evidence(symbol: str, side: int, alerts: list[str]) -> tuple[list[str], bool]:
    aligned: list[str] = []
    opposite = False
    for text in alerts:
        upper = text.upper()
        # Прогресс пути — предупреждение о зрелости движения, а не новый
        # входной триггер и не противоположный торговый сигнал.
        if ("ПРОГРЕСС ДВИЖЕНИЯ" in upper or "ДВИЖЕНИЕ БЛИЗКО К ЦЕЛИ" in upper
                or "НАВИГАТОР" in upper):
            continue
        if _pair(text) != symbol:
            continue
        found = _side(text)
        if not found:
            continue
        if found == side:
            name = _evidence_name(text)
            if name not in aligned:
                aligned.append(name)
        else:
            opposite = True
    return aligned, opposite



def _evidence_family(text: str) -> str:
    """Collapse correlated confirmations so one market fact is one vote."""
    # Stage37: Master is a live delivery gate. The Stage36 title-first rule
    # stays in KILLER (with FIB+SMC component de-duplication); Master keeps the
    # pre-Stage36 classification unless explicitly switched on.
    if getattr(cfg, "STAGE37_MASTER_TITLE_FAMILY_FIRST", False):
        family = evidence_families.primary_family(text)
    else:
        family = evidence_families._primary_family_legacy(text)
    return family or _evidence_name(text)

def _is_killer_card(text: str) -> bool:
    return "🏹🎯 KILLER" in (text or "")


def _aligned_families(symbol: str, side: int, alerts: list[str]) -> set[str]:
    out = set()
    for text in alerts:
        if _pair(text) == symbol and _side(text) == side:
            # Stage43 B1: KILLER is a meta card built from the detector cards
            # already in `alerts` (release guard family "meta"). Classified by
            # the words of its family list it became e.g. a phantom
            # "entry_location_execution" family and added +2 quality.
            if getattr(cfg, "STAGE43_MASTER_SKIP_KILLER_FAMILY", True) and _is_killer_card(text):
                continue
            out.add(_evidence_family(text))
    return out


# These events are valuable local observations, but by themselves they do not
# prove a new H1/H4 directional regime.  Several of them can be generated by
# the *same* price reaction (PDL sweep -> chain retest -> bullish pin bar), so
# they must not become three independent votes for a fresh trade direction.
_LOCAL_CANDLE_PATTERN_MARKERS = (
    "ПОГЛОЩ", "МОЛОТ", "PIN BAR", "ПИН-БАР", "УТРЕНН", "ВЕЧЕРН",
    "ТРИ БЕЛЫХ СОЛДАТ", "ТРИ ЧЁРНЫХ ВОРОН", "ТРИ ЧЕРНЫХ ВОРОН",
    "BELT HOLD", "ПРОСВЕТ", "ТЁМНЫХ ОБЛАК", "ТЕМНЫХ ОБЛАК",
    "ХАРАМИ", "ПИНЦЕТ",
)


def _is_local_reaction_alert(text: str) -> bool:
    upper = (text or "").upper()
    if any(marker in upper for marker in (
        "СНЯТИЕ PDL И ВОЗВРАТ", "СНЯТИЕ PDH И ВОЗВРАТ",
        "CHAIN ENTRY", "ЦЕПНОЙ ВХОД",
    )):
        return True
    if "ПАТТЕРН" in upper:
        match = re.search(r"^ПАТТЕРН:\s*([^\n]+)", upper, re.M)
        pattern_name = match.group(1) if match else upper
        return any(marker in pattern_name for marker in _LOCAL_CANDLE_PATTERN_MARKERS)
    return False


def _local_reaction_gate(stack: PairStack, h4_zz: int, side: int,
                         alerts: list[str], symbol: str) -> tuple[bool, bool]:
    """Return (allowed, local_cluster).

    A pure local-reaction cluster gets a live publication gate: H1 must already
    point in the event direction and at least one parent context (H4, D1 or H4
    ZigZag) must support it.  Detectors still record the underlying event; only
    promotion to a final Telegram LONG/SHORT is withheld.
    """
    matching = [
        text for text in (alerts or [])
        if _pair(text) == symbol and _side(text) == side
    ]
    if not matching or not all(_is_local_reaction_alert(text) for text in matching):
        return True, False
    h1 = int(getattr(stack.views.get("H1"), "bias", 0)) if "H1" in stack.views else 0
    h4 = int(getattr(stack.views.get("H4"), "bias", 0)) if "H4" in stack.views else 0
    d1 = int(getattr(stack.views.get("D1"), "bias", 0)) if "D1" in stack.views else 0
    parent_support = h4 == side or d1 == side or int(h4_zz or 0) == side
    return bool(h1 == side and parent_support), True

def _usd_expected(symbol: str, side: int) -> int:
    base, quote = split_pair(symbol)
    if base == "USD":
        return side
    if quote == "USD":
        return -side
    return 0


def _news_blocked(symbol: str, events: list[newsmod.NewsEvent], now_utc: datetime, side: int = 1) -> bool:
    if not getattr(cfg, "TRADE_LIFECYCLE_USE_NEWS_REGIME", True):
        base, quote = split_pair(symbol)
        before = int(getattr(cfg, "MASTER_NEWS_BLOCK_BEFORE_MINUTES", 60))
        after = int(getattr(cfg, "MASTER_NEWS_BLOCK_AFTER_MINUTES", 30))
        for event in newsmod.high_events(events):
            if event.currency not in (base, quote):
                continue
            left = newsmod.minutes_left(event, now_utc)
            if -after <= left <= before:
                return True
        return False
    return trade_lifecycle.news_blocks_new_entry(symbol, events, now_utc, side=side)


def analyze_symbol(
    symbol: str,
    by_tf: dict,
    strength: dict[str, float],
    alerts: list[str],
    dxy_bias: int = 0,
    events: list[newsmod.NewsEvent] | None = None,
    now_utc: datetime | None = None,
    market: dict | None = None,
    side_override: int = 0,
    _prebuilt_stack: PairStack | None = None,
) -> dict | None:
    # The complete MTF stack is invariant across LONG/SHORT attempts for the
    # same symbol in ONE synchronous market snapshot. The caller may share it.
    stack = _prebuilt_stack if _prebuilt_stack is not None else build_stack(symbol, by_tf, strength)
    if not stack:
        return None
    senior_side = _consensus(stack, ("D1", "H4", "H1"), 2)
    ltf = _consensus(stack, ("H1", "M15", "M5"), 2)
    # A confirmed module event owns its direction. LTF consensus is context/timing,
    # not a second independent veto of the same event. Without an event override
    # the legacy market-only path still follows LTF consensus.
    if side_override in (-1, 1):
        side = side_override
    else:
        if not ltf:
            return None
        side = ltf

    # A candidate without an aligned detector cannot pass the mandatory
    # source gate. Reject it BEFORE running dozens of context analyzers.
    aligned, opposite = _module_evidence(symbol, side, alerts)
    if getattr(cfg, "MASTER_REQUIRE_MODULE_TRIGGER", True) and not aligned:
        return None

    gap = stack.strength_gap
    minimum_gap = float(getattr(cfg, "MASTER_STRENGTH_MIN_GAP", 0.05))
    directed_gap = gap * side
    strength_conflict = directed_gap < minimum_gap

    zz = zigzag_scanner.analyze_symbol(symbol, by_tf)
    irl = htf_irl.analyze_symbol(symbol, by_tf, side)
    ltf_ctx = ltf_confirmation.analyze_symbol(symbol, by_tf, side)
    bpr_ctx = bpr.analyze_symbol(symbol, by_tf, side)
    propulsion_ctx = propulsion_block.analyze_symbol(symbol, by_tf, side)
    choch_ctx = choch.analyze_symbol(symbol, by_tf, side)
    shift_lifecycle = choch.analyze_lifecycle(symbol, by_tf, side)
    mss_ctx = mss.analyze_symbol(symbol, by_tf, side)
    # Stage84 (C84-1): after Stage53 an opposite CHoCH/MSS exists only on its
    # FIRST close; an M15 shift at :30 was invisible at the H1 close.  The
    # penalty now reads every closed H1/M15 since the newest closed H1 opened.
    shift_window_kind = None
    if getattr(cfg, "STAGE84_MASTER_SHIFT_PENALTY_WINDOW", True):
        try:
            shift_window_kind, _ = structure_shift_window.opposing_shift(by_tf, side)
        except Exception:
            log.exception("MASTER_SHIFT_WINDOW_SKIPPED symbol=%s", symbol)
            shift_window_kind = None
    structure_ctx = structure_context.analyze_symbol(symbol, by_tf, side)
    weekly_rhythm_ctx = weekly_rhythm_context.analyze_symbol(symbol, by_tf)
    erl_ctx = erl.analyze_symbol(symbol, by_tf, side)
    liquidity_ctx = liquidity_context.analyze_symbol(symbol, by_tf, side, alerts)
    continuation_liq_ctx = continuation_liquidity_context.analyze_symbol(symbol, by_tf, side, alerts)
    premium_discount_ctx = premium_discount.analyze_symbol(symbol, by_tf, side)
    regime_ctx = market_regime.analyze_symbol(symbol, by_tf)
    direction_regime_ctx = (market_direction_regime.analyze_symbol(symbol, by_tf, strength)
                            if getattr(cfg, "MARKET_DIRECTION_REGIME_ENABLED", True) else {})
    weekly_bias_ctx = (weekly_bias_context.analyze_symbol(symbol, by_tf, events=events or [], as_of=now_utc)
                       if getattr(cfg, "WEEKLY_BIAS_CONTEXT_ENABLED", True) else {})
    state_ctx = market_state.build(symbol, by_tf, side, events or [], now_utc) if getattr(cfg, "MARKET_STATE_ENABLED", True) else None
    imd_ctx = imd.analyze_symbol(symbol, market or {}, side) if market else None
    auction_ctx = auction_context.analyze_symbol(symbol, by_tf, side) if getattr(cfg, "AUCTION_CONTEXT_ENABLED", True) else None
    narrative_ctx = multi_tf_narrative.analyze_symbol(symbol, by_tf, side) if getattr(cfg, "MULTI_TF_NARRATIVE_ENABLED", True) else None
    setup_ctx = setup_memory.analyze(symbol, side, regime_ctx.name if regime_ctx else "") if getattr(cfg, "SETUP_MEMORY_ENABLED", True) else None
    idm_sweep_ctx = idm.analyze_symbol(symbol, by_tf, side)
    ict_route_ctx = ict_liquidity_route.analyze_symbol(symbol, by_tf, side, alerts)
    pdh_pdl_ctx = daily_high_low.analyze_pdh_pdl(by_tf, side)
    ohlc_ctx = ohlc_movement.setup_adjustment(by_tf, side) if getattr(cfg, "OHLC_MOVEMENT_FILTER_ENABLED", True) else {"allow": True, "quality_delta": 0}
    h4_zz = int((zz.get("zigzag_directions") or {}).get("H4", 0))
    evidence_families = _aligned_families(symbol, side, alerts)
    po3_fvg_ctx = po3_fvg_context.analyze(symbol, "LONG" if side > 0 else "SHORT", by_tf, alerts)
    evidence_families = po3_fvg_context.collapse_families(
        evidence_families, po3_fvg_ctx, "session_setup", "imbalance"
    )
    local_gate_ok, local_reaction_cluster = _local_reaction_gate(
        stack, h4_zz, side, alerts, symbol
    )
    if (getattr(cfg, "MASTER_LOCAL_REACTION_HTF_GATE_ENABLED", True)
            and local_reaction_cluster and not local_gate_ok):
        log.info(
            "MASTER_LOCAL_REACTION_BLOCK symbol=%s side=%s h1=%s h4=%s d1=%s h4_zz=%s",
            symbol, side,
            int(getattr(stack.views.get("H1"), "bias", 0)) if "H1" in stack.views else 0,
            int(getattr(stack.views.get("H4"), "bias", 0)) if "H4" in stack.views else 0,
            int(getattr(stack.views.get("D1"), "bias", 0)) if "D1" in stack.views else 0,
            h4_zz,
        )
        return None
    if local_reaction_cluster:
        # One causal reaction is one evidence family even when several scanners
        # describe it in different words.  This removes the old PDL+Chain+PinBar
        # quality stacking without disabling any of the source detectors.
        evidence_families = {"reaction_cluster"}
    now_utc = now_utc or datetime.now(timezone.utc)
    if _news_blocked(symbol, events or [], now_utc, side=side):
        return None

    usd_expected = _usd_expected(symbol, side)
    adaptive_main = str((direction_regime_ctx or {}).get("main_direction") or "NEUTRAL")
    adaptive_main_i = 1 if adaptive_main == "LONG" else -1 if adaptive_main == "SHORT" else 0
    # H4 structural consensus, H4 ZigZag and adaptive H4/KAMA are one parent
    # direction family.  They can strengthen a conflict, but never count as
    # several independent vetoes.
    higher_conflict = senior_side == -side or h4_zz == -side or adaptive_main_i == -side
    dxy_conflict = bool(usd_expected and dxy_bias and dxy_bias != usd_expected)
    # Старшие ТФ и H4 ZigZag — одна структурная группа. Одиночная группа
    # задаёт откат/штраф; сигнал блокируют только две независимые группы.
    conflict_groups = sum((higher_conflict, dxy_conflict))
    if conflict_groups >= 2:
        return None
    # HTF/LTF disagreement is a quality penalty. The hard guards are reserved
    # for stale/late/no-residual/unconfirmed events and independent risk facts.

    senior_n = sum(stack.views[k].bias == side for k in ("D1", "H4", "H1") if k in stack.views)
    junior_n = sum(stack.views[k].bias == side for k in ("H1", "M15", "M5") if k in stack.views)
    if getattr(cfg, "STAGE43_MASTER_GRADED_TF_POINTS", True):
        # Stage43 B4: 0/3 must not score like 2/3 (junior) or 1/3 (senior).
        quality = 56 + {3: 12, 2: 8, 1: 4}.get(senior_n, 1)
        quality += {3: 10, 2: 7, 1: 4}.get(junior_n, 2)
    else:
        quality = 56 + (12 if senior_n == 3 else (8 if senior_n == 2 else 4))
        quality += 10 if junior_n == 3 else 7
    # HH/HL + ZigZag + MSS/BOS are one correlated STRUCTURE family.
    # One bounded adjustment replaces separate ZigZag/MSS stacking.
    quality += structure_context.score_delta(structure_ctx, side)
    profile_confirmation = int(zz.get("profile_confirmation") or 0)
    if getattr(cfg, "STAGE62_MASTER_PROFILE_FOR_SIDE", True):
        # Stage62 (F54-1): zigzag_scanner returns the profile consensus for ITS
        # own side (event side or main side). Master may be judging the
        # opposite side; then +1 «confirms ZigZag's SHORT» was paid as +4 to a
        # LONG. Re-evaluate the same completed-swing profiles for Master's side.
        import swing_profile
        profile_confirmation = swing_profile.consensus(zz.get("swing_profiles") or {}, side)
    quality += 4 if profile_confirmation > 0 else 0
    quality += min(10, max(0, int(max(0.0, directed_gap) * 40)))
    # Correlated scanners count once per family. Independent families can add
    # bounded confluence without turning duplicate descriptions into votes.
    quality += 7 + min(6, max(0, len(evidence_families) - 1) * 2)
    if usd_expected and dxy_bias == usd_expected:
        quality += 5
    # IRL + ERL + IDM + PDH/PDL live in one liquidity-route family.
    # BPR / propulsion alignment is already represented by the imbalance/blocks
    # evidence family when those cards exist — do not pay a second coin.
    quality += max(0, liquidity_context.score_delta(liquidity_ctx))
    # Continuation lifecycle is context inside existing structure/liquidity/PD-array facts; never a new family.
    quality += continuation_liquidity_context.score_delta(continuation_liq_ctx, side)
    if ltf_ctx and ltf_ctx.alignment > 0:
        quality += int(getattr(cfg, "LTF_CONFIRM_ALIGN_BONUS", 5))
    # MSS/CHOCH are already represented inside the single STRUCTURE adjustment above.
    if premium_discount_ctx and premium_discount_ctx.alignment > 0: quality += int(getattr(cfg, "PD_ALIGN_BONUS", 2))
    quality += max(0, ict_liquidity_route.score_delta(ict_route_ctx))
    if imd_ctx and imd_ctx.alignment > 0:
        quality += int(getattr(cfg, "IMD_ALIGN_BONUS", 4))
    quality += int(ohlc_ctx.get("quality_delta", 0))
    candle_ctx = candle_context.analyze_symbol(symbol, by_tf, side, "H1")
    trading_ctx = trading_intelligence_context.analyze_symbol(symbol, by_tf, side, "H1")
    path_ctx = path_quality_context.analyze_symbol(symbol, by_tf, side, alerts)
    decision_quality_ctx = decision_quality_context.analyze_symbol(symbol, by_tf, side)
    turtle_ctx = turtle_breakout_context.analyze_symbol(symbol, by_tf, side)
    pattern_failure_ctx = pattern_failure_context.analyze_symbol(symbol, by_tf, side)
    strategy_policy_ctx = (
        strategy_book_policy.assess_candidate(
            symbol, "LONG" if side > 0 else "SHORT", alerts, direction_regime_ctx,
            weekly_bias=weekly_bias_ctx, turtle_context=turtle_ctx, pattern_failure=pattern_failure_ctx,
        ) if getattr(cfg, "STRATEGY_BOOK_POLICY_ENABLED", True) else {}
    )
    # KILLER already applied the same book-context stack to become eligible.
    # Do not pay those coins again on the same pair/side.
    killer_already = any(
        "🏹🎯 KILLER" in (text or "") and _pair(text) == symbol and _side(text) == side
        for text in (alerts or [])
    )
    context_deltas = (
        candle_context.score_delta(candle_ctx, side),
        trading_intelligence_context.score_delta(trading_ctx, side),
        path_quality_context.score_delta(path_ctx, side),
        decision_quality_context.score_delta(decision_quality_ctx, side),
        turtle_breakout_context.score_delta(turtle_ctx, side),
        auction_context.score_delta(auction_ctx, side),
        multi_tf_narrative.score_delta(narrative_ctx, side),
        setup_memory.score_delta(setup_ctx),
    )
    # Stage53: a penalty added BEFORE min(94, …) disappears whenever the raw
    # score is above 94 (exhaustion −6 on raw 101 still gave 94). The comment
    # below promised «штрафы после лимита»; now every negative context delta,
    # negative regime/strategy delta and exhaustion really are applied after it.
    late_penalty = bool(getattr(cfg, "STAGE53_MASTER_PENALTIES_AFTER_CAP", True))
    deferred = 0
    if not killer_already:
        if late_penalty:
            quality += sum(d for d in context_deltas if d > 0)
            deferred += sum(d for d in context_deltas if d < 0)
        else:
            quality += sum(context_deltas)
    elif getattr(cfg, "STAGE43_KILLER_KEEPS_CONTEXT_PENALTIES", True):
        # Stage43 B2: KILLER must not pay the same bonuses twice, but its
        # presence must not erase the context PENALTIES either.
        if late_penalty:
            deferred += sum(d for d in context_deltas if d < 0)
        else:
            quality += sum(d for d in context_deltas if d < 0)
    regime_weight = market_regime.quality_adjustment(regime_ctx, side, ohlc_ctx)
    regime_delta = int(regime_weight.get("delta", 0))
    if late_penalty and regime_delta < 0:
        deferred += regime_delta
    else:
        quality += regime_delta
    if state_ctx and state_ctx.liquidity and state_ctx.liquidity.confidence >= 60:
        quality += 2
    if state_ctx and state_ctx.exhaustion and state_ctx.exhaustion.exhausted:
        if late_penalty:
            deferred -= 6
        else:
            quality -= 6
    quality = min(94, quality)
    # Strategy/book coordination is one bounded soft adjustment. Books are
    # sequential roles, not extra votes, so the delta is applied once.
    strategy_delta = int((strategy_policy_ctx or {}).get("quality_delta", 0) or 0)
    if late_penalty and strategy_delta < 0:
        deferred += strategy_delta
    else:
        quality += strategy_delta
    quality = min(94, quality)
    quality += deferred
    # Штрафы применяются после верхнего лимита, чтобы сильная базовая оценка
    # не скрывала одиночное противоречие за значением 94/100.
    if opposite:
        quality -= 5
    if strength_conflict and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True):
        quality -= min(8, 3 + int(max(0.0, minimum_gap-directed_gap) * 30))
    ltf_dedup = getattr(cfg, "STAGE43_MASTER_DEDUP_PENALTIES", True)
    ltf_consensus_against = bool(ltf and ltf != side)
    if ltf_consensus_against:
        quality -= 6
    if dxy_conflict:
        quality -= 4
    if higher_conflict:
        quality -= 4
    if liquidity_ctx and liquidity_context.score_delta(liquidity_ctx) < 0:
        quality += liquidity_context.score_delta(liquidity_ctx)
    if ltf_ctx and ltf_ctx.alignment < 0 and not (ltf_dedup and ltf_consensus_against):
        # Stage43 B3: one M15/M5 disagreement = one penalty (the -6 above).
        quality -= int(getattr(cfg, "LTF_CONFIRM_CONFLICT_PENALTY", 5))
    if bpr_ctx and bpr_ctx.alignment < 0:
        quality -= int(getattr(cfg, "BPR_CONFLICT_PENALTY", 4))
    if propulsion_ctx and propulsion_ctx.alignment < 0:
        quality -= int(getattr(cfg, "PROPULSION_CONFLICT_PENALTY", 4))
    if shift_window_kind is not None:
        if shift_window_kind == "MSS":
            quality -= int(getattr(cfg, "MSS_CONFLICT_PENALTY", 7))
        elif shift_window_kind == "CHOCH":
            quality -= int(getattr(cfg, "CHOCH_CONFLICT_PENALTY", 6))
    elif mss_ctx and mss_ctx.alignment < 0:
        quality -= int(getattr(cfg, "MSS_CONFLICT_PENALTY", 7))
    elif choch_ctx and choch_ctx.alignment < 0:
        quality -= int(getattr(cfg, "CHOCH_CONFLICT_PENALTY", 6))
    if premium_discount_ctx and premium_discount_ctx.alignment < 0: quality -= int(getattr(cfg, "PD_CONFLICT_PENALTY", 2))
    if imd_ctx and imd_ctx.alignment < 0:
        quality -= int(getattr(cfg, "IMD_CONFLICT_PENALTY", 4))
    if idm_sweep_ctx and idm_sweep_ctx.alignment < 0:
        quality -= int(getattr(cfg, "IDM_UNSWEPT_PENALTY", 3))
    # Unified ICT route only adds the missing coherence conflict; it is not a new vote.
    if ict_route_ctx and ict_route_ctx.alignment < 0:
        quality -= ict_liquidity_route.conflict_penalty(ict_route_ctx)
    if pdh_pdl_ctx and pdh_pdl_ctx.alignment < 0:
        quality -= int(getattr(cfg, "PDH_PDL_UNSWEPT_PENALTY", 2))
    if profile_confirmation < 0:
        quality -= 3
    elif not h4_zz:
        quality -= 2
    if senior_side == -side and not (ltf_dedup and higher_conflict):
        # Stage43 B3: senior_side == -side is already inside higher_conflict (-4).
        quality -= 2
    if quality < int(getattr(cfg, "MASTER_MIN_QUALITY", 78)):
        return None

    life = None
    if getattr(cfg, "TRADE_LIFECYCLE_ENABLED", True):
        try:
            local_tz = ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))
            life = trade_lifecycle.evaluate(
                symbol, side, by_tf, events or [], now_utc,
                regime_name=getattr(regime_ctx, "name", "") if regime_ctx else "",
                # Stage64 (C62-1): the session clock follows the snapshot
                # time, not the host clock (identical live, correct in replay).
                now_local=(now_utc.astimezone(local_tz)
                           if getattr(cfg, "STAGE64_LIFECYCLE_SNAPSHOT_CLOCK", True)
                           and now_utc is not None and now_utc.tzinfo is not None
                           else datetime.now(local_tz)),
            )
        except Exception:
            log.exception("TRADE_LIFECYCLE_MASTER %s", symbol)
            life = None
        if life and not life.allow_new_entry and not life.allow_manage:
            return None
        if life and not life.allow_new_entry:
            # Direction may still be valid for accompaniment, but this is not a
            # new Master entry and must not occupy the hourly new-entry cap.
            return None

    confidence = min(91, quality - 4)
    return {
        "symbol": symbol,
        "side": "LONG" if side > 0 else "SHORT",
        "quality": quality,
        "confidence": confidence,
        "gap": gap,
        "strength_conflict": strength_conflict,
        "ltf_side": "LONG" if ltf > 0 else ("SHORT" if ltf < 0 else "RANGE"),
        "senior_n": senior_n,
        "junior_n": junior_n,
        "evidence": aligned,
        "evidence_families": sorted(evidence_families),
        "structure_context": structure_context.describe(structure_ctx),
        "weekly_rhythm": weekly_rhythm_context.describe(weekly_rhythm_ctx),
        "weekly_rhythm_phase": weekly_rhythm_ctx.phase if weekly_rhythm_ctx else "NONE",
        "weekly_rhythm_alignment": weekly_rhythm_context.alignment(weekly_rhythm_ctx, side),
        "structure_state": structure_ctx.state,
        "dxy_bias": dxy_bias,
        "zigzag_h4": "LONG" if h4_zz > 0 else ("SHORT" if h4_zz < 0 else "RANGE"),
        "senior_side": "LONG" if senior_side > 0 else ("SHORT" if senior_side < 0 else "RANGE"),
        "conflict_groups": conflict_groups,
        "htf_irl": htf_irl.describe(irl),
        "htf_irl_alignment": irl.alignment if irl else 0,
        "liquidity_context": liquidity_context.describe(liquidity_ctx),
        "ict_liquidity_route": ict_liquidity_route.describe(ict_route_ctx),
        "ict_liquidity_route_state": ict_route_ctx.state if ict_route_ctx else "NONE",
        "ict_liquidity_route_ready": bool(ict_route_ctx and ict_route_ctx.ready),
        "continuation_liquidity_context": continuation_liquidity_context.describe(continuation_liq_ctx),
        "continuation_liquidity_ready": bool(continuation_liq_ctx and continuation_liq_ctx.ready),
        "po3_fvg_context": po3_fvg_context.describe(po3_fvg_ctx),
        "po3_fvg_confirmed": bool(po3_fvg_ctx.confirmed),
        "liquidity_residual_state": liquidity_ctx.residual_state if liquidity_ctx else "UNKNOWN",
        "ltf_confirmation": ltf_confirmation.describe(ltf_ctx),
        "ltf_confirmation_alignment": ltf_ctx.alignment if ltf_ctx else 0,
        "bpr": bpr.describe(bpr_ctx),
        "bpr_alignment": bpr_ctx.alignment if bpr_ctx else 0,
        "propulsion_block": propulsion_block.describe(propulsion_ctx),
        "propulsion_block_alignment": propulsion_ctx.alignment if propulsion_ctx else 0,
        "choch": choch.describe(choch_ctx),
        "choch_alignment": choch_ctx.alignment if choch_ctx else 0,
        "structural_shift_lifecycle": choch.describe_lifecycle(shift_lifecycle),
        "structural_shift_state": shift_lifecycle.state if shift_lifecycle else "NONE",
        "reversal_confirmed": bool(shift_lifecycle and shift_lifecycle.bos_confirmed),
        "mss": mss.describe(mss_ctx),
        "mss_alignment": mss_ctx.alignment if mss_ctx else 0,
        "shift_conflict_window": shift_window_kind or "",
        "erl": erl.describe(erl_ctx), "erl_alignment": erl_ctx.alignment if erl_ctx else 0,
        "premium_discount": premium_discount.describe(premium_discount_ctx), "pd_alignment": premium_discount_ctx.alignment if premium_discount_ctx else 0,
        "inducement": idm.describe(idm_sweep_ctx), "inducement_alignment": idm_sweep_ctx.alignment if idm_sweep_ctx else 0,
        "market_regime": market_regime.describe(regime_ctx),
        "market_direction_regime": direction_regime_ctx,
        "weekly_bias": weekly_bias_ctx,
        "strategy_book_policy": strategy_policy_ctx,
        "master_strategy_cycle": (strategy_policy_ctx or {}).get("master_cycle"),
        "market_regime_weight": regime_weight,
        "imd": imd.describe(imd_ctx),
        "imd_alignment": imd_ctx.alignment if imd_ctx else 0,
        "idm": idm.describe(idm_sweep_ctx),
        "idm_alignment": idm_sweep_ctx.alignment if idm_sweep_ctx else 0,
        "pdh_pdl": daily_high_low.describe_pdh_pdl(pdh_pdl_ctx),
        "pdh_pdl_alignment": pdh_pdl_ctx.alignment if pdh_pdl_ctx else 0,
        "ohlc": ohlc_ctx,
        "candle_context": candle_context.describe(candle_ctx),
        "candle_context_score": candle_ctx.score,
        "trading_intelligence_context": trading_intelligence_context.describe(trading_ctx),
        "trading_intelligence_score": trading_ctx.score,
        "path_quality_context": path_quality_context.describe(path_ctx),
        "path_quality_score": path_ctx.score if path_ctx else None,
        "decision_quality_context": decision_quality_context.describe(decision_quality_ctx),
        "decision_quality_score": decision_quality_ctx.score if decision_quality_ctx else None,
        "turtle_breakout_context": turtle_breakout_context.describe(turtle_ctx),
        "turtle_breakout_score": turtle_ctx.score if turtle_ctx else None,
        "pattern_failure_context": pattern_failure_context.describe(pattern_failure_ctx),
        "pattern_failure_score": pattern_failure_ctx.score if pattern_failure_ctx else None,
        "auction_context": auction_context.describe(auction_ctx),
        "multi_tf_narrative": multi_tf_narrative.describe(narrative_ctx),
        "setup_memory": setup_memory.describe(setup_ctx),
        "market_state": state_ctx.as_dict() if state_ctx else None,
        "trade_lifecycle": life.describe() if life else "",
        "trade_lifecycle_status": life.status if life else "",
        "trade_lifecycle_reason": life.reason if life else "",
    }


def analyze_local_amd_symbol(
    symbol: str,
    by_tf: dict,
    strength: dict[str, float],
    alerts: list[str],
    events: list[newsmod.NewsEvent] | None = None,
    now_utc: datetime | None = None,
) -> dict | None:
    """Ранний локальный выход: завершённый AMD + M15/M5 + сила.

    H1 может ещё сохранять прежний средний уклон: сам AMD уже требует
    закрытого H1-пробоя. Старшее направление здесь не объявляется основным.
    """
    if not getattr(cfg, "LOCAL_AMD_EARLY_ENABLED", True):
        return None
    stack = build_stack(symbol, by_tf, strength)
    if not stack:
        return None
    amd_sources = [
        text for text in alerts
        if _pair(text) == symbol
        and "AMD / POWER OF THREE" in text.upper()
        and "ПОДТВЕРЖДЁННЫЙ ВЫХОД" in text.upper()
        and _side(text)
    ]
    if not amd_sources:
        return None
    sides = {_side(text) for text in amd_sources}
    if len(sides) != 1:
        return None
    side = sides.pop()
    # Два закрытых младших ТФ должны одновременно подтверждать выход.
    if any(k not in stack.views or stack.views[k].bias != side for k in ("M15", "M5")):
        return None
    gap = stack.strength_gap
    minimum_gap = float(getattr(cfg, "LOCAL_AMD_MIN_STRENGTH_GAP", 0.08))
    if gap * side < minimum_gap and not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True):
        return None
    # Старые кандидаты других модулей могут описывать предыдущий откат.
    # Для ранней ветки источником является только завершённая AMD-модель.
    aligned = ["подтверждена модель AMD / Power of Three"]
    now_utc = now_utc or datetime.now(timezone.utc)
    if _news_blocked(symbol, events or [], now_utc, side=side):
        return None
    senior_n = sum(stack.views[k].bias == side for k in ("D1", "H4", "H1") if k in stack.views)
    junior_n = sum(stack.views[k].bias == side for k in ("H1", "M15", "M5") if k in stack.views)
    quality = min(86, 72 + (6 if junior_n == 3 else 3) + min(6, int(max(0.0, gap * side) * 30)) + 5)
    return {
        "symbol": symbol,
        "side": "LONG" if side > 0 else "SHORT",
        "quality": quality,
        "confidence": max(70, quality - 6),
        "gap": gap,
        "senior_n": senior_n,
        "junior_n": junior_n,
        "evidence": aligned,
        "evidence_families": ["session_setup"],
        "dxy_bias": 0,
        "local_early": True,
        "zigzag_h4": "RANGE",
    }


def analyze_local_amd_market(
    market: dict,
    strength: dict[str, float],
    module_alerts: list[str],
    events: list[newsmod.NewsEvent] | None = None,
    now_utc: datetime | None = None,
) -> list[dict]:
    results = []
    for symbol in cfg.PAIRS:
        try:
            item = analyze_local_amd_symbol(
                symbol, market.get(symbol) or {}, strength, module_alerts,
                events=events, now_utc=now_utc,
            )
            if item:
                results.append(item)
        except Exception:
            log.exception("Local AMD %s", symbol)
    results.sort(key=lambda item: (item["quality"], abs(item["gap"])), reverse=True)
    return results


def format_message(result: dict) -> str:
    side = result["side"]
    icon = "🟢" if side == "LONG" else "🔴"
    expected = _usd_expected(result["symbol"], 1 if side == "LONG" else -1)
    dxy = ("нейтрален и не противоречит" if not result["dxy_bias"] else
           ("подтверждает" if result["dxy_bias"] == expected else "не подтверждает локальное движение"))
    zz_h4 = result.get("zigzag_h4", side)
    zz_line = ("• ZigZag H4 нейтрален" if zz_h4 == "RANGE" else
               (f"• ZigZag H4 подтверждает {side}" if zz_h4 == side
                else f"• ZigZag H4 показывает старший {zz_h4}; текущий {side} учитывается как откат"))
    lines = [
        "━━━━━━━━━━━━━━━━━━",
        f"🧭 MASTER DIRECTION — {side}",
        "━━━━━━━━━━━━━━━━━━",
        "",
        f"💱 Пара: {result['symbol']}",
        f"{icon} Направление: {side}",
        f"💪 Качество: {result['quality']}/100",
        f"📈 Оценка согласования модели: {result['confidence']}/100 · не вероятность",
        "",
        "Подтверждения:",
        f"• D1/H4/H1: {result['senior_n']} из 3 подтверждают {side}",
        f"• H1/M15/M5: {result['junior_n']} из 3 подтверждают {side}",
        zz_line,
        f"• Разница силы валют: {result['gap']:+.2f}",
        f"• DXY: {dxy}",
    ]
    lines.extend(f"• {item}" for item in result["evidence"][:3])
    lines.extend([
        "",
        "✅ Факт: ключевые фильтры согласованы по закрытой H1-свече.",
    ])
    if result.get("trade_lifecycle"):
        lines.extend(["", f"• {result['trade_lifecycle']}"])
    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━",
    ])
    return "\n".join(lines)


def process_market(
    market: dict,
    strength: dict[str, float],
    module_alerts: list[str],
    dxy_bias: int = 0,
    events: list[newsmod.NewsEvent] | None = None,
    now_utc: datetime | None = None,
) -> list[str]:
    return [format_message(item) for item in analyze_market(
        market, strength, module_alerts, dxy_bias=dxy_bias,
        events=events, now_utc=now_utc,
    )]


def analyze_market(
    market: dict,
    strength: dict[str, float],
    module_alerts: list[str],
    dxy_bias: int = 0,
    events: list[newsmod.NewsEvent] | None = None,
    now_utc: datetime | None = None,
    priority_keys: set[tuple[str, str]] | None = None,
) -> list[dict]:
    """Возвращает подтверждённые результаты без преждевременного форматирования."""
    candidates = []
    # Performance telemetry is informational. Never reorder, combine, cache
    # across H1 snapshots, or replace the two directional verdicts.
    profile = []
    batch_started = time.perf_counter()
    for symbol in cfg.PAIRS:
        # Keep the source order and candidate direction order unchanged.
        sides = []
        for text in module_alerts:
            if _pair(text) != symbol:
                continue
            found = _side(text)
            if found in (-1, 1) and found not in sides:
                sides.append(found)
        if not sides:
            if getattr(cfg, "MASTER_REQUIRE_MODULE_TRIGGER", True):
                continue  # cannot pass mandatory evidence gate
            sides = [0]
        # One read-only stack for all sides of the same PAIR and market snapshot.
        try:
            shared_stack = build_stack(symbol, market.get(symbol) or {}, strength)
        except Exception:
            log.exception("Master Direction MTF stack %s", symbol)
            continue
        if not shared_stack:
            continue
        for candidate_side in sides:
            started = time.perf_counter()
            try:
                result = analyze_symbol(
                    symbol, market.get(symbol) or {}, strength, module_alerts,
                    dxy_bias=dxy_bias, events=events, now_utc=now_utc, market=market,
                    side_override=candidate_side, _prebuilt_stack=shared_stack,
                )
                if result:
                    candidates.append(result)
            except Exception:
                log.exception("Master Direction %s", symbol)
            finally:
                profile.append((symbol, candidate_side, round(time.perf_counter() - started, 3)))
    elapsed = time.perf_counter() - batch_started
    if elapsed >= 2.0:
        # A single compact event, never one message per scanner or rejection.
        log.info("MASTER_TIMING_OBSERVE_ONLY elapsed_s=%.3f candidates=%d "
                 "confirmed=%d slowest=%s", elapsed, len(profile), len(candidates),
                 sorted(profile, key=lambda row: row[2], reverse=True)[:5])
    candidates.sort(key=lambda item: (item["quality"], abs(item["gap"])), reverse=True)
    # 0 = без лимита: не отбрасываем более поздние качественные кандидаты.
    limit = int(getattr(cfg, "MASTER_MAX_SIGNALS_PER_H1", 0) or 0)
    selected = candidates[:limit] if limit > 0 else list(candidates)
    if priority_keys:
        have = {(item.get("symbol"), item.get("side")) for item in selected}
        extras = []
        remaining = candidates[limit:] if limit > 0 else []
        for item in remaining:
            key = (item.get("symbol"), item.get("side"))
            if key in priority_keys and key not in have:
                extras.append(item)
                have.add(key)
        if extras:
            selected = selected + extras
    return selected
