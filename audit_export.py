"""Stage108 · /audit_export [дни] — один zip со всем, что нужно для разбора порогов.

Только чтение журналов. Свечи, ключи и chat_id в архив не попадают.
  решения.csv    — решения по карточкам: этап, причина, исход 3 и 8 H1, паттерн, балл слоёв 45
  killer.csv     — кандидаты KILLER: семейства, причина, что было раньше — TR1 или стоп (6 H1)
  воронка.csv    — сколько событий нашёл каждый модуль и где они остановились
  входы_m15.csv  — чем закончились наблюдения за входом M15
  сделки.csv     — отправленные сигналы всех модулей с итогом
  sweep_отсев.csv — развороты H4 Open Sweep, которые остановил фильтр, и чем они закончились бы
  состояние/     — журналы H4 Open, блока отказа и 4 моделей ICT
  сводка.txt     — коротко то же самое
"""
from __future__ import annotations

import csv
import io
import json
import os
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from journal_tail import iter_tail_lines_reverse

MODULE_STATES = ("h4_open_sweep_state.json", "h4_open_drive_state.json", "rejection_block_d1_state.json",
                 "ict_entry_models_state.json")
QUIET = {"smart_money_62_26": "6226", "silver_bullet_ict": "Silver Bullet", "chain_entries": "Chain Entries"}


def _root() -> Path:
    raw = os.getenv("STATE_DIR", "").strip()
    return Path(raw) if raw else Path(__file__).resolve().parent


def _when(raw) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _rows(name: str, field: str, since: datetime, limit: int, pick) -> list[dict]:
    """Свежие строки журнала от новых к старым; в памяти остаются только нужные поля."""
    out = []
    for line in iter_tail_lines_reverse(_root() / name, limit):
        try:
            r = json.loads(line)
            t = _when(r.get(field))
            if t is None:
                continue
            if t < since:
                break
            out.append(pick(r))
        except (TypeError, ValueError, AttributeError):
            continue
    out.reverse()
    return out


