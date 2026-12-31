# TokenX v0.3 多主体市场仿真手册（模拟数据）

> **边界与数据声明**：本文档及系统涉及的所有账户、资金、额度、任务到达率、耗量情景、报价锚点与交割延迟均为课程**离线合成模拟数据**，严禁接入真实模型 API、用户密钥、SSH 或真实支付服务；回测与仿真输出不得外推为任何真实 AI 套餐的收益保证。

---

## 1. 架构概览

TokenX v0.3 在保留 v0.1 现货交割闭环与 v0.2 C++20 跨期限双向撮合内核的基础上，在 `src/tokenx/c2c/sim/` 下新增独立、低耦合的事件驱动仿真与配对回测层：

```text
src/tokenx/c2c/sim/
├── configs/
│   ├── scenarios_v1.json         # 有版本号的合成市场配置（12/24/60人，5类冲击，任务与交割参数）
│   └── strategy_params_v1.json   # 冻结策略参数（开发种子 7/11/23，评估种子 1001..1030，网格与风控）
├── rng.py                        # SHA-256 确定性随机子流（不依赖 Python hash() 或 uuid4）
├── scenario.py                   # 场景/主体/初始批次/任务/冲击/交割质量数据结构
├── workload.py                   # 策略无关的合成世界生成器（跨冲击共享基础随机子流 CRN）
├── adapter.py                    # 严格只读 Observation 构造与 C2CExchangeService 意图适配器
├── engine.py                     # 与原生交易所事件驱动时钟同步的最小堆仿真引擎
├── strategies.py                 # B0–B3 (+B3_L0) 与 S0–S3 (+S2_D60) 可解释量化策略
├── accounting.py                 # 全量无截断 SQLite 审计对账、整数福利恒等式与分合约指标
├── experiment.py                 # 单主体替换、全市场替换、压力/消融、2000 次配对 Bootstrap 与断点续跑
├── report.py                     # 基于真实运行输出生成中文 report.md
├── web_api.py                    # Starlette /api/c2c/sim/* 交互回放、主体对比、后台回测与导出接口
└── cli.py                        # backtest-quick / backtest / backtest-full / replay / sim-demo 入口
```

### 与真实撮合账本的耦合原则

- **唯一撮合与记账内核**：策略只能通过 `C2CExchangeService` 的 `create_buy_order`、`create_sell_order`、`cancel_buy_order`、`cancel_sell_order` 提交意图，交割走 `execute_settlement`，消费走 `consume_quota`，内部到期/降价/超时走 `advance_clock` 和 C++20 `matching_engine.hpp`。绝不另写简化撮合器、不用中间价假设成交、不直接 SQL 改账。
- **独立隔离账本**：每次仿真运行均使用独立目录和磁盘 SQLite 文件（启用单写者连接复用且保留完整 `BEGIN IMMEDIATE` 与守恒校验），彻底隔离手动演示库 `data/c2c/tokenx_c2c.db`。
- **防止未来信息泄漏**：
  - `Observation` 只读且不暴露 `service`、数据库、未来任务表或随机数状态；
  - 参考到期集合严格过滤为公开在簿 `OPEN` 卖单与主体自身持仓（绝不泄漏他人未挂牌批次）；
  - 公开卖盘剥离卖家 ID 与未来预约降价触发计划；历史成交仅含 `settled_at_s <= now_s` 的 `SETTLED` 记录；
  - 提前通知任务仅揭示预定 `use_at`、类型与价值，真实耗量到 `use_at` 当秒才揭示。

---

## 2. 合成市场参数（`scenarios_v1.json` 与 `strategy_params_v1.json`）

