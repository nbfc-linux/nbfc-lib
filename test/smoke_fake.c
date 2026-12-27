#include <nbfc.h>
#include <stdio.h>

static int failures = 0;

static void check(int cond, const char* label) {
  printf("%s %s\n", cond ? "OK  " : "FAIL", label);
  if (!cond)
    failures++;
}

static void print_status(const char* what, struct NBFC_ServiceInfo* info, struct NBFC_Error* error) {
  printf("-- %s: ret-pid=%d config=%s read_only=%d fans=%d (error.code=%d msg=[%s])\n",
         what, info->pid, info->selected_config_id ? info->selected_config_id : "(null)",
         (int) info->read_only, info->fan_count, error->code, error->message);
  for (int i = 0; i < info->fan_count; i++) {
    struct NBFC_FanInfo* f = &info->fans[i];
    printf("   fan[%d] %s: auto=%d requested=%.1f target=%.1f current=%.1f temp=%.1f crit_temp=%.1f steps=%d critical=%d\n",
           i, f->name ? f->name : "(null)", (int) f->auto_mode, f->requested_speed,
           f->target_speed, f->current_speed, f->temperature, f->critical_temperature,
           f->speed_steps, (int) f->critical);
  }
}

int main(void) {
  struct NBFC_ServiceInfo info = {0};
  struct NBFC_Error error = {0};
  int r;

  r = NBFC_GetServiceStatus(&info, &error);
  check(r == 0 && error.code == 0, "GetServiceStatus against fake daemon");
  check(info.pid > 0, "pid from fake daemon");
  check(info.fan_count == 2, "fan_count == 2");
  check(info.fan_count == 2 && info.fans[0].auto_mode && info.fans[1].auto_mode, "fresh: all auto");
  print_status("fresh", &info, &error);
  NBFC_FreeServiceStatus(&info);

  r = NBFC_SetFanSpeed(0, 42.0f, true, &error);
  check(r == 0 && error.code == 0 && error.message[0] == 0, "SetFanSpeed(0, 42)");
  r = NBFC_GetServiceStatus(&info, &error);
  check(r == 0 && info.fan_count == 2 && !info.fans[0].auto_mode && info.fans[0].requested_speed == 42.0,
        "status: fan0 requested 42, auto off");
  check(r == 0 && info.fans[1].auto_mode, "status: fan1 still auto");
  print_status("after set fan0=42", &info, &error);
  NBFC_FreeServiceStatus(&info);

  r = NBFC_SetFanSpeed(1, 55.0f, true, &error);
  check(r == 0, "SetFanSpeed(1, 55)");
  r = NBFC_SetFanSpeed(0, -1.0f, true, &error);
  check(r == 0, "SetFanSpeed(0, -1) -> auto");
  r = NBFC_GetServiceStatus(&info, &error);
  check(r == 0 && info.fans[0].auto_mode && info.fans[1].auto_mode == false && info.fans[1].requested_speed == 55.0,
        "status: fan0 auto, fan1 = 55");
  print_status("after fan0=auto, fan1=55", &info, &error);
  NBFC_FreeServiceStatus(&info);

  r = NBFC_SetFanSpeed(9, 10.0f, true, &error);
  check(r == -1 && error.code == 0 && error.message[0] != 0, "SetFanSpeed(9, ..) -> daemon error");
  printf("   error was: code=%d msg=[%s]\n", error.code, error.message);

  printf("\n%d failure(s)\n", failures);
  return failures ? 1 : 0;
}