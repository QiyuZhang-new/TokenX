#!/usr/bin/env python3
"""End-to-end real-HTTP verification suite (`make c2c-check`) using an isolated temp SQLite DB."""

from __future__ import annotations

import concurrent.futures
import socket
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


class LiveServer:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.port = _find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        app = create_app(db_path=self.db_path)
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                r = httpx.get(f"{self.base_url}/api/c2c/health", timeout=1.0)
                if r.status_code == 200:
                    return
            except Exception:
                pass
            time.sleep(0.05)
        raise RuntimeError("TokenX C2C live HTTP server failed to start in time")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def run_checks() -> None:
    with tempfile.TemporaryDirectory(prefix="tokenx_c2c_check_") as tmpdir:
        db_path = Path(tmpdir) / "tokenx_check.db"
        srv = LiveServer(db_path)
        srv.start()
        try:
            with httpx.Client(base_url=srv.base_url, timeout=10.0) as client:
                # 1. Static offline web UI & health check
                r_index = client.get("/")
                _assert(r_index.status_code == 200 and "TokenX" in r_index.text, "Frontend index.html failed")
                print("[PASS] 1. Offline frontend & health endpoint")

                # 2. Initial state & conservation check
                state = client.get("/api/c2c/state", headers={"X-User-Id": "buyer_chen"}).json()
                _assert(state["clock"]["display"] == "2026-12-31 17:50:00", f"Unexpected clock: {state['clock']}")
                _assert(len(state["users"]) >= 4, "Expected at least 4 preset users")
                _assert(state["conservation"]["ok"] is True, "Initial conservation failed")
                print("[PASS] 2. Preset clock (2026-12-31 17:50:00), users & initial conservation")

                # 3. Market order book priority & Scenario A / B valuation verification
                mkt = client.get("/api/c2c/market/orders").json()
                ord_ids = [o["order_id"] for o in mkt["orders"]]
                _assert(ord_ids.index("ORD-A") < ord_ids.index("ORD-A2"), "Time priority failed for ORD-A vs ORD-A2")
                _assert(ord_ids.index("ORD-E") < ord_ids.index("ORD-E2"), "Price priority failed for ORD-E vs ORD-E2")

                val_a = client.post("/api/c2c/valuation/order/ORD-A", json={"min_remaining_minutes": 240}).json()
                _assert(val_a["valuation"]["max_bid_fen"] == 1775, f"Scenario A max_bid mismatch: {val_a}")
                _assert(val_a["valuation"]["conservative_max_bid_fen"] == 1400, "Scenario A conservative mismatch")
                _assert(val_a["valuation"]["expected_profit_fen"] == 275, "Scenario A profit mismatch")
                _assert(len(val_a["valuation"]["curve"]) >= 5, "Valuation curve missing")

                val_b = client.post("/api/c2c/valuation/order/ORD-B", json={"min_remaining_minutes": 120}).json()
                _assert(val_b["valuation"]["max_bid_fen"] == 900, f"Scenario B max_bid mismatch: {val_b}")
                print("[PASS] 3. Price-time priority & Scenario A (17.75/14.00/+2.75) / B (9.00) valuation")

                # 4. Scenario A full lifecycle + idempotency replay check
                buy_a_1 = client.post(
                    "/api/c2c/orders/ORD-A/buy",
                    headers={"X-User-Id": "buyer_chen", "Idempotency-Key": "check-buy-a"},
                    json={"min_remaining_minutes": 240},
                )
                _assert(buy_a_1.status_code == 200, f"Buy ORD-A failed: {buy_a_1.text}")
                buy_a_data = buy_a_1.json()
                _assert(buy_a_data["delivery_deadline_display"] == "2026-12-31 18:00:00", "Deadline D != 18:00")
                _assert(buy_a_data["buyer_available_fen"] == 2500 and buy_a_data["buyer_frozen_fen"] == 1500, "Freeze mismatch")

                # Replay same idempotency key -> exact replay without duplicate trade
                buy_a_replay = client.post(
                    "/api/c2c/orders/ORD-A/buy",
                    headers={"X-User-Id": "buyer_chen", "Idempotency-Key": "check-buy-a"},
                    json={"min_remaining_minutes": 240},
                )
                _assert(buy_a_replay.status_code == 200, "Idempotency replay failed")
                _assert(buy_a_replay.headers.get("X-Idempotent-Replay") == "true", "Missing replay header")
                _assert(buy_a_replay.json()["settlement_id"] == buy_a_data["settlement_id"], "Replay ID mismatch")

                # Advance clock to 18:00 and settle
                adv_1800 = client.post("/api/c2c/simulator/advance-clock", json={"delta_minutes": 10})
                _assert(adv_1800.status_code == 200 and adv_1800.json()["current_display"] == "2026-12-31 18:00:00", "Clock 18:00 failed")

                st_id = buy_a_data["settlement_id"]
                settle_a = client.post(f"/api/c2c/settlements/{st_id}/execute", json={"fault_mode": "NONE"})
                _assert(settle_a.status_code == 200 and settle_a.json()["status"] == "SETTLED", f"Settle A failed: {settle_a.text}")
                _assert(settle_a.json()["buyer_available_fen"] == 2500 and settle_a.json()["buyer_frozen_fen"] == 0, "Post-settle buyer cash mismatch")
                _assert(settle_a.json()["seller_available_fen"] == 2500, "Post-settle seller cash mismatch (10 + 15 = 25)")

                # Duplicate settlement rejected
                dup_settle = client.post(f"/api/c2c/settlements/{st_id}/execute", json={"fault_mode": "NONE"})
                _assert(dup_settle.status_code == 409, "Duplicate settlement should return 409")

                # Buyer consumes 12 pp (1200 bp)
                consume_a = client.post(
                    "/api/c2c/lots/LOT-PRO-A/consume",
                    headers={"X-User-Id": "buyer_chen"},
                    json={"amount_units": 1200, "note": "场景A使用12pp"},
                )
                _assert(consume_a.status_code == 200 and consume_a.json()["remaining_available_units"] == 1800, "Consume 12 pp failed")

                # Advance clock to 22:00 -> remaining 18 pp expires automatically
                adv_2200 = client.post(
                    "/api/c2c/simulator/advance-clock",
                    json={"target_time": "2026-12-31T22:00:00+08:00"},
                )
                _assert(adv_2200.status_code == 200, "Clock 22:00 failed")
                pos_a = client.get("/api/c2c/positions", headers={"X-User-Id": "buyer_chen"}).json()["positions"]
                lot_a = next(p for p in pos_a if p["lot_id"] == "LOT-PRO-A")
                _assert(lot_a["consumed_units"] == 1200 and lot_a["expired_units"] == 1800 and lot_a["buyer_available_units"] == 0, "Scenario A expiry mismatch")
                print("[PASS] 4. Scenario A full lifecycle (buy -> 18:00 settle -> 12pp consume -> 22:00 18pp expire + idempotency)")

                # 5. Persistence across server restart (before resetting!)
                srv.stop()
                srv = LiveServer(db_path)
                srv.start()

            with httpx.Client(base_url=srv.base_url, timeout=10.0) as client:
                state_after_restart = client.get("/api/c2c/state", headers={"X-User-Id": "buyer_chen"}).json()
                _assert(state_after_restart["clock"]["display"] == "2026-12-31 22:00:00", "Clock did not persist across restart")
                _assert(state_after_restart["active_user"]["available_fen"] == 2500, "Wallet did not persist across restart")
                _assert(state_after_restart["conservation"]["ok"] is True, "Conservation failed after restart")
                print("[PASS] 5. Persistence across server restart")

                # 6. Scenario C (Shortage: actual 28 pp -> cancel & refund buyer to 40 CNY)
                _assert(client.post("/api/c2c/simulator/reset").status_code == 200, "Reset failed")
                buy_c = client.post(
                    "/api/c2c/orders/ORD-A/buy",
                    headers={"X-User-Id": "buyer_chen"},
                    json={"min_remaining_minutes": 240},
                ).json()
                settle_c = client.post(
                    f"/api/c2c/settlements/{buy_c['settlement_id']}/execute",
                    json={"fault_mode": "SHORTAGE", "actual_deliverable_units": 2800},
                ).json()
                _assert(settle_c["status"] == "FAILED" and settle_c["failure_code"] == "QUOTA_SHORTAGE", f"Scenario C failed: {settle_c}")
                _assert(settle_c["buyer_available_fen"] == 4000 and settle_c["buyer_frozen_fen"] == 0, "Buyer refund != 40 CNY")
                print("[PASS] 6. Scenario C (28 pp shortage -> cancel & buyer restored to 40.00 CNY)")

                # 7. Scenario D (Timeout at 18:01 -> auto cancel & unfreeze)
                _assert(client.post("/api/c2c/simulator/reset").status_code == 200, "Reset failed")
                buy_d = client.post(
                    "/api/c2c/orders/ORD-A/buy",
                    headers={"X-User-Id": "buyer_chen"},
                    json={"min_remaining_minutes": 240},
                ).json()
                adv_1801 = client.post("/api/c2c/simulator/advance-clock", json={"delta_minutes": 11}).json()
                _assert(adv_1801["current_display"] == "2026-12-31 18:01:00", "Clock 18:01 mismatch")
                _assert(len(adv_1801["triggered"]["timed_out_settlements"]) == 1, "Timeout trigger missed")
                st_d = client.get("/api/c2c/state", headers={"X-User-Id": "buyer_chen"}).json()
                _assert(st_d["active_user"]["available_fen"] == 4000 and st_d["active_user"]["frozen_fen"] == 0, "Timeout unfreeze failed")
                print("[PASS] 7. Scenario D (18:01 auto timeout -> cancel & unfreeze buyer to 40.00 CNY)")

                # 8. Scenario E (FIXED 6000 points at 9 CNY -> consume 4200 -> 1800 expires -> seller keeps 9 CNY)
                _assert(client.post("/api/c2c/simulator/reset").status_code == 200, "Reset failed")
                buy_e = client.post(
                    "/api/c2c/orders/ORD-E/buy",
                    headers={"X-User-Id": "buyer_diana"},
                    json={"min_remaining_minutes": 0},
                ).json()
                settle_e = client.post(
                    f"/api/c2c/settlements/{buy_e['settlement_id']}/execute",
                    json={"fault_mode": "NONE"},
                ).json()
                _assert(settle_e["status"] == "SETTLED" and settle_e["seller_available_fen"] == 1900, "Scenario E settle failed")
                cons_e = client.post(
                    "/api/c2c/lots/LOT-FIX-E/consume",
                    headers={"X-User-Id": "buyer_diana"},
                    json={"amount_units": 4200},
                )
                _assert(cons_e.status_code == 200 and cons_e.json()["remaining_available_units"] == 1800, "Scenario E consume failed")
                client.post("/api/c2c/simulator/advance-clock", json={"target_time": "2027-01-01T00:00:00+08:00"})
                pos_e = client.get("/api/c2c/positions", headers={"X-User-Id": "buyer_diana"}).json()["positions"]
                lot_e = next(p for p in pos_e if p["lot_id"] == "LOT-FIX-E")
                _assert(lot_e["consumed_units"] == 4200 and lot_e["expired_units"] == 1800, "Scenario E expiry mismatch")
                alice_state = client.get("/api/c2c/state", headers={"X-User-Id": "seller_alice"}).json()
                _assert(alice_state["active_user"]["available_fen"] == 1900, "Seller did not keep 9 CNY")
                print("[PASS] 8. Scenario E (FIXED 6000 pts @ 9 CNY -> 4200 used, 1800 expired, seller keeps 9 CNY)")

                # 9. Concurrent purchase race (2 buyers hit same order simultaneously -> strictly 1 succeeds)
                _assert(client.post("/api/c2c/simulator/reset").status_code == 200, "Reset failed")
                barrier = threading.Barrier(2)

                def race_buy(user_id: str) -> int:
                    with httpx.Client(base_url=srv.base_url, timeout=10.0) as c:
                        barrier.wait()
                        resp = c.post(
                            "/api/c2c/orders/ORD-A/buy",
                            headers={"X-User-Id": user_id},
                            json={"min_remaining_minutes": 240},
                        )
                        return resp.status_code

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    codes = sorted(pool.map(race_buy, ["buyer_chen", "buyer_diana"]))
                _assert(codes == [200, 409], f"Expected [200, 409] for concurrent race, got {codes}")
                print("[PASS] 9. Concurrent purchase race (strictly 1 x 200, 1 x 409)")

                # 10. Listing, cancel, self-trade, secondary resale, and shared-pool duplicate checks over HTTP
                _assert(client.post("/api/c2c/simulator/reset").status_code == 200, "Reset failed")
                # Seller bob lists LOT-CODE-FREE and then cancels it while OPEN
                list_r = client.post(
                    "/api/c2c/orders",
                    headers={"X-User-Id": "seller_bob"},
                    json={"lot_id": "LOT-CODE-FREE", "ask_price_fen": 1800},
                )
                _assert(list_r.status_code == 201, f"List failed: {list_r.text}")
                new_oid = list_r.json()["order_id"]
                cancel_r = client.post(f"/api/c2c/orders/{new_oid}/cancel", headers={"X-User-Id": "seller_bob"})
                _assert(cancel_r.status_code == 200 and cancel_r.json()["status"] == "CANCELLED", "Cancel failed")

                # Self-trade blocked
                self_r = client.post(
                    "/api/c2c/orders/ORD-A/buy",
                    headers={"X-User-Id": "seller_alice"},
                    json={"min_remaining_minutes": 0},
                )
                _assert(self_r.status_code == 403, f"Self-trade not blocked: {self_r.status_code}")

                # Shared-pool duplicate (Codex on same pool+cycle as ChatGPT) blocked
                pool_r = client.post(
                    "/api/c2c/lots",
                    headers={"X-User-Id": "seller_alice"},
                    json={
                        "plan_id": "PLAN-CODEX100-WEEKLY",
                        "cycle_id": "2026-W53",
                        "quota_expires_at": "2026-12-31T22:00:00+08:00",
                        "initial_units": 2000,
                    },
                )
                _assert(pool_r.status_code == 409, f"Shared pool duplicate not blocked: {pool_r.status_code}")

                final_ledger = client.get("/api/c2c/ledger?scope=all").json()
                _assert(final_ledger["conservation"]["ok"] is True, "Final conservation check failed")
                print("[PASS] 10. List/cancel, self-trade block, Codex shared-pool duplicate block & final conservation")

        finally:
            srv.stop()

    print("\nALL TokenX v0.1 HTTP C2C CHECKS PASSED!")


if __name__ == "__main__":
    run_checks()
