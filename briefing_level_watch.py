"""Наблюдение за замороженными зонами Levels, опубликованными в брифинге.

Информационный канал. Не входит в очередь сигналов, Master/Killer/Nav и не
меняет историю событий Levels. Только полностью закрытые ПОСЛЕ публикации H1.
SQLite на постоянном STATE_DIR сохраняет исходные зоны и защищает от повторов.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import config as cfg
import levels
from analysis import atr, closed_candles

log = logging.getLogger("fxbot.briefing_level_watch")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(raw: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError, OverflowError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def db_path() -> Path:
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "briefing_level_watch.sqlite3"


def _open(path: Path | None = None) -> sqlite3.Connection:
    dest = Path(path) if path is not None else db_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(dest), timeout=8)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=8000")
    conn.execute("""CREATE TABLE IF NOT EXISTS watched (
        id TEXT PRIMARY KEY, session TEXT NOT NULL, symbol TEXT NOT NULL,
        label TEXT NOT NULL, kind TEXT NOT NULL, low REAL NOT NULL, high REAL NOT NULL,
        as_of_h1 TEXT NOT NULL, published_at TEXT NOT NULL, expires_at TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1, last_h1 TEXT NOT NULL DEFAULT '',
        contacts INTEGER NOT NULL DEFAULT 0, in_contact INTEGER NOT NULL DEFAULT 0,
        last_contact_h1 TEXT NOT NULL DEFAULT '', pending_wick TEXT NOT NULL DEFAULT '',
        candidate_h1 TEXT NOT NULL DEFAULT '', break_h1 TEXT NOT NULL DEFAULT '',
        break_confirmed INTEGER NOT NULL DEFAULT 0, role_confirmed INTEGER NOT NULL DEFAULT 0,
        lifecycle TEXT NOT NULL DEFAULT '', tfs TEXT NOT NULL DEFAULT '',
        candidate_crossed INTEGER NOT NULL DEFAULT 0, hold_reported INTEGER NOT NULL DEFAULT 0
    )""")
    # Railway keeps the same SQLite database across deploys; do not lose journals.
    columns = {row[1] for row in conn.execute('PRAGMA table_info(watched)')}
    if 'candidate_crossed' not in columns:
        conn.execute('ALTER TABLE watched ADD COLUMN candidate_crossed INTEGER NOT NULL DEFAULT 0')
    if 'hold_reported' not in columns:
        conn.execute('ALTER TABLE watched ADD COLUMN hold_reported INTEGER NOT NULL DEFAULT 0')
    conn.execute("""CREATE TABLE IF NOT EXISTS watch_events (
        id TEXT PRIMARY KEY, watch_id TEXT NOT NULL, symbol TEXT NOT NULL,
        h1 TEXT NOT NULL, event TEXT NOT NULL, report TEXT NOT NULL,
        created_at TEXT NOT NULL, sent_at TEXT NOT NULL DEFAULT '',
        claimed_until TEXT NOT NULL DEFAULT ''
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS watch_events_pending ON watch_events(sent_at, claimed_until, h1)")
    conn.execute("CREATE INDEX IF NOT EXISTS watched_pair ON watched(symbol, active)")
    return conn


def register_briefing(session: str, symbol: str, snapshot: dict,
                      *, published_at: datetime | None = None,
                      path: Path | None = None) -> int:
    """Freeze a pair's S1/S2/R1/R2 once per session AFTER successful delivery.

    Later revisions do not silently replace the actual zones already published.
    The first successfully delivered briefing for that session is canonical.
    """
    info = snapshot or {}
    opened = _parse_dt(info.get("as_of_h1") or "")
    now = published_at or _now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    if not opened or opened + timedelta(hours=1) > now:
        return 0
    records = []
    for kind, key in (("support", "supports"), ("resistance", "resistances"), ("current", "current_zones")):
        for row in list(info.get(key) or [])[:2 if kind != "current" else 1]:
            try:
                low, high = float(row["low"]), float(row["high"])
                if not (math.isfinite(low) and math.isfinite(high) and 0 < low <= high):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            label = str(row.get("label") or "")
            if not label or (kind == "support" and not label.startswith("S")) or (kind == "resistance" and not label.startswith("R")):
                continue
            if kind == "current" and not label.startswith("Z"):
                continue
            if row.get("state") in ("пробита", "недействительна"):
                continue
            ident = hashlib.sha256(f"{session}|{symbol}|{kind}|{low:.7f}|{high:.7f}".encode()).hexdigest()[:24]
            try:
                current = float(info.get("current_price"))
            except (ValueError, TypeError):
                current = float("nan")
            initially_inside = int(kind == "current" and math.isfinite(current) and low <= current <= high)
            records.append((ident, label, kind, low, high, str(row.get("status") or ""), str(row.get("tfs_text") or ""), initially_inside))
    if not records or not session or not symbol:
        return 0
    expiry = now + timedelta(hours=max(3, min(48, int(getattr(cfg, "BRIEF_LEVEL_WATCH_HOURS", 18)))))
    inserted = 0
    with _open(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Existing session is immutable; keep the original published geometry.
        exists = conn.execute("SELECT 1 FROM watched WHERE session=? AND symbol=? LIMIT 1", (session, symbol)).fetchone()
        if exists:
            return 0
        # Do not send a second stream for stale zones from an earlier briefing.
        conn.execute("UPDATE watched SET active=0 WHERE symbol=? AND active=1", (symbol,))
        for ident, label, kind, low, high, lifecycle, tfs, initially_inside in records:
            cur = conn.execute("""INSERT OR IGNORE INTO watched
                (id, session, symbol, label, kind, low, high, as_of_h1, published_at, expires_at, lifecycle, tfs, in_contact)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (ident, session, symbol, label, kind, low, high, _stamp(opened), _stamp(now), _stamp(expiry), lifecycle, tfs, initially_inside))
            inserted += max(0, cur.rowcount)
        # Keep finite history, never delete not-yet-delivered reports.
        cutoff = _stamp(now - timedelta(days=30))
        conn.execute("DELETE FROM watch_events WHERE sent_at!='' AND created_at<?", (cutoff,))
        conn.execute("DELETE FROM watched WHERE active=0 AND published_at<?", (cutoff,))
    return inserted


def _valid_bars(by_tf: dict, now: datetime):
    # Use the same raw H1 values as the signal engine, not a substitute M15 series.
    bars = closed_candles((by_tf or {}).get("H1") or [], 60)
    seen = set()
    out = []
    for candle in bars:
        opened = _parse_dt(getattr(candle, "dt", ""))
        if opened is None or opened in seen or opened + timedelta(hours=1) > now:
            continue
        try:
            values = [float(getattr(candle, k)) for k in ("open", "high", "low", "close")]
        except (ValueError, TypeError, AttributeError):
            continue
        if not all(math.isfinite(v) and v > 0 for v in values):
            continue
        if values[1] < max(values[0], values[3]) or values[2] > min(values[0], values[3]):
            continue
        seen.add(opened)
        out.append((opened, candle))
    return sorted(out, key=lambda x: x[0])


def _watch_event(conn, state, opened: datetime, key: str, title: str, comment: str,
                 candle, published: str) -> None:
    pair = state["symbol"]
    label = state["label"]
    kind = "поддержка" if state["kind"] == "support" else ("сопротивление" if state["kind"] == "resistance" else "текущая зона")
    price = levels.fmt_price
    event_id = hashlib.sha256(f"{state['id']}|{_stamp(opened)}|{key}".encode()).hexdigest()[:30]
    header = f"📍 LEVELS · СОПРОВОЖДЕНИЕ БРИФИНГА · {pair}"
    report = "\n".join((header, f"{label} · {kind} · {price(pair, state['low'])}–{price(pair, state['high'])}",
                       f"H1 закрыта: {levels.candle_close_time(getattr(candle, 'dt', ''), 'H1')}",
                       f"Событие: {title}", comment,
                       f"Уровень зафиксирован при брифинге: {published} (UTC)",
                       "OBSERVE_ONLY · не новый торговый сигнал · порядок касаний внутри H1 неизвестен"))
    conn.execute("""INSERT OR IGNORE INTO watch_events
        (id, watch_id, symbol, h1, event, report, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (event_id, state["id"], pair, _stamp(opened), key, report, _stamp(_now())))


def _update_one(conn, state, bars, *, now: datetime) -> int:
    origin = _parse_dt(state["published_at"])
    anchor = _parse_dt(state["as_of_h1"])
    last = _parse_dt(state["last_h1"]) if state["last_h1"] else None
    if origin is None or anchor is None:
        return 0
    zone = SimpleNamespace(symbol=state["symbol"], low=state["low"], high=state["high"],
                           width=max(state["high"] - state["low"], 1e-8))
    contact_count = int(state["contacts"])
    in_contact = bool(state["in_contact"])
    last_contact = _parse_dt(state["last_contact_h1"]) if state["last_contact_h1"] else None
    pending_wick = state["pending_wick"]
    candidate = _parse_dt(state["candidate_h1"]) if state["candidate_h1"] else None
    candidate_crossed = bool(state.get('candidate_crossed', 0))
    hold_reported = bool(state.get('hold_reported', 0))
    broken = bool(state["break_confirmed"])
    break_h1 = _parse_dt(state["break_h1"]) if state["break_h1"] else None
    role = bool(state["role_confirmed"])
    processed = 0
    # Genuine post-publication candles only, starting at their OPEN time.
    for idx, (opened, candle) in enumerate(bars):
        if opened < origin or opened <= anchor or (last is not None and opened <= last):
            continue
        if opened > now or opened + timedelta(hours=1) > now:
            continue
        processed += 1
        last = opened
        low, high = float(state["low"]), float(state["high"])
        touched = candle.high >= low and candle.low <= high
        av = float(atr([c for _, c in bars[max(0, idx-14):idx+1]], 14) or 0) if idx >= 3 else 0.0
        buffer = levels.breakout_buffer(zone, av) if av > 0 else max(zone.width * .20, levels.estimated_spread_price(state["symbol"]))
        down_break = candle.close < low - buffer and candle.close < candle.open
        up_break = candle.close > high + buffer and candle.close > candle.open
        # Stage77: the second H1 confirms by its CLOSE beyond the zone (+buffer)
        # whatever its body colour - the card says "две закрытые H1 за зоной".
        # The first crossing H1 still needs a directional body.
        close_confirm = bool(getattr(cfg, "STAGE77_LEVEL_WATCH_CLOSE_CONFIRM", True))
        if state["kind"] == "support":
            crossed = down_break
            confirm = (candle.close < low - buffer) if close_confirm else down_break
            piercing = candle.low < low and candle.close >= low
            recovered = candle.close > high
            holding_role = candle.close < low
        elif state["kind"] == "resistance":
            crossed = up_break
            confirm = (candle.close > high + buffer) if close_confirm else up_break
            piercing = candle.high > high and candle.close <= high
            recovered = candle.close < low
            holding_role = candle.close > high
        else:
            # Z1 is monitored for contacts only; direction cannot be assumed.
            crossed = piercing = recovered = holding_role = confirm = False
        event = None
        if not broken and candidate is not None:
            if close_confirm and confirm and opened - candidate > timedelta(hours=1):
                # Data gap: re-arm from this bar (the crossing memory is kept).
                candidate = None
            elif confirm and opened - candidate == timedelta(hours=1):
                if candidate_crossed:
                    broken, break_h1, hold_reported = True, opened, False
                    event = ("break", "Подтверждённый новый пробой: две закрытые H1 за зоной",
                             "Зафиксировано пересечение опубликованной границы и два последовательных закрытия.")
                elif not hold_reported:
                    hold_reported = True
                    direction_text = ('ниже поддержки' if state['kind'] == 'support' else 'выше сопротивления')
                    event = ("hold", f"Удержание цены {direction_text}: две закрытые H1",
                             "Цена оставалась за зоной; нового пересечения после брифинга не установлено.")
                candidate, candidate_crossed = None, False
            elif not confirm and opened > candidate:
                # A non-directional candle still outside the zone is NOT a return.
                back_to_zone = low <= candle.close <= high
                back_to_origin = ((state['kind'] == 'support' and candle.close > high)
                                  or (state['kind'] == 'resistance' and candle.close < low))
                candidate = None
                if back_to_zone or back_to_origin:
                    # A failed new-break attempt requires a documented crossing.
                    # Leaving an old hold is a different observable event.
                    if candidate_crossed:
                        title = ('Неудачный пробой: H1 вернулась внутрь зоны' if back_to_zone
                                 else 'Неудачный пробой: H1 вернулась на исходную сторону зоны')
                        event = ("false_break", title,
                                 "Возврат подтверждён ценой закрытия H1, а не прекращением импульса.")
                    elif hold_reported:
                        title = ('Возврат в зону после удержания' if back_to_zone
                                 else 'Возврат на исходную сторону после удержания')
                        event = ("hold_end", title,
                                 "Ранее удерживалась цена за зоной, но нового пробоя не фиксировалось.")
                    hold_reported = False
                    candidate_crossed = False
                elif not close_confirm:
                    candidate_crossed = False
                # else (Stage77): still beyond the zone without a confirming
                # close - the post-briefing crossing stays remembered, the next
                # crossing H1 is not reported as a mere "hold".
        if broken and break_h1 is not None and opened > break_h1:
            if touched and holding_role and not role:
                role = True
                event = ("role", "Ретест зоны и подтверждение новой роли",
                         "После предыдущего пробоя H1 коснулась зоны и закрылась со стороны пробоя.")
            elif (state["kind"] == "support" and candle.close > high) or (state["kind"] == "resistance" and candle.close < low):
                # Failed breakdown/breakout: never keep reporting the old role.
                broken, role, candidate, break_h1 = False, False, None, None
                candidate_crossed, hold_reported = False, False
                event = ("failed_break", "Возврат за пробитую зону",
                         "Предыдущий подтверждённый пробой больше нельзя считать действующим.")
        if pending_wick and opened > (_parse_dt(pending_wick) or opened):
            if recovered and not broken and event is None:
                event = ("false_wick", "Ложный прокол: закрытие подтвердило возврат",
                         "Прокол был зафиксирован ранее; новое закрытие осталось по исходную сторону зоны.")
            pending_wick = ""
        if (close_confirm and not broken and candidate is None and candidate_crossed
                and state["kind"] in ("support", "resistance")
                and ((low <= candle.close <= high)
                     or (state["kind"] == "support" and candle.close > high)
                     or (state["kind"] == "resistance" and candle.close < low))):
            # Back in the zone / on the original side: the remembered crossing
            # is over; a new break needs its own crossing again.
            candidate_crossed = False
        if not broken and not candidate and crossed:
            candidate = opened
            # A new breakout needs a preceding H1 close on the original side.
            previous = bars[idx - 1] if idx > 0 else None
            contiguous = previous is not None and previous[0] + timedelta(hours=1) == opened
            previous_close = float(previous[1].close) if contiguous else None
            carried = candidate_crossed if close_confirm else False
            candidate_crossed = carried or bool(previous_close is not None and (
                (state['kind'] == 'support' and previous_close >= low) or
                (state['kind'] == 'resistance' and previous_close <= high)))
            # First close beyond is not independently a confirmed breakout.
        if not broken and piercing and not pending_wick and event is None:
            pending_wick = _stamp(opened)
            if event is None:
                event = ("wick", "Прокол уровня тенью закрытой H1",
                         "Цена выходила за границу, но закрылась внутри либо по исходную сторону зоны. Следим за подтверждением.")
        first_touch = touched and not in_contact and (last_contact is None or opened - last_contact >= timedelta(hours=2))
        if first_touch:
            contact_count += 1
            last_contact = opened
            if event is None and not broken and not crossed:
                if contact_count == 1:
                    event = ("touch1", "Первое касание после брифинга", "Закрытая H1 пересекла опубликованную ценовую область.")
                elif contact_count == 2:
                    event = ("touch2", "Второе независимое касание после брифинга", "Между касаниями был выход из зоны; это не повтор одного и того же бара.")
        in_contact = touched
        if event is not None:
            _watch_event(conn, state, opened, *event, candle, state["published_at"])
    if processed:
        conn.execute("""UPDATE watched SET last_h1=?, contacts=?, in_contact=?, last_contact_h1=?,
            pending_wick=?, candidate_h1=?, break_h1=?, break_confirmed=?, role_confirmed=?,
            candidate_crossed=?, hold_reported=? WHERE id=?""",
            (_stamp(last), contact_count, int(in_contact), _stamp(last_contact) if last_contact else "",
             pending_wick, _stamp(candidate) if candidate else "", _stamp(break_h1) if break_h1 else "",
             int(broken), int(role), int(candidate_crossed), int(hold_reported), state["id"]))
    return processed


def observe_market(market: dict, *, now: datetime | None = None, path: Path | None = None,
                   settle_minutes: int = 0) -> int:
    """Replays only post-publication H1, with optional vendor-settlement delay."""
    now = now or _now()
    settled_cutoff = now - timedelta(minutes=max(0, min(30, int(settle_minutes))))
    updated = 0
    with _open(path) as conn:
        tracked = conn.execute("SELECT * FROM watched WHERE active=1 AND expires_at>? ORDER BY symbol, published_at", (_stamp(now),)).fetchall()
        for item in tracked:
            symbol = item["symbol"]
            series = _valid_bars((market or {}).get(symbol) or {}, settled_cutoff)
            if not series:
                continue
            updated += _update_one(conn, dict(item), series, now=settled_cutoff)
        conn.execute("UPDATE watched SET active=0 WHERE active=1 AND expires_at<=?", (_stamp(now),))
    return updated


def claim_reports(*, path: Path | None = None, now: datetime | None = None, limit: int = 5) -> list[dict]:
    """Claim reports atomically so concurrent schedulers don't double-send."""
    now = now or _now()
    items = []
    with _open(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("""SELECT id, report, symbol, h1 FROM watch_events
            WHERE sent_at='' AND (claimed_until='' OR claimed_until<=?)
            ORDER BY h1, created_at LIMIT ?""", (_stamp(now), max(1, min(int(limit), 8)))).fetchall()
        hold = _stamp(now + timedelta(minutes=10))
        for row in rows:
            conn.execute("UPDATE watch_events SET claimed_until=? WHERE id=? AND sent_at=''", (hold, row["id"]))
            items.append(dict(row))
    return items


def ack_report(event_id: str, *, path: Path | None = None, sent: bool = True) -> None:
    with _open(path) as conn:
        if sent:
            conn.execute("UPDATE watch_events SET sent_at=?, claimed_until='' WHERE id=?", (_stamp(_now()), event_id))
        else:
            conn.execute("UPDATE watch_events SET claimed_until='' WHERE id=? AND sent_at=''", (event_id,))


def claim_short_digests(*, path: Path | None = None, now: datetime | None = None,
                        limit: int = 5) -> list[dict]:
    """One compact cross-pair digest per closed H1 (split only for Telegram size).

    Lease/ACK is still per original event ID: a partially delivered batch only
    acknowledges successfully sent chunks, so Telegram errors are retriable.
    """
    now = now or _now()
    max_chunks = max(1, min(7, int(limit)))
    with _open(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cutoff = _stamp(now - timedelta(hours=30))
        conn.execute("UPDATE watch_events SET sent_at='expired' WHERE sent_at='' AND h1<?", (cutoff,))
        rows = conn.execute("""SELECT id, watch_id, symbol, h1, event, report
            FROM watch_events WHERE sent_at='' AND (claimed_until='' OR claimed_until<=?)
            ORDER BY h1, symbol, created_at LIMIT 100""", (_stamp(now),)).fetchall()
        if not rows:
            return []
        # Do not merge distinct closing H1s; process oldest first, remaining next scan.
        h1 = rows[0]['h1']
        closed = _parse_dt(h1)
        if closed is None:
            return []
        heading = ("📍 LEVELS · СОПРОВОЖДЕНИЕ БРИФИНГА\n"
                   f"Закрытая H1: {(closed + timedelta(hours=1)).strftime('%d.%m.%Y %H:%M')} UTC")
        footer = "OBSERVE_ONLY · исходные зоны брифинга · не торговый сигнал"
        hold = _stamp(now + timedelta(minutes=10))
        out = []
        lines = [heading]
        ids = []
        last_symbol = None

        def flush():
            nonlocal lines, ids, last_symbol
            if ids:
                out.append({'ids': ids, 'symbol': 'ALL', 'h1': h1,
                            'report': '\n'.join(lines + [footer])})
            lines, ids, last_symbol = [heading], [], None

        for row in rows:
            if row['h1'] != h1:
                break
            body = row['report'].splitlines()
            source = next((v for v in body if v.startswith(('S1 ', 'S2 ', 'R1 ', 'R2 ', 'Z1 '))), '')
            event = next((v.removeprefix('Событие: ') for v in body if v.startswith('Событие: ')), row['event'])
            published_line = next((v for v in body if v.startswith('Уровень зафиксирован при брифинге:')), '')
            origin_text = published_line.removeprefix('Уровень зафиксирован при брифинге: ').strip()
            compact_source = f" · исходный брифинг {origin_text}" if origin_text else ''
            newlines = ([row['symbol']] if row['symbol'] != last_symbol else []) + [f"• {source} · {event}{compact_source}"]
            prospective = '\n'.join(lines + newlines + [footer])
            if ids and len(prospective) > 3500:
                flush()
                if len(out) >= max_chunks:
                    break
                newlines = [row['symbol'], f"• {source} · {event}{compact_source}"]
            lines.extend(newlines)
            last_symbol = row['symbol']
            ids.append(row['id'])
            conn.execute("UPDATE watch_events SET claimed_until=? WHERE id=? AND sent_at=''", (hold, row['id']))
        if len(out) < max_chunks:
            flush()
        return out


def ack_digest(ids: list[str], *, path: Path | None = None, sent: bool = True) -> None:
    """Ack all events of a delivered single-chat digest, or release the lease."""
    if not ids:
        return
    with _open(path) as conn:
        for event_id in ids:
            if sent:
                conn.execute("UPDATE watch_events SET sent_at=?, claimed_until='' WHERE id=?",
                             (_stamp(_now()), event_id))
            else:
                conn.execute("UPDATE watch_events SET claimed_until='' WHERE id=? AND sent_at=''", (event_id,))


# ── Stage91 · отдельная карточка Levels на каждую пару + картинка + направление ──
# Только отображение и доставка. Логика касаний/пробоев выше не меняется;
# лизинг и ACK по исходным event ID те же, что у общего дайджеста.

_KIND_RU = {"support": "поддержка", "resistance": "сопротивление", "current": "текущая зона"}


def event_direction(kind: str, event: str, title: str = "") -> tuple[int, str]:
    """What a watch event means for the next move: (vote, short Russian reading).

    vote > 0 → upward (ЛОНГ), < 0 → downward (ШОРТ), 0 → no side. Weights:
    a touch or wick is only a test (±1), a confirmed break / failed break /
    new role is structural (±2). The current zone Z1 never gets a side.
    """
    up = kind == "support"   # side that a HOLD of this zone favours
    sign = 1 if up else -1
    if kind == "current":
        return 0, "цена в текущей зоне — направление покажет выход из неё"
    if event in ("touch1", "touch2"):
        return sign, ("цена у поддержки: ждём отскок вверх" if up else "цена у сопротивления: ждём отбой вниз")
    if event in ("wick", "false_wick"):
        return sign, ("прокол вниз не удержался — покупатели защищают уровень" if up
                      else "прокол вверх не удержался — продавцы защищают уровень")
    if event == "break":
        return -2 * sign, ("поддержка пробита вниз: две H1 закрылись ниже" if up
                           else "сопротивление пробито вверх: две H1 закрылись выше")
    if event == "hold":
        return -sign, ("цена держится ниже поддержки" if up else "цена держится выше сопротивления")
    if event == "false_break":
        return 2 * sign, ("ложный пробой вниз: цена вернулась" if up else "ложный пробой вверх: цена вернулась")
    if event == "hold_end":
        if "в зону" in (title or ""):
            return 0, "цена вернулась в зону: давление ослабло, сторона не выбрана"
        return sign, ("цена вернулась выше поддержки" if up else "цена вернулась ниже сопротивления")
    if event == "role":
        return -2 * sign, ("бывшая поддержка стала сопротивлением" if up
                           else "бывшее сопротивление стало поддержкой")
    if event == "failed_break":
        return sign, ("пробой вниз отменён: цена снова выше зоны" if up
                      else "пробой вверх отменён: цена снова ниже зоны")
    return 0, ""


def _h1_bias(by_tf: dict) -> int:
    try:
        from analysis import analyze_tf
        bars = closed_candles((by_tf or {}).get("H1") or [], 60)
        view = analyze_tf("H1", "Час", bars[-200:])
        return int(view.bias) if view else 0
    except Exception:
        log.exception("STAGE91_H1_BIAS_FAILED")
        return 0


def _pips(symbol: str, delta: float) -> float:
    return delta / (0.01 if "JPY" in symbol else 0.0001)


def pair_outlook(symbol: str, events: list[dict], zones: list[dict], by_tf: dict) -> dict:
    """Recalculated next direction for one pair after this H1.

    score = sum of event votes + H1 structure bias (±1). The target is the
    next published zone in that direction; the invalidation is the far edge
    of the zone price is in, else of the nearest zone on the opposite side.
    Without a side: «выше X → ЛОНГ, ниже Y → ШОРТ».
    """
    bars = closed_candles((by_tf or {}).get("H1") or [], 60)
    price = float(bars[-1].close) if bars else None
    votes = sum(int(e.get("vote", 0)) for e in events)
    bias = _h1_bias(by_tf)
    score = votes + bias
    side = "LONG" if score > 0 else ("SHORT" if score < 0 else None)
    out = {"price": price, "votes": votes, "h1_bias": bias, "score": score, "side": side,
           "target": None, "invalid": None, "above": None, "below": None,
           "break_up": None, "break_down": None}
    if price is None:
        return out
    above = sorted((z for z in zones if z["low"] > price), key=lambda z: z["low"])
    below = sorted((z for z in zones if z["high"] < price), key=lambda z: -z["high"])
    inside = [z for z in zones if z["low"] <= price <= z["high"]]
    out["above"] = above[0] if above else None
    out["below"] = below[0] if below else None
    if side == "LONG":
        out["target"] = above[0] if above else None
        ref = inside[0] if inside else (below[0] if below else None)
        out["invalid"] = ref["low"] if ref else None
    elif side == "SHORT":
        out["target"] = below[0] if below else None
        ref = inside[0] if inside else (above[0] if above else None)
        out["invalid"] = ref["high"] if ref else None
    else:
        ref = inside[0] if inside else None
        out["break_up"] = ref["high"] if ref else (above[0]["low"] if above else None)
        out["break_down"] = ref["low"] if ref else (below[0]["high"] if below else None)
    return out


def _lower_first(text: str) -> str:
    text = str(text or "")
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


def format_pair_card(symbol: str, h1_open: datetime, events: list[dict], outlook: dict,
                     published: str = "") -> str:
    price = levels.fmt_price
    closed = h1_open + timedelta(hours=1)
    try:
        from zoneinfo import ZoneInfo
        local = closed.astimezone(ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam")))
        when = f"{local:%d.%m %H:%M} Амстердам"
    except Exception:
        when = f"{closed:%d.%m %H:%M} UTC"
    side = outlook.get("side")
    head_icon = "🟢" if side == "LONG" else ("🔴" if side == "SHORT" else "🟡")
    side_ru = "ЛОНГ" if side == "LONG" else ("ШОРТ" if side == "SHORT" else "НЕЙТРАЛЬНО")
    lines = [f"📍 LEVELS · {symbol} · {head_icon} {side_ru}", f"Закрытая H1: {when}"]
    if outlook.get("price") is not None:
        lines.append(f"Цена: {price(symbol, outlook['price'])}")
    lines.append("")
    for e in events:
        icon = "🟢" if e["vote"] > 0 else ("🔴" if e["vote"] < 0 else "🟡")
        lines.append(f"{icon} {e['label']} {_KIND_RU.get(e['kind'], e['kind'])} "
                     f"{price(symbol, e['low'])}–{price(symbol, e['high'])}: {_lower_first(e['title'])}")
        if e.get("reading"):
            lines.append(f"→ {e['reading']}")
    lines.append("")
    p = outlook.get("price")
    if side in ("LONG", "SHORT"):
        word = "вверх" if side == "LONG" else "вниз"
        lines.append(f"Направление дальше: {head_icon} {side_ru} ({word})")
        target = outlook.get("target")
        if target and p is not None:
            edge = target["low"] if side == "LONG" else target["high"]
            lines.append(f"Цель: {target['label']} {price(symbol, edge)} ({abs(_pips(symbol, edge - p)):.0f} п.)")
        else:
            lines.append("Цель: следующей зоны брифинга в эту сторону нет")
        if outlook.get("invalid") is not None:
            lim = "ниже" if side == "LONG" else "выше"
            lines.append(f"Отмена: закрытие H1 {lim} {price(symbol, outlook['invalid'])}")
    else:
        lines.append("Направление дальше: 🟡 НЕЙТРАЛЬНО · сигналы уравновешены")
        up, down = outlook.get("break_up"), outlook.get("break_down")
        cond = []
        if up is not None:
            cond.append(f"закрытие H1 выше {price(symbol, up)} → 🟢 ЛОНГ")
        if down is not None:
            cond.append(f"ниже {price(symbol, down)} → 🔴 ШОРТ")
        if cond:
            lines.append("Ждём: " + "; ".join(cond))
    h1_word = {1: "вверх", -1: "вниз"}.get(outlook.get("h1_bias"), "без направления")
    lines.append(f"Расчёт: события уровней {outlook.get('votes', 0):+d} · структура H1 {h1_word}")
    if published:
        lines.append(f"Зоны из брифинга {published}")
    lines.append("Наблюдение по уровням брифинга, не торговый сигнал.")
    return "\n".join(lines)


def _card_fonts():
    from PIL import ImageFont
    path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    try:
        return ImageFont.truetype(path, 22), ImageFont.truetype(path, 16)
    except OSError:
        try:
            return ImageFont.load_default(size=22), ImageFont.load_default(size=16)
        except TypeError:  # Pillow < 10.1
            default = ImageFont.load_default()
            return default, default



def _white_pair_card(symbol, bars, zones, events, outlook, h1_open):
    import white_card
    side = outlook.get("side")
    p = float(bars[-1].close)
    prices = [v for b in bars for v in (b.low, b.high)]
    lo_, hi_ = min(prices), max(prices)
    cols = {"support": white_card.GREEN_T, "resistance": white_card.RED_T, "current": white_card.AMBER_T}
    hit = {e["watch_id"] for e in events}
    zs = []
    for z in zones:
        if z["low"] < hi_ * 1.03 and z["high"] > lo_ * 0.97:
            zs.append({"low": z["low"], "high": z["high"], "color": cols.get(z["kind"], "#8a8a8a"),
                       "label": f"{z['label']}{' · событие' if z['id'] in hit else ''}"})
    n = len(bars)
    ev = next((i for i, b in enumerate(bars) if _parse_dt(b.dt) == h1_open), None)
    vlines = [{"index": ev, "color": white_card.INK, "label": "событие H1"}] if ev is not None else []
    legs, dots, lines = [], [], []
    future = 8
    if side in ("LONG", "SHORT"):
        av = float(atr(bars, 14) or p * .001)
        target = outlook.get("target")
        goal = (target["low"] if side == "LONG" else target["high"]) if target else p + (1 if side == "LONG" else -1) * 1.5 * av
        legs.append({"i0": n - 1, "p0": p, "i1": n - 1 + 5, "p1": goal, "color": white_card.side_color(side), "width": 5})
        dots.append({"index": n - 1 + 5, "price": goal, "color": white_card.side_color(side), "text": "цель",
                     "below": side == "SHORT"})
        if outlook.get("invalid") is not None:
            lines.append({"price": outlook["invalid"], "color": white_card.INK, "label": "отмена"})
    else:
        for key, word, col in (("break_up", "выше → ЛОНГ", white_card.GREEN_T), ("break_down", "ниже → ШОРТ", white_card.RED_T)):
            if outlook.get(key) is not None:
                lines.append({"price": outlook[key], "color": col, "label": word})
    badge = ({"LONG": ("ЛОНГ ↑", white_card.GREEN_T), "SHORT": ("ШОРТ ↓", white_card.RED_T)}.get(side)
             or ("НАБЛЮДЕНИЕ", "#6b6b6b"))
    return white_card.candle_chart(symbol, bars, "H1", zones=zs, lines=lines, legs=legs, dots=dots, vlines=vlines,
                                   extra_slots=future, title=f"{symbol} · уровни брифинга · H1", badge=badge,
                                   name=f"levels_watch_{symbol.replace('/', '')}.png")

def render_pair_card(symbol: str, by_tf: dict, zones: list[dict], events: list[dict],
                     outlook: dict, h1_open: datetime):
    """H1 picture: frozen briefing zones, the event candle, the next-move arrow."""
    import io
    from PIL import Image, ImageDraw
    bars = closed_candles((by_tf or {}).get("H1") or [], 60)[-48:]
    if len(bars) < 8:
        return None
    import white_card
    if white_card.native_all():  # Stage120: белый график с временем и ценами
        return _white_pair_card(symbol, bars, zones, events, outlook, h1_open)
    width, height = 1100, 680
    img = Image.new("RGB", (width, height), "#10131d")
    draw = ImageDraw.Draw(img, "RGBA")
    font, small = _card_fonts()
    left, right, top, bottom = 70, 930, 70, 600
    future = 15  # room for the zone tags and the next-move arrow, right of the last candle
    total = len(bars) + future
    side = outlook.get("side")
    p = float(bars[-1].close)
    prices = [v for b in bars for v in (b.low, b.high)]
    for z in zones:
        if z["low"] < max(prices) * 1.03 and z["high"] > min(prices) * 0.97:
            prices += [z["low"], z["high"]]
    target = outlook.get("target")
    goal = None
    if side in ("LONG", "SHORT"):
        av = float(atr(bars, 14) or p * .001)
        goal = (target["low"] if side == "LONG" else target["high"]) if target else p + (1 if side == "LONG" else -1) * 1.5 * av
        prices.append(goal)
    lo, hi = min(prices), max(prices)
    pad = (hi - lo) * .07 or p * .001
    lo, hi = lo - pad, hi + pad
    x_at = lambda i: left + i / max(1, total - 1) * (right - left)
    y_at = lambda v: bottom - (v - lo) / max(1e-12, hi - lo) * (bottom - top)
    price = levels.fmt_price
    for r in range(6):
        y = top + r * (bottom - top) / 5
        draw.line((left, y, right, y), fill="#293143")
        draw.text((right + 10, y - 9), price(symbol, hi - r * (hi - lo) / 5), fill="#9aa4b5", font=small)
    colors = {"support": "#42e889", "resistance": "#ff6575", "current": "#ffd35d"}
    hit = {e["watch_id"] for e in events}
    tags = []
    for z in zones:
        if z["high"] < lo or z["low"] > hi:
            continue
        c = colors.get(z["kind"], "#9aa4b5")
        y1, y2 = y_at(z["high"]), y_at(z["low"])
        draw.rectangle((left, y1, right, y2), fill=c + ("38" if z["id"] in hit else "1a"))
        w = 3 if z["id"] in hit else 1
        draw.line((left, y1, right, y1), fill=c, width=w)
        draw.line((left, y2, right, y2), fill=c, width=w)
        ty = max(top, min(bottom - 24, (y1 + y2) / 2 - 11))
        for prior in tags:
            if abs(ty - prior) < 26:
                ty = prior + 26
        tags.append(ty)
        draw.rounded_rectangle((right - 168, ty, right - 4, ty + 23), radius=6, fill="#161b27ee", outline=c, width=2)
        draw.text((right - 161, ty + 2), f"{z['label']} {price(symbol, (z['low'] + z['high']) / 2)}", fill=c, font=small)
    cw = max(4, int((right - left) / total * .55))
    event_idx = None
    for i, b in enumerate(bars):
        x = x_at(i)
        c = "#37d67a" if b.close >= b.open else "#ff5c6c"
        draw.line((x, y_at(b.high), x, y_at(b.low)), fill=c, width=2)
        ya, yb = y_at(b.open), y_at(b.close)
        draw.rectangle((x - cw / 2, min(ya, yb), x + cw / 2, max(ya, yb) + 1), fill=c)
        if _parse_dt(b.dt) == h1_open:
            event_idx = i
    if event_idx is not None:
        x = x_at(event_idx)
        draw.rectangle((x - cw, top, x + cw, bottom), outline="#ffffff99", width=2)
        draw.text((max(left, x - 60), bottom + 6), "событие H1", fill="#ffffff", font=small)
    now_x = x_at(len(bars) - 1)
    draw.line((now_x, top, now_x, bottom), fill="#707b8d", width=1)
    draw.line((left, y_at(p), right, y_at(p)), fill="#cbd3df88", width=1)
    if goal is not None:
        ac = "#42e889" if side == "LONG" else "#ff6575"
        a = (now_x, y_at(p)); b = (x_at(len(bars) - 1 + 5), y_at(goal))
        draw.line((a[0], a[1], b[0], b[1]), fill=ac, width=5)
        dy = 14 if side == "LONG" else -14
        draw.polygon([(b[0], b[1]), (b[0] - 12, b[1] + dy), (b[0] + 12, b[1] + dy)], fill=ac)
        if outlook.get("invalid") is not None and lo <= outlook["invalid"] <= hi:
            yi = y_at(outlook["invalid"])
            x = now_x
            while x < right:
                draw.line((x, yi, min(right, x + 10), yi), fill="#ffffffaa", width=2)
                x += 16
            draw.text((now_x + 6, yi + (6 if side == "LONG" else -24)), f"отмена {price(symbol, outlook['invalid'])}",
                      fill="#ffffff", font=small)
    if side not in ("LONG", "SHORT"):
        for key, word, col, dy in (("break_up", "выше → ЛОНГ ↑", "#42e889", -24), ("break_down", "ниже → ШОРТ ↓", "#ff6575", 6)):
            lvl = outlook.get(key)
            if lvl is None or not (lo <= lvl <= hi):
                continue
            yl = y_at(lvl)
            x = now_x
            while x < x_at(len(bars) - 1 + 6):
                draw.line((x, yl, x + 8, yl), fill=col, width=3)
                x += 14
            draw.text((now_x + 6, yl + dy), word, fill=col, font=small)
    side_ru = "ЛОНГ ↑" if side == "LONG" else ("ШОРТ ↓" if side == "SHORT" else "НЕЙТРАЛЬНО")
    sc = "#42e889" if side == "LONG" else ("#ff6575" if side == "SHORT" else "#ffd35d")
    draw.text((left, 22), f"{symbol} · LEVELS · H1", fill="#f1f5fb", font=font)
    tw = int(draw.textlength(side_ru, font=font)) + 26
    draw.rounded_rectangle((width - 20 - tw, 16, width - 20, 52), radius=9, fill="#161b27", outline=sc, width=3)
    draw.text((width - 20 - tw + 13, 21), side_ru, fill=sc, font=font)
    draw.text((left, height - 32), "Зоны зафиксированы при брифинге · наблюдение, не торговый сигнал", fill="#9aa4b5", font=small)
    out = io.BytesIO(); out.name = f"levels_{symbol.replace('/', '')}.png"
    img.save(out, format="PNG", optimize=True); out.seek(0)
    return out


def claim_pair_cards(market: dict | None = None, *, path: Path | None = None,
                     now: datetime | None = None, limit: int = 7) -> list[dict]:
    """Stage91: the events of the oldest pending H1, one card per pair.

    Same lease/ACK contract as claim_short_digests: every card carries the ids
    of its own events; a failed send releases only that pair. Zones shown and
    used for target/invalidation come only from the briefing session(s) that
    produced this pair's events, never from an older still-active briefing.
    """
    now = now or _now()
    cards: list[dict] = []
    with _open(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cutoff = _stamp(now - timedelta(hours=30))
        conn.execute("UPDATE watch_events SET sent_at='expired' WHERE sent_at='' AND h1<?", (cutoff,))
        rows = conn.execute("""SELECT id, watch_id, symbol, h1, event, report
            FROM watch_events WHERE sent_at='' AND (claimed_until='' OR claimed_until<=?)
            ORDER BY h1, symbol, created_at LIMIT 100""", (_stamp(now),)).fetchall()
        if not rows:
            return []
        h1 = rows[0]["h1"]
        h1_open = _parse_dt(h1)
        if h1_open is None:
            return []
        by_symbol: dict[str, list] = {}
        for row in rows:
            if row["h1"] != h1:
                break
            by_symbol.setdefault(row["symbol"], []).append(row)
        hold = _stamp(now + timedelta(minutes=10))
        for symbol, items in list(by_symbol.items())[:max(1, min(7, int(limit)))]:
            watch_ids = sorted({r["watch_id"] for r in items})
            marks = ",".join("?" * len(watch_ids))
            sessions = [r["session"] for r in conn.execute(
                f"SELECT DISTINCT session FROM watched WHERE id IN ({marks})", watch_ids).fetchall()]
            smarks = ",".join("?" * len(sessions)) or "''"
            zone_rows = conn.execute(
                f"SELECT * FROM watched WHERE symbol=? AND (id IN ({marks}) OR "
                f"(active=1 AND session IN ({smarks})))", (symbol, *watch_ids, *sessions)).fetchall()
            zones = [{"id": z["id"], "label": z["label"], "kind": z["kind"], "low": float(z["low"]),
                      "high": float(z["high"]), "published_at": z["published_at"]} for z in zone_rows]
            zmap = {z["id"]: z for z in zones}
            events = []
            for r in items:
                z = zmap.get(r["watch_id"])
                if not z:
                    continue
                title = next((v.removeprefix("Событие: ") for v in r["report"].splitlines()
                              if v.startswith("Событие: ")), r["event"])
                vote, reading = event_direction(z["kind"], r["event"], title)
                events.append({"watch_id": z["id"], "label": z["label"], "kind": z["kind"],
                               "low": z["low"], "high": z["high"], "event": r["event"],
                               "title": title, "vote": vote, "reading": reading})
            by_tf = (market or {}).get(symbol) or {}
            outlook = pair_outlook(symbol, events, zones, by_tf)
            published = ""
            stamps = sorted({zmap[e["watch_id"]]["published_at"] for e in events})
            if stamps:
                pub = _parse_dt(stamps[0])
                published = f"{pub:%d.%m %H:%M} UTC" if pub else ""
            report = format_pair_card(symbol, h1_open, events, outlook, published)
            image = None
            try:
                image = render_pair_card(symbol, by_tf, zones, events, outlook, h1_open)
            except Exception:
                log.exception("STAGE91_LEVEL_CARD_IMAGE_FAILED pair=%s", symbol)
            ids = [r["id"] for r in items]
            for event_id in ids:
                conn.execute("UPDATE watch_events SET claimed_until=? WHERE id=? AND sent_at=''", (hold, event_id))
            cards.append({"ids": ids, "symbol": symbol, "h1": h1, "report": report, "image": image,
                          "outlook": outlook})
    return cards
