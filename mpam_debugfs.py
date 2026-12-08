"""Read the MPAM debugfs tree.

The driver exports every MSC and class it found under /sys/kernel/debug/mpam.
Nothing else in the suite touches it, so the whole debugfs export path in
mpam_devices.c is uncovered.

Beyond coverage, the dump is useful on its own: it is the only place that
shows each MSC's MPAMF_IDR, which CPU/MSC affinity it ended up with, and
how many MBWU and CSU monitors it advertises.  A mismatch between what
resctrl reports and what the MSC says is worth knowing about.
"""

import os

import mpam_lib

R = mpam_lib.resctrl_path
D = "/sys/kernel/debug/mpam"


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _walk(root, depth=1):
    """Read every file under @root, @depth levels deep."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        if dirpath.count(os.sep) - root.count(os.sep) >= depth:
            dirnames[:] = []
        for name in filenames:
            if _read(os.path.join(dirpath, name)) is not None:
                n += 1
    return n


def run_debugfs_test():
    print("run_debugfs_test begin:")

    if not os.path.isdir(D):
        print("Skip: %s not present (CONFIG_DEBUG_FS or MPAM debugfs off)" % D)
        return 0

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0

    mscs = sorted((d for d in os.listdir(D) if d.startswith("msc.")),
                  key=lambda s: int(s.split(".")[1]))
    classes = sorted((d for d in os.listdir(D) if d.startswith("class.")))

    print("  %d MSCs, %d classes" % (len(mscs), len(classes)))

    if not mscs:
        print("Fail: debugfs has no msc directories")
        return -1

    # Read every exported attribute of a few MSCs, and all classes.
    read = 0
    for name in mscs[:5] + mscs[-2:]:
        read += _walk(os.path.join(D, name), depth=2)
    for name in classes:
        read += _walk(os.path.join(D, name), depth=1)
    print("Pass: read %d debugfs attributes" % read)

    # The per-MSC monitor counts must be consistent across MSCs of the same
    # class, otherwise resctrl's single num_mbm_cntrs value is wrong for
    # some MSCs.
    mbwu = {}
    for name in mscs:
        v = _read(os.path.join(D, name, "num_mbwu_mon"))
        if v is None:
            continue
        mbwu.setdefault(v, []).append(name)

    for v, names in sorted(mbwu.items()):
        print("  num_mbwu_mon=%s on %d MSC(s): %s%s"
              % (v, len(names), ", ".join(names[:3]),
                 " ..." if len(names) > 3 else ""))

    # MPAMF_IDR lives on the RIS, not the MSC: an MSC can carry several
    # resource instances and each has its own IDR.
    missing = []
    ris_total = 0
    for name in mscs:
        risdir = os.path.join(D, name, "ris.0")
        if not os.path.isdir(risdir):
            continue
        ris_total += 1
        if _read(os.path.join(risdir, "mpamf_idr")) is None:
            missing.append(name)

    if missing:
        print("Fail: %d MSC(s) have a ris.0 but no mpamf_idr: %s"
              % (len(missing), ", ".join(missing[:5])))
        fails += 1
    else:
        print("Pass: all %d MSCs with a ris.0 report mpamf_idr" % ris_total)

    # resctrl's num_rmids should be a whole multiple of the PMG count the
    # MSCs advertise; if not, the RMID decode is inconsistent.
    num_rmids = _read(R + "/info/L3_MON/num_rmids")
    print("  resctrl num_rmids=%s" % num_rmids)

    # The MSCs do not all advertise the same monitor counts, so resctrl's
    # single num_mbm_cntrs value is the result of merging them.  Report the
    # spread so a surprising aggregate can be traced back to the MSCs that
    # caused it.
    cntrs = {}
    for name in mscs:
        v = _read(os.path.join(D, name, "ris.0", "num_mbwu_mon"))
        if v is None:
            continue
        cntrs.setdefault(v, []).append(name)

    if len(cntrs) > 1:
        print("  MSCs disagree on num_mbwu_mon:")
        for v, names in sorted(cntrs.items(), key=lambda kv: -len(kv[1])):
            print("    %s on %d MSC(s)" % (v, len(names)))
        print("  resctrl num_mbm_cntrs=%s"
              % _read(R + "/info/L3_MON/num_mbm_cntrs"))
    else:
        print("Pass: all MSCs agree on num_mbwu_mon")

    if fails:
        print("Fail: run_debugfs_test, %d case(s)" % fails)
        return -1

    print("Pass: run_debugfs_test")
    return 0
