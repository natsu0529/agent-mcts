"""LiveCodeBench problems as bench tasks: a stronger model's single attempt against a
local model with and without the search.

The problems come from LiveCodeBench release_v6 (`test6.jsonl`, contests from January to
April 2025, from AtCoder and LeetCode), pinned to one revision of the dataset. They are
not copied into this repository: `build` downloads them and writes one task per problem
into a directory outside the checkout, in the layout `run.py` expects:

    <out>/<task>/repo/      README.md (the statement), solution.py (a stub), tests/ (the examples)
    <out>/<task>/hidden/    every public and private test case, never shown to the agent
    <out>/<task>/prompt.md  what the agent is asked
    <out>/<task>/hidden_total

    python bench/lcb.py select                 # writes lcb_selection.json (done once)
    python bench/lcb.py build --out DIR        # downloads the data, writes the tasks
    python bench/lcb.py check --out DIR        # every stub fails, the examples run
    python bench/run.py run --tasks-dir DIR --work WORK --arms single ...
    python bench/lcb.py report RESULTS_DIR [RESULTS_DIR ...]

A problem counts as solved, as LiveCodeBench counts it, when its answer passes every
hidden test case. Each case runs with a time limit: LeetCode problems call the method in
the same process, AtCoder problems run `solution.py` with the input on stdin.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import pickle
import random
import shutil
import subprocess
import sys
import urllib.request
import zlib
from collections import defaultdict
from pathlib import Path

BENCH = Path(__file__).resolve().parent
SELECTION = BENCH / "lcb_selection.json"
REVISION = "0fe84c3912ea0c4d4a78037083943e8f0c4dd505"
DATA_URL = (
    "https://huggingface.co/datasets/livecodebench/code_generation_lite/resolve/"
    f"{REVISION}/test6.jsonl"
)
PER_CELL = 6
SEED = 2025

FUNCTIONAL_TIMEOUT_S = 6
STDIN_TIMEOUT_S = 10  # includes starting the interpreter

PROMPT = (
    "Solve the programming problem in README.md by writing solution.py as README.md "
    "describes. The tests in tests/ only check the examples from the statement. The "
    "solution is also judged on many hidden test cases, including large inputs at the "
    "limits of the constraints, so it must be correct and fast enough."
)

IMPORTS = (
    "from typing import *\n"
    "from collections import *\n"
    "from functools import *\n"
    "from itertools import *\n"
    "from heapq import *\n"
    "from bisect import *\n"
    "import math\n"
    "import string\n"
)

# Shared by the visible examples and the hidden tests. Kept small and dependency-free;
# it is copied next to each test file.
RUNNER = rf'''"""Runs one LiveCodeBench test case against solution.py."""

from __future__ import annotations

import importlib.util
import json
import math
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FUNCTIONAL_TIMEOUT_S = {FUNCTIONAL_TIMEOUT_S}
STDIN_TIMEOUT_S = {STDIN_TIMEOUT_S}


def _same(got: object, want: object) -> bool:
    if isinstance(got, float) or isinstance(want, float):
        try:
            return math.isclose(float(got), float(want), rel_tol=1e-6, abs_tol=1e-6)
        except (TypeError, ValueError):
            return False
    if isinstance(got, (list, tuple)) and isinstance(want, (list, tuple)):
        return len(got) == len(want) and all(_same(g, w) for g, w in zip(got, want))
    return got == want


def _load_solution():
    spec = importlib.util.spec_from_file_location("solution", ROOT / "solution.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_functional(func_name: str, case: dict) -> None:
    args = [json.loads(line) for line in case["input"].split("\n")]
    want = json.loads(case["output"])

    def stop(signum, frame):
        raise TimeoutError(f"took longer than {{FUNCTIONAL_TIMEOUT_S}} s")

    signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, FUNCTIONAL_TIMEOUT_S)
    try:
        got = getattr(_load_solution().Solution(), func_name)(*args)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    assert _same(got, want), f"expected {{case['output'][:200]}}, got {{str(got)[:200]}}"


def _tokens(text: str) -> list[str]:
    return text.split()


def run_stdin(case: dict) -> None:
    try:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "solution.py")],
            input=case["input"],
            capture_output=True,
            text=True,
            timeout=STDIN_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError(f"took longer than {{STDIN_TIMEOUT_S}} s") from None
    assert proc.returncode == 0, f"exit code {{proc.returncode}}: {{proc.stderr[-500:]}}"
    got, want = _tokens(proc.stdout), _tokens(case["output"])
    same = len(got) == len(want) and all(
        g == w or _same(_num(g), _num(w)) for g, w in zip(got, want)
    )
    assert same, f"expected {{case['output'][:200]!r}}, got {{proc.stdout[:200]!r}}"


def _num(token: str) -> object:
    try:
        return float(token) if any(c in token for c in ".eE") else token
    except ValueError:
        return token


def run(meta: dict, case: dict) -> None:
    if meta["testtype"] == "functional":
        run_functional(meta["func_name"], case)
    else:
        run_stdin(case)
'''

TEST_FILE = """import json
from pathlib import Path

