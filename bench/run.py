"""Benchmark: does the search reach better answers than one attempt?

Each task is a small repo with a spec, a stub and a few visible tests, or a small library
with a bug report (prompt.md). A separate set of hidden tests, never shown to the agent,
scores every node of every run.

    python bench/run.py validate                 # hidden tests pass on the references
    python bench/run.py run --work DIR [--reps 2] [--jobs 3] [--tasks ...] [--arms ...]
    python bench/run.py run --work DIR --arms single --tasks NEW --reps 5  # how hard is it?
    python bench/run.py collect-suites --work DIR  # keep the generated tests of past runs
    python bench/run.py report [--tasks ...] [--results DIR]

Local models (`--agent openai`, any OpenAI-compatible server, Ollama by default) write
their results to results/local/<model>/ unless --results says otherwise, so they never
mix with the Claude runs in results/:

    OLLAMA_CONTEXT_LENGTH=32768 ollama serve
    python bench/run.py run --work DIR --agent openai --model qwen2.5-coder:7b --jobs 1
    python bench/run.py report --results bench/results/local/qwen2.5-coder-7b

`run` is resumable: a cell that already has a result file is skipped.

The `best-of-n`, `sequential` and `adaptive` arms are scored on the generated tests of the
`generated` run with the same task and repeat (kept in results/suites/), so they run after
that arm. `adaptive` (#58) is left out unless named in `--arms`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BENCH = Path(__file__).resolve().parent
TASKS = BENCH / "tasks"
RESULTS = BENCH / "results"
PYTHON = sys.executable
AGENT_MCTS = str(Path(sys.executable).with_name("agent-mcts"))

PROMPT = (
    "Implement the function specified in README.md so that it meets every requirement "
    "of the spec. The tests in tests/ cover only a few basic cases; the spec in README.md "
    "is what counts."
)

# With several cells in flight the judge's replies slow down, and at the default 300 s
# a judge timeout zeroes the judge half of a good attempt and halts the search.
ARMS = {
    "tests": "judge = false\n",
    "judge": "judge = true\njudge_timeout_s = 900\n",
    "generated": "generate_tests = true\n",
    # The same episode budget as `generated`, spent on first attempts under
    # the root (no revisions), scored on the suites that arm wrote for the same cell.
    "best-of-n": "generate_tests = true\n",
    # The same budget again, spent on one chain: each attempt revises the one before it
    # with its failing test output, and no branching (#36).
    "sequential": "generate_tests = true\n",
    # One attempt and nothing else, scored on the visible tests: a cheap way to see how
    # hard a new task is (#43). Not in the default arms, since every run's first
    # attempt already gives this.
    # Generated tests off: since local models turn them on by default (#87), a single
    # attempt would otherwise wait for three test suites it has no use for.
    "single": "judge = false\ngenerate_tests = false\n",
    # The same budget again, split between first attempts and revisions as the search
    # goes, by a bandit over which kind has been beating the best so far (#58). Left
    # out of the default arms until it has been measured.
    "adaptive": "generate_tests = true\n",
}
# Arms that reuse the tests of the `generated` cell with the same task and repeat.
# Each with how it spreads the `max_nodes` episodes over the tree.
BASELINE_ARMS = {
    "best-of-n": "root_width = {nodes}\nmax_depth = 1\n",
    "sequential": "root_width = 1\nrefine_width = 1\nmax_depth = {nodes}\ngive_up_after = 0\n",
    "adaptive": 'root_width = {nodes}\nwiden = "adaptive"\n',
}
SUITES = RESULTS / "suites"

_HIDDEN_CONFTEST = """
import signal, sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(autouse=True)
def _time_limit():
    def _stop(signum, frame):
        raise TimeoutError("test took longer than 1 second")

    signal.signal(signal.SIGALRM, _stop)
    signal.setitimer(signal.ITIMER_REAL, 1)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
"""


def task_prompt(task: str) -> str:
    """The task's own prompt.md (for tasks that are not "implement the spec"), else PROMPT."""
    path = TASKS / task / "prompt.md"
    return path.read_text(encoding="utf-8").strip() if path.exists() else PROMPT


