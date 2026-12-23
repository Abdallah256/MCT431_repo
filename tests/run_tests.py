"""
Automated test of the whole V1.5 system, with simulator.py playing both ESP32 boards.

    .venv\\Scripts\\python tests\\run_tests.py              all parts, side by side in five groups (about 2 minutes)
    .venv\\Scripts\\python tests\\run_tests.py bench        one group: basic, bench, faults, secure or networks

It copies the programs into a temporary folder and runs the MQTT broker, the simulator and the gateway
there, so the project's logs/, bench_results/ and id files are not touched. It drives the gateway like the
operator does (HTTP commands, WebSocket status, and signed MQTT commands) and checks the requirements.
Every group moves all ports by its own offset (MCT431_PORT_OFFSET) and makes its own keys, so the tests also run while
the real system is working.

Part 1  production over MQTT: batches, both speed cases, Pause/Resume, Stop, refused rule, repeated
        command, CSV, unique ids, Fault when ESP32 B disappears (MQTT last will)
Part 2  lossy simulator: one OK to A, one JOB to B and one DONE from B are lost on purpose
Part 3  benchmark: every protocol carries the test records correctly; raw CSV and summary written; a run
        counts as done only if it finished with the same message count (a stopped run is run again);
        the plots leave stopped runs and other message counts out
Part 4  controlled faults: omit, duplicate, corrupt-after-CRC, disconnect/reconnect (recovery time)
Part 5  MQTT QoS kept by the broker; MQTT security: a signed command is executed; a wrong key, an unknown user, a stale command and a
        malformed command are rejected and logged; a wrong broker password and a forbidden topic are
        refused by the broker and logged; the operator's MQTT status is never shown as live when it is old
        (stored copy marked, STALE after 3 s, GATEWAY OFFLINE from the gateway's last will)
Part 6  disconnect in the middle of a batch, then reconnect: the batch CONTINUES (it is not cancelled).
        A unplugged; A's reset button; A hung on an open port; B switched off (forgets the rule); B's Wi-Fi lost (keeps its memory,
        no part inspected twice); a disconnect while Paused; the MQTT broker closed and started again
Part 7  the gateway itself is closed in the middle of a batch and started again: the batch continues
Part 8  encryption: TLS certificate checked, no readable text on the broker, false / altered / repeated messages refused
Part 9  sleep: idle mode and waking up; B's and A's sensor fails in the middle of a batch, the batch continues
Part 10 two networks: the home network disappears, the same batch continues over the relay, then back home; no network
        at all: deep sleep with longer and longer naps
Part 11 wireless update: sent, checked, restarted; interrupted by a network loss; a bad program is rolled back; wrong
        files refused
"""
import asyncio
import csv
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import aiohttp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from secure import Channel  # noqa: E402
GROUPS = {"basic": 10000, "bench": 10100, "faults": 10200, "secure": 10300, "networks": 10400}   # name -> port offset
OFFSET = GROUPS.get(sys.argv[1] if len(sys.argv) > 1 else "", 0)
os.environ["MCT431_PORT_OFFSET"] = str(OFFSET)
MQTT, TLS, RELAY_PORT = 1883 + OFFSET, 8883 + OFFSET, 8893 + OFFSET
os.environ["MCT431_MQTT_BIND"] = "127.0.0.1"     # the test broker is for this PC only (see broker.py)
PY = sys.executable
BASE = f"http://127.0.0.1:{8080 + OFFSET}"
FILES = ("gateway.py", "simulator.py", "operator.html", "broker.py", "atr.py", "modbus.py", "bench.py", "operator_mqtt.py",
         "bench_plots.py", "secure.py", "make_keys.py")
results = []

# Simulator with three messages lost on purpose (part 2): the first OK to A, the first JOB to B and the
# first DONE with a verdict from B.
LOSSY = """
import asyncio, simulator
lost = set()
def drop(kind, text):
    if kind in lost:
        return False
    lost.add(kind)
    print("LOST ON PURPOSE:", text, flush=True)
    return True
a_handle, b_handle, b_send = simulator.StationA.handle, simulator.StationB.handle, simulator.StationB.send
def lossy_a_handle(self, text):
    if text.startswith("OK ") and drop("ok-to-A", text):
        return
    a_handle(self, text)
def lossy_b_handle(self, text):
    if text.startswith("JOB ") and drop("job-to-B", text):
        return
    b_handle(self, text)
def lossy_b_send(self, text):
    if text.startswith("DONE ") and len(text.split()) == 3 and drop("done-from-B", text):
        return
    b_send(self, text)
simulator.StationA.handle, simulator.StationB.handle, simulator.StationB.send = lossy_a_handle, lossy_b_handle, lossy_b_send
asyncio.run(simulator.main())
"""

# Station A with a "reset button" (part 6): when the file reset_a.flag appears, A restarts like a real ESP32
# after its EN button: memory and frame counter back to 0, but the USB serial port stays open.
# When hang_a.flag appears, A hangs: it sends nothing on the open port until the gateway reopens it.
RESET_A = """
import asyncio, os, simulator
tick = simulator.StationA.tick
def tick_with_reset_button(self):
    if os.path.exists("reset_a.flag"):
        os.remove("reset_a.flag")
        print("A: RESET BUTTON pressed (memory lost, the port stays open)", flush=True)
        simulator.StationA.__init__(self, self.writer)
    if os.path.exists("hang_a.flag"):
        os.remove("hang_a.flag")
        print("A: HANGS (silent, the port stays open)", flush=True)
        self.send = lambda text: None
    tick(self)
simulator.StationA.tick = tick_with_reset_button
asyncio.run(simulator.main())
"""


def check(name, ok, info=""):
    results.append((name, bool(ok)))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   ({info})" if info and not ok else ""), flush=True)


def ports_free():
    busy = []
    for port in [p + OFFSET for p in (1883, 5020, 6000, 7000, 8080, 8883, 8893)]:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                busy.append(port)
    return busy


class Gateway:
    """Starts the gateway in `folder`, follows its WebSocket status, and sends operator commands."""

    def __init__(self, folder):
        self.folder, self.status, self.max_queue, self.cmd_id = folder, {}, 0, 1_000_000_000 + int((time.time() - 1767225600) * 10)
        self.over_capacity = False            # did any status ever show more parts in the queue than its capacity?

    async def __aenter__(self):
        self.proc = start(self.folder, ["gateway.py", f"socket://127.0.0.1:{7000 + OFFSET}"], "gateway_stdout.txt")
        self.http = aiohttp.ClientSession()
        for _ in range(50):                                   # wait until the web server answers
            try:
                self.ws = await self.http.ws_connect(BASE + "/ws")
                break
            except aiohttp.ClientError:
                await asyncio.sleep(0.2)
        self.reader = asyncio.create_task(self.read_status())
        return self

    async def __aexit__(self, *exc):
        self.reader.cancel()
        await self.http.close()
        stop(self.proc)

    async def read_status(self):
        async for msg in self.ws:
            self.status = json.loads(msg.data)
            self.max_queue = max(self.max_queue, len(self.status["queue"]))
            b = self.status["batch"]
            self.over_capacity |= bool(b and len(self.status["queue"]) > b["capacity"])

    async def command(self, action, same_id=False, **values):
        if not same_id:
            self.cmd_id += 1
        r = await self.http.post(f"{BASE}/api/{action}", json={"cmd_id": self.cmd_id, **values})
        return await r.json()

    async def wait_for(self, condition, timeout):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.status and condition(self.status):
                return True
            await asyncio.sleep(0.05)
        return False

    async def run_batch(self, timeout, **values):
        """Start a batch and wait for its report. Returns (answer, batch info, report, max queue length)."""
        self.max_queue = 0
        answer = await self.command("start", **values)
        if not answer["ok"]:
            return answer, None, None, 0
        await self.wait_for(lambda s: s["batch"], 3)
        info = self.status["batch"]
        await self.wait_for(lambda s: s["state"] == "Idle" and s["report"] and s["report"]["batch"] == info["no"],
                            timeout)
        return answer, info, self.status["report"], self.max_queue

    async def run_bench(self, timeout, **values):
        """Start benchmark runs and wait until they are finished. Returns (answer, new summary rows)."""
        before = len(summary_rows(self.folder))
        answer = await self.command("bench_start", **values)
        if answer["ok"]:
            await self.wait_for(lambda s: s["bench"]["running"], 3)
            await self.wait_for(lambda s: not s["bench"]["running"], timeout)
        return answer, summary_rows(self.folder)[before:]

    def log_text(self):
        return "".join(open(f, encoding="utf-8").read() for f in glob.glob(os.path.join(self.folder, "logs", "gateway_*.log")))

    def csv_rows(self):
        rows = []
        for f in glob.glob(os.path.join(self.folder, "logs", "parts_*.csv")):
            rows += list(csv.DictReader(open(f, encoding="utf-8")))
        return rows


