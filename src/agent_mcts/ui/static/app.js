// agent-mcts viewer: the runs of a repository, one run's tree, node details and diffs.
// Read only. Text from the journal is always inserted as text, never as HTML.
"use strict";

const main = document.getElementById("main");
let stopCurrent = () => {};

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

async function api(path) {
  const response = await fetch(path, { credentials: "same-origin" });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `${response.status} ${response.statusText}`);
  return body;
}

const pct = (x) => (x === null || x === undefined ? "–" : `${Math.round(x * 100)}%`);
const score = (x) => (x === null || x === undefined ? "–" : x.toFixed(2));

function when(iso) {
  const date = new Date(iso);
  return isNaN(date) ? iso : date.toLocaleString();
}

function badge(state) {
  return el("span", { class: `badge ${state}` }, state);
}

// --- runs list -----------------------------------------------------------------------

async function showRuns() {
  let timer = 0;
  stopCurrent = () => clearTimeout(timer);
  const render = async () => {
    let rows;
    try {
      rows = await api("/api/runs");
    } catch (error) {
      main.replaceChildren(el("p", { class: "note warn" }, `Could not list runs: ${error.message}`));
      return;
    }
    if (!rows.length) {
      main.replaceChildren(
        el("h1", {}, "No runs yet"),
        el("p", { class: "muted" }, "Start one in this repository with ",
          el("code", {}, 'agent-mcts run "<task>"'), "; it shows up here as it starts."),
      );
    } else {
      main.replaceChildren(
        el("h1", {}, "Runs"),
        el("table", { class: "runs" },
          el("thead", {}, el("tr", {},
            el("th", {}, "started"), el("th", {}, "task"), el("th", {}, "agent · model"),
            el("th", {}, "state"), el("th", {}, "attempts"), el("th", {}, "best"))),
          el("tbody", {}, rows.map(runRow))),
      );
    }
    timer = setTimeout(render, 5000);
  };
  await render();
}

function runRow(run) {
  if (run.error) {
    return el("tr", {}, el("td", { class: "mono" }, run.run_id),
      el("td", { colspan: 5, class: "muted" }, `unreadable journal: ${run.error}`));
  }
  const open = () => { location.hash = `#/run/${encodeURIComponent(run.run_id)}`; };
  const firstLine = run.task.split("\n")[0];
  return el("tr", { class: "row", onclick: open },
    el("td", {}, when(run.created_at), el("div", { class: "muted mono" }, run.run_id)),
    el("td", { class: "task" }, firstLine.length > 160 ? firstLine.slice(0, 160) + "…" : firstLine),
    el("td", {}, run.agent, run.model ? ` · ${run.model}` : ""),
    el("td", {}, badge(run.state)),
    el("td", { class: "num" }, run.max_nodes ? `${run.attempts} / ${run.max_nodes}` : run.attempts),
    el("td", { class: "num" }, run.best_id ? `${pct(run.best_reward)} (${run.best_id})` : "–"),
  );
}

// --- one run -------------------------------------------------------------------------

