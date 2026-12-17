# MCT431 Milestone 2: setting it up on a new laptop

This folder is the whole Milestone 2 project: the code for both ESP32 boards, the MQTT broker, the gateway,
the operator page and MQTT tool, the benchmark harness, and the guides. Follow the steps in order.
**Steps 1–4 are enough to see everything work without any hardware.**

## What you need

| Thing | Needed for | Where to get it |
|---|---|---|
| Windows 10 or 11 laptop with Wi-Fi | everything: it runs the broker and the gateway, and makes the Wi-Fi network | |
| Python 3.11 or newer | broker, gateway, benchmark, simulator | <https://www.python.org/downloads/> (the default options include the `py` launcher) |
| Arduino IDE 2 with **esp32 by Espressif Systems** (we used 3.3.4) | flashing the boards (no extra libraries: the ESP32 core already contains its MQTT client) | <https://www.arduino.cc/en/software> |
| 2 ESP32 dev boards and 2 USB **data** cables | the real hardware | |
| Wireshark (optional) | looking at the traffic | <https://www.wireshark.org/> (keep "Install Npcap" ticked) |

## Step 1: Open a terminal in the project folder

Open the folder that contains `gateway.py` in File Explorer. Click the address bar, type `powershell` and press
Enter. Run every command below in this terminal (or in another one opened the same way).

## Step 2: Install the Python libraries (once)

```powershell
py -3 -m venv .venv
```

```powershell
.venv\Scripts\pip install -r requirements.txt
```

This installs four libraries:
- `aiohttp`: the web page and WebSocket
- `pyserial`: ESP32 A
- `paho-mqtt`: the MQTT client
- `amqtt`: the MQTT broker

(Use `py -3`, not `python`: on many PCs `python` opens a broken Microsoft Store shortcut.)

## Step 3: Try it without hardware

Open three terminals and run one command in each, in this order:

```powershell
.venv\Scripts\python broker.py
```

```powershell
.venv\Scripts\python simulator.py
```

```powershell
.venv\Scripts\python gateway.py socket://127.0.0.1:7000
```

Open <http://localhost:8080>. ESP32 A and B show **online**, and the MQTT broker shows **connected**. "Laptop
hotspot: OFF" is fine here. Run a batch in **Production** mode, then switch to **Benchmarking** and run one small
benchmark (for example 50 messages, 1 repetition). Stop the three programs with **Ctrl + C**.

## Step 4: The automated test

With the three programs stopped:

```powershell
.venv\Scripts\python tests\run_tests.py
```

It should end with `93 of 93 checks passed` (about 4 minutes). It covers:
- production over MQTT;
- lost messages;
- every benchmark protocol;
- the four fault tests;
- MQTT security.

## Step 5: The laptop's Mobile hotspot (once)

These are the same settings as in Milestone 1. Open Settings → Network & internet → **Mobile hotspot**:
1. Share from the laptop's Wi-Fi or Ethernet.
2. Properties → Edit:
   - name `MCT431-GW`
   - password `mct431pass`
   - band **2.4 GHz**
3. Turn Power saving **off**.
4. Turn the hotspot on.

`ipconfig` then shows `192.168.137.1` on an adapter called *Local Area Connection\* &lt;number&gt;*. ESP32s only see
2.4 GHz networks.

## Step 6: Flash the boards (once)

1. In the Arduino IDE: Boards Manager → install **esp32 by Espressif Systems**; then Tools → Board →
   **ESP32 Dev Module**.
2. **ESP32 B:** open `station_b/station_b.ino` and check the settings at the top:
   - `WIFI_SSID` and `WIFI_PASSWORD` (the hotspot);
   - `MQTT_URI "mqtt://192.168.137.1:1883"`;
   - `MQTT_USER "espb"` and `MQTT_PASS "espb-pass"` (they must match `mqtt_users.json`; see step 7).

   Upload it. Its Serial Monitor (115200) shows `Wi-Fi OK, my IP is …`, then `Connected to the MQTT broker` once
   the broker runs.
3. **ESP32 A:** open `station_a/station_a.ino`, upload it, then **close the Serial Monitor** (the gateway needs the
   port). Note its COM number.

**If ESP32 B is an ESP32-S3** (native USB, as on our board), choose Tools → Board → **ESP32S3 Dev Module** and set:
- USB CDC On Boot: **Enabled** (otherwise its Serial Monitor stays empty);
- Flash Size: **16MB**; Partition Scheme: **16M Flash (3MB APP/9.9MB FATFS)**; PSRAM: **OPI PSRAM** (for an N16R8 module).

The sketch compiles for a classic ESP32 too, with no change.

## Step 7: Run with the boards

1. Hotspot on, B powered, A plugged into the laptop.
2. Start `broker.py` first.
   - The first start creates `mqtt_users.json` with the default users (gateway, espb, operator, viewer).
   - To change a password: `.venv\Scripts\python broker.py --add-user espb NEWPASS`. Then put the same password
     in `station_b.ino` (for user espb) or in the gateway settings (for user gateway).
3. Start the gateway with A's COM port: `.venv\Scripts\python gateway.py COM5`.
4. If Windows Firewall asks, allow Python on **Private and Public** networks (the hotspot counts as Public).
5. Open <http://localhost:8080> (on the operator PC: <http://192.168.137.1:8080>).

`RUN_MILESTONE2.md` has the full demo and benchmark procedure.

**The operator PC over MQTT:** copy `operator_mqtt.py` and the `operator_keys.json` that the gateway creates
on its first start, then run, for example:

```powershell
python operator_mqtt.py status --host 192.168.137.1
```

## Step 8 (optional): Wireshark

Install the add-on:

```powershell
New-Item -ItemType Directory -Force "$env:APPDATA\Wireshark\plugins"
```

```powershell
Copy-Item mct431.lua "$env:APPDATA\Wireshark\plugins\" -Force
```

Capture on the hotspot adapter. Useful filters:
- `mqtt`: production and the MQTT benchmark
- `mbtcp`: Modbus
- `mct431bench`: the TCP 6000 and UDP 6001 benchmark records

## If something goes wrong

| Problem | Fix |
|---|---|
| Gateway log: `MQTT broker refused the gateway's login` | the gateway's user/password are not in `mqtt_users.json`. The defaults are gateway / gateway-pass (or set `MCT431_MQTT_USER` / `MCT431_MQTT_PASS`) |
| B's Serial Monitor never says `Connected to the MQTT broker` | broker not running, wrong `MQTT_URI`, or wrong `MQTT_USER`/`MQTT_PASS` (the broker window shows `LOGIN REFUSED`), or the firewall blocks port 1883 |
| Firewall | in an *administrator* PowerShell: `New-NetFirewallRule -DisplayName "MCT431" -Direction Inbound -Protocol TCP -LocalPort 1883,8080 -Action Allow` |
| `Ports [...] are in use` when testing | a broker, gateway or simulator is still running: close it |
| The benchmark says B's address is unknown | B is not online on MQTT yet: wait for `ESP32 B online at …` in the gateway log |
| A serial benchmark gets no answers | ESP32 A still runs the Milestone 1 sketch: flash the V1.0 `station_a.ino` |
| `python` opens the Microsoft Store | use `py -3` / `.venv\Scripts\python` as written |
