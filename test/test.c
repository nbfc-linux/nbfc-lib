#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "nbfc.h"

int main(int argc, char** argv) {
  struct NBFC_ServiceInfo info;
  struct NBFC_Error error;

  if (argc > 1 && !strcmp(argv[1], "expect-fail")) {
    assert(NBFC_GetServiceStatus(&info, &error) == -1);
    assert(info.buffer == NULL);
    assert(info.fan_count == 0);
    assert(error.code == ENOENT);
    assert(error.message[0]);
    assert(NBFC_SetFanSpeed(0, 50.0f, true, &error) == -1);
    assert(error.code == ENOENT);
    printf("ERROR PATH OK\n");
    return 0;
  }

  if (argc > 1 && !strcmp(argv[1], "expect-daemon-error")) {
    assert(NBFC_SetFanSpeed(0, 50.0f, true, &error) == -1);
    assert(error.code == 0);
    assert(!strcmp(error.message, "mock failure"));
    printf("DAEMON ERROR OK\n");
    return 0;
  }

  if (argc > 1 && !strcmp(argv[1], "expect-timeout")) {
    // Daemon accepts but never answers: SO_RCVTIMEO (3 s) must fire.
    assert(NBFC_GetServiceStatus(&info, &error) == -1);
    assert(error.code == EAGAIN);
    assert(error.message[0]);
    assert(info.buffer == NULL);
    assert(info.fan_count == 0);
    printf("TIMEOUT OK\n");
    return 0;
  }

  if ((argc > 1 && !strcmp(argv[1], "expect-truncated")) ||
      (argc > 1 && !strcmp(argv[1], "expect-garbage")) ||
      (argc > 1 && !strcmp(argv[1], "expect-nonobject")) ||
      (argc > 1 && !strcmp(argv[1], "expect-huge"))) {
    // All four are protocol-level failures: return -1, error.code == 0,
    // a non-empty message naming the problem.
    const char* want;
    if (!strcmp(argv[1], "expect-truncated"))
      want = "incomplete";
    else if (!strcmp(argv[1], "expect-garbage"))
      want = "invalid JSON";
    else if (!strcmp(argv[1], "expect-nonobject"))
      want = "Not a JSON object";
    else
      want = "Response exceeds";
    assert(NBFC_GetServiceStatus(&info, &error) == -1);
    assert(error.code == 0);
    assert(strstr(error.message, want) != NULL);
    assert(info.buffer == NULL);
    assert(info.fan_count == 0);
    printf("PROTOCOL ERROR OK (%s)\n", argv[1]);
    return 0;
  }

  if (argc > 1 && !strcmp(argv[1], "expect-refused")) {
    // Stale socket file, nobody listening: connect() fails with ECONNREFUSED.
    assert(NBFC_GetServiceStatus(&info, &error) == -1);
    assert(error.code == ECONNREFUSED);
    assert(error.message[0]);
    printf("REFUSED OK\n");
    return 0;
  }

  if (argc > 1 && !strcmp(argv[1], "expect-fan-limit")) {
    // Mock sends atoi(argv[2]) fans; the library must cap at NBFC_MAX_FANS.
    int sent = argc > 2 ? atoi(argv[2]) : NBFC_MAX_FANS + 1;
    int expected = sent > NBFC_MAX_FANS ? NBFC_MAX_FANS : sent;
    char last[32];
    assert(NBFC_GetServiceStatus(&info, &error) == 0);
    assert(error.code == 0);
    assert(info.fan_count == expected);
    assert(info.fans[0].name && !strcmp(info.fans[0].name, "f0"));
    snprintf(last, sizeof(last), "f%d", expected - 1);
    assert(info.fans[expected - 1].name && !strcmp(info.fans[expected - 1].name, last));
    NBFC_FreeServiceStatus(&info);
    printf("FAN LIMIT OK\n");
    return 0;
  }

  if (argc > 1 && !strcmp(argv[1], "expect-fans-garbage")) {
    // Mock sends Fans: [1, <valid CPU fan>, 2]: non-object entries must be
    // skipped gracefully, not crash nx_json_get().
    assert(NBFC_GetServiceStatus(&info, &error) == 0);
    assert(error.code == 0);
    assert(info.fan_count == 1);
    assert(info.fans[0].name && !strcmp(info.fans[0].name, "CPU"));
    assert(info.fans[0].temperature == 55.0);
    NBFC_FreeServiceStatus(&info);
    printf("FANS GARBAGE OK\n");
    return 0;
  }

  assert(NBFC_GetServiceStatus(&info, &error) == 0);
  assert(error.code == 0);
  assert(!error.message[0]);
  assert(info.pid == 4242);
  assert(info.selected_config_id && !strcmp(info.selected_config_id, "TestConfig"));
  assert(info.read_only == false);
  assert(info.fan_count == 2);
  assert(info.buffer && info.buffer[0] == '{');

  assert(info.fans[0].name && !strcmp(info.fans[0].name, "CPU"));
  assert(info.fans[0].temperature == 55.0);
  assert(info.fans[0].critical_temperature == 90.0);
  assert(info.fans[0].auto_mode == true);
  assert(info.fans[0].critical == false);
  assert(info.fans[0].current_speed == 40.0);
  assert(info.fans[0].target_speed == 45.0);
  assert(info.fans[0].requested_speed == 50.0);
  assert(info.fans[0].speed_steps == 101);

  assert(info.fans[1].name && !strcmp(info.fans[1].name, "GPU"));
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

  printf("ALL OK\n");
  return 0;
}