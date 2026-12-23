"""
MCT431 V1.5 - GATEWAY (runs on the gateway PC)

  ESP32 A (production) --USB serial: SLIP + ATR frames--> GATEWAY <--MQTT over TLS, sealed messages--> ESP32 B (inspection)
                                                             ^
                          operator: HTTP commands + WebSocket status (port 8080), and MQTT commands + status

Usage:  python make_keys.py                          (once: the keys and the certificate)
        python broker.py                             (first, in its own window)
        python gateway.py COM11                      (ESP32 A is plugged into COM11)
        python gateway.py socket://localhost:7000    (use simulator.py instead of the boards)
Then open http://localhost:8080  (or http://<gateway-ip>:8080 from the operator PC).

Two modes, chosen on the operator page (or by an MQTT command) while the line is Idle:
  * Production mode   batches of parts: A makes them, the gateway queues them, B inspects them.
  * Benchmarking mode the harness in bench.py sends test records over one protocol and measures them.

New in V1.5:
  * Every production message to and from ESP32 B is encrypted end to end (secure.py), inside a TLS connection.
  * Two networks: ESP32 B is reached through our own broker ("home") or, when it sits on another network, through a
    relay broker on the internet ("relay", see keys/networks.json). The same batch continues over either one.
  * The stations sleep: idle mode without work, deep sleep after a sensor failure or a lost network.
  * Wireless update: the .bin files in firmware/ can be sent to ESP32 B from the operator page.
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
from secure import Channel

OFFSET = int(os.environ.get("MCT431_PORT_OFFSET", 0))   # the automatic tests move every port (see broker.py)
HTTP_PORT = 8080 + OFFSET  # the operator's browser connects here
HOTSPOT_IP = "192.168.137.1"  # the laptop's own address while its Windows Mobile hotspot is on
MQTT_HOST = os.environ.get("MCT431_MQTT_HOST", "127.0.0.1")   # the broker runs on this laptop
MQTT_PORT = 1883 + OFFSET
MQTT_USER = os.environ.get("MCT431_MQTT_USER", "gateway")
MQTT_PASS = os.environ.get("MCT431_MQTT_PASS", "gateway-pass")
T_BENCH_RESP = "mct431/bench/resp"
T_OP_CMD, T_OP_REPLY, T_STATUS = "mct431/operator/cmd", "mct431/operator/reply", "mct431/status"
REPLY_TIMEOUT = 1.0   # seconds to wait for OK/BAD before sending again
RELAY_EXTRA = 2.0     # everything may take this much longer over the relay
MAX_TRIES = 3         # bounded retries: give up after 3 sends
OFFLINE_AFTER = 3.0   # a station that sent nothing (not even a heartbeat) for 3 s is offline
QUIET_AFTER = 10.0    # the same for a station in idle mode or asleep, which reports every 4 s only
SILENT_RESET = 5.0    # A silent for 5 s although its port is open: reopen the port and reset the board
SILENT_RESET_QUIET = 15.0  # the same while A is in idle mode or asleep
OTA_PIECE = 4096      # bytes of firmware per message
OTA_SILENT = 40.0     # the update failed if ESP32 B asks for nothing for this long
OTA_RESTART = 150.0   # and if it is not back this long after its restart (it gives up a bad program after 90 s)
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
links = {}            # "home" (our own broker) and, if keys/networks.json names one, "relay" -> MqttLink
channel = None        # seals and opens the messages to and from ESP32 B (secure.py)
security = {"opened": 0, "refused": 0}   # messages from B that passed / failed the check
b_state = {"online": False}  # ESP32 B's retained status: online, session, ip, bench ports, firmware, and "via": which link
power = {"A": "active", "B": "active"}   # from the heartbeats: active / idle / sensor (A asleep, its sensor failed)
rssi = None           # ESP32 B's Wi-Fi signal in dBm
ota = None            # the last wireless update: file, version, size, sent, state (sending/restarting/done/failed), message
ota_data = b""
verdicts = deque(maxlen=60)   # last inspected parts, for the operator page
history = deque(maxlen=600)   # one sample per second (10 minutes), for the page's trend charts (GET /history)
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
bench_dir = bench.OUT_DIR     # simulator runs go to bench_results_sim, so they never mix with the boards' data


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
        limit = SILENT_RESET if power["A"] == "active" else SILENT_RESET_QUIET
        if time.monotonic() - max(last_seen["A"], opened_at) > limit:
            # seen on the real board: A went silent for 17 min while its port stayed open without any error
            log(f"ESP32 A silent for {limit:.0f} s on an open port: reopening {port} and resetting the board")
            ser.close()
            ser, reset = None, True
            power["A"] = "active"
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
    wake = b"" if power["A"] == "active" else b"\xC0" * 32   # A in light sleep: activity on the line wakes it, and it
    try:                                                     # loses those first bytes. SLIP ends in a row mean nothing
        ser.write(wake + slip_encode(frame))
    except serial.SerialException as e:
        log(f"serial write failed: {e}")
        return
    log(f"SERIAL TX seq={tx_seq} {text!r}  [{frame.hex(' ')}]", show=False)
    tx_seq += 1


# ---------------------------------------------------------------- link to ESP32 B (MQTT) and the broker
class MqttLink:
    """One broker connection, in paho's own thread; every callback is handed to the asyncio loop.
    home  = our own broker on this laptop (also carries the operator's commands, the status and the benchmark)
    relay = a broker on the internet that both networks reach. It only sees sealed messages under a random topic."""

    def __init__(self, name, host, port, user, password, prefix, tls=False, ca=None):
        self.name, self.host, self.port, self.user, self.prefix = name, host, port, user, prefix
        self.connected, self.complained = False, False
        self.puback_wait = {}      # MQTT message id -> text we published to B, until the broker's PUBACK
        c = self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, clean_session=True,
                                      client_id="gateway" if name == "home" else "g" + secrets.token_hex(8))
        if user:
            c.username_pw_set(user, password)
        if tls:
            c.tls_set(ca_certs=ca or None)      # None = the certificate authorities this PC trusts
        if name == "home":
            # Last will: if this program disappears (window closed, crash), the broker replaces the retained status
            # with this "offline" message, so an operator never takes the last status of a dead gateway for a live one.
            c.will_set(T_STATUS, json.dumps({"gateway": "offline", "why": "last will: the gateway's connection to the broker broke"}),
                       qos=1, retain=True)
        later = lambda f, *a: loop.call_soon_threadsafe(f, *a)
        c.on_connect = lambda c, u, f, rc, p: later(self.on_connect, rc)
        c.on_connect_fail = lambda c, u: later(self.on_connect_fail)
        c.on_disconnect = lambda c, u, f, rc, p: later(self.on_disconnect, rc)
        c.on_message = lambda c, u, m: later(on_mqtt_message, self, m.topic, m.payload, time.perf_counter())
        c.on_publish = lambda c, u, mid, rc, p: later(self.on_puback, mid)
        c.on_socket_open = lambda c, u, s: s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # as in broker.py
        c.reconnect_delay_set(1, 5)
        c.connect_async(host, port, keepalive=10)
        c.loop_start()

    def on_connect(self, rc):
        if rc.is_failure:
            log(f"the {self.name} broker refused the gateway's login ({rc}): check "
                + ("MCT431_MQTT_USER/PASS and mqtt_users.json" if self.name == "home" else "keys/networks.json"))
            return
        self.connected, self.complained = True, False
        topics = [(f"{self.prefix}/b/evt", 1), (f"{self.prefix}/b/hb", 0), (f"{self.prefix}/b/state", 1)]
        if self.name == "home":
            topics += [(T_BENCH_RESP, 1), (T_OP_CMD, 1)]
        for topic, qos in topics:
            self.client.subscribe(topic, qos)
        log(f"MQTT {self.name} broker connected ({self.host}:{self.port}, user {self.user or '-'})")

    def on_connect_fail(self):
        if not self.complained:
            log(f"MQTT {self.name} broker {self.host}:{self.port} cannot be reached; trying again")
            self.complained = True

    def on_disconnect(self, rc):
        if self.connected:
            log(f"MQTT {self.name} broker connection lost ({rc}); reconnecting")
        self.connected = False
        self.puback_wait.clear()

    def on_puback(self, mid):
        """The broker accepted one of our QoS 1 publishes to B: delivery to the broker. B's own RCVD follows: delivery to B."""
        text = self.puback_wait.pop(mid, None)
        if text and text.split()[0] in ("CONFIG", "JOB"):
            log(f"[{text}] 1-DELIVERY: the broker accepted the publish (PUBACK)", show=False)

    def publish_sealed(self, leaf, data, qos):
        return self.client.publish(f"{self.prefix}/{leaf}", channel.seal(leaf, data), qos=qos).mid


def mqtt_start():
    links["home"] = MqttLink("home", MQTT_HOST, MQTT_PORT, MQTT_USER, MQTT_PASS, "mct431")
    with open(os.path.join("keys", "networks.json"), encoding="utf-8") as f:
        relay = json.load(f)["relay"]
    if relay["host"]:
        links["relay"] = MqttLink("relay", relay["host"], relay["port"], relay["user"], relay["password"], site, True,
                                  relay.get("ca"))


def b_link():
    """The link ESP32 B connected on last."""
    return links[b_state.get("via", "home")]


def on_mqtt_message(link_, topic, payload, t):
    leaf = topic[len(link_.prefix) + 1:]
    if leaf in ("b/evt", "b/hb", "b/state"):
        try:   # a state may be older than the last one (kept by the broker, or a last will): its session number orders it
            text = channel.open(leaf, payload, fresh=leaf != "b/state").decode("ascii", "backslashreplace")
        except ValueError as e:
            security["refused"] += 1
            log(f"SECURITY: a message on {leaf} ({link_.name}) was REFUSED: {e}")
            return
        security["opened"] += 1
        if leaf == "b/state":
            on_b_state(text, link_.name)
            return
        if leaf == "b/evt":
            log(f"MQTT RX {text!r}  [{len(payload)} bytes, sealed]", show=False)
        on_message("B", text)
    elif link_.name != "home":
        return
    elif topic == T_BENCH_RESP:
        last_seen["B"] = time.monotonic()
        if link.bench_mqtt_handler:
            link.bench_mqtt_handler(payload, t)
    elif topic == T_OP_CMD:
        on_operator_mqtt(payload)


def on_b_state(text, via):
    """ESP32 B publishes 'online s=... fw=... ip=... tcp=6000 ...' (retained) when it connects and 'sleeping s=...
    reason=sensor' before it sleeps; the broker publishes B's last will 'offline s=...' if B disappears without saying
    goodbye. s is the number of B's connection: news about an older connection than the current one is ignored."""
    global b_state
    kind, *words = text.split()
    new = {k: int(v) if v.isdigit() else v for k, v in (w.split("=", 1) for w in words)}
    if new["s"] < b_state.get("s", 0):
        return
    was, b_state = b_state, {**b_state, **new, "online": kind == "online", "asleep": kind == "sleeping"}
    if kind == "sleeping":
        log(f"ESP32 B goes into DEEP SLEEP: {new['reason']} failure. It wakes by itself when the sensor is good again")
    elif kind != "online":
        if was["online"]:
            log("ESP32 B OFFLINE (MQTT last will). If its network is gone it sleeps, and looks for one of its networks "
                "after 2, 5, 10, 20, 30, 30 ... s")
    else:
        b_state["via"] = via
        woke = {"sensor": " after a deep sleep (the sensor is good again)",
                "network": f" after {new['naps']} deep sleep(s), {new['slept']} s in all, without a network"}
        log(f"ESP32 B online at {new['ip']} ({via} network, firmware {new['fw']}){woke.get(new['woke'], '')}")
        on_ota_restart()


def send_b(text):
    b = b_link()
    if not b.connected:
        log(f"cannot send {text!r}: the gateway is not connected to the {b.name} broker")
        return
    b.puback_wait[b.publish_sealed("b/cmd", text, 1)] = text
    log(f"MQTT TX {text!r}  [sealed, {b.name}]", show=False)


def online(device):
    return not offline_reason(device)


def offline_reason(device):
    """Why this station cannot work now ("" = it can)."""
    limit = OFFLINE_AFTER if power[device] == "active" else QUIET_AFTER
    if device == "A":
        if ser is None:
            return "ESP32 A is offline: its serial port is gone (USB cable unplugged?)"
    else:
        b = b_link()
        if not b.connected:
            return f"ESP32 B is unreachable: the gateway lost the {b.name} MQTT broker"
        if b_state.get("asleep"):
            return "ESP32 B is in deep sleep: its inspection sensor failed. It wakes when the sensor is good again"
        if not b_state["online"]:
            return "ESP32 B is offline: its MQTT connection is gone (last will received)"
        if b.name == "relay":
            limit += RELAY_EXTRA
    if time.monotonic() - last_seen[device] >= limit:
        return f"ESP32 {device} is offline: nothing received for {limit:.0f} s"
    if power[device] == "sensor":
        return f"ESP32 {device} is asleep: its production sensor failed. It continues when the sensor is good again"
    return ""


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
        if not links["home"].connected:
            return False
        return links["home"].client.publish(topic, payload, qos=qos).rc == mqtt.MQTT_ERR_SUCCESS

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
    extra = RELAY_EXTRA if device == "B" and b_link().name == "relay" else 0
    try:
        for attempt in range(1, MAX_TRIES + 1):
            if attempt > 1:
                log(f"[{text}] retry {attempt}/{MAX_TRIES}")
            send_serial(text) if device == "A" else send_b(text)
            try:
                await asyncio.wait_for(p.accepted.wait(), REPLY_TIMEOUT + extra)
                if p.rejected:
                    raise RuntimeError(f"ESP32 {device} rejected '{text}': {p.rejected}")
                await asyncio.wait_for(p.done.wait(), done_timeout + extra)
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
            on_heartbeat(device, words[1:])
            return
        msg_id = int(words[1])
        if words[0] == "PART" and device == "A":
            on_part(msg_id)
        elif words[0] in ("RCVD", "OK", "BAD", "DONE"):
            on_reply(device, words[0], msg_id, " ".join(words[2:]))
        elif words[0] in ("NEED", "FLASHED") and device == "B":
            on_ota(words[0], msg_id, words[2:])
        else:
            log(f"unknown message from ESP32 {device} ignored: {text!r}")
    except (IndexError, ValueError):
        log(f"malformed message from ESP32 {device} ignored: {text!r}")


def on_heartbeat(device, words):
    """'HB active', 'HB idle -51' ...: the station is alive, how it saves power, and (B) its Wi-Fi signal."""
    global rssi
    now = words[0] if words else "active"
    if now != power[device]:
        power[device] = now
        log(f"ESP32 {device} " + {"active": "is fully awake", "idle": "is in IDLE mode (no work): it saves power and reports every 4 s",
                                  "sensor": "is ASLEEP: its sensor failed"}.get(now, now))
    if len(words) > 1:
        rssi = int(words[1])


def on_reply(device, kind, msg_id, extra):
    p = pending.get((device, msg_id))   # the same operator cmd_id can be pending on A and on B
    if p is None and kind == "BAD" and ota_active() and msg_id == ota["id"]:
        end_ota("failed", f"ESP32 B refused it: {extra}")
        return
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


# ---------------------------------------------------------------- wireless update of ESP32 B (OTA)
FIRMWARE_TAG = re.compile(rb"MCT431-FW:B:(\d+\.\d+\.\d+)\0")   # in every program for ESP32 B (station_b.ino)
firmware_seen = {}    # (name, size, time) -> version, so a file is read only once


def firmware_files():
    """The programs in firmware/ that are really for ESP32 B, newest file first."""
    found = []
    os.makedirs("firmware", exist_ok=True)
    for e in os.scandir("firmware"):
        if e.name.endswith(".bin"):
            s = e.stat()
            key = (e.name, s.st_size, s.st_mtime)
            if key not in firmware_seen:
                with open(e.path, "rb") as f:
                    tag = FIRMWARE_TAG.search(f.read())
                firmware_seen[key] = tag and tag[1].decode()
            if firmware_seen[key]:
                found.append({"file": e.name, "version": firmware_seen[key], "size": s.st_size, "time": s.st_mtime})
    return sorted(found, key=lambda f: -f["time"])


def ota_active():
    return bool(ota and ota["state"] in ("sending", "restarting"))


def end_ota(how, message):
    ota.update(state=how, message=message)
    log(f"UPDATE {ota['version']} {how.upper()}: {message}")


async def op_ota(p):
    """Send firmware/<file> to ESP32 B over the encrypted link. B asks for one piece after the other (NEED id offset)."""
    global ota, ota_data
    if state != "Idle" or bench_running() or ota_active():
        raise ValueError("an update needs the line Idle, no benchmark and no other update")
    f = next((f for f in firmware_files() if f["file"] == p.get("file")), None)
    if f is None:
        raise ValueError("choose a program for ESP32 B from the firmware/ folder")
    if not online("B"):
        raise ValueError(offline_reason("B"))
    op_accepted(p)
    with open(os.path.join("firmware", f["file"]), "rb") as fp:
        ota_data = fp.read()
    ota = {"id": p["cmd_id"], "file": f["file"], "version": f["version"], "size": len(ota_data), "sent": 0,
           "state": "sending", "message": "", "from": b_state["fw"], "app": b_state["app"], "at": time.monotonic()}
    text = f"OTA {ota['id']} {len(ota_data)} {hashlib.sha256(ota_data).hexdigest()}"
    try:
        await request("B", text, ota["id"], 5)
    except RuntimeError as e:
        end_ota("failed", str(e))
        raise
    return f"sending {f['version']} to ESP32 B"


def on_ota(word, msg_id, words):
    if not ota_active() or msg_id != ota["id"]:
        return
    ota["at"] = time.monotonic()
    if word == "FLASHED":
        ota.update(state="restarting", sent=ota["size"])
        log(f"UPDATE {ota['version']}: ESP32 B has all {ota['size']} bytes, the SHA-256 is right. It restarts into it now")
        return
    offset = int(words[0])
    ota["sent"] = offset
    if b_link().connected:
        b_link().publish_sealed("b/ota", offset.to_bytes(4, "big") + ota_data[offset:offset + OTA_PIECE], 0)


def on_ota_restart():
    """ESP32 B is online again. It runs the new program (now from its other flash slot), or it went back to the old one."""
    if not ota_active() or ota["state"] == "sending":   # sending: after a short network loss B goes on asking for pieces
        return
    if b_state["app"] != ota["app"]:
        end_ota("done", f"ESP32 B runs {b_state['fw']} now (before: {ota['from']})")
    else:
        end_ota("failed", f"the new program did not reach the gateway, so ESP32 B went back to {b_state['fw']}")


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
        verdicts.append({"id": part_id, "verdict": verdict, "ms": round(time_ms)})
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
    if ota_active():
        raise ValueError("wait until ESP32 B has its new program")
    target, capacity, cycle_ms = int(p["target"]), int(p["capacity"]), int(p["cycle_ms"])
    n, k, inspect_ms = int(p["N"]), int(p["K"]), int(p["inspect_ms"])
    if not (1 <= target <= 1000 and 1 <= capacity <= 100 and 50 <= cycle_ms <= 60000):
        raise ValueError("need target 1-1000, capacity 1-100, cycle time 50-60000 ms")
    for device in "AB":
        if not online(device):
            raise ValueError(offline_reason(device))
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
    if state != "Idle" or bench_running():
        raise ValueError("the mode can only change while Idle and no benchmark is running")
    op_accepted(p)
    mode = new
    log(f"MODE: {mode}")
    return f"{mode} mode"


def bench_running():
    return bool(bench_task and not bench_task.done())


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
    if bench_running() or ota_active():
        raise ValueError("a benchmark or an update is already running")
    protocols = as_list(p.get("protocols"), bench.PROTOCOLS)
    sizes = as_list(p.get("sizes"), bench.BENCH_SIZES, int)
    rates = as_list(p.get("rates"), bench.RATES, int)
    faults = as_list(p.get("faults", "none"), bench.FAULTS)
    reps = int(p.get("reps", bench.REPETITIONS))
    messages = int(p.get("messages", bench.MESSAGES))
    if not (1 <= reps <= 10 and 10 <= messages <= 5000):
        raise ValueError("need repetitions 1-10 and 10-5000 messages per run")
    if "serial" in protocols and not online("A"):
        raise ValueError(offline_reason("A") + " (needed for the serial benchmark)")
    if any(x != "serial" for x in protocols):
        if not online("B"):
            raise ValueError(offline_reason("B"))
        if b_link().name != "home":
            raise ValueError("ESP32 B is on another network: only the serial benchmark can run")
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
    if not bench_running():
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
        try:      # wake the station; B also opens its TCP, UDP and Modbus test ports
            n = new_ids()
            await (request("A", f"WAKE {n}", n, 1) if protocol == "serial" else request("B", f"BENCH {n} 1", n, 1))
            s = await bench.run_one(link, protocol, size, rate, rep, fault, messages, out_dir=bench_dir,
                                    stop=bench_stop, on_progress=set_progress)
        except (ConnectionError, OSError, ValueError, RuntimeError) as e:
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
    if any(r[0] != "serial" for r in runs):
        try:
            n = new_ids()
            await request("B", f"BENCH {n} 0", n, 1)
        except RuntimeError as e:
            log(f"ESP32 B did not confirm that its test ports are closed: {e}")
    set_progress(None)
    bench_batch.update(finished=time.strftime("%H:%M:%S"), stopped=bench_stop.is_set())
    log("BENCHMARK stopped by the operator" if bench_stop.is_set() else "BENCHMARK finished")


HANDLERS = {"start": op_start, "pause": op_pause, "resume": op_resume, "stop": op_stop, "mode": op_mode,
            "bench_start": op_bench_start, "bench_stop": op_bench_stop, "ota": op_ota}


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
    if links["home"].connected:
        links["home"].client.publish(T_OP_REPLY, json.dumps({"cmd_id": cmd_id, "ok": False, "rejected": kind, "message": why}), qos=1)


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
    if links["home"].connected:
        links["home"].client.publish(T_OP_REPLY, json.dumps({"cmd_id": msg["cmd_id"], **answer}), qos=1)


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
    return web.json_response(dict(bench_batch, dir=bench_dir, sim=bench_dir != bench.OUT_DIR))


async def get_history(request):
    """GET /history: the last 10 minutes for the trend charts, one sample per second."""
    return web.json_response(list(history))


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
    running = bench_running()
    now = time.monotonic()
    faults = [{"batch": f["batch"], "reason": f["reason"], "start": f["start"], "end": f["end"], "how": f["how"],
               "duration_s": round((f["t_end"] or now) - f["t0"], 1)} for f in fault_history]   # open fault: so far
    return {"gateway": "online", "time": time.strftime("%H:%M:%S"),   # gateway clock, shown to the operator
            "t": round(time.time()), "mode": mode, "state": state, "fault": fault_reason, "faults": faults, "A": online("A"), "B": online("B"),
            "hotspot": hotspot, "mqtt": links["home"].connected, "b_ip": b_state.get("ip"), "batch": info,
            "why": {d: offline_reason(d) for d in "AB"}, "power": {"A": power["A"], "B": "sensor" if b_state.get("asleep") else power["B"]},
            "rssi": rssi, "link": {"via": b_link().name, "relay": links["relay"].connected if "relay" in links else None},
            "b": {k: b_state.get(k) for k in ("fw", "woke", "naps", "slept")}, "security": security, "verdicts": list(verdicts),
            "ota": ota and {k: v for k, v in ota.items() if k not in ("id", "at", "app")}, "firmware": firmware_files(),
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
                log(f"laptop mobile hotspot is OFF (no address {HOTSPOT_IP}): "
                    + ("ESP32 B can only be reached through the relay" if "relay" in links else
                       "ESP32 B cannot connect. Turn it on in Settings > Network & internet > Mobile hotspot"))
        for device in "AB":
            if not online(device):
                go_fault(offline_reason(device))
        check_recovery()
        if ota_active():
            quiet = time.monotonic() - ota["at"]
            if ota["state"] == "sending" and quiet > OTA_SILENT:
                end_ota("failed", "ESP32 B stopped asking for it. It still runs the old program")
            elif ota["state"] == "restarting" and quiet > OTA_RESTART:
                end_ota("failed", "ESP32 B did not come back after its restart")
        if tick % 2 == 0:
            b = batch
            history.append({"t": round(time.time()), "queue": len(queue), "cap": b["capacity"] if b else None, "state": state, "made": len(b["queued_at"]) if b else None,
                            "inspected": b["accepted"] + b["rejected"] if b else None,
                            "rssi": rssi if online("B") else None})
        status = json.dumps(make_status())
        for ws in list(clients):
            try:
                await ws.send_str(status)
            except Exception:
                clients.discard(ws)
        if tick % 2 == 0 and links["home"].connected:
            links["home"].client.publish(T_STATUS, status, qos=0, retain=True)


async def main():
    global log_file, csv_file, loop, bench_dir, channel, site
    if len(sys.argv) < 2:
        print(__doc__)
        print("Serial ports on this PC:", ", ".join(p.device for p in serial.tools.list_ports.comports()) or "none")
        return
    port = sys.argv[1]
    if port.startswith("socket://"):
        bench_dir = "bench_results_sim"
        print(f"simulator mode: benchmark results go to bench_results_sim/ (the boards' results go to {bench.OUT_DIR}/)")
    sys.stdout.reconfigure(errors="replace")
    os.chdir(os.path.dirname(os.path.abspath(__file__)))   # logs/, next_id.txt, keys live next to this file
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.winmm.timeBeginPeriod(1)              # 1 ms timer: the benchmark schedule stays accurate
    try:
        with open(os.path.join("keys", "link.json")) as f:
            keys = json.load(f)
    except OSError:
        sys.exit("no keys/link.json: run make_keys.py first")
    channel, site = Channel(keys["secret"], "gw"), keys["site"]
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
    app.router.add_get("/history", get_history)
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
