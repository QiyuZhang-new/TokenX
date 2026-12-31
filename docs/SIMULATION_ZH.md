# TokenX v0.3.2 多主体市场仿真手册（模拟数据）

> **边界与数据声明**：本文档及系统涉及的所有账户、资金、额度、任务到达率、耗量情景、报价锚点与交割延迟均为课程**离线合成模拟数据**，严禁接入真实模型 API、用户密钥、SSH 或真实支付服务；回测与仿真输出不得外推为任何真实 AI 套餐的收益保证。

---

## 1. 架构概览

TokenX 在保留 **v0.1** 现货交割闭环、**v0.2** C++20 跨期限双向撮合内核与 **v0.3 / v0.3.1** 事件驱动仿真、入场约束及双侧口径的基础上，于 **v0.3.2** 进一步完成了交割尝试/批次/个人消费分账（新增 `lots.csv`）、整数基点定点折扣、批量续跑深度内容校验、分代原子检查点 (`current.json`) 与并发单飞加载、连续创建意图代次隔离、策略对手局部批次号隐藏及独立审计核验器升级（完整修复记录见 [docs/V0.3.2_FIXES_ZH.md](V0.3.2_FIXES_ZH.md)，历史 v0.3.1 修复见 [docs/V0.3.1_FIXES_ZH.md](V0.3.1_FIXES_ZH.md)）：

```text
src/tokenx/c2c/sim/
├── configs/
│   ├── scenarios_v1.json         # 有版本号的合成市场配置（sim-scenarios-v1.0，12/24/60人，5类冲击）
│   └── strategy_params_v1.json   # 冻结策略参数（strategy-params-v1.0-frozen，dev 7/11/23, eval 1001..1030）
├── rng.py                        # SHA-256 随机子流、代码内容指纹 (含 web_api.py) 与原子写盘
├── scenario.py                   # 场景/主体/初始批次/任务/冲击/交割质量数据结构
├── workload.py                   # 策略无关的合成世界生成器（跨冲击共享基础随机子流 CRN）
├── adapter.py                    # 按持有者裁剪的只读 Observation + 不含对手 ID 的局部 lot_id 映射
├── engine.py                     # 统一入场约束、终局排空一致的 advance_to 与全状态摘要的最小堆引擎
├── strategies.py                 # B0–B3 (+B3_L0)、S0–S3 (+S2_D60) 及整数基点定点折扣 apply_discount_fen
├── accounting.py                 # 交割尝试/批次(lots.csv)/个人消费三分账、逐包与双侧福利守恒对账
├── experiment.py                 # 深度内容校验续跑、严格 JSON 解析、18 项配对 Bootstrap 与 DiD
├── report.py                     # 基于真实运行输出生成中文 report.md
├── web_api.py                    # 分代原子快照(current.json)、单飞加载锁、非阻塞执行与安全暂停
└── cli.py                        # backtest-quick / backtest / backtest-full / replay / sim-demo 入口
```

### 与真实撮合账本的耦合与安全隔离原则

- **唯一撮合与记账内核**：策略只能通过 `C2CExchangeService` 的 `create_buy_order`、`create_sell_order`、`cancel_buy_order`、`cancel_sell_order` 提交意图，交割走 `execute_settlement`，消费走 `consume_quota`，到期/降价/超时走 `advance_clock` 和 C++20 `matching_engine.hpp`。绝不另写简化撮合器、不用中间价假设成交、不直接 SQL 改账。
- **独立隔离账本**：每次仿真运行使用不冲突 ID（`uuid4().hex[:8]`）及独立磁盘 SQLite 目录，单写者连接严格串行写库，彻底隔离手动演示库 `data/c2c/tokenx_c2c.db`。
- **信息隔离与局部编号（v0.3.2 强化）**：
  - `Observation` 只读且深拷贝策略参数，不暴露 `service`、数据库、未来任务表或随机数状态；
  - 提前通知 `NotifiedTaskView` 仅传递任务 ID、产品、计划 `use_at_s`、可见价值与固定任务类型（`"WEEKLY_TASK"` / `"FIXED_TASK"`），真实耗量到 `TASK_USE` 处理完成后才记入本人 `realized_tasks`；
  - `Observation.lots` 严格按当前持有者过滤；`adapter.py` 通过 `make_opaque_local_lot_id(agent_id, internal_lot_id)` 为买方与卖方视图生成稳定、不含对手信息的局部编号 `LOT-<10HEX>`（并在 `execute_intent` 无损映射回卖方内部 `lot_id`），彻底消除通过 `SIMLOT-WS_02` 识别对手的泄漏，同时**保持内部 `lot_id`、交割随机子流、引擎排序与确定性重放完全不变**。
