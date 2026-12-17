"""
Turn a pktmon capture of TCP port 5000 into a clean, annotated Wireshark file (capture_wifi.ps1 runs this).

    python annotate_capture.py logs/wifi_capture_X.pcapng logs/wifi_capture_X_annotated.pcapng

pktmon has two quirks on the Windows hotspot adapter, fixed in the copy (the original file is not changed):
  * it logs raw Wi-Fi (802.11) frames but labels the file "Ethernet": the copy gets the right label,
    IEEE 802.11 (link type 105). The frame bytes are not changed.
  * it logs every frame twice: byte-identical copies are left out, like Wireshark's `editcap -d`.
Then it decodes our messages (2-byte length + text) and adds a Wireshark packet comment to the key packets.
"""
import struct
import sys

src, dst = sys.argv[1], sys.argv[2]
data = open(src, "rb").read()
GATEWAY = "192.168.137.1"

# ---- split the pcapng file into blocks (pktmon writes little-endian pcapng)
assert struct.unpack_from("<I", data, 8)[0] == 0x1A2B3C4D, "not a little-endian pcapng file"
blocks, pos = [], 0
while pos < len(data):
    btype, blen = struct.unpack_from("<II", data, pos)
    blocks.append((btype, data[pos:pos + blen]))
    pos += blen


def frame_of(raw):
    """The captured bytes of an Enhanced Packet Block."""
    cap = struct.unpack_from("<I", raw, 20)[0]
    return raw[28:28 + cap]


def ip_offset(frame):
    """Where the IPv4 header starts, for an 802.11 data frame or an Ethernet frame (None if neither)."""
    if len(frame) > 34 and (frame[0] >> 2) & 3 == 2:      # 802.11 data frame
        hdr = 24 + (2 if frame[0] & 0x80 else 0)           # + QoS control
        hdr += 6 if frame[1] & 0x03 == 0x03 else 0         # + 4th address
        hdr += 4 if frame[0] & 0x80 and frame[1] & 0x80 else 0  # + HT control
        if frame[hdr:hdr + 3] == b"\xaa\xaa\x03" and frame[hdr + 6:hdr + 8] == b"\x08\x00":
            return hdr + 8, True
    if len(frame) > 14 and frame[12:14] == b"\x08\x00":    # Ethernet II
        return 14, False
    return None, False


# ---- decode every frame down to TCP
packets, wifi = [], 0
for i, (btype, raw) in enumerate(blocks):
    if btype != 6:
        continue
    frame = frame_of(raw)
    off, is_wifi = ip_offset(frame)
    if off is None or frame[off + 9] != 6:                 # not IPv4/TCP
        continue
    wifi += is_wifi
    ihl, total = (frame[off] & 0x0F) * 4, struct.unpack_from("!H", frame, off + 2)[0]
    sip = ".".join(map(str, frame[off + 12:off + 16]))
    dip = ".".join(map(str, frame[off + 16:off + 20]))
    t = off + ihl
    sport, dport, seq = struct.unpack_from("!HHI", frame, t)
    flags, doff = frame[t + 13], (frame[t + 12] >> 4) * 4
    packets.append((i, sip, sport, dip, dport, seq, flags, frame[t + doff:off + total]))

relabel = packets and wifi == len(packets)
established = {dport for i, sip, sport, dip, dport, seq, flags, pl in packets if sip == GATEWAY and flags & 0x12 == 0x12}

# ---- comments
comments, drop, seen = {}, set(), set()
buffers, next_seq, rules = {}, {}, {}
rule, hb_noted, refused_noted, syn_noted = None, False, False, set()
messages = []


def note(i, text):
    comments.setdefault(i, []).append(text)


