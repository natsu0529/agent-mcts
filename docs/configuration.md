# Configuration

Everything is optional except, for a local model, the model. `.agent-mcts.toml`:

```toml
agent = "local"                   # the default (see "Local models"); or "claude", "codex", "gemini"
model = "qwen3.5-9b"              # required for local; optional override for the CLI agents
agent_timeout_s = 600             # wall-clock limit for each agent episode, any agent

[claude]
allowed_tools = ["Bash(go test *)"] # optional additional headless permissions

[openai]                          # only for agent = "local": the OpenAI-compatible endpoint
base_url = "http://localhost:11434/v1"  # default: Ollama
# api_key_env = "MY_API_KEY"      # name of the variable holding a key, if the server wants one
# temperature = 0.8               # default: the server's
# max_tokens = 8192
# max_context_chars = 100000      # refuse to send more file text than this
# format_retries = 1              # ask again when a reply holds no file (0: never)

[value]
command = "pytest tests/ -x -q"   # exit code + pass ratio → score in [0, 1]
judge = true                      # also score each attempt with an LLM judge (default false)
judge_model = "haiku"             # optional cheaper model for the judge only
w_test = 0.5                      # reward = w_test * tests + w_judge * judge
w_judge = 0.5
# generate_tests = true           # or: score on tests an agent writes from the task (not with judge);
                                  # default: on for agent = "local" with a pytest command, off otherwise
# generate_suites = 3             # how many test files to write, once per run
# generate_timeout_s = 900        # per test-writer episode
# generate_max_tokens = 8192      # output cap per test file on the local agent; a reply cut off there fails
# generate_command = "npx jest {file}"  # runs one file; derived from `command` for pytest
# w_generated = 0.5               # reward = w_test * tests + w_generated * generated tests
# generate_reuse = ".agent-mcts/runs/<run>/generated/suites.json"  # score on an earlier run's tests

[search]
strategy = "tree"                 # or "best-of-n": every episode a fresh first attempt, no revisions
max_nodes = 20                    # episode budget
max_cost_usd = 10.0               # ceiling on costs reported by completed episodes (Claude)
parallelism = 1                   # episodes in flight at once (`-j`); see "Running in parallel"
c_uct = 1.414                     # UCT exploration constant — yes, it's exposed
root_width = 3                    # diverse first attempts under the root (tree only)
refine_width = 2                  # revision children per node (tree only)
max_depth = 3
# Experimental: the settings below are for research and may change or go away without a
# major version (see "Stability"). The ones above are stable from 1.0.
backup = "mean"                   # "mean" (classic UCT), "max" (best in subtree) or "mix"
selection = "descend"             # or "global": best expandable node anywhere in the tree
depth_bonus = 0.0                 # with "global": + depth_bonus * exp(-depth_bonus_decay * (d - 1))
depth_penalty = 0.0               # with "global": - depth_penalty * sqrt(d)
give_up_after = 0                 # stop revising a line after this many low scores in a row
low_reward = 0.25                 # what counts as a low score for give_up_after
widen = "fixed"                   # or "adaptive": choose first attempt vs revision as it goes
widen_rule = "thompson"           # with "adaptive": "thompson" or "ucb1"
widen_start = 2                   # with "adaptive": first attempts made before choosing
```

CLI flags (`--agent`, `-n`, `--max-cost`, `--value`, `--model`, `--agent-timeout`, `--judge/--no-judge`, `--generate-tests/--no-generate-tests`, `-j/--parallel`) override the file. The configured value command is automatically allowed inside the headless Claude session; use `claude.allowed_tools` for additional commands the agent may need. If your `claude`, `codex` or `gemini` binary lives somewhere unusual, point `AGENT_MCTS_CLAUDE_BIN`, `AGENT_MCTS_CODEX_BIN` or `AGENT_MCTS_GEMINI_BIN` at it.

## Stability

From 1.0, the commands, their flags, and the settings in the example above (except the ones marked experimental) keep their names and meaning until 2.0. A setting that is renamed keeps working under its old name, as `openai` does for `local` and `[claude] timeout_s` does for `agent_timeout_s`. The experimental `[search]` settings (`backup`, `selection`, the depth terms, `give_up_after`, `widen`, `sibling_weight`) are research knobs: they may change or be removed in any release, and the release notes will say so.

