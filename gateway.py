"""
MCT431 Milestone 2 - GATEWAY (runs on the gateway PC)

  ESP32 A (production) --USB serial: SLIP + ATR frames--> GATEWAY <--MQTT QoS 1 (broker.py)--> ESP32 B (inspection)
                                                             ^
                          operator: HTTP commands + WebSocket status (port 8080), and MQTT commands + status

Usage:  python broker.py                             (first, in its own window)
        python gateway.py COM11                      (ESP32 A is plugged into COM11)
        python gateway.py socket://localhost:7000    (use simulator.py instead of the boards)
Then open http://localhost:8080  (or http://<gateway-ip>:8080 from the operator PC).

Two modes, chosen on the operator page (or by an MQTT command) while the line is Idle:
  * Production mode   batches of parts: A makes them, the gateway queues them, B inspects them.
  * Benchmarking mode the harness in bench.py sends test records over one protocol and measures them.
"""
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sys
import time
from collections import deque

import paho.mqtt.client as mqtt  # MQTT client (production link to ESP32 B, operator commands, benchmark)
import serial                    # pyserial: the USB serial port to ESP32 A
import serial.tools.list_ports
from aiohttp import web          # web server: operator page, HTTP commands, WebSocket

import bench
from atr import SlipDecoder, make_atr, parse_atr, slip_encode

HTTP_PORT = 8080      # the operator's browser connects here
HOTSPOT_IP = "192.168.137.1"  # the laptop's own address while its Windows Mobile hotspot is on
MQTT_HOST = os.environ.get("MCT431_MQTT_HOST", "127.0.0.1")   # the broker runs on this laptop
MQTT_PORT = 1883
MQTT_USER = os.environ.get("MCT431_MQTT_USER", "gateway")
MQTT_PASS = os.environ.get("MCT431_MQTT_PASS", "gateway-pass")
T_B_CMD, T_B_EVT, T_B_HB, T_B_STATE = "mct431/b/cmd", "mct431/b/evt", "mct431/b/hb", "mct431/b/state"
T_BENCH_REQ, T_BENCH_RESP = "mct431/bench/req", "mct431/bench/resp"
T_OP_CMD, T_OP_REPLY, T_STATUS = "mct431/operator/cmd", "mct431/operator/reply", "mct431/status"
REPLY_TIMEOUT = 1.0   # seconds to wait for OK/BAD before sending again
MAX_TRIES = 3         # bounded retries: give up after 3 sends
OFFLINE_AFTER = 3.0   # a station that sent nothing (not even a heartbeat) for 3 s is offline
SILENT_RESET = 5.0    # A silent for 5 s although its port is open: reopen the port and reset the board
RECOVERY_SETTLE = 1.0 # after a Fault, both stations must answer for 1 s before the batch continues
RECOVERY_RETRY = 3.0  # a recovery attempt that failed is tried again after 3 s
COMMAND_MAX_AGE = 60  # an MQTT operator command older than this (s) is refused as stale/replayed
OPERATOR_ID_MIN = 1_000_000_000  # an operator's cmd_id is a whole number 1e9 .. 2^32-1: it goes to ESP32 A and B
OPERATOR_ID_MAX = 2**32 - 1      # unchanged (they store ids in 32 bits); the gateway's own ids stay below 1e9
KEYS_FILE = "operator_keys.json"
BATCH_FILE = "batch_state.json"   # the running batch, so it also continues after the gateway itself is restarted

# ---------------------------------------------------------------- state of the line
mode = "production"   # production / benchmark (chosen by the operator while Idle)
state = "Idle"        # Idle / Running / Paused / Fault
fault_reason = ""
fault_history = deque(maxlen=20)  # the operator page's fault list, newest first: what, when, how long, how it ended
batch = None          # settings and counters of the current batch (a dict), None when Idle
batch_count = 0
queue = deque()       # part ids waiting for inspection
inspecting = None     # part id ESP32 B is inspecting now
recovering = False    # True while recover() re-syncs the stations after a Fault
last_report = None    # report of the last finished batch
pending = {}          # (device, id) -> Pending: our commands/jobs that still wait for replies
operator_answers = {} # operator cmd_id -> answer, so a repeated command runs only once
last_seen = {"A": 0.0, "B": 0.0}  # time of the last message from each station
ser = None            # serial port to ESP32 A (None = not open)
serial_paused_until = 0.0  # benchmark "disconnect" fault: keep the port closed until then
tx_seq = 0            # sequence number of the next serial frame we send
rx_seq = None         # sequence number we expect next from ESP32 A
mq = None             # the MQTT client
mq_connected = False
puback_wait = {}      # MQTT message id -> text we published to B, until the broker's PUBACK
b_state = {"online": False}  # ESP32 B's retained status: online, ip, bench ports
clients = set()       # open WebSocket connections (operator browsers)
hotspot = None        # is the laptop's mobile hotspot on? (checked twice a second)
recent = deque(maxlen=20)  # last events, shown on the operator page
log_file = csv_file = None
loop = None
operator_keys = {}
bench_task = None
bench_stop = None
bench_progress = None
bench_plan = {"total": 0, "done": 0}
bench_last = deque(maxlen=8)
# every result of the last benchmark (all its runs), for the results view on the operator page (GET /bench/results)
bench_batch = {"results": [], "skipped": [], "planned": 0, "messages": 0, "started": None, "finished": None,
               "stopped": False}
bench_dir = "bench_results"   # simulator runs go to bench_results_sim, so they never mix with the boards' data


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
    if first + count > OPERATOR_ID_MIN:    # never reached in practice; would mix our ids with the operator's
        raise RuntimeError("next_id.txt reached the operator id range (1e9): write 1 into it")
    with open("next_id.txt", "w") as f:
        f.write(str(first + count))
    return first


