"""Figures that justify every Milestone 2 choice, drawn only from this project's own files.

Run from the V1.0 folder:   .venv\\Scripts\\python justification\\make_figures.py
Reads bench_results/, evidence/ and logs/ (never changes them), writes justification/figures/*.png and
prints every number it used, so the talking notes (WHAT_TO_SAY.md) can be checked against it.
Only the runs of DATA_DAY are used, the same 180 runs as the report. After a new full benchmark, change DATA_DAY.
"""
import csv
import glob
import math
import re
import statistics
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent / "figures"
OUT.mkdir(exist_ok=True)

PROTOCOLS = ["serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus"]
# same names and colours as bench_plots.py (Okabe-Ito); every chart also names each protocol in text
LABEL = {"serial": "USB serial (wired)", "tcp": "TCP", "udp": "UDP", "mqtt0": "MQTT QoS 0", "mqtt1": "MQTT QoS 1",
         "modbus": "Modbus TCP"}
COLOR = {"serial": "#0072B2", "tcp": "#E69F00", "udp": "#009E73", "mqtt0": "#CC79A7", "mqtt1": "#D55E00",
         "modbus": "#56B4E9"}
INK, INK2, GRID, SHADE, PICK = "#111111", "#555555", "#dddddd", "#eeeeee", "#e3eef8"
plt.rcParams.update({"font.size": 10, "font.family": "DejaVu Sans", "axes.spines.top": False,
                     "axes.spines.right": False, "axes.grid": True, "grid.color": GRID, "axes.axisbelow": True,
                     "axes.edgecolor": GRID, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2})
