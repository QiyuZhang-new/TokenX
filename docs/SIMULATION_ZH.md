# TokenX v0.4.2 多主体市场仿真手册（模拟数据）

> **边界与数据声明**：本文档及系统涉及的所有账户、资金、额度、任务到达率、耗量情景、报价锚点与交割延迟均为课程**离线合成模拟数据**，严禁接入真实模型 API、用户密钥、SSH 或真实支付服务；回测与仿真输出不得外推为任何真实 AI 套餐的收益保证。

---

## 1. 架构概览（`v0.1 → v0.4.2`）

TokenX 在完整保留 **v0.1** 现货交割闭环、**v0.2** C++20 跨期限双向撮合内核、**v0.3–v0.3.2** `LEGACY` 位级兼容性、**v0.4.0** `DYNAMIC` 四波持续交易市场与 `B4/S4` 经济模型、以及 **v0.4.1** `B4` 消融与 `D1–D4` 分布变化实验的基础上，于 **`v0.4.2`** 完成了四类工程缺陷修复（后台实验原子登记与提交点绑定幂等 `v0.4.2-expjob-1`、严格套件 CLI/Makefile 与原子 `suite_manifest.json` `v0.4.2-suite-1`、抗重算摘要攻击的断点只读语义核验 `v0.4.2-prog-1`、以及覆盖动态表/汇总/文档表/研究 JSON 与 74+128 轨迹的独立严格核验器），正式新增可持久化买方策略 **`B4_1H`** 并将 E 组（576 轮）纳入统一冻结协议，完成了 **A–E 共 5 组 12 批次 16,944 轮**正式实验 + **74 次**额外轨迹重放 + **128 条** D4 正式轨迹提取。

- 冻结研究协议与快照：[V0.4.2_PLAN_ZH.md](V0.4.2_PLAN_ZH.md)
- 四类缺陷复现、架构级修复与回归测试：[V0.4.2_FIXES_ZH.md](V0.4.2_FIXES_ZH.md)
- 16,944 轮 + 74/128 轨迹完整研究结论与 E×D 三问拆解：[V0.4.2_RESULTS_ZH.md](V0.4.2_RESULTS_ZH.md)
- 历史版本归档：[V0.4.1_RESULTS_ZH.md](V0.4.1_RESULTS_ZH.md)、[V0.4_RESULTS_ZH.md](V0.4_RESULTS_ZH.md)、[BACKTEST_ZH.md](BACKTEST_ZH.md)、[V0.3.2_FIXES_ZH.md](V0.3.2_FIXES_ZH.md)、[V0.3.1_FIXES_ZH.md](V0.3.1_FIXES_ZH.md)

```text
src/tokenx/c2c/sim/
├── configs/
│   ├── scenarios_v1.json             # LEGACY 冻结场景（sim-scenarios-v1.0，零改动）
│   ├── scenarios_v2_dynamic.json     # DYNAMIC 冻结场景（sim-scenarios-v2.0-dynamic，零改动）
│   ├── strategy_params_v1.json       # LEGACY 冻结策略参数（strategy-params-v1.0-frozen，零改动）
│   ├── strategy_params_v2.json       # DYNAMIC 冻结策略参数（strategy-params-v2.0-frozen，零改动）
│   ├── experiment_protocol_v04.json  # v0.4.0 冻结 8 批次 7,464 轮协议（只读保留）
│   ├── experiment_protocol_v041.json # v0.4.1 冻结 11 批次 16,368 轮协议（只读保留）
│   └── experiment_protocol_v042.json # v0.4.2 冻结 5 组 12 批次 16,944 轮协议（v0.4.2-protocol-1）
├── rng.py                            # ENGINE_VERSION=0.4.2、SUITE/PROGRESS 版本、代码指纹与分析脚本校验和
├── scenario.py                       # 双市场模型与 v0.4 / v0.4.1 / v0.4.2 协议加载器
├── workload.py                       # 策略无关世界生成器 + apply_world_intervention (v041-intervention-v1)
├── adapter.py                        # 按持有者裁剪只读 Observation + 局部 lot_id (LOT-<10HEX>)
├── engine.py                         # 最小堆事件引擎、TRADING_CLOSE (+9h)、buyer_order_delay_s 与 15m 机会追踪
├── strategies.py                     # B0–B4 (+B4_1H/2H/STATIC/PRIOR_ONLY/UNIFORM_START/HOLD_RATE/NO_WAIT) 与 S0–S4 (+S4_NOBOOK)
├── accounting.py                     # 三分账守恒、order_intervals 原始证据（含 matched_tier_details）与断点语义核验
├── experiment.py                     # 内容哈希世界缓存、v0.4.2-prog-1 只读语义断点守卫、A–E 五组编排与 10k Bootstrap
├── report.py                         # 自动生成中文 report.md（含 C 组五情景主检验、D 组与 E 组 9 臂汇总）
├── web_api.py                        # Commit-First 运行快照 + 原子后台实验登记表 (.experiment_jobs/) 与重启对账
└── cli.py                            # backtest-v042-suite / backtest-v041-suite / backtest-v04-suite / replay / sim-demo
```

---

