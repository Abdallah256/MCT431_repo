"""
MCT431 V1.5 - BUILD the programs of the two boards. Close the gateway before an upload: it holds ESP32 A's port.

    .venv\\Scripts\\python firmware.py upload A COM4      build station_a.ino and upload it by USB
    .venv\\Scripts\\python firmware.py upload B COM11     build station_b.ino and upload it by USB
    .venv\\Scripts\\python firmware.py update 1.5.1       build station_b.ino as version 1.5.1 into firmware/ ;
                                                        then send it over the air from the operator page

It uses arduino-cli, which comes inside the Arduino IDE (with the "esp32" boards package installed).
"""
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "firmware")
IDE_CLI = r"C:\Program Files\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe"
BOARD = "esp32:esp32:esp32"


def with_version(source, version):
    """The sketch with another version number: the gateway and ESP32 B both read it from this one line."""
    new, n = re.subn(r'^#define FW_VERSION ".*"$', f'#define FW_VERSION "{version}"', source, flags=re.M)
    if n != 1:
        raise SystemExit("station_b.ino has no single '#define FW_VERSION' line")
    return new


def build(station, *more, version=None):
    name = "station_" + station.lower()
    work = os.path.join(OUT, "build", name)                 # a copy: the sketch in the project never changes
    shutil.copytree(os.path.join(HERE, name), os.path.join(work, name), dirs_exist_ok=True)
    if version:
        ino = os.path.join(work, name, name + ".ino")
        with open(ino, encoding="utf-8") as f:
            source = f.read()
        with open(ino, "w", encoding="utf-8") as f:
            f.write(with_version(source, version))
    cli = shutil.which("arduino-cli") or IDE_CLI
    print(f"building {name} (the first time takes some minutes) ...", flush=True)
    subprocess.run([cli, "compile", "--fqbn", BOARD, "--build-path", os.path.join(work, "out"), *more,
                    os.path.join(work, name)], check=True)
    return os.path.join(work, "out", name + ".ino.bin")


def main(args):
    if len(args) == 3 and args[0] == "upload" and args[1].upper() in ("A", "B"):
        build(args[1], "--upload", "--port", args[2])
        print(f"ESP32 {args[1].upper()} has the new program")
    elif len(args) == 2 and args[0] == "update" and re.fullmatch(r"[0-9]+(\.[0-9]+){1,2}", args[1]):
        file = os.path.join(OUT, f"station_b_{args[1]}.bin")
        shutil.copy(build("B", version=args[1]), file)
        print(f"wrote {file}: choose it on the operator page, ESP32 B, Wireless update")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    assert with_version('x\n#define FW_VERSION "1.5.0"\ny', "2.0") == 'x\n#define FW_VERSION "2.0"\ny'
    try:
        main(sys.argv[1:])
    except subprocess.CalledProcessError:
        raise SystemExit("arduino-cli reported the error above. Upload problems: is the COM port right, and is the gateway closed?")
