#!/bin/bash
# Consumer test suite for libnbfc: error paths, protocol failures, limits,
# C++11 and C++98 consumers. Exit code reflects every section.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
LIB="$(cd "$HERE/.." && pwd)"
cd "$HERE"
export PATH="$HERE/bin:$PATH"
rm -f test.sock received.jsonl  # stale artifacts from a previous run

cc -O2 -Wall -Wextra -I"$LIB" test.c -L"$LIB" -lnbfc -Wl,-rpath,"$LIB" -o test || exit 1

FAILED=0
MOCK_PID=""

start_mock() {  # $1: MOCK_MODE ("" = normal); binds test.sock, waits until ready
  rm -f test.sock
  MOCK_MODE="$1" python3 mock_daemon.py "$HERE/test.sock" "$HERE/received.jsonl" 2>/dev/null &
  MOCK_PID=$!
  for i in $(seq 1 50); do [ -S test.sock ] && break; sleep 0.1; done
}

stop_mock() {
  if [ -n "$MOCK_PID" ]; then
    kill "$MOCK_PID" 2>/dev/null
    wait "$MOCK_PID" 2>/dev/null
  fi
  MOCK_PID=""
}

section() {  # run a consumer binary, echo its exit code, aggregate failures
  echo "--- $1"
  shift
  "$@"
  local rc=$?
  echo "exit=$rc"
  [ $rc -ne 0 ] && FAILED=1
  return 0
}

section "1) Error path (no daemon, ENOENT expected)" ./test expect-fail
start_mock ""
section "2) Happy path against mock daemon" ./test
echo "received:"
cat received.jsonl
stop_mock

start_mock daemon-error
section "3) Daemon error path (MOCK_MODE=daemon-error)" ./test expect-daemon-error
stop_mock

start_mock timeout
section "4) Timeout" ./test expect-timeout
stop_mock

start_mock truncated
section "5) Truncated response" ./test expect-truncated
stop_mock

start_mock garbage
section "6) Garbage response" ./test expect-garbage
stop_mock

start_mock nonobject
section "7) JSON not an object" ./test expect-nonobject
stop_mock

start_mock huge
section "8) Hard-Cap" ./test expect-huge
stop_mock

rm -f test.sock
python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.bind(sys.argv[1])' "$HERE/test.sock"
section "9) ECONNREFUSED" ./test expect-refused
rm -f test.sock

start_mock fans=257
section "10) Fan limit" ./test expect-fan-limit 257
stop_mock

start_mock fans-garbage
section "11) Fan entries not objects" ./test expect-fans-garbage
stop_mock

echo "--- 12) C++-Consumer (g++ -Wall -Wextra -std=c++11, extern \"C\")"
rm -f test.sock
c++ -O2 -Wall -Wextra -std=c++11 -I"$LIB" test_cpp.cpp -L"$LIB" -lnbfc -Wl,-rpath,"$LIB" -o test_cpp || exit 1
section "12) C++ consumer error path" ./test_cpp expect-fail

echo "--- 13) C++ consumer happy path"
start_mock ""
section "13) C++ consumer happy path" ./test_cpp
stop_mock

echo "--- 14) C++ consumer daemon error path"
start_mock daemon-error
section "14) C++ consumer daemon error path" ./test_cpp expect-daemon-error
stop_mock

echo "--- 15) C++98-Gate (-std=c++98 -Werror)"
rm -f test.sock
c++ -O2 -Wall -Wextra -Werror -std=c++98 -I"$LIB" test_cpp.cpp -L"$LIB" -lnbfc -Wl,-rpath,"$LIB" -o test_cpp98 || exit 1
section "15) C++98 error path" ./test_cpp98 expect-fail
start_mock ""
section "15) C++98 happy path" ./test_cpp98
stop_mock

echo "--- sizeof sun_path vs. NBFC_SocketPath"
cat > /tmp/sizechk.c <<'EOF'
#include <stdio.h>
#include <sys/un.h>
int main(void) {
  printf("sun_path=%zu\n", sizeof(((struct sockaddr_un *) NULL)->sun_path));
  return 0;
}
EOF
cc /tmp/sizechk.c -o /tmp/sizechk && /tmp/sizechk
nm "$LIB/libnbfc.so" | grep -c ' T ' ; nm "$LIB/libnbfc.so" | awk '$3 ~ /^[Tt]$/ {print $3}' | sort

[ $FAILED -eq 0 ] || exit 1