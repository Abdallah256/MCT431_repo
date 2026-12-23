"""
MCT431 Milestone 2 - BENCHMARK PLOTS AND TABLES

    .venv\\Scripts\\pip install matplotlib        (once)
    .venv\\Scripts\\python bench_plots.py         (reads bench_results_v15/summary.csv)
    .venv\\Scripts\\python bench_plots.py bench_results_sim               (the simulator's results)
    .venv\\Scripts\\python bench_plots.py --messages 500                  (choose the message count)

Which runs are used (the left-out ones are counted in tables.md):
    * only runs that FINISHED: a run the operator stopped halfway (completed = no) is left out;
    * only runs with one message count: the largest found (normally the matrix's 500), or --messages;
    * for each condition (protocol, payload, rate, repetition, test type) only the LATEST run: running a
      condition again replaces its earlier result instead of being averaged with it.

Writes into bench_results_v15/:
    rtt_by_protocol.png   median RTT (dot) and 95th percentile (whisker) per protocol, payload and rate
    goodput.png           goodput (correct unique payload bytes per second) per protocol and payload
    recovery.png          recovery time after the controlled disconnect, per protocol, payload and rate
    tables.md             the same numbers as tables (normal runs averaged over the repetitions; fault runs per
                          payload and rate). USB serial, the wired link, is reported in its own tables, apart from
                          the Wi-Fi links, as the project description asks
    table_normal.csv, table_faults.csv
Every number comes from the runs in summary.csv; nothing is typed in by hand.
"""
import argparse
import csv
import os
import statistics
import sys

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # numpy's maths library: one thread needs far less memory
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker

TICKS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser(description="Tables and plots from a benchmark summary.csv")
ap.add_argument("folder", nargs="?", default="bench_results_v15", help="results folder (default bench_results_v15)")
ap.add_argument("--messages", type=int, help="use only runs with this many messages (default: the largest found)")
args = ap.parse_args()
OUT = os.path.join(HERE, args.folder)
PROTOCOLS = ["serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus"]
LABEL = {"serial": "USB serial (wired)", "tcp": "TCP", "udp": "UDP", "mqtt0": "MQTT QoS 0", "mqtt1": "MQTT QoS 1",
         "modbus": "Modbus TCP"}
# Okabe-Ito colours: distinguishable with colour-vision deficiency; one fixed colour per protocol
COLOR = {"serial": "#0072B2", "tcp": "#E69F00", "udp": "#009E73", "mqtt0": "#CC79A7", "mqtt1": "#D55E00",
         "modbus": "#56B4E9"}
INK, INK2, GRID = "#111111", "#555555", "#dddddd"
plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
                     "grid.color": GRID, "axes.axisbelow": True, "axes.edgecolor": GRID, "axes.labelcolor": INK2,
                     "xtick.color": INK2, "ytick.color": INK2})

all_rows = list(csv.DictReader(open(os.path.join(OUT, "summary.csv"), newline="")))
finished = [r for r in all_rows if r.get("completed") == "yes" and (r.get("messages_planned") or "").isdigit()]
counts = sorted({int(r["messages_planned"]) for r in finished})
MESSAGES = args.messages or (counts[-1] if counts else None)
latest = {}
for r in finished:     # the file is in time order, so a later run of the same condition replaces an earlier one
    if int(r["messages_planned"]) == MESSAGES:
        latest[(r["protocol"], r["payload_bytes"], r["rate_requested"], r["repetition"], r["fault"])] = r
rows = list(latest.values())
same_count = sum(1 for r in finished if int(r["messages_planned"]) == MESSAGES)
left_out = {"stopped halfway (completed = no)": sum(r.get("completed") == "no" for r in all_rows),
            "from an older version (message count unknown)": sum(r.get("completed") in (None, "", "unknown")
                                                                 for r in all_rows),
            f"with another message count than {MESSAGES}": len(finished) - same_count,
            "replaced by a later run of the same condition": same_count - len(rows)}
left_text = "; ".join(f"{n} {why}" for why, n in left_out.items() if n) or "none"
if not rows:
    sys.exit(f"No finished runs to use in {OUT}/summary.csv ({len(all_rows)} rows; left out: {left_text}).")
num = lambda v: float(v) if v not in ("", None) else None


def mean_of(rs, key):
    vals = [num(r[key]) for r in rs if num(r[key]) is not None]
    return statistics.mean(vals) if vals else None


normal = [r for r in rows if r["fault"] == "none"]
faults = [r for r in rows if r["fault"] != "none"]
sizes = sorted({int(r["payload_bytes"]) for r in normal})
rates = sorted({int(r["rate_requested"]) for r in normal})
protos = [p for p in PROTOCOLS if any(r["protocol"] == p for r in rows)]

