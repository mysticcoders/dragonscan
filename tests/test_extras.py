"""The opt-in steps, agent prompts and the overall score."""
import io
import json
import sys
import time

import pytest

from dragonscan import cli, extras
from dragonscan.checks import scan
from dragonscan.extras import Unavailable, github_checks, github_name, suggest_tests, test_run_checks
from dragonscan.repo import Repo
from dragonscan.report import SITE, as_html, as_json, as_text, gap_count
from dragonscan.rubric import AREAS, Check

run_tests = test_run_checks
del test_run_checks
PASS, FAIL = f"{sys.executable} -c pass", f"{sys.executable} -c 'print(1/0)'"


@pytest.fixture(autouse=True)
def no_real_github(monkeypatch):
    monkeypatch.setattr(extras, "gh_get", lambda path: pytest.fail(f"contacted GitHub: {path}"))


def github(protected=False, contexts=(), rules=(), detail=None, results=()):
    """A stand-in for the GitHub API. An exception as a value is raised."""
    runs = [{"conclusion": x, "run_started_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:03:00Z"} for x in results]
    answers = {"repos/o/r": {"default_branch": "main"},
               "repos/o/r/branches/main": {"protected": protected, "protection": {"required_status_checks": {"contexts": list(contexts)}}},
               "repos/o/r/rules/branches/main": rules, "repos/o/r/branches/main/protection": detail or Unavailable("HTTP 404"),
               "repos/o/r/actions/runs": {"workflow_runs": runs}}

    def get(path):
        answer = answers[path.split("?")[0]]
        if isinstance(answer, Exception):
            raise answer
        return answer
    return get


def ratios(get):
    return [c.ratio for c in github_checks("o/r", get)]


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/o/r.git", "o/r"), ("git@github.com:o/r.git", "o/r"), ("ssh://git@github.com/o/my.repo", "o/my.repo"),
    ("https://token@github.com/o/r", "o/r"), ("https://gitlab.com/o/r", None), ("https://github.com.evil.com/o/r", None),
    ("https://github.com/o/r/../../user", None), ("https://github.com/o/..", None), ("--upload-pack=x", None)])
def test_github_name(make, git, url, expected):
    root = make({"a.py": "x"})
    git(root, "config", "remote.origin.url", url)
    assert github_name(Repo(root)) == expected


def test_no_remote(make):
    assert github_name(Repo(make({"a.py": "x"}))) is None


def test_unprotected_branch():
    assert ratios(github(results=["success"] * 10)) == [0, 0, 0, 1]


def test_rulesets_count_as_protection():
    rules = [{"type": "pull_request", "parameters": {"required_approving_review_count": 1}},
             {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "test"}]}}]
    assert ratios(github(rules=rules))[:3] == [1, 1, 1]


def test_classic_protection():
    detail = {"required_pull_request_reviews": {"required_approving_review_count": 2}}
    assert ratios(github(True, ["ci"], detail=detail))[:3] == [1, 1, 1]
    assert ratios(github(True, detail={"url": "x"}))[:3] == [1, 0, 0]


def test_what_github_hides_is_not_a_failure():
    assert ratios(github(True))[1] is None
    assert ratios(github(rules=Unavailable("HTTP 403")))[:3] == [None, None, None]


def test_hidden_rules_leave_review_unscored_even_with_classic_protection():
    """A ruleset we can't see could be what requires the review."""
    hidden = Unavailable("HTTP 403")
    protected, review, status, _ = github_checks("o/r", github(True, ["ci"], rules=hidden, detail={"url": "x"}))
    assert protected.ratio == 1 and review.ratio is None and "403" in review.evidence and status.ratio == 1
    assert ratios(github(True, rules=hidden, detail={"url": "x"}))[:3] == [1, None, None]
    seen = {"required_pull_request_reviews": {"required_approving_review_count": 1}}
    assert ratios(github(True, rules=hidden, detail=seen))[1] == 1


