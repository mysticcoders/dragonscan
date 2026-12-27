"""Problems found in code review. Each test failed before its fix."""
import io
import subprocess
import tracemalloc

import pytest

from dragonscan import extras, risks
from dragonscan.checks import scan
from dragonscan.extras import Unavailable, suggest_tests
from dragonscan.repo import GitFailed, Repo
from dragonscan.report import as_html, as_json, as_text
from dragonscan.risks import knowledge_risk, secret_risk
from dragonscan.ui import Style, as_color


def check(root, name):
    return next(c for c in scan(Repo(root))["checks"] if c.name == name)


def commit(git, root, who, name, text, *extra):
    (root / name).write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "c", f"--author={who} <{who}@example.com>", *extra)


def test_carriage_return_in_a_name_does_not_open_its_neighbor(make):
    root = make({"a\r.py": "tracked"})
    (root / "a\n.py").write_text("untracked")
    r = Repo(root)
    assert r.files == ["a\r.py"] and r.text("a\r.py") == "tracked" and r.text("a\n.py") == ""


def test_undecodable_names_are_skipped(make):
    root = make({"a.py": "x"})
    blob = subprocess.run(["git", "hash-object", "a.py"], cwd=root, capture_output=True, check=True).stdout.strip()
    subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=root, check=True, input=b"100644 " + blob + b"\tb\xff.py\0")
    r = Repo(root)
    assert r.files == ["a.py"] and as_html(scan(r)).encode("utf-8")


def test_history_stays_within_the_same_500_commits(make, git):
    root = make({"a.py": "x"})
    who = "committer t <t@e> 1700000000 +0000\n"
    steps = [f"commit refs/heads/x\nmark :1\n{who}data 1\nr\n", f"commit refs/heads/x\nmark :2\n{who}data 1\no\nfrom :1\nM 644 inline old.py\ndata 1\nx\n"]
    for i in range(3, 523, 2):
        steps.append(f"commit refs/heads/x\nmark :{i}\n{who}data 1\ns\nfrom :{i - 1}\n")
        steps.append(f"commit refs/heads/x\nmark :{i + 1}\n{who}data 1\nm\nfrom :{i}\nmerge :{i - 1}\n")
    subprocess.run(["git", "fast-import", "--quiet"], cwd=root, input="\n".join(steps).encode(), check=True)
    git(root, "checkout", "-q", "-f", "x")
    r = Repo(root)
    assert len(r.messages) == 500 and "old.py" not in r.churn


def test_mailmap_is_not_read(make, git):
    root = make({"a.py": "x", ".mailmap": "Same <same@example.com> <Ann@example.com>\nSame <same@example.com> <Bob@example.com>\n"})
    commit(git, root, "Ann", "a.py", "1")
    commit(git, root, "Bob", "a.py", "2")
    assert {who for who, _ in Repo(root).touches} == {"ann", "bob"}


@pytest.mark.parametrize("files", [
    {"web/package.json": '{"scripts": {"test": "jest"}}'}, {"web/Makefile": "test:\n\tx\n"}, {"web/justfile": "test:\n  x\n"},
    {"rules.mk": "test:\n\tx\n"}, {"web/Cargo.toml": ""}])
def test_nested_projects_do_not_suggest_a_root_command(make, files):
    assert suggest_tests(Repo(make(files))) is None


def test_missing_root_manifest_is_not_suggested(make):
    """Cargo and Go would search parent folders and run some other project's tests."""
    root = make({"Cargo.toml": ""})
    (root / "Cargo.toml").unlink()
    assert suggest_tests(Repo(root)) is None


def found(secret, file):
    return {"Secret": secret, "File": file, "RuleID": "key"}


def test_unreadable_current_file_is_not_called_history_only(make, monkeypatch):
    repo = Repo(make({"big.txt": "s3cret" + "x" * 1_000_001, "a.py": "x"}))
    monkeypatch.setattr(risks, "run_tool", lambda *a: [found("s3cret", "big.txt"), found("gone", "a.py")])
    risk = secret_risk(repo)
    assert "1 only in history" in risk.evidence and "1 in files too large or unusual to check" in risk.evidence
    assert "big.txt: key, current files not checked" in risk.details


def test_gitleaks_sees_through_renames(make, monkeypatch):
    seen = []
    monkeypatch.setattr(risks, "run_tool", lambda args, ok: seen.extend(args) or [])
    secret_risk(Repo(make({"a.py": "x"})))
    assert any("--no-renames" in x for x in seen)


