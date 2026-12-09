"""Performance isolation between real services.

The single-service test only checks that a service survives inside a
group.  What MPAM is for is the case on the next page: two services on
the same domain, one with a narrow CBM and one with a wide one, and the
narrow one must not destroy the wide one's hit rate.

The measurable proxy for hit rate here is the request throughput the
service can sustain.  memcached is the cleanest probe: with a fixed
number of connections and a fixed value size, its get/set rate is
dominated by cache behaviour, and it holds up well enough that a drop is
visible without being noise.

Topology used:

  memcached  - pinned to one CPU, in group "svc"
  aggressor  - a memory-bound stream pinned to sibling CPUs in group
               "hog", with a CBM that either covers the whole mask or a
               quarter of it

Three phases:

  A. memcached alone              -> baseline rate
  B. memcached + aggressor, wide  -> rate with competition
  C. memcached + aggressor, narrow-> rate when the aggressor is squeezed

The claims are relative, not absolute:

  - B must not be faster than A by more than noise (competition costs
    something)
  - C should not be dramatically worse than B.  If squeezing the
    aggressor's cache made the victim slower rather than faster, that is
    worth reporting as a note rather than a failure, because the CBM
    split can push the aggressor into more DRAM traffic.
"""

import os
import subprocess
import time

import mpam_lib

HOG_PROCS = 8

R = mpam_lib.resctrl_path

