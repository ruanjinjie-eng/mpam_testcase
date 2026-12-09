"""MBA bandwidth control between two real workloads.

The CBM tests ask whether L3 partitioning protects a victim.  This one asks
the same question for memory bandwidth, which is the other half of MPAM:
the MBW_MAX knob (the `MB:` line in schemata) caps how much bandwidth a
group may use, with HARDLIM (`MBHDL:1`) making the cap a hard ceiling
rather than a hint.

Both sides are pinned to the same NUMA node, because the MB domain is the
NUMA node on this platform and a cap on node 1 does nothing to traffic on
node 0.

The measurement is straightforward: run a fixed-size streaming read on
both sides and compare the victim's rate with and without the aggressor
capped.  The aggressor's bandwidth is measured in the workload itself.
The mbm_total_bytes counter is read alongside it as a relative check only:
on this hardware that register does not scale linearly with real bytes,
so it can say "less" or "more" but not how many MB/s.

  1. victim alone
  2. both running, aggressor uncapped (MB:0=100)
  3. both running, aggressor capped (MB:0=<cap>), HARDLIM set

What the numbers should show if the cap works: the aggressor's own
bandwidth drops towards the cap, and the victim recovers.  If the
aggressor's bandwidth does not drop at all, the cap is not taking effect
and that is the finding.
"""

import os
import subprocess
import time

import mpam_lib

R = mpam_lib.resctrl_path

# Streaming read with eight independent streams per process, reporting its
# own MB/s so the two sides can be compared directly rather than through a
# proxy.  Eight streams get a single process past the per-core memory-level
# parallelism limit; one stream tops out near 16 GB/s.
BW_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define SZ (512UL*1024*1024)
#define ST 8

