/* Stemma viewers: what a study made for people to look at besides the PDF, shown in the page.
   window.StemmaViewers.mount(el, item) -> {destroy()}, item = {kind, url, title, caption, name}
   kind: image | video | trajectory | molecule | diagram | table.
   Vanilla JS, SVG and canvas only; every string from a file goes into the DOM as text. A file that cannot be read
   shows "Could not display" with a download link instead of a broken page. Styles: the .vw-* rules in paper.css
   (linked here on pages that do not already have it). */
(function () {
  'use strict';
  var SVGNS = 'http://www.w3.org/2000/svg';
  var MAX_BYTES = 12 * 1024 * 1024;
  var uid = 0;
  var reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var VERSION = (function () {
    var s = document.currentScript && document.currentScript.src;
    var i = s ? s.indexOf('?') : -1;
    return i >= 0 ? s.slice(i) : '';
  })();

  // ------------------------------------------------------------------ small helpers
  function h(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function s(tag, attrs, text) {
    var e = document.createElementNS(SVGNS, tag);
    if (attrs) for (var k in attrs) if (Object.prototype.hasOwnProperty.call(attrs, k)) e.setAttribute(k, String(attrs[k]));
    if (text != null) e.textContent = String(text);
    return e;
  }
  function btn(cls, text, label) {
    var b = h('button', cls, text);
    b.type = 'button';
    if (label) b.setAttribute('aria-label', label);
    return b;
  }
  function num(v) { return typeof v === 'number' && isFinite(v); }
  function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
  function token(el, name, fallback) {
    var v = getComputedStyle(el).getPropertyValue(name).trim();
    return v || fallback;
  }
  function dark() { return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches); }
  function colors(el) {
    return {
      ink: token(el, '--ink', '#141414'), graphite: token(el, '--graphite', '#5d5a55'), rule: token(el, '--rule', '#dcd9d2'),
      surface: token(el, '--surface', '#ffffff'), paper: token(el, '--paper', '#f6f5f1'), red: token(el, '--red', '#d9391e'),
      mono: token(el, '--mono', 'ui-monospace, monospace'), sans: token(el, '--sans', 'system-ui, sans-serif'),
      serif: token(el, '--serif', 'Georgia, serif')
    };
  }
  function palette() {
    return dark() ? ['#6fa8dc', '#f2836d', '#6cc28f', '#e0a84a', '#b39ddb', '#5cc8c8', '#d7d7d7']
                  : ['#1f5f8b', '#d9391e', '#2e7d4f', '#a86b00', '#6a4c93', '#0f7c7c', '#555555'];
  }
  function ensureStyles() {
    if (document.querySelector('link[href*="/static/paper.css"]')) return;
    var l = document.createElement('link');
    l.rel = 'stylesheet';
    l.href = '/static/paper.css' + VERSION;
    document.head.appendChild(l);
  }
  function fetchText(url) {
    return fetch(url, {credentials: 'same-origin'}).then(function (r) {
      if (!r.ok) throw new Error('the server answered ' + r.status);
      var n = +r.headers.get('content-length');
      if (n && n > MAX_BYTES) throw new Error('the file is too large to show here');
      return r.text();
    }).then(function (t) {
      if (t.length > MAX_BYTES) throw new Error('the file is too large to show here');
      return t;
    });
  }
  function fetchJSON(url) {
    return fetchText(url).then(function (t) {
      try { return JSON.parse(t); } catch (e) { throw new Error('the file is not valid JSON'); }
    });
  }
  function fail(el, item, why) {
    el.textContent = '';
    el.classList.add('vw-failed');
    var box = h('div', 'vw-fail');
    box.appendChild(h('p', null, 'Could not display this file' + (why ? ': ' + why + '.' : '.')));
    if (item && item.url) {
      var a = h('a', null, 'Download ' + (item.name || 'the file'));
      a.href = item.url;
      a.setAttribute('download', item.name || '');
      box.appendChild(a);
    }
    el.appendChild(box);
  }
  // a canvas the size of its box in CSS pixels, drawn at the screen's pixel density
  function sizeCanvas(cv, w, hgt) {
    var dpr = Math.min(window.devicePixelRatio || 1, 3);
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(hgt * dpr);
    cv.style.width = w + 'px';
    cv.style.height = hgt + 'px';
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return ctx;
  }
  function onResize(el, fn) {
    var last = -1;
    var call = function () { var w = el.clientWidth; if (w && w !== last) { last = w; fn(w); } };
    if (window.ResizeObserver) {
      var ro = new ResizeObserver(call);
      ro.observe(el);
      return function () { ro.disconnect(); };
    }
    window.addEventListener('resize', call);
    setTimeout(call, 0);
    return function () { window.removeEventListener('resize', call); };
  }
  function onVisible(el, fn) {
    if (!window.IntersectionObserver) { fn(true); return function () {}; }
    var io = new IntersectionObserver(function (es) { es.forEach(function (e) { fn(e.isIntersecting); }); }, {threshold: 0.25});
    io.observe(el);
    return function () { io.disconnect(); };
  }
  function textFallback(summaryText) {
    var d = h('details', 'vw-text');
    d.appendChild(h('summary', null, summaryText || 'Read as text'));
    return d;
  }
  function fmt(v) {
    if (!num(v)) return 'n/a';
    var a = Math.abs(v);
    return a !== 0 && (a < 1e-3 || a >= 1e5) ? v.toExponential(2) : String(+v.toPrecision(4));
  }
  function niceTicks(lo, hi, n) {
    var span = hi - lo;
    if (!(span > 0)) return [lo];
    var step = Math.pow(10, Math.floor(Math.log10(span / n)));
    var err = span / n / step;
    step *= err >= 7.5 ? 10 : err >= 3.5 ? 5 : err >= 1.5 ? 2 : 1;
    var out = [];
    for (var v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
    return out;
  }

  // ------------------------------------------------------------------ image
  function image(el, item) {
    var a = h('a', 'vw-img');
    a.href = item.url;
    a.setAttribute('aria-label', 'Open the full-size image: ' + (item.title || item.name || 'image'));
    var img = h('img');
    img.alt = item.title || item.name || 'Result image';
    img.loading = 'lazy';
    img.decoding = 'async';
    img.addEventListener('error', function () { fail(el, item, 'the image did not load'); });
    img.src = item.url;
    a.appendChild(img);
    el.appendChild(a);
    return {destroy: function () {}};
  }

  // ------------------------------------------------------------------ video
  function video(el, item) {
    var v = h('video', 'vw-video');
    v.controls = true;
    v.preload = 'metadata';
    v.playsInline = true;
    v.setAttribute('playsinline', '');
    if (item.title) v.setAttribute('aria-label', item.title);
    v.addEventListener('error', function () { fail(el, item, 'the video did not load or this browser cannot play it'); });
    v.src = item.url;
    var fb = h('p', null, 'This browser cannot play the video. ');
    var a = h('a', null, 'Download it');
    a.href = item.url;
    fb.appendChild(a);
    v.appendChild(fb);
    el.appendChild(v);
    return {destroy: function () { try { v.pause(); } catch (e) { /* gone */ } }};
  }

  // ------------------------------------------------------------------ table (CSV)
  function parseCSV(text, maxRows) {
    var rows = [], row = [], cell = '', q = false, i = 0, c, total = 0;
    text = text.replace(/^\ufeff/, '');
    var delim = ',';
    var firstLine = text.slice(0, text.indexOf('\n') >= 0 ? text.indexOf('\n') : text.length);
    if (firstLine.split('\t').length > firstLine.split(',').length) delim = '\t';
    else if (firstLine.split(';').length > firstLine.split(',').length) delim = ';';
    function endRow() {
      row.push(cell); cell = '';
      if (row.length > 1 || row[0] !== '') { total++; if (rows.length <= maxRows) rows.push(row); }
      row = [];
    }
    for (; i < text.length; i++) {
      c = text[i];
      if (q) {
        if (c === '"') { if (text[i + 1] === '"') { cell += '"'; i++; } else q = false; }
        else cell += c;
      } else if (c === '"' && cell === '') q = true;
      else if (c === delim) { row.push(cell); cell = ''; }
      else if (c === '\n') endRow();
      else if (c !== '\r') cell += c;
    }
    if (cell !== '' || row.length) endRow();
    return {rows: rows, total: total};
  }
  function table(el, item) {
    var dead = false;
    fetchText(item.url).then(function (t) {
      if (dead) return;
      var got = parseCSV(t, 50);
      if (!got.rows.length) throw new Error('the table is empty');
      var head = got.rows[0], body = got.rows.slice(1, 51);
      var ncol = Math.min(40, got.rows.reduce(function (m, r) { return Math.max(m, r.length); }, 0));
      var numeric = [];
      for (var c = 0; c < ncol; c++) {
        numeric[c] = body.length > 0 && body.every(function (r) { var v = (r[c] || '').trim(); return v === '' || isFinite(+v); });
      }
      var box = h('div', 'vw-table scroll-x');
      box.tabIndex = 0;
      box.setAttribute('role', 'region');
      box.setAttribute('aria-label', (item.title || 'Table') + ', scrollable');
      var tb = h('table');
      var thead = h('thead'), tr = h('tr');
      for (c = 0; c < ncol; c++) { var th = h('th', numeric[c] ? 'num' : null, head[c] || ''); th.scope = 'col'; tr.appendChild(th); }
      thead.appendChild(tr);
      tb.appendChild(thead);
      var tbody = h('tbody');
      body.forEach(function (r) {
        var row = h('tr');
        for (var k = 0; k < ncol; k++) row.appendChild(h('td', numeric[k] ? 'num' : null, r[k] || ''));
        tbody.appendChild(row);
      });
      tb.appendChild(tbody);
      box.appendChild(tb);
      el.textContent = '';
      el.appendChild(box);
      var rowsTotal = got.total - 1;
      var note = h('p', 'vw-meta', rowsTotal > body.length ? 'The first ' + body.length + ' of ' + rowsTotal + ' rows. ' :
                   rowsTotal + (rowsTotal === 1 ? ' row. ' : ' rows. '));
      var a = h('a', null, 'Download the CSV');
      a.href = item.url;
      a.setAttribute('download', item.name || '');
      note.appendChild(a);
      el.appendChild(note);
    }).catch(function (e) { if (!dead) fail(el, item, e.message); });
    return {destroy: function () { dead = true; }};
  }

  // ------------------------------------------------------------------ trajectory replay
  function cleanTrajectory(d) {
    if (!d || !Array.isArray(d.series)) throw new Error('the replay has no series');
    var series = d.series.slice(0, 12).map(function (sr, i) {
      var pts = (Array.isArray(sr && sr.points) ? sr.points : []).filter(function (p) {
        return Array.isArray(p) && num(p[0]) && num(p[1]);
      }).slice(0, 20000);
      return {name: String((sr && sr.name) || 'Series ' + (i + 1)).slice(0, 80), points: pts};
    }).filter(function (sr) { return sr.points.length > 0; });
    if (!series.length) throw new Error('the replay has no points');
    var b = Array.isArray(d.bounds) && d.bounds.length === 4 && d.bounds.every(num) && d.bounds[1] > d.bounds[0] && d.bounds[3] > d.bounds[2]
      ? d.bounds.slice() : null;
    if (!b) {
      var xs = [], ys = [];
      series.forEach(function (sr) { sr.points.forEach(function (p) { xs.push(p[0]); ys.push(p[1]); }); });
      var x0 = Math.min.apply(null, xs), x1 = Math.max.apply(null, xs), y0 = Math.min.apply(null, ys), y1 = Math.max.apply(null, ys);
      var px = (x1 - x0) * 0.06 || 1, py = (y1 - y0) * 0.06 || 1;
      b = [x0 - px, x1 + px, y0 - py, y1 + py];
    }
    var ct = d.contours && d.contours.type === 'quadratic' && num(d.contours.a) && num(d.contours.b) && d.contours.a > 0 && d.contours.b > 0
      ? {a: d.contours.a, b: d.contours.b, c: Array.isArray(d.contours.center) && d.contours.center.every(num) ? d.contours.center : [0, 0]}
      : null;
    return {xlabel: String(d.xlabel || 'x').slice(0, 80), ylabel: String(d.ylabel || 'y').slice(0, 80), bounds: b, contours: ct, series: series};
  }

  function trajectory(el, item) {
    var dead = false, api = {destroy: function () { dead = true; }};
    fetchJSON(item.url).then(function (raw) {
      if (dead) return;
      var d = cleanTrajectory(raw);
      el.textContent = '';
      buildTrajectory(el, item, d, api);
    }).catch(function (e) { if (!dead) fail(el, item, e.message); });
    return api;
  }

  function buildTrajectory(el, item, d, api) {
    var pal = palette();
    var maxLen = d.series.reduce(function (m, sr) { return Math.max(m, sr.points.length); }, 1);
    var last = maxLen - 1;
    var st = {t: 0, playing: false, speed: 1, hidden: {}, raf: 0, prev: 0, w: 0, h: 0, started: false};
    var rate = Math.max(8, last / 6);                       // steps per second at 1x: a run lasts about six seconds

    var wrap = h('div', 'vw-traj');
    var cv = h('canvas', 'vw-canvas');
    cv.setAttribute('role', 'img');
    cv.setAttribute('aria-label', (item.title || 'Replay') + ': ' + d.series.length + ' paths over ' + maxLen + ' steps; ' +
      d.xlabel + ' across, ' + d.ylabel + ' up.');
    var bar = h('div', 'vw-controls');
    var play = btn('vw-btn vw-play', 'Play', 'Play the replay');
    var range = h('input', 'vw-range');
    range.type = 'range'; range.min = '0'; range.max = String(last); range.step = '1'; range.value = '0';
    range.setAttribute('aria-label', 'Step');
    var stepLbl = h('span', 'vw-step');
    stepLbl.setAttribute('aria-live', 'off');
    var speed = btn('vw-btn vw-speed', '1x', 'Replay speed, 1 times');
    bar.appendChild(play); bar.appendChild(range); bar.appendChild(stepLbl); bar.appendChild(speed);

    var legend = h('ul', 'vw-legend');
    legend.setAttribute('aria-label', 'Paths; press one to hide or show it');
    d.series.forEach(function (sr, i) {
      var li = h('li');
      var b = btn('vw-key', null);
      b.setAttribute('aria-pressed', 'true');
      var sw = h('span', 'vw-swatch');
      sw.style.background = pal[i % pal.length];
      b.appendChild(sw);
      b.appendChild(h('span', 'vw-key-name', sr.name));
      var n = h('span', 'vw-key-n', sr.points.length + ' steps');
      b.appendChild(n);
      b.addEventListener('click', function () {
        st.hidden[i] = !st.hidden[i];
        b.setAttribute('aria-pressed', st.hidden[i] ? 'false' : 'true');
        draw();
      });
      li.appendChild(b);
      legend.appendChild(li);
    });

    var txt = textFallback('Read the replay as text');
    var ul = h('ul');
    d.series.forEach(function (sr) {
      var a = sr.points[0], z = sr.points[sr.points.length - 1];
      ul.appendChild(h('li', null, sr.name + ': ' + sr.points.length + ' steps, from (' + fmt(a[0]) + ', ' + fmt(a[1]) + ') to (' +
        fmt(z[0]) + ', ' + fmt(z[1]) + ').'));
    });
    txt.appendChild(ul);

    wrap.appendChild(cv); wrap.appendChild(bar); wrap.appendChild(legend); wrap.appendChild(txt);
    el.appendChild(wrap);

    function at(sr, t) {
      var p = sr.points, k = Math.min(t, p.length - 1), i = Math.floor(k), f = k - i;
      if (i >= p.length - 1) return p[p.length - 1];
      return [p[i][0] + (p[i + 1][0] - p[i][0]) * f, p[i][1] + (p[i + 1][1] - p[i][1]) * f];
    }
    function draw() {
      if (!st.w) return;
      var c = colors(el), W = st.w, H = st.h;
      var ctx = cv.getContext('2d');
      var dpr = cv.width / W;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      var small = W < 480;
      var L = small ? 48 : 54, R = 10, T = 10, B = small ? 34 : 40;
      var pw = W - L - R, ph = H - T - B, b = d.bounds;
      var X = function (x) { return L + (x - b[0]) / (b[1] - b[0]) * pw; };
      var Y = function (y) { return T + (b[3] - y) / (b[3] - b[2]) * ph; };
      ctx.clearRect(0, 0, W, H);
      ctx.fillStyle = c.surface;
      ctx.fillRect(L, T, pw, ph);

      ctx.save();
      ctx.beginPath(); ctx.rect(L, T, pw, ph); ctx.clip();
      if (d.contours) {                                     // level sets of a (x-cx)^2 + b (y-cy)^2
        var ct = d.contours, cx = ct.c[0], cy = ct.c[1];
        var cmax = 0;
        [[b[0], b[2]], [b[0], b[3]], [b[1], b[2]], [b[1], b[3]]].forEach(function (p) {
          cmax = Math.max(cmax, ct.a * (p[0] - cx) * (p[0] - cx) + ct.b * (p[1] - cy) * (p[1] - cy));
        });
        var levels = 10, lo = cmax * 1e-3;
        ctx.lineWidth = 1;
        for (var k = 0; k < levels; k++) {
          var lev = lo * Math.pow(cmax / lo, k / (levels - 1));
          var rx = Math.sqrt(lev / ct.a) * pw / (b[1] - b[0]), ry = Math.sqrt(lev / ct.b) * ph / (b[3] - b[2]);
          ctx.strokeStyle = c.graphite;
          ctx.globalAlpha = 0.16 + 0.22 * (1 - k / levels);
          ctx.beginPath();
          ctx.ellipse(X(cx), Y(cy), Math.max(rx, 0.5), Math.max(ry, 0.5), 0, 0, Math.PI * 2);
          ctx.stroke();
        }
        ctx.globalAlpha = 1;
        ctx.strokeStyle = c.graphite;                       // the minimum
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(X(cx) - 5, Y(cy)); ctx.lineTo(X(cx) + 5, Y(cy));
        ctx.moveTo(X(cx), Y(cy) - 5); ctx.lineTo(X(cx), Y(cy) + 5);
        ctx.stroke();
      }
      ctx.lineJoin = 'round'; ctx.lineCap = 'round';
      d.series.forEach(function (sr, i) {                  // the whole route, faint: where each path is going
        if (st.hidden[i]) return;
        ctx.strokeStyle = pal[i % pal.length];
        ctx.globalAlpha = 0.16;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        sr.points.forEach(function (p, j) { if (j) ctx.lineTo(X(p[0]), Y(p[1])); else ctx.moveTo(X(p[0]), Y(p[1])); });
        ctx.stroke();
      });
      ctx.globalAlpha = 1;
      d.series.forEach(function (sr, i) {                  // the trail so far, older steps fainter
        if (st.hidden[i]) return;
        var col = pal[i % pal.length], p = sr.points, upto = Math.min(st.t, p.length - 1), n = Math.floor(upto);
        ctx.strokeStyle = col;
        ctx.lineWidth = 2;
        var fadeFrom = Math.max(0, n - 40);
        if (fadeFrom > 0) {
          ctx.globalAlpha = 0.45;
          ctx.beginPath();
          for (var j = 0; j <= fadeFrom; j++) { var q = p[j]; if (j) ctx.lineTo(X(q[0]), Y(q[1])); else ctx.moveTo(X(q[0]), Y(q[1])); }
          ctx.stroke();
        }
        for (var j2 = fadeFrom; j2 < n; j2++) {
          ctx.globalAlpha = 0.45 + 0.55 * (j2 - fadeFrom + 1) / Math.max(1, n - fadeFrom);
          ctx.beginPath();
          ctx.moveTo(X(p[j2][0]), Y(p[j2][1]));
          ctx.lineTo(X(p[j2 + 1][0]), Y(p[j2 + 1][1]));
          ctx.stroke();
        }
        var head = at(sr, upto);
        if (upto > n) {
          ctx.globalAlpha = 1;
          ctx.beginPath(); ctx.moveTo(X(p[n][0]), Y(p[n][1])); ctx.lineTo(X(head[0]), Y(head[1])); ctx.stroke();
        }
        ctx.globalAlpha = 1;
        ctx.fillStyle = c.surface; ctx.strokeStyle = col; ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.arc(X(p[0][0]), Y(p[0][1]), 3, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        ctx.beginPath(); ctx.arc(X(head[0]), Y(head[1]), 6.5, 0, Math.PI * 2); ctx.fillStyle = c.surface; ctx.fill();
        ctx.beginPath(); ctx.arc(X(head[0]), Y(head[1]), 4.5, 0, Math.PI * 2); ctx.fillStyle = col; ctx.fill();
        if (st.t >= p.length - 1 && p.length - 1 < last) {   // finished early: a ring says it stopped here
          ctx.beginPath(); ctx.arc(X(head[0]), Y(head[1]), 9, 0, Math.PI * 2); ctx.strokeStyle = col; ctx.lineWidth = 1; ctx.stroke();
        }
      });
      ctx.restore();

      ctx.strokeStyle = c.graphite; ctx.lineWidth = 1; ctx.globalAlpha = 0.6;
      ctx.strokeRect(L + 0.5, T + 0.5, pw - 1, ph - 1);
      ctx.globalAlpha = 1;
      ctx.fillStyle = c.graphite;
      ctx.font = (small ? 9.5 : 10.5) + 'px ' + c.mono;
      ctx.textAlign = 'center'; ctx.textBaseline = 'top';
      niceTicks(b[0], b[1], small ? 4 : 6).forEach(function (v) {
        ctx.fillRect(X(v) - 0.5, T + ph, 1, 4);
        ctx.fillText(fmt(v), X(v), T + ph + 6);
      });
      ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
      niceTicks(b[2], b[3], small ? 4 : 5).forEach(function (v) {
        ctx.fillRect(L - 4, Y(v) - 0.5, 4, 1);
        ctx.fillText(fmt(v), L - 6, Y(v));
      });
      ctx.font = (small ? 11 : 12) + 'px ' + c.sans;
      ctx.fillStyle = c.ink;
      ctx.textAlign = 'center'; ctx.textBaseline = 'bottom';
      ctx.fillText(d.xlabel, L + pw / 2, H - 1);
      ctx.save();
      ctx.translate(small ? 8 : 10, T + ph / 2); ctx.rotate(-Math.PI / 2);
      ctx.textBaseline = 'middle';
      ctx.fillText(d.ylabel, 0, 0);
      ctx.restore();

      range.value = String(Math.floor(st.t));
      stepLbl.textContent = small ? Math.floor(st.t) + '/' + last : 'step ' + Math.floor(st.t) + ' of ' + last;
      stepLbl.title = 'step ' + Math.floor(st.t) + ' of ' + last;
    }
    function frame(ts) {
      if (dead()) return;
      var dt = st.prev ? Math.min(0.1, (ts - st.prev) / 1000) : 0;
      st.prev = ts;
      st.t = Math.min(last, st.t + dt * rate * st.speed);
      draw();
      if (st.t >= last) { setPlaying(false); return; }
      st.raf = requestAnimationFrame(frame);
    }
    function setPlaying(on) {
      st.playing = on;
      play.textContent = on ? 'Pause' : (st.t >= last ? 'Replay' : 'Play');
      play.setAttribute('aria-label', on ? 'Pause the replay' : 'Play the replay');
      cancelAnimationFrame(st.raf);
      if (on) {
        if (st.t >= last) st.t = 0;
        st.prev = 0;
        st.raf = requestAnimationFrame(frame);
      }
    }
    var gone = false;
    function dead() { return gone; }
    play.addEventListener('click', function () { st.started = true; st.offscreen = false; setPlaying(!st.playing); });
    range.addEventListener('input', function () { st.started = true; st.offscreen = false; setPlaying(false); st.t = +range.value; draw(); play.textContent = st.t >= last ? 'Replay' : 'Play'; });
    var speeds = [0.5, 1, 2, 4];
    speed.addEventListener('click', function () {
      st.speed = speeds[(speeds.indexOf(st.speed) + 1) % speeds.length];
      speed.textContent = st.speed + 'x';
      speed.setAttribute('aria-label', 'Replay speed, ' + st.speed + ' times');
    });
    var unResize = onResize(wrap, function (w) {
      st.w = w;
      st.h = Math.round(clamp(w * 0.6, 220, 460));
      sizeCanvas(cv, st.w, st.h);
      draw();
    });
    // the replay starts by itself the first time it is seen (not for people who asked for less motion)
    var unVis = onVisible(cv, function (seen) {
      if (seen && !st.started && !reduced) { st.started = true; setPlaying(true); }
      else if (seen && st.offscreen) { st.offscreen = false; setPlaying(true); }
      else if (!seen && st.playing) { st.offscreen = true; setPlaying(false); }
    });
    if (reduced) st.t = last;
    stepLbl.textContent = 'step 0 of ' + last;
    var old = api.destroy;
    api.destroy = function () { gone = true; old(); cancelAnimationFrame(st.raf); unResize(); unVis(); };
  }

  // ------------------------------------------------------------------ diagram (layered flow chart in SVG)
  function cleanDiagram(d) {
    if (!d || !Array.isArray(d.nodes) || !d.nodes.length) throw new Error('the diagram has no nodes');
    var seen = {}, nodes = [];
    d.nodes.slice(0, 80).forEach(function (n) {
      if (!n || n.id == null) return;
      var id = String(n.id);
      if (seen[id]) return;
      seen[id] = 1;
      nodes.push({id: id, label: String(n.label != null ? n.label : id).slice(0, 300),
                  kind: ['start', 'end', 'warn'].indexOf(n.kind) >= 0 ? n.kind : ''});
    });
    if (!nodes.length) throw new Error('the diagram has no nodes');
    var edges = (Array.isArray(d.edges) ? d.edges : []).slice(0, 200).filter(function (e) {
      return e && seen[String(e.from)] && seen[String(e.to)] && String(e.from) !== String(e.to);
    }).map(function (e) { return {from: String(e.from), to: String(e.to), label: e.label ? String(e.label).slice(0, 60) : ''}; });
    return {nodes: nodes, edges: edges};
  }

  var measureCtx = null;
  function textWidth(t, font) {
    if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
    measureCtx.font = font;
    return measureCtx.measureText(t).width;
  }
  function wrapText(t, maxW, font) {
    var words = t.split(/\s+/).filter(Boolean), lines = [], cur = '';
    words.forEach(function (w) {
      while (textWidth(w, font) > maxW && w.length > 4) {           // a word longer than the box is broken
        var cut = w.length - 1;
        while (cut > 1 && textWidth(w.slice(0, cut) + '-', font) > maxW) cut--;
        var soft = -1;                                              // rather after a bracket, slash, comma or operator
        for (var k = cut; k > 2; k--) if ('()/,=+*^_'.indexOf(w[k - 1]) >= 0) { soft = k; break; }
        if (cur) { lines.push(cur); cur = ''; }
        if (soft > cut * 0.4) { lines.push(w.slice(0, soft)); w = w.slice(soft); }
        else { lines.push(w.slice(0, cut) + '-'); w = w.slice(cut); }
      }
      var next = cur ? cur + ' ' + w : w;
      if (cur && textWidth(next, font) > maxW) { lines.push(cur); cur = w; } else cur = next;
    });
    if (cur) lines.push(cur);
    return lines.length ? lines : [''];
  }

  function layoutLayers(d) {
    var byId = {}, out = {}, inc = {};
    d.nodes.forEach(function (n, i) { byId[n.id] = n; n.order = i; out[n.id] = []; inc[n.id] = []; });
    // drop the edges that close a cycle (found by a depth-first walk in node order): they are drawn as back edges
    var state = {}, back = {};
    function visit(id) {
      state[id] = 1;
      d.edges.forEach(function (e, k) {
        if (e.from !== id) return;
        if (state[e.to] === 1) back[k] = true;
        else if (!state[e.to]) visit(e.to);
      });
      state[id] = 2;
    }
    d.nodes.forEach(function (n) { if (!state[n.id]) visit(n.id); });
    d.edges.forEach(function (e, k) { e.back = !!back[k]; if (!e.back) { out[e.from].push(e.to); inc[e.to].push(e.from); } });
    var layer = {};
    function depth(id) {                                   // longest path from a source
      if (layer[id] != null) return layer[id];
      layer[id] = 0;
      var m = 0;
      inc[id].forEach(function (p) { m = Math.max(m, depth(p) + 1); });
      layer[id] = m;
      return m;
    }
    d.nodes.forEach(function (n) { n.layer = depth(n.id); });
    var layers = [];
    d.nodes.forEach(function (n) { (layers[n.layer] = layers[n.layer] || []).push(n); });
    layers = layers.filter(Boolean);
    // order each layer by the mean position of its parents (two sweeps down)
    for (var pass = 0; pass < 2; pass++) {
      layers.forEach(function (L, li) {
        if (!li) return;
        L.forEach(function (n) {
          var ps = inc[n.id].map(function (p) { return byId[p].pos; }).filter(num);
          n.bary = ps.length ? ps.reduce(function (a, b) { return a + b; }, 0) / ps.length : n.order;
        });
        L.sort(function (a, b) { return a.bary - b.bary || a.order - b.order; });
        L.forEach(function (n, i) { n.pos = i; });
      });
      if (!pass) layers[0].forEach(function (n, i) { n.pos = i; });
    }
    return {layers: layers, byId: byId, inc: inc, out: out};
  }

  function diagram(el, item) {
    var dead = false, api = {destroy: function () { dead = true; }};
    fetchJSON(item.url).then(function (raw) {
      if (dead) return;
      var d = cleanDiagram(raw);
      el.textContent = '';
      var holder = h('div', 'vw-diagram');
      el.appendChild(holder);
      var txt = textFallback('Read the diagram as text');
      var ol = h('ol');
      var lab = {};
      d.nodes.forEach(function (n) { lab[n.id] = n.label; });
      d.nodes.forEach(function (n) {
        var li = h('li', null, n.label + (n.kind === 'start' ? ' (start)' : n.kind === 'end' ? ' (conclusion)' : n.kind === 'warn' ? ' (caution)' : ''));
        var outs = d.edges.filter(function (e) { return e.from === n.id; });
        if (outs.length) {
          var sub = h('ul');
          outs.forEach(function (e) { sub.appendChild(h('li', null, (e.label ? e.label + ': ' : 'leads to: ') + lab[e.to])); });
          li.appendChild(sub);
        }
        ol.appendChild(li);
      });
      txt.appendChild(ol);
      el.appendChild(txt);
      var render = function (w) { holder.textContent = ''; holder.appendChild(drawDiagram(holder, d, w, item)); };
      var go = function () { if (!dead) api.destroy = (function (un) { return function () { dead = true; un(); }; })(onResize(holder, render)); };
      if (document.fonts && document.fonts.ready) document.fonts.ready.then(go, go); else go();
    }).catch(function (e) { if (!dead) fail(el, item, e.message); });
    return api;
  }

  function drawDiagram(holder, d, W, item) {
    var c = colors(holder);
    var small = W < 520;
    var fs = small ? 12.5 : 13.5, lh = Math.round(fs * 1.32), font = fs + 'px ' + c.sans, efs = small ? 13 : 14, efont = 'italic ' + efs + 'px ' + c.serif;
    var lay = layoutLayers(d), layers = lay.layers, byId = lay.byId;
    var widest = layers.reduce(function (m, L) { return Math.max(m, L.length); }, 1);
    var gapX = small ? 12 : 22, margin = 6;
    var nodeW = Math.floor(Math.min(small ? 300 : 280, (W - margin * 2 - gapX * (widest - 1)) / widest));
    nodeW = Math.max(nodeW, 96);
    var width = Math.max(W, widest * nodeW + (widest - 1) * gapX + margin * 2);
    var padX = 12, padY = 9;
    d.nodes.forEach(function (n) {
      var nf = n.kind === 'start' || n.kind === 'end' ? '700 ' + font : font;     // those two are set in bold
      n.lines = wrapText(n.label, nodeW - padX * 2 - (n.kind === 'end' ? 6 : 0), nf);
      var tw = n.lines.reduce(function (m, l) { return Math.max(m, textWidth(l, nf)); }, 0) + (n.kind === 'end' ? 6 : 0);
      n.w = Math.max(Math.min(nodeW, Math.ceil(tw + padX * 2)), Math.min(nodeW, 110));
      n.h = n.lines.length * lh + padY * 2;
    });
    var labelled = {};
    d.edges.forEach(function (e) { if (e.label && !e.back) labelled[byId[e.from].layer] = true; });
    var y = margin + 2;
    layers.forEach(function (L, li) {
      var hmax = L.reduce(function (m, n) { return Math.max(m, n.h); }, 0);
      L.forEach(function (n) { n.y = y + (hmax - n.h) / 2; });
      y += hmax + (labelled[li] ? (small ? 44 : 50) : (small ? 30 : 34));
    });
    var height = y - (small ? 30 : 34) + margin + 4;
    // x: each node under the mean of its parents, pushed apart where they collide, the row centred on what it wanted
    layers.forEach(function (L, li) {
      var total = L.reduce(function (m, n) { return m + n.w; }, 0) + gapX * (L.length - 1);
      var x = (width - total) / 2;
      L.forEach(function (n) {
        var ps = li ? lay.inc[n.id].map(function (p) { return byId[p]; }).filter(function (p) { return p.cx != null; }) : [];
        n.want = ps.length ? ps.reduce(function (a, p) { return a + p.cx; }, 0) / ps.length : x + n.w / 2;
        x += n.w + gapX;
      });
      var pos = [], i;
      for (i = 0; i < L.length; i++) {
        var left = L[i].want - L[i].w / 2;
        if (i) left = Math.max(left, pos[i - 1] + L[i - 1].w + gapX);
        pos.push(left);
      }
      var meanWant = L.reduce(function (a, n) { return a + n.want; }, 0) / L.length;
      var meanGot = L.reduce(function (a, n, k) { return a + pos[k] + n.w / 2; }, 0) / L.length;
      var shift = meanWant - meanGot;
      var lo = pos[0] + shift, hi = pos[L.length - 1] + L[L.length - 1].w + shift;
      if (lo < margin) shift += margin - lo;
      if (hi + (lo < margin ? margin - lo : 0) > width - margin) shift -= hi + Math.max(0, margin - lo) - (width - margin);
      L.forEach(function (n, k) { n.x = pos[k] + shift; n.cx = n.x + n.w / 2; });
    });

    var id = 'vwd' + (++uid);
    var svg = s('svg', {viewBox: '0 0 ' + width + ' ' + Math.ceil(height), width: width, height: Math.ceil(height), role: 'img',
                        'aria-label': (item.title || 'Diagram') + ': a flow chart of ' + d.nodes.length + ' steps. The same content is under "Read the diagram as text".',
                        class: 'vw-dg'});
    var defs = s('defs');
    ['', 'warn'].forEach(function (k) {
      var m = s('marker', {id: id + (k ? '-' + k : ''), viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 7, markerHeight: 7,
                           orient: 'auto-start-reverse', markerUnits: 'userSpaceOnUse'});
      m.appendChild(s('path', {d: 'M0,0 L10,5 L0,10 z', class: 'vw-dg-head' + (k ? ' warn' : '')}));
      defs.appendChild(m);
    });
    svg.appendChild(defs);
    var gE = s('g', {class: 'vw-dg-edges'}), gL = s('g', {class: 'vw-dg-labels'}), gN = s('g', {class: 'vw-dg-nodes'});
    // where edges leave and enter: spread along the bottom and top of a box
    var outs = {}, ins = {};
    d.edges.forEach(function (e) { if (!e.back) { (outs[e.from] = outs[e.from] || []).push(e); (ins[e.to] = ins[e.to] || []).push(e); } });
    function port(list, e, n, key) {
      var k = list.length;
      if (k < 2) return n.cx;
      list.sort(function (a, b) { return byId[a[key]].cx - byId[b[key]].cx; });
      var i = list.indexOf(e), span = Math.min(n.w * 0.6, 22 * (k - 1));
      return n.cx - span / 2 + span * i / (k - 1);
    }
    d.edges.forEach(function (e) {
      var a = byId[e.from], b = byId[e.to], warn = b.kind === 'warn';
      var p;
      var lx, ly;
      if (e.back) {                                         // back up the chart: round the right-hand side
        var x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x + b.w, y2 = b.y + b.h / 2;
        var bulge = Math.min(width - margin, Math.max(x1, x2) + 28);
        p = 'M' + x1 + ',' + y1 + ' C' + bulge + ',' + y1 + ' ' + bulge + ',' + y2 + ' ' + (x2 + 2) + ',' + y2;
        lx = bulge - 6; ly = (y1 + y2) / 2;
      } else {
        var sx = port(outs[e.from], e, a, 'to'), sy = a.y + a.h, tx = port(ins[e.to], e, b, 'from'), ty = b.y - 2;
        var dy = Math.max(18, (ty - sy) * 0.5);
        p = 'M' + sx + ',' + sy + ' C' + sx + ',' + (sy + dy) + ' ' + tx + ',' + (ty - dy) + ' ' + tx + ',' + ty;
        // the label sits in the gap under the source, at the curve's height there
        var tt = b.layer - a.layer > 1 ? 0.5 : 0.42, u = 1 - tt;
        lx = u * u * u * sx + 3 * u * u * tt * sx + 3 * u * tt * tt * tx + tt * tt * tt * tx;
        ly = u * u * u * sy + 3 * u * u * tt * (sy + dy) + 3 * u * tt * tt * (ty - dy) + tt * tt * tt * ty;
      }
      gE.appendChild(s('path', {d: p, class: 'vw-dg-edge' + (warn ? ' warn' : ''), 'marker-end': 'url(#' + id + (warn ? '-warn' : '') + ')'}));
      if (e.label) {
        var tw = textWidth(e.label, efont);
        var g = s('g', {class: 'vw-dg-elabel' + (warn ? ' warn' : '')});
        g.appendChild(s('rect', {x: lx - tw / 2 - 6, y: ly - 10, width: tw + 12, height: 20, rx: 10}));
        var et = s('text', {x: lx, y: ly, 'text-anchor': 'middle', 'dominant-baseline': 'central'}, e.label);
        et.style.font = efont;
        g.appendChild(et);
        gL.appendChild(g);
      }
    });
    d.nodes.forEach(function (n) {
      var g = s('g', {class: 'vw-dg-node' + (n.kind ? ' ' + n.kind : '')});
      var r = n.kind === 'start' ? Math.min(n.h / 2, 18) : 6;
      g.appendChild(s('rect', {x: n.x, y: n.y, width: n.w, height: n.h, rx: r}));
      if (n.kind === 'end') g.appendChild(s('rect', {x: n.x + 3, y: n.y + 3, width: n.w - 6, height: n.h - 6, rx: 4, class: 'inner'}));
      var t = s('text', {x: n.cx, y: n.y + padY + lh / 2, 'text-anchor': 'middle'});
      n.lines.forEach(function (line, i) {
        t.appendChild(s('tspan', {x: n.cx, dy: i ? lh : 0, 'dominant-baseline': 'central'}, line));
      });
      t.style.fontSize = fs + 'px';
      g.appendChild(t);
      gN.appendChild(g);
    });
    svg.appendChild(gE); svg.appendChild(gN); svg.appendChild(gL);
    svg.style.fontFamily = c.sans;
    return svg;
  }

  // ------------------------------------------------------------------ molecule (PDB or XYZ, ball and stick)
  var CPK = {H: '#ffffff', C: '#909090', N: '#3050f8', O: '#ff0d0d', F: '#90e050', CL: '#1ff01f', BR: '#a62929', I: '#940094',
             S: '#ffff30', P: '#ff8000', B: '#ffb5b5', NA: '#ab5cf2', MG: '#8aff00', K: '#8f40d4', CA: '#3dff00', FE: '#e06633',
             ZN: '#7d80b0', CU: '#c88033', MN: '#9c7ac7', SE: '#ffa100', SI: '#f0c8a0', LI: '#cc80ff', HE: '#d9ffff', NI: '#50d050',
             CO: '#f090a0', AU: '#ffd123', AG: '#c0c0c0', PT: '#d0d0e0', AL: '#bfa6a6', TI: '#bfc2c7'};
  var COV = {H: 0.31, C: 0.76, N: 0.71, O: 0.66, F: 0.57, CL: 1.02, BR: 1.2, I: 1.39, S: 1.05, P: 1.07, B: 0.84, NA: 1.66, MG: 1.41,
             K: 2.03, CA: 1.76, FE: 1.32, ZN: 1.22, CU: 1.32, MN: 1.39, SE: 1.2, SI: 1.11, LI: 1.28, NI: 1.24, CO: 1.26, AL: 1.21};
  var TWO = {CL: 1, BR: 1, NA: 1, MG: 1, CA: 1, FE: 1, ZN: 1, CU: 1, MN: 1, SE: 1, SI: 1, LI: 1, HE: 1, NI: 1, CO: 1, AU: 1, AG: 1, PT: 1, AL: 1, TI: 1, K: 0};
  function element(sym) {
    var e = String(sym || '').replace(/[^A-Za-z]/g, '').toUpperCase();
    if (!e) return 'X';
    if (e.length >= 2 && TWO[e.slice(0, 2)]) return e.slice(0, 2);
    return e[0];
  }
  function parseMolecule(text, name) {
    var atoms = [], conect = [], lines = text.split(/\r?\n/);
    var isPdb = /\.pdb$/i.test(name || '') || lines.some(function (l) { return /^(ATOM  |HETATM)/.test(l); });
    if (isPdb) {
      var serial = {};
      for (var i = 0; i < lines.length && atoms.length < 60000; i++) {
        var l = lines[i];
        if (/^ENDMDL/.test(l) && atoms.length) break;               // the first model only
        if (/^(ATOM  |HETATM)/.test(l)) {
          var x = parseFloat(l.slice(30, 38)), y = parseFloat(l.slice(38, 46)), z = parseFloat(l.slice(46, 54));
          if (!num(x) || !num(y) || !num(z)) {                        // not column aligned: try the fields
            var f = l.trim().split(/\s+/);
            x = parseFloat(f[6]); y = parseFloat(f[7]); z = parseFloat(f[8]);
          }
          if (!num(x) || !num(y) || !num(z)) continue;
          var el = l.slice(76, 78).trim() || l.slice(12, 16).trim().replace(/^\d+/, '').slice(0, 1);
          var e = element(el);
          serial[parseInt(l.slice(6, 11), 10)] = atoms.length;
          atoms.push({e: e, x: x, y: y, z: z, het: l[0] === 'H', res: l.slice(17, 20).trim()});
        } else if (/^CONECT/.test(l)) {
          var a = parseInt(l.slice(6, 11), 10);
          [11, 16, 21, 26].forEach(function (o) {
            var b = parseInt(l.slice(o, o + 5), 10);
            if (num(a) && num(b)) conect.push([a, b]);
          });
        }
      }
      conect = conect.map(function (p) { return [serial[p[0]], serial[p[1]]]; }).filter(function (p) { return p[0] != null && p[1] != null && p[0] !== p[1]; });
    } else {
      var start = 0;
      if (/^\s*\d+\s*$/.test(lines[0] || '')) start = 2;               // count line, comment line
      for (var j = start; j < lines.length && atoms.length < 60000; j++) {
        var t = lines[j].trim().split(/\s+/);
        if (t.length < 4) continue;
        var ex = parseFloat(t[1]), ey = parseFloat(t[2]), ez = parseFloat(t[3]);
        if (!/^[A-Za-z]{1,3}\d*$/.test(t[0]) || !num(ex) || !num(ey) || !num(ez)) continue;
        atoms.push({e: element(t[0]), x: ex, y: ey, z: ez});
      }
    }
    if (!atoms.length) throw new Error('no atoms were found in the file');
    return {atoms: atoms, conect: conect};
  }
  function bondsOf(atoms, conect) {
    if (atoms.length > 15000) return conect.slice();
    var cell = 2.4, grid = {}, out = [], seen = {};
    function key(a, b, c) { return a + ',' + b + ',' + c; }
    atoms.forEach(function (a, i) {
      var k = key(Math.floor(a.x / cell), Math.floor(a.y / cell), Math.floor(a.z / cell));
      (grid[k] = grid[k] || []).push(i);
    });
    atoms.forEach(function (a, i) {
      var gx = Math.floor(a.x / cell), gy = Math.floor(a.y / cell), gz = Math.floor(a.z / cell), ra = COV[a.e] || 0.8;
      for (var dx = -1; dx <= 1; dx++) for (var dy = -1; dy <= 1; dy++) for (var dz = -1; dz <= 1; dz++) {
        var list = grid[key(gx + dx, gy + dy, gz + dz)];
        if (!list) continue;
        for (var q = 0; q < list.length; q++) {
          var j = list[q];
          if (j <= i) continue;
          var b = atoms[j], rb = COV[b.e] || 0.8;
          if (a.e === 'H' && b.e === 'H') continue;
          var d2 = (a.x - b.x) * (a.x - b.x) + (a.y - b.y) * (a.y - b.y) + (a.z - b.z) * (a.z - b.z);
          var lim = (ra + rb) * 1.15 + 0.1;
          if (d2 > 0.16 && d2 < lim * lim) { out.push([i, j]); seen[i + ':' + j] = 1; }
        }
      }
    });
    conect.forEach(function (p) { var i = Math.min(p[0], p[1]), j = Math.max(p[0], p[1]); if (!seen[i + ':' + j]) { seen[i + ':' + j] = 1; out.push([i, j]); } });
    return out;
  }
  function shade(hex, f) {                                 // f < 0 darker, > 0 lighter
    var n = parseInt(hex.slice(1), 16), r = n >> 16, g = (n >> 8) & 255, b = n & 255;
    var t = f < 0 ? 0 : 255, p = Math.abs(f);
    return 'rgb(' + Math.round(r + (t - r) * p) + ',' + Math.round(g + (t - g) * p) + ',' + Math.round(b + (t - b) * p) + ')';
  }
  function formula(atoms) {
    var c = {};
    atoms.forEach(function (a) { c[a.e] = (c[a.e] || 0) + 1; });
    var keys = Object.keys(c).sort(function (a, b) {
      var o = function (k) { return k === 'C' ? 0 : k === 'H' ? 1 : 2; };
      return o(a) - o(b) || (a < b ? -1 : 1);
    });
    return keys.map(function (k) { return (k.length === 2 ? k[0] + k[1].toLowerCase() : k) + (c[k] > 1 ? c[k] : ''); }).join(' ');
  }

  function molecule(el, item) {
    var dead = false, api = {destroy: function () { dead = true; }};
    fetchText(item.url).then(function (t) {
      if (dead) return;
      var m = parseMolecule(t, item.name || item.url);
      el.textContent = '';
      buildMolecule(el, item, m, api);
    }).catch(function (e) { if (!dead) fail(el, item, e.message); });
    return api;
  }

  function buildMolecule(el, item, m, api) {
    var atoms = m.atoms, bonds = bondsOf(atoms, m.conect), n = atoms.length;
    var big = n > 4000;
    var cx = 0, cy = 0, cz = 0;
    atoms.forEach(function (a) { cx += a.x; cy += a.y; cz += a.z; });
    cx /= n; cy /= n; cz /= n;
    var rad = 0;
    atoms.forEach(function (a) { a.x -= cx; a.y -= cy; a.z -= cz; rad = Math.max(rad, Math.sqrt(a.x * a.x + a.y * a.y + a.z * a.z)); });
    rad = Math.max(rad, 1.5);
    var R = [1, 0, 0, 0, 1, 0, 0, 0, 1];
    var st = {zoom: 1, w: 0, h: 0, auto: !reduced, touched: false, raf: 0, prev: 0, visible: false};
    function rotate(ax, ay) {                              // R <- Rx(ax) Ry(ay) R
      var cyy = Math.cos(ay), syy = Math.sin(ay), cxx = Math.cos(ax), sxx = Math.sin(ax);
      var Y = [cyy, 0, syy, 0, 1, 0, -syy, 0, cyy], X = [1, 0, 0, 0, cxx, -sxx, 0, sxx, cxx];
      R = mul(X, mul(Y, R));
    }
    function mul(A, B) {
      var o = [];
      for (var i = 0; i < 3; i++) for (var j = 0; j < 3; j++) o.push(A[i * 3] * B[j] + A[i * 3 + 1] * B[3 + j] + A[i * 3 + 2] * B[6 + j]);
      return o;
    }
    rotate(-0.35, 0.5);

    var wrap = h('div', 'vw-mol');
    var cv = h('canvas', 'vw-canvas vw-mol-canvas');
    cv.tabIndex = 0;
    cv.setAttribute('role', 'img');
    var desc = formula(atoms);
    cv.setAttribute('aria-label', (item.title || 'Molecule') + ': ' + n + ' atoms (' + desc + '), ' + bonds.length +
      ' bonds. Drag to rotate, pinch or scroll to zoom; arrow keys rotate and plus or minus zoom when focused.');
    var bar = h('div', 'vw-controls');
    var spin = btn('vw-btn', st.auto ? 'Stop turning' : 'Turn', null);
    spin.setAttribute('aria-pressed', st.auto ? 'true' : 'false');
    var reset = btn('vw-btn', 'Reset view', null);
    var zin = btn('vw-btn vw-icon', '+', 'Zoom in'), zout = btn('vw-btn vw-icon', '\u2212', 'Zoom out');
    var info = h('span', 'vw-meta', n + ' atoms, ' + bonds.length + ' bonds');
    bar.appendChild(spin); bar.appendChild(reset); bar.appendChild(zout); bar.appendChild(zin); bar.appendChild(info);
    var hint = h('p', 'vw-hint', 'Drag to turn it; pinch or scroll to zoom.');
    var legend = h('ul', 'vw-legend vw-elements');
    var counts = {};
    atoms.forEach(function (a) { counts[a.e] = (counts[a.e] || 0) + 1; });
    Object.keys(counts).sort(function (a, b) { return counts[b] - counts[a]; }).slice(0, 10).forEach(function (e) {
      var li = h('li');
      var sw = h('span', 'vw-swatch vw-ball');
      sw.style.background = CPK[e] || '#ff1493';
      li.appendChild(sw);
      li.appendChild(h('span', null, (e.length === 2 ? e[0] + e[1].toLowerCase() : e) + ' ' + counts[e]));
      legend.appendChild(li);
    });
    var txt = textFallback('Read the structure as text');
    txt.appendChild(h('p', null, n + ' atoms: ' + desc + '. ' + bonds.length + ' bonds, found from the distances between atoms' +
      (m.conect.length ? ' and the file\u2019s CONECT records' : '') + '.'));
    wrap.appendChild(cv); wrap.appendChild(bar); wrap.appendChild(legend); wrap.appendChild(hint); wrap.appendChild(txt);
    el.appendChild(wrap);

    function draw() {
      if (!st.w) return;
      var c = colors(el), W = st.w, H = st.h, ctx = cv.getContext('2d'), dpr = cv.width / W;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);
      var scale = Math.min(W, H) / 2 / (rad + 1.2) * st.zoom * 0.92, persp = rad * 4.2;
      var P = new Array(n);
      for (var i = 0; i < n; i++) {
        var a = atoms[i];
        var x = R[0] * a.x + R[1] * a.y + R[2] * a.z, y = R[3] * a.x + R[4] * a.y + R[5] * a.z, z = R[6] * a.x + R[7] * a.y + R[8] * a.z;
        var k = persp / (persp - z);
        P[i] = {x: W / 2 + x * scale * k, y: H / 2 - y * scale * k, z: z, k: k};
      }
      var items = [];
      if (!big) {
        bonds.forEach(function (b) {
          var p = P[b[0]], q = P[b[1]], mx = (p.x + q.x) / 2, my = (p.y + q.y) / 2;
          items.push({z: (p.z * 3 + q.z) / 4 - 0.01, t: 1, x1: p.x, y1: p.y, x2: mx, y2: my, e: atoms[b[0]].e, k: p.k});
          items.push({z: (q.z * 3 + p.z) / 4 - 0.01, t: 1, x1: q.x, y1: q.y, x2: mx, y2: my, e: atoms[b[1]].e, k: q.k});
        });
      }
      for (i = 0; i < n; i++) items.push({z: P[i].z, t: 0, i: i});
      items.sort(function (a, b) { return a.z - b.z; });
      var zr = rad || 1;
      ctx.lineCap = 'round';
      var outline = dark() ? 'rgba(0,0,0,0.55)' : 'rgba(20,20,20,0.45)';
      items.forEach(function (it) {
        var fog = clamp(0.55 + 0.45 * (it.z / zr + 1) / 2, 0.55, 1);
        if (it.t) {
          var col = CPK[it.e] || '#ff1493';
          var bw = Math.max(1.4, 0.2 * scale * it.k);
          ctx.globalAlpha = fog;
          ctx.strokeStyle = outline; ctx.lineWidth = bw + 1.4;
          ctx.beginPath(); ctx.moveTo(it.x1, it.y1); ctx.lineTo(it.x2, it.y2); ctx.stroke();
          ctx.strokeStyle = shade(col, -0.12); ctx.lineWidth = bw;
          ctx.beginPath(); ctx.moveTo(it.x1, it.y1); ctx.lineTo(it.x2, it.y2); ctx.stroke();
        } else {
          var a = atoms[it.i], p = P[it.i], colr = CPK[a.e] || '#ff1493';
          var r = (big ? 0.55 : (a.e === 'H' ? 0.22 : 0.18 + 0.22 * (COV[a.e] || 0.8))) * scale * p.k;
          r = Math.max(r, 1.6);
          ctx.globalAlpha = fog;
          var g = ctx.createRadialGradient(p.x - r * 0.35, p.y - r * 0.35, r * 0.1, p.x, p.y, r);
          g.addColorStop(0, shade(colr, 0.55));
          g.addColorStop(0.45, colr);
          g.addColorStop(1, shade(colr, -0.45));
          ctx.fillStyle = g;
          ctx.beginPath(); ctx.arc(p.x, p.y, r, 0, Math.PI * 2); ctx.fill();
          if (r > 2.5) { ctx.strokeStyle = outline; ctx.lineWidth = 0.8; ctx.stroke(); }
        }
      });
      ctx.globalAlpha = 1;
    }
    function loop(ts) {
      if (gone) return;
      var dt = st.prev ? Math.min(0.05, (ts - st.prev) / 1000) : 0;
      st.prev = ts;
      if (st.auto && st.visible) { rotate(0, dt * 0.45); draw(); st.raf = requestAnimationFrame(loop); }
      else st.raf = 0;
    }
    function kick() { if (!st.raf && st.auto && st.visible) { st.prev = 0; st.raf = requestAnimationFrame(loop); } }
    function stopAuto() {
      st.auto = false; st.touched = true;
      spin.textContent = 'Turn'; spin.setAttribute('aria-pressed', 'false');
    }
    spin.addEventListener('click', function () {
      st.auto = !st.auto;
      spin.textContent = st.auto ? 'Stop turning' : 'Turn';
      spin.setAttribute('aria-pressed', st.auto ? 'true' : 'false');
      kick();
    });
    reset.addEventListener('click', function () { R = [1, 0, 0, 0, 1, 0, 0, 0, 1]; rotate(-0.35, 0.5); st.zoom = 1; draw(); });
    function zoomBy(f) { st.zoom = clamp(st.zoom * f, 0.3, 8); draw(); }
    zin.addEventListener('click', function () { zoomBy(1.25); });
    zout.addEventListener('click', function () { zoomBy(0.8); });

    var ptrs = {}, pinch = 0;
    function dist() {
      var k = Object.keys(ptrs);
      if (k.length < 2) return 0;
      var a = ptrs[k[0]], b = ptrs[k[1]];
      return Math.hypot(a.x - b.x, a.y - b.y);
    }
    cv.addEventListener('pointerdown', function (e) {
      stopAuto();
      ptrs[e.pointerId] = {x: e.clientX, y: e.clientY};
      try { cv.setPointerCapture(e.pointerId); } catch (x) { /* fine */ }
      pinch = dist();
    });
    cv.addEventListener('pointermove', function (e) {
      var p = ptrs[e.pointerId];
      if (!p) return;
      var nk = Object.keys(ptrs).length;
      if (nk >= 2) {
        p.x = e.clientX; p.y = e.clientY;
        var dd = dist();
        if (pinch && dd) zoomBy(dd / pinch);
        pinch = dd;
        return;
      }
      var dx = e.clientX - p.x, dy = e.clientY - p.y;
      p.x = e.clientX; p.y = e.clientY;
      rotate(dy * 0.01, dx * 0.01);
      draw();
    });
    function up(e) { delete ptrs[e.pointerId]; pinch = dist(); }
    cv.addEventListener('pointerup', up);
    cv.addEventListener('pointercancel', up);
    // the scroll wheel zooms only once the viewer has been touched, so scrolling the page past it still scrolls the page
    cv.addEventListener('wheel', function (e) {
      if (!st.touched && !e.ctrlKey) return;
      e.preventDefault();
      zoomBy(Math.exp(-clamp(e.deltaY, -100, 100) * 0.002));
    }, {passive: false});
    cv.addEventListener('keydown', function (e) {
      var k = e.key, step = 0.12;
      if (k === 'ArrowLeft') rotate(0, -step); else if (k === 'ArrowRight') rotate(0, step);
      else if (k === 'ArrowUp') rotate(-step, 0); else if (k === 'ArrowDown') rotate(step, 0);
      else if (k === '+' || k === '=') { zoomBy(1.2); e.preventDefault(); stopAuto(); return; }
      else if (k === '-' || k === '_') { zoomBy(1 / 1.2); e.preventDefault(); stopAuto(); return; }
      else return;
      e.preventDefault(); stopAuto(); draw();
    });
    var gone = false;
    var unResize = onResize(wrap, function (w) {
      st.w = w; st.h = Math.round(clamp(w * 0.72, 240, 440));
      sizeCanvas(cv, st.w, st.h);
      draw();
    });
    var unVis = onVisible(cv, function (seen) { st.visible = seen; kick(); });
    var old = api.destroy;
    api.destroy = function () { gone = true; old(); cancelAnimationFrame(st.raf); unResize(); unVis(); };
  }

  // ------------------------------------------------------------------ entry point
  var KINDS = {image: image, video: video, table: table, trajectory: trajectory, diagram: diagram, molecule: molecule};
  function guessKind(item) {
    var n = String(item.name || item.url || '').toLowerCase().split('?')[0];
    if (/\.(mp4|webm)$/.test(n)) return 'video';
    if (/\.(pdb|xyz)$/.test(n)) return 'molecule';
    if (/\.csv$/.test(n)) return 'table';
    if (/\.json$/.test(n)) return 'diagram';
    return 'image';
  }
  function mount(el, item) {
    if (!el) return {destroy: function () {}};
    ensureStyles();
    el.textContent = '';
    el.classList.add('vw');
    item = item || {};
    if (!item.url || typeof item.url !== 'string') { fail(el, item, 'it has no address'); return {destroy: function () {}}; }
    var kind = KINDS[item.kind] ? item.kind : guessKind(item);
    el.setAttribute('data-kind', kind);
    if (kind !== 'image' && kind !== 'video') el.appendChild(h('p', 'vw-loading', 'Loading\u2026'));
    try {
      return KINDS[kind](el, item) || {destroy: function () {}};
    } catch (e) {
      fail(el, item, e && e.message);
      return {destroy: function () {}};
    }
  }
  window.StemmaViewers = {mount: mount, kinds: Object.keys(KINDS), _parseMolecule: parseMolecule, _parseCSV: parseCSV};
})();
