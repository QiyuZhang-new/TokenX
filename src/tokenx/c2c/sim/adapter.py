"""Read-only Observation builder and Intent executor bridging strategies to C2CExchangeService."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
from typing import Any

from tokenx.c2c import _tokenx_c2c_core as core
from tokenx.c2c.errors import TokenXError
from tokenx.c2c.service import C2CExchangeService
from tokenx.c2c.sim.scenario import AgentProfile


def make_opaque_local_lot_id(agent_id: str, internal_lot_id: str) -> str:
    """Stable, counterparty-free per-agent local lot identifier (never exposes seller/buyer IDs)."""
    digest = hashlib.sha256(f"tokenx-v032-local-lot|{agent_id}|{internal_lot_id}".encode("utf-8")).hexdigest()[:10].upper()
    return f"LOT-{digest}"


@dataclass(frozen=True)
class PublicAskView:
    order_id: str
    ask_price_fen: int
    quota_expires_at_s: int
    listing_expires_at_s: int
    priority_seq: int
    is_own: bool


@dataclass(frozen=True)
class PublicBidProjection:
    buy_order_id: str
    reference_expiry_s: int
    effective_bid_fen: int
    delivery_deadline_at_s: int
    effective_remaining_s: int
    priority_seq: int
    is_own: bool


@dataclass(frozen=True)
class PublicSettledTradeView:
    price_fen: int
    effective_remaining_s: int
    settled_at_s: int
    quota_expires_at_s: int


@dataclass(frozen=True)
class PersonalLotView:
    lot_id: str
    plan_id: str
    contract_type: str
    holding_role: str  # "PRIMARY_SELLER" | "PURCHASED"
    initial_units: int
    seller_available_units: int
    frozen_units: int
    buyer_available_units: int
    consumed_units: int
    expired_units: int
    quota_expires_at_s: int
    active_order_id: str | None
    active_order_status: str | None
    can_list: bool
    available_at_s: int = 0


@dataclass(frozen=True)
class NotifiedTaskView:
    task_id: str
    plan_id: str
    use_at: int
    value_fen: int
    category: str


@dataclass(frozen=True)
class RealizedTaskView:
    task_id: str
    plan_id: str
    use_at: int
    required_units: int
    value_fen: int
    completed: bool
    miss_reason: str


@dataclass(frozen=True)
class Observation:
    """Strictly read-only point-in-time agent view (zero future or private counterparty leakage)."""

    now_s: int
    start_time_s: int
    end_time_s: int
    agent_id: str
    side: str
    role: str
    plan_id: str
    contract_type: str
    package_units: int
    rule_version: str
    prior_rate_per_hour: float
    ask_offset_fen: int
    available_fen: int
    frozen_fen: int
    open_bid_frozen_fen: int
    pending_settlement_frozen_fen: int
    lots: tuple[PersonalLotView, ...]
    open_buy_orders: tuple[dict[str, Any], ...]
    open_sell_orders: tuple[dict[str, Any], ...]
    pending_settlements: tuple[dict[str, Any], ...]
    notified_tasks: tuple[NotifiedTaskView, ...]
    realized_tasks: tuple[RealizedTaskView, ...]
    public_asks: tuple[PublicAskView, ...]
    public_bids_by_expiry: dict[int, tuple[PublicBidProjection, ...]]
    public_settled_trades: tuple[PublicSettledTradeView, ...]
    buyer_friction_fen: int
    strategy_params: dict[str, Any] = field(default_factory=dict)
    trade_end_s: int | None = None
    consumption_end_s: int | None = None
    entry_time_s: int | None = None
    market_mode: str = "LEGACY"

    @property
    def effective_trade_end_s(self) -> int:
        return int(self.trade_end_s) if self.trade_end_s is not None else int(self.end_time_s)

    @property
    def effective_consumption_end_s(self) -> int:
        return int(self.consumption_end_s) if self.consumption_end_s is not None else int(self.end_time_s)

    @property
    def effective_entry_time_s(self) -> int:
        return int(self.entry_time_s) if self.entry_time_s is not None else int(self.start_time_s)


@dataclass(frozen=True)
class Intent:
    action: str  # "PLACE_BUY" | "CANCEL_BUY" | "PLACE_SELL" | "CANCEL_SELL" | "NOOP"
    payload: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


class ExchangeSimAdapter:
    """Translates between the simulation engine/strategies and C2CExchangeService."""

    def __init__(self, service: C2CExchangeService) -> None:
        self.service = service
        self._idem_counter = 0
        # Per-agent opaque local lot alias <-> internal lot_id mapping (keeps internal IDs & PRNG untouched!)
        self._alias_to_internal: dict[tuple[str, str], str] = {}

    def _alias_lot(self, agent_id: str, internal_lot_id: str) -> str:
        alias = make_opaque_local_lot_id(agent_id, internal_lot_id)
        self._alias_to_internal[(agent_id, alias)] = internal_lot_id
        return alias

    def resolve_internal_lot_id(self, agent_id: str, lot_id_or_alias: str) -> str:
        return self._alias_to_internal.get((agent_id, lot_id_or_alias), lot_id_or_alias)

    def _next_idem(self, prefix: str, agent_id: str, now_s: int) -> str:
        self._idem_counter += 1
        return f"sim-{prefix}-{agent_id}-{now_s}-{self._idem_counter:06d}"

    def build_observation(
        self,
        *,
        agent: AgentProfile,
        now_s: int,
        start_time_s: int,
        end_time_s: int,
        notified_tasks: list[NotifiedTaskView],
        realized_tasks: list[RealizedTaskView],
        buyer_friction_fen: int,
        strategy_params: dict[str, Any],
        trade_end_s: int | None = None,
        consumption_end_s: int | None = None,
        market_mode: str = "LEGACY",
    ) -> Observation:
        lot_avail_map = {
            lot.lot_id: int(lot.available_at_s) if lot.available_at_s is not None else int(start_time_s)
            for lot in agent.initial_lots
        }
        with self.service.db.read_tx() as conn:
            plan = conn.execute("SELECT * FROM token_plans WHERE plan_id = ?", (agent.plan_id,)).fetchone()
            rule_version = plan["rule_version"] if plan else "v2026.12"

            w = conn.execute("SELECT * FROM wallets WHERE user_id = ?", (agent.agent_id,)).fetchone()
            open_bid_map, pending_settle_map, _ = self.service._frozen_breakdown_by_user_in_tx(conn)
            avail_fen = int(w["available_fen"])
            frozen_fen = int(w["frozen_fen"])
            open_bid_f = open_bid_map.get(agent.agent_id, 0)
            pending_settle_f = pending_settle_map.get(agent.agent_id, 0)

            # Personal lots: strictly scoped to CURRENT owner!
            # Once settled (buyer_user_id IS NOT NULL), seller MUST NOT see buyer's live balance/consumption/expiry.
            lot_rows = conn.execute(
                """
                SELECT l.*, ao.order_id AS active_order_id, ao.status AS active_order_status
                FROM quota_lots l
                LEFT JOIN sell_orders ao ON ao.lot_id = l.lot_id AND ao.status IN ('OPEN', 'LOCKED')
                WHERE (l.buyer_user_id = ?)
                   OR (l.seller_user_id = ? AND l.buyer_user_id IS NULL)
                ORDER BY l.quota_expires_at_s ASC, l.lot_id ASC
                """,
                (agent.agent_id, agent.agent_id),
            ).fetchall()
            lots: list[PersonalLotView] = []
            own_seller_expiries: set[int] = set()
            for r in lot_rows:
                is_buyer = r["buyer_user_id"] == agent.agent_id
                is_seller = (r["seller_user_id"] == agent.agent_id) and (r["buyer_user_id"] is None)
                q_exp = int(r["quota_expires_at_s"])
                if is_buyer:
                    lots.append(
                        PersonalLotView(
                            lot_id=self._alias_lot(agent.agent_id, r["lot_id"]),
                            plan_id=r["plan_id"],
                            contract_type=r["contract_type"],
                            holding_role="PURCHASED",
                            initial_units=int(r["initial_units"]),
                            seller_available_units=0,
                            frozen_units=0,
                            buyer_available_units=int(r["buyer_available_units"]),
                            consumed_units=int(r["buyer_consumed_units"]),
                            expired_units=int(r["expired_units"]),
                            quota_expires_at_s=q_exp,
                            active_order_id=None,
                            active_order_status=None,
                            can_list=False,
                        )
                    )
                elif is_seller:
                    lot_avail_at = lot_avail_map.get(r["lot_id"], int(start_time_s))
                    if now_s < lot_avail_at:
                        # Unentered seller asset MUST NOT enter tradeable view before available_at_s!
                        continue
                    s_avail = int(r["seller_available_units"])
                    frz = int(r["frozen_units"])
                    can_list = s_avail > 0 and frz == 0 and r["active_order_id"] is None and now_s < q_exp
                    if (s_avail > 0 or r["active_order_status"] == "OPEN") and now_s < q_exp:
                        own_seller_expiries.add(q_exp)
                    lots.append(
                        PersonalLotView(
                            lot_id=self._alias_lot(agent.agent_id, r["lot_id"]),
                            plan_id=r["plan_id"],
                            contract_type=r["contract_type"],
                            holding_role="PRIMARY_SELLER",
                            initial_units=int(r["initial_units"]),
                            seller_available_units=s_avail,
                            frozen_units=frz,
                            buyer_available_units=0,
                            consumed_units=int(r["seller_consumed_units"]),
                            expired_units=int(r["expired_units"]),
                            quota_expires_at_s=q_exp,
                            active_order_id=r["active_order_id"],
                            active_order_status=r["active_order_status"],
                            can_list=can_list,
                            available_at_s=lot_avail_at,
                        )
                    )

            # Personal open buy orders (with tiers)
            my_bid_rows = conn.execute(
                """
                SELECT * FROM buy_orders
                WHERE buyer_user_id = ? AND status = 'OPEN'
                ORDER BY priority_seq ASC, buy_order_id ASC
                """,
                (agent.agent_id,),
            ).fetchall()
            my_bid_ids = [r["buy_order_id"] for r in my_bid_rows]
            my_tiers_map = self.service._load_bid_tiers_map_in_tx(conn, my_bid_ids)
            open_buy_orders = tuple(
                {
                    "buy_order_id": r["buy_order_id"],
                    "plan_id": r["plan_id"],
                    "quantity_units": int(r["quantity_units"]),
                    "min_remaining_s": int(r["min_remaining_s"]),
                    "max_limit_fen": int(r["max_limit_fen"]),
                    "reserved_fen": int(r["reserved_fen"]),
                    "expires_at_s": int(r["expires_at_s"]),
                    "created_at_s": int(r["created_at_s"]),
                    "priority_seq": int(r["priority_seq"]),
                    "tiers": [dict(t) for t in my_tiers_map[r["buy_order_id"]]],
                }
                for r in my_bid_rows
            )

            # Personal open sell orders (own orders may see their own markdown status)
            my_sell_rows = conn.execute(
                """
                SELECT * FROM sell_orders
                WHERE seller_user_id = ? AND status = 'OPEN'
                ORDER BY priority_seq ASC, order_id ASC
                """,
                (agent.agent_id,),
            ).fetchall()
            open_sell_orders = tuple(
                {
                    "order_id": r["order_id"],
                    "lot_id": self._alias_lot(agent.agent_id, r["lot_id"]),
                    "plan_id": r["plan_id"],
                    "quantity_units": int(r["quantity_units"]),
                    "ask_price_fen": int(r["ask_price_fen"]),
                    "original_ask_price_fen": int(r["original_ask_price_fen"]),
                    "listing_expires_at_s": int(r["listing_expires_at_s"]),
                    "quota_expires_at_s": int(r["quota_expires_at_s"]),
                    "priority_seq": int(r["priority_seq"]),
                    "auto_markdown_trigger_at_s": r["auto_markdown_trigger_at_s"],
                    "auto_markdown_price_fen": r["auto_markdown_price_fen"],
                    "markdown_count": int(r["markdown_count"]),
                }
                for r in my_sell_rows
            )

            # Personal pending settlements (strip counterparty IDs AND anonymize lot_id!)
            pend_rows = conn.execute(
                """
                SELECT settlement_id, trade_id, order_id, lot_id, seller_user_id, buyer_user_id,
                       expected_quantity_units, price_fen, delivery_deadline_at_s, expected_quota_expires_at_s
                FROM settlements
                WHERE status = 'PENDING' AND (buyer_user_id = ? OR seller_user_id = ?)
                ORDER BY delivery_deadline_at_s ASC, settlement_id ASC
                """,
                (agent.agent_id, agent.agent_id),
            ).fetchall()
            pending_settlements = tuple(
                {
                    "settlement_id": r["settlement_id"],
                    "trade_id": r["trade_id"],
                    "order_id": r["order_id"],
                    "lot_id": self._alias_lot(agent.agent_id, r["lot_id"]),
                    "my_side": "BUYER" if r["buyer_user_id"] == agent.agent_id else "SELLER",
                    "expected_quantity_units": int(r["expected_quantity_units"]),
                    "price_fen": int(r["price_fen"]),
                    "delivery_deadline_at_s": int(r["delivery_deadline_at_s"]),
                    "expected_quota_expires_at_s": int(r["expected_quota_expires_at_s"]),
                }
                for r in pend_rows
            )

            # Anonymous public OPEN asks (ONLY listed OPEN asks; strips seller ID & future markdown schedule!)
            ask_cands, _ = self.service._load_compatible_open_asks_in_tx(
                conn,
                plan_id=agent.plan_id,
                contract_type=agent.contract_type,
                quantity_units=agent.package_units,
                rule_version=rule_version,
            )
            public_asks = tuple(
                PublicAskView(
                    order_id=a["order_id"],
                    ask_price_fen=int(a["ask_price_fen"]),
                    quota_expires_at_s=int(a["quota_expires_at_s"]),
                    listing_expires_at_s=int(a["listing_expires_at_s"]),
                    priority_seq=int(a["priority_seq"]),
                    is_own=(a["seller_user_id"] == agent.agent_id),
                )
                for a in sorted(ask_cands, key=lambda x: (x["ask_price_fen"], x["quota_expires_at_s"], x["priority_seq"], x["order_id"]))
                if now_s < int(a["listing_expires_at_s"]) and now_s < int(a["quota_expires_at_s"])
            )

            # Reference expiries strictly filtered to publicly listed OPEN asks + agent's own seller lots!
            # NEVER leaks unlisted counterparty lots!
            ref_expiries = sorted({a.quota_expires_at_s for a in public_asks} | own_seller_expiries)
            bid_cands, _, _ = self.service._load_compatible_open_bids_in_tx(
                conn,
                plan_id=agent.plan_id,
                contract_type=agent.contract_type,
                quantity_units=agent.package_units,
                rule_version=rule_version,
            )
            public_bids_by_expiry: dict[int, tuple[PublicBidProjection, ...]] = {}
            for ref_e in ref_expiries:
                proj = core.project_bids_for_expiry(now_s, ref_e, bid_cands) if bid_cands else []
                public_bids_by_expiry[ref_e] = tuple(
                    PublicBidProjection(
                        buy_order_id=p["buy_order_id"],
                        reference_expiry_s=ref_e,
                        effective_bid_fen=int(p["effective_bid_fen"]),
                        delivery_deadline_at_s=int(p["delivery_deadline_at_s"]),
                        effective_remaining_s=int(p["effective_remaining_s"]),
                        priority_seq=int(p["priority_seq"]),
                        is_own=(p["buyer_user_id"] == agent.agent_id),
                    )
                    for p in proj
                    if p["eligible"]
                )

            # Anonymous historical SETTLED trades up to now_s only
            hist_rows = conn.execute(
                """
                SELECT s.price_fen, s.executed_at_s, s.expected_quota_expires_at_s,
                       COALESCE(tmd.effective_remaining_s, s.expected_quota_expires_at_s - s.delivery_deadline_at_s) AS eff_r
                FROM settlements s
                JOIN quota_lots l ON l.lot_id = s.lot_id
                LEFT JOIN trade_match_details tmd ON tmd.trade_id = s.trade_id
                WHERE s.status = 'SETTLED'
                  AND s.executed_at_s <= ?
                  AND l.plan_id = ?
                  AND l.contract_type = ?
                  AND s.expected_quantity_units = ?
                  AND s.expected_rule_version = ?
                ORDER BY s.executed_at_s DESC, s.settlement_id DESC
                LIMIT 50
                """,
                (now_s, agent.plan_id, agent.contract_type, agent.package_units, rule_version),
            ).fetchall()
            public_settled_trades = tuple(
                PublicSettledTradeView(
                    price_fen=int(r["price_fen"]),
                    effective_remaining_s=max(0, int(r["eff_r"])),
                    settled_at_s=int(r["executed_at_s"]),
                    quota_expires_at_s=int(r["expected_quota_expires_at_s"]),
                )
                for r in hist_rows
            )

        return Observation(
            now_s=now_s,
            start_time_s=start_time_s,
            end_time_s=end_time_s,
            agent_id=agent.agent_id,
            side=agent.side,
            role=agent.role,
            plan_id=agent.plan_id,
            contract_type=agent.contract_type,
            package_units=agent.package_units,
            rule_version=rule_version,
            prior_rate_per_hour=agent.prior_rate_per_hour,
            ask_offset_fen=agent.ask_offset_fen,
            available_fen=avail_fen,
            frozen_fen=frozen_fen,
            open_bid_frozen_fen=open_bid_f,
            pending_settlement_frozen_fen=pending_settle_f,
            lots=tuple(lots),
            open_buy_orders=open_buy_orders,
            open_sell_orders=open_sell_orders,
            pending_settlements=pending_settlements,
            notified_tasks=tuple(notified_tasks),
            realized_tasks=tuple(realized_tasks),
            public_asks=public_asks,
            public_bids_by_expiry=public_bids_by_expiry,
            public_settled_trades=public_settled_trades,
            buyer_friction_fen=buyer_friction_fen,
            strategy_params=deepcopy(strategy_params),
            trade_end_s=trade_end_s if trade_end_s is not None else end_time_s,
            consumption_end_s=consumption_end_s if consumption_end_s is not None else end_time_s,
            entry_time_s=int(agent.entry_time_s),
            market_mode=market_mode,
        )

    def execute_intent(self, agent_id: str, now_s: int, intent: Intent) -> dict[str, Any]:
        """Execute a strategy intent strictly through C2CExchangeService."""
        act = intent.action.upper()
        p = intent.payload
        if act == "NOOP":
            return {"ok": True, "action": "NOOP", "reason": intent.reason, "new_settlement": None}

        try:
            if act == "CANCEL_BUY":
                _, res, _ = self.service.cancel_buy_order(
                    actor_user_id=agent_id,
                    buy_order_id=str(p["buy_order_id"]),
                    idempotency_key=self._next_idem("cb", agent_id, now_s),
                )
                return {"ok": True, "action": act, "response": res, "new_settlement": None}

            if act == "CANCEL_SELL":
                _, res, _ = self.service.cancel_sell_order(
                    actor_user_id=agent_id,
                    order_id=str(p["order_id"]),
                    idempotency_key=self._next_idem("cs", agent_id, now_s),
                )
                return {"ok": True, "action": act, "response": res, "new_settlement": None}

            if act == "PLACE_BUY":
                _, res, _ = self.service.create_buy_order(
                    actor_user_id=agent_id,
                    plan_id=str(p["plan_id"]),
                    quantity_units=int(p["quantity_units"]),
                    expires_at=int(p["expires_at_s"]),
                    tiers=list(p["tiers"]),
                    idempotency_key=self._next_idem("pb", agent_id, now_s),
                )
                new_st = None
                if res.get("matched") and res.get("match"):
                    m = res["match"]
                    new_st = {
                        "settlement_id": m["settlement_id"],
                        "trade_id": m["trade_id"],
                        "order_id": m["order_id"],
                        "buy_order_id": res["buy_order_id"],
                        "lot_id": m["lot_id"],
                        "locked_price_fen": m["locked_price_fen"],
                        "delivery_deadline_at_s": m["delivery_deadline_at_s"],
                        "matched_at_s": now_s,
                    }
                return {"ok": True, "action": act, "response": res, "new_settlement": new_st}

            if act == "PLACE_SELL":
                internal_lot_id = self.resolve_internal_lot_id(agent_id, str(p["lot_id"]))
                _, res, _ = self.service.create_sell_order(
                    actor_user_id=agent_id,
                    lot_id=internal_lot_id,
                    ask_price_fen=int(p["ask_price_fen"]),
                    listing_expires_at=int(p["listing_expires_at_s"]),
                    auto_markdown_lead_s=p.get("auto_markdown_lead_s"),
                    auto_markdown_price_fen=p.get("auto_markdown_price_fen"),
                    idempotency_key=self._next_idem("ps", agent_id, now_s),
                )
                new_st = None
                if res.get("matched") and res.get("match"):
                    m = res["match"]
                    new_st = {
                        "settlement_id": m["settlement_id"],
                        "trade_id": m["trade_id"],
                        "order_id": res["order_id"],
                        "buy_order_id": m["buy_order_id"],
                        "lot_id": m["lot_id"],
                        "locked_price_fen": m["locked_price_fen"],
                        "delivery_deadline_at_s": m["delivery_deadline_at_s"],
                        "matched_at_s": now_s,
                    }
                return {"ok": True, "action": act, "response": res, "new_settlement": new_st, "internal_lot_id": internal_lot_id}

            return {"ok": False, "action": act, "error_code": "UNKNOWN_INTENT", "error_message": f"Unknown intent {act}", "new_settlement": None}
        except TokenXError as exc:
            return {
                "ok": False,
                "action": act,
                "error_code": exc.code,
                "error_message": exc.message,
                "new_settlement": None,
            }
