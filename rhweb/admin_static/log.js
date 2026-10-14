// "Log a flyer": the owner's phone page. Every flyer logged is first kept on the phone (IndexedDB) and sent
// from there, so a dead spot in a stairwell loses nothing: what could not be sent goes out by itself later.
// The photo is made smaller here (about half a megabyte) and the server reads the code in it.
(function () {
  const $ = (s, root) => (root || document).querySelector(s);
  const form = $('[data-form]');
  if (!form) return;
  const B = JSON.parse($('#log-buildings').textContent);
  let state = JSON.parse($('#log-state').textContent);
  let csrf = $('meta[name=csrf]').content;
  let fix = null, photo = null, photoFix = null, busy = false, signedOut = false, preparing = false;
  let touched = false;                                  // the number was typed or stepped (not only the guess "last + 1")
  const result = $('[data-result]'), codeIn = $('[data-code]'), building = $('[data-building]'), gps = $('[data-gps]');

  // ---- small helpers
  const pad = (n) => String(n).padStart(3, '0');
  const num = (t) => { const m = String(t || '').trim().match(/^(?:no\.?\s*|#)?0*(\d{1,6})$/i); return m && +m[1] >= 1 ? pad(+m[1]) : null; };
  const ref = () => (crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2)).replace(/[^A-Za-z0-9_-]/g, '');
  const say = (text, kind) => { result.textContent = text; result.className = 'result ' + (kind || ''); };
  const dist = (a, b, c, d) => { const r = Math.PI / 180, x = Math.sin((c - a) * r / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin((d - b) * r / 2) ** 2; return 12742000 * Math.asin(Math.sqrt(x)); };
  const nearest = (lat, lon) => B.map(b => ({name: b.name, d: dist(lat, lon, b.lat, b.lon)})).sort((x, y) => x.d - y.d)[0];
  const li = (...kids) => { const l = document.createElement('li'); l.append(...kids); return l; };
  const btn = (label, fn, ghost) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'btn small' + (ghost ? ' ghost' : ''); b.textContent = label; b.addEventListener('click', fn); return b; };
  const span = (text, cls) => { const s = document.createElement('span'); s.textContent = text; if (cls) s.className = cls; return s; };

  // ---- the phone's position (asked once at the start, then kept fresh)
  function locate() {
    if (!navigator.geolocation) { gps.textContent = 'Location: this browser cannot give one. Pick the building.'; return; }
    gps.textContent = 'Location: asking the phone...';
    navigator.geolocation.getCurrentPosition(p => {
      fix = {lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy, at: Date.now()};
      const n = nearest(fix.lat, fix.lon);
      gps.textContent = 'Location: within ' + Math.round(fix.accuracy) + ' m. ' + (n && n.d <= 1500 ? 'Nearest: ' + n.name + ' (' + Math.round(n.d) + ' m).' : 'Not near a listed building.');
    }, () => { gps.textContent = 'Location: not allowed or not found. Pick the building (or allow location for this page).'; },
    {enableHighAccuracy: true, timeout: 15000, maximumAge: 20000});
  }
  locate();
  $('[data-locate]').addEventListener('click', locate);
  if (navigator.geolocation && navigator.geolocation.watchPosition) {
    navigator.geolocation.watchPosition(p => { fix = {lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy, at: Date.now()}; },
      () => {}, {enableHighAccuracy: true, maximumAge: 20000});
  }

  // ---- the number: steps, and the next one remembered
  const last = localStorage.getItem('flyer-last');
  if (last) codeIn.value = pad(+last + 1);
  codeIn.addEventListener('input', () => { touched = true; });
  form.querySelectorAll('[data-step]').forEach(b => b.addEventListener('click', () => {
    touched = true;
    const n = Math.max(1, (+(num(codeIn.value) || 0)) + (+b.dataset.step));
    codeIn.value = pad(n);
  }));

  // ---- the photo: made smaller here; the code read here too where the browser can (Android), else on the server
  const photoIn = $('[data-photo]');
  photoIn.addEventListener('change', async () => {
    const file = photoIn.files && photoIn.files[0];
    if (!file) return;
    photoFix = fix;                                     // where the phone was when the photo was taken
    if (!touched) { codeIn.value = ''; codeIn.placeholder = 'read from the photo'; }   // a guessed number never labels a photo
    say('Preparing the photo...');
    preparing = true;
    try {
      photo = await shrink(file);
    } catch (e) {
      photo = null; say('That photo could not be opened. Try again, or log without a photo.', 'bad'); return;
    } finally { preparing = false; }
    $('[data-photo-thumb]').src = photo.preview;
    $('[data-photo-ready]').hidden = false;
    $('[data-photo-label]').textContent = 'Take a different photo';
    $('[data-photo-note]').textContent = 'Photo ready.';
    say('');
    if ('BarcodeDetector' in window) {
      try {
        const found = await new BarcodeDetector({formats: ['qr_code']}).detect(photo.canvas);
        const hit = found.map(f => (f.rawValue.match(/\/q\/0*(\d{1,6})\/?$/) || [])[1]).filter(Boolean);
        if (hit.length === 1 && !touched) { codeIn.value = pad(+hit[0]); $('[data-photo-note]').textContent = 'Photo ready: flyer ' + pad(+hit[0]) + '.'; }
      } catch (e) { /* the server reads it */ }
    }
  });
  $('[data-photo-clear]').addEventListener('click', clearPhoto);
  function clearPhoto() {
    photo = null; photoFix = null; photoIn.value = '';
    $('[data-photo-ready]').hidden = true;
    $('[data-photo-label]').textContent = 'Take a photo of the flyer';
  }
  function shrink(file) {
    return new Promise((ok, fail) => {
      const r = new FileReader();
      r.onerror = fail;
      r.onload = () => {
        const img = new Image();
        img.onerror = fail;
        img.onload = () => {
          const k = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight));
          const c = document.createElement('canvas');
          c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
          c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
          c.toBlob(blob => blob ? ok({blob, canvas: c, preview: c.toDataURL('image/jpeg', 0.5)}) : fail(new Error('no blob')), 'image/jpeg', 0.85);
        };
        img.src = r.result;
      };
      r.readAsDataURL(file);
    });
  }

  // ---- the queue on the phone (IndexedDB; a plain list in memory when that is not there)
  let dbp = null;
  function idb() {
    if (dbp) return dbp;
    dbp = new Promise((ok) => {
      if (!window.indexedDB) return ok(null);
      const rq = indexedDB.open('stemma-flyers', 1);
      rq.onupgradeneeded = () => rq.result.createObjectStore('q', {keyPath: 'ref'});
      rq.onsuccess = () => ok(rq.result);
      rq.onerror = () => ok(null);
    });
    return dbp;
  }
  const memory = new Map();
  async function qAll() {
    const db = await idb();
    if (!db) return [...memory.values()].sort((a, b) => a.created - b.created);
    return new Promise((ok) => { const rq = db.transaction('q').objectStore('q').getAll(); rq.onsuccess = () => ok(rq.result.sort((a, b) => a.created - b.created)); rq.onerror = () => ok([]); });
  }
  async function qPut(item) {
    const db = await idb();
    if (!db) { memory.set(item.ref, item); return; }
    return new Promise((ok, fail) => { const t = db.transaction('q', 'readwrite'); t.objectStore('q').put(item); t.oncomplete = ok; t.onerror = () => fail(t.error); });
  }
  async function qDel(r) {
    const db = await idb();
    if (!db) { memory.delete(r); return; }
    return new Promise((ok) => { const t = db.transaction('q', 'readwrite'); t.objectStore('q').delete(r); t.oncomplete = ok; t.onerror = ok; });
  }

  // ---- logging one flyer: kept on the phone first, then sent
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (busy) return;
    if (preparing) { say('One moment: the photo is still being prepared.'); return; }
    const code = photo && !touched ? null : num(codeIn.value);     // with a photo, only a number the owner typed goes with it
    if (!code && !photo) { say('Type the flyer number, or take a photo of it.', 'bad'); codeIn.focus(); return; }
    const where = photo ? photoFix || fix : fix;
    if (!building.value && !where && !photo) { say('No location yet: pick the building, or allow location for this page.', 'bad'); return; }
    const item = {ref: ref(), created: Date.now(), code: code || '', building: building.value, notes: $('[data-notes]').value.trim(),
                  lat: where ? where.lat : null, lon: where ? where.lon : null, accuracy: where ? where.accuracy : null,
                  blob: photo ? photo.blob : null, state: 'waiting', replace: false};
    busy = true;
    try { await qPut(item); } catch (e) { busy = false; say('This phone could not keep it: ' + e, 'bad'); return; }
    busy = false;
    if (code) localStorage.setItem('flyer-last', +code);
    say((code ? 'Flyer ' + code : 'The flyer') + ' saved on this phone. Sending...');
    clearPhoto();
    $('[data-notes]').value = '';
    if (fix) building.value = '';                         // with a position the nearest building is found again; without one the pick stays
    touched = false;
    codeIn.placeholder = 'e.g. 042';
    codeIn.value = code ? pad(+code + 1) : '';
    await flush();
  });

  let flushing = false;
  async function flush() {
    if (flushing) return;
    flushing = true;
    try {
      for (const item of await qAll()) {
        if (item.state !== 'waiting') continue;
        let r;
        try { r = await send(item); } catch (e) { break; }           // no connection: everything stays for the next try
        if (r.status === 401) { signedOut = true; break; }
        if (r.status === 403) { if (await refresh()) { try { r = await send(item); } catch (e) { break; } } if (r.status === 403 || r.status === 401) { signedOut = true; break; } }
        if (r.status >= 500 || r.status === 429) break;              // the server is busy or restarting: later
        let body = {};
        try { body = await r.json(); } catch (e) { /* not JSON */ }
        if (r.ok) {
          await qDel(item.ref);
          const pend = ['unreadable', 'unknown', 'duplicate', 'mismatch'].includes(body.status);
          say(body.message || ('Flyer ' + item.code + ' logged.'), pend ? 'bad' : 'good');
          if (body.progress) setProgress(body.progress);
          if (body.status === 'logged' && body.code && !item.code && !touched && !codeIn.value) {     // read from a photo: guess the next one
            localStorage.setItem('flyer-last', +body.code); codeIn.value = pad(+body.code + 1);
          }
        } else {
          item.state = 'needs'; item.status = body.status || r.status; item.message = body.error || body.message || ('Not logged (' + r.status + ').');
          await qPut(item);
          say(item.message, 'bad');
        }
      }
    } finally {
      flushing = false;
      await draw();
      refresh();
    }
  }

  function send(item) {
    const h = {'X-CSRF': csrf};
    if (item.blob) {
      const q = new URLSearchParams({ref: item.ref, code: item.code, building: item.building, notes: item.notes});
      if (item.lat !== null) { q.set('lat', item.lat); q.set('lon', item.lon); if (item.accuracy !== null) q.set('accuracy', item.accuracy); }
      return fetch('/api/log/photo?' + q, {method: 'POST', credentials: 'same-origin', headers: {...h, 'Content-Type': 'image/jpeg'}, body: item.blob});
    }
    return fetch('/api/log/place', {method: 'POST', credentials: 'same-origin', headers: {...h, 'Content-Type': 'application/json'},
      body: JSON.stringify({ref: item.ref, code: item.code, building: item.building, notes: item.notes, lat: item.lat, lon: item.lon,
                            accuracy: item.accuracy, replace: item.replace})});
  }
  async function post(path, body) {
    const r = await fetch(path, {method: 'POST', credentials: 'same-origin', headers: {'X-CSRF': csrf, 'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (r.status === 401) { signedOut = true; draw(); throw new Error('signed out'); }
    let b = {};
    try { b = await r.json(); } catch (e) { /* */ }
    if (!r.ok && !b.status) throw new Error(b.error || ('error ' + r.status));
    return b;
  }

  async function refresh() {
    try {
      const r = await fetch('/api/log/state', {credentials: 'same-origin', headers: {Accept: 'application/json'}});
      if (r.status === 401) { signedOut = true; draw(); return false; }
      if (!r.ok) return false;
      state = await r.json();
      if (state.csrf) csrf = state.csrf;
      signedOut = false;
      setProgress(state.progress);
      draw();
      return true;
    } catch (e) { return false; }
  }

  function setProgress(p) {
    $('[data-logged]').textContent = p.logged; $('[data-total]').textContent = p.total;
    const bar = $('[data-bar]'); bar.max = p.total; bar.value = p.logged;
  }

  // ---- what the lists show
  async function draw() {
    $('[data-signin]').hidden = !signedOut;
    const items = await qAll();
    const waiting = items.filter(i => i.state === 'waiting'), needs = items.filter(i => i.state === 'needs');
    $('[data-queue-box]').hidden = !waiting.length;
    $('[data-queue-n]').textContent = waiting.length;
    $('[data-queue-why]').textContent = signedOut ? 'Sign in again and they go out.' : navigator.onLine === false ? 'No connection. They go out by themselves when the phone is back online.' : 'Sending...';
    $('[data-queue]').replaceChildren(...waiting.map(i => li(span((i.code ? 'Flyer ' + i.code : 'Photo') + (i.building ? ' · ' + i.building : '') + (i.blob ? ' · with photo' : ''), ''),
      span(' ' + new Date(i.created).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'}), 'note'))));

    const rows = [];
    for (const i of needs) {                              // refused by the server before it kept anything
      const acts = [];
      if (i.status === 'duplicate') acts.push(btn('Replace', async () => { i.state = 'waiting'; i.replace = true; await qPut(i); flush(); }));
      acts.push(btn('Change number', async () => { const n = num(prompt('Flyer number (printed under the code):', i.code)); if (!n) return; i.code = n; i.state = 'waiting'; await qPut(i); flush(); }, true));
      acts.push(btn('Drop', async () => { if (confirm('Drop this one? It is not logged.')) { await qDel(i.ref); draw(); } }, true));
      rows.push(li(span(i.message, ''), document.createElement('br'), ...acts));
    }
    for (const p of (state.pending || [])) {             // photos the server kept that still need a number or a choice
      const img = document.createElement('img'); img.src = '/log/photo/' + p.id + '?t=1'; img.alt = 'Photo ' + p.id; img.className = 'thumb';
      const acts = [];
      if (p.status === 'duplicate') acts.push(btn('Replace', () => act('/api/log/assign', {id: p.id, code: p.code, replace: true})));
      if (p.status === 'mismatch') {
        acts.push(btn('It is ' + p.read, () => act('/api/log/assign', {id: p.id, code: p.read})));
        acts.push(btn('It is ' + p.code, () => act('/api/log/assign', {id: p.id, code: p.code}), true));
      }
      acts.push(btn('Type number', () => { const n = num(prompt('Flyer number (printed under the code):', p.code || '')); if (n) act('/api/log/assign', {id: p.id, code: n}); }, p.status !== 'unreadable' && p.status !== 'unknown'));
      acts.push(btn('Discard', () => { if (confirm('Discard this photo?')) act('/api/log/discard', {id: p.id}); }, true));
      rows.push(li(img, span(p.message, ''), document.createElement('br'), ...acts));
    }
    $('[data-needs-box]').hidden = !rows.length;
    $('[data-needs-n]').textContent = rows.length;
    $('[data-needs]').replaceChildren(...rows);

    const recent = (state.recent || []).map(r => {
      const parts = [span(r.code, 'mono codename'), span(' ' + (r.place || 'no building') + (r.notes ? ' · ' + r.notes : ''), '')];
      if (r.photo) { const img = document.createElement('img'); img.src = '/log/photo/' + r.photo + '?t=1'; img.alt = ''; img.className = 'thumb'; parts.unshift(img); }
      parts.push(span(' ' + new Date(r.placed_ts * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'}), 'note'));
      parts.push(btn('Undo', () => { if (confirm('Take flyer ' + r.code + ' off? Its scans stay.')) act('/api/log/undo', {code: r.code}); }, true));
      return li(...parts);
    });
    $('[data-recent]').replaceChildren(...(recent.length ? recent : [li(span('Nothing logged yet.', 'note'))]));

    const rank = (state.ranking && state.ranking.buildings) || [];
    $('[data-rank]').replaceChildren(...(rank.length ? rank.map(b => {
      const tr = document.createElement('tr');
      [b.building, b.flyers, b.scans, b.phones].forEach((v, k) => { const td = document.createElement('td'); td.textContent = v; if (k) td.className = 'r'; tr.appendChild(td); });
      tr.title = 'Flyers ' + b.codes.join(', ');
      return tr;
    }) : [(() => { const tr = document.createElement('tr'), td = document.createElement('td'); td.colSpan = 4; td.className = 'note'; td.textContent = 'No flyer logged yet.'; tr.appendChild(td); return tr; })()]));
    drawMap();
  }

  async function act(path, body) {
    try {
      const b = await post(path, body);
      if (b.message) say(b.message, b.status === 'logged' ? 'good' : 'bad');
      else if (b.ok) say('Done.', 'good');
      if (b.progress) setProgress(b.progress);
    } catch (e) { say(String(e.message || e), 'bad'); }
    refresh();
  }

  // ---- the map of logged flyers, sized by scans
  let map = null, layer = null;
  function drawMap() {
    const box = document.getElementById('flyer-map');
    const pts = ((state.ranking && state.ranking.flyers) || []).filter(f => f.lat !== null && f.lon !== null);
    if (!window.L || !box) return;
    box.hidden = !pts.length;
    if (!pts.length) return;
    if (!map) {
      map = L.map(box, {scrollWheelZoom: false}).setView([40.4259, -86.9181], 15);
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 19, referrerPolicy: 'origin',
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" rel="noopener noreferrer" target="_blank">OpenStreetMap</a> contributors'}).addTo(map);
      layer = L.featureGroup().addTo(map);
    }
    layer.clearLayers();
    const colour = getComputedStyle(document.documentElement).getPropertyValue('--series-1').trim() || '#2a78d6';
    pts.forEach(f => {
      const box2 = document.createElement('div'), b = document.createElement('b'), n = document.createElement('div');
      b.textContent = 'Flyer ' + f.code; n.textContent = (f.place || '') + ': ' + f.scans + (f.scans === 1 ? ' scan' : ' scans') + ', ' + f.phones + (f.phones === 1 ? ' phone' : ' phones');
      box2.append(b, n);
      L.circleMarker([f.lat, f.lon], {radius: 6 + 3 * Math.sqrt(f.scans), color: '#ffffff', weight: 2, fillColor: colour, fillOpacity: 0.8}).bindPopup(box2).addTo(layer);
    });
    map.fitBounds(layer.getBounds().pad(0.3), {maxZoom: 17});
  }

  // ---- keep going: when the phone is back online, when the page is shown again, and every half minute
  window.addEventListener('online', flush);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) flush(); });
  setInterval(() => { if (!document.hidden) flush(); }, 30000);
  draw().then(flush);
})();
