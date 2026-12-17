# =====================================================================================================
#  gateway_commented.py: a copy of gateway.py with an explanation of the whole file, of every block and
#  of every line. The CODE is exactly the same as in gateway.py; only comments were added, so this copy
#  also runs the same way. (If you change gateway.py later, this copy does not change with it.)
#  Lines starting with # are comments: Python ignores them, they are only for people.
# =====================================================================================================
#
# PART 1: THE GATEWAY IN GENERAL
# ------------------------------
# The project is a pretend factory line with four devices:
#   * ESP32 A (production station) makes numbered parts. It is plugged into the gateway laptop with a
#     USB cable and talks over a serial link.
#   * ESP32 B (inspection station) inspects parts and says PASS or FAIL. It talks over Wi-Fi (TCP).
#   * The operator uses a web page to start, pause, resume and stop a batch, and to watch it live.
#   * The GATEWAY (this program, on the laptop) sits in the middle. A and B never talk to each other
#     directly: every message goes through the gateway.
#
# What the gateway does:
#   1. Talks to ESP32 A over the USB serial port. Each message is put in an "ATR frame" (header + text +
#      CRC checksum), and the frame is wrapped with SLIP so the receiver can tell where it starts and ends.
#   2. Talks to ESP32 B over TCP port 5000. Each message is sent as a 2-byte length followed by the text.
#   3. Runs a small web server on port 8080: it sends the operator page, receives the button presses
#      (HTTP POST) and pushes the live status to the page twice a second (WebSocket).
#   4. Runs the production line: receives parts from A, keeps them in a queue of limited size, sends them
#      one at a time to B for inspection, counts PASS/FAIL, and writes a report when the batch ends.
#   5. Makes the communication reliable: every command gets an id, and the station answers RCVD (it
#      arrived), OK or BAD (accepted or refused) and DONE (finished). If an answer does not come in time,
#      the gateway sends again, at most 3 times. A message that arrives twice is executed only once.
#   6. Watches health: each station sends a heartbeat (HB) every second. If one is silent for 3 s, or its
#      cable or connection is gone, the gateway goes to the safe "Fault" state.
#   7. Writes every event to logs/gateway_<time>.log, and one line per inspected part to
#      logs/parts_<time>.csv.
#
# How it does several things at once: asyncio
#   The gateway must listen to A, B and the browser at the same time. It uses Python's asyncio for this:
#   a function written with "async def" is a task that can pause at every "await" (for example "wait
#   until bytes arrive" or "sleep 0.5 s"). While one task waits, the others run. It all happens in one
#   thread, so two tasks never change the same variable at the same instant.
#   After start-up, five things run side by side:
#     * serial_task       forever reads the bytes coming from ESP32 A
#     * inspection_task   forever takes parts from the queue and sends them to ESP32 B
#     * monitor_task      twice a second checks health and sends the status to the open pages
#     * the TCP server    calls handle_b() when ESP32 B connects
#     * the web server    calls page(), command() or websocket() for each browser request
#
# One part's journey through the functions:
#   ESP32 A sends "PART 25" -> serial_task reads the bytes -> SlipDecoder finds the frame ->
#   handle_serial_frame() checks the CRC and the sequence number -> on_message() -> on_part() puts 25 in
#   the queue and answers "OK 25" (or "FULL 25" if the queue is full) -> inspection_task takes 25 out of
#   the queue -> request() sends "JOB 25" to B -> B answers "RCVD 25", "OK 25", "DONE 25 PASS" ->
#   handle_b() -> on_message() -> on_reply() wakes request() up -> inspection_task counts the PASS and
#   writes the CSV line.
#
# PART 2: THE BLOCKS, IN FILE ORDER
# ---------------------------------
#   Block 0   Description        what the file is and how to start it (the text between """ """)
#   Block 1   Imports            the libraries the gateway uses
#   Block 2   Settings           ports, the hotspot address and the time limits
#   Block 3   State of the line  the variables that describe the whole system right now
#   Block 4   Helpers            log() records events; new_ids() hands out ids that never repeat
#   Block 5   Framing            CRC, ATR frames and SLIP: the byte format of the serial link
#   Block 6   Link to ESP32 A    open the serial port, read frames, check them, send frames
#   Block 7   Link to ESP32 B    the TCP connection, plus the health checks (online, hotspot)
#   Block 8   Reliability        ids, the three replies, timeouts, bounded retries, stale replies
#   Block 9   Production mode    parts, the queue, inspection, Fault, the batch report
#   Block 10  Operator commands  what Start, Pause, Resume and Stop do
#   Block 11  Web server         the operator page, HTTP commands, WebSocket status, the monitor
#   Block 12  Start-up           main(): open the log files, start the servers and the tasks
#
# PART 3 is the code itself: every block starts with a box that explains it, and every line has a
# comment just above it explaining what it does.
# =====================================================================================================


# =====================================================================================================
# BLOCK 0 - DESCRIPTION
# Text between triple quotes at the very top of a file is the file's "docstring": its built-in
# description. Python keeps it in the variable __doc__, and main() prints it when the gateway is started
# without saying which serial port to use.
# =====================================================================================================
"""
MCT431 Milestone 1 - GATEWAY (runs on the gateway PC or a Raspberry Pi)

  ESP32 A (production) --USB serial: SLIP + ATR frames--> GATEWAY <--TCP port 5000-- ESP32 B (inspection)
                                                             ^
                                        operator browser: HTTP commands + WebSocket status, port 8080

Usage:  python gateway.py COM11                      (ESP32 A is plugged into COM11)
        python gateway.py socket://localhost:7000    (use simulator.py instead of the boards)
Then open http://localhost:8080  (or http://<gateway-ip>:8080 from the operator PC).
"""

# =====================================================================================================
# BLOCK 1 - IMPORTS
# "import" loads a library (ready-made code) so this file can use it. The first group comes with Python
# itself. The second group (pyserial and aiohttp) was installed by "pip install -r requirements.txt".
# =====================================================================================================
# asyncio: runs several tasks at the same time inside one program (see "How it does several things")
import asyncio
# json: turns Python dictionaries into JSON text and back; the page and the gateway exchange JSON
import json
# os: works with folders and files (go to this file's folder, create the logs folder)
import os
# socket: low-level network access; used only to check whether the laptop's hotspot is on
import socket
# struct: packs numbers into bytes and unpacks bytes into numbers (for the ATR frame header and CRC)
import struct
# sys: the command line (sys.argv, e.g. "COM11") and the terminal output (sys.stdout)
import sys
# time: clocks and readable times (timestamps in the log, measuring how long things take)
import time
# deque ("deck"): a list that is fast to add to at one end and take from at the other: ideal for a queue
from collections import deque

# pyserial: opens the USB serial port (e.g. COM11) that ESP32 A is plugged into, and reads/writes it
import serial                    # pyserial: the USB serial port to ESP32 A
# list_ports: lists the serial ports that exist on this PC (shown when the chosen port cannot be opened)
import serial.tools.list_ports
# aiohttp's web part: a web server that works together with asyncio (page, commands, WebSocket)
from aiohttp import web          # web server: operator page, HTTP commands, WebSocket

