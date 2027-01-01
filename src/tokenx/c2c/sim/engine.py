"""Event-driven multi-agent simulation engine synchronized with C2CExchangeService."""

from __future__ import annotations

import heapq
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tokenx.c2c.clock import format_beijing_display
from tokenx.c2c.service import C2CExchangeService
from tokenx.c2c.sim.accounting import reconcile_simulation_run
from tokenx.c2c.sim.adapter import ExchangeSimAdapter, Intent, NotifiedTaskView, RealizedTaskView
from tokenx.c2c.sim.rng import ENGINE_VERSION, canonical_sha256, derive_seed
from tokenx.c2c.sim.scenario import AgentProfile, TaskOpportunity, WorldBlueprint
from tokenx.c2c.sim.workload import build_blueprint_seeder, sample_delivery_quality

# Fixed same-second execution priorities (Section 四.2)
PRIO_RECEIPT = 1
PRIO_TASK_NOTICE = 2
PRIO_SHOCK = 3
PRIO_AGENT_DECISION = 4
PRIO_ZERO_DELAY_RECEIPT = 5
PRIO_TASK_USE = 6
PRIO_SNAPSHOT = 7


@dataclass(order=True)
class ScheduledEvent:
    timestamp_s: int
    priority: int
    tie_key: int
    seq: int
    kind: str = field(compare=False)
    payload: dict[str, Any] = field(compare=False, default_factory=dict)


