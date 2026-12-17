"""
Automated test of the whole system with simulator.py playing both ESP32 boards (no hardware needed).

    .venv\\Scripts\\python tests\\run_tests.py

It copies gateway.py, simulator.py and operator.html into a temporary folder and runs them there, so the
project's logs/ and next_id.txt are not touched. It then drives the gateway exactly like the operator page
does (HTTP commands, WebSocket status) and checks the Milestone 1 requirements. Ports 5000, 7000 and 8080
must be free: close any running gateway or simulator first. Takes about 1 minute.

Part 1, normal simulator:   batches, both speed cases, Pause/Resume, Stop, refused rule, repeated command,
                            the CSV, unique ids, and a Fault when ESP32 B disappears.
Part 2, lossy simulator:    the simulator loses one OK to A, one JOB to B and one DONE from B on purpose;
                            the batch must still complete with each part counted once.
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
PY = sys.executable
BASE = "http://127.0.0.1:8080"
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


def check(name, ok, info=""):
    results.append((name, bool(ok)))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   ({info})" if info and not ok else ""), flush=True)


def ports_free():
    busy = []
    for port in (5000, 7000, 8080):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                busy.append(port)
    return busy


class Gateway:
    """Starts the gateway in `folder`, follows its WebSocket status, and sends operator commands."""

    def __init__(self, folder):
        self.folder, self.status, self.max_queue, self.cmd_id = folder, {}, 0, int(time.time() * 1000)

    async def __aenter__(self):
        self.proc = start(self.folder, ["gateway.py", "socket://localhost:7000"], "gateway_stdout.txt")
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

    def log_text(self):
        return "".join(open(f, encoding="utf-8").read() for f in glob.glob(os.path.join(self.folder, "logs", "gateway_*.log")))

    def csv_rows(self):
        rows = []
        for f in glob.glob(os.path.join(self.folder, "logs", "parts_*.csv")):
            rows += list(csv.DictReader(open(f, encoding="utf-8")))
        return rows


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
    for f in ("gateway.py", "simulator.py", "operator.html"):
        shutil.copy(os.path.join(ROOT, f), folder)
    return folder


async def part1():
    print("\n--- Part 1: normal simulator ---")
    folder = fresh_folder("normal")
    sim_a = start(folder, ["simulator.py", "A"], "sim_a.txt")
    sim_b = start(folder, ["simulator.py", "B"], "sim_b.txt")
    try:
        async with Gateway(folder) as gw:
            check("both stations online", await gw.wait_for(lambda s: s["A"] and s["B"], 10))

            # production faster than inspection: the queue fills and production is blocked
            ans, info, rep, maxq = await gw.run_batch(30, target=10, capacity=2, cycle_ms=100, inspect_ms=300, N=3, K=1)
            check("Start accepted", ans["ok"], ans)
            check("batch 1 completes: 10 inspected", rep and rep["result"] == "complete" and rep["inspected"] == 10, rep)
            expected = sum(rule_fails(p, 3, 1) for p in range(info["first"], info["last"] + 1))
            check("batch 1 verdicts follow (id + K) mod N", rep and rep["rejected"] == expected, (expected, rep))
            check("queue fills to its capacity 2 and never above", maxq == 2, maxq)
            check("full-queue policy used (FULL, production blocked)", "queue FULL (2/2)" in gw.log_text())

            # inspection faster than production: the queue stays near empty
            ans, info, rep, maxq = await gw.run_batch(20, target=6, capacity=3, cycle_ms=300, inspect_ms=50, N=4, K=0)
            check("batch 2 completes: 6 inspected", rep and rep["result"] == "complete" and rep["inspected"] == 6, rep)
            check("queue stays near empty (0-1)", maxq <= 1, maxq)

            # Pause and Resume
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

            # Stop in the middle of a batch
            await gw.command("start", target=20, capacity=3, cycle_ms=200, inspect_ms=200, N=5, K=2)
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 3, 5)
            ans = await gw.command("stop")
            ok = await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"]["result"] == "stopped by operator", 3)
            check("Stop ends the batch with a partial report", ans["ok"] and ok, gw.status.get("report"))

            # a rule that ESP32 B must refuse
            ans = await gw.command("start", target=5, capacity=3, cycle_ms=200, inspect_ms=200, N=0, K=2)
            check("Start with N = 0 refused by ESP32 B", not ans["ok"] and "N must be 1..10000" in ans["message"], ans)
            check("state stays Idle after the refusal", gw.status["state"] == "Idle")

            # the same operator command received twice runs once
            first = await gw.command("start", target=4, capacity=3, cycle_ms=200, inspect_ms=50, N=5, K=2)
            batch_no = int(first["message"].split()[1])           # "batch 5 started"
            again = await gw.command("start", same_id=True, target=4, capacity=3, cycle_ms=200, inspect_ms=50, N=5, K=2)
            await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"]["batch"] == batch_no, 10)
            await asyncio.sleep(1)                                # time for a wrongly repeated batch to show up
            check("repeated command (same cmd_id) executed once",
                  again == first and "duplicate: not executed again" in gw.log_text()
                  and gw.status["report"]["batch"] == batch_no and gw.status["state"] == "Idle", (first, again))

            # the CSV: one line per inspected part, each part once, each verdict right
            rows = gw.csv_rows()
            ids = [int(r["part_id"]) for r in rows]
            rules = {1: (3, 1), 2: (4, 0), 3: (5, 2), 4: (5, 2), 5: (5, 2)}     # batch number: (N, K)
            wrong = [r for r in rows if (r["verdict"] == "FAIL") != rule_fails(int(r["part_id"]), *rules[int(r["batch"])])]
            check("CSV: one line per inspected part, no part twice", len(ids) == len(set(ids)) and len(ids) > 0, len(ids))
            check("CSV: every verdict follows the rule", not wrong, wrong[:3])
            check("part ids never repeat across batches", len(set(ids)) == len(ids))

            # Fault: ESP32 B disappears during a batch
            await gw.command("start", target=30, capacity=3, cycle_ms=200, inspect_ms=300, N=5, K=2)
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 2, 5)
            stop(sim_b)
            t0 = time.time()
            fault = await gw.wait_for(lambda s: s["state"] == "Fault", 5)
            check("ESP32 B lost: Fault within 3.5 s, reason names ESP32 B",
                  fault and time.time() - t0 < 3.5 and "ESP32 B" in gw.status["fault"], gw.status.get("fault"))
            ans = await gw.command("stop")
            check("Stop from Fault returns to Idle with a report",
                  ans["ok"] and await gw.wait_for(lambda s: s["state"] == "Idle", 3), ans)
    finally:
        stop(sim_a)
        stop(sim_b)
    return folder


async def part2():
    print("\n--- Part 2: lossy simulator (3 messages lost on purpose) ---")
    folder = fresh_folder("lossy")
    sim = subprocess.Popen([PY, "-u", "-c", LOSSY], cwd=folder, stdout=open(os.path.join(folder, "sim.txt"), "w"),
                           stderr=subprocess.STDOUT)
    try:
        async with Gateway(folder) as gw:
            await gw.wait_for(lambda s: s["A"] and s["B"], 10)
            ans, info, rep, _ = await gw.run_batch(40, target=8, capacity=3, cycle_ms=300, inspect_ms=200, N=4, K=1)
            expected = sum(rule_fails(p, 4, 1) for p in range(info["first"], info["last"] + 1)) if info else -1
            check("batch completes with the right counts despite the losses",
                  rep and rep["result"] == "complete" and rep["inspected"] == 8 and rep["rejected"] == expected, rep)
            log, lost = gw.log_text(), open(os.path.join(folder, "sim.txt")).read()
            check("the simulator really lost 3 messages", lost.count("LOST ON PURPOSE") == 3, lost.count("LOST ON PURPOSE"))
            check("lost OK: A sent the part again, gateway did not queue it twice", "duplicate: already queued" in log)
            check("lost JOB / DONE: gateway timed out and retried", "retry 2/3" in log)
            ids = [int(r["part_id"]) for r in gw.csv_rows()]
            check("each part counted once in the CSV", sorted(ids) == list(range(info["first"], info["last"] + 1)), ids)
    finally:
        stop(sim)
    return folder


async def main():
    busy = ports_free()
    if busy:
        print(f"Ports {busy} are in use: close the running gateway or simulator, then run this again.")
        sys.exit(2)
    t0 = time.time()
    f1 = await part1()
    f2 = await part2()
    passed = sum(ok for _, ok in results)
    print(f"\n{passed} of {len(results)} checks passed in {time.time() - t0:.0f} s.")
    print(f"Logs of this test run: {f1}\\logs  and  {f2}\\logs")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    asyncio.run(main())
