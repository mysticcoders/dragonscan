"""The rubric. Weights and thresholds are provisional judgment, not a standard."""
import hashlib
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import PurePosixPath
from typing import Any

from .advice import suggest
from .repo import BUILD_FILES, CONTRIBUTOR_FILES, POLICY_FILES, RECIPE_FILES, SCOPES, TASK, TYPED, Repo, recipe_tool, uncomment
from .risks import Risk, knowledge_risk

AREAS = {
    "verify": ("Can an agent verify its work?", 30),
    "quality": ("Code quality", 25),
    "guardrails": ("Delivery guardrails", 20),
    "context": ("Agent context", 15),
    "governance": ("AI governance", 10),
}
TEST_CMD = re.compile(r"\b(pytest|unittest|tox|jest|vitest|mocha|playwright test|cargo (test|nextest)|go test|"
                      r"swift test|rspec|phpunit|dotnet test|ctest|bun test|node --test)\b|"
                      r"\bxcodebuild\b[^\n]*(\\\n[^\n]*)*\btest\b|"
                      r"(gradlew?|mvnw?)\b[^\n]*\b(test|check|build|verify)\b|\b(npm|yarn|pnpm) (run )?test\b", re.I)
LINT_CMD = re.compile(r"\b(eslint|biome|prettier|ruff|flake8|pylint|black|mypy|pyright|ktlint\w*|detekt|spotless\w*|"
                      r"checkstyle\w*|swiftlint|swift-format|swiftformat|clippy|cargo fmt|rustfmt|gofmt|golangci-lint|"
                      r"rubocop|shellcheck|tsc|pre-commit)\b", re.I)
QUIET = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'|#[^\n]*")  # strings and comments
ROOT_DOCS = r"^(README|CONTRIBUTING)(\.\w+)?$"
INSTALL = re.compile(r"\b((pip3?|pipx|uv|npm|pnpm|yarn|bun|brew|apt|apt-get|gem|cargo|poetry|pdm|conda|go|dnf|apk|choco)"
                     r"(\s+-\S+)*(\s+(pip|tool|global))?\s+(install|add)|npm\s+(ci|i))\b[^\n;&|`]*", re.I)
# CI keys that label or cache things, so a tool named there wasn't necessarily run.
LABEL = re.compile(r"^\s*(-\s+)?(name|key|restore-keys|path|id|if|needs|description|group)\s*:|^\s*-?\s*[\w-]+:\s*$|\buses:.*/setup-", re.I)

# Scopes a check can't do without, then scopes that could turn a miss into a hit.
NEEDS = {
    "Test command is documented": (["docs"], ["config", "source"]),
    "Automated tests": (["source"], []),
    "Static types": (["source"], ["config"]),
    "Linter or formatter configured": ([], ["config"]),
    "File size": (["source"], []),
    "Nesting depth": (["source"], []),
    "Duplication": (["source"], []),
    "Hotspots": (["source", "history"], []),
    "CI runs tests": (["config"], ["source"]),
    "CI runs lint or type checks": (["config"], ["source"]),
    "Checks run on pull requests": (["config"], []),
    "Instructions are lean": (["docs"], []),
    "Instructions name exact commands": (["docs"], []),
    "Instructions are accurate": (["docs"], []),
    "README": (["docs"], []),
    "AI-use policy": (["docs"], []),
    "Human review rule": (["docs"], []),
    "AI attribution in history": (["history"], []),
}


@dataclass
class Check:
    area: str
    name: str
    weight: float
    ratio: float | None  # 0..1, or None when it does not apply
    evidence: str
    details: list[str] = field(default_factory=list)
    root: str = ""  # checks that fail for the same reason share a root, and count as one gap


Step = tuple[str, Callable[[], Iterable[Check | Risk]]]  # a title, and the approved work to do


def grade(value: float, good: float, bad: float) -> float:
    """1 at or below `good`, 0 at or above `bad`, linear between."""
    return max(0.0, min(1.0, (bad - value) / (bad - good)))


def pct(x: float) -> str:
    return f"{x:.0%}" if x == 0 or x >= .01 else "<1%"


