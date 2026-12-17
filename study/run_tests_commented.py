# ================================================================================================================
# run_tests_commented.py: a copy of tests/run_tests.py with an explanation of the whole file, of every block and
# of every line. The CODE is exactly the same as in run_tests.py; only comment lines were added. Run the real
# one (.venv\Scripts\python tests\run_tests.py): it finds the project folder from its own place in tests\.
#
# PART 1: THE TEST IN GENERAL
# ---------------------------
# This program tests the WHOLE system automatically, with simulator.py playing both ESP32 boards:
#   1. It copies gateway.py, simulator.py and operator.html into a new temporary folder and runs them there, so
#      the project's own logs\ and next_id.txt are never touched.
#   2. It starts the simulator and the gateway as separate programs ("processes").
#   3. It acts like the operator page: it sends the same HTTP commands (POST /api/start, ...) and reads the same
#      WebSocket status (/ws) twice a second.
#   4. After each step it checks the result and prints PASS or FAIL for that check. At the end it prints
#      "25 of 25 checks passed".
# Part 1 (normal simulator), 20 checks:
#   * a batch with production faster than inspection: the queue fills up and A is blocked with FULL
#   * a batch with inspection faster than production: the queue stays near empty
#   * Pause / Resume, and Stop in the middle of a batch
#   * a rule ESP32 B must refuse (N = 0), and a command sent twice with the same cmd_id
#   * the CSV file (each part once, every verdict follows the rule, ids never repeat)
#   * a Fault when ESP32 B disappears, then Stop from Fault
# Part 2 (lossy simulator), 5 checks: a patched simulator loses one OK to A, one JOB to B and one DONE from B on
# purpose. The batch must still finish with every part counted exactly once: that proves the retries and the
# duplicate detection work.
#
# Python features used here (see also simulator_commented.py):
#   * async def / await / asyncio: the test waits for the network while the status keeps being read.
#   * lambda s: s["state"] == "Idle" is a small function without a name: given s, it gives True or False.
#     wait_for() takes such a function and calls it on each new status.
#   * async with X as gw: runs X's __aenter__ at the start and X's __aexit__ at the end, even after an error.
#   * **values collects named arguments (target=10, N=3, ...) into a dictionary; {..., **values} spreads them
#     into another dictionary.
#   * subprocess starts other programs; each runs on its own, like opening a new terminal window.
#
# PART 2: THE BLOCKS, IN FILE ORDER
# ---------------------------------
#   Block 0  Description       what it tests and how to run it (the docstring)
#   Block 1  Imports and settings
#   Block 2  The lossy simulator   program text that patches simulator.py to lose three messages
#   Block 3  Small helpers     check() records a result; ports_free() finds busy ports
#   Block 4  class Gateway     start the gateway, follow its status, send commands, read its log and CSV
#   Block 5  Process helpers   start()/stop() a program, the rule, a fresh temporary folder
#   Block 6  part1()           the 20 checks with the normal simulator
#   Block 7  part2()           the 5 checks with the lossy simulator
#   Block 8  main()            check the ports, run both parts, print the total, exit code
#
# PART 3 is the code: every block starts with a box, and every line has a comment just above it.
# ================================================================================================================

# ================================================================================================================
# BLOCK 0 - DESCRIPTION
# The docstring (in a docstring, \\ is written for one backslash).
# ================================================================================================================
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
# ================================================================================================================
# BLOCK 1 - IMPORTS AND SETTINGS
# ================================================================================================================
# asyncio: wait for several things at once (status messages, commands, timers).
import asyncio
# csv: read the parts_*.csv files.
import csv
# glob: find files by a pattern, e.g. logs/gateway_*.log.
import glob
# json: turn the WebSocket's JSON text into Python dictionaries.
import json
# os: file paths and folders.
import os
# shutil: copy files.
import shutil
# socket: test whether a port is already in use.
import socket
# subprocess: start the gateway and the simulator as separate programs.
import subprocess
# sys: the Python program path (sys.executable) and the exit code (sys.exit).
import sys
# tempfile: create a new temporary folder with a unique name.
import tempfile
# time: clocks, to measure timeouts.
import time

