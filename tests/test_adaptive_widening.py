"""Adaptive widening (`widen = "adaptive"`): a bandit between first attempts and revisions.

As in test_search_policy, most cases build a tree by hand and ask the engine what it
would expand next; the choice is a function of the tree.
"""

import asyncio
from pathlib import Path

from agent_mcts.adapters.base import EpisodeResult
from agent_mcts.core import journal
from agent_mcts.core.engine import SearchConfig, SearchEngine
from agent_mcts.core.model import Expansion, Node, NodeStatus, RunMeta, Tree
from agent_mcts.core.value import Evaluation
from agent_mcts.core.worktree import WorktreeManager


class Backend:
    name = "fake"
    reports_cost = True

    def __init__(self) -> None:
        self.calls = 0

    async def run_episode(
        self, prompt: str, workdir: Path, *, resume_session: str | None = None
    ) -> EpisodeResult:
        self.calls += 1
        (workdir / f"attempt_{self.calls}.txt").write_text("work\n")
        return EpisodeResult(session_id=f"s{self.calls}", summary="tried", cost_usd=0.01)


class Scripted:
    def __init__(self, scores: list[float]) -> None:
        self.scores = list(scores)

    async def evaluate(self, workdir: Path) -> Evaluation:
        return Evaluation(score=self.scores.pop(0))


def engine_for(repo: Path, tree: Tree, config: SearchConfig, scores: list[float]) -> SearchEngine:
    return SearchEngine(
        tree=tree,
        adapter=Backend(),
        value_fn=Scripted(scores),
        worktrees=WorktreeManager(repo, tree.meta.run_id),
        journal_path=repo / ".agent-mcts" / "runs" / tree.meta.run_id / "tree.jsonl",
        config=config,
    )


def scored(node_id: str, parent: str | None, reward: float) -> Node:
    return Node(
        id=node_id,
        parent_id=parent,
        status=NodeStatus.EVALUATED,
        reward=reward,
        visits=1,
        value_sum=reward,
        value_max=reward,
    )


def adaptive(repo: Path, tree: Tree, **settings: object) -> SearchEngine:
    config = SearchConfig.model_validate(
        {"widen": "adaptive", "root_width": 5, "refine_width": 2, **settings}
    )
    return engine_for(repo, tree, config, [])


def plan(engine: SearchEngine) -> Expansion:
    expansion = engine.planned_expansion
    assert expansion is not None
    return expansion


def tree_of(*nodes: Node, run_id: str = "r1") -> Tree:
    tree = Tree(RunMeta(run_id=run_id, task="t", repo_root="/x"))
    for n in nodes:
        tree.add(n)
    return tree


def revisions_that_never_pay(run_id: str = "r1") -> Tree:
    """Three first attempts, each better than the last; three revisions, each worse."""
    return tree_of(
        scored("n0", None, 0.0),
        scored("n1", "n0", 0.3),
        scored("n2", "n0", 0.5),
        scored("n3", "n1", 0.2),
        scored("n4", "n2", 0.4),
        scored("n5", "n0", 0.6),
        scored("n6", "n5", 0.1),
        run_id=run_id,
    )


def test_the_first_attempts_come_before_any_choice(repo: Path) -> None:
    tree = tree_of(scored("n0", None, 0.0), scored("n1", "n0", 0.4))
    engine = adaptive(repo, tree)
    assert engine.next_to_expand() is tree.nodes["n0"]
    assert plan(engine).arm == "widen"
    assert plan(engine).rule == "start"


def test_ucb1_tries_revising_once_it_has_first_attempts(repo: Path) -> None:
    tree = tree_of(scored("n0", None, 0.0), scored("n1", "n0", 0.4), scored("n2", "n0", 0.6))
    engine = adaptive(repo, tree, widen_rule="ucb1")
    chosen = engine.next_to_expand()
    assert chosen is not None and chosen.parent_id == "n0"  # a revision of an attempt
    assert plan(engine).arm == "deepen"


def test_wins_are_counted_against_the_best_so_far(repo: Path) -> None:
    engine = adaptive(repo, revisions_that_never_pay())
    assert engine.arm_stats() == {
        "widen_wins": 3,
        "widen_trials": 3,
        "deepen_wins": 0,
        "deepen_trials": 3,
    }


