#!/bin/sh
# Measures veh_ctrl's 20 Hz control loop while /dev/flightrec records it, under four
# loads. The same binaries and scenarios run on Linux and on QNX; only the OS differs.
#
#   scripts/measure_rt.sh [--bin DIR] [--out DIR] [--seconds N] [--pin CPU]
#
#   baseline     controller + planner, nothing else
#   flood        the untrusted planner floods the recorder (ai_planner --fault-mode flood)
#   load         cpu_load spins at SCHED_FIFO 15: below the controller (24), above
#                anything that runs at a fixed lower priority
#   flood+load   both
#
# Run it as root (Linux: sudo; QNX: root) so SCHED_FIFO is granted. The summary
# says which scheduler each process got; without SCHED_FIFO the load runs at normal
# priority and the numbers show time sharing, not priority inversion.
# --pin (Linux only) runs everything on one CPU with taskset, so one busy core is
# enough to show contention without taking over the whole machine.
#
# Plain sh with builtins only for parsing: QNX target images may lack sed and grep.
set -u

BIN=build
OUT=/tmp/flightrec_rt
RUN_S=10
PIN=""
while [ $# -gt 0 ]; do
  case "$1" in
    --bin) BIN=$2; shift 2 ;;
    --out) OUT=$2; shift 2 ;;
    --seconds) RUN_S=$2; shift 2 ;;
    --pin) PIN=$2; shift 2 ;;
    -h|--help)
      while IFS= read -r l; do
        case "$l" in "#!"*) ;; "#"*) echo "${l#\#}" ;; *) break ;; esac
      done < "$0"
      exit 0 ;;
    *) echo "measure_rt: unknown option $1" >&2; exit 2 ;;
  esac
done
case "$RUN_S" in ''|*[!0-9]*) echo "measure_rt: --seconds must be a whole number" >&2; exit 2 ;; esac
if [ "$RUN_S" -lt 6 ]; then echo "measure_rt: --seconds must be at least 6" >&2; exit 2; fi
for b in flightrec_daemon flightrec_ctl veh_ctrl ai_planner cpu_load; do
  [ -x "$BIN/$b" ] || { echo "measure_rt: $BIN/$b not found; build first or pass --bin" >&2; exit 1; }
done

OS=$(uname -s)
PFX=""
LOAD_THREADS=""
if [ "$OS" = QNX ]; then
  DEV=/dev/flightrec_rt  # not /dev/flightrec, so a demo daemon can keep running
  [ -z "$PIN" ] || { echo "measure_rt: --pin is Linux-only" >&2; exit 2; }
else
  DEV=$OUT/fr.sock
  if [ -n "$PIN" ]; then
    command -v taskset > /dev/null || { echo "measure_rt: --pin needs taskset" >&2; exit 2; }
    PFX="taskset -c $PIN"
    LOAD_THREADS="--threads 1"
  fi
fi
PORT=15600
MS=$((RUN_S * 1000))
mkdir -p "$OUT" || exit 1

