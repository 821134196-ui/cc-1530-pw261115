# 本地故障对账器（Local Fault Reconciler）

请求途经三个服务（网关 `gw` → 订单 `order` → 支付 `pay`），每个服务只记录**自己机器的本机时间**；
重试沿用同一个请求标识 `REQ`，但尝试编号 `ATTEMPT` 递增；现场还可能有**一整段日志完全缺失**。

本工具的做法不是把所有日志按时间戳排序，而是：

1. 用真实的**发送 / 接收记录**按消息标识 `MSG` 配对，确定跨服务的因果先后
   （发送必早于接收，与两端时钟偏移无关）；
2. 同一服务、同一请求内，才使用该服务自己的本机时钟顺序；
3. 用 `ATTEMPT` 编号约束重试之间的顺序（`REQ` 相同、尝试不同，不会被误并）；
4. 对悬空的接收/发送引用生成 `UNKNOWN` 缺口节点，把缺口夹在可证据的边界之间，
   **缺口内部一律保留未知，绝不编造日志行**；
5. 输出重建时间线、因果约束边、故障结论、naive 时间排序对照，
   并在每一步标出支撑重建的**原始日志行**（`文件:行号` + 原文）。

纯 Python 标准库实现，无第三方依赖（Python 3.9+，在 3.11 验证）。

## 30 秒命令行回放

```bash
bash replay.sh
```

该脚本会：确定性生成示例日志 → 运行对账器并保存文本报告 → 对照 `truth.json`
做 25 项断言 → 运行 9 个单元测试。也可以单独运行：

```bash
# 只看主请求的中文报告（含每条证据原始行）
python3 reconcile.py examples/bank-timeout-retry/logs --req REQ-7781

# JSON 机器可读输出
python3 reconcile.py examples/bank-timeout-retry/logs --format json | less

# 全量（两个请求分别重建）
python3 reconcile.py examples/bank-timeout-retry/logs

# 自检 / 测试
python3 -I examples/bank-timeout-retry/check_example.py
python3 -I -m unittest discover -s tests -v
```

回放产物：

- `examples/bank-timeout-retry/report-REQ-7781.txt` —— 完整中文报告（replay 生成）
- `examples/bank-timeout-retry/truth.json` —— 场景真值档案（含缺失的两行）

## 示例为什么能证明“按本机时间排序会得出错误结论”

示例 `bank-timeout-retry` 是一个**确定性构造**的故障场景，三台机器时钟偏移：

| 服务 | 角色 | 时钟相对真实时间 |
|---|---|---|
| `gw` | 入口网关（发起重试） | +0.0 s（准确） |
| `order` | 订单服务 | **+4.0 s（快）** |
| `pay` | 支付服务 | **−6.0 s（慢）** |

真实因果故事：`REQ-7781` 的 attempt=1 走通三服务后，`pay` 调下游银行网关超时
（错误码 `BANK_TIMEOUT`），错误响应逐跳回传，`gw` 记录失败并在约 2.3 秒后发起
attempt=2；attempt=2 全链成功，重试恢复。其中 **`pay` 侧 attempt=1 的
`OUTCOME timeout` 与 `SEND R-7781-12` 两行属于整段缺失日志**，磁盘上不存在。

直接按各机时间戳升序排列 20 条幸存记录，会得到被时钟偏移彻底打乱的顺序，例如：

- 排名 1 是 `pay.log:1`（pay 慢钟显示 `09:59:55.200`，真实时刻却在 gw 发送之后）；
- `pay` 接收 attempt=1 的记录（朴素排名 1）排在 `order` 发送它的记录
  `order.log:2`（朴素排名 9）**之前**；
- `gw` 收到错误响应 `gw.log:2`（朴素排名 6）排在 `order` 发出该响应
  `order.log:5`（朴素排名 15）之前；
- 最早的错误记录落在 `gw.log:2`，而它的真实因果上游 `order.log:1..5`
  在同一排序里全部更晚 → **只看时间线会把 `BANK_TIMEOUT` 故障错判给网关本地**。

工具自动检出 **4 处发送/接收倒置**（`M-7781-12`、`R-7781-11`、`M-7781-22`、
`R-7781-21`），并通过配对链重建出唯一正确的 21 层因果链（含 1 个 UNKNOWN 缺口）：

```
gw.log:1 SEND a1 → order.log:1 RECV → order.log:2 SEND → pay.log:1 RECV
   → ❓ UNKNOWN 缺口（pay 缺失的处理/超时与 R-7781-12 发送）
   → order.log:3 RECV R-7781-12 ERR=BANK_TIMEOUT → order.log:4 OUTCOME error
   → order.log:5 SEND R-7781-11 → gw.log:2 RECV → gw.log:3 OUTCOME fail
   → gw.log:4 SEND a2 → … 全链成功 … → gw.log:6 OUTCOME ok
```

