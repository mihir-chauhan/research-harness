// The Exploration panel of a study: the research swarm as it runs. A header with the metric and where the search
// stands, the tree of every change the agents tried (swarmgraph.js), a chart of the scores over the rounds, the chosen
// node with a box to steer the swarm from it, the agents, and the study's own media in panels chosen by its field.
// Polls GET /api/projects/{pid}/swarm (every 2 s while the study runs). Every string from the server goes in as text.
(function () {
  'use strict';
  const root = document.getElementById('explore');
  if (!root) return;
  const pid = root.dataset.pid;
  const panel = document.getElementById('panel-exploration');
  const tabBtn = document.getElementById('tab-exploration');
  const ACTIVE = ['queued', 'running'];
  const SG = window.SwarmGraph || null;
  if (SG && SG.install) SG.install();
  const fmt = SG ? SG.format : (x => (typeof x === 'number' && isFinite(x)) ? String(Number(x.toPrecision(4))) : 'n/a');
  const outcomeOf = SG ? SG.outcomeOf : (n => n.kept ? 'kept' : 'reverted');
  const colorIndex = SG ? SG.colorIndex : (() => 9);
  const narrow = window.matchMedia('(max-width: 860px)');

  let status = root.dataset.status || '';
  const field = `${root.dataset.field || ''} ${root.dataset.subfield || ''}`.trim().toLowerCase();
  let data = null, graph = null, selectedId = null, timer = null, tick = 0, lastSig = '', mediaKey = '', built = false;
  let detailFor = '', infoSig = '', autoDone = false, sending = false, chartSig = '';
  let userTab = !!location.hash && location.hash !== '#exploration';   // the address named a part: that is a choice

  // ------------------------------------------------------------------ helpers
  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') e.className = v;
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return e;
  }
  const NS = 'http://www.w3.org/2000/svg';
  function s(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) e.setAttribute(k, String(v));
    if (parent) parent.append(e);
    return e;
  }
  const num = x => (typeof x === 'number' && isFinite(x)) ? x : null;
  const idNum = id => parseInt(String(id || '').replace(/\D/g, ''), 10) || 0;
  function clock(ts) {
    if (!ts) return '';
    if (!/([zZ]|[+-]\d\d:?\d\d)$/.test(ts)) return String(ts).slice(11, 16);   // no zone given: the run's own clock, as written
    const t = new Date(String(ts).replace(' ', 'T'));
    return isNaN(t) ? String(ts).slice(11, 16) : t.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false});
  }
  const agentOf = id => ((data && data.agents) || []).find(a => a.id === id) || null;
  const nodeOf = id => ((data && data.nodes) || []).find(n => n.id === id) || null;
  const swatch = (key, id) => h('span', {class: 'xp-sw sg-c' + colorIndex(key, id), 'aria-hidden': 'true'});
  const isActive = () => ACTIVE.includes(status) || !!(data && data.can_steer);
  const ACT = {
    follow: ['Pursue this path', 'more agents start from here', 'Send more agents here'],
    adjust: ['Adjust this idea', 'an agent tries your version', 'Send the adjustment'],
    avoid: ['Stop this line', 'its agent stops; nobody builds on it', 'Stop this line'],
  };

  // ------------------------------------------------------------------ the parts, built once
  const head = h('header', {class: 'xp-head'});
  const graphBox = h('div', {class: 'xp-graph'});
  const treeSec = h('section', {class: 'xp-tree', 'aria-labelledby': 'xp-tree-h'},
    h('div', {class: 'xp-tree-head'}, h('h2', {id: 'xp-tree-h'}, 'The search'),
      h('p', {class: 'xp-quiet'}, 'Each lane is one agent with its own bias. Each point is a change it tried, joined to the node it started from. Pick a point to see it and steer from there.')),
    graphBox);
  const detail = h('div', {class: 'xp-detail', id: 'xp-detail'});
  const chartBox = h('figure', {class: 'xp-chart', 'aria-labelledby': 'xp-chart-h'});
  const chartSec = h('section', {}, h('h2', {id: 'xp-chart-h'}, 'Score over the rounds'), chartBox);
  const agentsList = h('ul', {class: 'xp-agents'});
  const agentsSec = h('section', {}, h('h2', {}, 'Agents'), agentsList);
  const dirsList = h('ul', {class: 'xp-dirs', 'aria-live': 'polite'});
  const dirsSec = h('section', {hidden: true}, h('h2', {}, 'Your directions'), dirsList);
  const side = h('div', {class: 'xp-side'}, chartSec, dirsSec, agentsSec);
  const grid = h('div', {class: 'xp-grid'}, detail, side);
  const media = h('div', {class: 'xp-media'});
  const none = h('div', {class: 'xp-none', role: 'status'});
  const scrim = h('div', {class: 'xp-scrim', hidden: true});
  const wrap = h('div', {class: 'xp sg-palette'}, none, head, treeSec, grid, media);

  function build() {
    if (built) return;
    built = true;
    root.replaceChildren(wrap, scrim);
    scrim.addEventListener('click', closeSheet);
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && detail.classList.contains('open')) closeSheet(); });
    narrow.addEventListener('change', () => { if (!narrow.matches) closeSheet(); });
  }

  // ------------------------------------------------------------------ header
  function drawHead(d) {
    const m = d.meta || {}, sm = m.summary || {};
    const running = (d.nodes || []).some(n => n.state === 'running');
    const frozen = !!(m.frozen || sm.frozen);
    let state, live = false;
    if (frozen) state = m.champion ? ['Frozen: the champion is ', h('span', {class: 'xp-sid'}, m.champion)] : 'Frozen';
    else if (running || isActive()) { state = 'Searching'; live = true; }
    else state = 'Search finished';
    const better = m.higher_is_better ? 'higher is better' : 'lower is better';
    const seeds = (m.seeds || []).join(', ');
    const line = h('div', {class: 'xp-line'}, h('span', {class: 'xp-state' + (live ? ' live' : '')}, state),
      h('span', {class: 'xp-metric'}, 'Measuring ', h('code', {}, m.metric || 'the score'), ` (${better})`,
        m.task ? [' on ', h('code', {}, m.task)] : null, seeds ? `, seeds ${seeds}` : null));
    const base = num(sm.baseline), best = num(sm.best);
    const gain = num(sm.gain) !== null ? sm.gain : (base !== null && best !== null ? (m.higher_is_better ? best - base : base - best) : null);
    const pct = gain !== null && base ? Math.abs(gain / base) * 100 : null;
    const rounds = num(sm.rounds) || 0, budget = num(m.max_rounds) || 0;
    const cell = (label, value, extra, cls) => h('div', {class: cls || null}, h('dt', {}, label), h('dd', {}, value, extra || null));
    const bar = budget ? h('span', {class: 'xp-bar', 'aria-hidden': 'true'}, h('i')) : null;
    if (bar) bar.firstChild.style.width = Math.min(100, rounds / budget * 100) + '%';
    const agents = d.agents || [];
    const parked = agents.filter(a => a.status === 'parked').length;
    const late = sm.late_bloomers || [];
    const ledger = h('dl', {class: 'xp-ledger'},
      cell('Baseline', fmt(base), null, 'xp-big'),
      cell('Best', fmt(best), sm.best_node ? h('small', {}, sm.best_node) : null, 'xp-big'),
      cell('Gain', gain === null ? 'n/a' : (gain > 0 ? '+' : '') + fmt(gain), pct !== null ? h('small', {}, `${pct >= 10 ? Math.round(pct) : fmt(pct)}%`) : null, gain > 0 ? 'xp-big xp-gain' : 'xp-big'),
      cell('Rounds', budget ? `${rounds}/${budget}` : String(rounds), bar),
      cell('Agents', String(sm.agents || agents.length), parked ? h('small', {}, `${parked} parked`) : null),
      cell('Kept', String(sm.kept || 0), sm.failed ? h('small', {}, `${sm.failed} failed`) : null),
      cell('Breakthroughs', String(sm.breakthroughs || 0)),
      cell('Late bloomers', late.length ? late.join(', ') : 'none', null, 'xp-wrap'),
      sm.steered ? cell('Steered', String(sm.steered)) : null);
    ledger.setAttribute('aria-label', 'Where the search stands');
    head.replaceChildren(line, ledger);
  }

  // ------------------------------------------------------------------ score chart
  function drawChart(d) {
    const m = d.meta || {}, sm = m.summary || {};
    const w = Math.max(240, Math.round(chartBox.clientWidth || 320));
    const sig = [w, selectedId, JSON.stringify((d.nodes || []).map(n => [n.id, n.score, n.state, n.kept, n.ok]))].join('|');
    if (sig === chartSig) return;
    chartSig = sig;
    const nodes = (d.nodes || []).filter(n => num(n.score) !== null && n.state !== 'running' && n.ok !== false);
    if (!nodes.some(n => n.round)) { chartBox.replaceChildren(h('p', {class: 'xp-quiet'}, 'Scores appear here as rounds finish.')); return; }
    const hib = !!m.higher_is_better;
    const H = 190, padL = 40, padR = 46, padT = 16, padB = 24;
    const maxR = Math.max(4, num(m.max_rounds) || 0, ...nodes.map(n => n.round || 0));
    const vals = nodes.map(n => n.score);
    const base = num(sm.baseline);
    if (base !== null) vals.push(base);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi - lo < 1e-9) { lo -= 1; hi += 1; }
    const span = hi - lo; lo -= span * 0.06; hi += span * 0.06;
    const x = r => padL + (r / maxR) * (w - padL - padR);
    const y = v => hib ? padT + (hi - v) / (hi - lo) * (H - padT - padB) : padT + (v - lo) / (hi - lo) * (H - padT - padB);   // better is up
    const svg = s('svg', {width: w, height: H, viewBox: `0 0 ${w} ${H}`, role: 'img'});
    svg.setAttribute('aria-label', `Score of every finished round. Baseline ${fmt(base)}, best ${fmt(sm.best)}${sm.best_node ? ' at ' + sm.best_node : ''}.`);
    // axes and ticks
    s('line', {class: 'ax', x1: padL, x2: w - padR, y1: H - padB, y2: H - padB}, svg);
    for (const v of niceTicks(lo, hi, 4)) {
      const t = s('text', {x: padL - 6, y: y(v) + 3, 'text-anchor': 'end'}, svg); t.textContent = fmt(v);
      s('line', {class: 'ax', x1: padL, x2: w - padR, y1: y(v), y2: y(v), opacity: 0.45}, svg);
    }
    const step = Math.max(1, [1, 2, 5, 10, 20, 50].find(k => (w - padL - padR) / (maxR / k) >= 34) || 50);
    for (let r = 0; r <= maxR; r += step) { const t = s('text', {x: x(r), y: H - padB + 14, 'text-anchor': 'middle'}, svg); t.textContent = String(r); }
    const up = s('text', {x: padL - 6, y: 9, 'text-anchor': 'end'}, svg); up.textContent = 'better ▲';
    // baseline
    if (base !== null) {
      s('line', {class: 'base', x1: padL, x2: w - padR, y1: y(base), y2: y(base)}, svg);
      const t = s('text', {x: w - padR + 4, y: y(base) + 3}, svg); t.textContent = 'base';
    }
    // the best so far, as a step line through the rounds
    const done = nodes.slice().sort((a, b) => (a.round || 0) - (b.round || 0));
    let bestV = base !== null ? base : done[0].score, pts = [[x(0), y(bestV)]];
    for (const n of done) {
      if (!n.round) continue;
      if (n.kept && (hib ? n.score > bestV : n.score < bestV)) { pts.push([x(n.round), y(bestV)]); bestV = n.score; pts.push([x(n.round), y(bestV)]); }
    }
    const lastR = Math.max(...done.map(n => n.round || 0));
    pts.push([x(lastR), y(bestV)]);
    s('path', {class: 'bestline', d: 'M' + pts.map(p => p.map(v => v.toFixed(1)).join(',')).join('L')}, svg);
    const bl = s('text', {class: 'lbl-best', x: x(lastR) + 6, y: y(bestV) + 3}, svg); bl.textContent = fmt(bestV);
    // every node
    for (const n of done) {
      const cls = ['pt', n.breakthrough ? 'bt' : n.kept ? '' : 'rev', n.id === selectedId ? 'on' : ''].filter(Boolean).join(' ');
      const c = s('circle', {class: cls, cx: x(n.round || 0), cy: y(n.score), r: n.breakthrough ? 4.2 : 3.4, 'data-node': n.id}, svg);
      const t = s('title', {}, c); t.textContent = `${n.id}: ${fmt(n.score)}`;
      c.addEventListener('click', () => select(n.id));
    }
    chartBox.replaceChildren(svg, h('figcaption', {class: 'xp-chart-key'},
      h('span', {class: 'k-best'}, 'best so far'), h('span', {class: 'k-base'}, 'baseline'), h('span', {class: 'k-kept'}, 'kept'), h('span', {class: 'k-rev'}, 'reverted')));
  }

  function niceTicks(lo, hi, n) {
    const raw = (hi - lo) / Math.max(1, n), mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const st = [1, 2, 2.5, 5, 10].map(k => k * mag).find(k => k >= raw) || raw;
    const out = [];
    for (let v = Math.ceil(lo / st) * st; v <= hi + 1e-9; v += st) out.push(Number(v.toPrecision(12)));
    return out;
  }

  // The words of a direction stay out of the swarm's own record (rh swarm keeps them private): each agent record says only that
  // it was steered. They are in this owner's list of directions, taken in the same order the steered agents were made.
  function steeredText(a) {
    if (a.steered && a.steered.text) return a.steered.text;
    const ags = ((data && data.agents) || []).filter(x => x.steered && typeof x.steered === 'object').sort((x, y) => idNum(x.id) - idNum(y.id));
    const dirs = ((data && data.steer) || []).filter(x => x.taken && x.action !== 'avoid').sort((x, y) => x.id - y.id);
    const i = ags.indexOf(a);
    return i >= 0 && dirs[i] && dirs[i].action === a.steered.action ? dirs[i].text : '';
  }

  // ------------------------------------------------------------------ agents
  function drawAgents(d) {
    const top = (d.meta || {}).champion || ((d.meta || {}).summary || {}).best_node;
    agentsList.replaceChildren(...(d.agents || []).slice().sort((a, b) => idNum(a.id) - idNum(b.id)).map(a => {
      const b = a.bias || {};
      let sub = '', you = false;
      if (a.steered && typeof a.steered === 'object') { const t = steeredText(a); sub = `Your direction (${(ACT[a.steered.action] || [a.steered.action])[0].toLowerCase()})${t ? ': ' + t : ''}`; you = true; }
      else if (a.steered) { sub = 'Steered by the owner'; you = true; }
      else if (a.follower_of) sub = `Follows ${a.follower_of}, a breakthrough`;
      if (a.status === 'parked') sub = (sub ? sub + '. ' : '') + 'Parked';
      if (a.head_node && a.head_node === top && a.wins) sub = (sub ? sub + '. ' : '') + 'Holds the best node';
      const btn = h('button', {type: 'button', 'aria-label': `Agent ${a.id}, ${b.label || b.key}: ${a.rounds || 0} rounds, ${a.wins || 0} kept, best ${fmt(a.head_score)}. Show its latest node.`},
        swatch(b.key, a.id), h('span', {class: 'xp-a-name', title: b.prompt || ''}, h('b', {}, a.id), b.label || b.key || 'agent'),
        h('span', {class: 'xp-a-nums'}, h('b', {}, String(a.rounds || 0)), (a.rounds === 1 ? ' round, ' : ' rounds, '), h('b', {}, String(a.wins || 0)), ' kept, best ', h('b', {}, fmt(a.head_score))),
        sub ? h('span', {class: 'xp-a-sub' + (you ? ' you' : '')}, sub) : null);
      btn.addEventListener('click', () => {
        const own = (d.nodes || []).filter(n => n.agent === a.id);
        const target = own.length ? own[own.length - 1].id : a.head_node;
        if (target) select(target);
      });
      return h('li', {class: a.status === 'parked' ? 'parked' : null}, btn);
    }));
  }

  // ------------------------------------------------------------------ directions
  function dirItem(st) {
    const a = ACT[st.action] || [st.action];
    const node = h('button', {type: 'button', class: 'xp-link', 'aria-label': 'Show ' + st.node_id}, st.node_id);
    node.addEventListener('click', () => select(st.node_id));
    const when = st.taken ? `Taken at ${clock(st.taken)}` : isActive() ? 'Waiting: the swarm takes it before its next round' : 'Not taken: the run ended first';
    return h('li', {class: st.taken ? 'taken' : null}, node,
      h('span', {class: 'xp-dir-what'}, h('b', {}, a[0]), st.text ? ': ' + st.text : ''), h('span', {class: 'xp-dir-when'}, when));
  }
  function drawDirs(d) {
    const all = (d.steer || []).slice().sort((a, b) => b.id - a.id);
    dirsSec.hidden = !all.length;
    dirsList.replaceChildren(...all.map(dirItem));
  }

  // ------------------------------------------------------------------ the chosen node
  function pickPrompt() {
    return h('p', {class: 'xp-detail-pick'}, 'Pick a point in the tree to see what its agent changed and how it scored, and to steer the swarm from there: send more agents down that path, adjust the idea, or stop the line.');
  }
  function info(n) {
    const a = agentOf(n.agent);
    const b = (a && a.bias) || {key: n.bias, label: n.bias};
    const m = data.meta || {};
    const parent = nodeOf(n.parent);
    const kids = (data.nodes || []).filter(k => k.parent === n.id);
    const oc = outcomeOf(n, m.champion || (m.summary || {}).best_node);
    const tagText = {running: 'Running', baseline: 'Baseline', refused: 'Refused', failed: 'Did not run', best: m.champion === n.id ? 'Champion' : 'Best so far',
      breakthrough: 'Breakthrough', kept: 'Kept', reverted: 'Reverted'}[oc] || oc;
    const facts = h('dl', {class: 'xp-facts'}), more = h('dl', {class: 'xp-facts'});
    let into = facts;
    const add = (label, ...value) => { if (value.some(v => v !== null && v !== '' && v !== undefined)) into.append(h('dt', {}, label), h('dd', {}, ...value)); };
    let delta = null;
    if (parent && num(parent.score) !== null && num(n.score) !== null) {
      const dv = n.score - parent.score, good = m.higher_is_better ? dv > 0 : dv < 0;
      delta = h('span', {class: 'xp-delta' + (good ? ' up' : '')}, `  ${dv > 0 ? '+' : ''}${fmt(dv)} vs ${parent.id}`);
    }
    add('Score', n.state === 'running' ? 'running now' : h('span', {class: 'mono'}, fmt(n.score)), delta);
    const seeds = m.seeds || [];
    if ((n.scores || []).length) add('Per seed', h('span', {class: 'xp-seeds'}, n.scores.map((v, i) => h('span', {}, h('i', {}, `seed ${seeds[i] !== undefined ? seeds[i] : i + 1} `), fmt(v)))));
    const note = n.note || ({kept: 'Kept: it beat the node it started from on the validation seeds.', reverted: 'Reverted: it did not beat the node it started from, so its agent went back.',
      breakthrough: 'A breakthrough: the best score of the whole swarm when it ran. Followers were sent to build on it.', best: 'The best node so far.',
      refused: 'Refused by the verifier.', failed: 'The change did not run.', running: 'Its agent is working on this change now.'}[oc] || '');
    add('Outcome', note);
    into = more;
    if (n.agent) add('Bias', h('span', {}, b.label || b.key), b.prompt ? h('span', {class: 'xp-prompt', title: 'The prompt this bias gives its agent'}, h('br'), '“' + b.prompt + '”') : null);
    if (a && a.steered && typeof a.steered === 'object' && steeredText(a)) add('Your direction', steeredText(a));
    if (a && a.follower_of) add('Follows', linkTo(a.follower_of), ', the breakthrough this agent was sent to');
    if (parent) add('Started from', linkTo(parent.id), parent.change ? h('span', {class: 'xp-quiet'}, ' ' + trim(parent.change, 90)) : null);
    if (kids.length) add('Led to', h('span', {class: 'xp-links'}, kids.map(k => linkTo(k.id))));
    if ((n.files || []).length) add('Files', h('ul', {class: 'xp-files'}, n.files.map(f => h('li', {}, f))));
    if (num(n.minutes) !== null || n.started) add('Time', n.started ? `${clock(n.started)}${n.finished ? ' to ' + clock(n.finished) : ''}` : '', num(n.minutes) !== null ? `  (${fmt(n.minutes)} min)` : '');
    const title = h('div', {class: 'xp-card-title'}, h('span', {class: 'xp-nid', id: 'xp-nid', tabindex: '-1'}, n.id),
      n.agent ? h('span', {class: 'xp-who sg-c' + colorIndex(b.key, n.agent)}, h('span', {class: 'xp-sw'}), h('span', {}, `${n.agent} ${b.label || b.key || ''}`)) : h('span', {class: 'xp-who'}, 'the baseline'),
      h('span', {class: 'xp-tag ' + oc}, tagText), h('span', {class: 'xp-quiet'}, `round ${n.round || 0}`));
    return {top: [title, h('p', {class: 'xp-change'}, n.change || '(no description)'), facts], more: more.childNodes.length ? [more] : []};
  }
  const trim = (t, k) => (t || '').length > k ? t.slice(0, k - 3) + '...' : (t || '');
  function linkTo(id) {
    const b = h('button', {type: 'button', class: 'xp-link', 'aria-label': 'Show ' + id}, id);
    b.addEventListener('click', () => select(id));
    return b;
  }

  function steerForm(n) {
    const name = 'xp-act-' + n.id;
    const acts = h('div', {class: 'xp-acts', role: 'radiogroup', 'aria-label': 'What the swarm should do here'},
      Object.entries(ACT).map(([k, v], i) => h('label', {}, h('input', {type: 'radio', name, value: k, checked: i === 0}), v[0], h('small', {}, v[1]))));
    const box = h('textarea', {class: 'plain', id: 'xp-text', rows: '3', maxlength: '600', 'aria-label': 'Your direction'});
    const send = h('button', {class: 'btn small', type: 'submit'}, ACT.follow[2]);
    const msg = h('p', {class: 'xp-msg', role: 'status'});
    const off = h('p', {class: 'xp-off', hidden: true});
    const fs = h('fieldset', {}, h('legend', {}, `Steer the swarm from ${n.id}`), off, acts, box,
      h('div', {class: 'actions'}, send, h('p', {class: 'hint'}, 'The swarm takes a direction before its next round.')), msg);
    const form = h('form', {class: 'xp-steer', novalidate: true}, fs);
    const mine = h('ul', {class: 'xp-dirs xp-node-dirs'});
    const act = () => (form.querySelector('input[type=radio]:checked') || {}).value || 'follow';
    const sync = () => {
      const a = act();
      send.textContent = ACT[a][2];
      box.placeholder = {follow: 'Optional: what to try on this path, for example push the step size further',
        adjust: 'Adjust this idea to ... (for example: keep the restart, but with less momentum)', avoid: 'Optional: why this line should stop'}[a];
    };
    form.addEventListener('change', sync);
    sync();
    form.addEventListener('submit', async e => {
      e.preventDefault();
      if (sending || fs.disabled) return;
      const a = act();
      let text = box.value.trim();
      if (a === 'adjust' && text.length < 3) { msg.className = 'xp-msg bad'; msg.textContent = 'Say how the idea should change: that is what a new agent will try.'; box.focus(); return; }
      if (a === 'follow' && text.length < 3) text = 'Pursue this path further.';
      sending = true; send.disabled = true; msg.className = 'xp-msg'; msg.textContent = 'Sending';
      let r, body = {};
      try {
        r = await fetch(`/api/projects/${pid}/swarm/steer`, {method: 'POST', headers: {'Content-Type': 'application/json', Accept: 'application/json'},
          body: JSON.stringify({node: n.id, action: a, text})});
        body = await r.json().catch(() => ({}));
      } catch (err) { r = {ok: false, status: 0}; }
      sending = false; send.disabled = false;
      if (r.ok) {
        box.value = '';
        msg.textContent = `Sent. ${ACT[a][0]} from ${n.id} is waiting for the swarm's next round.`;
        if (data) {
          data.steer = (data.steer || []).concat([{id: body.id, node_id: n.id, action: a, text, created: new Date().toISOString(), taken: null}]);
          drawDirs(data); drawNodeDirs();
        }
        clearTimeout(timer); timer = setTimeout(poll, 800);
      } else {
        msg.className = 'xp-msg bad';
        msg.textContent = (body && (body.detail || body.error)) || (r.status === 0 ? 'The direction could not be sent: no connection. Try again.' : `The direction could not be sent (HTTP ${r.status}).`);
        if (r.status === 409) { status = status === 'running' ? 'done' : status; enableSteer(); }
      }
    });
    function drawNodeDirs() {
      const own = ((data && data.steer) || []).filter(x => x.node_id === n.id).sort((a, b) => b.id - a.id);
      mine.replaceChildren(...own.map(dirItem));
    }
    function enableSteer() {
      const can = !!(data && data.can_steer);
      fs.disabled = !can;
      off.hidden = can;
      if (!can) off.textContent = isActive() || ACTIVE.includes(status) ? 'This account cannot direct studies, so steering is off.'
        : status === 'done' || status === 'failed' || status === 'cancelled' ? 'The study is no longer running. Directions are taken only while the swarm searches.'
        : 'Directions are taken while the study runs. Steering opens when the run starts.';
    }
    form.refresh = () => { enableSteer(); drawNodeDirs(); };
    form.refresh();
    return [form, mine];
  }

  let steerParts = null, infoBox = null, moreBox = null;
  function drawDetail(force) {
    const n = selectedId && nodeOf(selectedId);
    if (!n) {
      if (detailFor !== '') { detailFor = ''; infoSig = ''; steerParts = null; }
      if (!detail.firstChild || !detail.querySelector('.xp-detail-pick')) detail.replaceChildren(pickPrompt());
      return;
    }
    const sig = JSON.stringify(n) + '|' + JSON.stringify(agentOf(n.agent)) + '|' + (data.nodes || []).filter(k => k.parent === n.id).length + '|' + ((data.meta || {}).champion || '') + ((data.meta || {}).summary || {}).best_node;
    if (detailFor !== n.id || force) {
      detailFor = n.id; infoSig = '';
      const close = h('button', {type: 'button', class: 'xp-close', 'aria-label': 'Close', title: 'Close'},
        s('svg', {viewBox: '0 0 20 20', width: 18, height: 18, 'aria-hidden': 'true'}));
      s('path', {d: 'M5 5l10 10M15 5L5 15', stroke: 'currentColor', 'stroke-width': 1.6, fill: 'none'}, close.firstChild);
      close.addEventListener('click', () => { if (detail.classList.contains('open')) closeSheet(); else select(null); });
      infoBox = h('div', {class: 'xp-card-body'});
      moreBox = h('div', {class: 'xp-more'});
      steerParts = steerForm(n);
      detail.replaceChildren(h('article', {class: 'xp-card', 'aria-label': 'Node ' + n.id}, h('div', {class: 'xp-card-head'}, infoBox, close),
        steerParts, moreBox));
    }
    if (sig !== infoSig) {
      infoSig = sig;
      const parts = info(n);
      infoBox.replaceChildren(...parts.top);
      moreBox.replaceChildren(...(parts.more.length ? [h('h3', {}, 'More about this node'), ...parts.more] : []));
    }
    if (steerParts) steerParts[0].refresh();
  }

  function openSheet() {
    if (!narrow.matches) return;
    detail.classList.add('open');
    scrim.hidden = false;
    document.documentElement.style.overflow = 'hidden';
    const t = detail.querySelector('#xp-nid');
    if (t) t.focus({preventScroll: true});
  }
  function closeSheet() {
    if (!detail.classList.contains('open')) return;
    detail.classList.remove('open');
    scrim.hidden = true;
    document.documentElement.style.overflow = '';
    const g = selectedId && graphBox.querySelector(`[data-node="${selectedId}"]`);
    if (g) g.focus({preventScroll: true});
    select(null);                                   // on a phone the node lives in the sheet: closing it lets go of the node
  }

  function select(id) {
    selectedId = id || null;
    if (graph) graph.select(selectedId);
    drawDetail();
    if (data) drawChart(data);
    if (!selectedId) { if (detail.classList.contains('open')) closeSheet(); return; }
    if (narrow.matches) openSheet();
    else {
      const r = detail.getBoundingClientRect();
      if (r.top > window.innerHeight - 140) detail.scrollIntoView({behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start'});
    }
  }

  // ------------------------------------------------------------------ the study's media, by field
  function profile() {
    const f = field;
    if (/math|proof|theorem|logic|combinator/.test(f)) return 'math';
    if (/robot|control|reinforcement|multi-agent|physics|climate|weather|fluid|scientific-ml|mechanic|dynamics/.test(f)) return 'physical';
    if (/chem|material|biolog|protein|medic|health|genom|cell|drug|molec/.test(f)) return 'life';
    if (/social|econom|psych|politic|sociol|survey|education|behavio/.test(f)) return 'social';
    if (/ml|learning|vision|nlp|llm|language|generative|graph|time-series|optimi/.test(f)) return 'ml';
    return '';
  }
  function groups(prof) {
    return {
      scenes: {kinds: ['video', 'trajectory'], title: 'Scenes and replays',
        note: prof === 'physical' ? 'Simulations and recorded rollouts from the runs. Play one, or scrub to a step.' : 'Recorded runs, replayed step by step.'},
      structures: {kinds: ['molecule'], title: 'Structures', note: 'Structures the study produced. Drag one to turn it.'},
      argument: {kinds: ['diagram'], title: 'Argument', note: 'The reasoning of the study as a flow, from what it assumes to what it claims.'},
      figures: {kinds: ['image'], title: prof === 'ml' ? 'Curves and runs' : 'Figures',
        note: prof === 'ml' ? 'Training curves, sweeps and comparisons the runs have drawn so far.' : 'Figures the study has drawn so far.'},
      data: {kinds: ['table'], title: 'Data', note: 'Result tables as the study wrote them (the first rows).'},
    };
  }
  const ORDER = {physical: ['scenes', 'figures', 'data', 'structures', 'argument'], life: ['structures', 'scenes', 'data', 'figures', 'argument'],
    math: ['argument', 'figures', 'data', 'scenes', 'structures'], ml: ['figures', 'scenes', 'argument', 'data', 'structures'],
    social: ['data', 'figures', 'argument', 'scenes', 'structures']};

  function viewer(item) {
    const box = h('div', {class: 'xp-view'});
    let done = false;
    if (window.StemmaViewers && typeof window.StemmaViewers.mount === 'function') {
      try { window.StemmaViewers.mount(box, item); done = true; } catch (e) { box.replaceChildren(); }
    }
    if (!done) {
      if (item.kind === 'image') box.append(h('img', {src: item.url, alt: item.title || item.name, loading: 'lazy'}));
      else if (item.kind === 'video') box.append(h('video', {src: item.url, controls: true, preload: 'metadata', playsinline: true}));
      else box.append(h('a', {class: 'xp-fallback', href: item.url, target: '_blank', rel: 'noopener'}, `Open ${item.title || item.name}`));
    }
    return box;
  }
  function drawMedia(d) {
    const items = (d.media || []).filter(it => it && it.url);
    const key = items.map(it => it.url + '|' + it.kind + '|' + it.title).join('\n');
    if (key === mediaKey) return;
    mediaKey = key;
    const prof = profile(), G = groups(prof);
    let order = ORDER[prof];
    if (!order) {                                   // no field to go by: the kind there is most of goes first
      order = Object.keys(G).sort((a, b) => items.filter(i => G[b].kinds.includes(i.kind)).length - items.filter(i => G[a].kinds.includes(i.kind)).length);
    }
    const secs = [];
    for (const g of order) {
      const its = items.filter(i => G[g].kinds.includes(i.kind));
      if (!its.length) continue;
      const wide = its.length === 1 || g === 'scenes' || g === 'argument';
      secs.push(h('section', {'aria-label': G[g].title}, h('h2', {}, G[g].title), h('p', {class: 'xp-quiet'}, G[g].note),
        h('div', {class: 'xp-items' + (wide ? ' wide' : '')}, its.map(it => h('figure', {class: 'xp-item'}, viewer(it),
          h('figcaption', {}, h('b', {}, it.title || it.name), it.caption || null))))));
    }
    media.replaceChildren(...secs);
  }

  // ------------------------------------------------------------------ no swarm (yet)
  function drawNone() {
    const before = ['clarifying', 'awaiting_answers', 'briefing', 'awaiting_approval', ''].includes(status);
    const running = ACTIVE.includes(status);
    const level = (root.dataset.level || 'single');
    const swarming = level === 'balanced' || level === 'wide';
    if (!swarming) {                                 // a single pass or Focused: no swarm to wait for
      none.replaceChildren(h('h2', {}, before ? 'This study is set to run without a swarm' : 'This study ran without a swarm'),
        h('p', {}, before
          ? 'To have a swarm of agents explore it, choose Balanced or Wide under "How widely should it explore?" in the conversation before you start. The estimate changes with the level.'
          : 'There is no search tree to show. The results and the paper are in their own tabs.'));
      return;
    }
    const title = before ? 'The exploration starts when the study runs' : running ? 'Setting up the baseline' : 'This study ran without a swarm';
    const text = before
      ? ['Once you approve the brief, the study sets up its method and a baseline. Then a swarm of agents, each with its own bias (theory first, contrarian, borrow from another field, refine the best), tries changes side by side, and every attempt appears here as a point in a tree with its score.',
        'While it runs you can pick any point and steer: send more agents down that path, adjust the idea, or stop the line.']
      : running ? ['The study is building its method and measuring the baseline. The swarm starts from that baseline in a moment, and its tree fills in here as the agents work.']
      : ['There is no search tree to show. The results and the paper are in their own tabs.'];
    none.replaceChildren(...[h('h2', {}, title), ...text.map(t => h('p', {}, t)), running ? h('p', {class: 'working'}, 'Waiting for the swarm') : null].filter(Boolean));
  }

  // ------------------------------------------------------------------ apply a poll
  function apply(d) {
    build();
    data = d;
    const has = !!(d && d.meta);
    none.hidden = has; head.hidden = !has; treeSec.hidden = !has; grid.hidden = !has;
    if (!has) { drawNone(); drawMedia(d || {}); return; }
    drawHead(d);
    if (!graph && SG) graph = SG.mount(graphBox, d, {readOnly: false, onSelect: n => select(n.id)});
    else if (graph) graph.update(d);
    if (!SG) graphBox.replaceChildren(h('p', {class: 'xp-quiet'}, 'The tree could not be drawn: its script did not load. Reload the page.'));
    if (selectedId) graph && graph.select(selectedId);
    drawChart(d);
    drawAgents(d);
    drawDirs(d);
    drawDetail();
    drawMedia(d);
    if (selectedId && !nodeOf(selectedId)) select(null);
  }

  function maybeShow(d) {
    if (autoDone || userTab || !d || !d.meta || !tabBtn) return;
    if (!ACTIVE.includes(status) && !(d.nodes || []).some(n => n.state === 'running')) return;
    autoDone = true;
    const current = document.querySelector('.tabs [role="tab"][aria-selected="true"]');
    if (current && current.dataset.tab !== 'conversation') return;   // someone chose a part already
    if (panel && panel.hidden) tabBtn.click();
  }
  // a tab picked by hand (click or keys) is the person's choice: the panel never takes the page over after that
  document.querySelectorAll('.tabs [role="tab"]').forEach(t => {
    t.addEventListener('click', e => { if (e.isTrusted) userTab = true; });
    t.addEventListener('keydown', e => { if (e.isTrusted && /^Arrow|Home|End/.test(e.key)) userTab = true; });
  });

  async function refreshStatus() {
    try {
      const r = await fetch(`/api/projects/${pid}?after=4000000000000000`, {headers: {Accept: 'application/json'}});
      if (r.ok) { const st = await r.json(); if (st && st.status) status = st.status; }
    } catch (e) { /* the next poll tries again */ }
  }

  async function poll() {
    clearTimeout(timer);
    let d;
    try {
      if (tick++ % 3 === 0) await refreshStatus();
      const r = await fetch(`/api/projects/${pid}/swarm`, {headers: {Accept: 'application/json'}});
      if (r.status === 401) return;
      if (!r.ok) throw new Error('HTTP ' + r.status);
      d = await r.json();
    } catch (e) { timer = setTimeout(poll, 8000); return; }
    const sig = JSON.stringify(d) + status;
    if (sig !== lastSig) { lastSig = sig; apply(d); }
    maybeShow(d);
    const live = ACTIVE.includes(status) || d.can_steer || (d.nodes || []).some(n => n.state === 'running');
    const visible = panel && !panel.hidden && !document.hidden;
    timer = setTimeout(poll, live ? (visible ? 2000 : 4000) : 15000);
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
  if (tabBtn) tabBtn.addEventListener('click', () => { if (data) { chartSig = ''; drawChart(data); } clearTimeout(timer); timer = setTimeout(poll, 300); });
  window.addEventListener('resize', () => { if (data && data.meta) drawChart(data); });
  poll();
})();
