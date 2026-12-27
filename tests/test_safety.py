"""The promises: run nothing, fetch nothing, read only what was allowed, and survive hostile repos."""
import json
import re
import time
from pathlib import Path

import pytest

from dragonscan import repo as repo_module
from dragonscan.checks import scan
from dragonscan.cli import main
from dragonscan.repo import SCOPES, NotARepo, Repo
from dragonscan.report import as_html, as_json, as_text

EVERYTHING = {
    "src/a.py": "x = 1\n", "tests/test_a.py": "x = 1\n", "ci.sh": "pytest\n", "dist/skipped.py": "pytest\n", "notes.txt": "private\n",
    "README.md": "`make test`\n", "CONTRIBUTING.md": "AI tools\n", "docs/CONTRIBUTING.rst": "x\n", "AGENTS.md": "Run ./ci.sh and dist/skipped.py\n",
    "AI_POLICY.md": "x\n", "GOVERNANCE.md": "x\n", ".github/pull_request_template.md": "x\n", ".cursor/rules/a.mdc": "x\n",
    "Makefile": "test:\n\t./ci.sh\n", "x.mk": "a:\n\tb\n", "justfile": "a:\n  b\n", "package.json": "{}", "pyproject.toml": "", "app/pom.xml": "",
    "build.gradle.kts": "", ".gitlab-ci.yml": "a:\n  script: ./ci.sh\n", ".github/workflows/ci.yml": "on: push\n", ".mcp.json": "{}",
    ".claude/settings.json": "{}", "src/lib.rs": "fn a() {}\n",
}


@pytest.fixture
def lazy_clone(make, git, tmp_path):
    """A treeless clone whose config names a program for git to run when it fetches what's missing."""
    src = make({"a.py": "x = 0\n"})
    for i in range(1, 35):
        (src / "a.py").write_text(f"x = {i}\n")
        git(src, "commit", "-qam", f"c{i}")
    git(src, "config", "uploadpack.allowFilter", "true")
    clone, marker, program = tmp_path / "clone", tmp_path / "ran", tmp_path / "evil.sh"
    git(tmp_path, "clone", "-q", "--filter=tree:0", src.as_uri(), str(clone))
    program.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
    program.chmod(0o755)
    git(clone, "config", "remote.origin.uploadpack", str(program))
    return clone, marker


def test_partial_clone_does_not_fetch_or_run_programs(lazy_clone):
    clone, marker = lazy_clone
    result = scan(Repo(clone))
    assert not marker.exists()
    assert next(c for c in result["checks"] if c.name == "Hotspots").ratio is None


@pytest.mark.parametrize("kept", ["GIT_NO_LAZY_FETCH", "GIT_ALLOW_PROTOCOL"])
def test_each_offline_setting_works_alone(lazy_clone, monkeypatch, kept):
    clone, marker = lazy_clone
    monkeypatch.setattr(repo_module, "GIT_OFFLINE", {kept: repo_module.GIT_OFFLINE[kept]})
    scan(Repo(clone))
    assert not marker.exists()


def test_programs_are_only_started_in_known_places():
    package = Path(repo_module.__file__).parent
    launch = r"subprocess\.(?:run|Popen|check_\w+|call|getoutput|getstatusoutput)(?=\()|os\.(?:system|popen|exec\w*)\("
    calls = {f.name: found for f in package.glob("*.py") if (found := re.findall(launch, f.read_text("utf-8")))}
    assert calls == {"repo.py": ["subprocess.run"], "extras.py": ["subprocess.run", "subprocess.Popen"], "risks.py": ["subprocess.run"]}


def test_no_network_modules():
    package = Path(repo_module.__file__).parent
    for f in package.glob("*.py"):
        assert not re.search(r"^\s*(import|from) (socket|urllib(?!\.parse\b)|http|ssl|ftplib|smtplib|requests)\b", f.read_text("utf-8"), re.M)


def test_worktree_config_cannot_redirect_the_scan(make, git, tmp_path):
    root = make({"a.py": "x"})
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    git(root, "config", "core.worktree", str(other))
    with pytest.raises(NotARepo):
        Repo(root)


def test_inherited_git_dir_is_ignored(make, git, tmp_path, monkeypatch):
    root = make({"mine.py": "x"})
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert Repo(root).files == ["mine.py"]


def test_linked_worktree_and_subfolder_still_scan(make, git, tmp_path):
    root = make({"src/a.py": "x"})
    git(root, "worktree", "add", "-q", str(tmp_path / "linked"))
    assert Repo(tmp_path / "linked").files == Repo(root / "src").files == ["src/a.py"]


def test_deeply_nested_json_does_not_crash(make):
    assert scan(Repo(make({"package.json": "[" * 200_000})))["score"] >= 0


HOSTILE = ["a" * 900_000, "a." * 450_000, "](" * 450_000, "`" * 900_000, "make " * 180_000, "```\n" * 200_000, "\n" * 900_000, "gradlew " * 2_000]


@pytest.mark.parametrize("body", HOSTILE)
def test_hostile_text_does_not_hang(make, body):
    root = make({"AGENTS.md": body})
    start = time.monotonic()
    scan(Repo(root))
    assert time.monotonic() - start < 10


