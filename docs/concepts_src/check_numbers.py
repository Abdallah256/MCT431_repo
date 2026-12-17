"""Check that the numbers quoted in the course come from the project's own files.

Each check recomputes a value from a CSV, a log or the code (read only), compares it with the text the course uses,
and checks that this text is really in the built page. Run after build.py:
    .venv\\Scripts\\python docs\\concepts_src\\check_numbers.py
"""
import csv
import math
import re
import sys
from pathlib import Path

H = Path(__file__).parent
P = H.parent.parent
sys.path.insert(0, str(P))
from atr import crc16  # noqa: E402  (the project's own CRC)

page = (H.parent / "MCT431_Concepts_From_Zero.html").read_text(encoding="utf8").replace("\\'", "'")
rows = lambda p: list(csv.DictReader(open(P / p, newline="", encoding="utf8")))  # noqa: E731
normal, faults, summ = rows("bench_results/table_normal.csv"), rows("bench_results/table_faults.csv"), rows("bench_results/summary.csv")
before = rows("evidence/bench_before_nodelay/summary.csv")
log = (P / "logs/gateway_20261130_165625.log").read_text(encoding="utf8")
disc = (P / "evidence/disconnect_tests.txt").read_text(encoding="utf8")
fails, n = [], 0


def check(what, source_value, course_text, in_page=True):
    global n
    n += 1
    ok = str(source_value) == str(course_text) and (not in_page or str(course_text) in page)
    if not ok:
        fails.append(f"{what}: source {source_value!r}, course {course_text!r}, in page {str(course_text) in page}")


def nrm(p, z, r, k):
    return next(x for x in normal if (x["protocol"], x["payload_bytes"], x["rate_requested"]) == (p, str(z), str(r)))[k]


def run(p, z, r, rep, k, fault="none"):
    return next(x for x in summ if (x["protocol"], x["payload_bytes"], x["rate_requested"], x["repetition"], x["fault"])
                == (p, str(z), str(r), str(rep), fault))[k]


def const(file, name):
    return re.search(rf"^\s*(?:const [a-z ]+)?{name}\s*=\s*([\d.]+)", (P / file).read_text(encoding="utf8"), re.M).group(1)


# results tables (averages of 3 runs)
for p, k, t in [("serial", "rtt_median_ms", "15.18"), ("udp", "rtt_median_ms", "3.67"), ("tcp", "rtt_median_ms", "3.91"),
                ("mqtt0", "rtt_median_ms", "11.643"), ("mqtt1", "rtt_median_ms", "11.567"), ("modbus", "rtt_median_ms", "11.89"),
                ("serial", "rtt_p95_ms", "21.07"), ("tcp", "rtt_p95_ms", "41.95")]:
    check(f"{p} 64B 10/s {k}", nrm(p, 64, 10, k), t)
check("modbus 64B 50/s rate achieved", nrm("modbus", 64, 50, "rate_achieved"), "47.317")
check("modbus 64B 50/s goodput", nrm("modbus", 64, 50, "goodput_Bps"), "3027.3")
check("tcp 128B 10/s success", nrm("tcp", 128, 10, "success_pct"), "99.4")
check("settings with 100% success", sum(float(x["success_pct"]) == 100 for x in normal), "35")
other = [x for x in normal if (x["protocol"], x["payload_bytes"], x["rate_requested"]) != ("modbus", "64", "50")]
check("goodput within 1% of offered elsewhere", all(abs(float(x["goodput_Bps"]) / (int(x["payload_bytes"]) * int(x["rate_requested"])) - 1) < 0.01 for x in other), True, False)
pipelined = [float(nrm(p, 64, 50, "rate_achieved")) for p in ("serial", "tcp", "udp", "mqtt0", "mqtt1")]
check("pipelined rates at 64B 50/s", f"{min(pipelined)} to {max(pipelined)}", "49.987 to 50.033")
cable_best = all(float(nrm("serial", z, r, "rtt_p95_ms")) < min(float(nrm(p, z, r, "rtt_p95_ms")) for p in ("tcp", "udp", "mqtt0", "mqtt1", "modbus"))
                 for z in (16, 64, 128) for r in (10, 50))
