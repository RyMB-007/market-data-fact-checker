"""Read dataset revisions straight from git, including Git LFS files."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Optional

LFS_HEADER = b"version https://git-lfs.github.com/spec/"


class GitError(RuntimeError):
    pass


def _git(*args: str, stdin: Optional[bytes] = None) -> bytes:
    p = subprocess.run(["git", *args], input=stdin, capture_output=True)
    if p.returncode:
        raise GitError(f"git {args[0]}: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout


@dataclass
class Change:
    path: str
    base_path: Optional[str]    # None for a new file
    deleted: bool = False


def commit(rev: str) -> str:
    return _git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}").decode().strip()


def resolve_base(base: Optional[str], head: str) -> Optional[str]:
    """The commit to compare against, or None when there is no earlier one.

    An empty or all-zero base (a branch's first push) means the parent of head.
    Otherwise use the merge base, so newer commits on the target branch are not
    mistaken for edits made by this one.
    """
    if not base or set(base) == {"0"}:
        try:
            return commit(f"{head}~1")
        except GitError:
            return None
    try:
        base = commit(base)
    except GitError:
        try:
            _git("fetch", "--no-tags", "--quiet", "origin", "--end-of-options", base)
            base = commit(base)
        except GitError:
            raise GitError(f"base revision {base} is not available. "
                           "Use actions/checkout with fetch-depth: 0") from None
    try:
        return _git("merge-base", base, head).decode().strip()
    except GitError:            # shallow clone or unrelated histories
        return base


def changes(base: Optional[str], head: str) -> list[Change]:
    if base is None:
        return [Change(p, None) for p in _split(_git("ls-tree", "-r", "-z", "--name-only", head))]
    parts = iter(_split(_git("diff", "--name-status", "-z", "-M", base, head)))
    out = []
    for status in parts:
        path = next(parts)
        if status[0] in "RC":
            out.append(Change(next(parts), path))
        elif status[0] == "D":
            out.append(Change(path, path, deleted=True))
        else:
            out.append(Change(path, None if status[0] == "A" else path))
    return out



def read(rev: str, path: str) -> bytes:
    return smudge(_git("cat-file", "blob", f"{rev}:{path}"), path)


def smudge(blob: bytes, path: str) -> bytes:
    if not blob.startswith(LFS_HEADER):
        return blob
    try:
        data = _git("lfs", "smudge", "--", path, stdin=blob)
    except GitError as e:
        raise GitError(f"{path} is stored in Git LFS and could not be downloaded ({e})") from None
    if data.startswith(LFS_HEADER):
        raise GitError(f"{path} is stored in Git LFS and its content is not available")
    return data


def _split(raw: bytes) -> list[str]:
    return [p for p in raw.decode("utf-8", "surrogateescape").split("\0") if p]
