# ================================================================================================================
# make_plots_commented.py: a copy of plots/make_plots.py with an explanation of the whole file, of every block and
# of every line. The CODE is exactly the same as in make_plots.py; only comment lines were added. Run the real one
# (.venv\Scripts\python plots\make_plots.py): it finds logs\ from its own place in plots\ and saves the PNGs
# there.
#
# PART 1: THE SCRIPT IN GENERAL
# -----------------------------
# It draws the three Milestone 1 plots from the saved evidence in logs\, so every number in RESULTS.md can be
# recomputed by anyone. Nothing is typed in by hand: everything comes from the gateway's log lines and CSV.
#   1. queue_two_cases.png: the queue length over time in run 14:04:10. Batch 1: production faster than
#      inspection, so the queue fills to its capacity and A is blocked. Batch 2: inspection faster than
#      production, so the queue stays near 0. The queue length is rebuilt from the log: it goes up 1 at every
#      "queued" line and down 1 at the first "JOB" sent to B.
#   2. time_in_system.png: for the same two batches, how long each part spent in the system (the CSV column
#      time_in_system_ms).
#   3. delivery_rtt.png: the delivery round trip of each link. That is the time from the gateway sending a
#      command until the station's RCVD arrives: USB serial (commands to ESP32 A) against Wi-Fi TCP (JOB/CONFIG
#      to ESP32 B), from all runs with the real boards. Commands that were retried are left out, because then
#      it is unclear which send the RCVD answers.
# All times come from ONE clock, the gateway's (1 ms resolution), so no clocks need to be synchronised.
#
# Tools used:
#   * matplotlib, the usual Python plotting library (pip install matplotlib). A "figure" is the whole image;
#     an "axes" (ax) is one plot inside it. ax.plot() draws lines, ax.step() steps, ax.scatter() dots,
#     ax.boxplot() box plots, ax.text() text; fig.savefig() writes the PNG.
#   * re, "regular expressions": patterns that find and cut out parts of a text. \d+ = one or more digits,
#     ( ) = a part to keep (a "group"), \[ = a real [ character. r"..." is a raw string: \ is kept as it is.
#   * A function with "yield" is a generator: it hands out its results one at a time, inside a for loop.
#
# PART 2: THE BLOCKS, IN FILE ORDER
# ---------------------------------
#   Block 0  Description        how to run it, what it writes (the docstring)
#   Block 1  Imports, runs, style   which logs to use; colours and fonts for all plots
#   Block 2  Reading the logs   seconds(), lines(), queue_trace(), pauses(), round_trips(), describe()
#   Block 3  Plot 1             queue length over time, two speed cases side by side
#   Block 4  Plot 2             time in system per part
#   Block 5  Plot 3             delivery round trip, USB serial against Wi-Fi TCP
#
# PART 3 is the code: every block starts with a box, and every line has a comment just above it.
# ================================================================================================================

# ================================================================================================================
# BLOCK 0 - DESCRIPTION
# The docstring (\\ inside it stands for one backslash).
# ================================================================================================================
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
# ================================================================================================================
# BLOCK 1 - IMPORTS, WHICH RUNS, AND THE STYLE
# ================================================================================================================
# csv: read the parts CSV file.
import csv
# os: file paths.
import os
# re: regular expressions, to find values inside log lines.
import re
# statistics: mean, median, standard deviation.
import statistics

# matplotlib: the plotting library.
import matplotlib
# "Agg" = draw into image files only, never open a window. It must be chosen before pyplot is imported.
matplotlib.use("Agg")
# pyplot, the usual part of matplotlib, under the short name plt.
import matplotlib.pyplot as plt

# HERE = this script's folder (plots\).
HERE = os.path.dirname(os.path.abspath(__file__))
# LOGS = the logs\ folder next to plots\ (dirname(HERE) = the project folder).
LOGS = os.path.join(os.path.dirname(HERE), "logs")
# The run used for plots 1 and 2 (both real boards).
RUN = "20261026_140410"                       # both real boards: batch 1 = production faster, batch 2 = inspection faster
# The runs with the real ESP32 A on COM11: their serial round trips go into plot 3. (Run 135734 used the
# simulator's A, so it is left out here.)
REAL_A = ["20261026_140410", "20261026_140840", "20261026_144302", "20261026_151631"]          # ESP32 A on COM11
# The runs with the real ESP32 B over Wi-Fi: their TCP round trips go into plot 3.
REAL_B = ["20261026_135734", "20261026_140410", "20261026_140840", "20261026_144302", "20261026_151631"]