def summary_rows(folder):
    path = os.path.join(folder, "bench_results_sim", "summary.csv")
    return list(csv.DictReader(open(path))) if os.path.exists(path) else []


def start(folder, args, out):
    return subprocess.Popen([PY, "-u"] + args, cwd=folder, stdout=open(os.path.join(folder, out), "w"),
                            stderr=subprocess.STDOUT)


def stop(proc):
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


def rule_fails(part, n, k):
    return (part + k) % n == 0


def fresh_folder(name):
    folder = tempfile.mkdtemp(prefix=f"mct431_{name}_")
    for f in FILES:
        shutil.copy(os.path.join(ROOT, f), folder)
    subprocess.run([PY, "make_keys.py"], cwd=folder, check=True, capture_output=True)
    return folder


def channel(folder, me):
    """The keys of this test run: me = "gw" to speak like the gateway, "b" like ESP32 B."""
    return Channel(json.load(open(os.path.join(folder, "keys", "link.json")))["secret"], me)


def operator_mqtt(folder, *args):
    """Run operator_mqtt.py and return its printed output."""
    r = subprocess.run([PY, "operator_mqtt.py", *args, "--timeout", "6"], cwd=folder, capture_output=True, text=True,
                       timeout=30)
    return r.stdout + r.stderr


async def part1(folder):
    print("\n--- Part 1: production over MQTT, normal simulator ---")
    sim_a = start(folder, ["simulator.py", "A"], "sim_a.txt")
    sim_b = start(folder, ["simulator.py", "B"], "sim_b.txt")
    try:
        async with Gateway(folder) as gw:
            check("both stations online (A on serial, B on MQTT)", await gw.wait_for(lambda s: s["A"] and s["B"], 15))

            ans, info, rep, maxq = await gw.run_batch(30, target=10, capacity=2, cycle_ms=100, inspect_ms=300, N=3, K=1)
            check("Start accepted", ans["ok"], ans)
            check("batch 1 completes: 10 inspected", rep and rep["result"] == "complete" and rep["inspected"] == 10, rep)
            expected = sum(rule_fails(p, 3, 1) for p in range(info["first"], info["last"] + 1))
            check("batch 1 verdicts follow (id + K) mod N", rep and rep["rejected"] == expected, (expected, rep))
            cid, log = gw.cmd_id, gw.log_text()    # the operator's Start id must reach B (CONFIG) and A (START) unchanged
            chain = {(w, d): [l for l in log.splitlines() if f"[{w} {cid} " in l] for w, d in (("CONFIG", "B"), ("START", "A"))}
            check("operator cmd_id reaches ESP32 B (CONFIG) and A (START) unchanged, with delivery, acceptance, completion",
                  f"[operator start {cid}] 1-DELIVERY" in log and all(
                      any(f"arrived at ESP32 {d}" in l for l in ls) and any("2-ACCEPTANCE" in l for l in ls)
                      and (d == "A" or any("broker accepted the publish (PUBACK)" in l for l in ls))
                      and any("3-COMPLETION" in l for l in ls) for (w, d), ls in chain.items()), chain)
            r = await gw.http.post(f"{BASE}/api/pause", json={"cmd_id": 5})
            check("HTTP command whose cmd_id is not an operator id: refused (400) and logged",
                  r.status == 400 and "REJECTED malformed (HTTP from" in gw.log_text(), r.status)
            check("queue fills to its capacity 2 and never above", maxq == 2, maxq)
            check("full-queue policy used (FULL, production blocked)", "queue FULL (2/2)" in gw.log_text())

            ans, info, rep, maxq = await gw.run_batch(20, target=6, capacity=3, cycle_ms=300, inspect_ms=50, N=4, K=0)
            check("batch 2 completes: 6 inspected", rep and rep["result"] == "complete" and rep["inspected"] == 6, rep)
            check("queue stays near empty (0-1)", maxq <= 1, maxq)

            await gw.command("start", target=8, capacity=3, cycle_ms=200, inspect_ms=200, N=5, K=2)
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 2, 5)
            ans = await gw.command("pause")
            check("Pause accepted, state Paused", ans["ok"] and await gw.wait_for(lambda s: s["state"] == "Paused", 2), ans)
            before = gw.status["batch"]["produced"]
            await asyncio.sleep(1.2)
            check("nothing produced while Paused", gw.status["batch"]["produced"] == before)
            ans = await gw.command("resume")
            done = await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"] and s["report"]["batch"] == 3, 15)
            check("Resume, then batch 3 completes", ans["ok"] and done and gw.status["report"]["inspected"] == 8)

            await gw.command("start", target=20, capacity=3, cycle_ms=200, inspect_ms=200, N=5, K=2)
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 3, 5)
            ans = await gw.command("stop")
            ok = await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"]["result"] == "stopped by operator", 3)
            check("Stop ends the batch with a partial report", ans["ok"] and ok, gw.status.get("report"))

            ans = await gw.command("start", target=5, capacity=3, cycle_ms=200, inspect_ms=200, N=0, K=2)
            check("Start with N = 0 refused by ESP32 B", not ans["ok"] and "N must be 1..10000" in ans["message"], ans)
            check("state stays Idle after the refusal", gw.status["state"] == "Idle")

            first = await gw.command("start", target=4, capacity=3, cycle_ms=200, inspect_ms=50, N=5, K=2)
            batch_no = int(first["message"].split()[1])           # "batch 5 started"
            again = await gw.command("start", same_id=True, target=4, capacity=3, cycle_ms=200, inspect_ms=50, N=5, K=2)
            await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"]["batch"] == batch_no, 10)
            await asyncio.sleep(1)
            check("repeated command (same cmd_id) executed once",
                  again == first and "not executed again" in gw.log_text()
                  and gw.status["report"]["batch"] == batch_no and gw.status["state"] == "Idle", (first, again))

            rows = gw.csv_rows()
            ids = [int(r["part_id"]) for r in rows]
            rules = {1: (3, 1), 2: (4, 0), 3: (5, 2), 4: (5, 2), 5: (5, 2)}
            wrong = [r for r in rows if (r["verdict"] == "FAIL") != rule_fails(int(r["part_id"]), *rules[int(r["batch"])])]
            check("CSV: one line per inspected part, no part twice", len(ids) == len(set(ids)) and len(ids) > 0, len(ids))
            check("CSV: every verdict follows the rule", not wrong, wrong[:3])

            await gw.command("start", target=30, capacity=3, cycle_ms=200, inspect_ms=300, N=5, K=2)
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 2, 5)
            stop(sim_b)
            t0 = time.time()
            fault = await gw.wait_for(lambda s: s["state"] == "Fault", 5)
            check("ESP32 B lost: Fault within 3.5 s, reason names ESP32 B",
                  fault and time.time() - t0 < 3.5 and "ESP32 B" in gw.status["fault"], gw.status.get("fault"))
            check("the broker announced B's last will (offline)", "OFFLINE (MQTT last will)" in gw.log_text())
            ans = await gw.command("stop")
            check("Stop from Fault returns to Idle with a report",
                  ans["ok"] and await gw.wait_for(lambda s: s["state"] == "Idle", 3), ans)
    finally:
        stop(sim_a)
        stop(sim_b)


