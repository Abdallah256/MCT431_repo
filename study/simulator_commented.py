# ================================================================================================================
# simulator_commented.py: a copy of simulator.py with an explanation of the whole file, of every block and of
# every line. The CODE is exactly the same as in simulator.py; only comment lines were added. (If you run this
# copy from the study folder it cannot find gateway.py; run the real simulator.py.)
# Lines starting with # are comments: Python ignores them.
#
# PART 1: THE SIMULATOR IN GENERAL
# --------------------------------
# simulator.py pretends to be both ESP32 boards, so the whole system can run on one laptop without hardware.
# * Fake ESP32 A (class StationA) does exactly what station_a.ino does: it makes parts, sends PART n, waits for
#   OK/FULL/BAD, resends after 0.3 s, gives up after 5 sends, executes START/PAUSE/RESUME/STOP with
#   RCVD/OK/DONE, ignores repeated commands and sends HB every second.
#   The real A is on a USB cable. The fake A instead opens TCP port 7000 and waits. The gateway is started
#   with "socket://localhost:7000" instead of "COM11". pyserial's socket:// port makes a TCP connection look
#   like a serial port, so the gateway's code is the same. The bytes on it are the same SLIP + ATR frames as
#   on the cable: the simulator even uses the gateway's own functions to build and read them.
# * Fake ESP32 B (class StationB) does exactly what station_b.ino does: it connects to the gateway's TCP port
#   5000 (reconnecting every 2 s), takes CONFIG and JOB, applies the rule after inspect_ms, remembers the
#   finished jobs and sends HB every second.
# * Both run at the same time with asyncio (see the explanation at the top of gateway_commented.py).
#   Each station has a tick() method that is called about every 10 ms, like loop() on the board.
#
# Python basics that appear here for the first time:
# * class Name: ... is a template for an object that holds its own variables and functions ("methods").
#   Inside a method, self is the object itself: self.held is that object's held variable.
# * def name(parameters): ... defines a function. __init__ is the method that runs when an object is created.
# * a, b = 1, 2 assigns several variables at once.
# * f"PART {self.held}" is an f-string: the value in { } is put into the text.
# * async def / await: a function that can pause while it waits for the network, so others can run meanwhile.
# * try: ... except SomeError: ... runs the except part if that error happens inside try.
#
# PART 2: THE BLOCKS, IN FILE ORDER
# ---------------------------------
#   Block 0  Description       how to start it (the docstring)
#   Block 1  Imports           asyncio, sys, time, and the framing functions borrowed from gateway.py
#   Block 2  class StationA    fake ESP32 A: the same variables and logic as station_a.ino
#   Block 3  run_station_a()   the TCP "serial port" on 7000: read frames, call tick(), send heartbeats
#   Block 4  class StationB    fake ESP32 B: the same variables and logic as station_b.ino
#   Block 5  run_station_b()   connect to port 5000, read length-prefixed messages, tick, heartbeat, reconnect
#   Block 6  main()            start A, B or both, depending on the command line
#
# PART 3 is the code: every block starts with a box, and every line has a comment just above it.
# ================================================================================================================

# ================================================================================================================
# BLOCK 0 - DESCRIPTION
# Text in triple quotes at the top of a file is its "docstring": its built-in description.
# ================================================================================================================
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
# ================================================================================================================
# BLOCK 1 - IMPORTS
# ================================================================================================================
# asyncio: run several things at once in one program (fake A, fake B, their timers).
import asyncio
# sys: the command line (sys.argv), to choose A, B or both.
import sys
# time: time.monotonic() is a clock that never jumps back; used like millis() on the board.
import time

# Borrow four functions from gateway.py, so the frames are built exactly like the gateway expects:
#   SlipDecoder (finds frames between C0 bytes), make_atr (builds an ATR frame with header and CRC),
#   parse_atr (checks a frame and returns its sequence number and text), slip_encode (adds SLIP framing).
from gateway import SlipDecoder, make_atr, parse_atr, slip_encode


