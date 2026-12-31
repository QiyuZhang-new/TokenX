"""Tests for concurrency safety, transactional idempotency, persistence, and ASGI HTTP API."""

from __future__ import annotations

import asyncio
import concurrent.futures
import tempfile
import threading
import unittest
from pathlib import Path

import httpx

from tokenx.c2c.api import create_app
from tokenx.c2c.errors import ConflictError
from tokenx.c2c.service import C2CExchangeService


class TestConcurrencyIdempotencyPersistence(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokenx_conc_")
        self.db_path = Path(self._tmp.name) / "conc.db"
        self.svc = C2CExchangeService(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_concurrent_buy_only_one_succeeds(self) -> None:
        barrier = threading.Barrier(2)

        def attempt(user_id: str) -> str:
            barrier.wait()
            try:
                self.svc.buy_sell_order(actor_user_id=user_id, order_id="ORD-A", min_remaining_minutes=240)
                return "OK"
            except ConflictError as exc:
                return exc.code

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ["buyer_chen", "buyer_diana"]))

        self.assertEqual(results.count("OK"), 1)
        self.assertEqual(len([r for r in results if r != "OK"]), 1)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_idempotency_replay_and_conflict(self) -> None:
        code1, body1, rep1 = self.svc.buy_sell_order(
            actor_user_id="buyer_chen",
            order_id="ORD-A",
            min_remaining_minutes=240,
            idempotency_key="idem-buy-1",
        )
        self.assertEqual(code1, 200)
        self.assertFalse(rep1)

        # Identical replay returns exact same settlement_id without failing on LOCKED order
        code2, body2, rep2 = self.svc.buy_sell_order(
            actor_user_id="buyer_chen",
            order_id="ORD-A",
            min_remaining_minutes=240,
            idempotency_key="idem-buy-1",
        )
        self.assertEqual(code2, 200)
        self.assertTrue(rep2)
        self.assertEqual(body1["settlement_id"], body2["settlement_id"])

        # Same key with different payload raises IDEMPOTENCY_CONFLICT
        with self.assertRaises(ConflictError) as ctx:
            self.svc.buy_sell_order(
                actor_user_id="buyer_chen",
                order_id="ORD-E",
                min_remaining_minutes=0,
                idempotency_key="idem-buy-1",
            )
        self.assertEqual(ctx.exception.code, "IDEMPOTENCY_CONFLICT")

    def test_persistence_across_restart(self) -> None:
        _, buy_res, _ = self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id="ORD-A", min_remaining_minutes=240)
        self.svc.advance_clock(delta_minutes=10)
        self.svc.execute_settlement(settlement_id=buy_res["settlement_id"])
        self.svc.consume_quota(actor_user_id="buyer_chen", lot_id="LOT-PRO-A", amount_units=1200)

        # Re-instantiate service against the SAME SQLite file (simulating full process restart)
        restarted = C2CExchangeService(self.db_path)
        st = restarted.get_system_state(active_user_id="buyer_chen")
        self.assertEqual(st["clock"]["display"], "2026-12-31 18:00:00")
        self.assertEqual(st["active_user"]["available_fen"], 2500)
        self.assertTrue(st["conservation"]["ok"])

        pos = restarted.list_positions("buyer_chen")["positions"]
        lot = next(p for p in pos if p["lot_id"] == "LOT-PRO-A")
        self.assertEqual(lot["buyer_available_units"], 1800)
        self.assertEqual(lot["consumed_units"], 1200)

        ledger = restarted.get_ledger_and_assets(user_id="buyer_chen")
        self.assertGreaterEqual(len(ledger["ledger"]), 4)
        self.assertGreaterEqual(len(ledger["events"]), 4)

    def test_asgi_http_endpoints_and_static_assets(self) -> None:
        app = create_app(db_path=self.db_path)

        async def run_http() -> None:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                r_root = await client.get("/")
                self.assertEqual(r_root.status_code, 200)
                self.assertIn("TokenX", r_root.text)

                r_css = await client.get("/assets/styles.css")
                self.assertEqual(r_css.status_code, 200)

                r_js = await client.get("/assets/app.js")
                self.assertEqual(r_js.status_code, 200)

                r_mkt = await client.get("/api/c2c/market/orders")
                self.assertEqual(r_mkt.status_code, 200)
                self.assertEqual(r_mkt.json()["count"], 5)

                # Standalone valuation simulate endpoint
                r_sim = await client.post(
                    "/api/c2c/valuation/simulate",
                    json={
                        "contract_type": "WEEKLY",
                        "available_units": 3000,
                        "available_minutes": 240,
                        "ask_price_fen": 1500,
                    },
                )
                self.assertEqual(r_sim.status_code, 200)
                self.assertEqual(r_sim.json()["max_bid_fen"], 1775)

        asyncio.run(run_http())


if __name__ == "__main__":
    unittest.main()
