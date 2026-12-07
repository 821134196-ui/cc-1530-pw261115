"""本地故障对账器（local fault reconciler）。

模块划分：
- model: 日志行解析与加载（文本 key=value 格式 / JSONL）
- graph: 基于发送/接收配对、同服务本机顺序、尝试编号的因果图与分层重建
- naive: 跨服务直接按本机时间排序的错误基线与因果倒置检测
- findings: 对账结论 / 故障定位 / 未知缺口
- report: 文本与 JSON 输出渲染
"""

__version__ = "1.0.0"