## LLM judge

Tests alone stop being useful once they pass: on an already-green suite every attempt scores 1.0, the search ends after one episode, and an attempt that deleted the failing test looks perfect. With `--judge` (or `judge = true`), each attempt is also scored by an LLM, as in SWE-Search's value agent:

- The judge reads the task, the attempt's cumulative diff and the test output, and returns a score from -100 to 100 plus a one-paragraph critique. It is told to score an attempt strongly negative if tests were deleted, skipped or weakened.
- The node's reward is `w_test * tests + w_judge * judge` (the judge score is mapped to [0, 1]). An attempt that changed nothing is not judged and gets a judge score of 0, so it can no longer tie with real work.
- The critique is fed into the revision prompts of that node's children, ahead of the test output.
- The judge runs through the same agent CLI as the search (`judge_agent` and `judge_model` override that), in an empty scratch directory so it cannot edit the code it scores. Its spend counts toward `max_cost_usd` but not toward `max_nodes`.
- If the judge times out or replies without a score, the attempt is scored on its tests alone (the judge half counts as 0) instead of being marked failed.

- **Final comparison.** Per-node scores are noisy, and two good attempts often land within a point of each other. When the search ends, the attempts within `select_margin` (0.1) of the best, up to `select_top_k` (3), are compared head to head in one more judge call, and its pick is what `apply` offers. With a clear winner there is nothing to compare and no call is made. Turn it off with `select = false`.

- **Sibling ranking (optional).** With `relative = true`, the attempts that share a parent are also ranked against each other each time a new one arrives, and that standing counts in choosing which one to revise next (`[search] sibling_weight`, 0.5). It does not change rewards or what `apply` offers. It costs one more judge call per attempt after a group's first.

`agent-mcts show <node>` prints both components and the critique.

## Generated tests

The judge only reads diffs, and on the [benchmark](../bench/README.md) that was the weak point: between two attempts that both passed the visible tests, it picked the better one 38 times in 62. With `--generate-tests` (or `generate_tests = true`), attempts are scored on tests instead, written for this run before the search starts:

- A separate agent episode reads the task and a copy of the repository at the base commit, never an attempt, and replies with a test file and the test directory it belongs in. This runs `generate_suites` (3) times, in parallel, through the same agent CLI and model as the search.
- Each attempt is scored on every suite, one file at a time: the file is copied into the attempt's worktree, run with `generate_command`, and removed again, so it never lands on a node's branch. `generate_command` is derived from a pytest value command (`python -m pytest -q tests` → `python -m pytest -q -p no:cacheprovider {file}`); for other runners set it yourself, with `{file}` where the file's path goes.
- The node's reward is `w_test * tests + w_generated * generated`, where `generated` is the mean pass ratio over the suites. Failing generated tests are quoted in children's revision prompts, marked as written by another agent and possibly wrong.
- Some generated tests are wrong. On the benchmark nearly all of those failed on every attempt alike, so they barely changed the ranking: the mean over three suites picked the better attempt of a pair 58 times in 62.
- The suites are stored with the run (`.agent-mcts/runs/<run>/generated/`), and `resume` scores new attempts on the same files. Writing them is charged to the baseline evaluation, so `show n0` shows its cost; it counts toward `max_cost_usd` but not toward `max_nodes`.
- To score a new run on the tests an earlier run wrote, for instance to compare two settings on equal tests, pass `--generate-reuse <earlier run>/generated/suites.json` (or set `generate_reuse`). The file is copied into the new run, and nothing is written or charged for tests. Every suite path must stay inside the repository. Prefer the flag when the attempts must not see where the tests are: the config file is part of the repository they work in.
- If no suite could be written, every attempt scores 0 on that half and the reason appears in its detail, so the tests alone decide.
- On the `local` agent, each writer reply is capped at `generate_max_tokens` (8192) tokens. Local models sometimes never stop writing; on the 14B, 16 of 120 writers ran to the 900-second timeout before the cap existed. A reply cut off at the cap fails that suite, and the run says so. The largest suite the 7B and 14B wrote was about 21,000 characters, well under the cap. A lower `[openai] max_tokens` wins.
- Generated tests can share the mistake the task is about. On a bug report about misaligned Japanese text, the writer measured alignment in characters, as the buggy code did, so the unfixed code passed its tests and every fix failed them. The untouched repository is therefore offered as the answer only when every attempt does worse on your own tests; otherwise the best attempt is, and `run` and `show` print a warning when the generated tests (or the judge) scored the untouched repository higher.

