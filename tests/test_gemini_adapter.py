"""Gemini CLI adapter tests use a fake `gemini` executable, so CI never calls a real API."""

import asyncio
import json
import os
import stat
import time
from pathlib import Path
from typing import Any

import pytest

from agent_mcts.adapters.base import AdapterError, AdapterTimeout, AgentBackend, TokenUsage
from agent_mcts.adapters.gemini_cli import (
    ENV_BINARY_OVERRIDE,
    GeminiCliAdapter,
    find_gemini_binary,
)

EVENTS: list[dict[str, Any]] = [
    {"type": "init", "session_id": "gem-sess-1", "model": "gemini-2.5-pro"},
    {"type": "message", "role": "user", "content": "fix it"},
    {"type": "message", "role": "assistant", "content": "Fixed ", "delta": True},
    {
        "type": "tool_use",
        "tool_name": "replace",
        "tool_id": "t1",
        "parameters": {"file_path": "x.py"},
    },
    {"type": "tool_result", "tool_id": "t1", "status": "success", "output": "ok"},
    {"type": "message", "role": "assistant", "content": "the test.", "delta": True},
    {
        "type": "result",
        "status": "success",
        "stats": {
            "total_tokens": 135,
            "input_tokens": 120,
            "output_tokens": 15,
            "cached": 40,
            "input": 80,
            "duration_ms": 250,
            "tool_calls": 1,
            "models": {},
        },
    },
]


def make_fake_gemini(
    directory: Path,
    events: list[dict[str, Any]] | None = None,
    *,
    sleep_s: float = 0.0,
    exit_code: int = 0,
) -> Path:
    script = directory / "gemini"
    body = "\n".join(json.dumps(event) for event in (EVENTS if events is None else events))
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "gemini-cli 0.99.0"; exit 0; fi\n'
        f"sleep {sleep_s}\n"
        'printf "%s\\n" "$@" > gemini_args.txt\n'
        'if IFS= read -r _line; then echo "open" > gemini_stdin.txt; '
        'else echo "eof" > gemini_stdin.txt; fi\n'
        f"cat <<'EOF'\n{body}\nEOF\n"
        f"exit {exit_code}\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_discovery_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = make_fake_gemini(tmp_path)
    monkeypatch.setenv(ENV_BINARY_OVERRIDE, str(fake))
    assert find_gemini_binary() == str(fake)


def test_discovery_fails_with_helpful_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_BINARY_OVERRIDE, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    with pytest.raises(AdapterError, match="No working `gemini` binary"):
        find_gemini_binary()


def test_discovery_skips_non_executing_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "gemini"
    broken.write_text("#!/bin/sh\nexit 1\n")
    broken.chmod(broken.stat().st_mode | stat.S_IEXEC)
    good = tmp_path / "bin" / "gemini"
    good.parent.mkdir()
    make_fake_gemini(good.parent).rename(good)
    monkeypatch.setenv(ENV_BINARY_OVERRIDE, str(broken))
    monkeypatch.setenv("PATH", str(good.parent))
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))

    assert find_gemini_binary() == str(good)


def test_run_episode_parses_stream_json_events(tmp_path: Path) -> None:
    fake = make_fake_gemini(tmp_path)
    workdir = tmp_path / "wt"
    workdir.mkdir()
    adapter = GeminiCliAdapter(binary=str(fake))

    result = run(adapter.run_episode("fix it", workdir))

    assert result.session_id == "gem-sess-1"
    assert result.summary == "Fixed the test."
    assert result.cost_usd is None
    assert result.cost_known
    assert result.usage == TokenUsage(input_tokens=120, cached_input_tokens=40, output_tokens=15)
    assert not result.is_error
    assert result.duration_s > 0