# ------------------------------------------------------------------ table of normal runs
table = []
for p in protos:
    for s in sizes:
        for rate in rates:
            rs = [r for r in normal if r["protocol"] == p and int(r["payload_bytes"]) == s and int(r["rate_requested"]) == rate]
            if not rs:
                continue
            table.append({"protocol": p, "payload_bytes": s, "rate_requested": rate, "runs": len(rs),
                          "rate_achieved": mean_of(rs, "rate_achieved"), "success_pct": mean_of(rs, "success_pct"),
                          "rtt_mean_ms": mean_of(rs, "rtt_mean_ms"), "rtt_median_ms": mean_of(rs, "rtt_median_ms"),
                          "rtt_p95_ms": mean_of(rs, "rtt_p95_ms"), "rtt_std_ms": mean_of(rs, "rtt_std_ms"),
                          "jitter_ms": mean_of(rs, "jitter_ms"), "goodput_Bps": mean_of(rs, "goodput_Bps"),
                          "missing": sum(int(r["missing"]) for r in rs), "late": sum(int(r["late"]) for r in rs),
                          "corrupted": sum(int(r["corrupted"]) for r in rs), "duplicate": sum(int(r["duplicate"]) for r in rs),
                          "out_of_order": sum(int(r["out_of_order"]) for r in rs)})
ftable = []
for p in protos:
    for f in ("omit", "duplicate", "corrupt", "disconnect"):
      for s in sorted({int(r["payload_bytes"]) for r in faults}):
        for rate in sorted({int(r["rate_requested"]) for r in faults}):
          rs = [r for r in faults if r["protocol"] == p and r["fault"] == f and int(r["payload_bytes"]) == s
                and int(r["rate_requested"]) == rate]
          if not rs:
            continue
          ftable.append({"protocol": p, "fault": f, "payload_bytes": s, "rate_requested": rate, "runs": len(rs), "sent": sum(int(r["sent"]) for r in rs),
                       "valid": sum(int(r["valid_responses"]) for r in rs), "omitted": sum(int(r["omitted"]) for r in rs),
                       "gaps_detected": sum(int(r["gaps_detected"]) for r in rs),
                       "duplicate": sum(int(r["duplicate"]) for r in rs), "corrupted": sum(int(r["corrupted"]) for r in rs),
                       "missing": sum(int(r["missing"]) for r in rs), "recovery_s": mean_of(rs, "recovery_s")})


LINKS = (("wired link: USB serial (ESP32 A to the gateway over the USB cable)", True),
         ("Wi-Fi links (ESP32 B to the gateway over the laptop's 2.4 GHz hotspot)", False))


def fmt(v, d=2):
    return "-" if v is None else (f"{v:.{d}f}" if isinstance(v, float) else str(v))


for name, data in (("table_normal.csv", table), ("table_faults.csv", ftable)):
    if data:
        with open(os.path.join(OUT, name), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(data[0]))
            w.writeheader()
            w.writerows({k: (round(v, 3) if isinstance(v, float) else v) for k, v in d.items()} for d in data)

with open(os.path.join(OUT, "tables.md"), "w") as f:
    f.write(f"Runs used: {len(rows)} of the {len(all_rows)} in summary.csv, each with {MESSAGES} messages. "
            f"Left out: {left_text}.\n\n")
    for link, wired in LINKS:
      f.write(f"## Normal runs, {link} (averaged over the repetitions)\n\n| Protocol | Payload (B) | Rate req. (msg/s) | Rate achieved "
            "(msg/s) | Runs | Success (%) | RTT mean (ms) | RTT median (ms) | RTT p95 (ms) | RTT std (ms) | Jitter (ms) | "
            "Goodput (B/s) | Missing | Late | Corrupted | Duplicate | Out of order |\n" + "|---" * 17 + "|\n")
      for t in [t for t in table if (t["protocol"] == "serial") == wired]:
        f.write(f"| {LABEL[t['protocol']]} | {t['payload_bytes']} | {t['rate_requested']} | {fmt(t['rate_achieved'])} | "
                f"{t['runs']} | {fmt(t['success_pct'], 1)} | {fmt(t['rtt_mean_ms'])} | {fmt(t['rtt_median_ms'])} | "
                f"{fmt(t['rtt_p95_ms'])} | {fmt(t['rtt_std_ms'])} | {fmt(t['jitter_ms'])} | {fmt(t['goodput_Bps'], 0)} | "
                f"{t['missing']} | {t['late']} | {t['corrupted']} | {t['duplicate']} | {t['out_of_order']} |\n")
      f.write("\n")
    for link, wired in LINKS:
      f.write(f"## Controlled fault runs, {link} (totals over the repetitions)\n\n| Protocol | Fault | Payload (B) | "
            "Rate req. (msg/s) | Runs | Sent | Valid | Omitted | Gaps detected | Duplicates detected | Corrupted detected | "
            "Missing | Recovery (s) |\n" + "|---" * 13 + "|\n")
      for t in [t for t in ftable if (t["protocol"] == "serial") == wired]:
        f.write(f"| {LABEL[t['protocol']]} | {t['fault']} | {t['payload_bytes']} | {t['rate_requested']} | {t['runs']} | "
                f"{t['sent']} | {t['valid']} | {t['omitted']} | "
                f"{t['gaps_detected']} | {t['duplicate']} | {t['corrupted']} | {t['missing']} | {fmt(t['recovery_s'], 3)} |\n")
      f.write("\n")