# ================================================================================================================
# BLOCK 2 - class StationA: FAKE ESP32 A (compare with station_a_commented.ino)
# ================================================================================================================
# A class: the template for the fake production station.
class StationA:
    # The class's docstring.
    """Same variables and logic as station_a.ino."""
    # Class constants (in seconds, where the sketch uses ms): resend PART after 0.3 s without an answer...
    RETRY = 0.3
    # ...ask again 0.1 s after FULL...
    FULL_RETRY = 0.1
    # ...and give up after 5 unanswered sends.
    MAX_TRIES = 5

    # __init__ runs when the object is created. writer = the TCP connection to the gateway (to send bytes).
    def __init__(self, writer):
        # Keep the writer; seq = sequence number of the next frame (like txSeq).
        self.writer, self.seq = writer, 0
        # running, nextPart, lastPart and the cycle time (1.0 s), as in the sketch: nothing to make before START.
        self.running, self.next_part, self.last_part, self.cycle = False, 1, 0, 1.0
        # heldPart, tries, madeAt, sentAt, waitMs and lastCmdId, as in the sketch.
        self.held, self.tries, self.made_at, self.sent_at, self.wait, self.last_cmd = 0, 0, 0.0, 0.0, self.RETRY, 0

    # send(): build an ATR frame around the text and send it SLIP-framed (= sendFrame() in the sketch).
    def send(self, text):
        # make_atr() builds header + text + CRC, slip_encode() adds C0 at both ends and escapes; write() sends it.
        self.writer.write(slip_encode(make_atr(self.seq, text)))
        # += 1 adds one: the next frame gets the next sequence number.
        self.seq += 1

    # (Re)send the held part and start the answer timer (= sendPart()).
    def send_part(self):
        # The text "PART <id>".
        self.send(f"PART {self.held}")
        # Remember when it went out, and wait 0.3 s for an answer.
        self.sent_at, self.wait = time.monotonic(), self.RETRY
        # Count this send.
        self.tries += 1

    # A checked message from the gateway (= handleText()).
    def handle(self, text):                      # = handleText()
        # split() cuts the text at the spaces: "START 12 1 10 500" becomes word = "START", msg_id = "12" and
        # args = the rest as a list ["1", "10", "500"] (the * collects all remaining pieces).
        word, msg_id, *args = text.split()
        # int() turns text into numbers; [int(a) for a in args] does that for every item (a "list comprehension").
        msg_id, args = int(msg_id), [int(a) for a in args]
        # OK n: the gateway queued part n...
        if word == "OK":
            # ...if it is the part we hold...
            if msg_id == self.held:
                # ...we hold nothing now, and the next part can be made.
                self.held = 0
            # Done with this message (answers to PART get no answer back).
            return
        # FULL n: the queue is full...
        if word == "FULL":
            # ...if it is our part...
            if msg_id == self.held:
                # ...keep it, restart the send counter, and ask again in 0.1 s.
                self.tries, self.sent_at, self.wait = 0, time.monotonic(), self.FULL_RETRY
            # Done.
            return
        # BAD n: the part was refused...
        if word == "BAD":
            # ...if it is our part...
            if msg_id == self.held:
                # ...drop it and stop producing.
                self.held, self.running = 0, False
            # Done.
            return
        # Everything else is a command: first RCVD id (DELIVERY).
        self.send(f"RCVD {msg_id}")
        # A repeated command (same id as the last one executed)...
        if msg_id == self.last_cmd:
            # ...answer OK...
            self.send(f"OK {msg_id}")
            # ...and DONE again...
            self.send(f"DONE {msg_id}")
            # ...but do not execute it a second time.
            return
        # START needs 3 numbers: first part, count (at least 1) and cycle time in ms (at least 10).
        if word == "START" and len(args) == 3 and args[1] >= 1 and args[2] >= 10:
            # Accepted.
            self.send(f"OK {msg_id}")
            # Parts first .. first+count-1; the cycle in seconds (ms / 1000).
            self.next_part, self.last_part, self.cycle = args[0], args[0] + args[1] - 1, args[2] / 1000
            # Hold nothing, start producing, start the cycle clock now.
            self.held, self.running, self.made_at = 0, True, time.monotonic()
        # PAUSE:
        elif word == "PAUSE":
            # accepted...
            self.send(f"OK {msg_id}")
            # ...stop making new parts.
            self.running = False
        # RESUME:
        elif word == "RESUME":
            # accepted...
            self.send(f"OK {msg_id}")
            # ...make parts again from where it stopped.
            self.running = True
        # STOP:
        elif word == "STOP":
            # accepted...
            self.send(f"OK {msg_id}")
            # ...stop, drop the held part, and leave no parts to make.
            self.running, self.held, self.next_part = False, 0, self.last_part + 1
        # Anything else:
        else:
            # refused.
            self.send(f"BAD {msg_id}")
            # No DONE for a refused command.
            return
        # Remember the id of the executed command.
        self.last_cmd = msg_id
        # COMPLETION.
        self.send(f"DONE {msg_id}")
        # Print the command in the simulator's window, so you can follow what A does.
        print(f"A: {text}")

    # Called about every 10 ms, like loop() on the board.
    def tick(self):                              # = loop()
        # The time now, in seconds.
        now = time.monotonic()
        # Make a new part when: none is held, production is on, parts are left, and one cycle has passed.
        if self.held == 0 and self.running and self.next_part <= self.last_part and now - self.made_at >= self.cycle:
            # Hold the next part id, count up nextPart, restart the cycle clock, reset the send counter.
            self.held, self.next_part, self.made_at, self.tries = self.next_part, self.next_part + 1, now, 0
            # Show it in the window.
            print(f"A: made part {self.held}")
            # Offer it to the gateway.
            self.send_part()
        # Otherwise, if a part is held and the waiting time is over without an answer:
        elif self.held and now - self.sent_at >= self.wait:
            # sent 5 times already...
            if self.tries >= self.MAX_TRIES:
                # ...give up: drop the part and stop.
                self.held, self.running = 0, False
            # Otherwise...
            else:
                # ...send PART again.
                self.send_part()