check("cable lowest p95 in all six settings", cable_best, True, False)
# QoS 0 vs QoS 1
d50 = [float(nrm("mqtt1", z, 50, "rtt_median_ms")) - float(nrm("mqtt0", z, 50, "rtt_median_ms")) for z in (16, 64, 128)]
check("QoS1-QoS0 medians at 50/s", f"by {min(d50):.1f} to {max(d50):.1f} ms", "by 4.4 to 19.1 ms")
d10 = [abs(float(nrm("mqtt1", z, 10, "rtt_median_ms")) - float(nrm("mqtt0", z, 10, "rtt_median_ms"))) for z in (16, 64, 128)]
check("QoS medians at 10/s within ~1 ms", max(d10) < 1.1, True, False)
spread10 = max(max(v) - min(v) for v in ([float(run("mqtt0", z, 10, k, "rtt_median_ms")) for k in (1, 2, 3)] for z in (16, 64, 128)))
check("QoS 0 run-to-run spread at 10/s", f"up to {round(spread10)} ms", "up to 12 ms")
pairs = sum(float(run("mqtt1", z, 50, k, "rtt_median_ms")) > float(run("mqtt0", z, 50, k, "rtt_median_ms")) for z in (16, 64, 128) for k in (1, 2, 3))
check("QoS 1 slower in run pairs at 50/s", f"all {pairs} pairs", "all 9 pairs")
check("chance of 9 same-way pairs", f"1/{round(1 / (2 * 0.5 ** 9))}", "1/256")
# single runs (summary.csv)
for p, z, r, rep, k, t in [("mqtt1", 64, 10, 1, "rtt_mean_ms", "19.37"), ("mqtt1", 64, 10, 1, "rtt_median_ms", "9.28"),
                           ("mqtt1", 64, 10, 1, "rtt_p95_ms", "50.27"), ("mqtt1", 64, 10, 1, "rtt_std_ms", "15.51"),
                           ("mqtt1", 64, 10, 1, "jitter_ms", "5.05"), ("serial", 64, 10, 1, "rtt_std_ms", "3.06"),
                           ("serial", 64, 10, 1, "jitter_ms", "2.95"), ("udp", 64, 10, 1, "rtt_std_ms", "22.06"),
                           ("udp", 64, 10, 1, "jitter_ms", "9.8"), ("udp", 64, 10, 1, "rtt_median_ms", "3.41"),
                           ("mqtt1", 64, 10, 1, "goodput_Bps", "641.3"), ("tcp", 128, 10, 2, "valid_responses", "491"),
                           ("tcp", 128, 10, 2, "success_pct", "98.2"), ("tcp", 128, 10, 2, "late", "9"),
                           ("tcp", 128, 10, 1, "rtt_median_ms", "4.68"), ("tcp", 128, 10, 2, "rtt_median_ms", "22.8"),
                           ("tcp", 128, 10, 3, "rtt_median_ms", "3.94")]:
    check(f"{p} {z}B {r}/s run {rep} {k}", run(p, z, r, rep, k), t)
days = sorted(x["time"] for x in summ)
check("benchmark afternoon", f"{days[0][:10]} {days[0][11:16]} to {days[-1][11:16]}", "2026-11-30 15:50 to 18:38", False)
check("runs in summary.csv", f"{sum(x['fault'] == 'none' for x in summ)} normal, {sum(x['fault'] != 'none' for x in summ)} fault", "108 normal, 72 fault", False)
# Nagle: before (one run) and after (average of 3)
b = lambda p, r: next(x for x in before if (x["protocol"], x["payload_bytes"], x["rate_requested"]) == (p, "16", str(r)))["rtt_median_ms"]  # noqa: E731
for p, t0, t1 in [("mqtt0", "117.48", "10.733"), ("mqtt1", "106.8", "11.293"), ("tcp", "8.12", "8.853")]:
    check(f"{p} 16B 10/s before/after", f"{b(p, 10)} → {nrm(p, 16, 10, 'rtt_median_ms')}", f"{t0} → {t1}", False)
    check(f"{p} before in page", b(p, 10), t0)
