"""One-line suggestions, and which few to show for a repo."""
from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .rubric import Check

ADVICE = {
    "Standard setup or build entry point": "Add one command that sets up and builds the project from a clean checkout, so nobody has to guess.",
    "Test command is documented": "Write the exact test command in AGENTS.md or CLAUDE.md, including how to run a single test.",
    "Automated tests": "Add tests around the code that changes most, so an agent can tell when it broke something.",
    "Static types": "Turn on type checking, so an agent hears about mistakes as soon as it makes them.",
    "Linter or formatter configured": "Set up a linter and formatter, so a tool enforces style instead of a prompt.",
    "Test suite passes": "Get the tests passing from a clean checkout, so an agent can trust a failure.",
    "Test suite is fast": "Speed up the tests or document a fast subset, so an agent can run them after every change.",
    "File size": "Split the largest files by what they do, starting with the ones that change most.",
    "Nesting depth": "Flatten deeply nested code with early returns and smaller functions, so it's easier to change safely.",
    "Duplication": "Combine the repeated blocks, because an agent will often fix one copy and miss the others.",
    "Hotspots": "Break up the large files that change constantly, because that's where mistakes are most likely.",
    "CI pipeline": "Add CI that runs your tests and linter on every pull request, so problems surface before they merge.",
    "CI runs tests": "Run your tests in CI on every change, so nothing depends on someone remembering to.",
    "CI runs lint or type checks": "Run your linter and type checker in CI, so reviewers can focus on what the code does.",
    "Checks run on pull requests": "Run CI on pull requests, so problems surface before the code lands.",
    "Code owners": "Add a CODEOWNERS file, so changes to sensitive code reach the right reviewer.",
    "PR or MR template": "Add a pull request template that asks why, how it was checked and what AI was used.",
    "Default branch is protected": "Protect the default branch, so nothing lands on it without a pull request.",
    "Review is required to merge": "Require at least one approving review before merging, so a person sees every change.",
    "Status checks are required to merge": "Require the test and lint checks to pass before merging.",
    "CI passes on the default branch": "Get CI passing reliably on the default branch, so a failure always means something.",
    "Agent instructions": "Add a short AGENTS.md with your commands, limits and unusual conventions.",
    "Instructions are lean": "Cut your agent instructions down to what the code can't show, because agents read all of it on every task.",
    "Instructions name exact commands": "List the exact build, test and lint commands, so an agent doesn't have to guess them.",
    "Instructions are accurate": "Fix or remove references to things that no longer exist, because agents follow them literally.",
    "Recorded decisions": "Write down key decisions and the reasons for them, so an agent doesn't undo them.",
    "Reusable skills or commands": "Save instructions for tasks your team repeats, so agents do them the same way each time.",
    "README": "Add a README that covers what the project is for, how to set it up and how it's organized.",
    "AI-use policy": "Write a one-page AI policy: which tools, on what code, with what review.",
    "Human review rule": "Say who must review changes written by agents, and what agents may not do on their own.",
    "AI attribution rule": "Decide how AI work gets recorded and write it down, so you can trace it when something goes wrong.",
    "AI attribution in recent commits": "Mark commits written with AI, so you can find related work if a tool turns out to cause problems.",
    "Shared agent settings": "Commit shared agent settings, so everyone's agents have the same permissions.",
}
SHOWN = 3


def suggest(checks: list[Check], areas: dict[str, tuple[str, int]], capped: bool = False) -> list[dict[str, str]]:
    """Up to three suggestions, for the problems that cost the most points.

    Checks that fail for one shared reason are one problem. If having no tests caps the score, tests come first.
    """
    scored = [c for c in checks if c.ratio is not None]
    totals: dict[str, float] = defaultdict(float)
    for c in scored:
        totals[c.area] += c.weight
    lost: dict[str, float] = defaultdict(float)
    first: dict[str, str] = {}
    for c in scored:
        problem = c.root or c.name
        lost[problem] += areas[c.area][1] * c.weight * (1 - (c.ratio or 0)) / totals[c.area]
        first.setdefault(problem, c.name)
    if capped:
        lost["Automated tests"] = float("inf")
    worst = [p for p in sorted(lost, key=lost.__getitem__, reverse=True) if lost[p] >= .5][:SHOWN]
    return [{"check": first[p], "suggestion": ADVICE[first[p]]} for p in worst]
