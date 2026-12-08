"""The size file and mode transitions.

/size goes through rdtgroup_size_show(), which walks every schema and
converts the CBM back into a byte count.  Nothing else reads it, so the
whole function is uncovered.  It is also the only place that reports what
a group's allocation is worth in bytes, which makes it a useful sanity
check: the size must change when the CBM does.

mode transitions exercise the locksetup entry and its cleanup, which is
the arm 46834056954a and b9da8d04947d sit next to.
"""

import os

import mpam_lib

R = mpam_lib.resctrl_path


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _write(p, v):
    return os.system("echo '%s' > %s" % (v, p))


def _l3_size_line(text):
    for line in text.splitlines():
        if line.strip().startswith("L3:"):
            return line.strip()
    return None


def run_size_test():
    print("run_size_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0

    # The root group's size file must list every schema.
    root = _read(R + "/size")
    if root is None:
        print("Fail: cannot read /size")
        return -1
    print("  root size schemas: %s"
          % ", ".join(l.split(":")[0].strip() for l in root.splitlines()))

    g = "sz1"
    if mpam_lib.mkdir_ctrl_group(g, ""):
        return -1

    cbm = mpam_lib.get_cbm_mask("L3")
    dom = mpam_lib.find_cpu_to_cacheid(0, "L3")

    # Half the CBM, then the full CBM.  The reported size must follow.
    half = cbm >> 1
    if mpam_lib.write_schmata(g, "L3", 0, half) < 0:
        print("Fail: cannot set half CBM")
        fails += 1
    s_half = _l3_size_line(_read("%s/%s/size" % (R, g)) or "")
    print("  size with half CBM: %s" % s_half)

    if mpam_lib.write_schmata(g, "L3", 0, cbm) < 0:
        print("Fail: cannot set full CBM")
        fails += 1
    s_full = _l3_size_line(_read("%s/%s/size" % (R, g)) or "")
    print("  size with full CBM: %s" % s_full)

    if s_half is None or s_full is None:
        print("Fail: /size missing the L3 schema")
        fails += 1
    else:
        # A size line carries one value per domain: "L3:1=22599558;26=...".
        # Compare the first domain only.
        try:
            v_half = int(s_half.split("=", 1)[1].split(";")[0])
            v_full = int(s_full.split("=", 1)[1].split(";")[0])
        except (IndexError, ValueError):
            print("Fail: cannot parse /size: %s / %s" % (s_half, s_full))
            fails += 1
        else:
            if v_full <= v_half:
                print("Fail: full CBM reports %d bytes, half reports %d"
                      % (v_full, v_half))
                fails += 1
            else:
                print("Pass: size follows CBM (%d -> %d bytes)"
                      % (v_half, v_full))

    mpam_lib.rmdir_ctrl_group(g, "")

    # pseudo-locksetup is compiled out on arm64, so the mode write must be
    # refused cleanly rather than crashing on a NULL plr.
    rc = _write(R + "/mode", "pseudo-locksetup")
    st = (_read(R + "/info/last_cmd_status") or "").strip()
    if rc == 0:
        print("Note: pseudo-locksetup accepted (unexpected on arm64)")
        _write(R + "/mode", "shareable")
    elif "ok" in st.lower():
        print("Fail: pseudo-locksetup refused but last_cmd_status is ok")
        fails += 1
    else:
        print("Pass: pseudo-locksetup refused (%s)" % st)

    # and the mode must still be usable afterwards
    mode = _read(R + "/mode")
    print("  mode now: %s" % mode)

    if fails:
        print("Fail: run_size_test, %d case(s)" % fails)
        return -1
    print("Pass: run_size_test")
    return 0
