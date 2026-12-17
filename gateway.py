"""
MCT431 Milestone 1 - GATEWAY (runs on the gateway PC or a Raspberry Pi)

  ESP32 A (production) --USB serial: SLIP + ATR frames--> GATEWAY <--TCP port 5000-- ESP32 B (inspection)
                                                             ^
                                        operator browser: HTTP commands + WebSocket status, port 8080

Usage:  python gateway.py COM11                      (ESP32 A is plugged into COM11)
        python gateway.py socket://localhost:7000    (use simulator.py instead of the boards)
Then open http://localhost:8080  (or http://<gateway-ip>:8080 from the operator PC).
"""
import asyncio
import json
import os
import socket
import struct
import sys
import time
from collections import deque

import serial                    # pyserial: the USB serial port to ESP32 A
import serial.tools.list_ports
from aiohttp import web          # web server: operator page, HTTP commands, WebSocket

TCP_PORT = 5000       # ESP32 B connects here
HTTP_PORT = 8080      # the operator's browser connects here
HOTSPOT_IP = "192.168.137.1"  # the laptop's own address while its Windows Mobile hotspot is on
REPLY_TIMEOUT = 1.0   # seconds to wait for OK/BAD before sending again
MAX_TRIES = 3         # bounded retries: give up after 3 sends
OFFLINE_AFTER = 3.0   # a station that sent nothing (not even a heartbeat) for 3 s is offline

# ---------------------------------------------------------------- state of the line
state = "Idle"        # Idle / Running / Paused / Fault
fault_reason = ""
batch = None          # settings and counters of the current batch (a dict), None when Idle
batch_count = 0
queue = deque()       # part ids waiting for inspection
inspecting = None     # part id ESP32 B is inspecting now
last_report = None    # report of the last finished batch
pending = {}          # id -> Pending: our commands/jobs that still wait for replies
operator_answers = {} # operator cmd_id -> answer, so a repeated command runs only once
last_seen = {"A": 0.0, "B": 0.0}  # time of the last message from each station
ser = None            # serial port to ESP32 A (None = not open)
b_writer = None       # TCP connection to ESP32 B (None = not connected)
tx_seq = 0            # sequence number of the next serial frame we send
rx_seq = None         # sequence number we expect next from ESP32 A
clients = set()       # open WebSocket connections (operator browsers)
hotspot = None        # is the laptop's mobile hotspot on? (checked twice a second)
recent = deque(maxlen=20)  # last events, shown on the operator page
log_file = csv_file = None


def log(text, show=True):
    """Print an event with a timestamp, save it in the log file and (if show) on the operator page."""
    now = time.time()
    line = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now * 1000) % 1000:03d}  {text}"
    print(line)
    if log_file:
        log_file.write(line + "\n")
        log_file.flush()
    if show:
        recent.append(line)


def new_ids(count=1):
    """Reserve `count` new ids. The counter is kept in next_id.txt, so ids never repeat, even after a restart."""
    try:
        with open("next_id.txt") as f:
            first = int(f.read())
    except (OSError, ValueError):
        first = 1
    with open("next_id.txt", "w") as f:
        f.write(str(first + count))
    return first


# ---------------------------------------------------------------- framing (same as the firmware)
END, ESC, ESC_END, ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD   # SLIP special bytes