# reference palette (dataviz skill): categorical slots 1 and 2, light surface, text tokens
# The two series colours: blue for the first case or link, orange for the second.
BLUE, ORANGE = "#2a78d6", "#eb6834"
# The background, text, secondary text and grid colours.
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
# rcParams = matplotlib's default settings for every plot drawn afterwards: font and size, frame and label
# colours...
plt.rcParams.update({"font.family": "Segoe UI", "font.size": 10.5, "axes.edgecolor": GRID, "axes.labelcolor": INK2,
                     # ...tick colours, title colour, figure background...
                     "xtick.color": INK2, "ytick.color": INK2, "axes.titlecolor": INK, "figure.facecolor": SURFACE,
                     # ...plot background, no frame line at the top and right...
                     "axes.facecolor": SURFACE, "axes.spines.top": False, "axes.spines.right": False,
                     # ...a light grid, drawn behind the data.
                     "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True})


# ================================================================================================================
# BLOCK 2 - READING THE LOGS
# ================================================================================================================
# Turn a log time "14:04:12.600" into seconds since midnight (50652.6), so times can be subtracted.
def seconds(stamp):
    # split(":") gives the three pieces: hours, minutes, seconds.
    h, m, s = stamp.split(":")
    # Hours x 3600 + minutes x 60 + seconds (with milliseconds).
    return int(h) * 3600 + int(m) * 60 + float(s)


# Go through a run's gateway log and hand out (time in seconds, the rest of the line), one line at a time.
def lines(run):
    # Open the log file of that run and read it line by line.
    for line in open(os.path.join(LOGS, f"gateway_{run}.log"), encoding="utf-8"):
        # Only lines that start with a time (character 2 is the ":" of "14:04")...
        if len(line) > 14 and line[2] == ":":
            # ...yield = hand out one result: the time (the first 12 characters) and the text after the time (from
            # character 14), without the line break.
            yield seconds(line[:12]), line[14:].rstrip("\n")


# Rebuild the queue length over time for one batch of one run.
def queue_trace(run, batch):
    # Its docstring.
    """(times since batch start in s, queue length) for one batch, rebuilt from the gateway log."""
    # t0 = when the batch started, t_end = when it ended; both unknown (None) at first.
    t0 = t_end = None
    # pts = the points (time, queue length); q = the current queue length; sent = jobs already sent once.
    pts, q, sent = [], 0, set()
    # For every log line:
    for t, text in lines(run):
        # "BATCH 1 running..." = the batch starts:
        if text.startswith(f"BATCH {batch} running"):
            # remember the start time; the first point is (0 s, empty queue).
            t0, pts = t, [(0.0, 0)]
        # Inside the batch (started, not ended yet):
        elif t0 is not None and t_end is None:
            # Is it a "queued (2/3)" line? Group 1 = the queue length after queuing, group 2 = the capacity.
            m = re.match(r"\[PART \d+\] 2-ACCEPTANCE: queued \((\d+)/(\d+)\)", text)
            # Is it a "TCP TX 'JOB 25'" line? Group 1 = the part id.
            j = re.match(r"TCP TX 'JOB (\d+)'", text)
            # A part was queued:
            if m:
                # the queue length is the number written in the log...
                q = int(m.group(1))
                # ...add a point.
                pts.append((t - t0, q))
            # The FIRST send of a JOB means the part left the queue (later sends of the same id are retries).
            elif j and j.group(1) not in sent:            # first send of a job = the part leaves the queue
                # Remember this id was sent...
                sent.add(j.group(1))
                # ...the queue is one shorter...
                q -= 1
                # ...add a point.
                pts.append((t - t0, q))
            # The batch's report = the end of the batch:
            elif text.startswith(f"BATCH {batch} REPORT"):
                # remember when...
                t_end = t - t0
                # ...and add a last point.
                pts.append((t_end, q))
    # Give back the points.
    return pts


# Find the Pause ... Resume periods of one batch (to shade them in plot 1).
def pauses(run, batch):
    # Its docstring.
    """(start, end) in s since the batch started, for every Pause ... Resume inside the batch."""
    # t0 = batch start, spans = the periods found, start = when the current pause began (None = not paused).
    t0, spans, start = None, [], None
    # For every log line:
    for t, text in lines(run):
        # the batch starts:
        if text.startswith(f"BATCH {batch} running"):
            # remember when.
            t0 = t
        # Inside the batch:
        elif t0 is not None:
            # "3-COMPLETION: paused" = a Pause took effect...
            if text.endswith("3-COMPLETION: paused"):
                # ...remember when (seconds since the batch start).
                start = t - t0
            # "3-COMPLETION: running again" = a Resume took effect, after a pause...
            elif text.endswith("3-COMPLETION: running again") and start is not None:
                # ...so one pause period is complete...
                spans.append((start, t - t0))
                # ...and no pause is open any more.
                start = None
            # The batch report: the batch is over...
            elif text.startswith(f"BATCH {batch} REPORT"):
                # ...stop reading.
                break
    # Give back the periods.
    return spans


# Delivery round trips in milliseconds for one run. kinds = which message words count (e.g. "JOB|CONFIG"),
# tx_pattern = the pattern of the log line that records the send.
def round_trips(run, kinds, tx_pattern):
    # Its docstring.
    """Milliseconds from the first send of a command/job to its RCVD (1-DELIVERY); retried ids are left out."""
    # sent = {id: time of the first send}, delivered = {id: time of the first RCVD}, retried = ids sent more than
    # once.
    sent, delivered, retried = {}, {}, set()
    # For every log line:
    for t, text in lines(run):
        # is it a send line? (group 1 = the id)
        m = re.match(tx_pattern, text)
        # The first send of this id...
        if m and m.group(1) not in sent:
            # ...remember its time.
            sent[m.group(1)] = t
        # Is it the gateway's "[JOB 25 ...] 1-DELIVERY" line, written when RCVD arrives? rf"..." is a raw f-string:
        # {kinds} is filled in, (?:A|B) means "A or B" without keeping it as a group.
        d = re.match(rf"\[(?:{kinds}) (\d+)[^\]]*\] 1-DELIVERY", text)
        # The first delivery of this id...
        if d and d.group(1) not in delivered:
            # ...remember its time.
            delivered[d.group(1)] = t
        # Is it a "retry" or "timeout" line for this id?
        r = re.match(rf"\[(?:{kinds}) (\d+)[^\]]*\] (retry|timeout)", text)
        # Then...
        if r:
            # ...leave this id out (we cannot tell which of its sends the RCVD answers).
            retried.add(r.group(1))
    # For every id that was sent, delivered and never retried: (delivery time - send time) x 1000 = milliseconds.
    return [(delivered[i] - sent[i]) * 1000 for i in sent if i in delivered and i not in retried]


# Print the statistics of a list of times, and give back the 95th percentile.
def describe(name, ms):
    # Sort the times from small to large.
    ms = sorted(ms)
    # 95th percentile: the value 95 % of the way along the sorted list (min() keeps the position inside the list).
    p95 = ms[min(len(ms) - 1, round(0.95 * (len(ms) - 1)))]
    # Print the name, the count n, the mean, the median...
    print(f"{name:12} n={len(ms):4}  mean={statistics.mean(ms):6.1f} ms  median={statistics.median(ms):6.1f} ms  "
          # ...the 95th percentile, the standard deviation (pstdev), the smallest and the biggest. {x:6.1f} = 6 wide, 1
          # decimal.
          f"p95={p95:6.1f} ms  stdev={statistics.pstdev(ms):6.1f} ms  min={ms[0]:5.1f}  max={ms[-1]:7.1f} ms")
    # Give back the 95th percentile (plot 3 shows it).
    return p95


# ================================================================================================================
# BLOCK 3 - PLOT 1: QUEUE LENGTH OVER TIME, THE TWO SPEED CASES
# ================================================================================================================
# ---- 1. queue length over time, the two speed cases
# The two cases: (batch number, colour, title, settings). Batch 1: a part every 300 ms, inspection 800 ms...
cases = [(1, BLUE, "Production faster than inspection", "cycle 300 ms, inspection 800 ms"),
         # ...batch 2: a part every 400 ms, inspection 150 ms.
         (2, ORANGE, "Inspection faster than production", "cycle 400 ms, inspection 150 ms")]
# One figure with 1 row of 2 plots side by side, 10 x 3.6 inches; sharey = both use the same vertical scale.
fig, axes = plt.subplots(1, 2, figsize=(10, 3.6), sharey=True)
# zip() pairs each plot (ax) with its case; the case is unpacked into four names.
for ax, (batch, color, title, values) in zip(axes, cases):
    # The queue points of this batch.
    pts = queue_trace(RUN, batch)
    # For each pause in this batch:
    for a, b in pauses(RUN, batch):                        # the operator paused this batch: shade it
        # shade the paused time as a grey vertical band (axvspan = a band across the plot from a to b)...
        ax.axvspan(a, b, color=GRID, alpha=0.7, linewidth=0)
        # ...and write "paused" in its middle.
        ax.text((a + b) / 2, 2.0, "paused", ha="center", va="center", color=INK2, fontsize=9.5)
    # Draw the queue length. A step line stays flat until the next point ("post"), which is right for a count
    # that jumps up and down.
    ax.step([p[0] for p in pts], [p[1] for p in pts], where="post", color=color, linewidth=2)
    # A dashed horizontal line at 3 = the queue capacity. (0, (4, 3)) = dashes 4 long with gaps of 3.
    ax.axhline(3, color=INK2, linewidth=1, linestyle=(0, (4, 3)))
    # Label it at the right end.
    ax.text(pts[-1][0], 3.08, "capacity 3", ha="right", va="bottom", color=INK2, fontsize=9.5)
    # The plot's title: the case in the first line, the settings in the second ("\n" = new line), left-aligned.
    ax.set_title(f"{title}\n{values}", loc="left", fontsize=10.5, color=INK)
    # The horizontal axis label.
    ax.set_xlabel("time since the batch started (s)")
    # The vertical range: 0 to 3.6 parts.
    ax.set_ylim(0, 3.6)
    # Marks at 0, 1, 2 and 3.
    ax.set_yticks([0, 1, 2, 3])
    # Print the biggest queue length and how long the batch took (these numbers are in RESULTS.md).
    print(f"queue, batch {batch}: max {max(p[1] for p in pts)}, batch took {pts[-1][0]:.1f} s")
# Only the left plot gets the vertical axis label (they share the scale).
axes[0].set_ylabel("parts waiting in the queue")
# The title of the whole figure, at the top left...
fig.suptitle("The queue fills and stays at capacity only when production outpaces inspection",
             # ...(the position, size, weight and colour).
             x=0.01, ha="left", fontsize=12.5, fontweight="bold", color=INK)
# Arrange the plots so nothing overlaps.
fig.tight_layout()
# Save the image next to this script, 160 dots per inch.
fig.savefig(os.path.join(HERE, "queue_two_cases.png"), dpi=160)

# ================================================================================================================
# BLOCK 4 - PLOT 2: TIME IN SYSTEM PER PART
# ================================================================================================================
# ---- 2. time in system per part, same two batches
# Read the run's parts CSV: one dictionary per inspected part.
rows = list(csv.DictReader(open(os.path.join(LOGS, f"parts_{RUN}.csv"), encoding="utf-8")))
# A new figure with one plot.
fig, ax = plt.subplots(figsize=(10, 3.8))
# For each of the same two cases:
for batch, color, title, values in cases:
    # the time_in_system_ms values of this batch's rows, as numbers.
    ms = [int(r["time_in_system_ms"]) for r in rows if r["batch"] == str(batch)]
    # x = 1, 2, 3, ... (the part's position within the batch).
    x = list(range(1, len(ms) + 1))
    # A line with round markers; the marker edge has the background colour, so the dots stand out.
    ax.plot(x, ms, color=color, linewidth=2, marker="o", markersize=6, markeredgecolor=SURFACE, markeredgewidth=1.5)
    # Name the line at its right end (the lower-case title and the settings).
    ax.text(x[-1] + 0.2, ms[-1], f"{title.lower()}\n({values})", va="center", color=INK2, fontsize=9.5)
    # Print the first, last, biggest and average time.
    print(f"time in system, batch {batch}: first {ms[0]} ms, last {ms[-1]} ms, max {max(ms)} ms, mean {statistics.mean(ms):.0f} ms")
# Horizontal range up to 14.5, which leaves room for the labels on the right.
ax.set_xlim(0.5, 14.5)
# Marks at parts 1 to 10.
ax.set_xticks(range(1, 11))
# Vertical range 0 to 3700 ms.
ax.set_ylim(0, 3700)
# Horizontal axis label.
ax.set_xlabel("part number within the batch")
# Vertical axis label (two lines).
ax.set_ylabel("time in system (ms)\nqueued until verdict")
# The plot's title...
ax.set_title("Parts wait up to 3.3 s when production is faster, under 0.5 s when inspection is faster",
             # ...left-aligned, bold.
             loc="left", fontsize=12.5, fontweight="bold", color=INK)
# Arrange.
fig.tight_layout()
# Save.
fig.savefig(os.path.join(HERE, "time_in_system.png"), dpi=160)

# ================================================================================================================
# BLOCK 5 - PLOT 3: DELIVERY ROUND TRIP, USB SERIAL AGAINST WI-FI TCP
# ================================================================================================================
# ---- 3. delivery round trip, USB serial vs Wi-Fi TCP
# All serial round trips: for each real-A run, for each round trip of START/PAUSE/RESUME/STOP...
serial = [ms for run in REAL_A for ms in round_trips(run, "START|PAUSE|RESUME|STOP",
                                                       # ...found with this pattern for the "SERIAL TX seq=12 'START 1793... '" log line.
                                                       r"SERIAL TX seq=\d+ '(?:START|PAUSE|RESUME|STOP) (\d+)")]
# All TCP round trips: JOB and CONFIG, from the real-B runs.
tcp = [ms for run in REAL_B for ms in round_trips(run, "JOB|CONFIG", r"TCP TX '(?:JOB|CONFIG) (\d+)")]
# Print the statistics of both and keep their 95th percentiles.
p95s = [describe("USB serial", serial), describe("Wi-Fi TCP", tcp)]
# A new figure with one plot.
fig, ax = plt.subplots(figsize=(10, 3.6))
# Two rows: i = 0 is serial (blue), i = 1 is TCP (orange).
for i, (data, color, name) in enumerate([(serial, BLUE, "USB serial (ESP32 A)"), (tcp, ORANGE, "Wi-Fi TCP (ESP32 B)")]):
    # The row's height: 1 for serial (top) and 0 for TCP (bottom). (len([0, 1]) is just 2.)
    y = len([0, 1]) - 1 - i
    # A horizontal box plot at that height: the box covers the middle half of the values, the whiskers go from the
    # 5th to the 95th percentile, outliers are not drawn as extra symbols (the dots below show every value)...
    bp = ax.boxplot([data], positions=[y], orientation="horizontal", widths=0.45, whis=(5, 95), showfliers=False, patch_artist=True,
                    # ...the median line in dark ink, the whiskers in the series colour...
                    medianprops={"color": INK, "linewidth": 2}, whiskerprops={"color": color, "linewidth": 1.5},
                    # ...the whisker ends too...
                    capprops={"color": color, "linewidth": 1.5},
                    # ...and a light, see-through box in the series colour.
                    boxprops={"facecolor": color, "alpha": 0.25, "edgecolor": color, "linewidth": 1.5})
    # A small, fixed vertical offset for each dot, between -0.25 and +0.25 ("jitter"), so dots with the same value
    # do not cover each other. It is computed, not random, so the image is the same every time.
    jitter = [((k * 37) % 100) / 100 * 0.5 - 0.25 for k in range(len(data))]
    # Draw every single value as a dot, on top of the box (zorder 3).
    ax.scatter(data, [y + j for j in jitter], s=10, color=color, alpha=0.55, linewidths=0, zorder=3)
    # The median of this series.
    med = statistics.median(data)
    # Write the name, median, 95th percentile and count above the row, at the right edge...
    ax.text(1.0, y + 0.33, f"{name}:  median {med:.0f} ms,  95th percentile {p95s[i]:.0f} ms,  n = {len(data)}",
            # ...(x is measured as a fraction of the plot's width, y in the data's units).
            transform=ax.get_yaxis_transform(), ha="right", va="bottom", color=INK, fontsize=9.5)
# A logarithmic horizontal axis: 1, 10, 100 and 1000 are equally far apart, so small and big times both show.
ax.set_xscale("log")
# The marks on that axis...
ax.set_xticks([1, 2, 5, 10, 20, 50, 100, 200, 500, 1000])
# ...written as plain numbers.
ax.set_xticklabels(["1", "2", "5", "10", "20", "50", "100", "200", "500", "1000"])
# No marks on the vertical axis.
ax.set_yticks([])
# The vertical range around the two rows.
ax.set_ylim(-0.6, 1.9)
# Horizontal axis label.
ax.set_xlabel("delivery round trip: gateway sends, until the station's RCVD arrives (ms, log scale)")
# The plot's title...
ax.set_title("Wi-Fi TCP is usually as fast as USB serial, but 1 round trip in 20 takes over 200 ms",
             # ...left-aligned, bold.
             loc="left", fontsize=12.5, fontweight="bold", color=INK)
# A footnote at the bottom left that explains how to read the plot...
fig.text(0.01, 0.01, "Box = middle half of the samples, whiskers = 5th to 95th percentile, dots = every sample. "
         # ...(its second half, colour and size).
         "Retried messages left out.", color=INK2, fontsize=8.5)
# Arrange, keeping the bottom 4 % free for the footnote.
fig.tight_layout(rect=(0, 0.04, 1, 1))
# Save.
fig.savefig(os.path.join(HERE, "delivery_rtt.png"), dpi=160)
# Say where the plots are.
print("saved 3 plots in", HERE)
