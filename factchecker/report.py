"""Markdown for people, JSON for machines, annotations for the PR's Files tab."""
from __future__ import annotations

from collections import Counter, defaultdict

from .model import RULES, SEVERITIES, Finding, fmt_ts

MARKER = "<!-- market-data-fact-checker -->"
ICON = {"high": "🔴", "medium": "🟠", "low": "🟡"}
COMMENT_LIMIT = 65000          # GitHub rejects comments above 65,536 characters
RANK = {s: -i for i, s in enumerate(SEVERITIES)}


def _md(text) -> str:
    """File contents and names are untrusted: no table breaks, HTML or @mentions."""
    return (" ".join(str(text).split()).replace("\\", "\\\\").replace("|", "\\|")
            .replace("<", "&lt;").replace("@", "@\u200b"))


def condense(findings: list, limit: int = 5) -> list:
    """Merge repeats: one bad day across many symbols, or one bad symbol over many days."""
    by_day, rest = defaultdict(list), []
    for f in findings:
        by_day[f.rule, f.severity, f.start, f.end].append(f)
    for (rule, severity, start, end), fs in by_day.items():
        symbols = list(dict.fromkeys(f.symbol for f in fs))
        if start is None or len(symbols) < 4:
            rest += fs
            continue
        names = ", ".join(symbols[:6]) + (f" +{len(symbols) - 6} more" if len(symbols) > 6 else "")
        rest.append(Finding(rule, severity, f"{names}. First: {fs[0].message}", f"{len(symbols)} symbols",
                            start, end, fs[0].column, fs[0].row, sum(f.count for f in fs)))
    by_symbol, out = defaultdict(list), []
    for f in rest:
        by_symbol[f.rule, f.severity, f.symbol].append(f)
    for (rule, severity, symbol), fs in by_symbol.items():
        if len(fs) <= limit or fs[0].start is None:
            out += fs
            continue
        fs.sort(key=lambda f: f.start)
        out.append(Finding(rule, severity, f"{len(fs)} occurrences. First: {fs[0].message}", symbol, fs[0].start,
                           max(f.end if f.end is not None else f.start for f in fs), fs[0].column, fs[0].row,
                           sum(f.count for f in fs)))
    return sorted(out, key=lambda f: (RANK[f.severity], list(RULES).index(f.rule), f.symbol, str(f.start)))


def _table(findings: list, limit: int) -> list:
    rows = condense(findings)
    line = any(f.row for f in rows)
    out = ["| | Check | Symbol | When | What |" + (" Line |" if line else ""),
           "|---|---|---|---|---|" + ("--:|" if line else "")]
    for f in rows[:limit]:
        out.append(f"| {ICON[f.severity]} | {RULES[f.rule]} | {_md(f.symbol)} | {f.when()} | {_md(f.message)} |"
                   + (f" {f.row or ''} |" if line else ""))
    if len(rows) > limit:
        left = Counter(f.severity for f in rows[limit:])
        out.append("\n_… and " + ", ".join(f"{left[s]} more {s}" for s in reversed(SEVERITIES) if left[s])
                   + ". See the full report._")
    return out


def totals(results: list) -> dict:
    return {s: sum(r.count(s) for r in results) for s in SEVERITIES}


