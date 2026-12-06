// agent-mcts ui: the runs of a repository, one run's tree, node details and diffs, and
// (unless the viewer is read-only) a form to start a run, a stop button and apply.
// Text from the journal is always inserted as text, never as HTML.
"use strict";

const main = document.getElementById("main");
let stopCurrent = () => {};
const ui = { canLaunch: false };

// --- small helpers -------------------------------------------------------------------

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  setAttrs(node, attrs);
  append(node, children);
  return node;
}

const SVG_NS = "http://www.w3.org/2000/svg";

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  setAttrs(node, attrs);
  append(node, children);
  return node;
}

function setAttrs(node, attrs) {
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.setAttribute("class", value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
}

function append(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : String(child));
  }
}

async function api(path) {
  const response = await fetch(path, { credentials: "same-origin" });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `${response.status} ${response.statusText}`);
  return body;
}

// State-changing requests: JSON, plus a header a page on another site cannot send.
async function post(path, body = {}) {
  const response = await fetch(path, {
    method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Agent-MCTS": "1" },
    body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || `${response.status} ${response.statusText}`);
  return result;
}

const isNum = (x) => typeof x === "number" && !Number.isNaN(x);
const pct = (x) => (isNum(x) ? `${Math.round(x * 100)}%` : "–");
const score = (x) => (isNum(x) ? x.toFixed(2) : "–");
const nodeNum = (id) => Number(id.slice(1));

function when(iso) {
  const date = new Date(iso);
  return isNaN(date) ? iso : date.toLocaleString();
}

function duration(seconds) {
  if (!isNum(seconds) || seconds < 0) return "–";
  const s = Math.round(seconds);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
}

function tokens(n) {
  if (!isNum(n)) return "–";
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}k`;
  return String(n);
}

// Reward in [0, 1] → a colour from red through amber to green, the same in both themes.
function rewardColor(reward) {
  if (!isNum(reward)) return "var(--unscored)";
  const hue = Math.round(4 + 128 * Math.max(0, Math.min(1, reward)));
  return `hsl(${hue} 62% 46%)`;
}

function pill(state) {
  return el("span", { class: `pill ${state}` }, el("i"), state);
}

function meter(fraction, color) {
  const bar = el("span", { class: "meter" }, el("i"));
  bar.firstChild.style.width = `${Math.round(Math.max(0, Math.min(1, fraction || 0)) * 100)}%`;
  if (color) bar.firstChild.style.background = color;
  return bar;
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
      main.replaceChildren(el("p", { class: "callout warn" }, `Could not list runs: ${error.message}`));
      return;
    }
    const launch = ui.canLaunch ? await api("/api/launch").catch(() => null) : null;
    const starting = launch && launch.state === "running" && !launch.run_id
      ? el("a", { class: "callout starting", href: "#/new" }, el("span", { class: "spin-dot" }),
        el("div", {}, el("strong", {}, "A run is starting"), " — writing tests and scoring the untouched code. ",
          el("span", { class: "muted" }, "Open to follow its output.")))
      : null;
    const newButton = ui.canLaunch ? el("a", { class: "btn primary", href: "#/new" }, "+ New run") : null;
    if (!rows.length) {
      main.replaceChildren(starting || "", el("section", { class: "empty" },
        el("div", { class: "empty-mark" }, treeMark()),
        el("h1", {}, "No runs yet"),
        ui.canLaunch
          ? [el("p", { class: "muted" }, "Start a search here, or in a terminal; either way it appears here as it starts."),
            el("p", {}, newButton)]
          : el("p", { class: "muted" }, "Start a search in this repository and it appears here as it starts:"),
        el("pre", { class: "cmd" }, 'agent-mcts run "<what to fix>"'),
        el("p", { class: "muted small" }, "A local model: add ", el("code", {}, "--agent openai --model qwen2.5-coder:7b"), "."),
      ));
    } else {
      main.replaceChildren(...[
        el("div", { class: "page-head" }, el("h1", {}, "Runs"),
          el("span", { class: "muted" }, `${rows.length} in this repository`), el("span", { class: "spacer" }), newButton),
        starting,
        el("div", { class: "run-list" }, rows.map(runCard)),
      ].filter(Boolean));
    }
    timer = setTimeout(render, 5000);
  };
  await render();
}

function treeMark() {
  return svg("svg", { viewBox: "0 0 64 48", width: 64, height: 48, "aria-hidden": "true" },
    svg("path", { d: "M32 10 L14 30 M32 10 L32 30 M32 10 L50 30 M50 30 L44 42 M50 30 L56 42", class: "mark-edge" }),
    [[32, 10], [14, 30], [32, 30], [50, 30], [44, 42], [56, 42]].map(([cx, cy], i) =>
      svg("circle", { cx, cy, r: i ? 4.5 : 6, class: i === 3 ? "mark-best" : "mark-node" })),
  );
}

function runCard(run) {
  if (run.error) {
    return el("div", { class: "run-card broken" }, el("span", { class: "mono" }, run.run_id),
      el("span", { class: "muted" }, `unreadable journal: ${run.error}`));
  }
  const open = () => { location.hash = `#/run/${encodeURIComponent(run.run_id)}`; };
  const firstLine = run.task.split("\n")[0];
  const budget = run.max_nodes ? run.attempts / run.max_nodes : 1;
  return el("a", { class: "run-card", href: `#/run/${encodeURIComponent(run.run_id)}`, onclick: (e) => { e.preventDefault(); open(); } },
    el("div", { class: "run-card-main" },
      el("div", { class: "run-task" }, firstLine.length > 140 ? firstLine.slice(0, 140) + "…" : firstLine),
      el("div", { class: "muted small" }, when(run.created_at), " · ", run.agent, run.model ? ` · ${run.model}` : "",
        " · ", el("span", { class: "mono" }, run.run_id)),
    ),
    el("div", { class: "run-card-side" },
      pill(run.state),
      el("div", { class: "kv" }, el("span", { class: "muted small" }, "attempts"),
        el("span", { class: "num" }, run.max_nodes ? `${run.attempts}/${run.max_nodes}` : run.attempts), meter(budget)),
      el("div", { class: "kv" }, el("span", { class: "muted small" }, "best"),
        el("span", { class: "num" }, run.best_id ? pct(run.best_reward) : "–"),
        meter(run.best_reward ?? 0, rewardColor(run.best_reward))),
    ),
  );
}

