"""Read a git repository without executing anything from it."""
import json
import os
import posixpath
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath

from .commands import without_installs, without_mentions
from .taskfiles import MISE_CONFIG, MISE_SCRIPTS, TASKFILE, mise_commands, parse_mise, parse_mise_script, parse_taskfile

CODE = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".java", ".kt", ".swift", ".go", ".rs",
        ".rb", ".php", ".cs", ".scala", ".c", ".cc", ".cpp", ".h", ".hpp", ".m", ".vue", ".svelte", ".sh", ".blood"}
TYPED = {".ts", ".tsx", ".java", ".kt", ".swift", ".go", ".rs", ".cs", ".scala", ".c", ".cc", ".cpp",
         ".h", ".hpp", ".m", ".blood"}
SKIP = re.compile(r"(^|/)(node_modules|vendor|vendored|third_party|dist|build|generated|__generated__|Pods|"
                  r"\.venv|site-packages)/|\.min\.(js|css)$|\.(pb|g|generated)\.\w+$|_pb2\.py$|(^|/)(package|workspace)\.blood$", re.I)
# Input for tests, not code anyone maintains. Go ignores these folders too. Names like "fixtures" also hold real code, so they stay in.
TEST_DATA = re.compile(r"(^|/)testdata/", re.I)
TEST = re.compile(r"(^|/)(tests?|__tests__|specs?|e2e|\w*Tests|androidTest|integrationTest)/|"
                  r"(^|/)test_[^/]+$|(^|/)tests?\.rs$|[._-](test|spec)\.\w+$|_test\.\w+$|_tests\.blood$|(Test|Tests|IT|Spec)\.(java|kt|swift|cs|scala)$")
MAX_BYTES = 1_000_000
# A scanned repo's own git config must not be able to launch programs.
GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "log.showSignature=false"]
# Set when dragonscan runs inside a git hook, and would redirect it to another repo.
GIT_REDIRECTS = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                 "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE", "GIT_REPLACE_REF_BASE",
                 "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_IMPLICIT_WORK_TREE"}
# A partial clone fetches missing objects on demand, which is a network call and can run a configured program.
# Git versions without GIT_NO_LAZY_FETCH still obey the empty protocol allowlist.
GIT_OFFLINE = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "none", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}

AGENT_FILES = (r"(^|/)(AGENTS|CLAUDE|GEMINI)\.md$|^\.github/copilot-instructions\.md$|"
               r"^\.cursorrules$|^\.cursor/rules/")
AGENT_SETTINGS = (r"(^|/)\.mcp\.json$|^\.claude/settings\.json$|^\.(cursor|vscode)/mcp\.json$|^\.gemini/settings\.json$|"
                  r"^\.codex/config\.toml$")
POLICY_FILES = r"(^|/)(AI[_-]?(POLICY|USAGE|GUIDELINES)|GOVERNANCE)[^/]*\.md$"
DECISION_LOGS = r"^(docs/(.*/)?)?(decisions|decision[-_]log|decision[-_]records|adrs?)\.(md|adoc|rst)$"
CONTRIBUTOR_FILES = r"(^|/)CONTRIBUTING\.\w+$|pull_request_template|merge_request_templates"
CI_FILES = (r"^\.github/workflows/[^/]+\.ya?ml$|^\.gitlab-ci\.ya?ml$|^\.gitlab/.*\.ya?ml$|"
            r"^\.circleci/config\.ya?ml$|^azure-pipelines\.ya?ml$|^Jenkinsfile$|^bitbucket-pipelines\.yml$")
ACTION_FILES = r"(^|/)action\.ya?ml$"
RECIPE_FILES = rf"(^|/)\.?(justfile|makefile)$|\.(mk|just)$|{TASKFILE}|{MISE_CONFIG}"
# Languages that let tests sit inside source files, and the line that starts one.
INLINE_TESTS = {".rs": re.compile(r"(\s*)#\[(cfg\(test\)|(\w+::)*test\b)"), ".blood": re.compile(r'()test\s+(r#*)?"')}
BUILD_FILES = r"(^|/)(build\.gradle(\.kts)?|pom\.xml|pyproject\.toml|package\.json)$"


