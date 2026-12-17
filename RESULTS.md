# Milestone 1 results: comparison plots and protocol choice

The two speed cases behave as required: the queue fills and production is blocked when production is faster,
and it stays near empty when inspection is faster. On the links, Wi-Fi TCP is usually as fast as USB serial
(median 7 ms against 11 ms), but 1 round trip in 20 takes over 200 ms. The 1 s acknowledgement timeout stays
twice as long as the slowest delivery seen. The formal protocol benchmark (ATR test records, 500 messages per
run, the full test matrix) belongs to Milestone 2, as the project description states.

**Data.** All numbers come from the runs with **both real boards** on 26 Oct 2026 (`logs/`). Every time is
measured on one device, the gateway, from its own log timestamps (1 ms resolution); no two clocks are
subtracted. The plots and every number below are recomputed by `plots/make_plots.py`.

## 1. The queue in the two speed cases (requirement V)

![Queue length over time in the two speed cases](plots/queue_two_cases.png)

Source: `logs/gateway_20261026_140410.log`, batch 1 and batch 2. The queue length is rebuilt from the log:
+1 when a part is queued, -1 when it is sent to ESP32 B as a JOB.

* **Production faster than inspection** (one part every 300 ms, one inspection every 800 ms, capacity 3). The
  queue reaches 3 after 1.2 s and stays there until well after ESP32 A hands over its last part (5.6 s); from
  6.5 s it drains, one part per inspection. It never goes above 3. The short dips to 2 are the moments between a part leaving for inspection and ESP32 A's held part
  arriving; A asks again every 100 ms, so the gap is short. This is the **full-queue policy, block
  production**, at work. All 10 parts were inspected, 8 accepted and 2 rejected. The batch took 9.0 s, about
  10 inspections of 0.8 s plus the message delays: inspection sets the pace.
* **Inspection faster than production** (one part every 400 ms, one inspection every 150 ms). Each part
  leaves the queue within 31 ms (0 to 31 ms measured), so the queue is never longer than 1 and is empty almost all the time.
  The grey band is a Pause given by the operator: nothing was produced or inspected during it.

## 2. Time each part spends in the system

![Time in system for each part of the two batches](plots/time_in_system.png)

Source: `logs/parts_20261026_140410.csv` (time from entering the queue until the verdict, in ms).

* **Production faster:** each of the first parts waits about 0.54 s longer than the one before (1,103, 1,655,
  2,187, 2,737, 3,263 ms). That is one inspection time (800 ms) minus one cycle time (300 ms), plus about
  30 ms of messages. From part 5 on, the time levels off at about 3.3 s: a part entering a full queue waits for
  the 3 parts ahead of it, then its own inspection. Without the capacity limit the wait would keep growing for
  every part.
* **Inspection faster:** between 0.18 and 0.42 s. That is the 150 ms inspection plus the message delays on the
  Wi-Fi link, whose spread is shown in plot 3.

## 3. Delivery round trip: USB serial vs Wi-Fi TCP

![Delivery round trip on USB serial and on Wi-Fi TCP](plots/delivery_rtt.png)

Measured from the gateway sending a command or job until the station's `RCVD` (delivery) comes back. On
serial, these are START, PAUSE, RESUME and STOP to ESP32 A; on TCP, JOB and CONFIG to ESP32 B. Messages that
were sent again after a timeout are left out. Sources: every gateway log with the real boards.

| Link | Samples | Median | Mean | 95th percentile | Std. deviation | Min | Max |
|---|---|---|---|---|---|---|---|
| USB serial, gateway to ESP32 A | 19 | 11.0 ms | 12.9 ms | 21.0 ms | 5.1 ms | 6.0 ms | 22.0 ms |
| Wi-Fi TCP, gateway to ESP32 B | 940 | 7.0 ms | 45.5 ms | 235.0 ms | 80.0 ms | 3.0 ms | 507.0 ms |

* **Typical case: TCP is faster.** At 115200 baud a START frame (about 30 bytes) takes about 2.6 ms on the wire
  and the RCVD frame about 1.6 ms. The USB-to-serial chip also buffers bytes before passing them on. Wi-Fi
  moves a 10-byte message in a small fraction of a millisecond.
* **Worst case: TCP is far less predictable.** 1 round trip in 20 takes over 235 ms, the longest 507 ms, and
  the standard deviation is 16 times that of serial. The likely cause is the ESP32's Wi-Fi power saving, which
  is on by default and which station_b.ino does not switch off: between the hotspot's beacons (about 100 ms
  apart) the radio sleeps, so a message can wait for it to wake. Wi-Fi retransmissions add to it. This was
  not tested here; the Milestone 2 benchmark can compare it with `WiFi.setSleep(false)`.