- **统一入场时间下界**：所有调度与执行路径强制校验 `ts >= agent.entry_time_s`，逐人记录 `entry_time_s`、`first_decision_s`、`first_trade_action_s` 与 `early_action_violations`。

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
| 版本与种子划分 | `ENGINE_VERSION = 0.3.2`；`config_version = sim-scenarios-v1.0` | 开发集 `7, 11, 23`；正式评估集 `1001..1030`（30 种子）；版本号与随机子流分离 |

---

## 3. 确定性随机子流、分代检查点与批量深度续跑

### 3.1 独立 SHA-256 随机子流（CRN）与代码内容指纹

- `rng.py` 通过 `SHA-256(master_seed | scenario_version | stream_tag | keys...)` 派生 64 位整数种子，完全独立于 Python `hash()`，不同 `PYTHONHASHSEED` 及串行/多进程下经济结果逐位一致。
- `compute_code_fingerprint()` 对全部影响仿真经济学、撮合、策略、记账与检查点恢复的 C++/Python/JSON 源码（v0.3.2 起含 `web_api.py`）计算 SHA-256（刻意排除文档、Web、输出路径与并行度）。

### 3.2 同步最小堆与固定同秒优先级

引擎每步推进至 `min(下一交易所内部事件, 下一外部事件, 目标时刻)`，同秒优先级严格固定为：

1. **优先级 0 — 交易所内部事件**：`advance_clock` 处理 `D+1` 超时、`Lb`/`Ls`/`E` 失效、预约降价 `T`（按整数基点定点价触发并记录 `best_bid_at_trigger_fen`）及其立即撮合；
2. **优先级 1 — 合法交割回执**：在 `t <= D` 且 `t < E` 时执行 `execute_settlement`；
3. **优先级 2 — 私有任务通知**：向主体揭示不含真实耗量的待办，仅在 `ts >= entry_time_s` 时安排同秒额外决策；
4. **优先级 3 — 外部冲击记录**；
5. **优先级 4 — 主体决策与报单**：同秒多主体按 `SHA-256(seed, scenario, "agent_order", ts, agent_id)` 稳定排序；
6. **优先级 5 — 零延迟交割回执**（覆盖 `D = t` 当秒成交当秒交割）；
7. **优先级 6 — 硬时刻 `use_at` 任务消费**：按最早到期单包足量调用 `consume_quota`，完毕后将真实耗量记入本人 `realized_tasks`；
8. **优先级 7 — 时间序列快照**。

### 3.3 分代原子快照检查点与单飞并发加载（v0.3.2）

