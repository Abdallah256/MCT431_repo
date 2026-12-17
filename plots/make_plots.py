"""
Milestone 1 comparison plots, measured from the real runs with both ESP32 boards (logs/ of 26 Oct 2026).

    .venv\\Scripts\\pip install matplotlib        (once)
    .venv\\Scripts\\python plots\\make_plots.py

Writes three PNG files next to this script and prints the numbers used in RESULTS.md:
  1. queue_two_cases.png   queue length over time in the two speed cases (requirement V)
  2. time_in_system.png    time each part spent in the system, the same two batches
  3. delivery_rtt.png      delivery round trip (send -> RCVD) on USB serial vs Wi-Fi TCP
Every time is measured on one device, the gateway, from its own log timestamps (1 ms resolution).
"""
import csv
import os
import re
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(os.path.dirname(HERE), "logs")
RUN = "20261026_140410"                       # both real boards: batch 1 = production faster, batch 2 = inspection faster
REAL_A = ["20261026_140410", "20261026_140840", "20261026_144302", "20261026_151631"]          # ESP32 A on COM11
REAL_B = ["20261026_135734", "20261026_140410", "20261026_140840", "20261026_144302", "20261026_151631"]

# reference palette (dataviz skill): categorical slots 1 and 2, light surface, text tokens
BLUE, ORANGE = "#2a78d6", "#eb6834"
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
plt.rcParams.update({"font.family": "Segoe UI", "font.size": 10.5, "axes.edgecolor": GRID, "axes.labelcolor": INK2,
                     "xtick.color": INK2, "ytick.color": INK2, "axes.titlecolor": INK, "figure.facecolor": SURFACE,
                     "axes.facecolor": SURFACE, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True})


def seconds(stamp):
    h, m, s = stamp.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def lines(run):
    for line in open(os.path.join(LOGS, f"gateway_{run}.log"), encoding="utf-8"):
        if len(line) > 14 and line[2] == ":":
            yield seconds(line[:12]), line[14:].rstrip("\n")


def queue_trace(run, batch):
    """(times since batch start in s, queue length) for one batch, rebuilt from the gateway log."""
    t0 = t_end = None
    pts, q, sent = [], 0, set()
    for t, text in lines(run):
        if text.startswith(f"BATCH {batch} running"):
            t0, pts = t, [(0.0, 0)]
        elif t0 is not None and t_end is None:
            m = re.match(r"\[PART \d+\] 2-ACCEPTANCE: queued \((\d+)/(\d+)\)", text)
            j = re.match(r"TCP TX 'JOB (\d+)'", text)
            if m:
                q = int(m.group(1))
                pts.append((t - t0, q))
            elif j and j.group(1) not in sent:            # first send of a job = the part leaves the queue
                sent.add(j.group(1))
                q -= 1
                pts.append((t - t0, q))
            elif text.startswith(f"BATCH {batch} REPORT"):
                t_end = t - t0
                pts.append((t_end, q))
    return pts


def pauses(run, batch):
    """(start, end) in s since the batch started, for every Pause ... Resume inside the batch."""
    t0, spans, start = None, [], None
    for t, text in lines(run):
        if text.startswith(f"BATCH {batch} running"):
            t0 = t
        elif t0 is not None:
            if text.endswith("3-COMPLETION: paused"):
                start = t - t0
            elif text.endswith("3-COMPLETION: running again") and start is not None:
                spans.append((start, t - t0))
                start = None
            elif text.startswith(f"BATCH {batch} REPORT"):
                break
    return spans


def round_trips(run, kinds, tx_pattern):
    """Milliseconds from the first send of a command/job to its RCVD (1-DELIVERY); retried ids are left out."""
    sent, delivered, retried = {}, {}, set()
    for t, text in lines(run):
        m = re.match(tx_pattern, text)
        if m and m.group(1) not in sent:
            sent[m.group(1)] = t
        d = re.match(rf"\[(?:{kinds}) (\d+)[^\]]*\] 1-DELIVERY", text)
        if d and d.group(1) not in delivered:
            delivered[d.group(1)] = t
        r = re.match(rf"\[(?:{kinds}) (\d+)[^\]]*\] (retry|timeout)", text)
        if r:
            retried.add(r.group(1))
    return [(delivered[i] - sent[i]) * 1000 for i in sent if i in delivered and i not in retried]


def describe(name, ms):
    ms = sorted(ms)
    p95 = ms[min(len(ms) - 1, round(0.95 * (len(ms) - 1)))]
    print(f"{name:12} n={len(ms):4}  mean={statistics.mean(ms):6.1f} ms  median={statistics.median(ms):6.1f} ms  "
          f"p95={p95:6.1f} ms  stdev={statistics.pstdev(ms):6.1f} ms  min={ms[0]:5.1f}  max={ms[-1]:7.1f} ms")
    return p95


# ---- 1. queue length over time, the two speed cases
cases = [(1, BLUE, "Production faster than inspection", "cycle 300 ms, inspection 800 ms"),
         (2, ORANGE, "Inspection faster than production", "cycle 400 ms, inspection 150 ms")]
