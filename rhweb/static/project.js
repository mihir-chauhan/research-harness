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
  let askWhenReady = false, approveBtn = null, seenStatus = '';   // the cost is put to the owner as soon as the brief that has it is ready
  const ACTIVE = ['clarifying', 'briefing', 'queued', 'running'];
  const STATUS = {                                   // what the badge says, and who the study is waiting on
    clarifying: ['Preparing questions', 'working'], awaiting_answers: ['Waiting for your answers', 'you'],
    briefing: ['Writing the brief', 'working'], awaiting_approval: ['Waiting for your approval', 'you'],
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

  // ------------------------------------------------------------------ not enough credits: the cost, and two ways to pay
  const keep = {                                    // what was typed before leaving for the payment page, for the way back
    key: name => `stemma:${pid}:${name}`,
    set(name, value) { try { sessionStorage.setItem(this.key(name), JSON.stringify(value)); } catch (e) {} },
    get(name) { try { return JSON.parse(sessionStorage.getItem(this.key(name)) || 'null'); } catch (e) { return null; } },
    drop(name) { try { sessionStorage.removeItem(this.key(name)); } catch (e) {} },
  };

  // `needed` and `balance` in credits; `pay` is the study's cost as a card payment, when cards are on (the server says).
  // `before` keeps what the person has typed: a card whose bank wants its own page may leave this one and come back.
  // Both buttons open the "Add credits" window (static/credits.js) over the page; when the money has arrived the study
  // goes on by itself (`carryOn`).
  function paywall(s, needed, balance, before) {
    const pay = s.pay;
    const usd = n => '$' + (n / 100).toFixed(2);
    const cards = !!(pay && window.stemmaCredits);
    const opened = extra => () => window.stemmaCredits.open(Object.assign({
      before: () => { if (before) before(); keep.set('paying', true); },
      onPaid: () => { keep.drop('paying'); carryOn(); },
    }, extra));
    return h('div', {class: 'paywall', role: 'status'},
      h('p', {class: 'pw-cost'}, 'This study costs ', h('span', {class: 'mono'}, String(needed)), ` credits (${usd(needed)}). You have `, h('span', {class: 'mono'}, String(balance)), '.'),
      h('p', {class: 'note'}, cards
        ? (pay.extra ? `Add credits, or pay for this study alone. Card payments start at $${pay.usd}: the ${pay.extra} credits the study does not use stay in your balance.`
                     : 'Add credits, or pay for this study alone. It starts as soon as the payment arrives.')
        : 'Add credits to start it.'),
      h('div', {class: 'actions'},
        cards ? h('button', {class: 'btn', type: 'button', onclick: opened({})}, 'Add credits') : h('a', {class: 'btn', href: '/credits'}, 'Add credits'),
        cards ? h('button', {class: 'btn ghost', type: 'button', onclick: opened({project: pid, cents: pay.credits, credits: pay.cost, extra: pay.extra})}, `Pay $${pay.usd} for this study`) : null));
  }

  // ------------------------------------------------------------------ the cost, confirmed before anything is held
  // Nothing is held until the owner presses Confirm here; the server refuses a start that does not carry the credits
  // confirmed (`confirm_credits`). Resolves true for Confirm; Cancel, Escape and the close button resolve false.
  const HOLD_NOTE = "We'll place a hold on your credits and return any that go unused.";
  const USAGE_NOTE = "You pay for what the study really uses: its compute time and the model's work. If it needs more than the estimate, the rest comes from your balance; if your credits run out it stops, and it continues from there when you add credits and run it again.";
  function confirmHold(credits, balance, opts) {
    opts = opts || {};
    return new Promise(done => {
      let answered = false;
      const finish = yes => { if (answered) return; answered = true; if (dlg.open) dlg.close(); dlg.remove(); done(yes); };
      const yes = h('button', {class: 'btn', type: 'button', onclick: () => finish(true)}, opts.confirm || 'Confirm');
      const no = h('button', {class: 'btn ghost', type: 'button', onclick: () => finish(false)}, 'Cancel');
      const dlg = h('dialog', {class: 'addc hold', 'aria-labelledby': 'hold-title', 'aria-describedby': 'hold-text'},
        h('div', {class: 'addc-head'}, h('h2', {id: 'hold-title'}, opts.title || 'Confirm the cost'),
          h('button', {class: 'addc-x', type: 'button', 'aria-label': 'Cancel', onclick: () => finish(false)}, '×')),
        h('div', {class: 'addc-body'},
          opts.lead ? h('p', {}, opts.lead) : null,
          h('p', {id: 'hold-text', class: 'hold-cost'}, 'The estimated cost is ', h('strong', {class: 'mono'}, String(credits)), ' credits. ', opts.note || HOLD_NOTE),
          h('p', {class: 'hold-usage'}, opts.usage || USAGE_NOTE),
          h('p', {class: 'addc-bal'}, 'You have ', h('strong', {}, String(balance)), ' credits. Cancel leaves them untouched, and nothing starts.'),
          h('div', {class: 'actions'}, yes, no)));
      dlg.addEventListener('cancel', e => { e.preventDefault(); finish(false); });     // Escape
      document.body.append(dlg);
      dlg.showModal();
      yes.focus();
    });
  }

  // the owner is asked to confirm the estimate; only then is the run started (and the estimate held)
  async function startRun(s, btn) {
    const credits = s.confirm ? s.confirm.credits : s.est_credits;
    if (btn) btn.disabled = true;
    const yes = await confirmHold(credits, s.balance, {note: s.confirm && s.confirm.note});
    if (!yes) {
      if (btn && btn.isConnected) { btn.disabled = false; problem(btn, 'Not started. Nothing was held, and your credits are untouched.'); }
      return;
    }
    const r = await post('/start', {confirm_credits: credits});
    if (r.status === 401) { location.href = (r.body && r.body.login) || '/login'; return; }      // GitHub refused the sign-in: sign in again
    if (r.status === 402) { signature = ''; tick(); return; }       // the balance fell meanwhile: the page draws the cost and the ways to pay
    if (!r.ok) {
      signature = ''; await tick();                 // (the estimate may have changed: the page shows the one that stands)
      const b = approveBtn && approveBtn.isConnected ? approveBtn : btn;
      if (b && b.isConnected) problem(b, r.body.error || 'Could not start the study.');
      return;
    }
    signature = ''; tick();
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
      const btn = form.querySelector('button[type="submit"]');
      btn.disabled = true;
      const r = await post('/answers', {answers});
      if (r.status === 402) { keep.set('answers', collect()); signature = ''; tick(); btn.disabled = false; return; }   // the page draws the cost and the ways to pay
      if (!r.ok) { problem(btn, r.body.error || 'Could not send the answers.'); btn.disabled = false; return; }
      keep.drop('answers');
      askWhenReady = true;                          // the estimate comes with the brief: it is put to the owner then
      signature = ''; tick();
    }});
    const collect = () => {                         // everything in the form as it stands, so a trip to the payment page loses nothing
      const out = {picked: {}, typed: {}, notes: form.querySelector('[name="notes"]').value};
      for (const q of s.questions.questions) {
        const picked = form.querySelector(`[name="${q.id}"]:checked`);
        if (picked) out.picked[q.id] = picked.value;
        out.typed[q.id] = form.querySelector(`[name="${q.id}_text"]`).value;
      }
      return out;
    };
    for (const q of s.questions.questions) {
      form.append(h('fieldset', {class: 'q'},
        h('legend', {}, q.question),
        q.why ? h('p', {class: 'why'}, q.why) : null,
        h('div', {class: 'opts'}, (q.options || []).map(o => h('label', {}, h('input', {type: 'radio', name: q.id, value: o}), h('span', {}, o)))),
        h('input', {type: 'text', name: q.id + '_text', placeholder: 'Or write your own answer', 'aria-label': 'Your own answer to: ' + q.question})));
    }
    form.append(h('div', {class: 'q'}, h('label', {for: 'notes'}, 'Anything else worth knowing?'),
      h('textarea', {class: 'plain', id: 'notes', name: 'notes', rows: 3, placeholder: 'Constraints, prior results, a paper to compare against (optional)'})));
    const blocked = s.start_blocked && s.start_blocked.reason === 'credits' ? s.start_blocked : null;
    if (blocked) form.append(paywall(s, blocked.needed, blocked.balance, () => keep.set('answers', collect())));
    form.append(h('div', {class: 'actions'}, h('button', {class: 'btn', type: 'submit'}, 'Send answers')));
    const kept = keep.get('answers');
    if (kept) {                                     // back from adding credits: the form as it was left
      for (const q of s.questions.questions) {
        const radio = Array.from(form.querySelectorAll(`[name="${q.id}"]`)).find(x => x.value === (kept.picked || {})[q.id]);
        if (radio) radio.checked = true;
        form.querySelector(`[name="${q.id}_text"]`).value = (kept.typed || {})[q.id] || '';
      }
      form.querySelector('[name="notes"]').value = kept.notes || '';
    }
    return h('section', {class: 'card'}, h('h2', {}, 'A few questions before your study starts'),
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
    const e = s.estimate || {total: s.est_credits, usd: s.est_credits / 100, research_fee: 0, compute: 0, minutes: b.est_minutes};
    const blocked = s.start_blocked || (s.balance >= e.total ? null : {reason: 'credits', message: '', needed: e.total, balance: s.balance});   // the server says why a start would be refused
    const enough = !blocked;
    const btn = h('button', {class: 'btn', type: 'button', disabled: !enough, onclick: () => startRun(s, btn)},
      s.status === 'awaiting_approval' ? 'Approve and start the study' : 'Run the study again');
    approveBtn = btn;
    const held = s.confirm ? s.confirm.credits : e.total;
    return [
      s.status !== 'awaiting_approval' && s.status !== 'failed' && s.status !== 'cancelled' ? null : explorePicker(s),
      h('p', {class: 'cost'}, `Estimated cost: ${held} credits ($${(held / 100).toFixed(2)}): ${e.research_fee} for the model's work and ${e.compute} for about ${e.minutes} minutes of ${e.hardware_label || 'CPU'}. You have ${s.balance} credits${s.balances && e.study_class === 'gpu' ? `, ${s.balances.paid} of them purchased` : ''}. Nothing is held until you confirm; then the estimate is held and what the run does not use is returned. You pay for what it really uses: a longer run costs more, a shorter one less.`),
      blocked && blocked.reason === 'credits' ? paywall(s, blocked.needed === undefined ? e.total : blocked.needed, blocked.balance === undefined ? s.balance : blocked.balance)
        : blocked && blocked.message ? h('p', {class: 'alert', role: 'status'}, blocked.message) : null,
      h('div', {class: 'actions'}, blocked && blocked.reason === 'github_login' ? h('a', {class: 'btn', href: blocked.login || '/login'}, 'Sign in with GitHub again') : btn,
        s.status === 'awaiting_approval' ? h('button', {class: 'btn ghost', type: 'button', onclick: () => { show('setup'); $('revise-note').focus(); }}, 'Change the setup') : null),
    ];
  }

  // how widely the study explores (rhweb/swarm.py: LEVELS): each level with its own estimate; choosing one makes the
  // estimate again on the server, and that is the number the owner then confirms
  function explorePicker(s) {
    const x = s.explore;
    if (!x || !(x.levels || []).length) return null;
    const box = h('fieldset', {class: 'explore'}, h('legend', {}, 'How widely should it explore?'));
    for (const lv of x.levels) {
      const id = 'explore-' + lv.key;
      const input = h('input', {type: 'radio', name: 'explore', id, value: lv.key, checked: lv.key === x.level, disabled: !lv.available && lv.key !== x.level,
        onchange: async () => {
          box.querySelectorAll('input').forEach(i => { i.disabled = true; });
          const r = await post('/explore', {level: lv.key});
          const ex = document.getElementById('explore');
          if (r.ok && ex) ex.dataset.level = lv.key;          // the Exploration tab says what this level will show
          signature = ''; await tick();
          if (!r.ok) { const b = document.querySelector('fieldset.explore'); if (b) problem(b, r.body.error || 'Could not change the level.'); }
        }});
      box.append(h('label', {for: id, class: 'explore-row' + (lv.available ? '' : ' off')}, input,
        h('span', {class: 'explore-name'}, `${lv.label}: ${lv.credits} credits`),
        h('span', {class: 'explore-what'}, lv.available ? lv.what : `${lv.what} Not available: ${lv.reason}.`)));
    }
    if (x.halted) box.append(h('p', {class: 'note'}, 'Swarms are switched off on the site just now; Single pass still works.'));
    return box;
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
    if (withStart) sec.append(...approval(s).filter(Boolean));     // (append would write a null as the word)
    return sec;
  }

  function results(s) {
    const c = s.checks || {};
    const cit = c.citations || {};
    const sec = h('section', {}, h('h2', {}, 'Results'));
    if (c.run_summary) sec.append(h('p', {}, c.run_summary));
    if (s.table_md) sec.append(mdTable(s.table_md));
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

  function outcome(s) {                             // the short version in the conversation; the Results panel has all of it
    const c = s.checks || {};
    return h('section', {}, h('h2', {}, c.passed ? 'The study finished and passed its checks' : 'The study finished without passing its checks'),
      c.run_summary ? h('p', {}, c.run_summary) : null,
      h('div', {class: 'actions'}, go('results', 'See the results', 'btn'), s.has_pdf ? go('paper', 'Read the paper') : null,
        (s.status === 'done' && !s.paper_id) ? go('publish', 'Submit for review') : null));
  }

  function publish(s) {                             // "publishing" is submitting to the venue: public at once, then reviewed
    const said = publishNote ? h('p', {class: 'note'}, publishNote) : null;
    if (s.paper_id) {
      const rv = s.review || {};
      return h('section', {}, h('h2', {}, 'Submitted'),
        s.paper_listed === false
          ? h('p', {}, 'Stored as ', h('span', {class: 'mono'}, s.paper_id), '. Demo papers are kept out of the public library on this server.')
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
      h('p', {}, 'Submitting puts the paper in the public library under your name, with its results, references and a snapshot of the code, and sends it to review: a panel of independent reviewers and an area chair. The reviews are double blind: you see Reviewer 1, Reviewer 2 and so on. The reviews and the decision are public next to the paper. If the first round does not accept it, you decide how to continue and write the direction for one revision.'),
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
      h('strong', {}, `Reviewer ${r.slot || i + 1}. `), `Overall ${r.overall} of 10, ${r.recommendation}; number check: ${r.number_check}` +
        (r.reproduction ? `; reproduction: ${r.reproduction.replace('_', ' ')}.` : '.'),
      (r.required_changes || []).length ? h('ul', {}, r.required_changes.map(x => h('li', {class: 'rv-text'}, x))) : null));
    if (rv.meta_review) kids.push(h('li', {}, h('strong', {}, `Area chair: ${rv.meta_review.recommendation}. `),
      h('span', {class: 'rv-text'}, rv.meta_review.text)));
    return kids.length ? h('ul', {class: 'rv-list'}, kids) : null;
  }

  function directionForm(s) {                       // the author's own words, or nothing: there is no default and no suggestion
    const lim = s.review.direction_limits;
    const e = s.estimate || {total: s.est_credits};
    const area = h('textarea', {class: 'plain', id: 'rv-direction', rows: 8, maxlength: lim.max, 'aria-describedby': 'rv-direction-help rv-direction-count'});
    const count = h('span', {class: 'rv-count', id: 'rv-direction-count'}, `0 of ${lim.max} characters; at least ${lim.min}`);
    const send = h('button', {class: 'btn', type: 'button', disabled: true, onclick: async () => {
      const text = area.value.trim();
      if (text.length < lim.min) return;
      const credits = s.est_credits || 0;
      send.disabled = true;
      const yes = await confirmHold(credits, s.balance, {title: 'Send this direction?', confirm: 'Confirm and revise',
        lead: 'Your paper is revised as you direct, then reviewed one last time.'});
      if (!yes) { send.disabled = false; problem(send, 'Not sent. Nothing was held, and your credits are untouched.'); return; }
      const r = await post('/direction', {direction: text, confirm_credits: credits}).catch(() => ({ok: false, body: {}}));
      if (r.status === 401) { keep.set('direction', area.value); location.href = (r.body && r.body.login) || '/login'; return; }    // sign in with GitHub again; the text is kept
      if (r.status === 402) {                       // not the credits for the revision: its cost and the ways to pay, under the form
        const row = send.closest('.actions');
        if (row.nextElementSibling) row.nextElementSibling.remove();
        row.after(paywall(s, e.total, s.balance, () => keep.set('direction', area.value)));
        send.disabled = false; return;
      }
      if (!r.ok) { problem(send, r.body.error || 'The direction could not be sent. Try again.'); send.disabled = false; return; }
      keep.drop('direction');
      reviewsKey = ''; signature = ''; tick(); show('conversation');
    }}, 'Send direction and revise');
    const count_ = () => {
      const n = area.value.trim().length;
      count.textContent = `${n} of ${lim.max} characters` + (n < lim.min ? `; at least ${lim.min}` : '');
      send.disabled = n < lim.min;
    };
    area.addEventListener('input', count_);
    if (keep.get('direction')) { area.value = String(keep.get('direction')).slice(0, lim.max); count_(); }   // back from the payment page
    const withdraw = h('button', {class: 'btn ghost', type: 'button', onclick: async () => {
      if (!confirm('Withdraw this paper? It stays public with its reviews, marked as withdrawn, and cannot be revised afterwards.')) return;
      withdraw.disabled = true;
      const r = await post('/withdraw').catch(() => ({ok: false, body: {}}));
      if (!r.ok) { problem(withdraw, r.body.error || 'The paper could not be withdrawn. Try again.'); withdraw.disabled = false; return; }
      reviewsKey = ''; signature = ''; tick();
    }}, 'Withdraw the paper');
    return h('section', {class: 'card rv-form'}, h('h2', {}, h('label', {for: 'rv-direction'}, 'Your direction to continue')),
      h('p', {class: 'note', id: 'rv-direction-help'}, 'You are the author, and the next step is yours. Say what you will do about the reviews: run more tests, reframe, pivot. The revision carries out exactly what you write here and nothing else: a point you do not mention stays as it is. Your direction is published with the reviews as your response, under your name. '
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
      ? h('p', {class: 'note'}, 'Stored as ', h('span', {class: 'mono'}, s.paper_id), '. Demo papers are kept out of the public library on this server.')
      : h('p', {}, 'The paper is public as ', h('a', {href: `/papers/${s.paper_id}`, class: 'mono'}, s.paper_id), ', with every review, the decision and your direction. ',
          h('a', {href: `/papers/${s.paper_id}#reviews`}, 'Read the reviews in full')));
    if (rv.in_progress) sec.append(h('p', {class: 'working'}, `Round ${rv.round}: the panel is reading the paper`));
    if (rv.status === 'revising') sec.append(h('p', {class: 'working'}, 'Your revision is under way'));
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
    else kids.push(empty('The brief is written after you answer a few questions.'));
    $('setup-body').replaceChildren(...kids);
    $('reviseform').hidden = s.status !== 'awaiting_approval';
  }

  // where a waiting run stands: its number in line and how many run at once
  function queueLine(q) {
    if (!q || !q.position) return 'Waiting for a free place';
    const ahead = q.position - 1;
    const eta = q.eta_minutes ? ' It should start in about ' + (q.eta_minutes < 90 ? Math.max(1, Math.round(q.eta_minutes)) + ' minutes' : Math.round(q.eta_minutes / 60) + ' hours') + '.' : '';
    return (ahead ? 'Number ' + q.position + ' in line: ' + ahead + (ahead === 1 ? ' run is' : ' runs are') + ' ahead of yours. '
                  : 'Next in line. ') + 'The site runs ' + q.capacity + (q.capacity === 1 ? ' study' : ' studies') + ' at once, first come, first served.' + eta
           + ' You can close this page: the study starts by itself';
  }

  function render(s) {
    const kids = [], late = [];
    const st = s.status;
    const waiting = st === 'awaiting_approval' && !s.paper_id;
    if (st === 'clarifying') kids.push(working('Reading your seed and preparing a few questions'));
    if (st === 'awaiting_answers') kids.push(questions(s));
    else if (answered(s)) kids.push(h('div', {class: 'msg you'}, answered(s)));
    if (st === 'briefing') kids.push(working(s.brief ? 'Rewriting the research brief with your change' : 'Writing the research brief'));
    // the brief is the main thing until the run starts; after that it folds away above the activity log
    if (s.brief && st !== 'awaiting_answers' && st !== 'briefing') kids.push(waiting ? brief(s, true) : briefFolded(s));
    if (st === 'queued' || st === 'running') {
      kids.push(h('section', {}, h('h2', {}, st === 'queued' ? 'Queued' : (s.paper_id ? 'Your paper is being revised' : 'Your study is running')),
        s.paper_id ? h('p', {}, 'The revision carries out your direction, and nothing else. When it has finished and the checks pass, your paper is reviewed one last time.') : null,
        h('p', {class: 'working'}, st === 'queued' ? queueLine(s.queue) : 'You can close this page. The study keeps running and every step is committed to the repository'),
        h('div', {class: 'actions'},
          s.repo_url ? h('a', {class: 'btn ghost', href: s.repo_url, target: '_blank', rel: 'noopener'}, 'Open the repository') : null,
          h('button', {class: 'btn ghost', type: 'button', onclick: async () => { if (confirm('Stop this study?')) { await post('/cancel'); signature = ''; tick(); } }}, 'Stop the study'))));
    }
    // below the activity log: how the run ended
    if (s.error && (st === 'failed' || st === 'cancelled') && !s.paper_id) late.push(h('section', {}, h('h2', {}, st === 'cancelled' ? 'Stopped' : 'The study did not finish'), h('p', {class: 'alert', role: 'alert'}, s.error)));
    if (s.checks) late.push(outcome(s));
    if (s.brief && (st === 'failed' || st === 'cancelled') && !s.paper_id) late.push(h('section', {}, approval(s)));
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
    $('results-body').replaceChildren(s.checks ? results(s) : empty('No results yet. They appear here when the experiments have run.'));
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
        mine.append(h('span', {class: 'dot ' + want, title: want === 'busy' ? 'Running' : 'Waiting for you'},
          h('span', {class: 'sr'}, want === 'busy' ? ', running' : ', waiting for you')));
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
    const rv = s.review || {};
    const sig = [s.status, s.paper_id, s.error, s.has_pdf, (s.table_md || '').length, (s.figures || []).length, JSON.stringify(s.brief || '').length,
      JSON.stringify(s.answers || '').length, !!s.checks, s.balance, (s.start_blocked || {}).reason, (s.confirm || {}).credits, (s.pay || {}).usd, (s.queue || {}).position, (s.queue || {}).capacity,
      JSON.stringify(s.explore || null),
      rv.status, rv.round, rv.version, rv.in_progress, rv.error, rv.waiting_for_direction, rv.can_start_review, (rv.reviews || []).length].join('|');
    if (sig !== signature) { signature = sig; render(s); }
    appendEvents(s.events || [], s.status);
    if (!seenStatus && s.status === 'briefing') askWhenReady = true;      // (a reload while the brief was being written)
    seenStatus = s.status;
    if (askWhenReady && s.status === 'awaiting_approval' && s.confirm && !s.start_blocked && !s.paper_id && approveBtn && approveBtn.isConnected
        && !s.explore                                // with levels to choose from, the owner chooses first, then starts
        && !document.querySelector('dialog[open]')) {
      askWhenReady = false;
      startRun(s, approveBtn);
    } else if (s.status === 'awaiting_approval' || s.status === 'failed') askWhenReady = false;
    timer = setTimeout(tick, (ACTIVE.includes(s.status) || rv.in_progress) ? 2500 : 15000);
  }

  // ------------------------------------------------------------------ back from the payment page
  // Stripe sends the browser back to this page with ?paid=1&payment=<ours> or ?paid=0. The credits are added by the
  // processor's own message to the server, a moment before or after: the page asks until they are there, then the
  // study goes on by itself (the answers that were typed are sent, or the run is started).
  async function returned() {
    const q = new URLSearchParams(location.search);
    const paid = q.get('paid'), payment = q.get('payment') || '';
    if (paid === null) return;
    history.replaceState(null, '', location.pathname + location.hash);       // a reload does not say it twice
    const mine = keep.get('paying');
    keep.drop('paying');
    const note = h('p', {class: 'alert', role: 'status'});
    dyn.before(note);
    if (paid !== '1' || !/^[0-9a-f]{32}$/.test(payment)) {
      note.textContent = 'The payment was not completed. Nothing was charged.';
      return;
    }
    note.textContent = 'Thank you. Confirming your payment';
    note.classList.add('working');
    let st = {};
    for (let i = 0; i < 45; i++) {
      try { st = await (await fetch('/api/credits/payments/' + payment, {headers: {Accept: 'application/json'}})).json(); } catch (e) { st = {}; }
      if (st.error || (st.status && st.status !== 'open')) break;
      await new Promise(done => setTimeout(done, 2000));
    }
    note.classList.remove('working');
    if (st.status !== 'paid') {
      note.textContent = st.status === 'unfulfilled' ? 'Your payment was received, but the credits could not be added automatically. They will be added by hand; you do not need to pay again.'
        : (st.status === 'failed' || st.status === 'expired') ? 'The payment did not go through. Nothing was added, and nothing is owed.'
        : 'Your payment is not confirmed yet. The credits are added as soon as it is; then start the study from this page.';
      signature = ''; tick();
      return;
    }
    note.classList.add('ok');
    note.textContent = `Payment received. ${st.credits} credits were added.`;
    if (!mine) { signature = ''; tick(); return; }            // not the browser that left to pay: nothing starts by itself
    await carryOn(note);
  }

  // the credits are there: carry on with what the person was doing when they went to pay (the answers that were typed
  // are sent, or the run is started). A study still short of credits simply shows its cost again.
  async function carryOn(note) {
    if (!note) { note = h('p', {class: 'alert ok', role: 'status'}, 'Payment received.'); dyn.before(note); }
    let s, r = null;
    const q = await fetch(`/api/projects/${pid}`, {headers: {Accept: 'application/json'}}).catch(() => null);
    try { s = await q.json(); } catch (e) { signature = ''; tick(); return; }
    if (s.status === 'awaiting_answers' && keep.get('answers')) {
      const kept = keep.get('answers'), answers = {};
      for (const qn of (s.questions || {}).questions || []) {
        const v = ((kept.typed || {})[qn.id] || '').trim() || (kept.picked || {})[qn.id];
        if (v) answers[qn.id] = v;
      }
      if ((kept.notes || '').trim()) answers.notes = kept.notes.trim();
      r = await post('/answers', {answers}).catch(() => ({ok: false, body: {}}));
      if (r.ok) keep.drop('answers');
      if (r.ok) askWhenReady = true;               // its estimate is put to the owner when the brief is ready
    } else if (['awaiting_approval', 'failed', 'cancelled'].includes(s.status) && s.brief && !s.paper_id && !s.start_blocked) {
      note.textContent += ' Confirm the estimated cost to start your study.';
      signature = ''; await tick();
      if (!document.querySelector('dialog[open]'))  // (the page may have put the cost to the owner already)
        startRun(s, approveBtn && approveBtn.isConnected ? approveBtn : null);     // nothing is held until the owner confirms
      return;
    }
    if (r && r.ok) note.textContent += ' Your answers were sent.';
    else if (r && r.status !== 402) note.textContent += ' ' + (r.body.error || 'Start the study from this page.');
    else if (s.paper_id) { note.textContent += ' Send your direction to start the revision.'; show('reviews'); }
    signature = ''; tick();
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
    askWhenReady = true;                            // the rewritten brief has its own estimate: it is put to the owner then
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

  returned();
  tick();
})();
