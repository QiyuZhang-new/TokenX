# TokenX v0.4.0 多主体市场仿真手册（模拟数据）

> **边界与数据声明**：本文档及系统涉及的所有账户、资金、额度、任务到达率、耗量情景、报价锚点与交割延迟均为课程**离线合成模拟数据**，严禁接入真实模型 API、用户密钥、SSH 或真实支付服务；回测与仿真输出不得外推为任何真实 AI 套餐的收益保证。

---

## 1. 架构概览（`v0.1 → v0.4.0`）

TokenX 在完整保留 **v0.1** 现货交割闭环、**v0.2** C++20 跨期限双向撮合内核与 **v0.3–v0.3.2** `LEGACY` 市场位级兼容性的基础上，于 **`v0.4.0`** 实现了提交优先四阶段原子检查点与失败回滚、面向独立冻结协议的防冒充严格核验器、四波分层持续交易市场（**`DYNAMIC`**，含交易收盘与 18 小时消费尾窗、15 分钟盘中机会与冲击窗口监测）、个性化动态需求买方策略 **`B4`**（及 `B4_STATIC / B4_2H / B3_SHORT` 消融）与盘口动态卖方策略 **`S4`**（及 `S4_NOBOOK` 消融）。完整计划与冻结快照见 [V0.4_PLAN_ZH.md](V0.4_PLAN_ZH.md)，工程修复与策略数学推导见 [V0.4_FIXES_ZH.md](V0.4_FIXES_ZH.md)，7,464 轮完整研究分析见 [V0.4_RESULTS_ZH.md](V0.4_RESULTS_ZH.md)（历史修复留档：[V0.3.2_FIXES_ZH.md](V0.3.2_FIXES_ZH.md)、[V0.3.1_FIXES_ZH.md](V0.3.1_FIXES_ZH.md)）：

```text
src/tokenx/c2c/sim/
├── configs/
│   ├── scenarios_v1.json           # LEGACY 场景配置（sim-scenarios-v1.0，100% 兼容）
│   ├── scenarios_v2_dynamic.json   # DYNAMIC 四波持续市场配置（sim-scenarios-v2.0-dynamic）
│   ├── strategy_params_v1.json     # LEGACY 冻结策略参数（strategy-params-v1.0-frozen）
│   ├── strategy_params_v2.json     # DYNAMIC 冻结策略参数（strategy-params-v2.0-frozen）
│   └── experiment_protocol_v04.json # v0.4.0 独立冻结 8 批次 7,464 轮实验协议
├── rng.py                          # SHA-256 随机子流、核心代码内容指纹与原子写盘
├── scenario.py                     # 场景/主体/批次/任务/冲击/交割质量数据模型（双市场模式）
├── workload.py                     # 策略无关的合成世界生成器（LEGACY 与 DYNAMIC 分流 CRN）
├── adapter.py                      # 按持有者裁剪的只读 Observation + 局部 lot_id (LOT-<10HEX>)
├── engine.py                       # 最小堆事件引擎、TRADING_CLOSE (+9h) 收盘撤单与 15m 机会追踪
├── strategies.py                   # B0–B4 (+B1_4H/B3_L0/B3_SHORT/B4_STATIC/B4_2H) 与 S0–S4 (+S2_D60/S4_NOBOOK)
├── accounting.py                   # 三分账守恒、四期限字段、四种履约率、盘中/收盘后拆分与 15m 汇总
├── experiment.py                   # 8 种批次模式、世界缓存、10k 统一 Bootstrap、外部性与交互项分解
├── report.py                       # 自动生成中文 report.md
├── web_api.py                      # 四阶段 Commit-First 原子快照 (v0.4.0-ckpt-1)、故障回滚、幂等与并发 409
└── cli.py                          # backtest-quick/backtest/backtest-full/backtest-stage/backtest-v04-suite/replay/sim-demo
```

### 与真实撮合账本的耦合与安全隔离原则

- **唯一撮合与记账内核**：所有策略均仅能通过 `C2CExchangeService` 的下单/撤单接口与 C++20 `matching_engine.hpp` 交互，交割经 `execute_settlement`、消费经 `consume_quota`、超时/降价/到期经 `advance_clock`。绝不简化撮合、绝不直接 SQL 改账。
- **独立隔离账本**：每次仿真运行均使用独立磁盘 SQLite 文件与不冲突 `run_id`，彻底隔离默认手动演示库 `data/c2c/tokenx_c2c.db`。
- **信息隔离与零未来泄漏**：`Observation` 深拷贝只读；提前通知仅暴露任务时刻与可见价值，真实耗量在 `TASK_USE` 执行后才记入本人 `realized_tasks`；买卖双方看到的批次编号经局部映射为 `LOT-<10HEX>` 隐藏对手身份；同一观察下改变未来随机事件或未来任务不影响当刻策略决定；严禁按用户编号或种子写策略分支。