// --- one run -------------------------------------------------------------------------

async function showRun(runId) {
  const state = {
    run: null, selected: [], picked: false, against: "base", tab: "diff",
    diffs: new Map(), connected: false,
  };
  let source = null;
  let pending = 0;
  let ticker = 0;
  stopCurrent = () => { if (source) source.close(); clearTimeout(pending); clearInterval(ticker); };

  const reload = async () => {
    try {
      state.run = await api(`/api/runs/${encodeURIComponent(runId)}`);
    } catch (error) {
      main.replaceChildren(el("p", { class: "callout warn" }, `Could not load run ${runId}: ${error.message}`),
        el("a", { href: "#/" }, "← all runs"));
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
    const scrollY = window.scrollY;
    main.replaceChildren(...[
      runHeader(run, state),
      statsStrip(run),
      selectionNote(run),
      run.baseline_outscored ? el("div", { class: "callout warn" },
        "The untouched baseline scored higher than the answer offered: the attempts kept the " +
        "project's own tests where they were, and the extra score came from the judge or the " +
        "generated tests.") : null,
      el("div", { class: "layout" },
        el("div", { class: "col-left" },
          el("section", { class: "panel" },
            el("div", { class: "panel-head" }, el("h2", {}, "Search tree"), legend()),
            treeGraph(run, state, select),
            el("div", { class: "hint muted" }, "Click a node to open it · shift-click a second one to compare")),
          el("section", { class: "panel" },
            el("div", { class: "panel-head" }, el("h2", {}, "Reward by attempt"),
              el("span", { class: "muted small" }, "in the order they were made")),
            timeline(run, state, select)),
        ),
        detailsView(run, state, render),
      ),
    ].filter(Boolean));
    window.scrollTo(0, scrollY);
  };

  await reload();
  if (!state.run) return;
  source = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`);
  source.onopen = () => { state.connected = true; render(); };
  source.onerror = () => { if (state.connected) { state.connected = false; render(); } };
  source.onmessage = () => {
    // Records arrive one per journal line; refetch once a burst is over.
    clearTimeout(pending);
    pending = setTimeout(() => { state.diffs.clear(); reload(); }, 300);
  };
  ticker = setInterval(() => {
    const clock = document.getElementById("elapsed");
    if (clock && state.run?.state === "running") clock.textContent = duration(elapsed(state.run));
  }, 1000);
}

function runHeader(run, state) {
  const firstLine = run.meta.task.split("\n")[0];
  const live = run.state === "running"
    ? el("span", { class: `live ${state.connected ? "on" : ""}` }, state.connected ? "live" : "connecting…")
    : null;
  const stop = ui.canLaunch && run.launched_here && run.state === "running"
    ? el("button", {
      class: "danger", disabled: state.stopping,
      onclick: async (event) => {
        if (!confirm("Stop this search? Attempts in flight are cut off; the tree so far is kept, and `agent-mcts resume` can continue it.")) return;
        event.target.disabled = true;
        event.target.textContent = "Stopping…";
        state.stopping = true;
        try { await post("/api/launch/stop"); } catch (error) { alert(`Could not stop: ${error.message}`); state.stopping = false; event.target.disabled = false; }
      },
    }, state.stopping ? "Stopping…" : "■ Stop")
    : null;
  return el("header", { class: "run-head" },
    el("a", { href: "#/", class: "back" }, "← all runs"),
    el("div", { class: "run-title" }, el("h1", {}, firstLine), pill(run.state), live, el("span", { class: "spacer" }), stop),
    run.meta.task.includes("\n") ? el("details", { class: "task-full" }, el("summary", {}, "full task"),
      el("pre", {}, run.meta.task)) : null,
    el("div", { class: "muted small facts" }, runFacts(run).map((f, i) => [i ? el("span", { class: "dot" }, "·") : null, f])),
  );
}

function runFacts(run) {
  const config = run.meta.config || {};
  const search = config.search || {};
  const value = config.value || {};
  const facts = [el("span", { class: "mono" }, run.meta.run_id), run.meta.agent + (config.model ? ` · ${config.model}` : "")];
  if (search.strategy === "best-of-n" || (search.root_width && search.max_nodes && search.root_width >= search.max_nodes)) {
    facts.push("best-of-N (first attempts only)");
  } else if (search.root_width && search.max_nodes) {
    facts.push(`tree search, up to ${search.root_width} first attempts`);
  }
  if (search.widen && search.widen !== "fixed") facts.push(`widening: ${search.widen}`);
  facts.push(value.generate_tests ? "scored by tests + generated tests" : value.judge ? "scored by tests + LLM judge" : "scored by tests");
  facts.push(`started ${when(run.meta.created_at)}`);
  return facts;
}

function attemptsOf(run) {
  return run.nodes.filter((n) => n.parent_id !== null).sort((a, b) => nodeNum(a.id) - nodeNum(b.id));
}

function elapsed(run) {
  const start = Date.parse(run.meta.created_at);
  if (run.state === "running") return (Date.now() - start) / 1000;
  let end = start;
  for (const n of run.nodes) {
    const t = Date.parse(n.created_at) + (n.duration_s || 0) * 1000;
    if (t > end) end = t;
  }
  return (end - start) / 1000;
}

function statsStrip(run) {
  const attempts = attemptsOf(run);
  const max = run.meta.config?.search?.max_nodes;
  const best = run.nodes.find((n) => n.id === run.best_id);
  const baseline = run.nodes.find((n) => n.parent_id === null);
  let input = 0, output = 0, cost = 0, costKnown = true, anyCost = false;
  for (const n of run.nodes) {
    if (n.usage) { input += n.usage.input_tokens || 0; output += n.usage.output_tokens || 0; }
    if (n.eval_usage) { input += n.eval_usage.input_tokens || 0; output += n.eval_usage.output_tokens || 0; }
    if (isNum(n.cost_usd)) { cost += n.cost_usd; anyCost = anyCost || n.cost_usd > 0; }
    if (!n.cost_known) costKnown = false;
  }
  const done = attempts.filter((n) => n.status === "evaluated" || n.status === "failed").length;
  const failed = attempts.filter((n) => n.status === "failed").length;
  const gain = best && baseline && isNum(best.reward) && isNum(baseline.reward) ? best.reward - baseline.reward : null;
  const card = (label, value, sub, extra) =>
    el("div", { class: "stat" }, el("div", { class: "stat-label" }, label),
      el("div", { class: "stat-value" }, value), sub ? el("div", { class: "stat-sub muted" }, sub) : null, extra);
  return el("div", { class: "stats" },
    card("Attempts", max ? `${attempts.length} / ${max}` : String(attempts.length),
      `${done} finished${failed ? ` · ${failed} failed` : ""}`, meter(max ? attempts.length / max : 1)),
    card("Best reward", best ? pct(best.reward) : "–",
      best ? [`${best.id}`, gain !== null ? ` · ${gain >= 0 ? "+" : ""}${Math.round(gain * 100)} pt over the baseline` : ""] : "nothing scored yet",
      meter(best?.reward ?? 0, rewardColor(best?.reward))),
    card("Elapsed", el("span", { id: "elapsed" }, duration(elapsed(run))),
      run.state === "running" ? "still searching" : run.state === "interrupted" ? "stopped mid-attempt" : "search finished"),
    anyCost
      ? card("Cost", `$${cost.toFixed(2)}${costKnown ? "" : "+"}`, `${tokens(input)} in · ${tokens(output)} out tokens`)
      : card("Tokens", tokens(input + output), `${tokens(input)} in · ${tokens(output)} out`),
  );
}

function selectionNote(run) {
  const selection = run.selection;
  const icon = el("span", { class: "callout-icon" }, "★");
  if (!selection) {
    if (!run.best_id) return null;
    return el("div", { class: "callout" }, icon,
      el("div", {}, el("strong", {}, `Offered: ${run.best_id}`), " — the highest reward. ",
        el("span", { class: "muted" }, ui.canLaunch ? "Apply… on it stages it in your working tree." : "agent-mcts apply stages it.")));
  }
  if (!selection.node_id) {
    return el("div", { class: "callout warn" }, icon, el("div", {}, "The final comparison could not choose: ",
      selection.error || "no reason recorded", `. Offered instead: ${run.best_id || "nothing"}.`));
  }
  return el("div", { class: "callout" }, icon, el("div", {},
    el("strong", {}, `Chosen: ${selection.node_id}`), ` out of ${selection.candidates.join(", ")}. `,
    selection.explanation));
}

// --- tree graph ----------------------------------------------------------------------

function childrenOf(run) {
  const children = new Map();
  for (const node of run.nodes) {
    const key = node.parent_id ?? "";
    if (!children.has(key)) children.set(key, []);
    children.get(key).push(node);
  }
  for (const list of children.values()) list.sort((a, b) => nodeNum(a.id) - nodeNum(b.id));
  return children;
}

// A tidy layered layout: leaves take the next free column, parents sit over their children.
function layout(run) {
  const children = childrenOf(run);
  const pos = new Map();
  let column = 0;
  let depthMax = 0;
  const place = (node, depth) => {
    depthMax = Math.max(depthMax, depth);
    const kids = children.get(node.id) || [];
    if (!kids.length) {
      pos.set(node.id, { x: column++, y: depth });
      return;
    }
    kids.forEach((k) => place(k, depth + 1));
    const xs = kids.map((k) => pos.get(k.id).x);
    pos.set(node.id, { x: (Math.min(...xs) + Math.max(...xs)) / 2, y: depth });
  };
  (children.get("") || []).forEach((root) => place(root, 0));
  return { pos, columns: Math.max(column, 1), depth: depthMax };
}

function treeGraph(run, state, select) {
  const { pos, columns, depth } = layout(run);
  const DX = 74, DY = 74, PAD = 30, R = 19;
  const width = Math.max((columns - 1) * DX + PAD * 2 + 30, 220);
  const height = depth * DY + PAD * 2;
  const offset = (width - 30 - (columns - 1) * DX) / 2;
  const at = (id) => ({ x: offset + pos.get(id).x * DX, y: PAD + pos.get(id).y * DY });
  const byId = new Map(run.nodes.map((n) => [n.id, n]));

  const edges = run.nodes.filter((n) => n.parent_id && pos.has(n.parent_id)).map((n) => {
    const a = at(n.parent_id), b = at(n.id);
    const midY = (a.y + b.y) / 2;
    const better = isNum(n.reward) && isNum(byId.get(n.parent_id)?.reward) && n.reward > byId.get(n.parent_id).reward;
    return svg("path", {
      d: `M${a.x} ${a.y + R} C${a.x} ${midY} ${b.x} ${midY} ${b.x} ${b.y - R}`,
      class: `edge ${n.status === "running" || n.status === "pending" ? "edge-live" : ""} ${better ? "edge-up" : ""}`,
    });
  });

  const nodes = run.nodes.filter((n) => pos.has(n.id)).map((n) => {
    const { x, y } = at(n.id);
    const classes = ["gnode", n.status];
    if (state.selected[0] === n.id) classes.push("sel");
    if (state.selected[1] === n.id) classes.push("sel2");
    if (n.id === run.best_id) classes.push("best");
    const label = n.status === "evaluated" ? (isNum(n.reward) ? Math.round(n.reward * 100) : "?")
      : n.status === "failed" ? "✕" : "";
    const title = `${n.id} · ${n.parent_id === null ? "baseline" : n.parent_id === run.nodes.find((r) => r.parent_id === null)?.id ? "first attempt" : `revision of ${n.parent_id}`} · ${n.status}${isNum(n.reward) ? ` · reward ${score(n.reward)}` : ""}${n.summary ? `\n${n.summary}` : ""}`;
    return svg("g", {
      class: classes.join(" "), transform: `translate(${x} ${y})`, tabindex: 0, role: "button",
      onclick: (event) => select(n.id, event.shiftKey || event.metaKey || event.ctrlKey),
      onkeydown: (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); select(n.id, event.shiftKey); } },
    },
      svg("title", {}, title),
      n.id === run.best_id ? svg("circle", { r: R + 6, class: "halo" }) : null,
      (() => {
        const disc = svg("circle", { r: R, class: "disc" });
        if (n.status === "evaluated") disc.style.fill = rewardColor(n.reward);
        return disc;
      })(),
      n.status === "running" || n.status === "pending" ? svg("circle", { r: R, class: "spinner" }) : null,
      svg("text", { class: "disc-label", y: 4.5 }, label),
      svg("text", { class: "id-label", x: R + 6, y: -R + 6 }, n.id === run.best_id ? `${n.id} ★` : n.id),
    );
  });

  return el("div", { class: "graph-wrap" },
    svg("svg", { class: "graph", viewBox: `0 0 ${width} ${height}`, width, height, role: "group", "aria-label": "search tree" },
      edges, nodes));
}

function legend() {
  const stops = [0, 0.25, 0.5, 0.75, 1];
  return el("div", { class: "legend muted small" },
    "reward 0",
    el("span", { class: "ramp" }, stops.map((s) => {
      const i = el("i"); i.style.background = rewardColor(s); return i;
    })),
    "100",
    el("span", { class: "legend-dot running" }), "running",
  );
}

// --- reward timeline -----------------------------------------------------------------

function timeline(run, state, select) {
  const attempts = attemptsOf(run);
  const baseline = run.nodes.find((n) => n.parent_id === null);
  if (!attempts.length) return el("p", { class: "muted small" }, "No attempts yet.");
  const firstIds = new Set(run.nodes.filter((n) => n.parent_id === baseline?.id).map((n) => n.id));
  const W = 360, H = 132, L = 30, B = 22, T = 10, Rgt = 8;
  const slot = (W - L - Rgt) / attempts.length;
  const barW = Math.min(30, slot * 0.62);
  const y = (v) => T + (1 - v) * (H - T - B);
  const grid = [0, 0.5, 1].map((v) => [
    svg("line", { x1: L, x2: W - Rgt, y1: y(v), y2: y(v), class: "grid" }),
    svg("text", { x: L - 6, y: y(v) + 3.5, class: "axis", "text-anchor": "end" }, `${v * 100}`),
  ]);
  let bestSoFar = isNum(baseline?.reward) ? baseline.reward : 0;
  const steps = [`M${L} ${y(bestSoFar)}`];
  const bars = attempts.map((n, i) => {
    const cx = L + slot * (i + 0.5);
    const r = isNum(n.reward) ? n.reward : 0;
    if (n.status === "evaluated" && r > bestSoFar) bestSoFar = r;
    steps.push(`L${cx - slot / 2} ${y(bestSoFar)} L${cx + slot / 2} ${y(bestSoFar)}`);
    const selected = state.selected.includes(n.id);
    const h = Math.max(n.status === "evaluated" ? 2 : 0, (H - T - B) * r);
    return svg("g", { class: `tbar ${firstIds.has(n.id) ? "first" : "revision"} ${n.status} ${selected ? "sel" : ""}`,
      onclick: (event) => select(n.id, event.shiftKey || event.metaKey || event.ctrlKey) },
      svg("title", {}, `${n.id} · ${firstIds.has(n.id) ? "first attempt" : `revision of ${n.parent_id}`} · ${n.status === "evaluated" ? `reward ${score(n.reward)}` : n.status}`),
      svg("rect", { x: cx - slot / 2, y: T, width: slot, height: H - T - B, class: "hit" }),
      n.status === "evaluated"
        ? svg("rect", { x: cx - barW / 2, y: y(r), width: barW, height: h, rx: 3, fill: rewardColor(r) })
        : svg("rect", { x: cx - barW / 2, y: y(1), width: barW, height: H - T - B, rx: 3, class: `ghost ${n.status}` }),
      svg("text", { x: cx, y: H - 7, class: "axis", "text-anchor": "middle" }, n.id),
    );
  });
  return el("div", {},
    svg("svg", { class: "timeline", viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none" },
      grid, isNum(baseline?.reward) ? svg("line", { x1: L, x2: W - Rgt, y1: y(baseline.reward), y2: y(baseline.reward), class: "baseline" }) : null,
      bars, svg("path", { d: steps.join(" "), class: "best-line" })),
    el("div", { class: "legend muted small" },
      el("span", { class: "key first" }), "first attempt", el("span", { class: "key revision" }), "revision",
      el("span", { class: "key best-line" }), "best so far",
      isNum(baseline?.reward) ? [el("span", { class: "key baseline" }), "baseline"] : null),
  );
}

// --- node details --------------------------------------------------------------------

function kindOf(run, node) {
  if (node.parent_id === null) return "baseline";
  const parent = run.nodes.find((n) => n.id === node.parent_id);
  return parent && parent.parent_id === null ? "first attempt" : `revision of ${node.parent_id}`;
}

function scoreParts(run, node) {
  const value = run.meta.config?.value || {};
  const parts = [];
  if (isNum(node.test_score)) parts.push(["project tests", node.test_score]);
  else if (isNum(node.reward)) parts.push(["project tests", node.reward]);
  if (value.generate_tests && isNum(node.test_score)) parts.push(["generated tests", node.generated_score]);
  else if (isNum(node.judge_score)) parts.push(["judge", node.judge_score]);
  if (isNum(node.sibling_score)) parts.push(["among siblings", node.sibling_score]);
  return parts;
}

function expansionText(node) {
  const e = node.expansion;
  if (!e) return null;
  const kind = e.arm === "widen" ? "a new first attempt" : "a revision";
  const why = { start: "one of the opening attempts", only: "the other kind had no room left" }[e.rule]
    || `chosen by ${e.rule}`;
  return `Made ${kind}: ${why}. Beat the best so far — first attempts ${e.widen_wins}/${e.widen_trials}, revisions ${e.deepen_wins}/${e.deepen_trials}.`;
}

function costText(node) {
  if (!node.cost_known) return "cost unknown";
  if (node.cost_usd === null) {
    const usage = node.usage;
    return usage ? `${tokens(usage.input_tokens)} in · ${tokens(usage.output_tokens)} out tokens` : "no cost reported";
  }
  return `$${node.cost_usd.toFixed(2)}`;
}

// Pull "3 passed, 2 failed" style counts out of a test runner's output.
function testCounts(detail) {
  if (!detail) return null;
  const counts = {};
  for (const word of ["passed", "failed", "error", "errors", "skipped"]) {
    const matches = [...detail.matchAll(new RegExp(`(\\d+) ${word}\\b`, "g"))];
    if (matches.length) counts[word.replace(/s$/, "") === "error" ? "error" : word] = Number(matches.at(-1)[1]);
  }
  return Object.keys(counts).length ? counts : null;
}

function detailsView(run, state, rerender) {
  const nodes = state.selected.map((id) => run.nodes.find((n) => n.id === id)).filter(Boolean);
  if (!nodes.length) return el("section", { class: "panel muted" }, "Select a node in the tree.");
  const tabs = [["diff", "Diff"], ["tests", "Test output"], ["summary", "Agent summary"], ["prompt", "Prompt"]];
  const bar = el("div", { class: "toolbar" },
    el("div", { class: "tabs", role: "tablist" }, tabs.map(([key, label]) => el("button", {
      class: state.tab === key ? "on" : "", role: "tab", "aria-selected": state.tab === key ? "true" : "false",
      onclick: () => { state.tab = key; rerender(); },
    }, label))),
    state.tab === "diff" ? el("div", { class: "seg" }, el("span", { class: "muted small" }, "against"),
      [["base", "start"], ["parent", "parent"]].map(([against, label]) => el("button", {
        class: state.against === against ? "on" : "",
        onclick: () => { state.against = against; rerender(); },
      }, label))) : null,
    nodes.length === 2 ? el("button", { class: "ghost-btn", onclick: () => { state.selected = [nodes[0].id]; rerender(); } },
      "✕ stop comparing") : null,
  );
  return el("section", { class: "col-right" },
    bar,
    el("div", { class: `details ${nodes.length === 2 ? "two" : ""}` }, nodes.map((node) => nodeView(run, node, state))));
}

function nodeView(run, node, state) {
  const parts = scoreParts(run, node);
  const counts = testCounts(node.eval_detail);
  const head = el("div", { class: "node-head" },
    el("div", { class: "node-badge", }, (() => {
      const b = el("span", { class: "score-ring" }, node.status === "evaluated" ? pct(node.reward) : node.status === "failed" ? "✕" : "…");
      b.style.borderColor = node.status === "evaluated" ? rewardColor(node.reward) : "";
      return b;
    })()),
    el("div", { class: "node-id" },
      el("h3", {}, node.id, node.id === run.best_id ? el("span", { class: "star" }, " ★ offered") : null),
      el("div", { class: "chips" },
        el("span", { class: "chip" }, kindOf(run, node)),
        el("span", { class: `chip status ${node.status}` }, node.status),
        counts ? Object.entries(counts).map(([k, v]) => el("span", { class: `chip ${k}` }, `${v} ${k}`)) : null,
      ),
    ),
  );
  const scores = parts.length ? el("div", { class: "scores" }, parts.map(([label, v]) =>
    el("div", { class: "score-row" }, el("span", { class: "muted small" }, label),
      meter(v ?? 0, rewardColor(v)), el("span", { class: "num small" }, score(v))))) : null;
  const facts = el("div", { class: "muted small node-facts" },
    `${duration(node.duration_s)} · ${costText(node)} · Q ${score(node.q)} over ${node.visits} visit${node.visits === 1 ? "" : "s"}`,
    node.branch ? [" · ", el("span", { class: "mono" }, node.branch)] : null);
  const exp = expansionText(node);

  let body;
  if (state.tab === "diff") {
    body = el("div", {}, el("p", { class: "muted" }, "Loading diff…"));
    loadDiff(run, node, state, body);
  } else if (state.tab === "tests") {
    body = node.eval_detail ? el("pre", { class: "output" }, node.eval_detail) : el("p", { class: "muted" }, "No test output recorded.");
  } else if (state.tab === "summary") {
    body = node.summary ? el("div", { class: "prose" }, node.summary) : el("p", { class: "muted" }, "No summary.");
  } else {
    body = node.prompt ? el("pre", { class: "output wrap" }, node.prompt) : el("p", { class: "muted" }, "No prompt (the baseline runs no agent).");
  }
  if (ui.canLaunch && node.parent_id !== null && node.branch && node.status === "evaluated") {
    head.append(el("span", { class: "spacer" }), el("button", {
      class: node.id === run.best_id ? "primary" : "",
      disabled: run.state === "running",
      title: run.state === "running" ? "Apply once the search has finished" : "Stage this attempt's changes in your working tree",
      onclick: () => applyDialog(run, node),
    }, "Apply…"));
  }
  return el("article", { class: "panel node-panel" }, head, scores, facts,
    exp ? el("div", { class: "callout subtle small" }, exp) : null, el("div", { class: "tab-body" }, body));
}

async function loadDiff(run, node, state, box) {
  if (!node.branch) {
    box.replaceChildren(el("p", { class: "muted" }, node.status === "running" ? "Still working — the diff appears when the attempt is committed." : "No snapshot branch for this node."));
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
  box.replaceChildren(
    el("p", { class: "muted small" }, result.stat, result.truncated ? " (truncated)" : ""),
    renderDiff(result.diff));
}

function renderDiff(text) {
  const files = [];
  let current = null;
  let oldNo = 0, newNo = 0;
  for (const line of text.split("\n")) {
    if (line.startsWith("diff --git")) {
      const name = line.replace(/^diff --git a\/(.*) b\/.*$/, "$1");
      current = { name, rows: [], add: 0, del: 0 };
      files.push(current);
      continue;
    }
    if (!current) continue;
    if (/^(index |--- |\+\+\+ |new file|deleted file|similarity|rename )/.test(line)) continue;
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/);
    if (hunk) {
      oldNo = Number(hunk[1]); newNo = Number(hunk[2]);
      current.rows.push(["hunk", "", "", line]);
    } else if (line.startsWith("+")) {
      current.rows.push(["add", "", newNo++, line.slice(1)]); current.add++;
    } else if (line.startsWith("-")) {
      current.rows.push(["del", oldNo++, "", line.slice(1)]); current.del++;
    } else if (line.startsWith("\\")) {
      current.rows.push(["meta", "", "", line]);
    } else if (line !== "" || current.rows.length) {
      current.rows.push(["ctx", oldNo++, newNo++, line.slice(1)]);
    }
  }
  return el("div", { class: "diff" }, files.map((f) => el("details", { class: "diff-file", open: true },
    el("summary", {}, el("span", { class: "mono" }, f.name),
      el("span", { class: "diffstat" }, el("span", { class: "plus" }, `+${f.add}`), " ", el("span", { class: "minus" }, `−${f.del}`))),
    el("table", { class: "diff-table" }, el("tbody", {}, f.rows.map(([kind, a, b, code]) =>
      el("tr", { class: kind },
        el("td", { class: "ln" }, a), el("td", { class: "ln" }, b),
        el("td", { class: "sign" }, kind === "add" ? "+" : kind === "del" ? "−" : ""),
        el("td", { class: "code" }, code || " "))))),
  )));
}

// --- new run -------------------------------------------------------------------------

const AGENTS = [
  ["openai", "Local model", "Ollama, llama.cpp, vLLM, LM Studio"],
  ["claude", "Claude Code", "the claude CLI"],
  ["codex", "Codex CLI", "the codex CLI"],
];
const STRATEGIES = [
  ["tree", "Tree search", "Revises the promising attempts and shows how each revision fared. The default."],
  ["best-of-n", "Best of N", "Every attempt a fresh one, scored as well. With parallel attempts they all run at once."],
];

async function showNew() {
  let timer = 0, probe = 0, alive = true;
  stopCurrent = () => { alive = false; clearTimeout(timer); clearTimeout(probe); };

  const launch = await api("/api/launch").catch(() => null);
  if (launch && launch.state === "running") return followLaunch(launch, () => alive, (t) => { timer = t; });

  let defaults;
  try {
    defaults = await api("/api/launch/defaults");
  } catch (error) {
    main.replaceChildren(el("p", { class: "callout warn" }, `Could not read the project settings: ${error.message}`));
    return;
  }
  const form = {
    task: "", agent: defaults.agent, model: defaults.model || (defaults.agent === "openai" ? "qwen2.5-coder:7b" : ""),
    strategy: defaults.strategy || "tree", max_nodes: Math.min(defaults.max_nodes || 8, 100),
    parallel: defaults.parallel || 1, generate_tests: defaults.agent === "openai" ? true : Boolean(defaults.generate_tests),
    value: defaults.value || "",
  };
  if (form.agent === "openai" && form.max_nodes > 12) form.max_nodes = 8;
  let checks = null, models = [];

  const checkList = el("div", { class: "checks" }, el("p", { class: "muted small" }, "Checking…"));
  const command = el("pre", { class: "cmd small" });
  const startBtn = el("button", { class: "primary big", type: "submit" }, "Start the search");
  const modelInput = el("input", { id: "f-model", list: "f-models", autocomplete: "off", spellcheck: "false" });
  const modelList = el("datalist", { id: "f-models" });
  const modelRow = el("label", { class: "field" });

  const refreshCommand = () => {
    const q = (x) => (/^[\w.:/@+-]+$/.test(x) ? x : `'${x.replace(/'/g, "'\\''")}'`);
    const parts = ["agent-mcts run", `--agent ${form.agent}`];
    if (form.model) parts.push(`--model ${q(form.model)}`);
    parts.push(`--strategy ${form.strategy}`, `-n ${form.max_nodes}`);
    if (form.parallel > 1) parts.push(`-j ${form.parallel}`);
    parts.push(form.generate_tests ? "--generate-tests" : "--no-generate-tests");
    if (form.value && form.value !== defaults.value) parts.push(`--value ${q(form.value)}`);
    const line = form.task.trim().split("\n")[0];
    parts.push(line ? q(line.length > 60 ? `${line.slice(0, 60)}…` : line) : "<task>");
    command.textContent = parts.join(" ");
    const blocked = !form.task.trim() || !checks || checks.some((c) => c.level === "fail");
    startBtn.disabled = blocked;
  };

  const runChecks = () => {
    clearTimeout(probe);
    probe = setTimeout(async () => {
      const qs = new URLSearchParams({ agent: form.agent, model: form.model || "", generate_tests: String(form.generate_tests), value: form.value || "" });
      try {
        const result = await api(`/api/launch/preflight?${qs}`);
        if (!alive) return;
        checks = result.checks;
        models = result.models || [];
      } catch (error) {
        checks = [{ level: "fail", name: "Checks", detail: error.message }];
      }
      modelList.replaceChildren(...models.map((m) => el("option", { value: m })));
      checkList.replaceChildren(...checks.map((c) => el("div", { class: `check ${c.level}` },
        el("span", { class: "check-icon" }, { ok: "✓", warn: "!", fail: "✕" }[c.level] || "·"),
        el("div", {}, el("strong", {}, c.name), el("div", { class: "muted small" }, c.detail)))));
      refreshCommand();
    }, 350);
  };

  const choice = (name, options, current, onPick) => el("div", { class: `choices ${name}`, role: "radiogroup" },
    options.map(([key, label, note]) => el("button", {
      type: "button", class: `choice ${current() === key ? "on" : ""}`, role: "radio",
      "aria-checked": current() === key ? "true" : "false",
      onclick: (event) => {
        onPick(key);
        for (const b of event.currentTarget.parentNode.children) {
          b.classList.toggle("on", b === event.currentTarget);
          b.setAttribute("aria-checked", b === event.currentTarget ? "true" : "false");
        }
      },
    }, el("strong", {}, label), el("span", { class: "muted small" }, note))));

  const renderModel = () => {
    modelInput.value = form.model || "";
    modelInput.placeholder = form.agent === "openai" ? "qwen2.5-coder:7b" : "the CLI's default";
    modelRow.replaceChildren(el("span", { class: "label" }, "Model"), modelInput, modelList,
      el("span", { class: "muted small" }, form.agent === "openai" ? "Pick one the server has, or type a name." : "Leave empty for the agent's default."));
  };
  modelInput.addEventListener("input", () => { form.model = modelInput.value.trim(); runChecks(); refreshCommand(); });
  renderModel();

  const number = (key, min, max) => {
    const input = el("input", { type: "number", min, max, value: form[key], class: "num-input" });
    input.addEventListener("input", () => {
      const v = Math.round(Number(input.value));
      if (v >= min && v <= max) { form[key] = v; refreshCommand(); }
    });
    return input;
  };
  const taskInput = el("textarea", { id: "f-task", rows: 5, placeholder: "e.g. Implement duration.parse as its docstring specifies", required: true });
  taskInput.addEventListener("input", () => { form.task = taskInput.value; refreshCommand(); });
  const valueInput = el("input", { value: form.value, spellcheck: "false", class: "mono" });
  valueInput.addEventListener("input", () => { form.value = valueInput.value.trim(); runChecks(); refreshCommand(); });
  const genBox = el("input", { type: "checkbox", checked: form.generate_tests });
  genBox.addEventListener("change", () => { form.generate_tests = genBox.checked; runChecks(); refreshCommand(); });

  const error = el("div");
  const submit = async (event) => {
    event.preventDefault();
    startBtn.disabled = true;
    error.replaceChildren();
    try {
      const status = await post("/api/launch", { ...form, task: form.task.trim(), model: form.model || null, value: form.value || null });
      followLaunch(status, () => alive, (t) => { timer = t; });
    } catch (e) {
      error.replaceChildren(el("p", { class: "callout warn" }, `Could not start: ${e.message}`));
      startBtn.disabled = false;
    }
  };

  main.replaceChildren(
    el("a", { href: "#/", class: "back" }, "← all runs"),
    el("div", { class: "page-head" }, el("h1", {}, "New run")),
    el("form", { class: "new-run", onsubmit: submit },
      el("div", { class: "panel form-main" },
        el("label", { class: "field", for: "f-task" }, el("span", { class: "label" }, "Task"), taskInput,
          el("span", { class: "muted small" }, "What to change, as you would tell a colleague. Each attempt gets this text.")),
        el("div", { class: "field" }, el("span", { class: "label" }, "Agent"),
          choice("agents", AGENTS, () => form.agent, (key) => {
            form.agent = key;
            if (key === "openai" && !form.model) form.model = "qwen2.5-coder:7b";
            if (key !== "openai" && form.model && form.model.includes(":")) form.model = "";
            renderModel(); runChecks(); refreshCommand();
          })),
        modelRow,
        el("div", { class: "field" }, el("span", { class: "label" }, "How to spend the attempts"),
          choice("strategies", STRATEGIES, () => form.strategy, (key) => { form.strategy = key; refreshCommand(); })),
        el("div", { class: "field-row" },
          el("label", { class: "field" }, el("span", { class: "label" }, "Attempts"), number("max_nodes", 1, 100),
            el("span", { class: "muted small" }, "Each is one full agent episode.")),
          el("label", { class: "field" }, el("span", { class: "label" }, "At once"), number("parallel", 1, 16),
            el("span", { class: "muted small" }, "Needs a server that serves requests in parallel."))),
        el("label", { class: "field check-field" }, genBox,
          el("div", {}, el("strong", {}, "Write tests from the task and score on them too"),
            el("div", { class: "muted small" }, "What raised the score on local models. Needs a pytest test command, or generate_command in the settings."))),
        el("label", { class: "field" }, el("span", { class: "label" }, "Test command"), valueInput,
          el("span", { class: "muted small" }, defaults.configured_value ? "From .agent-mcts.toml." : "Detected; change it if it is wrong.")),
      ),
      el("aside", { class: "form-side" },
        el("section", { class: "panel" }, el("div", { class: "panel-head" }, el("h2", {}, "Before starting")), checkList),
        el("section", { class: "panel" }, el("div", { class: "panel-head" }, el("h2", {}, "Same as")), command),
        startBtn, error,
      ),
    ),
  );
  taskInput.focus();
  refreshCommand();
  runChecks();
}

