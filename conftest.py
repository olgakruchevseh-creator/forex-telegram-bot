"""Shared pytest fixtures.

Several tests build candles from ``datetime.now()``. On a weekend (Fri 22:00 -
Sun 21:00 UTC) the bot's LIVE weekend filter (market_hours.drop_weekend_bars)
correctly removes those bars, so the tests failed only on weekends while the
bot code itself was fine. ``fx_weekday_clock`` pins the wall clock to an
ordinary trading Wednesday (the clock keeps ticking), so such tests are
deterministic on any day of the week.
"""
from datetime import datetime, timezone

import pytest

# Wednesday midday UTC: the last ~2 days are all regular FX trading hours.
FX_WEEKDAY_NOW = datetime(2026, 12, 9, 12, 10, tzinfo=timezone.utc)


@pytest.fixture
def fx_weekday_clock():
    time_machine = pytest.importorskip("time_machine")
    with time_machine.travel(FX_WEEKDAY_NOW, tick=True):
        yield FX_WEEKDAY_NOW
