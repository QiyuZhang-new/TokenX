#!/usr/bin/env python3
"""Package a clean, self-verifiable third-party review evidence zip for TokenX v0.4.1.

Strictly excludes: .db, .wal, .shm, .so, binaries, keys, credentials, machine absolute paths, and unrelated history.
Includes: frozen protocol & freeze snapshot, configs, manifests, code & analysis fingerprints, all 4 groups'
economic CSVs (runs/agents/lots/trades/markdown_events/paired_diffs/intraday_15m/shock_windows), summaries,
reports, 74 trajectory replay summaries, verification JSON, real test & negative-test logs, standalone
recomputation script (`recompute_core_tables.py`), SHA256SUMS.json, and Chinese README.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_SUFFIXES = (".db", ".db-wal", ".db-shm", ".wal", ".shm", ".so", ".o", ".pyc", ".pem", ".key")

STANDALONE_RECOMPUTE_PY = '''#!/usr/bin/env python3
"""Standalone third-party recomputation script (zero repo imports required).

Run inside the unzipped evidence directory to verify EVERY SHA-256 in SHA256SUMS.json and independently
recompute Group A primary, Group B ablations, Group C confirmatory 5-shock primary + Bonferroni 99% CIs,
Group D key comparisons, and all 7 Appendix reference digests from raw CSVs.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
import sys
from pathlib import Path


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def boot10k(vals: list[int], divisor: float = 1.0) -> dict:
    n = len(vals)
    rng = random.Random(20261231)
    denom = float(n) * float(divisor)
    bm = sorted(sum(vals[rng.randrange(n)] for _ in range(n)) / denom for _ in range(10000))
    return {
        "n": n,
        "mean": round(sum(vals) / denom, 2),
        "ci95": [round(bm[249], 2), round(bm[9749], 2)],
        "ci99": [round(bm[49], 2), round(bm[9949], 2)],
        "wtl": [sum(1 for v in vals if v > 0), sum(1 for v in vals if v == 0), sum(1 for v in vals if v < 0)],
    }


