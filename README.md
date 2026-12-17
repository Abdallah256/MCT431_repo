# MCT431 Milestone 1: minimal version (V0.5)

A pretend factory: **ESP32 A** makes numbered parts and sends them over a **USB cable** (SLIP framing,
ATR frames with CRC and sequence numbers) to a **gateway PC**. The gateway queues them and sends them
over **Wi-Fi/TCP** (length-prefixed messages) to **ESP32 B**, which applies the examiner's rule
*FAIL if (part_id + K) mod N == 0*. An operator controls it from a web page (HTTP commands, WebSocket
live status).

**→ The full explanation, from zero, is in [GUIDE.md](GUIDE.md).**
**→ Setting it up on a new laptop, step by step: [SETUP.md](SETUP.md).**

| File | What |
|---|---|
| `station_a/station_a.ino` | ESP32 A, production station |
| `station_b/station_b.ino` | ESP32 B, inspection station (set Wi-Fi name, password and gateway IP at the top) |
| `gateway.py` | the gateway |
| `operator.html` | the operator page, served by the gateway |
| `simulator.py` | optional: fake ESP32 A and B for testing without hardware |
| `requirements.txt` | Python libraries: aiohttp, pyserial |
| `capture_wifi.ps1` | evidence: capture the Wi-Fi TCP link without Wireshark (run as administrator, GUIDE.md section 10) |
| `annotate_capture.py` | evidence: fixes the capture for Wireshark and adds packet comments (run by `capture_wifi.ps1`) |
| `mct431.lua` | evidence: Wireshark add-on that shows our TCP messages by name (`JOB 3143`), for filters and graphs (GUIDE.md section 10) |
| `gateway_commented.py` | gateway.py with a comment on every line, for studying (same code) |
| `study/` | for studying: what every file does (`study/README.md`), and every other code file with a comment on every line (same code) |
| `tests/run_tests.py` | automated system test with the simulator: 25 checks in about 30 s |
| `DESIGN.md`, `diagrams/` | architecture and state diagrams, and the full message specification |
| `RESULTS.md` | Milestone 1 comparison plots with their interpretation, and the protocol choice for each task |
| `plots/` | the three plots and `make_plots.py`, which recomputes them from `logs/` |
| `MCT431_Milestone1_Walkthrough.docx` / `.pdf` | the presentation walkthrough: every block and screen explained with screenshots |
| `logs/` | the evidence from the test runs: gateway logs, parts CSVs, ESP32 B's serial output, the Wi-Fi capture |

## Quick start without hardware

```bash
py -3 -m venv .venv
```

(`py -3`, not `python`: on Windows `python` may open a broken Microsoft Store shortcut.)

```bash
.venv\Scripts\pip install -r requirements.txt
```

```bash
.venv\Scripts\python simulator.py
```

In a second terminal:

```bash
.venv\Scripts\python gateway.py socket://localhost:7000
```

Open http://localhost:8080 and press **Start**.

## With the boards

The network is the gateway laptop's own Windows **Mobile hotspot** (no phone hotspot, no router): name
`MCT431-GW`, password `mct431pass`, band **2.4 GHz**, Power saving **off**. The laptop is then always at
`192.168.137.1`. Setup and the 2.4 GHz trap: GUIDE.md section 9.3.

Flash both sketches (Arduino IDE, board *ESP32 Dev Module*). Plug ESP32 A into the gateway laptop, then run:

```bash
.venv\Scripts\python gateway.py COM11
```

(use A's COM port). The operator PC joins `MCT431-GW` and opens http://192.168.137.1:8080. The page shows
whether the laptop hotspot is on. Details: GUIDE.md section 9.4.