# ================================================================================================================
# BLOCK 3 - run_station_a(): THE FAKE SERIAL PORT
# asyncio calls this function when the gateway connects to TCP port 7000 (when it "opens the serial port").
# It plays the role of the board's loop(): read bytes, find frames, handle them, tick, heartbeat.
# ================================================================================================================
# reader = where incoming bytes are read, writer = where outgoing bytes are written.
async def run_station_a(reader, writer):
    # The function's docstring.
    """Runs while the gateway has the 'serial port' open."""
    # Show that the gateway connected.
    print("A: gateway opened the port")
    # Create the fake A, a SLIP decoder (it collects bytes until a complete frame is found), and the heartbeat clock.
    a, decoder, heartbeat_at = StationA(writer), SlipDecoder(), 0.0
    # Repeat until the gateway closes the port.
    while True:
        # Try to read:
        try:
            # up to 1000 bytes, but wait at most 0.01 s. wait_for() stops the waiting after that time, so tick() still
            # runs about 100 times a second even when nothing arrives.
            data = await asyncio.wait_for(reader.read(1000), 0.01)
            # Empty data (b"" with nothing in it) means the gateway closed the connection...
            if not data:
                # ...so leave the while loop.
                break                            # the gateway closed the port
        # Nothing arrived within 0.01 s:
        except asyncio.TimeoutError:
            # continue with no data. b"" is an empty piece of bytes.
            data = b""
        # feed() adds the bytes to the decoder and gives back every complete frame found (SLIP removed).
        for frame in decoder.feed(data):
            # Try to read the frame:
            try:
                # parse_atr() checks size and CRC and returns (sequence number, text); [1] takes the text. Handle it.
                a.handle(parse_atr(frame)[1])
            # parse_atr() raises an error for a bad frame...
            except (ValueError, IndexError):
                # ...pass = do nothing: the frame is dropped, just like the board drops it.
                pass                             # damaged or malformed frame: drop it
        # One round of A's "loop()": make, resend, give up.
        a.tick()
        # Every second:
        if time.monotonic() - heartbeat_at >= 1:
            # send the heartbeat...
            a.send("HB")
            # ...and remember when.
            heartbeat_at = time.monotonic()
    # The while loop ended: the gateway is gone.
    print("A: gateway closed the port")


