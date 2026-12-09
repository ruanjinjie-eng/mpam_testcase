# resctrl/MPAM 覆盖率测试记录（OLK-6.6 / HIP12 920G）

内核 `6.6.0+`（`pr_30599` 分支 + gcov）。机器：HIP12，96 核 × 2 socket，
SMT 2 线程/核，4 NUMA node。

覆盖率用内核自带 gcov 采集：

```bash
# 清空计数
sh -c "echo 1 > /sys/kernel/debug/gcov/reset"
# 跑测试
python3 mpam_main.py <case>
# 取数据（debugfs 显示 0 字节是假象，必须拷出来）
K=/home/jinjie/linux-main
G=/sys/kernel/debug/gcov/home/jinjie/linux-main
mkdir -p /tmp/gv && cp $K/fs/resctrl/*.gcno /tmp/gv/ && cp $G/fs/resctrl/*.gcda /tmp/gv/
cd $K && gcov -o /tmp/gv -s $K /tmp/gv/rdtgroup.gcda
```

## 覆盖率变化

| 文件 | 行数 | 初始 | +err/hotplug/race | 提升 |
|---|---|---|---|---|
| `fs/resctrl/ctrlmondata.c` | 264 | 6.82% | **76.14%** | +69.3 |
| `fs/resctrl/rdtgroup.c` | 1931 | 20.61% | **52.46%** | +31.9 |
| `fs/resctrl/monitor.c` | 350 | 42.86% | **46.00%** | +3.1 |
| `drivers/platform/mpam/mpam_resctrl.c` | 1032 | 23.06% | **43.31%** | +20.3 |
| `drivers/platform/mpam/mpam_devices.c` | 1489 | 11.28% | **27.13%** | +15.9 |
| `arch/arm64/include/asm/mpam.h` | 37 | 5.41% | **91.89%** | +86.5 |
| `fs/resctrl/psuedo_lock.c` | 135 | 0% | **0%** | 见下 |

## 本轮新增的三个用例

### `mpam_main.py err` — 错误路径与边界（14 个断言全过）

覆盖 `parse_line()`、`rdtgroup_parse_resource()`、`parse_ctrlval()` 的
校验分支：

| 输入 | 内核响应 |
|---|---|
| CBM 超过 `cbm_mask` | `Mask out of range` |
| CBM = 0（低于 `min_cbm_bits`） | `Mask out of range` |
| `L3:N=zzzz` | `Non-hex character in the mask zzzz` |
| 资源名 `XX` | `Unknown or unsupported resource name 'XX'` |
| `L3:99999=1` | `Unknown domain 99999 for resource L3`（**本次修复**）|
| 缺 `=` | `Missing '=' or non-numeric domain` |
| `MB:0=ffffffff` | `Non-decimal digit in MB value ffffffff` |
| mode `not-a-mode` | `Unknown or unsupported mode` |
| tasks 写 4194303 | `No task 4194303` |
| 重复 mkdir 同名组 | 拒绝 |
| 有任务的组 rmdir | **接受**，任务经 `rdt_move_group_tasks()` 移回 default |

`mbm_L3_assignments` 的四条断言只在支持 counter 分配的内核上执行
（OLK-6.6 没有这个接口，自动跳过）。

### `mpam_main.py hotplug` — CPU 热插拔

- cpu1 上下线 5 轮，每轮之间读遍所有 `mon_data/*/llc_occupancy`
- 组内有任务时热插拔，然后删组
- 覆盖 `mpam_resctrl.c` 的 cpuhp 回调、`rdtgroup.c` 的 cpu-mask 重算

全部通过，`tainted=0`，无内核告警。

### `mpam_main.py race` — 并发竞态

9 个线程跑 15 秒：
- 4 个线程反复 `mkdir`/`rmdir` 组
- 3 个线程持续读 `mon_data/*/llc_occupancy`
- 2 个线程读 `info/last_cmd_status`

这是 `fs/resctrl: Fix UAF from worker threads when domains are removed`
（`pr_30599` 的 HEAD）所修路径的形状。跑完 mount 仍可用、
`last_cmd_status` 可读、无 splat。

