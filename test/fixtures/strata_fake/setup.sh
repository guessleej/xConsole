#!/bin/sh
# 測試用的假 Strata 安裝程式：跟真的一樣進 terminal/ 跑 setup.py
cd "$(dirname "$0")/terminal" || exit 1
exec "${XC_FAKE_PY:-python3}" setup.py "$@"
