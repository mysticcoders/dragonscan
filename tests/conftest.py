import subprocess

import pytest

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
       "-c", "gc.auto=0", "-c", "maintenance.auto=false"]


@pytest.fixture
def make(tmp_path):
    def build(files, message="init"):
        root = tmp_path / "repo"
        root.mkdir()
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q"], check=True)
        for name, body in files.items():
            p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
        subprocess.run([*git, "add", "-A", "-f"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", message], check=True)
        return root
    return build


@pytest.fixture
def git():
    def run(root, *args):
        done = subprocess.run([*GIT, *args], cwd=root, capture_output=True, text=True, errors="replace")
        assert done.returncode == 0, f"git {args[0]} failed: {done.stderr}"
    return run


@pytest.fixture(autouse=True)
def no_real_scanners(monkeypatch):
    """Tests don't depend on what's installed. The ones that want a scanner say so."""
    monkeypatch.setattr("dragonscan.cli.installed", lambda tool: False)