# ---------------------------------------------------------------- link to ESP32 A (USB serial)
def open_serial(port, reset=False):
    s = serial.serial_for_url(port, baudrate=115200, timeout=0, do_not_open=True)
    s.dtr = False   # on ESP32 boards DTR/RTS are wired to reset/boot: keep them released
    s.rts = False
    s.open()
    if reset:            # RTS pulls the board's EN pin low: the same as pressing its reset button
        s.rts = True
        time.sleep(0.1)
        s.rts = False
    return s


async def serial_task(port):
    """Read ESP32 A's frames from the serial port; reopen the port if the cable is pulled."""
    global ser
    decoder = SlipDecoder()
    opened_at, reset = 0.0, False
    while True:
        if time.monotonic() < serial_paused_until:          # benchmark disconnect fault: port closed on purpose
            if ser is not None:
                ser.close()
                ser = None
                log("serial port closed on purpose (benchmark disconnect test)")
            await asyncio.sleep(0.01)
            continue
        if ser is None:
            try:
                ser = await asyncio.to_thread(open_serial, port, reset)   # in a thread: a slow open never blocks the loop
                opened_at, reset = time.monotonic(), False
                log(f"serial port {port} open")
            except serial.SerialException as e:
                ports = ", ".join(p.device for p in serial.tools.list_ports.comports()) or "none"
                log(f"cannot open {port} ({e}). Serial ports on this PC: {ports}. Retrying in 1 s")
                await asyncio.sleep(1)
                continue
        try:
            data = ser.read(4096)          # whatever has arrived (timeout=0: never waits)
        except serial.SerialException:
            log("serial port lost (cable unplugged?)")
            ser.close()
            ser = None
            continue
        if data:
            t = time.perf_counter()
            for frame in decoder.feed(data):
                handle_serial_frame(frame, t)
        if time.monotonic() - max(last_seen["A"], opened_at) > SILENT_RESET:
            # seen on the real board: A went silent for 17 min while its port stayed open without any error
            log(f"ESP32 A silent for {SILENT_RESET:.0f} s on an open port: reopening {port} and resetting the board")
            ser.close()
            ser, reset = None, True
            continue
        await asyncio.sleep(0.002)


def handle_serial_frame(frame, t):
    global rx_seq
    if len(frame) >= 2 and frame[0:2] != b"\0\0":            # test_id != 0: a benchmark answer
        last_seen["A"] = time.monotonic()
        if link.bench_serial_handler:
            link.bench_serial_handler(frame, t)
        return
    try:
        test_id, seq, payload = parse_atr(frame)
    except ValueError as e:
        log(f"SERIAL RX frame dropped ({e}): {frame.hex(' ')}", show=False)
        return
    text = payload.decode("ascii", "backslashreplace")
    if rx_seq is not None and seq != rx_seq:
        if seq == 0:
            # A counts its frames from 0 after every power-up, so 0 means it restarted (reset button, or the
            # cable was pulled) and forgot the batch. Catches a reset too short for the 3 s offline check.
            log(f"SERIAL ESP32 A restarted (its frame counter went back to 0; expected {rx_seq})")
            go_fault("ESP32 A restarted and forgot the batch")
        else:
            log(f"SERIAL sequence jump: expected {rx_seq}, got {seq} (frames lost)")
    rx_seq = seq + 1
    log(f"SERIAL RX seq={seq} {text!r}  [{frame.hex(' ')}]", show=False)
    on_message("A", text)


def send_serial(text):
    global tx_seq
    if ser is None:
        log(f"cannot send {text!r}: serial port to ESP32 A is not open")
        return
    frame = make_atr(0, tx_seq, text)
    try:
        ser.write(slip_encode(frame))
    except serial.SerialException as e:
        log(f"serial write failed: {e}")
        return
    log(f"SERIAL TX seq={tx_seq} {text!r}  [{frame.hex(' ')}]", show=False)
    tx_seq += 1


# ---------------------------------------------------------------- link to ESP32 B (MQTT) and the broker
def mqtt_start():
    """Connect to the broker in paho's own thread; every callback is handed to the asyncio loop."""
    global mq
    mq = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="gateway", clean_session=True)
    mq.username_pw_set(MQTT_USER, MQTT_PASS)
    # Last will: if this program disappears (window closed, crash), the broker replaces the retained status with
    # this "offline" message, so an operator never takes the last status of a dead gateway for a live one.
    mq.will_set(T_STATUS, json.dumps({"gateway": "offline", "why": "last will: the gateway's connection to the broker broke"}),
                qos=1, retain=True)
    mq.on_connect = lambda c, u, f, rc, p: loop.call_soon_threadsafe(on_mqtt_connect, rc)
    mq.on_disconnect = lambda c, u, f, rc, p: loop.call_soon_threadsafe(on_mqtt_disconnect, rc)
    mq.on_message = lambda c, u, m: loop.call_soon_threadsafe(on_mqtt_message, m.topic, m.payload, time.perf_counter())
    mq.on_publish = lambda c, u, mid, rc, p: loop.call_soon_threadsafe(on_puback, mid)
    mq.on_socket_open = lambda c, u, s: s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # as in broker.py
    mq.reconnect_delay_set(1, 5)
    mq.connect_async(MQTT_HOST, MQTT_PORT, keepalive=10)
    mq.loop_start()


def on_mqtt_connect(rc):
    global mq_connected
    if rc.is_failure:
        log(f"MQTT broker refused the gateway's login ({rc}): check MCT431_MQTT_USER/PASS and mqtt_users.json")
        return
    mq_connected = True
    for topic, qos in ((T_B_EVT, 1), (T_B_HB, 0), (T_B_STATE, 1), (T_BENCH_RESP, 1), (T_OP_CMD, 1)):
        mq.subscribe(topic, qos)
    log(f"MQTT broker connected ({MQTT_HOST}:{MQTT_PORT}, user {MQTT_USER})")