# aiohttp: the HTTP and WebSocket CLIENT (the gateway uses its server side), installed with requirements.txt.
import aiohttp

# The project folder: __file__ is this file's path (...\tests\run_tests.py); dirname() twice goes up to the
# folder that holds tests\.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The Python program running this test (e.g. .venv\Scripts\python.exe): the gateway and simulator are started
# with the same one, so they have the same libraries.
PY = sys.executable
# The address of the gateway's web server.
BASE = "http://127.0.0.1:8080"
# Every check's (name, passed?) is added here; main() counts them at the end.
results = []

# ================================================================================================================
# BLOCK 2 - THE LOSSY SIMULATOR (used in part 2)
# ================================================================================================================
# Simulator with three messages lost on purpose (part 2): the first OK to A, the first JOB to B and the
# first DONE with a verdict from B.
# LOSSY is a whole small Python program stored as text (between triple quotes). part2() runs it with
# "python -c LOSSY" inside the temporary folder. It cannot have comments inside (they would become part of
# the text), so here is what it does, line by line:
#   * import simulator (the copy in the temporary folder) and asyncio;
#   * lost = the set of message kinds already lost;
#   * drop(kind, text): the FIRST time a kind is seen, it is added to lost, "LOST ON PURPOSE: ..." is printed,
#     and True is returned (= throw this message away); every later time it returns False (= keep it);
#   * keep the simulator's original functions StationA.handle, StationB.handle and StationB.send;
#   * lossy_a_handle: if A receives an "OK ..." and it is the first one, forget it (A never sees it);
#     otherwise call the original;
#   * lossy_b_handle: the same for the first "JOB ..." that reaches B;
#   * lossy_b_send: the same for the first "DONE id PASS/FAIL" that B sends (3 words: an inspection result);
#   * replace the three functions in the simulator's classes with these lossy versions ("monkey-patching");
#   * start the simulator's main() as usual.
# So exactly three messages are lost, at three different places in the protocol.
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


# ================================================================================================================
# BLOCK 3 - SMALL HELPERS
# ================================================================================================================
# Record one check: its name, whether it passed, and extra information to show when it failed.
def check(name, ok, info=""):
    # bool(ok) turns any value into True or False (an empty value counts as False).
    results.append((name, bool(ok)))
    # Print "PASS  name" or "FAIL  name   (info)"; the info is shown only for a failure. flush=True prints at once.
    print(("PASS  " if ok else "FAIL  ") + name + (f"   ({info})" if info and not ok else ""), flush=True)


# Returns the list of ports among 5000, 7000 and 8080 that are already in use. (Despite the name, it lists the
# BUSY ones; an empty list means all are free.)
def ports_free():
    # Start with no busy ports.
    busy = []
    # For each of the three ports:
    for port in (5000, 7000, 8080):
        # create a test socket; "with" closes it automatically afterwards.
        with socket.socket() as s:
            # connect_ex() tries to connect and returns 0 when it worked, which means some program is listening there...
            if s.connect_ex(("127.0.0.1", port)) == 0:
                # ...so that port is busy.
                busy.append(port)
    # Give back the busy ports.
    return busy


