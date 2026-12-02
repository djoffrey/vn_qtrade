# ai_trade 进度与下一步

状态截至 `ab4c787`（分支 `feature/ai-trade-desk`，CI 全绿）。

## 一、已完成

### 1. Hedge mode 改造（commit `3deeeb5`）

加密永续的 hedge mode 允许同一标的同时持多空。原来的闸门只按「这一笔订单」算杠杆，
在已有两腿时完全失效。改动分三层：

| 层 | 文件 | 内容 |
|---|---|---|
| 数据结构 | `contracts.py` | 新增 `Position(side, size, entry)`；`MarketSnapshot.positions` 取代单腿字段；`long_size/short_size/gross_size/net_size/is_flat`；`leg(side)` 对重复条目求和 |
| 事实表 | `indicators.py` | `FactSheet` 携带 `long/short/net/gross/hedge_mode`，模型能看到真实持仓 |
| 闸门 | `gates/risk.py` | `hedge_mode` / `gross_leverage` / `net_leverage` 三条，**按成交后的整个 book 计算** |

闸门语义：

- `hedge_mode`：单向账户持反向腿 → fail（反向单在单向账户上是净掉，不是对冲）；`allow_hedge=False` 且已有反向腿 → fail
- `gross_leverage`：`(多腿 + 空腿 + 新单) × 价 / 权益 > 4x` → 按剩余额度 cut，无额度 fail
- `net_leverage`：`|多 − 空 ± 新单| × 价 / 权益 > 3x` → cut，无额度 fail

配置新增 `max_gross_leverage=4.0` / `max_net_leverage=3.0` / `allow_hedge=True`；
CLI 新增 `--long-size` / `--short-size` / `--one-way`。

**测试 144 passed**（原 130 + 11 条闸门 + 3 条 adapter）。

### 2. 分支推送

`origin = git@github.com:djoffrey/vn_qtrade.git`。`feature/ai-trade-desk` 已推送并设置跟踪。

### 3. CI（`.github/workflows/ci.yml`）

ubuntu-latest + Python 3.10 + uv。三个真实问题依次暴露并修复：

1. `setup-uv` 带 `python-version` 时会自建 `.venv`，后面 `uv venv` 报 already exists → 改用 `setup-python` 提供解释器
2. `vnpy` 的 `trader/utility.py` 硬 import `talib`，`vnpy_evo` 硬依赖 `vnpy` + PySide6。`ta-lib` 0.6+ 有 manylinux wheel 不需要绕；真正要跳过的是 `vnpy` 的 GUI 依赖，用 `--no-deps` 装它本身
3. **pytest 3 秒跑完 144 passed，但 job 卡到超时**——vnpy 的 EventEngine 留下非守护线程，解释器退不出去。改成进程内 `pytest.main()` 后 `os._exit(code)`

### 4. 实时扫描（`scripts/ai_scan.py`）

按 24h quote volume 取前 N 个 USDT 永续，逐标的 × 逐周期跑 `Desk.decide`。
`--offline` 走规则模式，`--json-out` 落盘完整决策（含每条闸门的 detail）。

跑了两轮，各 20 个决策（10 标的 × 15m/1H），全部 `proposer.status == ok`（真实 deepseek-chat，无兜底）：

| 轮次 | 时间 (UTC) | 模型说 long | no_trade | 全部 NO-GO | 平均延迟 |
|---|---|---|---|---|---|
| 1 | 2026-12-01 23:57 | 2 | 18 | 20 | 3.8s |
| 2 | 2026-12-02 01:52 | 3 | 17 | 20 | 4.4s |

第二轮起 decisions 里直接记录 `model_decision` / `model_p_win` / `model_confidence` /
`model_horizon_bars`，不再靠闸门签名反推。

固定快照重复 5 次（temperature=0.2）：模型是确定性的，决策与 p_win 完全一致。
两轮之间的变化来自行情，不是采样噪声。

## 二、跑出来的两个问题

### 问题 1：`ev` 与 `value` 对同一个 p 用了两套定义

`p_win` 的定义（`agents/prompts.py:57`）是：

> 「your calibrated probability (0-1) that **the first target** is hit before the stop」

而 `TARGET 1` 就是 1R（`gates/laws.py:151-152`，`t1 = e + sign * R`）。所以
`p_win = P(1R 目标先于止损被触及)`。

**`value` 闸门按这个定义算是正确的**：

```python
value = p * t1 + (1 - p) * s      # t1 = e + R, s = e - R
# => value - e = R * (2p - 1)
```