async def part2(folder):
    print("\n--- Part 2: lossy simulator (3 messages lost on purpose) ---")
    sim = subprocess.Popen([PY, "-u", "-c", LOSSY], cwd=folder, stdout=open(os.path.join(folder, "sim_lossy.txt"), "w"),
                           stderr=subprocess.STDOUT)
    try:
        async with Gateway(folder) as gw:
            await gw.wait_for(lambda s: s["A"] and s["B"], 15)
            ans, info, rep, _ = await gw.run_batch(40, target=8, capacity=3, cycle_ms=300, inspect_ms=200, N=4, K=1)
            expected = sum(rule_fails(p, 4, 1) for p in range(info["first"], info["last"] + 1)) if info else -1
            check("batch completes with the right counts despite the losses",
                  rep and rep["result"] == "complete" and rep["inspected"] == 8 and rep["rejected"] == expected, rep)
            log, lost = gw.log_text(), open(os.path.join(folder, "sim_lossy.txt")).read()
            check("the simulator really lost 3 messages", lost.count("LOST ON PURPOSE") == 3, lost.count("LOST ON PURPOSE"))
            check("lost OK: A sent the part again, gateway did not queue it twice", "duplicate: already queued" in log)
            check("lost JOB / DONE: gateway timed out and retried", "retry 2/3" in log)
    finally:
        stop(sim)


async def part3_4_5(folder):
    print("\n--- Part 3: benchmark, every protocol ---")
    sim = start(folder, ["simulator.py"], "sim_bench.txt")
    try:
        async with Gateway(folder) as gw:
            await gw.wait_for(lambda s: s["A"] and s["B"] and s["b_ip"], 15)
            ans = await gw.command("bench_start", protocols="tcp")
            check("benchmark refused while in Production mode", not ans["ok"] and "Benchmarking mode" in ans["message"], ans)
            ans = await gw.command("mode", mode="benchmark")
            check("switch to Benchmarking mode", ans["ok"] and await gw.wait_for(lambda s: s["mode"] == "benchmark", 2), ans)
            ans, rows = await gw.run_bench(90, protocols="all", sizes=[16, 128], rates=[50], reps=1, messages=100,
                                           faults="none")
            check("benchmark accepted: 6 protocols x 2 sizes", ans["ok"] and len(rows) == 12, (ans, len(rows)))
            for proto in ("serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus"):
                mine = [r for r in rows if r["protocol"] == proto]
                check(f"{proto}: 100/100 valid answers at 16 and 128 bytes",
                      len(mine) == 2 and all(r["valid_responses"] == "100" and r["missing"] == "0"
                                             and r["corrupted"] == "0" for r in mine), [(r["valid_responses"], r["missing"]) for r in mine])
            check("achieved send rate recorded close to 50/s",
                  rows and all(45 <= float(r["rate_achieved"]) <= 55 for r in rows), [r["rate_achieved"] for r in rows])
            raw = glob.glob(os.path.join(folder, "bench_results_sim", "raw", "*.csv"))
            check("one raw CSV per run, one line per record", len(raw) == 12 and
                  all(len(list(csv.DictReader(open(f)))) == 100 for f in raw), len(raw))

            # when does a run count as "already done"?
            done = summary_rows(folder)
            check("summary.csv records the planned message count and that each run finished",
                  done and all(r["messages_planned"] == "100" and r["completed"] == "yes" for r in done),
                  [(r["messages_planned"], r["completed"]) for r in done[:3]])
            ans = await gw.command("bench_start", protocols="tcp", sizes=[16], rates=[50], reps=1, messages=100,
                                   faults="none")
            check("same run again (finished, same message count): skipped, with a hint to untick the box",
                  not ans["ok"] and "already finished with 100 messages" in ans["message"], ans)
            ans, rows = await gw.run_bench(30, protocols="tcp", sizes=[16], rates=[50], reps=1, messages=50,
                                           faults="none")
            check("same condition with another message count: NOT skipped, it runs",
                  ans["ok"] and len(rows) == 1 and rows[0]["messages_planned"] == "50", (ans, rows))
            before = len(summary_rows(folder))
            ans = await gw.command("bench_start", protocols="udp", sizes=[64], rates=[10], reps=1, messages=100,
                                   faults="none")
            await gw.wait_for(lambda s: s["bench"]["running"] and (s["bench"]["progress"] or {}).get("sent", 0) >= 10, 10)
            await gw.command("bench_stop")
            await gw.wait_for(lambda s: not s["bench"]["running"], 10)
            stopped = summary_rows(folder)[before:]
            check("a run stopped halfway is saved as completed = no",
                  ans["ok"] and len(stopped) == 1 and stopped[0]["completed"] == "no" and int(stopped[0]["sent"]) < 100,
                  stopped)
            ans, rows = await gw.run_bench(30, protocols="udp", sizes=[64], rates=[10], reps=1, messages=100,
                                           faults="none")
            check("the stopped run is NOT skipped next time: it runs again and finishes",
                  ans["ok"] and len(rows) == 1 and rows[0]["completed"] == "yes", (ans, rows))
            plots = await asyncio.to_thread(subprocess.run, [PY, "bench_plots.py", "bench_results_sim"], cwd=folder,
                                            capture_output=True, text=True, timeout=180)
            out = plots.stdout + plots.stderr
            tables = os.path.join(folder, "bench_results_sim", "tables.md")
            check("plots: the stopped run and the other message count are left out and counted",
                  "13 of 15 runs used (100 messages each" in out and "1 stopped halfway" in out
                  and "1 with another message count than 100" in out and os.path.exists(tables), out[-400:])

            print("\n--- Part 4: controlled faults ---")
            import bench
            full = bench.matrix()
            check("full matrix: normal AND every fault over all 3 sizes x 2 rates x 3 repetitions (108 + 432 runs)",
                  len(full) == 540 and sum(r[4] != "none" for r in full) == 432
                  and {(r[1], r[2]) for r in full if r[4] == "disconnect"} == {(s, q) for s in (16, 64, 128) for q in (10, 50)},
                  len(full))
            ans, rows = await gw.run_bench(120, protocols="tcp", sizes=[64], rates=[10], reps=1, messages=100,
                                           faults="omit duplicate corrupt disconnect")
            by = {r["fault"]: r for r in rows}
            check("omit: 4 records not sent, the receiver reports 4 gaps",
                  by.get("omit", {}).get("omitted") == "4" and by["omit"]["gaps_detected"] == "4", by.get("omit"))
            check("duplicate: the receiver flags all 4 repeated records",
                  by.get("duplicate", {}).get("duplicate") == "4" and by["duplicate"]["valid_responses"] == "100",
                  by.get("duplicate"))
            check("corrupt-after-CRC: all 4 caught by the CRC, the rest valid",
                  by.get("corrupt", {}).get("corrupted") == "4" and by["corrupt"]["valid_responses"] == "96",
                  by.get("corrupt"))
            rec = by.get("disconnect", {}).get("recovery_s")
            check("disconnect: records lost during the outage, recovery time measured (> 3 s outage)",
                  rec not in (None, "") and float(rec) >= 3.0 and int(by["disconnect"]["missing"]) > 0, by.get("disconnect"))
            await gw.wait_for(lambda s: s["B"], 15)

            print("\n--- Part 5: MQTT operator commands and security ---")
            await gw.command("mode", mode="production")
            await gw.wait_for(lambda s: s["mode"] == "production", 2)
            out = await asyncio.to_thread(operator_mqtt, folder, "mode", "mode=benchmark")
            check("signed MQTT command executed (mode -> benchmark)",
                  "OK: benchmark mode" in out and await gw.wait_for(lambda s: s["mode"] == "benchmark", 3), out)
            out = await asyncio.to_thread(operator_mqtt, folder, "mode", "mode=production", "--bad-signature")
            check("wrong key: rejected as unauthorised", "REJECTED: bad signature" in out, out)
            out = await asyncio.to_thread(operator_mqtt, folder, "stop", "--user", "mallory")
            check("unknown user: rejected as unauthorised", "REJECTED: unknown user" in out, out)
            out = await asyncio.to_thread(operator_mqtt, folder, "mode", "mode=production", "--old")
            check("10-minute-old (replayed) command: rejected", "REJECTED: stale or replayed" in out, out)
            out = await asyncio.to_thread(operator_mqtt, folder, "start", "--malformed")
            check("malformed command: rejected", "REJECTED: not valid JSON" in out, out)
            log = gw.log_text()
            check("every rejection logged by the gateway",
                  log.count("[mqtt operator] REJECTED unauthorised") >= 3 and "[mqtt operator] REJECTED malformed" in log)
            check("mode unchanged by the rejected commands", gw.status["mode"] == "benchmark")
            out = await asyncio.to_thread(operator_mqtt, folder, "stop", "--broker-pass", "wrong")
            broker_log = open(os.path.join(folder, "broker.txt")).read()
            check("wrong broker password: login refused and logged", "BROKER REFUSED" in out and "LOGIN REFUSED" in broker_log, out)
            check("broker logs each login with the client's address (shows which PC the operator used)",
                  "user 'operator' from 127.0.0.1" in broker_log, broker_log[-300:])
            check("gateway logs the address each HTTP command came from", "1-DELIVERY: request arrived (HTTP from 127.0.0.1)"
                  in gw.log_text())
            out = await asyncio.to_thread(operator_mqtt, folder, "stop", "--broker-user", "viewer", "--broker-pass", "viewer-pass")
            broker_log = open(os.path.join(folder, "broker.txt")).read()
            check("read-only user publishing a command: denied by the broker and logged",
                  "ACL DENIED: user 'viewer' may not publish 'mct431/operator/cmd'" in broker_log, out)
            qos = [await asyncio.to_thread(arrival_qos, q) for q in (0, 1)]
            check("the broker forwards with the lower of the two QoS: QoS 0 stays 0, QoS 1 stays 1", qos == [0, 1], qos)
            replaced = await asyncio.to_thread(reconnect_before_broker_notices)
            await asyncio.sleep(5)
            broker_log = open(os.path.join(folder, "broker.txt")).read()
            check("client back before the broker noticed its loss: the old connection's last will is not published",
                  gw.status["B"] and gw.status["security"]["refused"] == 0 and "old connection of 'test-replaced' closed" in broker_log, broker_log[-300:])
            replaced.disconnect()
            replaced.loop_stop()
            deaf, closed, newest = await asyncio.to_thread(two_logins_one_name)
            check("a login with a used client name and a wrong password: the real client still gets its messages", not deaf)
            check("a second login with the same client name: the older connection is closed, the newer one works", closed and newest, (closed, newest))

            out = await asyncio.to_thread(operator_mqtt, folder, "status", "--seconds", "3")
            check("operator MQTT status: the broker's stored copy is marked STORED, then LIVE updates, not stale",
                  "[STORED copy" in out and "[LIVE]" in out and "STALE" not in out, out[-400:])
        # the gateway was just closed (end of 'async with'): its last will replaced the stored status
        out = await asyncio.to_thread(operator_mqtt, folder, "status", "--seconds", "5")
        check("gateway closed: operator MQTT status says GATEWAY OFFLINE (last will) and STALE, never LIVE",
              "GATEWAY OFFLINE" in out and "STALE" in out and "[LIVE]" not in out, out[-400:])
    finally:
        stop(sim)


