"""Blood projects, scored from how real ones lay out their tests, commands and manifests."""
import time

import pytest

from dragonscan.checks import scan
from dragonscan.commands import BLOOD_LINT, BLOOD_TEST
from dragonscan.repo import Repo

WORKFLOW = ".github/workflows/ci.yml"
MAIN = "namespace app\n\npub fn one() -> u64 {\n    1\n}\n"
INLINE = MAIN + '\ntest "one" {\n    assert one() == 1\n}\n\ntest "short" { assert one() == 1 }\n\nfn after() -> u64 {\n    2\n}\n'


def checks(root):
    return {c.name: c for c in scan(Repo(root))["checks"]}


def workflow(command):
    return f"on: pull_request\njobs:\n  a:\n    steps:\n      - run: {command}\n"


def test_a_blood_project_is_scored(make):
    found = checks(make({"package.blood": 'Package { name: "app" }\n', "src/main.blood": MAIN,
                         "src/main_tests.blood": 'test "one" {\n    assert one() == 1\n}\n',
                         WORKFLOW: workflow("blood check && blood test"), "AGENTS.md": "Run `blood test`, `blood lint` and `blood build`."}))
    for name in ("Standard setup or build entry point", "Test command is documented", "Automated tests", "Static types", "CI runs tests",
                 "CI runs lint or type checks", "Instructions name exact commands"):
        assert found[name].ratio == 1, name


def test_manifests_are_not_source(make):
    r = Repo(make({"package.blood": "Package {}\n", "workspace.blood": "Workspace {}\n", "a.blood": MAIN, "a_tests.blood": "x\n"}))
    assert (r.source, r.tests) == (["a.blood"], ["a_tests.blood"])


def test_inline_tests_count_and_the_code_after_them_does_not(make):
    root = make({"a.blood": INLINE})
    assert Repo(root).inline_tests("a.blood") == 4
    assert scan(Repo(root))["cap"] is None


def test_no_tests_is_still_capped(make):
    assert checks(make({"a.blood": MAIN}))["Automated tests"].ratio == 0


@pytest.mark.parametrize("command", [
    "blood test", "blood test --release", '"$BLOOD_BIN" test .', '"$blood" test a/', "blood --db .db test", "blood --read-only-store test -k x",
    'blood --db "$db" --self-profile-json test --all', "./bin/blood test", "blood.exe test", "blood ${x[@]} test"])
def test_test_commands(command):
    assert BLOOD_TEST.search(command)
    assert BLOOD_LINT.search(command.replace("test", "lint"))


@pytest.mark.parametrize("command", ["blood build", "blood build && test -f a", "bloodshot test", "blood-dev test",
    "blood pkg add test", "blood test-all", "blood tests"])
def test_near_misses(command):
    assert not BLOOD_TEST.search(command)


def test_the_medical_kind_does_not_count(make):
    found = checks(make({"README.md": "Upload a blood test and we explain it.\n", "app.py": "x = 1\n", WORKFLOW: workflow("./sync blood test")}))
    assert (found["Test command is documented"].ratio, found["CI runs tests"].ratio) == (0, 0)


def test_lint_config(make):
    assert checks(make({"a.blood": MAIN, "blood-lint.json": "{}"}))["Linter or formatter configured"].ratio == 1


@pytest.mark.parametrize("piece", ["blood ", "blood -", "-a ", "$a ", "--db a ", " "])
def test_hostile_text_is_fast(piece):
    start = time.monotonic()
    BLOOD_TEST.search("blood " + piece * (200_000 // len(piece)))
    assert time.monotonic() - start < 3
