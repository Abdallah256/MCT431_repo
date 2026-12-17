# Milestone 1 design: architecture, states and message specification

The system is four devices joined by three links, with the gateway in the middle: ESP32 A (production) on
framed USB serial, ESP32 B (inspection) on TCP over the gateway's own Wi-Fi hotspot, and the operator's browser
on HTTP + WebSocket. Every message is a short ASCII text carrying an id; every command and job gets three
separate replies (delivery, acceptance, completion). This document is the reference for the diagrams (section 1
and 2) and the message specification (sections 3 and 4).

## 1. Architecture

![Architecture: the four devices and their three links](diagrams/architecture.png)

| Device | Role | Hardware | Software |
|---|---|---|---|
| ESP32 A | production station: makes one virtual part every cycle time | ESP32 Dev Module, on USB (COM port) | `station_a/station_a.ino` (C++, Arduino) |
| ESP32 B | inspection station: applies the PASS/FAIL rule it receives at run time | ESP32 Dev Module, on Wi-Fi | `station_b/station_b.ino` (C++, Arduino) |
| Gateway | coordinates jobs, keeps the queue, translates between the links, tracks connectivity, logs | Windows laptop | `gateway.py` (Python 3, asyncio + aiohttp + pyserial) |
| Operator PC | shows status, sends commands | any web browser (also the gateway laptop itself) | `operator.html`, served by the gateway |

| Link | Medium | Framing | Transport | Who connects | Address |
|---|---|---|---|---|---|
| ESP32 A ↔ gateway | USB cable (wired, point-to-point) | SLIP around an ATR frame with CRC-16 and sequence number | serial, 115200 baud, 8N1 | (always connected) | COM port, e.g. `COM11` |
| ESP32 B ↔ gateway | Wi-Fi | 2-byte big-endian length before each message | TCP | B is the client; the gateway listens | `192.168.137.1:5000` |
| Operator ↔ gateway | Wi-Fi or the laptop itself | HTTP requests; WebSocket messages | TCP | the browser is the client | `192.168.137.1:8080` or `localhost:8080` |

**Network.** The gateway laptop runs the Windows Mobile hotspot: network `MCT431-GW`, password `mct431pass`,
band 2.4 GHz (the only band the ESP32 supports). On its own hotspot Windows always gives the laptop
`192.168.137.1`, so that address is fixed in station_b.ino; ESP32 B receives a `192.168.137.x` address.
No router, phone or campus Wi-Fi is needed.

**Inside the gateway.** One Python program, one thread. asyncio runs five things side by side: `serial_task`
(reads ESP32 A), the TCP server (one `handle_b` per connection from ESP32 B), the web server (page, commands,
WebSocket), `inspection_task` (sends queued parts to B, one at a time) and `monitor_task` (every 0.5 s:
hotspot check, offline check, status push). Every event goes to `logs/gateway_<date>_<time>.log`, every
inspected part to `logs/parts_<date>_<time>.csv`.

## 2. States

