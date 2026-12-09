"""Monitor groups must either work or not be advertised.

resctrl exposes a mon_groups directory under every control group.  Creating
a group inside it is only possible if that group can be told apart from its
parent: they share a PARTID, so the only thing separating their counters is
the PMG field.  Where the platform has a single PMG value there is nothing
to separate them by, and no second RMID can be allocated either.

HIP12 hits exactly that: the driver shrinks the PMG range to zero to avoid
losing write traffic statistics, and as a result every mon_groups mkdir
fails with Out of RMIDs.  Before the fix the directory was still created,
so the failure only showed up when a user tried to use it.

This test pins down the contract, whichever way the platform answers:

  - if mon_groups exists, creating a group in it must succeed, and the new
    group must be readable and removable
  - if mon_groups does not exist, that is a deliberate statement that the
    platform cannot support monitor groups - not an error
  - a control group's own mon_data must work in both cases, because those
    counters are keyed on the group's own PARTID and do not need a PMG

The last point is what separates "monitor groups unavailable" from
"monitoring broken", and it is the case the fix must not regress.
"""

import os

import mpam_lib

R = mpam_lib.resctrl_path


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _exists(p):
    return os.path.exists(p)


def _status():
    return (_read("%s/info/last_cmd_status" % R) or "").strip()


def run_mon_groups_test():
    print("run_mon_groups_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0
    grp = "mgtest"

    if mpam_lib.mkdir_ctrl_group(grp, ""):
        print("Fail: cannot create the control group")
        return -1

    try:
        # A control group's own mon_data works regardless: its counters use
        # the group's own PARTID, not a PMG.
        mdata = "%s/%s/mon_data" % (R, grp)
        doms = sorted(os.listdir(mdata)) if _exists(mdata) else []
        if not doms:
            print("Fail: control group has no mon_data")
            fails += 1
        else:
            vals = []
            for d in doms[:4]:
                v = _read("%s/%s/llc_occupancy" % (mdata, d))
                vals.append(v)
            if all(v is None for v in vals):
                print("Fail: control group mon_data unreadable (%s)"
                      % ", ".join(doms[:4]))
                fails += 1
            else:
                print("Pass: control group mon_data works (%d domains)"
                      % len(doms))

        mgdir = "%s/%s/mon_groups" % (R, grp)
        if not _exists(mgdir):
            # The platform has said monitor groups are not available.
            # That is fine, but it must be a clean absence, not a
            # directory whose children always fail.
            print("Note: mon_groups is not exposed; monitor groups are "
                  "reported as unavailable on this platform")
            rc = os.system("mkdir %s/m 2>/dev/null" % mgdir)
            if rc == 0:
                print("Fail: created a monitor group under a missing "
                      "mon_groups directory")
                os.system("rmdir %s/m" % mgdir)
                fails += 1
            else:
                print("Pass: creating a monitor group is refused cleanly")
        else:
            # The platform claims to support them, so it must deliver.
            if mpam_lib.mkdir_ctrl_group(grp, "m"):
                print("Fail: mon_groups is exposed but mkdir fails (%s)"
                      % _status())
                fails += 1
            else:
                mdir = "%s/%s/mon_groups/m" % (R, grp)
                taskf = "%s/tasks" % mdir
                if not _exists(taskf):
                    print("Fail: monitor group has no tasks file")
                    fails += 1
                else:
                    print("Pass: monitor group created and usable")
                mpam_lib.rmdir_ctrl_group(grp, "m")
                if _exists(mdir):
                    print("Fail: monitor group survived rmdir")
                    fails += 1
                else:
                    print("Pass: monitor group removed")

    finally:
        os.system("rmdir %s/%s/mon_groups/m 2>/dev/null" % (R, grp))
        mpam_lib.rmdir_ctrl_group(grp, "")

    if fails:
        print("Fail: run_mon_groups_test, %d case(s)" % fails)
        return -1
    print("Pass: run_mon_groups_test")
    return 0
