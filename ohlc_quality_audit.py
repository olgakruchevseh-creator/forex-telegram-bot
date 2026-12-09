"""Read-only Forex OHLC quality audit (OBSERVE_ONLY).

Flags anomalous weekend candles, ambiguous source labels and MTF time bases.
Never rewrites stored timestamps, modifies the SQLite archive or votes on trades.
A successful OHLC match is not evidence of the original provider's timezone.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sqlite3

import config as cfg
import market_hours
from ohlc_history_journal import INTERVALS, db_default, iso

_AUDITED_TFS = ("H1", "H4", "D1", "W1", "M15", "M5")
# These labels cannot distinguish a raw API response from a cached response.
_AMBIGUOUS_SOURCES = {"BOT_SCAN_TWELVE_DATA_OR_CACHE", "CSV_IMPORT_UNVERIFIED"}
_DIRECT_API_SOURCES = {"BOT_SCAN_API_RESPONSE"}
_CACHE_SOURCES = {"BOT_SCAN_IN_PROCESS_CACHE_TTL",
                  "BOT_SCAN_IN_PROCESS_CACHE_FALLBACK"}
_PRICE_FIELDS = ("open", "high", "low", "close")


def _parse_utc(stamp: str) -> datetime:
    dt = datetime.fromisoformat(stamp.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("OHLC archive timestamp lacks UTC")
    return dt.astimezone(timezone.utc)


def _match_ohlc(stored: tuple[float, ...], bars: list[tuple[float, ...]], pair: str) -> bool:
    if not bars:
        return False
    aggregated = (bars[0][0], max(v[1] for v in bars),
                  min(v[2] for v in bars), bars[-1][3])
    # Allow one quoted tick of rounding, not several pips of disagreement.
    tick = 0.001 if pair.endswith("/JPY") else 0.00001
    return all(math.isclose(a, b, rel_tol=0.0, abs_tol=tick + 1e-12)
               for a, b in zip(stored, aggregated))


def _mismatch_examples(archive: dict, large_tf: str, small_tf: str,
                       offset: int, max_windows: int, *, limit_per_pair: int = 2) -> dict:
    """Bounded, price-free locations of discrepancies for read-only investigation.

    Stored-minus-aggregated differences are in quote ticks, not measured
    prediction errors. The snapshots do not claim that either TF is correct.
    """
    step = timedelta(minutes=INTERVALS[small_tf][0])
    length = INTERVALS[large_tf][0] // INTERVALS[small_tf][0]
    count_by_pair = {}
    examples = []
    worst_ticks = 0.0
    for pair in cfg.PAIRS:
        small = archive.get((pair, small_tf), {})
        large = sorted(archive.get((pair, large_tf), {}).items())[-max_windows:]
        mismatches = 0
        pair_examples = []
        tick = 0.001 if pair.endswith("/JPY") else 0.00001
        for labelled, stored in large:
            origin = labelled + timedelta(hours=offset)
            bars = [small.get(origin + i * step) for i in range(length)]
            if any(v is None for v in bars):
                continue
            if _match_ohlc(stored, bars, pair):
                continue
            aggregated = (bars[0][0], max(v[1] for v in bars),
                          min(v[2] for v in bars), bars[-1][3])
            deltas = tuple(round((a - b) / tick, 3) for a, b in zip(stored, aggregated))
            absolute_max = max(abs(v) for v in deltas)
            worst_ticks = max(worst_ticks, absolute_max)
            mismatches += 1
            if len(pair_examples) < limit_per_pair:
                pair_examples.append({
                    "pair": pair, "large_tf_label_utc": iso(labelled),
                    "compared_small_tf_start_utc": iso(origin),
                    "delta_quote_ticks_stored_minus_aggregated": dict(zip(_PRICE_FIELDS, deltas)),
                    "max_abs_delta_quote_ticks": absolute_max,
                })
        if mismatches:
            count_by_pair[pair] = mismatches
            examples.extend(pair_examples)
    return {"mismatches_by_pair": count_by_pair,
            "max_abs_delta_quote_ticks": round(worst_ticks, 3),
            "sample_count": len(examples), "examples": examples,
            "interpretation": "Сравнение закрытых OHLC, без указания верного источника"}


def _alignment(archive: dict, large_tf: str, small_tf: str,
               offsets: tuple[int, ...], max_windows: int) -> dict:
    """Compare complete timestamp grids, never fill missing hours or weekends."""
    step = timedelta(minutes=INTERVALS[small_tf][0])
    length = INTERVALS[large_tf][0] // INTERVALS[small_tf][0]
    result = {}
    for offset in offsets:
        complete = matches = 0
        labels = set()
        for pair in cfg.PAIRS:
            small = archive.get((pair, small_tf), {})
            large = sorted(archive.get((pair, large_tf), {}).items())[-max_windows:]
            for labelled, ohlc in large:
                origin = labelled + timedelta(hours=offset)
                sequence = [small.get(origin + i * step) for i in range(length)]
                if any(x is None for x in sequence):
                    continue
                complete += 1
                labels.add(labelled)
                if _match_ohlc(ohlc, sequence, pair):
                    matches += 1
        result[offset] = {"complete_windows": complete, "matching_windows": matches,
                          "distinct_label_times": len(labels)}
    # Prefer most exact matches, not a coincidental 100% on one short sample.
    ranked = sorted(result, key=lambda h: (result[h]["matching_windows"],
                                           result[h]["complete_windows"], -abs(h)), reverse=True)
    best = ranked[0] if ranked else 0
    best_data = result.get(best, {"complete_windows": 0, "matching_windows": 0, "distinct_label_times": 0})
    observed = best_data["complete_windows"] >= 3 and best_data["matching_windows"] >= 3
    observed = observed and best_data["matching_windows"] / best_data["complete_windows"] >= 0.8
    tie = any(h != best and result[h]["matching_windows"] == best_data["matching_windows"]
              for h in result)
    details_best = _mismatch_examples(archive, large_tf, small_tf, best, max_windows)
    details_zero = (details_best if best == 0 else
                    _mismatch_examples(archive, large_tf, small_tf, 0, max_windows))
    return {"large_tf": large_tf, "small_tf": small_tf,
            "mismatch_details_best_offset": details_best,
            "mismatch_details_zero_offset": details_zero,
            "label_offset_hours_for_best_match": best if observed and not tie else None,
            "offset_is_provider_timezone_proof": False,
            "multiple_equally_supported_offsets": bool(tie and observed),
            "sampling_caveat": "ONE_DISTINCT_PERIOD_PROVISIONAL" if best_data["distinct_label_times"] == 1 else "MULTIPLE_PERIODS" if best_data["distinct_label_times"] > 1 else "NO_COMPARABLE_PERIOD",
            "best": best_data, "label_at_zero_offset": result.get(0),
            "evaluated_offsets_hours": [min(offsets), max(offsets)],
            "caveat": "Сравнение готовых свечей; причина сдвига и время источника ещё не доказаны"}


_COMPARISONS = (
    # key, large TF, small TF, offsets (hours), last large bars compared
    ("D1_vs_H1", "D1", "H1", tuple(range(-8, 9)), 21),
    ("W1_vs_H1", "W1", "H1", tuple(range(-8, 9)), 4),
    ("H4_vs_H1", "H4", "H1", (0,), 50),
    ("H1_vs_M15", "H1", "M15", (0,), 90),
    ("M15_vs_M5", "M15", "M5", (0,), 300),
)


def _weekend_bar(opened: datetime, tf: str) -> bool:
    """Stage81: the live calendar (Fri 22:00 - Sun 21:00 UTC, D1 Sat/Sun labels).

    The old weekday() >= 5 rule flagged the normal Sunday 21:00+ reopen every
    week and missed the Friday 22:00-24:00 closure hours.
    """
    if not bool(getattr(cfg, "STAGE81_REPLAY_LIVE_WEEKEND_VIEW", True)):
        return opened.weekday() >= 5
    if tf == "D1":
        return opened.weekday() in (5, 6)
    if tf == "W1":
        return False
    # Only Friday evening .. Sunday can lie inside the closure.
    return (opened.weekday() >= 4
            and market_hours.inside_weekend_closure(opened, INTERVALS[tf][0]))


def _load_windows(db: sqlite3.Connection, archive: dict) -> None:
    """Stage81 (F81-1): read only the bars the MTF comparisons can touch.

    The old audit loaded the whole SQLite table into memory every six hours
    (about 660 MB peak for one year of the seven-pair, six-TF archive). Each
    comparison uses the newest ``max_windows`` large bars and the small bars
    inside their offset windows, so the result is identical.
    """
    def put(pair, tf, rows):
        target = archive.setdefault((pair, tf), {})
        for stamp, op, hi, lo, cl in rows:
            try:
                target[_parse_utc(stamp)] = (op, hi, lo, cl)
            except (ValueError, TypeError, OverflowError):
                continue

    for _, large_tf, small_tf, offsets, max_windows in _COMPARISONS:
        span = timedelta(minutes=INTERVALS[large_tf][0])
        for pair in cfg.PAIRS:
            large = db.execute(
                "SELECT opened_utc,open,high,low,close FROM candles WHERE pair=? AND tf=? "
                "ORDER BY opened_utc DESC LIMIT ?", (pair, large_tf, int(max_windows))).fetchall()
            put(pair, large_tf, large)
            labels = []
            for row in large:
                try:
                    labels.append(_parse_utc(row[0]))
                except (ValueError, TypeError, OverflowError):
                    continue
            if not labels:
                continue
            low = min(labels) + timedelta(hours=min(offsets))
            high = max(labels) + timedelta(hours=max(offsets)) + span
            put(pair, small_tf, db.execute(
                "SELECT opened_utc,open,high,low,close FROM candles WHERE pair=? AND tf=? "
                "AND opened_utc>=? AND opened_utc<?", (pair, small_tf, iso(low), iso(high))))


def audit(db_path: Path | str | None = None, *, as_of: datetime | None = None) -> dict:
    """Read-only scan of an existing SQLite file; never creates a database."""
    file = Path(db_path or db_default()).resolve()
    if not file.is_file():
        raise FileNotFoundError(f"OHLC файл отсутствует: {file.name}")

    archive: dict[tuple[str, str], dict] = {}
    h1_hours: dict[str, set] = {pair: set() for pair in cfg.PAIRS}
    sources = Counter()
    by_tf = Counter()
    weekend = Counter()
    weekend_moving = Counter()
    seen_late = Counter()
    weekend_examples = []
    weekend_per_pair = Counter()
    bad_time = Counter()
    total_rows = 0
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=5.0)) as db:
        db.execute("PRAGMA query_only=ON")
        # Stream the table: counters only, no OHLC kept for old rows.
        for pair, tf, stamp, op, hi, lo, cl, source, first_seen in db.execute(
                "SELECT pair,tf,opened_utc,open,high,low,close,source,first_seen_utc "
                "FROM candles ORDER BY pair,tf,opened_utc"):
            total_rows += 1
            if pair not in cfg.PAIRS or tf not in _AUDITED_TFS:
                continue
            by_tf[tf] += 1
            sources[str(source)] += 1
            try:
                opened = _parse_utc(stamp)
                seen_at = _parse_utc(first_seen)
            except (ValueError, TypeError, OverflowError):
                bad_time[tf] += 1
                continue
            if tf == "H1":
                h1_hours[pair].add(opened)
            # Calendar anomaly, NOT proof of fictitious prices.
            if _weekend_bar(opened, tf):
                weekend[tf] += 1
                if hi > lo:
                    weekend_moving[tf] += 1
                if tf == "H1" and weekend_per_pair[pair] < 2:
                    tick = 0.001 if pair.endswith("/JPY") else 0.00001
                    weekend_examples.append({"pair": pair, "opened_utc": iso(opened),
                                             "range_quote_ticks": round((hi - lo) / tick, 3),
                                             "source_label": str(source)})
                    weekend_per_pair[pair] += 1
            # Delayed first capture proves hindsight/backfill, not when the bot knew it.
            if seen_at > opened + timedelta(minutes=INTERVALS[tf][0] + 120):
                seen_late[tf] += 1
        _load_windows(db, archive)

    matched = sum(by_tf.values())
    ambiguous = sum(count for src, count in sources.items()
                    if src in _AMBIGUOUS_SOURCES or "CACHE" in src.upper())
    h1_stamps = [h1_hours[pair] for pair in cfg.PAIRS]
    all_stamps = set().union(*h1_stamps)
    common = set.intersection(*h1_stamps) if h1_stamps else set()
    gaps = {}
    for pair in cfg.PAIRS:
        hours = sorted(h1_hours[pair])
        gaps[pair] = sum((b - a) != timedelta(hours=1) for a, b in zip(hours, hours[1:]))

    comparisons = {key: _alignment(archive, large, small, offsets, windows)
                   for key, large, small, offsets, windows in _COMPARISONS}
    flags = []
    if any(weekend.get(tf, 0) for tf in ("H1", "M15", "M5")):
        flags.append("WEEKEND_INTRADAY_BARS_REQUIRE_SOURCE_CHECK")
    if any(comparisons[tf]["label_offset_hours_for_best_match"] not in (None, 0)
           for tf in ("D1_vs_H1", "W1_vs_H1")):
        flags.append("HIGH_TF_TIME_BASIS_DIFFERENCE")
    if ambiguous or matched != total_rows:
        flags.append("SOURCE_PROVENANCE_NOT_VERIFIABLE")
    if seen_late["H1"]:
        flags.append("H1_FIRST_CAPTURE_AFTER_BAR_CLOSE")
    if bad_time:
        flags.append("UNPARSEABLE_ARCHIVE_TIMESTAMPS")
    if len(common) != len(all_stamps):
        flags.append("H1_PAIR_TIMESTAMPS_NOT_SYNCHRONIZED")
    if sum(gaps.values()):
        flags.append("H1_CLOCK_GAPS_PRESENT")
    for key in ("H4_vs_H1", "H1_vs_M15", "M15_vs_M5"):
        aligned = comparisons[key]["label_at_zero_offset"] or {}
        if aligned.get("complete_windows", 0) >= 3 and aligned.get("matching_windows", 0) < aligned["complete_windows"]:
            flags.append(key.upper() + "_PRICE_DIFFERENCES")

    return {
        "schema": 1, "mode": "OBSERVE_ONLY", "trade_effect": False,
        "replay_quality_grade": "UNVERIFIED_NEEDS_SOURCE_AND_SESSION_CONFIRMATION",
        "independent_vendor_verification": False,
        "generated_utc": iso(as_of or datetime.now(timezone.utc)),
        "counts": {"total_rows": total_rows, "analyzed_rows": matched,
                   "by_tf": {tf: by_tf[tf] for tf in _AUDITED_TFS}},
        "source_provenance": {"labels": dict(sources), "ambiguous_rows": ambiguous,
                              "live_api_response_rows": sum(sources[x] for x in _DIRECT_API_SOURCES),
                              "live_cache_rows": sum(sources[x] for x in _CACHE_SOURCES),
                              "historical_api_backfill_rows": sources["Twelve Data"],
                              "csv_import_unverified_rows": sources["CSV_IMPORT_UNVERIFIED"],
                              "can_distinguish_api_from_cache_for_labeled_new_rows":
                                  bool(any(sources[x] for x in _DIRECT_API_SOURCES | _CACHE_SOURCES)),
                              "can_distinguish_api_from_cache": False,
                              "interpretation": "Новая метка различает транспорт API и кэш в момент первого сохранения, но не удостоверяет происхождение старой истории"},
        "weekend_open_utc": {tf: {"rows": weekend[tf], "nonflat_rows": weekend_moving[tf]}
                             for tf in _AUDITED_TFS},
        "weekend_h1_sample": weekend_examples,
        "late_first_capture_rows": {tf: seen_late[tf] for tf in _AUDITED_TFS},
        "h1_coverage": {"shared_open_times": len(common), "union_open_times": len(all_stamps),
                        "gaps_by_pair_including_weekends": gaps},
        "mtf_comparison": comparisons,
        "flags": flags,
        "notes": ["Выходные движения и MTF сдвиг НЕ доказывают фальсификацию источника.",
                  "Историческая цена подтверждает лишь движение задним числом, не данные в момент решения.",
                  "Ни одна свеча, торговый порог или сигнал этим анализом не изменяются."],
    }


def observe(*, db_path: Path | str | None = None, out_path: Path | None = None) -> dict:
    """Record a compact persistent JSON diagnostic, but never write into SQLite."""
    db_file = Path(db_path or db_default())
    report = audit(db_file)
    target = out_path or db_file.with_name("ohlc_quality_observe.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Проверка архивных OHLC, только чтение/OBSERVE_ONLY")
    ap.add_argument("--db", type=Path, default=db_default())
    args = ap.parse_args(argv)
    try:
        print(json.dumps(audit(args.db), ensure_ascii=False, indent=2))
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"OHLC_QUALITY_UNAVAILABLE: {type(exc).__name__}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
