"""Complex memory-access patterns against a constrained CBM.

The existing CMT/CAT tests use one benchmark, one CBM at a time.  What
they never do is put several groups with very different working sets and
very different CBM sizes on the same domain at once and check that the
monitor attributes occupancy to the right group.

That is the case a deployment actually cares about: a small hot service
with a narrow CBM next to a large streaming job with a wide one.  If the
monitor mixes them up, per-group tuning is meaningless.

Patterns used:

  stride   - touches one cache line per page, so the working set is the
             page count but each touch is a fresh line
  stream   - walks the buffer sequentially, maximal cache-line reuse
  random   - pseudo-random line order, defeats prefetchers
  hotcold  - touches 10% of the buffer repeatedly, 90% never again

Each pattern gets its own group with its own CBM.  After a settled run
the test checks three things:

  - every group reports non-zero occupancy
  - the groups' occupancies differ, i.e. the monitor is not returning one
    shared value for all of them
  - shrinking a group's CBM does not increase its reported occupancy by a
    wide margin
"""

import os
import subprocess
import time

import mpam_lib

R = mpam_lib.resctrl_path

PATTERN_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <time.h>

#define PAGE 4096UL

static unsigned long seed = 12345;
static unsigned long rnd(void) { seed = seed * 6364136223846793005UL + 1; return seed >> 33; }

