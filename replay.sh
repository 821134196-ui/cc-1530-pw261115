#!/usr/bin/env bash
# 仓库根目录一键回放入口：转发到 bank-timeout-retry 示例的回放脚本。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$HERE/examples/bank-timeout-retry/replay.sh" "$@"
