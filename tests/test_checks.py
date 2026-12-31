import numpy as np
import pandas as pd
import pytest
from helpers import check, one, prices, rules

from factchecker import calendars


def scale(df, rows, factor, cols=("open", "high", "low", "close")):
    df = df.copy()
    df.loc[df.index[rows], list(cols)] *= factor
    return df


def test_clean_data_has_no_findings():
    assert rules(check(pd.concat([prices("AAA"), prices("BBB", seed=1)]))) == []


def test_fat_tails_and_volatility_clusters_are_not_bad_data():
    """Realistic noise: Student-t returns with GARCH-like volatility, 40 stocks x 4 years."""
    rng = np.random.default_rng(3)
    frames = []
    for k in range(40):
        df = prices(f"S{k}", n=1000, start="2015-01-02")
        shocks, var, r = rng.standard_t(5, 1000) * 0.77, 1.0, np.zeros(1000)
        for t in range(1000):
            r[t] = np.sqrt(var) * shocks[t]
            var = 0.03 + 0.12 * r[t] ** 2 + 0.85 * var
        close = 50 * np.exp(np.cumsum(r * 0.015))
        frames.append(df.assign(open=close, high=close * 1.004, low=close * 0.996, close=close))
    found = check(pd.concat(frames)).findings
    assert [f for f in found if f.severity == "high"] == []
    assert len(found) <= 4       # 40,000 bars


@pytest.mark.parametrize("factor", [0.4, 2.5])
def test_flash_crash_is_a_spike(factor):
    f = one(check(scale(prices(), [100], factor)), "spike")
    assert (f.severity, f.when(), f.row, f.count) == ("high", prices()["date"][100], 102, 1)


def test_two_bar_spike():
    assert one(check(scale(prices(), [100, 101], 0.5)), "spike").count == 2


@pytest.mark.parametrize("factor,label", [(1 / 2, "2-for-1"), (1 / 10, "10-for-1"), (8, "1-for-8")])
def test_unadjusted_split(factor, label):
    f = one(check(scale(prices(), slice(150, None), factor)), "unadjusted-split")
    assert f.severity == "high" and label in f.message


def test_recorded_split_is_only_medium():
    df = scale(prices(), slice(150, None), 0.5).assign(split=0.0)
    df.loc[150, "split"] = 2
    assert rules(check(df)) == [("unadjusted-split", "medium")]


def test_unit_error():
    assert "100" in one(check(scale(prices(), slice(150, None), 100)), "unit-error").message


def test_real_looking_move_is_medium_and_huge_move_high():
    assert rules(check(scale(prices(), slice(150, None), 0.8))) == [("outlier", "medium")]
    assert rules(check(scale(prices(), slice(150, None), 0.43))) == [("outlier", "high")]


def test_flash_crash_only_in_the_low():
    df = prices()
    df.loc[80, "low"] *= 0.3
    assert rules(check(df)) == [("wick", "high")]


def test_short_series_uses_the_absolute_limit():
    assert rules(check(prices(n=10))) == []
    assert rules(check(scale(prices(n=10), slice(5, None), 0.43))) == [("outlier", "high")]


def test_ohlc_nonpositive_and_volume():
    df = prices()
    df.loc[10, ["high", "low"]] = df.loc[10, ["low", "high"]].to_numpy()
    df.loc[20, "volume"] = -5
    df.loc[30, "open"] = 0
    got = rules(check(df))
    assert {("ohlc", "high"), ("bad-volume", "high"), ("non-positive", "high")} <= set(got)


def test_negative_prices_allowed_when_configured():
    df = prices()[["date", "close"]]
    df["close"] -= df["close"].iloc[100]
    assert ("non-positive", "high") in rules(check(df))
    cfg = "datasets: [{path: 'data/*', allow_negative: true, disable: [outlier, spike, unadjusted-split, unit-error]}]"
    assert rules(check(df, cfg=cfg)) == []


def test_stale_prices():
    df = prices()
    df.loc[50:55, ["open", "high", "low", "close"]] = 100.0
    f = [f for f in check(df).findings if f.rule == "stale"]
    assert len(f) == 1 and f[0].count == 6


# --- gaps ---

def test_gap_severity_and_holidays():
    df = prices()
    assert one(check(df.drop(index=[50])), "gap").severity == "medium"
    f = one(check(df.drop(index=range(50, 57))), "gap")
    assert (f.severity, f.count) == ("high", 7)