# ================================================================================================================
# BLOCK 4 - class StationB: FAKE ESP32 B (compare with station_b_commented.ino)
# ================================================================================================================
# The template for the fake inspection station.
class StationB:
    # Its docstring.
    """Same variables and logic as station_b.ino."""

    # Runs when the object is created.
    def __init__(self):
        # The rule (N, K), the inspection time and the last CONFIG id, all 0 at first (N = 0 means "not configured").
        # a = b = 0 sets several names to the same value.
        self.N = self.K = self.inspect_ms = self.last_cmd = 0
        # The part being inspected (0 = free) and when that inspection started.
        self.job, self.job_started = 0, 0.0
        # A dictionary {part id: "PASS" or "FAIL"} of finished jobs. (The board keeps only the last 16; here
        # the dictionary is simply emptied by each new CONFIG.)
        self.history = {}                        # part id -> verdict of finished jobs
        # The TCP connection to the gateway; set by run_station_b() after connecting. None = nothing yet.
        self.writer = None

    # Send one message with the 2-byte length in front (= sendMsg()).
    def send(self, text):
        # encode() turns the text into bytes.
        data = text.encode()
        # len(data).to_bytes(2, "big") = the length as 2 bytes, high byte first; + puts the text after it.
        self.writer.write(len(data).to_bytes(2, "big") + data)

    # A complete message from the gateway (= handleText()).
    def handle(self, text):                      # = handleText()
        # Cut it into the word, the id and the rest.
        word, msg_id, *args = text.split()
        # The id as a number.
        msg_id = int(msg_id)
        # 1) DELIVERY: RCVD id, first.
        self.send(f"RCVD {msg_id}")
        # CONFIG id N K inspect_ms:
        if word == "CONFIG":
            # The three numbers.
            values = [int(a) for a in args]
            # A repeated CONFIG (same id as the last one applied)...
            if msg_id == self.last_cmd:
                # ...answer OK...
                self.send(f"OK {msg_id}")
                # ...and DONE again, change nothing.
                self.send(f"DONE {msg_id}")
            # Not exactly three numbers: refuse.
            elif len(values) != 3:
                # BAD with a reason.
                self.send(f"BAD {msg_id} need N K inspect_ms")
            # 1 <= x <= 10000 checks a range in one go; "not" turns it around: N outside 1..10000...
            elif not 1 <= values[0] <= 10000:
                # ...refuse.
                self.send(f"BAD {msg_id} N must be 1..10000")
            # K outside 0..10000...
            elif not 0 <= values[1] <= 10000:
                # ...refuse.
                self.send(f"BAD {msg_id} K must be 0..10000")
            # Inspection time outside 0..60000 ms...
            elif not 0 <= values[2] <= 60000:
                # ...refuse.
                self.send(f"BAD {msg_id} inspect_ms must be 0..60000")
            # All good:
            else:
                # 2) ACCEPTANCE.
                self.send(f"OK {msg_id}")
                # Store N, K and the inspection time (a list of three values unpacked into three names).
                self.N, self.K, self.inspect_ms = values
                # New batch: forget the old verdicts.
                self.history.clear()
                # Remember this CONFIG's id.
                self.last_cmd = msg_id
                # 3) COMPLETION: the new rule is active.
                self.send(f"DONE {msg_id}")
                # Show the rule in the window.
                print(f"B: rule set, N={self.N} K={self.K} inspection {self.inspect_ms} ms")
        # JOB id (the id is the part number):
        elif word == "JOB":
            # Already inspected (its DONE was lost):
            if msg_id in self.history:
                # answer OK...
                self.send(f"OK {msg_id}")
                # ...and DONE with the remembered verdict, without inspecting again.
                self.send(f"DONE {msg_id} {self.history[msg_id]}")
            # It is the job being inspected right now:
            elif msg_id == self.job:
                # confirm OK again; DONE comes when the inspection ends.
                self.send(f"OK {msg_id}")
            # No rule yet:
            elif self.N == 0:
                # refuse.
                self.send(f"BAD {msg_id} not configured")
            # Already busy with another part:
            elif self.job:
                # refuse.
                self.send(f"BAD {msg_id} busy")
            # Otherwise:
            else:
                # 2) ACCEPTANCE...
                self.send(f"OK {msg_id}")
                # ...and start the inspection: remember the part and the start time.
                self.job, self.job_started = msg_id, time.monotonic()
        # Any other word:
        else:
            # refuse.
            self.send(f"BAD {msg_id} unknown command")

    # Called about every 10 ms (= loop()).
    def tick(self):                              # = loop()
        # An inspection is running and inspect_ms (converted to seconds) has passed:
        if self.job and time.monotonic() - self.job_started >= self.inspect_ms / 1000:
            # THE RULE: FAIL when (part_id + K) mod N == 0, otherwise PASS. % is the remainder of a division.
            verdict = "FAIL" if (self.job + self.K) % self.N == 0 else "PASS"
            # Remember the verdict for repeats.
            self.history[self.job] = verdict
            # 3) COMPLETION with the verdict.
            self.send(f"DONE {self.job} {verdict}")
            # Show it in the window.
            print(f"B: part {self.job} -> {verdict}")
            # B is free again.
            self.job = 0


