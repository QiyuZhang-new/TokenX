# TokenX 版本演进与工程修复历史（v0.1 — v0.4.2）

本页完整保留原仓库根 `README.md` 记录的 v0.1 至 v0.4.2 技术演进、工程缺陷修复与全量实验索引。面向课程评阅的正式期末报告已整理至仓库根 [README.md](../README.md)。

---

## 一、版本演进脉络（已交基线 `bfae2ef8b537a3dca5b2cc83c0d1839dc5d71ee1`）

TokenX 是纯离线、面向个人消费者的 AI 模型套餐剩余额度 C2C 现货交易与多主体量化研究平台，按版本清晰演进：

- **v0.1**：整包现货交易、独立估值曲线、临期交割 7 项核验与 SQLite `BEGIN IMMEDIATE` 账本守恒闭环。
- **v0.2**：买方 1–8 档按剩余可用时间阶梯限价委托、C++20 跨期限连续自动撮合、卖方一次临期自动降价与事件驱动模拟时钟。
- **v0.3–v0.3.2**：基于真实 `C2CExchangeService` 与 C++20 撮合内核的 `LEGACY` 多主体事件驱动仿真、`B0–B3` / `S0–S3` 策略与消融、三分账守恒（`lots.csv` + `trades.csv`）、整数基点定点折扣与局部批次号隐藏（详见 [V0.3.2_FIXES_ZH.md](V0.3.2_FIXES_ZH.md)、[V0.3.1_FIXES_ZH.md](V0.3.1_FIXES_ZH.md)）。
- **v0.4.0**：Commit-First 四阶段原子快照、`DYNAMIC` 四波持续交易市场（`+9h` 收盘撤单 + `+18h` 消费尾窗）、个性化动态买方策略 `B4` 与盘口动态卖方策略 `S4`，以及 8 批次 7,464 轮实验（详见 [V0.4_PLAN_ZH.md](V0.4_PLAN_ZH.md)、[V0.4_FIXES_ZH.md](V0.4_FIXES_ZH.md)、[V0.4_RESULTS_ZH.md](V0.4_RESULTS_ZH.md)）。
- **v0.4.1**：4 项 `B4` 消融变体、独立外生干预引擎 `v041-intervention-v1`（`D1–D4`）、4 组 11 批次 16,368 轮实验与 74 次额外轨迹重放（详见 [V0.4.1_PLAN_ZH.md](V0.4.1_PLAN_ZH.md)、[V0.4.1_FIXES_ZH.md](V0.4.1_FIXES_ZH.md)、[V0.4.1_RESULTS_ZH.md](V0.4.1_RESULTS_ZH.md)）。
- **v0.4.2（课程提交引擎基线，v0.5 完整复用且经济代码指纹未改动）**：
  1. **先复现再修复四类深层工程缺陷**（[V0.4.2_FIXES_ZH.md](V0.4.2_FIXES_ZH.md)）：
     - 后台实验任务提交点绑定幂等与冷重启真源对账（`v0.4.2-expjob-1` `.experiment_jobs/`、`DISPATCH_FAILED` 真实落盘与同键自愈、`worker_token` 隔离、导出就绪 `409` 门禁）；
     - 套件 CLI/Makefile 参数严格校验、零作业禁成功、只读全量预检与原子 `suite_manifest.json`（`v0.4.2-suite-1`）；
     - 断点只读语义核验（`v0.4.2-prog-1`），从原始外生蓝图与事件流独立重算 36 分箱、冲击窗口与受影响暴露，击败“篡改派生字段并重算 `record_integrity_digest`”攻击；
     - 独立严格核验器全闭环（`shock_windows.csv` 全键重算、`market_wide_by_shock` 必检、剥离脚注/注释的 `report.md` 与文档结构化表核验、研究 JSON/74+128 轨迹/套件清单/附录 A+B/可选 Reference-576 核验）；
  2. **正式纳入 E 组 576 轮补充实验与 `B4_1H` 策略变体**：在冻结协议 [experiment_protocol_v042.json](../src/tokenx/c2c/sim/configs/experiment_protocol_v042.json) 中统一编排 **A–E 共 5 组 12 批次 16,944 轮**正式实验 + **74 次**额外轨迹重放 + **128 条** D4 正式轨迹提取；
  3. **全量实跑与跨版本零差异**：A–D 16,368 轮与附录 A 11+1 组 SHA-256 逐位全匹配（合并摘要 `2c66b2409bca...`）；E 组 576 轮与附录 B 9+1 组 SHA-256 逐位全匹配（合并摘要 `2c58414fcff3...`），与参考文件 16 列 `576/576` 全吻合（详见 [V0.4.2_PLAN_ZH.md](V0.4.2_PLAN_ZH.md)、[V0.4.2_RESULTS_ZH.md](V0.4.2_RESULTS_ZH.md)）。
  4. **历史边界说明**：关于 `--resume` 与后台任务的极端并发边界，v0.5 不宣称全部历史边界已一劳永逸消除；本轮所有 v0.5 导出与分析均基于已核验的完整干净产物，不依赖未经核验的断点文件。

---

## 二、核心目录结构与历史命令索引

```text
TokenX/
├── core/                          # C++20 确定性撮合、交割、守恒与估值内核 (_tokenx_c2c_core)
├── src/tokenx/c2c/                # Python 权威交易所服务、SQLite WAL、HTTP API 与 sim/ 仿真回测层
├── web/dist/                      # 本地完整离线交易与仿真终端（6 大页签，make c2c-demo / sim-demo）
├── web/v05_src/                   # v0.5 静态工作台与零锚定问卷源码
├── site/                          # v0.5 白名单可发布静态站点（支持 / 与 /TokenX/ 子路径）
├── offline/                       # v0.5 可双击离线单文件 HTML（主工作台 + 独立问卷，file:// 零 fetch）
├── evidence_v05/public/           # v0.5 轻量公开证据包与零依赖标准库复算脚本
├── survey_v05/                    # v0.5 问卷 CSV 模板与隔离测试夹具（SYNTHETIC_FIXTURE）
├── tests/c2c/ & tests/browser/    # Python/C++/Node 自动化测试与真实 Chromium 浏览器验收脚本
├── scripts/                       # 校验、研究分析、建站、画图、证据打包与复现脚本
└── docs/                          # 历史版本报告、用户需求、商业试算、问卷套件、部署手册与课堂剧本
```

- 启动本地完整交易终端：`make c2c-demo` / `make sim-demo`
- 运行核心编译与全套测试：`make -B build-c2c-core && make test-c2c && make c2c-check && make sim-check`
- 重现 v0.4.2 全量 16,944 轮历史实验：`SIM_WORKERS=12 bash scripts/reproduce_v042.sh`
- 详细仿真机制与历史回测报告：[SIMULATION_ZH.md](SIMULATION_ZH.md)、[BACKTEST_ZH.md](BACKTEST_ZH.md)、[V0.4.2_RESULTS_ZH.md](V0.4.2_RESULTS_ZH.md)、[V0.4.2_FIXES_ZH.md](V0.4.2_FIXES_ZH.md)。