PACKAGE_TOOLS = ("npm run", "pnpm", "pnpm run", "yarn", "yarn run", "bun run")
TASK = re.compile(r"(?<![\w-])(npm run|pnpm run|yarn run|bun run|npm|pnpm|yarn|just|make|task|mise tasks run|mise run|mise r|mise)"
                  r"(?:(?<=make)(?: +(?:-C *[\w./-]+|--directory[ =][\w./-]+|-[jks]\d*|--silent)){1,4}"
                  r"|(?<=task)(?: +(?:-[dtC] *[\w./-]+|--(?:dir|taskfile)[ =][\w./-]+|-[fpsvy]{1,5}|--(?:force|parallel|silent|verbose|yes))){1,4}"
                  r"|(?<=mise run)(?: +(?:-j *\d+|--jobs[ =]\d+|-[fqrS]{1,4}|--(?:force|quiet|raw|silent))){1,4})? ([\w@][\w:./@-]*)")


@dataclass(frozen=True)
class Scope:
    title: str
    reads: str
    why: str


# Everything a scan can read beyond the list of file names. The user allows each one separately.
SCOPES = {
    "source": Scope("Source and test code", "The contents of tracked code files.",
                    "Measures file size, nesting, duplicated blocks, and tests against source."),
    "docs": Scope("Docs and agent instructions", "README, CONTRIBUTING, AGENTS.md, CLAUDE.md and similar, policies, decision logs, PR templates. "
                  "Also asks git whether paths they mention are ignored.",
                  "Checks that commands and rules are written down and still accurate. The report can quote a line."),
    "config": Scope("Build and CI configuration", "CI workflows, the repo's own GitHub actions, Makefiles, justfiles, Taskfiles, mise tasks, "
                    "package manifests and "
                    "shared AI agent settings.",
                    "Looks for test, lint and pull request steps, and risky agent settings. They are read as text and never run."),
    "history": Scope("Recent git history", "The last 500 commits: messages, with any names and emails in them, author names, and which files changed.",
                     "Finds the files that change most, files only one person knows, and marks left by AI tools. Reports count people and don't name them."),
}


