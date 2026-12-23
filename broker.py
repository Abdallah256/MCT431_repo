"""
MCT431 V1.5 - MQTT BROKER (runs on the gateway laptop, next to gateway.py)

    python broker.py                      start the broker: port 8883 with TLS for the network,
                                          port 1883 without TLS for programs on this laptop only
    python broker.py --add-user NAME PW   add or change a user in mqtt_users.json

An MQTT broker is the "post office" of MQTT: clients never talk to each other directly, they publish
messages to topics on the broker and the broker forwards them to every client subscribed to that topic.
This one is amqtt (pure Python, installed with pip), configured with three protections:

  0. TLS on port 8883 (MQTTS): everything on the Wi-Fi is encrypted, and the certificate in keys/ proves to ESP32 B
     that this is our broker (make_keys.py). The unencrypted port 1883 only listens on 127.0.0.1, this laptop itself.
  1. Login: every client must give a user name and password that is in mqtt_users.json (stored as a
     salted SHA-256 hash, never in plain text). Anonymous clients and wrong passwords are refused at
     CONNECT and the refusal is logged.
  2. Topic rules (ACL): each user may only publish and subscribe to its own topics (USERS_ACL below).
     A forbidden publish is dropped and logged.

The gateway adds a third check on top: operator commands must also carry a valid HMAC signature
(see gateway.py, "MQTT operator commands").
"""
import asyncio
import contextvars
import hashlib
import json
import logging
import os
import secrets
import socket
import sys
import time
from dataclasses import dataclass

from amqtt.broker import Broker
from amqtt.plugins.authentication import BaseAuthPlugin
from amqtt.plugins.topic_checking import TopicAccessControlListPlugin

HERE = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(HERE, "mqtt_users.json")
OFFSET = int(os.environ.get("MCT431_PORT_OFFSET", 0))   # the automatic tests move every port, to run beside the real system
PORT, TLS_PORT = 1883 + OFFSET, 8883 + OFFSET
KEYS = os.path.join(HERE, "keys")

# Who may publish / subscribe where ("+" = one topic level, "#" = everything below)
PUBLISH_ACL = {
    "gateway": ["mct431/b/cmd", "mct431/b/ota", "mct431/bench/req", "mct431/status", "mct431/operator/reply"],
    "espb": ["mct431/b/evt", "mct431/b/hb", "mct431/b/state", "mct431/bench/resp"],
    "operator": ["mct431/operator/cmd"],
    "viewer": [],
}
SUBSCRIBE_ACL = {
    "gateway": ["mct431/b/#", "mct431/bench/resp", "mct431/operator/cmd"],
    "espb": ["mct431/b/cmd", "mct431/b/ota", "mct431/bench/req"],
    "operator": ["mct431/status", "mct431/operator/reply"],
    "viewer": ["mct431/status"],
}
# Default users created the first time (change them with --add-user before the demo)
DEFAULT_USERS = {"gateway": "gateway-pass", "espb": "espb-pass", "operator": "operator-pass", "viewer": "viewer-pass"}


def stamp():
    return time.strftime("%H:%M:%S")


def hash_password(password, salt):
    return hashlib.sha256((salt + password).encode()).hexdigest()


def load_users():
    if not os.path.exists(USERS_FILE):
        users = {}
        for name, pw in DEFAULT_USERS.items():
            salt = secrets.token_hex(8)
            users[name] = {"salt": salt, "sha256": hash_password(pw, salt)}
        with open(USERS_FILE, "w") as f:
            json.dump(users, f, indent=2)
        print(f"{stamp()}  created {USERS_FILE} with the default users {list(DEFAULT_USERS)}")
    with open(USERS_FILE) as f:
        return json.load(f)


class UsersFileAuth(BaseAuthPlugin):
    """Login check: the user must exist in mqtt_users.json and the password must match its hash."""

    @dataclass
    class Config:
        users_file: str = USERS_FILE

    async def authenticate(self, *, session) -> bool:
        users = load_users()
        user, pw = session.username, session.password
        entry = users.get(user or "")
        ok = entry is not None and pw is not None and secrets.compare_digest(
            hash_password(pw if isinstance(pw, str) else pw.decode(), entry["salt"]), entry["sha256"])
        where = getattr(session, "remote_address", None) or "?"   # shows which PC logged in (e.g. the operator PC)
        if not ok:
            print(f"{stamp()}  LOGIN REFUSED: client '{session.client_id}' user {user!r} from {where} "
                  "(unknown user or wrong password)", flush=True)
        else:
            print(f"{stamp()}  login: client '{session.client_id}' user {user!r} from {where}", flush=True)
        return ok


class LoggedTopicACL(TopicAccessControlListPlugin):
    """The standard amqtt topic rules, plus a log line for every refused publish or subscribe."""

    async def topic_filtering(self, *, session=None, topic=None, action=None):
        allowed = await super().topic_filtering(session=session, topic=topic, action=action)
        if not allowed:
            who = session.username if session else "?"
            print(f"{stamp()}  ACL DENIED: user {who!r} may not {getattr(action, 'value', action)} '{topic}'",
                  flush=True)
        return allowed


# Fix for an amqtt bug (found in our tests): when ANY client connects, amqtt sends it every retained
# message that matches ANY client's subscription, so e.g. the operator received ESP32 B's retained state
# without subscribing to it (and a read-only user could see topics it never asked for). Only send a
# retained message to a client that really subscribed to that topic filter itself.
_send_retained = Broker._publish_retained_messages_for_subscription


