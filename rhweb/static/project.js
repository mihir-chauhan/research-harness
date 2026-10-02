// Study page: polls the project state and renders the current step of the thread.
(function () {
  const thread = document.getElementById('thread');
  const pid = thread.dataset.pid;
  const dyn = document.getElementById('dyn');
  const dynLate = document.getElementById('dyn-late');
  const logSec = document.getElementById('logsec');
  const rail = document.getElementById('rail');
  let lastEvent = 0, signature = '', logBox = null, timer = null;
  const ACTIVE = ['clarifying', 'briefing', 'queued', 'running'];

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
    return h('div', {class: 'scroll-x'}, h('table', {},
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
      form.querySelector('button').disabled = true;
      const r = await post('/answers', {answers});
      if (!r.ok) { alert(r.body.error || 'Could not send the answers.'); form.querySelector('button').disabled = false; return; }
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
    form.append(h('button', {class: 'btn', type: 'submit'}, 'Send answers'));
    return h('section', {}, h('h2', {}, 'A few questions before the agent starts'),
      s.questions.understanding ? h('p', {}, s.questions.understanding) : null, form);
  }

  function briefFolded(s) {
    const inner = brief(s, false);
    inner.querySelector('h2').remove();
    inner.querySelector('h1').remove();
    const d = h('details', {}, h('summary', {}, 'Research brief: ' + s.brief.title));
    d.append(...inner.childNodes);
    return h('section', {}, d);
  }

  function brief(s, withStart) {
    const b = s.brief;
    const row = (t, v) => (v && v.length) ? [h('dt', {}, t), h('dd', {}, Array.isArray(v) ? list(v) : v)] : [];
    const sec = h('section', {}, h('h2', {}, 'Research brief'), h('h1', {}, b.title),
      h('dl', {class: 'brief'}, row('Question', b.question), row('Hypotheses', b.hypotheses), row('Method', b.method),
        row('Baselines', b.baselines), row('Tasks', b.tasks), row('Metrics', b.metrics), row('Ablations', b.ablations),
        row('Plan', b.plan), row('Out of scope', b.out_of_scope)));
    if (withStart) {
      const e = s.estimate || {total: s.est_credits, usd: s.est_credits / 100, agent_fee: 0, compute: 0, minutes: b.est_minutes};
      const enough = s.balance >= e.total;
      sec.append(h('p', {class: 'cost'}, `Estimated cost: ${e.total} credits ($${e.usd.toFixed(2)}): ${e.agent_fee} for the agent and ${e.compute} for about ${e.minutes} minutes of CPU. You have ${s.balance} credits. You are charged for what the run uses.`));
      const btn = h('button', {class: 'btn', type: 'button', disabled: !enough, onclick: async () => {
        btn.disabled = true;
        const r = await post('/start');
        if (!r.ok) { alert(r.body.error || 'Could not start the study.'); btn.disabled = false; return; }
        signature = ''; tick();
      }}, s.status === 'awaiting_approval' ? 'Approve and start the study' : 'Run the study again');
      sec.append(h('div', {class: 'actions'}, btn, enough ? null : h('a', {href: '/credits'}, 'Add credits to start')));
    }
    return sec;
  }

  function results(s) {
    const c = s.checks || {};
    const cit = c.citations || {};
    const sec = h('section', {}, h('h2', {}, 'Results'));
    if (c.agent_summary) sec.append(h('p', {}, c.agent_summary));
    if (s.table_md) sec.append(mdTable(s.table_md));
    if (s.figures && s.figures.length) sec.append(h('div', {class: 'figs'}, s.figures.map(f => h('img', {src: `/p/${pid}/figure/${encodeURIComponent(f)}`, alt: 'Result figure ' + f.replace(/[_.]/g, ' '), loading: 'lazy'}))));
    sec.append(h('h2', {style: 'margin-top:1.4rem'}, 'Checks'), h('ul', {class: 'checks'},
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

  function publish(s) {
    if (s.paper_id && s.paper_listed === false) {
      return h('section', {}, h('h2', {}, 'Published (not listed)'), h('p', {}, 'Stored as ', h('span', {class: 'mono'}, s.paper_id),
        '. Papers from the demo agent are kept out of the public library on this server.'));
    }
    if (s.paper_id) {
      return h('section', {}, h('h2', {}, 'Published'), h('p', {}, 'This paper is in the library as ', h('a', {href: `/papers/${s.paper_id}`, class: 'mono'}, s.paper_id), '.'),
        h('div', {class: 'actions'}, h('a', {class: 'btn', href: `/papers/${s.paper_id}`}, 'Open the library page')));
    }
    const box = h('input', {type: 'checkbox', id: 'pubrepo', checked: !!s.repo_url});
    const btn = h('button', {class: 'btn', type: 'button', onclick: async () => {
      btn.disabled = true;
      const r = await post('/publish', {make_repo_public: box.checked});
      if (r && r.body && r.body.repo_note) alert(r.body.repo_note);
      if (!r.ok) { alert(r.body.error || 'Could not publish.'); btn.disabled = false; return; }
      signature = ''; tick();
    }}, 'Publish to the library');
    return h('section', {}, h('h2', {}, 'Publish'),
      h('p', {}, 'Publishing adds the paper to the public library under your name, marked as AI-generated and not peer reviewed, with its results, references and a snapshot of the code. Other people and other AI agents can read and build on it.'),
      s.repo_url ? h('label', {style: 'font-weight:400;display:flex;gap:0.6rem;align-items:flex-start'}, box, h('span', {}, 'Also make the GitHub repository public, so the code link in the library works for everyone')) : null,
      h('div', {class: 'actions'}, btn));
  }

  function render(s) {
    const kids = [], late = [];
    const st = s.status;
    const started = ['queued', 'running', 'done'].includes(st) || !!s.paper_id;
    if (st === 'clarifying') kids.push(h('section', {}, h('p', {class: 'working'}, 'Reading your seed and preparing a few questions')));
    if (st === 'awaiting_answers') kids.push(questions(s));
    if (st === 'briefing') kids.push(h('section', {}, h('p', {class: 'working'}, 'Writing the research brief')));
    if (st === 'queued' || st === 'running') {
      kids.push(h('section', {}, h('h2', {}, st === 'queued' ? 'Queued' : 'The agent is working'),
        h('p', {class: 'working'}, st === 'queued' ? 'Waiting for a free machine' : 'You can close this page. The study keeps running and every step is committed to the repository'),
        h('div', {class: 'actions'},
          s.repo_url ? h('a', {class: 'btn ghost', href: s.repo_url, target: '_blank', rel: 'noopener'}, 'Open the repository') : null,
          h('button', {class: 'btn ghost', type: 'button', onclick: async () => { if (confirm('Stop this study?')) { await post('/cancel'); signature = ''; tick(); } }}, 'Stop the study'))));
    }
    if (s.error && (st === 'failed' || st === 'cancelled')) kids.push(h('section', {}, h('h2', {}, st === 'cancelled' ? 'Stopped' : 'The study did not finish'), h('p', {class: 'alert', role: 'alert'}, s.error)));
    if (s.checks) kids.push(results(s));
    if (st === 'done' || s.paper_id) kids.push(publish(s));
    // the brief is the main thing until the run starts; after that it folds away below the activity log
    if (s.brief && st !== 'awaiting_answers') (started ? late : kids).push(started ? briefFolded(s) : brief(s, ['awaiting_approval', 'failed', 'cancelled'].includes(st) && !s.paper_id));
    dyn.replaceChildren(...kids);
    dynLate.replaceChildren(...late);
  }

  function appendEvents(events) {
    if (!events.length) return;
    if (!logBox) {
      logBox = h('div', {class: 'log', role: 'log', 'aria-label': 'Activity log', tabindex: '0'});
      logSec.append(h('h2', {}, 'Activity'), logBox);
      logSec.hidden = false;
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
      s = await r.json();
    } catch (e) { timer = setTimeout(tick, 5000); return; }
    for (const li of rail.children) {
      const stn = (s.stations || []).find(x => x.id === li.dataset.station);
      li.className = stn ? stn.state : '';
      if (stn && stn.state === 'active') {
        li.setAttribute('aria-current', 'step');
        if (rail.scrollWidth > rail.clientWidth) rail.scrollLeft = Math.max(0, li.offsetLeft - rail.clientWidth / 2 + li.clientWidth / 2);
      } else li.removeAttribute('aria-current');
    }
    const sig = [s.status, s.paper_id, s.error, s.has_pdf, (s.table_md || '').length, (s.figures || []).length, !!s.brief, !!s.checks, s.balance].join('|');
    if (sig !== signature) { signature = sig; render(s); }
    appendEvents(s.events || []);
    if (s.title) document.title = s.title;
    timer = setTimeout(tick, ACTIVE.includes(s.status) ? 2500 : 15000);
  }
  tick();
})();
