# TokenX v0.3.1 多主体市场仿真手册（模拟数据）

> **边界与数据声明**：本文档及系统涉及的所有账户、资金、额度、任务到达率、耗量情景、报价锚点与交割延迟均为课程**离线合成模拟数据**，严禁接入真实模型 API、用户密钥、SSH 或真实支付服务；回测与仿真输出不得外推为任何真实 AI 套餐的收益保证。

---

## 1. 架构概览

TokenX 在保留 **v0.1** 现货交割闭环与 **v0.2** C++20 跨期限双向撮合内核的基础上，自 **v0.3** 起于 `src/tokenx/c2c/sim/` 构建独立的事件驱动多主体仿真与配对回测层，并在 **v0.3.1** 完成了入场时间边界、隐私与信息隔离、非阻塞并发运行、前端跨轮防串数据、精确检查点恢复、代码指纹断点保护及双侧统计口径修复（修复详情见 [docs/V0.3.1_FIXES_ZH.md](V0.3.1_FIXES_ZH.md)）：

```text
src/tokenx/c2c/sim/
├── configs/
│   ├── scenarios_v1.json         # 有版本号的合成市场配置（sim-scenarios-v1.0，12/24/60人，5类冲击）
│   └── strategy_params_v1.json   # 冻结策略参数（strategy-params-v1.0-frozen，dev 7/11/23, eval 1001..1030）
├── rng.py                        # SHA-256 确定性随机子流、代码内容指纹 (code_fingerprint) 与原子写盘
├── scenario.py                   # 场景/主体/初始批次/任务/冲击/交割质量数据结构
├── workload.py                   # 策略无关的合成世界生成器（跨冲击共享基础随机子流 CRN）
├── adapter.py                    # 严格只读且按持有者裁剪的 Observation 构造与交易意图适配器
├── engine.py                     # 统一入场约束、单步/空档精确推进与状态摘要的最小堆仿真引擎
├── strategies.py                 # B0–B3 (+B3_L0) 与 S0–S3 (+S2_D60) 可解释量化策略
├── accounting.py                 # 全量无截断 SQLite 审计对账、双侧整数福利恒等式与分合约指标
├── experiment.py                 # 单主体/全市场/压力/消融、2000 次配对 Bootstrap、DiD 与指纹保护续跑
├── report.py                     # 基于真实运行输出生成中文 report.md
├── web_api.py                    # 非阻塞后台执行、精确 checkpoint.json 重启恢复与 /api/c2c/sim/* 接口
└── cli.py                        # backtest-quick / backtest / backtest-full / replay / sim-demo 入口
```

### 与真实撮合账本的耦合与安全隔离原则

- **唯一撮合与记账内核**：策略只能通过 `C2CExchangeService` 的 `create_buy_order`、`create_sell_order`、`cancel_buy_order`、`cancel_sell_order` 提交意图，交割走 `execute_settlement`，消费走 `consume_quota`，到期/降价/超时走 `advance_clock` 和 C++20 `matching_engine.hpp`。绝不另写简化撮合器、不用中间价假设成交、不直接 SQL 改账。
- **独立隔离账本**：每次仿真运行使用不冲突 ID（`uuid4().hex[:8]`）及独立磁盘 SQLite 目录，单写者连接严格串行写库，彻底隔离手动演示库 `data/c2c/tokenx_c2c.db`。
- **防止未来信息泄漏与交易对手信息隔离（v0.3.1 强化）**：
  - `Observation` 只读且深拷贝策略参数，不暴露 `service`、数据库、未来任务表或随机数状态；
  - 提前通知 `NotifiedTaskView` 仅传递任务 ID、产品、计划 `use_at_s`、可见价值及与耗量无关的固定类别（`"WEEKLY_TASK"` / `"FIXED_TASK"`），真实耗量到 `TASK_USE` 处理完成后才记入本人 `realized_tasks`；
  - `Observation.lots` 严格按**当前持有者**过滤（交割完成后原卖家不再可见买方实时库存、消费或到期余量）；在途交割剥离对手 `user_id`；公开盘口剥离卖家 ID 与未来降价计划；历史成交仅含 `settled_at_s <= now_s` 的 `SETTLED` 记录。
- **统一入场时间下界（v0.3.1 强化）**：所有调度与执行路径均强制校验 `ts >= agent.entry_time_s`，早到私有任务通知不触发提前下单、不修改冷却或序号状态；所有主体均记录 `entry_time_s`、`first_decision_s`、`first_trade_action_s` 与 `early_action_violations`。

---

## 2. 合成市场参数（`scenarios_v1.json` 与 `strategy_params_v1.json`）

