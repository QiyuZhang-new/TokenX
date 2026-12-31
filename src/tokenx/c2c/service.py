"""Authoritative C2C Token Plan Quota Exchange Service (v0.2: Cross-Expiry Two-Sided Matching & Auto Markdown)."""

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

MAX_ORDER_PRICE_FEN = 100_000_000


def _hash_payload(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def _require_strict_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("INVALID_INTEGER", f"字段 {field_name} 必须为严格整数，禁止浮点数或非法值")
    return value


def _validate_and_normalize_tiers(raw_tiers: Any) -> tuple[list[dict[str, int]], int, int]:
    if not isinstance(raw_tiers, list) or not raw_tiers:
        raise ValidationError("INVALID_TIER_COUNT", "买单阶梯限价档位必须为 1 至 8 档的非空列表")
    cleaned: list[dict[str, int]] = []
    for idx, item in enumerate(raw_tiers):
        if not isinstance(item, dict):
            raise ValidationError("INVALID_TIER_ITEM", f"第 {idx + 1} 档必须为对象")
        if "min_remaining_s" not in item or "limit_fen" not in item:
            raise ValidationError("INVALID_TIER_ITEM", f"第 {idx + 1} 档缺少 min_remaining_s 或 limit_fen")
        min_s = _require_strict_int(item["min_remaining_s"], f"tiers[{idx}].min_remaining_s")
        lim_fen = _require_strict_int(item["limit_fen"], f"tiers[{idx}].limit_fen")
        cleaned.append({"min_remaining_s": min_s, "limit_fen": lim_fen})

    try:
        res = core.validate_bid_tiers(cleaned)
    except ValueError as exc:
        raise ValidationError("INVALID_TIERS", str(exc)) from exc
    if not res["valid"]:
        raise ValidationError(res["error_code"], res["error_message"])
    return cleaned, int(res["min_remaining_s"]), int(res["max_limit_fen"])


class C2CExchangeService:
    """Backend source of truth for TokenX v0.2 C2C Quota Market."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        seeder: Callable[[sqlite3.Connection], None] | None = None,
        deterministic_ids: bool = False,
        single_writer: bool = False,
    ) -> None:
        self.db = Database(db_path, single_writer=single_writer)
        self._seeder = seeder
        self._deterministic_ids = bool(deterministic_ids)
        self._ensure_seeded()

    def close(self) -> None:
        self.db.close()

    def _ensure_seeded(self) -> None:
        with self.db.write_tx() as conn:
            row = conn.execute("SELECT id FROM market_state WHERE id = 1").fetchone()
            if row is None:
                if self._seeder is not None:
                    self._seeder(conn)
                else:
                    seed_demo_data(conn, reset_count=0)
                self._assert_conservation_in_tx(conn)

    def _gen_id(self, conn: sqlite3.Connection, prefix: str) -> str:
        if self._deterministic_ids:
            seq = self._next_seq(conn)
            return f"{prefix}-{seq:08d}"
        return _new_id(prefix)

    def get_next_internal_event_time(self, target_s: int) -> int | None:
        """Read-only probe for the earliest internal exchange event <= target_s."""
        with self.db.read_tx() as conn:
            return self._find_next_event_time_in_tx(conn, int(target_s))

    def export_full_audit(self) -> dict[str, Any]:
        """Return complete unbounded tables and conservation check for exact accounting."""
        with self.db.read_tx() as conn:
            state = dict(conn.execute("SELECT * FROM market_state WHERE id = 1").fetchone())
            return {
                "market_state": state,
                "wallets": [dict(r) for r in conn.execute("SELECT * FROM wallets ORDER BY user_id").fetchall()],
                "quota_lots": [dict(r) for r in conn.execute("SELECT * FROM quota_lots ORDER BY lot_id").fetchall()],
                "sell_orders": [dict(r) for r in conn.execute("SELECT * FROM sell_orders ORDER BY priority_seq, order_id").fetchall()],
                "buy_orders": [dict(r) for r in conn.execute("SELECT * FROM buy_orders ORDER BY priority_seq, buy_order_id").fetchall()],
                "buy_order_tiers": [dict(r) for r in conn.execute("SELECT * FROM buy_order_tiers ORDER BY buy_order_id, tier_index").fetchall()],
                "trades": [dict(r) for r in conn.execute("SELECT * FROM trades ORDER BY accepted_at_s, trade_id").fetchall()],
                "trade_match_details": [dict(r) for r in conn.execute("SELECT * FROM trade_match_details ORDER BY matched_at_s, trade_id").fetchall()],
                "settlements": [dict(r) for r in conn.execute("SELECT * FROM settlements ORDER BY created_at_s, settlement_id").fetchall()],
                "ledger_entries": [dict(r) for r in conn.execute("SELECT * FROM ledger_entries ORDER BY entry_id").fetchall()],
                "market_events": [dict(r) for r in conn.execute("SELECT * FROM market_events ORDER BY event_id").fetchall()],
                "conservation": self._check_conservation_in_tx(conn),
            }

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

    def _frozen_breakdown_by_user_in_tx(
        self, conn: sqlite3.Connection
    ) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
        open_bid_map: dict[str, int] = {}
        for r in conn.execute(
            "SELECT buyer_user_id, COALESCE(SUM(reserved_fen), 0) AS s FROM buy_orders WHERE status = 'OPEN' GROUP BY buyer_user_id"
        ).fetchall():
            open_bid_map[r["buyer_user_id"]] = int(r["s"])

        pending_settle_map: dict[str, int] = {}
        for r in conn.execute(
            "SELECT buyer_user_id, COALESCE(SUM(price_fen), 0) AS s FROM settlements WHERE status = 'PENDING' GROUP BY buyer_user_id"
        ).fetchall():
            pending_settle_map[r["buyer_user_id"]] = int(r["s"])

        expected_total: dict[str, int] = {}
        for r in conn.execute("SELECT user_id FROM wallets").fetchall():
            uid = r["user_id"]
            expected_total[uid] = open_bid_map.get(uid, 0) + pending_settle_map.get(uid, 0)
        return open_bid_map, pending_settle_map, expected_total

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
        open_bid_map, pending_settle_map, expected_frozen = self._frozen_breakdown_by_user_in_tx(conn)
        res = core.verify_conservation(int(state["initial_total_cash_fen"]), wallets, lots, expected_frozen)
        total_bid_frozen = sum(open_bid_map.values())
        total_settle_frozen = sum(pending_settle_map.values())
        res["initial_total_cash_cny"] = format_fen_cny(res["initial_total_cash_fen"])
        res["total_available_cash_cny"] = format_fen_cny(res["total_available_cash_fen"])
        res["total_frozen_cash_cny"] = format_fen_cny(res["total_frozen_cash_fen"])
        res["total_open_bid_frozen_fen"] = total_bid_frozen
        res["total_open_bid_frozen_cny"] = format_fen_cny(total_bid_frozen)
        res["total_pending_settlement_frozen_fen"] = total_settle_frozen
        res["total_pending_settlement_frozen_cny"] = format_fen_cny(total_settle_frozen)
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

    # ------------------------------------------------------------------
    # Candidate Loaders & Core Lock Helper (Shared by Manual & Auto Match)
    # ------------------------------------------------------------------
    def _load_bid_tiers_map_in_tx(
        self, conn: sqlite3.Connection, buy_order_ids: list[str]
    ) -> dict[str, list[dict[str, int]]]:
        if not buy_order_ids:
            return {}
        placeholders = ",".join("?" for _ in buy_order_ids)
        rows = conn.execute(
            f"""
            SELECT buy_order_id, tier_index, min_remaining_s, limit_fen
            FROM buy_order_tiers
            WHERE buy_order_id IN ({placeholders})
            ORDER BY buy_order_id ASC, tier_index ASC
            """,
            buy_order_ids,
        ).fetchall()
        out: dict[str, list[dict[str, int]]] = {bid: [] for bid in buy_order_ids}
        for r in rows:
            out[r["buy_order_id"]].append(
                {
                    "tier_index": int(r["tier_index"]),
                    "min_remaining_s": int(r["min_remaining_s"]),
                    "limit_fen": int(r["limit_fen"]),
                }
            )
        return out

    def _load_compatible_open_asks_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        plan_id: str,
        contract_type: str,
        quantity_units: int,
        rule_version: str,
    ) -> tuple[list[dict[str, Any]], dict[str, sqlite3.Row]]:
        """Query OPEN sell orders using ACTUAL lot clauses (never frontend parameters)."""
        rows = conn.execute(
            """
            SELECT o.*,
                   l.plan_tier AS lot_plan_tier,
                   l.model_scope AS lot_model_scope,
                   l.shared_pool_key AS lot_shared_pool_key,
                   l.rule_version AS lot_rule_version,
                   l.cycle_id AS lot_cycle_id,
                   l.initial_units AS lot_initial_units,
                   l.seller_available_units AS lot_seller_available_units,
                   l.frozen_units AS lot_frozen_units,
                   l.buyer_user_id AS lot_buyer_user_id,
                   l.quota_expires_at_s AS lot_quota_expires_at_s,
                   p.name AS plan_name, p.unit_label,
                   u.display_name AS seller_name
            FROM sell_orders o
            JOIN quota_lots l ON l.lot_id = o.lot_id
            JOIN token_plans p ON p.plan_id = l.plan_id
            JOIN users u ON u.user_id = o.seller_user_id
            WHERE o.status = 'OPEN'
              AND l.plan_id = ?
              AND l.contract_type = ?
              AND o.quantity_units = ?
              AND l.rule_version = ?
            ORDER BY o.priority_seq ASC, o.order_id ASC
            """,
            (plan_id, contract_type, int(quantity_units), rule_version),
        ).fetchall()

        cands: list[dict[str, Any]] = []
        row_map: dict[str, sqlite3.Row] = {}
        for r in rows:
            oid = r["order_id"]
            row_map[oid] = r
            cands.append(
                {
                    "order_id": oid,
                    "lot_id": r["lot_id"],
                    "seller_user_id": r["seller_user_id"],
                    "plan_id": r["plan_id"],
                    "contract_type": r["contract_type"],
                    "quantity_units": int(r["quantity_units"]),
                    "plan_tier": r["lot_plan_tier"],
                    "model_scope": r["lot_model_scope"],
                    "shared_pool_key": r["lot_shared_pool_key"],
                    "rule_version": r["lot_rule_version"],
                    "status": r["status"],
                    "ask_price_fen": int(r["ask_price_fen"]),
                    "listing_expires_at_s": int(r["listing_expires_at_s"]),
                    "quota_expires_at_s": int(r["lot_quota_expires_at_s"]),
                    "seller_available_units": int(r["lot_seller_available_units"]),
                    "frozen_units": int(r["lot_frozen_units"]),
                    "has_buyer": r["lot_buyer_user_id"] is not None,
                    "priority_seq": int(r["priority_seq"]),
                }
            )
        return cands, row_map

    def _load_compatible_open_bids_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        plan_id: str,
        contract_type: str,
        quantity_units: int,
        rule_version: str,
    ) -> tuple[list[dict[str, Any]], dict[str, sqlite3.Row], dict[str, list[dict[str, int]]]]:
        rows = conn.execute(
            """
            SELECT b.*, p.name AS plan_name, p.unit_label, u.display_name AS buyer_name
            FROM buy_orders b
            JOIN token_plans p ON p.plan_id = b.plan_id
            JOIN users u ON u.user_id = b.buyer_user_id
            WHERE b.status = 'OPEN'
              AND b.plan_id = ?
              AND b.contract_type = ?
              AND b.quantity_units = ?
              AND b.rule_version = ?
            ORDER BY b.priority_seq ASC, b.buy_order_id ASC
            """,
            (plan_id, contract_type, int(quantity_units), rule_version),
        ).fetchall()

        ids = [r["buy_order_id"] for r in rows]
        tiers_map = self._load_bid_tiers_map_in_tx(conn, ids)
        cands: list[dict[str, Any]] = []
        row_map: dict[str, sqlite3.Row] = {}
        for r in rows:
            bid_id = r["buy_order_id"]
            row_map[bid_id] = r
            cands.append(
                {
                    "buy_order_id": bid_id,
                    "buyer_user_id": r["buyer_user_id"],
                    "plan_id": r["plan_id"],
                    "contract_type": r["contract_type"],
                    "quantity_units": int(r["quantity_units"]),
                    "plan_tier": r["plan_tier"],
                    "model_scope": r["model_scope"],
                    "shared_pool_key": r["shared_pool_key"],
                    "rule_version": r["rule_version"],
                    "status": r["status"],
                    "expires_at_s": int(r["expires_at_s"]),
                    "max_limit_fen": int(r["max_limit_fen"]),
                    "reserved_fen": int(r["reserved_fen"]),
                    "priority_seq": int(r["priority_seq"]),
                    "tiers": [
                        {"min_remaining_s": t["min_remaining_s"], "limit_fen": t["limit_fen"]}
                        for t in tiers_map[bid_id]
                    ],
                }
            )
        return cands, row_map, tiers_map

    def _lock_pair_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        sell_order_id: str,
        buyer_user_id: str,
        now_s: int,
        min_remaining_s: int,
        delivery_deadline_at_s: int,
        trade_price_fen: int,
        match_mode: str,
        taker_side: str,
        buy_order_id: str | None = None,
        reserved_fen: int = 0,
        effective_bid_fen: int | None = None,
        savings_fen: int = 0,
        matched_tier_index: int | None = None,
        matched_tier_min_remaining_s: int | None = None,
        matched_tier_limit_fen: int | None = None,
        actor_user_id: str | None = None,
    ) -> dict[str, Any]:
        """Shared transactional lock routine used by both legacy manual buy and v0.2 auto matching."""
        order = conn.execute("SELECT * FROM sell_orders WHERE order_id = ?", (sell_order_id,)).fetchone()
        if order is None:
            raise NotFoundError("ORDER_NOT_FOUND", f"未找到卖单: {sell_order_id}")
        if order["seller_user_id"] == buyer_user_id:
            raise ForbiddenError("SELF_TRADE_FORBIDDEN", "禁止自成交：买方不能购买自己挂出的卖单")
        if order["status"] != "OPEN":
            raise ConflictError("ORDER_NOT_OPEN", f"卖单 {sell_order_id} 当前状态为 {order['status']}，已被抢购或关闭")

        lot = conn.execute(
            """
            SELECT l.*, p.unit_label, p.name AS plan_name
            FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
            WHERE l.lot_id = ?
            """,
            (order["lot_id"],),
        ).fetchone()
        qty = int(order["quantity_units"])
        q_exp = int(lot["quota_expires_at_s"])
        ask_price_fen = int(order["ask_price_fen"])

        if int(lot["seller_available_units"]) != qty or int(lot["frozen_units"]) != 0 or lot["buyer_user_id"] is not None:
            raise ConflictError("LOT_STATE_CHANGED", "卖方批次可售额度已变化，无法锁定")
        if trade_price_fen <= 0:
            raise ValidationError("INVALID_PRICE", "成交价必须为正整数")

        # Atomically transition sell order OPEN -> LOCKED
        cur_sell = conn.execute(
            """
            UPDATE sell_orders
            SET status = 'LOCKED', locked_at_s = ?, updated_at_s = ?
            WHERE order_id = ? AND status = 'OPEN'
            """,
            (now_s, now_s, sell_order_id),
        )
        if cur_sell.rowcount != 1:
            raise ConflictError("CONCURRENT_ORDER_TAKEN", "卖单已被其他买家锁定")

        buyer_wallet = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (buyer_user_id,)).fetchone()
        refund_fen = 0

        if buy_order_id is not None:
            # Auto-match path: buyer already reserved M in wallets.frozen_fen; do NOT re-deduct P from available_fen!
            if reserved_fen < trade_price_fen:
                raise InvariantViolationError("买单预留资金低于锁定成交价", [f"M={reserved_fen} < P={trade_price_fen}"])
            if trade_price_fen < ask_price_fen or (effective_bid_fen is not None and trade_price_fen > effective_bid_fen):
                raise InvariantViolationError(
                    "成交价超出买卖交叉区间",
                    [f"A={ask_price_fen}, P={trade_price_fen}, B={effective_bid_fen}"],
                )
            cur_buy = conn.execute(
                """
                UPDATE buy_orders
                SET status = 'LOCKED', reserved_fen = 0, locked_at_s = ?, updated_at_s = ?
                WHERE buy_order_id = ? AND status = 'OPEN'
                """,
                (now_s, now_s, buy_order_id),
            )
            if cur_buy.rowcount != 1:
                raise ConflictError("CONCURRENT_BUY_ORDER_TAKEN", "买单已被其他卖单匹配或撤销")

            refund_fen = reserved_fen - trade_price_fen
            new_buyer_avail = int(buyer_wallet["available_fen"]) + refund_fen
            new_buyer_frozen = int(buyer_wallet["frozen_fen"]) - refund_fen
            if new_buyer_frozen < trade_price_fen:
                raise InvariantViolationError("买方冻结资金不足以覆盖交割锁定价", [f"frozen={new_buyer_frozen}, P={trade_price_fen}"])
            conn.execute(
                "UPDATE wallets SET available_fen = ?, frozen_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
                (new_buyer_avail, new_buyer_frozen, now_s, buyer_user_id),
            )
        else:
            # Legacy manual buy path: freeze P directly from buyer available_fen once.
            if int(buyer_wallet["available_fen"]) < trade_price_fen:
                raise ValidationError(
                    "INSUFFICIENT_FUNDS",
                    f"买方可用资金不足：需要 ¥{format_fen_cny(trade_price_fen)}，当前可用 ¥{format_fen_cny(int(buyer_wallet['available_fen']))}",
                )
            new_buyer_avail = int(buyer_wallet["available_fen"]) - trade_price_fen
            new_buyer_frozen = int(buyer_wallet["frozen_fen"]) + trade_price_fen
            conn.execute(
                "UPDATE wallets SET available_fen = ?, frozen_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
                (new_buyer_avail, new_buyer_frozen, now_s, buyer_user_id),
            )

        # Freeze seller quota whole package
        conn.execute(
            """
            UPDATE quota_lots
            SET seller_available_units = 0, frozen_units = ?, updated_at_epoch_s = ?
            WHERE lot_id = ?
            """,
            (qty, now_s, lot["lot_id"]),
        )

        trade_id = self._gen_id(conn, "TRD")
        settlement_id = self._gen_id(conn, "STL")
        eff_rem_s = max(0, q_exp - delivery_deadline_at_s)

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
                sell_order_id,
                lot["lot_id"],
                order["seller_user_id"],
                buyer_user_id,
                order["contract_type"],
                qty,
                trade_price_fen,
                int(min_remaining_s),
                now_s,
                delivery_deadline_at_s,
                q_exp,
                now_s,
            ),
        )

        conn.execute(
            """
            INSERT INTO trade_match_details (
                trade_id, sell_order_id, buy_order_id, match_mode, taker_side,
                matched_at_s, ask_price_at_match_fen, effective_bid_at_match_fen,
                locked_price_fen, buyer_max_reserved_fen, refunded_reserve_fen,
                savings_fen, effective_remaining_s, matched_tier_index,
                matched_tier_min_remaining_s, matched_tier_limit_fen,
                delivery_deadline_at_s, quota_expires_at_s, rule_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade_id,
                sell_order_id,
                buy_order_id,
                match_mode,
                taker_side,
                now_s,
                ask_price_fen,
                effective_bid_fen,
                trade_price_fen,
                reserved_fen if buy_order_id is not None else None,
                refund_fen,
                savings_fen,
                eff_rem_s,
                matched_tier_index,
                matched_tier_min_remaining_s,
                matched_tier_limit_fen,
                delivery_deadline_at_s,
                q_exp,
                lot["rule_version"],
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
                sell_order_id,
                lot["lot_id"],
                order["seller_user_id"],
                buyer_user_id,
                int(lot["initial_units"]),
                qty,
                lot["plan_tier"],
                lot["shared_pool_key"],
                lot["cycle_id"],
                lot["rule_version"],
                q_exp,
                delivery_deadline_at_s,
                trade_price_fen,
                now_s,
                now_s,
            ),
        )

        if buy_order_id is not None:
            self._log_ledger(
                conn,
                entry_type="CASH",
                action="MATCH_LOCK_FUNDS",
                user_id=buyer_user_id,
                counterparty_user_id=order["seller_user_id"],
                lot_id=lot["lot_id"],
                order_id=sell_order_id,
                trade_id=trade_id,
                settlement_id=settlement_id,
                delta_available=refund_fen,
                delta_frozen=-refund_fen,
                balance_available_after=new_buyer_avail,
                balance_frozen_after=new_buyer_frozen,
                unit_label="分",
                note=(
                    f"自动撮合买单 {buy_order_id} 与卖单 {sell_order_id}："
                    f"锁定成交价 ¥{format_fen_cny(trade_price_fen)}（保留待交割冻结），"
                    f"立即退回多余预留 ¥{format_fen_cny(refund_fen)}"
                ),
                sim_time_s=now_s,
            )
        else:
            self._log_ledger(
                conn,
                entry_type="CASH",
                action="FREEZE_BUY",
                user_id=buyer_user_id,
                counterparty_user_id=order["seller_user_id"],
                lot_id=lot["lot_id"],
                order_id=sell_order_id,
                trade_id=trade_id,
                settlement_id=settlement_id,
                delta_available=-trade_price_fen,
                delta_frozen=trade_price_fen,
                balance_available_after=new_buyer_avail,
                balance_frozen_after=new_buyer_frozen,
                unit_label="分",
                note=f"认购卖单 {sell_order_id} 冻结资金 ¥{format_fen_cny(trade_price_fen)}",
                sim_time_s=now_s,
            )

        self._log_ledger(
            conn,
            entry_type="QUOTA",
            action="FREEZE_SELL",
            user_id=order["seller_user_id"],
            counterparty_user_id=buyer_user_id,
            lot_id=lot["lot_id"],
            order_id=sell_order_id,
            trade_id=trade_id,
            settlement_id=settlement_id,
            delta_available=-qty,
            delta_frozen=qty,
            balance_available_after=0,
            balance_frozen_after=qty,
            unit_label=lot["unit_label"],
            note=f"卖单 {sell_order_id} 匹配锁定，冻结卖方额度 {format_quota_units(lot['contract_type'], qty)}",
            sim_time_s=now_s,
        )

        event_type = "ORDER_LOCKED" if buy_order_id is None else "ORDER_AUTO_MATCHED"
        summary = (
            f"买方 {buyer_user_id} 认购 {sell_order_id}（{lot['plan_name']} "
            f"{format_quota_units(lot['contract_type'], qty)}，¥{format_fen_cny(trade_price_fen)}），"
            f"最迟交割时间 D={format_beijing_display(delivery_deadline_at_s)}"
            if buy_order_id is None
            else (
                f"自动撮合成功（{match_mode}）：买单 {buy_order_id} × 卖单 {sell_order_id}，"
                f"锁定价 P=¥{format_fen_cny(trade_price_fen)}（A=¥{format_fen_cny(ask_price_fen)} / "
                f"B=¥{format_fen_cny(effective_bid_fen or trade_price_fen)}），退回预留 ¥{format_fen_cny(refund_fen)}，"
                f"D={format_beijing_display(delivery_deadline_at_s)}，R={eff_rem_s}秒"
            )
        )
        self._log_event(
            conn,
            event_type=event_type,
            actor_user_id=actor_user_id or buyer_user_id,
            order_id=sell_order_id,
            trade_id=trade_id,
            settlement_id=settlement_id,
            lot_id=lot["lot_id"],
            summary=summary,
            payload={
                "match_mode": match_mode,
                "taker_side": taker_side,
                "buy_order_id": buy_order_id,
                "sell_order_id": sell_order_id,
                "ask_price_fen": ask_price_fen,
                "effective_bid_fen": effective_bid_fen,
                "locked_price_fen": trade_price_fen,
                "refunded_reserve_fen": refund_fen,
                "savings_fen": savings_fen,
                "quantity_units": qty,
                "min_remaining_s": int(min_remaining_s),
                "delivery_deadline_at_s": delivery_deadline_at_s,
                "effective_remaining_s": eff_rem_s,
                "matched_tier_index": matched_tier_index,
                "matched_tier_min_remaining_s": matched_tier_min_remaining_s,
                "quota_expires_at_s": q_exp,
                "rule_version": lot["rule_version"],
            },
            sim_time_s=now_s,
        )

        return {
            "order_id": sell_order_id,
            "buy_order_id": buy_order_id,
            "trade_id": trade_id,
            "settlement_id": settlement_id,
            "lot_id": lot["lot_id"],
            "status": "PENDING_SETTLEMENT",
            "match_mode": match_mode,
            "taker_side": taker_side,
            "ask_price_fen": ask_price_fen,
            "effective_bid_fen": effective_bid_fen,
            "price_fen": trade_price_fen,
            "locked_price_fen": trade_price_fen,
            "refunded_reserve_fen": refund_fen,
            "savings_fen": savings_fen,
            "quantity_units": qty,
            "matched_tier_index": matched_tier_index,
            "matched_tier_min_remaining_s": matched_tier_min_remaining_s,
            "delivery_deadline_at_s": delivery_deadline_at_s,
            "delivery_deadline_display": format_beijing_display(delivery_deadline_at_s),
            "effective_remaining_s": eff_rem_s,
            "effective_remaining_minutes": eff_rem_s // 60,
            "quota_expires_at_s": q_exp,
            "quota_expires_display": format_beijing_display(q_exp),
            "buyer_available_fen": new_buyer_avail,
            "buyer_frozen_fen": new_buyer_frozen,
        }

    # ------------------------------------------------------------------
    # Settlement Cancellation & Event-Driven Clock Engine
    # ------------------------------------------------------------------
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

        # 1. Unfreeze buyer cash P ONCE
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

        # 3. Update settlement, trade, sell_order, and (if linked) buy_order to terminal states (NO auto re-listing!)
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

        match_row = conn.execute(
            "SELECT buy_order_id FROM trade_match_details WHERE trade_id = ?", (trade_id,)
        ).fetchone()
        linked_buy_id = match_row["buy_order_id"] if match_row else None
        if linked_buy_id:
            conn.execute(
                """
                UPDATE buy_orders
                SET status = ?, reserved_fen = 0, cancel_reason = ?, closed_at_s = ?, updated_at_s = ?
                WHERE buy_order_id = ?
                """,
                (final_status, failure_code, now_s, now_s, linked_buy_id),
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
                "buy_order_id": linked_buy_id,
                "buyer_refunded_fen": price_fen,
                "seller_unfrozen_units": frozen_units,
                "checks": checks,
            },
            sim_time_s=now_s,
        )

    def _find_next_event_time_in_tx(self, conn: sqlite3.Connection, target_s: int) -> int | None:
        """Discover the earliest key event timestamp <= target_s without per-second polling."""
        candidates: list[int] = []

        # 1. Pending settlement timeout at D + 1, or quota expiry E
        r1 = conn.execute(
            """
            SELECT MIN(delivery_deadline_at_s + 1) AS ts
            FROM settlements
            WHERE status = 'PENDING' AND (delivery_deadline_at_s + 1) <= ?
            """,
            (target_s,),
        ).fetchone()
        if r1 and r1["ts"] is not None:
            candidates.append(int(r1["ts"]))

        r1b = conn.execute(
            """
            SELECT MIN(expected_quota_expires_at_s) AS ts
            FROM settlements
            WHERE status = 'PENDING' AND expected_quota_expires_at_s <= ?
            """,
            (target_s,),
        ).fetchone()
        if r1b and r1b["ts"] is not None:
            candidates.append(int(r1b["ts"]))

        # 2. OPEN buy order expiry at Lb
        r2 = conn.execute(
            """
            SELECT MIN(expires_at_s) AS ts
            FROM buy_orders
            WHERE status = 'OPEN' AND expires_at_s <= ?
            """,
            (target_s,),
        ).fetchone()
        if r2 and r2["ts"] is not None:
            candidates.append(int(r2["ts"]))

        # 3. OPEN sell order expiry at min(Ls, E)
        r3 = conn.execute(
            """
            SELECT MIN(CASE WHEN listing_expires_at_s < quota_expires_at_s THEN listing_expires_at_s ELSE quota_expires_at_s END) AS ts
            FROM sell_orders
            WHERE status = 'OPEN' AND (listing_expires_at_s <= ? OR quota_expires_at_s <= ?)
            """,
            (target_s, target_s),
        ).fetchone()
        if r3 and r3["ts"] is not None:
            candidates.append(int(r3["ts"]))

        # 4. Quota lot expiry at E
        r4 = conn.execute(
            """
            SELECT MIN(quota_expires_at_s) AS ts
            FROM quota_lots
            WHERE (seller_available_units > 0 OR buyer_available_units > 0) AND quota_expires_at_s <= ?
            """,
            (target_s,),
        ).fetchone()
        if r4 and r4["ts"] is not None:
            candidates.append(int(r4["ts"]))

        # 5. Scheduled auto-markdown trigger at T
        r5 = conn.execute(
            """
            SELECT MIN(auto_markdown_trigger_at_s) AS ts
            FROM sell_orders
            WHERE status = 'OPEN' AND markdown_count = 0
              AND auto_markdown_trigger_at_s IS NOT NULL
              AND auto_markdown_trigger_at_s <= ?
            """,
            (target_s,),
        ).fetchone()
        if r5 and r5["ts"] is not None:
            candidates.append(int(r5["ts"]))

        return min(candidates) if candidates else None

    def _process_expirations_at_in_tx(
        self,
        conn: sqlite3.Connection,
        now_s: int,
        triggered: dict[str, list[dict[str, Any]]],
    ) -> None:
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
                    "at_s": now_s,
                }
            )

        # 2. Auto-expire OPEN buy orders where Lb <= now_s and release full reserve M
        expiring_bids = conn.execute(
            """
            SELECT * FROM buy_orders
            WHERE status = 'OPEN' AND expires_at_s <= ?
            ORDER BY priority_seq ASC, buy_order_id ASC
            """,
            (now_s,),
        ).fetchall()
        for bid in expiring_bids:
            bid_id = bid["buy_order_id"]
            buyer_id = bid["buyer_user_id"]
            res_fen = int(bid["reserved_fen"])
            conn.execute(
                """
                UPDATE buy_orders
                SET status = 'EXPIRED', reserved_fen = 0, cancel_reason = 'BUY_ORDER_EXPIRED',
                    closed_at_s = ?, updated_at_s = ?
                WHERE buy_order_id = ? AND status = 'OPEN'
                """,
                (now_s, now_s, bid_id),
            )
            w = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (buyer_id,)).fetchone()
            new_avail = int(w["available_fen"]) + res_fen
            new_frozen = int(w["frozen_fen"]) - res_fen
            conn.execute(
                "UPDATE wallets SET available_fen = ?, frozen_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
                (new_avail, new_frozen, now_s, buyer_id),
            )
            self._log_ledger(
                conn,
                entry_type="CASH",
                action="RELEASE_BID_EXPIRED",
                user_id=buyer_id,
                order_id=bid_id,
                delta_available=res_fen,
                delta_frozen=-res_fen,
                balance_available_after=new_avail,
                balance_frozen_after=new_frozen,
                unit_label="分",
                note=f"买单 {bid_id} 到达失效时刻 Lb，全额释放预留资金 ¥{format_fen_cny(res_fen)}",
                sim_time_s=now_s,
            )
            self._log_event(
                conn,
                event_type="BUY_ORDER_EXPIRED",
                actor_user_id="system",
                order_id=bid_id,
                summary=f"买单 {bid_id} 到达失效时刻 Lb，已过期并全额释放预留 ¥{format_fen_cny(res_fen)}",
                payload={"buy_order_id": bid_id, "buyer_user_id": buyer_id, "released_fen": res_fen},
                sim_time_s=now_s,
            )
            triggered["expired_buy_orders"].append(
                {"buy_order_id": bid_id, "buyer_user_id": buyer_id, "released_fen": res_fen, "at_s": now_s}
            )

        # 3. Auto-expire OPEN sell orders where Ls <= now_s or E <= now_s
        expiring_orders = conn.execute(
            """
            SELECT * FROM sell_orders
            WHERE status = 'OPEN' AND (listing_expires_at_s <= ? OR quota_expires_at_s <= ?)
            ORDER BY priority_seq ASC, order_id ASC
            """,
            (now_s, now_s),
        ).fetchall()
        for ord_row in expiring_orders:
            reason = "QUOTA_EXPIRED" if int(ord_row["quota_expires_at_s"]) <= now_s else "LISTING_EXPIRED"
            conn.execute(
                """
                UPDATE sell_orders
                SET status = 'EXPIRED', cancel_reason = ?, closed_at_s = ?, updated_at_s = ?
                WHERE order_id = ? AND status = 'OPEN'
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
            triggered["expired_orders"].append({"order_id": ord_row["order_id"], "reason": reason, "at_s": now_s})

        # 4. Auto-expire QuotaLots where E <= now_s and remaining available units > 0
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
                    "at_s": now_s,
                }
            )

    def _try_match_ask_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        order_id: str,
        now_s: int,
        match_mode: str,
        actor_user_id: str,
    ) -> dict[str, Any]:
        """Run C++20 incoming-ASK matcher against all compatible resting OPEN BIDs."""
        r = conn.execute(
            """
            SELECT o.*,
                   l.plan_tier AS lot_plan_tier,
                   l.model_scope AS lot_model_scope,
                   l.shared_pool_key AS lot_shared_pool_key,
                   l.rule_version AS lot_rule_version,
                   l.seller_available_units AS lot_seller_available_units,
                   l.frozen_units AS lot_frozen_units,
                   l.buyer_user_id AS lot_buyer_user_id,
                   l.quota_expires_at_s AS lot_quota_expires_at_s
            FROM sell_orders o
            JOIN quota_lots l ON l.lot_id = o.lot_id
            WHERE o.order_id = ?
            """,
            (order_id,),
        ).fetchone()
        if r is None or r["status"] != "OPEN":
            return {"matched": False, "match": None, "unmatched_reason": "卖单非挂单状态"}

        ask_cand = {
            "order_id": r["order_id"],
            "lot_id": r["lot_id"],
            "seller_user_id": r["seller_user_id"],
            "plan_id": r["plan_id"],
            "contract_type": r["contract_type"],
            "quantity_units": int(r["quantity_units"]),
            "plan_tier": r["lot_plan_tier"],
            "model_scope": r["lot_model_scope"],
            "shared_pool_key": r["lot_shared_pool_key"],
            "rule_version": r["lot_rule_version"],
            "status": r["status"],
            "ask_price_fen": int(r["ask_price_fen"]),
            "listing_expires_at_s": int(r["listing_expires_at_s"]),
            "quota_expires_at_s": int(r["lot_quota_expires_at_s"]),
            "seller_available_units": int(r["lot_seller_available_units"]),
            "frozen_units": int(r["lot_frozen_units"]),
            "has_buyer": r["lot_buyer_user_id"] is not None,
            "priority_seq": int(r["priority_seq"]),
        }

        bid_cands, bid_map, _ = self._load_compatible_open_bids_in_tx(
            conn,
            plan_id=r["plan_id"],
            contract_type=r["contract_type"],
            quantity_units=int(r["quantity_units"]),
            rule_version=r["lot_rule_version"],
        )
        decision = core.match_incoming_ask(now_s, ask_cand, bid_cands)
        if not decision["matched"]:
            return {
                "matched": False,
                "match": None,
                "unmatched_reason": decision["unmatched_reason"],
            }

        sel = decision["selected"]
        matched_bid = bid_map[sel["buy_order_id"]]
        lock_res = self._lock_pair_in_tx(
            conn,
            sell_order_id=order_id,
            buyer_user_id=matched_bid["buyer_user_id"],
            now_s=now_s,
            min_remaining_s=int(matched_bid["min_remaining_s"]),
            delivery_deadline_at_s=int(sel["delivery_deadline_at_s"]),
            trade_price_fen=int(sel["locked_price_fen"]),  # P = B (resting bid effective price)
            match_mode=match_mode,
            taker_side="ASK",
            buy_order_id=matched_bid["buy_order_id"],
            reserved_fen=int(matched_bid["reserved_fen"]),
            effective_bid_fen=int(sel["effective_bid_fen"]),
            savings_fen=int(sel["savings_fen"]),
            matched_tier_index=int(sel["matched_tier_index"]),
            matched_tier_min_remaining_s=int(sel["matched_tier_min_remaining_s"]),
            matched_tier_limit_fen=int(sel["effective_bid_fen"]),
            actor_user_id=actor_user_id,
        )
        return {"matched": True, "match": lock_res, "unmatched_reason": ""}

    def _process_markdowns_at_in_tx(
        self,
        conn: sqlite3.Connection,
        now_s: int,
        triggered: dict[str, list[dict[str, Any]]],
    ) -> None:
        # Process due markdowns in ORIGINAL priority_seq ASC, order_id ASC order
        due_rows = conn.execute(
            """
            SELECT * FROM sell_orders
            WHERE status = 'OPEN'
              AND markdown_count = 0
              AND auto_markdown_trigger_at_s IS NOT NULL
              AND auto_markdown_trigger_at_s <= ?
            ORDER BY priority_seq ASC, order_id ASC
            """,
            (now_s,),
        ).fetchall()

        for row in due_rows:
            oid = row["order_id"]
            old_price = int(row["ask_price_fen"])
            new_price = int(row["auto_markdown_price_fen"])
            old_seq = int(row["priority_seq"])
            new_seq = self._next_seq(conn)

            cur = conn.execute(
                """
                UPDATE sell_orders
                SET ask_price_fen = ?, priority_seq = ?, auto_markdown_triggered_at_s = ?,
                    markdown_count = 1, updated_at_s = ?
                WHERE order_id = ? AND status = 'OPEN' AND markdown_count = 0
                """,
                (new_price, new_seq, now_s, now_s, oid),
            )
            if cur.rowcount != 1:
                continue

            # Read-only projection of public resting bids at trigger time (for v0.3.1 markdown audit; zero matching change)
            lot_meta = conn.execute(
                "SELECT rule_version FROM quota_lots WHERE lot_id = ?",
                (row["lot_id"],),
            ).fetchone()
            bid_cands_md, _, _ = self._load_compatible_open_bids_in_tx(
                conn,
                plan_id=row["plan_id"],
                contract_type=row["contract_type"],
                quantity_units=int(row["quantity_units"]),
                rule_version=lot_meta["rule_version"] if lot_meta else "v2026.12",
            )
            proj_md = (
                core.project_bids_for_expiry(now_s, int(row["quota_expires_at_s"]), bid_cands_md)
                if bid_cands_md
                else []
            )
            elig_md = [p for p in proj_md if p["eligible"] and p["buyer_user_id"] != row["seller_user_id"]]
            best_bid_at_trigger = int(elig_md[0]["effective_bid_fen"]) if elig_md else 0
            best_r_at_trigger = int(elig_md[0]["effective_remaining_s"]) if elig_md else max(0, int(row["quota_expires_at_s"]) - (now_s + 600))

            match_out = self._try_match_ask_in_tx(
                conn,
                order_id=oid,
                now_s=now_s,
                match_mode="AUTO_MARKDOWN_TAKER",
                actor_user_id="system",
            )
            self._log_event(
                conn,
                event_type="ORDER_MARKDOWN_TRIGGERED",
                actor_user_id="system",
                order_id=oid,
                lot_id=row["lot_id"],
                summary=(
                    f"卖单 {oid} 触发临期自动降价：¥{format_fen_cny(old_price)} → ¥{format_fen_cny(new_price)}"
                    f"（重排队列序号 #{old_seq} → #{new_seq} 并立即尝试撮合）"
                ),
                payload={
                    "order_id": oid,
                    "seller_user_id": row["seller_user_id"],
                    "contract_type": row["contract_type"],
                    "original_ask_price_fen": int(row["original_ask_price_fen"]),
                    "previous_price_fen": old_price,
                    "new_price_fen": new_price,
                    "old_priority_seq": old_seq,
                    "new_priority_seq": new_seq,
                    "quota_expires_at_s": int(row["quota_expires_at_s"]),
                    "best_bid_at_trigger_fen": best_bid_at_trigger,
                    "effective_remaining_at_trigger_s": best_r_at_trigger,
                    "matched_immediately": bool(match_out["matched"]),
                    "matched_price_fen": int(match_out["match"]["locked_price_fen"]) if (match_out["matched"] and match_out["match"]) else None,
                    "unmatched_reason": str(match_out.get("unmatched_reason", "")),
                },
                sim_time_s=now_s,
            )
            triggered["triggered_markdowns"].append(
                {
                    "order_id": oid,
                    "seller_user_id": row["seller_user_id"],
                    "previous_price_fen": old_price,
                    "new_price_fen": new_price,
                    "new_priority_seq": new_seq,
                    "best_bid_at_trigger_fen": best_bid_at_trigger,
                    "effective_remaining_at_trigger_s": best_r_at_trigger,
                    "matched": match_out["matched"],
                    "unmatched_reason": str(match_out.get("unmatched_reason", "")),
                    "match": match_out["match"],
                    "at_s": now_s,
                }
            )
            if match_out["matched"] and match_out["match"] is not None:
                triggered["auto_matched_trades"].append(
                    {
                        "trade_id": match_out["match"]["trade_id"],
                        "settlement_id": match_out["match"]["settlement_id"],
                        "order_id": oid,
                        "buy_order_id": match_out["match"]["buy_order_id"],
                        "locked_price_fen": match_out["match"]["locked_price_fen"],
                        "delivery_deadline_at_s": match_out["match"]["delivery_deadline_at_s"],
                        "at_s": now_s,
                    }
                )

    def _parse_markdown_config(
        self,
        *,
        now_s: int,
        ask_price_fen: int,
        listing_expires_at_s: int,
        quota_expires_at_s: int,
        auto_markdown_lead_s: int | None = None,
        auto_markdown_trigger_at: str | int | None = None,
        auto_markdown_price_fen: int | None = None,
    ) -> tuple[int | None, int | None, int | None]:
        has_time = auto_markdown_lead_s is not None or (
            auto_markdown_trigger_at is not None and str(auto_markdown_trigger_at).strip() != ""
        )
        has_price = auto_markdown_price_fen is not None
        if not has_time and not has_price:
            return None, None, None
        if not has_time or not has_price:
            raise ValidationError("INVALID_MARKDOWN_CONFIG", "启用临期自动降价时必须同时提供触发时间/提前时长与目标新价")

        new_price = _require_strict_int(auto_markdown_price_fen, "auto_markdown_price_fen")
        if new_price <= 0 or new_price >= ask_price_fen:
            raise ValidationError("INVALID_MARKDOWN_PRICE", "临期降价目标价格必须满足 0 < 新价 < 原价")

        if auto_markdown_lead_s is not None:
            lead_s = _require_strict_int(auto_markdown_lead_s, "auto_markdown_lead_s")
            if lead_s <= 0:
                raise ValidationError("INVALID_MARKDOWN_TIME", "距到期提前降价时长必须为正整数秒")
            trigger_at_s = quota_expires_at_s - lead_s
        else:
            trigger_at_s = parse_beijing_time(auto_markdown_trigger_at)  # type: ignore[arg-type]
            lead_s = quota_expires_at_s - trigger_at_s

        if not (now_s < trigger_at_s < listing_expires_at_s <= quota_expires_at_s):
            raise ValidationError(
                "INVALID_MARKDOWN_TIME",
                f"临期降价触发时刻 T ({format_beijing_display(trigger_at_s)}) 必须严格满足 当前时间 < T < 卖单失效 Ls <= 原到期 E",
            )
        return lead_s, trigger_at_s, new_price

    # ------------------------------------------------------------------
    # Read / Query Endpoints
    # ------------------------------------------------------------------
    def get_system_state(self, active_user_id: str | None = None) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            state = conn.execute("SELECT * FROM market_state WHERE id = 1").fetchone()
            now_s = int(state["current_time_epoch_s"])
            open_bid_map, pending_settle_map, _ = self._frozen_breakdown_by_user_in_tx(conn)

            users_rows = conn.execute(
                """
                SELECT u.*, w.initial_fen, w.available_fen, w.frozen_fen
                FROM users u JOIN wallets w ON w.user_id = u.user_id
                ORDER BY CASE u.role WHEN 'BUYER' THEN 0 WHEN 'SELLER' THEN 1 ELSE 2 END, u.user_id
                """
            ).fetchall()
            users = []
            for r in users_rows:
                uid = r["user_id"]
                bid_f = open_bid_map.get(uid, 0)
                settle_f = pending_settle_map.get(uid, 0)
                users.append(
                    {
                        "user_id": uid,
                        "display_name": r["display_name"],
                        "role": r["role"],
                        "bio": r["bio"],
                        "initial_fen": int(r["initial_fen"]),
                        "available_fen": int(r["available_fen"]),
                        "frozen_fen": int(r["frozen_fen"]),
                        "open_bid_frozen_fen": bid_f,
                        "pending_settlement_frozen_fen": settle_f,
                        "available_cny": format_fen_cny(int(r["available_fen"])),
                        "frozen_cny": format_fen_cny(int(r["frozen_fen"])),
                        "open_bid_frozen_cny": format_fen_cny(bid_f),
                        "pending_settlement_frozen_cny": format_fen_cny(settle_f),
                    }
                )

            plans = [
                dict(r)
                for r in conn.execute("SELECT * FROM token_plans ORDER BY contract_type DESC, plan_id").fetchall()
            ]
            open_sell_count = int(conn.execute("SELECT COUNT(*) FROM sell_orders WHERE status = 'OPEN'").fetchone()[0])
            open_buy_count = int(conn.execute("SELECT COUNT(*) FROM buy_orders WHERE status = 'OPEN'").fetchone()[0])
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
                    "open_orders": open_sell_count,
                    "open_buy_orders": open_buy_count,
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

            book_input = [
                {
                    "order_id": r["order_id"],
                    "plan_id": r["plan_id"],
                    "contract_type": r["contract_type"],
                    "quantity_units": int(r["quantity_units"]),
                    "quota_expires_at_s": int(r["quota_expires_at_s"]),
                    "ask_price_fen": int(r["ask_price_fen"]),
                    "created_at_ms": int(r["created_at_ms"]),
                    "priority_seq": int(r["priority_seq"]),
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

                auto_md = None
                if r["auto_markdown_trigger_at_s"] is not None:
                    auto_md = {
                        "lead_s": int(r["auto_markdown_lead_s"]),
                        "lead_minutes": int(r["auto_markdown_lead_s"]) // 60,
                        "trigger_at_s": int(r["auto_markdown_trigger_at_s"]),
                        "trigger_display": format_beijing_display(int(r["auto_markdown_trigger_at_s"])),
                        "original_price_fen": int(r["original_ask_price_fen"]),
                        "original_price_cny": format_fen_cny(int(r["original_ask_price_fen"])),
                        "target_price_fen": int(r["auto_markdown_price_fen"]),
                        "target_price_cny": format_fen_cny(int(r["auto_markdown_price_fen"])),
                        "triggered": int(r["markdown_count"]) > 0,
                        "triggered_at_s": r["auto_markdown_triggered_at_s"],
                    }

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
                        "original_ask_price_fen": int(r["original_ask_price_fen"]),
                        "original_ask_price_cny": format_fen_cny(int(r["original_ask_price_fen"])),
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
                        "priority_seq": int(r["priority_seq"]),
                        "scenario_tag": r["scenario_tag"],
                        "spec_key": meta["spec_key"],
                        "spec_rank": meta["spec_rank"],
                        "priority_index": order_index[oid],
                        "auto_markdown": auto_md,
                        "valuation": val,
                    }
                )

            if sort_by == "price_asc":
                items.sort(key=lambda x: (x["ask_price_fen"], x["priority_seq"], x["order_id"]))
            elif sort_by == "profit_desc":
                items.sort(key=lambda x: (-x["valuation"]["expected_profit_fen"], x["ask_price_fen"], x["order_id"]))
            elif sort_by == "expiry_asc":
                items.sort(key=lambda x: (x["quota_expires_at_s"], x["ask_price_fen"], x["priority_seq"], x["order_id"]))
            else:
                items.sort(key=lambda x: x["priority_index"])

            return {
                "clock_epoch_s": now_s,
                "clock_display": format_beijing_display(now_s),
                "count": len(items),
                "orders": items,
            }

    def get_cross_expiry_book(
        self,
        *,
        plan_id: str | None = None,
        quantity_units: int | None = None,
        reference_expiry_at: str | int | None = None,
    ) -> dict[str, Any]:
        """Return real OPEN asks plus OPEN bids projected at one specific reference expiry E."""
        with self.db.read_tx() as conn:
            now_s = self._get_now(conn)

            # Collect distinct instruments from open asks, open bids, and preset defaults
            inst_rows = conn.execute(
                """
                SELECT DISTINCT plan_id, quantity_units FROM sell_orders WHERE status = 'OPEN'
                UNION
                SELECT DISTINCT plan_id, quantity_units FROM buy_orders WHERE status = 'OPEN'
                UNION
                SELECT DISTINCT plan_id, initial_units AS quantity_units FROM quota_lots
                """
            ).fetchall()
            plans_map = {
                r["plan_id"]: dict(r)
                for r in conn.execute("SELECT * FROM token_plans ORDER BY contract_type DESC, plan_id").fetchall()
            }

            available_instruments = []
            seen_inst: set[tuple[str, int]] = set()
            for r in inst_rows:
                pid = r["plan_id"]
                qty = int(r["quantity_units"])
                if pid in plans_map and (pid, qty) not in seen_inst:
                    seen_inst.add((pid, qty))
                    p = plans_map[pid]
                    available_instruments.append(
                        {
                            "plan_id": pid,
                            "plan_name": p["name"],
                            "contract_type": p["contract_type"],
                            "quantity_units": qty,
                            "quantity_display": format_quota_units(p["contract_type"], qty),
                            "rule_version": p["rule_version"],
                        }
                    )
            available_instruments.sort(key=lambda x: (0 if x["plan_id"] == "PLAN-PRO100-WEEKLY" else 1, x["plan_id"], -x["quantity_units"]))

            selected_plan_id = plan_id or (available_instruments[0]["plan_id"] if available_instruments else "PLAN-PRO100-WEEKLY")
            if selected_plan_id not in plans_map:
                raise NotFoundError("PLAN_NOT_FOUND", f"未找到套餐产品: {selected_plan_id}")
            plan = plans_map[selected_plan_id]

            if quantity_units is not None:
                selected_qty = int(quantity_units)
            else:
                matching_inst = [x for x in available_instruments if x["plan_id"] == selected_plan_id]
                selected_qty = matching_inst[0]["quantity_units"] if matching_inst else (3000 if plan["contract_type"] == "WEEKLY" else 6000)

            ask_cands, ask_map = self._load_compatible_open_asks_in_tx(
                conn,
                plan_id=selected_plan_id,
                contract_type=plan["contract_type"],
                quantity_units=selected_qty,
                rule_version=plan["rule_version"],
            )
            bid_cands, bid_map, tiers_map = self._load_compatible_open_bids_in_tx(
                conn,
                plan_id=selected_plan_id,
                contract_type=plan["contract_type"],
                quantity_units=selected_qty,
                rule_version=plan["rule_version"],
            )

            # Distinct reference expiry suggestions from open asks + lots
            ref_expiries_set: set[int] = {int(c["quota_expires_at_s"]) for c in ask_cands}
            for lr in conn.execute(
                "SELECT DISTINCT quota_expires_at_s FROM quota_lots WHERE plan_id = ? AND quota_expires_at_s > ?",
                (selected_plan_id, now_s),
            ).fetchall():
                ref_expiries_set.add(int(lr["quota_expires_at_s"]))
            if not ref_expiries_set:
                ref_expiries_set.add(now_s + 4 * 3600 + 600)
            ref_expiries = sorted(ref_expiries_set)

            if reference_expiry_at is not None and str(reference_expiry_at).strip() != "":
                ref_exp_s = parse_beijing_time(reference_expiry_at)
            else:
                # Default to latest open ask expiry if present so multi-tier curves are immediately visible
                ref_exp_s = ref_expiries[-1]

            # Rank asks via C++20 for spec_rank preservation
            rank_in = [
                {
                    "order_id": c["order_id"],
                    "plan_id": c["plan_id"],
                    "contract_type": c["contract_type"],
                    "quantity_units": c["quantity_units"],
                    "quota_expires_at_s": c["quota_expires_at_s"],
                    "ask_price_fen": c["ask_price_fen"],
                    "created_at_ms": int(ask_map[c["order_id"]]["created_at_ms"]),
                    "priority_seq": c["priority_seq"],
                }
                for c in ask_cands
            ]
            ranked = {x["order_id"]: x for x in (core.rank_sell_orders(rank_in) if rank_in else [])}

            asks_out = []
            for c in sorted(ask_cands, key=lambda x: (x["ask_price_fen"], x["quota_expires_at_s"], x["priority_seq"], x["order_id"])):
                r = ask_map[c["order_id"]]
                auto_md = None
                if r["auto_markdown_trigger_at_s"] is not None:
                    auto_md = {
                        "lead_s": int(r["auto_markdown_lead_s"]),
                        "trigger_at_s": int(r["auto_markdown_trigger_at_s"]),
                        "trigger_display": format_beijing_display(int(r["auto_markdown_trigger_at_s"])),
                        "original_price_fen": int(r["original_ask_price_fen"]),
                        "target_price_fen": int(r["auto_markdown_price_fen"]),
                        "target_price_cny": format_fen_cny(int(r["auto_markdown_price_fen"])),
                        "triggered": int(r["markdown_count"]) > 0,
                    }
                asks_out.append(
                    {
                        "order_id": r["order_id"],
                        "lot_id": r["lot_id"],
                        "seller_user_id": r["seller_user_id"],
                        "seller_name": r["seller_name"],
                        "ask_price_fen": int(r["ask_price_fen"]),
                        "ask_price_cny": format_fen_cny(int(r["ask_price_fen"])),
                        "original_ask_price_fen": int(r["original_ask_price_fen"]),
                        "quota_expires_at_s": int(r["lot_quota_expires_at_s"]),
                        "quota_expires_display": format_beijing_display(int(r["lot_quota_expires_at_s"])),
                        "quota_expires_short": format_beijing_short(int(r["lot_quota_expires_at_s"])),
                        "listing_expires_at_s": int(r["listing_expires_at_s"]),
                        "listing_expires_display": format_beijing_display(int(r["listing_expires_at_s"])),
                        "remaining_s": max(0, int(r["lot_quota_expires_at_s"]) - now_s),
                        "remaining_display": format_duration_zh(max(0, int(r["lot_quota_expires_at_s"]) - now_s)),
                        "cycle_id": r["lot_cycle_id"],
                        "rule_version": r["lot_rule_version"],
                        "priority_seq": int(r["priority_seq"]),
                        "spec_rank": ranked[r["order_id"]]["spec_rank"],
                        "auto_markdown": auto_md,
                    }
                )

            projected = core.project_bids_for_expiry(now_s, ref_exp_s, bid_cands) if bid_cands else []
            bids_out = []
            for p_entry in projected:
                b_row = bid_map[p_entry["buy_order_id"]]
                bids_out.append(
                    {
                        **p_entry,
                        "buyer_name": b_row["buyer_name"],
                        "effective_bid_cny": format_fen_cny(int(p_entry["effective_bid_fen"])) if p_entry["eligible"] else "-",
                        "max_limit_cny": format_fen_cny(int(p_entry["max_limit_fen"])),
                        "delivery_deadline_display": (
                            format_beijing_display(int(p_entry["delivery_deadline_at_s"]))
                            if int(p_entry["delivery_deadline_at_s"]) > 0
                            else "-"
                        ),
                        "effective_remaining_display": format_duration_zh(int(p_entry["effective_remaining_s"])),
                        "expires_display": format_beijing_display(int(p_entry["expires_at_s"])),
                        "tiers": [
                            {
                                **t,
                                "min_remaining_display": format_duration_zh(t["min_remaining_s"]),
                                "limit_cny": format_fen_cny(t["limit_fen"]),
                            }
                            for t in tiers_map[p_entry["buy_order_id"]]
                        ],
                    }
                )

            return {
                "clock_epoch_s": now_s,
                "clock_display": format_beijing_display(now_s),
                "instrument": {
                    "plan_id": selected_plan_id,
                    "plan_name": plan["name"],
                    "contract_type": plan["contract_type"],
                    "plan_tier": plan["plan_tier"],
                    "model_scope": plan["model_scope"],
                    "shared_pool_key": plan["shared_pool_key"],
                    "rule_version": plan["rule_version"],
                    "unit_label": plan["unit_label"],
                    "quantity_units": selected_qty,
                    "quantity_display": format_quota_units(plan["contract_type"], selected_qty),
                    "token_equiv_reference": selected_qty * int(plan["token_equiv_per_unit"]),
                },
                "available_instruments": available_instruments,
                "reference_expiry_at_s": ref_exp_s,
                "reference_expiry_iso": format_beijing_iso(ref_exp_s),
                "reference_expiry_display": format_beijing_display(ref_exp_s),
                "reference_expiries": [
                    {
                        "epoch_s": ts,
                        "iso": format_beijing_iso(ts),
                        "display": format_beijing_display(ts),
                        "short": format_beijing_short(ts),
                    }
                    for ts in ref_expiries
                ],
                "asks": asks_out,
                "bids_for_reference_expiry": bids_out,
                "eligible_bid_count_for_reference_expiry": sum(1 for b in bids_out if b["eligible"]),
                "total_open_bid_count": len(bids_out),
                "disclaimer": "多档买单在单一参考到期时刻视图中仅计一次；不同到期时刻下的有效买量不可相加，不虚构跨期唯一买一/卖一或统一价差。",
            }

    def _query_buy_orders_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        user_id: str | None = None,
        status: str | None = None,
        plan_id: str | None = None,
    ) -> list[dict[str, Any]]:
        where = []
        params: list[Any] = []
        if user_id:
            where.append("b.buyer_user_id = ?")
            params.append(user_id)
        if status:
            where.append("b.status = ?")
            params.append(status.upper())
        if plan_id:
            where.append("b.plan_id = ?")
            params.append(plan_id)

        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        rows = conn.execute(
            f"""
            SELECT b.*, p.name AS plan_name, p.unit_label, u.display_name AS buyer_name,
                   tmd.trade_id AS matched_trade_id,
                   tmd.sell_order_id AS matched_sell_order_id,
                   tmd.locked_price_fen AS matched_locked_price_fen,
                   tmd.effective_bid_at_match_fen AS matched_effective_bid_fen,
                   tmd.ask_price_at_match_fen AS matched_ask_price_fen,
                   tmd.refunded_reserve_fen AS matched_refunded_reserve_fen,
                   tmd.savings_fen AS matched_savings_fen,
                   tmd.effective_remaining_s AS matched_effective_remaining_s,
                   tmd.matched_tier_index,
                   tmd.matched_tier_min_remaining_s,
                   tmd.delivery_deadline_at_s AS matched_delivery_deadline_at_s,
                   tmd.quota_expires_at_s AS matched_quota_expires_at_s,
                   tmd.taker_side AS matched_taker_side,
                   s.settlement_id AS matched_settlement_id,
                   s.status AS matched_settlement_status
            FROM buy_orders b
            JOIN token_plans p ON p.plan_id = b.plan_id
            JOIN users u ON u.user_id = b.buyer_user_id
            LEFT JOIN trade_match_details tmd ON tmd.buy_order_id = b.buy_order_id
            LEFT JOIN settlements s ON s.trade_id = tmd.trade_id
            {where_sql}
            ORDER BY b.updated_at_s DESC, b.priority_seq DESC
            """,
            params,
        ).fetchall()

        ids = [r["buy_order_id"] for r in rows]
        tiers_map = self._load_bid_tiers_map_in_tx(conn, ids)
        items = []
        for r in rows:
            bid_id = r["buy_order_id"]
            ctype = r["contract_type"]
            match_info = None
            if r["matched_trade_id"]:
                match_info = {
                    "trade_id": r["matched_trade_id"],
                    "settlement_id": r["matched_settlement_id"],
                    "settlement_status": r["matched_settlement_status"],
                    "sell_order_id": r["matched_sell_order_id"],
                    "locked_price_fen": int(r["matched_locked_price_fen"]),
                    "locked_price_cny": format_fen_cny(int(r["matched_locked_price_fen"])),
                    "effective_bid_fen": int(r["matched_effective_bid_fen"]),
                    "ask_price_fen": int(r["matched_ask_price_fen"]),
                    "refunded_reserve_fen": int(r["matched_refunded_reserve_fen"]),
                    "savings_fen": int(r["matched_savings_fen"]),
                    "effective_remaining_s": int(r["matched_effective_remaining_s"]),
                    "matched_tier_index": r["matched_tier_index"],
                    "matched_tier_min_remaining_s": r["matched_tier_min_remaining_s"],
                    "delivery_deadline_display": format_beijing_display(int(r["matched_delivery_deadline_at_s"])),
                    "quota_expires_display": format_beijing_display(int(r["matched_quota_expires_at_s"])),
                    "taker_side": r["matched_taker_side"],
                }

            items.append(
                {
                    "buy_order_id": bid_id,
                    "buyer_user_id": r["buyer_user_id"],
                    "buyer_name": r["buyer_name"],
                    "plan_id": r["plan_id"],
                    "plan_name": r["plan_name"],
                    "contract_type": ctype,
                    "plan_tier": r["plan_tier"],
                    "shared_pool_key": r["shared_pool_key"],
                    "model_scope": r["model_scope"],
                    "rule_version": r["rule_version"],
                    "quantity_units": int(r["quantity_units"]),
                    "quantity_display": format_quota_units(ctype, int(r["quantity_units"])),
                    "min_remaining_s": int(r["min_remaining_s"]),
                    "min_remaining_display": format_duration_zh(int(r["min_remaining_s"])),
                    "max_limit_fen": int(r["max_limit_fen"]),
                    "max_limit_cny": format_fen_cny(int(r["max_limit_fen"])),
                    "reserved_fen": int(r["reserved_fen"]),
                    "reserved_cny": format_fen_cny(int(r["reserved_fen"])),
                    "expires_at_s": int(r["expires_at_s"]),
                    "expires_display": format_beijing_display(int(r["expires_at_s"])),
                    "status": r["status"],
                    "cancel_reason": r["cancel_reason"],
                    "priority_seq": int(r["priority_seq"]),
                    "created_at_s": int(r["created_at_s"]),
                    "created_display": format_beijing_display(int(r["created_at_s"])),
                    "can_cancel": r["status"] == "OPEN" and (user_id is None or r["buyer_user_id"] == user_id),
                    "tiers": [
                        {
                            **t,
                            "min_remaining_display": format_duration_zh(t["min_remaining_s"]),
                            "limit_cny": format_fen_cny(t["limit_fen"]),
                        }
                        for t in tiers_map[bid_id]
                    ],
                    "match": match_info,
                }
            )
        return items

    def list_buy_orders(
        self,
        *,
        user_id: str | None = None,
        status: str | None = None,
        plan_id: str | None = None,
    ) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            now_s = self._get_now(conn)
            items = self._query_buy_orders_in_tx(conn, user_id=user_id, status=status, plan_id=plan_id)
            return {"clock_epoch_s": now_s, "count": len(items), "buy_orders": items}

    def preview_buy_order(
        self,
        *,
        actor_user_id: str,
        plan_id: str,
        quantity_units: Any,
        expires_at: str | int,
        tiers: Any,
    ) -> dict[str, Any]:
        """Read-only preview of an incoming BID: no freeze, no DB write, no sequence consumption."""
        qty = _require_strict_int(quantity_units, "quantity_units")
        if qty <= 0:
            raise ValidationError("INVALID_QUANTITY", "买单数量必须为正整数")
        clean_tiers, min_rem_s, max_lim_fen = _validate_and_normalize_tiers(tiers)

        with self.db.read_tx() as conn:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            plan = conn.execute("SELECT * FROM token_plans WHERE plan_id = ?", (plan_id,)).fetchone()
            if plan is None:
                raise NotFoundError("PLAN_NOT_FOUND", f"未找到套餐产品: {plan_id}")
            if plan["contract_type"] == "WEEKLY" and qty > int(plan["cycle_total_units"]):
                raise ValidationError("EXCEEDS_CYCLE_CAP", "周订阅数量不能超过整周期上限 100 pp (10000 bp)")

            lb_s = parse_beijing_time(expires_at)
            if lb_s <= now_s:
                raise ValidationError("EXPIRED_BUY_ORDER", "买单失效时刻 Lb 必须晚于当前模拟时间")

            wallet = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (actor_user_id,)).fetchone()
            avail_fen = int(wallet["available_fen"])
            sufficient_funds = avail_fen >= max_lim_fen

            bid_cand = {
                "buy_order_id": "PREVIEW-BID",
                "buyer_user_id": actor_user_id,
                "plan_id": plan["plan_id"],
                "contract_type": plan["contract_type"],
                "quantity_units": qty,
                "plan_tier": plan["plan_tier"],
                "model_scope": plan["model_scope"],
                "shared_pool_key": plan["shared_pool_key"],
                "rule_version": plan["rule_version"],
                "status": "OPEN",
                "expires_at_s": lb_s,
                "max_limit_fen": max_lim_fen,
                "reserved_fen": max_lim_fen,
                "priority_seq": 0,
                "tiers": clean_tiers,
            }

            ask_cands, ask_map = self._load_compatible_open_asks_in_tx(
                conn,
                plan_id=plan["plan_id"],
                contract_type=plan["contract_type"],
                quantity_units=qty,
                rule_version=plan["rule_version"],
            )
            decision = core.match_incoming_bid(now_s, bid_cand, ask_cands)

            enriched_cands = []
            for rank_idx, c in enumerate(decision["candidates"], start=1):
                a_row = ask_map[c["order_id"]]
                enriched_cands.append(
                    {
                        **c,
                        "rank": rank_idx,
                        "seller_user_id": a_row["seller_user_id"],
                        "seller_name": a_row["seller_name"],
                        "cycle_id": a_row["lot_cycle_id"],
                        "quota_expires_display": format_beijing_display(int(c["quota_expires_at_s"])),
                        "delivery_deadline_display": (
                            format_beijing_display(int(c["delivery_deadline_at_s"]))
                            if int(c["delivery_deadline_at_s"]) > 0
                            else "-"
                        ),
                        "effective_remaining_display": format_duration_zh(int(c["effective_remaining_s"])),
                        "effective_bid_cny": format_fen_cny(int(c["effective_bid_fen"])),
                        "ask_price_cny": format_fen_cny(int(c["ask_price_fen"])),
                        "savings_cny": format_fen_cny(int(c["savings_fen"])),
                        "locked_price_cny": format_fen_cny(int(c["locked_price_fen"])) if c["eligible"] else "-",
                    }
                )

            selected_enriched = next((x for x in enriched_cands if x["eligible"]), None) if decision["matched"] else None
            return {
                "preview": True,
                "clock_epoch_s": now_s,
                "clock_display": format_beijing_display(now_s),
                "plan_id": plan["plan_id"],
                "plan_name": plan["name"],
                "contract_type": plan["contract_type"],
                "quantity_units": qty,
                "quantity_display": format_quota_units(plan["contract_type"], qty),
                "token_equiv_reference": qty * int(plan["token_equiv_per_unit"]),
                "expires_at_s": lb_s,
                "expires_display": format_beijing_display(lb_s),
                "min_remaining_s": min_rem_s,
                "max_limit_fen": max_lim_fen,
                "max_limit_cny": format_fen_cny(max_lim_fen),
                "buyer_available_fen": avail_fen,
                "buyer_available_cny": format_fen_cny(avail_fen),
                "sufficient_funds": sufficient_funds,
                "matched": bool(decision["matched"]),
                "selected": selected_enriched,
                "candidates": enriched_cands,
                "unmatched_reason": (
                    f"买方可用余额不足（需预留 ¥{format_fen_cny(max_lim_fen)}，当前可用 ¥{format_fen_cny(avail_fen)}）"
                    if not sufficient_funds
                    else decision["unmatched_reason"]
                ),
            }

    def preview_sell_order(
        self,
        *,
        actor_user_id: str,
        lot_id: str,
        ask_price_fen: Any,
        listing_expires_at: str | int | None = None,
        auto_markdown_lead_s: Any = None,
        auto_markdown_trigger_at: str | int | None = None,
        auto_markdown_price_fen: Any = None,
    ) -> dict[str, Any]:
        """Read-only preview of an incoming ASK: no freeze, no DB write, no sequence consumption."""
        ask_fen = _require_strict_int(ask_price_fen, "ask_price_fen")
        if ask_fen <= 0 or ask_fen > MAX_ORDER_PRICE_FEN:
            raise ValidationError("INVALID_PRICE", "挂牌整包售价必须为正整数分且在合法范围内")

        with self.db.read_tx() as conn:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            lot = conn.execute(
                """
                SELECT l.*, p.name AS plan_name, p.unit_label
                FROM quota_lots l JOIN token_plans p ON p.plan_id = l.plan_id
                WHERE l.lot_id = ?
                """,
                (lot_id,),
            ).fetchone()
            if lot is None:
                raise NotFoundError("LOT_NOT_FOUND", f"未找到额度批次: {lot_id}")
            if lot["buyer_user_id"] == actor_user_id:
                raise ForbiddenError("RESALE_FORBIDDEN", "第一版暂不支持二次转售")
            if lot["seller_user_id"] != actor_user_id:
                raise ForbiddenError("NOT_LOT_OWNER", "越权操作：仅原持有卖方可挂牌出售该批次")

            q_exp = int(lot["quota_expires_at_s"])
            if now_s >= q_exp:
                raise ValidationError("QUOTA_EXPIRED", "该额度批次已到期，禁止挂牌交易")
            qty = int(lot["seller_available_units"])
            if qty <= 0 or int(lot["frozen_units"]) > 0 or lot["buyer_user_id"] is not None:
                raise ConflictError("LOT_UNAVAILABLE", "该批次无可用卖方余量或已售出")

            if listing_expires_at is None or str(listing_expires_at).strip() == "":
                l_exp = max(now_s + 60, min(q_exp, now_s + 4 * 3600))
                if l_exp > q_exp:
                    l_exp = q_exp
            else:
                l_exp = parse_beijing_time(listing_expires_at)

            if l_exp <= now_s:
                raise ValidationError("INVALID_LISTING_EXPIRY", "报价失效时间 Ls 必须晚于当前模拟时间")
            if l_exp > q_exp:
                raise ValidationError("INVALID_LISTING_EXPIRY", "报价失效时间 Ls 不能晚于原套餐到期时间 E")

            lead_s, trigger_at_s, md_price_fen = self._parse_markdown_config(
                now_s=now_s,
                ask_price_fen=ask_fen,
                listing_expires_at_s=l_exp,
                quota_expires_at_s=q_exp,
                auto_markdown_lead_s=auto_markdown_lead_s,
                auto_markdown_trigger_at=auto_markdown_trigger_at,
                auto_markdown_price_fen=auto_markdown_price_fen,
            )

            ask_cand = {
                "order_id": "PREVIEW-ASK",
                "lot_id": lot_id,
                "seller_user_id": actor_user_id,
                "plan_id": lot["plan_id"],
                "contract_type": lot["contract_type"],
                "quantity_units": qty,
                "plan_tier": lot["plan_tier"],
                "model_scope": lot["model_scope"],
                "shared_pool_key": lot["shared_pool_key"],
                "rule_version": lot["rule_version"],
                "status": "OPEN",
                "ask_price_fen": ask_fen,
                "listing_expires_at_s": l_exp,
                "quota_expires_at_s": q_exp,
                "seller_available_units": qty,
                "frozen_units": 0,
                "has_buyer": False,
                "priority_seq": 0,
            }
            bid_cands, bid_map, _ = self._load_compatible_open_bids_in_tx(
                conn,
                plan_id=lot["plan_id"],
                contract_type=lot["contract_type"],
                quantity_units=qty,
                rule_version=lot["rule_version"],
            )
            decision = core.match_incoming_ask(now_s, ask_cand, bid_cands)

            enriched_cands = []
            for rank_idx, c in enumerate(decision["candidates"], start=1):
                b_row = bid_map[c["buy_order_id"]]
                enriched_cands.append(
                    {
                        **c,
                        "rank": rank_idx,
                        "buyer_user_id": b_row["buyer_user_id"],
                        "buyer_name": b_row["buyer_name"],
                        "max_limit_fen": int(b_row["max_limit_fen"]),
                        "max_limit_cny": format_fen_cny(int(b_row["max_limit_fen"])),
                        "delivery_deadline_display": (
                            format_beijing_display(int(c["delivery_deadline_at_s"]))
                            if int(c["delivery_deadline_at_s"]) > 0
                            else "-"
                        ),
                        "effective_remaining_display": format_duration_zh(int(c["effective_remaining_s"])),
                        "effective_bid_cny": format_fen_cny(int(c["effective_bid_fen"])),
                        "ask_price_cny": format_fen_cny(int(c["ask_price_fen"])),
                        "savings_cny": format_fen_cny(int(c["savings_fen"])),
                        "locked_price_cny": format_fen_cny(int(c["locked_price_fen"])) if c["eligible"] else "-",
                    }
                )
            selected_enriched = next((x for x in enriched_cands if x["eligible"]), None) if decision["matched"] else None
            return {
                "preview": True,
                "clock_epoch_s": now_s,
                "clock_display": format_beijing_display(now_s),
                "lot_id": lot_id,
                "plan_id": lot["plan_id"],
                "plan_name": lot["plan_name"],
                "contract_type": lot["contract_type"],
                "quantity_units": qty,
                "quantity_display": format_quota_units(lot["contract_type"], qty),
                "ask_price_fen": ask_fen,
                "ask_price_cny": format_fen_cny(ask_fen),
                "listing_expires_at_s": l_exp,
                "listing_expires_display": format_beijing_display(l_exp),
                "quota_expires_at_s": q_exp,
                "quota_expires_display": format_beijing_display(q_exp),
                "auto_markdown": (
                    {
                        "lead_s": lead_s,
                        "trigger_at_s": trigger_at_s,
                        "trigger_display": format_beijing_display(trigger_at_s),
                        "original_price_fen": ask_fen,
                        "target_price_fen": md_price_fen,
                        "target_price_cny": format_fen_cny(md_price_fen),
                    }
                    if trigger_at_s is not None and md_price_fen is not None
                    else None
                ),
                "matched": bool(decision["matched"]),
                "selected": selected_enriched,
                "candidates": enriched_cands,
                "unmatched_reason": decision["unmatched_reason"],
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
                        "resale_blocked_reason": "第一版/v0.2 暂不支持二次转售" if is_buyer else "",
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
                auto_md = None
                if r["auto_markdown_trigger_at_s"] is not None:
                    auto_md = {
                        "lead_s": int(r["auto_markdown_lead_s"]),
                        "trigger_at_s": int(r["auto_markdown_trigger_at_s"]),
                        "trigger_display": format_beijing_display(int(r["auto_markdown_trigger_at_s"])),
                        "original_price_fen": int(r["original_ask_price_fen"]),
                        "original_price_cny": format_fen_cny(int(r["original_ask_price_fen"])),
                        "target_price_fen": int(r["auto_markdown_price_fen"]),
                        "target_price_cny": format_fen_cny(int(r["auto_markdown_price_fen"])),
                        "triggered": int(r["markdown_count"]) > 0,
                    }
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
                    "original_ask_price_fen": int(r["original_ask_price_fen"]),
                    "original_ask_price_cny": format_fen_cny(int(r["original_ask_price_fen"])),
                    "listing_expires_at_s": int(r["listing_expires_at_s"]),
                    "listing_expires_display": format_beijing_display(int(r["listing_expires_at_s"])),
                    "quota_expires_at_s": int(r["quota_expires_at_s"]),
                    "quota_expires_display": format_beijing_display(int(r["quota_expires_at_s"])),
                    "status": r["status"],
                    "cancel_reason": r["cancel_reason"],
                    "scenario_tag": r["scenario_tag"],
                    "priority_seq": int(r["priority_seq"]),
                    "auto_markdown": auto_md,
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
                    "buy_order_id": r["buy_order_id"],
                    "match_mode": r["match_mode"] or "MANUAL_BUY",
                    "taker_side": r["taker_side"] or "MANUAL",
                    "ask_price_at_match_fen": r["ask_price_at_match_fen"],
                    "effective_bid_at_match_fen": r["effective_bid_at_match_fen"],
                    "savings_fen": int(r["savings_fen"] or 0),
                    "effective_remaining_s": int(r["effective_remaining_s"]) if r["effective_remaining_s"] is not None else max(0, e_s - d_s),
                    "matched_tier_index": r["matched_tier_index"],
                    "matched_tier_min_remaining_s": r["matched_tier_min_remaining_s"],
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
                ORDER BY o.updated_at_s DESC, o.priority_seq DESC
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
                       tmd.buy_order_id, tmd.match_mode, tmd.taker_side,
                       tmd.ask_price_at_match_fen, tmd.effective_bid_at_match_fen,
                       tmd.savings_fen, tmd.effective_remaining_s,
                       tmd.matched_tier_index, tmd.matched_tier_min_remaining_s,
                       p.name AS plan_name,
                       su.display_name AS seller_name,
                       bu.display_name AS buyer_name
                FROM trades t
                JOIN settlements s ON s.trade_id = t.trade_id
                LEFT JOIN trade_match_details tmd ON tmd.trade_id = t.trade_id
                JOIN quota_lots l ON l.lot_id = t.lot_id
                JOIN token_plans p ON p.plan_id = l.plan_id
                JOIN users su ON su.user_id = t.seller_user_id
                JOIN users bu ON bu.user_id = t.buyer_user_id
                ORDER BY t.updated_at_s DESC, t.accepted_at_s DESC
                """
            ).fetchall()
            all_trades = [enrich_trade_settlement(r) for r in all_trades_rows]
            my_buy_bids = self._query_buy_orders_in_tx(conn, user_id=user_id)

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
        cancelled_failed_bids = [
            b for b in my_buy_bids if b["status"] in ("CANCELLED", "EXPIRED", "FAILED", "TIMEOUT")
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
            "my_buy_bids": my_buy_bids,
            "my_buy_orders": my_buy_orders,
            "pending_settlements": pending_settlements,
            "all_pending_settlements": all_pending_settlements,
            "settled_trades": settled_trades,
            "cancelled_failed_orders": cancelled_failed_orders,
            "cancelled_failed_bids": cancelled_failed_bids,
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
            open_bid_map, pending_settle_map, _ = self._frozen_breakdown_by_user_in_tx(conn)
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
                       tmd.buy_order_id, tmd.match_mode, tmd.taker_side,
                       su.display_name AS seller_name, bu.display_name AS buyer_name
                FROM settlements s
                LEFT JOIN trade_match_details tmd ON tmd.trade_id = s.trade_id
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
                    "buy_order_id": r["buy_order_id"],
                    "match_mode": r["match_mode"] or "MANUAL_BUY",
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
                bid_f = open_bid_map.get(user_id, 0)
                settle_f = pending_settle_map.get(user_id, 0)
                wallet_summary = {
                    "user_id": user_id,
                    "initial_fen": int(w["initial_fen"]),
                    "available_fen": int(w["available_fen"]),
                    "frozen_fen": int(w["frozen_fen"]),
                    "open_bid_frozen_fen": bid_f,
                    "pending_settlement_frozen_fen": settle_f,
                    "income_fen": income,
                    "expense_fen": expense,
                    "initial_cny": format_fen_cny(int(w["initial_fen"])),
                    "available_cny": format_fen_cny(int(w["available_fen"])),
                    "frozen_cny": format_fen_cny(int(w["frozen_fen"])),
                    "open_bid_frozen_cny": format_fen_cny(bid_f),
                    "pending_settlement_frozen_cny": format_fen_cny(settle_f),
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
    def create_buy_order(
        self,
        *,
        actor_user_id: str,
        plan_id: str,
        quantity_units: Any,
        expires_at: str | int,
        tiers: Any,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        qty = _require_strict_int(quantity_units, "quantity_units")
        if qty <= 0:
            raise ValidationError("INVALID_QUANTITY", "买单数量必须为正整数")
        clean_tiers, min_rem_s, max_lim_fen = _validate_and_normalize_tiers(tiers)

        payload = {
            "plan_id": plan_id,
            "quantity_units": qty,
            "expires_at": str(expires_at),
            "tiers": clean_tiers,
        }

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            plan = conn.execute("SELECT * FROM token_plans WHERE plan_id = ?", (plan_id,)).fetchone()
            if plan is None:
                raise NotFoundError("PLAN_NOT_FOUND", f"未找到套餐产品: {plan_id}")
            if plan["contract_type"] == "WEEKLY" and qty > int(plan["cycle_total_units"]):
                raise ValidationError("EXCEEDS_CYCLE_CAP", "周订阅买单数量不能超过整周期上限 100 pp (10000 bp)")

            lb_s = parse_beijing_time(expires_at)
            if lb_s <= now_s:
                raise ValidationError("EXPIRED_BUY_ORDER", "买单失效时刻 Lb 必须晚于当前模拟时间")

            buyer_w = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (actor_user_id,)).fetchone()
            if int(buyer_w["available_fen"]) < max_lim_fen:
                raise ValidationError(
                    "INSUFFICIENT_FUNDS",
                    f"可用余额不足以覆盖阶梯最高限价：需预留 ¥{format_fen_cny(max_lim_fen)}，当前可用 ¥{format_fen_cny(int(buyer_w['available_fen']))}",
                )

            # Freeze max_limit_fen M ONCE before resting / matching
            new_avail = int(buyer_w["available_fen"]) - max_lim_fen
            new_frozen = int(buyer_w["frozen_fen"]) + max_lim_fen
            conn.execute(
                "UPDATE wallets SET available_fen = ?, frozen_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
                (new_avail, new_frozen, now_s, actor_user_id),
            )

            buy_order_id = self._gen_id(conn, "BID")
            p_seq = self._next_seq(conn)

            conn.execute(
                """
                INSERT INTO buy_orders (
                    buy_order_id, buyer_user_id, plan_id, contract_type,
                    plan_tier, shared_pool_key, model_scope, rule_version,
                    quantity_units, min_remaining_s, max_limit_fen, reserved_fen,
                    expires_at_s, status, cancel_reason, priority_seq,
                    created_at_s, updated_at_s
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', '', ?, ?, ?)
                """,
                (
                    buy_order_id,
                    actor_user_id,
                    plan["plan_id"],
                    plan["contract_type"],
                    plan["plan_tier"],
                    plan["shared_pool_key"],
                    plan["model_scope"],
                    plan["rule_version"],
                    qty,
                    min_rem_s,
                    max_lim_fen,
                    max_lim_fen,
                    lb_s,
                    p_seq,
                    now_s,
                    now_s,
                ),
            )

            for idx, t in enumerate(clean_tiers):
                conn.execute(
                    """
                    INSERT INTO buy_order_tiers (buy_order_id, tier_index, min_remaining_s, limit_fen)
                    VALUES (?, ?, ?, ?)
                    """,
                    (buy_order_id, idx, t["min_remaining_s"], t["limit_fen"]),
                )

            self._log_ledger(
                conn,
                entry_type="CASH",
                action="RESERVE_BID",
                user_id=actor_user_id,
                order_id=buy_order_id,
                delta_available=-max_lim_fen,
                delta_frozen=max_lim_fen,
                balance_available_after=new_avail,
                balance_frozen_after=new_frozen,
                unit_label="分",
                note=(
                    f"提交主动买单 {buy_order_id}（{plan['name']} {format_quota_units(plan['contract_type'], qty)}，"
                    f"{len(clean_tiers)} 档），按最高限价预留冻结 ¥{format_fen_cny(max_lim_fen)}"
                ),
                sim_time_s=now_s,
            )
            self._log_event(
                conn,
                event_type="BUY_ORDER_PLACED",
                actor_user_id=actor_user_id,
                order_id=buy_order_id,
                summary=(
                    f"买方 {actor_user_id} 提交买单 {buy_order_id}（{plan['name']} "
                    f"{format_quota_units(plan['contract_type'], qty)}，最高限价 ¥{format_fen_cny(max_lim_fen)}，"
                    f"最低时长 H={min_rem_s}秒，失效 Lb={format_beijing_display(lb_s)}）"
                ),
                payload={
                    "buy_order_id": buy_order_id,
                    "plan_id": plan["plan_id"],
                    "quantity_units": qty,
                    "tiers": clean_tiers,
                    "max_limit_fen": max_lim_fen,
                    "expires_at_s": lb_s,
                    "priority_seq": p_seq,
                },
                sim_time_s=now_s,
            )

            # Immediately attempt continuous matching against compatible OPEN ASKs
            bid_cand = {
                "buy_order_id": buy_order_id,
                "buyer_user_id": actor_user_id,
                "plan_id": plan["plan_id"],
                "contract_type": plan["contract_type"],
                "quantity_units": qty,
                "plan_tier": plan["plan_tier"],
                "model_scope": plan["model_scope"],
                "shared_pool_key": plan["shared_pool_key"],
                "rule_version": plan["rule_version"],
                "status": "OPEN",
                "expires_at_s": lb_s,
                "max_limit_fen": max_lim_fen,
                "reserved_fen": max_lim_fen,
                "priority_seq": p_seq,
                "tiers": clean_tiers,
            }
            ask_cands, _ = self._load_compatible_open_asks_in_tx(
                conn,
                plan_id=plan["plan_id"],
                contract_type=plan["contract_type"],
                quantity_units=qty,
                rule_version=plan["rule_version"],
            )
            decision = core.match_incoming_bid(now_s, bid_cand, ask_cands)

            if decision["matched"]:
                sel = decision["selected"]
                match_res = self._lock_pair_in_tx(
                    conn,
                    sell_order_id=sel["order_id"],
                    buyer_user_id=actor_user_id,
                    now_s=now_s,
                    min_remaining_s=min_rem_s,
                    delivery_deadline_at_s=int(sel["delivery_deadline_at_s"]),
                    trade_price_fen=int(sel["locked_price_fen"]),  # P = A (resting ask price)
                    match_mode="AUTO_BID_TAKER",
                    taker_side="BID",
                    buy_order_id=buy_order_id,
                    reserved_fen=max_lim_fen,
                    effective_bid_fen=int(sel["effective_bid_fen"]),
                    savings_fen=int(sel["savings_fen"]),
                    matched_tier_index=int(sel["matched_tier_index"]),
                    matched_tier_min_remaining_s=int(sel["matched_tier_min_remaining_s"]),
                    matched_tier_limit_fen=int(sel["effective_bid_fen"]),
                    actor_user_id=actor_user_id,
                )
                return 201, {
                    "buy_order_id": buy_order_id,
                    "status": "LOCKED",
                    "matched": True,
                    "priority_seq": p_seq,
                    "max_limit_fen": max_lim_fen,
                    "reserved_fen": 0,
                    "min_remaining_s": min_rem_s,
                    "expires_at_s": lb_s,
                    "match": match_res,
                    "unmatched_reason": "",
                    "buyer_available_fen": match_res["buyer_available_fen"],
                    "buyer_frozen_fen": match_res["buyer_frozen_fen"],
                }

            return 201, {
                "buy_order_id": buy_order_id,
                "status": "OPEN",
                "matched": False,
                "priority_seq": p_seq,
                "max_limit_fen": max_lim_fen,
                "reserved_fen": max_lim_fen,
                "min_remaining_s": min_rem_s,
                "expires_at_s": lb_s,
                "match": None,
                "unmatched_reason": decision["unmatched_reason"],
                "buyer_available_fen": new_avail,
                "buyer_frozen_fen": new_frozen,
            }

        return self._run_idempotent(
            operation="create_buy_order",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

    def cancel_buy_order(
        self,
        *,
        actor_user_id: str,
        buy_order_id: str,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {"buy_order_id": buy_order_id}

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            bid = conn.execute("SELECT * FROM buy_orders WHERE buy_order_id = ?", (buy_order_id,)).fetchone()
            if bid is None:
                raise NotFoundError("BUY_ORDER_NOT_FOUND", f"未找到买单: {buy_order_id}")
            if bid["buyer_user_id"] != actor_user_id:
                raise ForbiddenError("NOT_ORDER_BUYER", "越权操作：仅挂单买方可撤销该买单")
            if bid["status"] == "LOCKED":
                raise ConflictError("BUY_ORDER_ALREADY_LOCKED", "买单已匹配锁定待交割，不可撤销")
            if bid["status"] != "OPEN":
                raise ConflictError("BUY_ORDER_NOT_OPEN", f"买单当前状态为 {bid['status']}，不可撤销")

            res_fen = int(bid["reserved_fen"])
            cur = conn.execute(
                """
                UPDATE buy_orders
                SET status = 'CANCELLED', reserved_fen = 0, cancel_reason = 'BUYER_CANCELLED',
                    closed_at_s = ?, updated_at_s = ?
                WHERE buy_order_id = ? AND status = 'OPEN'
                """,
                (now_s, now_s, buy_order_id),
            )
            if cur.rowcount != 1:
                raise ConflictError("BUY_ORDER_NOT_OPEN", "买单已被匹配或关闭")

            w = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (actor_user_id,)).fetchone()
            new_avail = int(w["available_fen"]) + res_fen
            new_frozen = int(w["frozen_fen"]) - res_fen
            conn.execute(
                "UPDATE wallets SET available_fen = ?, frozen_fen = ?, updated_at_epoch_s = ? WHERE user_id = ?",
                (new_avail, new_frozen, now_s, actor_user_id),
            )

            self._log_ledger(
                conn,
                entry_type="CASH",
                action="RELEASE_BID_CANCEL",
                user_id=actor_user_id,
                order_id=buy_order_id,
                delta_available=res_fen,
                delta_frozen=-res_fen,
                balance_available_after=new_avail,
                balance_frozen_after=new_frozen,
                unit_label="分",
                note=f"撤销买单 {buy_order_id}，全额释放预留资金 ¥{format_fen_cny(res_fen)}",
                sim_time_s=now_s,
            )
            self._log_event(
                conn,
                event_type="BUY_ORDER_CANCELLED",
                actor_user_id=actor_user_id,
                order_id=buy_order_id,
                summary=f"买方 {actor_user_id} 撤销未匹配买单 {buy_order_id}，释放预留 ¥{format_fen_cny(res_fen)}",
                payload={"buy_order_id": buy_order_id, "released_fen": res_fen},
                sim_time_s=now_s,
            )
            return 200, {
                "buy_order_id": buy_order_id,
                "status": "CANCELLED",
                "released_fen": res_fen,
                "buyer_available_fen": new_avail,
                "buyer_frozen_fen": new_frozen,
            }

        return self._run_idempotent(
            operation="cancel_buy_order",
            actor_user_id=actor_user_id,
            idempotency_key=idempotency_key,
            request_payload=payload,
            fn=op,
        )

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
        units = _require_strict_int(initial_units, "initial_units")
        payload = {
            "plan_id": plan_id,
            "cycle_id": cycle_id,
            "quota_expires_at": str(quota_expires_at),
            "initial_units": units,
        }

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
            plan = conn.execute("SELECT * FROM token_plans WHERE plan_id = ?", (plan_id,)).fetchone()
            if plan is None:
                raise NotFoundError("PLAN_NOT_FOUND", f"未找到套餐产品: {plan_id}")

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

            lot_id = self._gen_id(conn, "LOT")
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
        auto_markdown_lead_s: int | None = None,
        auto_markdown_trigger_at: str | int | None = None,
        auto_markdown_price_fen: int | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        ask_fen = _require_strict_int(ask_price_fen, "ask_price_fen")
        payload = {
            "lot_id": lot_id,
            "ask_price_fen": ask_fen,
            "listing_expires_at": str(listing_expires_at) if listing_expires_at is not None else None,
            "auto_markdown_lead_s": auto_markdown_lead_s,
            "auto_markdown_trigger_at": str(auto_markdown_trigger_at) if auto_markdown_trigger_at is not None else None,
            "auto_markdown_price_fen": auto_markdown_price_fen,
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
                raise ForbiddenError("RESALE_FORBIDDEN", "第一版/v0.2 暂不支持二次转售，买方购入额度仅可用于自用消费")
            if lot["seller_user_id"] != actor_user_id:
                raise ForbiddenError("NOT_LOT_OWNER", "越权操作：仅原持有卖方可挂牌出售该批次")

            if ask_fen <= 0 or ask_fen > MAX_ORDER_PRICE_FEN:
                raise ValidationError("INVALID_PRICE", "挂牌整包售价必须为正整数分且在合法范围内")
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
                raise ValidationError("INVALID_LISTING_EXPIRY", "报价失效时间 Ls 必须晚于当前模拟时间")
            if l_exp > q_exp:
                raise ValidationError("INVALID_LISTING_EXPIRY", "报价失效时间 Ls 不能晚于原套餐到期时间 E")

            lead_s, trigger_at_s, md_price_fen = self._parse_markdown_config(
                now_s=now_s,
                ask_price_fen=ask_fen,
                listing_expires_at_s=l_exp,
                quota_expires_at_s=q_exp,
                auto_markdown_lead_s=auto_markdown_lead_s,
                auto_markdown_trigger_at=auto_markdown_trigger_at,
                auto_markdown_price_fen=auto_markdown_price_fen,
            )

            order_id = self._gen_id(conn, "ORD")
            p_seq = self._next_seq(conn)
            created_ms = now_s * 1000 + (p_seq % 1000)

            try:
                conn.execute(
                    """
                    INSERT INTO sell_orders (
                        order_id, lot_id, seller_user_id, plan_id, contract_type,
                        quantity_units, ask_price_fen, listing_expires_at_s, quota_expires_at_s,
                        status, cancel_reason, scenario_tag, created_at_ms, updated_at_s,
                        priority_seq, original_ask_price_fen,
                        auto_markdown_lead_s, auto_markdown_trigger_at_s, auto_markdown_price_fen,
                        markdown_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', '', '用户挂牌', ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        order_id,
                        lot_id,
                        actor_user_id,
                        lot["plan_id"],
                        lot["contract_type"],
                        qty,
                        ask_fen,
                        l_exp,
                        q_exp,
                        created_ms,
                        now_s,
                        p_seq,
                        ask_fen,
                        lead_s,
                        trigger_at_s,
                        md_price_fen,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError("DUPLICATE_LISTING", "该批次已有生效中的卖单，禁止重复挂牌") from exc

            md_note = (
                f"（临期降价：{format_beijing_display(trigger_at_s)} 降至 ¥{format_fen_cny(md_price_fen)}）"
                if trigger_at_s is not None and md_price_fen is not None
                else ""
            )
            self._log_event(
                conn,
                event_type="ORDER_LISTED",
                actor_user_id=actor_user_id,
                order_id=order_id,
                lot_id=lot_id,
                summary=(
                    f"卖方 {actor_user_id} 挂牌 {lot['plan_name']} "
                    f"{format_quota_units(lot['contract_type'], qty)}，整包价 ¥{format_fen_cny(ask_fen)}{md_note}"
                ),
                payload={
                    "quantity_units": qty,
                    "ask_price_fen": ask_fen,
                    "listing_expires_at_s": l_exp,
                    "quota_expires_at_s": q_exp,
                    "priority_seq": p_seq,
                    "auto_markdown_trigger_at_s": trigger_at_s,
                    "auto_markdown_price_fen": md_price_fen,
                },
                sim_time_s=now_s,
            )

            # Immediately attempt matching against compatible resting OPEN BIDs
            match_out = self._try_match_ask_in_tx(
                conn,
                order_id=order_id,
                now_s=now_s,
                match_mode="AUTO_ASK_TAKER",
                actor_user_id=actor_user_id,
            )

            auto_md_resp = (
                {
                    "lead_s": lead_s,
                    "trigger_at_s": trigger_at_s,
                    "trigger_display": format_beijing_display(trigger_at_s),
                    "original_price_fen": ask_fen,
                    "target_price_fen": md_price_fen,
                    "triggered": False,
                }
                if trigger_at_s is not None and md_price_fen is not None
                else None
            )

            return 201, {
                "order_id": order_id,
                "lot_id": lot_id,
                "status": "LOCKED" if match_out["matched"] else "OPEN",
                "matched": bool(match_out["matched"]),
                "match": match_out["match"],
                "unmatched_reason": match_out["unmatched_reason"],
                "priority_seq": p_seq,
                "quantity_units": qty,
                "ask_price_fen": ask_fen,
                "listing_expires_at_s": l_exp,
                "quota_expires_at_s": q_exp,
                "auto_markdown": auto_md_resp,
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
        """Legacy v0.1 direct manual purchase of a specific OPEN sell order (shares _lock_pair_in_tx)."""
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

            lock_res = self._lock_pair_in_tx(
                conn,
                sell_order_id=order_id,
                buyer_user_id=actor_user_id,
                now_s=now_s,
                min_remaining_s=min_rem_s,
                delivery_deadline_at_s=d_s,
                trade_price_fen=int(order["ask_price_fen"]),
                match_mode="MANUAL_BUY",
                taker_side="MANUAL",
                actor_user_id=actor_user_id,
            )
            return 200, lock_res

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

            if mode == "SHORTAGE":
                if actual_deliverable_units is not None:
                    target_actual = int(actual_deliverable_units)
                elif lot["contract_type"] == "WEEKLY" and expected_qty >= 3000:
                    target_actual = 2800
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

            match_row = conn.execute(
                "SELECT buy_order_id FROM trade_match_details WHERE trade_id = ?", (st["trade_id"],)
            ).fetchone()
            linked_buy_id = match_row["buy_order_id"] if match_row else None
            if linked_buy_id:
                conn.execute(
                    """
                    UPDATE buy_orders
                    SET status = 'SETTLED', closed_at_s = ?, updated_at_s = ?
                    WHERE buy_order_id = ?
                    """,
                    (now_s, now_s, linked_buy_id),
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
                    "buy_order_id": linked_buy_id,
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
                "buy_order_id": linked_buy_id,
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
        amt = _require_strict_int(amount_units, "amount_units")
        payload = {"lot_id": lot_id, "amount_units": amt, "note": note}

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            self._require_user(conn, actor_user_id)
            now_s = self._get_now(conn)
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
        delta_seconds: int | None = None,
        target_time: str | int | None = None,
        actor_user_id: str = "system",
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        payload = {
            "delta_minutes": delta_minutes,
            "delta_seconds": delta_seconds,
            "target_time": str(target_time) if target_time is not None else None,
        }

        def op(conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
            old_s = self._get_now(conn)
            if target_time is not None and str(target_time).strip() != "":
                target_s = parse_beijing_time(target_time)
            elif delta_seconds is not None:
                ds = _require_strict_int(delta_seconds, "delta_seconds")
                if ds < 0:
                    raise ValidationError("NEGATIVE_TIME_STEP", "模拟时钟不能倒退，请使用重置市场功能")
                target_s = old_s + ds
            elif delta_minutes is not None:
                dm = _require_strict_int(delta_minutes, "delta_minutes")
                if dm < 0:
                    raise ValidationError("NEGATIVE_TIME_STEP", "模拟时钟不能倒退，请使用重置市场功能")
                target_s = old_s + dm * 60
            else:
                raise ValidationError("MISSING_TIME_PARAM", "请提供 delta_seconds、delta_minutes 或 target_time")

            if target_s < old_s:
                raise ValidationError("TIME_TRAVEL_FORBIDDEN", "目标时间早于当前模拟时间，模拟时钟只能向前推进")

            triggered: dict[str, list[dict[str, Any]]] = {
                "timed_out_settlements": [],
                "expired_buy_orders": [],
                "expired_orders": [],
                "expired_lots": [],
                "triggered_markdowns": [],
                "auto_matched_trades": [],
            }

            current_s = old_s
            steps = 0
            # Event-driven chronological consumption (ZERO per-second polling!)
            while True:
                next_ts = self._find_next_event_time_in_tx(conn, target_s)
                if next_ts is None:
                    break
                steps += 1
                if steps > 10000:
                    raise InvariantViolationError("模拟时钟事件循环超过安全上限", ["possible event loop"])
                event_ts = max(current_s, next_ts)
                conn.execute(
                    "UPDATE market_state SET current_time_epoch_s = ?, updated_at_epoch_s = ? WHERE id = 1",
                    (event_ts, event_ts),
                )
                current_s = event_ts
                # 1. Expirations, timeouts, and unfreezes FIRST
                self._process_expirations_at_in_tx(conn, event_ts, triggered)
                # 2. Due markdowns in original priority_seq order + immediate auto-matching
                self._process_markdowns_at_in_tx(conn, event_ts, triggered)

            if current_s < target_s:
                conn.execute(
                    "UPDATE market_state SET current_time_epoch_s = ?, updated_at_epoch_s = ? WHERE id = 1",
                    (target_s, target_s),
                )

            self._log_event(
                conn,
                event_type="CLOCK_ADVANCED",
                actor_user_id=actor_user_id,
                summary=(
                    f"模拟时钟由 {format_beijing_display(old_s)} 推进至 {format_beijing_display(target_s)}"
                    f"（降价 {len(triggered['triggered_markdowns'])} 笔，自动撮合 {len(triggered['auto_matched_trades'])} 笔，"
                    f"交割超时 {len(triggered['timed_out_settlements'])} 笔，买单过期 {len(triggered['expired_buy_orders'])} 笔，"
                    f"卖单过期 {len(triggered['expired_orders'])} 笔，到期批次 {len(triggered['expired_lots'])} 笔）"
                ),
                payload={"old_epoch_s": old_s, "new_epoch_s": target_s, "triggered": triggered},
                sim_time_s=target_s,
            )
            return 200, {
                "previous_epoch_s": old_s,
                "current_epoch_s": target_s,
                "current_iso": format_beijing_iso(target_s),
                "current_display": format_beijing_display(target_s),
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
