# Milestone 2 design: architecture, states, message specification, security and benchmark

Milestone 2 keeps the Milestone 1 production line and adds three things:

1. **MQTT.** ESP32 B's production link moves from custom TCP to **MQTT QoS 1** through a broker on the gateway
   laptop. The operator gets MQTT commands and status, protected by a broker login, topic rules and a signature
   on every command.
2. **Benchmarking mode.** The gateway sends the same Application Test Record (ATR) over USB serial, TCP, UDP,
   MQTT QoS 0, MQTT QoS 1 and Modbus TCP, checks every answer, and records the timing and integrity results.
3. **Controlled fault tests.** Omit, duplicate, corrupt-after-CRC, disconnect/reconnect, and an unauthorised
   MQTT command.

The diagrams below are written in Mermaid. VS Code (with a Mermaid extension), GitHub and many Markdown
viewers draw them.

## 1. Architecture

```mermaid
flowchart LR
  A["ESP32 A<br/>production station<br/>station_a.ino"] -- "USB serial 115200 bit/s<br/>SLIP + ATR + CRC-16" --> G
  G["Gateway laptop<br/>gateway.py + bench.py"] -- "MQTT QoS 1 (production)<br/>TCP 6000, UDP 6001,<br/>Modbus TCP 502, MQTT (benchmark)" --> B["ESP32 B<br/>inspection station<br/>station_b.ino"]
  M(("MQTT broker<br/>broker.py :1883")) --- G
  M --- B
  O["Operator PC<br/>browser + operator_mqtt.py"] -- "HTTP + WebSocket :8080" --> G
  O -- "MQTT signed commands / status" --> M
```

| Device | Program | Talks to | Links and protocols |
|---|---|---|---|
| ESP32 A, production | `station_a/station_a.ino` | gateway | USB serial, SLIP framing, ATR frames with CRC-16 and sequence numbers. Production texts (test_id 0) and benchmark records (test_id ≠ 0) |
| ESP32 B, inspection | `station_b/station_b.ino` | broker, gateway | MQTT QoS 1 for production (via the broker). Benchmark servers: TCP 6000, UDP 6001, Modbus TCP 502, and MQTT topics |
| MQTT broker | `broker.py` (amqtt) | all MQTT clients | Port 1883. Login required; per-user topic rules |
| Gateway | `gateway.py`, `bench.py`, `atr.py`, `modbus.py` | everyone | Serial to A, MQTT client, web server on 8080, benchmark harness |
| Operator | browser + `operator_mqtt.py` | gateway, broker | HTTP commands + WebSocket status; signed MQTT commands + retained MQTT status |

The network is still the gateway laptop's Windows Mobile hotspot `MCT431-GW` (2.4 GHz). The laptop is
192.168.137.1, and ESP32 B and the operator PC get their addresses from it.

## 2. States and modes

The line has the Milestone 1 states (Idle, Running, Paused, Fault). On top of them it has two **modes**,
chosen on the operator page or by an MQTT `mode` command. The mode can only change while the line is Idle and
no benchmark is running.

```mermaid
stateDiagram-v2
  [*] --> Idle
  Idle --> Running: Start (production mode, both stations online, rule accepted by B)
  Running --> Paused: Pause
  Paused --> Running: Resume
  Running --> Idle: batch complete / Stop
  Paused --> Idle: Stop
  Running --> Fault: station offline (3 s, last will, cable), A restarted, 3 unanswered sends, bad verdict
  Paused --> Fault: same
  Fault --> Running: both stations answer again for 1 s, rule re-sent to B, A restarted at the next part
  Fault --> Paused: same, if the batch was Paused (A restarts at Resume)
  Fault --> Idle: Stop
  state Idle {
    [*] --> Production
    Production --> Benchmarking: mode benchmark
    Benchmarking --> Production: mode production
  }
```

| Mode | What runs | What is refused |
|---|---|---|
| Production | Batches: Start / Pause / Resume / Stop | `bench_start` ("switch to Benchmarking mode first") |
| Benchmarking | Benchmark runs (`bench_start`, `bench_stop`) | `start` ("switch to Production mode first") |