@pytest.mark.parametrize("approvals,ratio", [(0, 0), (1, 1)])
def test_review_is_judged_when_only_rulesets_protect_the_branch(approvals, ratio):
    """GitHub calls the branch protected but says classic protection is off, so there's nothing hidden to be unsure about."""
    rules = [{"type": "pull_request", "parameters": {"required_approving_review_count": approvals}}]
    answers = github(True, rules=rules)

    def get(path):
        answer = answers(path)
        if path == "repos/o/r/branches/main":
            answer = answer | {"protection": {"enabled": False, "required_status_checks": {"contexts": []}}}
        assert not path.endswith("/protection"), "asked about classic protection that's off"
        return answer
    protected, review, *_ = github_checks("o/r", get)
    assert protected.ratio == 1 and review.ratio == ratio
    assert approvals or review.evidence == "No approving review is required"


def test_github_error_is_reported():
    def get(path):
        raise Unavailable("HTTP 401: Bad credentials")
    (c,) = github_checks("o/r", get)
    assert c.ratio is None and "Bad credentials" in c.evidence


@pytest.mark.parametrize("results,ratio", [(["success"] * 4, None), (["failure"] * 6, 0), (["success"] * 5 + ["cancelled"] * 9, 1)])
def test_ci_health(results, ratio):
    c = github_checks("o/r", github(results=results))[3]
    assert c.ratio == ratio


@pytest.mark.parametrize("files,expected", [
    ({"justfile": "test:\n  x\n", "Cargo.toml": ""}, "just test"), ({"Makefile": "test:\n\tx\n"}, "make test"),
    ({"package.json": '{"scripts": {"test": "jest"}}'}, "npm test"), ({"Cargo.toml": ""}, "cargo test"), ({"go.mod": ""}, "go test ./..."),
    ({"tests/test_a.py": "x", "uv.lock": "", "pyproject.toml": ""}, "uv run pytest -q"), ({"test_a.py": "x"}, "python3 -m pytest -q"), ({"a.py": "x"}, None)])
def test_suggested_command(make, files, expected):
    assert suggest_tests(Repo(make(files))) == expected


def test_passing_and_failing_runs(tmp_path):
    assert [c.ratio for c in run_tests(tmp_path, PASS)] == [1, 1]
    failed, speed = run_tests(tmp_path, FAIL)
    assert failed.ratio == 0 and "exited with code 1" in failed.evidence and speed.ratio is None


def test_failed_test_output_never_reaches_a_report(make):
    """Failing tests often print connection strings and environment variables."""
    root = make({"t.py": "import sys\nprint('postgres://hunter2')\nsys.exit('TOKEN=hunter2')\n"})
    s = scan(Repo(root), extras=[("x", lambda: run_tests(root, f"{sys.executable} t.py"))])
    assert next(c for c in s["checks"] if c.name == "Test suite passes").ratio == 0
    assert not any("hunter2" in f(s) for f in (as_text, as_json, as_html)) and "hunter2" not in repr(s)


def test_missing_program_is_not_a_failure(tmp_path):
    (c,) = run_tests(tmp_path, "no-such-program-here")
    assert c.ratio is None and "Could not start" in c.evidence


def test_timeout_stops_everything_it_started(tmp_path):
    child = f"import time; time.sleep(2); open({str(tmp_path / 'late')!r}, 'w')"
    (tmp_path / "t.py").write_text(f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {child!r}])\ntime.sleep(60)\n")
    passed, speed = run_tests(tmp_path, f"{sys.executable} t.py", seconds=1)
    assert passed.ratio is None and speed.ratio == 0
    time.sleep(2.5)
    assert not (tmp_path / "late").exists()


def test_command_is_not_run_through_a_shell(tmp_path):
    run_tests(tmp_path, f"{PASS} ; touch made")
    assert not (tmp_path / "made").exists()


