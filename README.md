# agent-mcts 🌳

**Run your coding agent, or a local model, as a search over many attempts instead of a single one.**

On a local 7B model (`qwen2.5-coder:7b` on Ollama), picking the best of five attempts by tests an agent wrote from the task tripled the share of hidden tests passed, from about 10% to 30%; on the 14B it went from 35% to 51% ([local models](#on-local-models)). With Claude Code, on two tasks with a written spec, the answer agent-mcts returned beat its own first attempt, which is what a single Claude Code run would have returned, in **16 of 20 runs**, and was worse in 2. On average it passed 93% of the hidden tests instead of 88%, at about $2.44 and 19 minutes per run with `haiku` ([results and caveats](#does-it-help)).

```bash
uv tool install agent-mcts
agent-mcts run --generate-tests "implement the spec in README.md"
agent-mcts run --agent openai --model qwen2.5-coder:7b --generate-tests "implement the spec in README.md"
agent-mcts ui   # watch the search in the browser
```

`agent-mcts` is an open-source (MIT) test-time search harness that wraps a coding agent CLI with Monte Carlo Tree Search. Each attempt runs in its own git worktree and is scored on tests: yours, plus tests an agent writes from the task. The most promising attempts get revised, and your working tree is untouched until you `apply` a result. It is verified with Claude Code and with local models behind an OpenAI-compatible endpoint (measured on Ollama with `qwen2.5-coder` 7B and 14B; llama.cpp and vLLM speak the same API). A Codex CLI adapter ships too, so far tested only against a fake `codex` binary ([Supported agents](#supported-agents)).

![agent-mcts searching, applying the best branch, and the resulting diff](demo/demo.gif)

> **Status: v0.5.** Early but real — the full loop (search → live tree → apply) works today with Claude Code and with local models on Ollama, and `agent-mcts ui` shows the search in the browser. The Codex CLI adapter has only been tested against a fake `codex` binary. Built in the open; star the repo to follow along, or [jump in](#contributing) — early contributors shape the architecture.

## Does it help?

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

### On local models

A small local model rarely gets a task right on its first try, and another attempt costs only time, so this is where picking among attempts pays most. Four tasks (cron expressions, ISO 8601 durations, glob matching, inline Markdown), five episodes per run, 40 runs per setting, generated tests on, scored on hidden tests ([eighth and ninth measurements](bench/README.md#ninth-measurement-a-14b-local-model)):

| how the five episodes are spent | `qwen2.5-coder:7b` | `qwen2.5-coder:14b` |
|---|---:|---:|
| first attempt alone (a single run) | 9-13% | 35-39% |
| best-of-N: five first attempts, picked by generated tests | **30%** | **51%** |
| tree search with generated tests | 26% | 49% |
| one attempt revised four times in a line | 19% | 41% |

- **Picking by generated tests is what helps.** Best-of-N beat the single run by 20 points on the 7B and 16 on the 14B, and beat the revision chain on both (+11 and +10 points, sign test p = 0.03 and 0.04).
- **The tree did not beat best-of-N.** Search minus best-of-N was −3.7 points on the 7B (95% interval −9.4 to +2.1) and −2.0 on the 14B (−6.5 to +2.4). Neither model's revisions beat their parents more often than not, so revising the best attempt gains nothing over drawing a new one. An adaptive rule that chooses between the two as the search goes ([#58](https://github.com/natsu0529/agent-mcts/issues/58)) scored like the fixed tree on the 7B (25%).
- **So for local models, use best-of-N with generated tests**: set `root_width` equal to `max_nodes` (see [Quickstart](#local-models-in-five-minutes)). The tree search stays available for models whose revisions do improve on their parents.

Caveats: one model family, four small tasks, one GPU per size (a MacBook for the 7B, an RTX 4090 for the 14B).

## Why

Production coding agents (Claude Code, Codex, Kimi, ...) run a **single linear loop**: act, observe, retry in place. No branching, no backtracking, no principled exploration.

Research shows search helps: [SWE-Search (ICLR 2025)](https://arxiv.org/abs/2410.20285) reported a ~23% relative improvement on SWE-bench by adding MCTS on top of software agents. But that result lives in a research framework — there is no tool that brings it to the agent you already use.

`agent-mcts` closes that gap:

- **Bring your own agent.** A thin adapter layer speaks to each agent's headless mode (`claude -p`; `codex exec` untested against the real CLI; `kimi -p` planned), or, for local models, any OpenAI-compatible chat endpoint. The search engine never knows which agent it's driving.
- **Real MCTS.** UCT selection, expansion, evaluation, backup. Budget flows toward branches that look promising, away from dead ends. At a 5-episode budget on the bench, the tree has not yet beaten simpler ways of spending the same episodes ([Does it help?](#does-it-help)).
- **State you can trust.** Every node is an isolated `git worktree` + a forked agent session. Your working tree is never touched until *you* apply a result.
- **Terminal first, browser optional.** Watch the tree grow live in your terminal, or run `agent-mcts ui` for a local page with the tree as a graph, diffs and test output. 100% Python, no Node build, no new dependencies.

## Quickstart

```bash
uv tool install agent-mcts
cd your-project
agent-mcts run "fix the flaky test in tests/test_auth.py"
agent-mcts run --agent codex "fix the flaky test in tests/test_auth.py"   # untested with the real Codex CLI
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
agent-mcts ui          # a page in the browser: the runs, each tree as it grows, diffs side by side
```

`agent-mcts ui` serves a read-only page on `127.0.0.1` and opens it with a token in the
URL. It follows a running search live, so you can start a run in one terminal and watch it
there: the tree as a graph coloured by reward, each attempt's diff and test output, two
attempts side by side, and why the offered one was chosen. If the GPU is on another
machine, run `agent-mcts ui --no-browser` there and forward the port:
`ssh -L 8765:127.0.0.1:8765 <gpu-host>`, then open the printed URL on your laptop.

### Local models in five minutes

With [Ollama](https://ollama.com) installed:

```bash
ollama pull qwen2.5-coder:7b
OLLAMA_CONTEXT_LENGTH=32768 ollama serve     # Ollama's default context is too short for most repositories
```

Then, in your project, an `.agent-mcts.toml` with the setting that measured best on local models, best-of-N with generated tests:

```toml
agent = "openai"
model = "qwen2.5-coder:7b"

[value]
command = "pytest -q"        # your test command
generate_tests = true

[search]
max_nodes = 5
root_width = 5               # all five episodes are first attempts: best-of-N
```

```bash
agent-mcts ui                          # terminal 1: the page opens in your browser
agent-mcts run "fix the date parser"   # terminal 2: watch it appear and grow
agent-mcts apply                       # stage the chosen attempt, review, commit
```

How the local-model adapter works, and its limits (the whole repository goes into every prompt, so it suits small repositories): [docs/configuration.md](docs/configuration.md#local-models).

## How it works

```
                ┌─────────────────────────────┐
                │        search engine        │   UCT selection · expansion
                │   (agent-agnostic, Python)  │   hybrid value fn · backup
                └──────────────┬──────────────┘
                               │ AgentBackend protocol
            ┌──────────────────┼──────────────────┐
            ▼                  ▼                  ▼
     claude adapter      codex adapter     openai adapter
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
| Codex CLI | `codex exec --json` | context injection | v0.2, tested only against a fake `codex` binary |
| Local models (Ollama, llama.cpp, vLLM, ...) | OpenAI-compatible `/v1/chat/completions` | conversation copied in memory | ✅ v0.5, measured on Ollama with `qwen2.5-coder` 7B and 14B ([setup](docs/configuration.md#local-models)) |
| Kimi CLI | `kimi -p` | context injection | planned |
| Gemini CLI, OpenCode, ... | | | [adapter PRs welcome!](#contributing) |

## Configuration

Zero config required. When you need it, `.agent-mcts.toml`:

```toml
agent = "claude"                  # or "codex", or "openai" for a local model

[value]
command = "pytest tests/ -x -q"   # exit code + pass ratio → score in [0, 1]
generate_tests = true             # also score on tests an agent writes from the task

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
- [x] **v0.5** — local models: an OpenAI-compatible adapter for Ollama, llama.cpp and vLLM ([#50](https://github.com/natsu0529/agent-mcts/issues/50)) and a benchmark on a 7B and a 14B model; adaptive widening ([#58](https://github.com/natsu0529/agent-mcts/issues/58)); `agent-mcts ui`, a read-only page that follows the search live ([#59](https://github.com/natsu0529/agent-mcts/issues/59)). The answer to "does search beat best-of-N at the same budget?": not on these models — picking among attempts by generated tests is what helps ([On local models](#on-local-models))
- [ ] **v0.6** — follow the v0.5 result: best-of-N with generated tests as the default for local models, and `agent-mcts ui` grows a form to start and stop runs and a button to apply one ([#59](https://github.com/natsu0529/agent-mcts/issues/59)). The tree search stays, for models whose revisions improve on their parents; an adaptive stop rule ([#38](https://github.com/natsu0529/agent-mcts/issues/38)) and harder tasks ([#43](https://github.com/natsu0529/agent-mcts/issues/43)) are how to find them
- [ ] **Later** — Kimi CLI ([#2](https://github.com/natsu0529/agent-mcts/issues/2)) and Gemini CLI ([#3](https://github.com/natsu0529/agent-mcts/issues/3)) adapters, in-agent activation (`/tree` inside Claude Code via MCP), benchmark mode (same task, N agents, compare trees)

## Contributing

This project is **open source under the MIT license** and developed fully in the open — issues, design discussions, and PRs all happen here on GitHub. Contributions are welcome from day one.

The highest-impact contribution is an **agent adapter**: a few hundred lines implementing the [`AgentBackend` protocol](src/agent_mcts/adapters/base.py) for your favorite CLI agent, with no need to touch the search core. Use the [Claude Code adapter](src/agent_mcts/adapters/claude_code.py) as the reference, and the fake-binary pattern in [its tests](tests/test_claude_adapter.py) to keep CI free of API calls. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup.

Also welcome: bug reports, docs, benchmark tasks, and arguing with our UCT constants.

## License

[MIT](LICENSE) — do whatever you want, just keep the notice.
