/* ===== widgets, parts 0-2: the project, bytes, one cable ===== */
/* the four devices; hi = boxes to highlight, ln = links to highlight */
function netPic(hi = [], ln = [], extra = '') {
  const box = (id, x, y, w, h, t, s) => `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="9" fill="${hi.includes(id) ? 'var(--acc2)' : 'var(--panel2)'}" stroke="${hi.includes(id) ? 'var(--acc)' : 'var(--line)'}" stroke-width="${hi.includes(id) ? 2.5 : 1}"/>` + tx(x + w / 2, y + h / 2 - (s ? 3 : -5), t, 'middle', 't') + (s ? tx(x + w / 2, y + h / 2 + 15, s) : '');
  const link = (id, x1, y1, x2, y2, t, lx, ly) => `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${ln.includes(id) ? 'var(--c2)' : 'var(--line)'}" stroke-width="${ln.includes(id) ? 5 : 2.5}" ${id === 'ab' ? '' : 'stroke-dasharray="7 5"'}/>` + tx(lx, ly, ln.includes(id) ? `<tspan font-weight="700">${t}</tspan>` : t);
  return svg(420, 186, link('ag', 104, 146, 140, 146, 'USB', 122, 136) + link('gb', 280, 146, 316, 146, 'Wi-Fi', 298, 136) + link('og', 210, 46, 210, 112, 'Wi-Fi', 238, 84)
    + box('op', 140, 4, 140, 42, 'Operator PC') + box('gw', 140, 112, 140, 66, 'Gateway', 'laptop + broker') + box('a', 4, 112, 100, 66, 'ESP32 A', 'production') + box('b', 316, 112, 100, 66, 'ESP32 B', 'inspection') + extra);
}
W.journey = box => {
  const J = A.journey, P = [
    ['op', 'og', 'The operator pressed Start on the web page. The request reached the gateway (step 1: it arrived).'],
    ['gw', '', 'The gateway checked the request: the line was Idle and the numbers were in range (step 2: accepted).'],
    ['b', 'gb', 'The gateway sent the inspection rule to ESP32 B over Wi-Fi: N = 5, K = 2, 900 ms per inspection. B says it arrived.'],
    ['b', 'gb', 'B checked the three numbers and accepted them.'],
    ['b', 'gb', 'B finished: the rule is now active.'],
    ['a', 'ag', 'The gateway told ESP32 A over the USB cable: make 60 parts, numbered from 866, one every 400 ms.'],
    ['a', 'ag', 'A accepted.'], ['a', 'ag', 'A finished setting up: production runs.'],
    ['gw', '', 'The gateway writes down the batch: parts 866 to 925.'],
    ['op', 'og', 'Only now does the operator see "batch 1 started": every step before it was confirmed.'],
    ['a', 'ag', '400 ms later A finished part 866 and sent it. The message arrived with a correct check code.'],
    ['gw', '', 'The gateway put part 866 in its waiting line (1 of 5 places).'],
    ['b', 'gb', 'The gateway sent "inspect part 866" to B. B says it arrived.'],
    ['b', 'gb', 'B started inspecting.'],
    ['b', 'gb', '900 ms later B finished. Part 866 passes: (866 + 2) divided by 5 leaves 3, not 0.']];
  let i = 0; const pic = add(box, 'div'), s = say(box), lg = add(box, 'div'), c = ctl(box);
  const b1 = btn(c, '◀ Back', () => { i = Math.max(0, i - 1); go(); }), b2 = btn(c, 'Next ▶', () => { i = Math.min(J.length - 1, i + 1); go(); }, 'p'); btn(c, '↺ From the start', () => { i = 0; go(); });
  function go() { const [h, l, t] = P[i]; pic.innerHTML = netPic([h], [l]); s.innerHTML = `<b>Step ${i + 1} of ${J.length}</b> (${J[i].slice(0, 12)}): ${t}`; lg.innerHTML = logBox(J.slice(0, i + 1).slice(-6)); b1.disabled = !i; b2.disabled = i === J.length - 1; }
  go();
};
W.lossy = box => {
  const c = ctl(box); let seed = 11;
  const sl = slider(c, 'Lost', 0, 40, 1, 10, go, v => v + '%'), sd = slider(c, 'Delay spread', 0, 400, 10, 300, go, v => v + ' ms'), du = slider(c, 'Duplicated', 0, 30, 1, 5, go, v => v + '%');
  btn(c, 'Send again', () => { seed++; go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    const r = rng(seed), arr = [];
    for (let i = 1; i <= 20; i++) { const lost = r() < sl.v / 100, d1 = r() * sd.v, dup = r() < du.v / 100, d2 = r() * sd.v; if (!lost) arr.push([100 * i + 10 + d1, i]); if (!lost && dup) arr.push([100 * i + 10 + d2 + 15, i]); }
    arr.sort((a, b) => a[0] - b[0]); let mx = 0, ooo = 0; const seen = new Set(), cells = arr.map(([, i]) => { let k = ''; if (seen.has(i)) k = 'dup'; else if (i < mx) { k = 'ooo'; ooo++; } seen.add(i); mx = Math.max(mx, i); return [i, k]; });
    const miss = []; for (let i = 1; i <= 20; i++) if (!seen.has(i)) miss.push(i); const dups = cells.filter(x => x[1] === 'dup').length;
    out.innerHTML = `<p class="mut" style="margin:4px 0">Sent, in order:</p><div class="bytes">${Array.from({ length: 20 }, (_, k) => `<span class="${miss.includes(k + 1) ? 'b' : ''}">${k + 1}${miss.includes(k + 1) ? ' ✗' : ''}</span>`).join('')}</div><p class="mut" style="margin:8px 0 4px">Arrived, in the order they arrived:</p><div class="bytes">${cells.map(([i, k]) => `<span class="${k === 'dup' ? 'w' : k === 'ooo' ? 'g2' : ''}">${i}${k === 'dup' ? ' again' : k === 'ooo' ? ' late' : ''}</span>`).join('')}</div>`;
    s.innerHTML = `20 sent. <b>${seen.size}</b> different messages arrived, <b>${miss.length}</b> never arrived${miss.length ? ' (' + miss.join(', ') + ')' : ''}, <b>${dups}</b> arrived twice, <b>${ooo}</b> arrived after a higher number (out of order).`;
  }
  go(); note(box, 'Toy link, not your data: messages leave every 100 ms and each one takes 10 ms plus a random extra delay. The random numbers are fixed per "Send again" press, so the same settings give the same result.');
};
W.map = box => {
  const I = {
    a: ['ESP32 A (production station)', 'Makes one virtual part per cycle and hands it to the gateway. Connected by the <b>USB cable</b>: the only wired link. It also answers benchmark records on the cable.'],
    ag: ['The USB cable (wired)', 'Carries short text messages (for example "PART 934") packed in records, at 115200 bits per second. No address, no Wi-Fi: just two ends.'],
    gw: ['The gateway laptop', 'Runs three programs: the <b>broker</b> (the MQTT post office, port 1883), the <b>gateway</b> (queue, state machine, web page on port 8080) and the <b>benchmark</b>. Its Wi-Fi hotspot gives it the address 192.168.137.1.'],
    gb: ['Wi-Fi between the laptop and ESP32 B', 'Production commands and answers travel as MQTT messages through the broker. The benchmark also uses TCP (port 6000), UDP (6001) and Modbus TCP (502) to B on this same radio channel.'],
    b: ['ESP32 B (inspection station)', 'Inspects each part with the examiner\'s rule and answers PASS or FAIL. In the Nov 30 log its hotspot address was 192.168.137.54.'],
    og: ['Wi-Fi between the operator PC and the laptop', 'The operator\'s browser opens the gateway\'s page (HTTP, port 8080) and gets live status. Signed commands can also go over MQTT.'],
    op: ['The operator PC', 'A second computer (or a phone) on the laptop\'s hotspot. Only a browser, or the small MQTT operator tool, runs here.'] };
  const pic = add(box, 'div'), s = say(box), c = ctl(box); let cur = 'ag';
  seg(c, 'Look at', [['a', 'ESP32 A'], ['ag', 'USB cable'], ['gw', 'Laptop'], ['gb', 'Wi-Fi to B'], ['b', 'ESP32 B'], ['og', 'Wi-Fi to operator'], ['op', 'Operator PC']], cur, v => { cur = v; go(); });
  function go() { pic.innerHTML = netPic(cur.length === 2 ? [] : [cur], cur.length === 2 ? [cur] : []); s.innerHTML = `<b>${I[cur][0]}.</b> ${I[cur][1]}`; }
  go();
};
W.byte = box => {
  let v = 0xC0; const g = add(box, 'div', 'bits'), s = say(box), c = ctl(box);
  [['C0 (192)', 0xC0], ['"A" (65)', 65], ['255', 255], ['0', 0]].forEach(([t, x]) => btn(c, t, () => { v = x; go(); }));
  function go() {
    g.innerHTML = ''; for (let k = 7; k >= 0; k--) { const on = v >> k & 1, b = add(g, 'button', on ? 'on' : '', `${on}<small>${2 ** k}</small>`); b.type = 'button'; b.setAttribute('aria-label', `bit worth ${2 ** k}, now ${on}`); b.onclick = () => { v ^= 1 << k; go(); }; }
    const parts = []; for (let k = 7; k >= 0; k--) if (v >> k & 1) parts.push(2 ** k);
    s.innerHTML = `Bits <b>${v.toString(2).padStart(8, '0')}</b> = ${parts.join(' + ') || '0'} = <b>${v}</b>. In hex: <b>${hx(v).toUpperCase()}</b> (${v >> 4} × 16 + ${v & 15}).` + (v >= 32 && v < 127 ? ` As a text character: "<b>${esc(String.fromCharCode(v))}</b>".` : '');
  }
  go();
};
W.endian = box => {
  const c = ctl(box); let n = 1393, sz = 4;
  const i = inp(c, 'Number', n, x => { n = Math.max(0, Math.floor(+x) || 0); go(); }, 130); seg(c, 'Bytes', [[2, '2'], [4, '4']], 4, v => { sz = v; go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    const max = 2 ** (8 * sz) - 1, v = Math.min(n, max), b = be(v, sz), lit = [...b].reverse(), wrong = lit.reduce((t, x) => t * 256 + x, 0);
    out.innerHTML = `<p class="mut" style="margin:2px 0">Big-endian (your project): the most significant byte first</p><div class="bytes">${b.map((x, k) => `<span class="k2">${hx(x)}<small>× 256<sup>${sz - 1 - k}</sup></small></span>`).join('')}</div><p class="mut" style="margin:8px 0 2px">Little-endian (the other order)</p><div class="bytes">${lit.map(x => `<span>${hx(x)}</span>`).join('')}</div>`;
    s.innerHTML = (n > max ? `${n} does not fit in ${sz} bytes; the largest is ${max}. ` : '') + `${v} = ${b.map((x, k) => `${x} × 256<sup>${sz - 1 - k}</sup>`).join(' + ')}. Big-endian bytes: <b>${hexs(b)}</b>. A receiver that wrongly reads them as little-endian gets <b>${wrong}</b>.`;
  }
  go();
};
W.ascii = box => {
  const c = ctl(box); let t = 'PART 934'; inp(c, 'Text', t, x => { t = x.slice(0, 24); go(); }, 180);
  const out = add(box, 'div'), s = say(box);
  function go() {
    const bad = [...t].filter(ch => ch.charCodeAt(0) > 126 || ch.charCodeAt(0) < 32);
    out.innerHTML = `<div class="bytes">${[...t].map(ch => `<span class="k4">${hx(ch.charCodeAt(0) & 255)}<small>${ch === ' ' ? 'space' : esc(ch)} = ${ch.charCodeAt(0)}</small></span>`).join('')}</div>`;
    s.innerHTML = bad.length ? `"${esc(bad.join(''))}" is not plain ASCII: your stations only send plain letters, digits and spaces.` : `"${esc(t)}" is <b>${t.length}</b> bytes: <b>${hexs(ascii(t))}</b>. The digits are text: "9" is byte ${'9'.charCodeAt(0)}, not the number 9.`;
  }
  go();
};
W.mod = box => {
  const c = ctl(box); let a = 870, n = 5;
  const sa = slider(c, 'Number a', 0, 1200, 1, a, v => { a = v; go(); }), sn = slider(c, 'Divide by n', 1, 300, 1, n, v => { n = v; go(); });
  const c2 = ctl(box); btn(c2, 'Inspection rule: part 868, K = 2, N = 5', () => { sa.v = a = 870; sn.v = n = 5; go(); }); btn(c2, 'Benchmark data byte: 290 + 10, n = 256', () => { sa.v = a = 300; sn.v = n = 256; go(); });
  const pic = add(box, 'div'), s = say(box);
  function go() {
    const q = Math.floor(a / n), r = a % n, R = 62, cx = 210, cy = 76; let g = '';
    if (n <= 60) for (let k = 0; k < n; k++) { const t = 2 * Math.PI * k / n - Math.PI / 2, x = cx + R * Math.cos(t), y = cy + R * Math.sin(t); g += `<circle cx="${x}" cy="${y}" r="${k === r ? 7 : 3.5}" fill="${k === r ? 'var(--c2)' : 'var(--line)'}" data-t="remainder ${k}"/>` + (n <= 12 || k === r || k === 0 ? tx(cx + (R + 15) * Math.cos(t), cy + (R + 15) * Math.sin(t) + 4, k, 'middle', k === r ? 't' : '') : ''); }
    else g = `<rect x="20" y="66" width="380" height="16" rx="8" fill="var(--panel2)" stroke="var(--line)"/><circle cx="${20 + 380 * r / (n - 1 || 1)}" cy="74" r="8" fill="var(--c2)"/>` + tx(20, 104, '0', 'start') + tx(400, 104, n - 1, 'end') + tx(20 + 380 * r / (n - 1 || 1), 56, r, 'middle', 't');
    pic.innerHTML = svg(420, 160, g);
    s.innerHTML = `${a} = <b>${q}</b> × ${n} + <b>${r}</b>, so ${a} mod ${n} = <b>${r}</b>. Going round a clock of ${n} places ${q} full times leaves you at ${r}.` + (r === 0 ? ' Remainder 0: a divides exactly.' : '');
  }
  go();
};
W.baud = box => {
  const c = ctl(box); let m = 'b128', baud = 115200;
  seg(c, 'Message', [['part', '"PART 934"'], ['b16', 'Record 16 B'], ['b64', '64 B'], ['b128', '128 B']], m, v => { m = v; go(); });
  seg(c, 'Speed', [[9600, '9600'], [115200, '115200'], [921600, '921600']], baud, v => { baud = v; go(); });
  const s = say(box), t = add(box, 'div');
  function go() {
    const f = m === 'part' ? atr(0, 0x571, ascii('PART 934')) : atr(1, 0, benchPay(0, +m.slice(1))), wire = slipEnc(f).length, ans = slipEnc(atr(1, 0, [0])).length;
    const ms = b => b * 10 / baud * 1000, size = m === 'part' ? null : +m.slice(1), row = size && A.normal.find(r => r.protocol === 'serial' && r.payload_bytes === size && r.rate_requested === 10);
    s.innerHTML = `${f.length} bytes of record + ${wire - f.length} framing bytes = <b>${wire} bytes</b> on the cable = ${wire * 10} bits (8 data bits + 1 start + 1 stop per byte). At ${baud} bits/s that takes <b>${f2(ms(wire))} ms</b>.` + (size ? ` The ${ans}-byte answer adds ${f2(ms(ans))} ms, so the cable alone needs about <b>${f2(ms(wire + ans))} ms</b> for the round trip.` : '');
    t.innerHTML = row && baud === 115200 ? `<p class="mut" style="margin-top:8px">Measured on your board at 10 records/s (average of 3 runs × 500 records): round trip mean <b>${f2(row.rtt_mean_ms)} ms</b>, median ${f2(row.rtt_median_ms)} ms. The rest of the time is spent outside the cable (USB transfer and both programs' loops): a likely reason, not measured separately.</p>` : baud !== 115200 ? '<p class="mut" style="margin-top:8px">Your project uses 115200 bits/s; the other speeds are only for comparison.</p>' : '';
  }
  go();
};
W.crc = box => {
  const P = { hb: [A.frames.hb, 0, 'HB'], ok: [A.frames.ok866, 1, 'OK 866'], chk: [null, 0, '123456789'] };
  let key = 'hb', d = [], carried = null, bit = 0;
  const c = ctl(box); seg(c, 'Frame', [['hb', 'Heartbeat "HB"'], ['ok', '"OK 866"'], ['chk', 'Check text "123456789"']], key, v => { key = v; load(); });
  const c2 = ctl(box); seg(c2, 'Click a byte to flip its bit', [0, 1, 2, 3, 4, 5, 6, 7].map(k => [k, String(k)]), 0, v => { bit = v; }); btn(c2, '↺ Undo all flips', load);
  const g = add(box, 'div', 'bytes'), s = say(box), tb = add(box, 'div');
  function load() {
    if (key === 'chk') { d = ascii('123456789'); carried = 0x29B1; } else { const b = P[key][0].match(/\[(.*)\]/)[1].split(' ').map(x => parseInt(x, 16)); d = b.slice(0, -2); carried = b[b.length - 2] << 8 | b[b.length - 1]; }
    go();
  }
  function go() {
    const c = crc16(d), ok = c === carried; g.innerHTML = '';
    d.forEach((x, k) => { const b = add(g, 'button', k < 8 && key !== 'chk' ? 'k2' : 'k4', `${hx(x)}<small>${k}</small>`); b.type = 'button'; b.setAttribute('aria-label', `byte ${k}: ${hx(x)}, click to flip bit ${bit}`); b.onclick = () => { d[k] ^= 1 << bit; go(); }; });
    add(g, 'span', 'k5', `${hx(carried >> 8)} ${hx(carried & 255)}<small>CRC carried</small>`);
    s.innerHTML = `The receiver computes the CRC of the ${d.length} bytes: <b>${hx(c >> 8)} ${hx(c & 255)}</b>. The frame carried <b>${hx(carried >> 8)} ${hx(carried & 255)}</b>. ` + (ok ? '<b class="ok">They match: the frame is accepted.</b>' : '<b class="bad">They differ: the frame is damaged and is dropped.</b>');
    let cc = 0xFFFF; const rows = d.map((x, k) => { cc ^= x << 8; for (let j = 0; j < 8; j++) cc = (cc & 0x8000 ? (cc << 1) ^ 0x1021 : cc << 1) & 0xFFFF; return [k, hx(x), cc.toString(16).padStart(4, '0')]; });
    tb.innerHTML = `<details><summary>Show the running CRC after each byte</summary>${table(['Byte', 'Value', 'CRC so far (starts at ffff)'], rows)}</details>`;
  }
  load();
};
W.atr = box => {
  let kind = 'prod', text = 'PART 934', seq = 1393, tid = 1, size = 16; const c = ctl(box), c2 = ctl(box);
  seg(c, 'Record', [['prod', 'Production text'], ['bench', 'Benchmark record']], kind, v => { kind = v; draw(); });
  function draw() {
    c2.innerHTML = '';
    if (kind === 'prod') inp(c2, 'Text', text, x => { text = x.replace(/[^\x20-\x7e]/g, '').slice(0, 30); go(); }, 150);
    else { inp(c2, 'test_id', tid, x => { tid = clamp(Math.floor(+x) || 1, 1, 65535); go(); }, 80); seg(c2, 'Payload', [[16, '16 B'], [64, '64 B'], [128, '128 B']], size, v => { size = v; go(); }); }
    inp(c2, 'seq', seq, x => { seq = clamp(Math.floor(+x) || 0, 0, 4294967295); go(); }, 110); go();
  }
  const out = add(box, 'div'), s = say(box);
  function go() {
    const pay = kind === 'prod' ? ascii(text) : benchPay(seq, size), t = kind === 'prod' ? 0 : tid, f = atr(t, seq, pay), n = pay.length;
    const grp = (a, b, k, name) => `<span class="grp"><span class="bytes">${f.slice(a, b).map(x => `<span class="${k}">${hx(x)}</span>`).join('')}</span><small>${name}</small></span>`;
    out.innerHTML = `<div class="flds">${grp(0, 2, 'k1', 'test_id (2)')}${grp(2, 6, 'k2', 'seq (4)')}${grp(6, 8, 'k3', 'payload_len (2)')}${grp(8, 8 + n, 'k4', `payload (${n})`)}${grp(8 + n, 10 + n, 'k5', 'crc16 (2)')}</div>`;
    s.innerHTML = `test_id ${t} (${t ? 'a benchmark record' : 'a production message'}), seq ${seq}, ${n} payload bytes. Total <b>${f.length} bytes</b> = 10 bytes of header and check + ${n}. CRC over the first ${f.length - 2} bytes: <b>${hexs(f.slice(-2))}</b>.` + (kind === 'bench' ? ` Payload byte i = (seq + i) mod 256, so it starts at ${seq % 256}.` : '');
  }
  draw();
};
W.slip = box => {
  let pre = 'bench', noise = false; const c = ctl(box);
  seg(c, 'Frame', [['prod', '"PART 934" record'], ['bench', 'Benchmark 64 B, seq 190']], pre, v => { pre = v; go(); });
  seg(c, 'Before it on the cable', [[false, 'nothing'], [true, '3 noise bytes']], false, v => { noise = v; go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    const f = pre === 'prod' ? atr(0, 0x571, ascii('PART 934')) : atr(1, 190, benchPay(190, 64)), e = slipEnc(f), wire = noise ? [0x13, 0x37, 0x05, ...e] : e;
    const cls = []; for (let k = 0; k < wire.length; k++) { const b = wire[k], p = wire[k - 1]; cls.push(noise && k < 3 ? 'n' : b === 0xC0 ? 'end' : b === 0xDB ? 'esc' : (p === 0xDB && (b === 0xDC || b === 0xDD)) ? 'esc' : ''); }
    out.innerHTML = `<p class="mut" style="margin:2px 0">On the cable (END = C0 marks the frame edges, DB starts a two-byte escape):</p><div class="bytes">${wire.map((b, k) => `<span class="${cls[k]}">${hx(b)}${cls[k] === 'end' ? '<small>END</small>' : cls[k] === 'esc' ? '<small>escape</small>' : cls[k] === 'n' ? '<small>noise</small>' : ''}</span>`).join('')}</div>`;
    /* decode exactly like SlipDecoder in atr.py, then check like parse_atr */
    const frames = []; let buf = [], es = false; for (const b of wire) { if (b === 0xC0) { if (buf.length) frames.push(buf); buf = []; es = false; } else if (es) { buf.push(b === 0xDC ? 0xC0 : b === 0xDD ? 0xDB : b); es = false; } else if (b === 0xDB) es = true; else buf.push(b); }
    const verdict = fr => fr.length < 10 ? 'too short: dropped' : fr.length !== 10 + (fr[6] << 8 | fr[7]) ? 'wrong length: dropped' : crc16(fr.slice(0, -2)) !== (fr[fr.length - 2] << 8 | fr[fr.length - 1]) ? 'bad CRC: dropped' : 'good: accepted';
    const inC0 = f.filter(b => b === 0xC0).length, inDB = f.filter(b => b === 0xDB).length;
    s.innerHTML = `The ${f.length}-byte record contains ${inC0} byte C0 and ${inDB} byte DB, so ${inC0 + inDB} escape byte${inC0 + inDB === 1 ? '' : 's'} + 2 END bytes are added: <b>${e.length} bytes</b> on the cable. The receiver found <b>${frames.length}</b> frame${frames.length > 1 ? 's' : ''}: ` + frames.map((fr, k) => `frame ${k + 1} (${fr.length} bytes) is ${verdict(fr)}`).join('; ') + '.';
  }
  go();
};
W.seqflags = box => {
  const NAMES = [[1, 'CRC bad'], [2, 'length bad'], [4, 'payload bad'], [8, 'duplicate'], [16, 'out of order'], [32, 'gap']];
  let st, log;
  const reset = () => { st = { test: null, seen: new Set(), exp: 0, last: -1, sent: [] }; log = []; };
  /* the receiver: the same checks and order as BenchReceiver.check (atr.py) and handleBench (both ESP32s) */
  function recv(tid, seq, corrupt) {
    let f = 0; if (corrupt) f |= 1;
    if (!f) { if (tid !== st.test) { st.test = tid; st.seen = new Set(); st.exp = 0; }
      if (st.seen.has(seq)) f |= 8; else { if (seq < st.exp) f |= 16; else if (seq > st.exp) f |= 32; st.seen.add(seq); st.exp = Math.max(st.exp, seq + 1); } }
    log.push([tid, seq, f, st.exp]); st.sent.push(seq);
  }
  let tid = 7; const c = ctl(box), nextSeq = () => st.sent.length ? Math.max(...st.sent) + 1 : 0;
  btn(c, 'Send the next one', () => { recv(tid, nextSeq()); go(); }, 'p'); btn(c, 'Skip one', () => { recv(tid, nextSeq() + 1); go(); });
  btn(c, 'Repeat the last one', () => { recv(tid, st.sent.length ? st.sent[st.sent.length - 1] : 0); go(); }); btn(c, 'Send a missing one late', () => { const mx = nextSeq(); let m = -1; for (let k = 0; k < mx; k++) if (!st.seen.has(k)) { m = k; break; } recv(tid, m < 0 ? 0 : m); go(); });
  btn(c, 'Send the next one damaged', () => { recv(tid, nextSeq(), true); go(); }); btn(c, 'New run (new test_id)', () => { tid++; recv(tid, 0); go(); }); btn(c, '↺ Clear', () => { reset(); go(); });
  const out = add(box, 'div'), s = say(box);
  function go() {
    out.innerHTML = log.length ? table(['test_id', 'seq', 'Status byte', 'Meaning', 'Expected next'], log.map(([t, q, f, e]) => [t, q, f, f ? NAMES.filter(([v]) => f & v).map(x => x[1]).join(' + ') : 'correct', e])) : '<p class="mut">Nothing received yet.</p>';
    const l = log[log.length - 1]; s.innerHTML = l ? `Last record: seq ${l[1]} → status <b>${l[2]}</b>${l[2] ? ' (' + NAMES.filter(([v]) => l[2] & v).map(x => x[1]).join(' + ') + ')' : ' (correct)'}. The receiver now expects seq ${l[3]} and has seen ${st.seen.size} different records of this run.` : 'Press a button to send a record.';
  }
  reset(); [0, 1, 2].forEach(q => recv(tid, q)); go();
};
