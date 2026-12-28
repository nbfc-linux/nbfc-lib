#!/usr/bin/env python3

"""Fake `nbfc` client for testing frontends/libraries without hardware.

Mirrors the real nbfc-linux CLI client (src/client.c, src/client/*.c) for
the six most useful commands: start, stop, restart, status, set,
show-variable. Output format, error messages and exit codes follow the
real client:

  - errors go to stderr as "ERROR: <prog>: <msg>", info as "INFO: ..."
  - exit codes: 0 success, 1 runtime failure, 2 command line problem

start/stop/restart manage the fake server (fake/nbfc_service.py in the
build tree, installed as nbfc_service) using the same pidfile
conventions; status/set speak the real daemon protocol over the unix
socket. start/restart's -r|--read-only starts the server in read-only
mode: status reports ReadOnly: true, while set still succeeds -- the real
daemon's read-only mode only skips the hardware writes, not the command.

Fake-specific deviations, deliberate:
- no root check: the fake server does not need root, so start/stop/
  restart work as a regular user
- NBFC_SOCKET_PATH / NBFC_PID_FILE override the daemon paths (defaults:
  /var/run/nbfc_service.socket and /var/run/nbfc_service.pid)
- start waits up to 3s for the pidfile so bind failures surface like the
  real client's WEXITSTATUS passthrough; stop waits up to 2s for the
  daemon to exit so stop/start cycles are race-free (the real client
  returns right after SIGINT)
- status has no -w|--watch; `nbfc help` is not a command
- start launches the server with its default fans (fan0/fan1); run the
  server directly for --fan/--log
- the server is looked up next to this file: nbfc_service when installed
  via install-fake, fake/nbfc_service.py in the build tree
- daemon responses are assumed well-formed (no deep field validation like
  the real client's ServiceInfo_ValidateFields)

Usage: ./fake/nbfc.py COMMAND ... from the build tree, or
"make install-fake" to put `nbfc` and `nbfc_service` in PATH so GUIs
find them there.
"""

import json
import math
import os
import signal
import socket
import subprocess
import sys
import time

VERSION = "1.0.0"  # keep in sync with the Makefile

SOCKET_PATH = os.environ.get("NBFC_SOCKET_PATH", "/var/run/nbfc_service.socket")
PID_FILE = os.environ.get("NBFC_PID_FILE", "/var/run/nbfc_service.pid")
CONFIG_FILE = "/etc/nbfc/nbfc.json"
MODEL_CONFIGS_DIR = "/usr/share/nbfc/configs"

EXIT_SUCCESS = 0
EXIT_FAILURE = 1
EXIT_CMDLINE = 2

INT_MAX = 2**31 - 1

PROGRAM_NAME = os.path.basename(sys.argv[0])

MAIN_HELP_TEXT = """\
Usage: nbfc [-h] [--version] COMMAND [...]

NoteBook FanControl CLI Client (fake, for testing without hardware)

Optional arguments:
  -h, --help            Show this help message and exit
  --version             Show program's version number and exit

Service control commands:
    start               Start the service
    stop                Stop the service
    restart             Restart the service
    status              Show the service status
    set                 Control fan speed
    show-variable       Show a compile-time variable
"""

START_HELP_TEXT = """\
Usage: nbfc start [-h] [-r]

Start the NBFC service.

Optional arguments:
  -r, --read-only       Start in read-only mode
  -h, --help            Show this help message and exit
"""

RESTART_HELP_TEXT = """\
Usage: nbfc restart [-h] [-r]

Restart the NBFC service.

Optional arguments:
  -r, --read-only       Restart in read-only mode
  -h, --help            Show this help message and exit
"""

STOP_HELP_TEXT = """\
Usage: nbfc stop [-h]

Stop the NBFC service.

Optional arguments:
  -h, --help            Show this help message and exit
"""

STATUS_HELP_TEXT = """\
Usage: nbfc status [-h] (-a | -s | -f FAN INDEX)

Show status about the NBFC service.

Optional arguments:
  -h, --help            Show this help message and exit
  -a, --all             Show service and fan status (default)
  -s, --service         Show service status
  -f FAN INDEX, --fan FAN INDEX (zero based)
                        Show fan status
  -j, --json            Show the raw status as JSON
"""

