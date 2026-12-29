"""Scores that used to be wrong, and near misses that must keep working."""
import pytest

from dragonscan.checks import scan
from dragonscan.context import documented_tasks, stale_references
from dragonscan.quality import nested_share
from dragonscan.repo import Repo, parse_just, parse_make
from dragonscan.verify import typed_functions

WORKFLOW = ".github/workflows/ci.yml"


def check(root, name):
    return next(c for c in scan(Repo(root))["checks"] if c.name == name)


def workflow(step, on="on: push\n"):
    return f"{on}jobs:\n  a:\n    steps:\n      - {step}\n"


@pytest.mark.parametrize("step,expected", [
    ("run: pip install pytest", 0),
    ("run: python -m pip install -U pytest tox", 0),
    ("run: npm install --save-dev jest", 0),
    ("run: uv tool install pytest", 0),
    ("run: |\n          pip install \\\n            pytest", 0),
    ("name: Run pytest", 0),
    ("run: echo hi  \n      # - run: pytest", 0),
    ("run: pip install pytest && pytest -q", 1),
    ("run: pip install pytest; pytest", 1),
    ("run: uv run pytest", 1),
    ("run: npm ci && npm test", 1),
    ("run: go install ./... && go test ./...", 1),
    ("run: ./mvnw -B verify", 1),
    ("run: cargo test --all", 1)])
def test_ci_runs_tests(make, step, expected):
    assert check(make({WORKFLOW: workflow(step)}), "CI runs tests").ratio == expected


@pytest.mark.parametrize("step,expected", [
    ("run: pip install ruff", 0), ("name: eslint", 0), ("run: ruff check .", 1), ("uses: astral-sh/ruff-action@v3", 1),
    ("uses: x/setup-ruff@v1", 0), ("run: npx eslint .", 1)])
def test_ci_runs_lint(make, step, expected):
    assert check(make({WORKFLOW: workflow(step)}), "CI runs lint or type checks").ratio == expected


@pytest.mark.parametrize("script,expected", [("# pytest\necho hi\n", 0), ("pytest -q\n", 1)])
def test_comments_in_scripts_ci_calls(make, script, expected):
    assert check(make({WORKFLOW: workflow("run: ./ci.sh"), "ci.sh": script}), "CI runs tests").ratio == expected


@pytest.mark.parametrize("on,expected", [
    ("on: push\npermissions:\n  pull-requests: write\n", 0),
    ("on:\n  pull_request_review:\n", 0),
    ("on: push\nenv:\n  A: ${{ github.event_name == 'pull_request' }}\n", 0),
    ("on: pull_request\n", 1),
    ("on: [push, pull_request]\n", 1),
    ("on: [\n  push,\n  pull_request\n]\n", 1),
    ("on:\n  push:\n  pull_request:\n    branches: [main]\n", 1),
    ("on:\n- pull_request\n", 1),
    ("'on':\n  pull_request_target:\n", 1)])
def test_github_pull_request_trigger(make, on, expected):
    assert check(make({WORKFLOW: workflow("run: x", on)}), "Checks run on pull requests").ratio == expected


@pytest.mark.parametrize("name,body,expected", [
    (".gitlab-ci.yml", "a:\n  rules:\n    - if: $CI_PIPELINE_SOURCE == 'merge_request_event'\n", 1),
    (".gitlab-ci.yml", "a:\n  script: x\n", 0),
    ("bitbucket-pipelines.yml", "pipelines:\n  pull-requests:\n    '**': []\n", 1),
    ("azure-pipelines.yml", "pr: none\n", 0),
    ("azure-pipelines.yml", "pr:\n- main\n", 1)])
def test_other_ci_pull_request_trigger(make, name, body, expected):
    assert check(make({name: body}), "Checks run on pull requests").ratio == expected


@pytest.mark.parametrize("doc,files", [
    ("Before you finish,\nmake sure the docs build.", {"Makefile": "ok:\n\techo\n"}),
    ("Then\njust run it.", {"justfile": "ok:\n  echo\n"}),
    ("`make lint`", {"Makefile": "test lint:\n\techo\n"}),
    ("`make lint`", {"Makefile": "include x.inc\nok:\n\techo\n"}),
    ("`make lint`", {"Makefile": "%:\n\techo\nok:\n\techo\n"}),
    ("`make lint`", {"Makefile": "ok:\n\techo\n", "rules.mk": "lint:\n\truff\n"}),
    ("`make foo.o`", {"Makefile": "ok:\n\techo\n"}),
    ("`just deploy`", {"justfile": "deploy env='prod: eu':\n  echo\n"}),
    ("`just t`", {"justfile": "alias t := test\ntest:\n  pytest\n"}),
    ("`just web::build`", {"justfile": "mod web\nok:\n  echo\n"}),
    ("`yarn run eslint`", {"package.json": '{"scripts": {"a": "b"}}'})])