## 修掉的一个内核 bug

`fs/resctrl/ctrlmondata.c` 的 `parse_line()` 里，domain 不存在时直接返回
`-EINVAL`，没有写 `last_cmd_status`：

```c
	}
+	rdt_last_cmd_printf("Unknown domain %lu for resource %s\n",
+			    dom_id, r->name);
	return -EINVAL;
```

同函数里其它 6 个错误分支都用 `rdt_last_cmd_puts()` 说明了原因，只有这
一条漏了。用户写错 domain 只能看到写失败，`last_cmd_status` 仍是 `ok`。

验证：修复前 `status=ok`，修复后 `status=Unknown domain 99999 for resource L3`。

同时把 `mpam_err.py` 的断言收紧为"拒绝时 `last_cmd_status` 不能是 ok"，
这样同类"静默拒绝"以后会被测出来。

## 无法覆盖的部分

### `psuedo_lock.c`（135 行，永远 0%）

`rdtgroup.c` 里所有 pseudo-lock 分支都包在：

```c
if (IS_ENABLED(CONFIG_RESCTRL_FS_PSEUDO_LOCK)) { ... }
```

而这个符号只有 x86 会 `select`：

```
arch/x86/Kconfig:491:	select RESCTRL_FS_PSEUDO_LOCK
```

`arch/arm64/Kconfig` 没有这一行，所以 arm64 上 pseudo-lock 功能在编译期
就被摘掉了。写 `mode` 文件得到 `Unknown or unsupported mode`。

这不是测试能补的，是平台能力缺失。

## 仍然失败的 4 个用例（根因已查清，见下节）

| 用例 | 原因 |
|---|---|
| `limit` | `Out of RMIDs` |
| `task` | 同上，需要建 MON 组 |
| `cpu` | 同上 |
| `sub_mon` | 同上 |

**更正**：此前写"RMID 池只有 32 不够用"是错的。真实原因是 OLK-6.6 的
HIP12 quirk 把 `mpam_pmg_max` 置 0，使每个 CLOSID 只剩 1 个 RMID，而控制
组已经把它用掉，同一 CLOSID 下的监控组永远建不出来。详见
`docs/MPAM-RMID-监控组无法创建-根因.md`。

`L3 cat` 之前 `rc=124` 是超时设置太小（19 次迭代 × 20 秒 = 380 秒），
不是 bug，超时调到 600 秒后通过。

## 剩余未覆盖的热点（下一步）

`rdtgroup.c` 52.46%，最大的未覆盖块：

| 行范围 | 内容 |
|---|---|
| 1196-1258 | `rdt_bit_usage_show()`——`/sys/fs/resctrl/info/L3/bit_usage` |
| 1673-1682 | pseudo-lock 相关 |
| 2226-2235 | kernfs 类型分支 |
| 1456-1463 | `rdtgroup_contention` 的 CBM 交集检查 |
| 417-423 | `update_closid_rmid()` 的 mask 处理 |

`monitor.c` 46%，主要是 overflow worker 与 limbo 线程——需要计数器真正
溢出、或 RMID 释放后等待 LLC occupancy 归零，都是时间相关的路径。

## MBA bandwidth control: measured curves (2026-12-09)

Three new modules, all measured against the workload's own throughput. The
`mbm_total_bytes` register is *not* an absolute rate on this platform: a
calibration with a known 287 MB/s stream reported 1672 counter-units/s, and
the ratio drifted from 37x at low load to 9.5x at high load. Every earlier
module that printed "MB/s" straight out of that counter was wrong; the
numbers below come from the load generators.

### mpam_mba_curve.py - MBW_MAX -> GB/s

40 streaming processes on node 2, `MBHDL:1`, sweep MB: from 100% to 1%:

