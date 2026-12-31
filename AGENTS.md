# TokenX v0.2 Workspace Guide

TokenX v0.2 是面向个人消费者的 Token Plan 剩余额度 C2C 模拟交易系统（北京大学《当代量化交易系统的原理与实现》课程大作业），在 v0.1 现货闭环基础上实现了**按剩余可用时间双向阶梯报价、跨期限连续自动撮合、卖方一次临期自动降价与事件驱动模拟时钟**。

## 目录结构

- `core/`：C++20 确定性交易内核与 CPython C-API 扩展 `_tokenx_c2c_core`：
  - `order_book.hpp`：同规格（含精确到期 `E`）排序与跨期限兼容性键 `make_cross_expiry_key`；
  - `matching_engine.hpp`：买单 1–8 档阶梯限价校验、逐对可成交性 `evaluate_pair`、买卖双方连续撮合 (`match_incoming_bid` / `match_incoming_ask`) 与单一参考到期时刻 `E` 买盘投影 (`project_bids_for_expiry`)；
  - `settlement_engine.hpp`：`D = min(t + 600, E - H)`、7 项交割核验、全局资金/批次守恒及逐户 `wallets.frozen_fen = OPEN 买单预留 + PENDING 交割冻结` 守恒断言；
  - `valuation.hpp`：`WEEKLY` / `FIXED` 估值模型与时间曲线引擎。
- `src/tokenx/c2c/`：Python 后端权威服务、独立 `valuation` 定价模块、SQLite WAL 事务持久化与可重复 v0.1→v0.2 迁移、`BEGIN IMMEDIATE` 并发控制、幂等表、事件驱动模拟时钟、Starlette/Uvicorn HTTP API。
- `web/dist/`：完全离线的现代中文交易终端（无 CDN 依赖），支持按参考到期时刻展示双向盘口、普通/阶梯买单与卖方临期降价、只读撮合预览及挂单/交割冻结分列展示。
- `tests/c2c/`：估值、v0.1 场景 A–E、v0.2 跨期限撮合场景 A–E、风控规则、并发竞争、异常回滚、重启恢复与真 v0.1 旧库升级迁移测试。
- `scripts/c2c_check.py`：独立临时数据库 + 真实本地 HTTP（`trust_env=False`）全链路验收脚本。
- `data/c2c/`：本地运行期 SQLite 数据目录（不纳入版本控制）。
- `docs/CLASSROOM_DEMO_ZH.md`：中文课堂两分钟演示手册与机制说明。

## 常用命令

- `make c2c-demo`：构建 C++20 扩展并启动本地模拟交易平台（默认 `http://127.0.0.1:8765`）。
- `make test-c2c`：编译并运行 C++20 内核测试与 Python 全套测试。
- `make c2c-check`：使用独立临时数据库启动真实 HTTP 服务并自动验收 v0.1 + v0.2 全链路。

## 安全与边界约束

- 全系统均为课程离线模拟数据与模拟资金，严禁访问真实模型 API、SSH、用户密钥、真实支付服务或外网。
- 仍为一单一整包交易，禁止拆单、合并、二次转售；所有金额（分）、额度（`bp`/点数）与时间（整数秒）均不得使用浮点价格或小时取整撮合。
- 写操作必须通过 SQLite `BEGIN IMMEDIATE` 事务保证原子性、幂等性与全局/逐户资金及逐批额度守恒。
