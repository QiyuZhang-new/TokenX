"""Negative tamper-detection tests for scripts/verify_backtests.py (Section 三.4).

Builds a fresh isolated valid miniature batch trio (quick/primary/full on demo seeds) plus a
structured Markdown report, then injects ALL 8 required corruptions on independent temp copies
and asserts scripts/verify_backtests.py exits non-zero and reports the offending key/column.
"""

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

REPO_ROOT = Path(__file__).resolve().parents[2]
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify_backtests.py"


def _run_verifier(q: Path, p: Path, f: Path, *, doc: Path | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        str(VERIFY_SCRIPT),
        "--quick", str(q),
        "--primary", str(p),
        "--full", str(f),
        "--skip-invariances",
    ]
    if doc is not None:
        cmd.extend(["--check-doc", str(doc)])
    env = {**dict(os.environ), "PYTHONPATH": str(REPO_ROOT / "src")}
    return subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames)
    w.writeheader()
    for r in rows:
        w.writerow(r)
    path.write_text(buf.getvalue(), encoding="utf-8")


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def _build_valid_doc(q_dir: Path, p_dir: Path, f_dir: Path) -> str:
    qm = json.loads((q_dir / "manifest.json").read_text(encoding="utf-8"))
    pm = json.loads((p_dir / "manifest.json").read_text(encoding="utf-8"))
    fm = json.loads((f_dir / "manifest.json").read_text(encoding="utf-8"))
    ps = json.loads((p_dir / "summary.json").read_text(encoding="utf-8"))
    fs = json.loads((f_dir / "summary.json").read_text(encoding="utf-8"))

    pt = ps["primary_test_b2_vs_b1_base"]
    pd = ps["primary_decomposition"]
    _, p_agents = _read_csv(p_dir / "agents.csv")
    role_map = {(int(a["master_seed"]), a["agent_id"]): a["role"] for a in p_agents if a["arm_id"] == "REF_B2_S2"}

    lines = [
        f"# TokenX v{pm['engine_version']} Backtest Doc",
        f"- quick: `{qm['batch_id']}`",
        f"- primary: `{pm['batch_id']}`",
        f"- full: `{fm['batch_id']}`",
        f"- code_fingerprint: `{fm['code_fingerprint']}`",
        f"- primary summary: `{pt['mean']:+.2f}` median `{pt['median']:+.2f}` CI `[{pt['ci95_low']:+.2f}, {pt['ci95_high']:+.2f}]` W/T/L `{pt['win_count']} / {pt['tie_count']} / {pt['loss_count']}`",
        f"- decomp: cash `{pd['mean_cash_payment_saving_fen']:+.2f}` fric `{pd['mean_friction_saving_fen']:+.2f}` tv `{pd['mean_task_value_delta_fen']:+.2f}`",
        "",
        "| 种子 | 目标买方 | 角色 | `B2` 净效用 | `B1` 净效用 | `v0.3.2` 差值 | 货款节省 | 摩擦节省 | 任务价值变化 | 多完成任务 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(ps["primary_pairs"], key=lambda x: int(x["master_seed"])):
        sd = int(r["master_seed"])
        ag = r["agent_id"]
        role = "REGULAR" if "REGULAR" in role_map[(sd, ag)] else "RUSH"
        def _s(v: int) -> str:
            return f"+{v}" if v > 0 else str(v)
        lines.append(
            f"| `{sd}` | `{ag}` | `{role}` | `{_s(int(r['a_utility_fen']))}` | `{_s(int(r['b_utility_fen']))}` | "
            f"`{_s(int(r['diff_fen']))}` | `{_s(int(r['cash_payment_saving_fen']))}` | `{_s(int(r['friction_saving_fen']))}` | "
            f"`{_s(int(r['task_value_delta_fen']))}` | `{_s(int(r['extra_tasks']))}` |"
        )

    lines.extend([
        "",
        "| 策略 (`BASE`) | 均值净效用(分) | 现金变化(分) | 绝对负效用率 (`U<0`) |",
        "|---|---:|---:|---|",
    ])
    for strat, st in fs["single_buyer_by_shock"]["BASE"].items():
        abs_r = st["abs_negative_utility_rate"]
        abs_s = f"{abs_r['value']*100:.2f}% ({abs_r['numerator']}/{abs_r['denominator']})"
        lines.append(f"| `{strat}` | `{st['mean_net_utility_fen']:.2f}` | `{st['mean_cash_delta_fen']:+.2f}` | `{abs_s}` |")

    lines.extend([
        "",
        "| 策略组合 (`BASE`) | 总福利 `W` (分) | 买方人均 (分) | 卖方人均 (分) |",
        "|---|---:|---:|---:|",
    ])
    for combo, st in fs["market_wide_by_shock"]["BASE"].items():
        lines.append(
            f"| `{combo}` | `{st['mean_welfare_fen']:.1f}` | `{st['mean_buyer_utility_fen']:.2f}` | `{st['mean_seller_utility_fen']:.2f}` |"
        )
    return "\n".join(lines) + "\n"


class TestV032VerifierNegative(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._td = tempfile.TemporaryDirectory(prefix="tx_v032_verneg_")
        root = Path(cls._td.name)
        cls.q_dir = root / "q_ok"
        cls.p_dir = root / "p_ok"
        cls.f_dir = root / "f_ok"
        # Tiny valid demo batches (2 seeds: 7, 11) for fast but complete negative CLI verification
        run_backtest_batch(
            batch_id="neg-q", mode="quick", out_dir=cls.q_dir,
            preset="demo", shocks=["BASE"], seeds=[7, 11],
            experiments=["single_buyer", "single_seller", "market_wide"],
            include_ablations=False, max_workers=1, bootstrap_resamples=2000,
        )
        run_backtest_batch(
            batch_id="neg-p", mode="primary", out_dir=cls.p_dir,
            preset="demo", shocks=["BASE"], seeds=[7, 11],
            experiments=["primary"], include_ablations=False, max_workers=1, bootstrap_resamples=2000,
        )
        run_backtest_batch(
            batch_id="neg-f", mode="full", out_dir=cls.f_dir,
            preset="demo", shocks=["BASE", "SELLER_RETURN"], seeds=[7, 11],
            experiments=["single_buyer", "single_seller", "market_wide"],
            include_ablations=True, max_workers=1, bootstrap_resamples=2000,
        )
        cls.doc_path = root / "valid_doc.md"
        cls.doc_path.write_text(_build_valid_doc(cls.q_dir, cls.p_dir, cls.f_dir), encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._td.cleanup()

    def _clone(self, name: str) -> tuple[Path, Path, Path, Path]:
        base = Path(self._td.name) / name
        q = base / "q"
        p = base / "p"
        f = base / "f"
        d = base / "doc.md"
        shutil.copytree(self.q_dir, q)
        shutil.copytree(self.p_dir, p)
        shutil.copytree(self.f_dir, f)
        shutil.copyfile(self.doc_path, d)
        return q, p, f, d

    def test_valid_baseline_passes(self) -> None:
        res = _run_verifier(self.q_dir, self.p_dir, self.f_dir, doc=self.doc_path)
        self.assertEqual(res.returncode, 0, f"Baseline valid batches should pass:\nOUT:\n{res.stdout}\nERR:\n{res.stderr}")

    def test_negative_1_delete_one_trade_row(self) -> None:
        q, p, f, _ = self._clone("neg1_del_trade")
        hdr, rows = _read_csv(p / "trades.csv")
        self.assertTrue(len(rows) > 0)
        removed_tid = rows[0]["trade_id"]
        _write_csv(p / "trades.csv", hdr, rows[1:])
        res = _run_verifier(q, p, f)
        self.assertNotEqual(res.returncode, 0, "Deleting 1 trade row MUST fail")
        self.assertTrue(removed_tid in res.stderr or "trades.csv" in res.stderr, res.stderr)

    def test_negative_2_empty_trades_csv_header_only(self) -> None:
        q, p, f, _ = self._clone("neg2_empty_trades")
        hdr, _ = _read_csv(p / "trades.csv")
        _write_csv(p / "trades.csv", hdr, [])
        res = _run_verifier(q, p, f)
        self.assertNotEqual(res.returncode, 0, "Header-only trades.csv MUST fail when locked_count > 0")
        self.assertIn("trades", res.stderr.lower())

    def test_negative_3_delete_markdown_events_csv(self) -> None:
        q, p, f, _ = self._clone("neg3_del_md")
        (p / "markdown_events.csv").unlink()
        res = _run_verifier(q, p, f)
        self.assertNotEqual(res.returncode, 0, "Deleting markdown_events.csv MUST fail")
        self.assertIn("markdown_events.csv", res.stderr)

    def test_negative_4_duplicate_row_in_trades_csv(self) -> None:
        q, p, f, _ = self._clone("neg4_dup_row")
        hdr, rows = _read_csv(p / "trades.csv")
        _write_csv(p / "trades.csv", hdr, rows + [rows[0]])
        res = _run_verifier(q, p, f)
        self.assertNotEqual(res.returncode, 0, "Duplicating a row in trades.csv MUST fail")
        self.assertIn(rows[0]["trade_id"], res.stderr)

    def test_negative_5_wrong_buyer_on_settled_trade(self) -> None:
        q, p, f, _ = self._clone("neg5_wrong_buyer")
        hdr, rows = _read_csv(p / "trades.csv")
        target = next(r for r in rows if r["status"] == "SETTLED")
        target["buyer_user_id"] = "wb_wrong"
        _write_csv(p / "trades.csv", hdr, rows)
        res = _run_verifier(q, p, f)
        self.assertNotEqual(res.returncode, 0, "Wrong buyer_user_id MUST fail")
        self.assertIn(target["trade_id"], res.stderr)

    def test_negative_6_failed_trade_with_positive_task_value(self) -> None:
        q, p, f, _ = self._clone("neg6_failed_pos_tv")
        hdr, rows = _read_csv(f / "trades.csv")
        # Find or convert a non-settled row; if none in tiny demo, mark a row FAILED with positive buyer_task_value_fen
        non_settled = next((r for r in rows if r["status"] != "SETTLED"), None)
        if non_settled is not None:
            non_settled["buyer_task_value_fen"] = "500"
            tid = non_settled["trade_id"]
        else:
            rows[0]["status"] = "FAILED"
            rows[0]["buyer_task_value_fen"] = "500"
            tid = rows[0]["trade_id"]
        _write_csv(f / "trades.csv", hdr, rows)
        res = _run_verifier(q, p, f)
        self.assertNotEqual(res.returncode, 0, "Non-settled trade with positive buyer_task_value_fen MUST fail")
        self.assertIn(tid, res.stderr)

    def test_negative_7_shift_both_paired_endpoints_keeping_diff_constant(self) -> None:
        q, p, f, _ = self._clone("neg7_shift_both")
        hdr, rows = _read_csv(f / "paired_diffs.csv")
        # Pick a non-primary comparison (e.g. SS_S2_minus_S0 or MW_B2S2_minus_B0S0) so verifier must check ALL 18 comparisons!
        target = next(r for r in rows if r["comparison"] == "SS_S2_minus_S0")
        target["a_utility_fen"] = str(int(target["a_utility_fen"]) + 100)
        target["b_utility_fen"] = str(int(target["b_utility_fen"]) + 100)
        # diff_fen stays unchanged!
        _write_csv(f / "paired_diffs.csv", hdr, rows)
        res = _run_verifier(q, p, f)
        self.assertNotEqual(res.returncode, 0, "Shifting both endpoints keeping diff constant MUST fail")
        self.assertIn("SS_S2_minus_S0", res.stderr)

    def test_negative_8_swap_two_columns_in_doc_table(self) -> None:
        q, p, f, d = self._clone("neg8_swap_doc_cols")
        lines = d.read_text(encoding="utf-8").splitlines()
        swapped = []
        did_swap = False
        for ln in lines:
            if not did_swap and ln.startswith("| `7` |"):
                parts = [c.strip() for c in ln.strip().strip("|").split("|")]
                # Swap B2 utility (col 3) and B1 utility (col 4) — or cash_saving (6) and task_value_delta (8)!
                if parts[6] != parts[8]:
                    parts[6], parts[8] = parts[8], parts[6]
                else:
                    parts[3], parts[4] = parts[4], parts[3]
                    if parts[3] == parts[4]:
                        parts[3] = "`+99999`"
                swapped.append("| " + " | ".join(parts) + " |")
                did_swap = True
            else:
                swapped.append(ln)
        self.assertTrue(did_swap)
        d.write_text("\n".join(swapped) + "\n", encoding="utf-8")
        res = _run_verifier(q, p, f, doc=d)
        self.assertNotEqual(res.returncode, 0, "Swapping two columns in Markdown doc table MUST fail")
        self.assertIn("seed=7", res.stderr)


if __name__ == "__main__":
    unittest.main()