---

## 2. 双市场模式对比（`LEGACY` vs `DYNAMIC`）

| 维度 | `LEGACY` (`sim-scenarios-v1.0`) | `DYNAMIC` (`sim-scenarios-v2.0-dynamic`) |
|---|---|---|
| 市场规模预设 | `demo (12)` / `standard (24)` / `stress (60)` | 同左（`standard`: WEEKLY 买8/卖8，FIXED 买4/卖4） |
| 主体入场分布 | 集中于开场 `0–20 分钟` | 四波分层随机入场：`[0,20m]`、`[2h,3h]`、`[4.5h,5.5h]`、`[7h,8h]`（身份不绑定波次） |
| 卖家初始资产 | 开场铸造，`E = 开场 + {3,5,9}h` | `available_at_s = entry_time_s`，`E = entry_time_s + {3,5,9}h`，未入场不可见且不可续期 |
| 交易截止 / 消费截止 | `9h` / `9h`（保持原时间语义） | **`+9h` `TRADING_CLOSE`** 撤销解冻未锁挂单、禁止新单；**`+18h` 消费尾窗**，已购与自有批次消费至原到期时刻 |
| 期限字段追踪 | 初始期限、保证期限 `R` | 全量记录 `entry_term_s`、`lock_remaining_s`、`guaranteed_remaining_s`、`post_settlement_usable_s` |
| 盘中机会与冲击遥测 | 汇总统计 | 每 15 分钟（36 桶 `intraday_15m.csv`）真实事前/事后机会分类 + `shock_windows.csv`（全市场 & 受冲击主体前/中/后） |
| 策略集合 | `B0–B3 (+B1_4H, B3_L0)`、`S0–S3 (+S2_D60)` | 全部旧策略 + **`B4 / B4_STATIC / B4_2H / B3_SHORT`** 与 **`S4 / S4_NOBOOK`**（17 臂矩阵） |
| 统计推断规则 | 保留原 2,000 次固定子流规则（兼容旧基线） | 统一 `random.Random(20261231)` 10,000 次重采样，0 基下标 `[249]/[9749]`；`P10` 取 `floor(0.1*(n-1))` |

---

## 3. 四阶段提交优先检查点与并发恢复（`v0.4.0-ckpt-1`）

`web_api.py` 彻底修复了旧版快照提交前已污染内存状态的问题：

1. **Staging**：先向 `.staging_gXXXXXX/` 写出并计算 `meta.json`、`checkpoint.json`、`summary.json`、`sim_events.jsonl`、`decisions.jsonl`、`tasks.jsonl`、`receipts.jsonl` 全部 7 份文件的 SHA-256 与记录条数；
2. **Atomic Commit**：原子重命名为 `generations/gXXXXXX/`，再原子替换绑定 `run_id`、`generation`、全清单摘要与记录数的 `current.json`；
3. **Memory Publish**：仅在 `current.json` 提交成功后才更新内存可见状态；若提交前抛出 `OSError` 等异常，立即丢弃已推进的内存引擎并从最后已确认代重载，确保同进程重试严格只前进一次；
4. **Compat Copy Fault Tolerance**：提交后顶层兼容副本写入失败仅记 `compat_copy_warning`，不触发回滚或误导重放；
5. **并发、幂等与严格解析**：`step_run` / `advance_run` 支持 `Idempotency-Key`；并发写入返回 `HTTP 409`；`pause_run` 确保后台线程彻底停稳后返回；任一清单声明文件缺失、截断、损坏或混代即显式报错（绝不静默返回空事件或空摘要）。旧版无 `v0.4.0-ckpt-1` 清单的运行目录保持只读兼容。

---

## 4. 策略家族与守恒口径速览

- **买方策略**：
  - `B0 (PASS)` 不采购；`B1 / B1_4H` 固定锚点单档；`B2 (TERM)` 静态分档；`B3 / B3_L0 / B3_SHORT` 在线 EWMA + 风险折价；
  - **`B4 (DYNAMIC)`**：个体冷启动先验 + 短/长窗收缩需求估计（隐藏未来耗量）→ 现实交割等待（`120s`）增量单包容量模拟 $\Delta V_s(h)$ → 下行风险惩罚（`λ=0.45`）与非负等待机会价值 $W_{\text{wait}}(h) = \max(0, O_{\text{base}} - V_{\text{miss}}) \ge 0$（杜绝任务双重计入）→ 扩展网格（`0.5/1/2/4/8h` 或 `6h`）后缀最小单调化与首档 $H$ 上移重检；消融 **`B4_STATIC`**（统一合约先验）、**`B4_2H`**（恢复 `2h` 网格）。
