"""Mock nbfc_service daemon for the C/C++ consumer tests.

Usage: MOCK_MODE=<mode> python3 mock_daemon.py <socket> <received.jsonl>

Modes (env MOCK_MODE, default "" = normal daemon behaviour):
  ""            status/set-fan-speed against the fixed 2-fan STATUS
  daemon-error  every request answers {"Error": "mock failure"}
  timeout       accept the request, never answer (client SO_RCVTIMEO fires)
  truncated     send half the JSON, then EOF ("empty or incomplete response")
  garbage       send "this is not json\\nEND" ("Received invalid JSON")
  nonobject     send "[1, 2, 3]\\nEND" ("Not a JSON object")
  huge          send 70000 bytes without a usable end marker (hard cap)
  fans=N        status with N generated fans named f0..f(N-1)
  fans-garbage  status with Fans: [1, <valid CPU fan>, 2] (non-objects skipped)
"""
import json, os, socket, sys, time

sock_path = sys.argv[1]
fail_path = sys.argv[2] if len(sys.argv) > 2 else None
mode = os.environ.get("MOCK_MODE", "")

try:
    os.unlink(sock_path)
except FileNotFoundError:
    pass

srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
srv.bind(sock_path)
srv.listen(1)
sys.stderr.write("listening on %s (mode=%r)\n" % (sock_path, mode))
sys.stderr.flush()

STATUS = {
    "PID": 4242,
    "SelectedConfigId": "TestConfig",
    "ReadOnly": False,
    "Fans": [
        {"Name": "CPU", "Temperature": 55.0, "CriticalTemperature": 90.0,
         "AutoMode": True, "Critical": False, "CurrentSpeed": 40.0,
         "TargetSpeed": 45.0, "RequestedSpeed": 50.0, "SpeedSteps": 101},
        {"Name": "GPU", "Temperature": 60.5, "CriticalTemperature": 95.0,
         "AutoMode": False, "Critical": True, "CurrentSpeed": 100.0,
         "TargetSpeed": 100.0, "RequestedSpeed": 100.0, "SpeedSteps": 101},
    ],
}


def fans_status(n):
    return {"PID": 4242, "SelectedConfigId": "TestConfig", "ReadOnly": False,
            "Fans": [{"Name": "f%d" % i, "Temperature": float(i),
                      "CriticalTemperature": 90.0, "AutoMode": True,
                      "Critical": False, "CurrentSpeed": 0.0,
                      "TargetSpeed": 0.0, "RequestedSpeed": 0.0,
                      "SpeedSteps": 101}
                     for i in range(n)]}


def response_for(cmd):
    if cmd.get("Command") == "status":
        if mode.startswith("fans="):
            return fans_status(int(mode.split("=", 1)[1]))
        if mode == "fans-garbage":
            status = dict(STATUS)
            status["Fans"] = [1, STATUS["Fans"][0], 2]
            return status
        return STATUS
    if mode == "daemon-error":
        return {"Error": "mock failure"}
    return {"Status": "OK"}


received = []


def handle(conn):
    buf = b""
    while True:
        data = conn.recv(4096)
        if not data:
            break
        buf += data
        while b"\nEND" in buf:
            line, _, rest = buf.partition(b"\nEND")
            buf = rest
            cmd = json.loads(line)
            received.append(cmd)
            if fail_path:
                with open(fail_path, "w") as fh:
                    fh.write("\n".join(json.dumps(c) for c in received))
            if mode == "timeout":
                # Accept the request, never answer: the client's SO_RCVTIMEO fires.
                time.sleep(60)
            elif mode == "truncated":
                # Send half the response, then EOF: "empty or incomplete".
                conn.sendall(json.dumps(response_for(cmd)).encode()[:40])
                conn.shutdown(socket.SHUT_WR)
                conn.close()
                return
            elif mode == "garbage":
                conn.sendall(b"this is not json\nEND")
            elif mode == "nonobject":
                conn.sendall(b"[1, 2, 3]\nEND")
            elif mode == "huge":
                conn.sendall(b"x" * 70000 + b"\nEND")
            else:
                conn.sendall((json.dumps(response_for(cmd)) + "\nEND").encode())
    conn.close()


while True:
    conn, _ = srv.accept()
    try:
        handle(conn)
    except OSError:
        pass  # client vanished mid-exchange (timeout/huge); keep serving