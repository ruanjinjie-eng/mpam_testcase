#!/bin/bash
# velinux HIP12 adapted test list.
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1

commands=(
    "python3 mpam_main.py L3 cmt"
    "python3 mpam_main.py L3 cat"
    "python3 mpam_main.py L3 cmt cdp"
    "python3 mpam_main.py L3 cat cdp"
    "python3 mpam_main.py L3 max"
    "python3 mpam_main.py L3 min"
    "python3 mpam_main.py L3 prio"

    "python3 mpam_main.py MB mbm"
    "python3 mpam_main.py MB mba"
    "python3 mpam_main.py MB min"
    "python3 mpam_main.py MB prio"
    "python3 mpam_main.py MB hdl"

    "python3 mpam_main.py limit"
    "python3 mpam_main.py MB precision"
    "python3 mpam_main.py L3 precision"
    "python3 mpam_main.py task"
    "python3 mpam_main.py cpu"
    "python3 mpam_main.py sub_mon"

    "python3 mpam_coupling.py"
    "python3 mpam_coupling_limits.py"
)