def on_mqtt_disconnect(rc):
    global mq_connected
    if mq_connected:
        log(f"MQTT broker connection lost ({rc}); reconnecting")
    mq_connected = False
    puback_wait.clear()


def on_mqtt_message(topic, payload, t):
    if topic == T_B_EVT:
        text = payload.decode("ascii", "backslashreplace")
        log(f"MQTT RX {text!r}", show=False)
        on_message("B", text)
    elif topic == T_B_HB:
        last_seen["B"] = time.monotonic()
    elif topic == T_B_STATE:
        on_b_state(payload.decode("ascii", "backslashreplace"))
    elif topic == T_BENCH_RESP:
        last_seen["B"] = time.monotonic()
        if link.bench_mqtt_handler:
            link.bench_mqtt_handler(payload, t)
    elif topic == T_OP_CMD:
        on_operator_mqtt(payload)


def on_b_state(text):
    """ESP32 B publishes 'online ip=... tcp=6000 udp=6001 modbus=502' (retained) when it connects; the
    broker publishes B's last will 'offline' if B disappears without saying goodbye."""
    global b_state
    words = text.split()
    new = {"online": bool(words) and words[0] == "online"}
    for w in words[1:]:
        if "=" in w:
            k, v = w.split("=", 1)
            new[k] = v if k == "ip" else int(v)
    if new.get("online") != b_state.get("online") or new.get("ip") != b_state.get("ip"):
        log(f"ESP32 B {'online at ' + new.get('ip', '?') if new['online'] else 'OFFLINE (MQTT last will)'}")
    if new["online"]:
        last_seen["B"] = time.monotonic()
    b_state = new


def send_b(text):
    if not mq_connected:
        log(f"cannot send {text!r}: the gateway is not connected to the MQTT broker")
        return
    puback_wait[mq.publish(T_B_CMD, text, qos=1).mid] = text
    log(f"MQTT TX {text!r}", show=False)


def on_puback(mid):
    """The broker accepted one of our QoS 1 publishes to B: delivery to the broker. B's own RCVD follows: delivery to B."""
    text = puback_wait.pop(mid, None)
    if text and text.split()[0] in ("CONFIG", "JOB"):
        log(f"[{text}] 1-DELIVERY: the broker accepted the publish (PUBACK)", show=False)


def online(device):
    if device == "A":
        return ser is not None and time.monotonic() - last_seen["A"] < OFFLINE_AFTER
    return bool(mq_connected and b_state.get("online") and time.monotonic() - last_seen["B"] < OFFLINE_AFTER)


def offline_reason(device):
    if device == "A" and ser is None:
        return "ESP32 A is offline: its serial port is gone (USB cable unplugged?)"
    if device == "B" and not mq_connected:
        return "ESP32 B is unreachable: the gateway lost the MQTT broker"
    if device == "B" and not b_state.get("online"):
        return "ESP32 B is offline: its MQTT connection is gone (last will received)"
    return f"ESP32 {device} is offline: nothing received for {OFFLINE_AFTER:.0f} s"


def hotspot_on():
    """True if this PC owns 192.168.137.1, the address Windows gives itself while the mobile hotspot is on."""
    try:
        with socket.socket() as s:
            s.bind((HOTSPOT_IP, 0))
        return True
    except OSError:
        return False


class BenchLink:
    """What the benchmark harness (bench.py) may use: the serial port, the MQTT client, B's address."""
    bench_serial_handler = None
    bench_mqtt_handler = None

    def serial_send(self, frame):
        if ser is None:
            return False
        try:
            ser.write(slip_encode(frame))
            return True
        except serial.SerialException:
            return False

    async def serial_pause(self, seconds):
        global serial_paused_until
        serial_paused_until = time.monotonic() + seconds
        await asyncio.sleep(seconds)

    def mqtt_publish(self, topic, payload, qos):
        if not mq_connected:
            return False
        return mq.publish(topic, payload, qos=qos).rc == mqtt.MQTT_ERR_SUCCESS

    def b_addr(self, kind):
        if not b_state.get("ip") or kind not in b_state:
            raise ConnectionError("ESP32 B's address is not known yet (is B online on MQTT?)")
        return b_state["ip"], b_state[kind]

    def b_drop(self, ms):
        send_b(f"DROP {new_ids()} {ms}")


link = BenchLink()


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
    p = pending[(device, msg_id)] = Pending(device, text)
    try:
        for attempt in range(1, MAX_TRIES + 1):
            if attempt > 1:
                log(f"[{text}] retry {attempt}/{MAX_TRIES}")
            send_serial(text) if device == "A" else send_b(text)
            try:
                await asyncio.wait_for(p.accepted.wait(), REPLY_TIMEOUT)
                if p.rejected:
                    raise RuntimeError(f"ESP32 {device} rejected '{text}': {p.rejected}")
                await asyncio.wait_for(p.done.wait(), done_timeout)
                if p.rejected:                     # accepted before, refused now: the station restarted meanwhile
                    raise RuntimeError(f"ESP32 {device} rejected '{text}': {p.rejected}")
                return p.result
            except asyncio.TimeoutError:
                log(f"[{text}] timeout: no answer from ESP32 {device}")
        raise RuntimeError(f"ESP32 {device} did not answer '{text}' after {MAX_TRIES} tries")
    finally:
        del pending[(device, msg_id)]   # from now on, a late reply for this id is stale and ignored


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
            on_reply(device, words[0], msg_id, " ".join(words[2:]))
        else:
            log(f"unknown message from ESP32 {device} ignored: {text!r}")
    except (IndexError, ValueError):
        log(f"malformed message from ESP32 {device} ignored: {text!r}")