SET_HELP_TEXT = """\
Usage: nbfc set [-h] (-a | -s PERCENT) [-f FAN INDEX]

Set the speed of fans.

If -f|--fan is not given, apply speed to all available fans.

Optional arguments:
  -h, --help            Show this help message and exit
  -a, --auto            Set fan speed to profile-based control
  -s PERCENT, --speed PERCENT
                        Set fan speed to PERCENT
  -f FAN INDEX, --fan FAN INDEX
                        Fan index (zero based)
"""

SHOW_VARIABLE_HELP_TEXT = """\
Usage: nbfc show-variable [-h] VARIABLE

Show a compile-time variable.

Optional arguments:
  -h, --help            Show this help message and exit
"""

HELP_TEXTS = {
    "start": START_HELP_TEXT,
    "stop": STOP_HELP_TEXT,
    "restart": RESTART_HELP_TEXT,
    "status": STATUS_HELP_TEXT,
    "set": SET_HELP_TEXT,
    "show-variable": SHOW_VARIABLE_HELP_TEXT,
}

# Option keys per command (short and long spellings), cli99-style: every
# command's option set includes Main_CommandLine (-h, --help, --version).
COMMAND_OPTIONS = {
    "start":   {"-h": "help", "--help": "help", "--version": "version",
                "-r": "read_only", "--read-only": "read_only"},
    "stop":    {"-h": "help", "--help": "help", "--version": "version"},
    "restart": {"-h": "help", "--help": "help", "--version": "version",
                "-r": "read_only", "--read-only": "read_only"},
    "status":  {"-h": "help", "--help": "help", "--version": "version",
                "-a": "all", "--all": "all",
                "-s": "service", "--service": "service",
                "-f": "fan", "--fan": "fan",
                "-j": "json", "--json": "json"},
    "set":     {"-h": "help", "--help": "help", "--version": "version",
                "-a": "auto", "--auto": "auto",
                "-s": "speed", "--speed": "speed",
                "-f": "fan", "--fan": "fan"},
    "show-variable": {"-h": "help", "--help": "help", "--version": "version"},
}

NEEDS_ARG = {"fan", "speed"}
OPTSTRINGS = {"fan": "-f|--fan", "speed": "-s|--speed"}
POSITIONAL_ARGS = {"show-variable": 1}


def log_error(message):
    sys.stderr.write("ERROR: %s: %s\n" % (PROGRAM_NAME, message))


def log_info(message):
    sys.stderr.write("INFO: %s: %s\n" % (PROGRAM_NAME, message))


def str_from_bool(value):
    return "true" if value else "false"


def parse_number(s, min_val, max_val):
    """Mirror of src/parse_number.h. Returns (value, error_message)."""
    sign = 1
    if s[:1] in ("+", "-"):
        if s[0] == "-":
            sign = -1
        s = s[1:]
    base = 10
    zero = False
    if s[:1] == "0":
        s = s[1:]
        if s == "":
            zero = True
        elif s[:1] in ("b", "B"):
            base = 2
            s = s[1:]
        elif s[:1] in ("x", "X"):
            base = 16
            s = s[1:]
        else:
            return 0, "octal values not supported"
    if zero:
        val = 0
    elif s == "":
        return 0, "Invalid argument"
    else:
        digits = {2: "01", 16: "0123456789abcdefABCDEF"}.get(base, "0123456789")
        if any(c not in digits for c in s):
            return 0, "Invalid argument"
        val = int(s, base)
    val *= sign
    if val > 2**63 - 1:
        return 0, "Numeric result not representable"
    if val < min_val:
        return 0, "value too small"
    if val > max_val:
        return 0, "value too large"
    return val, None


def parse_double(s, min_val, max_val):
    """Mirror of src/parse_double.h. Returns (value, error_message)."""
    try:
        val = float(s)
    except ValueError:
        return 0.0, "Invalid argument"
    if val != val:  # NaN
        return 0.0, "value is not a number"
    if math.isinf(val) and s.strip().lower() not in (
            "inf", "infinity", "+inf", "+infinity", "-inf", "-infinity"):
        return 0.0, "Numeric result not representable"
    if val < min_val:
        return 0.0, "value too small"
    if val > max_val:
        return 0.0, "value too large"
    return val, None


def service_get_pid():
    """Mirror of Service_GetPID in client/service_control.c."""
    try:
        with open(PID_FILE) as f:
            buf = f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        log_error("Failed to read the pid file: %s: %s" % (PID_FILE, e.strerror))
        sys.exit(EXIT_FAILURE)
    pid, err = parse_number(buf.split("\n", 1)[0], 2, INT_MAX)
    if err:
        log_error("Failed to read the pid file: %s: %s" % (PID_FILE, err))
        sys.exit(EXIT_FAILURE)
    return pid


