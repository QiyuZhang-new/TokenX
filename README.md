# TokenX v0.4.2 — AI 套餐剩余额度模拟交易、持续多主体仿真与量化回测系统

北京大学《当代量化交易系统的原理与实现》课程大作业项目。

TokenX 是纯离线、面向个人消费者的 AI 模型套餐剩余额度 C2C 现货交易与多主体量化研究平台，按版本清晰演进：
- **v0.1**：整包现货交易、独立估值曲线、临期交割 7 项核验与 SQLite `BEGIN IMMEDIATE` 账本守恒闭环。
- **v0.2**：买方 1–8 档按剩余可用时间阶梯限价委托、C++20 跨期限连续自动撮合、卖方一次临期自动降价与事件驱动模拟时钟。
- **v0.3–v0.3.2**：基于真实 `C2CExchangeService` 与 C++20 撮合内核的 `LEGACY` 多主体事件驱动仿真、`B0–B3` / `S0–S3` 策略与消融、三分账守恒（`lots.csv` + `trades.csv`）、整数基点定点折扣与局部批次号隐藏（历史文档：[docs/V0.3.2_FIXES_ZH.md](docs/V0.3.2_FIXES_ZH.md)、[docs/V0.3.1_FIXES_ZH.md](docs/V0.3.1_FIXES_ZH.md)）。
- **v0.4.0**：Commit-First 四阶段原子快照、`DYNAMIC` 四波持续交易市场（`+9h` 收盘撤单 + `+18h` 消费尾窗）、个性化动态买方策略 `B4` 与盘口动态卖方策略 `S4`，以及 8 批次 7,464 轮实验（归档文档：[docs/V0.4_PLAN_ZH.md](docs/V0.4_PLAN_ZH.md)、[docs/V0.4_FIXES_ZH.md](docs/V0.4_FIXES_ZH.md)、[docs/V0.4_RESULTS_ZH.md](docs/V0.4_RESULTS_ZH.md)）。
- **v0.4.1**：4 项 `B4` 消融变体、独立外生干预引擎 `v041-intervention-v1`（`D1–D4`）、4 组 11 批次 16,368 轮实验与 74 次额外轨迹重放（归档文档：[docs/V0.4.1_PLAN_ZH.md](docs/V0.4.1_PLAN_ZH.md)、[docs/V0.4.1_FIXES_ZH.md](docs/V0.4.1_FIXES_ZH.md)、[docs/V0.4.1_RESULTS_ZH.md](docs/V0.4.1_RESULTS_ZH.md)）。
- **v0.4.2（当前版本）**：
  1. **先复现再修复四类深层工程缺陷**（[docs/V0.4.2_FIXES_ZH.md](docs/V0.4.2_FIXES_ZH.md)）：
     - 后台实验任务提交点绑定幂等与冷重启真源对账（`v0.4.2-expjob-1` `.experiment_jobs/`、`DISPATCH_FAILED` 真实落盘与同键自愈、`worker_token` 隔离、导出就绪 `409` 门禁）；
     - 套件 CLI/Makefile 参数严格校验、零作业禁成功、只读全量预检与原子 `suite_manifest.json`（`v0.4.2-suite-1`）；
     - 断点只读语义核验（`v0.4.2-prog-1`），从原始外生蓝图与事件流独立重算 36 分箱、冲击窗口与受影响暴露，击败“篡改派生字段并重算 `record_integrity_digest`”攻击；
     - 独立严格核验器全闭环（`shock_windows.csv` 全键重算、`market_wide_by_shock` 必检、剥离脚注/注释的 `report.md` 与文档结构化表核验、研究 JSON/74+128 轨迹/套件清单/附录 A+B/可选 Reference-576 核验）；
  2. **正式纳入 E 组 576 轮补充实验与 `B4_1H` 策略变体**：在冻结协议 [experiment_protocol_v042.json](src/tokenx/c2c/sim/configs/experiment_protocol_v042.json) 中统一编排 **A–E 共 5 组 12 批次 16,944 轮**正式实验 + **74 次**额外轨迹重放 + **128 条** D4 正式轨迹提取，补齐 B 组 `1,320` 行跨批明细 CSV 与 E×D 三个机制问题完整联结分析；
  3. **全量实跑、跨版本零差异与可离线复算证据包**（冻结计划 [docs/V0.4.2_PLAN_ZH.md](docs/V0.4.2_PLAN_ZH.md)，完整结论 **[docs/V0.4.2_RESULTS_ZH.md](docs/V0.4.2_RESULTS_ZH.md)**）：
     - A–D 16,368 轮与 v0.4.1 基线及附录 A 11+1 组 SHA-256 逐位全匹配（合并摘要 `2c66b2409bca...`）；
     - E 组 576 轮与附录 B 9+1 组 SHA-256 逐位全匹配（合并摘要 `2c58414fcff3...`），与独立参考文件 `TokenX-v0.4.2-Reference-576.csv` 逐键 16 列 `576/576` 全吻合；
     - 明确解答 E×D 三问：D3 短网格在 S3/S4 均有效（`+717.30` / `+644.25`，`S4−S3` 跨零）而非 S4 独有；`2h→1h` 增益 `+781.69` 而继续加 `0.5h` 反损 `-137.44`（52/52 笔超短成交全用 `1h` 档，`seed=3039` 实证期限-最迟交割耦合）；D4 延迟买盘使返工暴露大幅扩大（`27→72`, `5→24`）但净效用三重差分 `+25.00 [-3.12, +56.25]` 跨零且全市场福利受损 `-2,471.59`（`63/64`）。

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
│   └── sim/                       # v0.3–v0.4.2 双市场仿真、消融、外生干预、A–E 回测与 CLI
│       ├── configs/               # scenarios_v1/v2, strategy_params_v1/v2, experiment_protocol_v04/v041/v042
│       ├── rng.py / scenario.py / workload.py
│       ├── adapter.py / engine.py / strategies.py / accounting.py
│       └── experiment.py / report.py / web_api.py / cli.py
├── web/dist/                      # 离线中文交易终端（6 大页签，支持 A–E 五组、E 探索横幅与任务状态门禁）
├── tests/c2c/                     # 142 项 Python/Node 自动化测试（原 124 项 + v0.4.2 新增 18 项，0 跳过）
├── scripts/
│   ├── c2c_check.py               # v0.1+v0.2 真实本机 HTTP 14 项端到端验收
│   ├── sim_check.py               # v0.4.2 确定性案例、隔离、检查点、幂等、导出与 HTTP 验收
│   ├── analyze_v042_research.py   # v0.4.2 A–E 五组研究统计、74 次额外重放、128 条 D4 轨迹与附录 A/B 对账
│   ├── build_v042_evidence_zip.py # 生成第三方独立复核证据包（内置零依赖 recompute_core_tables.py）
│   ├── reproduce_v042.sh          # 新目录一键全流程复现脚本（构建→测试→冻结→16,944 轮→分析→核验→打包→解压自检）
│   ├── verify_backtests.py        # 独立严格协议核验器（支持 --v042-suite-root、--ref-576、--check-appendix-digests 与 --strict-doc）
│   └── analyze_v041/v04/v032_research.py # 历史版本脚本（保留）
├── docs/
│   ├── V0.4.2_PLAN_ZH.md          # v0.4.2 冻结协议快照与 A–E 12 批次实施方案
│   ├── V0.4.2_FIXES_ZH.md         # v0.4.2 四类缺陷复现、架构级修复、B4_1H 纳入与回归汇总
│   ├── V0.4.2_RESULTS_ZH.md       # v0.4.2 16,944 轮 + 74/128 轨迹完整结论、三问拆解与三条可展示结论
│   ├── BACKTEST_ZH.md             # v0.3.2 LEGACY 基线报告（完整保留原表）+ v0.4.2 导航
│   ├── SIMULATION_ZH.md           # v0.4.2 仿真架构、幂等登记、语义断点与命令行手册
│   ├── CLASSROOM_DEMO_ZH.md       # v0.1–v0.4.2 课堂演示路径与真实可复现种子
│   └── V0.4.1_*_ZH.md / V0.4_*_ZH.md / V0.3.*_ZH.md # 历史版本归档文档
└── Makefile                       # 一键构建、演示、验收、快速回测与全套 v0.4.2 回测命令
```

---

## 快速启动与复现命令

```bash
# 1. 启动交易终端（v0.1/v0.2 演示库）或含「仿真与回测」v0.4.2 终端（默认 http://127.0.0.1:8765）
make c2c-demo
make sim-demo

