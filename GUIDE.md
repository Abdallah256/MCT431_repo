# MCT431 Milestone 1: the whole project explained from zero

This guide assumes you know nothing about networks. Every idea is explained before it is used.
Read it top to bottom once, with the code open next to it.

**Contents**

1. [The story in one paragraph](#1-the-story-in-one-paragraph)
2. [The four devices and the links between them](#2-the-four-devices-and-the-links-between-them)
3. [Basic ideas you need](#3-basic-ideas-you-need)
4. [The messages (message specification)](#4-the-messages-message-specification)
5. [Making it reliable](#5-making-it-reliable)
6. [Production mode: batch, queue, states](#6-production-mode-batch-queue-states)
7. [One part's journey in the real log](#7-one-parts-journey-in-the-real-log)
8. [The code, file by file](#8-the-code-file-by-file)
9. [Running it](#9-running-it)
10. [Collecting the evidence](#10-collecting-the-evidence)
11. [Demo script and test checklist](#11-demo-script-and-test-checklist)
12. [Requirement → where it is done](#12-requirement--where-it-is-done)
13. [What is left for Milestone 2](#13-what-is-left-for-milestone-2)
14. [Questions the examiner may ask](#14-questions-the-examiner-may-ask)
15. [Glossary](#15-glossary)

---

## 1. The story in one paragraph

We build a tiny **pretend factory**. **ESP32 A** "makes" a part every *cycle time*. A part is only a
number (part 17, part 18, ...), nothing physical. A hands each part to the **gateway** (a PC) over a
**USB cable**. The gateway keeps waiting parts in a line (the **queue**) and sends them one at a time over
**Wi-Fi** to **ESP32 B**. B "inspects" a part: it waits the *inspection time*, then applies a math rule:
the part **FAILS if (part_id + K) mod N == 0**, otherwise it **PASSES**. B sends the verdict back. An
**operator** watches and controls everything from a **web page**. The machines are fake on purpose.
The course is about the *communication*: framing, error checks, acknowledgements, retries and evidence
(Requirement XI).

---

## 2. The four devices and the links between them

```
                     Operator PC (any web browser)
                     opens http://<gateway-ip>:8080
                              |   HTTP      : Start / Pause / Resume / Stop  (one request per button press)
                              |   WebSocket : live status pushed twice a second
                              |   (Wi-Fi or Ethernet)
                              v
+--------------+  USB cable   +--------------------------------+  Wi-Fi, TCP port 5000  +--------------+
|   ESP32 A    |<------------>|   GATEWAY (PC or Raspberry Pi) |<---------------------->|   ESP32 B    |
|  production  | serial 115200|   gateway.py                   |  text messages with a  |  inspection  |
|   station    | SLIP framing |   queue, states, ids, retries, |  2-byte length prefix  |   station    |
| station_a.ino| ATR + CRC-16 |   operator web page, logs/     |                        | station_b.ino|
+--------------+              +--------------------------------+                        +--------------+
   WIRED link                                                                              WIRELESS link
```

| Link | Medium | What travels on it | Who starts the connection |
|---|---|---|---|
| ESP32 A ↔ gateway | USB cable (wired, point-to-point) | short texts in **ATR frames** with CRC and sequence numbers, separated by **SLIP** | nobody, a cable is always "connected" |
| ESP32 B ↔ gateway | Wi-Fi | short texts with a **2-byte length** in front, over **TCP** | **B** (client) connects to the gateway (server) on port 5000 |
| Operator ↔ gateway | Wi-Fi or Ethernet | **HTTP** commands and a **WebSocket** status stream | the browser (client) connects to the gateway (server) on port 8080 |

**Why is the gateway the server?** A server must have an address the others can find. The gateway laptop
runs the Wi-Fi hotspot, so its address is always `192.168.137.1`. ESP32 B gets a different address each
time, so B calls the gateway, not the other way around.

**Who provides the Wi-Fi?** The gateway laptop itself, with Windows **Mobile hotspot**. The laptop makes
its own Wi-Fi network called `MCT431-GW`; ESP32 B and the operator PC join it. The team owns its own
network, no phone hotspot or router is needed, and the laptop's address on it is always `192.168.137.1`.
The project description recommends this. Section 9.3 shows how to set it up.

---

## 3. Basic ideas you need

### 3.1 Bytes and hexadecimal

Everything sent over any link is a sequence of **bytes**. A byte is 8 bits, a number from 0 to 255.
Engineers write bytes in **hexadecimal** ("hex", base 16), as two characters from `00` to `FF`:
`0x00` = 0, `0x0A` = 10, `0xC0` = 192, `0xFF` = 255.

Text is also bytes. In **ASCII**, every character has a number: `P` = `0x50`, `A` = `0x41`, space = `0x20`,
`1` = `0x31`, `7` = `0x37`. So the text `PART 17` is the 7 bytes `50 41 52 54 20 31 37`.

### 3.2 Big-endian

A number bigger than 255 needs several bytes. **Big-endian** means "send the big end first".
The 2-byte number 7 is sent as `00 07`. The 4-byte number 5 is sent as `00 00 00 05`. The project
description requires big-endian for the ATR record.

### 3.3 What a protocol is

A **protocol** is a set of agreed rules: what the bytes mean, who speaks when, and what to do when
something goes wrong. Two devices can only talk if they follow the same protocol. For Milestone 1 we
designed our own small protocol ("custom application messages"). Section 4 is its full specification.

### 3.4 Serial communication over USB (the link to ESP32 A)

An ESP32 development board has a small USB-to-serial chip next to the USB connector. On Windows the
board shows up as a **COM port** (for example `COM11`). Bytes go one after another, at an agreed speed:
**115200 baud**, about 11,500 bytes per second. A serial link joins exactly two devices
(**point-to-point**), and it is **wired**.

The problem: a serial link is just a **stream of bytes**. It has no idea where one message ends and the
next begins. If the receiver starts listening in the middle of a message, or one byte is lost, it can
no longer tell the messages apart. We need **framing**.

### 3.5 Framing with SLIP

**SLIP** (Serial Line Internet Protocol, RFC 1055) is a very simple framing rule:

* Put the special byte **`C0`** (called END) after every frame. We also put one before it.
* If the byte `C0` appears inside the data, send the two bytes `DB DC` instead.
* If the byte `DB` (called ESC) appears inside the data, send `DB DD` instead.

So `C0` **only ever means "frame boundary"**. The receiver collects bytes until it sees `C0`, and that
is exactly one frame. If it sees garbage (for example the ESP32's boot messages), the garbage becomes one
bad frame. The CRC check below throws it away, and the next `C0` brings the receiver back in step.

```
on the wire:   C0 | 00 00 00 00 00 05 00 06 50 41 52 54 20 32 BE 84 | C0
                    \______________________ one ATR frame ________/
```

### 3.6 The ATR frame: header, CRC and sequence number

Inside the SLIP boundaries, every frame has the **Application Test Record (ATR)** layout from the
project description:

| Field | Bytes | Meaning in our project |
|---|---|---|
| `test_id` | 2 | always `0` = "normal production message" (benchmarks in Milestone 2 use other values) |
| `seq` | 4 | the sender's frame counter: 0, 1, 2, ... |
| `payload_len` | 2 | how many payload bytes follow |
| `payload` | `payload_len` | our message as ASCII text, for example `PART 2` |
| `crc16` | 2 | error check over header + payload |

A real frame from the log, decoded:

```
00 00 | 00 00 00 05 | 00 06 | 50 41 52 54 20 32 | BE 84
test 0  seq = 5       6 bytes  P  A  R  T     2    CRC = 0xBE84
```

**CRC (Cyclic Redundancy Check).** The sender computes a 16-bit "fingerprint" of all the header and
payload bytes and adds it at the end. The receiver computes the fingerprint again. If even one bit was
damaged on the way, the two fingerprints differ (almost always), and the frame is **dropped**. We use
CRC-16/CCITT (polynomial `0x1021`, start value `0xFFFF`). Its standard check value is
`crc16("123456789") = 0x29B1`, and our code gives exactly that (we tested it). The CRC detects
*accidents*. It is **not** security: anyone can compute a valid CRC.

**Sequence number.** Each sender numbers its frames 0, 1, 2, ... The gateway remembers which number
should come next from ESP32 A. If a number is skipped, frames were lost (or A restarted), and the gateway
logs `SERIAL sequence jump`. The CRC tells you *a frame is damaged*. The sequence number tells you
*a frame is missing*.

**Why use the ATR layout already in Milestone 1?** Because Milestone 2 benchmarks every protocol with
this same record, so the serial framing code is already done.

### 3.7 Wi-Fi, IP addresses and ports

**Wi-Fi** is a network cable made of radio. Every device on a network has an **IP address**, for example
`192.168.137.1` (like a building's street address). One device runs many programs, so a **port** number
chooses the program (like an apartment number). Our gateway uses port **5000** for ESP32 B and port
**8080** for the web page. The ESP32 only works on **2.4 GHz** Wi-Fi, not 5 GHz.

### 3.8 TCP and length-prefix framing (the link to ESP32 B)

**TCP** gives two programs a reliable, ordered **byte stream**. TCP resends lost network packets by
itself. But like serial, TCP is a *stream*: two of our messages can arrive glued together, or one can
arrive in two pieces. So we frame again, this time with a **length prefix**: before each message we send
2 bytes (big-endian) that say how long it is.

```
00 05 | 4A 4F 42 20 32          = length 5, then "JOB 2"
```

The receiver reads 2 bytes, learns the length, then reads exactly that many bytes. That is one message.

**Why not SLIP here too?** TCP never delivers damaged or lost bytes, so we do not need SLIP's
re-synchronising. A length prefix is simpler, and Milestone 1 asks for it.

**Important:** TCP being reliable does **not** mean the job was done. TCP only proves the bytes reached
the other computer. It says nothing about whether B's program understood the message, agreed to do it,
or finished it. That is why we add our own replies (section 5).

### 3.9 HTTP, WebSocket and JSON (the operator link)

* **HTTP** is how browsers talk to web servers: the browser sends one *request*, the server sends one
  *response*. Pressing **Start** sends `POST /api/start` with the settings; the gateway answers
  `{"ok": true, "message": "batch 1 started"}`.
* **WebSocket** is a connection that **stays open**, so the server can push data whenever it wants.
  The gateway pushes the full status twice a second, and the page updates live without refreshing.
* **JSON** is a text format for data: `{"state": "Running", "A": true}`.

### 3.10 Client and server

A **server** waits for others to connect. A **client** connects to a server. The gateway is a server
twice: a TCP server for ESP32 B and a web server for the browser.

---

## 4. The messages (message specification)

**One rule for every message:** a short ASCII text: a **WORD**, then an **id**, then values, separated by
spaces. The texts are the same on both links; only the "envelope" differs (serial: ATR + SLIP; TCP:
2-byte length).

### 4.1 ESP32 A ↔ gateway (USB serial)

| Direction | Message | Meaning |
|---|---|---|
| gateway → A | `START <id> <first_part> <count> <cycle_ms>` | make parts `first_part` ... `first_part+count-1`, one every `cycle_ms` |
| gateway → A | `PAUSE <id>` / `RESUME <id>` / `STOP <id>` | stop making parts / continue / abandon the batch |
| A → gateway | `RCVD <id>`, then `OK <id>` (or `BAD <id>`), then `DONE <id>` | the three answers to every command (section 5.1) |
| A → gateway | `PART <part_id>` | "here is a finished part" |
| gateway → A | `OK <part_id>` | part taken into the queue: the hand-off is done |
| gateway → A | `FULL <part_id>` | queue is full: keep the part and ask again in 100 ms (production is blocked) |
| gateway → A | `BAD <part_id>` | part refused (no running batch, or Fault): A stops producing |
| A → gateway | `HB` | heartbeat, every 1 s: "I am alive" |

### 4.2 ESP32 B ↔ gateway (TCP port 5000)

| Direction | Message | Meaning |
|---|---|---|
| gateway → B | `CONFIG <id> <N> <K> <inspect_ms>` | the examiner's rule and inspection time. B checks: 1 ≤ N ≤ 10000, 0 ≤ K ≤ 10000, 0 ≤ inspect_ms ≤ 60000 |
| gateway → B | `JOB <part_id>` | inspect this part (the job id **is** the part id) |
| B → gateway | `RCVD <id>` | 1 · DELIVERY: the message arrived |
| B → gateway | `OK <id>` or `BAD <id> <reason>` | 2 · ACCEPTANCE: valid, I will do it / invalid, I will not |
| B → gateway | `DONE <id>` or `DONE <part_id> PASS\|FAIL` | 3 · COMPLETION: rule applied / inspection finished, with the verdict |
| B → gateway | `HB` | heartbeat, every 1 s |

### 4.3 Operator ↔ gateway (port 8080)

| Request | Body (JSON) | Answer |
|---|---|---|
| `GET /` | none | the operator page `operator.html` |
| `POST /api/start` | `cmd_id, target, capacity, cycle_ms, inspect_ms, N, K` | `{"ok": true/false, "message": "..."}` |
| `POST /api/pause`, `/api/resume`, `/api/stop` | `cmd_id` | same |
| `GET /ws` (WebSocket) | none | every 0.5 s: `state, fault, A, B, hotspot, batch{...}, queue, inspecting, report, log` |

### 4.4 Where the ids come from

The gateway has **one counter** for every id. It is saved in `next_id.txt`, so ids never repeat, even
after a restart. At Start, the gateway takes one id for CONFIG, then **reserves a block** of ids for the
parts, then one id for START. In the log below: `CONFIG 1`, parts `2..11`, `START 12`.

Because **the job id is the part id**, the same number travels unchanged across both protocols:
`PART 17` (USB serial) → `JOB 17` (TCP) → `DONE 17 FAIL` (TCP). Requirement VII asks for exactly this.

---

## 5. Making it reliable

### 5.1 The three events: delivery, acceptance, completion

Requirement VII says that for every command and job we must report three **separate** events, never one
merged "success":

| | 1 · DELIVERY: it arrived | 2 · ACCEPTANCE: understood, valid, will do | 3 · COMPLETION: finished, with result |
|---|---|---|---|
| Command to A (`START/PAUSE/RESUME/STOP`) | A sends `RCVD id` | A sends `OK id` (or `BAD id`) | A sends `DONE id` once its state has changed |
| `CONFIG` to B | B sends `RCVD id` | B checked N, K, time: `OK id` or `BAD id reason` | B sends `DONE id`: the rule is active |
| `JOB` to B | B sends `RCVD part` | B is free and configured, inspection starts: `OK part` | after `inspect_ms`: `DONE part PASS/FAIL` |
| `PART` from A | gateway got a frame with a good CRC | gateway put it in the queue (sends `OK`) | the verdict for that part comes back from B |
| Operator command | gateway logs "request arrived" | values valid, state allows it | the stations confirmed; answer sent; new state on the WebSocket |

The gateway writes each event as its own log line, for example `[JOB 2] 1-DELIVERY`,
`[JOB 2] 2-ACCEPTANCE`, `[JOB 2] 3-COMPLETION: finished -> FAIL`.

The `N=0` test shows why the events must be separate: `CONFIG` **was delivered** (`RCVD`) but **not
accepted** (`BAD ... N must be 1..10000`).

### 5.2 Timeouts and bounded retries

A **timeout** is "how long I wait for an answer before I assume it is lost". A **retry** is "send it
again". **Bounded** means "a fixed number of times, then give up and report a fault", never forever.

| Who waits | For what | Timeout | Tries |
|---|---|---|---|
| gateway | `OK`/`BAD` for any command or job | 1 s | 3, then **Fault** |
| gateway | `DONE` for a command | 1 s | (inside the same 3 tries) |
| gateway | `DONE` for a job | inspection time + 2 s | (inside the same 3 tries) |
| ESP32 A | `OK`/`FULL` for a `PART` | 300 ms | 5, then A stops |
| ESP32 A | after `FULL` | asks again after 100 ms | unlimited: the gateway *is* answering, the queue is just full |

All of this is in one function in the gateway, `request()` in [gateway.py](gateway.py).

### 5.3 Duplicate suppression (Requirement VIII)

A retry can create a **duplicate**: the original was *not* lost, only its answer was. So every receiver
remembers what it already did, and executes each id **at most once**:

| Receiver | Remembers | On a duplicate |
|---|---|---|
| ESP32 A | `lastCmdId` | answers `RCVD/OK/DONE` again, does **not** execute again |
| ESP32 B | `lastCmdId` for CONFIG; the last 16 finished jobs with their verdicts; the job in progress | answers again with the **stored** verdict, does **not** inspect again |
| gateway | parts already queued in this batch | answers `OK` again, does **not** queue the part twice |
| gateway | operator `cmd_id`s already answered | returns the stored answer, does **not** execute again |

### 5.4 Heartbeats, disconnection and stale data (Requirement IX)

* Both stations send `HB` every second. If the gateway hears **nothing** from a station for **3 s**,
  that station is **offline**. A pulled USB cable or a closed TCP connection is noticed even sooner.
* While Running or Paused, an offline station sends the line into the **Fault** state (the safe state).
* **Stale results:** once the gateway stops waiting for an id (finished, or gave up), it deletes it from
  its waiting list. A reply that arrives later is logged as `late reply ... ignored as stale` and is
  **never** counted. Results that arrive after Stop are ignored too.

### 5.5 What happens when something goes wrong

| Problem | What the system does |
|---|---|
| A byte is damaged on the USB cable | CRC fails → frame dropped → the sender's timeout → it sends again |
| The gateway's `OK 5` to A is lost | A sends `PART 5` again → gateway: "duplicate, already queued" → `OK 5` again |
| `JOB 5` is lost on the way to B | no `OK` within 1 s → gateway sends `JOB 5` again (retry 2/3) |
| B's `DONE 5 PASS` is lost | gateway waits inspection time + 2 s → sends `JOB 5` again → B finds 5 in its history → `DONE 5 PASS` again, without inspecting twice |
| A station does not answer 3 tries | **Fault** |
| A's USB cable is pulled | serial error or no heartbeat → A offline → **Fault** |
| B loses Wi-Fi / is switched off / the laptop hotspot goes off | TCP closes or no heartbeat → B offline → **Fault**. B reconnects by itself every 2 s |

In **Fault**, the gateway stops sending jobs and answers `BAD` to new parts, which makes A stop.
The operator presses **Stop** to end the batch (the report says how far it got). Then **Start** works
again once both stations are online.

All the cases in this table were tested with simulated lost messages (section 11).

---

## 6. Production mode: batch, queue, states

### 6.1 A batch, step by step

1. The examiner gives: number of parts, queue capacity, cycle time, inspection time, N and K.
   The operator types them into the page and presses **Start**.
2. The gateway checks the values and that both stations are online.
3. It sends **`CONFIG id N K inspect_ms`** to ESP32 B. B **validates** the values and applies them live.
   Nothing about the rule is hard-coded and there is no stored pass/fail list (Requirement III).
4. It reserves one id per part and sends **`START id first count cycle_ms`** to ESP32 A.
5. A makes a part every `cycle_ms` and sends `PART n`. The gateway queues it (`OK n`).
6. While Running, the gateway sends the oldest queued part to B (`JOB n`), waits for the verdict, then
   sends the next one. B inspects **one part at a time**.
7. When **every** part has been produced **and** inspected, the batch is **complete**. The gateway writes
   the report (accepted/rejected counts) and goes back to **Idle**.

The verdict is computed **only** in ESP32 B, in one line of
[station_b.ino](station_b/station_b.ino): `bool pass = (jobId + ruleK) % ruleN != 0;`

### 6.2 The queue and the full-queue policy (Requirement IV)

The **queue** is the line of parts waiting for inspection, kept in the gateway. Its **capacity** is set
by the operator for each batch (default 3). The part B is inspecting at the moment is not counted.

**Our policy when the queue is full: block production.** It works like a real conveyor belt that is full:

* A finishes a part and sends `PART 7`. The queue is full, so the gateway answers `FULL 7`.
* A **keeps holding** part 7 and does **not** start the next part. Every 100 ms it asks again.
* When B finishes a part, a place frees up, the next `PART 7` is answered `OK 7`, and A continues.

So no part is ever lost or refused, the queue never goes above its capacity, and the batch still
completes. The log shows `queue FULL (3/3): production blocked, A holds the part`.

### 6.3 The two speed cases (Requirement V)

* **Production faster than inspection** (for example cycle 300 ms, inspection 1000 ms): the queue fills
  to its capacity, production is blocked again and again, and the line runs at B's speed.
* **Inspection faster than production** (for example cycle 1000 ms, inspection 200 ms): B is waiting
  most of the time and the queue stays at 0 or 1.

Both were tested. Both times are typed in at run time; nothing is hard-coded.

### 6.4 The four states (Requirement VI)

```
                         Start (B configured, A started)
            +-------------------------------------------------+
            |                                                 v
        +--------+   batch complete (all produced and    +---------+
   +--->|  Idle  |<--------- inspected) -----------------| Running |
   |    +--------+                                       +---------+
   |        ^  ^                                   Pause  |     ^ Resume
   |        |  |                                          v     |
   |        |  |  Stop                               +---------+
   |        |  +-------------------------------------| Paused  |
   |        |                                        +---------+
   |        | Stop                                        |
   |    +--------+   station offline / no answer after    |
   |    | Fault  |<-- 3 tries / invalid verdict ----------+  (from Running or Paused)
   |    +--------+
   +---- Stop from Running also goes to Idle
```

| State | ESP32 A | Gateway → B | Buttons that work |
|---|---|---|---|
| **Idle** | not producing | nothing | Start |
| **Running** | makes a part every cycle | sends queued parts one by one | Pause, Stop |
| **Paused** | stopped (still hands over a part it was holding) | finishes the current part, sends no new one | Resume, Stop |
| **Fault** | stops at its next part (gets `BAD`) | sends nothing, ignores late results | Stop |

### 6.5 Batch report

At the end, the gateway logs and shows, for example:

```
BATCH 1 REPORT: batch=1, result=complete, target=10, produced=10, inspected=10, accepted=6, rejected=4
```

`result` is `complete` or `stopped by operator`. *Accepted* = PASS, *rejected* = FAIL. Every inspected
part is also written to `logs/parts_<time>.csv`.

---

## 7. One part's journey in the real log

```
ESP32 A                       GATEWAY                                   ESP32 B
   |  PART 5  --------------->  |                                           |
   |                            | 1-DELIVERY (good CRC)                     |
   |  <-------------  FULL 5    | queue full: A must hold the part          |
   |  ...100 ms...              |                                           |
   |  PART 5  --------------->  |                                           |
   |  <---------------  OK 5    | 2-ACCEPTANCE (queued)                     |
   |                            |  JOB 5  ------------------------------->  |
   |                            |  <-------------------------------  RCVD 5 | 1-DELIVERY
   |                            |  <-------------------------------  OK 5   | 2-ACCEPTANCE: inspection starts
   |                            |              ... inspect_ms ...           |
   |                            |  <------------------------  DONE 5 FAIL   | 3-COMPLETION with the verdict
```

These lines are from a test run with the simulator (target 10, capacity 2, cycle 100 ms, inspection
300 ms, N = 3, K = 1), as shown on the operator page. Timestamps and a few lines are left out:

```
[operator start 1793009500411] 1-DELIVERY: request arrived
[operator start 1793009500411] 2-ACCEPTANCE: valid, executing
[CONFIG 1 3 1 300] 1-DELIVERY: arrived at ESP32 B
[CONFIG 1 3 1 300] 2-ACCEPTANCE: ESP32 B accepted it
[CONFIG 1 3 1 300] 3-COMPLETION: finished
[START 12 2 10 100] 1-DELIVERY: arrived at ESP32 A
[START 12 2 10 100] 2-ACCEPTANCE: ESP32 A accepted it
[START 12 2 10 100] 3-COMPLETION: finished
BATCH 1 running: parts 2..11
[operator start 1793009500411] 3-COMPLETION: batch 1 started
[PART 2] 1-DELIVERY: frame from ESP32 A arrived with a good CRC
[PART 2] 2-ACCEPTANCE: queued (1/2)
[JOB 2] 1-DELIVERY: arrived at ESP32 B
[JOB 2] 2-ACCEPTANCE: ESP32 B accepted it
[PART 3] 2-ACCEPTANCE: queued (1/2)
[PART 4] 2-ACCEPTANCE: queued (2/2)
[JOB 2] 3-COMPLETION: finished -> FAIL          <- (2 + 1) mod 3 = 0, so FAIL
[PART 5] 1-DELIVERY: frame from ESP32 A arrived with a good CRC
[PART 5] queue FULL (2/2): production blocked, A holds the part
[JOB 3] 1-DELIVERY: arrived at ESP32 B
[PART 5] 2-ACCEPTANCE: queued (2/2)            <- a place freed up, A's next try got in
```

The log **file** also has every raw frame, which is the serial evidence:

```
SERIAL TX seq=0 'START 12 2 10 100'  [00 00 00 00 00 00 00 11 53 54 41 52 54 20 31 32 20 32 20 31 30 20 31 30 30 80 7a]
SERIAL RX seq=5 'PART 2'  [00 00 00 00 00 05 00 06 50 41 52 54 20 32 be 84]
SERIAL TX seq=1 'OK 2'    [00 00 00 00 00 01 00 04 4f 4b 20 32 f2 47]
TCP TX 'JOB 2'
TCP RX 'RCVD 2'
```

---

## 8. The code, file by file

| File | Runs on | Lines | Job |
|---|---|---|---|
| [station_a/station_a.ino](station_a/station_a.ino) | ESP32 A | ~175 | makes parts; SLIP + ATR + CRC on USB serial |
| [station_b/station_b.ino](station_b/station_b.ino) | ESP32 B | ~165 | Wi-Fi + TCP client; validates CONFIG; inspects; remembers jobs |
| [gateway.py](gateway.py) | gateway laptop | ~600 | everything in the middle: links, queue, states, ids, retries, hotspot check, web server, logs |
| [operator.html](operator.html) | operator's browser | ~95 | buttons (HTTP) and live status (WebSocket) |
| [simulator.py](simulator.py) | any PC (optional) | ~230 | pretends to be both ESP32s, to test without hardware |
| [requirements.txt](requirements.txt) | – | 2 | the two Python libraries: `aiohttp` (web) and `pyserial` (serial) |
| [capture_wifi.ps1](capture_wifi.ps1) | gateway laptop, as administrator | ~40 | evidence: captures the Wi-Fi TCP link with Windows' pktmon (section 10) |
| [annotate_capture.py](annotate_capture.py) | gateway laptop | ~175 | evidence: makes pktmon's capture readable in Wireshark and adds packet comments |
| [mct431.lua](mct431.lua) | Wireshark, any PC | ~170 | evidence: teaches Wireshark our message format, so it can show, filter and graph our messages by name |
| [gateway_commented.py](gateway_commented.py) | (for studying) | ~1180 | gateway.py with a comment on every line; the code is identical |
| [study/](study/README.md) | (for studying) | – | what every file does, plus every other code file with a comment on every line; the code is identical |

### 8.1 How an Arduino sketch runs

Every sketch has `setup()`, which runs once at power-on, and `loop()`, which runs again and again
forever, thousands of times a second. Our sketches never use `delay()` inside `loop()`. Instead they
check the clock: `millis()` is the number of milliseconds since power-on, and
`if (now - madeAt >= cycleMs)` means "has one cycle time passed since the last part?". This way the
board can *read messages* and *keep time* at the same moment.

### 8.2 station_a.ino (production station)

* `crc16()`, `slipWrite()`, `sendFrame()`: build an ATR frame (test_id 0, `txSeq`, length, text, CRC)
  and send it with SLIP. `reply("OK", 12)` sends the text `OK 12` this way.
* `readSerial()` → `handleFrame()` → `handleText()`: the reverse direction. Undo SLIP, check the length
  and CRC (drop the frame if bad), then read the text with `sscanf` (it splits `START 12 2 10 100` into
  a word and numbers).
* `handleText()` first handles answers to our parts (`OK`/`FULL`/`BAD`). For commands it sends `RCVD`,
  checks for a duplicate (`lastCmdId`), then `OK` + action + `DONE`, or `BAD`.
* `loop()`: **(1)** if A is not holding a part, is running, has parts left, and one cycle time has
  passed → make the next part (`heldPart = nextPart++`) and send `PART`. **(2)** If a held part has had
  no answer for 300 ms (100 ms after `FULL`) → send it again, at most 5 times. **(3)** Every second, `HB`.
* A never prints debug text: the cable must carry **only** frames, otherwise the gateway would see junk.

### 8.3 station_b.ino (inspection station)

* The settings at the top: Wi-Fi name `MCT431-GW`, password `mct431pass`, gateway IP `192.168.137.1`.
  The name and password must match the laptop's Mobile hotspot settings (section 9.3). The IP never changes.
* `setup()` joins the Wi-Fi. If that takes more than 15 s it prints a hint every 15 s: is the laptop's hotspot
  on, named `MCT431-GW`, on 2.4 GHz? `loop()` (re)connects to the gateway every 2 s if needed.
* `sendMsg()` adds the 2-byte length. `readGateway()` reads the length, then the text.
* `handleText()` sends `RCVD` at once (delivery), then calls `handleConfig()` or `handleJob()`.
* `handleConfig()` **validates** N, K and the time (`BAD` with a reason if invalid). Otherwise it sends
  `OK`, applies the values, forgets old jobs and sends `DONE`.
* `handleJob()` first looks for a duplicate (finished history, or the job in progress), then checks it
  is configured and not busy, then starts the inspection timer (`OK`).
* In `loop()`, when the inspection time has passed: apply the rule, save the verdict in the history,
  send `DONE part PASS/FAIL`.
* B prints every message it sends and receives on its USB Serial Monitor (115200). That is B's serial log.

### 8.4 gateway.py (the gateway)

**asyncio in one paragraph.** The gateway must do many things at once: read the serial port, talk to
B, answer the browser, check heartbeats. Python's `asyncio` lets one program juggle these tasks.
Each task runs until it reaches an `await` ("wait here for something, and meanwhile let the other
tasks run"). Like one waiter serving many tables: they never stand still at one table.

The tasks are: `serial_task` (reads A), `handle_b` (reads B, one per TCP connection),
`inspection_task` (sends parts to B), `monitor_task` (heartbeats + WebSocket push), and the web
handlers `page`, `command` and `websocket`.

The file is in sections:

1. **state of the line**: the variables (state, batch, queue, pending, ...), `log()`, `new_ids()`.
2. **framing**: `crc16`, `make_atr`, `parse_atr`, `slip_encode`, `SlipDecoder`. These are the same
   rules as the firmware, written in Python.
3. **link to ESP32 A**: `open_serial` (keeps DTR/RTS released, because on ESP32 boards these wires reset
   the chip), `serial_task` (reads every 5 ms, reopens a lost port), `handle_serial_frame` (CRC +
   sequence check), `send_serial`.
4. **link to ESP32 B**: `handle_b` (2-byte length, then text), `send_tcp`, `online()`, and `hotspot_on()`,
   which checks that the laptop owns `192.168.137.1` (it tries to bind a socket to that address, which only
   works if the address belongs to this PC).
5. **ids, acknowledgements, retries**: `Pending` holds one message's waiting state. `request()` is the
   heart of reliability: send → wait for `OK` (1 s) → wait for `DONE` → on timeout send again,
   3 times at most → otherwise raise an error. `on_message()` routes every incoming text, and
   `on_reply()` turns `RCVD/OK/BAD/DONE` into the three logged events.
6. **production mode**: `on_part` (duplicate check, full-queue policy), `inspection_task`, `go_fault`,
   `finish_batch` (report).
7. **operator commands**: `op_start`, `op_pause`, `op_resume`, `op_stop`. Each checks that the state
   allows it, logs ACCEPTANCE, sends its command to the station and changes the state.
8. **web server**: `command` (HTTP handler with `cmd_id` duplicate check), `websocket`, `make_status`,
   `monitor_task` (twice a second: hotspot check, station heartbeats, status push; it logs when the hotspot
   turns on or off), `main` (starts the web server on 8080 and the TCP server on 5000, opens the logs).

### 8.5 operator.html

A plain page. `sendCommand('start')` sends the form values with a new `cmd_id` using `fetch` (HTTP POST)
and shows the gateway's answer. `connect()` opens the WebSocket. Every status message calls `show()`,
which fills in the state, the online flags of A, B and the laptop hotspot, counters, queue and the last
20 events. If the WebSocket
drops, it reconnects every second.

### 8.6 simulator.py (optional)

A copy of the two sketches' logic in Python, for testing at home. Simulated A offers TCP port 7000.
The gateway opens it as the "serial port" `socket://localhost:7000`: pyserial makes a TCP socket behave
like a COM port, and the bytes are the same SLIP + ATR frames. Simulated B connects to port 5000 like
the real one. You can delete this file and the real system is unaffected.

---

## 9. Running it

### 9.1 One-time setup (gateway laptop)

Install Python 3.11 or newer. Then, in a terminal inside this folder:

```bash
py -3 -m venv .venv
```

Use `py -3`, not `python`. On many Windows PCs `python` opens a Microsoft Store shortcut
(`...\WindowsApps\python.exe`) that fails with *The system cannot find the path specified*. `py` is the
Python launcher and always finds the installed Python.

```bash
.venv\Scripts\pip install -r requirements.txt
```

(A **venv** is a private copy of Python for this project, so its libraries do not mix with others.)

### 9.2 Try it without any hardware

Terminal 1:

```bash
.venv\Scripts\python simulator.py
```

Terminal 2:

```bash
.venv\Scripts\python gateway.py socket://localhost:7000
```

Open <http://localhost:8080>. Both stations show **online**. Press **Start** and watch the batch run.
To test a fault: run `simulator.py A` and `simulator.py B` in two separate terminals, then close one
while a batch is running.

### 9.3 Set up the laptop's Mobile hotspot (once)

The gateway laptop makes its own Wi-Fi network. ESP32 B and the operator PC join it. No phone hotspot
and no router are used.

1. Open Settings → Network & internet → **Mobile hotspot**.
2. **Share my internet connection from**: choose the laptop's Wi-Fi, or Ethernet if a cable is plugged in.
   Windows only lets you turn the hotspot on while the laptop has another connection to share. The ESP32s
   never use the internet; this is just a Windows rule.
3. **Properties → Edit**: network name `MCT431-GW`, password `mct431pass`, network band **2.4 GHz**. Save.
4. **Power saving: Off.** Otherwise Windows switches the hotspot off when no device has been connected for
   a few minutes, and ESP32 B drops out in the middle of the demo.
5. Turn **Mobile hotspot** on.
6. Check it: run `ipconfig`. One adapter, named *Local Area Connection\* &lt;number&gt;*, now has the IPv4
   address `192.168.137.1`. The gateway checks this itself too: the operator page shows
   **Laptop hotspot: on**, and the gateway log says `laptop mobile hotspot is ON`.

**The 2.4 GHz trap.** The ESP32 can only join 2.4 GHz networks. On most laptops (including ours, with an
Intel Wi-Fi 6 AX201 card) the hotspot shares the Wi-Fi card with the laptop's own Wi-Fi connection, so it
normally runs on the **same band** as the network the laptop is connected to. If the laptop is connected to
a 5 GHz network, the hotspot can end up on the wrong band or refuse to start, and ESP32 B never finds it.
Check which band the laptop is using:

```bash
netsh wlan show interfaces
```

The `Band` line must say `2.4 GHz`. If it says `5 GHz`, connect the laptop to a 2.4 GHz network, or plug
in an Ethernet cable and share that connection instead.

### 9.4 With the real boards

1. **Arduino IDE**: board **ESP32 Dev Module** (the ESP32 core is already installed on this PC).
   No extra libraries are needed.
2. **Turn on the laptop's Mobile hotspot** (section 9.3).
3. **Flash ESP32 B**: open `station_b/station_b.ino` (its settings already match the hotspot), choose B's
   COM port, press Upload. In the Serial Monitor (115200) you should see `Wi-Fi OK, my IP is 192.168.137.x`
   and then `Connecting to gateway ...`. B's address always starts with `192.168.137.`, because the laptop
   hands out the addresses on its hotspot.
4. **Flash ESP32 A**: open `station_a/station_a.ino`, plug A into the **gateway laptop**, choose its COM
   port, Upload. **Close the Serial Monitor** afterwards: only one program can use a COM port. Note the COM
   number (Arduino IDE → Tools → Port, or Device Manager → Ports).
5. **Start the gateway** (with A's COM number):

   ```bash
   .venv\Scripts\python gateway.py COM11
   ```

   If Windows Firewall asks, allow Python on **Private and Public** networks (Windows treats the hotspot
   as a Public network). If ESP32 B never connects, open the two ports from an *administrator* PowerShell:
   `New-NetFirewallRule -DisplayName "MCT431 gateway" -Direction Inbound -Protocol TCP -LocalPort 5000,8080 -Action Allow`
6. **Operator PC**: join the `MCT431-GW` Wi-Fi and open `http://192.168.137.1:8080`. On the gateway laptop
   itself, use <http://localhost:8080>.
7. When the page shows the hotspot **on** and A and B **online**, type the examiner's values and press **Start**.

| Problem | Fix |
|---|---|
| The Mobile hotspot switch is greyed out | the laptop has no other connection to share: connect it to any Wi-Fi network or plug in an Ethernet cable |
| Operator page says **Laptop hotspot: OFF** | the hotspot is off, or switched itself off: turn it on, and turn Power saving off |
| B prints dots, then `Still not connected...` | hotspot off, wrong name or password, or the hotspot is on 5 GHz (see the 2.4 GHz trap) |
| B: `Connecting to gateway` forever | gateway not running, or the firewall blocks port 5000 |
| `cannot open COM11` | wrong number (the message lists the ports that exist), or the Arduino Serial Monitor still has the port open |
| Upload to A fails | stop the gateway first: it is using A's COM port |
| Operator PC cannot open the page | it is not connected to `MCT431-GW`, or the firewall blocks port 8080 |

---

## 10. Collecting the evidence

Each gateway run creates `logs/gateway_<date>_<time>.log` and `logs/parts_<date>_<time>.csv`.
Note in your report which test each run was.

**Wireshark capture (the TCP exchange with ESP32 B)**

*Without installing anything.* This is how `logs/wifi_capture_20261026_144240_annotated.pcapng` was made.

1. Open an Administrator terminal (Win + X → *Terminal (Admin)* → Yes) and run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File "D:\ASU\Senior\Fall 26\MCT431 - Industrial networks\Project\V0.5\capture_wifi.ps1"
   ```

   It uses pktmon, the packet monitor built into Windows, and keeps only TCP port 5000.
2. Start the gateway and run the batches you want to show. Starting the gateway *after* the capture also
   records B's connection set-up.
3. Press Enter in the admin window. `logs/` now has pktmon's own recording `wifi_capture_<time>.etl`, its
   conversion `wifi_capture_<time>.pcapng`, and `wifi_capture_<time>_annotated.pcapng`. Open the annotated one.

pktmon has two quirks on the hotspot adapter. `annotate_capture.py` fixes both in the annotated copy and
leaves the raw file as it is:
* It records raw Wi-Fi (802.11) frames but labels the file "Ethernet", so Wireshark would decode garbage.
  The copy gets the right label; the frame bytes are not changed.
* It logs every frame twice. The byte-identical copies are left out, like Wireshark's own `editcap -d`.

It then adds a packet comment to the key packets: every `CONFIG`, `JOB`, `RCVD`, `OK`, `BAD` and `DONE`,
the TCP handshake and the close. Each `DONE` comment also checks the verdict against the rule.

*If Wireshark is installed on the gateway laptop*, capture directly on the hotspot adapter (*Local Area
Connection\* &lt;number&gt;*, the one with 192.168.137.1) with the capture filter `tcp port 5000`. Add comments
yourself (right-click a packet → *Packet Comment*) and save as `.pcapng`, which keeps them.

*Reading the file in Wireshark*, on any PC:
* Display filter `tcp.len > 0` shows only the packets that carry our messages; `frame.comment` shows only
  the commented ones. *Statistics → Capture File Properties* lists all the comments.
* Click a packet: the bytes pane shows, for example, `00 08 4a 4f 42 20 33 31 34 36` = length 8, then `JOB 3146`.
* Right-click → *Follow → TCP Stream* shows the whole conversation as text.

*Seeing our messages by name, and drawing graphs.* Wireshark does not know our format (2-byte length, then
text), so on its own it shows each message as raw `Data` bytes with an empty Info column. `mct431.lua` is a
small add-on (a *dissector*) that teaches it the format:
1. Once: copy `mct431.lua` into `%APPDATA%\Wireshark\plugins` (create the folder if it is missing), then
   *Analyze → Reload Lua Plugins* (Ctrl + Shift + L). The Protocol column now says `MCT431` and the Info
   column shows the TCP flags, the message and the TCP numbers, for example
   `[PSH, ACK] DONE 3143 FAIL  Seq=60 Ack=32 Len=16`.
2. New display filters: `mct431` (all our messages), `mct431.type == "JOB"`, `mct431.id == 3143` (one
   part's whole story: JOB, RCVD, OK, DONE) and `mct431.verdict == "FAIL"`.
3. **Flow Graph** (a sequence diagram of every packet): clear the display filter, then *Statistics → Flow
   Graph*, untick *Limit to display filter*, Flow type *All Flows*, Addresses *Any*. There is one vertical line
   per device (192.168.137.1 = gateway, the other one = ESP32 B) and one arrow per packet: the TCP handshake
   (`SYN`, `SYN, ACK`, `ACK`), each message with its flags (`[PSH, ACK] JOB 3143`), the gateway's empty
   `[ACK]` packets, any `[TCP Retransmission]`, and `FIN` or `RST` at the end. The right-hand column has the
   Seq/Ack numbers. To see only our messages, apply `mct431 and mct431.type != "HB"` and tick *Limit to
   display filter*. *Save As* exports the graph as PNG or PDF for the report.
4. **I/O Graph** (messages per second): *Statistics → I/O Graphs*, untick the default graphs and add one row
   per display filter: `mct431.type == "HB"`, `mct431.type == "JOB"`, `mct431.verdict == "PASS"`,
   `mct431.verdict == "FAIL"`, with an interval of 1 s. HB stays at 1 per second while B is alive, JOB stops
   during Pause, and everything drops to 0 while B is powered off.

*With the simulator instead of the boards.* Everything then runs on the laptop itself, so the traffic never
touches the Wi-Fi: capture on **Adapter for loopback traffic capture** with the capture filter
`tcp port 5000 or tcp port 7000 or tcp port 8080`. Each port is one link:
* **5000**: simulated ESP32 B, decoded by `mct431.lua` exactly as with the real B.
* **7000**: simulated ESP32 A's "serial cable". The second part of `mct431.lua` undoes the SLIP framing and
  shows every ATR frame with its sequence number and a CRC check, e.g. `from A: PART 2 (seq 4, CRC ok)`.
  (Without it Wireshark guesses port 7000 is a protocol called "Gryphon".) Filters: `mct431a`,
  `mct431a.text contains "PART"`, `mct431a.crc_ok == false`. With the real board this link is USB, which
  Wireshark cannot see; the simulator is the only way to watch it there.
* **8080**: the operator page: HTTP requests, JSON answers and WebSocket messages, decoded by Wireshark itself.

Both ends are `127.0.0.1`, so add the ports as columns to see who talks to whom (expand TCP in a packet,
right-click *Source Port* → *Apply as Column*, the same for *Destination Port*). For the same reason the Flow
Graph draws everything on one line here; read the packet list instead.

**What the capture of 26 Oct 2026 shows** (both real boards):
* B's connection attempts refused while the gateway was not running yet, then the TCP handshake.
* `CONFIG 3142 3 1 600` with `RCVD`, `OK` and `DONE`.
* Six `JOB` requests, each answered by `RCVD`, `OK` and `DONE <id> PASS|FAIL` with the same id. 3143 and
  3146 are FAIL, because (id + 1) mod 3 = 0.
* `CONFIG 3150 0 1 200`, delivered (`RCVD`) but rejected (`BAD 3150 N must be 1..10000`).
* 17 heartbeats, and the connection closing when the gateway stopped.

**Serial logs (the framed USB link)**

* The gateway log file has every frame in both directions, with its sequence number, text and hex
  bytes (section 7). This is the serial log of ESP32 A. A's own Serial Monitor cannot be used while the
  gateway runs (the port is busy), and its line carries binary frames, not readable text.
* ESP32 B: copy its Serial Monitor output (`RX ...`, `TX ...`) into a text file. Ours is
  `logs/espB_serial_20261026_135734.txt`, from the run with the real B.

**CSV**: `parts_*.csv` has one line per inspected part: `batch, part_id, verdict, time_in_system_ms`
(time from entering the queue to the verdict). Open it in Excel to plot it.

**Diagrams**: the architecture (section 2), state (section 6.4) and sequence (section 7) diagrams can
be redrawn neatly for the report.

---

## 11. Demo script and test checklist

| # | Do this | You should see |
|---|---|---|
| 0 | Laptop hotspot on, gateway running, both boards powered | Laptop hotspot **on**, ESP32 A and B **online** |
| 1 | Examiner's values, Start | Running → batch completes → report with accepted + rejected = target |
| 2 | Check the verdicts | every part where (id + K) mod N = 0 is FAIL in the CSV |
| 3 | Cycle 300, inspection 1000, capacity 3 | queue reaches 3/3, "queue FULL ... production blocked", batch still completes |
| 4 | Cycle 1000, inspection 200 | queue stays at 0–1 |
| 5 | Pause during a batch, wait, Resume | Paused: counters stop; Running: they continue; batch completes |
| 6 | Stop during a batch | Idle, report says `stopped by operator` with partial counts |
| 7 | Start with N = 0 | REFUSED: `ESP32 B rejected 'CONFIG ...': N must be 1..10000` (delivered, not accepted) |
| 8 | Pull A's USB cable while Running | Fault within 3 s ("ESP32 A is offline"); Stop → Idle |
| 9 | Unplug B's power while Running | Fault; plug it back, it reconnects by itself |
| 10 | New N and K for the next batch | new verdicts, with no reflashing |
| 11 | Turn the laptop hotspot off while Running | hotspot **OFF**, B offline, Fault; turn it back on and B reconnects by itself |

**What was tested before handing this over** (with the simulator, which uses the same messages):
`tests/run_tests.py` runs tests 1–7, 9 and 10 above automatically and passes 25 of 25 checks in about 30 s
(`.venv\Scripts\python tests\run_tests.py`). Its second part deliberately loses messages: one `OK` to A,
one `JOB` to B and one `DONE` from B. The batch still completes with the correct counts, each part is in
the CSV once, and the log shows `duplicate: already queued, not queued twice` and `retry 2/3`. The CRC was checked
against its standard check value, and SLIP was checked with frames containing `C0` and `DB`. Both
sketches compile for ESP32 Dev Module without warnings. The hotspot check was tested both ways: it reports
OFF for `192.168.137.1` while the hotspot is off, and ON for an address the laptop does own.

**Tested with the real ESP32 B on the laptop hotspot** (26 Oct 2026, ESP32 A simulated): B joined
`MCT431-GW` as `192.168.137.36` and connected to the gateway. Batch 1 (10 parts, cycle 300 ms, inspection
800 ms, capacity 3, N = 5, K = 2) completed with 8 accepted and 2 rejected (parts 3 and 8, as the rule
says), and the queue filled to exactly 3/3. Batch 2 (6 parts, cycle 600 ms, inspection 150 ms) completed
with the queue at 0. Start with N = 0 was refused by B itself (`BAD 13 N must be 1..10000`). A `JOB` got its
`RCVD` back over Wi-Fi in about 5 ms. The logs are in `logs/` (gateway log, parts CSV and B's serial output).

**Tested with both real boards** (26 Oct 2026, run `logs/gateway_20261026_140410.log`): ESP32 A on USB
serial (COM11), ESP32 B on the laptop hotspot. Batch 1 (10 parts, cycle 300 ms, inspection 800 ms,
capacity 3, N = 5, K = 2) completed with 8 accepted and 2 rejected (parts 23 and 28, as the rule says), and
the queue filled to exactly 3/3. On the real USB link, part 28 was answered `FULL` five times; A held it and
was accepted on its sixth try. Batch 2 (8 parts, cycle 400 ms, inspection 150 ms, N = 4, K = 1) was paused
and resumed: nothing was produced or inspected while paused, and it completed with 6 accepted and 2 rejected
(parts 35 and 39). Over the whole run, 92 serial frames were received and 56 sent, with 0 dropped frames,
0 sequence jumps, 0 retries, 0 timeouts and 0 faults.

**Fault tests on the real boards** (26 Oct 2026, run `logs/gateway_20261026_140840.log`), each during a
running batch:

| Test | Detected | Fault after | Recovery |
|---|---|---|---|
| 8 · unplug ESP32 A's USB cable | `serial port lost (cable unplugged?)` | 0.12 s after the port vanished | plugged back in: the gateway reopened COM11 by itself, and the sequence check logged `expected 981, got 0` (A restarted) |
| 9 · power off ESP32 B | `JOB 1103` delivered, then no `OK`; retries 2/3 and 3/3 | 3.0 s after B's last message | powered on: B rejoined the hotspot and reconnected by itself |
| 11 · turn the hotspot off | `ESP32 B disconnected`, then `hotspot is OFF` | 0.44 s after the TCP connection closed | hotspot back on: B reconnected 7.2 s later |

Each time, Stop ended the batch with a partial report, and Start worked again once everything was online.
Test 9 also caught a real Wi-Fi stall of about 2.5 s just before the power-off: the gateway resent
`JOB 1099`, B answered the resend from its memory without inspecting again, and part 1099 appears once in
the CSV.

**Wireshark capture with both real boards** (26 Oct 2026): `logs/wifi_capture_20261026_144240_annotated.pcapng`,
97 packets, 37 of them commented. Section 10 says what it shows.

---

## 12. Requirement → where it is done

| Requirement | Where |
|---|---|
| M1.1 Serial link, SLIP, ATR with CRC and sequence numbers | `station_a.ino` `sendFrame/handleFrame`; `gateway.py` framing section and `handle_serial_frame` |
| M1.2 TCP link to B with length-prefix framing | `station_b.ino` `sendMsg/readGateway`; `gateway.py` `handle_b/send_tcp` |
| M1.3 / II Batch, unique part ids, queue with capacity, report | `op_start`, `new_ids`, `on_part`, `inspection_task`, `finish_batch` |
| M1.4 HTTP commands + WebSocket status | `command`, `websocket`, `monitor_task`; `operator.html` |
| M1.5 / VII ids, acks, timeouts, bounded retries, 3 events | `request`, `on_reply`, `Pending`; RCVD/OK/DONE in both sketches |
| III Rule computed on B, parameters sent at run time, validated | `station_b.ino` `handleConfig`, the rule line in `loop()` |
| IV Full-queue policy | block production: `on_part` (`FULL`) + A holds the part |
| V Run-time cycle/inspection time, both speed cases | values from the operator page → `START` / `CONFIG` |
| VI Idle/Running/Paused/Fault, completion | `state` in `gateway.py`, section 6.4 |
| VIII Duplicates executed at most once | section 5.3 |
| IX Disconnection and stale data → safe state | heartbeats, `online`, `monitor_task`, `go_fault`, stale replies in `on_reply` |
| XI Keep the simulation simple | parts are counters, inspection is a timer |
| M1.6 Evidence | `logs/`, Wireshark (section 10) |

---

## 13. What is left for Milestone 2

* **Benchmarking mode** (the gateway sending ATR test records and measuring RTT, goodput, ...). The
  project description defers formal benchmarking to Milestone 2. The ATR frame format is already
  implemented, so it can be reused.
* MQTT, Modbus TCP, authentication of operator commands (Requirement X), fault-injection tests.
* The **contribution table** and the written report: that is the team's own work.

---

## 14. Questions the examiner may ask

**Why SLIP on serial but a length prefix on TCP?** Serial can lose or damage bytes and has no message
boundaries, so the receiver must be able to find the next frame start again: SLIP's `C0` does that.
TCP never delivers damaged or out-of-order bytes, so a simple length is enough.

**TCP is already reliable. Why do you still send acknowledgements?** TCP only proves the bytes reached
the other computer. It cannot tell us that B's program understood the job (acceptance) or finished it
(completion), and it cannot carry the verdict.

**What does the CRC protect against, and what not?** Accidental damage (noise, a lost bit). Not
attacks: anyone can compute a correct CRC.

**What does the sequence number add if you already have a CRC?** The CRC finds *damaged* frames. A
frame that is *completely missing* has no CRC to check. The gap in the sequence numbers reveals it.

**What happens when the queue is full?** Production is blocked. The gateway answers `FULL`, A keeps the
finished part and asks again every 100 ms. Nothing is lost, and the queue never exceeds its capacity.

**How do you make sure a part is not inspected twice?** B remembers its last 16 finished jobs and the
current one. A repeated `JOB` gets the stored verdict again without a new inspection. The gateway also
never queues the same part twice.

**Where is the verdict computed?** Only on ESP32 B: `bool pass = (jobId + ruleK) % ruleN != 0;`.
N and K arrive in a `CONFIG` message that B validates and acknowledges.

**What happens if B's answer comes too late?** After the gateway gives up on an id, that id is no
longer in its waiting list, so the late reply is logged as stale and ignored.

**Why are the ids saved in a file?** So they stay unique after a gateway restart. Otherwise B could
mistake a new part 5 for an old part 5 and send its old verdict.

**Why is ESP32 B the TCP client?** The gateway's address is fixed (hotspot `192.168.137.1`) and B's
is not, so B must be the one that calls.

**Why does the gateway laptop make its own Wi-Fi hotspot?** The team owns the whole network, so nothing
depends on campus Wi-Fi or a phone. Windows always gives itself `192.168.137.1` on its hotspot, so that
address can be written into ESP32 B once. And we can force 2.4 GHz, the only band the ESP32 supports.

**Why do you keep DTR and RTS released when opening the serial port?** On ESP32 boards these two
lines are wired to the reset and boot pins. Toggling them could restart the board or put it into
upload mode.

**What is the difference between Pause and Stop?** Pause keeps the batch (queue, counts) and can be
resumed. Stop ends the batch and writes the report.

---

## 15. Glossary

| Word | Meaning |
|---|---|
| ACK / acknowledgement | a reply that confirms something arrived or was done |
| ASCII | the standard numbers for text characters (`A` = 0x41) |
| ATR | Application Test Record: our frame layout (header, payload, CRC) |
| baud | symbols per second on a serial line; 115200 baud ≈ 11.5 kB/s |
| big-endian | multi-byte numbers sent most significant byte first |
| client / server | the one that connects / the one that waits for connections |
| COM port | how Windows names a serial port |
| CRC | an error-detecting fingerprint of the data |
| framing | marking where each message starts and ends in a byte stream |
| gateway | the PC in the middle that connects the different links and protocols |
| heartbeat | a small periodic "I am alive" message |
| hex | base-16 notation for bytes, 00–FF |
| HTTP | request/response protocol of the web |
| IP address / port | a device's network address / which program on that device |
| JSON | a text format for structured data |
| length prefix | framing by sending each message's length before it |
| payload | the useful content inside a frame |
| queue | the line of parts waiting for inspection |
| retry (bounded) | sending again after a timeout, a fixed number of times |
| sequence number | a counter on each frame to detect missing frames |
| SLIP | framing that uses byte 0xC0 as the frame boundary |
| stale data | an old result that must not be treated as new |
| TCP | reliable, ordered byte stream between two programs |
| timeout | the maximum time to wait for an answer |
| venv | a private Python environment for one project |
| WebSocket | a connection that stays open so the server can push updates |
