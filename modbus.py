"""
Minimal Modbus TCP, written by the team (no library), plus our register map (Milestone 2).

A Modbus TCP message = MBAP header (7 bytes) + PDU:
    transaction id (2) | protocol id (2, always 0) | length (2, = bytes after this field) | unit id (1)
    PDU = function code (1) + data
Functions used:  03 Read Holding Registers, 06 Write Single Register, 16 Write Multiple Registers.
A reply with function code + 0x80 is an exception; its one data byte is the exception code
(01 illegal function, 02 illegal data address, 03 illegal data value).
Every register is 16 bits, big-endian.

REGISTER MAP of ESP32 B (holding registers, unit id 1):
    0   HEARTBEAT      seconds since start (read-only)
    1   FW_VERSION     0x0200 = Milestone 2 firmware (read-only)
    2   RULE_N         3 RULE_K   4 INSPECT_MS       (mirror of the last CONFIG, read-only)
    5   JOBS_DONE      inspections finished, mod 65536 (read-only)
    6-7 LAST_JOB       id of the last finished job, high word first (read-only)
    8   LAST_VERDICT   0 none, 1 PASS, 2 FAIL (read-only)
    9   BENCH_COUNT    benchmark requests processed, mod 65536 (read-only)
    100 REQ_LEN        number of ATR bytes that follow (26, 74 or 138). Writing it in a Write Multiple
                       that starts at 100 triggers the check of the request.
    101-169 REQ_DATA   the benchmark ATR, 2 bytes per register, high byte first
    200 RES_TEST_ID    201-202 RES_SEQ (high word first)   203 RES_STATUS (benchmark status flags)
    204 RES_COUNT      +1 for every processed request: a read whose RES_SEQ/RES_COUNT did not change is a
                       STALE result and is never taken as the answer to a new request.
A successful write only proves DELIVERY. The request counts as COMPLETED only when a later read shows
RES_TEST_ID, RES_SEQ matching the request and RES_COUNT advanced.
"""
import asyncio
import struct

HEARTBEAT, FW_VERSION, RULE_N, RULE_K, INSPECT_MS, JOBS_DONE = 0, 1, 2, 3, 4, 5
LAST_JOB, LAST_VERDICT, BENCH_COUNT = 6, 8, 9
REQ_LEN = 100
REQ_DATA = 101
RES_BASE = 200          # RES_TEST_ID, RES_SEQ_HI, RES_SEQ_LO, RES_STATUS, RES_COUNT
RES_WORDS = 5
FC_READ, FC_WRITE_ONE, FC_WRITE_MANY = 3, 6, 16


class ModbusError(Exception):
    pass


def bytes_to_regs(data):
    if len(data) % 2:
        data += b"\0"
    return list(struct.unpack(f">{len(data) // 2}H", data))


def regs_to_bytes(regs):
    return struct.pack(f">{len(regs)}H", *regs)


class ModbusClient:
    """One TCP connection to a Modbus TCP server; one transaction at a time."""

    def __init__(self, host, port=502, unit=1, timeout=1.0):
        self.host, self.port, self.unit, self.timeout = host, port, unit, timeout
        self.reader = self.writer = None
        self.tid = 0
        self.lock = asyncio.Lock()

    @property
    def connected(self):
        return self.writer is not None and not self.writer.is_closing()

    async def connect(self):
        self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
        sock = self.writer.get_extra_info("socket")
        if sock is not None:
            import socket
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def close(self):
        if self.writer:
            self.writer.close()
        self.reader = self.writer = None

    async def _transact(self, pdu):
        async with self.lock:
            if not self.connected:
                raise ConnectionError("not connected")
            self.tid = (self.tid + 1) & 0xFFFF
            self.writer.write(struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, self.unit) + pdu)
            try:
                while True:
                    head = await asyncio.wait_for(self.reader.readexactly(7), self.timeout)
                    tid, proto, length, unit = struct.unpack(">HHHB", head)
                    body = await asyncio.wait_for(self.reader.readexactly(length - 1), self.timeout)
                    if tid == self.tid:                   # an older, late reply has another tid: skip it
                        break
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                self.close()
                raise ConnectionError("no reply")
            if body[0] & 0x80:
                raise ModbusError(f"exception {body[1]} for function {body[0] & 0x7F}")
            return body

    async def read_holding(self, address, count):
        body = await self._transact(struct.pack(">BHH", FC_READ, address, count))
        n = body[1]
        return list(struct.unpack(f">{n // 2}H", body[2:2 + n]))

    async def write_many(self, address, values):
        pdu = struct.pack(">BHHB", FC_WRITE_MANY, address, len(values), 2 * len(values)) + struct.pack(f">{len(values)}H", *values)
        await self._transact(pdu)

    async def write_one(self, address, value):
        await self._transact(struct.pack(">BHH", FC_WRITE_ONE, address, value))


class RegisterServer:
    """The server side (used by the simulator; ESP32 B does the same in C++). handle(request) -> reply."""

    def __init__(self, on_request):
        self.regs = [0] * 256
        self.regs[FW_VERSION] = 0x0200
        self.on_request = on_request          # called with the ATR bytes; returns (test_id, seq, status)

    def handle_pdu(self, pdu):
        fc = pdu[0]
        try:
            if fc == FC_READ:
                addr, count = struct.unpack(">HH", pdu[1:5])
                if count < 1 or count > 125 or addr + count > len(self.regs):
                    return bytes([fc | 0x80, 2])
                return bytes([fc, 2 * count]) + struct.pack(f">{count}H", *self.regs[addr:addr + count])
            if fc == FC_WRITE_MANY:
                addr, count, nbytes = struct.unpack(">HHB", pdu[1:6])
                values = list(struct.unpack(f">{count}H", pdu[6:6 + nbytes]))
                if addr != REQ_LEN or count < 1 or count > 70:
                    return bytes([fc | 0x80, 2])
                if values[0] > 2 * (count - 1):
                    return bytes([fc | 0x80, 3])
                self.regs[addr:addr + count] = values
                frame = regs_to_bytes(values[1:])[:values[0]]
                test_id, seq, status = self.on_request(frame)
                self.regs[RES_BASE:RES_BASE + 4] = [test_id, seq >> 16, seq & 0xFFFF, status]
                self.regs[RES_BASE + 4] = (self.regs[RES_BASE + 4] + 1) & 0xFFFF
                self.regs[BENCH_COUNT] = (self.regs[BENCH_COUNT] + 1) & 0xFFFF
                return struct.pack(">BHH", fc, addr, count)
            if fc == FC_WRITE_ONE:
                return bytes([fc | 0x80, 2])          # no single register is writable on its own
            return bytes([fc | 0x80, 1])
        except struct.error:
            return bytes([fc | 0x80, 3])
