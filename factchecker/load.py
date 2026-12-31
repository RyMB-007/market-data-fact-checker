"""Read CSV / Parquet / JSON into one normalised shape without hiding problems.

Text files are read as strings on purpose. Letting pandas guess types would
silently turn "N/A" into NaN and a mixed-format date column into objects, which
are exactly the defects this tool exists to report.
"""
from __future__ import annotations

import gzip
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import numpy as np
import pandas as pd

from .config import ROLES, Settings
from .model import Finding

ALIASES = {
    "date": ["date", "datetime", "timestamp", "tradedate", "tradingdate", "tradingday", "asof",
             "asofdate", "pricedate", "bartime", "time", "ts", "t", "index", "day"],
    "symbol": ["symbol", "ticker", "sym", "ric", "isin", "cusip", "figi", "permno", "instrument",
               "securityid", "name"],
    "open": ["open", "openprice", "pxopen", "o"],
    "high": ["high", "highprice", "pxhigh", "h"],
    "low": ["low", "lowprice", "pxlow", "l"],
    "close": ["close", "closeprice", "closingprice", "pxlast", "pxclose", "settle", "settlement",
              "settlementprice", "last", "lastprice", "price", "px", "prc", "nav", "c"],
    "adj_close": ["adjclose", "adjustedclose", "adjcloseprice", "closeadj", "closeadjusted", "adjprice", "adjusted"],
    "volume": ["volume", "vol", "pxvolume", "sharesvolume", "v"],
    "dividend": ["dividend", "dividends", "dividendamount", "divcash", "cashdividend"],
    "split": ["split", "splits", "stocksplits", "splitcoefficient", "splitfactor", "splitratio"],
}
PRICES = ("open", "high", "low", "close", "adj_close")
NULLS = {"", "nan", "null", "none", "na", "n/a", "#n/a", "nat"}


class Unreadable(Exception):
    pass


class NotADataset(Exception):
    """Readable, but not price data (package.json, a lookup table, ...)."""


@dataclass
class Dataset:
    path: str
    df: pd.DataFrame          # ts, symbol, row + any of the price roles, in file order
    columns: dict             # original column -> "number" | "text" | "date"
    roles: dict               # role -> original column
    date_shape: str
    findings: list = field(default_factory=list)


def suffix(path: str) -> str:
    name = PurePosixPath(path).name.lower()
    return name.removesuffix(".gz").rpartition(".")[2]


# --- raw reading -----------------------------------------------------------

def read_raw(path: str, blob: bytes) -> pd.DataFrame:
    kind = suffix(path)
    try:
        if path.lower().endswith(".gz"):
            blob = gzip.decompress(blob)
        if not blob.strip():
            raise Unreadable("file is empty")
        if kind == "parquet":
            df = pd.read_parquet(io.BytesIO(blob))
            if df.index.name or isinstance(df.index, (pd.DatetimeIndex, pd.MultiIndex)):
                df = df.reset_index(names="index" if not any(df.index.names) else None)
        elif kind in ("json", "jsonl", "ndjson"):
            df = _read_json(blob.decode("utf-8-sig"), lines=kind != "json")
        else:
            df = _read_csv(blob)
    except (Unreadable, NotADataset):
        raise
    except Exception as e:  # any parser failure on repo data is a finding, not a crash
        raise Unreadable(f"{type(e).__name__}: {' '.join(str(e).split())[:200]}") from e
    df.columns = [str(c).strip() for c in df.columns]
    return df


def _read_csv(blob: bytes) -> pd.DataFrame:
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = blob.decode("latin-1")
    header = text.lstrip().split("\n", 1)[0]
    sep = max(",;\t|", key=header.count)
    df = pd.read_csv(io.StringIO(text), sep=sep, dtype=str, keep_default_na=False,
                     skip_blank_lines=False, index_col=False, on_bad_lines="error")
    df = df.rename(columns={c: "index" for c in df.columns if str(c) == "Unnamed: 0"})
    df["__line__"] = np.arange(2, len(df) + 2)
    blank = df.drop(columns="__line__").fillna("").eq("").all(axis=1)
    return df[~blank].reset_index(drop=True)


def _read_json(text: str, lines: bool) -> pd.DataFrame:
    if lines:
        data = []
        for n, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    data.append(json.loads(line))
                except ValueError as e:
                    raise Unreadable(f"line {n} is not valid JSON: {e}") from e
    else:
        data = json.loads(text)
    return _tabulate(data)