# =====================================================================================================
# BLOCK 2 - SETTINGS
# Fixed values used in several places. Names in CAPITALS are "constants" by convention: set once here and
# never changed. To change a port or a time limit, change it here only.
# =====================================================================================================
# ESP32 B connects to this TCP port on the laptop (station_b.ino uses the same number)
TCP_PORT = 5000       # ESP32 B connects here
# the web server listens on this port: the operator opens http://localhost:8080
HTTP_PORT = 8080      # the operator's browser connects here
# Windows always gives itself this address on its Mobile hotspot network; used to check the hotspot is on
HOTSPOT_IP = "192.168.137.1"  # the laptop's own address while its Windows Mobile hotspot is on
# after sending a command, wait at most 1 s for OK or BAD; if nothing comes, send it again
REPLY_TIMEOUT = 1.0   # seconds to wait for OK/BAD before sending again
# send a command at most 3 times in total, then give up with an error ("bounded retries")
MAX_TRIES = 3         # bounded retries: give up after 3 sends
# a station is offline after 3 s without any message (each station sends a heartbeat every 1 s)
OFFLINE_AFTER = 3.0   # a station that sent nothing (not even a heartbeat) for 3 s is offline

# =====================================================================================================
# BLOCK 3 - STATE OF THE LINE
# These variables are "global": they are defined outside any function, so every function can read them.
# Together they describe the whole system at this moment. A function that wants to CHANGE one of them
# must first say "global <name>"; you will see that inside the functions below.
# =====================================================================================================
# ---------------------------------------------------------------- state of the line
# the line's state: "Idle" (no batch), "Running", "Paused" or "Fault" (safe stop after a problem)
state = "Idle"        # Idle / Running / Paused / Fault
# the reason for the Fault ("" when there is none); shown on the operator page
fault_reason = ""
# the current batch as a dictionary (settings + counters), or None when no batch is active.
# A dictionary ("dict") stores values under names, for example batch["target"] = 10.
batch = None          # settings and counters of the current batch (a dict), None when Idle
# how many batches were started since the gateway started (batch numbers 1, 2, 3, ...)
batch_count = 0
# the queue: ids of parts that ESP32 A finished and that wait for inspection, oldest first
queue = deque()       # part ids waiting for inspection
# the id of the part ESP32 B is inspecting now, or None when B is free
inspecting = None     # part id ESP32 B is inspecting now
# the report of the last finished batch (a dict), shown on the operator page
last_report = None    # report of the last finished batch
# what was sent and still waits for replies: {id: Pending object} (see Block 8)
pending = {}          # id -> Pending: our commands/jobs that still wait for replies
# answers already given to operator commands: {cmd_id: answer}, so a command sent twice runs once
operator_answers = {} # operator cmd_id -> answer, so a repeated command runs only once
# when did we last hear from A and from B? (seconds of time.monotonic(); 0.0 = never)
last_seen = {"A": 0.0, "B": 0.0}  # time of the last message from each station
# the open serial port to ESP32 A, or None while it is not open (e.g. the cable is unplugged)
ser = None            # serial port to ESP32 A (None = not open)
# the "writer" of the TCP connection to ESP32 B (used to send to B), or None while B is not connected
b_writer = None       # TCP connection to ESP32 B (None = not connected)
# the sequence number of the next frame we send to A: 0, 1, 2, ... (lets A notice lost frames)
tx_seq = 0            # sequence number of the next serial frame we send
# the sequence number we expect in the next frame from A (None until the first frame arrives)
rx_seq = None         # sequence number we expect next from ESP32 A
# the operator pages open right now (their WebSocket connections); a set is a collection without repeats
clients = set()       # open WebSocket connections (operator browsers)
# is the laptop's Mobile hotspot on? True or False, or None before the first check
hotspot = None        # is the laptop's mobile hotspot on? (checked twice a second)
# the last 20 events, shown in the operator page's event list; older ones fall off by themselves
recent = deque(maxlen=20)  # last events, shown on the operator page
# the log file and the CSV file: both None until main() opens them
log_file = csv_file = None


# =====================================================================================================
# BLOCK 4 - HELPERS
# log()      writes every event in three places: the terminal, the log file and (usually) the page.
# new_ids()  hands out id numbers that are never used twice, even after the gateway is restarted.
# =====================================================================================================
# "def" defines a function: a named piece of code that runs when it is called, e.g. log("hello").
# text = what to write. show=True means "also show it on the operator page"; it is True unless the
# caller writes show=False (used for the many low-level frame lines, which go to the log file only).
def log(text, show=True):
    """Print an event with a timestamp, save it in the log file and (if show) on the operator page."""
    # the current time in seconds since 1970, with decimals (e.g. 1793018055.123)
    now = time.time()
    # build the line: "HH:MM:SS" + "." + 3-digit milliseconds + two spaces + the text, e.g.
    # "14:04:10.123  ESP32 B connected". An f-string (f"...") inserts the value of each {...} into the
    # text; int(now * 1000) % 1000 is the milliseconds part, and :03d writes it with 3 digits (007).
    line = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now * 1000) % 1000:03d}  {text}"
    # show the line in the terminal
    print(line)
    # if the log file is open (main() opens it at start-up)...
    if log_file:
        # ...add the line to it ("\n" starts a new line)...
        log_file.write(line + "\n")
        # ...and save it to the disk now, so nothing is lost if the program stops suddenly
        log_file.flush()
    # if this event should appear on the operator page...
    if show:
        # ...add it to the list of the last 20 events
        recent.append(line)


# count = how many ids to reserve (1 unless the caller asks for more). Returns the first reserved id.
def new_ids(count=1):
    """Reserve `count` new ids. The counter is kept in next_id.txt, so ids never repeat, even after a restart."""
    # "try" runs the indented lines; if one of the errors named in "except" happens, it runs that part instead
    try:
        # open next_id.txt for reading; "with" closes the file again automatically at the end
        with open("next_id.txt") as f:
            # read the number stored in the file: the next free id
            first = int(f.read())
    # the file does not exist yet (OSError) or does not contain a number (ValueError)...
    except (OSError, ValueError):
        # ...so start counting at 1
        first = 1
    # open the file for writing ("w" replaces what was in it)
    with open("next_id.txt", "w") as f:
        # store the next free id: the ids first ... first+count-1 now belong to the caller
        f.write(str(first + count))
    # hand the first reserved id back to the caller
    return first


# =====================================================================================================
# BLOCK 5 - FRAMING (the byte format of the USB serial link to ESP32 A)
# A serial line is just a stream of bytes, so the gateway and ESP32 A agree on a format:
#   * ATR frame: test_id (2 bytes) | seq (4 bytes) | payload_len (2 bytes) | payload = the text | CRC (2)
#     All numbers are big-endian (most significant byte first). The CRC is a checksum: the receiver
#     computes it again, and if the result differs, the frame was damaged on the way and is dropped.
#   * SLIP: each frame is sent between two 0xC0 bytes, so the receiver knows where frames start and end.
#     A 0xC0 inside the frame is sent as the two bytes 0xDB 0xDC ("escaped"), and a 0xDB as 0xDB 0xDD,
#     so 0xC0 never appears inside a frame.
# station_a.ino does exactly the same in C++; both sides must match byte for byte.
# simulator.py imports crc16, make_atr, parse_atr, slip_encode and SlipDecoder from this block.
# =====================================================================================================
# ---------------------------------------------------------------- framing (same as the firmware)
# give names to the four special SLIP bytes (0x... is hexadecimal: 0xC0 = 192, 0xDB = 219, ...)
END, ESC, ESC_END, ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD   # SLIP special bytes


