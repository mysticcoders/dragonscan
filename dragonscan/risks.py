"""Risks worth knowing about, which never change the score.

Knowledge risk comes from git history. Secrets, vulnerable dependencies and unsafe workflows come from Gitleaks,
OSV-Scanner and zizmor, which run only after a separate yes, and only if they're already installed.
"""
import json
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .repo import SKIP, TEST, Repo, safe_env

LOCKFILES = (r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lock|poetry\.lock|uv\.lock|pdm\.lock|Pipfile\.lock|"
             r"requirements\.txt|Cargo\.lock|go\.mod|Gemfile\.lock|composer\.lock|gradle\.lockfile|pom\.xml|packages\.lock\.json|pubspec\.lock|mix\.lock)$")
SECONDS = 300
FOUND = 9  # our own exit code, because Gitleaks uses 1 for errors too


@dataclass
class Risk:
    name: str
    status: str  # "found", "clear", "unknown" or "skipped"
    evidence: str
    details: list[str] = field(default_factory=list)


def skipped(name: str, tool: str, missing: bool = False, declined: bool = False) -> Risk:
    """A note that a check didn't run and why, so that silence isn't mistaken for a clean result."""
    if missing:
        return Risk(name, "skipped", f"Not checked, because {tool} isn't installed")
    return Risk(name, "skipped", "Not checked, because you skipped it" if declined else f"Not checked. Add --{name.lower()} to include it")


class ToolFailed(Exception):
    pass


def installed(tool: str) -> bool:
    return shutil.which(tool) is not None


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def run_tool(args: list[str], ok: tuple[int, ...]) -> Any:
    """Run a scanner outside the scanned repo, with git locked down, and return its JSON.

    Its error text is dropped on purpose, because a secret scanner's could quote a secret.
    """
    try:
        r = subprocess.run(args, cwd=tempfile.gettempdir(), env=safe_env(), stdin=subprocess.DEVNULL, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=SECONDS)
    except subprocess.TimeoutExpired:
        raise ToolFailed(f"{args[0]} was stopped after {SECONDS // 60} minutes") from None
    except OSError as e:
        raise ToolFailed(f"Could not run {args[0]}: {e.strerror}") from None
    if r.returncode not in ok:
        raise ToolFailed(f"{args[0]} failed with code {r.returncode}")
    try:
        return json.loads(r.stdout or "null")
    except (ValueError, RecursionError):
        raise ToolFailed(f"{args[0]} returned something that isn't JSON") from None


def knowledge_risk(repo: Repo) -> Risk | None:
    """Files that change often but that only one person has changed. Counts people and never names them."""
    people = {who for who, _ in repo.touches}
    if len(repo.messages) < 30 or not people:
        return None
    if len(people) == 1:
        return Risk("Knowledge", "found", f"One person made every change in the last {len(repo.messages)} commits")
    authors: dict[str, set[str]] = defaultdict(set)
    source = set(repo.source)
    for who, name in repo.touches:
        if name in source:
            authors[name].add(who)
    top = [f for f, n in Counter({f: repo.churn[f] for f in authors}).most_common(20) if n >= 5]
    alone = [f for f in top if len(authors[f]) == 1]
    if not top:
        return None
    return Risk("Knowledge", "found" if alone else "clear",
                f"{len(alone)} of the {len(top)} most-changed files had only one author in the last {len(repo.messages)} commits",
                [f"{f} ({repo.churn[f]} changes)" for f in alone[:5]])


def secret_risk(repo: Repo) -> Risk:
    """Possible secrets in the whole history. Secrets stay in memory just long enough to count them once each."""
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "gitleaks.toml"  # ours, because the repo's own could switch findings off
        config.write_text("[extend]\nuseDefault = true\n", "utf-8")
        try:
            found = run_tool(["gitleaks", "git", str(repo.root), "--config", str(config), "--no-banner", "--log-level", "error",
                              "--report-format", "json", "--report-path", "-", "--exit-code", str(FOUND), "--redact=0",
                              # Without the first two, git runs programs named in the repo's config. Without the third, a
                              # secret in a renamed file is only reported under its old name.
                              "--log-opts=--no-textconv --no-ext-diff --no-renames --full-history --all"], (0, FOUND))
        except ToolFailed as e:
            return Risk("Secrets", "unknown", str(e))
    places: dict[str, dict[str, str]] = defaultdict(dict)
    holders: dict[str, set[str]] = defaultdict(set)
    for x in found or []:
        places[x["Secret"]].setdefault(x["File"], x["RuleID"])
        holders[x["File"]].add(x["Secret"])
    live: dict[str, str] = {}
    unread: dict[str, str] = {}
    for f, secrets in holders.items():  # one file in memory at a time
        text = repo.peek(f)
        if text is None and f in repo.fileset:
            unread |= {x: f for x in secrets}
        elif text is not None:
            live |= {x: f for x in secrets if x in text}
    current: list[tuple[str, str]] = []
    past: list[tuple[str, str]] = []
    unsure: list[tuple[str, str]] = []
    tests: list[tuple[str, str]] = []
    for secret, spots in places.items():
        f = live.get(secret) or unread.get(secret) or next(iter(spots))
        only_tests = all(map(TEST.search, spots))
        (tests if only_tests else current if secret in live else unsure if secret in unread else past).append((f, spots[f]))
    n = len(current) + len(past) + len(unsure)
    evidence = (f"{plural(n, 'possible secret')}: {len(current)} in the current files, {len(past)} only in history"
                f"{f', {len(unsure)} in files too large or unusual to check' if unsure else ''}." if n
                else f"No likely secrets found in the git history{' outside test files' if tests else ''}.")
    if tests:
        evidence += f" {len(tests)} more in test files, which are often fake." if n else f" {len(tests)} possible in test files, which are often fake."
    if ".gitleaksignore" in repo.fileset:
        evidence += " Its .gitleaksignore may hide some findings."
    labeled = ((current, "in the current files"), (unsure, "current files not checked"), (past, "only in history"), (tests, "in a test file"))
    return Risk("Secrets", "found" if n else "clear", evidence, [f"{f}: {rule}, {where}" for group, where in labeled for f, rule in group][:8])


