"""Authoritative C2C Token Plan Quota Exchange Service."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Callable

from tokenx.c2c import _tokenx_c2c_core as core
from tokenx.c2c.clock import (
    format_beijing_display,
    format_beijing_iso,
    format_beijing_short,
    format_duration_zh,
    parse_beijing_time,
)
from tokenx.c2c.db import Database
from tokenx.c2c.errors import (
    ConflictError,
    ForbiddenError,
    InvariantViolationError,
    NotFoundError,
    ValidationError,
)
from tokenx.c2c.seed import seed_demo_data
from tokenx.c2c.valuation import (
    MAX_DELIVERY_WAIT_SECONDS,
    evaluate_for_order_at_time,
    format_fen_cny,
    format_quota_units,
    format_unit_price,
)


def _hash_payload(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


class C2CExchangeService:
    """Backend source of truth for TokenX v0.1 C2C Quota Market."""

    def __init__(self, db_path: str | Path) -> None:
        self.db = Database(db_path)
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        with self.db.write_tx() as conn:
            row = conn.execute("SELECT id FROM market_state WHERE id = 1").fetchone()
            if row is None:
                seed_demo_data(conn, reset_count=0)
                self._assert_conservation_in_tx(conn)

    # ------------------------------------------------------------------
    # Internal Transaction Helpers
    # ------------------------------------------------------------------
    def _next_seq(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT seq_counter FROM market_state WHERE id = 1").fetchone()
        next_val = int(row["seq_counter"]) + 1
        conn.execute("UPDATE market_state SET seq_counter = ? WHERE id = 1", (next_val,))
        return next_val

    def _get_now(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT current_time_epoch_s FROM market_state WHERE id = 1").fetchone()
        return int(row["current_time_epoch_s"])

    def _require_user(self, conn: sqlite3.Connection, user_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            raise NotFoundError("USER_NOT_FOUND", f"未找到模拟用户: {user_id}")
        return row

    def _log_event(
        self,
        conn: sqlite3.Connection,
        *,
        event_type: str,
        summary: str,
        sim_time_s: int,
        actor_user_id: str | None = None,
        order_id: str | None = None,
        trade_id: str | None = None,
        settlement_id: str | None = None,
        lot_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO market_events (
                event_type, actor_user_id, order_id, trade_id, settlement_id, lot_id,
                summary, payload_json, sim_time_epoch_s
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_type,
                actor_user_id,
                order_id,
                trade_id,
                settlement_id,
                lot_id,
                summary,
                json.dumps(payload or {}, ensure_ascii=False),
                sim_time_s,
            ),
        )

    def _log_ledger(
        self,
        conn: sqlite3.Connection,
        *,
        entry_type: str,
        action: str,
        user_id: str,
        balance_available_after: int,
        balance_frozen_after: int,
        unit_label: str,
        sim_time_s: int,
        delta_available: int = 0,
        delta_frozen: int = 0,
        delta_consumed: int = 0,
        delta_expired: int = 0,
        counterparty_user_id: str | None = None,
        lot_id: str | None = None,
        order_id: str | None = None,
        trade_id: str | None = None,
        settlement_id: str | None = None,
        note: str = "",
    ) -> None:
        seq = self._next_seq(conn)
        conn.execute(
            """
            INSERT INTO ledger_entries (
                entry_type, action, user_id, counterparty_user_id, lot_id, order_id,
                trade_id, settlement_id, delta_available, delta_frozen, delta_consumed,
                delta_expired, balance_available_after, balance_frozen_after, unit_label,
                note, sim_time_epoch_s, created_seq
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry_type,
                action,
                user_id,
                counterparty_user_id,
                lot_id,
                order_id,
                trade_id,
                settlement_id,
                delta_available,
                delta_frozen,
                delta_consumed,
                delta_expired,
                balance_available_after,
                balance_frozen_after,
                unit_label,
                note,
                sim_time_s,
                seq,
            ),
        )

    def _check_conservation_in_tx(self, conn: sqlite3.Connection) -> dict[str, Any]:
        state = conn.execute("SELECT initial_total_cash_fen FROM market_state WHERE id = 1").fetchone()
        wallets = [
            {
                "user_id": r["user_id"],
                "available_fen": int(r["available_fen"]),
                "frozen_fen": int(r["frozen_fen"]),
            }
            for r in conn.execute("SELECT user_id, available_fen, frozen_fen FROM wallets").fetchall()
        ]
        lots = [
            {
                "lot_id": r["lot_id"],
                "initial_units": int(r["initial_units"]),
                "seller_available_units": int(r["seller_available_units"]),
                "frozen_units": int(r["frozen_units"]),
                "buyer_available_units": int(r["buyer_available_units"]),
                "consumed_units": int(r["consumed_units"]),
                "expired_units": int(r["expired_units"]),
            }
            for r in conn.execute(
                """
                SELECT lot_id, initial_units, seller_available_units, frozen_units,
                       buyer_available_units, consumed_units, expired_units
                FROM quota_lots
                """
            ).fetchall()
        ]
        res = core.verify_conservation(int(state["initial_total_cash_fen"]), wallets, lots)
        res["initial_total_cash_cny"] = format_fen_cny(res["initial_total_cash_fen"])
        res["total_available_cash_cny"] = format_fen_cny(res["total_available_cash_fen"])
        res["total_frozen_cash_cny"] = format_fen_cny(res["total_frozen_cash_fen"])
        res["lots_checked"] = len(lots)
        res["wallets_checked"] = len(wallets)
        return res

    def _assert_conservation_in_tx(self, conn: sqlite3.Connection) -> dict[str, Any]:
        res = self._check_conservation_in_tx(conn)
        if not res["ok"]:
            raise InvariantViolationError("账本守恒校验失败", res["violations"])
        return res

    def _run_idempotent(
        self,
        *,
        operation: str,
        actor_user_id: str,
        idempotency_key: str | None,
        request_payload: dict[str, Any],
        fn: Callable[[sqlite3.Connection], tuple[int, dict[str, Any]]],
    ) -> tuple[int, dict[str, Any], bool]:
        req_hash = _hash_payload(request_payload)
        clean_key = (idempotency_key or "").strip()

        with self.db.write_tx() as conn:
            if clean_key:
                existing = conn.execute(
                    """
                    SELECT request_hash, status_code, response_json
                    FROM idempotency_keys
                    WHERE idempotency_key = ? AND operation = ? AND actor_user_id = ?
                    """,
                    (clean_key, operation, actor_user_id),
                ).fetchone()
                if existing is not None:
                    if existing["request_hash"] != req_hash:
                        raise ConflictError(
                            "IDEMPOTENCY_CONFLICT",
                            "幂等键冲突：相同的 Idempotency-Key 使用了不同的请求参数",
                        )
                    return int(existing["status_code"]), json.loads(existing["response_json"]), True

            status_code, body = fn(conn)
            conservation = self._assert_conservation_in_tx(conn)
            body = dict(body)
            body.setdefault("conservation", conservation)

            if clean_key:
                now_s = self._get_now(conn)
                conn.execute(
                    """
                    INSERT INTO idempotency_keys (
                        idempotency_key, operation, actor_user_id, request_hash,
                        status_code, response_json, created_at_epoch_s
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_key,
                        operation,
                        actor_user_id,
                        req_hash,
                        status_code,
                        json.dumps(body, ensure_ascii=False),
                        now_s,
                    ),
                )
            return status_code, body, False

    def _cancel_settlement_in_tx(
        self,
        conn: sqlite3.Connection,
        settlement: sqlite3.Row,
        *,
        now_s: int,
        final_status: str,
        failure_code: str,
        failure_reason: str,
        checks: list[dict[str, Any]],
        actual_deliverable_units: int,
        actual_cycle_id: str,
        actual_rule_version: str,
        actor_user_id: str | None = None,
    ) -> None:
        price_fen = int(settlement["price_fen"])
        buyer_id = settlement["buyer_user_id"]
        seller_id = settlement["seller_user_id"]
        lot_id = settlement["lot_id"]
        order_id = settlement["order_id"]
        trade_id = settlement["trade_id"]
        settlement_id = settlement["settlement_id"]

        # 1. Unfreeze buyer cash
        buyer_wallet = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (buyer_id,)).fetchone()
        new_buyer_avail = int(buyer_wallet["available_fen"]) + price_fen
        new_buyer_frozen = int(buyer_wallet["frozen_fen"]) - price_fen
        conn.execute(
            "UPDATE wallets SET available_fen = ?, frozen_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
            (new_buyer_avail, new_buyer_frozen, now_s, buyer_id),
        )
        self._log_ledger(
            conn,
            entry_type="CASH",
            action=f"UNFREEZE_{final_status}",
            user_id=buyer_id,
            counterparty_user_id=seller_id,
            lot_id=lot_id,
            order_id=order_id,
            trade_id=trade_id,
            settlement_id=settlement_id,
            delta_available=price_fen,
            delta_frozen=-price_fen,
            balance_available_after=new_buyer_avail,
            balance_frozen_after=new_buyer_frozen,
            unit_label="分",
            note=f"交割取消解冻资金 {format_fen_cny(price_fen)} 元（{failure_code}）",
            sim_time_s=now_s,
        )

        # 2. Unfreeze seller's remaining frozen quota back to seller_available_units
        lot = conn.execute(
            """
            SELECT l.*, p.unit_label
            FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
            WHERE l.lot_id = ?
            """,
            (lot_id,),
        ).fetchone()
        frozen_units = int(lot["frozen_units"])
        new_seller_avail = int(lot["seller_available_units"]) + frozen_units
        conn.execute(
            """
            UPDATE quota_lots
            SET seller_available_units = ?, frozen_units = 0, updated_at_epoch_s = ?
            WHERE lot_id = ?
            """,
            (new_seller_avail, now_s, lot_id),
        )
        self._log_ledger(
            conn,
            entry_type="QUOTA",
            action=f"UNFREEZE_{final_status}",
            user_id=seller_id,
            counterparty_user_id=buyer_id,
            lot_id=lot_id,
            order_id=order_id,
            trade_id=trade_id,
            settlement_id=settlement_id,
            delta_available=frozen_units,
            delta_frozen=-frozen_units,
            balance_available_after=new_seller_avail,
            balance_frozen_after=0,
            unit_label=lot["unit_label"],
            note=f"交割取消解冻卖方额度 {format_quota_units(lot['contract_type'], frozen_units)}（{failure_code}）",
            sim_time_s=now_s,
        )

        # 3. Update settlement, trade, and sell_order states
        conn.execute(
            """
            UPDATE settlements
            SET status = ?, actual_deliverable_units = ?, actual_cycle_id = ?, actual_rule_version = ?,
                verification_json = ?, failure_code = ?, failure_reason = ?, executed_at_s = ?, updated_at_s = ?
            WHERE settlement_id = ?
            """,
            (
                final_status,
                actual_deliverable_units,
                actual_cycle_id,
                actual_rule_version,
                json.dumps(checks, ensure_ascii=False),
                failure_code,
                failure_reason,
                now_s,
                now_s,
                settlement_id,
            ),
        )
        conn.execute(
            """
            UPDATE trades
            SET status = ?, failure_code = ?, failure_reason = ?, updated_at_s = ?
            WHERE trade_id = ?
            """,
            (final_status, failure_code, failure_reason, now_s, trade_id),
        )
        conn.execute(
            """
            UPDATE sell_orders
            SET status = 'FAILED', cancel_reason = ?, closed_at_s = ?, updated_at_s = ?
            WHERE order_id = ?
            """,
            (failure_code, now_s, now_s, order_id),
        )

        self._log_event(
            conn,
            event_type="SETTLEMENT_TIMEOUT" if final_status == "TIMEOUT" else "SETTLEMENT_FAILED",
            actor_user_id=actor_user_id,
            order_id=order_id,
            trade_id=trade_id,
            settlement_id=settlement_id,
            lot_id=lot_id,
            summary=f"交割单 {settlement_id} 未通过核验（{failure_code}）：{failure_reason}",
            payload={
                "failure_code": failure_code,
                "buyer_refunded_fen": price_fen,
                "seller_unfrozen_units": frozen_units,
                "checks": checks,
            },
            sim_time_s=now_s,
        )

    def _process_clock_triggers_in_tx(self, conn: sqlite3.Connection, now_s: int) -> dict[str, list[dict[str, Any]]]:
        triggered: dict[str, list[dict[str, Any]]] = {
            "timed_out_settlements": [],
            "expired_orders": [],
            "expired_lots": [],
        }

        # 1. Auto-timeout pending settlements where now > D or quota expired (now >= E)
        pending_settlements = conn.execute(
            """
            SELECT * FROM settlements
            WHERE status = 'PENDING'
              AND (delivery_deadline_at_s < ? OR expected_quota_expires_at_s <= ?)
            ORDER BY delivery_deadline_at_s ASC, settlement_id ASC
            """,
            (now_s, now_s),
        ).fetchall()

        for st in pending_settlements:
            lot = conn.execute("SELECT * FROM quota_lots WHERE lot_id = ?", (st["lot_id"],)).fetchone()
            check_res = core.verify_settlement(
                {
                    "now_s": now_s,
                    "delivery_deadline_at_s": int(st["delivery_deadline_at_s"]),
                    "expected_original_units": int(st["expected_original_units"]),
                    "actual_original_units": int(lot["initial_units"]),
                    "expected_quantity_units": int(st["expected_quantity_units"]),
                    "actual_deliverable_units": int(lot["frozen_units"]),
                    "expected_plan_tier": st["expected_plan_tier"],
                    "actual_plan_tier": lot["plan_tier"],
                    "expected_shared_pool_key": st["expected_shared_pool_key"],
                    "actual_shared_pool_key": lot["shared_pool_key"],
                    "expected_cycle_id": st["expected_cycle_id"],
                    "actual_cycle_id": lot["cycle_id"],
                    "expected_rule_version": st["expected_rule_version"],
                    "actual_rule_version": lot["rule_version"],
                    "expected_quota_expires_at_s": int(st["expected_quota_expires_at_s"]),
                    "actual_quota_expires_at_s": int(lot["quota_expires_at_s"]),
                }
            )
            fail_code = check_res["failure_code"] or "DELIVERY_TIMEOUT"
            fail_reason = check_res["failure_reason"] or "交割超时自动取消并解除冻结"
            final_status = "TIMEOUT" if fail_code == "DELIVERY_TIMEOUT" else "FAILED"
            self._cancel_settlement_in_tx(
                conn,
                st,
                now_s=now_s,
                final_status=final_status,
                failure_code=fail_code,
                failure_reason=fail_reason,
                checks=check_res["checks"],
                actual_deliverable_units=int(lot["frozen_units"]),
                actual_cycle_id=lot["cycle_id"],
                actual_rule_version=lot["rule_version"],
                actor_user_id="system",
            )
            triggered["timed_out_settlements"].append(
                {
                    "settlement_id": st["settlement_id"],
                    "trade_id": st["trade_id"],
                    "order_id": st["order_id"],
                    "failure_code": fail_code,
                    "buyer_user_id": st["buyer_user_id"],
                    "refunded_fen": int(st["price_fen"]),
                }
            )

        # 2. Auto-expire OPEN sell orders whose L <= now or E <= now
        expiring_orders = conn.execute(
            """
            SELECT * FROM sell_orders
            WHERE status = 'OPEN' AND (listing_expires_at_s <= ? OR quota_expires_at_s <= ?)
            ORDER BY order_id ASC
            """,
            (now_s, now_s),
        ).fetchall()
        for ord_row in expiring_orders:
            reason = "QUOTA_EXPIRED" if int(ord_row["quota_expires_at_s"]) <= now_s else "LISTING_EXPIRED"
            conn.execute(
                """
                UPDATE sell_orders
                SET status = 'EXPIRED', cancel_reason = ?, closed_at_s = ?, updated_at_s = ?
                WHERE order_id = ?
                """,
                (reason, now_s, now_s, ord_row["order_id"]),
            )
            self._log_event(
                conn,
                event_type="ORDER_EXPIRED",
                actor_user_id="system",
                order_id=ord_row["order_id"],
                lot_id=ord_row["lot_id"],
                summary=f"卖单 {ord_row['order_id']} 已自动过期失效（{reason}）",
                payload={"reason": reason},
                sim_time_s=now_s,
            )
            triggered["expired_orders"].append({"order_id": ord_row["order_id"], "reason": reason})

        # 3. Auto-expire QuotaLots where E <= now and remaining available units > 0
        expiring_lots = conn.execute(
            """
            SELECT l.*, p.unit_label, p.name AS plan_name
            FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
            WHERE l.quota_expires_at_s <= ?
              AND (l.seller_available_units > 0 OR l.buyer_available_units > 0)
            ORDER BY l.lot_id ASC
            """,
            (now_s,),
        ).fetchall()

        for lot in expiring_lots:
            s_avail = int(lot["seller_available_units"])
            b_avail = int(lot["buyer_available_units"])
            add_exp = s_avail + b_avail
            new_exp = int(lot["expired_units"]) + add_exp

            conn.execute(
                """
                UPDATE quota_lots
                SET seller_available_units = 0, buyer_available_units = 0,
                    expired_units = ?, updated_at_epoch_s = ?
                WHERE lot_id = ?
                """,
                (new_exp, now_s, lot["lot_id"]),
            )
            if s_avail > 0:
                self._log_ledger(
                    conn,
                    entry_type="QUOTA",
                    action="QUOTA_EXPIRED",
                    user_id=lot["seller_user_id"],
                    lot_id=lot["lot_id"],
                    delta_available=-s_avail,
                    delta_expired=s_avail,
                    balance_available_after=0,
                    balance_frozen_after=int(lot["frozen_units"]),
                    unit_label=lot["unit_label"],
                    note=f"卖方未售剩余额度到期失效：{format_quota_units(lot['contract_type'], s_avail)}",
                    sim_time_s=now_s,
                )
            if b_avail > 0 and lot["buyer_user_id"]:
                self._log_ledger(
                    conn,
                    entry_type="QUOTA",
                    action="QUOTA_EXPIRED",
                    user_id=lot["buyer_user_id"],
                    lot_id=lot["lot_id"],
                    delta_available=-b_avail,
                    delta_expired=b_avail,
                    balance_available_after=0,
                    balance_frozen_after=0,
                    unit_label=lot["unit_label"],
                    note=f"买方未使用剩余额度到期失效：{format_quota_units(lot['contract_type'], b_avail)}",
                    sim_time_s=now_s,
                )
            self._log_event(
                conn,
                event_type="QUOTA_EXPIRED",
                actor_user_id="system",
                lot_id=lot["lot_id"],
                summary=(
                    f"批次 {lot['lot_id']}（{lot['plan_name']}）到达原到期时间，"
                    f"剩余 {format_quota_units(lot['contract_type'], add_exp)} 自动失效"
                ),
                payload={
                    "seller_expired_units": s_avail,
                    "buyer_expired_units": b_avail,
                    "total_expired_units": new_exp,
                },
                sim_time_s=now_s,
            )
            triggered["expired_lots"].append(
                {
                    "lot_id": lot["lot_id"],
                    "seller_expired_units": s_avail,
                    "buyer_expired_units": b_avail,
                }
            )

        return triggered

    # ------------------------------------------------------------------
    # Read / Query Endpoints
    # ------------------------------------------------------------------
    def get_system_state(self, active_user_id: str | None = None) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            state = conn.execute("SELECT * FROM market_state WHERE id = 1").fetchone()
            now_s = int(state["current_time_epoch_s"])

            users_rows = conn.execute(
                """
                SELECT u.*, w.initial_fen, w.available_fen, w.frozen_fen
                FROM users u JOIN wallets w ON w.user_id = u.user_id
                ORDER BY CASE u.role WHEN 'BUYER' THEN 0 WHEN 'SELLER' THEN 1 ELSE 2 END, u.user_id
                """
            ).fetchall()
            users = [
                {
                    "user_id": r["user_id"],
                    "display_name": r["display_name"],
                    "role": r["role"],
                    "bio": r["bio"],
                    "initial_fen": int(r["initial_fen"]),
                    "available_fen": int(r["available_fen"]),
                    "frozen_fen": int(r["frozen_fen"]),
                    "available_cny": format_fen_cny(int(r["available_fen"])),
                    "frozen_cny": format_fen_cny(int(r["frozen_fen"])),
                }
                for r in users_rows
            ]

            plans = [dict(r) for r in conn.execute("SELECT * FROM token_plans ORDER BY contract_type DESC, plan_id").fetchall()]
            open_count = int(conn.execute("SELECT COUNT(*) FROM sell_orders WHERE status = 'OPEN'").fetchone()[0])
            pending_count = int(conn.execute("SELECT COUNT(*) FROM settlements WHERE status = 'PENDING'").fetchone()[0])
            settled_count = int(conn.execute("SELECT COUNT(*) FROM settlements WHERE status = 'SETTLED'").fetchone()[0])
            conservation = self._check_conservation_in_tx(conn)

            current_user = None
            if active_user_id:
                current_user = next((u for u in users if u["user_id"] == active_user_id), None)
            if current_user is None and users:
                current_user = next((u for u in users if u["user_id"] == "buyer_chen"), users[0])

            return {
                "clock": {
                    "epoch_s": now_s,
                    "iso": format_beijing_iso(now_s),
                    "display": format_beijing_display(now_s),
                    "timezone": state["timezone"],
                },
                "env_label": state["env_label"],
                "reset_count": int(state["reset_count"]),
                "max_delivery_wait_seconds": MAX_DELIVERY_WAIT_SECONDS,
                "active_user": current_user,
                "users": users,
                "plans": plans,
                "stats": {
                    "open_orders": open_count,
                    "pending_settlements": pending_count,
                    "settled_trades": settled_count,
                },
                "conservation": conservation,
            }

    def list_market_orders(
        self,
        *,
        contract_type: str | None = None,
        plan_id: str | None = None,
        sort_by: str = "priority",
        min_remaining_minutes: int = 0,
        valuation_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            now_s = self._get_now(conn)
            sql = """
                SELECT o.*,
                       p.name AS plan_name, p.vendor_label, p.plan_tier, p.shared_pool_key,
                       p.model_scope, p.cycle_total_units, p.unit_label, p.token_equiv_per_unit,
                       l.cycle_id, l.rule_version, l.initial_units,
                       u.display_name AS seller_name
                FROM sell_orders o
                JOIN token_plans p ON p.plan_id = o.plan_id
                JOIN quota_lots l ON l.lot_id = o.lot_id
                JOIN users u ON u.user_id = o.seller_user_id
                WHERE o.status = 'OPEN'
            """
            params: list[Any] = []
            if contract_type and contract_type.upper() in ("WEEKLY", "FIXED"):
                sql += " AND o.contract_type = ?"
                params.append(contract_type.upper())
            if plan_id:
                sql += " AND o.plan_id = ?"
                params.append(plan_id)

            rows = conn.execute(sql, params).fetchall()

            # Rank open sell orders via C++20 price-time priority engine
            book_input = [
                {
                    "order_id": r["order_id"],
                    "plan_id": r["plan_id"],
                    "contract_type": r["contract_type"],
                    "quantity_units": int(r["quantity_units"]),
                    "quota_expires_at_s": int(r["quota_expires_at_s"]),
                    "ask_price_fen": int(r["ask_price_fen"]),
                    "created_at_ms": int(r["created_at_ms"]),
                }
                for r in rows
            ]
            ranked = core.rank_sell_orders(book_input) if book_input else []
            rank_meta = {item["order_id"]: item for item in ranked}
            order_index = {item["order_id"]: idx for idx, item in enumerate(ranked)}

            items: list[dict[str, Any]] = []
            for r in rows:
                oid = r["order_id"]
                ctype = r["contract_type"]
                qty = int(r["quantity_units"])
                ask_fen = int(r["ask_price_fen"])
                q_exp = int(r["quota_expires_at_s"])
                l_exp = int(r["listing_expires_at_s"])

                val_params = None
                if valuation_params:
                    val_params = valuation_params.get(ctype.lower(), valuation_params)

                val = evaluate_for_order_at_time(
                    contract_type=ctype,
                    quantity_units=qty,
                    ask_price_fen=ask_fen,
                    now_s=now_s,
                    quota_expires_at_s=q_exp,
                    min_remaining_minutes=min_remaining_minutes,
                    token_equiv_per_unit=int(r["token_equiv_per_unit"]),
                    params=val_params,
                    include_curve=False,
                )
                unit_price = format_unit_price(ctype, ask_fen, qty)
                remaining_s = max(0, q_exp - now_s)
                listing_remaining_s = max(0, l_exp - now_s)
                meta = rank_meta[oid]

                items.append(
                    {
                        "order_id": oid,
                        "lot_id": r["lot_id"],
                        "seller_user_id": r["seller_user_id"],
                        "seller_name": r["seller_name"],
                        "plan_id": r["plan_id"],
                        "plan_name": r["plan_name"],
                        "vendor_label": r["vendor_label"],
                        "contract_type": ctype,
                        "plan_tier": r["plan_tier"],
                        "shared_pool_key": r["shared_pool_key"],
                        "model_scope": r["model_scope"],
                        "cycle_id": r["cycle_id"],
                        "rule_version": r["rule_version"],
                        "cycle_total_units": int(r["cycle_total_units"]),
                        "unit_label": r["unit_label"],
                        "quantity_units": qty,
                        "quantity_display": format_quota_units(ctype, qty),
                        "token_equiv_reference": qty * int(r["token_equiv_per_unit"]),
                        "ask_price_fen": ask_fen,
                        "ask_price_cny": format_fen_cny(ask_fen),
                        "unit_price_cny": unit_price["value_cny"],
                        "unit_price_display": unit_price["display"],
                        "listing_expires_at_s": l_exp,
                        "listing_expires_display": format_beijing_display(l_exp),
                        "listing_expires_short": format_beijing_short(l_exp),
                        "listing_remaining_s": listing_remaining_s,
                        "quota_expires_at_s": q_exp,
                        "quota_expires_display": format_beijing_display(q_exp),
                        "quota_expires_short": format_beijing_short(q_exp),
                        "remaining_s": remaining_s,
                        "remaining_display": format_duration_zh(remaining_s),
                        "created_at_ms": int(r["created_at_ms"]),
                        "created_display": format_beijing_short(int(r["created_at_ms"]) // 1000),
                        "scenario_tag": r["scenario_tag"],
                        "spec_key": meta["spec_key"],
                        "spec_rank": meta["spec_rank"],
                        "priority_index": order_index[oid],
                        "valuation": val,
                    }
                )

            if sort_by == "price_asc":
                items.sort(key=lambda x: (x["ask_price_fen"], x["created_at_ms"], x["order_id"]))
            elif sort_by == "profit_desc":
                items.sort(key=lambda x: (-x["valuation"]["expected_profit_fen"], x["ask_price_fen"], x["order_id"]))
            elif sort_by == "expiry_asc":
                items.sort(key=lambda x: (x["quota_expires_at_s"], x["ask_price_fen"], x["order_id"]))
            else:
                items.sort(key=lambda x: x["priority_index"])

            return {
                "clock_epoch_s": now_s,
                "clock_display": format_beijing_display(now_s),
                "count": len(items),
                "orders": items,
            }

    def evaluate_order(
        self,
        order_id: str,
        *,
        min_remaining_minutes: int = 0,
        valuation_params: dict[str, Any] | None = None,
        curve_step_minutes: int = 15,
    ) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            now_s = self._get_now(conn)
            r = conn.execute(
                """
                SELECT o.*,
                       p.name AS plan_name, p.vendor_label, p.plan_tier, p.shared_pool_key,
                       p.model_scope, p.cycle_total_units, p.unit_label, p.token_equiv_per_unit,
                       l.cycle_id, l.rule_version, l.initial_units,
                       u.display_name AS seller_name
                FROM sell_orders o
                JOIN token_plans p ON p.plan_id = o.plan_id
                JOIN quota_lots l ON l.lot_id = o.lot_id
                JOIN users u ON u.user_id = o.seller_user_id
                WHERE o.order_id = ?
                """,
                (order_id,),
            ).fetchone()
            if r is None:
                raise NotFoundError("ORDER_NOT_FOUND", f"未找到卖单: {order_id}")

            val = evaluate_for_order_at_time(
                contract_type=r["contract_type"],
                quantity_units=int(r["quantity_units"]),
                ask_price_fen=int(r["ask_price_fen"]),
                now_s=now_s,
                quota_expires_at_s=int(r["quota_expires_at_s"]),
                min_remaining_minutes=min_remaining_minutes,
                token_equiv_per_unit=int(r["token_equiv_per_unit"]),
                params=valuation_params,
                include_curve=True,
                curve_step_minutes=curve_step_minutes,
            )

            d_epoch = int(val["deadline"]["delivery_deadline_at_s"])
            return {
                "order_id": r["order_id"],
                "lot_id": r["lot_id"],
                "status": r["status"],
                "seller_user_id": r["seller_user_id"],
                "seller_name": r["seller_name"],
                "plan_id": r["plan_id"],
                "plan_name": r["plan_name"],
                "contract_type": r["contract_type"],
                "plan_tier": r["plan_tier"],
                "shared_pool_key": r["shared_pool_key"],
                "model_scope": r["model_scope"],
                "cycle_id": r["cycle_id"],
                "rule_version": r["rule_version"],
                "quantity_units": int(r["quantity_units"]),
                "quantity_display": format_quota_units(r["contract_type"], int(r["quantity_units"])),
                "ask_price_fen": int(r["ask_price_fen"]),
                "ask_price_cny": format_fen_cny(int(r["ask_price_fen"])),
                "unit_price": format_unit_price(r["contract_type"], int(r["ask_price_fen"]), int(r["quantity_units"])),
                "times": {
                    "now_s": now_s,
                    "now_display": format_beijing_display(now_s),
                    "listing_expires_at_s": int(r["listing_expires_at_s"]),
                    "listing_expires_display": format_beijing_display(int(r["listing_expires_at_s"])),
                    "delivery_deadline_at_s": d_epoch,
                    "delivery_deadline_display": format_beijing_display(d_epoch) if d_epoch > 0 else "-",
                    "quota_expires_at_s": int(r["quota_expires_at_s"]),
                    "quota_expires_display": format_beijing_display(int(r["quota_expires_at_s"])),
                    "min_remaining_minutes": int(min_remaining_minutes),
                    "effective_remaining_minutes": val["effective_remaining_minutes"],
                    "effective_remaining_display": format_duration_zh(val["effective_remaining_seconds"]),
                },
                "valuation": val,
            }

    def list_positions(self, user_id: str) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            self._require_user(conn, user_id)
            now_s = self._get_now(conn)
            rows = conn.execute(
                """
                SELECT l.*, p.name AS plan_name, p.vendor_label, p.unit_label,
                       p.cycle_total_units, p.token_equiv_per_unit,
                       su.display_name AS seller_name,
                       bu.display_name AS buyer_name,
                       ao.order_id AS active_order_id,
                       ao.status AS active_order_status,
                       ao.ask_price_fen AS active_ask_price_fen,
                       ao.listing_expires_at_s AS active_listing_expires_at_s
                FROM quota_lots l
                JOIN token_plans p ON p.plan_id = l.plan_id
                JOIN users su ON su.user_id = l.seller_user_id
                LEFT JOIN users bu ON bu.user_id = l.buyer_user_id
                LEFT JOIN sell_orders ao ON ao.lot_id = l.lot_id AND ao.status IN ('OPEN', 'LOCKED')
                WHERE l.seller_user_id = ? OR l.buyer_user_id = ?
                ORDER BY l.quota_expires_at_s ASC, l.lot_id ASC
                """,
                (user_id, user_id),
            ).fetchall()

            positions = []
            for r in rows:
                ctype = r["contract_type"]
                is_seller = r["seller_user_id"] == user_id
                is_buyer = r["buyer_user_id"] == user_id
                q_exp = int(r["quota_expires_at_s"])
                expired = now_s >= q_exp
                s_avail = int(r["seller_available_units"])
                frozen = int(r["frozen_units"])
                b_avail = int(r["buyer_available_units"])
                consumed = int(r["consumed_units"])
                exp_units = int(r["expired_units"])

                can_list = is_seller and s_avail > 0 and frozen == 0 and r["active_order_id"] is None and not expired
                if is_buyer:
                    consumable_units = 0 if expired else b_avail
                elif is_seller and r["active_order_id"] is None:
                    consumable_units = 0 if expired else s_avail
                else:
                    consumable_units = 0

                positions.append(
                    {
                        "lot_id": r["lot_id"],
                        "plan_id": r["plan_id"],
                        "plan_name": r["plan_name"],
                        "vendor_label": r["vendor_label"],
                        "contract_type": ctype,
                        "plan_tier": r["plan_tier"],
                        "shared_pool_key": r["shared_pool_key"],
                        "model_scope": r["model_scope"],
                        "cycle_id": r["cycle_id"],
                        "rule_version": r["rule_version"],
                        "unit_label": r["unit_label"],
                        "holding_role": "PURCHASED" if is_buyer else "PRIMARY_SELLER",
                        "seller_user_id": r["seller_user_id"],
                        "seller_name": r["seller_name"],
                        "buyer_user_id": r["buyer_user_id"],
                        "buyer_name": r["buyer_name"],
                        "initial_units": int(r["initial_units"]),
                        "initial_display": format_quota_units(ctype, int(r["initial_units"])),
                        "seller_available_units": s_avail,
                        "seller_available_display": format_quota_units(ctype, s_avail),
                        "frozen_units": frozen,
                        "frozen_display": format_quota_units(ctype, frozen),
                        "buyer_available_units": b_avail,
                        "buyer_available_display": format_quota_units(ctype, b_avail),
                        "consumed_units": consumed,
                        "consumed_display": format_quota_units(ctype, consumed),
                        "expired_units": exp_units,
                        "expired_display": format_quota_units(ctype, exp_units),
                        "quota_expires_at_s": q_exp,
                        "quota_expires_display": format_beijing_display(q_exp),
                        "remaining_s": max(0, q_exp - now_s),
                        "remaining_display": format_duration_zh(max(0, q_exp - now_s)),
                        "is_expired": expired,
                        "active_order_id": r["active_order_id"],
                        "active_order_status": r["active_order_status"],
                        "active_ask_price_cny": (
                            format_fen_cny(int(r["active_ask_price_fen"])) if r["active_ask_price_fen"] else None
                        ),
                        "can_list": can_list,
                        "resale_blocked_reason": "第一版暂不支持二次转售" if is_buyer else "",
                        "can_consume": consumable_units > 0,
                        "consumable_units": consumable_units,
                        "consumable_display": format_quota_units(ctype, consumable_units),
                    }
                )

            return {"user_id": user_id, "clock_epoch_s": now_s, "positions": positions}

    def list_orders_center(self, user_id: str | None = None) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            now_s = self._get_now(conn)

            def enrich_order(r: sqlite3.Row) -> dict[str, Any]:
                ctype = r["contract_type"]
                return {
                    "order_id": r["order_id"],
                    "lot_id": r["lot_id"],
                    "seller_user_id": r["seller_user_id"],
                    "seller_name": r["seller_name"],
                    "plan_id": r["plan_id"],
                    "plan_name": r["plan_name"],
                    "contract_type": ctype,
                    "quantity_units": int(r["quantity_units"]),
                    "quantity_display": format_quota_units(ctype, int(r["quantity_units"])),
                    "ask_price_fen": int(r["ask_price_fen"]),
                    "ask_price_cny": format_fen_cny(int(r["ask_price_fen"])),
                    "listing_expires_at_s": int(r["listing_expires_at_s"]),
                    "listing_expires_display": format_beijing_display(int(r["listing_expires_at_s"])),
                    "quota_expires_at_s": int(r["quota_expires_at_s"]),
                    "quota_expires_display": format_beijing_display(int(r["quota_expires_at_s"])),
                    "status": r["status"],
                    "cancel_reason": r["cancel_reason"],
                    "scenario_tag": r["scenario_tag"],
                    "created_display": format_beijing_display(int(r["created_at_ms"]) // 1000),
                    "can_cancel": r["status"] == "OPEN" and (user_id is None or r["seller_user_id"] == user_id),
                }

            def enrich_trade_settlement(r: sqlite3.Row) -> dict[str, Any]:
                ctype = r["contract_type"]
                d_s = int(r["delivery_deadline_at_s"])
                e_s = int(r["quota_expires_at_s"])
                return {
                    "trade_id": r["trade_id"],
                    "settlement_id": r["settlement_id"],
                    "order_id": r["order_id"],
                    "lot_id": r["lot_id"],
                    "plan_name": r["plan_name"],
                    "contract_type": ctype,
                    "seller_user_id": r["seller_user_id"],
                    "seller_name": r["seller_name"],
                    "buyer_user_id": r["buyer_user_id"],
                    "buyer_name": r["buyer_name"],
                    "quantity_units": int(r["quantity_units"]),
                    "quantity_display": format_quota_units(ctype, int(r["quantity_units"])),
                    "price_fen": int(r["price_fen"]),
                    "price_cny": format_fen_cny(int(r["price_fen"])),
                    "min_remaining_minutes": int(r["min_remaining_s"]) // 60,
                    "accepted_at_s": int(r["accepted_at_s"]),
                    "accepted_display": format_beijing_display(int(r["accepted_at_s"])),
                    "delivery_deadline_at_s": d_s,
                    "delivery_deadline_display": format_beijing_display(d_s),
                    "deadline_remaining_s": max(0, d_s - now_s),
                    "deadline_remaining_display": format_duration_zh(max(0, d_s - now_s)),
                    "quota_expires_at_s": e_s,
                    "quota_expires_display": format_beijing_display(e_s),
                    "expected_plan_tier": r["expected_plan_tier"],
                    "expected_shared_pool_key": r["expected_shared_pool_key"],
                    "expected_cycle_id": r["expected_cycle_id"],
                    "expected_rule_version": r["expected_rule_version"],
                    "trade_status": r["trade_status"],
                    "settlement_status": r["settlement_status"],
                    "failure_code": r["failure_code"],
                    "failure_reason": r["failure_reason"],
                    "verification_checks": json.loads(r["verification_json"] or "[]"),
                    "executed_display": format_beijing_display(r["executed_at_s"]),
                }

            all_orders_rows = conn.execute(
                """
                SELECT o.*, p.name AS plan_name, u.display_name AS seller_name
                FROM sell_orders o
                JOIN token_plans p ON p.plan_id = o.plan_id
                JOIN users u ON u.user_id = o.seller_user_id
                ORDER BY o.updated_at_s DESC, o.created_at_ms DESC
                """
            ).fetchall()
            all_orders = [enrich_order(r) for r in all_orders_rows]

            all_trades_rows = conn.execute(
                """
                SELECT t.trade_id, t.order_id, t.lot_id, t.seller_user_id, t.buyer_user_id,
                       t.contract_type, t.quantity_units, t.price_fen, t.min_remaining_s,
                       t.accepted_at_s, t.delivery_deadline_at_s, t.quota_expires_at_s,
                       t.status AS trade_status,
                       s.settlement_id, s.status AS settlement_status,
                       s.expected_plan_tier, s.expected_shared_pool_key,
                       s.expected_cycle_id, s.expected_rule_version,
                       s.verification_json, s.failure_code, s.failure_reason, s.executed_at_s,
                       p.name AS plan_name,
                       su.display_name AS seller_name,
                       bu.display_name AS buyer_name
                FROM trades t
                JOIN settlements s ON s.trade_id = t.trade_id
                JOIN quota_lots l ON l.lot_id = t.lot_id
                JOIN token_plans p ON p.plan_id = l.plan_id
                JOIN users su ON su.user_id = t.seller_user_id
                JOIN users bu ON bu.user_id = t.buyer_user_id
                ORDER BY t.updated_at_s DESC, t.accepted_at_s DESC
                """
            ).fetchall()
            all_trades = [enrich_trade_settlement(r) for r in all_trades_rows]

            my_sell_orders = [o for o in all_orders if user_id is None or o["seller_user_id"] == user_id]
            my_buy_orders = [t for t in all_trades if user_id is None or t["buyer_user_id"] == user_id]
            pending_settlements = [
                t
                for t in all_trades
                if t["settlement_status"] == "PENDING"
                and (user_id is None or t["buyer_user_id"] == user_id or t["seller_user_id"] == user_id)
            ]
            all_pending_settlements = [t for t in all_trades if t["settlement_status"] == "PENDING"]
            settled_trades = [
                t
                for t in all_trades
                if t["settlement_status"] == "SETTLED"
                and (user_id is None or t["buyer_user_id"] == user_id or t["seller_user_id"] == user_id)
            ]
            cancelled_failed_orders = [
                o
                for o in all_orders
                if o["status"] in ("CANCELLED", "EXPIRED", "FAILED")
                and (user_id is None or o["seller_user_id"] == user_id)
            ]
            cancelled_failed_trades = [
                t
                for t in all_trades
                if t["settlement_status"] in ("FAILED", "TIMEOUT")
                and (user_id is None or t["buyer_user_id"] == user_id or t["seller_user_id"] == user_id)
            ]

            return {
                "clock_epoch_s": now_s,
                "my_sell_orders": my_sell_orders,
                "my_buy_orders": my_buy_orders,
                "pending_settlements": pending_settlements,
                "all_pending_settlements": all_pending_settlements,
                "settled_trades": settled_trades,
                "cancelled_failed_orders": cancelled_failed_orders,
                "cancelled_failed_trades": cancelled_failed_trades,
                "all_trades": all_trades,
            }

    def get_ledger_and_assets(
        self,
        *,
        user_id: str | None = None,
        entry_type: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            where = []
            params: list[Any] = []
            if user_id:
                self._require_user(conn, user_id)
                where.append("le.user_id = ?")
                params.append(user_id)
            if entry_type and entry_type.upper() in ("CASH", "QUOTA"):
                where.append("le.entry_type = ?")
                params.append(entry_type.upper())

            where_sql = ("WHERE " + " AND ".join(where)) if where else ""
            ledger_rows = conn.execute(
                f"""
                SELECT le.*, u.display_name AS user_name
                FROM ledger_entries le
                JOIN users u ON u.user_id = le.user_id
                {where_sql}
                ORDER BY le.entry_id DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()

            ledger = [
                {
                    "entry_id": int(r["entry_id"]),
                    "entry_type": r["entry_type"],
                    "action": r["action"],
                    "user_id": r["user_id"],
                    "user_name": r["user_name"],
                    "counterparty_user_id": r["counterparty_user_id"],
                    "lot_id": r["lot_id"],
                    "order_id": r["order_id"],
                    "trade_id": r["trade_id"],
                    "settlement_id": r["settlement_id"],
                    "delta_available": int(r["delta_available"]),
                    "delta_frozen": int(r["delta_frozen"]),
                    "delta_consumed": int(r["delta_consumed"]),
                    "delta_expired": int(r["delta_expired"]),
                    "balance_available_after": int(r["balance_available_after"]),
                    "balance_frozen_after": int(r["balance_frozen_after"]),
                    "unit_label": r["unit_label"],
                    "note": r["note"],
                    "sim_time_epoch_s": int(r["sim_time_epoch_s"]),
                    "sim_time_display": format_beijing_display(int(r["sim_time_epoch_s"])),
                }
                for r in ledger_rows
            ]

            settlement_rows = conn.execute(
                """
                SELECT s.*, p.name AS plan_name, l.contract_type,
                       su.display_name AS seller_name, bu.display_name AS buyer_name
                FROM settlements s
                JOIN quota_lots l ON l.lot_id = s.lot_id
                JOIN token_plans p ON p.plan_id = l.plan_id
                JOIN users su ON su.user_id = s.seller_user_id
                JOIN users bu ON bu.user_id = s.buyer_user_id
                ORDER BY s.updated_at_s DESC, s.created_at_s DESC
                LIMIT 100
                """
            ).fetchall()
            settlements = [
                {
                    "settlement_id": r["settlement_id"],
                    "trade_id": r["trade_id"],
                    "order_id": r["order_id"],
                    "lot_id": r["lot_id"],
                    "plan_name": r["plan_name"],
                    "contract_type": r["contract_type"],
                    "seller_user_id": r["seller_user_id"],
                    "seller_name": r["seller_name"],
                    "buyer_user_id": r["buyer_user_id"],
                    "buyer_name": r["buyer_name"],
                    "expected_quantity_units": int(r["expected_quantity_units"]),
                    "expected_quantity_display": format_quota_units(r["contract_type"], int(r["expected_quantity_units"])),
                    "actual_deliverable_units": r["actual_deliverable_units"],
                    "price_fen": int(r["price_fen"]),
                    "price_cny": format_fen_cny(int(r["price_fen"])),
                    "status": r["status"],
                    "failure_code": r["failure_code"],
                    "failure_reason": r["failure_reason"],
                    "verification_checks": json.loads(r["verification_json"] or "[]"),
                    "delivery_deadline_display": format_beijing_display(int(r["delivery_deadline_at_s"])),
                    "executed_display": format_beijing_display(r["executed_at_s"]),
                }
                for r in settlement_rows
                if user_id is None or r["seller_user_id"] == user_id or r["buyer_user_id"] == user_id
            ]

            event_rows = conn.execute(
                "SELECT * FROM market_events ORDER BY event_id DESC LIMIT 100"
            ).fetchall()
            events = [
                {
                    "event_id": int(r["event_id"]),
                    "event_type": r["event_type"],
                    "actor_user_id": r["actor_user_id"],
                    "order_id": r["order_id"],
                    "trade_id": r["trade_id"],
                    "settlement_id": r["settlement_id"],
                    "lot_id": r["lot_id"],
                    "summary": r["summary"],
                    "payload": json.loads(r["payload_json"] or "{}"),
                    "sim_time_epoch_s": int(r["sim_time_epoch_s"]),
                    "sim_time_display": format_beijing_display(int(r["sim_time_epoch_s"])),
                }
                for r in event_rows
            ]

            wallet_summary = None
            if user_id:
                w = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (user_id,)).fetchone()
                income = int(
                    conn.execute(
                        "SELECT COALESCE(SUM(delta_available), 0) FROM ledger_entries WHERE user_id = ? AND entry_type = 'CASH' AND action = 'SETTLE_RECEIVE'",
                        (user_id,),
                    ).fetchone()[0]
                )
                expense = int(
                    conn.execute(
                        "SELECT COALESCE(SUM(-delta_frozen), 0) FROM ledger_entries WHERE user_id = ? AND entry_type = 'CASH' AND action = 'SETTLE_PAY'",
                        (user_id,),
                    ).fetchone()[0]
                )
                wallet_summary = {
                    "user_id": user_id,
                    "initial_fen": int(w["initial_fen"]),
                    "available_fen": int(w["available_fen"]),
                    "frozen_fen": int(w["frozen_fen"]),
                    "income_fen": income,
                    "expense_fen": expense,
                    "initial_cny": format_fen_cny(int(w["initial_fen"])),
                    "available_cny": format_fen_cny(int(w["available_fen"])),
                    "frozen_cny": format_fen_cny(int(w["frozen_fen"])),
                    "income_cny": format_fen_cny(income),
                    "expense_cny": format_fen_cny(expense),
                }

            lot_audit_rows = conn.execute(
                """
                SELECT l.lot_id, p.name AS plan_name, l.contract_type,
                       l.initial_units, l.seller_available_units, l.frozen_units,
                       l.buyer_available_units, l.consumed_units, l.expired_units
                FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
                ORDER BY l.lot_id
                """
            ).fetchall()
            lot_audit = [dict(r) for r in lot_audit_rows]

            return {
                "wallet_summary": wallet_summary,
                "conservation": self._check_conservation_in_tx(conn),
                "lot_audit": lot_audit,
                "ledger": ledger,
                "settlements": settlements,
                "events": events,
            }

    # ------------------------------------------------------------------
    # Write / Mutating Operations (Atomic + Idempotent + Conservation Checked)
    # ------------------------------------------------------------------
    def register_lot(
        self,
        *,
        actor_user_id: str,
        plan_id: str,
        cycle_id: str,
        quota_expires_at: str | int,
        initial_units: int,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {
            "plan_id": plan_id,
            "cycle_id": cycle_id,
            "quota_expires_at": str(quota_expires_at),
            "initial_units": int(initial_units),
        }

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            plan = conn.execute("SELECT * FROM token_plans WHERE plan_id = ?", (plan_id,)).fetchone()
            if plan is None:
                raise NotFoundError("PLAN_NOT_FOUND", f"未找到套餐产品: {plan_id}")

            units = int(initial_units)
            if units <= 0:
                raise ValidationError("INVALID_QUANTITY", "登记额度必须大于 0")
            if plan["contract_type"] == "WEEKLY" and units > int(plan["cycle_total_units"]):
                raise ValidationError("EXCEEDS_CYCLE_CAP", "周订阅剩余额度不能超过整周期上限 100 pp (10000 bp)")

            exp_s = parse_beijing_time(quota_expires_at)
            if exp_s <= now_s:
                raise ValidationError("EXPIRED_QUOTA", "不能登记已经到期的套餐额度")

            clean_cycle = cycle_id.strip()
            if not clean_cycle:
                raise ValidationError("INVALID_CYCLE_ID", "周期编号不能为空")

            pool_key = plan["shared_pool_key"]
            if pool_key:
                dup = conn.execute(
                    """
                    SELECT lot_id FROM quota_lots
                    WHERE seller_user_id = ? AND shared_pool_key = ? AND cycle_id = ?
                    """,
                    (actor_user_id, pool_key, clean_cycle),
                ).fetchone()
                if dup is not None:
                    raise ConflictError(
                        "SHARED_POOL_DUPLICATE",
                        f"共享额度池 [{pool_key}] 在周期 [{clean_cycle}] 已登记（批次 {dup['lot_id']}），ChatGPT 与 Codex 共享额度只能登记一次",
                    )

            lot_id = _new_id("LOT")
            try:
                conn.execute(
                    """
                    INSERT INTO quota_lots (
                        lot_id, plan_id, contract_type, seller_user_id, buyer_user_id,
                        plan_tier, shared_pool_key, model_scope, cycle_id, rule_version,
                        quota_expires_at_s, initial_units, seller_available_units, frozen_units,
                        buyer_available_units, consumed_units, seller_consumed_units, buyer_consumed_units,
                        expired_units, source_type, created_at_epoch_s, updated_at_epoch_s
                    ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, 'PRIMARY_GRANT', ?, ?)
                    """,
                    (
                        lot_id,
                        plan["plan_id"],
                        plan["contract_type"],
                        actor_user_id,
                        plan["plan_tier"],
                        pool_key,
                        plan["model_scope"],
                        clean_cycle,
                        plan["rule_version"],
                        exp_s,
                        units,
                        units,
                        now_s,
                        now_s,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError("SHARED_POOL_DUPLICATE", "共享额度池同周期禁止重复登记") from exc

            self._log_ledger(
                conn,
                entry_type="QUOTA",
                action="REGISTER_LOT",
                user_id=actor_user_id,
                lot_id=lot_id,
                delta_available=units,
                balance_available_after=units,
                balance_frozen_after=0,
                unit_label=plan["unit_label"],
                note=f"登记新模拟批次 {plan['name']}（周期 {clean_cycle}）",
                sim_time_s=now_s,
            )
            self._log_event(
                conn,
                event_type="LOT_REGISTERED",
                actor_user_id=actor_user_id,
                lot_id=lot_id,
                summary=f"用户 {actor_user_id} 登记了 {plan['name']} 批次 {lot_id}（{format_quota_units(plan['contract_type'], units)}）",
                payload={"plan_id": plan_id, "cycle_id": clean_cycle, "initial_units": units},
                sim_time_s=now_s,
            )
            return 201, {"lot_id": lot_id, "plan_id": plan_id, "cycle_id": clean_cycle, "initial_units": units}

        return self._run_idempotent(
            operation="register_lot",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

    def create_sell_order(
        self,
        *,
        actor_user_id: str,
        lot_id: str,
        ask_price_fen: int,
        listing_expires_at: str | int | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {
            "lot_id": lot_id,
            "ask_price_fen": int(ask_price_fen),
            "listing_expires_at": str(listing_expires_at) if listing_expires_at is not None else None,
        }

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            lot = conn.execute(
                """
                SELECT l.*, p.name AS plan_name
                FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
                WHERE l.lot_id = ?
                """,
                (lot_id,),
            ).fetchone()
            if lot is None:
                raise NotFoundError("LOT_NOT_FOUND", f"未找到额度批次: {lot_id}")

            if lot["buyer_user_id"] == actor_user_id:
                raise ForbiddenError("RESALE_FORBIDDEN", "第一版暂不支持二次转售，买方购入额度仅可用于自用消费")
            if lot["seller_user_id"] != actor_user_id:
                raise ForbiddenError("NOT_LOT_OWNER", "越权操作：仅原持有卖方可挂牌出售该批次")

            if int(ask_price_fen) <= 0:
                raise ValidationError("INVALID_PRICE", "挂牌整包售价必须大于 0")
            q_exp = int(lot["quota_expires_at_s"])
            if now_s >= q_exp:
                raise ValidationError("QUOTA_EXPIRED", "该额度批次已到期，禁止挂牌交易")

            active_ord = conn.execute(
                "SELECT order_id, status FROM sell_orders WHERE lot_id = ? AND status IN ('OPEN', 'LOCKED')",
                (lot_id,),
            ).fetchone()
            if active_ord is not None:
                raise ConflictError(
                    "DUPLICATE_LISTING",
                    f"该批次已有生效中卖单 {active_ord['order_id']}（{active_ord['status']}），禁止重复挂牌",
                )

            qty = int(lot["seller_available_units"])
            if qty <= 0 or int(lot["frozen_units"]) > 0 or lot["buyer_user_id"] is not None:
                raise ConflictError("LOT_UNAVAILABLE", "该批次无可用卖方余量或已售出，禁止重复出售")

            if listing_expires_at is None or str(listing_expires_at).strip() == "":
                l_exp = max(now_s + 60, min(q_exp, now_s + 4 * 3600))
                if l_exp > q_exp:
                    l_exp = q_exp
            else:
                l_exp = parse_beijing_time(listing_expires_at)

            if l_exp <= now_s:
                raise ValidationError("INVALID_LISTING_EXPIRY", "报价失效时间 L 必须晚于当前模拟时间")
            if l_exp > q_exp:
                raise ValidationError("INVALID_LISTING_EXPIRY", "报价失效时间 L 不能晚于原套餐到期时间 E")

            order_id = _new_id("ORD")
            seq = self._next_seq(conn)
            created_ms = now_s * 1000 + (seq % 1000)

            try:
                conn.execute(
                    """
                    INSERT INTO sell_orders (
                        order_id, lot_id, seller_user_id, plan_id, contract_type,
                        quantity_units, ask_price_fen, listing_expires_at_s, quota_expires_at_s,
                        status, cancel_reason, scenario_tag, created_at_ms, updated_at_s
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', '', '用户挂牌', ?, ?)
                    """,
                    (
                        order_id,
                        lot_id,
                        actor_user_id,
                        lot["plan_id"],
                        lot["contract_type"],
                        qty,
                        int(ask_price_fen),
                        l_exp,
                        q_exp,
                        created_ms,
                        now_s,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError("DUPLICATE_LISTING", "该批次已有生效中的卖单，禁止重复挂牌") from exc

            self._log_event(
                conn,
                event_type="ORDER_LISTED",
                actor_user_id=actor_user_id,
                order_id=order_id,
                lot_id=lot_id,
                summary=(
                    f"卖方 {actor_user_id} 挂牌 {lot['plan_name']} "
                    f"{format_quota_units(lot['contract_type'], qty)}，整包价 ¥{format_fen_cny(int(ask_price_fen))}"
                ),
                payload={
                    "quantity_units": qty,
                    "ask_price_fen": int(ask_price_fen),
                    "listing_expires_at_s": l_exp,
                    "quota_expires_at_s": q_exp,
                },
                sim_time_s=now_s,
            )
            return 201, {
                "order_id": order_id,
                "lot_id": lot_id,
                "status": "OPEN",
                "quantity_units": qty,
                "ask_price_fen": int(ask_price_fen),
                "listing_expires_at_s": l_exp,
                "quota_expires_at_s": q_exp,
            }

        return self._run_idempotent(
            operation="create_sell_order",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

    def cancel_sell_order(
        self,
        *,
        actor_user_id: str,
        order_id: str,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {"order_id": order_id}

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            order = conn.execute("SELECT * FROM sell_orders WHERE order_id = ?", (order_id,)).fetchone()
            if order is None:
                raise NotFoundError("ORDER_NOT_FOUND", f"未找到卖单: {order_id}")
            if order["seller_user_id"] != actor_user_id:
                raise ForbiddenError("NOT_ORDER_SELLER", "越权操作：仅挂牌卖方可撤销该卖单")
            if order["status"] == "LOCKED":
                raise ConflictError("ORDER_ALREADY_LOCKED", "卖单已被买方锁定待交割，不可撤销")
            if order["status"] != "OPEN":
                raise ConflictError("ORDER_NOT_OPEN", f"卖单当前状态为 {order['status']}，不可撤销")

            conn.execute(
                """
                UPDATE sell_orders
                SET status = 'CANCELLED', cancel_reason = 'SELLER_CANCELLED', closed_at_s = ?, updated_at_s = ?
                WHERE order_id = ? AND status = 'OPEN'
                """,
                (now_s, now_s, order_id),
            )
            self._log_event(
                conn,
                event_type="ORDER_CANCELLED",
                actor_user_id=actor_user_id,
                order_id=order_id,
                lot_id=order["lot_id"],
                summary=f"卖方 {actor_user_id} 撤销了未锁定卖单 {order_id}",
                sim_time_s=now_s,
            )
            return 200, {"order_id": order_id, "status": "CANCELLED"}

        return self._run_idempotent(
            operation="cancel_sell_order",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

    def buy_sell_order(
        self,
        *,
        actor_user_id: str,
        order_id: str,
        min_remaining_minutes: int = 0,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {"order_id": order_id, "min_remaining_minutes": int(min_remaining_minutes)}

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            order = conn.execute("SELECT * FROM sell_orders WHERE order_id = ?", (order_id,)).fetchone()
            if order is None:
                raise NotFoundError("ORDER_NOT_FOUND", f"未找到卖单: {order_id}")

            if order["seller_user_id"] == actor_user_id:
                raise ForbiddenError("SELF_TRADE_FORBIDDEN", "禁止自成交：买方不能购买自己挂出的卖单")

            if order["status"] != "OPEN":
                raise ConflictError("ORDER_NOT_OPEN", f"卖单 {order_id} 当前状态为 {order['status']}，已被抢购或关闭")

            l_exp = int(order["listing_expires_at_s"])
            q_exp = int(order["quota_expires_at_s"])
            if now_s >= l_exp:
                raise ValidationError("LISTING_EXPIRED", "该卖单已超过报价失效时间 L，拒绝成交")
            if now_s >= q_exp:
                raise ValidationError("QUOTA_EXPIRED", "原套餐额度已到期，拒绝成交")

            min_rem_s = int(min_remaining_minutes) * 60
            deadline = core.compute_delivery_deadline(now_s, q_exp, min_rem_s, MAX_DELIVERY_WAIT_SECONDS)
            if not deadline["accepted"]:
                raise ValidationError(deadline["error_code"], deadline["error_message"])
            d_s = int(deadline["delivery_deadline_at_s"])

            price_fen = int(order["ask_price_fen"])
            buyer_wallet = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (actor_user_id,)).fetchone()
            if int(buyer_wallet["available_fen"]) < price_fen:
                raise ValidationError(
                    "INSUFFICIENT_FUNDS",
                    f"买方可用资金不足：需要 ¥{format_fen_cny(price_fen)}，当前可用 ¥{format_fen_cny(int(buyer_wallet['available_fen']))}",
                )

            lot = conn.execute(
                """
                SELECT l.*, p.unit_label, p.name AS plan_name
                FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
                WHERE l.lot_id = ?
                """,
                (order["lot_id"],),
            ).fetchone()
            qty = int(order["quantity_units"])
            if int(lot["seller_available_units"]) != qty or int(lot["frozen_units"]) != 0:
                raise ConflictError("LOT_STATE_CHANGED", "卖方批次可售额度已变化，无法锁定")

            # Optimistic guarded state transition (atomic inside BEGIN IMMEDIATE)
            cur = conn.execute(
                """
                UPDATE sell_orders
                SET status = 'LOCKED', locked_at_s = ?, updated_at_s = ?
                WHERE order_id = ? AND status = 'OPEN'
                """,
                (now_s, now_s, order_id),
            )
            if cur.rowcount != 1:
                raise ConflictError("CONCURRENT_ORDER_TAKEN", "订单已被其他买家锁定")

            # Freeze buyer funds
            new_buyer_avail = int(buyer_wallet["available_fen"]) - price_fen
            new_buyer_frozen = int(buyer_wallet["frozen_fen"]) + price_fen
            conn.execute(
                "UPDATE wallets SET available_fen = ?, frozen_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
                (new_buyer_avail, new_buyer_frozen, now_s, actor_user_id),
            )

            # Freeze seller quota
            conn.execute(
                """
                UPDATE quota_lots
                SET seller_available_units = 0, frozen_units = ?, updated_at_epoch_s = ?
                WHERE lot_id = ?
                """,
                (qty, now_s, lot["lot_id"]),
            )

            trade_id = _new_id("TRD")
            settlement_id = _new_id("STL")

            conn.execute(
                """
                INSERT INTO trades (
                    trade_id, order_id, lot_id, seller_user_id, buyer_user_id,
                    contract_type, quantity_units, price_fen, min_remaining_s,
                    accepted_at_s, delivery_deadline_at_s, quota_expires_at_s,
                    status, updated_at_s
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_SETTLEMENT', ?)
                """,
                (
                    trade_id,
                    order_id,
                    lot["lot_id"],
                    order["seller_user_id"],
                    actor_user_id,
                    order["contract_type"],
                    qty,
                    price_fen,
                    min_rem_s,
                    now_s,
                    d_s,
                    q_exp,
                    now_s,
                ),
            )

            conn.execute(
                """
                INSERT INTO settlements (
                    settlement_id, trade_id, order_id, lot_id, seller_user_id, buyer_user_id,
                    expected_original_units, expected_quantity_units, expected_plan_tier,
                    expected_shared_pool_key, expected_cycle_id, expected_rule_version,
                    expected_quota_expires_at_s, delivery_deadline_at_s, price_fen,
                    status, created_at_s, updated_at_s
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (
                    settlement_id,
                    trade_id,
                    order_id,
                    lot["lot_id"],
                    order["seller_user_id"],
                    actor_user_id,
                    int(lot["initial_units"]),
                    qty,
                    lot["plan_tier"],
                    lot["shared_pool_key"],
                    lot["cycle_id"],
                    lot["rule_version"],
                    q_exp,
                    d_s,
                    price_fen,
                    now_s,
                    now_s,
                ),
            )

            self._log_ledger(
                conn,
                entry_type="CASH",
                action="FREEZE_BUY",
                user_id=actor_user_id,
                counterparty_user_id=order["seller_user_id"],
                lot_id=lot["lot_id"],
                order_id=order_id,
                trade_id=trade_id,
                settlement_id=settlement_id,
                delta_available=-price_fen,
                delta_frozen=price_fen,
                balance_available_after=new_buyer_avail,
                balance_frozen_after=new_buyer_frozen,
                unit_label="分",
                note=f"认购卖单 {order_id} 冻结资金 ¥{format_fen_cny(price_fen)}",
                sim_time_s=now_s,
            )
            self._log_ledger(
                conn,
                entry_type="QUOTA",
                action="FREEZE_SELL",
                user_id=order["seller_user_id"],
                counterparty_user_id=actor_user_id,
                lot_id=lot["lot_id"],
                order_id=order_id,
                trade_id=trade_id,
                settlement_id=settlement_id,
                delta_available=-qty,
                delta_frozen=qty,
                balance_available_after=0,
                balance_frozen_after=qty,
                unit_label=lot["unit_label"],
                note=f"卖单 {order_id} 被认购，冻结卖方额度 {format_quota_units(lot['contract_type'], qty)}",
                sim_time_s=now_s,
            )
            self._log_event(
                conn,
                event_type="ORDER_LOCKED",
                actor_user_id=actor_user_id,
                order_id=order_id,
                trade_id=trade_id,
                settlement_id=settlement_id,
                lot_id=lot["lot_id"],
                summary=(
                    f"买方 {actor_user_id} 认购 {order_id}（{lot['plan_name']} "
                    f"{format_quota_units(lot['contract_type'], qty)}，¥{format_fen_cny(price_fen)}），"
                    f"最迟交割时间 D={format_beijing_display(d_s)}"
                ),
                payload={
                    "price_fen": price_fen,
                    "quantity_units": qty,
                    "min_remaining_minutes": int(min_remaining_minutes),
                    "delivery_deadline_at_s": d_s,
                    "effective_remaining_seconds": int(deadline["effective_remaining_s"]),
                },
                sim_time_s=now_s,
            )
            return 200, {
                "order_id": order_id,
                "trade_id": trade_id,
                "settlement_id": settlement_id,
                "status": "PENDING_SETTLEMENT",
                "price_fen": price_fen,
                "quantity_units": qty,
                "delivery_deadline_at_s": d_s,
                "delivery_deadline_display": format_beijing_display(d_s),
                "effective_remaining_minutes": int(deadline["effective_remaining_s"]) // 60,
                "buyer_available_fen": new_buyer_avail,
                "buyer_frozen_fen": new_buyer_frozen,
            }

        return self._run_idempotent(
            operation="buy_sell_order",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

    def execute_settlement(
        self,
        *,
        settlement_id: str,
        actor_user_id: str = "system",
        fault_mode: str = "NONE",
        actual_deliverable_units: int | None = None,
        simulated_cycle_id: str | None = None,
        simulated_rule_version: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        mode = (fault_mode or "NONE").upper()
        payload = {
            "settlement_id": settlement_id,
            "fault_mode": mode,
            "actual_deliverable_units": actual_deliverable_units,
            "simulated_cycle_id": simulated_cycle_id,
            "simulated_rule_version": simulated_rule_version,
        }

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            now_s = self._get_now(conn)
            st = conn.execute("SELECT * FROM settlements WHERE settlement_id = ?", (settlement_id,)).fetchone()
            if st is None:
                raise NotFoundError("SETTLEMENT_NOT_FOUND", f"未找到交割单: {settlement_id}")
            if st["status"] != "PENDING":
                raise ConflictError(
                    "DUPLICATE_SETTLEMENT",
                    f"交割单 {settlement_id} 状态已为 {st['status']}，禁止重复交割",
                )

            lot = conn.execute(
                """
                SELECT l.*, p.unit_label, p.name AS plan_name
                FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
                WHERE l.lot_id = ?
                """,
                (st["lot_id"],),
            ).fetchone()

            expected_qty = int(st["expected_quantity_units"])
            current_frozen = int(lot["frozen_units"])
            actual_cycle = lot["cycle_id"]
            actual_rule = lot["rule_version"]

            # Apply optional classroom simulator fault injection while preserving strict conservation!
            if mode == "SHORTAGE":
                if actual_deliverable_units is not None:
                    target_actual = int(actual_deliverable_units)
                elif lot["contract_type"] == "WEEKLY" and expected_qty >= 3000:
                    target_actual = 2800  # Exact Scenario C: 28 pp left out of 30 pp
                else:
                    target_actual = max(0, expected_qty - max(1, expected_qty // 10))
                if target_actual < 0 or target_actual >= current_frozen:
                    raise ValidationError("INVALID_SHORTAGE_TARGET", "模拟短缺后的剩余额度必须小于当前冻结额度且非负")

                shortage_delta = current_frozen - target_actual
                new_consumed = int(lot["consumed_units"]) + shortage_delta
                new_seller_consumed = int(lot["seller_consumed_units"]) + shortage_delta
                conn.execute(
                    """
                    UPDATE quota_lots
                    SET frozen_units = ?, consumed_units = ?, seller_consumed_units = ?, updated_at_epoch_s = ?
                    WHERE lot_id = ?
                    """,
                    (target_actual, new_consumed, new_seller_consumed, now_s, lot["lot_id"]),
                )
                self._log_ledger(
                    conn,
                    entry_type="QUOTA",
                    action="SIMULATED_EXTERNAL_CONSUMPTION",
                    user_id=st["seller_user_id"],
                    lot_id=lot["lot_id"],
                    order_id=st["order_id"],
                    trade_id=st["trade_id"],
                    settlement_id=settlement_id,
                    delta_frozen=-shortage_delta,
                    delta_consumed=shortage_delta,
                    balance_available_after=int(lot["seller_available_units"]),
                    balance_frozen_after=target_actual,
                    unit_label=lot["unit_label"],
                    note=f"模拟卖方交割前额外部耗 {format_quota_units(lot['contract_type'], shortage_delta)}，实际仅剩 {format_quota_units(lot['contract_type'], target_actual)}",
                    sim_time_s=now_s,
                )
                current_frozen = target_actual
            elif mode == "WRONG_CYCLE":
                actual_cycle = simulated_cycle_id or f"{lot['cycle_id']}-NEXT"
                if actual_cycle == st["expected_cycle_id"]:
                    actual_cycle = f"{lot['cycle_id']}-MISMATCH"
            elif mode == "RULE_CHANGE":
                actual_rule = simulated_rule_version or f"{lot['rule_version']}.rev2"
                if actual_rule == st["expected_rule_version"]:
                    actual_rule = f"{lot['rule_version']}-CHANGED"
            elif mode != "NONE":
                raise ValidationError("INVALID_FAULT_MODE", f"不支持的模拟模式: {mode}")

            check_res = core.verify_settlement(
                {
                    "now_s": now_s,
                    "delivery_deadline_at_s": int(st["delivery_deadline_at_s"]),
                    "expected_original_units": int(st["expected_original_units"]),
                    "actual_original_units": int(lot["initial_units"]),
                    "expected_quantity_units": expected_qty,
                    "actual_deliverable_units": current_frozen,
                    "expected_plan_tier": st["expected_plan_tier"],
                    "actual_plan_tier": lot["plan_tier"],
                    "expected_shared_pool_key": st["expected_shared_pool_key"],
                    "actual_shared_pool_key": lot["shared_pool_key"],
                    "expected_cycle_id": st["expected_cycle_id"],
                    "actual_cycle_id": actual_cycle,
                    "expected_rule_version": st["expected_rule_version"],
                    "actual_rule_version": actual_rule,
                    "expected_quota_expires_at_s": int(st["expected_quota_expires_at_s"]),
                    "actual_quota_expires_at_s": int(lot["quota_expires_at_s"]),
                }
            )

            if not check_res["passed"]:
                final_status = "TIMEOUT" if check_res["failure_code"] == "DELIVERY_TIMEOUT" else "FAILED"
                self._cancel_settlement_in_tx(
                    conn,
                    st,
                    now_s=now_s,
                    final_status=final_status,
                    failure_code=check_res["failure_code"],
                    failure_reason=check_res["failure_reason"],
                    checks=check_res["checks"],
                    actual_deliverable_units=current_frozen,
                    actual_cycle_id=actual_cycle,
                    actual_rule_version=actual_rule,
                    actor_user_id=actor_user_id,
                )
                buyer_w = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (st["buyer_user_id"],)).fetchone()
                return 200, {
                    "settlement_id": settlement_id,
                    "trade_id": st["trade_id"],
                    "order_id": st["order_id"],
                    "status": final_status,
                    "passed": False,
                    "failure_code": check_res["failure_code"],
                    "failure_reason": check_res["failure_reason"],
                    "checks": check_res["checks"],
                    "buyer_available_fen": int(buyer_w["available_fen"]),
                    "buyer_frozen_fen": int(buyer_w["frozen_fen"]),
                }

            # Verification passed -> atomic money & quota settlement!
            price_fen = int(st["price_fen"])
            buyer_id = st["buyer_user_id"]
            seller_id = st["seller_user_id"]

            buyer_w = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (buyer_id,)).fetchone()
            seller_w = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (seller_id,)).fetchone()

            new_buyer_frozen = int(buyer_w["frozen_fen"]) - price_fen
            new_seller_avail = int(seller_w["available_fen"]) + price_fen

            conn.execute(
                "UPDATE wallets SET frozen_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
                (new_buyer_frozen, now_s, buyer_id),
            )
            conn.execute(
                "UPDATE wallets SET available_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
                (new_seller_avail, now_s, seller_id),
            )
            conn.execute(
                """
                UPDATE quota_lots
                SET frozen_units = 0, buyer_user_id = ?, buyer_available_units = ?, updated_at_epoch_s = ?
                WHERE lot_id = ?
                """,
                (buyer_id, expected_qty, now_s, lot["lot_id"]),
            )
            conn.execute(
                """
                UPDATE settlements
                SET status = 'SETTLED', actual_deliverable_units = ?, actual_cycle_id = ?,
                    actual_rule_version = ?, verification_json = ?, executed_at_s = ?, updated_at_s = ?
                WHERE settlement_id = ? AND status = 'PENDING'
                """,
                (
                    expected_qty,
                    actual_cycle,
                    actual_rule,
                    json.dumps(check_res["checks"], ensure_ascii=False),
                    now_s,
                    now_s,
                    settlement_id,
                ),
            )
            conn.execute(
                "UPDATE trades SET status = 'SETTLED', settled_at_s = ?, updated_at_s = ? WHERE trade_id = ?",
                (now_s, now_s, st["trade_id"]),
            )
            conn.execute(
                "UPDATE sell_orders SET status = 'SETTLED', closed_at_s = ?, updated_at_s = ? WHERE order_id = ?",
                (now_s, now_s, st["order_id"]),
            )

            self._log_ledger(
                conn,
                entry_type="CASH",
                action="SETTLE_PAY",
                user_id=buyer_id,
                counterparty_user_id=seller_id,
                lot_id=lot["lot_id"],
                order_id=st["order_id"],
                trade_id=st["trade_id"],
                settlement_id=settlement_id,
                delta_frozen=-price_fen,
                balance_available_after=int(buyer_w["available_fen"]),
                balance_frozen_after=new_buyer_frozen,
                unit_label="分",
                note=f"交割支付货款 ¥{format_fen_cny(price_fen)} 给 {seller_id}",
                sim_time_s=now_s,
            )
            self._log_ledger(
                conn,
                entry_type="CASH",
                action="SETTLE_RECEIVE",
                user_id=seller_id,
                counterparty_user_id=buyer_id,
                lot_id=lot["lot_id"],
                order_id=st["order_id"],
                trade_id=st["trade_id"],
                settlement_id=settlement_id,
                delta_available=price_fen,
                balance_available_after=new_seller_avail,
                balance_frozen_after=int(seller_w["frozen_fen"]),
                unit_label="分",
                note=f"交割收取货款 ¥{format_fen_cny(price_fen)}（来自 {buyer_id}）",
                sim_time_s=now_s,
            )
            self._log_ledger(
                conn,
                entry_type="QUOTA",
                action="SETTLE_DELIVER_OUT",
                user_id=seller_id,
                counterparty_user_id=buyer_id,
                lot_id=lot["lot_id"],
                order_id=st["order_id"],
                trade_id=st["trade_id"],
                settlement_id=settlement_id,
                delta_frozen=-expected_qty,
                balance_available_after=0,
                balance_frozen_after=0,
                unit_label=lot["unit_label"],
                note=f"原子交割转出 {format_quota_units(lot['contract_type'], expected_qty)}",
                sim_time_s=now_s,
            )
            self._log_ledger(
                conn,
                entry_type="QUOTA",
                action="SETTLE_RECEIVE_IN",
                user_id=buyer_id,
                counterparty_user_id=seller_id,
                lot_id=lot["lot_id"],
                order_id=st["order_id"],
                trade_id=st["trade_id"],
                settlement_id=settlement_id,
                delta_available=expected_qty,
                balance_available_after=expected_qty,
                balance_frozen_after=0,
                unit_label=lot["unit_label"],
                note=f"原子交割获得 {lot['plan_name']} {format_quota_units(lot['contract_type'], expected_qty)}（继承原到期时间）",
                sim_time_s=now_s,
            )
            self._log_event(
                conn,
                event_type="TRADE_SETTLED",
                actor_user_id=actor_user_id,
                order_id=st["order_id"],
                trade_id=st["trade_id"],
                settlement_id=settlement_id,
                lot_id=lot["lot_id"],
                summary=(
                    f"交割单 {settlement_id} 核验全部通过并原子交割：{seller_id} 收款 ¥{format_fen_cny(price_fen)}，"
                    f"{buyer_id} 获得 {format_quota_units(lot['contract_type'], expected_qty)}"
                ),
                payload={
                    "price_fen": price_fen,
                    "quantity_units": expected_qty,
                    "checks": check_res["checks"],
                },
                sim_time_s=now_s,
            )

            return 200, {
                "settlement_id": settlement_id,
                "trade_id": st["trade_id"],
                "order_id": st["order_id"],
                "lot_id": lot["lot_id"],
                "status": "SETTLED",
                "passed": True,
                "checks": check_res["checks"],
                "price_fen": price_fen,
                "quantity_units": expected_qty,
                "buyer_available_fen": int(buyer_w["available_fen"]),
                "buyer_frozen_fen": new_buyer_frozen,
                "seller_available_fen": new_seller_avail,
            }

        return self._run_idempotent(
            operation="execute_settlement",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

    def consume_quota(
        self,
        *,
        actor_user_id: str,
        lot_id: str,
        amount_units: int,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {"lot_id": lot_id, "amount_units": int(amount_units), "note": note}

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            amt = int(amount_units)
            if amt <= 0:
                raise ValidationError("INVALID_AMOUNT", "消费额度必须大于 0")

            lot = conn.execute(
                """
                SELECT l.*, p.unit_label, p.name AS plan_name
                FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
                WHERE l.lot_id = ?
                """,
                (lot_id,),
            ).fetchone()
            if lot is None:
                raise NotFoundError("LOT_NOT_FOUND", f"未找到额度批次: {lot_id}")

            if now_s >= int(lot["quota_expires_at_s"]):
                raise ValidationError("QUOTA_EXPIRED", "该额度批次已到期失效，无法消费")

            if lot["buyer_user_id"] == actor_user_id:
                avail = int(lot["buyer_available_units"])
                if amt > avail:
                    raise ValidationError(
                        "OVER_CONSUMPTION",
                        f"禁止超额消费：当前买方可用 {format_quota_units(lot['contract_type'], avail)}，请求消费 {format_quota_units(lot['contract_type'], amt)}",
                    )
                new_avail = avail - amt
                new_consumed = int(lot["consumed_units"]) + amt
                new_buyer_consumed = int(lot["buyer_consumed_units"]) + amt
                conn.execute(
                    """
                    UPDATE quota_lots
                    SET buyer_available_units = ?, consumed_units = ?, buyer_consumed_units = ?, updated_at_epoch_s = ?
                    WHERE lot_id = ?
                    """,
                    (new_avail, new_consumed, new_buyer_consumed, now_s, lot_id),
                )
            elif lot["seller_user_id"] == actor_user_id and lot["buyer_user_id"] is None:
                active = conn.execute(
                    "SELECT order_id, status FROM sell_orders WHERE lot_id = ? AND status IN ('OPEN', 'LOCKED')",
                    (lot_id,),
                ).fetchone()
                if active is not None:
                    raise ConflictError(
                        "LOT_ACTIVE_ORDER",
                        f"该批次存在进行中卖单 {active['order_id']}（{active['status']}），请先撤单后再自用消费",
                    )
                avail = int(lot["seller_available_units"])
                if amt > avail:
                    raise ValidationError(
                        "OVER_CONSUMPTION",
                        f"禁止超额消费：当前可用 {format_quota_units(lot['contract_type'], avail)}，请求消费 {format_quota_units(lot['contract_type'], amt)}",
                    )
                new_avail = avail - amt
                new_consumed = int(lot["consumed_units"]) + amt
                new_seller_consumed = int(lot["seller_consumed_units"]) + amt
                conn.execute(
                    """
                    UPDATE quota_lots
                    SET seller_available_units = ?, consumed_units = ?, seller_consumed_units = ?, updated_at_epoch_s = ?
                    WHERE lot_id = ?
                    """,
                    (new_avail, new_consumed, new_seller_consumed, now_s, lot_id),
                )
            else:
                raise ForbiddenError("NOT_QUOTA_HOLDER", "越权操作：当前用户并非该批次的有效使用权人")

            desc = note.strip() or f"模拟消费 {lot['plan_name']} {format_quota_units(lot['contract_type'], amt)}"
            self._log_ledger(
                conn,
                entry_type="QUOTA",
                action="CONSUME_QUOTA",
                user_id=actor_user_id,
                lot_id=lot_id,
                delta_available=-amt,
                delta_consumed=amt,
                balance_available_after=new_avail,
                balance_frozen_after=0,
                unit_label=lot["unit_label"],
                note=desc,
                sim_time_s=now_s,
            )
            self._log_event(
                conn,
                event_type="QUOTA_CONSUMED",
                actor_user_id=actor_user_id,
                lot_id=lot_id,
                summary=f"用户 {actor_user_id} 消费了 {lot_id} 的 {format_quota_units(lot['contract_type'], amt)}，剩余 {format_quota_units(lot['contract_type'], new_avail)}",
                payload={"amount_units": amt, "remaining_units": new_avail},
                sim_time_s=now_s,
            )
            return 200, {
                "lot_id": lot_id,
                "consumed_delta_units": amt,
                "remaining_available_units": new_avail,
                "total_consumed_units": new_consumed,
            }

        return self._run_idempotent(
            operation="consume_quota",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

    def advance_clock(
        self,
        *,
        delta_minutes: int | None = None,
        target_time: str | int | None = None,
        actor_user_id: str = "system",
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {"delta_minutes": delta_minutes, "target_time": str(target_time) if target_time is not None else None}

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            old_s = self._get_now(conn)
            if target_time is not None and str(target_time).strip() != "":
                new_s = parse_beijing_time(target_time)
            elif delta_minutes is not None:
                if int(delta_minutes) < 0:
                    raise ValidationError("NEGATIVE_TIME_STEP", "模拟时钟不能倒退，请使用重置市场功能")
                new_s = old_s + int(delta_minutes) * 60
            else:
                raise ValidationError("MISSING_TIME_PARAM", "请提供 delta_minutes 或 target_time")

            if new_s < old_s:
                raise ValidationError("TIME_TRAVEL_FORBIDDEN", "目标时间早于当前模拟时间，模拟时钟只能向前推进")

            conn.execute(
                "UPDATE market_state SET current_time_epoch_s = ?, updated_at_epoch_s = ? WHERE id = 1",
                (new_s, new_s),
            )
            triggered = self._process_clock_triggers_in_tx(conn, new_s)
            self._log_event(
                conn,
                event_type="CLOCK_ADVANCED",
                actor_user_id=actor_user_id,
                summary=(
                    f"模拟时钟由 {format_beijing_display(old_s)} 推进至 {format_beijing_display(new_s)}"
                    f"（自动超时 {len(triggered['timed_out_settlements'])} 笔，过期挂单 {len(triggered['expired_orders'])} 笔，"
                    f"到期失效批次 {len(triggered['expired_lots'])} 笔）"
                ),
                payload={"old_epoch_s": old_s, "new_epoch_s": new_s, "triggered": triggered},
                sim_time_s=new_s,
            )
            return 200, {
                "previous_epoch_s": old_s,
                "current_epoch_s": new_s,
                "current_iso": format_beijing_iso(new_s),
                "current_display": format_beijing_display(new_s),
                "triggered": triggered,
            }

        return self._run_idempotent(
            operation="advance_clock",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

    def reset_market(
        self,
        *,
        actor_user_id: str = "system",
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {"action": "reset_market"}

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            row = conn.execute("SELECT reset_count FROM market_state WHERE id = 1").fetchone()
            next_reset = (int(row["reset_count"]) + 1) if row else 1
            self.db.clear_all_tables(conn)
            seed_demo_data(conn, reset_count=next_reset)
            state = conn.execute("SELECT current_time_epoch_s, reset_count FROM market_state WHERE id = 1").fetchone()
            return 200, {
                "reset": True,
                "reset_count": int(state["reset_count"]),
                "current_epoch_s": int(state["current_time_epoch_s"]),
                "current_display": format_beijing_display(int(state["current_time_epoch_s"])),
            }

        return self._run_idempotent(
            operation="reset_market",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )
