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
d="results/$T"
# Never let a stale marker from an earlier run survive a failed rerun.
rm -f "$d/.complete" "$d/.failed"

run_step() {
    step="$1"
    shift
    "$@" > "$d/$step.log" 2>&1
    rc=$?
    if [ "$rc" -ne 0 ]; then
        printf 'RUN_FAILED %s step=%s rc=%s %s\n' "$T" "$step" "$rc" "$(date +%FT%T)" > "$d/.failed"
        echo "run_target: step '$step' failed for target $T (exit $rc); aborting without .complete" >&2
        exit "$rc"
    fi
}

run_step runner python3 runner.py --target "$T" "$@"
run_step reempty python3 reempty.py --target "$T"
run_step grade python3 grade.py --target "$T"
run_step report python3 report.py

echo "RUN_COMPLETE $T $(date +%F_%T)" > "$d/.complete"
