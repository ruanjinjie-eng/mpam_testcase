# Copyright (c) 2025. Huawei Technologies Co.,Ltd.ALL rights reserved.
# This program is licensed under Mulan PSL v2.
# You can use it according to the terms and conditions of the Mulan PSL v2.
#          http://license.coscl.org.cn/MulanPSL2
# THIS PROGRAM IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
# EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
# MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
# See the Mulan PSL v2 for more details.

# #############################################
# @Author    :   Zeng Heng
# @Contact   :   zengheng4@huawei.com
# @Date      :   2025/07/12
# @License   :   Mulan PSL v2
# @Desc      :   Test "mpam" command
# #############################################

import os, sys, subprocess
import mpam_lib
from mpam_mbm import run_mbm_test
from mpam_mba import run_mba_test
from mpam_cmt import run_cmt_test
from mpam_cat import run_cat_test
from mpam_feat import run_prio_test, run_min_test, run_max_test
from mpam_limit import run_limit_test
from mpam_precision import run_precision_test, run_l3_precision_test
# from mpam_mon_limit import run_mon_limit_test, run_mon_1024_test
from mpam_task import run_task_test, run_sub_monitor_test
from mpam_cpu import run_cpu_test
from mpam_smmu import run_smmu_mon_test, run_smmu_part_test
from mpam_hdl import run_hdl_test
from mpam_err import run_error_path_test
from mpam_info import run_info_test
from mpam_attr import run_attr_test, run_cdp_test
from mpam_exhaust import run_exhaust_test, run_mkdir_fail_test
from mpam_debugfs import run_debugfs_test
from mpam_lifetime import run_worker_domain_test
from mpam_unmount import run_unmount_test
from mpam_size import run_size_test
from mpam_service import run_service_test
from mpam_pattern import run_pattern_test
from mpam_interference import run_interference_test
from mpam_mba_iso import run_mba_test as run_mba_iso_test
from mpam_mba_curve import run_mba_curve_test
from mpam_mbw_min import run_mbw_min_test
from mpam_mon_groups import run_mon_groups_test
from mpam_kernfs import run_kernfs_test
from mpam_domain_hotplug import run_domain_hotplug_test
from mpam_suspend import run_suspend_test
from mpam_reclaim_threshold import run_reclaim_threshold_test
from mpam_stress import run_hotplug_test, run_race_test

resctrl_path = "/sys/fs/resctrl"

def check_mount_point():
    test_info = "Check resctrl mountpoint exists"

    ret = os.path.exists(resctrl_path)
    if not ret:
        print("Fail: %s" % test_info)
        return -1

    print("Pass: %s" % test_info)
    return 0

def mpam_test_main(argv):
    if check_mount_point():
        return -1

    mount_opt = []

    if "cdp" in argv:
        mount_opt.append("cdp")
        cdp_enable = True
    else:
        cdp_enable = False

    if "L2" in argv:
        mount_opt.append("l2")

    if mpam_lib.mount_resctrl_fs(','.join(mount_opt)):
        return -1

    if "mbm" in argv:
        if "MB" in argv:
            if run_mbm_test("MB"):
                return -1
        if "L2" in argv:
            if run_mbm_test("L2"):
                return -1

    if "mba" in argv:
        if "MB" in argv:
            if run_mba_test("MB"):
                return -1

    if "cmt" in argv:
        if "L2" in argv:
            if run_cmt_test("L2"):
                return -1
        if "L3" in argv:
            if run_cmt_test("L3"):
                return -1

    if "cat" in argv:
        if "L2" in argv:
            if cdp_enable:
                if run_cat_test("L2CODE"):
                    return -1

                if run_cat_test("L2DATA"):
                    return -1
            else:
                if run_cat_test("L2"):
                    return -1

        if "L3" in argv:
            if cdp_enable:
                if run_cat_test("L3CODE"):
                    return -1

                if run_cat_test("L3DATA"):
                    return -1
            else:
                if run_cat_test("L3"):
                    return -1

    if "prio" in argv:
        if "MB" in argv:
            if run_prio_test("MB"):
                return -1
        if "L3" in argv:
            if run_prio_test("L3"):
                return -1

    if "max" in argv:
        if "L3" in argv:
            if mpam_lib.get_cpu_id() in ["950", "920G"]:
                if run_max_test("L3"):
                    return -1

    if "min" in argv:
        if "MB" in argv:
            if run_min_test("MB"):
                return -1
        if "L3" in argv:
            if mpam_lib.get_cpu_id() in ["950", "920G"]:
                if run_min_test("L3"):
                    return -1

    if "hdl" in argv:
        if "MB" in argv:
            if run_hdl_test("MB"):
                return -1

    if "limit" in argv:
        if run_limit_test():
            return -1

        # if run_mon_limit_test():
        #     return -1

        # if run_mon_1024_test():
        #     return -1

    if "precision" in argv:
        if "MB" in argv:
            if run_precision_test():
                return -1
        if "L3" in argv:
            if mpam_lib.get_cpu_id() in ["950", "920G"]:
                if run_l3_precision_test():
                    return -1

    if "task" in argv:
        if run_task_test():
            return -1

    if "cpu" in argv:
        if run_cpu_test():
            return -1

    if "sub_mon" in argv:
        if run_sub_monitor_test():
            return -1

    if "err" in argv:
        if run_error_path_test():
            return -1

    if "info" in argv:
        if run_info_test():
            return -1

    if "attr" in argv:
        if run_attr_test():
            return -1

    if "cdp" in argv and "attr" not in argv and len(argv) == 2:
        if run_cdp_test():
            return -1

    if "exhaust" in argv:
        if run_exhaust_test():
            return -1

    if "mkdirfail" in argv:
        if run_mkdir_fail_test():
            return -1

    if "debugfs" in argv:
        if run_debugfs_test():
            return -1

    if "lifetime" in argv:
        if run_worker_domain_test():
            return -1

    if "unmount" in argv:
        if run_unmount_test():
            return -1

    if "size" in argv:
        if run_size_test():
            return -1

    if "service" in argv:
        if run_service_test():
            return -1

    if "pattern" in argv:
        if run_pattern_test():
            return -1

    if "interference" in argv:
        if run_interference_test():
            return -1

    if "mba_iso" in argv:
        if run_mba_iso_test():
            return -1

    if "mba_curve" in argv:
        if run_mba_curve_test():
            return -1

    if "mbw_min" in argv:
        if run_mbw_min_test():
            return -1

    if "mon_groups" in argv:
        if run_mon_groups_test():
            return -1

    if "kernfs" in argv:
        if run_kernfs_test():
            return -1

    if "domain_hotplug" in argv:
        if run_domain_hotplug_test():
            return -1

    if "suspend" in argv:
        if run_suspend_test():
            return -1

    if "reclaim_threshold" in argv:
        if run_reclaim_threshold_test():
            return -1

    if "hotplug" in argv:
        if run_hotplug_test():
            return -1

    if "race" in argv:
        if run_race_test():
            return -1

    if "smmu" in argv:
        dev = "eno2"
        remote_ip = "192.168.1.31"

        for arg in argv:
            if arg.startswith("--dev="):
                dev = arg.split("=", 1)[1]

            if arg.startswith("--ip="):
                remote_ip = arg.split("=", 1)[1]

        if "mbm" in argv:
            if run_smmu_mon_test(dev, remote_ip):
                return -1

        if "mba" in argv:
            if run_smmu_part_test(dev, remote_ip):
                return -1

    return 0

if __name__ == "__main__":
    ret = mpam_test_main(sys.argv)
    sys.exit(ret)