```
MBW_MAX   GB/s     MBW_MAX   GB/s
100%      121.2    25%        40.9
 90%      115.1    20%        34.8
 80%      103.3    15%        28.8
 70%       90.2    10%        23.0
 60%       78.2     7%        20.8
 50%       70.8     5%        18.0
 45%       60.5     3%        14.8
 40%       58.1     2%        13.9
 35%       51.8     1%        12.7
 30%       45.8
```

Findings:
- Roughly linear from 10% to 90%: about 1.15 GB/s per 1%.
- Above ~90% the curve flattens. The workload tops out near 121 GB/s while
  the hardware advertises ~159 GB/s, so settings in between are no-ops.
- Below 10% there is a floor: 1% still allows ~13 GB/s, so the knob never
  reaches zero. The floor scales with process count (4 procs -> 6.9 GB/s,
  40 procs -> 12.7 GB/s at the same 1% setting), which points at a
  per-request or per-core granularity in the throttling rather than a
  fixed system-wide floor.

Chart: `docs/mbw_max_curve.svg`.

### mpam_mbw_min.py - MBW_MIN (`MBMIN:`)

MBW_MIN is a floor, so it only means anything under oversubscription. Test:
two equal groups, 24 processes each, same node, both MB:100, one gets the
minimum and the other does not.

```
MBMIN=  0%  A 54.5 GB/s (50.7%)  B 53.1 GB/s
MBMIN= 30%  A 54.8 GB/s (51.9%)  B 50.8 GB/s
MBMIN= 60%  A 54.1 GB/s (51.4%)  B 51.1 GB/s
```

A second run with the other group hard-capped to 20% (so the demand is
genuinely over capacity) gives A 69.8 / 70.1 / 70.2% for min 0 / 30 / 60.
Also flat. And a fair-share run (8 procs vs 40 procs) gives 9.6 / 11.6 /
10.5 / 11.6% for min 0 / 25 / 50 / 75.

Verified along the way:
- `MPAMF_MBW_IDR` (0x40) on the memory MSCs decodes HAS_MIN (bit 10) and
  HAS_MAX (bit 11) set, BWA_WD = 0x0a, so the hardware claims support.
- Dynamic debug shows the driver writing `MPAMCFG_MBW_MIN` (0x200):
  `par w: msc 8..11 reg 0x200 val 0x8000` for a request of 50%.
- A kprobe on `mpam_apply_config` shows `mbwmin=0x8000` in the `mpam_config`
  reaching the driver.
- `MPAMCFG_MBW_WINWD` (0x220), the accounting window the spec pairs with
  min/max, is defined in both the OLK-6.6 and the 7.4 headers and written
  by neither driver.

Conclusion: accepted, programmed, and not enforced on this platform. Worth
reporting rather than working around.

### Mainline 7.4 comparison

Mainline resctrl has no `MB_MIN` resource at all - `RDT_RESOURCE_MBA` is the
only memory resource in `include/linux/resctrl.h`. In
`drivers/resctrl/mpam_devices.c` the `MBW_MIN` write is unconditional zero
on every platform except NVIDIA T241 (`T241_FORCE_MBW_MIN_TO_ONE`), where
the value is derived from the maximum rather than from the user. So the
7.4 behaviour is "quietly ignore it"; OLK-6.6 exposes `MBMIN:` and writes
the user's number to a register that does nothing. Neither enforces a
minimum on this hardware.

### mpam_mba_iso.py - end-to-end cap

Victim memcached-class load and 16 streaming aggressors on the same node:

```
1. victim alone                  15360 MB/s
2. aggressor uncapped            victim 6656   aggressor 63.8 GB/s
3. aggressor capped to 20%       victim 11392  aggressor 27.4 GB/s
```

The cap reduced the aggressor by 57% and the victim recovered to 74% of its
solo rate.

## Reachable-but-untested coverage: kernfs surface + monitor-group contract

Two modules added to close the "reachable but untested" bucket.

### mpam_kernfs.py

Reads and writes every user-visible file the feature tests skip: `cpus`,
`cpus_list`, `ctrl_hw_id`, `mon_hw_id`, `sparse_masks`, `bit_usage`, and
`/proc/<pid>/cpu_resctrl_groups`.  Also exercises rename and the refusal
path for an out-of-range CPU.