# data = the bytes to protect. Returns a 16-bit number (0 to 65535): the checksum.
def crc16(data):
    """CRC-16/CCITT: polynomial 0x1021, start value 0xFFFF. Same as crc16() in station_a.ino."""
    # start value: all 16 bits set to 1
    crc = 0xFFFF
    # go through the data one byte at a time
    for byte in data:
        # mix the byte into the top 8 bits of crc (^ is XOR, "<< 8" shifts the byte 8 bits to the left)
        crc ^= byte << 8
        # then handle its 8 bits one by one ("_" is a loop variable we do not need)
        for _ in range(8):
            # if the top bit (0x8000) is 1: shift left by one and XOR with the polynomial 0x1021;
            # otherwise just shift left by one
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            # keep only the lowest 16 bits, because shifting left can push the number past 16 bits
            crc &= 0xFFFF
    # the finished checksum
    return crc


# seq = the frame's sequence number, text = the message (e.g. "OK 25"). Returns the frame's bytes.
def make_atr(seq, text):
    """ATR frame: test_id(2) seq(4) payload_len(2) payload crc16(2), big-endian. test_id 0 = production message."""
    # turn the text into bytes ("OK 25" -> b"OK 25")
    payload = text.encode()
    # the 8-byte header: ">HIH" means big-endian (>), then a 2-byte number (H = test_id 0), a 4-byte
    # number (I = seq) and a 2-byte number (H = the payload length); the payload follows it
    body = struct.pack(">HIH", 0, seq, len(payload)) + payload
    # compute the CRC over header + payload and add it at the end as 2 more bytes
    return body + struct.pack(">H", crc16(body))


# frame = the bytes of one received frame. Returns (seq, text), or raises ValueError if it is damaged.
def parse_atr(frame):
    """Check an ATR frame and return (seq, text). Raises ValueError if it is damaged."""
    # the smallest possible frame is 10 bytes: 8-byte header + empty text + 2-byte CRC
    if len(frame) < 10:
        # "raise" stops the function with an error; handle_serial_frame() catches it and drops the frame
        raise ValueError("too short")
    # read the three header numbers from the first 8 bytes (frame[:8] means bytes 0 to 7)
    test_id, seq, length = struct.unpack(">HIH", frame[:8])
    # the frame must be exactly 8 + length + 2 bytes long; otherwise bytes are missing or extra
    if len(frame) != 10 + length:
        raise ValueError("wrong length")
    # compute the CRC again over everything except the last 2 bytes (frame[:-2]) and compare it with
    # the CRC that was sent in the last 2 bytes (frame[-2:]); unpack returns a list, [0] takes its number
    if crc16(frame[:-2]) != struct.unpack(">H", frame[-2:])[0]:
        raise ValueError("bad CRC")
    # all good: return the sequence number and the text (bytes 8 up to the CRC, turned back into a
    # string; "backslashreplace" shows a byte that is not text as \x.. instead of crashing)
    return seq, frame[8:-2].decode("ascii", "backslashreplace")


# frame = the ATR frame's bytes. Returns the bytes to write to the serial port.
def slip_encode(frame):
    """Put 0xC0 at both ends and escape any 0xC0/0xDB inside the frame."""
    # start with one END byte (0xC0); a bytearray is a list of bytes that can grow
    out = bytearray([END])
    # copy the frame byte by byte
    for b in frame:
        # a 0xC0 inside the frame would look like the end of the frame...
        if b == END:
            # ...so send 0xDB 0xDC instead
            out += bytes([ESC, ESC_END])
        # a 0xDB inside the frame would look like the start of an escape...
        elif b == ESC:
            # ...so send 0xDB 0xDD instead
            out += bytes([ESC, ESC_ESC])
        # any other byte...
        else:
            # ...is copied unchanged
            out.append(b)
    # finish with an END byte
    out.append(END)
    # return it as ordinary (unchangeable) bytes
    return bytes(out)


# A "class" is a blueprint for an object that keeps its own data between calls. The decoder must
# remember a half-received frame, because the bytes of one frame can arrive in several pieces.
class SlipDecoder:
    """Feed it the bytes as they arrive; it returns the complete frames found in them."""

    # __init__ runs once, when a decoder is created with SlipDecoder(). "self" is the decoder itself.
    def __init__(self):
        # the bytes of the frame received so far
        self.buf = bytearray()
        # True right after an ESC byte (0xDB): the next byte must be translated back
        self.escaped = False

    # called with each new chunk of bytes; returns a list of the complete frames found in it
    def feed(self, data):
        # the complete frames found in this chunk (usually 0 or 1, sometimes more)
        frames = []
        # look at every byte that arrived
        for b in data:
            if b == END:                    # end of a frame
                # if bytes were collected, they form a complete frame (two END bytes in a row leave
                # the buffer empty: then there is nothing to keep)
                if self.buf:
                    # add a copy of it to the result list
                    frames.append(bytes(self.buf))
                # start collecting the next frame from zero
                self.buf.clear()
                # and forget any half-finished escape
                self.escaped = False
            elif self.escaped:              # the byte after ESC
                # translate it back: 0xDC becomes 0xC0, 0xDD becomes 0xDB (anything else is kept)
                self.buf.append(END if b == ESC_END else ESC if b == ESC_ESC else b)
                # the escape is finished
                self.escaped = False
            # an ESC byte: the next byte is escaped (the 0xDB itself is not stored)
            elif b == ESC:
                self.escaped = True
            elif len(self.buf) < 1000:      # ignore endless garbage
                # an ordinary byte: add it to the frame. Real frames are far below 1000 bytes; the limit
                # protects the memory if noise arrives without any END byte.
                self.buf.append(b)
        # hand back the complete frames
        return frames


# =====================================================================================================
# BLOCK 6 - LINK TO ESP32 A (USB serial)
# open_serial()          opens the COM port without resetting the board.
# serial_task()          runs forever: opens the port (and opens it again if the cable was pulled out),
#                        reads the bytes, and passes every complete frame on.
# handle_serial_frame()  checks one frame (length, CRC, sequence number) and passes its text on.
# send_serial()          puts a text into an ATR frame, wraps it with SLIP and writes it to the port.
# =====================================================================================================
# ---------------------------------------------------------------- link to ESP32 A (USB serial)
# port = "COM11", or "socket://localhost:7000" when simulator.py plays ESP32 A
def open_serial(port):
    # create the port object without opening it yet (do_not_open=True), so DTR/RTS can be set first.
    # 115200 bits per second is the speed, the same as Serial.begin(115200) in station_a.ino.
    # timeout=0: reading never waits; it returns at once with whatever has arrived.
    s = serial.serial_for_url(port, baudrate=115200, timeout=0, do_not_open=True)
    # keep the two control lines released: on ESP32 boards they are wired to the reset and boot pins,
    # so opening the port would otherwise reset ESP32 A
    s.dtr = False   # on ESP32 boards DTR/RTS are wired to reset/boot: keep them released
    s.rts = False
    # now open the port
    s.open()
    # hand the open port back
    return s