def two_logins_one_name():
    """A client listens to the gateway's status. Then its client name logs in again: with a wrong password, then a right one."""
    import paho.mqtt.client as mqtt
    got = {"first": 0, "wrong": 0, "second": 0}
    closed = []

    def login(who, password):
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-twin", reconnect_on_failure=False)
        c.username_pw_set("viewer", password)
        c.on_connect = lambda c, u, f, rc, p: c.subscribe("mct431/status")
        c.on_message = lambda c, u, m: got.update({who: got[who] + 1})
        c.on_disconnect = lambda c, u, f, rc, p: closed.append(who)
        c.connect("127.0.0.1", MQTT)
        c.loop_start()
        time.sleep(1.5)
        return c

    clients = [login("first", "viewer-pass"), login("wrong", "wrong")]
    before = got["first"]
    time.sleep(3)
    deaf = got["first"] == before
    clients.append(login("second", "viewer-pass"))
    time.sleep(3)
    result = deaf, "first" in closed, got["second"] > 1
    for c in clients:
        c.disconnect()
        c.loop_stop()
    return result


def reconnect_before_broker_notices():
    """Like ESP32 B after its reset button: the first connection goes silent without closing (its last will says
    b/state offline), and the same client connects again at once. Returns the second, live client."""
    import paho.mqtt.client as mqtt
    dead, live = [mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-replaced") for _ in range(2)]
    for c in (dead, live):
        c.username_pw_set("espb", "espb-pass")
    dead.will_set("mct431/b/state", "offline", qos=1, retain=True)
    dead.connect("127.0.0.1", MQTT, keepalive=2)
    for _ in range(10):
        dead.loop(0.1)                      # get the CONNACK, then never answer again (no pings)
    live.replaced = dead                    # keep its socket open
    live.connect("127.0.0.1", MQTT, keepalive=30)
    live.loop_start()
    return live


def arrival_qos(publish_qos):
    """Subscribe with QoS 1, publish one message with `publish_qos`, return the QoS it arrives with."""
    import paho.mqtt.client as mqtt
    import paho.mqtt.publish as publish
    got = []
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-qos")
    c.username_pw_set("espb", "espb-pass")
    c.on_connect = lambda client, *_: client.subscribe("mct431/bench/req", 1)
    c.on_subscribe = lambda *_: publish.single("mct431/bench/req", b"qos test", qos=publish_qos, hostname="127.0.0.1", port=MQTT,
                                               client_id="test-qos-pub",
                                               auth={"username": "gateway", "password": "gateway-pass"})
    c.on_message = lambda _c, _u, msg: got.append(msg.qos)
    c.connect("127.0.0.1", MQTT)
    end = time.monotonic() + 5
    while not got and time.monotonic() < end:
        c.loop(0.1)
    c.disconnect()
    return got[0] if got else None


def drop_b(folder, ms):
    """Make the simulated ESP32 B lose its network for `ms` milliseconds, like a Wi-Fi drop: B keeps its memory.
    Sent as the gateway user (only the gateway may publish on mct431/b/cmd) with its own client id."""
    import paho.mqtt.publish as publish
    publish.single("mct431/b/cmd", channel(folder, "gw").seal("b/cmd", f"DROP {int(time.time())} {ms}"), qos=1,
                   hostname="127.0.0.1", port=MQTT,
                   client_id="test-wifi-drop", auth={"username": "gateway", "password": "gateway-pass"})


async def part6(folder, procs):
    print("\n--- Part 6: disconnect in the middle of a batch, reconnect, the batch continues ---")
    runs = {"A": 0, "B": 0}
    sims = {}

    def start_sim(which):
        runs[which] += 1
        out = os.path.join(folder, f"sim6_{which}{runs[which]}.txt")
        code = ["-c", RESET_A, "A"] if which == "A" else ["simulator.py", "B"]
        sims[which] = subprocess.Popen([PY, "-u"] + code, cwd=folder, stdout=open(out, "w"), stderr=subprocess.STDOUT)
        return out

    start_sim("A")
    b_out = start_sim("B")
    batches = []   # (batch info, settings) of every batch of this part, checked in the CSV at the end
    try:
        async with Gateway(folder) as gw:
            await gw.wait_for(lambda s: s["A"] and s["B"], 15)

            async def begin(produced, **v):
                await gw.command("start", **v)
                await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= produced, 8)
                batches.append((gw.status["batch"], v))
                return gw.status["batch"], v

            async def fault_then_back(name, who):
                fault = await gw.wait_for(lambda s: s["state"] == "Fault", 6)
                check(f"{name}: Fault (safe state), reason names {who}", fault and who in gw.status["fault"],
                      gw.status.get("fault"))

            async def completes(name, info, v, timeout=40):
                done = await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"]
                                         and s["report"]["batch"] == info["no"], timeout)
                rep = gw.status["report"] if done else gw.status.get("batch")
                expected = sum(rule_fails(p, v["N"], v["K"]) for p in range(info["first"], info["last"] + 1))
                check(f"{name}: the SAME batch completes ({v['target']} inspected, counts follow the rule)",
                      done and rep["result"] == "complete" and rep["inspected"] == v["target"]
                      and rep["rejected"] == expected and rep["faults"] >= 1, rep)

            # 1) ESP32 A's USB cable pulled while Running, plugged in again later (A restarts: memory lost)
            info, v = await begin(4, target=16, capacity=3, cycle_ms=150, inspect_ms=200, N=4, K=1)
            stop(sims["A"])
            await fault_then_back("A unplugged", "ESP32 A")
            made = gw.status["batch"]["produced"]
            await asyncio.sleep(1.5)
            check("A unplugged: batch kept during the Fault, nothing produced",
                  gw.status["state"] == "Fault" and gw.status["batch"] and gw.status["batch"]["produced"] == made)
            start_sim("A")
            check("A plugged in again: Running again by itself",
                  await gw.wait_for(lambda s: s["state"] == "Running", 15), gw.status.get("state"))
            await completes("A unplugged", info, v)

            # 2) ESP32 A's reset button: the serial port stays open, only A's frame counter shows the restart
            info, v = await begin(3, target=12, capacity=3, cycle_ms=150, inspect_ms=200, N=3, K=0)
            open(os.path.join(folder, "reset_a.flag"), "w").close()
            await fault_then_back("A reset (port stays open)", "ESP32 A restarted")
            check("A reset: Running again by itself", await gw.wait_for(lambda s: s["state"] == "Running", 15))
            await completes("A reset", info, v)

            # 2b) ESP32 A hangs: silent although the port is open. The gateway reopens the port and resets A.
            info, v = await begin(3, target=12, capacity=3, cycle_ms=150, inspect_ms=200, N=4, K=2)
            open(os.path.join(folder, "hang_a.flag"), "w").close()
            await fault_then_back("A hangs (port stays open)", "ESP32 A")
            check("A hangs: port reopened and board reset, Running again by itself",
                  await gw.wait_for(lambda s: s["state"] == "Running", 15) and "silent for 5 s" in gw.log_text())
            await completes("A hangs", info, v)

            # 3) ESP32 B switched off while inspecting, on again later (B forgets the rule and its memory)
            info, v = await begin(3, target=12, capacity=3, cycle_ms=150, inspect_ms=600, N=3, K=2)
            await gw.wait_for(lambda s: s["inspecting"] is not None, 5)
            stop(sims["B"])
            await fault_then_back("B switched off", "ESP32 B")
            await asyncio.sleep(1)
            b_out = start_sim("B")
            back = await gw.wait_for(lambda s: s["state"] == "Running", 25)
            check("B switched on again: rule sent again, Running again by itself",
                  back and "RECOVERY" in gw.log_text(), gw.status.get("state"))
            await completes("B switched off", info, v)

            # 4) B's Wi-Fi lost for 4 s while it inspects a part. B keeps its memory and finishes that part
            #    during the outage, but its DONE is lost. The part must not be inspected twice.
            info, v = await begin(1, target=8, capacity=3, cycle_ms=150, inspect_ms=1500, N=5, K=0)
            await gw.wait_for(lambda s: s["inspecting"] is not None, 5)
            await asyncio.sleep(0.3)
            await asyncio.to_thread(drop_b, folder, 4000)
            await fault_then_back("B Wi-Fi lost", "ESP32 B")
            check("B Wi-Fi back: Running again by itself", await gw.wait_for(lambda s: s["state"] == "Running", 25))
            await completes("B Wi-Fi lost", info, v, 60)
            inspected = [int(line.split()[2]) for line in open(b_out).read().splitlines() if line.startswith("B: part ")]
            mine = sorted(p for p in inspected if info["first"] <= p <= info["last"])
            check("B Wi-Fi lost: every part inspected exactly once by B (no duplicate execution)",
                  mine == list(range(info["first"], info["last"] + 1)), mine)

            # 5) A unplugged while Paused: the batch comes back Paused; Resume restarts A at the right part
            info, v = await begin(3, target=10, capacity=3, cycle_ms=150, inspect_ms=200, N=4, K=1)
            await gw.command("pause")
            await gw.wait_for(lambda s: s["state"] == "Paused", 3)
            stop(sims["A"])
            await fault_then_back("A unplugged while Paused", "ESP32 A")
            start_sim("A")
            back = await gw.wait_for(lambda s: s["state"] == "Paused", 15)
            made = gw.status["batch"]["produced"] if gw.status.get("batch") else -1
            await asyncio.sleep(1.2)
            check("A back while Paused: the batch is Paused again and nothing is produced",
                  back and gw.status["state"] == "Paused" and gw.status["batch"]["produced"] == made, gw.status.get("state"))
            ans = await gw.command("resume")
            check("Resume after the recovery accepted", ans["ok"], ans)
            await completes("A unplugged while Paused", info, v)

            # 6) the MQTT broker closed and started again (gateway and B both lose it)
            info, v = await begin(3, target=10, capacity=3, cycle_ms=150, inspect_ms=200, N=4, K=3)
            stop(procs["broker"])
            await fault_then_back("broker closed", "ESP32 B")
            await asyncio.sleep(1)
            procs["broker"] = start(folder, ["broker.py"], "broker_restarted.txt")
            check("broker started again: gateway and B reconnect, Running again by itself",
                  await gw.wait_for(lambda s: s["state"] == "Running", 30), gw.status.get("state"))
            await completes("broker closed", info, v)

            rows = gw.csv_rows()
            bad = []
            for info, v in batches:
                mine = [r for r in rows if info["first"] <= int(r["part_id"]) <= info["last"]]
                ids = sorted(int(r["part_id"]) for r in mine)
                if ids != list(range(info["first"], info["last"] + 1)):
                    bad.append((info["no"], "ids", ids))
                bad += [(info["no"], r["part_id"], r["verdict"]) for r in mine
                        if (r["verdict"] == "FAIL") != rule_fails(int(r["part_id"]), v["N"], v["K"])]
            check("CSV after all the disconnects: every part of every batch exactly once, every verdict right",
                  not bad and len(batches) == 7, bad[:3])
            log = gw.log_text()
            check("the queue never holds more than its capacity, also after a recovery", not gw.over_capacity)
            check("the log shows each recovery and how long the Fault lasted", log.count("RECOVERED after") >= 6)
    finally:
        for p in sims.values():
            stop(p)


