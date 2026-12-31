"""`.factcheck.yml`: per-dataset settings and documented exceptions."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, fields, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Optional

import pandas as pd
import yaml

from .model import RULES, SEVERITIES, Finding

DEFAULT_PATH = ".factcheck.yml"
DEFAULT_INCLUDE = ["*.csv", "*.tsv", "*.csv.gz", "*.parquet", "*.json", "*.jsonl", "*.ndjson"]
ROLES = ("date", "symbol", "open", "high", "low", "close", "adj_close", "volume", "dividend", "split")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    calendar: str = "auto"          # auto | weekdays | 24/5 | 24/7 | any exchange name
    layout: str = "long"            # long | wide (one column per symbol)
    columns: dict = field(default_factory=dict)  # role -> column name
    date_format: Optional[str] = None
    outlier_z: float = 12.0         # robust standard deviations
    min_move: float = 0.10          # smaller moves are never outliers
    max_move: float = 0.50          # outliers at least this big are high severity
    spike_min_move: float = 0.03    # floor for moves that immediately reverse
    stale_bars: Optional[int] = None  # default: 5 daily bars, 60 intraday bars
    gap_high: int = 5               # sessions missing in a row before a gap is high
    allow_negative: bool = False    # spreads, rates, some futures
    disable: tuple = ()
    severity: dict = field(default_factory=dict)
    configured: bool = False        # matched by an entry under `datasets`


@dataclass(frozen=True)
class Ignore:
    reason: str
    rule: str = "*"
    path: str = "*"
    symbol: str = "*"
    start: Optional[pd.Timestamp] = None
    end: Optional[pd.Timestamp] = None

    def matches(self, path: str, f: Finding) -> bool:
        if not (fnmatchcase(f.rule, self.rule) and glob_match(path, self.path)
                and fnmatchcase(f.symbol, self.symbol)):
            return False
        if self.start is None and self.end is None:
            return True
        if f.start is None:
            return False
        end = f.end if f.end is not None else f.start
        # The whole finding must sit inside the window, so an exception for one
        # day can't hide a problem that extends beyond it.
        return ((self.start is None or f.start >= self.start)
                and (self.end is None or end < self.end + pd.Timedelta(days=1)))


@dataclass
class Config:
    fail_on: str = "high"
    include: list = field(default_factory=lambda: list(DEFAULT_INCLUDE))
    exclude: list = field(default_factory=list)
    defaults: Settings = field(default_factory=Settings)
    datasets: list = field(default_factory=list)  # [(glob, overrides)]
    ignore: list = field(default_factory=list)

    def selects(self, path: str) -> bool:
        return (any(glob_match(path, p) for p in self.include)
                and not any(glob_match(path, p) for p in self.exclude))

    def settings_for(self, path: str) -> Settings:
        """Defaults, then every matching `datasets` entry in order."""
        s = self.defaults
        for pattern, overrides in self.datasets:
            if glob_match(path, pattern):
                s = replace(s, **overrides, configured=True)
        return s


def glob_match(path: str, pattern: str) -> bool:
    """`*` crosses directories, and `**/` also matches no directory at all."""
    pattern = pattern.removeprefix("./")
    return any(fnmatchcase(path, p) for p in
               {pattern, pattern.removeprefix("**/"), pattern.replace("/**/", "/")})


_SETTING_KEYS = {f.name for f in fields(Settings)} - {"configured"}
_NUMBERS = {"outlier_z", "min_move", "max_move", "spike_min_move", "stale_bars", "gap_high"}


def _mapping(value, where: str, allowed: set) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    unknown = {str(k) for k in value} - allowed
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}. "
                          f"Allowed: {', '.join(sorted(allowed))}")
    return dict(value)


def _strings(value, where: str) -> list:
    if value is None:
        return []
    value = [value] if isinstance(value, str) else value
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{where} must be a list of strings")
    return value


def _rule(name, where: str) -> str:
    if name not in RULES:
        raise ConfigError(f"{where}: unknown rule {name!r}. Run `factcheck rules` for the list")
    return name


def _settings(raw: dict, where: str) -> dict:
    out = _mapping(raw, where, _SETTING_KEYS)
    for k in _NUMBERS & out.keys():
        v = out[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            raise ConfigError(f"{where}.{k} must be a positive number")
    if "stale_bars" in out and out["stale_bars"] < 2:
        raise ConfigError(f"{where}.stale_bars must be at least 2")
    if "allow_negative" in out and not isinstance(out["allow_negative"], bool):
        raise ConfigError(f"{where}.allow_negative must be true or false")
    if "layout" in out and out["layout"] not in ("long", "wide"):
        raise ConfigError(f"{where}.layout must be long or wide")
    if "calendar" in out:
        from .calendars import check_name
        out["calendar"] = str(out["calendar"])
        try:
            check_name(out["calendar"])
        except ValueError as e:
            raise ConfigError(f"{where}.calendar: {e}") from None
    if "columns" in out:
        out["columns"] = _mapping(out["columns"], f"{where}.columns", set(ROLES))
    if "disable" in out:
        out["disable"] = tuple(_rule(r, f"{where}.disable")
                               for r in _strings(out["disable"], f"{where}.disable"))
    if "severity" in out:
        sev = _mapping(out["severity"], f"{where}.severity", set(RULES))
        if bad := [v for v in sev.values() if v not in SEVERITIES]:
            raise ConfigError(f"{where}.severity: {bad[0]!r} is not low, medium or high")
        out["severity"] = sev
    return out


def _date(value, where: str) -> Optional[pd.Timestamp]:
    if value is None:
        return None
    if not isinstance(value, (str, dt.date)):
        raise ConfigError(f"{where} must be a date (YYYY-MM-DD)")
    try:
        ts = pd.Timestamp(value)
    except ValueError:
        raise ConfigError(f"{where}: {value!r} is not a date") from None
    return ts.tz_localize(None).normalize()


def _ignore(raw, where: str) -> Ignore:
    raw = _mapping(raw, where, {"rule", "path", "symbol", "from", "to", "date", "reason"})
    if not str(raw.get("reason") or "").strip():
        raise ConfigError(f"{where} needs a `reason`, so reviewers can see why it was accepted")
    if raw.keys() <= {"reason"}:
        raise ConfigError(f"{where} would ignore everything; narrow it by rule, path, symbol or date")
    if "date" in raw and {"from", "to"} & raw.keys():
        raise ConfigError(f"{where}: use either `date` or `from`/`to`")
    if "rule" in raw:
        _rule(raw["rule"], where)
    day = _date(raw.get("date"), f"{where}.date")
    return Ignore(reason=str(raw["reason"]).strip(), rule=raw.get("rule", "*"),
                  path=str(raw.get("path", "*")), symbol=str(raw.get("symbol", "*")),
                  start=day or _date(raw.get("from"), f"{where}.from"),
                  end=day or _date(raw.get("to"), f"{where}.to"))


def parse(text: str) -> Config:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ConfigError(f"not valid YAML: {e}") from None
    raw = _mapping(raw, "config", {"fail_on", "include", "exclude", "defaults", "datasets", "ignore"})
    cfg = Config()
    if "fail_on" in raw:
        cfg.fail_on = check_fail_on(raw["fail_on"])
    if "include" in raw:
        cfg.include = _strings(raw["include"], "include")
    cfg.exclude = _strings(raw.get("exclude"), "exclude")
    cfg.defaults = Settings(**_settings(raw.get("defaults"), "defaults"))
    for i, entry in enumerate(raw.get("datasets") or []):
        where = f"datasets[{i}]"
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ConfigError(f"{where} needs a `path`")
        cfg.datasets.append((entry["path"], _settings(
            {k: v for k, v in entry.items() if k != "path"}, where)))
    cfg.ignore = [_ignore(e, f"ignore[{i}]") for i, e in enumerate(raw.get("ignore") or [])]
    return cfg


def check_fail_on(value) -> str:
    if value not in ("none", *SEVERITIES):
        raise ConfigError(f"fail_on must be none, low, medium or high (got {value!r})")
    return value


def load(path: Optional[str]) -> Config:
    """An explicitly named config must exist; the default one is optional."""
    p = Path(path or DEFAULT_PATH)
    if not p.exists():
        if path:
            raise ConfigError(f"{path} not found")
        return Config()
    try:
        return parse(p.read_text(encoding="utf-8"))
    except ConfigError as e:
        raise ConfigError(f"{p}: {e}") from None
