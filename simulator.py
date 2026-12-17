"""
OPTIONAL - pretends to be the two ESP32 boards (Milestone 2), so the gateway can be tried on one PC.

    python broker.py           (first, in its own window: the MQTT broker)
    python simulator.py        both stations
    python simulator.py A      only the production station (ESP32 A)
    python simulator.py B      only the inspection station (ESP32 B)

then, in another window:       python gateway.py socket://localhost:7000

Station A: instead of a USB cable it offers TCP port 7000. pyserial's "socket://" port makes it look like
           a serial port to the gateway; the bytes are the same SLIP + ATR frames as on the cable.
           It answers production commands (like station_a.ino) and benchmark records (test_id != 0).
Station B: logs in to the MQTT broker as user espb, like station_b.ino: production messages on
           mct431/b/cmd and mct431/b/evt (QoS 1), heartbeats, a retained "online" state with a last will
           "offline", MQTT benchmark records, and benchmark servers: TCP 6000, UDP 6001, Modbus TCP 5020.
"""
import asyncio
import struct
import sys
import time

import paho.mqtt.client as mqtt

import modbus
from atr import BenchReceiver, SlipDecoder, make_atr, parse_atr, slip_encode

MQTT_HOST, MQTT_PORT, MQTT_USER, MQTT_PASS = "127.0.0.1", 1883, "espb", "espb-pass"
TCP_BENCH, UDP_BENCH, MODBUS_PORT = 6000, 6001, 5020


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

    def send(self, text):
        self.writer.write(slip_encode(make_atr(0, self.seq, text)))
        self.seq += 1

    def send_part(self):
        self.send(f"PART {self.held}")
        self.sent_at, self.wait = time.monotonic(), self.RETRY
        self.tries += 1

    def handle_frame(self, frame):
        if len(frame) >= 2 and frame[:2] != b"\0\0":      # benchmark record: check it and answer its status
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
        self.send(f"RCVD {msg_id}")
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
        else:
            self.send(f"BAD {msg_id}")
            return
        self.last_cmd = msg_id
        self.send(f"DONE {msg_id}")
        print(f"A: {text}")

    def tick(self):                              # = loop()
        now = time.monotonic()
        if self.held == 0 and self.running and self.next_part <= self.last_part and now - self.made_at >= self.cycle:
            self.held, self.next_part, self.made_at, self.tries = self.next_part, self.next_part + 1, now, 0
            print(f"A: made part {self.held}")
            self.send_part()
        elif self.held and now - self.sent_at >= self.wait:
            if self.tries >= self.MAX_TRIES:
                self.held, self.running = 0, False
            else:
                self.send_part()


async def run_station_a(reader, writer):
    """Runs while the gateway has the 'serial port' open."""
    print("A: gateway opened the port")
    a, decoder, heartbeat_at = StationA(writer), SlipDecoder(), 0.0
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
        if time.monotonic() - heartbeat_at >= 1:
            a.send("HB")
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

    # ---------------------------------------------------------------- MQTT
    def mqtt_connect(self):
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="espb", clean_session=True)
        c.username_pw_set(MQTT_USER, MQTT_PASS)
        c.will_set("mct431/b/state", "offline", qos=1, retain=True)
        c.on_connect = lambda cl, u, f, rc, p: self.loop.call_soon_threadsafe(self.on_connect, rc)
        c.on_message = lambda cl, u, m: self.loop.call_soon_threadsafe(self.on_mqtt, m.topic, m.payload, m.qos)
        c.reconnect_delay_set(1, 2)
        c.connect_async(MQTT_HOST, MQTT_PORT, keepalive=5)
        c.loop_start()
        self.mq = c

    def on_connect(self, rc):
        if rc.is_failure:
            print(f"B: MQTT login refused ({rc})")
            return
        self.mq.subscribe("mct431/b/cmd", 1)
        self.mq.subscribe("mct431/bench/req", 1)
        self.mq.publish("mct431/b/state", f"online ip=127.0.0.1 tcp={TCP_BENCH} udp={UDP_BENCH} modbus={MODBUS_PORT}",
                        qos=1, retain=True)
        print("B: connected to the MQTT broker")

    def on_mqtt(self, topic, payload, qos):
        if time.monotonic() < self.dropped_until:
            return
        if topic == "mct431/bench/req":
            reply = self.bench.check(payload)
            if reply:
                self.mq.publish("mct431/bench/resp", reply, qos=qos)
        else:
            try:
                self.handle(payload.decode())
            except (ValueError, IndexError, UnicodeDecodeError):
                pass                             # malformed message: ignore it

    def send(self, text):
        if self.mq and time.monotonic() >= self.dropped_until:
            self.mq.publish("mct431/b/evt", text, qos=1)

    # ---------------------------------------------------------------- production (same as Milestone 1)
    def handle(self, text):                      # = handleText()
        word, msg_id, *args = text.split()
        msg_id = int(msg_id)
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
            self.job = 0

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
                reply = b.bench.check(data)
                if reply:
                    self.transport.sendto(reply, addr)

        self.servers = [await asyncio.start_server(tcp_bench, "127.0.0.1", TCP_BENCH),
                        await asyncio.start_server(modbus_server, "127.0.0.1", MODBUS_PORT)]
        udp, _ = await self.loop.create_datagram_endpoint(Udp, local_addr=("127.0.0.1", UDP_BENCH))
        self.servers.append(udp)

    async def drop(self, seconds):
        """Simulated Wi-Fi drop: every connection and server disappears, then everything comes back."""
        print(f"B: network DROPPED for {seconds:.1f} s")
        self.dropped_until = time.monotonic() + seconds
        old = self.mq
        old.loop_stop()
        try:
            old.socket().close()                 # an abrupt loss: the broker publishes our last will
        except (AttributeError, OSError):
            pass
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
    b.mqtt_connect()
    heartbeat_at = 0.0
    while True:
        await asyncio.sleep(0.005)
        b.tick()
        if time.monotonic() - heartbeat_at >= 1 and time.monotonic() >= b.dropped_until:
            if b.mq:
                b.mq.publish("mct431/b/hb", "HB", qos=0)
            heartbeat_at = time.monotonic()


async def main():
    which = sys.argv[1].upper() if len(sys.argv) > 1 else "AB"
    tasks = []
    if "A" in which:
        server = await asyncio.start_server(run_station_a, "127.0.0.1", 7000)
        print("A: waiting for the gateway on socket://localhost:7000")
        tasks.append(server.serve_forever())
    if "B" in which:
        tasks.append(run_station_b())
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("simulator stopped")