![The gateway's four states and the moves between them](diagrams/states.png)

| From | Event | To | What happens |
|---|---|---|---|
| Idle | Start, values valid, A and B online, B accepts `CONFIG`, A confirms `START` | Running | a batch is created, one id is reserved per part |
| Idle | Start refused (a value out of range, a station offline, B answers `BAD`, A does not answer) | Idle | the operator gets `REFUSED` with the reason |
| Running | Pause, A confirms `PAUSE` | Paused | A stops making parts; the part at inspection may finish; queued parts wait |
| Paused | Resume, A confirms `RESUME` | Running | production and inspection continue |
| Running (or Paused) | the last part's verdict arrives: every target part produced and inspected | Idle | report with `result=complete` |
| Running, Paused, Fault | Stop | Idle | `STOP` to A (the batch ends even if A does not answer); report with `result=stopped by operator` |
| Running, Paused | a station offline: nothing heard for 3 s, serial port gone, or TCP closed | Fault | no more jobs; new parts are answered `BAD`, which stops A |
| Running, Paused | a job unanswered after 3 sends, an invalid verdict, or A not confirming `PAUSE`/`RESUME` | Fault | same as above |

| State | ESP32 A | Gateway to ESP32 B | Commands accepted |
|---|---|---|---|
| Idle | not producing | nothing | Start |
| Running | one part every cycle time | sends queued parts one by one | Pause, Stop |
| Paused | not producing (still hands over a part it was holding) | finishes the current job, sends no new one | Resume, Stop |
| Fault | stops at its next part (gets `BAD`) | sends nothing; late results are ignored | Stop |

**Batch completion.** A batch is complete when all `target` parts were produced and inspected. The gateway then
logs and shows the report, for example
`BATCH 1 REPORT: batch=1, result=complete, target=10, produced=10, inspected=10, accepted=8, rejected=2`
(*accepted* = PASS, *rejected* = FAIL), and returns to Idle.

**Queue and full-queue policy.** The queue holds the parts waiting for inspection; its capacity is set by the
operator for each batch (1-100). The part at inspection is not counted. **Policy: block production.** When the
queue is full the gateway answers `FULL <part>`; ESP32 A keeps that part, makes no new one, and offers it again
every 100 ms until it is accepted. No part is lost and the queue never exceeds its capacity.

## 3. Message specification

### 3.1 Common format

Every message on every link is one line of ASCII text: a **word**, then (except `HB`) an **id**, then values,
separated by single spaces, at most 64 characters. Examples: `START 33 23 10 300`, `PART 23`, `JOB 23`,
`DONE 23 FAIL`, `HB`. The links differ only in how the text is framed.

### 3.2 USB serial framing: SLIP + ATR frame

Each message is packed into an ATR frame (all integers big-endian):

| Field | Bytes | Value |
|---|---|---|
| `test_id` | 2 | `0` = production message (other values are kept for the Milestone 2 benchmark) |
| `seq` | 4 | the sender's frame counter, starting at 0 when the sender starts, +1 per frame |
| `payload_len` | 2 | number of text bytes, 0-64 |
| `payload` | `payload_len` | the message text (ASCII) |
| `crc16` | 2 | CRC-16/CCITT over header + payload: polynomial `0x1021`, initial value `0xFFFF`, no reflection, no final XOR (check value for `"123456789"`: `0x29B1`) |

The frame is then wrapped with SLIP (RFC 1055): byte `C0` before and after it; a `C0` inside is sent as `DB DC`
and a `DB` as `DB DD`. A frame that is too short, has the wrong length or a wrong CRC is dropped without a reply
(the sender's timeout then sends it again). A gap in the received `seq` values is logged as a sequence jump.

Example, the real frame ESP32 A sent for part 23 (gateway log `logs/gateway_20261026_140410.log`):

```text
C0 | 00 00 | 00 00 00 32 | 00 07 | 50 41 52 54 20 32 33 | 32 97 | C0
     test 0   seq = 50     len 7    "PART 23"              CRC 0x3297
```

### 3.3 Messages between ESP32 A and the gateway

| Direction | Message | Meaning and rules |
|---|---|---|
| gateway → A | `START <id> <first> <count> <cycle_ms>` | make parts `first` … `first+count-1`, one every `cycle_ms`. A accepts it only with 4 numbers, `count` ≥ 1 and `cycle_ms` ≥ 10 |
| gateway → A | `PAUSE <id>` · `RESUME <id>` · `STOP <id>` | stop making parts · continue · abandon the batch |
| A → gateway | `RCVD <id>`, then `OK <id>` or `BAD <id>`, then `DONE <id>` | the three replies to every command above (section 4.1); an unknown command gets `BAD <id>` |
| A → gateway | `PART <part>` | a finished part; sent again after 300 ms without an answer, at most 5 times, then A stops |
| gateway → A | `OK <part>` | the part is in the queue: hand-over done |
| gateway → A | `FULL <part>` | the queue is full: keep the part, offer it again after 100 ms |
| gateway → A | `BAD <part>` | refused (no running batch, id outside the batch, or Fault): A stops producing |
| A → gateway | `HB` | heartbeat, every 1 s |

### 3.4 TCP framing and messages between ESP32 B and the gateway

Each message is sent as 2 bytes of length (big-endian, 0-64) followed by the text, for example
`00 06 4A 4F 42 20 32 33` = `JOB 23`. ESP32 B connects to `192.168.137.1:5000` and, when not connected, tries
again every 2 s; a length above 64 is not our protocol and B closes the connection.

| Direction | Message | Meaning and rules |
|---|---|---|
| gateway → B | `CONFIG <id> <N> <K> <inspect_ms>` | the examiner's rule and the inspection time, applied live. B checks: 3 values, 1 ≤ N ≤ 10000, 0 ≤ K ≤ 10000, 0 ≤ inspect_ms ≤ 60000 |
| gateway → B | `JOB <part>` | inspect this part. The job id **is** the part id |
| B → gateway | `RCVD <id>` | 1 · delivery: the message arrived (sent first, for every message with an id) |
| B → gateway | `OK <id>` or `BAD <id> <reason>` | 2 · acceptance: valid and will do it, or refused with a reason |
| B → gateway | `DONE <id>` | 3 · completion of `CONFIG`: the rule is active |
| B → gateway | `DONE <part> PASS` or `DONE <part> FAIL` | 3 · completion of `JOB`, after `inspect_ms`, with the verdict |
| B → gateway | `HB` | heartbeat, every 1 s |

**The rule**, computed only on ESP32 B: the part FAILS when `(part + K) mod N == 0`, otherwise it PASSES.

**`BAD` reasons from B:** `need N K inspect_ms`, `N must be 1..10000`, `K must be 0..10000`,
`inspect_ms must be 0..60000`, `not configured` (a JOB before any CONFIG), `busy` (a JOB while another is being
inspected), `unknown command`.

### 3.5 Operator link (port 8080)

| Request | Body (JSON) | Answer |
|---|---|---|
| `GET /` | | the page `operator.html` |
| `POST /api/start` | `cmd_id`, `target` (1-1000), `capacity` (1-100), `cycle_ms` (50-60000), `inspect_ms`, `N`, `K` | `{"ok": true, "message": "batch 1 started"}` or `{"ok": false, "message": "<reason>"}` |
| `POST /api/pause` · `/api/resume` · `/api/stop` | `cmd_id` | same form |
| `GET /ws` (WebSocket) | | the status as JSON, pushed every 0.5 s |

A request without `cmd_id` is answered `400` (`cmd_id missing`); an unknown action `404`. The page gives every
button press a new `cmd_id`.

Status message fields: `state` (Idle, Running, Paused, Fault), `fault` (reason text), `A`, `B` (online, true or
false), `hotspot` (true or false), `batch` (`no`, `target`, `capacity`, `cycle_ms`, `inspect_ms`, `N`, `K`,
`first`, `last`, `produced`, `accepted`, `rejected`; `null` when Idle), `queue` (part ids waiting),
`inspecting` (part id or `null`), `report` (`batch`, `result`, `target`, `produced`, `inspected`, `accepted`,
`rejected`), `log` (the last 20 events).

### 3.6 Identifiers

The gateway takes every id from one counter stored in `next_id.txt`, so ids never repeat, even after a restart.
At Start it takes one id for `CONFIG`, then reserves a block with one id per part, then one id for `START`
(for example `CONFIG 22`, parts 23-32, `START 33`). Because the job id is the part id, the same number travels
unchanged across both protocols: `PART 23` (serial) → `JOB 23` (TCP) → `DONE 23 FAIL` (TCP). Operator commands
carry their own `cmd_id`, chosen by the page.

### 3.7 Evidence files

| File | Content |
|---|---|
| `logs/gateway_<date>_<time>.log` | every event, every serial frame in both directions (seq, text, bytes in hex), every TCP message |
| `logs/parts_<date>_<time>.csv` | one line per inspected part: `batch,part_id,verdict,time_in_system_ms` |

## 4. Reliability

### 4.1 Three separate events per command and job

| | 1 · Delivery | 2 · Acceptance | 3 · Completion |
|---|---|---|---|
| `START`/`PAUSE`/`RESUME`/`STOP` to A | `RCVD id` | `OK id` (or `BAD id`) | `DONE id`, once A's state has changed |
| `CONFIG` to B | `RCVD id` | `OK id`, or `BAD id reason` | `DONE id`: the rule is active |
| `JOB` to B | `RCVD part` | `OK part`: B is configured and free, inspection starts | `DONE part PASS/FAIL` |
| `PART` from A | the gateway receives a frame with a good CRC | the gateway queues it and answers `OK` | B's verdict for that part |
| Operator command | the request arrives | values valid and the state allows it | the stations confirmed; answer sent; new state pushed |

The gateway logs each event as its own line, for example `[JOB 23] 1-DELIVERY`, `[JOB 23] 2-ACCEPTANCE`,
`[JOB 23] 3-COMPLETION: finished -> FAIL`.

### 4.2 Timeouts and bounded retries

| Who waits | For what | Timeout | Tries |
|---|---|---|---|
| gateway | `OK` or `BAD` for any command or job | 1 s | 3 sends in total, then Fault (or the start is refused) |
| gateway | `DONE` for a command | 1 s | within the same 3 sends |
| gateway | `DONE` for a job | inspection time + 2 s | within the same 3 sends |
| ESP32 A | `OK` or `FULL` for a `PART` | 300 ms | 5, then A stops producing |
| ESP32 A | after `FULL` | 100 ms | unlimited (the gateway is answering; the queue is only full) |

### 4.3 Duplicate suppression: each id executed at most once

| Receiver | Remembers | On a repeated id |
|---|---|---|
| ESP32 A | the last command id done | answers `RCVD`, `OK`, `DONE` again, without executing again |
| ESP32 B | the last `CONFIG` id; the last 16 finished jobs with their verdicts; the job in progress | a finished job: `OK` and `DONE` again with the stored verdict, without inspecting again; the job in progress: `OK` again |
| gateway | the parts already queued in this batch | answers `OK` again, does not queue the part twice |
| gateway | the operator `cmd_id`s already answered | returns the stored answer, does not execute again |

### 4.4 Disconnection and stale data

* Both stations send `HB` every second. A station with no message for 3 s, a vanished serial port or a closed
  TCP connection is offline; during a batch that means Fault.
* When the gateway stops waiting for an id (finished or given up), it removes the id from its waiting list.
  A reply that arrives later is logged `late reply ... ignored as stale` and never counted. Results that
  arrive after Stop are ignored as well.

### 4.5 Failure handling

| Failure | Response |
|---|---|
| a damaged byte on the serial link | CRC fails, frame dropped, the sender's timeout sends it again |
| `OK <part>` to A lost | A sends `PART` again; the gateway sees it is already queued and answers `OK` again |
| `JOB` to B lost | no `OK` within 1 s: the gateway sends `JOB` again (retry 2/3) |
| `DONE <part> <verdict>` from B lost | the gateway sends `JOB` again after inspection time + 2 s; B answers from its history without inspecting again |
| no answer after 3 sends | Fault |
| A's USB cable pulled | serial port gone, A offline, Fault; the port reopens by itself when plugged back in |
| B switched off, Wi-Fi lost, or hotspot off | TCP closes or heartbeats stop, B offline, Fault; B reconnects by itself every 2 s |

## 5. One part's journey

```text
ESP32 A                      GATEWAY                                   ESP32 B
   |  PART 5  -------------->  |  1-delivery (good CRC)                   |
   |  <------------  FULL 5    |  queue full: A must hold the part        |
   |   ... 100 ms ...          |                                          |
   |  PART 5  -------------->  |                                          |
   |  <--------------  OK 5    |  2-acceptance (queued)                   |
   |                           |  JOB 5  ----------------------------->   |
   |                           |  <------------------------------ RCVD 5  |  1-delivery
   |                           |  <------------------------------ OK 5    |  2-acceptance: inspection starts
   |                           |             ... inspect_ms ...           |
   |                           |  <------------------------ DONE 5 FAIL   |  3-completion, with the verdict
```
