// The dashboard's own script: charts drawn as SVG from the numbers in the page, the live strip, the map,
// and the date bar. No library but Leaflet (on the scans page), nothing fetched from another host but map tiles.
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  const tip = document.getElementById('tip');
  const el = (name, attrs, parent) => {
    const n = document.createElementNS(NS, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  };
  const dayLabel = (iso, long) => new Date(iso + 'T12:00:00').toLocaleDateString(undefined, long ? {weekday: 'short', month: 'short', day: 'numeric', year: 'numeric'} : {month: 'short', day: 'numeric'});
  const nice = (max) => {                     // a round top for the value axis
    if (max <= 4) return Math.max(1, Math.ceil(max));
    const p = Math.pow(10, Math.floor(Math.log10(max)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= max) return m * p;
    return 10 * p;
  };
  function showTip(html, x, y) {
    tip.replaceChildren(...html);
    tip.hidden = false;
    const w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.max(6, Math.min(x - w / 2, window.innerWidth - w - 6)) + 'px';
    tip.style.top = (y - h - 12 < 6 ? y + 16 : y - h - 12) + 'px';
  }
  const hideTip = () => { tip.hidden = true; };

  function chart(fig) {
    const data = JSON.parse(fig.querySelector('script[type="application/json"]').textContent);
    const plot = fig.querySelector('.plot');
    const days = data.days, series = data.series, unit = data.unit || '';
    const top = Math.max(0, ...series.flatMap(s => s.values));
    if (!top) { const p = document.createElement('p'); p.className = 'empty'; p.textContent = 'Nothing in this range.'; plot.appendChild(p); return; }
    const W = 640, H = 220, L = 34, R = 6, T = 8, B = 22, max = nice(top);
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': fig.querySelector('figcaption').textContent.trim()}, plot);
    const y = v => T + (H - T - B) * (1 - v / max);
    for (let i = 0; i <= 4; i++) {
      const v = max * i / 4;
      if (max <= 4 && v % 1) continue;
      el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg);
      el('text', {class: 'axis', x: L - 6, y: y(v) + 4, 'text-anchor': 'end'}, svg).textContent = unit + (v % 1 ? v.toFixed(1) : v);
    }
    const slot = (W - L - R) / days.length, group = Math.min(slot * 0.78, 46), bw = Math.max(1, (group - 2 * (series.length - 1)) / series.length);
    const every = Math.ceil(days.length / Math.max(2, Math.floor((W - L - R) / 62)));
    days.forEach((d, i) => {
      const x0 = L + slot * i + (slot - group) / 2;
      series.forEach((s, k) => {
        const v = s.values[i];
        if (!v) return;
        const h = Math.max(1.5, y(0) - y(v)), r = Math.min(4, bw / 2, h);
        const x = x0 + k * (bw + 2), yy = y(0) - h;
        el('path', {class: 'bar s' + k, d: `M${x},${y(0)}V${yy + r}q0,${-r} ${r},${-r}h${bw - 2 * r}q${r},0 ${r},${r}V${y(0)}z`}, svg);
      });
      if (i % every === 0 || (days.length <= 2)) el('text', {class: 'axis', x: L + slot * (i + 0.5), y: H - 6, 'text-anchor': 'middle'}, svg).textContent = dayLabel(d);
      const hit = el('rect', {class: 'hit', x: L + slot * i, y: T, width: slot, height: H - T - B, tabindex: 0}, svg);
      const show = (ev) => {
        const b = document.createElement('b'); b.textContent = dayLabel(d, true);
        const rows = series.map(s => { const r = document.createElement('div'); r.textContent = (series.length > 1 ? s.name + ': ' : '') + unit + s.values[i]; return r; });
        const box = hit.getBoundingClientRect();
        showTip([b, ...rows], ev && ev.clientX ? ev.clientX : box.left + box.width / 2, box.top + 20);
      };
      hit.addEventListener('pointermove', show); hit.addEventListener('focus', () => show()); hit.addEventListener('pointerleave', hideTip); hit.addEventListener('blur', hideTip);
    });
    if (series.length > 1) {
      const lg = document.createElement('div'); lg.className = 'legend';
      series.forEach((s, k) => { const sp = document.createElement('span'); const sw = document.createElement('i'); sw.className = 's' + k; sp.append(sw, s.name); lg.appendChild(sp); });
      fig.appendChild(lg);
    }
  }
  document.querySelectorAll('[data-chart]').forEach(chart);
  window.addEventListener('scroll', hideTip, {passive: true});

  // ---- the date bar: picking a date shows it at once
  const bar = document.querySelector('[data-datebar]');
  if (bar) bar.querySelectorAll('input[type=date]').forEach(i => i.addEventListener('change', () => { if (i.value) bar.submit(); }));

  // ---- live strip
  const live = document.querySelector('[data-live]');
  if (live) {
    const at = live.querySelector('[data-live-at]'), feed = live.querySelector('[data-live-feed]'), who = live.querySelector('[data-live-who]');
    const clock = (iso) => new Date(iso).toLocaleString(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
    async function tick() {
      try {
        const r = await fetch('/api/live', {headers: {Accept: 'application/json'}, credentials: 'same-origin'});
        if (r.status === 401) { location.href = '/login'; return; }
        if (!r.ok) throw new Error(r.status);
        const d = await r.json();
        live.classList.remove('stale');
        live.querySelectorAll('[data-n]').forEach(b => { b.textContent = d[b.dataset.n]; });
        at.textContent = 'updated ' + new Date(d.at).toLocaleTimeString();
        who.textContent = d.active_users.length ? 'Now: ' + d.active_users.map(p => p.login).join(', ') : 'Nobody is signed in and active right now.';
        const items = d.events.map(e => {
          const li = document.createElement('li'), t = document.createElement('time'), b = document.createElement('b'), tag = document.createElement('span'), s = document.createElement('span');
          t.textContent = clock(e.ts); b.textContent = e.login; tag.className = 'tag ' + e.kind; tag.textContent = e.phase || e.kind; s.className = 'note'; s.textContent = e.study;
          li.append(t, ' ', b, ' ', tag, ' ' + e.message + ' ', s);
          return li;
        });
        if (items.length) feed.replaceChildren(...items);
      } catch (e) { live.classList.add('stale'); at.textContent = 'not updating (will retry)'; }
    }
    setInterval(() => { if (!document.hidden) tick(); }, 10000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
  }

  // ---- a flyer's place from this phone, and a question before a code is taken off the list
  const placeForm = document.querySelector('[data-place]');
  if (placeForm && navigator.geolocation) {
    const b = placeForm.querySelector('[data-locate]'), note = placeForm.querySelector('[data-locate-note]');
    b.hidden = false;
    b.addEventListener('click', () => {
      note.textContent = 'Asking the phone...';
      navigator.geolocation.getCurrentPosition(p => {
        placeForm.elements.lat.value = p.coords.latitude.toFixed(6);
        placeForm.elements.lon.value = p.coords.longitude.toFixed(6);
        note.textContent = 'Within about ' + Math.round(p.coords.accuracy) + ' m. Press Save to keep it.';
      }, () => { note.textContent = 'The phone did not give a location.'; }, {enableHighAccuracy: true, timeout: 15000, maximumAge: 0});
    });
  }
  document.querySelectorAll('form[data-confirm]').forEach(f => f.addEventListener('submit', ev => { if (!confirm(f.dataset.confirm)) ev.preventDefault(); }));

  // ---- invitations by hand: ticking rows, and a question before any invitation goes out (the answer adds sure=1;
  // without this script the server asks on its own page instead)
  const pick = document.getElementById('pick');
  if (pick) {
    const boxes = [...document.querySelectorAll('input[data-pick]')], all = document.querySelector('[data-pick-all]');
    const send = pick.querySelector('[data-pick-send]');
    const sync = () => {
      const k = boxes.filter(b => b.checked).length;
      send.textContent = k ? 'Send to selected (' + k + ')' : 'Send to selected'; send.dataset.n = k; send.disabled = !k; send.classList.toggle('off', !k);
      if (all) { all.checked = k > 0 && k === boxes.length; all.indeterminate = k > 0 && k < boxes.length; }
    };
    if (all && boxes.length) { all.hidden = false; all.addEventListener('change', () => { boxes.forEach(b => { b.checked = all.checked; }); sync(); }); }
    boxes.forEach(b => b.addEventListener('change', sync));
    sync();
  }
  document.querySelectorAll('form[data-sure]').forEach(f => f.addEventListener('submit', ev => {
    const who = f.dataset.sure, show = ev.submitter && ev.submitter.name === 'show';
    let ask;
    if (who === 'bulk') {
      const picked = [...document.querySelectorAll('input[data-pick]:checked')].map(b => b.closest('tr').children[1].firstChild.textContent.trim());
      if (!picked.length) { ev.preventDefault(); return; }
      ask = 'Send ' + picked.length + ' invitation' + (picked.length === 1 ? '' : 's') + '?\n\n' + picked.slice(0, 12).join('\n') + (picked.length > 12 ? '\n...and ' + (picked.length - 12) + ' more' : '')
        + '\n\nEach address gets one email with its own link. It can\'t be taken back.';
    } else {
      ask = show ? 'Make an access code for ' + who + '?\n\nIt counts as their invitation (they won\'t be emailed one later). No email is sent: you pass the code on.'
                 : 'Send an invitation to ' + who + '?\n\nThey get one email with their own link. It can\'t be taken back.';
    }
    if (!confirm(ask)) { ev.preventDefault(); return; }
    if (!show) f.elements.sure.value = '1';
    f.querySelectorAll('button').forEach(b => { setTimeout(() => { b.disabled = true; }, 0); });      // one tap sends once
  }));

  // ---- the map of scans
  const mapBox = document.getElementById('map');
  if (mapBox && window.L) {
    const pts = JSON.parse(document.getElementById('map-data').textContent);
    const map = L.map(mapBox, {scrollWheelZoom: false, worldCopyJump: true}).setView([40.4259, -86.9081], pts.length ? 4 : 11);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 13, referrerPolicy: 'origin',
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" rel="noopener noreferrer" target="_blank">OpenStreetMap</a> contributors'}).addTo(map);
    const colour = getComputedStyle(document.documentElement).getPropertyValue('--series-1').trim() || '#2a78d6';
    const marks = pts.map(p => {
      const box = document.createElement('div'), b = document.createElement('b'), n = document.createElement('div'), c = document.createElement('div');
      b.textContent = p.place; n.textContent = p.n + (p.n === 1 ? ' scan' : ' scans'); c.textContent = 'Codes: ' + p.codes.join(', ');
      box.append(b, n, c);
      return L.circleMarker([p.lat, p.lon], {radius: 6 + 3 * Math.sqrt(p.n), color: '#ffffff', weight: 2, fillColor: colour, fillOpacity: 0.8}).bindPopup(box).addTo(map);
    });
    if (marks.length) map.fitBounds(L.featureGroup(marks).getBounds().pad(0.3), {maxZoom: 11});
    map.on('click', () => map.scrollWheelZoom.enable());
  }
})();
