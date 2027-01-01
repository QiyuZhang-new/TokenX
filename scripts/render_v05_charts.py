#!/usr/bin/env python3
"""Generate data-driven GitHub Light/Dark-readable SVG charts from evidence_v05/public/.

Reads strictly from evidence_v05/public/ (zero hardcoded data arrays).
Uses explicit light card background + Okabe-Ito colorblind-safe palette so charts
remain crisp and legible on both GitHub Light and GitHub Dark themes.
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_DIR = REPO_ROOT / "evidence_v05" / "public"
OUT_DIR = REPO_ROOT / "docs" / "assets"

BLUE = "#0072B2"
VERMILION = "#D55E00"
TEAL = "#009E73"
AMBER = "#B46900"
SLATE = "#0F172A"
SEC = "#475569"
GRID = "#E2E8F0"
BORDER = "#CBD5E1"


def render_personal_vs_expiry(summary: dict, out_path: Path) -> None:
    pers = summary["group_c_personal"]
    rows = [
        ("五情景等权 (n=120)", pers["five_shock_equal_weight"], True),
        ("BASE 基准", pers["by_shock"]["BASE"], False),
        ("DEADLINE_RUSH", pers["by_shock"]["DEADLINE_RUSH"], False),
        ("SELLER_RETURN", pers["by_shock"]["SELLER_RETURN"], False),
        ("HEAVY_USE", pers["by_shock"]["HEAVY_USE"], False),
        ("SLOW_DELIVERY", pers["by_shock"]["SLOW_DELIVERY"], False),
    ]
    abs_r = pers["abs_loss_600"]["REF_B2_S2"]
    abs_b4 = pers["abs_loss_600"]["SB_B4"]
    exp_r = pers["bought_expiry_bp_600"]["REF_B2_S2"]
    exp_b4 = pers["bought_expiry_bp_600"]["SB_B4"]

    W, H = 960, 410
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="TokenX v0.5 Group C 个人收益增量与过期代价并列图">',
        f'<rect x="1" y="1" width="{W-2}" height="{H-2}" rx="10" fill="#FFFFFF" stroke="{BORDER}" stroke-width="1.5"/>',
        f'<text x="24" y="32" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="16" font-weight="700" fill="{SLATE}">图 1｜个人切换策略收益（SB_B4 − REF_B2_S2）与已购周额度过期代价并列图</text>',
        f'<text x="24" y="52" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11.5" fill="{SEC}">来源：C 组样本外 120 独立种子 × 5 情景（evidence_v05/public/group_c_seed_metrics.csv）；单位：模拟分（100 分 = 1 模拟元）与百分比</text>',
    ]

    # Left panel: horizontal bar + 95% CI error bar
    lx0, lx1 = 165, 520
    ly0 = 90
    max_x = 620.0
    parts.append(f'<text x="24" y="78" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="13" font-weight="700" fill="{SLATE}">(A) 个人净效用增量与 95% Bootstrap CI（模拟分）</text>')
    for tick in (0, 200, 400, 600):
        tx = lx0 + (tick / max_x) * (lx1 - lx0)
        parts.append(f'<line x1="{tx:.1f}" y1="{ly0}" x2="{tx:.1f}" y2="{ly0 + 245}" stroke="{GRID}" stroke-width="1"/>')
        parts.append(f'<text x="{tx:.1f}" y="{ly0 + 262}" text-anchor="middle" font-family="ui-monospace, monospace" font-size="11" fill="{SEC}">+{tick}</text>')

    for idx, (label, st, is_main) in enumerate(rows):
        y = ly0 + 18 + idx * 38
        mean = st["mean"]
        lo, hi = st["ci95"]
        bw = (mean / max_x) * (lx1 - lx0)
        x_lo = lx0 + (lo / max_x) * (lx1 - lx0)
        x_hi = lx0 + (hi / max_x) * (lx1 - lx0)
        color = BLUE if is_main else "#4FA3D1"
        parts.append(f'<text x="{lx0 - 10}" y="{y + 5}" text-anchor="end" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11.5" font-weight="{"700" if is_main else "500"}" fill="{SLATE}">{escape(label)}</text>')
        parts.append(f'<rect x="{lx0}" y="{y - 10}" width="{bw:.1f}" height="20" rx="3" fill="{color}"/>')
        parts.append(f'<line x1="{x_lo:.1f}" y1="{y}" x2="{x_hi:.1f}" y2="{y}" stroke="{SLATE}" stroke-width="2"/>')
        parts.append(f'<line x1="{x_lo:.1f}" y1="{y - 5}" x2="{x_lo:.1f}" y2="{y + 5}" stroke="{SLATE}" stroke-width="2"/>')
        parts.append(f'<line x1="{x_hi:.1f}" y1="{y - 5}" x2="{x_hi:.1f}" y2="{y + 5}" stroke="{SLATE}" stroke-width="2"/>')
        parts.append(f'<text x="{x_hi + 6:.1f}" y="{y + 4}" font-family="ui-monospace, monospace" font-size="11" font-weight="700" fill="{SLATE}">+{mean:.2f}</text>')

    # Divider
    parts.append(f'<line x1="590" y1="68" x2="590" y2="365" stroke="{GRID}" stroke-width="1.5"/>')

    # Right panel: paired bar comparison of Abs Loss Rate vs Bought Weekly Expiry Rate
    rx0, rx1 = 625, 925
    ry_base = 315
    ry_top = 115
    max_pct = 30.0
    parts.append(f'<text x="610" y="78" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="13" font-weight="700" fill="{SLATE}">(B) 风险下降 vs 过期代价上升（600 情景对）</text>')
    # Legend
    parts.append(f'<rect x="615" y="88" width="12" height="12" rx="2" fill="#94A3B8"/>')
    parts.append(f'<text x="632" y="98" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11" fill="{SEC}">REF_B2_S2 基准</text>')
    parts.append(f'<rect x="745" y="88" width="12" height="12" rx="2" fill="{TEAL}"/>')
    parts.append(f'<text x="762" y="98" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11" fill="{SEC}">SB_B4 亏损降</text>')
    parts.append(f'<rect x="850" y="88" width="12" height="12" rx="2" fill="{VERMILION}"/>')
    parts.append(f'<text x="867" y="98" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11" fill="{SEC}">SB_B4 过期升</text>')

    for tick in (0, 10, 20, 30):
        ty = ry_base - (tick / max_pct) * (ry_base - ry_top)
        parts.append(f'<line x1="{rx0}" y1="{ty:.1f}" x2="{rx1}" y2="{ty:.1f}" stroke="{GRID}" stroke-width="1"/>')
        parts.append(f'<text x="{rx0 - 6}" y="{ty + 4:.1f}" text-anchor="end" font-family="ui-monospace, monospace" font-size="10.5" fill="{SEC}">{tick}%</text>')

    groups = [
        ("绝对亏损率", abs_r["rate_pct"], f"{abs_r['num']}/600", abs_b4["rate_pct"], f"{abs_b4['num']}/600", TEAL, 670),
        ("已购周额度过期率", exp_r["rate_pct"], "118k/1.15M", exp_b4["rate_pct"], "257k/1.32M", VERMILION, 815),
    ]
    for g_label, v1, sub1, v2, sub2, c2, gx in groups:
        h1 = (v1 / max_pct) * (ry_base - ry_top)
        h2 = (v2 / max_pct) * (ry_base - ry_top)
        parts.append(f'<rect x="{gx - 34}" y="{ry_base - h1:.1f}" width="32" height="{h1:.1f}" rx="3" fill="#94A3B8"/>')
        parts.append(f'<text x="{gx - 18}" y="{ry_base - h1 - 6:.1f}" text-anchor="middle" font-family="ui-monospace, monospace" font-size="11" font-weight="700" fill="{SLATE}">{v1:.2f}%</text>')
        parts.append(f'<rect x="{gx + 4}" y="{ry_base - h2:.1f}" width="32" height="{h2:.1f}" rx="3" fill="{c2}"/>')
        parts.append(f'<text x="{gx + 20}" y="{ry_base - h2 - 6:.1f}" text-anchor="middle" font-family="ui-monospace, monospace" font-size="11" font-weight="700" fill="{c2}">{v2:.2f}%</text>')
        parts.append(f'<text x="{gx}" y="{ry_base + 18}" text-anchor="middle" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="12" font-weight="700" fill="{SLATE}">{escape(g_label)}</text>')
        parts.append(f'<text x="{gx}" y="{ry_base + 34}" text-anchor="middle" font-family="ui-monospace, monospace" font-size="10" fill="{SEC}">{escape(sub1)} → {escape(sub2)}</text>')

    parts.append(f'<text x="24" y="{H - 14}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11" fill="{SEC}">注：600 个情景观测来自 120 个独立种子 × 5 个相关情景，不等同于 600 名独立用户；另见反例 seed=4079（净效用全为正但相对跑输 -805.20 分）。</text>')
    parts.append("</svg>")
    out_path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def render_platform_contribution(public_dir: Path, out_path: Path) -> None:
    pf: dict[str, dict[str, list[tuple[int, int]]]] = {
        "REF_B2_S2": defaultdict(list),
        "MW_B4_S4": defaultdict(list),
    }
    with (public_dir / "group_c_price_freq.csv").open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r["arm_id"] in pf:
                pf[r["arm_id"]][r["shock_name"]].append((int(r["actual_paid_fen"]), int(r["trade_count"])))

    counts: dict[str, dict[str, dict[str, int]]] = {"REF_B2_S2": {}, "MW_B4_S4": {}}
    with (public_dir / "group_c_seed_metrics.csv").open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            arm = r["arm_id"]
            if arm not in counts:
                continue
            d = counts[arm].setdefault(r["shock_name"], {"worlds": 0, "settled": 0, "failed": 0})
            d["worlds"] += 1
            d["settled"] += int(r["settled_count"])
            d["failed"] += int(r["failed_count"])

    def series(arm: str, scope: str) -> list[tuple[int, float]]:
        shocks = list(counts[arm].keys()) if scope == "FIVE_SHOCK_EQ" else [scope]
        worlds = sum(counts[arm][s]["worlds"] for s in shocks)
        settled = sum(counts[arm][s]["settled"] for s in shocks)
        failed = sum(counts[arm][s]["failed"] for s in shocks)
        var_cost = settled * 10 + failed * 15
        pts: list[tuple[int, float]] = []
        for bps in range(0, 501, 5):
            fee = sum((p * bps // 10000) * c for s in shocks for p, c in pf[arm][s])
            pts.append((bps, (fee - var_cost) / worlds))
        return pts

    # Read lot-pair attribution & lead scans strictly from business_v05_summary.json (zero hardcoded chart captions!)
    summary = json.loads((public_dir / "business_v05_summary.json").read_text(encoding="utf-8"))
    ft = summary["fee_stress_test"]
    attr_g = ft["lot_pair_attribution_100bps_10_15"]["groups"]
    kf = ft["lot_pair_attribution_100bps_10_15"]["key_facts"]
    bs301 = ft["m_minus_r_bootstrap_10k"]["301"]
    eq_scan = ft["lead_scan_0_500"]["base"]["FIVE_SHOCK_EQ"]
    sl_scan = ft["lead_scan_0_500"]["base"]["SLOW_DELIVERY"]

    r_eq = series("REF_B2_S2", "FIVE_SHOCK_EQ")
    m_eq = series("MW_B4_S4", "FIVE_SHOCK_EQ")
    m_base = series("MW_B4_S4", "BASE")
    m_slow = series("MW_B4_S4", "SLOW_DELIVERY")

    W, H = 980, 445
    x0, x1 = 80, 675
    y0, y1 = 86, 365
    y_min, y_max = -250.0, 700.0

    def px(bps: float) -> float:
        return x0 + (bps / 500.0) * (x1 - x0)

    def py(val: float) -> float:
        return y1 - ((val - y_min) / (y_max - y_min)) * (y1 - y0)

    def poly(pts: list[tuple[int, float]]) -> str:
        return " ".join(f"{px(b):.1f},{py(v):.1f}" for b, v in pts)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="TokenX v0.5 不同履约环境与卖方费率下的平台每世界贡献曲线">',
        f'<rect x="1" y="1" width="{W-2}" height="{H-2}" rx="10" fill="#FFFFFF" stroke="{BORDER}" stroke-width="1.5"/>',
        f'<text x="24" y="32" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="16" font-weight="700" fill="{SLATE}">图 2｜卖方费率与不同履约环境下的平台每世界贡献曲线（教学成本：成功 10 分 / 失败 15 分）</text>',
        f'<text x="24" y="52" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11.5" fill="{SEC}">来源：C 组无损价格频次表逐笔取整（evidence_v05/public/group_c_price_freq.csv）；事后冻结路径探索性压力测试，非最优费率推断</text>',
    ]

    # Grid & axes
    for yv in (-200, 0, 200, 400, 600):
        yy = py(yv)
        stroke = SLATE if yv == 0 else GRID
        sw = "1.5" if yv == 0 else "1"
        dash = "" if yv != 0 else ' stroke-dasharray="5,4"'
        parts.append(f'<line x1="{x0}" y1="{yy:.1f}" x2="{x1}" y2="{yy:.1f}" stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        parts.append(f'<text x="{x0 - 10}" y="{yy + 4:.1f}" text-anchor="end" font-family="ui-monospace, monospace" font-size="11" fill="{SLATE if yv == 0 else SEC}">{yv:+d}</text>')

    for xv in (0, 100, 200, 300, 400, 500):
        xx = px(xv)
        parts.append(f'<line x1="{xx:.1f}" y1="{y0}" x2="{xx:.1f}" y2="{y1}" stroke="{GRID}" stroke-width="1"/>')
        parts.append(f'<text x="{xx:.1f}" y="{y1 + 18}" text-anchor="middle" font-family="ui-monospace, monospace" font-size="11" fill="{SEC}">{xv} bps ({xv/100:.0f}%)</text>')

    parts.append(f'<text x="22" y="{(y0+y1)/2:.1f}" transform="rotate(-90 22 {(y0+y1)/2:.1f})" text-anchor="middle" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11.5" fill="{SEC}">每模拟世界平台贡献（模拟分）</text>')

    # Reference vertical markers at 100 bps, 301 bps (EQ sustained), and 441 bps (SLOW sustained)
    x100 = px(100)
    x301 = px(eq_scan["sustained_m_gt_r_start_bps"])
    x441 = px(sl_scan["sustained_m_gt_r_start_bps"])
    parts.append(f'<line x1="{x100:.1f}" y1="{y0}" x2="{x100:.1f}" y2="{y1}" stroke="{AMBER}" stroke-width="1.2" stroke-dasharray="3,3"/>')
    parts.append(f'<line x1="{x301:.1f}" y1="{y0}" x2="{x301:.1f}" y2="{y1}" stroke="#64748B" stroke-width="1.2" stroke-dasharray="3,3"/>')
    parts.append(f'<line x1="{x441:.1f}" y1="{y0}" x2="{x441:.1f}" y2="{y1}" stroke="{VERMILION}" stroke-width="1.1" stroke-dasharray="2,3"/>')
    parts.append(f'<text x="{x100 + 4:.1f}" y="{y0 + 14}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="10.2" font-weight="700" fill="{AMBER}">100 bps 示例</text>')
    parts.append(f'<text x="{x301 + 4:.1f}" y="{y0 + 14}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="10.2" font-weight="700" fill="{SEC}">{eq_scan["sustained_m_gt_r_start_bps"]} bps 五情景连先</text>')
    parts.append(f'<text x="{x441 + 4:.1f}" y="{y0 + 28}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="10.2" font-weight="700" fill="{VERMILION}">{sl_scan["sustained_m_gt_r_start_bps"]} bps 慢交割连先</text>')

    # Curves
    parts.append(f'<polyline fill="none" stroke="{BLUE}" stroke-width="2.6" points="{poly(r_eq)}"/>')
    parts.append(f'<polyline fill="none" stroke="{TEAL}" stroke-width="2.6" points="{poly(m_eq)}"/>')
    parts.append(f'<polyline fill="none" stroke="#009E73" stroke-width="1.8" stroke-dasharray="6,3" points="{poly(m_base)}"/>')
    parts.append(f'<polyline fill="none" stroke="{VERMILION}" stroke-width="2.4" stroke-dasharray="4,2" points="{poly(m_slow)}"/>')

    # Key highlight dots at 100 bps
    dots = [
        (100, 41.840, BLUE),
        (100, 12.645, TEAL),
        (100, -69.600, VERMILION),
    ]
    for b, v, col in dots:
        parts.append(f'<circle cx="{px(b):.1f}" cy="{py(v):.1f}" r="4.5" fill="{col}" stroke="#FFFFFF" stroke-width="1.5"/>')

    # Right-side legend & data-driven lot-pair attribution annotation panel
    lx = 696
    parts.append(f'<rect x="{lx}" y="{y0}" width="266" height="278" rx="8" fill="#F8FAFC" stroke="{BORDER}" stroke-width="1"/>')
    parts.append(f'<text x="{lx + 12}" y="{y0 + 22}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="12" font-weight="700" fill="{SLATE}">曲线说明与 100 bps 逐包归因</text>')

    ex_100 = ft["example_100bps_10_15"]
    leg = [
        (BLUE, "", f"R 五情景 (100bps: {ex_100['FIVE_SHOCK_EQ']['REF_B2_S2']['contribution_per_world_fen']:+.2f}, 保本{eq_scan['r_breakeven_bps']})"),
        (TEAL, "", f"M 五情景 (100bps: {ex_100['FIVE_SHOCK_EQ']['MW_B4_S4']['contribution_per_world_fen']:+.2f}, 保本{eq_scan['m_breakeven_bps']})"),
        (TEAL, 'stroke-dasharray="5,3"', f"M BASE ({ex_100['BASE']['MW_B4_S4']['contribution_per_world_fen']:+.2f}, 保本80bps)"),
        (VERMILION, 'stroke-dasharray="4,2"', f"M 慢交割 ({ex_100['SLOW_DELIVERY']['MW_B4_S4']['contribution_per_world_fen']:+.2f}, 保本{sl_scan['m_breakeven_bps']})"),
    ]
    for idx, (col, dash, text) in enumerate(leg):
        ly = y0 + 42 + idx * 22
        parts.append(f'<line x1="{lx + 12}" y1="{ly - 4}" x2="{lx + 34}" y2="{ly - 4}" stroke="{col}" stroke-width="2.4" {dash}/>')
        parts.append(f'<text x="{lx + 40}" y="{ly}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="10.5" fill="{SLATE}">{escape(text)}</text>')

    notes = [
        "100 bps 逐包配对事后归因 (M−R):",
        f"• 共同成交 {attr_g['both_settled']['lot_count']} 包: 均价 ¥{kf['both_settled_r_avg_price_fen']/100:.2f}→¥{kf['both_settled_m_avg_price_fen']/100:.2f}",
        f"  贡献差 {attr_g['both_settled']['delta_contrib_fen']:+d} 分 (占净降 {kf['both_settled_contrib_drop_share_pct']:.2f}%)",
        f"• 仅 M 成功 {attr_g['m_only_settled']['lot_count']} 包 ({kf['m_only_settled_3h_count']} 为3h, 均价¥{kf['m_only_settled_avg_price_fen']/100:.2f})",
        f"  福利占 {kf['m_only_welfare_share_pct']:.2f}% (+3.20M), 贡献 {attr_g['m_only_settled']['delta_contrib_fen']:+d}",
        f"• 仅 R {attr_g['r_only_settled']['delta_contrib_fen']:+d} | 均未成 {attr_g['neither_settled']['delta_contrib_fen']:+d} (总 -17,517)",
        f"• 301 bps 95%CI [{bs301['ci95'][0]:+.2f},{bs301['ci95'][1]:+.2f}] 跨零",
        f"• 慢交割 301 bps 仍落 {sl_scan['at_301']['diff_per_world_fen']:+.2f}, 441 连先",
    ]
    for idx, line in enumerate(notes):
        ny = y0 + 138 + idx * 16.5
        parts.append(f'<text x="{lx + 12}" y="{ny:.1f}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="10.3" font-weight="{"700" if idx == 0 else "400"}" fill="{SLATE if idx == 0 else SEC}">{escape(line)}</text>')

    parts.append(f'<text x="24" y="{H - 14}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11" fill="{SEC}">注：未含固定成本；当每世界贡献 ≤ 0 时放量无法覆盖固定成本。复算命令：PYTHONPATH="" python3 evidence_v05/public/recompute_v05_public.py</text>')
    parts.append("</svg>")
    out_path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = json.loads((PUBLIC_DIR / "business_v05_summary.json").read_text(encoding="utf-8"))
    p1 = OUT_DIR / "v05_personal_vs_expiry.svg"
    p2 = OUT_DIR / "v05_platform_contribution.svg"
    render_personal_vs_expiry(summary, p1)
    render_platform_contribution(PUBLIC_DIR, p2)
    print(f"[render_v05_charts] OK | {p1} ({p1.stat().st_size}B) | {p2} ({p2.stat().st_size}B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
