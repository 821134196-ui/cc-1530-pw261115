# 示例场景：bank-timeout-retry（时钟偏移 + 日志整段缺失 + 重试）

本目录是 `local-fault-reconciler` 的可命令行回放样例。所有日志由
[`../make_example.py`](../make_example.py) 确定性生成（无随机数），
[`truth.json`](truth.json) 是包含缺失行在内的答案档案，
[`check_example.py`](check_example.py) 用它校验工具输出。

## 一键回放

```bash
bash replay.sh
```

等价于：

```bash
python3 -I ../make_example.py
python3 -I ../../reconcile.py logs --req REQ-7781 | tee report-REQ-7781.txt
python3 -I check_example.py
python3 -I -m unittest discover -s ../../tests -v
```

## 场景设定

请求 `REQ-7781` 依次经过三个服务，三个时钟互不一致（日志里的时间戳就是各机
自己的本机读数，不带时区、不做校正）：

| 服务文件 | 服务 | 时钟偏移 | 关键行 |
|---|---|---|---|
| `logs/gw.log` | 网关（发起重试） | 0 s | `:1` 发 attempt=1；`:2` 收错误；`:3` 失败；`:4` 发 attempt=2；`:6` 成功 |
| `logs/order.log` | 订单 | **+4 s（快）** | `:1/:2` 收/发 attempt=1；`:3` 收到 pay 的错误响应；`:5` 回传错误给 gw；`:6..:10` attempt=2 |
| `logs/pay.log` | 支付 | **−6 s（慢）** | `:1` 收到 attempt=1 请求（本机时钟显示 09:59:55）；`:2..:4` attempt=2 成功 |

真实时间线上的故事（`truth.json` 的 `events` 给出每条事件的真实 T 与打印时间戳）：

1. T=1.000 起，attempt=1 沿 `gw → order → pay` 下发；
2. T=3.400，`pay` 调下游银行网关读超时，记录 `OUTCOME STATUS=error ERR=BANK_TIMEOUT`；
   T=3.450，`pay` 发送错误响应 `R-7781-12` 给 `order`；
   **这两行位于一段完全缺失的 `pay` 日志中，不会写进 `logs/pay.log`**；
3. T=3.520–3.700，错误响应经 `order` 逐跳回传，`gw` 记录 attempt=1 失败并调度重试；
4. T=6.000 起，同一 `REQ-7781`、`ATTEMPT=2` 的请求走完全链，T=6.800 `gw` 记录成功。

另外 `REQ-NOISE-9`（T≈20s）是一次无关的成功请求，用于验证按 `REQ` 分组。

## 按本机时间排序为什么错

把 `REQ-7781` 的 20 条幸存行按时间戳直接排序（报告第四节给出完整排名），
前 4 名全是慢时钟 `pay` 的记录，第 1 名是 `pay.log:1`——它在真实因果上发生在
`gw.log:1` 发送之后。工具用 `MSG` 配对检查朴素排名，检出 4 处倒置：

| 消息 | 接收行（朴素排名） | 发送行（朴素排名） |
|---|---|---|
| `M-7781-12` | `pay.log:1`（#1） | `order.log:2`（#9） |
| `M-7781-22` | `pay.log:2`（#2） | `order.log:7`（#17） |
| `R-7781-11` | `gw.log:2`（#6） | `order.log:5`（#15） |
| `R-7781-21` | `gw.log:5`（#11） | `order.log:10`（#20） |

朴素排序中最早的错误记录是 `gw.log:2`（gw 本机 10:00:03.680），而它的真实上游
`order.log:1..5` 在同一排序里排在 #8–#15。若分析者只信时间线，会得到
“网关在下游尚未动作时就报错 → 故障在 gw 本地”的错误归因；实际上错误码
`BANK_TIMEOUT` 来自 `pay` 的下游银行段。

## 对账器重建出的结果

报告第一节给出 21 个因果层的唯一链（20 条观测行 + 1 个缺口）：

```text
gw.log:1 SEND M-7781-11
  → order.log:1 RECV / order.log:2 SEND M-7781-12
  → pay.log:1 RECV
  → ❓ UNKNOWN GAP: pay 缺失的 OUTCOME(timeout) + SEND R-7781-12
  → order.log:3 RECV R-7781-12 STATUS=error ERR=BANK_TIMEOUT
  → order.log:4 OUTCOME error → order.log:5 SEND R-7781-11
  → gw.log:2 RECV error → gw.log:3 OUTCOME fail
  → gw.log:4 SEND ATTEMPT=2 M-7781-21
  → order.log:6/7 → pay.log:2/3/4（成功）
  → order.log:8/9/10 → gw.log:5/6（成功）
```

输出中的证据标注方式：

- 时间线每个观测步骤下有 `支持行定位: <file>:<line>` 和完整 `原始日志行:`；
- 第二节列出每条因果边及其证据行（配对边两端、同机相邻行、尝试编号两端）；
- 第三节结论的 `支撑原始行:` 汇总；
- 第四节是 naive 排名表、倒置明细和“错误叙述”。

工具的结论措辞严格区分证据强度：

- **可确定**：错误沿 `order.log:3 → :4 → :5 → gw.log:2 → gw.log:3` 回传，
  错误码 `BANK_TIMEOUT`，重试 attempt=2 成功；
- **方向可定位但细节未知**：故障方向在 `pay → 银行下游`（由 `order.log:3` 的
  `FROM=pay` 与错误码支撑）；
- **明确 UNKNOWN**：缺失段内 pay 是否记录 timeout、确切耗时、`R-7781-12`
  发送行内容——这些只存在于 `truth.json` 的设定中，对账器不会把它们当作日志证据。

## 想改场景？

编辑 [`../make_example.py`](../make_example.py) 中的 `EVENTS`（真实时间、服务、
字段、`missing=True`），重新 `bash replay.sh` 即可；`check_example.py` 的断言
以生成的 `truth.json` 中 `expected` 与事件顺序为准。也可以把自己的三服务日志
按 README 中的格式放到任意目录，直接传给 `../../reconcile.py`。
