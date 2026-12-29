#!/bin/bash
set -u
cd /home/clement/bench/ipcbench
T="${1:?usage: run_target.sh TARGET [--only ...]}"
shift
LOCK_FILE="${BENCH_LOCK_PATH:-$PWD/results/.bench.lock}"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>>"$LOCK_FILE"
if ! flock -n 9; then
    holder="$(tail -n 1 "$LOCK_FILE" 2>/dev/null | tr -d '\r' || true)"
    echo "run_target: bench lock busy: $LOCK_FILE (held by ${holder:-another process})" >&2
    exit 1
fi
export BENCH_LOCK_HELD=1
T_JSON="${T//\\/\\\\}"
T_JSON="${T_JSON//\"/\\\"}"
printf '{"pid":%d,"prog":"run_target.sh","cmdline":"run_target.sh %s","ts":"%s"}\n' \
    "$$" "$T_JSON" "$(date +%FT%T)" >&9
mkdir -p "results/$T"
python3 runner.py --target "$T" "$@" > "results/$T/runner.log" 2>&1
python3 reempty.py --target "$T" > "results/$T/reempty.log" 2>&1
python3 grade.py --target "$T" > "results/$T/grade.log" 2>&1
python3 report.py > "results/$T/report.log" 2>&1
echo "RUN_COMPLETE $T $(date +%F_%T)" > "results/$T/.complete"
