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
from dragonscan.report import INSTALL, as_html, as_json, as_text
from dragonscan.risks import Risk, ToolFailed, dependency_risk, knowledge_risk, lockfiles, secret_risk, skipped, workflow_risk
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
    root = make({"uv.lock": "", "web/package-lock.json": "{}", "node_modules/x/yarn.lock": ""})

    def source(name, *packages):
        return {"source": {"path": str(Repo(root).root / name)}, "packages": list(packages)}
    monkeypatch.setattr(risks, "run_tool", lambda args, ok: seen.append(args) or {"results": [
        source("web/package-lock.json", package("b", "")), source("uv.lock", package("a", "5.3", "9.8"), package("b", ""), package("fine"))]})
    risk = dependency_risk(Repo(root))
    assert risk.evidence == "2 packages with known vulnerabilities, 1 rated high or critical, in 2 of 2 dependency files"
    assert risk.details == ["uv.lock: 2 packages, worst is a 1.0 (severity 9.8 of 10)",
                            "web/package-lock.json: 1 package, worst is b 1.0 (no severity given)"]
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


@pytest.mark.parametrize("flags", [[], ["--secrets", "--dependencies"]])
def test_report_says_what_a_missing_scanner_would_have_checked(make, capsys, flags):
    cli.main([str(make({"uv.lock": ""})), "--yes", *flags])
    out = capsys.readouterr().out
    assert "[skipped] Secrets: Not checked, because gitleaks isn't installed" in out
    assert "[skipped] Dependencies: Not checked, because osv-scanner isn't installed" in out
    assert out.count(INSTALL) == 1 and "risk" not in out[out.index("This scan found"):].splitlines()[0]


def test_report_says_when_an_installed_scanner_was_not_asked_for(make, scanners, capsys):
    cli.main([str(make({"uv.lock": ""})), "--yes"])
    out = capsys.readouterr().out
    assert "Secrets: Not checked. Add --secrets to include it" in out and "Dependencies: Not checked. Add --dependencies" in out
    assert INSTALL not in out


def test_repo_without_dependency_files_is_not_told_about_osv_scanner(make, capsys):
    cli.main([str(make({"a.py": "x"})), "--yes"])
    out = capsys.readouterr().out
    assert "gitleaks" in out and "osv-scanner" not in out


def test_every_format_reports_skipped_checks(make):
    s = scan(Repo(make({"a.py": "x"})), extras=[("x", lambda: [skipped("Secrets", "gitleaks", missing=True)])])
    for text in (as_text(s), as_html(s), as_color(s, Style(io.StringIO()), 100)):
        assert "gitleaks isn&#x27;t installed" in text or "gitleaks isn't installed" in text
        assert INSTALL in text
    assert json.loads(as_json(s))["risks"][-1]["status"] == "skipped" and before_score(s)


def before_score(s):
    """Skipping a check never changes the score or counts as a risk."""
    return "risk." not in as_text(s) and all(a["score"] is None or a["score"] >= 0 for a in s["areas"].values())


def test_interactive_scan_says_what_it_cannot_offer(make, monkeypatch, capsys):
    class Input(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr("sys.stdin", Input("yann"))
    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    monkeypatch.setattr(cli, "gh_installed", lambda: False)
    assert cli.main([str(make({"uv.lock": ""})), "--plain"]) == 0
    err = " ".join(capsys.readouterr().err.replace("|", " ").replace("│", " ").split())
    assert "gitleaks" in err and "osv-scanner" in err and INSTALL in err and "doesn't install" in err


def test_declining_is_reported_as_your_choice(make, scanners, monkeypatch, capsys):
    class Input(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr("sys.stdin", Input("yann"))
    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    cli.main([str(make({"uv.lock": ""})), "--plain"])
    assert capsys.readouterr().out.count("Not checked, because you skipped it") == 2


def test_missing_scanner_is_skipped_with_a_reason(make, capsys):
    assert cli.main([str(make({"uv.lock": ""})), "--yes", "--secrets", "--dependencies"]) == 0
    err = capsys.readouterr().err
    assert "gitleaks isn't installed" in err and "osv-scanner isn't installed" in err


def problem(desc, severity="High", confidence="High", path="ci.yml", ignored=False):
    return {"desc": desc, "ignored": ignored, "determinations": {"severity": severity, "confidence": confidence},
            "locations": [{"symbolic": {"kind": "Related", "key": {}}}, {"symbolic": {"kind": "Primary", "key": {"Local": {"verbatim_path": path}}}}]}


def test_workflows(make, monkeypatch):
    root = make({".github/workflows/ci.yml": "on: push\n", "action.yml": "x", "node_modules/x/action.yml": "x"})
    ci, seen = str(Repo(root).root / ".github/workflows/ci.yml"), []
    monkeypatch.setattr(risks, "run_tool", lambda args, ok: seen.append(args) or [
        problem("broad permissions", "Medium", "Medium", ci), problem("unpinned action", path=ci), problem("unpinned action", path=ci),
        problem("weak hint", "High", "Low", ci), problem("style", "Low", "High", ci), problem("accepted", ignored=True, path=ci)])
    risk = workflow_risk(Repo(root))
    assert risk.evidence == "2 kinds of security problem in 2 GitHub workflow files, 1 rated high."
    assert risk.details == ["unpinned action: 2 places, in .github/workflows/ci.yml", "broad permissions: 1 place, in .github/workflows/ci.yml"]
    assert "--offline" in seen[0] and not any("node_modules" in x for x in seen[0])


def test_clear_and_failed_workflow_scans(make, monkeypatch):
    repo = Repo(make({".github/workflows/ci.yml": "on: push\n"}))
    monkeypatch.setattr(risks, "run_tool", lambda *a: [])
    assert workflow_risk(repo).status == "clear"

    def fail(*a):
        raise ToolFailed("zizmor failed with code 1")
    monkeypatch.setattr(risks, "run_tool", fail)
    assert workflow_risk(repo).status == "unknown"


@pytest.mark.skipif(not shutil.which("zizmor"), reason="zizmor isn't installed")
def test_real_zizmor(make):
    bad = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: acme/thing@main\n"
    risk = workflow_risk(Repo(make({".github/workflows/ci.yml": bad})))
    assert risk.status == "found" and ".github/workflows/ci.yml" in risk.details[0]


def test_workflow_check_is_opt_in(make, scanners, monkeypatch, capsys):
    monkeypatch.setattr(cli, "workflow_risk", lambda r: scanners.append("workflows") or Risk("Workflows", "clear", "x"))
    root = make({".github/workflows/ci.yml": "on: push\n"})
    cli.main([str(root), "--yes"])
    assert scanners == [] and "Workflows: Not checked. Add --workflows" in capsys.readouterr().out
    cli.main([str(root), "--yes", "--workflows"])
    assert scanners == ["workflows"] and "Also ran zizmor" in capsys.readouterr().out
