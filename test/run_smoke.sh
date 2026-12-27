#!/bin/bash
# End-to-end: nbfc-lib (C) -> fake `nbfc` shim -> fake/nbfc_service.py
# (in-memory state, cleanup on SIGINT). Exit code reflects all checks.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
LIB="$(cd "$HERE/.." && pwd)"
cd "$HERE"
export PATH="$HERE/bin:$PATH"

FAILED=0
rm -f test.sock fake.pid received.jsonl

python3 "$LIB/fake/nbfc_service.py" --socket="$HERE/test.sock" --pid="$HERE/fake.pid" --fan=CPU --fan=GPU &
FAKE_PID=$!
for i in $(seq 1 50); do [ -S test.sock ] && break; sleep 0.1; done

cc -O2 -Wall -Wextra -I"$LIB" smoke_fake.c -L"$LIB" -lnbfc -Wl,-rpath,"$LIB" -o smoke_fake || exit 1
./smoke_fake
SMOKE_RC=$?

kill -INT $FAKE_PID 2>/dev/null
wait $FAKE_PID 2>/dev/null

echo "-- after SIGINT:"
[ ! -S test.sock ] && echo "OK   socket removed" || { echo "FAIL socket still there"; FAILED=1; }
[ ! -f fake.pid ] && echo "OK   pid file removed" || { echo "FAIL pid file still there"; FAILED=1; }

# restart resets everything to auto: no persistent state
python3 "$LIB/fake/nbfc_service.py" --socket="$HERE/test.sock" --pid="$HERE/fake.pid" --fan=CPU --fan=GPU &
FAKE_PID=$!
for i in $(seq 1 50); do [ -S test.sock ] && break; sleep 0.1; done
./smoke_fake > /tmp/smoke_restart.out 2>&1
RC=$?
[ $RC -eq 0 ] && echo "OK   restart: all fans auto (no persistent state)" || { echo "FAIL restart:"; cat /tmp/smoke_restart.out; FAILED=1; }
kill -INT $FAKE_PID 2>/dev/null
wait $FAKE_PID 2>/dev/null
rm -f test.sock fake.pid

exit $((SMOKE_RC | RC | FAILED))