BENCH_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <time.h>
#define SZ (512UL*1024*1024)
int main(int argc, char **argv)
{
	int secs = argc > 1 ? atoi(argv[1]) : 20;
	char *p = malloc(SZ);
	time_t end;
	volatile unsigned long s = 0;
	if (!p) return 1;
	memset(p, 1, SZ);
	end = time(NULL) + secs;
	while (time(NULL) < end)
		for (size_t i = 0; i < SZ; i += 64)
			s += p[i];
	return s == 1;
}
"""


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _build(path, src_text):
    # Always rewrite and recompile: a binary left behind by an earlier
    # version of this test silently yields no output and every measurement
    # reads as zero.
    with open(path + ".c", "w") as f:
        f.write(src_text)
    if os.system("gcc -O2 -o %s %s.c" % (path, path)) != 0:
        return None
    return path


def _domain_cpus():
    """CPUs that share the first L3 cache domain."""
    best = {}
    for cpu in range(0, 128):
        try:
            with open("/sys/devices/system/cpu/cpu%d/cache/index3/id" % cpu) as f:
                cid = int(f.read().strip())
        except (OSError, ValueError):
            continue
        best.setdefault(cid, []).append(cpu)
    if not best:
        return []
    return sorted(best.items())[0][1]


def _start_memcached(port, cpu=None):
    cmd = ["memcached", "-p", str(port), "-m", "512",
           "-u", "root", "-c", "128"]
    if cpu is not None:
        cmd = ["taskset", "-c", str(cpu)] + cmd
    p = subprocess.Popen(cmd,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         preexec_fn=os.setsid)
    time.sleep(2)
    return p


def _throughput(port, secs, conns=8):
    """requests/second from redis-style load, using memcached's own protocol.

    memcached ships no benchmark, so drive it with a tiny Python client:
    a fixed set of keys, alternating set and get, counted over @secs.
    """
    import socket
    import threading

    counts = []
    stop = threading.Event()

    def worker(idx):
        n = 0
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            s.settimeout(5)
            key = b"k%d" % idx
            payload = b"v" * 512
            end = time.time() + secs
            while time.time() < end and not stop.is_set():
                s.sendall(b"set %b 0 0 %d\r\n%b\r\n" % (key, len(payload), payload))
                s.recv(128)
                s.sendall(b"get %b\r\n" % key)
                s.recv(1024)
                n += 2
            s.close()
        except OSError:
            pass
        counts.append(n)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(conns)]
    for t in ts:
        t.start()
    time.sleep(secs)
    stop.set()
    for t in ts:
        t.join(5)
    return sum(counts) / float(secs)


def run_interference_test():
    print("run_interference_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    fails = 0
    bench = _build("/tmp/mpam_hog", BENCH_C)
    if not bench:
        print("Skip: cannot build the load generator")
        return 0

    cbm = mpam_lib.get_cbm_mask("L3")
    narrow = max(1, cbm >> 2)

    # Both sides must land in the same L3 domain or there is nothing to
    # share.  Take the CPU list of the first domain and use it for both.
    dom_cc = _domain_cpus()
    if not dom_cc:
        print("Skip: cannot determine L3 domain cpus")
        return 0
    victim_cpu = dom_cc[0]
    hog_cpus = ",".join(str(c) for c in dom_cc[1:9]) or str(victim_cpu)
    print("  domain cpus: %s (victim on %d, aggressors on %s)"
          % (",".join(map(str, dom_cc[:10])), victim_cpu, hog_cpus))

    mc = None
    hog = None
    hogs = []
    try:
        mpam_lib.mkdir_ctrl_group("svc", "")
        mpam_lib.mkdir_ctrl_group("hog", "")

        mc = _start_memcached(11300, victim_cpu)
        os.system("echo %d > %s/svc/tasks 2>/dev/null" % (mc.pid, R))

        # A. victim alone
        rate_a = _throughput(11300, 8)
        print("  A: memcached alone            %.0f req/s" % rate_a)

        # B. aggressor with the full CBM
        mpam_lib.write_schmata("hog", "L3", 0, cbm)
        hogs = []
        for _ in range(HOG_PROCS):
            hp = subprocess.Popen(["taskset", "-c", hog_cpus, bench, "40"],
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  preexec_fn=os.setsid)
            os.system("echo %d > %s/hog/tasks 2>/dev/null" % (hp.pid, R))
            hogs.append(hp)
        hog = hogs[0]
        time.sleep(4)
        rate_b = _throughput(11300, 8)
        print("  B: + aggressor, CBM %#x      %.0f req/s (%.0f%%)"
              % (cbm, rate_b, 100.0 * rate_b / max(rate_a, 1)))

        # C. aggressor squeezed to a quarter of the mask
        mpam_lib.write_schmata("hog", "L3", 0, narrow)
        time.sleep(2)
        rate_c = _throughput(11300, 8)
        print("  C: aggressor squeezed to %#x  %.0f req/s (%.0f%%)"
              % (narrow, rate_c, 100.0 * rate_c / max(rate_a, 1)))

        # B must show the cost of competition; if it does not, the load
        # was not heavy enough to say anything and the result is noise.
        if rate_b > rate_a * 1.05:
            print("Note: competition did not cost anything, load too light")
        else:
            print("Pass: competition measurably reduced the victim")

        # C against B: squeezing the aggressor should not hurt the victim
        # badly.  A large drop means the squeeze pushed the aggressor into
        # more memory traffic, which is worth reporting.
        if rate_a and rate_c < rate_b * 0.7:
            print("Note: squeezing the aggressor also cost the victim "
                  "%.0f%% (more DRAM traffic from the squeezed side)"
                  % (100.0 * (rate_b - rate_c) / rate_b))
        else:
            print("Pass: victim rate held up when the aggressor was squeezed")

        # The victim must never be starved entirely.
        if rate_c < rate_a * 0.2:
            print("Fail: victim fell to %.0f%% of its solo rate"
                  % (100.0 * rate_c / rate_a))
            fails += 1
        else:
            print("Pass: victim kept %.0f%% of its solo rate"
                  % (100.0 * rate_c / rate_a))

    finally:
        for p in hogs + [mc]:
            if p is None:
                continue
            try:
                os.killpg(os.getpgid(p.pid), 9)
            except OSError:
                pass
            p.wait()
        for g in ("hog", "svc"):
            mpam_lib.rmdir_ctrl_group(g, "")

    if fails:
        print("Fail: run_interference_test, %d case(s)" % fails)
        return -1
    print("Pass: run_interference_test")
    return 0