The full-queue policy is unchanged: **block production**. When the queue is full, A is answered FULL, keeps its
part and asks again every 100 ms.

### Fault and recovery: a disconnection interrupts the batch, it does not cancel it

**What causes a Fault:**
- A station is offline: no message, not even a heartbeat, for 3 s; B's last will; A's serial port gone.
- ESP32 A restarted. Its frame counter starts at 0 after every power-up, so a frame with seq 0 in the middle of
  a batch means A was reset. The port can stay open during a reset, so the 3 s check alone would miss it.
- A command or job got no answer after 3 sends, B refused a job, or B sent an invalid verdict.
- A sends nothing although its serial port is open (a hung board). After 5 s of silence the gateway also reopens the
  port and resets the board through the RTS line (the same as its EN button), so the batch can continue unattended.
- The gateway itself was closed in the middle of a batch and started again.

**During the Fault (safe state):**
- No new jobs go to B, and A's next part is refused (`BAD`), so A stops.
- The batch is kept: its settings, its counters and the queue.
- The job that was in flight when the link broke:
  - If its verdict still arrives, it is counted.
  - If its retries run out, the part is kept aside and sent again first, with the same id. It is not put back
    into the queue, so the queue never holds more than its capacity.
- A late reply for an id the gateway no longer waits for is ignored as stale.

**Recovery** starts when both stations have answered for 1 s and no job is in flight:
1. The gateway sends B a new `CONFIG` with the batch's N, K and inspection time. B may have restarted and
   forgotten them.
2. The line goes back to the state it had before the Fault.
3. If that state was **Running**, A gets `START <id> <first + made> <target - made> <cycle_ms>`: it restarts
   from the first part the gateway has not queued yet. If it was **Paused**, the same START is sent when the
   operator presses Resume.
4. The log shows `RECOVERED after X s`. If a step fails, the line stays in Fault and tries again 3 s later.

**Why START and not RESUME:** after a Fault A may have restarted, so it remembers nothing, or it may have
dropped the part that was refused during the Fault. The parts are made in order, and A holds each part until
the gateway queues it, so the queued parts are always `first .. first + made - 1`. That makes "restart from
`first + made`" correct in every case.

**No part is inspected twice (requirement VIII):**
- The job in flight is sent again with the same id.
- B remembers its last 16 finished jobs, and a new CONFIG does not erase that list. So a job B finished during
  the outage, whose DONE was lost, is answered from memory and not inspected again.
- The gateway counts each part only once.

**The gateway itself closed and started again.** The running batch is written to `batch_state.json` after every
queued part, every verdict and every Pause/Resume (a whole new file replaces the old one, so it is never half
written), and the file is deleted when the batch ends. At start-up the gateway takes such a batch over, in Fault,
and the recovery above continues it. Parts are made and inspected in order, so the counts are enough:
`first .. first + inspected - 1` are finished, and the rest up to `first + made - 1` were waiting.

The batch report adds `faults` (how many) and `time_in_fault_s` (how long the line was in Fault).

| Disconnection | Detected by | The line on reconnection |
|---|---|---|
| A's USB cable pulled, then plugged in | serial port gone | A restarted from the next part |
| A's reset button | frame counter back to 0 | A restarted from the next part |
| A hung, its port still open | 5 s of silence | port reopened, board reset by the gateway, then as above |
| B's power off, then on | last will, or 3 s without a heartbeat | rule sent again, the job in flight sent again |
| B's Wi-Fi or the hotspot off, then on | last will, or 3 s without a heartbeat | rule sent again; the job in flight is finished by B, or answered from its memory if B already finished it |
| Broker closed, then started again | the gateway loses the broker | both reconnect by themselves, then as above |
| Gateway program closed, then started again | the batch file found at start-up | taken over in Fault, then as above |
| Operator page closed | (not a fault) | the page reconnects its WebSocket after 1 s |

**Limits:**
- If B loses power right after finishing a job whose DONE was lost, its memory is gone and it inspects that
  part again. The verdict is the same, because the rule is deterministic, and the gateway still counts it once.
- After a gateway restart, the "time in system" in the CSV of the parts that were waiting counts from the restart.

## 3. Message specification