# ------------------------------------------------------------------ plot 1: RTT per protocol
if table:
    fig, axes = plt.subplots(1, len(rates), figsize=(5.2 * len(rates), 4.2), sharey=True, squeeze=False)
    for ax, rate in zip(axes[0], rates):
        width = 0.8 / len(protos)
        for i, p in enumerate(protos):
            pts = [t for t in table if t["protocol"] == p and t["rate_requested"] == rate]
            xs = [sizes.index(t["payload_bytes"]) - 0.4 + width * (i + 0.5) for t in pts]
            med = [t["rtt_median_ms"] for t in pts]
            p95 = [t["rtt_p95_ms"] for t in pts]
            ax.vlines(xs, med, p95, color=COLOR[p], linewidth=1.5)
            ax.plot(xs, med, "o", color=COLOR[p], markersize=6, markeredgecolor="white", label=LABEL[p])
        ax.set_xticks(range(len(sizes)))
        ax.set_xticklabels([f"{s} B" for s in sizes])
        ax.set_yscale("log")
        ax.yaxis.set_major_locator(matplotlib.ticker.FixedLocator(TICKS))
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
        ax.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
        ax.set_title(f"{rate} messages/s requested", loc="left", color=INK)
        ax.set_xlabel("payload size (bytes, excluding the 8-byte header)")
    axes[0][0].set_ylabel("round-trip time (ms, log scale)\ndot = median, line up to the 95th percentile")
    axes[0][-1].legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(1.0, 1.0))
    fig.suptitle("Round-trip time per protocol (USB serial = wired cable; the others share the Wi-Fi)", x=0.01, ha="left", fontweight="bold", color=INK)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "rtt_by_protocol.png"), dpi=160)

# ------------------------------------------------------------------ plot 2: goodput
if table:
    fig, axes = plt.subplots(1, len(rates), figsize=(5.2 * len(rates), 4.0), squeeze=False)
    for ax, rate in zip(axes[0], rates):
        width = 0.8 / len(protos)
        for i, p in enumerate(protos):
            pts = [t for t in table if t["protocol"] == p and t["rate_requested"] == rate]
            xs = [sizes.index(t["payload_bytes"]) - 0.4 + width * (i + 0.5) for t in pts]
            ax.bar(xs, [t["goodput_Bps"] for t in pts], width=width * 0.85, color=COLOR[p], label=LABEL[p])
        for j, s in enumerate(sizes):                     # the offered load: what 100 % delivery would give
            ax.hlines(s * rate, j - 0.45, j + 0.45, color=INK2, linewidth=1, linestyles=(0, (4, 3)))
        ax.set_xticks(range(len(sizes)))
        ax.set_xticklabels([f"{s} B" for s in sizes])
        ax.set_title(f"{rate} messages/s requested (dashed = offered load)", loc="left", color=INK)
        ax.set_xlabel("payload size (bytes)")
        ax.set_ylabel("goodput (bytes/s)")
    axes[0][-1].legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(1.0, 1.0))
    fig.suptitle("Goodput: correct, unique payload bytes delivered per second", x=0.01, ha="left", fontweight="bold",
                 color=INK)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "goodput.png"), dpi=160)

# ------------------------------------------------------------------ plot 3: recovery time
rec = [t for t in ftable if t["fault"] == "disconnect" and t["recovery_s"] is not None]
if rec:
    rsizes, rrates = sorted({t["payload_bytes"] for t in rec}), sorted({t["rate_requested"] for t in rec})
    rprotos = [p for p in protos if any(t["protocol"] == p for t in rec)]
    fig, axes = plt.subplots(1, len(rrates), figsize=(5.2 * len(rrates), 4.0), sharey=True, squeeze=False)
    for ax, rate in zip(axes[0], rrates):
        width = 0.8 / len(rprotos)
        for i, p in enumerate(rprotos):
            pts = [t for t in rec if t["protocol"] == p and t["rate_requested"] == rate]
            xs = [rsizes.index(t["payload_bytes"]) - 0.4 + width * (i + 0.5) for t in pts]
            ax.bar(xs, [t["recovery_s"] for t in pts], width=width * 0.85, color=COLOR[p], label=LABEL[p])
        ax.axhline(3.0, color=INK2, linewidth=1, linestyle=(0, (4, 3)))
        ax.set_xticks(range(len(rsizes)))
        ax.set_xticklabels([f"{s} B" for s in rsizes])
        ax.set_title(f"{rate} messages/s requested", loc="left", color=INK)
        ax.set_xlabel("payload size (bytes)\ndashed line = the 3 s interruption")
    axes[0][0].set_ylabel("recovery time (s)\nfrom the interruption to the first valid answer")
    axes[0][-1].legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(1.0, 1.0))
    fig.suptitle("Recovery after a controlled disconnect", x=0.01, ha="left",
                 fontweight="bold", color=INK)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "recovery.png"), dpi=160)

print(f"{len(rows)} of {len(all_rows)} runs used ({MESSAGES} messages each; left out: {left_text}); "
      f"wrote tables.md, table_normal.csv, table_faults.csv and the plots in {OUT}")
