"""Chinese Markdown report generator grounded strictly in actual v0.3.2 backtest execution results."""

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


def _fmt_ratio(obj: dict[str, Any] | None) -> str:
    if obj is None:
        return "不可用"
    if obj.get("value") is None:
        return f"null ({obj.get('null_reason', '无分母')})"
    return f"{obj['value'] * 100:.2f}% ({obj['numerator']}/{obj['denominator']})"


def render_backtest_markdown(summary: dict[str, Any]) -> str:
    """Render a reproducible Chinese backtest report strictly from real summary.json data."""
    lines: list[str] = []
    ver = summary.get("engine_version", "0.4.0")
    mmode = summary.get("market_mode", "LEGACY")
    mode = summary.get("mode", "")
    mode_tag = (
        f"快速验收模式（{mmode} 开发种子，不做显著性推断）"
        if summary.get("is_quick_mode")
        else (
            f"v0.4.1 全新五情景样本外主检验模式（{mmode} 冻结样本外集）"
            if mode == "group_c_oos"
            else (
                f"v0.4.1 事后消融复现模式（{mmode} 3001–3120 BASE）"
                if mode == "group_b_ablation"
                else (
                    f"v0.4.1 分布变化压力测试模式（{mmode} 5001–5064 八环境）"
                    if mode == "group_d_shift"
                    else (
                        f"正式主检验模式（{mmode} 冻结新验证集）"
                        if mode == "dynamic_val"
                        else (f"正式主检验模式（{mmode} 冻结评估种子）" if mode == "primary" else f"完整回测矩阵模式（{mmode}）")
                    )
                )
            )
        )
    )
    lines.append(f"# TokenX v{ver} 配对回测报告（模拟数据） — `{summary['batch_id']}`")
    lines.append("")
    lines.append("> **模拟数据与推断边界声明**：本报告全部结果均来自离线合成市场与真实 `C2CExchangeService` / C++20 撮合内核的事件驱动仿真，不代表任何真实厂商套餐实测数据，不得外推为真实交易收益保证。初始订阅费视为已支付的沉没成本，本实验仅比较剩余额度处置带来的增量价值。")
    lines.append("")
    lines.append("## 1. 实验规模与元数据")
    lines.append("")
    lines.append(f"- 引擎版本：`v{ver}`；市场模式：`{mmode}`；代码提交：`{summary.get('code_version', 'unknown')}`（dirty=`{summary.get('git_dirty')}`）；代码内容指纹 (`code_fingerprint`)：`{summary.get('code_fingerprint', '')}`")
    lines.append(f"- 运行模式：{mode_tag}")
    lines.append(f"- 市场配置：`preset={summary['preset']}`，场景版本 `{summary['scenario_version']}`，策略参数版本 `{summary['strategy_params_version']}`，Bootstrap 规则 `{summary.get('bootstrap_rule', 'legacy_v032_rule')}` (`B={summary.get('bootstrap_resamples', 2000)}`)")
    lines.append(f"- 冲击情景：`{', '.join(summary['shocks'])}`")
    lines.append(f"- 种子数量：`n = {summary['n_seeds']}`（`{summary['seeds'][0]} .. {summary['seeds'][-1]}`）")
    lines.append(
        f"- 已完成仿真轮次：`{summary['completed_runs']}`（失败 `{len(summary.get('failed_runs', {}))}` 轮，缺项 `{len(summary.get('missing_keys', []))}` 轮，提前交易违规 `{summary.get('early_entry_violation_total', 0)}` 次），总耗时 `{summary['elapsed_total_s']}s`"
    )
    lines.append(f"- 配置摘要 (`config_digest`)：`{summary['config_digest']}`；整体校验通过：`{summary.get('validation_ok', True)}`")
    lines.append("")
    lines.append("## 2. 经济效用口径与三类分母说明")
    lines.append("")
    lines.append("- **个人已实现净效用**：`U_i = (终局可用资金 + 终局冻结资金 - 初始资金) + 按时完成任务价值 - 经济摩擦`（整数分；每笔成功购入计买方摩擦 100 分、卖方 0 分，失败与超时不扣；终局冻结严格为 0）。")
    lines.append("- **全市场总福利与双侧恒等式**：每轮严格验证 `W = ΣU_i = ΣU_买方 + ΣU_卖方 = 全部完成任务价值 - 全部经济摩擦`。")
    lines.append("- **三类分母严格区分**：")
    lines.append("  1. **相对跑输率 (`ΔU < 0`)**：配对差小于 0 的种子数 ÷ 有效配对种子数（全市场配对表记为「总福利低于对照比例」）；")
    lines.append("  2. **绝对负效用率 (`U < 0`)**：净效用严格小于 0 的主体样本数 ÷ 全部对应主体样本数（含未成交）；")
    lines.append("  3. **成交条件下负效用率 (`U < 0 | settled > 0`)**：仅在至少完成 1 笔成功交割的主体样本内计算。")
    lines.append("- **物理额度口径**：`WEEKLY (bp)` 与 `FIXED (点)` 严格分列，且区分「含未成交样本的人均过期量」「已购总过期量/实际买入量」与「市场总体过期率」。")
    lines.append("")

    # Section 3: Primary prespecified test + decomposition + regular/rush subgroups
    pt5 = summary.get("primary_test_v041_5shock_b4_vs_b2")
    if isinstance(pt5, dict) and pt5.get("available"):
        lines.append("## 3. v0.4.1 确认性主检验：五情景等权平均 `d_s = Σ_h [U_target(B4,s,h) − U_target(R,s,h)] / 5`")
        lines.append("")
        lines.append(f"- 独立重抽单位：`n = {pt5['n_seeds']}` 个种子（每种子整组保留 5 情景，绝不视作 600 独立样本；{pt5.get('equal_weight_disclaimer', '')}）")
        lines.append(f"- 均值差：`{_fmt_fen(pt5['mean'])}`；中位数差：`{_fmt_fen(pt5['median'])}`；P10：`{_fmt_fen(pt5['p10'])}`")
        lines.append(f"- 胜 / 平 / 负：`{pt5['win_count']} / {pt5['tie_count']} / {pt5['loss_count']}`（胜率 `{_fmt_pct(pt5['win_rate'])}`，相对跑输率 `{_fmt_pct(pt5['underperform_rate'])}`）")
        lines.append(f"- {pt5.get('n_resamples', 10000):,} 次种子配对 Bootstrap 95% 区间：`[{pt5['ci95_low']}, {pt5['ci95_high']}] 分`（跨零：`{'是' if pt5['ci_crosses_zero'] else '否'}`）；99% 区间：`[{pt5['ci99_low']}, {pt5['ci99_high']}] 分`")
        lines.append(f"- 五情景逐项 Bonferroni 99% 区间全部严格大于零：`{'是' if pt5.get('all_five_shocks_bonferroni_99_positive') else '否'}`")
        lines.append("")
        lines.append("| 情景 | 均值差 (分) | 95% CI (分) | Bonferroni 99% CI (分) | 99% 严格>0 | 胜/平/负 |")
        lines.append("|---|---:|---|---|---|---:|")
        for sh, info in (pt5.get("per_shock_bonferroni_99") or {}).items():
            lines.append(
                f"| {sh} | {_fmt_fen(info['mean'])} | [{info['ci95_low']}, {info['ci95_high']}] | "
                f"[{info['ci99_low']}, {info['ci99_high']}] | {'是' if info['bonferroni_99_strictly_positive'] else '否'} | "
                f"{info['win_count']}/{info['tie_count']}/{info['loss_count']} |"
            )
        lines.append("")

    pt = summary.get("primary_test_b4_vs_b2_base") if mmode == "DYNAMIC" else summary.get("primary_test_b2_vs_b1_base")
    pt_title = "BASE 单买方替换 `B4 (DYNAMIC) − B2 (TERM)`" if mmode == "DYNAMIC" else "BASE 单买方替换 `B2 (TERM) − B1 (FLAT)`"
    if pt:
        sec_no = "3.2" if (isinstance(pt5, dict) and pt5.get("available")) else "3."
        lines.append(f"## {sec_no} {'BASE 分情景' if sec_no == '3.2' else '预先指定的主检验：'}{pt_title}")
        lines.append("")
        lines.append(f"- 独立配对样本数：`n = {pt['n_seeds']}` 个种子（每种子按 `select_target_agents` 轮换 1 名 WEEKLY 目标买方，背景固定 `B2/S2`）")
        lines.append(f"- 均值差：`{_fmt_fen(pt['mean'])}`；中位数差：`{_fmt_fen(pt['median'])}`；P10：`{_fmt_fen(pt['p10'])}`")
        lines.append(f"- 胜 / 平 / 负：`{pt['win_count']} / {pt['tie_count']} / {pt['loss_count']}`（胜率 `{_fmt_pct(pt['win_rate'])}`，相对跑输率 `{_fmt_pct(pt.get('underperform_rate', pt.get('loss_prob')))}`）")
        lines.append(f"- {pt.get('n_resamples', 2000):,} 次固定种子配对 Bootstrap 95% 百分位区间：`[{pt['ci95_low']}, {pt['ci95_high']}] 分`（跨零：`{'是' if pt['ci_crosses_zero'] else '否'}`）")
        lines.append(f"- 统计解读：{pt['evidence_note']}")
        if pt.get("worst_sample"):
            ws = pt["worst_sample"]
            a_lbl, b_lbl = ("B4", "B2") if mmode == "DYNAMIC" else ("B2", "B1")
            lines.append(
                f"- 最差样本：`seed={ws['master_seed']}`，目标主体 `{ws['agent_id']}`，"
                f"`{a_lbl}={ws['a_utility_fen']} 分`，`{b_lbl}={ws['b_utility_fen']} 分`，差值 `{ws['diff_fen']:+d} 分`。"
            )

        dec = summary.get("primary_decomposition") or {}
        if dec.get("available"):
            lines.append("")
            a_lbl, b_lbl = ("B4", "B2") if mmode == "DYNAMIC" else ("B2", "B1")
            lines.append(f"### 3.1 主检验均值差精确分解（`{a_lbl} − {b_lbl} = 货款节省 + 摩擦节省 + 任务价值变化`）")
            lines.append("")
            lines.append(
                f"- 总均值差 `{dec['mean_diff_fen']:+.2f} 分` = 货款节省 `{dec['mean_cash_payment_saving_fen']:+.2f} 分` + "
                f"摩擦节省 `{dec['mean_friction_saving_fen']:+.2f} 分` + 任务价值变化 `{dec['mean_task_value_delta_fen']:+.2f} 分`（平均多完成任务 `{dec['mean_extra_tasks']:+.2f}` 组）。"
            )
            subs = dec.get("subgroups_exploratory") or {}
            if subs:
                lines.append("")
                lines.append(f"| 探索性角色分组 | 样本数 | `{a_lbl}−{b_lbl}` 均值差 (分) | 95% CI (分) | 胜/平/负 | 货款节省 (分) | 摩擦节省 (分) | 任务价值变化 (分) | 平均多完成任务 |")
                lines.append("|---|---:|---:|---|---:|---:|---:|---:|---:|")
                for role, sg in subs.items():
                    wtl = sg["win_tie_loss"]
                    lines.append(
                        f"| {role} | {sg['n_seeds']} | {sg['mean_diff_fen']:+.2f} | [{sg['ci95_low']}, {sg['ci95_high']}] | "
                        f"{wtl[0]}/{wtl[1]}/{wtl[2]} | {sg['mean_cash_payment_saving_fen']:+.2f} | "
                        f"{sg['mean_friction_saving_fen']:+.2f} | {sg['mean_task_value_delta_fen']:+.2f} | {sg['mean_extra_tasks']:+.2f} |"
                    )
            gdiff = dec.get("rush_minus_regular_direct_test") or {}
            if gdiff.get("available"):
                lines.append("")
                lines.append(
                    f"- **组间直接差异检验（赶工组 − 常规组）**：均值差 `{gdiff['group_diff_fen']:+.2f} 分`，"
                    f"{gdiff['n_resamples']:,} 次组内独立重抽 95% CI `[{gdiff['ci95_low']}, {gdiff['ci95_high']}] 分`（跨零：`{'是' if gdiff['ci_crosses_zero'] else '否'}`）。"
                )
        lines.append("")

    # Section 4: Single-buyer replacement
    sb_by_shock = summary.get("single_buyer_by_shock", {})
    if sb_by_shock:
        lines.append("## 4. 实验一（单买方替换，背景 `B2/S2`；探索性对比）")
        lines.append("")
        lines.append("| 冲击情景 | 策略 | 样本数 | 均值净效用(分) | 现金变化(分) | 完成/总任务 | 含未成交人均过期(bp) | 已购过期率 | 成交率 (3h/5h/9h 买入笔数) | 绝对负效用率(U<0) | 成交条件下负效用率 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---|---|---|---|")
        for sh, smap in sb_by_shock.items():
            for code, st in smap.items():
                tc = st.get("initial_term_counts") or {}
                term_str = f"{tc.get('3h', 0)}/{tc.get('5h', 0)}/{tc.get('9h', 0)}"
                lines.append(
                    f"| {sh} | {code} | {st['n_seeds']} | {st['mean_net_utility_fen']:.2f} | "
                    f"{st['mean_cash_delta_fen']:+.2f} | {st['mean_tasks_completed']:.2f}/{st['mean_tasks_total']:.2f} | "
                    f"{st['mean_expired_units']:.1f} | {_fmt_ratio(st.get('purchased_expiry_rate'))} | "
                    f"{_fmt_pct(st['settled_buy_rate'])} ({term_str}) | {_fmt_ratio(st.get('abs_negative_utility_rate'))} | "
                    f"{_fmt_ratio(st.get('settled_negative_utility_rate'))} |"
                )
        lines.append("")

    # Section 5: Single-seller replacement + markdown trigger diagnostics
    ss_by_shock = summary.get("single_seller_by_shock", {})
    if ss_by_shock:
        lines.append("## 5. 实验一（单卖方替换，背景 `B2/S2`；探索性对比）")
        lines.append("")
        lines.append("| 冲击情景 | 策略 | 样本数 | 均值净效用(分) | 现金变化(分) | 自用任务 | 含未成交人均过期(bp) | 卖出率 | 绝对负效用率(U<0) |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---|")
        for sh, smap in ss_by_shock.items():
            for code, st in smap.items():
                lines.append(
                    f"| {sh} | {code} | {st['n_seeds']} | {st['mean_net_utility_fen']:.2f} | "
                    f"{st['mean_cash_delta_fen']:+.2f} | {st['mean_tasks_completed']:.2f} | "
                    f"{st['mean_expired_units']:.1f} | {_fmt_pct(st['settled_sell_rate'])} | "
                    f"{_fmt_ratio(st.get('abs_negative_utility_rate'))} |"
                )
        md_by_shock = summary.get("markdown_diagnostics_by_shock") or {}
        if any(md_by_shock.values()):
            lines.append("")
            lines.append("### 5.1 临期降价触发诊断（区分挂牌时与触发时的在簿最高买价及真实初价分布）")
            lines.append("")
            lines.append("| 冲击情景 | 卖方策略 | 触发次数 | 立即成交 | 真实初价分布(分) | 降后价分布(分) | 挂牌时 best_bid 分布 | 触发时 best_bid 分布 |")
            lines.append("|---|---|---:|---:|---|---|---|---|")
            for sh, dmap in md_by_shock.items():
                for code, d in dmap.items():
                    lines.append(
                        f"| {sh} | {code} | {d['target_markdown_triggered_count']} | {d['matched_immediately_count']} | "
                        f"`{d['initial_ask_distribution_fen']}` | `{d['new_price_distribution_fen']}` | "
                        f"`{d['best_bid_at_listing_distribution_fen']}` | `{d['best_bid_at_trigger_distribution_fen']}` |"
                    )
        lines.append("")

    # Section 6: Market-wide replacement (two-sided per-capita strictly from each combo's own runs!)
    mw_by_shock = summary.get("market_wide_by_shock", {})
    if mw_by_shock:
        lines.append("## 6. 实验二：全市场策略替换与双侧福利分配（同批运行内分别统计 12 买方与 12 卖方）")
        lines.append("")
        lines.append("> **口径提醒**：下表买方人均与卖方人均均严格在各自全市场组合的同一批运行内按整数汇总后求均（每轮 `ΣU_买方 + ΣU_卖方 = W`），绝不使用实验一单主体替换的数值解释全市场。")
        lines.append("")
        lines.append("| 冲击情景 | 策略组合 | 总福利 W (分) | ΔW vs 无交易 | 买方人均(分) | 卖方人均(分) | 买方负效用人次占比 | 相对无交易受损买方/卖方 | 完成任务 | 成交(履约率) | WEEKLY 过期率/已购使用率 | FIXED 过期率 |")
        lines.append("|---|---|---:|---:|---:|---:|---|---|---:|---:|---|---:|")
        for sh, mmap in mw_by_shock.items():
            for combo, st in mmap.items():
                lines.append(
                    f"| {sh} | {combo} | {st['mean_welfare_fen']:.1f} | {st.get('delta_welfare_vs_no_trade_fen', 0.0):+.1f} | "
                    f"{st['mean_buyer_utility_fen']:.2f} | {st['mean_seller_utility_fen']:.2f} | "
                    f"{_fmt_ratio(st.get('buyer_negative_utility_rate'))} | "
                    f"{st['buyer_worse_than_no_trade_count']}/{st['buyer_total_person_runs']} · {st['seller_worse_than_no_trade_count']}/{st['seller_total_person_runs']} | "
                    f"{st['mean_tasks_completed']:.1f}/{st['mean_tasks_total']:.1f} | "
                    f"{st['mean_settled_count']:.2f} ({_fmt_pct(st['mean_delivery_success_rate'])}) | "
                    f"{_fmt_pct(st['mean_weekly_expiry_rate'])} / {_fmt_pct(st['mean_weekly_purchased_utilization'])} | "
                    f"{_fmt_pct(st['mean_fixed_expiry_rate'])} |"
                )
        lines.append("")

    # Section 7: Paired comparisons & shock-vs-BASE DiD
    comps = summary.get("paired_comparisons_by_shock", {})
    if comps:
        lines.append("## 7. 关键配对差值与消融汇总（95% 配对 Bootstrap 区间）")
        lines.append("")
        lines.append("| 冲击情景 | 对比项 | 样本数 | 均值差 (分) | 中位数 (分) | 95% CI (分) | 胜/平/负 | 相对跑输/低于对照率 | 最差样本 (seed / 差值) |")
        lines.append("|---|---|---:|---:|---:|---|---:|---:|---|")
        for sh, cmap in comps.items():
            for cid, bs in cmap.items():
                ws = bs.get("worst_sample") or {}
                w_txt = f"seed={ws.get('master_seed')} ({ws.get('diff_fen'):+d})" if ws else "—"
                lines.append(
                    f"| {sh} | {cid} | {bs['n_seeds']} | {_fmt_fen(bs['mean'])} | {_fmt_fen(bs['median'])} | "
                    f"[{bs['ci95_low']}, {bs['ci95_high']}] | {bs['win_count']}/{bs['tie_count']}/{bs['loss_count']} | "
                    f"{_fmt_pct(bs.get('underperform_rate', bs.get('loss_prob')))} | {w_txt} |"
                )
        lines.append("")

    did = summary.get("shock_vs_base_did") or {}
    if did:
        lines.append("## 8. 跨冲击直接配对差之差（同种子 `冲击差值 − BASE 差值`，探索性）")
        lines.append("")
        lines.append("| 冲击情景 | 对比项 | 样本数 | 差之差均值 (分) | 95% CI (分) | 跨零 | 胜/平/负 |")
        lines.append("|---|---|---:|---:|---|---|---:|")
        for sh, dmap in did.items():
            for cid, bs in dmap.items():
                lines.append(
                    f"| {sh} vs BASE | {cid} | {bs['n_seeds']} | {_fmt_fen(bs['mean'])} | "
                    f"[{bs['ci95_low']}, {bs['ci95_high']}] | {'是' if bs['ci_crosses_zero'] else '否'} | "
                    f"{bs['win_count']}/{bs['tie_count']}/{bs['loss_count']} |"
                )
        lines.append("")

    # Group D summary section (8 environments)
    gd = summary.get("group_d_summary")
    if isinstance(gd, dict) and gd.get("comparisons"):
        lines.append("## 8.1 D 组分布变化压力测试配对结果（探索性，64 种子）")
        lines.append("")
        lines.append("| 对比项 | 样本数 | 均值差 (分) | 中位数 (分) | 95% CI (分) | 跨零 | 胜/平/负 |")
        lines.append("|---|---:|---:|---:|---|---|---:|")
        for cid, bs in gd["comparisons"].items():
            lines.append(
                f"| {cid} | {bs['n_seeds']} | {_fmt_fen(bs['mean'])} | {_fmt_fen(bs['median'])} | "
                f"[{bs['ci95_low']}, {bs['ci95_high']}] | {'是' if bs['ci_crosses_zero'] else '否'} | "
                f"{bs['win_count']}/{bs['tie_count']}/{bs['loss_count']} |"
            )
        lines.append("")

    # Group E summary section (9 supplemental arms on D0_BASE & D3_ULTRASHORT, exploratory)
    ge = summary.get("group_e_summary")
    if isinstance(ge, dict) and ge.get("env_arm_stats"):
        lines.append("## 8.2 E 组补充对照实验汇总（探索性 · 基于已看过 D 组种子 `5001–5064`，名义区间）")
        lines.append("")
        lines.append("| 环境 | 策略臂 | 样本数 | 总福利合计 W (分) | 均值 W (分) | 成功总笔数 | 3600s 成功 | 5400s 成功 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
        for env_k, amap in ge["env_arm_stats"].items():
            for arm_k, st in amap.items():
                lines.append(
                    f"| {env_k} | {arm_k} | {st['n_seeds']} | {st['sum_welfare_fen']} | {st['mean_welfare_fen']:.2f} | "
                    f"{st['sum_settled_count']} | {st['settled_entry_3600_count']} | {st['settled_entry_5400_count']} |"
                )
        lines.append("")
        if ge.get("within_batch_comparisons"):
            lines.append("### 8.2.1 E 组批内配对结果（跨批联合对比见研究分析报告）")
            lines.append("")
            lines.append("| 对比项 | 样本数 | 均值差 (分) | 中位数 (分) | 名义 95% CI (分) | 跨零 | 胜/平/负 |")
            lines.append("|---|---:|---:|---:|---|---|---:|")
            for cid, bs in ge["within_batch_comparisons"].items():
                lines.append(
                    f"| {cid} | {bs['n_seeds']} | {_fmt_fen(bs['mean'])} | {_fmt_fen(bs['median'])} | "
                    f"[{bs['ci95_low']}, {bs['ci95_high']}] | {'是' if bs['ci_crosses_zero'] else '否'} | "
                    f"{bs['win_count']}/{bs['tie_count']}/{bs['loss_count']} |"
                )
            lines.append("")

    # Section 9: Worst case & replay
    wc = summary.get("worst_case_detail")
    if wc:
        a_lbl = wc.get("strategy_a") or ("B4" if mmode == "DYNAMIC" else "B2")
        b_lbl = wc.get("strategy_b") or ("B2" if mmode == "DYNAMIC" else "B1")
        lines.append("## 9. 策略失利 / 最小差值具体样本与可复现重放命令")
        lines.append("")
        kind_label = f"负差值（{a_lbl} 劣于 {b_lbl}）" if wc["is_negative"] else "最小差值（未见严格负例）"
        lines.append(f"- 样本定位：{wc['scope']}，`seed={wc['master_seed']}`，目标主体 `{wc['agent_id']}`（{kind_label}）。")
        lines.append(
            f"- 指标明细：`{a_lbl}` 净效用 `{wc['a_utility_fen']} 分`（完成任务 `{wc.get('a_tasks')}`，现金变化 `{wc.get('a_cash_delta_fen')} 分`，过期 `{wc.get('a_expired_units')} bp`）；"
            f"`{b_lbl}` 净效用 `{wc['b_utility_fen']} 分`（完成任务 `{wc.get('b_tasks')}`，现金变化 `{wc.get('b_cash_delta_fen')} 分`，过期 `{wc.get('b_expired_units')} bp`）；差值 `{wc['diff_fen']:+d} 分`。"
        )
        lines.append("```bash")
        lines.append(
            f"PYTHONPATH=src python3 -m tokenx.c2c.sim.cli replay --market-mode {mmode} --preset {summary['preset']} "
            f"--shock {wc['shock_name']} --seed {wc['master_seed']} --bg-buyer B2 --bg-seller S2 "
            f"--target-agent {wc['agent_id']} --target-strategy {a_lbl}"
        )
        lines.append(
            f"PYTHONPATH=src python3 -m tokenx.c2c.sim.cli replay --market-mode {mmode} --preset {summary['preset']} "
            f"--shock {wc['shock_name']} --seed {wc['master_seed']} --bg-buyer B2 --bg-seller S2 "
            f"--target-agent {wc['agent_id']} --target-strategy {b_lbl}"
        )
        lines.append("```")
        lines.append("")

    lines.append("## 10. 样本局限与不可推断边界")
    lines.append("")
    lines.append("- 本实验所有需求到达、耗量情景、价格锚点和交割延迟均为合成假设参数，用于机理比较与量化教学，不可外推为任何真实 AI 套餐的收益保证。")
    lines.append("- 只有 `BASE` 单买家替换的 `B2 − B1`（评估种子 `1001..1030`）属于预先指定的主检验；其余冲击、消融与分组均为探索性比较。")
    lines.append("- `B3` 相对 `B2` 同时改变了在线需求/耗量估计、现有库存覆盖考量与风险折价 `λ`，不可单凭 `B3 − B2` 归因于其中单一机制。")
    lines.append("- 比较两个冲击下策略优势是否变化，必须采用同种子配对差之差（第 8 节），不可凭两个区间各自是否跨零推断差异。")
    lines.append("")
    return "\n".join(lines)
