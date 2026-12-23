"""
MCT431 Milestone 2 - BENCHMARK HARNESS (runs inside the gateway, in Benchmarking mode)

The gateway sends the same Application Test Record (ATR, see atr.py) to an ESP32 over one protocol,
the ESP32 checks it (CRC, length, known payload, duplicate, order) and answers with a 1-byte status,
and the harness measures the round trip and tallies the errors.

    protocol    device     how one request travels
    serial      ESP32 A    SLIP frame on the USB cable (115200 bit/s)
    tcp         ESP32 B    2-byte length + ATR on a TCP connection to B's port 6000
    udp         ESP32 B    one ATR per UDP datagram to B's port 6001
    mqtt0/1     ESP32 B    publish to mct431/bench/req with QoS 0/1; B publishes the answer to
                           mct431/bench/resp. The time is taken when B's ANSWER arrives, never at the
                           broker's PUBACK.
    modbus      ESP32 B    Write Multiple Registers (the ATR) to B's port 502, then Read Holding
                           Registers until the result block shows THIS test_id/seq with a new count
                           (a write success alone is not completion; an unchanged result is stale)

One run = N requests (500) of one payload size (16/64/128 bytes), sent on a fixed schedule at the
requested rate (10 or 50 per second). Times come from time.perf_counter(): one monotonic clock on one
device (the gateway). Results: one raw CSV per run in bench_results_v15/raw/ and one line per run in
bench_results_v15/summary.csv.

Controlled faults (run separately): omit (every 25th record is not sent), duplicate (every 25th is
sent twice), corrupt (every 25th has a payload byte flipped AFTER its CRC was computed), disconnect
(halfway, the link is interrupted for 3 s; the recovery time is measured).
"""
import asyncio
import csv
import math
import os
import socket
import statistics
import struct
import time

import modbus
from atr import (BENCH_SIZES, STATUS_CRC_BAD, STATUS_DUPLICATE, STATUS_GAP, STATUS_LEN_BAD, STATUS_OUT_OF_ORDER,
                 STATUS_PAYLOAD_BAD, corrupt_after_crc, make_atr, make_bench_request, parse_atr)

PROTOCOLS = ("serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus")
RATES = (10, 50)
FAULTS = ("none", "omit", "duplicate", "corrupt", "disconnect")
MESSAGES = 500
REPETITIONS = 3
DEADLINE = 1.0              # a response later than this (s) is LATE, not a success
INTERRUPT_S = 3.0           # length of the controlled interruption
FAULT_EVERY = 25            # omit / duplicate / corrupt every 25th record (20 per run of 500)
OUT_DIR = "bench_results_v15"
# messages_planned = the "Messages per run" asked for; completed = yes (ran to the end) / no (stopped by the
# operator halfway) / unknown (a row written by an older version). Only completed runs count as done.
SUMMARY_FIELDS = ["time", "test_id", "protocol", "payload_bytes", "rate_requested", "rate_achieved", "repetition",
                  "fault", "messages_planned", "completed", "sent", "valid_responses", "success_pct", "rtt_mean_ms", "rtt_median_ms", "rtt_p95_ms",
                  "rtt_std_ms", "jitter_ms", "goodput_Bps", "missing", "late", "corrupted", "duplicate",
                  "out_of_order", "gaps_detected", "omitted", "recovery_s", "deadline_ms"]


# ======================================================================================== transports
class Transport:
    """A way to carry ATRs to an ESP32 and back. The harness sets on_frame(frame, t_recv)."""
    pipelined = True        # False: one request at a time (the next waits for the previous answer)

    def __init__(self, ctx):
        self.ctx = ctx
        self.on_frame = lambda frame, t: None

    async def open(self):
        pass

    async def close(self):
        pass

    def send(self, frame):
        raise NotImplementedError

    async def interrupt(self, seconds):
        """Controlled disconnect for the Wi-Fi protocols: ESP32 B drops its Wi-Fi for `seconds`."""
        self.ctx.b_drop(int(seconds * 1000))