def safe_env() -> dict[str, str]:
    """An environment where git, even when another tool starts it, can't fetch, prompt or launch configured hooks."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_REDIRECTS and not k.startswith("GIT_CONFIG_")}
    pairs = [x.split("=", 1) for x in GIT[2::2]]
    env |= {f"GIT_CONFIG_KEY_{i}": k for i, (k, _) in enumerate(pairs)} | {f"GIT_CONFIG_VALUE_{i}": v for i, (_, v) in enumerate(pairs)}
    return env | GIT_OFFLINE | {"GIT_CONFIG_COUNT": str(len(pairs))}


class NotARepo(Exception):
    pass


class GitFailed(Exception):
    pass


class Repo:
    def __init__(self, path: str | Path, allow: Iterable[str] = tuple(SCOPES)) -> None:
        """List tracked file names. Contents and history stay unreadable unless `allow` names their scope."""
        self.root = Path(path).resolve()
        try:
            top = self._git("rev-parse", "--show-toplevel", errors="surrogateescape").removesuffix("\n")
            git_dir = self._git("rev-parse", "--absolute-git-dir")
            self.root = Path(top).resolve()
            same = self._git("rev-parse", "--absolute-git-dir") == git_dir
        except GitFailed as e:
            raise NotARepo(f"{path} is not a git repository with a working tree ({e})") from e
        if not same:
            raise NotARepo(f"{path} has a git config that points its working tree somewhere else")
        files: dict[str, None] = {}
        self.submodules: list[str] = []
        for rec in self._git("ls-files", "-s", "-z", errors="surrogateescape").split("\0"):
            if not rec:
                continue
            meta, name = rec.split("\t", 1)
            mode = meta.split()[0]
            if mode == "160000":
                self.submodules.append(name)
            elif mode != "120000" and not re.search("[\ud800-\udfff]", name):  # symlinks could point outside the repo
                files[name] = None
        self.files = list(files)
        self.fileset = set(files)
        self.on_read: Callable[[str], object] = lambda name: None
        self.reads: set[str] = set()
        self.refused: set[str] = set()
        self.unread: set[str] = set()
        self.commits_read, self.history_failed = 0, False
        self.allow(allow)

    def allow(self, scopes: Iterable[str]) -> None:
        """Set exactly which scopes may be read. Call this before scanning."""
        self.allowed = frozenset(scopes)
        self.readable = {f for scope in self.allowed for f in self.plan.get(scope, ())}
        self._cache: dict[str, str] = {}

    @cached_property
    def plan(self) -> dict[str, list[str]]:
        """The exact files each scope would let a scan read, worked out from names alone."""
        docs = self.match(rf"{AGENT_FILES}|{POLICY_FILES}|{CONTRIBUTOR_FILES}|{DECISION_LOGS}|^(README|CONTRIBUTING)(\.\w+)?$")
        config = [f for f in self.match(f"{CI_FILES}|{ACTION_FILES}|{RECIPE_FILES}|{BUILD_FILES}|{AGENT_SETTINGS}") if f not in set(docs)]
        config += [f for f in self.match(MISE_SCRIPTS) if PurePosixPath(f).suffix.lower() not in CODE and f not in {*docs, *config}]
        taken = {*docs, *config}
        return {"source": [f for f in self.code if f not in taken], "docs": docs, "config": config}

    def denied(self, scope: str) -> bool:
        """Whether the user withheld a scope that has something in it."""
        return scope not in self.allowed and bool(scope == "history" or self.plan[scope])

    def _git(self, *args: str, stdin: str | None = None, ok: tuple[int, ...] = (0,), errors: str = "replace") -> str:
        """Run a read-only git command that can't fetch, prompt or launch the repo's configured programs.

        Output is decoded from bytes, because text mode would turn a carriage return in a file name into a newline and
        so name a different file.
        """
        data = None if stdin is None else stdin.encode("utf-8", "surrogateescape")
        try:
            r = subprocess.run([*GIT, "-C", str(self.root), *args], input=data, timeout=60, env=safe_env(),
                               capture_output=True)
        except subprocess.TimeoutExpired as e:
            raise GitFailed(f"git {args[0]} took longer than 60 seconds") from e
        except OSError as e:
            raise GitFailed(f"could not run git: {e.strerror}") from e
        if r.returncode not in ok:
            raise GitFailed((r.stderr.decode("utf-8", "replace").strip().splitlines() or [f"git {args[0]} failed"])[0])
        return r.stdout.decode("utf-8", errors)

    def text(self, name: str) -> str:
        """Contents of a tracked file, or "" if the user didn't allow it or it can't be read.

        A file that's there but can't be read, such as one over the size limit, is noted in `unread`, so that checks
        don't mistake it for an empty one.
        """
        if name not in self.readable:
            self.refused.add(name)
            return ""
        if name not in self._cache:
            self.on_read(name)
            found = self.peek(name)
            if found is not None:
                self.reads.add(name)
            elif os.path.lexists(self.root / name):
                self.unread.add(name)
            self._cache[name] = found or ""
        return self._cache[name]

    def inside(self, name: str) -> bool:
        """Whether a tracked name is still a normal file of reasonable size inside the repo.

        A symlink anywhere in the path is refused, even one that stays in the repo. Permission is given by name, so
        following a link could read a file the user didn't allow.
        """
        p = self.root / name
        try:
            return name in self.fileset and p.resolve() == p and p.is_file() and p.stat().st_size <= MAX_BYTES
        except (OSError, RuntimeError):
            return False

    def peek(self, name: str) -> str | None:
        """Contents without the scope check, or None if it can't be read. Only for a step the user approved separately, such as the secret scan."""
        try:
            return (self.root / name).read_text("utf-8", "replace") if self.inside(name) else None
        except OSError:
            return None

    def match(self, pattern: str) -> list[str]:
        rx = re.compile(pattern, re.I)
        return [f for f in self.files if rx.search(f)]

    @cached_property
    def code(self) -> list[str]:
        return [f for f in self.files if PurePosixPath(f).suffix.lower() in CODE and not SKIP.search(f) and not TEST_DATA.search(f)]

    @cached_property
    def tests(self) -> list[str]:
        return [f for f in self.code if TEST.search(f)]

    @cached_property
    def source(self) -> list[str]:
        t = set(self.tests)
        return [f for f in self.code if f not in t]

    @cached_property
    def has_blood(self) -> bool:
        """Whether this is a Blood project, so that "blood test" means the command and not the medical kind."""
        return any(f.endswith(".blood") for f in self.files)

    def loc(self, name: str) -> int:
        return sum(1 for line in self.text(name).splitlines() if line.strip())

    def inline_tests(self, name: str) -> int:
        """Non-blank lines of Rust or Blood tests that live inside a source file. Relies on the usual indentation."""
        starts = INLINE_TESTS.get(PurePosixPath(name).suffix)
        if not starts:
            return 0
        lines, count, i = self.text(name).splitlines(), 0, 0
        while i < len(lines):
            m = starts.match(lines[i])
            start, i = i, i + 1
            if not m:
                continue
            if name.endswith(".blood"):  # the test's own first line, where Rust has an attribute above it
                i = start
            while i < len(lines) and lines[i].lstrip().startswith(("#[", "//")):
                i += 1
            if i == len(lines) or lines[i].rstrip().endswith(";"):
                continue
            if not (lines[i].rstrip().endswith("}") and lines[i].count("{") == lines[i].count("}")):
                while i < len(lines) and not lines[i].startswith(m[1] + "}"):
                    i += 1
            i += 1
            count += sum(1 for x in lines[start:i] if x.strip())
        return count

    @cached_property
    def _task_files(self) -> tuple[dict[str, list[list[str]]], set[str], set[str]]:
        """(rules by command, tools with recipes we can't fully know, commands defined at the repo's root).

        A rule's text is one list shared by all its targets. Copying it per target would let a small file with
        thousands of targets use gigabytes.
        """
        out: dict[str, list[list[str]]] = {}
        opaque: set[str] = set()
        root: set[str] = set()
        for f in self.match(RECIPE_FILES):
            tool = recipe_tool(f)
            if tool in ("task", "mise"):
                continue
            rule: list[str] | None = None
            for line in self.text(f).splitlines():
                if rule is not None and line[:1] in (" ", "\t"):
                    rule.append(line)
                    continue
                if re.match(r"-?s?include\b|\$\(eval|[^#\t]*%[^=]*:(?!=)" if tool == "make" else r"(import|mod)\b", line):
                    opaque.add(tool)
                names, deps = parse_make(line) if tool == "make" else parse_just(line)
                if names:
                    rule = [f"{tool} {d}" for d in deps]
                    for command in {f"{tool} {n}" for n in names}:
                        out.setdefault(command, []).append(rule)
                        if f.lower() in ("makefile", "justfile", ".justfile"):
                            root.add(command)
                elif line.strip():
                    rule = None
        for f in self.match(r"(^|/)package\.json$"):
            if SKIP.search(f):
                continue
            try:
                scripts = json.loads(self.text(f)).get("scripts") or {}
            except (ValueError, AttributeError, RecursionError):
                continue
            for k, v in scripts.items() if isinstance(scripts, dict) else ():
                rule = [str(v)]
                for command in [f"{tool} {k}" for tool in PACKAGE_TOOLS] + (["npm test"] if k == "test" else []):
                    out.setdefault(command, []).append(rule)
                    if f == "package.json":
                        root.add(command)
        for command, rule in self._listed_tasks():
            out.setdefault(command, []).append(rule)
        return out, opaque, root

    def _listed_tasks(self) -> Iterator[tuple[str, list[str]]]:
        """(command, what it runs) for tasks in Taskfiles and mise configuration, including Taskfiles that others include."""
        parsed = {f: parse_taskfile(self.text(f)) for f in self.match(TASKFILE)}
        for f, (tasks, includes) in parsed.items():
            yield from ((f"task {name}", rule) for name, rule in tasks.items())
            for space, path in includes.items():
                target = posixpath.normpath(posixpath.join(posixpath.dirname(f), path))
                for g in parsed:
                    if g == target or (posixpath.dirname(g) or ".") == target:
                        yield from ((f"task {space}:{name}", rule) for name, rule in parsed[g][0].items())
        listed = [task for f in self.match(MISE_CONFIG) for task in parse_mise(self.text(f)).items()]
        for name, rule in listed + [parse_mise_script(f, self.text(f)) for f in self.match(MISE_SCRIPTS)]:
            yield from ((command, rule) for command in mise_commands(name))

    @property
    def recipes(self) -> dict[str, list[list[str]]]:
        """Task-runner commands such as 'just check', each with the rules that define it. Parsed, never run."""
        return self._task_files[0]

    @property
    def opaque_tools(self) -> set[str]:
        return self._task_files[1]

    @property
    def root_tasks(self) -> set[str]:
        return self._task_files[2]

    @cached_property
    def recipe_text(self) -> str:
        """Every rule's text once, without comments."""
        rules = {id(rule): rule for found in self.recipes.values() for rule in found}
        return uncomment("\n".join("\n".join(rule) for rule in rules.values()))

    def expand(self, text: str, depth: int = 4) -> str:
        """Append the bodies of recipes and repo scripts that `text` invokes, without what they only install, print or comment on."""
        seen, frontier, result = set(), text, text
        for _ in range(depth):
            added = ""
            for command in {f"{tool} {name.rstrip('.:')}" for tool, name in TASK.findall(frontier)}:
                for rule in self.recipes.get(command, ()):
                    if id(rule) not in seen:
                        seen.add(id(rule))
                        added += "\n" + uncomment("\n".join(rule))
            for path in {t.rstrip("./-").removeprefix("./") for t in re.findall(r"[\w./-]+", frontier)}:
                if path.endswith((".sh", ".py", ".js", ".ts", ".mjs")) and path in self.fileset and path not in seen:
                    seen.add(path)
                    # Only code files are in the plan the user approved.
                    if path in self.plan["source"]:
                        added += "\n" + uncomment(self.text(path))
            if not added:
                break
            added = without_mentions(without_installs(added))
            result, frontier = result + added, added
        return result

    @cached_property
    def ci_files(self) -> list[str]:
        return self.match(CI_FILES)

    @cached_property
    def agent_files(self) -> list[str]:
        return self.match(AGENT_FILES)

    def _log(self, *args: str) -> str | None:
        """The last 500 commits. None if git couldn't read them, "" if there are none or the user didn't allow history."""
        if "history" not in self.allowed:
            return ""
        try:
            if not self._git("rev-parse", "--verify", "--quiet", "HEAD", ok=(0, 1)):
                return ""
            return self._git("log", "-n", "500", "--no-show-signature", "--no-mailmap", "--encoding=UTF-8", *args)
        except GitFailed:
            return None

    @cached_property
    def messages(self) -> list[str]:
        out = self._log("--format=%B%x00")
        self.history_failed = out is None
        found = [m for m in (out or "").split("\0") if m.strip()]
        self.commits_read = len(found)
        return found

    @cached_property
    def touches(self) -> list[tuple[str, str]]:
        """(author, file) for every change in the same 500 commits as `messages`.

        Merges and root commits are dropped here, not by git, which would reach further back to replace them. A root
        commit "touches" everything, which would only measure the import. Names are as committed, because .mailmap
        isn't in the plan the user approved.
        """
        out, author, found = self._log("--format=%x01%P%x02%an", "--name-only", "-z", "--no-renames") or "", None, []
        for part in out.split("\0"):
            part = part.strip("\n")
            if part.startswith("\x01"):
                parents, _, name = part[1:].partition("\x02")
                author = name.strip().lower() if len(parents.split()) == 1 else None
            elif part and author is not None and not author.endswith("[bot]"):
                found.append((author, part))
        return found

    @cached_property
    def churn(self) -> Counter[str]:
        """Changes per file."""
        return Counter(name for _, name in self.touches)

    def ignored(self, paths: list[str]) -> set[str]:
        """The paths git ignores, plus any git can't judge, such as those beyond a symlink."""
        if "docs" not in self.allowed:
            return set()

        def ask(some: list[str]) -> set[str]:
            return set(filter(None, self._git("check-ignore", "--stdin", "-z", stdin="\0".join(some), ok=(0, 1), errors="surrogateescape").split("\0")))

        if not paths:
            return set()
        try:
            return ask(paths)
        except GitFailed:
            out = set()
        for p in paths:
            try:
                out |= ask([p])
            except GitFailed:
                out.add(p)
        return out


