"""OpenAI-compatible adapter: a plain chat model as the agent (Ollama, llama.cpp, vLLM, ...).

The other adapters drive an agent CLI that edits files with tools. Small local models are
unreliable at that, so this one uses a simpler protocol: one episode is one chat
completion. The model gets the task and the text files of the working tree, and replies
with every file it changes, in full. The adapter writes those files; the harness then
runs the tests, as for any other agent.

With `edits=False` (the judge and the test writer) the reply is returned as the summary
and nothing is written: those callers parse the reply themselves.

Sessions live in memory. Forking one copies its history, so a revision sees the parent's
conversation; a session this process does not know (after `agent-mcts resume`) starts
fresh, which is still correct because every turn carries the current files.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast

from agent_mcts.adapters.base import AdapterError, AdapterTimeout, EpisodeResult, TokenUsage

DEFAULT_BASE_URL = "http://localhost:11434/v1"  # Ollama
DEFAULT_MAX_CONTEXT_CHARS = 100_000
MAX_FILE_BYTES = 50_000  # larger files (lock files, data) are listed but not sent

# Lenient about the opening `<`: a 7B model wrote "```File>isoduration.py</File>".
_FILE_TAG = re.compile(r"(?<![/\w])<?File>[ \t]*([^<>\n]+?)[ \t]*</File>", re.IGNORECASE)
# Same rule as the test writer's parser: a fence closes only on a line of its own, with
# at least as many backticks as it opened with, so files containing ``` survive.
_CODE_BLOCK = re.compile(
    r"^(?P<fence>`{3,})[ \t]*[a-zA-Z0-9_+.-]*[ \t]*\n(?P<body>.*?)^(?P=fence)`*[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
# Reasoning models served through Ollama or llama.cpp may put their thinking inline.
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_BACKTICK_RUN = re.compile(r"`+")
_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".agent-mcts"}

EDIT_SYSTEM_PROMPT = """\
You are a coding agent working on a repository. Its files are shown in the user's \
message. You cannot run commands or open other files; the harness runs the tests on \
the repository after you reply.

To change the repository, put every file you create or change in your reply, in full: \
its path in a <File> tag, then the complete new contents in one code block. Files you \
leave out stay as they are. If a file itself contains ```, open and close its block with \
more backticks (````). For example:

<File>src/example.py</File>
```python
def answer():
    return 42