@pytest.mark.parametrize("stderr,expected", [("proxy http://user:hunter2@host refused", "code 1"), ("gh: Forbidden hunter2 (HTTP 403)", "HTTP 403")])
def test_gh_errors_are_not_quoted(monkeypatch, stderr, expected):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", stderr))
    with pytest.raises(Unavailable) as e:
        extras.gh_get("repos/o/r")
    assert "hunter2" not in str(e.value) and expected in str(e.value)


def test_wide_make_rules_do_not_multiply(make):
    targets, deps = " ".join(f"t{i}" for i in range(4000)), " ".join(f"d{i}" for i in range(4000))
    root = make({"Makefile": f"{targets}: {deps}\n" + "\techo hi\n" * 2000, ".gitlab-ci.yml": "a:\n  script:\n    - make t1\n    - make t2\n"})
    tracemalloc.start()
    scan(Repo(root))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 60_000_000


def test_no_commits_is_not_a_failure(make, tmp_path, git):
    root = tmp_path / "new"
    root.mkdir()
    git(root, "init", "-q")
    c = check(root, "AI attribution in recent commits")
    assert c.ratio is None and "No commits" in c.evidence


def test_unreadable_history_is_not_a_failure(make, monkeypatch):
    r = Repo(make({"a.py": "x"}))
    real = r._git

    def fail(*args, **kwargs):
        if args[0] == "log":
            raise GitFailed("timeout")
        return real(*args, **kwargs)
    monkeypatch.setattr(r, "_git", fail)
    c = next(c for c in scan(r)["checks"] if c.name == "AI attribution in recent commits")
    assert c.ratio is None and "couldn't be read" in c.evidence and knowledge_risk(r) is None


def test_reports_survive_an_odd_repo_name(make, tmp_path):
    root = make({"a.py": "x"}).rename(tmp_path / "odd\r\nname")
    s = scan(Repo(root))
    for text in (as_text(s), as_json(s), as_html(s), as_color(s, Style(io.StringIO()), 100)):
        assert "\r" not in text


BIG = "x = 1\n" * 200_000


def ratios(root):
    s = scan(Repo(root))
    return {c.name: c.ratio for c in s["checks"]}, s


def test_failed_read_is_not_called_history_only(make, monkeypatch):
    repo = Repo(make({"a.py": "s3cret"}))
    monkeypatch.setattr(risks, "run_tool", lambda *a: [found("s3cret", "a.py")])

    def refuse(*args, **kwargs):
        raise PermissionError
    monkeypatch.setattr("pathlib.Path.read_text", refuse)
    assert "0 only in history, 1 in files too large or unusual to check" in secret_risk(repo).evidence


def test_oversized_test_file_is_not_zero_tests(make):
    got, s = ratios(make({"a.py": "x = 1\n" * 50, "tests/test_a.py": BIG}))
    assert got["Automated tests"] is None and s["cap"] is None and got["File size"] == 1 and s["read"]["skipped"] == 1
    assert "1 file couldn't be read" in as_text(s)


def test_oversized_source_earns_nothing(make):
    got, _ = ratios(make({"a.py": BIG}))
    assert all(got[x] is None for x in ("Automated tests", "File size", "Nesting depth", "Duplication", "Static types"))


def test_small_skipped_share_is_disclosed(make):
    """Skipping is judged by size, so one huge file can't hide among many small ones."""
    lines = "x = 1\n" * 160_000
    root = make({**{f"m{i}.py": lines for i in range(11)}, "data.py": "x = 1\n" * 170_000})
    c = check(root, "Nesting depth")
    assert c.ratio == 1 and "1 unreadable file skipped" in c.evidence


def test_one_huge_file_cannot_hide_among_small_ones(make):
    got, _ = ratios(make({**{f"m{i}.py": f"x = {i}\n" for i in range(30)}, "data.py": BIG}))
    assert got["Nesting depth"] is None and got["File size"] is None


def test_oversized_rust_source_does_not_trigger_the_cap(make):
    from dragonscan.checks import has_no_tests
    r = Repo(make({"src/lib.rs": "fn a() {}\n" * 120_000, "src/b.rs": "fn b() {}\n"}))
    scan(r)
    assert not has_no_tests(r)


def test_oversized_docs_and_config_are_not_judged(make):
    got, _ = ratios(make({"AGENTS.md": "word " * 250_000, ".github/workflows/ci.yml": "# x\n" * 300_000, "a.py": "x\n"}))
    assert got["Instructions are lean"] is None and got["CI runs tests"] is None and got["Checks run on pull requests"] is None
    assert got["Agent instructions"] == 1 and got["CI pipeline"] == 1


