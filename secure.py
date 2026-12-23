"""
MCT431 V1.5 - END-TO-END ENCRYPTION between the gateway and ESP32 B (same format as in station_b.ino)

    python secure.py        self-check

Every production message (jobs, results, heartbeats, firmware) is sealed with AES-256-GCM before it is published:

    nonce (12 bytes) | encrypted text | tag (16 bytes)

  * Nobody without the key can read it: not on the Wi-Fi, not on a broker, not on the relay between two networks.
  * The tag proves who sent it and that nothing was changed: one flipped bit and open() refuses the message.
  * The nonce is a counter that only grows, so a recorded message that is sent again is refused too.
  * The topic is signed as well ("associated data"): a heartbeat cannot be passed off as a result.
Each direction has its own key, both made from the one secret in keys/link.json (make_keys.py).
"""
import hashlib
import hmac
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE, TAG = 12, 16


def derive(secret_hex, label):
    return hmac.new(bytes.fromhex(secret_hex), label.encode(), hashlib.sha256).digest()


class Channel:
    """One end of the link. me = "gw" or "b"."""

    def __init__(self, secret_hex, me):
        other = "b" if me == "gw" else "gw"
        self._tx, self._rx = AESGCM(derive(secret_hex, f"{me}>{other}")), AESGCM(derive(secret_hex, f"{other}>{me}"))
        self._sent = 0
        self._last = {}      # topic -> highest nonce accepted

    def seal(self, topic, data):
        # the clock makes it grow over restarts too. shortcut: if this PC's clock is set BACK, ESP32 B refuses our
        # messages until it is restarted; keep the last nonce in a file if that ever matters
        self._sent = max(self._sent + 1, time.time_ns())
        nonce = self._sent.to_bytes(NONCE, "big")
        return nonce + self._tx.encrypt(nonce, data.encode() if isinstance(data, str) else data, topic.encode())

    def open(self, topic, sealed, fresh=True):
        """The clear bytes. Raises ValueError if it was changed, made with another key, or (fresh) sent before."""
        if len(sealed) < NONCE + TAG:
            raise ValueError("not encrypted")
        nonce = sealed[:NONCE]
        try:
            data = self._rx.decrypt(nonce, sealed[NONCE:], topic.encode())
        except InvalidTag:
            raise ValueError("wrong key or altered") from None
        n = int.from_bytes(nonce, "big")
        if fresh:
            if n <= self._last.get(topic, -1):
                raise ValueError("repeated (replay)")
            self._last[topic] = n
        return data


def _self_check():
    gw, b = Channel("11" * 32, "gw"), Channel("11" * 32, "b")
    sealed = gw.seal("b/cmd", "JOB 17")
    assert b"JOB" not in sealed and b.open("b/cmd", sealed) == b"JOB 17"

    def refused(channel, topic, message):
        try:
            channel.open(topic, message)
        except ValueError as e:
            return str(e)
        raise AssertionError("accepted")

    assert "replay" in refused(b, "b/cmd", sealed)
    again = gw.seal("b/cmd", "JOB 18")
    assert "altered" in refused(b, "b/cmd", again[:-1] + bytes([again[-1] ^ 1]))
    assert "altered" in refused(b, "b/evt", again)                       # right key, wrong topic
    assert "altered" in refused(gw, "b/cmd", again)                      # our own message sent back to us
    assert "altered" in refused(Channel("22" * 32, "b"), "b/cmd", again)
    assert "not encrypted" in refused(b, "b/cmd", b"JOB 19")
    assert b.open("b/cmd", again) == b"JOB 18"                           # refused copies did not block the real one
    print("secure.py: all checks passed")


if __name__ == "__main__":
    _self_check()
