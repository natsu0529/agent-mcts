"""OpenAI-compatible adapter tests run against an in-process fake server: no network."""

import asyncio
import contextlib
import json
import subprocess
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from agent_mcts.adapters.base import AdapterError, AdapterTimeout
from agent_mcts.adapters.openai_compat import (
    FORMAT_REMINDER,
    FORMAT_RETRY,
    OpenAICompatAdapter,
    api_key_from_env,
    parse_file_blocks,
    render_snapshot,
)


class FakeServer:
    """Answers /chat/completions with queued replies and records each request."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.replies: list[str] = []
        self.finish_reason = "stop"
        self.status = 200
        self.delay_s = 0.0
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers["Content-Length"])
                server.requests.append(json.loads(self.rfile.read(length)))
                server.headers.append(dict(self.headers))
                time.sleep(server.delay_s)
                if server.status != 200:
                    body = b'{"error": "model not found"}'
                else:
                    content = server.replies.pop(0) if server.replies else "ok"
                    body = json.dumps(
                        {
                            "model": "fake-coder",
                            "choices": [
                                {
                                    "message": {"role": "assistant", "content": content},
                                    "finish_reason": server.finish_reason,
                                }
                            ],
                            "usage": {"prompt_tokens": 120, "completion_tokens": 30},
                        }
                    ).encode()
                self.send_response(server.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def user_message(self, index: int = -1) -> str:
        return self.requests[index]["messages"][-1]["content"]


@pytest.fixture
def server() -> Iterator[FakeServer]:
    fake = FakeServer()
    thread = threading.Thread(target=fake.httpd.serve_forever, daemon=True)
    thread.start()
    yield fake
    fake.httpd.shutdown()
    fake.httpd.server_close()


def adapter(server: FakeServer, **kwargs: Any) -> OpenAICompatAdapter:
    return OpenAICompatAdapter(model="fake-coder", base_url=server.base_url, **kwargs)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


EDIT_REPLY = """\
I rewrote the greeting.

<File>app.py</File>
```python
print('hello')
```

<File>pkg/new.py</File>
```python
X = 1
```

