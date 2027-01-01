# TokenX v0.4.2 Workspace Guide

TokenX v0.4.2 是面向个人消费者的 Token Plan 剩余额度 C2C 模拟交易与多主体量化回测系统（北京大学《当代量化交易系统的原理与实现》课程大作业）。在完整保留 v0.1 现货闭环、v0.2 跨期限双向阶梯撮合、v0.3–v0.3.2 `LEGACY` 位级兼容、v0.4.0 `DYNAMIC` 持续交易市场与 `B4/S4` 经济模型以及 v0.4.1 `B4` 消融与 `D1–D4` 干预的基础上，v0.4.2 先复现后修复了四类核心工程缺陷（后台实验任务原子登记与提交点绑定幂等 `v0.4.2-expjob-1`、套件 CLI/Makefile 参数严格校验与原子 `suite_manifest.json` `v0.4.2-suite-1`、击败“篡改并重算摘要”的断点只读语义核验 `v0.4.2-prog-1`、覆盖动态表/汇总/文档结构化表/研究 JSON 与 74+128 轨迹的独立严格核验器），正式新增可持久化买方策略 `B4_1H` 并将 E 组（576 轮）纳入统一冻结协议 `experiment_protocol_v042.json`（`v0.4.2-protocol-1`），完成了 5 组 12 批次共 **16,944 轮**正式实跑 + **74 次**额外轨迹重放 + **128 条** D4 正式轨迹提取与可离线自验第三方证据包构建。

## 目录结构

- `core/`：C++20 确定性交易内核与 CPython C-API 扩展 `_tokenx_c2c_core`（`order_book.hpp`、`matching_engine.hpp`、`settlement_engine.hpp`、`valuation.hpp`），为手动交易与自动策略仿真的唯一撮合与守恒规则。
- `src/tokenx/c2c/`：Python 权威交易所服务、`valuation` 定价模块、SQLite WAL 事务持久化与可重复迁移、Starlette/Uvicorn HTTP API（非阻塞线程池分发）。
- `src/tokenx/c2c/sim/`：多主体市场仿真与回测层（`configs/`、`rng.py`、`scenario.py`、`workload.py`、`adapter.py`、`engine.py`、`strategies.py`、`accounting.py`、`experiment.py`、`report.py`、`web_api.py`、`cli.py`）。`ENGINE_VERSION = "0.4.2"` 与经济随机子流（`sim-scenarios-v1.0` / `sim-scenarios-v2.0-dynamic`）严格分离；冻结策略参数保持原样（`strategy-params-v1.0-frozen` / `strategy-params-v2.0-frozen`），v0.4.2 冻结协议为 `experiment_protocol_v042.json`（`v0.4.2-protocol-1`）。
- `web/dist/`：完全离线的现代中文交易终端（无 CDN），包含交易市场、我的持仓、订单中心、资产与流水、模拟控制台及第 6 页签 **「仿真与回测」**（支持 `LEGACY/DYNAMIC`、A–E 五组与历史只读批次浏览、`B4_1H`、E 组探索性质横幅及任务状态/导出门禁）。
- `tests/c2c/`：142 项 Python/Node 自动化测试（完整保留原 124 项 + 新增 v0.4.2 18 项：后台实验提交点绑定幂等与冷重启恢复、套件 CLI/Make 严格校验与第 2 批损坏保第 1 批、断点语义核验抗重算摘要与 E 组/B4_1H 不变性、独立严格核验器全 5 类负测与前端异步测试）。
- `scripts/`：`c2c_check.py`、`sim_check.py`、`verify_backtests.py`、`analyze_v042_research.py`、`build_v042_evidence_zip.py`、`reproduce_v042.sh` 以及历史 `analyze_v041/v04/v032_research.py`、`build_v041/v04_evidence_zip.py`。
- `data/c2c/`：本地运行期 SQLite 账本、`sim_runs/` 与 `backtests/` 产物目录（均已加入 `.gitignore`，不纳入版本控制；绝不覆写历史 `v0.3/v0.3.1/v0.3.2/v0.4.0/v0.4.1` 产物，绝不创建或污染 `data/c2c/tokenx_c2c.db`）。
- `docs/`：`V0.4.2_PLAN_ZH.md`、`V0.4.2_FIXES_ZH.md`、`V0.4.2_RESULTS_ZH.md`、`BACKTEST_ZH.md`、`SIMULATION_ZH.md`、`CLASSROOM_DEMO_ZH.md` 及历史 `V0.4.1_*`、`V0.4_*`、`V0.3.*` 文档（全部使用仓库相对链接，禁止本机绝对路径链接）。

## 常用命令

- `make c2c-demo` / `make sim-demo`：构建 C++20 扩展并启动离线交易与仿真终端（默认 `http://127.0.0.1:8765`）。
- `make test-c2c`：运行 C++20 内核测试与全部 142 项 Python/Node 自动化测试套件。
- `make c2c-check` / `make sim-check`：在独立临时数据库上执行真实本地 HTTP 端到端验收。
- `make backtest-v042-suite`：运行完整 v0.4.2 A–E 5 组 12 批次（16,944 轮，支持 `BT_V042_ONLY`、`BT_RESUME=0|1` 与 `BT_V042_DIR`）；原有 `make backtest-dynamic-quick` / `make backtest-v04-suite` / `make backtest-v041-suite` 完整保留。
- `SIM_WORKERS=12 bash scripts/reproduce_v042.sh`：一键在新目录完成构建、测试、冻结、16,944 轮实跑、74+128 轨迹分析、严格核验、打包与离线解压自检。
- `PYTHONPATH=src python3 scripts/verify_backtests.py --v042-suite-root <SUITE_DIR> --strict-protocol src/tokenx/c2c/sim/configs/experiment_protocol_v042.json --check-appendix-digests --check-doc docs/V0.4.2_RESULTS_ZH.md --strict-doc`：全量独立严格协议审计全 12 批次产物、跨批/跨版本一致性、附录 A/B 与可选 Reference-576 对账、74+128 轨迹、文档结构化表格与全不变性重放。

## 安全与边界约束

- 全系统均为课程离线合成模拟数据与模拟资金，严禁访问真实模型 API、SSH、用户密钥、真实支付服务或外网；实验结果未经真实市场验证，不得外推为真实收益保证。
- 仍为一单一整包交易，原始到期时刻不可变，交割后过期风险由买方承担，禁止拆单、拼包完成同一任务、二次转售；所有金额（分）、折扣（整数基点）、额度（`bp`/点数）与时间（整数秒）均使用整数定点数，且 `WEEKLY (bp)` 与 `FIXED (点)` 严格分列守恒统计。
- 仿真策略只能通过只读、按持有者裁剪且隐藏对手编号（局部 `LOT-<10HEX>`）的 `Observation` 与 `C2CExchangeService` 交易接口交互，禁止提前入场交易、提前耗量泄漏、未来任务泄漏、交割后对手库存泄漏、简化撮合或直接 SQL 改账；所有仿真运行须使用独立目录 SQLite 文件，绝不污染 `data/c2c/tokenx_c2c.db`。
