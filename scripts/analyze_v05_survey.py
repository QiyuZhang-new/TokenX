#!/usr/bin/env python3
"""TokenX v0.5 anonymous demand survey validator & aggregator.

Design guarantees:
- Strict schema & consent validation; rejects SYNTHETIC_FIXTURE and mixed inputs on formal runs.
- Deduplicates by participant_code (keeps last row and explicitly reports dedup count & limitation).
- Preserves 0 CNY / REFUSE / UNSURE distinctly and NEVER overwrites non-monotonic cross-horizon bids.
- Empty or zero-valid input produces a clean "一手调查尚未收集" report with zero fake charts.
- Per-contract, per-horizon hypothetical price overlap curve enforces <=1 role/person per scenario
  (zero self-trade, never summed across horizons), explicitly labeled "假设报价可配对上界".
- Small-sample suppression (groups with n < 5 masked in public summary tables).
- Never auto-publishes or modifies README.md or site/.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

EXPECTED_SCHEMA = "v0.5-survey-1"
REQUIRED_COLUMNS = [
    "schema_version",
    "data_source",
    "participant_code",
    "consent",
    "submitted_utc",
    "uses_capped_plan",
    "plan_type",
    "last_cycle_unused_band",
    "hit_cap_count_4cycles",
    "mismatch_experience",
    "blocked_task",
    "wait_duration",
    "alt_action",
    "extra_spend_band",
    "horizon_order",
    "buyer_wtp_2h",
    "buyer_wtp_4h",
    "buyer_wtp_8h",
    "seller_wta_2h",
    "seller_wta_4h",
    "seller_wta_8h",
    "prefer_alt",
    "counterparty_pref",
    "refuse_reasons",
    "blind_choice_4h_14cny",
    "friction_sensitivity",
    "top_condition",
]

SPECIAL_PRICE_CODES = {"REFUSE", "UNSURE", ""}
HORIZONS = ("2h", "4h", "8h")
CANDIDATE_PRICES_CNY = range(31)
SMALL_CELL_THRESHOLD = 5


class SurveyValidationError(ValueError):
    """Raised when input violates schema, fixture isolation, or integrity rules."""


def _parse_price_field(raw: Any, field: str, row_idx: int) -> tuple[str, int | None]:
    text = str(raw if raw is not None else "").strip().upper()
    if text in ("REFUSE", "UNSURE"):
        return text, None
    if text == "":
        return "MISSING", None
    try:
        val = int(text)
    except ValueError as exc:
        raise SurveyValidationError(f"Row {row_idx} field '{field}' invalid value '{raw}' (expected integer >=0, REFUSE, or UNSURE)") from exc
    if val < 0 or val > 10000:
        raise SurveyValidationError(f"Row {row_idx} field '{field}' out of bounds [0, 10000]: {val}")
    return "AMOUNT", val


def _load_raw_rows(input_path: Path) -> list[dict[str, Any]]:
    if not input_path.is_file():
        raise SurveyValidationError(f"Survey file not found: {input_path}")
    suffix = input_path.suffix.lower()
    if suffix == ".csv":
        with input_path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None:
                return []
            missing = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
            if missing:
                raise SurveyValidationError(f"CSV missing required columns: {missing}")
            return [dict(r) for r in reader if any(str(v or "").strip() for v in r.values())]
    if suffix == ".json":
        data = json.loads(input_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "responses" in data:
            rows = data["responses"]
        elif isinstance(data, list):
            rows = data
        else:
            raise SurveyValidationError("JSON input must be a list of response objects or {'responses': [...]}")
        if not isinstance(rows, list):
            raise SurveyValidationError("JSON 'responses' must be a list")
        for idx, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                raise SurveyValidationError(f"JSON item {idx} is not an object")
            missing = [c for c in REQUIRED_COLUMNS if c not in row]
            if missing:
                raise SurveyValidationError(f"JSON item {idx} missing required columns: {missing}")
        return rows
    raise SurveyValidationError(f"Unsupported input format '{suffix}' (expected .csv or .json)")


def _compute_overlap_curve(
    eligible_rows: list[dict[str, Any]],
    *,
    horizon: str,
    fee_bps: int = 100,
    allow_strangers_only: bool = False,
) -> list[dict[str, Any]]:
    """Compute hypothetical price overlap upper bound for one contract & horizon.

    Strictly enforces <=1 role per person per scenario and zero self-trade:
    For each candidate price p (CNY):
      - seller net after fee = p * (10000 - fee_bps) / 10000 (exact integer fen floor: (p*100) - (p*100*fee_bps)//10000)
      - person i is buyer-eligible if buyer_wtp >= p
      - person i is seller-eligible if seller_net_fen >= seller_wta * 100
      - Classify participants into:
          B_only: buyer-eligible only
          S_only: seller-eligible only
          Both:   eligible on both sides at price p (each person can fill AT MOST ONE role!)
      - Maximum non-self-trading pairs using <=1 role per person:
          Suppose x of `Both` act as buyers and (|Both| - x) act as sellers.
          Total pairs = min(|B_only| + x, |S_only| + |Both| - x), maximized at:
          max_pairs = min(|B_only| + |Both|, |S_only| + |Both|, (|B_only| + |S_only| + |Both|) // 2).
    """
    b_key = f"buyer_wtp_{horizon}"
    s_key = f"seller_wta_{horizon}"
    curve: list[dict[str, Any]] = []
    # Demand is constant between adjacent observed bids. Supply increases
    # with integer price, so checking each bid also captures maxima above 30.
    bids = {r["_parsed"][b_key][1] for r in eligible_rows if r["_parsed"][b_key][0] == "AMOUNT"}
    for p in sorted(set(CANDIDATE_PRICES_CNY) | bids):
        p_fen = p * 100
        fee_fen = (p_fen * fee_bps) // 10000
        seller_net_fen = p_fen - fee_fen
        b_only = 0
        s_only = 0
        both = 0
        for r in eligible_rows:
            if allow_strangers_only and str(r.get("counterparty_pref", "")).strip().upper() != "STRANGERS_OK":
                continue
            b_kind, b_val = r["_parsed"][b_key]
            s_kind, s_val = r["_parsed"][s_key]
            can_buy = (b_kind == "AMOUNT" and b_val is not None and b_val >= p and p > 0) or (
                b_kind == "AMOUNT" and b_val is not None and p == 0 and b_val >= 0
            )
            can_sell = s_kind == "AMOUNT" and s_val is not None and seller_net_fen >= s_val * 100
            if can_buy and can_sell:
                both += 1
            elif can_buy:
                b_only += 1
            elif can_sell:
                s_only += 1
        demand_upper = b_only + both
        supply_upper = s_only + both
        max_pairs = min(demand_upper, supply_upper, (b_only + s_only + both) // 2)
        curve.append(
            {
                "price_cny": p,
                "fee_bps": fee_bps,
                "seller_net_cny": round(seller_net_fen / 100.0, 2),
                "buyer_only_count": b_only,
                "seller_only_count": s_only,
                "dual_eligible_count": both,
                "max_hypothetical_pairs_upper_bound": max_pairs,
            }
        )
    return curve


def analyze_survey(
    input_paths: list[Path],
    *,
    allow_synthetic: bool = False,
    fee_bps: int = 100,
) -> dict[str, Any]:
    if not 0 <= fee_bps <= 10000:
        raise SurveyValidationError("Fee must be in [0, 10000] bps")
    raw_rows: list[dict[str, Any]] = []
    for p in input_paths:
        raw_rows.extend(_load_raw_rows(p))

    if not raw_rows:
        return {
            "schema_version": EXPECTED_SCHEMA,
            "status": "NO_PRIMARY_DATA",
            "status_label_zh": "一手调查尚未收集（真实有效样本数为 0）",
            "synthetic_mode": allow_synthetic,
            "input_files": [str(p) for p in input_paths],
            "raw_row_count": 0,
            "dedup_removed_count": 0,
            "no_consent_excluded_count": 0,
            "valid_participant_count": 0,
            "capped_plan_user_count": 0,
            "non_capped_user_count": 0,
            "charts_generated": False,
            "limitations": [
                "当前尚未收集真实一手问卷数据，不生成任何假设价格重叠图或需求推断。",
                "匿名参与码去重存在同一人多次填写的固有局限。",
            ],
        }

    # Check schema & fixture isolation strictly BEFORE dedup
    sources_seen: set[str] = set()
    for idx, row in enumerate(raw_rows, start=1):
        sv = str(row.get("schema_version", "")).strip()
        if sv != EXPECTED_SCHEMA:
            raise SurveyValidationError(f"Row {idx} schema_version '{sv}' != expected '{EXPECTED_SCHEMA}'")
        src = str(row.get("data_source", "")).strip().upper()
        if not src:
            raise SurveyValidationError(f"Row {idx} missing data_source")
        if src not in {"WEB_LOCAL_EXPORT", "REAL_DATA", "SYNTHETIC_FIXTURE"}:
            raise SurveyValidationError(f"Row {idx} invalid data_source")
        sources_seen.add(src)
        is_syn = "SYNTHETIC_FIXTURE" in src
        if is_syn and not allow_synthetic:
            raise SurveyValidationError(
                f"Row {idx} contains SYNTHETIC_FIXTURE ('{src}') — strictly rejected on formal survey import!"
            )

    has_syn = any("SYNTHETIC_FIXTURE" in s for s in sources_seen)
    has_non_syn = any("SYNTHETIC_FIXTURE" not in s for s in sources_seen)
    if has_syn and has_non_syn:
        raise SurveyValidationError(
            f"Mixed SYNTHETIC_FIXTURE and real data_source detected ({sorted(sources_seen)}) — strictly rejected!"
        )

    # Deduplicate by participant_code (keep last row)
    by_code: dict[str, tuple[int, dict[str, Any]]] = {}
    for idx, row in enumerate(raw_rows, start=1):
        code = str(row.get("participant_code", "")).strip()
        if not code:
            raise SurveyValidationError(f"Row {idx} missing participant_code")
        by_code[code] = (idx, row)
    dedup_removed = len(raw_rows) - len(by_code)

    # Filter consent == 1
    no_consent = 0
    valid_rows: list[dict[str, Any]] = []
    for code, (idx, row) in by_code.items():
        c_raw = str(row.get("consent", "")).strip()
        if c_raw not in ("0", "1"):
            raise SurveyValidationError(f"Row {idx} ({code}) invalid consent '{c_raw}' (expected 0 or 1)")
        if c_raw != "1":
            no_consent += 1
            continue
        parsed: dict[str, tuple[str, int | None]] = {}
        for h in HORIZONS:
            parsed[f"buyer_wtp_{h}"] = _parse_price_field(row.get(f"buyer_wtp_{h}"), f"buyer_wtp_{h}", idx)
            parsed[f"seller_wta_{h}"] = _parse_price_field(row.get(f"seller_wta_{h}"), f"seller_wta_{h}", idx)
        enriched = dict(row)
        enriched["_parsed"] = parsed
        valid_rows.append(enriched)

    if not valid_rows:
        return {
            "schema_version": EXPECTED_SCHEMA,
            "status": "NO_ELIGIBLE_RESPONSES",
            "status_label_zh": "无合格样本（均未勾选知情同意）",
            "synthetic_mode": has_syn,
            "raw_row_count": len(raw_rows),
            "dedup_removed_count": dedup_removed,
            "no_consent_excluded_count": no_consent,
            "valid_participant_count": 0,
            "capped_plan_user_count": 0,
            "non_capped_user_count": 0,
            "charts_generated": False,
        }

    capped_rows = [r for r in valid_rows if str(r.get("uses_capped_plan", "")).strip().upper() == "YES"]
    non_capped_count = len(valid_rows) - len(capped_rows)

    def _masked_counts(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
        cnt = Counter(str(r.get(key, "")).strip() or "MISSING" for r in rows)
        out: dict[str, Any] = {}
        for k, v in sorted(cnt.items()):
            out[k] = v if v >= SMALL_CELL_THRESHOLD or has_syn else f"<{SMALL_CELL_THRESHOLD} (小样本隐藏)"
        return out

    # Preserve non-monotonicity count without altering raw bids
    non_monotonic_buyer = 0
    non_monotonic_seller = 0
    for r in capped_rows:
        p = r["_parsed"]
        b_vals = [p[f"buyer_wtp_{h}"][1] for h in HORIZONS if p[f"buyer_wtp_{h}"][0] == "AMOUNT"]
        if len(b_vals) == 3 and not (b_vals[0] <= b_vals[1] <= b_vals[2]):
            non_monotonic_buyer += 1
        s_vals = [p[f"seller_wta_{h}"][1] for h in HORIZONS if p[f"seller_wta_{h}"][0] == "AMOUNT"]
        if len(s_vals) == 3 and not (s_vals[0] <= s_vals[1] <= s_vals[2]):
            non_monotonic_seller += 1

    # Price response coding breakdown (0 vs >0 vs REFUSE vs UNSURE)
    coding_breakdown: dict[str, dict[str, int]] = {}
    for side in ("buyer_wtp", "seller_wta"):
        for h in HORIZONS:
            col = f"{side}_{h}"
            c = Counter()
            for r in capped_rows:
                kind, val = r["_parsed"][col]
                if kind == "AMOUNT":
                    c["ZERO_CNY" if val == 0 else "POSITIVE_CNY"] += 1
                else:
                    c[kind] += 1
            coding_breakdown[col] = dict(sorted(c.items()))

    # Overlap curves restricted strictly to WEEKLY_SUB contract per horizon
    weekly_rows = [r for r in capped_rows if str(r.get("plan_type", "")).strip().upper() == "WEEKLY_SUB"]
    overlap_all = {
        h: _compute_overlap_curve(weekly_rows, horizon=h, fee_bps=fee_bps, allow_strangers_only=False)
        for h in HORIZONS
    }
    overlap_strangers_ok = {
        h: _compute_overlap_curve(weekly_rows, horizon=h, fee_bps=fee_bps, allow_strangers_only=True)
        for h in HORIZONS
    }

    return {
        "schema_version": EXPECTED_SCHEMA,
        "status": "SYNTHETIC_TEST_ONLY" if has_syn else "REAL_DATA_AGGREGATED",
        "status_label_zh": (
            "仅限隔离测试夹具验证（SYNTHETIC_FIXTURE，严禁用于真实需求结论）"
            if has_syn
            else "已完成真实匿名答卷聚合（待人工审阅，未自动发布）"
        ),
        "synthetic_mode": has_syn,
        "data_sources": sorted(sources_seen),
        "input_files": [str(p) for p in input_paths],
        "raw_row_count": len(raw_rows),
        "dedup_removed_count": dedup_removed,
        "no_consent_excluded_count": no_consent,
        "valid_participant_count": len(valid_rows),
        "capped_plan_user_count": len(capped_rows),
        "non_capped_user_count": non_capped_count,
        "weekly_sub_user_count": len(weekly_rows),
        "non_monotonic_preserved": {
            "buyer_wtp_non_monotonic_count": non_monotonic_buyer,
            "seller_wta_non_monotonic_count": non_monotonic_seller,
        },
        "experience_counts_capped_denominator": _masked_counts(capped_rows, "mismatch_experience"),
        "prefer_alt_counts": _masked_counts(capped_rows, "prefer_alt"),
        "counterparty_pref_counts": _masked_counts(capped_rows, "counterparty_pref"),
        "blind_choice_4h_14cny_counts": _masked_counts(capped_rows, "blind_choice_4h_14cny"),
        "price_coding_breakdown": coding_breakdown,
        "hypothetical_overlap_label_zh": "假设报价可配对上界（限同合约 WEEKLY_SUB、单情景内一人最多一角色、零自成交，非真实流动性）",
        "hypothetical_overlap_weekly_all": overlap_all,
        "hypothetical_overlap_weekly_strangers_ok": overlap_strangers_ok,
        "small_cell_suppression_threshold": SMALL_CELL_THRESHOLD,
        "charts_generated": len(weekly_rows) >= SMALL_CELL_THRESHOLD,
        "limitations": [
            "匿名参与码去重无法完全杜绝同一人多次作答。",
            "假设报价反映条件意愿而非真实付费，缺少同时段并发供需信息，仅作可配对上界。",
            "小规模便利样本严禁外推为全行业或全国市场规模。",
        ],
    }


def render_markdown_fragment(summary: dict[str, Any]) -> str:
    lines = [
        "# TokenX v0.5 一手匿名问卷聚合报告（待审阅片段）",
        "",
        f"- **状态**：{summary['status_label_zh']}",
        f"- **Schema 版本**：`{summary['schema_version']}`",
        f"- **原始行 / 去重移除 / 未同意排除 / 有效受访者**："
        f"`{summary['raw_row_count']}` / `{summary['dedup_removed_count']}` / "
        f"`{summary['no_consent_excluded_count']}` / **`{summary['valid_participant_count']}`**",
        f"- **有限额套餐分母 / 非限额套餐**：`{summary['capped_plan_user_count']}` / `{summary['non_capped_user_count']}`",
        "",
    ]
    if summary["valid_participant_count"] == 0:
        lines.extend(
            [
                "> 当前无真实有效一手样本，**不生成任何假设价格重叠图或市场支付意愿结论**。",
                "> 待收集真实匿名答卷后，将其保存至 `.gitignore` 忽略目录 `data/c2c/survey_responses/` 并运行：",
                "> `make survey-v05 SURVEY_INPUT=data/c2c/survey_responses/<file>.csv`",
            ]
        )
        return "\n".join(lines) + "\n"

    if summary["synthetic_mode"]:
        lines.extend(
            [
                "> **警告：本输出仅由 `SYNTHETIC_FIXTURE` 测试夹具生成，仅供验证脚本逻辑，严禁写入正式报告或对外发布！**",
                "",
            ]
        )

    lines.extend(
        [
            "## 1. 经历与替代方案偏好（以全部有限额套餐受访者为分母）",
            "",
            f"- 错配经历分布：`{json.dumps(summary['experience_counts_capped_denominator'], ensure_ascii=False)}`",
            f"- 替代路径偏好：`{json.dumps(summary['prefer_alt_counts'], ensure_ascii=False)}`",
            f"- 交易对象底线：`{json.dumps(summary['counterparty_pref_counts'], ensure_ascii=False)}`",
            f"- 原始跨期限非单调报价保留（买 / 卖）："
            f"`{summary['non_monotonic_preserved']['buyer_wtp_non_monotonic_count']}` / "
            f"`{summary['non_monotonic_preserved']['seller_wta_non_monotonic_count']}`",
            "",
            f"## 2. {summary['hypothetical_overlap_label_zh']}",
            "",
            "| 保证时长 | 最高可配对上界（全部） | 对应价格(元) | 最高可配对上界（仅接受陌生人） | 对应价格(元) |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for h in HORIZONS:
        all_best = max(summary["hypothetical_overlap_weekly_all"][h], key=lambda x: x["max_hypothetical_pairs_upper_bound"])
        str_best = max(summary["hypothetical_overlap_weekly_strangers_ok"][h], key=lambda x: x["max_hypothetical_pairs_upper_bound"])
        lines.append(
            f"| {h} | {all_best['max_hypothetical_pairs_upper_bound']} | {all_best['price_cny']} | "
            f"{str_best['max_hypothetical_pairs_upper_bound']} | {str_best['price_cny']} |"
        )
    lines.append("")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and aggregate TokenX v0.5 anonymous demand survey data.")
    parser.add_argument("--input", type=Path, nargs="*", default=[], help="Explicit CSV/JSON survey response files.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for reviewable JSON & Markdown fragment.")
    parser.add_argument("--fee-bps", type=int, default=100, help="Fee bps deducted from seller net proceeds in overlap curve.")
    parser.add_argument(
        "--allow-synthetic",
        action="store_true",
        default=False,
        help="ONLY for isolated automated testing with SYNTHETIC_FIXTURE; formal runs must NOT enable this.",
    )
    args = parser.parse_args()

    try:
        summary = analyze_survey(args.input, allow_synthetic=args.allow_synthetic, fee_bps=args.fee_bps)
    except SurveyValidationError as exc:
        print(f"[analyze_v05_survey] VALIDATION FAILED: {exc}", file=sys.stderr)
        return 2

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_out = args.out_dir / "survey_v05_summary.json"
    md_out = args.out_dir / "survey_v05_report_fragment.md"
    json_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_out.write_text(render_markdown_fragment(summary), encoding="utf-8")
    print(
        f"[analyze_v05_survey] OK | status={summary['status']} | valid={summary['valid_participant_count']} | out={args.out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
