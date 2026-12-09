"""Stage84 (round 26): CHoCH / CISD / MSS that happened INSIDE a time window.

After Stage53 (F53-2/3/4) the three detectors report an event only on the
FIRST closed bar through the level.  A caller that asks «is there a shift
now?» at the H1 close therefore sees an M15 CHoCH printed at :15 or :30 as
None: the answer depended on whether the break fell exactly on the last
closed M15 of the hour.  Order Block and Breaker Block require such a shift
after the zone reaction, and Layer 16 reports it as a fact.

This helper replays every closed bar of the window through the same engines
(past-only: each bar sees only bars up to itself), exactly like
amd_power_of_three._structure_in_window (Stage61, F61-6), and adds CISD.

Window rule: a bar belongs to the window when it CLOSES after ``start`` and
not later than ``end`` (``end=None`` = up to the newest closed bar).  An H1
whose close is the reaction close is therefore included, as before.

Opposition rule: an opposite CHoCH/MSS at or after the last aligned event
cancels the confirmation (the same moment counts as a conflict, as the old
multi-timeframe rule «H1/M15/M5 contradict → influence off» did).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging

import config as cfg
import choch
import cisd
import mss
from analysis import bar_close_utc, closed_candles

_MINUTES = {"H1": 60, "M15": 15, "M5": 5}
log = logging.getLogger(__name__)
_LOGGED_ERRORS: set[tuple[str, str]] = set()


@dataclass(frozen=True)
class ShiftEvent:
    name: str          # CHOCH | CISD | MSS
    timeframe: str
    alignment: int     # +1 for the wanted side, -1 against
    side: int          # absolute direction of the shift
    level: float
    closed_at: datetime
    displacement_atr: float


def parse_dt(value) -> datetime | None:
    if isinstance(value, datetime):
        d = value
    else:
        try:
            d = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo is not None else d


def enabled() -> bool:
    return bool(getattr(cfg, "STAGE84_STRUCTURE_SHIFT_WINDOW", True))


def _engines(names: tuple[str, ...]):
    out = []
    if "CHOCH" in names and getattr(cfg, "CHOCH_ENABLED", True):
        out.append(("CHOCH", choch._confirmed_choch, tuple(getattr(cfg, "CHOCH_TIMEFRAMES", ("H1", "M15", "M5")))))
    if "CISD" in names and getattr(cfg, "CISD_ENABLED", True):
        out.append(("CISD", cisd._detect, tuple(getattr(cfg, "CISD_TIMEFRAMES", ("H1", "M15", "M5")))))
    if "MSS" in names and getattr(cfg, "MSS_ENABLED", True):
        out.append(("MSS", mss._confirmed_mss, tuple(getattr(cfg, "MSS_TIMEFRAMES", ("H1", "M15", "M5")))))
    return out


def events_in_window(by_tf: dict, start, end, wanted: int,
                     names: tuple[str, ...] = ("CHOCH", "CISD", "MSS"),
                     timeframes: tuple[str, ...] = ("H1", "M15", "M5")) -> list[ShiftEvent]:
    """Every shift event whose bar closed in (start, end], oldest first."""
    if wanted not in (-1, 1):
        return []
    start_dt = parse_dt(start)
    end_dt = parse_dt(end) if end is not None else None
    if start_dt is None:
        return []
    engines = _engines(tuple(names))
    events: list[ShiftEvent] = []
    for tf, mins in _MINUTES.items():
        if tf not in timeframes or not any(tf in tfs for _, _, tfs in engines):
            continue
        bars = closed_candles((by_tf or {}).get(tf) or [], mins)
        if not bars:
            continue
        for k in range(len(bars) - 1, -1, -1):
            opened = parse_dt(bars[k].dt)
            if opened is None:
                continue
            closed = bar_close_utc(opened, mins)
            if closed <= start_dt:
                break
            if end_dt is not None and closed > end_dt:
                continue
            sub = {tf: bars[:k + 1]}
            for name, engine, tfs in engines:
                if tf not in tfs:
                    continue
                try:
                    ctx = engine(sub, tf, wanted)
                except Exception as exc:
                    # Stage89: a failing engine silently removed the shift and
                    # OB/Breaker then never confirmed.  Still fail-closed, but
                    # leave one log line per engine and error type.
                    key = (name, type(exc).__name__)
                    if key not in _LOGGED_ERRORS:
                        _LOGGED_ERRORS.add(key)
                        log.exception("STRUCTURE_SHIFT_ENGINE_FAILED engine=%s tf=%s", name, tf)
                    ctx = None
                if ctx is None or int(getattr(ctx, "alignment", 0) or 0) == 0:
                    continue
                al = int(ctx.alignment)
                side = int(getattr(ctx, "side", 0) or (wanted if al > 0 else -wanted))
                events.append(ShiftEvent(name, tf, al, side, float(getattr(ctx, "level", 0.0) or 0.0),
                                         closed, float(getattr(ctx, "displacement_atr", 0.0) or 0.0)))
    events.sort(key=lambda e: (e.closed_at, {"H1": 0, "M15": 1, "M5": 2}.get(e.timeframe, 3)))
    return events


def confirmation(events: list[ShiftEvent]) -> tuple[list[str], bool]:
    """(aligned engine names in order, opposed) — opposed cancels the confirmation."""
    aligned = [e for e in events if e.alignment > 0]
    if not aligned:
        return [], any(e.alignment < 0 for e in events)
    last = max(e.closed_at for e in aligned)
    opposed = any(e.alignment < 0 and e.closed_at >= last for e in events)
    names: list[str] = []
    for e in aligned:
        if e.name not in names:
            names.append(e.name)
    return names, opposed


def confirmed_after(by_tf: dict, start, end, wanted: int) -> tuple[list[str], list[ShiftEvent]]:
    """Aligned structure family names (empty when none or cancelled) + raw events."""
    events = events_in_window(by_tf, start, end, wanted)
    names, opposed = confirmation(events)
    return ([] if opposed else names), events


def h1_window_start(by_tf: dict) -> datetime | None:
    """Open of the newest closed H1 — the window Layer 16 reports on."""
    h1 = closed_candles((by_tf or {}).get("H1") or [], 60)
    if not h1:
        return None
    return parse_dt(h1[-1].dt)


def opposing_shift(by_tf: dict, wanted: int,
                   timeframes: tuple[str, ...] = ("H1", "M15")) -> tuple[str, list[ShiftEvent]]:
    """Stage84 (C84-1): Master penalty source — «MSS» / «CHOCH» / «».

    Window: since the newest closed H1 opened, H1 + M15 only (decision of
    09.12.2026: M5 gives 12 chances an hour, mostly noise).  An opposite
    shift counts only when no aligned CHoCH/MSS closed after it.
    """
    start = h1_window_start(by_tf)
    if start is None or wanted not in (-1, 1):
        return "", []
    events = events_in_window(by_tf, start, None, wanted, names=("CHOCH", "MSS"), timeframes=timeframes)
    last_aligned = max((e.closed_at for e in events if e.alignment > 0), default=None)
    live = [e for e in events if e.alignment < 0 and (last_aligned is None or e.closed_at >= last_aligned)]
    if any(e.name == "MSS" for e in live):
        return "MSS", events
    if any(e.name == "CHOCH" for e in live):
        return "CHOCH", events
    return "", events
