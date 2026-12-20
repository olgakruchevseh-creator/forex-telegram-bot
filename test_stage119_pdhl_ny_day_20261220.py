"""Stage119: PDH/PDL = вчерашний день терминала (закрытие NY 17:00), а не D1 поставщика."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import config as cfg
import daily_high_low as dhl
from analysis import Candle


def _h1(until: datetime, s2_peak: float = 1.1020):
    t = datetime(2024, 1, 8, 22, 0)  # открытие NY-дня «вторник 9 января» (зима: 17:00 NY = 22:00 UTC)
    out = []
    while t <= until:
        o, c = 1.1000, 1.1002
        h, l = 1.1005, 1.0995
        if t == datetime(2024, 1, 9, 23, 0):   # пик среды (NY-день 10.01) в первый её час
            h = s2_peak
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c))
        t += timedelta(hours=1)
    return out


VENDOR_D1 = [Candle("2024-01-09", 1.1, 1.1050, 1.0950, 1.1), Candle("2024-01-10", 1.1, 1.1050, 1.0950, 1.1)]


@patch.object(dhl, "_utcnow", return_value=datetime(2024, 1, 11, 6, 5, tzinfo=timezone.utc))
def test_reference_is_ny_day_not_vendor_d1(_now):
    h1 = _h1(datetime(2024, 1, 11, 5, 0))
    ref, after = dhl._reference_day({"D1": VENDOR_D1, "H1": h1}, h1)
    assert ref.dt == "2024-01-10" and abs(ref.high - 1.1020) < 1e-9 and abs(ref.low - 1.0995) < 1e-9
    assert after(h1[-1]) and not after(Candle("2024-01-10 21:00:00", 1, 1, 1, 1))


@patch.object(dhl, "_utcnow", return_value=datetime(2024, 1, 11, 6, 5, tzinfo=timezone.utc))
@patch.object(dhl, "_bias", return_value=1)
def test_breakout_uses_terminal_pdh(_bias, _now):
    h1 = _h1(datetime(2024, 1, 11, 5, 0))
    h1[-2] = Candle(h1[-2].dt, 1.1005, 1.1012, 1.1000, 1.1010)
    h1[-1] = Candle(h1[-1].dt, 1.1010, 1.1036, 1.1009, 1.1034)
    ev = dhl.detect_event("EUR/USD", {"D1": VENDOR_D1, "H1": h1, "M15": h1, "M5": h1}, {"EUR": .2, "USD": 0})
    assert ev is not None and ev["side"] == "LONG" and abs(ev["day_high"] - 1.1020) < 1e-9
    assert ev["reference_dt"] == "2024-01-10"


@patch.object(dhl, "_utcnow", return_value=datetime(2024, 1, 10, 23, 6, tzinfo=timezone.utc))
def test_day_closed_but_last_hour_missing_skips_scan(_now):
    # Stage121: свеча нового дня (22:00 UTC) уже пришла, а последний час прошлого дня
    # (21:00 UTC) — нет. Позавчерашний день за вчерашний не берём.
    h1 = [c for c in _h1(datetime(2024, 1, 10, 22, 0)) if c.dt != "2024-01-10 21:00:00"]
    assert dhl._reference_day({"D1": VENDOR_D1, "H1": h1}, h1) is None


@patch.object(dhl, "_utcnow", return_value=datetime(2024, 1, 10, 22, 6, tzinfo=timezone.utc))
def test_bar_of_same_day_keeps_its_yesterday_when_next_hour_lags(_now):
    # Stage121: свеча 20:00 UTC — ещё день 10.01, её «вчера» — 09.01 (часы сервера не важны).
    h1 = _h1(datetime(2024, 1, 10, 20, 0))
    ref, _after = dhl._reference_day({"D1": VENDOR_D1, "H1": h1}, h1)
    assert ref.dt == "2024-01-09"


def test_rollback_uses_vendor_d1(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE119_PDHL_NY_DAY", False)
    h1 = _h1(datetime(2024, 1, 11, 5, 0))
    ref, _after = dhl._reference_day({"D1": VENDOR_D1, "H1": h1}, h1)
    assert ref.high == 1.1050
