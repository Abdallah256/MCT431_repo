/* ===== widgets, parts 5-6: reliable messages and the production line ===== */
W.ids = box => {
  const E = Date.UTC(2026, 0, 1); let t = Date.UTC(2026, 11, 7, 1, 31, 3, 900), last = 0, lastM = 0, log = [];
  const idAt = ms => 1e9 + Math.floor((ms - E) / 100);
  const c = ctl(box); const i = inp(c, 'Time (UTC)', new Date(t).toISOString().slice(0, 21).replace('T', ' '), v => { const d = Date.parse(v.replace(' ', 'T') + 'Z'); if (!isNaN(d)) { t = d; go(); } }, 210);
  const c2 = ctl(box);
  btn(c2, 'Web page: press a button', () => { last = Math.max(last + 1, idAt(t)); log.push(`web page → ${last}`); go(); }, 'p');
  btn(c2, 'MQTT tool: send a command', () => { lastM = idAt(t); log.push(`MQTT tool → ${lastM}`); go(); });
  btn(c2, '+0.1 s', () => { t += 100; i.value = new Date(t).toISOString().slice(0, 21).replace('T', ' '); go(); }); btn(c2, '↺ Clear', () => { log = []; last = lastM = 0; go(); });
  const s = say(box), out = add(box, 'div');
  function go() {
    const tenths = Math.floor((t - E) / 100), id = 1e9 + tenths, end = new Date(E + (2 ** 32 - 1 - 1e9) * 100);
    s.innerHTML = `${new Date(t).toISOString().slice(0, 21).replace('T', ' ')} UTC is <b>${tenths.toLocaleString('en')}</b> tenths of a second after 1 Jan 2026, so the command id is 1 000 000 000 + ${tenths} = <b>${id}</b>. Ids stay below 2<sup>32</sup> (32 bits, what the ESP32s store) until ${end.toISOString().slice(0, 10)}.`;
    const dupe = log.length > 1 && new Set(log.map(x => x.split('→ ')[1])).size < log.length;
    out.innerHTML = log.length ? `<div class="logs">${log.map(esc).map(x => `<div>${x}</div>`).join('')}</div>` + (dupe ? '<p class="bad" style="margin-top:6px"><b>Two commands got the same id.</b> The gateway would run the second as a duplicate of the first, so it would not run.</p>' : '') : '';
  }
  go();
};
/* ESP32 B's command handling, the same checks and order as handleConfig/handleJob in station_b.ino */
W.stages = box => {
  let B = { N: 0, K: 0, ms: 0, last: 0, job: 0, hist: [] }, cid = 1293814639, log = [], N = 5, K = 2, ms = 900, part = 866;
  const send = (text, fn) => { const r = fn(); log.push([text, r]); go(); };
  const c = ctl(box); inp(c, 'N', N, v => { N = +v; }, 60); inp(c, 'K', K, v => { K = +v; }, 60); inp(c, 'inspect ms', ms, v => { ms = +v; }, 70);
  btn(c, 'Send CONFIG', () => { cid++; const id = cid; send(`CONFIG ${id} ${N} ${K} ${ms}`, () => {
    const r = ['RCVD ' + id]; if (id === B.last) return r.concat(['OK ' + id, 'DONE ' + id]);
    if (!(Number.isInteger(N) && N >= 1 && N <= 10000)) return r.concat([`BAD ${id} N must be 1..10000`]); if (!(Number.isInteger(K) && K >= 0 && K <= 10000)) return r.concat([`BAD ${id} K must be 0..10000`]);
    if (!(Number.isInteger(ms) && ms >= 0 && ms <= 60000)) return r.concat([`BAD ${id} inspect_ms must be 0..60000`]); B = { ...B, N, K, ms, last: id }; return r.concat(['OK ' + id, 'DONE ' + id]); }); }, 'p');
  const c2 = ctl(box); inp(c2, 'Part id', part, v => { part = +v; }, 80);
  btn(c2, 'Send JOB', () => { const id = part; send(`JOB ${id}`, () => { const r = ['RCVD ' + id], h = B.hist.find(x => x[0] === id);
    if (h) return r.concat(['OK ' + id, `DONE ${id} ${h[1]}`]); if (id === B.job) return r.concat(['OK ' + id]); if (!B.N) return r.concat([`BAD ${id} not configured`]); if (B.job) return r.concat([`BAD ${id} busy`]);
    B.job = id; return r.concat(['OK ' + id, '(inspecting…)']); }); });
  btn(c2, 'B finishes the inspection', () => { if (!B.job) { log.push(['(nothing to finish)', []]); return go(); } const id = B.job, v = (id + B.K) % B.N ? 'PASS' : 'FAIL'; B.hist = [[id, v], ...B.hist].slice(0, 16); B.job = 0; log.push([`(${B.ms} ms later)`, [`DONE ${id} ${v}`]]); go(); });
  btn(c2, 'Reset B (power off and on)', () => { B = { N: 0, K: 0, ms: 0, last: 0, job: 0, hist: [] }; log.push(['(B restarted: rule and memory are gone)', []]); go(); });
  const s = say(box), out = add(box, 'div');
  const meaning = a => a.startsWith('RCVD') ? '1 delivery: it arrived' : a.startsWith('OK') ? '2 acceptance: valid, will do it' : a.startsWith('BAD') ? '2 rejected: ' + a.split(' ').slice(2).join(' ') : a.startsWith('DONE') ? '3 completion' + (a.split(' ')[2] ? ': ' + a.split(' ')[2] : '') : '';
  function go() {
    out.innerHTML = log.length ? `<div class="logs">${log.slice(-6).map(([q, r]) => `<div><b>→ ${esc(q)}</b></div>` + r.map(a => `<div>&nbsp;&nbsp;← ${esc(a)} <span class="mut">${meaning(a)}</span></div>`).join('')).join('')}</div>` : '';
    s.innerHTML = `ESP32 B now: ${B.N ? `rule N = ${B.N}, K = ${B.K}, ${B.ms} ms per inspection` : '<b>no rule yet</b>'}; ${B.job ? `inspecting part ${B.job}` : 'idle'}; remembers ${B.hist.length} finished job${B.hist.length === 1 ? '' : 's'}.`;
  }
  go(); note(box, 'Same checks, in the same order, as ESP32 B\'s program. Each CONFIG gets a new id here, as each operator command does.');
};
W.retry = box => {
  let never = false, lostFirst = false; const c = ctl(box), sl = slider(c, 'B answers after', 0, 2500, 50, 300, go, v => v + ' ms');
  seg(c, 'B', [[false, 'answers'], [true, 'never answers']], false, v => { never = v; go(); }); seg(c, 'First copy', [[false, 'arrives'], [true, 'is lost']], false, v => { lostFirst = v; go(); });
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const d = sl.v, sends = [], answers = []; let acc = null;
    for (let k = 0; k < 3; k++) { const t = 1000 * k; if (acc != null && acc <= t) break; sends.push(t); if (!never && !(k === 0 && lostFirst)) { answers.push(t + d); if (acc == null || t + d < acc) acc = t + d; } }
    if (acc != null && acc >= 1000 * sends.length) acc = null;
    const X = 4000, px = v => 30 + v / X * 370; let g = `<line class="ax" x1="30" x2="400" y1="70" y2="70"/>`;
    for (let k = 0; k <= 4; k++) g += tx(px(1000 * k), 92, k + ' s');
    sends.forEach((t, k) => { g += `<path d="M${px(t)} 64 l-6 -14 h12 z" fill="var(--c1)" data-t="copy ${k + 1} sent at ${t} ms"/>` + tx(px(t), 44, `copy ${k + 1}`); });
    answers.filter(t => t <= X).forEach(t => { g += `<circle cx="${px(t)}" cy="70" r="6" fill="var(--c3)" data-t="B's OK arrives at ${t} ms"/>`; });
    if (acc == null) g += `<line x1="${px(3000)}" x2="${px(3000)}" y1="30" y2="80" stroke="var(--bad)" stroke-width="3"/>` + tx(px(3000), 22, 'FAULT', 'middle', 't');
    else g += `<line x1="${px(acc)}" x2="${px(acc)}" y1="30" y2="80" stroke="var(--good)" stroke-width="3"/>` + tx(Math.min(px(acc), 370), 22, 'accepted', 'middle', 't');
    pic.innerHTML = svg(420, 100, g) + '<div class="leg"><span><i style="background:var(--c1)"></i>copy sent</span><span><i style="background:var(--c3)"></i>B\'s OK arrives</span></div>';
    const extra = answers.filter(t => acc != null && t > acc).length;
    s.innerHTML = acc == null ? `No OK within 1 s, three times: copies at ${sends.map(t => t / 1000 + ' s').join(', ')}. After the third wait the gateway gives up: <b>Fault at 3 s</b>.` : `${sends.length} cop${sends.length > 1 ? 'ies' : 'y'} sent (at ${sends.map(t => t / 1000 + ' s').join(', ')}). <b>Accepted at ${f2(acc / 1000)} s.</b>` + (sends.length > 1 ? ` B received the same id ${sends.length - (lostFirst ? 1 : 0)} time${sends.length - (lostFirst ? 1 : 0) > 1 ? 's' : ''}; it does the work once and only answers the repeat.` : '') + (extra ? ` A later OK for the same id is simply not needed.` : '');
  }
  go(); note(box, 'Your gateway\'s numbers: wait 1.0 s for the OK, at most 3 copies. The inspection itself then has its own time limit (inspection time + 2 s).');
};
W.history = box => {
  let slots = Array(16).fill(null), next = 0, part = 866, out2 = ''; const c = ctl(box);
  btn(c, 'B finishes the next job', () => { slots[next] = [part, (part + 2) % 5 ? 'PASS' : 'FAIL']; next = (next + 1) % 16; out2 = `Job ${part} finished and was written in slot ${(next + 15) % 16}.`; part++; go(); }, 'p');
  btn(c, 'Finish 5 more', () => { for (let k = 0; k < 5; k++) { slots[next] = [part, (part + 2) % 5 ? 'PASS' : 'FAIL']; next = (next + 1) % 16; part++; } out2 = `Jobs up to ${part - 1} finished.`; go(); });
  let ask = 866; inp(c, 'Repeat JOB', ask, v => { ask = +v; }, 80);
  btn(c, 'Send it again', () => { const h = slots.find(x => x && x[0] === ask); out2 = h ? `JOB ${ask} again: found in the memory, answered <b>DONE ${ask} ${h[1]}</b> without inspecting it twice.` : ask < part ? `JOB ${ask} again: <b class="bad">no longer in the memory</b> (16 newer jobs overwrote it), so B would inspect it again.` : `JOB ${ask} has not been finished yet.`; go(); });
  const g = add(box, 'div', 'bytes'), s = say(box);
  function go() { g.innerHTML = slots.map((x, k) => `<span class="${k === next ? 'w' : x ? 'k1' : ''}">${x ? x[0] : '–'}<small>${k === next ? 'next' : 'slot ' + k}</small></span>`).join(''); s.innerHTML = out2 || 'B keeps its last 16 finished jobs. The marked slot is overwritten next.'; }
  go(); note(box, 'Rule used for the verdicts: N = 5, K = 2, as in the Nov 30 batch.');
};
W.hb = box => {
  const c = ctl(box), sl = slider(c, 'Station goes silent at', 0.1, 6, 0.1, 2.2, go, v => f2(v, 1) + ' s'), sp = slider(c, 'Its heartbeats start at', 0, 0.9, 0.1, 0, go, v => f2(v, 1) + ' s'), pic = add(box, 'div'), s = say(box);
  function go() {
    const q = sl.v, ph = sp.v, lastHb = q >= ph ? ph + Math.floor(q - ph + 1e-9) : 0; let det = null;
    for (let t = 0.5; t <= 12; t += 0.5) if (t - lastHb >= 3.0 - 1e-9) { det = t; break; }
    const X = 10, px = v => 20 + v / X * 390; let g = `<line class="ax" x1="20" x2="410" y1="50" y2="50"/>`;
    for (let k = 0; k <= X; k += 2) g += tx(px(k), 92, k + ' s');
    for (let k = ph; k <= lastHb + 1e-9; k++) g += `<rect x="${px(k) - 3}" y="34" width="6" height="16" rx="2" fill="var(--c1)" data-t="heartbeat at ${f2(k, 1)} s"/>`;
    for (let t = 0.5; t <= X; t += 0.5) g += `<line x1="${px(t)}" x2="${px(t)}" y1="56" y2="62" stroke="var(--ink3)"/>`;
    g += `<line x1="${px(q)}" x2="${px(q)}" y1="24" y2="70" stroke="var(--c2)" stroke-width="2" stroke-dasharray="4 3"/>` + tx(px(q), 18, 'silent');
    if (det != null && det <= X) g += `<line x1="${px(det)}" x2="${px(det)}" y1="24" y2="70" stroke="var(--bad)" stroke-width="3"/>` + tx(Math.min(px(det), 385), 82, 'offline', 'middle', 't');
    pic.innerHTML = svg(420, 98, g) + '<div class="leg"><span><i style="background:var(--c1)"></i>heartbeat (every 1 s)</span><span><i style="background:var(--ink3)"></i>gateway check (every 0.5 s)</span></div>';
    s.innerHTML = `Last heartbeat at ${f2(lastHb, 1)} s. At ${f2(det, 1)} s the gateway sees ${f2(det - lastHb, 1)} s without any message (3 s or more), so the station is offline: <b>${f2(det - q, 1)} s after it really went silent</b>.`;
  }
  go(); note(box, 'Your constants: heartbeat every 1 s, offline after 3 s of silence, status check twice a second.');
};
W.stale = box => {
  let pend = new Set(), log = []; const c = ctl(box);
  btn(c, 'Send JOB 869', () => { pend.add('JOB 869'); log.push('→ JOB 869 sent; waiting for its replies'); go(); }, 'p');
  btn(c, 'Give up after 3 tries', () => { if (pend.delete('JOB 869')) log.push('3 tries without an answer: JOB 869 removed from the waiting list. FAULT.'); else log.push('Nothing to give up.'); go(); });
  btn(c, 'OK 869 arrives', () => { log.push(pend.has('JOB 869') ? '← OK 869: matches a waiting command, accepted.' : '← OK 869: <b>no command with this id is waiting</b>, ignored as stale.'); go(); });
  btn(c, '↺ Clear', () => { pend = new Set(); log = []; go(); });
  const s = say(box), out = add(box, 'div');
  function go() { s.innerHTML = `Waiting for replies to: <b>${[...pend].join(', ') || 'nothing'}</b>.` + (log.length ? '<br>' + log.slice(-3).join('<br>') : ''); out.innerHTML = '<p class="mut" style="margin:10px 0 4px">The same thing in your real log (30 Nov 2026):</p>' + logBox(A.faultStory.filter(l => /869/.test(l)).slice(0, 9)); }
  go();
};
W.fsm = box => {
  let st = 'Idle', mode = 'production', before = null, msg = 'The line is Idle.';
  const act = { Start: () => mode !== 'production' ? 'switch to Production mode first' : st !== 'Idle' ? `cannot start while ${st}: press Stop first` : (st = 'Running', 'batch started'),
    Pause: () => st !== 'Running' ? `cannot pause while ${st}` : (st = 'Paused', 'paused'), Resume: () => st !== 'Paused' ? `cannot resume while ${st}` : (st = 'Running', 'running again'),
    Stop: () => st === 'Idle' ? 'already Idle' : (st = 'Idle', 'stopped: the batch report is written'),
    'A station goes offline': () => (st === 'Running' || st === 'Paused') ? (before = st, st = 'Fault', 'FAULT: safe state, the batch is kept') : `nothing happens while ${st}: no batch to protect`,
    'Both answer again (1 s)': () => st !== 'Fault' ? 'nothing to recover' : (st = before, `RECOVERED: back to ${before}`),
    'Last part inspected': () => st !== 'Running' ? `no batch is running` : (st = 'Idle', 'batch complete: report written'),
    'Switch mode': () => st !== 'Idle' ? 'the mode can only change while Idle and no benchmark is running' : (mode = mode === 'production' ? 'benchmark' : 'production', `${mode} mode`) };
  const c = ctl(box), pic = add(box, 'div'), s = say(box);
  Object.keys(act).forEach(k => btn(c, k, () => { const was = st; const r = act[k](); msg = `${k}: ${st !== was || /mode$/.test(r) ? '<b class="ok">' + r + '</b>' : '<b class="bad">refused: ' + r + '</b>'}`; go(); }));
  function go() {
    const P = { Idle: [60, 40], Running: [210, 40], Paused: [360, 40], Fault: [210, 130] }; let g = '';
    const arr = (a, b) => { const [x1, y1] = P[a], [x2, y2] = P[b]; g += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="var(--line)" stroke-width="2"/>`; };
    arr('Idle', 'Running'); arr('Running', 'Paused'); arr('Running', 'Fault'); arr('Paused', 'Fault');
    Object.entries(P).forEach(([k, [x, y]]) => { const on = k === st; g += `<rect x="${x - 52}" y="${y - 20}" width="104" height="40" rx="20" fill="${on ? 'var(--acc)' : 'var(--panel2)'}" stroke="${on ? 'var(--acc)' : 'var(--line)'}" stroke-width="2"/><text x="${x}" y="${y + 5}" text-anchor="middle" style="fill:${on ? 'var(--on)' : 'var(--ink)'};font-weight:600">${k}${on ? ' ●' : ''}</text>`; });
    pic.innerHTML = svg(420, 160, g); s.innerHTML = `${msg} Now: <b>${st}</b>, ${mode} mode.`;
  }
  go(); note(box, 'Same states, rules and refusal texts as the gateway. Stop works from every state except Idle.');
};
W.rule = box => {
  let N = 5, K = 2, first = 866; const c = ctl(box);
  slider(c, 'N', 1, 20, 1, N, v => { N = v; go(); }); slider(c, 'K', 0, 20, 1, K, v => { K = v; go(); }); inp(c, 'First part', first, v => { first = Math.max(0, Math.floor(+v) || 0); go(); }, 80);
  const g = add(box, 'div', 'bytes'), s = say(box);
  function go() {
    const ids = Array.from({ length: 60 }, (_, k) => first + k), fail = ids.filter(p => (p + K) % N === 0);
    g.innerHTML = ids.map(p => { const r = (p + K) % N; return `<span class="${r ? '' : 'b'}" data-t="(${p} + ${K}) mod ${N} = ${r}: ${r ? 'PASS' : 'FAIL'}">${p}<small>${r ? 'pass' : 'FAIL'}</small></span>`; }).join('');
    const ex = fail[0]; s.innerHTML = `Parts ${first}..${first + 59} with N = ${N}, K = ${K}: <b>${fail.length} FAIL</b> and ${60 - fail.length} PASS.` + (ex != null ? ` For example (${ex} + ${K}) mod ${N} = 0, so ${ex} fails.` : '') + ` About 1 in ${N} parts fails, whatever K is.`;
  }
  go();
};
W.batchform = box => {
  const v = { target: 60, capacity: 5, cycle_ms: 400, N: 5, K: 2, inspect_ms: 900, next: 866 }; const c = ctl(box);
  [['target', 'Parts'], ['capacity', 'Queue places'], ['cycle_ms', 'Cycle ms'], ['N', 'N'], ['K', 'K'], ['inspect_ms', 'Inspect ms'], ['next', 'next_id.txt holds']].forEach(([k, t]) => inp(c, t, v[k], x => { v[k] = Number(x); go(); }, 70));
  const s = say(box);
  function go() {
    const ok = (x, a, b) => Number.isInteger(x) && x >= a && x <= b, id = 1293814639;
    const nf = { target: 'Parts', capacity: 'Queue places', cycle_ms: 'Cycle ms', N: 'N', K: 'K', inspect_ms: 'Inspect ms', next: 'next_id.txt' }, ni = Object.keys(v).find(k => !Number.isInteger(v[k]));
    if (ni) return void (s.innerHTML = `<b class="bad">Refused by the gateway:</b> ${nf[ni]} must be a whole number. Nothing is sent to the stations.`);
    if (!(ok(v.target, 1, 1000) && ok(v.capacity, 1, 100) && ok(v.cycle_ms, 50, 60000))) return void (s.innerHTML = '<b class="bad">Refused by the gateway:</b> need target 1-1000, capacity 1-100, cycle time 50-60000 ms. Nothing is sent to the stations.');
    const bad = !ok(v.N, 1, 10000) ? 'N must be 1..10000' : !ok(v.K, 0, 10000) ? 'K must be 0..10000' : !ok(v.inspect_ms, 0, 60000) ? 'inspect_ms must be 0..60000' : '';
    if (bad) return void (s.innerHTML = `1. CONFIG ${id} ${v.N} ${v.K} ${v.inspect_ms} → ESP32 B answers <b class="bad">BAD ${id} ${bad}</b>. The start is refused; ESP32 A never starts.`);
    const last = v.next + v.target - 1; let fails = 0;
    if (v.next < 1 || last >= 1e9) return void (s.innerHTML = `1. To ESP32 B: <b>CONFIG ${id} ${v.N} ${v.K} ${v.inspect_ms}</b> → accepted.<br>2. <b class="bad">The gateway cannot reserve the part ids:</b> they must stay between 1 and 999 999 999, below the operator id range. The start fails.`); for (let p = v.next; p <= last; p++) if ((p + v.K) % v.N === 0) fails++;
    s.innerHTML = `1. To ESP32 B: <b>CONFIG ${id} ${v.N} ${v.K} ${v.inspect_ms}</b> → accepted.<br>2. The gateway reserves part ids ${v.next}..${last} (next_id.txt becomes ${last + 1}).<br>3. To ESP32 A: <b>START ${id} ${v.next} ${v.target} ${v.cycle_ms}</b>.<br>When it ends, the report will say: target ${v.target}, produced ${v.target}, inspected ${v.target}, accepted ${v.target - fails}, rejected ${fails} (if no part is lost).`;
  }
  go(); note(box, 'The command id 1293814639 is the one from the simulator test of 7 Dec 2026. Same limits as the gateway and ESP32 B.');
};
W.queue = box => {
  const c = ctl(box), sc = slider(c, 'A makes a part every', 100, 2000, 50, 400, go, v => v + ' ms'), si = slider(c, 'B inspects for', 100, 2000, 50, 900, go, v => v + ' ms'), sq = slider(c, 'Queue places', 1, 10, 1, 5, go);
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const cyc = sc.v, ins = si.v, cap = sq.v, target = 60, GAP = 50, pts = []; let t = 0, made = 0, held = null, madeAt = 0, retryAt = 0, q = [], bBusyUntil = -1, bJob = null, nextJobAt = 0, fulls = 0, firstFull = null, blocked = 0, done = 0;
    while (done < target && t < 600000) {
      if (bJob != null && t >= bBusyUntil) { bJob = null; done++; nextJobAt = t + GAP; }
      if (bJob == null && q.length && t >= nextJobAt) { bJob = q.shift(); bBusyUntil = t + ins; }
      if (held == null && made < target && t - madeAt >= cyc) { made++; held = made; madeAt = t; retryAt = t; }
      if (held != null && t >= retryAt) { if (q.length < cap) { q.push(held); held = null; } else { fulls++; if (firstFull == null) firstFull = held; retryAt = t + 100; } }
      if (held != null) blocked += 10;
      if (t % 100 === 0) pts.push([t / 1000, q.length]);
      t += 10;
    }
    pic.innerHTML = lines([{ name: 'parts waiting', col: 'var(--c1)', pts }], { xl: 'time (s)', yl: 'parts in the queue', ymax: cap + 0.5, fmtx: x => f2(x, 0), fmty: y => f2(y, 0), w: 420, h: 190, ref: { v: cap, t: 'full' } });
    s.innerHTML = `60 parts take <b>${f2(t / 1000, 1)} s</b>. ` + (fulls ? `The queue filled up: first "FULL" for part #${firstFull}, ${fulls} FULL answers in total, and A held a finished part for ${f2(blocked / 1000, 1)} s. B, the slower station, sets the pace.` : `The queue never filled: B is fast enough, so parts wait little and A is never blocked.`);
  }
  go(); note(box, 'Simplified simulation of your rules: A holds a part until it is queued and asks again every 100 ms after FULL; B takes one part at a time with about 50 ms of messaging between jobs (as in the log). No lost messages.');
};
W.recover = box => {
  const c = ctl(box), sm = slider(c, 'Parts made before the fault', 0, 60, 1, 9, go), si = slider(c, 'Parts already inspected', 0, 60, 1, 3, go), s = say(box), out = add(box, 'div');
  function go() {
    const first = 866, target = 60, made = sm.v, insp = Math.min(si.v, made), waiting = made - insp;
    s.innerHTML = `Recovery, step 1: <b>CONFIG &lt;new id&gt; 5 2 900</b> to B (it may have forgotten the rule). ` + (waiting ? `Step 2: B gets the ${waiting} waiting part${waiting > 1 ? 's' : ''} again, oldest first: part ${first + insp} (the interrupted one)${waiting > 1 ? ` to ${first + made - 1}` : ''}. ` : '') + (made < target ? `Step 3: <b>START &lt;id&gt; ${first + made} ${target - made} 400</b> to A: make the ${target - made} parts not made yet, from part ${first + made}.` : 'All 60 parts were already made, so A needs no START.') + ' Nothing is made twice and nothing is skipped.';
    out.innerHTML = '<p class="mut" style="margin:10px 0 4px">Your real recovery (30 Nov 2026): 9 made, 3 inspected, 5 in the queue, 1 interrupted (869):</p>' + logBox(A.faultStory.slice(-9));
  }
  go();
};
