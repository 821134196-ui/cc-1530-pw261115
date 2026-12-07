"""把图重建结果、naive 基线与对账结论组装为可序列化报告。"""

from __future__ import annotations

from typing import Any

from .graph import Reconstruction, reconstruct_request
from .model import LoadResult, Record, load_paths
from .naive import naive_order, rank_map

SEVERITY_LABEL = {
    "ok": "恢复",
    "info": "事实",
    "warn": "警告",
    "fault": "故障定位",
    "unknown": "未知",
}


def is_error_record(r: Record) -> bool:
    status = (r.status or "").strip().lower()
    if status in {"error", "fail", "failed", "failure", "timeout", "timedout", "deadline_exceeded"}:
        return True
    return bool(r.err and r.err.strip())


def _node_brief(recon: Reconstruction, uid: str) -> dict[str, Any]:
    rec = recon.by_uid.get(uid)
    if rec is not None:
        return {
            "kind": "record",
            "uid": rec.uid,
            "loc": rec.loc,
            "source": rec.source,
            "lineno": rec.lineno,
            "ts": rec.ts,
            "ts_text": rec.ts_text,
            "svc": rec.svc,
            "req": rec.req,
            "attempt": rec.attempt,
            "event": rec.event,
            "frm": rec.frm,
            "to": rec.to,
            "msg": rec.msg,
            "status": rec.status,
            "err": rec.err,
            "raw": rec.raw,
        }
    gap = recon.gaps.get(uid)
    if gap is not None:
        return {
            "kind": "unknown_gap",
            "uid": gap.uid,
            "gap_kind": gap.gap_kind,
            "msg": gap.msg,
            "inferred_svc": gap.inferred_svc,
            "anchor_uid": gap.anchor_uid,
            "title": gap.title,
            "detail": gap.detail,
        }
    return {"kind": "unknown_node", "uid": uid}


def _edge_json(recon: Reconstruction, e) -> dict[str, Any]:
    locs: list[str] = []
    for uid in e.evidence:
        if uid in recon.by_uid:
            locs.append(recon.by_uid[uid].loc)
        elif uid in recon.gaps:
            locs.append(recon.gaps[uid].title)
    return {
        "kind": e.kind,
        "src": e.src,
        "dst": e.dst,
        "detail": e.detail,
        "evidence_uids": e.evidence,
        "evidence_locs": locs,
    }