```

Do not reply with a diff or with partial files. Then follow the instructions in the \
user's message about how to end your reply."""

READ_ONLY_SYSTEM_PROMPT = """\
You are given a request and, if there are any, the files of a repository. You cannot run \
commands or change files. Reply exactly as the request asks."""

FORMAT_REMINDER = """\
Reply format: write the code now, not a plan. For each file you create or change, put \
its path in a <File> tag on a line of its own, then the complete file in one code block. \
Files you leave out stay as they are."""

FORMAT_RETRY = """\
Your reply changed no file: it had no <File> tag with a path, followed by a code block \
holding the complete file. Reply again with the code in that format: the <File> tag on \
a line of its own, then the whole file in one code block, for each file you change."""

_RESUME_NOTE = (
    "The files below already contain the parent attempt's changes; use the task and "
    "evaluation feedback as context."
)


@dataclass
class _Turn:
    reply: str
    finish_reason: str | None
    usage: TokenUsage | None
    model: str | None
    retries: int  # format retries this episode needed


class OpenAICompatAdapter:
    """Drives an OpenAI-compatible chat endpoint; one `run_episode` call = one completion."""

    def __init__(
        self,
        *,
        model: str | None,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str | None = None,
        timeout_s: float = 600.0,
        edits: bool = True,
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_context_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
        format_retries: int = 1,
    ) -> None:
        if not model:
            raise AdapterError(
                "the openai agent needs a model: set `model` in .agent-mcts.toml or pass "
                "--model (for Ollama, a name from `ollama list`, e.g. qwen2.5-coder:7b)"
            )
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.edits = edits
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_context_chars = max_context_chars
        self.format_retries = format_retries
        # session id -> the conversation so far, without the system prompt and with the
        # file snapshots left out (every turn sends the current files instead).
        self._sessions: dict[str, list[dict[str, str]]] = {}

    @property
    def name(self) -> str:
        return "openai"

    @property
    def reports_cost(self) -> bool:
        return False

    async def run_episode(
        self,
        prompt: str,
        workdir: Path,
        *,
        resume_session: str | None = None,
    ) -> EpisodeResult:
        history = list(self._sessions.get(resume_session or "", []))
        if resume_session and not history:
            prompt = f"{_RESUME_NOTE}\n\n{prompt}"
        snapshot = render_snapshot(workdir)
        if len(snapshot) > self.max_context_chars:
            raise AdapterError(
                f"the files in {workdir} come to {len(snapshot):,} characters, over the "
                f"openai.max_context_chars limit of {self.max_context_chars:,}. Raise the "
                "limit if the model's context window allows it (and the server's: Ollama "
                "cuts prompts to its context length without an error)."
            )
        user = f"{snapshot}\n\n{prompt}" if snapshot else prompt
        if self.edits:
            # Small models follow the end of the prompt far more reliably than the
            # system prompt: without this, a 7B model mostly replied with a plan.
            user = f"{user}\n\n{FORMAT_REMINDER}"
        system = EDIT_SYSTEM_PROMPT if self.edits else READ_ONLY_SYSTEM_PROMPT
        messages = [{"role": "system", "content": system}, *history]
        messages.append({"role": "user", "content": user})

        started = time.monotonic()
        try:
            turn = await asyncio.wait_for(self._converse(messages), timeout=self.timeout_s)
        except TimeoutError:
            exc = AdapterTimeout(
                f"openai episode timed out after {self.timeout_s:.0f}s ({self.model} at "
                f"{self.base_url})",
                duration_s=time.monotonic() - started,
            )
            exc.cost_known = True  # a local model bills nothing, so nothing was lost
            raise exc from None
        duration_s = time.monotonic() - started

        reply, finish_reason, usage = turn.reply, turn.finish_reason, turn.usage
        session_id = uuid.uuid4().hex
        # The history keeps the reply that counted, not the exchange about its format.
        self._sessions[session_id] = [
            *history,
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": reply},
        ]
        raw: dict[str, Any] = {
            "model": turn.model,
            "finish_reason": finish_reason,
            "format_retries": turn.retries,
        }

        if finish_reason == "length":
            # Whatever came before the cut is incomplete: a partial set of files, or a
            # test file or verdict that stops mid-way.
            limit = f" (max_tokens={self.max_tokens})" if self.max_tokens is not None else ""
            used = "no files were written" if self.edits else "the reply was not used"
            return EpisodeResult(
                session_id=session_id,
                summary=f"The reply was cut off at the token limit{limit}; {used}.",
                cost_usd=None,
                usage=usage,
                duration_s=duration_s,
                is_error=True,
                raw=raw,
            )
        if not self.edits:
            return EpisodeResult(
                session_id=session_id,
                summary=reply,
                cost_usd=None,
                usage=usage,
                duration_s=duration_s,
                raw=raw,
            )

        files, rejected, prose = parse_file_blocks(reply)
        written = write_files(workdir, files, rejected)
        raw.update(files=written, rejected=rejected)
        if not written:
            reason = "; ".join(rejected) if rejected else "no <File> tag with a code block"
            return EpisodeResult(
                session_id=session_id,
                summary=f"The reply changed no file ({reason}). {prose[:500]}".strip(),
                cost_usd=None,
                usage=usage,
                duration_s=duration_s,
                is_error=True,
                raw=raw,
            )
        return EpisodeResult(
            session_id=session_id,
            summary=prose or f"Changed {', '.join(written)}.",
            cost_usd=None,
            usage=usage,
            duration_s=duration_s,
            raw=raw,
        )

    async def _converse(self, messages: list[dict[str, str]]) -> _Turn:
        """One completion, plus up to `format_retries` more when an edit reply has no file."""
        extra: list[dict[str, str]] = []
        usage: TokenUsage | None = None
        retries = self.format_retries if self.edits else 0
        for attempt in range(retries + 1):
            response = await asyncio.to_thread(self._post, [*messages, *extra])
            reply, finish_reason = _reply(response)
            step = _usage(response)
            usage = step if usage is None else (usage + step if step else usage)
            done = not self.edits or finish_reason == "length" or attempt == retries
            if done or parse_file_blocks(reply)[0]:
                model = response.get("model")
                return _Turn(
                    reply=reply,
                    finish_reason=finish_reason,
                    usage=usage,
                    model=model if isinstance(model, str) else None,
                    retries=attempt,
                )
            extra += [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": FORMAT_RETRY},
            ]
        raise AssertionError("unreachable")  # the last attempt always returns

    def _post(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": False}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if self.max_tokens is not None:
            body["max_tokens"] = self.max_tokens
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as resp:
                text = resp.read().decode(errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace").strip()
            raise AdapterError(
                f"{self.base_url} answered HTTP {exc.code} for model {self.model}: {detail[-1000:]}"
            ) from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AdapterError(
                f"could not reach {self.base_url} ({reason}). Is the server running "
                "(e.g. `ollama serve`) and is openai.base_url right?"
            ) from None
        try:
            payload: Any = json.loads(text)
        except json.JSONDecodeError:
            raise AdapterError(f"{self.base_url} returned non-JSON: {text[:500]}") from None
        if not isinstance(payload, dict):
            raise AdapterError(f"{self.base_url} returned unexpected JSON: {text[:500]}")
        return cast(dict[str, Any], payload)


def _reply(response: dict[str, Any]) -> tuple[str, str | None]:
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise AdapterError(f"response has no choices: {str(response)[:500]}")
    choice = cast(dict[str, Any], choices[0])
    message = choice.get("message")
    content = cast(dict[str, Any], message).get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise AdapterError(f"response has no message content: {str(response)[:500]}")
    finish = choice.get("finish_reason")
    return _THINK.sub("", content).strip(), finish if isinstance(finish, str) else None


def _usage(response: dict[str, Any]) -> TokenUsage | None:
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return None
    usage = cast(dict[str, Any], usage)
    details = usage.get("prompt_tokens_details")
    cached = cast(dict[str, Any], details).get("cached_tokens") if isinstance(details, dict) else 0

    def count(value: Any) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    return TokenUsage(
        input_tokens=count(usage.get("prompt_tokens")),
        cached_input_tokens=count(cached),
        output_tokens=count(usage.get("completion_tokens")),
    )


def _list_files(workdir: Path) -> list[str]:
    """Tracked and untracked-but-not-ignored files; a directory walk outside git."""
    proc = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=workdir,
        capture_output=True,
        check=False,
    )
    if proc.returncode == 0:
        names = {n for n in proc.stdout.decode(errors="replace").split("\0") if n}
        return sorted(n for n in names if not (set(PurePosixPath(n).parts) & _SKIP_DIRS))
    found: list[str] = []
    for path in workdir.rglob("*"):
        rel = path.relative_to(workdir)
        if path.is_file() and not (set(rel.parts) & _SKIP_DIRS):
            found.append(rel.as_posix())
    return sorted(found)


def _fence_for(content: str) -> str:
    longest = max((len(m.group()) for m in _BACKTICK_RUN.finditer(content)), default=0)
    return "`" * max(3, longest + 1)


