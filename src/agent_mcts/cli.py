"""Command-line entry point: run / resume / show / apply / ui."""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.markup import escape

from agent_mcts import __version__, project, tui, update_check
from agent_mcts.adapters import (
    AdapterError,
    AgentBackend,
    ClaudeCodeAdapter,
    CodexCliAdapter,
    GeminiCliAdapter,
    OpenAICompatAdapter,
)
from agent_mcts.adapters.openai_compat import api_key_from_env
from agent_mcts.core import journal
from agent_mcts.core.engine import SearchConfig, SearchEngine
from agent_mcts.core.generated import (
    GeneratedSuite,
    GeneratedTestsValueFunction,
    SuiteWriter,
    default_command,
)
from agent_mcts.core.judge import (
    FinalSelector,
    HybridValueFunction,
    LLMJudge,
    SiblingRanker,
)
from agent_mcts.core.model import Expansion, Node, NodeStatus, RunMeta, Tree
from agent_mcts.core.value import CommandValueFunction, ValueCommandMissing, ValueFunction
from agent_mcts.core.worktree import GitError, WorktreeManager

app = typer.Typer(
    help="Turn any coding agent into a tree-searching agent.",
    no_args_is_help=True,
)
console = Console()

SUPPORTED_AGENTS = ("local", "claude", "codex", "gemini")


def _fail(message: str) -> NoReturn:
    console.print(f"[red]error:[/] {message}")
    raise typer.Exit(code=1)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"agent-mcts {__version__}")
        raise typer.Exit()


def _build_adapter(
    agent_name: str,
    *,
    cfg: project.ProjectConfig,
    model: str | None,
    timeout_s: float,
    for_judge: bool = False,
    max_tokens: int | None = None,
) -> AgentBackend:
    """`max_tokens` caps a `local` reply below `[openai] max_tokens`; CLI agents ignore it."""
    agent_name = project.canonical_agent(agent_name)
    if agent_name == "claude":
        value_command = cfg.value.command
        allowed_tools = list(dict.fromkeys([f"Bash({value_command})"] if value_command else []))
        allowed_tools.extend(tool for tool in cfg.claude.allowed_tools if tool not in allowed_tools)
        if for_judge:
            allowed_tools = []  # the judge reads a prompt; it has nothing to run
        return ClaudeCodeAdapter(
            model=model or cfg.model,
            timeout_s=timeout_s,
            allowed_tools=allowed_tools,
        )
    if agent_name == "codex":
        return CodexCliAdapter(model=model or cfg.model, timeout_s=timeout_s)
    if agent_name == "gemini":
        return GeminiCliAdapter(model=model or cfg.model, timeout_s=timeout_s)
    if agent_name == "local":
        oa = cfg.openai
        return OpenAICompatAdapter(
            model=model or cfg.model,
            base_url=oa.base_url,
            api_key=api_key_from_env(oa.api_key_env),
            timeout_s=timeout_s,
            edits=not for_judge,  # the judge and the test writer only read
            temperature=oa.temperature,
            max_tokens=_lower_cap(oa.max_tokens, max_tokens),
            max_context_chars=oa.max_context_chars,
            format_retries=oa.format_retries,
        )
    supported = ", ".join(SUPPORTED_AGENTS)
    raise AdapterError(f"unsupported agent `{agent_name}`. Choose one of: {supported}")


def _lower_cap(a: int | None, b: int | None) -> int | None:
    caps = [cap for cap in (a, b) if cap is not None]
    return min(caps) if caps else None


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show version and exit.",
        ),
    ] = False,
) -> None:
    """agent-mcts — MCTS test-time search for coding agents."""
    if console.is_terminal:
        message = update_check.notice(__version__)
        if message is not None:
            console.print(f"[dim]{message}[/]")