def find_server_script():
    here = os.path.dirname(os.path.realpath(os.path.abspath(__file__)))
    for candidate in (
        os.path.join(here, "nbfc_service"),
        os.path.join(here, "nbfc_service.py"),
    ):
        if os.path.isfile(candidate):
            return candidate
    return None


def service_start(read_only):
    """Mirror of Service_Start in client/service_control.c."""
    pid = service_get_pid()
    if pid is not None:
        log_info("Service already running (pid: %d, pidfile: %s)" % (pid, PID_FILE))
        return EXIT_SUCCESS
    script = find_server_script()
    if script is None:
        log_error("Can't run nbfc_service, make sure the binary is installed")
        return EXIT_FAILURE
    argv = [sys.executable, script, "--socket", SOCKET_PATH, "--pid", PID_FILE]
    if read_only:
        argv.append("--read-only")
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as e:
        log_error("Failed to start process: %s" % e.strerror)
        return EXIT_FAILURE
    # The real client trusts system()'s exit status; the fake waits for the
    # pidfile so bind failures surface like the real WEXITSTATUS passthrough.
    deadline = time.monotonic() + 3.0
    while True:
        if os.path.exists(PID_FILE):
            return EXIT_SUCCESS
        if proc.poll() is not None:
            break
        if time.monotonic() >= deadline:
            log_error("Timed out waiting for pid file: %s" % PID_FILE)
            return EXIT_FAILURE
        time.sleep(0.05)
    err_out = b""
    if proc.stderr is not None:
        try:
            err_out = proc.stderr.read()
        except OSError:
            err_out = b""
    message = err_out.decode("utf-8", "replace").strip()
    if message:
        log_error(message)
    else:
        log_error("%s exited with status %d" % (os.path.basename(script), proc.returncode))
    rc = proc.returncode
    if rc is None or rc <= 0:
        return EXIT_FAILURE
    return rc


def service_stop():
    """Mirror of Service_Stop in client/service_control.c."""
    pid = service_get_pid()
    if pid is None:
        # Service not running is not an error for stop (like the real client).
        log_error("Service not running")
        return EXIT_SUCCESS
    log_info("Killing nbfc_service (%d)" % pid)
    try:
        os.kill(pid, signal.SIGINT)
    except OSError as e:
        log_error("Failed to kill nbfc_service process (%d): %s" % (pid, e.strerror))
        return EXIT_FAILURE
    # Fake-specific: wait for the daemon to clean up socket + pidfile so
    # stop/start cycles are race-free. The real client returns immediately.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    if os.path.exists(PID_FILE):
        try:
            os.unlink(PID_FILE)
        except OSError:
            pass
    return EXIT_SUCCESS


def service_restart(read_only):
    """Mirror of Service_Restart in client/service_control.c."""
    service_stop()
    time.sleep(1.0)
    return service_start(read_only)


