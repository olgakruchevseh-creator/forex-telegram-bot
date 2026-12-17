"""KILLER's separate, passive, reproducible rejected-candidate journal.

This module cannot publish or approve an order. Replays use FROZEN CLOSED bars
and the ORIGINAL calendar/time; forward outcome inspection is kept distinct.
"""
from __future__ import annotations
import hashlib
import json
import logging
import math
import os
import re
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
import divergence_context
import baskerville_context
import setup_memory
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config as cfg
from journal_tail import tail_jsonl, tail_jsonl_fields, iter_tail_lines_reverse
from journal_storage import append_text
from analysis import Candle, atr, closed_candles

log = logging.getLogger("fxbot.killer.audit")
TF_MIN = {"D1": 1440, "H4": 240, "H1": 60, "M15": 15, "M5": 5}
MAX_BARS = {"D1": 100, "H4": 120, "H1": 120, "M15": 90, "M5": 90}
# Exactly the same 50k-tail deduplication window as on Railway restart.
# Previously the process-lifetime set grew without limit despite the disk read
# already being bounded to 50,000 rows.
_CACHE: dict[str, set] = {}
_ORDER: dict[str, deque] = {}
_MAX_DEDUP_IDS = 50000


def _remember_seen(key: str, event_id) -> None:
    if not isinstance(event_id, (str, int)):
        return
    seen = _CACHE.setdefault(key, set())
    order = _ORDER.setdefault(key, deque())
    if event_id in seen:
        return
    if len(order) >= _MAX_DEDUP_IDS:
        seen.discard(order.popleft())
    order.append(event_id)
    seen.add(event_id)



def _path(name):
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / name


_ID_PREFIX = re.compile(r'^\{"id":"((?:[^"\\]|\\.)*)"')


def _line_id(line):
    """Top-level id of a journal line without parsing a ~70 KB snapshot row.

    Every row of this module is written with "id" as its FIRST key and compact
    separators; other layouts fall back to a full JSON parse.
    """
    m = _ID_PREFIX.match(line or "")
    if m and "\\" not in m.group(1):
        return m.group(1)
    try:
        row = json.loads(line)
    except (TypeError, ValueError):
        return None
    return row.get("id") if isinstance(row, dict) else None


def _dedup_rows(path):
    # Stage82 (F82-1): a decision id contains its closed H1, so a repeat is
    # only possible inside the same H1. 50,000 rows of ~70 KB meant decoding
    # ~3.5 GB of gzip segments on the first scan after a restart.
    if (Path(path).name == "killer_decisions.jsonl"
            and getattr(cfg, "STAGE82_KILLER_DEDUP_WINDOW", True)):
        return max(1, min(_MAX_DEDUP_IDS, int(getattr(cfg, "KILLER_AUDIT_DECISION_DEDUP_ROWS", 3000))))
    return _MAX_DEDUP_IDS


def _seen(path):
    key = str(path)
    if key not in _CACHE:
        _CACHE[key] = set()
        _ORDER[key] = deque()
        try:
            ids = [_line_id(line) for line in iter_tail_lines_reverse(path, _dedup_rows(path))]
            for row_id in reversed(ids):
                if row_id is not None:
                    _remember_seen(key, row_id)
        except OSError:
            log.exception("KILLER_AUDIT_DEDUP_LOAD_FAILED")
    return _CACHE[key]


def _write(name, record):
    try:
        p = _path(name)
        seen = _seen(p)
        if record["id"] in seen: return False
        p.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
        if not append_text(p, line, critical=record.get('type') in ('SENT', 'DELIVERED')):
            return False
        _remember_seen(str(p), record["id"])
        return True
    except (OSError, TypeError, ValueError):
        log.exception("KILLER_AUDIT_WRITE_FAILED file=%s", name)
        return False


def _finite(number):
    try:
        v = float(number)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError, OverflowError): return None


def _closed_snapshot(by_tf):
    out = {}
    for tf, minutes in TF_MIN.items():
        bars = closed_candles((by_tf or {}).get(tf) or [], minutes)[-MAX_BARS[tf]:]
        out[tf] = [{"dt": str(b.dt), "open": _finite(b.open), "high": _finite(b.high),
                    "low": _finite(b.low), "close": _finite(b.close), "volume": _finite(getattr(b, "volume", None))}
                   for b in bars if all(_finite(getattr(b, x, None)) is not None for x in ("open", "high", "low", "close"))]
    return out


def restore(snapshot):
    out = {}
    for tf in TF_MIN:
        out[tf] = [Candle(**item) for item in (snapshot or {}).get(tf, []) if isinstance(item, dict)]
    return out