| 参数项 | 合成取值 | 说明 |
|---|---|---|
| 市场窗口 | `2026-12-31 17:50:00+08:00` 起 9 小时 | 跨日严格以整数秒计算，终局排空所有在途单与批次到期 |
| 市场规模预设 | `demo`（12人）/ `standard`（24人）/ `stress`（60人） | `standard` 含 8 WEEKLY 买 + 8 WEEKLY 卖 + 4 FIXED 买 + 4 FIXED 卖 |
| 交易标的 | `PLAN-PRO100-WEEKLY`（3,000 bp）与 `PLAN-API-FIXED-A`（6,000 点） | 初始到期混合 +3h / +5h / +9h；同卖家同共享池同周期唯一 |
| 任务离散时隙 | 每 5 分钟一格，概率 `min(1, r/12)` | WEEKLY 耗量 50/100/200 bp (25%/50%/25%)、价值 100 分；FIXED 500 点、价值 150 分 |
| 决策节律与风控 | 基础每 15 分钟 + 入场后私有通知触发；冷却 15 分钟；单品种至多 1 在簿或 1 待交割 | 主动撤单成功方可重挂，重挂失去队列优先权 |
| 经济摩擦 | 买方每笔 `SETTLED` 成交 100 分，卖方 0 分 | 锁单、撤单、超时与失败退款均不收摩擦，期中曲线与期末统计一致 |
| 冲击情景（相对 BASE） | `DEADLINE_RUSH` / `SELLER_RETURN` / `HEAVY_USE` / `SLOW_DELIVERY` | 冲击时间与对象外生确定；策略先验参数冻结不偷换 |
| 版本与种子划分 | `ENGINE_VERSION = 0.3.1`；`config_version = sim-scenarios-v1.0` | 开发集 `7, 11, 23`；正式评估集 `1001..1030`（30 种子）；版本号与随机子流分离 |

---

## 3. 确定性伪随机子流、事件顺序与检查点恢复

### 3.1 独立 SHA-256 随机子流（CRN）与代码内容指纹

- `rng.py` 通过 `SHA-256(master_seed | scenario_version | stream_tag | keys...)` 派生 64 位整数种子，完全独立于 Python `hash()`，不同 `PYTHONHASHSEED` 及串行/多进程下经济结果逐位一致。
- `compute_code_fingerprint()` 对全部仿真核心 C++/Python 源码与 JSON 配置计算 SHA-256（排除文档、Web、输出目录与并行度），纳入批量 `manifest.json`、`progress.json` 与断点续跑校验，防止新旧版本代码产物混用。

### 3.2 同步最小堆与固定同秒优先级

引擎每步推进至 `min(下一交易所内部事件, 下一外部事件, 目标时刻)`，同秒优先级严格固定为：

1. **优先级 0 — 交易所内部事件**：`advance_clock` 处理 `D+1` 超时、`Lb`/`Ls`/`E` 失效、预约降价 `T`（只读记录触发时 `best_bid_at_trigger_fen` 与未成交原因）及其立即撮合；
2. **优先级 1 — 合法交割回执**：在 `t <= D` 且 `t < E` 时执行 `execute_settlement`；
3. **优先级 2 — 私有任务通知**：向主体揭示不含真实耗量的待办，仅在 `ts >= entry_time_s` 时安排同秒额外决策；
4. **优先级 3 — 外部冲击记录**；
5. **优先级 4 — 主体决策与报单**：同秒多主体按 `SHA-256(seed, scenario, "agent_order", ts, agent_id)` 稳定排序；
6. **优先级 5 — 零延迟交割回执**（覆盖 `D = t` 当秒成交当秒交割）；
7. **优先级 6 — 硬时刻 `use_at` 任务消费**：按最早到期单包足量调用 `consume_quota`，完毕后将真实耗量记入本人 `realized_tasks`；
8. **优先级 7 — 时间序列快照**。

### 3.3 交互检查点精确恢复与非阻塞执行（v0.3.1）

- **非阻塞快照发布**：后台工作线程仅在事件边界通过短锁发布一致的只读进度快照（含真实时钟、游标与实时盘口）；`GET` 与主终端接口不阻塞；暂停请求在事件边界安全落盘，恢复续跑与不中断结果完全一致。
- **精确重启恢复 (`checkpoint.json`)**：每次落盘原子保存 `sim_time_s`、事件游标、`state_digest`、同一时点 `live_book` 与冻结配置/自定义策略映射。重启后首次读取即展示完整盘口；无活跃 worker 的 `RUNNING` 自动归一化为 `PAUSED`；续跑前先在 `.resume_tmp` 隔离目录确定性重放至事件游标并补齐无事件空档（例如 `17:50 → 18:23:00 → 重启 → +30m` 精确到达 `18:53:00`），校验 `state_digest` 与配置完全一致后才原子替换 `sim.db`，校验失败则保留原数据并报错。旧版无 `checkpoint.json` 目录以 `LEGACY_READONLY` 只读加载。

---

## 4. 核心策略与经济记账公式

### 4.1 8 个可解释量化策略（含 2 组消融，冻结参数不变）