def daemon_communicate(msg):
    """Mirror of Protocol_SendJson/Protocol_ReceiveJson over the unix socket."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(SOCKET_PATH)
    except OSError as e:
        log_error("%s: connect(): %s" % (SOCKET_PATH, e.strerror))
        sys.exit(EXIT_FAILURE)
    try:
        sock.sendall(json.dumps(msg, separators=(",", ":")).encode() + b"\nEND")
        data = b""
        while b"\nEND" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        text = data.split(b"\nEND", 1)[0]
        try:
            return json.loads(text)
        except ValueError:
            log_error("Invalid JSON in service response")
            sys.exit(EXIT_FAILURE)
    except OSError as e:
        log_error("%s: communication failed: %s" % (SOCKET_PATH, e.strerror))
        sys.exit(EXIT_FAILURE)
    finally:
        sock.close()


def service_info():
    """Mirror of ServiceInfo_TryLoad in client/service_control.c."""
    resp = daemon_communicate({"Command": "status"})
    if not isinstance(resp, dict):
        log_error("Not a JSON object")
        sys.exit(EXIT_FAILURE)
    if "Error" in resp:
        text = resp["Error"]
        if not isinstance(text, str):
            log_error("'Error' is not a string")
            sys.exit(EXIT_FAILURE)
        log_error(text)
        sys.exit(EXIT_FAILURE)
    return resp


def status_show(opts):
    """Mirror of Status_Print in client/cmd_status.c."""
    if opts.get("json"):
        sys.stdout.write(json.dumps(service_info(), indent=2) + "\n")
        return EXIT_SUCCESS
    all_ = opts.get("all", False)
    service = opts.get("service", False)
    fans = opts.get("fans", [])
    if not service and not all_ and not fans:
        all_ = True

    info = service_info()

    out = []
    if all_ or service:
        out.append(
            "Read-only                : %s\n"
            "Selected Config Name     : %s\n"
            % (str_from_bool(info["ReadOnly"]), info["SelectedConfigId"])
        )
    if all_:
        for fan in info["Fans"]:
            out.append("\n" + fan_block(fan))
    else:
        fan_count = len(info["Fans"])
        for index in fans:
            if index >= fan_count:
                log_error("Fan number %d not found! (Fan indexes count from zero!)" % index)
                return EXIT_FAILURE
            out.append("\n" + fan_block(info["Fans"][index]))
    sys.stdout.write("".join(out))
    return EXIT_SUCCESS


def fan_block(fan):
    return (
        "Fan Display Name         : %s\n"
        "Temperature              : %.2f\n"
        "Critical Temperature     : %.2f\n"
        "Auto Control Enabled     : %s\n"
        "Critical Mode Enabled    : %s\n"
        "Current Fan Speed        : %.2f\n"
        "Target Fan Speed         : %.2f\n"
        "Fan Speed Steps          : %d\n"
        % (
            fan["Name"],
            fan["Temperature"],
            fan["CriticalTemperature"],
            str_from_bool(fan["AutoMode"]),
            str_from_bool(fan["Critical"]),
            fan["CurrentSpeed"],
            fan["TargetSpeed"],
            fan["SpeedSteps"],
        )
    )


def show_variable(variable):
    """Mirror of ShowVariable in client/cmd_show_variable.c."""
    if variable is None:
        log_error("Missing argument: VARIABLE")
        return EXIT_CMDLINE
    key = variable.lower()
    if key == "socket_file":
        value = SOCKET_PATH
    elif key == "pid_file":
        value = PID_FILE
    elif key == "config_file":
        value = CONFIG_FILE
    elif key == "model_configs_dir":
        value = MODEL_CONFIGS_DIR
    else:
        log_error('Unknown variable "%s". Choose from "config_file", '
                  '"socket_file", "pid_file", "model_configs_dir"' % variable)
        return EXIT_FAILURE
    sys.stdout.write(value + "\n")
    return EXIT_SUCCESS


def set_fan(opts):
    """Mirror of Set in client/cmd_set.c."""
    auto = opts.get("auto", False)
    speed = opts.get("speed")  # None: neither -a nor -s given
    if not auto and speed is None:
        sys.stdout.write(SET_HELP_TEXT)
        return EXIT_CMDLINE
    if service_get_pid() is None:
        log_error("Service not running")
        return EXIT_FAILURE

    msg = {"Command": "set-fan-speed"}
    fan = opts.get("fan")
    if fan is not None:
        msg["Fan"] = fan
    msg["Speed"] = "auto" if auto else speed

    resp = daemon_communicate(msg)
    if not isinstance(resp, dict):
        log_error("Not a JSON object")
        return EXIT_FAILURE
    if "Error" in resp:
        text = resp["Error"]
        if not isinstance(text, str):
            log_error('"Error" is not a string')
            return EXIT_FAILURE
        log_error("Service returned: %s" % text)
        return EXIT_FAILURE
    if "Status" not in resp:
        log_error("Missing status in JSON output")
        return EXIT_FAILURE
    status = resp["Status"]
    if not isinstance(status, str):
        log_error("Status: not a JSON string")
        return EXIT_FAILURE
    if status != "OK":
        log_error("Status != OK")
        return EXIT_FAILURE
    return EXIT_SUCCESS


def apply_option(cmd, opts, key, val=None):
    """Mirror of the cli99 option handlers in client.c.

    Returns an error tuple (message, exit_code) or None."""
    if key == "help":
        opts["help"] = True
    elif key == "version":
        opts["version"] = True
    elif key == "read_only":
        opts["read_only"] = True
    elif key == "all":
        opts["all"] = True
    elif key == "service":
        opts["service"] = True
    elif key == "json":
        opts["json"] = True
    elif key == "auto":
        if opts.get("speed") is not None or opts.get("auto"):
            return ("Options -a|--auto or -s|--speed may only be specified once",
                    EXIT_CMDLINE)
        opts["auto"] = True
    elif key == "speed":
        if opts.get("speed") is not None or opts.get("auto"):
            return ("Options -a|--auto or -s|--speed may only be specified once",
                    EXIT_CMDLINE)
        v, err = parse_double(val, 0.0, 100.0)
        if err:
            return ("-s|--speed: %s: %s" % (err, val), EXIT_CMDLINE)
        opts["speed"] = v
    elif key == "fan":
        if cmd == "set" and "fan" in opts:
            return ("Option -f|--fan may only be specified once", EXIT_CMDLINE)
        v, err = parse_number(val, 0, INT_MAX)
        if err:
            return ("-f|--fan: %s: %s" % (err, val), EXIT_CMDLINE)
        if cmd == "set":
            opts["fan"] = v
        else:
            fan_list = opts.setdefault("fans", [])
            if v not in fan_list:
                fan_list.append(v)
    return None


def parse_command_args(cmd, args):
    """cli99-style option parsing for one command.

    Returns (opts, error); error is None or (message, exit_code)."""
    table = COMMAND_OPTIONS[cmd]
    opts = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a[:2] == "--":
            name, sep, inline = a.partition("=")
            key = table.get(name)
            if key is None or (key not in NEEDS_ARG and sep):
                return opts, ("Unrecognized option: %s" % a, EXIT_CMDLINE)
            if key in NEEDS_ARG:
                if sep:
                    val = inline
                else:
                    i += 1
                    if i >= len(args):
                        return opts, ("Missing argument: %s" % OPTSTRINGS[key],
                                      EXIT_CMDLINE)
                    val = args[i]
                err = apply_option(cmd, opts, key, val)
            else:
                err = apply_option(cmd, opts, key)
                if key in ("help", "version"):
                    return opts, None
            if err:
                return opts, err
        elif a[:1] == "-" and len(a) > 1:
            j = 1
            while j < len(a):
                short = "-" + a[j]
                key = table.get(short)
                if key is None:
                    return opts, ("Unrecognized option: %s" % short, EXIT_CMDLINE)
                if key in NEEDS_ARG:
                    val = a[j + 1:]
                    if not val:
                        i += 1
                        if i >= len(args):
                            return opts, ("Missing argument: %s" % OPTSTRINGS[key],
                                          EXIT_CMDLINE)
                        val = args[i]
                    err = apply_option(cmd, opts, key, val)
                    if err:
                        return opts, err
                    break
                err = apply_option(cmd, opts, key)
                if err:
                    return opts, err
                if key in ("help", "version"):
                    return opts, None
                j += 1
        else:
            # Positional arguments: only commands listed in POSITIONAL_ARGS
            # accept them; the (single) value lands in opts["variable"].
            if cmd not in POSITIONAL_ARGS or "variable" in opts:
                return opts, ("Unrecognized positional argument: %s" % a,
                              EXIT_CMDLINE)
            opts["variable"] = a
        i += 1
    return opts, None


def main():
    args = sys.argv[1:]
    if not args:
        sys.stdout.write(MAIN_HELP_TEXT)
        return EXIT_CMDLINE

    # Global options before the command (cli99's Main_CommandLine).
    cmd = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-h", "--help"):
            sys.stdout.write(MAIN_HELP_TEXT)
            return EXIT_SUCCESS
        if a == "--version":
            sys.stdout.write("nbfc %s\n" % VERSION)
            return EXIT_SUCCESS
        if a[:1] == "-":
            log_error("Unrecognized option: %s" % a)
            return EXIT_CMDLINE
        cmd = a
        i += 1
        break

    if cmd not in COMMAND_OPTIONS:
        log_error("Invalid command: %s" % cmd)
        return EXIT_CMDLINE

    opts, err = parse_command_args(cmd, args[i:])
    if err:
        log_error(err[0])
        return err[1]
    if opts.get("version"):
        sys.stdout.write("nbfc %s\n" % VERSION)
        return EXIT_SUCCESS
    if opts.get("help"):
        sys.stdout.write(HELP_TEXTS[cmd])
        return EXIT_SUCCESS

    if cmd == "start":
        return service_start(opts.get("read_only", False))
    if cmd == "stop":
        return service_stop()
    if cmd == "restart":
        return service_restart(opts.get("read_only", False))
    if cmd == "status":
        return status_show(opts)
    if cmd == "show-variable":
        return show_variable(opts.get("variable"))
    return set_fan(opts)


if __name__ == "__main__":
    sys.exit(main())