结论：故障方向在 **`pay` → 银行下游**段，证据链完整可回溯；但 `pay` 内部的超时
日志在缺失段中，工具明确标注该细节 **UNKNOWN**，不把真值档案里的缺失行冒充证据。

## 命令行用法

```
python3 reconcile.py PATH [PATH ...] [--req REQ_ID]
                         [--format text|json] [--out FILE] [--no-raw]
```

- `PATH`：日志文件或目录；目录递归收集 `.log` / `.txt` / `.jsonl`，可传多个。
- `--req`：只重建指定请求；不传则按 `REQ` 分组重建全部请求。
- `--format json`：输出结构化结果（节点、边、分层、naive 排名/倒置、结论），
  便于二次开发或断言。
- `--out`：报告写入文件；`--no-raw`：文本报告不逐行打印原文（仍保留 `文件:行号`）。

退出码：`0` 成功；`2` 参数/请求标识错误。

### 支持的日志格式

文本格式（首列时间戳，第二列可选裸服务名，其余为 `KEY=VALUE`）：

```text
2026-12-08T10:00:01.000 gw REQ=REQ-7781 ATTEMPT=1 EVENT=SEND TO=order MSG=M-7781-11
2026-12-08T10:00:07.520 order REQ=REQ-7781 ATTEMPT=1 EVENT=RECV FROM=pay MSG=R-7781-12 STATUS=error ERR=BANK_TIMEOUT
```

约定字段：`REQ`（必填，请求标识）、`ATTEMPT`（尝试编号）、`EVENT`
（`SEND`/`RECV`/`OUTCOME`）、`FROM`/`TO`、`MSG`（消息标识，发送与接收两侧一致）、
`STATUS`、`ERR`。时间戳支持 `YYYY-MM-DDTHH:MM:SS[.fff]`、空格分隔日期时间、
带时区 ISO 与 epoch 秒/毫秒。

也支持 JSONL，字段名兼容 `ts/time/timestamp`、`svc/service/host`、
`request_id/req/trace_id`、`attempt/try`、`event/type`、`from/src`、`to/dst`、
`msg/message_id`、`status`、`err/error/reason` 等别名。

## 重建算法与“未知”语义

- **因果边**：
  - `message-pair`：同一 `MSG` 的唯一 SEND/RECV 配对 → `SEND → RECV`（最强证据，
    直接来自真实收发记录）；
  - `local-order`：同一 `(服务, REQ)` 的记录按该服务本机时间排序，相邻记录连边
    （只在同一时钟域内使用时间戳）；
  - `attempt-order`：同一发送跳上按 `ATTEMPT` 单调连边；
  - `gap-bind` / `inferred-local`：悬空引用生成缺口占位节点，并用语义边界
    （同尝试中先收请求后发响应）把缺口夹在已知节点之间；推断边在报告中单独标注，
    与直接日志证据区分。
- **分层偏序**：对因果图做最长路径分层。同一层的节点之间不存在任何约束路径，
  其相对先后**无法从日志推出**，报告会列出“顺序未知”的记录组，而不是用时间戳或
  文件顺序强行排序。
- **naive 基线**：把同一请求的记录跨服务按原始时间戳排序，给出排名表；对每条
  配对边检查朴素排名是否倒置，并计算“最早错误记录”的真实因果上游中有哪些在朴素
  排序里反而更晚，从而生成有具体行号支撑的错误归因叙述。

## 目录结构

```
reconcile.py                  # CLI 入口
recon/
  model.py                    # 日志解析/加载（文本 + JSONL）
  naive.py                    # 本机时间排序基线
  graph.py                    # 因果图、缺口、分层重建
  analyze.py                  # 倒置检测、结论、JSON 组装
  report.py                   # 中文文本报告渲染（含原始行证据）
examples/
  make_example.py             # 确定性场景生成器（时钟偏移 + 缺失段）
  bank-timeout-retry/
    logs/{gw,order,pay}.log   # 生成的三服务日志（*.log 被 .gitignore 忽略，replay 会重建）
    truth.json                # 真值档案（含缺失的两行与预期断言）
    check_example.py          # 25 项端到端校验
    replay.sh                 # 一键回放
    README.md                 # 场景详解
tests/test_reconcile.py       # 9 个单元测试
replay.sh                     # 仓库根一键入口
```

## 边界与假设

- 假设单台服务的本机时钟在日志窗口内单调（无大幅 NTP 回拨）；跨机时钟偏移不做
  数值校准——本工具只利用“同域有序 + 消息配对”的结构性事实。
- `MSG` 需在发送/接收两侧一致；若消息标识缺失或复用，配对会退化为缺口/歧义并如实报告。
- 工具输出的是**证据支持的偏序与对账结论**，不是全球真实时间轴；任何没有记录或
  约束支撑的位置都会显示为 `UNKNOWN`。
