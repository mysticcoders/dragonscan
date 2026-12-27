"""Risky shared agent settings. A false alarm here costs trust, and showing a secret would be worse."""
import json

import pytest

from dragonscan.agent_settings import agent_settings_risk, unpinned
from dragonscan.checks import scan
from dragonscan.repo import Repo
from dragonscan.report import as_html, as_json, as_text

KEY = "k3y" + "0123456789abcdef"  # made up, and built here so secret scanners don't mistake it for a real one


def servers(**config):
    return json.dumps({"mcpServers": {"db": config}})


@pytest.mark.parametrize("command,args,package", [
    ("npx", ["-y", "@acme/server"], "@acme/server"), ("npx", ["-y", "server@latest"], "server@latest"), ("npx", ["server@1.2.3"], None),
    ("npx", ["-y", "@acme/server@1.2.3"], None), ("npx", ["--package=server", "run"], "server"), ("npx", ["-p", "server@2", "run"], None),
    ("uvx", ["server"], "server"), ("uvx", ["server==1.0"], None), ("uvx", ["server@1.0"], None), ("uvx", ["--from", "pkg", "tool"], "pkg"),
    ("uvx", ["--from", "git+https://x/y@" + "a" * 40, "tool"], None), ("bunx", ["server"], "server"), ("pnpm", ["dlx", "server"], "server"),
    ("cmd", ["/c", "npx", "-y", "server"], "server"), ("/usr/bin/npx", ["server"], "server"), ("npx", ["./local"], None), ("npx", ["$SERVER"], None),
    ("npx", [], None), ("node", ["server.js"], None), ("uv", ["run", "server"], None), ("docker", ["run", "x"], None)])
def test_unpinned(command, args, package):
    assert unpinned(command, args) == package


@pytest.mark.parametrize("name,text,expected", [
    (".mcp.json", servers(command="npx", args=["-y", "server"]), "without a fixed version"),
    (".mcp.json", servers(command="node", env={"API_KEY": KEY}), "has a secret written into API_KEY"),
    (".cursor/mcp.json", servers(url="https://x.dev", headers={"Authorization": "Bearer " + KEY}), "written into Authorization"),
    (".vscode/mcp.json", json.dumps({"servers": {"db": {"url": "http://db.acme.dev/mcp"}}}), "without encryption"),
    (".claude/settings.json", json.dumps({"permissions": {"allow": ["Read", "Bash(*)"]}}), "any command without asking"),
    (".claude/settings.json", json.dumps({"permissions": {"allow": ["Bash"]}}), "any command without asking"),
    (".claude/settings.json", json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}), "skip every permission question"),
    (".claude/settings.json", json.dumps({"enableAllProjectMcpServers": True}), "every shared tool server"),
    (".codex/config.toml", 'sandbox_mode = "danger-full-access"', "sandbox is switched off"),
    (".codex/config.toml", '[mcp_servers.db]\ncommand = "npx"\nargs = ["server"]', "without a fixed version")])
def test_risky_settings_are_found(make, name, text, expected):
    risk = agent_settings_risk(Repo(make({name: text})))
    assert risk.status == "found" and len(risk.details) == 1 and expected in risk.details[0] and risk.details[0].startswith(name)
    assert KEY not in repr(risk)


@pytest.mark.parametrize("name,text", [
    (".mcp.json", servers(command="uv", args=["run", "server"])), (".mcp.json", servers(command="node", env={"API_KEY": "${API_KEY}"})),
    (".mcp.json", servers(command="node", env={"API_KEY": "your-api-key-here"})), (".mcp.json", servers(command="node", env={"API_KEY": ""})),
    (".mcp.json", servers(command="node", env={"LOG_LEVEL": "a-long-harmless-value"})), (".mcp.json", servers(url="http://localhost:3000/mcp")),
    (".claude/settings.json", json.dumps({"permissions": {"allow": ["Bash(npm test:*)", "Bash(git status)"]}})),
    (".claude/settings.json", json.dumps({"permissions": {"deny": ["Bash(*)"]}, "hooks": {"Stop": []}})),
    (".mcp.json", "{}"), (".mcp.json", json.dumps({"mcpServers": {"a": None, "b": [], "c": {"command": 5, "args": 7, "env": []}}})),
    (".claude/settings.json", json.dumps({"permissions": {"allow": "Bash", "defaultMode": 3}}))])
def test_ordinary_settings_are_clear(make, name, text):
    assert agent_settings_risk(Repo(make({name: text}))).status == "clear"


def test_no_settings_means_nothing_to_report(make):
    assert agent_settings_risk(Repo(make({"a.py": "x"}))) is None


def test_settings_need_permission(make):
    r = Repo(make({".mcp.json": servers(command="npx", args=["server"])}), allow=["source", "docs", "history"])
    assert agent_settings_risk(r) is None and ".mcp.json" not in r.reads


@pytest.mark.parametrize("text", ["not json", "[1]", "[" * 100_000, "// comment\n{}"])
def test_unreadable_settings_are_unknown_not_clear(make, text):
    assert agent_settings_risk(Repo(make({".mcp.json": text}))).status == "unknown"


def test_reports_never_show_the_secret(make):
    s = scan(Repo(make({".mcp.json": servers(command="node", env={"API_KEY": KEY})})))
    for text in (as_text(s), as_json(s), as_html(s)):
        assert KEY not in text and "API_KEY" in text
