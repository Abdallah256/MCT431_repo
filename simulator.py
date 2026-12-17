"""
OPTIONAL - pretends to be the two ESP32 boards, so you can try the gateway on one PC without hardware.

    python simulator.py        both stations
    python simulator.py A      only the production station (ESP32 A)
    python simulator.py B      only the inspection station (ESP32 B)

then, in a second window:      python gateway.py socket://localhost:7000

Station A: instead of a USB cable it offers TCP port 7000. pyserial's "socket://" port makes it look like
           a serial port to the gateway, and the bytes are the same SLIP + ATR frames as on the cable.
Station B: connects to the gateway's TCP port 5000, exactly like the real ESP32 B.
The logic copies station_a.ino and station_b.ino (same messages, same rules).
"""
import asyncio
import sys
import time

from gateway import SlipDecoder, make_atr, parse_atr, slip_encode


class StationA:
    """Same variables and logic as station_a.ino."""
    RETRY = 0.3
    FULL_RETRY = 0.1
    MAX_TRIES = 5

    def __init__(self, writer):
        self.writer, self.seq = writer, 0
        self.running, self.next_part, self.last_part, self.cycle = False, 1, 0, 1.0
        self.held, self.tries, self.made_at, self.sent_at, self.wait, self.last_cmd = 0, 0, 0.0, 0.0, self.RETRY, 0

    def send(self, text):
        self.writer.write(slip_encode(make_atr(self.seq, text)))
        self.seq += 1

    def send_part(self):
        self.send(f"PART {self.held}")
        self.sent_at, self.wait = time.monotonic(), self.RETRY
        self.tries += 1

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
            data = await asyncio.wait_for(reader.read(1000), 0.01)
            if not data:
                break                            # the gateway closed the port
        except asyncio.TimeoutError:
            data = b""
        for frame in decoder.feed(data):
            try:
                a.handle(parse_atr(frame)[1])
            except (ValueError, IndexError):
                pass                             # damaged or malformed frame: drop it
        a.tick()
        if time.monotonic() - heartbeat_at >= 1:
            a.send("HB")
            heartbeat_at = time.monotonic()
    print("A: gateway closed the port")


class StationB:
    """Same variables and logic as station_b.ino."""

    def __init__(self):
        self.N = self.K = self.inspect_ms = self.last_cmd = 0
        self.job, self.job_started = 0, 0.0
        self.history = {}                        # part id -> verdict of finished jobs
        self.writer = None

    def send(self, text):
        data = text.encode()
        self.writer.write(len(data).to_bytes(2, "big") + data)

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
                self.N, self.K, self.inspect_ms = values
                self.history.clear()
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
        else:
            self.send(f"BAD {msg_id} unknown command")

    def tick(self):                              # = loop()
        if self.job and time.monotonic() - self.job_started >= self.inspect_ms / 1000:
            verdict = "FAIL" if (self.job + self.K) % self.N == 0 else "PASS"
            self.history[self.job] = verdict
            self.send(f"DONE {self.job} {verdict}")
            print(f"B: part {self.job} -> {verdict}")
            self.job = 0


async def run_station_b():
    b = StationB()
    while True:
        try:
            reader, b.writer = await asyncio.open_connection("127.0.0.1", 5000)
        except OSError:
            await asyncio.sleep(2)               # gateway not running yet: try again
            continue
        print("B: connected to the gateway")
        heartbeat_at = 0.0
        try:
            while True:
                try:
                    header = await asyncio.wait_for(reader.readexactly(2), 0.01)
                    text = (await reader.readexactly(int.from_bytes(header, "big"))).decode()
                    b.handle(text)
                except asyncio.TimeoutError:
                    pass
                except (ValueError, IndexError):
                    pass                         # malformed message: ignore it
                b.tick()
                if time.monotonic() - heartbeat_at >= 1:
                    b.send("HB")
                    heartbeat_at = time.monotonic()
        except (asyncio.IncompleteReadError, ConnectionError):
            print("B: lost the gateway, reconnecting")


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