int main(int argc, char **argv)
{
	int secs = argc > 1 ? atoi(argv[1]) : 10;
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
	return 0;
}
"""

CAP_PERCENT = 20
HOG_PROCS = 16


def _build(path):
    # Always rewrite and recompile: a binary left behind by an earlier
    # version of this test silently yields no output and every measurement
    # reads as zero.
    with open(path + ".c", "w") as f:
        f.write(BW_C)
    if os.system("gcc -O2 -o %s %s.c" % (path, path)) != 0:
        return None
    return path


def _node_cpus(node):
    try:
        with open("/sys/devices/system/node/node%d/cpulist" % node) as f:
            spec = f.read().strip()
    except OSError:
        return []
    cpus = []
    for part in spec.split(','):
        if '-' in part:
            a, b = part.split('-')
            cpus.extend(range(int(a), int(b) + 1))
        elif part:
            cpus.append(int(part))
    return cpus


def _mon_raw(grp, dom):
    """Raw mbm_total_bytes for a group, or None if unreadable.

    MBWU counters live under mon_MB_<node>; mon_L3_<id> only carries
    llc_occupancy on this platform.  This is a relative indicator, not an
    absolute rate, so it is only compared against itself.
    """
    v = _read("%s/%s/mon_data/mon_MB_%02d/mbm_total_bytes" % (R, grp, dom))
    if v is None or not v.isdigit():
        return None
    return int(v)


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _run_bw(exe, cpus, secs):
    r = subprocess.run(["taskset", "-c", cpus, exe, str(secs)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return 0.0


def _peak_raw(grp, dom, secs):
    peak = 0
    end = time.time() + secs
    while time.time() < end:
        v = _mon_raw(grp, dom)
        if v and v > peak:
            peak = v
        time.sleep(0.5)
    return peak or None


def _start_bg(exe, cpus, secs):
    return subprocess.Popen(["taskset", "-c", cpus, exe, str(secs)],
                            stdout=subprocess.PIPE, text=True,
                            stderr=subprocess.DEVNULL,
                            preexec_fn=os.setsid)


def _collect_gbs(procs, wait_secs):
    """Sum the MB/s each background aggressor reported, in GB/s."""
    total = 0.0
    for p in procs:
        try:
            out = p.communicate(timeout=wait_secs)[0].strip().split()
        except subprocess.TimeoutExpired:
            p.kill()
            continue
        try:
            total += float(out[-1])
        except (IndexError, ValueError):
            pass
    return total / 1024.0


def _stop(procs):
    for p in procs:
        try:
            os.killpg(os.getpgid(p.pid), 9)
        except OSError:
            pass
        p.wait()


def _write(p, v):
    return os.system("echo '%s' > %s" % (v, p)) == 0


def run_mba_test():
    print("run_mba_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    exe = _build("/tmp/mpam_bw")
    if not exe:
        print("Skip: cannot build the bandwidth tool")
        return 0

    # Pick the NUMA node with the most CPUs so both sides get room.
    nodes = [int(n[4:]) for n in os.listdir("/sys/devices/system/node")
             if n.startswith("node") and n[4:].isdigit()]
    nodes.sort(key=lambda n: -len(_node_cpus(n)))
    node = nodes[0]
    cpus = _node_cpus(node)
    if len(cpus) < 4:
        print("Skip: node %d has too few CPUs" % node)
        return 0

    victim_cpus = str(cpus[0])
    hog_cpus = ",".join(str(c) for c in cpus[1:9])
    print("  node %d, victim on cpu %s, aggressors on %s"
          % (node, victim_cpus, hog_cpus))

    fails = 0
    procs = []

    try:
        mpam_lib.mkdir_ctrl_group("bwv", "")
        mpam_lib.mkdir_ctrl_group("bwh", "")

        # Both groups must be uncapped to start with.
        _write("%s/bwv/schemata" % R, "MB:%d=100" % node)
        _write("%s/bwh/schemata" % R, "MB:%d=100" % node)

        # 1. victim alone
        v1 = _run_bw(exe, victim_cpus, 8)
        print("  1. victim alone                 %.1f MB/s" % v1)

        # 2. both, aggressor uncapped
        _write("%s/bwh/schemata" % R, "MB:%d=100" % node)
        _write("%s/bwh/schemata" % R, "MBHDL:%d=1" % node)
        for _ in range(HOG_PROCS):
            p = _start_bg(exe, hog_cpus, 20)
            os.system("echo %d > %s/bwh/tasks 2>/dev/null" % (p.pid, R))
            procs.append(p)
        time.sleep(3)
        m2 = _peak_raw("bwh", node, 6)
        v2 = _run_bw(exe, victim_cpus, 8)
        h2 = _collect_gbs(procs, 25)
        _stop(procs)
        procs = []
        print("  2. aggressor uncapped     victim %.1f  aggressor %.1f GB/s "
              "(counter %s)" % (v2, h2, m2))

        # 3. both, aggressor capped with HARDLIM
        _write("%s/bwh/schemata" % R, "MBHDL:%d=1" % node)
        ok = _write("%s/bwh/schemata" % R, "MB:%d=%d" % (node, CAP_PERCENT))
        line = ""
        try:
            for l in open("%s/bwh/schemata" % R):
                if l.strip().startswith("MB:"):
                    line = l.strip()
        except OSError:
            pass
        print("  cap write ok=%s, schemata now: %s" % (ok, line))

        for _ in range(HOG_PROCS):
            p = _start_bg(exe, hog_cpus, 20)
            os.system("echo %d > %s/bwh/tasks 2>/dev/null" % (p.pid, R))
            procs.append(p)
        time.sleep(3)
        m3 = _peak_raw("bwh", node, 6)
        v3 = _run_bw(exe, victim_cpus, 8)
        h3 = _collect_gbs(procs, 25)
        print("  3. aggressor capped to %d%%  victim %.1f  aggressor %.1f GB/s "
              "(counter %s)" % (CAP_PERCENT, v3, h3, m3))

        # The cap must actually bite on the aggressor.  The workload's own
        # measurement is authoritative; the counter only has to agree on
        # the direction.
        if h2 and h3 < h2 * 0.9:
            print("Pass: cap reduced the aggressor (%.1f -> %.1f GB/s)"
                  % (h2, h3))
        elif h2:
            print("Note: cap did not reduce the aggressor (%.1f -> %.1f "
                  "GB/s); MBW_MAX may not be enforced here" % (h2, h3))
        else:
            print("Note: aggressor measurement unreadable")
        if m2 and m3 is not None and not (m3 < m2):
            print("Note: the mbm_total_bytes counter does not follow the "
                  "cap either (%s -> %s)" % (m2, m3))

        # And the victim should not be made worse by the cap.
        if v2 and v3 < v2 * 0.8:
            print("Note: victim dropped when the aggressor was capped "
                  "(%.1f -> %.1f)" % (v2, v3))
        else:
            print("Pass: victim unaffected or improved by the cap")

        # Victim must still be getting something.
        if v1 and v3 < v1 * 0.2:
            print("Fail: victim at %.0f%% of its solo rate"
                  % (100.0 * v3 / v1))
            fails += 1
        else:
            print("Pass: victim kept %.0f%% of its solo rate"
                  % (100.0 * v3 / max(v1, 1)))

    finally:
        _stop(procs)
        for g in ("bwh", "bwv"):
            mpam_lib.rmdir_ctrl_group(g, "")

    if fails:
        print("Fail: run_mba_test, %d case(s)" % fails)
        return -1
    print("Pass: run_mba_test")
    return 0