# "async def" makes it a task: at every "await" it pauses and lets the other tasks run.
async def serial_task(port):
    """Read ESP32 A's frames from the serial port; reopen the port if the cable is pulled."""
    # this task changes the global variable ser, so it must say so
    global ser
    # one decoder for the whole time (it remembers half-received frames)
    decoder = SlipDecoder()
    # repeat forever
    while True:
        # the port is not open (at start-up, or after the cable was pulled out)...
        if ser is None:
            try:
                # ...so try to open it
                ser = open_serial(port)
                log(f"serial port {port} open")
            # opening failed: wrong COM number, board not plugged in, or another program uses the port
            except serial.SerialException as e:
                # list the ports that do exist, separated by commas ("none" if there are none)
                ports = ", ".join(p.device for p in serial.tools.list_ports.comports()) or "none"
                # tell the user what went wrong (e is the error) and which ports exist
                log(f"cannot open {port} ({e}). Serial ports on this PC: {ports}. Retrying in 3 s")
                # wait 3 s while the other tasks keep running...
                await asyncio.sleep(3)
                # ...then jump back to the start of the loop and try again
                continue
        try:
            # take the bytes that have arrived (up to 4096); returns at once, possibly with none
            data = ser.read(4096)          # whatever has arrived (timeout=0: never waits)
        # reading fails when the USB cable was pulled out and the COM port vanished
        except serial.SerialException:
            log("serial port lost (cable unplugged?)")
            # close what is left of the port
            ser.close()
            # mark it as not open: the next loop round tries to open it again, and monitor_task sees
            # A offline and goes to Fault
            ser = None
            continue
        # give the new bytes to the decoder, and handle each complete frame it finds
        for frame in decoder.feed(data):
            handle_serial_frame(frame)
        # pause 5 ms so the other tasks get their turn and the CPU is not kept 100 % busy
        await asyncio.sleep(0.005)


# frame = the bytes of one complete frame, already un-SLIPped by the decoder
def handle_serial_frame(frame):
    # this function changes rx_seq
    global rx_seq
    try:
        # check the frame, and take out its sequence number and text
        seq, text = parse_atr(frame)
    # parse_atr found a problem (too short, wrong length, bad CRC): the frame is damaged
    except ValueError as e:
        # record it in the log file only (show=False), with the frame's bytes in hexadecimal
        log(f"SERIAL RX frame dropped ({e}): {frame.hex(' ')}", show=False)
        # drop it; ESP32 A sends its message again because no answer comes
        return
    # we already know which number to expect, and this frame carries a different one...
    if rx_seq is not None and seq != rx_seq:
        # ...so frames went missing in between, or A restarted and counts from 0 again: report it
        log(f"SERIAL sequence jump: expected {rx_seq}, got {seq} (frames lost or ESP32 A restarted)")
    # the next frame should carry the following number
    rx_seq = seq + 1
    # record the frame: its number, its text ("!r" adds quotes) and all its bytes in hexadecimal
    log(f"SERIAL RX seq={seq} {text!r}  [{frame.hex(' ')}]", show=False)
    # pass the text on; "A" says who sent it
    on_message("A", text)


# text = the message to send to ESP32 A, e.g. "OK 25" or "START 7 1 10 300"
def send_serial(text):
    # this function changes tx_seq
    global tx_seq
    # the port is not open, so nothing can be sent: record it and stop here (request() will retry or
    # fail, and monitor_task will notice that A is offline)
    if ser is None:
        log(f"cannot send {text!r}: serial port to ESP32 A is not open")
        return
    # build the ATR frame with the next sequence number
    frame = make_atr(tx_seq, text)
    try:
        # wrap it with SLIP and write it to the port
        ser.write(slip_encode(frame))
    # writing failed (for example the cable was pulled out a moment ago)
    except serial.SerialException as e:
        log(f"serial write failed: {e}")
        return
    # record what was sent, in the log file only
    log(f"SERIAL TX seq={tx_seq} {text!r}  [{frame.hex(' ')}]", show=False)
    # the next frame gets the next number
    tx_seq += 1


# =====================================================================================================
# BLOCK 7 - LINK TO ESP32 B (TCP) AND HEALTH CHECKS
# ESP32 B is the TCP client: it connects to the gateway's port 5000. Each message is sent as 2 bytes that
# give the text's length (big-endian), then the text. TCP delivers one long stream of bytes with no
# boundaries, so this length prefix is what tells the receiver where one message ends.
# handle_b()        runs once per connection from B and reads its messages until it disconnects.
# send_tcp()        sends one message to B.
# online()          is a station connected AND heard from in the last 3 s?
# offline_reason()  a clear sentence saying why a station is offline (it becomes the Fault message).
# hotspot_on()      is the laptop's Mobile hotspot on?
# =====================================================================================================
# ---------------------------------------------------------------- link to ESP32 B (TCP)
# The TCP server (started in main) calls this each time ESP32 B connects.
# reader is used to receive bytes from B, writer to send bytes to B.
async def handle_b(reader, writer):
    """ESP32 B connected to our TCP server. Read its length-prefixed messages until it disconnects."""
    # this task changes b_writer
    global b_writer
    # we still hold an older connection from B (e.g. B rebooted and the old one was never closed)...
    if b_writer is not None:
        # ...so close it
        b_writer.close()             # a new connection replaces an old, dead one
    # from now on, messages to B go through this new connection
    b_writer = writer
    # record who connected (peername = B's IP address and port number)
    log(f"ESP32 B connected from {writer.get_extra_info('peername')}")
    try:
        # read messages until the connection breaks
        while True:
            # wait for exactly 2 bytes (the length) and turn them into a number, big-endian
            length = int.from_bytes(await reader.readexactly(2), "big")
            # wait for exactly that many bytes (the text) and turn them into a string
            text = (await reader.readexactly(length)).decode("ascii", "backslashreplace")
            # record it in the log file
            log(f"TCP RX {text!r}", show=False)
            # pass it on; "B" says who sent it
            on_message("B", text)
    # the connection ended: fewer bytes came than expected (IncompleteReadError), or it was reset
    except (asyncio.IncompleteReadError, ConnectionError):
        # nothing special to do here; carry on below
        pass
    # only if this is still the current connection (a newer one may have replaced it meanwhile)...
    if b_writer is writer:
        # ...mark B as not connected
        b_writer = None
        log("ESP32 B disconnected")


# text = the message to send to ESP32 B, e.g. "JOB 25" or "CONFIG 6 5 2 800"
def send_tcp(text):
    # B is not connected, so nothing can be sent: record it and stop here
    if b_writer is None:
        log(f"cannot send {text!r}: ESP32 B is not connected")
        return
    # the text as bytes
    data = text.encode()
    # send the 2 length bytes (big-endian) followed by the text, in one go
    b_writer.write(len(data).to_bytes(2, "big") + data)
    # record it in the log file
    log(f"TCP TX {text!r}", show=False)


# device = "A" or "B". Returns True or False.
def online(device):
    # A counts as connected while its serial port is open; B while its TCP connection exists
    connected = ser is not None if device == "A" else b_writer is not None
    # online = connected AND some message (a heartbeat is enough) arrived less than 3 s ago.
    # time.monotonic() is a clock that never jumps, even if someone changes the PC's time.
    return connected and time.monotonic() - last_seen[device] < OFFLINE_AFTER


# device = "A" or "B". Returns the sentence shown when that station is offline.
def offline_reason(device):
    # A's port is gone: the most likely cause is a pulled-out USB cable
    if device == "A" and ser is None:
        return "ESP32 A is offline: its serial port is gone (USB cable unplugged?)"
    # B's TCP connection closed: B lost power or restarted, or the hotspot went off
    if device == "B" and b_writer is None:
        return "ESP32 B is offline: its TCP connection closed"
    # still connected, but silent for 3 s (the board froze, or the Wi-Fi stalled); ":.0f" = no decimals
    return f"ESP32 {device} is offline: nothing received for {OFFLINE_AFTER:.0f} s"


