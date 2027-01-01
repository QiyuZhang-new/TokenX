# TokenX v0.4.0 — AI 套餐剩余额度模拟交易、持续多主体仿真与量化回测系统

北京大学《当代量化交易系统的原理与实现》课程大作业项目。

TokenX 是纯离线、面向个人消费者的 AI 模型套餐剩余额度 C2C 现货交易与多主体量化研究平台，按版本清晰演进：
- **v0.1**：整包现货交易、独立估值曲线、临期交割 7 项核验与 SQLite `BEGIN IMMEDIATE` 账本守恒闭环。
- **v0.2**：买方 1–8 档按剩余可用时间阶梯限价委托、C++20 跨期限连续自动撮合、卖方一次临期自动降价与事件驱动模拟时钟。
- **v0.3–v0.3.2**：基于真实 `C2CExchangeService` 与 C++20 撮合内核的 `LEGACY` 多主体事件驱动仿真、`B0–B3` / `S0–S3` 策略与消融、三分账守恒（`lots.csv` + `trades.csv`）、整数基点定点折扣、局部批次号隐藏及全 11 文件独立核验（历史说明见 [docs/V0.3.2_FIXES_ZH.md](docs/V0.3.2_FIXES_ZH.md)、[docs/V0.3.1_FIXES_ZH.md](docs/V0.3.1_FIXES_ZH.md)）。
- **v0.4.0**：
  1. **工程缺口修复**：四阶段提交优先（Commit-First）原子检查点 (`v0.4.0-ckpt-1`)、提交前 `OSError` 回滚与单次重试一致性、全 7 文件清点严格解析、幂等键与并发 409、以及面向独立冻结协议的防冒充严格核验器（见 [docs/V0.4_FIXES_ZH.md](docs/V0.4_FIXES_ZH.md)）；
  2. **`DYNAMIC` 持续交易市场**：四波分层入场、不可变原始到期时刻、`+9h` 交易收盘撤单与 `+18h` 消费尾窗、15 分钟盘中真实交易机会追踪与冲击窗口活动统计，同时 **100% 位级兼容 `LEGACY` 市场**；
  3. **新策略与公平消融**：个性化动态需求买方策略 **`B4`**（及 `B4_STATIC / B4_2H / B3_SHORT`）与到期投影盘口动态卖方策略 **`S4`**（及 `S4_NOBOOK`）；
  4. **全量 8 批次 7,464 轮冻结协议实跑与研究报告**：涵盖 `LEGACY` 2,772 轮兼容回归与 `DYNAMIC` 4,692 轮实验（含全新样本外验证集 `3001..3120` 共 2,040 轮，冻结指纹 `af04f3ea0886fe7f1a64d124b87cae93aa7e200c853335c23ccc9fa56ad06041`），完整实测结论与诚实负面发现见 **[docs/V0.4_RESULTS_ZH.md](docs/V0.4_RESULTS_ZH.md)**。

