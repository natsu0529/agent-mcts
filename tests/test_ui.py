"""The viewer (`agent-mcts ui`): reading runs and journals, and the server's checks."""

import asyncio
import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_mcts.adapters.base import EpisodeResult
from agent_mcts.core import journal
from agent_mcts.core.engine import SearchConfig, SearchEngine
from agent_mcts.core.model import Node, NodeStatus, RunMeta, Tree
from agent_mcts.core.value import Evaluation
from agent_mcts.core.worktree import WorktreeManager
from agent_mcts.ui import runs
from agent_mcts.ui.server import ViewerConfig, allowed_hosts, make_server


class Backend:
    name = "fake"
    reports_cost = True

    def __init__(self) -> None:
        self.calls = 0

    async def run_episode(
        self, prompt: str, workdir: Path, *, resume_session: str | None = None
    ) -> EpisodeResult:
        self.calls += 1
        (workdir / "app.py").write_text(f"print('attempt {self.calls}')\n")
        return EpisodeResult(session_id=f"s{self.calls}", summary="tried", cost_usd=0.01)


class Scripted:
    def __init__(self, scores: list[float]) -> None:
        self.scores = list(scores)

    async def evaluate(self, workdir: Path) -> Evaluation:
        return Evaluation(score=self.scores.pop(0))


def finished_run(repo: Path, run_id: str = "20261202-120000") -> Tree:
    """A real search over `repo`: two first attempts and two revisions, on branches."""
    from agent_mcts import project

    tree = Tree(
        RunMeta(
            run_id=run_id,
            task="make it print hello",
            repo_root=str(repo),
            base_commit=project.head_commit(repo),
            config={"model": "m", "timeout_s": 60, "search": {"max_nodes": 4}},
        )
    )
    engine = SearchEngine(
        tree=tree,
        adapter=Backend(),
        value_fn=Scripted([0.0, 0.4, 0.9, 0.5, 0.6]),
        worktrees=WorktreeManager(repo, run_id),
        journal_path=runs.journal_path(repo, run_id),
        config=SearchConfig(max_nodes=4, root_width=2),
    )
    asyncio.run(engine.run())
    engine.worktrees.cleanup()
    return tree


# --- reading runs ------------------------------------------------------------------------


def test_lists_runs_newest_first(repo: Path) -> None:
    finished_run(repo, "20261201-090000")
    finished_run(repo, "20261202-090000")
    rows = runs.list_runs(repo)
    assert [r["run_id"] for r in rows] == ["20261202-090000", "20261201-090000"]
    assert rows[0]["state"] == "done"
    assert rows[0]["attempts"] == 4
    assert rows[0]["best_reward"] == 0.9
    assert rows[0]["model"] == "m"


def test_a_damaged_journal_is_listed_with_its_error(repo: Path) -> None:
    path = runs.journal_path(repo, "20261202-000000")
    path.parent.mkdir(parents=True)
    path.write_text('{"kind": "node", "id": "n0"}\n')
    [row] = runs.list_runs(repo)
    assert "error" in row


def test_describe_and_diff(repo: Path) -> None:
    tree = finished_run(repo)
    described = runs.describe(repo, tree.meta.run_id)
    assert described["best_id"] == tree.best().id  # type: ignore[union-attr]
    assert {n["id"] for n in described["nodes"]} == set(tree.nodes)

    best = described["best_id"]
    result = runs.diff(repo, tree.meta.run_id, best)
    assert "-print('hi')" in result["diff"]
    assert "attempt" in result["diff"]
    assert "1 file changed" in result["stat"]


def test_diff_against_the_parent_of_a_revision(repo: Path) -> None:
    tree = finished_run(repo)
    revision = next(n for n in tree.nodes.values() if len(tree.path(n.id)) == 3)
    result = runs.diff(repo, tree.meta.run_id, revision.id, against="parent")
    assert result["against"] == "parent"
    assert "-print('attempt" in result["diff"]


