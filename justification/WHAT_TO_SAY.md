# Milestone 2: the figures that justify our choices, and what to say on each

All 12 figures are in `figures/`. They are drawn by `make_figures.py` from our own files only
(`bench_results/`, `evidence/`, `logs/`). Every number the script used is listed in `numbers_used.txt`.

To redraw them (from the V1.0 folder):

```powershell
.venv\Scripts\python justification\make_figures.py
```

**Data date.** Benchmark data: 30 Nov, 108 normal runs + 72 fault runs. The fault runs were all
64 B at 10 msg/s. The script uses only these 180 runs, the same as the report; the short trials of
7 Dec in `summary.csv` are left out. After a new full benchmark, change `DATA_DAY` in the script and
run it again. The recovery and fault numbers written below (marked *30 Nov*) must then be updated by
hand. If serial stops being the
steadiest or the fastest to recover, the script stops with an error, because figure 01 says it is.

**Suggested order:** 01 → 02 → 03 → 04 → 05 → 08 → 09 → 06 → 07 → 10 → 12 → 11.
Each section has: what the figure is for, how to read it, what to say, likely questions, and the
honest limit.

---

## 01 · The protocol for each task (start here)

![](figures/01_choice_per_task.png)

**For:** M2 requirement 5 (a protocol per task) and requirement 1 (the inspection link).

**Read it:** one row per task: what the task needs, what we chose, and the number that decided it.

**Say:**
> "Our data don't name one best protocol, so we chose per task. We started from what each
> task needs, then looked at the numbers. Production counts go over USB serial because it is the
> steadiest. Inspection jobs and operator commands go over MQTT QoS 1, because a lost job or a
> lost Stop is worse than a few milliseconds. Status goes over MQTT QoS 0, retained, because a new
> value comes every second anyway. The web page itself uses HTTP for commands and a WebSocket for
> live status; figure 12 compares those options."

**If asked "why not one protocol for everything?":** The tasks need different things. A count
stream needs steady timing, a command needs a delivery guarantee, and status only needs the
newest value.

---

## 02 · How steady is each link? (justifies USB serial for production counts)

![](figures/02_steadiness_median_p95.png)

**Read it:** dot = median (half the answers are faster). Diamond = 95th percentile (95 % are
faster). A short line means steady timing. These are the same numbers as in report section 7.2: the
median of the 18 runs per protocol.

**Say:**
> "Serial has the slowest median, 15.9 ms, but the shortest line: 95 % of its answers come
> within 17.9 ms. Every Wi-Fi protocol is faster in the middle, at 3.9 to 14.7 ms, but its 95th
> percentile is 44 to 52 ms. For a production line the bad case matters more than the average,
> so for the count stream we chose the cable."

**If asked "why is serial slower in the middle?":** 115,200 bit/s is slow, so the bytes take
time on the wire. On top of that, the report's reading is that the USB chip hands bytes over in
steps of about 16 ms.

**If asked "is this a fair comparison?":** Not fully. Serial is a cable and the other five share
one Wi-Fi hotspot, so part of the difference is the link, not the protocol. That's why the
figure says "wired" and the report keeps the two apart.

---

## 03 · The same 500 messages over a cable and over Wi-Fi

![](figures/03_cable_vs_wifi_over_time.png)

**Read it:** one real run per link (64 B, 10 msg/s), every message in order, all on the same
scale.

**Say:**
> "This is what the numbers in figure 02 look like. The cable stays between about 10 and 28 ms
> the whole run. On Wi-Fi, TCP and MQTT are often very fast, around 4 to 9 ms, but they keep
> climbing to about 50 ms in a regular pattern. The pattern is the same in TCP and MQTT, so it
> comes from the radio link, not from the protocol."

**Honest limit:** we didn't measure why the pattern repeats about every 4 s. Say "we saw it in
every Wi-Fi protocol" and nothing more. (B already has Wi-Fi sleep turned off.)

---

## 04 · For the inspection link, is the faster protocol worth it?

![](figures/04_speed_vs_inspection_time.png)

**For:** requirement 1, part 1 (the numbers).

**Read it:** the grey bar is one inspection on ESP32 B in our real 600-part batch (800 ms). The
coloured bars are the round trips of the three candidates.

**Say:**
> "TCP is the fastest candidate and MQTT QoS 1 the slowest, but their medians differ by only
> 10.1 ms. That's 1.3 % of one 800 ms inspection. The extra milliseconds don't slow the line, so
> speed can't decide this link. What the line needs decides it, which is the next figure."

---

## 05 · The three candidates side by side (defending MQTT QoS 1)

![](figures/05_inspection_link_candidates.png)

**For:** requirement 1, part 2: "defended against the alternatives you benchmarked".

**Read it:** the top half is measured. The bottom half is what the line needs. The blue column is
our choice.