import pytest

from _lcb_runner import run

HERE = Path(__file__).resolve().parent
META = json.loads((HERE / "meta.json").read_text())
CASES = json.loads((HERE / "{cases}").read_text())


@pytest.mark.parametrize("case", CASES, ids=[f"case{{i}}" for i in range(len(CASES))])
def test_{name}(case):
    run(META, case)
"""

# Tests written during the search (generated suites) call solution.py their own way,
# often with subprocess.run and no timeout. An answer that never finishes would then
# hold the search until the value command's own timeout (600 s) for every suite. The
# conftest bounds every test: a subprocess.run without a timeout gets the stdin limit,
# and a test that spends more CPU time than that in-process is stopped.
CONFTEST = f"""import signal
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

TEST_TIMEOUT_S = {STDIN_TIMEOUT_S}
_run = subprocess.run


def _bounded_run(*args, **kwargs):
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = TEST_TIMEOUT_S
    return _run(*args, **kwargs)


subprocess.run = _bounded_run


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    if not hasattr(signal, "setitimer"):
        return (yield)

    def stop(signum, frame):
        raise TimeoutError("test used more than " + str(TEST_TIMEOUT_S) + " s of CPU time")

    old = signal.signal(signal.SIGVTALRM, stop)
    signal.setitimer(signal.ITIMER_VIRTUAL, TEST_TIMEOUT_S)
    try:
        return (yield)
    finally:
        signal.setitimer(signal.ITIMER_VIRTUAL, 0)
        signal.signal(signal.SIGVTALRM, old)
