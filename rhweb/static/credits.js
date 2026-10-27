// "Add credits": a window over the page with the balance, the amounts, a summary, the saved cards and Stripe's own
// card form (the Payment Element, in Stripe's frames: card numbers never reach this site). Used by the credits page and
// by a study that is short of credits. The server opens the payment (/api/credits/pay) and gives the credits only when
// Stripe says the money arrived; this window asks /api/credits/payments/<id> until it has. Server text goes in as text.
(function () {
  let stripeJs = null;
  const loadStripe = () => stripeJs || (stripeJs = new Promise((ok, bad) => {
    if (window.Stripe) { ok(window.Stripe); return; }
    const tag = document.createElement('script');
    tag.src = 'https://js.stripe.com/v3/';
    tag.onload = () => (window.Stripe ? ok(window.Stripe) : bad(new Error('no Stripe')));
    tag.onerror = () => { stripeJs = null; bad(new Error('Stripe could not be loaded')); };
    document.head.append(tag);
  }));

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
  const usd = c => '$' + (c / 100).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const num = n => Number(n).toLocaleString('en-US');
  const call = (url, body) => fetch(url, body === undefined ? {headers: {Accept: 'application/json'}}
    : {method: 'POST', headers: {'Content-Type': 'application/json', Accept: 'application/json'}, body: JSON.stringify(body)})
    .then(async r => ({ok: r.ok, status: r.status, body: await r.json().catch(() => ({}))}))
    .catch(() => ({ok: false, status: 0, body: {error: 'The site could not be reached. Nothing was charged.'}}));
  const wait = ms => new Promise(done => setTimeout(done, ms));

  // opts: {project, cents, credits, extra} for one study's cost; {} for credits. onPaid(state) after the money arrived;
  // before() just before the card is confirmed (a card that needs its bank's page may leave this one and come back).
  async function open(opts) {
    opts = opts || {};
    const study = !!opts.project;
    const title = h('h2', {id: 'addc-title'}, study ? 'Pay for this study' : 'Add credits');
    const close = h('button', {class: 'addc-x', type: 'button', 'aria-label': 'Close'}, '×');
    const body = h('div', {class: 'addc-body'}, h('p', {class: 'working'}, 'Loading'));
    const dlg = h('dialog', {class: 'addc', 'aria-labelledby': 'addc-title'}, h('div', {class: 'addc-head'}, title, close), body);
    let busy = false;
    close.addEventListener('click', () => { if (!busy) dlg.close(); });
    dlg.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
    dlg.addEventListener('close', () => dlg.remove());
    document.body.append(dlg);
    dlg.showModal();

    const w = await call('/api/credits/wallet');
    if (!w.ok || !w.body.open) {
      body.replaceChildren(h('p', {}, w.body.error || 'Card payments are not open yet.'));
      return;
    }
    const wal = w.body;
    let cents = study ? opts.cents : (wal.presets.includes(1000) ? 1000 : wal.presets[0]);
    let other = false;
    let method = wal.cards.length ? wal.cards[0].id : 'new';

    // ---- the amount
    const amount = h('div', {class: 'addc-amounts', role: 'radiogroup', 'aria-label': 'Amount'});
    const otherBox = h('input', {type: 'number', inputmode: 'decimal', min: String(wal.min_cents / 100), max: String(wal.max_cents / 100), step: '1',
                                 placeholder: String(wal.min_cents / 100), 'aria-label': 'Other amount in US dollars', id: 'addc-other'});
    const otherRow = h('label', {class: 'addc-other', hidden: true}, h('span', {}, '$'), otherBox);
    const otherHint = h('p', {class: 'note addc-hint', hidden: true}, `Minimum $${wal.min_cents / 100}, maximum $${num(wal.max_cents / 100)}.`);
    const chips = [];
    function chip(label, value) {
      const b = h('button', {type: 'button', class: 'addc-chip', role: 'radio', 'aria-checked': 'false'}, label);
      b.addEventListener('click', () => {
        other = value === null;
        if (!other) cents = value;
        otherRow.hidden = otherHint.hidden = !other;
        if (other) { otherBox.focus(); fromOther(); }
        draw();
      });
      chips.push([b, value]);
      return b;
    }
    if (!study) {
      wal.presets.forEach(c => amount.append(chip('$' + (c / 100), c)));
      amount.append(chip('Other', null));
    }
    function fromOther() {
      const v = Math.round(parseFloat(otherBox.value) * 100);
      cents = Number.isFinite(v) ? v : 0;
      draw();
    }
    otherBox.addEventListener('input', fromOther);

    // ---- the summary
    const sumCredits = h('dd', {}), sumTax = h('dd', {}), sumTotal = h('dd', {});
    const summary = h('dl', {class: 'addc-sum'},
      h('div', {}, h('dt', {}, 'Credits'), sumCredits),
      h('div', {}, h('dt', {}, 'Estimated tax'), sumTax),
      h('div', {class: 'total'}, h('dt', {}, 'Total due'), sumTotal));

    // ---- how to pay: a saved card, or a new one in Stripe's form (kept for next time)
    const pe = h('div', {class: 'addc-pe', id: 'addc-pe'});
    const peNote = h('p', {class: 'note'}, 'Your card is saved with Stripe for your next purchase. Card details never reach Stemma.');
    const newCard = h('div', {class: 'addc-new'}, pe, peNote);
    let pick = null;
    if (wal.cards.length) {
      pick = h('select', {id: 'addc-card', class: 'addc-select'},
        wal.cards.map(c => h('option', {value: c.id}, `${c.brand.charAt(0).toUpperCase() + c.brand.slice(1)} •••• ${c.last4}  (expires ${c.exp})`)),
        h('option', {value: 'new'}, 'Use a new card'));
      pick.addEventListener('change', () => {
        method = pick.value; draw();
        if (method === 'new' && !element) say('The card form could not be loaded. Check the connection and open this window again.', 'bad');
      });
    }
    const buy = h('button', {class: 'btn addc-buy', type: 'button'}, '');
    const said = h('p', {class: 'addc-said', role: 'status'});
    const say = (text, kind) => { said.textContent = text || ''; said.className = 'addc-said' + (kind ? ' ' + kind : ''); };

    body.replaceChildren(...[
      h('p', {class: 'addc-bal'}, 'Current balance: ', h('strong', {class: 'mono'}, num(wal.balance)), ' credits ', h('span', {class: 'note'}, `(${usd(wal.balance)})`)),
      study ? h('p', {class: 'addc-study'}, `This study costs ${num(opts.credits)} credits.` +
        (opts.extra ? ` Card payments start at ${usd(cents)}: the ${num(opts.extra)} credits it does not use stay in your balance.` : ' It starts as soon as the payment arrives.')) : null,
      study ? null : h('p', {class: 'addc-label'}, 'Amount'), study ? null : amount, otherRow, otherHint,
      summary,
      h('p', {class: 'addc-label'}, 'Payment method', wal.test_mode ? h('span', {class: 'stamp'}, 'Test mode') : null),
      pick ? h('label', {class: 'sr', for: 'addc-card'}, 'Payment method') : null, pick, newCard,
      wal.cards_error ? h('p', {class: 'note'}, wal.cards_error) : null,
      buy, said].filter(Boolean));

    const valid = () => Number.isInteger(cents) && (study || (cents >= wal.min_cents && cents <= wal.max_cents));
    let elements = null, stripe = null, element = null;
    function draw() {
      for (const [b, v] of chips) b.setAttribute('aria-checked', String(other ? v === null : v === cents));
      sumCredits.textContent = valid() ? `${num(cents)} credits` : '—';
      sumTax.textContent = usd(wal.tax_cents || 0);
      sumTotal.textContent = valid() ? usd(cents + (wal.tax_cents || 0)) : '—';
      buy.textContent = study ? `Pay ${usd(cents)} for this study` : (valid() ? `Buy ${usd(cents)} of credits` : 'Buy credits');
      buy.disabled = busy || !valid() || (method === 'new' && !element);
      newCard.hidden = method !== 'new';
      if (elements && valid()) elements.update({amount: cents});
    }
    draw();

    try {
      const Stripe = await loadStripe();
      stripe = Stripe(wal.publishable_key);
      const dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
      elements = stripe.elements({mode: 'payment', amount: valid() ? cents : wal.min_cents, currency: 'usd', setupFutureUsage: 'off_session',
        // money that takes days, or a page of its own, stays out (the server excludes the same: billing.EXCLUDED_METHODS)
        excludedPaymentMethodTypes: ['us_bank_account', 'cashapp', 'klarna', 'amazon_pay', 'affirm', 'afterpay_clearpay'],
        appearance: {theme: dark ? 'night' : 'stripe', variables: {colorPrimary: dark ? '#f2836d' : '#b32c14', borderRadius: '10px',
          colorBackground: dark ? '#181818' : '#ffffff', fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif'}}});
      element = elements.create('payment', {layout: 'tabs', wallets: {applePay: 'never', googlePay: 'never', link: 'never'}});
      element.mount(pe);
    } catch (e) {
      element = null;
      if (method === 'new') say('The card form could not be loaded. Check the connection and open this window again.', 'bad');
    }
    draw();

    buy.addEventListener('click', async () => {
      if (busy || !valid()) return;
      busy = true; draw(); say('');
      const fail = text => { busy = false; draw(); say(text, 'bad'); };
      if (method === 'new') {
        const sub = await elements.submit();
        if (sub.error) { fail(sub.error.message); return; }
      }
      const r = await call('/api/credits/pay', Object.assign(study ? {project: opts.project, cents} : {cents}, method === 'new' ? {} : {payment_method: method}));
      if (!r.ok) { fail(r.body.error || 'The payment could not be started. Nothing was charged.'); return; }
      const pay = r.body;
      if (pay.status === 'failed') { fail(pay.error || 'The card was declined. Nothing was charged.'); return; }
      if (opts.before) opts.before(pay.payment);
      const back = location.origin + location.pathname + '?paid=1&payment=' + pay.payment;
      if (method === 'new') {
        say('Paying', 'working');
        const res = await stripe.confirmPayment({elements, clientSecret: pay.client_secret, confirmParams: {return_url: back}, redirect: 'if_required'});
        if (res.error) { fail(res.error.message || 'The payment did not go through. Nothing was charged.'); return; }
      } else if (pay.status === 'requires_action') {
        if (!stripe) { fail('Your bank wants to confirm this payment, and its page could not be loaded. Reload and try again; nothing was charged yet.'); return; }
        say('Your bank wants to confirm the payment', 'working');
        const res = await stripe.handleNextAction({clientSecret: pay.client_secret});
        if (res.error) { fail(res.error.message || 'The payment was not confirmed. Nothing was charged.'); return; }
      }
      say('Confirming your payment', 'working');
      let st = {};
      for (let i = 0; i < 60; i++) {
        const q = await call('/api/credits/payments/' + pay.payment);
        st = q.body || {};
        if (st.status && st.status !== 'open') break;
        await wait(1500);
      }
      busy = false;
      if (st.status !== 'paid') {
        draw();
        say(st.status === 'unfulfilled' ? 'Your payment was received, but the credits could not be added automatically. They will be added by hand; you do not need to pay again.'
          : st.status === 'failed' ? 'The payment did not go through. Nothing was charged.'
          : 'The payment is not confirmed yet. Your credits are added as soon as it is: this page shows them then.', 'bad');
        return;
      }
      buy.disabled = true;
      say(`Payment received. ${num(st.credits)} credits were added.`, 'ok');
      if (opts.onPaid) opts.onPaid(st);
      setTimeout(() => { if (dlg.open) dlg.close(); }, 1400);
    });
  }

  window.stemmaCredits = {open};
  // the Pro plan: start it on Stripe's page, or cancel / resume it at the end of the paid month
  document.querySelectorAll('[data-pro]').forEach(b => b.addEventListener('click', async () => {
    const say = document.getElementById('pro-msg');
    b.disabled = true;
    const r = await call('/api/plan/' + b.dataset.pro, b.dataset.pro === 'cancel' ? {resume: b.dataset.resume === '1'} : {});
    if (r.ok && r.body.url) { location.href = r.body.url; return; }
    if (r.ok) { location.reload(); return; }
    b.disabled = false;
    if (say) say.textContent = r.body.error || 'That did not work. Nothing was charged.';
  }));
  // any button marked data-add-credits on the page opens the window
  document.querySelectorAll('[data-add-credits]').forEach(b => b.addEventListener('click', () => open({onPaid: () => setTimeout(() => location.reload(), 1200)})));
})();