Summary: changed the greeting and added a module."""


def test_writes_the_files_in_the_reply(server: FakeServer, repo: Path) -> None:
    server.replies.append(EDIT_REPLY)
    result = run(adapter(server).run_episode("Make it say hello.", repo))

    assert (repo / "app.py").read_text() == "print('hello')\n"
    assert (repo / "pkg" / "new.py").read_text() == "X = 1\n"
    assert not result.is_error
    assert result.cost_usd is None
    assert result.usage is not None and result.usage.input_tokens == 120
    assert result.usage.output_tokens == 30
    assert result.raw["files"] == ["app.py", "pkg/new.py"]
    assert "Summary: changed the greeting" in result.summary
    assert "print(" not in result.summary


def test_request_carries_model_files_and_task(server: FakeServer, repo: Path) -> None:
    server.replies.append(EDIT_REPLY)
    run(adapter(server, temperature=0.2, max_tokens=512).run_episode("THE TASK", repo))

    request = server.requests[0]
    assert request["model"] == "fake-coder"
    assert request["temperature"] == 0.2
    assert request["max_tokens"] == 512
    assert request["messages"][0]["role"] == "system"
    assert "<File>" in request["messages"][0]["content"]
    user = server.user_message()
    assert "<File>app.py</File>" in user and "print('hi')" in user
    assert "THE TASK" in user
    assert user.endswith(FORMAT_REMINDER)  # small models follow the end best


def test_api_key_is_sent_as_bearer(server: FakeServer, repo: Path) -> None:
    server.replies.append(EDIT_REPLY)
    run(adapter(server, api_key="sk-test").run_episode("task", repo))
    assert server.headers[0]["Authorization"] == "Bearer sk-test"


def test_fenced_content_inside_a_file_survives(server: FakeServer, repo: Path) -> None:
    readme = "# Doc\n\n```sh\nmake test\n```\n"
    server.replies.append(f"<File>README.md</File>\n````markdown\n{readme}````\n")
    result = run(adapter(server).run_episode("Document it.", repo))
    assert not result.is_error
    assert (repo / "README.md").read_text() == readme


def test_paths_outside_the_repository_are_rejected(server: FakeServer, repo: Path) -> None:
    outside = repo.parent / "evil.py"
    server.replies.append(
        "<File>../evil.py</File>\n```\nx\n```\n"
        "<File>/tmp/abs.py</File>\n```\nx\n```\n"
        "<File>.git/config</File>\n```\nx\n```\n"
        "<File>app.py</File>\n```\nprint('ok')\n```\n"
    )
    result = run(adapter(server).run_episode("task", repo))
    assert not outside.exists()
    assert (repo / "app.py").read_text() == "print('ok')\n"
    assert result.raw["files"] == ["app.py"]
    assert len(result.raw["rejected"]) == 3


def test_symlinked_directory_cannot_escape(server: FakeServer, repo: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repo / "link").symlink_to(elsewhere, target_is_directory=True)
    server.replies.append("<File>link/x.py</File>\n```\nx\n```\n")
    result = run(adapter(server).run_episode("task", repo))
    assert not (elsewhere / "x.py").exists()
    assert result.is_error


def test_reply_without_files_is_a_failed_episode(server: FakeServer, repo: Path) -> None:
    server.replies.append("I think you should change app.py to print hello.")
    result = run(adapter(server, format_retries=0).run_episode("task", repo))
    assert result.is_error
    assert "changed no file" in result.summary
    assert (repo / "app.py").read_text() == "print('hi')\n"


def test_truncated_reply_writes_nothing(server: FakeServer, repo: Path) -> None:
    server.finish_reason = "length"
    server.replies.append("<File>app.py</File>\n```python\nprint('hel")
    result = run(adapter(server).run_episode("task", repo))
    assert result.is_error
    assert "cut off" in result.summary
    assert (repo / "app.py").read_text() == "print('hi')\n"


def test_think_blocks_are_dropped(server: FakeServer, repo: Path) -> None:
    server.replies.append("<think>maybe <File>app.py</File>\n```\nbad\n```\n</think>" + EDIT_REPLY)
    run(adapter(server).run_episode("task", repo))
    assert (repo / "app.py").read_text() == "print('hello')\n"


def test_read_only_mode_returns_the_reply_and_writes_nothing(
    server: FakeServer, repo: Path
) -> None:
    server.replies.append(EDIT_REPLY)
    result = run(adapter(server, edits=False).run_episode("Write tests.", repo))
    assert result.summary == EDIT_REPLY
    assert not result.is_error
    assert (repo / "app.py").read_text() == "print('hi')\n"
    assert "<File>" not in server.requests[0]["messages"][0]["content"]


def test_read_only_in_an_empty_directory_sends_only_the_prompt(
    server: FakeServer, tmp_path: Path
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=scratch, check=True)
    run(adapter(server, edits=False).run_episode("Score this diff.", scratch))
    assert server.user_message() == "Score this diff."


def test_fork_extends_a_copy_of_the_parent_history(server: FakeServer, repo: Path) -> None:
    agent = adapter(server)
    server.replies += [EDIT_REPLY, "<File>app.py</File>\n```\nA\n```\n", "B-reply"]
    parent = run(agent.run_episode("root task", repo))
    run(agent.run_episode("revise A", repo, resume_session=parent.session_id))
    run(agent.run_episode("revise B", repo, resume_session=parent.session_id))

    first, second = server.requests[1]["messages"], server.requests[2]["messages"]
    assert [m["role"] for m in first] == ["system", "user", "assistant", "user"]
    assert first[1]["content"] == "root task"  # the history keeps no file snapshot
    assert first[2]["content"] == EDIT_REPLY
    # The second fork sees the parent, not its sibling.
    assert [m["content"] for m in second[1:3]] == ["root task", EDIT_REPLY]
    assert "revise A" not in json.dumps(second)
    # Every turn carries the current files: the first fork wrote "A".
    assert "<File>app.py</File>\n```\nA\n```" in second[-1]["content"]


def test_unknown_session_starts_fresh_with_a_note(server: FakeServer, repo: Path) -> None:
    server.replies.append(EDIT_REPLY)
    run(adapter(server).run_episode("revise", repo, resume_session="from-another-process"))
    messages = server.requests[0]["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert "parent attempt's changes" in messages[1]["content"]


def test_http_error_raises(server: FakeServer, repo: Path) -> None:
    server.status = 404
    with pytest.raises(AdapterError, match=r"HTTP 404.*model not found"):
        run(adapter(server).run_episode("task", repo))


def test_unreachable_server_raises_with_a_hint(repo: Path) -> None:
    agent = OpenAICompatAdapter(model="m", base_url="http://127.0.0.1:9/v1", timeout_s=5)
    with pytest.raises(AdapterError, match="could not reach"):
        run(agent.run_episode("task", repo))


def test_timeout_raises_with_cost_known(server: FakeServer, repo: Path) -> None:
    server.delay_s = 2.0
    with pytest.raises(AdapterTimeout) as info:
        run(adapter(server, timeout_s=0.3).run_episode("task", repo))
    assert info.value.cost_known  # nothing billed, so the search may go on


def test_too_many_characters_fail_before_sending(server: FakeServer, repo: Path) -> None:
    (repo / "big.py").write_text("x = 1\n" * 200)
    with pytest.raises(AdapterError, match="max_context_chars"):
        run(adapter(server, max_context_chars=500).run_episode("task", repo))
    assert server.requests == []


def test_model_is_required() -> None:
    with pytest.raises(AdapterError, match="needs a model"):
        OpenAICompatAdapter(model=None)


def test_backend_metadata(server: FakeServer) -> None:
    agent = adapter(server)
    assert agent.name == "openai"
    assert agent.reports_cost is False


def test_snapshot_skips_binary_large_and_ignored_files(repo: Path) -> None:
    (repo / ".gitignore").write_text("secret.txt\n")
    (repo / "secret.txt").write_text("ignored\n")
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02")
    (repo / "huge.lock").write_text("a" * 60_000)
    snapshot = render_snapshot(repo)
    assert "<File>app.py</File>" in snapshot
    assert "<File>secret.txt</File>" not in snapshot
    assert "blob.bin" not in snapshot
    assert "<File>huge.lock</File>" not in snapshot
    assert "Too large to show: huge.lock" in snapshot


def test_snapshot_uses_a_longer_fence_for_fenced_content(repo: Path) -> None:
    (repo / "doc.md").write_text("```\ncode\n```\n")
    snapshot = render_snapshot(repo)
    assert "<File>doc.md</File>\n````\n```\ncode\n```\n````" in snapshot
    files, _, _ = parse_file_blocks(snapshot)
    assert files["doc.md"] == "```\ncode\n```\n"


def test_parse_skips_a_tag_without_a_block() -> None:
    files, rejected, _ = parse_file_blocks("<File>a.py</File>\n<File>b.py</File>\n```\nB\n```\n")
    assert files == {"b.py": "B\n"}
    assert rejected == ["a.py: no code block after the tag"]


def test_api_key_env_must_be_set(monkeypatch: pytest.MonkeyPatch) -> None:
    assert api_key_from_env(None) is None
    monkeypatch.setenv("MY_KEY", "k")
    assert api_key_from_env("MY_KEY") == "k"
    monkeypatch.delenv("MY_KEY")
    with pytest.raises(AdapterError, match="MY_KEY"):
        api_key_from_env("MY_KEY")


def test_a_reply_without_files_gets_one_follow_up(server: FakeServer, repo: Path) -> None:
    server.replies += ["My plan: fix the greeting.", EDIT_REPLY]
    result = run(adapter(server).run_episode("task", repo))

    assert not result.is_error
    assert (repo / "app.py").read_text() == "print('hello')\n"
    assert result.raw["format_retries"] == 1
    assert result.usage is not None and result.usage.input_tokens == 240  # both calls
    follow_up = server.requests[1]["messages"]
    assert [m["role"] for m in follow_up[-2:]] == ["assistant", "user"]
    assert follow_up[-2]["content"] == "My plan: fix the greeting."
    assert follow_up[-1]["content"] == FORMAT_RETRY


def test_follow_ups_are_bounded(server: FakeServer, repo: Path) -> None:
    server.replies += ["plan", "still a plan", "never asked"]
    result = run(adapter(server, format_retries=1).run_episode("task", repo))
    assert result.is_error
    assert len(server.requests) == 2
    assert result.raw["format_retries"] == 1


def test_the_session_keeps_only_the_reply_that_counted(server: FakeServer, repo: Path) -> None:
    agent = adapter(server)
    server.replies += ["a plan", EDIT_REPLY, "<File>app.py</File>\n```\nB\n```\n"]
    parent = run(agent.run_episode("root task", repo))
    run(agent.run_episode("revise", repo, resume_session=parent.session_id))
    history = [m["content"] for m in server.requests[2]["messages"][1:3]]
    assert history == ["root task", EDIT_REPLY]


def test_read_only_mode_never_follows_up(server: FakeServer, repo: Path) -> None:
    server.replies.append("no files here")
    run(adapter(server, edits=False).run_episode("Score it.", repo))
    assert len(server.requests) == 1


def test_parse_accepts_a_tag_missing_its_bracket() -> None:
    files, rejected, _ = parse_file_blocks("```File>app.py</File>\n```\nX = 1\n```\n")
    assert files == {"app.py": "X = 1\n"}
    assert rejected == []


def test_a_truncated_read_only_reply_names_the_cap(server: FakeServer, repo: Path) -> None:
    server.finish_reason = "length"
    server.replies.append("```python\ndef test_a():\n    assert parse('")
    result = run(adapter(server, edits=False, max_tokens=64).run_episode("Write tests.", repo))
    assert result.is_error
    assert "max_tokens=64" in result.summary
    assert "not used" in result.summary
    assert server.requests[0]["max_tokens"] == 64