@app.command()
def run(
    task: Annotated[str, typer.Argument(help="The task to search a solution for.")],
    max_nodes: Annotated[
        int | None, typer.Option("-n", "--max-nodes", help="Episode budget.")
    ] = None,
    max_cost: Annotated[
        float | None, typer.Option("--max-cost", help="Cost ceiling in USD.")
    ] = None,
    value: Annotated[
        str | None,
        typer.Option("--value", help="Value command (defaults to auto-detected tests)."),
    ] = None,
    model: Annotated[str | None, typer.Option("--model", help="Agent model override.")] = None,
    agent: Annotated[
        str | None,
        typer.Option(
            "--agent",
            help="Agent backend: local (a model on Ollama, llama.cpp, vLLM or any "
            "OpenAI-compatible endpoint; the default), claude, codex or gemini.",
        ),
    ] = None,
    agent_timeout: Annotated[
        float | None,
        typer.Option("--agent-timeout", help="Maximum seconds for each agent episode."),
    ] = None,
    parallel: Annotated[
        int | None,
        typer.Option("-j", "--parallel", min=1, help="Episodes to run at the same time."),
    ] = None,
    strategy: Annotated[
        str | None,
        typer.Option(
            "--strategy",
            help="tree (search with revisions, the default) or best-of-n (every attempt "
            "a fresh one; combine with -j to run them at once).",
        ),
    ] = None,
    judge: Annotated[
        bool | None,
        typer.Option(
            "--judge/--no-judge",
            help="Score each attempt with an LLM judge as well as the value command.",
        ),
    ] = None,
    generate_tests: Annotated[
        bool | None,
        typer.Option(
            "--generate-tests/--no-generate-tests",
            help="Before the search, have an agent write tests from the task, and score "
            "each attempt on them as well as on the value command.",
        ),
    ] = None,
    generate_reuse: Annotated[
        Path | None,
        typer.Option(
            "--generate-reuse",
            help="With --generate-tests: score on the suites.json an earlier run wrote "
            "instead of writing new tests.",
        ),
    ] = None,
    yes: Annotated[bool, typer.Option("-y", "--yes", help="Skip confirmations.")] = False,
) -> None:
    """Search for a solution to TASK with your coding agent."""
    try:
        repo = project.find_repo_root(Path.cwd())
        cfg = project.load_project_config(repo)
    except project.ProjectError as exc:
        _fail(str(exc))
    if max_nodes is not None:
        cfg.search.max_nodes = max_nodes
    if max_cost is not None:
        cfg.search.max_cost_usd = max_cost
    if parallel is not None:
        cfg.search.parallelism = parallel
    if strategy is not None:
        try:
            cfg.search = SearchConfig.model_validate(
                {**cfg.search.model_dump(exclude_unset=True), "strategy": strategy}
            )
        except ValidationError as exc:
            _fail(f"--strategy: {exc.errors()[0]['msg']}")

    value_command = value or cfg.value.command or project.detect_value_command(repo)
    if value_command is None:
        _fail(
            "could not detect a test command to use as the value function. "
            f"Pass --value '<command>' or set \\[value].command in {project.CONFIG_FILENAME}."
        )
    cfg.value.command = value_command

    timeout_s = agent_timeout if agent_timeout is not None else cfg.episode_timeout_s
    if timeout_s <= 0:
        _fail("--agent-timeout must be greater than zero")
    agent_name = project.canonical_agent(agent or cfg.agent)
    if judge is not None:
        cfg.value.judge = judge
    if generate_tests is not None:
        cfg.value.generate_tests = generate_tests
    elif cfg.value.generate_tests is None:
        cfg.value.generate_tests = project.generate_tests_by_default(agent_name, cfg.value)
    if cfg.value.judge and cfg.value.generate_tests:
        _fail("--judge and --generate-tests are alternatives; turn on one of them")
    if cfg.value.generate_tests and cfg.value.generate_command is None:
        cfg.value.generate_command = default_command(value_command)
        if cfg.value.generate_command is None:
            _fail(
                "--generate-tests needs a command that runs one test file, and it can only "
                "be derived from a pytest value command. Set \\[value].generate_command "
                f'in {project.CONFIG_FILENAME}, e.g. "npx jest {{file}}".'
            )
    if generate_reuse is not None:
        cfg.value.generate_reuse = str(generate_reuse.expanduser().resolve())
    reused = _reused_suites(cfg, repo)
    if reused is not None:
        if not cfg.value.generate_tests:
            _fail("generate_reuse needs generated tests on (--generate-tests)")
        try:
            saved = json.loads(reused.read_text(encoding="utf-8"))
            [GeneratedSuite.model_validate(s) for s in saved["suites"]]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            _fail(f"cannot reuse generated tests from {reused}: {exc}")
    cfg.model = model or cfg.model
    backends = _build_backends(agent_name, cfg=cfg, timeout_s=timeout_s)

    if project.is_dirty(repo):
        console.print(
            "[yellow]warning:[/] uncommitted changes detected — the search branches "
            "from HEAD and will not see them."
        )
    cost_flag_used = max_cost is not None or cfg.search.max_cost_usd != SearchConfig().max_cost_usd
    _print_plan(backends, cfg=cfg, timeout_s=timeout_s, cost_flag_used=cost_flag_used)
    if not yes:
        typer.confirm("Proceed?", abort=True)

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    tree = Tree(
        RunMeta(
            run_id=run_id,
            task=task,
            agent=agent_name,
            repo_root=str(repo),
            base_commit=project.head_commit(repo),
            config={
                "model": cfg.model,
                "timeout_s": timeout_s,
                "value": cfg.value.model_dump(mode="json"),
                "search": cfg.search.model_dump(mode="json"),
            },
        )
    )
    engine = _build_engine(tree, repo=repo, cfg=cfg, backends=backends)
    _search_and_report(engine, cfg=cfg, judged=backends.scores_beyond_command)


