"""Which commands count as running tests or a linter, and near misses that must not."""
import time

import pytest

from dragonscan.checks import scan
from dragonscan.commands import LINT_CMD, TEST_CMD
from dragonscan.repo import Repo

WORKFLOW = ".github/workflows/ci.yml"


def ratio(root, name):
    return next(c for c in scan(Repo(root))["checks"] if c.name == name).ratio


def workflow(command):
    return f"on: push\njobs:\n  a:\n    steps:\n      - run: {command}\n"


@pytest.mark.parametrize("command", [
    "npm test", "npm run test:unit", "npm t", "pnpm t", "pnpm -r test", "pnpm -r run test", "pnpm run -r test", "pnpm --filter web test",
    "pnpm --filter=web test", "pnpm -F web run test", "npm --prefix app test", "yarn workspace web test",
    "yarn workspaces foreach -A run test", "yarn --cwd app test", "turbo test", "npx turbo run test", "turbo run lint test --filter=web",
    "turbo run --filter web test", "nx test web", "nx run web:test", "nx affected -t test", "nx affected -t lint test build",
    "nx run-many --targets=lint,test", "nx affected:test", "deno test", "deno task test", "mix test", "mix test test/a_test.exs", "nox",
    "pipx run nox -s tests", "python -m nox", "nox --python 3.12", "nox -s lint tests", "hatch test", "hatch run test",
    "python manage.py test", "bundle exec rake test", "rake spec"])
def test_test_commands(command):
    assert TEST_CMD.search(command)
    assert TEST_CMD.search(f"      - run: {command}\n")


@pytest.mark.parametrize("text", [
    "pnpm --filter test build", "npm --prefix test run build", "yarn workspace test build", "npm run build", "npm t-shirt",
    "pnpm -r build && echo test", "turbo run build --filter test", "turbo run build --filter=test", "turbo run build", "Turbo runs the test suite",
    "nx build test", "nx affected -t build", "nx run test:build", "nox -s lint", "pipx run nox -s docs", "nox --install-only -s tests",
    "nox -l", "- nox is a tool we like", "NOx", "Measure: NOx", "cache/.nox/", "We mix test and production data", "hatch build", "deno lint",
    "python manage.py migrate", "rake db:migrate"])
def test_near_misses_are_not_test_commands(text):
    assert not TEST_CMD.search(text)


@pytest.mark.parametrize("command,expected", [
    ("oxlint", True), ("npx oxlint .", True), ("deno lint", True), ("deno fmt --check", True), ("go vet ./...", True),
    ("go build ./...", False), ("deno run a.ts", False), ("vet the change", False)])
def test_lint_commands(command, expected):
    assert bool(LINT_CMD.search(command)) == expected


@pytest.mark.parametrize("command,recipe,expected", [
    ("make -C app test", "pytest", 1), ("make -j4 test", "pytest", 1), ("make --directory=app -s test", "pytest", 1),
    ("make -C app test", "echo hi", 0), ("make -C test build", "pytest", 0)])
def test_make_with_flags_is_judged_by_its_recipe(make, command, recipe, expected):
    root = make({WORKFLOW: workflow(command), "app/Makefile": f"build:\n\techo\ntest:\n\t{recipe}\n"})
    assert ratio(root, "CI runs tests") == expected


@pytest.mark.parametrize("files", [
    {".oxlintrc.json": "{}"}, {"oxlint.config.ts": "export default {}"}, {"package.json": '{"devDependencies": {"oxlint": "1"}}'}])
def test_oxlint_is_a_linter(make, files):
    assert ratio(make(files), "Linter or formatter configured") == 1


def test_ci_and_docs_use_the_patterns(make):
    root = make({WORKFLOW: workflow("pnpm -r test && oxlint"), "AGENTS.md": "Run `pnpm -r test`."})
    assert [ratio(root, x) for x in ("CI runs tests", "CI runs lint or type checks", "Test command is documented")] == [1, 1, 1]


@pytest.mark.parametrize("piece", ["pnpm -r ", "-r ", "turbo run a ", "turbo run --filter a ", "nx affected -t a ", "nox -s ", "a ", " ", "-"])
def test_hostile_text_is_fast(piece):
    start = time.monotonic()
    for head in ("", "pnpm", "turbo run", "nx affected -t ", "nox "):
        TEST_CMD.search(head + piece * (100_000 // len(piece)))
    assert time.monotonic() - start < 5
