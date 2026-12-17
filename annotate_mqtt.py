r"""
Add Wireshark packet comments to a capture of the MQTT production link (hotspot adapter, port 1883).

    .venv\Scripts\python annotate_mqtt.py evidence\m2_production.pcapng evidence\m2_production_annotated.pcapng

Needs Wireshark's tshark and editcap (folder in the WIRESHARK environment variable, else found automatically).
Open the result in Wireshark: the comments are in the packet details and under Analyze > Expert Information.
Batches: the rule (N, K) of each CONFIG is read from the capture and every verdict is checked against it.
"""
import os
import re
import shutil
import subprocess
import sys

folder = os.environ.get("WIRESHARK") or next(
    (d for d in (r"C:\Program Files\Wireshark", r"D:\Programs\Wireshark") if os.path.exists(d)), None)
tool = lambda name: os.path.join(folder, name + ".exe") if folder else shutil.which(name)
src, dst = sys.argv[1], sys.argv[2]
out = subprocess.run([tool("tshark"), "-r", src, "-Y", "mqtt", "-T", "fields", "-E", "separator=|", "-E", "aggregator=;",
                      "-e", "frame.number", "-e", "ip.src", "-e", "mqtt.msgtype", "-e", "mqtt.topic", "-e", "mqtt.msg",
                      "-e", "mqtt.willmsg", "-e", "mqtt.username"], capture_output=True, text=True).stdout
rule, configs, fails, checked, notes, jobs = None, {}, 0, 0, {}, {}
seen_puback = False


def note(frame, text):
    notes.setdefault(frame, []).append(text)


for line in out.splitlines():
    frame, src_ip, types, topics, msgs, will, user = line.split("|")
    if "1" in types.split(";") and will:
        note(frame, f"CONNECT: user {user} logs in; last will {bytes.fromhex(will).decode()!r} retained on b/state")
    if types == "4" and not seen_puback and jobs:
        seen_puback = True
        note(frame, "PUBACK: the receiver's MQTT layer has the message. Transport only, NOT acceptance or completion")
    for topic, msg in zip(topics.split(";"), msgs.split(";")):
        text = bytes.fromhex(msg).decode("ascii", "replace") if re.fullmatch("([0-9a-f]{2})+", msg) else msg
        words = text.split()
        if topic.endswith("b/cmd") and words and words[0] == "CONFIG":
            configs[words[1]] = (int(words[2]), int(words[3]))
            note(frame, f"CONFIG {words[1]}: the examiner's rule at run time, N={words[2]} K={words[3]}, inspection {words[4]} ms")
        elif topic.endswith("b/cmd") and words and words[0] == "JOB":
            again = " (sent again after a disconnect or timeout, same id)" if words[1] in jobs else ""
            jobs[words[1]] = frame
            note(frame, f"JOB {words[1]}: inspect this part{again}")
        elif topic.endswith("b/cmd") and words and words[0] == "DROP":
            note(frame, f"DROP: test command, B switches its Wi-Fi off for {words[2]} ms")
        elif topic.endswith("b/state") and src_ip != "192.168.137.1":
            note(frame, f"B announces itself (retained): {text}")
        elif topic.endswith("b/evt") and words:
            kind = {"RCVD": "1 DELIVERY", "OK": "2 ACCEPTANCE", "BAD": "REJECTED", "DONE": "3 COMPLETION"}.get(words[0], "?")
            extra = ""
            if words[0] == "OK" and words[1] in configs:
                rule = configs[words[1]]                 # B accepted it (a refused CONFIG changes nothing)
            if words[0] == "DONE" and len(words) == 3 and rule:
                want = "FAIL" if (int(words[1]) + rule[1]) % rule[0] == 0 else "PASS"
                checked += 1
                fails += want != words[2]
                extra = f" - ({words[1]} + {rule[1]}) mod {rule[0]} = {(int(words[1]) + rule[1]) % rule[0]} -> {want}, " + (
                    "correct" if want == words[2] else "WRONG")
            note(frame, f"{kind} of {words[1]}: {text}{extra}")

args = []
for frame, texts in notes.items():
    args += ["-a", f"{frame}:{' | '.join(texts)}"]
tmp, part = src, 0
for i in range(0, len(args), 400):                       # Windows limits the length of one command line
    part += 1
    nxt = f"{dst}.{part}.tmp"
    subprocess.run([tool("editcap"), *args[i:i + 400], tmp, nxt], check=True)
    if tmp != src:
        os.remove(tmp)
    tmp = nxt
os.replace(tmp, dst)
print(f"{len(notes)} packets commented, {len(jobs)} jobs, {checked} verdicts checked against the rule in the capture, "
      f"{fails} wrong. Saved {dst}")
