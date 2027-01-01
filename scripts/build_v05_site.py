#!/usr/bin/env python3
"""Build TokenX v0.5 static site (site/) and self-contained offline HTMLs (offline/).

Strictly reads ONLY from tracked lightweight evidence in evidence_v05/public/ and
source assets in web/v05_src/ — works in a clean checkout with zero historical
gitignored backtests, zero local API, zero CDN, and zero absolute paths.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_DIR = REPO_ROOT / "evidence_v05" / "public"
SRC_DIR = REPO_ROOT / "web" / "v05_src"
DEFAULT_SITE_DIR = REPO_ROOT / "site"
DEFAULT_OFFLINE_DIR = REPO_ROOT / "offline"


def _load_bundle_payload(public_dir: Path) -> dict[str, Any]:
    exchange_grid = json.loads((public_dir / "exchange_grid.json").read_text(encoding="utf-8"))
    business = json.loads((public_dir / "business_v05_summary.json").read_text(encoding="utf-8"))
    case_4079 = json.loads((public_dir / "case_4079_detail.json").read_text(encoding="utf-8"))
    case_5018 = json.loads((public_dir / "case_5018_d3_g1_vs_m.json").read_text(encoding="utf-8"))
    case_3039 = json.loads((public_dir / "case_3039_2h_vs_05h.json").read_text(encoding="utf-8"))

    # Compact lossless price frequency arrays: {arm: {shock: [[price_fen, count], ...]}}
    price_freq: dict[str, dict[str, list[list[int]]]] = {
        "REF_B2_S2": defaultdict(list),
        "MW_B4_S4": defaultdict(list),
    }
    with (public_dir / "group_c_price_freq.csv").open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            arm = r["arm_id"]
            if arm in price_freq:
                price_freq[arm][r["shock_name"]].append([int(r["actual_paid_fen"]), int(r["trade_count"])])

    # Compact per-arm per-shock counts & welfare sums from group_c_seed_metrics.csv
    arm_shock_counts: dict[str, dict[str, dict[str, int]]] = {
        "MW_B0_S0": {},
        "REF_B2_S2": {},
        "MW_B4_S4": {},
    }
    with (public_dir / "group_c_seed_metrics.csv").open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            arm = r["arm_id"]
            if arm not in arm_shock_counts:
                continue
            sh = r["shock_name"]
            d = arm_shock_counts[arm].setdefault(
                sh, {"worlds": 0, "locked": 0, "settled": 0, "failed": 0, "paid": 0, "welfare_sum": 0}
            )
            d["worlds"] += 1
            d["locked"] += int(r["locked_count"])
            d["settled"] += int(r["settled_count"])
            d["failed"] += int(r["failed_count"])
            d["paid"] += int(r["settled_paid_fen"])
            d["welfare_sum"] += int(r["welfare_fen"])

    # Index the paired public rows for filters. Preserve individual prices:
    # applying an integer fee to a group total would overstate platform revenue.
    groups = ("both_settled", "m_only_settled", "r_only_settled", "neither_settled")
    pairs = defaultdict(list)
    with (public_dir / "group_c_lot_pairs.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            pairs[row["shock_name"]].append([
                groups.index(row["pair_group"]), int(row["entry_term_s"]) // 3600,
                int(row["contract_type"] == "WEEKLY"),
                int(row["r_paid_fen"]), int(row["m_paid_fen"]),
                int(row["r_failed"]), int(row["m_failed"]),
                int(row["m_welfare_fen"]) - int(row["r_welfare_fen"]),
            ])
    if set(pairs) != set(arm_shock_counts["MW_B0_S0"]) or any(len(rows) != 1440 for rows in pairs.values()):
        raise ValueError("Incomplete Group C pair table")

    # Keep only the compact summary fields needed by browser panels (not the huge 17k-line grid array!)
    business_compact = {
        "schema_version": business["schema_version"],
        "engine_version_reused": business["engine_version_reused"],
        "code_fingerprint_verified": business["code_fingerprint_verified"],
        "runtime_measurement": business["runtime_measurement"],
        "group_c_personal": business["group_c_personal"],
        "group_c_nrm_comparison": business["group_c_nrm_comparison"],
        "d3_grid_mechanism": business["d3_grid_mechanism"],
        "fee_stress_summary": {
            "m_minus_r_100bps_decomp": business["fee_stress_test"]["m_minus_r_100bps_decomp"],
            "lot_pair_attribution_100bps_10_15": business["fee_stress_test"]["lot_pair_attribution_100bps_10_15"],
            "m_minus_r_bootstrap_10k": business["fee_stress_test"]["m_minus_r_bootstrap_10k"],
            "lead_scan_0_500": business["fee_stress_test"]["lead_scan_0_500"],
            "min_breakeven_bps": business["fee_stress_test"]["min_breakeven_bps"],
        },
    }

    return {
        "bundle_version": "v0.5.2-site-bundle-1",
        "exchange_grid": exchange_grid,
        "business": business_compact,
        "price_freq": {k: dict(v) for k, v in price_freq.items()},
        "arm_shock_counts": arm_shock_counts,
        "lot_pairs": dict(pairs),
        "case_4079": case_4079,
        "case_5018": case_5018,
        "case_3039": case_3039,
    }


def _render_index_html(*, offline: bool, build_marker: str, css_text: str = "", calc_js_text: str = "", js_text: str = "", bundle_json: str = "", survey_html: str = "") -> str:
    inline_survey = (
        '<dialog id="survey-dialog" aria-label="匿名问卷草案">'
        '<form method="dialog"><button type="submit" class="btn">关闭问卷，返回工作台</button></form>'
        f'<iframe title="独立问卷" loading="lazy" srcdoc="{html.escape(survey_html)}"></iframe></dialog>'
        if offline and survey_html else ""
    )
    survey_href = "./tokenx_v05_survey.html" if offline else "./survey.html"
    mode_badge = "离线版" if offline else "网页版"
    head_assets = (
        f"<style>\n{css_text}\n</style>"
        if offline
        else '<link rel="stylesheet" href="./assets/styles.css" />'
    )
    body_scripts = (
        f"<script>window.__TOKENX_V05_BUNDLE__ = {bundle_json};</script>\n<script>\n{calc_js_text}\n</script>\n<script>\n{js_text}\n</script>"
        if offline
        else '<script src="./assets/calculator.js"></script>\n  <script src="./assets/app.js"></script>'
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAzMiAzMiI+PHJlY3Qgd2lkdGg9IjMyIiBoZWlnaHQ9IjMyIiByeD0iNyIgZmlsbD0iIzBiMjQzNiIvPjxwYXRoIGZpbGw9IiM4OGVmYzYiIGQ9Ik02IDdoMjB2NWgtN3YxNGgtNlYxMkg2eiIvPjwvc3ZnPg==" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="tokenx-build" content="{build_marker}" />
  <title>TokenX v0.5.2｜同一包 AI 额度，晚 1 秒为什么会换一个成交对象？</title>
  {head_assets}
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <span class="brand-title">TokenX</span>
        <span class="brand-tag">AI 套餐额度交易所  /  v0.5.2</span>
      </div>
      <nav class="nav-tabs" aria-label="主工作区切换">
        <button type="button" class="nav-btn active" data-tab="workbench" aria-selected="true">撮合现场</button>
        <button type="button" class="nav-btn" data-tab="calculator" aria-selected="false">到期试算</button>
        <button type="button" class="nav-btn" data-tab="research" aria-selected="false">策略回测</button>
        <button type="button" class="nav-btn" data-tab="business" aria-selected="false">商业测算</button>
        <a class="nav-link" href="{survey_href}">问卷草案 ↗</a>
      </nav>
    </div>
  </header>

  <div class="notice-strip">
    <div class="notice-inner">
      <span>课程模拟交易 · 无真实资金或账号转移 · 北京时间 UTC+8</span>
      <span>55 个 C++20 撮合案例 · SQLite 账本回放 · {mode_badge}</span>
    </div>
  </div>

  <main class="container">
    <section id="panel-workbench" class="section-panel active" aria-label="撮合现场">
      <div id="workbench-root">正在载入预计算引擎数据…</div>
    </section>

    <section id="panel-calculator" class="section-panel" aria-label="我能用完吗本地计算器">
      <div id="calculator-root"></div>
    </section>

    <section id="panel-research" class="section-panel" aria-label="研究与商业面板">
      <div id="research-root"></div>
    </section>
  </main>

  <footer class="footer">
    <span>TokenX v0.5.2 · 北京大学《当代量化交易系统的原理与实现》课程项目 · 复用 v0.4.2 确定性交易引擎</span>
    <span>一手问卷样本 0 份 · 问卷仅供预览和本地导出</span>
  </footer>

{inline_survey}
  {body_scripts}
</body>
</html>
"""


