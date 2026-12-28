#!/usr/bin/env python3
"""End-to-end test for fake/nbfc_service.py: protocol, validation, in-memory
target speeds, restart reset, and cleanup on SIGINT."""

import json
import os
import signal
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SOCK = os.path.join(HERE, "fake_test.sock")
PIDF = os.path.join(HERE, "fake_test.pid")
FAKE = os.path.join(HERE, "..", "fake", "nbfc_service.py")

failures = []


def check(cond, label):
    print(("OK   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


def start_fake(extra=()):
    p = subprocess.Popen([sys.executable, FAKE, *extra,
                          f"--socket={SOCK}", f"--pid={PIDF}"])
    for _ in range(50):
        if os.path.exists(SOCK):
            break
        time.sleep(0.1)
    return p


def call(payload, path=None):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)  # fail, not hang, if the server wedges
    s.connect(path or SOCK)
    s.sendall(json.dumps(payload).encode() + b"\nEND")
    data = b""
    while b"\nEND" not in data:
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    s.close()
    return json.loads(data.split(b"\nEND", 1)[0])


def call_raw(payload):
    # Sends a raw request body (framing added), for protocol-level cases.
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)  # fail, not hang, if the server wedges
    s.connect(SOCK)
    s.sendall(payload.encode() + b"\nEND")
    data = b""
    while b"\nEND" not in data:
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    s.close()
    return json.loads(data.split(b"\nEND", 1)[0])


def call_bytes(payload):
    # Sends raw request bytes, returns the raw response body (framing stripped).
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    s.connect(SOCK)
    s.sendall(payload)
    data = b""
    while b"\nEND" not in data:
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    s.close()
    return data.split(b"\nEND", 1)[0]


def status():
    return call({"Command": "status"})


def stop(p):
    p.send_signal(signal.SIGINT)
    p.wait(timeout=5)


# --- fresh start: all fans auto (state is in-memory only) -------------------
p = start_fake()

st = status()
check(st.get("PID") == p.pid, "status PID == server pid")
check(st.get("SelectedConfigId") == "fake", "SelectedConfigId")
check(st.get("ReadOnly") is False, "ReadOnly false")
check(len(st.get("Fans", [])) == 2, "2 fans")
check([f["Name"] for f in st["Fans"]] == ["fan0", "fan1"], "fan names")
check(all(f["AutoMode"] for f in st["Fans"]), "fresh: all auto")
check(all(f["RequestedSpeed"] == 0 for f in st["Fans"]), "fresh: requested 0")
check(all(set(f) == {"Name", "Temperature", "CriticalTemperature", "AutoMode",
                     "Critical", "CurrentSpeed", "TargetSpeed", "RequestedSpeed",
                     "SpeedSteps"} for f in st["Fans"]), "fan schema (9 fields)")

# --- set-fan-speed: single fan -------------------------------------------
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": 42}) == {"Status": "OK"},
      "set fan0=42 -> Status OK")
st = status()
check(st["Fans"][0]["RequestedSpeed"] == 42 and not st["Fans"][0]["AutoMode"],
      "fan0: requested 42, auto off")
check(st["Fans"][1]["AutoMode"], "fan1 untouched (auto)")

# --- auto keeps the last manual requested speed (real Fan_SetAutoSpeed) -----
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": "auto"}) == {"Status": "OK"},
      "set fan0 auto -> Status OK")
st = status()
check(st["Fans"][0]["AutoMode"] and st["Fans"][0]["RequestedSpeed"] == 42,
      "fan0: auto on, requested stays 42")

# --- set-fan-speed without Fan applies to all ------------------------------
check(call({"Command": "set-fan-speed", "Speed": 7}) == {"Status": "OK"},
      "set all=7 -> Status OK")
st = status()
check(all(not f["AutoMode"] and f["RequestedSpeed"] == 7 for f in st["Fans"]),
      "all fans: 7, auto off")

# --- validation errors (same messages as the real daemon) -------------------
check(call({"Command": "set-fan-speed", "Fan": 5, "Speed": 1}).get("Error")
      == "Fan: No such fan available", "fan out of range")
check(call({"Command": "set-fan-speed", "Fan": -1, "Speed": 1}).get("Error")
      == "Fan: Cannot be negative", "fan negative")
check(call({"Command": "set-fan-speed", "Fan": 1.5, "Speed": 1}).get("Error")
      == "Fan: Not an integer", "fan not integer")
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": 101}).get("Error")
      == "Speed: Invalid value", "speed > 100")
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": float("nan")}).get("Error")
      == "Speed: Invalid value", "speed NaN")
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": 10 ** 400}).get("Error")
      == "Message too large", "speed huge int (request too large)")
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": 1e999}).get("Error")
      == "Speed: Invalid value", "speed inf")
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": "foo"}).get("Error")
      == 'Speed: Invalid type. Either float or "auto"', "speed wrong type")
check(call({"Command": "set-fan-speed", "Fan": 0}).get("Error")
      == "Missing argument: Speed", "speed missing")
check(call({"Command": "set-fan-speed", "Foo": 1}).get("Error")
      == "Unknown arguments", "unknown key")
check(call({"Command": "nonsense"}).get("Error") == "Invalid command",
      "unknown command")

# --- structural protocol errors: same messages as the real daemon -----------
check(call_raw("").get("Error") == "Invalid JSON", "empty request")
check(call_raw("1").get("Error") == "Not a JSON object", "non-object request")
check(call_raw("{}").get("Error") == 'Missing "Command" field', "missing Command")
check(call_raw('{"Command": 1}').get("Error") == "Command: Not a string",
      "Command not a string")
check(call_raw('{"Command": "status", "x": 1}').get("Error") == "Unknown arguments",
      "status extra key")