@dataclass
class _Backends:
    agent_name: str  # as the user names it (`claude`, `codex`)
    agent: AgentBackend
    judge: AgentBackend | None
    judge_label: str  # "" or " + judge(<model>)", for the plan line
    writer: AgentBackend | None = None  # writes the generated tests, when they are on

    @property
    def scores_beyond_command(self) -> bool:
        """Whether something besides the value command ranks attempts."""
        return self.judge is not None or self.writer is not None


def _build_backends(agent_name: str, *, cfg: project.ProjectConfig, timeout_s: float) -> _Backends:
    try:
        adapter = _build_adapter(agent_name, cfg=cfg, model=cfg.model, timeout_s=timeout_s)
        if cfg.value.generate_tests:
            # The writer works on a throwaway copy of the base commit and only reads it.
            writer = _build_adapter(
                agent_name,
                cfg=cfg,
                model=cfg.model,
                timeout_s=cfg.value.generate_timeout_s,
                for_judge=True,
                max_tokens=cfg.value.generate_max_tokens,
            )
            label = (
                f" + generated test suites reused from {cfg.value.generate_reuse}"
                if cfg.value.generate_reuse
                else f" + {cfg.value.generate_suites} generated test suites"
            )
            return _Backends(agent_name, adapter, None, label, writer)
        if not cfg.value.judge:
            return _Backends(agent_name, adapter, None, "")
        judge_agent = cfg.value.judge_agent or agent_name
        judge_model = cfg.value.judge_model or cfg.model
        judge_adapter = _build_adapter(
            judge_agent,
            cfg=cfg,
            model=judge_model,
            timeout_s=cfg.value.judge_timeout_s,
            for_judge=True,
        )
        label = f" + judge({judge_model or judge_agent})"
        return _Backends(agent_name, adapter, judge_adapter, label)
    except AdapterError as exc:
        _fail(str(exc))


def _print_plan(
    backends: _Backends, *, cfg: project.ProjectConfig, timeout_s: float, cost_flag_used: bool
) -> None:
    adapter = backends.agent
    if adapter.reports_cost:
        budget = f"[bold]{cfg.search.max_nodes}[/] nodes / ${cfg.search.max_cost_usd:.2f}"
    else:
        budget = f"[bold]{cfg.search.max_nodes}[/] nodes ({adapter.name} does not report cost)"
        if cost_flag_used:
            console.print(
                f"[yellow]warning:[/] {adapter.name} does not report cost, so the "
                f"${cfg.search.max_cost_usd:.2f} ceiling is not enforced — the budget is "
                f"{cfg.search.max_nodes} episodes."
            )
    console.print(
        f"Agent: [bold]{backends.agent_name}[/] · "
        f"Value: [bold]{cfg.value.command}{backends.judge_label}"
        f"{' + sibling ranking' if backends.judge and cfg.value.relative else ''}[/] · "
        f"Strategy: [bold]{_strategy_label(cfg.search)}[/] · "
        f"Budget: {budget} · Timeout: {timeout_s:.0f}s/episode"
        + (f" · Parallel: {cfg.search.parallelism}" if cfg.search.parallelism > 1 else "")
    )
    if cfg.search.best_of_n and cfg.search.parallelism == 1 and backends.agent_name == "local":
        console.print(
            "[dim]tip: no best-of-N attempt waits on another; with a server that serves "
            "requests in parallel (OLLAMA_NUM_PARALLEL, vLLM, llama.cpp -np), add "
            f"-j {min(cfg.search.max_nodes, 4)} to run them at once.[/]"
        )