def on_reply(device, kind, msg_id, extra):
    p = pending.get((device, msg_id))   # the same operator cmd_id can be pending on A and on B
    if p is None:
        log(f"[{kind} {msg_id}] from ESP32 {device}: late reply for a finished/unknown id: ignored as stale", show=kind != "RCVD")
    elif kind == "RCVD":
        log(f"[{p.text}] 1-DELIVERY: arrived at ESP32 {p.device}")
    elif kind == "OK":
        log(f"[{p.text}] 2-ACCEPTANCE: ESP32 {p.device} accepted it")
        p.accepted.set()
    elif kind == "BAD":
        p.rejected = extra or "invalid"
        log(f"[{p.text}] 2-REJECTED by ESP32 {p.device}: {p.rejected}")
        p.accepted.set()
        p.done.set()
    else:  # DONE
        p.result = extra
        log(f"[{p.text}] 3-COMPLETION: finished" + (f" -> {extra}" if extra else ""))
        p.done.set()


# ---------------------------------------------------------------- production mode
def on_part(part_id):
    """ESP32 A hands over a finished part."""
    b = batch
    if b is None or state not in ("Running", "Paused") or not b["first"] <= part_id <= b["last"]:
        send_serial(f"BAD {part_id}")   # A stops; after a Fault, recover() restarts it from this part
        log(f"[PART {part_id}] refused: " + ("the line is in Fault (safe state)" if b and state == "Fault"
                                            else "no running batch expects it"))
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
    save_batch()                               # before the OK: after it, A forgets the part
    log(f"[PART {part_id}] 2-ACCEPTANCE: queued ({len(queue)}/{b['capacity']})")
    send_serial(f"OK {part_id}")


async def inspection_task():
    """While Running, send the queued parts to ESP32 B one at a time."""
    global inspecting
    while True:
        await asyncio.sleep(0.02)
        b = batch
        if state != "Running" or not (b["redo"] or queue):
            continue
        part_id = b["redo"] or queue.popleft()
        b["redo"] = None
        inspecting = part_id
        try:
            verdict = await request("B", f"JOB {part_id}", part_id, b["inspect_ms"] / 1000 + 2)
        except RuntimeError as e:
            if batch is b:
                b["redo"] = part_id         # not inspected: sent again first (not put back: the queue may be full)
                go_fault(str(e))
            continue
        finally:
            inspecting = None
        if batch is not b:
            log(f"[JOB {part_id}] result {verdict} ignored: the batch was stopped")
            continue
        # (a verdict that arrives during a Fault still counts: the batch is only interrupted, not cancelled)
        if verdict not in ("PASS", "FAIL"):
            go_fault(f"ESP32 B sent an invalid verdict {verdict!r} for part {part_id}")
            continue
        b["accepted" if verdict == "PASS" else "rejected"] += 1
        save_batch()
        time_ms = (time.monotonic() - b["queued_at"][part_id]) * 1000
        csv_file.write(f"{b['no']},{part_id},{verdict},{time_ms:.0f}\n")
        csv_file.flush()
        if b["accepted"] + b["rejected"] == b["target"]:
            finish_batch("complete")


def go_fault(reason):
    """Safe state: stop sending jobs and refuse new parts (which makes ESP32 A stop). The batch is KEPT
    (settings, counters, queue): when both stations answer again, recover() re-syncs them and the batch
    continues where it stopped. Stop still ends it."""
    global state, fault_reason
    if state not in ("Running", "Paused"):
        return
    b = batch
    b["before_fault"], b["fault_at"], b["back_since"] = state, time.monotonic(), None
    b["faults"] += 1
    state, fault_reason = "Fault", reason
    fault_history.appendleft({"batch": b["no"], "reason": reason, "start": time.strftime("%H:%M:%S"),
                              "t0": b["fault_at"], "end": None, "t_end": None, "how": None})
    log(f"FAULT: {reason}. Safe state: no new parts, no new jobs. Batch {b['no']} continues by itself when "
        "both stations answer again (Stop ends it).")


def end_fault(how):
    """Close the open entry of fault_history: when the fault ended and how (recovered / batch stopped)."""
    if fault_history and fault_history[0]["end"] is None:
        fault_history[0].update(end=time.strftime("%H:%M:%S"), t_end=time.monotonic(), how=how)


def check_recovery():
    """Called twice a second by monitor_task(): start recover() once both stations have answered for
    RECOVERY_SETTLE seconds and no job is still in flight."""
    b = batch
    if state != "Fault" or b is None or recovering:
        return
    now = time.monotonic()
    if not (online("A") and online("B")):
        b["back_since"] = None
        return
    if b["back_since"] is None:
        b["back_since"] = now
    if now - b["back_since"] >= RECOVERY_SETTLE and now >= b["retry_at"] and inspecting is None:
        asyncio.create_task(recover(b))


