"""Forex trading-week calendar shared by the live view, journal and weekly rhythm.

Twelve Data quotes Forex through the weekend (moving H1 bars, Saturday and
Sunday D1 bars), while brokers are closed. Checked on real data with
/ohlc_timebase on 24.11.2026: 80 of 249 cached H1 bars were weekend bars WITH
price movement (0 flat), 58 of 200 D1 bars carried a Saturday/Sunday label,
and the vendor day runs 20:00-20:00 UTC.

The closure window Friday 22:00 UTC - Sunday 21:00 UTC is closed in both
New York DST regimes (summer: Fri 21:00 - Sun 21:00, winter: Fri 22:00 -
Sun 22:00), so no real broker trade happens inside it.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

TF_MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240}
CLOSURE_HOURS = 47  # Fri 22:00 -> Sun 21:00 UTC
MAX_CLOSURE_HOURS = CLOSURE_HOURS + 24  # a holiday that touches the weekend (25.12 / 1.01 on a Friday)
NEW_YORK = ZoneInfo("America/New_York")


def bar_open_utc(dt_str) -> datetime | None:
    """Parse a vendor ``datetime`` (UTC, naive or aware) into aware UTC."""
    try:
        opened = datetime.fromisoformat(str(dt_str).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return opened.replace(tzinfo=timezone.utc) if opened.tzinfo is None else opened.astimezone(timezone.utc)


def _holiday_dates() -> tuple[str, ...]:
    import config as cfg
    if not getattr(cfg, "STAGE107_FX_HOLIDAYS", True):
        return ()
    return tuple(getattr(cfg, "FX_HOLIDAYS_MMDD", ("12-25", "01-01")))


def holiday_window(moment: datetime) -> tuple[datetime, datetime] | None:
    """[start, end) of the Forex holiday closure containing ``moment`` (Stage107).

    The FX day runs 17:00-17:00 New York, so Christmas is closed from 24.12
    17:00 to 25.12 17:00 New York; New Year's Day is the same."""
    moment = moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    day = (moment.astimezone(NEW_YORK) + timedelta(hours=7)).date()
    if day.strftime("%m-%d") not in _holiday_dates():
        return None
    start = datetime.combine(day - timedelta(days=1), time(17), NEW_YORK).astimezone(timezone.utc)
    return start, datetime.combine(day, time(17), NEW_YORK).astimezone(timezone.utc)


def is_holiday_date(day) -> bool:
    """FX session date (New York close) that is a full holiday."""
    return day.strftime("%m-%d") in _holiday_dates()


def holiday_closed(moment: datetime) -> bool:
    return holiday_window(moment) is not None


def entries_blocked(moment: datetime) -> str:
    """Why no NEW entry may be sent now: '' / holiday / thin eve market."""
    if holiday_closed(moment):
        return "праздник, рынок закрыт"
    import config as cfg
    hours = float(getattr(cfg, "FX_HOLIDAY_EVE_BLOCK_HOURS", 5))
    if hours > 0 and holiday_closed(moment + timedelta(hours=hours)):
        return "скоро закрытие рынка на праздник"
    return ""


def next_close_after(start: datetime, weekend_close: datetime) -> datetime:
    """Earlier of the weekend close and a holiday close after ``start``."""
    day = start.astimezone(NEW_YORK).date()
    while True:
        close = datetime.combine(day, time(17), NEW_YORK).astimezone(timezone.utc)
        if close >= weekend_close:
            return weekend_close
        if close > start and holiday_closed(close):
            return close
        day += timedelta(days=1)


def closure_start(moment: datetime) -> datetime:
    """Friday 22:00 UTC of the trading week that ``moment`` belongs to."""
    friday = moment - timedelta(days=(moment.weekday() - 4) % 7)
    return friday.replace(hour=22, minute=0, second=0, microsecond=0)


def inside_weekend_closure(opened: datetime, minutes: int) -> bool:
    """Bar [opened, opened+minutes) lies ENTIRELY inside Fri 22:00 - Sun 21:00 UTC.

    A bar that overlaps any trading hour (H4 Fri 20:00, H1 Sun 21:00) is kept.
    """
    start = closure_start(opened)
    return start <= opened and opened + timedelta(minutes=minutes) <= start + timedelta(hours=CLOSURE_HOURS)