### 3.1 The ATR (Application Test Record) and the benchmark answer

| Field | Bytes | Meaning |
|---|---|---|
| test_id | 2 | 0 = production text message; 1 to 65535 = one benchmark run |
| seq | 4 | Sequence number: production frame counter, or the record number in the run (from 0) |
| payload_len | 2 | Payload bytes: the text length, or 16 / 64 / 128 for a benchmark record |
| payload | payload_len | The text, or the known bytes payload[i] = (seq + i) mod 256 |
| crc16 | 2 | CRC-16/CCITT (poly 0x1021, init 0xFFFF) over header + payload. Detects accidental corruption only |

All numbers are big-endian. The **benchmark answer** is an ATR with the same test_id and seq and a 1-byte
payload, the **status flags** found by the receiver:

| Bit value | Name | Meaning |
|---|---|---|
| 0 | OK | Correct, first time, in order |
| 1 | CRC_BAD | The CRC did not match: the record was corrupted |
| 2 | LEN_BAD | payload_len is not 16/64/128, or the size does not match it |
| 4 | PAYLOAD_BAD | The CRC was fine but the payload is not (seq + i) mod 256 |
| 8 | DUPLICATE | This seq was already received in this run |
| 16 | OUT_OF_ORDER | seq lower than one already received (and not a duplicate) |
| 32 | GAP | seq higher than expected: at least one earlier record is missing |

The receiver only trusts the header (and so tracks seq) when the record is correct.

### 3.2 How each protocol carries one record

| Protocol | Device | Request | Answer | Framing |
|---|---|---|---|---|
| USB serial | A | ATR in SLIP (C0 … C0, C0→DB DC, DB→DB DD) | ATR answer in SLIP | SLIP |
| TCP | B, port 6000 | 2-byte length + ATR | 2-byte length + ATR answer | length prefix |
| UDP | B, port 6001 | one datagram = one ATR | one datagram = the answer | the datagram |
| MQTT QoS 0 / 1 | B | publish to `mct431/bench/req` with QoS q | B publishes to `mct431/bench/resp` with the QoS the request arrived with | MQTT |
| Modbus TCP | B, port 502 | Write Multiple Registers at 100 (length + ATR) | Read Holding Registers 200–204 until it shows this request | MBAP |

For MQTT the round trip ends when **B's answer** arrives, never at the broker's PUBACK. For Modbus TCP, a
successful write is only **delivery**. The request is **complete** only when a later read shows this test_id and
seq with a new count. A read that shows an older result is **stale**: it is counted and never taken as the answer.

### 3.3 MQTT topics

| Topic | Publisher → subscriber | QoS | Retained | Payload |
|---|---|---|---|---|
| `mct431/b/cmd` | gateway → B | 1 | no | `CONFIG id N K inspect_ms`, `JOB part_id`, `DROP id ms` |
| `mct431/b/evt` | B → gateway | 1 | no | `RCVD id`, `OK id`, `BAD id reason`, `DONE id [PASS/FAIL]` |
| `mct431/b/hb` | B → gateway | 0 | no | `HB`, every 1 s |
| `mct431/b/state` | B (and the broker) → gateway | 1 | yes | `online ip=… tcp=6000 udp=6001 modbus=502`; last will `offline` |
| `mct431/bench/req` | gateway → B | 0 or 1 | no | binary ATR request |
| `mct431/bench/resp` | B → gateway | as the request | no | binary ATR answer |
| `mct431/operator/cmd` | operator → gateway | 1 | no | signed JSON command (3.5) |
| `mct431/operator/reply` | gateway → operator | 1 | no | `{"cmd_id", "ok", "message"}` (+ `"rejected"` when refused) |
| `mct431/status` | gateway (and the broker) → operator | 0 | yes | the full status JSON every 1 s, with `"gateway": "online"` and the gateway clock `"time"`; last will `{"gateway": "offline"}` |

**The operator never takes an old status for a live one (requirement IX):**
- **A stored copy.** A retained status is the broker's stored copy and may be old. The broker hands it out at
  once on subscribe, with the MQTT retain flag set. `operator_mqtt.py status` shows it as `STORED` until a live
  update arrives (retain flag not set).
