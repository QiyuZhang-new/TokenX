# TokenX v0.3 — AI 套餐剩余额度模拟交易、多主体市场仿真与配对回测系统

北京大学《当代量化交易系统的原理与实现》课程大作业项目。

TokenX 面向个人消费者的 AI 模型套餐剩余额度 C2C 现货交易市场：
- **v0.1**：整包现货交易、独立估值曲线、临期交割 7 项核验与 SQLite `BEGIN IMMEDIATE` 账本守恒闭环。
- **v0.2**：买方 1–8 档按剩余可用时间阶梯限价委托、C++20 跨期限连续自动撮合、卖方一次临期自动降价与事件驱动模拟时钟。
- **v0.3**：基于真实 `C2CExchangeService` 与 C++20 撮合内核的**多主体事件驱动市场仿真、8 套可解释量化策略（`B0–B3` / `S0–S3` 及消融）、单主体/全市场/压力配对回测、2,000 次配对 Bootstrap 统计推断及离线「仿真与回测」Web 终端**。

> **模拟边界声明**：本项目全程离线运行，所有账户、资金、额度、任务到达率与交割延迟均为合成模拟数据，严禁访问真实模型 API、密钥、SSH、支付或外网，回测结果不得外推为真实收益保证。

---

## 系统架构

```text
TokenX/
├── core/                         # C++20 确定性撮合、交割、守恒与估值内核 (_tokenx_c2c_core)
├── src/tokenx/c2c/
│   ├── db.py                     # SQLite WAL、v2 架构迁移与单写者仿真连接复用
│   ├── service.py                # 权威交易所服务、双向撮合、事件驱动时钟与全量审计导出
│   ├── valuation.py              # WEEKLY / FIXED 估值与参考阶梯
│   ├── api.py                    # Starlette HTTP API（含 /api/c2c/sim/*）
│   └── sim/                      # v0.3 多主体市场仿真、策略、对账、配对回测与 CLI
│       ├── configs/              # scenarios_v1.json & strategy_params_v1.json（冻结参数）
│       ├── rng.py / scenario.py / workload.py
│       ├── adapter.py / engine.py / strategies.py / accounting.py
│       └── experiment.py / report.py / web_api.py / cli.py
├── web/dist/                     # 离线中文交易终端（含 6 大页签：市场/持仓/订单/账本/控制台/仿真与回测）
├── tests/c2c/                    # 54 项自动化测试（v0.1/v0.2 40 项 + v0.3 14 项）
├── scripts/
│   ├── c2c_check.py              # v0.1+v0.2 真实本机 HTTP 14 项端到端验收
│   └── sim_check.py              # v0.3 确定性案例、隔离、对账与真实 HTTP 6 项验收
├── docs/
│   ├── CLASSROOM_DEMO_ZH.md      # v0.2 课堂两分钟交易演示手册
│   ├── SIMULATION_ZH.md          # v0.3 仿真架构、参数、PRNG、公式与重放指南
│   └── BACKTEST_ZH.md            # v0.3 基于真实运行输出的配对回测与策略分析报告
└── Makefile                      # 一键构建、演示、验收与回测命令
```

---

## 快速启动与验证命令

```bash
# 1. 启动交易终端（v0.1/v0.2 演示库）或含「仿真与回测」预置的 v0.3 终端（默认 http://127.0.0.1:8765）
make c2c-demo
make sim-demo

# 2. 运行全部 C++20 内核测试 + 54 项 Python 单元测试
make test-c2c

# 3. 真实本地 HTTP 全链路验收（独立临时 SQLite，绝不污染演示账本）
make c2c-check
make sim-check

# 4. 运行配对回测（快速开发种子 / 30 评估种子主检验 / 完整多冲击消融矩阵）
make backtest-quick
make backtest
make backtest-full SIM_WORKERS=8
```

详细机制说明与实测回测结论请参见 [docs/SIMULATION_ZH.md](docs/SIMULATION_ZH.md)、[docs/BACKTEST_ZH.md](docs/BACKTEST_ZH.md) 与 [docs/CLASSROOM_DEMO_ZH.md](docs/CLASSROOM_DEMO_ZH.md)。