It is an alternative to the judge, not an addition: turn on one of them. `agent-mcts show <node>` prints `tests=` and `generated=`.

On the benchmark (two tasks with written specs, 20 runs, `haiku`), the answer a run returned beat that run's first attempt in 16 runs and fell behind it in 2, +4.8 points of hidden tests on average; with the judge it was 11 and 4. Writing three suites cost about $0.43 per run. See [the results](../bench/README.md#third-measurement-generated-tests-20-runs-per-setting).

On a vague bug report the judge is the safer choice: there the generated tests could not tell attempts apart, and the answer was as good as the judge's only thanks to the rule above ([results](../bench/README.md#fourth-measurement-a-vague-bug-report)).

## Local models

`agent = "local"`, the default, drives any OpenAI-compatible chat endpoint: Ollama, llama.cpp's `llama-server`, vLLM, LM Studio. It is meant for local models, where a single attempt leaves the most room to improve and extra attempts cost nothing but time.

```bash
llama-server -hf unsloth/Qwen3.5-9B-GGUF:Q4_K_M --no-mmproj -c 32768 -ngl 99 --port 11434 \
  --reasoning-budget 0 --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0 --presence-penalty 1.5
agent-mcts run "fix the failing date parser test" --model qwen3.5-9b
```

`--port 11434` is the default `base_url`'s port (Ollama's). If Ollama is running it holds that port, so quit it or serve on another port and set `[openai] base_url`. `--no-mmproj` skips the image encoder, which coding tasks do not use. With Ollama, `ollama pull <model>` and pass its tag as `--model`.

It works differently from the CLI agents, because small models are unreliable at driving file-editing tools:

- One episode is one chat completion. The model gets the task and the text files of the attempt's worktree (tracked and untracked but not ignored; binaries are skipped and files over 50 KB are only named), and replies with every file it changes, in full, each as a `<File>path</File>` tag followed by a code block. agent-mcts writes those files; the value command then runs as usual. The model cannot run commands, so the evaluation feedback in revision prompts is all it sees of the tests.
- Small models often answer with a plan, or with code but no `<File>` tag. The reply format is restated at the end of every prompt, and a reply with no usable file gets one follow-up in the same conversation asking for the files (`format_retries`). On `qwen2.5-coder:7b` with the bench's ISO 8601 duration task, restating the format took replies that changed a file from 0 of 4 to 8 of 8.
- A reply that still changes no file, names a path outside the repository, or is cut off at the token limit counts as a failed attempt.
- A revision continues a copy of its parent's conversation, kept in memory. After `agent-mcts resume` that memory is gone, and revisions start a fresh conversation over the parent's files.
- The judge and the test writer use the same endpoint and model, and only read.
- There is no dollar cost, so `max_nodes` is the budget. Token counts are shown when the server reports them.

The whole repository goes into every prompt, so this suits small repositories. Mind the server's context length: **Ollama cuts prompts to it without an error**, and its default is small. Raise it (for example `OLLAMA_CONTEXT_LENGTH=32768 ollama serve`) to at least what your files need; agent-mcts refuses to send more than `max_context_chars` characters of files rather than let the model see half of them.

For a server on another machine, set `base_url`; for one that wants a key, put the key in an environment variable and name it in `api_key_env`.

Before 1.0 this agent was called `openai`; that name still works, in the file and in `--agent`, and runs recorded under it resume as before.

