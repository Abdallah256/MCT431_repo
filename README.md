# MCT431 V1.5: the production line, with five additions

Team 10. V1.5 is Milestone 2 (folder `V1.0`) plus the five points in our notes. Everything Milestone 2 could do still works.

| Our note | What V1.5 does | Where in the code |
|---|---|---|
| 1. Idle / deep sleep | The stations save power when there is no work, and sleep when the sensor or the network fails. They resume by themselves. | both `.ino` files, `gateway.py` |
| 2. Two isolated networks | ESP32 B on Hotspot A reaches the gateway on Hotspot B through a relay broker on the internet. | `station_b.ino`, `gateway.py`, `keys/networks.json` |
| 3. Encryption | MQTT runs inside TLS, and every message is also sealed with AES-256-GCM. | `secure.py`, `broker.py`, `station_b.ino` |
| 4. Wireless update | The operator page sends a new program to ESP32 B. A bad program is undone automatically. | `station_b.ino`, `gateway.py`, `firmware.py` |
| 5. Dashboard | A live drawing of the line, trends, details of each unit. | `operator.html` |

## Start it

- **Without the boards:** double-click `start_simulator.bat`.
- **With the boards:** turn on the laptop's hotspot, plug in ESP32 A, double-click `start_boards.bat`, then power ESP32 B.
- **Stop:** double-click `stop_mct431.bat`.

The page is at <http://localhost:8080>. V1.0 and V1.5 use the same ports, so only one can run at a time. Starting one closes the other.

### First time with the boards

Both boards need the V1.5 programs. Close the gateway first, because it holds ESP32 A's port.

1. `.venv\Scripts\python make_keys.py` makes the keys and writes `station_b/secrets.h`.
2. `.venv\Scripts\python firmware.py upload A COM4`
3. `.venv\Scripts\python firmware.py upload B COM11`

Use your own COM numbers. The keys belong to one laptop: if you make new keys, upload ESP32 B again.

## 1. Idle and deep sleep

| What happens | ESP32 A (USB) | ESP32 B (Wi-Fi) |
|---|---|---|
| No work for 60 s | **Idle mode:** naps (light sleep) between heartbeats, one heartbeat every 4 s | **Idle mode:** slower processor (80 MHz), Wi-Fi sleeps between beacons, one heartbeat every 4 s |
| Sensor failure | Naps and refuses to work until the sensor is good | **Deep sleep** until the sensor is good |
| Network lost for 20 s | (it has a cable) | **Deep sleep:** wakes after 2, 5, 10, 20, then every 30 s to look for a network |

A failed board sends nothing except its few heartbeats, so it cannot flood the network. A batch that was running is kept. It continues with the same part numbers after the repair.

**Why ESP32 A never goes into deep sleep:** the gateway talks to it over the USB cable, and in deep sleep it could not hear the gateway. Light sleep wakes on the first bytes.

**Show it:**

1. Start a batch. Hold the **BOOT button of ESP32 B**: this is our "broken sensor". The page turns red and shows ESP32 B asleep.
2. Release the button. ESP32 B wakes, joins again, and the batch continues by itself.
3. Turn the laptop's hotspot off for a minute during a batch, then on again. The ESP32 B panel then shows how many naps it took.
4. Leave the line alone for a minute: both stations turn grey, "idle mode". Press Start: they wake.

## 2. Two isolated networks

Two hotspots cannot see each other: each one hides its devices behind its own address. So both sides call **out** to a relay broker on the internet, and it passes the messages on.

```
ESP32 B -> Hotspot A -> internet -> relay broker <- internet <- laptop with the gateway
```

When ESP32 B looks for a network, it takes the laptop's hotspot first and Hotspot A if that one is missing. It then stays there while the connection works: to bring it back to the laptop's hotspot, turn that hotspot on and press ESP32 B's EN button while the line is Idle. The relay only sees sealed messages under a random name, so it cannot read or change them.

**Set it up:** open `keys/networks.json`. Under `away`, type the name and password of Hotspot A (2.4 GHz). Under `relay`, type the relay's address. Run `make_keys.py`, upload ESP32 B, and restart the gateway.

**Show it:** connect the laptop to Hotspot B (a second phone, or any Wi-Fi with internet). Turn the laptop's own hotspot off and Hotspot A on. The drawing moves ESP32 B's line to the relay. Then run a batch.

