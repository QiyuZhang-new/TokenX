# TokenX v0.4.1 多主体市场仿真手册（模拟数据）

> **边界与数据声明**：本文档及系统涉及的所有账户、资金、额度、任务到达率、耗量情景、报价锚点与交割延迟均为课程**离线合成模拟数据**，严禁接入真实模型 API、用户密钥、SSH 或真实支付服务；回测与仿真输出不得外推为任何真实 AI 套餐的收益保证。

---

## 1. 架构概览（`v0.1 → v0.4.1`）

TokenX 在完整保留 **v0.1** 现货交割闭环、**v0.2** C++20 跨期限双向撮合内核、**v0.3–v0.3.2** `LEGACY` 位级兼容性与 **v0.4.0** `DYNAMIC` 四波持续交易市场与 `B4/S4` 经济模型的基础上，于 **`v0.4.1`** 完成了三类核心工程缺陷修复（动态断点全字段只读守卫与真正独立的严格核验器、提交点绑定幂等回执与不可撕裂单代原子导出、内容摘要隔离的世界蓝图缓存），正式注册了 4 项可持久化 `B4` 消融变体（`B4_PRIOR_ONLY` / `B4_UNIFORM_START` / `B4_HOLD_RATE` / `B4_NO_WAIT`）与独立干预引擎（`D1–D4` 分布变化实验），细化了严格时序另购归宿、盘中 15 分钟分箱/价差与受影响主体自身窗口暴露口径，并执行了 4 组 11 批次共 **16,368 轮**正式实验与 **74 次**额外轨迹重放。

- 冻结研究协议与实验前快照：[V0.4.1_PLAN_ZH.md](V0.4.1_PLAN_ZH.md)
- 工程缺陷修复前复现、修复设计与回归测试：[V0.4.1_FIXES_ZH.md](V0.4.1_FIXES_ZH.md)
- 16,368 轮正式回测 + 74 次轨迹重放完整研究结论与口径更正：[V0.4.1_RESULTS_ZH.md](V0.4.1_RESULTS_ZH.md)
- 历史版本归档：[V0.4_PLAN_ZH.md](V0.4_PLAN_ZH.md)、[V0.4_FIXES_ZH.md](V0.4_FIXES_ZH.md)、[V0.4_RESULTS_ZH.md](V0.4_RESULTS_ZH.md)、[BACKTEST_ZH.md](BACKTEST_ZH.md)、[V0.3.2_FIXES_ZH.md](V0.3.2_FIXES_ZH.md)、[V0.3.1_FIXES_ZH.md](V0.3.1_FIXES_ZH.md)

```text
src/tokenx/c2c/sim/
├── configs/
│   ├── scenarios_v1.json             # LEGACY 冻结场景（sim-scenarios-v1.0，零改动）
│   ├── scenarios_v2_dynamic.json     # DYNAMIC 冻结场景（sim-scenarios-v2.0-dynamic，零改动）
│   ├── strategy_params_v1.json       # LEGACY 冻结策略参数（strategy-params-v1.0-frozen，零改动）
│   ├── strategy_params_v2.json       # DYNAMIC 冻结策略参数（strategy-params-v2.0-frozen，零改动）
│   ├── experiment_protocol_v04.json  # v0.4.0 冻结 8 批次 7,464 轮协议（只读保留）
│   └── experiment_protocol_v041.json # v0.4.1 冻结 4 组 11 批次 16,368 轮协议（v0.4.1-protocol-1）
├── rng.py                            # ENGINE_VERSION=0.4.1、经济随机子流隔离、代码指纹与分析脚本校验和
├── scenario.py                       # 双市场模型与 v0.4.1 协议加载器
├── workload.py                       # 策略无关世界生成器 + apply_world_intervention (v041-intervention-v1)
├── adapter.py                        # 按持有者裁剪只读 Observation + 局部 lot_id (LOT-<10HEX>)
├── engine.py                         # 最小堆事件引擎、TRADING_CLOSE (+9h)、buyer_order_delay_s 与 15m 机会追踪
├── strategies.py                     # B0–B4 + 全部消融 (B4_PRIOR_ONLY/UNIFORM_START/HOLD_RATE/NO_WAIT/STATIC/2H) 与 S0–S4 (+S4_NOBOOK)
├── accounting.py                     # 三分账守恒、format_term_label_s、严格时序重试、分离分箱/价差、受影响主体自身窗口暴露
├── experiment.py                     # 内容哈希世界缓存、v0.4.1-prog-1 只读断点守卫、A/B/C/D 四组编排与 10k 95%/99% Bootstrap
├── report.py                         # 自动生成中文 report.md（含 C 组五情景主检验、Bonferroni 99% 与 D 组汇总）
├── web_api.py                        # Commit-First 原子快照 (v0.4.1-ckpt-1)、随代提交幂等回执、不可撕裂导出与嵌套套件浏览
└── cli.py                            # backtest-v041-suite / backtest-v04-suite / backtest-stage / replay / sim-demo
```