async def _send_retained_to_own_subscriptions(self, subscription, session):
    if any(s is session for s, _ in self._subscriptions.get(subscription[0], [])):
        await _send_retained(self, subscription, session)


Broker._publish_retained_messages_for_subscription = _send_retained_to_own_subscriptions


# Fix for a second amqtt bug (found on the real boards and in our tests). A client name may be connected only once: when
# it logs in again, the broker must close the older connection (MQTT rule 3.1.4-2). amqtt left it open, and later
# published its last will, so a station that was back online was announced "offline". And it gave the name away before
# it checked the password: one login as "espb" with a wrong password, and the real ESP32 B got no command any more.
# Now the password comes first. Then the older connection is closed, without its last will.
# shortcut: only for clients with a clean session, as all of ours are; others still take amqtt's own path.
_check_login = Broker._authenticate
_forget_session = Broker._delete_session
_closing = set()                             # asyncio only keeps a running task alive while somebody refers to it


async def _keep_until_password_checked(self, client_id):
    pass


async def _check_login_then_replace(self, session, listener):
    if not await _check_login(self, session, listener):
        session.client_id = "refused"        # the name still belongs to the client that is logged in
        return False
    old, handler = self._sessions.get(session.client_id, (None, None))
    if old is not None and old is not session:
        await _forget_session(self, session.client_id)
        if old.transitions.is_connected():
            old.will_flag = False
            print(f"{stamp()}  old connection of '{session.client_id}' closed (it has a newer one): no last will", flush=True)
            # in the background: closing a connection whose other end is gone can take half a minute
            task = asyncio.create_task(handler.stop())
            _closing.add(task)
            task.add_done_callback(_closing.discard)
    return True


Broker._delete_session = _keep_until_password_checked
Broker._authenticate = _check_login_then_replace


# Fix for a third amqtt bug (found in a Wireshark capture of our benchmark): amqtt forwards a message with the QoS of
# the subscription and ignores the QoS it was published with. The MQTT rule is the LOWER of the two, so our "QoS 0"
# messages reached ESP32 B, and its answers came back, with QoS 1. The QoS of the message being handled is kept here.
_published_qos = contextvars.ContextVar("published_qos", default=None)


class _LowerQos(dict):
    """amqtt's broadcast record: asked for "qos" with the subscription's QoS, it answers the lower of the two."""

    def get(self, key, default=None):
        return min(default, self["published_qos"]) if key == "qos" else super().get(key, default)


_deliver = Broker._handle_message_delivery
_broadcast = Broker._broadcast_message


async def _deliver_and_remember_qos(self, client_session, handler, wait_deliver):
    _published_qos.set(getattr(wait_deliver.result(), "qos", None))
    return await _deliver(self, client_session, handler, wait_deliver)


async def _broadcast_with_published_qos(self, session, topic, data, force_qos=None):
    qos = _published_qos.get()
    if force_qos is None and session is not None and qos is not None:
        await self._broadcast_queue.put(_LowerQos(session=session, topic=topic, data=data, published_qos=qos))
    else:
        await _broadcast(self, session, topic, data, force_qos)


Broker._handle_message_delivery = _deliver_and_remember_qos
Broker._broadcast_message = _broadcast_with_published_qos


# Send small MQTT packets at once. Without TCP_NODELAY, Nagle's algorithm holds a packet back until the last one is
# acknowledged, and the other side delays that acknowledgement (Windows about 45 ms, ESP32 up to 250 ms): the
# benchmark then measured about 110 ms for MQTT. asyncio turns it off by itself, but not for accepted connections
# on Windows.
_stream_connected = Broker.stream_connected


async def _stream_connected_no_delay(self, reader, writer, listener_name):
    writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    await _stream_connected(self, reader, writer, listener_name)


Broker.stream_connected = _stream_connected_no_delay


CONFIG = {
    "listeners": {
        "default": {"type": "tcp", "bind": f"127.0.0.1:{PORT}"},
        # the automated test sets MCT431_MQTT_BIND=127.0.0.1, so a real ESP32 B on the hotspot cannot join its broker
        "network": {"bind": f"{os.environ.get('MCT431_MQTT_BIND', '0.0.0.0')}:{TLS_PORT}", "ssl": True,
                    "certfile": os.path.join(KEYS, "server.crt"), "keyfile": os.path.join(KEYS, "server.key")},
    },
    "plugins": {
        "__main__.UsersFileAuth": {},
        "__main__.LoggedTopicACL": {"publish_acl": PUBLISH_ACL, "acl": SUBSCRIBE_ACL},
    },
}


async def main():
    load_users()
    if not os.path.exists(os.path.join(KEYS, "server.key")):
        sys.exit("no certificate in keys/: run make_keys.py first")
    broker = Broker(CONFIG)
    await broker.start()
    print(f"{stamp()}  MQTT broker ready: port {TLS_PORT} with TLS, port {PORT} for this laptop only (logins from {USERS_FILE})", flush=True)
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--add-user":
        users = load_users()
        salt = secrets.token_hex(8)
        users[sys.argv[2]] = {"salt": salt, "sha256": hash_password(sys.argv[3], salt)}
        with open(USERS_FILE, "w") as f:
            json.dump(users, f, indent=2)
        print(f"user {sys.argv[2]} saved in {USERS_FILE}")
        sys.exit(0)
    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("broker stopped")
