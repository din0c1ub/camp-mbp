#!/usr/bin/env bash
# Append one line of battery state to ~/battery.log (run hourly by a user timer). Shows whether the 80% SMC cap holds:
# on AC, capacity should drift down to 80 or below and stay there.
B=/sys/class/power_supply/BAT0
r() { cat "$B/$1" 2>/dev/null || echo -; }
full=$(r charge_full); design=$(r charge_full_design)
health=$( [ "$full" != - ] && [ "$design" != - ] && echo $(( full * 100 / design )) || echo -)
echo "$(date -Is) cap%=$(r capacity) status=$(r status) ac=$(cat /sys/class/power_supply/ADP*/online 2>/dev/null | head -1) health%=$health cycles=$(r cycle_count) tempC=$(( $(r temp) / 10 ))" >> "$HOME/battery.log"
