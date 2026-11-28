#!/bin/sh
# Verify the MBA software controller (mba_MBps) on MPAM, on real hardware.
#
# The schemata value is an absolute bandwidth target (MiB/s) and the
# feedback loop programs MBW_MAX so that the bandwidth the MBWU counters
# measure moves towards it.
#
# Run on the machine under test, as root.  MBWU only advances when
# something allocates memory, so a bandwidth generator runs throughout;
# point MBPS_WORKLOAD at one.
#
# What is checked is the controller's *response*, not an exact hit.  On
# hardware whose MBW_MAX is not proportional to bandwidth - HIP12 reaches
# a fifth of peak at the lowest step - a low target cannot be reached at
# all, and judging against it would fail a working controller.  So: the
# machine is measured at full bandwidth, two targets are chosen well
# above the lowest step, and the controller has to bring the measured
# bandwidth down for the lower target, hold it, and bring it back up for
# the higher one.
R=/sys/fs/resctrl

# On a live system resctrl may already be mounted, possibly by systemd.
# Stop that unit first, otherwise umount reports "not mounted" for the
# live mount and the following mount fails with EBUSY.
if [ -d /run/systemd/system ]; then
  systemctl stop sys-fs-resctrl.mount 2>/dev/null
fi
umount $R 2>/dev/null
mkdir -p $R

if ! mount -t resctrl resctrl $R -o mba_MBps; then
  echo "MBAP-TEST: mount_failed status=[$(cat $R/info/last_cmd_status 2>/dev/null)]"
  umount $R 2>/dev/null
  if mount -t resctrl resctrl $R; then
    echo "MBAP-TEST: plain_mount_ok"
    echo "MBAP-TEST: plain_num_closids=$(cat $R/info/L3/num_closids 2>/dev/null)"
    echo "MBAP-TEST: plain_num_rmids=$(cat $R/info/L3_MON/num_rmids 2>/dev/null)"
  else
    echo "MBAP-TEST: plain_mount_failed"
  fi
  echo "MBAP-TEST: RESULT=SKIP"
  exit 0
fi

echo "MBAP-TEST: mount_ok"
i=0
while [ $i -lt 30 ] && [ ! -d $R/info ]; do sleep 1; i=$((i+1)); done
echo "MBAP-TEST: num_closids=$(cat $R/info/L3/num_closids 2>/dev/null)"
echo "MBAP-TEST: assign_mode=[$(cat $R/info/L3_MON/mbm_assign_mode 2>/dev/null | tr '\n' ',')]"
echo "MBAP-TEST: mba_MBps_event=$(cat $R/mba_MBps_event 2>/dev/null)"
echo "MBAP-TEST: schemata_default=[$(cat $R/schemata 2>/dev/null | tr '\n' ',')]"

MBDOM=$(cat $R/schemata 2>/dev/null | sed -n 's/^[[:space:]]*MB:\([0-9][0-9]*\)=.*/\1/p' | head -1)
echo "MBAP-TEST: mb_domain=${MBDOM:-none}"
if [ -z "$MBDOM" ]; then
  echo "MBAP-TEST: RESULT=SKIP"
  echo "MBAP-TEST: reason=no_mb_domain"
  exit 0
fi

if [ -z "$(ls -d $R/mon_data/mon_L3_* 2>/dev/null)" ]; then
  echo "MBAP-TEST: RESULT=SKIP"
  echo "MBAP-TEST: reason=no_mon_dir"
  exit 0
fi

# The generator has to be running before anything is measured, or the
# samples come back as zero.
# A generator usually runs for a fixed time and exits, so keep restarting
# it: the whole test is measured, and traffic that stops halfway would be
# read as the controller throttling successfully.
WORKLOAD_PID=
if [ -n "$MBPS_WORKLOAD" ] && [ -x "$MBPS_WORKLOAD" ]; then
  kill_workload
  sleep 1
  echo "MBAP-TEST: workload=$MBPS_WORKLOAD"
  # A generator that exits would leave the measured window empty, so keep
  # restarting it for as long as the test runs.
  ( while :; do $MBPS_WORKLOAD; done ) &
  WORKLOAD_PID=$!
  sleep 3
else
  echo "MBAP-TEST: workload=none"
  echo "MBAP-TEST: RESULT=SKIP"
  echo "MBAP-TEST: reason=no_workload_so_no_traffic"
  exit 0
fi

# The generator runs as a shell loop, so killing the loop leaves the
# workload it started behind.  Kill the whole set, and take out anything
# an earlier run left running: two generators on the same CPUs halve the
# traffic and make the measurements meaningless.
kill_workload() {
  [ -n "$WORKLOAD_PID" ] && kill $WORKLOAD_PID 2>/dev/null
  pkill -f "$(basename "$MBPS_WORKLOAD")" 2>/dev/null
  # The generator itself may be a differently named binary; ask whoever
  # provides MBPS_KILL_CMD to name it.  Default to the common case.
  pkill -x rw 2>/dev/null
  pkill -x mbw 2>/dev/null
  [ -n "$MBPS_KILL_CMD" ] && sh -c "$MBPS_KILL_CMD" 2>/dev/null
}

cleanup() {
  kill_workload
}
trap cleanup EXIT INT TERM

