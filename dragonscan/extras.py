"""The two things a scan does only after a separate yes: ask GitHub through `gh`, and run the repo's tests."""
import json
import os
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .checks import Check, grade
from .repo import Repo

TEST_MINUTES = 10


class Unavailable(Exception):
    pass


def github_name(repo: Repo) -> str | None:
    """OWNER/NAME if the origin remote is on github.com, else None. Reads local git config only."""
    url = repo._git("config", "--get", "remote.origin.url", ok=(0, 1)).strip()
    m = re.fullmatch(r"(?:https://(?:[^@/\s]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])([\w-]+)/([\w.-]+?)(?:\.git)?/?", url)
    return f"{m[1]}/{m[2]}" if m and m[2] not in (".", "..") else None


def gh_get(path: str) -> Any:
    """One read-only GitHub API request. Runs outside the scanned repo so its config has no say.

    Only the status code is kept from an error, because the text could include proxy credentials.
    """
    env = os.environ | {"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"}
    try:
        r = subprocess.run(["gh", "api", "--method", "GET", "--hostname", "github.com", path], cwd=tempfile.gettempdir(), env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unavailable(f"could not run gh ({type(e).__name__})") from e
    if r.returncode:
        status = re.search(r"\(HTTP (\d{3})\)", r.stderr)
        raise Unavailable(f"gh failed with {f'HTTP {status[1]}' if status else f'code {r.returncode}'}")
    try:
        return json.loads(r.stdout)
    except (ValueError, RecursionError) as e:
        raise Unavailable("gh returned something that isn't JSON") from e


def attempt(path: str, get: Callable[[str], Any]) -> tuple[Any, str | None]:
    """(answer, None) or (None, reason)."""
    try:
        return get(path), None
    except Unavailable as e:
        return None, str(e)


def github_checks(name: str, get: Callable[[str], Any] | None = None) -> list[Check]:
    """Branch protection, required review and CI results. Anything GitHub won't tell us is left unscored."""
    get, A = get or gh_get, "guardrails"
    info, why = attempt(f"repos/{name}", get)
    if info is None:
        return [Check(A, "Default branch is protected", 3, None, f"GitHub didn't answer: {why}")]
    branch = info["default_branch"]
    at = quote(branch, safe="")
    state, state_why = attempt(f"repos/{name}/branches/{at}", get)
    rules, rules_why = attempt(f"repos/{name}/rules/branches/{at}?per_page=100", get)
    classic = bool(state and state.get("protected"))
    kinds = {x["type"]: x.get("parameters") or {} for x in rules or []}
    known = state is not None and rules is not None
    unknown = f"GitHub didn't say: {state_why or rules_why}"
    guarded = classic or bool(kinds.keys() & {"pull_request", "required_status_checks", "update"})
    root = "" if guarded else "protection"
    out = [Check(A, "Default branch is protected", 3, 1.0 if guarded else 0.0 if known else None,
                 f"{branch} has protection rules" if guarded else f"{branch} has no protection rules" if known else unknown, root=root)]

    approvals, unsure = kinds.get("pull_request", {}).get("required_approving_review_count", 0), not known
    # Rulesets also make GitHub call a branch protected. Classic protection can only hide something if it's on.
    classic_on = classic and ((state or {}).get("protection") or {}).get("enabled", True)
    if classic_on and not approvals:
        detail, _ = attempt(f"repos/{name}/branches/{at}/protection", get)
        unsure = detail is None or not known
        approvals = ((detail or {}).get("required_pull_request_reviews") or {}).get("required_approving_review_count", 0)
    out.append(Check(A, "Review is required to merge", 3, 1.0 if approvals else None if unsure else 0.0,
                     f"{approvals} approving review(s) required" if approvals else "GitHub only shows this to repo admins" if unsure and known
                     else unknown if unsure else "No approving review is required", root=root))

    old = (((state or {}).get("protection") or {}).get("required_status_checks") or {}).get("contexts") or []
    needed = {*old, *(x["context"] for x in kinds.get("required_status_checks", {}).get("required_status_checks", []))}
    out.append(Check(A, "Status checks are required to merge", 3, 1.0 if needed else 0.0 if known else None,
                     f"{len(needed)} required: {', '.join(sorted(needed)[:4])}" if needed else "No status checks are required" if known else unknown,
                     root=root))

    found, why = attempt(f"repos/{name}/actions/runs?branch={quote(branch, safe='')}&status=completed&per_page=50", get)
    runs = [x for x in (found or {}).get("workflow_runs", []) if x["conclusion"] in ("success", "failure", "timed_out")]
    good = [x for x in runs if x["conclusion"] == "success"]
    if len(runs) < 5:
        out.append(Check(A, "CI passes on the default branch", 2, None,
                         f"GitHub didn't say: {why}" if why else f"Only {len(runs)} finished runs on {branch}, too few to judge"))
    else:
        minutes = statistics.median(run_minutes(x) for x in runs)
        out.append(Check(A, "CI passes on the default branch", 2, grade(1 - len(good) / len(runs), .05, .4),
                         f"{len(good)} of the last {len(runs)} runs on {branch} succeeded; the median took {minutes:.1f} minutes"))
    return out


def run_minutes(run: dict[str, Any]) -> float:
    start, end = (datetime.fromisoformat(run[k].replace("Z", "+00:00")) for k in ("run_started_at", "updated_at"))
    return (end - start).total_seconds() / 60


def suggest_tests(repo: Repo) -> str | None:
    """The likeliest test command, or None. The user sees it before it runs.

    Only looks at the repo's root, where the command runs. From a missing or nested file, these tools could search
    parent folders and run another project's tests.
    """
    for command in ("just test", "make test", "npm test"):
        if command in repo.root_tasks:
            return command
    if repo.inside("Cargo.toml"):
        return "cargo test"
    if repo.inside("go.mod"):
        return "go test ./..."
    if any(f.endswith(".py") for f in repo.tests):
        return "uv run pytest -q" if repo.inside("uv.lock") and repo.inside("pyproject.toml") else "python3 -m pytest -q"
    return None


def stop(process: subprocess.Popen[bytes]) -> None:
    """End a test run and everything it started."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()


def test_run_checks(root: Path, command: str, seconds: float = TEST_MINUTES * 60) -> list[Check]:
    """Run the approved command once and score whether it passed and how long it took.

    The output is thrown away, because failing tests often print credentials.
    """
    A = "verify"
    start = time.monotonic()
    try:
        p = subprocess.Popen(shlex.split(command), cwd=root, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        return [Check(A, "Test suite passes", 6, None, f"Could not start `{command}`: {e.strerror}")]
    try:
        code = p.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return [Check(A, "Test suite passes", 6, None, f"`{command}` was stopped after {seconds / 60:g} minutes"),
                Check(A, "Test suite is fast", 2, 0.0, f"Still running after {seconds / 60:g} minutes")]
    finally:
        stop(p)
    took = time.monotonic() - start
    return [Check(A, "Test suite passes", 6, float(code == 0), f"`{command}` {'passed' if code == 0 else f'exited with code {code}'}"),
            Check(A, "Test suite is fast", 2, grade(took, 60, 600) if code == 0 else None,
                  f"Took {took:.0f} seconds" if code == 0 else "Not judged, because the run failed")]


def gh_installed() -> bool:
    return shutil.which("gh") is not None
