"""The agent context area: instructions, whether they're still accurate, and recorded decisions."""
import re
from collections.abc import Iterator
from itertools import pairwise
from pathlib import PurePosixPath

from .repo import DECISION_LOGS, SCOPES, Repo
from .rubric import Check, grade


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


def count_decisions(name: str, text: str) -> int:
    """Entries in a decision log, which are its second-level headings outside code blocks.

    A file with the usual sections of a single record, such as Context and Consequences, is one decision.
    """
    lines, code = [], ""
    for line in text.splitlines():
        fence = re.match(r"\s*(```|~~~|-{4,}$)" if name.lower().endswith(".adoc") else r"\s*(```|~~~)", line)
        if fence and (not code or code == fence[1]):
            code = "" if code else fence[1]
        elif not code:
            lines.append(line)
    if name.lower().endswith(".rst"):
        found = [(under[0], title) for title, under in pairwise(lines) if title.strip() and re.fullmatch(r"([=\-~^\"'#*+])\1*", under.rstrip())]
        levels = list(dict.fromkeys(mark for mark, _ in found))
        headings = [title for mark, title in found if len(levels) > 1 and mark == levels[1]]
    else:
        headings = [m[1] for x in lines if (m := re.match(r"==[ \t]+(\S.*)" if name.lower().endswith(".adoc") else r" {0,3}##[ \t]+(\S.*)", x))]
    names = [x.strip().lower() for x in headings]
    if {"context", "consequences"} <= set(names):
        return 1
    return sum(x not in ("contents", "table of contents", "index", "template", "format", "about", "how to use this") for x in names)


def recorded_decisions(r: Repo) -> tuple[float | None, str]:
    """Credit for two or more decisions, whether they're separate files or entries in one log."""
    logs = {f: count_decisions(f, r.text(f)) for f in r.match(DECISION_LOGS)}
    files = [f for f in r.match(r"(^|/)(adrs?|decisions|architecture-decisions)/[^/]+\.(md|adoc|rst)$")
             if f not in logs and not re.search(r"(^|/)(readme|index|[^/]*template[^/]*)\.\w+$", f, re.I)]
    total = len(files) + sum(logs.values())
    if total < 2 and logs and "docs" not in r.allowed:
        return None, f"Not scanned: you didn't allow {SCOPES['docs'].title.lower()}"
    if total:
        parts = [f"{len(files)} ADR {'file' if len(files) == 1 else 'files'}"] if files else []
        return min(1.0, total / 2), ", ".join(parts + [f"{n} {'decision' if n == 1 else 'decisions'} in {f}" for f, n in logs.items() if n])
    arch = r.match(r"(^|/)(ARCHITECTURE|DESIGN)\.(md|adoc|rst)$|(^|/)docs/.*architecture[^/]*\.(md|adoc)$")
    if arch:
        return .5, f"Architecture doc only: {arch[0]}"
    return 0.0, f"No decisions found in {next(iter(logs))}" if logs else "No decision records or architecture docs"


def context(r: Repo) -> Iterator[Check]:
    A, files = "context", r.agent_files
    yield Check(A, "Agent instructions", 2, float(bool(files)),
                f"Found {', '.join(files[:4])}" if files else "No AGENTS.md, CLAUDE.md or equivalent",
                root="" if files else "agents")
    text = "\n".join(r.text(f) for f in files)
    if files:
        words = {f: len(r.text(f).split()) for f in files}  # lines mislead: some files use very long ones
        longest = max(files, key=words.__getitem__)
        n = words[longest]
        yield Check(A, "Instructions are lean", 2, grade(n, 1000, 4000), f"Longest is {longest} at {n:,} words")
        cmds = re.findall(r"(?:^|`|\$ )((?:\./)?(?:just|make|npm|pnpm|yarn|bun|gradlew|gradle|mvnw?|cargo|go|pytest|python3?|uv|swift|"
                          r"xcodebuild|docker|dotnet|bundle|"
                          r"mise|task(?= [a-z][\w:-]*(?:`|$))|"
                          r"blood(?= (?:test|check|lint|build|run|pkg|load|map|show|new)\b)|[\w./-]+\.sh)(?![\w.-]) ?[^`\n]*)", text, re.M)
        yield Check(A, "Instructions name exact commands", 3, min(1.0, len(set(cmds)) / 3), f"{len(set(cmds))} runnable commands found")
        total, stale = stale_references(r)
        yield Check(A, "Instructions are accurate", 5, 1 - min(1.0, 3 * len(stale) / len(total)) if total else None,
                    f"{len(stale)} of {len(total)} referenced paths and commands not found" if total else "No paths or commands to check",
                    details=sorted(stale)[:8])
    else:
        # Only missing commands count against a repo with no instructions. There's nothing there to be long or wrong.
        yield Check(A, "Instructions name exact commands", 3, 0.0, "No agent instructions to check", root="agents")
        for name, w in (("Instructions are lean", 2), ("Instructions are accurate", 5)):
            yield Check(A, name, w, None, "No agent instructions to check")
    ratio, evidence = recorded_decisions(r)
    yield Check(A, "Recorded decisions", 2, ratio, evidence)
    skills = r.match(r"(^|/)SKILL\.md$|^\.(claude|cursor|github)/(commands|prompts|agents)/")
    yield Check(A, "Reusable skills or commands", 1, float(bool(skills)), f"{len(skills)} found" if skills else "None committed")
    readme = r.match(r"^README(\.\w+)?$")
    full = bool(readme) and r.loc(readme[0]) >= 10
    yield Check(A, "README", 1, float(full), f"Found {readme[0]}{'' if full else ', under 10 lines'}" if readme else "No README")