class SimulationEngine:
    """Deterministic event-driven market simulator operating directly on C2CExchangeService."""

    def __init__(
        self,
        *,
        db_path: str | Path,
        blueprint: WorldBlueprint,
        strategies: dict[str, Any],
        strategy_params: dict[str, Any],
        custom_seeder: Callable | None = None,
        delivery_sampler: Callable | None = None,
        record_snapshots: bool = True,
        snapshot_interval_s: int = 1800,
    ) -> None:
        self.db_path = Path(db_path)
        self.blueprint = blueprint
        self.strategies = strategies
        self.strategy_params = strategy_params
        self._delivery_sampler = delivery_sampler
        self._record_snapshots = record_snapshots
        self._snapshot_interval_s = max(60, int(snapshot_interval_s))

        seeder = custom_seeder if custom_seeder is not None else build_blueprint_seeder(blueprint)
        self.service = C2CExchangeService(
            self.db_path,
            seeder=seeder,
            deterministic_ids=True,
            single_writer=True,
        )
        self.adapter = ExchangeSimAdapter(self.service)

        self.agents_by_id: dict[str, AgentProfile] = {a.agent_id: a for a in blueprint.agents}
        self.strategy_names: dict[str, str] = {
            aid: getattr(strat, "name", type(strat).__name__) for aid, strat in strategies.items()
        }

        self._heap: list[ScheduledEvent] = []
        self._seq = 0
        self._current_s = blueprint.start_time_s
        self._exchange_s = blueprint.start_time_s
        self._trade_end_s = blueprint.effective_trade_end_s
        self._trading_closed = False
        self._finished = False
        self._draining = False
        self._paused = False
        self._events_processed = 0

        # Group D buyer order delay gate (0 in standard LEGACY/DYNAMIC; 3600s in D4_DELAY_*)
        _interv = blueprint.metadata.get("intervention") if isinstance(blueprint.metadata, dict) else None
        self._buyer_order_delay_s = int(_interv.get("buyer_order_delay_s", 0)) if isinstance(_interv, dict) else 0
        self._unlocked_decision_ticks: dict[str, int] = {a.agent_id: 0 for a in blueprint.agents}
        self._delayed_decision_ticks: dict[str, int] = {a.agent_id: 0 for a in blueprint.agents}

        # Map lot_id -> available_at_s for DYNAMIC entry gating (LEGACY defaults to start_time_s)
        self._lot_available_at_s: dict[str, int] = {
            lot.lot_id: (int(lot.available_at_s) if lot.available_at_s is not None else int(blueprint.start_time_s))
            for a in blueprint.agents
            for lot in a.initial_lots
        }
        # Precompute exogenous shock windows for read-only intraday / shock-phase telemetry (NEVER exposed to strategies!)
        self._market_shock_window: tuple[int, int] | None = (
            (min(s.trigger_at_s for s in blueprint.shocks), max(s.end_at_s for s in blueprint.shocks))
            if blueprint.shocks
            else None
        )
        self._agent_shock_windows: dict[str, tuple[int, int]] = {}
        for sh in blueprint.shocks:
            for aid in sh.affected_agents:
                self._agent_shock_windows[aid] = (int(sh.trigger_at_s), int(sh.end_at_s))

        # Per-agent private task visibility & realized history
        self._notified_tasks: dict[str, dict[str, NotifiedTaskView]] = {a.agent_id: {} for a in blueprint.agents}
        self._realized_tasks: dict[str, list[RealizedTaskView]] = {a.agent_id: [] for a in blueprint.agents}
        self._decision_scheduled_at: set[tuple[int, str]] = set()
        self._settlement_scheduled: set[str] = set()
        self._delivery_attempts: dict[tuple[str, str], int] = {}

        # Audit logs
        self.task_records: list[dict[str, Any]] = []
        self.decision_records: list[dict[str, Any]] = []
        self.receipt_records: list[dict[str, Any]] = []
        self.opportunity_records: list[dict[str, Any]] = []
        self.sim_events: list[dict[str, Any]] = []
        self.timeline: list[dict[str, Any]] = []
        self._frozen_area_fen_s: dict[str, int] = {a.agent_id: 0 for a in blueprint.agents}
        self._last_frozen_s = blueprint.start_time_s

        self._bootstrap_schedule()

    def _push(self, ts: int, priority: int, kind: str, payload: dict[str, Any], *, tie_key: int = 0) -> None:
        self._seq += 1
        heapq.heappush(
            self._heap,
            ScheduledEvent(
                timestamp_s=int(ts),
                priority=int(priority),
                tie_key=int(tie_key),
                seq=self._seq,
                kind=kind,
                payload=payload,
            ),
        )

    def _agent_tie_key(self, ts: int, agent_id: str) -> int:
        # Seed-derived stable ordering per timestamp (never fixes buyers before sellers!)
        return derive_seed(self.blueprint.master_seed, self.blueprint.scenario_version, "agent_order", ts, agent_id)

    def _schedule_agent_decision(self, ts: int, agent_id: str, trigger: str) -> None:
        agent = self.agents_by_id[agent_id]
        # Unified entry-time & trading-close gate: NO decision before entry_time_s or at/after trade_end_s!
        if ts < agent.entry_time_s or ts >= self._trade_end_s:
            return
        key = (int(ts), agent_id)
        if key in self._decision_scheduled_at:
            return
        self._decision_scheduled_at.add(key)
        self._push(
            ts,
            PRIO_AGENT_DECISION,
            "AGENT_DECISION",
            {"agent_id": agent_id, "trigger": trigger},
            tie_key=self._agent_tie_key(ts, agent_id),
        )

    def _bootstrap_schedule(self) -> None:
        bp = self.blueprint
        # 1. Exogenous shocks
        for sh in bp.shocks:
            self._push(sh.trigger_at_s, PRIO_SHOCK, "SHOCK", {"shock_id": sh.shock_id, "shock_name": sh.shock_name, "summary": sh.summary})

        # 2. Exogenous task notices & hard use_at executions
        for task in bp.tasks:
            if task.notice_at < task.use_at:
                self._push(task.notice_at, PRIO_TASK_NOTICE, "TASK_NOTICE", {"task": task})
            self._push(task.use_at, PRIO_TASK_USE, "TASK_USE", {"task": task})

        # 3. Staggered entry & periodic 15-min decision opportunities for each agent (strictly within [entry, trade_end_s))
        interval = max(60, int(bp.decision_interval_s))
        for agent in bp.agents:
            t = max(bp.start_time_s, agent.entry_time_s)
            self._schedule_agent_decision(t, agent.agent_id, "entry")
            first_tick = bp.start_time_s + agent.decision_phase_s
            while first_tick <= t:
                first_tick += interval
            cur = first_tick
            while cur < self._trade_end_s:
                self._schedule_agent_decision(cur, agent.agent_id, "periodic")
                cur += interval

        # 4. Periodic timeline snapshots
        if self._record_snapshots:
            t_snap = bp.start_time_s
            while t_snap <= bp.end_time_s:
                self._push(t_snap, PRIO_SNAPSHOT, "SNAPSHOT", {})
                t_snap += self._snapshot_interval_s

        # 5. Explicit trading close marker for DYNAMIC (cancels/unfreezes open orders while consumption tail continues!)
        if self._trade_end_s < bp.end_time_s:
            self._push(self._trade_end_s, PRIO_SNAPSHOT + 1, "TRADING_CLOSE", {})

        # 6. Terminal drain marker at end_time_s (consumption_end_s)
        self._push(bp.end_time_s, PRIO_SNAPSHOT + 1, "MARKET_END", {})

    def _accumulate_frozen_area(self, new_s: int) -> None:
        dt = int(new_s) - int(self._last_frozen_s)
        if dt <= 0:
            return
        with self.service.db.read_tx() as conn:
            for r in conn.execute("SELECT user_id, frozen_fen FROM wallets").fetchall():
                uid = r["user_id"]
                self._frozen_area_fen_s[uid] = self._frozen_area_fen_s.get(uid, 0) + int(r["frozen_fen"]) * dt
        self._last_frozen_s = int(new_s)

    def _schedule_receipt_for_settlement(self, settlement_id: str, matched_at_s: int) -> None:
        if settlement_id in self._settlement_scheduled:
            return
        self._settlement_scheduled.add(settlement_id)

        with self.service.db.read_tx() as conn:
            st = conn.execute(
                """
                SELECT s.*, l.contract_type
                FROM settlements s JOIN quota_lots l ON l.lot_id = s.lot_id
                WHERE s.settlement_id = ?
                """,
                (settlement_id,),
            ).fetchone()
        if st is None or st["status"] != "PENDING":
            return

        key = (st["seller_user_id"], st["lot_id"])
        attempt = self._delivery_attempts.get(key, 0) + 1
        self._delivery_attempts[key] = attempt

        if self._delivery_sampler is not None:
            quality = self._delivery_sampler(
                settlement_id=settlement_id,
                seller_user_id=st["seller_user_id"],
                lot_id=st["lot_id"],
                attempt_index=attempt,
                expected_units=int(st["expected_quantity_units"]),
                contract_type=st["contract_type"],
            )
        else:
            quality = sample_delivery_quality(
                self.blueprint,
                seller_user_id=st["seller_user_id"],
                lot_id=st["lot_id"],
                attempt_index=attempt,
                expected_units=int(st["expected_quantity_units"]),
                contract_type=st["contract_type"],
            )

        exec_s = int(matched_at_s) + max(0, int(quality.delay_s))
        prio = PRIO_ZERO_DELAY_RECEIPT if quality.delay_s == 0 else PRIO_RECEIPT
        self._push(
            exec_s,
            prio,
            "RECEIPT",
            {
                "settlement_id": settlement_id,
                "matched_at_s": int(matched_at_s),
                "delay_s": int(quality.delay_s),
                "fault_mode": quality.fault_mode,
                "actual_deliverable_units": quality.actual_deliverable_units,
                "simulated_cycle_id": quality.simulated_cycle_id,
                "attempt_index": attempt,
            },
        )

    def _sync_unscheduled_pending_settlements(self, fallback_time_s: int) -> None:
        """Ensure every PENDING settlement (including markdown-triggered ones) has a scheduled receipt."""
        with self.service.db.read_tx() as conn:
            rows = conn.execute(
                "SELECT settlement_id, created_at_s FROM settlements WHERE status = 'PENDING' ORDER BY created_at_s ASC, settlement_id ASC"
            ).fetchall()
        for r in rows:
            sid = r["settlement_id"]
            if sid not in self._settlement_scheduled:
                self._schedule_receipt_for_settlement(sid, int(r["created_at_s"]) or fallback_time_s)

    def close(self) -> None:
        self.service.close()

    def _ensure_exchange_clock(self, ts: int) -> None:
        ts = int(ts)
        self._accumulate_frozen_area(ts)
        if ts > self._exchange_s or self.service.get_next_internal_event_time(ts) is not None:
            self._advance_exchange_to(ts)

    def _advance_exchange_to(self, ts: int) -> dict[str, Any]:
        ts = int(ts)
        self._accumulate_frozen_area(ts)
        _, clk, _ = self.service.advance_clock(target_time=ts, actor_user_id="sim_clock")
        self._current_s = ts
        self._exchange_s = ts
        tr = clk.get("triggered", {})
        # Immediately schedule delivery receipts for any markdown-triggered matches!
        matched_ord_ids: dict[str, dict[str, Any]] = {}
        for m in tr.get("auto_matched_trades", []):
            self._schedule_receipt_for_settlement(m["settlement_id"], int(m.get("at_s", ts)))
            if m.get("order_id"):
                matched_ord_ids[str(m["order_id"])] = m
        for md in tr.get("triggered_markdowns", []):
            md_ts = int(md.get("at_s", ts))
            md_ord_id = str(md.get("order_id", ""))
            md_seller = str(md.get("seller_user_id", ""))
            md_ctype = str(md.get("contract_type", ""))
            m_info = matched_ord_ids.get(md_ord_id)
            m_phase, a_phase = self._classify_shock_phase(md_ts, md_seller or None)
            bin_idx = max(0, int((md_ts - self.blueprint.start_time_s) // 900))
            if m_info is not None:
                cat = "CROSSED_LOCKED"
                spread = 0
                st_id = m_info.get("settlement_id")
            else:
                best_b = md.get("best_bid_at_trigger_fen")
                new_p = md.get("new_price_fen")
                if best_b is not None and new_p is not None and int(best_b) > 0:
                    cat = "PRICE_NOT_CROSSING"
                    spread = int(new_p) - int(best_b)
                else:
                    unm = str(md.get("unmatched_reason", "")).upper()
                    if "TERM" in unm or "REMAIN" in unm:
                        cat = "TERM_INCOMPATIBLE"
                    else:
                        cat = "ONE_SIDED_ONLY"
                    spread = None
                st_id = None
            self.opportunity_records.append(
                {
                    "sim_time_s": md_ts,
                    "bin_index": bin_idx,
                    "agent_id": md_seller,
                    "side": "SELLER",
                    "contract_type": md_ctype,
                    "action": "AUTO_MARKDOWN",
                    "ok": True,
                    "category": cat,
                    "best_spread_fen": spread,
                    "matched": m_info is not None,
                    "settlement_id": st_id,
                    "market_shock_phase": m_phase,
                    "agent_shock_phase": a_phase,
                }
            )
        self._sync_unscheduled_pending_settlements(ts)
        if any(tr.get(k) for k in ("triggered_markdowns", "auto_matched_trades", "timed_out_settlements", "expired_buy_orders", "expired_orders", "expired_lots")):
            self.sim_events.append(
                {
                    "sim_time_s": ts,
                    "sim_time_display": format_beijing_display(ts),
                    "kind": "EXCHANGE_INTERNAL",
                    "summary": (
                        f"交易所内部事件：降价 {len(tr.get('triggered_markdowns', []))} / "
                        f"自动撮合 {len(tr.get('auto_matched_trades', []))} / "
                        f"超时 {len(tr.get('timed_out_settlements', []))} / "
                        f"到期批次 {len(tr.get('expired_lots', []))}"
                    ),
                    "details": tr,
                }
            )
        return clk

    def _handle_receipt(self, ts: int, payload: dict[str, Any]) -> None:
        self._ensure_exchange_clock(ts)
        st_id = payload["settlement_id"]
        with self.service.db.read_tx() as conn:
            st = conn.execute("SELECT status, delivery_deadline_at_s, expected_quota_expires_at_s FROM settlements WHERE settlement_id = ?", (st_id,)).fetchone()
        if st is None or st["status"] != "PENDING":
            rec = {
                "sim_time_s": ts,
                "settlement_id": st_id,
                "delay_s": payload["delay_s"],
                "fault_mode": payload["fault_mode"],
                "outcome": "SKIPPED_TERMINAL",
                "existing_status": st["status"] if st else "MISSING",
            }
            self.receipt_records.append(rec)
            self.sim_events.append(
                {
                    "sim_time_s": ts,
                    "sim_time_display": format_beijing_display(ts),
                    "kind": "RECEIPT_SKIPPED",
                    "summary": f"交割回执 {st_id} 到达时状态已为 {rec['existing_status']}，跳过执行",
                    "details": rec,
                }
            )
            return

        _, res, _ = self.service.execute_settlement(
            settlement_id=st_id,
            actor_user_id="sim_delivery",
            fault_mode=str(payload["fault_mode"]),
            actual_deliverable_units=payload.get("actual_deliverable_units"),
            simulated_cycle_id=payload.get("simulated_cycle_id"),
            idempotency_key=f"sim-rcpt-{st_id}-{ts}",
        )
        rec = {
            "sim_time_s": ts,
            "settlement_id": st_id,
            "delay_s": payload["delay_s"],
            "fault_mode": payload["fault_mode"],
            "outcome": res["status"],
            "passed": bool(res.get("passed")),
            "failure_code": res.get("failure_code", ""),
            "price_fen": res.get("price_fen"),
        }
        self.receipt_records.append(rec)
        self.sim_events.append(
            {
                "sim_time_s": ts,
                "sim_time_display": format_beijing_display(ts),
                "kind": "DELIVERY_RECEIPT",
                "summary": (
                    f"交割回执 {st_id} 到达（延迟 {payload['delay_s']}s）：{res['status']}"
                    + (f" ({res.get('failure_code')})" if not res.get("passed") else "")
                ),
                "details": rec,
            }
        )

    def _handle_task_notice(self, ts: int, task: TaskOpportunity) -> None:
        # Strip consumption outcome label from advance notice (prevent 50/100/200 bp leakage!)
        public_category = "WEEKLY_TASK" if task.contract_type == "WEEKLY" else "FIXED_TASK"
        view = NotifiedTaskView(
            task_id=task.task_id,
            plan_id=task.plan_id,
            use_at=task.use_at,
            value_fen=task.value_fen,
            category=public_category,
        )
        self._notified_tasks[task.agent_id][task.task_id] = view
        # Private notice triggers an extra decision opportunity ONLY if ts >= agent.entry_time_s
        self._schedule_agent_decision(ts, task.agent_id, f"notice:{task.task_id}")

    def _classify_shock_phase(self, ts: int, agent_id: str | None = None) -> tuple[str, str]:
        """Return (market_shock_phase, agent_shock_phase) strictly for read-only audit telemetry."""
        if self._market_shock_window is None:
            m_phase = "NO_SHOCK"
        else:
            ms, me = self._market_shock_window
            m_phase = "PRE_SHOCK" if ts < ms else ("IN_SHOCK" if ts < me else "POST_SHOCK")
        if agent_id is None or agent_id not in self._agent_shock_windows:
            a_phase = "UNAFFECTED"
        else:
            as_, ae = self._agent_shock_windows[agent_id]
            a_phase = "PRE_SHOCK" if ts < as_ else ("IN_SHOCK" if ts < ae else "POST_SHOCK")
        return m_phase, a_phase

    def _record_event_opportunity(
        self,
        *,
        ts: int,
        agent_id: str,
        side: str,
        contract_type: str,
        action: str,
        obs: Any,
        intent: Intent,
        exec_res: dict[str, Any],
    ) -> None:
        """Record real pre-/post-action orderbook trading opportunity using exact C++20 matching rules."""
        if action == "NOOP":
            return
        m_phase, a_phase = self._classify_shock_phase(ts, agent_id)
        bin_idx = max(0, int((ts - self.blueprint.start_time_s) // 900))
        matched = bool(exec_res.get("new_settlement"))
        best_spread: int | None = None

        if action in ("CANCEL_BUY", "CANCEL_SELL"):
            cat = "CANCEL_OR_REPRICE"
        elif matched:
            cat = "CROSSED_LOCKED"
            best_spread = 0
        elif action == "PLACE_BUY":
            asks = [a for a in obs.public_asks if not a.is_own]
            if not asks:
                # Check if opposite side exists on the other contract
                with self.service.db.read_tx() as conn:
                    other_open = int(conn.execute("SELECT COUNT(*) FROM sell_orders WHERE status = 'OPEN' AND contract_type != ?", (contract_type,)).fetchone()[0])
                cat = "CONTRACT_MISMATCH" if other_open > 0 else "ONE_SIDED_ONLY"
            else:
                tiers = intent.payload.get("tiers") or []
                h_min = min(int(t["min_remaining_s"]) for t in tiers) if tiers else 0
                spreads: list[int] = []
                for a in asks:
                    dl = min(ts + 600, int(a.quota_expires_at_s) - h_min)
                    if dl < ts:
                        continue
                    eff_r = int(a.quota_expires_at_s) - dl
                    b_eff = 0
                    for t in tiers:
                        if int(t["min_remaining_s"]) <= eff_r:
                            b_eff = max(b_eff, int(t["limit_fen"]))
                    if b_eff > 0:
                        spreads.append(int(a.ask_price_fen) - b_eff)
                if spreads:
                    best_spread = min(spreads)
                    cat = "PRICE_NOT_CROSSING"
                else:
                    cat = "TERM_INCOMPATIBLE"
        elif action == "PLACE_SELL":
            # Look up resting bids projected for this lot's exact E
            ask_p = int(intent.payload.get("ask_price_fen", 0))
            lot_alias = str(intent.payload.get("lot_id", ""))
            lot_e = next((l.quota_expires_at_s for l in obs.lots if l.lot_id == lot_alias), None)
            bids_e = [b for b in obs.public_bids_by_expiry.get(lot_e, ()) if not b.is_own] if lot_e is not None else []
            if bids_e:
                best_bid = max(int(b.effective_bid_fen) for b in bids_e)
                best_spread = ask_p - best_bid
                cat = "PRICE_NOT_CROSSING"
            else:
                with self.service.db.read_tx() as conn:
                    same_c_bids = int(conn.execute("SELECT COUNT(*) FROM buy_orders WHERE status = 'OPEN' AND contract_type = ? AND buyer_user_id != ?", (contract_type, agent_id)).fetchone()[0])
                    other_c_bids = int(conn.execute("SELECT COUNT(*) FROM buy_orders WHERE status = 'OPEN' AND contract_type != ?", (contract_type,)).fetchone()[0])
                if same_c_bids > 0:
                    cat = "TERM_INCOMPATIBLE"
                elif other_c_bids > 0:
                    cat = "CONTRACT_MISMATCH"
                else:
                    cat = "ONE_SIDED_ONLY"
        else:
            cat = "OTHER"

        self.opportunity_records.append(
            {
                "sim_time_s": int(ts),
                "bin_index": bin_idx,
                "agent_id": agent_id,
                "side": side,
                "contract_type": contract_type,
                "action": action,
                "ok": bool(exec_res.get("ok")),
                "category": cat,
                "best_spread_fen": best_spread,
                "matched": matched,
                "settlement_id": exec_res["new_settlement"]["settlement_id"] if matched else None,
                "market_shock_phase": m_phase,
                "agent_shock_phase": a_phase,
            }
        )

    def _handle_trading_close(self, ts: int) -> None:
        """Close new trading at trade_end_s in DYNAMIC mode: cancel/unfreeze all OPEN orders, keep locked deliveries & consumption."""
        self._ensure_exchange_clock(ts)
        self._trading_closed = True
        cancelled_buys = 0
        cancelled_sells = 0
        with self.service.db.read_tx() as conn:
            open_buys = [
                (r["buy_order_id"], r["buyer_user_id"])
                for r in conn.execute("SELECT buy_order_id, buyer_user_id FROM buy_orders WHERE status = 'OPEN' ORDER BY buy_order_id ASC").fetchall()
            ]
            open_sells = [
                (r["order_id"], r["seller_user_id"])
                for r in conn.execute("SELECT order_id, seller_user_id FROM sell_orders WHERE status = 'OPEN' ORDER BY order_id ASC").fetchall()
            ]
        for bid_id, buyer_id in open_buys:
            self.service.cancel_buy_order(
                actor_user_id=buyer_id,
                buy_order_id=bid_id,
                idempotency_key=f"sim-close-cb-{bid_id}-{ts}",
            )
            cancelled_buys += 1
        for ord_id, seller_id in open_sells:
            self.service.cancel_sell_order(
                actor_user_id=seller_id,
                order_id=ord_id,
                idempotency_key=f"sim-close-cs-{ord_id}-{ts}",
            )
            cancelled_sells += 1

        self.sim_events.append(
            {
                "sim_time_s": ts,
                "sim_time_display": format_beijing_display(ts),
                "kind": "TRADING_CLOSE",
                "summary": f"交易窗口收盘：撤销并解冻未锁买单 {cancelled_buys} 笔、卖单 {cancelled_sells} 笔；在途交割与已持有额度消费继续至到期",
                "details": {"cancelled_buys": cancelled_buys, "cancelled_sells": cancelled_sells},
            }
        )

    def _handle_agent_decision(self, ts: int, agent_id: str, trigger: str) -> None:
        if self._draining or self._trading_closed or ts >= self._trade_end_s:
            return
        agent = self.agents_by_id[agent_id]
        if ts < agent.entry_time_s:
            raise AssertionError(
                f"Entry-time violation: agent={agent_id} decision at {ts} < entry_time_s={agent.entry_time_s}"
            )
        if agent.side == "BUYER" and self._buyer_order_delay_s > 0 and ts < agent.entry_time_s + self._buyer_order_delay_s:
            self._delayed_decision_ticks[agent_id] = self._delayed_decision_ticks.get(agent_id, 0) + 1
            return
        self._unlocked_decision_ticks[agent_id] = self._unlocked_decision_ticks.get(agent_id, 0) + 1
        strat = self.strategies[agent_id]

        # Drop expired notices before building observation
        active_notices = [
            nv for nv in self._notified_tasks[agent_id].values() if nv.use_at > ts
        ]
        active_notices.sort(key=lambda x: (x.use_at, x.task_id))

        obs = self.adapter.build_observation(
            agent=agent,
            now_s=ts,
            start_time_s=self.blueprint.start_time_s,
            end_time_s=self.blueprint.end_time_s,
            notified_tasks=active_notices,
            realized_tasks=list(self._realized_tasks[agent_id]),
            buyer_friction_fen=self.blueprint.buyer_friction_fen,
            strategy_params=self.strategy_params,
            trade_end_s=self._trade_end_s,
            consumption_end_s=self.blueprint.effective_consumption_end_s,
            market_mode=self.blueprint.market_mode,
        )

        # Strategy returns intents + optional diagnostic trace
        decision_out = strat.decide(obs)
        if isinstance(decision_out, tuple):
            intents, trace = decision_out
        else:
            intents, trace = decision_out, {}

        if not intents:
            intents = [Intent(action="NOOP", reason=str(trace.get("reason", "无动作")))]

        for intent in intents:
            if intent.action != "NOOP":
                if ts < agent.entry_time_s:
                    raise AssertionError(
                        f"Early trade intent violation: agent={agent_id} action={intent.action} at {ts} < {agent.entry_time_s}"
                    )
                if ts >= self._trade_end_s:
                    raise AssertionError(
                        f"Post-close trade intent violation: agent={agent_id} action={intent.action} at {ts} >= {self._trade_end_s}"
                    )
                self._ensure_exchange_clock(ts)
            exec_res = self.adapter.execute_intent(agent_id, ts, intent)
            if exec_res.get("new_settlement"):
                ns = exec_res["new_settlement"]
                self._schedule_receipt_for_settlement(ns["settlement_id"], ts)
            if intent.action != "NOOP":
                self._record_event_opportunity(
                    ts=ts,
                    agent_id=agent_id,
                    side=agent.side,
                    contract_type=agent.contract_type,
                    action=intent.action,
                    obs=obs,
                    intent=intent,
                    exec_res=exec_res,
                )

            dec_rec = {
                "sim_time_s": ts,
                "sim_time_display": format_beijing_display(ts),
                "agent_id": agent_id,
                "strategy": self.strategy_names[agent_id],
                "trigger": trigger,
                "action": intent.action,
                "ok": bool(exec_res.get("ok")),
                "reason": intent.reason or exec_res.get("error_message", ""),
                "error_code": exec_res.get("error_code", ""),
                "available_fen": obs.available_fen,
                "frozen_fen": obs.frozen_fen,
                "prediction": trace.get("prediction"),
                "quote": intent.payload if intent.action != "NOOP" else None,
                "internal_lot_id": exec_res.get("internal_lot_id"),
                "constraints": trace.get("constraints"),
                "matched": bool(exec_res.get("new_settlement")),
                "settlement_id": exec_res["new_settlement"]["settlement_id"] if exec_res.get("new_settlement") else None,
            }
            self.decision_records.append(dec_rec)
            if intent.action != "NOOP":
                self.sim_events.append(
                    {
                        "sim_time_s": ts,
                        "sim_time_display": format_beijing_display(ts),
                        "kind": "AGENT_ACTION",
                        "agent_id": agent_id,
                        "summary": (
                            f"{agent_id} ({self.strategy_names[agent_id]}) 执行 {intent.action}："
                            + ("成功" if exec_res.get("ok") else f"被拒({exec_res.get('error_code')})")
                            + (f" → 撮合锁定 {dec_rec['settlement_id']}" if dec_rec["matched"] else "")
                        ),
                        "details": dec_rec,
                    }
                )
            # Only proceed to replacement order if cancel actually succeeded!
            if intent.action in ("CANCEL_BUY", "CANCEL_SELL") and not exec_res.get("ok"):
                break

    def _handle_task_use(self, ts: int, task: TaskOpportunity) -> None:
        aid = task.agent_id
        # Remove from pending notices
        self._notified_tasks[aid].pop(task.task_id, None)

        # Find earliest-expiring compatible lot owned by agent with sufficient single-lot balance
        with self.service.db.read_tx() as conn:
            lots = conn.execute(
                """
                SELECT l.*, ao.order_id AS active_order_id, ao.status AS active_order_status
                FROM quota_lots l
                LEFT JOIN sell_orders ao ON ao.lot_id = l.lot_id AND ao.status IN ('OPEN', 'LOCKED')
                WHERE (l.buyer_user_id = ? OR l.seller_user_id = ?)
                  AND l.plan_id = ?
                  AND l.contract_type = ?
                ORDER BY l.quota_expires_at_s ASC, l.lot_id ASC
                """,
                (aid, aid, task.plan_id, task.contract_type),
            ).fetchall()
            pending_buy = conn.execute(
                "SELECT settlement_id FROM settlements WHERE buyer_user_id = ? AND status = 'PENDING' LIMIT 1",
                (aid,),
            ).fetchone()

        chosen_lot_id: str | None = None
        has_open_sell = False
        has_locked_sell = False
        has_expired = False
        has_insufficient = False

        for r in lots:
            is_buyer = r["buyer_user_id"] == aid
            is_seller = r["seller_user_id"] == aid and r["buyer_user_id"] is None
            if not is_buyer and not is_seller:
                continue
            if is_seller and ts < self._lot_available_at_s.get(r["lot_id"], self.blueprint.start_time_s):
                continue
            q_exp = int(r["quota_expires_at_s"])
            if ts >= q_exp:
                has_expired = True
                continue
            if is_seller and r["active_order_status"] == "OPEN":
                has_open_sell = True
                continue
            if is_seller and r["active_order_status"] == "LOCKED":
                has_locked_sell = True
                continue
            avail = int(r["buyer_available_units"]) if is_buyer else int(r["seller_available_units"])
            if avail >= task.required_units:
                chosen_lot_id = r["lot_id"]
                break
            if avail > 0:
                has_insufficient = True

        completed = False
        miss_reason = ""
        if chosen_lot_id is not None:
            self._ensure_exchange_clock(ts)
            try:
                self.service.consume_quota(
                    actor_user_id=aid,
                    lot_id=chosen_lot_id,
                    amount_units=task.required_units,
                    note=f"仿真任务 {task.task_id} 消费",
                    idempotency_key=f"sim-task-{task.task_id}",
                )
                completed = True
            except Exception as exc:
                miss_reason = f"CONSUME_ERROR:{type(exc).__name__}"
        else:
            if has_open_sell:
                miss_reason = "OPEN_SELL_BLOCKED"
            elif has_locked_sell:
                miss_reason = "LOCKED_SELL_BLOCKED"
            elif pending_buy is not None:
                miss_reason = "PENDING_DELIVERY"
            elif has_insufficient:
                miss_reason = "INSUFFICIENT_QUOTA"
            elif has_expired:
                miss_reason = "EXPIRED_LOT"
            else:
                miss_reason = "NO_LOT"

        self._realized_tasks[aid].append(
            RealizedTaskView(
                task_id=task.task_id,
                plan_id=task.plan_id,
                use_at=ts,
                required_units=task.required_units,
                value_fen=task.value_fen,
                completed=completed,
                miss_reason=miss_reason,
            )
        )
        self.task_records.append(
            {
                "task_id": task.task_id,
                "agent_id": aid,
                "plan_id": task.plan_id,
                "contract_type": task.contract_type,
                "notice_at": task.notice_at,
                "use_at": ts,
                "required_units": task.required_units,
                "value_fen": task.value_fen,
                "category": task.category,
                "from_shock": task.from_shock,
                "completed": completed,
                "lot_id": chosen_lot_id if completed else None,
                "miss_reason": miss_reason,
            }
        )

    def _record_snapshot(self, ts: int) -> None:
        with self.service.db.read_tx() as conn:
            wallets = {r["user_id"]: (int(r["initial_fen"]), int(r["available_fen"]), int(r["frozen_fen"])) for r in conn.execute("SELECT user_id, initial_fen, available_fen, frozen_fen FROM wallets").fetchall()}
            buyer_settled_rows = conn.execute("SELECT buyer_user_id, COUNT(*) AS cnt FROM settlements WHERE status = 'SETTLED' GROUP BY buyer_user_id").fetchall()
            seller_settled_rows = conn.execute("SELECT seller_user_id, COUNT(*) AS cnt FROM settlements WHERE status = 'SETTLED' GROUP BY seller_user_id").fetchall()
            buyer_settled_map = {r["buyer_user_id"]: int(r["cnt"]) for r in buyer_settled_rows}
            seller_settled_map = {r["seller_user_id"]: int(r["cnt"]) for r in seller_settled_rows}
            open_asks = int(conn.execute("SELECT COUNT(*) FROM sell_orders WHERE status = 'OPEN'").fetchone()[0])
            open_bids = int(conn.execute("SELECT COUNT(*) FROM buy_orders WHERE status = 'OPEN'").fetchone()[0])
            pending_st = int(conn.execute("SELECT COUNT(*) FROM settlements WHERE status = 'PENDING'").fetchone()[0])

        comp_val_by_agent: dict[str, int] = {}
        for tr in self.task_records:
            if tr["completed"]:
                comp_val_by_agent[tr["agent_id"]] = comp_val_by_agent.get(tr["agent_id"], 0) + int(tr["value_fen"])

        welfare_fen = 0
        agent_utilities: dict[str, int] = {}
        for aid, (init_f, avail_f, frz_f) in wallets.items():
            fric = (
                buyer_settled_map.get(aid, 0) * self.blueprint.buyer_friction_fen
                + seller_settled_map.get(aid, 0) * self.blueprint.seller_friction_fen
            )
            u = (avail_f + frz_f - init_f) + comp_val_by_agent.get(aid, 0) - fric
            agent_utilities[aid] = u
            welfare_fen += u

        self.timeline.append(
            {
                "sim_time_s": ts,
                "sim_time_display": format_beijing_display(ts),
                "welfare_fen": welfare_fen,
                "open_asks": open_asks,
                "open_bids": open_bids,
                "pending_settlements": pending_st,
                "settled_count": sum(buyer_settled_map.values()),
                "tasks_completed": sum(1 for tr in self.task_records if tr["completed"]),
                "agent_utilities": agent_utilities,
            }
        )

    def _next_event_timestamp(self, target_cap_s: int | None = None) -> tuple[int | None, bool, bool]:
        """Return (next_ts, has_external_at_next_ts, has_internal_at_next_ts)."""
        ext_ts = self._heap[0].timestamp_s if self._heap else None
        probe_cap = target_cap_s
        if probe_cap is None:
            # Far-future bound covering all remaining expiries (e.g. +30 days)
            probe_cap = max(self._current_s, self.blueprint.end_time_s) + 30 * 86400
        if ext_ts is not None:
            probe_cap = min(probe_cap, ext_ts)
        int_ts = self.service.get_next_internal_event_time(probe_cap)

        candidates = [x for x in (ext_ts, int_ts) if x is not None]
        if target_cap_s is not None:
            candidates = [x for x in candidates if x <= target_cap_s]
        if not candidates:
            return None, False, False
        nxt = min(candidates)
        return nxt, (ext_ts is not None and ext_ts == nxt), (int_ts is not None and int_ts == nxt)

    def _execute_one_step(self, target_cap_s: int | None = None) -> dict[str, Any]:
        """Execute strictly ONE atomic event (either 1 exchange internal batch OR 1 external heap event)."""
        if self._finished:
            return {"advanced": False, "finished": True, "sim_time_s": self._current_s, "events_processed": self._events_processed}

        nxt_ts, has_ext, has_int = self._next_event_timestamp(target_cap_s)
        if nxt_ts is None:
            if target_cap_s is None:
                self._ensure_exchange_clock(self._current_s)
                self._finished = True
                if self._record_snapshots:
                    self._record_snapshot(self._current_s)
            return {"advanced": False, "finished": self._finished, "sim_time_s": self._current_s, "events_processed": self._events_processed}

        self._current_s = nxt_ts
        if has_int:
            # Phase 0: Consume strictly the exchange internal events at nxt_ts (counts as 1 atomic step)
            self._advance_exchange_to(nxt_ts)
            self._events_processed += 1
            return {
                "advanced": True,
                "finished": False,
                "sim_time_s": self._current_s,
                "kind": "EXCHANGE_INTERNAL",
                "events_processed": self._events_processed,
            }

        if has_ext and self._heap and self._heap[0].timestamp_s == self._current_s:
            ev = heapq.heappop(self._heap)
            self._dispatch_event(ev)
            self._events_processed += 1
            return {
                "advanced": True,
                "finished": self._finished,
                "sim_time_s": self._current_s,
                "kind": ev.kind,
                "events_processed": self._events_processed,
            }

        return {"advanced": False, "finished": self._finished, "sim_time_s": self._current_s, "events_processed": self._events_processed}

    def step_next_event(self) -> dict[str, Any]:
        """Advance and execute strictly the next scheduled internal or external event."""
        res = self._execute_one_step(None)
        return {
            "finished": res["finished"],
            "sim_time_s": res["sim_time_s"],
            "kind": res.get("kind"),
            "events_processed": res["events_processed"],
        }

    def advance_empty_gap_to(self, target_s: int) -> None:
        """Advance clock across an event-free gap during exact checkpoint recovery (never skips any event!)."""
        target_s = int(target_s)
        if target_s < self._current_s:
            raise ValueError(f"Cannot advance backwards: target={target_s} < current={self._current_s}")
        if target_s == self._current_s:
            return
        nxt_ts, _, _ = self._next_event_timestamp(target_s)
        if nxt_ts is not None:
            raise AssertionError(
                f"Cannot skip unprocessed event at {nxt_ts} when advancing empty gap to {target_s}"
            )
        self._accumulate_frozen_area(target_s)
        self._current_s = target_s

    def compute_state_digest(self) -> str:
        """Compute canonical SHA-256 of exact engine + exchange state for lossless checkpoint verification."""
        with self.service.db.read_tx() as conn:
            wallets = [
                (r["user_id"], int(r["available_fen"]), int(r["frozen_fen"]))
                for r in conn.execute("SELECT user_id, available_fen, frozen_fen FROM wallets ORDER BY user_id").fetchall()
            ]
            sells = [
                (r["order_id"], r["status"], int(r["ask_price_fen"]), int(r["markdown_count"]), int(r["priority_seq"]))
                for r in conn.execute("SELECT order_id, status, ask_price_fen, markdown_count, priority_seq FROM sell_orders ORDER BY order_id").fetchall()
            ]
            buys = [
                (r["buy_order_id"], r["status"], int(r["reserved_fen"]), int(r["priority_seq"]))
                for r in conn.execute("SELECT buy_order_id, status, reserved_fen, priority_seq FROM buy_orders ORDER BY buy_order_id").fetchall()
            ]
            settlements = [
                (r["settlement_id"], r["status"], int(r["price_fen"]), r["executed_at_s"])
                for r in conn.execute("SELECT settlement_id, status, price_fen, executed_at_s FROM settlements ORDER BY settlement_id").fetchall()
            ]
            lots = [
                (
                    r["lot_id"],
                    r["buyer_user_id"],
                    int(r["seller_available_units"]),
                    int(r["frozen_units"]),
                    int(r["buyer_available_units"]),
                    int(r["consumed_units"]),
                    int(r["expired_units"]),
                )
                for r in conn.execute(
                    "SELECT lot_id, buyer_user_id, seller_available_units, frozen_units, buyer_available_units, consumed_units, expired_units FROM quota_lots ORDER BY lot_id"
                ).fetchall()
            ]
            seq_counter = int(conn.execute("SELECT seq_counter FROM market_state WHERE id = 1").fetchone()[0])

        next_heap_cursor = (
            [
                int(self._heap[0].timestamp_s),
                int(self._heap[0].priority),
                int(self._heap[0].tie_key),
                int(self._heap[0].seq),
                str(self._heap[0].kind),
            ]
            if self._heap
            else None
        )
        strategy_internal_state = {
            aid: {
                "name": self.strategy_names.get(aid, ""),
                "last_action_s": getattr(strat, "_last_action_s", None),
                "cancel_count": getattr(strat, "_cancel_count", None),
            }
            for aid, strat in sorted(self.strategies.items())
        }

        return canonical_sha256(
            {
                "engine_version": ENGINE_VERSION,
                "market_mode": self.blueprint.market_mode,
                "scenario_version": self.blueprint.scenario_version,
                "preset": self.blueprint.preset,
                "shock_name": self.blueprint.shock_name,
                "master_seed": int(self.blueprint.master_seed),
                "input_digest": self.blueprint.input_digest,
                "strategy_params_digest": canonical_sha256(self.strategy_params),
                "strategy_map": dict(sorted(self.strategy_names.items())),
                "strategy_internal_state": strategy_internal_state,
                "sim_time_s": int(self._current_s),
                "exchange_s": int(self._exchange_s),
                "events_processed": int(self._events_processed),
                "next_heap_cursor": next_heap_cursor,
                "trading_closed": bool(self._trading_closed),
                "finished": bool(self._finished),
                "draining": bool(self._draining),
                "seq_counter": seq_counter,
                "wallets": wallets,
                "sells": sells,
                "buys": buys,
                "settlements": settlements,
                "lots": lots,
                "tasks_done": len(self.task_records),
                "decisions_done": len(self.decision_records),
                "receipts_done": len(self.receipt_records),
                "frozen_area_fen_s": dict(sorted(self._frozen_area_fen_s.items())),
            }
        )

    def _dispatch_event(self, ev: ScheduledEvent) -> None:
        ts = ev.timestamp_s
        if ev.kind == "RECEIPT":
            self._handle_receipt(ts, ev.payload)
        elif ev.kind == "TASK_NOTICE":
            self._handle_task_notice(ts, ev.payload["task"])
        elif ev.kind == "SHOCK":
            self.sim_events.append(
                {
                    "sim_time_s": ts,
                    "sim_time_display": format_beijing_display(ts),
                    "kind": "SHOCK",
                    "summary": ev.payload["summary"],
                    "details": ev.payload,
                }
            )
        elif ev.kind == "AGENT_DECISION":
            self._handle_agent_decision(ts, ev.payload["agent_id"], ev.payload["trigger"])
        elif ev.kind == "TASK_USE":
            self._handle_task_use(ts, ev.payload["task"])
        elif ev.kind == "SNAPSHOT":
            self._record_snapshot(ts)
        elif ev.kind == "TRADING_CLOSE":
            self._handle_trading_close(ts)
        elif ev.kind == "MARKET_END":
            self._ensure_exchange_clock(ts)
            self._draining = True
            self.sim_events.append(
                {
                    "sim_time_s": ts,
                    "sim_time_display": format_beijing_display(ts),
                    "kind": "MARKET_END_DRAIN",
                    "summary": "任务窗口结束，停止新策略动作，开始排空在途交割与剩余批次到期",
                    "details": {},
                }
            )

    def advance_to(self, target_s: int) -> dict[str, Any]:
        """Advance deterministically consuming every intermediate internal & external event <= target_s."""
        target_s = int(target_s)
        if target_s < self._current_s:
            raise ValueError("Cannot advance simulation backwards")
        while not self._finished:
            step = self._execute_one_step(target_cap_s=target_s)
            if not step["advanced"]:
                break

        if not self._finished and self._next_event_timestamp(None)[0] is None:
            self._ensure_exchange_clock(self._current_s)
            self._finished = True
            if self._record_snapshots:
                self._record_snapshot(self._current_s)
            return {"finished": self._finished, "sim_time_s": self._current_s, "events_processed": self._events_processed}

        if self._current_s < target_s and not self._finished:
            self._accumulate_frozen_area(target_s)
            self._current_s = target_s
            if self.service.get_next_internal_event_time(target_s) is not None:
                self._advance_exchange_to(target_s)
        return {"finished": self._finished, "sim_time_s": self._current_s, "events_processed": self._events_processed}

    def run_to_end(
        self,
        *,
        should_pause: Callable[[], bool] | None = None,
        on_step: Callable[["SimulationEngine"], None] | None = None,
    ) -> dict[str, Any]:
        """Run the entire simulation through terminal drain until OPEN=0, PENDING=0, frozen=0."""
        while not self._finished:
            if should_pause and should_pause():
                self._paused = True
                return {"finished": False, "paused": True, "sim_time_s": self._current_s, "events_processed": self._events_processed}
            step = self._execute_one_step(None)
            if on_step is not None and step["advanced"]:
                on_step(self)
            if not step["advanced"]:
                break

        return self.summarize(expect_drained=True)

    def summarize(self, *, expect_drained: bool | None = None) -> dict[str, Any]:
        drained = self._finished if expect_drained is None else expect_drained
        duration_s = max(1, self._current_s - self.blueprint.start_time_s)
        return reconcile_simulation_run(
            service=self.service,
            blueprint=self.blueprint,
            strategy_map=self.strategy_names,
            task_records=self.task_records,
            decision_records=self.decision_records,
            receipt_records=self.receipt_records,
            frozen_area_fen_s=self._frozen_area_fen_s,
            timeline=self.timeline,
            duration_s=duration_s,
            expect_drained=drained,
            opportunity_records=self.opportunity_records,
            unlocked_decision_ticks=self._unlocked_decision_ticks,
            delayed_decision_ticks=self._delayed_decision_ticks,
        )

    def export_jsonl_logs(self, out_dir: Path) -> dict[str, str]:
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = {}
        for fname, rows in (
            ("decisions.jsonl", self.decision_records),
            ("tasks.jsonl", self.task_records),
            ("receipts.jsonl", self.receipt_records),
            ("sim_events.jsonl", self.sim_events),
        ):
            p = out_dir / fname
            with p.open("w", encoding="utf-8") as fh:
                for row in rows:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            paths[fname] = str(p)
        return paths
