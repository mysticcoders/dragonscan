import argparse
import shlex
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from .checks import Step, scan
from .extras import TEST_MINUTES, gh_installed, github_checks, github_name, suggest_tests, test_run_checks
from .repo import SCOPES, GitFailed, NotARepo, Repo
from .report import as_html, as_json, as_text, clean
from .risks import Risk, dependency_risk, installed, lockfiles, secret_risk, skipped, workflow_files, workflow_risk
from .ui import (
    TOOLS,
    Declined,
    Show,
    Style,
    as_color,
    ask_dependencies,
    ask_github,
    ask_scopes,
    ask_secrets,
    ask_tests,
    ask_to_list,
    ask_workflows,
    banner,
    tell_missing,
)


def scope_list(value: str) -> list[str]:
    """Parse --allow, refusing unknown names so a typo can't quietly change what's read."""
    names = [x.strip() for x in value.split(",") if x.strip()]
    unknown = [x for x in names if x not in SCOPES]
    if unknown or not names:
        raise argparse.ArgumentTypeError(f"choose from {', '.join(SCOPES)}")
    return names


def parser() -> argparse.ArgumentParser:
    scopes = "\n".join(f"  {k:8} {v.reads}" for k, v in SCOPES.items())
    tools = "\n".join(f"  {k:12} {license_:11} {maker}" for k, (maker, license_) in TOOLS.items())
    p = argparse.ArgumentParser(
        prog="dragonscan", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Is your codebase ready for AI agents? Asks before it reads. Contacts GitHub or runs your tests only if you say so.",
        epilog=f"what it can read, besides the names of tracked files:\n{scopes}\n\n"
               "--yes and --allow never include --github, --secrets, --dependencies, --workflows or --run-tests.\n\n"
               f"open source tools it can run, using your installed copy (none are included):\n{tools}")
    p.add_argument("path", nargs="?", default=".")
    consent = p.add_mutually_exclusive_group()
    consent.add_argument("-y", "--yes", action="store_true", help="allow everything listed below without asking (for CI)")
    consent.add_argument("--allow", type=scope_list, metavar="LIST", help="allow only these, without asking, such as docs,config")
    p.add_argument("--github", action="store_true", help="look up branch protection and CI runs with your gh sign-in")
    p.add_argument("--secrets", action="store_true", help="look for committed secrets with gitleaks, in all files and history")
    p.add_argument("--dependencies", action="store_true", help="check for vulnerable packages with osv-scanner; downloads public data")
    p.add_argument("--workflows", action="store_true", help="check GitHub workflows for security problems with zizmor, offline")
    p.add_argument("--run-tests", action="store_true", help=f"run the repo's tests once, for up to {TEST_MINUTES} minutes; only for repos you trust")
    p.add_argument("--test-command", metavar="CMD", help="the command --run-tests uses, instead of the detected one")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    p.add_argument("--html", metavar="FILE", help="also write an HTML report")
    p.add_argument("--min", type=int, metavar="N", help="exit 1 if the score is below N (for CI)")
    p.add_argument("--no-animation", action="store_true", help="skip the dragon animation")
    p.add_argument("--plain", action="store_true", help="no color, dragon or animation")
    return p


def main(argv: list[str] | None = None) -> int:
    """Exit codes: 0 done, 1 below --min, 2 couldn't scan or permission refused, 130 interrupted."""
    a = parser().parse_args(argv)
    err = sys.stderr
    for stream in (sys.stdout, err):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return run(a, err)
    except Declined:
        print("\nStopped. Nothing was scanned.", file=err)
        return 2
    except (NotARepo, GitFailed, OSError) as e:
        print(f"dragonscan: {clean(e)}", file=err)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=err)
        return 130