# Returns True or False.
def hotspot_on():
    """True if this PC owns 192.168.137.1, the address Windows gives itself while the mobile hotspot is on.
    (Binding a socket to an address only works when the address belongs to this PC.)"""
    try:
        # create a network socket ("with" closes it again at the end)...
        with socket.socket() as s:
            # ...and try to attach it to 192.168.137.1 (port 0 = any free port). This only works if
            # this PC has that address, and Windows gives itself that address only while the hotspot is on.
            s.bind((HOTSPOT_IP, 0))
        # it worked: the hotspot is on
        return True
    # binding failed: this PC does not have that address, so the hotspot is off
    except OSError:
        return False


# =====================================================================================================
# BLOCK 8 - RELIABILITY: IDS, THE THREE REPLIES, TIMEOUTS, BOUNDED RETRIES
# Every command or job the gateway sends carries an id ("JOB 25", "START 7 ..."). The station answers
# up to three times with that same id:
#   RCVD <id>             1 DELIVERY:   "your message arrived"
#   OK <id> / BAD <id> .. 2 ACCEPTANCE: "I checked it and will do it" / "I refuse it, because ..."
#   DONE <id> [result]    3 COMPLETION: "finished" (for a JOB the result is PASS or FAIL)
# request() sends, waits up to 1 s for OK/BAD, then waits for DONE. If an answer does not come in time
# it sends the same message again, 3 times at most. The replies arrive in another task (serial_task or
# handle_b), so the two sides meet in a Pending object: on_reply() raises its flags (events) and
# request() waits for them. A reply whose id is no longer pending is "stale" (too late) and ignored.
# =====================================================================================================
# ---------------------------------------------------------------- ids, acknowledgements, retries
class Pending:
    """A command or job we sent and whose replies we are waiting for."""

    # device = "A" or "B"; text = the message that was sent
    def __init__(self, device, text):
        # store both inside the object (two assignments in one line)
        self.device, self.text = device, text
        # an Event is a flag: one task can wait until it is raised, another task raises it with .set()
        self.accepted = asyncio.Event()  # set when OK or BAD arrives
        # a second flag, for DONE
        self.done = asyncio.Event()      # set when DONE arrives
        # the station's reason when it answered BAD ("" = not rejected)
        self.rejected = ""               # the reason, if the station answered BAD
        # the words after "DONE <id>", e.g. "PASS"
        self.result = ""                 # what came after "DONE <id>", e.g. PASS


# device = who to send to, text = the message, msg_id = its id,
# done_timeout = how many seconds to wait for DONE after the OK
async def request(device, text, msg_id, done_timeout):
    """Send a command/job and wait for ACCEPTANCE and COMPLETION; send it again on timeout (bounded).
    Returns the completion result (e.g. "PASS"). Raises RuntimeError if it fails."""
    # create the Pending object and file it under its id, so on_reply() can find it
    p = pending[msg_id] = Pending(device, text)
    # "try ... finally": whatever happens inside (success or error), the "finally" part runs at the end
    try:
        # attempt = 1, 2, 3
        for attempt in range(1, MAX_TRIES + 1):
            # from the 2nd attempt on, record that this is a retry
            if attempt > 1:
                log(f"[{text}] retry {attempt}/{MAX_TRIES}")
            # send the message on the right link: serial for A, TCP for B (an if/else in one line)
            send_serial(text) if device == "A" else send_tcp(text)
            try:
                # wait until OK or BAD arrives, but at most REPLY_TIMEOUT (1 s); otherwise TimeoutError
                await asyncio.wait_for(p.accepted.wait(), REPLY_TIMEOUT)
                # it was BAD: the station refuses. Stop with an error that carries its reason. (No retry:
                # sending the same thing again would be refused again.)
                if p.rejected:
                    raise RuntimeError(f"ESP32 {device} rejected '{text}': {p.rejected}")
                # it was OK: now wait for DONE, at most done_timeout seconds
                await asyncio.wait_for(p.done.wait(), done_timeout)
                # DONE arrived: hand its result (e.g. "PASS") back to the caller
                return p.result
            # OK/BAD or DONE did not come in time...
            except asyncio.TimeoutError:
                # ...record it; the for-loop then sends the message again. The station recognises the
                # repeated id and answers again without doing the work twice.
                log(f"[{text}] timeout: no answer from ESP32 {device}")
        # all 3 tries failed: stop with an error (the caller turns it into a Fault or a refusal)
        raise RuntimeError(f"ESP32 {device} did not answer '{text}' after {MAX_TRIES} tries")
    finally:
        # remove the id from the waiting list
        del pending[msg_id]   # from now on, a late reply for this id is stale and ignored


# device = "A" or "B" (who sent it), text = the message
def on_message(device, text):
    """Every message from a station passes through here."""
    # remember when we last heard from this station (online() uses it)
    last_seen[device] = time.monotonic()
    # split the text into words: "DONE 25 PASS" -> ["DONE", "25", "PASS"]
    words = text.split()
    try:
        # a heartbeat: nothing else to do (last_seen was already updated above)
        if words[0] == "HB":
            return                      # heartbeat: only says "I am alive"
        # every other message carries its id as the 2nd word; int() turns "25" into the number 25
        msg_id = int(words[1])
        # ESP32 A finished a part
        if words[0] == "PART" and device == "A":
            on_part(msg_id)
        # a reply to something we sent
        elif words[0] in ("RCVD", "OK", "BAD", "DONE"):
            # pass on the kind, the id and the remaining words joined again (e.g. "PASS", or BAD's reason)
            on_reply(words[0], msg_id, " ".join(words[2:]))
        # anything else is not part of our protocol
        else:
            log(f"unknown message from ESP32 {device} ignored: {text!r}")
    # IndexError: there was no 2nd word; ValueError: the 2nd word is not a number. Either way it is
    # malformed and ignored.
    except (IndexError, ValueError):
        log(f"malformed message from ESP32 {device} ignored: {text!r}")


# kind = "RCVD", "OK", "BAD" or "DONE"; msg_id = the id it answers; extra = the words after the id
def on_reply(kind, msg_id, extra):
    # find what is waiting for this id (None if nothing is)
    p = pending.get(msg_id)
    # nothing waits for this id: request() already finished or gave up, so this reply is stale
    if p is None:
        log(f"[{kind} {msg_id}] late reply for a finished/unknown id: ignored as stale")
    # 1 DELIVERY: only recorded; request() waits for OK/BAD, not for RCVD
    elif kind == "RCVD":
        log(f"[{p.text}] 1-DELIVERY: arrived at ESP32 {p.device}")
    # 2 ACCEPTANCE
    elif kind == "OK":
        log(f"[{p.text}] 2-ACCEPTANCE: ESP32 {p.device} accepted it")
        # raise the flag: request(), which waits for it, continues
        p.accepted.set()
    # 2 REJECTED
    elif kind == "BAD":
        # keep the reason ("invalid" if the station gave none) before waking request() up
        p.rejected = extra or "invalid"
        log(f"[{p.text}] 2-REJECTED by ESP32 {p.device}: {p.rejected}")
        p.accepted.set()
    else:  # DONE
        # 3 COMPLETION: keep the result (e.g. "PASS")
        p.result = extra
        # record it; the part in brackets adds " -> PASS" only when there is a result
        log(f"[{p.text}] 3-COMPLETION: finished" + (f" -> {extra}" if extra else ""))
        # raise the DONE flag: request() continues and returns the result
        p.done.set()