async def recover(b):
    """After a Fault: give B the rule again (B may have restarted and forgotten N, K and the inspection time),
    then restart A from the first part not made yet (A may have restarted, or stopped when we refused its part
    during the Fault), and go back to the state the batch was in (Running or Paused)."""
    global state, fault_reason, recovering
    recovering = True
    try:
        log(f"RECOVERY: ESP32 A and B answer again, re-syncing batch {b['no']}")
        cmd_id = new_ids()
        await request("B", f"CONFIG {cmd_id} {b['N']} {b['K']} {b['inspect_ms']}", cmd_id, REPLY_TIMEOUT)
        if batch is not b or state != "Fault":
            return                                  # the operator pressed Stop meanwhile
        down = time.monotonic() - b["fault_at"]
        b["downtime_s"] += down
        state, fault_reason = b["before_fault"], ""
        end_fault(f"recovered, batch {state}")
        if state == "Running":
            await resync_a(b)                       # in Running so A's first part is accepted
        else:
            b["resync_a"] = True                    # Paused: A stays stopped until the operator's Resume
        log(f"RECOVERED after {down:.1f} s: batch {b['no']} is {state} again. Made {len(b['queued_at'])}/"
            f"{b['target']}, in the queue {len(queue)}, inspected {b['accepted'] + b['rejected']}")
    except RuntimeError as e:
        b["retry_at"] = time.monotonic() + RECOVERY_RETRY
        if state == "Fault":
            log(f"RECOVERY failed ({e}); trying again in {RECOVERY_RETRY:.0f} s")
        elif batch is b:
            go_fault(f"recovery failed: {e}")
    finally:
        recovering = False


async def resync_a(b, cmd_id=None):
    """(Re)start ESP32 A from the first part the gateway has not queued yet. A makes the parts in order and
    holds each one until the gateway queues it, so the queued parts are always first .. first + made - 1."""
    made = len(b["queued_at"])
    if made < b["target"]:
        cmd_id = cmd_id or new_ids()   # the operator's Resume id, or our own id during a recovery
        await request("A", f"START {cmd_id} {b['first'] + made} {b['target'] - made} {b['cycle_ms']}", cmd_id,
                      REPLY_TIMEOUT)
    b["resync_a"] = False


def finish_batch(how):
    global state, batch, fault_reason, last_report
    b = batch
    if b:
        if state == "Fault":
            b["downtime_s"] += time.monotonic() - b["fault_at"]
            end_fault(f"batch {how}")
        last_report ={"batch": b["no"], "result": how, "target": b["target"], "produced": len(b["queued_at"]),
                       "inspected": b["accepted"] + b["rejected"], "accepted": b["accepted"], "rejected": b["rejected"],
                       "faults": b["faults"], "time_in_fault_s": round(b["downtime_s"], 1)}
        log(f"BATCH {b['no']} REPORT: " + ", ".join(f"{k}={v}" for k, v in last_report.items()))
    state, batch, fault_reason = "Idle", None, ""
    queue.clear()
    save_batch()


def new_batch(**settings):
    """A batch: the settings and counters, plus what fault recovery needs."""
    return {"delivered": set(), "queued_at": {}, "accepted": 0, "rejected": 0,
            "redo": None,       # the part whose inspection a Fault interrupted
            # state before the fault, when it began, since when both stations answer again, earliest next attempt,
            # "restart A at Resume", number of faults, total time spent in Fault
            "before_fault": None, "fault_at": 0.0, "back_since": None, "retry_at": 0.0, "resync_a": False,
            "faults": 0, "downtime_s": 0.0, **settings}


def save_batch():
    """Write the running batch to BATCH_FILE (no batch: delete the file). Parts are made and inspected in order,
    so the counts are enough: inspected = first .. first + inspected - 1, waiting = up to first + made - 1."""
    b = batch
    try:
        if b is None:
            if os.path.exists(BATCH_FILE):
                os.remove(BATCH_FILE)
            return
        info = {k: b[k] for k in ("no", "target", "capacity", "cycle_ms", "inspect_ms", "N", "K", "first", "last",
                                  "accepted", "rejected", "faults", "downtime_s")}
        info.update(made=len(b["queued_at"]), state=b["before_fault"] if state == "Fault" else state)
        with open(BATCH_FILE + ".tmp", "w") as f:
            json.dump(info, f)
        os.replace(BATCH_FILE + ".tmp", BATCH_FILE)     # all or nothing: never a half-written file
    except OSError as e:
        log(f"cannot save the batch to {BATCH_FILE}: {e}")


def load_batch():
    """At start-up: a batch was running when the gateway was closed -> take it over, in Fault. When both stations
    answer, recover() re-syncs them and the batch continues."""
    global state, batch, batch_count
    try:
        with open(BATCH_FILE) as f:
            info = json.load(f)
        made, was = info.pop("made"), info.pop("state")
        b = new_batch(**info)
        parts = range(b["first"], b["first"] + made)
        waiting = list(parts[b["accepted"] + b["rejected"]:])
    except FileNotFoundError:
        return
    except (OSError, ValueError, KeyError, TypeError) as e:
        log(f"{BATCH_FILE} cannot be used ({e!r}): no batch taken over")
        return
    b["delivered"], b["queued_at"] = set(parts), dict.fromkeys(parts, time.monotonic())
    if len(waiting) > b["capacity"]:
        b["redo"] = waiting.pop(0)          # it was at inspection
    queue.extend(waiting)
    batch, batch_count, state = b, b["no"], was
    go_fault("the gateway was restarted in the middle of the batch")


# ---------------------------------------------------------------- operator commands
def op_accepted(p):
    log(f"[operator {p['action']} {p['cmd_id']}] 2-ACCEPTANCE: valid, executing")


async def op_start(p):
    global state, batch, batch_count
    if mode != "production":
        raise ValueError("switch to Production mode first")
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
    # 1) give ESP32 B the examiner's rule; B itself checks that the values are valid. The operator's cmd_id goes
    #    unchanged to B (CONFIG) and then to A (START): each station sees it once.
    cmd_id = p["cmd_id"]
    await request("B", f"CONFIG {cmd_id} {n} {k} {inspect_ms}", cmd_id, REPLY_TIMEOUT)
    # 2) reserve one id per part, then start ESP32 A
    first = new_ids(target)
    batch_count += 1
    batch = new_batch(no=batch_count, target=target, capacity=capacity, cycle_ms=cycle_ms, inspect_ms=inspect_ms,
                      N=n, K=k, first=first, last=first + target - 1)
    queue.clear()
    state = "Running"
    try:
        await request("A", f"START {cmd_id} {first} {target} {cycle_ms}", cmd_id, REPLY_TIMEOUT)
    except RuntimeError:
        state, batch = "Idle", None
        save_batch()
        raise
    save_batch()
    log(f"BATCH {batch_count} running: parts {first}..{first + target - 1}")
    return f"batch {batch_count} started"


