# Running Milestone 2 on the boards: demo, evidence and the full benchmark

This is the order to follow with the real ESP32s. Everything is measured on the gateway laptop.

- The benchmark writes its CSVs to `bench_results/`.
- The gateway writes its logs to `logs/`.
- Wireshark records the packets.

Plan about **5 hours** for the full benchmark: 108 normal runs (about 65 min) and 432 fault runs (about 4 h),
plus set-up. It can be split over several sittings: finished runs are skipped when you press Run again.

Use **four devices**, as the project asks: ESP32 A, ESP32 B, the gateway laptop, and a separate **operator PC**
(a second laptop or a phone) on the hotspot `MCT431-GW`. Run the demo from the operator PC, not from the gateway
laptop's own browser.

## 1. Before you start

1. The laptop's **Mobile hotspot** is ON: name `MCT431-GW`, password `mct431pass`, band **2.4 GHz**, power saving
   off (same as Milestone 1).
2. Python and the libraries are installed (`SETUP.md`).
3. Both boards are flashed with the **V1.0** sketches:
   - `station_a/station_a.ino` needs no settings.
   - `station_b/station_b.ino` needs the Wi-Fi name and password, and `MQTT_URI` = `mqtt://192.168.137.1:1883`.
     The user and password must match `broker.py` (default `espb` / `espb-pass`).
4. ESP32 A is plugged into the laptop. Note its COM port (Arduino IDE > Tools > Port).

## 2. Start the programs (three windows, in this order)

**Shortcut:** double-click `start_boards.bat`. It does everything in this section by itself:
- checks the hotspot;
- finds ESP32 A's COM port;
- opens the broker and gateway windows;
- opens the page.

`stop_mct431.bat` closes everything. The steps below are what it does, by hand.

```bash
.venv\Scripts\python broker.py
```

Window 1 prints `MQTT broker ready on port 1883`.

The first time, `broker.py` creates `mqtt_users.json` with the default users. Change the passwords before the
demo if you want (`python broker.py --add-user espb NEWPASS`). Then change the same password in
`station_b.ino` and re-flash.

```bash
.venv\Scripts\python gateway.py COM11
```

Window 2: use A's COM port. Check the log shows:

- `MQTT broker connected`
- `ESP32 B online at 192.168.137.x`
- `serial port COM11 open`

On the first start it also creates `operator_keys.json`. Copy it next to `operator_mqtt.py` on the operator PC.

Window 3 is optional: `.venv\Scripts\python operator_mqtt.py status` prints the live status published over MQTT.

The operator page is http://localhost:8080 (on the operator PC: http://192.168.137.1:8080).

## 3. Start a Wireshark capture (evidence)

1. Open Wireshark and choose the hotspot adapter (the one named like `Local Area Connection* 12`, the same as in
   Milestone 1).
2. Install the updated `mct431.lua` into the personal Lua plugins folder (Help > About Wireshark > Folders),
   then Analyze > Reload Lua Plugins.