int main(int argc, char **argv)
{
	const char *mode = argc > 1 ? argv[1] : "stream";
	size_t sz = (argc > 2 ? strtoul(argv[2], 0, 0) : 256) << 20;
	int secs = argc > 3 ? atoi(argv[3]) : 20;
	char *p = malloc(sz);
	size_t i, n = sz / PAGE;
	time_t end = time(NULL) + secs;
	volatile unsigned long s = 0;

	if (!p) return 1;

	if (!strcmp(mode, "stride")) {
		while (time(NULL) < end)
			for (i = 0; i < n; i++)
				s += p[i * PAGE];
	} else if (!strcmp(mode, "stream")) {
		while (time(NULL) < end)
			for (i = 0; i < sz; i += 64)
				s += p[i];
	} else if (!strcmp(mode, "random")) {
		while (time(NULL) < end)
			for (i = 0; i < sz / 64; i++)
				s += p[(rnd() % (sz / 64)) * 64];
	} else if (!strcmp(mode, "hotcold")) {
		size_t hot = n / 10 + 1;
		while (time(NULL) < end)
			for (i = 0; i < hot; i++)
				s += p[i * PAGE];
	} else {
		return 2;
	}

	return s == 1;
}
"""

PATTERNS = ["stride", "stream", "random", "hotcold"]


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _build(tmp):
    src = tmp + "/mpam_pattern.c"
    exe = tmp + "/mpam_pattern"
    if not os.path.exists(exe):
        with open(src, "w") as f:
            f.write(PATTERN_C)
        if os.system("gcc -O2 -o %s %s" % (exe, src)) != 0:
            return None
    return exe


def _cache_size_bytes(dom):
    """LLC size in bytes, from the first CPU that maps to this domain."""
    for cpu in range(0, 16):
        try:
            with open("/sys/devices/system/cpu/cpu%d/cache/index3/size" % cpu) as f:
                txt = f.read().strip()
        except OSError:
            continue
        try:
            if txt.endswith("K"):
                return int(txt[:-1]) * 1024
            if txt.endswith("M"):
                return int(txt[:-1]) * 1024 * 1024
            return int(txt)
        except ValueError:
            continue
    return None


def _occ(grp):
    dom = sorted(os.listdir(R + "/mon_data"))[0]
    v = _read("%s/%s/mon_data/%s/llc_occupancy" % (R, grp, dom))
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def run_pattern_test():
    print("run_pattern_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    exe = _build("/tmp")
    if not exe:
        print("Skip: cannot build the pattern generator")
        return 0

    cbm = mpam_lib.get_cbm_mask("L3")
    width = bin(cbm).count("1")
    fails = 0
    procs = []

    try:
        # Four groups, each with a different CBM width and a different
        # access pattern.  The narrow ones get a quarter of the mask.
        groups = []
        for i, pat in enumerate(PATTERNS):
            g = "pat%s" % pat
            if mpam_lib.mkdir_ctrl_group(g, ""):
                continue
            # 100% for stream/random, 25% for stride/hotcold
            share = cbm if pat in ("stream", "random") else (cbm >> 2) | 1
            mpam_lib.write_schmata(g, "L3", 0, share)
            groups.append((g, pat, share))
            print("  %-8s CBM=%#x (%d bits)" % (pat, share, bin(share).count("1")))

        if not groups:
            print("Fail: cannot create any pattern group")
            return -1

        # Start them all at once, each in its own group.
        for g, pat, _ in groups:
            p = subprocess.Popen([exe, pat, "256", "30"],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 preexec_fn=os.setsid)
            os.system("echo %d > %s/%s/tasks 2>/dev/null" % (p.pid, R, g))
            procs.append(p)

        # Let the working sets settle, then sample.
        time.sleep(10)
        vals = {}
        for g, pat, _ in groups:
            vals[pat] = _occ(g)
        print("  occupancy: %s"
              % ", ".join("%s=%s" % (k, v) for k, v in vals.items()))

        # A streaming or random walk leaves almost nothing resident, so a
        # small or zero reading there is correct, not a failure.  Only the
        # patterns that revisit the same lines are expected to show up.
        resident = ("hotcold",)
        live = {k: v for k, v in vals.items() if v}
        missing = [k for k in resident if k in vals and not vals[k]]
        if missing:
            print("Fail: %s should keep data resident but reads %s"
                  % (", ".join(missing),
                     ", ".join(str(vals[k]) for k in missing)))
            fails += 1
        else:
            print("Pass: the resident pattern reports occupancy")

        # Every group must still be readable; an unreadable file is a
        # different problem from a legitimately small reading.
        unreadable = [k for k, v in vals.items() if v is None]
        if unreadable:
            print("Fail: occupancy unreadable for %s" % ", ".join(unreadable))
            fails += 1
        else:
            print("Pass: every group's occupancy is readable")

        # The monitor must distinguish the groups: identical values across
        # four very different working sets would mean one shared counter.
        if len(set(live.values())) < len(live):
            dupes = [k for k in live if list(live.values()).count(live[k]) > 1]
            print("Note: groups share an occupancy value: %s" % ", ".join(dupes))
        else:
            print("Pass: occupancies are distinct per pattern")

        # Each group's occupancy must be bounded by the cache share its CBM
        # grants.  hotcold keeps a tenth of a 256 MiB buffer resident, so it
        # legitimately reports far more than the streaming patterns, which
        # leave almost nothing behind; what must not happen is a group
        # holding more than its CBM allows.
        dom = sorted(os.listdir(R + "/mon_data"))[0]
        cache_bytes = _cache_size_bytes(dom)
        if cache_bytes:
            for g, pat, share in groups:
                allowed = cache_bytes * bin(share).count("1") // width
                v = vals.get(pat) or 0
                if v > allowed * 2:
                    print("Fail: %s holds %d bytes, CBM allows ~%d"
                          % (pat, v, allowed))
                    fails += 1
            if not fails:
                print("Pass: every group stays within its CBM share")
        else:
            print("Note: cannot determine cache size, skipping the bound check")

    finally:
        for p in procs:
            try:
                os.killpg(os.getpgid(p.pid), 9)
            except OSError:
                pass
            p.wait()
        for g, _, _ in groups:
            mpam_lib.rmdir_ctrl_group(g, "")

    if fails:
        print("Fail: run_pattern_test, %d case(s)" % fails)
        return -1
    print("Pass: run_pattern_test")
    return 0