### 与真实撮合账本的耦合与安全隔离原则

- **唯一撮合与记账内核**：所有策略均仅能通过 `C2CExchangeService` 的下单/撤单接口与 C++20 `matching_engine.hpp` 交互，交割经 `execute_settlement`、消费经 `consume_quota`、超时/降价/到期经 `advance_clock`。绝不简化撮合、绝不直接 SQL 改账。
- **独立隔离账本**：每次仿真运行均使用独立磁盘 SQLite 文件与不冲突 `run_id`，彻底隔离默认手动演示库 `data/c2c/tokenx_c2c.db`。
- **信息隔离与零未来泄漏**：`Observation` 深拷贝只读；提前通知仅暴露任务时刻与可见价值，真实耗量在 `TASK_USE` 执行后才记入本人 `realized_tasks`；买卖双方看到的批次编号经局部映射为 `LOT-<10HEX>` 隐藏对手身份；同一观察下改变未来随机事件或未来任务不影响当刻策略决定；严禁按用户编号或种子写策略分支。

---

## 2. 双市场模式与 v0.4.1 新增实验维度

| 维度 | `LEGACY` (`sim-scenarios-v1.0`) | `DYNAMIC` (`sim-scenarios-v2.0-dynamic`) |
|---|---|---|
| 市场规模预设 | `demo (12)` / `standard (24)` / `stress (60)` | 同左（`standard`: WEEKLY 买8/卖8，FIXED 买4/卖4） |
| 主体入场分布 | 集中于开场 `0–20 分钟` | 四波分层随机入场：`[0,20m]`、`[2h,3h]`、`[4.5h,5.5h]`、`[7h,8h]`（身份不绑定波次） |
| 卖家初始资产 | 开场铸造，`E = 开场 + {3,5,9}h` | `available_at_s = entry_time_s`，`E = entry_time_s + {3,5,9}h`（D3 超短包干预替换为 `3600s/5400s`），不可续期 |
| 交易收盘 / 消费尾窗 | `9h` / `9h`（保持原时间语义） | **`+9h` `TRADING_CLOSE`** 撤单解冻、禁止新单；**`+18h` 消费尾窗**，已购与自有批次消费至原到期时刻 |
| 期限字段追踪 | 初始期限、保证期限 `R` | 全量精确记录 `entry_term_s`（含 `1.5h` 精确标签）、`lock_remaining_s`、`guaranteed_remaining_s`、`post_settlement_usable_s` |
| 盘中机会与冲击遥测 | 汇总统计 | 36 桶 `intraday_15m.csv`（分离累计/行动/有资格/在簿人数、含零与未交叉价差样本数与零值数）+ `shock_windows.csv`（市场/受影响主体前中后）+ 逐事件 `opportunity_events`/`order_intervals` |
| 策略集合 | `B0–B3 (+B1_4H, B3_L0)`、`S0–S3 (+S2_D60)` | 全部旧策略 + `B4/B4_STATIC/B4_2H/B3_SHORT/S4/S4_NOBOOK` + v0.4.1 四项消融 **`B4_PRIOR_ONLY` / `B4_UNIFORM_START` / `B4_HOLD_RATE` / `B4_NO_WAIT`** |
| 统计推断规则 | A 组保留原协议口径（兼容基线） | B/C/D 逐种子配对，`random.Random(20261231)` 10,000 次重抽，95% `[249]/[9749]`、Bonferroni 99% `[49]/[9949]`、`P10 = floor(0.1*(n-1))` |

---

## 3. 提交点绑定幂等与不可撕裂导出（`v0.4.1-ckpt-1`）

`web_api.py` 在 v0.4.0 四阶段提交优先协议基础上进一步闭合了幂等与导出竞争窗口：

