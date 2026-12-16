"""Общий слой поверх фактов модулей.

Модули по-прежнему находят свои события. Этот файл решает три вещи,
которые один сканер не видит:

1. Несколько модулей про одну и ту же пару и сторону = один факт, не пачка писем.
2. Если движение уже против старшей структуры — это откат, а не новый импульс.
3. Если путь до ближайшей цели уже в основном пройден — факт остаётся внутри,
   в Telegram как «новый вход» не уходит.
"""
from __future__ import annotations

import hashlib
import logging
import re

import config as cfg
import signal_contract
import movement_progress
import ohlc_movement
import market_regime
import pullback_regime
import zigzag_scanner
import decision_journal
import multi_tf_currency_strength
import evidence_uncertainty_context
import information_flow_context
import evidence_reliability_context
import layer11_change_point_context
import layer12_regime_memory
import layer13_drift_attribution
import layer14_adaptive_confidence
import layer15_event_sequence
import layer16_structured_intelligence
import layer17_market_state_graph
import layer18_scenario_integrity
import layer19_evidence_independence
import layer20_decision_readiness
import layer21_mathematical_core
import layer22_mathematical_stability
import layer23_mathematical_confidence
import layer24_mathematical_resilience
import layer25_information_value
import layer26_mathematical_coherence
import layer27_uncertainty_budget
import layer28_decision_margin
import layer29_support_geometry
import layer30_stack_consistency
import layer31_joint_robustness
import layer32_local_stability
import layer33_dependency_audit
import layer34_recursive_echo_guard
import layer35_complexity_budget
import layer36_component_influence
import layer37_pairwise_interaction
import layer38_coalition_robustness
import layer39_marginal_attribution
import layer40_nonlinear_redundancy
import layer41_residual_information
import layer42_downside_tail
import layer43_asymmetry
import layer44_aggregator_agreement
import layer45_final_mathematical_consensus
import mathematical_consensus_bridge
import manipulation_leg_projection
from analysis import analyze_tf

log = logging.getLogger("fxbot.context")

_SOURCE_MARKERS = (
    ("KILLER", "Killer"),
    ("ICT SILVER BULLET", "Silver Bullet"),
    ("POWER OF THREE", "AMD"),
    ("СНЯТИЕ ЛИКВИДНОСТИ", "Liquidity Sweep"),
    ("ORDER BLOCK", "Order Block"),
    ("BREAKER BLOCK", "Breaker Block"),
    ("ВЫХОД ИЗ ФАЗЫ", "Accumulation/Distribution"),
    ("ВЫХОД ИЗ ЗОНЫ КОНСОЛИДАЦИИ", "Consolidation"),
    ("CHAIN ENTRY", "Chain Entries"),
    ("ПАТТЕРН ПОДТВЕРЖДЁН", "Patterns"),
    ("QUASIMODO — QM", "Quasimodo"),
    ("ДИСБАЛАНС", "Disbalance"),
    ("IMBALANCE", "Imbalance/FVG"),
    ("СЕТКИ ФИБОНАЧЧИ", "Fibonacci"),
    ("FIB + SMC", "Fib+SMC"),
    ("ATS REVERSAL", "ATS"),
    ("SMART MONEY 62-26", "Smart Money 62-26"),
    ("ПРОБОЙ PDH", "Daily High/Low"),
    ("ПРОБОЙ PDL", "Daily High/Low"),
    ("СНЯТИЕ PDH", "Daily High/Low"),
    ("СНЯТИЕ PDL", "Daily High/Low"),
    ("ZIGZAG", "ZigZag"),
    ("ПРОБОЙ УРОВНЯ", "Levels"),
    ("ОТБОЙ ОТ", "Levels"),
    ("ЛОЖНЫЙ ПРОБОЙ", "Levels"),
    ("РЕТТЕСТ УРОВНЯ", "Levels"),
    ("РЕТЕСТ УРОВНЯ", "Levels"),
    ("СМЕНА РОЛИ", "Levels"),
    ("POC —", "POC"),
    ("CRT —", "CRT"),
    ("СТРУКТУРНЫЙ РЕТЕСТ", "Retest"),
    # Stage31 audit: markers present in signal_contract.SOURCE_MARKERS but
    # missing here made these cards "Модуль" — one shared cooldown bucket
    # (BPR could silence a Levels hold and vice versa) and unlabeled journals.
    # Appended LAST so no existing card changes its name/fingerprint.
    ("BALANCED PRICE RANGE", "BPR"),
    ("УДЕРЖАНИЕ ПОДТВЕРЖДЕНО", "Levels"),
    ("СТРУКТУРНЫЙ РЕТТЕСТ", "Retest"),
)


def pair_of(text: str) -> str:
    return signal_contract.pair_of(text)


def side_of(text: str) -> str:
    return signal_contract.side_of(text)