def _tabulate(data) -> pd.DataFrame:
    if isinstance(data, list) and data and all(isinstance(r, dict) for r in data):
        return pd.DataFrame(data)
    if isinstance(data, dict) and data:
        values = list(data.values())
        if all(isinstance(v, list) for v in values) and len({len(v) for v in values}) == 1:
            return pd.DataFrame(data)                                   # {"date": [...], ...}
        if all(isinstance(v, dict) for v in values) and all(re.match(r"\d{4}-?\d\d", k) for k in data):
            return pd.DataFrame.from_dict(data, orient="index").rename_axis("date").reset_index()
        for v in values:                                                # {"meta": .., "results": [..]}
            if isinstance(v, (list, dict)):
                try:
                    return _tabulate(v)
                except NotADataset:
                    pass
    raise NotADataset("JSON has no table of records")


# --- column mapping --------------------------------------------------------

def _norm(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())   # "5. adjusted close" -> adjustedclose


def map_columns(columns: list, explicit: dict) -> dict:
    roles = {}
    for role in ROLES:
        if role in explicit:
            if explicit[role] in columns:
                roles[role] = explicit[role]
            continue
        for alias in ALIASES[role]:
            hit = next((c for c in columns if _norm(c) == alias and c not in explicit.values()), None)
            if hit is not None:
                roles[role] = hit
                break
    for role in ROLES:                   # "AAPL.Close" -> close, once exact names are taken
        if role not in roles and role not in explicit:
            hit = next((c for c in columns if "." in c and c not in roles.values() and c not in explicit.values()
                        and _norm(c.rpartition(".")[2]) in ALIASES[role]), None)
            if hit is not None:
                roles[role] = hit
    if "close" not in roles and "adj_close" in roles and "close" not in explicit:
        roles["close"] = roles.pop("adj_close")
    return roles


# --- value parsing ---------------------------------------------------------

def _plain(s: pd.Series) -> pd.Series:
    s = s.astype(object)
    return s.where(s.notna(), "").astype(str)


def _examples(values: pd.Series) -> str:
    seen = [repr(str(v)[:30]) for v in values.drop_duplicates().head(3)]
    return ", ".join(seen)


def parse_number(s: pd.Series, name: str, rows: pd.Series, out: list, severe: bool = True) -> pd.Series:
    if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
        num = pd.to_numeric(s).astype("float64")
        bad, messy, text = pd.Series(False, s.index), pd.Series(False, s.index), s
    else:
        num = pd.to_numeric(s, errors="coerce").astype("float64")
        rest = num.isna()                      # only look closely at what didn't parse
        text = _plain(s.where(rest))
        stripped = text.str.strip()
        todo = rest & ~stripped.str.lower().isin(NULLS)
        clean = (stripped[todo].str.replace(r"^([-+]?)\s*[$€£¥]\s*", r"\1", regex=True)
                 .str.replace(r"^\((.*)\)$", r"-\1", regex=True))
        # Only well-formed thousands groups: "12,5" may be a decimal comma, so it stays unusable.
        grouped = clean.str.fullmatch(r"[-+]?\d{1,3}(,\d{3})+(\.\d+)?").astype(bool)
        clean = clean.where(~grouped, clean.str.replace(",", ""))
        num[todo] = pd.to_numeric(clean, errors="coerce").astype("float64")
        messy = todo & num.notna()
        bad = todo & num.isna()
    if (inf := np.isinf(num)).any():
        bad, num, text = bad | inf, num.mask(inf), _plain(s)
    if bad.any():
        out.append(Finding("bad-number", "high" if severe else "medium",
                           f"{bad.sum()} value(s) in `{name}` are not numbers: {_examples(text[bad])}",
                           column=name, row=_first(rows, bad), count=int(bad.sum())))
    if messy.any():
        out.append(Finding("format-drift", "medium",
                           f"{messy.sum()} value(s) in `{name}` carry currency signs or thousands "
                           f"separators: {_examples(text[messy])}",
                           column=name, row=_first(rows, messy), count=int(messy.sum())))
    return num


def _first(rows: pd.Series, mask: pd.Series):
    v = rows[mask].iloc[0]
    return None if pd.isna(v) else int(v)


def _shape(text: str) -> str:
    """'2024-01-05' -> 'Y-n-n', '1/5/2024' -> 'n/n/Y': the layout without the digits."""
    t = re.sub(r"(:\d\d)[.,]\d+", r"\1", text.strip())
    if m := re.search(r"(?<=\d)\s*(Z|UTC|GMT|[+-]\d\d:?\d\d)$", t):
        # a trailing "-2024" is a year ("05-01-2024"), not a UTC offset
        if m[1][0].isalpha() or ":" in t[:m.start()]:
            t = t[:m.start()] + "~"
    t = re.sub(r"\d+", lambda d: {4: "Y", 8: "D"}.get(len(d[0]), "n" if len(d[0]) <= 2 else "#"), t)
    t = re.sub(r"[A-Za-z]{3,}", "Mon", t)
    return re.sub(r":n:n", ":n", t)     # with and without seconds is the same layout


