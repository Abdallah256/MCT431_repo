/* ===== widgets, parts 3-4: networks and application protocols ===== */
W.ports = box => {
  const S = [['page', 'Operator page and commands', 'Operator PC', 'Gateway laptop', '192.168.137.1', 8080, 'HTTP + WebSocket'], ['mqtt', 'MQTT broker', 'Gateway, ESP32 B, operator', 'Gateway laptop', '192.168.137.1 (the gateway itself uses 127.0.0.1)', 1883, 'MQTT over TCP'],
    ['tcp', 'TCP benchmark responder', 'Gateway', 'ESP32 B', '192.168.137.54 (Nov 30 log)', 6000, 'TCP'], ['udp', 'UDP benchmark responder', 'Gateway', 'ESP32 B', '192.168.137.54', 6001, 'UDP'],
    ['mb', 'Modbus TCP server', 'Gateway', 'ESP32 B', '192.168.137.54', 502, 'Modbus TCP'], ['ser', 'USB serial link', 'Gateway', 'ESP32 A', 'none: a COM port (COM15 in the Nov 30 log)', null, 'serial']];
  let cur = 'tcp'; const c = ctl(box); seg(c, 'Service', S.map(x => [x[0], x[1]]), cur, v => { cur = v; go(); });
  const c2 = ctl(box), s = say(box), s2 = add(box, 'p', 'mut'); inp(c2, 'Which program uses port', '', v => { const p = +v, f = S.find(x => x[5] === p); s2.innerHTML = v === '' ? '' : f ? `Port ${p}: the ${f[1]} on the ${f[3]}.` : `Port ${esc(v)} is not used by your project.`; }, 80);
  function go() { const x = S.find(y => y[0] === cur); s.innerHTML = x[5] ? `<b>${x[2]}</b> opens a connection to <b>${x[4]} : ${x[5]}</b>. The address finds the ${x[3]}; the port number <b>${x[5]}</b> finds the program inside it (${x[6]}).` : `<b>The gateway</b> talks to <b>ESP32 A</b> over ${x[4]}. A cable with two ends needs no addresses or ports.`; }
  go();
};
W.layers = box => {
  let p = 'udp', size = 16; const c = ctl(box);
  seg(c, 'Protocol', [['udp', 'UDP'], ['tcp', 'TCP'], ['mqtt0', 'MQTT QoS 0'], ['mqtt1', 'MQTT QoS 1'], ['modbus', 'Modbus TCP']], p, v => { p = v; go(); });
  seg(c, 'Payload', [[16, '16 B'], [64, '64 B'], [128, '128 B']], size, v => { size = v; go(); });
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const atrN = size + 10, app = p === 'udp' ? 0 : p === 'tcp' ? 2 : p === 'modbus' ? 7 + 6 + 2 : (() => { const rem = 2 + 16 + (p === 'mqtt1' ? 2 : 0) + atrN; return 1 + (rem > 127 ? 2 : 1) + 2 + 16 + (p === 'mqtt1' ? 2 : 0); })();
    const tr = p === 'udp' ? 8 : 20, L2 = [['Payload', size, 'var(--c3)'], ['ATR header + CRC', 10, 'var(--c1)'], [p === 'modbus' ? 'Modbus header + length register' : p.startsWith('mqtt') ? 'MQTT header + topic' : p === 'tcp' ? 'Length prefix' : 'none', app, 'var(--c2)'], [p === 'udp' ? 'UDP header' : 'TCP header', tr, 'var(--c4)'], ['IP header', 20, 'var(--ink3)']].filter(x => x[1]);
    const tot = sum(L2.map(x => x[1])); let x = 0, g = '';
    L2.forEach(([n, v, col]) => { const w = v / tot * 400; g += `<rect x="${10 + x}" y="10" width="${Math.max(w - 2, 1)}" height="34" fill="${col}" data-t="${n}: ${v} bytes"/>`; if (w > 28) g += `<text x="${10 + x + w / 2}" y="32" text-anchor="middle" style="fill:#fff;font-weight:600">${v}</text>`; x += w; });
    pic.innerHTML = svg(420, 50, g) + `<div class="leg">${L2.map(([n, v, col]) => `<span><i style="background:${col}"></i>${n} ${v} B</span>`).join('')}</div>`;
    s.innerHTML = `One request carries <b>${tot} bytes</b> before Wi-Fi adds its own: ${L2.map(z => z[1]).join(' + ')}. The useful payload is ${size} of ${tot} = <b>${pct(size / tot)}</b>.` + (p === 'modbus' ? ' Modbus also needs at least one read (12 bytes out, 19 back) to fetch the answer.' : p === 'mqtt1' ? ' QoS 1 also sends a 4-byte acknowledgement back on each hop.' : p === 'tcp' ? ' TCP also sends small acknowledgement packets.' : '');
  }
  go(); note(box, 'Simplified: the smallest header sizes, without the Wi-Fi header, TCP options or acknowledgement packets. The MQTT topic is mct431/bench/req (16 characters).');
};
W.tcpudp = box => {
  let seed = 3; const c = ctl(box), sl = slider(c, 'Packets lost', 0, 40, 1, 20, go, v => v + '%'); btn(c, 'New random losses', () => { seed++; go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    const r = rng(seed), RTO = 200, rows = []; let tcpFree = 0, lostU = 0, resend = 0;
    for (let i = 1; i <= 10; i++) {
      const t0 = 100 * i, lostOnce = r() < sl.v / 100; if (lostOnce) lostU++;
      let arr = t0 + 10, k = 0; if (lostOnce) { k = 1; arr += RTO; while (r() < sl.v / 100 && k < 5) { k++; arr += RTO; } } resend += k;
      const deliver = Math.max(arr, tcpFree); tcpFree = deliver; rows.push([i, t0, lostOnce ? '<b class="bad">lost</b>' : t0 + 10, deliver + (deliver > arr ? ' (waited for an earlier one)' : '') + (k ? ` (${k} resend${k > 1 ? 's' : ''})` : '')]);
    }
    out.innerHTML = table(['Message', 'Sent at (ms)', 'UDP: arrives at (ms)', 'TCP: handed over at (ms)'], rows);
    s.innerHTML = `UDP: <b>${10 - lostU} of 10</b> arrive; ${lostU} are simply gone. TCP: <b>10 of 10</b> arrive, in order, after ${resend} resend${resend === 1 ? '' : 's'}; a message behind a lost one waits for it.`;
  }
  go(); note(box, 'Toy model, not your data: each packet is lost with the chosen chance and TCP resends after 200 ms.');
};
W.stream = box => {
  let seed = 5, prefix = true; const c = ctl(box);
  btn(c, 'Cut the stream differently', () => { seed++; go(); }); seg(c, 'Each record starts with', [[true, 'its 2-byte length'], [false, 'nothing']], true, v => { prefix = v; go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    const recs = [0, 1, 2].map(q => atr(9, q, benchPay(q, 16))), stream = recs.flatMap(f => prefix ? [...be(f.length, 2), ...f] : f), r = rng(seed), cuts = [];
    let p = 0; while (p < stream.length) { const n = Math.min(stream.length - p, 6 + Math.floor(r() * 30)); cuts.push(stream.slice(p, p + n)); p += n; }
    let buf = [], need = null, got = []; const steps = cuts.map((ch, k) => { buf.push(...ch); const fin = [];
      if (prefix) { for (;;) { if (need == null) { if (buf.length < 2) break; need = buf[0] << 8 | buf[1]; buf = buf.slice(2); } if (buf.length < need) break; fin.push(buf.slice(0, need)); buf = buf.slice(need); need = null; } } else fin.push(ch);
      got.push(...fin); return [k + 1, ch.length, fin.length ? fin.map(f => `${f.length} bytes, ${f.length === 26 && crc16(f.slice(0, -2)) === (f[24] << 8 | f[25]) ? '<span class="ok">a whole record</span>' : '<span class="bad">not a record</span>'}`).join('; ') : `waiting (has ${buf.length} of ${need ?? 2})`]; });
    out.innerHTML = `<div class="bytes">${cuts.map((ch, k) => `<span class="${k % 2 ? 'k1' : 'k3'}">${ch.length} B<small>piece ${k + 1}</small></span>`).join('')}</div>` + table(['Piece arrives', 'Bytes', 'What the reader can take out'], steps);
    const good = got.filter(f => f.length === 26 && crc16(f.slice(0, -2)) === (f[24] << 8 | f[25])).length;
    s.innerHTML = `${stream.length} bytes left as 3 records; TCP delivered them in <b>${cuts.length} pieces</b>. The reader recovered <b>${good} of 3</b> whole records` + (prefix ? ': it reads 2 bytes (the length, 26), then exactly 26 bytes, and repeats.' : ': without a length it cannot tell where one record ends.');
  }
  go(); note(box, 'Real record sizes (26 bytes for a 16-byte benchmark payload); the cutting into pieces is random, as TCP is free to do.');
};
W.httpws = box => {
  const c = ctl(box), sl = slider(c, 'If the page asked every', 100, 5000, 100, 2000, go, v => v + ' ms'), s = say(box), pic = add(box, 'div');
  function go() {
    const P = sl.v, pollAge = P / 2, pushAge = 250, perMin = Math.round(60000 / P);
    pic.innerHTML = gbars([{ name: 'Asking (polling)', vals: [pollAge] }, { name: 'Pushed (WebSocket)', vals: [pushAge] }], [{ name: 'average age', col: 'var(--c1)' }], { unit: ' ms', fmt: x => f2(x, 0), w: 420, h: 170 });
    s.innerHTML = `Asking every ${P} ms: the screen is on average <b>${f2(pollAge, 0)} ms</b> behind and the browser sends <b>${perMin}</b> requests a minute. Your gateway pushes the status every 500 ms over one open WebSocket: on average <b>250 ms</b> behind and no requests at all.`;
  }
  go(); note(box, 'Simple model: a change happens at a random moment and is seen at the next ask or push; network time is left out.');
};
const tmatch = (f, t) => { const a = f.split('/'), b = t.split('/'); for (let i = 0; i < a.length; i++) { if (a[i] === '#') return true; if (i >= b.length || (a[i] !== '+' && a[i] !== b[i])) return false; } return a.length === b.length; };
const TOPICS = ['mct431/b/cmd', 'mct431/b/evt', 'mct431/b/hb', 'mct431/b/state', 'mct431/bench/req', 'mct431/bench/resp', 'mct431/operator/cmd', 'mct431/operator/reply', 'mct431/status'];
const SUBS = { gateway: ['mct431/b/evt', 'mct431/b/hb', 'mct431/b/state', 'mct431/bench/resp', 'mct431/operator/cmd'], 'ESP32 B': ['mct431/b/cmd', 'mct431/bench/req'], operator: ['mct431/status', 'mct431/operator/reply'], viewer: ['mct431/status'] };
W.pubsub = box => {
  let t = 'mct431/b/evt'; const c = ctl(box); seg(c, 'Publish on', TOPICS.map(x => [x, x.slice(7)]), t, v => { t = v; go(); });
  const s = say(box), out = add(box, 'div'), c2 = ctl(box), s2 = add(box, 'p', 'mut');
  inp(c2, 'Test a subscription filter', 'mct431/b/#', v => fl(v), 190);
  function fl(v) { const m = TOPICS.filter(x => tmatch(v.trim(), x)); s2.innerHTML = `The filter "${esc(v)}" matches <b>${m.length}</b> of your 9 topics${m.length ? ': ' + m.join(', ') : ''}. "+" stands for exactly one level, "#" for everything below.`; }
  function go() {
    const who = Object.keys(SUBS).filter(k => SUBS[k].some(f => tmatch(f, t)));
    out.innerHTML = table(['Client', 'Subscribed to', 'Gets this message?'], Object.entries(SUBS).map(([k, f]) => [k, f.map(x => x.slice(7)).join(', '), who.includes(k) ? '<b class="ok">yes</b>' : 'no']));
    s.innerHTML = `A message on <b>${t}</b> goes to the broker, which hands a copy to <b>${who.length ? who.join(' and ') : 'nobody'}</b>. The publisher never needs to know who that is.`;
  }
  go(); fl('mct431/b/#');
};
W.qos = box => {
  let seed = 2; const c = ctl(box), sl = slider(c, 'Packets lost (each way)', 0, 40, 1, 20, go, v => v + '%'); btn(c, 'New random losses', () => { seed++; go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    const run = qos => { const r = rng(seed * 7 + qos), res = []; for (let i = 1; i <= 20; i++) { let got = 0, tries = 0;
      if (qos === 0) { tries = 1; if (r() >= sl.v / 100) got = 1; } else { for (;;) { tries++; const arrive = r() >= sl.v / 100; if (arrive) got++; const ack = arrive && r() >= sl.v / 100; if (ack || tries >= 8) break; } }
      res.push([got, tries]); } return res; };
    const q0 = run(0), q1 = run(1), cnt = (q, f) => q.filter(f).length;
    out.innerHTML = `<div class="bytes">${q0.map((x, i) => `<span class="${x[0] ? '' : 'b'}">${i + 1}${x[0] ? '' : ' ✗'}</span>`).join('')}</div><p class="mut" style="margin:2px 0 8px">QoS 0: sent once</p><div class="bytes">${q1.map((x, i) => `<span class="${x[0] > 1 ? 'w' : x[0] ? '' : 'b'}">${i + 1}${x[0] > 1 ? ' ×' + x[0] : x[0] ? '' : ' ✗'}</span>`).join('')}</div><p class="mut" style="margin:2px 0">QoS 1: sent again until the acknowledgement (PUBACK) comes back</p>`;
    s.innerHTML = `QoS 0: <b>${cnt(q0, x => x[0])} of 20</b> reached the broker, ${cnt(q0, x => !x[0])} lost. QoS 1: <b>${cnt(q1, x => x[0])} of 20</b> reached it, but <b>${cnt(q1, x => x[0] > 1)}</b> arrived more than once (their acknowledgement was lost, so they were sent again), using ${sum(q1.map(x => x[1]))} sends instead of 20.`;
  }
  go(); note(box, 'Toy model of one hop (client to broker), not your data. MQTT over TCP rarely loses a packet for good; this shows what each QoS level promises.');
};
W.retain = box => {
  const ST = 'online ip=192.168.137.54 tcp=6000 udp=6001 modbus=502'; let stored = null, subs = [], step = 0, bOn = false;
  const steps = [['ESP32 B connects and publishes its state (retained)', () => { bOn = true; stored = ST; subs.forEach(x => x.got.push(['live', ST])); }],
    ['The gateway subscribes to mct431/b/state', () => { subs.push({ n: 'gateway', got: stored ? [['stored', stored]] : [] }); }],
    ['B\'s Wi-Fi drops without a goodbye', () => { bOn = false; }],
    ['The broker hears nothing for its keep-alive time and publishes B\'s last will', () => { stored = 'offline'; subs.forEach(x => x.got.push(['live', 'offline'])); }],
    ['A viewer subscribes now', () => { subs.push({ n: 'a new viewer', got: stored ? [['stored', stored]] : [] }); }]];
  const c = ctl(box), b1 = btn(c, '', () => { if (step < steps.length) { steps[step][1](); step++; go(); } }, 'p'); btn(c, '↺ From the start', () => { stored = null; subs = []; step = 0; bOn = false; go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    b1.textContent = step < steps.length ? `Next: ${steps[step][0]}` : 'Done'; b1.disabled = step >= steps.length;
    out.innerHTML = table(['', 'Now'], [['ESP32 B', bOn ? 'connected' : step ? '<b class="bad">gone</b>' : 'not connected yet'], ['Broker keeps for mct431/b/state', stored ? `"${stored}"` : 'nothing']].concat(subs.map(x => [x.n + ' received', x.got.map(([k, v]) => `"${v.length > 20 ? v.slice(0, 22) + '…' : v}" (${k})`).join(', ') || 'nothing yet'])));
    s.innerHTML = step ? `Step ${step}: ${steps[step - 1][0]}. ` + (step === 2 ? 'It joined late, but the broker gave it the stored state at once.' : step === 4 ? 'Everyone listening learns that B is gone, though B never said so.' : step === 5 ? 'A newcomer is told "offline" straight away, not an old "online".' : '') : 'Press Next.';
  }
  go(); note(box, 'Real topic and texts from station_b.ino; the timing is simplified.');
};
W.modbus = box => {
  let reg = { 200: 0, 201: 0, 202: 0, 203: 0, 204: 41 }, seq = 4, waiting = null, lastCount = 41, slow = true, logs = [];
  reg[202] = 3; reg[200] = 7;
  const c = ctl(box); seg(c, 'ESP32 B', [[true, 'slow (has not processed yet)'], [false, 'fast']], true, v => { slow = v; });
  btn(c, '1. Write the next record (FC16)', () => { seq++; waiting = seq; logs.push(`Write record seq ${seq} into registers 100-113: the write is confirmed. That proves DELIVERY only.`); if (!slow) proc(); go(); }, 'p');
  btn(c, 'B processes it', () => { if (waiting == null) logs.push('Nothing new to process.'); else proc(); go(); });
  btn(c, '2. Read registers 200-204 (FC03)', () => {
    const s = reg[201] << 16 | reg[202], fresh = reg[200] === 7 && s === seq && reg[204] !== lastCount;
    if (fresh) { lastCount = reg[204]; logs.push(`Read: seq ${s}, count ${reg[204]} (changed): <b class="ok">COMPLETED</b>, this is the answer to seq ${seq}.`); }
    else logs.push(`Read: seq ${s}, count ${reg[204]}: <b class="bad">STALE</b> (an old result). Read again; never take it as the answer.`);
    go(); });
  function proc() { reg[200] = 7; reg[201] = waiting >> 16; reg[202] = waiting & 65535; reg[203] = 0; reg[204]++; logs.push(`B checked seq ${waiting} and wrote the result block; count is now ${reg[204]}.`); waiting = null; }
  const out = add(box, 'div'), s = say(box);
  function go() {
    out.innerHTML = table(['Register', 'Name', 'Value'], [[100, 'REQ_LEN', 26], ['101-113', 'REQ_DATA', `record seq ${seq}`], [200, 'RES_TEST_ID', reg[200]], ['201-202', 'RES_SEQ', reg[201] << 16 | reg[202]], [203, 'RES_STATUS', reg[203]], [204, 'RES_COUNT', reg[204]]]);
    s.innerHTML = logs.slice(-3).join('<br>') || 'Press 1, then 2.';
  }
  go(); note(box, 'Real register map from modbus.py; the values are an example (test_id 7).');
};