# =====================================================================================================
# BLOCK 9 - PRODUCTION MODE
# on_part()          ESP32 A hands over a finished part: put it in the queue, or answer FULL.
# inspection_task()  runs forever: while Running, sends the oldest queued part to B and counts the verdict.
# go_fault()         goes to the safe Fault state.
# finish_batch()     writes the batch report and goes back to Idle.
# Full-queue policy = "block production": when the queue is full the gateway answers FULL, and ESP32 A
# holds the part and offers it again every 100 ms, so production pauses by itself until there is room.
# =====================================================================================================
# ---------------------------------------------------------------- production mode
# part_id = the id ESP32 A gave the part (from the block of ids the gateway sent it in START)
def on_part(part_id):
    """ESP32 A hands over a finished part."""
    # a short name for the current batch
    b = batch
    # refuse the part if there is no batch, or the line is neither Running nor Paused (e.g. Fault), or
    # the id is outside this batch's block of ids (first <= part_id <= last checks that it is inside)
    if b is None or state not in ("Running", "Paused") or not b["first"] <= part_id <= b["last"]:
        # tell A it is refused; A then stops producing
        send_serial(f"BAD {part_id}")
        log(f"[PART {part_id}] refused: no running batch expects it")
        return
    # is this the first time this part arrives? (A may send the same part again)
    first_time = part_id not in b["delivered"]
    # remember that it arrived (adding an id that is already in a set changes nothing)
    b["delivered"].add(part_id)
    # 1 DELIVERY: the frame passed the CRC check in handle_serial_frame()
    if first_time:
        log(f"[PART {part_id}] 1-DELIVERY: frame from ESP32 A arrived with a good CRC")
    # DUPLICATE: the part was already accepted earlier...
    if part_id in b["queued_at"]:              # A sent it again because our OK got lost
        log(f"[PART {part_id}] duplicate: already queued, not queued twice")
        # ...so answer OK again (A needs it to move on), but do NOT put it in the queue a second time
        send_serial(f"OK {part_id}")
        return
    # no room in the queue
    if len(queue) >= b["capacity"]:            # FULL-QUEUE POLICY: block production
        # record it only the first time, not every 100 ms while A keeps asking
        if first_time:
            log(f"[PART {part_id}] queue FULL ({len(queue)}/{b['capacity']}): production blocked, A holds the part")
        # answer FULL: A keeps the part and asks again later
        send_serial(f"FULL {part_id}")
        return
    # there is room: add the part at the end of the queue
    queue.append(part_id)
    # note when it entered the queue (for the CSV's "time in system", and for the duplicate check above)
    b["queued_at"][part_id] = time.monotonic()
    # 2 ACCEPTANCE: record it with the queue's fill level, e.g. (2/3)
    log(f"[PART {part_id}] 2-ACCEPTANCE: queued ({len(queue)}/{b['capacity']})")
    # tell A the part was accepted, so it can start making the next one
    send_serial(f"OK {part_id}")


async def inspection_task():
    """While Running, send the queued parts to ESP32 B one at a time."""
    # this task changes inspecting
    global inspecting
    # repeat forever
    while True:
        # look 50 times a second (and let the other tasks run in between)
        await asyncio.sleep(0.02)
        # nothing to do unless the line is Running and a part is waiting (while Paused, parts stay queued)
        if state != "Running" or not queue:
            continue
        # keep a reference to this batch, to notice later if it was stopped while B was working
        b = batch
        # take the oldest part out of the queue (first in, first out)
        part_id = queue.popleft()
        # the operator page shows which part B is working on
        inspecting = part_id
        try:
            # send "JOB <id>" to B and wait for the verdict. The job id is the part id. B needs inspect_ms
            # to inspect, so wait for DONE up to inspect_ms (turned into seconds) + 2 s of margin.
            verdict = await request("B", f"JOB {part_id}", part_id, b["inspect_ms"] / 1000 + 2)
        # B did not answer after 3 tries, or refused the job
        except RuntimeError as e:
            # go to the safe state
            go_fault(str(e))
            continue
        # in every case (success or error), B is no longer inspecting this part
        finally:
            inspecting = None
        # the batch was stopped (or replaced by a new one) while B was inspecting: don't count the result
        if batch is not b or state not in ("Running", "Paused"):
            log(f"[JOB {part_id}] result {verdict} ignored: the batch was stopped")
            continue
        # B must answer PASS or FAIL; anything else is an error
        if verdict not in ("PASS", "FAIL"):
            go_fault(f"ESP32 B sent an invalid verdict {verdict!r} for part {part_id}")
            continue
        # count it: one more "accepted" for PASS, one more "rejected" for FAIL
        b["accepted" if verdict == "PASS" else "rejected"] += 1
        # the time from entering the queue until now, in milliseconds
        time_ms = (time.monotonic() - b["queued_at"][part_id]) * 1000
        # one CSV line: batch number, part id, verdict, time (":.0f" = no decimals)
        csv_file.write(f"{b['no']},{part_id},{verdict},{time_ms:.0f}\n")
        # save it to the disk now
        csv_file.flush()
        # every part of the batch inspected? Then the batch is complete
        if b["accepted"] + b["rejected"] == b["target"]:
            finish_batch("complete")


# reason = the sentence explaining what went wrong
def go_fault(reason):
    """Safe state: stop sending jobs and refuse new parts (which makes ESP32 A stop)."""
    # this function changes state and fault_reason
    global state, fault_reason
    # a Fault only matters while a batch is active; when Idle, or already in Fault, do nothing
    if state not in ("Running", "Paused"):
        return
    # switch to Fault and remember why. From now on inspection_task sends no jobs (it needs Running),
    # and on_part() answers BAD to new parts (it needs Running or Paused), which makes ESP32 A stop.
    state, fault_reason = "Fault", reason
    # tell the operator; the batch stays until the operator presses Stop
    log(f"FAULT: {reason}. Production halted - press Stop to end the batch.")


# how = how the batch ended, e.g. "complete" or "stopped by operator"
def finish_batch(how):
    # this function changes all four of these
    global state, batch, fault_reason, last_report
    b = batch
    # if there is a batch, make its report
    if b:
        # the report: batch number, how it ended, the target, how many parts entered the queue, and how
        # many were inspected, accepted and rejected
        last_report = {"batch": b["no"], "result": how, "target": b["target"], "produced": len(b["queued_at"]),
                       "inspected": b["accepted"] + b["rejected"], "accepted": b["accepted"], "rejected": b["rejected"]}
        # record it as "batch=1, result=complete, ..." (items() gives each name together with its value)
        log(f"BATCH {b['no']} REPORT: " + ", ".join(f"{k}={v}" for k, v in last_report.items()))
    # back to Idle: no batch, no fault
    state, batch, fault_reason = "Idle", None, ""
    # empty the queue (parts still waiting there are dropped)
    queue.clear()


# =====================================================================================================
# BLOCK 10 - OPERATOR COMMANDS
# The web server (Block 11) calls these when a button is pressed. Each one first checks that the
# command makes sense right now; if not, it raises ValueError and the operator sees the message. Then it
# records ACCEPTANCE, sends the command to the station with request() and waits for its DONE.
# p = the parameters the page sent, e.g. {"action": "start", "cmd_id": "...", "target": "10", ...}
# =====================================================================================================
# ---------------------------------------------------------------- operator commands
# records event 2 (ACCEPTANCE) of an operator command
def op_accepted(p):
    log(f"[operator {p['action']} {p['cmd_id']}] 2-ACCEPTANCE: valid, executing")


