"""Chinese Markdown report generator grounded strictly in actual backtest execution results."""

from __future__ import annotations

from typing import Any


def _fmt_fen(val: int | float | None) -> str:
    if val is None:
        return "—"
    return f"{val:+.2f} 分" if isinstance(val, float) else f"{val:+d} 分"


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "null"
    return f"{val * 100:.2f}%"


def render_backtest_markdown(summary: dict[str, Any]) -> str:
    """Render a reproducible Chinese backtest report strictly from real summary.json data."""
    lines: list[str] = []
    mode_tag = "快速验收模式（开发种子）" if summary.get("is_quick_mode") else (
        "正式主检验模式（评估种子）" if summary.get("mode") == "primary" else "完整回测矩阵模式"
    )
    lines.append(f"# TokenX v0.3 配对回测报告（模拟数据） — `{summary['batch_id']}`")
    lines.append("")
    lines.append("> **模拟数据声明**：本报告全部结果均来自离线合成市场与真实 `C2CExchangeService` / C++20 撮合内核的事件驱动仿真，不代表任何真实厂商套餐实测数据，不得外推为真实交易收益保证。")
    lines.append("")
    lines.append("## 1. 实验规模与元数据")
    lines.append("")
    lines.append(f"- 运行模式：{mode_tag}")
    lines.append(f"- 市场配置：`preset={summary['preset']}`，场景版本 `{summary['scenario_version']}`，策略参数版本 `{summary['strategy_params_version']}`")
    lines.append(f"- 冲击情景：`{', '.join(summary['shocks'])}`")
    lines.append(f"- 种子数量：`n = {summary['n_seeds']}`（`{summary['seeds'][0]} .. {summary['seeds'][-1]}`）")
    lines.append(f"- 已完成仿真轮次：`{summary['completed_runs']}`（失败 `{len(summary.get('failed_runs', {}))}` 轮），总耗时 `{summary['elapsed_total_s']}s`")
    lines.append(f"- 配置摘要 (`config_digest`)：`{summary['config_digest']}`")
    lines.append("")
    lines.append("## 2. 经济效用口径与记账守恒")
    lines.append("")
    lines.append("- 个人已实现净效用：`U_i = (终局可用资金 + 终局冻结资金 - 初始资金) + 按时完成任务价值 - 经济摩擦`（单位：整数分；买方每笔成功交割计 100 分摩擦，卖方 0 分；终局冻结资金严格为 0）。")
    lines.append("- 全市场总福利：`W = ΣU_i = 全部按时完成任务价值 - 全部经济摩擦`，每轮均通过整数断言与旧账本守恒核验。")
    lines.append("- 物理额度口径严格分列：`WEEKLY` 以 `bp` 计量，`FIXED` 以 `点` 计量，绝不混加。")
    lines.append("")

    # Section 3: Primary prespecified test (BASE B2 - B1 single buyer)
    pt = summary.get("primary_test_b2_vs_b1_base")
    if pt:
        lines.append("## 3. 预先指定的主检验：BASE 单买方替换 `B2 (TERM) − B1 (FLAT)`")
        lines.append("")
        lines.append(f"- 独立配对样本数：`n = {pt['n_seeds']}` 个种子（每种子仅轮换 1 名 WEEKLY 目标买方，背景为 `B2/S2`）")
        lines.append(f"- 均值差：`{_fmt_fen(pt['mean'])}`；中位数差：`{_fmt_fen(pt['median'])}`；P10：`{_fmt_fen(pt['p10'])}`")
        lines.append(f"- 胜 / 平 / 负：`{pt['win_count']} / {pt['tie_count']} / {pt['loss_count']}`（胜率 `{_fmt_pct(pt['win_rate'])}`，亏损概率 `{_fmt_pct(pt['loss_prob'])}`）")
        lines.append(f"- 2,000 次固定种子配对 Bootstrap 95% 百分位区间：`[{pt['ci95_low']}, {pt['ci95_high']}] 分`（跨零：`{'是' if pt['ci_crosses_zero'] else '否'}`）")
        lines.append(f"- 统计解读：{pt['evidence_note']}")
        if pt.get("worst_sample"):
            ws = pt["worst_sample"]
            lines.append(
                f"- 最差样本：`seed={ws['master_seed']}`，目标主体 `{ws['agent_id']}`，"
                f"`B2={ws['a_utility_fen']} 分`，`B1={ws['b_utility_fen']} 分`，差值 `{ws['diff_fen']:+d} 分`。"
            )
        lines.append("")

    # Section 4: Single-agent replacement tables
    sb_by_shock = summary.get("single_buyer_by_shock", {})
    if sb_by_shock:
        lines.append("## 4. 实验一（买方单主体替换，背景 `B2/S2`）")
        lines.append("")
        lines.append("| 冲击情景 | 策略 | 样本数 | 平均净效用 (分) | 平均现金变化 (分) | 平均完成任务数 | 平均过期 (bp) | 成交比例 | 平均时间加权冻结 (分) |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for sh, smap in sb_by_shock.items():
            for code, st in smap.items():
                lines.append(
                    f"| {sh} | {code} | {st['n_seeds']} | {st['mean_net_utility_fen']:.2f} | "
                    f"{st['mean_cash_delta_fen']:+.2f} | {st['mean_tasks_completed']:.2f}/{st['mean_tasks_total']:.2f} | "
                    f"{st['mean_expired_units']:.1f} | {_fmt_pct(st['settled_buy_rate'])} | {st['mean_time_weighted_frozen_fen']:.1f} |"
                )
        lines.append("")

    ss_by_shock = summary.get("single_seller_by_shock", {})
    if ss_by_shock:
        lines.append("## 5. 实验一（卖方单主体替换，背景 `B2/S2`）")
        lines.append("")
        lines.append("| 冲击情景 | 策略 | 样本数 | 平均净效用 (分) | 平均现金变化 (分) | 平均自用完成任务 | 平均过期 (bp) | 卖出成交比例 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
        for sh, smap in ss_by_shock.items():
            for code, st in smap.items():
                lines.append(
                    f"| {sh} | {code} | {st['n_seeds']} | {st['mean_net_utility_fen']:.2f} | "
                    f"{st['mean_cash_delta_fen']:+.2f} | {st['mean_tasks_completed']:.2f} | "
                    f"{st['mean_expired_units']:.1f} | {_fmt_pct(st['settled_sell_rate'])} |"
                )
        lines.append("")

    # Section 6: Market-wide replacement
    mw_by_shock = summary.get("market_wide_by_shock", {})
    if mw_by_shock:
        lines.append("## 6. 实验二：全市场策略替换（注意：全市场切换效果不可等同于个人单独切换收益）")
        lines.append("")
        lines.append("| 冲击情景 | 策略组合 | 总福利 W (分) | ΔW vs 无交易 (分) | WEEKLY 福利 | FIXED 福利 | 完成任务 | 成交笔数 | 交割成功率 | WEEKLY 过期率 | WEEKLY 已购使用率 | FIXED 过期率 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for sh, mmap in mw_by_shock.items():
            for combo, st in mmap.items():
                lines.append(
                    f"| {sh} | {combo} | {st['mean_welfare_fen']:.1f} | {st.get('delta_welfare_vs_no_trade_fen', 0.0):+.1f} | "
                    f"{st['mean_weekly_welfare_fen']:.1f} | {st['mean_fixed_welfare_fen']:.1f} | "
                    f"{st['mean_tasks_completed']:.1f}/{st['mean_tasks_total']:.1f} | {st['mean_settled_count']:.2f} | "
                    f"{_fmt_pct(st['mean_delivery_success_rate'])} | {_fmt_pct(st['mean_weekly_expiry_rate'])} | "
                    f"{_fmt_pct(st['mean_weekly_purchased_utilization'])} | {_fmt_pct(st['mean_fixed_expiry_rate'])} |"
                )
        lines.append("")

    # Section 7: Paired comparisons & ablations
    comps = summary.get("paired_comparisons_by_shock", {})
    if comps:
        lines.append("## 7. 关键配对差值与消融汇总（95% 配对 Bootstrap 区间）")
        lines.append("")
        lines.append("| 冲击情景 | 对比项 | 样本数 | 均值差 (分) | 中位数 (分) | 95% CI (分) | 胜/平/负 | 亏损概率 | 最差样本 (seed / 差值) |")
        lines.append("|---|---|---:|---:|---:|---|---:|---:|---|")
        for sh, cmap in comps.items():
            for cid, bs in cmap.items():
                ws = bs.get("worst_sample") or {}
                w_txt = f"seed={ws.get('master_seed')} ({ws.get('diff_fen'):+d})" if ws else "—"
                lines.append(
                    f"| {sh} | {cid} | {bs['n_seeds']} | {_fmt_fen(bs['mean'])} | {_fmt_fen(bs['median'])} | "
                    f"[{bs['ci95_low']}, {bs['ci95_high']}] | {bs['win_count']}/{bs['tie_count']}/{bs['loss_count']} | "
                    f"{_fmt_pct(bs['loss_prob'])} | {w_txt} |"
                )
        lines.append("")

    # Section 8: Worst / negative case & replay command
    wc = summary.get("worst_case_detail")
    if wc:
        lines.append("## 8. 策略失利 / 最小差值具体样本与可复现重放命令")
        lines.append("")
        kind_label = "负差值（B2 劣于 B1）" if wc["is_negative"] else "最小差值（未见严格负例）"
        lines.append(
            f"- 样本定位：{wc['scope']}，`seed={wc['master_seed']}`，目标主体 `{wc['agent_id']}`（{kind_label}）。"
        )
        lines.append(
            f"- 指标明细：`B2` 净效用 `{wc['a_utility_fen']} 分`（完成任务 `{wc.get('a_tasks')}`，现金变化 `{wc.get('a_cash_delta_fen')} 分`，过期 `{wc.get('a_expired_units')} bp`）；"
            f"`B1` 净效用 `{wc['b_utility_fen']} 分`（完成任务 `{wc.get('b_tasks')}`，现金变化 `{wc.get('b_cash_delta_fen')} 分`，过期 `{wc.get('b_expired_units')} bp`）；差值 `{wc['diff_fen']:+d} 分`。"
        )
        lines.append("- 一键重放命令：")
        lines.append("```bash")
        lines.append(
            f"PYTHONPATH=src python3 -m tokenx.c2c.sim.cli replay --preset {summary['preset']} "
            f"--shock {wc['shock_name']} --seed {wc['master_seed']} --bg-buyer B2 --bg-seller S2 "
            f"--target-agent {wc['agent_id']} --target-strategy B2"
        )
        lines.append(
            f"PYTHONPATH=src python3 -m tokenx.c2c.sim.cli replay --preset {summary['preset']} "
            f"--shock {wc['shock_name']} --seed {wc['master_seed']} --bg-buyer B2 --bg-seller S2 "
            f"--target-agent {wc['agent_id']} --target-strategy B1"
        )
        lines.append("```")
        lines.append("")

    # Section 9: Limitations
    lines.append("## 9. 样本局限与不可推断边界")
    lines.append("")
    lines.append("- 本实验所有需求到达、耗量情景、价格锚点和交割延迟均为合成假设参数，用于机理比较与量化教学，不可外推为任何真实 AI 套餐的收益保证。")
    lines.append("- 单主体替换与全市场替换回答的是不同问题：前者衡量个体在给定市场环境下的边际改单收益，后者包含内生流动性与盘口均衡变动。")
    lines.append("- 本版保留整包交易、单包消耗不可跨包拼接、无二次转售、硬时刻 `use_at` 执行等约束；因此未成交或低利用率可能源于整包匹配摩擦而非策略本身无效。")
    lines.append("")
    return "\n".join(lines)