| 参数项 | 合成取值 | 说明 |
|---|---|---|
| 市场窗口 | `2026-12-31 17:50:00+08:00` 起 9 小时 | 跨日严格以整数秒计算，终局排空所有在途单与批次到期 |
| 市场规模预设 | `demo`（12人）/ `standard`（24人）/ `stress`（60人） | `standard` 含 8 WEEKLY 买 + 8 WEEKLY 卖 + 4 FIXED 买 + 4 FIXED 卖 |
| 交易标的 | `PLAN-PRO100-WEEKLY`（3,000 bp）与 `PLAN-API-FIXED-A`（6,000 点） | 到期混合 +3h / +5h / +9h；同卖家同共享池同周期唯一 |
| 任务离散时隙 | 每 5 分钟一格，概率 `min(1, r/12)` | WEEKLY 耗量 50/100/200 bp (25%/50%/25%)、价值 100 分；FIXED 500 点、价值 150 分 |
| 决策节律与风控 | 基础每 15 分钟 + 私有通知触发；冷却 15 分钟；单品种至多 1 在簿或 1 待交割 | 主动撤单成功方可重挂，重挂失去队列优先权 |
| 经济摩擦 | 买方每笔 `SETTLED` 成交 100 分，卖方 0 分 | 锁单、撤单、超时与失败退款均不收摩擦，且不重复扣减 |
| 冲击情景（相对 BASE） | `DEADLINE_RUSH` / `SELLER_RETURN` / `HEAVY_USE` / `SLOW_DELIVERY` | 冲击时间与对象外生确定；策略先验参数冻结不偷换 |
| 种子划分 | 开发集 `7, 11, 23`；正式评估集 `1001..1030`（30 种子） | 调参仅限开发集，正式评估使用冻结参数 `strategy-params-v1.0-frozen` |

---

## 3. 确定性伪随机子流与同秒事件顺序

### 3.1 独立 SHA-256 随机子流（CRN）

`src/tokenx/c2c/sim/rng.py` 通过 `SHA-256(master_seed | scenario_version | stream_tag | keys...)` 派生 64 位整数种子并构造独立 `random.Random` 实例：

- **完全独立于 Python `hash()` 与 `uuid4`**：不同 `PYTHONHASHSEED` 下输入摘要、决策流和经济指标逐位一致；
- **策略无关与跨冲击共享（Common Random Numbers）**：初始资产、进场相位、基础任务机会、外生交割质量（按 `(seed, seller_id, lot_id, attempt_index)` 派生）均不因策略下单次数不同而漂移。

### 3.2 同步最小堆与固定同秒优先级

引擎每步推进至 `min(下一交易所内部事件, 下一外部事件, 目标时刻)`，同秒顺序严格固定为：

1. **优先级 0 — 交易所内部事件**：调用 `advance_clock` 处理 `D+1` 超时、`Lb`/`Ls`/`E` 失效、预约降价 `T` 及其立即撮合（并立即为新锁定交割单安排交割回执）；
2. **优先级 1 — 合法交割回执**：在 `t <= D` 且 `t < E` 时执行 `execute_settlement`（已终态回执仅记跳过；延迟不截断到 `D`）；
3. **优先级 2 — 私有任务通知**：向对应主体揭示通知并触发该主体同秒额外决策；
4. **优先级 3 — 外部冲击记录**；
5. **优先级 4 — 主体决策与报单**：同秒多主体按 `SHA-256(seed, scenario, "agent_order", ts, agent_id)` 稳定排序，杜绝固定买方先或卖方先；
6. **优先级 5 — 零延迟交割回执**（覆盖 `D = t` 当秒成交当秒交割）；
7. **优先级 6 — 硬时刻 `use_at` 任务消费**：按最早到期单包足量调用 `consume_quota`，不可跨包拼接或透支；
8. **优先级 7 — 时间序列快照**。

---

## 4. 核心策略与经济记账公式

### 4.1 8 个可解释量化策略（含 2 组消融）

- **买方**：
  - `B0 (PASS)`：不采购，仅使用自有余额（个人与全市场无交易基线）。
  - `B1 (FLAT)`：使用网格最长时长（WEEKLY 8h / FIXED 6h）的原始估值作为单一限价上限，`H` 取网格最短时长（2h）；与 `B2` 共享相同估值参数、预算上限与网格。
  - `B2 (TERM)`：对网格各时长分别调用原始 `evaluate_quota`（跳过 `<= 0` 分档位，绝不套用手动界面 `suggest_bid_tiers` 的 100 分下限）生成 1–8 档期限阶梯。
  - `B3 (ADAPTIVE)`：以过去 15 分钟全部真实需求（含错失任务）做 EWMA（`alpha=0.30`），用伪计数 `(1,2,1)` 更新耗量情景后验，通过只读容量模拟计算新增一包在各情景下的增量任务价值 `G_s(h)`，取 `floor(mu - lambda * (mu - g_low) - f)`（主参数 `lambda=0.5`，消融 `B3_L0` 取 `lambda=0.0`），并经从长到短后缀最小值保证单调性。
