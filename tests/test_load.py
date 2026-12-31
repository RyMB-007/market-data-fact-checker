import io
import json

import pandas as pd
import pytest
from helpers import as_json, check, csv, one, prices, rules


def parquet(df):
    buf = io.BytesIO()
    df.to_parquet(buf)
    return buf.getvalue()


DF = prices()
RECORDS = as_json(DF)
TYPED = DF.assign(date=pd.to_datetime(DF["date"]))


@pytest.mark.parametrize("path,blob", [
    ("p.csv", csv(DF)),
    ("p.csv", b"\xef\xbb\xbf" + csv(DF)),
    ("p.csv", DF.to_csv(index=False, sep=";").encode()),
    ("p.csv", DF.set_index("date").rename_axis(None).to_csv().encode()),
    ("p.tsv", DF.to_csv(index=False, sep="\t").encode()),
    ("p.parquet", parquet(TYPED)),
    ("p.parquet", parquet(TYPED.set_index("date"))),
    ("p.parquet", parquet(TYPED.set_index("date").rename_axis(None).tz_localize("America/New_York"))),
    ("p.json", RECORDS),
    ("p.json", json.dumps(DF.to_dict("list")).encode()),
    ("p.json", json.dumps({"status": "ok", "results": DF.to_dict("records")}).encode()),
    ("p.json", json.dumps({"Meta": {"1": "x"}, "Daily": {r["date"]: {"1. open": str(r["open"]), "4. close": str(r["close"])}
                                                         for r in DF.to_dict("records")}}).encode()),
    ("p.jsonl", b"\n".join(json.dumps(r).encode() for r in DF.to_dict("records"))),
])
def test_formats(path, blob):
    r = check(blob, path)
    assert not r.skipped and r.info["rows"] == 250 and r.info["bar"] == "daily"
    assert rules(r) == []


@pytest.mark.parametrize("make", [
    lambda t: t.strftime("%Y%m%d"), lambda t: int(t.strftime("%Y%m%d")), lambda t: t.strftime("%m/%d/%Y"),
    lambda t: t.strftime("%d-%b-%Y"), lambda t: int(t.timestamp()), lambda t: int(t.timestamp() * 1000),
    lambda t: t.strftime("%d.%m.%Y"),
    lambda t: str(t.tz_localize("America/New_York")),        # offset changes with DST
    lambda t: str(t.tz_localize("Asia/Tokyo")),              # must keep its local date
    lambda t: t.strftime("%Y-%m-%dT00:00:00Z"),
])
def test_date_layouts(make):
    df = DF.assign(date=[make(pd.Timestamp(d)) for d in DF["date"]])
    for r in (check(df), check(as_json(df), "p.json")):
        assert rules(r) == []
        assert str(r.info["start"].date()) == "2023-01-03"
        assert str(r.info["end"].date()) == DF["date"].iloc[-1]


def test_hourly_offsets_across_dst_have_no_gap_or_duplicate():
    t = pd.date_range("2023-10-20", periods=600, freq="h", tz="UTC").tz_convert("America/New_York")
    df = pd.DataFrame({"date": t.astype(str), "close": 100 + pd.Series(range(600)) * 0.01})
    r = check(df)
    assert rules(r) == [] and r.info["calendar"].startswith("24/7")


def test_mixed_date_layouts():
    df = DF.copy()
    df.loc[200:, "date"] = pd.to_datetime(df.loc[200:, "date"]).dt.strftime("%m/%d/%Y")
    r = check(df)
    f = one(r, "format-drift")
    assert (f.severity, f.count, f.row) == ("medium", 50, 202)
    assert rules(r) == [("format-drift", "medium")]      # still parsed, so no false gaps


@pytest.mark.parametrize("text", ["11:34", "soon", "2023-02-31", ""])
def test_unusable_dates(text):
    df = DF.copy()
    df.loc[7, "date"] = text
    f = one(check(df), "bad-date")
    assert (f.severity, f.row) == ("high", 9)


def test_day_and_month_first_mixed():
    df = DF.copy()
    t = pd.to_datetime(df["date"])
    df["date"] = [d.strftime("%d/%m/%Y" if i % 2 else "%m/%d/%Y") for i, d in enumerate(t)]
    assert ("bad-date", "high") in rules(check(df))


def test_numbers():
    df = DF.astype(object)
    df.loc[3, "close"] = f"${df.loc[3, 'close']}"
    df.loc[4, "volume"] = "1,234"
    r = check(df)
    assert rules(r) == [("format-drift", "medium")]
    df.loc[5, "close"] = "12,5"           # decimal comma or typo: never guess
    df.loc[6, "close"] = "inf"
    f = one(check(df), "bad-number")
    assert (f.severity, f.count, f.row) == ("high", 2, 7)


def test_missing_value():
    df = DF.astype(object)
    df.loc[9, ["open", "close"]] = ["", "N/A"]
    f = one(check(df), "missing-value")
    assert (f.severity, f.count, f.row) == ("medium", 1, 11)


def test_symbol_spelling():
    df = DF.copy()
    df.loc[100:110, "symbol"] = "aaa "
    r = check(df)
    assert r.info["symbols"] == 1 and rules(r) == [("format-drift", "medium")]


@pytest.mark.parametrize("name", ["AAPL.Close", "4. close", "Close/Last", "PX_LAST", "settlement_price"])
def test_column_names(name):
    r = check(DF.rename(columns={"close": name}))
    assert bool(r.skipped) == (name == "Close/Last")     # unknown names need `columns`


def test_adjusted_close_is_not_mistaken_for_close():
    df = DF.rename(columns={"close": "Adj. Close"}).assign(Close=DF["close"])
    assert rules(check(df)) == []


def test_explicit_columns():
    df = DF.rename(columns={"close": "weird"}).assign(price="n.a. text")
    cfg = "datasets: [{path: 'data/*', columns: {close: weird}}]"
    assert rules(check(df, cfg=cfg)) == []


def test_wide_layout():
    wide = pd.DataFrame({"date": DF["date"], **{s: prices(seed=i)["close"] for i, s in enumerate("ABCD")}})
    wide.loc[:50, "B"] = None            # listed later
    cfg = "defaults: {layout: wide}"
    r = check(wide, cfg=cfg)
    assert r.info["symbols"] == 4 and rules(r) == []
    wide.loc[120, "C"] *= 0.3
    assert one(check(wide, cfg=cfg), "spike").symbol == "C"


def test_unreadable():
    broken_csv = csv(DF) + b"1,2,3,4,5,6,7,8,9,10\n"
    assert rules(check(broken_csv)) == [("unreadable", "high")]
    assert rules(check(b"")) == [("unreadable", "high")]
    assert rules(check(b"PAR1 nope", "p.parquet")) == [("unreadable", "high")]


def test_other_files_are_skipped_unless_expected():
    blob = b'{"name": "app", "dependencies": {"x": "1"}}'
    assert check(blob, "package.json").skipped
    assert check(b"{not json", "tsconfig.json").skipped
    assert check(b"id,label\n1,a\n", "lookup.csv").skipped
    assert rules(check(blob, "data/p.json", "datasets: [{path: 'data/*'}]")) == [("missing-column", "high")]