- **Nothing new for 3 s.** The gateway publishes every second, so 3 s without a live status means the gateway
  is closed, frozen or cut off. The client prints `STALE`. The operator page shows a red "NOT LIVE" bar and
  greys out the values.
- **The gateway disappears.** The gateway's last will replaces the stored status with
  `{"gateway": "offline"}`, so a newly connecting operator sees `GATEWAY OFFLINE`, not the dead gateway's last
  values.
- **Clocks.** These checks use the receiving PC's own clock. A time from the gateway's clock is shown for
  information only, never compared with the operator PC's clock.

Topic rules (`broker.py`): each user may only use its own topics.

| User | May publish | May subscribe |
|---|---|---|
| gateway | `b/cmd`, `bench/req`, `status`, `operator/reply` | `b/#`, `bench/resp`, `operator/cmd` |
| espb | `b/evt`, `b/hb`, `b/state`, `bench/resp` | `b/cmd`, `bench/req` |
| operator | `operator/cmd` | `status`, `operator/reply` |
| viewer | nothing | `status` |

(All topics start with `mct431/`.)

### 3.4 Production over MQTT: the three events

| Event | Command or job to B (MQTT) | Command to A (serial) |
|---|---|---|
| 1 Delivery | The broker's PUBACK (the broker accepted the publish), then B's `RCVD id` (it arrived at B). Both are logged as `1-DELIVERY`; only B's proves B has it | A's `RCVD id` (the bytes arrived at A) |
| 2 Acceptance | B's `OK id` (or `BAD id reason`) | A's `OK id` / `BAD id` |
| 3 Completion | B's `DONE id` (with `PASS`/`FAIL` for a job) | A's `DONE id` |

- **Ids, unchanged across every protocol boundary:**
  - An operator command's `cmd_id` is made by the operator's client (page or `operator_mqtt.py`): a whole number
    from 1,000,000,000 to 2^32−1 (1e9 + tenths of a second since 2026-01-01, so it always grows). The gateway
    refuses any other value as malformed. It sends the **same number** to the stations: Start → `CONFIG <cmd_id> …`
    to B, then `START <cmd_id> …` to A; Pause / Resume / Stop → `PAUSE|RESUME|STOP <cmd_id>` to A. The stations keep
    ids in 32 bits, hence the range. Each station sees a given id once, and the gateway matches replies per station
    and id, so B's `DONE 1029…` is never taken for A's.
  - The gateway's own ids (part ids, and the commands it sends by itself during a recovery) come from `next_id.txt`,
    stay below 1,000,000,000 and never repeat, so they never collide with an operator's id.
  - The JOB id is the part id, unchanged from the serial link.
  - In the log, one Start reads: `[operator start 1029…] 1-DELIVERY (HTTP from 192.168.137.x)`, then
    `[CONFIG 1029… 5 2 1000] 1-DELIVERY / 2-ACCEPTANCE / 3-COMPLETION` from B, then the same three for `[START 1029… …]` from A.
- **Timeouts and retries:** 1 s for OK/BAD; inspection + 2 s for a JOB's DONE; at most 3 sends.
- **Duplicate protection:** QoS 1 may deliver a message twice. B answers a repeated id from memory (last CONFIG, last 16 jobs). The gateway ignores replies for ids it no longer waits for (stale).
- **Losing B:**
  - B's last will on `mct431/b/state` tells the gateway at once when B's connection breaks.
  - A missing heartbeat (3 s) catches a B that is connected but silent.
  - Either one puts a running batch into **Fault**. When B is back, the batch continues (section 2).
- **Stale messages after a reconnect:** B and the gateway use clean sessions, so the broker does not keep old commands for later.

### 3.5 Operator commands

The same actions work over HTTP (`POST /api/<action>`, JSON body with `cmd_id`) and over MQTT:
`start`, `pause`, `resume`, `stop`, `mode`, `bench_start`, `bench_stop`.
The operator page also reads two things over HTTP. Both are read-only and change nothing:
`GET /bench/results` (every run of the last benchmark, for the results view) and `GET /justification/<name>`
(only the figures in `justification/figures/` and their captions, for the Justification tab).

