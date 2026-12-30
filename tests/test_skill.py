"""The agent skill must stay true to the command it runs, and must never decide permissions for the user."""
import json
import re
from pathlib import Path

import pytest

from dragonscan.checks import scan
from dragonscan.cli import parser
from dragonscan.repo import SCOPES, Repo

ROOT = Path(__file__).parent.parent
PLUGIN = ROOT / "plugins" / "dragonscan"
SKILL = (PLUGIN / "skills" / "dragonscan" / "SKILL.md").read_text("utf-8")
FRONT = SKILL.split("---")[1]


def test_every_flag_it_mentions_exists():
    known = {x for action in parser()._actions for x in action.option_strings}
    assert set(re.findall(r"--[a-z][\w-]+", SKILL.split("---", 2)[2])) <= known


def test_it_describes_every_scope_and_every_opt_in_step():
    assert all(f"| `{scope}` |" in SKILL for scope in SCOPES)
    assert all(f"| `{flag}` |" in SKILL for flag in ("--secrets", "--dependencies", "--workflows", "--github", "--run-tests"))


def test_the_command_in_it_never_includes_an_extra_or_yes():
    command = re.search(r"^    uvx .*$", SKILL, re.M)[0]
    args = parser().parse_args(command.replace("PATH", ".").split()[2:])
    assert args.json and set(args.allow) == set(SCOPES)
    assert not (args.yes or args.github or args.secrets or args.dependencies or args.workflows or args.run_tests)
    assert "--yes" not in SKILL


def test_it_does_not_skip_the_agents_own_permission_prompt():
    assert "allowed-tools" not in FRONT


@pytest.mark.parametrize("field", ["score", "level", "cap", "areas", "checks", "risks", "not_allowed", "suggestions"])
def test_every_field_it_reads_is_in_the_report(make, field):
    assert f"`{field}`" in SKILL and field in scan(Repo(make({"a.py": "x = 1\n"})))


def test_the_double_check_stays_inside_what_the_user_allowed():
    asked, checked = SKILL.split("## 1.")[1].split("## 2.")[0], SKILL.split("## 3.")[1].split("## 4.")[0]
    assert "you'll open a few files, only of the kinds they allow" in " ".join(asked.split())
    for rule in ("Open only the kinds of files they allowed", "Don't run the repository's code", "Never change the score", "name the file and line"):
        assert rule in " ".join(checked.split())


def test_the_ratio_it_reads_is_in_every_check(make):
    assert "`ratio`" in SKILL and all(hasattr(c, "ratio") for c in scan(Repo(make({"a.py": "x = 1\n"})))["checks"])


def test_plugin_files_agree():
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text("utf-8"))["plugins"][0]
    plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text("utf-8"))
    assert market["name"] == plugin["name"] == "dragonscan" and market["description"] == plugin["description"]
    assert (ROOT / market["source"]).resolve() == PLUGIN.resolve()


def test_it_fits_the_limits_other_agents_set():
    """The shared Agent Skills standard caps the description, and Antigravity truncates long files."""
    description = re.search(r"^description: (.*)$", FRONT, re.M)[1]
    assert len(description) <= 1024 and len(SKILL.encode()) < 24_000 and len(SKILL.splitlines()) < 500
    assert "Never turn the sandbox off" in SKILL
