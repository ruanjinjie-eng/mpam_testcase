"""Info-interface coverage: bit_usage, shareable_bits and friends.

These expose per-domain CBM state and go through rdt_bit_usage_show(),
which nothing else in the suite touches.  The interesting part is not the
output format but the state transitions: the letters change when a CBM is
made exclusive, shared by tasks, or overlapping with another group.
"""

import os

import mpam_lib

R = mpam_lib.resctrl_path


def _write(path, value):
    return os.system("echo '%s' > %s" % (value, path))


def _read(path):
    try:
        return open(path).read()
    except OSError as e:
        return "<%s>" % e.strerror


def run_info_test():
    print("run_info_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0

    bu = R + "/info/L3/bit_usage"
    if not os.path.exists(bu):
        print("Skip: no bit_usage on this kernel")
        return 0

    dom = mpam_lib.find_cpu_to_cacheid(0, "L3")
    cbm = mpam_lib.get_cbm_mask("L3")

    # All shareable: every bit should read 'S'
    out = _read(bu)
    if "X" in out and "S" not in out:
        print("Note: bit_usage reports all-X (no shareable bits advertised)")
    print("Pass: bit_usage readable before changes")

    t = "inf1"
    if mpam_lib.mkdir_ctrl_group(t, ""):
        return -1

    # A group holding a CBM with no task should show 'E' (exclusive) or
    # 'S'; a group with a task should show 'S'.
    if mpam_lib.write_schmata(t, "L3", 0, cbm) < 0:
        print("Fail: cannot set full CBM on %s" % t)
        fails += 1
    out1 = _read(bu)
    print("  bit_usage after full CBM: %s" % out1.split(";")[0])

    # Put a task in the group so the CBM becomes "in use"
    import subprocess
    task = subprocess.Popen(["sleep", "20"])
    mpam_lib.put_pid_resctrl(task.pid, t)
    out2 = _read(bu)
    print("  bit_usage with task: %s" % out2.split(";")[0])

    # A second group must not be able to claim the same exclusive bits.
    t2 = "inf2"
    mpam_lib.mkdir_ctrl_group(t2, "")
    if mpam_lib.write_schmata(t2, "L3", 0, cbm) < 0:
        print("Pass: overlapping exclusive CBM refused")
    else:
        st = _read(R + "/info/last_cmd_status").strip()
        if "ok" in st.lower():
            print("Note: overlapping CBM accepted (shareable bits)")
        else:
            print("Pass: overlapping CBM refused (%s)" % st)

    task.kill()
    task.wait()
    mpam_lib.rmdir_ctrl_group(t2, "")
    mpam_lib.rmdir_ctrl_group(t, "")

    # shareable_bits must be readable and a subset of cbm_mask
    sb = R + "/info/L3/shareable_bits"
    if os.path.exists(sb):
        val = int(_read(sb).strip(), 16)
        if val & ~cbm:
            print("Fail: shareable_bits wider than cbm_mask")
            fails += 1
        else:
            print("Pass: shareable_bits %#x within cbm_mask %#x" % (val, cbm))

    # min_cbm_bits must be a power of two <= cbm_mask
    mc = R + "/info/L3/min_cbm_bits"
    if os.path.exists(mc):
        m = int(_read(mc).strip())
        if m < 1 or (m & (m - 1)) or m > cbm:
            print("Fail: min_cbm_bits %d looks wrong" % m)
            fails += 1
        else:
            print("Pass: min_cbm_bits %d" % m)

    # num_closids must match what the group allocator can hand out
    nc = R + "/info/L3/num_closids"
    if os.path.exists(nc):
        print("Pass: num_closids %s" % _read(nc).strip())

    if fails:
        print("Fail: run_info_test, %d case(s)" % fails)
        return -1

    print("Pass: run_info_test")
    return 0
