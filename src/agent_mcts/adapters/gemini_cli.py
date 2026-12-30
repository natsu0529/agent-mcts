"""Gemini CLI adapter.

Drives `gemini --output-format stream-json --yolo --skip-trust -p <prompt>`.
`stream-json` is preferred over the single-object `json` format because its
`result` event carries pre-aggregated token stats (`input_tokens`, `cached`,
`output_tokens`) without keying them by model name.

Gemini CLI has `--resume` but no session-fork flag: resuming appends to the
existing conversation, so two branches resuming the same parent would pollute
each other. Revision nodes therefore start a fresh session and get the parent
context through the prompt (context injection, as in the Codex adapter).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, cast

from agent_mcts import proctree
from agent_mcts.adapters.base import AdapterError, AdapterTimeout, EpisodeResult, TokenUsage

ENV_BINARY_OVERRIDE = "AGENT_MCTS_GEMINI_BIN"

_PARENT_CONTEXT_PREFIX = (
    "The worktree already contains the parent attempt's file changes; "
    "use the task and evaluation feedback below as context.\n\n"
)


def _executes(binary: Path) -> bool:
    try:
        proc = subprocess.run(
            [str(binary), "--version"], capture_output=True, timeout=20, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def find_gemini_binary() -> str:
    """Probe candidates in order and return the first working Gemini CLI binary."""
    candidates: list[Path] = []
    override = os.environ.get(ENV_BINARY_OVERRIDE)
    if override:
        candidates.append(Path(override))
    on_path = shutil.which("gemini")
    if on_path:
        candidates.append(Path(on_path))
    candidates.append(Path.home() / ".local" / "bin" / "gemini")

    for candidate in candidates:
        if candidate.is_file() and _executes(candidate):
            return str(candidate)

    raise AdapterError(
        "No working `gemini` binary found. Install Gemini CLI "
        "(https://github.com/google-gemini/gemini-cli) or point "
        f"{ENV_BINARY_OVERRIDE} at the binary."
    )


class GeminiCliAdapter:
    """Drives Gemini CLI headlessly; one `run_episode` call = one node expansion."""

    def __init__(
        self,
        binary: str | None = None,
        *,
        model: str | None = None,
        timeout_s: float = 600.0,
    ) -> None:
        self._binary = binary or find_gemini_binary()
        self.model = model
        self.timeout_s = timeout_s

    @property
    def name(self) -> str:
        return "gemini"

    @property
    def reports_cost(self) -> bool:
        return False  # headless JSON/stream-json reports token usage, never dollars

    async def run_episode(
        self,
        prompt: str,
        workdir: Path,
        *,
        resume_session: str | None = None,
    ) -> EpisodeResult:
        if resume_session:
            prompt = _PARENT_CONTEXT_PREFIX + prompt
        cmd = [
            self._binary,
            "--output-format",
            "stream-json",
            "--yolo",
            "--skip-trust",
        ]
        if self.model:
            cmd += ["--model", self.model]
        cmd += ["-p", prompt]

        started = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=workdir,
            # Gemini's readStdin() reads non-TTY stdin until EOF (or a 1s timer) and
            # appends it to the prompt. Close stdin so episodes never block on or
            # absorb the parent's standard input.
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=proctree.POSIX,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_s)
        except TimeoutError:
            await proctree.terminate_tree(proc)
            raise AdapterTimeout(
                f"gemini episode timed out after {self.timeout_s:.0f}s in {workdir}; "
                "partial work was snapshotted and cost is unknown",
                duration_s=time.monotonic() - started,
            ) from None
        except asyncio.CancelledError:
            await proctree.terminate_tree(proc)
            raise

        events = self._parse_events(stdout)
        if not events:
            detail = (
                stderr.decode(errors="replace").strip() or stdout.decode(errors="replace").strip()
            )
            raise AdapterError(
                f"gemini exited with code {proc.returncode} and no JSON events: {detail[-2000:]}",
                cost_known=False,
            )
        return self._to_result(
            events, exit_code=proc.returncode, duration_s=time.monotonic() - started
        )

    @staticmethod
    def _parse_events(stdout: bytes) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for line in stdout.decode(errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                payload: Any = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                events.append(cast(dict[str, Any], payload))
        return events

    @classmethod
    def _to_result(
        cls, events: list[dict[str, Any]], *, exit_code: int | None, duration_s: float
    ) -> EpisodeResult:
        session_id = ""
        text_parts: list[str] = []
        fallback_summary = ""
        usage: TokenUsage | None = None
        saw_result = False
        is_error = exit_code != 0

        for event in events:
            sid = event.get("session_id")
            if isinstance(sid, str) and sid:
                session_id = sid

            if event.get("type") == "message" and event.get("role") == "assistant":
                content = event.get("content")
                if isinstance(content, str) and content:
                    text_parts.append(content)

            event_type = event.get("type")
            if event_type == "result":
                saw_result = True
                # `result` has no `response` field in current releases (the reply
                # arrives as assistant `message` chunks), but honor it if present.
                response = event.get("response")
                if isinstance(response, str) and response:
                    fallback_summary = response
                # `status` is 'success' or 'error'; `error` is set on failures.
                if event.get("status") != "success" or isinstance(event.get("error"), dict):
                    is_error = True
                event_usage = cls._usage(event.get("stats"))
                if event_usage is not None:
                    usage = event_usage
            elif event_type == "error" and event.get("severity") == "error":
                # Non-fatal notices (e.g. loop detection) emit `error` events with
                # severity "warning" and still finish with a success result.
                is_error = True

        if not session_id:
            raise AdapterError(
                f"gemini JSON events have no session id: {str(events[-1])[:500]}",
                cost_known=False,
            )
        if not saw_result:
            is_error = True

        summary = "".join(text_parts) or fallback_summary
        return EpisodeResult(
            session_id=session_id,
            summary=summary,
            cost_usd=None,
            cost_known=True,
            usage=usage,
            duration_s=duration_s,
            is_error=is_error,
            raw={"events": events[-20:]},
        )

    @staticmethod
    def _usage(stats: Any) -> TokenUsage | None:
        if not isinstance(stats, dict):
            return None
        typed = cast(dict[str, Any], stats)
        if "input_tokens" not in typed and "output_tokens" not in typed:
            return None
        # In Gemini's StreamStats `input_tokens` is the full prompt count and
        # `cached` is the subset of it served from cache.
        return TokenUsage(
            input_tokens=GeminiCliAdapter._int_usage(typed.get("input_tokens")),
            cached_input_tokens=GeminiCliAdapter._int_usage(typed.get("cached")),
            output_tokens=GeminiCliAdapter._int_usage(typed.get("output_tokens")),
        )

    @staticmethod
    def _int_usage(raw: Any) -> int:
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            return raw
        return 0