async def op_start(p):
    # this function changes these three
    global state, batch, batch_count
    # a batch can only start from Idle
    if state != "Idle":
        raise ValueError(f"cannot start while {state}: press Stop first")
    # read the values from the page and turn them into whole numbers (int). A missing value raises
    # KeyError and a value that is not a number raises ValueError; command() turns both into a refusal.
    target, capacity, cycle_ms = int(p["target"]), int(p["capacity"]), int(p["cycle_ms"])
    n, k, inspect_ms = int(p["N"]), int(p["K"]), int(p["inspect_ms"])
    # check the gateway's own limits (N, K and inspect_ms are checked by ESP32 B itself, see CONFIG below)
    if not (1 <= target <= 1000 and 1 <= capacity <= 100 and 50 <= cycle_ms <= 60000):
        raise ValueError("need target 1-1000, capacity 1-100, cycle time 50-60000 ms")
    # both stations must be online; looping over "AB" gives "A", then "B"
    for device in "AB":
        if not online(device):
            raise ValueError(f"ESP32 {device} is offline")
    # every check passed: record ACCEPTANCE
    op_accepted(p)
    # 1) give ESP32 B the examiner's rule; B itself checks that the values are valid
    # a fresh id for the CONFIG command
    cmd_id = new_ids()
    # send "CONFIG <id> <N> <K> <inspect_ms>" to B and wait for OK and DONE. If B answers BAD (e.g. N = 0),
    # request() raises RuntimeError and the start is refused with B's reason.
    await request("B", f"CONFIG {cmd_id} {n} {k} {inspect_ms}", cmd_id, REPLY_TIMEOUT)
    # 2) reserve one id per part, then start ESP32 A
    # reserve "target" ids in a row: the parts will be numbered first ... first+target-1
    first = new_ids(target)
    # one more batch
    batch_count += 1
    # create the batch: its settings, its id range, and empty counters.
    # delivered = the set of part ids that arrived; queued_at = {part id: when it entered the queue}
    batch = {"no": batch_count, "target": target, "capacity": capacity, "cycle_ms": cycle_ms,
             "inspect_ms": inspect_ms, "N": n, "K": k, "first": first, "last": first + target - 1,
             "delivered": set(), "queued_at": {}, "accepted": 0, "rejected": 0}
    # start with an empty queue
    queue.clear()
    # Running already now, so on_part() accepts the parts ESP32 A sends right after START
    state = "Running"
    # a fresh id for the START command
    cmd_id = new_ids()
    try:
        # tell A "START <id> <first part id> <how many parts> <cycle time>" and wait for OK and DONE
        await request("A", f"START {cmd_id} {first} {target} {cycle_ms}", cmd_id, REPLY_TIMEOUT)
    # A did not confirm START...
    except RuntimeError:
        # ...so undo: back to Idle, with no batch...
        state, batch = "Idle", None
        # ...and pass the same error on (command() shows it to the operator)
        raise
    log(f"BATCH {batch_count} running: parts {first}..{first + target - 1}")
    # this text goes back to the page as the answer
    return f"batch {batch_count} started"


async def op_pause(p):
    global state
    # only a running batch can be paused
    if state != "Running":
        raise ValueError(f"cannot pause while {state}")
    op_accepted(p)
    # a fresh id for the PAUSE command
    cmd_id = new_ids()
    try:
        # tell A to stop making parts, and wait for OK and DONE
        await request("A", f"PAUSE {cmd_id}", cmd_id, REPLY_TIMEOUT)
    # A did not confirm: the line is in an unknown condition, so go to the safe state...
    except RuntimeError as e:
        go_fault(str(e))
        # ...and pass the error on to the page
        raise
    # A confirmed: Paused (inspection_task stops sending jobs; parts already queued wait)
    state = "Paused"
    return "paused"


async def op_resume(p):
    global state
    # only a paused batch can be resumed
    if state != "Paused":
        raise ValueError(f"cannot resume while {state}")
    op_accepted(p)
    # a fresh id for the RESUME command
    cmd_id = new_ids()
    try:
        # tell A to continue making parts, and wait for OK and DONE
        await request("A", f"RESUME {cmd_id}", cmd_id, REPLY_TIMEOUT)
    # A did not confirm: go to the safe state and pass the error on
    except RuntimeError as e:
        go_fault(str(e))
        raise
    # A confirmed: Running again (inspection_task starts sending jobs again)
    state = "Running"
    return "running again"


async def op_stop(p):
    # nothing to stop
    if state == "Idle":
        raise ValueError("already Idle")
    op_accepted(p)
    # a fresh id for the STOP command
    cmd_id = new_ids()
    try:
        # tell A to stop the batch, and wait for OK and DONE
        await request("A", f"STOP {cmd_id}", cmd_id, REPLY_TIMEOUT)
    # A did not confirm (e.g. its cable is unplugged). Stop must always work, because it is the way out
    # of Fault, so the batch is ended anyway.
    except RuntimeError as e:
        log(f"ESP32 A did not confirm STOP ({e}); stopping the batch anyway")
    # write the report and go back to Idle
    finish_batch("stopped by operator")
    return "stopped"


# =====================================================================================================
# BLOCK 11 - WEB SERVER (HTTP + WEBSOCKET) AND THE MONITOR
# The browser uses three addresses ("routes", connected to functions in main()):
#   GET  /              -> page()       sends operator.html, the page itself
#   POST /api/<action>  -> command()    a button press: start, pause, resume or stop
#   GET  /ws            -> websocket()  a connection that stays open; the gateway pushes the status into it
# monitor_task() runs forever: twice a second it checks the hotspot and both stations, then sends the
# status (built by make_status()) to every open page.
# Each handler receives "request" (what the browser asked for) and returns the response.
# =====================================================================================================
# ---------------------------------------------------------------- web server (HTTP + WebSocket)
async def page(request):
    # send the file operator.html; "no-cache" tells the browser to fetch the newest version every time
    return web.FileResponse("operator.html", headers={"Cache-Control": "no-cache"})