async function showRun(runId) {
  // Until a node is clicked, the view follows the node the run offers.
  const state = { run: null, selected: [], picked: false, against: "base", diffs: new Map() };
  let source = null;
  let pending = 0;
  stopCurrent = () => { if (source) source.close(); clearTimeout(pending); };

  const reload = async () => {
    try {
      state.run = await api(`/api/runs/${encodeURIComponent(runId)}`);
    } catch (error) {
      main.replaceChildren(el("p", { class: "note warn" }, `Could not load run ${runId}: ${error.message}`),
        el("a", { href: "#/" }, "back to runs"));
      return;
    }
    if (!state.picked && state.run.best_id) state.selected = [state.run.best_id];
    render();
  };

  const select = (id, compare) => {
    state.picked = true;
    if (compare && state.selected.length && !state.selected.includes(id)) {
      state.selected = [state.selected[0], id];
    } else {
      state.selected = [id];
    }
    render();
  };

  const render = () => {
    const run = state.run;
    const live = el("span", { class: `live muted ${source && run.state === "running" ? "on" : ""}` },
      run.state === "running" ? "live" : "");
    main.replaceChildren(
      el("div", { class: "runhead" },
        el("a", { href: "#/" }, "← runs"),
        el("h1", {}, `Run ${run.meta.run_id} `, badge(run.state), " ", live),
        el("div", { class: "task-text" }, run.meta.task),
        el("div", { class: "muted" }, runFacts(run)),
        selectionNote(run),
        run.baseline_outscored ? el("div", { class: "note warn" },
          "The untouched baseline scored higher than the answer offered: the attempts kept the " +
          "project's own tests where they were, and the extra score came from the judge or the " +
          "generated tests.") : null,
      ),
      el("div", { class: "layout" },
        el("div", { class: "panel" }, el("h2", {}, "Tree"), treeView(run, state, select),
          el("div", { class: "hint muted" },
            "Click a node to see it; shift-click a second one to compare the two.")),
        detailsView(run, state, render),
      ),
    );
  };

  await reload();
  if (!state.run) return;
  source = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`);
  source.onmessage = () => {
    // Records arrive one per journal line; refetch once a burst is over.
    clearTimeout(pending);
    pending = setTimeout(() => { state.diffs.clear(); reload(); }, 300);
  };
}

function runFacts(run) {
  const config = run.meta.config || {};
  const search = config.search || {};
  const value = config.value || {};
  const facts = [run.meta.agent + (config.model ? ` · ${config.model}` : "")];
  if (search.max_nodes) facts.push(`${search.max_nodes} attempts`);
  if (search.root_width) facts.push(`up to ${search.root_width} first attempts`);
  if (search.widen && search.widen !== "fixed") facts.push(`widening: ${search.widen}`);
  if (value.generate_tests) facts.push("generated tests");
  if (value.judge) facts.push("LLM judge");
  facts.push(`started ${when(run.meta.created_at)}`);
  return facts.join(" · ");
}

function selectionNote(run) {
  const selection = run.selection;
  if (!selection) {
    if (!run.best_id) return null;
    return el("div", { class: "note" }, `Offered: ${run.best_id}, the highest reward.`);
  }
  if (!selection.node_id) {
    return el("div", { class: "note warn" }, "The final comparison could not choose: ",
      selection.error || "no reason recorded", `. Offered instead: ${run.best_id || "nothing"}.`);
  }
  return el("div", { class: "note" },
    el("strong", {}, `Chosen: ${selection.node_id}`),
    ` out of ${selection.candidates.join(", ")}. `, selection.explanation);
}

function childrenOf(run) {
  const children = new Map();
  for (const node of run.nodes) {
    const key = node.parent_id ?? "";
    if (!children.has(key)) children.set(key, []);
    children.get(key).push(node);
  }
  return children;
}

const ICON = { pending: "…", running: "●", evaluated: "✓", failed: "✗" };

function treeView(run, state, select) {
  const children = childrenOf(run);
  const item = (node) => {
    const classes = ["node"];
    if (state.selected[0] === node.id) classes.push("sel");
    if (state.selected[1] === node.id) classes.push("sel2");
    const bar = el("div", { class: "bar" }, el("i"));
    bar.firstChild.style.width = `${Math.round((node.reward ?? 0) * 100)}%`;
    const kids = children.get(node.id) || [];
    return el("li", {},
      el("div", {
        class: classes.join(" "),
        title: node.summary || node.prompt || "",
        onclick: (event) => select(node.id, event.shiftKey || event.metaKey || event.ctrlKey),
      },
        el("span", { class: `icon ${node.status}` }, ICON[node.status] || "?"),
        el("span", { class: "mono" }, node.id),
        bar,
        el("span", { class: "score" }, node.id === run.best_id ? el("span", { class: "star" }, "★ ") : "",
          score(node.reward)),
      ),
      kids.length ? el("ul", {}, kids.map(item)) : null,
    );
  };
  return el("ul", { class: "tree" }, (children.get("") || []).map(item));
}

function scoring(run, node) {
  const value = run.meta.config?.value || {};
  const parts = [];
  if (node.test_score !== null) parts.push(`project tests ${score(node.test_score)}`);
  if (value.generate_tests && node.test_score !== null) parts.push(`generated tests ${score(node.generated_score)}`);
  else if (node.judge_score !== null) parts.push(`judge ${score(node.judge_score)}`);
  if (node.sibling_score !== null) parts.push(`among siblings ${score(node.sibling_score)}`);
  return parts.join(" · ");
}

function expansion(node) {
  const e = node.expansion;
  if (!e) return null;
  const kind = e.arm === "widen" ? "first attempt" : "revision";
  const why = { start: "one of the first attempts", only: "the other kind had no room left" }[e.rule]
    || `chosen by ${e.rule}`;
  return `${kind}, ${why}; beat the best so far: first attempts ${e.widen_wins}/${e.widen_trials}, ` +
    `revisions ${e.deepen_wins}/${e.deepen_trials}`;
}

function cost(node) {
  if (!node.cost_known) return "unknown";
  if (node.cost_usd === null) {
    const usage = node.usage;
    return usage ? `${usage.input_tokens} in / ${usage.output_tokens} out tokens` : "not reported";
  }
  return `$${node.cost_usd.toFixed(2)}`;
}

function detailsView(run, state, rerender) {
  const nodes = state.selected.map((id) => run.nodes.find((n) => n.id === id)).filter(Boolean);
  if (!nodes.length) return el("div", { class: "panel muted" }, "Select a node.");
  const toggle = el("div", { class: "tabs" }, el("span", { class: "muted" }, "diff against"),
    ["base", "parent"].map((against) => el("button", {
      class: state.against === against ? "on" : "",
      onclick: () => { state.against = against; rerender(); },
    }, against === "base" ? "the starting commit" : "the parent")),
    nodes.length === 2 ? el("button", { onclick: () => { state.selected = [nodes[0].id]; rerender(); } },
      "stop comparing") : null);
  return el("div", {},
    toggle,
    el("div", { class: `details ${nodes.length === 2 ? "two" : ""}` },
      nodes.map((node) => nodeView(run, node, state))));
}

function nodeView(run, node, state) {
  const parent = node.parent_id === null ? "the untouched baseline" : node.depth === 1
    ? "first attempt" : `revision of ${node.parent_id}`;
  const fields = [
    ["status", `${node.status} · reward ${score(node.reward)} · Q ${score(node.q)} · N ${node.visits}`],
    ["scored by", scoring(run, node) || "–"],
    ["kind", parent],
    ["expansion", expansion(node)],
    ["branch", node.branch || "–"],
    ["cost", `${cost(node)} in ${Math.round(node.duration_s)}s`],
    ["summary", node.summary || "–", true],
    ["evaluation", node.eval_detail || "–", true],
  ];
  const diffBox = el("div", {}, el("p", { class: "muted" }, "Loading diff…"));
  loadDiff(run, node, state, diffBox);
  return el("div", { class: "panel" },
    el("h1", {}, node.id, node.id === run.best_id ? el("span", { class: "star" }, " ★ offered") : ""),
    el("dl", { class: "fields" }, fields.filter(([, v]) => v).flatMap(([k, v, long]) =>
      [el("dt", {}, k), el("dd", { class: long ? "long" : "" }, v)])),
    el("h2", {}, "Diff"),
    diffBox,
    node.prompt ? el("details", { class: "prompt" }, el("summary", {}, "Prompt the agent was given"),
      el("pre", {}, node.prompt)) : null,
  );
}

async function loadDiff(run, node, state, box) {
  if (!node.branch) {
    box.replaceChildren(el("p", { class: "muted" }, "No snapshot branch for this node."));
    return;
  }
  const key = `${node.id}:${state.against}`;
  let result = state.diffs.get(key);
  if (!result) {
    try {
      result = await api(`/api/runs/${encodeURIComponent(run.meta.run_id)}/nodes/${node.id}/diff?against=${state.against}`);
    } catch (error) {
      box.replaceChildren(el("p", { class: "muted" }, `No diff: ${error.message}`));
      return;
    }
    state.diffs.set(key, result);
  }
  if (!result.diff) {
    box.replaceChildren(el("p", { class: "muted" }, "No changes."));
    return;
  }
  const lines = result.diff.split("\n").map((line) => {
    let cls = "";
    if (line.startsWith("diff --git")) cls = "file";
    else if (line.startsWith("@@")) cls = "hunk";
    else if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
    else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
    return el("span", { class: cls }, line || " ");
  });
  box.replaceChildren(
    el("p", { class: "muted" }, result.stat, result.truncated ? " (truncated)" : ""),
    el("pre", { class: "diff" }, lines));
}

// --- routing -------------------------------------------------------------------------

function route() {
  stopCurrent();
  stopCurrent = () => {};
  const match = location.hash.match(/^#\/run\/(.+)$/);
  if (match) showRun(decodeURIComponent(match[1]));
  else showRuns();
}

window.addEventListener("hashchange", route);
api("/api/repo").then((info) => { document.getElementById("repo").textContent = info.repo; })
  .catch(() => {});
route();
