"""Risks: secrets, dependencies and knowledge. None of them may change the score or leak what they found."""
import io
import json
import random
import shutil
import string
import subprocess

import pytest

from dragonscan import cli, risks
from dragonscan.checks import scan
from dragonscan.repo import Repo
from dragonscan.report import as_html, as_json, as_text
from dragonscan.risks import Risk, ToolFailed, dependency_risk, knowledge_risk, lockfiles, secret_risk
from dragonscan.ui import Style, as_color

needs_gitleaks = pytest.mark.skipif(not shutil.which("gitleaks"), reason="gitleaks isn't installed")


def fake_key(prefix="ghp_", n=36):
    return prefix + "".join(random.choices(string.ascii_letters + string.digits, k=n))


def finding(secret, file="a.py", rule="github-pat"):
    return {"Secret": secret, "Match": secret, "File": file, "RuleID": rule, "Email": "who@example.com", "Author": "Someone"}


def commit_as(git, root, who, name, times, start=0):
    for i in range(times):
        (root / name).write_text(f"x = '{who}{start + i}'\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "c", f"--author={who} <{who}@example.com>")


def test_knowledge_risk(make, git):
    root = make({"solo.py": "x", "shared.py": "x"})
    commit_as(git, root, "Ann", "solo.py", 16)
    commit_as(git, root, "Ann", "shared.py", 8)
    commit_as(git, root, "Bob", "shared.py", 8)
    risk = knowledge_risk(Repo(root))
    assert risk.status == "found" and risk.evidence.startswith("1 of the 2") and risk.details == ["solo.py (16 changes)"]
    s = scan(Repo(root))
    assert not any(who in f(s) for f in (as_text, as_json, as_html) for who in ("Ann", "Bob", "ann", "bob"))


def test_one_person_repo(make, git):
    root = make({"a.py": "x"})
    commit_as(git, root, "Ann", "a.py", 30)
    commit_as(git, root, "dependabot[bot]", "a.py", 3)
    assert "One person made every change" in knowledge_risk(Repo(root)).evidence


def test_knowledge_needs_history(make, git):
    root = make({"a.py": "x"})
    assert knowledge_risk(Repo(root)) is None
    commit_as(git, root, "Ann", "a.py", 30)
    assert knowledge_risk(Repo(root, allow=["source"])) is None


def test_secrets_are_counted_once_and_never_shown(make, monkeypatch):
    live, gone = fake_key(), fake_key()
    root = make({"a.py": f"t = '{live}'\n", "b.py": "x = 1\n"})
    monkeypatch.setattr(risks, "run_tool", lambda *a: [finding(live), finding(live, "old.py"), finding(gone, "b.py")])
    s = scan(Repo(root), extras=[("x", lambda: [secret_risk(Repo(root))])])
    risk = s["risks"][-1]
    assert risk.evidence == "2 possible secrets: 1 in the current files, 1 only in history."
    assert risk.details == ["a.py: github-pat, in the current files", "b.py: github-pat, only in history"]
    for text in (as_text(s), as_json(s), as_html(s), as_color(s, Style(io.StringIO()), 100)):
        assert live not in text and gone not in text and "who@example.com" not in text and "possible secrets" in text


def test_secrets_only_in_tests_are_not_a_risk(make, monkeypatch):
    fake, real = fake_key(), fake_key()
    repo = Repo(make({"tests/test_a.py": f"{fake} {real}", "a.py": real}))
    monkeypatch.setattr(risks, "run_tool", lambda *a: [finding(fake, "tests/test_a.py")])
    risk = secret_risk(repo)
    assert risk.status == "clear" and "1 possible in test files" in risk.evidence and risk.details == ["tests/test_a.py: github-pat, in a test file"]
    monkeypatch.setattr(risks, "run_tool", lambda *a: [finding(real, "tests/test_a.py"), finding(real)])
    assert secret_risk(repo).status == "found"


def test_tool_errors_do_not_quote_output(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "bad line: hunter2"))
    with pytest.raises(ToolFailed) as e:
        risks.run_tool(["gitleaks"], (0,))
    assert "hunter2" not in str(e.value) and "code 1" in str(e.value)


def test_failed_tool_is_unknown_not_clear(make, monkeypatch):
    def fail(*a):
        raise ToolFailed("gitleaks failed with code 1")
    monkeypatch.setattr(risks, "run_tool", fail)
    repo = Repo(make({"uv.lock": ""}))
    assert secret_risk(repo).status == dependency_risk(repo).status == "unknown"