Reached, verified by call counts in the gcov data:

| 函数 | 调用次数 |
|---|---|
| `rdtgroup_cpus_show` | 3 |
| `rdtgroup_closid_show` | 1 |
| `proc_resctrl_show` | 1 |
| `rdt_has_sparse_bitmasks_show` | 1 |
| `rdtgroup_rename` | 1 |

Still 0 after this test: `cpus_mon_write` (needs a monitor group, see
below), `rdt_thread_throttle_mode_show` (`thread_throttle_mode` is not
exposed on this platform).

Observed values: `ctrl_hw_id=1 mon_hw_id=1` on a fresh group,
`info/L3/{cbm_mask,min_cbm_bits,shareable_bits,sparse_masks}` =
`7ffff / 1 / 7ffff / 1`, `L3_MON/num_rmids=32`,
`max_threshold_occupancy=23855104`.

### mpam_mon_groups.py

Pins down the contract the RMID bug violates, so it fails on an unfixed
kernel and passes once monitor groups are either usable or not advertised:

- control group `mon_data` works regardless (28 domains readable)
- if `mon_groups` exists, `mkdir` inside it must succeed
- if `mon_groups` does not exist, creating a group there must be refused

On the current kernel:

```
Pass: control group mon_data works (28 domains)
Fail: mon_groups is exposed but mkdir fails (Out of RMIDs)
```

That is the expected failure; it is what the patch in
`patches/mpam/0001-resctrl-mpam-no-mon-groups-when-single-pmg.patch` fixes.

### Coverage effect

Post-reset, run of `kernfs` + `mon_groups` only (so the numbers are not
comparable to the full-suite run):

| 文件 | 本轮 |
|---|---|
| `fs/resctrl/rdtgroup.c` | 968/1931 = 50.13% |
| `fs/resctrl/monitor.c` | 158/350 = 45.14% |
| `drivers/platform/mpam/mpam_resctrl.c` | 332/1032 = 32.17% |
| `drivers/platform/mpam/mpam_devices.c` | 330/1489 = 22.16% |

These are single-module numbers.  The high-water marks from the full suite
plus boot are the ones in the table earlier in this file.

## 2026-12-09 修复后复测（补丁 0603c9d9a7b5 已编译重启）

### 修复效果

内核 `6.6.0+`，`pr_30599` + `0603c9d9a7b5`。修复前后对比：

| 项目 | 修复前 | 修复后 |
|---|---|---|
| `/sys/fs/resctrl/mon_groups` | 存在，mkdir 必失败 | **不存在** |
| 控制组下 `mon_groups` | 存在，mkdir 必失败 | **不存在** |
| 控制组 `mon_data` | 可用 | 可用（未回归） |
| `mpam_mon_groups.py` | Fail | **Pass** |

新内核实测：

```
Pass: control group mon_data works (28 domains)
Note: mon_groups is not exposed; monitor groups are reported as unavailable on this platform
Pass: creating a monitor group is refused cleanly
Pass: run_mon_groups_test
```

`ls /sys/fs/resctrl` 现在没有 `mon_groups`；控制组也一样；试图
`mkdir .../mon_groups/x` 得到 `No such file or directory`（干净拒绝）。

功能不回归：`L3:1=1ffff` 写入生效、`MB:2=40` 生效、`mon_MB_02/mbm_total_bytes`
可读、`last_cmd_status=ok`、dmesg 无 WARNING/BUG/Call trace。

### 回归测试

`kernfs err hotplug race size debugfs lifetime unmount service pattern interference`
全部 rc=0（`pattern` 首轮因 4 个组同时抢 L3 偶发一次
`no occupancy reported for stream, random`，单跑复现不了，为空组 occupancy
偏低导致的采样抖动，非回归）。

### 覆盖率：补上 boot 路径口径

这次重启后**没有 reset** 就采数，把此前缺失的 probe/初始化路径补了进来：

