"""人类可读文本报告渲染（JSON 由 analyze 直接序列化）。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .analyze import SEVERITY_LABEL

LOC_TOKEN_RE = re.compile(r"[A-Za-z0-9_./\-]+?\.(?:log|txt|jsonl):\d+")

RULE_LABEL = {
    "message-pair": "发送/接收配对",
    "local-order": "同机顺序",
    "attempt-order": "尝试编号顺序",
    "gap-bind": "缺口边界",
    "inferred-local": "语义推断边界",
}

SEV_MARK = {
    "ok": "✅",
    "info": "ℹ️",
    "warn": "⚠️",
    "fault": "🔎",
    "unknown": "❓",
}


def _hr(char: str = "=", width: int = 78) -> str:
    return char * width


def _common_log_root(report: dict[str, Any]) -> str:
    """所有输入日志文件的公共目录前缀（用于文本报告里的短定位标签）。"""
    try:
        parents = [str(Path(f["label"]).parent) for f in report.get("inputs", [])]
        if not parents:
            return ""
        common = os.path.commonpath(parents)
        return "" if common == "." else common
    except ValueError:
        return ""


def short_loc(loc: str, root: str) -> str:
    """把 ``dir/sub/foo.log:12`` 缩成相对公共根的 ``sub/foo.log:12``。"""
    if not root or not isinstance(loc, str) or ":" not in loc:
        return loc
    path, _, lineno = loc.rpartition(":")
    if path == root:
        return f"{Path(path).name}:{lineno}"
    if path.startswith(root + os.sep):
        return f"{os.path.relpath(path, root)}:{lineno}"
    return loc


def shorten_text(text: str, root: str) -> str:
    """缩短散文中内嵌的 ``path/file.log:12`` 定位标记。"""
    if not root or not text:
        return text
    return LOC_TOKEN_RE.sub(lambda m: short_loc(m.group(0), root), text)


def _fmt_record_head(node: dict[str, Any], step: int) -> str:
    svc = node.get("svc") or "?"
    event = node.get("event") or "?"
    att = node.get("attempt")
    att_s = f"attempt={att} " if att is not None else ""
    if event == "SEND":
        direction = f"{svc} → {node.get('to') or '?'}"
    elif event == "RECV":
        direction = f"{svc} ← {node.get('frm') or '?'}"
    else:
        direction = f"{svc} {event}"
    extras = []
    if node.get("msg"):
        extras.append(f"MSG={node['msg']}")
    if node.get("status"):
        extras.append(f"STATUS={node['status']}")
    if node.get("err"):
        extras.append(f"ERR={node['err']}")
    return (
        f"  [{step:02d}] 层{node['level']:02d}  {direction:<22} {att_s}"
        f"{' '.join(extras)}"
    )


def render_text(report: dict[str, Any], show_raw: bool = True) -> str:
    root = _common_log_root(report)

    def L(loc: str) -> str:
        return short_loc(loc, root)

    out: list[str] = []
    out.append(_hr("="))
    out.append("本地故障对账器 · 跨服务日志因果重建（不跨时钟域比较时间戳）")
    out.append(_hr("="))
    out.append("输入日志:")
    for f in report["inputs"]:
        out.append(f"  - {f['label']}  ({f['line_count']} 行)")
    if root:
        out.append("（下文证据行使用相对公共日志目录的短定位，例如 gw.log:1；完整路径见上方输入清单与 JSON 输出）")
    out.append(
        f"解析有效记录 {report['parsed_records']} 条；跳过/缺 REQ 行 {report['skipped_lines']} 条；"
        f"请求 {len(report['requests'])} 个。"
    )
    for w in report.get("warnings", []):
        out.append(f"  [warn] {w}")

    for req in report["requests"]:
        out.append("")
        out.append(_hr("#"))
        out.append(
            f"请求 {req['req']}   观测记录 {req['record_count']} 条 · "
            f"未知缺口 {req['gap_count']} 个 · 因果层 {len({n['level'] for n in req['timeline']})} 层"
        )
        if req.get("cycle"):
            out.append(f"  [严重] 因果图出现环，节点: {req['cycle']}")
        out.append(_hr("#"))

        # ---- 一、重建时间线（含原始行证据） ----
        out.append("")
        out.append("一、因果重建时间线（编号即重建先后；❓=推不出来的未知位置）")
        out.append("-" * 78)
        step = 0
        for node in req["timeline"]:
            if node["kind"] == "record":
                step += 1
                out.append(_fmt_record_head(node, step))
                out.append(f"        本机时间戳: {node.get('ts_text')}")
                out.append(f"        支持行定位: {L(node['loc'])}")
                if show_raw:
                    out.append(f"        原始日志行: {node['raw']}")
            else:
                out.append("")
                out.append(f"  ❓ 层{node['level']:02d}  {shorten_text(node['title'], root)}")
                out.append(f"        {shorten_text(node['detail'], root)}")
                out.append(f"        缺口消息: {node.get('msg')}；推断所在服务: {node.get('inferred_svc') or '未知'}")
            out.append("")

        if req["ambiguous_groups"]:
            out.append("  ⚠ 以下节点落在同一因果层，彼此之间没有发送/接收或同机顺序约束，")
            out.append("    其先后无法从日志推出，保持未知（不做强行排序）:")
            for group in req["ambiguous_groups"]:
                for n in group:
                    if n["kind"] == "record":
                        out.append(f"      · {L(n['loc'])}  {n.get('svc')} {n.get('event')} {n.get('msg') or ''}")
                out.append("")

        # ---- 二、因果约束与证据 ----
        out.append("二、支撑重建结果的因果约束（每条边都可回到原始日志行）")
        out.append("-" * 78)
        for e in req["edges"]:
            locs = "  ⇄  ".join(L(x) for x in e["evidence_locs"])
            out.append(f"  [{RULE_LABEL.get(e['kind'], e['kind'])}] {shorten_text(e['detail'], root)}")
            out.append(f"        证据行: {locs}")
        out.append("")

        # ---- 三、对账结论 ----
        out.append("三、故障对账结论")
        out.append("-" * 78)
        for f in req["findings"]:
            mark = SEV_MARK.get(f["severity"], "·")
            out.append(f"  {mark} [{SEVERITY_LABEL.get(f['severity'], f['severity'])}] {shorten_text(f['title'], root)}")
            for para in f["detail"].split("；"):
                para = para.strip()
                if para:
                    out.append(f"      {shorten_text(para, root)}")
            if f.get("evidence"):
                out.append(f"      支撑原始行: {', '.join(L(x) for x in f['evidence'])}")
            out.append("")

        # ---- 四、naive 本机时间排序对照 ----
        out.append("四、错误基线对照：把所有记录直接按各自本机时间戳排序")
        out.append("-" * 78)
        out.append("  排名 | 定位                 | 本机时间戳              | 服务   | 事件     | 尝试 | 消息/状态")
        for row in req["naive"]["order"]:
            tag = L(row["loc"])
            extra = row.get("msg") or ""
            if row.get("status"):
                extra = f"{extra} {row['status']}".strip()
            att = row.get("attempt")
            out.append(
                f"  {row['rank']:>3} | {tag:<20} | {str(row.get('ts_text')):<23} "
                f"| {(row.get('svc') or '?'):<6} | {(row.get('event') or '?'):<8} "
                f"| {str(att if att is not None else '-'):<4} | {extra}"
            )
        out.append("")
        invs = req["naive"]["inversions"]
        if invs:
            out.append(f"  ✗ 该排序检测到 {len(invs)} 处“接收排在发送之前”的因果倒置:")
            for inv in invs:
                out.append(
                    f"    - MSG={inv['msg']}  接收 {L(inv['recv_loc'])} "
                    f"(ts={inv['recv_ts_text']}, 排名 {inv['recv_rank']}) "
                    f"排在 发送 {L(inv['send_loc'])} (ts={inv['send_ts_text']}, 排名 {inv['send_rank']}) 之前"
                )
        else:
            out.append("  （未检测到配对倒置）")
        story = req["naive"].get("wrong_story")
        if story:
            out.append("")
            out.append("  按本机时间排序会得出的错误叙述:")
            out.append(f"    {shorten_text(story['summary'], root)}")
            if story["later_causal_ancestors"]:
                sample = ", ".join(
                    f"{L(a['loc'])}({a['rank']})"
                    for a in story["later_causal_ancestors"][:5]
                )
                out.append(f"    被排到错误位置的真实上游包括: {sample}")
        out.append("")
        out.append(_hr("="))
        out.append("方法说明: 跨服务先后只承认 MSG 发送/接收配对与尝试编号；")
        out.append("          时间戳仅在同一服务时钟域内用于排序；缺失段一律标 UNKNOWN。")
        out.append(_hr("="))

    return "\n".join(out)


def render_json(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)
