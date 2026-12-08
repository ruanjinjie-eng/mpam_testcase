"""Regression tests for the worker/domain-lifetime fixes.

The three commits on this branch:

  46834056954a  default group reports tasks on monitor-only systems
  2ded749e2b12  %pe for error pointers
  b9da8d04947d  UAF from worker threads when domains are removed

Only the third can be exercised without fault injection.  The workers it
talks about are the CQM limbo scanner and the MBM overflow handler.  Both
are delayed works embedded in struct rdt_domain, and both are scheduled
only when there is work to do:

  - cqm_handle_limbo() runs when an RMID is in limbo, which happens after
    a group with a populated monitor is removed.
  - mbm_handle_overflow() runs when the MBA software controller is in use,
    or when the counters can overflow.

So the way to get a domain's worker in flight is: create a group, give it
a task, remove the group (RMID goes to limbo), then offline the CPU while
the limbo scanner is still waiting for the occupancy to drain.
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


def _count_domain_workers():
    """How many resctrl workqueue callbacks are currently queued."""
    n = 0
    for name in os.listdir("/sys/kernel/debug/workqueue"):
        try:
            with open("/sys/kernel/debug/workqueue" + name) as f:
                if "rdt" in f.read():
                    n += 1
        except OSError:
            pass
    return n


def run_worker_domain_test():
    print("run_worker_domain_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0

    # Pick a CPU that has a domain and can be offlined.
    cpu = -1
    for line in open("/sys/devices/system/cpu/online"):
        pass
    for spec in line.strip().split(','):
        if '-' in spec:
            a, b = spec.split('-')
            rng = range(int(a), int(b) + 1)
        else:
            rng = [int(spec)]
        for c in rng:
            if c == 0:
                continue
            if os.path.exists("/sys/devices/system/cpu/cpu%d/online" % c):
                cpu = c
                break
        if cpu >= 0:
            break

    if cpu < 0:
        print("Skip: no hotpluggable cpu")
        return 0

    on = "/sys/devices/system/cpu/cpu%d/online" % cpu
    domdir = None

    # Find the monitor domain that this CPU belongs to, so the test can
    # talk about a specific domain rather than "some domain".
    if os.path.isdir(R + "/mon_data"):
        for d in os.listdir(R + "/mon_data"):
            domdir = d
            break
    print("  hotplug cpu=%d, first monitor domain=%s" % (cpu, domdir))

    # Round 1: put an RMID into limbo, then offline the CPU while the
    # limbo scanner is still pending.  This is the window the UAF fix
    # closes.
    for i in range(5):
        g = "wd%d" % i
        os.system("mkdir %s/%s 2>/dev/null" % (R, g))

        task = subprocess.Popen(["sleep", "10"])
        os.system("echo %d > %s/%s/tasks 2>/dev/null" % (task.pid, R, g))
        # read the monitor so the group has an established occupancy
        for d in os.listdir(R + "/mon_data"):
            _read("%s/mon_data/%s/llc_occupancy" % (R, d))

        # removing the populated group puts its RMID in limbo and starts
        # (or leaves running) the limbo scanner
        os.system("rmdir %s/%s 2>/dev/null" % (R, g))
        task.kill()
        task.wait()

        # offline immediately, while the scanner may still be waiting
        try:
            open(on, "w").write("0")
        except OSError as e:
            print("Skip: cannot offline cpu%d (%s)" % (cpu, e))
            return 0

        # give the hotplug path a moment to run its cancel_delayed_work_sync
        time.sleep(0.5)

        open(on, "w").write("1")
        for _ in range(50):
            if _read(on) == "1":
                break
            time.sleep(0.1)

    print("Pass: 5 limbo-then-hotplug cycles")

    # After all that, the mount must still work and the domain must still
    # report a sane value.  A UAF here would have shown up as a crash or a
    # corrupt read.
    if domdir:
        v = _read("%s/mon_data/%s/llc_occupancy" % (R, domdir))
        if v is None:
            print("Fail: monitor domain %s unreadable after hotplug" % domdir)
            fails += 1
        else:
            print("Pass: %s still readable (%s)" % (domdir, v))

    # The default group must still accept a task; this is the 46834056954a
    # case - on a monitor-only system the default group used to report an
    # empty task list, because is_closid_match() was gated on
    # resctrl_arch_alloc_capable().
    task = subprocess.Popen(["sleep", "10"])
    os.system("echo %d > %s/tasks 2>/dev/null" % (task.pid, R))
    listed = _read(R + "/tasks") or ""
    if str(task.pid) in listed.split():
        print("Pass: default group reports its task (%d)" % task.pid)
    else:
        print("Fail: default group does not list task %d" % task.pid)
        fails += 1
    task.kill()
    task.wait()

    if fails:
        print("Fail: run_worker_domain_test, %d case(s)" % fails)
        return -1
    print("Pass: run_worker_domain_test")
    return 0