def _strategy_label(search: SearchConfig) -> str:
    if search.best_of_n:
        return "best-of-N"
    if search.widen == "adaptive":
        return "tree search (adaptive widening)"
    return "tree search"


def _reused_suites(cfg: project.ProjectConfig, repo: Path) -> Path | None:
    """`[value].generate_reuse` as a path, relative ones taken from the repo root."""
    if not cfg.value.generate_reuse:
        return None
    path = Path(cfg.value.generate_reuse).expanduser()
    return path if path.is_absolute() else repo / path


def _build_engine(
    tree: Tree,
    *,
    repo: Path,
    cfg: project.ProjectConfig,
    backends: _Backends,
    accepted_unknown_cost: frozenset[str] = frozenset(),
) -> SearchEngine:
    meta = tree.meta
    assert cfg.value.command is not None
    value_fn: ValueFunction = CommandValueFunction(cfg.value.command)
    selector: FinalSelector | None = None
    sibling_ranker: SiblingRanker | None = None
    if backends.writer is not None:
        assert cfg.value.generate_command is not None
        base_commit = meta.base_commit or project.head_commit(repo)
        value_fn = GeneratedTestsValueFunction(
            value_fn,
            SuiteWriter(backends.writer, task=meta.task, repo=repo, base_commit=base_commit),
            store=project.journal_path(repo, meta.run_id).parent / "generated",
            command=cfg.value.generate_command,
            suites=cfg.value.generate_suites,
            w_test=cfg.value.w_test,
            w_generated=cfg.value.w_generated,
            reuse=_reused_suites(cfg, repo),
        )
    if backends.judge is not None:
        judge = LLMJudge(backends.judge, task=meta.task)
        base_commit = meta.base_commit or project.head_commit(repo)
        value_fn = HybridValueFunction(
            value_fn,
            judge,
            base_commit=base_commit,
            w_test=cfg.value.w_test,
            w_judge=cfg.value.w_judge,
        )
        if cfg.value.relative:
            sibling_ranker = SiblingRanker(judge, repo=repo)
        if cfg.value.select:
            selector = FinalSelector(
                judge,
                repo=repo,
                base_commit=base_commit,
                top_k=cfg.value.select_top_k,
                margin=cfg.value.select_margin,
            )
    return SearchEngine(
        tree=tree,
        adapter=backends.agent,
        value_fn=value_fn,
        worktrees=WorktreeManager(repo, meta.run_id),
        journal_path=project.journal_path(repo, meta.run_id),
        config=cfg.search,
        accepted_unknown_cost=accepted_unknown_cost,
        selector=selector,
        sibling_ranker=sibling_ranker,
    )


