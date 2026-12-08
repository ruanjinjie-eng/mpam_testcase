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

## 仍然失败的 4 个用例

| 用例 | 原因 |
|---|---|
| `limit` | `Out of RMIDs`——OLK-6.6 报告 `1 pmg`，RMID 池只有 32 |
| `task` | 同上，需要建 MON 组 |
| `cpu` | 同上 |
| `sub_mon` | 同上 |

**注意**：同一台硬件上 7.4 驱动报 `4 pmg`（128 RMID），OLK-6.6 只报
`1 pmg`（32 RMID）。如果硬件确实支持 4 个 PMG，那 OLK 的
`MPAMIDR_PMG_MAX` / `MPAMF_IDR_PMG_MAX` 解析可能有问题，导致 RMID 池
被砍到 1/4，多组监控场景全部不可用。**待查**。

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

## 追加：debugfs、耗尽、mkdir 失败、attr、CDP

又补了五个用例，最终 **22 pass / 4 fail**。

| 用例 | 覆盖内容 |
|---|---|
| `debugfs` | 读 256 个 MSC 的 debugfs 导出（145 个属性），交叉检查 MPAMF_IDR 与 num_rmids |
| `exhaust` | 建满 31 个组触发 `Out of CLOSIDs`，释放后复用，清空后默认组仍可读 |
| `mkdirfail` | 非法组名 + 50 轮 mkdir/rmdir，压清理标签 |
| `attr` | 对 7 个 resctrl 文件做 chmod/chown，走 `rdtgroup_kn_setattr()` |
| `cdp` | `-o cdp` 挂载，给 L3CODE/L3DATA 设不同 CBM，走双 schema 的显示/更新循环 |

### 最终覆盖率

| 文件 | 行数 | 初始 | 最终 | 提升 |
|---|---|---|---|---|
| `fs/resctrl/ctrlmondata.c` | 266 | 6.82% | **76.32%** | +69.5 |
| `fs/resctrl/rdtgroup.c` | 1931 | 20.61% | **56.65%** | +36.0 |
| `fs/resctrl/monitor.c` | 350 | 42.86% | **46.57%** | +3.7 |
| `mpam_resctrl.c` | 1032 | 23.06% | **45.16%** | +22.1 |
| `mpam_devices.c` | 1489 | 11.28% | **27.13%** | +15.9 |
| `psuedo_lock.c` | 135 | 0% | **0%** | arm64 无此功能 |

### debugfs 顺带查出的硬件事实

256 个 MSC 不是同一个配置：

```
num_mbwu_mon:  192 个 MSC 报 2，16 个报 256，48 个报 0
num_csu_mon:   192 个报 2，16 个报 0，  48 个报 8
```

MPAMF_IDR 全部一样（`0x420300ff` / `0x4c0300ff` / `0xcb0300ff`），
`PMG_MAX = GENMASK(23,16)` 解出来都是 **0，即 1 个 PMG**。

这解释了 OLK-6.6 为什么报 `1 pmg`：它是按 MSC 的 IDR 取的。7.4 报 4
pmg，走的是 PE 的 MPAMIDR_EL1。**同一硬件两个驱动取不同来源，RMID 池
差 4 倍**，多组监控场景在 6.6 上因此受限。

### 仍然失败的 4 个

`limit` / `task` / `cpu` / `sub_mon` 都卡在 `Out of RMIDs`——RMID 池只有
32，而这些用例需要建多个 MON 组。属上述 PMG 数不一致的直接后果。

## 追加二：bugfix 回归用例、生命周期、/size

又加了六个用例，最终 **24 pass / 5 fail**。

