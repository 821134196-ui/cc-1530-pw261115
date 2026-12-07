#!/usr/bin/env python3
"""本地故障对账器命令行入口。

用法:
    python3 reconcile.py examples/bank-timeout-retry/logs
    python3 reconcile.py logs/gw.log logs/order.log logs/pay.log --req REQ-7781
    python3 reconcile.py ./logs --format json --out report.json
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许从任意 cwd 直接调用脚本：把脚本所在目录加入 sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from recon.analyze import build_report  # noqa: E402
from recon.report import render_json, render_text  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="reconcile.py",
        description="本地故障对账器：用真实发送/接收记录重建三服务请求的因果顺序，"
        "标出原始日志证据，并把无法推断的位置保留为未知。",
    )
    p.add_argument("paths", nargs="+", help="日志文件或目录（目录递归收集 .log/.txt/.jsonl）")
    p.add_argument("--req", help="只分析指定 REQ 标识（默认分析全部请求）")
    p.add_argument("--format", choices=["text", "json"], default="text", help="输出格式（默认 text）")
    p.add_argument("--out", help="把报告写入文件而不是标准输出")
    p.add_argument("--no-raw", action="store_true", help="文本报告中不逐行打印原始日志行（仍保留定位）")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = build_report(args.paths, req_filter=args.req)
    except KeyError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        output = render_json(report) + "\n"
    else:
        output = render_text(report, show_raw=not args.no_raw) + "\n"

    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
        print(f"报告已写入 {args.out}", file=sys.stderr)
    else:
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