def _search_and_report(engine: SearchEngine, *, cfg: project.ProjectConfig, judged: bool) -> None:
    tree = engine.tree
    worktrees = engine.worktrees
    view = tui.LiveSearchView(engine, console)
    engine.on_change = view.refresh
    try:
        with view:
            asyncio.run(engine.run())
    except ValueCommandMissing as exc:
        root = tree.root
        output = (root.eval_detail or "").strip() if root is not None else ""
        if output:
            console.print("\n" + output[-1500:], markup=False, highlight=False)
        console.print(
            f"[red]error:[/] the value command could not run on the untouched repository: "
            f"{exc}.\n  command: [bold]{cfg.value.command}[/]\n"
            "  Every attempt would score 0, so no episode was started. Install the test "
            "runner, or set [bold]command[/] under [bold]\\[value][/] in .agent-mcts.toml "
            "(for example `uv run --with pytest pytest -q`).",
            highlight=False,
        )
        raise typer.Exit(code=1) from None
    except KeyboardInterrupt:
        console.print(
            "\n[yellow]Interrupted[/] — the partial tree is saved and usable. "
            "Continue it with: [bold]agent-mcts resume[/]"
        )
    finally:
        try:
            worktrees.cleanup()
        except GitError as exc:
            console.print(f"[yellow]warning:[/] could not remove every worktree: {exc}")
        for node_id, path in worktrees.preserved.items():
            console.print(
                f"[yellow]kept[/] worktree for {node_id} at {path} "
                "— its changes could not be committed to a branch."
            )

    console.print(
        f"\nSearch finished: {engine.episodes} episodes, {_spend_summary(engine)} · "
        f"run {tree.meta.run_id}"
    )
    root = tree.root
    if not judged and root is not None and (root.reward or 0.0) >= cfg.search.success_threshold:
        console.print(
            "[yellow]warning:[/] the value command already passes on the untouched "
            "repository, so it cannot tell attempts apart: the search stops at the first "
            "attempt that keeps it passing, whatever that attempt did. Re-run with "
            "[bold]--generate-tests[/] or [bold]--judge[/], or use a value command that "
            "fails until the task is done."
        )
    _print_selection(tree)
    _warn_if_baseline_outscored(tree)
    best = tree.best()
    if _report_failed_attempts(tree):
        return
    if best is None or best.parent_id is None:
        console.print("No attempt beat the baseline. Inspect with: [bold]agent-mcts show[/]")
    else:
        reward = best.reward if best.reward is not None else 0.0
        summary = best.summary.splitlines()[0][:80] if best.summary else ""
        console.print(f"Best: [bold]{best.id}[/] reward={reward:.2f} {summary}")
        console.print("Next: [bold]agent-mcts show[/] · [bold]agent-mcts apply[/]")


def _report_failed_attempts(tree: Tree) -> bool:
    """Say so when every attempt failed, quoting why; True if it did.

    An agent that cannot run at all (a model the account may not use, a CLI that is
    not logged in) fails every episode the same way. "No attempt beat the baseline"
    would then send the user looking at the tree for a reason that is in each node's
    detail, so print the reason here.
    """
    attempts = [n for n in tree.nodes.values() if n.parent_id is not None]
    if not attempts or any(n.status is not NodeStatus.FAILED for n in attempts):
        return False
    if any(n.eval_detail.startswith("interrupted:") for n in attempts):
        return False  # Ctrl-C already said what happened
    reasons = Counter(n.eval_detail.strip() for n in attempts if n.eval_detail.strip())
    failed = "the only attempt" if len(attempts) == 1 else f"all {len(attempts)} attempts"
    console.print(
        f"[red]error:[/] {failed} failed, so there is no answer to apply.",
        highlight=False,
    )
    if reasons:
        reason, count = reasons.most_common(1)[0]
        shown = reason if len(reason) <= 600 else reason[:600] + "…"
        which = (
            "It"
            if len(attempts) == 1
            else ("Every one" if count == len(attempts) else f"{count} of them")
        )
        console.print(f"  {which} failed with:\n  {escape(shown)}", highlight=False)
    console.print(
        "  Check that the agent runs on its own with the same model and login, then run "
        "again. Inspect with: [bold]agent-mcts show[/]",
        highlight=False,
    )
    return True


def _warn_if_baseline_outscored(tree: Tree) -> None:
    root, best = tree.root, tree.best()
    if not tree.baseline_outscored() or root is None or best is None:
        return
    generated = tree.meta.config.get("value", {}).get("generate_tests")
    scorer = "generated tests" if generated else "judge"
    console.print(
        f"[yellow]warning:[/] the untouched repository scored higher ({root.reward:.2f}) than "
        f"every attempt, but no attempt did worse on your tests: the {scorer} put it ahead. "
        f"The {scorer} may share the mistake the task is about, so the best attempt, "
        f"{best.id}, is offered instead. Check it with [bold]agent-mcts show {best.id}[/]."
    )


