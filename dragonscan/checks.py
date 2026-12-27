"""The rubric. Weights and thresholds are provisional judgment, not a standard."""
import hashlib
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from itertools import pairwise
from pathlib import PurePosixPath
from typing import Any

from .advice import suggest
from .agent_settings import agent_settings_risk
from .context import context
from .repo import BUILD_FILES, CONTRIBUTOR_FILES, DECISION_LOGS, POLICY_FILES, RECIPE_FILES, SCOPES, TASK, TYPED, Repo, recipe_tool, uncomment
from .risks import Risk, knowledge_risk
from .rubric import AREAS, Check, grade, pct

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
    "AI attribution rule": (["docs"], []),
    "AI attribution in recent commits": (["history"], []),
}


Step = tuple[str, Callable[[], Iterable[Check | Risk]]]  # a title, and the approved work to do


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


RECENT = 100  # commits, because a practice that stopped shouldn't keep earning credit
AI_NAMES = r"(claude|copilot|cursor|codex|gemini|devin|amp|aider|openai|anthropic)"
AI_MARK = re.compile(rf"^Claude-Session:|^(Co-authored-by|Assisted-by|Generated-by):.*\b{AI_NAMES}\b|"
                     r"Generated with \[?(Claude|Codex|Cursor|Gemini)", re.I | re.M)
MARKS = r"\b(co-authored-by|assisted-by|generated-by|generated with)\b"
# Product names count only as names, because "cursor" and "amp" are ordinary words.
AI_WORD = r"\b(?:AI|LLMs?|[Cc]oding agents?|Claude|Copilot|Codex|Cursor|Gemini|Devin|Aider)\b"
# "Attribution" or "disclose" has to be close to the AI it's about. An app can have both words in one long sentence.
AI_CREDIT = re.compile(rf"{AI_WORD}[^.]{{0,40}}\b(?:[Aa]ttribut|[Dd]isclos)\w*|\b(?:[Aa]ttribut|[Dd]isclos)\w*[^.]{{0,40}}{AI_WORD}")
AI_USED = r"\b(what|which|whether|if|any)\b[^.\n]{0,25}\b(AI|LLMs?)\b[^.\n]{0,30}\b(use[ds]?|using|tools?|assist\w*|help\w*|wrote|written|generated)\b"


def paragraphs(text: str) -> list[str]:
    """Wrapped lines joined back together, with each list item on its own. A line scan, so hostile text can't slow it down."""
    out: list[list[str]] = []
    fresh = True
    for line in text.splitlines():
        words = line.strip()
        if words and not fresh and not re.match(r"[-*#>|]|\d{1,3}\.", words):
            out[-1].append(words)
        elif words:
            out.append([words])
        fresh = not words
    return [" ".join(x) for x in out]


def attribution_rule(text: str) -> tuple[float, str]:
    """Whether the project says how AI work gets recorded, on commits or in pull requests. A rule that only bans it gets half."""
    banned = ""
    for line in paragraphs(text):
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            found = re.search(AI_USED, sentence, re.I) or re.search(MARKS, sentence, re.I) or AI_CREDIT.search(sentence)
            if not found:
                continue
            start = max(0, found.start() - 40)
            quote = f"“{sentence[start:start + 110].strip(' -*#>|')}”"
            if not re.search(r"\b(don't|do not|never|no|must not|without|avoid|omit|remove)\b|don’t", sentence, re.I):
                return 1.0, quote
            banned = banned or quote
    return (.5, f"The only rule is against it: {banned}") if banned else (0.0, "No rule on how AI work is recorded")


def governance(r: Repo) -> Iterator[Check]:
    A = "governance"
    named = [f for f in r.match(POLICY_FILES) if "GOVERNANCE" not in PurePosixPath(f).name.upper()]
    mentions = [f for f in r.match(f"{POLICY_FILES}|{CONTRIBUTOR_FILES}") if f not in named and re.search(AI, r.text(f))]
    found = named + mentions
    yield Check(A, "AI-use policy", 4, 1.0 if found else 0.0,
                f"Found {named[0]}" if named else f"AI use is mentioned in {mentions[0]}" if mentions else "No AI policy in contributor docs")
    text = "\n".join(r.text(f) for f in dict.fromkeys(r.agent_files + found + r.match(f"{POLICY_FILES}|{CONTRIBUTOR_FILES}")))
    rule = review_rule(text)
    yield Check(A, "Human review rule", 2, float(bool(rule)), f"“{rule[0].strip()[:110]}”" if rule else "No rule on who reviews or approves agent changes")
    ratio, evidence = attribution_rule(text)
    yield Check(A, "AI attribution rule", 1, ratio, evidence)
    recent = r.messages[:RECENT]
    tagged = sum(bool(AI_MARK.search(m)) for m in recent)
    yield Check(A, "AI attribution in recent commits", 1, min(1.0, tagged / len(recent) / .05) if recent else None,
                f"{tagged} of the last {len(recent)} commits are marked as written with AI. Unmarked ones may be too" if recent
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
        "Recorded decisions": r.match(DECISION_LOGS),
        "AI attribution rule": r.agent_files + r.match(rf"{POLICY_FILES}|{CONTRIBUTOR_FILES}"),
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
    risks += [x for x in (knowledge_risk(r), agent_settings_risk(r)) if x]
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