def _event_snapshot(events):
    return [{"currency": str(getattr(e, "currency", "")), "impact": str(getattr(e, "impact", "")),
             "title": str(getattr(e, "title", "")), "event_id": str(getattr(e, "event_id", "")),
             "dt_utc": getattr(getattr(e, "dt_utc", None), "isoformat", lambda: "")()}
            for e in (events or [])][:100]


def record_attempt(pair, side, meta, by_tf, strength, texts, events, now_utc, *, market=None):
    """One record per *distinct verdict* per closed H1; never one per poll/tick."""
    if not getattr(cfg, "KILLER_AUDIT_ENABLED", True): return
    snap = _closed_snapshot(by_tf)
    anchor = (snap["H1"][-1]["dt"] if snap["H1"] else "")
    if not anchor: return
    family_names = sorted(meta.get("families") or [])
    reason = str(meta.get("reason") or "eligible")
    parts = [pair, side, anchor, reason, str(meta.get("score")), ",".join(family_names)]
    if meta.get("shadow_next_gate"):  # Stage38; ids of ordinary rows unchanged
        parts.append(str(meta.get("shadow_next_gate")))
    if meta.get("tier"):  # Stage39
        parts.append(f"tier{meta.get('tier')}")
    signature = "|".join(parts)
    key = hashlib.sha256(signature.encode()).hexdigest()[:24]
    h1 = restore({"H1": snap["H1"]})["H1"]
    av = _finite(atr(h1, 14)) if len(h1) >= 25 else None
    px = _finite(h1[-1].close) if h1 else None
    direction = 1 if side == "LONG" else -1
    risk = (av*1.2 if av and av>0 else None)
    # Hypothetical projection only. Rejected trades have no actionable price.
    projection = ({"entry": px, "invalidation": px-direction*risk,
                   "tr1": px+direction*av, "tr2": px+direction*av*1.75,
                   "tr3": px+direction*av*2.5} if px is not None and risk else {})
    # Store ONLY causally available peer H1 candles needed by SMT. These are
    # taken at decision time, never reconstructed from the later replay market.
    peers = {}
    try:
        cutoff = datetime.fromisoformat(anchor.replace("Z", "+00:00"))
        if cutoff.tzinfo is None: cutoff = cutoff.replace(tzinfo=timezone.utc)
        cutoff = cutoff.astimezone(timezone.utc)
        for peer, _rel in divergence_context.SMT_PEERS.get(pair, ()):
            rows = _closed_snapshot(((market or {}).get(peer) or {})).get("H1", [])
            old = []
            for item in rows:
                at = datetime.fromisoformat(item["dt"].replace("Z", "+00:00"))
                if at.tzinfo is None: at = at.replace(tzinfo=timezone.utc)
                if at.astimezone(timezone.utc) <= cutoff: old.append(item)
            if old: peers[peer] = old[-12:]
    except (ValueError, TypeError, OverflowError):
        log.warning("KILLER_PEER_SNAPSHOT_UNAVAILABLE pair=%s", pair)
    # If the verdict carried its original Setup Memory context, keep it frozen.
    # For legacy/early-return rows record an explicit missing value instead of
    # reading a changed live decision journal during replay.
    setup_context = (meta.get("setup_memory_snapshot") or
                     getattr(meta.get("setup_memory"), "as_dict", lambda: None)())
    # Stage48: which counted families came from module cards and which only
    # from KILLER's own Hunter contexts (structure / sweep / D-S / OTE).
    card_families = set()
    try:
        import killer_engine as _ke
        for t in texts or ():
            card_families |= set(_ke._families(t))
    except Exception:
        log.exception("KILLER_AUDIT_CARD_FAMILIES_FAILED")
    card_families &= set(family_names)
    payload = {"id": key, "recorded_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "pair": pair, "side": side, "h1_dt": anchor,
               "status": "CANDIDATE" if meta.get("eligible") else "REJECTED",
               "reason": reason, "score": _finite(meta.get("score")),
               "shadow_partial_points": _finite(meta.get("shadow_partial_points")),
               "shadow_complete": bool(meta.get("shadow_complete", False)),
               "shadow_ltf": meta.get("shadow_ltf") or {},
               "ltf_confirmation": meta.get("ltf_confirmation") or {},
               "min_score": int(getattr(cfg, "KILLER_SCORE_THRESHOLD", 84)),
               "family_count": len(family_names), "min_families": int(getattr(cfg, "KILLER_MIN_FAMILIES", 5)),
               # Stage38: for a candidate one family short, the first later gate
               # it would have failed ("eligible" = it would have passed all).
               "shadow_next_gate": meta.get("shadow_next_gate"),
               "shadow_next_score": _finite(meta.get("shadow_next_score")),
               # Stage39: KILLER-3/4 observation tier (H1+ facts, H1 and H4 aligned).
               "tier": meta.get("tier"), "tier_reason": meta.get("tier_reason"),
               "tier_score": _finite(meta.get("tier_score")),
               "tier_htf_families": meta.get("tier_htf_families"),
               "families": family_names,
               "card_families": sorted(card_families),
               "hunter_only_families": sorted(set(family_names) - card_families),
               "trap_review": meta.get("trap_review") or {},
               "module_trace": meta.get("module_trace") or {},
               "projection_observe_only": projection, "snapshot": snap,
               "smt_peer_h1": peers, "smt_peer_snapshot_version": 1 if market is not None else 0,
               "setup_memory_snapshot": setup_context,
               "strength": {str(k): _finite(v) for k,v in (strength or {}).items()},
               "source_input_mode": "SOURCE_CARDS_OR_MEMORY" if texts else "NO_SOURCE_CARDS",
               "source_fact_hashes": [hashlib.sha256(t.encode()).hexdigest()[:18] for t in texts],
               "source_facts": list(texts)[:35],  # reproducibility: no private tokens/headers
               "events": _event_snapshot(events), "decision_now_utc": now_utc.isoformat()}
    _write("killer_decisions.jsonl", payload)