# 2. 重新编译 C++20 内核并运行 C++20 测试 + 全部 142 项 Python/Node 自动化测试
make -B build-c2c-core
make test-c2c

# 3. 静态 JS 检查与真实本地 HTTP 端到端验收（独立临时 SQLite，绝不触碰 data/c2c/tokenx_c2c.db）
for js in web/dist/assets/*.js; do node --check "$js"; done
make c2c-check
make sim-check

# 4. 新目录一键全量复现（构建、测试、冻结、16,944 轮实跑、74+128 轨迹分析、严格核验、打包与离线解压自检）
SIM_WORKERS=12 bash scripts/reproduce_v042.sh

# 5. 或分步执行（支持单跑 E 组、合法中断套件安全续跑 BT_RESUME=1）
make backtest-v042-suite SIM_WORKERS=12 BT_V042_DIR=data/c2c/backtests/v042-20270101T115659Z-p40-suite
make backtest-v042-suite SIM_WORKERS=8 BT_V042_ONLY=E BT_V042_DIR=data/c2c/backtests/v042-group-e-only
```

详细研究结论、四类工程缺陷修复证据与全部可复现案例请参见 [docs/V0.4.2_RESULTS_ZH.md](docs/V0.4.2_RESULTS_ZH.md)、[docs/V0.4.2_FIXES_ZH.md](docs/V0.4.2_FIXES_ZH.md)、[docs/SIMULATION_ZH.md](docs/SIMULATION_ZH.md) 与 [docs/CLASSROOM_DEMO_ZH.md](docs/CLASSROOM_DEMO_ZH.md)。
