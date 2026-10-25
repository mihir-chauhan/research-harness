// The research swarm as a tree over time: one lane per agent, x = round, an edge from every node to the node it
// started from. Kept changes are filled, reverted ones hollow, running ones pulse, breakthroughs carry a ring, and the
// line from the baseline to the best node (the champion once frozen) is drawn heavier, with the best node in vermilion.
//
//   const g = SwarmGraph.mount(container, data, {readOnly, onSelect(node)});
//   g.update(data);        // new state from a poll: drawn again in place (zoom, scroll and selection are kept)
//   g.select('n4');        // highlight a node and scroll it into view (does not call onSelect)
//   g.destroy();
//
// `data` is the swarm state of GET /api/projects/{pid}/swarm or GET /papers/{id}/swarm.json: {meta, agents, nodes}.
// Self-contained: the styles go in through CSSOM (adoptedStyleSheets), so a page needs only this script. Every string
// from the data reaches the DOM as text (textContent / attributes), never as markup.
(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const PALETTE = 10;
  const KNOWN = {mechanism: 0, scale: 1, borrow: 2, contrarian: 3, simplify: 4, theory: 5, stress: 6, refine: 7, transplant: 8};
  const CSS = `
.sg, .sg-palette { --sg-c0:#2f5f8f; --sg-c1:#9c6a12; --sg-c2:#2b7866; --sg-c3:#74508e; --sg-c4:#5b6c20; --sg-c5:#3c4e9c; --sg-c6:#97582c;
  --sg-c7:#2f7b97; --sg-c8:#8a4c69; --sg-c9:#56616c; --sg-lane:color-mix(in srgb, var(--ink, #141414) 9%, transparent);
  --sg-edge:color-mix(in srgb, var(--graphite, #5d5a55) 62%, transparent); --sg-paper:var(--paper, #f6f5f1); }
.sg { position:relative; font-family:var(--sans, system-ui, sans-serif); color:var(--ink, #141414); }
@media (prefers-color-scheme: dark) {
  .sg, .sg-palette { --sg-c0:#82acd8; --sg-c1:#d8a64c; --sg-c2:#6cc2ad; --sg-c3:#bb98d6; --sg-c4:#aabd63; --sg-c5:#8f9de2; --sg-c6:#d69c6e;
    --sg-c7:#7cc1dc; --sg-c8:#d697b5; --sg-c9:#a4aeb9; }
}
.sg-bar { display:flex; align-items:center; gap:0.35rem; flex-wrap:wrap; margin:0 0 0.5rem; font-size:0.8rem; color:var(--graphite, #5d5a55); }
.sg-bar .sg-key { display:flex; flex-wrap:wrap; gap:0.25rem 0.85rem; margin-right:auto; }
.sg-bar .sg-key span { display:inline-flex; align-items:center; gap:0.35rem; white-space:nowrap; }
.sg-bar .sg-key svg { flex:none; overflow:visible; }
.sg-zoom { display:inline-flex; border:1px solid var(--edge, rgba(20,20,20,.26)); border-radius:999px; overflow:hidden; }
.sg-zoom button { all:unset; box-sizing:border-box; min-width:2.1rem; height:1.9rem; padding:0 0.55rem; display:inline-grid; place-items:center;
  font:400 0.82rem/1 var(--sans, system-ui); color:var(--ink, #141414); cursor:pointer; }
.sg-zoom button + button { border-left:1px solid var(--rule, #dcd9d2); }
.sg-zoom button:hover { background:var(--wash, #eceae4); }
.sg-zoom button:focus-visible { outline:2px solid var(--focus, #d9391e); outline-offset:-2px; }
.sg-frame { display:grid; grid-template-columns:var(--sg-lw, 11rem) minmax(0, 1fr); border-top:1px solid var(--rule, #dcd9d2); border-bottom:1px solid var(--rule, #dcd9d2); }
.sg-labels { position:relative; border-right:1px solid var(--rule, #dcd9d2); }
.sg-lab { position:absolute; left:0; right:0; display:flex; align-items:center; gap:0.4rem; padding:0 0.5rem 0 0.1rem; font-size:0.78rem; line-height:1.15; min-width:0; }
.sg-lab .sg-id { font-family:var(--mono, ui-monospace, monospace); font-size:0.72rem; color:var(--graphite, #5d5a55); flex:none; }
.sg-lab .sg-t { min-width:0; display:flex; flex-direction:column; }
.sg-lab .sg-t b { font-weight:400; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.sg-lab .sg-t i { font-style:normal; font-size:0.68rem; color:var(--graphite, #5d5a55); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.sg-lab .sg-t i.sg-you { color:var(--red-ink, #b32c14); }
.sg-lab.sg-parked { opacity:0.55; }
.sg-sw { flex:none; width:0.62rem; height:0.62rem; border-radius:50%; background:currentColor; }
.sg-scroll { overflow-x:auto; overflow-y:hidden; touch-action:pan-x pan-y; scrollbar-width:thin; scrollbar-color:var(--rule, #dcd9d2) transparent; overscroll-behavior-x:contain; }
.sg-scroll:focus-visible { outline:2px solid var(--focus, #d9391e); outline-offset:-2px; }
.sg-scroll svg { display:block; overflow:visible; }
.sg svg text { font-family:var(--mono, ui-monospace, monospace); font-size:10px; fill:var(--graphite, #5d5a55); }
.sg .sg-axis line { stroke:var(--rule, #dcd9d2); stroke-width:1; }
.sg .sg-budget { stroke:var(--graphite, #5d5a55); stroke-width:1; stroke-dasharray:2 3; opacity:0.6; }
.sg .sg-now { stroke:var(--red, #d9391e); stroke-width:1; opacity:0.55; }
.sg .sg-laneline { stroke:var(--sg-lane); stroke-width:1; }
.sg .sg-laneline.sg-follow { stroke-dasharray:1 3; stroke:var(--sg-edge); }
.sg .sg-laneline.sg-steer { stroke-dasharray:4 3; stroke:var(--red, #d9391e); opacity:0.6; }
.sg .sg-edge { fill:none; stroke:var(--sg-edge); stroke-width:1; }
.sg .sg-edge.sg-kept { stroke:currentColor; stroke-width:1.6; opacity:0.85; }
.sg .sg-edge.sg-rev { stroke-dasharray:3 3; }
.sg .sg-edge.sg-best { stroke:var(--ink, #141414); stroke-width:2.6; opacity:1; stroke-dasharray:none; }
.sg .sg-edge.sg-run { stroke:currentColor; stroke-dasharray:2 3; opacity:0.9; }
.sg .sg-node { cursor:pointer; outline:none; }
.sg.sg-ro.sg-noselect .sg-node { cursor:default; }
.sg .sg-node .sg-dot { stroke:currentColor; stroke-width:1.6; fill:currentColor; }
.sg .sg-node.sg-rev .sg-dot { fill:var(--sg-paper); }
.sg .sg-node.sg-fail .sg-dot { fill:var(--sg-paper); stroke:var(--graphite, #5d5a55); }
.sg .sg-node .sg-x { stroke:var(--graphite, #5d5a55); stroke-width:1.4; }
.sg .sg-node.sg-base .sg-dot { fill:var(--ink, #141414); stroke:var(--ink, #141414); }
.sg .sg-node.sg-running .sg-dot { fill:var(--sg-paper); stroke-dasharray:2 2; }
.sg .sg-node .sg-pulse { fill:none; stroke:currentColor; stroke-width:1.5; transform-box:fill-box; transform-origin:center; animation:sg-pulse 1.4s ease-out infinite; }
.sg .sg-node .sg-ring { fill:none; stroke:var(--ink, #141414); stroke-width:1.2; }
.sg .sg-node.sg-top .sg-dot { fill:var(--red, #d9391e); stroke:var(--red, #d9391e); }
.sg .sg-node.sg-top .sg-ring { stroke:var(--red, #d9391e); stroke-width:1.6; }
.sg .sg-node .sg-sel { fill:none; stroke:var(--focus, #d9391e); stroke-width:2; opacity:0; }
.sg .sg-node.sg-on .sg-sel { opacity:1; stroke:var(--ink, #141414); }
.sg .sg-node:focus-visible .sg-sel { opacity:1; stroke:var(--focus, #d9391e); }
.sg .sg-node:hover .sg-dot { stroke-width:2.4; }
.sg .sg-node .sg-hit { fill:transparent; stroke:none; }
.sg .sg-toplabel { fill:var(--red-ink, #b32c14); font-weight:700; }
@keyframes sg-pulse { from { transform:scale(1); opacity:0.9; } to { transform:scale(2.4); opacity:0; } }
@media (prefers-reduced-motion: reduce) { .sg .sg-node .sg-pulse { animation:none; opacity:0.6; } }
.sg-tip { position:absolute; z-index:20; max-width:17rem; padding:0.5rem 0.65rem; background:var(--surface, #fff); color:var(--ink, #141414);
  border:1px solid var(--rule, #dcd9d2); border-radius:10px; box-shadow:var(--lift, 0 10px 30px -18px rgba(0,0,0,.3)); font-size:0.78rem; line-height:1.35; pointer-events:none; }
.sg-tip b { font-family:var(--mono, ui-monospace, monospace); font-weight:700; }
.sg-tip .sg-tip-s { font-family:var(--mono, ui-monospace, monospace); }
.sg-tip p { margin:0.2rem 0 0; color:var(--graphite, #5d5a55); }
.sg-list { margin-top:0.6rem; font-size:0.84rem; }
.sg-list > summary { cursor:pointer; color:var(--graphite, #5d5a55); width:fit-content; border-radius:6px; }
.sg-list > summary:hover { color:var(--ink, #141414); }
.sg-list .sg-tw { overflow-x:auto; margin-top:0.5rem; }
.sg-list table { border-collapse:collapse; width:100%; font-size:0.8rem; }
.sg-list th, .sg-list td { text-align:left; padding:0.3rem 0.5rem 0.3rem 0; border-bottom:1px solid var(--rule, #dcd9d2); vertical-align:top; }
.sg-list th { font-weight:400; color:var(--graphite, #5d5a55); white-space:nowrap; }
.sg-list td.sg-n { font-family:var(--mono, ui-monospace, monospace); white-space:nowrap; }
.sg-list td.sg-ch { min-width:14rem; }
.sg-list button { all:unset; cursor:pointer; font-family:var(--mono, ui-monospace, monospace); text-decoration:underline; text-decoration-color:var(--red, #d9391e); text-underline-offset:0.18em; }
.sg-list button:focus-visible { outline:2px solid var(--focus, #d9391e); outline-offset:2px; border-radius:3px; }
.sg-empty { color:var(--graphite, #5d5a55); font-size:0.9rem; padding:1.4rem 0; }
@media (max-width: 560px) { .sg { --sg-lw: 6.6rem; } .sg-lab { font-size:0.68rem; gap:0.3rem; } .sg-lab .sg-id { font-size:0.64rem; } .sg-lab .sg-t i { display:none; }
  .sg-lab .sg-t b { white-space:normal; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; line-height:1.1; } }
`;
  let installed = false;
  function install() {
    if (installed || document.documentElement.hasAttribute('data-sg-css')) return;   // the script may be on a page twice
    installed = true;
    document.documentElement.setAttribute('data-sg-css', '');
    let text = CSS;
    for (let i = 0; i < PALETTE; i++) text += `\n.sg .sg-c${i}, .sg-palette .sg-c${i} { color: var(--sg-c${i}); }`;
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(text);
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
      return;
    } catch (e) { /* an older browser: rules go into the page's own stylesheet below */ }
    const own = Array.from(document.styleSheets).find(s => { try { return !!s.cssRules; } catch (e) { return false; } });
    if (!own) return;
    const rules = text.replace(/\/\*[\s\S]*?\*\//g, '');
    let depth = 0, start = 0;
    for (let i = 0; i < rules.length; i++) {          // split at top-level closing braces
      if (rules[i] === '{') depth++;
      else if (rules[i] === '}' && --depth === 0) {
        const r = rules.slice(start, i + 1).trim();
        start = i + 1;
        try { own.insertRule(r, own.cssRules.length); } catch (e) { /* a rule this browser does not know */ }
      }
    }
  }

  // ------------------------------------------------------------------ helpers
  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') e.className = v; else e.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    return e;
  }
  function svg(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined && v !== false) e.setAttribute(k, String(v));
    if (parent) parent.append(e);
    return e;
  }
  const num = x => (typeof x === 'number' && isFinite(x)) ? x : null;
  function fmt(x) {
    x = num(x);
    if (x === null) return 'n/a';
    const a = Math.abs(x);
    if (a >= 10000) return Math.round(x).toLocaleString('en-US');
    if (a >= 100) return String(Math.round(x * 10) / 10);
    return String(Number(x.toPrecision(4)));
  }
  const idNum = id => parseInt(String(id || '').replace(/\D/g, ''), 10) || 0;
  function colorOf(key, agentId) {
    if (key && Object.prototype.hasOwnProperty.call(KNOWN, key)) return KNOWN[key];
    let h = 0;
    for (const c of String(key || agentId || '')) h = (h * 31 + c.charCodeAt(0)) >>> 0;
    return h % PALETTE;
  }
  function outcome(n, top) {
    if (n.state === 'running') return 'running';
    if (!n.agent && !n.parent) return 'baseline';
    if (n.ok === false) return n.note ? 'refused' : 'failed';
    if (n.id === top) return 'best';
    if (n.breakthrough) return 'breakthrough';
    return n.kept ? 'kept' : 'reverted';
  }
  const OUTCOME_TEXT = {running: 'running now', baseline: 'the baseline', refused: 'refused by the verifier', failed: 'did not run',
    best: 'the best so far', breakthrough: 'a breakthrough (new best when it ran)', kept: 'kept: better than its parent', reverted: 'reverted: no better than its parent'};

  // ------------------------------------------------------------------ the component
  function mount(container, data, opts) {
    install();
    opts = opts || {};
    const ro = !!opts.readOnly;
    const root = el('div', {class: 'sg' + (ro ? ' sg-ro' : '') + (opts.onSelect ? '' : ' sg-noselect')});
    const key = el('div', {class: 'sg-key', 'aria-hidden': 'true'});
    const zoomOut = el('button', {type: 'button', 'aria-label': 'Zoom out', title: 'Zoom out'}, '−');
    const zoomFit = el('button', {type: 'button', 'aria-label': 'Fit the whole tree', title: 'Fit the whole tree'}, 'Fit');
    const zoomIn = el('button', {type: 'button', 'aria-label': 'Zoom in', title: 'Zoom in'}, '+');
    const bar = el('div', {class: 'sg-bar'}, key, el('div', {class: 'sg-zoom', role: 'group', 'aria-label': 'Zoom'}, zoomOut, zoomFit, zoomIn));
    const labels = el('div', {class: 'sg-labels', 'aria-hidden': 'true'});
    const scroller = el('div', {class: 'sg-scroll', tabindex: '0', role: 'group', 'aria-label': 'The search tree. Each point is one change an agent tried. Scroll sideways to move through the rounds.'});
    const frame = el('div', {class: 'sg-frame'}, labels, scroller);
    const tip = el('div', {class: 'sg-tip', role: 'tooltip', hidden: true});
    const tbody = el('tbody');
    const list = el('details', {class: 'sg-list'}, el('summary', {}, 'The tree as a list'),
      el('div', {class: 'sg-tw'}, el('table', {}, el('thead', {}, el('tr', {}, ['Node', 'Round', 'Agent', 'From', 'Score', 'Outcome', 'Change'].map(t => el('th', {scope: 'col'}, t)))), tbody)));
    const empty = el('p', {class: 'sg-empty', hidden: true}, 'No search yet: the swarm has not started.');
    root.append(bar, frame, empty, list, tip);
    container.append(root);

    let cur = data || {}, selected = null, zoom = 1, pinned = true, frontier = 0, lastSvg = null, layout = null, listKey = '';

    function computeLayout(d) {
      const nodes = (d.nodes || []).slice().sort((a, b) => (a.round || 0) - (b.round || 0) || idNum(a.id) - idNum(b.id));
      const agents = (d.agents || []).slice().sort((a, b) => idNum(a.id) - idNum(b.id));
      const meta = d.meta || {};
      const sum = meta.summary || {};
      let top = meta.champion || sum.best_node || null;
      const rows = [{id: null}].concat(agents);
      const rowOf = {};
      agents.forEach((a, i) => { rowOf[a.id] = i + 1; });
      const byId = {};
      nodes.forEach(n => { byId[n.id] = n; });
      // agents seen only in nodes (a line not sent yet) still get a lane
      for (const n of nodes) if (n.agent && rowOf[n.agent] === undefined) { rowOf[n.agent] = rows.length; rows.push({id: n.agent, bias: {key: n.bias, label: n.bias}}); }
      if (top && !meta.champion && byId[top] && !byId[top].parent) top = null;   // nothing has beaten the baseline yet
      const maxRound = nodes.reduce((m, n) => Math.max(m, n.round || 0), 0);
      const budget = num(meta.max_rounds) || 0;
      const best = new Set();
      for (let n = byId[top], guard = 0; n && guard < 10000; n = byId[n.parent], guard++) best.add(n.id);
      const running = nodes.some(n => n.state === 'running');
      return {nodes, agents, rows, rowOf, byId, top, maxRound, budget, best, running, meta};
    }

    function geometry(L) {
      const avail = Math.max(160, scroller.clientWidth || (container.clientWidth - 150) || 600);
      const cols = Math.max(L.maxRound, L.budget, 4) + 1;
      const fit = (avail - 46) / cols;
      const narrow = avail < 420;
      const colW = Math.max(narrow ? 15 : 13, Math.min(64, fit)) * zoom;
      const rowH = narrow ? 30 : (L.rows.length > 16 ? 28 : 34);
      const axisH = 24, padL = 18, padR = 30;
      const width = Math.ceil(padL + (cols - 1) * colW + padR);
      const height = axisH + L.rows.length * rowH + 8;
      const r = Math.max(3.6, Math.min(7, colW * 0.3));
      return {colW, rowH, axisH, padL, width, height, r, x: rnd => padL + rnd * colW, y: row => axisH + row * rowH + rowH / 2};
    }

    function laneLabel(row, i, G, L) {
      const top = G.y(i) - G.rowH / 2;
      if (!row.id) {
        const lab = el('div', {class: 'sg-lab'}, el('span', {class: 'sg-sw'}), el('span', {class: 'sg-t'}, el('b', {}, 'Start'), el('i', {}, 'the baseline')));
        lab.style.top = top + 'px'; lab.style.height = G.rowH + 'px';
        lab.firstChild.style.background = 'var(--ink, #141414)';
        return lab;
      }
      const b = row.bias || {};
      const sub = row.steered ? (typeof row.steered === 'object' && row.steered.text ? 'your direction' : 'steered by the owner')
        : row.follower_of ? 'follows ' + row.follower_of : row.status === 'parked' ? 'parked' : '';
      const lab = el('div', {class: 'sg-lab sg-c' + colorOf(b.key, row.id) + (row.status === 'parked' ? ' sg-parked' : ''), title: (b.label || b.key || '') + (b.prompt ? ': ' + b.prompt : '')},
        el('span', {class: 'sg-sw'}), el('span', {class: 'sg-id'}, row.id),
        el('span', {class: 'sg-t'}, el('b', {}, b.label || b.key || 'agent'), sub ? el('i', {class: row.steered ? 'sg-you' : ''}, sub) : null));
      lab.style.top = top + 'px'; lab.style.height = G.rowH + 'px';
      return lab;
    }

    function edgePath(x1, y1, x2, y2, colW) {
      if (Math.abs(y1 - y2) < 0.5) return `M${x1},${y1}H${x2}`;
      const dx = x2 - x1, b = Math.max(6, Math.min(dx * 0.92, colW * 1.25));
      return `M${x1},${y1}C${x1 + b * 0.55},${y1} ${x1 + b * 0.45},${y2} ${x1 + b},${y2}H${x2}`;
    }

    function draw() {
      const d = cur || {};
      const L = layout = computeLayout(d);
      const hasNodes = L.nodes.length > 0;
      frame.hidden = !hasNodes; bar.hidden = !hasNodes; list.hidden = !hasNodes; empty.hidden = hasNodes;
      if (!hasNodes) return;
      const G = geometry(L);
      const keepLeft = scroller.scrollLeft;
      const focusedId = (document.activeElement && document.activeElement.closest && root.contains(document.activeElement) && document.activeElement.dataset) ? document.activeElement.dataset.node : null;

      // lanes on the left
      labels.replaceChildren(...L.rows.map((row, i) => laneLabel(row, i, G, L)));
      labels.style.height = G.height + 'px';

      const s = svg('svg', {width: G.width, height: G.height, viewBox: `0 0 ${G.width} ${G.height}`});
      // axis: round numbers, the budget, the frontier
      const ax = svg('g', {class: 'sg-axis', 'aria-hidden': 'true'}, s);
      const every = Math.max(1, Math.ceil(30 / G.colW));
      const nice = [1, 2, 5, 10, 20, 25, 50, 100].find(k => k >= every) || every;
      const cols = Math.max(L.maxRound, L.budget, 4);
      for (let r = 0; r <= cols; r += nice) {
        const t = svg('text', {x: G.x(r), y: 13, 'text-anchor': 'middle'}, ax);
        t.textContent = r === 0 ? '0' : String(r);
      }
      svg('line', {x1: 0, x2: G.width, y1: G.axisH - 4, y2: G.axisH - 4}, ax);
      if (L.budget && L.budget >= L.maxRound) {
        svg('line', {class: 'sg-budget', x1: G.x(L.budget), x2: G.x(L.budget), y1: G.axisH - 4, y2: G.height}, ax);
      }
      if (L.running) svg('line', {class: 'sg-now', x1: G.x(L.maxRound), x2: G.x(L.maxRound), y1: G.axisH - 4, y2: G.height}, ax);

      // lane lines: from where the agent starts to the latest round
      const lanes = svg('g', {'aria-hidden': 'true'}, s);
      L.rows.forEach((row, i) => {
        if (!row.id) return;
        const own = L.nodes.filter(n => n.agent === row.id);
        const origin = L.byId[row.origin] || L.byId[row.follower_of];
        const from = own.length ? Math.min(own[0].round || 0, origin ? origin.round || 0 : Infinity) : (origin ? origin.round || 0 : 0);
        const to = row.status === 'parked' && own.length ? own[own.length - 1].round : Math.max(L.maxRound, from);
        const cls = 'sg-laneline' + (row.steered ? ' sg-steer' : row.follower_of ? ' sg-follow' : '');
        svg('line', {class: cls, x1: G.x(from), x2: G.x(to) + (to === from ? 0 : 0), y1: G.y(i), y2: G.y(i)}, lanes);
      });

      // edges (the best line last, on top)
      const edges = svg('g', {'aria-hidden': 'true'}, s);
      const bestEdges = [];
      for (const n of L.nodes) {
        const p = L.byId[n.parent];
        if (!p) continue;
        const rowN = n.agent ? L.rowOf[n.agent] : 0, rowP = p.agent ? L.rowOf[p.agent] : 0;
        const dpath = edgePath(G.x(p.round || 0), G.y(rowP), G.x(n.round || 0), G.y(rowN), G.colW);
        const agent = L.rows[rowN] || {};
        const c = 'sg-c' + colorOf((agent.bias || {}).key || n.bias, n.agent);
        const onBest = L.best.has(n.id) && L.best.has(p.id);
        const kind = n.state === 'running' ? 'sg-run' : (n.kept && n.ok !== false) ? 'sg-kept' : 'sg-rev';
        const e = svg('path', {class: `sg-edge ${kind} ${c}`, d: dpath}, edges);
        if (onBest) bestEdges.push(dpath);
        void e;
      }
      for (const dp of bestEdges) svg('path', {class: 'sg-edge sg-best', d: dp}, edges);

      // nodes
      const layer = svg('g', {}, s);
      for (const n of L.nodes) {
        const row = n.agent ? (L.rowOf[n.agent] || 0) : 0;
        const agent = L.rows[row] || {};
        const oc = outcome(n, L.top);
        const cls = ['sg-node', 'sg-c' + colorOf((agent.bias || {}).key || n.bias, n.agent)];
        if (oc === 'baseline') cls.push('sg-base');
        if (oc === 'running') cls.push('sg-running');
        if (oc === 'refused' || oc === 'failed') cls.push('sg-fail');
        else if (!n.kept && oc !== 'baseline' && oc !== 'running') cls.push('sg-rev');
        if (n.id === L.top) cls.push('sg-top');
        if (n.id === selected) cls.push('sg-on');
        const label = `${n.id}, round ${n.round || 0}${n.agent ? ', agent ' + n.agent : ''}${(agent.bias || {}).label ? ' (' + agent.bias.label + ')' : ''}, score ${fmt(n.score)}, ${OUTCOME_TEXT[oc]}`;
        const g = svg('g', {class: cls.join(' '), transform: `translate(${G.x(n.round || 0)},${G.y(row)})`, 'data-node': n.id,
          tabindex: opts.onSelect ? '0' : null, role: opts.onSelect ? 'button' : 'img', 'aria-label': label,
          'aria-pressed': opts.onSelect ? String(n.id === selected) : null}, layer);
        g.dataset.node = n.id;
        svg('circle', {class: 'sg-hit', r: Math.max(11, G.r + 6)}, g);
        if (oc === 'running') svg('circle', {class: 'sg-pulse', r: G.r}, g);
        if (n.breakthrough || n.id === L.top) svg('circle', {class: 'sg-ring', r: G.r + 3.4}, g);
        svg('circle', {class: 'sg-dot', r: oc === 'baseline' ? G.r + 0.8 : G.r}, g);
        if (oc === 'refused' || oc === 'failed') {
          const k = G.r * 0.55;
          svg('path', {class: 'sg-x', d: `M${-k},${-k}L${k},${k}M${k},${-k}L${-k},${k}`}, g);
        }
        svg('circle', {class: 'sg-sel', r: G.r + 6.5}, g);
        if (n.id === L.top) {
          const t = svg('text', {class: 'sg-toplabel', x: 0, y: -G.r - 7, 'text-anchor': 'middle'}, g);
          t.textContent = (L.meta && L.meta.champion) ? 'champion' : 'best';
        }
      }
      if (lastSvg) lastSvg.replaceWith(s); else scroller.append(s);
      lastSvg = s;
      // scroll: follow the frontier while it moves, unless the person has scrolled away from it
      frontier = G.x(L.maxRound);
      if (pinned) scroller.scrollLeft = Math.max(0, frontier + 40 - scroller.clientWidth);
      else scroller.scrollLeft = keepLeft;
      if (focusedId) { const f = layer.querySelector(`[data-node="${CSS_ESC(focusedId)}"]`); if (f) f.focus({preventScroll: true}); }
      drawKey(L);
      drawList(L);
    }

    function drawKey(L) {
      const item = (shape, text) => {
        const s = svg('svg', {width: 14, height: 14, viewBox: '-7 -7 14 14', 'aria-hidden': 'true'});
        shape(s);
        return el('span', {}, s, text);
      };
      const k = [
        item(s => svg('circle', {r: 4.2, fill: 'currentColor', stroke: 'currentColor'}, s), 'kept'),
        item(s => svg('circle', {r: 4.2, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5}, s), 'reverted'),
        item(s => { svg('circle', {r: 3.4, fill: 'currentColor'}, s); svg('circle', {r: 6, fill: 'none', stroke: 'currentColor', 'stroke-width': 1}, s); }, 'breakthrough'),
        item(s => svg('path', {d: 'M-7,0H7', stroke: 'currentColor', 'stroke-width': 2.6}, s), 'line to the best'),
      ];
      if (L.running) k.push(item(s => svg('circle', {r: 4.2, fill: 'none', stroke: 'currentColor', 'stroke-dasharray': '2 2', 'stroke-width': 1.5}, s), 'running'));
      key.replaceChildren(...k);
    }

    function drawList(L) {
      const sig = L.nodes.map(n => [n.id, n.state, n.score, n.kept, n.breakthrough, n.ok].join(':')).join('|') + '|' + L.top + '|' + selected;
      if (sig === listKey) return;
      listKey = sig;
      tbody.replaceChildren(...L.nodes.slice().reverse().map(n => {
        const agent = L.rows[n.agent ? L.rowOf[n.agent] : 0] || {};
        const btn = opts.onSelect ? el('button', {type: 'button', 'aria-label': 'Show ' + n.id}, n.id) : n.id;
        if (opts.onSelect) btn.addEventListener('click', () => choose(n.id));
        return el('tr', {}, el('td', {class: 'sg-n'}, btn), el('td', {class: 'sg-n'}, String(n.round || 0)),
          el('td', {}, n.agent ? `${n.agent} ${(agent.bias || {}).label || ''}` : 'baseline'), el('td', {class: 'sg-n'}, n.parent || ''),
          el('td', {class: 'sg-n'}, fmt(n.score)), el('td', {}, OUTCOME_TEXT[outcome(n, L.top)]), el('td', {class: 'sg-ch'}, n.change || ''));
      }));
    }

    function CSS_ESC(s) { return (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/[^a-zA-Z0-9_-]/g, ''); }

    function choose(id) {
      const n = layout && layout.byId[id];
      if (!n) return;
      setSelected(id);
      if (opts.onSelect) opts.onSelect(n);
    }
    function setSelected(id) {
      selected = id;
      if (!lastSvg) return;
      for (const g of lastSvg.querySelectorAll('.sg-node')) {
        const on = g.dataset.node === id;
        g.classList.toggle('sg-on', on);
        if (opts.onSelect) g.setAttribute('aria-pressed', String(on));
      }
    }
    function reveal(id) {
      const g = lastSvg && lastSvg.querySelector(`[data-node="${CSS_ESC(id)}"]`);
      if (!g) return;
      const box = g.getBBox ? g.getCTM() : null;
      const x = box ? box.e : 0;
      if (x < scroller.scrollLeft + 30 || x > scroller.scrollLeft + scroller.clientWidth - 30) {
        pinned = false;
        scroller.scrollLeft = Math.max(0, x - scroller.clientWidth / 2);
      }
    }

    // tooltips
    function showTip(g) {
      const n = layout && layout.byId[g.dataset.node];
      if (!n) return;
      const agent = layout.rows[n.agent ? layout.rowOf[n.agent] : 0] || {};
      const oc = outcome(n, layout.top);
      const change = (n.change || '').length > 150 ? n.change.slice(0, 147) + '...' : (n.change || '');
      tip.replaceChildren(el('div', {}, el('b', {}, n.id), ' ', n.agent ? `${n.agent} ${(agent.bias || {}).label || ''}` : 'baseline'),
        el('div', {class: 'sg-tip-s'}, `${fmt(n.score)}  ${OUTCOME_TEXT[oc]}`), ...(change ? [el('p', {}, change)] : []));
      tip.hidden = false;
      const rb = root.getBoundingClientRect(), gb = g.getBoundingClientRect();
      const w = tip.offsetWidth, h = tip.offsetHeight;
      let left = gb.left - rb.left + gb.width / 2 - w / 2;
      left = Math.max(0, Math.min(left, rb.width - w));
      let top = gb.top - rb.top - h - 8;
      if (top < 0) top = gb.bottom - rb.top + 8;
      tip.style.left = left + 'px'; tip.style.top = top + 'px';
    }
    const hideTip = () => { tip.hidden = true; };
    scroller.addEventListener('pointerover', e => { const g = e.target.closest && e.target.closest('.sg-node'); if (g && e.pointerType !== 'touch') showTip(g); });
    scroller.addEventListener('pointerout', e => { const g = e.target.closest && e.target.closest('.sg-node'); if (g && !g.contains(e.relatedTarget)) hideTip(); });
    scroller.addEventListener('focusin', e => { const g = e.target.closest && e.target.closest('.sg-node'); if (g) showTip(g); });
    scroller.addEventListener('focusout', hideTip);
    scroller.addEventListener('scroll', () => {
      hideTip();
      pinned = frontier >= scroller.scrollLeft && frontier <= scroller.scrollLeft + scroller.clientWidth;
    }, {passive: true});
    scroller.addEventListener('click', e => {
      const g = e.target.closest && e.target.closest('.sg-node');
      if (g && opts.onSelect) choose(g.dataset.node);
    });
    scroller.addEventListener('keydown', e => {
      const g = e.target.closest && e.target.closest('.sg-node');
      if (g && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); if (opts.onSelect) choose(g.dataset.node); return; }
      if (!g || !layout) return;
      // arrows walk the tree: left = parent, right = next node in time, up/down = the neighbouring lane at the same time
      const n = layout.byId[g.dataset.node];
      let to = null;
      const idx = layout.nodes.indexOf(n);
      if (e.key === 'ArrowLeft') to = layout.byId[n.parent] || layout.nodes[idx - 1];
      else if (e.key === 'ArrowRight') to = layout.nodes[idx + 1];
      else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
        const row = n.agent ? layout.rowOf[n.agent] : 0, dir = e.key === 'ArrowUp' ? -1 : 1;
        let bestD = Infinity;
        for (const m of layout.nodes) {
          const mr = m.agent ? layout.rowOf[m.agent] : 0;
          if ((mr - row) * dir <= 0) continue;
          const dd = Math.abs(mr - row) * 1000 + Math.abs((m.round || 0) - (n.round || 0));
          if (dd < bestD) { bestD = dd; to = m; }
        }
      }
      if (to) {
        e.preventDefault();
        const t = lastSvg.querySelector(`[data-node="${CSS_ESC(to.id)}"]`);
        if (t) { t.focus(); reveal(to.id); }
      }
    });

    // zoom: buttons, ctrl/cmd + wheel, two-finger pinch
    function zoomTo(z, fx) {
      const old = zoom;
      zoom = Math.max(0.35, Math.min(4, z));
      if (Math.abs(zoom - old) < 1e-3) return;
      fx = fx === undefined ? scroller.clientWidth / 2 : fx;
      const anchor = (scroller.scrollLeft + fx) / (scroller.scrollWidth || 1);
      pinned = false;
      draw();
      scroller.scrollLeft = anchor * scroller.scrollWidth - fx;
    }
    zoomIn.addEventListener('click', () => zoomTo(zoom * 1.4));
    zoomOut.addEventListener('click', () => zoomTo(zoom / 1.4));
    zoomFit.addEventListener('click', () => {
      if (!layout) return;
      const cols = Math.max(layout.maxRound, layout.budget, 4) + 1;
      const base = geometry(layout).colW / zoom;
      zoomTo(((scroller.clientWidth - 50) / cols) / base);
      scroller.scrollLeft = 0;
    });
    scroller.addEventListener('wheel', e => {
      if (!(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      zoomTo(zoom * Math.exp(-e.deltaY * 0.01), e.clientX - scroller.getBoundingClientRect().left);
    }, {passive: false});
    let pinch = null;
    const dist = t => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);
    scroller.addEventListener('touchstart', e => { if (e.touches.length === 2) pinch = {d: dist(e.touches), z: zoom}; }, {passive: true});
    scroller.addEventListener('touchmove', e => {
      if (!pinch || e.touches.length !== 2) return;
      e.preventDefault();
      const mid = (e.touches[0].clientX + e.touches[1].clientX) / 2 - scroller.getBoundingClientRect().left;
      zoomTo(pinch.z * dist(e.touches) / pinch.d, mid);
    }, {passive: false});
    scroller.addEventListener('touchend', e => { if (e.touches.length < 2) pinch = null; }, {passive: true});

    let lastW = 0;
    const ro2 = window.ResizeObserver ? new ResizeObserver(() => {
      const w = scroller.clientWidth;
      if (w && Math.abs(w - lastW) > 2) { lastW = w; draw(); }
    }) : null;
    if (ro2) ro2.observe(frame);

    draw();
    return {
      update(d) { cur = d || {}; draw(); },
      select(id) { setSelected(id); reveal(id); },
      destroy() { if (ro2) ro2.disconnect(); root.remove(); },
    };
  }

  window.SwarmGraph = {mount, install, format: fmt, outcomeOf: outcome, colorIndex: colorOf, OUTCOME_TEXT};
})();