**`ev` 闸门却不是**：

```python
t2 = t if t else e + sign * 2.5 * R
win_r = 0.5 * abs(t1 - e) / R + 0.5 * abs(t2 - e) / R   # = 0.5*1 + 0.5*RR
ev_r = p * win_r - (1 - p) * 1.0 - cost_r
```

它把 `p` 当成「拿到平均盈利（1R 与 target 的均值）的概率」，但 `p` 实际是「碰到 1R 的概率」。
同一个数字被两个闸门按不同含义使用。

后果：RR=2 时 `ev` 只要 `p > 1/2.5 = 0.40` 就算正，而 `value` 要求 `p > 0.5`。
**`ev` 偏松，`value` 才是对的，两者会给出矛盾结论。**

实测（第二轮三条 long，`p_used = 0.42`）：

| 标的 | tf | p_win | p_used | ev | value |
|---|---|---|---|---|---|
| ZECUSDT | 15m | 0.47 | 0.42 | fail（成本 0.14R 拖累） | fail |
| TRUMPUSDT | 15m | 0.47 | 0.42 | fail（-0.02R） | fail |
| TRUMPUSDT | 1h | 0.47 | 0.42 | fail（-0.01R） | fail |

这三条里 `ev` 是因为**成本**才勉强为负，`value` 则是**结构性**否决（p<0.5）。
如果成本更低，`ev` 会放行而 `value` 仍拦，矛盾就暴露出来了。

### 问题 2：prompt 的 p_win 校准指引与 1R 目标不匹配

`agents/prompts.py:58`：「Most real edges are 0.40-0.60.」

但 1R 目标 / 1R 止损的交易要正期望，`p(1R) > 0.5` 是数学必然。
提示词告诉模型 0.40–0.60 是正常的，等于引导它报出多数时候不可交易的概率。
模型照做（实测 p_win 全部落在 0.45–0.50），于是 `value` 恒定否决。

这不是模型保守，是**提示词把「正常」定义在了一条永续不成立的区间里**。

### 问题 3：`edge` 闸门按句数卡，与内容质量无关

`max_edge_sentences = 5.0`，模型写 6–10 句就 fail。第二轮 3 个 long 全挂在这条。
这不是在判断「有没有 edge」，是在数句号。

## 三、下一步

### P0 — 统一 `ev` 与 `value` 的 p 定义

`p_win` 的定义是 P(1R 先到)，那就全系统按这个来：

```python
# gates/laws.py
win_r = 1.0                      # p 是 1R 命中概率，赢了就是 1R
ev_r = p * win_r - (1 - p) * 1.0 - cost_r   # = (2p - 1) - cost_r
```

这样 `ev` 与 `value` 结论一致，门槛都是 `p > 0.5 + cost_r/2`。
改动一处，加测试断言「p=0.55、RR=2、成本 0.05R 时 ev 与 value 同时 pass」。

**注意**：这会比现在严格得多，通过率会进一步下降。这是修正 bug 的必然结果，不是新限制。

### P1 — 修 prompt 的 p_win 校准区间

把「Most real edges are 0.40-0.60」改成说明 `p_win` 是 1R 命中率、
可交易的边缘通常在 0.55–0.65，低于 0.55 意味着 1R 目标不划算。
**先做 P0 再做 P1**，否则改了 prompt 也是按错的语义校准。

### P2 — 决定 `edge` 闸门要不要保留

按句数卡没有信息量。可选：删掉；或改成「必须引用至少一个事实表里的数字」。

### P3 — 把 `study` 接进扫描

目前扫描的 `backtest={}` 是空的，导致 `memory` / `decay` / `embargo` 三条 law 恒定 cut（各 x0.5）。
`research/study.py` 能算出这四个数，但 `ai_scan.py` 没调用它。接上之后这三条才有意义。

### P4 — 用真实持仓跑 hedge 闸门

两轮扫描都是空仓，三条新闸门全部 pass，没有在真实数据上被触发过。
单元测试覆盖了，但需要一次带 `--long-size` / `--short-size` 的扫描来验证端到端。

## 四、已知边界

- 扫描只跑 Binance USDT 永续，OKX 未接
- `min_notional` 传 0（Binance 的 minNotional 在 exchangeInfo 里，脚本没解析），所以该闸门在扫描中不生效
- 两轮扫描的标的集合不同（成交量排名变了），「模型拒绝率」在两轮之间不可比
- 模型偶发漏报 `p_win` 字段（固定快照 5 次里有 2 次为 None），决策不受影响但会走 `ev` 的 fail 分支