_SHAPE_NAMES = {"Y-n-n": "YYYY-MM-DD", "n/n/Y": "MM/DD/YYYY or DD/MM/YYYY", "D": "YYYYMMDD",
                "Y/n/n": "YYYY/MM/DD", "n-n-Y": "DD-MM-YYYY or MM-DD-YYYY", "#": "epoch",
                "n-Mon-Y": "DD-Mon-YYYY", "Mon n, Y": "Mon DD, YYYY"}


def shape_name(shape: str) -> str:
    base = re.split(r"[T ](?=n:)", shape)[0]
    name = _SHAPE_NAMES.get(base, shape)
    return name + (" with time" if base != shape else "") + (" and UTC offset" if "~" in shape else "")


def parse_dates(s: pd.Series, name: str, rows: pd.Series, fmt, out: list):
    """Return (timestamps without timezone, dominant layout)."""
    if pd.api.types.is_datetime64_any_dtype(s):
        return (s.dt.tz_localize(None) if s.dt.tz is not None else s).astype("datetime64[ns]"), "native"
    if pd.api.types.is_float_dtype(s) and (s.dropna() % 1 == 0).all():
        s = s.astype("Int64")
    text = _plain(s).str.strip()
    ts = pd.Series(pd.NaT, s.index, dtype="datetime64[ns]")
    null = text.str.lower().isin(NULLS)
    if fmt:
        shape = "custom"
        parsed = pd.to_datetime(text.where(~null), format=fmt, errors="coerce", utc=True)
        ts = parsed.dt.tz_localize(None).astype("datetime64[ns]")
    else:
        uniq = pd.Series(text[~null].unique(), dtype=object)
        shapes = uniq.map(_shape)
        lookup = pd.Series(pd.NaT, uniq.index, dtype="datetime64[ns]")
        for sh, idx in uniq.groupby(shapes).groups.items():
            lookup[idx] = _parse_shape(uniq[idx], sh, name, out)
        ts = text.map(dict(zip(uniq, lookup))).astype("datetime64[ns]")
        by_row = text[~null].map(dict(zip(uniq, shapes)))
        counts = by_row.value_counts()
        shape = counts.index[0] if len(counts) else ""
        for other in counts.index[1:]:
            mask = by_row.reindex(s.index).eq(other) & ts.notna()
            if mask.any():
                out.append(Finding("format-drift", "medium",
                                   f"{mask.sum()} date(s) in `{name}` use {shape_name(other)} while the rest use "
                                   f"{shape_name(shape)}: {_examples(text[mask])}",
                                   column=name, row=_first(rows, mask), count=int(mask.sum())))
    if (bad := ts.isna()).any():
        out.append(Finding("bad-date", "high",
                           f"{bad.sum()} row(s) have no usable date in `{name}`: {_examples(text[bad])}",
                           column=name, row=_first(rows, bad), count=int(bad.sum())))
    return ts, shape


def _parse_shape(t: pd.Series, shape: str, name: str, out: list) -> pd.Series:
    if shape == "D":
        return pd.to_datetime(t, format="%Y%m%d", errors="coerce")
    if shape == "#":
        n = pd.to_numeric(t, errors="coerce")
        unit = next((u for u, top in (("s", 1e11), ("ms", 1e14), ("us", 1e17)) if n.median() < top), "ns")
        return pd.to_datetime(n, unit=unit, errors="coerce") if n.median() > 1e7 else pd.NaT
    if shape.startswith("Y") and "~" in shape:
        return _parse_offsets(t)
    if shape.startswith("Y"):
        return pd.to_datetime(t.str.replace("/", "-"), format="ISO8601", errors="coerce")
    if m := re.match(r"n([/.-])n\1Y", shape):
        parts = t.str.extract(r"^(\d+)\D(\d+)\D").astype(int)
        day_first, month_first = (parts[0] > 12).any(), (parts[1] > 12).any()
        if day_first and month_first:
            out.append(Finding("bad-date", "high",
                               f"`{name}` mixes DD{m[1]}MM and MM{m[1]}DD dates; days up to the 12th can't be told apart",
                               column=name))
        elif not day_first and not month_first and len(t) > 1:
            out.append(Finding("format-drift", "low",
                               f"`{name}` could be DD{m[1]}MM or MM{m[1]}DD; read as MM{m[1]}DD. "
                               "Set `date_format` to settle it", column=name))
        return pd.to_datetime(t, format="mixed", dayfirst=bool(day_first), errors="coerce", utc=True).dt.tz_localize(None)
    if "Y" not in shape and not re.search(r"n[^\w:]+(n|Mon)[^\w:]+n", shape):
        return pd.NaT       # "11:34": pandas would quietly fill in today's date
    return pd.to_datetime(t, format="mixed", errors="coerce", utc=True).dt.tz_localize(None)


