#!/usr/bin/env python3
"""示例自检：重新生成确定性日志，运行对账器（JSON + 文本），并对照 truth.json
断言重建顺序、未知缺口位置、naive 倒置与错误归因全部符合设计预期。

用法: python3 examples/bank-timeout-retry/check_example.py
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXAMPLES_DIR = HERE.parent
ROOT = EXAMPLES_DIR.parent
LOGS_DIR = HERE / "logs"


def load_generator():
    spec = importlib.util.spec_from_file_location("make_example", EXAMPLES_DIR / "make_example.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def run_reconcile(*extra: str, fmt: str = "json") -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-I", str(ROOT / "reconcile.py"), str(LOGS_DIR),
           "--format", fmt, *extra]
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)


def norm_loc(loc: str) -> str:
    """把任意前缀的定位归一为 ``logs/<svc>.log:<line>``。"""
    marker = "/logs/"
    idx = loc.find(marker)
    return loc[idx + 1:] if idx >= 0 else loc


class Checks:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.passed = 0

    def ok(self, condition: bool, name: str, detail: str = "") -> None:
        if condition:
            self.passed += 1
            print(f"  ✓ {name}")
        else:
            self.failures.append(f"{name} {detail}")
            print(f"  ✗ {name}  {detail}")

    def finish(self) -> int:
        print(f"\n通过 {self.passed} 项检查；失败 {len(self.failures)} 项。")
        for f in self.failures:
            print(f"  FAIL: {f}")
        return 1 if self.failures else 0


def main() -> int:
    chk = Checks()
    gen = load_generator()
    truth = gen.generate_example(HERE)
    expected = truth["expected"]
    main_req = truth["main_request"]

    print("== 1. JSON 报告（--req %s） ==" % main_req)
    proc = run_reconcile("--req", main_req)
    chk.ok(proc.returncode == 0, "reconcile 退出码为 0", proc.stderr[-500:])
    if proc.returncode != 0:
        print(proc.stdout[-2000:])
        return chk.finish()
    report = json.loads(proc.stdout)
    chk.ok(len(report["requests"]) == 1, "过滤后只有 1 个请求")
    q = report["requests"][0]

    # 观测记录的重建顺序必须与真实脚本中“已写入日志”的事件顺序一致
    record_locs = [norm_loc(n["loc"]) for n in q["timeline"] if n["kind"] == "record"]
    expected_locs = [
        e["loc"] for e in truth["events"]
        if e["req"] == main_req and e["written_to_logs"]
    ]
    chk.ok(record_locs == expected_locs,
           "重建时间线中 20 条观测行的顺序与真实因果顺序逐行一致",
           f"\n    got={record_locs}\n    exp={expected_locs}")

    # 未知缺口：恰好 1 个，位于 pay.log:1 与 order.log:3 之间，推断服务 pay
    gaps = [n for n in q["timeline"] if n["kind"] == "unknown_gap"]
    chk.ok(len(gaps) == 1, "恰好 1 个 UNKNOWN 缺口", f"gaps={[g['uid'] for g in gaps]}")
    if gaps:
        g = gaps[0]
        chk.ok(g["msg"] == "R-7781-12" and g["inferred_svc"] == "pay",
               "缺口对应缺失的 pay→order 响应 R-7781-12", f"gap={g}")
        seq = []
        for n in q["timeline"]:
            seq.append(norm_loc(n["loc"]) if n["kind"] == "record" else f"<GAP:{n['msg']}>")
        i_after = seq.index(expected["reconstructed_gap_after_loc"])
        i_before = seq.index(expected["reconstructed_gap_before_loc"])
        gap_idx = seq.index("<GAP:R-7781-12>")
        chk.ok(i_after < gap_idx < i_before,
               "UNKNOWN 缺口夹在 pay.log:1 与 order.log:3 之间（位置可定、内容未知）",
               f"seq={seq}")

    chk.ok(q["cycle"] is None and not q["ambiguous_groups"],
           "因果图无环、无未决并列层")

    # naive 基线：倒置集合、首行、最早错误
    inv_msgs = {i["msg"] for i in q["naive"]["inversions"]}
    chk.ok(inv_msgs == set(expected["naive_inversion_msgs"]),
           "naive 时间排序检出 4 处预期因果倒置", f"got={sorted(inv_msgs)}")
    chk.ok(norm_loc(q["naive"]["order"][0]["loc"]) == expected["naive_first_loc"],
           "naive 排序第一名是时钟最慢的 pay.log:1（09:59:55）",
           q["naive"]["order"][0]["loc"])
    story = q["naive"]["wrong_story"]
    chk.ok(story is not None and norm_loc(story["first_error_loc"]) == expected["naive_first_error_loc"],
           "naive 最早错误记录是 gw.log:2 —— 时间排序会把故障错判给 gw",
           str(story and story["first_error_loc"]))

    # 故障结论与证据
    codes = {f["code"]: f for f in q["findings"]}
    chk.ok("fault-origin-beyond-missing-segment" in codes, "给出跨缺失段的故障方向结论")
    fault = codes.get("fault-origin-beyond-missing-segment", {})
    chk.ok(expected["root_error_code"] in fault.get("detail", ""),
           f"故障结论引用根因错误码 {expected['root_error_code']}")
    chk.ok(any(norm_loc(e) == "logs/order.log:3" for e in fault.get("evidence", [])),
           "故障结论的证据包含 order.log:3（首个观测到 BANK_TIMEOUT 的原始行）")
    chk.ok(codes.get("retry-recovered", {}).get("severity") == "ok",
           "识别出 attempt=2 成功、重试恢复")

    print("\n== 2. 全量报告（不过滤 --req） ==")
    proc_all = run_reconcile()
    chk.ok(proc_all.returncode == 0, "全量 JSON 退出码为 0", proc_all.stderr[-500:])
    if proc_all.returncode == 0:
        all_report = json.loads(proc_all.stdout)
        req_ids = {r["req"] for r in all_report["requests"]}
        chk.ok(req_ids == {main_req, truth["noise_request"]},
               "两个请求都被独立重建（REQ 分组正确）", str(req_ids))

    print("\n== 3. 文本报告（含原始行证据与错误叙述） ==")
    proc_txt = run_reconcile("--req", main_req, fmt="text")
    chk.ok(proc_txt.returncode == 0, "文本报告退出码为 0", proc_txt.stderr[-500:])
    text = proc_txt.stdout
    for needle in ["原始日志行:", "UNKNOWN 缺口", "BANK_TIMEOUT", "gw.log:2",
                   "因果倒置", "会把故障错判在最早出现错误时间戳的 gw 本地",
                   "支撑原始行"]:
        chk.ok(needle in text, f"文本报告包含 {needle!r}")

    proc_compact = run_reconcile("--req", main_req, "--no-raw", fmt="text")
    chk.ok(proc_compact.returncode == 0 and "原始日志行:" not in proc_compact.stdout,
           "--no-raw 可关闭逐行原始日志")

    return chk.finish()


if __name__ == "__main__":
    raise SystemExit(main())
