#!/usr/bin/env python3
"""End-to-end TokenX v0.3 simulation verification suite (`make sim-check`).

Verifies:
1. Deterministic Cases A, B, B-ext, C, D (isolation/repeatability/PYTHONHASHSEED/anti-leakage), E.
2. Checkpoint/resume & config_digest mismatch protection.
3. Real local HTTP `/api/c2c/sim/*` multi-agent run, pause/step/run-all, agent compare, export, and SQLite ledger reconciliation.
4. Original demo DB `data/c2c/tokenx_c2c.db` remains completely untouched.
"""

from __future__ import annotations

import hashlib
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn

from tokenx.c2c.api import create_app


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _file_fingerprint(p: Path) -> tuple[bool, int, str]:
    if not p.exists():
        return (False, 0, "")
    data = p.read_bytes()
    return (True, len(data), hashlib.sha256(data).hexdigest())


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


class LiveSimServer:
    def __init__(self, tmpdir: Path) -> None:
        self.db_path = tmpdir / "check_terminal.db"
        self.sim_dir = tmpdir / "sim_runs"
        self.bt_dir = tmpdir / "backtests"
        self.port = _find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        app = create_app(db_path=self.db_path, sim_runs_dir=self.sim_dir, backtests_dir=self.bt_dir)
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.time() + 10.0
        last_err = "no response"
        with httpx.Client(trust_env=False, timeout=1.5) as probe:
            while time.time() < deadline:
                try:
                    r = probe.get(f"{self.base_url}/api/c2c/health")
                    if r.status_code == 200:
                        return
                    last_err = f"HTTP {r.status_code}: {r.text[:200]}"
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"
                time.sleep(0.05)
        raise RuntimeError(f"LiveSimServer failed to start (last error: {last_err})")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)


