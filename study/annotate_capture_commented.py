# ================================================================================================================
# annotate_capture_commented.py: a copy of annotate_capture.py with an explanation of the whole file, of every
# block and of every line. The CODE is exactly the same as in annotate_capture.py; only comment lines were added.
#
# PART 1: THE SCRIPT IN GENERAL
# -----------------------------
# capture_wifi.ps1 records the Wi-Fi link between the gateway and ESP32 B with Windows' pktmon. That recording
# has two problems, and this script writes a corrected COPY (the original file is never changed):
#   1. pktmon records raw Wi-Fi (IEEE 802.11) frames but writes "Ethernet" in the file's header, so Wireshark
#      would decode the bytes wrongly. The copy gets the right label: link type 105 = IEEE 802.11.
#   2. pktmon records every frame twice. Exact duplicates are left out of the copy.
# Then it reads our messages (2-byte length + text) out of the TCP data and adds a Wireshark "packet comment"
# to the important packets ("JOB 25: job request for part 25 ..."), so the capture explains itself.
#
# How a .pcapng file is built (needed to follow the code):
#   The file is a row of BLOCKS. Every block is: type (4 bytes) | total length (4 bytes) | body | total
#   length again (4 bytes). pktmon writes the numbers little-endian (least significant byte first).
#     type 0x0A0D0D0A  Section Header Block: the file header. At byte 8 it has the "byte-order magic" 0x1A2B3C4D.
#     type 1           Interface Description Block: describes the capture adapter; bytes 8-9 = the link type.
#     type 6           Enhanced Packet Block (EPB): ONE captured packet. Bytes 20-23 = how many bytes were
#                      captured, the packet itself starts at byte 28 and is padded to a multiple of 4; after
#                      it come "options" (code 2 bytes | length 2 bytes | value). Option code 1 is a comment,
#                      code 0 ends the options.
#   Inside each packet: Wi-Fi header -> LLC/SNAP header -> IPv4 header -> TCP header -> our message bytes.
#
# Python tools used here:
#   * struct.unpack_from(format, data, offset) reads numbers out of bytes. "<" = little-endian,
#     "!" = network order (big-endian), I = 4-byte number, H = 2-byte number. It returns a tuple, so [0]
#     takes the first number. struct.pack() does the opposite: numbers -> bytes.
#   * data[a:b] is a "slice": the bytes from position a up to (not including) b.
#   * & | >> are bit operations: x & 0x0F keeps the low 4 bits, x >> 4 shifts right by 4 bits.
#
# PART 2: THE BLOCKS, IN FILE ORDER
# ---------------------------------
#   Block 0  Description        what it does and how to run it (the docstring)
#   Block 1  Read the file      read all bytes and cut them into pcapng blocks
#   Block 2  Helpers            frame_of(): the packet bytes of a block; ip_offset(): where IPv4 starts
#   Block 3  Decode to TCP      for every packet: addresses, ports, sequence number, flags, data
#   Block 4  Write comments     drop duplicates, rebuild our messages from the TCP data, explain each one
#   Block 5  Write the copy     fix the link type, leave out duplicates, put the comments into the blocks
#   Block 6  Summary            count the messages and print a summary
#
# PART 3 is the code: every block starts with a box, and every line has a comment just above it.
# ================================================================================================================

# ================================================================================================================
# BLOCK 0 - DESCRIPTION
# The docstring: what the script does and how to run it.
# ================================================================================================================
"""
Turn a pktmon capture of TCP port 5000 into a clean, annotated Wireshark file (capture_wifi.ps1 runs this).

    python annotate_capture.py logs/wifi_capture_X.pcapng logs/wifi_capture_X_annotated.pcapng

pktmon has two quirks on the Windows hotspot adapter, fixed in the copy (the original file is not changed):
  * it logs raw Wi-Fi (802.11) frames but labels the file "Ethernet": the copy gets the right label,
    IEEE 802.11 (link type 105). The frame bytes are not changed.
  * it logs every frame twice: byte-identical copies are left out, like Wireshark's `editcap -d`.
Then it decodes our messages (2-byte length + text) and adds a Wireshark packet comment to the key packets.
"""
# ================================================================================================================
# BLOCK 1 - READ THE FILE AND CUT IT INTO BLOCKS
# ================================================================================================================
# struct: reads numbers out of bytes and packs numbers into bytes.
import struct
# sys: the command line (sys.argv).
import sys