**Say:**
> "In the measurements no candidate wins clearly. TCP had 9 late answers; Modbus fell to 42
> messages per second in one 50 per second run. MQTT QoS 1 delivered 9,000 of 9,000. Then we
> looked at what the line needs. B must report 'job done' by itself, and Modbus can't: the
> gateway would have to keep reading B's registers. We need a login and rules for who may send
> what; MQTT has them in the broker, while custom TCP would need our own and Modbus TCP has none.
> MQTT's last will announces a lost station, and a retained message shows a new viewer the last
> state. The same broker also carries the operator commands. The cost is the broker: one more box
> that can fail. We tested that: the batch went to Fault for 6.2 s and then continued."

**If asked "QoS 1 means it was done?":** No. QoS 1 only means the broker got the message
(PUBACK). Completion is our own message: B answers RCVD, then OK, then DONE PASS or FAIL. With
Modbus it would be the same problem: a successful write only means the registers were written.

**If asked "QoS 1 can deliver twice, what then?":** Every job has an id, and B remembers the
last 16 finished jobs. A second copy gets the old answer again; the job is not inspected twice.

---

## 08 · MQTT QoS 0 or QoS 1? (commands QoS 1, status QoS 0)

![](figures/08_qos0_vs_qos1.png)

**Read it:** for each size and rate: pink = QoS 0, orange = QoS 1. Dot = median, line = up to the
95th percentile.

**Say:**
> "QoS 1 adds the broker's acknowledgement, so it costs a few milliseconds: median 14.7 against
> 9.3 ms. At 10 messages per second the two are almost the same. Both delivered 9,000 of 9,000
> on our quiet network, so our data don't show QoS 0 losing anything. The choice is about the
> guarantee: QoS 0 sends once and forgets. So commands and jobs, where a loss stops the line, use
> QoS 1. Status is published every second, so a lost one is replaced 1 s later, and QoS 0 is
> enough."

**If asked about the tall pink line:** one of the three QoS 0 runs at 16 B and 50 msg/s had a burst
of slow answers (its 95th percentile was 554 ms; the other two were 52 and 45 ms). It was one
disturbed run, not a pattern.

---

## 09 · Turning off Nagle's algorithm (a design fix the data told us to make)

![](figures/09_nagle_tcp_nodelay.png)

**Read it:** MQTT QoS 1, 16 B. Grey = before our change, orange = after.

**Say:**
> "Our first MQTT round trips were above 100 ms. The cause was Nagle's algorithm, which holds
> small TCP packets back, together with delayed acknowledgements. We set TCP_NODELAY in three
> places, and the median dropped from 106.8 to 11.3 ms at 10 messages per second, and from 72.1
> to 19.7 ms at 50 per second."

**Honest limit:** "before" is the only run recorded per rate before the change, and "after" is
the mean of 3 runs.

---

## 06 · Recovery after a controlled disconnect

![](figures/06_recovery_after_disconnect.png)

**Read it:** the grey part is the 3 s break itself; the coloured part is how long it took to get
the first correct answer after the link came back. Dots = each run. *30 Nov: 3 runs per
protocol, 64 B, 10 msg/s.*

**How the break is made:** for serial, the gateway closes the COM port for 3 s, like pulling the
cable. For the Wi-Fi protocols, ESP32 B drops its Wi-Fi for 3 s, then has to join the hotspot
again and reconnect.

**Say (*30 Nov numbers*):**
> "The cable is back 0.12 s after it is plugged in: 3.12 s in total. The Wi-Fi protocols need 1.2
> to 2.2 s more, because B first has to join the Wi-Fi again and then reconnect. TCP was the slowest at 5.20 s;
> MQTT QoS 1 took 4.71 s and Modbus 4.23 s. That supports serial for the counts. For the
> inspection link the difference of about half a second doesn't change our choice."

---

## 07 · Every injected fault was caught, on every protocol

![](figures/07_faults_caught.png)

**Read it:** we broke every 25th record on purpose (20 per run). A tick means our checks found
all of them. *30 Nov: 3 runs per cell.*

**Say (*30 Nov numbers*):**
> "We omitted, duplicated and corrupted records on purpose, and pulled the link. Our own checks
> found every one, on every protocol: 60 of 60 each. A missing record shows as a gap in the
> sequence numbers, a duplicate as a sequence number seen before, and corruption by the CRC-16.
> These checks sit above the protocol, which is why they worked the same everywhere, and why
> integrity didn't decide the protocol choice."

**If asked "the CRC is security, right?":** No. The CRC only catches accidental changes. Anyone
can compute a new CRC. Security is the HMAC signature (figure 11).

**If asked "why did Modbus lose only 12 in the break?":** our reading is that Modbus sends one
request and waits for its answer, so fewer requests went out while the link was down. Say it as
our reading.

---

## 10 · The TA's rule: the batch continues after any disconnect

![](figures/10_batch_continues.png)

**Read it:** blue = parts made by A, orange = parts inspected by B, both counted from the start.
The grey bands are Fault: the gateway is in a safe state and starts nothing new. The numbered
causes are below the chart, copied from the log.