@pytest.mark.parametrize("bad", ["../x", "-rf", "", "a/b", "x" * 200])
def test_bad_run_ids_are_refused(repo: Path, bad: str) -> None:
    with pytest.raises(KeyError):
        runs.journal_path(repo, bad)


def test_bad_node_ids_are_refused(repo: Path) -> None:
    tree = finished_run(repo)
    with pytest.raises(KeyError):
        runs.diff(repo, tree.meta.run_id, "--output=/tmp/x")


def test_run_state() -> None:
    tree = Tree(RunMeta(run_id="r", task="t", repo_root="/x", config={"timeout_s": 100}))
    tree.add(Node(id="n0", status=NodeStatus.EVALUATED, reward=0.0))
    assert runs.run_state(tree, 0.0, now=10_000.0) == "done"
    tree.add(Node(id="n1", parent_id="n0", status=NodeStatus.RUNNING))
    assert runs.run_state(tree, 1_000.0, now=1_100.0) == "running"
    assert runs.run_state(tree, 1_000.0, now=1_500.0) == "interrupted"


# --- the journal tailer ------------------------------------------------------------------


def test_tail_returns_each_record_once(tmp_path: Path) -> None:
    path = tmp_path / "tree.jsonl"
    tail = runs.JournalTail(path)
    assert tail.read_new() == []  # no file yet
    path.write_text('{"kind": "meta"}\n{"kind": "node", "id": "n0"}\n')
    assert [r["kind"] for r in tail.read_new()] == ["meta", "node"]
    assert tail.read_new() == []
    with path.open("a") as f:
        f.write('{"kind": "node", "id": "n1"}\n')
    assert tail.read_new() == [{"kind": "node", "id": "n1"}]


def test_tail_holds_back_a_line_still_being_written(tmp_path: Path) -> None:
    path = tmp_path / "tree.jsonl"
    path.write_text('{"kind": "node", "id": "n0"}\n{"kind": "no')
    tail = runs.JournalTail(path)
    assert [r["id"] for r in tail.read_new()] == ["n0"]
    with path.open("a") as f:
        f.write('de", "id": "n1"}\n')
    assert tail.read_new() == [{"kind": "node", "id": "n1"}]


def test_tail_starts_over_when_the_file_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "tree.jsonl"
    path.write_text('{"kind": "meta", "x": "long enough to be longer"}\n')
    tail = runs.JournalTail(path)
    tail.read_new()
    path.write_text('{"kind": "meta"}\n')
    assert tail.read_new() == [{"kind": "meta"}]


def test_tail_skips_lines_that_are_not_json(tmp_path: Path) -> None:
    path = tmp_path / "tree.jsonl"
    path.write_text('garbage\n{"kind": "meta"}\n')
    assert runs.JournalTail(path).read_new() == [{"kind": "meta"}]


# --- the server --------------------------------------------------------------------------


@pytest.fixture
def server(repo: Path) -> Iterator[ViewerConfig]:
    config = ViewerConfig(repo=repo, host="127.0.0.1", port=0)
    httpd = make_server(config)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield config
    finally:
        httpd.shutdown()
        httpd.server_close()


def get(
    config: ViewerConfig, path: str, *, host: str | None = None, cookie: bool = True
) -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection("127.0.0.1", config.port, timeout=5)
    headers = {"Host": host or f"127.0.0.1:{config.port}"}
    if cookie:
        headers["Cookie"] = f"{config.cookie_name}={config.token}"
    conn.request("GET", path, headers=headers)
    return conn.getresponse()


def test_requests_without_the_token_are_refused(server: ViewerConfig) -> None:
    assert get(server, "/api/runs", cookie=False).status == 403
    assert get(server, "/api/runs?token=wrong", cookie=False).status == 403


def test_a_wrong_cookie_is_refused(server: ViewerConfig) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    conn.request(
        "GET",
        "/api/runs",
        headers={"Host": f"127.0.0.1:{server.port}", "Cookie": f"{server.cookie_name}=nope"},
    )
    assert conn.getresponse().status == 403


