"""Stage35: статистика и байесовский вес модулей по журналу отправленных сигналов.

Идея взята из ZhuLinsen/daily_stock_analysis (MIT, skill_opinion_weight_service):
процент попаданий модуля сглаживается априорной «форой», пока выборка мала
вес равен 1.0, итоговый множитель зажат в узкий коридор.

Отличия от оригинала под форекс-бот:
* Источник данных — signal_journal: стандартный тест +JOURNAL_TARGET_ATR /
  −JOURNAL_INVALIDATION_ATR за 8 H1, одинаковый для всех модулей, лонг и шорт.
* Цель и отмена несимметричны (1.0 / 0.75 ATR), поэтому априорное среднее —
  не 50 %, а точка безубытка p0 = S / (T + S) ≈ 42.9 %. Модуль, который
  попадает ровно с частотой безубытка, получает вес 1.0.
* AMBIGUOUS (цель и отмена в одной H1) — проигрыш: консервативно считаем,
  что сначала сработала отмена. CLOSED_8H — нейтральная зона, в долю не входит.
* Вес = clamp(p_post / p0, MIN, MAX); при n < MIN_SAMPLES вес строго 1.0.

Этап 1 — только наблюдение: вес считается, пишется в лог, показывается в
недельном журнале и по команде /module_weights. На выпуск сигналов не влияет.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

import config as cfg

log = logging.getLogger("fxbot.module_weights")

STD_WIN = {"TARGET"}
STD_LOSS = {"INVALIDATED", "AMBIGUOUS"}
STD_NEUTRAL = {"CLOSED_8H"}
CARD_WIN = {"TP"}
CARD_LOSS = {"SL", "AMBIGUOUS"}
CARD_NEUTRAL = {"TIMEOUT"}


def breakeven_p0() -> float:
    target = float(getattr(cfg, "JOURNAL_TARGET_ATR", 1.0))
    invalid = float(getattr(cfg, "JOURNAL_INVALIDATION_ATR", 0.75))
    if target <= 0 or invalid <= 0:
        return 0.5
    return invalid / (target + invalid)


def _cfg():
    return (
        int(getattr(cfg, "STAGE35_WEIGHT_MIN_SAMPLES", 30)),
        float(getattr(cfg, "STAGE35_WEIGHT_PRIOR_STRENGTH", 30.0)),
        float(getattr(cfg, "STAGE35_WEIGHT_MIN", 0.83)),
        float(getattr(cfg, "STAGE35_WEIGHT_MAX", 1.2)),
        int(getattr(cfg, "STAGE35_WEIGHT_LOOKBACK_DAYS", 90)),
    )


def _entry_dt(record: dict):
    try:
        dt = datetime.fromisoformat(str(record.get("entry_dt") or "").replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _median(values):
    v = sorted(values)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def posterior(wins: int, losses: int, p0: float, strength: float) -> float:
    """Beta-сглаживание: (wins + k·p0) / (n + k). Это среднее Beta(α, β)
    с априорными α = k·p0, β = k·(1−p0)."""
    n = wins + losses
    return (wins + strength * p0) / (n + strength) if (n + strength) > 0 else p0


def weight_from(wins: int, losses: int, p0: float | None = None) -> float:
    min_n, strength, lo, hi, _ = _cfg()
    p0 = breakeven_p0() if p0 is None else p0
    if wins + losses < min_n or p0 <= 0:
        return 1.0
    return round(min(hi, max(lo, posterior(wins, losses, p0, strength) / p0)), 3)


def module_stats(records, now: datetime | None = None) -> dict[str, dict]:
    """Сводка по источникам. records — dict или список записей signal_journal."""
    _, strength, _, _, lookback = _cfg()
    values = records.values() if isinstance(records, dict) else (records or [])
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=lookback) if lookback > 0 else None
    p0 = breakeven_p0()
    out: dict[str, dict] = {}
    for r in values:
        if not isinstance(r, dict):
            continue
        dt = _entry_dt(r)
        # Stage37: a record without a readable date cannot prove it is inside
        # the window, so it no longer bypasses the lookback.
        if since is not None and (dt is None or dt < since):
            continue
        name = str(r.get("source") or "Другой модуль")
        s = out.setdefault(name, {"source": name, "wins": 0, "losses": 0, "neutral": 0, "open": 0,
                                  "card_tp": 0, "card_sl": 0, "card_timeout": 0,
                                  "card_invalid": 0, "card_r": [], "card_risk_atr": [],
                                  "card_res_atr": [], "card_unscored": 0})
        status = r.get("status")
        if status in STD_WIN:
            s["wins"] += 1
        elif status in STD_LOSS:
            s["losses"] += 1
        elif status in STD_NEUTRAL:
            s["neutral"] += 1
        else:
            s["open"] += 1
        cs = r.get("card_status")
        if cs in CARD_WIN:
            s["card_tp"] += 1
        elif cs in CARD_LOSS:
            s["card_sl"] += 1
        elif cs in CARD_NEUTRAL:
            s["card_timeout"] += 1
        if r.get("card_levels_status") == "INVALID_TARGETS":
            s["card_invalid"] += 1
        elif (cs in (None, "", "NOT_EVALUATED") and status in STD_WIN | STD_LOSS | STD_NEUTRAL
              and r.get("card_levels_status") != "INVALID_TARGETS"):
            # Stage50: resolved by the standard test, but the card had no
            # usable TR1/stop — shows how much of n the card stats cover.
            s["card_unscored"] += 1
        if cs in CARD_WIN | CARD_LOSS | CARD_NEUTRAL and r.get("card_r") is not None:
            try:
                value = float(r["card_r"])
                if math.isfinite(value):
                    s["card_r"].append(value)
                    # Stage50: R is divided by the card risk. A stop at the
                    # broken neckline 0.1 ATR away turns an ordinary H1 close
                    # beyond it into −5R, so the mean R alone is misleading.
                    risk_atr = abs(float(r.get("card_entry") or r["entry"]) - float(r["card_stop"])) / float(r["atr"])
                    if math.isfinite(risk_atr) and risk_atr > 0:
                        s["card_risk_atr"].append(risk_atr)
                        s["card_res_atr"].append(value * risk_atr)
            except (TypeError, ValueError, KeyError, ZeroDivisionError):
                pass
    for s in out.values():
        n = s["wins"] + s["losses"]
        s["n"] = n
        s["raw_p"] = s["wins"] / n if n else None
        s["p_post"] = posterior(s["wins"], s["losses"], p0, strength)
        # Приблизительная sd апостериорного Beta: показывает, насколько вес
        # ещё шумный. Только для отчёта, в формулу веса не входит.
        k = n + strength
        s["p_sd"] = math.sqrt(s["p_post"] * (1 - s["p_post"]) / (k + 1)) if k > 0 else None
        s["weight"] = weight_from(s["wins"], s["losses"], p0)
        rs = s.pop("card_r")
        s["card_n"] = len(rs)
        s["card_avg_r"] = round(sum(rs) / len(rs), 3) if rs else None
        s["card_median_r"] = round(_median(rs), 3) if rs else None
        s["card_worst_r"] = round(min(rs), 3) if rs else None
        risks = s.pop("card_risk_atr"); res = s.pop("card_res_atr")
        s["card_median_risk_atr"] = round(_median(risks), 3) if risks else None
        tight = float(getattr(cfg, "STAGE50_CARD_TIGHT_STOP_ATR", 0.25))
        s["card_tight_stops"] = sum(x < tight for x in risks)
        s["card_avg_res_atr"] = round(sum(res) / len(res), 3) if res else None
    return out


_CACHE: dict = {"key": None, "records": {}}


def _journal_records() -> dict:
    """Stage37: re-read the journal only when the file actually changed."""
    import signal_journal
    try:
        st = signal_journal._path().stat()
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key is not None and key == _CACHE["key"]:
        return _CACHE["records"]
    records = signal_journal._load().get("records") or {}
    _CACHE.update(key=key, records=records)
    return records


def weight_for(source: str, records=None) -> dict:
    stats = module_stats(_journal_records() if records is None else records)
    return stats.get(source) or {"source": source, "n": 0, "wins": 0, "losses": 0,
                                 "weight": 1.0, "p_post": breakeven_p0(), "raw_p": None}


def observe_delivery(source: str) -> dict | None:
    """Лог после фактической доставки. Ничего не меняет в сигнале."""
    if not getattr(cfg, "STAGE35_MODULE_WEIGHTS_ENABLED", True):
        return None
    try:
        s = weight_for(source)
        log.info("MODULE_WEIGHT_OBSERVE source=%s n=%s wins=%s losses=%s p_post=%.3f p0=%.3f weight=%.3f mode=OBSERVE",
                 source, s.get("n", 0), s.get("wins", 0), s.get("losses", 0),
                 float(s.get("p_post") or 0), breakeven_p0(), float(s.get("weight") or 1.0))
        return s
    except Exception:
        log.exception("MODULE_WEIGHT_OBSERVE_FAILED source=%s", source)
        return None


def format_report(records=None) -> str:
    stats = module_stats(_journal_records() if records is None else records)
    min_n, strength, lo, hi, lookback = _cfg()
    p0 = breakeven_p0()
    lines = ["━━━━━━━━━━━━━━━━━━", "⚖️ ВЕСА МОДУЛЕЙ (наблюдение, на сигналы не влияют)",
             "━━━━━━━━━━━━━━━━━━",
             f"Тест журнала: +{getattr(cfg, 'JOURNAL_TARGET_ATR', 1.0)} ATR / "
             f"−{getattr(cfg, 'JOURNAL_INVALIDATION_ATR', 0.75)} ATR за 8 H1, безубыток {p0*100:.1f}%.",
             f"Сглаживание: фора {strength:g} сигналов на уровне безубытка; вес 1.00 при n<{min_n}; "
             f"коридор {lo:.2f}–{hi:.2f}; окно {lookback} дн.", ""]
    if not stats:
        lines.append("Пока нет записанных сигналов.")
        return "\n".join(lines)
    for s in sorted(stats.values(), key=lambda x: (-x["n"], x["source"])):
        if s["n"]:
            hit = f"попаданий {s['raw_p']*100:.0f}% → сглаж. {s['p_post']*100:.0f}% ±{(s['p_sd'] or 0)*100:.0f}"
        else:
            hit = "завершённых нет"
        note = "" if s["n"] >= min_n else " (мало данных)"
        lines.append(f"• {s['source']}: n={s['n']} (цели {s['wins']} / отмены {s['losses']}, "
                     f"8ч {s['neutral']}, в работе {s['open']}) · {hit} · вес {s['weight']:.2f}{note}")
        if s["card_n"] or s["card_invalid"] or s.get("card_unscored"):
            avg = f"{s['card_avg_r']:+.2f}R" if s["card_avg_r"] is not None else "—"
            extra = ""
            if s.get("card_median_r") is not None:
                extra += f" · медиана {s['card_median_r']:+.2f}R · худший {s['card_worst_r']:+.2f}R"
            if s.get("card_avg_res_atr") is not None:
                extra += (f" · средний итог в ATR {s['card_avg_res_atr']:+.2f}"
                          f" · стоп от входа (медиана) {s['card_median_risk_atr']:.2f} ATR")
                if s.get("card_tight_stops"):
                    extra += (f" · стопов уже {getattr(cfg, 'STAGE50_CARD_TIGHT_STOP_ATR', 0.25)} ATR: "
                              f"{s['card_tight_stops']}")
            lines.append(f"   карточка: TR1 {s['card_tp']} / отмена {s['card_sl']} / по времени "
                         f"{s['card_timeout']} · средний итог {avg}" + extra
                         + (f" · уровни не по сторону входа: {s['card_invalid']}" if s["card_invalid"] else "")
                         + (f" · без уровней карточки {s['card_unscored']}" if s.get("card_unscored") else ""))
    return "\n".join(lines)