async def op_pause(p):
    global state
    if state != "Running":
        raise ValueError(f"cannot pause while {state}")
    op_accepted(p)
    cmd_id = p["cmd_id"]
    try:
        await request("A", f"PAUSE {cmd_id}", cmd_id, REPLY_TIMEOUT)
    except RuntimeError as e:
        go_fault(str(e))
        raise
    state = "Paused"
    save_batch()
    return "paused"


async def op_resume(p):
    global state
    if state != "Paused":
        raise ValueError(f"cannot resume while {state}")
    op_accepted(p)
    cmd_id = p["cmd_id"]
    try:
        if batch["resync_a"]:
            await resync_a(batch, cmd_id)   # a Fault happened while Paused: A may have forgotten the batch, restart it
        else:
            await request("A", f"RESUME {cmd_id}", cmd_id, REPLY_TIMEOUT)
    except RuntimeError as e:
        go_fault(str(e))
        raise
    state = "Running"
    save_batch()
    return "running again"


async def op_stop(p):
    if state == "Idle":
        raise ValueError("already Idle")
    op_accepted(p)
    cmd_id = p["cmd_id"]
    try:
        await request("A", f"STOP {cmd_id}", cmd_id, REPLY_TIMEOUT)
    except RuntimeError as e:
        log(f"ESP32 A did not confirm STOP ({e}); stopping the batch anyway")
    finish_batch("stopped by operator")
    return "stopped"


async def op_mode(p):
    global mode
    new = p.get("mode")
    if new not in ("production", "benchmark"):
        raise ValueError("mode must be 'production' or 'benchmark'")
    if state != "Idle" or (bench_task and not bench_task.done()):
        raise ValueError("the mode can only change while Idle and no benchmark is running")
    op_accepted(p)
    mode = new
    log(f"MODE: {mode}")
    return f"{mode} mode"


def as_list(value, allowed, cast=str):
    if value in (None, "", "all"):
        return list(allowed)
    items = value if isinstance(value, list) else str(value).replace(",", " ").split()
    out = [cast(v) for v in items]
    bad = [v for v in out if v not in allowed]
    if bad or not out:
        raise ValueError(f"unknown value(s) {bad}: allowed {list(allowed)}")
    return out


async def op_bench_start(p):
    global bench_task, bench_stop
    if mode != "benchmark":
        raise ValueError("switch to Benchmarking mode first")
    if bench_task and not bench_task.done():
        raise ValueError("a benchmark is already running")
    protocols = as_list(p.get("protocols"), bench.PROTOCOLS)
    sizes = as_list(p.get("sizes"), bench.BENCH_SIZES, int)
    rates = as_list(p.get("rates"), bench.RATES, int)
    faults = as_list(p.get("faults", "none"), bench.FAULTS)
    reps = int(p.get("reps", bench.REPETITIONS))
    messages = int(p.get("messages", bench.MESSAGES))
    if not (1 <= reps <= 10 and 10 <= messages <= 5000):
        raise ValueError("need repetitions 1-10 and 10-5000 messages per run")
    if "serial" in protocols and not online("A"):
        raise ValueError("ESP32 A is offline (needed for the serial benchmark)")
    if any(x != "serial" for x in protocols) and not (online("B") and b_state.get("ip")):
        raise ValueError("ESP32 B is offline or its address is unknown")
    runs = bench.matrix(protocols, sizes, rates, reps, faults)
    if p.get("resume", True):
        done = bench.done_runs(bench_dir, messages)   # only runs that finished with this same number of messages
        runs = [r for r in runs if r not in done]
    if not runs:
        raise ValueError(f"nothing to run: all these runs already finished with {messages} messages each "
                         f"(see {bench_dir}/summary.csv). To run them again, untick 'skip runs already done'")
    op_accepted(p)
    bench_stop = asyncio.Event()
    bench_task = asyncio.create_task(bench_runner(runs, messages))
    return f"benchmark started: {len(runs)} runs of {messages} messages"


async def op_bench_stop(p):
    if not (bench_task and not bench_task.done()):
        raise ValueError("no benchmark is running")
    op_accepted(p)
    bench_stop.set()
    return "benchmark stopping after the current message"


def set_progress(progress):
    global bench_progress
    bench_progress = progress


