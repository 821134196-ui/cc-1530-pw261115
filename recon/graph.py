"""因果图重建。

排序依据（按可信度分层）：

1. ``message-pair`` —— 真实发送/接收记录按消息标识 ``MSG`` 配对。
   发送事件在物理因果上先于对应接收事件，与两端机器时钟是否偏移无关。
2. ``local-order`` —— 同一服务、同一请求的记录按*该服务自己的*本机时间/追加顺序
   排序。同一时钟域内的相对顺序可信（跨服务才不可比）。
3. ``attempt-order`` —— 重试沿用 ``REQ``，``ATTEMPT`` 单调递增；同一发送跳上
   相邻尝试的发送记录构成顺序约束（记录字段本身即证据）。
4. 日志整段缺失时，悬空的 RECV/SEND 引用生成 ``unknown_gap`` 占位节点，
   并用语义推断把缺口夹在已知边界之间；缺口内部一律保留为未知，绝不编造行。

输出是按最长路径分层的偏序：同一层的节点之间没有任何因果约束，
其先后无法从日志推出，报告会显式标记。
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from dataclasses import dataclass, field

from .model import Record


@dataclass
class Edge:
    src: str
    dst: str
    kind: str  # message-pair | local-order | attempt-order | gap-bind | inferred-local
    detail: str = ""
    evidence: list[str] = field(default_factory=list)  # 节点 uid（记录或缺口）


@dataclass
class Gap:
    uid: str
    gap_kind: str  # missing-send | missing-recv
    msg: str | None
    inferred_svc: str | None
    anchor_uid: str
    title: str
    detail: str


@dataclass
class Reconstruction:
    req: str
    records: list[Record]
    by_uid: dict[str, Record]
    edges: list[Edge]
    gaps: dict[str, Gap]
    levels: list[list[str]]  # 每层的节点 uid（层内顺序不被证据确定）
    level_of: dict[str, int]
    ambiguous_groups: list[list[str]]
    cycle: list[str] | None = None

    def node_sort_key(self, uid: str) -> tuple:
        rec = self.by_uid.get(uid)
        if rec is not None:
            return (0, rec.source, rec.lineno, rec.uid)
        gap = self.gaps.get(uid)
        if gap is not None:
            return (1, gap.uid)
        return (2, uid)

    def reaches(self, src: str, dst: str) -> bool:
        """边图上 src 是否因果先于 dst（含直接/传递）。"""
        adj: dict[str, list[str]] = defaultdict(list)
        for e in self.edges:
            adj[e.src].append(e.dst)
        seen = {src}
        stack = [src]
        while stack:
            u = stack.pop()
            if u == dst:
                return True
            for v in adj[u]:
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        return False


def reconstruct_request(req: str, all_records: list[Record]) -> Reconstruction:
    recs = [r for r in all_records if r.req == req]
    by_uid = {r.uid: r for r in recs}

    edges: list[Edge] = []
    edge_keys: set[tuple[str, str, str]] = set()
    gaps: dict[str, Gap] = {}

    def add_edge(src: str, dst: str, kind: str, detail: str, evidence: list[str]) -> None:
        key = (src, dst, kind)
        if src == dst or key in edge_keys:
            return
        edge_keys.add(key)
        edges.append(Edge(src=src, dst=dst, kind=kind, detail=detail, evidence=evidence))

    # ---- 规则 2：同一服务内、同一请求的本机顺序 -------------------------
    groups: dict[str, list[Record]] = defaultdict(list)
    for r in recs:
        groups[r.svc or f"__file__:{r.source}"].append(r)
    for svc_key, rs in groups.items():
        rs.sort(key=lambda r: (r.ts is None, r.ts if r.ts is not None else 0.0, r.load_index))
        for a, b in zip(rs, rs[1:]):
            label = a.svc or a.source
            add_edge(
                a.uid, b.uid, "local-order",
                f"同一服务 {label} 的本机时钟顺序（同一时钟域内可信）",
                [a.uid, b.uid],
            )

    # ---- 规则 1：发送/接收按 MSG 配对 -----------------------------------
    sends: dict[str, list[Record]] = defaultdict(list)
    recvs: dict[str, list[Record]] = defaultdict(list)
    for r in recs:
        if r.event == "SEND" and r.msg:
            sends[r.msg].append(r)
        elif r.event == "RECV" and r.msg:
            recvs[r.msg].append(r)

    for msg in sorted(set(sends) | set(recvs)):
        ss = sorted(sends.get(msg, []), key=lambda r: r.load_index)
        rr = sorted(recvs.get(msg, []), key=lambda r: r.load_index)
        paired = min(len(ss), len(rr))
        for i in range(paired):
            s, r = ss[i], rr[i]
            add_edge(
                s.uid, r.uid, "message-pair",
                f"消息 {msg} 的真实发送/接收配对（发送先于接收，不受时钟偏移影响）",
                [s.uid, r.uid],
            )
        # 只有接收、没有发送 -> 发送侧日志段缺失
        for anchor in rr[paired:]:
            gid = f"GAP-MISSING-SEND-{msg}-{anchor.uid}"
            gaps[gid] = Gap(
                uid=gid,
                gap_kind="missing-send",
                msg=msg,
                inferred_svc=anchor.frm,
                anchor_uid=anchor.uid,
                title=f"UNKNOWN 缺口：{anchor.frm or '未知服务'} 侧缺失 SEND 记录（MSG={msg}）",
                detail=(
                    f"接收行 {anchor.loc} 声明消息 {msg} 来自 {anchor.frm or '未知'}，"
                    f"但全部已采集日志中不存在该消息的发送行——发送所在日志段可能整段缺失。"
                    f"缺口内部的事件与先后无法从现有日志推出，保留为未知。"
                ),
            )
            add_edge(
                gid, anchor.uid, "gap-bind",
                f"缺失的发送事件 → 已观测接收 {anchor.loc}（消息因果下界）",
                [anchor.uid],
            )
            # 推断边界：发送响应的服务在同一尝试中应先收到对应请求
            if anchor.frm and anchor.attempt is not None:
                for pred in recs:
                    if (pred.svc == anchor.frm and pred.attempt == anchor.attempt
                            and pred.event == "RECV" and pred.uid != anchor.uid):
                        add_edge(
                            pred.uid, gid, "inferred-local",
                            f"推断边界：{anchor.frm} 在 attempt={anchor.attempt} 中先接收请求，"
                            f"其后才发送响应 {msg}（语义约束，非直接日志行）",
                            [pred.uid, anchor.uid],
                        )
        # 只有发送、没有接收 -> 接收侧日志段缺失
        for anchor in ss[paired:]:
            gid = f"GAP-MISSING-RECV-{msg}-{anchor.uid}"
            gaps[gid] = Gap(
                uid=gid,
                gap_kind="missing-recv",
                msg=msg,
                inferred_svc=anchor.to,
                anchor_uid=anchor.uid,
                title=f"UNKNOWN 缺口：{anchor.to or '未知服务'} 侧缺失 RECV 记录（MSG={msg}）",
                detail=(
                    f"发送行 {anchor.loc} 发往 {anchor.to or '未知'} 的消息 {msg} 没有对应接收行，"
                    f"接收侧日志段可能整段缺失；消息是否到达、对端如何处理均不可证实。"
                ),
            )
            add_edge(
                anchor.uid, gid, "gap-bind",
                f"已观测发送 {anchor.loc} → 缺失的接收事件（消息因果上界）",
                [anchor.uid],
            )
            if anchor.to and anchor.attempt is not None:
                for succ in recs:
                    if (succ.svc == anchor.to and succ.attempt == anchor.attempt
                            and succ.event == "SEND" and succ.uid != anchor.uid):
                        add_edge(
                            gid, succ.uid, "inferred-local",
                            f"推断边界：{anchor.to} 在 attempt={anchor.attempt} 中收到 {msg} 后"
                            f"才向下一跳发送（语义约束，非直接日志行）",
                            [anchor.uid, succ.uid],
                        )

    # ---- 规则 3：同一发送跳上，尝试编号的单调顺序 ------------------------
    hop_sends: dict[tuple[str | None, str | None], list[Record]] = defaultdict(list)
    for r in recs:
        if r.event == "SEND" and r.attempt is not None:
            hop_sends[(r.svc, r.to)].append(r)
    for (svc, to), rs in hop_sends.items():
        rs.sort(key=lambda r: (r.attempt or 0, r.load_index))
        for a, b in zip(rs, rs[1:]):
            if a.attempt == b.attempt:
                continue
            add_edge(
                a.uid, b.uid, "attempt-order",
                f"重试同一 REQ 但 ATTEMPT {a.attempt} → {b.attempt}：尝试编号单调，"
                f"发送方 {svc}→{to} 的两次发送构成先后约束",
                [a.uid, b.uid],
            )

    # ---- 分层（最长路径）；同层即证据不足的不可定序集合 ------------------
    nodes = set(by_uid) | set(gaps)
    adj: dict[str, list[str]] = {n: [] for n in nodes}
    indeg: dict[str, int] = {n: 0 for n in nodes}
    for e in edges:
        if e.src in nodes and e.dst in nodes:
            adj[e.src].append(e.dst)
            indeg[e.dst] += 1

    level: dict[str, int] = {n: 0 for n in nodes}
    heap: list[tuple] = []
    for n in nodes:
        if indeg[n] == 0:
            heapq.heappush(heap, (recon_sort_key(None, by_uid, gaps, n), n))
    processed = 0
    cycle: list[str] | None = None
    while heap:
        _, u = heapq.heappop(heap)
        processed += 1
        for v in adj[u]:
            if level[v] < level[u] + 1:
                level[v] = level[u] + 1
            indeg[v] -= 1
            if indeg[v] == 0:
                heapq.heappush(heap, (recon_sort_key(None, by_uid, gaps, v), v))
    if processed != len(nodes):
        cycle = sorted(n for n in nodes if indeg[n] > 0)

    max_level = max(level.values(), default=0)
    levels: list[list[str]] = []
    for lv in range(max_level + 1):
        group = [n for n in nodes if level[n] == lv]
        group.sort(key=lambda n: recon_sort_key(None, by_uid, gaps, n))
        levels.append(group)

    ambiguous = [g for g in levels if len(g) > 1]

    return Reconstruction(
        req=req,
        records=recs,
        by_uid=by_uid,
        edges=edges,
        gaps=gaps,
        levels=levels,
        level_of=level,
        ambiguous_groups=ambiguous,
        cycle=cycle,
    )


def recon_sort_key(_unused, by_uid: dict[str, Record], gaps: dict[str, Gap], uid: str) -> tuple:
    rec = by_uid.get(uid)
    if rec is not None:
        return (0, rec.source, rec.lineno, rec.uid)
    return (1, uid)