class SerialTransport(Transport):
    async def open(self):
        self.ctx.bench_serial_handler = lambda frame, t: self.on_frame(frame, t)

    async def close(self):
        self.ctx.bench_serial_handler = None

    def send(self, frame):
        return self.ctx.serial_send(frame)

    async def interrupt(self, seconds):
        await self.ctx.serial_pause(seconds)        # the gateway closes the COM port (like pulling the cable)


class TcpTransport(Transport):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.writer = None
        self.task = None

    async def open(self):
        self.task = asyncio.create_task(self._keep_connected())
        for _ in range(50):
            if self.writer:
                return
            await asyncio.sleep(0.1)
        raise ConnectionError(f"cannot connect to ESP32 B's TCP port at {self.ctx.b_addr('tcp')}")

    async def _keep_connected(self):
        while True:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(*self.ctx.b_addr("tcp")), 1.0)
                writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.writer = writer
                while True:
                    n = struct.unpack(">H", await reader.readexactly(2))[0]
                    frame = await reader.readexactly(n)
                    self.on_frame(frame, time.perf_counter())
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
                pass
            self.writer = None
            await asyncio.sleep(0.2)                # reconnect

    async def close(self):
        if self.task:
            self.task.cancel()
        if self.writer:
            self.writer.close()

    def send(self, frame):
        if not self.writer or self.writer.is_closing():
            return False
        self.writer.write(struct.pack(">H", len(frame)) + frame)
        return True


class UdpTransport(Transport):
    async def open(self):
        transport_self = self

        class Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                transport_self.on_frame(data, time.perf_counter())

            def error_received(self, exc):
                pass

        self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(Proto, remote_addr=self.ctx.b_addr("udp"))

    async def close(self):
        self.udp.close()

    def send(self, frame):
        try:
            self.udp.sendto(frame)
            return True
        except OSError:
            return False


class MqttTransport(Transport):
    def __init__(self, ctx, qos):
        super().__init__(ctx)
        self.qos = qos

    async def open(self):
        self.ctx.bench_mqtt_handler = lambda frame, t: self.on_frame(frame, t)

    async def close(self):
        self.ctx.bench_mqtt_handler = None

    def send(self, frame):
        return self.ctx.mqtt_publish("mct431/bench/req", frame, self.qos)


class ModbusTransport(Transport):
    pipelined = False

    def __init__(self, ctx):
        super().__init__(ctx)
        self.client = None
        self.last_count = None
        self.stale_reads = 0

    async def _ensure(self):
        if self.client is None:
            host, port = self.ctx.b_addr("modbus")
            self.client = modbus.ModbusClient(host, port, timeout=DEADLINE)
        if not self.client.connected:
            await self.client.connect()
            self.last_count = (await self.client.read_holding(modbus.RES_BASE + 4, 1))[0]

    async def open(self):
        await self._ensure()

    async def close(self):
        if self.client:
            self.client.close()

    async def exchange(self, frame):
        """Write the request, then read the result block until it shows THIS request (or the deadline)."""
        test_id, seq = struct.unpack(">HI", frame[:6])
        t_end = time.perf_counter() + DEADLINE
        try:
            await self._ensure()
            await self.client.write_many(modbus.REQ_LEN, [len(frame)] + modbus.bytes_to_regs(frame))   # DELIVERY
            while time.perf_counter() < t_end:
                tid, hi, lo, status, count = await self.client.read_holding(modbus.RES_BASE, modbus.RES_WORDS)
                if tid == test_id and (hi << 16 | lo) == seq and count != self.last_count:
                    self.last_count = count                                                       # COMPLETION
                    return make_atr(test_id, seq, bytes([status])), time.perf_counter()
                self.stale_reads += 1                    # STALE: an old result, never taken as this answer
        except (OSError, ConnectionError, asyncio.TimeoutError, modbus.ModbusError):
            if self.client:
                self.client.close()
        return None, time.perf_counter()


