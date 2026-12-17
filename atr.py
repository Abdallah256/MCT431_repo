"""
Byte formats shared by the gateway, the benchmark harness and the simulator (Milestone 2).

ATR = Application Test Record (project description, "Benchmarking"):
    test_id (2) | seq (4) | payload_len (2) | payload (payload_len) | crc16 (2)        all big-endian
    CRC-16/CCITT (polynomial 0x1021, start 0xFFFF) over header + payload.

Production messages (Milestone 1) use test_id 0 and a text payload, e.g. "PART 17".
Benchmark requests use test_id 1..65535 and the known payload  payload[i] = (seq + i) mod 256.
Benchmark responses are ATRs with the SAME test_id and seq and a 1-byte payload: the status flags
the receiver found (0 = everything correct), see STATUS_* below.

SLIP (only on the USB serial link): byte C0 marks the start and end of a frame; C0 inside the frame
is sent as DB DC, DB as DB DD.
"""
import struct

# ---------------------------------------------------------------- status flags in a benchmark response
STATUS_OK = 0
STATUS_CRC_BAD = 1          # the CRC did not match: the record was corrupted on the way
STATUS_LEN_BAD = 2          # payload_len not 16/64/128, or the frame size did not match it
STATUS_PAYLOAD_BAD = 4      # CRC fine but the payload is not (seq + i) mod 256
STATUS_DUPLICATE = 8        # this seq was already received in this run
STATUS_OUT_OF_ORDER = 16    # seq lower than one already received (and not a duplicate)
STATUS_GAP = 32             # seq higher than expected: at least one earlier record is missing
BENCH_SIZES = (16, 64, 128)


def crc16(data):
    """CRC-16/CCITT: polynomial 0x1021, start value 0xFFFF (check value of b'123456789' is 0x29B1)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def make_atr(test_id, seq, payload):
    """Build an ATR frame. payload is bytes (or str, which is encoded as ASCII)."""
    if isinstance(payload, str):
        payload = payload.encode()
    body = struct.pack(">HIH", test_id, seq, len(payload)) + payload
    return body + struct.pack(">H", crc16(body))


def parse_atr(frame):
    """Check an ATR frame and return (test_id, seq, payload bytes). Raises ValueError if it is damaged."""
    if len(frame) < 10:
        raise ValueError("too short")
    test_id, seq, length = struct.unpack(">HIH", frame[:8])
    if len(frame) != 10 + length:
        raise ValueError("wrong length")
    if crc16(frame[:-2]) != struct.unpack(">H", frame[-2:])[0]:
        raise ValueError("bad CRC")
    return test_id, seq, frame[8:-2]


def bench_payload(seq, size):
    """The known, reproducible benchmark payload: payload[i] = (seq + i) mod 256."""
    return bytes((seq + i) % 256 for i in range(size))


def make_bench_request(test_id, seq, size):
    return make_atr(test_id, seq, bench_payload(seq, size))


def corrupt_after_crc(frame):
    """Fault test: flip one payload byte AFTER the CRC was computed, so the receiver must detect it."""
    b = bytearray(frame)
    b[8] ^= 0xFF
    return bytes(b)


class BenchReceiver:
    """The receiver side of a benchmark (used by the simulator; the ESP32s do the same in C++).
    Checks one request and returns the response frame."""

    def __init__(self):
        self.test_id = None
        self.seen = set()
        self.expected = 0

    def check(self, frame):
        status = 0
        if len(frame) < 10:
            return None                                   # not even a header: nothing to answer to
        test_id, seq, length = struct.unpack(">HIH", frame[:8])
        if length not in BENCH_SIZES or len(frame) != 10 + length:
            status |= STATUS_LEN_BAD
        elif crc16(frame[:-2]) != struct.unpack(">H", frame[-2:])[0]:
            status |= STATUS_CRC_BAD
        elif frame[8:-2] != bench_payload(seq, length):
            status |= STATUS_PAYLOAD_BAD
        if status == 0:                                   # header is trustworthy: track the sequence
            if test_id != self.test_id:
                self.test_id, self.seen, self.expected = test_id, set(), 0
            if seq in self.seen:
                status |= STATUS_DUPLICATE
            else:
                if seq < self.expected:
                    status |= STATUS_OUT_OF_ORDER
                elif seq > self.expected:
                    status |= STATUS_GAP
                self.seen.add(seq)
                self.expected = max(self.expected, seq + 1)
        return make_atr(test_id, seq, bytes([status]))


# ---------------------------------------------------------------- SLIP (USB serial link)
END, ESC, ESC_END, ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD


def slip_encode(frame):
    """Put 0xC0 at both ends and escape any 0xC0/0xDB inside the frame."""
    out = bytearray([END])
    for b in frame:
        if b == END:
            out += bytes([ESC, ESC_END])
        elif b == ESC:
            out += bytes([ESC, ESC_ESC])
        else:
            out.append(b)
    out.append(END)
    return bytes(out)


class SlipDecoder:
    """Feed it the bytes as they arrive; it returns the complete frames found in them."""

    def __init__(self):
        self.buf = bytearray()
        self.escaped = False

    def feed(self, data):
        frames = []
        for b in data:
            if b == END:
                if self.buf:
                    frames.append(bytes(self.buf))
                self.buf.clear()
                self.escaped = False
            elif self.escaped:
                self.buf.append(END if b == ESC_END else ESC if b == ESC_ESC else b)
                self.escaped = False
            elif b == ESC:
                self.escaped = True
            elif len(self.buf) < 1000:
                self.buf.append(b)
        return frames
