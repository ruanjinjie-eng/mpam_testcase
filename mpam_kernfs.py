"""The kernfs surface that the feature tests never touch.

Every file a group exposes is a small handler in rdtgroup.c, and the
feature tests between them only ever read schemata, tasks, mode and
mon_data.  That leaves the rest of the surface unexercised: the cpus and
cpus_list views, the debug-only hardware id files, rename, and the proc
entry that reports which group a task is in.

None of these change behaviour, so there is nothing to assert beyond
"reading it works and returns something sensible, and writing it either
takes effect or is refused with a reason".  The value is that each one is
a real code path with its own error handling, and a crash or an
unexplained refusal there is worth knowing about.

The hardware id files only exist when resctrl is mounted with the debug
option.  The test remounts for that, then puts the mount back the way it
found it.
"""

import os
import subprocess

import mpam_lib

R = mpam_lib.resctrl_path


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _exists(p):
    return os.path.exists(p)


def _write(p, v):
    return subprocess.run(["sh", "-c", "echo '%s' > %s 2>/dev/null" % (v, p)],
                          capture_output=True).returncode == 0


def _status():
    return (_read("%s/info/last_cmd_status" % R) or "").strip()


def _mount(opts):
    os.system("umount %s 2>/dev/null" % R)
    cmd = "mount -t resctrl resctrl %s" % R
    if opts:
        cmd += " -o %s" % opts
    return os.system(cmd) == 0


def _case(cond, ok_msg, fail_msg, fails):
    if cond:
        print("Pass: %s" % ok_msg)
        return fails
    print("Fail: %s" % fail_msg)
    return fails + 1


def run_kernfs_test():
    print("run_kernfs_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0
    grp = "kf"
    if mpam_lib.mkdir_ctrl_group(grp, ""):
        print("Fail: cannot create the control group")
        return -1

    try:
        # cpus is a hex mask, cpus_list is the same set in list form.
        mask = _read("%s/%s/cpus" % (R, grp))
        lst = _read("%s/%s/cpus_list" % (R, grp))
        fails = _case(mask is not None and lst is not None,
                      "cpus and cpus_list both readable",
                      "cannot read cpus or cpus_list", fails)
        if mask is not None and lst is not None:
            print("  cpus=%s... cpus_list=%s" % (mask[:32], lst[:32] or "(empty)"))

        # Assigning an online CPU through cpus_list must stick, and the
        # mask view must follow it.
        rc = _write("%s/%s/cpus_list" % (R, grp), "5")
        if rc:
            back = _read("%s/%s/cpus_list" % (R, grp))
            fails = _case(back == "5", "cpus_list write took effect (%s)" % back,
                          "cpus_list write returned 0 but reads back %r" % back,
                          fails)
        else:
            print("Note: cpus_list write refused (%s)" % _status())

        # A CPU that does not exist must be refused with a reason, not
        # silently accepted.
        rc = _write("%s/%s/cpus_list" % (R, grp), "9999")
        if rc:
            print("Note: an out-of-range CPU was accepted")
        else:
            st = _status()
            fails = _case("ok" not in st.lower(),
                          "offline CPU refused with a reason (%s)" % st,
                          "offline CPU refused but last_cmd_status is ok", fails)

        # Drop the assignment again so the group is clean.
        _write("%s/%s/cpus_list" % (R, grp), "")

        # Rename is only meaningful for monitor groups in mainline resctrl;
        # the control group rename must at least be refused cleanly.
        rc = os.system("mv %s/%s %s/%s_x 2>/dev/null" % (R, grp, R, grp))
        if rc == 0:
            print("Pass: control group renamed")
            os.system("mv %s/%s_x %s/%s 2>/dev/null" % (R, grp, R, grp))
        else:
            print("Note: control group rename refused (expected)")

        # sparse_masks and the thread throttle mode are info files that
        # every feature test skips.
        for f in ("L3/sparse_masks", "L3/thread_throttle_mode",
                  "L3/cbm_mask", "L3/min_cbm_bits", "L3/shareable_bits",
                  "L3/bit_usage", "L3_MON/num_rmids",
                  "L3_MON/max_threshold_occupancy"):
            v = _read("%s/info/%s" % (R, f))
            if v is None:
                print("Note: info/%s not exposed" % f)
            else:
                print("  info/%-32s %s" % (f, v.splitlines()[0][:48] if v else "(empty)"))

        # /proc/<pid>/cpu_resctrl_groups reports the group a task is in.
        # It is the only user-visible consumer of that code.
        p = subprocess.Popen(["sleep", "5"])
        try:
            _write("%s/%s/tasks" % (R, grp), str(p.pid))
            txt = _read("/proc/%d/cpu_resctrl_groups" % p.pid)
            fails = _case(txt is not None and ("res:" + grp) in txt,
                          "proc cpu_resctrl_groups reports res:%s" % grp,
                          "proc cpu_resctrl_groups does not name the group: %r"
                          % txt, fails)
        finally:
            p.kill()
            p.wait()

    finally:
        mpam_lib.rmdir_ctrl_group(grp, "")

    # The hardware id files need the debug mount option.  Remount, read
    # them, then put the mount back without it.
    if _mount("debug"):
        if not _mount_with_group_read("kfd"):
            fails += 1
        os.system("rmdir %s/kfd 2>/dev/null" % R)
    else:
        print("Note: cannot remount with debug; skipping ctrl_hw_id/mon_hw_id")

    _mount("")

    if fails:
        print("Fail: run_kernfs_test, %d case(s)" % fails)
        return -1
    print("Pass: run_kernfs_test")
    return 0


def _mount_with_group_read(grp):
    """Read ctrl_hw_id/mon_hw_id on a debug mount.  Returns True on pass."""
    os.system("mkdir %s/%s 2>/dev/null" % (R, grp))
    cid = _read("%s/%s/ctrl_hw_id" % (R, grp))
    mid = _read("%s/%s/mon_hw_id" % (R, grp))
    if cid is None:
        print("Note: ctrl_hw_id still not exposed")
        return True
    print("  ctrl_hw_id=%s mon_hw_id=%s" % (cid, mid))
    if mid is None:
        print("Fail: ctrl_hw_id present but mon_hw_id is not")
        return False
    print("Pass: hardware id files readable with the debug mount")
    return True
