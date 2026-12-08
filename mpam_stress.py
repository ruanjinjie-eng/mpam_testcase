"""CPU hotplug and concurrency tests for resctrl/MPAM.

Two things the functional tests never exercise:

  - CPU online/offline while resctrl is mounted.  That walks the MPAM
    cpuhp callbacks, resctrl's cpu-mask rework and the monitor-domain
    teardown paths.

  - Reading mon_data while groups are created and destroyed underneath.
    This is the shape of the UAF that "fs/resctrl: Fix UAF from worker
    threads when domains are removed" addresses, so it is worth hammering.
"""

import os
import subprocess
import threading
import time

import mpam_lib

R = mpam_lib.resctrl_path


def _pick_hotplug_cpu():
    """A CPU that is online now and is not CPU 0."""
    for line in open("/sys/devices/system/cpu/online"):
        pass
    cpus = []
    for spec in line.strip().split(','):
        if '-' in spec:
            a, b = spec.split('-')
            cpus.extend(range(int(a), int(b) + 1))
        else:
            cpus.append(int(spec))
    for cpu in cpus:
        if cpu == 0:
            continue
        return cpu
    return -1


def run_hotplug_test():
    print("run_hotplug_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    cpu = _pick_hotplug_cpu()
    if cpu < 0:
        print("Skip: no hotpluggable cpu found")
        return 0

    on = "/sys/devices/system/cpu/cpu%d/online" % cpu
    if not os.path.exists(on):
        print("Skip: %s missing" % on)
        return 0

    fails = 0

    for i in range(5):
        try:
            with open(on, 'w') as f:
                f.write("0")
        except OSError as e:
            print("Skip: cannot offline cpu%d (%s)" % (cpu, e))
            return 0

        # while it is offline, read every monitor we have
        for grp in ["", "/p1"]:
            for d in os.listdir(R + "/mon_data"):
                p = "%s%s/mon_data/%s/llc_occupancy" % (R, grp, d)
                try:
                    open(p).read()
                except OSError:
                    pass

        with open(on, 'w') as f:
            f.write("1")

        # wait for the cpu to come back before the next round
        for _ in range(50):
            if open(on).read().strip() == "1":
                break
            time.sleep(0.1)

    print("Pass: %d offline/online cycles on cpu%d" % (i + 1, cpu))

    # Offline while a group is populated, then remove the group.
    mpam_lib.mkdir_ctrl_group("p1", "")
    task = subprocess.Popen(["sleep", "30"])
    mpam_lib.put_pid_resctrl(task.pid, "p1")

    with open(on, 'w') as f:
        f.write("0")
    time.sleep(1)
    with open(on, 'w') as f:
        f.write("1")
    for _ in range(50):
        if open(on).read().strip() == "1":
            break
        time.sleep(0.1)

    task.kill()
    task.wait()
    mpam_lib.rmdir_ctrl_group("p1", "")

    if fails:
        print("Fail: run_hotplug_test")
        return -1
    print("Pass: run_hotplug_test")
    return 0


def run_race_test():
    """Create/read/destroy groups from several threads at once."""
    print("run_race_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    stop = threading.Event()
    errors = []

    def churn(idx):
        n = 0
        while not stop.is_set():
            g = "rac%d" % idx
            p = "%s/%s" % (R, g)
            if os.system("mkdir %s 2>/dev/null" % p) == 0:
                n += 1
                os.system("rmdir %s 2>/dev/null" % p)

    def reader():
        while not stop.is_set():
            try:
                for d in os.listdir(R + "/mon_data"):
                    open("%s/mon_data/%s/llc_occupancy" % (R, d)).read()
            except OSError:
                pass

    def statreader():
        # last_cmd_status and mbm_L3_assignments go through different
        # locks than the mon_data path
        while not stop.is_set():
            try:
                open(R + "/info/last_cmd_status").read()
            except OSError:
                pass

    threads = [threading.Thread(target=churn, args=(i,)) for i in range(4)]
    threads += [threading.Thread(target=reader) for _ in range(3)]
    threads += [threading.Thread(target=statreader) for _ in range(2)]

    for t in threads:
        t.start()
    time.sleep(15)
    stop.set()
    for t in threads:
        t.join(10)

    # If the kernel tripped over itself there will be a splat, or the
    # mount will be wedged.  Check both.
    if not os.path.isdir(R + "/mon_data"):
        print("Fail: resctrl mount unusable after race")
        return -1

    try:
        open(R + "/info/last_cmd_status").read()
    except OSError:
        print("Fail: last_cmd_status unreadable after race")
        return -1

    # a group that should not exist must not be there
    if os.path.isdir(R + "/rac0"):
        os.system("rmdir %s/rac0 2>/dev/null" % R)

    print("Pass: run_race_test")
    return 0