- **分代快照 + `current.json` 原子发布**：`web_api.py` (`CHECKPOINT_VERSION = "v0.3.2-ckpt-1"`) 每次持久化先向新代目录 `generations/gXXXXXX/` 完整落盘 `meta.json`、`summary.json`、`checkpoint.json`、`live_book.json`、`events.json` 及各文件 SHA-256，最后原子替换 `current.json`。崩溃中断时不会出现跨代混读（如 `meta` 18:23 而 `live_book` 17:50），并完整保留上一有效代。
- **全状态摘要覆盖**：`checkpoint.json` 除时钟、事件游标、钱包与盘口外，强制校验 `scenarios_config_digest`、`strategy_params_digest`、`strategy_map` 及主体策略内部状态（`_last_action_s`、`_cancel_count`），即便尚无一次交易、仅改动 `buyer_budget_ratio` 也会被立即拒载并保留原盘文件。
- **单飞加载与严格写并发**：对同一 `run_id` 的并发首次冷加载使用按 `run_id` 细粒度单飞锁，确保只创建唯一 `ManagedRun` 与唯一 `write_lock`；竞争启动抢锁失败返回 `409 Conflict` 绝不虚报 `RUNNING`；`pause_run` 校验后台工作线程真正停稳后返回。旧版无分代清单目录以 `LEGACY_READONLY` 只读查看。
- **批量 `--resume` 深度校验**：续跑时禁止重复 JSON 键，按世界独立重建 `input_digest` 并对每条已完成记录复算主体/批次/交易/降价计数、`canonical_economic_digest` 与 `record_integrity_digest`，发现任意内容矛盾即非零退出且保留原目录。

---

## 4. 核心策略、定点折扣与三分账记账公式

### 4.1 8 个可解释量化策略（含 2 组消融，冻结参数不变）

- **买方**：`B0 (PASS)` 不采购；`B1 (FLAT)` 以网格最长时长（WEEKLY 8h / FIXED 6h）估值作单一上限、`H=2h`；`B2 (TERM)` 对网格各时长调用原始 `evaluate_quota` 生成 1–8 档阶梯；`B3 (ADAPTIVE)` 以 EWMA（`alpha=0.30`）与伪计数 `(1,2,1)` 在线估计需求与耗量并叠加风险折价 `lambda=0.5`（消融 `B3_L0` 取 `lambda=0.0`）。
- **卖方**：`S0 (HOLD)` 保留自用；`S1 (FIXED_ASK)` 按锚点（WEEKLY 1500 分 / FIXED 900 分）加跨实验固定个体偏移挂牌；`S2 (MARKDOWN)` 在距到期 150 分钟预约降至 70%（消融 `S2_D60` 降至 60%），统一采用整数基点公式 `max(1, init_price_fen * discount_bps // 10000)` 消除浮点舍入漂移；`S3 (RESERVE)` 基于自用保留底价 `C` 与近期可比成交报价动态定价。

### 4.2 三分账守恒恒等式

- **个人效用**：$U_i = (\text{final\_available}_i + \text{final\_frozen}_i - \text{initial\_cash}_i) + \text{completed\_task\_value}_i - \text{friction}_i$（终局 $\text{final\_frozen}_i = 0$）。
- **全市场福利**：$W = \sum U_{\text{buyers}} + \sum U_{\text{sellers}} \equiv \sum \text{completed\_task\_value}_i - \sum \text{friction}_i$。
- **批次物理守恒 (`lots.csv`)**：`initial_units == seller_self_consumed_units + buyer_task_consumed_units + shortage_external_loss_units + expired_units`（`WEEKLY bp` 与 `FIXED 点` 分列守恒）；**交割尝试表 (`trades.csv`)** 仅对 `SETTLED` 且持有人匹配的唯一成功行归属实付、摩擦、消费、任务价值与买方过期，非 `SETTLED` 行全部归零。

---

## 5. 可复现命令行、研究诊断与独立核验指南