def _print_selection(tree: Tree, *, full: bool = False) -> None:
    selection = tree.selection
    if selection is None:
        return
    if selection.node_id is None:
        console.print(
            f"[yellow]warning:[/] the final comparison of {', '.join(selection.candidates)} "
            f"did not produce a choice ({selection.error}); falling back to the highest reward."
        )
        return
    others = ", ".join(c for c in selection.candidates if c != selection.node_id)
    reason = " ".join(selection.explanation.split())
    if not full and len(reason) > 300:
        # The run summary stays scannable; `agent-mcts show` prints the whole reasoning.
        reason = reason[:300].rsplit(" ", 1)[0] + " … (full text: agent-mcts show)"
    console.print(
        f"Final comparison: [bold]{selection.node_id}[/] chosen over {others}. {escape(reason)}"
    )


@app.command()
def resume(
    run_id: Annotated[
        str | None, typer.Argument(help="Run id to continue (default: the latest run).")
    ] = None,
    max_nodes: Annotated[
        int | None,
        typer.Option("-n", "--max-nodes", help="New total episode budget for the run."),
    ] = None,
    max_cost: Annotated[
        float | None, typer.Option("--max-cost", help="New total cost ceiling in USD.")
    ] = None,
    parallel: Annotated[
        int | None,
        typer.Option("-j", "--parallel", min=1, help="Episodes to run at the same time."),
    ] = None,
    yes: Annotated[bool, typer.Option("-y", "--yes", help="Skip confirmations.")] = False,
) -> None:
    """Continue an interrupted or budget-limited search where it stopped."""
    tree = _load_tree(run_id)
    meta = tree.meta
    repo = Path(meta.repo_root)
    root = tree.root
    if root is None or root.status is NodeStatus.FAILED:
        _fail(
            f"run {meta.run_id} never finished its baseline evaluation, so there is "
            'nothing to continue. Start a new one with: agent-mcts run "<task>"'
        )

    try:
        cfg = project.load_project_config(repo)
    except project.ProjectError as exc:
        _fail(str(exc))
    # The run's own settings win over today's config file: a resumed search must score
    # new nodes the way it scored the old ones, or their rewards are not comparable.
    saved = meta.config
    try:
        if "value" in saved:
            cfg.value = project.ValueConfig.model_validate(saved["value"])
        if "search" in saved:
            cfg.search = SearchConfig.model_validate(saved["search"])
    except ValidationError as exc:
        _fail(f"run {meta.run_id} has unreadable saved settings: {exc}")
    cfg.model = saved.get("model", cfg.model)
    timeout_s = float(saved.get("timeout_s", cfg.episode_timeout_s))
    if not saved:
        console.print(
            "[yellow]warning:[/] this run predates saved settings; continuing with the "
            f"current {project.CONFIG_FILENAME} and defaults."
        )
        cfg.value.command = cfg.value.command or project.detect_value_command(repo)
    if cfg.value.command is None:
        _fail(f"no value command known for run {meta.run_id}; set \\[value].command and retry")
    if max_nodes is not None:
        cfg.search.max_nodes = max_nodes
    if max_cost is not None:
        cfg.search.max_cost_usd = max_cost
    if parallel is not None:
        cfg.search.parallelism = parallel  # a pace, not a scoring rule: safe to change

    backends = _build_backends(meta.agent, cfg=cfg, timeout_s=timeout_s)
    unknown = frozenset(
        n.id
        for n in tree.nodes.values()
        if not (n.cost_known and n.eval_cost_known) or n.status is NodeStatus.RUNNING
    )
    engine = _build_engine(
        tree, repo=repo, cfg=cfg, backends=backends, accepted_unknown_cost=unknown
    )

    console.print(f"Resuming run [bold]{meta.run_id}[/]: {meta.task}")
    if engine.solved:
        console.print(
            "This run already found an attempt that meets the success threshold. "
            "Next: [bold]agent-mcts show[/] · [bold]agent-mcts apply[/]"
        )
        return
    if engine.episodes >= cfg.search.max_nodes:
        _fail(
            f"the episode budget is used up ({engine.episodes}/{cfg.search.max_nodes}). "
            "Raise the total with -n, e.g. "
            f"agent-mcts resume -n {engine.episodes + SearchConfig().max_nodes}"
        )
    if backends.agent.reports_cost and engine.total_cost_usd >= cfg.search.max_cost_usd:
        _fail(
            f"the cost ceiling is reached (${engine.total_cost_usd:.2f} of "
            f"${cfg.search.max_cost_usd:.2f}). Raise the total with --max-cost."
        )
    _print_plan(backends, cfg=cfg, timeout_s=timeout_s, cost_flag_used=max_cost is not None)
    console.print(f"Already spent: {engine.episodes} episodes, {_spend_summary(engine)}")
    if unknown:
        console.print(
            f"[yellow]warning:[/] {len(unknown)} episode(s) in this run were cut off before "
            "reporting their cost, so the real spend so far is higher than shown and the "
            "cost ceiling only bounds what is reported."
        )
    if not yes:
        typer.confirm("Continue?", abort=True)

    engine.recover_interrupted()
    _search_and_report(engine, cfg=cfg, judged=backends.scores_beyond_command)


