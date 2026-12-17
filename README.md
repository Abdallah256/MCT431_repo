# MCT431 Milestone 2: protocol migration, security and full benchmark (V1.0)

The Milestone 1 production line keeps running. **ESP32 A** makes numbered parts and sends them to the
**gateway laptop** over a USB cable (SLIP, ATR frames, CRC-16). The gateway queues the parts and sends them to
**ESP32 B**, which applies the examiner's rule *FAIL if (part_id + K) mod N == 0*.

Milestone 2 changes and adds:

- **Production link to B: MQTT QoS 1**, through a broker on the gateway laptop (`broker.py`).
- **Operator over MQTT**: signed commands and live status, next to the web page. Unauthorised or malformed
  commands are rejected and logged.
- **Benchmarking mode**: the same test record over USB serial, TCP, UDP, MQTT QoS 0/1 and Modbus TCP, across
  the full test matrix, with integrity checks, error tallies and controlled fault tests.
- **A disconnection interrupts a batch, it does not cancel it**: the line goes to Fault (safe state) and, when
  the device is back, the same batch continues where it stopped (DESIGN.md section 2).

**→ How it all works: [DESIGN.md](DESIGN.md).**
**→ Set up a laptop: [SETUP.md](SETUP.md).**
**→ Run the demo and the benchmark on the boards, step by step: [RUN_MILESTONE2.md](RUN_MILESTONE2.md).**

| File | What |
|---|---|
| `station_a/station_a.ino` | ESP32 A: production station, plus the serial benchmark responder |
| `station_b/station_b.ino` | ESP32 B: inspection over MQTT, plus the benchmark servers (TCP 6000, UDP 6001, Modbus 502, MQTT) |
| `broker.py` | The MQTT broker (amqtt): login, topic rules, fixes for three amqtt bugs (DESIGN.md section 4) |
| `gateway.py` | The gateway: production, modes, MQTT link, operator HTTP/WebSocket/MQTT, runs the benchmark |
| `bench.py` | The benchmark harness: transports, the schedule, measurements, faults, CSV output |
| `atr.py` | Shared byte formats: ATR, benchmark answer and status flags, SLIP, CRC-16 |
| `modbus.py` | Our own Modbus TCP client and server logic, and the register map |
| `operator.html` | The operator page: Production / Benchmarking mode, batch controls, benchmark panel with a results view (chart and tables) after each run, and a Justification tab with the figures from `justification/` |
| `operator_mqtt.py` | Operator over MQTT (signed commands, status), including the unauthorised-command tests |
| `simulator.py` | Optional fake ESP32 A and B speaking all the protocols, for testing without hardware |
| `tests/run_tests.py` | Automated system test with the simulator, 93 checks, including disconnect-and-continue tests (about 4 minutes) |
| `bench_plots.py` | Turns `bench_results/summary.csv` into tables and comparison plots |
| `mct431.lua` | Wireshark add-on: Milestone 1 messages, simulated serial, benchmark records on TCP 6000 / UDP 6001 |
| `annotate_mqtt.py`, `annotate_bench.py` | Add Wireshark packet comments to captures of the production link and of the benchmark |
| `bench_results/` | The measurements of the real boards: raw CSV, `summary.csv`, tables and plots |
| `evidence/` | Security and disconnect test records, annotated captures (`captures/`), the runs set aside and why (`bench_disturbed/`, `bench_first_matrix/`, `bench_before_nodelay/`) |
| `batch_state.json` | Written while a batch runs, so a restarted gateway can continue it. Deleted when the batch ends |
| `report/` | The Milestone 2 report |
| `justification/` | The figures that justify our protocol choices (`figures/`), drawn from our own results by `make_figures.py`; every number used is in `numbers_used.txt`. The operator page's Justification tab shows them |
| `capture_wifi.ps1`, `annotate_capture.py` | Capture the Wi-Fi links with Windows' pktmon (no Wireshark needed to record) |
| `requirements.txt` | Python libraries: aiohttp, pyserial, paho-mqtt, amqtt |

## Start with one double-click

| File | What it does |
|---|---|
| `start_simulator.bat` | **No boards.** Opens three windows: MCT431 1 broker, 2 simulator, 3 gateway. Then opens the operator page. |
| `start_boards.bat` | **Real boards.** See the steps below. |
| `stop_mct431.bat` | Closes all MCT431 windows. |

What `start_boards.bat` does:
1. Checks the laptop's Mobile hotspot. If it is off, it opens the hotspot settings page and waits for you to turn it on.
2. Finds ESP32 A's COM port by itself. To choose it yourself, run `start_boards.bat COM5`.
3. Opens two windows, MCT431 1 broker and 2 gateway.
4. Opens the operator page.

Then power ESP32 B.

Both start files:
- First close any MCT431 windows left from last time, so double-clicking twice is safe.
- Wait until each program is really ready before starting the next one.
- On a new laptop, offer to create the Python environment (`.venv`).

The steps are in `start_mct431.ps1`.

## Quick start without hardware, by hand

```bash
py -3 -m venv .venv
```

```bash
.venv\Scripts\pip install -r requirements.txt
```

Then three windows, in this order:

```bash
.venv\Scripts\python broker.py
```

```bash
.venv\Scripts\python simulator.py
```

```bash
.venv\Scripts\python gateway.py socket://127.0.0.1:7000
```

Open http://localhost:8080. Production mode works as in Milestone 1. Switch to **Benchmarking** to run the
benchmark.

With the simulator, the benchmark results go to `bench_results_sim/`. With the boards they go to
`bench_results/`, so simulator numbers can never mix with real ones. To plot the simulator results:
`.venv\Scripts\python bench_plots.py bench_results_sim`.

The automated test runs everything by itself (close the three windows first):

```bash
.venv\Scripts\python tests\run_tests.py
```