async def bench_runner(runs, messages):
    bench_plan.update(total=len(runs), done=0)
    bench_batch.update(results=[], skipped=[], planned=len(runs), messages=messages,
                       started=time.strftime("%H:%M:%S"), finished=None, stopped=False)
    log(f"BENCHMARK: {len(runs)} runs")
    for protocol, size, rate, rep, fault in runs:
        if bench_stop.is_set():
            break
        log(f"BENCHMARK run {bench_plan['done'] + 1}/{len(runs)}: {protocol}, {size} B, {rate}/s, "
            f"repetition {rep}, fault {fault}")
        try:
            s = await bench.run_one(link, protocol, size, rate, rep, fault, messages, out_dir=bench_dir,
                                    stop=bench_stop, on_progress=set_progress)
        except (ConnectionError, OSError, ValueError) as e:
            log(f"BENCHMARK run skipped: {e}")
            bench_batch["skipped"].append(f"{protocol} {size} B {rate}/s r{rep} {fault}: {e}")
            await asyncio.sleep(1)
            continue
        bench_last.appendleft(s)
        bench_batch["results"].append(s)
        bench_plan["done"] += 1
        if s["completed"] != "yes":
            log(f"BENCHMARK run {protocol} {size} B {rate}/s r{rep} {fault} STOPPED after {s['sent']} of {messages} "
                "messages: saved as completed=no, so it is run again next time and left out of the plots")
        log(f"BENCHMARK result {protocol} {size} B {rate}/s r{rep} {fault}: {s['valid_responses']}/{s['sent']} valid, "
            f"RTT median {s['rtt_median_ms']} ms, p95 {s['rtt_p95_ms']} ms, goodput {s['goodput_Bps']} B/s, "
            f"missing {s['missing']}, corrupted {s['corrupted']}, duplicate {s['duplicate']}"
            + (f", recovery {s['recovery_s']} s" if s["recovery_s"] is not None else ""))
    set_progress(None)
    bench_batch.update(finished=time.strftime("%H:%M:%S"), stopped=bench_stop.is_set())
    log("BENCHMARK stopped by the operator" if bench_stop.is_set() else "BENCHMARK finished")


HANDLERS = {"start": op_start, "pause": op_pause, "resume": op_resume, "stop": op_stop, "mode": op_mode,
            "bench_start": op_bench_start, "bench_stop": op_bench_stop}


def operator_cmd_id(value):
    """Check an operator's cmd_id: a whole number OPERATOR_ID_MIN..OPERATOR_ID_MAX. Returns it as an int."""
    if isinstance(value, bool) or not str(value).isdigit() or not OPERATOR_ID_MIN <= int(value) <= OPERATOR_ID_MAX:
        raise ValueError(f"cmd_id must be a whole number from {OPERATOR_ID_MIN} to {OPERATOR_ID_MAX}")
    return int(value)


async def execute_command(action, params, cmd_id, source):
    """One operator command from any source (HTTP or MQTT): duplicate check, then execute once."""
    if cmd_id in operator_answers:             # same command received twice: do it only once
        log(f"[operator {action} {cmd_id}] duplicate ({source}): not executed again")
        return operator_answers[cmd_id]
    operator_answers[cmd_id] = {"ok": False, "message": "still being executed"}
    log(f"[operator {action} {cmd_id}] 1-DELIVERY: request arrived ({source})")
    params = dict(params, action=action, cmd_id=cmd_id)
    try:
        answer = {"ok": True, "message": await HANDLERS[action](params)}
    except (ValueError, KeyError, TypeError, RuntimeError) as e:
        answer = {"ok": False, "message": str(e)}
    log(f"[operator {action} {cmd_id}] " + (f"3-COMPLETION: {answer['message']}" if answer["ok"] else f"REFUSED: {answer['message']}"))
    operator_answers[cmd_id] = answer
    return answer


# ---------------------------------------------------------------- MQTT operator commands (authenticated)
def load_operator_keys():
    """operator_keys.json holds one secret key per operator user (created on first start)."""
    global operator_keys
    if not os.path.exists(KEYS_FILE):
        with open(KEYS_FILE, "w") as f:
            json.dump({"operator": secrets.token_hex(32)}, f, indent=2)
        log(f"created {KEYS_FILE} with a new key for user 'operator' (copy it to the operator PC)")
    with open(KEYS_FILE) as f:
        operator_keys = json.load(f)


def signature(key_hex, msg):
    """HMAC-SHA256 over the command's fields in a fixed text form (sorted keys, no spaces)."""
    body = json.dumps({k: msg[k] for k in ("cmd_id", "user", "ts", "action", "params")}, sort_keys=True,
                      separators=(",", ":"))
    return hmac.new(bytes.fromhex(key_hex), body.encode(), hashlib.sha256).hexdigest()


def reject_mqtt(kind, why, msg):
    cmd_id = msg.get("cmd_id") if isinstance(msg, dict) else None
    user = msg.get("user") if isinstance(msg, dict) else None
    log(f"[mqtt operator] REJECTED {kind}: {why} (cmd_id={cmd_id!r}, user={user!r})")
    if mq_connected:
        mq.publish(T_OP_REPLY, json.dumps({"cmd_id": cmd_id, "ok": False, "rejected": kind, "message": why}), qos=1)


def on_operator_mqtt(payload):
    """Validate an operator command that arrived over MQTT; only a valid, signed, fresh one is executed."""
    try:
        msg = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        return reject_mqtt("malformed", "not valid JSON", None)
    if not isinstance(msg, dict):
        return reject_mqtt("malformed", "not a JSON object", None)
    need = {"cmd_id": (str, int), "user": str, "ts": (int, float), "action": str, "params": dict, "sig": str}
    for field, kind in need.items():
        if field not in msg or not isinstance(msg[field], kind) or isinstance(msg[field], bool):
            return reject_mqtt("malformed", f"field '{field}' missing or of the wrong type", msg)
    try:
        operator_cmd_id(msg["cmd_id"])
    except ValueError as e:
        return reject_mqtt("malformed", str(e), msg)
    key = operator_keys.get(msg["user"])
    if key is None:
        return reject_mqtt("unauthorised", f"unknown user '{msg['user']}'", msg)
    if not hmac.compare_digest(signature(key, msg), msg["sig"]):
        return reject_mqtt("unauthorised", "bad signature (wrong key or the command was altered)", msg)
    if abs(time.time() - msg["ts"]) > COMMAND_MAX_AGE:
        return reject_mqtt("unauthorised", f"stale or replayed command (older than {COMMAND_MAX_AGE} s)", msg)
    if msg["action"] not in HANDLERS:
        return reject_mqtt("malformed", f"unknown action '{msg['action']}'", msg)
    asyncio.create_task(mqtt_command(msg))


