#!/usr/bin/env bash
# Gazebo Harmonic smoke test of an Argus-compiled world (server-only, CPU, no GPU).
# Usage (inside WSL Ubuntu-24.04):  bash gz_smoke_wsl.sh [world_gazebo_dir] [seconds]
set -u
DIR="${1:-/mnt/e/Argus/build/road_demo/gazebo}"
SECS="${2:-20}"
source /opt/ros/jazzy/setup.bash
export GZ_SIM_RESOURCE_PATH="$DIR"
LOG=$(mktemp /tmp/gz_smoke_XXXX.log)
timeout "$SECS" gz sim -s -r "$DIR/world.sdf" > "$LOG" 2>&1
RC=$?
ERRS=$(grep -c -i -E '\[Err\]|ODE INTERNAL|Aborted' "$LOG" || true)
if [ "$RC" -eq 124 ] && [ "$ERRS" -eq 0 ]; then
  echo "PASS: ran ${SECS}s, 0 errors (log $LOG)"
else
  echo "FAIL: rc=$RC errors=$ERRS (log $LOG)"; tail -20 "$LOG"; exit 1
fi