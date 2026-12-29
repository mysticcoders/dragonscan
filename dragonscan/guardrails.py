"""The delivery guardrails area: CI, code owners and pull request templates."""
import re
from collections.abc import Iterator

from .commands import runs_lint, runs_tests, without_installs, without_mentions
from .repo import Repo, uncomment
from .rubric import Check

# CI keys that label or cache things, so a tool named there wasn't necessarily run.
LABEL = re.compile(r"^\s*(-\s+)?(name|key|restore-keys|path|id|if|needs|description|group)\s*:|^\s*-?\s*[\w-]+:\s*$|\buses:.*/setup-", re.I)
ACTION_PATH = re.compile(r"\$\{\{\s{0,9}github\.action_path\s{0,9}\}\}|\$\{?GITHUB_ACTION_PATH\}?")  # the folder an action is in


def local_actions(r: Repo) -> dict[str, str]:
    """The repo's own GitHub actions that its workflows use, directly or through each other, and the steps each one runs.

    Only the `runs` section counts, because inputs and descriptions can mention a tool without running it.
    Variables for the action's folder are filled in, so that scripts beside it can be followed.
    """
    found: dict[str, str] = {}
    queue = [uncomment(r.text(f)) for f in r.ci_files if f.startswith(".github/")]
    while queue:
        for path in re.findall(r"^[ \t]*(?:-[ \t]+)?uses[ \t]*:[ \t]*[\"']?\./([^\s\"'#]*)", queue.pop(), re.M):
            folder = path.strip("/")
            for name in (f"{folder}/action.yml".lstrip("/"), f"{folder}/action.yaml".lstrip("/")):
                if name in r.fileset and name not in found:
                    steps = "".join(re.split(r"^runs[ \t]*:", uncomment(r.text(name)), maxsplit=1, flags=re.M)[1:])
                    found[name] = (folder or ".").join(ACTION_PATH.split(steps))
                    queue.append(found[name])
    return found


def ci_commands(r: Repo) -> str:
    """CI text plus the actions, recipes and scripts it calls, without comments, labels, printed messages and package installs."""
    raw = "\n".join([*(uncomment(r.text(f)) for f in r.ci_files), *local_actions(r).values()])
    raw = "\n".join(x for x in raw.splitlines() if not LABEL.search(x))
    return r.expand(without_mentions(without_installs(raw)))


def pull_request_trigger(r: Repo) -> bool:
    """Whether CI is triggered by pull or merge requests, not just mentions them."""
    for f in r.ci_files:
        text = uncomment(r.text(f))
        if f.startswith(".github/"):
            on = re.search(r"^[\"']?on[\"']?\s*:(.*?)(?=^[^\s\-\]}]|\Z)", text, re.M | re.S)
            if on and re.search(r"\b(pull_request|pull_request_target)\b", on[1]):
                return True
        elif re.search(r"merge_request|MergeRequest|pull-requests|pullrequest|^pr:(?!\s*none)|\bCHANGE_ID\b|\bchangeRequest\b", text, re.I | re.M):
            return True
    return False


def guardrails(r: Repo) -> Iterator[Check]:
    A, ci = "guardrails", r.ci_files
    b = "" if ci else "ci"
    full = ci_commands(r)
    yield Check(A, "CI pipeline", 5, float(bool(ci)), f"Found {', '.join(ci[:3])}" if ci else "No CI configuration in the repo", root=b)
    ok = runs_tests(full, r.has_blood)
    yield Check(A, "CI runs tests", 6, float(ok), "CI invokes a test command" if ok else "No test command found in CI", root=b)
    ok = runs_lint(full, r.has_blood)
    yield Check(A, "CI runs lint or type checks", 3, float(ok), "CI invokes a linter or type checker" if ok else "No lint or type check found in CI", root=b)
    ok = pull_request_trigger(r)
    yield Check(A, "Checks run on pull requests", 2, float(ok), "CI has a pull or merge request trigger" if ok else "No pull or merge request trigger found",
                root=b)
    own = r.match(r"^(\.github/|\.gitlab/|docs/)?CODEOWNERS$")
    yield Check(A, "Code owners", 2, float(bool(own)), f"Found {own[0]}" if own else "No CODEOWNERS file")
    tpl = r.match(r"pull_request_template(\.md$|/)|^\.gitlab/merge_request_templates/")
    yield Check(A, "PR or MR template", 2, float(bool(tpl)), f"Found {tpl[0]}" if tpl else "No pull or merge request template")