* **What it means for the design.** The 1 s acknowledgement timeout is twice the slowest delivery seen
  (507 ms), so in normal operation no message is sent again by mistake. The 3 s heartbeat limit is six times
  it, so a slow Wi-Fi moment is not mistaken for a lost station.
* **Limits.** Serial has only 19 samples, because only commands get a `RCVD` on that link (parts are answered
  with OK or FULL). The timestamps are the log's wall clock, read on one device, for intervals under 1 s. The
  Milestone 2 benchmark harness will use a monotonic timer, fixed test records and the full test matrix.

## 4. Protocol choice for each production-system task

Each task's choice follows from what that task needs and from the measurements above. Milestone 2 benchmarks
the alternatives (UDP, MQTT, Modbus TCP) and revisits the inspection link.

| Task | Protocol used | Why this one | Alternatives and why not (for now) |
|---|---|---|---|
| Handing over parts and commands to the production station (ESP32 A) | USB serial with SLIP framing, ATR frames, CRC-16 and sequence numbers | The project asks for a wired point-to-point link here. One cable carries power and data, with no network to set up. It has the steadiest timing measured: 95% of round trips under 21 ms, standard deviation 5 ms. SLIP marks the frame boundaries, the CRC catches damaged frames and the sequence numbers reveal lost ones; serial has none of these by itself. In the run with both boards: 0 dropped frames and 0 sequence jumps. | Wi-Fi TCP would remove the cable but add the Wi-Fi tail (up to 0.5 s) to every part hand-over. UDP has no delivery guarantee at all. |
| Sending inspection jobs to ESP32 B and getting the verdicts | TCP over Wi-Fi, 2-byte length in front of each message, with application replies RCVD, OK/BAD, DONE | B is wireless. TCP delivers every byte in order and tells the gateway when the connection closes. A length prefix is enough framing because TCP never delivers damaged bytes. TCP's own acknowledgement only proves the bytes arrived, so the application adds acceptance and completion, and DONE carries the verdict with the job's id. Typical round trip 7 ms; the 1 s timeout covers the 507 ms worst case. | UDP: no delivery or order guarantee, so we would have to build retransmission and ordering ourselves for every job. MQTT and Modbus TCP: candidates to be benchmarked in Milestone 2. |
| Giving ESP32 B the examiner's rule (N, K, inspection time) | CONFIG on the same TCP link, checked by B, answered BAD with a reason when invalid | Requirement III asks for a validated command with an id and an acknowledgement, applied live. Reusing the job link needs no second connection. | A hard-coded rule is not allowed. |
| Operator commands (Start, Pause, Resume, Stop) | HTTP POST with a JSON body carrying a cmd_id | A button press is one request with one answer, which is exactly what HTTP is. Every browser has it built in. The cmd_id lets the gateway execute a repeated request only once. | Sending commands over the WebSocket would also work, but HTTP gives each command its own answer for free. |
| Operator live status (state, counters, queue, events) | WebSocket, JSON pushed twice a second | The gateway pushes changes without the page asking. One open connection serves every update, which is faster and lighter than repeated polling. | HTTP polling: an extra request every update, and changes show up later. MQTT: added in Milestone 2. |
| Noticing a lost station and stale data | A heartbeat every second on each link, offline after 3 s; late replies ignored by id | It reuses the existing links. It catches a station that stops answering even when no connection is formally closed, which TCP alone can take minutes to notice. Faults were detected in 0.12 s (A's cable), 0.44 s (hotspot off) and 3.0 s (B switched off). | Relying on TCP connection errors alone: too slow and does not cover the serial link. |

## 5. How to reproduce

* **Plots and numbers:** `.venv\Scripts\pip install matplotlib` once, then
  `.venv\Scripts\python plots\make_plots.py`.
* **The automated system test:** `.venv\Scripts\python tests\run_tests.py`. It runs the gateway with the
  simulator in a temporary folder and checks 25 behaviours: both speed cases, the full-queue policy,
  Pause/Resume, Stop, a refused rule, a repeated operator command, the CSV, unique ids, a Fault when ESP32 B is
  lost, and a run in which the simulator loses one OK, one JOB and one DONE on purpose (each part is still
  counted once). It takes about 30 s; ports 5000, 7000 and 8080 must be free.
* **The tests with the real boards:** GUIDE.md section 11.
