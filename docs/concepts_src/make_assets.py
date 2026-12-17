"""Read the project's own results and logs (read only) and write assets.js for the concept course.
Run with the project's environment:  .venv\\Scripts\\python docs\\concepts_src\\make_assets.py"""
import csv
import json
import re
import sys
from pathlib import Path

H = Path(__file__).parent
P = H.parent.parent                      # the V1.0 project folder
sys.path.insert(0, str(P))
from atr import crc16, make_atr          # noqa: E402  (the project's own functions, for the facts below)

rows = lambda p: list(csv.DictReader(open(p, newline="", encoding="utf8")))  # noqa: E731
num = lambda v: None if v in ("", None) else float(v)                       # noqa: E731

normal = [{k: (v if k == "protocol" else num(v)) for k, v in r.items()} for r in rows(P / "bench_results/table_normal.csv")]
faults = [{k: (v if k in ("protocol", "fault") else num(v)) for k, v in r.items()} for r in rows(P / "bench_results/table_faults.csv")]
nodelay = [{k: (v if k in ("protocol", "fault", "time") else num(v)) for k, v in r.items()
            if k in ("protocol", "payload_bytes", "rate_requested", "rtt_mean_ms", "rtt_median_ms", "rtt_p95_ms")}
           for r in rows(P / "evidence/bench_before_nodelay/summary.csv")]
summary = rows(P / "bench_results/summary.csv")
KEEP = ("protocol", "payload_bytes", "rate_requested", "repetition", "fault", "sent", "valid_responses", "success_pct",
        "rate_achieved", "rtt_mean_ms", "rtt_median_ms", "rtt_p95_ms", "rtt_std_ms", "jitter_ms", "goodput_Bps", "late",
        "missing", "corrupted", "duplicate", "gaps_detected", "omitted", "recovery_s", "time")
reps = [{k: (r[k] if k in ("protocol", "fault", "time") else num(r[k])) for k in KEEP} for r in summary]


def raw_run(protocol, size, rate, rep):
    s = next(r for r in summary if (r["protocol"], r["payload_bytes"], r["rate_requested"], r["repetition"], r["fault"])
             == (protocol, str(size), str(rate), str(rep), "none"))
    stamp = s["time"].replace("-", "").replace(":", "").replace(" ", "_")
    f = P / f"bench_results/raw/{stamp}_{protocol}_{size}B_{rate}ps_r{rep}_none.csv"
    rr = rows(f)
    return {"file": f.name, "rtt": [None if r["rtt_ms"] == "" else round(float(r["rtt_ms"]), 3) for r in rr],
            "outcome": "".join({"ok": "o", "late": "l", "missing": "m", "corrupted": "c", "omitted": "x"}[r["outcome"]] for r in rr),
            "summary": {k: num(s[k]) for k in ("sent", "valid_responses", "success_pct", "rtt_mean_ms", "rtt_median_ms", "rtt_p95_ms",
                                               "rtt_std_ms", "jitter_ms", "goodput_Bps", "late", "rate_achieved")}}


runs = {"mqtt1_64_10_1": raw_run("mqtt1", 64, 10, 1), "serial_64_10_1": raw_run("serial", 64, 10, 1),
        "tcp_128_10_2": raw_run("tcp", 128, 10, 2), "udp_64_10_1": raw_run("udp", 64, 10, 1)}

# ---- real log lines (the Nov 30 board session; the readable event lines only)
log = [ln.rstrip("\n") for ln in open(P / "logs/gateway_20261130_165625.log", encoding="utf8")]
ev = [ln for ln in log if not re.search(r"SERIAL (RX|TX)|MQTT (RX|TX)", ln)]
i0 = next(i for i, ln in enumerate(ev) if "[operator start 1796050934098] 1-DELIVERY" in ln)
journey = [ln for ln in ev[i0:i0 + 40] if re.search(r"operator start|CONFIG 865|START 926|BATCH 1 running|\b866\b", ln)]
i1 = next(i for i, ln in enumerate(ev) if "[JOB 869] timeout" in ln)
i2 = next(i for i, ln in enumerate(ev) if "RECOVERED after" in ln)
fault_story = ev[i1 - 2:i2 + 1]
queue_lines = [ln for ln in ev[i0:i1] if "queued (" in ln or "queue FULL" in ln or "finished ->" in ln]
security = [ln for ln in ev if "[mqtt operator] REJECTED" in ln][:4]
frames = {"hb": next(ln for ln in log if "SERIAL RX seq=0 'HB'" in ln), "ok866": next(ln for ln in log if "'OK 866'" in ln),
          "start": next(ln for ln in log if "SERIAL TX seq=0 'START 926" in ln)}
report = [ln for ln in ev if "REPORT" in ln][:3]

# id chain after the 7 Dec change: only seen in the SIMULATOR test run so far (not on the boards)
sim_log = Path("D:/mct431_tmp_compile/tmp/mct431_m2_ghdqrsle/logs/gateway_20261207_033104.log")
idchain = [ln for ln in open(sim_log, encoding="utf8") if "1293814639" in ln and not re.search(r"SERIAL|MQTT (TX|RX)", ln)]
idchain = [ln.rstrip("\n") for ln in idchain]

disc = [ln.rstrip("\n") for ln in open(P / "evidence/disconnect_tests.txt", encoding="utf8") if ln.startswith("PASS  B loses Wi-Fi for 8 s")
        or ln.startswith("PASS  broker closed")]

facts = {"part934": make_atr(0, 0x571, "PART 934").hex(" "), "check": f"{crc16(b'123456789'):04X}",
         "hb0": make_atr(0, 0, "HB").hex(" ")}

A = {"normal": normal, "faults": faults, "nodelay": nodelay, "reps": reps, "runs": runs, "journey": journey,
     "faultStory": fault_story, "queueLines": queue_lines, "security": security, "frames": frames, "report": report,
     "idchain": idchain, "disc": disc, "facts": facts}
out = "const A = " + json.dumps(A, separators=(",", ":")) + ";\n"
(H / "assets.js").write_text(out, encoding="utf8")
print("assets.js", len(out) // 1024, "KB;", len(reps), "summary rows;", len(journey), "journey,", len(fault_story), "fault,",
      len(queue_lines), "queue lines;", "report:", report, "\nfacts:", facts)
for k, r in runs.items():
    print(k, r["file"], r["outcome"].count("o"), "ok", r["outcome"].count("l"), "late", r["summary"])