# ================================================================================================================
# BLOCK 4 - class Gateway: THE TEST'S CONNECTION TO THE GATEWAY
# It starts gateway.py in the temporary folder, follows its WebSocket status like the operator page does,
# sends operator commands over HTTP, and reads the gateway's log and CSV files.
# ================================================================================================================
# A class (a template for an object).
class Gateway:
    # Its docstring.
    """Starts the gateway in `folder`, follows its WebSocket status, and sends operator commands."""

    # Runs when the object is created: Gateway(folder).
    def __init__(self, folder):
        # Remember the folder; status = the latest status received; max_queue = the longest queue seen; cmd_id starts at
        # the current time in milliseconds (like Date.now() in the page), so ids never repeat old ones.
        self.folder, self.status, self.max_queue, self.cmd_id = folder, {}, 0, int(time.time() * 1000)

    # Runs at the start of "async with Gateway(folder) as gw:".
    async def __aenter__(self):
        # Start the gateway with the simulator's A as its serial port; its printed output goes to gateway_stdout.txt.
        self.proc = start(self.folder, ["gateway.py", "socket://localhost:7000"], "gateway_stdout.txt")
        # An HTTP client session (it keeps connections open between requests).
        self.http = aiohttp.ClientSession()
        # Try up to 50 times (50 x 0.2 s = 10 s), because the gateway needs a moment to start its web server:
        for _ in range(50):                                   # wait until the web server answers
            # try...
            try:
                # ...to open the WebSocket /ws...
                self.ws = await self.http.ws_connect(BASE + "/ws")
                # ...and stop trying when it worked.
                break
            # Not listening yet:
            except aiohttp.ClientError:
                # wait 0.2 s and try again.
                await asyncio.sleep(0.2)
        # Start read_status() as a background task: it runs on its own while the test continues.
        self.reader = asyncio.create_task(self.read_status())
        # The object itself becomes "gw".
        return self

    # Runs at the end of the "async with" block (also after an error). *exc receives the error details (unused).
    async def __aexit__(self, *exc):
        # Stop the background status reader.
        self.reader.cancel()
        # Close the HTTP session.
        await self.http.close()
        # Stop the gateway program.
        stop(self.proc)

    # Background task: receive every status message.
    async def read_status(self):
        # async for: wait for each WebSocket message in turn, for as long as the connection is open.
        async for msg in self.ws:
            # Turn the JSON text into a dictionary and keep it as the latest status.
            self.status = json.loads(msg.data)
            # Remember the longest queue seen during the current batch.
            self.max_queue = max(self.max_queue, len(self.status["queue"]))

    # Send one operator command, e.g. command("start", target=10, N=3, ...). same_id=True reuses the previous id
    # (to test the duplicate detection).
    async def command(self, action, same_id=False, **values):
        # Normally...
        if not same_id:
            # ...each command gets a new id.
            self.cmd_id += 1
        # POST to /api/<action> with the JSON body {"cmd_id": ..., plus the values}, just like the page does.
        r = await self.http.post(f"{BASE}/api/{action}", json={"cmd_id": self.cmd_id, **values})
        # Return the gateway's JSON answer, e.g. {"ok": true, "message": "batch 1 started"}.
        return await r.json()

    # Wait until condition(status) is True, for at most timeout seconds. Returns True if it happened, else False.
    async def wait_for(self, condition, timeout):
        # Start time.
        t0 = time.time()
        # Until the time is up:
        while time.time() - t0 < timeout:
            # if a status has arrived and the condition holds for it...
            if self.status and condition(self.status):
                # ...success.
                return True
            # Otherwise check again in 50 ms.
            await asyncio.sleep(0.05)
        # Time is up: the condition never became true.
        return False

    # Start a batch with the given settings and wait for its report.
    async def run_batch(self, timeout, **values):
        # Its docstring.
        """Start a batch and wait for its report. Returns (answer, batch info, report, max queue length)."""
        # Measure the queue from zero for this batch.
        self.max_queue = 0
        # Press "Start".
        answer = await self.command("start", **values)
        # If the gateway refused the command...
        if not answer["ok"]:
            # ...give back its answer and nothing else.
            return answer, None, None, 0
        # Wait (at most 3 s) until the status shows the new batch.
        await self.wait_for(lambda s: s["batch"], 3)
        # The batch information: its number, first and last part id, settings.
        info = self.status["batch"]
        # Wait until the line is Idle again and the report belongs to THIS batch (its number), for at most timeout s...
        await self.wait_for(lambda s: s["state"] == "Idle" and s["report"] and s["report"]["batch"] == info["no"],
                            # (the second line of the same call: the timeout argument)
                            timeout)
        # Give back the answer, the batch information, the report and the longest queue seen.
        return answer, info, self.status["report"], self.max_queue

    # All of the gateway's log text (all log files in the temporary logs folder, joined).
    def log_text(self):
        # glob() finds the files; each is read and the texts are joined into one.
        return "".join(open(f, encoding="utf-8").read() for f in glob.glob(os.path.join(self.folder, "logs", "gateway_*.log")))

    # All rows of the parts CSV files.
    def csv_rows(self):
        # Start with no rows.
        rows = []
        # For each parts_*.csv file:
        for f in glob.glob(os.path.join(self.folder, "logs", "parts_*.csv")):
            # DictReader reads each line as a dictionary, using the header line for the names: {"batch": "1", ...}.
            rows += list(csv.DictReader(open(f, encoding="utf-8")))
        # Give back all rows.
        return rows


