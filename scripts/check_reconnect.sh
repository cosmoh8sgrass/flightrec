#!/bin/sh
# Kills /dev/flightrec with SIGKILL under a running veh_ctrl, restarts it, and checks
# that the controller kept running and re-registered. Runs on Linux and on QNX, where
# it is the only check of the client's ESRCH/EBADF handling for a dead server.
#
#   scripts/check_reconnect.sh [--bin DIR] [--out DIR]
#
# Plain sh with builtins only: QNX target images may lack grep.
set -u

BIN=build
OUT=/tmp/flightrec_reconnect
while [ $# -gt 0 ]; do
  case "$1" in
    --bin) BIN=$2; shift 2 ;;
    --out) OUT=$2; shift 2 ;;
    *) echo "check_reconnect: unknown option $1" >&2; exit 2 ;;
  esac
done
if [ "$(uname -s)" = QNX ]; then DEV=/dev/flightrec_rc; else DEV=$OUT/fr.sock; fi
rm -rf "$OUT"; mkdir -p "$OUT" || exit 1

DPID=""; VPID=""
trap '[ -z "$VPID" ] || kill "$VPID" 2> /dev/null; [ -z "$DPID" ] || kill -INT "$DPID" 2> /dev/null' EXIT

start_daemon() {
  "$BIN/flightrec_daemon" --out-dir "$OUT" --device "$DEV" --live-port 0 >> "$OUT/daemon.log" 2>&1 &
  DPID=$!
  i=0
  while [ ! -e "$DEV" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
  [ -e "$DEV" ] || { echo "check_reconnect: the daemon did not start" >&2; cat "$OUT/daemon.log" >&2; exit 1; }
}

has() {
  while IFS= read -r _l; do
    case "$_l" in *"$2"*) echo "$_l"; return 0 ;; esac
  done < "$1"
  return 1
}

start_daemon
"$BIN/veh_ctrl" --device "$DEV" --udp-port 15610 --duration-ms 6000 > "$OUT/veh.log" 2>&1 &
VPID=$!
sleep 2
kill -9 "$DPID"; wait "$DPID" 2> /dev/null; DPID=""
# The QNX path disappears with the process; a Linux socket file stays and is replaced.
i=0
while [ "$(uname -s)" = QNX ] && [ -e "$DEV" ] && [ $i -lt 30 ]; do sleep 0.1; i=$((i + 1)); done
sleep 1
start_daemon
wait "$VPID"; rc=$?; VPID=""
kill -INT "$DPID"; wait "$DPID"; DPID=""

ok=1
[ "$rc" -eq 0 ] || { echo "check_reconnect: veh_ctrl exited with $rc" >&2; ok=0; }
has "$OUT/veh.log" "black box offline" > /dev/null || { echo "check_reconnect: veh_ctrl never noticed the dead recorder" >&2; ok=0; }
back=$(has "$OUT/veh.log" "/dev/flightrec back after") || { echo "check_reconnect: veh_ctrl never reconnected" >&2; ok=0; }
if [ $ok -eq 1 ]; then
  echo "[OK] $back"
  exit 0
fi
echo "--- veh.log ---" >&2; cat "$OUT/veh.log" >&2
exit 1
