# Study folder: what every file does, then every line

This folder is **for studying only**. The commented copies are not used to run anything, and none of this
folder goes into the Milestone 1 submission.

How to read it:

1. Read this page first. It says what each file in the project is for and how the files work together.
2. Then open a file's commented copy (the table below). Each copy starts with:
   * the file in general
   * a map of its blocks.

   After that, every block has a box that explains it, and every line of code has a comment just above it.
3. The **code** in every copy is exactly the same as in the real file: only comment lines were added.
   This was checked by machine (see "How the copies were checked" at the end).

| Real file | Its commented copy |
|---|---|
| `gateway.py` | `../gateway_commented.py` (made earlier; kept in the main folder) |
| `station_a/station_a.ino` | `station_a_commented.ino` |
| `station_b/station_b.ino` | `station_b_commented.ino` |
| `operator.html` | `operator_commented.html` |
| `simulator.py` | `simulator_commented.py` |
| `tests/run_tests.py` | `run_tests_commented.py` |
| `capture_wifi.ps1` | `capture_wifi_commented.ps1` |
| `annotate_capture.py` | `annotate_capture_commented.py` |
| `mct431.lua` | `mct431_commented.lua` |
| `plots/make_plots.py` | `make_plots_commented.py` |

**Why the copies are here and not next to the real files.** The Arduino IDE compiles *every* `.ino` file in
a sketch folder as one program. A copy placed in `station_a/` would give two `setup()` and two `loop()`
functions, and the sketch would no longer compile. Keeping all the copies here also keeps the real folders clean.

---

## 1. The system in one picture

```
 ESP32 A (production)                    GATEWAY PC                          ESP32 B (inspection)
 station_a.ino          USB cable        gateway.py           Wi-Fi          station_b.ino
 makes parts      ---- serial link ----> queue, logic,  <---- TCP port 5000 ---- inspects parts,
 PART 17                SLIP + ATR       reliability          length-prefixed    applies the rule
                        frames + CRC         ^
                                             |  HTTP commands + WebSocket status, port 8080
                                             |
                                       operator.html (in a browser)
```

* **A makes parts.** It never talks to B.
* **The gateway** receives the parts, keeps them in a queue and sends them one at a time to B.
* **B decides PASS or FAIL** with the rule *FAIL if (part_id + K) mod N == 0*.
* **The operator** starts, pauses, resumes and stops the batch from the web page and watches it live.

Without the two boards, `simulator.py` pretends to be both A and B, so the same gateway can be tested on one laptop.

---

## 2. Every file, by job

### 2.1 The system itself (these run during the demo)

| File | Runs on | What it does |
|---|---|---|
| `station_a/station_a.ino` | ESP32 A | **The production station.** When the gateway says `START`, it makes one numbered "virtual" part every *cycle time* and offers it to the gateway as `PART n`. It waits for `OK n` (taken), `FULL n` (queue full: it keeps the part and asks again every 100 ms) or `BAD n` (refused). It resends after 300 ms without an answer and gives up after 5 sends. It executes `START/PAUSE/RESUME/STOP` and answers each one with `RCVD`, `OK`/`BAD` and `DONE`. It ignores a command it already executed. It sends a heartbeat `HB` every second. Every message goes over the USB cable as an ATR frame (header, text, CRC-16) wrapped in SLIP. |
| `station_b/station_b.ino` | ESP32 B | **The inspection station.** It joins the laptop's Wi-Fi hotspot and connects to the gateway on TCP port 5000. It reconnects by itself when the link drops. It receives `CONFIG id N K inspect_ms` (the rule and the inspection time) and `JOB id`. For each job it waits *inspect_ms* and then answers `DONE id PASS` or `DONE id FAIL` using the rule. It remembers the last 16 jobs so a repeated job is not inspected twice. It sends `HB` every second. Each TCP message is a 2-byte length followed by the text. It also prints every message it receives and sends (except its own heartbeats) on its USB Serial Monitor, for evidence. |
| `gateway.py` | the laptop (Python) | **The centre of the system.** It talks to A over the serial port (SLIP + ATR + CRC + sequence numbers) and to B over TCP (length prefix). It keeps the queue of parts (limited size; when full, A is told `FULL`) and sends the parts to B one at a time. It counts PASS/FAIL and ends the batch with a report. It makes every command reliable with ids, the three answers, a 1 s timeout and at most 3 sends. It watches heartbeats (3 s silence means offline, and the gateway goes to the safe *Fault* state). It runs the web server for the operator page. It writes `logs/gateway_<time>.log` (every event) and `logs/parts_<time>.csv` (one line per inspected part). Its line-by-line copy is `../gateway_commented.py`. |
| `operator.html` | the operator's browser (served by the gateway) | **The operator page.** It has the settings form (count, cycle time, K, N, inspection time, queue size), the Start / Pause / Resume / Stop buttons, the live status (state, counters, queue, the state of A and B, the last messages) and the batch report. Buttons send `HTTP POST /api/<action>` with a fresh `cmd_id`. The status arrives by itself twice a second over a WebSocket (`/ws`). |
| `requirements.txt` | (read by pip) | The two Python libraries the gateway needs: `aiohttp` (web server + WebSocket, works with asyncio) and `pyserial` (the serial port). `pip install -r requirements.txt` installs them. |
| `next_id.txt` | (written by the gateway) | One number: the next command id. `gateway.py` saves it so ids **never repeat, even after the gateway restarts**. Without it, a new `START 1` could look like an old, already-executed command to ESP32 A, and A would skip it. Do not edit it. |