def is_weekend_bar(dt_str, tf_key: str) -> bool:
    """True when the bar carries no real broker trading.

    Intraday: the bar lies entirely inside the closure.
    D1: vendor label Saturday or Sunday (vendor day is 20:00-20:00 UTC, so both
    are almost entirely weekend; the Friday 20:00-22:00 UTC trading hours that
    the vendor files under Saturday drop out of the daily series).
    W1 and unknown timeframes: never.
    """
    opened = bar_open_utc(dt_str)
    if opened is None:
        return False
    key = str(tf_key or "").upper()
    if key == "D1":
        # Vendor D1 labelled 25.12 = 24.12 20:00 - 25.12 20:00 UTC: almost all holiday.
        return opened.weekday() in (5, 6) or is_holiday_date(opened)
    minutes = TF_MINUTES.get(key)
    if not minutes:
        return False
    if inside_weekend_closure(opened, minutes):
        return True
    window = holiday_window(opened)
    if not window:
        return False
    end = opened + timedelta(minutes=minutes)
    # A bar may run from the holiday straight into the weekend closure.
    return end <= window[1] or inside_weekend_closure(window[1], max(1, int((end - window[1]).total_seconds() // 60)))


def drop_weekend_bars(candles: list, tf_key: str) -> list:
    """Live trading view without vendor weekend quotes. Order is preserved."""
    return [bar for bar in candles or [] if not is_weekend_bar(getattr(bar, "dt", None), tf_key)]


def is_trading_h1(dt_str) -> bool:
    """An H1 bar that is NOT entirely inside the weekend closure."""
    return not is_weekend_bar(dt_str, "H1")


def trading_week_start(moment: datetime) -> datetime:
    """Start of the Forex trading week containing ``moment`` (UTC).

    The week opens at the end of the closure (Sunday 21:00 UTC). Anything from
    Sunday 21:00 UTC onward belongs to the NEW week, not to the ISO week that
    ends on that Sunday. Moments inside the closure belong to the week that
    just ended.
    """
    moment = moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    start = closure_start(moment)
    if moment < start:
        start -= timedelta(days=7)
    reopen = start + timedelta(hours=CLOSURE_HOURS)
    if moment >= reopen:
        return reopen
    return reopen - timedelta(days=7)


def trading_week_key(dt_str) -> tuple[int, int] | None:
    """ISO (year, week) of the Monday of the trading week containing the bar open."""
    opened = bar_open_utc(dt_str)
    if opened is None:
        return None
    monday = trading_week_start(opened) + timedelta(hours=3)  # Sun 21:00 -> Mon 00:00
    iso = monday.isocalendar()
    return iso[0], iso[1]


def closure_minutes_between(start: datetime, end: datetime) -> float:
    """Minutes of [start, end) that fall inside weekend closures (UTC)."""
    if end <= start:
        return 0.0
    total = 0.0
    window = closure_start(start)
    if window > start:
        window -= timedelta(days=7)
    while window < end:
        w_end = window + timedelta(hours=CLOSURE_HOURS)
        lo, hi = max(start, window), min(end, w_end)
        if hi > lo:
            total += (hi - lo).total_seconds() / 60.0
        window += timedelta(days=7)
    # Stage107: holiday closures, without the part already inside a weekend.
    day = start
    while day < end + timedelta(days=1):
        hol = holiday_window(day)
        if hol:
            lo, hi = max(start, hol[0]), min(end, hol[1])
            if hi > lo:
                total += (hi - lo).total_seconds() / 60.0
                wk = closure_start(lo)
                for w in (wk - timedelta(days=7), wk):
                    a, b = max(lo, w), min(hi, w + timedelta(hours=CLOSURE_HOURS))
                    if b > a:
                        total -= (b - a).total_seconds() / 60.0
        day += timedelta(days=1)
    return total


def trading_age_minutes(closed_at: datetime, as_of: datetime) -> float:
    """Age of a closed bar in minutes, not counting the weekend closure."""
    raw = (as_of - closed_at).total_seconds() / 60.0
    return raw - closure_minutes_between(closed_at, as_of)


def market_day(d: datetime) -> datetime:
    """Market-calendar moment of a bar open for week/weekday bucketing.

    The Forex week opens on Sunday ~21:00 UTC. The H4 bar Sun 20:00-24:00 and
    every later Sunday bar belong to the NEW week and count as its Monday
    session; ISO weeks would file them under the week just ended (and as
    weekday 7, i.e. "after Monday"). Other moments are returned unchanged.
    """
    u = d.astimezone(timezone.utc) if d.tzinfo else d.replace(tzinfo=timezone.utc)
    if u.isoweekday() == 7 and u.hour >= 20:
        return u.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return d
