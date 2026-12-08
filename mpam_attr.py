"""Attribute and CDP coverage.

Two families of code the functional tests never reach:

  - The kernfs iattr path.  Each resctrl file can be chmod/chown'd, which
    walks rdtgroup_kn_setattr() and the S_IFDIR / S_IFREG / S_IFLNK arms
    there.

  - The CDP mount.  With -o cdp the resource list doubles (L3CODE /
    L3DATA, L2CODE / L2DATA) so the schemata show/set loops run over more
    than one schema, and bit_usage has to describe overlapping code and
    data masks.
"""

import os

import mpam_lib

R = mpam_lib.resctrl_path


def _sh(cmd):
    return os.system(cmd)


def _read(path):
    try:
        return open(path).read()
    except OSError as e:
        return "<%s>" % e.strerror


def run_attr_test():
    print("run_attr_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0

    # Every one of these is a kernfs node with an iattr handler.
    targets = [
        R + "/schemata",
        R + "/tasks",
        R + "/mode",
        R + "/cpus_list",
        R + "/info",
        R + "/info/L3/cbm_mask",
        R + "/mon_data",
    ]

    for p in targets:
        st = os.stat(p)
        orig = (st.st_uid, st.st_gid, st.st_mode)

        if _sh("chmod %o %s" % (orig[2] & 0o777, p)) != 0:
            print("Fail: chmod no-op failed on %s" % p)
            fails += 1
            continue

        # chown to root (already root) exercises the same path without
        # changing anything
        if _sh("chown %d:%d %s" % (orig[0], orig[1], p)) != 0:
            print("Fail: chown failed on %s" % p)
            fails += 1
            continue

        # a bogus mode must be refused or harmless, but must not crash
        _sh("chmod 0644 %s 2>/dev/null" % p)
        _sh("chmod %o %s 2>/dev/null" % (orig[2] & 0o777, p))

        print("Pass: chmod/chown on %s" % os.path.basename(p))

    if fails:
        print("Fail: run_attr_test")
        return -1
    print("Pass: run_attr_test")
    return 0


def run_cdp_test():
    print("run_cdp_test begin:")

    # CDP needs a separate mount, so leave any current one first.
    mpam_lib.umount_resctrl()
    if mpam_lib.mount_resctrl_fs("cdp"):
        print("Skip: cdp mount not supported")
        return 0

    fails = 0

    sch = _read(R + "/schemata")
    print("  schemata after cdp mount:\n%s" % sch.strip())

    # The CBM interface must now report per-domain code and data masks.
    bu = R + "/info/L3/bit_usage"
    if os.path.exists(bu):
        out = _read(bu)
        print("  bit_usage: %s" % out.split(";")[0])
        print("Pass: bit_usage readable under cdp")

    t = "cdp1"
    if mpam_lib.mkdir_ctrl_group(t, ""):
        return -1

    dom = mpam_lib.find_cpu_to_cacheid(0, "L3")
    # Under CDP the info tree is split into L3CODE and L3DATA; there is no
    # plain "L3" directory any more.
    if os.path.exists(R + "/info/L3/cbm_mask"):
        cbm = mpam_lib.get_cbm_mask("L3")
    else:
        cbm = int(_read(R + "/info/L3CODE/cbm_mask").strip(), 16)

    # Assign different masks to code and data so the schemata show loop
    # has two schemas to walk for the same resource.
    code = cbm & 0x55555
    data = cbm & 0xaaaaa
    rc = _sh("echo 'L3CODE:%d=%x' > %s/%s/schemata" % (dom, code, R, t))
    rc |= _sh("echo 'L3DATA:%d=%x' > %s/%s/schemata" % (dom, data, R, t))

    if rc != 0:
        print("Fail: cannot set CDP schemata")
        fails += 1
    else:
        st = _read(R + "/info/last_cmd_status").strip()
        if "ok" not in st.lower():
            print("Fail: CDP schemata rejected (%s)" % st)
            fails += 1
        else:
            print("Pass: CDP schemata accepted")

    got = _read("%s/%s/schemata" % (R, t))
    print("  group schemata:\n%s" % got.strip())

    if "L3CODE" in got and "L3DATA" in got:
        print("Pass: both CDP schemas reported")
    else:
        print("Fail: CDP schemas missing from output")
        fails += 1

    mpam_lib.rmdir_ctrl_group(t, "")

    if fails:
        print("Fail: run_cdp_test")
        return -1
    print("Pass: run_cdp_test")
    return 0
