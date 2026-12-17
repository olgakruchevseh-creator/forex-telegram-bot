"""Журнал фактически отправленных торговых сигналов и сводные отчёты."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import config as cfg
import market_state
import signal_contract
from analysis import Candle, atr, closed_candles

log = logging.getLogger("fxbot.signal_journal")


def _path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "signal_journal_state.json"


def _load() -> dict:
    try:
        value = json.loads(_path().read_text())
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(value: dict) -> None:
    dest = _path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    tmp.replace(dest)


def _h1(by_tf: dict) -> list[Candle]:
    return closed_candles(by_tf.get("H1") or [], 60)


def _pair(text: str) -> str:
    if getattr(cfg, "STAGE109_JOURNAL_SHARED_PARSER", True):
        # Stage109: тот же разбор карточки, что у всех гейтов отправки.
        found = signal_contract.pair_of(text)
        if found:
            return found
    match = re.search(r"(?:Пара:\s*|(?:LONG|SHORT)\s+)([A-Z]{3}/[A-Z]{3})", text or "")
    return match.group(1) if match else ""


def _side(text: str) -> str:
    if getattr(cfg, "STAGE109_JOURNAL_SHARED_PARSER", True):
        # Stage109: «Направление пробоя» (Levels), «Направление разворота» (ATS) и
        # «⚡ РЕШЕНИЕ: LONG · пара» (Silver Bullet) журнал раньше не узнавал —
        # отправленный сигнал молча не записывался.
        found = signal_contract.side_of(text)
        if found:
            return found
    match = re.search(r"Направление(?: реакции)?:\s*(LONG|SHORT)\b", text or "")
    if not match:
        match = re.search(r"(?:^|\n)[🟢🔴]?\s*(LONG|SHORT)\s+[A-Z]{3}/[A-Z]{3}", text or "")
    return match.group(1) if match else ""


def _number(text: str, label: str) -> int | None:
    # Stage109: у Levels строка «Качество пробоя: 83/100» / «Качество реакции: …».
    match = re.search(rf"{re.escape(label)}(?:\s+(?:пробоя|реакции|разворота))?:\s*(\d+)(?:/100|%)", text or "")
    return int(match.group(1)) if match else None


def _source(text: str) -> str:
    upper = (text or "").upper()
    match = re.search(r"Источники модулей:\s*([^\n]+)", text or "", re.I)
    if match:
        return match.group(1).split("·", 1)[0].strip()
    if "ПОДТВЕРЖДЁННЫЙ НАВИГАТОР" in upper:
        return "Confirmed Navigator"
    names = (
        ("MASTER DIRECTION", "Master Direction"), ("ПАТТЕРН", "Patterns"),
        ("CHAIN ENTRY", "Chain Entries"), ("СТРУКТУРНЫЙ РЕТЕСТ", "Retest"),
        ("ORDER BLOCK", "Order Block"), ("СНЯТИЕ ЛИКВИДНОСТИ", "Liquidity Sweep"),
        ("ДИСБАЛАНС", "Disbalance"), ("ИМБАЛАНС", "Imbalance/FVG"),
        ("ФИБОНАЧЧИ", "Fibonacci"), ("НАКОПЛЕНИ", "Accumulation/Distribution"),
        ("РАСПРЕДЕЛЕНИ", "Accumulation/Distribution"), ("ДНЕВН", "Daily High/Low"),
        ("ПРОБОЙ УРОВНЯ", "Levels"), ("ОТБОЙ ОТ", "Levels"),
        ("ЛОЖНЫЙ ПРОБОЙ", "Levels"), ("УДЕРЖАНИЕ", "Levels"),
        ("ZIGZAG", "ZigZag"),
    )
    return next((name for marker, name in names if marker in upper), "Другой модуль")


def source_label(text: str, source_text: str | None = None) -> str:
    """Module name exactly as record_sent() stores it (Stage37: one name for
    the journal and for the module-weight log)."""
    name = _source(text)
    if source_text:
        try:
            import signal_context
            if (signal_context.pair_of(source_text) == _pair(text)
                    and signal_context.side_of(source_text) == _side(text)):
                detected = signal_context.source_name(source_text)
                if detected != "Модуль":
                    name = detected
        except Exception:
            log.exception("SIGNAL_JOURNAL_SOURCE_LABEL_FAILED")
    return name


def _parse_dt(raw: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _local_date(raw: str) -> str:
    dt = _parse_dt(raw)
    if not dt:
        return ""
    return dt.astimezone(ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))).date().isoformat()


_CARD_STOP_LINE = re.compile(
    # A price always has a decimal part; «закрытие H1 выше 1.10400» must not read «1» from «H1».
    r"^[^\w\n]*(?:Уровень отмены|Отмена)[^:\n]*:[^\n]*?(?<![\w.,])(\d+[.,]\d+)", re.M | re.I)


def _card_levels(side: str, entry: float, source_text: str | None, route_text: str | None,
                 allies: list[str] | None, nav_sources: list[str] | None = None) -> dict:
    """Stage35: frozen TR1 / invalidation exactly as the delivered trade uses them.

    Stop = the boundary Navigator lifecycle uses for this card (closest source
    zone edge / key level), then the route's «Уровень отмены», then the source's
    own «Отмена:» line. TR1 = first route target, then the source TR1.
    Wrong-side levels are never evaluated: status INVALID_TARGETS.
    """
    out = {"card_stop": None, "card_tp1": None, "card_levels_status": "NO_LEVELS",
           "card_status": "NOT_EVALUATED", "card_resolved_dt": "", "card_r": None,
           "card_rr": None, "card_bars": 0}
    stop = tp1 = 0.0
    try:
        import signal_navigator
        # Stage37: the very source list Navigator.register_card() used for this
        # route, so the journal stop equals the lifecycle stop.
        sources = ([x for x in nav_sources if x] if nav_sources
                   else [x for x in [source_text, *(allies or [])] if x])
        stop = float(signal_navigator._source_invalidation(sources, side) or 0.0)
        if route_text:
            scenario = signal_navigator._scenario_from_card(route_text)
            tp1 = float(scenario.get("target") or 0.0)
            stop = stop or float(scenario.get("invalidation") or 0.0)
    except Exception:
        log.exception("SIGNAL_JOURNAL_CARD_LEVELS_FAILED")
    if not stop:
        for text in (route_text, source_text):
            match = _CARD_STOP_LINE.search(text or "")
            if match:
                stop = float(match.group(1).replace(",", "."))
                break
    if not tp1 and source_text:
        try:
            import decision_journal
            tp1 = float(decision_journal._targets(source_text).get("TR1") or 0.0)
        except Exception:
            log.exception("SIGNAL_JOURNAL_CARD_TR1_FAILED")
    out["card_stop"] = stop or None
    out["card_tp1"] = tp1 or None
    if not stop or not tp1 or entry <= 0:
        return out
    wanted = 1 if side == "LONG" else -1
    risk, reward = (entry - stop) * wanted, (tp1 - entry) * wanted
    if risk <= 0 or reward <= 0:
        out["card_levels_status"] = "INVALID_TARGETS"
        return out
    out.update(card_levels_status="OK", card_status="OPEN", card_rr=round(reward / risk, 3))
    return out


def _update_card_outcome(record: dict, bars: list[Candle]) -> None:
    """TR1 / stop of the real card, longer horizon than the 8H standard test.

    TR1 counts on a wick touch. The stop follows the card wording: an H1 CLOSE
    beyond the invalidation (STAGE35_CARD_STOP_BASIS="close") or a wick
    ("wick"). With the close basis a TR1 wick touch inside the stop-closing
    H1 happened BEFORE that close, so it is TP (Stage37 fix; Navigator also
    reports the target first). Only with the wick basis TR1 and stop inside
    one H1 are truly AMBIGUOUS, scored as a loss (stop assumed first).
    No hit within the horizon = TIMEOUT with the realised R at the last close.
    """
    if record.get("card_status") != "OPEN" or record.get("card_levels_status") != "OK":
        return
    limit = int(getattr(cfg, "STAGE35_CARD_OUTCOME_MAX_H1", 24))
    future = _future_bars(record, bars, limit)
    if not future:
        return
    wanted = 1 if record["side"] == "LONG" else -1
    entry, stop, tp1 = float(record["entry"]), float(record["card_stop"]), float(record["card_tp1"])
    risk = (entry - stop) * wanted
    by_close = str(getattr(cfg, "STAGE35_CARD_STOP_BASIS", "close")).lower() != "wick"
    record["card_bars"] = len(future)
    for bar in future:
        tp_hit = bar.high >= tp1 if wanted > 0 else bar.low <= tp1
        probe = bar.close if by_close else (bar.low if wanted > 0 else bar.high)
        stop_hit = probe <= stop if wanted > 0 else probe >= stop
        if tp_hit and stop_hit and not (by_close and getattr(cfg, "STAGE37_CARD_CLOSE_TP_FIRST", True)):
            record.update(card_status="AMBIGUOUS", card_resolved_dt=bar.dt, card_r=-1.0)
            return
        if tp_hit:
            record.update(card_status="TP", card_resolved_dt=bar.dt, card_r=record.get("card_rr"))
            return
        if stop_hit:
            r = (bar.close - entry) * wanted / risk if by_close else -1.0
            record.update(card_status="SL", card_resolved_dt=bar.dt, card_r=round(min(-1.0, r), 3))
            return
    if len(future) >= limit:
        last = future[-1]
        record.update(card_status="TIMEOUT", card_resolved_dt=last.dt,
                      card_r=round((last.close - entry) * wanted / risk, 3))


def record_sent(text: str, market: dict, closed_h1_dt: str, *, source_text: str | None = None,
                route_text: str | None = None, allies: list[str] | None = None,
                nav_sources: list[str] | None = None) -> bool:
    """Записывает только уже успешно отправленное пользователю сообщение."""
    # Это информационное сообщение об удалении старого уровня, а не новая сделка.
    upper = (text or "").upper()
    if "УРОВЕНЬ НЕДЕЙСТВИТЕЛЕН" in upper or (
        "НАВИГАТОР" in upper and "ПОДТВЕРЖДЁННЫЙ НАВИГАТОР" not in upper
    ) or "ПРОГРЕСС ДВИЖЕНИЯ" in upper:
        return False
    symbol, side = _pair(text), _side(text)
    bars = _h1(market.get(symbol) or {}) if symbol else []
    if not symbol or not side or not bars:
        log.warning("SIGNAL_JOURNAL_NOT_RECORDED pair=%s side=%s h1=%s title=%s", symbol or "-", side or "-",
                    len(bars), next((x for x in (text or "").splitlines() if x.strip(" ━")), "")[:60])
        return False
    current = bars[-1]
    entry_dt = closed_h1_dt or current.dt
    av = atr(bars, int(getattr(cfg, "ATR_PERIOD", 14)))
    if av <= 0:
        return False
    # The formatted delivery card contains summaries of allied modules. Deriving
    # the origin from its prose can mislabel an Imbalance/FVG trade as ZigZag.
    source_name = _source(text)
    scenario_id = ""
    if source_text:
        try:
            import signal_context
            if signal_context.pair_of(source_text) == symbol and signal_context.side_of(source_text) == side:
                detected = signal_context.source_name(source_text)
                if detected != "Модуль":
                    source_name = detected
                source_card = source_text
                fingerprint = signal_context.event_fingerprint(source_card)
                scenario_basis = "|".join([symbol, side, detected, str(current.dt), fingerprint])
                scenario_id = hashlib.sha256(scenario_basis.encode()).hexdigest()[:24]
        except Exception:
            log.exception("SIGNAL_JOURNAL_ORIGIN_SNAPSHOT_FAILED pair=%s", symbol)
    digest = hashlib.sha256(f"{symbol}|{side}|{entry_dt}|{source_name}|{text}".encode()).hexdigest()[:20]
    state = _load()
    records = state.setdefault("records", {})
    if digest in records:
        return False
    wanted = 1 if side == "LONG" else -1
    target_atr = float(getattr(cfg, "JOURNAL_TARGET_ATR", 1.0))
    invalid_atr = float(getattr(cfg, "JOURNAL_INVALIDATION_ATR", 0.75))
    records[digest] = {
        "id": digest, "symbol": symbol, "side": side, "source": source_name,
        "scenario_id": scenario_id,
        "entry_dt": entry_dt, "local_date": _local_date(entry_dt),
        "entry": current.close, "entry_basis": "closed_h1_close", "atr": av,
        "target": current.close + wanted * av * target_atr,
        "invalidation": current.close - wanted * av * invalid_atr,
        "quality": _number(text, "Качество"), "confidence": _number(text, "Оценка сценария") if "Оценка сценария:" in text else _number(text, "Вероятность"),
        "status": "OPEN", "resolved_dt": "", "horizons": {},
        "mfe_atr": 0.0, "mae_atr": 0.0,
        "mfe_bar": 0, "mae_bar": 0, "mfe_before_mae": None,
        "excursion_efficiency": 0.0, "realized_8h_atr": None,
        "market_regime": "", "liquidity_target": "", "exhaustion_score": 0.0,
    }
    if getattr(cfg, "STAGE35_CARD_OUTCOME_ENABLED", True):
        records[digest].update(_card_levels(side, float(current.close), source_text or text,
                                            route_text, allies, nav_sources))
    # Snapshot only: this journal runs after successful Telegram delivery and can
    # never delay, veto or create a signal.  Context is stored for later quality
    # statistics, not counted as another confirmation.
    try:
        ctx = market_state.build(symbol, market.get(symbol) or {}, wanted)
        records[digest]["market_regime"] = str(getattr(getattr(ctx, "regime", None), "name", "") or "")
        records[digest]["liquidity_target"] = str(getattr(getattr(ctx, "liquidity", None), "target_side", "") or "")
        records[digest]["exhaustion_score"] = float(getattr(getattr(ctx, "exhaustion", None), "score", 0.0) or 0.0)
    except Exception:
        log.exception("MARKET_STATE_JOURNAL_SNAPSHOT_SKIPPED symbol=%s", symbol)
    _save(state)
    return True


def record_module(source: str, event: dict, market: dict) -> bool:
    """Stage107: отправленный вход модуля со своей доставкой (H4 Open, блок
    отказа, 4 модели ICT). Стандартный тест ±ATR — от закрытия последней H1, как
    у остальных модулей; итог карточки (card_*) приходит из журнала модуля."""
    symbol, side = event["symbol"], event["side"]
    trigger = _parse_dt(event.get("trigger_close_utc"))
    bars = [b for b in _h1(market.get(symbol) or {})
            if trigger and (d := _parse_dt(b.dt)) and d + timedelta(hours=1) <= trigger]
    av = atr(bars, int(getattr(cfg, "ATR_PERIOD", 14))) if bars else 0.0
    if not bars or av <= 0:
        return False
    current, key = bars[-1], f"{source}|{event['key']}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:20]
    state = _load()
    records = state.setdefault("records", {})
    if digest in records:
        return False
    wanted = 1 if side == "LONG" else -1
    entry, stop, tp1 = float(event["entry"]), float(event["stop"]), float(event["tp1"])
    risk = (entry - stop) * wanted
    records[digest] = {
        "id": digest, "symbol": symbol, "side": side, "source": source, "scenario_id": "",
        "module_key": key, "module_entry_utc": event["trigger_close_utc"],
        "entry_dt": current.dt, "local_date": _local_date(event["trigger_close_utc"]),
        "entry": current.close, "entry_basis": "closed_h1_close", "atr": av,
        "target": current.close + wanted * av * float(getattr(cfg, "JOURNAL_TARGET_ATR", 1.0)),
        "invalidation": current.close - wanted * av * float(getattr(cfg, "JOURNAL_INVALIDATION_ATR", 0.75)),
        "quality": None, "confidence": None, "status": "OPEN", "resolved_dt": "", "horizons": {},
        "mfe_atr": 0.0, "mae_atr": 0.0, "mfe_bar": 0, "mae_bar": 0, "mfe_before_mae": None,
        "excursion_efficiency": 0.0, "realized_8h_atr": None,
        "market_regime": "", "liquidity_target": "", "exhaustion_score": 0.0,
        "card_entry": entry, "card_stop": stop, "card_tp1": tp1, "card_levels_status": "MODULE",
        "card_status": "OPEN", "card_resolved_dt": "", "card_r": None,
        "card_rr": round((tp1 - entry) * wanted / risk, 3) if risk > 0 else None, "card_bars": 0,
    }
    _save(state)
    return True


def resolve_modules(results: dict) -> int:
    """results: module_key → (TP / SL / TIMEOUT, R). Возвращает число новых итогов."""
    state = _load()
    n = 0
    for r in (state.get("records") or {}).values():
        key = r.get("module_key")
        if key and r.get("card_status") == "OPEN" and key in results:
            r["card_status"], r["card_r"] = results[key]
            n += 1
    if n:
        _save(state)
    return n


def _future_bars(record: dict, bars: list[Candle], limit: int = 8) -> list[Candle]:
    """Use only a contiguous prefix of full H1 after the frozen entry H1.

    If trading hours are missing, we cannot know if targets or invalidation
    were hit during the gap. Never jump forward and call later bars the next
    H1. Stage 17: hours entirely inside the weekend closure (Fri 22:00 - Sun
    21:00 UTC) are skipped, so a Friday-evening record matures on Sunday
    evening / Monday bars instead of staying OPEN until it leaves the window.
    Vendor weekend bars are never used as outcome bars.
    """
    entry = _parse_dt(record.get("entry_dt"))
    if entry is None or entry.minute or entry.second or entry.microsecond:
        return []
    index = {}
    for bar in bars:
        opened = _parse_dt(bar.dt)
        if opened is not None and opened > entry:
            index[opened] = bar
    import market_hours
    skip_weekend = bool(getattr(cfg, "LIVE_DROP_WEEKEND_BARS", True))
    result = []
    hour = entry
    limit = max(1, int(limit))
    for _ in range(limit + market_hours.MAX_CLOSURE_HOURS + 1):
        hour += timedelta(hours=1)
        if skip_weekend and not market_hours.is_trading_h1(hour.isoformat()):
            continue
        bar = index.get(hour)
        if bar is None:
            break
        result.append(bar)
        if len(result) == limit:
            break
    return result


def _update_record(record: dict, bars: list[Candle]) -> None:
    if getattr(cfg, "STAGE35_CARD_OUTCOME_ENABLED", True):
        try:
            _update_card_outcome(record, bars)
        except Exception:
            log.exception("SIGNAL_JOURNAL_CARD_OUTCOME_FAILED id=%s", record.get("id"))
    future_all = _future_bars(record, bars)
    if not future_all:
        return
    # The standardized journal has an 8H evaluation horizon. Excursions must
    # never keep growing for days after the scenario was already resolved.
    future8 = future_all[:8]
    wanted = 1 if record["side"] == "LONG" else -1
    entry, av = float(record["entry"]), float(record["atr"])

    if record.get("status") == "OPEN":
        for bar in future8:
            target_hit = bar.high >= record["target"] if wanted > 0 else bar.low <= record["target"]
            invalid_hit = bar.low <= record["invalidation"] if wanted > 0 else bar.high >= record["invalidation"]
            if target_hit and invalid_hit:
                record["status"], record["resolved_dt"] = "AMBIGUOUS", bar.dt
                break
            if target_hit:
                record["status"], record["resolved_dt"] = "TARGET", bar.dt
                break
            if invalid_hit:
                record["status"], record["resolved_dt"] = "INVALIDATED", bar.dt
                break
        if record.get("status") == "OPEN" and len(future8) >= 8:
            record["status"] = "CLOSED_8H"
            record["resolved_dt"] = future8[7].dt

    # MFE/MAE describe the live scenario only: to the first resolution bar, or
    # to 8H when no target/invalidation happened. Recompute (do not max with an
    # old value) so previously inflated persistent records self-heal.
    excursion = future8
    resolved_dt = str(record.get("resolved_dt") or "")
    if resolved_dt and record.get("status") in ("TARGET", "INVALIDATED", "AMBIGUOUS"):
        clipped=[bar for bar in future8 if str(bar.dt) <= resolved_dt]
        excursion=clipped  # empty means history no longer reaches the resolution bar; preserve stored excursion
    if excursion:
        favorable_values = [((bar.high-entry) if wanted > 0 else (entry-bar.low)) for bar in excursion]
        adverse_values = [((entry-bar.low) if wanted > 0 else (bar.high-entry)) for bar in excursion]
        favorable = max(favorable_values); adverse = max(adverse_values)
        mfe_i = favorable_values.index(favorable) + 1; mae_i = adverse_values.index(adverse) + 1
        record["mfe_atr"] = round(max(0.0, favorable / av), 3)
        record["mae_atr"] = round(max(0.0, adverse / av), 3)
        record["mfe_bar"] = mfe_i; record["mae_bar"] = mae_i
        # H1 OHLC gives no intrabar order. Max favorable and max adverse
        # may occur in the same candle: the sequence is then unknowable.
        record["mfe_before_mae"] = (mfe_i < mae_i if mfe_i != mae_i else None)
        denom = max(float(record["mfe_atr"]) + float(record["mae_atr"]), 1e-9)
        record["excursion_efficiency"] = round(float(record["mfe_atr"]) / denom, 3)

    # Horizon closes are research descriptors of the first 8H after entry and
    # are intentionally independent from the earlier target/invalidation exit.
    for hours in (1, 4, 8):
        key = str(hours)
        if len(future8) >= hours:
            move = (future8[hours - 1].close - entry) * wanted / av
            record.setdefault("horizons", {})[key] = round(move, 3)
            if hours == 8:
                record["realized_8h_atr"] = round(move, 3)


def update_market(market: dict) -> None:
    state = _load()
    changed = False
    for record in (state.get("records") or {}).values():
        bars = _h1(market.get(record.get("symbol")) or {})
        before = json.dumps(record, sort_keys=True)
        if bars:
            _update_record(record, bars)
        changed = changed or before != json.dumps(record, sort_keys=True)
    if changed:
        _save(state)


def _summary(records: list[dict], title: str) -> str:
    targets = sum(r.get("status") == "TARGET" for r in records)
    invalid = sum(r.get("status") == "INVALIDATED" for r in records)
    ambiguous = sum(r.get("status") == "AMBIGUOUS" for r in records)
    active = sum(r.get("status") == "OPEN" for r in records)
    timed = sum(r.get("status") == "CLOSED_8H" for r in records)
    resolved = targets + invalid
    success = round(targets / resolved * 100) if resolved else 0
    mature_exc=[r for r in records if r.get("status") in ("TARGET","INVALIDATED","CLOSED_8H")]
    avg_mfe = sum(float(r.get("mfe_atr") or 0) for r in mature_exc) / len(mature_exc) if mature_exc else 0
    avg_mae = sum(float(r.get("mae_atr") or 0) for r in mature_exc) / len(mature_exc) if mature_exc else 0
    avg_eff = sum(float(r.get("excursion_efficiency") or 0) for r in mature_exc) / len(mature_exc) if mature_exc else 0
    favorable_first = sum(r.get("mfe_before_mae") is True for r in mature_exc)
    timed_exc = sum(r.get("mfe_before_mae") is not None for r in mature_exc)
    order_unknown = sum(r.get("mfe_before_mae") is None for r in mature_exc)
    target_atr=float(getattr(cfg,"JOURNAL_TARGET_ATR",1.0)); invalid_atr=float(getattr(cfg,"JOURNAL_INVALIDATION_ATR",.75))
    sources: dict[str, list[int]] = {}
    pairs: dict[str, list[int]] = {}
    for r in records:
        score = 1 if r.get("status") == "TARGET" else (-1 if r.get("status") == "INVALIDATED" else 0)
        if score:
            sources.setdefault(r.get("source", "Другой модуль"), []).append(score)
            pairs.setdefault(r.get("symbol", "—"), []).append(score)
    # This is the leader by NET number of standardized outcomes, NOT the
    # highest statistical win rate: disclose its sample size and components.
    def _leader(groups):
        if not groups:
            return "нет завершённых результатов"
        name = max(groups, key=lambda key: (sum(groups[key]), len(groups[key])))
        values = groups[name]
        return (f"{name} · n={len(values)} · целей={values.count(1)} · "
                f"отмен={values.count(-1)} · баланс={sum(values):+d}")
    best_source = _leader(sources)
    best_pair = _leader(pairs)
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━", title, "━━━━━━━━━━━━━━━━━━", "",
        f"Записано сигналов: {len(records)}", f"Стандартная цель журнала (+{target_atr:.2f} ATR) достигнута: {targets}",
        f"Стандартная отмена журнала (−{invalid_atr:.2f} ATR): {invalid}", f"Остались в работе: {active}",
        f"Завершены по 8 часам: {timed}", f"Неоднозначные H1: {ambiguous}",
        f"Результативность стандартного теста TARGET/INVALIDATED: {success}%" if resolved else "Результативность стандартного теста: пока нет данных",
        (f"Среднее движение в плюс по зрелым сценариям: {avg_mfe:.2f} ATR" if mature_exc else "Среднее движение в плюс: пока нет зрелых данных"),
        (f"Среднее движение против по зрелым сценариям: {avg_mae:.2f} ATR" if mature_exc else "Среднее движение против: пока нет зрелых данных"),
        (f"Эффективность экскурсии MFE/(MFE+MAE), зрелые: {avg_eff*100:.0f}%" if mature_exc else "Эффективность экскурсии: пока нет зрелых данных"),
        (f"Пик MFE раньше пика MAE (разные H1): {round(favorable_first/timed_exc*100)}% · сравнимых {timed_exc}"
         if timed_exc else "Порядок пиков MFE/MAE по H1: нет однозначных случаев"),
        f"Порядок пиков внутри одной H1 не определён: {order_unknown}",
        f"Лидер пар по балансу целей и отмен: {best_pair}",
        f"Лидер модулей по балансу целей и отмен: {best_source}", "",
        "Примечание: TARGET/INVALIDATED — стандартизированный журнальный тест, а не frozen TR1/invalidation торговой карточки. CLOSED_8H не входит в win-rate, но входит в зрелую MFE/MAE-статистику; открытые и неоднозначные исключены. Порядок максимумов по H1 НЕ является первым движением цены после входа.",
    ])


def _previous_trading_day(day):
    """Предыдущий будний день: в понедельник возвращает пятницу."""
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def pending_reports(now_utc: datetime | None = None) -> list[tuple[str, str]]:
    state = _load()
    now = (now_utc or datetime.now(timezone.utc)).astimezone(
        ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))
    )
    records = list((state.get("records") or {}).values())
    reports = []
    # Утром оцениваем предыдущий торговый день: поздним сигналам уже доступны
    # закрытые H1 для восьмичасового итога. Это окончательный, а не промежуточный отчёт.
    daily_h, daily_m = getattr(cfg, "JOURNAL_DAILY_REPORT_HM", (9, 10))
    day_key = now.date().isoformat()
    report_day = _previous_trading_day(now.date()).isoformat()
    if (now.weekday() < 5 and (now.hour, now.minute) >= (daily_h, daily_m)
            and state.get("last_daily_final_report") != report_day):
        selected = [r for r in records if r.get("local_date") == report_day]
        reports.append((
            f"daily_final:{report_day}",
            _summary(selected, f"📒 ОКОНЧАТЕЛЬНЫЙ ДНЕВНОЙ ЖУРНАЛ — {report_day}"),
        ))
    week_h, week_m = getattr(cfg, "JOURNAL_WEEKLY_REPORT_HM", (22, 30))
    iso = now.isocalendar()
    week_key = f"{iso.year}-W{iso.week:02d}"
    weekly_due = (now.weekday() == 4 and (now.hour, now.minute) >= (week_h, week_m)
                  and state.get("last_weekly_report") != week_key)
    if getattr(cfg, "STAGE83_WEEKLY_JOURNAL_MONDAY", True):
        # Stage83 (C82-7): Friday 22:30 missed signals 22:30–23:00 (market
        # still open) and Friday-afternoon signals had no 8-hour result yet.
        # The weekly journal now closes the PREVIOUS week on Monday morning,
        # like the daily final report; Tue–Fri catch up if Monday was missed.
        mon_h, mon_m = getattr(cfg, "JOURNAL_WEEKLY_MONDAY_HM", (9, 15))
        prev = (now.date() - timedelta(days=7)).isocalendar()
        week_key = f"{prev.year}-W{prev.week:02d}"
        monday_d = now.date().fromisocalendar(prev.year, prev.week, 1)
        monday = monday_d.isoformat()
        day_key = (monday_d + timedelta(days=4)).isoformat()
        weekly_due = (now.weekday() < 5
                      and (now.weekday() > 0 or (now.hour, now.minute) >= (mon_h, mon_m))
                      and state.get("last_weekly_report") != week_key)
    if weekly_due:
        if not getattr(cfg, "STAGE83_WEEKLY_JOURNAL_MONDAY", True):
            monday = now.date().fromisocalendar(iso.year, iso.week, 1).isoformat()
        selected = [r for r in records if monday <= r.get("local_date", "") <= day_key]
        weekly_text = _summary(selected, f"📚 НЕДЕЛЬНЫЙ ЖУРНАЛ — {week_key}")
        if getattr(cfg, "STAGE35_MODULE_WEIGHTS_IN_WEEKLY", True):
            try:
                import module_weights
                weekly_text += "\n\n" + module_weights.format_report(records)
            except Exception:
                log.exception("MODULE_WEIGHTS_WEEKLY_FAILED")
        reports.append((f"weekly:{week_key}", weekly_text))
    return reports


def mark_report_sent(report_id: str) -> None:
    state = _load()
    kind, key = report_id.split(":", 1)
    if kind in ("daily", "daily_final"):
        state["last_daily_final_report"] = key
    else:
        state["last_weekly_report"] = key
    _save(state)
