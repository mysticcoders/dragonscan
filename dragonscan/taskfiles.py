"""Reads the tasks in Taskfiles and mise configuration as text. Nothing is run, and templates aren't filled in."""
import re
import tomllib
from collections.abc import Iterable, Iterator
from typing import Any

TASKFILE = r"(^|/)taskfile(\.dist)?\.ya?ml$"
MISE_CONFIG = r"(^|/)(\.?mise|\.?mise/config|\.config/mise|\.config/mise/config)(\.[\w-]+)?\.toml$"
MISE_SCRIPTS = r"(^|/)(\.?mise-tasks|\.?mise/tasks|\.config/mise/tasks)/(?P<task>.+)$"
# `mise NAME` runs a task only when mise has no command of its own by that name.
MISE_COMMANDS = {"activate", "cache", "config", "doctor", "en", "env", "exec", "fmt", "generate", "i", "install", "link", "lock", "ls", "outdated", "plugins",
                 "prune", "r", "run", "search", "set", "settings", "shell", "sync", "tasks", "tool", "trust", "u", "uninstall", "unset", "up", "upgrade",
                 "use", "version", "watch", "where", "which", "x"}


def key_value(line: str) -> tuple[str, str]:
    """The two sides of a YAML `key: value` line. Task names can contain colons, so only one before a space counts."""
    colon = re.search(r":(?=\s|$)", line)
    if not colon:
        return "", ""
    return line[:colon.start()].strip().strip("\"'"), line[colon.end():].strip()


def names(text: str) -> list[str]:
    """Task names in a YAML list item or `[a, b]`, including `{task: a}`."""
    text = re.sub(r"\bvars\s*:.*", "", text)
    return [x for x in re.findall(r"[A-Za-z_][\w:.-]*", re.sub(r"\btask\s*:", " ", text)) if x not in ("silent", "true", "false")]


def command(text: str) -> str:
    """One line of a Taskfile's commands, with calls to other tasks written as `task NAME`."""
    text = re.sub(r"^-\s+", "", text)
    call = re.match(r"(?:defer\s*:\s*)?\{?\s*task\s*:\s*[\"']?:?([\w:.-]+)", text)
    return f"task {call[1]}" if call else re.sub(r"^(cmd|defer)\s*:\s*", "", text)


def entries(text: str, section: str) -> Iterator[tuple[str, str, str]]:
    """(entry, property, text) for each line under a top-level section of a Taskfile.

    An entry's own value, or a list or block straight under it, has "" as its property. Relies on indentation, like YAML.
    """
    inside, level, inner = False, -1, -1
    entry = prop = ""
    for line in text.splitlines():
        words = line.strip()
        if not words or words.startswith("#"):
            continue
        indent, item = len(line) - len(line.lstrip(" ")), words.startswith("- ")
        if indent == 0 and not item:
            inside, level, entry = key_value(line)[0] == section, -1, ""
        elif not inside:
            continue
        elif level < 0 or indent == level and not item:
            level, inner, prop = indent, -1, ""
            entry, value = key_value(words)
            yield entry, "", value
            if value[:1] in ("|", ">"):
                inner = 0
        elif inner < 0 and item or inner == 0:
            inner = 0
            yield entry, "", words
        elif inner < 0 or indent == inner and not item:
            inner = indent
            prop, value = key_value(words)
            yield entry, prop, value
        else:
            yield entry, prop, words


def parse_taskfile(text: str) -> tuple[dict[str, list[str]], dict[str, str]]:
    """(the commands each task runs, by name and alias, the path of each included file by namespace and alias).

    Descriptions, variables and the like are left out, because they can mention a tool without running it.
    """
    tasks: dict[str, list[str]] = {}
    also: list[tuple[str, str]] = []
    for name, prop, value in entries(text, "tasks"):
        rule = tasks.setdefault(name, [])
        if prop in ("cmds", "cmd") or not prop and not value.startswith("{"):
            rule.append(command(value))
        elif prop == "deps":
            rule += [f"task {x}" for x in names(value)]
        elif prop == "aliases":
            also += [(x, name) for x in names(value)]
    tasks |= {x: tasks[name] for x, name in also if x not in tasks}
    includes: dict[str, str] = {}
    other: list[tuple[str, str]] = []
    for name, prop, value in entries(text, "includes"):
        if prop in ("", "taskfile") and value:
            includes[name] = value.strip("\"'").removeprefix("./")
        elif prop == "aliases":
            other += [(x, name) for x in names(value)]
    return tasks, includes | {x: includes[name] for x, name in other if name in includes}


def words(value: Any) -> Iterator[str]:
    """The strings in a TOML string or list."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        yield from (x for x in value if isinstance(x, str))


def calls(tasks: Iterable[str]) -> list[str]:
    return [f"mise run {x.split()[0]}" for x in tasks if x.split()]


def parse_mise(text: str) -> dict[str, list[str]]:
    """The commands each task in a mise.toml runs, by name and alias."""
    try:
        found = tomllib.loads(text).get("tasks")
    except (tomllib.TOMLDecodeError, RecursionError):
        return {}
    tasks: dict[str, list[str]] = {}
    for name, task in found.items() if isinstance(found, dict) else ():
        task = task if isinstance(task, dict) else {"run": task}
        run = task.get("run")
        steps = [x for x in run if isinstance(x, dict)] if isinstance(run, list) else []
        rule = [line for x in words(run) for line in x.splitlines()] + list(words(task.get("file")))
        for more in (task.get("depends"), task.get("depends_post"), *(x.get("task") for x in steps), *(x.get("tasks") for x in steps)):
            rule += calls(words(more))
        for x in (name, *words(task.get("alias"))):
            tasks.setdefault(x, rule)
    return tasks


def parse_mise_script(path: str, text: str) -> tuple[str, list[str]]:
    """(task name, what it runs) for a script in one of mise's task folders. Folders become `group:task`."""
    found = re.search(MISE_SCRIPTS, path, re.I)
    name = re.sub(r"\.\w+$", "", found["task"]).removesuffix("/_default").replace("/", ":") if found else ""
    needs = re.findall(r"^(?:#|//)\s?(?:MISE|\[MISE\])\s+depends(?:_post)?\s*=(.*)$", text, re.M)
    return name, text.splitlines() + calls(x for line in needs for x in re.findall(r"[\"']([^\"']+)[\"']", line))


def mise_commands(name: str) -> list[str]:
    """Every way to run a mise task."""
    return [f"{x} {name}" for x in ("mise run", "mise r", "mise tasks run")] + ([] if name in MISE_COMMANDS else [f"mise {name}"])