def without_installs(text: str) -> str:
    """Installing a tool isn't running it."""
    return INSTALL.sub(" ", re.sub(r"\\\n\s*", " ", text))


def ci_commands(r: Repo) -> str:
    """CI text plus the recipes and scripts it calls, without comments, labels and package installs."""
    raw = "\n".join(uncomment(r.text(f)) for f in r.ci_files)
    raw = "\n".join(x for x in raw.splitlines() if not LABEL.search(x))
    return without_installs(r.expand(without_installs(raw)))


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


def typed_functions(text: str) -> tuple[int, int]:
    """(functions with type annotations, all functions) in Python source, read as text and never parsed or run.

    A function counts as annotated if it says what it returns or has a colon directly in its parameter list. Colons
    inside strings, comments, brackets and lambdas don't count.
    """
    typed = total = 0
    for m in re.finditer(r"^[ \t]*(?:async[ \t]+)?def[ \t]+\w+", text, re.M):
        total += 1
        signature = QUIET.sub("", text[m.end():m.end() + 4000])
        depth, annotated, in_lambda = 0, False, False
        for token in re.finditer(r"[()\[\]{}:,]|->|\blambda\b", signature):
            t = token[0]
            if t in "([{":
                depth += 1
            elif t in ")]}":
                depth -= 1
            elif t == "->" and depth == 0:
                annotated = True
            elif t == "lambda":
                in_lambda = True
            elif t == "," and depth == 1:
                in_lambda = False
            elif t == ":" and depth == 0:
                break
            elif t == ":" and depth == 1 and not in_lambda and "(" in signature[:token.start()]:
                annotated = True
        typed += annotated
    return typed, total


def static_types(r: Repo) -> tuple[float | None, str]:
    """Share of source lines that a type checker can really check, and the evidence.

    Python counts by how many functions are annotated, and only if a checker is configured. A config on its own proves
    nothing, because checkers skip functions without annotations.
    """
    scope = sum(r.loc(f) for f in r.source if not f.endswith(".sh"))
    if not scope:
        return None, "No source files to type check"
    lines: float = sum(r.loc(f) for f in r.source if PurePosixPath(f).suffix.lower() in TYPED)
    python = [f for f in r.source if f.endswith(".py")]
    note = ""
    if python:
        configured = bool(r.match(r"^(\.?mypy\.ini|pyrightconfig\.json|ty\.toml|pyrefly\.toml)$")) or any(
            re.search(r"^\[tool\.(mypy|pyright|basedpyright|ty|pyrefly)\b", r.text(f), re.M) for f in r.match(r"(^|/)pyproject\.toml$"))
        counts = [typed_functions(r.text(f)) for f in python]
        typed, total = sum(a for a, _ in counts), sum(b for _, b in counts)
        if configured:
            lines += sum(map(r.loc, python)) * (typed / total if total else 1)
        note = f"; {typed:,} of {total:,} Python functions have type annotations" if total else ""
        note += "" if configured else ", but no Python type checker is configured" if typed else "; no Python type checker is configured"
    return lines / scope, f"{pct(lines / scope)} of source lines can be type checked{note}"


