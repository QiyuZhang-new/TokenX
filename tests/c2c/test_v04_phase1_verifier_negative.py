"""Phase 1.2 strict verifier & negative tamper tests covering EVERY gap identified in Section 1.2."""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.sim.experiment import run_backtest_batch
from tokenx.c2c.sim.rng import compute_code_fingerprint

REPO_ROOT = Path(__file__).resolve().parents[2]
VERIFIER = REPO_ROOT / "scripts" / "verify_backtests.py"
PROTOCOL_PATH = REPO_ROOT / "src" / "tokenx" / "c2c" / "sim" / "configs" / "experiment_protocol_v04.json"


def _run_verifier(*extra_args: str) -> subprocess.CompletedProcess[str]:
    env = {**dict(os.environ), "PYTHONPATH": str(REPO_ROOT / "src")}
    return subprocess.run(
        [sys.executable, str(VERIFIER), *extra_args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )


def _rewrite_csv(path: Path, mutator) -> None:
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    mutator(rows)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    for r in rows:
        w.writerow(r)
    path.write_text(buf.getvalue(), encoding="utf-8")


class TestV04Phase1VerifierNegative(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._td = tempfile.TemporaryDirectory(prefix="tx_v04_p1_ver_")
        cls.root = Path(cls._td.name)
        # Small 3-run primary batch (demo, BASE, seed 7) for fast tamper tests
        cls.b_small = cls.root / "small_3run"
        run_backtest_batch(
            batch_id="small_3run",
            mode="primary",
            out_dir=cls.b_small,
            preset="demo",
            shocks=["BASE"],
            seeds=[7],
            experiments=["primary"],
            max_workers=1,
            bootstrap_resamples=200,
        )
        # Also build a tiny full batch on demo/BASE/seed 7 for valid doc + tamper tests
        cls.b_full = cls.root / "small_full"
        run_backtest_batch(
            batch_id="small_full",
            mode="full",
            out_dir=cls.b_full,
            preset="demo",
            shocks=["BASE"],
            seeds=[7],
            experiments=["single_buyer", "single_seller", "market_wide"],
            include_ablations=True,
            max_workers=1,
            bootstrap_resamples=200,
        )
        # Build matching doc with required tables (primary, single_buyer, market_wide, stress_timing)
        p_sum = json.loads((cls.b_small / "summary.json").read_text(encoding="utf-8"))
        f_sum = json.loads((cls.b_full / "summary.json").read_text(encoding="utf-8"))
        with (cls.b_full / "runs.csv").open("r", encoding="utf-8") as fh:
            f_runs = list(csv.DictReader(fh))
        pr = p_sum["primary_pairs"][0]
        def _fi(v: int) -> str:
            return f"+{v}" if v > 0 else str(v)
        role_lbl = "REGULAR" if "REGULAR" in pr.get("target_role", "") else "RUSH"
        sb = f_sum["single_buyer_by_shock"]["BASE"]
        mw = f_sum["market_wide_by_shock"]["BASE"]
        ref_r = next(r for r in f_runs if r["arm_id"] == "REF_B2_S2")
        max_lk = ref_r["latest_lock_offset_s"]
        cls.max_lk = max_lk

        lines = [
            f"# Test Doc",
            f"batches: small_3run small_full",
            f"fp: {compute_code_fingerprint()}",
            "",
            "| 种子 | 目标买方 | 角色 | `B2` 净效用 | `B1` 净效用 | `v0.4.0` 差值 | 货款节省 | 摩擦节省 | 任务价值变化 | 多完成任务 |",
            "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
            f"| `{pr['master_seed']}` | `{pr['agent_id']}` | `{role_lbl}` | `{_fi(pr['a_utility_fen'])}` | `{_fi(pr['b_utility_fen'])}` | `{_fi(pr['diff_fen'])}` | `{_fi(pr['cash_payment_saving_fen'])}` | `{_fi(pr['friction_saving_fen'])}` | `{_fi(pr['task_value_delta_fen'])}` | `{_fi(pr['extra_tasks'])}` |",
            "",
            "| 策略 (`BASE`) | 均值净效用(分) | 现金变化(分) | 绝对负效用率 (`U<0`) |",
            "|---|---:|---:|---|",
        ]
        for s in ("B0", "B1", "B2", "B3"):
            ar = sb[s]["abs_negative_utility_rate"]
            lines.append(f"| `{s}` | `{sb[s]['mean_net_utility_fen']:.2f}` | `{sb[s]['mean_cash_delta_fen']:+.2f}` | `{ar['value']*100:.2f}% ({ar['numerator']}/{ar['denominator']})` |")
        lines += [
            "",
            "| 策略组合 (`BASE`, `n=1`) | 总福利 `W` (分) | 买方人均 (分) | 卖方人均 (分) |",
            "|---|---:|---:|---:|",
        ]
        for c in ("B0+S0", "B1+S1", "B2+S2", "B3+S3"):
            lines.append(f"| `{c}` | `{mw[c]['mean_welfare_fen']:.1f}` | `{mw[c]['mean_buyer_utility_fen']:.2f}` | `{mw[c]['mean_seller_utility_fen']:.2f}` |")
        lines += [
            "",
            "| 冲击情景 (`B2+S2`) | 最晚锁单距开场 |",
            "|---|---:|",
            f"| `BASE` | `{max_lk}s` |",
        ]
        cls.valid_doc = cls.root / "valid_doc.md"
        cls.valid_doc.write_text("\n".join(lines) + "\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._td.cleanup()

    def _clone(self, src: Path, name: str) -> Path:
        dst = self.root / f"copy_{name}"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        return dst

    def test_1_masquerading_same_3run_dir_as_all_three_formal_batches_fails_even_with_skip_invariances(self) -> None:
        """Section 1.2: 3-run primary dir masquerading as quick/primary/full MUST fail in strict mode EVEN with --skip-invariances."""
        out_json = self.root / "masq_out.json"
        res = _run_verifier(
            "--quick", str(self.b_small),
            "--primary", str(self.b_small),
            "--full", str(self.b_small),
            "--strict-protocol", str(PROTOCOL_PATH),
            "--skip-invariances",
            "--out", str(out_json),
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Duplicate/masqueraded batch directory", res.stderr)
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        # Skipped invariance MUST be reported as SKIPPED / ok=None, NEVER ok=True!
        self.assertEqual(rep["invariances"]["status"], "SKIPPED")
        self.assertIsNone(rep["invariances"]["ok"])
        self.assertEqual(rep["verification_scope"], "PARTIAL_SKIPPED_INVARIANCES")

    def test_2_tampered_code_fingerprint_fails(self) -> None:
        d = self._clone(self.b_small, "fp")
        man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        man["code_fingerprint"] = "0" * 64
        (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
        res = _run_verifier("--quick", str(d), "--primary", str(d), "--full", str(self.b_full), "--skip-invariances")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("code_fingerprint mismatch", res.stderr)

    def test_3_tampered_record_integrity_digest_fails(self) -> None:
        d = self._clone(self.b_small, "rec_dig")
        prog = json.loads((d / "progress.json").read_text(encoding="utf-8"))
        first_k = next(iter(prog["completed_runs"]))
        prog["completed_runs"][first_k]["record_integrity_digest"] = "f" * 64
        (d / "progress.json").write_text(json.dumps(prog), encoding="utf-8")
        res = _run_verifier("--quick", str(d), "--primary", str(d), "--full", str(self.b_full), "--skip-invariances")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("record_integrity_digest mismatch", res.stderr)

    def test_4_tampered_progress_completed_count_fails(self) -> None:
        d = self._clone(self.b_small, "comp_cnt")
        prog = json.loads((d / "progress.json").read_text(encoding="utf-8"))
        prog["completed_count"] = int(prog["completed_count"]) + 5
        (d / "progress.json").write_text(json.dumps(prog), encoding="utf-8")
        res = _run_verifier("--quick", str(d), "--primary", str(d), "--full", str(self.b_full), "--skip-invariances")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("completed_count mismatch", res.stderr)

    def test_5_tampered_run_tasks_completed_and_agent_tasks_total_fail(self) -> None:
        d1 = self._clone(self.b_small, "run_tc")
        _rewrite_csv(d1 / "runs.csv", lambda rows: rows[0].__setitem__("tasks_completed", str(int(rows[0]["tasks_completed"]) + 1)))
        res1 = _run_verifier("--quick", str(d1), "--primary", str(d1), "--full", str(self.b_full), "--skip-invariances")
        self.assertNotEqual(res1.returncode, 0)
        self.assertIn("tasks_completed", res1.stderr)

        d2 = self._clone(self.b_small, "ag_tt")
        _rewrite_csv(d2 / "agents.csv", lambda rows: rows[0].__setitem__("tasks_total", str(int(rows[0]["tasks_total"]) + 1)))
        res2 = _run_verifier("--quick", str(d2), "--primary", str(d2), "--full", str(self.b_full), "--skip-invariances")
        self.assertNotEqual(res2.returncode, 0)
        self.assertIn("tasks_total", res2.stderr)

    def test_6_tampered_locked_at_s_and_deleted_declared_file_fail(self) -> None:
        d1 = self._clone(self.b_small, "locked_at")
        _rewrite_csv(d1 / "trades.csv", lambda rows: rows[0].__setitem__("locked_at_s", str(int(rows[0]["locked_at_s"]) + 7)))
        res1 = _run_verifier("--quick", str(d1), "--primary", str(d1), "--full", str(self.b_full), "--skip-invariances")
        self.assertNotEqual(res1.returncode, 0)
        self.assertIn("locked_at_s", res1.stderr)

        d2 = self._clone(self.b_small, "decl_file")
        man = json.loads((d2 / "manifest.json").read_text(encoding="utf-8"))
        man["files"].append("extra_declared_audit.csv")
        (d2 / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
        res2 = _run_verifier("--quick", str(d2), "--primary", str(d2), "--full", str(self.b_full), "--skip-invariances")
        self.assertNotEqual(res2.returncode, 0)
        self.assertIn("Declared manifest file missing", res2.stderr)

    def test_7_doc_tamper_latest_lock_time_and_deleted_required_table_fail(self) -> None:
        # Baseline valid doc passes under --strict-doc
        ok_res = _run_verifier(
            "--quick", str(self.b_small),
            "--primary", str(self.b_small),
            "--full", str(self.b_full),
            "--check-doc", str(self.valid_doc),
            "--strict-doc",
            "--skip-invariances",
        )
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)

        # Tamper latest lock time
        bad_lk_doc = self.root / "bad_lk.md"
        bad_lk_doc.write_text(self.valid_doc.read_text(encoding="utf-8").replace(f"`{self.max_lk}s`", "`99999s`"), encoding="utf-8")
        r1 = _run_verifier(
            "--quick", str(self.b_small), "--primary", str(self.b_small), "--full", str(self.b_full),
            "--check-doc", str(bad_lk_doc), "--strict-doc", "--skip-invariances",
        )
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("latest_lock_offset mismatch", r1.stderr)

        # Delete entire required market-wide table
        raw_lines = self.valid_doc.read_text(encoding="utf-8").splitlines()
        trimmed = [ln for ln in raw_lines if "策略组合" not in ln and "B0+S0" not in ln and "B1+S1" not in ln and "B2+S2" not in ln and "B3+S3" not in ln]
        bad_tbl_doc = self.root / "missing_mw_table.md"
        bad_tbl_doc.write_text("\n".join(trimmed) + "\n", encoding="utf-8")
        r2 = _run_verifier(
            "--quick", str(self.b_small), "--primary", str(self.b_small), "--full", str(self.b_full),
            "--check-doc", str(bad_tbl_doc), "--strict-doc", "--skip-invariances",
        )
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("missing required BASE market-wide", r2.stderr)

    def test_8_b1_4h_doc_tamper_mean_wtl_and_10k_ci_fail(self) -> None:
        """Test tampering 4h mean, W/T/L, 10k CI, and batch name (incl. footnote paste attack) on isolated fixture + optional historical dir."""
        # 1) Always-on isolated 30-seed B1_4H fixture using demo preset (ZERO skipTest on clean machines!)
        b1_4h_iso = self.root / "iso_b1_4h_30"
        b1_4h_iso.mkdir(parents=True, exist_ok=True)
        # Create a 30-row deterministic B1_4H CSV + summary fixture paired with self.b_full? Even better: run a real 30-run demo B1_4H + ref batch!
        ref_30 = self.root / "iso_ref_30"
        b14_30 = self.root / "iso_b14_30"
        run_backtest_batch(
            batch_id="iso_ref_30",
            mode="primary",
            out_dir=ref_30,
            preset="demo",
            shocks=["BASE"],
            seeds=list(range(1001, 1031)),
            experiments=["primary"],
            max_workers=2,
            bootstrap_resamples=200,
        )
        run_backtest_batch(
            batch_id="iso_b14_30",
            mode="legacy_b1_4h",
            out_dir=b14_30,
            preset="demo",
            shocks=["BASE"],
            seeds=list(range(1001, 1031)),
            experiments=["b1_4h_only"],
            max_workers=2,
            bootstrap_resamples=200,
        )
        # Compute exact real B2 - B1_4H stats from isolated fixture
        with (ref_30 / "runs.csv").open(encoding="utf-8") as fh:
            r_ref = {r["run_key"]: r for r in csv.DictReader(fh)}
        with (ref_30 / "agents.csv").open(encoding="utf-8") as fh:
            ref_agents_all = list(csv.DictReader(fh))
        ag_ref = {(a["run_key"], a["agent_id"]): int(a["net_utility_fen"]) for a in ref_agents_all}
        with (b14_30 / "runs.csv").open(encoding="utf-8") as fh:
            r_b14 = {r["run_key"]: r for r in csv.DictReader(fh)}
        with (b14_30 / "agents.csv").open(encoding="utf-8") as fh:
            ag_b14 = {(a["run_key"], a["agent_id"]): int(a["net_utility_fen"]) for a in csv.DictReader(fh)}
        diffs_iso = []
        for sd in range(1001, 1031):
            tb = r_b14[f"BASE__s{sd}__SB_B1_4H"]["target_buyer_id"]
            diffs_iso.append(ag_ref[(f"BASE__s{sd}__REF_B2_S2", tb)] - ag_b14[(f"BASE__s{sd}__SB_B1_4H", tb)])
        import random as _rnd
        _rng = _rnd.Random(20261231)
        _bm = sorted(sum(diffs_iso[_rng.randrange(30)] for _ in range(30)) / 30.0 for _ in range(10000))
        mean_iso = round(sum(diffs_iso) / 30.0, 2)
        w_iso = sum(1 for x in diffs_iso if x > 0)
        t_iso = sum(1 for x in diffs_iso if x == 0)
        l_iso = sum(1 for x in diffs_iso if x < 0)
        ci_iso = f"[{_bm[249]:+.2f}, {_bm[9749]:+.2f}]"
        mean_str = f"{mean_iso:+.2f}"
        wtl_str = f"{w_iso} / {t_iso} / {l_iso}"

        doc_base = self.valid_doc.read_text(encoding="utf-8") + (
            "\n\n### 3.4 4h 稳健性对照表\n\n"
            "| 对比项 (1001..1030, n=30) | 批次名 | 均值差 (分) | 胜/平/负 | 10,000 次 95% CI |\n"
            "|---|---|---:|---:|---|\n"
            f"| `B2 − B1_4H` | `iso_b14_30` | `{mean_str}` | `{wtl_str}` | `{ci_iso}` |\n"
        )
        # Tamper EACH column inside the table AND paste the real value into an unrelated footnote!
        for tag, old_s, new_s, expected_err in (
            ("mean", mean_str, "+9999.99", "B1_4H mean"),
            ("wtl", wtl_str, "29 / 1 / 0", "B1_4H W/T/L"),
            ("ci10k", ci_iso, "[+8888.00, +9999.00]", "B1_4H 10k CI"),
            ("batch", "iso_b14_30", "wrong_batch_999", "B1_4H batch_id"),
        ):
            tmp_doc = self.root / f"iso_bad_4h_{tag}.md"
            tampered = doc_base.replace(old_s, new_s, 1) + f"\n\n[^fn1]: 无关脚注粘贴正确文本 {old_s}\n"
            tmp_doc.write_text(tampered, encoding="utf-8")
            # Pair with ref_30 as full? Wait: valid_doc matches b_small/b_full; verify b1_4h directly against ref_30 using full_iso!
            # Even simpler: check our isolated doc against b_small/b_small/b_full + b14_30 (matching ref_30 via standalone verify or real v0.3.2)!
            from scripts.verify_backtests import _parse_markdown_tables_with_sections, _verify_b1_4h_artifacts, _verify_b1_4h_structured_table
            b14_checked = _verify_b1_4h_artifacts(b14_30, ref_res=None)
            # Attach exact ref-paired bootstrap stats from iso ref_30
            b14_checked = _verify_b1_4h_artifacts(
                b14_30,
                ref_res={
                    "ok": True,
                    "runs_by_key": r_ref,
                    "agents_by_run": {
                        rk: [a for a in ref_agents_all if a["run_key"] == rk]
                        for rk in r_ref
                    },
                },
            )
            self.assertTrue(b14_checked["ok"], b14_checked)
            tbls = _parse_markdown_tables_with_sections(tampered)
            doc_errs = _verify_b1_4h_structured_table(tbls, b14_checked, strict_tables=True, full_text=tampered)
            self.assertTrue(any(expected_err in e for e in doc_errs), f"Footnote paste bypassed check for {tag}: {doc_errs}")

        # 2) Optional explicit env-configured or read-only local v0.3.2 check (when present)
        bt_root = REPO_ROOT / "data" / "c2c" / "backtests"
        q32 = Path(os.environ.get("TOKENX_V032_QUICK_DIR", str(bt_root / "v032-20261231T130607Z-40-quick")))
        p32 = Path(os.environ.get("TOKENX_V032_PRIMARY_DIR", str(bt_root / "v032-20261231T130607Z-40-primary")))
        f32 = Path(os.environ.get("TOKENX_V032_FULL_DIR", str(bt_root / "v032-20261231T130607Z-40-full")))
        r32 = Path(os.environ.get("TOKENX_V032_B1_4H_DIR", str(bt_root / "v032-20261231T130607Z-40-robustness-b1-4h")))
        if q32.exists() and p32.exists() and f32.exists() and r32.exists():
            base_doc_text = (REPO_ROOT / "docs" / "BACKTEST_ZH.md").read_text(encoding="utf-8")
            for tag, old_s, new_s, expected_err in (
                ("mean_999", "+309.20", "+999.20", "B1_4H mean"),
                ("wtl", "18 / 7 / 5", "29 / 1 / 0", "B1_4H W/T/L"),
                ("ci10k", "[+140.53, +474.00]", "[+500.00, +900.00]", "B1_4H 10k CI"),
            ):
                tmp_doc = self.root / f"bad_4h_{tag}.md"
                tampered_hist = base_doc_text.replace(old_s, new_s, 1) + f"\n\n## 附录脚注\n\n[^fn]: 粘贴正确文本 {old_s}\n"
                tmp_doc.write_text(tampered_hist, encoding="utf-8")
                res = _run_verifier(
                    "--quick", str(q32), "--primary", str(p32), "--full", str(f32),
                    "--b1-4h", str(r32), "--check-doc", str(tmp_doc), "--strict-doc", "--skip-invariances",
                )
                self.assertNotEqual(res.returncode, 0, f"Tamper {tag} MUST fail verifier")
                self.assertIn(expected_err, res.stderr)


if __name__ == "__main__":
    unittest.main()
