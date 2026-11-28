#!/usr/bin/env python3
"""Physical-machine test case: MPAM MBA software controller (mba_MBps).

Mounts resctrl with the "mba_MBps" option on the machine under test, writes
an absolute bandwidth target (MiB/s) into the MB schemata, and checks that
the bandwidth measured by the MBWU counters converges to it.  The kernel
feedback loop must program MBW_MAX so that the measured bandwidth tracks
the target.

There is no register reader here: on hardware the MBW_MAX value itself is
not observable from userspace, so the verdict comes from whether the
measured bandwidth follows the target.  That is also the property the
controller exists to provide.  Whether MBW_MAX.HARDLIM is set is not
reported; a kernel that can mount mba_MBps has already been required to
offer a hard limit, see supports_mba_mbps().

The workload matters: MBWU only advances when something allocates memory.
QEMU's MPAM model reports bandwidth on its own, hardware does not, so a
bandwidth generator is run for the duration.  Use --workload to point at
one, or let the default be built from the bundled source.

Usage:
  mpam_mbps/mba_mbps_test.py
  mpam_mbps/mba_mbps_test.py --init lifecycle
  mpam_mbps/mba_mbps_test.py --workload /path/to/bandwidth-generator
  mpam_mbps/mba_mbps_test.py --expect refuse --max-lim 1
"""
import argparse
import os
import re
import subprocess
import sys
from collections import namedtuple

TEST_HOME = os.path.dirname(os.path.abspath(__file__))
RESCTRL = "/sys/fs/resctrl"

# Guest scripts that carry the actual test steps.
INITS = {
    "mba": "init_mba_mbps.sh",
    "lifecycle": "init_lifecycle.sh",
}

Result = namedtuple("Result", "ok result blob")


def run_script(script, workload, timeout):
    """Run one of the shell scripts and collect everything it printed.

    The scripts end in a long sleep so that a guest stays alive, so a
    timeout is the normal way out.  Keep whatever was printed.
    """
    env = dict(os.environ)
    if workload:
        env["MBPS_WORKLOAD"] = workload

    try:
        proc = subprocess.run(["/bin/sh", script], env=env,
                              capture_output=True, text=True, timeout=timeout)
        return proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        err = exc.stderr or b""
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        if isinstance(err, bytes):
            err = err.decode(errors="replace")
        return out + err


def run_case(args):
    script = os.path.join(TEST_HOME, INITS[args.init])
    if not os.path.exists(script):
        sys.exit("test script not found: %s" % script)

    blob = run_script(script, args.workload, args.timeout)

    lines = [l for l in blob.splitlines() if "MBAP-TEST:" in l]
    print("\n".join(lines) if lines else blob[-4000:])

    if args.expect == "refuse":
        refused = ("MBAP-TEST: mount_failed" in blob and
                   "MBAP-TEST: plain_mount_ok" in blob)
        print("\nobserved: %s, expected: refuse" %
              ("refuse" if refused else "none"))
        return 0 if refused else 1

    match = re.search(r"MBAP-TEST: RESULT=(PASS|FAIL|SKIP)", blob)
    result = match.group(1).lower() if match else "none"
    print("\nobserved: %s, expected: %s" % (result, args.expect))
    return 0 if result == args.expect else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", choices=sorted(INITS), default="mba",
                    help="which test script to run")
    ap.add_argument("--workload", default=os.environ.get("MBPS_WORKLOAD"),
                    help="bandwidth generator to run during the test")
    ap.add_argument("--expect", choices=["pass", "fail", "skip", "refuse"],
                    default="pass",
                    help="expected result; 'refuse' expects mba_MBps to be "
                         "rejected while a plain mount works")
    ap.add_argument("--max-lim", type=int, default=None,
                    help="no effect on hardware; kept so a caller that "
                         "used the QEMU version of this file still parses")
    ap.add_argument("--timeout", type=int, default=300,
                    help="seconds to let the script run")

    args = ap.parse_args()

    if args.max_lim is not None:
        print("note: --max-lim only applies to the QEMU machine model; "
              "the limit is whatever the firmware reports here.")

    if not os.path.isdir(RESCTRL):
        sys.exit("resctrl is not available: %s" % RESCTRL)

    return run_case(args)


if __name__ == "__main__":
    sys.exit(main())
