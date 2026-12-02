"""What the viewer reads: the runs of a repository, their journals, and node diffs.

Everything here reads `.agent-mcts/runs/<run>/tree.jsonl` and the node branches. It
never writes. A journal that is still being appended to is fine to read: `load` sees a
prefix of the records, and `JournalTail` holds back a line until its newline arrives.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, cast

from agent_mcts.core import journal
from agent_mcts.core.model import Node, NodeStatus, Tree

# Run ids are timestamps and node ids are `n<k>`; anything else in a URL is refused
# before it reaches the filesystem or git.
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
NODE_ID = re.compile(r"^n[0-9]{1,6}$")

# Without a heartbeat in the journal, an attempt still marked running is taken to be
# live for this long after the journal last changed, on top of the run's own timeout.
_GRACE_S = 300.0
_DIFF_LIMIT = 400_000  # characters of diff sent to the page


def runs_dir(repo: Path) -> Path:
    return repo / ".agent-mcts" / "runs"


def journal_path(repo: Path, run_id: str) -> Path:
    if not RUN_ID.match(run_id):
        raise KeyError(run_id)
    return runs_dir(repo) / run_id / "tree.jsonl"


def run_state(tree: Tree, journal_mtime: float, *, now: float | None = None) -> str:
    """`running`, `interrupted` (attempts left in flight by a process that is gone) or `done`.

    The journal has no end record, so a run whose attempts are all settled reads as done,
    including one stopped with Ctrl-C between attempts.
    """
    in_flight = any(
        n.status in (NodeStatus.PENDING, NodeStatus.RUNNING) for n in tree.nodes.values()
    )
    if not in_flight:
        return "done"
    timeout = tree.meta.config.get("timeout_s")
    limit = (float(timeout) if isinstance(timeout, int | float) else 1800.0) + _GRACE_S
    age = (time.time() if now is None else now) - journal_mtime
    return "running" if age <= limit else "interrupted"


def _attempts(tree: Tree) -> list[Node]:
    return [n for n in tree.nodes.values() if n.parent_id is not None]


def summarize(repo: Path, run_id: str) -> dict[str, Any]:
    """One row of the runs list."""
    path = journal_path(repo, run_id)
    tree = journal.load(path)
    mtime = path.stat().st_mtime
    best = tree.best()
    config = tree.meta.config
    search: dict[str, Any] = config.get("search") or {}
    return {
        "run_id": run_id,
        "task": tree.meta.task,
        "agent": tree.meta.agent,
        "model": config.get("model"),
        "state": run_state(tree, mtime),
        "attempts": len(_attempts(tree)),
        "max_nodes": search.get("max_nodes"),
        "best_id": best.id if best is not None else None,
        "best_reward": best.reward if best is not None else None,
        "created_at": tree.meta.created_at.isoformat(),
        "updated_at": mtime,
    }


def list_runs(repo: Path) -> list[dict[str, Any]]:
    """Every run with a readable journal, newest first."""
    base = runs_dir(repo)
    if not base.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for entry in sorted(base.iterdir(), key=lambda d: d.name, reverse=True):
        if not RUN_ID.match(entry.name) or not (entry / "tree.jsonl").is_file():
            continue
        try:
            rows.append(summarize(repo, entry.name))
        except (ValueError, OSError) as exc:  # a damaged journal is listed, not fatal
            rows.append({"run_id": entry.name, "error": str(exc)})
    return rows


def describe(repo: Path, run_id: str) -> dict[str, Any]:
    """A whole run: its metadata, every node, the selection, and which node is offered."""
    path = journal_path(repo, run_id)
    if not path.is_file():
        raise KeyError(run_id)
    tree = journal.load(path)
    best = tree.best()
    selection = tree.selection.model_dump(mode="json") if tree.selection else None
    return {
        "meta": tree.meta.model_dump(mode="json"),
        "state": run_state(tree, path.stat().st_mtime),
        "nodes": [
            {**n.model_dump(mode="json"), "q": n.q, "depth": len(tree.path(n.id)) - 1}
            for n in tree.nodes.values()
        ],
        "selection": selection,
        "best_id": best.id if best is not None else None,
        "baseline_outscored": tree.baseline_outscored(),
    }


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False, errors="replace"
    )
    if proc.returncode != 0:
        raise LookupError(proc.stderr.strip() or f"git {args[0]} failed")
    return proc.stdout


def _ref(node: Node) -> str:
    branch = node.branch
    if not branch or branch.startswith("-"):
        raise LookupError(f"node {node.id} has no snapshot branch")
    return branch


def diff(repo: Path, run_id: str, node_id: str, *, against: str = "base") -> dict[str, Any]:
    """The node's changes, against the commit the run started from or against its parent."""
    if not NODE_ID.match(node_id):
        raise KeyError(node_id)
    tree = journal.load(journal_path(repo, run_id))
    node = tree.nodes.get(node_id)
    if node is None:
        raise KeyError(node_id)
    if against == "parent" and node.parent_id is not None:
        parent = tree.nodes[node.parent_id]
        old = _ref(parent) if parent.parent_id is not None else tree.meta.base_commit
    else:
        old = tree.meta.base_commit
    if not old or old.startswith("-"):
        raise LookupError("the run did not record the commit it started from")
    new = _ref(node)
    work = Path(tree.meta.repo_root) if Path(tree.meta.repo_root).is_dir() else repo
    text = _git(work, "diff", "--no-color", "--no-ext-diff", old, new, "--")
    stat = _git(work, "diff", "--no-color", "--shortstat", old, new, "--").strip()
    truncated = len(text) > _DIFF_LIMIT
    return {
        "node_id": node_id,
        "against": "parent" if against == "parent" and node.parent_id else "base",
        "stat": stat,
        "diff": text[:_DIFF_LIMIT],
        "truncated": truncated,
    }


class JournalTail:
    """Reads the records appended to a journal since the last call.

    A line without its newline yet is a write in progress; it is left for the next call.
    """

    def __init__(self, path: Path, *, offset: int = 0) -> None:
        self.path = path
        self.offset = offset

    def read_new(self) -> list[dict[str, Any]]:
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return []
        if size < self.offset:  # replaced by a shorter file: start over
            self.offset = 0
        if size == self.offset:
            return []
        with self.path.open("rb") as f:
            f.seek(self.offset)
            chunk = f.read(size - self.offset)
        end = chunk.rfind(b"\n")
        if end < 0:
            return []
        self.offset += end + 1
        records: list[dict[str, Any]] = []
        for line in chunk[: end + 1].splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(cast(dict[str, Any], record))
        return records