def render_snapshot(workdir: Path) -> str:
    """The working tree's text files as <File> blocks, in the format replies use."""
    parts: list[str] = []
    omitted: list[str] = []
    for name in _list_files(workdir):
        path = workdir / name
        if path.is_symlink() or not path.is_file():
            continue
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            omitted.append(f"{name} ({size:,} bytes)")
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue  # binary
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if content and not content.endswith("\n"):
            content += "\n"
        fence = _fence_for(content)
        parts.append(f"<File>{name}</File>\n{fence}\n{content}{fence}")
    if not parts and not omitted:
        return ""
    text = "## Repository files\n\n" + "\n\n".join(parts)
    if omitted:
        text += "\n\nToo large to show: " + ", ".join(omitted)
    return text


def _safe_path(raw: str) -> PurePosixPath | None:
    raw = raw.strip().strip("`").strip()
    if raw.startswith("./"):
        raw = raw[2:]
    posix = PurePosixPath(raw)
    if not raw or "\\" in raw or posix.is_absolute() or ".." in posix.parts:
        return None
    if ".git" in posix.parts or posix.name in ("", "."):
        return None
    return posix


def parse_file_blocks(text: str) -> tuple[dict[str, str], list[str], str]:
    """(path -> new contents, reasons for rejected blocks, the reply's prose).

    Tags are read in order, each with the first code block after it, and the scan
    resumes after that block, so a tag inside a file's contents is never taken for one.
    """
    files: dict[str, str] = {}
    rejected: list[str] = []
    prose: list[str] = []
    pos = 0
    while (tag := _FILE_TAG.search(text, pos)) is not None:
        prose.append(text[pos : tag.start()])
        name = tag.group(1).strip()
        block = _CODE_BLOCK.search(text, tag.end())
        next_tag = _FILE_TAG.search(text, tag.end())
        if block is None or (next_tag is not None and next_tag.start() < block.start()):
            rejected.append(f"{name}: no code block after the tag")
            pos = tag.end()
            continue
        path = _safe_path(name)
        if path is None:
            rejected.append(f"{name}: not a relative path inside the repository")
        else:
            files[str(path)] = block.group("body")  # a later block for the same path wins
        pos = block.end()
    prose.append(text[pos:])
    return files, rejected, re.sub(r"\n{3,}", "\n\n", "".join(prose)).strip()


def write_files(workdir: Path, files: dict[str, str], rejected: list[str]) -> list[str]:
    """Write `files` under `workdir`; paths that resolve outside it go to `rejected`."""
    root = workdir.resolve()
    written: list[str] = []
    for name, content in files.items():
        target = (root / name).resolve()
        if not target.is_relative_to(root) or target == root:
            rejected.append(f"{name}: resolves outside the repository")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="")
        written.append(name)
    return written


def api_key_from_env(variable: str | None) -> str | None:
    """The API key named by `openai.api_key_env`, which must then be set."""
    if not variable:
        return None
    value = os.environ.get(variable)
    if not value:
        raise AdapterError(f"openai.api_key_env names {variable}, but it is not set")
    return value