def test_valid_commands_are_not_stale(make, doc, files):
    assert stale_references(Repo(make({"AGENTS.md": doc, **files})))[1] == set()


@pytest.mark.parametrize("doc", ["`make gone`", "```sh\nmake gone\n```", "```\n$ make gone  # comment\n```", "    $ make gone"])
def test_missing_commands_are_stale(make, doc):
    assert stale_references(Repo(make({"AGENTS.md": doc, "Makefile": "ok:\n\techo\n"})))[1] == {"make gone"}


def test_path_beyond_a_symlink_does_not_hide_ignored_paths(make, git):
    root = make({"AGENTS.md": "`out/a.txt` [z](lnk/x/y.txt) [gone](src/gone.py)", ".gitignore": "/out/\n", "real/a": "x", "out/k": "x", "src/a.py": "x"})
    (root / "lnk").symlink_to("real")
    git(root, "add", "lnk")
    assert stale_references(Repo(root))[1] == {"src/gone.py"}


@pytest.mark.parametrize("where,stale", [("in that repo", 0), ("in the\nother repo", 0), ("in this repo", 1), ("in full", 1)])
def test_paths_said_to_be_in_another_repo(make, where, stale):
    root = make({"AGENTS.md": f"See `docs/gone.md` {where}.", "docs/a.md": "x"})
    assert len(stale_references(Repo(root))[1]) == stale


def test_documented_tasks():
    assert documented_tasks("`npm run a:b` `make sure` make x\n```\njust y\n```") == {"npm run a:b", "just y"}


@pytest.mark.parametrize("line,expected", [
    ("a b: c d # e", (["a", "b"], ["c", "d"])), ("x := 1", ([], [])), ("x = a:b", ([], [])), (".PHONY: a", ([], ["a"])), ("a:: b", (["a"], ["b"]))])
def test_parse_make(line, expected):
    assert parse_make(line) == expected


@pytest.mark.parametrize("line,expected", [
    ("a: b", (["a"], ["b"])), ("@a x y='1:2' *z: b", (["a"], ["b"])), ("x := 'a'", ([], [])), ("set shell := ['a']", ([], [])),
    ("alias t := test", (["t"], ["test"]))])
def test_parse_just(line, expected):
    assert parse_just(line) == expected


def test_just_alias_is_followed(make):
    root = make({"justfile": "alias t := test\ntest:\n  pytest\n", WORKFLOW: workflow("run: just t")})
    assert check(root, "CI runs tests").ratio == 1


def test_scripts_from_every_package_are_kept(make):
    root = make({"a/package.json": '{"scripts": {"check": "jest"}}', "b/package.json": '{"scripts": {"check": "echo"}}',
                 WORKFLOW: workflow("run: npm run check")})
    assert check(root, "CI runs tests").ratio == 1


RUST = "pub fn a() -> i32 {\n    1\n}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {\n        assert!(true);\n    }\n}\n"


@pytest.mark.parametrize("body,lines", [
    (RUST, 7), ("fn a() {}\n#[cfg(test)]\nuse x;\n", 0), ("fn a() {}\n#[test]\nfn t() {}\n", 2),
    ("#[tokio::test]\n#[ignore]\nasync fn t() {\n    x();\n}\nfn a() {}\n", 5), ("fn a() {}\n", 0)])
def test_rust_inline_tests(make, body, lines):
    assert Repo(make({"src/lib.rs": body})).inline_tests("src/lib.rs") == lines


def test_rust_inline_tests_lift_the_cap(make):
    good = {"Cargo.toml": "", WORKFLOW: workflow("run: cargo test && cargo clippy", "on: pull_request\n"), "CODEOWNERS": "* x",
            "AGENTS.md": "`cargo test` `cargo build` `cargo fmt`\nA human must review.\n"}
    s = scan(Repo(make({**good, "src/lib.rs": RUST})))
    assert s["cap"] is None and s["score"] > 49


@pytest.mark.parametrize("files,expected", [
    ({"GOVERNANCE.md": "The committee meets monthly.\n"}, 0), ({"GOVERNANCE.md": "AI tools need approval.\n"}, 1),
    ({"AI_POLICY.md": ""}, 1), ({"CONTRIBUTING.md": "Say if it's AI-assisted.\n"}, 1), ({"CONTRIBUTING.md": "Be kind.\n"}, 0)])
def test_ai_policy(make, files, expected):
    assert check(make(files), "AI-use policy").ratio == expected


@pytest.mark.parametrize("text,expected", [
    ("No human needs to review agent changes.", 0),
    ("A human does not need to review this.", 0),
    ("Human review is not required.", 0),
    ("Human approval isn't needed.", 0),
    ("Agents may merge without human review.", 0),
    ("No human needs to review docs. A maintainer must approve code.", 1),
    ("Never merge without human review.", 1),
    ("Agents must not ship without human approval.", 1),
    ("Don't push until a maintainer approves.", 1)])
