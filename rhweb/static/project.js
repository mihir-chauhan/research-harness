// Study workspace: polls the study's state and lays it out as a conversation (seed, questions, brief,
// approval, progress, chat) with a panel each for the results, the paper, the setup, the reviews and
// publishing. Everything that comes from the server is inserted as text nodes, never as markup.
(function () {
  const thread = document.getElementById('thread');
  const pid = thread.dataset.pid;
  const $ = id => document.getElementById(id);
  const dyn = $('dyn');
  const dynLate = $('dyn-late');
  const logSec = $('logsec');
  const rail = $('rail');
  let lastEvent = 0, signature = '', logBox = null, logFold = null, logFor = '', timer = null, paperKey = '', publishNote = '', reviewsKey = '';
  const ACTIVE = ['clarifying', 'briefing', 'surveying', 'queued', 'running'];
  const STATUS = {                                   // what the badge says, and who the study is waiting on
    clarifying: ['Preparing questions', 'working'], awaiting_answers: ['Waiting for your answers', 'you'],
    briefing: ['Writing the brief', 'working'], awaiting_approval: ['Waiting for your approval', 'you'],
    surveying: ['Searching the literature', 'working'], awaiting_novelty: ['Prior work found: your call', 'you'],
    awaiting_theory: ['Results in: your call', 'you'],
    queued: ['Queued', 'working'], running: ['Running', 'working'], done: ['Finished', 'done'],
    failed: ['Did not finish', 'failed'], cancelled: ['Stopped', 'failed'],
  };

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const post = (path, body) => fetch(`/api/projects/${pid}${path}`, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {}),
  }).then(async r => ({ok: r.ok, status: r.status, body: await r.json().catch(() => ({}))}));

  function list(items) { return h('ul', {}, (items || []).map(x => h('li', {}, x))); }
  const working = text => h('section', {}, h('p', {class: 'working'}, text));
  const empty = text => h('p', {class: 'empty'}, text);

  function problem(control, message) {              // says what went wrong, next to the control that was used
    const row = control.closest('.actions') || control;
    let p = row.nextElementSibling;
    if (!p || !p.classList.contains('said')) { p = h('p', {class: 'alert said', role: 'alert'}); row.after(p); }
    p.textContent = message;
  }

  // ------------------------------------------------------------------ tabs
  const tabs = Array.from(thread.querySelectorAll('[role="tab"]'));
  function inView(tab) {                            // on a phone the row of tabs scrolls sideways: keep the chosen one in view
    const row = tab.parentNode;
    if (row.scrollWidth > row.clientWidth) row.scrollLeft = tab.offsetLeft - (row.clientWidth - tab.offsetWidth) / 2;
  }
  function show(name, opts) {
    const tab = tabs.find(t => t.dataset.tab === name) || tabs[0];
    for (const t of tabs) {
      const on = t === tab;
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
      $('panel-' + t.dataset.tab).hidden = !on;
    }
    thread.dataset.tab = tab.dataset.tab;
    if (!opts || opts.address !== false) history.replaceState(null, '', tab.dataset.tab === 'conversation' ? location.pathname + location.search : '#' + tab.dataset.tab);
    if (opts && opts.focus) tab.focus();
    inView(tab);
    // the new panel starts under the tabs: if the page was scrolled past that point, come back to it
    const bar = tab.parentNode, panel = $('panel-' + tab.dataset.tab);
    const start = panel.getBoundingClientRect().top + window.scrollY - bar.offsetHeight - (parseFloat(getComputedStyle(bar).top) || 0);
    if (window.scrollY > start) window.scrollTo(0, Math.max(0, start));
  }
  tabs.forEach((t, i) => {
    t.addEventListener('click', () => show(t.dataset.tab));
    t.addEventListener('keydown', e => {
      const to = {ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1}[e.key];
      if (to === undefined) return;
      e.preventDefault();
      show(tabs[(to + tabs.length) % tabs.length].dataset.tab, {focus: true});
    });
  });
  const fromAddress = () => show(location.hash.slice(1) || 'conversation', {address: false});
  window.addEventListener('hashchange', fromAddress);
  window.addEventListener('resize', () => inView(tabs.find(t => t.getAttribute('aria-selected') === 'true') || tabs[0]));
  fromAddress();
  const go = (name, label, cls) => h('button', {class: cls || 'btn ghost', type: 'button', onclick: () => show(name)}, label);

  // ------------------------------------------------------------------ pieces of the study
  function mdTable(md) {
    const rows = md.split('\n').filter(l => l.trim().startsWith('|'));
    if (rows.length < 2) return h('pre', {class: 'block'}, md);
    const cells = r => r.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
    // the harness marks the best value **bold** and the second best _underlined_: show that, not the markers
    const mark = c => {
      let m = c.match(/^\*\*(.*)\*\*$/) || c.match(/^__(.*)__$/);
      if (m) return h('strong', {}, m[1]);
      m = c.match(/^_(.*)_$/) || c.match(/^<u>(.*)<\/u>$/);
      if (m) return h('u', {}, m[1]);
      return c;
    };
    const body = rows.filter(r => !/^\s*\|[\s:|-]+\|\s*$/.test(r));
    return h('div', {class: 'scroll-x', tabindex: '0', role: 'region', 'aria-label': 'Table'}, h('table', {},
      h('thead', {}, h('tr', {}, cells(body[0]).map(c => h('th', {}, mark(c))))),
      h('tbody', {}, body.slice(1).map(r => h('tr', {}, cells(r).map(c => h('td', {}, mark(c))))))));
  }

  function questions(s) {
    const form = h('form', {onsubmit: async (e) => {
      e.preventDefault();
      const answers = {};
      for (const q of s.questions.questions) {
        const typed = form.querySelector(`[name="${q.id}_text"]`).value.trim();
        const picked = form.querySelector(`[name="${q.id}"]:checked`);
        if (typed || picked) answers[q.id] = typed || picked.value;
      }
      const notes = form.querySelector('[name="notes"]').value.trim();
      if (notes) answers.notes = notes;
      const btn = form.querySelector('button');
      btn.disabled = true;
      const r = await post('/answers', {answers});
      if (!r.ok) { problem(btn, r.body.error || 'Could not send the answers.'); btn.disabled = false; return; }
      signature = ''; tick();
    }});
    for (const q of s.questions.questions) {
      form.append(h('fieldset', {class: 'q'},
        h('legend', {}, q.question),
        q.why ? h('p', {class: 'why'}, q.why) : null,
        h('div', {class: 'opts'}, (q.options || []).map(o => h('label', {}, h('input', {type: 'radio', name: q.id, value: o}), h('span', {}, o)))),
        h('input', {type: 'text', name: q.id + '_text', placeholder: 'Or write your own answer', 'aria-label': 'Your own answer to: ' + q.question})));
    }
    form.append(h('div', {class: 'q'}, h('label', {for: 'notes'}, 'Anything else the agent should know?'),
      h('textarea', {class: 'plain', id: 'notes', name: 'notes', rows: 3, placeholder: 'Constraints, prior results, a paper to compare against (optional)'})));
    form.append(h('div', {class: 'actions'}, h('button', {class: 'btn', type: 'submit'}, 'Send answers')));
    return h('section', {class: 'card'}, h('h2', {}, 'A few questions before the agent starts'),
      s.questions.understanding ? h('p', {}, s.questions.understanding) : null, form);
  }

  function answered(s) {                            // what the person answered: a list of question and answer
    const qs = (s.questions && s.questions.questions) || [], a = s.answers || {};
    const rows = qs.filter(q => a[q.id]).map(q => h('div', {}, h('dt', {}, q.question), h('dd', {}, a[q.id])));
    if (a.notes) rows.push(h('div', {}, h('dt', {}, 'Notes'), h('dd', {}, a.notes)));
    return rows.length ? h('dl', {class: 'answers'}, rows) : null;
  }

  function approval(s) {                            // the cost, and the button that starts (or restarts) the run
    const b = s.brief;
    const e = s.estimate || {total: s.est_credits, usd: s.est_credits / 100, agent_fee: 0, compute: 0, minutes: b.est_minutes};
    const enough = s.balance >= e.total;
    const btn = h('button', {class: 'btn', type: 'button', disabled: !enough, onclick: async () => {
      btn.disabled = true;
      const r = await post('/start');
      if (!r.ok) { problem(btn, r.body.error || 'Could not start the study.'); btn.disabled = false; return; }
      signature = ''; tick();
    }}, s.status === 'awaiting_approval' ? 'Approve and start the study' : 'Run the study again');
    return [
      h('p', {class: 'cost'}, `Estimated cost: ${e.total} credits ($${e.usd.toFixed(2)}): ${e.agent_fee} for the agent and ${e.compute} for about ${e.minutes} minutes of CPU. You have ${s.balance} credits. You are charged for what the run uses.`),
      h('div', {class: 'actions'}, btn,
        s.status === 'awaiting_approval' ? h('button', {class: 'btn ghost', type: 'button', onclick: () => { show('setup'); $('revise-note').focus(); }}, 'Change the setup') : null,
        enough ? null : h('a', {href: '/credits'}, 'Add credits to start')),
    ];
  }

  function briefFolded(s) {
    const inner = brief(s, false);
    inner.querySelector('h2').remove();
    inner.querySelector('h3').remove();
    const d = h('details', {class: 'fold'}, h('summary', {}, 'Research brief: ' + s.brief.title));
    d.append(...inner.childNodes);
    return h('section', {}, d);
  }

  function brief(s, withStart) {
    const b = s.brief;
    const row = (t, v) => (v && v.length) ? [h('dt', {}, t), h('dd', {}, Array.isArray(v) ? list(v) : v)] : [];
    const sec = h('section', {class: 'card'}, h('h2', {}, 'Research brief'), h('h3', {class: 'brief-title'}, b.title),
      h('dl', {class: 'brief'}, row('Question', b.question), row('Hypotheses', b.hypotheses), row('Method', b.method),
        row('Baselines', b.baselines), row('Tasks', b.tasks), row('Metrics', b.metrics), row('Ablations', b.ablations),
        row('Plan', b.plan), row('Out of scope', b.out_of_scope)));
    if (withStart) sec.append(...approval(s));
    return sec;
  }

  // ------------------------------------------------------------------ the novelty gate: prior work, before anything runs
  const act = async (control, path, body, after) => {  // one gate answer: send it, say what went wrong next to the button
    control.disabled = true;
    const r = await post(path, body).catch(() => ({ok: false, body: {}}));
    if (!r.ok) { problem(control, r.body.error || 'That could not be sent. Try again.'); control.disabled = false; return; }
    signature = ''; tick(); if (after) after();
  };
  const fold = (summary, ...kids) => h('details', {class: 'fold'}, h('summary', {}, summary), ...kids);
  const useThis = (areaId, text) => h('button', {class: 'btn ghost small', type: 'button', onclick: () => {
    const a = $(areaId); a.value = text; a.dispatchEvent(new Event('input')); a.focus();
  }}, 'Use this');

  function searched(n) {                            // where the papers came from, and what was and was not read
    const name = k => (n.source_names || {})[k] || k;
    const src = n.sources || {answered: [], failed: {}};
    const failed = Object.keys(src.failed || {});
    return h('p', {class: 'note'}, `Searched ${src.answered.map(name).join(', ') || 'no index'} with ${(n.queries || []).length} queries: ${n.found} papers found, the ${n.read} closest read. `
      + 'Titles and abstracts were read, not full texts. Every paper listed is a record one of these indexes returned; results are quoted from the abstracts as the authors reported them, and none was measured here.'
      + (failed.length ? ` Did not answer: ${failed.map(name).join(', ')}.` : ''));
  }

  function priorWork(n) {
    const level = {same: 'does the same thing', close: 'close', related: 'related'};
    if (!(n.closest || []).length) return empty('No paper was singled out as close.');
    return h('ol', {class: 'pw-list'}, n.closest.map(c => h('li', {},
      h('p', {class: 'pw-title'}, c.url ? h('a', {href: c.url, target: '_blank', rel: 'noopener noreferrer'}, c.title) : c.title),
      h('p', {class: 'note'}, [(c.authors || []).slice(0, 3).join(', ') + ((c.authors || []).length > 3 ? ' et al.' : ''), c.year, c.venue, level[c.level] || c.level].filter(Boolean).join(' · ')),
      c.reading ? h('p', {}, h('strong', {}, c.reading_by === 'model' ? 'What it did (read from the abstract): ' : 'From the abstract: '), c.reading) : null,
      c.reported ? h('blockquote', {class: 'pw-quote'}, c.reported, h('footer', {}, 'Result as the authors report it, quoted from the abstract')) : null,
      c.overlap ? h('p', {}, h('strong', {}, 'Overlap with your idea: '), c.overlap) : null)));
  }

  function alsoRead(n) {
    const rest = n.also_read || [];
    return rest.length ? fold(`${rest.length} more papers that were read`, h('ul', {class: 'pw-more'}, rest.map(p =>
      h('li', {}, p.url ? h('a', {href: p.url, target: '_blank', rel: 'noopener noreferrer'}, p.title) : p.title, p.year ? ` (${p.year})` : '')))) : null;
  }

  function noveltyCard(s) {                         // the study waits here: revise the idea, search again, continue, or drop it
    const n = s.novelty;
    const low = n.verdict === 'low';
    const hold = !!n.hold && !n.stop;               // Hands-on: nothing close was found, and the report still waits to be confirmed
    const area = h('textarea', {class: 'plain', id: 'nv-note', rows: 4, maxlength: 1500, 'aria-describedby': 'nv-help',
      placeholder: 'Test it where the closest paper did not: ...'});
    const revise = h('button', {class: 'btn', type: 'button', disabled: !n.can_search_again, onclick: () => {
      const note = area.value.trim();
      if (note.length < (n.note_min || 5)) { problem(revise, 'Say how the idea should change.'); return; }
      act(revise, '/novelty', {action: 'revise', note});
    }}, 'Revise the idea and search again');
    const retry = h('button', {class: 'btn ghost', type: 'button', disabled: !n.can_search_again, onclick: () => act(retry, '/novelty', {action: 'retry'})}, 'Search again');
    const proceed = h('button', {class: hold ? 'btn' : 'btn ghost', type: 'button', onclick: () => {
      if (!hold && !confirm(low ? 'Continue with this idea although existing papers cover much of it? Your choice is recorded with the prior-work report in the study.' : 'Continue without a completed literature search? Your choice is recorded in the study.')) return;
      act(proceed, '/novelty', {action: 'proceed', note: area.value.trim()});
    }}, hold ? 'Continue to the brief' : 'Continue with this idea anyway');
    const drop = h('button', {class: 'btn ghost', type: 'button', onclick: () => { if (confirm('Drop this study? Nothing has run and nothing is charged.')) act(drop, '/novelty', {action: 'abandon'}); }}, 'Drop the study');
    const sec = h('section', {class: 'card gate'},
      h('h2', {}, hold ? 'Prior work: nothing that already does this was found' : low ? 'Existing papers already cover much of this idea' : 'The literature search could not be completed'),
      h('p', {}, hold ? 'Your setting is Hands-on, so the study waits for you here. Read what the search found, then continue to the brief, or change the idea. Finding nothing close among the papers read is not proof that the idea is new.'
        : low ? 'Nothing has run and nothing is charged. Read what exists, then change the idea so it adds something, or continue as it is.'
        : (n.why_unverified || 'The search did not finish.') + (n.can_search_again ? ' Nothing has run. Search again, or continue without it.' : ' Nothing has run. Continue without it, or drop the study.')),
      n.repeated === 'same_idea' ? h('p', {class: 'alert'}, 'The rewritten brief asks the same question with the same method, so the search was not repeated. Say what should be different about the idea itself.') : null,
      n.reasoning ? h('p', {}, n.reasoning) : null,
      n.reasoning ? h('p', {class: 'note'}, 'The paragraph above is the model’s reading of the abstracts. The platform checked the figures and the names in it against the search records, not its interpretation.') : null,
      searched(n));
    if ((n.closest || []).length) sec.append(h('h3', {}, 'What the closest papers did'), priorWork(n));
    if (n.gap) sec.append(h('h3', {}, 'What they leave open'), h('p', {}, n.gap));
    if ((n.pivots || []).length) sec.append(h('h3', {}, 'Ways to change the idea'),
      h('p', {class: 'note'}, 'Suggestions, not findings: none of these has been tested.'),
      h('ul', {class: 'pw-pivots'}, n.pivots.map(v => h('li', {}, h('p', {}, h('strong', {}, v.direction), v.why ? ' ' + v.why : ''), useThis('nv-note', v.direction)))));
    const more = alsoRead(n);
    if (more) sec.append(more);
    sec.append(h('h3', {}, h('label', {for: 'nv-note'}, 'How should the idea change?')),
      h('p', {class: 'note', id: 'nv-help'}, n.can_search_again ? `The brief is rewritten with your change and the literature is searched again (search ${n.rounds} of ${n.max_rounds} used). You can also ask the assistant below about these papers.`
        : `This study has used its ${n.max_rounds} searches. Continue with the idea as it is, or drop the study and start a new one.`),
      area, h('div', {class: 'actions'}, hold ? proceed : revise, hold ? revise : (low ? null : retry), hold ? null : proceed, drop));
    if (hold) revise.className = 'btn ghost';
    if ((n.history || []).length) sec.append(fold('Earlier rounds', h('ul', {}, n.history.map(r =>
      h('li', {}, `Round ${r.round}: novelty ${r.verdict}` + (!r.action ? '' : r.by === 'autopilot' ? '; continued automatically (Autopilot)' : `; you chose to ${r.action}` + (r.note ? `: ${r.note}` : '')))))));
    return sec;
  }

  function noveltyFolded(n) {                       // after the gate: the report stays one click away
    const chose = n.action === 'proceed' ? (n.by === 'autopilot' ? ' (continued automatically: Autopilot)' : ' (you chose to continue)') : n.action === 'abandon' ? ' (you dropped the study)' : '';
    const word = ({low: 'low', moderate: 'moderate', high: 'high', unverified: 'not verified'}[n.verdict] || n.verdict) + (n.stop ? chose : '');
    return h('section', {}, fold(`Prior work: ${n.read} papers read, novelty judged ${word}`,
      n.verdict === 'moderate' || n.verdict === 'high' ? h('p', {class: 'note'}, 'No paper that already does this was found among the ones read. That is not proof the idea is new.') : null,
      n.reasoning ? h('p', {}, n.reasoning) : null, searched(n), priorWork(n), n.gap ? h('p', {}, h('strong', {}, 'Left open: '), n.gap) : null, alsoRead(n)));
  }

  // ------------------------------------------------------------------ the theory check: measured results against the predictions
  const fmt = x => (x === null || x === undefined) ? 'n/a' : String(+Number(x).toPrecision(4));
  function theoryTable(t) {                         // one block per comparison, so a phone shows the values and the outcome without scrolling sideways
    const side = (name, v) => v && v.n ? `${name}: ${fmt(v.mean)}${v.std !== null && v.std !== undefined ? ' ± ' + fmt(v.std) : ''} (${v.n} seed${v.n === 1 ? '' : 's'})` : `${name}: no runs`;
    const items = [];
    for (const p of t.predictions || []) {
      for (const r of p.rows || []) {
        items.push(h('li', {},
          h('p', {class: 'th-head'}, h('strong', {}, p.id), ` · ${r.task} · ${r.metric} `, h('span', {class: 'th-out th-' + r.outcome}, r.outcome)),
          h('p', {class: 'th-vals'}, side(r.system, r.a)), h('p', {class: 'th-vals'}, side(r.versus, r.b)),
          h('p', {class: 'note'}, `Predicted: ${r.system} ${r.expect} than ${r.versus}.` + (r.p === null || r.p === undefined ? '' : ` p = ${fmt(r.p)}` + (r.test ? ` (${r.test})` : '') + '.') + (r.note ? ' ' + r.note + '.' : ''))));
      }
      if (!(p.rows || []).length) items.push(h('li', {}, h('p', {class: 'th-head'}, h('strong', {}, p.id), ' ', h('span', {class: 'th-out th-' + p.outcome}, p.outcome)), h('p', {class: 'note'}, p.note || '')));
    }
    return h('ul', {class: 'th-table', 'aria-label': 'Measured results against the predictions'}, items);
  }

  function theoryFacts(t) {                         // where the numbers come from, and anything the reader should know about the predictions
    const reg = t.registration || {}, rx = t.reexecuted;
    return [
      h('ul', {class: 'th-preds'}, (t.predictions || []).filter(p => p.statement).map(p => h('li', {}, h('strong', {}, p.id + ': '), p.statement))),
      h('p', {class: 'note'}, `Every number in this table was computed by the platform from ${t.runs_used} logged runs in the study's registry (results/runs.jsonl): only runs the harness executed, with records that match their logs. Nothing here was typed by a person or written by the model. A difference counts when p is below ${t.alpha}.`
        + (rx ? ` Before asking you, the platform ran ${rx.runs} of these runs again: ${rx.ok ? 'the values matched' : 'NOT every value matched the registry'}.` : '')),
      t.source === 'default' ? h('p', {class: 'note'}, 'The study registered no prediction in a form a rule can evaluate, so the method was compared with its best baseline on the primary metric.') : null,
      t.post_hoc ? h('p', {class: 'note'}, 'These predictions were written after the earlier results were known.') : null,
      (!reg.by_platform_snapshot && !t.post_hoc) ? h('p', {class: 'alert'}, 'The platform has no copy of the predictions from before the runs. The ones in the study’s files at the time of the check were evaluated.') : null,
      reg.changed_since ? h('p', {class: 'alert'}, 'The predictions in the study’s files differ from the ones registered before the runs. The registered ones were evaluated.') : null,
      reg.after_main_runs ? h('p', {class: 'alert'}, 'Runs already existed when the predictions were registered.') : null,
      (t.excluded || []).length ? h('p', {class: 'note'}, `${t.excluded.length} run(s) were left out: ` + t.excluded.slice(0, 4).map(e => `${e.run_id} (${e.why})`).join('; ')) : null,
    ];
  }

  function theoryCard(s) {                          // the study is paused: revise it, continue, or stop
    const t = s.theory, lim = t.direction_limits, e = s.estimate || {total: s.est_credits};
    const hold = !!t.hold && !t.pause;              // Hands-on: the check did not stop the study, and it still waits to be confirmed
    const area = h('textarea', {class: 'plain', id: 'th-direction', rows: 6, maxlength: lim.max, 'aria-describedby': 'th-help th-count'});
    const count = h('span', {class: 'rv-count', id: 'th-count'}, `0 of ${lim.max} characters; at least ${lim.min}`);
    const revise = h('button', {class: 'btn', type: 'button', disabled: true, onclick: () => {
      const text = area.value.trim();
      if (text.length < lim.min) return;
      act(revise, '/theory', {action: 'revise', direction: text});
    }}, 'Send direction and revise');
    area.addEventListener('input', () => {
      const n = area.value.trim().length;
      count.textContent = `${n} of ${lim.max} characters` + (n < lim.min ? `; at least ${lim.min}` : '');
      revise.disabled = n < lim.min || !t.can_revise;
    });
    const go_on = h('button', {class: hold ? 'btn' : 'btn ghost', type: 'button', onclick: () => {
      if (hold || confirm('Continue without changing the study? It is finished and written up as the negative or mixed result it is.')) act(go_on, '/theory', {action: 'continue'});
    }}, hold ? 'Continue the study' : 'Continue as it is');
    const stop = h('button', {class: 'btn ghost', type: 'button', onclick: () => {
      if (confirm('Stop this study here? You have been charged for the compute used so far and nothing more is charged.')) act(stop, '/theory', {action: 'abort'});
    }}, 'Stop the study');
    return h('section', {class: 'card gate'},
      h('h2', {}, hold ? (t.verdict === 'holding' ? 'The results support the study’s predictions so far' : 'The main experiments have run')
        : t.verdict === 'contradicted' ? 'The results contradict the study’s predictions' : 'The results do not support the study’s predictions'),
      h('p', {}, hold ? 'Your setting is Hands-on, so the study waits for you here before the ablations and the paper. Nothing more runs until you choose.'
        : 'The main experiments have run and the study is paused. Nothing more runs until you choose.'),
      h('h3', {}, 'What was measured'), theoryTable(t), ...theoryFacts(t),
      h('h3', {}, hold ? 'What the check found' : 'What failed'), h('p', {}, t.explanation || ''),
      h('p', {class: 'note'}, t.explanation_by === 'model' ? 'Written by the model from the table above; the platform checked that every number in it is in the table.' : 'Written by the platform from the table above.'),
      (t.alternatives || []).length ? h('h3', {}, 'What you could do instead') : null,
      (t.alternatives || []).length ? h('p', {class: 'note'}, 'Suggestions, not findings: none of these has been tested.') : null,
      h('ul', {class: 'pw-pivots'}, (t.alternatives || []).map(a => h('li', {}, h('p', {}, h('strong', {}, a.direction), a.why ? ' ' + a.why : ''), t.can_revise ? useThis('th-direction', a.direction) : null))),
      h('h3', {}, h('label', {for: 'th-direction'}, 'Your direction')),
      h('p', {class: 'note', id: 'th-help'}, (t.can_revise ? `To revise, say what should change. The author carries out what you write, keeps every earlier run in the registry, and the paper says ${hold ? 'the direction was changed after the first results were seen' : 'the first prediction did not hold'}. Then the predictions are checked again (direction ${t.revisions + 1} of ${t.max_revisions}). `
        : `This study has been given ${t.max_revisions} directions, the most one study gets. `)
        + `Revising or continuing holds ${e.total} credits again; you are charged for what the rest of the run uses. You can ask the assistant below about these results first.`),
      area, count, h('div', {class: 'actions'}, hold ? go_on : (t.can_revise ? revise : null), hold ? (t.can_revise ? revise : null) : go_on, stop),
      (t.history || []).length ? fold('Earlier rounds', h('ul', {}, t.history.map(r => h('li', {}, `Round ${r.round}: ${String(r.verdict).replace('_', ' ')}` + (r.action ? `; you chose to ${r.action}` : '') + (r.direction ? `: ${r.direction}` : ''))))) : null);
  }

  function theoryFolded(t) {
    const word = {holding: 'the results support the predictions', contradicted: 'the results contradict a prediction', not_supported: 'the results support none of the predictions', not_tested: 'no prediction could be tested'}[t.verdict] || t.verdict;
    const chose = !t.action ? '' : t.by === 'autopilot' ? ' (continued automatically: Autopilot)' : ` (you chose to ${t.action})`;
    return h('section', {}, fold(`Theory check: ${word}` + chose, theoryTable(t), ...theoryFacts(t)));
  }

  function results(s) {
    const c = s.checks || {};
    const cit = c.citations || {};
    const sec = h('section', {}, h('h2', {}, 'Results'));
    if (c.agent_summary) sec.append(h('p', {}, c.agent_summary));
    if (s.table_md) sec.append(mdTable(s.table_md));
    if (s.theory) sec.append(theoryFolded(s.theory));
    if (s.figures && s.figures.length) sec.append(h('div', {class: 'figs'}, s.figures.map(f => h('img', {src: `/p/${pid}/figure/${encodeURIComponent(f)}`, alt: 'Result figure ' + f.replace(/[_.]/g, ' '), loading: 'lazy'}))));
    sec.append(h('h2', {class: 'gap'}, 'Checks'), h('ul', {class: 'checks'},
      h('li', {class: c.pdf ? '' : 'bad'}, c.pdf ? `Paper built${c.pages ? ` (${c.pages} pages)` : ''}` : 'Paper did not build'),
      h('li', {class: (c.systems || []).length >= 2 ? '' : 'bad'}, `${c.runs_ok || 0} runs logged across ${(c.systems || []).length} systems, ${c.seeds || 0} seeds each or more`),
      h('li', {class: cit.ok ? '' : 'bad'}, `${cit.cited_verified || 0} of ${cit.cited || 0} cited references verified against arXiv, Crossref, DataCite or OpenAlex`),
      h('li', {class: c.ready ? '' : 'bad'}, c.ready ? 'Readiness check passed' : 'Readiness check failed'),
      (c.unsupported_numbers || []).length ? h('li', {class: 'bad'}, 'Numbers in the text not found in any table or run: ' + c.unsupported_numbers.join('; ')) : null));
    if (!c.passed && (c.reasons || []).length) sec.append(h('p', {class: 'alert'}, 'Why it did not pass: ' + c.reasons.join('; ')));
    const acts = h('div', {class: 'actions'});
    if (s.has_pdf) acts.append(h('a', {class: 'btn', href: `/p/${pid}/paper.pdf`, target: '_blank', rel: 'noopener'}, 'Read the paper (PDF)'));
    if (s.repo_url) acts.append(h('a', {class: 'btn ghost', href: s.repo_url, target: '_blank', rel: 'noopener'}, 'Open the repository'));
    sec.append(acts);
    return sec;
  }

  function autoSummary(s) {                         // what Autopilot decided without asking, at the end of the study however it ended
    return (s.autopilot || []).length ? h('div', {class: 'auto-sum'}, h('h3', {}, 'Decided for you on Autopilot'), list(s.autopilot),
      h('p', {class: 'note'}, 'Each of these is recorded in the study’s repository (BRIEF.md, literature/novelty_gate.md, results/THEORY_CHECK.md). Change how much you are asked in ', h('a', {href: '/settings'}, 'Settings'), '.')) : null;
  }

  function outcome(s) {                             // the short version in the conversation; the Results panel has all of it
    const c = s.checks || {};
    return h('section', {}, h('h2', {}, c.passed ? 'The study finished and passed its checks' : 'The study finished without passing its checks'),
      c.agent_summary ? h('p', {}, c.agent_summary) : null, autoSummary(s),
      h('div', {class: 'actions'}, go('results', 'See the results', 'btn'), s.has_pdf ? go('paper', 'Read the paper') : null,
        (s.status === 'done' && !s.paper_id) ? go('publish', 'Submit for review') : null));
  }

  function publish(s) {                             // "publishing" is submitting to the venue: public at once, then reviewed
    const said = publishNote ? h('p', {class: 'note'}, publishNote) : null;
    if (s.paper_id) {
      const rv = s.review || {};
      return h('section', {}, h('h2', {}, 'Submitted'),
        s.paper_listed === false
          ? h('p', {}, 'Stored as ', h('span', {class: 'mono'}, s.paper_id), '. Papers from the demo agent are kept out of the public library on this server.')
          : h('p', {}, 'This paper is in the library as ', h('a', {href: `/papers/${s.paper_id}`, class: 'mono'}, s.paper_id), ', with its reviews and the decision.'),
        rv.label ? h('p', {class: 'rv-status rv-' + rv.status}, rv.label) : null, said,
        h('div', {class: 'actions'}, go('reviews', 'See the reviews', 'btn'),
          s.paper_listed === false ? null : h('a', {class: 'btn ghost', href: `/papers/${s.paper_id}`}, 'Open the library page')));
    }
    const box = h('input', {type: 'checkbox', id: 'pubrepo'});        // off unless the owner ticks it: a repository is never made public by default
    const btn = h('button', {class: 'btn', type: 'button', onclick: async () => {
      btn.disabled = true;
      const r = await post('/publish', {make_repo_public: box.checked});
      if (r && r.body && r.body.repo_note) publishNote = r.body.repo_note;
      if (!r.ok) { problem(btn, r.body.error || 'Could not submit.'); btn.disabled = false; return; }
      signature = ''; tick(); show('reviews');
    }}, 'Submit for review');
    return h('section', {}, h('h2', {}, 'Submit for review'),
      h('p', {}, 'Submitting puts the paper in the public library under your name, with its results, references and a snapshot of the code, and sends it to review: a panel of AI reviewers, one per model family, and an area chair. The reviews and the decision are public next to the paper. If the first round does not accept it, you write the direction for one revision.'),
      s.repo_url ? h('label', {class: 'check'}, box, h('span', {}, 'Also make the GitHub repository public, so the code link in the library works for everyone')) : null,
      h('div', {class: 'actions'}, btn));
  }

  // ------------------------------------------------------------------ rv: the paper at the venue (the Reviews panel)
  function reviewDecision(rv) {
    const d = rv.decision;
    if (!d) return null;
    const word = {accept: 'accepted', revise: 'revision requested', reject: 'rejected'}[d.decision] || d.decision;
    return h('div', {class: 'rv-decision rv-' + d.decision},
      h('p', {class: 'rv-outcome'}, `Round ${d.round}: ${word}`),
      h('p', {}, `Mean overall score ${Number(d.mean_overall).toFixed(2)} of 10 from ${d.n_reviews} review${d.n_reviews === 1 ? '' : 's'}; ${d.thresholds.accept} is needed to accept.`),
      h('ul', {class: 'rv-reasons'}, (d.reasons || []).map(x => h('li', {}, x))));
  }

  function reviewList(rv) {                         // one line per reviewer and the chair; the public page has every word
    const kids = (rv.reviews || []).map((r, i) => h('li', {},
      h('strong', {}, `Reviewer ${i + 1}: ${r.label}. `), `Overall ${r.overall} of 10, ${r.recommendation}; number check: ${r.number_check}` +
        (r.reproduction ? `; reproduction: ${r.reproduction.replace('_', ' ')}.` : '.'),
      (r.required_changes || []).length ? h('ul', {}, r.required_changes.map(x => h('li', {class: 'rv-text'}, x))) : null));
    if (rv.meta_review) kids.push(h('li', {}, h('strong', {}, `Area chair (${rv.meta_review.label}): ${rv.meta_review.recommendation}. `),
      h('span', {class: 'rv-text'}, rv.meta_review.text)));
    return kids.length ? h('ul', {class: 'rv-list'}, kids) : null;
  }

  function directionForm(s) {                       // the owner's own words, or nothing: there is no default and no suggestion
    const lim = s.review.direction_limits;
    const e = s.estimate || {total: s.est_credits};
    const area = h('textarea', {class: 'plain', id: 'rv-direction', rows: 8, maxlength: lim.max, 'aria-describedby': 'rv-direction-help rv-direction-count'});
    const count = h('span', {class: 'rv-count', id: 'rv-direction-count'}, `0 of ${lim.max} characters; at least ${lim.min}`);
    const send = h('button', {class: 'btn', type: 'button', disabled: true, onclick: async () => {
      const text = area.value.trim();
      if (text.length < lim.min) return;
      if (!confirm('Send this direction? The author will carry it out, and the paper will be reviewed one last time.')) return;
      send.disabled = true;
      const r = await post('/direction', {direction: text}).catch(() => ({ok: false, body: {}}));
      if (!r.ok) { problem(send, r.body.error || 'The direction could not be sent. Try again.'); send.disabled = false; return; }
      reviewsKey = ''; signature = ''; tick(); show('conversation');
    }}, 'Send direction and revise');
    area.addEventListener('input', () => {
      const n = area.value.trim().length;
      count.textContent = `${n} of ${lim.max} characters` + (n < lim.min ? `; at least ${lim.min}` : '');
      send.disabled = n < lim.min;
    });
    const withdraw = h('button', {class: 'btn ghost', type: 'button', onclick: async () => {
      if (!confirm('Withdraw this paper? It stays public with its reviews, marked as withdrawn, and cannot be revised afterwards.')) return;
      withdraw.disabled = true;
      const r = await post('/withdraw').catch(() => ({ok: false, body: {}}));
      if (!r.ok) { problem(withdraw, r.body.error || 'The paper could not be withdrawn. Try again.'); withdraw.disabled = false; return; }
      reviewsKey = ''; signature = ''; tick();
    }}, 'Withdraw the paper');
    return h('section', {class: 'card rv-form'}, h('h2', {}, h('label', {for: 'rv-direction'}, 'Your direction to the author')),
      h('p', {class: 'note', id: 'rv-direction-help'}, 'Say what to do about the reviews: run more tests, reframe, pivot. The author will do exactly what you write here and nothing else: it does not choose its own answer to the reviewers, and a point you do not mention stays as it is. Your direction is published with the reviews, under your name. '
        + `The revision is a run like the study: ${e.total} credits are held and you are charged for what it uses. Then the paper is reviewed one last time.`),
      area, count, h('div', {class: 'actions'}, send, withdraw));
  }

  function reviews(s) {                             // built once per state of the review, so a poll never wipes what is being typed
    const rv = s.review;
    const key = rv ? [s.status, s.paper_id, rv.status, rv.round, rv.version, rv.in_progress, rv.error, rv.waiting_for_direction, rv.can_start_review,
      (rv.reviews || []).length, s.paper_listed].join('|') : 'none|' + s.status;
    $('tab-reviews').toggleAttribute('data-attention', !!(rv && rv.waiting_for_direction));
    if (key === reviewsKey) return;
    reviewsKey = key;
    if (!rv) {
      $('reviews-body').replaceChildren(empty(s.status === 'done' ? 'No reviews yet. The paper is reviewed after you submit it.' : 'No reviews yet.'));
      return;
    }
    const sec = h('section', {class: 'rv-study'}, h('h2', {}, 'Review'), h('p', {class: 'rv-status rv-' + rv.status}, rv.label));
    sec.append(s.paper_listed === false
      ? h('p', {class: 'note'}, 'Stored as ', h('span', {class: 'mono'}, s.paper_id), '. Papers from the demo agent are kept out of the public library on this server.')
      : h('p', {}, 'The paper is public as ', h('a', {href: `/papers/${s.paper_id}`, class: 'mono'}, s.paper_id), ', with every review, the decision and your direction. ',
          h('a', {href: `/papers/${s.paper_id}#reviews`}, 'Read the reviews in full')));
    if (rv.in_progress) sec.append(h('p', {class: 'working'}, `Round ${rv.round}: the panel is reading the paper`));
    if (rv.status === 'revising') sec.append(h('p', {class: 'working'}, 'The author is carrying out your direction'));
    if (rv.error) sec.append(h('p', {class: 'alert', role: 'alert'}, rv.error));
    const kids = [sec];
    const d = reviewDecision(rv), list_ = reviewList(rv);
    if (d) sec.append(d);
    if (list_) sec.append(list_);
    if (rv.can_start_review) {
      const again = h('button', {class: 'btn', type: 'button', onclick: async () => {
        again.disabled = true;
        const r = await post('/review').catch(() => ({ok: false, body: {}}));
        if (!r.ok) { problem(again, r.body.error || 'The review could not be started. Try again.'); again.disabled = false; return; }
        reviewsKey = ''; signature = ''; tick();
      }}, 'Start the review round');
      sec.append(h('div', {class: 'actions'}, again));
    }
    if (rv.waiting_for_direction) kids.push(directionForm(s));
    $('reviews-body').replaceChildren(...kids);
  }

  function paper(s) {                               // built once per state, so the embedded PDF is not reloaded by every poll
    const key = [s.has_pdf, s.paper_id, s.paper_listed].join('|');
    if (key === paperKey) return;
    paperKey = key;
    if (!s.has_pdf) { $('paper-body').replaceChildren(empty('The paper is written after the experiments. It appears here once it has been built.')); return; }
    const pdf = `/p/${pid}/paper.pdf`;
    $('paper-body').replaceChildren(h('section', {}, h('h2', {}, 'Paper'),
      h('div', {class: 'actions'}, h('a', {class: 'btn', href: pdf, target: '_blank', rel: 'noopener'}, 'Open the PDF in a new tab'),
        (s.paper_id && s.paper_listed !== false) ? h('a', {class: 'btn ghost', href: `/papers/${s.paper_id}`}, 'Open the library page') : null),
      h('iframe', {class: 'pdf', src: pdf, title: 'The paper (PDF)', loading: 'lazy'})));
  }

  function setup(s) {                               // the seed, the answers and the brief; the brief can be changed until it is approved
    const kids = [h('section', {}, h('h2', {}, 'Seed'), h('p', {class: 'seed-text'}, s.seed))];
    const a = answered(s);
    if (a && s.status !== 'awaiting_answers') kids.push(h('section', {}, h('h2', {}, 'Your answers'), a));
    if (s.status === 'briefing') kids.push(working('Writing the research brief'));
    else if (s.brief) kids.push(brief(s, false));
    else kids.push(empty('The brief is written after you answer the agent’s questions.'));
    $('setup-body').replaceChildren(...kids);
    $('reviseform').hidden = s.status !== 'awaiting_approval';
  }

  function render(s) {
    const kids = [], late = [];
    const st = s.status;
    const waiting = st === 'awaiting_approval' && !s.paper_id;
    if (st === 'clarifying') kids.push(working('Reading your seed and preparing a few questions'));
    if (st === 'awaiting_answers') kids.push(questions(s));
    else if (answered(s)) kids.push(h('div', {class: 'msg you'}, answered(s)));
    if (st === 'briefing') kids.push(working(s.brief ? 'Rewriting the research brief with your change' : 'Writing the research brief'));
    const nv = s.novelty;
    // the prior-work report sits above the brief once the study is past the gate, so it is read before approving
    if (nv && st !== 'awaiting_novelty' && st !== 'surveying' && st !== 'briefing' && st !== 'awaiting_answers') kids.push(noveltyFolded(nv));
    // the brief is the main thing until the run starts; after that it folds away above the activity log
    if (s.brief && st !== 'awaiting_answers' && st !== 'briefing') kids.push(waiting ? brief(s, true) : briefFolded(s));
    if (st === 'surveying') kids.push(working('Searching arXiv, Semantic Scholar, OpenAlex and OpenReview for work that already did this'));
    if (st === 'awaiting_novelty' && nv) kids.push(noveltyCard(s));
    if (st === 'queued' || st === 'running') {
      kids.push(h('section', {}, h('h2', {}, st === 'queued' ? 'Queued' : (s.paper_id ? 'The author is revising the paper' : 'The agent is working')),
        s.paper_id ? h('p', {}, 'It is carrying out your direction, and nothing else. When it has finished and the checks pass, the paper is reviewed one last time.') : null,
        h('p', {class: 'working'}, st === 'queued' ? 'Waiting for a free machine' : 'You can close this page. The study keeps running and every step is committed to the repository'),
        h('div', {class: 'actions'},
          s.repo_url ? h('a', {class: 'btn ghost', href: s.repo_url, target: '_blank', rel: 'noopener'}, 'Open the repository') : null,
          h('button', {class: 'btn ghost', type: 'button', onclick: async () => { if (confirm('Stop this study?')) { await post('/cancel'); signature = ''; tick(); } }}, 'Stop the study'))));
    }
    // below the activity log: how the run ended
    if (s.error && (st === 'failed' || st === 'cancelled') && !s.paper_id) late.push(h('section', {}, h('h2', {}, st === 'cancelled' ? 'Stopped' : 'The study did not finish'), h('p', {class: 'alert', role: 'alert'}, s.error)));
    if (st === 'awaiting_theory' && s.theory) late.push(theoryCard(s));
    else if (s.theory && !s.checks) late.push(theoryFolded(s.theory));
    if (s.checks) late.push(outcome(s));
    else if ((st === 'failed' || st === 'cancelled') && (s.autopilot || []).length) late.push(h('section', {}, autoSummary(s)));
    if (s.brief && (st === 'failed' || st === 'cancelled') && !s.paper_id && !(nv && nv.blocks)) late.push(h('section', {}, approval(s)));
    if (s.paper_id) {
      const rv = s.review || {};
      late.push(h('section', {}, h('h2', {}, 'Review'),
        h('p', {}, s.paper_listed === false ? 'Submitted, and kept out of the public library on this server: ' : 'Submitted to the library as ',
          s.paper_listed === false ? h('span', {class: 'mono'}, s.paper_id) : h('a', {href: `/papers/${s.paper_id}`, class: 'mono'}, s.paper_id), '.'),
        rv.label ? h('p', {class: 'rv-status rv-' + rv.status}, rv.label) : null,
        rv.error ? h('p', {class: 'alert', role: 'alert'}, rv.error) : null,
        rv.waiting_for_direction ? h('p', {}, 'The paper was not accepted in this round. Read the reviews, then write your direction for the revision, or withdraw the paper.') : null,
        h('div', {class: 'actions'}, go('reviews', rv.waiting_for_direction ? 'Read the reviews and write your direction' : 'See the reviews', rv.waiting_for_direction ? 'btn' : 'btn ghost'))));
    }
    dyn.replaceChildren(...kids);
    dynLate.replaceChildren(...late);
    // the panels beside the conversation
    $('results-body').replaceChildren(s.checks ? results(s) : s.theory ? theoryFolded(s.theory) : empty('No results yet. They appear here when the experiments have run.'));
    $('publish-body').replaceChildren((st === 'done' || s.paper_id) ? publish(s) : empty('A study can be published once it has finished and passed its checks.'));
    paper(s);
    setup(s);
    reviews(s);
  }

  function head(s) {                                // the title, the status badge and this study's line in the sidebar
    const rv = s.review;                            // once submitted, the badge says where the paper stands at the venue
    const venue = !rv ? null : (s.status === 'queued' || s.status === 'running') ? ['Revising', 'working']
      : rv.waiting_for_direction ? ['Waiting for your direction', 'you'] : rv.in_progress ? ['Under review', 'working']
      : {accepted: ['Accepted', 'done'], rejected_final: ['Rejected', 'failed'], withdrawn: ['Withdrawn', 'failed'], submitted: ['Awaiting review', '']}[rv.status];
    const [label, kind] = venue || (s.paper_id ? ['Submitted', 'done'] : (STATUS[s.status] || [s.status, '']));
    const badge = $('ws-status');
    if (badge.textContent !== label) badge.textContent = label;
    badge.dataset.kind = kind;
    if (s.title) {
      document.title = s.title;
      $('ws-title').textContent = s.title;
    }
    const mine = document.querySelector('.side-list a[aria-current="page"]');
    if (mine) {                                     // the sidebar was drawn when the page loaded: keep this study's line current
      if (s.title) { mine.querySelector('.t').textContent = s.title; mine.title = s.title; }
      const dot = mine.querySelector('.dot'), want = {working: 'busy', you: 'waiting'}[kind] || '';
      if (dot && !dot.classList.contains(want || 'none')) dot.remove();
      if (want && !mine.querySelector('.dot')) {
        mine.append(h('span', {class: 'dot ' + want, title: want === 'busy' ? 'The agent is working' : 'Waiting for you'},
          h('span', {class: 'sr'}, want === 'busy' ? ', the agent is working' : ', waiting for you')));
      }
    }
  }

  function appendEvents(events, status) {
    if (events.length && !logBox) {
      logBox = h('div', {class: 'log', role: 'log', 'aria-label': 'Activity log', tabindex: '0'});
      logFold = h('details', {class: 'fold', ontoggle: () => { if (logFold.open) logBox.scrollTop = logBox.scrollHeight; }}, h('summary', {}, 'Activity'), logBox);
      logSec.append(logFold);
      logSec.hidden = false;
    }
    if (!logBox) return;
    if (status && status !== logFor) {              // open while the run is on or has stopped short; folded before it starts and once it is done
      logFor = status;
      logFold.open = ['queued', 'running', 'failed', 'cancelled'].includes(status);
    }
    const stick = logBox.scrollTop + logBox.clientHeight >= logBox.scrollHeight - 30;
    for (const e of events) {
      lastEvent = Math.max(lastEvent, e.id);
      const t = new Date(e.ts);
      const hhmm = isNaN(t) ? e.ts.slice(11, 16) : t.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false});
      logBox.append(h('div', {class: 'ev'}, h('span', {class: 'ts'}, hhmm), h('span', {class: e.kind}, e.message)));
    }
    if (stick) logBox.scrollTop = logBox.scrollHeight;
  }

  async function tick() {
    clearTimeout(timer);
    let s;
    try {
      const r = await fetch(`/api/projects/${pid}?after=${lastEvent}`, {headers: {Accept: 'application/json'}});
      if (r.status === 401) { location.href = '/login'; return; }
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      s = await r.json();
    } catch (e) { timer = setTimeout(tick, 5000); return; }
    for (const li of rail.children) {
      const stn = (s.stations || []).find(x => x.id === li.dataset.station);
      li.className = stn ? stn.state : '';
      if (stn && stn.state === 'active') {
        li.setAttribute('aria-current', 'step');
        if (rail.scrollWidth > rail.clientWidth) rail.scrollLeft = Math.max(0, li.offsetLeft - rail.offsetLeft - rail.clientWidth / 2 + li.clientWidth / 2);
      } else li.removeAttribute('aria-current');
    }
    head(s);
    const rv = s.review || {}, nv = s.novelty || {}, th = s.theory || {};
    const sig = [nv.rounds, nv.verdict, nv.action, nv.hold, th.rounds, th.verdict, th.action, th.hold, (s.autopilot || []).length, s.status, s.paper_id, s.error, s.has_pdf, (s.table_md || '').length, (s.figures || []).length, JSON.stringify(s.brief || '').length,
      JSON.stringify(s.answers || '').length, !!s.checks, s.balance,
      rv.status, rv.round, rv.version, rv.in_progress, rv.error, rv.waiting_for_direction, rv.can_start_review, (rv.reviews || []).length].join('|');
    if (sig !== signature) { signature = sig; render(s); }
    appendEvents(s.events || [], s.status);
    timer = setTimeout(tick, (ACTIVE.includes(s.status) || rv.in_progress) ? 2500 : 15000);
  }

  // ------------------------------------------------------------------ changing the setup before approval
  const revise = $('reviseform');
  revise.addEventListener('submit', async (e) => {
    e.preventDefault();
    const note = $('revise-note'), btn = revise.querySelector('button');
    const text = note.value.trim();
    if (text.length < 5) { problem(btn, 'Say what should change.'); return; }
    btn.disabled = true;
    const r = await post('/brief/revise', {note: text}).catch(() => ({ok: false, body: {}}));
    btn.disabled = false;
    if (!r.ok) { problem(btn, r.body.error || 'The change could not be sent. Try again.'); return; }
    const said = revise.querySelector('.said');
    if (said) said.remove();
    note.value = '';
    signature = ''; tick();                         // the brief is rewritten; polling picks it up
  });

  // ------------------------------------------------------------------ chat about the study
  const chatBox = $('chat'), chatForm = $('chatform'), chatInput = $('chatbox'), chatNote = $('chatnote');
  const chatSend = chatForm.querySelector('button');
  const chatHint = chatNote.textContent;
  let chatMessages = [], chatBusy = false;
  const touch = window.matchMedia('(pointer: coarse)').matches;
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const toEnd = () => window.scrollTo({top: document.documentElement.scrollHeight, behavior: calm ? 'auto' : 'smooth'});
  const fit = () => chatInput.dispatchEvent(new Event('input'));
  const tell = (text, bad) => { chatNote.textContent = text || chatHint; chatNote.classList.toggle('bad', !!bad); };

  function drawChat(pending) {                      // message text goes in as text nodes and stays selectable
    chatBox.replaceChildren(...chatMessages.map(m => h('div', {class: 'm ' + (m.role === 'user' ? 'user' : 'assistant'), role: 'group',
      'aria-label': m.role === 'user' ? 'You' : 'Assistant'}, m.text)));
    if (pending) chatBox.append(h('div', {class: 'm assistant working', role: 'status'}, 'Reading the study'));
    chatBox.hidden = !chatBox.children.length;
  }

  async function loadChat() {
    const r = await fetch(`/api/projects/${pid}/chat`, {headers: {Accept: 'application/json'}});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return (await r.json()).messages || [];
  }

  async function awaitAnswer(known) {               // someone already asked (another tab, a reload): wait for that answer
    for (let i = 0; i < 100; i++) {
      await new Promise(done => setTimeout(done, 3000));
      let msgs;
      try { msgs = await loadChat(); } catch (e) { continue; }
      if (msgs.length > known && msgs[msgs.length - 1].role === 'assistant') { chatMessages = msgs; return true; }
    }
    return false;
  }

  async function ask(text) {
    if (chatBusy || !text) return;
    chatBusy = true; chatSend.disabled = true;
    tell('');
    const before = chatMessages;
    chatMessages = before.concat([{role: 'user', text}]);
    chatInput.value = ''; fit();
    drawChat(true); toEnd();
    let r;
    try { r = await post('/chat', {message: text}); } catch (e) { r = {ok: false, status: 0, body: {}}; }
    if (r.ok) {
      chatMessages = r.body.messages || chatMessages;
    } else if (r.status === 401) {
      location.href = '/login'; return;
    } else if (r.status === 409) {                  // the earlier question is still being answered; this one was not taken
      chatMessages = before;
      chatInput.value = text; fit();
      tell('The assistant is still answering your last question. Send this one when the answer arrives.');
      drawChat(true);
      await awaitAnswer(before.length);
      tell('');
    } else {
      chatMessages = before;
      chatInput.value = text; fit();
      tell(r.body.error || 'The question could not be sent. Try again.', true);
      if (r.status === 403) chatInput.disabled = true;
    }
    drawChat(false);
    chatBusy = false; chatSend.disabled = chatInput.disabled;
    if (r.ok) toEnd();
  }

  chatForm.addEventListener('submit', e => { e.preventDefault(); ask(chatInput.value.trim()); });
  chatInput.addEventListener('keydown', e => {      // Enter sends, Shift+Enter makes a new line; on a touch keyboard the button sends
    if (e.key !== 'Enter' || e.isComposing) return;
    if (e.metaKey || e.ctrlKey || (!e.shiftKey && !touch)) { e.preventDefault(); chatForm.requestSubmit(); }
  });
  loadChat().then(msgs => { chatMessages = msgs; drawChat(false); }).catch(() => {});

  tick();
})();
