"""Printing a tool's name, or naming it in a comment, isn't the same as running it."""
import time

import pytest

from dragonscan.checks import scan
from dragonscan.commands import without_mentions
from dragonscan.repo import Repo

WORKFLOW = ".github/workflows/ci.yml"


def ratios(root):
    found = {c.name: c.ratio for c in scan(Repo(root))["checks"]}
    return found["CI runs tests"], found["CI runs lint or type checks"]


def ci(command, **files):
    return {WORKFLOW: f"on: push\njobs:\n  a:\n    steps:\n      - run: {command}\n", **files}


@pytest.mark.parametrize("command", [
    "echo skipping pytest and ruff", 'echo "pytest; ruff"', "echo 'pytest && ruff'", 'printf "%s\\n" "run pytest, then ruff"',
    "make x || echo run pytest and ruff", "Write-Host 'pytest and ruff passed'", 'throw "pytest or ruff failed"', "./build.sh # then pytest and ruff",
    'echo "cost: $5, pytest, ruff"', 'echo "say \\"pytest\\" and ruff"'])
def test_mentions_do_not_count(make, command):
    assert ratios(make(ci(command))) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo start && pytest && ruff check", "echo start; pytest; ruff check", "echo x | pytest | ruff check", 'echo "$(pytest)" "$(ruff check)"',
    "echo $(pytest; ruff check)", "echo `pytest; ruff check`", "|\n          echo pytest\n          pytest\n          ruff check",
    "|\n          echo don't\n          pytest\n          ruff check 'a'", "pytest -k 'a # b' && ruff check # both", "my-echo && pytest && ruff check",
    "pytest tests/echo && ruff check"])
def test_real_runs_still_count(make, command):
    assert ratios(make(ci(command))) == (1, 1)


def test_messages_in_recipes_and_scripts(make):
    files = {"Makefile": 'a:\n\t@echo "Running pytest"\nb:\n\t@echo "Testing"\n\tpytest\n', "c.sh": "echo run make b\n"}
    assert ratios(make(ci("make a && ./c.sh", **files)))[0] == 0


def test_a_recipe_with_a_message_and_a_run(make):
    assert ratios(make(ci("make b", Makefile='b:\n\t@echo "Testing"\n\tpytest\n')))[0] == 1


@pytest.mark.parametrize("piece", ["echo ", 'echo "', "echo '", 'echo "a" ', "echo $", "echo \\", " # ", 'echo "\\'])
def test_hostile_text_is_fast(piece):
    start = time.monotonic()
    without_mentions(piece * (200_000 // len(piece)))
    assert time.monotonic() - start < 3
