# MCT431 Milestone 1: setting it up on a new laptop

This folder is the whole Milestone 1 project: the code for both ESP32 boards, the gateway program, the
operator web page, the evidence from our test runs, and the guides. Follow the steps in order.
**Steps 1–4 are enough to see it working without any hardware.**

## What's in this folder

| Path | What it is |
|---|---|
| `SETUP.md` | this file |
| `GUIDE.md` (and `GUIDE.html` in the zip) | the whole project explained from zero (same text; the `.html` one is easier to read, open it in a browser) |
| `gateway_commented.py` | gateway.py with a comment on every line, for studying (same code) |
| `study/` | for studying: what every file does, and the other code files with a comment on every line (same code) |
| `README.md` | one-page summary |
| `station_a/station_a.ino` | ESP32 A, the production station (talks to the laptop over the USB cable) |
| `station_b/station_b.ino` | ESP32 B, the inspection station (talks to the laptop over Wi-Fi) |
| `gateway.py` | the gateway program that runs on the laptop |
| `operator.html` | the operator page; the gateway serves it at <http://localhost:8080> |
| `simulator.py` | pretends to be both ESP32s, to run everything without hardware |
| `requirements.txt` | the two Python libraries the gateway needs |
| `capture_wifi.ps1`, `annotate_capture.py`, `mct431.lua` | evidence tools: capture the Wi-Fi traffic and read it in Wireshark |
| `tests/run_tests.py` | automated system test with the simulator (25 checks) |
| `RESULTS.md`, `plots/` | comparison plots with their interpretation, and the protocol choice for each task |
| `logs/` | evidence from our runs on 26 Oct 2026: gateway logs, parts CSVs, B's serial output, Wireshark captures |
| `docs/MCT431 Project Fall 26.pdf` (in the zip) | the course's project description |

## Where the project stands (26 Oct 2026)

Milestone 1 is finished and tested on the real boards:
* Full batches with both boards: correct PASS/FAIL verdicts, the queue filling up and blocking production,
  Pause/Resume, and 0 lost serial frames.
* Fault tests: unplugging A, powering off B and turning the hotspot off each put the system in Fault within
  3 s, and it recovers by itself.
* A Wireshark capture of the Wi-Fi link, with comments on the key packets.

The results are in `GUIDE.md` section 11; what is left for Milestone 2 is in section 13.

## What you need

| Thing | Needed for | Where to get it |
|---|---|---|
| Windows 10 or 11 laptop with Wi-Fi | everything: it runs the gateway and makes the Wi-Fi network | |
| Python 3.11 or newer | the gateway and the simulator | <https://www.python.org/downloads/>; the default install options are fine (they include the `py` launcher) |
| Arduino IDE 2 with **esp32 by Espressif Systems** (we used version 3.3.4) | flashing the boards | <https://www.arduino.cc/en/software> |
| CH340 USB driver | only if a board does not show up as a COM port | usually installed by Windows itself; otherwise the CH341SER driver from wch-ic.com |
| 2 ESP32 dev boards and 2 USB **data** cables | the real hardware | |
| Wireshark (optional) | looking at the network traffic | <https://www.wireshark.org/>; keep "Install Npcap" ticked |

The ESP32s never use the internet. The laptop only needs some connection (any Wi-Fi or Ethernet) because
Windows will not turn the hotspot on without one.

## Step 1: Unzip

Right-click the zip → **Extract All…** → choose a folder, for example `C:\MCT431`. Always work in the
extracted folder, never inside the zip.

## Step 2: Open a terminal in the project folder

Open the extracted folder (the one that contains `gateway.py`) in File Explorer. Click the address bar, type
`powershell` and press Enter. A terminal opens in that folder. Its prompt must end with the folder name,
for example `PS C:\MCT431\MCT431_Milestone1>`. Run every command below in such a terminal.

## Step 3: Install the Python libraries (once)

```powershell
py -3 -m venv .venv
```

```powershell
.venv\Scripts\pip install -r requirements.txt
```

The last lines should say `Successfully installed aiohttp-… pyserial-…`. (A *venv* is a private copy of
Python for this project. Use `py -3`, not `python`: on many PCs `python` opens a broken Microsoft Store
shortcut.)

## Step 4: Try it without any hardware

In the first terminal:

```powershell
.venv\Scripts\python simulator.py
```

Open a second terminal the same way (step 2) and run:

```powershell
.venv\Scripts\python gateway.py socket://localhost:7000
```

Open <http://localhost:8080> in a browser. ESP32 A and ESP32 B show **online**. "Laptop hotspot: OFF" is
fine here, because the simulator does not use Wi-Fi. Press **Start**: parts appear, go through the queue and
get PASS or FAIL, and a report appears at the end. Stop both programs with **Ctrl + C**.

To check everything at once, run the automated test (with both programs stopped first):

```powershell
.venv\Scripts\python tests\run_tests.py
```

It should end with `25 of 25 checks passed`.

## Step 5: Set up the laptop's Mobile hotspot (once)

ESP32 B joins a Wi-Fi network that the laptop makes itself. Open Settings → Network & internet →
**Mobile hotspot**:
1. **Share my internet connection from**: the laptop's Wi-Fi (or Ethernet).
2. **Properties → Edit**: name `MCT431-GW`, password `mct431pass`, band **2.4 GHz**. Save.
3. **Power saving: Off** (otherwise Windows switches the hotspot off after a few idle minutes).
4. Turn **Mobile hotspot** on.