def session(monkeypatch, args, replies):
    class Input(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr("sys.stdin", Input(replies))
    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    return cli.main([*args, "--plain"])


@pytest.fixture
def project(make, git, tmp_path, monkeypatch):
    """A repo on GitHub whose tests leave a file behind, so we can tell whether they ran."""
    marker = tmp_path / "tests-ran"
    root = make({"Makefile": f"test:\n\ttouch '{marker}'\n", "a.py": "x = 1\n"})
    git(root, "config", "remote.origin.url", "https://github.com/o/r")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "gh_installed", lambda: True)
    return root, marker


@pytest.mark.parametrize("flags", [["--yes"], ["--allow", "source,docs,config,history"], ["--yes", "--test-command", "make test"]])
def test_yes_never_includes_the_extras(project, capsys, flags):
    root, marker = project
    assert cli.main([str(root), *flags]) == 0
    assert not marker.exists() and "Ran nothing from the repo. Sent nothing." in capsys.readouterr().out


def test_refusing_both_extras(project, monkeypatch, capsys):
    root, marker = project
    assert session(monkeypatch, [str(root)], "y\na\nn\nn\n") == 0
    out = capsys.readouterr()
    assert not marker.exists() and "make test" in out.err and "full permissions" in out.err and "api.github.com" in out.err


def test_approving_both_extras(project, monkeypatch, capsys):
    root, marker = project
    monkeypatch.setattr(extras, "gh_get", github())
    assert session(monkeypatch, [str(root)], "y\na\ny\ny\n") == 0
    out = capsys.readouterr().out
    assert marker.exists() and "Ran `make test`. Asked GitHub about o/r" in out
    assert "main has no protection rules" in out and "Is the default branch protected" not in out and "How long does the test suite" not in out


def test_flags_approve_the_extras(project, monkeypatch, capsys):
    root, marker = project
    monkeypatch.setattr(extras, "gh_get", github())
    assert cli.main([str(root), "--yes", "--github", "--run-tests", "--json"]) == 0
    s = json.loads(capsys.readouterr().out)
    assert marker.exists() and s["github"] == "o/r" and s["ran"] == "make test"


@pytest.mark.parametrize("command", ["", "'unclosed"])
def test_bad_test_command(project, capsys, command):
    assert cli.main([str(project[0]), "--yes", "--run-tests", "--test-command", command]) == 2


def test_overall_is_the_weighted_average_of_the_areas(make):
    extra = [("x", lambda: [Check("verify", "Test suite passes", 6, 0.0, "x")])]
    repo = Repo(make({"a.py": "x = 1\n", "test_a.py": "x = 1\n"}))
    before, after = scan(repo), scan(repo, extras=extra)
    assert after["areas"]["verify"]["score"] < before["areas"]["verify"]["score"] and after["score"] < before["score"]
    average = sum(a["weight"] * a["score"] for a in after["areas"].values()) / sum(w for _, w in AREAS.values())
    assert abs(after["score"] - average) <= 1


def test_reports_count_each_root_problem_once(make):
    s = scan(Repo(make({"a.py": "x = 1\n"})))
    short = [c for c in s["checks"] if c.ratio is not None and c.ratio < .8]
    n = len(short) - 6
    assert f"This scan found {n} gaps." in as_text(s) and as_text(s).rstrip().endswith(SITE)
    assert json.loads(as_json(s))["gaps"] == n and f"found {n} gaps" in as_html(s)
    s["checks"] = [c for c in s["checks"] if c.ratio == 1]
    assert "gap" not in as_text(s) and SITE in as_text(s)


def test_unprotected_branch_is_one_gap():
    checks = github_checks("o/r", github(results=["success"] * 10))
    assert [c.ratio for c in checks[:3]] == [0, 0, 0] and gap_count({"checks": checks}) == 1
    checks = github_checks("o/r", github(True, detail={"url": "x"}))
    assert gap_count({"checks": checks}) == 2


def test_receipt_does_not_vouch_for_what_the_tests_did(project, capsys):
    cli.main([str(project[0]), "--yes", "--run-tests"])
    assert "Ran `make test`. Dragonscan itself sent nothing." in capsys.readouterr().out
