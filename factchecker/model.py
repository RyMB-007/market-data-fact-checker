"""Shared types: the finding every check emits, and the rule catalogue."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pandas as pd

SEVERITIES = ("low", "medium", "high")

# rule -> what it means, in the words the report uses
RULES = {
    "unreadable": "File can't be parsed",
    "missing-column": "Required column missing",
    "bad-date": "Unusable date",
    "future-date": "Date in the future",
    "bad-number": "Unusable number",
    "format-drift": "Formatting drift",
    "missing-value": "Empty price",
    "duplicate": "Duplicate timestamp",
    "unsorted": "Rows out of order",
    "gap": "Missing bars",
    "off-calendar": "Row on a closed-market day",
    "spike": "Bad tick / flash crash",
    "unadjusted-split": "Unadjusted split",
    "unit-error": "Unit error",
    "outlier": "Statistical outlier",
    "wick": "Impossible high/low",
    "ohlc": "Inconsistent OHLC bar",
    "non-positive": "Zero or negative price",
    "bad-volume": "Suspicious volume",
    "stale": "Frozen price",
    "dividend-unadjusted": "Missing dividend adjustment",
    "adjustment-mismatch": "Adjusted close doesn't add up",
    "schema-drift": "Schema drift",
    "rows-removed": "History deleted",
    "history-rewritten": "History rewritten",
    "dataset-deleted": "Dataset deleted",
}


@dataclass
class Finding:
    rule: str
    severity: str
    message: str
    symbol: str = ""
    start: Optional[pd.Timestamp] = None
    end: Optional[pd.Timestamp] = None
    column: str = ""
    row: Optional[int] = None  # 1-based line in the file, when that is meaningful
    count: int = 1             # rows / bars affected
    known: bool = False        # already present in the base revision

    def __post_init__(self):
        self.count = int(self.count)       # numpy integers don't serialise to JSON

    def key(self) -> tuple:
        """Identity across two revisions of a file (line numbers may shift)."""
        return (self.rule, self.symbol, self.start, self.end, self.column, self.count)

    def when(self) -> str:
        if self.start is None:
            return ""
        a = fmt_ts(self.start)
        b = fmt_ts(self.end) if self.end is not None else a
        return a if a == b else f"{a} → {b}"

    def as_dict(self) -> dict:
        return {
            "rule": self.rule, "severity": self.severity, "message": self.message,
            "symbol": self.symbol or None, "column": self.column or None,
            "start": None if self.start is None else self.start.isoformat(),
            "end": None if self.end is None else self.end.isoformat(),
            "row": self.row, "count": self.count, "known": self.known,
        }


def fmt_ts(ts: pd.Timestamp) -> str:
    return ts.strftime("%Y-%m-%d" if ts == ts.normalize() else "%Y-%m-%d %H:%M")