# The two file names from the command line: the input (src) and the output (dst).
src, dst = sys.argv[1], sys.argv[2]
# Read the whole input file as bytes ("rb" = read binary).
data = open(src, "rb").read()
# The gateway laptop's address on its hotspot; every packet is either from it or from ESP32 B.
GATEWAY = "192.168.137.1"

# ---- split the pcapng file into blocks (pktmon writes little-endian pcapng)
# Check that this is a little-endian pcapng file (the magic number at byte 8); otherwise stop with an error.
assert struct.unpack_from("<I", data, 8)[0] == 0x1A2B3C4D, "not a little-endian pcapng file"
# blocks = the list of (type, bytes of the block); pos = where the next block starts.
blocks, pos = [], 0
# Until the end of the file:
while pos < len(data):
    # read the block's type and total length (two 4-byte little-endian numbers)...
    btype, blen = struct.unpack_from("<II", data, pos)
    # ...keep the type and the block's bytes...
    blocks.append((btype, data[pos:pos + blen]))
    # ...and jump to the next block.
    pos += blen


# ================================================================================================================
# BLOCK 2 - HELPERS
# ================================================================================================================
# Give the packet bytes inside an Enhanced Packet Block.
def frame_of(raw):
    # The docstring.
    """The captured bytes of an Enhanced Packet Block."""
    # Bytes 20-23 of the block = how many packet bytes were captured.
    cap = struct.unpack_from("<I", raw, 20)[0]
    # The packet starts at byte 28.
    return raw[28:28 + cap]


# Find where the IPv4 header starts inside a packet.
def ip_offset(frame):
    # The docstring. The function returns two values: the position (or None) and "is it Wi-Fi?".
    """Where the IPv4 header starts, for an 802.11 data frame or an Ethernet frame (None if neither)."""
    # frame[0] is the first byte of the 802.11 header (the "frame control"). Bits 2-3 give the frame type;
    # type 2 is a data frame. (x >> 2) & 3 takes exactly those two bits.
    if len(frame) > 34 and (frame[0] >> 2) & 3 == 2:      # 802.11 data frame
        # The basic 802.11 data header is 24 bytes. If bit 7 of the first byte is set, it is a "QoS data" frame,
        # which has 2 more bytes.
        hdr = 24 + (2 if frame[0] & 0x80 else 0)           # + QoS control
        # If both "to DS" and "from DS" bits are set (frame[1] & 0x03 == 0x03), there is a 4th address: 6 more bytes.
        hdr += 6 if frame[1] & 0x03 == 0x03 else 0         # + 4th address
        # A QoS frame with the "order" bit (frame[1] & 0x80) set has an HT control field: 4 more bytes.
        hdr += 4 if frame[0] & 0x80 and frame[1] & 0x80 else 0  # + HT control
        # After the 802.11 header comes the LLC/SNAP header: AA AA 03, then 3 bytes, then the type 08 00 = IPv4.
        if frame[hdr:hdr + 3] == b"\xaa\xaa\x03" and frame[hdr + 6:hdr + 8] == b"\x08\x00":
            # So IPv4 starts 8 bytes after the 802.11 header, and the packet is Wi-Fi.
            return hdr + 8, True
    # Otherwise: is it an Ethernet frame carrying IPv4 (type 08 00 at bytes 12-13)?
    if len(frame) > 14 and frame[12:14] == b"\x08\x00":    # Ethernet II
        # Then IPv4 starts at byte 14, and the packet is not Wi-Fi.
        return 14, False
    # Neither: not something we can read.
    return None, False