# ================================================================================================================
# BLOCK 5 - PROCESS HELPERS
# ================================================================================================================
# Start a Python program in a folder, its output going to a text file. Popen starts it and returns at once.
def start(folder, args, out):
    # The command is "python -u <args>" (-u = print without delay, so the text file is always up to date); cwd =
    # run it in that folder; stdout = where its printed output goes...
    return subprocess.Popen([PY, "-u"] + args, cwd=folder, stdout=open(os.path.join(folder, out), "w"),
                            # ...and its error messages go to the same file.
                            stderr=subprocess.STDOUT)


# Stop a program.
def stop(proc):
    # Ask it politely to end.
    proc.terminate()
    # Wait...
    try:
        # ...up to 5 s for it to end.
        proc.wait(5)
    # Still running after 5 s:
    except subprocess.TimeoutExpired:
        # force it to end.
        proc.kill()


# The examiner's rule, the same as on ESP32 B.
def rule_fails(part, n, k):
    # True when the part FAILS: (part + K) mod N == 0.
    return (part + k) % n == 0


# Create a fresh temporary folder with copies of the three files the system needs.
def fresh_folder(name):
    # mkdtemp() makes a new, empty folder with a unique name in Windows' temp folder, e.g. mct431_normal_ab12cd.
    folder = tempfile.mkdtemp(prefix=f"mct431_{name}_")
    # For each of the three files:
    for f in ("gateway.py", "simulator.py", "operator.html"):
        # copy it from the project folder into the new folder.
        shutil.copy(os.path.join(ROOT, f), folder)
    # Give back the folder's path.
    return folder