# ================================================================================================================
# BLOCK 5 - run_station_b(): CONNECT TO THE GATEWAY AND KEEP TALKING
# ================================================================================================================
# The life of fake B: connect, talk, and reconnect when the connection is lost.
async def run_station_b():
    # Create the fake B.
    b = StationB()
    # Forever:
    while True:
        # try to connect...
        try:
            # ...to the gateway at 127.0.0.1 (this same PC) port 5000. open_connection gives a reader and a writer.
            reader, b.writer = await asyncio.open_connection("127.0.0.1", 5000)
        # Connection refused (the gateway is not running yet):
        except OSError:
            # wait 2 s, as the board does...
            await asyncio.sleep(2)               # gateway not running yet: try again
            # ...and try again (continue = back to the top of the while loop).
            continue
        # Connected.
        print("B: connected to the gateway")
        # Send the first heartbeat at once.
        heartbeat_at = 0.0
        # If the connection breaks anywhere below, jump to the except at the end.
        try:
            # Talk to the gateway, forever:
            while True:
                # Try to read one message:
                try:
                    # the 2 length bytes, waiting at most 0.01 s (so tick() keeps running). readexactly(2) waits for exactly 2 bytes.
                    header = await asyncio.wait_for(reader.readexactly(2), 0.01)
                    # Then exactly that many text bytes; int.from_bytes(header, "big") turns the 2 bytes into the length;
                    # decode() turns the bytes into text.
                    text = (await reader.readexactly(int.from_bytes(header, "big"))).decode()
                    # Handle the message.
                    b.handle(text)
                # No message within 0.01 s:
                except asyncio.TimeoutError:
                    # fine, carry on.
                    pass
                # A message that cannot be read (for example "JOB abc"):
                except (ValueError, IndexError):
                    # ignore it.
                    pass                         # malformed message: ignore it
                # One round of B's "loop()": finish the inspection if its time is up.
                b.tick()
                # Every second:
                if time.monotonic() - heartbeat_at >= 1:
                    # send the heartbeat...
                    b.send("HB")
                    # ...and remember when.
                    heartbeat_at = time.monotonic()
        # The gateway closed the connection or it broke:
        except (asyncio.IncompleteReadError, ConnectionError):
            # say so; the outer while loop then connects again.
            print("B: lost the gateway, reconnecting")


# ================================================================================================================
# BLOCK 6 - main(): START THE STATIONS
# ================================================================================================================
# The main function.
async def main():
    # sys.argv is the command line: sys.argv[1] is the first word after "simulator.py" (A or B). .upper() makes
    # it capitals. No word means "AB", both stations. (x if condition else y picks one of two values.)
    which = sys.argv[1].upper() if len(sys.argv) > 1 else "AB"
    # The list of things to run side by side.
    tasks = []
    # If A is wanted:
    if "A" in which:
        # open a TCP server on 127.0.0.1 port 7000; run_station_a() is called for each connection from the gateway.
        server = await asyncio.start_server(run_station_a, "127.0.0.1", 7000)
        # Tell the user where to point the gateway.
        print("A: waiting for the gateway on socket://localhost:7000")
        # Add "serve forever" to the list.
        tasks.append(server.serve_forever())
    # If B is wanted:
    if "B" in which:
        # add B's connect-and-talk loop to the list.
        tasks.append(run_station_b())
    # Run everything in the list at the same time, until the program is stopped.
    await asyncio.gather(*tasks)


# This is true only when the file is run directly (python simulator.py), not when it is imported.
if __name__ == "__main__":
    # Try...
    try:
        # ...to start asyncio with main().
        asyncio.run(main())
    # Ctrl+C in the window raises KeyboardInterrupt...
    except KeyboardInterrupt:
        # ...so print a polite message instead of an error.
        print("simulator stopped")
