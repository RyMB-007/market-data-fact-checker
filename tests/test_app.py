import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pandas as pd
import pytest
from helpers import check, csv, prices, rules

from factchecker import cli, config, gitio, report
from factchecker.github import upsert_comment


def bad(df, i=100):
    df = df.copy()
    df.loc[i, ["open", "high", "low", "close"]] *= 0.4
    return df


# --- config ---

@pytest.mark.parametrize("text,message", [
    ("fail_on: maybe", "fail_on"), ("defaults: {outlier: 3}", "unknown key"), ("- a", "mapping"),
    ("defaults: {outlier_z: -1}", "positive"), ("defaults: {calendar: MARS}", "unknown calendar"),
    ("datasets: [{calendar: NYSE}]", "path"), ("ignore: [{rule: gap}]", "reason"),
    ("ignore: [{reason: because}]", "everything"), ("ignore: [{rule: gapp, reason: x}]", "unknown rule"),
    ("ignore: [{rule: gap, from: soon, reason: x}]", "not a date"), ("a: [", "YAML"),
    ("defaults: {severity: {gap: huge}}", "huge"), ("defaults: {columns: {price: x}}", "unknown key"),
])
def test_config_errors(text, message):
    with pytest.raises(config.ConfigError, match=message):
        config.parse(text)


def test_example_config_is_valid():
    with open("examples/factcheck.yml", encoding="utf-8") as fh:
        cfg = config.parse(fh.read())
    s = cfg.settings_for("data/crypto/btc.csv")
    assert (s.calendar, s.min_move, s.max_move) == ("24/7", 0.2, 0.5)
    assert cfg.selects("data/a.csv") and not cfg.selects("web/package.json") and not cfg.selects("package.json")


def test_ignore_is_narrow_and_visible():
    df = bad(prices())
    day = df["date"][100]
    r = check(df, cfg=f"ignore: [{{rule: spike, symbol: AAA, date: {day}, reason: checked}}]")
    assert rules(r) == [] and len(r.accepted) == 1
    assert "checked" in report.markdown([r], False, "high")
    for miss in ("symbol: BBB", "date: 2023-01-05", "path: other/*"):
        assert rules(check(df, cfg=f"ignore: [{{rule: spike, {miss}, reason: x}}]")) == [("spike", "high")]


def test_disable_and_severity():
    df = bad(prices())
    assert rules(check(df, cfg="defaults: {disable: [spike]}")) == []
    assert rules(check(df, cfg="defaults: {severity: {spike: low}}")) == [("spike", "low")]


# --- report ---

def test_untrusted_text_cannot_break_the_report():
    df = bad(prices("<img src=x>|@octocat\nnext"))
    text = report.markdown([check(df)], True, "high")
    assert "<img" not in text and "@octocat" not in text and "\\|" in text


def test_market_wide_event_is_one_line():
    df = pd.concat([bad(prices(f"S{i}", seed=i)) for i in range(8)])
    r = check(df)
    assert r.count("high") == 8
    assert [f.symbol for f in report.condense(r.findings)] == ["8 symbols"]


def test_comment_fits():
    results = []
    for k in range(400):
        r = check(bad(prices(n=60), 30), path=f"data/{'x' * 120}{k}.csv") if k < 2 else results[k % 2]
        results.append(r)
    text = report.fit(results, True, "high")
    assert len(text) <= report.COMMENT_LIMIT and "400 files" in text


# --- git and the command line ---

@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    def git(*a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", *a], check=True, capture_output=True, text=True).stdout.strip()

    def commit(files):
        for name, blob in files.items():
            (tmp_path / name).parent.mkdir(exist_ok=True, parents=True)
            (tmp_path / name).write_bytes(blob)
        git("add", "-A")
        git("commit", "-qm", "x")
        return git("rev-parse", "HEAD")
    git("init", "-q", "-b", "main")
    return git, commit


def run(capsys, *args):
    code = cli.main(list(args))
    return code, capsys.readouterr()


def test_git_checks_only_what_the_branch_changed(repo, capsys, tmp_path, monkeypatch):
    git, commit = repo
    commit({"data/a.csv": csv(prices()), "data/old.csv": csv(bad(prices())), "README.md": b"hi"})
    git("checkout", "-qb", "feature")
    commit({"data/a.csv": csv(bad(prices())), "package.json": b"{}"})
    git("checkout", "-q", "main")
    # Newer work on main must not look like something the branch undid.
    main = commit({"data/b.csv": csv(prices())})
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    code, io = run(capsys, "git", "--base", main, "--head", "feature", "--json", "r.json", "--annotate")
    assert code == 1
    data = json.loads((tmp_path / "r.json").read_text())
    assert [d["path"] for d in data["datasets"] if not d["skipped"]] == ["data/a.csv"]
    assert "::error file=data/a.csv,line=102,title=Bad tick / flash crash::AAA" in io.out
    out = (tmp_path / "out").read_text()
    assert "failed=true" in out and "datasets=1\n" in out
    assert run(capsys, "git", "--base", main, "--head", "feature", "--fail-on", "none")[0] == 0


def test_git_first_push_and_first_commit(repo, capsys):
    _, commit = repo
    commit({"a.csv": csv(bad(prices()))})
    assert run(capsys, "git", "--base", "0" * 40)[0] == 1       # no parent: everything is new
    commit({"a.csv": csv(prices())})
    assert run(capsys, "git", "--base", "0" * 40, "--fail-on", "none")[0] == 0


def test_lfs_pointer_is_an_error_not_a_pass(repo, capsys):
    _, commit = repo
    commit({"a.csv": gitio.LFS_HEADER + b"v1\noid sha256:" + b"0" * 64 + b"\nsize 12\n"})
    code, io = run(capsys, "scan")
    assert code == 2 and "Git LFS" in io.err


def test_scan(repo, capsys, tmp_path):
    _, commit = repo
    commit({"data/a.csv": csv(bad(prices())), ".venv/b.csv": csv(bad(prices()))})
    code, io = run(capsys, "scan")
    assert code == 1 and "data/a.csv" in io.out and ".venv" not in io.out
    (tmp_path / ".factcheck.yml").write_text("fail_on: none")
    assert run(capsys, "scan")[0] == 0
    (tmp_path / ".factcheck.yml").write_text("fail_onn: none")
    assert run(capsys, "scan")[0] == 2
    assert run(capsys, "scan", "missing")[0] == 2


def test_sticky_comment():
    calls, stored = [], []

    class Api(BaseHTTPRequestHandler):
        def _do(self):
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            calls.append(self.command)
            if self.command == "GET":
                res = stored if "page=1" in self.path.split("&")[-1] else []
            else:
                res = {"id": 1, "html_url": "u", **body}
                stored[:] = [res]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(res).encode())
        do_GET = do_POST = do_PATCH = _do

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    api = f"http://127.0.0.1:{server.server_port}"
    assert upsert_comment("o/r", 1, report.MARKER, "t", api, update_only=True).startswith("skipped")
    assert upsert_comment("o/r", 1, report.MARKER, "t", api).startswith("created")
    assert upsert_comment("o/r", 1, report.MARKER + " v2", "t", api).startswith("updated")
    assert stored[0]["body"].endswith("v2") and calls.count("POST") == 1
    server.shutdown()
