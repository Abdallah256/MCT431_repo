"""
MCT431 V1.5 - OPERATOR OVER MQTT (command-line client; the web page keeps working too)

    python operator_mqtt.py status                    show the live status the gateway publishes
                                                      (--seconds N: stop after N s instead of Ctrl+C)
    python operator_mqtt.py start target=10 capacity=3 cycle_ms=500 inspect_ms=1000 N=5 K=2
    python operator_mqtt.py pause   |   resume   |   stop
    python operator_mqtt.py mode mode=benchmark       (or mode=production)
    python operator_mqtt.py bench_start protocols=tcp,mqtt1 sizes=64 rates=10 reps=1 faults=none
    python operator_mqtt.py bench_stop

Two layers of protection:
  1. The broker only lets in known users (broker login, default operator / operator-pass).
  2. Every command is signed: HMAC-SHA256 with the operator's secret key from operator_keys.json (made by
     the gateway on its first start; copy it to the operator PC). The gateway checks the signature, the
     age of the command (at most 60 s) and every field, and executes a command id only once.

Fault-test options (the gateway must REJECT and LOG these):
    --bad-signature     sign with a wrong key            -> rejected: unauthorised
    --user NAME         claim to be an unknown user      -> rejected: unauthorised
    --old               a command 10 minutes old         -> rejected: unauthorised (stale / replayed)
    --malformed         send text that is not JSON       -> rejected: malformed
    --broker-pass PW    wrong broker password            -> refused by the broker at login

Old status is never shown as live (requirement IX, stale data):
  * The broker keeps the gateway's last status (retained) and hands it out at once on subscribe. Such a copy
    has the MQTT retain flag set, so it is shown as STORED (may be old) until a live update arrives.
  * The gateway publishes every second. Nothing live for 3 s -> STALE: the values shown are not current.
  * If the gateway disappears, the broker publishes the gateway's last will -> GATEWAY OFFLINE.
"""
import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time

import paho.mqtt.client as mqtt

HERE = os.path.dirname(os.path.abspath(__file__))
T_CMD, T_REPLY, T_STATUS = "mct431/operator/cmd", "mct431/operator/reply", "mct431/status"
STALE_AFTER = 3.0   # the gateway publishes its status every second: nothing live for 3 s = the status is stale


def sign(key_hex, msg):
    body = json.dumps({k: msg[k] for k in ("cmd_id", "user", "ts", "action", "params")}, sort_keys=True,
                      separators=(",", ":"))
    return hmac.new(bytes.fromhex(key_hex), body.encode(), hashlib.sha256).hexdigest()