DPID=""; VPID=""; APID=""; LPID=""
cleanup() {
  for p in $LPID $APID $VPID; do kill "$p" 2> /dev/null; done
  [ -z "$DPID" ] || kill -INT "$DPID" 2> /dev/null
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT TERM

# Number right after $2 in $1 ("" if absent). Copies the arguments first: QNX's ksh
# expands ${1#*"$2"} to nothing inside a function, which left every cell of the first
# QNX summary empty.
num_after() {
  _s=$1 _p=$2
  _v=${_s#*"$_p"}
  [ "$_v" = "$_s" ] && { echo ""; return; }
  echo "${_v%%[!0-9]*}"
}

# First line of file $1 containing $2.
line_with() {
  [ -f "$1" ] || return 0
  while IFS= read -r _l; do
    case "$_l" in *"$2"*) echo "$_l"; return 0 ;; esac
  done < "$1"
}

run_scenario() {
  name=$1 mode=$2 load=$3
  dir=$OUT/$name
  rm -rf "$dir"; mkdir -p "$dir"
  echo "measure_rt: $name (${RUN_S} s)"
  $PFX "$BIN/flightrec_daemon" --out-dir "$dir" --device "$DEV" --live-port 0 > "$dir/daemon.log" 2>&1 &
  DPID=$!
  i=0
  while [ ! -e "$DEV" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
  if [ ! -e "$DEV" ]; then
    echo "measure_rt: the daemon did not start:" >&2; cat "$dir/daemon.log" >&2; return 1
  fi
  $PFX "$BIN/veh_ctrl" --device "$DEV" --udp-port $PORT --duration-ms $MS > "$dir/veh.log" 2>&1 &
  VPID=$!
  sleep 1
  $PFX "$BIN/ai_planner" --device "$DEV" --udp-port $PORT --fault-mode "$mode" \
    --fault-after-ms 1000 --duration-ms $((MS - 1500)) > "$dir/planner.log" 2>&1 &
  APID=$!
  if [ "$load" = 1 ]; then
    sleep 1
    # shellcheck disable=SC2086
    $PFX "$BIN/cpu_load" --prio 15 $LOAD_THREADS --duration-ms $((MS - 3500)) > "$dir/load.log" 2>&1 &
    LPID=$!
  fi
  wait "$VPID"; VPID=""
  wait "$APID"; APID=""
  [ -z "$LPID" ] || { wait "$LPID"; LPID=""; }
  "$BIN/flightrec_ctl" --device "$DEV" status > "$dir/status.txt" 2>&1
  kill -INT "$DPID"; wait "$DPID"; DPID=""
  i=0
  while [ -e "$DEV" ] && [ $i -lt 30 ]; do sleep 0.1; i=$((i + 1)); done

  cl=$(line_with "$dir/veh.log" "Control loop:")
  sched=$(line_with "$dir/veh.log" "Scheduling:")
  flood=$(line_with "$dir/planner.log" "Flood:")
  ldl=$(line_with "$dir/load.log" "[cpu_load] ")
  jit="$(num_after "$cl" "jitter p50=") / $(num_after "$cl" " p99=") / $(num_after "$cl" " max=")"
  logs=${cl#*logging}
  logc="$(num_after "$logs" "p50=") / $(num_after "$logs" "p99=") / $(num_after "$logs" "max=")"
  over=$(num_after "$cl" "per tick; ")
  ticks=$(num_after "$cl" "Control loop: ")
  drops=$(num_after "$(line_with "$dir/status.txt" "Ring drops")" ": ")
  thr=$(num_after "$(line_with "$dir/status.txt" "Throttled msgs")" ": ")
  fl="-"
  [ -z "$flood" ] || fl="$(num_after "$flood" "tried ") tried, $(num_after "$flood" "refused ") refused"
  [ -n "$cl" ] || { jit="(no result, see $dir/veh.log)"; logc="-"; }
  echo "| $name | ${ticks:-?} | $jit | $logc | ${over:-?} | $fl | ${thr:-?} | ${drops:-?} |" >> "$OUT/rows.md"
  echo "${sched#*Scheduling: }" > "$dir/sched.txt"
  [ -z "$ldl" ] || echo "${ldl#*"[cpu_load] "}" > "$dir/load.txt"
}

: > "$OUT/rows.md"
run_scenario baseline none 0 || exit 1
run_scenario flood flood 0 || exit 1
run_scenario load none 1 || exit 1
run_scenario flood+load flood 1 || exit 1

{
  echo "## veh_ctrl control loop while recording: $(uname -s) $(uname -r) ($(uname -m))"
  echo
  echo "- veh_ctrl scheduling: $(cat "$OUT/baseline/sched.txt")"
  echo "- cpu_load: $(cat "$OUT/load/load.txt" 2> /dev/null)"
  [ -z "$PIN" ] || echo "- every process pinned to CPU $PIN (taskset)"
  echo "- ${RUN_S} s per scenario; flood and load start about 2 s in"
  echo
  echo "| Scenario | Ticks | Wake-up jitter p50 / p99 / max (us) | Logging per tick p50 / p99 / max (us) | Missed periods | Planner flood | Throttled | Ring drops |"
  echo "|---|---|---|---|---|---|---|---|"
  cat "$OUT/rows.md"
} > "$OUT/summary.md"
rm -f "$OUT/rows.md"
cat "$OUT/summary.md"
