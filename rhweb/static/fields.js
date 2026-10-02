// Field graph (/fields): the focused node in the centre, its children around it. Choosing a child
// focuses it and the address follows, so Back works and every view can be shared. Without this
// script the page shows the same tree as a nested list of links. Everything that comes from the
// server is inserted as text, never as markup.
(function () {
  const root = document.getElementById('fg');
  const seed = document.getElementById('fg-data');
  if (!root || !seed) return;
  const graph = document.getElementById('fg-graph');
  const trail = document.getElementById('fg-trail');
  const panel = document.getElementById('fg-panel');
  const status = document.getElementById('fg-status');
  const SVG = 'http://www.w3.org/2000/svg';
  const KIND = {root: 'All fields', domain: 'Domain', field: 'Field', subfield: 'Subfield', topic: 'Topic'};
  const BELOW = {root: 'domain', domain: 'field', field: 'subfield', subfield: 'topic'};
  const cache = new Map();
  let current = null, drawnWidth = 0, turn = 0, pageSize = 30;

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

  const encoded = id => id.split('/').map(encodeURIComponent).join('/');
  const pageUrl = id => '/fields' + (id ? '/' + encoded(id) : '');
  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const sameSite = u => { const x = new URL(u, location.origin); return x.pathname + x.search + x.hash; };
  function idFromAddress() {
    const path = location.pathname.replace(/^\/fields\/?/, '').replace(/\/+$/, '');
    try { return decodeURIComponent(path); } catch (e) { return path; }
  }

  // ------------------------------------------------------------------ data and navigation
  async function fetchNode(id, offset) {
    if (!offset && cache.has(id)) return cache.get(id);
    const r = await fetch(`/api/v1/ontology/${encoded(id)}?limit=${pageSize}&offset=${offset || 0}`, {headers: {Accept: 'application/json'}});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const d = await r.json();
    if (!offset) cache.set(id, d);
    return d;
  }

  async function go(id, push) {
    const mine = ++turn;
    root.classList.add('fg-loading');
    let d;
    try {
      d = await fetchNode(id);
    } catch (e) {                               // let the server answer: the plain page, or its error page
      if (mine !== turn) return;
      if (push) location.assign(pageUrl(id)); else location.reload();
      return;
    }
    if (mine !== turn) return;                  // a later click or Back won
    if (push) history.pushState({id}, '', pageUrl(id));
    render(d);
    status.textContent = `${d.node.name}: ${describe(d.node)}`;
    if (push) graph.focus({preventScroll: true});
  }

  function follow(e, id) {
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;   // new tab, new window: the link itself
    e.preventDefault();
    go(id, true);
  }

  function describe(n) {
    const parts = [];
    if (BELOW[n.kind]) parts.push(plural(n.children.length, BELOW[n.kind]));
    parts.push(plural(n.papers, 'paper'));
    return parts.join(', ');
  }

  function render(d) {
    current = d;
    root.classList.remove('fg-loading');
    document.title = (d.node.id ? `${d.node.name}: fields` : 'Fields') + (root.dataset.titleSuffix || '');
    drawTrail(d);
    drawGraph(d);
    drawPanel(d);
  }

  // ------------------------------------------------------------------ trail
  function drawTrail(d) {
    const items = d.ancestors.map(a => h('li', {}, h('a', {href: pageUrl(a.id), onclick: e => follow(e, a.id)}, a.name)));
    items.push(h('li', {'aria-current': 'page'}, d.node.name));
    trail.replaceChildren(h('ol', {}, items));
  }

  // ------------------------------------------------------------------ graph
  function shorten(name, room) {                // room: characters that fit
    let t = name;
    if (t.length > room) t = t.replace(/\s*\([^)]*\)?\s*$/, '') || name;        // drop a trailing remark in parentheses first
    return t.length > room ? t.slice(0, Math.max(1, room - 1)).trimEnd() + '…' : t;
  }

  function wrap(name, perLine, maxLines) {
    let t = name;
    if (t.length > perLine * maxLines) t = t.replace(/\s*\([^)]*\)?\s*$/, '') || name;
    const lines = [];
    let line = '';
    for (const word of t.split(/\s+/)) {
      if (!line) line = word;
      else if ((line + ' ' + word).length <= perLine) line += ' ' + word;
      else { lines.push(line); line = word; }
    }
    if (line) lines.push(line);
    const out = lines.slice(0, maxLines).map(l => l.length > perLine ? l.slice(0, perLine - 1) + '…' : l);
    if (lines.length > maxLines) out[maxLines - 1] = out[maxLines - 1].slice(0, perLine - 1).trimEnd() + '…';
    return out;
  }

  function childLink(c, cls, parts) {
    const label = `${c.name}, ${plural(c.papers, 'paper')}`;
    return s('a', {href: pageUrl(c.id), class: `fg-node fg-${c.kind} ${c.papers ? 'fg-has' : 'fg-none'} ${cls}`, 'aria-label': label,
                   onclick: e => follow(e, c.id)}, s('title', {}, label), parts);
  }

  function drawGraph(d) {
    const n = d.node, kids = n.children;
    const W = Math.max(280, Math.min(Math.floor(graph.clientWidth) || 320, 720));
    drawnWidth = graph.clientWidth;
    const big = W >= 520, dense = kids.length > 7;
    const most = Math.max(1, ...kids.map(k => k.papers));
    const share = k => Math.sqrt(k.papers / most);
    const cx = W / 2;
    const rc = dense ? (big ? 50 : 40) : (big ? 60 : 46);
    const edges = [], nodes = [];
    let H, cy;

    if (!kids.length) {
      H = 2 * rc + 80;
      cy = H / 2;
    } else if (dense) {                         // many children: small dots on a ring, labels along the spokes
      const ring = Math.max(rc + 28, kids.length * 13.5 / (2 * Math.PI));
      const longest = Math.max(...kids.map(k => k.name.length + (k.papers ? String(k.papers).length + 1 : 0)));
      const reach = Math.max(40, Math.min(W / 2 - ring - 14, 230, longest * 6.4 + 8));     // no wider than the longest label needs
      H = 2 * (ring + 12 + reach) + 8;
      cy = H / 2;
      kids.forEach((k, i) => {
        const deg = -90 + 360 * i / kids.length, a = deg * Math.PI / 180;
        const x = cx + ring * Math.cos(a), y = cy + ring * Math.sin(a);
        const right = Math.cos(a) >= -1e-9;
        const count = k.papers ? ` ${k.papers}` : '';
        edges.push(s('line', {class: 'fg-edge', x1: cx + rc * Math.cos(a), y1: cy + rc * Math.sin(a), x2: x, y2: y}));
        nodes.push(childLink(k, 'fg-spoke', [
          s('rect', {class: 'fg-hit', x: right ? x - 9 : x - reach - 11, y: y - 6.5, width: reach + 20, height: 13, rx: 2,
                     transform: `rotate(${right ? deg : deg + 180} ${x} ${y})`}),
          s('circle', {cx: x, cy: y, r: 3 + 4.5 * share(k)}),
          s('text', {class: 'fg-label', x: right ? x + 11 : x - 11, y: y, dy: '0.35em', 'text-anchor': right ? 'start' : 'end',
                     transform: `rotate(${right ? deg : deg + 180} ${x} ${y})`},
            shorten(k.name, Math.floor(reach / (k.papers ? 6.4 : 5.7)) - count.length), count && s('tspan', {class: 'fg-n'}, count)),
        ]));
      });
    } else {                                    // few children: circles sized by paper count, names beside them
      const labelW = Math.max(92, Math.min(W * 0.3, 168)), perLine = Math.floor(labelW / 6.7), lineH = 15;
      const rMax = big ? 30 : 26, rMin = big ? 17 : 15;
      const rx = Math.min(W / 2 - labelW / 2 - 4, 250), ry = Math.max(rc + rMax + 36, Math.min(rx, 175));
      const pad = rMax + 3 * lineH + 12;
      H = 2 * (ry + pad);
      cy = H / 2;
      kids.forEach((k, i) => {
        const a = (-90 + 360 * i / kids.length) * Math.PI / 180;
        const x = cx + rx * Math.cos(a), y = cy + ry * Math.sin(a), r = rMin + (rMax - rMin) * share(k);
        const above = Math.sin(a) < -0.2, lines = wrap(k.name, perLine, 3);
        const y0 = above ? y - r - 8 - (lines.length - 1) * lineH : y + r + 16;
        edges.push(s('line', {class: 'fg-edge', x1: cx, y1: cy, x2: x, y2: y}));
        nodes.push(childLink(k, 'fg-ball', [
          s('circle', {cx: x, cy: y, r}),
          s('text', {class: 'fg-count', x, y, dy: '0.35em', 'text-anchor': 'middle'}, k.papers),
          s('text', {class: 'fg-label', 'text-anchor': 'middle'}, lines.map((l, j) => s('tspan', {x, y: y0 + j * lineH}, l))),
        ]));
      });
    }

    const name = wrap(n.name, big ? 14 : 11, 3), top = cy - (name.length * 14) / 2 + 2;
    const centre = s('g', {class: `fg-node fg-centre fg-${n.kind}`, 'aria-hidden': 'true'},
      s('circle', {cx, cy, r: rc}),
      s('text', {class: 'fg-label', 'text-anchor': 'middle'}, name.map((l, j) => s('tspan', {x: cx, y: top + j * 14}, l))),
      s('text', {class: 'fg-count', x: cx, y: top + name.length * 14 + 2, 'text-anchor': 'middle'}, plural(n.papers, 'paper')));
    const up = d.ancestors.length ? d.ancestors[d.ancestors.length - 1] : null;
    const upLink = up && s('a', {href: pageUrl(up.id), class: 'fg-node fg-up', 'aria-label': `Up to ${up.name}`, onclick: e => follow(e, up.id)},
      s('title', {}, `Up to ${up.name}`),
      s('circle', {cx: 20, cy: 20, r: 15}),
      s('path', {d: 'M20 27 V13 M14 19 L20 13 L26 19'}));
    const label = `${n.name}: ${describe(n)}`;
    graph.setAttribute('aria-label', label);
    graph.replaceChildren(s('svg', {class: 'fg-svg', viewBox: `0 0 ${W} ${Math.ceil(H)}`, width: W, height: Math.ceil(H)},
      s('g', {'aria-hidden': 'true'}, edges), centre, upLink, nodes));
  }

  // ------------------------------------------------------------------ panel
  function paperItem(p) {
    return h('li', {}, h('a', {href: `/papers/${encodeURIComponent(p.id)}`}, p.title), ' ', h('span', {class: 'pid'}, p.id));
  }

  function drawPanel(d) {
    const n = d.node;
    const links = [d.registry_url && h('a', {href: sameSite(d.registry_url)}, 'Benchmarks, datasets and baselines in the registry'),
                   d.library_url && h('a', {href: sameSite(d.library_url)}, 'This field in the library')].filter(Boolean);
    const list = h('ul', {class: 'fg-papers'}, d.papers.map(paperItem));
    const more = h('button', {class: 'btn ghost', type: 'button', onclick: async () => {
      more.disabled = true;
      try {
        const next = await fetchNode(n.id, d.offset + list.children.length);
        list.append(...next.papers.map(paperItem));
        if (!next.papers.length || d.offset + list.children.length >= next.total) more.remove();
      } catch (e) {
        more.replaceWith(h('p', {class: 'note'}, 'The rest could not be loaded. Reload the page to try again.'));
      }
      more.disabled = false;
    }}, 'Show more');
    panel.replaceChildren(...[
      h('p', {class: 'fg-kind'}, KIND[n.kind] || ''),
      h('h2', {}, n.name),
      n.summary && h('p', {class: 'fg-summary'}, n.summary),
      links.length > 0 && h('p', {class: 'note fg-links'}, links.flatMap((a, i) => i ? [' ', a] : [a])),
      h('h3', {}, d.total ? plural(d.total, 'paper') + (d.offset ? `, from number ${d.offset + 1}` : '') : 'No papers here yet'),
      d.papers.length > 0 && list,
      d.total > d.offset + d.papers.length && more,
    ].filter(Boolean));
  }

  // ------------------------------------------------------------------ start
  let first;
  try { first = JSON.parse(seed.textContent); } catch (e) { return; }      // leave the server-rendered page as it is
  pageSize = first.limit || pageSize;
  if (!first.offset) cache.set(first.node.id, first);
  history.replaceState({id: first.node.id}, '', location.href);
  render(first);
  window.addEventListener('popstate', () => go(idFromAddress(), false));
  window.addEventListener('resize', () => { if (current && Math.abs(graph.clientWidth - drawnWidth) > 1) drawGraph(current); });
})();
