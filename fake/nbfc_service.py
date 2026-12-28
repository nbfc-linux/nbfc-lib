#!/usr/bin/env python3
"""Fake nbfc_service for testing frontends/libraries without hardware.

Speaks the real daemon protocol: AF_UNIX SOCK_STREAM, JSON request/response,
each terminated by "\nEND". Uses the real file conventions so the real `nbfc`
client finds it:

  socket   /var/run/nbfc_service.socket   (--socket / NBFC_SOCKET_PATH; the
                                           default is what `nbfc show-variable
                                           socket_file` prints)
  pidfile  /var/run/nbfc_service.pid      (--pid / NBFC_PID_FILE)

Remembers per fan: target speed (0-100) or auto mode — in memory only, no
state file; a restart resets every fan to auto.

-r|--read-only mirrors the real daemon: status reports ReadOnly: true while
set-fan-speed still answers Status OK and updates the in-memory targets --
the real daemon's read-only mode only skips the hardware (EC) writes
(Service_ShouldControlFans), not the command itself.

Commands: status, set-fan-speed, suspend, resume. Structural error responses
match the real daemon (src/server.c) one-for-one: "Not a JSON object",
'Missing "Command" field', "Command: Not a string", "Unknown arguments"
(extra keys for status/suspend/resume, unknown keys for set-fan-speed),
"Message too large" (request buffer exceeds the real daemon's 256 bytes),
"This operation requires root" (suspend/resume from a non-root peer) and the
Fan/Speed validation messages.

Known deviations, deliberate:
- invalid JSON answers "Invalid JSON"; the real daemon appends the nxjson
  detail ("Invalid JSON: Unexpected end of text", ...).
- NaN Speed is rejected; the C daemon's comparisons let it through.
- huge numbers: the fake validates the value, the real daemon fails the whole
  request at parse time ("Invalid JSON: Invalid number").
- requests are read with a timeout (--request-timeout=SEC, default 5): a
  client that stalls mid-request has its connection dropped and the server
  keeps serving; the real daemon's poll loop never gives up on a client.
- no state file (restart resets), serialized request handling, Temperature
  fixed at 0.0, SelectedConfigId "fake".

Usage: nbfc_service.py [-r] [--fan=NAME]... [--socket=PATH] [--pid=PATH]
                       [--log=FILE] [--request-timeout=SEC] [--fault=MODE]

Each --fan=NAME makes one fan available (repeatable; without any, the
defaults fan0/fan1 are used). Paths default to the real daemon's
conventions (see above); NBFC_SOCKET_PATH/NBFC_PID_FILE override them, so
a non-root test user can point the whole stack at a writable directory
without sudo. Every request appends one line to the log
(default /var/log/nbfc_service.log, --log=FILE overrides): ISO
timestamp, space, the request as compact JSON (raw text when it doesn't
parse). An unwritable log path is skipped silently.

--fault=garbage|empty answers well-formed status requests with an
invalid-JSON text or an empty body instead of the status JSON (frontend
crash-robustness tests; other commands and structural errors are
unaffected).

"""

import argparse
from datetime import datetime
import json
import math
import os
import signal
import socket
import struct
import sys

parser = argparse.ArgumentParser(description="fake nbfc_service for testing (see module docstring)")
parser.add_argument("-r", "--read-only", action="store_true",
                    help="start in read-only mode (status reports ReadOnly: true)")
parser.add_argument("--fan", action="append", metavar="NAME",
                    help="fan name, repeatable (default: fan0, fan1)")
parser.add_argument("--socket",
                    default=os.environ.get("NBFC_SOCKET_PATH", "/var/run/nbfc_service.socket"),
                    metavar="PATH", help="socket path (= NBFC_SOCKET_PATH)")
parser.add_argument("--pid",
                    default=os.environ.get("NBFC_PID_FILE", "/var/run/nbfc_service.pid"),
                    metavar="PATH", help="pid file path (= NBFC_PID_FILE)")
parser.add_argument("--log", default="/var/log/nbfc_service.log", metavar="FILE",
                    help="append one line per request (timestamp + JSON, "
                         "default /var/log/nbfc_service.log)")
parser.add_argument("--request-timeout", type=float, default=5.0, metavar="SEC",
                    help="seconds a request may stall mid-message before the "
                         "connection is dropped (default: 5)")
parser.add_argument("--fault", choices=("garbage", "empty"), metavar="MODE",
                    help="answer well-formed status requests with an invalid-JSON "
                         "text or an empty body (frontend crash-robustness tests)")
args = parser.parse_args()

FAN_NAMES = args.fan if args.fan else ["fan0", "fan1"]
CRITICAL_TEMPERATURE = 90.0
SPEED_STEPS = 101
SELECTED_CONFIG_ID = "fake"

SOCKET_PATH = args.socket
PID_PATH = args.pid
LOG_PATH = args.log
READ_ONLY = args.read_only
REQUEST_TIMEOUT = args.request_timeout
FAULT = args.fault

# Per-fan state, mirroring the real daemon's Fan: mode + requestedSpeed.
# auto=True: target follows "thresholds" (fake: 0.0, since temperature is 0);
# requested keeps the last manual value, exactly like Fan_SetAutoSpeed().
fans = [{"requested": 0.0, "auto": True} for _ in FAN_NAMES]

def err(message):
    return {"Error": message}