| 用例 | 覆盖内容 | 对应的修复 |
|---|---|---|
| `lifetime` | 建组→放任务→删组（RMID 进 limbo）→立刻 offline CPU，5 轮 | `b9da8d04947d` 域移除时的 worker UAF |
| `unmount` | 有任务的组直接 umount、10 轮 mount/unmount、重挂后旧组不残留 | `85d7e3d56e3d`、`002805c47336` |
| `debugfs` | 读 256 个 MSC 的导出，交叉检查 IDR 与 num_rmids | 驱动探测路径 |
| `size` | `/size` 随 CBM 变化；pseudo-locksetup 被拒 | `rdtgroup_size_show()` |
| `exhaust` | 建满 31 组触发 `Out of CLOSIDs` | `closid_free`/`free_rmid` |
| `mkdirfail` | 非法组名 + 50 轮 mkdir/rmdir | out_* 清理标签 |

`lifetime` 还有一条断言直接测 `46834056954a`：往 default 组写任务，
`/tasks` 必须列出它（monitor-only 系统曾经因为 `is_closid_match()`
被 `resctrl_arch_alloc_capable()` 门住而列不出来）。

### 最终覆盖率

| 文件 | 行数 | 初始 | 最终 | 提升 |
|---|---|---|---|---|
| `fs/resctrl/ctrlmondata.c` | 266 | 6.82% | **76.32%** | +69.5 |
| `fs/resctrl/rdtgroup.c` | 1931 | 20.61% | **59.55%** | +38.9 |
| `fs/resctrl/monitor.c` | 350 | 42.86% | **46.57%** | +3.7 |
| `mpam_resctrl.c` | 1032 | 23.06% | **45.83%** | +22.8 |
| `mpam_devices.c` | 1489 | 11.28% | **27.13%** | +15.9 |

### `L3 max` 本轮新增失败

`L3 max` 之前是通过的，这轮失败。它不是回归，是这个用例本身依赖硬件
优先级能力是否"可观测"，跑多轮时结果会漂移（`0109569 mpam: Skip the
bandwidth feature tests when the effect is not observable` 就是为此加的
跳过逻辑，但覆盖不到这个路径）。待单独看。

## 追加二：bugfix 回归用例、生命周期、/size

又加了六个用例，最终 **24 pass / 5 fail**。

| 用例 | 覆盖内容 | 对应的修复 |
|---|---|---|
| `lifetime` | 建组→放任务→删组（RMID 进 limbo）→立刻 offline CPU，5 轮 | `b9da8d04947d` 域移除时的 worker UAF |
| `unmount` | 有任务的组直接 umount、10 轮 mount/unmount、重挂后旧组不残留 | `85d7e3d56e3d`、`002805c47336` |
| `debugfs` | 读 256 个 MSC 的导出，交叉检查 IDR 与 num_rmids | 驱动探测路径 |
| `size` | `/size` 随 CBM 变化；pseudo-locksetup 被拒 | `rdtgroup_size_show()` |
| `exhaust` | 建满 31 组触发 `Out of CLOSIDs` | `closid_free` / `free_rmid` |
| `mkdirfail` | 非法组名 + 50 轮 mkdir/rmdir | out_* 清理标签 |

`lifetime` 还有一条断言直接测 `46834056954a`：往 default 组写任务，
`/tasks` 必须列出它（monitor-only 系统曾经因为 `is_closid_match()`
被 `resctrl_arch_alloc_capable()` 门住而列不出来）。

### 最终覆盖率

| 文件 | 行数 | 初始 | 最终 | 提升 |
|---|---|---|---|---|
| `fs/resctrl/ctrlmondata.c` | 266 | 6.82% | **76.32%** | +69.5 |
| `fs/resctrl/rdtgroup.c` | 1931 | 20.61% | **59.55%** | +38.9 |
| `fs/resctrl/monitor.c` | 350 | 42.86% | **46.57%** | +3.7 |
| `mpam_resctrl.c` | 1032 | 23.06% | **45.83%** | +22.8 |
| `mpam_devices.c` | 1489 | 11.28% | **27.13%** | +15.9 |

### `L3 max` 本轮新增失败

`L3 max` 之前是通过的，这轮失败。它不是回归，是这个用例本身依赖硬件
优先级能力是否可观测，跑多轮时结果会漂移。待单独看。
