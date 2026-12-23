"""
OPTIONAL - pretends to be the two ESP32 boards (V1.5), so the gateway can be tried on one PC.

    python broker.py           (first, in its own window: the MQTT broker)
    python simulator.py        both stations
    python simulator.py A      only the production station (ESP32 A)
    python simulator.py B      only the inspection station (ESP32 B)

then, in another window:       python gateway.py socket://localhost:7000

Station A: instead of a USB cable it offers TCP port 7000. pyserial's "socket://" port makes it look like
           a serial port to the gateway; the bytes are the same SLIP + ATR frames as on the cable.
           It answers production commands (like station_a.ino) and benchmark records (test_id != 0).
Station B: like station_b.ino: a TLS connection to the broker as user espb, sealed production messages (secure.py),
           the relay when the home network is "out of range", deep sleep, idle mode, wireless update, and the
           benchmark servers TCP 6000, UDP 6001, Modbus TCP 5020 (open only during a benchmark).

Make things go wrong: create an empty file with one of these names next to simulator.py, delete it to repair it.
    sensor_a.flag   ESP32 A's sensor is broken          sensor_b.flag   ESP32 B's sensor is broken
    no_home.flag    the home network is out of range    bad_update.flag the new program cannot reach the gateway
"""
import asyncio
import hashlib
import json
import os
import re
import struct
import sys
import time

import paho.mqtt.client as mqtt

import modbus
from atr import BenchReceiver, SlipDecoder, make_atr, parse_atr, slip_encode
from secure import Channel

OFFSET = int(os.environ.get("MCT431_PORT_OFFSET", 0))   # the automatic tests move every port (see broker.py)
MQTT_HOST, MQTT_PORT, MQTT_USER, MQTT_PASS = "127.0.0.1", 8883 + OFFSET, "espb", "espb-pass"
A_PORT, TCP_BENCH, UDP_BENCH, MODBUS_PORT = 7000 + OFFSET, 6000 + OFFSET, 6001 + OFFSET, 5020 + OFFSET
IDLE_AFTER = float(os.environ.get("MCT431_IDLE_S", 60))   # as IDLE_AFTER_MS in the sketches
NET_GRACE, NAPS, PIECE = 5.0, (2, 5, 10, 20, 30), 4096    # the board waits 20 s before the first nap


def load_keys(name):
    with open(os.path.join("keys", name), encoding="utf-8") as f:
        return json.load(f)


def flag(name):
    return os.path.exists(name + ".flag")