```bash
# 1. 构建 C++20 扩展并运行全部 C++20 内核 + 82 项 Python/Node 自动化测试
make -B build-c2c-core
make test-c2c

# 2. 运行真实本地 HTTP 端到端验收（独立临时 SQLite，绝不污染演示账本）
make c2c-check      # v0.1 + v0.2 交易闭环 14 项
make sim-check      # v0.3.2 确定性案例、隔离、检查点与真实 HTTP 6 项

# 3. 运行配对回测（支持通过 BT_QUICK_DIR/BT_PRIMARY_DIR/BT_FULL_DIR 指定版本化目录）
make backtest-quick
make backtest
make backtest-full SIM_WORKERS=12

# 4. 生成第 5 节研究诊断 CSV/JSON、10,000 次补充区间及单列 30 轮 4h 稳健性对照
PYTHONPATH=src python3 scripts/analyze_v032_research.py \
  --primary data/c2c/backtests/v032-20261231T130607Z-40-primary \
  --full data/c2c/backtests/v032-20261231T130607Z-40-full \
  --robustness-out data/c2c/backtests/v032-20261231T130607Z-40-robustness-b1-4h \
  --out-dir data/c2c/backtests/v032-20261231T130607Z-40-research --workers 12

# 5. 独立审计三批回测全部 11 份文件、90/90 跨批一致性、不变性、4 笔案例重放及报告数表
PYTHONPATH=src python3 scripts/verify_backtests.py \
  --quick data/c2c/backtests/v032-20261231T130607Z-40-quick \
  --primary data/c2c/backtests/v032-20261231T130607Z-40-primary \
  --full data/c2c/backtests/v032-20261231T130607Z-40-full \
  --check-doc docs/BACKTEST_ZH.md

# 6. 精确重放任意单轮仿真
PYTHONPATH=src python3 -m tokenx.c2c.sim.cli replay \
  --preset standard --shock BASE --seed 1012 \
  --bg-buyer B2 --bg-seller S2 --target-agent ws_05 --target-strategy S2_D60

# 7. 启动含「仿真与回测」页签的离线中文交易终端（默认 http://127.0.0.1:8765）
make sim-demo
```

---

## 6. 两分钟课堂现场演示脚本（v0.3.2）

1. **0:00–0:30 分代检查点、非阻塞控制与局部编号隔离**：执行 `make sim-demo`，打开 `http://127.0.0.1:8765` → 第 6 页签 **「仿真与回测」**。选择 `BASE` / `demo (12人)` / `seed=7` / `B2+S2`，依次点击 **「新建并暂停」**、**「快进 +30m」** 与 **「后台跑完」**，展示按到期分组盘口、暂停与续跑无阻塞、以及成交表中实际支付与终局 `W(t)` 守恒 `✓`。
2. **0:30–1:10 个人决策对比与连续创建意图隔离**：点击 `wb_02` 切入 **「2. 个人决策」** 并运行同场景同侧对比；随后连续快速新建 `seed=11`，展示前端统一 `userIntentGen` 自动取消旧轮询并彻底清空旧轮面板，旧 `seed=7` 仍完整留存于历史下拉列表。
3. **1:10–2:00 配对回测核对、短包双侧分配与严谨推断边界**：切至 **「3. 配对比较与回测」**，选中 `v032-20261231T130607Z-40-full`（并可对照标注旧版徽标的 `v0.3`/`v0.3.1` 历史批次），现场展示：
   - 主检验 `B2 − B1 = +494.80 分`（2k `[+299.67, +677.47]` / 10k `[+299.57, +680.23]`，`22/4/4`）及事后分组机制（共同买入 `20` 对靠长包多赚任务价值 `+598.15`，仅 `B1` 买入 `10` 对避开 7 亏 3 盈）；
   - 全市场 `B1+S1` (`87/103` 短包亏损、买方人均 `-65.54`) → `B2+S2` (短包 `0` 成交) → `B3+S3` (`86` 短包以均价 `777.65` 重开、负效用降至 `13/86`、买方人均 `+426.96`) 的完整价格与福利重分配故事；
   - 强调 `BASE B3−B2`、`S3−S2` 跨零证据不足以及 `DEADLINE_RUSH`/`SELLER_RETURN` 冲击晚于 21 分钟锁单窗口的实验局限。
