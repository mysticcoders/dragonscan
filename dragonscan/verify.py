"""The verification area: setup, tests, types and linters."""
import re
from collections.abc import Iterator
from pathlib import PurePosixPath

from .commands import LINT_CMD, runs_tests, without_installs, without_mentions
from .repo import BUILD_FILES, TYPED, Repo
from .rubric import Check, pct

QUIET = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'|#[^\n]*")  # strings and comments
ROOT_DOCS = r"^(README|CONTRIBUTING)(\.\w+)?$"


def typed_functions(text: str) -> tuple[int, int]:
    """(functions with type annotations, all functions) in Python source, read as text and never parsed or run.

    A function counts as annotated if it says what it returns or has a colon directly in its parameter list. Colons
    inside strings, comments, brackets and lambdas don't count.
    """
    typed = total = 0
    for m in re.finditer(r"^[ \t]*(?:async[ \t]+)?def[ \t]+\w+", text, re.M):
        total += 1
        signature = QUIET.sub("", text[m.end():m.end() + 4000])
        depth, annotated, in_lambda = 0, False, False
        for token in re.finditer(r"[()\[\]{}:,]|->|\blambda\b", signature):
            t = token[0]
            if t in "([{":
                depth += 1
            elif t in ")]}":
                depth -= 1
            elif t == "->" and depth == 0:
                annotated = True
            elif t == "lambda":
                in_lambda = True
            elif t == "," and depth == 1:
                in_lambda = False
            elif t == ":" and depth == 0:
                break
            elif t == ":" and depth == 1 and not in_lambda and "(" in signature[:token.start()]:
                annotated = True
        typed += annotated
    return typed, total


def static_types(r: Repo) -> tuple[float | None, str]:
    """Share of source lines that a type checker can really check, and the evidence.

    Python counts by how many functions are annotated, and only if a checker is configured. A config on its own proves
    nothing, because checkers skip functions without annotations.
    """
    scope = sum(r.loc(f) for f in r.source if not f.endswith(".sh"))
    if not scope:
        return None, "No source files to type check"
    lines: float = sum(r.loc(f) for f in r.source if PurePosixPath(f).suffix.lower() in TYPED)
    python = [f for f in r.source if f.endswith(".py")]
    note = ""
    if python:
        configured = bool(r.match(r"^(\.?mypy\.ini|pyrightconfig\.json|ty\.toml|pyrefly\.toml)$")) or any(
            re.search(r"^\[tool\.(mypy|pyright|basedpyright|ty|pyrefly)\b", r.text(f), re.M) for f in r.match(r"(^|/)pyproject\.toml$"))
        counts = [typed_functions(r.text(f)) for f in python]
        typed, total = sum(a for a, _ in counts), sum(b for _, b in counts)
        if configured:
            lines += sum(map(r.loc, python)) * (typed / total if total else 1)
        note = f"; {typed:,} of {total:,} Python functions have type annotations" if total else ""
        note += "" if configured else ", but no Python type checker is configured" if typed else "; no Python type checker is configured"
    return lines / scope, f"{pct(lines / scope)} of source lines can be type checked{note}"


def verify(r: Repo) -> Iterator[Check]:
    A = "verify"
    entry = r.match(r"(^|/)\.?(justfile|makefile)$|^Taskfile(\.dist)?\.ya?ml$|^(gradlew|mvnw)$|^\.?mise\.toml$|"
                    r"^\.devcontainer/|^(bin|scripts?)/(setup|bootstrap)[^/]*$|^package\.json$|^(Cargo\.toml|go\.mod|pom\.xml|pyproject\.toml|(package|workspace)\.blood)$")
    yield Check(A, "Standard setup or build entry point", 6, float(bool(entry)),
                f"Found {', '.join(entry[:4])}" if entry else "No task runner, build wrapper or setup script")

    docs = r.agent_files + r.match(ROOT_DOCS)
    doc_text = without_installs(r.expand("\n".join(r.text(f) for f in docs)))
    documented = runs_tests(doc_text, r.has_blood)
    exists = documented or runs_tests(without_mentions(r.recipe_text), r.has_blood)
    yield Check(A, "Test command is documented", 6, 1.0 if documented else .5 if exists else 0.0,
                "Test command found in the docs" if documented else
                "A test recipe exists, but the docs don't mention it" if exists else "No test command found in docs")

    inline = {f: n for f in r.source if (n := r.inline_tests(f))}
    src, tst = sum(map(r.loc, r.source)) - sum(inline.values()), sum(map(r.loc, r.tests)) + sum(inline.values())
    ratio = tst / src if src else 0
    counted = f"{len(r.tests)} test files" + (f" and {len(inline)} files with inline tests" if inline else "")
    yield Check(A, "Automated tests", 10, None if not src else min(1.0, ratio / .4),
                f"{counted}; {tst:,} test lines for {src:,} source lines ({pct(ratio)})")

    checked, evidence = static_types(r)
    yield Check(A, "Static types", 4, checked, evidence)

    cfg = r.match(r"(^|/)(\.?eslint(rc|\.config)[^/]*|\.oxlintrc\.jsonc?|oxlint\.config\.\w+|blood-lint\.json|biome\.jsonc?|\.prettierrc[^/]*|\.?ruff\.toml|"
                  r"\.flake8|\.swiftlint\.yml|\.swift-?format|detekt[^/]*\.yml|\.golangci\.ya?ml|\.?rustfmt\.toml|"
                  r"\.rubocop\.yml|checkstyle[^/]*\.xml|\.pre-commit-config\.yaml)$")
    builds = "\n".join(r.text(f) for f in r.match(BUILD_FILES))
    lint = bool(cfg) or bool(LINT_CMD.search(builds.replace("tsc", "")))
    yield Check(A, "Linter or formatter configured", 4, float(lint),
                f"Found {', '.join(cfg[:3])}" if cfg else "A linter is named in the build file" if lint else "No linter configuration found")