def crc16(data):
    """CRC-16/CCITT: polynomial 0x1021, start value 0xFFFF. Same as crc16() in station_a.ino."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def make_atr(seq, text):
    """ATR frame: test_id(2) seq(4) payload_len(2) payload crc16(2), big-endian. test_id 0 = production message."""
    payload = text.encode()
    body = struct.pack(">HIH", 0, seq, len(payload)) + payload
    return body + struct.pack(">H", crc16(body))


def parse_atr(frame):
    """Check an ATR frame and return (seq, text). Raises ValueError if it is damaged."""
    if len(frame) < 10:
        raise ValueError("too short")
    test_id, seq, length = struct.unpack(">HIH", frame[:8])
    if len(frame) != 10 + length:
        raise ValueError("wrong length")
    if crc16(frame[:-2]) != struct.unpack(">H", frame[-2:])[0]:
        raise ValueError("bad CRC")
    return seq, frame[8:-2].decode("ascii", "backslashreplace")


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
            if b == END:                    # end of a frame
                if self.buf:
                    frames.append(bytes(self.buf))
                self.buf.clear()
                self.escaped = False
            elif self.escaped:              # the byte after ESC
                self.buf.append(END if b == ESC_END else ESC if b == ESC_ESC else b)
                self.escaped = False
            elif b == ESC:
                self.escaped = True
            elif len(self.buf) < 1000:      # ignore endless garbage
                self.buf.append(b)
        return frames


# ---------------------------------------------------------------- link to ESP32 A (USB serial)
def open_serial(port):
    s = serial.serial_for_url(port, baudrate=115200, timeout=0, do_not_open=True)
    s.dtr = False   # on ESP32 boards DTR/RTS are wired to reset/boot: keep them released
    s.rts = False
    s.open()
    return s


async def serial_task(port):
    """Read ESP32 A's frames from the serial port; reopen the port if the cable is pulled."""
    global ser
    decoder = SlipDecoder()
    while True:
        if ser is None:
            try:
                ser = open_serial(port)
                log(f"serial port {port} open")
            except serial.SerialException as e:
                ports = ", ".join(p.device for p in serial.tools.list_ports.comports()) or "none"
                log(f"cannot open {port} ({e}). Serial ports on this PC: {ports}. Retrying in 3 s")
                await asyncio.sleep(3)
                continue
        try:
            data = ser.read(4096)          # whatever has arrived (timeout=0: never waits)
        except serial.SerialException:
            log("serial port lost (cable unplugged?)")
            ser.close()
            ser = None
            continue
        for frame in decoder.feed(data):
            handle_serial_frame(frame)
        await asyncio.sleep(0.005)


def handle_serial_frame(frame):
    global rx_seq
    try:
        seq, text = parse_atr(frame)
    except ValueError as e:
        log(f"SERIAL RX frame dropped ({e}): {frame.hex(' ')}", show=False)
        return
    if rx_seq is not None and seq != rx_seq:
        log(f"SERIAL sequence jump: expected {rx_seq}, got {seq} (frames lost or ESP32 A restarted)")
    rx_seq = seq + 1
    log(f"SERIAL RX seq={seq} {text!r}  [{frame.hex(' ')}]", show=False)
    on_message("A", text)


def send_serial(text):
    global tx_seq
    if ser is None:
        log(f"cannot send {text!r}: serial port to ESP32 A is not open")
        return
    frame = make_atr(tx_seq, text)
    try:
        ser.write(slip_encode(frame))
    except serial.SerialException as e:
        log(f"serial write failed: {e}")
        return
    log(f"SERIAL TX seq={tx_seq} {text!r}  [{frame.hex(' ')}]", show=False)
    tx_seq += 1


# ---------------------------------------------------------------- link to ESP32 B (TCP)
async def handle_b(reader, writer):
    """ESP32 B connected to our TCP server. Read its length-prefixed messages until it disconnects."""
    global b_writer
    if b_writer is not None:
        b_writer.close()             # a new connection replaces an old, dead one
    b_writer = writer
    log(f"ESP32 B connected from {writer.get_extra_info('peername')}")
    try:
        while True:
            length = int.from_bytes(await reader.readexactly(2), "big")
            text = (await reader.readexactly(length)).decode("ascii", "backslashreplace")
            log(f"TCP RX {text!r}", show=False)
            on_message("B", text)
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    if b_writer is writer:
        b_writer = None
        log("ESP32 B disconnected")


def send_tcp(text):
    if b_writer is None:
        log(f"cannot send {text!r}: ESP32 B is not connected")
        return
    data = text.encode()
    b_writer.write(len(data).to_bytes(2, "big") + data)
    log(f"TCP TX {text!r}", show=False)


def online(device):
    connected = ser is not None if device == "A" else b_writer is not None
    return connected and time.monotonic() - last_seen[device] < OFFLINE_AFTER


def offline_reason(device):
    if device == "A" and ser is None:
        return "ESP32 A is offline: its serial port is gone (USB cable unplugged?)"
    if device == "B" and b_writer is None:
        return "ESP32 B is offline: its TCP connection closed"
    return f"ESP32 {device} is offline: nothing received for {OFFLINE_AFTER:.0f} s"


def hotspot_on():
    """True if this PC owns 192.168.137.1, the address Windows gives itself while the mobile hotspot is on.
    (Binding a socket to an address only works when the address belongs to this PC.)"""
    try:
        with socket.socket() as s:
            s.bind((HOTSPOT_IP, 0))
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- ids, acknowledgements, retries
class Pending:
    """A command or job we sent and whose replies we are waiting for."""

    def __init__(self, device, text):
        self.device, self.text = device, text
        self.accepted = asyncio.Event()  # set when OK or BAD arrives
        self.done = asyncio.Event()      # set when DONE arrives
        self.rejected = ""               # the reason, if the station answered BAD
        self.result = ""                 # what came after "DONE <id>", e.g. PASS


