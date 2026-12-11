# Benchmark: does the search reach better answers?

A small harness that compares what `agent-mcts` hands back under different settings,
scored by tests the agent never sees.

## How it works

- Each task in `tasks/<name>/` has:
  - `repo/`: what the agent gets. A spec (`README.md`), a stub, and a few visible tests.
    The visible tests (`pytest tests`) are the value command. A bug-fix task instead
    ships a small working library whose visible tests already pass, plus `prompt.md`,
    the bug report the agent is given in place of the default prompt.
  - `hidden/`: a thorough test suite that is never copied into the agent's repo. It
    scores every node of every run.
  - `reference.py` (or `reference/`, the fixed files at their repo paths): a solution
    that passes every hidden test, to show they are satisfiable. It is not shown to the
    agent either.
- `run.py run` copies `repo/` into a fresh git repository **outside this checkout**,
  runs `agent-mcts run` there, then scores each node's branch on the hidden tests.
- Arms differ only in `.agent-mcts.toml`: `tests` (value = visible tests), `judge`
  (`judge = true`), `generated` (`generate_tests = true`), `best-of-n` and `sequential`.
- The first attempt of any run (`n1`) is what a single agent run would have produced,
  so it serves as the no-search baseline. The `single` arm makes only that attempt
  (`max_nodes = 1`, whatever `--nodes` says), to see cheaply how hard a new task is.
  It is left out unless named in `--arms`.
