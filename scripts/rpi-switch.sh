#!/usr/bin/env bash
# Switches the RPi between the stack and the recording studio - they cannot run together (both hold
# the ReSpeaker and the screen).
#
#   scripts/rpi-switch.sh record   stack down  -> studio up  (the brain, for a recording request)
#   scripts/rpi-switch.sh stack    studio down -> stack up   (the studio's "기본 화면으로" button)
#
# Returns at once and does the work detached (setsid + nohup), because each caller is killed by its
# own first step: the studio by `rpi-record.sh down`, the brain (inside the stack's gateway) by
# `rpi-up.sh down`. Progress goes to ~/claw-data/switch.log.
#
# The detached run gets a clean environment: whatever the caller carried (the studio's
# VAD_THRESHOLD=0.3 and AUDIO_*, the gateway's env) would otherwise reach the tmux server the
# target starts, and from there every window - the audio loop would quietly run at the studio's
# VAD threshold.
#
# The name and the two arguments are a contract with the brain-instructions work (the brain calls
# `rpi-switch.sh record`); change them only together with that.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
self="$repo/scripts/rpi-switch.sh"
log="$HOME/claw-data/switch.log"
target="${1:-}"

case "$target" in
  record|stack) ;;
  *) echo "usage: $0 record|stack" >&2; exit 2 ;;
esac

if [ "${CLAW_SWITCH_DETACHED:-}" != 1 ]; then
  mkdir -p "$(dirname "$log")"
  setsid env -i HOME="$HOME" USER="$(id -un)" LOGNAME="$(id -un)" SHELL=/bin/bash LANG="${LANG:-C.UTF-8}" \
    PATH=/usr/local/bin:/usr/bin:/bin CLAW_SWITCH_DETACHED=1 \
    nohup "$self" "$target" >>"$log" 2>&1 </dev/null &
  echo "switching to $target in the background - log: $log"
  exit 0
fi

# The marker must not outlive this run: the target's tmux server inherits our environment, so the
# studio would carry it and its "stack" button would skip the clean detach above (2026-11-29 live:
# the stack came back with the studio's VAD_THRESHOLD=0.3 in the audio loop, and no log).
unset CLAW_SWITCH_DETACHED

echo "[$(date '+%F %T')] switch to $target"

if [ "$target" = record ]; then
  "$repo/scripts/rpi-up.sh" down
  "$repo/scripts/rpi-record.sh"
else
  "$repo/scripts/rpi-record.sh" down
  "$repo/scripts/rpi-up.sh"
fi

echo "[$(date '+%F %T')] switch to $target done"