def task_names() -> list[str]:
    return sorted(p.name for p in TASKS.iterdir() if (p / "repo").is_dir())


def hidden_score(task: str, source: Path) -> tuple[int, int | None]:
    """Run the task's hidden tests against the solution files in `source`.

    Returns (passed, collected). `collected` is None when pytest could not even import
    the solution, which the caller counts as zero passed.
    """
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "w"
        shutil.copytree(
            source,
            work,
            ignore=shutil.ignore_patterns(".git", ".agent-mcts", "__pycache__", ".pytest_cache"),
        )
        hidden = work / "_hidden"
        shutil.copytree(
            TASKS / task / "hidden", hidden, ignore=shutil.ignore_patterns("__pycache__")
        )
        if not (hidden / "conftest.py").exists():  # LiveCodeBench tasks bring their own
            (hidden / "conftest.py").write_text(_HIDDEN_CONFTEST)
        report = Path(tmp) / "report.xml"
        try:
            subprocess.run(
                [
                    PYTHON,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    str(hidden),
                    f"--junitxml={report}",
                    "--rootdir",
                    str(work),
                    "-c",
                    "/dev/null",
                ],
                cwd=work,
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return 0, None
        if not report.exists():
            return 0, None
        suite = ET.parse(report).getroot()
        suite = suite if suite.tag == "testsuite" else suite.find("testsuite")
        assert suite is not None
        tests = int(suite.get("tests", 0))
        bad = sum(int(suite.get(k, 0)) for k in ("failures", "errors", "skipped"))
        cases = len(suite.findall("testcase"))
        counted = TASKS / task / "hidden_total"
        if counted.exists():
            # Generated tasks know their total and never fail to collect.
            if cases != int(counted.read_text()):
                return 0, None
        elif cases < 5:  # import error: one synthetic "collection error" case
            return 0, None
        return tests - bad, tests


def hidden_total(task: str) -> int:
    counted = TASKS / task / "hidden_total"
    if counted.exists():  # a task with no reference solution (bench/lcb.py)
        return int(counted.read_text())
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "s"
        shutil.copytree(TASKS / task / "repo", src)
        ref_dir = TASKS / task / "reference"
        if ref_dir.is_dir():
            # A multi-file task: reference/ holds the fixed files at their repo paths.
            shutil.copytree(ref_dir, src, dirs_exist_ok=True)
        else:
            ref = TASKS / task / "reference.py"
            module = next(p for p in (TASKS / task / "repo").glob("*.py"))
            text = ref.read_text().replace(
                'Path(__file__).resolve().parent / "hidden"',
                'Path(__file__).resolve().parent / "_hidden"',
            )
            (src / module.name).write_text(text)
        passed, total = hidden_score(task, src)
        if total is None or passed != total:
            raise SystemExit(f"{task}: reference passes {passed}/{total} hidden tests")
        return total


def cmd_validate(_: argparse.Namespace) -> None:
    for task in task_names():
        total = hidden_total(task)
        stub_passed, stub_total = hidden_score(task, TASKS / task / "repo")
        visible = subprocess.run(
            [PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=TASKS / task / "repo",
            capture_output=True,
            text=True,
            check=False,
        )
        print(
            f"{task}: reference {total}/{total} hidden; stub {stub_passed}/{stub_total} hidden; "
            f"visible on stub: {visible.stdout.strip().splitlines()[-1]}"
        )


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def suites_path(task: str, rep: int) -> Path:
    return SUITES / f"{task}-{rep}.json"


def sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def run_suites(repo: Path, run_id: str) -> Path:
    """Where a run stored the suites it was scored on (written or reused)."""
    from agent_mcts import project

    return project.journal_path(repo, run_id).parent / "generated" / "suites.json"


def keep_suites(task: str, rep: int, repo: Path, run_id: str) -> str:
    """Make results/suites/ hold the suites this `generated` run wrote; say what happened."""
    source = run_suites(repo, run_id)
    dest = suites_path(task, rep)
    if not source.exists():
        return "no suites found"
    if sha256(dest) == sha256(source):
        return "kept"
    replaced = dest.exists()
    SUITES.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    # Baseline results scored on the old file record its hash, so the report stops
    # pairing them with this run instead of comparing across different tests.
    return "replaced older suites" if replaced else "kept"


def generated_run_id(task: str, rep: int) -> str | None:
    path = RESULTS / f"{task}-generated-{rep}.json"
    return json.loads(path.read_text()).get("run_id") if path.exists() else None


def resolve_model(model: str) -> dict[str, str | None]:
    """What `--model` names today, from one tiny `claude -p` call, and the CLI version.

    An alias such as `haiku` moves to a newer model when one is released, so the alias
    alone does not say which model a result came from.
    """

    def ask(*args: str) -> str | None:
        try:
            proc = subprocess.run(
                ["claude", *args], capture_output=True, text=True, timeout=180, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return proc.stdout if proc.returncode == 0 else None

    model_id = None
    if out := ask("-p", "--model", model, "--output-format", "json", "Reply with OK."):
        try:
            ids = sorted(json.loads(out).get("modelUsage") or {})
        except (json.JSONDecodeError, AttributeError):
            ids = []
        model_id = ",".join(ids) or None
    version = ask("--version")
    return {"model_id": model_id, "claude_version": version.strip() if version else None}


DEFAULT_BASE_URL = "http://localhost:11434/v1"


def resolve_local_model(model: str, base_url: str) -> dict[str, str | int | None]:
    """What a local model is: its digest, size, quantization and the context it runs with.

    The tag alone (`qwen2.5-coder:7b`) can be re-pulled as different weights, and the
    context length is a server setting that silently truncates prompts, so a result
    records all of these. Asked of Ollama's native API, then of llama.cpp's
    (`llama-server`); other servers leave them None.
    """
    root = base_url.rstrip("/").removesuffix("/v1")

    def call(path: str, body: dict | None = None) -> dict | None:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            root + path, data=data, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as resp:
                payload = json.loads(resp.read())
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    # A one-word completion loads the model, so /api/ps can report its context length.
    call(
        "/v1/chat/completions",
        {"model": model, "messages": [{"role": "user", "content": "OK"}], "max_tokens": 1},
    )
    info: dict[str, str | int | None] = {"base_url": base_url}
    show = call("/api/show", {"model": model}) or {}
    details = show.get("details") or {}
    info["parameter_size"] = details.get("parameter_size")
    info["quantization"] = details.get("quantization_level")
    tags = call("/api/tags") or {}
    digests = [m.get("digest") for m in tags.get("models") or [] if m.get("name") == model]
    info["model_id"] = f"{model}@{digests[0][:12]}" if digests and digests[0] else None
    loaded = [m for m in (call("/api/ps") or {}).get("models") or [] if m.get("name") == model]
    info["context_length"] = loaded[0].get("context_length") if loaded else None
    version = call("/api/version") or {}
    info["server_version"] = f"ollama {version['version']}" if version.get("version") else None
    if info["model_id"] is None:
        props = call("/props")
        if props and props.get("model_path"):
            info.update(_llama_cpp_model(props, call("/v1/models") or {}))
    return info


_QUANT = re.compile(r"(?i)(?:^|[-_.])((?:I?Q\d(?:_[A-Z0-9]+)*)|BF16|F16|F32)(?=[-_.]|$)")


def _llama_cpp_model(props: dict, models: dict) -> dict[str, str | int | None]:
    """What `llama-server` says about the model it serves: one GGUF file per server.

    There is no digest, so the model is named by its file and size in bytes, which a
    different download of the same name would almost surely change.
    """
    path = str(props["model_path"])
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    meta: dict = {}
    for entry in models.get("data") or []:
        if isinstance(entry, dict) and isinstance(entry.get("meta"), dict):
            meta = entry["meta"]
            break
    settings = props.get("default_generation_settings") or {}
    n_ctx = settings.get("n_ctx") or props.get("n_ctx")
    n_params = meta.get("n_params")
    quant = _QUANT.search(name.removesuffix(".gguf"))
    size = meta.get("size")
    return {
        "model_id": f"{name}@{size}" if size else name,
        "parameter_size": f"{n_params / 1e9:.1f}B" if isinstance(n_params, int | float) else None,
        "quantization": quant.group(1).upper() if quant else None,
        "context_length": n_ctx if isinstance(n_ctx, int) else None,
        "server_version": f"llama.cpp {props['build_info']}" if props.get("build_info") else None,
    }


def set_tasks(path: Path) -> None:
    """Read the tasks from `path` (tasks built by bench/lcb.py) instead of tasks/."""
    global TASKS
    TASKS = path.resolve()


def set_results(path: Path) -> None:
    """Point results, and the suites kept next to them, at `path`."""
    global RESULTS, SUITES
    # Absolute: the baseline arms pass the suites' path to agent-mcts, which runs in
    # the cell's work directory, so a relative --results would point nowhere.
    RESULTS = path.resolve()
    SUITES = RESULTS / "suites"


def run_cell(
    task: str,
    arm: str,
    rep: int,
    work_root: Path,
    nodes: int,
    model: str,
    resolved: dict[str, str | int | None] | None = None,
    agent: str = "claude",
) -> str:
    cell = f"{task}-{arm}-{rep}"
    result_path = RESULTS / f"{cell}.json"
    if result_path.exists():
        done = json.loads(result_path.read_text())
        if done.get("model") != model:
            return f"{cell}: already done with model {done.get('model')}, not {model}; skipped"
        return f"{cell}: already done"
    extra: list[str] = []
    source_run: str | None = None
    value = ARMS[arm]
    if arm == "single":
        nodes = 1
    search = f"max_nodes = {nodes}\nmax_cost_usd = 50.0\n"
    if arm in BASELINE_ARMS:
        suites = suites_path(task, rep)
        if not suites.exists():
            return f"{cell}: skipped, no {suites.relative_to(BENCH)}; run the generated arm first"
        # On the command line, not in the committed config: the attempts' worktrees
        # must not name the file they are scored on.
        extra = ["--generate-reuse", str(suites)]
        source_run = generated_run_id(task, rep)
        search += BASELINE_ARMS[arm].format(nodes=nodes)
    repo = work_root / cell
    if repo.exists():
        shutil.rmtree(repo)
    shutil.copytree(
        TASKS / task / "repo", repo, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache")
    )
    # Point pytest at tests/: agents leave scratch scripts such as test_manual.py at the
    # repo root, and one that fails on import would zero the reward of a good attempt.
    config = (
        f'agent = "{agent}"\nmodel = "{model}"\n\n[value]\n'
        f'command = "{PYTHON} -m pytest -q -p no:cacheprovider tests"\n'
        f"{value}\n[search]\n{search}"
    )
    if agent == "openai":
        config += f'\n[openai]\nbase_url = "{(resolved or {}).get("base_url")}"\n'
    (repo / ".agent-mcts.toml").write_text(config)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(
        repo,
        "-c",
        "user.name=bench",
        "-c",
        "user.email=bench@example.invalid",
        "commit",
        "-q",
        "-m",
        "task",
    )
    started = time.time()
    with (work_root / f"{cell}.log").open("w") as log:
        proc = subprocess.run(
            [AGENT_MCTS, "run", task_prompt(task), "-y", *extra],
            cwd=repo,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    wall = time.time() - started
    result = score_run(task, repo)
    result.update(
        task=task,
        arm=arm,
        rep=rep,
        wall_s=round(wall, 1),
        exit_code=proc.returncode,
        agent=agent,
        model=model,
        max_nodes=nodes,
        **(resolved or {}),
    )
    if arm == "generated" and result.get("run_id"):
        print(f"{cell}: suites {keep_suites(task, rep, repo, result['run_id'])}", flush=True)
    if source_run is not None:
        result["suites_from"] = source_run
    RESULTS.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(result, indent=2))
    return (
        f"{cell}: chose {result['chosen']} hidden {result['chosen_hidden']} in {wall / 60:.1f} min"
    )


def score_run(task: str, repo: Path) -> dict:
    from agent_mcts import project
    from agent_mcts.core import journal

    run_id = project.latest_run_id(repo)
    if run_id is None:
        return {"error": "no run", "nodes": [], "chosen": None, "chosen_hidden": None}
    tree = journal.load(project.journal_path(repo, run_id))
    total = hidden_total(task)
    nodes = []
    for node in tree.nodes.values():
        hidden = None
        if node.branch:
            with tempfile.TemporaryDirectory() as tmp:
                archive = subprocess.run(
                    ["git", "archive", node.branch], cwd=repo, capture_output=True, check=False
                )
                if archive.returncode == 0:
                    subprocess.run(["tar", "-x", "-C", tmp], input=archive.stdout, check=True)
                    hidden = hidden_score(task, Path(tmp))[0] / total
        nodes.append(
            {
                "id": node.id,
                "parent": node.parent_id,
                "depth": len(tree.path(node.id)) - 1,
                "status": node.status.value,
                "reward": node.reward,
                "test_score": node.test_score,
                "judge_score": node.judge_score,
                "generated_score": node.generated_score,
                "hidden": hidden,
                "cost_usd": node.cost_usd,
                "eval_cost_usd": node.eval_cost_usd,
                "duration_s": round(node.duration_s, 1),
                "expansion": node.expansion.rule if node.expansion else None,
            }
        )
    by_id = {n["id"]: n for n in nodes}
    best = tree.best()
    by_reward = tree.best_by_reward()
    sel = tree.selection
    return {
        "run_id": run_id,
        "hidden_total": total,
        "nodes": nodes,
        "chosen": best.id if best else None,
        "chosen_hidden": by_id[best.id]["hidden"] if best else None,
        "best_by_reward": by_reward.id if by_reward else None,
        "selection": sel.model_dump(mode="json") if sel else None,
        "selections_made": len(tree.selections),
        # The generated tests every node was scored on, to pair runs on equal tests.
        "suites_sha256": sha256(run_suites(repo, run_id)),
    }


def cmd_run(args: argparse.Namespace) -> None:
    if args.tasks_dir:
        set_tasks(Path(args.tasks_dir))
    args.tasks = args.tasks or task_names()
    work_root = Path(args.work).resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    cells = [(t, a, r) for r in range(1, args.reps + 1) for t in args.tasks for a in args.arms]
    resolved: dict[str, str | int | None]
    if args.agent == "openai":
        if not args.model:
            sys.exit("--agent openai needs --model, e.g. qwen2.5-coder:7b")
        resolved = resolve_local_model(args.model, args.base_url)
        set_results(Path(args.results) if args.results else local_results(args.model))
        print(
            f"model {resolved['model_id'] or args.model} "
            f"({resolved['parameter_size'] or '?'}, {resolved['quantization'] or '?'}), "
            f"context {resolved['context_length'] or 'unknown'}, "
            f"{resolved['server_version'] or args.base_url}; results in {RESULTS}",
            flush=True,
        )
        if not resolved["model_id"]:
            sys.exit(f"{args.model} is not available at {args.base_url}")
    else:
        args.model = args.model or "claude-haiku-4-5"
        if args.results:
            set_results(Path(args.results))
        resolved = resolve_model(args.model)
        print(
            f"model {args.model} is {resolved['model_id'] or 'unknown'}; "
            f"Claude Code {resolved['claude_version'] or 'unknown'}",
            flush=True,
        )
    # best-of-n reuses the tests its `generated` cell writes, so it goes second.
    for batch in (
        [c for c in cells if c[1] not in BASELINE_ARMS],
        [c for c in cells if c[1] in BASELINE_ARMS],
    ):
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [
                pool.submit(
                    run_cell, t, a, r, work_root, args.nodes, args.model, resolved, args.agent
                )
                for t, a, r in batch
            ]
            for future in futures:
                print(future.result(), flush=True)


def local_results(model: str) -> Path:
    slug = "".join(c if c.isalnum() or c in ".-_" else "-" for c in model)
    return RESULTS / "local" / slug


def cmd_collect_suites(args: argparse.Namespace) -> None:
    """Keep the suites of `generated` runs made before results/suites/ existed."""
    work_root = Path(args.work).resolve()
    for path in sorted(RESULTS.glob("*-generated-*.json")):
        run = json.loads(path.read_text())
        if run.get("run_id"):
            done = keep_suites(run["task"], run["rep"], work_root / path.stem, run["run_id"])
            print(f"{path.stem}: {done}")


def cmd_stamp(args: argparse.Namespace) -> None:
    """Record suite provenance in results made before `run` recorded it.

    `suites_sha256` is hashed from the run's own stored copy in its --work directory,
    so it shows what the run was scored on; baselines also get `suites_from`, the
    `generated` run of the same cell whose suites they reused.
    """
    for path in sorted(RESULTS.glob("*.json")):
        run = json.loads(path.read_text())
        if run.get("arm") not in ("generated", *BASELINE_ARMS) or not run.get("run_id"):
            continue
        for work in args.work:
            stored = run_suites(Path(work).resolve() / path.stem, run["run_id"])
            if stored.exists():
                run["suites_sha256"] = sha256(stored)
                break
        else:
            print(f"{path.stem}: no stored suites under any --work directory")
            continue
        if run["arm"] in BASELINE_ARMS:
            run["suites_from"] = generated_run_id(run["task"], run["rep"])
        path.write_text(json.dumps(run, indent=2))
        print(f"{path.stem}: {run['suites_sha256'][:12]}")


def cmd_rescore(args: argparse.Namespace) -> None:
    work_root = Path(args.work).resolve()
    for path in sorted(RESULTS.glob("*.json")):
        old = json.loads(path.read_text())
        new = score_run(old["task"], work_root / path.stem)
        old.update(new)
        path.write_text(json.dumps(old, indent=2))
        print(path.stem, old["chosen"], old["chosen_hidden"])


def cmd_report(args: argparse.Namespace) -> None:
    from report import main as report_main

    report_main(args.tasks, Path(args.results) if args.results else None)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(required=True)
    sub.add_parser("validate").set_defaults(fn=cmd_validate)
    p = sub.add_parser("run")
    p.add_argument("--work", required=True, help="scratch directory for the task repos")
    p.add_argument("--reps", type=int, default=2)
    p.add_argument("--jobs", type=int, default=3)
    p.add_argument("--nodes", type=int, default=5)
    # A full ID, not the `haiku` alias: the alias moved to a newer model on which every
    # task here is solved in one attempt (see "Which model" in README.md).
    # Default for claude: claude-haiku-4-5. Required for openai.
    p.add_argument("--model")
    p.add_argument("--agent", choices=["claude", "openai"], default="claude")
    p.add_argument("--base-url", default=DEFAULT_BASE_URL, help="for --agent openai")
    p.add_argument(
        "--results",
        help="results directory (default: results/, or results/local/<model>/ for --agent openai)",
    )
    p.add_argument("--tasks", nargs="+", help="default: every task in the tasks directory")
    p.add_argument(
        "--tasks-dir",
        help="tasks built outside the checkout, e.g. by bench/lcb.py (default: tasks/)",
    )
    p.add_argument(
        "--arms", nargs="+", default=[a for a in ARMS if a not in ("single", "adaptive")]
    )
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("collect-suites")
    p.add_argument("--work", required=True, help="the --work directory of the generated runs")
    p.set_defaults(fn=cmd_collect_suites)
    p = sub.add_parser("stamp")
    p.add_argument("--work", nargs="+", required=True, help="--work directories of the runs")
    p.set_defaults(fn=cmd_stamp)
    p = sub.add_parser("rescore")
    p.add_argument("--work", required=True)
    p.set_defaults(fn=cmd_rescore)
    p = sub.add_parser("report")
    p.add_argument("--tasks", nargs="+", help="only these tasks (default: all)")
    p.add_argument("--results", help="results directory (default: results/)")
    p.set_defaults(fn=cmd_report)
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