def _render_survey_html(*, offline: bool, build_marker: str, css_text: str = "", survey_js_text: str = "") -> str:
    back_href = "./tokenx_v05_offline.html" if offline else "./index.html"
    head_assets = (
        f"<style>\n{css_text}\n</style>"
        if offline
        else '<link rel="stylesheet" href="./assets/styles.css" />'
    )
    body_scripts = (
        f"<script>\n{survey_js_text}\n</script>"
        if offline
        else '<script src="./assets/survey.js"></script>'
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAzMiAzMiI+PHJlY3Qgd2lkdGg9IjMyIiBoZWlnaHQ9IjMyIiByeD0iNyIgZmlsbD0iIzBiMjQzNiIvPjxwYXRoIGZpbGw9IiM4OGVmYzYiIGQ9Ik02IDdoMjB2NWgtN3YxNGgtNlYxMkg2eiIvPjwvc3ZnPg==" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="tokenx-build" content="{build_marker}" />
  <title>TokenX v0.5.2｜AI 套餐额度使用匿名小调查（独立无锚定）</title>
  {head_assets}
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <span class="brand-title">TokenX 研究问卷</span>
        <span class="brand-tag">独立无报价锚定 · 绝不自动上传</span>
      </div>
      <nav class="nav-tabs">
        <a class="nav-link" href="{back_href}">← 返回交易工作台</a>
      </nav>
    </div>
  </header>

  <main class="container">
    <div id="survey-root">正在加载问卷…</div>
  </main>

  <footer class="footer">
    <span>TokenX v0.5 匿名研究套件（Schema: v0.5-survey-1）· 严禁收集账号/联系方式/设备指纹</span>
    <span>本地导出不代表已提交</span>
  </footer>

  {body_scripts}
</body>
</html>
"""


def build_site(public_dir: Path, site_dir: Path, offline_dir: Path) -> dict[str, Any]:
    bundle = _load_bundle_payload(public_dir)
    css_text = (SRC_DIR / "styles.css").read_text(encoding="utf-8")
    calc_js = (SRC_DIR / "calculator.js").read_text(encoding="utf-8")
    app_js = (SRC_DIR / "app.js").read_text(encoding="utf-8")
    survey_js = (SRC_DIR / "survey.js").read_text(encoding="utf-8")

    # Deterministic content-based deployment marker (v0.5.2-<12hex>) for online verification
    marker_hash = hashlib.sha256(
        (
            json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
            + _render_index_html(offline=False, build_marker="")
            + _render_survey_html(offline=False, build_marker="")
            + css_text + calc_js + app_js + survey_js
        ).encode("utf-8")
    ).hexdigest()[:12]
    build_marker = f"v0.5.2-{marker_hash}"
    bundle["build_marker"] = build_marker

    bundle_json = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
    bundle_json_safe = bundle_json.replace("</", "<\\/")

    # Clean & write site/ (whitelist-only static site)
    if site_dir.exists():
        shutil.rmtree(site_dir)
    (site_dir / "assets").mkdir(parents=True, exist_ok=True)
    (site_dir / "data").mkdir(parents=True, exist_ok=True)

    (site_dir / "assets" / "styles.css").write_text(css_text, encoding="utf-8")
    (site_dir / "assets" / "calculator.js").write_text(calc_js, encoding="utf-8")
    (site_dir / "assets" / "app.js").write_text(app_js, encoding="utf-8")
    (site_dir / "assets" / "survey.js").write_text(survey_js, encoding="utf-8")
    (site_dir / "data" / "bundle.json").write_text(bundle_json + "\n", encoding="utf-8")
    (site_dir / "index.html").write_text(_render_index_html(offline=False, build_marker=build_marker), encoding="utf-8")
    (site_dir / "survey.html").write_text(_render_survey_html(offline=False, build_marker=build_marker), encoding="utf-8")
    (site_dir / ".nojekyll").write_text("", encoding="utf-8")

    # Write self-contained double-click offline HTMLs (zero fetch under file://)
    offline_dir.mkdir(parents=True, exist_ok=True)
    offline_main = offline_dir / "tokenx_v05_offline.html"
    offline_survey = offline_dir / "tokenx_v05_survey.html"
    survey_html = _render_survey_html(offline=True, build_marker=build_marker, css_text=css_text, survey_js_text=survey_js)
    offline_main.write_text(
        _render_index_html(
            offline=True,
            build_marker=build_marker,
            css_text=css_text,
            calc_js_text=calc_js,
            js_text=app_js,
            bundle_json=bundle_json_safe,
            survey_html=survey_html,
        ),
        encoding="utf-8",
    )
    offline_survey.write_text(
        survey_html,
        encoding="utf-8",
    )

    return {
        "build_marker": build_marker,
        "site_dir": str(site_dir),
        "offline_main": str(offline_main),
        "offline_main_kb": round(offline_main.stat().st_size / 1024.0, 1),
        "offline_survey": str(offline_survey),
        "offline_survey_kb": round(offline_survey.stat().st_size / 1024.0, 1),
        "bundle_kb": round((site_dir / "data" / "bundle.json").stat().st_size / 1024.0, 1),
        "cases": bundle["exchange_grid"]["case_count"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build TokenX v0.5 static site and offline HTML bundle.")
    parser.add_argument("--public-dir", type=Path, default=PUBLIC_DIR)
    parser.add_argument("--site-dir", type=Path, default=DEFAULT_SITE_DIR)
    parser.add_argument("--offline-dir", type=Path, default=DEFAULT_OFFLINE_DIR)
    args = parser.parse_args()

    info = build_site(args.public_dir, args.site_dir, args.offline_dir)
    print(
        f"[build_v05_site] OK | cases={info['cases']} | bundle={info['bundle_kb']}KB | "
        f"offline_main={info['offline_main_kb']}KB | offline_survey={info['offline_survey_kb']}KB"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