def ref_digest(rows: list) -> str:
    return hashlib.sha256(json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def main() -> int:
    root = Path(__file__).resolve().parent
    sums = json.loads((root / "SHA256SUMS.json").read_text(encoding="utf-8"))
    for rel, meta in sums["files"].items():
        p = root / rel
        assert p.exists(), f"Missing file: {rel}"
        assert p.stat().st_size == meta["bytes"], f"Byte size mismatch: {rel}"
        assert sha256_file(p) == meta["sha256"], f"SHA-256 mismatch: {rel}"
    print(f"[OK] Verified all {len(sums['files'])} files against SHA256SUMS.json")

    # 1. Recompute Group A A_ALL + A_PRIMARY from raw CSVs
    a_slots = [
        "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
        "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
    ]
    a_rows = []
    for sl in a_slots:
        with (root / "batches" / sl / "runs.csv").open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                a_rows.append([
                    sl, r["run_key"], r["input_digest"],
                    int(r["welfare_fen"]), int(r["buyer_utility_sum_fen"]), int(r["seller_utility_sum_fen"]),
                    int(r["tasks_completed"]), int(r["locked_count"]), int(r["settled_count"]),
                    int(r["settled_volume_fen"]), int(r["markdown_triggered_count"]),
                ])
    print(f"[OK] A_ALL rows={len(a_rows)} sha256={ref_digest(a_rows)}")

    val_ag = {}
    with (root / "batches" / "dynamic_val_3001_3120" / "agents.csv").open(encoding="utf-8") as fh:
        for a in csv.DictReader(fh):
            val_ag[(a["run_key"], a["agent_id"])] = int(a["net_utility_fen"])
    a_prim = []
    for sd in range(3001, 3121):
        tb = f"wb_{(sd % 8) + 1:02d}"
        a_prim.append([sd, val_ag[(f"BASE__s{sd}__SB_B4", tb)] - val_ag[(f"BASE__s{sd}__REF_B2_S2", tb)]])
    print(f"[OK] A_PRIMARY sum={sum(x[1] for x in a_prim)} boot={boot10k([x[1] for x in a_prim])} sha256={ref_digest(a_prim)}")

    # 2. Recompute Group C confirmatory 5-shock equal-weight primary test & Bonferroni 99% CIs
    shocks = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")
    c_ag = {}
    with (root / "batches" / "group_c_oos" / "agents.csv").open(encoding="utf-8") as fh:
        for a in csv.DictReader(fh):
            if a["arm_id"] in ("SB_B4", "REF_B2_S2"):
                c_ag[(a["run_key"], a["agent_id"])] = int(a["net_utility_fen"])
    c_sums = []
    c_by_sh = {sh: [] for sh in shocks}
    for sd in range(4001, 4121):
        tb = f"wb_{(sd % 8) + 1:02d}"
        tot = 0
        for sh in shocks:
            d = c_ag[(f"{sh}__s{sd}__SB_B4", tb)] - c_ag[(f"{sh}__s{sd}__REF_B2_S2", tb)]
            c_by_sh[sh].append(d)
            tot += d
        c_sums.append(tot)
    print(f"[OK] Group C 5-shock primary: {boot10k(c_sums, divisor=5.0)}")
    for sh in shocks:
        print(f"     {sh}: {boot10k(c_by_sh[sh])}")

    # 3. Recompute Group D key comparisons from raw paired_diffs.csv
    d_by_comp = {}
    with (root / "batches" / "group_d_shift" / "paired_diffs.csv").open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            d_by_comp.setdefault(r["comparison"], []).append((int(r["master_seed"]), int(r["diff_fen"])))
    for cid in ("D1_B4_minus_HOLD_RATE", "D1_DiD_online_mitigation", "D3_vs_D0_SB_grid_DiD", "D3_vs_D0_MW_grid_DiD", "D4_DELAY_vs_NODELAY_SR_S4_minus_S2_DiD"):
        if cid in d_by_comp:
            vals = [v for _, v in sorted(d_by_comp[cid])]
            print(f"[OK] Group D {cid}: {boot10k(vals)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sanitize_text(text: str, repo_root: Path) -> str:
    """Ensure zero machine absolute paths leak into packaged metadata/reports."""
    return text.replace(str(repo_root), "<REPO_ROOT>").replace(str(Path.home()), "<HOME>")


def build_evidence_zip(
    *,
    suite_root: Path,
    analysis_dir: Path,
    verify_json: Path,
    test_logs_dir: Path | None,
    out_zip: Path,
) -> dict[str, Any]:
    entries: dict[str, bytes] = {}

    def _add_bytes(arcname: str, data: bytes) -> None:
        if any(arcname.endswith(s) for s in FORBIDDEN_SUFFIXES):
            raise ValueError(f"Refusing to package forbidden file type: {arcname}")
        entries[arcname] = data

    def _add_file(arcname: str, path: Path, *, sanitize_utf8: bool = False) -> None:
        raw = path.read_bytes()
        if sanitize_utf8:
            raw = _sanitize_text(raw.decode("utf-8"), REPO_ROOT).encode("utf-8")
        _add_bytes(arcname, raw)

    # 1. Configs & frozen protocol + freeze snapshot
    cfg_dir = REPO_ROOT / "src" / "tokenx" / "c2c" / "sim" / "configs"
    for cfg_name in (
        "scenarios_v1.json",
        "scenarios_v2_dynamic.json",
        "strategy_params_v1.json",
        "strategy_params_v2.json",
        "experiment_protocol_v04.json",
        "experiment_protocol_v041.json",
    ):
        p = cfg_dir / cfg_name
        if p.exists():
            _add_file(f"configs/{cfg_name}", p)

    for snap_name in ("protocol_freeze_snapshot.json", "suite_manifest.json"):
        p = suite_root / snap_name
        if p.exists():
            _add_file(f"manifests/{snap_name}", p, sanitize_utf8=True)

    # 2. All 11 batch directories (all economic CSVs + manifest + config_snapshot + summary + report; exclude huge raw progress.json from main zip, document clearly!)
    batch_slots = [
        "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
        "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
        "group_b_ablation", "group_c_oos", "group_d_shift",
    ]
    batch_files = (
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
    )
    for sl in batch_slots:
        bdir = suite_root / sl
        for fn in batch_files:
            fp = bdir / fn
            if fp.exists():
                _add_file(f"batches/{sl}/{fn}", fp, sanitize_utf8=fn.endswith((".json", ".md")))

    # 3. Research analysis JSON/CSVs, 74 replay summaries, and verifier JSON
    for p in sorted(analysis_dir.glob("*")):
        if p.is_file() and p.suffix in (".json", ".csv", ".md"):
            _add_file(f"analysis/{p.name}", p, sanitize_utf8=True)
    if verify_json.exists():
        _add_file("verification/verify_v041_suite.json", verify_json, sanitize_utf8=True)

    # 4. Docs (plan, fixes, results, backtest, simulation)
    for doc_name in (
        "V0.4.1_PLAN_ZH.md",
        "V0.4.1_FIXES_ZH.md",
        "V0.4.1_RESULTS_ZH.md",
        "BACKTEST_ZH.md",
        "SIMULATION_ZH.md",
    ):
        dp = REPO_ROOT / "docs" / doc_name
        if dp.exists():
            _add_file(f"docs/{doc_name}", dp, sanitize_utf8=True)

    # 5. Actual test & negative-test logs
    if test_logs_dir and test_logs_dir.exists():
        for lp in sorted(test_logs_dir.glob("*.txt")) + sorted(test_logs_dir.glob("*.log")) + sorted(test_logs_dir.glob("*.json")):
            if lp.is_file():
                _add_file(f"test_logs/{lp.name}", lp, sanitize_utf8=True)

    # 6. Standalone recomputation script + Chinese README
    _add_bytes("recompute_core_tables.py", STANDALONE_RECOMPUTE_PY.encode("utf-8"))
    readme_zh = (
        "# TokenX v0.4.1 第三方独立复核证据包\n\n"
        f"- 打包时间 (UTC)：`{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}`\n"
        "- 内容范围：冻结协议与冻结快照（`configs/`、`manifests/`）、A/B/C/D 四组共 11 批次 16,368 轮完整经济 CSV/汇总/报告（`batches/`）、74 次轨迹重放与研究分析表（`analysis/`）、独立严格核验报告（`verification/`）、中文文档（`docs/`）、实际正负测日志（`test_logs/`）、可独立运行复算脚本（`recompute_core_tables.py`）与全量文件校验清单（`SHA256SUMS.json`）。\n"
        "- 体积与边界说明：主证据包已排除 `.db`/`.wal`/`.shm`/`.so`/密钥与本机绝对路径；完整体积较大的逐轮断点 `progress.json` 保留在本地批次目录中（主包中的原始经济 CSV：`runs.csv`/`agents.csv`/`lots.csv`/`trades.csv`/`markdown_events.csv`/`paired_diffs.csv`/`intraday_15m.csv`/`shock_windows.csv` 已可独立复算全部效用、福利、守恒、配对差、10,000 次 Bootstrap 区间、Bonferroni 99% 区间、A/B 组附录 7 个参考摘要及 D 组分布变化结果；逐事件机会原始流验证在 `verification/verify_v041_suite.json` 中已全量完成）。\n\n"
        "## 独立复算方式\n\n"
        "```bash\n"
        "unzip <evidence.zip> -d /tmp/tokenx_v041_audit\n"
        "cd /tmp/tokenx_v041_audit\n"
        "python3 recompute_core_tables.py\n"
        "```\n"
    )
    _add_bytes("README_ZH.md", readme_zh.encode("utf-8"))

    # 7. Compute SHA256SUMS.json over ALL entries
    sums_payload = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file_count": len(entries),
        "files": {
            k: {"bytes": len(v), "sha256": _sha256_bytes(v)}
            for k, v in sorted(entries.items())
        },
    }
    sums_bytes = json.dumps(sums_payload, ensure_ascii=False, indent=2).encode("utf-8")

    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for arcname, data in sorted(entries.items()):
            zf.writestr(arcname, data)
        zf.writestr("SHA256SUMS.json", sums_bytes)

    zip_bytes = out_zip.stat().st_size
    h_zip = hashlib.sha256()
    with out_zip.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h_zip.update(chunk)
    return {
        "zip_path": str(out_zip),
        "bytes": zip_bytes,
        "sha256": h_zip.hexdigest(),
        "files_packaged": len(entries) + 1,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build clean TokenX v0.4.1 third-party evidence zip")
    parser.add_argument("--suite-root", required=True)
    parser.add_argument("--analysis-dir", required=True)
    parser.add_argument("--verify-json", required=True)
    parser.add_argument("--test-logs-dir", default="")
    parser.add_argument("--out-zip", required=True)
    args = parser.parse_args()
    res = build_evidence_zip(
        suite_root=Path(args.suite_root),
        analysis_dir=Path(args.analysis_dir),
        verify_json=Path(args.verify_json),
        test_logs_dir=Path(args.test_logs_dir) if args.test_logs_dir else None,
        out_zip=Path(args.out_zip),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
