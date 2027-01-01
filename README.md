# TokenX v0.4.1 — AI 套餐剩余额度模拟交易、持续多主体仿真与量化回测系统

北京大学《当代量化交易系统的原理与实现》课程大作业项目。

TokenX 是纯离线、面向个人消费者的 AI 模型套餐剩余额度 C2C 现货交易与多主体量化研究平台，按版本清晰演进：
- **v0.1**：整包现货交易、独立估值曲线、临期交割 7 项核验与 SQLite `BEGIN IMMEDIATE` 账本守恒闭环。
- **v0.2**：买方 1–8 档按剩余可用时间阶梯限价委托、C++20 跨期限连续自动撮合、卖方一次临期自动降价与事件驱动模拟时钟。
- **v0.3–v0.3.2**：基于真实 `C2CExchangeService` 与 C++20 撮合内核的 `LEGACY` 多主体事件驱动仿真、`B0–B3` / `S0–S3` 策略与消融、三分账守恒（`lots.csv` + `trades.csv`）、整数基点定点折扣与局部批次号隐藏（历史文档：[docs/V0.3.2_FIXES_ZH.md](docs/V0.3.2_FIXES_ZH.md)、[docs/V0.3.1_FIXES_ZH.md](docs/V0.3.1_FIXES_ZH.md)）。
- **v0.4.0**：Commit-First 四阶段原子快照、`DYNAMIC` 四波持续交易市场（`+9h` 收盘撤单 + `+18h` 消费尾窗）、个性化动态买方策略 `B4` 与盘口动态卖方策略 `S4`，以及 8 批次 7,464 轮实验（归档文档：[docs/V0.4_PLAN_ZH.md](docs/V0.4_PLAN_ZH.md)、[docs/V0.4_FIXES_ZH.md](docs/V0.4_FIXES_ZH.md)、[docs/V0.4_RESULTS_ZH.md](docs/V0.4_RESULTS_ZH.md)）。
- **v0.4.1（当前版本）**：
  1. **先复现再修复三类工程缺陷**（[docs/V0.4.1_FIXES_ZH.md](docs/V0.4.1_FIXES_ZH.md)）：
     - 动态断点全字段只读守卫 (`v0.4.1-prog-1`) 与真正独立的严格核验器（去生产构造依赖、核验 `intraday_15m.csv`/`shock_windows.csv`/主检验/DiD/`report.md`/结构化文档表、历史差异直通退出码）；
     - 提交点绑定幂等回执 (`v0.4.1-ckpt-1` `idempotency_receipts.json`)、启动索引重建与不可撕裂单代原子导出；
     - 按规范化配置内容哈希与环境参数隔离的世界蓝图缓存与可变对象隔离；
  2. **诊断策略、外生干预与细化口径**：正式注册 `B4_PRIOR_ONLY`、`B4_UNIFORM_START`、`B4_HOLD_RATE`、`B4_NO_WAIT` 四项消融变体；新增 D 组外生干预引擎 `v041-intervention-v1`（`D1` 错误先验、`D2` 供需失衡、`D3` 超短包 `3600s/5400s`、`D4` 延迟买盘 `3600s`）；细化严格时序另购、分离盘中分箱/价差与受影响主体自身窗口暴露；
  3. **全量 4 组 11 批次 16,368 轮正式实验 + 74 次额外轨迹重放**（冻结计划 [docs/V0.4.1_PLAN_ZH.md](docs/V0.4.1_PLAN_ZH.md)，完整结论 **[docs/V0.4.1_RESULTS_ZH.md](docs/V0.4.1_RESULTS_ZH.md)**）：
     - A 组 7,464 轮与 v0.4.0 基线经济零差异，附录 7 组 SHA-256 逐位全匹配 (`7/7 MATCH`)；
     - C 组全新五情景样本外验证（`4001–4120`，6,000 轮）确认性主检验 `B4 − B2 = +394.88 [+308.78, +483.41]`（`78/29/13`），五情景 Bonferroni 99% 全部严格大于零，同时如实揭示 `DEADLINE_RUSH` DiD 跨零、慢交割/高耗量 `M−R` 负 DiD 与正确先验下 `B4−HOLD_RATE` 跨零/为负；
     - D 组探索性压力测试（`5001–5064`，2,304 轮）揭示在线到达率更新在错误先验下的纠偏价值（`+256.23` / DiD `+319.86`）、超短包供给下全市场 `M−G2` 从 `-97.28` 反转为 `+644.25`、以及延迟买盘大幅提升返工暴露（`27→72`）但未显著改变 `S4−S2` 保护差。

> **模拟边界声明**：本项目全程离线运行，所有账户、资金、额度、任务到达率与交割延迟均为合成模拟数据，严禁访问真实模型 API、密钥、SSH、支付或外网；实验结果未经真实市场验证，严禁外推为任何真实 AI 套餐的收益保证。

---

## 系统架构