def _tail(path, limit=180):
    try:
        return tail_jsonl(path, limit)
    except OSError:
        log.exception("KILLER_AUDIT_READ_FAILED file=%s", path)
        return []


def _tail_lines_newest_first(path, limit):
    try:
        yield from iter_tail_lines_reverse(path, limit)
    except OSError:
        log.exception("KILLER_AUDIT_READ_FAILED file=%s", path)


def _tail_fields(path, limit, fields, keep_line=None):
    """Chronological projected rows; ``keep_line`` is a cheap pre-parse filter."""
    keep = frozenset(fields)
    out = []
    for line in _tail_lines_newest_first(path, limit):
        if keep_line is not None and not keep_line(line):
            continue
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(row, dict):
            out.append({k: row[k] for k in keep if k in row})
    out.reverse()
    return out


def _consecutive_h1(anchor, bars):
    """True when ``bars`` are exactly the next len(bars) hourly opens after ``anchor``."""
    try:
        start = datetime.fromisoformat(str(anchor).replace("Z", "+00:00"))
        start = start.replace(tzinfo=timezone.utc) if start.tzinfo is None else start.astimezone(timezone.utc)
        for n, bar in enumerate(bars, 1):
            at = datetime.fromisoformat(str(bar.dt).replace("Z", "+00:00"))
            at = at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)
            if at - start != timedelta(hours=n):
                return False
        return True
    except (TypeError, ValueError, OverflowError):
        return False


@contextmanager
def _isolated_replay_state():
    """A forensic replay may not change the live Baskerville state machine."""
    saved = deepcopy(baskerville_context._STATE)
    try:
        baskerville_context._STATE.clear()
        yield
    finally:
        baskerville_context._STATE.clear()
        baskerville_context._STATE.update(saved)