def test_the_token_in_the_url_becomes_a_cookie(server: ViewerConfig) -> None:
    response = get(server, f"/?token={server.token}", cookie=False)
    assert response.status == 303
    assert response.getheader("Location") == "/"
    cookie = response.getheader("Set-Cookie") or ""
    assert cookie.startswith(f"{server.cookie_name}={server.token}")
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie


@pytest.mark.parametrize("host", ["evil.example:80", "attacker.test", ""])
def test_other_host_headers_are_refused(server: ViewerConfig, host: str) -> None:
    # DNS rebinding: the token alone would not stop a page that already holds the cookie.
    assert get(server, "/api/runs", host=host or "none").status == 403


def test_loopback_names_are_accepted(server: ViewerConfig) -> None:
    for name in ("127.0.0.1", "localhost"):
        assert get(server, "/api/runs", host=f"{name}:{server.port}").status == 200


def test_allowed_hosts() -> None:
    assert allowed_hosts("127.0.0.1", 8765) == frozenset(
        {"127.0.0.1:8765", "localhost:8765", "[::1]:8765"}
    )
    assert allowed_hosts("192.168.1.5", 80) == frozenset({"192.168.1.5:80"})
    assert allowed_hosts("0.0.0.0", 80) is None


def test_serves_the_page_and_the_api(server: ViewerConfig, repo: Path) -> None:
    tree = finished_run(repo)
    page = get(server, "/")
    assert page.status == 200
    assert b"/static/app.js" in page.read()
    assert "default-src 'none'" in (page.getheader("Content-Security-Policy") or "")
    assert get(server, "/static/app.js").status == 200
    assert get(server, "/static/../server.py").status == 404

    listed = json.loads(get(server, "/api/runs").read())
    assert listed[0]["run_id"] == tree.meta.run_id
    run = json.loads(get(server, f"/api/runs/{tree.meta.run_id}").read())
    best = run["best_id"]
    diff = json.loads(get(server, f"/api/runs/{tree.meta.run_id}/nodes/{best}/diff").read())
    assert "attempt" in diff["diff"]
    assert get(server, "/api/runs/nope").status == 404
    assert get(server, f"/api/runs/{tree.meta.run_id}/nodes/n99/diff").status == 404


def test_events_stream_new_journal_records(server: ViewerConfig, repo: Path) -> None:
    tree = finished_run(repo)
    path = runs.journal_path(repo, tree.meta.run_id)
    response = get(server, f"/api/runs/{tree.meta.run_id}/events")
    assert response.status == 200
    assert response.getheader("Content-Type") == "text/event-stream"
    journal.append_node(path, Node(id="n9", parent_id="n0", status=NodeStatus.RUNNING))
    line = response.fp.readline()
    assert line.startswith(b"data: ")
    record = json.loads(line[len(b"data: ") :])
    assert (record["kind"], record["id"]) == ("node", "n9")
    response.close()


# --- the command ---------------------------------------------------------------------------


@pytest.mark.parametrize(("host", "warned"), [("127.0.0.1", False), ("0.0.0.0", True)])
def test_the_command_serves_this_repository(
    repo: Path, monkeypatch: pytest.MonkeyPatch, host: str, warned: bool
) -> None:
    from typer.testing import CliRunner

    from agent_mcts import cli
    from agent_mcts import ui as viewer

    calls: list[dict[str, object]] = []

    def fake_serve(path: Path, **options: object) -> None:
        calls.append({"repo": path, **options})

    monkeypatch.setattr(viewer, "serve", fake_serve)
    monkeypatch.chdir(repo)
    result = CliRunner().invoke(cli.app, ["ui", "--no-browser", "--host", host])
    assert result.exit_code == 0, result.output
    [call] = calls
    assert Path(str(call["repo"])).resolve() == repo.resolve()
    assert call["host"] == host and call["open_browser"] is False
    assert ("warning" in result.output) is warned
