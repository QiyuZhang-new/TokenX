# TokenX v0.1 Workspace Guide

TokenX v0.1 是面向个人消费者的 Token Plan 剩余额度 C2C 模拟交易系统（北京大学《当代量化交易系统的原理与实现》课程大作业）。

## 目录结构

- `core/`：C++20 确定性交易内核（定点数、价格时间优先排序、估值计算、临期交割核验、守恒校验）及 CPython C-API 扩展 `_tokenx_c2c_core`。
- `src/tokenx/c2c/`：Python 后端服务、独立 `valuation` 定价模块、SQLite WAL 事务持久化、幂等控制、模拟时钟、Starlette/Uvicorn HTTP API。
- `web/dist/`：完全离线的现代中文交易终端静态前端（无 CDN 依赖）。
- `tests/c2c/`：核心引擎、估值、订单、交割、异常注入、并发、幂等、重启持久化自动化测试。
- `scripts/c2c_check.py`：使用独立临时数据库并通过真实 HTTP 接口执行的完整端到端验收脚本。
- `data/c2c/`：本地演示运行期 SQLite 数据目录（不纳入版本控制）。
- `docs/`：中文课堂演示文档与架构说明。

## 常用命令

- `make c2c-demo`：构建 C++20 扩展并启动本地模拟交易平台（默认 `http://127.0.0.1:8765`）。
- `make test-c2c`：编译并运行 C++20 内核测试与 Python 完整测试套件。
- `make c2c-check`：使用独立临时数据库启动真实 HTTP 服务并自动验收完整交易闭环。

## 安全与边界约束

- 全系统均为课程模拟数据与模拟资金，严禁访问真实模型 API、SSH、用户密钥或真实支付服务。
- 写操作必须通过 SQLite 事务保证原子性、幂等性与资金/额度守恒。