def source_name(text: str) -> str:
    upper = (text or "").upper()
    if getattr(cfg, "STAGE104_SOURCE_NAME_HEADER_FIRST", True):
        # Stage104: the card TITLE names the module.  Scanning the whole text
        # first gave Breaker Block -> «Order Block» («Исходный Order Block»),
        # Fib+SMC -> «Liquidity Sweep»/«Order Block» («SMC-подтверждение»),
        # BPR -> «Imbalance/FVG»: foreign cooldown, journal and module weight.
        head = [line.strip() for line in upper.splitlines()
                if line.strip() and not line.strip().startswith("━")][:3]
        for line in head:
            for marker, name in _SOURCE_MARKERS:
                if marker in line:
                    return name
    for marker, name in _SOURCE_MARKERS:
        if marker in upper:
            return name
    return "Модуль"


_VOLATILE_EVENT_LINE = re.compile(
    r"^(?:Текущая цена:|Качество:|Вероятность:|Оценка сценария:|Killer Score:|"
    r"Уверенность(?: модели)?:|Статус решения:|Currency Strength:|"
    r"Контекст младших ТФ:).*$",
    re.M | re.I,
)


def event_fingerprint(text: str) -> str:
    """Stable id for one setup: pair/side/source + structural lines, not live price."""
    cleaned = _VOLATILE_EVENT_LINE.sub("", text or "")
    keep = []
    for raw in cleaned.splitlines():
        line = raw.strip()
        if not line or line.startswith("━"):
            continue
        keep.append(line)
        if len(keep) >= 10:
            break
    blob = "|".join([pair_of(text), side_of(text), source_name(text), *keep])
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


def _quality(text: str) -> int:
    match = re.search(r"(?:Killer Score|Качество|Уверенность модели|Вероятность|Оценка сценария):\s*(\d{1,3})", text or "")
    return int(match.group(1)) if match else 70


def _opposite_priority(ctx: dict, text: str):
    """Tie-break opposite candidates by structure, never by strength alone.

    The legacy score is selectable for historical A/B replay. With observation
    mode enabled, the currency gap does NOT choose which side may be published.
    """
    if not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True):
        return (float(ctx.get("directed_gap") or 0.0) * 10.0
                + int(ctx.get("junior_n") or 0))
    # H4 ZigZag agreement, senior closed-candle bias, junior confirmation,
    # then originating module quality. None of these keys is currency strength.
    return (
        0 if ctx.get("against_h4") else 1,
        int(ctx.get("senior_n") or 0),
        int(ctx.get("junior_n") or 0),
        _quality(text),
    )


def _tf_biases(by_tf: dict) -> dict[str, int]:
    views = {}
    for tf, minutes in (("D1", 1440), ("H4", 240), ("H1", 60), ("M15", 15), ("M5", 5)):
        bars = movement_progress.closed_candles(by_tf.get(tf) or [], minutes)
        views[tf] = analyze_tf(tf, tf, bars).bias if len(bars) >= 20 else 0
    return views


def _h4_zigzag(symbol: str, by_tf: dict) -> int:
    try:
        snap = zigzag_scanner.analyze_symbol(symbol, by_tf)
        return int((snap.get("zigzag_directions") or {}).get("H4", 0) or 0)
    except Exception:
        log.exception("context h4 zigzag %s", symbol)
        return 0


def _strength_gap(symbol: str, strength: dict) -> float:
    try:
        base, quote = symbol.split("/")
        return float(strength.get(base, 0)) - float(strength.get(quote, 0))
    except (TypeError, ValueError):
        return 0.0


def inspect(symbol: str, side: str, by_tf: dict, strength: dict) -> dict:
    """Снимок рынка для уже найденного модульного факта."""
    direction = 1 if side == "LONG" else -1
    views = _tf_biases(by_tf)
    h4_zz = _h4_zigzag(symbol, by_tf)
    gap = _strength_gap(symbol, strength)
    directed_gap = gap * direction
    mode = movement_progress._movement_mode(direction, views.get("D1", 0), views.get("H4", 0), by_tf, symbol)
    route = movement_progress.analyze_for_side(symbol, by_tf, strength, side)
    if not route:
        route = movement_progress.analyze_progress(symbol, by_tf, strength)
        if route and route.get("side") != side:
            route = None
    progress = int((route or {}).get("progress") or 0)
    manipulation_projection = manipulation_leg_projection.analyze(symbol, by_tf, direction)
    manipulation_target_alignment = manipulation_leg_projection.target_alignment(
        (route or {}).get("targets") or [], manipulation_projection
    )
    junior_n = sum(views[tf] == direction for tf in ("H1", "M15", "M5"))
    senior_n = sum(views[tf] == direction for tf in ("D1", "H4", "H1"))
    ohlc = {"available": False}
    if getattr(cfg, "OHLC_MOVEMENT_FILTER_ENABLED", True):
        ohlc = ohlc_movement.combine(
            [
                (tf, movement_progress.closed_candles(by_tf.get(tf) or [], minutes))
                for tf, minutes in (("H4", 240), ("H1", 60), ("M15", 15), ("M5", 5))
            ],
            direction,
        )
    against_h4 = bool(h4_zz and h4_zz != direction)
    regime = market_regime.analyze_symbol(symbol, by_tf)
    regime_name = regime.name if regime else "UNKNOWN"
    # A prolonged counter-move inside an objectively non-directional market is
    # RANGE/COMPRESSION, not an endlessly extending pullback.
    if regime_name in ("RANGE", "COMPRESSION"):
        mode = regime_name
    return {
        "symbol": symbol,
        "side": side,
        "mode": mode,
        "regime": regime_name,
        "gap": gap,
        "directed_gap": directed_gap,
        "h4_zz": h4_zz,
        "against_h4": against_h4,
        "views": views,
        "junior_n": junior_n,
        "senior_n": senior_n,
        "progress": progress,
        "progress_observed": route is not None and route.get("progress") is not None,
        "route": route,
        "manipulation_projection": manipulation_projection,
        "manipulation_target_alignment": manipulation_target_alignment,
        "ohlc": ohlc,
        "weak_reversal": bool(ohlc.get("weak_reversal")),
    }