def test_run_episode_ignores_non_json_status_lines(tmp_path: Path) -> None:
    body = "\n".join(json.dumps(e) for e in (EVENTS[0], EVENTS[2], EVENTS[-1]))
    script = tmp_path / "gemini"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "gemini-cli 0.99.0"; exit 0; fi\n'
        'echo "Reading additional input from stdin..."\n'
        'echo "node:warning ExperimentalWarning"\n'
        f"cat <<'EOF'\n{body}\nEOF\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    workdir = tmp_path / "wt"
    workdir.mkdir()

    result = run(GeminiCliAdapter(binary=str(script)).run_episode("fix it", workdir))

    assert result.session_id == "gem-sess-1"
    assert result.summary == "Fixed "


def test_run_episode_flags_cwd_stdin_and_model(tmp_path: Path) -> None:
    fake = make_fake_gemini(tmp_path)
    workdir = tmp_path / "wt"
    workdir.mkdir()
    adapter = GeminiCliAdapter(binary=str(fake), model="gemini-2.5-pro")

    run(adapter.run_episode("try again", workdir))

    lines = (workdir / "gemini_args.txt").read_text().splitlines()
    assert lines[-2:] == ["-p", "try again"]
    assert "--output-format" in lines
    assert lines[lines.index("--output-format") + 1] == "stream-json"
    assert "--yolo" in lines
    assert "--skip-trust" in lines
    assert lines[lines.index("--model") + 1] == "gemini-2.5-pro"
    # stdin is /dev/null so the fake's `read` hits EOF immediately.
    assert (workdir / "gemini_stdin.txt").read_text().strip() == "eof"


def test_resume_uses_context_injection_not_session_resume(tmp_path: Path) -> None:
    fake = make_fake_gemini(tmp_path)
    workdir = tmp_path / "wt"
    workdir.mkdir()
    adapter = GeminiCliAdapter(binary=str(fake))

    result = run(adapter.run_episode("try again", workdir, resume_session="gem-sess-1"))

    raw = (workdir / "gemini_args.txt").read_text()
    lines = raw.splitlines()
    assert "\n-p\n" in f"\n{raw}"
    prompt_arg = raw.split("\n-p\n", 1)[1][:-1]  # strip the trailing newline from printf
    assert prompt_arg.startswith("The worktree already contains the parent attempt's file changes")
    assert prompt_arg.endswith("try again")
    assert "--resume" not in lines
    assert "-r" not in lines
    assert "--session-id" not in lines
    # A fresh Gemini session id comes back from `init`.
    assert result.session_id == "gem-sess-1"


@pytest.mark.parametrize(
    ("events", "exit_code"),
    [
        # Fatal API failure: errors.ts emits a result with status "error" and exits 1.
        (
            [
                {"type": "init", "session_id": "s1", "model": "m"},
                {
                    "type": "result",
                    "status": "error",
                    "error": {"type": "Error", "message": "API down"},
                },
            ],
            1,
        ),
        # Max turns / invalid stream reported in a result that carries `error`.
        (
            [
                {"type": "init", "session_id": "s1", "model": "m"},
                {"type": "message", "role": "assistant", "content": "partial"},
                {
                    "type": "result",
                    "status": "error",
                    "error": {"type": "INVALID_STREAM", "message": "invalid"},
                },
            ],
            0,
        ),
        # Turn limit exceeded can exit 53 with severity "error" and no result event.
        (
            [
                {"type": "init", "session_id": "s1", "model": "m"},
                {"type": "error", "severity": "error", "message": "Maximum session turns exceeded"},
            ],
            53,
        ),
        # Nonzero exit even if a success result somehow slipped out.
        (
            [
                {"type": "init", "session_id": "s1", "model": "m"},
                {"type": "result", "status": "success"},
            ],
            42,
        ),
        # Stream ends after init without a result event: treat as an unfinished attempt.
        ([{"type": "init", "session_id": "s1", "model": "m"}], 0),
    ],
)
def test_agent_reported_error_is_a_result(
    tmp_path: Path, events: list[dict[str, Any]], exit_code: int
) -> None:
    fake = make_fake_gemini(tmp_path, events, exit_code=exit_code)
    workdir = tmp_path / "wt"
    workdir.mkdir()

    result = run(GeminiCliAdapter(binary=str(fake)).run_episode("fix it", workdir))

    assert result.session_id == "s1"
    assert result.is_error


