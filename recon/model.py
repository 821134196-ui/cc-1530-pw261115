"""日志记录模型与加载器。

支持两种输入：
1. 文本日志：首列为 ISO 风格本机时间戳，第二列可为裸服务名，其余为 ``KEY=VALUE``。
   例::

       2026-12-08T10:00:01.000 gw REQ=REQ-7781 ATTEMPT=1 EVENT=SEND TO=order MSG=M1

2. JSONL：每行一个 JSON 对象，字段名兼容常见别名（ts/service/request_id/...）。

关键设计：时间戳只被解析为可比较的数值；*跨服务* 比较时间戳是 naive 基线的行为，
重建逻辑不使用跨时钟域的时间比较。
"""

from __future__ import annotations

import calendar
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

TEXT_SUFFIXES = {".log", ".txt", ".text"}
JSON_SUFFIXES = {".jsonl", ".ndjson"}

TS_KEYS = ("ts", "time", "timestamp", "@timestamp", "log_time", "localtime")
SVC_KEYS = ("svc", "service", "host", "node", "machine", "app")
REQ_KEYS = ("req", "request_id", "requestid", "request", "req_id", "trace_id", "correlation_id")
ATTEMPT_KEYS = ("attempt", "attempt_no", "attemptno", "try", "attempt_num", "retry_count")
EVENT_KEYS = ("event", "ev", "type", "event_type", "kind", "phase", "action")
FROM_KEYS = ("from", "src", "source", "sender", "from_svc", "src_svc")
TO_KEYS = ("to", "dst", "dest", "destination", "target", "to_svc", "dst_svc")
MSG_KEYS = ("msg", "message_id", "msgid", "msg_id", "message", "span_id", "link_id", "message_key")
STATUS_KEYS = ("status", "state", "result", "outcome", "res")
ERR_KEYS = ("err", "error", "error_code", "errcode", "code", "reason", "error_reason")


@dataclass
class Record:
    """一条日志记录（对应原始日志中的一行）。"""

    uid: str
    source: str  # 用于展示的来源标签（相对路径）
    path: str  # 绝对路径
    lineno: int  # 1-based 行号
    raw: str  # 原始日志行（去换行）
    ts: float | None  # 解析后的时间数值（仅在同一时钟域内可信）
    ts_text: str | None  # 原始时间戳文本
    svc: str | None
    req: str | None
    attempt: int | None
    event: str | None
    frm: str | None
    to: str | None
    msg: str | None
    status: str | None
    err: str | None
    extra: dict[str, str] = field(default_factory=dict)
    load_index: int = 0

    @property
    def loc(self) -> str:
        """可点击/可引用的定位标签 ``来源:行号``。"""
        return f"{self.source}:{self.lineno}"


@dataclass
class InputFile:
    label: str
    path: str
    line_count: int


@dataclass
class LoadResult:
    records: list[Record]
    files: list[InputFile]
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)