**Say:**
> "This is our real 600-part batch on the boards. A's cable was pulled twice and A restarted
> once. B went silent once and lost its connection once, when we turned the hotspot off. Each time the gateway went to Fault, a safe state where it starts
> nothing new but keeps the batch. When both stations answered again it re-synced them and
> carried on with the same batch. The lines go flat in each band and then continue from where
> they stopped. The batch finished complete: 600 made, 600 inspected, 480 PASS and 120 FAIL,
> after 5 faults and 94.0 s in Fault. Every part id appears exactly once, and every verdict
> follows the rule."

**If asked "how does it continue?":** the gateway keeps the batch (also in a file, so it
survives even a gateway restart). On recovery it sends the rule to B again (CONFIG). It then
tells A to continue from the next part number (START), so no part is made twice.

---

## 12 · The operator link: why HTTP, WebSocket and MQTT, and not raw TCP or UDP

![](figures/12_operator_link_options.png)

**For:** the *Gateway ↔ Operator PC* row of the project description, which allows HTTP, WebSocket,
MQTT, TCP and UDP. We use three of the five, one for each job: **HTTP** for commands from the web
page, because every click needs its own answer. **WebSocket** for the live status on the page,
because the gateway has to push it. **MQTT** for signed commands and for status that many clients
can read. **Raw TCP and UDP** are not used: a web page cannot open them, and we would have to write
the operator program, the answers and the login ourselves.

**Read it:** each column is one allowed option, each row is something the operator link needs. Blue
columns are the ones we use, and the last row says what for. The times were measured between the
gateway and ESP32 B on the same hotspot, not to the operator PC.

**Say:**
> "The operator link has different jobs, so we don't use one protocol for all of them. A command
> is one request that needs one answer, and that is exactly HTTP. Live status has to come from the
> gateway without the page asking, so it is a WebSocket, updated every half second. Both work in
> any browser, so the operator PC installs nothing. In Milestone 2 we added MQTT, because it gives
> us login, topic rules and signed commands, and any number of clients can read the status. Speed
> did not decide: the slowest option we measured on this hotspot is about 52 ms, a tenth of the
> time between two status updates."

**If asked "why not HTTP for the status too?":** The page would have to keep asking. That means
extra requests, and changes show up later.

**If asked "why not send commands over the WebSocket?":** It would work, but we would have to match
each answer to its command ourselves. HTTP already does that.

**If asked "why not raw TCP?":** A web page cannot open a raw TCP connection, so we would write and
install our own operator program. TCP is also only a stream of bytes, so we would add our own
message lengths. HTTP, WebSocket and MQTT already run on TCP, so we keep its reliability.

**If asked "why not UDP?":** UDP does not send a lost packet again. A lost Stop is dangerous, so we
would have to build our own answer and retry. In our normal runs UDP lost nothing, so the reason is
that it gives no guarantee, not that we saw it fail.

**If asked "why not MQTT only?":** The page would need the broker for everything. With HTTP and
WebSocket the page still shows the fault while the broker is down.

**If asked "why Wi-Fi and not Ethernet?":** ESP32 B already needs the laptop's hotspot, so the
operator PC joins the same network with no cable or router, and it can be a phone.

**Honest limit:** we did not benchmark HTTP or WebSocket, and no time here was measured to the
operator PC. This choice comes from what each job needs. The web page has no login: anyone on the
hotspot can press Start or Stop. Only the MQTT commands are protected (figure 11).

---

## 11 · Operator commands: every check, and the real test stopped at each

![](figures/11_command_security_checks.png)

**For:** M2 requirement 2 (authentication and command validation) and requirement 4 (reject an
unauthorised MQTT command).

**Read it:** a command must pass every box from top to bottom. On the right is the real test we
ran against each check, and what the system answered. These are copied from
`evidence/security_tests_2.txt`, recorded with Wireshark.

**Say:**
> "A command has to pass six checks. The broker checks the login; passwords are stored salted and
> hashed. The topic rules stop a read-only viewer from sending commands. The gateway then checks
> that the message is valid, that the user exists, the HMAC-SHA256 signature, and that the
> command is less than 60 s old, so a recorded command can't be replayed later. We tried one bad
> command against each check, and all six were refused and logged. A correct, signed command was
> carried out."

**Honest limit:** there is no TLS, so someone on the Wi-Fi can read the traffic, passwords
included. The signature still stops them from changing or faking a command, but not from reading
it.

---

## A 30-second closing

> "We didn't pick one winner. We picked per task, from our own measurements: USB serial for the
> count stream because it is the steadiest and recovers fastest; MQTT QoS 1 for inspection jobs
> and signed operator commands because the speed difference is 1 % of an inspection and MQTT
> brings login, rules, last will and one broker; and retained MQTT QoS 0 for status. The web page
> uses HTTP for commands and a WebSocket for live status, because a browser opens both directly. Our own ids,
> sequence numbers and CRC caught every injected fault on every protocol, and the batch continued
> after every disconnect. The limits: one laptop, one Wi-Fi hotspot, one afternoon of
> measurements."