def test_waived_review_is_not_a_rule(make, text, expected):
    assert check(make({"AGENTS.md": text}), "Human review rule").ratio == expected


def test_hotspots_count_non_ascii_names(make, git):
    root = make({"src/café.py": "x = 0\n" * 600})
    for i in range(1, 32):
        (root / "src/café.py").write_text(f"x = {i}\n" * 600)
        git(root, "commit", "-qam", f"c{i}")
    c = check(root, "Hotspots")
    assert c.ratio == 0 and "café" in c.details[0]


def test_conflicted_files_count_once(make, git):
    root = make({"a.py": "x = 0\n"})
    git(root, "checkout", "-q", "-b", "other")
    (root / "a.py").write_text("x = 1\n")
    git(root, "commit", "-qam", "one")
    git(root, "checkout", "-q", "-")
    (root / "a.py").write_text("x = 2\n")
    git(root, "commit", "-qam", "two")
    with pytest.raises(AssertionError, match="git merge failed"):
        git(root, "merge", "other")
    assert Repo(root).files == ["a.py"]


def test_nesting_depth():
    deep = "".join("    " * i + "if x:\n" for i in range(9))
    assert nested_share(deep) == (2, 9)


def test_short_readme_says_why(make):
    c = check(make({"README.md": "hi\n"}), "README")
    assert c.ratio == 0 and "under 10 lines" in c.evidence


def test_area_weights_and_scores_stay_in_range(make):
    s = scan(Repo(make({"a.py": "x = 1\n", "README.md": "x\n"})))
    assert sum(a["weight"] for a in s["areas"].values()) == 100
    assert all(c.ratio is None or 0 <= c.ratio <= 1 for c in s["checks"]) and 0 <= s["score"] <= 100


STRICT = "[tool.mypy]\nstrict = true\n"


@pytest.mark.parametrize("source,expected", [
    ("def a(x):\n    return x\n", (0, 1)),
    ("def a(x: int):\n    return x\n", (1, 1)),
    ("def a() -> int:\n    return 1\n", (1, 1)),
    ("def a():\n    pass\nasync def b(x: int) -> None:\n    pass\n", (1, 2)),
    ("class A:\n    def __init__(self, x: int):\n        pass\n    def b(self):\n        pass\n", (1, 2)),
    ("def a(\n    x: int,\n    y: str = ')',\n) -> dict[str, int]:\n    pass\n", (1, 1)),
    ("def a(x={'k': 1}, y=lambda z: z, w=[1][0:1], v='a: b'):\n    pass\n", (0, 1)),
    ("def a(x  # note: this\n      ):\n    pass\n", (0, 1)),
    ("def a[T](x: T) -> T:\n    return x\n", (1, 1)),
    ("def a(x", (0, 1)), ("x = 1\n", (0, 0)), ("", (0, 0))])
def test_typed_functions(source, expected):
    assert typed_functions(source) == expected


@pytest.mark.parametrize("files,expected", [
    ({"a.py": "def a(x):\n    return x\n", "pyproject.toml": STRICT}, 0),
    ({"a.py": "def a(x: int) -> int:\n    return x\n", "pyproject.toml": STRICT}, 1),
    ({"a.py": "def a(x: int) -> int:\n    return x\ndef b(y):\n    return y\n", "pyproject.toml": STRICT}, .5),
    ({"a.py": "def a(x: int) -> int:\n    return x\n"}, 0),
    ({"a.py": "x = 1\n", "pyproject.toml": STRICT}, 1),
    ({"a.py": "def a() -> int:\n    return 1\n", "ty.toml": ""}, 1),
    ({"a.py": "def a() -> int:\n    return 1\n", ".mypy.ini": ""}, 1),
    ({"a.ts": "const a = 1\n"}, 1),
    ({"a.js": "const a = 1\n"}, 0),
    ({"a.ts": "const a = 1\nconst b = 2\n", "b.py": "def a(x):\n    return x\n", "pyproject.toml": STRICT}, .5)])
def test_static_types_needs_types_not_just_a_config(make, files, expected):
    assert check(make(files), "Static types").ratio == expected


def test_static_types_evidence_says_what_was_counted(make):
    untyped = {"a.py": "def a(x):\n    return x\n"}
    assert "0 of 1 Python functions have type annotations" in check(make({**untyped, "pyproject.toml": STRICT}), "Static types").evidence


def test_static_types_says_when_no_checker_is_configured(make):
    assert "no Python type checker is configured" in check(make({"a.py": "def a() -> int:\n    return 1\n"}), "Static types").evidence