def make_transport(ctx, protocol):
    return {"serial": lambda: SerialTransport(ctx), "tcp": lambda: TcpTransport(ctx), "udp": lambda: UdpTransport(ctx),
            "mqtt0": lambda: MqttTransport(ctx, 0), "mqtt1": lambda: MqttTransport(ctx, 1),
            "modbus": lambda: ModbusTransport(ctx)}[protocol]()


# ======================================================================================== one run
def next_test_id(out_dir):
    path = os.path.join(out_dir, "next_test_id.txt")
    try:
        with open(path) as f:
            tid = int(f.read())
    except (OSError, ValueError):
        tid = 1
    with open(path, "w") as f:
        f.write(str(tid % 65535 + 1))
    return tid


class Run:
    def __init__(self, protocol, size, rate, rep, fault, messages):
        self.protocol, self.size, self.rate, self.rep, self.fault, self.messages = protocol, size, rate, rep, fault, messages
        self.sends = {}           # seq -> [send times]
        self.responses = {}       # seq -> [(t_recv, status)] in arrival order
        self.omitted = []
        self.unmatched = 0        # responses for another run / unknown seq (stale)
        self.bad_responses = 0    # responses that failed their own CRC check
        self.arrival_max = -1
        self.out_of_order = 0
        self.t_interrupt = None
        self.test_id = 0
        self.stopped = False      # True if the operator stopped this run before all its messages were sent

    def on_frame(self, frame, t):
        try:
            test_id, seq, payload = parse_atr(frame)
        except ValueError:
            self.bad_responses += 1
            return
        if test_id != self.test_id or seq not in self.sends or len(payload) != 1:
            self.unmatched += 1
            return
        if seq < self.arrival_max:
            self.out_of_order += 1
        self.arrival_max = max(self.arrival_max, seq)
        self.responses.setdefault(seq, []).append((t, payload[0]))

    def progress(self):
        return {"protocol": self.protocol, "payload": self.size, "rate": self.rate, "repetition": self.rep,
                "fault": self.fault, "sent": len(self.sends), "answered": len(self.responses), "of": self.messages}


async def run_one(ctx, protocol, size, rate, rep=1, fault="none", messages=MESSAGES, out_dir=OUT_DIR, stop=None,
                  on_progress=None):
    """Run one benchmark and return its summary (a dict, also appended to summary.csv)."""
    if protocol not in PROTOCOLS or size not in BENCH_SIZES or fault not in FAULTS or not 1 <= rate <= 200:
        raise ValueError(f"bad benchmark settings: {protocol} {size} {rate} {fault}")
    os.makedirs(os.path.join(out_dir, "raw"), exist_ok=True)
    run = Run(protocol, size, rate, rep, fault, messages)
    run.test_id = next_test_id(out_dir)
    transport = make_transport(ctx, protocol)
    transport.on_frame = run.on_frame
    await transport.open()
    await asyncio.sleep(0.3)                     # let a fresh connection settle
    interrupt_task = None
    t0 = time.perf_counter() + 0.1
    try:
        for seq in range(messages):
            if stop is not None and stop.is_set():
                run.stopped = True        # a partial run: saved, but marked so it is run again and not plotted
                break
            delay = t0 + seq / rate - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            special = seq % FAULT_EVERY == FAULT_EVERY // 2     # records 12, 37, 62, ... (never the last one)
            if fault == "omit" and special:
                run.omitted.append(seq)
                continue
            frame = make_bench_request(run.test_id, seq, size)
            if fault == "corrupt" and special:
                frame = corrupt_after_crc(frame)
            if fault == "disconnect" and seq == messages // 2:
                run.t_interrupt = time.perf_counter()
                interrupt_task = asyncio.create_task(transport.interrupt(INTERRUPT_S))
            copies = 2 if fault == "duplicate" and special else 1
            for _ in range(copies):
                run.sends.setdefault(seq, []).append(time.perf_counter())
                if transport.pipelined:
                    transport.send(frame)
                else:
                    resp, t = await transport.exchange(frame)
                    if resp is not None:
                        run.on_frame(resp, t)
            if on_progress and seq % 10 == 0:
                on_progress(run.progress())
        # wait for the last answers (and catch late ones)
        t_wait_end = time.perf_counter() + DEADLINE + 1.0
        while time.perf_counter() < t_wait_end and len(run.responses) < len(run.sends):
            await asyncio.sleep(0.05)
        if interrupt_task:
            await interrupt_task
    finally:
        await transport.close()
    summary = summarize(run, getattr(transport, "stale_reads", 0))
    write_results(run, summary, out_dir)
    if on_progress:
        on_progress(run.progress())
    return summary


