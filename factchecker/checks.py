"""The checks that run on a single revision of a dataset."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import calendars
from .config import Settings
from .load import Dataset
from .model import Finding, fmt_ts

SPLITS = (2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 30, 40, 50)
SPIKE_BARS = 3          # a bad tick that lasts longer looks like a level shift
MIN_RETURNS = 20        # below this there is no meaningful distribution
LOCAL_WINDOW = 41
REVERT = 0.25           # reverted = back within 25% of the size of the jump
DAY = pd.Timedelta(days=1)


def run(ds: Dataset, cfg: Settings) -> tuple[list, dict]:
    """All findings for one dataset, plus facts for the report."""
    out = list(ds.findings)
    df = ds.df
    info = {"rows": len(df), "symbols": int(df["symbol"].nunique()), "calendar": cfg.calendar}
    dated = df[df["ts"].notna()]
    if dated.empty:
        return _finish(out, cfg), info
    info.update(start=dated["ts"].min(), end=dated["ts"].max())

    dates = pd.DatetimeIndex(dated["ts"].dt.normalize().unique())
    groups = {s: g for s, g in dated.groupby("symbol", sort=True) if s != ""}
    bar = _bar_size(groups)
    info["bar"] = _bar_name(bar)
    daily_or_finer = bar is not None and bar <= 4 * DAY
    calendar, guessed = cfg.calendar, cfg.calendar == "auto"
    if guessed:
        calendar = calendars.infer(dates) if daily_or_finer else "weekdays"
    info["calendar"] = calendar + (" (inferred)" if guessed else "")
    expected = calendars.sessions(calendar, dates.min(), dates.max()) if daily_or_finer else None

    limit = pd.Timestamp.now() + 2 * DAY
    for sym, g in groups.items():
        out += _structure(sym, g, limit)
        bars = g.sort_values("ts", kind="stable").drop_duplicates("ts")
        if expected is not None:
            out += _missing_sessions(sym, bars, expected, calendar, guessed, cfg)
            out += _missing_intraday(sym, bars, calendar)
        out += _bar_sanity(sym, bars, cfg)
        jumps = _jumps(sym, bars, cfg)
        out += jumps
        out += _wicks(sym, bars, cfg, {f.start for f in jumps})
        out += _stale(sym, bars, cfg, bar)
        if "adj_close" in bars:
            out += _adjustments(sym, bars, {f.start for f in jumps})
    return _finish(out, cfg), info


def _finish(out: list, cfg: Settings) -> list:
    out = [f for f in out if f.rule not in cfg.disable]
    for f in out:
        f.severity = cfg.severity.get(f.rule, f.severity)
    return out


def _row(r) -> "int | None":
    return None if pd.isna(r) else int(r)


def _at(rule, severity, message, sym, g, i, **kw) -> Finding:
    return Finding(rule, severity, message, sym, g["ts"].iloc[i], row=_row(g["row"].iloc[i]), **kw)


def _num(x: float) -> str:
    return f"{x:,.2f}" if abs(x) >= 100 else f"{x:.6g}"


def _pct(ratio: float) -> str:
    return f"{(ratio - 1) * 100:+,.1f}%"


# --- structure -------------------------------------------------------------

def _structure(sym, g, limit) -> list:
    out = []
    ts = g["ts"]
    if (late := ts > limit).any():
        i = int(np.argmax(late))
        out.append(_at("future-date", "high", f"{late.sum()} row(s) dated in the future", sym, g, i,
                       count=int(late.sum())))
    if not ts.is_monotonic_increasing and not ts.is_monotonic_decreasing:
        # Direction is whichever most rows follow, so newest-first files are fine.
        step = ts.diff().dropna()
        wrong = step < pd.Timedelta(0) if (step > pd.Timedelta(0)).sum() >= (step < pd.Timedelta(0)).sum() \
            else step > pd.Timedelta(0)
        i = int(np.argmax(wrong.to_numpy())) + 1
        out.append(_at("unsorted", "low", f"timestamps go backwards {wrong.sum()} time(s)", sym, g, i,
                       count=int(wrong.sum())))
    dup = g[ts.duplicated(keep=False)]
    if len(dup):
        values = [c for c in dup.columns if c not in ("row", "symbol", "ts")]
        for when, rows in dup.groupby("ts"):
            conflict = len(rows[values].drop_duplicates()) > 1
            closes = rows["close"].dropna().unique()
            detail = f" with different closes ({', '.join(_num(c) for c in closes[:3])})" if len(closes) > 1 else \
                     " with different values" if conflict else ", identical"
            out.append(Finding("duplicate", "high" if conflict else "medium", f"{len(rows)} rows{detail}",
                               sym, when, row=_row(rows["row"].iloc[1]), count=len(rows) - 1))
    empty = g[[c for c in ("open", "high", "low", "close", "adj_close") if c in g]].isna()
    if (null := empty.any(axis=1).to_numpy()).any():
        n, where = int(null.sum()), np.flatnonzero(null)
        cols = ", ".join(f"`{c}`" for c in empty.columns[empty.any()])
        out.append(_at("missing-value", "medium", f"{n} row(s) with empty {cols}", sym, g, where[0],
                       end=g["ts"].iloc[where[-1]] if n > 1 else None, count=n))
    return out


# --- time-series gaps ------------------------------------------------------

def _bar_size(groups: dict):
    """The most common spacing between bars, over all symbols."""
    steps = [d[d > pd.Timedelta(0)] for d in
             (g["ts"].sort_values().diff().dropna() for g in list(groups.values())[:200])]
    steps = pd.concat(steps) if steps else pd.Series(dtype="timedelta64[ns]")
    if steps.empty:
        return None
    if steps.median() >= 5 * DAY:            # weekly, monthly: months differ in length
        return steps.median()
    return steps.mode().iloc[0]


def _bar_name(bar) -> str:
    if bar is None:
        return "single bar"
    if bar >= DAY:
        d = bar / DAY
        return "daily" if d <= 4 else "weekly" if d <= 10 else "monthly" if d <= 45 else "quarterly or longer"
    s = int(bar.total_seconds())
    return f"{s // 3600}h" if s >= 3600 and s % 3600 == 0 else f"{s // 60}min" if s >= 60 and s % 60 == 0 else f"{bar.total_seconds():g}s"


def _missing_sessions(sym, g, expected, calendar, guessed, cfg) -> list:
    out = []
    days = pd.DatetimeIndex(g["ts"].dt.normalize().unique())
    window = expected[(expected >= days[0]) & (expected <= days[-1])]
    absent = np.flatnonzero(~window.isin(days))
    for run in np.split(absent, np.flatnonzero(np.diff(absent) > 1) + 1) if len(absent) else []:
        n = len(run)
        severity = "high" if n >= cfg.gap_high else "medium"
        hint = ""
        if guessed and calendar in ("weekdays", "24/5") and n <= 2:
            severity, hint = "low", " (may be a local holiday; set `calendar`)"
        out.append(Finding("gap", severity, f"{n} missing session(s){hint}", sym,
                           window[run[0]], window[run[-1]], count=n))
    closed = days[~days.isin(window)]
    if calendar == "24/5":
        closed = closed[closed.dayofweek != 6]
    if len(closed):
        first = g[g["ts"].dt.normalize().isin(closed)].iloc[0]
        out.append(Finding("off-calendar", "medium",
                           f"{len(closed)} day(s) with data while {calendar} is closed: "
                           + ", ".join(fmt_ts(d) for d in closed[:3]) + ("…" if len(closed) > 3 else ""),
                           sym, closed[0], closed[-1], row=_row(first["row"]), count=len(closed)))
    return out


def _missing_intraday(sym, g, calendar) -> list:
    ts = g["ts"]
    step = ts.diff()
    fine = step[step < DAY]
    if len(fine) < MIN_RETURNS:
        return []
    bar = fine.mode().iloc[0]
    if (fine == bar).mean() < 0.5 or fine.median() >= DAY:
        return []                             # ticks or irregular bars: no grid to check
    same_day = ts.dt.normalize() == ts.shift().dt.normalize()
    hole = (step > 1.5 * bar) & (same_day if calendar != "24/7" else step < 2 * DAY)
    if not hole.any():
        return []
    gaps = pd.DataFrame({"start": ts.shift()[hole] + bar, "end": ts[hole] - bar, "step": step[hole]})
    # The same hole on most days is a scheduled break (lunch in Tokyo, CME maintenance).
    slot = gaps["start"].dt.time.astype(str) + "|" + gaps["end"].dt.time.astype(str)
    share = slot.map(slot.value_counts()) / ts.dt.normalize().nunique()
    gaps = gaps[~((share > 0.5) & (slot.map(slot.value_counts()) >= 3))]
    out = []
    for r in gaps.itertuples():
        n = max(1, round(r.step / bar) - 1)
        out.append(Finding("gap", "medium", f"{n} missing {_bar_name(bar)} bar(s)", sym, r.start, r.end, count=n))
    return out


# --- prices ----------------------------------------------------------------

def _bar_sanity(sym, g, cfg) -> list:
    out = []
    prices = [c for c in ("open", "high", "low", "close", "adj_close") if c in g]
    if not cfg.allow_negative:
        for i in np.flatnonzero((g[prices] <= 0).any(axis=1)):
            row = g.iloc[i]
            bad = [c for c in prices if row[c] <= 0]
            out.append(_at("non-positive", "high", ", ".join(f"{c} = {_num(row[c])}" for c in bad), sym, g, i))
    if "high" in g and "low" in g:
        inner = g[[c for c in ("open", "close") if c in g]]
        slack = g["high"].abs() * 1e-6         # float noise from vendor adjustments
        for bad, text in (
            (g["high"] < g["low"] - slack, "high {high} is below low {low}"),
            ((g["high"] < inner.max(axis=1) - slack) & (g["high"] >= g["low"] - slack),
             "high {high} is below the open/close ({top})"),
            ((g["low"] > inner.min(axis=1) + slack) & (g["high"] >= g["low"] - slack),
             "low {low} is above the open/close ({bottom})"),
        ):
            for i in np.flatnonzero(bad):
                row = g.iloc[i]
                out.append(_at("ohlc", "high", text.format(
                    high=_num(row["high"]), low=_num(row["low"]), top=_num(inner.iloc[i].max()),
                    bottom=_num(inner.iloc[i].min())), sym, g, i, column=text.split()[0]))
    if "volume" in g:
        for i in np.flatnonzero(g["volume"] < 0):
            out.append(_at("bad-volume", "high", f"volume is {_num(g['volume'].iloc[i])}", sym, g, i, column="volume"))
        moved = (g["volume"] == 0) & (g["close"] != g["close"].shift()) & g["close"].shift().notna() & g["close"].notna()
        if (g["volume"] > 0).mean() > 0.5:     # indices and FX legitimately report no volume
            for i in np.flatnonzero(moved):
                out.append(_at("bad-volume", "low", "price moved on zero volume", sym, g, i, column="volume"))
    return out


def _mad_sigma(r: pd.Series) -> float:
    return 1.4826 * float((r - r.median()).abs().median())


def _sigma(r: pd.Series) -> np.ndarray:
    """Robust volatility per bar: the larger of whole-series and nearby.

    Taking the larger one keeps real turbulence (March 2020) from being flagged,
    and the median keeps the bad ticks themselves from inflating it.
    """
    center = r.rolling(LOCAL_WINDOW, center=True, min_periods=10).median()
    local = 1.4826 * (r - center).abs().rolling(LOCAL_WINDOW, center=True, min_periods=10).median()
    return np.maximum(np.maximum(local.fillna(0).to_numpy(), _mad_sigma(r)), 1e-5)


def _jumps(sym, g, cfg) -> list:
    """Classify impossible moves: bad tick, unadjusted split, unit error or outlier."""
    col = "adj_close" if "adj_close" in g else "close"
    g = g[g[col] > 0]
    p = g[col].to_numpy()
    if len(p) < 2:
        return []
    r = pd.Series(np.diff(np.log(p)))
    enough = len(r) >= MIN_RETURNS
    sigma = _sigma(r) if enough else np.full(len(r), np.nan)
    move = np.abs(np.exp(r.to_numpy()) - 1)
    z = np.abs(r.to_numpy()) / sigma
    impossible = z > cfg.outlier_z if enough else move >= cfg.max_move
    split = g["split"].to_numpy() if "split" in g else np.ones(len(p))

    out, skip = [], -1
    for k in np.flatnonzero(impossible & (move >= min(cfg.spike_min_move, cfg.min_move))):
        i = k + 1
        if i <= skip:
            continue
        ratio, before = p[i] / p[i - 1], p[i - 1]
        how = f"{z[k]:.0f}σ" if enough else "too few bars for a σ"
        text = f"`{col}` {_num(before)} → {_num(p[i])} ({_pct(ratio)}, {how})"

        back = next((j for j in range(i + 1, min(i + 1 + SPIKE_BARS, len(p)))
                     if abs(np.log(p[j] / before)) < REVERT * abs(np.log(ratio))), None)
        if back is not None:
            n = back - i
            severity = "high" if move[k] >= cfg.min_move else "medium"
            out.append(_at("spike", severity, f"{text}, back to {_num(p[back])} {n} bar(s) later", sym, g, i,
                           end=g["ts"].iloc[back - 1] if n > 1 else None, column=col, count=n))
            skip = back
            continue
        if move[k] < cfg.min_move:
            continue
        factor = max(ratio, 1 / ratio)
        slack = float(np.clip(2.5 * sigma[k], 0.01, 0.05)) if enough else 0.03
        if split[i] > 0 and split[i] != 1:
            known = max(split[i], 1 / split[i])
            if abs(np.log(factor / known)) < max(slack, 0.05):
                out.append(_at("unadjusted-split", "medium",
                               f"{text}: matches the recorded {split[i]:g} split; prices are not adjusted for it",
                               sym, g, i, column=col))
                continue
        if (unit := next((u for u in (100, 1000) if abs(np.log(factor / u)) < 0.1), None)):
            out.append(_at("unit-error", "high", f"{text}: a factor of {unit}, e.g. cents or pence read as whole units",
                           sym, g, i, column=col))
        elif (s := next((s for s in SPLITS if abs(np.log(factor / s)) < slack), None)):
            label = f"{s:g}-for-1" if ratio < 1 else f"1-for-{s:g}"
            out.append(_at("unadjusted-split", "high",
                           f"{text}: consistent with an unadjusted {label} split", sym, g, i, column=col))
        else:
            out.append(_at("outlier", "high" if move[k] >= cfg.max_move else "medium", text, sym, g, i, column=col))
    return out


def _wicks(sym, g, cfg, flagged: set) -> list:
    """Flash crashes that only show in the high or low, while the close looks fine."""
    if not {"high", "low", "close"} <= set(g.columns):
        return []
    body = g[[c for c in ("open", "close") if c in g]]
    out = []
    for col, edge, size in (("low", body.min(axis=1), body.min(axis=1) / g["low"]),
                            ("high", body.max(axis=1), g["high"] / body.max(axis=1))):
        w = np.log(size.where((g["low"] > 0) & (edge > 0) & (size >= 1)))
        if w.notna().sum() < MIN_RETURNS:
            continue
        # Range of a normal bar, whole-series or nearby, whichever is larger.
        rng = np.log((g["high"] / g["low"]).where((g["low"] > 0) & (g["high"] >= g["low"])))
        near = rng.rolling(LOCAL_WINDOW, center=True, min_periods=10).median()
        typical = np.maximum(near.fillna(0), rng.median()).clip(lower=1e-5)
        move = 1 - np.exp(-w) if col == "low" else np.exp(w) - 1
        for i in np.flatnonzero((w > cfg.outlier_z / 2 * typical) & (move >= cfg.min_move)):
            if g["ts"].iloc[i] in flagged:
                continue
            out.append(_at("wick", "high" if move.iloc[i] >= cfg.max_move else "medium",
                           f"{col} {_num(g[col].iloc[i])} is {move.iloc[i]:.0%} away from the open/close "
                           f"({_num(edge.iloc[i])}), {w.iloc[i] / typical.iloc[i]:.0f}× a normal bar's range",
                           sym, g, i, column=col))
    return out


def _stale(sym, g, cfg, bar) -> list:
    if bar is None or bar > 4 * DAY and not cfg.stale_bars:
        return []
    need = cfg.stale_bars or (5 if bar >= DAY else 60)
    g = g[g["close"].notna()]
    p = g["close"].to_numpy()
    if not len(p):
        return []
    starts = np.flatnonzero(np.r_[True, p[1:] != p[:-1]])
    lengths = np.diff(np.r_[starts, len(p)])
    out = []
    for i, n in zip(starts[lengths >= need], lengths[lengths >= need]):
        out.append(_at("stale", "medium", f"close stuck at {_num(p[i])} for {n} bars", sym, g, i,
                       end=g["ts"].iloc[i + n - 1], column="close", count=int(n)))
    return out


# --- corporate actions -----------------------------------------------------

def _adjustments(sym, g, flagged: set) -> list:
    """adj_close / close may only change on a dividend or split, by the right amount."""
    g = g[(g["close"] > 0) & (g["adj_close"] > 0)]
    if len(g) < 2:
        return []
    close, adj = g["close"].to_numpy(), g["adj_close"].to_numpy()
    factor = adj / close
    step = factor[1:] / factor[:-1] - 1
    # Prices rounded to cents make the factor jitter; ignore moves that small.
    noise = 0.012 / np.minimum(close, adj)
    noise = noise[1:] + noise[:-1] + 1e-4
    has_div = "dividend" in g and (g["dividend"] > 0).any()
    div = g["dividend"].fillna(0).to_numpy() if "dividend" in g else np.zeros(len(g))
    split = g["split"].fillna(1).replace(0, 1).to_numpy() if "split" in g else np.ones(len(g))

    out, skip = [], -1
    for i in range(1, len(g)):
        got, tol = step[i - 1], noise[i - 1]
        if i <= skip or g["ts"].iloc[i] in flagged or split[i] != 1:
            continue
        if div[i] > 0:
            want = div[i] / close[i - 1]
            if want >= 1:
                out.append(_at("adjustment-mismatch", "high",
                               f"dividend {_num(div[i])} is larger than the previous close {_num(close[i - 1])}",
                               sym, g, i, column="dividend"))
                continue
            want = 1 / (1 - want) - 1
            if want <= 2 * tol:
                continue                       # too small to see through rounding
            if abs(got) < 0.25 * want:
                out.append(_at("dividend-unadjusted", "high",
                               f"dividend of {_num(div[i])} ({div[i] / close[i - 1]:.2%}) is not reflected in "
                               "`adj_close`; the ex-date drop will look like a loss", sym, g, i, column="adj_close"))
            elif abs(got - want) > 0.5 * want + tol:
                out.append(_at("adjustment-mismatch", "medium",
                               f"adjustment on the ex-date is {got:+.2%}, but a dividend of {_num(div[i])} implies {want:+.2%}",
                               sym, g, i, column="adj_close"))
        elif abs(got) > 10 * tol or (has_div and abs(got) > 2 * tol):
            back = next((j for j in range(i + 1, min(i + 1 + SPIKE_BARS, len(g)))
                         if abs(factor[j] / factor[i - 1] - 1) < REVERT * abs(got) + noise[j - 1]), None)
            if back is not None:
                out.append(_at("adjustment-mismatch", "high",
                               f"`adj_close` and `close` disagree by {got:+.2%} for {back - i} bar(s), then agree again",
                               sym, g, i, column="adj_close"))
                skip = back
            elif has_div:
                out.append(_at("adjustment-mismatch", "medium",
                               f"adjustment changes by {got:+.2%} with no dividend or split recorded",
                               sym, g, i, column="adj_close"))
    return out