# ---- verify -------------------------------------------------------------
def verify(r: Repo) -> Iterator[Check]:
    A = "verify"
    entry = r.match(r"(^|/)\.?(justfile|makefile)$|^Taskfile\.ya?ml$|^(gradlew|mvnw)$|^\.?mise\.toml$|"
                    r"^\.devcontainer/|^(bin|scripts?)/(setup|bootstrap)[^/]*$|^package\.json$|^(Cargo\.toml|go\.mod|pom\.xml|pyproject\.toml)$")
    yield Check(A, "Standard setup or build entry point", 6, float(bool(entry)),
                f"Found {', '.join(entry[:4])}" if entry else "No task runner, build wrapper or setup script")

    docs = r.agent_files + r.match(ROOT_DOCS)
    doc_text = without_installs(r.expand("\n".join(r.text(f) for f in docs)))
    documented = bool(TEST_CMD.search(doc_text))
    exists = documented or bool(TEST_CMD.search(r.recipe_text))
    yield Check(A, "Test command is documented", 6, 1.0 if documented else .5 if exists else 0.0,
                "Test command found in the docs" if documented else
                "A test recipe exists, but the docs don't mention it" if exists else "No test command found in docs")

    inline = {f: n for f in r.source if (n := r.inline_tests(f))}
    src, tst = sum(map(r.loc, r.source)) - sum(inline.values()), sum(map(r.loc, r.tests)) + sum(inline.values())
    ratio = tst / src if src else 0
    counted = f"{len(r.tests)} test files" + (f" and {len(inline)} files with inline tests" if inline else "")
    yield Check(A, "Automated tests", 10, None if not src else min(1.0, ratio / .4),
                f"{counted}; {tst:,} test lines for {src:,} source lines ({pct(ratio)})")

    checked, evidence = static_types(r)
    yield Check(A, "Static types", 4, checked, evidence)

    cfg = r.match(r"(^|/)(\.?eslint(rc|\.config)[^/]*|biome\.jsonc?|\.prettierrc[^/]*|\.?ruff\.toml|\.flake8|"
                  r"\.swiftlint\.yml|\.swift-?format|detekt[^/]*\.yml|\.golangci\.ya?ml|\.?rustfmt\.toml|"
                  r"\.rubocop\.yml|checkstyle[^/]*\.xml|\.pre-commit-config\.yaml)$")
    builds = "\n".join(r.text(f) for f in r.match(BUILD_FILES))
    lint = bool(cfg) or bool(LINT_CMD.search(builds.replace("tsc", "")))
    yield Check(A, "Linter or formatter configured", 4, float(lint),
                f"Found {', '.join(cfg[:3])}" if cfg else "A linter is named in the build file" if lint else "No linter configuration found")