- `best-of-n` is the same-budget baseline for `generated` ([#35]): every episode is a
  first attempt under the root (`root_width` = the budget, `max_depth = 1`), each told
  the approaches of the ones before it as in the search, so nothing is revised, and the
  best by reward is returned. It is scored on the very
  tests the `generated` run of the same task and repeat wrote (`--generate-reuse`), which
  `run` keeps in `results/suites/`, so the pair differs only in how the episodes were
  spent. `run` starts it after the `generated` cells. The report pairs the two per task
  and repeat, with the best best-of-N attempt by hidden score as an oracle row. A pair is
  left out, with the reason listed, when either run failed, an attempt has no hidden
  score, the model, budget or test file differ, or a run's answer is not the one today's
  selection rule returns (the `tablefmt` `generated` runs predate the v0.4.1 rule).
  Episodes and cost count every attempt, scored or not.
- `sequential` is the second same-budget baseline ([#36]): one chain in which each
  attempt revises the one before it with its failing test output (`root_width = 1`,
  `refine_width = 1`, `max_depth` = the budget, `give_up_after = 0`), and the best
  attempt along the chain by reward is returned. It reuses the same tests and is paired
  the same way.

[#35]: https://github.com/natsu0529/agent-mcts/issues/35
[#36]: https://github.com/natsu0529/agent-mcts/issues/36

## Running it

```bash
uv run python bench/run.py validate                       # references pass, stubs fail
uv run python bench/run.py run --work /some/scratch/dir   # every task x every arm x 2 repeats
uv run python bench/run.py report [--tasks semver duration]
```

`run` calls your real agent CLI and takes a few hours with the defaults. It skips
cells that already have a file in `results/`, so it can be stopped and restarted.
Useful options: `--reps`, `--jobs`, `--nodes`, `--model`, `--tasks`, `--arms`.

To add a baseline to `generated` runs that already exist, run only that arm; it reuses
their tests from `results/suites/`:

```bash
uv run python bench/run.py run --work /some/scratch/dir --arms best-of-n \
  --tasks semver duration --reps 10
```

To see how hard a new task is before spending a full run on it, make a few single
attempts. Each costs about as much as a first attempt, a few tens of cents with
`haiku`:

```bash
uv run python bench/run.py run --work /some/scratch/dir --arms single --tasks mytask --reps 5
uv run python bench/run.py report --tasks mytask
```

Runs made before `results/suites/` existed can have their tests copied in with
`run.py collect-suites --work <their --work dir>`.

### Which model

`--model` is passed to Claude Code as it is, and an alias such as `haiku` moves to a newer
model when one is released. On 2026-11-27 `haiku` resolved to `claude-haiku-5-5`, and on
that model single attempts (one episode each) passed every hidden test of `semver` and
`duration` (5 of 5 each), at about $0.03 per attempt. With `claude-haiku-4-5`, four
single attempts on `semver` passed 49-94% (mean 69%) at $0.12-0.49 per attempt, in line
with the measurements below, which were all made with `haiku` before that date and so
were most likely made with `claude-haiku-4-5`.

So the default is now the full ID `claude-haiku-4-5`, which keeps new runs comparable with
the ones below. `run` also records the ID the model resolved to (`model_id`) and the
Claude Code version in each result, and the report pairs two runs only when both have the
same `model_id`. Results made before 2026-11-27 have none.

### Local models

`--agent openai` runs the cells on a local model behind an OpenAI-compatible server (Ollama by default; `--base-url` for another). Its results go to `results/local/<model>/`, apart from the Claude runs, and so do the generated suites the baselines reuse.

```bash
OLLAMA_CONTEXT_LENGTH=32768 ollama serve
python bench/run.py run --work /tmp/bench-local --agent openai --model qwen2.5-coder:7b --jobs 1
python bench/run.py report --results bench/results/local/qwen2.5-coder-7b
```

A model tag can be pulled again as different weights, and Ollama cuts prompts to its context length without an error, so each result records `model_id` (the tag plus the first 12 characters of its digest), `parameter_size`, `quantization`, `context_length` (the one the server loaded the model with) and `server_version`. llama.cpp's `llama-server` has no digest, so there `model_id` is the GGUF file name and its size in bytes, and the rest comes from `/props` and `/v1/models`. Other servers leave these empty. Keep `--jobs` at 1 on a laptop: Ollama queues the requests anyway, and episodes that wait in the queue run into the timeout.

### Current models on llama.cpp (#84)

The local results above use `qwen2.5-coder`, a late-2024 family. Issue #84 repeats the 14B-against-32B question on current models, served by llama.cpp. On one 24 GB GPU (the RTX 4090 used above), Q4 GGUF files from `unsloth` on Hugging Face:

| model | file (`-hf`) | weights | runs |
|---|---|---:|---|
| `Qwen3.5-4B` | `unsloth/Qwen3.5-4B-GGUF:Q4_K_M` | 2.7 GB | `generated` |
| `Qwen3.5-9B` | `unsloth/Qwen3.5-9B-GGUF:Q4_K_M` | 5.7 GB | `generated`, `best-of-n` |
| `Qwen3.5-27B` | `unsloth/Qwen3.5-27B-GGUF:Q4_K_M` | 16.7 GB | `single` |
| `Qwen3.8-27B` | `unsloth/Qwen3.8-27B-GGUF:UD-Q4_K_M` | 16.6 GB | `single` |
| `Qwen4-35B-A3B` | `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M` | 35.2 GB, does not fit | skipped |

The single attempt of a smaller model is the first attempt (`n1`) of its `generated` runs, as before. The comparison that matters is `Qwen3.5-9B` with the search against `Qwen3.5-27B` and `Qwen3.8-27B` answering once.

For each model, in one terminal (inside `tmux`, so closing it does not stop the server):

```bash
llama-server -hf unsloth/Qwen3.5-9B-GGUF:Q4_K_M -c 32768 -ngl 99 -np 1 --port 8080
```

and in another:

```bash
python bench/run.py run --work ~/bench-work --agent openai --base-url http://localhost:8080/v1 \
  --model qwen3.5-9b-q4km --tasks cron duration glob mdinline --arms generated best-of-n \
  --nodes 5 --reps 10 --jobs 1 --results bench/results/local/qwen3.5-9b-q4km
```

Check, before the full run:

- **It fits.** `nvidia-smi` while the first cell runs: the model and its context must stay on the GPU. If a 27B does not fit with `-c 32768`, add `--cache-type-k q8_0 --cache-type-v q8_0`, then try `-c 16384`, and note the context, as for the 32B above.
- **The replies have files.** Run one cell first (`--reps 1 --tasks duration`) and look at `agent-mcts show` in its work directory. These models think before answering. If the replies run into the timeout or hold no `<File>` block, turn thinking off (`--reasoning-budget 0`, or `--chat-template-kwargs '{"enable_thinking": false}'` on builds that have it) and say so in the results.
- **The start line names the file.** `run` prints `model <file>@<bytes> (<size>, <quant>), context <n>, llama.cpp <build>`. If it says `unknown`, the server is not the one you meant.

`run` is resumable, so a stopped run continues where it left off. Each model's results then go into a measurement section here and a results PR, as for the earlier ones.

### Contest problems: a small local model with the search against a larger one

On a single 24 GB GPU, a user can run a larger model once, or a smaller one several times with the search. These tasks compare the two on contest problems:

- `qwen2.5-coder:14b`, single attempt: the first attempt (`n1`) of each `generated` run;
- `qwen2.5-coder:14b` with the tree search: the answer of each `generated` run;
- `qwen2.5-coder:32b`, single attempt: `single`. The 32B only just fits a 24 GB card, with no room for parallel attempts.

#### AtCoder problems from late 2026

`bench/atcoder.py` builds 18 tasks from AtCoder Beginner Contests 477 to 487 (2026-09-26 to 2026-12-05). These contests are recent, so no model compared here can have seen them in training.

- **Which problems:** tasks A to F of each contest. Two kinds are left out before drawing: tasks that accept more than one answer, and tasks whose editorials do not give solutions from at least two different editorials that build with the standard library alone. A and B count as easy, C and D as medium, E and F as hard, as LiveCodeBench rates AtCoder tasks. Six of each are drawn with a fixed seed; `atcoder_selection.json` lists them, with the rule.
- **The hidden tests are made here, not taken from AtCoder's judge.** `atcoder_gen.py` has a generator per problem: 12 small, 10 mid-sized and 3 inputs at the limits of the constraints, plus the statement's examples, 26 to 29 cases per problem. Two solutions from the problem's editorials on AtCoder answer each input, and they must agree with each other, and with the statement on the examples, or `build` stops. The editorial code is compiled with `g++` (`CXX` picks another; Apple's clang lacks `<bits/stdc++.h>`).
- **Same tests on every machine.** The generators are seeded, and `atcoder_selection.json` records a digest of each problem's cases. `build` stops if the cases it makes differ from the recorded ones.
- **Not committed here:** the statements and the editorial code belong to AtCoder and their authors. `fetch` downloads them, one page a second, into a cache outside the checkout.
- **What the agent sees:**
  - the statement, as `README.md`;
  - `solution.py`, a program that reads stdin;
  - the statement's examples, as `tests/`. Its `conftest.py` limits every test in that folder to 10 s, the generated suites' included: a `subprocess.run` without a timeout gets one, and a test that spends more CPU time than that in-process is stopped. Without it, a generated test that runs a never-ending answer holds the search for the value command's 600 s, once per suite.
- **Solved** means passing every hidden case, each within 10 s. Answers may use the Python standard library only, as the statement says.

```bash
python bench/atcoder.py fetch --cache ~/atcoder-cache
python bench/atcoder.py build --cache ~/atcoder-cache --out ~/atcoder-tasks
python bench/lcb.py check --out ~/atcoder-tasks          # every stub fails its examples
OLLAMA_CONTEXT_LENGTH=32768 ollama serve
# the 14B with the search (its first attempts give the single-attempt row)
python bench/run.py run --tasks-dir ~/atcoder-tasks --work /tmp/atc-14b \
  --agent openai --model qwen2.5-coder:14b --arms generated --nodes 5 --reps 2 --jobs 1 \
  --results bench/results/atcoder/qwen2.5-coder-14b
# the 32B, one attempt per problem
python bench/run.py run --tasks-dir ~/atcoder-tasks --work /tmp/atc-32b \
  --agent openai --model qwen2.5-coder:32b --arms single --reps 2 --jobs 1 \
  --results bench/results/atcoder/qwen2.5-coder-32b
python bench/lcb.py report --selection bench/atcoder_selection.json bench/results/atcoder/*
```

Caveat: the hidden tests are ours, not AtCoder's, so they may miss a case the official tests would catch. That makes answers look better, for every model alike.

#### LiveCodeBench release_v6

`bench/lcb.py` builds the same kind of task from 36 problems of [LiveCodeBench](https://livecodebench.github.io/) release_v6 (January to April 2025, six from each platform and difficulty, listed in `lcb_selection.json` with the dataset revision). `build` downloads that revision; LeetCode problems call the method in-process with a 6 s limit. `atcoder.py` reuses its task layout, runner and report. Its problems are older than the AtCoder set, so newer models may have seen them in training.

```bash
python bench/lcb.py build --out /tmp/lcb-tasks          # downloads ~130 MB once
python bench/lcb.py check --out /tmp/lcb-tasks
python bench/lcb.py report bench/results/lcb/*
```

## Results so far

`results/` holds one JSON file per run and `REPORT.md`, the output of `report` for each
measurement. Runs on local models are in `results/local/<model>/`, each with its own
`REPORT.md`.

### Eleventh measurement: current models on llama.cpp

2026-12-11 and 12, issue #84, runs in #90, results in #92. RTX 4090 (24 GB, WSL2), llama.cpp build `b1-758aae5`, Q4 GGUF files from `unsloth` loaded with `-m`, `-c 32768`, f16 KV cache, thinking off (`--reasoning-budget 0`). Every model used the sampling its model card gives for thinking off: `--temp 0.7 --top-p 0.8 --top-k 20 --min-p 0 --presence-penalty 1.5 --repeat-penalty 1.0`. Four tasks, five episodes, 10 runs per task, 40 per row.

| model | how it answers | cron | duration | glob | mdinline | all 40 | min per run |
|---|---|---:|---:|---:|---:|---:|---:|
| `Qwen3.5-4B` | first attempt (`n1` of `generated`) | 12% | 17% | 20% | 10% | 15% | |
| `Qwen3.5-4B` | search (`generated`) | 29% | 38% | 40% | 20% | **32%** | 6.5 |
| `Qwen3.5-9B` | first attempt (`n1` of `generated`) | 29% | 37% | 44% | 5% | 29% | |
| `Qwen3.5-9B` | search (`generated`) | 42% | 47% | 65% | 17% | **43%** | 8.0 |
| `Qwen3.5-9B` | best-of-5 (`best-of-n`) | 38% | 53% | 60% | 20% | **43%** | 6.7 |
| `Qwen3.8-27B` | once (`single`) | 86% | 53% | 42% | 13% | 49% | 3.6 |
| `Qwen3.5-27B` | once (`single`) | 93% | 68% | 89% | 30% | **70%** | 3.3 |

Differences over the 40 runs (95% Welch interval):

| | difference |
|---|---|
| `Qwen3.5-27B` once − `Qwen3.5-9B` search | +26.9 pt (+15.7 to +38.2) |
| `Qwen3.8-27B` once − `Qwen3.5-9B` search | +5.9 pt (−7.9 to +19.7) |
| `Qwen3.5-9B` search − `Qwen3.5-9B` best-of-5 | −0.1 pt (−5.1 to +5.0) |
| `Qwen3.5-4B` search − `Qwen3.5-9B` once | +2.7 pt (−6.1 to +11.4) |

- **The 14B-against-32B result does not carry over.** On `qwen2.5-coder` the 32B answering once scored no higher than the 14B's first attempt, so the search could pass it. Here `Qwen3.5-27B` answering once is far ahead of `Qwen3.5-9B` with the search, and faster.
- **The search still lifts each model.** Against its own first attempt: the 4B 28 runs better, 8 the same, 4 worse; the 9B 23, 13 and 4.
- **`Qwen3.8-27B` is the weaker 27B here.** 7 of its 40 replies held no usable `<File>` block and scored 0.
- **The test writer was cut off often.** Replies are capped at `generate_max_tokens = 8192` and a cut reply is not used: 77 of 120 for the 9B, 52 of 120 for the 4B. They were long suites, not loops. A first full 9B run with llama.cpp's default sampling lost fewer (49 of 120) and its search reached 48%, still 21.5 pt (+10.3 to +32.7) below the 27B; it is kept in `results/local/qwen3.5-9b-q4km-default-sampling/`.
- **`Qwen4-35B-A3B` was skipped:** its `UD-Q4_K_M` files are 35.2 GB.
- **The 4B's runs hit an out-of-memory stop** once, from a generated test on its brace expansion; the cell was rerun with the bench processes capped at 32 GB. Details in its `REPORT.md`.

VRAM with one request: 4B 5.0 GB, 9B 7.2 GB, `Qwen3.5-27B` 18.8 GB, `Qwen3.8-27B` 18.3 GB. Per-model reports: [4B](results/local/qwen3.5-4b-q4km/REPORT.md), [9B](results/local/qwen3.5-9b-q4km/REPORT.md), [Qwen3.5-27B](results/local/qwen3.5-27b-q4km/REPORT.md), [Qwen3.8-27B](results/local/qwen3.8-27b-q4km/REPORT.md).

### Tenth measurement: a 14B with the search against a 32B

2026-12-07, on the machine of the ninth measurement (RTX 4090, 24 GB, WSL2, Ollama
0.40.19, `--jobs 1`). On one 24 GB GPU a user can run a larger model once, or a smaller
one several times with the search. This compares the two, on the ninth measurement's
four tasks and on 18 recent AtCoder problems.

**The four tasks** ([#79](https://github.com/natsu0529/agent-mcts/issues/79)). 40 runs of
`qwen2.5-coder:32b` (`qwen2.5-coder:32b@b92d6a0bd47e`, 32.8B, Q4_K_M) in the `single`
arm, ten repeats of `cron`, `duration`, `glob` and `mdinline`, set against the ninth
measurement's 14B runs. The 32B loaded fully on the GPU only with context 16384,
`OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0`; the Ollama log shows no
prompt cut at that length. 15 minutes, no failed run. Results and report:
[`results/local/qwen2.5-coder-32b/`](results/local/qwen2.5-coder-32b/REPORT.md).

Hidden score, mean of ten runs per task:

| | cron | duration | glob | mdinline | all 40 |
|---|---:|---:|---:|---:|---:|
| 14B, first attempt of the `generated` runs | 55% | 36% | 46% | 17% | 38% |
| 14B, search with generated tests | 64% | 43% | 57% | 34% | **49%** |
| 14B, best-of-N with generated tests | 60% | 51% | 57% | 38% | **51%** |
| 32B, one attempt | 41% | 52% | 45% | 23% | 40% |

The runs of the two models are independent, so they are not paired. Difference in
hidden-test points, mean of the four per-task differences, with a 95% bootstrap
interval resampled within each task:

| | difference |
|---|---:|
| 14B search - 32B | +9.0 (+2.3 to +15.8) |
| 14B best-of-N - 32B | +11.0 (+4.8 to +17.3) |
| 14B first attempt - 32B | -1.8 (-9.0 to +5.5) |

Memory, each model loaded alone as it was run (`nvidia-smi`, 781 MiB in use with nothing
loaded):

| model | context | `ollama ps` | `nvidia-smi` |
|---|---:|---|---:|
| 14B | 32768 | 15 GB, 100% GPU | 15,827 MiB |
| 32B | 16384, flash attention, q8_0 KV cache | 21 GB, 100% GPU | 22,145 MiB |

**AtCoder** ([#73](https://github.com/natsu0529/agent-mcts/issues/73)). The 18 tasks of
`atcoder.py`, two repeats: the 14B in the `generated` arm (context 32768, 2 h 22 min, about
half of it scoring every attempt on the hidden cases) and the 32B in the `single` arm (the
settings above, 19 min). Results and report:
[`results/atcoder/`](results/atcoder/REPORT.md).

| | solved | easy | medium | hard | hidden tests passed |
|---|---:|---:|---:|---:|---:|
| 14B, first attempt | 31% | 92% | 0% | 0% | 58% |
| 14B, search with generated tests | 33% | 100% | 0% | 0% | 64% |
| 32B, one attempt | 33% | 100% | 0% | 0% | 54% |

What it shows:

- On the four tasks, the 14B with the search scored above the 32B, in about 70% of its
  memory. Answering once, the two models scored the same, so the gain comes from
  picking among attempts. The 32B was ahead only on `duration`.
- It costs time: a `generated` run of the 14B took 6.2 minutes on average, writing the
  tests included, against 0.3 minutes for an answer of the 32B.
- On AtCoder the comparison came out level. Both solved every easy problem and no
  medium or hard one; the 14B with the search and the 32B solved the same 12 runs, and
  the search solved one run its first attempt had not. The 14B's first attempt already
  matched the 32B there, which left the search nothing to add.
- On AtCoder, 8 of the search's 36 answers (on four medium and hard problems) failed
  exactly three hidden cases, as many as there are inputs at the limits of the
  constraints. That points to answers that are right but too slow; we have not checked
  it case by case. The generated tests use small inputs, so the search cannot see it.

Caveats: one model family; four small tasks, and 18 contest problems with two repeats;
one GPU. The 14B runs of the four tasks were made six days before the 32B's, with the
same Ollama version.

### Ninth measurement: a 14B local model

2026-12-01, `qwen2.5-coder:14b` (`qwen2.5-coder:14b@9ec8897f747e`, 14.8B, Q4_K_M, context
32768) on Ollama 0.40.19, a desktop GPU (RTX 4090, 24 GB) under WSL2, the model fully on
the GPU, `--jobs 1`. The same cells as the eighth measurement with only the model changed
([#57](https://github.com/natsu0529/agent-mcts/issues/57)): five episodes, ten repeats of
three arms on `cron`, `duration`, `glob` and `mdinline`. 120 runs, 6 hours in all, no
failed run.
Results and report: [`results/local/qwen2.5-coder-14b/`](results/local/qwen2.5-coder-14b/REPORT.md).

The question was whether a model that revises better lets the search pull ahead of
best-of-N. The 14B did not turn out to be that model, so the question stays open.

The writer produced 102 of the 120 generated suites. Sixteen writer episodes did not stop
writing and ran into the 900-second limit, which added 15 minutes to each of 11 runs,
close to half of the 6 hours; two more suites did not compile. In one repeat (`mdinline` 10) all three failed, so all
three arms of that repeat picked by the visible tests alone.

Hidden score, mean of ten runs per task:

| how the five episodes are spent | cron | duration | glob | mdinline | all 40 |
|---|---:|---:|---:|---:|---:|
| first attempt (each arm's) | 46-55% | 27-36% | 46-53% | 17-23% | 35-39% |
| best-of-N: five first attempts, picked by generated tests | 60% | 51% | 57% | 38% | **51%** |
| search with generated tests | 64% | 43% | 57% | 34% | **49%** |
| sequential: one attempt, four revisions in a line | 49% | 36% | 57% | 24% | **41%** |

Paired by task and repeat, 40 pairs (difference in hidden-test points with its 95%
interval, runs won, two-sided sign test):

| | difference | runs | p |
|---|---:|---|---:|
| search - best-of-N | -2.0 (-6.5 to +2.4) | 18 - 18 | 1.00 |
| search - sequential | +7.9 (+0.8 to +15.0) | 24 - 14 | 0.14 |
| best-of-N - sequential | +9.9 (+4.4 to +15.5) | 27 - 13 | 0.04 |

What it shows:

- The search was again level with best-of-N: 18 runs won each, 2 points apart, and the
  interval rules out a lead for the search of more than 2.4 points. That is the same
  picture as on the 7B and on Claude (fifth, seventh and eighth measurements).
- Revisions did not help the 14B either. A revision scored higher than its parent on the
  hidden tests no more often than lower (14 better, 17 worse in the search; 12 and 16 in
  the sequential chain). What changed from the 7B is that most revisions left the score
  where it was: 49 of 80 in the search and 132 of 160 in the chain. So this run does not
  test the search on a model that can revise; it adds a second model that cannot.
- Picking among attempts by generated tests still pays, though less than on the 7B, whose
  first attempts were weaker: from 35% for the first attempt to 51% with best-of-N (better
  in 28 of 40 runs, worse in 5), and from 38% to 49% with the search. The sequential chain
  gained 2 points over its first attempt.
- The 14B's first attempt (35-39%) scored higher than anything the 7B returned after five
  episodes (30%).
- The generated tests ranked attempts well: for pairs of attempts with different hidden
  scores, the higher reward went to the better one in 272 of 347 pairs in the search (39
  the other way, 36 ties).

For local models of this size the recommendation is best-of-N with generated tests: it
scores as well as the search and needs no revisions. Whether the tree earns its place needs a model whose revisions beat their
parents, which neither the 7B nor the 14B is.

### Adaptive widening on the same 7B cells (#58)

2026-12-02, the eighth measurement's setup (same model digest, Ollama 0.31.1, MacBook
Air, `--jobs 1`), one new arm: `adaptive`, the search with `widen = "adaptive"` and
`root_width = 5`. At each expansion after the first two first attempts, a bandit
(Thompson sampling) chose between a new first attempt and a revision, by how often each
kind had beaten the best reward so far. Each run was scored on the generated suites of
the eighth measurement's `generated` run of the same task and repeat, so it pairs with
all three earlier arms. 40 runs, 4 hours, no failed run. Results are in the same
directory; [`REPORT.md`](results/local/qwen2.5-coder-7b/REPORT.md) covers all four arms.

Hidden score, mean of ten runs per task:

| how the five episodes are spent | cron | duration | glob | mdinline | all 40 |
|---|---:|---:|---:|---:|---:|
| best-of-N | 30% | 27% | 48% | 15% | **30%** |
| search, fixed shape (`root_width = 3`, `refine_width = 2`) | 23% | 27% | 38% | 18% | **26%** |
| search, adaptive widening | 28% | 34% | 32% | 8% | **25%** |
| sequential | 17% | 29% | 22% | 8% | **19%** |

Paired by task and repeat, 40 pairs:

| | difference | runs | p |
|---|---:|---|---:|
| adaptive - best-of-N | -4.7 (-10.6 to +1.2) | 14 - 23 | 0.19 |
| adaptive - fixed search | -1.0 (-6.9 to +4.9) | 17 - 21 | 0.63 |

What it shows:

- Adaptive widening did not close the gap to best-of-N. It scored the same as the fixed
  search, within a point, and best-of-N stayed ahead.
- It barely changed the tree's shape. The runs spent 1.5 episodes on revisions on
  average, against 2 for the fixed search, and 39 of 40 revised at least once. Only one
  run became best-of-N outright. The most common shapes were widen-widen-widen-deepen-widen
  (10 runs) and widen-widen-deepen-widen-widen (9).
- The cause is the budget, not the bandit's estimates. With five episodes and two fixed
  first attempts, only three expansions are chosen. An arm that has never been tried
  has an expected payoff of 0.5 under a Beta(1, 1) prior, so the bandit spends about one of its three
  choices finding out that revisions do not pay, and has no budget left to use the
  answer. Revisions were again no help: 14 scored higher than their parent on the hidden
  tests and 27 lower, -2.1 points on average.
- Learning within one run needs a larger budget, or a prior learned across runs. For
  example, the arm statistics could be kept per model, so that a model whose revisions
  never pay starts out widening. Until one of those is measured, best-of-N with
  generated tests is the better use of five episodes on this model.

### Eighth measurement: a 7B local model

2026-11-30, `qwen2.5-coder:7b` (`qwen2.5-coder:7b@dae161e27b0e`, 7.6B, Q4_K_M, context
32768) on Ollama 0.31.1, a MacBook Air (M5, 24 GB), `--jobs 1`. Five episodes, ten repeats
of three arms on the four tasks where a 7B's first attempts varied most in a three-run
scan: `cron`, `duration`, `glob` and `mdinline`. The others were left out because the
first attempts sat at the floor (`deriv` 0%, `freebusy` and `semver` under 6%) or did not
move from the unedited stub (`tablefmt`). 120 runs, 11 hours in all, no failed run.
Results and report: [`results/local/qwen2.5-coder-7b/`](results/local/qwen2.5-coder-7b/REPORT.md).

The first start was stopped after four runs and its results discarded: on `mdinline`
most of the 168 hidden tests ran into the 5-second per-test limit, so scoring one attempt
took up to 14 minutes. The limit is now 1 second; every reference passes well within it,
and the slow attempts kept the same scores.

The writer produced 94 of the 120 generated suites; the other 26 did not compile or had
no code block. In one repeat (`mdinline` 5) all three failed, so all three arms of that
repeat picked by the visible tests alone.

Hidden score, mean of ten runs per task:

| how the five episodes are spent | cron | duration | glob | mdinline | all 40 |
|---|---:|---:|---:|---:|---:|
| first attempt (each arm's) | 8-12% | 11-21% | 13-15% | 2-7% | 9-13% |
| best-of-N: five first attempts, picked by generated tests | 30% | 27% | 48% | 15% | **30%** |
| search with generated tests | 23% | 27% | 38% | 18% | **26%** |
| sequential: one attempt, four revisions in a line | 17% | 29% | 22% | 8% | **19%** |

Paired by task and repeat, 40 pairs (difference in hidden-test points with its 95%
interval, runs won, two-sided sign test):

| | difference | runs | p |
|---|---:|---|---:|
| search - best-of-N | -3.7 (-9.4 to +2.1) | 16 - 23 | 0.34 |
| search - sequential | +7.5 (+1.0 to +13.9) | 25 - 11 | 0.03 |
| best-of-N - sequential | +11.1 (+5.0 to +17.3) | 26 - 12 | 0.03 |

What it shows:

- Picking among five attempts by generated tests roughly tripled the 7B's hidden score:
  from 10% for the first attempt to 30% with best-of-N (better in 31 of 40 runs, worse in
  2) and 26% with the search. This is the result a local-model user can use.
- The search was not distinguishable from best-of-N; if anything best-of-N was ahead, on
  three of the four tasks. On Claude the two were also level (fifth and seventh
  measurements).
- Revisions did not help this model. A revision scored higher than its parent on the
  hidden tests as often as lower (27 better, 27 worse in the search; 44 and 42 in the
  sequential chain), so episodes spent revising were worth less than fresh first
  attempts. That is why both best-of-N and the search beat the sequential chain.
- The 7B's generated tests ranked attempts well despite the failed suites: for pairs of
  attempts with different hidden scores, the higher reward went to the better one in 229
  of 316 pairs in the search (24 the other way, 63 ties).
- The scores stay low in absolute terms: the best attempt in any tree averaged 30-34%.
  A model that revises better (14B and up) is the next thing to measure.

### Seventh measurement: two harder tasks on claude-haiku-4-5

2026-11-28, `claude-haiku-4-5` (Claude Code 2.1.332), five episodes, five repeats of every
arm on two new tasks: `mdinline` (CommonMark inline emphasis and code spans) and
`freebusy` (free slots across time zones and DST changes). Both were built for [#43]: an
obvious approach exists that the visible tests accept and the hidden tests do not.

The first `mdinline` runs with generated tests were discarded: the test writer's reply
was cut at the first ``` anywhere, so all 15 suites, which test code spans, ended inside a
string literal and scored every attempt 0 ([#48]). The runs below were made with that
fix. 12 of the 15 new suites compiled; the other three were reported as writer errors and
those runs were scored on the remaining suites.

Hidden score of the answer each arm returned, mean of five runs:

| how the five episodes are spent | mdinline | freebusy | cost per run, mdinline |
|---|---:|---:|---:|
| one attempt (each arm's first attempt) | 65-82% | 76-92% | |
| search with the judge | 79% | 98% | $2.45 |
| best-of-N: five first attempts, picked by generated tests | 87% | 100% | $2.05 |
| sequential: one attempt, four revisions in a line | 84% | 93% | $4.74 |
| search with generated tests | 89% | 100% | $3.01 |

Paired by task and repeat on `mdinline` (difference in hidden-test points with its 95%
interval, runs won, two-sided sign test):

| | difference | runs | p |
|---|---:|---|---:|
| search - best-of-N | +1.8 (-2.4 to +6.0) | 3 - 2 | 1.00 |
| search - sequential | +4.9 (+0.7 to +9.0) | 5 - 0 | 0.06 |
| best-of-N - sequential | +3.1 (-0.2 to +6.4) | 4 - 1 | 0.38 |

What it shows:

- `freebusy` does not separate the arms: everything that picks among several attempts
  by generated tests reached 100%. Its first attempts vary widely (two passed the
  visible tests and 0% of the hidden ones), but five episodes were always enough.
- On `mdinline`, the search with generated tests beat the sequential chain in all five
  pairs. The interval excludes zero, but five pairs give p = 0.06 on the sign test, and
  this is one task. It is a reason to run more repeats there, not a result yet. Search
  and best-of-N were not distinguishable.
- The sequential chain cost the most on `mdinline` ($4.74 against $3.01), as on semver
  and duration: each revision resumes the session with its context.
- The judge picked worse than the generated tests on both tasks. For pairs of attempts
  with different hidden scores, the judge's reward put the better one higher in 49 of
  87; generated tests did in 76 of 86.
- For [#38]: with `first_attempt_stop = 0.8`, 6 of the 10 judge runs would have stopped
  after the first attempt, giving 79% at $1.15 per run against 89% at $2.21 for the
  full search. Most of the loss is one `freebusy` run whose first attempt passed the
  visible tests and got a judge score of 0.90 while passing 0% of the hidden tests; the
  search went on to 99%. This is the first time the threshold decided a run's outcome,
  and here it cost points.

[#38]: https://github.com/natsu0529/agent-mcts/issues/38
[#43]: https://github.com/natsu0529/agent-mcts/issues/43
[#48]: https://github.com/natsu0529/agent-mcts/pull/48

### Sixth measurement: sequential revision at the same budget

2026-11-25, same setup as the fifth measurement: for each of the 20 `generated` runs on
semver and duration, one `sequential` run, a single chain in which each attempt revises
the one before it with its failing test output, five episodes, no branching ([#36]).
Scored on the same, byte-identical suite files. With best-of-N this gives four ways to
spend the same budget:

| how the five episodes are spent | hidden score | better / worse than its first attempt | cost per run |
|---|---:|---|---:|
| one attempt (a single agent run) | 83-88% | | |
| best-of-N: five first attempts, each told the earlier approaches | 93% | 11 / 1 | $1.78 |
| sequential: one attempt, four revisions in a line | 92% | 19 / 0 | $2.34 |
| search: the tree | 93% | 16 / 2 | $2.01 |

Paired by task and repeat (difference in hidden-test points with its 95% interval, runs
won, two-sided sign test):

| | difference | runs | p |
|---|---:|---|---:|
| search - best-of-N | +0.1 (-3.7 to +3.9) | 11 - 8 | 0.65 |
| search - sequential | +1.5 (-2.5 to +5.5) | 12 - 6 | 0.24 |
| best-of-N - sequential | +1.5 (-2.6 to +5.6) | 9 - 6 | 0.61 |

What it shows:

- No pair of the three differs detectably on these two tasks at five episodes. The
  intervals span about ±4 points, so differences of a few points either way remain
  possible.
- Revising with the failing tests improves on the starting attempt: the chain beat its
  first attempt in 19 runs of 20 and was never below it (+8.3 points, from first
  attempts that happened to be weaker, 83%). Within this measurement, the diverse
  first attempts of best-of-N ended at a similar score.
- What all three have in common is several attempts and a pick by generated tests.
  These runs cannot say which ingredient matters most beyond that.
- Cost per run: best-of-N $1.78, search $2.01, sequential $2.34. Revisions resume the
  session and carry its context. Test writing, shared by all arms, is left out.
- The caveats of the fifth measurement apply: an imperfect scorer (no suite passes
  completely on the reference; leaving out `duration` repeat 5, whose suite does not
  collect, moves search - sequential from +1.5 to +1.4 points), two tasks, one model,
  five episodes.

### Fifth measurement: best-of-N at the same budget

2026-11-25, v0.4.1 plus `--generate-reuse`, Claude Code with `haiku`, 5-episode budget.
For each of the 20 `generated` runs of the third measurement (semver and duration, 10
each), one `best-of-n` run: five first attempts under the root and no revisions, scored
on the very tests that run wrote ([#35]). The suite file is byte-identical across each
pair (`suites_sha256` in the results). The five attempts are not independent samples:
as in the search, each is told the approaches of the attempts before it and asked to
take a different one, the stronger of the two baselines #35 discussed.

| | search better | same | best-of-N better | search | best-of-N | difference (95% interval) | p | cost per run |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| duration | 7 | 1 | 2 | 96% | 96% | +0.4 (-2.2 to +3.0) pt | 0.18 | $1.57 / $1.59 |
| semver | 4 | 0 | 6 | 90% | 91% | -0.3 (-8.3 to +7.8) pt | 0.75 | $2.45 / $1.98 |
| both | 11 | 1 | 8 | 93% | 93% | +0.1 (-3.7 to +3.9) pt | 0.65 | $2.01 / $1.78 |

Difference: search minus best-of-N on the hidden tests, paired by task and repeat; p:
two-sided sign test. Cost leaves out writing the tests, which each pair shares.

What it shows:

- No difference between the search and best-of-N was detected on these two tasks at
  five episodes. The interval, about ±3.8 points, is wide enough to hide a real
  difference of a few points either way. The search cost about 13% more per run.
- Best-of-N improved on its own first attempt about as often as the search: better in
  11 runs and worse in 1 (+4.6 points), against 16 and 2 (+4.8).
- The revisions in the search raised the hidden score 32 times in 40, yet the search
  did not end higher than best-of-N. These runs do not show that the tree or the
  revisions add anything over diverse first attempts picked by generated tests; they
  cannot rule it out either.
- The generated tests are an imperfect scorer. Run against the reference
  implementations, none of the 60 suites used here passes completely (mean 94% of
  their tests pass), and one suite of `duration` repeat 5 does not even collect. Both
  arms of a pair are scored on the same suites, and leaving that repeat out leaves the
  difference at +0.07 points.
- In these runs the path of the reused suite file sat in the `.agent-mcts.toml`
  committed to the task repository, where an attempt could have read it. The attempts'
  transcripts show the file only in directory listings, never its contents. The path is
  now passed on the command line instead.
- Two tasks, one model, five episodes. A larger budget, harder tasks or another model
  may change this.

### Fourth measurement: a vague bug report

2026-11-22, v0.4.0, Claude Code with `haiku`, 5-episode budget, 10 runs per arm. The
`tablefmt` task is a small table-printing library and a user's bug report: "Columns
don't line up when cells contain Japanese", with one misaligned example. There is no
spec. The cause is `len()` used as display width in four places (column widths,
padding, truncation, wrapping); file names from macOS can also hold decomposed
characters whose combining marks take no width. The visible tests pass before any fix,
so the tests-only arm has nothing to search on and was not run. 71 hidden tests; the
unfixed library passes 29 (41%), a fix of the reported symptom alone about 70%.

| | runs | better | same | worse | first attempt | answer returned | cost per run |
|---|---|---|---|---|---|---|---|
| search, with judge | 10 | 3 | 7 | 0 | 91% | 93% | $1.67 |
| search, with generated tests (v0.4.0) | 10 | 0 | 0 | 10 | 88% | 41% | $2.20 |
| the same trees, picked with the baseline rule | 10 | 4 | 6 | 0 | 88% | 93% | |

What it shows:

- Generated tests failed in a systematic way. Every run, the test writer checked
  alignment by the character position of `|` in each line, which is the same mistake as
  the bug. Those tests pass on the unfixed code and fail on a correct fix, so the
  untouched repository scored highest and v0.4.0 returned it in all 10 runs, although
  the trees held attempts at 92% to 100%.
- Among the attempts themselves the generated tests were not wrong, only blind: of 54
  pairs that differ on the hidden tests they ranked 14 correctly, tied 40 and got none
  backwards.
- Since then the untouched repository is offered only when every attempt does worse on
  the project's own tests, and a warning says when the judge or the generated tests
  preferred it. Recomputed on the same ten trees, the answer improves on the first
  attempt in 4 runs and is never worse (88% to 93%), level with the judge.
- The judge did well here: it reads the diff instead of running tests, so the shared
  misunderstanding did not affect it. It rarely improved on the first attempt, which
  almost always scored 92% (every attempt missed only the combining marks).
- Generated tests are only as good as the writer's understanding of the task. When the
  task is about a misunderstanding the writer shares, they reward the bug.

### Third measurement: generated tests, 20 runs per setting

2026-11-22, v0.3.0 plus `generate_tests` (not yet released), Claude Code with `haiku`
for every role, 5-episode budget. The same two tasks as the second measurement
(below), 20 runs per arm. Runs 1-5 of `tests` and `judge` are the second measurement's.

The answer each run returned, against that run's own first attempt:

| | runs | better | same | worse | mean change | worst answer | wall time | cost per run |
|---|---|---|---|---|---|---|---|---|
| search, tests only | 20 | 1 | 18 | 1 | -0.6 pt | 39% | ~5 min | $0.43 |
| search, with judge | 20 | 11 | 5 | 4 | +5.4 pt | 68% | ~21 min | $1.81 |
| search, with generated tests | 20 | 16 | 2 | 2 | +4.8 pt | 81% | ~19 min | $2.44 |

Share of hidden tests passed, mean over runs:

| | first attempt | answer returned | best attempt in the tree |
|---|---|---|---|
| search, tests only | 84% | 83% | 84% |
| search, with judge | 83% | 88% | 91% |
| search, with generated tests | 88% | 93% | 94% |

What it shows:

- With generated tests the search beat a single attempt: better in 16 runs, worse in 2.
  If search made no difference, a split this lopsided would happen about once in 800
  (two-sided sign test, p = 0.001). The gain held on both tasks: `semver` 8 better,
  1 worse, +6.1 pt; `duration` 8 better, 1 worse, +3.6 pt. The two losses were small
  (-4 pt and -1 pt).
- Most of the gain comes from revisions, not from picking. A failing generated test is
  something concrete to fix: 32 of 40 revisions raised the hidden score (the judge arm:
  13 of 40), and in 13 of 20 runs the answer returned beat all three first attempts
  (the judge arm: 3 of 20).
- The reward ranks attempts better. Among attempts in the same run whose hidden scores
  differ, the higher reward went to the better one in 155 of 189 pairs, with 6 ties
  (judge: 119 of 170, with 11 ties). The answer returned was the best attempt in the
  tree in 14 of 20 runs (judge: 9).
- The judge arm's mean gain is about as large, but it comes from two runs whose first
  attempt was broken (19% and 37%, both rescued to 81% and 84%). Over the other 18 runs
  its mean change is +0.0 pt (9 better, 4 worse), and it still returned a 68% answer
  in place of a 91% first attempt.
- Writing the three suites cost $0.36-0.60 per run and took a few minutes. Revisions
  also do more work, so a run costs about a third more than with the judge.
- The limits: two tasks, both with a precise written spec, which is the easiest case for
  writing tests from the spec; one model; 20 runs per arm.

### Second measurement: harder tasks, five repeats

2026-11-21, v0.3.0, Claude Code with `haiku`, 5-episode budget, `judge_timeout_s = 900`.
Two tasks, five repeats per arm:

- `semver`: npm-style range matching (`^1.2.3`, `~1.2`, `1.x || >=2.0.0-rc.1`, hyphen
  ranges, the prerelease rule). The 79 hidden tests were generated from node-semver.
- `duration`: adding ISO 8601 durations to datetimes (month-end clamping, fractions,
  negative durations, strict syntax). 78 hidden tests.

Share of hidden tests passed:

| | mean | worst | episodes used | wall time |
|---|---|---|---|---|
| one attempt (the 20 first attempts) | 86% | 61% | 1 | ~4 min |
| search, tests only | 81% | 39% | 1.1 | ~5 min |
| search, with judge | 88% | 68% | 5 | ~23 min |

Each arm started from different first attempts, so the fairer comparison is within a
run: the answer the search returned against that run's own first attempt.

| | runs | better | same | worse | mean change |
|---|---|---|---|---|---|
| search, tests only | 10 | 0 | 9 | 1 | -2.2 pt |
| search, with judge | 10 | 4 | 4 | 2 | -0.1 pt |

What it shows:

- On these tasks the search did not beat a single attempt on average.
- The judge does rescue some failures that pass the visible tests: first attempts at
  73% and 85% became 86% and 90%. It also throws good answers away: in one `semver` run
  it replaced a 91% first attempt with a 68% one that it scored higher (0.91 against
  0.87).
- The judge's ranking is the limit. Among attempts that all pass the visible tests and
  differ on the hidden tests, it put the better one higher in 38 of 62 pairs, tied 4
  and got 20 wrong. The final head-to-head changed the pick in 1 of 10 runs (+1 pt).
- Revisions in the judge arm mostly held their ground: 7 better, 12 same, 1 worse,
  +1.0 pt on average.
- The tests-only search returned the first attempt unchanged in 9 of 10 runs, because
  that attempt already passed the visible tests. In the tenth the first attempt failed
  one visible test (61% hidden) and the second passed them all (39% hidden).
- The judge arm used 5x the episodes, about 5x the wall time and about 4x the cost the
  CLI reports ($1.83 against $0.44 per run).
- Ten runs per arm is still small; one run more or less changes the mean by a point or
  two.

The value command used to be `pytest -q`, which also collected scratch scripts the agent
left at the repo root (`test_manual.py`, `quick_test.py`). In two tests-only runs such a
script failed on import, so a good attempt got reward 0, and in one of them the search
swapped a 91% answer for a 68% one. The tests-only arm was re-run with `pytest tests`.
The judge arm was not: its attempts with scratch scripts all passed the visible tests,
so their rewards are the same under either command.

### First measurement: three easier tasks, two repeats

2026-11-21, v0.3.0, Claude Code with `haiku`, 5-episode budget, value command
`pytest -q`. Tasks `cron`, `deriv` and `glob`, two repeats per arm. Share of hidden tests
passed by the answer each setting offers:

| | mean | worst | episodes used | wall time |
|---|---|---|---|---|
| one attempt (the 12 first attempts) | 90% | 35% | 1 | ~3 min |
| search, tests only | 93% | 71% | 1.2 | ~3 min |
| search, with judge | 99% | 98% | 5 | ~21 min |

What it shows, and what it does not:

- The search with the judge never returned a bad answer; a single attempt did in 3 of
  12 runs. But all three bad first attempts were in the tests-only arm: every
  first attempt in the judge arm already scored 98% or more, so the judge never had a
  bad attempt to rescue.
- The tests-only search stops at the first attempt that passes the visible tests, so
  it used one episode in 5 of 6 runs and is close to a single attempt.
- The judge's scores are coarse: among attempts whose hidden scores differ, the higher
  reward went to the better one in 26 of 41 pairs. The final head-to-head comparison
  changed the pick in 2 of 6 runs and improved it both times.
- Revising an attempt that already passes the visible tests rarely helped (2 better,
  9 same, 1 worse of 12).
- This is weak evidence. Two repeats per cell cannot separate the effect from chance,
  and two of the three tasks are easy enough that the first attempt often scores
  98% or more. Harder tasks and more repeats are needed before changing defaults.