def test_row_on_a_holiday():
    df = prices()
    extra = df[df["date"] == "2023-07-03"].assign(date="2023-07-04")
    df = pd.concat([df, extra]).sort_values("date")
    assert "2023-07-04" in one(check(df), "off-calendar").message


@pytest.mark.parametrize("calendar,expected", [("24/7", "24/7"), ("weekdays", "weekdays"), ("NYSE", "NYSE")])
def test_calendar_is_inferred(calendar, expected):
    r = check(prices(calendar=calendar, n=300))
    assert r.info["calendar"] == f"{expected} (inferred)"
    assert rules(r) == []


def test_named_exchange_calendar():
    cfg = "defaults: {calendar: LSE}"
    assert rules(check(prices(calendar="LSE"), cfg=cfg)) == []
    assert ("gap", "medium") in rules(check(prices(calendar="NYSE"), cfg=cfg))


def test_weekly_and_monthly_data_have_no_gaps():
    for freq in ("W-FRI", "ME", "QE"):
        df = prices(n=60)
        df["date"] = pd.date_range("2010-01-01", periods=60, freq=freq).strftime("%Y-%m-%d")
        assert rules(check(df)) == []


def intraday(days=30, freq="5min", lunch=False):
    stamps = [t for d in calendars.sessions("NYSE", pd.Timestamp("2023-01-03"), pd.Timestamp("2023-12-29"))[:days]
              for t in pd.date_range(d + pd.Timedelta("9h30min"), d + pd.Timedelta("15h55min"), freq=freq)
              if not (lunch and t.hour == 12)]
    df = prices(n=250)
    out = pd.concat([df] * (len(stamps) // 250 + 1), ignore_index=True)[:len(stamps)]
    rng = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, len(stamps))))
    return out.assign(date=[str(t) for t in stamps], open=close, high=close * 1.001, low=close * 0.999, close=close)


def test_intraday_gap():
    df = intraday()
    r = check(df)
    assert r.info["bar"] == "5min" and rules(r) == []
    f = one(check(df.drop(index=range(200, 210))), "gap")
    assert f.count == 10 and "5min" in f.message


def test_scheduled_lunch_break_is_not_a_gap():
    assert rules(check(intraday(lunch=True))) == []


# --- corporate actions ---

def with_dividend(adjust=True):
    df = prices().assign(dividend=0.0)
    df.loc[120, "dividend"] = 1.5
    factor = 1 - 1.5 / df["close"][119] if adjust else 1.0
    df["adj_close"] = df["close"] * np.where(df.index < 120, factor, 1.0)
    return df


def test_dividend_adjustment():
    assert rules(check(with_dividend())) == []
    f = one(check(with_dividend(adjust=False)), "dividend-unadjusted")
    assert (f.severity, f.when()) == ("high", with_dividend()["date"][120])


def test_unexplained_adjustment():
    df = with_dividend()
    df.loc[:59, "adj_close"] *= 0.97
    f = one(check(df), "adjustment-mismatch")
    assert f.severity == "medium" and f.when() == df["date"][60]


def test_close_glitch_hidden_by_a_good_adjusted_close():
    df = prices()
    df["adj_close"] = df["close"]
    df.loc[70, "close"] *= 1.05
    df.loc[70, "high"] *= 1.06
    assert rules(check(df)) == [("adjustment-mismatch", "high")]


def test_adjusted_split_in_raw_close_is_fine():
    df = scale(prices(), slice(150, None), 0.5)
    df["adj_close"] = df["close"] * np.where(df.index < 150, 0.5, 1.0)
    df["split"] = np.where(df.index == 150, 2.0, 1.0)
    assert rules(check(df)) == []


# --- structure ---

def test_duplicates_and_order():
    df = prices()
    same = pd.concat([df, df.iloc[[5]]])
    assert ("duplicate", "medium") in rules(check(same))
    assert ("unsorted", "low") in rules(check(same))
    clash = pd.concat([df.iloc[:6], df.iloc[[5]].assign(close=101.0), df.iloc[6:]])
    assert ("duplicate", "high") in rules(check(clash))


def test_newest_first_is_fine():
    assert rules(check(prices().iloc[::-1])) == []


def test_future_date():
    df = prices()
    df.loc[249, "date"] = "2099-01-05"
    assert ("future-date", "high") in rules(check(df))
