#!/bin/sh
# Continuous memory-bandwidth generator for the mba_MBps test.
#
# Runs a read-only stream over a working set far larger than the LLC, so
# the traffic reaches memory rather than staying in cache, and restarts it
# as soon as it finishes so the measured window always has traffic in it.
#
# Usage: mbw_load.sh [cpus] [MiB] [seconds-per-run]
CPUS=${1:-0-15}
MIB=${2:-1024}
SECS=${3:-20}

while :; do
	taskset -c "$CPUS" /tmp/rw 0 "$MIB" "$SECS"
done
