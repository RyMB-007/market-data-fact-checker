"""Command line: `factcheck scan`, `factcheck git`, `factcheck comment`, `factcheck rules`."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
from pathlib import Path

from . import __version__, config, gitio, pipeline, report
from .model import RULES


def _scan(args, cfg) -> list:
    files: dict = {}
    for arg in args.paths or ["."]:
        p = Path(arg)
        if p.is_file():
            files[_rel(p)] = None            # named explicitly: include/exclude don't apply
        elif p.is_dir():
            found = sorted(_rel(f) for f in p.rglob("*")
                           if f.is_file() and not any(part.startswith(".") for part in f.relative_to(p).parts))
            files.update(dict.fromkeys(f for f in found if cfg.selects(f)))
        else:
            raise config.ConfigError(f"{arg} does not exist")
    return [pipeline.check(f, gitio.smudge(Path(f).read_bytes(), f), cfg) for f in files]


def _rel(p: Path) -> str:
    try:
        return p.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return p.resolve().as_posix()


def _git(args, cfg) -> list:
    head = gitio.commit(args.head)
    base = gitio.resolve_base(args.base, head)
    out = []
    for c in gitio.changes(base, head):
        if not (cfg.selects(c.path) or c.base_path and cfg.selects(c.base_path)):
            continue
        old = None
        if c.base_path:
            try:
                old = gitio.read(base, c.base_path)
            except gitio.GitError as e:      # e.g. the old LFS object was pruned
                print(f"warning: comparing without the base version: {e}", file=sys.stderr)
        new = None if c.deleted else gitio.read(head, c.path)
        out.append(pipeline.check(c.path, new, cfg, old, c.base_path))
    return out


def _write(path: str, text: str) -> None:
    if path == "-":
        sys.stdout.write(text)
    else:
        Path(path).write_text(text, encoding="utf-8")


def _emit(args, cfg, results: list) -> int:
    fail_on = config.check_fail_on(args.fail_on) if args.fail_on else cfg.fail_on
    failed = pipeline.failed(results, fail_on)
    footer = os.environ.get("FACTCHECK_FOOTER", "")
    _write(args.output, report.markdown(results, failed, fail_on, footer=footer))
    if args.comment_output:
        _write(args.comment_output, report.fit(results, failed, fail_on, footer))
    if args.json:
        _write(args.json, json.dumps(report.as_json(results, failed, fail_on), indent=2) + "\n")
    if args.annotate:
        print("\n".join(report.annotations(results)))
    if out := os.environ.get("GITHUB_OUTPUT"):
        n = report.totals(results)
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"datasets={sum(not r.skipped for r in results)}\n"
                     f"high={n['high']}\nmedium={n['medium']}\nlow={n['low']}\n"
                     f"failed={str(failed).lower()}\n")
    return int(failed)


def _comment(args) -> int:
    from .github import upsert_comment
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise config.ConfigError("GITHUB_TOKEN is not set")
    print(upsert_comment(args.repo, args.pr, Path(args.body_file).read_text(encoding="utf-8"), token,
                         update_only=args.update_only))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="factcheck", description=__doc__,
                                epilog="Exit codes: 0 passed, 1 findings at or above --fail-on, 2 could not run.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--config", help=f"settings file (default: {config.DEFAULT_PATH} if present)")
    shared.add_argument("--fail-on", help="none, low, medium or high (overrides the settings file)")
    shared.add_argument("-o", "--output", default="-", help="Markdown report (default: stdout)")
    shared.add_argument("--comment-output", help="also write a report short enough for a GitHub comment")
    shared.add_argument("--json", help="also write a JSON report")
    shared.add_argument("--annotate", action="store_true", help="print GitHub annotations")
    s = sub.add_parser("scan", parents=[shared], help="check files or folders as they are")
    s.add_argument("paths", nargs="*", help="files or folders (default: .)")
    g = sub.add_parser("git", parents=[shared], help="check datasets changed between two revisions")
    g.add_argument("--base", help="base revision (default: the parent of --head)")
    g.add_argument("--head", default="HEAD")
    c = sub.add_parser("comment", help="create or update the pull request comment")
    c.add_argument("--repo", required=True)
    c.add_argument("--pr", required=True, type=int)
    c.add_argument("--body-file", required=True)
    c.add_argument("--update-only", action="store_true")
    sub.add_parser("rules", help="list the rule names used in the settings file")
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "rules":
            for name, text in RULES.items():
                print(f"{name:22}{text}")
            return 0
        if args.command == "comment":
            return _comment(args)
        cfg = config.load(args.config)
        return _emit(args, cfg, (_scan if args.command == "scan" else _git)(args, cfg))
    except (config.ConfigError, gitio.GitError, OSError, urllib.error.URLError) as e:
        print(f"factcheck: {e}", file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::error::factcheck: {' '.join(str(e).split())}")
        return 2