### 2.2 Testing without the boards

| File | What it does |
|---|---|
| `simulator.py` | **Fake ESP32 A and fake ESP32 B in one Python program.** Fake A listens on TCP port 7000. The gateway opens it as the "serial port" `socket://localhost:7000`, and the bytes are exactly the SLIP + ATR frames the real A sends. Fake B connects to the gateway on port 5000 like the real B. Both follow the same protocol as the real boards (heartbeats, three answers, duplicates, the rule), so the gateway cannot tell the difference. |
| `tests/run_tests.py` | **The automated system test.** It starts the simulator and the gateway in a temporary folder and presses the operator buttons through the same HTTP API the page uses. It then checks the results: the counters, the rule, the CSV, pause/resume, full queue, stop, duplicate commands, bad input, the Fault when B disappears, and recovery when messages are lost. The lost messages come from a patched "lossy" copy of the simulator. It reports **25 checks** in about 30 s. Run it with `.venv\Scripts\python tests\run_tests.py`. |

### 2.3 Evidence tools (Wireshark and captures)

| File | What it does |
|---|---|
| `capture_wifi.ps1` | **A PowerShell script that records the Wi-Fi TCP link** with the Windows tool `pktmon`, so no extra software is needed. It must be run as administrator. It captures port 5000, stops when you press Enter, and converts the recording to `.pcapng`. It then runs `annotate_capture.py`. |
| `annotate_capture.py` | **Fixes the pktmon capture for Wireshark.** pktmon records every packet several times, once per point in the Windows network stack, so this script keeps one copy of each. It also adds a comment to each packet saying which message it carries (`JOB 3143`, `DONE 3143 PASS`, ...). The output is `*_annotated.pcapng`. |
| `mct431.lua` | **A Wireshark add-on (a "dissector") written in Lua.** Wireshark does not know our messages, so without it a packet shows only "TCP, 14 bytes". With it, Wireshark names every message. On **port 5000** (gateway and B) it splits the length-prefixed messages and shows `JOB 25`, `DONE 25 PASS`, `HB`. On **port 7000** (gateway and simulator's A) it removes SLIP, reads the ATR header and checks the CRC (`PART 2 (seq 4, CRC ok)`). It adds display-filter fields such as `mct431.type == "JOB"`, which the Flow Graph and I/O Graph use. |

### 2.4 Results

| File | What it is |
|---|---|
| `plots/make_plots.py` | **Draws the three Milestone 1 plots** from the saved logs. It recomputes everything from `logs/`, so the numbers can be reproduced. It needs `pip install matplotlib`. |
| `plots/queue_two_cases.png` | The queue length over time in two cases: inspection faster than production (the queue stays near 0) and slower (the queue fills up, then production is blocked). The shaded band is the pause. |
| `plots/time_in_system.png` | The time each part spent in the system: from the moment the gateway queued it until B's verdict arrived. |
| `plots/delivery_rtt.png` | The round-trip time of the serial link (A) and of the TCP link (B): send a message, get its answer. Log scale, box plot plus every single measurement. |
| `RESULTS.md` | The plots with their numbers and what they mean, plus the table of which protocol was chosen for each task and why. |

### 2.5 Design and documentation

| File | What it is |
|---|---|
| `DESIGN.md` | The design document: the architecture, the states of the line (Idle / Running / Paused / Fault) and what moves between them, the **full message specification** (every message, its fields, the frame formats, with a real frame decoded byte by byte), the reliability rules and a sequence diagram. |
| `diagrams/architecture.png` | The picture of the devices, links and protocols (used in DESIGN.md). |
| `diagrams/states.png` | The state diagram (used in DESIGN.md). |
| `README.md` | The short front page of the project: the list of files and the quick start. |
| `SETUP.md` | Step by step: setting the project up on a new laptop (Python, the libraries, the Arduino IDE and ESP32 boards, the hotspot, flashing, the test run). |
| `GUIDE.md` | The long explanation of the whole project from zero: concepts, protocols, every part of the code, the hardware set-up, the evidence and the tests. |
| `MCT431_Milestone1_Walkthrough.docx` / `.pdf` | The presentation walkthrough: every code block, the GUI and its output, explained with screenshots, plus likely TA questions. The same content is in the online doc. |
| `gateway_commented.py` | `gateway.py` with a comment on every line (study copy, same code). |
| `study/` | This folder: this overview plus the commented copies of all the other code files. |

### 2.6 The evidence in `logs/`

Every time the gateway starts it creates a new pair of files named after the start time, `gateway_YYYYMMDD_HHMMSS.log` and `parts_YYYYMMDD_HHMMSS.csv`. The CSV columns are `batch, part_id, verdict, time_in_system_ms`.

| Run (26 Oct 2026) | What happened |
|---|---|
| `13:45:56` (`..._134556`) | A came from the simulator, but **B never connected**. Only heartbeats were recorded and the parts CSV is empty. This was a failed set-up attempt, kept for honesty, not used. |
| `13:57:34` (`..._135734`) | A was the simulator, **B was the real ESP32** (it connected over the hotspot). Batch 1: 10 parts, 8 PASS and 2 FAIL. Batch 2: 6 parts, 4 PASS and 2 FAIL. `espB_serial_20261026_135734.txt` is B's own serial monitor from this run (`RX CONFIG 1 5 2 800`, `TX DONE 3 FAIL`, ...). |
| `14:04:10` (`..._140410`) | **Both real boards** (A on COM11). Two complete batches (10 and 8 parts). `make_plots.py` uses this run for the queue plot. |
| `14:08:40` (`..._140840`) | Three long batches (target 1000 parts) with both boards. Each one ended in the safe Fault state and was then stopped by the operator. Batch 1: nothing came from A for 3 s ("A offline"). Batch 2: B did not answer `JOB 1103` after 3 tries. Batch 3: B's TCP link dropped ("B offline"). B reconnected by itself afterwards. These are the failure-handling evidence. |
| `14:43:02` (`..._144302`) | Both boards, a 6-part batch, recorded **at the same time as the Wi-Fi capture** `wifi_capture_20261026_144240.*`. |
| `15:16:31` (`..._151631`) | Both boards, five batches, including a B outage and recovery in batch 3. It is the largest log and gives most of the round-trip-time samples. |

The capture files:

* `wifi_capture_20261026_144240.etl` is pktmon's raw recording.
* `.pcapng` is the same recording converted for Wireshark.
* `_annotated.pcapng` is the cleaned and commented version: open this one.

### 2.7 Other things in the folder (not part of the project's code)

| File | What it is |
|---|---|
| `.venv/` | The Python "virtual environment": a private copy of Python plus `aiohttp` and `pyserial`, so the project does not depend on what else is installed. It is made by `py -3 -m venv .venv`. Never copy it to another laptop; create it again there. |
| `MCT431_Milestone1_2026-10-26.zip` | The zip made on 26 Oct for a friend. It is now out of date (it is missing the tests, plots, DESIGN.md and this folder). |
| `Test 1 wireshark..pcapng` | Your own 49-minute Wireshark capture. It is not annotated and it contains another device's traffic. |

---

## 3. How the files work together during a run

1. `pip install -r requirements.txt` puts the libraries into `.venv`.
2. You start `gateway.py` with the port of A (`COM11`), or with `socket://localhost:7000` after starting `simulator.py`.
3. The gateway opens the serial port to A, waits for B on TCP 5000 and serves `operator.html` on port 8080.
4. You press **Start** on the page. The page posts `/api/start`, and the gateway sends `CONFIG` to B and `START` to A.
5. A sends `PART n`, the gateway queues the part, sends `JOB n` to B, and B answers `DONE n PASS/FAIL`.
6. While this happens, the gateway writes `logs/gateway_*.log` and `logs/parts_*.csv` and pushes the status to the page.
7. Afterwards:
   * `make_plots.py` turns the logs into the plots for `RESULTS.md`.
   * `capture_wifi.ps1` + `annotate_capture.py` + `mct431.lua` show the same messages in Wireshark.
   * `run_tests.py` repeats all of this automatically with the simulator.

---

## 4. How the copies were checked

Each copy was built by inserting comment lines only. A program then removed those comment lines again and confirmed that the result is **byte-for-byte identical** to the real file. On top of that, each copy was run through the tool for its language:

| Copy | Check |
|---|---|
| Python copies | Python parsed each copy and the original; the program structures (the "AST") are identical. |
| `.ino` copies | Each was compiled for the ESP32 with the Arduino command-line compiler. |
| `operator_commented.html` | The JavaScript inside was syntax-checked with Node.js. |
| `capture_wifi_commented.ps1` | It was parsed by PowerShell's own parser with no errors. |
| `mct431_commented.lua` | Wireshark (tshark) loaded it and decoded the annotated capture exactly as the original add-on does. |