# ---- decode every frame down to TCP
# ================================================================================================================
# BLOCK 3 - DECODE EVERY PACKET DOWN TO TCP
# ================================================================================================================
# packets = the list of decoded TCP packets; wifi = how many of them were Wi-Fi frames.
packets, wifi = [], 0
# enumerate() gives each block's position i together with the block.
for i, (btype, raw) in enumerate(blocks):
    # Only Enhanced Packet Blocks (type 6) hold packets...
    if btype != 6:
        # ...continue = skip the others and go to the next block.
        continue
    # The packet bytes.
    frame = frame_of(raw)
    # Where IPv4 starts, and whether it is Wi-Fi.
    off, is_wifi = ip_offset(frame)
    # Skip packets that are not IPv4, or whose IP "protocol" field (IP byte 9) is not 6 = TCP...
    if off is None or frame[off + 9] != 6:                 # not IPv4/TCP
        # ...by going on to the next block.
        continue
    # True counts as 1, so this counts the Wi-Fi packets.
    wifi += is_wifi
    # IP header length = low 4 bits of IP byte 0, times 4. IP total length = IP bytes 2-3 (header + TCP + data).
    ihl, total = (frame[off] & 0x0F) * 4, struct.unpack_from("!H", frame, off + 2)[0]
    # Source IP address: IP bytes 12-15, joined with dots ("192.168.137.1"). map(str, ...) turns each byte into text.
    sip = ".".join(map(str, frame[off + 12:off + 16]))
    # Destination IP address: IP bytes 16-19.
    dip = ".".join(map(str, frame[off + 16:off + 20]))
    # The TCP header starts right after the IP header.
    t = off + ihl
    # TCP bytes 0-1 = source port, 2-3 = destination port, 4-7 = sequence number (big-endian).
    sport, dport, seq = struct.unpack_from("!HHI", frame, t)
    # TCP byte 13 = the flags (FIN, SYN, RST, PSH, ACK, ...). The top 4 bits of TCP byte 12, times 4 = the TCP
    # header length.
    flags, doff = frame[t + 13], (frame[t + 12] >> 4) * 4
    # Keep: block position, source IP and port, destination IP and port, sequence number, flags, and the TCP data
    # (from the end of the TCP header to the end of the IP packet; Wi-Fi trailer bytes are left out).
    packets.append((i, sip, sport, dip, dport, seq, flags, frame[t + doff:off + total]))

# Change the label to 802.11 only if every packet was a Wi-Fi frame.
relabel = packets and wifi == len(packets)
# The set of ESP32 B ports whose connection the gateway accepted. A packet from the gateway with SYN and ACK
# both set (flags & 0x12 == 0x12) is the "SYN-ACK" that accepts a connection. {... for ... if ...} builds a set.
established = {dport for i, sip, sport, dip, dport, seq, flags, pl in packets if sip == GATEWAY and flags & 0x12 == 0x12}

# ---- comments
# ================================================================================================================
# BLOCK 4 - WORK OUT THE COMMENTS
# Go through the packets in order, leave out duplicates, rebuild our messages from the TCP data, and attach an
# explanation to the packets that matter.
# ================================================================================================================
# comments = {block position: [texts]}; drop = positions of duplicate copies; seen = packets met so far.
comments, drop, seen = {}, set(), set()
# buffers = bytes of a message that is not complete yet, per sender; next_seq = the next TCP sequence
# number expected from each sender; rules = {CONFIG id: (N, K)}.
buffers, next_seq, rules = {}, {}, {}
# rule = the rule in force; flags so that some comments are written only once; syn_noted = B ports whose
# first connection attempt already has a comment.
rule, hb_noted, refused_noted, syn_noted = None, False, False, set()
# Every message found, as (sender, text), for the summary at the end.
messages = []


# Attach a comment text to packet i.
def note(i, text):
    # setdefault() creates an empty list for i the first time, then append() adds the text.
    comments.setdefault(i, []).append(text)