async def request(device, text, msg_id, done_timeout):
    """Send a command/job and wait for ACCEPTANCE and COMPLETION; send it again on timeout (bounded).
    Returns the completion result (e.g. "PASS"). Raises RuntimeError if it fails."""
    p = pending[msg_id] = Pending(device, text)
    try:
        for attempt in range(1, MAX_TRIES + 1):
            if attempt > 1:
                log(f"[{text}] retry {attempt}/{MAX_TRIES}")
            send_serial(text) if device == "A" else send_tcp(text)
            try:
                await asyncio.wait_for(p.accepted.wait(), REPLY_TIMEOUT)
                if p.rejected:
                    raise RuntimeError(f"ESP32 {device} rejected '{text}': {p.rejected}")
                await asyncio.wait_for(p.done.wait(), done_timeout)
                return p.result
            except asyncio.TimeoutError:
                log(f"[{text}] timeout: no answer from ESP32 {device}")
        raise RuntimeError(f"ESP32 {device} did not answer '{text}' after {MAX_TRIES} tries")
    finally:
        del pending[msg_id]   # from now on, a late reply for this id is stale and ignored


def on_message(device, text):
    """Every message from a station passes through here."""
    last_seen[device] = time.monotonic()
    words = text.split()
    try:
        if words[0] == "HB":
            return                      # heartbeat: only says "I am alive"
        msg_id = int(words[1])
        if words[0] == "PART" and device == "A":
            on_part(msg_id)
        elif words[0] in ("RCVD", "OK", "BAD", "DONE"):
            on_reply(words[0], msg_id, " ".join(words[2:]))
        else:
            log(f"unknown message from ESP32 {device} ignored: {text!r}")
    except (IndexError, ValueError):
        log(f"malformed message from ESP32 {device} ignored: {text!r}")


def on_reply(kind, msg_id, extra):
    p = pending.get(msg_id)
    if p is None:
        log(f"[{kind} {msg_id}] late reply for a finished/unknown id: ignored as stale")
    elif kind == "RCVD":
        log(f"[{p.text}] 1-DELIVERY: arrived at ESP32 {p.device}")
    elif kind == "OK":
        log(f"[{p.text}] 2-ACCEPTANCE: ESP32 {p.device} accepted it")
        p.accepted.set()
    elif kind == "BAD":
        p.rejected = extra or "invalid"
        log(f"[{p.text}] 2-REJECTED by ESP32 {p.device}: {p.rejected}")
        p.accepted.set()
    else:  # DONE
        p.result = extra
        log(f"[{p.text}] 3-COMPLETION: finished" + (f" -> {extra}" if extra else ""))
        p.done.set()


# ---------------------------------------------------------------- production mode
def on_part(part_id):
    """ESP32 A hands over a finished part."""
    b = batch
    if b is None or state not in ("Running", "Paused") or not b["first"] <= part_id <= b["last"]:
        send_serial(f"BAD {part_id}")
        log(f"[PART {part_id}] refused: no running batch expects it")
        return
    first_time = part_id not in b["delivered"]
    b["delivered"].add(part_id)
    if first_time:
        log(f"[PART {part_id}] 1-DELIVERY: frame from ESP32 A arrived with a good CRC")
    if part_id in b["queued_at"]:              # A sent it again because our OK got lost
        log(f"[PART {part_id}] duplicate: already queued, not queued twice")
        send_serial(f"OK {part_id}")
        return
    if len(queue) >= b["capacity"]:            # FULL-QUEUE POLICY: block production
        if first_time:
            log(f"[PART {part_id}] queue FULL ({len(queue)}/{b['capacity']}): production blocked, A holds the part")
        send_serial(f"FULL {part_id}")
        return
    queue.append(part_id)
    b["queued_at"][part_id] = time.monotonic()
    log(f"[PART {part_id}] 2-ACCEPTANCE: queued ({len(queue)}/{b['capacity']})")
    send_serial(f"OK {part_id}")