def _spend_summary(engine: SearchEngine) -> str:
    lost = engine.unknown_cost_episodes
    if engine.adapter.reports_cost:
        spend = f"${engine.total_cost_usd:.2f}" + (" reported" if lost else "")
    else:
        spend = f"{tui.usage_label(engine)} tokens ({engine.adapter.name} does not report cost)"
    if lost:
        spend += (
            f" + {lost} episode(s) with unknown cost (cut off before the agent reported its spend)"
        )
    return spend


def _node_cost(node: Node) -> str:
    episode = _episode_cost(node)
    # The judge's calls, or for the root of a generated-tests run, writing the tests.
    if not node.eval_cost_known:
        return f"{episode} + evaluation unknown"
    if node.eval_cost_usd:
        return f"{episode} + evaluation ${node.eval_cost_usd:.2f}"
    return episode


def _episode_cost(node: Node) -> str:
    if not node.cost_known:
        return "unknown"
    if node.cost_usd is None:
        if node.usage is None:
            return "not reported"
        usage = node.usage
        tokens = f"{tui.format_tokens(usage.input_tokens)} in / "
        tokens += f"{tui.format_tokens(usage.output_tokens)} out tokens"
        return f"not reported ({tokens})"
    return f"${node.cost_usd:.2f}"


def _load_tree(run_id: str | None) -> Tree:
    try:
        repo = project.find_repo_root(Path.cwd())
    except project.ProjectError as exc:
        _fail(str(exc))
    resolved = run_id or project.latest_run_id(repo)
    if resolved is None:
        _fail('no runs found. Start one with: agent-mcts run "<task>"')
    path = project.journal_path(repo, resolved)
    if not path.exists():
        _fail(f"run {resolved} has no journal at {path}")
    return journal.load(path)


@app.command()
def show(
    node: Annotated[str | None, typer.Argument(help="Node id for details (e.g. n3).")] = None,
    run_id: Annotated[str | None, typer.Option("--run", help="Run id (default: latest).")] = None,
) -> None:
    """Show the search tree of a run, or one node's full details."""
    tree = _load_tree(run_id)
    if node is None:
        console.print(f"task: {tree.meta.task}  ·  run {tree.meta.run_id}")
        console.print(tui.render_tree(tree))
        _print_selection(tree, full=True)
        _warn_if_baseline_outscored(tree)
        return
    found = tree.nodes.get(node)
    if found is None:
        _fail(f"no node {node} in run {tree.meta.run_id}")
    reward = "-" if found.reward is None else f"{found.reward:.2f}"
    status = f"{found.status.value}  reward={reward}  Q={found.q:.2f}  N={found.visits}"
    if found.test_score is not None and tree.meta.config.get("value", {}).get("generate_tests"):
        generated = "-" if found.generated_score is None else f"{found.generated_score:.2f}"
        status += f"  (tests={found.test_score:.2f} generated={generated})"
    elif found.test_score is not None:
        judged = "-" if found.judge_score is None else f"{found.judge_score:.2f}"
        status += f"  (tests={found.test_score:.2f} judge={judged})"
    if found.sibling_score is not None:
        status += f"  among siblings={found.sibling_score:.2f}"
    rows = [("status", status)]
    if found.expansion is not None:
        rows.append(("expansion", _describe_expansion(found.expansion)))
    for title, body in (
        *rows,
        ("branch", found.branch or "-"),
        ("session", found.session_id or "-"),
        ("cost", f"{_node_cost(found)} in {found.duration_s:.0f}s"),
        ("prompt", found.prompt or "-"),
        ("summary", found.summary or "-"),
        ("evaluation", found.eval_detail or "-"),
    ):
        console.print(f"[bold]{title}[/]: {body}")