def verdict(ctx: dict) -> tuple[bool, str]:
    """False = не показывать как новый вход. Факт модуля уже сохранён сканером."""
    max_progress = int(getattr(cfg, "SIGNAL_INITIAL_MAX_PROGRESS_PCT", 35))
    min_junior = int(getattr(cfg, "CONTEXT_MIN_JUNIOR_AGREE", 2))
    min_gap = float(getattr(cfg, "CONTEXT_MIN_DIRECTED_GAP", 0.03))
    allow_pullback = bool(getattr(cfg, "CONTEXT_ALLOW_LABELED_PULLBACK", True))
    pullback_max = int(getattr(cfg, "CONTEXT_PULLBACK_MAX_PROGRESS_PCT", 25))

    if ctx.get("weak_reversal") and (
        ctx.get("against_h4")
        or str(ctx.get("structure_state") or "") in ("CONFIRMED", "SHIFT_CONFIRMED")
    ):
        return False, "weak_reversal"
    # Partial TF disagreement and ordinary strength mismatch are context, not
    # independent vetoes. Master already prices them into quality/probability.
    # Keep hard blocks only for objectively non-executable/false-reversal cases.
    if ctx["progress"] > max_progress and ctx["mode"] != "PULLBACK":
        return False, "late_tr1"
    transition_strict = (ctx.get("mode") == "TRANSITION"
                         and getattr(cfg, "STAGE86_TRANSITION_AS_PULLBACK", True))
    if ctx["against_h4"] or ctx["mode"] == "PULLBACK" or transition_strict:
        # Stage86 (C67-8): TRANSITION = senior D1/H4 against, pullback NOT yet
        # confirmed by geometry. It must not be checked softer (35%) than a
        # confirmed pullback (25%).
        if not allow_pullback:
            return False, "pullback_blocked"
        if ctx["progress"] > pullback_max:
            return False, "late_pullback"
        # Opposing currency strength is an audit warning, never a sole veto.
        if ctx["directed_gap"] < -float(getattr(cfg, "CONTEXT_PULLBACK_MAX_OPPOSITE_GAP", 0.12)):
            if not getattr(cfg, "CURRENCY_STRENGTH_ADVISORY_ONLY", True):
                return False, "pullback_strength_crush"
            return True, "pullback_strength_conflict_soft"
        return True, "transition" if transition_strict and not ctx["against_h4"] else "pullback"
    if ctx["junior_n"] < min_junior:
        return True, "junior_conflict_soft"
    if ctx["directed_gap"] < min_gap:
        return True, "strength_against_soft"
    return True, "impulse" if ctx["mode"] == "IMPULSE" else "local"


def _mode_line(ctx: dict, reason: str) -> str:
    zz = {1: "LONG", -1: "SHORT"}.get(int(ctx.get("h4_zz") or 0), "RANGE")
    if ctx["mode"] in ("RANGE", "COMPRESSION"):
        label = "БОКОВИК / RANGE" if ctx["mode"] == "RANGE" else "СЖАТИЕ / COMPRESSION"
        return (f"↔ Режим: {label}\n"
                f"H4 ZigZag: {zz} · младшие ТФ за {ctx['side']}: {ctx['junior_n']}/3\n"
                "Направленный откат не объявляем: рынок сейчас классифицирован как ненаправленный.")
    if reason == "pullback" or ctx["mode"] == "PULLBACK":
        return (
            "📉 Режим: ОТКАТ, не новый импульс\n"
            f"H4 ZigZag: {zz} · младшие ТФ за {ctx['side']}: {ctx['junior_n']}/3\n"
            "Это коррекция внутри старшего движения. Новый тренд отсюда не объявляем."
        )
    if reason == "transition" or (ctx["mode"] == "TRANSITION" and getattr(cfg, "STAGE86_TRANSITION_AS_PULLBACK", True)):
        return (
            "↕ Режим: ПЕРЕХОД · против старших ТФ\n"
            f"H4 ZigZag: {zz} · младшие ТФ за {ctx['side']}: {ctx['junior_n']}/3\n"
            "D1/H4 против, откат геометрией ещё не подтверждён. Проверяется как откат (порог 25%)."
        )
    if ctx["mode"] == "IMPULSE":
        return (
            "📈 Режим: ИМПУЛЬС по H4\n"
            f"H4 ZigZag: {zz} · младшие ТФ{(' за ' + str(ctx.get('side'))) if ctx.get('side') else ''}: {ctx['junior_n']}/3 · сила{(' в сторону ' + str(ctx.get('side'))) if ctx.get('side') else ' в сторону сигнала'}: {ctx['directed_gap']:+.2f}"
        )
    return (
        f"↕ Режим: ЛОКАЛЬНОЕ движение\n"
        f"H4 ZigZag: {zz} · младшие ТФ{(' за ' + str(ctx.get('side'))) if ctx.get('side') else ''}: {ctx['junior_n']}/3 · сила{(' в сторону ' + str(ctx.get('side'))) if ctx.get('side') else ' в сторону сигнала'}: {ctx['directed_gap']:+.2f}"
    )