def test_the_baseline_counts_as_the_best_so_far(repo: Path) -> None:
    engine = adaptive(repo, tree_of(scored("n0", None, 0.5), scored("n1", "n0", 0.4)))
    assert engine.arm_stats()["widen_wins"] == 0


def test_failed_attempts_are_lost_trials(repo: Path) -> None:
    failed = scored("n2", "n1", 0.0)
    failed.status = NodeStatus.FAILED
    running = Node(id="n3", parent_id="n0", status=NodeStatus.RUNNING)
    engine = adaptive(
        repo, tree_of(scored("n0", None, 0.0), scored("n1", "n0", 0.4), failed, running)
    )
    assert engine.arm_stats() == {
        "widen_wins": 1,
        "widen_trials": 1,
        "deepen_wins": 0,
        "deepen_trials": 1,
    }


def test_ucb1_widens_when_revisions_never_pay(repo: Path) -> None:
    engine = adaptive(repo, revisions_that_never_pay(), widen_rule="ucb1")
    assert engine.next_to_expand() is engine.tree.nodes["n0"]


def test_thompson_mostly_widens_when_revisions_never_pay(repo: Path) -> None:
    widened = 0
    for seed in range(40):
        engine = adaptive(repo, revisions_that_never_pay(run_id=f"r{seed}"))
        chosen = engine.next_to_expand()
        widened += chosen is not None and chosen.id == "n0"
    assert widened >= 34


def test_thompson_is_a_function_of_the_tree(repo: Path) -> None:
    first = adaptive(repo, revisions_that_never_pay()).next_to_expand()
    again = adaptive(repo, revisions_that_never_pay()).next_to_expand()
    assert first is not None and again is not None and first.id == again.id


def test_the_widths_stay_upper_bounds(repo: Path) -> None:
    tree = tree_of(scored("n0", None, 0.0), scored("n1", "n0", 0.4), scored("n2", "n0", 0.6))
    engine = adaptive(repo, tree, root_width=2)
    chosen = engine.next_to_expand()
    assert chosen is not None and chosen.id in ("n1", "n2")
    assert (plan(engine).arm, plan(engine).rule) == ("deepen", "only")


def test_widens_when_nothing_can_be_revised(repo: Path) -> None:
    tree = tree_of(scored("n0", None, 0.0), scored("n1", "n0", 0.4), scored("n2", "n0", 0.6))
    engine = adaptive(repo, tree, max_depth=1)
    assert engine.next_to_expand() is tree.nodes["n0"]
    assert plan(engine).rule == "only"


def test_nothing_to_expand(repo: Path) -> None:
    tree = tree_of(scored("n0", None, 0.0), scored("n1", "n0", 0.4))
    assert adaptive(repo, tree, root_width=1, max_depth=1).next_to_expand() is None


def test_a_whole_run_journals_each_choice(repo: Path) -> None:
    tree = Tree(RunMeta(run_id="r1", task="t", repo_root=str(repo)))
    config = SearchConfig(max_nodes=5, widen="adaptive", widen_rule="ucb1", root_width=5)
    # baseline, two first attempts, then a revision that loses to its parent
    engine = engine_for(repo, tree, config, [0.0, 0.3, 0.5, 0.1, 0.6, 0.7])
    asyncio.run(engine.run())
    engine.worktrees.cleanup()

    attempts = [n for n in tree.nodes.values() if n.parent_id is not None]
    assert len(attempts) == 5
    assert all(n.expansion is not None for n in attempts)
    arms = [n.expansion.arm for n in attempts if n.expansion is not None]
    assert arms[:3] == ["widen", "widen", "deepen"]
    assert arms[3:] == ["widen", "widen"]  # revisions lost 0/1, first attempts won 2/2

    loaded = journal.load(engine.journal_path)
    assert loaded.nodes["n3"].expansion == tree.nodes["n3"].expansion


def test_fixed_widths_record_no_choice(repo: Path) -> None:
    tree = Tree(RunMeta(run_id="r1", task="t", repo_root=str(repo)))
    engine = engine_for(repo, tree, SearchConfig(max_nodes=3), [0.0, 0.3, 0.5, 0.1])
    asyncio.run(engine.run())
    engine.worktrees.cleanup()
    assert all(n.expansion is None for n in tree.nodes.values())