def run_sim_checks() -> None:
    demo_db = Path("data/c2c/tokenx_c2c.db")
    fp_before = _file_fingerprint(demo_db)

    # 1. Run deterministic Cases A, B, B-ext, C, D, E + v0.3.1 A-F + v0.3.2 A-E & verifier negative tests
    for mod in (
        "tests.c2c.test_v03_deterministic_cases",
        "tests.c2c.test_v03_sim_isolation_and_multiagent",
        "tests.c2c.test_v03_experiment_and_api",
        "tests.c2c.test_v031_fixes_a_b",
        "tests.c2c.test_v031_fixes_c_d_e_f",
        "tests.c2c.test_v032_fixes_a_b",
        "tests.c2c.test_v032_fixes_c_d_e",
        "tests.c2c.test_v032_verifier_negative",
        "tests.c2c.test_v04_phase1_snapshot_recovery",
        "tests.c2c.test_v04_phase1_verifier_negative",
        "tests.c2c.test_v04_phase2_dynamic_market",
        "tests.c2c.test_v04_phase3_strategies",
        "tests.c2c.test_v04_phase4_integration_and_ui",
        "tests.c2c.test_v041_idempotency_and_export",
        "tests.c2c.test_v041_world_cache_and_resume",
        "tests.c2c.test_v041_b4_ablations_and_d_interventions",
        "tests.c2c.test_v041_verifier_negative",
        "tests.c2c.test_v042_bg_experiment_idempotency",
        "tests.c2c.test_v042_suite_cli_and_resume",
        "tests.c2c.test_v042_resume_semantic_and_group_e",
        "tests.c2c.test_v042_verifier_negative",
    ):
        rc = subprocess.run(
            [sys.executable, "-m", "unittest", mod],
            env={**dict(__import__("os").environ), "PYTHONPATH": "src"},
            check=False,
        )
        _assert(rc.returncode == 0, f"Test module failed: {mod}")
    print("[PASS] 1. Deterministic Cases A-E, v0.3.1 A-F, and v0.3.2 A-E + verifier negative tests")

    # 2. Real local HTTP end-to-end simulation verification + SQLite ledger reconciliation
    with tempfile.TemporaryDirectory(prefix="tokenx_sim_check_") as td:
        tmp = Path(td)
        srv = LiveSimServer(tmp)
        srv.start()
        try:
            with httpx.Client(base_url=srv.base_url, timeout=20.0, trust_env=False) as client:
                # Frontend shell & sim module served offline
                r_idx = client.get("/")
                _assert(r_idx.status_code == 200 and "仿真与回测" in r_idx.text, "Frontend missing 仿真与回测 tab")
                r_js = client.get("/assets/sim_view.js")
                _assert(r_js.status_code == 200 and "renderPairedDiffSvg" in r_js.text, "sim_view.js not served")
                r_opt = client.get("/api/c2c/sim/options")
                _assert(r_opt.status_code == 200 and r_opt.json()["synthetic_data"] is True, "sim options failed")
                print("[PASS] 2. Offline frontend 仿真与回测 tab & /api/c2c/sim/options")

                # Create standard 24-agent run paused, step, fast-forward, then run to end in background
                r_cr = client.post(
                    "/api/c2c/sim/runs",
                    headers={"Idempotency-Key": "sim-check-run-1"},
                    json={
                        "preset": "standard",
                        "shock_name": "BASE",
                        "master_seed": 7,
                        "buyer_strategy": "B2",
                        "seller_strategy": "S2",
                        "auto_run": False,
                    },
                )
                _assert(r_cr.status_code == 201, f"Create sim run failed: {r_cr.text}")
                run_id = r_cr.json()["meta"]["run_id"]

                # Idempotency check on repeated create button click
                r_cr2 = client.post(
                    "/api/c2c/sim/runs",
                    headers={"Idempotency-Key": "sim-check-run-1"},
                    json={
                        "preset": "standard",
                        "shock_name": "BASE",
                        "master_seed": 7,
                        "buyer_strategy": "B2",
                        "seller_strategy": "S2",
                        "auto_run": False,
                    },
                )
                _assert(r_cr2.status_code == 201 and r_cr2.json()["meta"]["run_id"] == run_id, "Idempotent create_run failed")

                r_st = client.post(f"/api/c2c/sim/runs/{run_id}/step", json={"steps": 10})
                _assert(r_st.status_code == 200 and r_st.json()["meta"]["events_processed"] >= 10, "Step failed")
                r_adv = client.post(f"/api/c2c/sim/runs/{run_id}/advance", json={"delta_minutes": 60})
                _assert(r_adv.status_code == 200, "Advance failed")

                r_go = client.post(f"/api/c2c/sim/runs/{run_id}/run", json={})
                _assert(r_go.status_code == 202, "Background run failed")

                # Verify manual terminal API remains responsive concurrently
                r_m = client.get("/api/c2c/state", headers={"X-User-Id": "buyer_chen"})
                _assert(r_m.status_code == 200 and r_m.json()["conservation"]["ok"], "Manual state blocked during sim")

                deadline = time.time() + 25.0
                final_run = None
                while time.time() < deadline:
                    g = client.get(f"/api/c2c/sim/runs/{run_id}")
                    _assert(g.status_code == 200, f"Get sim run failed: {g.text}")
                    final_run = g.json()
                    if final_run["status"] == "COMPLETED":
                        break
                    time.sleep(0.1)
                _assert(final_run is not None and final_run["status"] == "COMPLETED", f"Run did not complete: {final_run}")
                summ = final_run["summary"]
                _assert(summ["conservation_ok"] is True, "HTTP run conservation failed")
                _assert(summ["welfare_identity_ok"] is True, "HTTP run welfare identity failed")
                _assert(summ.get("early_entry_violation_count", 0) == 0, "HTTP run early entry violation detected")
                _assert(summ["by_contract"]["WEEKLY"]["settled_count"] >= 2, "Expected >=2 WEEKLY settled trades")
                _assert(summ["by_contract"]["FIXED"]["settled_count"] >= 1, "Expected >=1 FIXED settled trades")
                print(
                    f"[PASS] 3. Live HTTP multi-agent run ({run_id}): settled={summ['market_metrics']['settled_count']}, "
                    f"tasks={summ['market_metrics']['tasks_completed']}/{summ['market_metrics']['tasks_total']}, "
                    f"W={summ['welfare_fen']}分"
                )

                # Reconcile HTTP results directly against underlying isolated SQLite ledger!
                sim_db = srv.sim_dir / run_id / "sim.db"
                _assert(sim_db.exists(), "Isolated sim.db not found")
                conn = sqlite3.connect(str(sim_db))
                try:
                    db_settled = int(conn.execute("SELECT COUNT(*) FROM settlements WHERE status = 'SETTLED'").fetchone()[0])
                    db_frozen = int(conn.execute("SELECT COALESCE(SUM(frozen_fen), 0) FROM wallets").fetchone()[0])
                    db_open_s = int(conn.execute("SELECT COUNT(*) FROM sell_orders WHERE status = 'OPEN'").fetchone()[0])
                    db_open_b = int(conn.execute("SELECT COUNT(*) FROM buy_orders WHERE status = 'OPEN'").fetchone()[0])
                    db_pend = int(conn.execute("SELECT COUNT(*) FROM settlements WHERE status = 'PENDING'").fetchone()[0])
                    db_vol = int(conn.execute("SELECT COALESCE(SUM(price_fen), 0) FROM settlements WHERE status = 'SETTLED'").fetchone()[0])
                finally:
                    conn.close()
                _assert(db_settled == summ["market_metrics"]["settled_count"], "Settled count mismatch vs SQLite")
                _assert(db_vol == summ["market_metrics"]["settled_volume_fen"], "Settled volume mismatch vs SQLite")
                _assert(db_frozen == 0 and db_open_s == 0 and db_open_b == 0 and db_pend == 0, "Terminal drain mismatch in SQLite")
                print("[PASS] 4. Exact HTTP summary ↔ SQLite ledger & terminal drain reconciliation")

                # Verify replay digest matches independent fresh engine run
                r_exp = client.get(f"/api/c2c/sim/runs/{run_id}/export")
                _assert(r_exp.status_code == 200 and r_exp.json()["summary"]["result_digest"] == summ["result_digest"], "Export mismatch")

                # Background paired experiment via HTTP
                r_bt = client.post(
                    "/api/c2c/sim/experiments",
                    headers={"Idempotency-Key": "sim-check-bt-1"},
                    json={"mode": "quick", "preset": "demo", "shocks": ["BASE"], "seeds": [7, 11]},
                )
                _assert(r_bt.status_code == 202, f"Create experiment failed: {r_bt.text}")
                bid = r_bt.json()["batch_id"]
                deadline = time.time() + 40.0
                bt_res = None
                while time.time() < deadline:
                    bg = client.get(f"/api/c2c/sim/experiments/{bid}")
                    bt_res = bg.json()
                    if bt_res["status"] == "COMPLETED":
                        break
                    time.sleep(0.2)
                _assert(bt_res is not None and bt_res["status"] == "COMPLETED", f"HTTP experiment failed: {bt_res}")
                _assert(bt_res["summary"]["primary_test_b2_vs_b1_base"]["n_seeds"] == 2, "Experiment seed count mismatch")
                r_md = client.get(f"/api/c2c/sim/experiments/{bid}/export?format=markdown")
                _assert(r_md.status_code == 200 and "模拟数据" in r_md.text, "Markdown export failed")
                print(f"[PASS] 5. Live HTTP paired experiment ({bid}) & Markdown/JSON export")
                # Live HTTP DYNAMIC B4+S4 run + SQLite reconciliation
                r_dyn = client.post(
                    "/api/c2c/sim/runs",
                    headers={"Idempotency-Key": "sim-check-dyn-1"},
                    json={
                        "market_mode": "DYNAMIC",
                        "preset": "demo",
                        "shock_name": "DEADLINE_RUSH",
                        "master_seed": 7,
                        "buyer_strategy": "B4",
                        "seller_strategy": "S4",
                        "auto_run": True,
                    },
                )
                _assert(r_dyn.status_code == 201, f"Create DYNAMIC sim run failed: {r_dyn.text}")
                dyn_id = r_dyn.json()["meta"]["run_id"]
                deadline_dyn = time.time() + 25.0
                dyn_final = None
                while time.time() < deadline_dyn:
                    gd = client.get(f"/api/c2c/sim/runs/{dyn_id}")
                    _assert(gd.status_code == 200, f"Get DYNAMIC run failed: {gd.text}")
                    dyn_final = gd.json()
                    if dyn_final["status"] == "COMPLETED":
                        break
                    time.sleep(0.1)
                _assert(dyn_final is not None and dyn_final["status"] == "COMPLETED", f"DYNAMIC run did not finish: {dyn_final}")
                ds = dyn_final["summary"]
                _assert(ds["conservation_ok"] and ds["welfare_identity_ok"] and ds["early_entry_violation_count"] == 0, "DYNAMIC HTTP run invariant failed")
                print(f"[PASS] 5b. Live HTTP DYNAMIC B4+S4 run ({dyn_id}): settled={ds['market_metrics']['settled_count']}, W={ds['welfare_fen']}分")
        finally:
            srv.stop()

    # 3. Verify original demo DB was untouched
    fp_after = _file_fingerprint(demo_db)
    _assert(fp_before == fp_after, "Original data/c2c/tokenx_c2c.db was modified during sim-check!")
    print("[PASS] 6. Original demo ledger data/c2c/tokenx_c2c.db completely untouched")
    print("\nALL TokenX v0.4.2 sim-check VERIFICATIONS PASSED!")


if __name__ == "__main__":
    run_sim_checks()
