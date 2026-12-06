#!/usr/bin/env bash
# 本地自测脚本：跑 pytest（需已安装 flask/pytest/pyyaml）。
# 用法：PYTHON=/tmp/fvenv/bin/python scripts/selftest.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON_BIN="${PYTHON:-python3}"
echo "== Python: $($PYTHON_BIN --version) =="
$PYTHON_BIN -m pytest tests -q
echo "== 单元/接口测试全部通过 =="