class StationA:
    """Same variables and logic as station_a.ino."""
    RETRY = 0.3
    FULL_RETRY = 0.1
    MAX_TRIES = 5

    def __init__(self, writer):
        self.writer, self.seq = writer, 0
        self.running, self.next_part, self.last_part, self.cycle = False, 1, 0, 1.0
        self.held, self.tries, self.made_at, self.sent_at, self.wait, self.last_cmd = 0, 0, 0.0, 0.0, self.RETRY, 0
        self.bench = BenchReceiver()
        self.sensor_bad, self.work_at = False, time.monotonic()

    def send(self, text):
        self.writer.write(slip_encode(make_atr(0, self.seq, text)))
        self.seq += 1

    def send_part(self):
        self.send(f"PART {self.held}")
        self.sent_at, self.wait = time.monotonic(), self.RETRY
        self.tries += 1

    def handle_frame(self, frame):
        if len(frame) >= 2 and frame[:2] != b"\0\0":      # benchmark record: check it and answer its status
            self.work_at = time.monotonic()
            reply = self.bench.check(frame)
            if reply:
                self.writer.write(slip_encode(reply))
            return
        try:
            self.handle(parse_atr(frame)[2].decode())
        except (ValueError, IndexError):
            pass                                          # damaged or malformed frame: drop it

    def handle(self, text):                      # = handleText()
        word, msg_id, *args = text.split()
        msg_id, args = int(msg_id), [int(a) for a in args]
        if word == "OK":
            if msg_id == self.held:
                self.held = 0
            return
        if word == "FULL":
            if msg_id == self.held:
                self.tries, self.sent_at, self.wait = 0, time.monotonic(), self.FULL_RETRY
            return
        if word == "BAD":
            if msg_id == self.held:
                self.held, self.running = 0, False
            return
        self.work_at = time.monotonic()
        self.send(f"RCVD {msg_id}")
        if self.sensor_bad and word in ("START", "RESUME"):
            self.send(f"BAD {msg_id}")
            return
        if msg_id == self.last_cmd:
            self.send(f"OK {msg_id}")
            self.send(f"DONE {msg_id}")
            return
        if word == "START" and len(args) == 3 and args[1] >= 1 and args[2] >= 10:
            self.send(f"OK {msg_id}")
            self.next_part, self.last_part, self.cycle = args[0], args[0] + args[1] - 1, args[2] / 1000
            self.held, self.running, self.made_at = 0, True, time.monotonic()
        elif word == "PAUSE":
            self.send(f"OK {msg_id}")
            self.running = False
        elif word == "RESUME":
            self.send(f"OK {msg_id}")
            self.running = True
        elif word == "STOP":
            self.send(f"OK {msg_id}")
            self.running, self.held, self.next_part = False, 0, self.last_part + 1
        elif word == "WAKE":
            self.send(f"OK {msg_id}")
        else:
            self.send(f"BAD {msg_id}")
            return
        self.last_cmd = msg_id
        self.send(f"DONE {msg_id}")
        print(f"A: {text}")

    def tick(self):                              # = loop()
        now = time.monotonic()
        if flag("sensor_a") != self.sensor_bad:
            self.sensor_bad, self.work_at = not self.sensor_bad, now
            print("A: the sensor " + ("FAILED: production stops, light sleep" if self.sensor_bad else "is good again"))
            if self.sensor_bad:
                self.running, self.held = False, 0
        if self.held or (self.running and self.next_part <= self.last_part):
            self.work_at = now
        if self.held == 0 and self.running and self.next_part <= self.last_part and now - self.made_at >= self.cycle:
            self.held, self.next_part, self.made_at, self.tries = self.next_part, self.next_part + 1, now, 0
            print(f"A: made part {self.held}")
            self.send_part()
        elif self.held and now - self.sent_at >= self.wait:
            if self.tries >= self.MAX_TRIES:
                self.held, self.running = 0, False
            else:
                self.send_part()


    def mode(self):
        return "sensor" if self.sensor_bad else "idle" if time.monotonic() - self.work_at >= IDLE_AFTER else "active"


async def run_station_a(reader, writer):
    """Runs while the gateway has the 'serial port' open."""
    print("A: gateway opened the port")
    a, decoder, heartbeat_at, was = StationA(writer), SlipDecoder(), 0.0, "active"
    while True:
        try:
            data = await asyncio.wait_for(reader.read(4096), 0.005)
            if not data:
                break                            # the gateway closed the port
        except asyncio.TimeoutError:
            data = b""
        except ConnectionError:
            break
        for frame in decoder.feed(data):
            a.handle_frame(frame)
        a.tick()
        now = a.mode()
        if time.monotonic() - heartbeat_at >= (1 if now == "active" else 4) or now != was:
            a.send(f"HB {now}")
            was = now
            heartbeat_at = time.monotonic()
    print("A: gateway closed the port")


