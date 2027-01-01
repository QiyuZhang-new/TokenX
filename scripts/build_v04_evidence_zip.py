#!/usr/bin/env python3
"""Build a clean, self-contained local third-party audit evidence zip for TokenX v0.4.0.

Includes:
  - Frozen protocol & config JSONs (experiment_protocol_v04.json, scenarios_v1.json, scenarios_v2_dynamic.json, strategy_params_v1.json, strategy_params_v2.json)
  - All 8 batch directories' manifests, config_snapshots, summaries, reports, and ALL CSVs (runs, agents, lots, trades, markdown_events, paired_diffs, intraday_15m, shock_windows)
  - Verification report JSON & research analysis JSON/CSVs
  - Documentation & independent recomputation README

Strictly EXCLUDES:
  - SQLite databases (*.db, *.db-wal, *.db-shm), large redundant progress.json if requested or keeps compact? Wait: let's check size!
  - Keys, credentials, secrets, compiled caches (__pycache__, *.so, core/build).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

FORBIDDEN_SUFFIXES = (".db", ".db-wal", ".db-shm", ".so", ".o", ".pyc", ".pem", ".key")
FORBIDDEN_NAMES = (".env", "id_rsa", "id_ed25519")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="Build local third-party audit evidence zip for TokenX v0.4.0")
    parser.add_argument("--suite-root", required=True)
    parser.add_argument("--research-dir", required=True)
    parser.add_argument("--verify-json", required=True)
    parser.add_argument("--out-zip", required=True)
    parser.add_argument("--include-progress-json", action="store_true", help="Optionally include large progress.json files")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    suite_root = Path(args.suite_root)
    research_dir = Path(args.research_dir)
    verify_json = Path(args.verify_json)
    out_zip = Path(args.out_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)

    file_entries: list[tuple[Path, str]] = []

    # 1. Frozen configs & protocol
    cfg_dir = repo_root / "src" / "tokenx" / "c2c" / "sim" / "configs"
    for jf in sorted(cfg_dir.glob("*.json")):
        file_entries.append((jf, f"configs/{jf.name}"))

    # 2. Docs
    for doc_name in ("V0.4_PLAN_ZH.md", "V0.4_FIXES_ZH.md", "V0.4_RESULTS_ZH.md", "BACKTEST_ZH.md", "SIMULATION_ZH.md", "CLASSROOM_DEMO_ZH.md"):
        dp = repo_root / "docs" / doc_name
        if dp.exists():
            file_entries.append((dp, f"docs/{doc_name}"))

    # 3. Suite manifest + all 8 batch audit files (strictly excluding .db/.wal/.shm/samples)
    if (suite_root / "suite_manifest.json").exists():
        file_entries.append((suite_root / "suite_manifest.json", "batches/suite_manifest.json"))

    allowed_batch_files = {
        "manifest.json",
        "config_snapshot.json",
        "runs.csv",
        "agents.csv",
        "lots.csv",
        "trades.csv",
        "markdown_events.csv",
        "paired_diffs.csv",
        "intraday_15m.csv",
        "shock_windows.csv",
        "summary.json",
        "report.md",
    }
    if args.include_progress_json:
        allowed_batch_files.add("progress.json")

    for sub in sorted(suite_root.iterdir()):
        if not sub.is_dir():
            continue
        for fp in sorted(sub.iterdir()):
            if fp.is_file() and fp.name in allowed_batch_files:
                file_entries.append((fp, f"batches/{sub.name}/{fp.name}"))

    # 4. Research analysis & verifier outputs
    if research_dir.exists():
        for fp in sorted(research_dir.iterdir()):
            if fp.is_file():
                file_entries.append((fp, f"research/{fp.name}"))
    if verify_json.exists():
        file_entries.append((verify_json, f"verification/{verify_json.name}"))

    # Safety filter & checksum manifest
    manifest_rows = []
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src_p, arc_name in file_entries:
            low = src_p.name.lower()
            if any(low.endswith(suf) for suf in FORBIDDEN_SUFFIXES) or low in FORBIDDEN_NAMES:
                raise RuntimeError(f"Refusing to pack forbidden artifact: {src_p}")
            zf.write(src_p, arcname=arc_name)
            manifest_rows.append({"path": arc_name, "bytes": src_p.stat().st_size, "sha256": _sha256_file(src_p)})

        readme_txt = (
            "# TokenX v0.4.0 独立第三方复核数据包说明\n\n"
            "本压缩包包含 TokenX v0.4.0 全部 8 批次（共 7,464 轮）仿真回测的冻结协议、配置、原始逐轮/逐主体/逐批次/逐交易尝试/逐降价事件/逐配对差/15 分钟盘中与冲击窗口 CSV、汇总 JSON、研究分析与独立核验报告。\n\n"
            "## 安全与纯净性保证\n"
            "- 本包严格不含任何 SQLite 数据库文件（`.db`/`.db-wal`/`.db-shm`）、密钥、凭据或编译缓存。\n"
            "- 所有路径均为相对路径，不依赖本机绝对路径。\n\n"
            "## 独立复算步骤\n"
            "1. 核对 `SHA256SUMS.json` 中每个文件的校验和。\n"
            "2. 从 `batches/<slot>/agents.csv` 与 `batches/<slot>/runs.csv` 独立重算 `U_i = cash_delta_fen + completed_task_value_fen - friction_fen` 及 `W = sum(U_i)`。\n"
            "3. 从 `batches/<slot>/lots.csv` 核对三分账守恒 `seller_self + buyer_task + shortage_external_loss + expired == initial_units`。\n"
            "4. 从 `batches/dynamic_val_3001_3120/paired_diffs.csv` 筛选 `comparison == 'SB_B4_minus_B2'`，按 `master_seed` 升序排列后使用 `random.Random(20261231)` 有放回抽取 10,000 次均值，取 0 基下标 `[249]` 与 `[9749]` 即可复算唯一主检验 95% 置信区间。\n"
            "5. 在代码仓库根目录运行 `PYTHONPATH=src python3 scripts/verify_backtests.py --v04-suite-root <解包后batches目录> --skip-invariances`（若含 progress.json）或运行 `scripts/analyze_v04_research.py --suite-root <解包后batches目录>` 即可独立复算全部统计表。\n"
        )
        zf.writestr("RECOMPUTE_README_ZH.md", readme_txt)
        zf.writestr("SHA256SUMS.json", json.dumps(manifest_rows, ensure_ascii=False, indent=2))

    size_mb = out_zip.stat().st_size / (1024 * 1024)
    print(f"[build_v04_evidence_zip] OK: {out_zip} ({len(manifest_rows)} files, {size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