def test_oversized_ci_script_leaves_ci_tests_unscored(make):
    got, _ = ratios(make({".github/workflows/ci.yml": "on: push\njobs:\n  a:\n    steps:\n      - run: ./ci.sh\n", "ci.sh": "# x\n" * 300_000}))
    assert got["CI runs tests"] is None


def test_locally_deleted_file_is_absent_not_unreadable(make):
    root = make({"a.py": "x = 1\n", "b.py": "x\n"})
    (root / "b.py").unlink()
    got, s = ratios(root)
    assert got["File size"] == 1 and s["read"]["skipped"] == 0


def test_history_failure_comes_from_the_log_that_failed(make, monkeypatch):
    r = Repo(make({"a.py": "x"}))
    real, logs = r._git, []

    def flaky(*args, **kwargs):
        if args[0] == "log":
            logs.append(args)
            if any("%B" in x for x in args):
                raise GitFailed("timeout")
        return real(*args, **kwargs)
    monkeypatch.setattr(r, "_git", flaky)
    c = next(c for c in scan(r)["checks"] if c.name == "AI attribution in recent commits")
    assert "couldn't be read" in c.evidence and len(logs) == 2


def test_unread_rust_file_may_hold_the_tests(make):
    got, _ = ratios(make({**{f"src/m{i}.rs": "fn a() {}\n" for i in range(9)}, "src/lib.rs": "#[test]\nfn t() {}\n" * 60_000}))
    assert got["Automated tests"] is None


WORKFLOW = "on: pull_request\njobs:\n  a:\n    steps:\n      - run: {}\n"
HUGE_JSON = '{"a": "' + "x" * 1_000_001 + '"}'


def test_unrelated_unread_manifest_changes_nothing(make):
    got, _ = ratios(make({".github/workflows/ci.yml": WORKFLOW.format("echo hi"), "package.json": HUGE_JSON}))
    assert got["Checks run on pull requests"] == 1 and got["CI runs tests"] == 0


def test_unread_manifest_matters_when_ci_uses_it(make):
    got, _ = ratios(make({".github/workflows/ci.yml": WORKFLOW.format("npm run check"), "package.json": HUGE_JSON}))
    assert got["CI runs tests"] is None and got["Checks run on pull requests"] == 1


def test_unread_readme_does_not_hide_a_missing_review_rule(make):
    got, _ = ratios(make({"README.md": "x\n" * 600_000, "AGENTS.md": "Be kind.\n"}))
    assert got["Human review rule"] == 0 and got["README"] is None and got["Instructions are lean"] == 1


def test_unread_doc_does_not_undo_a_hit(make):
    got, _ = ratios(make({"README.md": "x\n" * 600_000, "AGENTS.md": "Run `pytest`. A human must review.\n"}))
    assert got["Test command is documented"] == 1 and got["Human review rule"] == 1


def test_repeated_findings_read_each_file_once(make, monkeypatch):
    repo = Repo(make({"a.py": "s3cret" + "x" * 900_000}))
    monkeypatch.setattr(risks, "run_tool", lambda *a: [found("s3cret", "a.py")] * 500 + [found(f"k{i}", "a.py") for i in range(500)])
    real, reads = repo.peek, []
    monkeypatch.setattr(repo, "peek", lambda name: reads.append(name) or real(name))
    assert "501 possible secrets: 1 in the current files, 500 only in history" in secret_risk(repo).evidence and reads == ["a.py"]


BIG_RECIPE = "# x\n" * 300_000


@pytest.mark.parametrize("command,files,expected", [
    ("make check", {"Makefile": "check:\n\techo hi\n", "justfile": BIG_RECIPE}, 0),
    ("just check", {"justfile": "check:\n  echo hi\n", "Makefile": BIG_RECIPE}, 0),
    ("just check", {"justfile": "check:\n  echo hi\n", "rules.mk": BIG_RECIPE}, 0),
    ("make check", {"Makefile": BIG_RECIPE, "justfile": "check:\n  echo hi\n"}, None),
    ("make check", {"Makefile": "check:\n\tjust unit\n", "justfile": BIG_RECIPE}, None),
    ("just check", {"justfile": "check:\n  make unit\n", "Makefile": BIG_RECIPE}, None)])
def test_only_the_called_tool_can_leave_ci_unscored(make, command, files, expected):
    got, _ = ratios(make({".github/workflows/ci.yml": WORKFLOW.format(command), **files}))
    assert got["CI runs tests"] == expected
