"""Project-level helpers: repo discovery, config file, value-command detection, run listing."""

from __future__ import annotations

import difflib
import json
import subprocess
import tomllib
from pathlib import Path
from typing import Any, Self, cast

from pydantic import BaseModel, Field, ValidationError, model_validator

from agent_mcts.core.engine import SearchConfig
from agent_mcts.core.generated import default_command

CONFIG_FILENAME = ".agent-mcts.toml"


class ProjectError(RuntimeError):
    pass


class ValueConfig(BaseModel):
    command: str | None = None
    # LLM-as-judge (see `core.judge`): reward = w_test * tests + w_judge * judge.
    judge: bool = False
    judge_agent: str | None = None  # default: the run's agent
    judge_model: str | None = None  # default: the run's model
    judge_timeout_s: float = Field(default=300.0, gt=0)
    w_test: float = Field(default=0.5, ge=0)
    w_judge: float = Field(default=0.5, ge=0)
    # With the judge on: after the search, compare the top nodes head to head and let
    # that decide what `apply` offers (see `core.judge.FinalSelector`).
    select: bool = True
    select_top_k: int = Field(default=3, ge=2)
    select_margin: float = Field(default=0.1, ge=0)  # only nodes this close to the best
    # With the judge on: rank each sibling group head to head as attempts arrive and use
    # the standing in selection. One extra judge call per attempt after a group's first.
    relative: bool = False
    # Generated tests (see `core.generated`): before the search an agent writes test
    # files from the task, and reward = w_test * tests + w_generated * generated tests.
    # An alternative to the judge, not an addition: turn on one of the two.
    # None: on for the `local` agent when the judge is off and a per-file command can be
    # derived (the setting the local-model results were measured with), off otherwise.
    generate_tests: bool | None = None
    generate_suites: int = Field(default=3, ge=1)
    # Runs one generated file; "{file}" is its path. Default: derived from `command`
    # when that runs pytest.
    generate_command: str | None = None
    generate_timeout_s: float = Field(default=900.0, gt=0)  # per writer episode
    # Output cap for a writer on the `openai` agent. Local models sometimes never stop
    # writing and would otherwise run to the timeout; a reply cut off at the cap counts
    # as a failed suite. 8192 tokens is about 28k characters, above every suite the
    # 7B and 14B measurements kept (largest: 21k). None: no cap of its own.
    generate_max_tokens: int | None = Field(default=8192, gt=0)
    # Score on the suites an earlier run wrote (the `generated/suites.json` next to its
    # journal) instead of writing new ones, e.g. to compare two settings on equal tests.
    generate_reuse: str | None = None
    w_generated: float = Field(default=0.5, ge=0)

    @model_validator(mode="after")
    def _weights_not_both_zero(self) -> Self:
        if self.w_test + self.w_judge <= 0:
            raise ValueError("w_test and w_judge cannot both be zero")
        if self.w_test + self.w_generated <= 0:
            raise ValueError("w_test and w_generated cannot both be zero")
        if self.judge and self.generate_tests:
            raise ValueError("judge and generate_tests cannot both be on; choose one")
        if self.generate_command is not None and "{file}" not in self.generate_command:
            raise ValueError("generate_command must contain {file}")
        return self


DEFAULT_AGENT_TIMEOUT_S = 600.0


class ClaudeConfig(BaseModel):
    # Before 1.0 the episode timeout of every agent lived here; `agent_timeout_s` at the
    # top level replaces it, and this is still read when that is not set.
    timeout_s: float | None = Field(default=None, gt=0)
    allowed_tools: list[str] = Field(default_factory=list)


class OpenAIConfig(BaseModel):
    """The `openai` agent: any OpenAI-compatible chat endpoint, e.g. a local Ollama."""

    base_url: str = "http://localhost:11434/v1"
    api_key_env: str | None = None  # name of the variable holding the key, if any
    temperature: float | None = Field(default=None, ge=0)  # default: the server's
    max_tokens: int | None = Field(default=None, gt=0)
    # Refuse to send more than this many characters of files, rather than let a
    # server silently cut the prompt to its context length.
    max_context_chars: int = Field(default=100_000, gt=0)
    # When an edit reply holds no usable file, ask again in the same conversation
    # this many times. Small models often answer with a plan or drop the tag.
    format_retries: int = Field(default=1, ge=0)


# The name an agent used to have, and the name it has now. `openai` named the protocol
# rather than what it is for, and read as the OpenAI API.
AGENT_ALIASES = {"openai": "local"}


def canonical_agent(name: str) -> str:
    return AGENT_ALIASES.get(name, name)


def generate_tests_by_default(agent_name: str, value: ValueConfig) -> bool:
    """Generated tests are on for a local model unless something rules them out.

    The local-model results were all measured with them: a small model's first
    attempts rarely pass the visible tests, and the generated tests are what tells the
    attempts apart. Off for the CLI agents, whose runs were cheap to judge instead.
    """
    if agent_name != "local" or value.judge or value.command is None:
        return False
    return value.generate_command is not None or default_command(value.command) is not None


