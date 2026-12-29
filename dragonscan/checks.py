"""Runs every check, leaves out what wasn't allowed or readable, and works out the score.

Each area's checks are in the module named after it.
"""
import re
from collections.abc import Callable, Iterable
from typing import Any

from .advice import suggest
from .agent_settings import agent_settings_risk
from .context import context
from .governance import governance
from .guardrails import ci_commands, guardrails, local_actions
from .quality import quality
from .repo import BUILD_FILES, CONTRIBUTOR_FILES, DECISION_LOGS, INLINE_TESTS, POLICY_FILES, RECIPE_FILES, SCOPES, TASK, Repo, recipe_tool
from .risks import Risk, knowledge_risk
from .rubric import AREAS, Check
from .taskfiles import MISE_SCRIPTS
from .verify import ROOT_DOCS, verify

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
        tasks = [f for f in r.match(RECIPE_FILES) if recipe_tool(f) in tools] + (r.match(MISE_SCRIPTS) if "mise" in tools else [])
        scripts = {t.rstrip("./-").removeprefix("./") for t in re.findall(r"[\w./-]+", text)} & r.fileset
        return {*tasks, *(r.match(r"(^|/)package\.json$") if tools - {"make", "just", "task", "mise"} else []), *scripts}

    if name == "Test command is documented":
        docs = r.agent_files + r.match(ROOT_DOCS)
        return {*docs, *called(r.expand("\n".join(map(r.text, docs)))), *r.match(RECIPE_FILES), *r.match(r"^package\.json$")}, ()
    if name in ("CI runs tests", "CI runs lint or type checks"):
        return {*r.ci_files, *local_actions(r), *called(ci_commands(r))}, ()
    if name == "Instructions are accurate":
        return called("\n".join(map(r.text, r.agent_files))) - set(r.source), r.agent_files
    return {
        "Checks run on pull requests": r.ci_files,
        "Linter or formatter configured": r.match(BUILD_FILES),
        "Static types": r.match(r"(^|/)pyproject\.toml$"),
        "Automated tests": r.tests + [f for f in r.source if f.endswith(tuple(INLINE_TESTS))],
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
    """Whether it's certain there are none. Rust and Blood tests can sit inside source, so an unread source file leaves doubt."""
    return bool(r.source) and not r.tests and not r.denied("source") and not any(map(r.inline_tests, r.source)) and \
        not any(f.endswith(tuple(INLINE_TESTS)) for f in r.unread)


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