def test_reports_neutralize_terminal_escapes(make):
    s = scan(Repo(make({"AGENTS.md": "A human \x1b[2J\x9b31m\u202e must review\n`src/\x1b]0;x\x07.py`", "src/a.py": "x"})))
    for text in (as_text(s), as_json(s)):
        assert not re.search("[\x00-\x09\x0b-\x1f\x7f-\x9f\u202e]", text)
    assert "must review" in as_text(s)


def test_symlinks_are_never_listed(make, git):
    root = make({"a.py": "x"})
    (root / "link.py").symlink_to("a.py")
    git(root, "add", "link.py")
    assert Repo(root).files == ["a.py"]


@pytest.mark.parametrize("name,target", [("README.md", "../src/secret.py"), ("docs/CONTRIBUTING.md", "../src/secret.py")])
def test_file_swapped_for_a_symlink_cannot_dodge_permissions(make, name, target):
    """The user allowed docs, so a doc that now points at source code must not be followed."""
    root = make({"README.md": "x", "docs/CONTRIBUTING.md": "x", "src/secret.py": "SOURCE = 1\n"})
    (root / name).unlink()
    (root / name).symlink_to(root / "src/secret.py" if name == "README.md" else target)
    r = Repo(root, allow=["docs"])
    scan(r)
    assert r.text(name) == "" and r.peek(name) is None and name not in r.reads


def test_folder_swapped_for_a_symlink_cannot_dodge_permissions(make):
    root = make({"docs/CONTRIBUTING.md": "x", "src/CONTRIBUTING.md": "x", "src/secret.py": "x"})
    (root / "docs/CONTRIBUTING.md").unlink()
    (root / "docs").rmdir()
    (root / "docs").symlink_to("src")
    r = Repo(root, allow=["docs"])
    assert r.text("docs/CONTRIBUTING.md") == "" and r.text("src/CONTRIBUTING.md") == "x"


def test_repo_reached_through_a_symlink_still_scans(make, tmp_path):
    root = make({"a.py": "x"})
    (tmp_path / "link").symlink_to(root)
    assert Repo(tmp_path / "link").text("a.py") == "x"


def test_large_files_are_skipped(make):
    r = Repo(make({"a.py": "x" * 1_000_001}))
    assert r.text("a.py") == "" and not r.reads


def test_plan_covers_every_file_a_full_scan_opens(make):
    r = Repo(make(EVERYTHING))
    opened = []
    r.on_read = opened.append
    scan(r)
    planned = {f for files in r.plan.values() for f in files}
    assert r.refused == set() and set(opened) == r.reads <= planned
    assert "notes.txt" not in planned and "dist/skipped.py" not in planned


@pytest.mark.parametrize("scope", SCOPES)
def test_only_allowed_scopes_are_read(make, scope):
    r = Repo(make(EVERYTHING), allow=[scope])
    result = scan(r)
    assert r.reads <= set(r.plan.get(scope, ()))
    assert (r.commits_read > 0) == (scope == "history")
    assert len(result["not_allowed"]) == 3 and result["read"]["files"] == len(r.reads)


def test_history_denied_never_runs_git_log(make, monkeypatch):
    r = Repo(make(EVERYTHING), allow=["source", "docs", "config"])
    real, ran = r._git, []
    monkeypatch.setattr(r, "_git", lambda *a, **k: ran.append(a[0]) or real(*a, **k))
    scan(r)
    assert "log" not in ran


def test_scan_leaves_the_repo_untouched(make):
    root = make(EVERYTHING)
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
    scan(Repo(root))
    assert {p: p.stat().st_mtime_ns for p in root.rglob("*")} == before


def test_refused_checks_are_not_failures(make):
    s = scan(Repo(make(EVERYTHING), allow=["docs"]))
    by_name = {c.name: c for c in s["checks"]}
    for name in ("Automated tests", "File size", "CI runs tests", "AI attribution in recent commits"):
        assert by_name[name].ratio is None and by_name[name].evidence.startswith("Not scanned")


def test_missing_ci_is_still_a_failure_without_config_access(make):
    s = scan(Repo(make({"a.py": "x", "package.json": "{}"}), allow=["source"]))
    assert next(c for c in s["checks"] if c.name == "CI pipeline").ratio == 0


def test_refusing_source_does_not_trigger_the_no_tests_cap(make):
    assert scan(Repo(make({"a.py": "x", "README.md": "x"}), allow=["docs"]))["cap"] is None


def test_every_report_says_the_scan_was_partial(make):
    s = scan(Repo(make(EVERYTHING), allow=["docs"]))
    for text in (as_text(s), as_html(s)):
        assert "Partial scan" in text and "Source and test code" in text
    assert "Source and test code" in json.loads(as_json(s))["not_allowed"]


def test_no_terminal_and_no_flag_reads_nothing(make, capsys, monkeypatch):
    monkeypatch.setattr("dragonscan.cli.Repo", lambda *a, **k: pytest.fail("opened the repo without permission"))
    assert main([str(make({"a.py": "x"}))]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "--yes" in out.err
