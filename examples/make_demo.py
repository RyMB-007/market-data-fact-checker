"""Build the demo: a clean price file, a copy with realistic vendor glitches, and the report.

    python examples/make_demo.py examples/demo

The symbols and prices are made up.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from factchecker import calendars, config, pipeline, report  # noqa: E402

SYMBOLS = {"ACME": (142.0, 0.012), "BOLT": (58.0, 0.018), "CRUX": (310.0, 0.010), "DYNE": (24.0, 0.022)}


def clean() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    days = calendars.sessions("NYSE", pd.Timestamp("2023-01-03"), pd.Timestamp("2023-12-29"))
    frames = []
    for sym, (start, vol) in SYMBOLS.items():
        n = len(days)
        close = start * np.exp(np.cumsum(rng.standard_t(5, n) * vol * 0.75))
        open_ = close * np.exp(rng.normal(0, vol / 3, n))
        top, bottom = np.maximum(open_, close), np.minimum(open_, close)
        dividend = np.zeros(n)
        if sym in ("ACME", "CRUX"):
            dividend[[30, 93, 156, 219]] = round(start * 0.008, 2)
        # Back-adjust: every price before an ex-date shrinks by dividend / previous close.
        step = np.ones(n)
        step[:-1] = 1 - dividend[1:] / close[:-1]
        factor = np.cumprod(step[::-1])[::-1]
        frames.append(pd.DataFrame({
            "date": days.strftime("%Y-%m-%d"), "symbol": sym, "open": open_.round(2),
            "high": (top * (1 + rng.uniform(0.001, vol / 2, n))).round(2),
            "low": (bottom * (1 - rng.uniform(0.001, vol / 2, n))).round(2),
            "close": close.round(2), "adj_close": (close.round(2) * factor).round(4),
            "volume": rng.integers(400_000, 6_000_000, n), "dividend": dividend}))
    return pd.concat(frames, ignore_index=True)


def broken(df: pd.DataFrame) -> pd.DataFrame:
    df = df.astype(object)

    def at(sym, i):
        return df.index[df["symbol"] == sym][i]
    prices = ["open", "high", "low", "close", "adj_close"]

    # Flash crash: one BOLT bar prints 60% too low, then recovers.
    df.loc[at("BOLT", 120), ["low", "close", "adj_close"]] *= 0.4
    # DYNE splits 2-for-1 and the feed never adjusts the earlier prices.
    late = df.index[df["symbol"] == "DYNE"][180:]
    df.loc[late, prices] = (df.loc[late, prices].astype(float) / 2).round(4)
    # ACME's August dividend is missing from adj_close (earlier prices are off by the same amount).
    ex, before = at("ACME", 156), df.index[df["symbol"] == "ACME"][:156]
    df.loc[before, "adj_close"] = (df.loc[before, "adj_close"].astype(float)
                                   / (1 - df.loc[ex, "dividend"] / df.loc[ex - 1, "close"])).round(4)
    # High and low swapped on one bar.
    i = at("CRUX", 60)
    df.loc[i, ["high", "low"]] = df.loc[i, ["low", "high"]].to_numpy()
    # The last month arrives in another date format, with thousands separators in volume.
    tail = df["date"] >= "2023-12-01"
    df.loc[tail, "date"] = pd.to_datetime(df.loc[tail, "date"]).dt.strftime("%m/%d/%Y")
    df.loc[tail, "volume"] = df.loc[tail, "volume"].map("{:,}".format)
    # An outage: CRUX loses seven sessions.
    return df.drop([at("CRUX", k) for k in range(200, 207)])


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    good = clean()
    good.to_csv(out / "prices_clean.csv", index=False, lineterminator="\n")
    broken(good).to_csv(out / "prices_bad.csv", index=False, lineterminator="\n")
    cfg = config.Config()
    result = pipeline.check("data/prices.csv", (out / "prices_bad.csv").read_bytes(), cfg,
                            (out / "prices_clean.csv").read_bytes())
    (out / "sample-report.md").write_text(
        report.markdown([result], pipeline.failed([result], "high"), "high"), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "examples/demo"))