```text
TokenX/
├── core/                          # C++20 确定性撮合、交割、守恒与估值内核 (_tokenx_c2c_core)
├── src/tokenx/c2c/
│   ├── db.py                      # SQLite WAL、v2 架构迁移与单写者仿真连接复用
│   ├── service.py                 # 权威交易所服务、双向撮合、事件驱动时钟与全量审计导出
│   ├── valuation.py               # WEEKLY / FIXED 估值与参考阶梯
│   ├── api.py                     # Starlette HTTP API（非阻塞线程池分发，含 /api/c2c/sim/*）
│   └── sim/                       # v0.3–v0.4.1 双市场仿真、消融、外生干预、配对回测与 CLI
│       ├── configs/               # scenarios_v1/v2, strategy_params_v1/v2, experiment_protocol_v04/v041
│       ├── rng.py / scenario.py / workload.py
│       ├── adapter.py / engine.py / strategies.py / accounting.py
│       └── experiment.py / report.py / web_api.py / cli.py
├── web/dist/                      # 离线中文交易终端（6 大页签，支持 A/B/C/D 四组读取与旧批只读兼容）
├── tests/c2c/                     # 124 项 Python/Node 自动化测试（原 109 项 + v0.4.1 新增 15 项，0 跳过）
├── scripts/
│   ├── c2c_check.py               # v0.1+v0.2 真实本机 HTTP 14 项端到端验收
│   ├── sim_check.py               # v0.4.1 确定性案例、隔离、检查点、幂等、导出与 HTTP 验收
│   ├── analyze_v041_research.py   # v0.4.1 四组研究统计、74 次额外重放与附录 7 组 SHA-256 对账
│   ├── build_v041_evidence_zip.py # 生成不含数据库/密钥/构建缓存的独立第三方复核证据压缩包
│   ├── verify_backtests.py        # 真正独立的严格协议核验器（支持 --v041-suite-root、--check-appendix-digests 与 --strict-doc）
│   ├── analyze_v04_research.py    # 历史 v0.4.0 研究脚本（保留）
│   └── analyze_v032_research.py   # 历史 v0.3.2 研究脚本（保留）
├── docs/
│   ├── V0.4.1_PLAN_ZH.md          # v0.4.1 冻结研究协议与实验前快照
│   ├── V0.4.1_FIXES_ZH.md         # v0.4.1 缺陷复现、修复、进程边界与回归证据
│   ├── V0.4.1_RESULTS_ZH.md       # v0.4.1 16,368 轮 + 74 次重放完整结果、四问总答复与反例
│   ├── BACKTEST_ZH.md             # v0.3.2 LEGACY 基线报告（保留原表）+ v0.4.1 口径更正说明
│   ├── SIMULATION_ZH.md           # v0.4.1 仿真架构、v0.4.1-ckpt-1 幂等导出与命令行手册
│   ├── CLASSROOM_DEMO_ZH.md       # v0.1–v0.4.1 课堂演示路径与真实可复现种子
│   └── V0.4_*_ZH.md / V0.3.*_ZH.md # 历史版本归档文档
└── Makefile                       # 一键构建、演示、验收、快速回测与全套 v0.4.1 回测命令
```

---

## 快速启动与验证命令

```bash
# 1. 启动交易终端（v0.1/v0.2 演示库）或含「仿真与回测」v0.4.1 终端（默认 http://127.0.0.1:8765）
make c2c-demo
make sim-demo

# 2. 重新编译 C++20 内核并运行 C++20 测试 + 全部 124 项 Python/Node 自动化测试
make -B build-c2c-core
make test-c2c

# 3. 静态 JS 检查与真实本地 HTTP 端到端验收（独立临时 SQLite，绝不触碰 data/c2c/tokenx_c2c.db）
node --check web/dist/assets/*.js
make c2c-check
make sim-check

# 4. 运行完整 v0.4.1 四组 11 批次（16,368 轮，支持 BT_V041_ONLY 与 BT_RESUME=1）
make backtest-v041-suite SIM_WORKERS=12 BT_V041_DIR=data/c2c/backtests/v041-20270101T0820Z-suite

# 5. 执行 74 次额外轨迹重放与全量研究分析（含附录 7 组 SHA-256 独立对账）
PYTHONPATH=src python3 scripts/analyze_v041_research.py \
  --suite-root data/c2c/backtests/v041-20270101T0820Z-suite \
  --out-dir data/c2c/backtests/v041-20270101T0820Z-suite/analysis

# 6. 全量独立严格协议核验（不跳过不变性、含历史跨版本对账、附录摘要与严格文档表核验）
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
```

详细研究结论、历史口径更正与全部可复现案例请参见 [docs/V0.4.1_RESULTS_ZH.md](docs/V0.4.1_RESULTS_ZH.md)、[docs/V0.4.1_FIXES_ZH.md](docs/V0.4.1_FIXES_ZH.md)、[docs/SIMULATION_ZH.md](docs/SIMULATION_ZH.md) 与 [docs/CLASSROOM_DEMO_ZH.md](docs/CLASSROOM_DEMO_ZH.md)。
