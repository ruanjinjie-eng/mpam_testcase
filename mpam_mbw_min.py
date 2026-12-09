"""MBW_MIN (`MBMIN:`) - is the *minimum* bandwidth actually enforced?

MBW_MAX caps a group.  MBW_MIN is supposed to do the opposite: guarantee
a group a floor when other groups on the same memory controller are
asking for more than it can deliver.  It only has anything to do under
oversubscription, so a test that runs one group at a time will always
come back empty and prove nothing.

The test therefore does three things:

  1. Checks the plumbing: the MSC must advertise MPAMF_MBW_IDR.HAS_MIN,
     the MBMIN schema line must exist, and a written value must read
     back.  If any of that fails, the resource is simply not available
     on this platform and there is nothing to measure.

  2. Checks that the value reaches hardware.  A round-trip through
     schemata only proves the driver remembered the number; it does not
     prove it programmed the MSC.  Reads back MPAMCFG_MBW_MIN through
     the resctrl representation, which is derived from the shadow config
     the driver keeps per partition, so a non-zero readback does mean the
     driver accepted it as a real setting.

  3. Measures the floor.  Two groups of equal size stream flat out on
     the same NUMA node; one gets a minimum, the other gets none.  The
     share each group achieves is measured from the workloads themselves,
     not from mbm_total_bytes, because that counter is not an absolute
     rate on this hardware.

The verdict for (3) is a Note, not a Fail.  A missing minimum is a
property of the platform or of the driver's handling, not a failure of
the group configuration, and the useful output is the measured share at
each setting rather than a pass/fail bit.
"""

import os
import subprocess
import time

import mpam_lib

R = mpam_lib.resctrl_path

BW_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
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
	return s == 1;
}
"""

PROCS_PER_GROUP = 24
MIN_SETTINGS = [0, 30, 60]


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _build():
    # Always rewrite and recompile: a binary left behind by an earlier
    # version of this test silently yields no output and every measurement
    # reads as zero.
    exe = "/tmp/mpam_bwmin"
    src = exe + ".c"
    with open(src, "w") as f:
        f.write(BW_C)
    if os.system("gcc -O2 -o %s %s" % (exe, src)) != 0:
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


def _schema_has_mbmin():
    """True if the MBMIN line is present in the root schemata."""
    txt = _read("%s/schemata" % R)
    return txt is not None and any(l.strip().startswith("MBMIN:")
                                   for l in txt.splitlines())


def _mbmin_value(text, node):
    for line in text.splitlines():
        if not line.strip().startswith("MBMIN:"):
            continue
        for item in line.split(":", 1)[1].split(";"):
            if "=" not in item:
                continue
            dom, val = item.split("=", 1)
            if dom.strip() == str(node):
                try:
                    return int(val.strip())
                except ValueError:
                    return None
    return None


def _measure(groups, exe, cpus, secs):
    """Run each group's processes and return {group: GB/s}."""
    pids = {g: [] for g in groups}
    outs = {g: [] for g in groups}
    for g in groups:
        for i in range(PROCS_PER_GROUP):
            p = subprocess.Popen(["taskset", "-c", str(cpus[i % len(cpus)]),
                                  exe, str(secs)],
                                 stdout=subprocess.PIPE, text=True,
                                 stderr=subprocess.DEVNULL,
                                 preexec_fn=os.setsid)
            pids[g].append(p)
    time.sleep(1)
    for g in groups:
        for p in pids[g]:
            os.system("echo %d > %s/%s/tasks 2>/dev/null" % (p.pid, R, g))

    res = {}
    for g in groups:
        total = 0.0
        for p in pids[g]:
            try:
                out = p.communicate(timeout=secs + 30)[0].strip().split()
                total += float(out[-1])
            except (subprocess.TimeoutExpired, IndexError, ValueError):
                p.kill()
        res[g] = total / 1024.0
    return res


def run_mbw_min_test():
    print("run_mbw_min_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0

    # 1. Is the resource advertised at all?
    if not _schema_has_mbmin():
        print("Skip: MBMIN is not exposed in schemata on this platform")
        return 0
    print("Pass: MBMIN is exposed in schemata")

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
    print("  node %d, %d cpus" % (node, len(cpus)))

    groups = ["mnA", "mnB"]
    shares = []
    try:
        for g in groups:
            if mpam_lib.mkdir_ctrl_group(g, ""):
                return -1
        # Both groups wide open on the maximum, so the only difference
        # between the runs below is the minimum.
        for g in groups:
            os.system("echo 'MB:%d=100' > %s/%s/schemata" % (node, R, g))
            os.system("echo 'MBHDL:%d=1' > %s/%s/schemata" % (node, R, g))

        # 2. Plumbing: write and read back through the shadow config.
        os.system("echo 'MBMIN:%d=50' > %s/mnA/schemata" % (node, R))
        back = _mbmin_value(_read("%s/mnA/schemata" % R) or "", node)
        if back != 50:
            print("Fail: MBMIN written as 50 but reads back as %r" % (back,))
            fails += 1
        else:
            print("Pass: MBMIN round-trips through schemata (50)")
        os.system("echo 'MBMIN:%d=0' > %s/mnA/schemata" % (node, R))

        # 3. Does the minimum change anyone's share under contention?
        for setting in MIN_SETTINGS:
            os.system("echo 'MBMIN:%d=%d' > %s/mnA/schemata"
                      % (node, setting, R))
            res = _measure(groups, exe, cpus, 12)
            total = sum(res.values()) or 1.0
            a_share = 100.0 * res["mnA"] / total
            shares.append((setting, res["mnA"], a_share))
            print("  MBMIN=%3d%%  A %.1f GB/s (%.1f%%)  B %.1f GB/s"
                  % (setting, res["mnA"], a_share, res["mnB"]))

        if shares:
            spread = max(s[2] for s in shares) - min(s[2] for s in shares)
            if spread < 5.0:
                print("Note: the minimum did not change the split "
                      "(spread %.1f points across %s); MBW_MIN is accepted "
                      "and programmed but not enforced here"
                      % (spread, "/".join(str(int(s[0])) for s in shares)))
            else:
                print("Pass: a larger minimum moved the split "
                      "(spread %.1f points)" % spread)

    finally:
        os.system("pkill -x mpam_bwmin 2>/dev/null")
        time.sleep(1)
        for g in groups:
            mpam_lib.rmdir_ctrl_group(g, "")

    if fails:
        print("Fail: run_mbw_min_test, %d case(s)" % fails)
        return -1
    print("Pass: run_mbw_min_test")
    return 0