async def part7(folder):
    print("\n--- Part 7: the gateway itself is closed in the middle of a batch and started again ---")
    v = dict(target=14, capacity=3, cycle_ms=150, inspect_ms=300, N=4, K=1)
    sim = start(folder, ["simulator.py"], "sim7.txt")
    try:
        async with Gateway(folder) as gw:
            await gw.wait_for(lambda s: s["A"] and s["B"], 15)
            await gw.command("start", **v)
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 5, 8)
            info = gw.status["batch"]
        async with Gateway(folder) as gw:              # the gateway was killed at the end of the block above
            back = await gw.wait_for(lambda s: s["batch"], 5)
            check("gateway restarted: the same batch is taken over, in Fault",
                  back and gw.status["state"] == "Fault" and "gateway was restarted" in gw.status["fault"]
                  and gw.status["batch"]["no"] == info["no"] and gw.status["batch"]["first"] == info["first"],
                  gw.status.get("fault"))
            await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"], 40)
            rep = gw.status["report"] or {}
            ids = [int(r["part_id"]) for r in gw.csv_rows() if info["first"] <= int(r["part_id"]) <= info["last"]]
            expected = sum(rule_fails(p, v["N"], v["K"]) for p in range(info["first"], info["last"] + 1))
            check("gateway restarted: the batch completes, every part exactly once, counts follow the rule",
                  rep.get("result") == "complete" and rep["inspected"] == v["target"] and rep["rejected"] == expected
                  and sorted(ids) == list(range(info["first"], info["last"] + 1)), (rep, ids))
            check("no batch left in the file after it completed",
                  not os.path.exists(os.path.join(folder, "batch_state.json")))
    finally:
        stop(sim)


