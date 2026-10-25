// An author's page (/u/<handle>): draws each paper's share of the S-index as a bar, and on your own page
// saves the research-consent switch. The page reads fine without this script; the percentages are in the text.
(function () {
  for (const bar of document.querySelectorAll('.pf-bar-fill[data-share]')) {
    const share = Math.max(0, Math.min(1, parseFloat(bar.dataset.share) || 0));
    bar.style.width = `${(share * 100).toFixed(1)}%`;
  }

  const sw = document.getElementById('pf-consent');
  const msg = document.getElementById('pf-consent-msg');
  if (!sw) return;
  let busy = false;
  sw.addEventListener('click', async () => {
    if (busy) return;
    const was = sw.getAttribute('aria-checked') === 'true', want = !was;
    busy = true;
    sw.setAttribute('aria-checked', want ? 'true' : 'false');
    sw.setAttribute('aria-busy', 'true');
    msg.textContent = 'Saving…';
    try {
      const r = await fetch('/api/account/research-consent', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({consent: want}),
      });
      if (r.status === 401) throw new Error('You were signed out. Sign in again to change this.');
      if (!r.ok) throw new Error(`Not saved (the server answered ${r.status}). Try again.`);
      const d = await r.json();
      const on = !!d.consent;
      sw.setAttribute('aria-checked', on ? 'true' : 'false');
      msg.textContent = on ? 'On. Stemma may learn from how your studies’ swarms explored.' : 'Off. Stemma will not learn from your studies’ swarms.';
    } catch (e) {
      sw.setAttribute('aria-checked', was ? 'true' : 'false');
      msg.textContent = e && e.message && !/fetch/i.test(e.message) ? e.message : 'Not saved: the connection failed. Try again.';
    } finally {
      busy = false;
      sw.removeAttribute('aria-busy');
    }
  });
})();
