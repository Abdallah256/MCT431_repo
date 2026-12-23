"""
MCT431 V1.5 - KEYS. Run once on the gateway laptop, and again whenever keys/networks.json changes:

    .venv\\Scripts\\python make_keys.py          make what is missing, then write station_b/secrets.h
    .venv\\Scripts\\python make_keys.py --new    throw the old keys away and make new ones

It writes:
    keys/link.json         the secret for the AES-256-GCM encryption, and the private topic name for the relay
    keys/ca.crt            the certificate ESP32 B and the operator PC trust
    keys/server.crt, .key  the broker's own certificate (TLS)
    keys/networks.json     YOU fill this in: the two Wi-Fi networks and the relay between them
    station_b/secrets.h    all of that for the firmware: upload station_b.ino again after it changes

These files are secrets. Keep them out of git, chats and the hand-in zip.
"""
import datetime
import ipaddress
import json
import os
import secrets
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HERE = os.path.dirname(os.path.abspath(__file__))
KEYS = os.path.join(HERE, "keys")
NETWORKS = {
    "home": {"ssid": "MCT431-GW", "password": "mct431pass", "broker": "192.168.137.1", "port": 8883},
    "away": {"ssid": "", "password": ""},
    "relay": {"host": "", "port": 8883, "user": "", "password": "", "ca": ""},
}


def path(name):
    return os.path.join(KEYS, name)


def load(name):
    with open(path(name), encoding="utf-8") as f:
        return json.load(f)


def make_certificates():
    """A small certificate authority, and the broker's certificate signed by it. The authority's private key is not
    saved, so nobody can sign a second (false) broker with it."""
    now = datetime.datetime.now(datetime.timezone.utc)

    def certificate(subject, issuer, public, signer, extensions):
        b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public)
             .serial_number(x509.random_serial_number())
             .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1825)))
        for ext, critical in extensions:
            b = b.add_extension(ext, critical)
        return b.sign(signer, hashes.SHA256())

    def usage(ca):
        return x509.KeyUsage(digital_signature=not ca, key_cert_sign=ca, crl_sign=ca, content_commitment=False,
                             key_encipherment=False, data_encipherment=False, key_agreement=False,
                             encipher_only=False, decipher_only=False)

    def name(text):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])

    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca = certificate(name("MCT431 Team 10 CA"), name("MCT431 Team 10 CA"), ca_key.public_key(), ca_key,
                     [(x509.BasicConstraints(ca=True, path_length=0), True), (usage(True), True), (ski, False)])
    hosts = [x509.IPAddress(ipaddress.ip_address(load("networks.json")["home"]["broker"])),
             x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
    cert = certificate(name("MCT431 gateway"), ca.subject, key.public_key(), ca_key,
                       [(x509.BasicConstraints(ca=False, path_length=None), True), (usage(False), True),
                        (x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False),
                        (x509.SubjectAlternativeName(hosts), False),
                        (x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False),
                        (x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), False)])
    pem = serialization.Encoding.PEM
    with open(path("ca.crt"), "wb") as f:
        f.write(ca.public_bytes(pem))
    with open(path("server.crt"), "wb") as f:
        f.write(cert.public_bytes(pem))
    with open(path("server.key"), "wb") as f:
        f.write(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def c_string(text):
    out = "".join(c if 32 <= ord(c) < 127 and c not in '"\\?' else "".join(f"\\{b:03o}" for b in c.encode()) for c in text)
    return f'"{out}"'


def write_firmware_header():
    net, link = load("networks.json"), load("link.json")
    home, away, relay = net["home"], net["away"], net["relay"]
    rows = [(home["ssid"], home["password"], f"mqtts://{home['broker']}:{home['port']}", "espb", "espb-pass", "mct431", "true")]
    if away["ssid"] and relay["host"]:
        rows.append((away["ssid"], away["password"], f"mqtts://{relay['host']}:{relay['port']}", relay["user"],
                     relay["password"], link["site"], "false"))
    lines = ["// Written by make_keys.py. SECRET: never share this file or put it in git.", "#pragma once",
             "const WifiNet NETWORKS[] = {   // Wi-Fi name, password, broker, its user, its password, topic prefix, our own certificate?"]
    lines += ["  {" + ", ".join(c_string(v) for v in r[:6]) + f", {r[6]}}}," for r in rows]
    secret = bytes.fromhex(link["secret"])
    lines += ["};", "const uint8_t LINK_SECRET[32] = {" + ", ".join(f"0x{b:02x}" for b in secret) + "};",
              'const char CA_CERT[] = R"PEM(' + open(path("ca.crt")).read() + ')PEM";', ""]
    os.makedirs(os.path.join(HERE, "station_b"), exist_ok=True)
    with open(os.path.join(HERE, "station_b", "secrets.h"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    return len(rows)


def main():
    os.makedirs(KEYS, exist_ok=True)
    new = "--new" in sys.argv
    if not os.path.exists(path("networks.json")):
        with open(path("networks.json"), "w", encoding="utf-8") as f:
            json.dump(NETWORKS, f, indent=2)
        print("made keys/networks.json: fill in 'away' and 'relay' to use a second network")
    if new or not os.path.exists(path("link.json")):
        with open(path("link.json"), "w", encoding="utf-8") as f:
            json.dump({"secret": secrets.token_hex(32), "site": "m" + secrets.token_hex(12)}, f, indent=2)
        print("made keys/link.json: a new encryption secret")
    if new or not all(os.path.exists(path(n)) for n in ("ca.crt", "server.crt", "server.key")):
        make_certificates()
        print("made keys/ca.crt, server.crt, server.key: a new certificate for the broker")
    n = write_firmware_header()
    print(f"wrote station_b/secrets.h with {n} network{'s' if n > 1 else ''}. Upload station_b.ino if it changed.")


if __name__ == "__main__":
    main()