def _json(name: str) -> dict:
    try:
        d = json.loads((_root() / name).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _csv(rows: list[dict]) -> str:
    cols = list(dict.fromkeys(k for r in rows for k in r))
    buf = io.StringIO()
    w = csv.DictWriter(buf, cols)
    w.writeheader()
    w.writerows(rows)
    return "﻿" + buf.getvalue()


def _outcome(r: dict) -> dict:
    h = r.get("horizons_h1") or {}
    out = {"_id": r.get("decision_id")}
    for n in ("3", "8"):
        for k in ("mfe_atr", "mae_atr"):
            out[f"{k[:3]}{n}"] = (h.get(n) or {}).get(k)
    out["tr_hit_8h"] = "+".join(k for k, v in (r.get("targets_hit_8h") or {}).items() if v)
    return out


def _decision(r: dict) -> dict:
    cal, sig = r.get("calibration") or {}, r.get("final_significance_snapshot") or {}
    return {"utc": r.get("recorded_utc"), "status": r.get("status"), "reason": r.get("reason"), "pair": r.get("pair"),
            "side": r.get("side"), "source": r.get("source"), "pattern": r.get("pattern_name") or "",
            "harmonic_t1_touched": r.get("harmonic_t1_touched", ""), "tf": r.get("timeframe"),
            "session": r.get("session"), "quality": r.get("quality"), "probability": r.get("probability"),
            "route_atr": sig.get("route_atr"), "final_route_atr": sig.get("final_route_atr"),
            "progress": cal.get("progress_pct"), "regime": ((r.get("market_state") or {}).get("regime") or {}).get("name"),
            "layer45": ((r.get("context_gate") or {}).get("mathematical_consensus_summary") or {}).get("score_pct"),
            "h1": r.get("observed_h1_dt"), "price": r.get("confirmation_price"), "id": r.get("event_id")}


def _killer(r: dict) -> dict:
    return {"id": r.get("id"), "utc": r.get("recorded_utc"), "pair": r.get("pair"), "side": r.get("side"),
            "status": r.get("status"), "reason": r.get("reason"), "score": r.get("score"), "tier": r.get("tier"),
            "families_n": r.get("family_count"), "families": "+".join(map(str, r.get("families") or [])),
            "next_gate": r.get("shadow_next_gate"), "tier_reason": r.get("tier_reason"),
            "tier_score": r.get("tier_score")}


def build(days: int = 14, now: datetime | None = None) -> tuple[str, bytes]:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    # Исход пишется позже решения, поэтому его запас по времени не ограничивает.
    out_by_id = {x.pop("_id"): x for x in _rows("decision_replay.jsonl", "evaluated_utc", since, 20000, _outcome)}
    decisions = _rows("decision_journal.jsonl", "recorded_utc", since, 20000, _decision)
    blank = {k: "" for k in ("mfe3", "mae3", "mfe8", "mae8", "tr_hit_8h")}
    for d in decisions:
        d.update(out_by_id.get(d["id"], blank))
    reviews = {r["id"]: r for r in _rows("killer_reviews.jsonl", "utc", since, 20000, lambda r: {
        "id": r.get("candidate_id") if r.get("type") == "FORWARD_OUTCOME_6H1" else None,
        "first_touch": r.get("first_touch_6h1"), "tr1_h1": r.get("tr1_h1"), "stop_h1": r.get("stop_h1"),
        "rr_tr1": r.get("rr_tr1")}) if r["id"]}
    killer = _rows("killer_decisions.jsonl", "recorded_utc", since, 5000, _killer)
    for k in killer:
        k.update({n: v for n, v in reviews.get(k["id"], {}).items() if n != "id"})
    funnel = _rows("module_funnel.jsonl", "utc", since, 50000, lambda r: {
        k: r.get(k) for k in ("utc", "source", "pair", "side", "stage", "reason", "event")})
    m15 = [r for r in _json("pattern_m15_state.json").get("history") or [] if (t := _when(r.get("at"))) and t >= since]
    cards = [{k: v for k, v in r.items() if not isinstance(v, dict)}
             for r in (_json("signal_journal_state.json").get("records") or {}).values()
             if (t := _when(r.get("entry_dt"))) and t >= since]
    sweep_state = _json("h4_open_sweep_state.json")
    sweep = [r for r in sweep_state.get("shadow_results") or [] if (t := _when(r.get("t0"))) and t >= since]
    text = _summary(days, decisions, killer, funnel, m15, cards, sweep)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("сводка.txt", text)
        for name, rows in (("решения", decisions), ("killer", killer), ("воронка", funnel), ("входы_m15", m15),
                           ("сделки", cards), ("sweep_отсев", sweep)):
            z.writestr(name + ".csv", _csv(rows))
        for name in MODULE_STATES:
            if (_root() / name).is_file():
                z.writestr("состояние/" + name, (_root() / name).read_bytes())
    return text, buf.getvalue()


def _summary(days, decisions, killer, funnel, m15, cards, sweep=()) -> str:
    lines = [f"📦 ВЫГРУЗКА ДЛЯ АУДИТА · {days} дн."]
    first = min((x["utc"] for x in decisions + killer if x.get("utc")), default="")
    if first:
        lines.append(f"Данные есть с {first[:10]}")
    lines += ["", f"Решений: {len(decisions)} · с исходом 3 H1: {sum(d['mfe3'] not in ('', None) for d in decisions)}",
              f"Отправлено сигналов: {len(cards)}"]
    for src, name in QUIET.items():
        ev = [f for f in funnel if f["source"] == src]
        sent = {f["event"] for f in ev if f["stage"] == "SENT"}
        lines.append(f"{name}: нашёл {len({f['event'] for f in ev})}, отправил {len(sent)}")
    touch = Counter(k.get("first_touch") for k in killer if k.get("first_touch"))
    lines.append(f"KILLER: кандидатов {len(killer)} · первым TR1 {touch['TR1']} · первым стоп {touch['STOP']}")
    harm = {d["id"] for d in decisions if str(d["pattern"]).startswith("Гармонический")}
    lines.append(f"Гармоники с названием в журнале: {len(harm)}")
    lines.append("Входы M15: " + (", ".join(f"{k} {v}" for k, v in Counter(r.get("outcome") for r in m15).most_common())
                                  or "записей нет"))
    if sweep:
        import h4_open_sweep
        lines += ["H4 Open Sweep, чем закончились бы отсеянные (за вычетом спреда):",
                  *h4_open_sweep.shadow_lines({"shadow_results": sweep})]
    return "\n".join(lines)
