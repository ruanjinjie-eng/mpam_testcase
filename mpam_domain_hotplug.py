"""Whole-NUMA-node hotplug, which is what domain hotplug actually needs.

CPU hotplug at the single-CPU level only moves the CPU between existing
domains.  A resctrl domain disappears when its *last* CPU goes away, and
that is the only way to reach the domain add/remove paths:

  resctrl_offline_domain()  <- last CPU of the domain goes offline
  resctrl_online_domain()   <- first CPU of a new domain comes online

On MPAM the same callbacks also save and restore the MBWU monitor state
around the MSC reset, so a node-sized offline/online is the only thing
that exercises them.

The test takes a whole NUMA node offline, checks its domains really left
the schemata, brings it back, and checks they returned.  It also runs the
cycle while a group holds MBWU traffic, so the save/restore path is taken
with something to save.

A node is only used if every one of its CPUs can be offlined; on failure
the CPUs are put back and the test reports what stopped it rather than
leaving the machine short of CPUs.
"""

import os
import subprocess
import time

import mpam_lib

R = mpam_lib.resctrl_path


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _write(p, v):
    return os.system("echo '%s' > %s 2>/dev/null" % (v, p)) == 0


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


def _l3_domains():
    """Domain ids currently listed in the L3 line of schemata."""
    txt = _read("%s/schemata" % R) or ""
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("L3:") and not s.startswith("L3MIN"):
            ids = set()
            for item in s[3:].split(";"):
                if "=" in item:
                    try:
                        ids.add(int(item.split("=")[0]))
                    except ValueError:
                        pass
            return ids
    return set()


def _cache_domains_of(cpus):
    """L3 domain ids those CPUs belong to."""
    ids = set()
    for c in cpus:
        v = _read("/sys/devices/system/cpu/cpu%d/cache/index3/id" % c)
        if v and v.isdigit():
            ids.add(int(v))
    return ids


def _offline(cpus):
    done = []
    for c in cpus:
        if _write("/sys/devices/system/cpu/cpu%d/online" % c, "0"):
            done.append(c)
        else:
            break
    return done


def _online(cpus):
    for c in cpus:
        _write("/sys/devices/system/cpu/cpu%d/online" % c, "1")
    for _ in range(30):
        if all((_read("/sys/devices/system/cpu/cpu%d/online" % c) or "1") == "1"
               for c in cpus):
            return True
        time.sleep(1)
    return False


def run_domain_hotplug_test():
    print("run_domain_hotplug_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0
    nodes = [int(n[4:]) for n in os.listdir("/sys/devices/system/node")
             if n.startswith("node") and n[4:].isdigit()]
    # Not node 0: the boot CPU lives there.
    nodes = sorted(n for n in nodes if n != 0 and _node_cpus(n))
    if not nodes:
        print("Skip: no non-zero NUMA node with CPUs")
        return 0
    node = nodes[0]
    cpus = _node_cpus(node)
    print("  node %d, %d cpus (%d-%d)" % (node, len(cpus), cpus[0], cpus[-1]))

    before = _l3_domains()
    node_doms = _cache_domains_of(cpus)
    print("  L3 domains before: %d total, node %d owns %s"
          % (len(before), node, sorted(node_doms)))

    grp = "dhp"
    procs = []
    try:
        if mpam_lib.mkdir_ctrl_group(grp, ""):
            return -1

        # Put some traffic through a group so the MBWU save/restore path
        # has state to keep.
        bw = _build_bw()
        if bw:
            for i in range(4):
                p = subprocess.Popen(["taskset", "-c", str(cpus[i % len(cpus)]),
                                      bw, "60"],
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL,
                                     preexec_fn=os.setsid)
                procs.append(p)
            time.sleep(1)
            for p in procs:
                _write("%s/%s/tasks" % (R, grp), str(p.pid))

        offlined = _offline(cpus)
        if len(offlined) != len(cpus):
            print("Note: only %d/%d CPUs of node %d could be offlined; "
                  "skipping the domain check"
                  % (len(offlined), len(cpus), node))
            _online(cpus)
            return 0
        time.sleep(3)

        during = _l3_domains()
        gone = node_doms - during
        print("  L3 domains during: %d total" % len(during))
        if gone == node_doms:
            print("Pass: node %d's L3 domains left schemata when its CPUs "
                  "went offline (%s)" % (node, sorted(node_doms)))
        elif not gone:
            print("Fail: node %d offline but its domains %s still listed"
                  % (node, sorted(node_doms)))
            fails += 1
        else:
            print("Note: only some of node %d's domains left (%s of %s)"
                  % (node, sorted(gone), sorted(node_doms)))

        # group must still be readable while its node is gone
        if _read("%s/%s/schemata" % (R, grp)) is None:
            print("Fail: group schemata unreadable while node %d is offline"
                  % node)
            fails += 1
        else:
            print("Pass: group schemata still readable with node %d offline"
                  % node)

        if not _online(cpus):
            print("Fail: could not bring node %d back online" % node)
            fails += 1
            return -1
        time.sleep(3)

        after = _l3_domains()
        back = node_doms & after
        print("  L3 domains after: %d total" % len(after))
        if back == node_doms:
            print("Pass: node %d's L3 domains returned (%s)"
                  % (node, sorted(node_doms)))
        else:
            print("Fail: domains %s did not come back (have %s)"
                  % (sorted(node_doms - after), sorted(after)))
            fails += 1

        # Monitoring must work again for a group on that node.
        occ = _read("%s/%s/mon_data/mon_L3_%02d/llc_occupancy"
                    % (R, grp, sorted(node_doms)[0]))
        if occ is None or not occ.isdigit():
            print("Note: mon_data for domain %d not readable after online"
                  % sorted(node_doms)[0])
        else:
            print("Pass: mon_data readable after node %d came back (%s bytes)"
                  % (node, occ))

    finally:
        for p in procs:
            try:
                os.killpg(os.getpgid(p.pid), 9)
            except OSError:
                pass
            p.wait()
        _online(cpus)
        mpam_lib.rmdir_ctrl_group(grp, "")

    if fails:
        print("Fail: run_domain_hotplug_test, %d case(s)" % fails)
        return -1
    print("Pass: run_domain_hotplug_test")
    return 0


BW_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#define SZ (256UL*1024*1024)
int main(int argc, char **argv)
{
	int secs = argc > 1 ? atoi(argv[1]) : 20;
	char *p = malloc(SZ);
	volatile unsigned long s = 0;
	time_t end;
	if (!p) return 1;
	memset(p, 1, SZ);
	end = time(NULL) + secs;
	while (time(NULL) < end)
		for (size_t i = 0; i < SZ; i += 64)
			s += p[i];
	return s == 1;
}
"""


def _build_bw():
    exe = "/tmp/mpam_dhpbw"
    with open(exe + ".c", "w") as f:
        f.write(BW_C)
    if os.system("gcc -O2 -o %s %s.c" % (exe, exe)) != 0:
        return None
    return exe
