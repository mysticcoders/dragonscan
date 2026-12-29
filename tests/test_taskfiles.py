"""Tests and linters that run through Taskfiles and mise tasks."""
import time

import pytest

from dragonscan.checks import scan
from dragonscan.repo import MAX_BYTES, SCOPES, TASK, Repo
from dragonscan.taskfiles import parse_mise, parse_taskfile

WORKFLOW = ".github/workflows/ci.yml"


def ratios(root, allow=tuple(SCOPES)):
    found = {c.name: c.ratio for c in scan(Repo(root, allow))["checks"]}
    return found["CI runs tests"], found["CI runs lint or type checks"], found["Test command is documented"]


def ci(command, **files):
    return {WORKFLOW: f"on: push\njobs:\n  a:\n    steps:\n      - run: {command}\n", **files}


def tasks(body):
    return "version: '3'\n\nvars:\n  A: pytest\n\ntasks:\n" + body


@pytest.mark.parametrize("body", [
    "  t: pytest\n", "  t:\n    - pytest\n", "  t:\n  - pytest\n", "  t:\n    cmd: pytest\n", "  t:\n    cmds:\n      - pytest\n",
    "  t:\n    cmds:\n    - pytest\n", "  t:\n    desc: x\n    cmds:\n      - cmd: pytest\n        silent: true\n",
    "  t:\n    cmds:\n      - |\n        set -e\n        pytest\n", "  t: |\n    set -e\n    pytest\n",
    "  't':\n    cmds: [pytest]\n",
    "  t:\n    deps: [u]\n  u: pytest\n",
    "  t:\n    deps:\n      - task: u\n  u: pytest\n", "  t:\n    cmds:\n      - task: u:v\n  u:v:\n    cmds:\n      - pytest\n",
    "  long:\n    aliases: [t]\n    cmds:\n      - pytest\n", "    t:\n        cmds:\n            - pytest\n"])
def test_taskfile_styles(make, body):
    assert ratios(make(ci("task t", **{"Taskfile.yml": tasks(body)})))[0] == 1


@pytest.mark.parametrize("body", [
    "  t:\n    desc: Runs pytest\n    cmds:\n      - echo hi\n",
    "  t:\n    summary: |\n      Runs\n      pytest\n    cmds:\n      - echo hi\n",
    "  t:\n    cmds:\n      - echo hi\n    vars:\n      X: pytest\n", "  t: echo hi\n  u: pytest\n", "  t:\n    cmds:\n      - pip install pytest\n",
    "  t:\n    # - pytest\n    cmds:\n      - echo hi\n", "  t: echo hi\nenv:\n  t: pytest\n"])
def test_a_taskfile_that_only_mentions_tests(make, body):
    assert ratios(make(ci("task t", **{"Taskfile.yml": tasks(body)})))[0] == 0


@pytest.mark.parametrize("command", ["task t", "task -d app t", "task --silent t", "task --dir=app -f t"])
def test_task_flags(command):
    assert TASK.findall(command) == [("task", "t")]


@pytest.mark.parametrize("include", ["  web: ./web\n", "  web:\n    taskfile: ./web/Taskfile.yml\n    dir: ./web\n",
    "  site:\n    aliases: [web]\n    taskfile: web\n"])
def test_included_taskfiles(make, include):
    root = make(ci("task web:t", **{"Taskfile.yml": f"includes:\n{include}\ntasks:\n  t: echo\n", "web/Taskfile.yml": tasks("  t: pytest\n")}))
    assert ratios(root)[0] == 1


@pytest.mark.parametrize("body", [
    '[tasks]\nt = "pytest"\n', '[tasks.t]\nrun = "pytest"\n', '[tasks.t]\nrun = ["echo", "pytest"]\n', "[tasks.t]\nrun = '''\nset -e\npytest\n'''\n",
    '[tasks.t]\ndepends = ["u"]\n[tasks.u]\nrun = "pytest"\n', '[tasks.t]\ndepends = "u"\n[tasks.u]\nrun = "pytest"\n',
    '[tasks.t]\nrun = [{ task = "u" }]\n[tasks.u]\nrun = "pytest"\n', '[tasks.long]\nalias = "t"\nrun = "pytest"\n', '[tasks.t]\nfile = "go.sh"\n'])