MQTT command format (topic `mct431/operator/cmd`):

```json
{"cmd_id": 1029791234, "user": "operator", "ts": 1795687843, "action": "start",
 "params": {"target": 10, "capacity": 3, "cycle_ms": 500, "inspect_ms": 1000, "N": 5, "K": 2},
 "sig": "<64 hex characters>"}
```

`sig` is HMAC-SHA256, computed with the user's secret key (`operator_keys.json`). It is taken over the JSON of
`cmd_id, user, ts, action, params` with sorted keys and no spaces.

The gateway checks, in this order:
1. The message is valid JSON with all fields of the right type, and `cmd_id` is a whole number from 1,000,000,000
   to 2^32−1 (section 3.4). If not, it is **malformed**. Over HTTP the same `cmd_id` rule applies (answer 400, logged).
2. The user is known and the signature is correct. If not, it is **unauthorised**.
3. `ts` is within 60 s of now. If not, it is **unauthorised** (a stale or replayed command).
4. The action exists. If not, it is **malformed**.
5. The parameters are checked by the action itself (ranges, mode, state). If they fail, the command is **refused**.

Every rejection is logged (`[mqtt operator] REJECTED …`) and answered on `mct431/operator/reply`. A command
whose `cmd_id` was already executed is answered again but not executed again.

### 3.6 Modbus TCP register map (ESP32 B, unit 1, holding registers)

| Address | Name | Access | Meaning |
|---|---|---|---|
| 0 | HEARTBEAT | read | Seconds since start |
| 1 | FW_VERSION | read | 0x0200 = Milestone 2 firmware |
| 2, 3, 4 | RULE_N, RULE_K, INSPECT_MS | read | Mirror of the last CONFIG |
| 5 | JOBS_DONE | read | Inspections finished (mod 65536) |
| 6–7 | LAST_JOB | read | Last finished job id, high word first |
| 8 | LAST_VERDICT | read | 0 none, 1 PASS, 2 FAIL |
| 9 | BENCH_COUNT | read | Benchmark records processed (mod 65536) |
| 100 | REQ_LEN | write | Number of ATR bytes in 101… (26, 74 or 138). Writing it in a Write Multiple that starts at 100 triggers the check |
| 101–169 | REQ_DATA | write | The ATR, 2 bytes per register, high byte first |
| 200 | RES_TEST_ID | read | test_id of the last processed request |
| 201–202 | RES_SEQ | read | Its seq, high word first |
| 203 | RES_STATUS | read | Its status flags (3.1) |
| 204 | RES_COUNT | read | +1 for every processed request (detects stale results) |

Functions: 03 Read Holding Registers (any address 0–255, up to 125 registers) and 16 Write Multiple Registers
(only the block starting at 100, up to 70 registers). Anything else is answered with an exception: 01 illegal
function, 02 illegal address (also function 06 and writes outside 100–169), or 03 illegal value.

One benchmark exchange:
1. **Write.** Function 16 writes registers 100… with `[len, ATR words]`. Its echo reply means **delivery only**.
2. **Read.** Function 03 reads registers 200–204.
3. **Check.** If RES_TEST_ID and RES_SEQ match the request and RES_COUNT has changed, the request is
   **complete**. Otherwise the result is **stale**: the gateway reads again, until the 1 s deadline.

## 4. Security (Milestone 2, requirement X)

| Layer | Where | What it stops | Evidence |
|---|---|---|---|
| Broker login | `broker.py`, users in `mqtt_users.json` (salted SHA-256) | Unknown clients and wrong passwords | `LOGIN REFUSED` in the broker window |
| Topic rules (ACL) | `broker.py` | A known user publishing or subscribing outside its topics, e.g. `viewer` sending commands | `ACL DENIED` in the broker window |
| Signed commands | `gateway.py` | Commands with a wrong key, an unknown user, a changed body, or replayed after 60 s | `[mqtt operator] REJECTED unauthorised …` in the gateway log |
| Command validation | `gateway.py` | Broken JSON, missing fields, unknown actions, out-of-range values | `REJECTED malformed …` / `REFUSED …` |
| Duplicate execution | `gateway.py` | The same `cmd_id` executed twice | `duplicate: not executed again` |

