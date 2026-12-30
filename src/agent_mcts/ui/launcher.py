"""Starting, stopping and applying runs from the page.

The viewer does not run searches itself: it starts `agent-mcts run` as a subprocess with
the options the form collected, so a run started here is the same as one typed in a
terminal, and `agent-mcts apply` for the apply button. One run at a time per viewer.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from agent_mcts import project
from agent_mcts.core.generated import default_command
from agent_mcts.ui import runs

AGENTS = ("local", "claude", "codex", "gemini")
STRATEGIES = ("tree", "best-of-n")
MAX_TASK_CHARS = 20_000
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
_LOG_TAIL_CHARS = 6_000
_RUN_ID_WAIT_S = 600.0  # generated tests are written before the journal appears
_PROBE_TIMEOUT_S = 2.0


class LaunchError(ValueError):
    """A request the launcher refuses, with a message for the page."""


def _cli() -> list[str]:
    # The same interpreter and package as the viewer, whatever is first on PATH.
    return [sys.executable, "-m", "agent_mcts"]


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update({"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "100"})
    env.pop("FORCE_COLOR", None)
    return env


@dataclass
class RunRequest:
    task: str
    agent: str
    model: str | None
    strategy: str
    max_nodes: int
    parallel: int
    generate_tests: bool
    value: str | None

    @classmethod
    def parse(cls, body: Any) -> RunRequest:
        if not isinstance(body, dict):
            raise LaunchError("expected a JSON object")
        body = cast(dict[str, Any], body)
        task = body.get("task")
        if not isinstance(task, str) or not task.strip():
            raise LaunchError("the task is empty")
        if len(task) > MAX_TASK_CHARS:
            raise LaunchError(f"the task is longer than {MAX_TASK_CHARS} characters")
        agent = body.get("agent")
        if isinstance(agent, str):
            agent = project.canonical_agent(agent)
        if agent not in AGENTS:
            raise LaunchError(f"agent must be one of {', '.join(AGENTS)}")
        model = body.get("model") or None
        if model is not None and (not isinstance(model, str) or not _MODEL.match(model)):
            raise LaunchError("that model name has characters a model name does not use")
        strategy = body.get("strategy", "tree")
        if strategy not in STRATEGIES:
            raise LaunchError(f"strategy must be one of {', '.join(STRATEGIES)}")
        max_nodes = _int(body.get("max_nodes"), "attempts", 1, 100)
        parallel = _int(body.get("parallel", 1), "parallel attempts", 1, 16)
        generate_tests = body.get("generate_tests", False)
        if not isinstance(generate_tests, bool):
            raise LaunchError("generate_tests must be true or false")
        value = body.get("value") or None
        if value is not None and (not isinstance(value, str) or "\n" in value or len(value) > 500):
            raise LaunchError("the test command must be one line")
        return cls(task, agent, model, strategy, max_nodes, parallel, generate_tests, value)

    def argv(self) -> list[str]:
        args = ["run", "-y", "--agent", self.agent, "--strategy", self.strategy]
        args += ["-n", str(self.max_nodes), "-j", str(self.parallel)]
        args.append("--generate-tests" if self.generate_tests else "--no-generate-tests")
        if self.model:
            args += ["--model", self.model]
        if self.value:
            args += ["--value", self.value]
        return [*_cli(), *args, "--", self.task]


def _int(raw: Any, name: str, low: int, high: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or not low <= raw <= high:
        raise LaunchError(f"{name} must be a whole number from {low} to {high}")
    return raw


@dataclass
class Launch:
    process: subprocess.Popen[bytes]
    log: Path
    started: float
    before: frozenset[str]
    run_id: str | None = None
    stopping: bool = False


@dataclass
class Launcher:
    repo: Path
    _launch: Launch | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # --- defaults and checks ------------------------------------------------------

    def defaults(self) -> dict[str, Any]:
        """What the form starts from: the project's own settings."""
        try:
            cfg = project.load_project_config(self.repo)
            error = None
        except project.ProjectError as exc:
            cfg, error = project.ProjectConfig(), str(exc)
        value = cfg.value.command or project.detect_value_command(self.repo)
        return {
            "agent": cfg.agent if cfg.agent in AGENTS else "local",
            "model": cfg.model,
            "strategy": cfg.search.strategy,
            "max_nodes": cfg.search.max_nodes,
            "parallel": cfg.search.parallelism,
            "generate_tests": (
                cfg.value.generate_tests
                if cfg.value.generate_tests is not None
                else project.generate_tests_by_default(
                    cfg.agent, cfg.value.model_copy(update={"command": value})
                )
            ),
            "value": value,
            "configured_value": cfg.value.command is not None,
            "openai_url": cfg.openai.base_url,
            "config_error": error,
        }

    def preflight(
        self, agent: str, model: str | None, generate_tests: bool, value: str | None = None
    ) -> dict[str, Any]:
        """Checks to show before starting: each is `ok`, `warn` or `fail`, with a fix."""
        checks: list[dict[str, str]] = []
        models: list[str] = []
        try:
            cfg = project.load_project_config(self.repo)
        except project.ProjectError as exc:
            return {"checks": [_check("fail", "Project settings", str(exc))], "models": []}
        value = value or cfg.value.command or project.detect_value_command(self.repo)
        if value is None:
            checks.append(
                _check("fail", "Test command", "none found: type the command that runs your tests")
            )
        else:
            checks.append(_check("ok", "Test command", value))
            derivable = cfg.value.generate_command is not None or default_command(value)
            if generate_tests and not derivable:
                checks.append(
                    _check(
                        "fail",
                        "Generated tests",
                        "they need a pytest test command, or [value].generate_command in "
                        f"{project.CONFIG_FILENAME}",
                    )
                )
        if project.canonical_agent(agent) == "local":
            models, server = _openai_models(cfg.openai.base_url, cfg.openai.api_key_env)
            checks.append(server)
            if server["level"] == "ok":
                if not model:
                    checks.append(_check("fail", "Model", "pick a model"))
                elif model in models:
                    checks.append(_check("ok", "Model", f"{model} is available"))
                else:
                    pull = f": ollama pull {model}" if _is_ollama(cfg.openai.base_url) else ""
                    checks.append(_check("fail", "Model", f"{model} is not on the server{pull}"))
            if _is_ollama(cfg.openai.base_url):
                checks.append(
                    _check(
                        "warn",
                        "Context length",
                        "Ollama's default is too short for most repositories: start it with "
                        "OLLAMA_CONTEXT_LENGTH=32768 ollama serve",
                    )
                )
        elif agent in ("claude", "codex", "gemini"):
            found = shutil.which(agent)
            checks.append(
                _check("ok", "Agent", f"{agent} found at {found}")
                if found
                else _check("fail", "Agent", f"the {agent} command is not on PATH")
            )
        if project.is_dirty(self.repo):
            checks.append(
                _check(
                    "warn",
                    "Working tree",
                    "uncommitted changes: the search starts from the last commit "
                    "and will not see them",
                )
            )
        return {"checks": checks, "models": models}

    # --- one run at a time --------------------------------------------------------

    def status(self) -> dict[str, Any] | None:
        with self._lock:
            launch = self._launch
            if launch is None:
                return None
            self._find_run_id(launch)
            code = launch.process.poll()
            return {
                "state": "running" if code is None else "exited",
                "returncode": code,
                "run_id": launch.run_id,
                "stopping": launch.stopping and code is None,
                "elapsed_s": round(time.time() - launch.started, 1),
                "log": _tail(launch.log),
            }

    def running_run_id(self) -> str | None:
        """The run this viewer's search is writing, while its process lives."""
        with self._lock:
            launch = self._launch
            if launch is None or launch.process.poll() is not None:
                return None
            self._find_run_id(launch)
            return launch.run_id

    def start(self, request: RunRequest) -> dict[str, Any]:
        with self._lock:
            if self._launch is not None and self._launch.process.poll() is None:
                raise LookupError("a run started here is still going; stop it first")
            log_dir = self.repo / ".agent-mcts"
            log_dir.mkdir(parents=True, exist_ok=True)
            log = log_dir / "ui-launch.log"
            before = frozenset(_run_ids(self.repo))
            with log.open("wb") as out:
                # Its own session: Ctrl-C on the viewer does not stop the search, and
                # stopping the search sends SIGINT to it alone.
                process = subprocess.Popen(
                    request.argv(),
                    cwd=self.repo,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    env=_child_env(),
                    start_new_session=True,
                )
            self._launch = Launch(process=process, log=log, started=time.time(), before=before)
        status = self.status()
        assert status is not None
        return status

    def stop(self) -> dict[str, Any]:
        with self._lock:
            launch = self._launch
            if launch is None or launch.process.poll() is not None:
                raise LookupError("no run started here is going")
            # As Ctrl-C in a terminal: the search saves its tree and cleans up.
            launch.process.send_signal(signal.SIGINT)
            launch.stopping = True
        status = self.status()
        assert status is not None
        return status

    def _find_run_id(self, launch: Launch) -> None:
        if launch.run_id is not None or time.time() - launch.started > _RUN_ID_WAIT_S:
            return
        new = sorted(set(_run_ids(self.repo)) - launch.before)
        if new:
            launch.run_id = new[-1]

    # --- apply ----------------------------------------------------------------------

    def apply(self, run_id: str, node_id: str) -> dict[str, Any]:
        if not runs.RUN_ID.match(run_id) or not runs.NODE_ID.match(node_id):
            raise KeyError(node_id)
        if self.running_run_id() == run_id:
            raise LookupError("this run is still going; apply once it has finished")
        proc = subprocess.run(
            [*_cli(), "apply", node_id, "--run", run_id],
            cwd=self.repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=_child_env(),
            check=False,
            timeout=120,
        )
        output = (proc.stdout + proc.stderr).strip()
        return {"ok": proc.returncode == 0, "output": output}