"""


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


class _StringsOnly(pickle.Unpickler):
    """Unpickles plain values only: a pickle that names any class or function is refused."""

    def find_class(self, module: str, name: str) -> object:
        raise pickle.UnpicklingError(f"refusing to load {module}.{name}")


def private_cases(row: dict) -> list[dict]:
    raw = row["private_test_cases"]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # The dataset stores most of them as a zlib-compressed pickle of a JSON string.
        blob = zlib.decompress(base64.b64decode(raw.encode()))
        text = _StringsOnly(io.BytesIO(blob)).load()
        if not isinstance(text, str):
            raise ValueError(f"{row['question_id']}: private tests are not a JSON string") from None
        return json.loads(text)


def task_name(row: dict) -> str:
    qid = str(row["question_id"])
    return f"lcb-{qid}" if row["platform"] == "atcoder" else f"lcb-lc{qid}"


def fetch(out: Path) -> Path:
    data = out / "_data" / "test6.jsonl"
    if not data.exists():
        data.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {DATA_URL}", flush=True)
        part = data.with_suffix(".part")
        with urllib.request.urlopen(DATA_URL, timeout=600) as resp, part.open("wb") as f:
            shutil.copyfileobj(resp, f)
        part.rename(data)
    return data


def cmd_select(args: argparse.Namespace) -> None:
    """Pick PER_CELL problems from each platform and difficulty, with a fixed seed."""
    rows = load_rows(Path(args.data))
    cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in rows:
        cells[(row["platform"], row["difficulty"])].append(row)
    rng = random.Random(SEED)
    picked = []
    for key in sorted(cells):
        pool = sorted(cells[key], key=lambda r: str(r["question_id"]))
        for row in rng.sample(pool, PER_CELL):
            picked.append(
                {
                    "task": task_name(row),
                    "question_id": str(row["question_id"]),
                    "platform": row["platform"],
                    "difficulty": row["difficulty"],
                    "contest_date": row["contest_date"][:10],
                    "title": row["question_title"],
                }
            )
    SELECTION.write_text(
        json.dumps(
            {
                "dataset": "livecodebench/code_generation_lite",
                "revision": REVISION,
                "file": "test6.jsonl",
                "seed": SEED,
                "per_cell": PER_CELL,
                "problems": picked,
            },
            indent=2,
        )
        + "\n"
    )
    print(f"{len(picked)} problems -> {SELECTION.relative_to(BENCH.parent)}")


def readme(row: dict, meta: dict) -> str:
    if meta["testtype"] == "functional":
        how = (
            "Complete the method in `solution.py`. It is called as "
            f"`Solution().{meta['func_name']}(...)` with the arguments of each test case."
        )
    else:
        how = (
            "Write `solution.py` as a program that reads the input from standard input "
            "and prints the answer to standard output, in the formats the statement gives. "
            "It is run as `python solution.py`."
        )
    how += (
        " Use only the Python standard library: third-party packages such as numpy are "
        "not installed where it is judged."
    )
    statement = row["question_content"].strip()
    return f"# {row['question_title']}\n\n{statement}\n\n## What to write\n\n{how}\n"


def stub(row: dict, meta: dict) -> str:
    if meta["testtype"] == "functional":
        starter = row["starter_code"].rstrip()
        return f"{IMPORTS}\n\n{starter}\n        raise NotImplementedError\n"
    return (
        "import sys\n\n\ndef main() -> None:\n    data = sys.stdin.read().split()\n"
        '    raise NotImplementedError\n\n\nif __name__ == "__main__":\n    main()\n'
    )


def write_task(row: dict, out: Path) -> str:
    name = task_name(row)
    public = json.loads(row["public_test_cases"])
    hidden = public + private_cases(row)
    testtype = public[0]["testtype"] if public else hidden[0]["testtype"]
    meta = {"testtype": testtype, **json.loads(row["metadata"] or "{}")}
    task = out / name
    if task.exists():
        shutil.rmtree(task)
    repo, tests, secret = task / "repo", task / "repo" / "tests", task / "hidden"
    tests.mkdir(parents=True)
    secret.mkdir(parents=True)
    (repo / "README.md").write_text(readme(row, meta), encoding="utf-8")
    (repo / "solution.py").write_text(stub(row, meta), encoding="utf-8")
    for folder, cases, label in ((tests, public, "examples"), (secret, hidden, "hidden")):
        (folder / "_lcb_runner.py").write_text(RUNNER)
        (folder / "meta.json").write_text(json.dumps(meta))
        (folder / f"{label}.json").write_text(json.dumps(cases))
        (folder / "conftest.py").write_text(CONFTEST)
        test = TEST_FILE.format(cases=f"{label}.json", name=label)
        (folder / f"test_{label}.py").write_text(test)
    (task / "prompt.md").write_text(PROMPT + "\n")
    (task / "hidden_total").write_text(f"{len(hidden)}\n")
    return name


def selected(data: Path) -> list[dict]:
    wanted = {p["question_id"] for p in json.loads(SELECTION.read_text())["problems"]}
    rows = [r for r in load_rows(data) if str(r["question_id"]) in wanted]
    if len(rows) != len(wanted):
        sys.exit(f"found {len(rows)} of the {len(wanted)} selected problems in {data}")
    return rows


def cmd_build(args: argparse.Namespace) -> None:
    out = Path(args.out).resolve()
    data = Path(args.data) if args.data else fetch(out)
    names = [write_task(row, out) for row in selected(data)]
    print(f"{len(names)} tasks in {out}")
    print("tasks: " + " ".join(sorted(names)))


def cmd_check(args: argparse.Namespace) -> None:
    """Each stub must fail its examples, and the examples must run (no harness errors)."""
    out = Path(args.out).resolve()
    bad = 0
    for task in sorted(p for p in out.iterdir() if (p / "repo").is_dir()):
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
            cwd=task / "repo",
            capture_output=True,
            text=True,
            check=False,
        )
        last = (proc.stdout.strip().splitlines() or ["(no output)"])[-1]
        ok = proc.returncode == 1 and "NotImplementedError" in proc.stdout and "error" not in last
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} {task.name}: {last}")
    sys.exit(1 if bad else 0)


SOLVED = 1 - 1e-9


def _rows(results: Path, selection: Path = SELECTION) -> list[dict]:
    """One row per answer: a `single` run's attempt, and a `generated` run's first
    attempt (what one run of the agent gives) and its search answer."""
    names = {p["task"]: p for p in json.loads(selection.read_text())["problems"]}
    rows = []
    for path in sorted(results.glob("lcb-*.json")):
        run = json.loads(path.read_text())
        if run.get("task") not in names:
            continue
        nodes = {n["id"]: n for n in run.get("nodes", [])}
        first = nodes.get("n1", {}).get("hidden")
        base = {
            "task": run["task"],
            "rep": run["rep"],
            "model": run.get("model"),
            "difficulty": names[run["task"]]["difficulty"],
        }
        if run["arm"] == "single":
            rows.append({**base, "setting": "single attempt", "hidden": first})
        elif run["arm"] == "generated":
            rows.append({**base, "setting": "single attempt", "hidden": first})
            rows.append(
                {
                    **base,
                    "setting": "tree search",
                    "hidden": run.get("chosen_hidden"),
                }
            )
    return rows


def _solved(rows: list[dict]) -> str:
    if not rows:
        return "-"
    k = sum((r["hidden"] or 0) >= SOLVED for r in rows)
    return f"{100 * k / len(rows):.0f}%"


def cmd_report(args: argparse.Namespace) -> None:
    rows = [r for d in args.results for r in _rows(Path(d), Path(args.selection))]
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["model"], r["setting"])].append(r)
    print("| model | setting | solved | easy | medium | hard | hidden tests passed | answers |")
    print("|---|---|---:|---:|---:|---:|---:|---:|")
    for (model, setting), rs in sorted(groups.items()):
        by = {d: [r for r in rs if r["difficulty"] == d] for d in ("easy", "medium", "hard")}
        mean = sum(r["hidden"] or 0 for r in rs) / len(rs)
        print(
            f"| {model} | {setting} | **{_solved(rs)}** | {_solved(by['easy'])} | "
            f"{_solved(by['medium'])} | {_solved(by['hard'])} | {100 * mean:.0f}% | {len(rs)} |"
        )
    print("\nsolved: the answer passes every hidden test case, as LiveCodeBench counts it.")


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("select")
    p.add_argument("--data", required=True, help="a downloaded test6.jsonl")
    p.set_defaults(fn=cmd_select)
    p = sub.add_parser("build")
    p.add_argument("--out", required=True, help="directory for the tasks, outside the checkout")
    p.add_argument("--data", help="test6.jsonl already downloaded (default: download it)")
    p.set_defaults(fn=cmd_build)
    p = sub.add_parser("check")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("report")
    p.add_argument("results", nargs="+", help="results directories of `run.py run`")
    p.add_argument(
        "--selection",
        default=str(SELECTION),
        help="the problems to count (default: lcb_selection.json; atcoder_selection.json "
        "for the tasks of atcoder.py)",
    )
    p.set_defaults(fn=cmd_report)
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
