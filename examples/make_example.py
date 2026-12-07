#!/usr/bin/env python3
"""生成“银行超时触发重试 + pay 日志整段缺失”的确定性回放示例。

场景（真实因果时间 T 为相对基准的秒数）：

    客户端 -> gw(网关, 时钟准) -> order(订单, 时钟快 +4s) -> pay(支付, 时钟慢 -6s)

REQ-7781 有两次尝试：
  attempt=1：请求走通三服务；pay 调下游银行网关超时（BANK_TIMEOUT），
             错误响应逐跳回传，gw 记录失败并调度重试；
             —— pay 侧 attempt=1 的 OUTCOME 与 SEND R-7781-12 两行属于
                一整段缺失日志（生成器只把它们写进 truth.json，不写入 logs/）。
  attempt=2：同一 REQ、新 ATTEMPT，全链成功，重试恢复。

另含一个无关请求 REQ-NOISE-9，用于验证工具按 REQ 分组、不被其他流量干扰。

所有时间戳 = 基准时间 + 真实 T + 该服务时钟偏移，因此直接按字符串/数值排序
会跨时钟域排反因果（见 check_example.py 的断言）。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE = datetime(2026, 12, 8, 10, 0, 0)
CLOCK_OFFSET_SECONDS = {"gw": 0.0, "order": 4.0, "pay": -6.0}

REQUEST_MAIN = "REQ-7781"
REQUEST_NOISE = "REQ-NOISE-9"

# 每条事件: (真实时间 T 秒, 服务, REQ, ATTEMPT, EVENT, 字段, 是否缺失)
# 字段键: to/frm/msg/status/err/note
EVENTS: list[dict[str, Any]] = [
    # ---- REQ-7781 attempt 1：正常下发 ----
    {"t": 1.000, "svc": "gw", "req": REQUEST_MAIN, "att": 1, "ev": "SEND",
     "to": "order", "msg": "M-7781-11"},
    {"t": 1.080, "svc": "order", "req": REQUEST_MAIN, "att": 1, "ev": "RECV",
     "frm": "gw", "msg": "M-7781-11"},
    {"t": 1.120, "svc": "order", "req": REQUEST_MAIN, "att": 1, "ev": "SEND",
     "to": "pay", "msg": "M-7781-12"},
    {"t": 1.200, "svc": "pay", "req": REQUEST_MAIN, "att": 1, "ev": "RECV",
     "frm": "order", "msg": "M-7781-12"},
    # ---- 以下两行属于“完全缺失的一段 pay 日志” ----
    {"t": 3.400, "svc": "pay", "req": REQUEST_MAIN, "att": 1, "ev": "OUTCOME",
     "status": "error", "err": "BANK_TIMEOUT",
     "note": "downstream-bank-gateway-read-timeout", "missing": True},
    {"t": 3.450, "svc": "pay", "req": REQUEST_MAIN, "att": 1, "ev": "SEND",
     "to": "order", "msg": "R-7781-12", "status": "error", "err": "BANK_TIMEOUT",
     "missing": True},
    # ---- 错误响应沿原路逐跳回传（这些行都在） ----
    {"t": 3.520, "svc": "order", "req": REQUEST_MAIN, "att": 1, "ev": "RECV",
     "frm": "pay", "msg": "R-7781-12", "status": "error", "err": "BANK_TIMEOUT"},
    {"t": 3.560, "svc": "order", "req": REQUEST_MAIN, "att": 1, "ev": "OUTCOME",
     "status": "error", "err": "BANK_TIMEOUT", "note": "upstream-pay-returned-error"},
    {"t": 3.600, "svc": "order", "req": REQUEST_MAIN, "att": 1, "ev": "SEND",
     "to": "gw", "msg": "R-7781-11", "status": "error", "err": "BANK_TIMEOUT"},
    {"t": 3.680, "svc": "gw", "req": REQUEST_MAIN, "att": 1, "ev": "RECV",
     "frm": "order", "msg": "R-7781-11", "status": "error", "err": "BANK_TIMEOUT"},
    {"t": 3.700, "svc": "gw", "req": REQUEST_MAIN, "att": 1, "ev": "OUTCOME",
     "status": "error", "err": "BANK_TIMEOUT", "note": "attempt1-failed-retry-scheduled"},
    # ---- attempt 2：同一 REQ，新 ATTEMPT，成功 ----
    {"t": 6.000, "svc": "gw", "req": REQUEST_MAIN, "att": 2, "ev": "SEND",
     "to": "order", "msg": "M-7781-21"},
    {"t": 6.080, "svc": "order", "req": REQUEST_MAIN, "att": 2, "ev": "RECV",
     "frm": "gw", "msg": "M-7781-21"},
    {"t": 6.120, "svc": "order", "req": REQUEST_MAIN, "att": 2, "ev": "SEND",
     "to": "pay", "msg": "M-7781-22"},
    {"t": 6.200, "svc": "pay", "req": REQUEST_MAIN, "att": 2, "ev": "RECV",
     "frm": "order", "msg": "M-7781-22"},
    {"t": 6.500, "svc": "pay", "req": REQUEST_MAIN, "att": 2, "ev": "OUTCOME",
     "status": "ok", "note": "bank-gateway-recovered"},
    {"t": 6.550, "svc": "pay", "req": REQUEST_MAIN, "att": 2, "ev": "SEND",
     "to": "order", "msg": "R-7781-22", "status": "ok"},
    {"t": 6.620, "svc": "order", "req": REQUEST_MAIN, "att": 2, "ev": "RECV",
     "frm": "pay", "msg": "R-7781-22", "status": "ok"},
    {"t": 6.660, "svc": "order", "req": REQUEST_MAIN, "att": 2, "ev": "OUTCOME",
     "status": "ok"},
    {"t": 6.700, "svc": "order", "req": REQUEST_MAIN, "att": 2, "ev": "SEND",
     "to": "gw", "msg": "R-7781-21", "status": "ok"},
    {"t": 6.780, "svc": "gw", "req": REQUEST_MAIN, "att": 2, "ev": "RECV",
     "frm": "order", "msg": "R-7781-21", "status": "ok"},
    {"t": 6.800, "svc": "gw", "req": REQUEST_MAIN, "att": 2, "ev": "OUTCOME",
     "status": "ok"},
    # ---- 无关流量：REQ-NOISE-9 一次成功 ----
    {"t": 20.000, "svc": "gw", "req": REQUEST_NOISE, "att": 1, "ev": "SEND",
     "to": "order", "msg": "M-NOISE-11"},
    {"t": 20.080, "svc": "order", "req": REQUEST_NOISE, "att": 1, "ev": "RECV",
     "frm": "gw", "msg": "M-NOISE-11"},
    {"t": 20.120, "svc": "order", "req": REQUEST_NOISE, "att": 1, "ev": "SEND",
     "to": "pay", "msg": "M-NOISE-12"},
    {"t": 20.200, "svc": "pay", "req": REQUEST_NOISE, "att": 1, "ev": "RECV",
     "frm": "order", "msg": "M-NOISE-12"},
    {"t": 20.400, "svc": "pay", "req": REQUEST_NOISE, "att": 1, "ev": "OUTCOME",
     "status": "ok", "note": "all-good"},
    {"t": 20.450, "svc": "pay", "req": REQUEST_NOISE, "att": 1, "ev": "SEND",
     "to": "order", "msg": "R-NOISE-12", "status": "ok"},
    {"t": 20.520, "svc": "order", "req": REQUEST_NOISE, "att": 1, "ev": "RECV",
     "frm": "pay", "msg": "R-NOISE-12", "status": "ok"},
    {"t": 20.560, "svc": "order", "req": REQUEST_NOISE, "att": 1, "ev": "OUTCOME",
     "status": "ok"},
    {"t": 20.600, "svc": "order", "req": REQUEST_NOISE, "att": 1, "ev": "SEND",
     "to": "gw", "msg": "R-NOISE-11", "status": "ok"},
    {"t": 20.680, "svc": "gw", "req": REQUEST_NOISE, "att": 1, "ev": "RECV",
     "frm": "order", "msg": "R-NOISE-11", "status": "ok"},
    {"t": 20.700, "svc": "gw", "req": REQUEST_NOISE, "att": 1, "ev": "OUTCOME",
     "status": "ok"},
]


def logged_timestamp(true_t: float, svc: str) -> str:
    dt = BASE + timedelta(seconds=true_t + CLOCK_OFFSET_SECONDS[svc])
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}"


def format_line(ev: dict[str, Any], ts_text: str) -> str:
    parts = [
        ts_text,
        ev["svc"],
        f"REQ={ev['req']}",
        f"ATTEMPT={ev['att']}",
        f"EVENT={ev['ev']}",
    ]
    if ev.get("to"):
        parts.append(f"TO={ev['to']}")
    if ev.get("frm"):
        parts.append(f"FROM={ev['frm']}")
    if ev.get("msg"):
        parts.append(f"MSG={ev['msg']}")
    if ev.get("status"):
        parts.append(f"STATUS={ev['status']}")
    if ev.get("err"):
        parts.append(f"ERR={ev['err']}")
    if ev.get("note"):
        parts.append(f"NOTE={ev['note']}")
    return " ".join(parts)


def generate_example(scenario_dir: Path) -> dict[str, Any]:
    """在 scenario_dir 下生成 logs/<svc>.log 与 truth.json，返回 truth 对象。"""
    logs_dir = scenario_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    buffers: dict[str, list[str]] = {svc: [] for svc in CLOCK_OFFSET_SECONDS}
    line_no: dict[str, int] = {svc: 0 for svc in CLOCK_OFFSET_SECONDS}
    truth_events: list[dict[str, Any]] = []

    for index, ev in enumerate(EVENTS, start=1):
        ts_text = logged_timestamp(ev["t"], ev["svc"])
        missing = bool(ev.get("missing"))
        file_label = f"logs/{ev['svc']}.log"
        loc = None
        if not missing:
            line_no[ev["svc"]] += 1
            loc = f"{file_label}:{line_no[ev['svc']]}"
            buffers[ev["svc"]].append(format_line(ev, ts_text))
        truth_events.append({
            "index": index,
            "true_t_seconds": ev["t"],
            "svc": ev["svc"],
            "clock_offset_seconds": CLOCK_OFFSET_SECONDS[ev["svc"]],
            "logged_ts": ts_text,
            "req": ev["req"],
            "attempt": ev["att"],
            "event": ev["ev"],
            "msg": ev.get("msg"),
            "status": ev.get("status"),
            "err": ev.get("err"),
            "note": ev.get("note"),
            "written_to_logs": not missing,
            "loc": loc,
            "missing_reason": "示例设定：pay 服务该时间窗日志段完全缺失" if missing else None,
        })

    for svc, lines in buffers.items():
        (logs_dir / f"{svc}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    truth = {
        "scenario": "bank-timeout-retry",
        "title": "银行网关超时引发重试；order/pay 时钟偏移；pay 一段日志整段缺失",
        "base_time": BASE.isoformat(),
        "clock_offsets_seconds": CLOCK_OFFSET_SECONDS,
        "services": list(CLOCK_OFFSET_SECONDS),
        "main_request": REQUEST_MAIN,
        "noise_request": REQUEST_NOISE,
        "missing_segment": {
            "service": "pay",
            "events": [e for e in truth_events if not e["written_to_logs"]],
            "bounding_surviving_locs": ["logs/pay.log:1", "logs/pay.log:2"],
        },
        "expected": {
            "naive_inversion_msgs": ["M-7781-12", "R-7781-11", "M-7781-22", "R-7781-21"],
            "naive_first_loc": "logs/pay.log:1",
            "naive_first_error_loc": "logs/gw.log:2",
            "reconstructed_gap_after_loc": "logs/pay.log:1",
            "reconstructed_gap_before_loc": "logs/order.log:3",
            "root_error_code": "BANK_TIMEOUT",
            "fault_direction": "pay->bank-downstream",
            "retry_final_status": "ok",
        },
        "events": truth_events,
    }
    (scenario_dir / "truth.json").write_text(
        json.dumps(truth, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return truth


def main() -> int:
    scenario_dir = Path(__file__).resolve().parent / "bank-timeout-retry"
    truth = generate_example(scenario_dir)
    print(f"已生成示例到 {scenario_dir}")
    for svc in truth["services"]:
        path = scenario_dir / "logs" / f"{svc}.log"
        print(f"  {path.relative_to(scenario_dir.parent.parent)}  ({len(path.read_text().splitlines())} 行)")
    print(f"  {scenario_dir / 'truth.json'}")
    print(f"缺失段事件 {len(truth['missing_segment']['events'])} 条（仅记录在 truth.json，不写入日志）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
