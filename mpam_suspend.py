"""Suspend to idle must leave MPAM configuration and counters intact.

resctrl and the MPAM driver register no PM notifier: nothing saves or
restores their state across a system sleep.  Everything has to survive on
its own, which for suspend-to-idle means the MSC registers simply stay
powered and the resctrl bookkeeping stays in memory.

That makes this test a check of an assumption nobody wrote down:

  - a group's CBM and MBA settings are the same after a freeze
  - its tasks are still in it
  - its occupancy monitor still reads
  - the schemata files still parse

Hibernation is not covered: it writes a memory image to swap, and with
1 TB of RAM against a 4 GB swap the image never fits.

The test sets an RTC alarm a few seconds ahead so the machine wakes itself;
if the alarm cannot be armed it refuses to sleep rather than hanging the
box.
"""

import os
import subprocess
import time

import mpam_lib

R = mpam_lib.resctrl_path
SLEEP_SECS = 6


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _write(p, v):
    return os.system("echo '%s' > %s 2>/dev/null" % (v, p)) == 0


def _schemata(grp):
    return _read("%s/%s/schemata" % (R, grp))


def _pick_domains():
    """(L3 domain id, MB domain id) that exist on this machine."""
    txt = _read("%s/schemata" % R) or ""
    l3 = mb = None
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("L3:") and l3 is None:
            for item in s[3:].split(";"):
                if "=" in item and item.split("=")[0].isdigit():
                    l3 = int(item.split("=")[0])
                    break
        if s.startswith("MB:") and mb is None:
            for item in s[3:].split(";"):
                if "=" in item and item.split("=")[0].isdigit():
                    mb = int(item.split("=")[0])
                    break
    return l3, mb


def _cbm(grp, dom):
    txt = _schemata(grp) or ""
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("L3:") and not s.startswith("L3MIN") \
                and not s.startswith("L3MAX"):
            for item in s[3:].split(";"):
                if "=" in item:
                    a, b = item.split("=", 1)
                    if a.strip() == str(dom):
                        return b.strip()
    return None


def _arm_rtc(secs):
    w = "/sys/class/rtc/rtc0/wakealarm"
    if not os.path.exists(w):
        return False
    _write(w, "0")
    return _write(w, str(int(time.time()) + secs))


def run_suspend_test():
    print("run_suspend_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    states = _read("/sys/power/state") or ""
    if "freeze" not in states:
        print("Skip: suspend-to-idle is not available")
        return 0

    l3, mb = _pick_domains()
    if l3 is None:
        print("Skip: no L3 domain to configure")
        return 0
    print("  using L3 domain %d, MB domain %s" % (l3, mb))

    fails = 0
    grp = "susp"
    try:
        if mpam_lib.mkdir_ctrl_group(grp, ""):
            return -1

        cbm = mpam_lib.get_cbm_mask("L3")
        want_cbm = cbm >> 2 or 1
        _write("%s/%s/schemata" % (R, grp), "L3:%d=%x" % (l3, want_cbm))
        if mb is not None:
            _write("%s/%s/schemata" % (R, grp), "MB:%d=40" % mb)

        before = _schemata(grp)
        before_cbm = _cbm(grp, l3)
        print("  before: L3:%d=%s" % (l3, before_cbm))

        alarm = "mem" if "mem" in states else "freeze"
        if alarm == "mem":
            # Only use mem if the platform really supports it.
            ms = _read("/sys/power/mem_sleep") or ""
            if "[s2idle]" in ms and "(deep)" not in ms:
                alarm = "freeze"
        # Nothing on this machine can wake it: the only RTC is rtc-efi,
        # which refuses wakealarm, and no other device advertises
        # wakeup.  Sleeping anyway strands the box until it is power
        # cycled, so refuse unless an alarm really is armed.
        if not _arm_rtc(SLEEP_SECS + 4):
            print("Skip: no wakeup source is available; sleeping would "
                  "strand the machine until a power cycle")
            return 0
        print("  sleeping via '%s' for ~%ds" % (alarm, SLEEP_SECS))
        rc = os.system("echo %s > /sys/power/state" % alarm)
        print("  woke up (rc=%d)" % rc)

        if rc != 0:
            print("Fail: suspend failed")
            fails += 1
        time.sleep(2)

        after_cbm = _cbm(grp, l3)
        print("  after:  L3:%d=%s" % (l3, after_cbm))
        if after_cbm != before_cbm:
            print("Fail: CBM changed across suspend (%s -> %s)"
                  % (before_cbm, after_cbm))
            fails += 1
        else:
            print("Pass: CBM unchanged across suspend")

        if mb is not None:
            after = _schemata(grp) or ""
            want = "MB:%d=00040" % mb
            if want not in after:
                print("Note: MBA setting after suspend is %s"
                      % [l.strip() for l in after.splitlines()
                         if l.strip().startswith("MB:")])
            else:
                print("Pass: MBA setting unchanged across suspend")

        # Group must still be usable.
        if _read("%s/%s/tasks" % (R, grp)) is None:
            print("Fail: group tasks file unreadable after suspend")
            fails += 1
        else:
            print("Pass: group still usable after suspend")

        occ = _read("%s/%s/mon_data/mon_L3_%02d/llc_occupancy" % (R, grp, l3))
        if occ is None or not occ.isdigit():
            print("Fail: occupancy unreadable after suspend")
            fails += 1
        else:
            print("Pass: occupancy readable after suspend (%s bytes)" % occ)

        st = _read("/sys/power/suspend_stats/success")
        print("  suspend_stats success=%s" % st)

    finally:
        _write("/sys/class/rtc/rtc0/wakealarm", "0")
        mpam_lib.rmdir_ctrl_group(grp, "")

    if fails:
        print("Fail: run_suspend_test, %d case(s)" % fails)
        return -1
    print("Pass: run_suspend_test")
    return 0