> **模拟边界声明**：本项目全程离线运行，所有账户、资金、额度、任务到达率与交割延迟均为合成模拟数据，严禁访问真实模型 API、密钥、SSH、支付或外网；实验结果严禁外推为真实 AI 套餐的收益保证。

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
│   └── sim/                      # v0.3–v0.4.0 双市场仿真、策略、三分账、配对回测与 CLI
│       ├── configs/              # scenarios_v1 / scenarios_v2_dynamic / strategy_params_v1 / strategy_params_v2 / experiment_protocol_v04
│       ├── rng.py / scenario.py / workload.py
│       ├── adapter.py / engine.py / strategies.py / accounting.py
│       └── experiment.py / report.py / web_api.py / cli.py
├── web/dist/                     # 离线中文交易终端（6 大页签，支持 LEGACY/DYNAMIC、B4/S4、15m 机会与 4 种履约率）
├── tests/c2c/                    # 109 项自动化测试（原 82 项 + v0.4.0 新增 27 项含故障注入、严格核验负测与 Node 前端）
├── scripts/
│   ├── c2c_check.py              # v0.1+v0.2 真实本机 HTTP 14 项端到端验收
│   ├── sim_check.py              # v0.4.0 确定性案例、隔离、检查点与 LEGACY/DYNAMIC 真实 HTTP 验收
│   ├── analyze_v04_research.py   # v0.4.0 全量研究统计、异质性、同包配对与五条自动案例重放脚本
│   ├── build_v04_evidence_zip.py # 生成不含数据库/密钥/构建缓存的独立第三方复核证据压缩包
│   ├── analyze_v032_research.py  # 历史 v0.3.2 研究诊断脚本（保留）
│   └── verify_backtests.py       # 独立严格协议核验器（支持 --v04-suite-root、--strict-protocol 与跨版本对照）
├── docs/
│   ├── V0.4_PLAN_ZH.md           # v0.4.0 预先指定研究协议与冻结快照
│   ├── V0.4_FIXES_ZH.md          # v0.4.0 工程缺口修复、DYNAMIC 架构与 B4/S4 数学模型
│   ├── V0.4_RESULTS_ZH.md        # v0.4.0 完整 8 批次 7,464 轮实验结果、消融、外部性与五条真实案例
│   ├── BACKTEST_ZH.md            # v0.3.2 LEGACY 基线报告（保留完整表格）+ v0.4.0 摘要导航
│   ├── SIMULATION_ZH.md          # v0.4.0 仿真架构、双市场、Commit-First 检查点与命令行手册
│   ├── CLASSROOM_DEMO_ZH.md      # v0.1–v0.3.2 剧本 + v0.4.0 5–8 分钟课堂演示路径与真实种子
│   ├── V0.3.2_FIXES_ZH.md        # v0.3.2 历史修复留档
│   └── V0.3.1_FIXES_ZH.md        # v0.3.1 历史修复留档
└── Makefile                      # 一键构建、演示、验收、开发快速回测与全套 v0.4.0 回测命令
```

---

## 快速启动与验证命令

```bash
# 1. 启动交易终端（v0.1/v0.2 演示库）或含「仿真与回测」v0.4.0 终端（默认 http://127.0.0.1:8765）
make c2c-demo
make sim-demo

# 2. 重新编译 C++20 内核并运行 C++20 测试 + 全部 109 项 Python/Node 自动化测试
make -B build-c2c-core
make test-c2c

# 3. 真实本地 HTTP 全链路验收（独立临时 SQLite，绝不触碰 data/c2c/tokenx_c2c.db）
make c2c-check
make sim-check

# 4. 运行 DYNAMIC 开发快速回测（102 轮）或完整 v0.4.0 8 批次（7,464 轮，支持 BT_RESUME=1）
make backtest-dynamic-quick SIM_WORKERS=12
make backtest-v04-suite SIM_WORKERS=12 BT_V04_DIR=data/c2c/backtests/v040_suite

# 5. 独立严格协议核验全部 8 批次（含历史 v0.3.1 / v0.3.2 跨版本对账）
PYTHONPATH=src python3 scripts/verify_backtests.py \
  --v04-suite-root data/c2c/backtests/v040-20261231T1532Z-suite \
  --strict-protocol src/tokenx/c2c/sim/configs/experiment_protocol_v04.json \
  --v031-full data/c2c/backtests/v031-20261231T114223Z-40-full \
  --v032-full data/c2c/backtests/v032-20261231T130607Z-40-full
```

详细研究结论与全部可复现案例请参见 [docs/V0.4_RESULTS_ZH.md](docs/V0.4_RESULTS_ZH.md)、[docs/V0.4_FIXES_ZH.md](docs/V0.4_FIXES_ZH.md)、[docs/SIMULATION_ZH.md](docs/SIMULATION_ZH.md) 与 [docs/CLASSROOM_DEMO_ZH.md](docs/CLASSROOM_DEMO_ZH.md)。