def spy(port, user=None, password=None, tls=None):
    """An eavesdropper that got into the broker: returns a client whose .seen collects every (topic, payload)."""
    import paho.mqtt.client as mqtt
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"spy{time.time_ns()}")
    c.seen = []
    if user:
        c.username_pw_set(user, password)
    if tls:
        c.tls_set(ca_certs=tls)
    c.on_connect = lambda *_: c.subscribe("mct431/b/#" if user else "#", 1)
    c.on_message = lambda _c, _u, m: c.seen.append((m.topic, m.payload))
    c.connect("127.0.0.1", port)
    c.loop_start()
    return c


def readable(seen):
    """Payloads in which a word of our messages can be read."""
    words = (b"JOB", b"CONFIG", b"DONE", b"RCVD", b"PASS", b"FAIL", b"HB ", b"online", b"offline", b"192.168", b"MCT431")
    return [(t, p) for t, p in seen if any(w in p for w in words)]


async def finishes(gw, name, info, v, timeout=60):
    """The batch `info` completes: every part exactly once in the CSV, every verdict right."""
    done = await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"] and s["report"]["batch"] == info["no"], timeout)
    mine = [r for r in gw.csv_rows() if info["first"] <= int(r["part_id"]) <= info["last"]]
    ok = (done and gw.status["report"]["result"] == "complete"
          and sorted(int(r["part_id"]) for r in mine) == list(range(info["first"], info["last"] + 1))
          and all((r["verdict"] == "FAIL") == rule_fails(int(r["part_id"]), v["N"], v["K"]) for r in mine))
    check(f"{name}: the SAME batch completes, every part inspected exactly once", ok, (gw.status.get("state"), gw.status.get("fault"), len(mine)))


async def begin(gw, produced, **v):
    answer = await gw.command("start", **v)
    await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= produced, 8)
    if not gw.status["batch"]:
        check("batch started", False, answer)
    return gw.status["batch"], v


async def part8(folder):
    print("\n--- Part 8: encryption ---")
    import ssl
    ca = os.path.join(folder, "keys", "ca.crt")

    def tls_connect(context):
        with socket.create_connection(("127.0.0.1", TLS), 5) as s, context.wrap_socket(s, server_hostname="127.0.0.1") as t:
            return t.version()

    check("TLS: the broker's certificate is accepted by a client that has our ca.crt",
          (await asyncio.to_thread(tls_connect, ssl.create_default_context(cafile=ca))).startswith("TLSv1."))
    try:
        await asyncio.to_thread(tls_connect, ssl.create_default_context())
        check("TLS: a client without our ca.crt refuses the broker", False)
    except ssl.SSLCertVerificationError:
        check("TLS: a client without our ca.crt refuses the broker (so a false broker is refused too)", True)

    sim = start(folder, ["simulator.py"], "sim8.txt")
    import paho.mqtt.client as mqtt
    try:
        async with Gateway(folder) as gw:
            check("both stations online over the encrypted link", await gw.wait_for(lambda s: s["A"] and s["B"], 15))
            s = await asyncio.to_thread(spy, MQTT, "gateway", "gateway-pass")
            info, v = await begin(gw, 3, target=10, capacity=3, cycle_ms=200, inspect_ms=200, N=3, K=0)
            # the attacker knows the broker login of ESP32 B, but not the key
            evil = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="evil")
            evil.username_pw_set("espb", "espb-pass")
            evil.connect("127.0.0.1", MQTT)
            evil.loop_start()
            await asyncio.sleep(1)
            sealed = next(p for t, p in s.seen if t == "mct431/b/evt")
            before = gw.status["security"]["refused"]
            evil.publish("mct431/b/evt", f"DONE {info['last']} PASS", qos=1)                     # not encrypted
            evil.publish("mct431/b/evt", sealed, qos=1)                                          # a real one, sent again
            evil.publish("mct431/b/evt", sealed[:-1] + bytes([sealed[-1] ^ 1]), qos=1)           # one bit changed
            evil.publish("mct431/b/hb", sealed, qos=1)                                           # on another topic
            check("false, repeated, altered and moved messages: all 4 refused by the gateway",
                  await gw.wait_for(lambda st: st["security"]["refused"] == before + 4, 5), gw.status["security"])
            log = gw.log_text()
            check("each refusal is logged with its reason",
                  "REFUSED: not encrypted" in log and "REFUSED: repeated (replay)" in log and "REFUSED: wrong key or altered" in log)
            await finishes(gw, "attack during a batch", info, v)
            command = next(p for t, p in s.seen if t == "mct431/b/cmd")
            other = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="evil2")
            other.username_pw_set("gateway", "gateway-pass")
            other.connect("127.0.0.1", MQTT)
            other.loop_start()
            other.publish("mct431/b/cmd", command, qos=1).wait_for_publish(3)
            await asyncio.sleep(0.5)
            check("a recorded command sent again: refused by ESP32 B",
                  "REFUSED a message on b/cmd: repeated" in open(os.path.join(folder, "sim8.txt")).read())
            theirs = [x for x in s.seen if not x[1].startswith(b"DONE")]       # leave out the attacker's own message
            # 10 parts: 11 commands and 3 answers to each = 44 messages, plus the heartbeats
            kinds = {t for t, _ in theirs}
            check("the broker sees commands, answers and heartbeats, and none of it is readable",
                  kinds >= {"mct431/b/cmd", "mct431/b/evt", "mct431/b/hb"} and len(theirs) >= 44 and not readable(theirs),
                  (kinds, len(theirs), readable(theirs)[:2]))
            key = channel(folder, "gw")
            texts = [key.open("b/evt", p, fresh=False) for t, p in theirs if t == "mct431/b/evt" and p[-1:] and (t, p) != ("mct431/b/evt", sealed[:-1] + bytes([sealed[-1] ^ 1]))]
            check("with the key the same recording can be read", any(x.startswith(b"DONE") for x in texts))
            for c in (s, evil, other):
                c.loop_stop()
    finally:
        stop(sim)


