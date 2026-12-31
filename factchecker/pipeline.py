"""Run every check on one file and decide which findings are new, known or accepted."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from . import checks, compare
from .config import Config
from .load import Dataset, NotADataset, Unreadable, load, suffix
from .model import Finding


@dataclass
class Result:
    path: str
    info: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)
    accepted: list = field(default_factory=list)   # [(Finding, Ignore)]
    skipped: str = ""                              # why this isn't a price dataset

    def count(self, severity: str) -> int:
        """New findings only: known ones never block a change that didn't cause them."""
        return sum(f.severity == severity and not f.known for f in self.findings)


def check(path: str, blob: Optional[bytes], cfg: Config, base_blob: Optional[bytes] = None,
          base_path: Optional[str] = None) -> Result:
    """Check one file. `blob` is None when the change deletes it."""
    settings = cfg.settings_for(path)
    base_settings = cfg.settings_for(base_path or path)
    base: Optional[Dataset] = None
    known: set = set()
    if base_blob is not None:
        try:
            base = load(base_path or path, base_blob, base_settings)
            known = {f.key() for f in checks.run(base, base_settings)[0]}
        except (Unreadable, NotADataset):
            pass

    res = Result(path)
    found: list = []
    if blob is None:
        if base is None:
            res.skipped = "deleted"
            return res
        found = [Finding("dataset-deleted", "medium", f"dataset with {len(base.df):,} rows was deleted")]
    else:
        # A file we have reason to expect prices in must not be waved through as "not a dataset".
        expected = settings.configured or base is not None
        try:
            ds = load(path, blob, settings)
            found, res.info = checks.run(ds, settings)
            for f in found:
                f.known = f.key() in known
            if base is not None:
                found += compare.run(base, ds, settings)
        except NotADataset as e:
            if not expected:
                res.skipped = str(e)
                return res
            found = [Finding("missing-column", "high", str(e))]
        except Unreadable as e:
            if not expected and suffix(path) in ("json", "jsonl", "ndjson"):
                res.skipped = str(e)
                return res
            found = [Finding("unreadable", "high", str(e))]
    for f in found:
        if f.rule in settings.disable:
            continue
        if f.rule in ("dataset-deleted", "missing-column", "unreadable"):
            f.severity = settings.severity.get(f.rule, f.severity)
        rule = next((i for i in cfg.ignore if i.matches(path, f)), None)
        if rule:
            res.accepted.append((f, rule))
        else:
            res.findings.append(f)
    return res


def failed(results: list, fail_on: str) -> bool:
    levels = {"none": (), "high": ("high",), "medium": ("high", "medium"),
              "low": ("high", "medium", "low")}[fail_on]
    return any(r.count(s) for r in results for s in levels)