# ---- quality ------------------------------------------------------------
def nested_share(text: str, limit: int = 7) -> tuple[int, int]:
    lines = [(len(x := line.expandtabs(4)) - len(x.lstrip()), line) for line in text.splitlines() if line.strip()]
    steps = [b - a for (a, _), (b, _) in pairwise(lines) if b - a in (2, 4)]
    if not steps:
        return 0, len(lines)
    unit = max(set(steps), key=steps.count)
    return sum(1 for i, _ in lines if i // unit >= limit), len(lines)


def duplication(r: Repo, files: list[str], window: int = 8) -> tuple[float, list[tuple[str, str]]]:
    """Share of substantial lines that sit in a repeated `window`-line block."""
    seen: dict[bytes, tuple[str, int]] = {}
    dup: dict[str, set[int]] = defaultdict(set)
    where: dict[tuple[str, str], int] = defaultdict(int)
    total = 0
    for f in files:
        lines = [x for x in (re.sub(r"\s+", " ", y).strip() for y in r.text(f).splitlines())
                 if len(x) > 3 and not re.match(r"(import|using|package|from)\b|//|/?\*|#", x)]
        total += len(lines)
        for i in range(len(lines) - window + 1):
            h = hashlib.blake2b("\n".join(lines[i:i + window]).encode(), digest_size=12).digest()
            if h in seen:
                g, j = seen[h]
                if g == f and i - j < window:
                    continue
                dup[f].update(range(i, i + window))
                dup[g].update(range(j, j + window))
                where[(f, g) if f <= g else (g, f)] += 1
            else:
                seen[h] = (f, i)
    n = sum(len(x) for x in dup.values())
    return (n / total if total else 0), sorted(where, key=where.__getitem__, reverse=True)


def quality(r: Repo) -> Iterator[Check]:
    A, src = "quality", r.source
    if not src:
        yield Check(A, "Source code", 25, None, "No recognized source files")
        return
    size = {f: r.loc(f) for f in src}
    total = sum(size.values()) or 1
    big = sorted((f for f in src if size[f] > 500), key=size.__getitem__, reverse=True)
    share = sum(size[f] for f in big) / total
    yield Check(A, "File size", 8, grade(share, .05, .5),
                f"{len(big)} files over 500 lines hold {pct(share)} of the source",
                details=[f"{f} ({size[f]:,} lines)" for f in big[:5]])

    n = d = 0
    for f in src:
        a, b = nested_share(r.text(f))
        n, d = n + a, d + b
    yield Check(A, "Nesting depth", 5, grade(n / (d or 1), .02, .15), f"{pct(n / (d or 1))} of lines are nested 7+ levels deep")

    share, pairs = duplication(r, src)
    yield Check(A, "Duplication", 6, grade(share, .03, .2), f"{pct(share)} of lines sit in repeated 8-line blocks",
                details=[a if a == b else f"{a} ↔ {b}" for a, b in pairs[:5]])

    if len(r.messages) < 30:
        yield Check(A, "Hotspots", 6, None, f"Only {len(r.messages)} commits available, too few to judge")
        return
    churn = {f: r.churn[f] for f in src if r.churn[f] and f not in r.unread}
    top = sorted(churn, key=churn.__getitem__, reverse=True)[:20]
    hot = [f for f in top if size[f] > 500]
    yield Check(A, "Hotspots", 6, 1 - len(hot) / len(top) if top else None,
                f"{len(hot)} of the {len(top)} most-changed files are over 500 lines" if top else "No change history for the source files",
                details=[f"{f} ({churn[f]} changes, {size[f]:,} lines)" for f in hot[:5]])


# ---- guardrails ---------------------------------------------------------
def guardrails(r: Repo) -> Iterator[Check]:
    A, ci = "guardrails", r.ci_files
    b = "" if ci else "ci"
    full = ci_commands(r)
    yield Check(A, "CI pipeline", 5, float(bool(ci)), f"Found {', '.join(ci[:3])}" if ci else "No CI configuration in the repo", root=b)
    ok = bool(TEST_CMD.search(full))
    yield Check(A, "CI runs tests", 6, float(ok), "CI invokes a test command" if ok else "No test command found in CI", root=b)
    ok = bool(LINT_CMD.search(full))
    yield Check(A, "CI runs lint or type checks", 3, float(ok), "CI invokes a linter or type checker" if ok else "No lint or type check found in CI", root=b)
    ok = pull_request_trigger(r)
    yield Check(A, "Checks run on pull requests", 2, float(ok), "CI has a pull or merge request trigger" if ok else "No pull or merge request trigger found",
                root=b)
    own = r.match(r"^(\.github/|\.gitlab/|docs/)?CODEOWNERS$")
    yield Check(A, "Code owners", 2, float(bool(own)), f"Found {own[0]}" if own else "No CODEOWNERS file")
    tpl = r.match(r"pull_request_template(\.md$|/)|^\.gitlab/merge_request_templates/")
    yield Check(A, "PR or MR template", 2, float(bool(tpl)), f"Found {tpl[0]}" if tpl else "No pull or merge request template")


# ---- context ------------------------------------------------------------
def split_fences(text: str) -> tuple[str, str]:
    """(lines inside ``` fences, lines outside them). A line scan, because a regex is quadratic on hostile text."""
    parts: tuple[list[str], list[str]] = ([], [])
    inside = False
    for line in text.splitlines():
        if line.lstrip().startswith("```") and line.count("```") == 1:
            inside = not inside
        else:
            parts[0 if inside else 1].append(line)
    return "\n".join(parts[0]), "\n".join(parts[1])


def documented_tasks(text: str) -> set[str]:
    """Task-runner commands written as code: a code span, a fenced line or a `$ ` line. Prose like "make sure" isn't one.

    `yarn run` and `bun run` are left out because they also run installed binaries.
    """
    task = r"(just|make|npm run|pnpm run) ([a-z][\w:-]*)(?=[\s`]|$)"
    fenced, outside = split_fences(text)
    found = re.findall(rf"`{task}", outside) + re.findall(rf"^[ \t]*\$ {task}", outside, re.M) + re.findall(rf"^[ \t]*(?:\$ )?{task}", fenced, re.M)
    return {f"{tool} {name}" for tool, name in found if (tool, name) != ("make", "sure") and "::" not in name}


# "`docs/x.md` in that repo" is about a different repo.
ELSEWHERE = r"\s{1,9}(?:in|from|of)\s{1,9}(?!this\b)(?:that|the|another|their|its)\s{1,9}(?:[\w-]{1,40}\s{1,9})?repo"


def stale_references(r: Repo) -> tuple[set[str], set[str]]:
    """Paths and task commands named in agent files that no longer exist."""
    total, stale = set(), set()
    dirs = {str(p) for f in r.files for p in PurePosixPath(f).parents}
    tops = {f.split("/")[0] for f in r.files} | {".", ".."}
    paths = {}
    for f in r.agent_files:
        text = r.text(f)
        prose = split_fences(text)[1]
        refs = [(x, True) for x in re.findall(r"\]\(([^)#\s]+)", prose)] + [(x, False) for x in re.findall(rf"`([^`\s]+)`(?!{ELSEWHERE})", prose)]
        for ref, linkish in refs:
            ref = re.sub(r":\d+(-\d+)?$", "", ref)
            pathish = "/" in ref and (re.search(r"\.[A-Za-z]\w{0,7}$", ref) or ref.endswith("/"))
            if not (linkish or pathish) or re.search(r"[*<>{}$|=,;()\[\]…]|\.\.\.|^\w+:|^[~/@]|^mailto", ref):
                continue
            # A bare mention under an unknown top folder may mean another repo, so it isn't evidence.
            if not linkish and ref.removeprefix("./").split("/")[0] not in tops:
                continue
            paths[ref] = PurePosixPath(f).parent
        for command in documented_tasks(text):
            tool = command.rsplit(" ", 1)[0]
            if tool not in r.opaque_tools and any(k.startswith(tool + " ") for k in r.recipes):
                total.add(command)
                if command not in r.recipes:
                    stale.add(command)
    suffixes: set[str] = set()
    for x in (*r.files, *dirs):
        parts = x.split("/")
        suffixes.update("/".join(parts[i:]) for i in range(1, len(parts)))
    missing = {}
    for ref, base in paths.items():
        total.add(ref)
        clean = ref.removeprefix("./").rstrip("/")
        options = {clean}
        parts = []
        for p in (base / clean).parts:
            parts = parts[:-1] if p == ".." else parts + [p]
        options.add("/".join(parts))
        if not any(o in r.fileset or o in dirs or any(o == s or o.startswith(s + "/") for s in r.submodules)
                   or o in suffixes for o in options):
            missing[clean + "/" * ref.endswith("/")] = ref
    # Build outputs and local-only files are legitimately absent.
    skip = r.ignored([m for m in missing if not m.startswith("..")])
    stale |= {ref for m, ref in missing.items() if m not in skip}
    return total, stale


def context(r: Repo) -> Iterator[Check]:
    A, files = "context", r.agent_files
    yield Check(A, "Agent instructions", 3, float(bool(files)),
                f"Found {', '.join(files[:4])}" if files else "No AGENTS.md, CLAUDE.md or equivalent",
                root="" if files else "agents")
    text = "\n".join(r.text(f) for f in files)
    if files:
        words = {f: len(r.text(f).split()) for f in files}  # lines mislead: some files use very long ones
        longest = max(files, key=words.__getitem__)
        n = words[longest]
        yield Check(A, "Instructions are lean", 2, grade(n, 1000, 4000), f"Longest is {longest} at {n:,} words")
        cmds = re.findall(r"(?:^|`|\$ )((?:\./)?(?:just|make|npm|pnpm|yarn|bun|gradlew|gradle|mvnw?|cargo|go|pytest|python3?|uv|swift|"
                          r"xcodebuild|docker|dotnet|bundle|[\w./-]+\.sh)(?![\w.-]) ?[^`\n]*)", text, re.M)
        yield Check(A, "Instructions name exact commands", 3, min(1.0, len(set(cmds)) / 3), f"{len(set(cmds))} runnable commands found")
        total, stale = stale_references(r)
        yield Check(A, "Instructions are accurate", 3, 1 - min(1.0, 3 * len(stale) / len(total)) if total else None,
                    f"{len(stale)} of {len(total)} referenced paths and commands not found" if total else "No paths or commands to check",
                    details=sorted(stale)[:8])
    else:
        for name, w in (("Instructions are lean", 2), ("Instructions name exact commands", 3), ("Instructions are accurate", 3)):
            yield Check(A, name, w, 0.0, "No agent instructions to check", root="agents")
    adr = r.match(r"(^|/)(adrs?|decisions|architecture-decisions)/[^/]+\.(md|adoc|rst)$")
    arch = r.match(r"(^|/)(ARCHITECTURE|DESIGN)\.(md|adoc|rst)$|(^|/)docs/.*architecture[^/]*\.(md|adoc)$")
    yield Check(A, "Recorded decisions", 2, 1.0 if len(adr) > 1 else .5 if adr or arch else 0.0,
                f"{len(adr)} ADR files" if adr else f"Architecture doc only: {arch[0]}" if arch else "No ADRs or architecture docs")
    skills = r.match(r"(^|/)SKILL\.md$|^\.(claude|cursor|github)/(commands|prompts|agents)/")
    yield Check(A, "Reusable skills or commands", 1, float(bool(skills)), f"{len(skills)} found" if skills else "None committed")
    readme = r.match(r"^README(\.\w+)?$")
    full = bool(readme) and r.loc(readme[0]) >= 10
    yield Check(A, "README", 1, float(full), f"Found {readme[0]}{'' if full else ', under 10 lines'}" if readme else "No README")


# ---- governance ---------------------------------------------------------
AI = r"(AI[- ](generated|assisted|written|authored)|\bAI (tools?|agents?|assistants?|contributions?|usage|use)\b|coding agents?|\bLLMs?\b|generative AI)"

REVIEW_RULE = re.compile(
    r"(?P<ban>\b(never|don't|do not|must not) (merge|push|commit|deploy)\b[^.\n]{0,60}"
    r"\b(without|unless|until)\b[^.\n]{0,40}\b(review|approv|ask|permission))|"
    r"\b(human|maintainer|person|engineer|teammate)s?\b[^.\n]{0,40}\b(must|should|has to|needs? to|will)?\s*\b(reviews?|approves?|approval)\b|"
    r"\b(review(ed)?|approv(ed|al)) (by|from) (a |an |another |the )?(human|maintainer|person|engineer|teammate|owner)", re.I)
NOT = r"(\b(not|never|no|cannot)\b|n['’]t\b)"


def review_rule(text: str) -> re.Match[str] | None:
    """The first sentence that requires a person's review, skipping ones that waive it."""
    for m in REVIEW_RULE.finditer(text):
        before = re.split(r"[.\n]", text[max(0, m.start() - 120):m.start()])[-1]
        after = text[m.end():m.end() + 40]
        if m["ban"]:
            return m
        if re.search(NOT, m[0], re.I) or re.search(r"\bno\s+(\w+\s+)?$", before, re.I):
            continue
        if re.match(rf"\s*(is|are|was)?\s*{NOT}[^.\n]*\b(required|needed|necessary)|\s+(is|are) optional", after, re.I):
            continue
        if re.search(r"\bwithout\s+(\w+\s+)?$", before, re.I) and not re.search(NOT, before, re.I):
            continue
        return m
    return None


def governance(r: Repo) -> Iterator[Check]:
    A = "governance"
    named = [f for f in r.match(POLICY_FILES) if "GOVERNANCE" not in PurePosixPath(f).name.upper()]
    mentions = [f for f in r.match(f"{POLICY_FILES}|{CONTRIBUTOR_FILES}") if f not in named and re.search(AI, r.text(f))]
    found = named + mentions
    yield Check(A, "AI-use policy", 4, 1.0 if found else 0.0,
                f"Found {named[0]}" if named else f"AI use is mentioned in {mentions[0]}" if mentions else "No AI policy in contributor docs")
    text = "\n".join(r.text(f) for f in dict.fromkeys(r.agent_files + found + r.match(r"(^|/)CONTRIBUTING\.\w+$")))
    rule = review_rule(text)
    yield Check(A, "Human review rule", 2, float(bool(rule)), f"“{rule[0].strip()[:110]}”" if rule else "No rule on who reviews or approves agent changes")
    tools = "claude|copilot|cursor|codex|gemini|devin|amp|aider|openai|anthropic"
    trailer = re.compile(rf"^Claude-Session:|^(Co-authored-by|Assisted-by|Generated-by):.*\b({tools})\b|"
                         r"Generated with \[?(Claude|Codex|Cursor)", re.I | re.M)
    tagged = [m for m in r.messages if trailer.search(m)]
    yield Check(A, "AI attribution in history", 2, float(bool(tagged)) if r.messages else None,
                f"{len(tagged)} of the last {len(r.messages)} commits carry an AI attribution" if r.messages
                else "The git history couldn't be read" if r.history_failed else "No commits to check")
    perms = r.match(r"^\.claude/settings\.json$|^\.codex/config\.toml$|"
                    r"^\.cursor/(permissions|cli)\.json$|^opencode\.jsonc?$|^\.gemini/settings\.json$")
    yield Check(A, "Shared agent settings", 2, float(bool(perms)), f"Found {perms[0]}" if perms else "No committed agent permissions or settings")


NOT_VISIBLE = [
    "Is the default branch protected, with required checks and review?",
    "How long does the test suite take?",
    "How often do tests fail for no reason?",
    "Does setup work from a clean checkout?",
    "What does the team spend on AI tools, and can it be tied to shipped changes?",
]


ANSWERED_BY = {"Review is required to merge": NOT_VISIBLE[0], "Test suite is fast": NOT_VISIBLE[1]}


def still_unknown(checks: list[Check]) -> list[str]:
    """The questions for the team, minus any this scan answered."""
    known = {ANSWERED_BY.get(c.name) for c in checks if c.ratio is not None}
    return [q for q in NOT_VISIBLE if q not in known]


def inputs(r: Repo, name: str) -> tuple[Iterable[str], Iterable[str]]:
    """(files that could turn a miss into a hit, files that could turn a hit into a miss) for one check."""
    def called(text: str) -> set[str]:
        """Scripts and task files that `text` relies on."""
        tools = {tool.split()[0] for tool, _ in TASK.findall(text)}
        tasks = [f for f in r.match(RECIPE_FILES) if recipe_tool(f) in tools]
        scripts = {t.rstrip("./-").removeprefix("./") for t in re.findall(r"[\w./-]+", text)} & r.fileset
        return {*tasks, *(r.match(r"(^|/)package\.json$") if tools - {"make", "just"} else []), *scripts}

    if name == "Test command is documented":
        docs = r.agent_files + r.match(ROOT_DOCS)
        return {*docs, *called(r.expand("\n".join(map(r.text, docs)))), *r.match(RECIPE_FILES), *r.match(r"^package\.json$")}, ()
    if name in ("CI runs tests", "CI runs lint or type checks"):
        return {*r.ci_files, *called(ci_commands(r))}, ()
    if name == "Instructions are accurate":
        return called("\n".join(map(r.text, r.agent_files))) - set(r.source), r.agent_files
    return {
        "Checks run on pull requests": r.ci_files,
        "Linter or formatter configured": r.match(BUILD_FILES),
        "Static types": r.match(r"(^|/)pyproject\.toml$"),
        "Automated tests": r.tests + [f for f in r.source if f.endswith(".rs")],
        "Instructions name exact commands": r.agent_files,
        "README": r.match(r"^README(\.\w+)?$")[:1],
        "AI-use policy": r.match(f"{POLICY_FILES}|{CONTRIBUTOR_FILES}"),
        "Human review rule": r.agent_files + r.match(rf"{POLICY_FILES}|{CONTRIBUTOR_FILES}"),
    }.get(name, ()), r.agent_files if name == "Instructions are lean" else ()


def skipped_share(r: Repo) -> float:
    """How much of the source, by size, couldn't be read. Counting files would let one huge file hide among small ones."""
    def size(f: str) -> int:
        try:
            return (r.root / f).lstat().st_size
        except OSError:
            return 0
    total = sum(map(size, r.source))
    return sum(size(f) for f in r.source if f in r.unread) / total if total else 0


def respect_permissions(r: Repo, c: Check) -> Check:
    """Leave a check unscored when what it needed was withheld or unreadable, instead of scoring a guess."""
    required, helpful = NEEDS.get(c.name, ([], []))
    if c.root or c.ratio is None and not any(map(r.denied, required)):
        return c
    missed = c.ratio is not None and c.ratio < 1
    if held := [s for s in required if r.denied(s)] or [s for s in helpful if missed and r.denied(s)]:
        return unscored(c, f"Not scanned: you didn't allow {' or '.join(SCOPES[s].title.lower() for s in held)}")
    if not r.unread:
        return c
    could_help, could_hurt = inputs(r, c.name)
    missing = r.unread & {*(could_help if missed else ()), *could_hurt}
    skipped = r.unread & set(r.source) if "source" in required else set()
    if skipped and skipped_share(r) > .1:
        missing |= skipped
    if missing:
        return unscored(c, f"Not judged: couldn't read {', '.join(sorted(missing)[:3])}{' and others' if len(missing) > 3 else ''}")
    if skipped:
        c.evidence += f" ({len(skipped)} unreadable {'file' if len(skipped) == 1 else 'files'} skipped)"
    return c


def unscored(c: Check, why: str) -> Check:
    c.ratio, c.details, c.evidence = None, [], why
    return c


def has_no_tests(r: Repo) -> bool:
    """Whether it's certain there are none. Rust tests can sit inside source, so an unread source file leaves doubt."""
    return bool(r.source) and not r.tests and not r.denied("source") and not any(map(r.inline_tests, r.source)) and \
        not any(f.endswith(".rs") for f in r.unread)


def scan(r: Repo, progress: Callable[[str], object] = lambda title: None, extras: Iterable[Step] = ()) -> dict[str, Any]:
    """Run every check. `progress` is told each area's title as it starts.

    `extras` are (title, function returning checks) pairs for steps the user approved separately. They run last.
    Checks count toward the same areas, so the overall score covers everything that was checked. Risks don't count.
    """
    checks: list[Check] = []
    risks: list[Risk] = []
    for key, group in zip(AREAS, (verify, quality, guardrails, context, governance), strict=True):
        progress(AREAS[key][0])
        checks += [respect_permissions(r, c) for c in list(group(r))]
    if risk := knowledge_risk(r):
        risks.append(risk)
    for title, run in extras:
        progress(title)
        for x in run():
            if isinstance(x, Risk):
                risks.append(x)
            else:
                checks.append(x)
    areas, earned, possible = {}, 0.0, 0.0
    for key, (title, weight) in AREAS.items():
        live = [c for c in checks if c.area == key and c.ratio is not None]
        w = sum(c.weight for c in live)
        score = sum(c.weight * (c.ratio or 0) for c in live) / w if w else None
        areas[key] = {"title": title, "weight": weight, "score": None if score is None else round(score * 100)}
        if score is not None:
            earned, possible = earned + weight * score, possible + weight
    score = round(100 * earned / possible) if possible else 0
    cap = None
    if score > 49 and has_no_tests(r):
        score, cap = 49, "Capped at 49: with no automated tests, an agent can't tell whether its change worked."

    level = ("Ready for agents, with normal review" if score >= 80 else "Workable with close supervision" if score >= 60
             else "Fix the foundations first" if score >= 40 else "Not ready")
    return {"repo": r.root.name.encode("utf-8", "replace").decode(), "score": score, "level": level, "cap": cap, "areas": areas,
            "checks": checks, "risks": risks, "suggestions": suggest(checks, AREAS, bool(cap)), "not_visible": still_unknown(checks),
            "not_allowed": [SCOPES[s].title for s in SCOPES if r.denied(s)],
            "read": {"files": len(r.reads), "commits": r.commits_read, "skipped": len(r.unread)}, "github": None, "ran": None, "tools": []}
