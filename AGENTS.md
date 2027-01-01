# TokenX v0.5.1 Workspace Guide

TokenX 是面向个人消费者的 AI 套餐剩余额度 C2C 模拟交易、到期决策与多主体量化回测系统（北京大学《当代量化交易系统的原理与实现》课程期末大作业）。

- **已交引擎与实验基线（v0.4.2，`bfae2ef8b537a3dca5b2cc83c0d1839dc5d71ee1`；v0.5 审查基线 `a8ba0139fa6716fd502fb89d590a5af8e82cfbfa`）**：完整保留 v0.1–v0.4.2 全部代码、测试与 5 组 12 批次 **16,944 轮**回测。**v0.5 / v0.5.1 完全复用 `ENGINE_VERSION = "0.4.2"` 与冻结经济代码指纹（`195ab597021339a3887101c4104610534de84449db433a8e62e407f998d9172c`），未改动 `core/` 或历史实验参数。**
- **v0.5 / v0.5.1 增量交付内容**：
  - 浏览器端可交互工作台与自包含离线双击包（`site/` + `offline/tokenx_v05_offline.html` + `offline/tokenx_v05_survey.html`，基于 `scripts/build_v05_demo_data.py` 驱动真实 C++20 内核生成的 55 个权威案例，零 JS 近似撮合器，含纯函数可单测两阶段串行「我能用完吗？」到期决策计算器 `web/v05_src/calculator.js` 与动态 0–500 bps 扫描实时费率压力测试）；
  - 轻量可复算公开证据包（`evidence_v05/public/`，含逐包配对表 `group_c_lot_pairs.csv`、精确整数固定成本覆盖、100/300/301 bps 种子级 Bootstrap、零依赖标准库联表复算脚本 `recompute_v05_public.py` 与 `SHA256SUMS.json`）；
  - 有证据的用户需求研究与独立无锚定小调查草案管线（`docs/DEMAND_ZH.md`、`docs/SURVEY_KIT_ZH.md`、`survey_v05/`、`scripts/analyze_v05_survey.py`；当前真实一手样本数为 `0`，严格拒绝 `SYNTHETIC_FIXTURE` 混入）；
  - 商业价值与逐包归因分析（`docs/BUSINESS_V05_ZH.md`）、数据生成 SVG 图（`docs/assets/v05_*.svg`）、正式期末报告根 `README.md`、固定锁文件（`package.json` + `package-lock.json`）的 GitHub Pages 自定义工作流（`.github/workflows/pages.yml`）与真实无头 Chromium 端到端验收（`tests/browser/`，含 6,012 点逐点对账与显式线上验收 `make check-live-pages`）。

## 目录结构

- `core/`：C++20 确定性交易内核与 CPython C-API 扩展 `_tokenx_c2c_core`（手动交易、浏览器预计算网格与多主体仿真的唯一权威撮合规则）。
- `src/tokenx/c2c/`：Python 权威交易所服务、`valuation` 定价、SQLite WAL 事务持久化、HTTP API 与 `sim/` 多主体仿真回测层。
- `web/dist/`：本地完整离线交易与仿真终端（`make c2c-demo` / `make sim-demo`）。
- `web/v05_src/`：v0.5 浏览器工作台与独立零锚定问卷源码；由 `scripts/build_v05_site.py` 编译至 `site/`（白名单静态站点）和 `offline/`（双击自包含 HTML）。
- `evidence_v05/public/`：轻量公开证据 CSV/JSON、55 案例引擎网格、零依赖复算脚本与 `SHA256SUMS.json`。
- `survey_v05/`：问卷 CSV 模板与隔离测试夹具（原始真实答卷放 `.gitignore` 忽略目录 `data/c2c/survey_responses/`）。
- `tests/c2c/` 与 `tests/browser/`：C++/Python/Node 自动化测试与真实 Chromium 端到端验收测试。
- `docs/`：`DEMAND_ZH.md`、`SURVEY_KIT_ZH.md`、`BUSINESS_V05_ZH.md`、`PAGES_DEPLOY_ZH.md`、`CLASSROOM_DEMO_ZH.md`、`HISTORY_ZH.md`、`V0.4.2_*` 及历史归档（全部使用仓库相对链接）。

## 常用命令

- `make demo-build` / `make demo-serve` / `make demo-check` / `make check-live-pages LIVE_URL=...`：构建 `site/` 与 `offline/`、在 `/TokenX/` 子路径启动本地预览、执行计算器单测与真实 Chromium 桌面+手机及 6,012 点对账验收、显式验收已部署 Pages 线上地址。
- `make business-v05` / `make survey-v05` / `make evidence-v05` / `make verify-v05`：从已核验的 v0.4.2 套件重算商业证据、处理真实匿名问卷、运行标准库独立复算、执行 v0.5 全量抽样重跑与防篡改负测。
- `make c2c-demo` / `make sim-demo`：启动本地完整交易与仿真终端（默认 `http://127.0.0.1:8765`）。
- `make -B build-c2c-core && make test-c2c && make c2c-check && make sim-check`：重编 C++20 内核并运行全部自动化测试与真实 HTTP 端到端验收。
- `SIM_WORKERS=12 bash scripts/reproduce_v042.sh`：历史 v0.4.2 全量 16,944 轮复现脚本（完整保留）。

## 安全与边界约束

- 全系统均为课程离线合成模拟数据与模拟资金，严禁访问真实模型 API、SSH、用户密钥、真实支付服务或外网；不宣称真实转让合法或保证商业盈利。
- 仍为一单一整包交易，原始到期时刻不可变，交割后过期风险由买方承担，禁止拆单、拼包或二次转售；所有金额（分）、费率（整数基点）、额度（`bp`/点数）与时间（整数秒）均使用整数定点数。
- 严禁创建或污染 `data/c2c/tokenx_c2c.db`，严禁覆盖历史 `data/c2c/backtests/` 套件，严禁将私有问卷原始答卷提交到 Git 或打包进静态站点，严禁未经用户明确授权自动 `git commit`、`git push`、部署 Pages 或对外发布。
