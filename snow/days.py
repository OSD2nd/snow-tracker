"""Snow days.

A snow day D is the 24 hours ending at the report hour (6 am local) on D, the same span as a
resort's morning snow report: "Dec 11" = snow that fell from 6 am Dec 10 to 6 am Dec 11.
The ski day D is 8 am - 4 pm local on D (used for the weather shown on the dashboard).
"""
from datetime import date, datetime, time, timedelta

from .util import UTC

REPORT_HOUR = 6


def window(day, tzinfo):
    """(start, end) aware UTC datetimes for snow day `day`."""
    end = datetime.combine(day, time(REPORT_HOUR), tzinfo)
    start = datetime.combine(day - timedelta(days=1), time(REPORT_HOUR), tzinfo)
    return start.astimezone(UTC), end.astimezone(UTC)


def ski_window(day, tzinfo):
    return (datetime.combine(day, time(8), tzinfo).astimezone(UTC),
            datetime.combine(day, time(16), tzinfo).astimezone(UTC))


def snow_day_of(dt_utc, tzinfo):
    """Snow day that the hour starting at dt_utc belongs to."""
    loc = dt_utc.astimezone(tzinfo)
    d = loc.date()
    return d + timedelta(days=1) if loc.hour >= REPORT_HOUR else d


def today(now_utc, tzinfo):
    """The snow day currently in progress (its 6 am report hasn't happened yet)."""
    return snow_day_of(now_utc, tzinfo)


def lead_days(issued_utc, day, tzinfo):
    """How many days ahead a forecast issued at `issued_utc` was for snow day `day`:
    1 = issued before the 24 h window started (the morning before), 2 = a day earlier, ...
    0 = issued while the window was already under way."""
    start, _ = window(day, tzinfo)
    gap = (start - issued_utc).total_seconds() / 3600
    if gap < 0:
        return 0
    return int(gap // 24) + 1
