"""How AI work is recorded: a written rule, and whether recent commits follow it."""
import pytest

from dragonscan.checks import scan
from dragonscan.governance import attribution_rule
from dragonscan.repo import Repo

RULE, RECENT = "AI attribution rule", "AI attribution in recent commits"


def check(root, name):
    return next(c for c in scan(Repo(root))["checks"] if c.name == name)


@pytest.mark.parametrize("text,ratio", [
    ("End commits with `Generated with Claude Code`.", 1), ("Add an Assisted-by trailer when you use AI.", 1), ("Disclose any AI use in the pull request.", 1),
    ("What AI was used?", 1), ("Say which AI tools you used, if any.", 1), ("- Commits written with an LLM need\n  attribution in the message.", 1),
    ("Do not add Co-Authored-By lines to commits.", .5), ("Never add AI attribution.", .5),
    ("Don't add Co-Authored-By lines. End commits with Generated with Claude Code instead.", 1),
    ("Give credit to authors with proper attribution.", 0), ("Use AI wisely.", 0), ("Claude reads this file.", 0),
    ("The disclosure triangle opens the cursor menu.", 0), ("Move the cursor to see attribution.", 0),
    ("The AI panel " + "shows notes, tasks and events " * 3 + "with an attribution line for photos.", 0), ("Attribute quotes to their AI source.", 1),
    ("Report security issues privately. We follow responsible disclosure.", 0), ("", 0)])
def test_rule(text, ratio):
    assert attribution_rule(text)[0] == ratio


@pytest.mark.parametrize("name", ["AGENTS.md", "CONTRIBUTING.md", "AI_POLICY.md", ".github/pull_request_template.md"])
def test_rule_is_found_where_people_write_it(make, name):
    c = check(make({name: "# Title\n\nWhat AI was used, if any?\n"}), RULE)
    assert c.ratio == 1 and "What AI was used" in c.evidence


@pytest.mark.parametrize("marked,after,ratio", [(1, 0, 1), (1, 100, 0), (5, 95, 1), (2, 98, .4), (0, 3, 0)])
def test_only_recent_commits_count(make, git, marked, after, ratio):
    root = make({"a.py": "x"}, "start")
    for _ in range(marked):
        git(root, "commit", "-q", "--allow-empty", "-m", "a\n\nGenerated with Claude Code")
    for _ in range(after):
        git(root, "commit", "-q", "--allow-empty", "-m", "b")
    c = check(root, RECENT)
    assert c.ratio == pytest.approx(ratio) and "Unmarked ones may be too" in c.evidence


def test_no_instructions_is_not_judged_for_length_or_accuracy(make):
    """Research found that simply having an instructions file doesn't help, so not having one costs less than a wrong one."""
    s = scan(Repo(make({"a.py": "x"})))
    got = {c.name: c.ratio for c in s["checks"]}
    assert got["Instructions are lean"] is got["Instructions are accurate"] is None
    assert got["Agent instructions"] == got["Instructions name exact commands"] == 0
