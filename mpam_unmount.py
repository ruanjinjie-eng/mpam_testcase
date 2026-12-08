"""Unmount and remount behaviour.

resctrl unmount is a lifetime boundary: workers must be drained, tasks
released, and remounting must start from a clean state.  Two of the fixes
on this branch are about exactly that kind of lifetime confusion:

  85d7e3d56e3d  Fix use-after-free during unmount
  002805c47336  Prevent use-after-free in rdtgroup_kn_put()

The functional tests always mount once and unmount once, so none of this
is exercised.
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


def run_unmount_test():
    print("run_unmount_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0

    # 1. Unmount while a task is still in a group.  The task must survive
    #    and the unmount must not hang.
    g = "um1"
    mpam_lib.mkdir_ctrl_group(g, "")
    task = subprocess.Popen(["sleep", "30"])
    mpam_lib.put_pid_resctrl(task.pid, g)

    if os.system("umount %s" % R) != 0:
        print("Fail: unmount with a populated group failed")
        fails += 1
    elif task.poll() is not None:
        print("Fail: task died on unmount")
        fails += 1
    else:
        print("Pass: unmount with a populated group, task survived")

    # 2. Unmount while a monitor read is in flight is hard to time from
    #    here; instead do many mount/unmount cycles so the cleanup paths
    #    run repeatedly with the workqueues warm.
    for i in range(10):
        if mpam_lib.mount_resctrl_fs(""):
            print("Fail: remount %d failed" % i)
            fails += 1
            break
        # touch enough state that cleanup has something to do
        os.system("mkdir %s/rm%d 2>/dev/null" % (R, i))
        for d in os.listdir(R + "/mon_data"):
            _read("%s/mon_data/%s/llc_occupancy" % (R, d))
        os.system("rmdir %s/rm%d 2>/dev/null" % (R, i))
        os.system("umount %s" % R)
    else:
        print("Pass: 10 mount/unmount cycles")

    # 3. The mount must come back usable and with fresh counters.
    if mpam_lib.mount_resctrl_fs(""):
        print("Fail: final remount failed")
        return -1

    doms = os.listdir(R + "/mon_data")
    if not doms:
        print("Fail: no monitor domains after remount")
        fails += 1
    else:
        v = _read("%s/mon_data/%s/llc_occupancy" % (R, doms[0]))
        if v is None:
            print("Fail: %s unreadable after remount" % doms[0])
            fails += 1
        else:
            print("Pass: remount usable (%s=%s)" % (doms[0], v))

    # 4. A group created before unmount must not reappear after remount.
    os.system("mkdir %s/um2 2>/dev/null" % R)
    os.system("umount %s" % R)
    mpam_lib.mount_resctrl_fs("")
    if os.path.isdir(R + "/um2"):
        print("Fail: group from before unmount still exists")
        fails += 1
    else:
        print("Pass: old group gone after remount")

    task.kill()
    task.wait()

    if fails:
        print("Fail: run_unmount_test, %d case(s)" % fails)
        return -1
    print("Pass: run_unmount_test")
    return 0