# fault tests
for p, t in [("serial", "93"), ("tcp", "150"), ("udp", "121"), ("mqtt0", "136"), ("mqtt1", "135"), ("modbus", "12")]:
    check(f"{p} disconnect missing", next(x for x in faults if x["protocol"] == p and x["fault"] == "disconnect")["missing"], t)
rec = sorted(float(x["recovery_s"]) for x in faults if x["fault"] == "disconnect")
check("recovery range", f"{rec[0]} to {rec[-1]}", "3.119 to 5.202")
det = all(x["gaps_detected" if x["fault"] in ("omit", "corrupt") else "duplicate"] == "60" for x in faults if x["fault"] in ("omit", "duplicate", "corrupt"))
check("60 of 60 faults detected on every protocol", det, True, False)
# Nov 30 board log
check("first JOB 869 timeout", re.search(r"^(\S+)\s+\[JOB 869\] timeout", log, re.M).group(1), "17:02:20.496")
check("Fault time", re.search(r"^(\S+)\s+FAULT: ESP32 B did not answer 'JOB 869'", log, re.M).group(1), "17:02:22.513")
check("time in Fault before recovery", re.search(r"RECOVERED after ([\d.]+) s", log).group(1), "329.5")
check("restart command", re.search(r"\[(START 929 \d+ \d+ \d+)\] 1-DELIVERY", log).group(1), "START 929 875 51 400")
check("first full queue", re.search(r"\[PART (\d+)\] queue FULL \(5/5\)", log).group(1), "875")
rep1 = re.search(r"BATCH 1 REPORT: (.*)", log).group(1)
check("batch 1 report", re.search(r"accepted=(\d+), rejected=(\d+), faults=(\d+), time_in_fault_s=([\d.]+)", rep1).groups(), ("48", "12", "2", "429.8"), False)
check("stale replies time", re.search(r"^(\d\d:\d\d:\d\d)\.\d+\s+\[RCVD 869\] late reply", log, re.M).group(1), "17:07:34")
check("rule: fails among 866..925 with N=5 K=2", sum((p + 2) % 5 == 0 for p in range(866, 926)), 12, False)
for t in ("3.5 s", "12.7 s", "8.7 s", "1.0 s", "7.6 s", "6.2 s"):
    check(f"disconnect test {t}", t in disc, True, False)
    check(f"disconnect test {t} in page", t, t)
# constants in the code
for f, name, t in [("gateway.py", "REPLY_TIMEOUT", "1.0"), ("gateway.py", "MAX_TRIES", "3"), ("gateway.py", "OFFLINE_AFTER", "3.0"),
                   ("gateway.py", "SILENT_RESET", "5.0"), ("gateway.py", "RECOVERY_SETTLE", "1.0"), ("gateway.py", "RECOVERY_RETRY", "3.0"),
                   ("gateway.py", "COMMAND_MAX_AGE", "60"), ("bench.py", "MESSAGES", "500"), ("bench.py", "REPETITIONS", "3"),
                   ("bench.py", "DEADLINE", "1.0"), ("bench.py", "INTERRUPT_S", "3.0"), ("bench.py", "FAULT_EVERY", "25"),
                   ("station_a/station_a.ino", "RETRY_MS", "300"), ("station_a/station_a.ino", "FULL_RETRY_MS", "100"),
                   ("station_a/station_a.ino", "MAX_TRIES", "5"), ("station_a/station_a.ino", "HEARTBEAT_MS", "1000"),
                   ("station_b/station_b.ino", "HEARTBEAT_MS", "1000"), ("station_b/station_b.ino", "HISTORY", "16")]:
    check(f"{f} {name}", const(f, name), t, False)
check("CRC check value", f"{crc16(b'123456789'):04X}", "29B1")
check("matrix size", 6 * 3 * 2 * 3, 108, False)
check("p95 rank for 500", math.ceil(0.95 * 500), 475, False)

print(f"{n} checks, {len(fails)} failed")
for x in fails:
    print("FAIL", x)
sys.exit(1 if fails else 0)