class StationB:
    """Same variables and logic as station_b.ino (production over MQTT, benchmark servers)."""

    def __init__(self, loop):
        self.loop = loop
        self.N = self.K = self.inspect_ms = self.last_cmd = 0
        self.job, self.job_started = 0, 0.0
        self.history = {}                        # part id -> verdict of finished jobs
        self.bench = BenchReceiver()
        self.registers = modbus.RegisterServer(self.bench_check_for_modbus)
        self.mq = None
        self.servers = []
        self.conns = set()
        self.dropped_until = 0.0
        keys = load_keys("link.json")
        self.channel, self.site = Channel(keys["secret"], "b"), keys["site"]
        self.relay = load_keys("networks.json")["relay"]
        self.connected, self.asleep, self.bench_open = False, False, False
        self.work_at = self.lost_at = time.monotonic()
        self.idle, self.woke, self.naps, self.slept = False, "none", 0, 0
        self.fw, self.app = "1.5.0", 0           # program version and the flash slot it runs from
        self.ota = None                          # update being received: id, size, sha, data, asked (time), tries

    # ---------------------------------------------------------------- MQTT
    def network(self):
        """Which network is in range: home first, else the other one (if a relay is configured), else None."""
        return "home" if not flag("no_home") else "relay" if self.relay["host"] else None

    def mqtt_connect(self):
        net = self.network()
        home = net == "home"
        self.prefix = "mct431" if home else self.site
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="espb" if home else "", clean_session=True)
        user, password = (MQTT_USER, MQTT_PASS) if home else (self.relay["user"], self.relay["password"])
        if user:
            c.username_pw_set(user, password)
        c.tls_set(ca_certs=os.path.join("keys", "ca.crt") if home else self.relay.get("ca") or None)
        self.session = time.time_ns() // 1000    # every connection has a higher number (as in station_b.ino)
        c.will_set(f"{self.prefix}/b/state", self.channel.seal("b/state", f"offline s={self.session}"), qos=1, retain=True)
        c.on_connect = lambda cl, u, f, rc, p: self.loop.call_soon_threadsafe(self.on_connect, cl, rc)
        c.on_disconnect = lambda cl, u, f, rc, p: self.loop.call_soon_threadsafe(self.on_disconnect, cl)
        c.on_message = lambda cl, u, m: self.loop.call_soon_threadsafe(self.on_mqtt, m.topic, m.payload, m.qos)
        c.reconnect_delay_set(1, 2)
        c.connect_async(*((MQTT_HOST, MQTT_PORT) if home else (self.relay["host"], self.relay["port"])), keepalive=5)
        c.loop_start()
        self.mq, self.net = c, net

    def mqtt_leave(self, abrupt):
        """Goodbye (clean) or an abrupt loss, after which the broker publishes our last will."""
        old, self.mq, self.connected = self.mq, None, False
        if old is None:
            return
        if abrupt:
            old.loop_stop()
            try:
                old.socket().close()
            except (AttributeError, OSError):
                pass
        else:
            old.disconnect()
            old.loop_stop()

    def publish(self, leaf, text, qos, retain=False):
        return self.mq.publish(f"{self.prefix}/{leaf}", self.channel.seal(leaf, text), qos=qos, retain=retain)

    def on_connect(self, client, rc):
        if client is not self.mq:
            return
        if rc.is_failure:
            print(f"B: MQTT login refused ({rc})")
            return
        self.connected = True
        for leaf, qos in (("b/cmd", 1), ("b/ota", 0), ("bench/req", 1)):
            self.mq.subscribe(f"{self.prefix}/{leaf}", qos)
        self.publish("b/state", f"online s={self.session} fw={self.fw} app=app{self.app} net={int(self.net != 'home')} "
                     f"ip=127.0.0.1 tcp={TCP_BENCH} udp={UDP_BENCH} modbus={MODBUS_PORT} woke={self.woke} "
                     f"naps={self.naps} slept={self.slept}", 1, True)
        self.woke, self.naps, self.slept, self.work_at = "none", 0, 0, time.monotonic()
        self.heartbeat()
        print(f"B: connected to the MQTT broker ({self.net}, TLS)")

    def on_disconnect(self, client):
        if client is self.mq:
            self.connected, self.lost_at = False, time.monotonic()

    def on_mqtt(self, topic, payload, qos):
        if time.monotonic() < self.dropped_until or self.mq is None:
            return
        leaf = topic[len(self.prefix) + 1:]
        if leaf == "bench/req":
            self.work_at = time.monotonic()
            reply = self.bench.check(payload)
            if reply:
                self.mq.publish("mct431/bench/resp", reply, qos=qos)
            return
        try:
            data = self.channel.open(leaf, payload)
        except ValueError as e:
            print(f"B: REFUSED a message on {leaf}: {e}")
            return
        if leaf == "b/ota":
            self.ota_piece(data)
            return
        try:
            self.handle(data.decode())
        except (ValueError, IndexError, UnicodeDecodeError):
            pass                                 # malformed message: ignore it

    def send(self, text):
        if self.mq and time.monotonic() >= self.dropped_until:
            self.publish("b/evt", text, 1)

    def heartbeat(self):
        if self.mq and self.connected and time.monotonic() >= self.dropped_until:
            self.publish("b/hb", f"HB {'idle' if self.idle else 'active'} -50", 0)

    # ---------------------------------------------------------------- sleep and wireless update
    async def sleep_until_sensor_good(self):
        self.asleep = True
        print("B: DEEP SLEEP, the sensor failed")
        if self.connected:
            self.publish("b/state", f"sleeping s={self.session} reason=sensor", 1, True).wait_for_publish(1.5)
        self.mqtt_leave(abrupt=False)
        self.job, self.ota = 0, None             # a part in progress gets no verdict: the gateway sends it again
        while flag("sensor_b"):
            await asyncio.sleep(0.1)
        await self.wake("sensor")

    async def sleep_without_network(self):
        self.asleep, self.job, self.ota = True, 0, None
        self.mqtt_leave(abrupt=True)
        while True:
            nap = NAPS[min(self.naps, len(NAPS) - 1)]
            self.naps, self.slept = self.naps + 1, self.slept + nap
            print(f"B: DEEP SLEEP, no network, next look in {nap} s")
            await asyncio.sleep(nap)
            if self.network():
                break
        await self.wake("network")

    async def wake(self, reason):
        print(f"B: awake ({reason})")
        self.woke, self.asleep, self.idle, self.bench_open = reason, False, False, False
        self.work_at = self.lost_at = time.monotonic()
        self.mqtt_connect()

    def ota_ask(self):
        self.ota["asked"] = time.monotonic()
        self.send(f"NEED {self.ota['id']} {len(self.ota['data'])}")

    def ota_piece(self, data):
        if not self.ota or int.from_bytes(data[:4], "big") != len(self.ota["data"]):
            return
        o = self.ota
        self.work_at = time.monotonic()
        o["data"] += data[4:]
        o["tries"] = 0
        if len(o["data"]) < o["size"]:
            self.ota_ask()
            return
        self.ota = None
        if hashlib.sha256(o["data"]).hexdigest() != o["sha"]:
            self.send(f"BAD {o['id']} sha256 does not match")
            return
        self.send(f"FLASHED {o['id']}")
        asyncio.ensure_future(self.restart_into(re.search(rb"MCT431-FW:B:([\d.]+)\0", o["data"])[1].decode()))

    async def restart_into(self, version):
        old, self.asleep = self.fw, True
        await asyncio.sleep(0.8)
        self.mqtt_leave(abrupt=False)
        await asyncio.sleep(1)
        if flag("bad_update"):
            print(f"B: program {version} did not reach the gateway: back to {old}")
        else:
            self.fw, self.app = version, 1 - self.app
            print(f"B: running program {version}")
        self.history, self.N = {}, 0             # a restart, not a deep sleep: the memory is gone
        await self.wake("none")

    # ---------------------------------------------------------------- production (same as Milestone 1)
    def handle(self, text):                      # = handleText()
        word, msg_id, *args = text.split()
        msg_id = int(msg_id)
        self.work_at = time.monotonic()
        self.idle = False
        self.send(f"RCVD {msg_id}")
        if word == "CONFIG":
            values = [int(a) for a in args]
            if msg_id == self.last_cmd:
                self.send(f"OK {msg_id}")
                self.send(f"DONE {msg_id}")
            elif len(values) != 3:
                self.send(f"BAD {msg_id} need N K inspect_ms")
            elif not 1 <= values[0] <= 10000:
                self.send(f"BAD {msg_id} N must be 1..10000")
            elif not 0 <= values[1] <= 10000:
                self.send(f"BAD {msg_id} K must be 0..10000")
            elif not 0 <= values[2] <= 60000:
                self.send(f"BAD {msg_id} inspect_ms must be 0..60000")
            else:
                self.send(f"OK {msg_id}")
                self.N, self.K, self.inspect_ms = values   # history kept, like station_b.ino
                self.last_cmd = msg_id
                self.send(f"DONE {msg_id}")
                print(f"B: rule set, N={self.N} K={self.K} inspection {self.inspect_ms} ms")
        elif word == "JOB":
            if msg_id in self.history:
                self.send(f"OK {msg_id}")
                self.send(f"DONE {msg_id} {self.history[msg_id]}")
            elif msg_id == self.job:
                self.send(f"OK {msg_id}")
            elif self.N == 0:
                self.send(f"BAD {msg_id} not configured")
            elif self.job:
                self.send(f"BAD {msg_id} busy")
            else:
                self.send(f"OK {msg_id}")
                self.job, self.job_started = msg_id, time.monotonic()
        elif word == "BENCH":
            self.send(f"OK {msg_id}")
            self.send(f"DONE {msg_id}")
            self.bench_open = args == ["1"]
        elif word == "OTA":
            self.send(f"OK {msg_id}")
            self.send(f"DONE {msg_id}")
            if not self.ota:
                self.ota = {"id": msg_id, "size": int(args[0]), "sha": args[1], "data": b"", "tries": 0}
                self.ota_ask()
        elif word == "DROP":                      # benchmark: lose the network for a while (like a Wi-Fi drop)
            self.send(f"OK {msg_id}")
            self.send(f"DONE {msg_id}")
            self.loop.call_later(0.05, lambda: asyncio.ensure_future(self.drop(int(args[0]) / 1000)))
        else:
            self.send(f"BAD {msg_id} unknown command")

    def tick(self):                              # = loop()
        if self.job and time.monotonic() - self.job_started >= self.inspect_ms / 1000:
            verdict = "FAIL" if (self.job + self.K) % self.N == 0 else "PASS"
            self.history[self.job] = verdict
            self.send(f"DONE {self.job} {verdict}")
            print(f"B: part {self.job} -> {verdict}")
            self.job, self.work_at = 0, time.monotonic()
        now = time.monotonic()
        if self.asleep:
            return
        if self.ota and now - self.ota["asked"] > 1.5:
            self.ota["tries"] += 1
            if self.ota["tries"] > 15:
                self.send(f"BAD {self.ota['id']} the firmware stopped coming")
                self.ota = None
            else:
                self.ota_ask()
        if flag("sensor_b"):
            self.asleep = True
            asyncio.ensure_future(self.sleep_until_sensor_good())
        elif self.connected and self.net == "home" and flag("no_home"):     # the home network just disappeared
            self.mqtt_leave(abrupt=True)
            self.lost_at = now
        elif not self.connected and now >= self.dropped_until and now - self.lost_at >= NET_GRACE and not self.job:
            self.asleep = True
            asyncio.ensure_future(self.sleep_without_network())
        elif self.connected and not self.idle and not self.bench_open and not self.ota and now - self.work_at >= IDLE_AFTER:
            self.idle = True
            print("B: IDLE, no work")
            self.heartbeat()

    # ---------------------------------------------------------------- benchmark servers
    def bench_check_for_modbus(self, frame):
        reply = self.bench.check(frame)
        if reply is None:
            return 0, 0, 2
        test_id, seq, payload = parse_atr(reply)
        return test_id, seq, payload[0]

    async def start_servers(self):
        b = self

        async def tcp_bench(reader, writer):
            if not b.bench_open:
                writer.close()
                return
            b.conns.add(writer)
            try:
                while True:
                    n = struct.unpack(">H", await reader.readexactly(2))[0]
                    reply = b.bench.check(await reader.readexactly(n))
                    if reply:
                        writer.write(struct.pack(">H", len(reply)) + reply)
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            b.conns.discard(writer)

        async def modbus_server(reader, writer):
            if not b.bench_open:
                writer.close()
                return
            b.conns.add(writer)
            try:
                while True:
                    tid, proto, length, unit = struct.unpack(">HHHB", await reader.readexactly(7))
                    reply = b.registers.handle_pdu(await reader.readexactly(length - 1))
                    writer.write(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit) + reply)
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            b.conns.discard(writer)

        class Udp(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.transport = transport

            def datagram_received(self, data, addr):
                reply = b.bench.check(data) if b.bench_open else None
                if reply:
                    self.transport.sendto(reply, addr)

        self.servers = [await asyncio.start_server(tcp_bench, "127.0.0.1", TCP_BENCH),
                        await asyncio.start_server(modbus_server, "127.0.0.1", MODBUS_PORT)]
        udp, _ = await self.loop.create_datagram_endpoint(Udp, local_addr=("127.0.0.1", UDP_BENCH))
        self.servers.append(udp)

    async def drop(self, seconds):
        """Simulated Wi-Fi drop: every connection and server disappears, then everything comes back."""
        print(f"B: network DROPPED for {seconds:.1f} s")
        self.dropped_until = self.lost_at = time.monotonic() + seconds   # B looks for a network only after the drop
        self.mqtt_leave(abrupt=True)
        for s in self.servers:
            s.close()
        for w in list(self.conns):
            w.close()
        await asyncio.sleep(seconds)
        await self.start_servers()
        self.mqtt_connect()
        print("B: network back")


async def run_station_b():
    loop = asyncio.get_running_loop()
    b = StationB(loop)
    await b.start_servers()
    if b.network():
        b.mqtt_connect()
    heartbeat_at = 0.0
    while True:
        await asyncio.sleep(0.005)
        b.tick()
        if time.monotonic() - heartbeat_at >= (4 if b.idle else 1):
            b.heartbeat()
            heartbeat_at = time.monotonic()


async def main():
    which = sys.argv[1].upper() if len(sys.argv) > 1 else "AB"
    tasks = []
    if "A" in which:
        server = await asyncio.start_server(run_station_a, "127.0.0.1", A_PORT)
        print(f"A: waiting for the gateway on socket://localhost:{A_PORT}")
        tasks.append(server.serve_forever())
    if "B" in which:
        tasks.append(run_station_b())
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("simulator stopped")
