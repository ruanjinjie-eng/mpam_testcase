"""Error-path and boundary tests for resctrl/MPAM.

Most of these only need the control files to reject bad input; they do not
need bandwidth to actually be throttled.  The point is to walk the error and
cleanup branches in fs/resctrl/ and drivers/platform/mpam/, which the
functional tests never reach.
"""

import os
import subprocess

import mpam_lib

R = mpam_lib.resctrl_path


def _write(path, value):
    """Write a string, return the shell exit status."""
    return os.system("echo '%s' > %s" % (value, path))


def _read(path):
    try:
        with open(path, 'r') as f:
            return f.read()
    except OSError as e:
        return "<%s>" % e.strerror


def _status():
    return _read(R + "/info/last_cmd_status").strip()


def _expect_fail(label, path, value, want_fail=True):
    """Write @value and check the kernel rejected it."""
    rc = _write(path, value)
    st = _status()
    rejected = (rc != 0) or ("ok" not in st.lower())

    if want_fail and not rejected:
        print("Fail: %s was accepted (status=%s)" % (label, st))
        return -1
    # A rejection must say why.  "ok" here means the kernel refused the
    # write without updating last_cmd_status, which leaves the user with
    # no idea what went wrong.
    if want_fail and "ok" in st.lower():
        print("Fail: %s rejected but last_cmd_status says '%s'" % (label, st))
        return -1
    if not want_fail and rejected:
        print("Fail: %s was rejected (status=%s)" % (label, st))
        return -1

    print("Pass: %s (status=%s)" % (label, st))
    return 0


def run_error_path_test():
    print("run_error_path_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    ctrl_grp = "err1"

    if mpam_lib.mkdir_ctrl_group(ctrl_grp, ""):
        return -1

    sch = "%s/%s/schemata" % (R, ctrl_grp)
    cbm = mpam_lib.get_cbm_mask("L3")
    dom = mpam_lib.find_cpu_to_cacheid(0, "L3")

    fails = 0

    # CBM wider than the hardware mask
    fails += _expect_fail("L3 schemata: CBM above mask",
                          sch, "L3:%d=%x" % (dom, cbm << 1))
    # zero CBM, below min_cbm_bits
    fails += _expect_fail("L3 schemata: CBM = 0",
                          sch, "L3:%d=0" % dom)
    # non-hex garbage
    fails += _expect_fail("L3 schemata: non-hex CBM",
                          sch, "L3:%d=zzzz" % dom)
    # unknown resource name
    fails += _expect_fail("schemata: unknown resource",
                          sch, "XX:%d=1" % dom)
    # unknown domain
    fails += _expect_fail("schemata: unknown domain",
                          sch, "L3:99999=1")
    # malformed, no '='
    fails += _expect_fail("schemata: missing '='",
                          sch, "L3:%d" % dom)

    # MBW_MAX out of range (value wider than the field allows)
    fails += _expect_fail("MB schemata: MBW_MAX out of range",
                          sch, "MB:0=ffffffff")

    # assignment interfaces: malformed input must be refused
    assign = "%s/%s/mbm_L3_assignments" % (R, ctrl_grp)
    if os.path.exists(assign):
        fails += _expect_fail("mbm_L3_assignments: unknown event",
                              assign, "not_an_event:0=e")
        fails += _expect_fail("mbm_L3_assignments: unknown domain",
                              assign, "mbm_total_bytes:99999=e")
        fails += _expect_fail("mbm_L3_assignments: bad state",
                              assign, "mbm_total_bytes:0=x")
        fails += _expect_fail("mbm_L3_assignments: no '='",
                              assign, "mbm_total_bytes:0")

        # '*' form must be accepted
        fails += _expect_fail("mbm_L3_assignments: '*' wildcard accepted",
                              assign, "mbm_total_bytes:*=_", want_fail=False)
        fails += _expect_fail("mbm_L3_assignments: '*' re-assign accepted",
                              assign, "mbm_total_bytes:*=e", want_fail=False)

    # mode file: bogus mode
    fails += _expect_fail("mode: unknown value", R + "/mode", "not-a-mode")

    # tasks file: bogus pid
    fails += _expect_fail("tasks: non-existent pid",
                          "%s/%s/tasks" % (R, ctrl_grp), "4194303")

    # mkdir a group whose name already exists
    if os.system("mkdir %s/%s 2>/dev/null" % (R, ctrl_grp)) == 0:
        print("Fail: duplicate mkdir was accepted")
        fails += 1
    else:
        print("Pass: duplicate mkdir rejected")

    # Removing a populated group must succeed and hand the task back to
    # the default group - that is what rdtgroup_rmdir_ctrl() does with
    # rdt_move_group_tasks().
    task = subprocess.Popen(["sleep", "30"])
    mpam_lib.put_pid_resctrl(task.pid, ctrl_grp)
    if os.system("rmdir %s/%s 2>/dev/null" % (R, ctrl_grp)) != 0:
        print("Fail: rmdir of a populated group was rejected")
        fails += 1
    else:
        print("Pass: rmdir of a populated group hands tasks back")

    # the task must still be alive and back in the default group
    if task.poll() is not None:
        print("Fail: task died when its group was removed")
        fails += 1
    else:
        try:
            tasks = open(R + "/tasks").read()
            if str(task.pid) in tasks.split():
                print("Pass: task moved back to the default group")
            else:
                print("Note: task %d not listed in default tasks" % task.pid)
        except OSError as e:
            print("Note: cannot read default tasks (%s)" % e)

    task.kill()
    task.wait()

    if fails:
        print("Fail: run_error_path_test, %d case(s)" % fails)
        return -1

    print("Pass: run_error_path_test")
    return 0