async def command(request):
    """POST /api/start|pause|resume|stop with JSON {"cmd_id": ..., ...}."""
    # the <action> part of the address, e.g. "start" for /api/start
    action = request.match_info["action"]
    # find the function for this action in a dict; .get() gives None for an unknown action
    handler = {"start": op_start, "pause": op_pause, "resume": op_resume, "stop": op_stop}.get(action)
    # unknown action: answer "404 Not Found"
    if handler is None:
        raise web.HTTPNotFound()
    try:
        # read the JSON the page sent, e.g. {"cmd_id": "...", "target": 10, ...}, as a dict
        params = await request.json()
    # it was not valid JSON: continue with no parameters (the checks below will refuse the command)
    except ValueError:
        params = {}
    # the command's id as text ("" if missing); the page gives every button press a new cmd_id
    cmd_id = str(params.get("cmd_id", ""))
    # without an id a repeated command could not be recognised: refuse with "400 Bad Request"
    if not cmd_id:
        return web.json_response({"ok": False, "message": "cmd_id missing"}, status=400)
    # DUPLICATE: this cmd_id was received before (e.g. the browser sent the request again)
    if cmd_id in operator_answers:             # same command received twice: do it only once
        log(f"[operator {action} {cmd_id}] duplicate: not executed again")
        # give the same answer as the first time, without executing the command again
        return web.json_response(operator_answers[cmd_id])
    # note it as "being executed", so a copy that arrives meanwhile is not executed as well
    operator_answers[cmd_id] = {"ok": False, "message": "still being executed"}
    # 1 DELIVERY: the request arrived
    log(f"[operator {action} {cmd_id}] 1-DELIVERY: request arrived")
    # add the action and the id to the parameters (op_accepted() writes them in the log)
    params["action"], params["cmd_id"] = action, cmd_id
    try:
        # run the command (op_start, op_pause, ...) and wait until it finishes; its returned text
        # becomes the message for the operator
        answer = {"ok": True, "message": await handler(params)}
    # the command was refused: ValueError from its checks, KeyError for a missing value, RuntimeError
    # when a station did not answer or answered BAD
    except (ValueError, KeyError, RuntimeError) as e:
        answer = {"ok": False, "message": str(e)}
    # 3 COMPLETION if it worked, REFUSED with the reason if not
    log(f"[operator {action} {cmd_id}] " + (f"3-COMPLETION: {answer['message']}" if answer["ok"] else f"REFUSED: {answer['message']}"))
    # remember the final answer, for duplicates of this command
    operator_answers[cmd_id] = answer
    # send the answer to the page as JSON, e.g. {"ok": true, "message": "batch 1 started"}
    return web.json_response(answer)


async def websocket(request):
    # create the WebSocket answer...
    ws = web.WebSocketResponse()
    # ...and complete the handshake with the browser: the connection is now open
    await ws.prepare(request)
    # add it to the open pages, so monitor_task() sends it the status
    clients.add(ws)
    # wait for messages from the browser until it closes the page (it never sends any, so this just waits)
    async for _ in ws:    # we only send; just wait here until the browser closes
        pass
    # the page was closed: remove it
    clients.discard(ws)
    return ws


# Returns everything the operator page shows, as one dict.
def make_status():
    b = batch
    # the batch information; stays None when no batch is active
    info = None
    if b:
        # copy only the batch fields the page shows (the page does not need the sets and dicts inside)
        info = {k: b[k] for k in ("no", "target", "capacity", "cycle_ms", "inspect_ms", "N", "K",
                                  "first", "last", "accepted", "rejected")}
        # how many parts entered the queue so far
        info["produced"] = len(b["queued_at"])
    # state, fault reason, A and B online, hotspot, batch, queue contents, part being inspected,
    # last report and the last 20 events
    return {"state": state, "fault": fault_reason, "A": online("A"), "B": online("B"), "hotspot": hotspot, "batch": info,
            "queue": list(queue), "inspecting": inspecting, "report": last_report, "log": list(recent)}


async def monitor_task():
    """Twice a second: check the hotspot and that both stations are alive, then push the status to every browser."""
    # this task changes hotspot
    global hotspot
    # repeat forever
    while True:
        # every half second
        await asyncio.sleep(0.5)
        # check the hotspot now
        now_on = hotspot_on()
        # record it only when it changes, not every half second
        if now_on != hotspot:
            hotspot = now_on
            # it just came on
            if hotspot:
                log(f"laptop mobile hotspot is ON: ESP32 B and the operator PC reach this laptop at {HOTSPOT_IP} "
                    f"(operator page http://{HOTSPOT_IP}:{HTTP_PORT})")
            # it just went off (or was off at start-up)
            else:
                log(f"laptop mobile hotspot is OFF (no address {HOTSPOT_IP}): ESP32 B cannot connect. "
                    "Turn it on in Settings > Network & internet > Mobile hotspot")
        # a station that is offline -> Fault (go_fault does nothing when no batch is active)
        for device in "AB":
            if not online(device):
                go_fault(offline_reason(device))
        # turn the status into JSON text, once for all pages
        status = json.dumps(make_status())
        # send it to every open page; list(clients) is a copy, because the set may change during the loop
        for ws in list(clients):
            try:
                await ws.send_str(status)
            # that page is gone (tab closed, network lost): forget it
            except Exception:
                clients.discard(ws)


# =====================================================================================================
# BLOCK 12 - START-UP
# main() reads the command line, opens the log files, starts the web server (port 8080) and the TCP
# server for ESP32 B (port 5000), then runs the three forever-tasks side by side.
# The last lines start main() when the file is run, and end quietly on Ctrl + C.
# =====================================================================================================
async def main():
    # main() opens these two files, so it changes the global variables
    global log_file, csv_file
    # sys.argv = the words typed after "python", e.g. ["gateway.py", "COM11"]. Fewer than 2 = no port:
    if len(sys.argv) < 2:
        # print the description at the top of this file (it includes how to start the gateway)...
        print(__doc__)
        # ...and the serial ports that exist, to help choose one
        print("Serial ports on this PC:", ", ".join(p.device for p in serial.tools.list_ports.comports()) or "none")
        # then stop
        return
    # the port, e.g. "COM11" or "socket://localhost:7000"
    port = sys.argv[1]
    # if the terminal cannot show a character, print "?" instead of crashing
    sys.stdout.reconfigure(errors="replace")
    # work in this file's folder, wherever the gateway was started from
    os.chdir(os.path.dirname(os.path.abspath(__file__)))   # logs/ and next_id.txt live next to this file
    # create the logs folder (no error if it already exists)
    os.makedirs("logs", exist_ok=True)
    # the start time as text, e.g. "20261026_140410", used in both file names
    session = time.strftime("%Y%m%d_%H%M%S")
    # open the log file for writing (UTF-8 is a text encoding that can store any character)
    log_file = open(f"logs/gateway_{session}.log", "w", encoding="utf-8")
    # open the CSV file...
    csv_file = open(f"logs/parts_{session}.csv", "w", encoding="utf-8")
    # ...and write its first line: the column names
    csv_file.write("batch,part_id,verdict,time_in_system_ms\n")

    # create the web application
    app = web.Application()
    # route: GET / -> page()
    app.router.add_get("/", page)
    # route: GET /ws -> websocket()
    app.router.add_get("/ws", websocket)
    # route: POST /api/<anything> -> command(); {action} captures the last part of the address
    app.router.add_post("/api/{action}", command)
    # the runner runs the application on a network address
    runner = web.AppRunner(app)
    await runner.setup()
    # listen on port 8080 on all of this PC's addresses ("0.0.0.0"): localhost, the hotspot address, ...
    await web.TCPSite(runner, "0.0.0.0", HTTP_PORT).start()
    # start the TCP server for ESP32 B on port 5000; each new connection runs handle_b()
    await asyncio.start_server(handle_b, "0.0.0.0", TCP_PORT)
    log(f"gateway ready. Operator page: http://localhost:{HTTP_PORT}  ESP32 B: TCP port {TCP_PORT}  ESP32 A: {port}")
    # run the three forever-tasks at the same time; gather waits for all of them (they never finish)
    await asyncio.gather(serial_task(port), inspection_task(), monitor_task())


# True when this file is run directly ("python gateway.py COM11"), but not when another file imports it.
# (simulator.py imports the framing functions from gateway.py, and then the gateway must not start.)
if __name__ == "__main__":
    try:
        # start asyncio and run main() until it ends
        asyncio.run(main())
    # Ctrl + C in the terminal raises KeyboardInterrupt: end quietly instead of showing an error
    except KeyboardInterrupt:
        print("gateway stopped")