def value(text):
    try:
        return int(text)
    except ValueError:
        return text


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action")
    ap.add_argument("params", nargs="*", help="name=value pairs")
    ap.add_argument("--host", default="127.0.0.1", help="the gateway laptop; from another PC the connection uses TLS")
    ap.add_argument("--ca", default=os.path.join(HERE, "keys", "ca.crt"), help="certificate copied from the gateway laptop")
    ap.add_argument("--broker-user", default="operator")
    ap.add_argument("--broker-pass", default="operator-pass")
    ap.add_argument("--user", default="operator")
    ap.add_argument("--keys", default=os.path.join(HERE, "operator_keys.json"))
    ap.add_argument("--bad-signature", action="store_true")
    ap.add_argument("--old", action="store_true")
    ap.add_argument("--malformed", action="store_true")
    ap.add_argument("--timeout", type=float, default=15)
    ap.add_argument("--seconds", type=float, default=0, help="status: stop after this many seconds (0 = until Ctrl+C)")
    a = ap.parse_args()

    got_reply = threading.Event()
    connected = threading.Event()
    result = {}
    # 1e9 + tenths of a second since 2026-01-01 UTC: the same id form as the page; the gateway passes it unchanged
    # to ESP32 A and B (32-bit ids). shortcut: two clients in the same 0.1 s get the same id (the 2nd is answered
    # as a duplicate); give each client its own id range if several operators ever work at once.
    cmd_id = 1_000_000_000 + int((time.time() - 1767225600) * 10)
    live = {"last": None, "stale_shown": False}   # when the last LIVE status arrived (this PC's own clock)

    def show_status(payload, stored):
        now = time.strftime("%H:%M:%S")
        try:
            s = json.loads(payload)
        except ValueError:
            print(f"{now}  (ignored a status that is not JSON: {payload[:60]!r})", flush=True)
            return
        if s.get("gateway") == "offline":
            print(f"{now}  GATEWAY OFFLINE ({s.get('why', 'last will')}): there is no live status", flush=True)
            return
        if stored:     # retain flag set: the broker's stored copy, possibly from long ago
            tag = "STORED copy from the broker, may be old - waiting for a live update"
        else:
            tag = "LIVE"
            live["last"], live["stale_shown"] = time.monotonic(), False
        b = s.get("batch") or {}
        print(f"{now}  [{tag}] gateway clock {s.get('time', '?')}  mode={s['mode']} state={s['state']} "
              f"A={'on' if s['A'] else 'off'} B={'on' if s['B'] else 'off'} queue={s['queue']} "
              f"accepted={b.get('accepted', '-')} rejected={b.get('rejected', '-')} report={s['report']}", flush=True)

    def on_connect(c, u, flags, rc, p):
        result["rc"] = rc
        if rc.is_failure:
            print(f"BROKER REFUSED the login of '{a.broker_user}': {rc}")
        else:
            c.subscribe(T_REPLY if a.action != "status" else T_STATUS, 1)
        connected.set()

    def on_message(c, u, m):
        if m.topic == T_STATUS:
            show_status(m.payload, m.retain)
            return
        try:
            r = json.loads(m.payload)
        except ValueError:
            print(f"(ignored a message that is not JSON on {m.topic}: {m.payload[:60]!r})")
            return
        if isinstance(r, dict) and r.get("cmd_id") == (None if a.malformed else cmd_id):
            result["reply"] = r
            got_reply.set()

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"operator-{secrets.token_hex(3)}")
    c.username_pw_set(a.broker_user, a.broker_pass)
    c.on_connect, c.on_message = on_connect, on_message
    local = a.host in ("127.0.0.1", "localhost")
    if not local:
        c.tls_set(ca_certs=a.ca)
    c.connect(a.host, (1883 if local else 8883) + int(os.environ.get("MCT431_PORT_OFFSET", 0)))
    c.loop_start()
    if not connected.wait(5) or result["rc"].is_failure:
        sys.exit(1)
    if a.action == "status":
        t_start = time.monotonic()
        try:
            while not a.seconds or time.monotonic() - t_start < a.seconds:
                time.sleep(0.5)
                quiet = time.monotonic() - (live["last"] or t_start)
                if quiet > STALE_AFTER and not live["stale_shown"]:
                    print(f"{time.strftime('%H:%M:%S')}  STALE: no live status from the gateway for {quiet:.0f} s "
                          "(gateway closed, frozen or cut off) - the values above are NOT current", flush=True)
                    live["stale_shown"] = True
        except KeyboardInterrupt:
            pass
        c.loop_stop()
        return

    if a.malformed:
        payload = '{"cmd_id": broken json, "action": start'
    else:
        try:
            keys = json.load(open(a.keys))
        except OSError:
            sys.exit(f"cannot read {a.keys}: copy operator_keys.json from the gateway laptop")
        key = keys.get(a.user, secrets.token_hex(32))
        if a.bad_signature:
            key = secrets.token_hex(32)
        msg = {"cmd_id": cmd_id, "user": a.user, "ts": int(time.time()) - (600 if a.old else 0), "action": a.action,
               "params": dict((p.split("=", 1)[0], value(p.split("=", 1)[1])) for p in a.params if "=" in p)}
        msg["sig"] = sign(key, msg)
        payload = json.dumps(msg)
    c.publish(T_CMD, payload, qos=1).wait_for_publish(5)
    print(f"sent {a.action} (cmd_id {cmd_id if not a.malformed else 'none: malformed'}), waiting for the gateway's answer")
    if got_reply.wait(a.timeout):
        r = result["reply"]
        print(("OK: " if r.get("ok") else "REJECTED: " if r.get("rejected") else "REFUSED: ") + r.get("message", ""))
    else:
        print("no answer from the gateway (is it running and connected to the broker?)")
    c.loop_stop()


if __name__ == "__main__":
    main()