def test_warning_severity_error_event_is_not_a_failure(tmp_path: Path) -> None:
    # Gemini emits `type: "error", severity: "warning"` for non-fatal conditions
    # (e.g. loop detection) and still emits a `status: "success"` result.
    fake = make_fake_gemini(
        tmp_path,
        [
            {"type": "init", "session_id": "s1", "model": "m"},
            {
                "type": "error",
                "severity": "warning",
                "message": "Loop detected, stopping execution",
            },
            {"type": "message", "role": "assistant", "content": "Stopped early."},
            {
                "type": "result",
                "status": "success",
                "stats": {"input_tokens": 0, "output_tokens": 0, "cached": 0},
            },
        ],
    )
    workdir = tmp_path / "wt"
    workdir.mkdir()

    result = run(GeminiCliAdapter(binary=str(fake)).run_episode("fix it", workdir))

    assert not result.is_error
    assert result.summary == "Stopped early."
    assert result.usage == TokenUsage()


def test_missing_session_id_raises_adapter_error(tmp_path: Path) -> None:
    fake = make_fake_gemini(
        tmp_path,
        [{"type": "result", "status": "success"}],
    )
    workdir = tmp_path / "wt"
    workdir.mkdir()

    with pytest.raises(AdapterError, match="no session id") as exc_info:
        run(GeminiCliAdapter(binary=str(fake)).run_episode("fix it", workdir))
    assert not exc_info.value.cost_known


def test_garbage_output_raises(tmp_path: Path) -> None:
    script = tmp_path / "gemini"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "gemini-cli 0.99.0"; exit 0; fi\n'
        'echo "not json at all"\nexit 1\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    workdir = tmp_path / "wt"
    workdir.mkdir()

    with pytest.raises(AdapterError, match="no JSON events") as exc_info:
        run(GeminiCliAdapter(binary=str(script)).run_episode("fix it", workdir))
    assert not exc_info.value.cost_known


def test_timeout_raises(tmp_path: Path) -> None:
    fake = make_fake_gemini(tmp_path, sleep_s=5.0)
    workdir = tmp_path / "wt"
    workdir.mkdir()
    adapter = GeminiCliAdapter(binary=str(fake), timeout_s=0.3)

    with pytest.raises(AdapterTimeout, match="cost is unknown") as exc_info:
        run(adapter.run_episode("fix it", workdir))
    assert exc_info.value.duration_s >= 0.3
    assert not exc_info.value.cost_known


def test_cancellation_kills_the_agent(tmp_path: Path) -> None:
    marker = tmp_path / "still_running.txt"
    script = tmp_path / "gemini"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "gemini-cli 0.99.0"; exit 0; fi\n'
        "sleep 3\n"
        f"echo survived > {marker}\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    workdir = tmp_path / "wt"
    workdir.mkdir()
    adapter = GeminiCliAdapter(binary=str(script), timeout_s=30.0)

    async def cancel_mid_episode() -> None:
        task = asyncio.ensure_future(adapter.run_episode("fix it", workdir))
        await asyncio.sleep(0.4)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(cancel_mid_episode())

    time.sleep(3.2)
    assert not marker.exists()


def test_conforms_to_protocol(tmp_path: Path) -> None:
    fake = make_fake_gemini(tmp_path)
    adapter: AgentBackend = GeminiCliAdapter(binary=str(fake))
    assert adapter.name == "gemini"
    assert not adapter.reports_cost


def test_fake_binary_is_executable_helper(tmp_path: Path) -> None:
    fake = make_fake_gemini(tmp_path)
    assert os.access(fake, os.X_OK)