**Which strategy.** Keep `generate_tests` on (the default here): on `Qwen3.5` 4B and 9B and on `qwen2.5-coder` 7B and 14B, picking among attempts by generated tests is what raised the score. How the attempts are spent mattered less. The default tree search and best-of-N (`strategy = "best-of-n"` or `--strategy best-of-n`, every attempt a fresh one) scored within noise of each other, and both beat revising one attempt in a line ([bench](../bench/README.md#ninth-measurement-a-14b-local-model)). The tree shows how each revision fared; best-of-N can run every attempt at once with `-j`, if the server serves requests in parallel (`OLLAMA_NUM_PARALLEL`, llama.cpp `-np`, vLLM).

**Watching it.** `agent-mcts ui` shows the runs in the browser, live, and can start, stop and apply them (`--read-only` turns that off). When the model runs on another machine, start the viewer there with `--no-browser` and forward its port over SSH (`ssh -L 8765:127.0.0.1:8765 <gpu-host>`).

## Running in parallel

An episode takes minutes, and a sequential search runs them one after another. `-j 3` (or `parallelism = 3`) keeps up to three episodes in flight, each in its own worktree.

- **The budget holds.** Episodes in flight count toward `max_nodes`. For the dollar ceiling, each episode in flight is assumed to cost what finished ones did on average, and a launch that would cross the ceiling is held back. Cost is only reported when an episode ends, so the run can still overshoot by the episodes already in flight.
- **Picks avoid each other.** A running episode counts as a visit that has returned nothing yet (virtual loss), which steers the next pick toward a different branch.
- **Attempts started together cannot read each other's summaries.** Each is told which attempt it is and asked to take the correspondingly ranked approach, so they spread out anyway.
- **Ctrl-C** snapshots the partial work of every episode in flight.
- **What you give up:** later picks are made without the results of episodes still running, so the same budget searches a little less cleverly. Your value command also runs concurrently in different worktrees, so it must not depend on a fixed port or a shared file outside the worktree.

A good starting point is `-j` equal to `root_width` (3 by default): the first attempts are independent anyway.

## Resuming a run

`agent-mcts resume [run-id]` continues a run that was interrupted or ran out of budget. It reuses the run's journal and branches, so the tree keeps growing in place.

- The run continues under the settings it was started with (value command, judge, model, search parameters), not under whatever `.agent-mcts.toml` says today. New nodes have to be scored the way the old ones were.
- `-n` and `--max-cost` set new *totals* for the run. A run that used 12 of 12 episodes needs `resume -n 20` to run 8 more.
- If earlier episodes were cut off before reporting their cost, `resume` says so and asks before continuing. The real spend so far is then higher than the figure shown.
- An episode that was running when the process was killed outright is marked failed, and whatever its worktree held is snapshotted to its branch.

## Failures, cost and timeouts

If an episode times out, the agent process fails, or you hit Ctrl-C mid-episode, agent-mcts snapshots any partial changes onto that node's branch before cleaning up its worktree. The node remains failed and is never selected automatically, but you can inspect it with `agent-mcts show <node>` and explicitly recover it with `agent-mcts apply <node>`. These snapshots run with `--no-verify` and signing disabled so a repo's commit hooks cannot reject them; in the rare case a snapshot still fails, the worktree is left on disk and its path is printed instead of being deleted.

Claude only reports cost in its final JSON payload, so any episode cut off before that payload arrives — a timeout, a crash, unparseable output, Ctrl-C — is shown with unknown rather than zero cost, and the search stops rather than claiming that subsequent calls still fit the cost ceiling.

Some agents never report a dollar figure at all (Codex CLI and Gemini CLI meter tokens only). With such a backend `max_nodes` is the only hard budget: the plan line says so, `--max-cost` is not enforced (you get a warning if you set it), and the status line shows token counts instead of dollars.

Both the agent and the value command are killed as whole process trees (POSIX process groups; `taskkill /F /T` on Windows), so `--agent-timeout` and the value-command timeout bound the real wall clock even when a subprocess outlives its parent, and Ctrl-C does not leave a test suite running against a worktree that is about to be deleted.

> **Python projects managed with uv:** the value command runs inside fresh worktrees, which don't inherit your virtualenv — use `command = "uv run pytest -q"` (or pass `--value "uv run pytest -q"`) so each worktree resolves its own environment.

agent-mcts checks PyPI at most once a day and prints a one-line hint when a newer version exists; set `AGENT_MCTS_NO_UPDATE_CHECK=1` to disable.
