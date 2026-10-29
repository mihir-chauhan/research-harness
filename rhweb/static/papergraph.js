// The library as a graph (/fields/graph): every paper a point, the forks, citations and improvements between
// them as arrows that run from the earlier paper to the one that builds on it. Papers of one subfield are pulled
// together into a tinted region; the regions sit around a circle. The layout is a force simulation started from a
// seed made of the paper ids, so the same library always draws the same picture.
// Zoom changes what is written: far out only the group names, in the middle each paper's short handle, close in
// the handle with its date and status. Hover or focus a paper for its card; choose one to light up its lineage.
// A list view says the same thing in words. Everything from the server goes into the page as text.
(function () {
  const root = document.getElementById('pg');
  const seedEl = document.getElementById('pg-data');
  if (!root || !seedEl) return;
  const $ = id => document.getElementById(id);
  const bar = $('pg-bar'), frame = $('pg-frame'), stage = $('pg-stage'), legend = $('pg-legend'), list = $('pg-list');
  const tip = $('pg-tip'), card = $('pg-card'), status = $('pg-status'), q = $('pg-q'), hits = $('pg-hits');
  const SVG = 'http://www.w3.org/2000/svg';
  const reduced = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;

  function fill(el, attrs, kids) {
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const h = (tag, attrs, ...kids) => fill(document.createElement(tag), attrs, kids);
  const s = (tag, attrs, ...kids) => fill(document.createElementNS(SVG, tag), attrs, kids);
  const plural = (n, one, many) => `${n} ${n === 1 ? one : (many || one + 's')}`;
  const clamp = (x, a, b) => Math.max(a, Math.min(b, x));

  // ------------------------------------------------------------------ data
  let raw;
  try { raw = JSON.parse(seedEl.textContent || '{}'); } catch (e) { raw = {}; }
  const nodes = (Array.isArray(raw.nodes) ? raw.nodes : []).filter(n => n && n.id).map(n => ({
    id: String(n.id), handle: String(n.handle || n.id), title: String(n.title || n.id), status: String(n.status || ''),
    score: typeof n.score === 'number' && isFinite(n.score) ? n.score : null, date: String(n.date || ''),
    authors: Array.isArray(n.authors) ? n.authors.filter(Boolean).map(String) : [],
    cluster: String(n.cluster || 'other'), clusterName: niceName(String(n.cluster_name || n.cluster || 'Other')),
    out: [], inn: [],
  }));
  const byId = new Map(nodes.map(n => [n.id, n]));
  const KINDS = ['improves', 'fork', 'cites', 'replicates'];
  const seen = new Set();
  const edges = (Array.isArray(raw.edges) ? raw.edges : []).filter(e => {
    if (!e || !byId.has(e.src) || !byId.has(e.dst) || e.src === e.dst) return false;
    const key = `${e.src}|${e.dst}|${e.kind}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).map(e => ({src: byId.get(e.src), dst: byId.get(e.dst), kind: KINDS.includes(e.kind) ? e.kind : 'cites', note: String(e.note || '')}));
  for (const e of edges) { e.src.out.push(e); e.dst.inn.push(e); }        // src builds on dst

  function niceName(x) { return x.replace(/\bMl\b/g, 'ML').replace(/\bAi\b/g, 'AI').replace(/\bNlp\b/g, 'NLP'); }
  function statusClass(st) {
    if (st === 'accepted') return 'acc';
    if (st === 'rejected' || st === 'rejected_final' || st === 'withdrawn') return 'rej';
    return 'rev';
  }
  const WORDS = {accepted: 'Accepted', submitted: 'In review', published: 'In review', revise: 'Revision requested',
    revising: 'Being revised', rejected: 'Not accepted in round 1', rejected_final: 'Rejected', withdrawn: 'Withdrawn'};
  function statusWord(n) {
    const w = WORDS[n.status] || (n.status ? n.status[0].toUpperCase() + n.status.slice(1) : 'Status unknown');
    return n.score !== null && n.status !== 'submitted' && n.status !== 'published' ? `${w}, ${fmtScore(n.score)} of 10` : w;
  }
  const fmtScore = x => (Math.round(x * 10) / 10).toString();
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function fmtDate(d) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(d);
    return m ? `${+m[3]} ${MONTHS[+m[2] - 1]} ${m[1]}` : (d || 'undated');
  }
  function authorLine(n) {
    if (!n.authors.length) return 'Authors not listed';
    return n.authors.length > 2 ? `${n.authors[0]} and others` : n.authors.join(' and ');
  }
  const countKind = (arr, kind) => arr.filter(e => e.kind === kind).length;
  function counts(n) {
    const parts = [];
    const f = countKind(n.inn, 'fork'), c = countKind(n.inn, 'cites'), i = countKind(n.inn, 'improves'), r = countKind(n.inn, 'replicates');
    parts.push(plural(f, 'fork'));
    parts.push(`cited by ${c}`);
    if (i) parts.push(`improved on by ${i}`);
    if (r) parts.push(`replicated by ${r}`);
    if (n.out.length) parts.push(`builds on ${plural(new Set(n.out.map(e => e.dst.id)).size, 'paper')}`);
    return parts.join(', ');
  }
  const OUT_WORD = {fork: 'Forked from', cites: 'Cites', improves: 'Improves on', replicates: 'Replicates'};
  const IN_WORD = {fork: 'Forked by', cites: 'Cited by', improves: 'Improved on by', replicates: 'Replicated by'};

  // ------------------------------------------------------------------ nothing to draw
  if (!nodes.length) {
    $('pg-empty').hidden = false;
    return;
  }
  bar.hidden = false;
  frame.hidden = false;
  legend.hidden = false;
  if (!edges.length) $('pg-noedges').hidden = false;
  if (edges.some(e => e.kind === 'replicates')) $('pg-k-rep').hidden = false;

  // ------------------------------------------------------------------ layout (deterministic)
  function hashStr(str) {
    let x = 2166136261;
    for (let i = 0; i < str.length; i++) { x ^= str.charCodeAt(i); x = Math.imul(x, 16777619); }
    return x >>> 0;
  }
  function mulberry32(a) {
    return function () {
      a |= 0; a = (a + 0x6D2B79F5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  const rand = mulberry32(hashStr(nodes.map(n => n.id).sort().join(',')));
  const builders = n => new Set(n.inn.map(e => e.src.id)).size;
  for (const n of nodes) n.r = 6 + 3.4 * Math.sqrt(builders(n));

  // groups, ordered so that groups with lines between them sit next to each other, starting from the earliest
  const groups = new Map();
  for (const n of nodes) {
    if (!groups.has(n.cluster)) groups.set(n.cluster, {key: n.cluster, name: n.clusterName, nodes: []});
    groups.get(n.cluster).nodes.push(n);
  }
  const between = (a, b) => edges.filter(e => (e.src.cluster === a && e.dst.cluster === b) || (e.src.cluster === b && e.dst.cluster === a)).length;
  const firstDate = g => g.nodes.map(n => n.date || '9999').sort()[0];
  let pool = [...groups.values()].sort((a, b) => firstDate(a).localeCompare(firstDate(b)) || a.key.localeCompare(b.key));
  const order = [pool.shift()];
  while (pool.length) {
    const last = order[order.length - 1];
    pool.sort((a, b) => (between(last.key, b.key) - between(last.key, a.key)) || firstDate(a).localeCompare(firstDate(b)) || a.key.localeCompare(b.key));
    order.push(pool.shift());
  }
  order.forEach((g, i) => {
    g.index = i;
    g.rc = 26 + 34 * Math.sqrt(g.nodes.length);
    g.nodes.sort((a, b) => a.date.localeCompare(b.date) || a.id.localeCompare(b.id));
    g.nodes.forEach((n, j) => { n.group = g; n.rank = g.nodes.length > 1 ? j / (g.nodes.length - 1) - 0.5 : 0; });
  });
  // the groups start on a circle (the earliest on the left, then over the top) and are then packed: drawn
  // to the middle, kept apart, linked groups pulled together. The pull is shaped by the stage (wide on a
  // desktop, tall on a phone), so the picture fills the screen it is drawn for.
  const GAP = 46;
  const rect = stage.getBoundingClientRect();
  const aspect = rect.width && rect.height ? rect.width / rect.height : 1.6;
  const shape = aspect > 1.25 ? [0.02, 0.05] : aspect < 0.8 ? [0.05, 0.02] : [0.035, 0.035];
  order.forEach((g, i) => {
    const a = Math.PI + (i / order.length) * Math.PI * 2;
    const R = 60 * Math.sqrt(order.length);
    g.cx = order.length === 1 ? 0 : R * Math.cos(a);
    g.cy = order.length === 1 ? 0 : R * Math.sin(a);
  });
  const links = [];
  for (let i = 0; i < order.length; i++) for (let j = i + 1; j < order.length; j++) {
    const c = between(order[i].key, order[j].key);
    if (c) links.push([order[i], order[j], Math.min(c, 3)]);
  }
  for (let t = 0; t < 400 && order.length > 1; t++) {
    for (const g of order) { g.cx -= g.cx * shape[0]; g.cy -= g.cy * shape[1]; }
    for (const [a, b, c] of links) {
      const dx = b.cx - a.cx, dy = b.cy - a.cy, f = Math.min(0.02 * c, 0.08);
      a.cx += dx * f; a.cy += dy * f; b.cx -= dx * f; b.cy -= dy * f;
    }
    for (let i = 0; i < order.length; i++) for (let j = i + 1; j < order.length; j++) {
      const a = order[i], b = order[j];
      let dx = b.cx - a.cx, dy = b.cy - a.cy, d = Math.sqrt(dx * dx + dy * dy);
      if (d < 0.01) { dx = 1; dy = 0.5; d = Math.sqrt(1.25); }
      const min = a.rc + b.rc + GAP;
      if (d < min) {
        const push = (min - d) / 2, ux = dx / d, uy = dy / d;
        a.cx -= ux * push; a.cy -= uy * push; b.cx += ux * push; b.cy += uy * push;
      }
    }
  }
  for (const n of nodes) {
    const g = n.group, ang = rand() * Math.PI * 2, rr = Math.sqrt(rand()) * g.rc * 0.6;
    n.tx = g.cx + n.rank * g.rc * 1.3;                            // time: earlier papers to the left of their group
    n.x = n.tx + Math.cos(ang) * rr * 0.4;
    n.y = g.cy + Math.sin(ang) * rr;
    n.vx = 0; n.vy = 0;
  }
  const pairs = new Map();
  for (const e of edges) {
    const key = e.src.id < e.dst.id ? `${e.src.id}|${e.dst.id}` : `${e.dst.id}|${e.src.id}`;
    if (!pairs.has(key)) pairs.set(key, [e.src, e.dst]);
  }
  const springs = [...pairs.values()];
  for (const n of nodes) n.cross = 1;
  for (const [a, b] of springs) if (a.group !== b.group) { a.cross++; b.cross++; }
  (function simulate() {
    const N = nodes.length, ticks = N > 400 ? 160 : 360;
    for (let t = 0; t < ticks; t++) {
      const alpha = 1 - t / ticks;
      for (let i = 0; i < N; i++) {
        const a = nodes[i];
        for (let j = i + 1; j < N; j++) {
          const b = nodes[j];
          let dx = a.x - b.x, dy = a.y - b.y, d2 = dx * dx + dy * dy;
          if (d2 < 0.01) { dx = 0.1 * (i - j); dy = 0.1; d2 = dx * dx + dy * dy; }
          const d = Math.sqrt(d2), same = a.group === b.group;
          let f = (same ? 1400 : 2600) / d2;
          const min = a.r + b.r + 18;
          if (d < min) f += (min - d) * 0.5;
          const fx = dx / d * f, fy = dy / d * f;
          a.vx += fx; a.vy += fy; b.vx -= fx; b.vy -= fy;
        }
      }
      for (const [a, b] of springs) {
        const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 0.01;
        // lines across groups pull gently, and less the more of them a paper has, so the groups keep their shape
        const rest = a.group === b.group ? 62 : 150, k = a.group === b.group ? 0.05 : 0.012 / Math.sqrt(Math.max(a.cross, b.cross));
        const f = (d - rest) * k, fx = dx / d * f, fy = dy / d * f;
        a.vx += fx; a.vy += fy; b.vx -= fx; b.vy -= fy;
      }
      for (const n of nodes) {
        n.vx += (n.group.cx - n.x) * 0.05 + (n.tx - n.x) * 0.04;
        n.vy += (n.group.cy - n.y) * 0.06;
        const v = Math.sqrt(n.vx * n.vx + n.vy * n.vy), cap = 30 * alpha + 2;
        if (v > cap) { n.vx *= cap / v; n.vy *= cap / v; }
        n.x += n.vx * (0.3 + 0.7 * alpha);
        n.y += n.vy * (0.3 + 0.7 * alpha);
        n.vx *= 0.55; n.vy *= 0.55;
      }
    }
  })();

  // group regions: the convex hull of each group, drawn with a thick round stroke so it is padded and soft
  function hull(points) {
    const p = points.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    if (p.length < 3) return p;
    const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const lower = [], upper = [];
    for (const q of p) { while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], q) <= 0) lower.pop(); lower.push(q); }
    for (const q of p.slice().reverse()) { while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], q) <= 0) upper.pop(); upper.push(q); }
    return lower.slice(0, -1).concat(upper.slice(0, -1));
  }
  for (const g of order) {
    const pts = hull(g.nodes.map(n => [n.x, n.y]));
    g.pad = Math.max(...g.nodes.map(n => n.r)) + 20;
    g.path = pts.length === 1 ? `M${pts[0][0]} ${pts[0][1]}h0.01` : 'M' + pts.map(p => `${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join('L') + 'Z';
    const xs = g.nodes.map(n => n.x), ys = g.nodes.map(n => n.y);
    g.lx = (Math.min(...xs) + Math.max(...xs)) / 2;
    g.ly = Math.min(...ys) - g.pad - 6;
    g.box = [Math.min(...xs) - g.pad, Math.min(...ys) - g.pad - 30, Math.max(...xs) + g.pad, Math.max(...ys) + g.pad];
  }

  // ------------------------------------------------------------------ drawing
  const svg = s('svg', {class: 'pg-svg', 'aria-hidden': 'false', role: 'presentation'});
  const world = s('g', {class: 'pg-world'});
  const gHull = s('g', {class: 'pg-hulls', 'aria-hidden': 'true'});
  const gEdge = s('g', {class: 'pg-edges', 'aria-hidden': 'true'});
  const gNode = s('g', {class: 'pg-nodes', role: 'group', 'aria-label': 'Papers', tabindex: -1});
  const gLab = s('g', {class: 'pg-clabels', 'aria-hidden': 'true'});
  world.append(gHull);
  svg.append(world, gEdge, gNode, gLab);
  stage.append(svg);

  for (const g of order) {
    gHull.append(s('path', {class: `pg-hull pg-c${g.index % 8}`, d: g.path, 'stroke-width': 2 * g.pad}));
    g.el = s('text', {class: 'pg-cl', 'text-anchor': 'middle'}, g.name);
    gLab.append(g.el);
  }
  // parallel lines between the same two papers bow out one after another; a pair that cite each other bow apart
  const bundle = new Map();
  for (const e of edges.slice().sort((a, b) => KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind))) {
    const key = `${e.dst.id}>${e.src.id}`;
    e.lane = bundle.get(key) || 0;
    bundle.set(key, e.lane + 1);
    e.el = s('g', {class: `pg-e pg-e-${e.kind}`});
    e.line = s('path', {class: 'pg-line'});
    e.head = s('path', {class: 'pg-head'});
    e.el.append(e.line, e.head);
  }
  // improvements on top, then forks, then citations
  for (const kind of ['replicates', 'cites', 'fork', 'improves']) for (const e of edges) if (e.kind === kind) gEdge.append(e.el);

  const tabOrder = order.flatMap(g => g.nodes);
  for (const n of tabOrder) {
    n.el = s('g', {class: `pg-n pg-${statusClass(n.status)}`, tabindex: 0, role: 'button', 'data-id': n.id,
      'aria-label': `${n.title}. ${statusWord(n)}, ${fmtDate(n.date)}. ${counts(n)}.`});
    n.ring = s('circle', {class: 'pg-ring'});
    n.dot = s('circle', {class: 'pg-dot'});
    n.lab = s('text', {class: 'pg-h', 'text-anchor': 'middle'}, n.handle);
    n.sub = s('text', {class: 'pg-sub', 'text-anchor': 'middle'}, `${fmtDate(n.date)}, ${(WORDS[n.status] || n.status || '').toLowerCase()}`);
    n.el.append(n.ring, n.dot, n.lab, n.sub);
    gNode.append(n.el);
  }

  // label widths, for keeping handles from landing on each other
  const meter = document.createElement('canvas').getContext('2d');
  function measure() {
    const cs = getComputedStyle(stage);
    meter.font = `700 11.5px ${cs.fontFamily}`;
    for (const n of nodes) n.w = meter.measureText(n.handle).width + 6;
    meter.font = `400 10.5px ${cs.fontFamily}`;
    for (const n of nodes) n.w2 = meter.measureText(n.sub.textContent).width + 6;
    meter.font = `italic 400 16px "Instrument Serif", Georgia, serif`;
    for (const g of order) g.w = meter.measureText(g.name).width + 8;
  }
  measure();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { measure(); schedule(); });

  let W = 0, H = 0, k = 1, tx = 0, ty = 0, selected = null, hovered = null, focused = null, lineage = null, frameReq = 0;
  const sx = n => n.x * k + tx, sy = n => n.y * k + ty;
  const nodeR = n => n.r * clamp(Math.sqrt(k), 0.6, 1.8);
  const groupX = (g, w) => { const x = g.lx * k + tx; return W > w + 8 && x > -w / 2 && x < W + w / 2 ? clamp(x, w / 2 + 4, W - w / 2 - 4) : x; };
  const mode = () => (k < 0.62 ? 'far' : k >= 1.55 ? 'near' : 'mid');

  function schedule() { if (!frameReq) frameReq = requestAnimationFrame(() => { frameReq = 0; draw(); }); }

  function draw() {
    const m = mode();
    root.dataset.zoom = m;
    world.setAttribute('transform', `translate(${tx.toFixed(2)} ${ty.toFixed(2)}) scale(${k.toFixed(4)})`);
    for (const n of nodes) {
      const x = sx(n), y = sy(n), r = nodeR(n);
      n.sx = x; n.sy = y; n.sr = r;
      n.dot.setAttribute('cx', x.toFixed(1)); n.dot.setAttribute('cy', y.toFixed(1)); n.dot.setAttribute('r', r.toFixed(2));
      n.ring.setAttribute('cx', x.toFixed(1)); n.ring.setAttribute('cy', y.toFixed(1)); n.ring.setAttribute('r', (r + 4).toFixed(2));
    }
    for (const e of edges) drawEdge(e);
    placeLabels(m);
    for (const g of order) {
      g.el.setAttribute('x', g.sx.toFixed(1));
      g.el.setAttribute('y', (g.ly * k + ty).toFixed(1));
    }
    const t = hovered || focused;
    if (t && t !== selected) showTip(t); else hideTip();
  }

  function drawEdge(e) {
    const a = e.dst, b = e.src;                                   // from the earlier paper to the one that builds on it
    const ax = a.sx, ay = a.sy, bx = b.sx, by = b.sy;
    const dx = bx - ax, dy = by - ay, len = Math.sqrt(dx * dx + dy * dy) || 1;
    const bend = len * 0.1 + e.lane * 13;
    const cx = (ax + bx) / 2 - dy / len * bend, cy = (ay + by) / 2 + dx / len * bend;
    const ux = cx - ax, uy = cy - ay, ul = Math.sqrt(ux * ux + uy * uy) || 1;
    const vx = bx - cx, vy = by - cy, vl = Math.sqrt(vx * vx + vy * vy) || 1;
    const hl = e.kind === 'improves' ? 11 : e.kind === 'fork' ? 8 : 6.5, hw = e.kind === 'improves' ? 5.5 : 3.6;
    const x0 = ax + ux / ul * (a.sr + 2), y0 = ay + uy / ul * (a.sr + 2);
    const tipx = bx - vx / vl * (b.sr + 2.5), tipy = by - vy / vl * (b.sr + 2.5);
    const ex = tipx - vx / vl * hl * 0.85, ey = tipy - vy / vl * hl * 0.85;
    e.line.setAttribute('d', `M${x0.toFixed(1)} ${y0.toFixed(1)}Q${cx.toFixed(1)} ${cy.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`);
    const px = -vy / vl, py = vx / vl, bx0 = tipx - vx / vl * hl, by0 = tipy - vy / vl * hl;
    e.head.setAttribute('d', `M${tipx.toFixed(1)} ${tipy.toFixed(1)}L${(bx0 + px * hw).toFixed(1)} ${(by0 + py * hw).toFixed(1)}L${(bx0 - px * hw).toFixed(1)} ${(by0 - py * hw).toFixed(1)}Z`);
  }

  // which handles fit: the chosen paper and its lineage first, then the papers most built on
  function placeLabels(m) {
    const boxes = [];
    const hit = b => boxes.some(o => b[0] < o[2] && b[2] > o[0] && b[1] < o[3] && b[3] > o[1]);
    const prio = n => (n === selected ? 4 : 0) + (n === hovered || n === focused ? 3 : 0) + (lineage && lineage.has(n.id) ? 2 : 0) + builders(n) * 0.1;
    const list2 = nodes.slice().sort((a, b) => prio(b) - prio(a) || a.id.localeCompare(b.id));
    for (const n of nodes) boxes.push([n.sx - n.sr, n.sy - n.sr, n.sx + n.sr, n.sy + n.sr]);
    const fs = m === 'far' ? (W < 500 ? 17 : 19) : m === 'near' ? 18 : 16;
    // group names first, the chosen paper's group and the bigger groups winning when two would overlap
    const gboxes = [];
    const gp = g => (selected && selected.group === g ? 1000 : 0) + (lineage && g.nodes.some(n => lineage.has(n.id)) ? 100 : 0) + g.nodes.length;
    for (const g of order.slice().sort((a, b) => gp(b) - gp(a) || a.index - b.index)) {
      const w = g.w * fs / 16, x = groupX(g, w), y = g.ly * k + ty;
      const box = [x - w / 2, y - fs * 0.85, x + w / 2, y + fs * 0.25];
      g.sx = x;
      g.shown = !gboxes.some(o => box[0] < o[2] && box[2] > o[0] && box[1] < o[3] && box[3] > o[1]);
      g.el.setAttribute('class', g.shown ? 'pg-cl' : 'pg-cl pg-off');
      if (g.shown) gboxes.push(box);
    }
    boxes.push(...gboxes);
    for (const n of list2) {
      const always = n === selected || n === hovered || n === focused;
      const want = m !== 'far' || always || (lineage && lineage.has(n.id) && k >= 0.45);
      const near = m === 'near' || (always && m !== 'far');
      let ok = false, y = 0, lx = n.sx;
      if (want) {
        const w = Math.max(n.w, near ? n.w2 : 0), hgt = near ? 27 : 14;
        for (const below of [true, false]) {
          const top = below ? n.sy + n.sr + 3 : n.sy - n.sr - 3 - hgt;
          const cx = W > w + 8 && n.sx > -w / 2 && n.sx < W + w / 2 ? clamp(n.sx, w / 2 + 4, W - w / 2 - 4) : n.sx;
          const box = [cx - w / 2, top, cx + w / 2, top + hgt];
          if (always || !hit(box)) { boxes.push(box); ok = true; y = top; lx = cx; break; }
        }
      }
      if (ok) {
        n.lab.setAttribute('x', lx.toFixed(1)); n.lab.setAttribute('y', (y + 11).toFixed(1));
        n.lab.setAttribute('class', 'pg-h');
        n.sub.setAttribute('x', lx.toFixed(1)); n.sub.setAttribute('y', (y + 24).toFixed(1));
        n.sub.setAttribute('class', near ? 'pg-sub' : 'pg-sub pg-off');
      } else {
        n.lab.setAttribute('class', 'pg-h pg-off');
        n.sub.setAttribute('class', 'pg-sub pg-off');
      }
    }
  }

  // ------------------------------------------------------------------ view: fit, zoom, pan
  function bounds() {
    const b = [Infinity, Infinity, -Infinity, -Infinity];
    for (const g of order) { b[0] = Math.min(b[0], g.box[0]); b[1] = Math.min(b[1], g.box[1]); b[2] = Math.max(b[2], g.box[2]); b[3] = Math.max(b[3], g.box[3]); }
    return b;
  }
  function fitView() {
    const b = bounds(), pad = 18;
    const kk = clamp(Math.min((W - 2 * pad) / (b[2] - b[0]), (H - 2 * pad - 40) / (b[3] - b[1])), 0.2, 1.4);
    return {k: kk, tx: W / 2 - (b[0] + b[2]) / 2 * kk, ty: (H - 40) / 2 - (b[1] + b[3]) / 2 * kk + 6};
  }
  let anim = 0, aim = null;                                     // aim: where a running animation is heading
  function goTo(v, instant) {
    cancelAnimationFrame(anim);
    aim = null;
    if (instant || reduced) { k = v.k; tx = v.tx; ty = v.ty; schedule(); return; }
    aim = v;
    const from = {k, tx, ty}, t0 = performance.now(), dur = 380;
    const step = now => {
      const t = clamp((now - t0) / dur, 0, 1), e = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
      // zoom in log space and keep the motion of the centre straight
      k = Math.exp(Math.log(from.k) + (Math.log(v.k) - Math.log(from.k)) * e);
      tx = from.tx + (v.tx - from.tx) * e; ty = from.ty + (v.ty - from.ty) * e;
      draw();
      if (t < 1) anim = requestAnimationFrame(step); else aim = null;
    };
    anim = requestAnimationFrame(step);
  }
  function zoomAt(factor, px, py, smooth) {
    const from = aim || {k, tx, ty};                            // pressing + twice zooms twice, even mid-animation
    const nk = clamp(from.k * factor, 0.2, 4);
    const v = {k: nk, tx: px - (px - from.tx) * nk / from.k, ty: py - (py - from.ty) * nk / from.k};
    goTo(v, !smooth);
  }
  // the free part of the stage, beside the card on a wide screen or above it on a phone
  function freeArea() {
    if (card.hidden) return {x: 0, y: 0, w: W, h: H};
    if (W < 640) return {x: 0, y: 0, w: W, h: Math.max(160, H - card.offsetHeight)};
    return {x: 0, y: 0, w: Math.max(200, W - card.offsetWidth - 24), h: H};
  }
  function centreOn(n, minK) {
    const a = freeArea(), nk = Math.max(k, minK || 0);
    goTo({k: nk, tx: a.x + a.w / 2 - n.x * nk, ty: a.y + a.h / 2 - n.y * nk});
  }
  // show the chosen paper with everything upstream and downstream of it, in the part of the stage the card leaves free
  function fitSet(ids, maxK) {
    const a = freeArea(), pad = 70, b = [Infinity, Infinity, -Infinity, -Infinity];
    for (const id of ids) { const n = byId.get(id); b[0] = Math.min(b[0], n.x); b[1] = Math.min(b[1], n.y); b[2] = Math.max(b[2], n.x); b[3] = Math.max(b[3], n.y); }
    const fit = Math.min((a.w - 2 * pad) / Math.max(1, b[2] - b[0]), (a.h - 2 * pad) / Math.max(1, b[3] - b[1]));
    const nk = clamp(fit, 0.62, maxK);
    // a lineage too wide to show with its names: keep the names and centre on the chosen paper; the rest is a drag away
    const cx = fit < 0.62 && selected ? selected.x : (b[0] + b[2]) / 2, cy = fit < 0.62 && selected ? selected.y : (b[1] + b[3]) / 2;
    goTo({k: nk, tx: a.x + a.w / 2 - cx * nk, ty: a.y + a.h / 2 - cy * nk});
  }
  function keepVisible(n) {
    const a = freeArea(), m = 40;
    if (n.sx < a.x + m || n.sx > a.x + a.w - m || n.sy < a.y + m || n.sy > a.y + a.h - m) centreOn(n);
  }

  function resize() {
    const r = stage.getBoundingClientRect();
    const first = !W;
    const ow = W, oh = H;
    W = Math.max(1, r.width); H = Math.max(1, r.height);
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    svg.setAttribute('width', W); svg.setAttribute('height', H);
    if (first) { const v = fitView(); k = v.k; tx = v.tx; ty = v.ty; }
    else { tx += (W - ow) / 2; ty += (H - oh) / 2; }
    schedule();
  }

  // ------------------------------------------------------------------ hover card
  function showTip(n) {
    if (!n || frame.hidden) return;
    tip.textContent = '';
    tip.append(
      h('p', {class: 'pg-tip-t'}, n.title),
      h('p', {class: 'pg-tip-a'}, authorLine(n)),
      h('p', {class: 'pg-tip-m'}, h('span', {class: `pg-st pg-st-${statusClass(n.status)}`}, statusWord(n)), `, ${fmtDate(n.date)}`),
      h('p', {class: 'pg-tip-c'}, counts(n)));
    tip.hidden = false;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let x = n.sx + n.sr + 12, y = n.sy - th / 2;
    if (x + tw > W - 8) x = n.sx - n.sr - 12 - tw;
    if (x < 8) { x = clamp(n.sx - tw / 2, 8, Math.max(8, W - tw - 8)); y = n.sy + n.sr + 30; if (y + th > H - 8) y = n.sy - n.sr - 12 - th; }
    tip.style.left = `${Math.round(x)}px`;
    tip.style.top = `${Math.round(clamp(y, 8, Math.max(8, H - th - 8)))}px`;
  }
  function hideTip() { tip.hidden = true; }

  // ------------------------------------------------------------------ choosing a paper: its lineage and its card
  function walk(start, next) {
    const out = new Set(), stack = [start];
    while (stack.length) for (const m of next(stack.pop())) if (!out.has(m.id) && m !== start) { out.add(m.id); stack.push(m); }
    return out;
  }
  function select(n, opts) {
    opts = opts || {};
    selected = n;
    for (const x of nodes) x.el.classList.remove('pg-sel', 'pg-lin');
    for (const e of edges) e.el.classList.remove('pg-lin');
    if (!n) {
      lineage = null;
      root.classList.remove('pg-has-sel');
      card.hidden = true;
      root.classList.remove('pg-has-card');
      status.textContent = 'No paper chosen.';
      schedule();
      return;
    }
    const anc = walk(n, x => x.out.map(e => e.dst)), desc = walk(n, x => x.inn.map(e => e.src));
    lineage = new Set([n.id, ...anc, ...desc]);
    root.classList.add('pg-has-sel');
    for (const x of nodes) if (lineage.has(x.id)) x.el.classList.add('pg-lin');
    n.el.classList.add('pg-sel');
    const up = new Set([n.id, ...anc]), down = new Set([n.id, ...desc]);
    for (const e of edges) {
      if ((up.has(e.src.id) && up.has(e.dst.id)) || (down.has(e.src.id) && down.has(e.dst.id))) e.el.classList.add('pg-lin');
    }
    fillCard(n, anc.size, desc.size);
    status.textContent = `Chosen: ${n.title}. It builds on ${plural(anc.size, 'earlier paper')}, and ${plural(desc.size, 'later paper')} build on it.`;
    hideTip();
    if (!opts.noMove) requestAnimationFrame(() => fitSet(lineage, Math.max(k, opts.minK || 1.2, 1.2)));
    schedule();
  }

  function relRow(e, other, word) {
    return h('li', {},
      h('span', {class: `pg-rel pg-rel-${e.kind}`}, word),
      h('button', {type: 'button', class: 'pg-jump', 'data-id': other.id, title: other.title}, h('b', {}, other.handle), ' ', h('span', {}, other.title)),
      e.kind === 'improves' && e.note ? h('span', {class: 'pg-relnote'}, e.note) : null);
  }
  function fillCard(n, nAnc, nDesc) {
    card.textContent = '';
    const close = h('button', {type: 'button', class: 'pg-close', 'aria-label': 'Close this card', title: 'Close (Esc)'});
    close.append(s('svg', {viewBox: '0 0 20 20', width: 16, height: 16, 'aria-hidden': 'true'}, s('path', {d: 'M5 5l10 10M15 5 5 15'})));
    close.addEventListener('click', () => { select(null); stage.focus(); });
    const outs = n.out.slice().sort((a, b) => KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind));
    const ins = n.inn.slice().sort((a, b) => KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind));
    fill(card, {}, [
      h('div', {class: 'pg-card-top'}, h('p', {class: 'pg-card-h'}, n.handle, h('span', {class: 'pg-card-g'}, n.group.name)), close),
      h('h2', {class: 'pg-card-t'}, n.title),
      h('p', {class: 'pg-card-a'}, n.authors.join(', ') || 'Authors not listed'),
      h('p', {class: 'pg-card-m'}, h('span', {class: `pg-st pg-st-${statusClass(n.status)}`}, statusWord(n)), `, ${fmtDate(n.date)}`),
      h('ul', {class: 'pg-card-n'},
        h('li', {}, h('b', {}, countKind(n.inn, 'fork')), countKind(n.inn, 'fork') === 1 ? ' fork' : ' forks'),
        h('li', {}, h('b', {}, countKind(n.inn, 'cites')), ' cited by'),
        h('li', {}, h('b', {}, nAnc), ' upstream'),
        h('li', {}, h('b', {}, nDesc), ' downstream')),
      outs.length ? h('h3', {}, 'Builds on') : null,
      outs.length ? h('ul', {class: 'pg-rels'}, outs.map(e => relRow(e, e.dst, OUT_WORD[e.kind]))) : null,
      ins.length ? h('h3', {}, 'Built on by') : null,
      ins.length ? h('ul', {class: 'pg-rels'}, ins.map(e => relRow(e, e.src, IN_WORD[e.kind]))) : null,
      !outs.length && !ins.length ? h('p', {class: 'note pg-card-none'}, 'No other paper on Stemma is linked to this one yet.') : null,
      h('p', {class: 'pg-card-go'}, h('a', {class: 'btn small', href: `/papers/${encodeURIComponent(n.id)}`}, 'Open the paper'))]);
    card.hidden = false;
    root.classList.add('pg-has-card');
    card.scrollTop = 0;
  }
  card.addEventListener('click', ev => {
    const b = ev.target.closest('.pg-jump');
    if (!b) return;
    const n = byId.get(b.dataset.id);
    if (n) { select(n, {centre: true}); n.el.focus({preventScroll: true}); }
  });

  // ------------------------------------------------------------------ pointer: pan, pinch, wheel, tap
  const pts = new Map();
  let drag = null, pinch = null, moved = false;
  const local = ev => { const r = stage.getBoundingClientRect(); return [ev.clientX - r.left, ev.clientY - r.top]; };
  stage.addEventListener('pointerdown', ev => {
    if (ev.button !== 0 && ev.pointerType === 'mouse') return;
    cancelAnimationFrame(anim);
    aim = null;
    pts.set(ev.pointerId, local(ev));
    if (pts.size === 1) { drag = {p: local(ev), tx, ty}; moved = false; }
    if (pts.size === 2) {
      const [a, b] = [...pts.values()];
      pinch = {d: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1, k, tx, ty, m: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]};
      drag = null; moved = true;
    }
  });
  stage.addEventListener('pointermove', ev => {
    if (!pts.has(ev.pointerId)) {
      if (ev.pointerType === 'mouse') {
        const g = ev.target.closest && ev.target.closest('.pg-n');
        const n = g ? byId.get(g.dataset.id) : null;
        if (n !== hovered) { hovered = n; if (n) showTip(n); else if (!focused) hideTip(); schedule(); }
      }
      return;
    }
    pts.set(ev.pointerId, local(ev));
    if (pinch && pts.size >= 2) {
      const [a, b] = [...pts.values()];
      const d = Math.hypot(a[0] - b[0], a[1] - b[1]) || 1, m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      const nk = clamp(pinch.k * d / pinch.d, 0.2, 4);
      k = nk;
      tx = m[0] - (pinch.m[0] - pinch.tx) * nk / pinch.k;
      ty = m[1] - (pinch.m[1] - pinch.ty) * nk / pinch.k;
      schedule();
    } else if (drag) {
      const p = local(ev), dx = p[0] - drag.p[0], dy = p[1] - drag.p[1];
      if (!moved && Math.hypot(dx, dy) > 4) { moved = true; stage.setPointerCapture(ev.pointerId); root.classList.add('pg-dragging'); hideTip(); }
      if (moved) { tx = drag.tx + dx; ty = drag.ty + dy; schedule(); }
    }
  });
  function lift(ev) {
    if (!pts.has(ev.pointerId)) return;
    pts.delete(ev.pointerId);
    root.classList.remove('pg-dragging');
    if (pts.size < 2) pinch = null;
    if (pts.size === 1) { const p = [...pts.values()][0]; drag = {p, tx, ty}; return; }
    if (ev.type === 'pointerup' && !moved && drag) {
      const g = ev.target.closest && ev.target.closest('.pg-n');
      const n = g ? byId.get(g.dataset.id) : null;
      if (n) { select(n === selected ? null : n); if (n) n.el.focus({preventScroll: true}); }
      else if (!ev.target.closest('.pg-card')) select(null);
    }
    drag = null;
  }
  stage.addEventListener('pointerup', lift);
  stage.addEventListener('pointercancel', lift);
  stage.addEventListener('pointerleave', ev => { if (ev.pointerType === 'mouse' && hovered) { hovered = null; if (!focused) hideTip(); schedule(); } });
  stage.addEventListener('wheel', ev => {
    ev.preventDefault();
    const [px, py] = local(ev);
    const unit = ev.deltaMode === 1 ? 16 : 1;
    zoomAt(Math.exp(-ev.deltaY * unit * (ev.ctrlKey ? 0.01 : 0.0018)), px, py, false);
  }, {passive: false});

  // ------------------------------------------------------------------ keyboard and buttons
  frame.querySelector('.pg-zoom').addEventListener('click', ev => {
    const b = ev.target.closest('[data-zoom]');
    if (!b) return;
    if (b.dataset.zoom === 'fit') goTo(fitView());
    else zoomAt(b.dataset.zoom === 'in' ? 1.4 : 1 / 1.4, W / 2, H / 2, true);
  });
  stage.addEventListener('keydown', ev => {
    if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
    const g = ev.target.closest && ev.target.closest('.pg-n');
    const n = g ? byId.get(g.dataset.id) : null;
    const pan = 70;
    switch (ev.key) {
      case '+': case '=': zoomAt(1.4, W / 2, H / 2, true); break;
      case '-': case '_': zoomAt(1 / 1.4, W / 2, H / 2, true); break;
      case '0': goTo(fitView()); break;
      case 'ArrowLeft': goTo({k, tx: tx + pan, ty}, true); break;
      case 'ArrowRight': goTo({k, tx: tx - pan, ty}, true); break;
      case 'ArrowUp': goTo({k, tx, ty: ty + pan}, true); break;
      case 'ArrowDown': goTo({k, tx, ty: ty - pan}, true); break;
      case 'Escape': if (selected) { select(null); if (n) n.el.focus(); } else return; break;
      case 'Enter': case ' ':
        if (!n) return;
        select(n === selected ? null : n);
        break;
      default: return;
    }
    ev.preventDefault();
  });
  gNode.addEventListener('focusin', ev => {
    const g = ev.target.closest('.pg-n');
    focused = g ? byId.get(g.dataset.id) : null;
    if (focused) { keepVisible(focused); if (focused !== selected) showTip(focused); }
    schedule();
  });
  gNode.addEventListener('focusout', () => { focused = null; if (!hovered) hideTip(); schedule(); });

  // ------------------------------------------------------------------ search
  let found = [], active = -1;
  const words = str => str.toLowerCase().normalize('NFKD').replace(/[̀-ͯ]/g, '').split(/[^a-z0-9]+/).filter(Boolean);
  for (const n of nodes) n.words = words(`${n.title} ${n.handle} ${n.authors.join(' ')} ${n.id}`);
  function search(text) {
    const want = words(text);
    if (!want.length) return [];
    const score = n => {
      let sc = 0;
      for (const w of want) {
        const exact = n.words.includes(w), pre = n.words.some(x => x.startsWith(w));
        if (!pre) return -1;
        sc += exact ? 2 : 1;
      }
      return sc;
    };
    return nodes.map(n => [n, score(n)]).filter(x => x[1] >= 0).sort((a, b) => b[1] - a[1] || b[0].date.localeCompare(a[0].date)).map(x => x[0]).slice(0, 8);
  }
  function showHits() {
    hits.textContent = '';
    const text = q.value.trim();
    if (!text) { hits.hidden = true; q.setAttribute('aria-expanded', 'false'); q.removeAttribute('aria-activedescendant'); return; }
    found = search(text);
    if (!found.length) hits.append(h('li', {class: 'pg-nohit', role: 'option', 'aria-disabled': 'true'}, 'No paper title has those words.'));
    found.forEach((n, i) => hits.append(h('li', {role: 'option', id: `pg-hit-${i}`, 'data-id': n.id, 'aria-selected': i === active ? 'true' : 'false'},
      h('b', {}, n.handle), h('span', {}, n.title))));
    hits.hidden = false;
    q.setAttribute('aria-expanded', 'true');
    if (active >= 0 && found[active]) q.setAttribute('aria-activedescendant', `pg-hit-${active}`); else q.removeAttribute('aria-activedescendant');
  }
  function pick(n) {
    if (!n) return;
    hits.hidden = true; q.setAttribute('aria-expanded', 'false');
    q.value = n.title;
    if (view === 'list') {
      const li = document.getElementById(`pg-li-${n.id}`);
      if (li) { li.scrollIntoView({block: 'center', behavior: reduced ? 'auto' : 'smooth'}); li.classList.add('pg-flash'); setTimeout(() => li.classList.remove('pg-flash'), 1600); li.querySelector('a').focus({preventScroll: true}); }
      return;
    }
    select(n, {centre: true, minK: 1.6});
    n.el.focus({preventScroll: true});
  }
  q.addEventListener('input', () => { active = -1; showHits(); });
  q.addEventListener('focus', () => { if (q.value.trim()) showHits(); });
  q.addEventListener('keydown', ev => {
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      if (!found.length) return;
      active = (active + (ev.key === 'ArrowDown' ? 1 : -1) + found.length) % found.length;
      showHits();
      ev.preventDefault();
    } else if (ev.key === 'Enter') {
      ev.preventDefault();
      if (!found.length) found = search(q.value);
      pick(found[Math.max(0, active)]);
    } else if (ev.key === 'Escape') {
      if (!hits.hidden) { hits.hidden = true; q.setAttribute('aria-expanded', 'false'); ev.preventDefault(); }
    }
  });
  q.addEventListener('blur', () => setTimeout(() => { hits.hidden = true; q.setAttribute('aria-expanded', 'false'); }, 150));
  hits.addEventListener('mousedown', ev => ev.preventDefault());
  hits.addEventListener('click', ev => {
    const li = ev.target.closest('li[data-id]');
    if (li) pick(byId.get(li.dataset.id));
  });

  // ------------------------------------------------------------------ list view: the same graph in words
  function buildList() {
    list.textContent = '';
    for (const g of order) {
      const sec = h('section', {class: 'pg-lgroup', 'aria-labelledby': `pg-lg-${g.index}`},
        h('h2', {id: `pg-lg-${g.index}`}, g.name, h('span', {class: 'n'}, plural(g.nodes.length, 'paper'))));
      const ul = h('ul', {class: 'pg-litems'});
      for (const n of g.nodes) {
        const rels = [];
        for (const e of n.out.slice().sort((a, b) => KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind))) rels.push([OUT_WORD[e.kind], e.dst, e]);
        for (const e of n.inn.slice().sort((a, b) => KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind))) rels.push([IN_WORD[e.kind], e.src, e]);
        ul.append(h('li', {id: `pg-li-${n.id}`},
          h('p', {class: 'pg-lmeta'}, h('b', {}, n.handle), h('span', {class: `pg-st pg-st-${statusClass(n.status)}`}, statusWord(n)), h('span', {}, fmtDate(n.date))),
          h('a', {class: 'pg-ltitle', href: `/papers/${encodeURIComponent(n.id)}`}, n.title),
          h('p', {class: 'pg-lby'}, n.authors.join(', ')),
          rels.length ? h('ul', {class: 'pg-lrels'}, rels.map(([w, o, e]) => h('li', {},
            h('span', {class: `pg-rel pg-rel-${e.kind}`}, w), ' ', h('a', {href: `/papers/${encodeURIComponent(o.id)}`}, o.title),
            e.kind === 'improves' && e.note ? h('span', {class: 'pg-relnote'}, e.note) : null)))
            : h('p', {class: 'pg-lnone'}, 'Not linked to another paper yet.')));
      }
      sec.append(ul);
      list.append(sec);
    }
  }
  let view = 'graph';
  function setView(v, push) {
    view = v === 'list' ? 'list' : 'graph';
    for (const b of bar.querySelectorAll('.pg-view')) b.setAttribute('aria-pressed', b.dataset.view === view ? 'true' : 'false');
    frame.hidden = view !== 'graph';
    legend.hidden = view !== 'graph';
    list.hidden = view !== 'list';
    if (view === 'list' && !list.firstChild) buildList();
    if (view === 'graph') { if (!W) resize(); schedule(); }
    if (push) history.replaceState(null, '', view === 'list' ? '#list' : location.pathname + location.search);
    status.textContent = view === 'list' ? 'Showing the papers as a list.' : 'Showing the papers as a graph.';
  }
  bar.querySelector('.pg-views').addEventListener('click', ev => {
    const b = ev.target.closest('.pg-view');
    if (b) setView(b.dataset.view, true);
  });

  // ------------------------------------------------------------------ start
  if (location.hash === '#list') setView('list');
  else resize();
  if (window.ResizeObserver) new ResizeObserver(() => { if (view === 'graph') resize(); }).observe(stage);
  else window.addEventListener('resize', () => { if (view === 'graph') resize(); });
  const want = new URLSearchParams(location.search).get('paper');
  if (want && byId.has(want) && view === 'graph') select(byId.get(want), {centre: true, minK: 1.2});
})();
