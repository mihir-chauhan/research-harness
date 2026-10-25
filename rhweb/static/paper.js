/* The published paper page: the fork panel, the results you can explore (StemmaViewers), and the swarm that found
   the result (SwarmGraph, read-only). Every string from the server goes into the page as text. */
(function () {
  'use strict';
  var root = document.querySelector('[data-paper]');
  if (!root) return;
  var pid = root.getAttribute('data-paper');

  function h(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function num(v) { return typeof v === 'number' && isFinite(v); }
  function fmt(v) { return num(v) ? String(+v.toPrecision(4)) : 'n/a'; }

  // ------------------------------------------------------------------ fork
  var openBtn = document.getElementById('fork-open');
  var panel = document.getElementById('fork-panel');
  if (openBtn && panel) {
    var area = document.getElementById('fork-direction');
    var err = document.getElementById('fork-error');
    var submit = document.getElementById('fork-submit');
    var cancel = document.getElementById('fork-cancel');
    var counter = document.getElementById('fork-chars');
    var showError = function (msg) {
      err.textContent = msg;
      err.hidden = !msg;
    };
    var setOpen = function (on) {
      panel.hidden = !on;
      openBtn.setAttribute('aria-expanded', on ? 'true' : 'false');
      if (on) area.focus(); else openBtn.focus();
    };
    var count = function () {
      var n = area.value.replace(/\s+/g, ' ').trim().length;
      counter.textContent = n < 12 ? (12 - n) + ' more characters' : '';
      submit.disabled = n < 12;
    };
    openBtn.addEventListener('click', function () { setOpen(panel.hidden); });
    cancel.addEventListener('click', function () { showError(''); setOpen(false); });
    panel.addEventListener('keydown', function (e) { if (e.key === 'Escape') { setOpen(false); } });
    area.addEventListener('input', function () { count(); if (!err.hidden) showError(''); });
    count();
    panel.addEventListener('submit', function (e) {
      e.preventDefault();
      var direction = area.value.replace(/\s+/g, ' ').trim();
      if (direction.length < 12) { showError('Say in a sentence or two what your fork should change or test.'); area.focus(); return; }
      submit.disabled = true;
      submit.textContent = 'Starting the fork\u2026';
      showError('');
      fetch('/api/papers/' + encodeURIComponent(pid) + '/fork', {
        method: 'POST', headers: {'Content-Type': 'application/json', Accept: 'application/json'},
        body: JSON.stringify({direction: direction})
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) { return {r: r, d: d}; });
      }).then(function (x) {
        if (x.r.ok && x.d && typeof x.d.url === 'string' && x.d.url.charAt(0) === '/' && x.d.url.charAt(1) !== '/') {
          window.location.assign(x.d.url);
          return;
        }
        if (x.r.status === 401) {                          // signed out meanwhile, or GitHub must be signed in to again
          var to = x.d && typeof x.d.login === 'string' && x.d.login.charAt(0) === '/' ? x.d.login : '/login?next=' + encodeURIComponent('/papers/' + pid);
          showError((x.d && (x.d.error || x.d.detail)) || 'Your sign-in has ended. Sign in again to fork this paper.');
          var a = h('a', null, ' Sign in');
          a.href = to;
          err.appendChild(a);
        } else {
          var det = x.d && (x.d.detail || x.d.error);
          if (Array.isArray(det)) det = det.map(function (d) { return d && d.msg; }).filter(Boolean).join('; ');
          showError(typeof det === 'string' && det ? det : 'The fork could not be started (error ' + x.r.status + '). Try again.');
        }
        submit.disabled = false;
        submit.textContent = 'Start the fork';
      }).catch(function () {
        showError('The fork could not be started: the site did not answer. Check your connection and try again.');
        submit.disabled = false;
        submit.textContent = 'Start the fork';
      });
    });
  }

  // ------------------------------------------------------------------ results you can explore
  var stages = Array.prototype.slice.call(document.querySelectorAll('.exhibit-stage[data-url]'));
  var mounted = [];
  function mountStage(st) {
    if (st.getAttribute('data-mounted')) return;
    st.setAttribute('data-mounted', '1');
    var item = {kind: st.getAttribute('data-kind'), url: st.getAttribute('data-url'), name: st.getAttribute('data-name'),
                title: st.getAttribute('data-title'), caption: ''};
    if (!window.StemmaViewers || typeof window.StemmaViewers.mount !== 'function') return;     // the plain link stays
    try { mounted.push(window.StemmaViewers.mount(st, item)); } catch (e) { /* the viewer shows its own failure */ }
  }
  if (stages.length) {
    if (window.IntersectionObserver) {
      var io = new IntersectionObserver(function (es) {
        es.forEach(function (e) { if (e.isIntersecting) { io.unobserve(e.target); mountStage(e.target); } });
      }, {rootMargin: '400px 0px'});
      stages.forEach(function (st) { io.observe(st); });
    } else stages.forEach(mountStage);
  }
  var more = document.getElementById('exhibits-more');
  if (more) {
    var extra = Array.prototype.slice.call(document.querySelectorAll('.exhibit[data-extra]'));
    if (extra.length) {
      extra.forEach(function (f) { f.hidden = true; });
      more.hidden = false;
      more.addEventListener('click', function () {
        extra.forEach(function (f) { f.hidden = false; });
        more.hidden = true;
        var first = extra[0].querySelector('.exhibit-title');
        if (first) { first.tabIndex = -1; first.focus(); }
      });
    }
  }

  // ------------------------------------------------------------------ how this paper was found (the swarm)
  var graph = document.getElementById('swarm-graph');
  if (graph) {
    var summary = document.getElementById('swarm-summary');
    var detail = document.getElementById('swarm-detail');
    var listBox = document.getElementById('swarm-kept');
    var listWrap = document.getElementById('swarm-list');
    var src = graph.getAttribute('data-src');
    var noteIn = function (msg) {
      graph.textContent = '';
      graph.classList.add('found-graph-empty');
      graph.appendChild(h('p', 'note', msg));
    };
    fetch(src, {headers: {Accept: 'application/json'}}).then(function (r) {
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    }).then(function (data) {
      if (!data || !Array.isArray(data.nodes)) throw new Error('shape');
      var meta = data.meta || {}, sm = meta.summary || {};
      var agents = {};
      (data.agents || []).forEach(function (a) { if (a && a.id) agents[a.id] = a; });
      var metric = sm.metric || meta.metric || 'score';
      var hib = (sm.higher_is_better != null ? sm.higher_is_better : meta.higher_is_better);
      var parts = [];
      if (num(sm.rounds)) parts.push(sm.rounds + (sm.rounds === 1 ? ' round' : ' rounds'));
      if (num(sm.agents)) parts.push(sm.agents + (sm.agents === 1 ? ' agent' : ' agents'));
      if (num(sm.kept)) parts.push(sm.kept + (sm.kept === 1 ? ' change kept' : ' changes kept'));
      summary.textContent = '';
      if (parts.length) summary.appendChild(h('span', null, parts.join(', ') + '. '));
      if (num(sm.baseline) && num(sm.best)) {
        var m = h('span', 'found-metric');
        m.appendChild(h('span', 'mono', metric + ' '));
        m.appendChild(h('span', 'mono found-from', fmt(sm.baseline)));
        m.appendChild(document.createTextNode(' \u2192 '));
        m.appendChild(h('span', 'mono found-to', fmt(sm.best)));
        summary.appendChild(m);
        if (hib != null) summary.appendChild(h('span', 'found-dir', hib ? ' (higher is better)' : ' (lower is better)'));
      }
      summary.hidden = !summary.textContent;

      // the kept changes as a list: the text view of the tree, and what is left if the tree cannot be drawn
      var kept = data.nodes.filter(function (n) { return n && n.kept && n.id !== 'n0'; })
        .sort(function (a, b) { return (a.round || 0) - (b.round || 0); });
      if (listBox && kept.length) {
        kept.forEach(function (n) {
          var li = h('li');
          var who = agents[n.agent] && agents[n.agent].bias && agents[n.agent].bias.label;
          li.appendChild(h('span', 'found-round mono', 'Round ' + (n.round != null ? n.round : '?')));
          var body = h('span', 'found-change');
          body.appendChild(h('span', null, String(n.change || 'A change').slice(0, 400)));
          var meta2 = [];
          if (who) meta2.push(who + ' agent');
          if (num(n.score)) meta2.push(metric + ' ' + fmt(n.score));
          if (n.breakthrough) meta2.push('breakthrough');
          if (n.id === meta.champion) meta2.push('the final result');
          if (meta2.length) body.appendChild(h('span', 'found-sub', meta2.join(', ')));
          li.appendChild(body);
          listBox.appendChild(li);
        });
        listWrap.hidden = false;
      }

      var SG = window.SwarmGraph;
      if (!SG || typeof SG.mount !== 'function') {
        noteIn('The search tree could not be drawn on this page. The changes the swarm kept are listed below.');
        if (listWrap) listWrap.open = true;
        return;
      }
      graph.textContent = '';
      try {
        SG.mount(graph, data, {readOnly: true, onSelect: function (node) { showNode(node, agents, metric); }});
        if (listWrap) listWrap.hidden = true;             // the graph carries its own list view
      } catch (e) {
        noteIn('The search tree could not be drawn on this page. The changes the swarm kept are listed below.');
        if (listWrap) listWrap.open = true;
      }
    }).catch(function () {
      if (summary) summary.hidden = true;
      noteIn('The record of the search could not be loaded. ');
      var a = h('a', null, 'Open it as JSON');
      a.href = src;
      graph.querySelector('p').appendChild(a);
    });

    var showNode = function (node, agents, metric) {
      if (!detail) return;
      detail.textContent = '';
      if (!node) { detail.hidden = true; return; }
      var a = agents[node.agent];
      var head = h('p', 'found-detail-head');
      head.appendChild(h('strong', null, node.id === 'n0' || !node.agent ? 'The starting method' :
        'Round ' + node.round + ', ' + ((a && a.bias && a.bias.label) || node.bias || 'an agent') + ' agent'));
      var state = node.state === 'running' ? 'running' : node.ok === false ? 'failed' : node.kept ? 'kept' : node.id === 'n0' ? '' : 'reverted';
      if (state) head.appendChild(h('span', 'badge', state));
      if (node.breakthrough) head.appendChild(h('span', 'badge', 'breakthrough'));
      detail.appendChild(head);
      if (node.change) detail.appendChild(h('p', null, String(node.change).slice(0, 800)));
      if (num(node.score)) detail.appendChild(h('p', 'mono', metric + ' ' + fmt(node.score) +
        (Array.isArray(node.scores) && node.scores.length > 1 ? ' (seeds: ' + node.scores.filter(num).map(fmt).join(', ') + ')' : '')));
      if (node.note) detail.appendChild(h('p', 'note', String(node.note).slice(0, 600)));
      detail.hidden = false;
    };
  }
})();