fig, axes = plt.subplots(1, 2, figsize=(10, 3.6), sharey=True)
for ax, (batch, color, title, values) in zip(axes, cases):
    pts = queue_trace(RUN, batch)
    for a, b in pauses(RUN, batch):                        # the operator paused this batch: shade it
        ax.axvspan(a, b, color=GRID, alpha=0.7, linewidth=0)
        ax.text((a + b) / 2, 2.0, "paused", ha="center", va="center", color=INK2, fontsize=9.5)
    ax.step([p[0] for p in pts], [p[1] for p in pts], where="post", color=color, linewidth=2)
    ax.axhline(3, color=INK2, linewidth=1, linestyle=(0, (4, 3)))
    ax.text(pts[-1][0], 3.08, "capacity 3", ha="right", va="bottom", color=INK2, fontsize=9.5)
    ax.set_title(f"{title}\n{values}", loc="left", fontsize=10.5, color=INK)
    ax.set_xlabel("time since the batch started (s)")
    ax.set_ylim(0, 3.6)
    ax.set_yticks([0, 1, 2, 3])
    print(f"queue, batch {batch}: max {max(p[1] for p in pts)}, batch took {pts[-1][0]:.1f} s")
axes[0].set_ylabel("parts waiting in the queue")
fig.suptitle("The queue fills and stays at capacity only when production outpaces inspection",
             x=0.01, ha="left", fontsize=12.5, fontweight="bold", color=INK)
fig.tight_layout()
fig.savefig(os.path.join(HERE, "queue_two_cases.png"), dpi=160)

# ---- 2. time in system per part, same two batches
rows = list(csv.DictReader(open(os.path.join(LOGS, f"parts_{RUN}.csv"), encoding="utf-8")))
fig, ax = plt.subplots(figsize=(10, 3.8))
for batch, color, title, values in cases:
    ms = [int(r["time_in_system_ms"]) for r in rows if r["batch"] == str(batch)]
    x = list(range(1, len(ms) + 1))
    ax.plot(x, ms, color=color, linewidth=2, marker="o", markersize=6, markeredgecolor=SURFACE, markeredgewidth=1.5)
    ax.text(x[-1] + 0.2, ms[-1], f"{title.lower()}\n({values})", va="center", color=INK2, fontsize=9.5)
    print(f"time in system, batch {batch}: first {ms[0]} ms, last {ms[-1]} ms, max {max(ms)} ms, mean {statistics.mean(ms):.0f} ms")
ax.set_xlim(0.5, 14.5)
ax.set_xticks(range(1, 11))
ax.set_ylim(0, 3700)
ax.set_xlabel("part number within the batch")
ax.set_ylabel("time in system (ms)\nqueued until verdict")
ax.set_title("Parts wait up to 3.3 s when production is faster, under 0.5 s when inspection is faster",
             loc="left", fontsize=12.5, fontweight="bold", color=INK)
fig.tight_layout()
fig.savefig(os.path.join(HERE, "time_in_system.png"), dpi=160)

# ---- 3. delivery round trip, USB serial vs Wi-Fi TCP
serial = [ms for run in REAL_A for ms in round_trips(run, "START|PAUSE|RESUME|STOP",
                                                       r"SERIAL TX seq=\d+ '(?:START|PAUSE|RESUME|STOP) (\d+)")]
tcp = [ms for run in REAL_B for ms in round_trips(run, "JOB|CONFIG", r"TCP TX '(?:JOB|CONFIG) (\d+)")]
p95s = [describe("USB serial", serial), describe("Wi-Fi TCP", tcp)]
fig, ax = plt.subplots(figsize=(10, 3.6))
for i, (data, color, name) in enumerate([(serial, BLUE, "USB serial (ESP32 A)"), (tcp, ORANGE, "Wi-Fi TCP (ESP32 B)")]):
    y = len([0, 1]) - 1 - i
    bp = ax.boxplot([data], positions=[y], orientation="horizontal", widths=0.45, whis=(5, 95), showfliers=False, patch_artist=True,
                    medianprops={"color": INK, "linewidth": 2}, whiskerprops={"color": color, "linewidth": 1.5},
                    capprops={"color": color, "linewidth": 1.5},
                    boxprops={"facecolor": color, "alpha": 0.25, "edgecolor": color, "linewidth": 1.5})
    jitter = [((k * 37) % 100) / 100 * 0.5 - 0.25 for k in range(len(data))]
    ax.scatter(data, [y + j for j in jitter], s=10, color=color, alpha=0.55, linewidths=0, zorder=3)
    med = statistics.median(data)
    ax.text(1.0, y + 0.33, f"{name}:  median {med:.0f} ms,  95th percentile {p95s[i]:.0f} ms,  n = {len(data)}",
            transform=ax.get_yaxis_transform(), ha="right", va="bottom", color=INK, fontsize=9.5)
ax.set_xscale("log")
ax.set_xticks([1, 2, 5, 10, 20, 50, 100, 200, 500, 1000])
ax.set_xticklabels(["1", "2", "5", "10", "20", "50", "100", "200", "500", "1000"])
ax.set_yticks([])
ax.set_ylim(-0.6, 1.9)
ax.set_xlabel("delivery round trip: gateway sends, until the station's RCVD arrives (ms, log scale)")
ax.set_title("Wi-Fi TCP is usually as fast as USB serial, but 1 round trip in 20 takes over 200 ms",
             loc="left", fontsize=12.5, fontweight="bold", color=INK)
fig.text(0.01, 0.01, "Box = middle half of the samples, whiskers = 5th to 95th percentile, dots = every sample. "
         "Retried messages left out.", color=INK2, fontsize=8.5)
fig.tight_layout(rect=(0, 0.04, 1, 1))
fig.savefig(os.path.join(HERE, "delivery_rtt.png"), dpi=160)
print("saved 3 plots in", HERE)
