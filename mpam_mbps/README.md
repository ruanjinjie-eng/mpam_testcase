# mba_MBps（MPAM MBA 软件控制器）QEMU 测试用例

验证 resctrl 的 `-o mba_MBps` 挂载在 MPAM 上把绝对带宽目标（MiB/s）
收敛到实测带宽：反馈环程序列化 MBW_MAX（含 HARDLIM 位），MBWU 计数器
采样收敛。覆盖正例、软限拒绝、计数器分配模式生命周期、CLOSID/RMID
上限（分组与 PMG 收缩两个维度）。

要求内核：mainline（v7.4-rc3 基线）+
`fs/resctrl: Support mba_MBps on MPAM` 系列（mpam-mba-mbps_v3_7）。
内核不带该系列时，mba_MBps 挂载被拒，可用 `--expect refuse` 验证
拒绝路径。

## 用例

| 脚本 | 命令 | 判据 |
|---|---|---|
| mba_mbps_test.py | `--image Image` | 7000/9000 目标在 ±300 内收敛；qtest 读 MBW_MAX.HARDLIM=1 |
| 同上 | `--init lifecycle --expect skip` | 手动切 default（32/8）、mba 挂载（8/8、期间拒绝切回 mbm_event）、卸载还原 32/32 |
| 同上 | `--max-lim 1 --expect refuse` | 软限-only 模型拒绝 mba_MBps，普通挂载成功 |
| mba_groups_test.py | `--mode v3` | 8 计数器上限：7 组可建、第 8 个 mkdir 失败、g1 被限速 |
| mba_pmg_cap_test.py | `--mode plain/mba/cdp` | pmg-max=3+64 计数器：32/128 → 32/64 → 32/128；cdp,mba_MBps 拒绝 |

KUnit 结果在 guest log 的 KTAP 输出里（`grep -c '] +ok'`，当前 127
用例 0 失败）。

## 依赖与路径

- QEMU：`$MPAM_HOME/qemu/build/qemu-system-aarch64`（`QEMU_BIN` 可覆盖），
  pmg 用例默认 `$MPAM_HOME/qemu-pmg/build/...`（需要 pmg-max 属性的
  本地 QEMU 修改）。
- busybox（aarch64）：默认取
  `$MPAM_HOME/mpam_qemu_test_v2/initrd/rootfs/bin/busybox`，
  `MBPS_BUSYBOX` 可覆盖。initramfs 由脚本现场打包进 `logs/`。
- UEFI 固件：/usr/share/AAVMF、/usr/share/qemu-efi-aarch64。

9000 目标在容差边界随 TCG 噪声两侧摆动（8630-8770），MBW_MAX 终值
不变（0x8000e665）；判 FAIL 时重跑或对照 MBW_MAX 寄存器读数。
