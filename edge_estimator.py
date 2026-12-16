"""Оценщик короткого преимущества для личного FX-бота.

Не прогноз индекса и не ордер. На закрытой H1 оценивает
E[r_{t+1} | x_t] = a + b x_t, где x_t — предыдущий часовой лог-доход,
нормированный на свою волатильность. Коэффициенты считаются на окне,
которое не включает последние embargo-бары. Карточка уходит только если
ожидаемый сдвиг больше издержек и бумажный журнал модуля не заглушен.
"""
from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timedelta, timezone

import config as cfg
from analysis import Candle, atr, closed_candles

log = logging.getLogger("fxbot.edge")

TF_MINUTES = {"H1": 60}
MODULE = "EDGE"


@dataclass
class EdgeView:
    symbol: str
    side: str
    expected: float
    cost: float
    edge: float
    atr: float
    size: float
    n: int
    b: float
    holdout_mean: float
    paper_equity: float
    paper_dd: float
    dt: str
    price: float
    target: float


def _state_path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "edge_estimator_state.json"


def _load() -> dict:
    try:
        data = json.loads(_state_path().read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _save(data: dict) -> None:
    dest = _state_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(dest)


def _pip(symbol: str) -> float:
    return 0.01 if "JPY" in symbol else 0.0001


def _fmt(symbol: str, value: float) -> str:
    return f"{value:.3f}" if "JPY" in symbol else f"{value:.5f}"


def _pct(value: float) -> str:
    return f"{value * 100:+.3f}%"


def log_returns(closes: list[float]) -> list[float]:
    out = []
    for i in range(1, len(closes)):
        prev = closes[i - 1]
        if prev <= 0 or closes[i] <= 0:
            out.append(0.0)
        else:
            out.append(math.log(closes[i] / prev))
    return out


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _std(xs: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def _historical_scale(returns: list[float], t: int) -> float:
    """Causal volatility: data strictly BEFORE sample t, never end-of-fit values."""
    return _std(returns[max(0, t - 24):t])


def _hour_dt(raw: str) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(raw).strip().replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _is_next_h1(old: str, new: str) -> bool:
    a, b = _hour_dt(old), _hour_dt(new)
    return bool(a and b and b - a == timedelta(hours=1))


def _following_closed_bar(bars: list[Candle], old_dt: str) -> Candle | None:
    """Find the actual adjacent closed H1 even when scheduler missed multiple jobs."""
    old = _hour_dt(old_dt)
    if old is None:
        return None
    expected = old + timedelta(hours=1)
    for bar in bars:
        stamp = _hour_dt(bar.dt)
        if stamp == expected:
            return bar
    return None


def fit_edge(returns: list[float], embargo: int, train: int) -> tuple[float, float, float] | None:
    """Оценивает a, b и средний доход holdout для r_{t+1} ~ a + b x_t.

    x_t = r_t / sigma, sigma считается только по прошлому окну.
    Holdout — хвост перед embargo, в подгонку не входит.
    """
    if embargo < 1 or train < 30:
        return None
    need = train + embargo + 5
    if len(returns) < need:
        return None
    end = len(returns) - embargo
    start = max(1, end - train)
    xs: list[float] = []
    ys: list[float] = []
    for t in range(start, end - 1):
        scale = _historical_scale(returns, t)
        if scale <= 1e-12 or not math.isfinite(scale):
            continue  # no informative volatility at this historical instant
        xs.append(returns[t] / scale)
        ys.append(returns[t + 1])
    if len(xs) < 30:
        return None
    hold = max(8, len(xs) // 5)
    x_train, y_train = xs[:-hold], ys[:-hold]
    x_hold, y_hold = xs[-hold:], ys[-hold:]
    mx, my = _mean(x_train), _mean(y_train)
    var = sum((x - mx) ** 2 for x in x_train)
    if var <= 1e-18:
        return None
    b = sum((x - mx) * (y - my) for x, y in zip(x_train, y_train)) / var
    a = my - b * mx
    # Для фильтра используем знаковый средний pnl holdout: sign(прогноз) * факт.
    signed = []
    for x, y in zip(x_hold, y_hold):
        pred = a + b * x
        signed.append((1.0 if pred >= 0 else -1.0) * y)
    return a, b, _mean(signed)


def predict(returns: list[float], a: float, b: float) -> float:
    if getattr(cfg, "STAGE77_EDGE_CAUSAL_PREDICT_SCALE", True) and len(returns) >= 3:
        # Stage77: the same normalisation as in fit_edge - x_t = r_t divided
        # by the volatility of the 24 returns BEFORE t. The old scale included
        # r_t itself, so a large last return shrank its own x (median -8%
        # on moves over 2 sigma) and the forecast came from a different x.
        scale = _historical_scale(returns, len(returns) - 1) or _std(returns) or 1e-8
    else:
        scale = _std(returns[-24:]) or _std(returns) or 1e-8
    return a + b * (returns[-1] / scale)


def cost_return(symbol: str, price: float) -> float:
    spread = float(getattr(cfg, "EDGE_SPREAD_PIPS", 1.2))
    fee = float(getattr(cfg, "EDGE_FEE_RETURN", 0.0))
    if price <= 0:
        return 1.0
    return spread * _pip(symbol) / price + fee


def size_units(price: float, atr_value: float) -> float:
    risk = float(getattr(cfg, "EDGE_RISK_FRACTION", 0.005))
    unit_risk = (atr_value / price) if price > 0 else 1.0
    if unit_risk <= 1e-8:
        return 0.0
    raw = risk / (1.5 * unit_risk)
    return max(0.05, min(1.0, raw))


def paper_snapshot(state: dict) -> tuple[float, float, bool]:
    book = state.get("book") if isinstance(state.get("book"), dict) else {}
    equity = float(book.get("equity", 1.0))
    peak = float(book.get("peak", 1.0))
    dd = 0.0 if peak <= 0 else (peak - equity) / peak
    limit = float(getattr(cfg, "EDGE_MAX_DRAWDOWN", 0.08))
    muted = bool(book.get("muted")) or dd >= limit
    return equity, dd, muted


def _settle(state: dict, symbol: str, last_close: float, last_dt: str,
            bars: list[Candle] | None = None) -> None:
    book = state.setdefault("book", {"equity": 1.0, "peak": 1.0, "open": {}, "muted": False})
    open_trades = book.setdefault("open", {})
    trade = open_trades.get(symbol)
    if not trade or trade.get("dt") == last_dt:
        return
    # One-hour evaluation must not silently become a 3-hour evaluation.
    if bars is not None:
        actual = _following_closed_bar(bars, str(trade.get("dt", "")))
        if actual is not None:
            last_close, last_dt = float(actual.close), str(actual.dt)
    if not _is_next_h1(str(trade.get("dt", "")), last_dt):
        book["unresolved_h1_gaps"] = int(book.get("unresolved_h1_gaps", 0)) + 1
        open_trades.pop(symbol, None)
        return
    entry = float(trade["price"])
    if entry <= 0 or last_close <= 0:
        open_trades.pop(symbol, None)
        return
    side = 1.0 if trade.get("side") == "ЛОНГ" else -1.0
    pnl = side * (last_close - entry) / entry - float(trade.get("cost", 0.0))
    equity = float(book.get("equity", 1.0)) * (1.0 + pnl * float(trade.get("size", 0.25)))
    book["equity"] = equity
    book["peak"] = max(float(book.get("peak", 1.0)), equity)
    recent = book.setdefault("recent", [])
    recent.append(pnl)
    book["recent"] = recent[-30:]
    open_trades.pop(symbol, None)
    limit = float(getattr(cfg, "EDGE_MAX_DRAWDOWN", 0.08))
    dd = 0.0 if book["peak"] <= 0 else (book["peak"] - equity) / book["peak"]
    dead = len(book["recent"]) >= 12 and _mean(book["recent"]) <= 0
    book["muted"] = dd >= limit or dead


def _settle_shadow(state: dict, symbol: str, bars: list[Candle]) -> None:
    """Stage107: пока модуль заглушен, прогнозы считаются «в тени», без карточек.

    Раньше новых бумажных сделок не открывалось, история не менялась и выхода из
    тишины не было никогда. Теперь связь, которая снова работает
    (EDGE_RECOVERY_MIN_N сделок со средним итогом > 0), снимает заглушку."""
    book = state.get("book") or {}
    trades = book.get("shadow_open") or {}
    trade = trades.get(symbol)
    if not trade or trade.get("dt") == bars[-1].dt:
        return
    trades.pop(symbol)
    bar = _following_closed_bar(bars, str(trade.get("dt", "")))
    entry = float(trade.get("price") or 0)
    if bar is None or entry <= 0:
        return
    side = 1.0 if trade.get("side") == "ЛОНГ" else -1.0
    recent = (book.get("shadow_recent") or []) + [side * (bar.close - entry) / entry - float(trade.get("cost", 0.0))]
    book["shadow_recent"] = recent = recent[-30:]
    if len(recent) >= int(getattr(cfg, "EDGE_RECOVERY_MIN_N", 20)) and _mean(recent) > 0:
        book.update(muted=False, recent=list(recent), peak=float(book.get("equity", 1.0)),
                    shadow_open={}, shadow_recent=[])
        log.info("EDGE_UNMUTED shadow_n=%d mean=%.6f", len(recent), _mean(recent))


def _observe_calibration(state: dict, symbol: str, bars: list[Candle]) -> None:
    """OBSERVE_ONLY walk-forward journal for candidate windows/embargos.

    It never gates or changes the live EDGE message. Each candidate forecast is
    settled on the next closed H1 bar and stored per symbol/configuration.
    """
    if not bool(getattr(cfg, "EDGE_CALIBRATION_OBSERVE_ONLY", True)) or len(bars) < 40:
        return
    root = state.setdefault("calibration_observe", {})
    pair = root.setdefault(symbol, {"candidates": {}})
    candidates = pair.setdefault("candidates", {})
    last = bars[-1]
    price = float(last.close)
    dt = last.dt
    returns = log_returns([c.close for c in bars])
    windows = tuple(int(x) for x in getattr(cfg, "EDGE_CALIBRATION_WINDOWS", (120, 240, 480)))
    embargos = tuple(int(x) for x in getattr(cfg, "EDGE_CALIBRATION_EMBARGOS", (1, 3, 6)))
    keep = max(20, int(getattr(cfg, "EDGE_CALIBRATION_RECENT", 100)))

    for train in windows:
        for embargo in embargos:
            key = f"w{train}_e{embargo}"
            slot = candidates.setdefault(key, {"recent": [], "open": None})
            old = slot.get("open")
            if isinstance(old, dict) and old.get("dt") != dt:
                following = _following_closed_bar(bars, str(old.get("dt", "")))
                entry = float(old.get("price", 0.0))
                if following is None:
                    slot["n_unresolved_h1_gaps"] = int(slot.get("n_unresolved_h1_gaps", 0)) + 1
                elif entry > 0 and float(following.close) > 0:
                    actual = math.log(float(following.close) / entry)
                    pred = float(old.get("expected", 0.0))
                    cost = float(old.get("cost", 0.0))
                    side = 1.0 if pred >= 0 else -1.0
                    net = side * actual - cost
                    rec = slot.setdefault("recent", [])
                    rec.append({
                        "forecast_dt": old.get("dt"), "settled_dt": following.dt,
                        "expected": pred, "actual": actual, "cost": cost,
                        "net": net, "hit": bool(side * actual > 0),
                    })
                    slot["recent"] = rec[-keep:]
                    slot["n_settled"] = int(slot.get("n_settled", 0)) + 1
                    slot["hits"] = int(slot.get("hits", 0)) + int(side * actual > 0)
                    slot["net_sum"] = float(slot.get("net_sum", 0.0)) + net
            # Do not overwrite an already-created forecast for this same H1 close.
            if isinstance(slot.get("open"), dict) and slot["open"].get("dt") == dt:
                continue
            fitted = fit_edge(returns, embargo, train)
            if not fitted:
                slot["open"] = None
                continue
            a, b, holdout = fitted
            expected = predict(returns, a, b)
            cost = cost_return(symbol, price)
            slot["open"] = {
                "dt": dt, "price": price, "expected": expected, "cost": cost,
                "edge": abs(expected) - cost, "a": a, "b": b,
                "holdout": holdout,
            }
            n = int(slot.get("n_settled", 0))
            slot["hit_rate"] = (float(slot.get("hits", 0)) / n) if n else None
            slot["mean_net"] = (float(slot.get("net_sum", 0.0)) / n) if n else None

    pair["last_dt"] = dt


def format_message(view: EdgeView) -> str:
    return "\n".join([
        f"📐 EDGE H1 · {view.symbol} · {view.side}",
        "Оценка следующего часа, не прогноз дня и не ордер.",
        f"Условный сдвиг: {_pct(view.expected)}",
        f"Модельные издержки (условный спред): {_pct(view.cost)}",
        f"Расчётный запас после издержек: {_pct(view.edge)}",
        "Запас не подтверждён реальными спредами, проскальзыванием или исполнением.",
        f"Цена закрытия: {_fmt(view.symbol, view.price)}",
        f"Цель часа: {_fmt(view.symbol, view.target)}",
        "Это одна цена на условный сдвиг следующего часа, не TR1–TR3.",
        f"ATR: {_fmt(view.symbol, view.atr)}",
        f"Размер: {view.size:.2f} условной единицы риска",
        f"Окно: {view.n} баров, коэффициент b={view.b:+.4f}",
        f"Holdout-сдвиг знака: {_pct(view.holdout_mean)}",
        f"Бумажная кривая: {_pct(view.paper_equity - 1)} · просадка {_pct(-view.paper_dd)}",
        "Модуль замолкает, если бумажная связь умирает, и возвращается, когда она снова работает.",
    ])


def analyze_symbol(symbol: str, by_tf: dict, state: dict, *, shadow: bool = False) -> EdgeView | None:
    bars = closed_candles(by_tf.get("H1") or [], TF_MINUTES["H1"])
    min_bars = int(getattr(cfg, "EDGE_MIN_BARS", 140))
    if len(bars) < min_bars:
        return None
    _settle(state, symbol, bars[-1].close, bars[-1].dt, bars=bars)
    _, _, muted = paper_snapshot(state)
    if muted and not shadow and not bool(getattr(cfg, "EDGE_ALLOW_WHEN_MUTED", False)):
        return None
    closes = [c.close for c in bars]
    returns = log_returns(closes)
    embargo = int(getattr(cfg, "EDGE_EMBARGO", 6))
    train = int(getattr(cfg, "EDGE_TRAIN", 120))
    fitted = fit_edge(returns, embargo, train)
    if not fitted:
        return None
    a, b, holdout = fitted
    if holdout <= float(getattr(cfg, "EDGE_MIN_HOLDOUT", 0.0)):
        return None
    expected = predict(returns, a, b)
    price = closes[-1]
    cost = cost_return(symbol, price)
    edge = abs(expected) - cost
    if edge <= float(getattr(cfg, "EDGE_MIN_EDGE", 0.0)):
        return None
    side = "ЛОНГ" if expected > 0 else "ШОРТ"
    atr_value = atr(bars, 14)
    equity, dd, _ = paper_snapshot(state)
    return EdgeView(
        symbol=symbol,
        side=side,
        expected=expected,
        cost=cost,
        edge=edge,
        atr=atr_value,
        size=size_units(price, atr_value),
        n=train,
        b=b,
        holdout_mean=holdout,
        paper_equity=equity,
        paper_dd=dd,
        dt=bars[-1].dt,
        price=price,
        target=price * math.exp(expected),
    )


def process_market(market: dict, strength: dict[str, float] | None = None) -> list[str]:
    del strength
    if not bool(getattr(cfg, "EDGE_ESTIMATOR_ENABLED", True)):
        return []
    state = _load()
    seen = state.setdefault("seen", {})
    messages: list[str] = []
    for symbol in cfg.PAIRS:
        try:
            symbol_market = market.get(symbol) or {}
            observe_bars = closed_candles(symbol_market.get("H1") or [], TF_MINUTES["H1"])
            _observe_calibration(state, symbol, observe_bars)
            recovery = bool(getattr(cfg, "STAGE107_EDGE_RECOVERY", True))
            if recovery and observe_bars:
                _settle_shadow(state, symbol, observe_bars)
            view = (analyze_symbol(symbol, symbol_market, state, shadow=True) if recovery and paper_snapshot(state)[2]
                    else analyze_symbol(symbol, symbol_market, state))
            if not view:
                continue
            if paper_snapshot(state)[2] and not bool(getattr(cfg, "EDGE_ALLOW_WHEN_MUTED", False)):
                state["book"].setdefault("shadow_open", {}).setdefault(symbol, {
                    "dt": view.dt, "price": view.price, "side": view.side, "cost": view.cost})
                continue
            key = f"{symbol}|{view.dt}|{view.side}"
            if key in seen:
                continue
            seen[key] = view.dt
            book = state.setdefault("book", {"equity": 1.0, "peak": 1.0, "open": {}, "muted": False})
            book.setdefault("open", {})[symbol] = {
                "dt": view.dt,
                "price": view.price,
                "side": view.side,
                "cost": view.cost,
                "size": view.size,
            }
            messages.append(format_message(view))
        except Exception:
            log.exception("EDGE %s", symbol)
    if len(seen) > 1000:
        state["seen"] = dict(list(seen.items())[-800:])
    _save(state)
    # Stage31: with EDGE_MIN_EDGE = EDGE_MIN_HOLDOUT = 0 almost every pair
    # produced an INFO card every hour (up to 7 analytics messages per H1).
    # Keep only the largest estimated edges. The paper book above still
    # tracks every pair, so calibration is unchanged. 0 = no cap.
    cap = int(getattr(cfg, "EDGE_MAX_CARDS_PER_H1", 1) or 0)
    if cap > 0 and len(messages) > cap:
        def _edge_of(text: str) -> float:
            import re as _re
            m = _re.search(r"Расчётный запас после издержек:\s*([+-]?[0-9.]+)%", text)
            return float(m.group(1)) if m else 0.0
        messages = sorted(messages, key=_edge_of, reverse=True)[:cap]
    return messages