def _check(level: str, name: str, detail: str) -> dict[str, str]:
    return {"level": level, "name": name, "detail": detail}


def _run_ids(repo: Path) -> list[str]:
    root = runs.runs_dir(repo)
    if not root.is_dir():
        return []
    return [p.name for p in root.iterdir() if (p / "tree.jsonl").is_file()]


def _tail(path: Path) -> str:
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - _LOG_TAIL_CHARS))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _is_ollama(base_url: str) -> bool:
    return ":11434" in base_url


def _openai_models(base_url: str, api_key_env: str | None) -> tuple[list[str], dict[str, str]]:
    """The models an OpenAI-compatible server lists, from the project's own base_url."""
    url = base_url.rstrip("/") + "/models"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    key = os.environ.get(api_key_env) if api_key_env else None
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(request, timeout=_PROBE_TIMEOUT_S) as response:
            payload: Any = json.loads(response.read(1_000_000))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        fix = ": start it with  ollama serve" if _is_ollama(base_url) else ""
        return [], _check("fail", "Model server", f"no answer from {base_url} ({reason}){fix}")
    data: Any = cast(dict[str, Any], payload).get("data") if isinstance(payload, dict) else None
    entries = cast(list[Any], data) if isinstance(data, list) else []
    models = sorted(
        str(cast(dict[str, Any], m)["id"]) for m in entries if isinstance(m, dict) and "id" in m
    )
    return models, _check("ok", "Model server", f"{base_url} answers, {len(models)} models")