- **卖方**：
  - `S0 (HOLD)`：保留自用不挂牌。
  - `S1 (FIXED_ASK)`：按锚点（WEEKLY 1500 分 / FIXED 900 分）加跨实验固定个体偏移挂牌，不降价。
  - `S2 (MARKDOWN)`：初价与入场时间同 `S1`，使用 v0.2 原生一次预约降价（剩余 150 分钟降至 70%；消融 `S2_D60` 降至 60%），严格遵守 `now < T < Ls <= E` 与在簿方定价规则。
  - `S3 (RESERVE)`：预测自用保留价值 `V_keep` 及高需求风险缓冲形成底价 `C`，参考近期已交割可比成交中位数（无历史时回退至 `S1` 锚点）按余期比例报价；若针对自身精确 `E` 投影的在簿最高买价 `>= C`，直接按 `C` 入场以 maker 价 `P = B` 成交。

### 4.2 核心效用与福利恒等式

- **个人已实现净效用**（整数分）：
  $$U_i = (\text{final\_available}_i + \text{final\_frozen}_i - \text{initial\_cash}_i) + \text{completed\_task\_value}_i - \text{friction}_i$$
  终局排空后 $\text{final\_frozen}_i = 0$。
- **全市场总福利恒等式**（每轮强制整数断言）：
  $$W = \sum_i U_i \equiv \sum_i \text{completed\_task\_value}_i - \sum_i \text{friction}_i$$
- **增量使用价值**：$\Delta W = W - W_{\text{B0+S0}}$。
- **物理额度分列对账**：每批均有 `lot.consumed_units == seller_tasks + buyer_tasks + shortage_external_loss`；`WEEKLY (bp)` 与 `FIXED (点)` 严格分开统计，异常短缺扣量不计为任务完成。

---

## 5. 可复现命令行与重放指南

```bash
# 1. 运行 C++20 内核 + 全部 v0.1/v0.2/v0.3 单元测试（54 项）
make test-c2c

# 2. 运行 v0.1+v0.2 真实 HTTP 验收（14 项）与 v0.3 仿真/HTTP/对账验收（6 项）
make c2c-check
make sim-check

# 3. 快速开发种子配对回测（dev seeds 7,11,23；BASE + SELLER_RETURN）
make backtest-quick

# 4. 正式主检验：BASE 上 30 个冻结评估种子 (1001..1030) 的 B2 vs B1 单买方替换
make backtest

# 5. 完整多冲击 + 单主体/全市场 + 消融回测矩阵（支持断点续跑 BT_RESUME=1）
make backtest-full SIM_WORKERS=8

# 6. 精确重放任意单轮仿真（输出 input_digest、result_digest、福利及目标主体明细）
PYTHONPATH=src python3 -m tokenx.c2c.sim.cli replay \
  --preset standard --shock BASE --seed 1005 \
  --bg-buyer B2 --bg-seller S2 --target-agent wb_06 --target-strategy B2

# 7. 启动含「仿真与回测」页签的离线中文交易终端（默认 http://127.0.0.1:8765）
make sim-demo
```

---

## 6. 两分钟课堂现场演示脚本

1. **0:00–0:30 启动与一键回放**：执行 `make sim-demo`，浏览器打开 `http://127.0.0.1:8765`，点击顶部第 6 个页签 **「仿真与回测」**。选择 `BASE` / `demo (12人)` / `seed=7` / `B2+S2`，点击 **「新建并暂停」**。
2. **0:30–1:00 单步与快进观察撮合机制**：连续点击 **「单步」** 与 **「快进 +30m」**，展示实时按到期时刻分组的盘口、事件分页流，以及 **「后台跑完」** 后的 `W(t)` 累计福利曲线与账本守恒 `✓` 标记。
3. **1:00–1:30 成交追溯与同主体策略切换**：在成交追溯表中点击任意买方 ID 自动跳转至 **「2. 个人决策」**，展示其估值档位、报价载荷与任务消耗明细；点击 **「在同场景下对比同侧全部策略」**，现场展示该主体在相同初始世界下 `B0/B1/B2/B3` 的净效用与过期差异。
4. **1:30–2:00 配对回测与统计边界**：切换至 **「3. 配对比较与回测」**，选择 CLI 已生成的 `primary_base_30` 或 `full_matrix` 批次，展示 30 个评估种子的逐 seed 差值柱图、95% 配对 Bootstrap 区间、全市场福利分解与最差/失利样本，强调「模拟数据不可外推为真实收益保证」。
