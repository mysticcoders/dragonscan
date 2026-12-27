"""Recorded decisions, whether they're separate files or one log. See issue 9."""
import pytest

from dragonscan.checks import scan
from dragonscan.context import count_decisions
from dragonscan.repo import Repo

LOG = "# Decisions\n\n## Store dates in UTC (March 2026)\nLocal times broke reports.\n\n## Postgres instead of SQLite\nTwo workers write at once.\n"
RECORD = "# Use UTC\n\n## Status\nAccepted\n\n## Context\nx\n\n## Decision\ny\n\n## Consequences\nz\n"


def decisions(root, **kwargs):
    return next(c for c in scan(Repo(root, **kwargs))["checks"] if c.name == "Recorded decisions")


@pytest.mark.parametrize("name", ["docs/decisions.md", "DECISIONS.md", "decision-log.md", "docs/decision-records.md", "docs/dev/adr.md", "Decision_Log.md"])
def test_a_log_with_several_decisions_gets_full_credit(make, name):
    c = decisions(make({name: LOG}))
    assert c.ratio == 1 and c.evidence == f"2 decisions in {name}"


@pytest.mark.parametrize("name,text,expected", [
    ("a.md", LOG, 2), ("a.md", "# Decisions\n\n## Only one\nBecause.\n", 1), ("a.md", "", 0), ("a.md", "# Decisions\n", 0),
    ("a.md", "# D\n\n```md\n## Not one\n## Nor this\n```\n", 0), ("a.md", "# D\n\n~~~\n## Not one\n~~~\n", 0), ("a.md", "# D\n\n    ## Indented code\n", 0),
    ("a.md", "# D\n\n## Contents\n\n## Template\n\n## Real one\nx\n", 1), ("a.md", "# D\n### Too deep\n##NoSpace\n", 0), ("a.md", RECORD, 1),
    ("a.adoc", "= D\n\n== One\nx\n\n== Two\ny\n\n----\n== Code\n----\n", 2), ("a.rst", "D\n=\n\nOne\n---\nx\n\nTwo\n---\ny\n", 2), ("a.rst", "D\n=\n", 0)])
def test_counting_entries(name, text, expected):
    assert count_decisions(name, text) == expected


@pytest.mark.parametrize("files,ratio", [
    ({"docs/decisions.md": "# D\n\n## One\nx\n"}, .5), ({"docs/decisions.md": "# Decisions\n"}, 0),
    ({"docs/adr/0001-a.md": "x", "docs/adr/0002-b.md": "x"}, 1), ({"docs/adr/0001-a.md": "x"}, .5),
    ({"docs/adr/README.md": "x", "docs/adr/template.md": "x", "docs/adr/index.md": "x", "docs/adr/0000-adr-template.md": "x"}, 0),
    ({"docs/adr/0001-a.md": "x", "docs/adr/README.md": "x"}, .5), ({"docs/adr/0001-a.md": "x", "DECISIONS.md": "# D\n\n## One\nx\n"}, 1),
    ({"src/decisions.md": LOG}, 0), ({"docs/decisions-we-regret.md": LOG}, 0)])
def test_scoring(make, files, ratio):
    assert decisions(make(files)).ratio == ratio


def test_the_log_is_in_the_plan_and_respects_permission(make):
    root = make({"docs/decisions.md": LOG, "a.py": "x"})
    assert "docs/decisions.md" in Repo(root).plan["docs"]
    r = Repo(root, allow=["source"])
    c = next(c for c in scan(r)["checks"] if c.name == "Recorded decisions")
    assert c.ratio is None and "didn't allow" in c.evidence and "docs/decisions.md" not in r.reads


def test_separate_files_need_no_permission_to_read_docs(make):
    c = decisions(make({"docs/adr/0001-a.md": "x", "docs/adr/0002-b.md": "x"}), allow=["source"])
    assert c.ratio == 1


def test_a_log_too_large_to_read_is_not_judged(make):
    assert decisions(make({"docs/decisions.md": "x\n" * 600_000})).ratio is None