check(call_raw('{"Command": "suspend", "x": 1}').get("Error") == "Unknown arguments",
      "suspend extra key (checked before root)")
check(call_raw("x" * 257).get("Error") == "Message too large", "message too large")
if os.geteuid() != 0:
    check(call({"Command": "suspend"}).get("Error") == "This operation requires root",
          "suspend needs root")
    check(call({"Command": "resume"}).get("Error") == "This operation requires root",
          "resume needs root")

# --- SIGINT: cleanup; restart resets everything (no persistent state) --------
stop(p)
check(not os.path.exists(SOCK), "socket removed on SIGINT")
check(not os.path.exists(PIDF), "pid file removed on SIGINT")

p = start_fake()
st = status()
check(all(f["AutoMode"] for f in st["Fans"]), "after restart: all auto (no persistence)")
check(all(f["RequestedSpeed"] == 0 for f in st["Fans"]), "after restart: requested 0")
stop(p)

# --- --fan=NAME: custom fan set -------------------------------------------
p = start_fake(extra=["--fan=CPU", "--fan=GPU", "--fan=SSD"])
st = status()
check([f["Name"] for f in st["Fans"]] == ["CPU", "GPU", "SSD"], "--fan= names")
check(call({"Command": "set-fan-speed", "Fan": 2, "Speed": 33}) == {"Status": "OK"},
      "set fan2 (SSD) = 33")
st = status()
check(st["Fans"][2]["RequestedSpeed"] == 33 and not st["Fans"][2]["AutoMode"],
      "SSD: requested 33, auto off")
check(st["Fans"][0]["AutoMode"] and st["Fans"][1]["AutoMode"], "CPU/GPU untouched (auto)")
check(call({"Command": "set-fan-speed", "Fan": 3, "Speed": 1}).get("Error")
      == "Fan: No such fan available", "fan 3 out of range (3 fans)")
stop(p)
check(not os.path.exists(SOCK), "socket removed (custom-fan run)")

# --- --read-only: status reports ReadOnly; set still works (the real daemon
#     gates only the EC writes, not the command itself) -------------------------
p = start_fake(extra=["--read-only"])
st = status()
check(st.get("ReadOnly") is True, "--read-only: status ReadOnly true")
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": 42}) == {"Status": "OK"},
      "--read-only: set-fan-speed -> Status OK")
st = status()
check(st["Fans"][0]["RequestedSpeed"] == 42 and not st["Fans"][0]["AutoMode"],
      "--read-only: set applied to in-memory state")
stop(p)
check(not os.path.exists(SOCK), "socket removed (read-only run)")

# --- stalled requests must not wedge the server -------------------------------
p = start_fake(extra=["--request-timeout=0.3"])

stalled = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
stalled.connect(SOCK)
stalled.sendall(b'{"Command": "sta')  # partial request, no end marker, held open
time.sleep(0.1)
t0 = time.monotonic()
st = status()
elapsed = time.monotonic() - t0
check(st.get("PID") == p.pid, "partial request: daemon stays responsive")
check(elapsed < 5.0, f"partial request: connection dropped after timeout ({elapsed:.1f}s)")
stalled.close()

silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
silent.connect(SOCK)  # sends nothing at all, held open
t0 = time.monotonic()
st = status()
elapsed = time.monotonic() - t0
check(st.get("PID") == p.pid, "silent request: daemon stays responsive")
check(elapsed < 5.0, f"silent request: connection dropped after timeout ({elapsed:.1f}s)")
silent.close()

check(json.loads(call_bytes(b'\x00\xff\x01\nEND')).get("Error") == "Invalid JSON",
      "binary garbage: Invalid JSON")
stop(p)

# --- NBFC_SOCKET_PATH/NBFC_PID_FILE: the root-free testing recipe -------------
ENV_SOCK = os.path.join(HERE, "fake_env.sock")
ENV_PID = os.path.join(HERE, "fake_env.pid")
env = dict(os.environ)
env["NBFC_SOCKET_PATH"] = ENV_SOCK
env["NBFC_PID_FILE"] = ENV_PID
p = subprocess.Popen([sys.executable, FAKE], env=env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(50):
    if os.path.exists(ENV_SOCK):
        break
    time.sleep(0.1)
check(os.path.exists(ENV_SOCK), "env NBFC_SOCKET_PATH: socket created there")
st = call({"Command": "status"}, path=ENV_SOCK)
check(st.get("PID") == p.pid, "env paths: server serves on the env socket")
try:
    with open(ENV_PID) as f:
        pid_content = f.read()
except OSError:
    pid_content = ""
check(pid_content == str(p.pid), "env NBFC_PID_FILE: pid file written")
stop(p)
check(not os.path.exists(ENV_SOCK) and not os.path.exists(ENV_PID),
      "env paths: cleaned up on SIGINT")

# --- --fault: status doubles for frontend crash-robustness tests -------------
p = start_fake(extra=["--fault=garbage"])
check(call_bytes(b'{"Command": "status"}\nEND') == b"this is not json",
      "--fault=garbage: status answers an invalid-JSON text")
check(call({"Command": "set-fan-speed", "Fan": 0, "Speed": 10}) == {"Status": "OK"},
      "--fault=garbage: other commands unaffected")
check(call_raw('{"Command": "status", "x": 1}').get("Error") == "Unknown arguments",
      "--fault=garbage: structural errors stay faithful")
stop(p)

p = start_fake(extra=["--fault=empty"])
check(call_bytes(b'{"Command": "status"}\nEND') == b"",
      "--fault=empty: status answers an empty body")
stop(p)

print(f"\n{len(failures)} failure(s)" if failures else "\nALL OK")
sys.exit(1 if failures else 0)