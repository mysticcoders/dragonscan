"""Patterns that recognize test and lint commands in CI, docs and build files.

They're matched against prose too, so a tool whose name is an ordinary word needs more than the word. Repeats are
bounded, so hostile text can't slow them down.
"""
import re

VALUED = r"(?:--filter|-F|--prefix|-C|--dir|--cwd|--workspace)"  # flags followed by a value, which could be a folder named "test"
FLAGS = rf"(?:[ \t]+(?:{VALUED}(?:=|[ \t]+)[^\s;&|]+|(?!{VALUED}[=\s])-[^\s;&|]*)){{0,8}}"
SAME = r"[^\n;&|`]"  # still inside one command
WORD = r"(?![\w./-])"  # the name ends here, though "test:unit" is fine

PACKAGE_TEST = (rf"\b(?:npm|yarn|pnpm|bun){FLAGS}(?:[ \t]+run{FLAGS})?[ \t]+test\b|\bp?npm{FLAGS}[ \t]+t(?![\w:./-])|"
                rf"\byarn[ \t]+(?:workspace[ \t]+[^\s;&|]+|workspaces(?:[ \t]+foreach)?{FLAGS})(?:[ \t]+run)?[ \t]+test\b")
TURBO_TEST = (rf"\bturbo{FLAGS}[ \t]+test{WORD}|"
              rf"\bturbo{FLAGS}[ \t]+run(?:{FLAGS}[ \t]+[\w@/][\w@/:.-]{{0,79}}){{0,8}}?{FLAGS}[ \t]+test{WORD}")
NX_TEST = (rf"\bnx[ \t]+(?:test{WORD}|affected:test{WORD}|run[ \t]+[\w@/.-]{{1,80}}:test{WORD}|"
           rf"(?:affected|run-many)\b{SAME}{{0,120}}?[ \t](?:-t|--targets?)(?:=|[ \t]+)(?:[\w:-]{{1,40}}[ \t,]+){{0,8}}?test{WORD})")
# nox runs whatever its sessions say, so picking sessions only counts if one is named for tests.
NOX_PICK = r"[ \t](?:-[sekt]|--(?:sessions?|keywords|tags))(?:=|[ \t]+)"
NOX_TEST = (rf"(?:^|[`$;&|:-]|\b(?:run|uvx)|[ \t]-m)[ \t]*(?-i:nox)(?!{SAME}{{0,120}}[ \t](?:--install-only|-l|--list)\b)"
            rf"(?:{SAME}{{0,120}}?{NOX_PICK}{SAME}{{0,120}}?test|(?=[ \t]*(?:$|[;&|`#])|[ \t]+-)(?!{SAME}{{0,120}}{NOX_PICK}))")

TEST_CMD = re.compile(r"\b(pytest|unittest|tox|jest|vitest|mocha|playwright test|cargo (test|nextest)|go test|gotestsum|"
                      r"swift test|rspec|phpunit|dotnet test|ctest|bun test|node --test|deno (task )?test|hatch (run )?test|"
                      r"manage\.py test|rake (test|spec)|mix test(?! (and|or|with|data|code)\b))\b|"
                      r"\bxcodebuild\b[^\n]*(\\\n[^\n]*)*\btest\b|"
                      r"(gradlew?|mvnw?)\b[^\n]*\b(test|check|build|verify)\b|"
                      rf"{PACKAGE_TEST}|{TURBO_TEST}|{NX_TEST}|{NOX_TEST}", re.I | re.M)
LINT_CMD = re.compile(r"\b(eslint|oxlint|biome|prettier|ruff|flake8|pylint|black|mypy|pyright|ktlint\w*|detekt|spotless\w*|"
                      r"checkstyle\w*|swiftlint|swift-format|swiftformat|clippy|cargo fmt|rustfmt|gofmt|go vet|golangci-lint|"
                      r"rubocop|shellcheck|tsc|deno (lint|fmt)|pre-commit)\b", re.I)

# Blood's own commands, including `"$BLOOD_BIN" --frozen test`. "Blood test" is also a medical phrase, so these count only in Blood projects.
BLOOD = r"(?<![\w-])blood(?:_bin)?(?:\.exe)?[\"'}]*(?:[ \t]+(?:--db(?:=|[ \t]+)[^\s;&|]+|-[^\s;&|]*|\"?\$[^\s;&|]+)){0,6}[ \t]+"
BLOOD_TEST = re.compile(rf"{BLOOD}test(?![\w-])", re.I)
BLOOD_LINT = re.compile(rf"{BLOOD}(check|lint)(?![\w-])", re.I)  # check covers types
INSTALL = re.compile(r"\b((pip3?|pipx|uv|npm|pnpm|yarn|bun|brew|apt|apt-get|gem|cargo|poetry|pdm|conda|go|dnf|apk|choco)"
                     r"(\s+-\S+)*(\s+(pip|tool|global))?\s+(install|add)|npm\s+(ci|i))\b[^\n;&|`]*", re.I)


def without_installs(text: str) -> str:
    """Installing a tool isn't running it."""
    return INSTALL.sub(" ", re.sub(r"\\\n\s*", " ", text))


# A command that only prints, with what it prints. It stops at $( and backticks, because what's inside those does run.
PRINTED = r"\"(?:[^\"\\\n$`]|\\.|\$(?!\())*\"|'[^'\n]*'"
MESSAGE = re.compile(rf"(?<![\w./-])(?:echo|printf|throw|Write-(?:Host|Output|Error|Warning))\b(?:{PRINTED}|[^\n;&|\"'`$]|\$(?!\())*", re.I)
# Quoted text is matched first, so that a # inside it doesn't start a comment.
COMMENT = re.compile(r"(\"[^\"\n]*\"|'[^'\n]*')|(?<=[ \t])#[ \t].*")


def without_mentions(text: str) -> str:
    """Printing a tool's name, or naming it in a comment, isn't running it."""
    return COMMENT.sub(lambda m: m[1] or "", MESSAGE.sub(" ", text))


def runs_tests(text: str, blood: bool) -> bool:
    return bool(TEST_CMD.search(text) or blood and BLOOD_TEST.search(text))


def runs_lint(text: str, blood: bool) -> bool:
    return bool(LINT_CMD.search(text) or blood and BLOOD_LINT.search(text))