def lockfiles(repo: Repo) -> list[str]:
    """Tracked dependency files, skipping vendored code."""
    return [f for f in repo.match(LOCKFILES) if not SKIP.search(f) and repo.inside(f)]


def dependency_risk(repo: Repo) -> Risk:
    """Dependencies with published vulnerabilities, matched on this machine against a downloaded copy of OSV's data."""
    locks = lockfiles(repo)
    args = ["osv-scanner", "scan", "source", "--offline-vulnerabilities", "--download-offline-databases", "--no-resolve",
            "--no-call-analysis=go", "--no-call-analysis=rust", "--format", "json", "--verbosity", "error"]
    try:
        found = run_tool([*args, *(f"--lockfile={repo.root / f}" for f in locks)], (0, 1)) or {}
    except ToolFailed as e:
        return Risk("Dependencies", "unknown", str(e))
    worst: dict[str, float] = {}
    by_file: dict[str, dict[str, float]] = {}
    for result in found.get("results") or []:
        name = local_name(repo, result.get("source", {}).get("path", ""))
        for p in result.get("packages") or []:
            scores = [float(g.get("max_severity") or 0) for g in p.get("groups") or []]
            if scores:
                key = f"{p['package']['name']} {p['package']['version']}"
                worst[key] = max(worst.get(key, 0), *scores)
                here = by_file.setdefault(name, {})
                here[key] = max(here.get(key, 0), *scores)
    read = plural(len(locks), "dependency file")
    if not worst:
        return Risk("Dependencies", "clear", f"No known vulnerabilities found in {read}")
    severe = sum(x >= 7 for x in worst.values())
    details = []
    for name, here in sorted(by_file.items(), key=lambda x: (-max(x[1].values()), -len(x[1]), x[0])):
        top = max(here, key=here.__getitem__)
        details.append(f"{name}: {plural(len(here), 'package')}, worst is {top} ({f'severity {here[top]:g} of 10' if here[top] else 'no severity given'})")
    return Risk("Dependencies", "found", f"{plural(len(worst), 'package')} with known vulnerabilities, {severe} rated high or critical, "
                f"in {len(by_file)} of {read}", details[:8])


def local_name(repo: Repo, path: str) -> str:
    """A scanner's absolute path as a path inside the repo."""
    try:
        return Path(path).relative_to(repo.root).as_posix()
    except ValueError:
        return path or "unknown file"


def workflow_files(repo: Repo) -> list[str]:
    """GitHub workflows and actions that zizmor can check."""
    return [f for f in repo.match(r"^\.github/workflows/[^/]+\.ya?ml$|(^|/)action\.ya?ml$") if not SKIP.search(f) and repo.inside(f)]


def workflow_risk(repo: Repo) -> Risk:
    """Security problems in GitHub workflows, from zizmor in its offline mode. Leaves out low severity and low confidence."""
    files = workflow_files(repo)
    try:
        found = run_tool(["zizmor", "--offline", "--quiet", "--format", "json", *(str(repo.root / f) for f in files)], (0, 11, 12, 13, 14)) or []
    except ToolFailed as e:
        return Risk("Workflows", "unknown", str(e))
    kinds: dict[str, list[str]] = defaultdict(list)
    high = set()
    for x in found:
        level = x["determinations"]
        if x.get("ignored") or level["severity"] not in ("Medium", "High") or level["confidence"] not in ("Medium", "High"):
            continue
        place: dict[str, str] = next((y["symbolic"]["key"].get("Local", {}) for y in x.get("locations") or [] if y["symbolic"].get("kind") == "Primary"), {})
        kinds[x["desc"]].append(local_name(repo, place.get("verbatim_path") or place.get("given_path") or ""))
        if level["severity"] == "High":
            high.add(x["desc"])
    read = plural(len(files), "GitHub workflow file")
    hidden = " Its zizmor config may hide some findings." if repo.match(r"^(\.github/)?zizmor\.ya?ml$") else ""
    if not kinds:
        return Risk("Workflows", "clear", f"No likely security problems found in {read}.{hidden}")
    details = [f"{desc}: {plural(len(where), 'place')}, in {', '.join(sorted(set(where))[:3])}"
               for desc, where in sorted(kinds.items(), key=lambda x: (x[0] not in high, -len(x[1])))]
    return Risk("Workflows", "found", f"{plural(len(kinds), 'kind')} of security problem in {read}, {len(high)} rated high.{hidden}", details[:8])