def review_rejections(market, evaluator, *, limit=6):
    """Bounded replay of persisted rejects. Results never enter candidate stream.

    A later good outcome is NOT evidence that the original block was wrong.
    """
    if not getattr(cfg, "KILLER_AUDIT_ENABLED", True): return 0
    budget = max(0, min(20, int(limit)))
    completed = 0
    reviewed = _seen(_path("killer_reviews.jsonl"))
    # Stage82 (F82-1): newest-first stream of the same 3,000 physical lines.
    # A row carries ~70 KB of frozen candles; the old tail held all 3,000
    # parsed rows (~0.8 GB) every H1. Only unreviewed REJECTED rows are parsed.
    for line in _tail_lines_newest_first(_path("killer_decisions.jsonl"), 3000):
        if completed >= budget: break
        if '"REJECTED"' not in line: continue
        quick_id = _line_id(line)
        if quick_id is not None and f"{quick_id}:replay" in reviewed: continue
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(row, dict) or row.get("status") != "REJECTED": continue
        row_id = row.get("id")
        if not row_id or f"{row_id}:replay" in reviewed: continue
        pair, side = row.get("pair"), row.get("side")
        current = closed_candles(((market or {}).get(pair) or {}).get("H1") or [], 60)
        current_dts = [str(x.dt) for x in current]
        if row.get("h1_dt") not in current_dts: continue
        anchor_idx = current_dts.index(row["h1_dt"])
        if anchor_idx == len(current_dts)-1: continue  # at least one NEW closed H1
        try:
            frozen = restore(row["snapshot"])
            now = datetime.fromisoformat(row["decision_now_utc"])
            from types import SimpleNamespace
            events = []
            for data in row.get("events", []):
                try: events.append(SimpleNamespace(**{**data,"dt_utc":datetime.fromisoformat(data["dt_utc"])}))
                except (KeyError, TypeError, ValueError): pass
            frozen_market = {pair: frozen}
            for peer, peer_h1 in (row.get("smt_peer_h1") or {}).items():
                if isinstance(peer_h1, list):
                    frozen_market[peer] = restore({"H1": peer_h1})
            with _isolated_replay_state(), setup_memory.frozen_replay(row.get("setup_memory_snapshot")):
                checked = evaluator(pair, side, row.get("source_facts") or [], frozen_market,
                                    row.get("strength") or {}, events=events, now_utc=now)
            old, new = row.get("reason"), checked.get("reason") or "eligible"
            raw_verdict = "REPRODUCED" if old == new and not checked.get("eligible") else "REPLAY_DIFFERENCE"
            # Setup Memory is based on a LIVE journal not frozen at decision time.
            # Until the journal is snapshotted, a mismatch is NOT a proved bug.
            peers_needed = [p for p, _ in divergence_context.SMT_PEERS.get(pair, ())]
            missing_peers = [p for p in peers_needed if p not in frozen_market]
            incomplete = bool(missing_peers or row.get("smt_peer_snapshot_version") != 1
                              or row.get("setup_memory_snapshot") is None)
            verdict = ("PARTIAL_CONTEXT_MISMATCH" if incomplete and raw_verdict == "REPLAY_DIFFERENCE"
                       else raw_verdict)
            # Distinguish a reproducibility mismatch from quality of a trade.
            detail = {"id": f"{row_id}:replay", "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "candidate_id": row_id, "pair": pair, "side": side, "h1_dt": row.get("h1_dt"),
                      "type": "FROZEN_REPLAY", "verdict": verdict, "original_reason": old,
                      "replayed_reason": new, "replayed_score": _finite(checked.get("score")),
                      "peer_snapshot_complete": not bool(missing_peers),
                      "replay_is_fully_reproducible": False,
                      "missing_smt_peers": missing_peers,
                      "setup_memory_snapshot_complete": row.get("setup_memory_snapshot") is not None,
                      "context_note": "Replay использует замороженный Setup Memory или пометку об отсутствии; прочие контексты могут отличаться",
                      "note": "Никакого возобновления старого входа; нужен новый H1 и все защитные фильтры"}
            if _write("killer_reviews.jsonl", detail): completed += 1
        except Exception:
            log.exception("KILLER_REPLAY_FAILED pair=%s side=%s id=%s", pair,side,row_id)
    return completed