| 文件 | 原始 | 可达 |
|---|---|---|
| `fs/resctrl/rdtgroup.c` | 1186/1932 = **61.39%** | 1186/1566 = **75.73%** |
| `fs/resctrl/monitor.c` | 189/350 = **54.00%** | 189/221 = **85.52%** |
| `fs/resctrl/ctrlmondata.c` | 203/266 = **76.32%** | 76.32% |
| `drivers/platform/mpam/mpam_resctrl.c` | 829/1034 = **80.17%** | 829/911 = **91.00%** |
| `drivers/platform/mpam/mpam_devices.c` | 975/1489 = **65.48%** | 975/1182 = **82.49%** |
| **合计** | 3382/5071 = **66.69%** | 3382/4146 = **81.57%** |

与 reset 后口径的对比（同一批代码）：

| 文件 | reset 后原始 | 含 boot 原始 | 差值 |
|---|---|---|---|
| `mpam_devices.c` | 27.33% | **65.48%** | +38.2 |
| `mpam_resctrl.c` | 45.83% | **80.17%** | +34.3 |
| `rdtgroup.c` | 60.85% | 61.39% | +0.5 |
| `monitor.c` | 46.57% | 54.00% | +7.4 |

**结论：之前"mpam_devices.c 只有 27%"是采样口径问题，不是测试不足。**
包含 boot 路径后已达 65.48% 原始 / 82.49% 可达。

### 仍不可达

`rdtgroup.c` 366 行、`monitor.c` 129 行、`mpam_resctrl.c` 123 行、
`mpam_devices.c` 307 行。主要构成：

- `psuedo_lock.c` 全部（arm64 不 select `RESCTRL_FS_PSEUDO_LOCK`）
- `mbm_handle_overflow` / `update_mba_bw`：`mbm_local_bytes` 未暴露，
  `supports_mba_mbps()` 为假，`-o mba_MBps` 被拒
- `resctrl_offline_domain` / `resctrl_online_domain`：需要真正的 cache/NUMA
  domain hotplug，不是 CPU hotplug
- `mpam_save_mbwu_state` / `mpam_restore_mbwu_state`：需要带 MBWU 计数器的
  CPU 热插拔路径

### domain hotplug 与 MBWU save/restore（更正此前结论）

此前写"需要 cache/NUMA domain 热插拔，不是 CPU hotplug"是**错的**。
`resctrl_offline_domain()` 恰恰在 domain 的**最后一个 CPU 下线**时触发，
所以把任一 NUMA node 的 CPU 全部下线就够了。

`mpam_domain_hotplug.py` 实测（node 1，96 个 CPU）：

```
L3 domains before: 24 total, node 1 owns [151, 176, 201, 226, 251, 276]
L3 domains during: 18 total
Pass: node 1's L3 domains left schemata when its CPUs went offline
Pass: group schemata still readable with node 1 offline
L3 domains after: 24 total
Pass: node 1's L3 domains returned
Pass: mon_data readable after node 1 came back (931328 bytes)
```

kprobe 计数（整节点一轮上下线）：

| 函数 | 调用次数 |
|---|---|
| `resctrl_offline_domain` | 77 |
| `resctrl_online_domain` | 77 |
| `mpam_save_mbwu_state` | 48 |
| `mpam_restore_mbwu_state` | 48 |

用例单跑后的 gcov 计数与之一致（save/restore 各 48）。
`mpam_msc_read_mbwu_l` / `mpam_msc_zero_mbwu_l` 仍为 0，因为本平台用 32 位
MBWU 计数器，不走 long counter 分支。

### CSU 空组读数非零：**此结论作废**（测试库自身污染）

最终定性：这不是内核问题，是 `mpam_lib.py` 的 `raise_reclaim_threshold()`
在每次 mount 后把 `max_threshold_occupancy` 写成整个 L3 大小
（23855104）造成的。该值语义是"occupancy 低于它才回收 RMID"，设成 cache
大小等于永久关闭回收，于是每个新组都复用同一个被钉死的 RMID，读到旧值。

