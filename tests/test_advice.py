"""Suggestions: every check has one, and reports show the few that matter most."""
import io
import json
import re
from pathlib import Path

import pytest

from dragonscan import extras
from dragonscan.advice import ADVICE, suggest
from dragonscan.checks import scan
from dragonscan.repo import Repo
from dragonscan.report import CONTACT, SITE, START, as_html, as_json, as_text
from dragonscan.rubric import AREAS, Check
from dragonscan.ui import Style, as_color


def names(checks, **kwargs):
    return [x["check"] for x in suggest(checks, AREAS, **kwargs)]


def test_every_scored_check_has_a_suggestion():
    package = Path(extras.__file__).parent
    source = "".join((package / f).read_text("utf-8") for f in ("verify.py", "quality.py", "guardrails.py", "context.py", "governance.py", "extras.py"))
    checks = set(re.findall(r'Check\(A, "([^"]+)"', source)) | set(re.findall(r'\("(Instructions [^"]+)", \d\)', source))
    assert checks - {"Source code"} == set(ADVICE) and len(ADVICE) == 33


@pytest.mark.parametrize("text", ADVICE.values())
def test_suggestions_are_short_plain_sentences(text):
    assert text.endswith(".") and len(text) <= 110 and "ADR" not in text and "hotspot" not in text.lower()


def test_costliest_problems_come_first():
    checks = [Check("verify", "Static types", 4, 0.5, ""), Check("verify", "Automated tests", 10, 0, ""),
              Check("quality", "File size", 8, .9, ""), Check("quality", "Nesting depth", 5, 1, ""), Check("governance", "AI-use policy", 4, 0, "")]
    assert names(checks) == ["Automated tests", "AI-use policy", "Static types"]


def test_one_shared_cause_is_one_suggestion(make):
    s = scan(Repo(make({"a.py": "x = 1\n", "test_a.py": "x = 1\n"})))
    shown = [x["check"] for x in s["suggestions"]]
    assert "CI pipeline" in shown and not any(x.startswith(("CI runs", "Checks run", "Instructions")) for x in shown)


def test_unscored_and_nearly_perfect_checks_suggest_nothing():
    assert names([Check("verify", "Static types", 4, None, ""), Check("quality", "File size", 8, .99, ""), Check("quality", "Duplication", 6, 1, "")]) == []


def test_no_tests_comes_first_when_it_caps_the_score():
    checks = [Check("verify", "Automated tests", 10, 0, ""), Check("governance", "AI-use policy", 4, 0, ""),
              Check("verify", "Static types", 90, 0, "")]
    assert names(checks)[0] == "Static types" and names(checks, capped=True)[0] == "Automated tests"


def test_every_report_shows_three_suggestions_then_the_contact(make):
    s = scan(Repo(make({"a.py": "x = 1\n"})))
    assert len(s["suggestions"]) == 3 and json.loads(as_json(s))["suggestions"] == s["suggestions"]
    for text in (as_text(s), as_html(s), as_color(s, Style(io.StringIO()), 100)):
        places = [text.index(START), *(text.index(x["suggestion"].split("'")[0]) for x in s["suggestions"]), text.index(CONTACT)]
        assert places == sorted(places) and SITE in text


def test_nothing_to_suggest_leaves_the_section_out(make):
    s = scan(Repo(make({"a.py": "x = 1\n"}))) | {"suggestions": []}
    assert START not in as_text(s) + as_html(s) + as_color(s, Style(io.StringIO()), 100) and CONTACT in as_text(s)