// While a launched run has not written its journal yet (tests being written, baseline
// being scored), show its output; once it has, go to its page.
function followLaunch(status, alive, setTimer) {
  const log = el("pre", { class: "output launch-log" });
  const head = el("div", { class: "launch-head" });
  const stop = el("button", { class: "danger", onclick: async () => {
    if (!confirm("Stop this run?")) return;
    try { await post("/api/launch/stop"); } catch (error) { alert(error.message); }
  } }, "■ Stop");
  main.replaceChildren(el("a", { href: "#/", class: "back" }, "← all runs"),
    el("section", { class: "panel launch" }, head, log));
  const update = (s) => {
    if (s.run_id) { location.hash = `#/run/${encodeURIComponent(s.run_id)}`; return; }
    if (s.state === "running") {
      head.replaceChildren(el("span", { class: "spin-dot" }),
        el("div", {}, el("h1", {}, s.stopping ? "Stopping…" : "Starting the search"),
          el("div", { class: "muted small" }, `${duration(s.elapsed_s)} · writing tests and scoring the untouched code comes first`)),
        el("span", { class: "spacer" }), s.stopping ? null : stop);
    } else {
      head.replaceChildren(el("div", {}, el("h1", {}, "The run ended before it started searching"),
        el("div", { class: "muted small" }, `exit code ${s.returncode}. Its output is below.`)),
        el("span", { class: "spacer" }), el("a", { class: "btn", href: "#/new", onclick: () => setTimeout(route, 0) }, "Back to the form"));
    }
    log.textContent = s.log || "(no output yet)";
    log.scrollTop = log.scrollHeight;
    if (s.state === "running") {
      setTimer(setTimeout(async () => {
        if (!alive()) return;
        try { update(await api("/api/launch")); } catch { setTimer(setTimeout(() => alive() && update(s), 2000)); }
      }, 1000));
    }
  };
  update(status);
}