def markdown(results: list, failed: bool, fail_on: str, limit: int = 1000, footer: str = "") -> str:
    checked = [r for r in results if not r.skipped]
    n = totals(checked)
    if failed:
        title = "❌ Market data check failed"
    elif any(n.values()):
        title = "⚠️ Market data check passed with findings"
    else:
        title = "✅ Market data check passed"
    rows = sum(r.info.get("rows", 0) for r in checked)
    out = [MARKER, f"## {title}", ""]
    if not checked:
        out.append("No price datasets in this change.")
    else:
        found = " · ".join(f"{ICON[s]} {n[s]} {s}" for s in reversed(SEVERITIES))
        out += [f"**{len(checked)}** dataset(s), **{rows:,}** rows checked: {found}. "
                + (f"Blocks at `{fail_on}` or above." if fail_on != "none" else "Report only."), "",
                "| Dataset | Rows | Symbols | From | To | Bars | Calendar | 🔴 | 🟠 | 🟡 |",
                "|---|--:|--:|---|---|---|---|--:|--:|--:|"]
        for r in checked:
            i = r.info
            out.append(f"| {_md(r.path)} | {i.get('rows', 0):,} | {i.get('symbols', '')} "
                       f"| {fmt_ts(i['start']) if 'start' in i else ''} | {fmt_ts(i['end']) if 'end' in i else ''} "
                       f"| {i.get('bar', '')} | {i.get('calendar', '')} "
                       f"| {r.count('high') or ''} | {r.count('medium') or ''} | {r.count('low') or ''} |")
    for r in checked:
        new = [f for f in r.findings if not f.known]
        known = [f for f in r.findings if f.known]
        if new or known or r.accepted:
            out += ["", f"### {_md(r.path)}", ""]
        if new:
            out += _table(new, limit)
        if known:
            out += ["", f"<details><summary>{len(known)} finding(s) already in the base revision (not blocking)</summary>",
                    "", *_table(known, limit), "", "</details>"]
        if r.accepted:
            groups = Counter(((f.rule, i.reason) for f, i in r.accepted))
            out += ["", f"<details><summary>{len(r.accepted)} accepted by <code>.factcheck.yml</code></summary>", "",
                    "| Check | Findings | Reason |", "|---|--:|---|"]
            out += [f"| {RULES[rule]} | {c} | {_md(reason)} |" for (rule, reason), c in groups.most_common(limit)]
            out += ["", "</details>"]
    if skipped := [r for r in results if r.skipped]:
        out += ["", f"<details><summary>{len(skipped)} file(s) skipped: not price data</summary>", ""]
        out += [f"* {_md(r.path)}: {_md(r.skipped)}" for r in skipped[:min(limit, 50)]]
        if len(skipped) > min(limit, 50):
            out.append(f"* … and {len(skipped) - min(limit, 50)} more")
        out += ["", "</details>"]
    if footer:
        out += ["", footer]
    return "\n".join(out) + "\n"


def fit(results: list, failed: bool, fail_on: str, footer: str = "", size: int = COMMENT_LIMIT) -> str:
    """The most detailed report that still fits in one GitHub comment."""
    for limit in (25, 10, 3, 1):
        text = markdown(results, failed, fail_on, limit, footer)
        if len(text) <= size:
            return text
    worst = sorted(results, key=lambda r: [-r.count(s) for s in reversed(SEVERITIES)])
    keep = len(worst)
    while keep > 1 and len(text) > size - 200:
        keep //= 2
        text = markdown(worst[:keep], failed, fail_on, 1, footer)
    n = totals(results)
    return text + (f"\n_Showing the {keep} worst of {len(results)} files. All files together: {n['high']} high, "
                   f"{n['medium']} medium, {n['low']} low. See the full report._\n")


def as_json(results: list, failed: bool, fail_on: str) -> dict:
    def info(i: dict) -> dict:
        return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in i.items()}
    return {
        "failed": failed, "fail_on": fail_on, "new_findings": totals(results),
        "datasets": [{"path": r.path, "skipped": r.skipped or None, **info(r.info),
                      "findings": [f.as_dict() for f in r.findings],
                      "accepted": [{**f.as_dict(), "reason": i.reason} for f, i in r.accepted]}
                     for r in results],
    }


def annotations(results: list, cap: int = 10) -> list:
    """Workflow commands that mark the offending line in the Files tab (GitHub shows 10 per level)."""
    def data(s):
        return str(s).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")

    def prop(s):
        return data(s).replace(":", "%3A").replace(",", "%2C")
    out = []
    for severity, level in (("high", "error"), ("medium", "warning")):
        found = [(r, f) for r in results for f in condense([f for f in r.findings if not f.known])
                 if f.severity == severity]
        for r, f in found[:cap]:
            line = f",line={f.row}" if f.row else ""
            text = " ".join(x for x in (f.symbol, f.when()) if x)
            out.append(f"::{level} file={prop(r.path)}{line},title={prop(RULES[f.rule])}::"
                       + data(f"{text}: {f.message}" if text else f.message))
    return out
