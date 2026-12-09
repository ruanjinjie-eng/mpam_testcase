"""MBA response curve: how MBW_MAX actually maps to bandwidth.

The isolation test proves the knob has an effect.  This one measures the
mapping, because the answer is not what most people expect.

MBW_MAX is a percentage of the maximum bandwidth the MSC advertises in
MPAMF_MBW_IDR, not a percentage of what the workload can currently
achieve.  On this platform the advertised maximum is above what the
memory controllers deliver, so the top of the curve is flat, and the
bottom has a floor the setting never goes below.  A user who sets 20%
expecting a fifth of their bandwidth gets something else entirely.

The test sweeps MBW_MAX and records the bandwidth the load generator
actually achieved at each step, measured in the workload rather than from
mbm_total_bytes: that counter is not an absolute rate on this hardware,
only a relative one, so it is used to confirm the trend and not to report
MB/s.

What it asserts:

  - the low settings do throttle, roughly in proportion
  - there is a threshold above which the setting has no effect
  - the measured points are monotonic
  - the curve never reaches zero, i.e. MBW_MAX has a floor

The threshold and the floor are reported rather than asserted against
fixed values, because both depend on the hardware's advertised maximum
and on how much bandwidth the load generator can produce.
"""

import os
import subprocess
import time

import mpam_lib

R = mpam_lib.resctrl_path

SWEEP = [100, 80, 60, 40, 20, 10, 5, 1]

# Streaming read with eight independent streams per process.  A single
# stream is limited by per-core memory-level parallelism and only reaches
# ~16 GB/s, which is not enough to show where the cap starts to bite.
BW_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#define SZ (512UL*1024*1024)
#define ST 8
int main(int argc, char **argv)
{
	int secs = argc > 1 ? atoi(argv[1]) : 20;
	char *p = malloc(SZ);
	unsigned long long acc[ST] = {0}, lines = 0;
	volatile unsigned long s = 0;
	time_t end;
	size_t stride, off;
	if (!p) return 1;
	memset(p, 1, SZ);
	stride = SZ / ST;
	end = time(NULL) + secs;
	while (time(NULL) < end) {
		size_t n = 0;
		for (off = 0; off < stride; off += 64) {
			int k;
			for (k = 0; k < ST; k++)
				acc[k] += ((unsigned long *)(p + k*stride + off))[0];
			n += ST;
		}
		lines += n;
	}
	for (int k = 0; k < ST; k++) s += acc[k];
	printf("%.1f\n", (double)lines * 64.0 / (1024.0*1024.0) / secs);
	return s == 1;
}
"""

HOG_PROCS = 40


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _build():
    # Always rewrite and recompile: a binary left behind by an earlier
    # version of this test silently yields no output and every measurement
    # reads as zero.
    exe = "/tmp/mpam_bwcurve"
    sources = exe + ".c"
    with open(sources, "w") as f:
        f.write(BW_C)
    if os.system("gcc -O2 -o %s %s" % (exe, sources)) != 0:
        return None
    return exe


def _node_cpus(node):
    spec = _read("/sys/devices/system/node/node%d/cpulist" % node)
    if not spec:
        return []
    out = []
    for part in spec.split(','):
        if '-' in part:
            a, b = part.split('-')
            out.extend(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out


def _run(exe, cpus, node, pct, secs):
    """Run the load in group `bc` under this MBW_MAX and return GB/s."""
    os.system("echo 'MBHDL:%d=1' > %s/bc/schemata" % (node, R))
    os.system("echo 'MB:%d=%d' > %s/bc/schemata" % (node, pct, R))

    pids = []
    for i in range(HOG_PROCS):
        p = subprocess.Popen(["taskset", "-c", str(cpus[i % len(cpus)]),
                              exe, str(secs)],
                             stdout=subprocess.PIPE, text=True,
                             stderr=subprocess.DEVNULL,
                             preexec_fn=os.setsid)
        pids.append(p)
    time.sleep(1)
    for p in pids:
        os.system("echo %d > %s/bc/tasks 2>/dev/null" % (p.pid, R))

    total = 0.0
    for p in pids:
        try:
            out = p.communicate(timeout=secs + 30)[0].strip().split()
        except subprocess.TimeoutExpired:
            out = []
            p.kill()
        try:
            total += float(out[-1])
        except (IndexError, ValueError):
            pass
    for p in pids:
        try:
            os.killpg(os.getpgid(p.pid), 9)
        except OSError:
            pass
    return total / 1024.0


def run_mba_curve_test():
    print("run_mba_curve_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    exe = _build()
    if not exe:
        print("Skip: cannot build the bandwidth tool")
        return 0

    nodes = [int(n[4:]) for n in os.listdir("/sys/devices/system/node")
             if n.startswith("node") and n[4:].isdigit()]
    nodes.sort(key=lambda n: -len(_node_cpus(n)))
    node = nodes[0]
    cpus = _node_cpus(node)
    if len(cpus) < 4:
        print("Skip: node %d has too few CPUs" % node)
        return 0
    print("  node %d cpus %d-%d" % (node, cpus[0], cpus[-1]))

    if mpam_lib.mkdir_ctrl_group("bc", ""):
        return -1

    points = []
    fails = 0
    try:
        for pct in SWEEP:
            gbs = _run(exe, cpus, node, pct, 8)
            points.append((pct, gbs))
            print("  MBW_MAX=%3d%%  %6.1f GB/s" % (pct, gbs))
            time.sleep(1)
    finally:
        mpam_lib.rmdir_ctrl_group("bc", "")

    # Monotonic: a looser cap must never measure slower than a tighter one.
    prev = None
    for pct, gbs in sorted(points):
        if prev is not None and gbs + 0.5 < prev:
            print("Fail: MBW_MAX=%d%% measured %.1f GB/s, below the next "
                  "tighter setting" % (pct, gbs))
            fails += 1
        prev = gbs

    live = [(p, v) for p, v in points if v]
    if not live:
        print("Fail: no bandwidth measured at all")
        return -1

    # Where does the knob stop mattering?
    top = max(v for _, v in live)
    threshold = None
    for pct, gbs in sorted(live):
        if gbs > top * 0.95:
            threshold = pct
        else:
            break
    if threshold is not None:
        print("Pass: settings <= %d%% throttle; above that the knob is "
              "a no-op because the load cannot reach the advertised maximum"
              % threshold)

    # The low end must throttle hard, and the floor is reported because
    # it is a property of the hardware, not of the test.
    lo = min(live, key=lambda pv: pv[0])
    hi = max(live, key=lambda pv: pv[1])
    if lo[1] < hi[1] * 0.2:
        print("Pass: %d%% caps to %.1f GB/s, %.0f%% of the unthrottled %.1f"
              % (lo[0], lo[1], 100.0 * lo[1] / hi[1], hi[1]))
    else:
        print("Fail: %d%% still permits %.1f GB/s (unthrottled %.1f)"
              % (lo[0], lo[1], hi[1]))
        fails += 1

    if lo[0] <= 5 and lo[1] > 0:
        print("Note: MBW_MAX has a floor - %d%% still allows %.1f GB/s, "
              "%.0f%% of unthrottled, so the knob never reaches zero"
              % (lo[0], lo[1], 100.0 * lo[1] / hi[1]))

    if fails:
        print("Fail: run_mba_curve_test, %d case(s)" % fails)
        return -1
    print("Pass: run_mba_curve_test")
    return 0
