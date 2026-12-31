# TokenX v0.2 — AI 套餐剩余额度跨期限双向报价与自动撮合模拟交易系统

北京大学《当代量化交易系统的原理与实现》课程大作业项目。

TokenX 面向个人消费者的 AI 模型套餐剩余额度 C2C 现货交易市场：卖家可将本期未用完的订阅余量（`WEEKLY`，整数 `bp`，`1 pp = 100 bp`）或明确点数包（`FIXED`，整数点数）整包挂牌出售；买家既可以指定卖单手动直购，也可以提交**按剩余可用时间分档的 1–8 档阶梯限价买单**，由 C++20 确定性撮合引擎跨到期时间自动匹配并进入临期交割闭环。

> **模拟边界声明**：本项目为纯离线课程模拟系统，所有账户、资金、额度、撮合与交割均为模拟数据，不访问真实模型服务、密钥、SSH、支付或外网。

---

## v0.2 核心新增机制（完全兼容 v0.1）

1. **跨期限合约兼容与精确批次绑定**
   - 保留 `order_book.hpp` 精确到期 `spec_key` / `spec_rank` 分组；在此之上按 `plan_id`、`contract_type`、`quantity_units`、`rule_version` 及实际批次条款（档位、模型范围、共享池）形成跨到期候选集合。
   - 匹配成功后仍严格绑定原卖家来源、周期编号、共享池、规则版本与精确到期时刻 `E`，禁止跨期替换、拆单或二次转售。
2. **买方 1–8 档阶梯限价委托 (`BID`) 与单次上限冻结**
   - 每档表示「保证最少还能用多少秒 (`min_remaining_s`)，最多付多少分 (`limit_fen`)」：时间门槛严格递增且 `> 0`，限价正整数且不下降；第 1 档为最低可用时长 `H`，最高档为预留上限 `M`。
   - 买单入簿只冻结一次 `M`；撤单或到达失效时刻 `Lb` 全额退还 `M`；自动撮合锁定成交价 `P` 后立即退还 `M − P`，仅留 `P` 作为待交割冻结。
3. **C++20 统一逐对可成交性与连续撮合规则**
   - 预览、实撮与参考到期盘口共用同一 C++20 实现（`core/include/tokenx_c2c/matching_engine.hpp`）。
   - `D = min(t + 600, E − H)`（`D < t` 不撮合，`D = t` 可当秒交割），买方保证有效时长 `R = E − D`（精确到整数秒，少 1 秒即降档）。
   - 有效买价 `B` 为满足 `min_remaining_s <= R` 的最高 `limit_fen`，仅 `B >= A` 成交。
   - **新买单吃盘 (`P = A`)**：按相对限价节省 `B − A` 降序 → `A` 升序 → `E` 升序 → 共享单调 `priority_seq` 升序 → 稳定 ID 升序。
   - **新卖单 / 临期降价吃盘 (`P = B`，绝不用最高档 `M`)**：按 `B` 降序 → `priority_seq` 升序 → 稳定 ID 升序。
4. **卖方可选一次临期自动降价与事件驱动模拟时钟**
   - 卖方挂牌时可配置一次自动降价（`now < T < Ls <= E`，`0 < 新价 < 原价`）；到点 `T` 若仍 `OPEN` 则按新价取新 `priority_seq` 立即撮合，且保证重启不重复触发。
   - `advance_clock` 改为按关键事件时刻（`D+1` 超时、`Lb`/`Ls`/`E` 失效、`T` 降价及新产生的 `D+1`）严格顺序推进，禁止逐秒轮询与系统墙钟；一次快进与分步推进经济结果与业务事件顺序完全一致。
5. **无损迁移与强化守恒断言**
   - 自动检测并幂等升级 v0.1 SQLite 数据库（保留历史订单、冻结和待交割，按 `(created_at_ms, order_id)` 确定性回填 `priority_seq`）。
   - 每次写事务均经 C++20 校验：全局资金守恒、逐批额度守恒，以及逐户 `wallets.frozen_fen = 该户 OPEN 买单预留总额 + 该户 PENDING 交割 price_fen 总额`。

---

## 系统架构

```text
TokenX/
├── core/
│   ├── include/tokenx_c2c/
│   │   ├── types.hpp             # 定点数（fen / bp / 点数 / 整数秒）结构定义
│   │   ├── order_book.hpp        # 同规格排序 + 跨期限兼容性键
│   │   ├── matching_engine.hpp   # 阶梯校验、逐对评估、双向连续撮合、参考到期买盘投影
│   │   ├── settlement_engine.hpp # D=min(t+600, E-H)、7 项交割核验与逐户冻结守恒
│   │   └── valuation.hpp         # WEEKLY / FIXED 独立估值与时间曲线引擎
│   └── src/
│       ├── tokenx_c2c_py.cpp     # CPython 3.12 扩展 (_tokenx_c2c_core)
│       └── core_test.cpp         # C++20 单元测试（含 v0.1 + v0.2 撮合与守恒）
├── src/tokenx/c2c/
│   ├── db.py                     # SQLite WAL、v2 表结构与 v0.1→v0.2 幂等迁移
│   ├── seed.py                   # 2026-12-31 17:50 演示种子数据
│   ├── valuation.py              # 独立估值与参考阶梯建议（与授权限价分离）
│   ├── service.py                # 共享 _lock_pair_in_tx、双向撮合、降价与事件驱动时钟
│   ├── api.py                    # Starlette HTTP API（含买单、预览、跨期限盘口）
│   └── __main__.py               # 本地服务 CLI 入口
├── web/dist/                     # 离线中文交易终端（HTML5/CSS3/ES2022/SVG）
├── tests/c2c/                    # 38+ 项自动化测试（含 v0.1/v0.2 场景、并发、回滚、旧库迁移）
├── scripts/c2c_check.py          # 14 项真实本地 HTTP (trust_env=False) 端到端验收
├── docs/CLASSROOM_DEMO_ZH.md     # 中文课堂两分钟演示手册
└── Makefile                      # make c2c-demo / make test-c2c / make c2c-check
```

---

## 快速启动与验证

```bash
# 1. 构建 C++20 扩展并启动本地模拟交易终端（默认 http://127.0.0.1:8765）
make c2c-demo

# 2. 编译并运行 C++20 内核测试 + Python 全套测试套件
make test-c2c

# 3. 使用独立临时数据库通过真实 HTTP 接口运行 14 项全链路验收
make c2c-check
```

详细两分钟课堂演示剧本与机制解析请参见 [docs/CLASSROOM_DEMO_ZH.md](docs/CLASSROOM_DEMO_ZH.md)。