A note on the broker: while testing we found that amqtt sends a new client every retained message matching
*anyone's* subscription. `broker.py` fixes this, so a client only receives retained messages for topics it
subscribed to itself. Without the fix, `viewer` could see B's state.

A second one showed up only on the real boards. When B is reset and reconnects within 2 s, the broker has not
noticed the loss yet. Some seconds later it times out the **old** connection and publishes its last will, so B was
announced "offline" although it was online, and it stayed that way. `broker.py` now keeps the last will of a
connection back when the same client already has a newer one.

The third was found in our own Wireshark capture of the benchmark. amqtt forwards a message with the QoS of the
subscription and ignores the QoS it was published with; the MQTT rule is the **lower** of the two. In the first
benchmark, our "MQTT QoS 0" messages therefore reached B, and its answers came back, with QoS 1. `broker.py` now
applies the rule, `tests/run_tests.py` checks it, and the final capture (`evidence/captures/mqtt0_normal.pcapng`)
shows QoS 0 on the Wi-Fi link. The first benchmark is kept in `evidence/bench_first_matrix/` with the reason, and the
normal matrix was measured again.

Two more problems were found on the real boards, in B's own program and in the network stack:

- **Nagle's algorithm made MQTT about 100 ms slower.** A publish is a small TCP packet. With Nagle's algorithm on, a
  sender holds a small packet back until the previous one is acknowledged, while the receiver delays its
  acknowledgement. TCP_NODELAY is now set on the broker's connections, on the gateway's and on B's. The runs made
  before the change (one repetition) are kept in `evidence/bench_before_nodelay/`. At 16 B, MQTT QoS 0 / QoS 1 had a
  median round trip of 117 / 107 ms at 10 messages/s and 76 / 72 ms at 50/s. In the final runs the middle of the three
  repetitions is 8 / 9 ms at 10/s and 10 / 17 ms at 50/s.
- **A print could block B for ever.** B prints each message on its USB port. Core 3.3.4's `HWCDC::write` counts its
  retries from the print timeout, so a timeout of 0 makes the counter wrap around to about four billion. When a PC had
  opened B's USB port and then stopped reading, the print waited, B stopped answering, and the MQTT connection stayed
  up because it runs in its own task. With `Serial.setTxTimeoutMs(1)` B gives up after 1 ms. It was found when B stopped
  after its third job with nobody reading the port, proved by reading the port (B answered within a second), and fixed
  and tested in two 60-part and 40-part batches with the port opened and closed first.

Limits, stated honestly:
- MQTT runs without TLS on the team's own hotspot, so passwords and commands can be read by anyone on that network.
- The signature proves who sent a command and that it was not changed, but it does not hide it.
- The HTTP page has no login; it is reachable only on the hotspot.

## 5. Benchmark design

| Item | Value |
|---|---|
| Protocols | serial, tcp, udp, mqtt0, mqtt1, modbus |
| Payload | 16, 64, 128 bytes (+ 8-byte header + 2-byte CRC) |
| Messages per run | 500, seq 0–499 |
| Requested rate | 10 and 50 messages/s, sent on a fixed schedule. The achieved rate is recorded |
| Repetitions | 3 per condition |
| Deadline | 1000 ms. A valid answer later than this counts as **late** |
| Clock | `time.perf_counter()` on the gateway only: monotonic, one device |
| TCP_NODELAY | on for TCP, Modbus TCP, MQTT (section 4: why) |
| Normal matrix | 6 protocols × 3 sizes × 2 rates × 3 repetitions = 108 runs (about 65 min) |
| Fault runs | Each fault run separately over the same matrix: 6 protocols × 4 faults × 3 sizes × 2 rates × 3 repetitions = 432 runs (about 4 h) |
| Wired vs Wi-Fi | USB serial (ESP32 A, USB cable) is a different physical link: `bench_plots.py` reports it in its own tables, apart from the Wi-Fi protocols, and marks it "(wired)" in the plots |

**Order of the runs.** The protocol changes fastest: for one payload, rate and repetition the six protocols run
back to back. The hotspot shares its 2.4 GHz channel with other Wi-Fi traffic, which comes and goes; with this order
a busy minute hits all protocols and not only one.