def percentile(sorted_values, p):
    """Nearest-rank percentile: the smallest value with at least p % of the values at or below it."""
    if not sorted_values:
        return None
    k = max(0, min(len(sorted_values) - 1, math.ceil(p / 100 * len(sorted_values)) - 1))
    return sorted_values[k]


def summarize(run, stale_reads=0):
    rtts, missing, late, corrupted, duplicate, gaps = [], 0, 0, 0, 0, 0
    ok_times = []
    outcome = {}                                    # seq -> True (valid answer in time) / False
    for seq, sends in sorted(run.sends.items()):
        resps = run.responses.get(seq, [])
        for t, status in resps:
            if status & STATUS_DUPLICATE:
                duplicate += 1
            if status & STATUS_GAP:
                gaps += 1
        duplicate += max(0, len(resps) - len(sends))        # more answers than requests: network duplicates
        outcome[seq] = False
        if not resps:
            missing += 1
            continue
        t_resp, status = resps[0]
        rtt = t_resp - sends[0]
        if status & (STATUS_CRC_BAD | STATUS_LEN_BAD | STATUS_PAYLOAD_BAD):
            corrupted += 1
        elif rtt > DEADLINE:
            late += 1
        else:
            rtts.append(rtt * 1000)
            ok_times.append(t_resp)
            outcome[seq] = True
    corrupted += run.bad_responses
    # Recovery time: from the interruption to the first valid answer AFTER the outage. The outage is the
    # first stretch of failed requests sent after the interruption (a few may still succeed before the
    # link actually goes down); recovery ends at the first valid answer to a request sent after it.
    recovery = None
    if run.t_interrupt is not None:
        after = [seq for seq in sorted(outcome) if run.sends[seq][0] >= run.t_interrupt]
        failed = [seq for seq in after if not outcome[seq]]
        if not failed:
            recovery = 0.0
        else:
            ok_after = [seq for seq in after if seq > failed[0] and outcome[seq]]
            if ok_after:
                recovery = run.responses[ok_after[0]][0][0] - run.t_interrupt
    send_times = sorted(t for s in run.sends.values() for t in s[:1])
    duration = (max(ok_times) - send_times[0]) if ok_times and send_times else None
    s = sorted(rtts)
    jitter = statistics.mean(abs(a - b) for a, b in zip(rtts, rtts[1:])) if len(rtts) > 1 else None
    r = lambda v, d=2: None if v is None else round(v, d)
    return {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"), "test_id": run.test_id, "protocol": run.protocol,
        "payload_bytes": run.size, "rate_requested": run.rate,
        "rate_achieved": r((len(send_times) - 1) / (send_times[-1] - send_times[0])) if len(send_times) > 1 else None,
        "repetition": run.rep, "fault": run.fault, "messages_planned": run.messages,
        "completed": "no" if run.stopped else "yes", "sent": len(run.sends), "valid_responses": len(rtts),
        "success_pct": r(100 * len(rtts) / len(run.sends)) if run.sends else None,
        "rtt_mean_ms": r(statistics.mean(rtts)) if rtts else None, "rtt_median_ms": r(statistics.median(rtts)) if rtts else None,
        "rtt_p95_ms": r(percentile(s, 95)), "rtt_std_ms": r(statistics.pstdev(rtts)) if rtts else None,
        "jitter_ms": r(jitter), "goodput_Bps": r(run.size * len(rtts) / duration, 1) if duration else None,
        "missing": missing, "late": late, "corrupted": corrupted, "duplicate": duplicate,
        "out_of_order": run.out_of_order, "gaps_detected": gaps, "omitted": len(run.omitted),
        "recovery_s": r(recovery, 3),
        "deadline_ms": int(DEADLINE * 1000), "stale_reads": stale_reads, "unmatched": run.unmatched,
    }


