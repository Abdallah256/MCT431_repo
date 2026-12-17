/* ---------- helpers (page shell adapted from the CSE482 course shell) ---------- */
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
const add = (host, tag, cls, html) => { const e = el(tag, cls, html); host.appendChild(e); return e; };
const f2 = (x, n = 2) => x.toFixed(n).replace(/^-(0(\.0*)?)$/, '$1'), pct = x => (100 * x).toFixed(1) + '%';
const clamp = (x, a, b) => Math.max(a, Math.min(b, x)), sum = a => a.reduce((s, x) => s + x, 0), mean = a => sum(a) / a.length;
const rng = seed => () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const W = {}, L = [], PARTS = [];
const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
/* ---------- the project's own rules, written once ---------- */
const hx = b => b.toString(16).padStart(2, '0'), hexs = a => a.map(hx).join(' ');
const ascii = s => [...s].map(c => c.charCodeAt(0) & 255);
/* CRC-16/CCITT: polynomial 0x1021, start 0xFFFF, as crc16() in atr.py and in both ESP32 sketches */
function crc16(d) { let c = 0xFFFF; for (const b of d) { c ^= b << 8; for (let k = 0; k < 8; k++) c = (c & 0x8000 ? (c << 1) ^ 0x1021 : c << 1) & 0xFFFF; } return c; }
const be = (v, n) => { const o = []; for (let i = n - 1; i >= 0; i--) o.push(Math.floor(v / 2 ** (8 * i)) % 256); return o; };
function atr(tid, seq, pay) { const body = [...be(tid, 2), ...be(seq, 4), ...be(pay.length, 2), ...pay], c = crc16(body); return [...body, c >> 8, c & 255]; }
const benchPay = (seq, n) => Array.from({ length: n }, (_, i) => (seq + i) % 256);
function slipEnc(f) { const o = [0xC0]; for (const b of f) { if (b === 0xC0) o.push(0xDB, 0xDC); else if (b === 0xDB) o.push(0xDB, 0xDD); else o.push(b); } o.push(0xC0); return o; }
/* statistics exactly as summarize() in bench.py */
const median = a => { const s = [...a].sort((x, y) => x - y), n = s.length; return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2; };
const nearRank = (a, p) => { const s = [...a].sort((x, y) => x - y); return s[Math.max(0, Math.min(s.length - 1, Math.ceil(p / 100 * s.length) - 1))]; };
const pstd = a => { const m = mean(a); return Math.sqrt(mean(a.map(x => (x - m) ** 2))); };
const jitter = a => a.length > 1 ? mean(a.slice(1).map((x, i) => Math.abs(x - a[i]))) : NaN;
/* SHA-256 and HMAC-SHA256 (the same results as Python's hashlib and hmac) */
function sha256(msg) {
  const K = [], H = [], isP = n => { for (let i = 2; i * i <= n; i++) if (n % i === 0) return false; return true; }; let n = 2, k = 0;
  while (k < 64) { if (isP(n)) { if (k < 8) H[k] = Math.pow(n, 1 / 2) * 2 ** 32 | 0; K[k++] = Math.pow(n, 1 / 3) * 2 ** 32 | 0; } n++; }
  const b = [...msg, 0x80]; while (b.length % 64 !== 56) b.push(0); const bits = msg.length * 8; b.push(...be(Math.floor(bits / 2 ** 32), 4), ...be(bits >>> 0, 4));
  const r = (x, s) => x >>> s | x << 32 - s, h = H.slice();
  for (let o = 0; o < b.length; o += 64) {
    const w = []; for (let i = 0; i < 16; i++) w[i] = b[o + 4 * i] << 24 | b[o + 4 * i + 1] << 16 | b[o + 4 * i + 2] << 8 | b[o + 4 * i + 3];
    for (let i = 16; i < 64; i++) { const s0 = r(w[i - 15], 7) ^ r(w[i - 15], 18) ^ w[i - 15] >>> 3, s1 = r(w[i - 2], 17) ^ r(w[i - 2], 19) ^ w[i - 2] >>> 10; w[i] = w[i - 16] + s0 + w[i - 7] + s1 | 0; }
    let [a, bb, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i++) { const t1 = hh + (r(e, 6) ^ r(e, 11) ^ r(e, 25)) + (e & f ^ ~e & g) + K[i] + w[i] | 0, t2 = (r(a, 2) ^ r(a, 13) ^ r(a, 22)) + (a & bb ^ a & c ^ bb & c) | 0; hh = g; g = f; f = e; e = d + t1 | 0; d = c; c = bb; bb = a; a = t1 + t2 | 0; }
    [a, bb, c, d, e, f, g, hh].forEach((v, i) => { h[i] = h[i] + v | 0; });
  }
  return h.flatMap(v => be(v >>> 0, 4));
}
function hmac256(key, msg) { let k = key.length > 64 ? sha256(key) : key.slice(); while (k.length < 64) k.push(0); return sha256([...k.map(x => x ^ 0x5c), ...sha256([...k.map(x => x ^ 0x36), ...msg])]); }
const utf8 = s => [...new TextEncoder().encode(s)];
/* ---------- controls ---------- */
function slider(host, label, min, max, step, val, on, fmt = x => x) {
  const s = add(host, 'label', 'sl'); s.innerHTML = `<span>${label}</span><input type="range" min="${min}" max="${max}" step="${step}" value="${val}"><output></output>`;
  const i = $('input', s), o = $('output', s), up = () => { o.textContent = fmt(+i.value); };
  i.oninput = () => { up(); on(+i.value); }; up();
  return { get v() { return +i.value; }, set v(x) { i.value = x; up(); } };
}
function seg(host, label, opts, val, on) {
  const s = add(host, 'div', 'seg', label ? `<span>${label}</span>` : ''); let cur = val;
  opts.forEach(([v, t]) => { const b = add(s, 'button', v === val ? 'on' : '', t); b.type = 'button'; b.setAttribute('aria-pressed', v === val); b.onclick = () => { cur = v; $$('button', s).forEach(x => { x.classList.toggle('on', x === b); x.setAttribute('aria-pressed', x === b); }); on(v); }; });
  return { get v() { return cur; } };
}
function inp(host, label, val, on, w = 150) { const s = add(host, 'label', 'seg', `<span>${label}</span>`), i = add(s, 'input'); i.value = val; i.style.cssText = `width:${w}px;max-width:100%;border:1px solid var(--line);border-radius:8px;padding:3px 8px;background:var(--panel2)`; i.oninput = () => on(i.value); return i; }
const btn = (host, t, on, cls = '') => { const b = add(host, 'button', 'btn ' + cls, t); b.type = 'button'; b.onclick = on; return b; };
const ctl = host => add(host, 'div', 'ctl'), row = host => add(host, 'div', 'row');
const say = host => { const d = add(host, 'div', 'say'); d.setAttribute('aria-live', 'polite'); return d; };
const note = (host, t) => add(host, 'p', 'mut', t);
/* ---------- svg ---------- */
const svg = (w, h, inner, cls = '') => `<svg class="${cls}" viewBox="0 0 ${w} ${h}" width="${w}" role="img">${inner}</svg>`;
const tx = (x, y, t, a = 'middle', cls = '') => `<text x="${x}" y="${y}" text-anchor="${a}" class="${cls}">${t}</text>`;
/* grouped bars, one value axis; groups = [{name, vals:[...]}], series = [{name, col}] */
function gbars(groups, series, { w = 560, h = 230, unit = '', fmt = x => f2(x), max, ref } = {}) {
  const m = max ?? Math.max(...groups.flatMap(g => g.vals.filter(v => v != null)), ref?.v ?? 0, 1e-9) * 1.12, b = 34, top = 14, left = 40, pw = (w - left - 6) / groups.length, ns = series.length, bw = Math.min(30, (pw - 10) / ns - 2);
  let s = ''; const y = v => h - b - v / m * (h - b - top);
  for (let k = 0; k <= 4; k++) { const v = m / 1.12 * k / 4, yy = y(v); s += `<line class="ax" x1="${left}" x2="${w - 4}" y1="${yy}" y2="${yy}" stroke-dasharray="${k ? '2 4' : ''}"/>` + tx(left - 5, yy + 4, fmt(v), 'end'); }
  if (ref) s += `<line x1="${left}" x2="${w - 4}" y1="${y(ref.v)}" y2="${y(ref.v)}" stroke="var(--ink)" stroke-dasharray="5 4"/>` + tx(w - 6, y(ref.v) - 5, ref.t, 'end');
  groups.forEach((g, i) => { const x0 = left + i * pw + (pw - ns * (bw + 2)) / 2;
    g.vals.forEach((v, j) => { if (v == null) return; const bh = Math.max(1, h - b - y(v)), x = x0 + j * (bw + 2), r = Math.min(4, bw / 2, bh);
      s += `<path d="M${x} ${h - b}v${-(bh - r)}q0 ${-r} ${r} ${-r}h${bw - 2 * r}q${r} 0 ${r} ${r}v${bh - r}z" fill="${g.col ?? series[j].col}" data-t="${g.tip ?? g.name}${ns > 1 ? ', ' + series[j].name : ''}: ${fmt(v)}${unit}"/>`; });
    s += tx(left + i * pw + pw / 2, h - 18, g.name) + (g.sub ? tx(left + i * pw + pw / 2, h - 4, g.sub, 'middle', 'mut') : ''); });
  return svg(w, h, s) + (ns > 1 ? `<div class="leg">${series.map(z => `<span><i style="background:${z.col}"></i>${z.name}</span>`).join('')}</div>` : '');
}
/* a line/dot chart of one or more series over x; ys = [{name, col, pts:[[x,y]...]}] */
function lines(ys, { w = 560, h = 220, xl = '', yl = '', ymax, xmax, dots = false, fmtx = x => f2(x, 0), fmty = y => f2(y, 0), ref } = {}) {
  const all = ys.flatMap(s => s.pts), X = xmax ?? Math.max(...all.map(p => p[0]), 1), Y = ymax ?? Math.max(...all.map(p => p[1]), 1e-9) * 1.1, left = 44, b = 34, top = 12;
  const px = x => left + x / X * (w - left - 8), py = y => h - b - Math.min(y, Y) / Y * (h - b - top);
  let s = '';
  for (let k = 0; k <= 4; k++) { const v = Y / 1.1 * k / 4; s += `<line class="ax" x1="${left}" x2="${w - 4}" y1="${py(v)}" y2="${py(v)}" stroke-dasharray="${k ? '2 4' : ''}"/>` + tx(left - 5, py(v) + 4, fmty(v), 'end'); }
  for (let k = 0; k <= 4; k++) s += tx(px(X * k / 4), h - 18, fmtx(X * k / 4));
  if (ref) s += `<line x1="${left}" x2="${w - 4}" y1="${py(ref.v)}" y2="${py(ref.v)}" stroke="var(--ink)" stroke-dasharray="5 4"/>` + tx(w - 6, py(ref.v) - 5, ref.t, 'end');
  s += tx(left + (w - left) / 2, h - 2, xl) + tx(4, 10, yl, 'start');
  ys.forEach(z => { if (!dots) s += `<polyline fill="none" stroke="${z.col}" stroke-width="2" points="${z.pts.map(p => px(p[0]) + ',' + py(p[1])).join(' ')}"/>`;
    z.pts.forEach(p => { s += `<circle cx="${px(p[0])}" cy="${py(p[1])}" r="${dots ? 3 : 2.5}" fill="${z.col}" data-t="${z.name ? z.name + ', ' : ''}${xl} ${fmtx(p[0])}: ${f2(p[1], 2)} ${p[2] || ''}"/>`; }); });
  return svg(w, h, s) + (ys.length > 1 ? `<div class="leg">${ys.map(z => `<span><i style="background:${z.col}"></i>${z.name}</span>`).join('')}</div>` : '');
}
const table = (head, rows, cls = '') => `<div class="tw"><table class="${cls}"><tr>${head.map(h => `<th>${h}</th>`).join('')}</tr>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</table></div>`;
const logBox = ls => `<div class="logs">${ls.map(l => `<div>${esc(l)}</div>`).join('')}</div>`;
const PN = { serial: 'USB serial', tcp: 'TCP', udp: 'UDP', mqtt0: 'MQTT QoS 0', mqtt1: 'MQTT QoS 1', modbus: 'Modbus TCP' }, PROTOS = Object.keys(PN);
const LINKCOL = p => p === 'serial' ? 'var(--c2)' : 'var(--c1)';
/* ---------- progress ---------- */
const DB = { k: CFG.key, d: {}, load() { try { this.d = JSON.parse(localStorage.getItem(this.k)) || {}; } catch (e) { this.d = {}; } this.d.done ??= {}; this.d.q ??= {}; }, save() { try { localStorage.setItem(this.k, JSON.stringify(this.d)); } catch (e) {} } };
const lesson = id => L.find(x => x.id === id);
function clearLesson(id) { delete DB.d.done[id]; Object.keys(DB.d.q).forEach(k => k.startsWith(id + ':') && delete DB.d.q[k]); }
/* ---------- rendering ---------- */
const shuf = (a, key) => { let s = 7; for (const ch of key) s = s * 31 + ch.charCodeAt(0) | 0; const r = rng(s), b = [...a]; for (let i = b.length - 1; i > 0; i--) { const j = Math.floor(r() * (i + 1)); [b[i], b[j]] = [b[j], b[i]]; } return b; };
/* a check is [question, [correct, wrong, ...], why]; the options are shuffled on screen */
function question(host, key, c, onRight) {
  const d = add(host, 'div', 'q', `<div class="qq">${c[0]}</div>`), why = el('div', 'why'); let tried = false;
  shuf(c[1].map((t, i) => [t, i]), key).forEach(([t, i]) => { const b = add(d, 'button', '', t); b.type = 'button';
    b.onclick = () => { if (!tried) { DB.d.q[key] = i === 0 ? 1 : 0; DB.save(); } tried = true; b.classList.add(i === 0 ? 'r' : 'x'); b.disabled = true;
      if (i === 0) { $$('button', d).forEach(x => { x.disabled = true; }); why.innerHTML = '<b>Right.</b> ' + c[2]; if (onRight) onRight(); } else why.innerHTML = '<b>Not that one.</b> Think again and pick another.'; }; });
  why.setAttribute('aria-live', 'polite'); d.appendChild(why);
}
function widget(host, o) {
  const b = add(host, 'section', 'w'); if (o.t) add(b, 'div', 'wt', o.t); const box = add(b, 'div'); box.dataset.w = o.w;
  try { W[o.w](box, o); } catch (e) { box.textContent = 'This widget failed: ' + e.message; console.error('widget', o.w, e); }
  if (o.try) add(b, 'div', 'try', '<b>Try this</b><ol>' + o.try.map(t => `<li>${t}</li>`).join('') + '</ol>');
}
function page() { const n = el('div'); $('#main').replaceChildren(n); return n; }
function pLesson(id) {
  const l = lesson(id), i = L.indexOf(l), m = page();
  add(m, 'div', 'part', PARTS[l.p].t); add(m, 'h1', '', `${i + 1}. ${l.t}`); add(m, 'p', 'lead', l.lead);
  if (l.need && l.need.length) add(m, 'p', 'need', 'Builds on: ' + l.need.map(n => `<a href="#${n}">${lesson(n).t}</a>`).join(', '));
  l.body.forEach(b => typeof b === 'string' ? add(m, 'div', '', b) : widget(m, b));
  if (l.f) add(m, 'div', 'f', l.f);
  if (l.proj) add(m, 'div', 'box pr', `<b>In your project</b><p>${l.proj}</p>${l.log ? logBox(l.log) : ''}`);
  if (l.trap) add(m, 'div', 'box no', `<b>Easy mistake</b><p>${l.trap}</p>`);
  add(m, 'h2', '', 'Check yourself'); let right = 0;
  l.chk.forEach((c, k) => question(m, `${id}:${k}`, c, () => { if (++right === l.chk.length) { DB.d.done[id] = 1; DB.save(); nav(); tick(); } }));
  add(m, 'h2', '', 'Say it out loud'); add(m, 'p', 'mut', 'Answer in your own words first, then open it and compare.');
  l.oral.forEach(([q, a]) => add(m, 'details', '', `<summary>${q}</summary><p>${a}</p>`));
  add(m, 'p', 'rec', `<b>In one sentence:</b> ${l.rec}`);
  const n = add(m, 'div', 'nav'), tk = btn(n, '', () => { if (DB.d.done[id]) delete DB.d.done[id]; else DB.d.done[id] = 1; DB.save(); nav(); tick(); });
  const tick = () => { tk.textContent = DB.d.done[id] ? '✓ Understood (click to undo)' : 'Mark as understood'; }; tick();
  btn(n, '↺ Restart this lesson', () => { clearLesson(id); DB.save(); route(); }); add(n, 'span', 'sp');
  if (i) add(n, 'a', '', '← ' + L[i - 1].t).href = '#' + L[i - 1].id;
  if (i < L.length - 1) add(n, 'a', 'p', L[i + 1].t + ' →').href = '#' + L[i + 1].id;
}
function pHome() {
  const m = page(), done = L.filter(l => DB.d.done[l.id]).length;
  add(m, 'h1', '', CFG.title); add(m, 'p', 'lead', CFG.lead);
  add(m, 'p', '', `<b>${done} of ${L.length}</b> ideas understood. A lesson is ticked when you get all its questions right, or when you tick it yourself.`);
  add(m, 'div', 'box no', '<b>What this course covers</b><p>Milestone 1 (the production line) and Milestone 2 (the protocol benchmark), as they are built in the V1.0 folder on 7 Dec 2026. The benchmark numbers are the real runs of 30 Nov 2026: 108 normal runs and 72 fault runs at 64 B and 10 messages/s. The other 360 fault runs (all sizes and rates) were not made yet, so no lesson shows them. Numbers from the simulator are always called simulator numbers.</p>');
  const n = add(m, 'div', 'nav'), nx = L.find(l => !DB.d.done[l.id]) || L[0];
  add(n, 'a', 'p', (done ? 'Continue: ' : 'Start: ') + nx.t + ' →').href = '#' + nx.id; add(n, 'a', '', 'Quick review').href = '#review'; add(n, 'a', '', 'Glossary').href = '#glossary'; add(n, 'a', '', 'Oral exam questions').href = '#oral';
  PARTS.forEach((P, k) => { const ls = L.filter(l => l.p === k), d = ls.filter(l => DB.d.done[l.id]).length, c = add(m, 'div', 'pt'), hd = add(c, 'div', '', `<h3>${P.t}</h3><span class="mut">${d} / ${ls.length}</span>`);
    if (ls.some(l => DB.d.done[l.id] || Object.keys(DB.d.q).some(q => q.startsWith(l.id + ':')))) btn(hd, '↺ Restart part', () => { if (confirm(`Clear your progress in "${P.t}"?`)) { ls.forEach(l => clearLesson(l.id)); DB.save(); nav(); pHome(); } });
    add(c, 'div', 'mut', P.d); add(c, 'div', 'ls', ls.map(l => `<a class="${DB.d.done[l.id] ? 'dn' : ''}" href="#${l.id}">${DB.d.done[l.id] ? '✓ ' : ''}${l.t}</a>`).join('')); });
  if (done || Object.keys(DB.d.q).length) btn(add(m, 'div', 'nav'), 'Reset all progress', () => { if (confirm('Clear all progress? This cannot be undone.')) { DB.d.done = {}; DB.d.q = {}; DB.save(); nav(); pHome(); } });
}
function pReview() {
  const m = page(); add(m, 'h1', '', 'Quick review'); let all = [];
  L.forEach(l => { if (DB.d.done[l.id]) l.chk.forEach((c, k) => all.push([l, c, `${l.id}:${k}`])); });
  if (!all.length) return void add(m, 'p', 'lead', 'Finish a lesson first. Then this page mixes questions from everything you finished, starting with the ones you got wrong.');
  add(m, 'p', 'lead', 'Up to ten mixed questions from the lessons you finished. The ones you missed come first.');
  all.map(x => [x, Math.random() - (DB.d.q[x[2]] === 0 ? 1 : 0)]).sort((a, b) => a[1] - b[1]).slice(0, 10).forEach(([[l, c, k]]) => { add(m, 'p', 'mut', `From <a href="#${l.id}">${l.t}</a>`).style.margin = '18px 0 -6px'; question(m, k, c); });
  btn(add(m, 'div', 'nav'), 'New questions', () => { pReview(); scrollTo(0, 0); });
}
function pGloss() {
  const m = page(); add(m, 'h1', '', 'Glossary'); add(m, 'p', 'lead', 'Every term in one plain sentence. Click a term to open the lesson that teaches it.');
  const i = add(m, 'input'); i.placeholder = 'Find a term'; i.setAttribute('aria-label', 'Find a term'); i.style.cssText = 'width:100%;max-width:380px;padding:8px 12px;margin-bottom:12px;border:1px solid var(--line);border-radius:9px;background:var(--panel)';
  const t = add(m, 'div', 'tw'), go = () => { const q = i.value.toLowerCase(); t.innerHTML = '<table>' + [...GLOSS].sort((a, b) => a[0].localeCompare(b[0])).filter(g => (g[0] + g[1]).toLowerCase().includes(q)).map(g => `<tr><th>${g[2] ? `<a href="#${g[2]}">${g[0]}</a>` : g[0]}</th><td>${g[1]}</td></tr>`).join('') + '</table>'; }; i.oninput = go; go();
}
function pOral() { const m = page(); add(m, 'h1', '', 'Oral exam questions'); add(m, 'p', 'lead', 'Every "say it out loud" question, in order. Speak your answer before you open it.'); PARTS.forEach((P, k) => { add(m, 'h2', '', P.t); L.filter(l => l.p === k).forEach(l => l.oral.forEach(([q, a]) => add(m, 'details', '', `<summary>${q}</summary><p>${a} <a href="#${l.id}">Go to the lesson</a></p>`))); }); }
const hid = () => location.hash.slice(1) || 'home';
function nav() {
  const q = $('#find').value.toLowerCase(), cur = hid(), n = $('#nav'); n.innerHTML = '';
  const lk = (id, t, d) => { add(n, 'a', id === cur ? 'on' : '', `<span class="d">${d ? '✓' : ''}</span><span>${t}</span>`).href = '#' + id; };
  if (!q) [['home', 'Home'], ['review', 'Quick review'], ['glossary', 'Glossary'], ['oral', 'Oral exam questions']].forEach(([i, t]) => lk(i, t));
  PARTS.forEach((P, k) => { const ls = L.filter(l => l.p === k && (!q || (l.t + ' ' + l.lead + ' ' + l.body.filter(b => typeof b === 'string').join(' ') + ' ' + (l.proj || '')).toLowerCase().includes(q))); if (ls.length) { add(n, 'h4', '', P.t); ls.forEach(l => lk(l.id, l.t, DB.d.done[l.id])); } });
  if (q && !n.children.length) add(n, 'p', 'mut', 'No lesson mentions that.');
  $('#pb').style.width = 100 * L.filter(l => DB.d.done[l.id]).length / L.length + '%';
}
function route() {
  const id = hid(); $('.app').classList.remove('menu'); $('#tip').style.display = 'none';
  ({ home: pHome, review: pReview, glossary: pGloss, oral: pOral }[id] || (lesson(id) ? () => pLesson(id) : pHome))(); nav(); scrollTo(0, 0);
  const on = $('#nav a.on'); if (on) on.scrollIntoView({ block: 'nearest' });
  document.title = lesson(id) ? lesson(id).t + ' · ' + CFG.short : CFG.title;
}
function boot() {
  DB.load(); const root = document.documentElement; root.dataset.theme = DB.d.theme || (matchMedia('(prefers-color-scheme:dark)').matches ? 'dark' : 'light');
  document.body.innerHTML = `<div class="app"><button class="ib open" id="op" aria-label="Show the menu">☰</button><aside class="side"><div class="brand"><b>${CFG.title}</b><button class="ib" id="th" aria-label="Switch light or dark">◐</button><button class="ib" id="cl" aria-label="Hide the menu">«</button></div><div class="bar"><i id="pb"></i></div><input id="find" placeholder="Search the lessons" aria-label="Search the lessons"><nav id="nav"></nav></aside><main class="main" id="main"></main></div><div id="tip"></div>`;
  const app = $('.app'), small = () => innerWidth <= 820; if (DB.d.side) app.classList.add('collapsed');
  $('#cl').onclick = () => { if (small()) app.classList.remove('menu'); else { app.classList.add('collapsed'); DB.d.side = 1; DB.save(); } };
  $('#op').onclick = () => { if (small()) app.classList.add('menu'); else { app.classList.remove('collapsed'); DB.d.side = 0; DB.save(); } };
  $('#main').addEventListener('pointerdown', () => app.classList.remove('menu'));
  $('#th').onclick = () => { root.dataset.theme = DB.d.theme = root.dataset.theme === 'dark' ? 'light' : 'dark'; DB.save(); };
  $('#find').oninput = nav; addEventListener('hashchange', route);
  const tip = $('#tip'); document.addEventListener('pointermove', e => { const t = e.target.closest && e.target.closest('[data-t]'); tip.style.display = t ? 'block' : 'none'; if (t) { tip.textContent = t.dataset.t; tip.style.left = Math.min(e.clientX + 12, innerWidth - 270) + 'px'; tip.style.top = e.clientY + 16 + 'px'; } });
  route();
}