def review_outcomes(market, *, limit=12):
    """Forward-only measurement AFTER 6 H1, separate from frozen original review."""
    if not getattr(cfg, "KILLER_AUDIT_ENABLED", True): return 0
    reviewed = _seen(_path("killer_reviews.jsonl"))
    completed = 0
    # Stage82 (F82-1): only the fields this measurement uses, and only rows
    # that are REJECTED and not yet measured are parsed at all.
    def _pending(line):
        if '"REJECTED"' not in line:
            return False
        quick_id = _line_id(line)
        return quick_id is None or f"{quick_id}:outcome" not in reviewed
    rows = _tail_fields(_path("killer_decisions.jsonl"), 3000,
                        ("id", "status", "pair", "side", "h1_dt", "projection_observe_only"),
                        keep_line=_pending)
    # Stage42: ~15+ verdicts arrive per H1 and only `limit` are measured per H1.
    # Newest-first starved the older rows until they left the H1 history and
    # were never measured; measure the oldest pending rows first.
    if not getattr(cfg, "STAGE42_OUTCOME_OLDEST_FIRST", True):
        rows = list(reversed(rows))
    for row in rows:
        if completed >= limit: break
        row_id = row.get("id")
        if not row_id or f"{row_id}:outcome" in reviewed or row.get("status") != "REJECTED": continue
        levels = row.get("projection_observe_only") or {}
        if not all(_finite(levels.get(x)) is not None for x in ("entry","invalidation","tr1","tr2","tr3")): continue
        pair, side = row.get("pair"), row.get("side")
        current = closed_candles(((market or {}).get(pair) or {}).get("H1") or [], 60)
        dates = [str(x.dt) for x in current]
        if row.get("h1_dt") not in dates: continue
        idx = dates.index(row["h1_dt"])
        future = current[idx+1:idx+7]
        if len(future) < 6: continue
        # Stage82 (F82-4): the live H1 view has no weekend bars, so after a
        # Friday 17:00+ UTC decision the «next 6 H1» reached into Sunday night
        # / Monday. An outage gap does the same. Such a window is not 6 hours.
        if (getattr(cfg, "STAGE82_KILLER_OUTCOME_CONSECUTIVE_H1", True)
                and not _consecutive_h1(row.get("h1_dt"), future)):
            detail = {"id": f"{row_id}:outcome", "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "candidate_id": row_id, "pair": pair, "side": side, "type": "FORWARD_OUTCOME_6H1",
                      "verdict": "WINDOW_GAP", "first_touch_6h1": "GAP",
                      "window_last_h1": str(future[-1].dt),
                      "hypothetical_only": True,
                      "note": "6 следующих H1 идут не подряд (выходные или пропуск ленты) — исход не измеряется"}
            if _write("killer_reviews.jsonl", detail): completed += 1
            continue
        direction = 1 if side == "LONG" else -1
        def touched(bar, price, is_target):
            return (bar.high >= price if direction>0 else bar.low<=price) if is_target else (bar.low<=price if direction>0 else bar.high>=price)
        hit = {}; stop_first = False; ambiguous = False
        for n, bar in enumerate(future, 1):
            stop = touched(bar, levels["invalidation"], False)
            targets = [name for name, horizon in (("tr1",2),("tr2",4),("tr3",6)) if n<=horizon and touched(bar,levels[name],True)]
            if stop and targets: ambiguous=True
            if stop: stop_first=True
            for name in targets: hit.setdefault(name, n)
            if stop: break
        verdict = "AMBIGUOUS_H1" if ambiguous else ("STOP_OR_INVALIDATION" if stop_first else "NO_STOP_IN_WINDOW")
        # Stage37: symmetric first-touch over the SAME 6 H1 for TR1 and stop
        # (tr_hit_at_h1 keeps TR1 only within 2 H1 for backward compatibility).
        tr1_any = stop_at = None
        for n, bar in enumerate(future, 1):
            if tr1_any is None and touched(bar, levels["tr1"], True): tr1_any = n
            if stop_at is None and touched(bar, levels["invalidation"], False): stop_at = n
        if tr1_any and (stop_at is None or tr1_any < stop_at): first = "TR1"
        elif stop_at and (tr1_any is None or stop_at < tr1_any): first = "STOP"
        elif tr1_any and stop_at: first = "SAME_H1"
        else: first = "NONE"
        risk = abs(float(levels["entry"]) - float(levels["invalidation"]))
        reward = abs(float(levels["tr1"]) - float(levels["entry"]))
        detail = {"id":f"{row_id}:outcome", "utc":datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "candidate_id":row_id,"pair":pair,"side":side,"type":"FORWARD_OUTCOME_6H1",
                  "verdict":verdict,"tr_hit_at_h1":hit,"stop_touched":stop_first,
                  "first_touch_6h1":first,"tr1_h1":tr1_any,"stop_h1":stop_at,
                  "rr_tr1":(round(reward/risk,3) if risk>0 else None),
                  "hypothetical_only":True,"note":"Гипотетическая траектория; не доказывает, что отклонение было ошибкой"}
        if _write("killer_reviews.jsonl",detail): completed+=1
    return completed


def record_delivery_gate(text, reason, market):
    """Final Master/significance/ZigZag/cooldown result, never changes delivery."""
    if "🏹🎯 KILLER" not in (text or ""): return
    import re
    pm = re.search(r"Пара:\s*([A-Z]{3}/[A-Z]{3})",text)
    sm = re.search(r"Направление:\s*(LONG|SHORT)",text)
    if not pm or not sm:return
    pair, side = pm.group(1), sm.group(1)
    h1 = closed_candles(((market or {}).get(pair) or {}).get("H1") or [],60)
    anchor = str(h1[-1].dt) if h1 else ""
    key = hashlib.sha256((pair+side+anchor+str(reason)).encode()).hexdigest()[:24]
    _write("killer_final_gates.jsonl", {"id":key,"utc":datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                      "pair":pair,"side":side,"h1_dt":anchor,"reason":str(reason)})