async def mqtt_command(msg):
    answer = await execute_command(msg["action"], msg["params"], operator_cmd_id(msg["cmd_id"]), f"MQTT, user {msg['user']}")
    if mq_connected:
        mq.publish(T_OP_REPLY, json.dumps({"cmd_id": msg["cmd_id"], **answer}), qos=1)


# ---------------------------------------------------------------- web server (HTTP + WebSocket)
async def page(request):
    return web.FileResponse("operator.html", headers={"Cache-Control": "no-cache"})


async def command(request):
    """POST /api/<action> with JSON {"cmd_id": ..., ...}."""
    action = request.match_info["action"]
    if action not in HANDLERS:
        raise web.HTTPNotFound()
    try:
        params = await request.json()
    except ValueError:
        params = {}
    if not isinstance(params, dict):
        params = {}
    try:
        cmd_id = operator_cmd_id(params.pop("cmd_id", ""))
    except ValueError as e:
        log(f"[operator {action}] REJECTED malformed (HTTP from {request.remote}): {e}")
        return web.json_response({"ok": False, "message": str(e)}, status=400)
    return web.json_response(await execute_command(action, params, cmd_id, f"HTTP from {request.remote}"))


async def bench_results(request):
    """GET /bench/results: every run of the last benchmark, shown as tables and a chart on the operator page."""
    return web.json_response(dict(bench_batch, dir=bench_dir, sim=bench_dir != "bench_results"))


FIGURE = re.compile(r"\d\d_[a-z0-9_]+\.png")   # e.g. 02_steadiness_median_p95.png


async def justification(request):
    """GET /justification/<name>: the figures in justification/figures/ and their text (WHAT_TO_SAY.md, or FIGURES.md
    with the captions only), for the page's Justification tab. Only these names are served, so no other file on this
    PC can be read this way."""
    name = request.match_info["name"]
    if name in ("WHAT_TO_SAY.md", "FIGURES.md"):
        path = os.path.join("justification", name)
    elif FIGURE.fullmatch(name):
        path = os.path.join("justification", "figures", name)
    else:
        raise web.HTTPNotFound()
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "no-cache"})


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
                                  "first", "last", "accepted", "rejected", "faults")}
        info["produced"] = len(b["queued_at"])
    running = bool(bench_task and not bench_task.done())
    now = time.monotonic()
    faults = [{"batch": f["batch"], "reason": f["reason"], "start": f["start"], "end": f["end"], "how": f["how"],
               "duration_s": round((f["t_end"] or now) - f["t0"], 1)} for f in fault_history]   # open fault: so far
    return {"gateway": "online", "time": time.strftime("%H:%M:%S"),   # gateway clock, shown to the operator
            "mode": mode, "state": state, "fault": fault_reason, "faults": faults, "A": online("A"), "B": online("B"),
            "hotspot": hotspot, "mqtt": mq_connected, "b_ip": b_state.get("ip"), "batch": info,
            "queue": list(queue), "inspecting": inspecting or (b["redo"] if b else None), "report": last_report, "log": list(recent),
            "bench": {"running": running, "progress": bench_progress, "plan": dict(bench_plan),
                      "last": list(bench_last), "results": len(bench_batch["results"]),
                      "started": bench_batch["started"], "finished": bench_batch["finished"]}}


async def monitor_task():
    """Twice a second: check the hotspot and that both stations are alive, then push the status to every
    browser (WebSocket); once a second also to MQTT (retained, topic mct431/status)."""
    global hotspot
    tick = 0
    while True:
        await asyncio.sleep(0.5)
        tick += 1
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
        check_recovery()
        status = json.dumps(make_status())
        for ws in list(clients):
            try:
                await ws.send_str(status)
            except Exception:
                clients.discard(ws)
        if tick % 2 == 0 and mq_connected:
            mq.publish(T_STATUS, status, qos=0, retain=True)


async def main():
    global log_file, csv_file, loop, bench_dir
    if len(sys.argv) < 2:
        print(__doc__)
        print("Serial ports on this PC:", ", ".join(p.device for p in serial.tools.list_ports.comports()) or "none")
        return
    port = sys.argv[1]
    if port.startswith("socket://"):
        bench_dir = "bench_results_sim"
        print("simulator mode: benchmark results go to bench_results_sim/ (the boards' results go to bench_results/)")
    sys.stdout.reconfigure(errors="replace")
    os.chdir(os.path.dirname(os.path.abspath(__file__)))   # logs/, next_id.txt, keys live next to this file
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.winmm.timeBeginPeriod(1)              # 1 ms timer: the benchmark schedule stays accurate
    os.makedirs("logs", exist_ok=True)
    session = time.strftime("%Y%m%d_%H%M%S")
    log_file = open(f"logs/gateway_{session}.log", "w", encoding="utf-8")
    csv_file = open(f"logs/parts_{session}.csv", "w", encoding="utf-8")
    csv_file.write("batch,part_id,verdict,time_in_system_ms\n")
    loop = asyncio.get_running_loop()
    load_operator_keys()
    load_batch()
    mqtt_start()

    app = web.Application()
    app.router.add_get("/", page)
    app.router.add_get("/ws", websocket)
    app.router.add_post("/api/{action}", command)
    app.router.add_get("/bench/results", bench_results)
    app.router.add_get("/justification/{name}", justification)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", HTTP_PORT).start()
    log(f"gateway ready. Operator page: http://localhost:{HTTP_PORT}  MQTT broker: {MQTT_HOST}:{MQTT_PORT}  ESP32 A: {port}")
    await asyncio.gather(serial_task(port), inspection_task(), monitor_task())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("gateway stopped")
