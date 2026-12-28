#!/usr/bin/env python3
"""End-to-end test for fake/nbfc.py (the fake client): show-variable,
status --json, and a client-managed start/status/stop cycle against the fake
server. Uses the NBFC_SOCKET_PATH/NBFC_PID_FILE env overrides so it runs
root-free."""

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SOCK = os.path.join(HERE, "nbfc_client_test.sock")
PIDF = os.path.join(HERE, "nbfc_client_test.pid")
CLIENT = os.path.join(HERE, "..", "fake", "nbfc.py")

failures = []


def check(cond, label):
    print(("OK   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


def run_client(*args):
    env = dict(os.environ)
    env["NBFC_SOCKET_PATH"] = SOCK
    env["NBFC_PID_FILE"] = PIDF
    return subprocess.run([sys.executable, CLIENT, *args],
                          capture_output=True, text=True, env=env)


# --- show-variable: does not need a running server --------------------------
r = run_client("show-variable", "socket_file")
check(r.returncode == 0 and r.stdout.strip() == SOCK,
      "show-variable socket_file == test socket path")

r = run_client("show-variable", "CONFIG_FILE")
check(r.returncode == 0 and r.stdout.strip() != "",
      "show-variable CONFIG_FILE (uppercase, case-insensitive)")

r = run_client("show-variable", "bogus")
check(r.returncode == 1 and 'Unknown variable "bogus"' in r.stderr,
      "show-variable bogus -> exit 1 + Unknown variable")

r = run_client("show-variable")
check(r.returncode == 2 and "Missing argument: VARIABLE" in r.stderr,
      "show-variable without argument -> exit 2 + Missing argument")

# --- client-managed daemon: start, status --json, stop ----------------------
r = run_client("start")
check(r.returncode == 0, "client start rc 0")

r = run_client("status", "--json")
check(r.returncode == 0, "status --json rc 0")
try:
    data = json.loads(r.stdout)
    ok = True
except ValueError:
    data = None
    ok = False
check(ok, "status --json parses as JSON")
if data is not None:
    fans = data.get("Fans")
    check(isinstance(fans, list) and len(fans) > 0, "Fans is a non-empty list")
    if isinstance(fans, list) and fans:
        check(all(k in fans[0] for k in ("Name", "AutoMode", "RequestedSpeed",
                                         "CurrentSpeed", "SpeedSteps")),
              "Fans[0] has Name/AutoMode/RequestedSpeed/CurrentSpeed/SpeedSteps")

r = run_client("stop")
check(r.returncode == 0, "client stop rc 0")

# --- regression: human status + a clean start/stop cycle ---------------------
r = run_client("start")
check(r.returncode == 0, "cycle: start rc 0")
r = run_client("status")
check(r.returncode == 0 and "Fan Display Name" in r.stdout,
      "human status still works (regression)")
r = run_client("stop")
check(r.returncode == 0, "cycle: stop rc 0")

# --- read-only: start -r, status reports it, set still succeeds ----------------
r = run_client("start", "-r")
check(r.returncode == 0, "read-only: start -r rc 0")

r = run_client("status", "--json")
ro = None
try:
    ro = json.loads(r.stdout)
except ValueError:
    pass
check(r.returncode == 0 and ro is not None and ro.get("ReadOnly") is True,
      "read-only: status --json reports ReadOnly true")

r = run_client("status")
check(r.returncode == 0 and "Read-only                : true" in r.stdout,
      "read-only: human status shows Read-only: true")

r = run_client("set", "-s", "50")
check(r.returncode == 0,
      "read-only: set succeeds (the real daemon only skips the EC writes)")

r = run_client("status", "--json")
try:
    ro = json.loads(r.stdout)
except ValueError:
    ro = {}
check(ro.get("Fans", [{}])[0].get("RequestedSpeed") == 50,
      "read-only: set applied to in-memory state")

r = run_client("stop")
check(r.returncode == 0, "read-only: stop rc 0")

print(f"\n{len(failures)} failure(s)" if failures else "\nALL OK")
sys.exit(1 if failures else 0)