# MPAM mba_MBps: hardware test notes

Same test suite, run on a HiSilicon HIP12 (S950X00, 2x Kunpeng 950 7592C,
384 CPUs, 1 TB) instead of QEMU.  Kernel is v7.4-rc3 with the MPAM
mba_MBps series; firmware describes 256 MSCs through the ACPI MPAM table.

Two things differ from the QEMU model and shape every result below:

  - The PE reports 32 PARTIDs and 4 PMGs (MPAMIDR_EL1), while the memory
    system components advertise 256.  The system-wide value is the
    smaller one, so resctrl sees 32 CLOSIDs and 4 PMGs; 4 x 32 = 128
    RMIDs.

  - A memory-side MBWU counter here reports a bandwidth, not a byte
    count since the last reset: with a read-only stream the register
    holds one value across repeated samples and follows the load
    linearly between 20 and 71 GB/s.  Its unit is 4 MB/s per LSB.  The
    kernel converts that to bytes per second in the MPAM layer and tells
    resctrl the event is a rate, so it is not differenced.

## mba_MBps convergence

Baseline with no limit is ~82 GB/s.  The controller lowers MBW_MAX one
step per second, so targets near the bottom of the range take minutes to
reach.

  - A 49 GB/s target converges to ~40 GB/s, and 70 GB/s to ~82 GB/s.
    Both land inside the tolerance; the response is monotonic, a lower
    target always ends below a higher one.

  - Exact convergence is not achievable.  MBW_MAX is far from linear in
    bandwidth here: one step from the bottom, 0.88%, still passes
    ~11 GB/s, a fifth of peak.  A 5 GB/s target therefore drives MBW_MAX
    to its minimum and stays there, and 20 GB/s stops at ~11 GB/s
    because the controller's next-step estimate overshoots the target.

  - MBW_MAX is written with HARDLIM (bit 31) set throughout.

  - A load generator has to be running for the whole test.  MBWU only
    advances when memory is being allocated, so a generator that exits
    half way through makes the readings fall to zero, which looks
    exactly like the controller throttling correctly.

## Counter assignment modes

On a plain mount resctrl starts in mbm_event mode, which is what the
handbook asks for when counters can be assigned:

  - `mbm_assign_mode` shows `[mbm_event]`, `num_mbm_cntrs` is 256 per
    domain and `available_mbm_cntrs` is 255: the default group already
    holds one.

  - `mbm_assign_on_mkdir` is 1, so a new group gets a counter:
    available drops 255 -> 254 and `mbm_L3_assignments` in the new group
    reads `mbm_total_bytes:0=e;1=e;2=e;3=e`.

  - Writing `mbm_total_bytes:0=_` to `mbm_L3_assignments` leaves that
    domain unassigned and reading `mbm_total_bytes` there returns
    `Unassigned`; writing `=e` back makes it readable again.  The `*`
    form applies to every domain.

  - Setting `mbm_assign_on_mkdir` to 0 makes a group created afterwards
    report `_` for every domain.

  - Malformed input, an out-of-range domain and an unknown event are all
    refused with a non-zero exit status.

With the software controller enabled the mode is pinned:

  - An mba_MBps mount shows `[default]`.

  - Writing `mbm_event` is refused: exit status 1, `last_cmd_status`
    reads `Unsupported assign mode`, and the mode does not change.  This
    is the behaviour the handbook describes, "while the MBA software
    controller is enabled the mode cannot be switched back".

  - Writing `default` succeeds, as it is already the current mode.

  - `event_filter` under `info/L3_MON/event_configs` returns -EINVAL
    with an explanation in `last_cmd_status`, matching "accessible only
    when mbm_event counter assignment mode is enabled".

`num_rmids` reports 128 in both modes, which is 4 PMGs x 32 CLOSIDs
either way.

## What this platform cannot show

  - The QEMU cases that need a small counter pool (8 counters with 32
    PARTIDs, 64 counters with 4 PMGs, `--max-lim 1` refusing the mount,
    `-o cdp,mba_MBps` being refused) need QEMU's MPC model to provide those limits.
    This machine has 256 counters, so CLOSIDs stay at 32 and RMIDs at
    128 whatever the mode; there is no way to reach the capped states.

  - `available_mbm_cntrs` is 255 rather than 256 for the reason above,
    not because a counter is missing.

## Running it

    # continuous read-only stream, restarted as it finishes
    cat > /tmp/mbw_load.sh <<'EOF'
    #!/bin/sh
    while :; do taskset -c 0-15 /tmp/rw 0 1024 20; done
    EOF

    MBPS_WORKLOAD=/tmp/mbw_load.sh \
        python3 mpam_mbps/mba_mbps_test.py --workload /tmp/mbw_load.sh

`mba_mbps_test.py` no longer boots a VM: it runs `init_mba_mbps.sh`
directly and judges by what the script reports.  A run takes about five
minutes, most of it waiting for MBW_MAX to step down.