class ProjectConfig(BaseModel):
    """Contents of .agent-mcts.toml. Everything is optional; zero-config must work."""

    agent: str = "local"
    model: str | None = None
    agent_timeout_s: float | None = Field(default=None, gt=0)  # per episode, any agent
    claude: ClaudeConfig = Field(default_factory=ClaudeConfig)
    openai: OpenAIConfig = Field(default_factory=OpenAIConfig)
    value: ValueConfig = Field(default_factory=ValueConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)

    @property
    def episode_timeout_s(self) -> float:
        """The wall-clock limit of one agent episode: the top-level setting, else the
        pre-1.0 `[claude] timeout_s`, else 600 seconds."""
        if self.agent_timeout_s is not None:
            return self.agent_timeout_s
        if self.claude.timeout_s is not None:
            return self.claude.timeout_s
        return DEFAULT_AGENT_TIMEOUT_S

    @model_validator(mode="after")
    def _canonical_agents(self) -> Self:
        # Assign only on a change: assigning marks a field as set, and an unset `agent`
        # must stay distinguishable from one the file names.
        if canonical_agent(self.agent) != self.agent:
            self.agent = canonical_agent(self.agent)
        judge = self.value.judge_agent
        if judge is not None and canonical_agent(judge) != judge:
            self.value.judge_agent = canonical_agent(judge)
        return self


def find_repo_root(start: Path) -> Path:
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=start,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise ProjectError(
            "agent-mcts must run inside a git repository (state branching is built on git)."
        )
    return Path(proc.stdout.strip())


def head_commit(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def is_dirty(repo: Path) -> bool:
    out = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    return bool(out.strip())


def load_project_config(repo: Path) -> ProjectConfig:
    path = repo / CONFIG_FILENAME
    if not path.exists():
        return ProjectConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ProjectError(f"could not parse {CONFIG_FILENAME}: {exc}") from exc
    unknown = _unknown_keys(data, ProjectConfig)
    if unknown:
        raise ProjectError(f"invalid {CONFIG_FILENAME}:\n" + "\n".join(unknown))
    try:
        return ProjectConfig.model_validate(data)
    except ValidationError as exc:
        raise ProjectError(f"invalid {CONFIG_FILENAME}:\n{_format_errors(exc)}") from exc


def _unknown_keys(data: dict[str, Any], model: type[BaseModel], prefix: str = "") -> list[str]:
    """`  key: unknown setting` lines for keys the config does not have.

    Checked here, on the file, rather than with `extra="forbid"` on the models: a
    run's journal stores its settings too, and a journal written by an older version
    must still load after a setting is renamed or dropped. A misspelled key in the file
    would otherwise be ignored in silence, and the run would use the default instead.
    """
    lines: list[str] = []
    fields = model.model_fields
    for key, value in data.items():
        name = f"{prefix}{key}"
        field = fields.get(key)
        if field is None:
            close = difflib.get_close_matches(key, list(fields), n=1)
            hint = f" (did you mean `{prefix}{close[0]}`?)" if close else ""
            lines.append(f"  {name}: unknown setting{hint}")
            continue
        sub = field.annotation
        if isinstance(value, dict) and isinstance(sub, type) and issubclass(sub, BaseModel):
            lines.extend(_unknown_keys(cast(dict[str, Any], value), sub, prefix=f"{name}."))
    return lines


def _format_errors(exc: ValidationError) -> str:
    """Render pydantic's errors as `  key: reason` lines — a traceback is not a UI."""
    lines: list[str] = []
    for err in exc.errors():
        location = ".".join(str(part) for part in err["loc"]) or CONFIG_FILENAME
        lines.append(f"  {location}: {err['msg']}")
    return "\n".join(lines)


def detect_value_command(repo: Path) -> str | None:
    """Best-effort guess of the project's test command (the default value function)."""
    pyproject = repo / "pyproject.toml"
    if (
        (repo / "pytest.ini").exists()
        or (repo / "tests").is_dir()
        or (pyproject.exists() and "pytest" in pyproject.read_text(encoding="utf-8"))
    ):
        return "pytest -x -q"
    package_json = repo / "package.json"
    if package_json.exists():
        try:
            scripts = json.loads(package_json.read_text(encoding="utf-8")).get("scripts", {})
        except json.JSONDecodeError:
            scripts = {}
        if isinstance(scripts, dict) and "test" in scripts:
            return "npm test"
    makefile = repo / "Makefile"
    if makefile.exists() and "test:" in makefile.read_text(encoding="utf-8"):
        return "make test"
    return None


def runs_dir(repo: Path) -> Path:
    return repo / ".agent-mcts" / "runs"


def journal_path(repo: Path, run_id: str) -> Path:
    return runs_dir(repo) / run_id / "tree.jsonl"


def latest_run_id(repo: Path) -> str | None:
    """Run ids are timestamps, so lexicographic order is chronological."""
    base = runs_dir(repo)
    if not base.is_dir():
        return None
    candidates = sorted(d.name for d in base.iterdir() if (d / "tree.jsonl").exists())
    return candidates[-1] if candidates else None