def _describe_expansion(expansion: Expansion) -> str:
    kind = "first attempt (widen)" if expansion.arm == "widen" else "revision (deepen)"
    why = {
        "start": "one of the first attempts made before choosing",
        "only": "the other kind had no room left",
    }.get(expansion.rule, f"chosen by {expansion.rule}")
    e = expansion
    return (
        f"{kind}, {why}; beat the best so far: first attempts "
        f"{e.widen_wins}/{e.widen_trials}, revisions {e.deepen_wins}/{e.deepen_trials}"
    )


@app.command()
def apply(
    node: Annotated[
        str | None, typer.Argument(help="Node id to apply (default: the best node).")
    ] = None,
    run_id: Annotated[str | None, typer.Option("--run", help="Run id (default: latest).")] = None,
) -> None:
    """Stage a node's changes onto your working tree (squash merge — you commit)."""
    tree = _load_tree(run_id)
    target = tree.nodes.get(node) if node is not None else tree.best()
    if target is None:
        _fail(f"no node {node} in run {tree.meta.run_id}" if node else "run has no scored nodes")
    if target.parent_id is None:
        _fail("the best node is the untouched baseline — nothing to apply")
    if target.branch is None:
        _fail(f"node {target.id} has no snapshot branch (it failed before committing)")

    repo = Path(tree.meta.repo_root)
    if project.is_dirty(repo):
        _fail("your working tree has uncommitted changes; commit or stash before applying")
    proc = subprocess.run(
        ["git", "merge", "--squash", target.branch],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        _fail(f"squash merge of {target.branch} failed:\n{proc.stdout}{proc.stderr}")
    reward = target.reward if target.reward is not None else 0.0
    console.print(
        f"Staged [bold]{target.id}[/] (reward={reward:.2f}) from {target.branch}.\n"
        "Review with [bold]git diff --cached[/] and commit when happy."
    )


@app.command()
def ui(
    host: Annotated[
        str,
        typer.Option(help="Address to bind. Anything but loopback exposes the page to others."),
    ] = "127.0.0.1",
    port: Annotated[
        int | None, typer.Option(help="Port (default: 8765, or a free one if it is taken).")
    ] = None,
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Print the URL without opening it.")
    ] = False,
    read_only: Annotated[
        bool,
        typer.Option("--read-only", help="Only watch runs: no starting, stopping or applying."),
    ] = False,
) -> None:
    """Open a page to start, watch, compare and apply this repository's runs."""
    from agent_mcts import ui as viewer  # the server is only imported when asked for

    try:
        repo = project.find_repo_root(Path.cwd())
    except project.ProjectError as exc:
        _fail(str(exc))
    if not viewer.is_loopback(host):
        console.print(
            f"[yellow]warning:[/] binding to {escape(host)} lets other machines reach this "
            "page; only the token keeps them out, so it is read-only. To use a remote "
            "machine's page, keep the default and forward the port: "
            "ssh -L 8765:127.0.0.1:8765 <host>"
        )

    def announce(url: str) -> None:
        console.print(f"Viewer for {escape(str(repo))}", soft_wrap=True)
        console.print(f"  {url}", soft_wrap=True, highlight=False)  # never broken across lines
        console.print("[dim]Ctrl-C to stop.[/]")

    try:
        viewer.serve(
            repo,
            host=host,
            port=port,
            open_browser=not no_browser,
            read_only=read_only,
            announce=announce,
        )
    except OSError as exc:
        _fail(f"could not start the viewer on {host}:{port}: {exc}")
