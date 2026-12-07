#!/usr/bin/env bash
# 一键回放 bank-timeout-retry 示例：
#   1) 确定性生成三服务日志（含时钟偏移与整段缺失）
#   2) 运行对账器，输出带原始行证据的中文报告并保存
#   3) 对照 truth.json 自动校验重建结果
#   4) 运行单元测试
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PY="${PYTHON:-python3}"

cd "$ROOT"

echo "=========================================================="
echo " 本地故障对账器 · 示例回放：bank-timeout-retry"
echo "=========================================================="

echo
echo "== 1/4 生成确定性示例日志 =="
"$PY" -I "$ROOT/examples/make_example.py"

echo
echo "== 2/4 运行对账器（REQ-7781 文本报告，保存到 report-REQ-7781.txt） =="
"$PY" -I "$ROOT/reconcile.py" "$HERE/logs" --req REQ-7781 \
  | tee "$HERE/report-REQ-7781.txt"

echo
echo "== 3/4 对照 truth.json 校验 =="
"$PY" -I "$HERE/check_example.py"

echo
echo "== 4/4 单元测试 =="
"$PY" -I -m unittest discover -s "$ROOT/tests" -v

echo
echo "全部回放步骤完成。"
echo "  报告文件: $HERE/report-REQ-7781.txt"
echo "  真值档案: $HERE/truth.json"
echo "  也可直接运行: python3 reconcile.py $HERE/logs --format json"