def stamp(text: str, ctx: dict, reason: str, allies: list[str]) -> str:
    names = []
    seen = set()
    for raw in [text] + allies:
        name = source_name(raw)
        if name not in seen:
            seen.add(name)
            names.append(name)
    support = " · ".join(names[1:]) if len(names) > 1 else "нет, факт одиночный"
    block = [
        "",
        "—— контекст соседних модулей ——",
        _mode_line(ctx, reason),
        f"Подтверждают тот же факт: {support}",
    ]
    if ctx.get("progress"):
        block.append(f"Пройдено до ближайшей структурной цели: {ctx['progress']}%")
    return text.rstrip() + "\n" + "\n".join(block)


def prepare(alerts: list[str], market: dict, strength: dict) -> tuple[list[dict], list[tuple[str, str]]]:
    """Склеивает факты одной идеи и отсекает опоздавшие/ложные входы.

    Возвращает бандлы для Telegram и список (причина, текст) внутренних отказов.
    """
    if not getattr(cfg, "SIGNAL_CONTEXT_ENABLED", True):
        return [{"primary": text, "allies": [], "pair": pair_of(text), "side": side_of(text)} for text in alerts], []

    grouped: dict[tuple[str, str], list[str]] = {}
    neutral: list[str] = []
    for text in alerts:
        pair, side = pair_of(text), side_of(text)
        if not pair or not side:
            neutral.append(text)
            continue
        grouped.setdefault((pair, side), []).append(text)

    # Layer 8: passive pair-level evidence uncertainty. It cannot alter verdicts.
    pair_uncertainty = {}
    if getattr(cfg, "EVIDENCE_UNCERTAINTY_ENABLED", True):
        for pair_name in {p for p, _s in grouped}:
            pair_uncertainty[pair_name] = evidence_uncertainty_context.assess(
                grouped.get((pair_name, "LONG"), []),
                grouped.get((pair_name, "SHORT"), []),
            )

    dropped: list[tuple[str, str]] = []
    winners: dict[str, dict] = {}
    for (pair, side), texts in grouped.items():
        texts = sorted(texts, key=_quality, reverse=True)
        killer = next((item for item in texts if "🏹🎯 KILLER" in item), None)
        if killer:
            texts = [killer] + [item for item in texts if item != killer]
        primary, allies = texts[0], texts[1:]
        ctx = inspect(pair, side, market.get(pair) or {}, strength)
        # Same independent, closed-candle snapshot for every module/ally bundle.
        # Failures are telemetry-only; never cause a new entry or an entry veto.
        try:
            anchor = multi_tf_currency_strength.signal_h1_close(market, pair)
            ctx["currency_strength_mtf"] = multi_tf_currency_strength.inspect(market, pair, side, as_of=anchor)
        except Exception:
            log.exception("MULTI_TF_STRENGTH_CONTEXT_FAILED pair=%s", pair)
            ctx["currency_strength_mtf"] = {"status": "НЕТ ДАННЫХ", "decision_authority": False}
        if pair in pair_uncertainty:
            ctx["evidence_uncertainty"] = pair_uncertainty[pair]
        # Layer 9: lagged information-flow telemetry. Observe-only; computed before
        # learning the current batch, so it cannot use the present to explain itself.
        if getattr(cfg, "INFORMATION_FLOW_ENABLED", True):
            try:
                ctx["information_flow"] = information_flow_context.observe(pair, side, texts)
            except Exception:
                log.exception("INFORMATION_FLOW_CONTEXT_SKIPPED pair=%s", pair)
        # Layer 10: reliability/calibration-readiness synthesis. Passive telemetry only.
        if getattr(cfg, "EVIDENCE_RELIABILITY_ENABLED", True):
            try:
                ctx["evidence_reliability"] = evidence_reliability_context.assess(
                    ctx.get("evidence_uncertainty"), ctx.get("information_flow")
                )
            except Exception:
                log.exception("EVIDENCE_RELIABILITY_CONTEXT_SKIPPED pair=%s", pair)
        # Stage77: layers 11-13 learn one history per pair AND side (the batch
        # and its ctx are side-specific; a shared pair history alternated the
        # LONG/SHORT snapshots of the same scan).
        tele_key = f"{pair}|{side}" if getattr(cfg, "STAGE77_TELEMETRY_PER_SIDE", True) else pair
        # Layer 11: persistent concept-drift / change-point telemetry. OBSERVE_ONLY.
        if getattr(cfg, "LAYER11_CHANGE_POINT_ENABLED", True):
            try:
                ctx["change_point"] = layer11_change_point_context.assess(
                    tele_key, ctx, ctx.get("evidence_reliability")
                )
            except Exception:
                log.exception("LAYER11_CHANGE_POINT_SKIPPED pair=%s", pair)
        # Layer 12: recurring-context memory. OBSERVE_ONLY; consumes Layer 11, never trades.
        if getattr(cfg, "LAYER12_REGIME_MEMORY_ENABLED", True):
            try:
                ctx["regime_memory"] = layer12_regime_memory.assess(tele_key, ctx, ctx.get("change_point"))
            except Exception:
                log.exception("LAYER12_REGIME_MEMORY_SKIPPED pair=%s", pair)
        # Layer 13: drift attribution + sparse context-transition memory. OBSERVE_ONLY.
        if getattr(cfg, "LAYER13_DRIFT_ATTRIBUTION_ENABLED", True):
            try:
                ctx["drift_attribution"] = layer13_drift_attribution.assess(
                    tele_key, ctx, ctx.get("change_point"), ctx.get("regime_memory")
                )
            except Exception:
                log.exception("LAYER13_DRIFT_ATTRIBUTION_SKIPPED pair=%s", pair)
        # Layer 14: adaptive confidence calibration from mature replay outcomes. OBSERVE_ONLY.
        if getattr(cfg, "LAYER14_ADAPTIVE_CONFIDENCE_ENABLED", True):
            try:
                ctx["adaptive_confidence"] = layer14_adaptive_confidence.assess(pair, ctx)
            except Exception:
                log.exception("LAYER14_ADAPTIVE_CONFIDENCE_SKIPPED pair=%s", pair)
        # Layer 15: ordered event/setup lifecycle. OBSERVE_ONLY; no new vote or signal.
        if getattr(cfg, "LAYER15_EVENT_SEQUENCE_ENABLED", True):
            try:
                ctx["event_sequence"] = layer15_event_sequence.assess(
                    pair, side, texts, market.get(pair) or {}, ctx
                )
            except Exception:
                log.exception("LAYER15_EVENT_SEQUENCE_SKIPPED pair=%s", pair)
        # Layer 16: direct structured expert states. OBSERVE_ONLY; no vote/veto/signal.
        if getattr(cfg, "LAYER16_STRUCTURED_INTELLIGENCE_ENABLED", True):
            try:
                ctx["structured_intelligence"] = layer16_structured_intelligence.assess(
                    pair, side, market.get(pair) or {}, ctx
                )
                # Layer 15 remains backward compatible, but downstream consumers can
                # now use direct facts instead of parsing Telegram text.
                if isinstance(ctx.get("event_sequence"), dict):
                    ctx["event_sequence"]["structured_facts"] = ctx["structured_intelligence"].get("facts", [])
                    ctx["event_sequence"]["structured_sequence"] = ctx["structured_intelligence"].get("event_sequence", [])
            except Exception:
                log.exception("LAYER16_STRUCTURED_INTELLIGENCE_SKIPPED pair=%s", pair)
        # Layer 17: causal graph over canonical Layer 16 facts + Layer 15 order. OBSERVE_ONLY.
        if getattr(cfg, "LAYER17_MARKET_STATE_GRAPH_ENABLED", True):
            try:
                ctx["market_state_graph"] = layer17_market_state_graph.assess(
                    pair, side, ctx.get("structured_intelligence"), ctx.get("event_sequence")
                )
            except Exception:
                log.exception("LAYER17_MARKET_STATE_GRAPH_SKIPPED pair=%s", pair)
        # Layer 18: causal scenario-integrity audit over Layer 17. OBSERVE_ONLY.
        if getattr(cfg, "LAYER18_SCENARIO_INTEGRITY_ENABLED", True):
            try:
                ctx["scenario_integrity"] = layer18_scenario_integrity.assess(
                    pair, side, ctx.get("market_state_graph"),
                    ctx.get("structured_intelligence"), ctx.get("event_sequence")
                )
            except Exception:
                log.exception("LAYER18_SCENARIO_INTEGRITY_SKIPPED pair=%s", pair)
        # Layer 19: audit independent-vs-correlated evidence families. OBSERVE_ONLY.
        if getattr(cfg, "LAYER19_EVIDENCE_INDEPENDENCE_ENABLED", True):
            try:
                ctx["evidence_independence"] = layer19_evidence_independence.assess(
                    pair, side, ctx.get("structured_intelligence"), ctx.get("market_state_graph"),
                    ctx.get("scenario_integrity")
                )
            except Exception:
                log.exception("LAYER19_EVIDENCE_INDEPENDENCE_SKIPPED pair=%s", pair)
        # Layer 20: final diagnostic synthesis of the brain stack. OBSERVE_ONLY.
        if getattr(cfg, "LAYER20_DECISION_READINESS_ENABLED", True):
            try:
                ctx["decision_readiness"] = layer20_decision_readiness.assess(
                    pair, side, ctx.get("event_sequence"), ctx.get("structured_intelligence"),
                    ctx.get("market_state_graph"), ctx.get("scenario_integrity"),
                    ctx.get("evidence_independence")
                )
            except Exception:
                log.exception("LAYER20_DECISION_READINESS_SKIPPED pair=%s", pair)
        # Layer 21: unified mathematical coordinates. OBSERVE_ONLY.
        if getattr(cfg, "LAYER21_MATHEMATICAL_CORE_ENABLED", True):
            try:
                ctx["mathematical_core"] = layer21_mathematical_core.assess(
                    pair, side, ctx.get("structured_intelligence"), ctx.get("scenario_integrity"),
                    ctx.get("evidence_independence"), ctx.get("decision_readiness"),
                    ctx.get("adaptive_confidence")
                )
            except Exception:
                log.exception("LAYER21_MATHEMATICAL_CORE_SKIPPED pair=%s", pair)
        # Layer 22: mathematical robustness / consensus diagnostics. OBSERVE_ONLY.
        if getattr(cfg, "LAYER22_MATHEMATICAL_STABILITY_ENABLED", True):
            try:
                ctx["mathematical_stability"] = layer22_mathematical_stability.assess(
                    pair, side, ctx.get("structured_intelligence"), ctx.get("mathematical_core")
                )
            except Exception:
                log.exception("LAYER22_MATHEMATICAL_STABILITY_SKIPPED pair=%s", pair)
        # Layer 23: confidence in the mathematical conclusion itself. OBSERVE_ONLY.
        if getattr(cfg, "LAYER23_MATHEMATICAL_CONFIDENCE_ENABLED", True):
            try:
                ctx["mathematical_confidence"] = layer23_mathematical_confidence.assess(
                    pair, side, ctx.get("structured_intelligence"), ctx.get("mathematical_core"),
                    ctx.get("mathematical_stability")
                )
            except Exception:
                log.exception("LAYER23_MATHEMATICAL_CONFIDENCE_SKIPPED pair=%s", pair)
        # Layer 24: perturbation / timeframe-conflict resilience diagnostics. OBSERVE_ONLY.
        if getattr(cfg, "LAYER24_MATHEMATICAL_RESILIENCE_ENABLED", True):
            try:
                ctx["mathematical_resilience"] = layer24_mathematical_resilience.assess(
                    pair, side, ctx.get("structured_intelligence"), ctx.get("mathematical_core"),
                    ctx.get("mathematical_stability"), ctx.get("mathematical_confidence")
                )
            except Exception:
                log.exception("LAYER24_MATHEMATICAL_RESILIENCE_SKIPPED pair=%s", pair)
        # Layer 25: information value / evidence novelty diagnostics. OBSERVE_ONLY.
        if getattr(cfg, "LAYER25_INFORMATION_VALUE_ENABLED", True):
            try:
                ctx["information_value"] = layer25_information_value.assess(
                    pair, side, ctx.get("structured_intelligence"), ctx.get("mathematical_core"),
                    ctx.get("mathematical_stability"), ctx.get("mathematical_confidence"),
                    ctx.get("mathematical_resilience")
                )
            except Exception:
                log.exception("LAYER25_INFORMATION_VALUE_SKIPPED pair=%s", pair)
        # Layer 26: cross-estimator mathematical coherence diagnostics. OBSERVE_ONLY.
        if getattr(cfg, "LAYER26_MATHEMATICAL_COHERENCE_ENABLED", True):
            try:
                ctx["mathematical_coherence"] = layer26_mathematical_coherence.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value")
                )
            except Exception:
                log.exception("LAYER26_MATHEMATICAL_COHERENCE_SKIPPED pair=%s", pair)
        # Layer 27: residual mathematical uncertainty decomposition. OBSERVE_ONLY.
        if getattr(cfg, "LAYER27_UNCERTAINTY_BUDGET_ENABLED", True):
            try:
                ctx["uncertainty_budget"] = layer27_uncertainty_budget.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence")
                )
            except Exception:
                log.exception("LAYER27_UNCERTAINTY_BUDGET_SKIPPED pair=%s", pair)
        # Layer 28: mathematical distance-to-boundary / joint-shock margin. OBSERVE_ONLY.
        if getattr(cfg, "LAYER28_DECISION_MARGIN_ENABLED", True):
            try:
                ctx["decision_margin"] = layer28_decision_margin.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence"),
                    ctx.get("uncertainty_budget")
                )
            except Exception:
                log.exception("LAYER28_DECISION_MARGIN_SKIPPED pair=%s", pair)
        # Layer 29: balanced mathematical support geometry diagnostics. OBSERVE_ONLY.
        if getattr(cfg, "LAYER29_SUPPORT_GEOMETRY_ENABLED", True):
            try:
                ctx["support_geometry"] = layer29_support_geometry.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence"),
                    ctx.get("uncertainty_budget"), ctx.get("decision_margin")
                )
            except Exception:
                log.exception("LAYER29_SUPPORT_GEOMETRY_SKIPPED pair=%s", pair)
        # Layer 30: cross-layer mathematical consistency diagnostics. OBSERVE_ONLY.
        if getattr(cfg, "LAYER30_STACK_CONSISTENCY_ENABLED", True):
            try:
                ctx["stack_consistency"] = layer30_stack_consistency.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence"),
                    ctx.get("uncertainty_budget"), ctx.get("decision_margin"),
                    ctx.get("support_geometry")
                )
            except Exception:
                log.exception("LAYER30_STACK_CONSISTENCY_SKIPPED pair=%s", pair)
        # Layer 31: joint multi-coordinate mathematical stress test. OBSERVE_ONLY.
        if getattr(cfg, "LAYER31_JOINT_ROBUSTNESS_ENABLED", True):
            try:
                ctx["joint_robustness"] = layer31_joint_robustness.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence"),
                    ctx.get("uncertainty_budget"), ctx.get("decision_margin"),
                    ctx.get("support_geometry"), ctx.get("stack_consistency")
                )
            except Exception:
                log.exception("LAYER31_JOINT_ROBUSTNESS_SKIPPED pair=%s", pair)
        # Layer 32: local neighbourhood stability of the mathematical stack. OBSERVE_ONLY.
        if getattr(cfg, "LAYER32_LOCAL_STABILITY_ENABLED", True):
            try:
                ctx["local_stability"] = layer32_local_stability.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence"),
                    ctx.get("uncertainty_budget"), ctx.get("decision_margin"),
                    ctx.get("support_geometry"), ctx.get("stack_consistency"),
                    ctx.get("joint_robustness")
                )
            except Exception:
                log.exception("LAYER32_LOCAL_STABILITY_SKIPPED pair=%s", pair)
        # Layer 33: leave-one-out dependency audit of the mathematical stack. OBSERVE_ONLY.
        if getattr(cfg, "LAYER33_DEPENDENCY_AUDIT_ENABLED", True):
            try:
                ctx["dependency_audit"] = layer33_dependency_audit.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence"),
                    ctx.get("uncertainty_budget"), ctx.get("decision_margin"),
                    ctx.get("support_geometry"), ctx.get("stack_consistency"),
                    ctx.get("joint_robustness"), ctx.get("local_stability")
                )
            except Exception:
                log.exception("LAYER33_DEPENDENCY_AUDIT_SKIPPED pair=%s", pair)
        # Layer 34: recursive/meta-score echo audit. OBSERVE_ONLY.
        if getattr(cfg, "LAYER34_RECURSIVE_ECHO_GUARD_ENABLED", True):
            try:
                ctx["recursive_echo_guard"] = layer34_recursive_echo_guard.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence"),
                    ctx.get("uncertainty_budget"), ctx.get("decision_margin"),
                    ctx.get("support_geometry"), ctx.get("stack_consistency"),
                    ctx.get("joint_robustness"), ctx.get("local_stability"),
                    ctx.get("dependency_audit")
                )
            except Exception:
                log.exception("LAYER34_RECURSIVE_ECHO_GUARD_SKIPPED pair=%s", pair)
        # Layer 35: marginal diagnostic value versus mathematical complexity. OBSERVE_ONLY.
        if getattr(cfg, "LAYER35_COMPLEXITY_BUDGET_ENABLED", True):
            try:
                ctx["complexity_budget"] = layer35_complexity_budget.assess(
                    pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
                    ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
                    ctx.get("information_value"), ctx.get("mathematical_coherence"),
                    ctx.get("uncertainty_budget"), ctx.get("decision_margin"),
                    ctx.get("support_geometry"), ctx.get("stack_consistency"),
                    ctx.get("joint_robustness"), ctx.get("local_stability"),
                    ctx.get("dependency_audit"), ctx.get("recursive_echo_guard")
                )
            except Exception:
                log.exception("LAYER35_COMPLEXITY_BUDGET_SKIPPED pair=%s", pair)
        # Layers 36-44: terminal mathematical diagnostics over the primary
        # coordinates. OBSERVE_ONLY: they are recorded in ctx/journal and cannot
        # alter verdict, thresholds, direction or Telegram delivery.
        terminal_args = (
            pair, ctx.get("mathematical_core"), ctx.get("mathematical_stability"),
            ctx.get("mathematical_confidence"), ctx.get("mathematical_resilience"),
            ctx.get("information_value"), ctx.get("mathematical_coherence"),
            ctx.get("uncertainty_budget"), ctx.get("decision_margin"),
            ctx.get("support_geometry")
        )
        for key, module, enabled_name, log_name in (
            ("component_influence", layer36_component_influence, "LAYER36_COMPONENT_INFLUENCE_ENABLED", "LAYER36_COMPONENT_INFLUENCE"),
            ("pairwise_interaction", layer37_pairwise_interaction, "LAYER37_PAIRWISE_INTERACTION_ENABLED", "LAYER37_PAIRWISE_INTERACTION"),
            ("coalition_robustness", layer38_coalition_robustness, "LAYER38_COALITION_ROBUSTNESS_ENABLED", "LAYER38_COALITION_ROBUSTNESS"),
            ("marginal_attribution", layer39_marginal_attribution, "LAYER39_MARGINAL_ATTRIBUTION_ENABLED", "LAYER39_MARGINAL_ATTRIBUTION"),
            ("nonlinear_redundancy", layer40_nonlinear_redundancy, "LAYER40_NONLINEAR_REDUNDANCY_ENABLED", "LAYER40_NONLINEAR_REDUNDANCY"),
            ("residual_information", layer41_residual_information, "LAYER41_RESIDUAL_INFORMATION_ENABLED", "LAYER41_RESIDUAL_INFORMATION"),
            ("downside_tail", layer42_downside_tail, "LAYER42_DOWNSIDE_TAIL_ENABLED", "LAYER42_DOWNSIDE_TAIL"),
            ("asymmetry", layer43_asymmetry, "LAYER43_ASYMMETRY_ENABLED", "LAYER43_ASYMMETRY"),
            ("aggregator_agreement", layer44_aggregator_agreement, "LAYER44_AGGREGATOR_AGREEMENT_ENABLED", "LAYER44_AGGREGATOR_AGREEMENT"),
        ):
            if getattr(cfg, enabled_name, True):
                try:
                    ctx[key] = module.assess(*terminal_args)
                except Exception:
                    log.exception("%s_SKIPPED pair=%%s" % log_name, pair)
        # Layer 45: final consensus consumes the Layer 44 aggregator audit.
        if getattr(cfg, "LAYER45_FINAL_CONSENSUS_ENABLED", True):
            try:
                ctx["final_mathematical_consensus"] = layer45_final_mathematical_consensus.assess(
                    *terminal_args, ctx.get("aggregator_agreement")
                )
            except Exception:
                log.exception("LAYER45_FINAL_CONSENSUS_SKIPPED pair=%s", pair)
        # Stable passive bridge for journal/replay. It deliberately cannot alter
        # the trading verdict, thresholds, direction, probability or Telegram delivery.
        ctx["mathematical_consensus_summary"] = mathematical_consensus_bridge.summarize(ctx)
        ok, reason = verdict(ctx)
        # Passive audit trail: this call cannot alter the verdict or Telegram flow.
        try:
            for candidate in texts:
                decision_journal.record_decision(candidate, market, strength,
                    "ALLOWED" if ok else "BLOCKED", reason, texts[1:] if candidate == primary else [], ctx)
        except Exception:
            log.exception("DECISION_JOURNAL_CONTEXT_SKIPPED pair=%s", pair)
        if not ok:
            for text in texts:
                dropped.append((reason, text))
            continue
        bundle = {
            "primary": stamp(primary, ctx, reason, allies),
            "source_text": primary,
            "allies": allies,
            "pair": pair,
            "side": side,
            "reason": reason,
            "ctx": ctx,
        }
        if pair in winners and winners[pair] is None:
            # Both sides of this pair already tied (Stage67): a third bundle for
            # the same pair cannot exist (one bundle per pair/side), keep safe.
            dropped.append(("opposite_tie", primary))
            for text in allies:
                dropped.append(("opposite_tie", text))
            continue
        prev = winners.get(pair)
        if prev:
            # Одна пара — одна сторона. Противника выкидываем, если он слабее контекста.
            prev_score = _opposite_priority(prev["ctx"], prev["source_text"])
            new_score = _opposite_priority(ctx, primary)
            if new_score == prev_score and getattr(cfg, "STAGE67_CONTEXT_OPPOSITE_TIE", True):
                # Stage67: an exact tie of structure, TF agreement and module
                # quality used to publish whichever side the scanners emitted
                # first. A tie is a conflict, not a direction: drop both.
                for loser in (prev, None):
                    src = loser["source_text"] if loser else primary
                    loser_allies = loser["allies"] if loser else allies
                    loser_ctx = loser["ctx"] if loser else ctx
                    try:
                        for candidate in [src] + list(loser_allies):
                            decision_journal.record_decision(candidate, market, strength, "BLOCKED", "opposite_tie",
                                                             loser_allies if candidate == src else [], loser_ctx)
                    except Exception:
                        log.exception("DECISION_JOURNAL_OPPOSITE_SKIPPED pair=%s", pair)
                    dropped.append(("opposite_tie", src))
                    for text in loser_allies:
                        dropped.append(("opposite_tie", text))
                winners[pair] = None
                continue
            if new_score <= prev_score:
                try:
                    for candidate in texts:
                        decision_journal.record_decision(candidate, market, strength, "BLOCKED", "opposite_weaker", allies, ctx)
                except Exception:
                    log.exception("DECISION_JOURNAL_OPPOSITE_SKIPPED pair=%s", pair)
                dropped.append(("opposite_weaker", primary))
                for text in allies:
                    dropped.append(("opposite_weaker", text))
                continue
            try:
                decision_journal.record_decision(prev["source_text"], market, strength, "BLOCKED", "opposite_weaker", prev["allies"], prev["ctx"])
                if getattr(cfg, "STAGE67_CONTEXT_OPPOSITE_JOURNAL", True):
                    # Stage67: the replaced side's allies were journaled only as
                    # ALLOWED; the new loser's allies always got BLOCKED.
                    for text in prev["allies"]:
                        decision_journal.record_decision(text, market, strength, "BLOCKED", "opposite_weaker", [], prev["ctx"])
            except Exception:
                log.exception("DECISION_JOURNAL_OPPOSITE_SKIPPED pair=%s", pair)
            dropped.append(("opposite_weaker", prev["source_text"]))
            for text in prev["allies"]:
                dropped.append(("opposite_weaker", text))
        winners[pair] = bundle

    keep = [bundle for bundle in winners.values() if bundle]
    for text in neutral:
        keep.append({"primary": text, "source_text": text, "allies": [], "pair": "", "side": "", "reason": "neutral"})
    return keep, dropped