# For every decoded TCP packet:
for i, sip, sport, dip, dport, seq, flags, payload in packets:
    # its bytes again...
    frame = frame_of(blocks[i][1])
    # ...if exactly the same bytes were seen before, it is pktmon's second copy:
    if frame in seen:                                      # logged twice by pktmon
        # mark it to be left out...
        drop.add(i)
        # ...and skip it.
        continue
    # Remember these bytes.
    seen.add(frame)
    # Who sent it.
    sender = "gateway" if sip == GATEWAY else "ESP32 B"
    # ESP32 B's port number on this connection (B's side changes with every new connection).
    b_port = dport if sip == GATEWAY else sport
    # SYN without ACK: a connection attempt. (In Python & is done before ==, so this is (flags & 0x12) == 0x02.)
    if flags & 0x12 == 0x02:                               # SYN
        # B already tried this same port before: the first SYN got no answer in time and is being resent.
        if b_port in established and b_port in syn_noted:
            # Comment it.
            note(i, "SYN sent again (TCP retransmission): the first SYN got no answer in time, so ESP32 B's TCP resends it.")
        # The first SYN of a connection that the gateway accepted:
        elif b_port in established:
            # note that this port has its comment now...
            syn_noted.add(b_port)
            # ...and explain the 3-way handshake, step 1.
            note(i, f"TCP handshake 1/3 (SYN): ESP32 B ({sip}) connects to the gateway's port {dport}. B is the client, the gateway is the server.")
        # A SYN that was never accepted (the gateway was not running yet); comment only the first one:
        elif not refused_noted:
            # remember it was commented...
            refused_noted = True
            # ...and explain it.
            note(i, f"ESP32 B ({sip}) tries to connect to port {dport}, but the gateway program is not running yet, so Windows refuses (RST). B tries again every 2 s.")
    # SYN and ACK: the gateway's answer.
    elif flags & 0x12 == 0x12:
        # Handshake step 2.
        note(i, "TCP handshake 2/3 (SYN-ACK): the gateway accepts the connection.")
    # FIN (0x01) or RST (0x04) on an accepted connection: the connection is being closed.
    if flags & 0x05 and b_port in established:             # FIN or RST
        # Say who closed it, and how.
        note(i, f"Connection closed by the {sender} ({'FIN' if flags & 1 else 'RST'}): the gateway program was stopped.")
    # No TCP data (only a TCP control packet such as an ACK):
    if not payload:
        # nothing more to do for this packet.
        continue
    # key = (sender address, sender port): one byte stream per direction.
    key = (sip, sport)
    # Data whose sequence number is before what we already decoded is a TCP retransmission:
    if key in next_seq and seq < next_seq[key]:            # resent data: already decoded
        # skip it.
        continue
    # The next new data from this sender must start here.
    next_seq[key] = seq + len(payload)
    # Add the new data to whatever was left over from earlier (a message can be split over two packets).
    buf = buffers.get(key, b"") + payload
    # While the buffer holds at least one complete message (2 length bytes + that many text bytes):
    while len(buf) >= 2 and len(buf) >= 2 + struct.unpack_from("!H", buf)[0]:
        # n = the text length from the first 2 bytes (big-endian).
        n = struct.unpack_from("!H", buf)[0]
        # Take the text out (as ASCII; bad bytes are replaced, not an error) and keep the rest for the next round.
        text, buf = buf[2:2 + n].decode("ascii", "replace"), buf[2 + n:]
        # Keep it for the summary.
        messages.append((sender, text))
        # The words of the message.
        w = text.split()
        # The size label, e.g. "[10 bytes = 2-byte length 8 + text]".
        size = f"[{n + 2} bytes = 2-byte length {n} + text]"
        # A heartbeat:
        if w[0] == "HB":
            # comment only the first one...
            if not hb_noted:
                # ...(remember that)...
                hb_noted = True
                # ...with what a heartbeat is for.
                note(i, f"{size} 'HB': heartbeat from ESP32 B, every 1 s. The gateway marks B offline after 3 s of silence.")
        # CONFIG id N K inspect_ms:
        elif w[0] == "CONFIG":
            # remember this command's rule (N, K)...
            rules[w[1]] = (int(w[2]), int(w[3]))
            # ...and explain it.
            note(i, f"{size} '{text}': command {w[1]} gives ESP32 B the examiner's rule at run time: "
                    # (continuation of the same text: two f-strings next to each other are joined into one)
                    f"FAIL if (part_id + {w[3]}) mod {w[2]} == 0, inspection time {w[4]} ms.")
        # JOB part_id:
        elif w[0] == "JOB":
            # explain it.
            note(i, f"{size} '{text}': job request for part {w[1]}. The job id is the part id, unchanged from the USB serial link.")
        # RCVD id:
        elif w[0] == "RCVD":
            # event 1, DELIVERY.
            note(i, f"{size} '{text}': event 1 DELIVERY - message {w[1]} arrived at ESP32 B.")
        # OK id:
        elif w[0] == "OK":
            # event 2, ACCEPTANCE.
            note(i, f"{size} '{text}': event 2 ACCEPTANCE - ESP32 B checked message {w[1]} and will do it.")
        # BAD id reason:
        elif w[0] == "BAD":
            # event 2, REJECTED, with the reason (' '.join() puts the remaining words back together with spaces).
            note(i, f"{size} '{text}': event 2 REJECTED - message {w[1]} was delivered but NOT accepted: {' '.join(w[2:])}.")
        # DONE with no verdict (two words) = the end of a CONFIG command:
        elif w[0] == "DONE" and len(w) == 2:
            # that CONFIG's rule is now in force (if we know it; otherwise keep the old one).
            rule = rules.get(w[1], rule)
            # event 3, COMPLETION.
            note(i, f"{size} '{text}': event 3 COMPLETION - command {w[1]} finished (the rule is now active on ESP32 B).")
        # DONE with a verdict = the end of an inspection:
        elif w[0] == "DONE":
            # no check text by default...
            check = ""
            # ...but if the rule is known...
            if rule:
                # ...compute (part_id + K) mod N...
                r = (int(w[1]) + rule[1]) % rule[0]
                # ...and show the check: FAIL when it is 0, PASS otherwise.
                check = f" Check: ({w[1]} + {rule[1]}) mod {rule[0]} = {r}, so {'FAIL' if r == 0 else 'PASS'}."
            # event 3, COMPLETION, with the verdict...
            note(i, f"{size} '{text}': event 3 COMPLETION - ESP32 B finished inspecting part {w[1]}: "
                    # ...and the check.
                    f"verdict {w[2]}, same id as the JOB request.{check}")
    # Keep the leftover bytes (start of an incomplete message) for this sender's next packet.
    buffers[key] = buf

