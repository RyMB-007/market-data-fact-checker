import numpy as np
import pandas as pd
from helpers import check, csv, one, prices, rules


def test_appending_rows_is_clean():
    df = prices()
    assert rules(check(df, base=df.iloc[:200])) == []


def test_known_problems_do_not_block():
    df = prices()
    df.loc[100, ["open", "high", "low", "close"]] *= 0.4
    r = check(df, base=df.iloc[:200])
    assert rules(r) == [] and rules(r, known=True) == [("spike", "high")]
    df.loc[230, ["open", "high", "low", "close"]] *= 0.4
    r = check(df, base=df.iloc[:200])
    assert rules(r) == [("spike", "high")] and r.count("high") == 1


def test_rewritten_history():
    df = prices()
    new = df.copy()
    new.loc[60, "close"] *= 1.0005
    f = one(check(new, base=df), "history-rewritten")
    assert (f.severity, f.count, f.column) == ("medium", 1, "close")
    new.loc[60, ["open", "high", "low", "close"]] *= 0.4
    f = one(check(new, base=df), "history-rewritten")      # one finding, not four
    assert (f.severity, f.column) == ("high", "open,high,low,close")


def test_routine_readjustment_is_low():
    df = prices()
    df["adj_close"] = df["close"]
    new = df.copy()
    new.loc[:199, "adj_close"] *= 0.985
    f = one(check(new, base=df), "history-rewritten")
    assert f.severity == "low" and "0.985" in f.message


def test_removed_rows():
    two = pd.concat([prices("AAA"), prices("BBB", seed=1)])
    assert one(check(prices("AAA"), base=two), "rows-removed").symbol == "BBB"
    df = prices()
    assert ("rows-removed", "high") in rules(check(df.drop(index=[50]), base=df))
    assert rules(check(df.iloc[10:], base=df)) == [("rows-removed", "low")]     # rolling window


def test_schema_drift():
    df = prices()
    assert rules(check(df.drop(columns="volume"), base=df)) == [("schema-drift", "high")]
    assert rules(check(df.assign(vendor="x"), base=df)) == [("schema-drift", "low")]
    f = one(check(df.rename(columns={"close": "PX_LAST"}), base=df), "schema-drift")
    assert f.severity == "medium" and "PX_LAST" in f.message
    us = df.assign(date=pd.to_datetime(df["date"]).dt.strftime("%m/%d/%Y"))
    assert rules(check(us, base=df)) == [("schema-drift", "medium")]


def test_losing_the_price_column_is_not_a_skip():
    df = prices()
    r = check(df.drop(columns="close"), base=df)
    assert not r.skipped and rules(r) == [("missing-column", "high")]


def test_deleted_and_renamed_files():
    from factchecker import config, pipeline
    df = prices().drop(columns="symbol")
    cfg = config.Config()
    assert rules(pipeline.check("a.csv", None, cfg, csv(df), "a.csv")) == [("dataset-deleted", "medium")]
    assert rules(pipeline.check("b.csv", csv(df), cfg, csv(df), "a.csv")) == []


def test_value_blanked_out():
    df = prices()
    new = df.copy()
    new.loc[60, "close"] = np.nan
    assert one(check(new, base=df), "history-rewritten").severity == "high"