1. **Staging + 幂等回执随代落盘**：`.staging_gXXXXXX/` 同时写入 `meta.json`、`checkpoint.json`、`summary.json`、`sim_events.jsonl`、`decisions.jsonl`、`tasks.jsonl`、`receipts.jsonl` 与 **`idempotency_receipts.json`**（保留最近 256 条回执，绑定 `op/scope/key/payload_sha256/committed_generation/response`），随 `current.json` 原子发布；
2. **启动索引重建与缓存容错**：冷启动直接从各运行目录已提交的 `current.json` 重建幂等索引，独立 `_idempotency.json` 仅作可选缓存，删除或写失败不影响同键去重与重试；
3. **互斥槽位与并发保障**：同键同载仅执行一次（并发请求等待并复用提交结果），同键异载返回 `409 ConflictError`，不同写入竞争返回 `409`，`create_run` 与 `start_experiment_background` 均支持幂等去重；
4. **不可撕裂单代导出**：`export_run_bundle` 与 `get_agent_detail` 从单一确认代快照一次性读取全部字段，并标注 `snapshot_generation`、`snapshot_is_live_interim`、`persisted_state_confirmed` 与 `preview_truncation`；
5. **支持的进程模型与故障边界**：支持单进程多线程并发（Starlette/Uvicorn + `SimManager` 细粒度锁）与同机磁盘持久化重启恢复；不支持多 OS 进程同时写入同一 `sim_runs/` 目录。

---

## 4. 可复现命令行与一键验收指南

```bash
# 1. 构建 C++20 扩展并运行 C++20 内核 + 全部 124 项自动化测试
make -B build-c2c-core
make test-c2c

# 2. 静态语法与真实本地 HTTP 端到端验收（独立临时 SQLite，绝不触碰 data/c2c/tokenx_c2c.db）
node --check web/dist/assets/*.js
make c2c-check      # v0.1 + v0.2 交易闭环 14 项
make sim-check      # v0.4.1 确定性案例、隔离、检查点、幂等、导出与 HTTP 验收

# 3. 一键执行完整 v0.4.1 四组 11 批次（16,368 轮，支持 --only、--workers、--resume）
make backtest-v041-suite SIM_WORKERS=12 BT_V041_DIR=data/c2c/backtests/v041_suite
# 或直接调用 CLI（支持单组运行与安全断点续跑）：
PYTHONPATH=src python3 -m tokenx.c2c.sim.cli backtest-v041-suite \
  --preset standard --workers 12 --only A,B,C,D \
  --out-dir data/c2c/backtests/v041-20270101T0820Z-suite

# 4. 执行 74 次额外轨迹重放与全量研究统计（含附录 7 组 SHA-256 独立对账）
PYTHONPATH=src python3 scripts/analyze_v041_research.py \
  --suite-root data/c2c/backtests/v041-20270101T0820Z-suite \
  --out-dir data/c2c/backtests/v041-20270101T0820Z-suite/analysis

# 5. 全量独立严格协议核验（不跳过不变性、含跨版本历史对账、附录摘要与严格文档表核验）
PYTHONPATH=src python3 scripts/verify_backtests.py \
  --v041-suite-root data/c2c/backtests/v041-20270101T0820Z-suite \
  --strict-protocol src/tokenx/c2c/sim/configs/experiment_protocol_v041.json \
  --v031-full data/c2c/backtests/v031-20261231T114223Z-40-full \
  --v032-full data/c2c/backtests/v032-20261231T130607Z-40-full \
  --v040-suite data/c2c/backtests/v040-20261231T1532Z-suite \
  --check-appendix-digests \
  --check-doc docs/V0.4.1_RESULTS_ZH.md \
  --strict-doc \
  --out data/c2c/backtests/v041-20270101T0820Z-suite/verify_v041_suite.json

# 6. 生成可供第三方独立复核的证据压缩包（自动排除 .db/.so/密钥与绝对路径）
PYTHONPATH=src python3 scripts/build_v041_evidence_zip.py \
  --suite-root data/c2c/backtests/v041-20270101T0820Z-suite \
  --analysis-dir data/c2c/backtests/v041-20270101T0820Z-suite/analysis \
  --verify-json data/c2c/backtests/v041-20270101T0820Z-suite/verify_v041_suite.json \
  --test-logs-dir data/c2c/backtests/v041-20270101T0820Z-suite/test_logs \
  --out-zip data/c2c/backtests/v041-20270101T0820Z-evidence.zip

# 7. 启动含「仿真与回测」v0.4.1 页签的离线中文交易终端（默认 http://127.0.0.1:8765）
make sim-demo
```

完整课堂演示脚本与可复现真实种子见 [docs/CLASSROOM_DEMO_ZH.md](CLASSROOM_DEMO_ZH.md)。