async def part9(folder):
    print("\n--- Part 9: sleep ---")
    os.environ["MCT431_IDLE_S"] = "3"
    sim = start(folder, ["simulator.py"], "sim9.txt")
    del os.environ["MCT431_IDLE_S"]

    def flag(name, on):
        path = os.path.join(folder, name + ".flag")
        open(path, "w").close() if on else os.remove(path)

    try:
        async with Gateway(folder) as gw:
            await gw.wait_for(lambda s: s["A"] and s["B"], 15)
            check("no work: both stations go into idle mode",
                  await gw.wait_for(lambda s: s["power"] == {"A": "idle", "B": "idle"}, 12), gw.status.get("power"))
            n, online = gw.status["security"]["opened"], True
            for _ in range(24):
                await asyncio.sleep(0.5)
                online &= gw.status["A"] and gw.status["B"]
            n = gw.status["security"]["opened"] - n
            check("idle: about 3 heartbeats in 12 s instead of 12, and still online", online and 2 <= n <= 4, (n, online))
            info, v = await begin(gw, 2, target=12, capacity=3, cycle_ms=200, inspect_ms=300, N=4, K=1)
            check("Start wakes both stations", gw.status["power"] == {"A": "active", "B": "active"}, gw.status["power"])

            flag("sensor_b", True)
            fault = await gw.wait_for(lambda s: s["state"] == "Fault", 5)
            check("B's sensor fails in the batch: Fault, B says it goes into deep sleep",
                  fault and "deep sleep: its inspection sensor failed" in gw.status["fault"] and gw.status["power"]["B"] == "sensor",
                  gw.status.get("fault"))
            await asyncio.sleep(0.5)
            n = gw.status["security"]["opened"]
            await asyncio.sleep(4)
            check("B asleep: it sends nothing at all, the batch is kept",
                  gw.status["security"]["opened"] == n and gw.status["state"] == "Fault" and gw.status["batch"])
            flag("sensor_b", False)
            check("B's sensor good again: B wakes, Running again by itself",
                  await gw.wait_for(lambda s: s["state"] == "Running", 10) and gw.status["b"]["woke"] == "sensor", gw.status.get("b"))
            await finishes(gw, "B's sensor failure", info, v)

            info, v = await begin(gw, 3, target=12, capacity=3, cycle_ms=200, inspect_ms=200, N=3, K=2)
            flag("sensor_a", True)
            fault = await gw.wait_for(lambda s: s["state"] == "Fault", 5)
            check("A's sensor fails in the batch: Fault, A asleep", fault and "ESP32 A is asleep" in gw.status["fault"], gw.status.get("fault"))
            made = gw.status["batch"]["produced"]
            await asyncio.sleep(6)
            check("A asleep: nothing produced, the gateway does not reset the board",
                  gw.status["batch"]["produced"] == made and gw.status["power"]["A"] == "sensor" and "resetting the board" not in gw.log_text())
            flag("sensor_a", False)
            check("A's sensor good again: Running again by itself", await gw.wait_for(lambda s: s["state"] == "Running", 10))
            await finishes(gw, "A's sensor failure", info, v)

            flag("sensor_a", True)
            await gw.wait_for(lambda s: not s["A"], 5)
            ans = await gw.command("start", target=4, capacity=3, cycle_ms=200, inspect_ms=50, N=5, K=2)
            check("Start with a broken sensor: refused, with the reason", not ans["ok"] and "sensor failed" in ans["message"], ans)
            flag("sensor_a", False)
    finally:
        stop(sim)


RELAY = """
import asyncio, sys
from amqtt.broker import Broker
async def main():
    b = Broker({"listeners": {"default": {"type": "tcp", "bind": "127.0.0.1:" + sys.argv[1], "ssl": True,
                "certfile": "keys/server.crt", "keyfile": "keys/server.key"}},
                "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}}})
    await b.start()
    await asyncio.sleep(3600)
asyncio.run(main())
"""


async def part10(folder):
    print("\n--- Part 10: two networks ---")
    ca = os.path.join(folder, "keys", "ca.crt")
    path = os.path.join(folder, "keys", "networks.json")
    net = json.load(open(path))
    net["away"] = {"ssid": "Hotspot-A", "password": "not used by the simulator"}
    net["relay"] = {"host": "127.0.0.1", "port": RELAY_PORT, "user": "", "password": "", "ca": ca}
    json.dump(net, open(path, "w"))
    subprocess.run([PY, "make_keys.py"], cwd=folder, check=True, capture_output=True)
    header = open(os.path.join(folder, "station_b", "secrets.h")).read()
    check("make_keys.py puts both networks into the firmware's secrets.h", '"MCT431-GW"' in header and '"Hotspot-A"' in header)
    start_relay = lambda: start(folder, ["-c", RELAY, str(RELAY_PORT)], "relay.txt")
    relay = start_relay()
    sim = start(folder, ["simulator.py"], "sim10.txt")
    away = os.path.join(folder, "no_home.flag")
    try:
        async with Gateway(folder) as gw:
            check("home network: both stations online, the relay is ready too",
                  await gw.wait_for(lambda s: s["A"] and s["B"] and s["link"] == {"via": "home", "relay": True}, 20), gw.status.get("link"))
            s = await asyncio.to_thread(spy, RELAY_PORT, None, None, ca)
            info, v = await begin(gw, 4, target=20, capacity=3, cycle_ms=200, inspect_ms=300, N=4, K=1)
            open(away, "w").close()
            check("home network gone in the middle of a batch: Fault", await gw.wait_for(lambda s: s["state"] == "Fault", 12), gw.status.get("state"))
            check("ESP32 B joins the other network and the batch runs again, over the relay",
                  await gw.wait_for(lambda s: s["state"] == "Running" and s["link"]["via"] == "relay", 30),
                  (gw.status.get("state"), gw.status.get("link"), gw.status.get("fault")))
            check("the wake-up report names the deep sleep", gw.status["b"]["woke"] == "network" and gw.status["b"]["naps"] >= 1, gw.status["b"])
            await finishes(gw, "home -> relay", info, v)
            seen = [x for x in s.seen if x[0].count("/") == 2]
            check("the relay sees our messages under a random topic, and none of it is readable",
                  len(seen) > 30 and not readable(seen) and not any("mct431" in t for t, _ in seen), (len(seen), readable(seen)[:2]))
            s.loop_stop()
            await gw.command("mode", mode="benchmark")
            ans = await gw.command("bench_start", protocols="tcp", sizes=[16], rates=[10], reps=1, messages=20, faults="none")
            check("network benchmark refused while B is on the other network", not ans["ok"] and "another network" in ans["message"], ans)
            await gw.command("mode", mode="production")

            info, v = await begin(gw, 3, target=16, capacity=3, cycle_ms=200, inspect_ms=200, N=5, K=0)
            stop(relay)
            os.remove(away)
            check("relay lost: Fault", await gw.wait_for(lambda s: s["state"] == "Fault", 12), gw.status.get("state"))
            check("ESP32 B goes back to the home network, Running again",
                  await gw.wait_for(lambda s: s["state"] == "Running" and s["link"]["via"] == "home", 30), (gw.status.get("state"), gw.status.get("link")))
            await finishes(gw, "relay -> home", info, v)

            net["relay"]["host"] = ""               # no second network any more: the home network disappears for a while
            json.dump(net, open(path, "w"))
            stop(sim)
            sim = start(folder, ["simulator.py"], "sim10b.txt")
            await gw.wait_for(lambda s: s["A"] and s["B"], 20)
            open(away, "w").close()
            await asyncio.sleep(16)
            log = open(os.path.join(folder, "sim10b.txt")).read()
            check("no network: B sleeps, each nap longer than the last (2 s, then 5 s)", "next look in 2 s" in log and "next look in 5 s" in log, log[-300:])
            os.remove(away)
            check("network back: B is online again and reports its naps",
                  await gw.wait_for(lambda s: s["B"] and s["b"]["naps"] >= 2, 25), gw.status.get("b"))
    finally:
        stop(sim)
        stop(relay)