def _family_outcome_line(rows, reviews):
    """Stage37: honest K4 line for the KILLER_MIN_FAMILIES decision.

    * only candidates rejected for «not_enough_independent_families»;
    * one row per pair/side/H1 (repeats and re-journaled verdicts are one case);
    * first touch of TR1 vs stop in the SAME 6 H1 window (exclusive outcomes);
    * TR1 share among resolved compared with the break-even share for the
      average TR1/stop ratio: p0 = 1 / (1 + RR).
    Old outcome rows without first_touch_6h1 are counted separately.
    """
    outcome = {r.get("candidate_id"): r for r in reviews if r.get("type") == "FORWARD_OUTCOME_6H1"}
    cohorts = {}
    for r in sorted(rows, key=lambda x: str(x.get("recorded_utc") or x.get("utc") or "")):
        if r.get("reason") != "not_enough_independent_families": continue
        key = (r.get("pair"), r.get("side"), r.get("h1_dt"))
        if not all(key) or key in cohorts: continue
        cohorts[key] = r
    agg = {}
    for r in cohorts.values():
        o = outcome.get(r.get("id"))
        if not o: continue
        a = agg.setdefault(int(r.get("family_count") or 0),
                           {"n": 0, "TR1": 0, "STOP": 0, "SAME_H1": 0, "NONE": 0, "old": 0, "gap": 0, "rr": []})
        first = o.get("first_touch_6h1")
        if first == "GAP":  # Stage82 (F82-4): no 6-hour window to measure
            a["gap"] += 1; continue
        a["n"] += 1
        if first not in ("TR1", "STOP", "SAME_H1", "NONE"):
            a["old"] += 1; continue
        a[first] += 1
        try:
            rr = float(o.get("rr_tr1"))
            if math.isfinite(rr) and rr > 0: a["rr"].append(rr)
        except (TypeError, ValueError):
            pass
    # Stage38: of the candidates one family short, only those that passed every
    # OTHER filter in shadow are what a lower KILLER_MIN_FAMILIES would publish.
    passed = {}
    if getattr(cfg, "STAGE38_KILLER_SHADOW_NEXT_GATES", True):
        shadow_rows = {}
        for r in sorted(rows, key=lambda x: str(x.get("recorded_utc") or x.get("utc") or "")):
            key = (r.get("pair"), r.get("side"), r.get("h1_dt"))
            if (r.get("reason") == "not_enough_independent_families" and all(key)
                    and r.get("shadow_next_gate") == "eligible" and key not in shadow_rows):
                shadow_rows[key] = r
        for r in shadow_rows.values():
            o = outcome.get(r.get("id"))
            if not o or o.get("first_touch_6h1") not in ("TR1", "STOP", "SAME_H1", "NONE"): continue
            a = passed.setdefault(int(r.get("family_count") or 0),
                                  {"n": 0, "TR1": 0, "STOP": 0, "SAME_H1": 0, "NONE": 0, "old": 0, "rr": []})
            a["n"] += 1; a[o["first_touch_6h1"]] += 1
            try:
                rr = float(o.get("rr_tr1"))
                if math.isfinite(rr) and rr > 0: a["rr"].append(rr)
            except (TypeError, ValueError):
                pass
    if not agg and not passed: return ""
    def _fmt(label, a):
        resolved = a["TR1"] + a["STOP"] + a["SAME_H1"]
        share = f"{a['TR1'] / resolved * 100:.0f}%" if resolved else "—"
        be = (f"{100 / (1 + sum(a['rr']) / len(a['rr'])):.0f}%" if a["rr"] else "—")
        return (f"{label}: n={a['n']} · первым TR1 {a['TR1']} · первым стоп {a['STOP']} · "
                f"одна H1 {a['SAME_H1']} · ничего {a['NONE']} · TR1 {share} при безубытке {be}"
                + (f" · старый формат {a['old']}" if a["old"] else "")
                + (f" · окно с разрывом {a['gap']}" if a.get("gap") else ""))
    parts = [_fmt(f"{k} сем.", a) for k, a in sorted(agg.items())]
    parts += [_fmt(f"{k} сем. и прошли бы ВСЕ остальные фильтры", a) for k, a in sorted(passed.items())]
    return ("Итог 6H1 отказов по семействам (без повторов пара/направление/H1, первое касание): "
            + "; ".join(parts) + "\n")


