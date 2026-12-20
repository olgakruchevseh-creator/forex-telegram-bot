"""Stage121 · аудит Stage117–120: PDH/PDL по проверяемой свече, серый блок дня, стрелка выхода M15."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import config as cfg
import daily_high_low as dhl
import white_card
from analysis import Candle


def _h1(start: datetime, hours: int):
    out = []
    for k in range(hours):
        t = start + timedelta(hours=k)
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), 1.1000, 1.1005, 1.0995, 1.1002))
    return out


# NY-день 10.01.2024: 09.01 22:00 UTC → 10.01 22:00 UTC (зима)
H1 = _h1(datetime(2024, 1, 8, 22, 0), 48)   # дни 09.01 и 10.01 целиком, последняя свеча 10.01 21:00


@patch.object(dhl, "_utcnow", return_value=datetime(2024, 1, 10, 22, 2, tzinfo=timezone.utc))
def test_last_hour_of_day_uses_previous_day(_now):
    # последняя H1 дня 10.01 (21:00 UTC), скан в 22:02: «вчера» — 09.01, не сам 10.01
    ref, after = dhl._reference_day({"H1": H1}, H1)
    assert ref.dt == "2024-01-09"
    assert after(H1[-1])


@patch.object(dhl, "_utcnow", return_value=datetime(2024, 1, 10, 23, 30, tzinfo=timezone.utc))
def test_last_hour_of_day_later_scan_same_answer(_now):
    ref, _ = dhl._reference_day({"H1": H1}, H1)
    assert ref.dt == "2024-01-09"


@patch.object(dhl, "_utcnow", return_value=datetime(2024, 1, 10, 22, 2, tzinfo=timezone.utc))
def test_flag_off_restores_stage119(_now, monkeypatch):
    monkeypatch.setattr(cfg, "STAGE121_PDHL_DAY_OF_BAR", False)
    assert dhl._reference_day({"H1": H1}, H1) is None   # прежний пропуск скана


def test_last_ltf_index_span():
    m15 = [Candle((datetime(2024, 3, 4) + timedelta(minutes=15 * i)).strftime("%Y-%m-%d %H:%M:%S"),
                  1, 1, 1, 1) for i in range(40)]
    h1 = [Candle((datetime(2024, 3, 4) + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"), 1, 1, 1, 1)
          for i in range(10)]
    # M15 на :00 — это сама свеча выхода (Консолидация), а не «час H1»
    assert white_card.last_ltf_index(m15, h1, m15[8].dt, 15) == 8
    assert white_card.last_ltf_index(m15, h1, m15[8].dt) == 11          # без span — прежнее поведение
    # выход на H4 02:00 → последняя M15 этой H4 (05:45)
    assert m15[white_card.last_ltf_index(m15, h1, h1[2].dt, 240)].dt == "2024-03-04 05:45:00"


def test_pdhl_chart_zone_is_ny_day():
    bars = _h1(datetime(2024, 1, 8, 12, 0), 60)
    seen = {}
    real = white_card.candle_chart

    def spy(*a, **k):
        seen["zones"] = k.get("zones")
        return real(*a, **k)
    ev = {"symbol": "EUR/USD", "side": "LONG", "name": "ПРОБОЙ PDH — МАКСИМУМА ПРЕДЫДУЩЕГО ДНЯ",
          "level_kind": "HIGH", "level": 1.1005, "h1_dt": bars[-1].dt, "reference_dt": "2024-01-09",
          "day_high": 1.1005, "day_low": 1.0995, "tr1": 1.1020, "confirm_close": 1.1002, "current_price": 1.1002}
    with patch.object(white_card, "candle_chart", spy):
        dhl.render_chart(ev, {"H1": bars})
    z = seen["zones"][0]
    assert bars[z["start"]].dt == "2024-01-08 22:00:00"   # 17:00 NY накануне
    assert bars[z["end"]].dt == "2024-01-09 21:00:00"     # последний час дня (16:00 NY)