# ---- write the copy: right link type, no duplicates, comments added (pcapng option 1 = opt_comment)
# ================================================================================================================
# BLOCK 5 - WRITE THE COPY
# pcapng option code 1 = a comment ("opt_comment"); Wireshark shows it in the packet list and details.
# ================================================================================================================
# The output file's bytes, built up block by block. A bytearray can grow.
out = bytearray()
# For every block of the original file:
for i, (btype, raw) in enumerate(blocks):
    # a duplicate copy...
    if i in drop:
        # ...is left out.
        continue
    # The interface description block (type 1), when all packets are Wi-Fi:
    if btype == 1 and relabel:
        # replace bytes 8-9 (the link type) with 105 = IEEE 802.11. Everything else stays the same.
        raw = raw[:8] + struct.pack("<H", 105) + raw[10:]
    # A packet block that gets comments: it must be rebuilt, because it becomes longer.
    if btype == 6 and i in comments:
        # How many packet bytes it holds.
        cap = struct.unpack_from("<I", raw, 20)[0]
        # Where the packet bytes end, rounded up to a multiple of 4 (-cap % 4 is the padding needed).
        end = 28 + cap + (-cap % 4)
        # old = the options the block already had; o = where the options start.
        old, o = b"", end
        # Read the existing options (stop before the final 4 length bytes):
        while o < len(raw) - 4:
            # each option is code (2 bytes) and length (2 bytes)...
            code, ln = struct.unpack_from("<HH", raw, o)
            # ...code 0 means "end of options"...
            if code == 0:
                # ...so stop.
                break
            # Keep this option (code, length, value and its padding).
            old += raw[o:o + 4 + ln + (-ln % 4)]
            # Go to the next option.
            o += 4 + ln + (-ln % 4)
        # Build the new comment options:
        new = b""
        # for each comment text of this packet:
        for c in comments[i]:
            # the text as bytes...
            v = c.encode()
            # ...option code 1, its length, the text, and zero bytes to pad it to a multiple of 4.
            new += struct.pack("<HH", 1, len(v)) + v + b"\0" * (-len(v) % 4)
        # The new block body: the fixed fields and the packet, then our comments, then the old options, then the
        # "end of options" marker (code 0, length 0).
        body = raw[8:end] + new + old + struct.pack("<HH", 0, 0)
        # Put the type (6) and the new total length in front, and the total length again at the end.
        raw = struct.pack("<II", 6, 12 + len(body)) + body + struct.pack("<I", 12 + len(body))
    # Add the block (changed or not) to the output.
    out += raw
# Open the output file for writing bytes ("wb")...
with open(dst, "wb") as f:
    # ...and write everything.
    f.write(out)

# ================================================================================================================
# BLOCK 6 - SUMMARY
# ================================================================================================================
# How many messages of each kind ({"HB": 30, "JOB": 6, ...}).
counts = {}
# For each message (the _ means "the sender is not needed here"):
for _, text in messages:
    # add 1 to the count of its first word (get(..., 0) gives 0 the first time).
    counts[text.split()[0]] = counts.get(text.split()[0], 0) + 1
# Print how many frames were read, how many duplicates were left out, how many packets got comments...
print(f"{len(packets)} TCP frames read ({wifi} Wi-Fi), {len(drop)} duplicate copies left out, "
      # ...and the message counts.
      f"{len(comments)} packets commented. Messages: {counts}")
# Say where the copy was saved.
print(f"Saved {dst}")