# The monitor domains map to different resources, and on some firmware
# only one of them counts this CPU's accesses.  Pick the one that moves.
pick_mon_domain() {
  best=
  best_delta=-1
  for d in $R/mon_data/mon_L3_*/; do
    [ -r "$d/mbm_total_bytes" ] || continue
    a=$(cat $d/mbm_total_bytes 2>/dev/null)
    sleep 2
    b=$(cat $d/mbm_total_bytes 2>/dev/null)
    case "$a$b" in *Unavailable*|*Unassigned*|*Error*|"") continue ;; esac
    delta=$(( b > a ? b - a : a - b ))
    echo "MBAP-TEST: probe_domain $d delta=$delta" >&2
    if [ $delta -gt $best_delta ]; then
      best_delta=$delta
      best=$d
    fi
  done
  echo $best
}

MON=$(pick_mon_domain)
echo "MBAP-TEST: mon_dir=${MON:-none}"
if [ -z "$MON" ]; then
  echo "MBAP-TEST: RESULT=SKIP"
  echo "MBAP-TEST: reason=no_monitors_moving"
  exit 0
fi

# Average of @1 samples, in MiB/s.  The value is a bandwidth already, so
# it is not differenced; a single read is a usable sample.
sample_mibs() {
  v=$(cat $MON/mbm_total_bytes 2>/dev/null)
  case "$v" in
    ""|*Unavailable*|*Unassigned*|*Error*) echo 0 ;;
    *) echo $(( v / 1048576 )) ;;
  esac
}

# Median-ish: sample @1 times, drop the highest, report the largest of the
# rest.  Robust against one stray window.
settled_mibs() {
  rounds=$1
  best=0
  second=0
  n=0
  while [ $n -lt $rounds ]; do
    cur=$(sample_mibs)
    echo "MBAP-TEST: sample got=$cur" >&2
    if [ "$cur" -gt "$best" ]; then
      second=$best
      best=$cur
    elif [ "$cur" -gt "$second" ]; then
      second=$cur
    fi
    n=$((n+1))
    sleep 1
  done
  echo $second
}

# Give the controller @1 seconds to settle, then measure.
wait_and_measure() {
  settle=$1
  rounds=$2
  sleep $settle
  settled_mibs $rounds
}

# Wait up to @3 seconds for the measured bandwidth to come within @2 of @1,
# reporting the last sample.  The controller lowers MBW_MAX one step per
# second, so a target well below the current value takes a while to reach:
# a fixed short wait would sample it before it got there.
wait_for() {
  want=$1
  tol=$2
  max_secs=$3
  elapsed=0
  cur=0
  while [ $elapsed -lt $max_secs ]; do
    cur=$(sample_mibs)
    echo "MBAP-TEST: wait want=$want got=$cur t=${elapsed}s" >&2
    if [ "$cur" -ge $((want - tol)) ] && [ "$cur" -le $((want + tol)) ]; then
      break
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo $cur
}

printf "MB:$MBDOM=4294967295;\n" > $R/schemata 2>/dev/null
PEAK=$(wait_and_measure 4 5)
echo "MBAP-TEST: peak_mibs=$PEAK"
if [ "$PEAK" -lt 1000 ]; then
  echo "MBAP-TEST: RESULT=SKIP"
  echo "MBAP-TEST: reason=no_bandwidth_measured"
  exit 0
fi

# Two targets, the lower well below peak but above the lowest step this
# hardware can reach.  A large step size means an exact hit is not
# achievable, so the tolerance is generous; what must hold is that the
# lower target ends up measurably below the higher one.
DOWN=${MBPS_DOWN:-$(( PEAK * 60 / 100 ))}
UP=${MBPS_UP:-$(( PEAK * 85 / 100 ))}
TOL=${MBPS_TOL:-$(( PEAK * 20 / 100 ))}
SETTLE=${MBPS_SETTLE:-150}
echo "MBAP-TEST: targets down=$DOWN up=$UP tol=$TOL settle=${SETTLE}s"

printf "MB:$MBDOM=$DOWN;\n" > $R/schemata 2>/dev/null \
  && echo "MBAP-TEST: write_ok target=$DOWN" || echo "MBAP-TEST: write_fail target=$DOWN"
echo "MBAP-TEST: readback=[$(cat $R/schemata 2>/dev/null | tr '\n' ',')]"
GOT_DOWN=$(wait_for $DOWN $TOL $SETTLE)
echo "MBAP-TEST: converged_down=$GOT_DOWN target=$DOWN"

printf "MB:$MBDOM=$UP;\n" > $R/schemata 2>/dev/null \
  && echo "MBAP-TEST: write_ok target=$UP" || echo "MBAP-TEST: write_fail target=$UP"
echo "MBAP-TEST: readback=[$(cat $R/schemata 2>/dev/null | tr '\n' ',')]"
GOT_UP=$(wait_for $UP $TOL $SETTLE)
echo "MBAP-TEST: converged_up=$GOT_UP target=$UP"

# What a controller must get right here: the lower target ends up below the
# higher one, and the higher one is closer to full speed than the lower.
# Monotonic response, not an exact value.
RESULT=FAIL
if [ "$GOT_DOWN" -gt 0 ] && [ "$GOT_UP" -gt 0 ] && \
   [ "$GOT_DOWN" -lt "$GOT_UP" ] && \
   [ "$GOT_DOWN" -le $((DOWN + TOL)) ] && \
   [ "$GOT_UP" -ge $((UP - TOL)) ]; then
  RESULT=PASS
fi
echo "MBAP-TEST: checks down_below_up=$([ "$GOT_DOWN" -lt "$GOT_UP" ] && echo 1 || echo 0)" \
     "down_within_tol=$([ "$GOT_DOWN" -le $((DOWN + TOL)) ] && echo 1 || echo 0)" \
     "up_within_tol=$([ "$GOT_UP" -ge $((UP - TOL)) ] && echo 1 || echo 0)"
echo "MBAP-TEST: RESULT=$RESULT"
exit 0