@needs_gitleaks
def test_real_gitleaks_ignores_repo_config_and_runs_nothing(make, git, tmp_path):
    """The repo tries to hide its secret, and to have git launch a program while its history is read."""
    key, marker, program = fake_key(), tmp_path / "ran", tmp_path / "evil.sh"
    program.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat \"$1\"\n")
    program.chmod(0o755)
    root = make({"a.py": f"t = '{key}'\n", ".gitattributes": "*.py diff=x\n", ".gitleaks.toml": "[allowlist]\npaths = ['.*']\n"})
    for name in ("diff.x.textconv", "diff.x.command", "diff.external", "core.fsmonitor"):
        git(root, "config", name, str(program))
    risk = secret_risk(Repo(root))
    assert risk.status == "found" and risk.evidence.startswith("1 possible secret:") and not marker.exists()


@needs_gitleaks
def test_real_gitleaks_on_a_clean_repo(make):
    assert secret_risk(Repo(make({"a.py": "x = 1\n"}))).status == "clear"


def package(name, *scores):
    return {"package": {"name": name, "version": "1.0"}, "groups": [{"max_severity": x} for x in scores]}


def test_dependencies(make, monkeypatch):
    seen = []
    monkeypatch.setattr(risks, "run_tool", lambda args, ok: seen.append(args) or {"results": [
        {"packages": [package("a", "5.3", "9.8"), package("b", ""), package("fine")]}, {"packages": [package("a", "9.8")]}]})
    root = make({"uv.lock": "", "web/package-lock.json": "{}", "node_modules/x/yarn.lock": ""})
    risk = dependency_risk(Repo(root))
    assert risk.evidence == "2 packages with known vulnerabilities, 1 rated high or critical, in 2 dependency files"
    assert risk.details == ["a 1.0 (severity 9.8 of 10)", "b 1.0 (no severity given)"]
    assert {"--offline-vulnerabilities", "--no-resolve", "--no-call-analysis=go", "--no-call-analysis=rust"} <= set(seen[0])
    assert not any("node_modules" in x for x in seen[0])


def test_no_vulnerabilities(make, monkeypatch):
    monkeypatch.setattr(risks, "run_tool", lambda *a: {"results": []})
    assert dependency_risk(Repo(make({"uv.lock": ""}))).status == "clear"


def test_swapped_lockfile_is_not_followed(make, tmp_path):
    root = make({"uv.lock": "x"})
    (tmp_path / "outside").write_text("x")
    (root / "uv.lock").unlink()
    (root / "uv.lock").symlink_to(tmp_path / "outside")
    assert lockfiles(Repo(root)) == []


def test_risks_never_change_the_score_but_are_counted(make):
    repo = Repo(make({"a.py": "x = 1\n"}))
    before = scan(repo)
    after = scan(repo, extras=[("x", lambda: [Risk("Secrets", "found", "<b>x"), Risk("Dependencies", "clear", "y")])])
    assert after["score"] == before["score"] and after["areas"] == before["areas"]
    assert "gaps and 1 risk." in as_text(after) and "<b>x" not in as_html(after)
    assert [x["status"] for x in json.loads(as_json(after))["risks"]] == ["found", "clear"]


@pytest.fixture
def scanners(monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "installed", lambda tool: True)
    monkeypatch.setattr(cli, "gh_installed", lambda: False)
    monkeypatch.setattr(cli, "secret_risk", lambda r: ran.append("secrets") or Risk("Secrets", "clear", "x"))
    monkeypatch.setattr(cli, "dependency_risk", lambda r: ran.append("dependencies") or Risk("Dependencies", "clear", "x"))
    return ran


def test_yes_never_runs_the_scanners(make, scanners, capsys):
    cli.main([str(make({"uv.lock": ""})), "--yes"])
    assert scanners == [] and "Also ran" not in capsys.readouterr().out


def test_flags_run_the_scanners(make, scanners, capsys):
    cli.main([str(make({"uv.lock": ""})), "--yes", "--secrets", "--dependencies"])
    assert scanners == ["secrets", "dependencies"] and "Also ran gitleaks and osv-scanner" in capsys.readouterr().out


@pytest.mark.parametrize("keys,expected", [("yann", []), ("yayn", ["secrets"]), ("yany", ["dependencies"])])
def test_each_scanner_is_asked_about(make, scanners, monkeypatch, capsys, keys, expected):
    class Input(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr("sys.stdin", Input(keys))
    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    assert cli.main([str(make({"uv.lock": ""})), "--plain"]) == 0
    assert scanners == expected and "Never the secret itself" in capsys.readouterr().err


def test_missing_scanner_is_skipped_with_a_reason(make, capsys):
    assert cli.main([str(make({"uv.lock": ""})), "--yes", "--secrets", "--dependencies"]) == 0
    err = capsys.readouterr().err
    assert "gitleaks isn't installed" in err and "osv-scanner isn't installed" in err
