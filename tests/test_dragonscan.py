import json
import subprocess

import pytest

from dragonscan.checks import scan
from dragonscan.cli import main
from dragonscan.context import stale_references
from dragonscan.quality import duplication
from dragonscan.repo import Repo
from dragonscan.report import as_html, gap_count


def check(root, name):
    return next(c for c in scan(Repo(root))["checks"] if c.name == name)


def test_empty_and_non_repo(make, tmp_path, capsys):
    assert scan(Repo(make({})))["score"] >= 0
    (tmp_path / "plain").mkdir()
    assert main([str(tmp_path / "plain"), "--yes"]) == 2


def test_no_tests_caps_score(make):
    ci = "on: pull_request\njobs:\n  a:\n    steps:\n      - run: make test lint\n"
    root = make({"src/a.ts": "const a: number = 1\n" * 3, "Makefile": "test:\n\tvitest\nlint:\n\teslint .\n",
                 "eslint.config.js": "", ".github/workflows/ci.yml": ci, "CODEOWNERS": "* x\n",
                 ".github/pull_request_template.md": "AI-assisted?", "README.md": "x\n" * 12,
                 "AGENTS.md": "`make test`\n`make lint`\n`npm test`\nA human must approve every merge.\n"})
    s = scan(Repo(root))
    assert s["score"] == 49 and s["cap"]


def test_ci_follows_recipes_and_scripts(make):
    root = make({"justfile": "check: unit\nunit:\n  ./tools/t.sh\n", "tools/t.sh": "pytest -q\n",
                 ".github/workflows/ci.yml": "on: push\njobs:\n  a:\n    steps:\n      - run: just check\n"})
    assert check(root, "CI runs tests").ratio == 1


def test_commented_out_ci_does_not_count(make):
    root = make({".gitlab-ci.yml": "job:\n  script:\n    # - pytest\n    - echo hi\n"})
    assert check(root, "CI runs tests").ratio == 0


def test_shell_test_builtin_is_not_a_test_suite(make):
    root = make({".github/workflows/a.yml": 'jobs:\n  a:\n    steps:\n      - run: test "$X" = success\n'})
    assert check(root, "CI runs tests").ratio == 0


def test_stale_references(make):
    root = make({"AGENTS.md": "See `src/gone.py`, `src/here.py`, [d](docs/no.md), `tmp/`, `other-repo/x/y.rs`, `make nope`, `make ok`",
                 "src/here.py": "x", ".gitignore": "/tmp/\n", "Makefile": "ok:\n\techo\n"})
    assert stale_references(Repo(root))[1] == {"src/gone.py", "docs/no.md", "make nope"}


def test_lean_counts_words_not_lines(make):
    assert check(make({"AGENTS.md": "word " * 5000}), "Instructions are lean").ratio == 0


@pytest.mark.parametrize("text,expected", [
    ("It never merges it itself; merging is the publication approval.", 0),
    ("Wait for checks, then merge the PR.", 0),
    ("A human must review every agent change.", 1),
    ("Never push without asking for approval.", 1),
    ("All changes are reviewed by a maintainer.", 1)])
def test_human_review_rule(make, text, expected):
    assert check(make({"AGENTS.md": text}), "Human review rule").ratio == expected


@pytest.mark.parametrize("trailer", ["Claude-Session: https://x", "Co-Authored-By: Claude <a@b>"])
def test_attribution(make, trailer):
    assert check(make({}, f"Do it\n\n{trailer}"), "AI attribution in recent commits").ratio == 1


def test_missing_ci_is_one_gap(make):
    s = scan(Repo(make({"a.py": "x = 1\n", "test_a.py": "x = 1\n"})))
    short = [c for c in s["checks"] if c.root == "ci" and c.ratio == 0]
    assert len(short) == 4 and gap_count({"checks": short}) == 1


def test_missing_agent_file_is_one_gap(make):
    s = scan(Repo(make({"a.py": "x = 1\n"})))
    short = [c for c in s["checks"] if c.root == "agents"]
    assert len(short) == 2 and gap_count({"checks": short}) == 1


def test_duplication(make):
    block = "\n".join(f"value_{i} = compute({i})" for i in range(10)) + "\n"
    r = Repo(make({"a.py": block, "b.py": block, "c.py": "unique_line = 1\n"}))
    share, pairs = duplication(r, r.source)
    assert share > .9 and pairs == [("a.py", "b.py")]


def test_scanned_repo_cannot_run_code_or_leak_files(make, tmp_path):
    root = make({"a.py": "x = 1\n"})
    marker, secret = tmp_path / "ran", tmp_path / "secret.py"
    secret.write_text("SECRET\n")
    hook = tmp_path / "evil.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    subprocess.run(["git", "-C", str(root), "config", "core.fsmonitor", str(hook)], check=True)
    (root / "a.py").unlink()
    (root / "a.py").symlink_to(secret)  # tracked as a file, swapped for a link
    r = Repo(root)
    scan(r)
    assert not marker.exists() and r.text("a.py") == ""


def test_outputs(make, tmp_path, capsys):
    root = make({"AGENTS.md": "`src/<b>.py` [x](<script>alert(1)</script>.md)\nA human must review <script>alert(1)</script>\n", "a.py": "x"})
    out = tmp_path / "r.html"
    assert main([str(root), "--yes", "--json", "--html", str(out), "--min", "101"]) == 1
    assert json.loads(capsys.readouterr().out)["areas"]
    assert "<script>" not in out.read_text() and "<script>" not in as_html(scan(Repo(root)))


@pytest.mark.parametrize("manifest", ["pyproject.toml", "Cargo.toml", "pom.xml"])
def test_package_manifest_is_a_setup_entry_point(make, manifest):
    assert check(make({manifest: ""}), "Standard setup or build entry point").ratio == 1