def parse_ts_value(value: Any) -> float | None:
    """把多种时间戳表示解析为秒级浮点；无法解析返回 None。

    朴素（无时区）ISO 时间按 UTC 折算，仅为了得到稳定的可比较数值；
    本工具的重建不依赖跨服务时间戳比较，这里主要服务于 naive 基线与同机排序。
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        # 启发式：毫秒级 epoch
        if num > 1e11:
            return num / 1000.0
        return num
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    iso = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.timestamp()
    return float(calendar.timegm(dt.utctimetuple())) + dt.microsecond / 1_000_000.0


def _coerce_attempt(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits) if digits else None


def _pick(fields: dict[str, str], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if key in fields and fields[key] != "":
            return fields[key]
    return None


def parse_text_line(
    line: str,
    source: str,
    path: str,
    lineno: int,
) -> Record | None:
    """解析一行 ``KEY=VALUE`` 文本日志；空行返回 None。"""
    raw = line.rstrip("\r\n")
    if not raw.strip():
        return None
    tokens = raw.split()

    ts_text: str | None = None
    ts_val: float | None = None
    idx = 0
    if tokens:
        ts_val = parse_ts_value(tokens[0])
        if ts_val is not None:
            ts_text = tokens[0]
            idx = 1
        elif len(tokens) >= 2:
            joined = f"{tokens[0]} {tokens[1]}"
            joined_ts = parse_ts_value(joined)
            if joined_ts is not None:
                ts_val = joined_ts
                ts_text = joined
                idx = 2

    fields: dict[str, str] = {}
    bare: list[str] = []
    for tok in tokens[idx:]:
        if "=" in tok:
            key, val = tok.split("=", 1)
            fields[key.strip().lower()] = val.strip()
        else:
            bare.append(tok)

    svc = _pick(fields, SVC_KEYS)
    if not svc and bare:
        svc = bare[0]

    known = set(
        list(TS_KEYS) + list(SVC_KEYS) + list(REQ_KEYS) + list(ATTEMPT_KEYS)
        + list(EVENT_KEYS) + list(FROM_KEYS) + list(TO_KEYS) + list(MSG_KEYS)
        + list(STATUS_KEYS) + list(ERR_KEYS)
    )
    extra = {k: v for k, v in fields.items() if k not in known}

    return Record(
        uid="",
        source=source,
        path=path,
        lineno=lineno,
        raw=raw,
        ts=ts_val,
        ts_text=ts_text,
        svc=svc,
        req=_pick(fields, REQ_KEYS),
        attempt=_coerce_attempt(_pick(fields, ATTEMPT_KEYS)),
        event=(_pick(fields, EVENT_KEYS) or "").upper() or None,
        frm=_pick(fields, FROM_KEYS),
        to=_pick(fields, TO_KEYS),
        msg=_pick(fields, MSG_KEYS),
        status=_pick(fields, STATUS_KEYS),
        err=_pick(fields, ERR_KEYS),
        extra=extra,
    )


def parse_json_object(
    obj: dict[str, Any],
    source: str,
    path: str,
    lineno: int,
    raw: str,
) -> Record:
    def pick(keys: tuple[str, ...]) -> Any:
        for key in keys:
            if key in obj and obj[key] is not None:
                return obj[key]
        return None

    ts_raw = pick(TS_KEYS)
    event = pick(EVENT_KEYS)
    status = pick(STATUS_KEYS)
    return Record(
        uid="",
        source=source,
        path=path,
        lineno=lineno,
        raw=raw.rstrip("\r\n"),
        ts=parse_ts_value(ts_raw) if ts_raw is not None else None,
        ts_text=str(ts_raw) if ts_raw is not None else None,
        svc=pick(SVC_KEYS),
        req=pick(REQ_KEYS),
        attempt=_coerce_attempt(pick(ATTEMPT_KEYS)),
        event=str(event).upper() if event is not None else None,
        frm=pick(FROM_KEYS),
        to=pick(TO_KEYS),
        msg=pick(MSG_KEYS),
        status=str(status) if status is not None else None,
        err=pick(ERR_KEYS) and str(pick(ERR_KEYS)) or None,
        extra={k: str(v) for k, v in obj.items() if k not in {
            *TS_KEYS, *SVC_KEYS, *REQ_KEYS, *ATTEMPT_KEYS, *EVENT_KEYS,
            *FROM_KEYS, *TO_KEYS, *MSG_KEYS, *STATUS_KEYS, *ERR_KEYS,
        }},
    )


def _iter_input_files(paths: list[str]):
    for arg in paths:
        p = Path(arg)
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and f.suffix.lower() in (TEXT_SUFFIXES | JSON_SUFFIXES):
                    yield f
        elif p.is_file():
            yield p
        else:
            yield p  # 让加载层记录“路径不存在”警告


def load_paths(paths: list[str]) -> LoadResult:
    """加载给定文件/目录（目录递归收集 .log/.txt/.jsonl）。"""
    result = LoadResult(records=[], files=[])
    cwd = Path.cwd()

    for f in _iter_input_files(paths):
        if not f.exists():
            result.warnings.append(f"路径不存在，已跳过: {f}")
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            result.warnings.append(f"无法读取 {f}: {exc}")
            continue

        try:
            label = str(f.relative_to(cwd))
        except ValueError:
            label = str(f)
        lines = text.splitlines()
        result.files.append(InputFile(label=label, path=str(f.resolve()), line_count=len(lines)))

        jsonl = f.suffix.lower() in JSON_SUFFIXES or text.lstrip().startswith("{")
        for lineno, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            rec: Record | None = None
            if jsonl and line.lstrip().startswith("{"):
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    result.skipped += 1
                    continue
                if isinstance(obj, dict):
                    rec = parse_json_object(obj, label, str(f.resolve()), lineno, line)
            else:
                rec = parse_text_line(line, label, str(f.resolve()), lineno)

            if rec is None or rec.req is None:
                # 没有请求标识的行无法参与请求对账，但仍计入跳过/告警统计
                result.skipped += 1
                if rec is not None and rec.req is None:
                    result.warnings.append(f"{label}:{lineno} 缺少 REQ 字段，已跳过")
                continue
            rec.uid = f"R{len(result.records):05d}"
            rec.load_index = len(result.records)
            result.records.append(rec)

    return result