def _build_findings(recon: Reconstruction, naive_recs: list[Record],
                    ranks: dict[str, int], inversions: list[dict]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    order_uids = [uid for level in recon.levels for uid in level]
    by = recon.by_uid

    # 1) 重试身份：同一 REQ，不同 ATTEMPT
    attempts = sorted({r.attempt for r in recon.records if r.attempt is not None})
    if len(attempts) >= 2:
        first_send: dict[int, Record] = {}
        for r in sorted(recon.records, key=lambda x: x.load_index):
            if r.event == "SEND" and r.attempt is not None and r.attempt not in first_send:
                first_send[r.attempt] = r
        ev = [first_send[a].loc for a in sorted(first_send)]
        findings.append({
            "severity": "info",
            "code": "retry-same-request",
            "title": f"请求标识不变，观察到 {len(attempts)} 个尝试编号：{attempts}",
            "detail": (
                "重试沿用同一个 REQ，ATTEMPT 递增；对账器按 (REQ, ATTEMPT) 区分各次尝试，"
                "没有把重试误并为新请求，也没有把不同尝试的记录混排。"
            ),
            "evidence": ev,
        })

    # 2) 时钟偏移导致的因果倒置
    if inversions:
        lines = "；".join(
            f"{inv['msg']}：接收 {inv['recv_loc']} 朴素排名 {inv['recv_rank']} "
            f"早于发送 {inv['send_loc']} 排名 {inv['send_rank']}"
            for inv in inversions
        )
        findings.append({
            "severity": "warn",
            "code": "local-clock-inversion",
            "title": f"按本机时间排序出现 {len(inversions)} 处发送/接收因果倒置",
            "detail": (
                "三台服务时钟存在偏移，跨服务直接比较时间戳会把真实的“先发送后接收”排反。"
                f"倒置明细：{lines}。因此本机时间排序不能作为先后依据。"
            ),
            "evidence": sorted({loc for inv in inversions for loc in (inv["send_loc"], inv["recv_loc"])}),
        })

    # 3) 缺失日志段（未知缺口）
    for gap in recon.gaps.values():
        anchor = by.get(gap.anchor_uid)
        after_locs: list[str] = []
        before_locs: list[str] = []
        for e in recon.edges:
            if e.dst == gap.uid and e.kind == "inferred-local" and e.src in by:
                after_locs.append(by[e.src].loc)
            if e.src == gap.uid and e.dst in by:
                before_locs.append(by[e.dst].loc)
        ev: list[str] = []
        for loc in ([anchor.loc] if anchor else []) + after_locs + before_locs:
            if loc not in ev:
                ev.append(loc)
        findings.append({
            "severity": "unknown",
            "code": "missing-log-segment",
            "title": gap.title,
            "detail": gap.detail,
            "evidence": ev,
            "gap_uid": gap.uid,
        })

    # 4) 故障链与根因方向
    err_recs = [r for r in recon.records if is_error_record(r)]
    if err_recs:
        err_chain = [by[u].loc for u in order_uids if u in by and is_error_record(by[u])]
        codes = sorted({r.err for r in err_recs if r.err})

        gap_origin = None
        for gap in recon.gaps.values():
            anchor = by.get(gap.anchor_uid)
            if gap.gap_kind == "missing-send" and anchor is not None and is_error_record(anchor):
                gap_origin = (gap, anchor)
                break

        if gap_origin is not None:
            gap, anchor = gap_origin
            pred_locs = [
                by[e.src].loc for e in recon.edges
                if e.dst == gap.uid and e.kind == "inferred-local" and e.src in by
            ]
            findings.append({
                "severity": "fault",
                "code": "fault-origin-beyond-missing-segment",
                "title": f"故障方向定位到 {gap.inferred_svc} 的下游段（错误码 {anchor.err or '见原始行'}）",
                "detail": (
                    f"order 侧接收行 {anchor.loc} 记录了来自 {anchor.frm} 的错误响应"
                    f"（STATUS={anchor.status}，ERR={anchor.err or '未标注'}）；"
                    f"该响应的发送行位于缺失日志段中。沿完整回传链"
                    f"（{' → '.join(err_chain)}）可确定错误逐跳回传到网关并触发重试，"
                    f"故障方向在 {gap.inferred_svc} → 其下游，而不是网关本地。"
                    f"但 {gap.inferred_svc} 内部的失败点（如下游超时）缺少原始日志，"
                    f"只能保留为未知，不能把生成器/推测中的超时行当作证据。"
                ),
                "evidence": err_chain + pred_locs,
            })
        else:
            first_err_uid = next(u for u in order_uids if u in by and is_error_record(by[u]))
            first_err = by[first_err_uid]
            findings.append({
                "severity": "fault",
                "code": "fault-localized-to-service",
                "title": f"错误最早出现在 {first_err.svc}（{first_err.loc}）",
                "detail": (
                    f"在因果重建顺序中，第一条错误记录是 {first_err.svc} 的 "
                    f"{first_err.event}（{first_err.loc}，ERR={first_err.err or '未标注'}）；"
                    f"没有悬空缺口打断链路，故障可定位到该服务处理段。"
                ),
                "evidence": err_chain,
            })

    # 5) 末次尝试结果（恢复/仍失败）
    outcomes = [by[u] for u in order_uids if u in by and by[u].event == "OUTCOME"]
    if outcomes:
        last = outcomes[-1]
        if (last.status or "").lower() == "ok" and not last.err:
            findings.append({
                "severity": "ok",
                "code": "retry-recovered",
                "title": f"attempt={last.attempt} 最终成功（{last.loc}）",
                "detail": (
                    "重建时间线末端为成功 OUTCOME，且成功响应沿反向配对逐跳回到网关；"
                    "结合前一次尝试的错误链，现象与“下游瞬时故障、重试后恢复”一致。"
                ),
                "evidence": [last.loc] + [
                    by[u].loc for u in order_uids
                    if u in by and by[u].event in {"SEND", "RECV"}
                    and by[u].attempt == last.attempt and (by[u].status or "").lower() == "ok"
                ][-4:],
            })
        else:
            findings.append({
                "severity": "warn",
                "code": "final-attempt-failed",
                "title": f"末次尝试仍未成功（{last.loc}）",
                "detail": f"最后一条 OUTCOME 状态为 {last.status}（ERR={last.err or '未标注'}）。",
                "evidence": [last.loc],
            })

    # 6) naive 排序会得出的错误归因（用图可达性给出客观矛盾）
    if naive_recs:
        first_err = next((r for r in naive_recs if is_error_record(r)), None)
        if first_err is not None:
            later_ancestors: list[Record] = []
            for r in recon.records:
                if ranks[r.uid] > ranks[first_err.uid] and recon.reaches(r.uid, first_err.uid):
                    later_ancestors.append(r)
            later_ancestors.sort(key=lambda r: ranks[r.uid])
            story = {
                "first_error_loc": first_err.loc,
                "first_error_svc": first_err.svc,
                "first_error_ts_text": first_err.ts_text,
                "first_error_rank": ranks[first_err.uid],
                "later_causal_ancestors": [
                    {"loc": r.loc, "rank": ranks[r.uid], "event": r.event,
                     "svc": r.svc, "ts_text": r.ts_text}
                    for r in later_ancestors
                ],
                "summary": (
                    f"朴素时间排序中，最早的错误记录是 {first_err.svc} 服务在 {first_err.loc} "
                    f"记下的 {first_err.event}（本机时间 {first_err.ts_text}，总排名 {ranks[first_err.uid]}）；"
                    f"但它的真实因果上游有 {len(later_ancestors)} 条记录在同一排序里反而更晚，"
                    f"例如 {later_ancestors[0].loc if later_ancestors else '—'}。"
                    f"若仅凭时间线叙述，会把故障错判在最早出现错误时间戳的 "
                    f"{first_err.svc} 本地；这是时钟偏移制造的假象。"
                ),
            }
        else:
            story = None
    else:
        story = None

    return findings, story


def analyze_request(req: str, all_records: list[Record]) -> dict[str, Any]:
    recon = reconstruct_request(req, all_records)
    recs = [r for r in all_records if r.req == req]
    ordered = naive_order(recs)
    ranks = rank_map(ordered)

    inversions: list[dict[str, Any]] = []
    for e in recon.edges:
        if e.kind != "message-pair":
            continue
        s_uid, d_uid = e.src, e.dst
        if s_uid not in ranks or d_uid not in ranks:
            continue
        if ranks[s_uid] > ranks[d_uid]:
            s = recon.by_uid[s_uid]
            d = recon.by_uid[d_uid]
            inversions.append({
                "msg": s.msg,
                "send_loc": s.loc,
                "recv_loc": d.loc,
                "send_rank": ranks[s_uid],
                "recv_rank": ranks[d_uid],
                "send_ts_text": s.ts_text,
                "recv_ts_text": d.ts_text,
            })
    inversions.sort(key=lambda x: x["recv_rank"])

    findings, naive_story = _build_findings(recon, ordered, ranks, inversions)

    timeline: list[dict[str, Any]] = []
    for level_index, group in enumerate(recon.levels):
        for uid in group:
            entry = _node_brief(recon, uid)
            entry["level"] = level_index + 1
            timeline.append(entry)

    naive_order_json = [
        {
            "rank": i + 1,
            "uid": r.uid,
            "loc": r.loc,
            "source": r.source,
            "lineno": r.lineno,
            "ts": r.ts,
            "ts_text": r.ts_text,
            "svc": r.svc,
            "req": r.req,
            "attempt": r.attempt,
            "event": r.event,
            "frm": r.frm,
            "to": r.to,
            "msg": r.msg,
            "status": r.status,
            "err": r.err,
            "raw": r.raw,
        }
        for i, r in enumerate(ordered)
    ]

    return {
        "req": req,
        "record_count": len(recs),
        "gap_count": len(recon.gaps),
        "cycle": recon.cycle,
        "timeline": timeline,
        "ambiguous_groups": [
            [_node_brief(recon, uid) for uid in group]
            for group in recon.ambiguous_groups
        ],
        "edges": [_edge_json(recon, e) for e in recon.edges],
        "naive": {
            "order": naive_order_json,
            "inversions": inversions,
            "wrong_story": naive_story,
        },
        "findings": findings,
    }


def build_report(paths: list[str], req_filter: str | None = None) -> dict[str, Any]:
    loaded: LoadResult = load_paths(paths)
    req_ids = sorted({r.req for r in loaded.records if r.req})
    if req_filter is not None:
        if req_filter not in req_ids:
            raise KeyError(f"未找到请求标识 {req_filter!r}；可用：{req_ids}")
        req_ids = [req_filter]

    return {
        "tool": "local-fault-reconciler",
        "version": "1.0.0",
        "inputs": [
            {"label": f.label, "path": f.path, "line_count": f.line_count}
            for f in loaded.files
        ],
        "parsed_records": len(loaded.records),
        "skipped_lines": loaded.skipped,
        "warnings": loaded.warnings,
        "requests": [analyze_request(q, loaded.records) for q in req_ids],
    }
