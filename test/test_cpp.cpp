// Consumer test: nbfc.h must be usable from C++ unmodified (extern "C"
// guards), and the C API must stay callable as-is from C++ code.
// Kept C++98-clean on purpose: the suite compiles it with -std=c++98
// -Werror as an old-standard gate (no nullptr, no brace-init).
#include <cassert>
#include <cerrno>
#include <cstdio>
#include <cstring>

#include "nbfc.h"

int main(int argc, char** argv) {
  struct NBFC_ServiceInfo info;
  struct NBFC_Error error;

  if (argc > 1 && !std::strcmp(argv[1], "expect-fail")) {
    assert(NBFC_GetServiceStatus(&info, &error) == -1);
    assert(info.buffer == NULL);
    assert(info.fan_count == 0);
    assert(error.code == ENOENT);
    assert(error.message[0]);
    assert(NBFC_SetFanSpeed(0, 50.0f, true, &error) == -1);
    assert(error.code == ENOENT);
    std::printf("ERROR PATH OK\n");
    return 0;
  }

  if (argc > 1 && !std::strcmp(argv[1], "expect-daemon-error")) {
    assert(NBFC_SetFanSpeed(0, 50.0f, true, &error) == -1);
    assert(error.code == 0);
    assert(!std::strcmp(error.message, "mock failure"));
    std::printf("DAEMON ERROR OK\n");
    return 0;
  }

  assert(NBFC_GetServiceStatus(&info, &error) == 0);
  assert(error.code == 0);
  assert(!error.message[0]);
  assert(info.pid == 4242);
  assert(info.selected_config_id && !std::strcmp(info.selected_config_id, "TestConfig"));
  assert(info.read_only == false);
  assert(info.fan_count == 2);
  assert(info.buffer && info.buffer[0] == '{');

  assert(info.fans[0].name && !std::strcmp(info.fans[0].name, "CPU"));
  assert(info.fans[0].temperature == 55.0);
  assert(info.fans[0].critical_temperature == 90.0);
  assert(info.fans[0].auto_mode == true);
  assert(info.fans[0].critical == false);
  assert(info.fans[0].current_speed == 40.0);
  assert(info.fans[0].target_speed == 45.0);
  assert(info.fans[0].requested_speed == 50.0);
  assert(info.fans[0].speed_steps == 101);

  assert(info.fans[1].name && !std::strcmp(info.fans[1].name, "GPU"));
  assert(info.fans[1].temperature == 60.5);
  assert(info.fans[1].auto_mode == false);
  assert(info.fans[1].critical == true);
  assert(info.fans[1].requested_speed == 100.0);

  NBFC_FreeServiceStatus(&info);
  assert(info.buffer == NULL);
  assert(info.fan_count == 0);

  assert(NBFC_SetFanSpeed(0, 42.0f, true, NULL) == 0);
  assert(NBFC_SetFanSpeed(1, -1.0f, true, &error) == 0);
  assert(error.code == 0);

  std::printf("ALL OK\n");
  return 0;
}