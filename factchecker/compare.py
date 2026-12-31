"""Checks that need two revisions: did this commit quietly change the past?"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .checks import _finish, _num
from .config import Settings
from .load import PRICES, Dataset, shape_name
from .model import Finding, fmt_ts

SAME = 1e-6             # relative; float round-trips are not edits


def run(base: Dataset, head: Dataset, cfg: Settings) -> list:
    return _finish(_schema(base, head) + _history(base, head, cfg), cfg)


def _schema(base: Dataset, head: Dataset) -> list:
    out = []
    lost = {c: r for r, c in base.roles.items() if r not in head.roles}
    wide = "close" not in base.roles
    for c in base.columns:
        if c not in head.columns and not wide:
            renamed = next((r for r, old in base.roles.items() if old == c and r in head.roles), None)
            if renamed:
                out.append(Finding("schema-drift", "medium", f"column `{c}` is now `{head.roles[renamed]}`", column=c))
            else:
                out.append(Finding("schema-drift", "high" if c in lost else "medium",
                                   f"column `{c}` was removed", column=c))
        elif c in head.columns:
            a, b = base.columns[c], head.columns[c]
            if a != b and "empty" not in (a, b):
                out.append(Finding("schema-drift", "medium", f"column `{c}` changed from {a} to {b}", column=c))
    gone = set(base.roles.values()) - set(head.columns)
    for c in head.columns:
        if c not in base.columns and not wide and not (gone and c in head.roles.values()):
            out.append(Finding("schema-drift", "low", f"new column `{c}`", column=c))
    if base.date_shape and head.date_shape and base.date_shape != head.date_shape:
        out.append(Finding("schema-drift", "medium",
                           f"dates changed from {_shape(base)} to {_shape(head)}", column=head.roles["date"]))
    return out


def _shape(ds: Dataset) -> str:
    return {"native": "native timestamps", "custom": "the configured format"}.get(ds.date_shape) or shape_name(ds.date_shape)


def _bars(ds: Dataset) -> pd.DataFrame:
    df = ds.df[ds.df["ts"].notna()]
    return df.drop_duplicates(["symbol", "ts"]).set_index(["symbol", "ts"]).sort_index()


def _history(base: Dataset, head: Dataset, cfg: Settings) -> list:
    a, b = _bars(base), _bars(head)
    # A file without a symbol column is keyed by file name; a rename must not look like new data.
    if "symbol" not in base.roles and "symbol" not in head.roles and "close" in base.roles and "close" in head.roles:
        a.index = a.index.set_levels([str(s) for s in b.index.levels[0][:1]] * len(a.index.levels[0]), level=0)
    out = []
    gone = a.index.difference(b.index)
    starts = b.index.to_frame(index=False).groupby("symbol")["ts"].min()
    for sym, ts in gone.to_frame(index=False).groupby("symbol")["ts"]:
        n, lo, hi = len(ts), ts.min(), ts.max()
        if sym not in starts:
            out.append(Finding("rows-removed", "high", f"symbol no longer in the file ({n} rows)", sym, lo, hi, count=n))
        elif hi < starts[sym]:
            out.append(Finding("rows-removed", "low",
                               f"{n} oldest row(s) dropped; history now starts {fmt_ts(starts[sym])}", sym, lo, hi, count=n))
        else:
            out.append(Finding("rows-removed", "high", f"{n} existing row(s) removed", sym, lo, hi, count=n))

    both = a.index.intersection(b.index)
    edits: dict = {}       # one edit usually touches several price columns: report it once
    for col in (*PRICES, "volume"):
        if col not in a or col not in b or both.empty:
            continue
        old, new = a.loc[both, col], b.loc[both, col]
        changed = ((new - old).abs() > SAME * old.abs().clip(lower=1e-9)) | (old.notna() & new.isna())
        if not changed.any():
            continue
        frame = pd.DataFrame({"old": old, "new": new, "row": b.loc[both, "row"]})[changed]
        frame.columns.name = col
        for sym, f in frame.groupby(level=0):
            e = _restated(sym, f.droplevel(0), old.loc[sym], cfg)
            edits.setdefault((sym, e.severity, e.start, e.end, e.count), []).append((col, e))
    for group in edits.values():
        first = group[0][1]
        first.message = ", ".join(f"`{c}`" for c, _ in group) + f": {first.message}"
        first.column = ",".join(c for c, _ in group)
        out.append(first)
    return out


def _restated(sym: str, f: pd.DataFrame, history: pd.Series, cfg: Settings) -> Finding:
    """`f` holds the old and new values of one column that differ; `history` is every old value."""
    ratio = f["new"] / f["old"].where(f["old"] != 0)
    n, lo, hi = len(f), f.index[0], f.index[-1]
    row = None if pd.isna(f["row"].iloc[0]) else int(f["row"].iloc[0])
    kw = dict(symbol=sym, start=lo, end=hi if n > 1 else None, row=row, count=n)
    mid = ratio.median()
    whole_prefix = n >= 5 and (history.index <= hi).sum() == n
    if whole_prefix and ratio.notna().all() and (abs(ratio / mid - 1) < 0.005).all():
        return Finding("history-rewritten", "low",
                       f"rescaled by {mid:.6g} up to {fmt_ts(hi)}: looks like a dividend or split adjustment", **kw)
    size = (ratio - 1).abs().fillna(np.inf)
    worst = int(np.argmax(size.to_numpy()))
    severity = "low" if f.columns.name == "volume" else "high" if size.iloc[worst] >= cfg.min_move else "medium"
    new = f["new"].iloc[worst]
    return Finding("history-rewritten", severity,
                   f"{n} existing value(s) changed; largest {_num(f['old'].iloc[worst])} → "
                   f"{'empty' if pd.isna(new) else _num(new)} on {fmt_ts(f.index[worst])}", **kw)
