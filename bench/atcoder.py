"""AtCoder problems published after Claude Opus 5.5 (released 2026-09-22) as bench tasks.

LiveCodeBench release_v6 (`lcb.py`) stops in April 2025, before the training cutoff of
the frontier model it is compared with, so that model may have seen its problems. These
come from AtCoder Beginner Contests 477-487 (2026-09-26 to 2026-12-05), after its release.

The statements and the examples come from AtCoder; the hidden tests are made here, not
taken from AtCoder's judge: a generator per problem
(`atcoder_gen.py`, random inputs plus inputs at the limits of the constraints), answered
by two solutions from its AtCoder editorials, which must agree on every input. Only
the generators, the editorial ids and a digest of each problem's cases are in the
repository; `fetch` downloads the statements and the editorials, and `build` writes the
tasks in the format `lcb.py` uses, so `run.py` and `lcb.py report` work unchanged.

    python bench/atcoder.py fetch --cache DIR      # task pages and editorials
    python bench/atcoder.py build --cache DIR --out TASKS
    python bench/lcb.py check --out TASKS
    python bench/run.py run --tasks-dir TASKS --work WORK --arms single ...
    python bench/lcb.py report --selection bench/atcoder_selection.json RESULTS_DIR

A problem counts as solved when its answer passes every hidden test case.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lcb
from atcoder_gen import GENERATORS, PLAN

BENCH = Path(__file__).resolve().parent
SELECTION = BENCH / "atcoder_selection.json"
BASE = "https://atcoder.jp"
AGENT = "agent-mcts-bench"
SEED = 2026


class _Statement(HTMLParser):
    """The English part of a task page as plain text, with the formulas as written."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0  # inside <span class="lang-en">
        self.out: list[str] = []
        self.pre = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        cls = dict(attrs).get("class") or ""
        if self.depth == 0:
            if tag == "span" and "lang-en" in cls.split():
                self.depth = 1
            return
        if tag == "span":
            self.depth += 1
        if tag == "h3":
            self.out.append("\n\n### ")
        elif tag == "pre":
            self.pre += 1
            self.out.append("\n```\n")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in ("p", "div", "ul", "ol", "section"):
            self.out.append("\n\n")
        elif tag == "br":
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.depth == 0:
            return
        if tag == "span":
            self.depth -= 1
        elif tag == "pre":
            self.pre -= 1
            self.out.append("\n```\n")

    def handle_data(self, data: str) -> None:
        if self.depth:
            self.out.append(data if self.pre else re.sub(r"\s+", " ", data))

    def text(self) -> str:
        text = "".join(self.out)
        text = re.sub(r"```\n\n+", "```\n", text)
        text = re.sub(r"\n\n+```", "\n```", text)
        text = re.sub(r"[ \t]+\n", "\n", text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse_task(page: str) -> dict:
    title = re.search(r'<span class="h2">\s*([^<]+?)\s*(?:<|$)', page)
    p = _Statement()
    p.feed(page)
    statement = p.text()
    samples = re.findall(
        r"<h3>Sample (Input|Output) (\d+)</h3>\s*<pre[^>]*>(.*?)</pre>", page, flags=re.S
    )
    ins = {n: html.unescape(t) for kind, n, t in samples if kind == "Input"}
    outs = {n: html.unescape(t) for kind, n, t in samples if kind == "Output"}
    examples = [{"input": ins[n], "output": outs[n]} for n in sorted(ins, key=int)]
    limit = re.search(r"Time Limit:\s*([\d.]+)\s*sec", page)
    return {
        "title": html.unescape(title.group(1)) if title else "",
        "statement": statement,
        "examples": examples,
        "time_limit_s": float(limit.group(1)) if limit else None,
    }


def get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode("utf-8")


def cached(cache: Path, name: str, url: str) -> str:
    path = cache / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(get(url), encoding="utf-8")
        time.sleep(1.0)  # be gentle with atcoder.jp
    return path.read_text(encoding="utf-8")


def task_url(task: str) -> str:
    contest = task.split("_")[0]
    return f"{BASE}/contests/{contest}/tasks/{task}?lang=en"


EDITORIAL_CODE = re.compile(r"<pre[^>]*>(.*?)</pre>", flags=re.S)


def editorial_url(task: str, editorial: str) -> str:
    return f"{BASE}/contests/{task.split('_')[0]}/editorial/{editorial}?lang=en"


def editorial_code(page: str, block: int) -> str:
    blocks = EDITORIAL_CODE.findall(page)
    return html.unescape(re.sub(r"<[^>]+>", "", blocks[block]))


def problems() -> list[dict]:
    return json.loads(SELECTION.read_text())["problems"]


def cmd_fetch(args: argparse.Namespace) -> None:
    cache = Path(args.cache).resolve()
    for p in problems():
        qid = p["question_id"]
        cached(cache, f"pages/{qid}.html", task_url(qid))
        for ref in p["references"]:
            cached(
                cache,
                f"editorials/{qid}_{ref['editorial']}.html",
                editorial_url(qid, ref["editorial"]),
            )
    print(f"{len(problems())} problems cached in {cache}")


def compiler() -> str:
    """A g++ that has <bits/stdc++.h>: Apple's clang has not."""
    if os.environ.get("CXX"):
        return os.environ["CXX"]
    for name in ("g++-16", "g++-15", "g++-14", "g++-13", "g++"):
        if shutil.which(name):
            return name
    sys.exit("no g++ found: set CXX to a g++ that has <bits/stdc++.h>")


def reference_commands(p: dict, cache: Path, work: Path) -> list[list[str]]:
    qid, cmds = p["question_id"], []
    for ref in p["references"]:
        page = (cache / "editorials" / f"{qid}_{ref['editorial']}.html").read_text()
        src = work / f"{qid}_{ref['editorial']}.{ref['lang']}"
        src.write_text(editorial_code(page, ref["block"]))
        if ref["lang"] == "py":
            cmds.append([sys.executable, str(src)])
            continue
        exe = src.with_suffix("")
        proc = subprocess.run(
            [compiler(), "-O2", "-std=c++20", str(src), "-o", str(exe)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode:
            err = proc.stderr[-2000:]
            sys.exit(f"{qid}: editorial {ref['editorial']} does not compile:\n{err}")
        cmds.append([str(exe)])
    return cmds


def answer(cmd: list[str], data: str) -> str:
    proc = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=120, check=False)
    if proc.returncode:
        raise RuntimeError(f"{cmd[-1]} exited {proc.returncode}: {proc.stderr[-500:]}")
    return proc.stdout


def hidden_cases(p: dict, examples: list[dict], cmds: list[list[str]]) -> list[dict]:
    """The examples plus generated inputs, each answered by every reference; the
    references must agree with each other, and with the statement on the examples."""
    qid = p["question_id"]
    rng = random.Random(f"{SEED}-{qid}")
    gen = GENERATORS[qid]
    inputs = [(e["input"], e["output"]) for e in examples]
    inputs += [(gen(rng, size), None) for size, k in PLAN.items() for _ in range(k)]
    cases = []
    for i, (data, want) in enumerate(inputs):
        outs = [answer(cmd, data) for cmd in cmds]
        if want is not None:
            outs.append(want)
        if any(o.split() != outs[0].split() for o in outs):
            sys.exit(f"{qid}: the references disagree on input {i}:\n{data[:300]}")
        cases.append({"input": data, "output": outs[0], "testtype": "stdin"})
    return cases


def digest(cases: list[dict]) -> str:
    h = hashlib.sha256()
    for c in cases:
        h.update(c["input"].encode())
        h.update(b"\0")
        h.update(" ".join(c["output"].split()).encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


def cmd_build(args: argparse.Namespace) -> None:
    cache, out = Path(args.cache).resolve(), Path(args.out).resolve()
    work = cache / "build"
    work.mkdir(parents=True, exist_ok=True)
    selection = json.loads(SELECTION.read_text())
    names, changed = [], False
    for p in selection["problems"]:
        qid = p["question_id"]
        task = parse_task((cache / "pages" / f"{qid}.html").read_text())
        cases = hidden_cases(p, task["examples"], reference_commands(p, cache, work))
        d = digest(cases)
        if p.get("digest") and p["digest"] != d and not args.record:
            sys.exit(f"{qid}: hidden tests differ from the recorded ones ({d} != {p['digest']})")
        if p.get("digest") != d:
            p["digest"], changed = d, True
        statement = re.sub(r"^Score\s*:\s*\d+ points\s*", "", task["statement"])
        row = {
            "question_id": qid,
            "question_title": task["title"],
            "question_content": statement,
            "platform": "atcoder",
            "public_test_cases": json.dumps(cases[: len(task["examples"])]),
            "private_test_cases": json.dumps(cases[len(task["examples"]) :]),
            "metadata": "{}",
            "starter_code": "",
        }
        names.append(lcb.write_task(row, out))
        print(f"{qid}: {len(cases)} hidden cases, digest {d}", flush=True)
    if changed and args.record:
        SELECTION.write_text(json.dumps(selection, indent=2) + "\n")
        print(f"recorded the digests in {SELECTION.relative_to(BENCH.parent)}")
    print(f"{len(names)} tasks in {out}")
    print("tasks: " + " ".join(sorted(names)))


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("fetch", help="download the task pages and the editorials")
    p.add_argument("--cache", required=True, help="a directory outside the checkout")
    p.set_defaults(fn=cmd_fetch)
    p = sub.add_parser("build", help="generate the hidden tests and write the tasks")
    p.add_argument("--cache", required=True)
    p.add_argument("--out", required=True, help="directory for the tasks, outside the checkout")
    p.add_argument("--record", action="store_true", help="store new digests in the selection")
    p.set_defaults(fn=cmd_build)
    p = sub.add_parser("show", help="print one cached task page as the agent will see it")
    p.add_argument("page")
    p.set_defaults(fn=lambda a: print(json.dumps(parse_task(Path(a.page).read_text()), indent=1)))
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