3. Start capturing. Useful display filters:
   - `mqtt` (production and MQTT benchmark; Wireshark shows the topics and QoS)
   - `modbus || mbtcp`
   - `mct431bench` (TCP 6000 / UDP 6001 records)
   - `mqtt.topic contains "b/evt"` (B's RCVD / OK / DONE)
4. Keep separate captures for: the production demo, one benchmark run per protocol, and each fault test.
   Annotate them with Wireshark packet comments.

Without Wireshark: `capture_wifi.ps1` in an administrator PowerShell captures the same ports with pktmon.

## 4. Production demo over MQTT

On the page, stay in **Production** mode and enter the examiner's values: target, capacity, cycle, inspection, N, K.

1. **Both speed cases.**
   - Production faster: cycle shorter than inspection, so the queue fills and FULL blocks A.
   - Inspection faster: the queue stays near empty.
2. **Pause, Resume and Stop.**
   - **The command id goes through unchanged.** For each command the gateway window shows
     `[operator start 1029…] 1-DELIVERY: request arrived (HTTP from 192.168.137.x)`, then `[CONFIG 1029… …]` with
     `1-DELIVERY`, `2-ACCEPTANCE`, `3-COMPLETION` from ESP32 B and `[START 1029… …]` with the same three from ESP32 A:
     the same number on HTTP, on MQTT (Wireshark: `mct431/b/cmd`) and on the USB serial link. Keep a screenshot.
   - The address after `HTTP from` is the operator PC's (192.168.137.x, not 127.0.0.1): that shows the demo ran
     from the separate operator PC.
3. **Over MQTT,** from the operator PC (copy `operator_mqtt.py` and `operator_keys.json` to it, `pip install
   paho-mqtt`, and add `--host 192.168.137.1`). The broker window shows `login: client … user 'operator' from
   192.168.137.x`:
   `python operator_mqtt.py start target=10 capacity=3 cycle_ms=500 inspect_ms=1000 N=5 K=2`
4. **Disconnect and reconnect: the batch continues.** Start a batch of about 30 parts, then try each of
   these while it runs. Each time the line goes to **Fault** (safe state: no new parts, no new jobs). When the
   device is back, it returns to Running by itself and the **same batch** finishes with the right counts.
   - Unplug ESP32 A's USB cable for about 5 s, then plug it back in. The COM number must stay the same, so use
     the same USB socket.
   - Press ESP32 A's **EN** (reset) button. The log says `ESP32 A restarted (its frame counter went back to 0)`.
   - Unplug ESP32 B's power for about 5 s, then power it again. B forgets the rule; the gateway sends it again
     (log: `RECOVERY`, then a new `CONFIG` with the same N and K).
   - Turn the laptop's Mobile hotspot off for about 5 s, then on.
   - Close the broker window, then start `broker.py` again.
   - Close the gateway window, then start `gateway.py` again: it takes the batch over from `batch_state.json`.
   - Do one of them while the batch is **Paused**: it comes back Paused; press Resume.
   - Close the operator page and open it again: nothing happens to the batch.

   Look for `FAULT: ...` and then `RECOVERED after X s` in the gateway window. The batch report shows
   `faults` and `time_in_fault_s`. In `logs/parts_*.csv` every part id of the batch appears exactly once.
   Stop still ends a batch during a Fault if you want to give up.

In Wireshark (filter `mqtt`), every job shows `JOB id` on `mct431/b/cmd`, then `RCVD id`, `OK id` and
`DONE id PASS/FAIL` on `mct431/b/evt`, all with the same id.

## 5. The full benchmark

1. Click **Benchmarking**. The mode only changes while Idle.
2. **Normal matrix:** tick every protocol, every size and both rates, **Test type: none only**, Repetitions 3,
   Messages 500, then **Run**.
   - That is 108 runs. The page shows the progress and the latest results.
   - If something stops it, press Run again with the same settings. Runs that already **finished** with the
     same "Messages per run" are skipped. A run stopped halfway is run again.
   - A quick try with fewer messages, for example 10, never blocks the real 500-message runs.
3. **Fault runs:** un-tick `none`, tick `omit`, `duplicate`, `corrupt` and `disconnect`, keep every protocol,
   every size and both rates ticked, Repetitions 3, Messages 500, then Run.
   - The project's test matrix lists the test type next to the sizes, rates and repetitions, so each fault runs
     at every size and rate: 432 runs, about 4 hours.
   - The 72 fault runs at 64 B and 10 msg/s from 30 November are already finished and are skipped: 360 to go,
     about 3 hours. You can stop and press Run again later; only unfinished runs are done.
   - Keep the laptop on its charger. On our laptop, unplugging it was followed by ESP32 A going silent 14 s later, twice.
   - In the disconnect runs B switches its Wi-Fi off for 3 s (serial: the gateway closes the COM port for 3 s);
     the recovery time is measured.
4. **Unauthorised MQTT commands** (requirement X and fault test 4). Run each command below and keep a screenshot
   of the gateway and broker windows:
   - `python operator_mqtt.py mode mode=production --bad-signature`: gateway log `REJECTED unauthorised: bad signature`
   - `python operator_mqtt.py stop --user mallory`: `REJECTED unauthorised: unknown user`
   - `python operator_mqtt.py stop --old`: `REJECTED unauthorised: stale or replayed command`
   - `python operator_mqtt.py start --malformed`: `REJECTED malformed: not valid JSON`
   - `python operator_mqtt.py stop --broker-pass wrong`: broker `LOGIN REFUSED`
   - `python operator_mqtt.py stop --broker-user viewer --broker-pass viewer-pass`: broker `ACL DENIED`
   To see these commands in Wireshark, capture on "Adapter for loopback traffic capture" while running them on the
   gateway laptop, or on the hotspot adapter while running them on the operator PC (`--host 192.168.137.1`).
5. **Stale status** (requirement IX). Run `python operator_mqtt.py status`: it shows `LIVE` lines. Close the
   gateway window:
   - The client prints `GATEWAY OFFLINE` (the gateway's last will), then `STALE`.
   - The operator page shows the red NOT LIVE bar.

## 6. Plots and tables

```bash
.venv\Scripts\pip install matplotlib
```

```bash
.venv\Scripts\python bench_plots.py
```

It uses only runs that finished, all with the same message count: the largest found, normally 500, or the
count given with `--messages 500`. For each condition it uses only the latest run. Its first line and
`tables.md` say how many runs were left out, and why: stopped halfway, another message count, or replaced by
a later run.

This writes into `bench_results/`:
- `tables.md`: every number per condition and per fault.
- `rtt_by_protocol.png`, `goodput.png`, `recovery.png`.
- `table_normal.csv` and `table_faults.csv`.

The raw per-record CSVs are in `bench_results/raw/`.

## 7. Choosing the production protocol for the B link (requirement 1)

The code uses **MQTT QoS 1**. Confirm or change the choice with your own numbers from `tables.md`. Compare
custom TCP, MQTT QoS 1 and Modbus TCP on:

- **Delay against the job's time budget.** Compare the RTT median and p95 with the inspection time. A job takes
  inspect_ms + RTT.
- **Losses and recovery.** Use the success rate and the error counts from the normal runs, and the recovery time
  from the disconnect runs.
- **What each protocol gives for free:**
  - MQTT: login, topic rules, the last will for disconnection, decoupling through the broker, and the same broker
    as the operator.
  - Custom TCP: the lowest overhead, but everything is home-made.
  - Modbus TCP: polling. Every job needs a write plus repeated reads, and a write success is not completion.

Write the decision with the numbers into the report, and recommend a protocol for each task: streaming
production counts, commanding an inspection, operator status (requirement 5).

## 8. What to hand in (submission list in the project description)

| # | Item | Where it comes from |
|---|---|---|
| 1 | Source code, configuration, benchmark harness and scripts | this folder |
| 2 | Reproducible setup and test instructions | `SETUP.md`, this file, `tests/run_tests.py` |
| 3 | Architecture and state diagrams | `DESIGN.md` sections 1, 2 and 6 |
| 4 | Message specs, MQTT topics, Modbus register map | `DESIGN.md` section 3 |
| 5 | Raw CSV measurement results | `bench_results/raw/`, `bench_results/summary.csv` |
| 6 | Annotated Wireshark captures and serial logs | `evidence/captures/`, `logs/`, B's Serial Monitor |
| 7 | Comparison plots with units and interpretation | `bench_results/*.png` and the report |
| 8 | Justified protocol choice per task | the report (section 7 of this file says how to decide) |
| 9 | Contribution table (tasks, no percentages) | the team writes it |
| 10 | Live demo and individual oral explanation | sections 4 and 5 of this file |