FAULT_EVERY, MESSAGES = 25, 500            # from bench.py: records 12, 37, ... get the fault
INJECTED_PER_RUN = sum(1 for s in range(MESSAGES) if s % FAULT_EVERY == FAULT_EVERY // 2)
NUMBERS = []


def note(text):
    NUMBERS.append(text)
    print(text)


def percentile(values, p):          # nearest rank, exactly as bench.py
    s = sorted(values)
    return s[max(0, min(len(s) - 1, math.ceil(p / 100 * len(s)) - 1))]


def title(fig, main, sub):
    fig.suptitle(main, x=0.01, y=0.995, ha="left", va="top", fontweight="bold", fontsize=12.5, color=INK)
    fig.text(0.01, 0.935, sub, ha="left", va="top", fontsize=9.3, color=INK2)


def save(fig, name):
    fig.savefig(OUT / name, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def sheet(fig, height):
    """An empty 0..1 drawing area for the table figures (fixed, so the drawn lines cannot rescale it)."""
    ax = fig.add_axes([0, 0, 1, height])
    ax.axis("off")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.autoscale(False)
    return ax


# ---------------------------------------------------------------- data
DATA_DAY = "2026-11-30"   # later rows of summary.csv are short trials and an unfinished fault matrix
summary = [r for r in csv.DictReader(open(ROOT / "bench_results" / "summary.csv", newline=""))
           if r["time"].startswith(DATA_DAY)]
assert len(summary) == 180 and {r["messages_planned"] for r in summary} == {str(MESSAGES)}
normal = [r for r in summary if r["fault"] == "none"]
faults = [r for r in summary if r["fault"] != "none"]

answers, stat = {}, {}   # per protocol over its 18 normal runs, the same statistics as report section 7.2
for p in PROTOCOLS:
    rs = [r for r in normal if r["protocol"] == p]
    answers[p] = [sum(int(r[k]) for r in rs) for k in ("sent", "valid_responses", "late")]
    stat[p] = dict(median=statistics.median(float(r["rtt_median_ms"]) for r in rs),
                   p95=statistics.median(float(r["rtt_p95_ms"]) for r in rs), runs=len(rs))
    note(f"normal {LABEL[p]}: {answers[p][1]}/{answers[p][0]} valid in time, {answers[p][2]} late, "
         f"median of {len(rs)} run medians {stat[p]['median']:.1f} ms, median of run p95s {stat[p]['p95']:.1f} ms")

kept_50 = {p: min(float(r["rate_achieved"]) for r in normal if r["protocol"] == p and r["rate_requested"] == "50")
           for p in PROTOCOLS}
for p in PROTOCOLS:
    note(f"lowest achieved rate of a 50 msg/s run, {LABEL[p]}: {kept_50[p]:.1f} msg/s")

disc = {p: [float(r["recovery_s"]) for r in faults if r["protocol"] == p and r["fault"] == "disconnect"
            and r["recovery_s"]] for p in PROTOCOLS}
fault_where = sorted({(r["payload_bytes"], r["rate_requested"]) for r in faults})
where_text = ", ".join(f"{s} B at {q} msg/s" for s, q in fault_where)
for p in PROTOCOLS:
    note(f"recovery {LABEL[p]}: mean {statistics.mean(disc[p]):.2f} s over {len(disc[p])} runs "
         f"({', '.join(f'{x:.2f}' for x in disc[p])})")
# figure 01 says serial is the steadiest and recovers fastest: stop here if new data ever says otherwise
assert min(PROTOCOLS, key=lambda p: stat[p]["p95"]) == "serial"
assert min(PROTOCOLS, key=lambda p: statistics.mean(disc[p])) == "serial"

# ---------------------------------------------------------------- 01 one protocol per task
fig = plt.figure(figsize=(12, 5.0))
title(fig, "Our Milestone 2 choice: the protocol for each task",
      "Every reason below is a number we measured (108 normal runs, 500 messages each) or a feature the task needs.")
ax = sheet(fig, 0.86)
cols = [0.005, 0.2, 0.43, 0.6]
heads = ["Task", "What the task needs", "Our choice", "Why (our data)"]
s, m1, q0 = stat["serial"], stat["mqtt1"], stat["mqtt0"]
rows = [
    ("Streaming production counts\n(ESP32 A → gateway)", "no record lost, steady timing,\nmany small messages",
     "USB serial", f"steadiest: 95 % of round trips within {s['p95']:.1f} ms\n(Wi-Fi protocols: "
     f"{min(stat[p]['p95'] for p in PROTOCOLS[1:]):.0f}–{max(stat[p]['p95'] for p in PROTOCOLS[1:]):.0f} ms); "
     f"fastest recovery {statistics.mean(disc['serial']):.1f} s"),
    ("Commanding an inspection\n(gateway → ESP32 B)\n= M2 requirement 1", "every job arrives, completion\nseparate, survives Wi-Fi drops",
     "MQTT QoS 1", f"{answers['mqtt1'][1]:,} of {answers['mqtt1'][0]:,} valid; median {m1['median']:.1f} ms, tiny next to\n"
     "an 800 ms inspection; login, topic rules, last will built in"),
    ("Operator commands\n(operator → gateway)", "never lost, sender proven,\nbad commands refused",
     "MQTT QoS 1 signed;\nHTTP on the page", "a lost Stop is worse than a slow one; 6 of 6 bad\nMQTT commands refused; HTTP answers each click"),
    ("Operator status\n(gateway → everyone)", "newest value only, many\nviewers, new viewer sees state",
     "MQTT QoS 0 retained;\nWebSocket on the page", f"sent every 1 s, so a lost one is replaced; median {q0['median']:.1f} ms;\n"
     "retained = last state at once"),
]
y = 0.93
for x, h in zip(cols, heads):
    ax.text(x, y, h, fontweight="bold", color=INK, va="top", fontsize=10.5)
ax.plot([0, 1], [y - 0.07, y - 0.07], color=INK2, lw=1)
y -= 0.1
for i, row in enumerate(rows):
    ax.add_patch(FancyBboxPatch((cols[2] - 0.006, y - 0.165), 0.16, 0.17, boxstyle="round,pad=0.004",
                                fc=PICK, ec="none"))
    for j, (x, t) in enumerate(zip(cols, row)):
        ax.text(x, y, t, va="top", fontsize=9.6, color=INK, fontweight="bold" if j == 2 else "normal",
                linespacing=1.35)
    y -= 0.21
    if i < len(rows) - 1:
        ax.plot([0, 1], [y + 0.025, y + 0.025], color=GRID, lw=0.8)
save(fig, "01_choice_per_task.png")

# ---------------------------------------------------------------- 02 steadiness: median and p95
fig, ax = plt.subplots(figsize=(10, 4.8))
fig.subplots_adjust(top=0.76, left=0.17)
title(fig, "How steady is each link? In a typical run, half the answers beat the dot and 95 % beat the diamond",
      f"Median over the {stat['serial']['runs']} normal runs per protocol (3 sizes × 2 rates × 3 repetitions, "
      "500 messages each), as in report section 7.2.\nUSB serial is a cable; the other five share the laptop's "
      "Wi-Fi hotspot.")
for i, p in enumerate(reversed(PROTOCOLS)):
    md, hi = stat[p]["median"], stat[p]["p95"]
    ax.plot([md, hi], [i, i], color=COLOR[p], lw=3, solid_capstyle="round")
    ax.plot(md, i, "o", color=COLOR[p], ms=10, mec="white", mew=2)
    ax.plot(hi, i, "D", color=COLOR[p], ms=9, mec="white", mew=2)
    ax.text(hi + 1.2, i, f"median {md:.1f} ms  ·  95 % within {hi:.1f} ms", va="center", fontsize=9.3, color=INK)
ax.set_yticks(range(len(PROTOCOLS)))
ax.set_yticklabels([LABEL[p] for p in reversed(PROTOCOLS)], color=INK)
ax.set_xlim(0, 95)
ax.set_xlabel("round-trip time (ms), measured on the gateway's monotonic clock")
ax.grid(axis="y", visible=False)
save(fig, "02_steadiness_median_p95.png")

# ---------------------------------------------------------------- 03 one real run per link, over time
show = ["serial", "tcp", "mqtt1"]
runs = {}
for p in show:
    path = glob.glob(str(ROOT / "bench_results" / "raw" / f"*_{p}_64B_10ps_r1_none.csv"))[0]
    rows_ = [r for r in csv.DictReader(open(path, newline="")) if r["outcome"] == "ok"]
    runs[p] = ([int(r["seq"]) for r in rows_], [float(r["rtt_ms"]) for r in rows_])
top = max(max(v[1]) for v in runs.values())
fig, axes = plt.subplots(3, 1, figsize=(10, 6.6), sharex=True, sharey=True)
fig.subplots_adjust(top=0.86, hspace=0.45)
title(fig, "The same 500 messages over a cable and over Wi-Fi",
      "One real run each: 64-byte payload, 10 messages/s, repetition 1. Same vertical scale in all three.")
for ax, p in zip(axes, show):
    xs, ys = runs[p]
    ax.plot(xs, ys, color=COLOR[p], lw=1)
    ax.set_title(f"{LABEL[p]}: median {statistics.median(ys):.1f} ms, 95 % within {percentile(ys, 95):.1f} ms, "
                 f"slowest {max(ys):.0f} ms", loc="left", fontsize=10, color=INK)
    ax.set_ylim(0, top * 1.05)
    note(f"run 64B 10/s r1 {LABEL[p]}: median {statistics.median(ys):.1f}, p95 {percentile(ys, 95):.1f}, "
         f"max {max(ys):.1f} ms")
axes[1].set_ylabel("round-trip time (ms)")
axes[-1].set_xlabel("message number in the run")
save(fig, "03_cable_vs_wifi_over_time.png")

# ---------------------------------------------------------------- 04 is the speed difference relevant?
inspect_ms = 800  # the real 600-part batch: CONFIG 214 5 2 800 in logs/gateway_20261130_135924.log
log600 = open(ROOT / "logs" / "gateway_20261130_135924.log", encoding="utf-8").read()
assert "CONFIG 214 5 2 800" in log600
cand = ["tcp", "mqtt1", "modbus"]
fig, ax = plt.subplots(figsize=(10, 3.9))
fig.subplots_adjust(top=0.76, left=0.23)
spread = max(stat[p]["median"] for p in cand) - min(stat[p]["median"] for p in cand)
note(f"B-link candidates: medians differ by at most {spread:.1f} ms = {100 * spread / inspect_ms:.1f} % of an "
     f"{inspect_ms} ms inspection")
title(fig, "For the inspection link, is the faster protocol worth it?",
      f"The three candidates for ESP32 B, next to one inspection of our real 600-part batch ({inspect_ms} ms). "
      f"Their medians differ by {spread:.1f} ms = {100 * spread / inspect_ms:.1f} % of one inspection.")
labels = ["One inspection on ESP32 B"] + [LABEL[p] for p in cand]
ax.barh(3, inspect_ms, height=0.5, color="#bbbbbb")
ax.text(inspect_ms + 8, 3, f"{inspect_ms} ms", va="center", color=INK)
for i, p in enumerate(cand):
    yy = 2 - i
    ax.barh(yy, stat[p]["p95"], height=0.5, color=COLOR[p], alpha=0.35)
    ax.plot(stat[p]["median"], yy, "o", color=COLOR[p], ms=9, mec="white", mew=2)
    ax.text(stat[p]["p95"] + 8, yy, f"median {stat[p]['median']:.1f} ms, 95 % within {stat[p]['p95']:.1f} ms",
            va="center", fontsize=9.3, color=INK)
ax.set_yticks([3, 2, 1, 0])
ax.set_yticklabels(labels, color=INK)
ax.set_xlim(0, inspect_ms * 1.22)
ax.set_xlabel("time (ms)  —  dot = median round trip, pale bar = up to the 95th percentile")
ax.grid(axis="y", visible=False)
save(fig, "04_speed_vs_inspection_time.png")

# ---------------------------------------------------------------- 05 the three candidates side by side
def kept(p):
    return f"yes (lowest {kept_50[p]:.1f}/s)" if kept_50[p] >= 49.5 else f"no: one run only {kept_50[p]:.1f}/s"


def valid(p):
    a = answers[p]
    return f"{a[1]:,} / {a[0]:,}" + (f" ({a[2]} late)" if a[2] else "")


matrix = [
    ("MEASURED (our benchmark)", None, None, None),
    ("Median round trip", *(f"{stat[p]['median']:.1f} ms" for p in cand)),
    ("95 % of round trips within", *(f"{stat[p]['p95']:.1f} ms" for p in cand)),
    ("Valid answers in time", *(valid(p) for p in cand)),
    ("Recovery after a 3 s break", *(f"{statistics.mean(disc[p]):.1f} s" for p in cand)),
    ("Kept 50 messages/s in every run", *(kept(p) for p in cand)),
    ("WHAT THE LINE NEEDS (design)", None, None, None),
    ("B reports 'job done' by itself", "✓ either side sends", "✓ B publishes DONE", "✗ gateway must poll"),
    ("Login and per-user rules", "✗ we would write them", "✓ broker users + ACL", "✗ none in Modbus TCP"),
    ("Lost station announced", "✗ own timeout only", "✓ last will (+ timeout)", "✗ own timeout only"),
    ("New viewer sees last state", "✗", "✓ retained message", "✗"),
    ("Same channel as the operator", "✗", "✓ one broker", "✗"),
    ("'Delivered' is not 'done'", "our RCVD / OK / DONE", "our RCVD / OK / DONE", "write ≠ done: read back"),
    ("Cost", "–", "broker = one more box\nthat can fail", "–"),
]
fig = plt.figure(figsize=(12, 7.2))
title(fig, "Why MQTT QoS 1 for the inspection link (M2 requirement 1): the three candidates side by side",
      "TCP and Modbus are a few ms faster, but MQTT brings what the line needs. Completion is our own message in "
      "all three.")
ax = sheet(fig, 0.9)
xc = [0.0, 0.3, 0.535, 0.77]
ax.add_patch(FancyBboxPatch((xc[2] - 0.008, 0.0), 0.225, 0.985, boxstyle="round,pad=0.004", fc=PICK, ec="none"))
for x, h in zip(xc, ["", "Custom TCP (Milestone 1)", "MQTT QoS 1  ← CHOSEN", "Modbus TCP"]):
    ax.text(x, 0.97, h, fontweight="bold", va="top", color=INK, fontsize=10.5)
yy = 0.9
for row in matrix:
    if row[1] is None:
        ax.text(0, yy, row[0], fontweight="bold", color=INK2, fontsize=9, va="top")
        yy -= 0.055
        continue
    for x, t in zip(xc, row):
        ax.text(x, yy, t, va="top", fontsize=9.6, color=INK, linespacing=1.3)
    yy -= 0.09 if "\n" in "".join(row) else 0.062
    ax.plot([0, 0.99], [yy + 0.018, yy + 0.018], color=GRID, lw=0.7)
save(fig, "05_inspection_link_candidates.png")

# ---------------------------------------------------------------- 06 recovery after a controlled disconnect
fig, ax = plt.subplots(figsize=(10, 4.4))
fig.subplots_adjust(top=0.8, left=0.17)
title(fig, "Recovery: from pulling the link to the first correct answer again",
      f"Controlled 3 s interruption in every run ({where_text}); bar = mean, dots = each run. "
      "The grey part is the break itself.")
for i, p in enumerate(reversed(PROTOCOLS)):
    mean = statistics.mean(disc[p])
    ax.barh(i, 3.0, height=0.55, color="#d5d5d5")
    ax.barh(i, mean - 3.0, left=3.0, height=0.55, color=COLOR[p])
    ax.plot(disc[p], [i] * len(disc[p]), "o", color=INK, ms=3.5)
    ax.text(max(disc[p]) + 0.1, i, f"{mean:.2f} s  (+{mean - 3:.2f} s after the link is back)", va="center",
            fontsize=9.3, color=INK)
ax.set_yticks(range(len(PROTOCOLS)))
ax.set_yticklabels([LABEL[p] for p in reversed(PROTOCOLS)], color=INK)
ax.set_xlim(0, 8.5)
ax.set_xlabel("seconds since the interruption started")
ax.grid(axis="y", visible=False)
save(fig, "06_recovery_after_disconnect.png")

# ---------------------------------------------------------------- 07 every injected fault was caught
def cell(p, f):
    rs = [r for r in faults if r["protocol"] == p and r["fault"] == f]
    n = len(rs) * INJECTED_PER_RUN
    tot = lambda k: sum(int(r[k] or 0) for r in rs)
    if f == "omit":
        return f"{tot('gaps_detected')} / {tot('omitted')} gaps found", tot("gaps_detected") == tot("omitted")
    if f == "duplicate":
        return f"{tot('duplicate')} / {n} found", tot("duplicate") == n
    if f == "corrupt":
        return f"{tot('corrupted')} / {n} found", tot("corrupted") == n
    back = sum(1 for r in rs if r["recovery_s"])
    return f"{back} / {len(rs)} runs recovered\n{tot('missing')} lost in the break, all counted", back == len(rs)


fig = plt.figure(figsize=(12, 5.0))
title(fig, "Every injected fault was caught, on every protocol",
      f"Our own checks (sequence number, payload rebuilt from seq, CRC-16) run above every protocol. "
      f"{INJECTED_PER_RUN} faults per run of 500 ({where_text}).")
ax = sheet(fig, 0.8)
fcols = ["omit", "duplicate", "corrupt", "disconnect"]
fhead = ["Omitted record\n(caught by: gap in seq)", "Duplicated record\n(caught by: seq seen before)",
         "Corrupted after the CRC\n(caught by: CRC-16)", "Link pulled for 3 s\n(caught by: timeout, then recovery)"]
xs_ = [0.0, 0.2, 0.39, 0.58, 0.77]
for x, h in zip(xs_[1:], fhead):
    ax.text(x, 0.98, h, fontweight="bold", va="top", fontsize=9.4, color=INK, linespacing=1.3)
all_ok = True
for i, p in enumerate(PROTOCOLS):
    yy = 0.78 - i * 0.13
    ax.text(0, yy, LABEL[p], va="center", fontsize=10, color=INK)
    for x, f in zip(xs_[1:], fcols):
        t, ok = cell(p, f)
        all_ok &= ok
        ax.text(x, yy, ("✓ " if ok else "✗ ") + t, va="center", fontsize=9.3, color=INK, linespacing=1.25)
    ax.plot([0, 0.99], [yy - 0.065, yy - 0.065], color=GRID, lw=0.7)
note(f"faults: every injected fault caught on every protocol = {all_ok}")
save(fig, "07_faults_caught.png")

# ---------------------------------------------------------------- 08 QoS 0 vs QoS 1
conds = sorted({(int(r["payload_bytes"]), int(r["rate_requested"])) for r in normal}, key=lambda c: (c[1], c[0]))
fig, ax = plt.subplots(figsize=(10, 4.8))
fig.subplots_adjust(top=0.8)
q = {p: [] for p in ("mqtt0", "mqtt1")}
for p in q:
    for c in conds:
        rs = [r for r in normal if r["protocol"] == p and (int(r["payload_bytes"]), int(r["rate_requested"])) == c]
        q[p].append((statistics.mean(float(r["rtt_median_ms"]) for r in rs),
                     statistics.mean(float(r["rtt_p95_ms"]) for r in rs)))
title(fig, "MQTT QoS 0 or QoS 1? QoS 1 costs a few milliseconds and buys a delivery guarantee",
      f"Both delivered {answers['mqtt0'][1]:,} / {answers['mqtt0'][0]:,} and {answers['mqtt1'][1]:,} / "
      f"{answers['mqtt1'][0]:,} on our quiet network. Dot = median, line up to the 95th percentile (mean of 3 runs).")
for k, p in enumerate(q):
    off = -0.12 if k == 0 else 0.12
    for j, (md, hi) in enumerate(q[p]):
        ax.plot([j + off, j + off], [md, hi], color=COLOR[p], lw=2.5, solid_capstyle="round")
        ax.plot(j + off, md, "o", color=COLOR[p], ms=8, mec="white", mew=1.5, label=LABEL[p] if j == 0 else None)
        worst = max((r for r in normal if r["protocol"] == p and
                     (int(r["payload_bytes"]), int(r["rate_requested"])) == conds[j]),
                    key=lambda r: float(r["rtt_p95_ms"]))
        if hi > 100:   # a mean pulled up by one disturbed run: say so on the chart
            ax.text(j + off + 0.06, hi, f"one of the 3 runs\nhad a burst: its 95 %\nwithin {float(worst['rtt_p95_ms']):.0f} ms",
                    va="top", fontsize=8.6, color=INK)
            note(f"{LABEL[p]} {conds[j]}: run p95s " + ", ".join(
                r["rtt_p95_ms"] for r in normal if r["protocol"] == p
                and (int(r["payload_bytes"]), int(r["rate_requested"])) == conds[j]))
ax.set_xticks(range(len(conds)))
ax.set_xticklabels([f"{s} B\n{r} msg/s" for s, r in conds])
ax.set_ylabel("round-trip time (ms)")
ax.legend(frameon=False, loc="upper left")
for p in q:
    note(f"{LABEL[p]} per condition (median, p95): " +
         "; ".join(f"{s}B {r}/s {md:.1f}, {hi:.1f}" for (s, r), (md, hi) in zip(conds, q[p])))
save(fig, "08_qos0_vs_qos1.png")

# ---------------------------------------------------------------- 09 TCP_NODELAY (Nagle) before and after
before = {(r["protocol"], r["rate_requested"]): float(r["rtt_median_ms"])
          for r in csv.DictReader(open(ROOT / "evidence" / "bench_before_nodelay" / "summary.csv", newline=""))
          if r["fault"] == "none" and r["payload_bytes"] == "16"}
after = {rate: statistics.mean(float(r["rtt_median_ms"]) for r in normal if r["protocol"] == "mqtt1"
                               and r["payload_bytes"] == "16" and r["rate_requested"] == rate) for rate in ("10", "50")}
fig, ax = plt.subplots(figsize=(8, 4.4))
fig.subplots_adjust(top=0.78)
gain = [before[("mqtt1", r)] / after[r] for r in ("10", "50")]
title(fig, f"Turning off Nagle's algorithm (TCP_NODELAY) made MQTT {min(gain):.1f}–{max(gain):.1f}× faster",
      "MQTT QoS 1, 16-byte payload, median round trip. Before: the one run per rate recorded before the change\n"
      "(evidence/bench_before_nodelay). After: mean of the 3 final runs.")
for j, rate in enumerate(("10", "50")):
    b, a = before[("mqtt1", rate)], after[rate]
    ax.bar(j - 0.18, b, width=0.34, color="#bbbbbb", label="before" if j == 0 else None)
    ax.bar(j + 0.18, a, width=0.34, color=COLOR["mqtt1"], label="after (TCP_NODELAY)" if j == 0 else None)
    ax.text(j - 0.18, b + 2, f"{b:.1f} ms", ha="center", color=INK)
    ax.text(j + 0.18, a + 2, f"{a:.1f} ms", ha="center", color=INK)
    note(f"Nagle MQTT QoS 1 16B {rate}/s: before {b:.1f} ms, after {a:.1f} ms ({b / a:.1f}x)")
ax.set_xticks([0, 1])
ax.set_xticklabels(["10 messages/s", "50 messages/s"])
ax.set_ylabel("median round-trip time (ms)")
ax.legend(frameon=False)
save(fig, "09_nagle_tcp_nodelay.png")

# ---------------------------------------------------------------- 10 the batch continues after every disconnect
def t_of(line):
    return datetime.strptime(line[:12], "%H:%M:%S.%f")


lines = log600.splitlines()
start = next(i for i, l in enumerate(lines) if "BATCH 2 running" in l)
end = next(i for i, l in enumerate(lines) if "BATCH 2 REPORT" in l)
t0 = t_of(lines[start])
made, done, spans, reason = {}, {}, [], None
for l in lines[start:end + 1]:
    m = re.search(r"\[PART (\d+)\] 2-ACCEPTANCE", l)
    if m:
        made.setdefault(int(m.group(1)), (t_of(l) - t0).total_seconds())
    m = re.search(r"\[JOB (\d+)\] 3-COMPLETION", l)
    if m:
        done.setdefault(int(m.group(1)), (t_of(l) - t0).total_seconds())
    if "  FAULT: " in l:
        reason, tf = l.split("FAULT: ")[1].split(". Safe state")[0], (t_of(l) - t0).total_seconds()
    m = re.search(r"RECOVERED after ([\d.]+) s", l)
    if m and reason:
        spans.append((tf, (t_of(l) - t0).total_seconds(), float(m.group(1)), reason))
        reason = None
report = lines[end].split("BATCH 2 REPORT: ")[1]
note(f"600-part batch: made {len(made)}, inspected {len(done)}, faults {len(spans)}: " +
     "; ".join(f"{d:.1f} s {r}" for _, _, d, r in spans) + f" | report: {report}")
fig, ax = plt.subplots(figsize=(11, 5.6))
fig.subplots_adjust(top=0.84, bottom=0.33)
title(fig, "The TA's rule: unplug anything, plug it back, and the batch continues (it is never cancelled)",
      "Real 600-part batch on the boards, 30 Nov (logs/gateway_20261130_135924.log). Grey bands = the gateway "
      "was in Fault (safe state: nothing new started).")
for k, (a, b, d, r) in enumerate(spans, 1):
    ax.axvspan(a, b, color=SHADE, zorder=0)
    ax.text((a + b) / 2, 640, str(k), ha="center", fontweight="bold", color=INK)
for series, p, name in ((made, "serial", "made by ESP32 A"), (done, "mqtt1", "inspected by ESP32 B")):
    ts = sorted(series.values())
    ax.step(ts, range(1, len(ts) + 1), where="post", color=COLOR[p], lw=2)
    ax.text(ts[-1] + 4, len(ts) - (0 if p == "serial" else 30), f"{len(ts)} {name}", va="center", color=INK)
ax.set_xlim(0, max(done.values()) * 1.17)
ax.set_ylim(0, 680)
ax.set_xlabel("seconds since the batch started")
ax.set_ylabel("parts (cumulative)")
key = "\n".join(f"{k}.  {d:.1f} s in Fault: {r}" for k, (_, _, d, r) in enumerate(spans, 1))
fig.text(0.01, 0.2, key + f"\nResult: {report.replace(', ', ',  ')}", va="top", fontsize=8.8, color=INK,
         linespacing=1.5)
save(fig, "10_batch_continues.png")

# ---------------------------------------------------------------- 11 security: where each bad command stops
sec = open(ROOT / "evidence" / "security_tests_2.txt", encoding="utf-8").read()
stages = [
    ("Broker login", "user + password (stored salted SHA-256)", "stop --broker-pass wrong",
     "BROKER REFUSED the login of 'operator'"),
    ("Topic rules (ACL)", "each user may only use its own topics", "viewer tries to send a command",
     "ACL DENIED: user 'viewer' may not publish 'mct431/operator/cmd'"),
    ("Valid message", "JSON, fields, types, cmd_id", "start --malformed", "REJECTED: not valid JSON"),
    ("Known user", "the user named inside the command", "stop --user mallory", "REJECTED: unknown user 'mallory'"),
    ("Signature (HMAC-SHA256)", "only the key holder can sign; any change breaks it", "mode ... --bad-signature",
     "REJECTED: bad signature"),
    ("Fresh (≤ 60 s old)", "a copied old command is refused", "stop --old", "REJECTED: stale or replayed command"),
]
for *_, quote in stages:
    assert quote in sec, quote
assert "OK: production mode" in sec
fig = plt.figure(figsize=(11, 8.2))
title(fig, "Operator commands over MQTT: every check a command must pass, and the real test stopped at each",
      "Real boards, 30 Nov 17:01 (evidence/security_tests_2.txt, capture evidence/captures/mqtt_unauthorised.pcapng).")
ax = fig.add_axes([0, 0, 1, 0.9])
ax.axis("off")
ax.set_xlim(0, 11)
ax.set_ylim(-0.2, 8)
yy = 7.3
for k, (name, what, test, result) in enumerate(stages, 1):
    ax.add_patch(FancyBboxPatch((0.2, yy - 0.42), 3.6, 0.84, boxstyle="round,pad=0.02,rounding_size=0.12",
                                fc="white", ec=COLOR["mqtt1"], lw=1.8))
    ax.text(2.0, yy + 0.14, f"{k}. {name}", ha="center", va="center", fontweight="bold", color=INK)
    ax.text(2.0, yy - 0.19, what, ha="center", va="center", fontsize=8.6, color=INK2)
    ax.annotate("", xy=(4.6, yy), xytext=(3.85, yy), arrowprops=dict(arrowstyle="-|>", color=INK2, lw=1.3))
    ax.text(4.75, yy + 0.16, f"test: {test}", va="center", fontsize=9, color=INK2)
    ax.text(4.75, yy - 0.17, f"✗ {result}", va="center", fontsize=9.3, color=INK, fontweight="bold")
    ax.annotate("", xy=(2.0, yy - 0.72), xytext=(2.0, yy - 0.44),
                arrowprops=dict(arrowstyle="-|>", color=INK2, lw=1.3))
    yy -= 1.15
ax.add_patch(FancyBboxPatch((0.2, yy - 0.42), 3.6, 0.84, boxstyle="round,pad=0.02,rounding_size=0.12",
                            fc=PICK, ec=COLOR["serial"], lw=1.8))
ax.text(2.0, yy + 0.12, "Command carried out", ha="center", va="center", fontweight="bold", color=INK)
ax.text(2.0, yy - 0.2, "and the gateway replies", ha="center", va="center", fontsize=8.6, color=INK2)
ax.text(4.75, yy, "✓ correct, signed command: OK: production mode", va="center", fontsize=9.3, color=INK,
        fontweight="bold")
save(fig, "11_command_security_checks.png")

# ---------------------------------------------------------------- 12 the operator link: all five allowed options
GAP_MS = 500    # the gateway pushes the status to the page twice a second (gateway.py, monitor_task)
slowest = max(stat[p]["p95"] for p in ("tcp", "udp", "mqtt0", "mqtt1"))
assert slowest < GAP_MS / 5       # the figure says speed does not decide this link
note(f"operator link: slowest p95 of TCP/UDP/MQTT on the hotspot {slowest:.1f} ms = {100 * slowest / GAP_MS:.0f} % of the "
     f"{GAP_MS} ms between two status updates")
options = ["HTTP", "WebSocket", "MQTT", "Raw TCP", "Raw UDP"]
matrix = [
    ("WHAT THE OPERATOR LINK NEEDS (design)",),
    ("Opens in a web browser,\nnothing to install", "✓", "✓", "✗ needs a client\nprogram", "✗ needs our own\nprogram",
     "✗ needs our own\nprogram"),
    ("Every command gets\nits own answer", "✓ built in:\nrequest → answer", "– we would match\nthe answers", "✓ our reply topic\n+ cmd_id",
     "✗ we would\nwrite it", "✗ we would\nwrite it"),
    ("Live status without asking", "✗ page must\nkeep asking", "✓ pushed\nevery 0.5 s", "✓ published\nevery 1 s", "✓ possible", "✓ possible"),
    ("A lost packet is sent again", "✓ (runs on TCP)", "✓ (runs on TCP)", "✓ (runs on TCP)\n+ PUBACK at QoS 1", "✓", "✗ lost for good"),
    ("Login and per-user rules", "– not on\nour page", "– not on\nour page", "✓ login, topic rules,\nsignature", "✗ we would\nwrite them",
     "✗ we would\nwrite them"),
    ("Works while the broker is down", "✓", "✓", "✗", "✓", "✓"),
    ("MEASURED (same hotspot, but gateway ↔ ESP32 B, not the operator PC)",),
    ("95 % of round trips within", "not measured", "not measured", f"{stat['mqtt0']['p95']:.1f} ms (QoS 0)\n{stat['mqtt1']['p95']:.1f} ms (QoS 1)",
     f"{stat['tcp']['p95']:.1f} ms", f"{stat['udp']['p95']:.1f} ms"),
    ("OUR CHOICE",),
    ("We use it for", "commands from\nthe web page", "live status on\nthe web page", "signed commands,\nshared status", "not used", "not used"),
]
fig = plt.figure(figsize=(14, 7.6))
title(fig, "Gateway ↔ operator PC: the five allowed options, and why we use three of them",
      f"Speed does not decide here: even the slowest one we measured ({slowest:.0f} ms) is about a tenth of the {GAP_MS} ms "
      "between two status updates. What each job needs decides.")
ax = sheet(fig, 0.9)
xc = [0.0, 0.2, 0.36, 0.52, 0.69, 0.85]
for x in xc[1:4]:
    ax.add_patch(FancyBboxPatch((x - 0.008, 0.08), 0.142, 0.905, boxstyle="round,pad=0.003", fc=PICK, ec="none"))
for x, h in zip(xc[1:], options):
    ax.text(x, 0.97, h, fontweight="bold", va="top", color=INK, fontsize=11)
yy = 0.9
for row in matrix:
    if len(row) == 1:
        ax.text(0, yy, row[0], fontweight="bold", color=INK2, fontsize=9, va="top")
        yy -= 0.05
        continue
    last = row[0] == "We use it for"
    for x, t in zip(xc, row):
        ax.text(x, yy, t, va="top", fontsize=9.6, color=INK, linespacing=1.3, fontweight="bold" if last else "normal")
    yy -= 0.09 if "\n" in "".join(row) else 0.058
    if not last:
        ax.plot([0, 0.99], [yy + 0.016, yy + 0.016], color=GRID, lw=0.7)
save(fig, "12_operator_link_options.png")

(OUT.parent / "numbers_used.txt").write_text("\n".join(NUMBERS) + "\n", encoding="utf-8")
print(f"wrote {len(list(OUT.glob('*.png')))} figures to {OUT}")
