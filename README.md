# TokenX v0.3.1 — AI 套餐剩余额度模拟交易、多主体市场仿真与配对回测系统

北京大学《当代量化交易系统的原理与实现》课程大作业项目。

TokenX 面向个人消费者的 AI 模型套餐剩余额度 C2C 现货交易市场，按迭代清晰演进：
- **v0.1**：整包现货交易、独立估值曲线、临期交割 7 项核验与 SQLite `BEGIN IMMEDIATE` 账本守恒闭环。
- **v0.2**：买方 1–8 档按剩余可用时间阶梯限价委托、C++20 跨期限连续自动撮合、卖方一次临期自动降价与事件驱动模拟时钟。
- **v0.3**：基于真实 `C2CExchangeService` 与 C++20 撮合内核的多主体事件驱动市场仿真、8 套可解释量化策略（`B0–B3` / `S0–S3` 及消融）、单主体/全市场/压力配对回测、2,000 次配对 Bootstrap 统计推断及离线「仿真与回测」Web 终端。
- **v0.3.1**：统一执行入场时间下界、隐藏提前通知耗量并隔离交割后买方库存、非阻塞后台运行/暂停、前端跨轮与乱序响应防串隔离、精确时钟/游标/盘口检查点重启恢复、代码内容指纹 (`code_fingerprint`) 批量断点保护、全市场双侧同批统计与三类分母拆解、同种子跨冲击 DiD 及独立核验脚本（详见 [docs/V0.3.1_FIXES_ZH.md](docs/V0.3.1_FIXES_ZH.md)）。

> **模拟边界声明**：本项目全程离线运行，所有账户、资金、额度、任务到达率与交割延迟均为合成模拟数据，严禁访问真实模型 API、密钥、SSH、支付或外网，回测结果不得外推为真实收益保证。

---

## 系统架构

```text
TokenX/
├── core/                         # C++20 确定性撮合、交割、守恒与估值内核 (_tokenx_c2c_core)
├── src/tokenx/c2c/
│   ├── db.py                     # SQLite WAL、v2 架构迁移与单写者仿真连接复用
│   ├── service.py                # 权威交易所服务、双向撮合、事件驱动时钟、降价诊断与全量审计导出
│   ├── valuation.py              # WEEKLY / FIXED 估值与参考阶梯
│   ├── api.py                    # Starlette HTTP API（非阻塞线程池分发，含 /api/c2c/sim/*）
│   └── sim/                      # v0.3/v0.3.1 多主体市场仿真、策略、对账、配对回测与 CLI
│       ├── configs/              # scenarios_v1.json (v1.0) & strategy_params_v1.json（冻结参数）
│       ├── rng.py / scenario.py / workload.py
│       ├── adapter.py / engine.py / strategies.py / accounting.py
│       └── experiment.py / report.py / web_api.py / cli.py
├── web/dist/                     # 离线中文交易终端（含 6 大页签：市场/持仓/订单/账本/控制台/仿真与回测）
├── tests/c2c/                    # 65 项自动化测试（v0.1/v0.2 40 项 + v0.3 14 项 + v0.3.1 11 项含 Node 前端测试）
├── scripts/
│   ├── c2c_check.py              # v0.1+v0.2 真实本机 HTTP 14 项端到端验收
│   ├── sim_check.py              # v0.3.1 确定性案例、修复回归、隔离、对账与真实 HTTP 6 项验收
│   └── verify_backtests.py       # 独立读取落盘 CSV/JSON/MD 复算对账、不变性检验与案例重放脚本
├── docs/
│   ├── V0.3.1_FIXES_ZH.md        # v0.3.1 六大修复、统计升级、回归测试与修前后实验差异说明
│   ├── BACKTEST_ZH.md            # v0.3.1 基于真实运行输出的配对回测报告（含 30 对主检验明细）
│   ├── SIMULATION_ZH.md          # v0.3.1 仿真架构、参数、PRNG、检查点恢复与重放指南
│   └── CLASSROOM_DEMO_ZH.md      # v0.1/v0.2 交易演示与 v0.3.1 仿真回测课堂两分钟剧本
└── Makefile                      # 一键构建、演示、验收与版本化回测命令
```

---

## 快速启动与验证命令

```bash
# 1. 启动交易终端（v0.1/v0.2 演示库）或含「仿真与回测」预置的 v0.3.1 终端（默认 http://127.0.0.1:8765）
make c2c-demo
make sim-demo

# 2. 运行全部 C++20 内核测试 + 65 项 Python/Node 自动化测试
make test-c2c

# 3. 真实本地 HTTP 全链路验收（独立临时 SQLite，绝不污染演示账本）
make c2c-check
make sim-check

# 4. 运行配对回测（支持通过 BT_QUICK_DIR / BT_PRIMARY_DIR / BT_FULL_DIR 指定版本隔离目录）
make backtest-quick
make backtest
make backtest-full SIM_WORKERS=12

# 5. 独立核验三批回测产物与 docs/BACKTEST_ZH.md 数表一致性
PYTHONPATH=src python3 scripts/verify_backtests.py \
  --quick data/c2c/backtests/v031-20261231T114223Z-40-quick \
  --primary data/c2c/backtests/v031-20261231T114223Z-40-primary \
  --full data/c2c/backtests/v031-20261231T114223Z-40-full \
  --check-doc docs/BACKTEST_ZH.md
```

详细修复记录、仿真机制与实测回测结论请参见 [docs/V0.3.1_FIXES_ZH.md](docs/V0.3.1_FIXES_ZH.md)、[docs/BACKTEST_ZH.md](docs/BACKTEST_ZH.md)、[docs/SIMULATION_ZH.md](docs/SIMULATION_ZH.md) 与 [docs/CLASSROOM_DEMO_ZH.md](docs/CLASSROOM_DEMO_ZH.md)。