Measurements, for each run:

| Measurement | Definition |
|---|---|
| RTT mean / median / p95 | Over the valid answers, in ms. p95 is the nearest-rank 95th percentile |
| RTT std | Population standard deviation, in ms |
| Jitter | Mean absolute difference between the RTTs of consecutive valid answers, in ms |
| Goodput | payload_len × valid unique answers / (last valid answer − first send), in bytes/s. Headers, framing, retries and duplicates are excluded |
| Success rate | Valid answers within the deadline / records sent, in % |
| Errors (counts) | missing (no answer), late, corrupted (flagged by the receiver, or an answer with a bad CRC), duplicate (flagged by the receiver, or more answers than requests), out-of-order (answers arriving after a higher seq), gaps (flagged by the receiver) |
| Recovery time | From the interruption to the first valid answer after the outage, in s |

Controlled faults, each run separately. Records 12, 37, 62 and so on (every 25th) are affected: 20 per run of 500.

| Fault | What the gateway does | Expected evidence |
|---|---|---|
| omit | Does not send the record | 20 omitted; the receiver flags GAP on the next record |
| duplicate | Sends the record twice | The receiver flags DUPLICATE on the second copy |
| corrupt | Flips a payload byte after computing the CRC | The receiver flags CRC_BAD; the record counts as corrupted |
| disconnect | Halfway: serial, the gateway closes the COM port for 3 s; Wi-Fi protocols, it sends `DROP id 3000` and B switches its Wi-Fi off for 3 s | Records lost during the outage; the recovery time |
| unauthorised MQTT command | `operator_mqtt.py --bad-signature`, `--user mallory`, `--old`, `--malformed`, `--broker-pass wrong`, viewer publishing | Rejected and logged (section 4) |

Outputs in `bench_results/` (`bench_results_sim/` with the simulator):
- `raw/<time>_<protocol>_<size>B_<rate>ps_r<rep>_<fault>.csv`: one line per record.
- `summary.csv`: one line per run. Two columns say whether a run can be used:
  - `messages_planned`: the messages per run asked for.
  - `completed`: `yes` if the run went to the end, `no` if the operator stopped it halfway, `unknown` for a row
    written by an older version.
- From `bench_plots.py`: `tables.md`, `table_normal.csv`, `table_faults.csv`, `rtt_by_protocol.png`, `goodput.png` and `recovery.png`.

**Resuming and repeating runs:**
- **Skipping.** With "skip runs already done" ticked, a run is skipped only if `summary.csv` already has it
  with `completed = yes` and the same `messages_planned`. A run that was stopped halfway, or a quick try with
  fewer messages, is run again.
- **Which runs the plots use.** `bench_plots.py` uses only completed runs with one message count: the largest
  found, normally 500, or the count given with `--messages`. For each condition it takes the latest run, so
  running a condition again replaces its result instead of being averaged with it.
- **What was left out.** The first line of `tables.md` says how many runs were left out, and why.

## 6. Sequences

Production job over MQTT:

```mermaid
sequenceDiagram
  participant G as Gateway
  participant M as Broker
  participant B as ESP32 B
  G->>M: PUBLISH b/cmd "JOB 25" (QoS 1)
  M-->>G: PUBACK (broker has it)
  M->>B: "JOB 25"
  B->>M: b/evt "RCVD 25"
  M->>G: "RCVD 25" (1 delivery)
  B->>M: b/evt "OK 25"
  M->>G: "OK 25" (2 acceptance)
  Note over B: inspect inspect_ms
  B->>M: b/evt "DONE 25 PASS"
  M->>G: "DONE 25 PASS" (3 completion + verdict)
```

Modbus benchmark exchange:

```mermaid
sequenceDiagram
  participant G as Gateway (client)
  participant B as ESP32 B (server :502)
  G->>B: FC16 write 100.. [len, ATR]
  B-->>G: FC16 echo (delivery only)
  G->>B: FC03 read 200..204
  B-->>G: test_id, seq, status, count
  Note over G: match + count changed = completion, else stale: read again
```