**Check before you show it:** Windows may move the laptop to Hotspot A by itself. The laptop must be on another network, or it proves nothing. Do not use a ping to ESP32 B's address as proof: on our mobile operator's network a stranger's device had the same private address and answered.

The start script waits for the laptop's own hotspot. For this demo press Enter in its window to continue without it.

Benchmarks do not work over the relay: they need a direct connection.

## 3. Encryption

There are two layers, and each has its own job:

- **TLS** (MQTTS, port 8883) protects the connection. ESP32 B checks the broker's certificate, so it cannot be tricked by a false broker.
- **AES-256-GCM** protects each message from ESP32 B to the gateway, even inside a broker or relay. A changed message, a copied old message, or a message without the key is refused and counted on the page.

**Show it:** in the broker window, or in Wireshark on port 8883, no message can be read. The Network panel counts checked and refused messages.

**What is not encrypted (say it if asked):**

- the USB cable to ESP32 A (someone would need to touch the cable; it has a CRC against errors, not against attackers)
- the operator page, which is plain HTTP on our own hotspot
- the benchmark records, which are a public test pattern. Those ports are open only while a benchmark runs.

## 4. Wireless update

1. `.venv\Scripts\python firmware.py update 1.5.1` builds ESP32 B's program as version 1.5.1 into `firmware/`.
2. On the page, select **ESP32 B**, choose the file, press **Send to ESP32 B**.

ESP32 B gets the program in sealed pieces, checks its SHA-256 fingerprint, and restarts into it. If the new program does not reach the gateway within 90 s, ESP32 B goes back to the old one. An update is possible only while the line is Idle.

ESP32 A has no Wi-Fi link in our design, so it is updated by USB.

## 5. The dashboard

It follows the habit of real control rooms: grey while everything is normal, colour only when something needs the operator. Select a unit in the drawing to see its details. Point at a chart or a bar to read its values.

## Tests

`.venv\Scripts\python tests\run_tests.py` runs all checks against the simulator, in about two minutes. It uses other ports, so it can run beside the real system.

## Seen on the real boards (22 December 2026)

One batch of 300 parts with three failures in it. It continued by itself each time: 300 made, 300 inspected, 240 accepted, 60 rejected, no part missing and none counted twice.

| Failure during the batch | What we saw | Line stopped for |
|---|---|---|
| Sensor of ESP32 B (BOOT held) | deep sleep, then it woke and joined again | 16.1 s |
| Sensor of ESP32 A (BOOT held) | asleep, then awake | 10.1 s |
| Laptop hotspot off, then on | 4 deep sleeps, joined 3 s after the hotspot was back | 73.3 s |

The stop time includes the time we held the button or kept the hotspot off. The proof is in `logs/gateway_20261222_213356.log` and `logs/parts_20261222_213356.csv` (batch 4).

**Two isolated networks:** the laptop on one phone's hotspot, ESP32 B on another phone's hotspot, messages through the public relay `broker.hivemq.com`. Batch of 50 parts: 50 made, 50 inspected, 40 accepted, 10 rejected, no fault, no part missing and none counted twice. A part took 1.8 s in the system (median, 3.3 s at most); on the laptop's own hotspot it takes about 0.8 s. The proof is in `logs/gateway_20261222_224303.log` and `logs/parts_20261222_224303.csv` (batch 2).

## Honest limits

- The relay is a free public server. It cannot read our messages, but it can be slow or offline.
- A phone's mobile internet sometimes stops for some seconds. The page then shows ESP32 B offline, and a running batch goes to Fault and continues by itself. Keep the phone close, with a good signal.
- Windows sometimes restarts the laptop's Wi-Fi card by itself when its internet is weak. That turns the hotspot off, and it can stay off. The page says so: turn the hotspot on again, and the batch continues.

- We did not measure the power saved. The numbers in the ESP32 datasheet are for the chip alone; a development board uses more.
- The "sensor" is the BOOT button, because our boards have no real sensor. Change `SENSOR_PIN` for a real one.
- The Justification tab shows Milestone 2 measurements, taken before encryption. TLS and AES add some time to each message.
- `keys/`, `station_b/secrets.h` and the files in `firmware/` contain secrets. Do not share them or put them in a repository.
