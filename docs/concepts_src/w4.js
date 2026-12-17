/* ===== widgets, parts 7-9: security, measuring fairly, results ===== */
const hexOf = a => a.map(hx).join('');
W.hash = box => {
  let pw = 'demo-password', salt = '3f9a1c2e7b4d5a60', tryPw = 'demo-password', n = 1; const c = ctl(box);
  inp(c, 'Password at sign-up', pw, v => { pw = v; go(); }, 150); const si = inp(c, 'Salt', salt, v => { salt = v; go(); }, 150);
  btn(c, 'New random salt', () => { const r = rng(n++ * 977); salt = Array.from({ length: 8 }, () => hx(Math.floor(r() * 256))).join(''); si.value = salt; go(); });
  const c2 = ctl(box); inp(c2, 'Password typed at login', tryPw, v => { tryPw = v; go(); }, 150);
  const s = say(box), out = add(box, 'div');
  function go() {
    const h = hexOf(sha256(utf8(salt + pw))), h2 = hexOf(sha256(utf8(salt + tryPw))), other = hexOf(sha256(utf8('a1b2c3d4e5f60718' + pw)));
    out.innerHTML = table(['The users file stores', 'Value'], [['salt', `<code>${esc(salt)}</code>`], ['SHA-256(salt + password)', `<code class="wrap">${h}</code>`]]);
    s.innerHTML = `At login the broker hashes the salt + the typed password: <code class="wrap">${h2.slice(0, 24)}…</code> → ` + (h2 === h ? '<b class="ok">same hash: login accepted</b>.' : '<b class="bad">different hash: login refused</b>.') + ` A second user with the same password but salt a1b2c3d4e5f60718 gets a completely different hash: ${other.slice(0, 16)}…`;
  }
  go(); note(box, 'Made-up password and salt. Your real users file is not shown. The hash is real SHA-256, the same as the broker computes.');
};
const PUBA = { gateway: ['mct431/b/cmd', 'mct431/bench/req', 'mct431/status', 'mct431/operator/reply'], espb: ['mct431/b/evt', 'mct431/b/hb', 'mct431/b/state', 'mct431/bench/resp'], operator: ['mct431/operator/cmd'], viewer: [] };
const SUBA = { gateway: ['mct431/b/#', 'mct431/bench/resp', 'mct431/operator/cmd'], espb: ['mct431/b/cmd', 'mct431/bench/req'], operator: ['mct431/status', 'mct431/operator/reply'], viewer: ['mct431/status'] };
W.acl = box => {
  let u = 'viewer', a = 'publish', t = 'mct431/operator/cmd'; const c = ctl(box);
  seg(c, 'User', [['gateway', 'gateway'], ['espb', 'espb'], ['operator', 'operator'], ['viewer', 'viewer']], u, v => { u = v; go(); });
  seg(c, 'Wants to', [['publish', 'publish'], ['subscribe', 'subscribe']], a, v => { a = v; go(); });
  const c2 = ctl(box); seg(c2, 'Topic', TOPICS.map(x => [x, x.slice(7)]), t, v => { t = v; go(); });
  const s = say(box), out = add(box, 'div');
  function go() {
    const list = (a === 'publish' ? PUBA : SUBA)[u], ok = list.some(f => tmatch(f, t));
    s.innerHTML = ok ? `<b class="ok">Allowed.</b> ${u} may ${a} "${t}" (rule: ${list.find(f => tmatch(f, t))}).` : `<b class="bad">Denied.</b> The broker logs: ACL DENIED: user '${u}' may not ${a} '${t}'.`;
    out.innerHTML = table(['User', 'May publish', 'May subscribe'], Object.keys(PUBA).map(k => [k === u ? `<b>${k}</b>` : k, PUBA[k].map(x => x.slice(7)).join(', ') || 'nothing', SUBA[k].map(x => x.slice(7)).join(', ')]));
  }
  go();
};
/* the text the signature covers: the five fields, keys sorted, no spaces (as signature() in gateway.py) */
const canon = v => v === null ? 'null' : Array.isArray(v) ? '[' + v.map(canon).join(',') + ']' : typeof v === 'object' ? '{' + Object.keys(v).sort().map(k => JSON.stringify(k) + ':' + canon(v[k])).join(',') + '}' : JSON.stringify(v);
const DEMO_KEY = '6d6164652d7570206b65792c206e6f74207468652070726f6a656374277321';
W.hmac = box => {
  const m = { cmd_id: 1293814639, user: 'operator', ts: 1796607063.9, action: 'start', params: { target: 10, capacity: 5, cycle_ms: 100, N: 3, K: 1, inspect_ms: 300 } };
  let tamper = false; const c = ctl(box);
  seg(c, 'On the way', [[false, 'nobody touches it'], [true, 'an attacker changes target to 1000']], false, v => { tamper = v; go(); });
  const c2 = ctl(box); inp(c2, 'target', 10, v => { m.params.target = +v; go(); }, 70); inp(c2, 'cmd_id', m.cmd_id, v => { m.cmd_id = +v; go(); }, 120);
  const out = add(box, 'div'), s = say(box);
  function go() {
    const key = DEMO_KEY.match(/../g).map(x => parseInt(x, 16)), body = canon(m), sig = hexOf(hmac256(key, utf8(body)));
    const got = tamper ? { ...m, params: { ...m.params, target: 1000 } } : m, sig2 = hexOf(hmac256(key, utf8(canon(got))));
    out.innerHTML = `<p class="mut" style="margin:2px 0">The exact text that is signed:</p><div class="logs"><div>${esc(body)}</div></div><p class="mut" style="margin:8px 0 2px">The sender adds sig = HMAC-SHA256(key, text):</p><div class="logs"><div>${sig}</div></div>`;
    s.innerHTML = `The gateway recomputes the HMAC over what <b>arrived</b>: ${sig2.slice(0, 20)}… ` + (sig2 === sig ? '<b class="ok">equal: the command is genuine and unchanged.</b>' : '<b class="bad">different: REJECTED unauthorised: bad signature (wrong key or the command was altered).</b> Without the key the attacker cannot make a matching signature.');
  }
  go(); note(box, 'A made-up demo key; the real key file is never shown. The command values are an example you can change. The signature is real HMAC-SHA256.');
};
W.replay = box => {
  const o = { json: true, fields: true, id: 1293814639, user: true, sig: true, age: 10, action: true, seen: false }; const c = ctl(box);
  seg(c, 'Text', [[true, 'valid JSON'], [false, 'broken JSON']], true, v => { o.json = v; go(); });
  seg(c, 'Fields', [[true, 'all six'], [false, '"sig" missing']], true, v => { o.fields = v; go(); });
  seg(c, 'User', [[true, 'operator'], [false, 'mallory']], true, v => { o.user = v; go(); });
  seg(c, 'Signature', [[true, 'correct'], [false, 'wrong']], true, v => { o.sig = v; go(); });
  seg(c, 'Action', [[true, 'start'], [false, 'explode']], true, v => { o.action = v; go(); });
  const c2 = ctl(box); inp(c2, 'cmd_id', o.id, v => { o.id = v; go(); }, 120); slider(c2, 'Age of ts', -120, 120, 1, 10, v => { o.age = v; go(); }, v => v + ' s');
  seg(c2, 'This cmd_id', [[false, 'is new'], [true, 'was already executed']], false, v => { o.seen = v; go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    const idOk = /^\d+$/.test(String(o.id).trim()) && +o.id >= 1e9 && +o.id <= 2 ** 32 - 1;
    const steps = [['1. Valid JSON, all fields of the right type, cmd_id 1000000000..4294967295', !o.json ? ['malformed', 'not valid JSON'] : !o.fields ? ['malformed', "field 'sig' missing or of the wrong type"] : !idOk ? ['malformed', 'cmd_id must be a whole number from 1000000000 to 4294967295'] : null],
      ['2. Known user and correct signature', !o.user ? ['unauthorised', "unknown user 'mallory'"] : !o.sig ? ['unauthorised', 'bad signature (wrong key or the command was altered)'] : null],
      ['3. Fresh: ts within 60 s of the gateway\'s clock', Math.abs(o.age) > 60 ? ['unauthorised', 'stale or replayed command (older than 60 s)'] : null],
      ['4. The action exists', !o.action ? ['malformed', "unknown action 'explode'"] : null]];
    const k = steps.findIndex(x => x[1]);
    out.innerHTML = `<ol class="chk">${steps.map((x, i) => `<li class="${k === -1 || i < k ? 'ok' : i === k ? 'bad' : 'mut'}">${x[0]}: ${k === -1 || i < k ? 'passed' : i === k ? '<b>failed</b>' : 'not checked'}</li>`).join('')}</ol>`;
    s.innerHTML = k >= 0 ? `<b class="bad">REJECTED ${steps[k][1][0]}: ${steps[k][1][1]}</b>. The command is not executed.` : o.seen ? `All checks pass, but this cmd_id was already executed: <b>duplicate: not executed again</b>; the stored answer is sent back.` : `<b class="ok">All checks pass:</b> the command runs (5. the handler then checks its parameters).`;
  }
  go();
};
/* ---- part 8: measuring ---- */
const doneSet = new Set(A.reps.map(r => [r.protocol, r.payload_bytes, r.rate_requested, r.repetition, r.fault].join()));
W.matrix = box => {
  const S = { p: new Set(PROTOS), z: new Set([16, 64, 128]), r: new Set([10, 50]), f: new Set(['none', 'omit', 'duplicate', 'corrupt', 'disconnect']) }; let reps = 3;
  const tog = (host, lbl, key, opts) => { const g = add(host, 'div', 'seg', `<span>${lbl}</span>`); opts.forEach(([v, t]) => { const b = add(g, 'button', S[key].has(v) ? 'on' : '', t); b.type = 'button'; b.setAttribute('aria-pressed', S[key].has(v)); b.onclick = () => { S[key].has(v) ? S[key].delete(v) : S[key].add(v); b.classList.toggle('on'); b.setAttribute('aria-pressed', S[key].has(v)); go(); }; }); };
  const c = ctl(box); tog(c, 'Protocols', 'p', PROTOS.map(p => [p, PN[p]])); const c2 = ctl(box); tog(c2, 'Payload', 'z', [[16, '16 B'], [64, '64 B'], [128, '128 B']]); tog(c2, 'Rate', 'r', [[10, '10/s'], [50, '50/s']]);
  const c3 = ctl(box); tog(c3, 'Test', 'f', [['none', 'normal'], ['omit', 'omit'], ['duplicate', 'duplicate'], ['corrupt', 'corrupt'], ['disconnect', 'disconnect']]); slider(c3, 'Repetitions', 1, 10, 1, 3, v => { reps = v; go(); });
  const s = say(box);
  function go() {
    let n = 0, done = 0, todo = 0; for (const f of S.f) for (let k = 1; k <= reps; k++) for (const z of S.z) for (const r of S.r) for (const p of S.p) { n++; if (doneSet.has([p, z, r, k, f].join())) done++; else todo += 500 / r + 0.4; }
    s.innerHTML = `${S.f.size} test type${S.f.size === 1 ? '' : 's'} × ${S.p.size} protocols × ${S.z.size} sizes × ${S.r.size} rates × ${reps} repetitions = <b>${n} runs</b> of 500 records (${(n * 500).toLocaleString('en')} records). Already in summary.csv: <b>${done}</b>. Still to run: <b>${n - done}</b>, about <b>${f2(todo / 3600, 1)} hours</b>.`;
  }
  go(); note(box, 'Time estimate: 500 / rate seconds per run plus 0.4 s; your log shows 50.4 s for one run at 10/s.');
};
W.clocks = box => {
  const c = ctl(box), so = slider(c, 'B\'s clock is ahead by', -50, 50, 1, 20, go, v => v + ' ms'), pic = add(box, 'div'), s = say(box);
  function go() {
    const out = 6, back = 5, off = so.v, send = 1000, arriveB = send + out, leaveB = arriveB + 1, back2 = leaveB + back;
    const oneWay = arriveB + off - send, rtt = back2 - send;
    pic.innerHTML = table(['Event', 'Gateway clock', 'B\'s clock'], [['Gateway sends', send + ' ms', '–'], ['B receives', '–', arriveB + off + ' ms'], ['B answers', '–', leaveB + off + ' ms'], ['Gateway receives', back2 + ' ms', '–']]);
    s.innerHTML = `True trip: ${out} ms there, ${back} ms back. Using two clocks, the "one-way time" comes out as ${arriveB + off} − ${send} = <b>${oneWay} ms</b>${oneWay < 0 ? ' (negative: impossible)' : oneWay !== out ? ' (wrong)' : ''}. Using only the gateway's clock: ${back2} − ${send} = <b>${rtt} ms</b>, correct whatever B's clock says.`;
  }
  go(); note(box, 'Toy numbers to show the idea.');
};
W.stats = box => {
  const R = { mqtt1_64_10_1: 'MQTT QoS 1, 64 B, 10/s, run 1', serial_64_10_1: 'USB serial, 64 B, 10/s, run 1', udp_64_10_1: 'UDP, 64 B, 10/s, run 1', tcp_128_10_2: 'TCP, 128 B, 10/s, run 2' };
  let run = 'mqtt1_64_10_1', n = 10; const c = ctl(box);
  seg(c, 'Run', Object.entries(R).map(([k, t]) => [k, t.split(',')[0] + (k.startsWith('tcp') ? ' 128 B' : '')]), run, v => { run = v; go(); });
  seg(c, 'Use', [[10, 'first 10 answers'], [500, 'all valid answers']], n, v => { n = v; go(); });
  const sx = slider(c, 'Make answer 1 later by', 0, 900, 10, 0, go, v => v + ' ms');
  const pic = add(box, 'div'), s = say(box), tb = add(box, 'div');
  function go() {
    const r = A.runs[run], v = r.rtt.filter((x, k) => r.outcome[k] === 'o').slice(0, n); if (v.length) v[0] = v[0] + sx.v;
    const m = mean(v), md = median(v), p95 = nearRank(v, 95), kk = Math.ceil(0.95 * v.length), X = Math.max(...v) * 1.05;
    const px = x => 20 + x / X * 390; let g = `<line class="ax" x1="20" x2="410" y1="60" y2="60"/>`;
    for (let k = 0; k <= 4; k++) g += tx(px(X * k / 4), 96, f2(X * k / 4, 0) + ' ms');
    v.forEach((x, k) => { g += `<circle cx="${px(x)}" cy="${60 - (k % 5) * 6}" r="${n > 10 ? 2.5 : 5}" fill="var(--c1)" opacity="${n > 10 ? .5 : 1}" data-t="answer ${k + 1}: ${f2(x, 3)} ms"/>`; });
    [[m, 'mean', 'var(--c2)', 18], [md, 'median', 'var(--c3)', 34], [p95, 'p95', 'var(--c4)', 18]].forEach(([x, t, col, y]) => { g += `<line x1="${px(x)}" x2="${px(x)}" y1="${y + 4}" y2="70" stroke="${col}" stroke-width="2.5"/>` + tx(clamp(px(x), 24, 396), y, t, 'middle', 't'); });
    pic.innerHTML = svg(420, 104, g);
    const S = r.summary; s.innerHTML = `${v.length} answers. Mean <b>${f2(m, 3)} ms</b>, median <b>${f2(md, 3)} ms</b>, p95 <b>${f2(p95, 3)} ms</b> (sorted, answer number ⌈0.95 × ${v.length}⌉ = ${kk}).` + (n === 500 && !sx.v ? ` Your summary.csv says: mean ${S.rtt_mean_ms}, median ${S.rtt_median_ms}, p95 ${S.rtt_p95_ms}.` : '');
    tb.innerHTML = n === 10 ? table(['Rank (sorted)', ...v.map((_, k) => k + 1)], [['RTT (ms)', ...[...v].sort((a, b) => a - b).map(x => f2(x, 1))]]) : '';
  }
  go(); note(box, 'Real round-trip times from bench_results/raw (one run each). The raw files keep 3 decimals, so the last digit can differ from summary.csv by rounding.');
};
W.spread = box => {
  const R = { serial_64_10_1: 'USB serial', mqtt1_64_10_1: 'MQTT QoS 1', udp_64_10_1: 'UDP' }; let run = 'serial_64_10_1', order = 'real'; const c = ctl(box);
  seg(c, 'Run (64 B, 10/s)', Object.entries(R), run, v => { run = v; go(); }); seg(c, 'Order', [['real', 'as measured'], ['shuffled', 'shuffled'], ['sorted', 'sorted']], order, v => { order = v; go(); });
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const r = A.runs[run]; let v = r.rtt.filter((x, k) => r.outcome[k] === 'o');
    if (order === 'sorted') v = [...v].sort((a, b) => a - b); if (order === 'shuffled') v = shuf(v, 'mix' + run);
    pic.innerHTML = lines([{ name: R[run], col: 'var(--c1)', pts: v.slice(0, 150).map((x, k) => [k + 1, x]) }], { xl: 'answer number', yl: 'RTT (ms)', ymax: 80, xmax: 150, w: 420, h: 190, fmty: y => f2(y, 0) });
    s.innerHTML = `All ${v.length} answers: population standard deviation <b>${f2(pstd(v))} ms</b>, jitter <b>${f2(jitter(v))} ms</b>.` + (order === 'real' ? ` (summary.csv: ${r.summary.rtt_std_ms} and ${r.summary.jitter_ms}.)` : ' The standard deviation did not change; the jitter did, because jitter compares neighbours.') + ' The chart shows the first 150, cut at 80 ms.';
  }
  go(); note(box, 'Real round-trip times from bench_results/raw.');
};
W.goodput = box => {
  let size = 64, rate = 10; const c = ctl(box);
  seg(c, 'Payload', [[16, '16 B'], [64, '64 B'], [128, '128 B']], size, v => { size = v; go(); }); seg(c, 'Rate', [[10, '10/s'], [50, '50/s']], rate, v => { rate = v; go(); });
  const sl = slider(c, 'Answers missing', 0, 50, 1, 0, go, v => v + '%'), sr = slider(c, 'Last answer takes', 0, 500, 5, 15, go, v => v + ' ms');
  const s = say(box), out = add(box, 'div');
  function go() {
    const n = 500, valid = Math.round(n * (1 - sl.v / 100)), dur = (n - 1) / rate + sr.v / 1000, g = size * valid / dur;
    s.innerHTML = `${size} B × ${valid} valid answers / (${n - 1}/${rate} s + ${sr.v / 1000} s = ${f2(dur, 3)} s) = <b>${f2(g, 1)} B/s</b>. Offered load: ${size} × ${rate} = ${size * rate} B/s.`;
    out.innerHTML = '<p class="mut" style="margin:8px 0 4px">Measured goodput at this size and rate (average of 3 runs):</p>' + table(PROTOS.map(p => PN[p]), [PROTOS.map(p => f2(A.normal.find(r => r.protocol === p && r.payload_bytes === size && r.rate_requested === rate).goodput_Bps, 1))]);
  }
  go(); note(box, 'Model: the records leave exactly on schedule, and the slider sets the round-trip time of the last valid answer.');
};
W.deadline = box => {
  const r = A.runs.tcp_128_10_2, all = r.rtt.filter(x => x != null); const c = ctl(box), sl = slider(c, 'Deadline', 50, 2000, 10, 1000, go, v => v + ' ms'), pic = add(box, 'div'), s = say(box);
  function go() {
    const D = sl.v, ok = all.filter(x => x <= D).length, srt = [...all].sort((a, b) => b - a).slice(0, 25);
    pic.innerHTML = gbars(srt.map((x, k) => ({ name: k % 4 ? '' : String(k + 1), tip: `slowest #${k + 1}`, vals: [x] })), [{ name: 'RTT', col: 'var(--c1)' }], { w: 420, h: 180, unit: ' ms', fmt: x => f2(x, 0), ref: { v: D, t: 'deadline' } });
    s.innerHTML = `The 25 slowest of ${all.length} answers (TCP, 128 B, 10/s, run 2). With a ${D} ms deadline: <b>${ok} valid</b>, ${all.length - ok} late. Success = ${ok} / 500 = <b>${f2(100 * ok / 500, 1)}%</b>.` + (D === 1000 ? ' This is the 98.2% in your summary.csv.' : '');
  }
  go();
};
W.rate = box => {
  let rate = 50; const c = ctl(box); seg(c, 'Requested', [[10, '10/s'], [50, '50/s']], rate, v => { rate = v; go(); });
  const sb = slider(c, 'One exchange takes', 2, 60, 1, 15, go, v => v + ' ms'), ss = slider(c, 'Every 20th takes', 0, 600, 10, 140, go, v => v + ' ms'), s = say(box);
  function go() {
    const n = 500; let end = 0, first = null, last = 0;
    for (let i = 0; i < n; i++) { const sched = i / rate * 1000, t = Math.max(sched, end), ex = i % 20 === 19 ? ss.v : sb.v; if (first == null) first = t; last = t; end = t + ex; }
    const ach = (n - 1) / ((last - first) / 1000);
    s.innerHTML = `One-at-a-time (like Modbus): achieved <b>${f2(ach, 2)} records/s</b> of the ${rate} requested. Pipelined (like TCP, UDP, MQTT, serial): the sender never waits for answers, so it stays at ${rate}/s.` + (sb.v > 1000 / rate ? ` Each exchange (${sb.v} ms) is longer than the ${1000 / rate} ms between records, so it can never catch up.` : 19 * sb.v + ss.v > 20000 / rate ? ` Every 20 records need ${19 * sb.v + ss.v} ms of exchanges, but the schedule gives only ${20000 / rate} ms, so it falls further behind.` : ' Slow exchanges are made up: the next records go out at once to get back on schedule.');
  }
  go(); note(box, 'Simplified model with fixed, made-up exchange times. The default values were chosen to land near your real Modbus result at 64 B and 50/s (47.317/s; the pipelined protocols about 50); they are not measured exchange times.');
};
W.faults = box => {
  let f = 'omit'; const c = ctl(box); seg(c, 'Fault', [['omit', 'omit'], ['duplicate', 'duplicate'], ['corrupt', 'corrupt'], ['disconnect', 'disconnect']], f, v => { f = v; go(); });
  const g = add(box, 'div', 'bytes'), s = say(box), out = add(box, 'div');
  function go() {
    const sp = q => q % 25 === 12;
    g.innerHTML = Array.from({ length: 75 }, (_, q) => { const k = f === 'disconnect' ? '' : sp(q) ? (f === 'omit' ? 'b' : f === 'duplicate' ? 'w' : 'b') : sp(q - 1) && f !== 'duplicate' ? 'g2' : ''; return `<span class="${k}">${q}<small>${k === 'b' ? (f === 'omit' ? 'not sent' : 'damaged') : k === 'w' ? 'sent twice' : k === 'g2' ? 'gap' : ''}</small></span>`; }).join('');
    const exp = { omit: 'per run: 480 sent, 20 omitted, 20 gaps detected (the record after each missing one), 480 valid', duplicate: 'per run: 500 sent (520 copies), 20 duplicates detected, 500 valid', corrupt: 'per run: 500 sent, 20 corrupted detected, 20 gaps (the damaged record does not count as received), 480 valid', disconnect: 'per run: the link is cut for 3 s at record 250; records in that time are missing and one gap is seen when the link returns' }[f];
    s.innerHTML = `Records 12, 37, 62, … (every 25th, 20 per run of 500). Expected ${exp}.`;
    out.innerHTML = '<p class="mut" style="margin:8px 0 4px">Your measured totals over 3 runs (64 B, 10/s):</p>' + table(['Protocol', 'Sent', 'Valid', 'Omitted', 'Gaps', 'Duplicates', 'Corrupted', 'Missing', 'Recovery (s)'], A.faults.filter(r => r.fault === f).map(r => [PN[r.protocol], r.sent, r.valid, r.omitted, r.gaps_detected, r.duplicate, r.corrupted, r.missing, r.recovery_s ?? '–']));
  }
  go();
};
W.order = box => {
  let way = 'fast'; const c = ctl(box); seg(c, 'Run order', [['fast', 'protocol changes fastest (yours)'], ['slow', 'one protocol after the other']], way, v => { way = v; go(); });
  const sb = slider(c, 'A busy Wi-Fi period starts at run', 0, 100, 1, 20, go), sl = slider(c, 'It lasts', 1, 40, 1, 12, go, v => v + ' runs');
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const runs = []; for (let rep = 1; rep <= 3; rep++) for (const z of [16, 64, 128]) for (const r of [10, 50]) for (const p of PROTOS) runs.push(p);
    const ord = way === 'fast' ? runs : [...runs].sort((a, b) => PROTOS.indexOf(a) - PROTOS.indexOf(b)), hit = {}; PROTOS.forEach(p => { hit[p] = 0; });
    ord.forEach((p, k) => { if (k >= sb.v && k < sb.v + sl.v) hit[p]++; });
    pic.innerHTML = gbars(PROTOS.map(p => ({ name: PN[p].replace('MQTT ', '').replace(' TCP', '').replace('USB ', ''), vals: [100 * hit[p] / 18] })), [{ name: 'runs hit', col: 'var(--c2)' }], { w: 420, h: 170, unit: '%', fmt: x => f2(x, 0), max: 100 });
    const vals = PROTOS.map(p => hit[p]); s.innerHTML = `Of the 108 normal runs, ${sl.v} fall in the busy period. Share of each protocol's 18 runs that were hit: ` + (Math.min(...vals) === Math.max(...vals) ? `<b>${f2(100 * vals[0] / 18, 0)}%</b> for every protocol.` : `from <b>${f2(100 * Math.min(...vals) / 18, 0)}%</b> to <b>${f2(100 * Math.max(...vals) / 18, 0)}%</b>.`) + (way === 'slow' ? ' One protocol takes almost all the damage and looks worse than it is.' : ' The damage is shared, so the comparison stays fair.');
  }
  go(); note(box, 'Your real run order (from the matrix); the busy period is made up.');
};
W.nagle = box => {
  let rate = 10, met = 'rtt_median_ms'; const c = ctl(box);
  seg(c, 'Rate (16 B)', [[10, '10/s'], [50, '50/s']], rate, v => { rate = v; go(); }); seg(c, 'Show', [['rtt_median_ms', 'median'], ['rtt_p95_ms', 'p95'], ['rtt_mean_ms', 'mean']], met, v => { met = v; go(); });
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const b = p => A.nodelay.find(r => r.protocol === p && r.payload_bytes === 16 && r.rate_requested === rate)[met], a = p => A.normal.find(r => r.protocol === p && r.payload_bytes === 16 && r.rate_requested === rate)[met];
    pic.innerHTML = gbars(PROTOS.map(p => ({ name: PN[p].replace('MQTT QoS ', 'QoS ').replace(' TCP', '').replace('USB ', ''), vals: [b(p), a(p)] })), [{ name: 'before the fix (1 run)', col: 'var(--c2)' }, { name: 'after (average of 3 runs)', col: 'var(--c1)' }], { w: 420, h: 210, unit: ' ms', fmt: x => f2(x, 0) });
    s.innerHTML = `MQTT QoS 0: <b>${f2(b('mqtt0'))} → ${f2(a('mqtt0'))} ms</b>; QoS 1: <b>${f2(b('mqtt1'))} → ${f2(a('mqtt1'))} ms</b>. TCP, whose test client already had no delay, stayed about the same: ${f2(b('tcp'))} → ${f2(a('tcp'))} ms.`;
  }
  go(); note(box, 'Before: evidence/bench_before_nodelay (one run per setting). After: bench_results/table_normal.csv.');
};
/* ---- part 9: results ---- */
const MET = { rtt_median_ms: ['median RTT', ' ms'], rtt_p95_ms: ['p95 RTT', ' ms'], rtt_mean_ms: ['mean RTT', ' ms'], rtt_std_ms: ['std of RTT', ' ms'], jitter_ms: ['jitter', ' ms'], success_pct: ['success', '%'], goodput_Bps: ['goodput', ' B/s'] };
W.results = box => {
  let met = 'rtt_median_ms', size = 64, rate = 10; const c = ctl(box);
  seg(c, 'Show', Object.entries(MET).map(([k, v]) => [k, v[0]]), met, v => { met = v; go(); }); const c2 = ctl(box);
  seg(c2, 'Payload', [[16, '16 B'], [64, '64 B'], [128, '128 B']], size, v => { size = v; go(); }); seg(c2, 'Rate', [[10, '10/s'], [50, '50/s']], rate, v => { rate = v; go(); });
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const R = PROTOS.map(p => A.normal.find(r => r.protocol === p && r.payload_bytes === size && r.rate_requested === rate)), v = R.map(r => r[met]), ser = v[0];
    const ref = met === 'success_pct' ? { v: 100, t: '100%' } : met === 'goodput_Bps' ? { v: size * rate, t: 'offered ' + size * rate } : { v: ser, t: 'USB serial' };
    pic.innerHTML = gbars(PROTOS.map((p, k) => ({ name: PN[p].replace('MQTT QoS ', 'QoS ').replace(' TCP', '').replace('USB ', ''), tip: PN[p], col: LINKCOL(p), vals: [v[k]] })), [{ name: MET[met][0], col: 'var(--c1)' }], { w: 420, h: 210, unit: MET[met][1], fmt: x => f2(x, met === 'goodput_Bps' ? 0 : 1), ref }) + '<div class="leg"><span><i style="background:var(--c2)"></i>wired (USB cable)</span><span><i style="background:var(--c1)"></i>Wi-Fi</span></div>';
    const lo = PROTOS[v.indexOf(Math.min(...v))], hi = PROTOS[v.indexOf(Math.max(...v))];
    s.innerHTML = `${MET[met][0]} at ${size} B, ${rate}/s (average of 3 runs): lowest <b>${PN[lo]} ${f2(Math.min(...v))}${MET[met][1]}</b>, highest <b>${PN[hi]} ${f2(Math.max(...v))}${MET[met][1]}</b>; the wired USB serial link: ${f2(ser)}${MET[met][1]}.`;
  }
  go(); note(box, 'Real averages from bench_results/table_normal.csv. The dashed line is the comparison point: the wired link, 100%, or the offered load.');
};
W.qoscmp = box => {
  let met = 'rtt_median_ms'; const c = ctl(box); seg(c, 'Show', [['rtt_median_ms', 'median'], ['rtt_p95_ms', 'p95'], ['rtt_mean_ms', 'mean'], ['success_pct', 'success']], met, v => { met = v; go(); });
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const G = [], spr = {}; [10, 50].forEach(r => { spr[r] = 0; [16, 64, 128].forEach(z => { const q = p => A.normal.find(x => x.protocol === p && x.payload_bytes === z && x.rate_requested === r)[met]; G.push({ name: z + ' B', sub: r + '/s', r, vals: [q('mqtt0'), q('mqtt1')] }); const v = A.reps.filter(x => x.fault === 'none' && x.protocol === 'mqtt0' && x.payload_bytes === z && x.rate_requested === r).map(x => x[met]); spr[r] = Math.max(spr[r], Math.max(...v) - Math.min(...v)); }); });
    pic.innerHTML = gbars(G, [{ name: 'QoS 0', col: 'var(--c1)' }, { name: 'QoS 1', col: 'var(--c2)' }], { w: 420, h: 220, unit: met === 'success_pct' ? '%' : ' ms', fmt: x => f2(x, 1) });
    const u = met === 'success_pct' ? ' points' : ' ms';
    s.innerHTML = 'QoS 1 minus QoS 0 (averages of 3 runs). ' + [10, 50].map(r => { const d = G.filter(g => g.r === r).map(g => g.vals[1] - g.vals[0]), lo = Math.min(...d), hi = Math.max(...d), rg = `${lo >= 0 ? '+' : ''}${f2(lo, 1)} to ${hi >= 0 ? '+' : ''}${f2(hi, 1)}${u}`;
      return `<b>At ${r}/s:</b> ` + (Math.max(Math.abs(lo), Math.abs(hi)) < 0.05 ? 'no difference.' : lo > 0 ? `QoS 1 is higher at all three sizes (${rg}).` : hi < 0 ? `QoS 1 is lower at all three sizes (${rg}).` : `the differences change sign (${rg}): no clear winner.`) + (spr[r] > 0.05 ? ` For scale: the three QoS 0 runs of one setting differ by up to ${f2(spr[r], 1)}${u}.` : ''); }).join(' ');
  }
  go();
};
W.wired = box => {
  let size = 64, rate = 10; const c = ctl(box);
  seg(c, 'Payload', [[16, '16 B'], [64, '64 B'], [128, '128 B']], size, v => { size = v; go(); }); seg(c, 'Rate', [[10, '10/s'], [50, '50/s']], rate, v => { rate = v; go(); });
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const R = PROTOS.map(p => A.normal.find(r => r.protocol === p && r.payload_bytes === size && r.rate_requested === rate)), X = Math.max(...R.map(r => r.rtt_p95_ms)) * 1.08, px = x => 100 + x / X * 310; let g = '';
    for (let k = 0; k <= 4; k++) g += `<line class="ax" x1="${px(X * k / 4)}" x2="${px(X * k / 4)}" y1="6" y2="${R.length * 28 + 4}" stroke-dasharray="2 4"/>` + tx(px(X * k / 4), R.length * 28 + 20, f2(X * k / 4, 0));
    R.forEach((r, k) => { const y = 20 + k * 28; g += tx(94, y + 4, PN[r.protocol], 'end') + `<line x1="${px(r.rtt_median_ms)}" x2="${px(r.rtt_p95_ms)}" y1="${y}" y2="${y}" stroke="${LINKCOL(r.protocol)}" stroke-width="3"/><circle cx="${px(r.rtt_median_ms)}" cy="${y}" r="6" fill="${LINKCOL(r.protocol)}" data-t="${PN[r.protocol]} median ${f2(r.rtt_median_ms)} ms"/><rect x="${px(r.rtt_p95_ms) - 5}" y="${y - 5}" width="10" height="10" fill="${LINKCOL(r.protocol)}" data-t="${PN[r.protocol]} p95 ${f2(r.rtt_p95_ms)} ms"/>`; });
    pic.innerHTML = svg(420, R.length * 28 + 26, g) + '<div class="leg"><span><i style="background:var(--c2)"></i>wired (USB cable)</span><span><i style="background:var(--c1)"></i>Wi-Fi</span><span>● median &nbsp; ■ p95 (ms)</span></div>';
    const w = R.slice(1), bestMed = Math.min(...w.map(r => r.rtt_median_ms)), bestP = Math.min(...w.map(r => r.rtt_p95_ms));
    s.innerHTML = `USB serial: median <b>${f2(R[0].rtt_median_ms)}</b>, p95 <b>${f2(R[0].rtt_p95_ms)} ms</b> (std ${f2(R[0].rtt_std_ms)}). Best Wi-Fi median ${f2(bestMed)} ms, but the best Wi-Fi p95 is ${f2(bestP)} ms. Typical: Wi-Fi often faster. Worst cases: the cable is ${R[0].rtt_p95_ms < bestP ? 'better' : 'not better'}.`;
  }
  go();
};
W.choice = box => {
  const J = { prod: ['Finished parts, ESP32 A → gateway', 'USB serial with SLIP and CRC', 'The station sits next to the laptop; a cable needs no radio and gives the steadiest timing: at 64 B and 10/s its p95 is 21.07 ms against 41.95 ms or more on Wi-Fi.', 'On Wi-Fi it would share the channel with everything else and depend on the hotspot.'],
    cmd: ['Commands and results, gateway ↔ ESP32 B', 'MQTT QoS 1 with ids and three replies', 'B has no cable to the laptop; the broker gives one meeting point, a last will tells when B disappears, QoS 1 resends lost packets, and the ids make repeats harmless.', 'Plain UDP would lose commands silently; plain TCP has no last will and no topics.'],
    op: ['Operator commands', 'HTTP on the web page, or signed MQTT', 'A browser speaks HTTP; signed MQTT lets a tool send commands that the gateway can check (user, signature, freshness).', 'Unsigned MQTT would let anyone on the Wi-Fi start or stop the line.'],
    status: ['Live status to screens', 'WebSocket push, and MQTT QoS 0 retained', 'Status is replaced every 0.5-1 s, so a lost copy does not matter (QoS 0), and a new viewer gets the last one at once (retained).', 'QoS 1 would resend old status that is already out of date.'],
    bench: ['TCP, UDP and Modbus TCP', 'Benchmark only', 'Measured to compare, as the project asks. Not used for production.', '–'] };
  let j = 'prod'; const c = ctl(box); seg(c, 'Job', Object.entries(J).map(([k, v]) => [k, v[0]]), j, v => { j = v; go(); }); const s = say(box);
  function go() { const x = J[j]; s.innerHTML = `<b>${x[0]}:</b> ${x[1]}.<br><b>Why:</b> ${x[2]}<br><b>What would go wrong otherwise:</b> ${x[3]}`; }
  go();
};
W.hides = box => {
  let key = 'tcp,128,10'; const opts = []; PROTOS.forEach(p => [16, 64, 128].forEach(z => [10, 50].forEach(r => opts.push(`${p},${z},${r}`))));
  const c = ctl(box), sel = add(c, 'select'); sel.setAttribute('aria-label', 'Setting'); sel.style.cssText = 'border:1px solid var(--line);border-radius:8px;padding:4px 8px;background:var(--panel2);max-width:100%';
  opts.forEach(o => { const [p, z, r] = o.split(','); const op = add(sel, 'option', '', `${PN[p]}, ${z} B, ${r}/s`); op.value = o; }); sel.value = key; sel.onchange = () => { key = sel.value; go(); };
  const out = add(box, 'div'), s = say(box);
  function go() {
    const [p, z, r] = key.split(','), reps = A.reps.filter(x => x.fault === 'none' && x.protocol === p && x.payload_bytes === +z && x.rate_requested === +r).sort((a, b) => a.repetition - b.repetition), avg = A.normal.find(x => x.protocol === p && x.payload_bytes === +z && x.rate_requested === +r);
    const f = k => reps.map(x => f2(x[k])); out.innerHTML = table(['', ...reps.map(x => `Run ${x.repetition} (${x.time.slice(11, 16)})`), 'Table value (average)'], [['Median (ms)', ...f('rtt_median_ms'), f2(avg.rtt_median_ms)], ['p95 (ms)', ...f('rtt_p95_ms'), f2(avg.rtt_p95_ms)], ['Mean (ms)', ...f('rtt_mean_ms'), f2(avg.rtt_mean_ms)], ['Success (%)', ...f('success_pct'), f2(avg.success_pct)], ['Late', ...reps.map(x => x.late), avg.late]]);
    const md = reps.map(x => x.rtt_median_ms); s.innerHTML = `The three medians range from <b>${f2(Math.min(...md))}</b> to <b>${f2(Math.max(...md))} ms</b>; the table shows one number, ${f2(avg.rtt_median_ms)}. ` + (Math.max(...md) > 2 * Math.min(...md) ? 'One run is more than twice another: the average hides a bad run.' : 'The runs agree fairly well here.');
  }
  go(); note(box, 'Real rows of bench_results/summary.csv.');
};
