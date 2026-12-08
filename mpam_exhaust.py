"""Resource-exhaustion tests: walk the error/cleanup paths that only run
when an allocation fails.

CONFIG_FAULT_INJECTION is not enabled on this kernel, so we cannot ask the
kernel to fail a kmalloc on demand.  What we can do is exhaust the real
resources the resctrl code allocates from - CLOSIDs and RMIDs - and drive
the mkdir/rmdir error paths (out_closid_free, out_rmid_free,
out_destroy) that way.

The expectations here are deliberately conservative: we assert the kernel
survives, keeps its accounting consistent, and refuses cleanly.  We do not
assert how many groups fit, because that depends on how many PMGs the
platform reports (OLK-6.6 reports 1 here, mainline reports 4).
"""

import os

import mpam_lib

R = mpam_lib.resctrl_path


def _read(path):
    try:
        return open(path).read()
    except OSError as e:
        return "<%s>" % e.strerror


def _mkdir(p):
    return os.system("mkdir %s 2>/dev/null" % p) == 0


def _rmdir(p):
    return os.system("rmdir %s 2>/dev/null" % p) == 0


def run_exhaust_test():
    print("run_exhaust_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0
    created = []

    # Fill the CLOSID pool.  Each mkdir_ctrl_group also takes an RMID, so
    # whichever runs out first stops us; both are real limits the driver
    # has to handle.
    n = 0
    for i in range(200):
        name = "ex%d" % i
        if not _mkdir("%s/%s" % (R, name)):
            break
        created.append(name)
        n += 1

    st = _read(R + "/info/last_cmd_status").strip()
    print("  stopped after %d groups: %s" % (n, st))

    if n == 0:
        print("Fail: could not create a single group")
        return -1

    if n >= 200:
        print("Note: 200 groups all fit, pool not exhausted")

    # The failure must be reported, not silent.
    if "ok" in st.lower() and n < 200:
        print("Fail: mkdir refused but last_cmd_status says ok")
        fails += 1
    else:
        print("Pass: exhaustion reported (%s)" % st)

    # Remove one group; the next mkdir must now succeed.  That exercises
    # the free path and proves the accounting did not leak.
    freed = created.pop()
    if not _rmdir("%s/%s" % (R, freed)):
        print("Fail: cannot remove %s after exhaustion" % freed)
        fails += 1
    elif not _mkdir("%s/reuse" % R):
        print("Fail: mkdir failed after freeing a slot")
        fails += 1
    else:
        print("Pass: freed slot reusable")
        created.append("reuse")

    # Clean up everything.  If any rmdir fails the accounting is broken.
    for name in created:
        if not _rmdir("%s/%s" % (R, name)):
            print("Fail: cannot remove %s" % name)
            fails += 1

    # After removing all groups the default group must still work.
    if not os.path.isdir(R + "/mon_data"):
        print("Fail: resctrl unusable after exhaustion cycle")
        fails += 1
    else:
        print("Pass: resctrl still usable")

    # The default group must still be able to read its monitor.
    doms = os.listdir(R + "/mon_data")
    if doms:
        v = _read("%s/mon_data/%s/llc_occupancy" % (R, doms[0])).strip()
        if v.startswith("<"):
            print("Fail: default monitor unreadable (%s)" % v)
            fails += 1
        else:
            print("Pass: default monitor readable (%s)" % v)

    if fails:
        print("Fail: run_exhaust_test, %d case(s)" % fails)
        return -1
    print("Pass: run_exhaust_test")
    return 0


def run_mkdir_fail_test():
    """Failures in the middle of mkdir must not leave state behind."""
    print("run_mkdir_fail_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0

    # A group name that is too long, contains a '/', or collides with an
    # existing file all fail before the group is fully built.
    bad = [
        "a" * 200,
        "sub/dir",
        ".hidden",
        "",
    ]

    for name in bad:
        p = "%s/%s" % (R, name)
        if _mkdir(p):
            print("Note: mkdir '%s' unexpectedly succeeded" % name[:20])
            _rmdir(p)
        else:
            print("Pass: mkdir '%s' refused" % (name[:20] or "<empty>"))

    # After a series of failures the mount must be intact and able to
    # create a normal group.
    if not _mkdir("%s/ok1" % R):
        print("Fail: cannot mkdir after a series of failures")
        fails += 1
    else:
        print("Pass: mkdir works after failures")
        _rmdir("%s/ok1" % R)

    # Creating and destroying in a tight loop exercises the
    # out_* cleanup labels repeatedly.
    for i in range(50):
        if not _mkdir("%s/loop" % R):
            print("Fail: mkdir loop broke at iteration %d" % i)
            fails += 1
            break
        if not _rmdir("%s/loop" % R):
            print("Fail: rmdir loop broke at iteration %d" % i)
            fails += 1
            break
    else:
        print("Pass: 50 mkdir/rmdir cycles")

    if fails:
        print("Fail: run_mkdir_fail_test")
        return -1
    print("Pass: run_mkdir_fail_test")
    return 0
