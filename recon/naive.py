"""朴素基线：完全信任每条记录自带的本机时间戳，跨服务直接排序。

这正是本工具要对照的错误做法：三台机器时钟存在偏移时，跨时钟域比较时间戳
会把因果顺序排反。``detect_inversions`` 用真实的发送/接收配对检查这种倒置。
"""

from __future__ import annotations

from .model import Record


def naive_order(records: list[Record]) -> list[Record]:
    """按本机时间戳升序排列；无时间戳的记录排最后，同值按加载顺序。"""
    return sorted(
        records,
        key=lambda r: (
            r.ts is None,
            r.ts if r.ts is not None else 0.0,
            r.load_index,
        ),
    )


def rank_map(ordered: list[Record]) -> dict[str, int]:
    return {r.uid: i + 1 for i, r in enumerate(ordered)}
