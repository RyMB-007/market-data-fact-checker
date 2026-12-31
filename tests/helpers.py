import json

import numpy as np
import pandas as pd

from factchecker import calendars, config, pipeline


def prices(symbol="AAA", n=250, seed=0, start="2023-01-03", vol=0.01, calendar="NYSE", level=100.0):
    rng = np.random.default_rng(seed)
    first = pd.Timestamp(start)
    days = calendars.sessions(calendar, first, first + pd.Timedelta(days=2 * n + 20))[:n]
    close = level * np.exp(np.cumsum(rng.normal(0, vol, n)))
    open_ = close * np.exp(rng.normal(0, vol / 4, n))
    return pd.DataFrame({
        "date": days.strftime("%Y-%m-%d"), "symbol": symbol, "open": open_,
        "high": np.maximum(open_, close) * 1.002, "low": np.minimum(open_, close) * 0.998,
        "close": close, "volume": rng.integers(1000, 9000, n)})


def csv(df) -> bytes:
    return df.to_csv(index=False).encode()


def check(data, path="data/p.csv", cfg="", base=None):
    blob = data if isinstance(data, bytes) else csv(data)
    old = csv(base) if isinstance(base, pd.DataFrame) else base
    return pipeline.check(path, blob, config.parse(cfg), old)


def rules(result, known=False):
    return sorted({(f.rule, f.severity) for f in result.findings if f.known == known})


def one(result, rule):
    found = [f for f in result.findings if f.rule == rule]
    assert len(found) == 1, [f.as_dict() for f in result.findings]
    return found[0]


def as_json(df) -> bytes:
    return json.dumps(df.to_dict("records")).encode()