- **卖方策略**：
  - `S0 (HOLD)` 保留自用；`S1` 固定锚点；`S2 / S2_D60` 整数基点定点七折/六折降价；`S3 (RESERVE)` 自持底价；
  - **`S4 (DYNAMIC)`**：按批次确切到期时刻 $E$ 读取合法投影买盘 `public_bids_by_expiry[E]`，在同一整数分单位下比较保留自用 $U_{\text{keep}}$、立即触价 $U_{\text{take}} = \text{best\_bid}$ 与耐心挂牌 $U_{\text{wait}}(p) = q(p)\cdot p + (1-q(p))\cdot V_{\text{cont}}$（显式标注为启发式指数价差成交模型 `heuristic_exponential_gap_v1`，按绝对剩余期限折算参考价并扣除挂单冻结阻塞自用）；消融 **`S4_NOBOOK`** 关闭一切实时盘口特征。
- **三分账守恒**：
  - 个人净效用 $U_i = (\text{final\_available}_i + \text{final\_frozen}_i - \text{initial\_cash}_i) + \text{completed\_task\_value}_i - \text{friction}_i$（终局 `final_frozen = 0`）；
  - 全市场福利 $W = \sum U_{\text{buyers}} + \sum U_{\text{sellers}} \equiv \sum \text{completed\_task\_value}_i - \sum \text{friction}_i$；
  - 批次守恒 `lots.csv`：`initial_units == seller_self + buyer_task + shortage_external_loss + expired`（`WEEKLY bp` 与 `FIXED 点` 严格分列）；交割尝试表 `trades.csv` 非 `SETTLED` 行实付、摩擦、消费、任务价值与买方过期严格归零。

---

## 5. 可复现命令行与一键验收指南

```bash
# 1. 构建 C++20 扩展并运行 C++20 内核 + 全部 109 项自动化测试
make -B build-c2c-core
make test-c2c

# 2. 运行真实本地 HTTP 端到端验收（独立临时 SQLite，不触碰 data/c2c/tokenx_c2c.db）
make c2c-check      # v0.1 + v0.2 交易闭环 14 项
make sim-check      # v0.4.0 确定性案例、隔离、检查点与 LEGACY/DYNAMIC 真实 HTTP 验收

# 3. 运行单阶段或全量 8 批次 7,464 轮正式实验（支持 --workers、--out-dir 与 --resume）
make backtest-dynamic-quick SIM_WORKERS=12
make backtest-v04-suite SIM_WORKERS=12 BT_V04_DIR=data/c2c/backtests/v040_suite
# 或直接按阶段执行：
PYTHONPATH=src python3 -m tokenx.c2c.sim.cli backtest-stage \
  --stage dynamic_val_3001_3120 --preset standard --workers 12 \
  --out-dir data/c2c/backtests/v040_val_3001_3120

# 4. 严格协议独立核验全部 8 批次（含历史 v0.3.1/v0.3.2 只读对账与全不变性重放）
PYTHONPATH=src python3 scripts/verify_backtests.py \
  --v04-suite-root data/c2c/backtests/v040-20261231T1532Z-suite \
  --strict-protocol src/tokenx/c2c/sim/configs/experiment_protocol_v04.json \
  --v031-full data/c2c/backtests/v031-20261231T114223Z-40-full \
  --v032-full data/c2c/backtests/v032-20261231T130607Z-40-full \
  --out data/c2c/backtests/v040-20261231T1532Z-verify.json

# 5. 生成全量研究统计 JSON/CSV 与五条自动挑选案例
PYTHONPATH=src python3 scripts/analyze_v04_research.py \
  --suite-root data/c2c/backtests/v040-20261231T1532Z-suite \
  --out-dir data/c2c/backtests/v040-20261231T1532Z-research

# 6. 打包不含数据库/密钥/构建缓存的独立第三方复核压缩包
PYTHONPATH=src python3 scripts/build_v04_evidence_zip.py \
  --suite-root data/c2c/backtests/v040-20261231T1532Z-suite \
  --research-dir data/c2c/backtests/v040-20261231T1532Z-research \
  --verify-json data/c2c/backtests/v040-20261231T1532Z-verify.json \
  --out-zip data/c2c/backtests/v040-20261231T1532Z-evidence.zip

# 7. 启动含「仿真与回测」v0.4.0 页签的离线中文交易终端（默认 http://127.0.0.1:8765）
make sim-demo
```

完整课堂 5–8 分钟演示脚本与可复现真实种子见 [docs/CLASSROOM_DEMO_ZH.md](CLASSROOM_DEMO_ZH.md)。
