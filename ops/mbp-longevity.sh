#!/usr/bin/env bash
# Round 32 Q4 (owner, 2026-12-10): keep the 2015 MBP cool and let the battery/charger throttle it if needed.
# - turbo off: CPU capped at its 2.7 GHz base clock
# - BD PROCHOT on (MSR 0x1FC bit 0 set): replaces mbp-unthrottle.service, which cleared it for the old battery.
#   If the 500 MHz throttle ever returns, see ~<user>/longevity-backup/README.
set -u
echo 1 > /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null || true
modprobe msr 2>/dev/null || true
RAW=$(rdmsr -0 0x1fc 2>/dev/null || true)
if [[ -n "$RAW" ]]; then
  NEW=$(printf "0x%x" $(( 16#$RAW | 1 )))
  wrmsr -a 0x1fc "$NEW"
  echo "mbp-longevity: turbo off; MSR 0x1FC 0x$RAW -> $NEW (BD PROCHOT on)"
fi
for gov in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
  [[ -w "$gov" ]] && echo schedutil > "$gov" 2>/dev/null || true
done
