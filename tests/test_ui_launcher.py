"""Starting, stopping and applying runs from `agent-mcts ui`, and the checks on those requests."""

import http.client
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

import pytest

from agent_mcts.ui import launcher as launcher_module
from agent_mcts.ui.launcher import Launcher, LaunchError, RunRequest
from agent_mcts.ui.server import ViewerConfig, make_server

FAKE_CLI = r"""
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
if args[0] == "run":
    print("plan: " + json.dumps(args), flush=True)
    run = Path(".agent-mcts/runs/20990101-000000")
    run.mkdir(parents=True, exist_ok=True)
    meta = {"kind": "meta", "run_id": run.name, "task": args[-1], "repo_root": str(Path.cwd())}
    (run / "tree.jsonl").write_text(json.dumps(meta) + "\n")
    try:
        time.sleep(30)
    except KeyboardInterrupt:
        print("Interrupted", flush=True)
elif args[0] == "apply":
    print("Staged " + args[1] + " from run " + args[3])
"""

REQUEST = {
    "task": "fix the parser",
    "agent": "openai",
    "model": "qwen2.5-coder:7b",
    "strategy": "best-of-n",
    "max_nodes": 5,
    "parallel": 2,
    "generate_tests": True,
    "value": None,
}


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "fake_cli.py"
    script.write_text(FAKE_CLI)
    monkeypatch.setattr(launcher_module, "_cli", lambda: [sys.executable, str(script)])
    return script


@pytest.fixture
def server(repo: Path, fake_cli: Path) -> Iterator[ViewerConfig]:
    config = ViewerConfig(repo=repo, host="127.0.0.1", port=0)
    httpd = make_server(config)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield config
    finally:
        httpd.shutdown()
        httpd.server_close()
        launch = config.launcher._launch if config.launcher else None  # pyright: ignore[reportPrivateUsage]
        if launch is not None and launch.process.poll() is None:
            launch.process.kill()
            launch.process.wait()