def optional_tools(a: argparse.Namespace, repo: Repo, asking: bool, err: TextIO, style: Style) -> tuple[list[str], list[Risk]]:
    """(scanners to run, notes on the ones that won't). Each needs a flag or a yes, and missing ones are never installed."""
    files = lockfiles(repo)
    if a.dependencies and not files:
        print("dragonscan: skipping --dependencies, because I found no dependency files", file=err)
    choices: list[tuple[str, str, bool, str, Callable[[], bool]]] = [
        ("Secrets", "gitleaks", a.secrets, "Finds leaked passwords and keys.", lambda: ask_secrets(sys.stdin, err, style)),
    ]
    if files:
        choices.append(("Dependencies", "osv-scanner", a.dependencies, "Finds packages with known vulnerabilities.",
                        lambda: ask_dependencies(files, sys.stdin, err, style)))
    workflows = workflow_files(repo)
    if a.workflows and not workflows:
        print("dragonscan: skipping --workflows, because I found no GitHub workflows", file=err)
    if workflows:
        choices.append(("Workflows", "zizmor", a.workflows, "Finds unsafe steps in GitHub workflows.",
                        lambda: ask_workflows(workflows, sys.stdin, err, style)))
    missing = [c for c in choices if not installed(c[1])]
    if asking and missing:
        tell_missing([(tool, why) for _, tool, _, why, _ in missing], err, style)
    run, notes = [], []
    for choice in choices:
        name, tool, flag, _, question = choice
        if choice in missing:
            if flag:
                print(f"dragonscan: skipping --{name.lower()}, because {tool} isn't installed", file=err)
            notes.append(skipped(name, tool, missing=True))
        elif flag or (asking and question()):
            run.append(tool)
        else:
            notes.append(skipped(name, tool, declined=asking))
    return run, notes


def optional_steps(a: argparse.Namespace, repo: Repo, asking: bool, err: TextIO, style: Style) -> tuple[str | None, str | None]:
    """(GitHub repo, test command) the user approved by flag or answer. Each is None unless approved."""
    name = github_name(repo) if a.github or (asking and gh_installed()) else None
    if a.github and not name:
        print("dragonscan: skipping --github, because origin isn't a github.com repo", file=err)
    if name and not a.github and not ask_github(name, sys.stdin, err, style):
        name = None
    command = a.test_command or suggest_tests(repo) if a.run_tests or asking else None
    if a.run_tests and not command:
        print("dragonscan: skipping --run-tests, because I couldn't find a test command. Give one with --test-command.", file=err)
    if command and not a.run_tests:
        command = ask_tests(repo.root, command, sys.stdin, err, style)
    return name, command


def run(a: argparse.Namespace, err: TextIO) -> int:
    asking = not (a.yes or a.allow)
    if a.test_command is not None:
        try:
            if not shlex.split(a.test_command):
                raise ValueError("it's empty")
        except ValueError as e:
            print(f"dragonscan: can't use --test-command: {e}", file=err)
            return 2
    if asking and not (sys.stdin.isatty() and err.isatty()):
        print("dragonscan: I need permission before I read a repo, and there's no terminal to ask on.\n"
              "Pass --yes to allow everything, or --allow with some of: " + ", ".join(SCOPES) + ". See --help for what each one reads.", file=err)
        return 2
    style = Style(err, a.plain)
    if asking:
        banner(err, style)
        ask_to_list(Path(a.path).resolve(), sys.stdin, err, style)
    repo = Repo(a.path, allow=())
    repo.allow(ask_scopes(repo, sys.stdin, err, style) if asking else a.allow or SCOPES)
    tools, notes = optional_tools(a, repo, asking, err, style)
    name, command = optional_steps(a, repo, asking, err, style)
    extras: list[Step] = []
    if "gitleaks" in tools:
        extras.append(("Looking for secrets with gitleaks", lambda: [secret_risk(repo)]))
    if "osv-scanner" in tools:
        extras.append(("Checking dependencies with osv-scanner", lambda: [dependency_risk(repo)]))
    if "zizmor" in tools:
        extras.append(("Checking workflows with zizmor", lambda: [workflow_risk(repo)]))
    if notes:
        extras.append(("Finishing up", lambda: notes))
    if name:
        extras.append((f"Asking GitHub about {name}", lambda: github_checks(name)))
    if command:
        extras.append((f"Running {clean(command)}", lambda: test_run_checks(repo.root, command)))
    if style.on and not a.no_animation:
        with Show(repo, err, style) as show:
            result = scan(repo, show.progress, extras)
    else:
        result = scan(repo, extras=extras)
    result |= {"github": name, "ran": command, "tools": tools}
    out = Style(sys.stdout, a.plain)
    if a.json:
        print(as_json(result))
    elif out.on:
        print(as_color(result, out, shutil.get_terminal_size().columns))
    else:
        print(as_text(result))
    if a.html:
        Path(a.html).write_text(as_html(result), "utf-8")
    return int(a.min is not None and result["score"] < a.min)
