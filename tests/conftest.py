import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A minimal git repository with one commit."""
    root = tmp_path / "repo"
    root.mkdir()

    def run(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    run("init", "-q")
    run("config", "user.name", "Test")
    run("config", "user.email", "test@example.com")
    (root / "app.py").write_text("print('hi')\n")
    run("add", "-A")
    run("commit", "-qm", "init")
    return root


@pytest.fixture
def claude_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `claude` the agent when the config names none, as it was before 1.0.

    The CLI tests drive the Claude adapter's fake; the real default is `local`.
    """
    from agent_mcts import project

    real = project.load_project_config

    def load(repo: Path) -> project.ProjectConfig:
        cfg = real(repo)
        if "agent" not in cfg.model_fields_set:
            cfg.agent = "claude"
        return cfg

    monkeypatch.setattr(project, "load_project_config", load)
