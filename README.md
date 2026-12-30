# agent-mcts 🌳

[![Spark](https://spark.entire.vc/badges/natsu0529-agent-mcts/spark.svg?style=flat&theme=orange&metric=none)](https://spark.entire.vc/tools/natsu0529-agent-mcts?utm_source=github&utm_medium=readme&utm_campaign=badge&utm_content=flat-orange-none)

**Get more out of the coding model on your own GPU.**

A small local model rarely gets a task right on its first try. agent-mcts runs it on the same task several times, each attempt in its own git worktree, scores every attempt on your tests plus tests it writes from the task, revises the promising ones, and hands you the best. On `Qwen3.5-4B` (llama.cpp) that took the share of hidden tests passed from 15% to 32%, about what `Qwen3.5-9B` scores answering once; on the 9B, from 29% to 43% ([results](#does-it-help)). It does not stand in for a much bigger model: on the same 24 GB GPU, `Qwen3.5-27B` answering once scored 70%. If a bigger model fits, run that; the search gets more out of the model you can run. Everything stays on your machine: no API key, no per-token bill, and your code never leaves it.

![agent-mcts ui showing a search on qwen2.5-coder:7b: the tree of attempts coloured by score, the reward of each attempt, and the diff of the chosen one](docs/images/ui-run.png)

<sub>`agent-mcts ui` during a real search on `qwen2.5-coder:7b`: three first attempts, their revisions, each attempt's score, and the diff of the answer it offers.</sub>

```bash
uv tool install agent-mcts
llama-server -hf unsloth/Qwen3.5-9B-GGUF:Q4_K_M --no-mmproj -c 32768 -ngl 99 --port 11434 \
  --reasoning-budget 0 --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0 --presence-penalty 1.5
cd your-project                   # in another terminal
agent-mcts ui                     # New run → watch the tree grow → Apply… the answer
```

The same from a terminal: `agent-mcts run --model qwen3.5-9b "fix the date parser"`, then `agent-mcts apply` to stage the chosen attempt for you to review and commit.

It drives Claude Code the same way with `--agent claude` (measured with `haiku`), and Codex CLI with `--agent codex` (checked end to end with codex-cli 0.153.4, not benchmarked; [Supported agents](#supported-agents)).

> **Status: v1.0.** The whole loop (start a search, watch the tree, apply the answer) works from the browser or the terminal, with local models on llama.cpp or Ollama, with Claude Code, and with Codex CLI. Commands and settings keep their names until 2.0 ([Stability](docs/configuration.md#stability)). Built in the open; star the repo to follow along, or [jump in](#contributing).

## Local models in five minutes

With [llama.cpp](https://github.com/ggml-org/llama.cpp) installed (`brew install llama.cpp`, or a release build), serve a model as in the measurements:

```bash
llama-server -hf unsloth/Qwen3.5-9B-GGUF:Q4_K_M --no-mmproj -c 32768 -ngl 99 --port 11434 \
  --reasoning-budget 0 --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0 --presence-penalty 1.5
```

- **Port 11434** is where agent-mcts looks by default (Ollama's port). If Ollama is running, it already holds that port and `llama-server` will not start: quit Ollama, or serve on another port (`--port 8080`) and set `base_url = "http://localhost:8080/v1"` under `[openai]`.
- **`--no-mmproj`** skips the model's image encoder (about 0.9 GB), which a coding task does not use.
- **Thinking off and the model card's sampling** are what the measurements used. With thinking on, the test writer ran out of tokens.
- **Which model:** `Qwen3.5-4B` needs about 5 GB of VRAM, `Qwen3.5-9B` about 7 GB, at a 32k context. If `Qwen3.5-27B` fits (about 19 GB), it answering once scored above the 9B with the search; the search on the 27B has not been measured yet.
- **On a Mac or a small GPU, expect minutes per attempt.** On an M5 with 24 GB, the 9B wrote about 11 tokens a second, and a five-attempt run took over half an hour. None of its three test writers finished (two ran into their 15-minute limit), so that run was scored on the visible tests alone (`agent-mcts show n0` says when that happens). Start with the 4B there, or raise `generate_timeout_s` under `[value]`.

With [Ollama](https://ollama.com) instead, pull a model and raise its context: `OLLAMA_CONTEXT_LENGTH=32768 ollama serve` (its default is too short for most repositories, and it cuts prompts without an error). The Ollama measurements used `qwen2.5-coder`.

In your project, put the settings in `.agent-mcts.toml` so `agent-mcts run "<task>"` is all you type:

```toml
model = "qwen3.5-9b"         # agent = "local" is the default: llama.cpp, Ollama, vLLM, ...

[value]
command = "pytest -q"        # your test command; generated tests are on by default for local models

[search]
max_nodes = 5                # attempts per run, as in the measurements
# strategy = "best-of-n"     # every attempt a fresh one: scored as well, and can all run at once with -j
```

```bash
agent-mcts ui                          # the page opens in your browser: New run, then Apply…
```

Or from a terminal: `agent-mcts run "fix the date parser"`, then `agent-mcts apply`. A run started in a terminal shows up on the page too.

The model sees the repository's text files in its prompt and replies with whole files, so this suits small repositories and libraries. A bigger model helps more than the search: on one 24 GB GPU, `Qwen3.5-27B` answering once scored 70%, against 43% for `Qwen3.5-9B` with the search ([results](#current-models-on-one-24-gb-gpu)). The search lifts a model about one size up: `Qwen3.5-4B` with it scored about what the 9B does answering once. How the local-model adapter works and its limits: [docs/configuration.md](docs/configuration.md#local-models).

## Start, watch and apply in your browser

`agent-mcts ui` serves a page on `127.0.0.1` and opens it with a token in the URL.

- **New run**: the task, the agent, the model (a list from your Ollama or other server), tree search or best-of-N, the number of attempts, and generated tests. Before you start it checks that the server answers, the model is there and the test command is found, and it shows the same run as a command line. Stop ends a run as Ctrl-C would: the tree so far is kept, and `agent-mcts resume` continues it.
- **Apply…** on any attempt stages its changes in your working tree (`git merge --squash`). Nothing is committed: review with `git diff --cached`, then commit.

It follows a running search live:

- **the tree** as a graph, each attempt coloured by its score, the running one spinning, the answer it will offer ringed in gold;
- **the numbers**: attempts used, best score and its gain over your untouched code, elapsed time, tokens;
- **reward by attempt**: every attempt in the order it was made, first attempts and revisions apart, with the best so far;
- **each attempt**: its diff (against the start or its parent), its test output, the model's own summary, and the prompt it got;
- **two attempts side by side**: shift-click a second node.

If the GPU is on another machine, run `agent-mcts ui --no-browser` there and forward the port: `ssh -L 8765:127.0.0.1:8765 <gpu-host>`, then open the printed URL on your laptop. The terminal shows the same tree as text, if you prefer it.

The page can start processes that edit code, so it only does so on a loopback address. Every request needs the start-up token, and a request that starts, stops or applies must also come from the page itself, not from another site open in the same browser. `--read-only` turns those controls off. Any other `--host` is read-only too.

## Does it help?

### On local models

A small local model rarely gets a task right on its first try, and another attempt costs only time, so this is where picking among attempts pays most.

#### Current models on one 24 GB GPU

`Qwen3.5` and `Qwen3.8` Q4 GGUF files on llama.cpp, an RTX 4090, thinking off, the sampling each model card gives. The four tasks below, five episodes per run, 40 runs per setting, scored on hidden tests ([eleventh measurement](bench/README.md#eleventh-measurement-current-models-on-llamacpp)):

| model | VRAM | how it answers | hidden tests passed | time per run |
|---|---:|---|---:|---:|
| `Qwen3.5-4B` | 5.0 GB | first attempt | 15% | |
| `Qwen3.5-4B` | 5.0 GB | tree search with generated tests | **32%** | 6.5 min |
| `Qwen3.5-9B` | 7.2 GB | first attempt | 29% | |
| `Qwen3.5-9B` | 7.2 GB | tree search with generated tests | **43%** | 8.0 min |
| `Qwen3.5-9B` | 7.2 GB | best-of-N with generated tests | **43%** | 6.7 min |
| `Qwen3.8-27B` | 18.3 GB | one attempt | 49% | 3.6 min |
| `Qwen3.5-27B` | 18.8 GB | one attempt | **70%** | 3.3 min |

- **The search lifts each model by 14 to 17 points.** The 4B went from 15% to 32% (28 runs better, 4 worse), the 9B from 29% to 43% (23 better, 4 worse). The 4B with the search scored about what the 9B does answering once (+2.7 points, 95% interval −6.1 to +11.4).
- **It does not reach a model three times the size.** `Qwen3.5-27B` answering once scored 27 points above the 9B with the search (+15.7 to +38.2), in less time. If a bigger model fits your GPU, run that.
- **The tree and best-of-N are level again:** 43% each (−0.1 points, −5.1 to +5.0).
- **The test writer was often cut off.** Its replies are capped at 8192 tokens (`generate_max_tokens`), and these models wrote long suites: 77 of the 9B's 120 replies and 52 of the 4B's were cut and not used, so many runs ranked attempts on the visible tests alone. A higher cap may help the search; with llama.cpp's default sampling the 9B lost fewer suites and reached 48%, still 21 points below the 27B.

`Qwen4-35B-A3B` was planned but does not fit: its Q4 files are 35 GB.

#### Earlier: `qwen2.5-coder` on Ollama

Four tasks (cron expressions, ISO 8601 durations, glob matching, inline Markdown), five episodes per run, 40 runs per setting, generated tests on, scored on hidden tests the model never sees ([eighth and ninth measurements](bench/README.md#ninth-measurement-a-14b-local-model)):

| how the five episodes are spent | `qwen2.5-coder:7b` | `qwen2.5-coder:14b` |
|---|---:|---:|
| first attempt alone (a single run) | 9-13% | 35-39% |
| tree search with generated tests (the default) | **26%** | **49%** |
| best-of-N: five first attempts, picked by generated tests | **30%** | **51%** |
| one attempt revised four times in a line | 19% | 41% |

- **Picking among attempts by generated tests is what helps.** The tree search and best-of-N both beat a single run by 10 to 20 points, and both beat revising one attempt in a line.
- **The tree and best-of-N are level.** Tree minus best-of-N was −3.7 points on the 7B (95% interval −9.4 to +2.1) and −2.0 on the 14B (−6.5 to +2.4), within noise. Neither model's revisions beat their parents more often than not, so a revision is worth about as much as a fresh attempt. The tree stays the default: it shows how each revision fared, and it is the shape that pays off on a model whose revisions do improve. Best-of-N (`strategy = "best-of-n"`) scores as well and can run all attempts at once. An adaptive rule that chooses between the two as it goes ([#58](https://github.com/natsu0529/agent-mcts/issues/58)) scored like the fixed tree on the 7B.
- **A bigger model starts higher.** The 14B's first attempt (35-39%) beat what the 7B returned after five episodes (30%).

Caveats: one model family, four small tasks, one GPU per size (a MacBook for the 7B, an RTX 4090 for the 14B).

#### A 14B with the search against a 32B

On one 24 GB GPU you can run `qwen2.5-coder:32b` once, or the 14B several times with the search. This older family came out the other way from the current models above: its 32B answering once scored no higher than the 14B's first attempt. The same four tasks and 40 runs per setting, on an RTX 4090 ([tenth measurement](bench/README.md#tenth-measurement-a-14b-with-the-search-against-a-32b)):

| | hidden tests passed | VRAM | time per run |
|---|---:|---:|---:|
| `qwen2.5-coder:14b`, first attempt | 38% | 15.8 GB (context 32k) | |
| `qwen2.5-coder:14b`, tree search with generated tests | **49%** | 15.8 GB (context 32k) | 6.2 min |
| `qwen2.5-coder:14b`, best-of-N with generated tests | **51%** | 15.8 GB (context 32k) | |
| `qwen2.5-coder:32b`, one attempt | 40% | 22.1 GB (context 16k) | 0.3 min |

- **Answering once, the two models scored the same:** 38% and 40%.
- **With the search, the 14B scored 9 points above the 32B** (95% interval +2.3 to +15.8), and 11 points with best-of-N (+4.8 to +17.3). The 32B was ahead on one task of the four (ISO 8601 durations).
- **It costs time.** A search run took 6.2 minutes on average, writing the tests included; the 32B answered in about 20 seconds.
- **The 32B only just fits.** It loaded fully on the GPU only with a 16k context, flash attention and a q8_0 KV cache, which leaves no room for a second model or a longer prompt. No prompt in these runs was cut at 16k.

On 18 recent AtCoder problems the comparison came out level: the 14B with the search and the 32B solved the same 12 of 36 runs, all of them easy problems, and neither solved a medium or hard one. Where the 14B's first attempt already matches the larger model, the search has nothing to add.

### With Claude Code

With generated tests, yes, on tasks with a written spec; on a vague bug report, so far only as much as the judge ([bench/](bench/README.md), Claude Code with `haiku`, 5-episode budget). Each answer is scored on hidden tests the agent never sees, and compared with the first attempt of the same run, which is what a single agent run would have returned. Two tasks with a spec (npm semver ranges, ISO 8601 durations), 20 runs per setting:

| | answer better than the first attempt | same | worse | mean change | worst answer | wall time | cost per run |
|---|---:|---:|---:|---:|---:|---:|---:|
| agent-mcts, tests only | 1 | 18 | 1 | −0.6 pt | 39% | ~5 min | $0.43 |
| agent-mcts, with `--judge` | 11 | 5 | 4 | +5.4 pt | 68% | ~21 min | $1.81 |
| agent-mcts, with `--generate-tests` | **16** | 2 | **2** | +4.8 pt | **81%** | ~19 min | $2.44 |

What the per-run numbers show:

- **Generated tests beat a single run.** Before the search, an agent writes tests from the task and the code as it stands; every attempt is then scored on them. The answer improved in 16 of 20 runs and got worse in 2, by 1 and 4 points. Mean share of hidden tests passed: 88% for the first attempt, 93% for the answer returned.
- **Revisions with test feedback help.** A failing generated test tells the next attempt what to fix: 32 of 40 revisions raised the hidden score, against 13 of 40 with the judge. In 13 of 20 runs the answer beat all three first attempts.
- **The same budget spent more simply did as well.** Five first attempts picked by the same generated tests (best-of-N) passed 93% of hidden tests, and one attempt revised four times in a chain passed 92%, against 93% for the tree. Over 20 paired runs no difference was detected: search minus best-of-N was +0.1 pt (95% interval −3.7 to +3.9), search minus the chain +1.5 pt (−2.5 to +5.5). So the gain over a single run is not yet shown to need the tree; a larger budget or harder tasks may change this. Details in [#35](https://github.com/natsu0529/agent-mcts/issues/35) and [#36](https://github.com/natsu0529/agent-mcts/issues/36).
- **The judge reads diffs, and that is not enough.** Its mean gain comes from rescuing two broken first attempts (19% and 37%). Over the other 18 runs it averaged +0.0 pt, and in one it replaced a 91% first attempt with a 68% one.
- **With the judge, two or three episodes are enough.** We cut the saved judge trees short: 36 runs over the bench tasks, including three from the first measurement. The search builds one attempt at a time, so a cut tree is the tree a shorter search would have built. Over these runs the gain stops after the second or third attempt. The best of the first two by reward passed 91.8% of hidden tests at $0.68 per run, the best of the first three 91.9% at $1.02, and the full five 91.3% at $1.82. With `--judge`, `-n 2` or `-n 3` gets the same answers at a third to a half of the cost. Since the root takes three first attempts, `-n 2` means two first attempts and no revision. With generated tests, keep 4 or more: the gain grows until the fourth attempt. Details in [#38](https://github.com/natsu0529/agent-mcts/issues/38).
- **Tests-only search is close to a single run.** It stops at the first attempt that passes the visible tests.

**A vague bug report is harder.** A third task gives the agent only a user's report that Japanese text misaligns a table (10 runs per setting). The test writer made the same mistake as the bug, measuring alignment in characters, so the unfixed code passed its tests and every fix failed them, and v0.4.0 returned the unfixed code in all 10 runs. agent-mcts now offers the unchanged code only when every attempt does worse on your own tests, and warns when the generated tests preferred it. On the same ten trees that gives 4 runs better than the first attempt and none worse (88% → 93%), level with the judge (3 better, none worse, 91% → 93%).

Caveats: three small tasks, one model, 10 to 20 runs per setting. Details in the [full report](bench/results/REPORT.md).

## Why

Coding agents and models answer in a **single linear pass**: act, observe, retry in place. A frontier model in the cloud gets away with it more often than not. A local model does not, but it costs nothing to ask again, so the obvious move is to ask several times and keep the answer that passes the most tests.

Research shows search over attempts helps: [SWE-Search (ICLR 2025)](https://arxiv.org/abs/2410.20285) reported a ~23% relative improvement on SWE-bench by adding MCTS on top of software agents. But that result lives in a research framework; agent-mcts brings it to the model and agent you already use:

- **Attempts scored by tests, not by guesswork.** Every attempt runs your test command; with `--generate-tests` an agent first writes extra tests from the task, so attempts can be told apart even when your suite is thin. Failing tests are fed into the next revision.
- **Bring your own model or agent.** Any OpenAI-compatible endpoint (Ollama, llama.cpp, vLLM, LM Studio), or an agent CLI in headless mode (`claude -p`, `codex exec`). The search engine never knows which one it drives.
- **Real MCTS.** UCT selection, expansion, evaluation, backup. On the measurements so far the tree scores level with best-of-N at the same budget ([Does it help?](#does-it-help)); both are a setting away.
- **State you can trust.** Every attempt is an isolated `git worktree` on its own branch. Your working tree is never touched until *you* apply a result.
- **Browser or terminal.** Watch the tree grow in `agent-mcts ui` or in your terminal. 100% Python, no Node build, no extra dependencies.

## With Claude Code or Codex

![agent-mcts in the terminal with Claude Code: searching, applying the best branch, and the resulting diff](demo/demo.gif)

```bash
uv tool install agent-mcts
cd your-project
agent-mcts run "fix the flaky test in tests/test_auth.py"
agent-mcts run --agent codex "fix the flaky test in tests/test_auth.py"
agent-mcts run --agent gemini "fix the flaky test in tests/test_auth.py"
```

The run auto-detects your installed agent and your test command, then shows the plan before spending anything:

```
Agent: claude · Value: pytest -x -q · Budget: 12 nodes / $10.00
Proceed? [y/N]
```

While searching, the tree grows live in your terminal (real output):

```
task: fix the flaky test in tests/test_auth.py
run 20260802-190219 · episodes 3/12 · cost $0.31/$10.00
✓ n0 [r=0.00 Q=0.42 N=4]
├── ✓ n1 [r=0.67 Q=0.78 N=2] mocked the clock in the auth fixture
│   └── ● n3 [r=? Q=0.00 N=0] expanding…
└── ✗ n2 [r=0.00 Q=0.00 N=1] sleep-based fix (tests timed out)
```

When it finishes (or when you Ctrl-C — MCTS is anytime, the partial tree is saved):

```bash
agent-mcts show        # inspect the tree; `show n3` prints a node's prompt, summary, evaluation
agent-mcts resume      # continue the latest run where it stopped (`resume -n 20` raises the budget)
agent-mcts apply       # stage the best node's changes (squash merge — you review and commit)
agent-mcts apply n2    # ...or pick a different branch
agent-mcts ui          # the same in the browser, and start, stop and apply runs there
```

## How it works

```
                ┌─────────────────────────────┐
                │        search engine        │   UCT selection · expansion
                │   (agent-agnostic, Python)  │   hybrid value fn · backup
                └──────────────┬──────────────┘
                               │ AgentBackend protocol
            ┌──────────────────┼──────────────────┐
            ▼                  ▼                  ▼
     claude adapter      codex adapter      local adapter
      (claude -p)        (codex exec)     (local models)
       verified          fake-tested         verified
```

- **Node = (git worktree, agent session).** Filesystem state branches via worktrees; conversation state branches via session forking (native on Claude Code, context-injection fallback elsewhere).
- **Value function = your tests.** Exit 0 scores 1.0; a failing run earns partial credit by pass ratio (read from pytest, jest, cargo test, go test and JUnit-style summaries), and the failing output is fed into children's revision prompts. `pytest` / `npm test` / `make test` are picked up automatically. Add `--generate-tests` to have an agent write extra tests from the task before the search and score every attempt on them too ([generated tests](docs/configuration.md#generated-tests)), or `--judge` to have an LLM score each attempt's diff ([LLM judge](docs/configuration.md#llm-judge)).
- **Every node is a git branch** (`agent-mcts/<run>/<node>`), so `apply` is an ordinary squash merge and everything is auditable after the fact. Worktrees are disposable; branches are the record.
- **Every state change is journaled** (append-only jsonl per run), so an interrupted search is still a valid, inspectable tree.

## Supported agents

| Agent | Headless | Session fork | Status |
|---|---|---|---|
| Claude Code | `claude -p` | native (`--fork-session`) | ✅ v0.1, verified |
| Codex CLI | `codex exec --json` | context injection | v0.2; checked end to end with codex-cli 0.153.4 (first attempts, revisions, `apply`), not benchmarked. With a ChatGPT login, pass a `--model` your plan includes |
| Local models (Ollama, llama.cpp, vLLM, ...) | OpenAI-compatible `/v1/chat/completions` | conversation copied in memory | ✅ v0.5, measured on llama.cpp with `Qwen3.5` 4B, 9B and 27B and on Ollama with `qwen2.5-coder` 7B, 14B and 32B ([setup](docs/configuration.md#local-models)) |
| Kimi CLI | `kimi -p` | context injection | planned |
| Gemini CLI | `gemini -p` (`--output-format stream-json`) | context injection | fake-tested (adapter and CLI search against a fake `gemini` binary); not yet checked end to end with a live Gemini CLI. Meters tokens, not dollars (budgeted by episode count) |
| OpenCode, ... | | | [adapter PRs welcome!](#contributing) |

## Configuration

With a local model, `.agent-mcts.toml` needs only the model; everything else has a default:

```toml
agent = "local"                   # the default; or "claude", "codex", "gemini"
model = "qwen3.5-9b"

[value]
command = "pytest tests/ -x -q"   # exit code + pass ratio → score in [0, 1]
generate_tests = true             # the default for local models: also score on tests written from the task

[search]
max_nodes = 20                    # episode budget
max_cost_usd = 10.0
parallelism = 3                   # episodes in flight at once (`-j`)
```

CLI flags (`--agent`, `-n`, `--max-cost`, `--value`, `--model`, `--agent-timeout`, `--generate-tests`, `--judge`, `-j/--parallel`) override the file.

> **Python projects managed with uv:** the value command runs inside fresh worktrees, which don't inherit your virtualenv — use `command = "uv run pytest -q"` (or pass `--value "uv run pytest -q"`) so each worktree resolves its own environment.

Every option, [generated tests](docs/configuration.md#generated-tests), the [LLM judge](docs/configuration.md#llm-judge), [parallel runs](docs/configuration.md#running-in-parallel), [resuming](docs/configuration.md#resuming-a-run) and how [failures, cost and timeouts](docs/configuration.md#failures-cost-and-timeouts) are handled: [docs/configuration.md](docs/configuration.md).

Search hyperparameters are first-class: this is built by an MCTS researcher and meant to double as a research harness for test-time search over real software tasks.

## Roadmap

- [x] **v0.1** — Claude Code adapter, UCT engine, worktree state, test-based value fn, live TUI
- [x] **v0.2** — Codex CLI adapter, episode-count budget for agents that report no dollar cost, recoverable timed-out and interrupted episodes
- [x] **v0.3** — LLM-as-judge value fn, final head-to-head selection, sibling ranking, `resume`, parallel expansion, selection policy knobs
- [x] **v0.4** — generated-tests value fn (`--generate-tests`), hidden-test benchmark in `bench/`
- [x] **v0.5** — local models: an OpenAI-compatible adapter for Ollama, llama.cpp and vLLM ([#50](https://github.com/natsu0529/agent-mcts/issues/50)) and a benchmark on a 7B and a 14B model; adaptive widening ([#58](https://github.com/natsu0529/agent-mcts/issues/58)); `agent-mcts ui`, a read-only page that follows the search live ([#59](https://github.com/natsu0529/agent-mcts/issues/59)). The answer to "does search beat best-of-N at the same budget?": on these models the two are level, and picking among attempts by generated tests is what helps ([On local models](#on-local-models))
- [x] **v0.6** — the whole loop in the browser: `agent-mcts ui` starts and stops runs, with the tree search or best-of-N as a choice (`strategy`, [#66](https://github.com/natsu0529/agent-mcts/issues/66)), and applies the answer ([#59](https://github.com/natsu0529/agent-mcts/issues/59)); a token cap on local test writers ([#65](https://github.com/natsu0529/agent-mcts/issues/65)); contest benchmarks (LiveCodeBench, recent AtCoder problems) and a 14B with the search against a 32B on one 24 GB GPU ([A 14B with the search against a 32B](#a-14b-with-the-search-against-a-32b))
- [x] **v1.0** — stable settings: the local agent as the default, `agent_timeout_s`, unknown config keys rejected, a clear stop when the test command cannot run, the reason shown when every attempt failed; Codex CLI checked end to end; measured on current models (`Qwen3.5` on llama.cpp, [#84](https://github.com/natsu0529/agent-mcts/issues/84)): the search lifts a model about one size up, and a much bigger model answering once beats it ([Current models](#current-models-on-one-24-gb-gpu))
- [ ] **Later** — the search on a 27B and a higher test-writer cap; harder tasks ([#43](https://github.com/natsu0529/agent-mcts/issues/43)) and an adaptive stop rule ([#38](https://github.com/natsu0529/agent-mcts/issues/38)) to find where revisions pay; Kimi CLI ([#2](https://github.com/natsu0529/agent-mcts/issues/2)) and Gemini CLI ([#3](https://github.com/natsu0529/agent-mcts/issues/3)) adapters, in-agent activation (`/tree` inside Claude Code via MCP), benchmark mode (same task, N agents, compare trees)

## Contributing

This project is **open source under the MIT license** and developed fully in the open — issues, design discussions, and PRs all happen here on GitHub. Contributions are welcome from day one.

The highest-impact contribution is an **agent adapter**: a few hundred lines implementing the [`AgentBackend` protocol](src/agent_mcts/adapters/base.py) for your favorite CLI agent, with no need to touch the search core. Use the [Claude Code adapter](src/agent_mcts/adapters/claude_code.py) as the reference, and the fake-binary pattern in [its tests](tests/test_claude_adapter.py) to keep CI free of API calls. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup.

Also welcome: bug reports, docs, benchmark tasks, and arguing with our UCT constants.

## License

[MIT](LICENSE) — do whatever you want, just keep the notice.