// --- apply ---------------------------------------------------------------------------

async function applyDialog(run, node) {
  const body = el("div", { class: "dialog-body" }, el("p", { class: "muted" }, "Loading the change…"));
  const applyBtn = el("button", { class: "primary", disabled: true }, `Apply ${node.id}`);
  const cancel = el("button", { onclick: () => dialog.close() }, "Cancel");
  const dialog = el("dialog", { class: "apply-dialog" },
    el("h3", {}, `Apply ${node.id}?`),
    el("p", {}, "Its changes are staged in your working tree with ", el("code", {}, "git merge --squash"),
      ". Nothing is committed: review them with ", el("code", {}, "git diff --cached"), ", then commit."),
    body, el("div", { class: "dialog-actions" }, cancel, applyBtn));
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  try {
    const result = await api(`/api/runs/${encodeURIComponent(run.meta.run_id)}/nodes/${node.id}/diff?against=base`);
    const ring = el("span", { class: "score-ring small-ring" }, pct(node.reward));
    ring.style.borderColor = rewardColor(node.reward);
    body.replaceChildren(el("div", { class: "apply-summary" }, ring,
      el("div", {}, el("strong", {}, `${node.id} · ${kindOf(run, node)}`),
        el("div", { class: "muted small" }, result.stat || "no changes"))));
    applyBtn.disabled = !result.diff;
  } catch (error) {
    body.replaceChildren(el("p", { class: "callout warn" }, `No diff: ${error.message}`));
  }
  applyBtn.addEventListener("click", async () => {
    applyBtn.disabled = true;
    applyBtn.textContent = "Applying…";
    try {
      const result = await post(`/api/runs/${encodeURIComponent(run.meta.run_id)}/nodes/${node.id}/apply`);
      body.replaceChildren(
        el("p", { class: `callout ${result.ok ? "ok" : "warn"}` }, result.ok ? `Staged ${node.id}.` : "Not applied."),
        result.output ? el("pre", { class: "output wrap" }, result.output) : null);
      applyBtn.remove();
      cancel.textContent = "Close";
    } catch (error) {
      body.append(el("p", { class: "callout warn" }, `Could not apply: ${error.message}`));
      applyBtn.textContent = `Apply ${node.id}`;
      applyBtn.disabled = false;
    }
  });
}

// --- routing -------------------------------------------------------------------------

function route() {
  for (const dialog of document.querySelectorAll("dialog")) dialog.close();
  stopCurrent();
  stopCurrent = () => {};
  const match = location.hash.match(/^#\/run\/(.+)$/);
  if (match) showRun(decodeURIComponent(match[1]));
  else if (location.hash === "#/new" && ui.canLaunch) showNew();
  else showRuns();
}

window.addEventListener("hashchange", route);
api("/api/repo").then((info) => {
  const repo = info.repo || "";
  document.getElementById("repo").textContent = repo.split("/").filter(Boolean).at(-1) || repo;
  document.getElementById("repo").title = repo;
  ui.canLaunch = Boolean(info.can_launch);
  document.getElementById("mode").textContent = ui.canLaunch ? "" : "read-only";
}).catch(() => {}).finally(route);