def cmd_set_fan_speed(msg):
    fan = -1
    speed = None
    for key, val in msg.items():
        if key == "Command":
            continue
        elif key == "Fan":
            if isinstance(val, bool) or not isinstance(val, int):
                return err("Fan: Not an integer")
            if val < 0:
                return err("Fan: Cannot be negative")
            if val >= len(fans):
                return err("Fan: No such fan available")
            fan = val
        elif key == "Speed":
            if isinstance(val, str):
                if val != "auto":
                    return err('Speed: Invalid type. Either float or "auto"')
                speed = -1.0
            elif isinstance(val, bool) or not isinstance(val, (int, float)):
                return err('Speed: Invalid type. Either float or "auto"')
            else:
                # NaN passes every comparison; huge ints overflow float().
                try:
                    speed = float(val)
                except OverflowError:
                    speed = float("nan")
                if not math.isfinite(speed) or speed < 0.0 or speed > 100.0:
                    return err("Speed: Invalid value")
        else:
            return err("Unknown arguments")

    if speed is None:
        return err("Missing argument: Speed")

    for i, f in enumerate(fans):
        if fan == -1 or fan == i:
            if speed == -1.0:
                f["auto"] = True
            else:
                f["auto"] = False
                f["requested"] = speed
    return {"Status": "OK"}


def cmd_status():
    fan_list = []
    for name, f in zip(FAN_NAMES, fans):
        # Fake "threshold manager" at temperature 0 picks the lowest
        # threshold, i.e. 0.0 -- consistent with Temperature: 0.0 below.
        target = 0.0 if f["auto"] else f["requested"]
        fan_list.append({
            "Name": name,
            "Temperature": 0.0,
            "CriticalTemperature": CRITICAL_TEMPERATURE,
            "AutoMode": f["auto"],
            "Critical": False,
            "CurrentSpeed": target,
            "TargetSpeed": target,
            "RequestedSpeed": f["requested"],
            "SpeedSteps": SPEED_STEPS,
        })
    return {
        "PID": os.getpid(),
        "SelectedConfigId": SELECTED_CONFIG_ID,
        "ReadOnly": READ_ONLY,
        "Fans": fan_list,
    }


def peer_uid(conn):
    # Like the real daemon: suspend/resume require a root peer (server.c).
    cred = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                           struct.calcsize("3i"))
    return struct.unpack("3i", cred)[1]


def dispatch(msg, conn):
    if not isinstance(msg, dict):
        return err("Not a JSON object")

    if "Command" not in msg:
        return err('Missing "Command" field')

    command = msg["Command"]
    if not isinstance(command, str):
        return err("Command: Not a string")

    if command == "status":
        if len(msg) > 1:
            return err("Unknown arguments")
        return cmd_status()

    if command == "set-fan-speed":
        return cmd_set_fan_speed(msg)

    if command in ("suspend", "resume"):
        if len(msg) > 1:
            return err("Unknown arguments")
        if peer_uid(conn) != 0:
            return err("This operation requires root")
        return {"Status": "OK"}

    return err("Invalid command")


def respond(conn, response):
    conn.sendall(json.dumps(response).encode() + b"\nEND")


def log_request(raw):
    if LOG_PATH is None:
        return
    try:
        body = json.dumps(json.loads(raw), separators=(",", ":"))
    except ValueError:
        body = raw.decode("utf-8", "replace").replace("\n", "\\n")
    try:
        with open(LOG_PATH, "a") as f:
            f.write(f"{datetime.now().isoformat()} {body}\n")
    except OSError:
        pass  # log path not writable (e.g. non-root); keep serving requests


def handle(conn):
    # The real daemon buffers at most SERVER_MAX_MESSAGE_SIZE (256) bytes and
    # answers "Message too large" once 255 bytes arrived without end marker.
    data = b""
    while b"\nEND" not in data[:255]:
        if len(data) >= 255:
            respond(conn, err("Message too large"))
            return

        chunk = conn.recv(4096)
        if not chunk:
            break

        data += chunk

    # EOF without end marker: the real daemon parses whatever arrived.
    raw = data.split(b"\nEND", 1)[0]
    log_request(raw)

    if FAULT:
        try:
            probe = json.loads(raw)
        except ValueError:
            probe = None
        if (isinstance(probe, dict) and probe.get("Command") == "status"
                and len(probe) == 1):
            body = b"this is not json" if FAULT == "garbage" else b""
            conn.sendall(body + b"\nEND")
            return

    try:
        msg = json.loads(raw)
    except ValueError:
        respond(conn, err("Invalid JSON"))
        return

    respond(conn, dispatch(msg, conn))


def cleanup(signum=None, frame=None):
    for path in (SOCKET_PATH, PID_PATH):
        try:
            os.unlink(path)
        except OSError:
            pass
    sys.exit(0)


def main():
    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    try:
        os.unlink(SOCKET_PATH)
    except OSError:
        pass

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        srv.bind(SOCKET_PATH)
    except OSError as e:
        print(f"fake nbfc: cannot bind {SOCKET_PATH}: {e}", file=sys.stderr)
        sys.exit(1)
    srv.listen()
    os.chmod(SOCKET_PATH, 0o666)  # like the real server (server.c: chmod 0666)

    try:
        with open(PID_PATH, "w") as f:
            f.write(str(os.getpid()))  # like pidfile.c: "%d", no newline
    except OSError as e:
        print(f"fake nbfc: cannot write {PID_PATH}: {e}", file=sys.stderr)
        try:
            os.unlink(SOCKET_PATH)
        except OSError:
            pass
        sys.exit(1)

    print(f"fake nbfc service: socket={SOCKET_PATH} pid={PID_PATH} fans={len(FAN_NAMES)}")
    sys.stdout.flush()

    while True:
        conn, _ = srv.accept()
        conn.settimeout(REQUEST_TIMEOUT)
        try:
            handle(conn)
        except OSError:
            pass
        except Exception as e:
            try:
                print(f"fake nbfc: request failed: {e!r}", file=sys.stderr)
            except OSError:
                pass
        finally:
            conn.close()


if __name__ == "__main__":
    main()