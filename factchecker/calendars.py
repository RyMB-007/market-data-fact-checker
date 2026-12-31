"""Which days should have data? Exchange schedules, plus inference for `auto`."""
from __future__ import annotations

from functools import lru_cache

import pandas as pd

BUILTIN = ("auto", "weekdays", "24/5", "24/7")


def check_name(name: str) -> None:
    if name in BUILTIN:
        return
    import pandas_market_calendars as mcal
    if name not in mcal.get_calendar_names():
        raise ValueError(f"unknown calendar {name!r}. Use {', '.join(BUILTIN)}, or an exchange "
                         "such as NYSE, NASDAQ, LSE, XETR, JPX, HKEX, CME_Equity")


@lru_cache(maxsize=64)
def sessions(name: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    """Every date between start and end (inclusive) that should have data."""
    if name == "24/7":
        return pd.date_range(start, end, freq="D")
    if name in ("weekdays", "24/5"):
        return pd.bdate_range(start, end)
    import pandas_market_calendars as mcal
    days = mcal.get_calendar(name).valid_days(start, end)
    return pd.DatetimeIndex(days).tz_localize(None).normalize()


def infer(dates: pd.DatetimeIndex) -> str:
    """Pick a calendar from the days that do have data.

    A day type counts as traded when at least half of those days are present, so
    a few stray weekend rows are reported rather than changing the calendar.
    """
    dates = dates.unique()
    every = pd.date_range(dates.min(), dates.max(), freq="D")

    def traded(days) -> bool:
        return len(days) > 0 and days.isin(dates).mean() >= 0.5

    if traded(every[every.dayofweek == 5]):
        return "24/7"
    if traded(every[every.dayofweek == 6]):
        return "24/5"
    weekdays = pd.bdate_range(dates.min(), dates.max())
    if traded(weekdays.difference(sessions("NYSE", dates.min(), dates.max()))):
        return "weekdays"
    return "NYSE"