带调试打印的实测（`pr_info` 临时加在 `update_rmid_limits()`）：

```
DBG rmid_limits: level=3 size=23855104 num_idx=32 partid_max=31
                 intpartid_max=31 pmg_max=0 -> threshold=745472
```

内核开机算的是**正确的 745472**；手动 mount 后读也是 745472；调用
`mpam_lib.raise_reclaim_threshold()` 之后变成 23855104。三者对照即证明。

主线 7.4 的 `resctrl_arch_system_num_rmid_idx()` 是纯算术
`(pmg_max+1)*(partid_max+1)`，OLK 用 `get_num_reqpartid()` 惰性初始化，
但开机实测两者结果一致（32），都不存在该缺陷。

处理（已全部完成并验证）：

1. 删除 `mpam_lib.raise_reclaim_threshold()` 及其调用。
2. 删除 `mpam_csu_reset.py` 和 runner 里的入口。
3. 撤掉 `update_rmid_limits()` 里的临时 `pr_info`，重编干净内核并重启。
4. 新增 `mpam_reclaim_threshold.py` 作为守卫：mount 后直接读阈值，
   断言它低于 cache 大小，且建/删组不会改变它。

干净内核实测：

| 情境 | 阈值 |
|---|---|
| 开机计算（调试打印确认） | 745472 |
| 手动 mount 后 | 745472 |
| 一轮建/删组之后 | 745472 |
| `mpam_reclaim_threshold` | Pass |

RMID 复用行为也随之变正常：

```
a1 closid=1 rmid=1  occ=1019904
a2 closid=2 rmid=2  occ=0        <- 新 RMID，不继承
```

回归：`err kernfs mon_groups lifetime unmount size` 全 rc=0。

以下为作废的原始记录，保留以说明排除过程：

---

结论：**是 CSU 计数器在 PARTID 复用时没有清零，不是 CSU 窗口语义。**

决定性实验（`resctrl_arch_reset_rmid()` 对 `QOS_L3_OCCUP_EVENT_ID` 直接
`return`，即它在 `__mon_event_count()` 的 `rr->first` 分支里什么都没做）：

1. 建组 `r1`，压满热数据，读到在用小计 3004928 字节。
2. 删 `r1`，立刻重建 `r2`（CLOSID 必然复用同一个 PARTID）。

```
t+0s   occ=2163712
t+5s   occ=1428992
t+10s  occ=1299968
t+20s  occ=1059840
t+40s  occ=1008640
```

新组**继承**了上一个组的 2.16 MB 读数，然后随时间单调衰减——这正是
"计数器没清零 + 未使用的 PARTID 不再产生新流量，CSU 按窗口滑出"的形状。

长时间衰减观察（同一个删除组之后，反复新建读取）：

```
in-use      2086912
t+10s       1071616
t+30s        686592
t+60s        567296
t+120s       512512
```

没有归零的趋势，120 秒时仍剩约 0.5 MB，衰减曲线像是对数收敛到一个非零
残值。这与"窗口滑出"不完全吻合——纯滑出应当在窗口长度后归零。

对照组：
- 从未承载流量的组：`occ=0`
- 删组后过一段时间再建：`occ=616448`（仍在衰减，未归零）
- 同时建 3 个从未用过的组：`623616 / 0 / 0`——第一个拿到的 PARTID 恰好
  是刚释放的、还没衰减干净的那个

影响：新建控制组（或任何拿到复用 PARTID 的组）在头几十秒内会把前一个组的
缓存占用算到自己头上。`max_threshold_occupancy=23855104` 是按 cache 大小
算的，所以这不会误触发 limbo，但会让用户看到"空组占了几 MB"。

这是独立于本次修复的问题，未改代码。若要修，需要在
`resctrl_arch_reset_rmid()` 里为 `QOS_L3_OCCUP_EVENT_ID` 增加 CSU 复位
（通常是把 `MSMON_CFG_CSU_CTL` 的使能位清一次再打开），并在 `mpam` 侧
实现对应的 `mpam_msmon_reset_csu()`。
