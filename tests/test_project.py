import json
from pathlib import Path

import pytest

from agent_mcts import project


def test_find_repo_root(repo: Path) -> None:
    sub = repo / "src" / "pkg"
    sub.mkdir(parents=True)
    assert project.find_repo_root(sub) == repo


def test_find_repo_root_outside_git(tmp_path: Path) -> None:
    with pytest.raises(project.ProjectError, match="git repository"):
        project.find_repo_root(tmp_path)


def test_detect_pytest_via_ini(repo: Path) -> None:
    (repo / "pytest.ini").write_text("[pytest]\n")
    assert project.detect_value_command(repo) == "pytest -x -q"


def test_detect_pytest_via_tests_dir(repo: Path) -> None:
    (repo / "tests").mkdir()
    assert project.detect_value_command(repo) == "pytest -x -q"


def test_detect_npm_test(repo: Path) -> None:
    (repo / "package.json").write_text(json.dumps({"scripts": {"test": "jest"}}))
    assert project.detect_value_command(repo) == "npm test"


def test_detect_make_test(repo: Path) -> None:
    (repo / "Makefile").write_text("test:\n\ttrue\n")
    assert project.detect_value_command(repo) == "make test"


def test_detect_nothing(repo: Path) -> None:
    assert project.detect_value_command(repo) is None


def test_config_defaults_without_file(repo: Path) -> None:
    cfg = project.load_project_config(repo)
    assert cfg.agent == "local"
    assert cfg.value.command is None
    assert cfg.search.max_nodes == 12


def test_config_file_overrides(repo: Path) -> None:
    (repo / project.CONFIG_FILENAME).write_text(
        'agent = "claude"\nmodel = "haiku"\n'
        '[claude]\ntimeout_s = 1200\nallowed_tools = ["Bash(go test *)"]\n'
        '[value]\ncommand = "pytest -q"\n'
        "[search]\nmax_nodes = 5\nc_uct = 0.9\n"
    )
    cfg = project.load_project_config(repo)
    assert cfg.model == "haiku"
    assert cfg.episode_timeout_s == pytest.approx(1200.0)  # the pre-1.0 place still works
    assert cfg.claude.allowed_tools == ["Bash(go test *)"]
    assert cfg.value.command == "pytest -q"
    assert cfg.search.max_nodes == 5
    assert cfg.search.c_uct == pytest.approx(0.9)
    assert cfg.search.max_cost_usd == 10.0  # untouched default


def test_config_invalid_toml(repo: Path) -> None:
    (repo / project.CONFIG_FILENAME).write_text("not [valid\n")
    with pytest.raises(project.ProjectError, match="could not parse"):
        project.load_project_config(repo)


def test_config_invalid_value_is_an_error_not_a_traceback(repo: Path) -> None:
    """Well-formed TOML with an out-of-range value still has to fail politely."""
    (repo / project.CONFIG_FILENAME).write_text("[claude]\ntimeout_s = 0\n")
    with pytest.raises(project.ProjectError) as exc_info:
        project.load_project_config(repo)
    message = str(exc_info.value)
    assert project.CONFIG_FILENAME in message
    assert "claude.timeout_s" in message
    assert "greater than 0" in message


def test_config_wrong_type_names_the_key(repo: Path) -> None:
    (repo / project.CONFIG_FILENAME).write_text('[search]\nmax_nodes = "lots"\n')
    with pytest.raises(project.ProjectError, match=r"search\.max_nodes"):
        project.load_project_config(repo)


def test_config_misspelled_keys_are_errors_with_a_hint(repo: Path) -> None:
    """A typo must not fall back to the default in silence."""
    (repo / project.CONFIG_FILENAME).write_text(
        'modle = "x"\n[value]\ncomand = "pytest"\n[serch]\nmax_nodes = 3\n'
    )
    with pytest.raises(project.ProjectError) as exc_info:
        project.load_project_config(repo)
    message = str(exc_info.value)
    assert "modle: unknown setting (did you mean `model`?)" in message
    assert "value.comand: unknown setting (did you mean `value.command`?)" in message
    assert "serch: unknown setting (did you mean `search`?)" in message


def test_config_unknown_nested_key(repo: Path) -> None:
    (repo / project.CONFIG_FILENAME).write_text("[openai]\nbase_uri = 'http://x/v1'\n")
    with pytest.raises(project.ProjectError, match=r"openai\.base_uri: unknown setting"):
        project.load_project_config(repo)


def test_latest_run_id(repo: Path) -> None:
    assert project.latest_run_id(repo) is None
    for run_id in ("20260801-120000", "20260802-090000"):
        path = project.journal_path(repo, run_id)
        path.parent.mkdir(parents=True)
        path.write_text("")
    assert project.latest_run_id(repo) == "20260802-090000"


def test_openai_is_an_alias_of_local(repo: Path) -> None:
    (repo / project.CONFIG_FILENAME).write_text(
        'agent = "openai"\n[value]\njudge_agent = "openai"\n'
    )
    cfg = project.load_project_config(repo)
    assert cfg.agent == "local"
    assert cfg.value.judge_agent == "local"


@pytest.mark.parametrize(
    ("agent", "command", "judge", "expected"),
    [
        ("local", "pytest -q", False, True),
        ("local", "pytest -q", True, False),  # the judge is the alternative
        ("local", "npm test", False, False),  # no per-file command to derive
        ("claude", "pytest -q", False, False),
    ],
)
def test_generated_tests_by_default(agent: str, command: str, judge: bool, expected: bool) -> None:
    value = project.ValueConfig(command=command, judge=judge)
    assert project.generate_tests_by_default(agent, value) is expected


def test_agent_timeout_defaults_and_wins_over_the_claude_table(repo: Path) -> None:
    assert project.load_project_config(repo).episode_timeout_s == pytest.approx(600.0)
    (repo / project.CONFIG_FILENAME).write_text("agent_timeout_s = 900\n[claude]\ntimeout_s = 90\n")
    assert project.load_project_config(repo).episode_timeout_s == pytest.approx(900.0)
