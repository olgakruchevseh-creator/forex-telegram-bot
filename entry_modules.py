"""Stage107: общий учёт четырёх модулей с собственной отправкой карточек.

H4 Open Sweep, H4 Open Drive, Дневной блок отказа и «4 модели ICT» шлют вход
сами, мимо Master и общих журналов. Раньше из-за этого:
 * модуль не знал об открытой встречной сделке другого модуля (Sweep и Drive
   видели друг друга только внутри одной свечи H4);
 * их входов не было в дневном и недельном журнале и в весах модулей.

Здесь только чтение состояний модулей плюс запись в signal_journal уже
ОТПРАВЛЕННЫХ входов. Сигналов модуль не создаёт.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config as cfg

log = logging.getLogger("fxbot.entry_modules")
NAMES = {"h4_open_sweep": "H4 Open Sweep", "h4_open_drive": "H4 Open Drive",
         "rejection_block_d1": "Блок отказа D1", "ict_entry_models": "4 модели ICT"}


def _rb_open(market: dict, now: datetime) -> list[dict]:
    import rejection_block_d1 as rb
    out = []
    for key, row in (rb._load().get("setups") or {}).items():
        e, s = row.get("entry") or {}, row.get("setup") or {}
        if not e.get("ok") or (row.get("sent") or {}).get("ENTRY") != "sent":
            continue
        if any(str(f).rsplit("|", 1)[-1] in ("TP2", "SL", "BE", "TIME") for f in row.get("fu_sent") or []):
            continue
        # Сделка старше срока удержания без данных открытой не считается.
        started = rb._dt(e.get("close_utc"))
        if not started or now - started > timedelta(hours=float(getattr(cfg, "RB_MAX_HOLD_HOURS", 30)) + 2):
            continue
        bars = rb._m15((market or {}).get(s.get("symbol")) or {})
        if bars and any(ev.get("final") for ev in rb.track(s, e, bars, now)):
            continue
        out.append({"module": "rejection_block_d1", "symbol": s.get("symbol"), "side": s.get("side"), "key": key,
                    "opened": e.get("close_utc")})
    return out


def open_trades(market: dict | None = None, now: datetime | None = None) -> list[dict]:
    """Отправленные и ещё не закрытые сделки четырёх модулей."""
    import h4_open_drive
    import h4_open_sweep as sweep
    import ict_entry_models
    now = now or datetime.now(timezone.utc)
    out = []
    holds = {sweep: float(getattr(cfg, "H4OS_MAX_HOLD_HOURS", 24)),
             h4_open_drive: float(getattr(cfg, "H4OD_MAX_HOLD_HOURS", 24)),
             ict_entry_models: float(getattr(cfg, "ICT4_MAX_HOLD_HOURS", 48))}
    for mod, hold in holds.items():
        for key, item in (mod._load().get("active") or {}).items():
            e = (item or {}).get("event") or {}
            if not e.get("symbol") or not e.get("side"):
                continue
            if e.get("trigger_close_utc") and e.get("risk"):
                bars = sweep._final_m15((market or {}).get(e["symbol"]) or {})
                # Сделка уже закрылась по свечам, сообщение об этом уйдёт в этом же скане.
                if bars and sweep.simulate(e, bars, hold)["result"] != "OPEN":
                    continue
            out.append({"module": mod.__name__, "symbol": e["symbol"], "side": e["side"], "key": key,
                        "opened": e.get("trigger_close_utc")})
    try:
        out += _rb_open(market or {}, now)
    except Exception:
        log.exception("ENTRY_MODULES_RB_READ_FAILED")
    return out


def opposite(symbol: str, side: str, market: dict | None = None, now: datetime | None = None) -> str:
    """Имя модуля с открытой ВСТРЕЧНОЙ сделкой по паре ('' — такой нет)."""
    if not getattr(cfg, "STAGE107_OPPOSITE_GUARD", True):
        return ""
    for t in open_trades(market, now):
        if t["symbol"] == symbol and t["side"] != side:
            return NAMES[t["module"]]
    return ""


def usd_side(symbol: str, side: str) -> int:
    """+1 — сделка зарабатывает на росте доллара, −1 — на падении, 0 — доллара в паре нет."""
    base, _, quote = str(symbol or "").partition("/")
    w = 1 if side == "LONG" else -1
    return w if base == "USD" else -w if quote == "USD" else 0


def _queued(mod) -> list[dict]:
    """Входы другого модуля, которые уже выданы, но ещё не доставлены."""
    out = []
    for item in (mod._load().get("pending") or {}).values():
        e = (item or {}).get("event") or {}
        if (item or {}).get("kind", "entry") == "entry" and e.get("symbol") and e.get("side"):
            out.append({"module": mod.__name__, "symbol": e["symbol"], "side": e["side"], "key": e.get("key"),
                        "opened": e.get("trigger_close_utc")})
    return out


def usd_limit(symbol: str, side: str, market: dict | None = None, now: datetime | None = None,
              queued: list[dict] | None = None) -> str:
    """Stage109: почему вход был бы ещё одной ставкой на то же движение доллара ('' — можно).

    16.12.2026 Sweep дал шорт EUR/USD, шорт GBP/USD и лонг USD/CHF разом — это одна
    сделка на рост доллара с тройным риском. Правило: за USD_LIMIT_WINDOW_HOURS не
    больше USD_LIMIT_IN_WINDOW входа в одну сторону доллара и не больше USD_LIMIT_OPEN
    открытых вообще. `queued` — входы этого же скана, ещё не отправленные."""
    if not getattr(cfg, "STAGE109_USD_LIMIT", True):
        return ""
    want = usd_side(symbol, side)
    if not want:
        return ""
    import h4_open_sweep as sweep
    now = now or datetime.now(timezone.utc)
    same = [t for t in open_trades(market, now) + list(queued or []) if usd_side(t["symbol"], t["side"]) == want]
    window = timedelta(hours=float(getattr(cfg, "USD_LIMIT_WINDOW_HOURS", 4)))
    fresh = [t for t in same if (o := sweep._dt(t.get("opened"))) is None or now - o <= window]
    hit = (fresh if len(fresh) >= int(getattr(cfg, "USD_LIMIT_IN_WINDOW", 1))
           else same if len(same) >= int(getattr(cfg, "USD_LIMIT_OPEN", 2)) else [])
    return f"{hit[0]['symbol']}, {NAMES[hit[0]['module']]}" if hit else ""


def entry_block(e: dict, market: dict | None = None, now: datetime | None = None,
                pending: dict | None = None, *, retry: bool = False) -> str:
    """Общий запрет для Sweep, Drive и 4 моделей ICT: '' | open_opposite | usd_limit.

    `pending` — очередь вызывающего модуля (в ней входы этого же скана). Повтор уже
    выданной карточки (retry) сверяется только с открытыми сделками, иначе две
    недоставленные карточки отменяли бы друг друга."""
    if opposite(e["symbol"], e["side"], market, now):
        return "open_opposite"
    queued = []
    if not retry:
        import h4_open_drive
        import h4_open_sweep
        import ict_entry_models
        for mod in (h4_open_sweep, h4_open_drive, ict_entry_models):
            queued += _queued(mod)
        for item in (pending or {}).values():
            q = (item or {}).get("event") or {}
            if (item or {}).get("kind", "entry") == "entry" and q.get("symbol"):
                queued.append({"module": "h4_open_sweep", "symbol": q["symbol"], "side": q["side"], "key": q.get("key"),
                               "opened": q.get("trigger_close_utc")})
        hour_ago = (now or datetime.now(timezone.utc)) - timedelta(hours=1)
        queued = [q for q in queued if q["key"] != e.get("key")
                  and (o := h4_open_sweep._dt(q["opened"])) and o > hour_ago]  # забытая очередь не держит вход
    return "usd_limit" if usd_limit(e["symbol"], e["side"], market, now, queued) else ""


# ───────────────────────────── спред в результате ─────────────────────────────
def net_r(symbol: str, risk: float, r):
    """Итог в R за вычетом одного спреда пары (вход и выход по разным ценам)."""
    if r is None or not getattr(cfg, "STAGE107_NET_R", True) or not risk:
        return r
    from h4_open_sweep import spread_price
    return round(float(r) - spread_price(symbol) / float(risk), 3)


# ───────────────────────────── общий журнал ─────────────────────────────
def _event_of(mod, text: str) -> dict | None:
    """Событие ВХОДА за карточкой, которая сейчас уходит (None — это не вход)."""
    card = (getattr(mod, "_PENDING_CARDS", {}) or {}).get(text)
    if not card:
        return None
    if mod.__name__ == "rejection_block_d1":
        kind, s, st, _by = card
        e = (st or {}).get("entry") or {}
        if kind != "ENTRY" or not e.get("ok"):
            return None
        return {"key": s["key"], "symbol": s["symbol"], "side": s["side"], "entry": e["entry"], "stop": e["stop"],
                "tp1": e.get("tp1") or e["tp2"], "trigger_close_utc": e["close_utc"]}
    if mod.__name__ == "ict_entry_models":
        return card[1] if card[0] == "entry" else None
    e = card[0]
    return e if e.get("trigger_close_utc") and e.get("entry") and e.get("stop") else None


def entry_event(mod, text: str) -> dict | None:
    try:
        return _event_of(mod, text)
    except Exception:
        log.exception("ENTRY_MODULES_EVENT_FAILED")
        return None


def journal_entry(mod, event: dict | None, market: dict) -> bool:
    """После успешной отправки входа: запись в signal_journal под именем модуля."""
    if not event or not getattr(cfg, "STAGE107_MODULE_JOURNAL", True):
        return False
    try:
        import signal_journal
        return signal_journal.record_module(NAMES[mod.__name__], event, market)
    except Exception:
        log.exception("ENTRY_MODULES_JOURNAL_FAILED")
        return False


def _results() -> dict[str, tuple[str, float | None]]:
    """«Имя|ключ» → (TP/SL/TIMEOUT, R) по журналам самих модулей."""
    import h4_open_drive
    import h4_open_sweep
    import ict_entry_models
    import rejection_block_d1 as rb
    out = {}
    for mod in (h4_open_sweep, h4_open_drive, ict_entry_models):
        for r in mod._load().get("results") or []:
            status = {"SL": "SL", "TIMEOUT": "TIMEOUT"}.get(r.get("result"), "TP")
            out[f"{NAMES[mod.__name__]}|{r.get('key')}"] = (status, r.get("r"))
    for r in rb._load().get("journal") or []:
        if r.get("outcome") in ("TP2", "BE", "SL", "TIME"):
            status = {"SL": "SL", "TIME": "TIMEOUT"}.get(r["outcome"], "TP")
            out[f"{NAMES[rb.__name__]}|{r.get('key')}"] = (status, r.get("r"))
    return out


def sync_results() -> int:
    """Перенести закрытые сделки модулей в общий журнал."""
    if not getattr(cfg, "STAGE107_MODULE_JOURNAL", True):
        return 0
    import signal_journal
    return signal_journal.resolve_modules(_results())


def _rows_between(start: datetime, end: datetime) -> list[dict]:
    import signal_journal
    rows = []
    for r in (signal_journal._load().get("records") or {}).values():
        t = signal_journal._parse_dt(r.get("module_entry_utc")) if r.get("module_key") else None
        if t and start < t <= end:
            rows.append(r)
    return rows


def report_lines(start: datetime, end: datetime) -> list[str]:
    """Блок для дневного отчёта: сделки четырёх модулей за окно отчёта."""
    rows = _rows_between(start, end)
    if not rows:
        return []
    lines = ["Модули со своей отправкой (итог с учётом спреда):"]
    for name in NAMES.values():
        part = [r for r in rows if r.get("source") == name]
        if not part:
            continue
        done = [float(r["card_r"]) for r in part if isinstance(r.get("card_r"), (int, float))]
        lines.append(f"• {name}: входов {len(part)} · закрыто {len(done)}"
                     + (f" · в плюс {sum(x > 0 for x in done)} · итог {sum(done):+.2f}R" if done else ""))
    return lines
