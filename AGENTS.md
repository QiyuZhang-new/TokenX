# TokenX v0.3.2 Workspace Guide

TokenX v0.3.2 是面向个人消费者的 Token Plan 剩余额度 C2C 模拟交易与多主体量化回测系统（北京大学《当代量化交易系统的原理与实现》课程大作业），在 v0.1 现货闭环、v0.2 跨期限双向阶梯撮合、v0.3 多主体事件驱动仿真与 v0.3.1 入场/隔离/并发/指纹保护基础上，完成了交割尝试与批次/个人消费三分账（新增 `lots.csv`）、整数基点定点临期折扣、批量 `--resume` 深度内容校验、分代原子快照检查点 (`current.json`) 与并发单飞加载、前端连续创建意图代次隔离、策略对手局部 `lot_id` 隐藏及独立审计核验器升级。

## 目录结构

- `core/`：C++20 确定性交易内核与 CPython C-API 扩展 `_tokenx_c2c_core`（`order_book.hpp`、`matching_engine.hpp`、`settlement_engine.hpp`、`valuation.hpp`），为手动交易与自动策略仿真的唯一撮合与守恒规则。
- `src/tokenx/c2c/`：Python 权威交易所服务、`valuation` 定价模块、SQLite WAL 事务持久化与可重复迁移、Starlette/Uvicorn HTTP API（非阻塞线程池分发）。
- `src/tokenx/c2c/sim/`：多主体市场仿真与回测层（`configs/`、`rng.py`、`scenario.py`、`workload.py`、`adapter.py`、`engine.py`、`strategies.py`、`accounting.py`、`experiment.py`、`report.py`、`web_api.py`、`cli.py`）。`ENGINE_VERSION = "0.3.2"` 与随机子流 `config_version = "sim-scenarios-v1.0"` 严格分离，`code_fingerprint` 覆盖核心 C++/Python/JSON 源码含 `web_api.py`。
- `web/dist/`：完全离线的现代中文交易终端（无 CDN），包含交易市场、我的持仓、订单中心、资产与流水、模拟控制台及第 6 页签 **「仿真与回测」**（`sim_view.js` 含统一 `userIntentGen` 防连续创建/切换乱序 + `chart.js`）。
- `tests/c2c/`：82 项自动化测试（保留 v0.1/v0.2 40 项 + v0.3 14 项 + v0.3.1 11 项 + 新增 v0.3.2 缺陷 A–E、Node.js 前端连续创建乱序与核验器 8 类负测 17 项）。
- `scripts/c2c_check.py`、`scripts/sim_check.py`、`scripts/analyze_v032_research.py`、`scripts/verify_backtests.py`：独立临时库 + 真实本地 HTTP（`trust_env=False`）全链路验收、研究诊断及独立 11 文件回测核验脚本。
- `data/c2c/`：本地运行期 SQLite 账本、`sim_runs/` 与 `backtests/` 产物目录（均已加入 `.gitignore`，不纳入版本控制）。
- `docs/`：`V0.3.2_FIXES_ZH.md`、`V0.3.1_FIXES_ZH.md`、`BACKTEST_ZH.md`、`SIMULATION_ZH.md`、`CLASSROOM_DEMO_ZH.md`（全部使用仓库相对链接，禁止本机绝对路径链接）。

## 常用命令

- `make c2c-demo` / `make sim-demo`：构建 C++20 扩展并启动离线交易与仿真终端（默认 `http://127.0.0.1:8765`）。
- `make test-c2c`：运行 C++20 内核测试与全部 82 项 Python/Node 自动化测试套件。
- `make c2c-check` / `make sim-check`：在独立临时数据库上执行真实本地 HTTP 端到端验收。
- `make backtest-quick` / `make backtest` / `make backtest-full`：运行开发种子快速回测、BASE 30 评估种子主检验 (`B2 vs B1`) 与完整多冲击消融矩阵（支持深度内容与代码指纹校验的 `BT_RESUME=1` 断点续跑及 `BT_*_DIR` 版本化目录）。
- `PYTHONPATH=src python3 scripts/verify_backtests.py --quick <Q> --primary <P> --full <F> --check-doc docs/BACKTEST_ZH.md`：独立审计三批全 11 份落盘文件、跨批次一致性/不变性/案例重放并逐列校验文档数表。

## 安全与边界约束

- 全系统均为课程离线合成模拟数据与模拟资金，严禁访问真实模型 API、SSH、用户密钥、真实支付服务或外网。
- 仍为一单一整包交易，禁止拆单、拼包、二次转售；所有金额（分）、折扣（整数基点）、额度（`bp`/点数）与时间（整数秒）均使用整数定点数，且 `WEEKLY (bp)` 与 `FIXED (点)` 严格分列守恒统计。
- 仿真策略只能通过只读、按持有者裁剪且隐藏对手编号（局部 `LOT-<10HEX>`）的 `Observation` 与 `C2CExchangeService` 交易接口交互，禁止提前入场交易、提前耗量泄漏、交割后对手库存泄漏、简化撮合或直接 SQL 改账；所有仿真运行须使用独立目录 SQLite 文件，绝不污染 `data/c2c/tokenx_c2c.db`。
