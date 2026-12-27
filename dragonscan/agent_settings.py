"""Risky settings that a repo hands to everyone's AI agent: shared tool servers and permissions."""
import json
import re
import tomllib
from typing import Any
from urllib.parse import urlsplit

from .repo import AGENT_SETTINGS, Repo
from .risks import Risk, plural

SECRET_NAME = re.compile(r"(api[-_]?key|token|secret|passw(or)?d|authorization|credential)", re.I)
PLACEHOLDER = re.compile(r"[$<{%]|your|example|placeholder|change[-_ ]?me|xxx|\*\*\*|\.\.\.|dummy|redacted|todo", re.I)
RUNNERS = {"npx": 0, "bunx": 0, "uvx": 0, "pnpx": 0}


def load(name: str, text: str) -> dict[str, Any] | None:
    """Parsed settings, or None if they can't be read. Comments in JSON aren't supported, so those files are skipped."""
    try:
        data = tomllib.loads(text) if name.endswith(".toml") else json.loads(text)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def unpinned(command: str, args: list[str]) -> str | None:
    """The package a tool server downloads without a fixed version, so its code can change under you."""
    words = [command.replace("\\", "/").split("/")[-1].removesuffix(".cmd").removesuffix(".exe"), *args]
    if words[:3:2] == ["cmd", "npx"]:
        words = words[2:]
    if words[:2] in (["pnpm", "dlx"], ["yarn", "dlx"], ["uv", "tool"]):
        words = ["npx" if words[0] != "uv" else "uvx", *words[3 if words[0] == "uv" else 2:]]
    if words[0] not in RUNNERS:
        return None
    rest, package = words[1:], None
    for i, word in enumerate(rest):
        if word in ("--from", "--package", "-p") and i + 1 < len(rest):
            package = rest[i + 1]
            break
        if word.startswith(("--from=", "--package=")):
            package = word.split("=", 1)[1]
            break
        if not word.startswith("-"):
            package = word
            break
    if not package or package.startswith((".", "/", "~", "$")) or re.search(r"\.(whl|tgz)$|#.*[0-9a-f]{7,}|\$\{", package):
        return None
    return None if re.search(r".@v?\d|==\s*\d|@[0-9a-f]{40}$", package) else package


def server_problems(name: str, server: dict[str, Any]) -> list[str]:
    """What's risky about one tool server. Names the setting that holds a secret, and never shows its value."""
    problems = []
    args = [x for x in server.get("args") or [] if isinstance(x, str)] if isinstance(server.get("args"), list) else []
    if isinstance(server.get("command"), str) and (package := unpinned(server["command"], args)):
        problems.append(f"tool server “{name}” runs {package} without a fixed version")
    for group in ("env", "headers", "http_headers"):
        values = server.get(group)
        for key, value in values.items() if isinstance(values, dict) else ():
            if SECRET_NAME.search(key) and isinstance(value, str) and len(value) >= 12 and not PLACEHOLDER.search(value):
                problems.append(f"tool server “{name}” has a secret written into {key}")
    url = server.get("url")
    if isinstance(url, str) and url.lower().startswith("http://"):
        try:
            host = urlsplit(url).hostname or ""
        except ValueError:
            host = ""
        if host not in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal") and "$" not in host:
            problems.append(f"tool server “{name}” connects without encryption")
    return problems


def file_problems(data: dict[str, Any]) -> list[str]:
    problems = []
    for group in ("mcpServers", "mcp_servers", "servers"):
        servers = data.get(group)
        for name, server in servers.items() if isinstance(servers, dict) else ():
            if isinstance(server, dict):
                problems += server_problems(name, server)
    permissions = data.get("permissions")
    if isinstance(permissions, dict):
        allow = permissions.get("allow")
        if any(re.fullmatch(r"\*|Bash(\((:?\*)?\))?", x.strip()) for x in (allow if isinstance(allow, list) else []) if isinstance(x, str)):
            problems.append("agents may run any command without asking")
        if permissions.get("defaultMode") == "bypassPermissions":
            problems.append("agents skip every permission question")
    if data.get("enableAllProjectMcpServers") is True:
        problems.append("every shared tool server is switched on without asking")
    if data.get("sandbox_mode") == "danger-full-access":
        problems.append("the agent's sandbox is switched off")
    return problems


def agent_settings_risk(repo: Repo) -> Risk | None:
    """Risky shared agent settings, or None if there aren't any settings to check."""
    files = repo.match(AGENT_SETTINGS)
    if not files or "config" not in repo.allowed:
        return None
    details, unread = [], 0
    for f in files:
        data = load(f, repo.text(f))
        if data is None:
            unread += 1
        else:
            details += [f"{f}: {x}" for x in file_problems(data)]
    skipped = f" {plural(unread, 'file')} couldn't be read." if unread else ""
    if details:
        return Risk("Agent settings", "found", f"{plural(len(details), 'risky setting')} in {plural(len(files), 'agent settings file')}.{skipped}", details[:8])
    if unread == len(files):
        return Risk("Agent settings", "unknown", f"Couldn't read {files[0]}")
    return Risk("Agent settings", "clear", f"Nothing risky found in {plural(len(files), 'agent settings file')}.{skipped}")