@pytest.mark.parametrize("command", ["mise run t", "mise r t", "mise t", "mise run --jobs 1 t"])
def test_mise_styles(make, body, command):
    assert ratios(make(ci(command, **{"mise.toml": body, "go.sh": "pytest\n"})))[0] == 1


@pytest.mark.parametrize("command,body", [
    ("mise run t", '[tasks.t]\ndescription = "pytest"\nrun = "echo"\n'),
    ("mise install", '[tasks.install]\nrun = "pytest"\n'),
    ("mise run t", '[tasks.t\nrun = "pytest"\n'), ("mise run t", 'tasks = "pytest"\n'), ("mise run t", "[tasks]\nt = 3\n")])
def test_mise_near_misses(make, command, body):
    assert ratios(make(ci(command, **{"mise.toml": body})))[0] == 0


@pytest.mark.parametrize("path,command", [
    ("mise-tasks/t", "mise run t"), (".mise/tasks/unit/t", "mise run unit:t"),
    (".config/mise/tasks/t.sh", "mise run t"), ("mise/tasks/unit/_default", "mise run unit")])
def test_mise_scripts(make, path, command):
    root = make(ci(command, **{path: "#!/bin/sh\n#MISE description=\"T\"\npytest\n"}))
    assert ratios(root)[0] == 1
    assert ratios(make_other(root, path), tuple(SCOPES))[0] == 0


def make_other(root, path):
    (root / path).write_text('#!/bin/sh\n#MISE description="Runs pytest"\necho hi\n')
    return root


def test_documented_and_linted(make):
    files = {"Taskfile.yml": tasks("  test: go test ./...\n  lint: golangci-lint run\n"), "AGENTS.md": "Run `task test`.\n"}
    assert ratios(make(ci("task lint && task test", **files))) == (1, 1, 1)


def test_they_need_permission(make):
    root = make(ci("task t && mise run u", **{"Taskfile.yml": tasks("  t: pytest\n"), "mise.toml": "[tasks]\nu = 'x'\n", "mise-tasks/v": "pytest\n"}))
    r = Repo(root, ("docs", "source"))
    scan(r)
    assert not r.reads & {"Taskfile.yml", "mise.toml", "mise-tasks/v"}
    assert {"Taskfile.yml", "mise.toml", "mise-tasks/v"} <= set(r.plan["config"])


@pytest.mark.parametrize("name,command", [("Taskfile.yml", "task t"), ("mise.toml", "mise run t"), ("mise-tasks/t", "mise run t")])
def test_an_unreadable_one_leaves_the_check_unscored(make, name, command):
    assert ratios(make(ci(command, **{name: "#" * (MAX_BYTES + 1)})))[0] is None


@pytest.mark.parametrize("text", [
    "tasks:\n" + "  a: [" * 100_000, "tasks:\n  t:\n    cmds:\n" + "      - task: a\n" * 50_000, "tasks:\n  t: " + " " * 500_000 + "x",
                                  "tasks:\n  t:\n    deps: " + "a" * 500_000, "tasks:\n" + "  a:\n" * 100_000, "includes:\n" + "  a: b\n" * 100_000])
def test_hostile_taskfiles_are_fast(text):
    start = time.monotonic()
    parse_taskfile(text)
    assert time.monotonic() - start < 3


@pytest.mark.parametrize("text", ["[tasks]\na = " + "[" * 100_000, "[tasks]\n" + "\n".join(f"a{i} = 'x'" for i in range(30_000)), "a." * 100_000 + "b = 1"])
def test_hostile_mise_files_are_fast(text):
    start = time.monotonic()
    parse_mise(text)
    assert time.monotonic() - start < 3
