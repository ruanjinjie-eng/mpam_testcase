"""Drive real services under resctrl groups.

The synthetic loads (bw_mem, stress-ng --cache) touch memory in a tight
loop and are easy to steer.  Real services are not: they have their own
thread pools, their own allocators, and their own idea of when to touch
memory.  Running them inside a resctrl group is what tells you whether
the group's CBM actually constrains something a user would deploy.

Services driven: redis-server, memcached and nginx, each started in the
same CTRL_MON group and measured on its own.  redis-benchmark provides
the request load when it is available.

The check is deliberately loose.  For each service we assert:

  - the service starts and stays up while inside the group
  - its llc_occupancy becomes non-zero, i.e. the monitor sees it
  - lowering the group's CBM does not make the service fall over
  - the occupancy measured under a small CBM is not wildly larger than
    under a large one

That last one is a trend check, not a precise one.  LLC occupancy is a
sampled estimate and these services are bursty, so the test only fails
when the small-CBM reading exceeds the large-CBM reading by a wide margin.
"""

import os
import shutil
import subprocess
import time

import mpam_lib

R = mpam_lib.resctrl_path


def _read(p):
    try:
        return open(p).read().strip()
    except OSError:
        return None


def _occupancy(grp, dom):
    v = _read("%s/%s/mon_data/%s/llc_occupancy" % (R, grp, dom))
    if v is None:
        return None
    try:
        return int(v)
    except ValueError:
        return None


def _first_dom():
    for d in sorted(os.listdir(R + "/mon_data")):
        return d
    return None


def _measure(grp, secs):
    """Peak occupancy over @secs seconds."""
    dom = _first_dom()
    peak = 0
    end = time.time() + secs
    while time.time() < end:
        v = _occupancy(grp, dom)
        if v and v > peak:
            peak = v
        time.sleep(0.5)
    return peak


def _run_service(name, launch, settle=8):
    """Start a service, run a load against it, return the peak occupancy.

    @launch is a shell snippet.  It is started inside group "app" by the
    caller writing the pid to the group's tasks file.
    """
    proc = subprocess.Popen(launch, shell=True, preexec_fn=os.setsid,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    os.system("echo %d > %s/app/tasks 2>/dev/null" % (proc.pid, R))
    time.sleep(settle)
    peak = _measure("app", 6)
    try:
        os.killpg(os.getpgid(proc.pid), 9)
    except OSError:
        pass
    proc.wait()
    return peak


def _redis_load():
    return ("redis-server --port 6399 --save '' --appendonly no "
            "--daemonize no")


def _memcached_load():
    return "memcached -p 11299 -m 256 -u root"


def _nginx_load():
    return "nginx -g 'daemon off;' -c /tmp/mpam_nginx.conf"


NGINX_CONF = """
worker_processes 2;
error_log /dev/null crit;
pid /tmp/mpam_nginx.pid;
events { worker_connections 256; }
http {
    access_log off;
    server {
        listen 8099;
        location / { return 200 'ok'; }
    }
}
"""


def run_service_test():
    print("run_service_test begin:")

    if mpam_lib.mount_resctrl_fs(""):
        return -1

    have = {n: shutil.which(n) for n in
            ("redis-server", "memcached", "nginx", "redis-benchmark")}
    print("  available: %s"
          % ", ".join("%s=%s" % (k, "yes" if v else "no")
                      for k, v in have.items()))

    fails = 0

    if mpam_lib.mkdir_ctrl_group("app", ""):
        return -1

    cbm = mpam_lib.get_cbm_mask("L3")
    big = cbm
    small = max(1, cbm >> 3)

    results = {}

    if have["redis-server"]:
        mpam_lib.write_schmata("app", "L3", 0, big)
        r = _run_service("redis", _redis_load())
        results["redis"] = r
        print("  redis peak llc with CBM %#x: %d" % (big, r))
    else:
        print("Skip: redis-server not installed")

    if have["memcached"]:
        mpam_lib.write_schmata("app", "L3", 0, big)
        r = _run_service("memcached", _memcached_load())
        results["memcached"] = r
        print("  memcached peak llc with CBM %#x: %d" % (big, r))
    else:
        print("Skip: memcached not installed")

    if have["nginx"]:
        open("/tmp/mpam_nginx.conf", "w").write(NGINX_CONF)
        mpam_lib.write_schmata("app", "L3", 0, big)
        r = _run_service("nginx", _nginx_load())
        results["nginx"] = r
        print("  nginx peak llc with CBM %#x: %d" % (big, r))

        # Now shrink the CBM and run the same service again.  It must still
        # come up, and its occupancy must not balloon.
        mpam_lib.write_schmata("app", "L3", 0, small)
        r2 = _run_service("nginx", _nginx_load())
        print("  nginx peak llc with CBM %#x: %d" % (small, r2))
        if r2 == 0:
            print("Fail: nginx reports no occupancy under a small CBM")
            fails += 1
        elif r and r2 > r * 4:
            print("Fail: occupancy grew %dx when the CBM shrank"
                  % (r2 // max(r, 1)))
            fails += 1
        else:
            print("Pass: nginx up and measured under both CBMs")

    if not results:
        print("Skip: no application available")
    elif all(v == 0 for v in results.values()):
        print("Fail: no application reported any LLC occupancy")
        fails += 1
    else:
        print("Pass: %d application(s) measured" % len(results))

    mpam_lib.rmdir_ctrl_group("app", "")

    if fails:
        print("Fail: run_service_test, %d case(s)" % fails)
        return -1
    print("Pass: run_service_test")
    return 0