## 2. 双市场模式与 v0.4.2 工程安全边界

| 维度 | `LEGACY` (`sim-scenarios-v1.0`) | `DYNAMIC` (`sim-scenarios-v2.0-dynamic`) |
|---|---|---|
| 市场规模预设 | `demo (12)` / `standard (24)` / `stress (60)` | 同左（`standard`: WEEKLY 买8/卖8，FIXED 买4/卖4） |
| 主体入场分布 | 集中于开场 `0–20 分钟` | 四波分层随机入场：`[0,20m]`、`[2h,3h]`、`[4.5h,5.5h]`、`[7h,8h]`（身份不绑定波次） |
| 交易收盘 / 消费尾窗 | `9h` / `9h` | **`+9h` `TRADING_CLOSE`** 撤单解冻、禁止新单；**`+18h` 消费尾窗**，消费至原到期时刻 |
| 策略集合 | `B0–B3 (+B1_4H, B3_L0)`、`S0–S3 (+S2_D60)` | 全部旧策略 + `B4/B4_1H/B4_2H/B4_STATIC/B4_PRIOR_ONLY/B4_UNIFORM_START/B4_HOLD_RATE/B4_NO_WAIT/B3_SHORT` 与 `S4/S4_NOBOOK` |
| 断点与套件保护 | `validate_batch_resume_readonly` | `v0.4.2-prog-1` 只读语义核验抗重算摘要 + `v0.4.2-suite-1` 原子 `suite_manifest.json` 预检先于写入 |
| 后台实验任务幂等 | — | `v0.4.2-expjob-1` `.experiment_jobs/` 原子登记表、提交点绑定、`worker_token` 防陈旧写回、冷重启自愈与导出 `409` 门禁 |

- **进程模型边界**：支持单进程多线程并发（Starlette/Uvicorn + `SimManager` 细粒度锁）与同机磁盘持久化冷重启自愈；不支持多 OS 进程同时写入同一 `sim_runs/` 或 `backtests/` 目录。
- **信息隔离与账本保护**：`Observation` 按持有者裁剪且以局部 `LOT-<10HEX>` 隐藏对手身份；所有仿真运行使用独立 SQLite 文件，绝不创建或污染 `data/c2c/tokenx_c2c.db`。

---

## 3. 完整复现与独立验收命令手册

```bash
# 1. 构建 C++20 扩展并运行 C++20 内核 + 全部 142 项 Python/Node 自动化测试
make -B build-c2c-core
make test-c2c

# 2. 静态语法与真实本地 HTTP 端到端验收（独立临时 SQLite，绝不触碰 data/c2c/tokenx_c2c.db）
for js in web/dist/assets/*.js; do node --check "$js"; done
make c2c-check      # v0.1 + v0.2 交易闭环 14 项
make sim-check      # v0.4.2 确定性案例、隔离、检查点、幂等、导出与 HTTP 验收

# 3. 新目录一键全量复现（构建→测试→冻结→16,944 轮实跑→74/128 轨迹与研究分析→严格核验→打包→解压自检）
SIM_WORKERS=12 bash scripts/reproduce_v042.sh

# 4. 单跑 E 组（576 轮）或合法中断套件安全续跑（必须先存在通过预检的 suite_manifest.json）
make backtest-v042-suite SIM_WORKERS=8 BT_V042_ONLY=E BT_V042_DIR=data/c2c/backtests/v042-group-e-only
make backtest-v042-suite SIM_WORKERS=12 BT_RESUME=1 BT_V042_DIR=<EXISTING_SUITE_DIR>

# 5. 单独只读复算研究表、74 次重放与 128 条 D4 轨迹（不修改任何批次原始产物）
PYTHONPATH=src python3 scripts/analyze_v042_research.py \
  --suite-root <SUITE_DIR> --out-dir <SUITE_DIR>/analysis \
  --ref-576 TokenX-v0.4.2-Reference-576.csv

# 6. 单独只读严格协议核验（开启历史跨版本对账、附录 A/B、Reference-576、文档结构化表格与全不变性）
PYTHONPATH=src python3 scripts/verify_backtests.py \
  --v042-suite-root <SUITE_DIR> \
  --strict-protocol src/tokenx/c2c/sim/configs/experiment_protocol_v042.json \
  --v041-suite data/c2c/backtests/v041-20270101T0820Z-suite \
  --v040-suite data/c2c/backtests/v040-20261231T1532Z-suite \
  --v031-full data/c2c/backtests/v031-20261231T114223Z-40-full \
  --v032-full data/c2c/backtests/v032-20261231T130607Z-40-full \
  --ref-576 TokenX-v0.4.2-Reference-576.csv \
  --check-appendix-digests \
  --check-doc docs/V0.4.2_RESULTS_ZH.md \
  --strict-doc \
  --out <SUITE_DIR>/verify_v042_suite.json

# 7. 启动含「仿真与回测」v0.4.2 页签的离线中文交易终端（默认 http://127.0.0.1:8765）
make sim-demo
```

完整课堂演示脚本与可复现真实种子见 [CLASSROOM_DEMO_ZH.md](CLASSROOM_DEMO_ZH.md)。