def _parse_offsets(t: pd.Series) -> pd.Series:
    """Local exchange time, without inventing DST gaps or duplicates.

    Daily bars stamped at local midnight keep their local date. Intraday bars are
    put on one fixed offset, so the repeated hour in autumn stays distinct.
    """
    offset = t.str.extract(r"([+-]\d\d:?\d\d)$")[0]
    wall = pd.to_datetime(t.str.replace(r"\s*(Z|UTC|GMT|[+-]\d\d:?\d\d)$", "", regex=True).str.replace("/", "-"),
                          format="ISO8601", errors="coerce")
    if offset.isna().all() or (wall.dropna() == wall.dropna().dt.normalize()).all():
        return wall
    digits = offset.fillna("+00:00").str.replace(":", "")
    minutes = (digits.str[1:3].astype(int) * 60 + digits.str[3:5].astype(int)) * digits.str[0].map({"+": 1, "-": -1})
    shift = pd.to_timedelta(minutes.mode().iloc[0] - minutes, unit="min")
    return wall + shift


def parse_symbols(s: pd.Series, name: str, rows: pd.Series, out: list) -> pd.Series:
    if pd.api.types.is_float_dtype(s) and (s.dropna() % 1 == 0).all():
        s = s.astype("Int64")
    text = _plain(s)
    counts = text.value_counts()
    canon = {}
    for sym in counts.index:             # most common spelling wins
        canon.setdefault(sym.strip().upper(), sym.strip())
    clean = text.map({sym: canon[sym.strip().upper()] for sym in counts.index})
    if (messy := clean != text).any():
        out.append(Finding("format-drift", "medium",
                           f"{messy.sum()} symbol(s) in `{name}` differ only by case or spaces: "
                           f"{_examples(text[messy])}", column=name, row=_first(rows, messy),
                           count=int(messy.sum())))
    if (empty := clean == "").any():
        out.append(Finding("missing-value", "high", f"{empty.sum()} row(s) have no symbol in `{name}`",
                           column=name, row=_first(rows, empty), count=int(empty.sum())))
    return clean


# --- entry point -----------------------------------------------------------

def load(path: str, blob: bytes, cfg: Settings) -> Dataset:
    raw = read_raw(path, blob)
    if raw.empty:
        raise Unreadable("file has no data rows")
    rows = raw.pop("__line__") if "__line__" in raw else pd.Series(np.nan, raw.index)
    if dup := sorted(set(raw.columns[raw.columns.duplicated()])):
        raise Unreadable(f"duplicate column name(s): {', '.join(dup)}")
    names = list(raw.columns)
    roles = map_columns(names, cfg.columns)
    out: list = []
    columns = {c: _kind(raw[c]) for c in names}

    needed = ("date",) if cfg.layout == "wide" else ("date", "close")
    if missing := [r for r in needed if r not in roles]:
        raise NotADataset(f"no {' or '.join(missing)} column among: {', '.join(names[:12])}")

    ts, shape = parse_dates(raw[roles["date"]], roles["date"], rows, cfg.date_format, out)
    columns[roles["date"]] = "date"
    base = pd.DataFrame({"ts": ts, "row": rows})
    if cfg.layout == "wide":
        keep = [c for c in names if c != roles["date"]]
        roles = {"date": roles["date"]}
        parts = []
        for c in keep:
            # Nulls are normal here: symbols list and delist inside a price matrix.
            parts.append(base.assign(symbol=c, close=parse_number(raw[c], c, rows, out)).pipe(_trim))
        if not parts:
            raise NotADataset("wide layout with no price columns")
        df = pd.concat(parts, ignore_index=True)
    else:
        df = base
        df["symbol"] = (parse_symbols(raw[roles["symbol"]], roles["symbol"], rows, out)
                        if "symbol" in roles else PurePosixPath(path).name.split(".")[0])
        for role in (*PRICES, "volume", "dividend", "split"):
            if role in roles:
                df[role] = parse_number(raw[roles[role]], roles[role], rows, out, severe=role in PRICES)
    return Dataset(path, df, columns, roles, shape, out)


def _trim(df: pd.DataFrame) -> pd.DataFrame:
    have = df["close"].notna().to_numpy().nonzero()[0]
    return df.iloc[have[0]:have[-1] + 1] if len(have) else df.iloc[:0]


def _kind(s: pd.Series) -> str:
    if pd.api.types.is_datetime64_any_dtype(s):
        return "date"
    if pd.api.types.is_numeric_dtype(s):
        return "number"
    text = _plain(s.iloc[::max(1, len(s) // 2000)]).str.strip()   # a sample is plenty
    text = text[~text.str.lower().isin(NULLS)]
    if text.empty:
        return "empty"
    return "number" if pd.to_numeric(text, errors="coerce").notna().mean() >= 0.5 else "text"