- **买方**：`B0 (PASS)` 不采购；`B1 (FLAT)` 以网格最长时长（WEEKLY 8h / FIXED 6h）估值作单一上限、`H=2h`；`B2 (TERM)` 对网格各时长调用原始 `evaluate_quota`（跳过 `<= 0` 分档）生成 1–8 档阶梯；`B3 (ADAPTIVE)` 以 EWMA（`alpha=0.30`）与伪计数 `(1,2,1)` 在线估计需求与耗量并叠加风险折价 `lambda=0.5`（消融 `B3_L0` 取 `lambda=0.0`）。
- **卖方**：`S0 (HOLD)` 保留自用；`S1 (FIXED_ASK)` 按锚点（WEEKLY 1500 分 / FIXED 900 分）加跨实验固定个体偏移挂牌；`S2 (MARKDOWN)` 在距到期 150 分钟预约降至 70%（消融 `S2_D60` 降至 60%）；`S3 (RESERVE)` 基于自用保留底价 `C` 与近期可比成交报价，若对自身精确 `E` 投影的在簿最高买价 `>= C` 则直接以 `C` 入场按 maker 价成交。

### 4.2 核心效用与三类分母

- $U_i = (\text{final\_available}_i + \text{final\_frozen}_i - \text{initial\_cash}_i) + \text{completed\_task\_value}_i - \text{friction}_i$，终局 $\text{final\_frozen}_i = 0$。
- 全市场每轮严格校验 $W = \sum U_{\text{buyers}} + \sum U_{\text{sellers}} \equiv \sum \text{completed\_task\_value}_i - \sum \text{friction}_i$，且 `WEEKLY (bp)` 与 `FIXED (点)` 分列对账。
- 严格区分 **相对跑输率 (`ΔU<0`)**、**绝对负效用率 (`U<0`)** 与 **成交条件下负效用率 (`U<0 | settled>0`)**，全市场配对表采用「总福利低于对照比例」。

---

## 5. 可复现命令行、独立核验与重放指南

```bash
# 1. 构建 C++20 扩展并运行全部 C++20 内核 + 65 项 Python/Node 自动化测试
make -B build-c2c-core
make test-c2c

# 2. 运行真实本地 HTTP 端到端验收（独立临时 SQLite，绝不污染演示账本）
make c2c-check      # v0.1 + v0.2 交易闭环 14 项
make sim-check      # v0.3.1 仿真/修复/对账/HTTP 6 项

# 3. 运行版本隔离的配对回测（或通过 BT_QUICK_DIR/BT_PRIMARY_DIR/BT_FULL_DIR 指定目录）
make backtest-quick
make backtest
make backtest-full SIM_WORKERS=12

# 4. 独立核验三批回测产物、跨批次 90/90 对账、不变性、3 笔案例重放及报告数表
PYTHONPATH=src python3 scripts/verify_backtests.py \
  --quick data/c2c/backtests/v031-20261231T114223Z-40-quick \
  --primary data/c2c/backtests/v031-20261231T114223Z-40-primary \
  --full data/c2c/backtests/v031-20261231T114223Z-40-full \
  --check-doc docs/BACKTEST_ZH.md

# 5. 精确重放任意单轮仿真（输出 input_digest、result_digest、提前违规数及目标主体明细）
PYTHONPATH=src python3 -m tokenx.c2c.sim.cli replay \
  --preset standard --shock BASE --seed 1005 \
  --bg-buyer B2 --bg-seller S2 --target-agent wb_06 --target-strategy B2

# 6. 启动含「仿真与回测」页签的离线中文交易终端（默认 http://127.0.0.1:8765）
make sim-demo
```

---

## 6. 两分钟课堂现场演示脚本（v0.3.1）

1. **0:00–0:30 非阻塞运行、暂停与快进**：执行 `make sim-demo`，打开 `http://127.0.0.1:8765` → 第 6 页签 **「仿真与回测」**。选择 `BASE` / `demo (12人)` / `seed=7` / `B2+S2`，点击 **「新建并暂停」**，依次点击 **「单步」**、**「快进 +30m」** 与 **「后台跑完」**，展示实时按到期分组盘口、暂停续跑无阻塞以及终局 `W(t)` 曲线与守恒 `✓` 标记。
2. **0:30–1:10 个人决策对比与跨轮状态隔离**：点击任意买方 ID（如 `wb_02`）切入 **「2. 个人决策」**，点击 **「在同场景下对比同侧全部策略」** 展示 `B0/B1/B2/B3` 效用差；随后切回新建 `seed=11`，确认旧 `seed=7` 对比结果立即清空不串数据。
3. **1:10–2:00 配对回测核对与统计边界**：切至 **「3. 配对比较与回测」**，在批次下拉框选择本轮 `v031-20261231T114223Z-40-full`（可对比标注「旧版报告」的历史批次），现场核对主检验 `B2 − B1 = +494.80 分`（95% CI `[+299.67, +677.47]`，`22/4/4`）、全市场双侧 `B1+S1` 买方人均 `-65.54 分` 与最差样本 `seed=1005 wb_06 (-843 分)`，并强调模拟数据边界与跨零证据不足原则。
