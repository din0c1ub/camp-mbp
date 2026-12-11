#!/usr/bin/env bash
# Set the SMC battery charge limit to 80% with applesmc-next's patched modules, then put the stock modules back.
# The limit is stored in the SMC (BCLM) and persists across power cycles until an SMC reset.
# Usage: sudo battery-cap.sh [percent]   (run as root; built modules in ~<user>/applesmc-next)
set -u
PCT=${1:-80}
SRC=${APPLESMC_NEXT_DIR:-/home/${SUDO_USER:-$USER}/applesmc-next}
SYS=/sys/class/power_supply/BAT0
log() { echo "$(date +%T) $*"; }
restore_stock() {
  log "restoring stock modules"
  rmmod applesmc 2>/dev/null; rmmod sbs 2>/dev/null
  modprobe sbs; modprobe applesmc
  systemctl start mbpfan
  log "stock: $(lsmod | grep -E '^(applesmc|sbs) ' | awk '{print $1}' | tr '\n' ' ')| mbpfan $(systemctl is-active mbpfan) | BAT0 $(cat $SYS/status 2>/dev/null) $(cat $SYS/capacity 2>/dev/null)%"
}
log "before: BAT0 $(cat $SYS/status) $(cat $SYS/capacity)%; threshold file: $( [ -e $SYS/charge_control_end_threshold ] && echo present || echo absent)"
systemctl stop mbpfan
rmmod applesmc || { log "could not unload applesmc"; systemctl start mbpfan; exit 1; }
rmmod sbs || { log "could not unload sbs"; modprobe applesmc; systemctl start mbpfan; exit 1; }
if ! insmod "$SRC/sbs/sbs.ko"; then log "patched sbs failed to load"; restore_stock; exit 1; fi
if ! insmod "$SRC/applesmc/applesmc.ko"; then log "patched applesmc failed to load"; restore_stock; exit 1; fi
sleep 2
if [ -w $SYS/charge_control_end_threshold ]; then
  log "patched modules loaded; current end threshold: $(cat $SYS/charge_control_end_threshold)"
  echo "$PCT" > $SYS/charge_control_end_threshold
  sleep 1
  log "end threshold now: $(cat $SYS/charge_control_end_threshold)"
  [ -e $SYS/charge_control_full_threshold ] && log "full threshold (LED only): $(cat $SYS/charge_control_full_threshold)"
  RESULT=$(cat $SYS/charge_control_end_threshold)
else
  log "patched modules loaded but no charge_control_end_threshold appeared"
  RESULT=none
fi
restore_stock
log "RESULT end_threshold=$RESULT"
[ "$RESULT" = "$PCT" ]