for i, sip, sport, dip, dport, seq, flags, payload in packets:
    frame = frame_of(blocks[i][1])
    if frame in seen:                                      # logged twice by pktmon
        drop.add(i)
        continue
    seen.add(frame)
    sender = "gateway" if sip == GATEWAY else "ESP32 B"
    b_port = dport if sip == GATEWAY else sport
    if flags & 0x12 == 0x02:                               # SYN
        if b_port in established and b_port in syn_noted:
            note(i, "SYN sent again (TCP retransmission): the first SYN got no answer in time, so ESP32 B's TCP resends it.")
        elif b_port in established:
            syn_noted.add(b_port)
            note(i, f"TCP handshake 1/3 (SYN): ESP32 B ({sip}) connects to the gateway's port {dport}. B is the client, the gateway is the server.")
        elif not refused_noted:
            refused_noted = True
            note(i, f"ESP32 B ({sip}) tries to connect to port {dport}, but the gateway program is not running yet, so Windows refuses (RST). B tries again every 2 s.")
    elif flags & 0x12 == 0x12:
        note(i, "TCP handshake 2/3 (SYN-ACK): the gateway accepts the connection.")
    if flags & 0x05 and b_port in established:             # FIN or RST
        note(i, f"Connection closed by the {sender} ({'FIN' if flags & 1 else 'RST'}): the gateway program was stopped.")
    if not payload:
        continue
    key = (sip, sport)
    if key in next_seq and seq < next_seq[key]:            # resent data: already decoded
        continue
    next_seq[key] = seq + len(payload)
    buf = buffers.get(key, b"") + payload
    while len(buf) >= 2 and len(buf) >= 2 + struct.unpack_from("!H", buf)[0]:
        n = struct.unpack_from("!H", buf)[0]
        text, buf = buf[2:2 + n].decode("ascii", "replace"), buf[2 + n:]
        messages.append((sender, text))
        w = text.split()
        size = f"[{n + 2} bytes = 2-byte length {n} + text]"
        if w[0] == "HB":
            if not hb_noted:
                hb_noted = True
                note(i, f"{size} 'HB': heartbeat from ESP32 B, every 1 s. The gateway marks B offline after 3 s of silence.")
        elif w[0] == "CONFIG":
            rules[w[1]] = (int(w[2]), int(w[3]))
            note(i, f"{size} '{text}': command {w[1]} gives ESP32 B the examiner's rule at run time: "
                    f"FAIL if (part_id + {w[3]}) mod {w[2]} == 0, inspection time {w[4]} ms.")
        elif w[0] == "JOB":
            note(i, f"{size} '{text}': job request for part {w[1]}. The job id is the part id, unchanged from the USB serial link.")
        elif w[0] == "RCVD":
            note(i, f"{size} '{text}': event 1 DELIVERY - message {w[1]} arrived at ESP32 B.")
        elif w[0] == "OK":
            note(i, f"{size} '{text}': event 2 ACCEPTANCE - ESP32 B checked message {w[1]} and will do it.")
        elif w[0] == "BAD":
            note(i, f"{size} '{text}': event 2 REJECTED - message {w[1]} was delivered but NOT accepted: {' '.join(w[2:])}.")
        elif w[0] == "DONE" and len(w) == 2:
            rule = rules.get(w[1], rule)
            note(i, f"{size} '{text}': event 3 COMPLETION - command {w[1]} finished (the rule is now active on ESP32 B).")
        elif w[0] == "DONE":
            check = ""
            if rule:
                r = (int(w[1]) + rule[1]) % rule[0]
                check = f" Check: ({w[1]} + {rule[1]}) mod {rule[0]} = {r}, so {'FAIL' if r == 0 else 'PASS'}."
            note(i, f"{size} '{text}': event 3 COMPLETION - ESP32 B finished inspecting part {w[1]}: "
                    f"verdict {w[2]}, same id as the JOB request.{check}")
    buffers[key] = buf

# ---- write the copy: right link type, no duplicates, comments added (pcapng option 1 = opt_comment)
out = bytearray()
for i, (btype, raw) in enumerate(blocks):
    if i in drop:
        continue
    if btype == 1 and relabel:
        raw = raw[:8] + struct.pack("<H", 105) + raw[10:]
    if btype == 6 and i in comments:
        cap = struct.unpack_from("<I", raw, 20)[0]
        end = 28 + cap + (-cap % 4)
        old, o = b"", end
        while o < len(raw) - 4:
            code, ln = struct.unpack_from("<HH", raw, o)
            if code == 0:
                break
            old += raw[o:o + 4 + ln + (-ln % 4)]
            o += 4 + ln + (-ln % 4)
        new = b""
        for c in comments[i]:
            v = c.encode()
            new += struct.pack("<HH", 1, len(v)) + v + b"\0" * (-len(v) % 4)
        body = raw[8:end] + new + old + struct.pack("<HH", 0, 0)
        raw = struct.pack("<II", 6, 12 + len(body)) + body + struct.pack("<I", 12 + len(body))
    out += raw
with open(dst, "wb") as f:
    f.write(out)

counts = {}
for _, text in messages:
    counts[text.split()[0]] = counts.get(text.split()[0], 0) + 1
print(f"{len(packets)} TCP frames read ({wifi} Wi-Fi), {len(drop)} duplicate copies left out, "
      f"{len(comments)} packets commented. Messages: {counts}")
print(f"Saved {dst}")