def _tier_outcome_line(rows, reviews):
    """Stage39: forward 6H1 result of KILLER-3/4/5 observations, one per pair/side/H1.

    Stage42: the same observation repeats every H1 while its facts live; the
    6H1 windows then overlap and one market move was counted 3–4 times. Keep
    only what the cooldown would deliver: a new row per pair/side after
    KILLER_TIER_COOLDOWN_H1, or earlier only when the tier went up."""
    outcome = {r.get("candidate_id"): r for r in reviews if r.get("type") == "FORWARD_OUTCOME_6H1"}
    first_rows = {}
    last_kept = {}
    cooldown = max(0, int(getattr(cfg, "KILLER_TIER_COOLDOWN_H1", 4)))
    dedup = getattr(cfg, "STAGE42_TIER_STATS_COOLDOWN", True)
    def _h1(r):
        try:
            d = datetime.fromisoformat(str(r.get("h1_dt")).replace("Z", "+00:00"))
            d = d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d
            return int(d.timestamp() // 3600)
        except (TypeError, ValueError):
            return None
    for r in sorted(rows, key=lambda x: (str(x.get("h1_dt") or ""), str(x.get("recorded_utc") or x.get("utc") or ""))):
        key = (r.get("pair"), r.get("side"), r.get("h1_dt"))
        if not (r.get("tier") and all(key)) or key in first_rows: continue
        if dedup:
            h, ps = _h1(r), (r.get("pair"), r.get("side"))
            prev = last_kept.get(ps)
            if (h is not None and prev and h - prev[0] < cooldown
                    and int(r.get("tier") or 0) <= prev[1]):
                continue
            if h is not None: last_kept[ps] = (h, int(r.get("tier") or 0))
        first_rows[key] = r
    if not first_rows and not getattr(cfg, "STAGE48_TIER_LINE_ALWAYS", True): return ""
    agg = {}
    if getattr(cfg, "STAGE48_TIER_LINE_ALWAYS", True):
        # Stage48: «KILLER-4: 0» proves the check ran; a missing row looked like a bug.
        lo = int(getattr(cfg, "KILLER_TIER_MIN_FAMILIES", 3)); hi = int(getattr(cfg, "KILLER_MIN_FAMILIES", 5))
        for tier in range(lo, hi + 1):
            agg[tier] = {"n": 0, "wait": 0, "TR1": 0, "STOP": 0, "SAME_H1": 0, "NONE": 0, "rr": []}
    for r in first_rows.values():
        a = agg.setdefault(int(r["tier"]), {"n": 0, "wait": 0, "TR1": 0, "STOP": 0, "SAME_H1": 0, "NONE": 0, "rr": []})
        a["n"] += 1
        o = outcome.get(r.get("id"))
        first = (o or {}).get("first_touch_6h1")
        if first == "GAP":  # Stage82 (F82-4): measured, but not a 6-hour window
            a["gap"] = a.get("gap", 0) + 1; continue
        if first not in ("TR1", "STOP", "SAME_H1", "NONE"):
            a["wait"] += 1; continue
        a[first] += 1
        try:
            rr = float(o.get("rr_tr1"))
            if math.isfinite(rr) and rr > 0: a["rr"].append(rr)
        except (TypeError, ValueError):
            pass
    parts = []
    for tier, a in sorted(agg.items(), reverse=True):
        resolved = a["TR1"] + a["STOP"] + a["SAME_H1"]
        share = f"{a['TR1'] / resolved * 100:.0f}%" if resolved else "—"
        be = f"{100 / (1 + sum(a['rr']) / len(a['rr'])):.0f}%" if a["rr"] else "—"
        parts.append(f"KILLER-{tier}: {a['n']} · первым TR1 {a['TR1']} · первым стоп {a['STOP']} · "
                     f"одна H1 {a['SAME_H1']} · ничего {a['NONE']} · ждут 6H1 {a['wait']} · TR1 {share} при безубытке {be}"
                     + (f" · окно с разрывом {a['gap']}" if a.get("gap") else ""))
    return "Наблюдения KILLER-3/4/5 (H1+H4, без повторов в окне 4 H1): " + "; ".join(parts) + "\n"


_DIGEST_FIELDS = ("id", "recorded_utc", "utc", "status", "reason", "pair", "side", "h1_dt",
                  "source_fact_hashes", "source_input_mode", "family_count", "families",
                  "card_families", "tier", "shadow_next_gate")
_STAMP_FIELD = re.compile(r'"(?:recorded_utc|utc)":"([^"]+)"')


def daily_digest(day, window=None):
    """Compact human-readable section for the existing daily Telegram journal.

    ``window`` (Stage82, F82-3) = (start_utc, end_utc]: the daily report's own
    period; without it the local calendar day ``day`` is used as before.
    """
    from collections import Counter
    from zoneinfo import ZoneInfo
    zone = ZoneInfo(getattr(cfg,"LOCAL_TZ_NAME","Europe/Amsterdam"))
    def _stamp(raw):
        d = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d
    def local_day(row):
        try:return _stamp(row.get("recorded_utc") or row.get("utc")).astimezone(zone).date().isoformat()
        except (ValueError,TypeError):return ""
    def in_period(row):
        if window is None:
            return local_day(row) == day
        try:
            at = _stamp(row.get("recorded_utc") or row.get("utc"))
        except (ValueError, TypeError):
            return False
        return window[0] < at <= window[1]
    def maybe_in_period(line):
        # Cheap pre-parse filter on the row's own timestamp (2nd key).
        m = _STAMP_FIELD.search(line[:400])
        if not m:
            return True
        return in_period({"utc": m.group(1)})
    # Stage82 (F82-1): projected rows; a full row carries ~70 KB of candles.
    rows = [r for r in _tail_fields(_path("killer_decisions.jsonl"), 5000, _DIGEST_FIELDS,
                                    keep_line=maybe_in_period) if in_period(r)]
    if not rows: return ""
    status = Counter(r.get("status") or "?" for r in rows)
    reasons = Counter(r.get("reason") or "?" for r in rows if r.get("status")=="REJECTED")
    # An active Hunter tries both sides even when no scanner emitted a card.
    # A distinct verdict/score/family combination may be journaled again in
    # the SAME H1, so rows are not independent market opportunities.
    cohorts = {(r.get('pair'), r.get('side'), r.get('h1_dt'))
               for r in rows if r.get('pair') and r.get('side') and r.get('h1_dt')}
    facts_unknown = sum('source_fact_hashes' not in r for r in rows)
    hunter_without_facts = sum(('source_fact_hashes' in r and
                                not r.get('source_fact_hashes')) for r in rows)
    documented_without_cards = sum(r.get('source_input_mode') == 'NO_SOURCE_CARDS' for r in rows)
    family_rejects = [r for r in rows if r.get('reason') == 'not_enough_independent_families']
    missing_family_counts = Counter(int(r.get('family_count') or 0)
                                    for r in family_rejects)
    family_hist = ', '.join(f'{k} сем.: {v}' for k, v in sorted(missing_family_counts.items())) or '—'
    names={"not_enough_independent_families":"мало независимых семейств",
           "score_below_threshold":"недостаточный балл",
           "high_impact_news_veto":"важные новости",
           "critical_tf_contradiction":"конфликт таймфреймов",
           "ohlc_contradiction":"противоречие свечей",
           "erl_residual_exhausted":"исчерпан маршрут",
           "invalid_price_or_atr":"ошибка цены/ATR",
           "ltf_not_fresh":"M15/M5 недостаточно свежие",
           "ltf_direction_unconfirmed":"M15/M5 не подтверждают направление",
           "news_calendar_unavailable":"календарь новостей недоступен"}
    top = ", ".join(f"{names.get(name,name)} {n}" for name,n in reasons.most_common(3)) or "—"
    ids={r.get("id") for r in rows}
    reviews=[r for r in _tail(_path("killer_reviews.jsonl"),5000) if r.get("candidate_id") in ids]
    frozen_ids={r.get("candidate_id") for r in reviews if r.get("type")=="FROZEN_REPLAY"}
    replays=Counter(r.get("verdict") for r in reviews if r.get("type")=="FROZEN_REPLAY")
    replay_pending=max(0, status['REJECTED']-len(frozen_ids))
    outcomes=sum(r.get("type")=="FORWARD_OUTCOME_6H1" for r in reviews)
    by_count_line=""
    if getattr(cfg,"STAGE36_KILLER_OUTCOME_BY_FAMILIES",True):
        by_count_line=_family_outcome_line(rows, reviews)
    if getattr(cfg,"KILLER_TIERS_ENABLED",True):
        by_count_line+=_tier_outcome_line(rows, reviews)
    origin_line = ""
    if getattr(cfg, "STAGE48_KILLER_ORIGIN_LINE", True):
        new_rows = [r for r in rows if "card_families" in r]
        if new_rows:
            with_card = sum(bool(r.get("card_families")) for r in new_rows)
            hunter_only = sum(bool(r.get("families")) and not r.get("card_families") for r in new_rows)
            max_cards = max((len(r.get("card_families") or []) for r in new_rows), default=0)
            dup = sum(1 for r in new_rows for f in (r.get("card_families") or [])
                      if f in ("structure", "liquidity"))
            origin_line = (f"Откуда семейства: с семейством из карточки модуля {with_card} · "
                           f"только из Hunter {hunter_only} · максимум семейств из карточек у одного кандидата {max_cards} · "
                           f"семейств Structure/Liquidity из карточек (Hunter видит те же типы — возможный дубль) {dup}\n")
    gates=[r for r in _tail(_path("killer_final_gates.jsonl"),5000) if in_period(r)]
    final_blocks=Counter(r.get("reason") for r in gates if "BLOCKED" in r.get("reason","") or "final_" in r.get("reason",""))
    return ("🏹 KILLER · ОТДЕЛЬНЫЙ ЖУРНАЛ (OBSERVE_ONLY)\n"
            f"Кандидаты: {len(rows)} · отклонено {status['REJECTED']} · прошли Killer {status['CANDIDATE']}\n"
            f"Основные причины: {top}\n"
            f"Проверок-вердиктов {len(rows)}, различных пара/направление/H1 {len(cohorts)} · "
            f"без исходных карт сканеров {hunter_without_facts} (совместимо с автономным Hunter; не доказательство потери данных)"
            f" · явно без карт в новом формате {documented_without_cards}"
            + (f" · поле отсутствует {facts_unknown}" if facts_unknown else "") + "\n"
            f"Отказы по семействам: {family_hist} (порог {getattr(cfg, 'KILLER_MIN_FAMILIES', 5)})\n"
            f"Повторный расчёт: совпал {replays['REPRODUCED']} · расхождение {replays['REPLAY_DIFFERENCE']} · ожидание {replay_pending} · итог 6H1 {outcomes}\n"
            + origin_line + by_count_line +
            f"Финальные отказы после Killer: {sum(final_blocks.values())} · отдельных записей {len(gates)}\n"
            "Исторически удачная отклонённая сделка НЕ возобновляется автоматически.")