async def inspection_task():
    """While Running, send the queued parts to ESP32 B one at a time."""
    global inspecting
    while True:
        await asyncio.sleep(0.02)
        if state != "Running" or not queue:
            continue
        b = batch
        part_id = queue.popleft()
        inspecting = part_id
        try:
            verdict = await request("B", f"JOB {part_id}", part_id, b["inspect_ms"] / 1000 + 2)
        except RuntimeError as e:
            go_fault(str(e))
            continue
        finally:
            inspecting = None
        if batch is not b or state not in ("Running", "Paused"):
            log(f"[JOB {part_id}] result {verdict} ignored: the batch was stopped")
            continue
        if verdict not in ("PASS", "FAIL"):
            go_fault(f"ESP32 B sent an invalid verdict {verdict!r} for part {part_id}")
            continue
        b["accepted" if verdict == "PASS" else "rejected"] += 1
        time_ms = (time.monotonic() - b["queued_at"][part_id]) * 1000
        csv_file.write(f"{b['no']},{part_id},{verdict},{time_ms:.0f}\n")
        csv_file.flush()
        if b["accepted"] + b["rejected"] == b["target"]:
            finish_batch("complete")


def go_fault(reason):
    """Safe state: stop sending jobs and refuse new parts (which makes ESP32 A stop)."""
    global state, fault_reason
    if state not in ("Running", "Paused"):
        return
    state, fault_reason = "Fault", reason
    log(f"FAULT: {reason}. Production halted - press Stop to end the batch.")


def finish_batch(how):
    global state, batch, fault_reason, last_report
    b = batch
    if b:
        last_report = {"batch": b["no"], "result": how, "target": b["target"], "produced": len(b["queued_at"]),
                       "inspected": b["accepted"] + b["rejected"], "accepted": b["accepted"], "rejected": b["rejected"]}
        log(f"BATCH {b['no']} REPORT: " + ", ".join(f"{k}={v}" for k, v in last_report.items()))
    state, batch, fault_reason = "Idle", None, ""
    queue.clear()


# ---------------------------------------------------------------- operator commands
def op_accepted(p):
    log(f"[operator {p['action']} {p['cmd_id']}] 2-ACCEPTANCE: valid, executing")


async def op_start(p):
    global state, batch, batch_count
    if state != "Idle":
        raise ValueError(f"cannot start while {state}: press Stop first")
    target, capacity, cycle_ms = int(p["target"]), int(p["capacity"]), int(p["cycle_ms"])
    n, k, inspect_ms = int(p["N"]), int(p["K"]), int(p["inspect_ms"])
    if not (1 <= target <= 1000 and 1 <= capacity <= 100 and 50 <= cycle_ms <= 60000):
        raise ValueError("need target 1-1000, capacity 1-100, cycle time 50-60000 ms")
    for device in "AB":
        if not online(device):
            raise ValueError(f"ESP32 {device} is offline")
    op_accepted(p)
    # 1) give ESP32 B the examiner's rule; B itself checks that the values are valid
    cmd_id = new_ids()
    await request("B", f"CONFIG {cmd_id} {n} {k} {inspect_ms}", cmd_id, REPLY_TIMEOUT)
    # 2) reserve one id per part, then start ESP32 A
    first = new_ids(target)
    batch_count += 1
    batch = {"no": batch_count, "target": target, "capacity": capacity, "cycle_ms": cycle_ms,
             "inspect_ms": inspect_ms, "N": n, "K": k, "first": first, "last": first + target - 1,
             "delivered": set(), "queued_at": {}, "accepted": 0, "rejected": 0}
    queue.clear()
    state = "Running"
    cmd_id = new_ids()
    try:
        await request("A", f"START {cmd_id} {first} {target} {cycle_ms}", cmd_id, REPLY_TIMEOUT)
    except RuntimeError:
        state, batch = "Idle", None
        raise
    log(f"BATCH {batch_count} running: parts {first}..{first + target - 1}")
    return f"batch {batch_count} started"


async def op_pause(p):
    global state
    if state != "Running":
        raise ValueError(f"cannot pause while {state}")
    op_accepted(p)
    cmd_id = new_ids()
    try:
        await request("A", f"PAUSE {cmd_id}", cmd_id, REPLY_TIMEOUT)
    except RuntimeError as e:
        go_fault(str(e))
        raise
    state = "Paused"
    return "paused"


async def op_resume(p):
    global state
    if state != "Paused":
        raise ValueError(f"cannot resume while {state}")
    op_accepted(p)
    cmd_id = new_ids()
    try:
        await request("A", f"RESUME {cmd_id}", cmd_id, REPLY_TIMEOUT)
    except RuntimeError as e:
        go_fault(str(e))
        raise
    state = "Running"
    return "running again"


async def op_stop(p):
    if state == "Idle":
        raise ValueError("already Idle")
    op_accepted(p)
    cmd_id = new_ids()
    try:
        await request("A", f"STOP {cmd_id}", cmd_id, REPLY_TIMEOUT)
    except RuntimeError as e:
        log(f"ESP32 A did not confirm STOP ({e}); stopping the batch anyway")
    finish_batch("stopped by operator")
    return "stopped"


