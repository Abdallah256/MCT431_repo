r"""
Cut small captures out of a capture of the whole benchmark (hotspot adapter) and add packet comments to them.

    .venv\Scripts\python annotate_bench.py all_runs.pcapng bench_results evidence\captures

One small file per Wi-Fi protocol and test type (normal, omit, duplicate, corrupt, disconnect), repetition 3,
64 B at 10 messages/s. Every comment comes from the packet's own bytes (the ATR record is parsed and its CRC checked).
Needs Wireshark's tshark and editcap (folder in the WIRESHARK environment variable, else found automatically).
Open a result in Wireshark: the comments are in the packet details and under Analyze > Expert Information.
"""
import csv
import os
import shutil
import struct
import subprocess
import sys

from atr import crc16

folder = os.environ.get("WIRESHARK") or next(
    (d for d in (r"C:\Program Files\Wireshark", r"D:\Programs\Wireshark") if os.path.exists(d)), None)
tool = lambda name: os.path.join(folder, name + ".exe") if folder else shutil.which(name)
src, results, out_dir = sys.argv[1:4]
GATEWAY = "192.168.137.1"
PORT = {"tcp": "tcp.port==6000", "udp": "udp.port==6001", "mqtt0": "tcp.port==1883", "mqtt1": "tcp.port==1883",
        "modbus": "tcp.port==502"}
FLAGS = ((1, "CRC bad"), (2, "length bad"), (4, "payload bad"), (8, "duplicate"), (16, "out of order"),
         (32, "gap: an earlier record is missing"))
WINDOW = {"none": (0, 3), "omit": (10, 14), "duplicate": (10, 14), "corrupt": (10, 14), "disconnect": (247, 500)}
os.makedirs(out_dir, exist_ok=True)


def fields(display_filter, names):
    cmd = [tool("tshark"), "-r", src, "-Y", display_filter, "-T", "fields", "-E", "separator=|", "-E", "occurrence=f"]
    for name in names:
        cmd += ["-e", name]
    return [line.split("|") for line in subprocess.run(cmd, capture_output=True, text=True).stdout.splitlines()]


def records(data, test_id, modbus_answer):
    """Every (seq, length or status, CRC state) of this run found in a packet's bytes."""
    head, i = struct.pack(">HH", test_id, 0), 0
    while (i := data.find(head, i)) >= 0 and len(data) >= i + 10:
        seq, size = struct.unpack(">HH", data[i + 4:i + 8])
        end = i + 10 + size
        if modbus_answer:
            yield seq, size, ""                            # the fourth register is the status
        elif size in (1, 16, 64, 128) and end <= len(data):
            good = crc16(data[i:end - 2]) == struct.unpack(">H", data[end - 2:end])[0]
            yield seq, data[i + 8] if size == 1 else size, "" if good else "CRC WRONG"
        i += 2


def status_text(status):
    return "correct (status 0)" if status == 0 else f"status {status} = " + ", ".join(t for bit, t in FLAGS if status & bit)


made = 0
for run in csv.DictReader(open(os.path.join(results, "summary.csv"), newline="")):
    protocol, fault, test_id = run["protocol"], run["fault"], int(run["test_id"])
    if protocol == "serial" or (run["payload_bytes"], run["rate_requested"], run["repetition"]) != ("64", "10", "3"):
        continue
    first, last = WINDOW[fault]
    layer = "udp.payload" if protocol == "udp" else "tcp.payload"
    rows = fields(f"{PORT[protocol]} && frame contains {test_id >> 8:02x}:{test_id & 255:02x}:00:00",
                  ["frame.number", "ip.src", layer])
    notes, seen, numbers, answered_after = {}, {}, [], None
    for number, ip, data in rows:
        sent_by_gateway = ip == GATEWAY
        for seq, value, crc in records(bytes.fromhex(data), test_id, protocol == "modbus" and not sent_by_gateway):
            if not first <= seq <= last or (fault == "disconnect" and answered_after):
                continue
            if sent_by_gateway:
                seen[seq] = seen.get(seq, 0) + 1
                text = f"REQUEST seq {seq}, {value} B of data" + (f", {crc}: damaged on purpose after its CRC was made" if crc else "")
                if seen[seq] > 1:
                    text += ", second copy with the same seq" + (" (sent twice on purpose)" if fault == "duplicate" else " (sent again by the protocol)")
            else:
                text = f"ANSWER to seq {seq}: {status_text(value)}" + (f", {crc}" if crc else "")
                if fault == "omit" and value & 32:
                    text += f" (seq {seq - 1} was left out on purpose)"
                if fault == "disconnect" and seq > 252 and value & 32:
                    answered_after = seq
                    text += ": the link is back, the lost records show as a gap"
            notes.setdefault(int(number), []).append(text)
            numbers.append(int(number))
    if not numbers:
        print(f"{protocol} {fault}: nothing found in the capture")
        continue
    low, high = min(numbers), max(numbers)
    for number, syn, fin, rst, mqtt in fields(
            f"{PORT[protocol]} && frame.number>={low} && frame.number<={high} && (tcp.flags.syn==1 || tcp.flags.fin==1 || "
            "tcp.flags.reset==1 || mqtt.msgtype==1 || mqtt.msgtype==4)",
            ["frame.number", "tcp.flags.syn", "tcp.flags.fin", "tcp.flags.reset", "mqtt.msgtype"]):
        for value, text in ((syn, "TCP connection being opened"), (fin, "TCP connection being closed"), (rst, "TCP connection reset")):
            if value in ("1", "True"):
                notes.setdefault(int(number), []).append(text)
        if mqtt == "1":
            notes.setdefault(int(number), []).append("MQTT CONNECT: log in again")
        if mqtt == "4":
            notes.setdefault(int(number), []).append("PUBACK: MQTT QoS 1 delivery, not the station's answer")
    inside = [int(n[0]) for n in fields(f"{PORT[protocol]} && frame.number>={low} && frame.number<={high}", ["frame.number"])]
    name = os.path.join(out_dir, f"{protocol}_{fault if fault != 'none' else 'normal'}.pcapng")
    plain = name + ".tmp"
    subprocess.run([tool("editcap"), "-F", "pcapng", "-r", src, plain] + [str(n) for n in inside], check=True, capture_output=True)
    comments = []
    for new, old in enumerate(inside, 1):
        if old in notes:
            comments += ["-a", f"{new}:{'; '.join(notes[old])}"]
    subprocess.run([tool("editcap"), "-F", "pcapng"] + comments + [plain, name], check=True, capture_output=True)
    os.remove(plain)
    made += 1
    print(f"{os.path.basename(name)}: {len(inside)} packets, {len(comments) // 2} commented")
print(f"{made} captures written to {out_dir}")