# ================================================================================================================
# BLOCK 6 - PART 1: THE NORMAL SIMULATOR (20 checks)
# ================================================================================================================
# Part 1.
async def part1():
    # Print a heading (\n = a blank line first).
    print("\n--- Part 1: normal simulator ---")
    # A fresh temporary folder.
    folder = fresh_folder("normal")
    # Start the fake ESP32 A...
    sim_a = start(folder, ["simulator.py", "A"], "sim_a.txt")
    # ...and the fake ESP32 B, as two separate programs, with their output in sim_a.txt and sim_b.txt.
    sim_b = start(folder, ["simulator.py", "B"], "sim_b.txt")
    # try: ... finally: the simulators are stopped at the end even if something fails.
    try:
        # Start the gateway and connect to it (Block 4); it is stopped when this block ends.
        async with Gateway(folder) as gw:
            # CHECK 1: within 10 s, the status shows both A and B online.
            check("both stations online", await gw.wait_for(lambda s: s["A"] and s["B"], 10))

            # CHECK 2-6: 10 parts, a new part every 100 ms but inspection takes 300 ms, queue capacity 2, rule N=3 K=1.
            # production faster than inspection: the queue fills and production is blocked
            # Run it (at most 30 s).
            ans, info, rep, maxq = await gw.run_batch(30, target=10, capacity=2, cycle_ms=100, inspect_ms=300, N=3, K=1)
            # The gateway accepted Start.
            check("Start accepted", ans["ok"], ans)
            # The report says "complete" with 10 parts inspected.
            check("batch 1 completes: 10 inspected", rep and rep["result"] == "complete" and rep["inspected"] == 10, rep)
            # How many FAILs the rule predicts for this batch's part ids (True counts as 1 in sum()).
            expected = sum(rule_fails(p, 3, 1) for p in range(info["first"], info["last"] + 1))
            # The report's rejected count equals that prediction.
            check("batch 1 verdicts follow (id + K) mod N", rep and rep["rejected"] == expected, (expected, rep))
            # The queue reached its capacity (2) and never went above it.
            check("queue fills to its capacity 2 and never above", maxq == 2, maxq)
            # The log shows "queue FULL (2/2)": A was told FULL and production waited (our full-queue policy).
            check("full-queue policy used (FULL, production blocked)", "queue FULL (2/2)" in gw.log_text())

            # CHECK 7-8: 6 parts, a new part every 300 ms, inspection only 50 ms, rule N=4 K=0.
            # inspection faster than production: the queue stays near empty
            # Run it.
            ans, info, rep, maxq = await gw.run_batch(20, target=6, capacity=3, cycle_ms=300, inspect_ms=50, N=4, K=0)
            # It completes with 6 inspected.
            check("batch 2 completes: 6 inspected", rep and rep["result"] == "complete" and rep["inspected"] == 6, rep)
            # The queue never held more than 1 part.
            check("queue stays near empty (0-1)", maxq <= 1, maxq)

            # CHECK 9-11: Pause and Resume.
            # Pause and Resume
            # Start an 8-part batch (batch 3).
            await gw.command("start", target=8, capacity=3, cycle_ms=200, inspect_ms=200, N=5, K=2)
            # Wait until at least 2 parts are made.
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 2, 5)
            # Press Pause.
            ans = await gw.command("pause")
            # Accepted, and the state becomes Paused within 2 s.
            check("Pause accepted, state Paused", ans["ok"] and await gw.wait_for(lambda s: s["state"] == "Paused", 2), ans)
            # How many parts were made at the moment of the pause.
            before = gw.status["batch"]["produced"]
            # Wait 1.2 s (several cycle times).
            await asyncio.sleep(1.2)
            # No new parts were made while Paused.
            check("nothing produced while Paused", gw.status["batch"]["produced"] == before)
            # Press Resume.
            ans = await gw.command("resume")
            # Wait (at most 15 s) for batch 3's report.
            done = await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"] and s["report"]["batch"] == 3, 15)
            # Resume was accepted and batch 3 completed with all 8 parts inspected.
            check("Resume, then batch 3 completes", ans["ok"] and done and gw.status["report"]["inspected"] == 8)

            # CHECK 12: Stop in the middle of a batch (batch 4).
            # Stop in the middle of a batch
            # Start a 20-part batch.
            await gw.command("start", target=20, capacity=3, cycle_ms=200, inspect_ms=200, N=5, K=2)
            # Wait until 3 parts are made.
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 3, 5)
            # Press Stop.
            ans = await gw.command("stop")
            # Within 3 s the line is Idle and the report says "stopped by operator".
            ok = await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"]["result"] == "stopped by operator", 3)
            # Stop was accepted and that happened.
            check("Stop ends the batch with a partial report", ans["ok"] and ok, gw.status.get("report"))

            # CHECK 13-14: a rule ESP32 B must refuse.
            # a rule that ESP32 B must refuse
            # N = 0 is impossible (division by zero), so B answers BAD.
            ans = await gw.command("start", target=5, capacity=3, cycle_ms=200, inspect_ms=200, N=0, K=2)
            # The gateway refuses the Start and passes on B's reason.
            check("Start with N = 0 refused by ESP32 B", not ans["ok"] and "N must be 1..10000" in ans["message"], ans)
            # No batch was started: still Idle.
            check("state stays Idle after the refusal", gw.status["state"] == "Idle")

            # CHECK 15: the same command arriving twice is executed only once (batch 5).
            # the same operator command received twice runs once
            # Start normally...
            first = await gw.command("start", target=4, capacity=3, cycle_ms=200, inspect_ms=50, N=5, K=2)
            # ...and read the batch number from the answer ("batch 5 started" -> split into words -> the second word).
            batch_no = int(first["message"].split()[1])           # "batch 5 started"
            # Send the SAME Start again, with the same cmd_id (as if the page had resent it).
            again = await gw.command("start", same_id=True, target=4, capacity=3, cycle_ms=200, inspect_ms=50, N=5, K=2)
            # Wait until batch 5 is finished.
            await gw.wait_for(lambda s: s["state"] == "Idle" and s["report"]["batch"] == batch_no, 10)
            # Wait 1 s more, so that a wrongly started second batch would show up.
            await asyncio.sleep(1)                                # time for a wrongly repeated batch to show up
            # Passed when: the second answer equals the first one,...
            check("repeated command (same cmd_id) executed once",
                  # ...the log says "duplicate: not executed again",...
                  again == first and "duplicate: not executed again" in gw.log_text()
                  # ...and the last report is still batch 5 and the line is Idle (no batch 6).
                  and gw.status["report"]["batch"] == batch_no and gw.status["state"] == "Idle", (first, again))

            # CHECK 16-18: the CSV file.
            # the CSV: one line per inspected part, each part once, each verdict right
            # All rows of the parts CSV.
            rows = gw.csv_rows()
            # The part ids, as numbers.
            ids = [int(r["part_id"]) for r in rows]
            # The rule each batch used: batch number -> (N, K). (The refused N=0 Start made no batch.)
            rules = {1: (3, 1), 2: (4, 0), 3: (5, 2), 4: (5, 2), 5: (5, 2)}     # batch number: (N, K)
            # The rows whose verdict does not match the rule. *rules[...] passes N and K as two arguments.
            wrong = [r for r in rows if (r["verdict"] == "FAIL") != rule_fails(int(r["part_id"]), *rules[int(r["batch"])])]
            # No part id appears twice, and there is at least one row.
            check("CSV: one line per inspected part, no part twice", len(ids) == len(set(ids)) and len(ids) > 0, len(ids))
            # No row has a wrong verdict (on failure, the first 3 wrong rows are shown).
            check("CSV: every verdict follows the rule", not wrong, wrong[:3])
            # Part ids are unique across ALL batches (each batch continues where the last ended).
            check("part ids never repeat across batches", len(set(ids)) == len(ids))

            # CHECK 19-20: ESP32 B disappears during a batch.
            # Fault: ESP32 B disappears during a batch
            # Start a 30-part batch.
            await gw.command("start", target=30, capacity=3, cycle_ms=200, inspect_ms=300, N=5, K=2)
            # Wait until 2 parts are made.
            await gw.wait_for(lambda s: s["batch"] and s["batch"]["produced"] >= 2, 5)
            # Kill the fake ESP32 B.
            stop(sim_b)
            # Start the stopwatch.
            t0 = time.time()
            # Wait for the Fault state.
            fault = await gw.wait_for(lambda s: s["state"] == "Fault", 5)
            # Passed when Fault came within 3.5 s (3 s offline limit + the gateway's 0.5 s check)...
            check("ESP32 B lost: Fault within 3.5 s, reason names ESP32 B",
                  # ...and the reason names ESP32 B.
                  fault and time.time() - t0 < 3.5 and "ESP32 B" in gw.status["fault"], gw.status.get("fault"))
            # Press Stop.
            ans = await gw.command("stop")
            # Stop from Fault is accepted...
            check("Stop from Fault returns to Idle with a report",
                  # ...and the line goes back to Idle within 3 s.
                  ans["ok"] and await gw.wait_for(lambda s: s["state"] == "Idle", 3), ans)
    # Always, at the end:
    finally:
        # stop fake A...
        stop(sim_a)
        # ...and fake B (stopping it twice does no harm).
        stop(sim_b)
    # Give back the folder, so main() can say where the logs are.
    return folder


