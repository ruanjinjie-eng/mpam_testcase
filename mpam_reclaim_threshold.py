"""The suite must not change the kernel's reclaim threshold.

max_threshold_occupancy decides when a deleted group's RMID can be
reclaimed.  Raising it towards the cache size stops RMIDs being recycled
at all, which makes every new group reuse an RMID that still carries the
previous group's occupancy.  The suite did exactly that for a while, and
it made unrelated tests look like they were finding kernel bugs.

This test is the guard against that happening again:

  - record the value the kernel computed at mount time
  - run a group create/destroy cycle, which is what the feature tests do
  - the value must be unchanged afterwards

It also checks the value is below the cache size, because a threshold at
or above the whole cache is the same as disabling reclaim.
"""

import os

import mpam_lib

R = mpam_lib.resctrl_path


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _threshold():
    v = _read("%s/info/L3_MON/max_threshold_occupancy" % R)
    return int(v) if v and v.isdigit() else None


def _l3_bytes():
    for cpu in range(0, 16):
        v = _read("/sys/devices/system/cpu/cpu%d/cache/index3/size" % cpu)
        if not v:
            continue
        try:
            if v.endswith("K"):
                return int(v[:-1]) * 1024
            if v.endswith("M"):
                return int(v[:-1]) * 1024 * 1024
            return int(v)
        except ValueError:
            continue
    return None


def run_reclaim_threshold_test():
    print("run_reclaim_threshold_test begin:")

    # Mount directly: mount_resctrl_fs() would run any suite-side setup,
    # which is exactly what this test is checking for.
    os.system("umount %s 2>/dev/null" % R)
    os.system("mkdir -p %s" % R)
    if os.system("mount -t resctrl resctrl %s" % R):
        print("Skip: cannot mount resctrl")
        return 0

    fails = 0
    before = _threshold()
    if before is None:
        print("Skip: max_threshold_occupancy is not exposed")
        return 0
    cache = _l3_bytes()
    print("  threshold at mount: %d bytes" % before)
    if cache:
        print("  L3 size:            %d bytes (%.2f%% of cache)"
              % (cache, 100.0 * before / cache))

    if cache and before >= cache:
        print("Fail: the threshold equals the cache size, so no RMID can "
              "ever be reclaimed")
        fails += 1
    elif cache:
        print("Pass: the threshold is below the cache size")

    # What the feature tests do, which must not move the value.
    grp = "thr"
    try:
        for i in range(3):
            if mpam_lib.mkdir_ctrl_group("%s%d" % (grp, i), ""):
                print("Fail: cannot create a control group")
                fails += 1
                break
            _read("%s/%s%d/mon_data/mon_L3_01/llc_occupancy"
                  % (R, grp, i))
            mpam_lib.rmdir_ctrl_group("%s%d" % (grp, i), "")
    finally:
        for i in range(3):
            os.system("rmdir %s/%s%d 2>/dev/null" % (R, grp, i))

    after = _threshold()
    print("  threshold after a create/destroy cycle: %d" % (after or -1))
    if after != before:
        print("Fail: the threshold changed from %d to %d during ordinary "
              "group churn" % (before, after))
        fails += 1
    else:
        print("Pass: group churn leaves the threshold alone")

    if fails:
        print("Fail: run_reclaim_threshold_test, %d case(s)" % fails)
        return -1
    print("Pass: run_reclaim_threshold_test")
    return 0