Check it with `ipconfig`: one adapter called *Local Area Connection\* &lt;number&gt;* now has the address
`192.168.137.1`. Windows always uses this address for its hotspot, so the code needs no changes.

* **ESP32s only see 2.4 GHz.** The hotspot usually runs on the same band as the network the laptop itself is
  connected to. Run `netsh wlan show interfaces`: the `Band` line must say `2.4 GHz`. If it says `5 GHz`,
  connect the laptop to a 2.4 GHz network or to Ethernet. GUIDE section 9.3 explains why.
* **Two hotspots with the same name.** If another laptop nearby also runs `MCT431-GW`, B may join the wrong
  one. Give yours a different name (for example `MCT431-GW2`), put the same name in `WIFI_SSID` at the top of
  `station_b/station_b.ino`, and flash B again (step 6).

## Step 6: Flash the ESP32 boards (once)

If the boards were already flashed with this code, skip to step 7.

1. Install the Arduino IDE. In **Boards Manager**, search for `esp32` and install
   **esp32 by Espressif Systems**. If it is not in the list, add this under File → Preferences →
   *Additional boards manager URLs*, then search again:
   `https://espressif.github.io/arduino-esp32/package_esp32_index.json`
2. Tools → Board → esp32 → **ESP32 Dev Module**. No extra libraries are needed.
3. **ESP32 B:** plug it in and open `station_b/station_b.ino`. The settings at the top must match the
   hotspot: `WIFI_SSID "MCT431-GW"`, `WIFI_PASSWORD "mct431pass"`, `GATEWAY_IP "192.168.137.1"`.
   Choose its COM port (Tools → Port) and press **Upload**. With the hotspot on, the Serial Monitor (115200
   baud) shows `Wi-Fi OK, my IP is 192.168.137.x` and then `Connecting to gateway ...`; that is normal until
   the gateway runs.
4. **ESP32 A:** plug it into the laptop, open `station_a/station_a.ino`, choose its COM port and press
   **Upload**. Then **close the Serial Monitor**, because the gateway needs the port. Note the COM number.

If an upload stops at `Connecting......`, hold the board's **BOOT** button until the upload starts.

## Step 7: Run with the real boards

1. The hotspot is on, ESP32 B has power (any USB port or power bank), and ESP32 A is plugged into the laptop.
2. Start the gateway with A's COM number, for example:

   ```bash
   .venv\Scripts\python gateway.py COM5
   ```

3. If Windows Firewall asks, allow Python on **Private and Public** networks. Windows treats the hotspot as
   Public, and without this ESP32 B cannot connect.
4. Open <http://localhost:8080>. Wait for **Laptop hotspot: on**, **ESP32 A online** and
   **ESP32 B online**.
5. A good first batch: target 10, capacity 3, cycle 300 ms, inspection 800 ms, N 5, K 2, then **Start**.
   The report should say 8 accepted and 2 rejected: the parts where (id + 2) mod 5 = 0.

The demo and test checklist is in GUIDE section 11. Stop the gateway with **Ctrl + C**.

## Step 8 (optional): See the traffic in Wireshark

Install the project's Wireshark add-on, so Wireshark shows our messages by name:

```powershell
New-Item -ItemType Directory -Force "$env:APPDATA\Wireshark\plugins"
```

```powershell
Copy-Item mct431.lua "$env:APPDATA\Wireshark\plugins\" -Force
```

Then (re)start Wireshark. To open our recorded run, use File → Open →
`logs\wifi_capture_20261026_144240_annotated.pcapng`.
To capture your own run, capture on the hotspot adapter (*Local Area Connection\* &lt;number&gt;*) with the
capture filter `tcp port 5000`. **Statistics → Flow Graph** draws every packet between the gateway and B.
GUIDE section 10 has the details, including a way to capture without Wireshark (`capture_wifi.ps1`).

## If something goes wrong

| Problem | Fix |
|---|---|
| `python` opens the Microsoft Store, or says *Python was not found* | use `py -3` as written above |
| `py` is not recognized | Python is not installed: install it (see *What you need*), then open a new terminal |
| `Could not open requirements file` | the terminal is not in the project folder: redo step 2 |
| The board shows no COM port | try another cable (some are charge-only), then install the CH340 driver |
| Gateway says `cannot open COM5` | wrong number (the message lists the ports that exist), or the Arduino Serial Monitor still has the port open |
| Upload to A fails, port busy | stop the gateway first: it is using A's port |
| The Mobile hotspot switch is greyed out | the laptop has no connection to share: connect it to any Wi-Fi or Ethernet |
| The page says **Laptop hotspot: OFF** | turn the hotspot on, and turn Power saving off |
| B's Serial Monitor prints dots, then `Still not connected...` | hotspot off, name or password different from `station_b.ino`, or the hotspot is on 5 GHz |
| B keeps printing `Connecting to gateway` | the gateway is not running, or the firewall blocks it: in an *administrator* PowerShell run `New-NetFirewallRule -DisplayName "MCT431 gateway" -Direction Inbound -Protocol TCP -LocalPort 5000,8080 -Action Allow` |
| Gateway stops with *only one usage of each socket address … is normally permitted* | another gateway is still running in some terminal: close it (Ctrl + C) |

**Not on Windows?** The gateway and simulator also run on macOS and Linux (`python3 -m venv .venv`, then
`.venv/bin/pip install -r requirements.txt`, then `.venv/bin/python gateway.py /dev/ttyUSB0`). The hotspot
steps are Windows-only, though. On another hotspot the laptop's address is not `192.168.137.1`, so set
`GATEWAY_IP` in `station_b.ino` to the laptop's real address.