# ================================================================================================================
# BLOCK 7 - PART 2: THE LOSSY SIMULATOR (5 checks)
# ================================================================================================================
# Part 2.
async def part2():
    # Heading.
    print("\n--- Part 2: lossy simulator (3 messages lost on purpose) ---")
    # A fresh temporary folder.
    folder = fresh_folder("lossy")
    # Start the lossy simulator (both stations): "python -u -c LOSSY" runs the program text from Block 2.
    sim = subprocess.Popen([PY, "-u", "-c", LOSSY], cwd=folder, stdout=open(os.path.join(folder, "sim.txt"), "w"),
                           # (its error messages go to the same sim.txt file)
                           stderr=subprocess.STDOUT)
    # Make sure it is stopped at the end.
    try:
        # Start and connect to a gateway.
        async with Gateway(folder) as gw:
            # Wait until A and B are online.
            await gw.wait_for(lambda s: s["A"] and s["B"], 10)
            # An 8-part batch, rule N=4 K=1, at most 40 s. _ = the queue length, not needed here.
            ans, info, rep, _ = await gw.run_batch(40, target=8, capacity=3, cycle_ms=300, inspect_ms=200, N=4, K=1)
            # The predicted number of FAILs (or -1 if the batch never started).
            expected = sum(rule_fails(p, 4, 1) for p in range(info["first"], info["last"] + 1)) if info else -1
            # CHECK 21: the batch completes with 8 inspected...
            check("batch completes with the right counts despite the losses",
                  # ...and the right number of rejects, although three messages were lost.
                  rep and rep["result"] == "complete" and rep["inspected"] == 8 and rep["rejected"] == expected, rep)
            # The gateway's log, and the simulator's printed output.
            log, lost = gw.log_text(), open(os.path.join(folder, "sim.txt")).read()
            # CHECK 22: the simulator printed "LOST ON PURPOSE" exactly 3 times (the losses really happened).
            check("the simulator really lost 3 messages", lost.count("LOST ON PURPOSE") == 3, lost.count("LOST ON PURPOSE"))
            # CHECK 23: the OK to A was lost, so A sent the same PART again; the gateway recognised it ("duplicate: already
            # queued") instead of queuing the part twice.
            check("lost OK: A sent the part again, gateway did not queue it twice", "duplicate: already queued" in log)
            # CHECK 24: the JOB to B and the DONE from B were lost, so the gateway's 1 s timeout fired and it sent again
            # ("retry 2/3").
            check("lost JOB / DONE: gateway timed out and retried", "retry 2/3" in log)
            # The part ids in the CSV.
            ids = [int(r["part_id"]) for r in gw.csv_rows()]
            # CHECK 25: exactly the batch's ids, each once, in order: nothing lost and nothing counted twice.
            check("each part counted once in the CSV", sorted(ids) == list(range(info["first"], info["last"] + 1)), ids)
    # Always:
    finally:
        # stop the simulator.
        stop(sim)
    # Give back the folder.
    return folder


# ================================================================================================================
# BLOCK 8 - main()
# ================================================================================================================
# The main function.
async def main():
    # Find ports that are in use.
    busy = ports_free()
    # If any are:
    if busy:
        # explain what to do...
        print(f"Ports {busy} are in use: close the running gateway or simulator, then run this again.")
        # ...and end with exit code 2 (the test could not run).
        sys.exit(2)
    # Start the stopwatch.
    t0 = time.time()
    # Run part 1...
    f1 = await part1()
    # ...then part 2.
    f2 = await part2()
    # Count the passed checks (True counts as 1).
    passed = sum(ok for _, ok in results)
    # "25 of 25 checks passed in 27 s." :.0f shows the seconds with no decimals.
    print(f"\n{passed} of {len(results)} checks passed in {time.time() - t0:.0f} s.")
    # Where the temporary logs are (\\ is one backslash).
    print(f"Logs of this test run: {f1}\\logs  and  {f2}\\logs")
    # Exit code 0 when everything passed, otherwise 1 (other programs can read this code).
    sys.exit(0 if passed == len(results) else 1)


# Only when this file is run directly:
if __name__ == "__main__":
    # start asyncio with main().
    asyncio.run(main())