def request(
    config: ViewerConfig,
    method: str,
    path: str,
    body: object | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", config.port, timeout=10)
    sent = {
        "Host": f"127.0.0.1:{config.port}",
        "Cookie": f"{config.cookie_name}={config.token}",
    }
    if method == "POST":
        sent.update({"Content-Type": "application/json", "X-Agent-MCTS": "1"})
    sent.update(headers or {})
    sent = {k: v for k, v in sent.items() if v}
    payload = json.dumps(body).encode() if body is not None else b""
    conn.request(method, path, body=payload if method == "POST" else None, headers=sent)
    response = conn.getresponse()
    raw = response.read()
    return response.status, json.loads(raw) if raw else None


T = TypeVar("T")


def wait_for(check: Callable[[], T | None], timeout: float = 10.0) -> T:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out")


# --- the request ---------------------------------------------------------------------------


def test_a_run_request_becomes_the_cli_command() -> None:
    argv = RunRequest.parse(REQUEST).argv()
    assert argv[-2:] == ["--", "fix the parser"]
    assert argv[argv.index("--strategy") + 1] == "best-of-n"
    assert "--generate-tests" in argv
    assert argv[argv.index("-n") + 1] == "5"
    assert argv[argv.index("-j") + 1] == "2"
    assert argv[argv.index("--model") + 1] == "qwen2.5-coder:7b"


def test_a_task_that_looks_like_an_option_stays_the_task() -> None:
    argv = RunRequest.parse({**REQUEST, "task": "--value 'rm -rf /'"}).argv()
    assert argv[-2:] == ["--", "--value 'rm -rf /'"]
    assert argv.count("--value") == 0


def test_gemini_agent_is_accepted_by_launcher(
    server: ViewerConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    req = RunRequest.parse({**REQUEST, "agent": "gemini", "model": "gemini-2.5-pro"})
    assert req.agent == "gemini"
    argv = req.argv()
    assert argv[argv.index("--agent") + 1] == "gemini"

    def fake_which(cmd: str) -> str | None:
        return "/fake/bin/gemini" if cmd == "gemini" else None

    monkeypatch.setattr(launcher_module.shutil, "which", fake_which)
    _, result = request(server, "GET", "/api/launch/preflight?agent=gemini")
    levels = {c["name"]: c["level"] for c in result["checks"]}
    assert levels["Agent"] == "ok"


@pytest.mark.parametrize(
    "change",
    [
        {"task": "  "},
        {"task": "x" * 20_001},
        {"agent": "bash"},
        {"model": "--evil"},
        {"model": "a b"},
        {"strategy": "beam"},
        {"max_nodes": 0},
        {"max_nodes": 101},
        {"max_nodes": "5"},
        {"max_nodes": True},
        {"parallel": 17},
        {"generate_tests": "yes"},
        {"value": "pytest\nrm -rf /"},
    ],
)
def test_bad_run_requests_are_refused(change: dict[str, object]) -> None:
    with pytest.raises(LaunchError):
        RunRequest.parse({**REQUEST, **change})


# --- starting, stopping, applying --------------------------------------------------------


def test_start_follow_and_stop_a_run(server: ViewerConfig) -> None:
    status, started = request(server, "POST", "/api/launch", REQUEST)
    assert status == 202, started

    run_id = wait_for(lambda: request(server, "GET", "/api/launch")[1]["run_id"])
    assert run_id == "20990101-000000"
    _, run = request(server, "GET", f"/api/runs/{run_id}")
    assert run["launched_here"] is True
    assert run["state"] == "running"

    status, body = request(server, "POST", "/api/launch", REQUEST)
    assert status == 409, body  # one run at a time

    status, _ = request(server, "POST", "/api/launch/stop")
    assert status == 200

    def exited() -> dict[str, Any] | None:
        status = request(server, "GET", "/api/launch")[1]
        return status if status["state"] == "exited" else None

    final = wait_for(exited)
    assert "Interrupted" in final["log"]  # SIGINT, as Ctrl-C: the run saves its tree
    assert '"--strategy", "best-of-n"' in final["log"]
    assert request(server, "POST", "/api/launch/stop")[0] == 409


def test_apply_runs_the_apply_command(server: ViewerConfig) -> None:
    status, body = request(server, "POST", "/api/runs/20261202-120000/nodes/n3/apply")
    assert status == 200, body
    assert body == {"ok": True, "output": "Staged n3 from run 20261202-120000"}
    assert request(server, "POST", "/api/runs/x/nodes/../apply")[0] == 404
    assert request(server, "POST", "/api/runs/20261202-120000/nodes/evil/apply")[0] == 404


def test_defaults_and_checks(server: ViewerConfig, repo: Path) -> None:
    (repo / ".agent-mcts.toml").write_text(
        'agent = "openai"\nmodel = "m"\n[openai]\nbase_url = "http://127.0.0.1:9/v1"\n'
        '[value]\ncommand = "pytest -q"\n[search]\nstrategy = "best-of-n"\nmax_nodes = 6\n'
    )
    _, defaults = request(server, "GET", "/api/launch/defaults")
    assert defaults["agent"] == "local"  # the old name still loads
    assert defaults["strategy"] == "best-of-n"
    assert defaults["value"] == "pytest -q"

    _, result = request(server, "GET", "/api/launch/preflight?agent=openai&model=m")
    levels = {c["name"]: c["level"] for c in result["checks"]}
    assert levels["Test command"] == "ok"
    assert levels["Model server"] == "fail"  # nothing listens on port 9


# --- the checks on requests that change something ------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Agent-MCTS": ""},
        {"Content-Type": "text/plain"},
        {"Content-Type": "application/x-www-form-urlencoded"},
        {"Origin": "http://evil.example"},
        {"Cookie": ""},
    ],
)
def test_state_changing_requests_need_every_check(
    server: ViewerConfig, headers: dict[str, str]
) -> None:
    status, _ = request(server, "POST", "/api/launch", REQUEST, headers=headers)
    assert status == 403
    assert server.launcher is not None and server.launcher.status() is None


def test_the_token_in_the_query_is_not_enough_to_post(server: ViewerConfig) -> None:
    status, _ = request(
        server, "POST", f"/api/launch?token={server.token}", REQUEST, headers={"Cookie": ""}
    )
    assert status == 403


def test_a_same_origin_post_is_accepted(server: ViewerConfig) -> None:
    status, _ = request(
        server,
        "POST",
        "/api/runs/20261202-120000/nodes/n1/apply",
        headers={"Origin": f"http://127.0.0.1:{server.port}"},
    )
    assert status == 200


def test_a_read_only_viewer_refuses_every_change(repo: Path, fake_cli: Path) -> None:
    config = ViewerConfig(repo=repo, host="127.0.0.1", port=0, read_only=True)
    httpd = make_server(config)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert request(config, "POST", "/api/launch", REQUEST)[0] == 403
        assert request(config, "POST", "/api/runs/r/nodes/n1/apply")[0] == 403
        assert request(config, "GET", "/api/launch/defaults")[0] == 404
        assert request(config, "GET", "/api/repo")[1]["can_launch"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_serve_is_read_only_off_loopback(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_mcts import ui

    seen: list[ViewerConfig] = []

    def fake_make_server(config: ViewerConfig) -> object:
        seen.append(config)
        raise OSError(99, "stop here")

    monkeypatch.setattr(ui, "make_server", fake_make_server)
    for host, read_only in (("127.0.0.1", False), ("0.0.0.0", True)):
        with pytest.raises(OSError):
            ui.serve(repo, host=host, port=1, open_browser=False, announce=lambda _: None)
        assert seen[-1].read_only is read_only
        assert (seen[-1].launcher is None) is read_only


def test_a_launcher_without_runs_reports_nothing(repo: Path) -> None:
    assert Launcher(repo).status() is None
    assert Launcher(repo).running_run_id() is None
