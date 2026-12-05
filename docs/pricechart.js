'use strict';
/* Interaktiv prisgraf (SVG). Zoom: knib med to fingre, hjul eller knapperne + og −. Panorér: træk (når der er zoomet ind).
   Tryk eller følg med fingeren: se prisen for en time. Dobbelttryk: vis alle dage. */
(function (root) {
  const NS = 'http://www.w3.org/2000/svg';
  const MIN_SPAN = 6;

  function mount(host, o) {
    const n = o.n, st = o.state;                    // st = { a, b } synligt vindue i timer fra første time (persisteres af kalderen)
    if (!(st.b > st.a)) { st.a = 0; st.b = n; }
    let sel = null, W = 0;
    const H = 232, pl = 32, pr = 6, pt = 20, pb = 40, ph = H - pt - pb;
    const pw = () => Math.max(60, W - pl - pr);
    const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
    const fmt = o.fmt, kendtN = o.kendt.findIndex((v) => !v);          // første ukendte time (-1: alle kendte)
    const firstUnknown = kendtN === -1 ? n : kendtN;

    host.innerHTML = '<div class="pc-tools" role="group" aria-label="Zoom">' +
      (o.chips || []).map((c, i) => '<button class="pc-chip" data-chip="' + i + '">' + c.navn + '</button>').join('') +
      '<span class="pc-zoom"><button class="pc-btn" data-z="-1" aria-label="Zoom ud">−</button><button class="pc-btn" data-z="1" aria-label="Zoom ind">+</button></span></div>' +
      '<div class="pc-wrap"><svg class="pc-svg" role="img" tabindex="0" aria-label="' + (o.label || 'Timepriser') + '. Brug pilene til at vælge en time og plus og minus til at zoome."></svg>' +
      '<div class="pc-tip" hidden></div></div><svg class="pc-ov" aria-hidden="true"></svg>';
    const svg = host.querySelector('.pc-svg'), tip = host.querySelector('.pc-tip'), ov = host.querySelector('.pc-ov');

    const xOf = (k) => pl + (k - st.a) / (st.b - st.a) * pw();
    const kAt = (x) => st.a + (x - pl) / pw() * (st.b - st.a);
    const setWin = (a, b) => {
      let span = clamp(b - a, Math.min(MIN_SPAN, n), n);
      a = clamp(a, 0, n - span); st.a = a; st.b = a + span;
    };
    const zoomAt = (k, f) => { const span = (st.b - st.a) * f, r = (k - st.a) / (st.b - st.a); setWin(k - r * span, k - r * span + span); };

    function draw() {
      W = host.clientWidth || 320;
      const a = st.a, b = st.b, span = b - a, bw = pw() / span;
      const k0 = Math.max(0, Math.floor(a)), k1 = Math.min(n - 1, Math.ceil(b) - 1);
      let ymax = 0.5;
      for (let k = k0; k <= k1; k++) ymax = Math.max(ymax, o.hi[k], o.md[k]);
      const stepY = ymax > 6 ? 2 : ymax > 3 ? 1 : ymax > 1.6 ? 0.5 : ymax > 0.8 ? 0.25 : 0.1;
      ymax = Math.ceil(ymax * 1.04 / stepY) * stepY;
      const y = (v) => pt + ph - v / ymax * ph;
      let s = '<defs><clipPath id="pcclip"><rect x="' + pl + '" y="0" width="' + pw() + '" height="' + (pt + ph + 2) + '"/></clipPath></defs>';
      // vandrette linjer
      let over = '';
      for (let v = stepY; v < ymax + 1e-9; v += stepY) over += '<line x1="' + pl + '" x2="' + (W - pr) + '" y1="' + y(v).toFixed(1) + '" y2="' + y(v).toFixed(1) + '" class="pc-go"/>';
      for (let v = stepY; v < ymax + 1e-9; v += stepY) s += '<line x1="' + pl + '" x2="' + (W - pr) + '" y1="' + y(v).toFixed(1) + '" y2="' + y(v).toFixed(1) + '" class="pc-g"/><text x="' + (pl - 5) + '" y="' + (y(v) + 3.5).toFixed(1) + '" text-anchor="end" class="pc-t">' + fmt(v, stepY < 0.25 ? 2 : stepY < 1 ? 2 : 0).replace(/,00$/, '') + '</text>';
      s += '<g clip-path="url(#pcclip)">';
      // din ladning
      for (let k = k0; k <= k1; k++) if (o.chosen.has(k)) s += '<rect x="' + xOf(k).toFixed(1) + '" y="' + pt + '" width="' + bw.toFixed(1) + '" height="' + ph + '" class="pc-sel"/>';
      const gap = bw > 8 ? 1.5 : bw > 4 ? 1 : 0.4;
      for (let k = k0; k <= k1; k++) {
        const x = xOf(k) + gap / 2, w = Math.max(0.6, bw - gap), kn = o.kendt[k];
        if (!kn && o.hi[k] - o.lo[k] > 0.005) s += '<rect x="' + x.toFixed(1) + '" y="' + y(o.hi[k]).toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + Math.max(1, y(o.lo[k]) - y(o.hi[k])).toFixed(1) + '" class="pc-band"/>';
        s += '<rect x="' + x.toFixed(1) + '" y="' + y(o.md[k]).toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + Math.max(0.5, pt + ph - y(o.md[k])).toFixed(1) + '" rx="' + (bw > 8 ? 2 : 0) + '" fill="' + o.color(o.md[k]) + '"' + (kn ? '' : ' fill-opacity=".62"') + (sel === k ? ' stroke="var(--ink)" stroke-width="1.5"' : '') + '/>';
        if (bw >= 24) s += '<text x="' + (x + w / 2).toFixed(1) + '" y="' + (y(Math.max(o.md[k], o.hi[k])) - 3).toFixed(1) + '" text-anchor="middle" class="pc-v">' + fmt(o.md[k], 2) + '</text>';
      }
      s += over;   // gitterlinjer oven på søjlerne, så højden kan aflæses
      // kendt/prognose
      if (firstUnknown > 0 && firstUnknown < n) {
        const xb = xOf(firstUnknown);
        s += '<line x1="' + xb.toFixed(1) + '" x2="' + xb.toFixed(1) + '" y1="' + (pt - 4) + '" y2="' + (pt + ph) + '" class="pc-k"/>';
      }
      s += '</g>';
      const lab = (txt, k, k2, anchor) => {          // etiket midt i det synlige stykke af [k, k2)
        const xa = Math.max(xOf(k), pl), xb = Math.min(xOf(k2), W - pr);
        if (xb - xa < 46) return '';
        return '<text x="' + ((xa + xb) / 2).toFixed(1) + '" y="12" text-anchor="middle" class="pc-t pc-top">' + txt + '</text>';
      };
      s += lab('Kendte priser', 0, firstUnknown) + lab('Prognose', firstUnknown, n);
      // akse: timer og dage
      const pxh = bw, stepH = [1, 2, 3, 6, 12].find((h) => h * pxh >= 30) || 12;
      let dayStart = null, dayK = null;
      for (let k = Math.ceil(a - 1e-9); k <= Math.min(n, Math.floor(b + 1e-9)); k++) {
        if (k < n && k >= 0) {
          const h = o.hour(k);
          if (h % stepH === 0 && xOf(k) >= pl - 1 && xOf(k) <= W - pr + 1) s += '<line x1="' + xOf(k).toFixed(1) + '" x2="' + xOf(k).toFixed(1) + '" y1="' + (pt + ph) + '" y2="' + (pt + ph + 4) + '" class="pc-g2"/><text x="' + xOf(k).toFixed(1) + '" y="' + (pt + ph + 15) + '" text-anchor="middle" class="pc-t">' + String(h).padStart(2, '0') + '</text>';
          if (h === 0 && k > a) s += '<line x1="' + xOf(k).toFixed(1) + '" x2="' + xOf(k).toFixed(1) + '" y1="' + pt + '" y2="' + (pt + ph + 34) + '" class="pc-day"/>';
        }
      }
      // dagsnavne midt i hver dag
      let k = 0;
      while (k < n) {
        let e = k + 1; while (e < n && o.hour(e) !== 0) e++;
        const xa = Math.max(xOf(k), pl), xb = Math.min(xOf(e), W - pr);
        if (xb > xa && e > a && k < b && xb - xa >= 30) s += '<text x="' + ((xa + xb) / 2).toFixed(1) + '" y="' + (pt + ph + 32) + '" text-anchor="middle" class="pc-t pc-dn">' + o.dayLabel(k, xb - xa) + '</text>';
        k = e;
      }
      // markør
      if (sel != null && sel >= a - 0.5 && sel < b + 0.5) {
        const xm = xOf(sel) + bw / 2;
        s += '<line x1="' + xm.toFixed(1) + '" x2="' + xm.toFixed(1) + '" y1="' + pt + '" y2="' + (pt + ph) + '" class="pc-cur"/>';
      }
      svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H); svg.setAttribute('height', H); svg.innerHTML = s;
      drawTip(bw, y); drawOv(); chips();
    }

    function drawTip(bw, y) {
      if (sel == null || sel < st.a - 0.5 || sel >= st.b + 0.5) { tip.hidden = true; return; }
      const kn = o.kendt[sel];
      tip.innerHTML = '<div class="pc-tt">' + o.timeLabel(sel) + '</div><div class="pc-tp"><b>' + fmt(o.md[sel], 2) + '</b> kr/kWh</div>' +
        '<div class="pc-tk">' + (kn ? '<span class="pc-pill good">Kendt pris</span>' : '<span class="pc-pill">Prognose</span> ' + fmt(o.lo[sel], 2) + '–' + fmt(o.hi[sel], 2)) + '</div>' + (o.detail ? o.detail(sel) : '');
      tip.hidden = false;
      const xm = xOf(sel) + bw / 2, tw = tip.offsetWidth || 150;
      tip.style.left = clamp(xm - tw / 2, 2, W - tw - 2) + 'px';
      tip.style.top = '2px';
    }

    function drawOv() {                                         // oversigt: hele perioden og det synlige vindue
      const full = st.b - st.a >= n - 0.01;
      ov.style.display = full ? 'none' : 'block';
      if (full) return;
      const w = W - pl - pr, h = 26; let s = '';
      const mx = Math.max(...o.md);
      for (let k = 0; k < n; k++) s += '<rect x="' + (pl + k / n * w).toFixed(1) + '" y="' + (h - o.md[k] / mx * (h - 2)).toFixed(1) + '" width="' + Math.max(0.5, w / n - 0.4).toFixed(1) + '" height="' + (o.md[k] / mx * (h - 2)).toFixed(1) + '" fill="' + o.color(o.md[k]) + '" opacity=".75"/>';
      s += '<rect x="' + (pl + st.a / n * w).toFixed(1) + '" y="0.5" width="' + ((st.b - st.a) / n * w).toFixed(1) + '" height="' + (h - 1) + '" class="pc-win" rx="3"/>';
      ov.setAttribute('viewBox', '0 0 ' + W + ' ' + h); ov.setAttribute('height', h); ov.innerHTML = s;
    }

    function chips() {
      host.querySelectorAll('.pc-chip').forEach((b, i) => {
        const c = o.chips[i], on = Math.abs(st.a - c.a) < 0.6 && Math.abs(st.b - c.b) < 0.6;
        b.setAttribute('aria-pressed', on);
      });
    }

    // ---- bevægelser
    const ptrs = new Map(); let g = null;
    const localX = (e) => e.clientX - svg.getBoundingClientRect().left;
    const pick = (x) => clamp(Math.floor(kAt(x)), 0, n - 1);
    svg.addEventListener('pointerdown', (e) => {
      svg.setPointerCapture(e.pointerId); ptrs.set(e.pointerId, { x: localX(e), y: e.clientY });
      if (ptrs.size === 1) g = { mode: 'one', x0: localX(e), a0: st.a, b0: st.b, moved: false, t: Date.now() };
      else if (ptrs.size === 2) { const [p, q] = [...ptrs.values()]; g = { mode: 'pinch', d0: Math.max(10, Math.abs(p.x - q.x)), cx0: (p.x + q.x) / 2, a0: st.a, b0: st.b }; g.k0 = kAt(g.cx0); }
    });
    svg.addEventListener('pointermove', (e) => {
      if (!ptrs.has(e.pointerId)) { if (e.pointerType === 'mouse') { sel = pick(localX(e)); draw(); } return; }   // mus: hold musen over grafen
      ptrs.get(e.pointerId).x = localX(e);
      if (g && g.mode === 'pinch' && ptrs.size >= 2) {
        const [p, q] = [...ptrs.values()], d = Math.max(10, Math.abs(p.x - q.x)), cx = (p.x + q.x) / 2;
        const span = clamp((g.b0 - g.a0) * g.d0 / d, Math.min(MIN_SPAN, n), n), a = g.k0 - (cx - pl) / pw() * span;
        setWin(a, a + span); draw(); return;
      }
      if (g && g.mode === 'one') {
        const dx = localX(e) - g.x0;
        if (Math.abs(dx) > 6) g.moved = true;
        if (!g.moved) return;
        if (e.pointerType === 'mouse' || g.b0 - g.a0 < n - 0.01) { const sh = -dx / pw() * (g.b0 - g.a0); setWin(g.a0 + sh, g.b0 + sh); sel = null; }   // zoomet ind: panorér
        else sel = pick(localX(e));                                                                                                   // helt udzoomet: følg fingeren
        draw();
      }
    });
    const up = (e) => {
      const had = ptrs.delete(e.pointerId);
      if (had && g && g.mode === 'one' && !g.moved) { const k = pick(localX(e)); sel = sel === k ? null : k; draw(); }
      if (ptrs.size === 0) g = null; else if (ptrs.size === 1) { const [p] = [...ptrs.values()]; g = { mode: 'one', x0: p.x, a0: st.a, b0: st.b, moved: true }; }
    };
    svg.addEventListener('pointerup', up); svg.addEventListener('pointercancel', up);
    svg.addEventListener('pointerleave', (e) => { if (e.pointerType === 'mouse' && !ptrs.size) { sel = null; draw(); } });
    svg.addEventListener('dblclick', () => { setWin(0, n); sel = null; draw(); });
    svg.addEventListener('wheel', (e) => { e.preventDefault(); zoomAt(kAt(localX(e)), Math.exp(e.deltaY * 0.0016)); draw(); }, { passive: false });
    svg.addEventListener('keydown', (e) => {
      const cur = sel == null ? Math.floor((st.a + st.b) / 2) : sel;
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') { sel = clamp(cur + (e.key === 'ArrowRight' ? 1 : -1), 0, n - 1); if (sel < st.a || sel >= st.b) setWin(sel - (st.b - st.a) / 2, sel + (st.b - st.a) / 2); }
      else if (e.key === '+' || e.key === '=') zoomAt(cur + 0.5, 0.6); else if (e.key === '-') zoomAt(cur + 0.5, 1 / 0.6); else if (e.key === 'Escape') sel = null; else return;
      e.preventDefault(); draw();
    });
    ov.addEventListener('pointerdown', (e) => { const r = ov.getBoundingClientRect(), k = (e.clientX - r.left - pl) / (W - pl - pr) * n, span = st.b - st.a; setWin(k - span / 2, k + span / 2); draw(); });
    host.addEventListener('click', (e) => {
      const c = e.target.closest('.pc-chip'), z = e.target.closest('.pc-btn');
      if (c) { const ch = o.chips[Number(c.dataset.chip)]; setWin(ch.a, ch.b); sel = null; draw(); }
      else if (z) { const mid = (st.a + st.b) / 2; zoomAt(mid, z.dataset.z === '1' ? 0.6 : 1 / 0.6); draw(); }
    });
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => { if (host.clientWidth !== W) draw(); }) : null;
    if (ro) ro.observe(host);
    draw();
    return { draw, destroy() { if (ro) ro.disconnect(); } };
  }

  const api = { mount };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.PriceChart = api;
})(typeof self !== 'undefined' ? self : this);
