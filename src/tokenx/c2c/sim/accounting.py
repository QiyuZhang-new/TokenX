"""Strict integer economic accounting, welfare identity verification, two-sided audit, and ledger reconciliation."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any

from tokenx.c2c.service import C2CExchangeService
from tokenx.c2c.sim.rng import ENGINE_VERSION, canonical_sha256
from tokenx.c2c.sim.scenario import WorldBlueprint


def _safe_ratio(num: int | float, den: int | float, zero_reason: str) -> dict[str, Any]:
    if den == 0:
        return {"value": None, "numerator": num, "denominator": den, "null_reason": zero_reason}
    return {"value": round(float(num) / float(den), 6), "numerator": num, "denominator": den, "null_reason": None}


def _r_bucket(effective_remaining_s: int) -> str:
    if effective_remaining_s < 7200:
        return "<2h"
    if effective_remaining_s < 14400:
        return "2h-4h"
    if effective_remaining_s < 28800:
        return "4h-8h"
    return ">=8h"


def reconcile_simulation_run(
    *,
    service: C2CExchangeService,
    blueprint: WorldBlueprint,
    strategy_map: dict[str, str],
    task_records: list[dict[str, Any]],
    decision_records: list[dict[str, Any]],
    receipt_records: list[dict[str, Any]],
    frozen_area_fen_s: dict[str, int],
    timeline: list[dict[str, Any]],
    duration_s: int,
    expect_drained: bool = True,
    opportunity_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Reconcile full unbounded SQLite audit tables with task/decision logs and assert exact integer identities."""
    audit = service.export_full_audit()
    conservation = audit["conservation"]
    if not conservation["ok"]:
        raise AssertionError(f"Conservation violated at reconciliation: {conservation['violations']}")

    wallets_by_id = {w["user_id"]: w for w in audit["wallets"]}
    lots_by_id = {l["lot_id"]: l for l in audit["quota_lots"]}
    trades_by_id = {t["trade_id"]: t for t in audit["trades"]}
    tmd_by_trade = {m["trade_id"]: m for m in audit["trade_match_details"]}
    settlements = audit["settlements"]
    sell_orders = audit["sell_orders"]
    buy_orders = audit["buy_orders"]
    ledger_entries = audit["ledger_entries"]
    market_events = audit["market_events"]

    open_sells_end = sum(1 for o in sell_orders if o["status"] == "OPEN")
    open_buys_end = sum(1 for b in buy_orders if b["status"] == "OPEN")
    pending_settlements_end = sum(1 for s in settlements if s["status"] == "PENDING")
    total_frozen_fen_end = sum(int(w["frozen_fen"]) for w in audit["wallets"])

    if expect_drained:
        if open_sells_end or open_buys_end or pending_settlements_end or total_frozen_fen_end != 0:
            raise AssertionError(
                f"Terminal drain incomplete: open_sells={open_sells_end}, open_buys={open_buys_end}, "
                f"pending_settlements={pending_settlements_end}, total_frozen_fen={total_frozen_fen_end}"
            )

    # Verify external SHORTAGE consumption vs task consumption cleanly from ledger_entries
    shortage_loss_by_lot: dict[str, int] = defaultdict(int)
    for le in ledger_entries:
        if le["entry_type"] == "QUOTA" and le["action"] == "SIMULATED_EXTERNAL_CONSUMPTION":
            shortage_loss_by_lot[str(le["lot_id"])] += int(le["delta_consumed"])

    # In the whole-package no-resale model, each lot can have AT MOST ONE SETTLED settlement.
    settled_settlements = [s for s in settlements if s["status"] == "SETTLED"]
    settled_by_lot: dict[str, dict[str, Any]] = {}
    for s in settled_settlements:
        lid = str(s["lot_id"])
        if lid in settled_by_lot:
            raise AssertionError(f"Lot {lid} settled more than once: {settled_by_lot[lid]['settlement_id']} & {s['settlement_id']}")
        lot_row = lots_by_id.get(lid)
        if lot_row is None or lot_row["buyer_user_id"] != s["buyer_user_id"]:
            raise AssertionError(
                f"Settled settlement {s['settlement_id']} buyer={s['buyer_user_id']} does not match lot holder={lot_row['buyer_user_id'] if lot_row else None}"
            )
        settled_by_lot[lid] = s

    # Per-agent, per-lot, and per-SETTLED-trade task attribution (NEVER leak onto failed/timeout attempts!)
    agent_tasks_total: Counter[str] = Counter()
    agent_tasks_completed: Counter[str] = Counter()
    agent_task_value_total: Counter[str] = Counter()
    agent_task_value_completed: Counter[str] = Counter()
    agent_task_consumed_units: Counter[str] = Counter()
    agent_miss_reasons: dict[str, Counter[str]] = defaultdict(Counter)

    lot_buyer_task_consumed: Counter[str] = Counter()
    lot_buyer_tasks_completed: Counter[str] = Counter()
    lot_buyer_task_value: Counter[str] = Counter()
    lot_seller_task_consumed: Counter[str] = Counter()
    lot_seller_tasks_completed: Counter[str] = Counter()
    lot_seller_task_value: Counter[str] = Counter()

    settled_trade_buyer_consumed: Counter[str] = Counter()
    settled_trade_buyer_tasks: Counter[str] = Counter()
    settled_trade_buyer_value: Counter[str] = Counter()

    trade_end_s = blueprint.effective_trade_end_s
    agent_in_trading_tasks_comp: Counter[str] = Counter()
    agent_post_close_tasks_comp: Counter[str] = Counter()
    agent_in_trading_val_comp: Counter[str] = Counter()
    agent_post_close_val_comp: Counter[str] = Counter()
    lot_seller_first_consume_s: dict[str, int] = {}

    def _empty_win_bucket() -> dict[str, Any]:
        return {
            "tasks_total": 0,
            "tasks_completed": 0,
            "task_value_total_fen": 0,
            "task_value_completed_fen": 0,
            "by_contract": {
                "WEEKLY": {"tasks_total": 0, "tasks_completed": 0, "task_value_completed_fen": 0},
                "FIXED": {"tasks_total": 0, "tasks_completed": 0, "task_value_completed_fen": 0},
            },
            "by_side": {
                "BUYER": {"tasks_total": 0, "tasks_completed": 0, "task_value_completed_fen": 0},
                "SELLER": {"tasks_total": 0, "tasks_completed": 0, "task_value_completed_fen": 0},
            },
        }

    consumption_window_split: dict[str, Any] = {
        "trade_end_s": int(trade_end_s),
        "consumption_end_s": int(blueprint.effective_consumption_end_s),
        "in_trading": _empty_win_bucket(),
        "post_close": _empty_win_bucket(),
    }
    agent_side_by_id = {a.agent_id: a.side for a in blueprint.agents}
    lot_available_at_by_id: dict[str, int] = {
        lot.lot_id: (int(lot.available_at_s) if lot.available_at_s is not None else int(blueprint.start_time_s))
        for a in blueprint.agents
        for lot in a.initial_lots
    }

    for tr in task_records:
        aid = tr["agent_id"]
        use_at_all = int(tr["use_at"])
        val_all = int(tr["value_fen"])
        ctype_all = str(tr["contract_type"])
        side_all = agent_side_by_id.get(aid, "BUYER")
        win_key = "in_trading" if use_at_all < trade_end_s else "post_close"
        wb = consumption_window_split[win_key]
        wb["tasks_total"] += 1
        wb["task_value_total_fen"] += val_all
        wb["by_contract"][ctype_all]["tasks_total"] += 1
        wb["by_side"][side_all]["tasks_total"] += 1

        agent_tasks_total[aid] += 1
        agent_task_value_total[aid] += val_all
        if tr["completed"]:
            req_u = int(tr["required_units"])
            val_f = val_all
            use_at = use_at_all
            wb["tasks_completed"] += 1
            wb["task_value_completed_fen"] += val_f
            wb["by_contract"][ctype_all]["tasks_completed"] += 1
            wb["by_contract"][ctype_all]["task_value_completed_fen"] += val_f
            wb["by_side"][side_all]["tasks_completed"] += 1
            wb["by_side"][side_all]["task_value_completed_fen"] += val_f
            if win_key == "in_trading":
                agent_in_trading_tasks_comp[aid] += 1
                agent_in_trading_val_comp[aid] += val_f
            else:
                agent_post_close_tasks_comp[aid] += 1
                agent_post_close_val_comp[aid] += val_f

            agent_tasks_completed[aid] += 1
            agent_task_value_completed[aid] += val_f
            agent_task_consumed_units[aid] += req_u
            lid = tr["lot_id"]
            if not lid or lid not in lots_by_id:
                raise AssertionError(f"Completed task {tr['task_id']} missing valid lot_id={lid}")
            lot_row = lots_by_id[lid]
            if lot_row["buyer_user_id"] == aid:
                st_win = settled_by_lot.get(lid)
                if st_win is None or st_win["buyer_user_id"] != aid:
                    raise AssertionError(f"Buyer task {tr['task_id']} on lot {lid} without matching SETTLED settlement")
                if st_win["executed_at_s"] is None or use_at < int(st_win["executed_at_s"]):
                    raise AssertionError(
                        f"Buyer task {tr['task_id']} at {use_at} precedes settlement executed_at_s={st_win['executed_at_s']} on {lid}"
                    )
                lot_buyer_task_consumed[lid] += req_u
                lot_buyer_tasks_completed[lid] += 1
                lot_buyer_task_value[lid] += val_f
                settled_tid = str(st_win["trade_id"])
                settled_trade_buyer_consumed[settled_tid] += req_u
                settled_trade_buyer_tasks[settled_tid] += 1
                settled_trade_buyer_value[settled_tid] += val_f
            elif lot_row["seller_user_id"] == aid:
                st_win = settled_by_lot.get(lid)
                if st_win is not None and st_win["executed_at_s"] is not None and use_at > int(st_win["executed_at_s"]):
                    raise AssertionError(
                        f"Seller task {tr['task_id']} at {use_at} occurred after settlement executed_at_s={st_win['executed_at_s']} on {lid}"
                    )
                if lid not in lot_seller_first_consume_s or use_at < lot_seller_first_consume_s[lid]:
                    lot_seller_first_consume_s[lid] = use_at
                lot_seller_task_consumed[lid] += req_u
                lot_seller_tasks_completed[lid] += 1
                lot_seller_task_value[lid] += val_f
            else:
                raise AssertionError(f"Completed task {tr['task_id']} actor={aid} is neither buyer nor seller of lot {lid}")
        else:
            agent_miss_reasons[aid][str(tr["miss_reason"])] += 1

    # Per-agent settlement & friction stats (friction charged ONLY on settled trades!)
    buyer_settled_count: Counter[str] = Counter()
    seller_settled_count: Counter[str] = Counter()
    buyer_settled_spent_fen: Counter[str] = Counter()
    seller_settled_rev_fen: Counter[str] = Counter()

    for s in settled_settlements:
        bid = s["buyer_user_id"]
        sid = s["seller_user_id"]
        buyer_settled_count[bid] += 1
        seller_settled_count[sid] += 1
        buyer_settled_spent_fen[bid] += int(s["price_fen"])
        seller_settled_rev_fen[sid] += int(s["price_fen"])

    # Audit entry-time compliance across BOTH decision_records AND actual SQLite orders
    agent_first_decision: dict[str, int] = {}
    agent_first_trade_action: dict[str, int] = {}
    agent_early_violations: Counter[str] = Counter()
    entry_by_id = {a.agent_id: int(a.entry_time_s) for a in blueprint.agents}

    # Track best_bid at listing time per sell_order / lot from decision_records
    best_bid_at_listing_by_lot: dict[str, int | None] = {}
    for d in decision_records:
        aid = d["agent_id"]
        ts = int(d["sim_time_s"])
        if aid not in agent_first_decision or ts < agent_first_decision[aid]:
            agent_first_decision[aid] = ts
        if d.get("action") != "NOOP":
            if aid not in agent_first_trade_action or ts < agent_first_trade_action[aid]:
                agent_first_trade_action[aid] = ts
            if d.get("action") == "PLACE_SELL" and d.get("ok"):
                q = d.get("quote") or {}
                pred = d.get("prediction") or {}
                lid = d.get("internal_lot_id") or q.get("lot_id")
                if lid and lid not in best_bid_at_listing_by_lot:
                    best_bid_at_listing_by_lot[str(lid)] = pred.get("public_best_bid_at_e_fen")
        if aid in entry_by_id and ts < entry_by_id[aid]:
            agent_early_violations[aid] += 1

    for o in sell_orders:
        sid = o["seller_user_id"]
        cts = int(o["created_at_ms"]) // 1000
        if sid not in agent_first_trade_action or cts < agent_first_trade_action[sid]:
            agent_first_trade_action[sid] = cts
        if sid in entry_by_id and cts < entry_by_id[sid]:
            agent_early_violations[sid] += 1

    for b in buy_orders:
        bid = b["buyer_user_id"]
        cts = int(b["created_at_s"])
        if bid not in agent_first_trade_action or cts < agent_first_trade_action[bid]:
            agent_first_trade_action[bid] = cts
        if bid in entry_by_id and cts < entry_by_id[bid]:
            agent_early_violations[bid] += 1

    total_early_violations = int(sum(agent_early_violations.values()))

    # Compute per-agent realized net utility U_i (integer fen!)
    agent_metrics: list[dict[str, Any]] = []
    total_welfare_fen = 0
    total_completed_value_fen = 0
    total_friction_fen = 0
    contract_welfare: dict[str, int] = {"WEEKLY": 0, "FIXED": 0}
    contract_completed_value: dict[str, int] = {"WEEKLY": 0, "FIXED": 0}
    contract_friction: dict[str, int] = {"WEEKLY": 0, "FIXED": 0}

    side_totals: dict[str, dict[str, int]] = {
        "BUYER": {
            "agent_count": 0,
            "utility_sum_fen": 0,
            "cash_delta_sum_fen": 0,
            "completed_task_value_sum_fen": 0,
            "friction_sum_fen": 0,
            "tasks_completed_sum": 0,
            "tasks_total_sum": 0,
            "negative_utility_count": 0,
            "settled_agent_count": 0,
            "settled_negative_utility_count": 0,
        },
        "SELLER": {
            "agent_count": 0,
            "utility_sum_fen": 0,
            "cash_delta_sum_fen": 0,
            "completed_task_value_sum_fen": 0,
            "friction_sum_fen": 0,
            "tasks_completed_sum": 0,
            "tasks_total_sum": 0,
            "negative_utility_count": 0,
            "settled_agent_count": 0,
            "settled_negative_utility_count": 0,
        },
    }

    for agent in blueprint.agents:
        aid = agent.agent_id
        w = wallets_by_id[aid]
        init_cash = int(w["initial_fen"])
        final_avail = int(w["available_fen"])
        final_frozen = int(w["frozen_fen"])
        final_total = final_avail + final_frozen
        cash_delta = final_total - init_cash

        comp_val = int(agent_task_value_completed[aid])
        fric = (
            buyer_settled_count[aid] * blueprint.buyer_friction_fen
            + seller_settled_count[aid] * blueprint.seller_friction_fen
        )
        net_utility = cash_delta + comp_val - fric

        total_welfare_fen += net_utility
        total_completed_value_fen += comp_val
        total_friction_fen += fric
        contract_welfare[agent.contract_type] += net_utility
        contract_completed_value[agent.contract_type] += comp_val
        contract_friction[agent.contract_type] += fric

        st_side = side_totals[agent.side]
        st_side["agent_count"] += 1
        st_side["utility_sum_fen"] += net_utility
        st_side["cash_delta_sum_fen"] += cash_delta
        st_side["completed_task_value_sum_fen"] += comp_val
        st_side["friction_sum_fen"] += fric
        st_side["tasks_completed_sum"] += int(agent_tasks_completed[aid])
        st_side["tasks_total_sum"] += int(agent_tasks_total[aid])
        if net_utility < 0:
            st_side["negative_utility_count"] += 1
        traded = (buyer_settled_count[aid] + seller_settled_count[aid]) > 0
        if traded:
            st_side["settled_agent_count"] += 1
            if net_utility < 0:
                st_side["settled_negative_utility_count"] += 1

        # Personal lot expiry / purchased expiry accounting
        my_expired = 0
        my_purchased_units = 0
        my_purchased_consumed = 0
        my_purchased_expired = 0
        for lot in audit["quota_lots"]:
            if lot["buyer_user_id"] == aid:
                my_purchased_units += int(lot["initial_units"])
                my_purchased_consumed += int(lot_buyer_task_consumed[lot["lot_id"]])
                my_purchased_expired += int(lot["expired_units"])
                my_expired += int(lot["expired_units"])
            elif lot["seller_user_id"] == aid and lot["buyer_user_id"] is None:
                my_expired += int(lot["expired_units"])

        tw_frozen = (
            round(float(frozen_area_fen_s.get(aid, 0)) / float(max(1, duration_s)), 2)
            if duration_s > 0
            else 0.0
        )

        agent_metrics.append(
            {
                "agent_id": aid,
                "display_name": agent.display_name,
                "side": agent.side,
                "role": agent.role,
                "contract_type": agent.contract_type,
                "plan_id": agent.plan_id,
                "strategy": strategy_map.get(aid, "UNKNOWN"),
                "initial_cash_fen": init_cash,
                "final_available_fen": final_avail,
                "final_frozen_fen": final_frozen,
                "cash_delta_fen": cash_delta,
                "completed_task_value_fen": comp_val,
                "total_task_value_fen": int(agent_task_value_total[aid]),
                "friction_fen": fric,
                "net_utility_fen": net_utility,
                "tasks_completed": int(agent_tasks_completed[aid]),
                "tasks_total": int(agent_tasks_total[aid]),
                "task_consumed_units": int(agent_task_consumed_units[aid]),
                "purchased_units": my_purchased_units,
                "purchased_consumed_units": my_purchased_consumed,
                "purchased_expired_units": my_purchased_expired,
                "expired_units": my_expired,
                "settled_buys": int(buyer_settled_count[aid]),
                "settled_sells": int(seller_settled_count[aid]),
                "settled_spent_fen": int(buyer_settled_spent_fen[aid]),
                "settled_revenue_fen": int(seller_settled_rev_fen[aid]),
                "time_weighted_frozen_fen": tw_frozen,
                "entry_time_s": int(agent.entry_time_s),
                "entry_wave": agent.entry_wave,
                "first_decision_s": agent_first_decision.get(aid),
                "first_trade_action_s": agent_first_trade_action.get(aid),
                "early_action_violations": int(agent_early_violations[aid]),
                "in_trading_tasks_completed": int(agent_in_trading_tasks_comp[aid]),
                "post_close_tasks_completed": int(agent_post_close_tasks_comp[aid]),
                "in_trading_task_value_fen": int(agent_in_trading_val_comp[aid]),
                "post_close_task_value_fen": int(agent_post_close_val_comp[aid]),
                "miss_reasons": dict(agent_miss_reasons[aid]),
            }
        )

    # STRICT INTEGER WELFARE & TWO-SIDED SUM IDENTITIES
    expected_welfare_fen = total_completed_value_fen - total_friction_fen
    if total_welfare_fen != expected_welfare_fen:
        raise AssertionError(
            f"Welfare identity violated: sum(U_i)={total_welfare_fen} != "
            f"completed_task_value({total_completed_value_fen}) - friction({total_friction_fen}) = {expected_welfare_fen}"
        )
    if side_totals["BUYER"]["utility_sum_fen"] + side_totals["SELLER"]["utility_sum_fen"] != total_welfare_fen:
        raise AssertionError("Two-sided utility sum does not equal total market welfare W")

    # Order, matching, settlement, latency, and price-by-R metrics
    locked_count = len(settlements)
    settled_count = len(settled_settlements)
    settled_volume_fen = sum(int(s["price_fen"]) for s in settled_settlements)
    failure_reasons = Counter(s["failure_code"] for s in settlements if s["status"] != "SETTLED")

    match_wait_s_list: list[int] = []
    delivery_latency_s_list: list[int] = []
    prices_by_r_bucket: dict[str, dict[str, list[int]]] = {
        "WEEKLY": defaultdict(list),
        "FIXED": defaultdict(list),
    }

    buy_by_id = {b["buy_order_id"]: b for b in buy_orders}
    sell_by_id = {o["order_id"]: o for o in sell_orders}
    for s in settlements:
        t = trades_by_id[s["trade_id"]]
        m = tmd_by_trade.get(s["trade_id"])
        if s["status"] == "SETTLED" and s["executed_at_s"] is not None:
            delivery_latency_s_list.append(int(s["executed_at_s"]) - int(t["accepted_at_s"]))
            eff_r = int(m["effective_remaining_s"]) if m else (int(t["quota_expires_at_s"]) - int(t["delivery_deadline_at_s"]))
            prices_by_r_bucket[t["contract_type"]][_r_bucket(eff_r)].append(int(s["price_fen"]))
        if m:
            if m["buy_order_id"] and m["buy_order_id"] in buy_by_id:
                match_wait_s_list.append(max(0, int(m["matched_at_s"]) - int(buy_by_id[m["buy_order_id"]]["created_at_s"])))
            if m["sell_order_id"] in sell_by_id:
                s_created_s = int(sell_by_id[m["sell_order_id"]]["created_at_ms"]) // 1000
                match_wait_s_list.append(max(0, int(m["matched_at_s"]) - s_created_s))

    def _summarize_r_prices(bucket_map: dict[str, list[int]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for bk in ("<2h", "2h-4h", "4h-8h", ">=8h"):
            arr = sorted(bucket_map.get(bk, []))
            if not arr:
                out[bk] = {"count": 0, "mean_fen": None, "median_fen": None}
            else:
                mid = len(arr) // 2
                med = arr[mid] if len(arr) % 2 == 1 else (arr[mid - 1] + arr[mid]) / 2.0
                out[bk] = {"count": len(arr), "mean_fen": round(sum(arr) / len(arr), 2), "median_fen": med}
        return out

    # Separate WEEKLY (bp) and FIXED (points) physical quota metrics strictly (NEVER mix!)
    by_contract: dict[str, dict[str, Any]] = {}
    for ctype in ("WEEKLY", "FIXED"):
        c_lots = [l for l in audit["quota_lots"] if l["contract_type"] == ctype]
        c_tasks = [tr for tr in task_records if tr["contract_type"] == ctype]
        c_sells = [o for o in sell_orders if o["contract_type"] == ctype]
        c_buys = [b for b in buy_orders if b["contract_type"] == ctype]
        c_settlements = [s for s in settlements if lots_by_id[s["lot_id"]]["contract_type"] == ctype]
        c_settled = [s for s in c_settlements if s["status"] == "SETTLED"]

        init_units = sum(int(l["initial_units"]) for l in c_lots)
        expired_units = sum(int(l["expired_units"]) for l in c_lots)
        purchased_expired_units = sum(int(l["expired_units"]) for l in c_lots if l["buyer_user_id"] is not None)
        seller_self_units = sum(int(lot_seller_task_consumed[l["lot_id"]]) for l in c_lots)
        buyer_task_units = sum(int(lot_buyer_task_consumed[l["lot_id"]]) for l in c_lots)
        shortage_units = sum(int(shortage_loss_by_lot[l["lot_id"]]) for l in c_lots)
        delivered_units = sum(int(s["expected_quantity_units"]) for s in c_settled)

        tasks_tot = len(c_tasks)
        tasks_comp = sum(1 for tr in c_tasks if tr["completed"])
        val_tot = sum(int(tr["value_fen"]) for tr in c_tasks)
        val_comp = sum(int(tr["value_fen"]) for tr in c_tasks if tr["completed"])

        unique_buy_filled = sum(1 for b in c_buys if b["status"] == "SETTLED")
        unique_sell_filled = sum(1 for o in c_sells if o["status"] == "SETTLED")

        lot_ledger_consumed = sum(int(l["consumed_units"]) for l in c_lots)
        if lot_ledger_consumed != seller_self_units + buyer_task_units + shortage_units:
            raise AssertionError(
                f"Quota consumption reconciliation mismatch ({ctype}): ledger={lot_ledger_consumed}, "
                f"seller_tasks={seller_self_units} + buyer_tasks={buyer_task_units} + shortage={shortage_units}"
            )

        by_contract[ctype] = {
            "unit_label": "bp" if ctype == "WEEKLY" else "点",
            "initial_native_units": init_units,
            "seller_self_consumed_units": seller_self_units,
            "buyer_task_consumed_units": buyer_task_units,
            "shortage_external_loss_units": shortage_units,
            "expired_units": expired_units,
            "purchased_expired_units": purchased_expired_units,
            "delivered_units": delivered_units,
            "purchased_utilization": _safe_ratio(buyer_task_units, delivered_units, "无已交割成交批次"),
            "purchased_expiry_rate": _safe_ratio(purchased_expired_units, delivered_units, "无已交割成交批次"),
            "overall_expiry_rate": _safe_ratio(expired_units, init_units, "无初始原生批次"),
            "tasks_completed": tasks_comp,
            "tasks_total": tasks_tot,
            "task_completion_rate": _safe_ratio(tasks_comp, tasks_tot, "无到期任务"),
            "value_weighted_fulfillment": _safe_ratio(val_comp, val_tot, "无任务总价值"),
            "buy_orders_submitted": len(c_buys),
            "buy_order_settled_rate": _safe_ratio(unique_buy_filled, len(c_buys), "无买单提交"),
            "sell_orders_submitted": len(c_sells),
            "sell_order_settled_rate": _safe_ratio(unique_sell_filled, len(c_sells), "无卖单提交"),
            "locked_count": len(c_settlements),
            "settled_count": len(c_settled),
            "settled_volume_fen": sum(int(s["price_fen"]) for s in c_settled),
            "delivery_success_rate": _safe_ratio(len(c_settled), len(c_settlements), "无锁定交割单"),
            "welfare_fen": contract_welfare[ctype],
            "completed_task_value_fen": contract_completed_value[ctype],
            "friction_fen": contract_friction[ctype],
            "prices_by_r_bucket": _summarize_r_prices(prices_by_r_bucket[ctype]),
        }

    # Diagnostic counters + full markdown trigger audit (distinguishing best_bid at listing vs trigger!)
    sellers = [a for a in blueprint.agents if a.side == "SELLER"]
    listed_sellers = {o["seller_user_id"] for o in sell_orders}
    markdown_events_raw = [e for e in market_events if e["event_type"] == "ORDER_MARKDOWN_TRIGGERED"]
    markdown_events_audit: list[dict[str, Any]] = []
    for me in markdown_events_raw:
        try:
            pl = json.loads(me["payload_json"])
        except Exception:
            pl = {}
        lid = me["lot_id"] or ""
        ord_row = sell_by_id.get(me["order_id"], {})
        markdown_events_audit.append(
            {
                "order_id": me["order_id"],
                "lot_id": lid,
                "seller_user_id": pl.get("seller_user_id") or ord_row.get("seller_user_id", ""),
                "contract_type": pl.get("contract_type") or ord_row.get("contract_type", ""),
                "triggered_at_s": int(me["sim_time_epoch_s"]),
                "quota_expires_at_s": pl.get("quota_expires_at_s") or ord_row.get("quota_expires_at_s"),
                "original_ask_price_fen": pl.get("original_ask_price_fen", ord_row.get("original_ask_price_fen")),
                "previous_price_fen": pl.get("previous_price_fen"),
                "new_price_fen": pl.get("new_price_fen"),
                "best_bid_at_listing_fen": best_bid_at_listing_by_lot.get(lid),
                "best_bid_at_trigger_fen": pl.get("best_bid_at_trigger_fen"),
                "effective_remaining_at_trigger_s": pl.get("effective_remaining_at_trigger_s"),
                "matched_immediately": bool(pl.get("matched_immediately", False)),
                "matched_price_fen": pl.get("matched_price_fen"),
                "unmatched_reason": pl.get("unmatched_reason", ""),
                "final_order_status": ord_row.get("status", ""),
            }
        )

    miss_summary = Counter(tr["miss_reason"] for tr in task_records if not tr["completed"])
    noop_reasons = Counter(d["reason"] for d in decision_records if d["action"] == "NOOP")

    # Full lot-level conservation ledger (1 row per initial lot, covering never-listed, unsold, and settled!)
    traceable_lots: list[dict[str, Any]] = []
    for lot in sorted(audit["quota_lots"], key=lambda x: str(x["lot_id"])):
        lid = str(lot["lot_id"])
        q_exp = int(lot["quota_expires_at_s"])
        avail_at_s = int(lot_available_at_by_id.get(lid, blueprint.start_time_s))
        init_term_s = max(0, q_exp - int(blueprint.start_time_s))
        entry_term_s = max(0, q_exp - avail_at_s)
        init_u = int(lot["initial_units"])
        s_self = int(lot_seller_task_consumed[lid])
        b_cons = int(lot_buyer_task_consumed[lid])
        short_loss = int(shortage_loss_by_lot[lid])
        exp_u = int(lot["expired_units"])
        rem_active = int(lot["seller_available_units"]) + int(lot["frozen_units"]) + int(lot["buyer_available_units"])

        if int(lot["consumed_units"]) != s_self + b_cons + short_loss:
            raise AssertionError(
                f"Lot {lid} consumed_units mismatch: db={lot['consumed_units']} != seller({s_self})+buyer({b_cons})+shortage({short_loss})"
            )
        if expect_drained:
            if rem_active != 0 or (s_self + b_cons + short_loss + exp_u) != init_u:
                raise AssertionError(
                    f"Lot {lid} terminal conservation failed: init={init_u} rem={rem_active} "
                    f"seller={s_self} buyer={b_cons} shortage={short_loss} expired={exp_u}"
                )
        else:
            if (rem_active + s_self + b_cons + short_loss + exp_u) != init_u:
                raise AssertionError(f"Lot {lid} interim conservation failed")

        st_win = settled_by_lot.get(lid)
        settled_at_s = int(st_win["executed_at_s"]) if (st_win and st_win["executed_at_s"] is not None) else None
        post_settle_usable_s = max(0, q_exp - settled_at_s) if settled_at_s is not None else None
        traceable_lots.append(
            {
                "lot_id": lid,
                "plan_id": str(lot["plan_id"]),
                "contract_type": str(lot["contract_type"]),
                "seller_user_id": str(lot["seller_user_id"]),
                "initial_units": init_u,
                "market_start_s": int(blueprint.start_time_s),
                "available_at_s": avail_at_s,
                "quota_expires_at_s": q_exp,
                "initial_term_s": init_term_s,
                "initial_term_hours": round(init_term_s / 3600.0, 2),
                "entry_term_s": entry_term_s,
                "entry_term_hours": round(entry_term_s / 3600.0, 2),
                "seller_self_consumed_units": s_self,
                "seller_self_tasks_completed": int(lot_seller_tasks_completed[lid]),
                "seller_self_task_value_fen": int(lot_seller_task_value[lid]),
                "settled_trade_id": str(st_win["trade_id"]) if st_win else None,
                "settled_settlement_id": str(st_win["settlement_id"]) if st_win else None,
                "buyer_user_id": str(lot["buyer_user_id"]) if lot["buyer_user_id"] is not None else None,
                "settled_at_s": settled_at_s,
                "post_settlement_usable_s": post_settle_usable_s,
                "actual_paid_fen": int(st_win["price_fen"]) if st_win else 0,
                "buyer_task_consumed_units": b_cons,
                "buyer_tasks_completed": int(lot_buyer_tasks_completed[lid]),
                "buyer_task_value_fen": int(lot_buyer_task_value[lid]),
                "shortage_external_loss_units": short_loss,
                "expired_units": exp_u,
                "expired_owner": "BUYER" if lot["buyer_user_id"] is not None else "SELLER",
                "conservation_ok": True,
            }
        )

    if sum(l["buyer_task_value_fen"] + l["seller_self_task_value_fen"] for l in traceable_lots) != total_completed_value_fen:
        raise AssertionError("Lot-level task value sum does not equal total completed task value")

    # Full traceable trade-attempt table: keeps EVERY lock attempt (SETTLED, FAILED, TIMEOUT, PENDING),
    # while strictly zeroing actual payment, friction, delivered units, buyer usage, task value, and buyer expiry on non-SETTLED rows!
    traceable_trades = []
    latest_lock_at_s: int | None = None
    for s in settlements:
        t = trades_by_id[s["trade_id"]]
        m = tmd_by_trade.get(s["trade_id"])
        lot = lots_by_id[s["lot_id"]]
        s_ord = sell_by_id.get(s["order_id"], {})
        q_exp = int(t["quota_expires_at_s"])
        avail_at_s = int(lot_available_at_by_id.get(str(s["lot_id"]), blueprint.start_time_s))
        init_term_s = max(0, q_exp - int(blueprint.start_time_s))
        entry_term_s = max(0, q_exp - avail_at_s)
        locked_s = int(t["accepted_at_s"])
        if latest_lock_at_s is None or locked_s > latest_lock_at_s:
            latest_lock_at_s = locked_s

        tid = str(s["trade_id"])
        is_settled = (
            s["status"] == "SETTLED"
            and lot["buyer_user_id"] == s["buyer_user_id"]
            and settled_by_lot.get(str(s["lot_id"]), {}).get("trade_id") == tid
        )
        if s["status"] == "SETTLED" and not is_settled:
            raise AssertionError(f"SETTLED trade {tid} failed holder consistency on lot {s['lot_id']}")

        b_cons_tr = int(settled_trade_buyer_consumed[tid]) if is_settled else 0
        b_tasks_tr = int(settled_trade_buyer_tasks[tid]) if is_settled else 0
        b_val_tr = int(settled_trade_buyer_value[tid]) if is_settled else 0
        b_exp_tr = int(lot["expired_units"]) if is_settled else 0
        guar_rem_s = int(m["effective_remaining_s"]) if m else (q_exp - int(t["delivery_deadline_at_s"]))
        lock_rem_s = max(0, q_exp - locked_s)
        post_settle_usable_tr_s = (
            max(0, q_exp - int(s["executed_at_s"]))
            if (is_settled and s["executed_at_s"] is not None)
            else 0
        )

        traceable_trades.append(
            {
                "trade_id": tid,
                "settlement_id": str(s["settlement_id"]),
                "sell_order_id": str(s["order_id"]),
                "buy_order_id": m["buy_order_id"] if m else None,
                "lot_id": str(s["lot_id"]),
                "plan_id": str(lot["plan_id"]),
                "contract_type": str(lot["contract_type"]),
                "seller_user_id": str(s["seller_user_id"]),
                "buyer_user_id": str(s["buyer_user_id"]),
                "lot_final_buyer_user_id": str(lot["buyer_user_id"]) if lot["buyer_user_id"] is not None else None,
                "quantity_units": int(s["expected_quantity_units"]),
                "price_fen": int(s["price_fen"]),
                "actual_paid_fen": int(s["price_fen"]) if is_settled else 0,
                "actual_delivered_units": int(s["expected_quantity_units"]) if is_settled else 0,
                "seller_original_ask_fen": int(s_ord["original_ask_price_fen"]) if s_ord else int(s["price_fen"]),
                "markdown_triggered": bool(int(s_ord.get("markdown_count", 0)) > 0) if s_ord else False,
                "buyer_friction_fen": int(blueprint.buyer_friction_fen) if is_settled else 0,
                "matched_tier_index": m["matched_tier_index"] if m else None,
                "market_start_s": int(blueprint.start_time_s),
                "available_at_s": avail_at_s,
                "quota_expires_at_s": q_exp,
                "initial_term_s": init_term_s,
                "initial_term_hours": round(init_term_s / 3600.0, 2),
                "entry_term_s": entry_term_s,
                "entry_term_hours": round(entry_term_s / 3600.0, 2),
                "lock_remaining_s": lock_rem_s,
                "effective_remaining_s": guar_rem_s,
                "guaranteed_remaining_s": guar_rem_s,
                "post_settlement_usable_s": post_settle_usable_tr_s,
                "match_mode": m["match_mode"] if m else "MANUAL_BUY",
                "locked_at_s": locked_s,
                "delivery_deadline_at_s": int(s["delivery_deadline_at_s"]),
                "executed_at_s": s["executed_at_s"],
                "status": str(s["status"]),
                "failure_code": str(s["failure_code"]),
                "buyer_task_consumed_units": b_cons_tr,
                "buyer_tasks_completed": b_tasks_tr,
                "buyer_task_value_fen": b_val_tr,
                "buyer_expired_units": b_exp_tr,
                # Legacy column strictly mirrors buyer post-purchase expiry (0 on non-SETTLED attempts!)
                "expired_units": b_exp_tr,
            }
        )

    # 4-way delivery success rates (attempt, unique locked lot, unique locked buyer; world-equal-weight aggregated across worlds)
    # + retry lot outcome breakdown (Section 5.3)
    unique_locked_lots = sorted({str(s["lot_id"]) for s in settlements})
    unique_settled_lots = sorted(settled_by_lot.keys())
    unique_locked_buyers = sorted({str(s["buyer_user_id"]) for s in settlements})
    unique_settled_buyers = sorted({str(s["buyer_user_id"]) for s in settled_settlements})
    settled_lots_by_buyer: dict[str, set[str]] = defaultdict(set)
    for lid, s_win in settled_by_lot.items():
        settled_lots_by_buyer[str(s_win["buyer_user_id"])].add(lid)

    attempts_by_lot: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for tr_row in sorted(traceable_trades, key=lambda x: (int(x["locked_at_s"]), str(x["settlement_id"]))):
        attempts_by_lot[str(tr_row["lot_id"])].append(tr_row)

    lots_with_first_failure = 0
    lots_retried_count = 0
    retried_succeeded_count = 0
    retried_succeeded_original_buyer = 0
    retried_succeeded_replaced_buyer = 0
    replaced_orig_buyer_got_other_lot = 0
    failed_never_delivered = 0
    retried_but_never_delivered = 0
    never_retried_never_delivered = 0
    never_delivered_orig_buyer_got_other_lot = 0
    retry_details: list[dict[str, Any]] = []

    for lid, att_list in sorted(attempts_by_lot.items()):
        if att_list[0]["status"] == "SETTLED":
            continue
        lots_with_first_failure += 1
        orig_buyer = str(att_list[0]["buyer_user_id"])
        is_retried = len(att_list) >= 2
        if is_retried:
            lots_retried_count += 1
        win = settled_by_lot.get(lid)
        other_lots_for_orig = sorted(settled_lots_by_buyer.get(orig_buyer, set()) - {lid})
        if win is not None:
            retried_succeeded_count += 1
            winner_buyer = str(win["buyer_user_id"])
            if winner_buyer == orig_buyer:
                retried_succeeded_original_buyer += 1
                outcome_cat = "ORIGINAL_BUYER_SUCCEEDED"
            else:
                retried_succeeded_replaced_buyer += 1
                if other_lots_for_orig:
                    replaced_orig_buyer_got_other_lot += 1
                outcome_cat = "REPLACED_BUYER_SUCCEEDED"
        else:
            failed_never_delivered += 1
            if is_retried:
                retried_but_never_delivered += 1
            else:
                never_retried_never_delivered += 1
            if other_lots_for_orig:
                never_delivered_orig_buyer_got_other_lot += 1
            winner_buyer = None
            outcome_cat = "NEVER_DELIVERED"

        retry_details.append(
            {
                "lot_id": lid,
                "attempt_count": len(att_list),
                "first_failure_code": str(att_list[0]["failure_code"]),
                "original_buyer_id": orig_buyer,
                "final_buyer_id": winner_buyer,
                "outcome": outcome_cat,
                "original_buyer_got_other_lot": bool(other_lots_for_orig),
                "other_settled_lot_ids": other_lots_for_orig,
            }
        )

    delivery_rates_4way = {
        "by_attempt": _safe_ratio(settled_count, locked_count, "无锁定交割尝试"),
        "by_unique_lot": _safe_ratio(len(unique_settled_lots), len(unique_locked_lots), "无曾锁定的唯一批次"),
        "by_unique_buyer": _safe_ratio(len(unique_settled_buyers), len(unique_locked_buyers), "无曾参与锁单的唯一买家"),
        "unique_locked_lots_count": len(unique_locked_lots),
        "unique_settled_lots_count": len(unique_settled_lots),
        "unique_locked_buyers_count": len(unique_locked_buyers),
        "unique_settled_buyers_count": len(unique_settled_buyers),
    }
    retry_lot_outcomes = {
        "lots_with_first_failure": lots_with_first_failure,
        "lots_retried_count": lots_retried_count,
        "retried_succeeded_count": retried_succeeded_count,
        "original_buyer_succeeded": retried_succeeded_original_buyer,
        "replaced_buyer_succeeded": retried_succeeded_replaced_buyer,
        "replaced_orig_buyer_got_other_lot": replaced_orig_buyer_got_other_lot,
        "never_delivered": failed_never_delivered,
        "retried_but_never_delivered": retried_but_never_delivered,
        "never_retried_never_delivered": never_retried_never_delivered,
        "never_delivered_orig_buyer_got_other_lot": never_delivered_orig_buyer_got_other_lot,
        "all_unfulfilled_orig_buyer_got_other_lot": replaced_orig_buyer_got_other_lot + never_delivered_orig_buyer_got_other_lot,
        "details": retry_details,
    }

    # 15-minute intraday activity & real opportunity telemetry (Section 2.2)
    opps = list(opportunity_records or [])
    trading_dur_s = max(900, int(trade_end_s) - int(blueprint.start_time_s))
    num_bins = max(1, (trading_dur_s + 899) // 900)
    opps_by_bin: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for op in opps:
        b_i = max(0, min(num_bins - 1, int(op.get("bin_index", 0))))
        opps_by_bin[b_i].append(op)

    trades_by_lock_bin: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for tr_row in traceable_trades:
        b_i = max(0, min(num_bins - 1, (int(tr_row["locked_at_s"]) - int(blueprint.start_time_s)) // 900))
        trades_by_lock_bin[b_i].append(tr_row)

    sell_intervals = [
        (
            int(o["created_at_ms"]) // 1000,
            int(o["locked_at_s"] or o["closed_at_s"] or o["listing_expires_at_s"]),
        )
        for o in sell_orders
    ]
    buy_intervals = [
        (
            int(b["created_at_s"]),
            int(b["locked_at_s"] or b["closed_at_s"] or b["expires_at_s"]),
        )
        for b in buy_orders
    ]

    intraday_15m_bins: list[dict[str, Any]] = []
    for bi in range(num_bins):
        b_start = int(blueprint.start_time_s) + bi * 900
        b_end = min(int(trade_end_s), b_start + 900)
        new_b = sum(1 for a in blueprint.agents if a.side == "BUYER" and b_start <= a.entry_time_s < b_end)
        new_s = sum(1 for a in blueprint.agents if a.side == "SELLER" and b_start <= a.entry_time_s < b_end)
        act_b = sum(1 for a in blueprint.agents if a.side == "BUYER" and a.entry_time_s < b_end)
        act_s = sum(1 for a in blueprint.agents if a.side == "SELLER" and a.entry_time_s < b_end)
        sellable_cnt = 0
        for lot_r in traceable_lots:
            lid = lot_r["lot_id"]
            if lot_r["available_at_s"] >= b_end or lot_r["quota_expires_at_s"] <= b_start:
                continue
            if lot_r["settled_at_s"] is not None and lot_r["settled_at_s"] < b_start:
                continue
            first_c = lot_seller_first_consume_s.get(lid)
            if first_c is not None and first_c < b_start:
                continue
            sellable_cnt += 1
        open_asks_bin = sum(1 for s0, s1 in sell_intervals if s0 < b_end and s1 >= b_start)
        open_bids_bin = sum(1 for b0, b1 in buy_intervals if b0 < b_end and b1 >= b_start)

        bin_opps = opps_by_bin.get(bi, [])
        cat_counts = Counter(str(op["category"]) for op in bin_opps)
        comp_spreads = [int(op["best_spread_fen"]) for op in bin_opps if op.get("best_spread_fen") is not None]
        uncrossed_spreads = [
            int(op["best_spread_fen"])
            for op in bin_opps
            if op["category"] == "PRICE_NOT_CROSSING" and op.get("best_spread_fen") is not None
        ]
        bin_tr = trades_by_lock_bin.get(bi, [])
        bin_locks = len(bin_tr)
        bin_settled = sum(1 for x in bin_tr if x["status"] == "SETTLED")
        bin_fail_reasons = Counter(str(x["failure_code"]) for x in bin_tr if x["status"] != "SETTLED")

        intraday_15m_bins.append(
            {
                "bin_index": bi,
                "bin_start_offset_s": bi * 900,
                "bin_end_offset_s": b_end - int(blueprint.start_time_s),
                "new_entries": new_b + new_s,
                "new_buyers": new_b,
                "new_sellers": new_s,
                "active_buyers": act_b,
                "active_sellers": act_s,
                "sellable_lots": sellable_cnt,
                "open_bids": open_bids_bin,
                "open_asks": open_asks_bin,
                "best_compatible_spread_fen": min(comp_spreads) if comp_spreads else None,
                "uncrossed_compatible_spread_min_fen": min(uncrossed_spreads) if uncrossed_spreads else None,
                "opportunities_by_category": {
                    "CROSSED_LOCKED": int(cat_counts.get("CROSSED_LOCKED", 0)),
                    "PRICE_NOT_CROSSING": int(cat_counts.get("PRICE_NOT_CROSSING", 0)),
                    "TERM_INCOMPATIBLE": int(cat_counts.get("TERM_INCOMPATIBLE", 0)),
                    "ONE_SIDED_ONLY": int(cat_counts.get("ONE_SIDED_ONLY", 0)),
                    "CONTRACT_MISMATCH": int(cat_counts.get("CONTRACT_MISMATCH", 0)),
                    "CANCEL_OR_REPRICE": int(cat_counts.get("CANCEL_OR_REPRICE", 0)),
                },
                "cancels_reprices": int(cat_counts.get("CANCEL_OR_REPRICE", 0)),
                "locks": bin_locks,
                "settled": bin_settled,
                "delivery_failed": bin_locks - bin_settled,
                "failed_by_reason": dict(bin_fail_reasons),
            }
        )

    # Shock-window activity (market-wide earliest shock & affected-agent personal shock windows)
    def _build_phase_stats(
        phase_key_field: str,
        allowed_phases: tuple[str, ...],
        agent_filter: set[str] | None,
        phase_bounds: dict[str, tuple[int, int]] | None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for ph in allowed_phases:
            ph_opps = [
                op
                for op in opps
                if op.get(phase_key_field) == ph
                and (agent_filter is None or op.get("agent_id") in agent_filter)
            ]
            ph_actions = Counter(str(op["action"]) for op in ph_opps)
            ph_cats = Counter(str(op["category"]) for op in ph_opps)
            # Match trades to phase using timestamps
            ph_trades: list[dict[str, Any]] = []
            for tr_r in traceable_trades:
                if agent_filter is not None and (
                    tr_r["buyer_user_id"] not in agent_filter and tr_r["seller_user_id"] not in agent_filter
                ):
                    continue
                lt = int(tr_r["locked_at_s"])
                if phase_bounds is not None and ph in phase_bounds:
                    lo, hi = phase_bounds[ph]
                    if lo <= lt < hi:
                        ph_trades.append(tr_r)
                elif ph == "NO_SHOCK":
                    ph_trades.append(tr_r)
                elif agent_filter is not None:
                    # Agent-level personal shock window
                    matched_agent_ph = False
                    for aid_chk in (tr_r["buyer_user_id"], tr_r["seller_user_id"]):
                        if aid_chk in agent_shock_windows:
                            as_, ae = agent_shock_windows[aid_chk]
                            tr_ph = "PRE_SHOCK" if lt < as_ else ("IN_SHOCK" if lt < ae else "POST_SHOCK")
                            if tr_ph == ph:
                                matched_agent_ph = True
                                break
                    if matched_agent_ph:
                        ph_trades.append(tr_r)
            present_cnt = None
            if phase_bounds is not None and ph in phase_bounds:
                _, hi = phase_bounds[ph]
                present_cnt = sum(
                    1
                    for a in blueprint.agents
                    if (agent_filter is None or a.agent_id in agent_filter) and a.entry_time_s < hi
                )
            elif ph == "NO_SHOCK":
                present_cnt = len(blueprint.agents)
            elif agent_filter is not None:
                present_cnt = len(agent_filter)

            locks_ph = len(ph_trades)
            settled_ph = sum(1 for x in ph_trades if x["status"] == "SETTLED")
            out[ph] = {
                "present_agents": present_cnt,
                "order_actions": dict(ph_actions),
                "opportunities_by_category": dict(ph_cats),
                "locks": locks_ph,
                "settled": settled_ph,
                "delivery_failed": locks_ph - settled_ph,
                "failed_by_reason": dict(Counter(str(x["failure_code"]) for x in ph_trades if x["status"] != "SETTLED")),
            }
        return out

    agent_shock_windows: dict[str, tuple[int, int]] = {}
    affected_agent_ids: set[str] = set()
    for sh in blueprint.shocks:
        for aid in sh.affected_agents:
            affected_agent_ids.add(aid)
            agent_shock_windows[aid] = (int(sh.trigger_at_s), int(sh.end_at_s))

    if blueprint.shocks:
        m_start = min(int(s.trigger_at_s) for s in blueprint.shocks)
        m_end = max(int(s.end_at_s) for s in blueprint.shocks)
        m_bounds = {
            "PRE_SHOCK": (int(blueprint.start_time_s), m_start),
            "IN_SHOCK": (m_start, m_end),
            "POST_SHOCK": (m_end, int(trade_end_s) + 1),
        }
        market_wide_phases = _build_phase_stats("market_shock_phase", ("PRE_SHOCK", "IN_SHOCK", "POST_SHOCK"), None, m_bounds)
        affected_phases = _build_phase_stats("agent_shock_phase", ("PRE_SHOCK", "IN_SHOCK", "POST_SHOCK"), affected_agent_ids, None)
        in_or_post_opps = sum(
            sum(affected_phases[p]["opportunities_by_category"].values()) for p in ("IN_SHOCK", "POST_SHOCK")
        )
        in_or_post_locks = sum(affected_phases[p]["locks"] for p in ("IN_SHOCK", "POST_SHOCK"))
        repricing_testable = (in_or_post_opps > 0 or in_or_post_locks > 0)
        repricing_note = None if repricing_testable else "受冲击主体在冲击窗口及之后无在场订单或可交易机会，无法检验冲击后再定价"
    else:
        m_start, m_end = None, None
        market_wide_phases = _build_phase_stats("market_shock_phase", ("NO_SHOCK",), None, None)
        affected_phases = {}
        repricing_testable = False
        repricing_note = "BASE 无外生冲击"

    shock_window_activity = {
        "shock_name": blueprint.shock_name,
        "market_earliest_shock_s": m_start,
        "market_latest_shock_end_s": m_end,
        "affected_agent_count": len(affected_agent_ids),
        "market_wide": market_wide_phases,
        "affected_agents": affected_phases,
        "repricing_testable": repricing_testable,
        "repricing_note": repricing_note,
    }

    total_tasks = len(task_records)
    completed_tasks = sum(1 for tr in task_records if tr["completed"])
    total_orders = len(buy_orders) + len(sell_orders)
    unique_settled_orders = sum(1 for b in buy_orders if b["status"] == "SETTLED") + sum(
        1 for o in sell_orders if o["status"] == "SETTLED"
    )

    # Pure canonical economic payload for result_digest (excludes wall-clock, paths, and empty-clock noise!)
    canonical_economic = {
        "engine_version": ENGINE_VERSION,
        "synthetic_data": True,
        "market_mode": blueprint.market_mode,
        "scenario_version": blueprint.scenario_version,
        "preset": blueprint.preset,
        "shock_name": blueprint.shock_name,
        "master_seed": blueprint.master_seed,
        "start_time_s": int(blueprint.start_time_s),
        "trade_end_s": int(trade_end_s),
        "consumption_end_s": int(blueprint.effective_consumption_end_s),
        "input_digest": blueprint.input_digest,
        "strategy_map": dict(sorted(strategy_map.items())),
        "welfare_fen": total_welfare_fen,
        "completed_task_value_fen": total_completed_value_fen,
        "friction_fen": total_friction_fen,
        "welfare_identity_ok": (total_welfare_fen == expected_welfare_fen),
        "conservation_ok": bool(conservation["ok"]),
        "early_entry_violation_count": total_early_violations,
        "terminal_drain": {
            "open_sell_orders_end": open_sells_end,
            "open_buy_orders_end": open_buys_end,
            "pending_settlements_end": pending_settlements_end,
            "total_frozen_fen_end": total_frozen_fen_end,
        },
        "by_side": side_totals,
        "by_contract": by_contract,
        "consumption_window_split": consumption_window_split,
        "delivery_rates_4way": delivery_rates_4way,
        "retry_lot_outcomes": retry_lot_outcomes,
        "agents": agent_metrics,
        "lots": traceable_lots,
        "trades": traceable_trades,
    }
    result_digest = canonical_sha256(canonical_economic)

    market_metrics = {
        "agent_count": len(blueprint.agents),
        "seller_listing_rate": _safe_ratio(len(listed_sellers), len(sellers), "无卖方主体"),
        "buy_orders_submitted": len(buy_orders),
        "sell_orders_submitted": len(sell_orders),
        "unique_order_settled_rate": _safe_ratio(unique_settled_orders, total_orders, "无挂单"),
        "locked_count": locked_count,
        "settled_count": settled_count,
        "settled_volume_fen": settled_volume_fen,
        "latest_lock_at_s": latest_lock_at_s,
        "latest_lock_offset_s": (latest_lock_at_s - int(blueprint.start_time_s)) if latest_lock_at_s is not None else None,
        "delivery_success_rate": _safe_ratio(settled_count, locked_count, "无锁定成交"),
        "delivery_rates_4way": delivery_rates_4way,
        "retry_lot_outcomes": {k: v for k, v in retry_lot_outcomes.items() if k != "details"},
        "failure_reasons": dict(failure_reasons),
        "markdown_triggered_count": len(markdown_events_raw),
        "mean_match_wait_s": round(sum(match_wait_s_list) / len(match_wait_s_list), 2) if match_wait_s_list else None,
        "mean_delivery_latency_s": round(sum(delivery_latency_s_list) / len(delivery_latency_s_list), 2) if delivery_latency_s_list else None,
        "tasks_completed": completed_tasks,
        "tasks_total": total_tasks,
        "task_completion_rate": _safe_ratio(completed_tasks, total_tasks, "无到期任务"),
        "in_trading_tasks_completed": int(consumption_window_split["in_trading"]["tasks_completed"]),
        "post_close_tasks_completed": int(consumption_window_split["post_close"]["tasks_completed"]),
        "in_trading_task_value_fen": int(consumption_window_split["in_trading"]["task_value_completed_fen"]),
        "post_close_task_value_fen": int(consumption_window_split["post_close"]["task_value_completed_fen"]),
        "mean_agent_utility_fen": round(total_welfare_fen / max(1, len(blueprint.agents)), 2),
        "market_events_count": len(market_events),
        "ledger_entries_count": len(ledger_entries),
        "task_miss_reasons": dict(miss_summary),
        "top_noop_reasons": dict(noop_reasons.most_common(8)),
        "zero_trade_diagnosis": (
            "零成交：查看 task_miss_reasons / top_noop_reasons（可能为全体 PASS/HOLD、价格不相交、有效剩余时长不足或预算约束）"
            if settled_count == 0
            else None
        ),
    }

    return {
        **canonical_economic,
        "market_metrics": market_metrics,
        "markdown_events": markdown_events_audit,
        "intraday_15m_bins": intraday_15m_bins,
        "shock_window_activity": shock_window_activity,
        "opportunity_records_count": len(opps),
        "result_digest": result_digest,
        "conservation": conservation,
        "timeline": timeline,
        "receipts_count": len(receipt_records),
        "decisions_count": len(decision_records),
    }
