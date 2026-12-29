"""Tests and linters that CI runs through the repo's own GitHub actions."""
import time

import pytest

from dragonscan.checks import scan
from dragonscan.guardrails import local_actions
from dragonscan.repo import MAX_BYTES, SCOPES, Repo

WORKFLOW = ".github/workflows/ci.yml"
ACTION = ".github/actions/t/action.yml"


def workflow(uses):
    return f"on: push\njobs:\n  a:\n    steps:\n      - uses: {uses}\n"


def action(*steps, about="Checks"):
    head = f"name: T\ndescription: {about}\ninputs:\n  tool:\n    default: pytest\n"
    return head + "runs:\n  using: composite\n  steps:\n" + "".join(f"    - {s}\n" for s in steps)


def ratios(root, allow=tuple(SCOPES)):
    found = {c.name: c.ratio for c in scan(Repo(root, allow))["checks"]}
    return found["CI runs tests"], found["CI runs lint or type checks"]


@pytest.mark.parametrize("uses", ["./.github/actions/t", "./.github/actions/t/", "'./.github/actions/t'", "./.github/actions/t # ours"])
def test_steps_in_a_local_action_count(make, uses):
    assert ratios(make({WORKFLOW: workflow(uses), ACTION: action("run: pytest && ruff check .")})) == (1, 1)


@pytest.mark.parametrize("name", ["action.yml", "action.yaml"])
def test_an_action_repo_that_tests_itself(make, name):
    assert ratios(make({WORKFLOW: workflow("./"), name: action("run: pytest")})) == (1, 0)


def test_actions_that_use_each_other(make):
    root = make({WORKFLOW: workflow("./.github/actions/t"), ACTION: action("uses: ./b"), "b/action.yml": action("uses: ./.github/actions/t", "run: pytest")})
    assert ratios(root) == (1, 0)


@pytest.mark.parametrize("call", ["${{ github.action_path }}/go.sh", "$GITHUB_ACTION_PATH/go.sh", '"${GITHUB_ACTION_PATH}/go.sh"'])
def test_scripts_beside_an_action(make, call):
    assert ratios(make({WORKFLOW: workflow("./.github/actions/t"), ACTION: action(f"run: {call}"), ".github/actions/t/go.sh": "pytest\n"})) == (1, 0)


@pytest.mark.parametrize("uses,body", [
    ("./.github/actions/other", action("run: pytest")),
    ("someone/else@v1", action("run: pytest")),
    ("./../x", action("run: pytest")),
    ("./.github/actions/t", action("run: echo hi", about="Runs pytest")),
    ("./.github/actions/t", action("run: pip install pytest")),
    ("./.github/actions/t", action("name: pytest\n      run: echo hi")),
    ("./.github/actions/t", "# runs: pytest\nname: pytest\n")])
def test_near_misses(make, uses, body):
    assert ratios(make({WORKFLOW: workflow(uses), ACTION: body})) == (0, 0)


def test_only_actions_ci_uses_are_read(make):
    r = Repo(make({WORKFLOW: workflow("./.github/actions/t"), ACTION: action("run: pytest"), "unused/action.yml": action("run: pytest")}))
    scan(r)
    assert ACTION in r.reads and "unused/action.yml" not in r.reads
    assert {ACTION, "unused/action.yml"} <= set(r.plan["config"])


def test_actions_need_permission(make):
    root = make({WORKFLOW: workflow("./.github/actions/t"), ACTION: action("run: pytest")})
    r = Repo(root, ("docs", "source"))
    scan(r)
    assert ACTION not in r.reads
    assert ratios(root, ("docs", "source")) == (None, None)


def test_an_unreadable_action_leaves_the_check_unscored(make):
    root = make({WORKFLOW: workflow("./.github/actions/t"), ACTION: action("run: echo hi") + "#" * MAX_BYTES})
    assert ratios(root) == (None, None)


def test_hostile_actions_are_fast(make):
    r = Repo(make({WORKFLOW: workflow("./.github/actions/t"), ACTION: "runs:\n" + "${{ github.action_path " * 20_000 + " uses:" * 20_000}))
    start = time.monotonic()
    local_actions(r)
    assert time.monotonic() - start < 3