# ---------------------------------------------------------------- web server (HTTP + WebSocket)
async def page(request):
    return web.FileResponse("operator.html", headers={"Cache-Control": "no-cache"})


async def command(request):
    """POST /api/start|pause|resume|stop with JSON {"cmd_id": ..., ...}."""
    action = request.match_info["action"]
    handler = {"start": op_start, "pause": op_pause, "resume": op_resume, "stop": op_stop}.get(action)
    if handler is None:
        raise web.HTTPNotFound()
    try:
        params = await request.json()
    except ValueError:
        params = {}
    cmd_id = str(params.get("cmd_id", ""))
    if not cmd_id:
        return web.json_response({"ok": False, "message": "cmd_id missing"}, status=400)
    if cmd_id in operator_answers:             # same command received twice: do it only once
        log(f"[operator {action} {cmd_id}] duplicate: not executed again")
        return web.json_response(operator_answers[cmd_id])
    operator_answers[cmd_id] = {"ok": False, "message": "still being executed"}
    log(f"[operator {action} {cmd_id}] 1-DELIVERY: request arrived")
    params["action"], params["cmd_id"] = action, cmd_id
    try:
        answer = {"ok": True, "message": await handler(params)}
    except (ValueError, KeyError, RuntimeError) as e:
        answer = {"ok": False, "message": str(e)}
    log(f"[operator {action} {cmd_id}] " + (f"3-COMPLETION: {answer['message']}" if answer["ok"] else f"REFUSED: {answer['message']}"))
    operator_answers[cmd_id] = answer
    return web.json_response(answer)


async def websocket(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    clients.add(ws)
    async for _ in ws:    # we only send; just wait here until the browser closes
        pass
    clients.discard(ws)
    return ws


def make_status():
    b = batch
    info = None
    if b:
        info = {k: b[k] for k in ("no", "target", "capacity", "cycle_ms", "inspect_ms", "N", "K",
                                  "first", "last", "accepted", "rejected")}
        info["produced"] = len(b["queued_at"])
    return {"state": state, "fault": fault_reason, "A": online("A"), "B": online("B"), "hotspot": hotspot, "batch": info,
            "queue": list(queue), "inspecting": inspecting, "report": last_report, "log": list(recent)}


async def monitor_task():
    """Twice a second: check the hotspot and that both stations are alive, then push the status to every browser."""
    global hotspot
    while True:
        await asyncio.sleep(0.5)
        now_on = hotspot_on()
        if now_on != hotspot:
            hotspot = now_on
            if hotspot:
                log(f"laptop mobile hotspot is ON: ESP32 B and the operator PC reach this laptop at {HOTSPOT_IP} "
                    f"(operator page http://{HOTSPOT_IP}:{HTTP_PORT})")
            else:
                log(f"laptop mobile hotspot is OFF (no address {HOTSPOT_IP}): ESP32 B cannot connect. "
                    "Turn it on in Settings > Network & internet > Mobile hotspot")
        for device in "AB":
            if not online(device):
                go_fault(offline_reason(device))
        status = json.dumps(make_status())
        for ws in list(clients):
            try:
                await ws.send_str(status)
            except Exception:
                clients.discard(ws)


async def main():
    global log_file, csv_file
    if len(sys.argv) < 2:
        print(__doc__)
        print("Serial ports on this PC:", ", ".join(p.device for p in serial.tools.list_ports.comports()) or "none")
        return
    port = sys.argv[1]
    sys.stdout.reconfigure(errors="replace")
    os.chdir(os.path.dirname(os.path.abspath(__file__)))   # logs/ and next_id.txt live next to this file
    os.makedirs("logs", exist_ok=True)
    session = time.strftime("%Y%m%d_%H%M%S")
    log_file = open(f"logs/gateway_{session}.log", "w", encoding="utf-8")
    csv_file = open(f"logs/parts_{session}.csv", "w", encoding="utf-8")
    csv_file.write("batch,part_id,verdict,time_in_system_ms\n")

    app = web.Application()
    app.router.add_get("/", page)
    app.router.add_get("/ws", websocket)
    app.router.add_post("/api/{action}", command)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", HTTP_PORT).start()
    await asyncio.start_server(handle_b, "0.0.0.0", TCP_PORT)
    log(f"gateway ready. Operator page: http://localhost:{HTTP_PORT}  ESP32 B: TCP port {TCP_PORT}  ESP32 A: {port}")
    await asyncio.gather(serial_task(port), inspection_task(), monitor_task())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("gateway stopped")