def write_results(run, summary, out_dir):
    name = f"{summary['time'].replace(':', '').replace('-', '').replace(' ', '_')}_{run.protocol}_{run.size}B_{run.rate}ps_r{run.rep}_{run.fault}.csv"
    t0 = min((t for s in run.sends.values() for t in s), default=0)
    with open(os.path.join(out_dir, "raw", name), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["test_id", "protocol", "payload_bytes", "rate_requested", "fault", "seq", "copies_sent",
                    "t_send_ms", "t_response_ms", "rtt_ms", "status", "responses", "outcome"])
        for seq in range(run.messages):
            if seq in run.omitted:
                w.writerow([run.test_id, run.protocol, run.size, run.rate, run.fault, seq, 0, "", "", "", "", 0, "omitted"])
                continue
            sends = run.sends.get(seq)
            if not sends:
                continue
            resps = run.responses.get(seq, [])
            if resps:
                rtt = (resps[0][0] - sends[0]) * 1000
                st = resps[0][1]
                outcome = ("corrupted" if st & (STATUS_CRC_BAD | STATUS_LEN_BAD | STATUS_PAYLOAD_BAD)
                           else "late" if rtt > DEADLINE * 1000 else "ok")
                w.writerow([run.test_id, run.protocol, run.size, run.rate, run.fault, seq, len(sends),
                            f"{(sends[0] - t0) * 1000:.3f}", f"{(resps[0][0] - t0) * 1000:.3f}", f"{rtt:.3f}", st,
                            len(resps), outcome])
            else:
                w.writerow([run.test_id, run.protocol, run.size, run.rate, run.fault, seq, len(sends),
                            f"{(sends[0] - t0) * 1000:.3f}", "", "", "", 0, "missing"])
    path = os.path.join(out_dir, "summary.csv")
    fields = SUMMARY_FIELDS + ["stale_reads", "unmatched"]
    if os.path.exists(path):
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            old_fields, old_rows = reader.fieldnames, list(reader)
        if old_fields != fields:       # written by an older version: rewrite it with today's columns, keeping every row
            with open(path, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                for r in old_rows:
                    w.writerow({k: r.get(k, "") for k in fields} | {"completed": r.get("completed") or "unknown"})
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow(summary)


# ======================================================================================== the matrix
def matrix(protocols=PROTOCOLS, sizes=BENCH_SIZES, rates=RATES, reps=REPETITIONS, faults=FAULTS):
    """Every run of the test matrix: each test type (normal, and each controlled fault, run separately) over every
    payload size, rate and repetition, as the project's test matrix lists them.
    The protocol changes fastest: the protocols are measured back to back, so a busy minute on the shared Wi-Fi
    channel hits all of them and not only one."""
    runs = []
    for fault in faults:
        for rep in range(1, reps + 1):
            for size in sizes:
                for rate in rates:
                    for protocol in protocols:
                        runs.append((protocol, size, rate, rep, fault))
    return runs


def done_runs(out_dir=OUT_DIR, messages=MESSAGES):
    """Runs already in summary.csv, so an interrupted matrix can be resumed without repeating them. A run only
    counts as done if it FINISHED with the SAME number of messages: a run stopped halfway, a quick try with
    fewer messages, or a row from an older version (count unknown) is run again."""
    path = os.path.join(out_dir, "summary.csv")
    if not os.path.exists(path):
        return set()
    with open(path, newline="") as f:
        return {(r["protocol"], int(r["payload_bytes"]), int(r["rate_requested"]), int(r["repetition"]), r["fault"])
                for r in csv.DictReader(f)
                if r.get("completed") == "yes" and r.get("messages_planned") == str(messages)}