def uncomment(text: str) -> str:
    """Drop whole-line comments from scripts, recipes and YAML."""
    return "\n".join(x for x in text.splitlines() if not x.lstrip().lstrip("@").startswith(("#", "//")))


def recipe_tool(name: str) -> str:
    """Which tool a recipe file belongs to."""
    if name.lower().endswith((".yml", ".yaml")):
        return "task"
    if name.lower().endswith(".toml"):
        return "mise"
    return "just" if PurePosixPath(name).name.lower().endswith(("justfile", ".just")) else "make"


def parse_make(line: str) -> tuple[list[str], list[str]]:
    """(targets, dependencies) if a Makefile line starts a rule."""
    m = re.match(r"([^\s#:=][^:=#]*)::?(?!=)(.*)$", line)
    if not m:
        return [], []
    return ([t for t in m[1].split() if re.fullmatch(r"[A-Za-z_][\w./-]*", t)],
            re.findall(r"[A-Za-z_][\w-]*", m[2].split("#")[0]))


def parse_just(line: str) -> tuple[list[str], list[str]]:
    """(recipe, dependencies) if a justfile line starts a recipe or an alias. Parameters may have defaults."""
    m = re.match(r"alias\s+([\w-]+)\s*:=\s*([\w-]+)", line)
    if m:
        return [m[1]], [m[2]]
    line = re.sub(r"'[^']*'|\"[^\"]*\"|`[^`]*`", "x", line)
    m = re.match(r"@?([A-Za-z_][\w-]*)(\s[^:]*)?:(?!=)(.*)$", line)
    return ([m[1]], re.findall(r"[A-Za-z_][\w-]*", m[3].split("#")[0])) if m else ([], [])