async def part11(folder):
    print("\n--- Part 11: wireless update ---")
    os.makedirs(os.path.join(folder, "firmware"), exist_ok=True)

    def firmware(name, tag, size):
        with open(os.path.join(folder, "firmware", name), "wb") as f:
            f.write(b"\xe9" + os.urandom(size // 2) + tag + os.urandom(size // 2))

    firmware("b_151.bin", b"MCT431-FW:B:1.5.1\0", 300_000)
    firmware("b_152.bin", b"MCT431-FW:B:1.5.2\0", 3_000_000)
    firmware("station_a.bin", b"some other program\0", 300_000)
    sim = start(folder, ["simulator.py"], "sim11.txt")
    try:
        async with Gateway(folder) as gw:
            await gw.wait_for(lambda s: s["A"] and s["B"], 15)
            check("only programs for ESP32 B are offered, with their version",
                  {(f["file"], f["version"]) for f in gw.status["firmware"]} == {("b_151.bin", "1.5.1"), ("b_152.bin", "1.5.2")}, gw.status["firmware"])
            for name in ("station_a.bin", "../keys/link.json", None):
                ans = await gw.command("ota", file=name)
                check(f"update with {name!r}: refused", not ans["ok"] and "choose a program" in ans["message"], ans)
            ans = await gw.command("ota", file="b_151.bin")
            done = await gw.wait_for(lambda s: s["ota"] and s["ota"]["state"] == "done", 30)
            check("update to 1.5.1: sent, checked, restarted, running", ans["ok"] and done and gw.status["b"]["fw"] == "1.5.1", (ans, gw.status.get("ota")))

            ans = await gw.command("ota", file="b_152.bin")
            await gw.wait_for(lambda s: s["ota"]["state"] == "sending" and s["ota"]["sent"] > 100_000, 10)
            busy = await gw.command("start", target=4, capacity=3, cycle_ms=200, inspect_ms=50, N=5, K=2)
            check("Start during an update: refused", not busy["ok"], busy)
            await asyncio.to_thread(drop_b, folder, 3000)
            await gw.wait_for(lambda s: not s["B"], 6)
            part = gw.status["ota"]["sent"]
            done = await gw.wait_for(lambda s: s["ota"]["state"] == "done", 60)
            check("network lost for 3 s during the update: it goes on where it stopped and finishes",
                  0 < part < 3_000_000 and done and gw.status["b"]["fw"] == "1.5.2", (part, gw.status.get("ota")))

            open(os.path.join(folder, "bad_update.flag"), "w").close()
            await gw.command("ota", file="b_151.bin")
            failed = await gw.wait_for(lambda s: s["ota"]["state"] == "failed", 30)
            check("a program that cannot reach the gateway: B goes back to the old one, the page says so",
                  failed and "went back to 1.5.2" in gw.status["ota"]["message"] and gw.status["b"]["fw"] == "1.5.2", gw.status.get("ota"))
            ans, info, rep, _ = await gw.run_batch(20, target=5, capacity=3, cycle_ms=100, inspect_ms=50, N=5, K=2)
            check("production works after the updates", rep and rep["inspected"] == 5, (ans, rep))
            info, v = await begin(gw, 1, target=5, capacity=3, cycle_ms=300, inspect_ms=100, N=5, K=2)
            ans = await gw.command("ota", file="b_151.bin")
            check("update during a batch: refused", not ans["ok"] and "Idle" in ans["message"], ans)
            await finishes(gw, "batch with a refused update", info, v)
    finally:
        stop(sim)


async def main(group):
    busy = ports_free()
    if busy:
        print(f"Ports {busy} are in use: is another test still running?")
        sys.exit(2)
    t0 = time.time()
    folder = fresh_folder(group)
    procs = {"broker": start(folder, ["broker.py"], "broker.txt")}   # part 6 closes and restarts it
    time.sleep(2.5)
    try:
        if group == "basic":
            await part1(folder)
            await part2(folder)
            await part7(folder)
        elif group == "bench":
            await part3_4_5(folder)
        elif group == "faults":
            await part6(folder, procs)
        elif group == "secure":
            await part8(folder)
            await part9(folder)
        else:
            await part10(folder)
            await part11(folder)
    finally:
        stop(procs["broker"])
    passed = sum(ok for _, ok in results)
    print(f"\n{passed} of {len(results)} checks passed in {time.time() - t0:.0f} s.")
    print(f"Files of this test run: {folder}")
    sys.exit(0 if passed == len(results) else 1)


def run_all():
    """Every group in its own process, side by side; their outputs one after the other."""
    t0 = time.time()
    procs = {g: subprocess.Popen([PY, os.path.abspath(__file__), g], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
             for g in GROUPS}
    texts = {g: p.communicate()[0] for g, p in procs.items()}
    for text in texts.values():
        print(text)
    lines = "\n".join(texts.values()).splitlines()
    passed, failed = sum(x.startswith("PASS  ") for x in lines), [x for x in lines if x.startswith("FAIL  ")]
    crashed = [g for g, p in procs.items() if p.returncode not in (0, 1) or "checks passed" not in texts[g]]
    print(f"TOTAL: {passed} of {passed + len(failed)} checks passed in {time.time() - t0:.0f} s."
          + (f" GROUPS THAT DID NOT FINISH: {crashed}" if crashed else ""))
    print("\n".join(failed))
    sys.exit(1 if failed or crashed else 0)


if __name__ == "__main__":
    run_all() if len(sys.argv) < 2 else asyncio.run(main(sys.argv[1]))
