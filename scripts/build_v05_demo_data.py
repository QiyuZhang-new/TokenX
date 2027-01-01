#!/usr/bin/env python3
"""Precompute authoritative TokenX v0.5 browser demo grid via real C++20 + C2CExchangeService.

Zero approximation: every preview, order lock, idempotent replay, settlement, consumption,
expiry, shortage refund, D vs D+1s timeout boundary, and resting-order cancellation is
executed against isolated temporary SQLite databases using the real C2CExchangeService and
C++20 _tokenx_c2c_core matching/settlement kernel.

Never reads or writes data/c2c/tokenx_c2c.db.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tokenx.c2c.clock import format_beijing_display as format_beijing_time, parse_beijing_time
from tokenx.c2c.service import C2CExchangeService
from tokenx.c2c.sim.experiment import compute_code_fingerprint

DEFAULT_OUT_PATH = REPO_ROOT / "evidence_v05" / "public" / "exchange_grid.json"
PUBLIC_DIR = REPO_ROOT / "evidence_v05" / "public"

TIME_SLOTS = [
    ("175000", "17:50:00", "2026-12-31T17:50:00+08:00"),
    ("175001", "17:50:01", "2026-12-31T17:50:01+08:00"),
    ("175500", "17:55:00", "2026-12-31T17:55:00+08:00"),
    ("180001", "18:00:01", "2026-12-31T18:00:01+08:00"),
]
TIER2_4H_OPTIONS = [14, 17, 19]
ORD_A_ASK_OPTIONS = [15, 18]
ORD_B_ASK_OPTIONS = [11, 13]
FIXED_BID_OPTIONS = [8, 9, 11]
BUYER_FIRST_LOTS = [
    ("2200", "LOT-PRO-A", "seller_alice", "2026-12-31 22:00:00", "4h 档可用（22:00 到期）"),
    ("2000", "LOT-PRO-B", "seller_bob", "2026-12-31 20:00:00", "2h 档临期（20:00 到期）"),
]
BUYER_FIRST_ASKS = [15, 18]


def _extract_wallets(svc: C2CExchangeService, user_ids: list[str]) -> dict[str, dict[str, Any]]:
    st = svc.get_system_state(active_user_id=user_ids[0])
    by_id = {u["user_id"]: u for u in st["users"]}
    out: dict[str, dict[str, Any]] = {}
    for uid in user_ids:
        u = by_id[uid]
        out[uid] = {
            "display_name": u["display_name"],
            "initial_fen": int(u["initial_fen"]),
            "available_fen": int(u["available_fen"]),
            "frozen_fen": int(u["frozen_fen"]),
            "open_bid_frozen_fen": int(u["open_bid_frozen_fen"]),
            "pending_settlement_frozen_fen": int(u["pending_settlement_frozen_fen"]),
        }
    return out


def _extract_lot(svc: C2CExchangeService, lot_id: str) -> dict[str, Any]:
    audit = svc.export_full_audit()
    for lot in audit["quota_lots"]:
        if lot["lot_id"] == lot_id:
            return {
                "lot_id": lot["lot_id"],
                "plan_id": lot["plan_id"],
                "contract_type": lot["contract_type"],
                "seller_user_id": lot["seller_user_id"],
                "buyer_user_id": lot["buyer_user_id"],
                "quota_expires_at_s": int(lot["quota_expires_at_s"]),
                "quota_expires_display": format_beijing_time(int(lot["quota_expires_at_s"])),
                "initial_units": int(lot["initial_units"]),
                "seller_available_units": int(lot["seller_available_units"]),
                "frozen_units": int(lot["frozen_units"]),
                "buyer_available_units": int(lot["buyer_available_units"]),
                "consumed_units": int(lot["consumed_units"]),
                "expired_units": int(lot["expired_units"]),
            }
    raise KeyError(f"Lot {lot_id} not found")


def _extract_settlement(svc: C2CExchangeService, settlement_id: str) -> dict[str, Any]:
    audit = svc.export_full_audit()
    for s in audit["settlements"]:
        if s["settlement_id"] == settlement_id:
            return {
                "settlement_id": s["settlement_id"],
                "trade_id": s["trade_id"],
                "status": s["status"],
                "failure_code": s.get("failure_code", ""),
                "failure_reason": s.get("failure_reason", ""),
                "delivery_deadline_at_s": int(s["delivery_deadline_at_s"]),
                "delivery_deadline_display": format_beijing_time(int(s["delivery_deadline_at_s"])),
            }
    raise KeyError(f"Settlement {settlement_id} not found")


def _extract_trade(svc: C2CExchangeService, trade_id: str) -> dict[str, Any]:
    audit = svc.export_full_audit()
    for t in audit["trades"]:
        if t["trade_id"] == trade_id:
            return {
                "trade_id": t["trade_id"],
                "status": t["status"],
                "price_fen": int(t["price_fen"]),
                "quantity_units": int(t["quantity_units"]),
                "buyer_user_id": t["buyer_user_id"],
                "seller_user_id": t["seller_user_id"],
                "lot_id": t["lot_id"],
                "match_mode": t.get("match_mode", ""),
                "cancel_reason": t.get("cancel_reason", ""),
            }
    raise KeyError(f"Trade {trade_id} not found")


def _compact_candidate(c: dict[str, Any], alias_map: dict[str, str]) -> dict[str, Any]:
    oid = c.get("order_id", "")
    bid_id = c.get("buy_order_id", "")
    return {
        "order_id": oid,
        "buy_order_id": bid_id,
        "alias": alias_map.get(oid, alias_map.get(bid_id, oid or bid_id)),
        "seller_user_id": c.get("seller_user_id", ""),
        "seller_name": c.get("seller_name", ""),
        "buyer_user_id": c.get("buyer_user_id", ""),
        "buyer_name": c.get("buyer_name", ""),
        "quota_expires_at_s": int(c.get("quota_expires_at_s", 0) or 0),
        "quota_expires_display": c.get("quota_expires_display", ""),
        "delivery_deadline_at_s": int(c.get("delivery_deadline_at_s", 0) or 0),
        "delivery_deadline_display": c.get("delivery_deadline_display", ""),
        "effective_remaining_s": int(c.get("effective_remaining_s", 0) or 0),
        "effective_remaining_display": c.get("effective_remaining_display", ""),
        "matched_tier_index": c.get("matched_tier_index"),
        "matched_tier_min_remaining_s": int(c.get("matched_tier_min_remaining_s", 0) or 0),
        "effective_bid_fen": int(c.get("effective_bid_fen", 0) or 0),
        "ask_price_fen": int(c.get("ask_price_fen", 0) or 0),
        "limit_surplus_fen": int(c.get("savings_fen", 0) or 0),
        "locked_price_fen": int(c.get("locked_price_fen", 0) or 0),
        "eligible": bool(c.get("eligible", False)),
        "reject_code": c.get("reject_code", ""),
        "reject_reason": c.get("reject_reason", ""),
        "priority_seq": int(c.get("counterparty_priority_seq", 0) or 0),
        "rank": c.get("rank"),
    }


def _setup_weekly_taker_db(
    db_path: Path,
    *,
    target_iso: str,
    ord_a_ask_yuan: int,
    ord_b_ask_yuan: int,
) -> tuple[C2CExchangeService, dict[str, str]]:
    svc = C2CExchangeService(db_path=db_path, deterministic_ids=True)
    alias_map = {"ORD-A": "ORD-A", "ORD-A2": "ORD-A2", "ORD-B": "ORD-B"}
    if ord_a_ask_yuan != 15:
        svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
        svc.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
        _, r_a, _ = svc.create_sell_order(
            actor_user_id="seller_alice",
            lot_id="LOT-PRO-A",
            ask_price_fen=ord_a_ask_yuan * 100,
            listing_expires_at="2026-12-31T21:00:00+08:00",
        )
        _, r_a2, _ = svc.create_sell_order(
            actor_user_id="seller_charlie",
            lot_id="LOT-PRO-A2",
            ask_price_fen=ord_a_ask_yuan * 100,
            listing_expires_at="2026-12-31T21:00:00+08:00",
        )
        alias_map[r_a["order_id"]] = "ORD-A"
        alias_map[r_a2["order_id"]] = "ORD-A2"
    if ord_b_ask_yuan != 11:
        svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")
        _, r_b, _ = svc.create_sell_order(
            actor_user_id="seller_bob",
            lot_id="LOT-PRO-B",
            ask_price_fen=ord_b_ask_yuan * 100,
            listing_expires_at="2026-12-31T19:30:00+08:00",
        )
        alias_map[r_b["order_id"]] = "ORD-B"
    target_s = parse_beijing_time(target_iso)
    cur_s = int(svc.get_system_state()["clock"]["epoch_s"])
    if target_s > cur_s:
        svc.advance_clock(target_time=target_s, actor_user_id="system")
    return svc, alias_map


def _run_matched_branches(
    *,
    rebuild_to_submit: Any,
    buyer_id: str,
    seller_id: str,
    lot_id: str,
    settlement_id: str,
    trade_id: str,
    delivery_deadline_at_s: int,
    quota_expires_at_s: int,
    consume_units: int,
    shortage_units: int,
    wallet_users: list[str],
    case_id: str,
) -> dict[str, Any]:
    branches: dict[str, Any] = {}

    # Branch 1: at_D_still_pending -> settle_normal -> consume_and_expire
    with tempfile.TemporaryDirectory() as td:
        svc = rebuild_to_submit(Path(td) / "b1.db")
        cur_s = int(svc.get_system_state()["clock"]["epoch_s"])
        if delivery_deadline_at_s > cur_s:
            svc.advance_clock(target_time=delivery_deadline_at_s, actor_user_id="system")
        st_at_d = _extract_settlement(svc, settlement_id)
        tr_at_d = _extract_trade(svc, trade_id)
        assert st_at_d["status"] == "PENDING", f"{case_id}: expected PENDING at exact D, got {st_at_d}"
        assert tr_at_d["status"] == "PENDING_SETTLEMENT"
        branches["at_D_still_pending"] = {
            "clock_epoch_s": delivery_deadline_at_s,
            "clock_display": format_beijing_time(delivery_deadline_at_s),
            "settlement_status": st_at_d["status"],
            "trade_status": tr_at_d["status"],
            "wallets": _extract_wallets(svc, wallet_users),
            "lot": _extract_lot(svc, lot_id),
            "conservation_ok": bool(svc.get_system_state()["conservation"]["ok"]),
        }

        settle_key = f"settle-{case_id}"
        _, s_res, s_rep1 = svc.execute_settlement(
            settlement_id=settlement_id,
            actor_user_id=seller_id,
            fault_mode="NONE",
            idempotency_key=settle_key,
        )
        _, s_res2, s_rep2 = svc.execute_settlement(
            settlement_id=settlement_id,
            actor_user_id=seller_id,
            fault_mode="NONE",
            idempotency_key=settle_key,
        )
        assert s_rep1 is False and s_rep2 is True
        st_settled = _extract_settlement(svc, settlement_id)
        tr_settled = _extract_trade(svc, trade_id)
        assert st_settled["status"] == "SETTLED" and tr_settled["status"] == "SETTLED"
        branches["settle_normal"] = {
            "clock_epoch_s": delivery_deadline_at_s,
            "clock_display": format_beijing_time(delivery_deadline_at_s),
            "settlement_status": st_settled["status"],
            "trade_status": tr_settled["status"],
            "idempotency_verified": {
                "key": settle_key,
                "first_replay": s_rep1,
                "second_replay": s_rep2,
                "same_result": s_res.get("status") == s_res2.get("status"),
            },
            "wallets": _extract_wallets(svc, wallet_users),
            "lot": _extract_lot(svc, lot_id),
            "conservation_ok": bool(svc.get_system_state()["conservation"]["ok"]),
        }

        svc.consume_quota(
            actor_user_id=buyer_id,
            lot_id=lot_id,
            amount_units=consume_units,
            note="v0.5 演示模拟使用",
            idempotency_key=f"consume-{case_id}",
        )
        svc.advance_clock(target_time=quota_expires_at_s + 60, actor_user_id="system")
        lot_after_exp = _extract_lot(svc, lot_id)
        assert lot_after_exp["consumed_units"] == consume_units
        assert lot_after_exp["expired_units"] == lot_after_exp["initial_units"] - consume_units
        assert lot_after_exp["buyer_available_units"] == 0
        branches["consume_and_expire"] = {
            "clock_epoch_s": quota_expires_at_s + 60,
            "clock_display": format_beijing_time(quota_expires_at_s + 60),
            "consumed_units": consume_units,
            "expired_units": lot_after_exp["expired_units"],
            "wallets": _extract_wallets(svc, wallet_users),
            "lot": lot_after_exp,
            "conservation_ok": bool(svc.get_system_state()["conservation"]["ok"]),
        }
        svc.close()

    # Branch 2: shortage_refund (isolated from submit)
    with tempfile.TemporaryDirectory() as td:
        svc = rebuild_to_submit(Path(td) / "b2.db")
        cur_s = int(svc.get_system_state()["clock"]["epoch_s"])
        if delivery_deadline_at_s > cur_s:
            svc.advance_clock(target_time=delivery_deadline_at_s, actor_user_id="system")
        short_key = f"shortage-{case_id}"
        _, sh1, rep1 = svc.execute_settlement(
            settlement_id=settlement_id,
            actor_user_id="system",
            fault_mode="SHORTAGE",
            actual_deliverable_units=shortage_units,
            idempotency_key=short_key,
        )
        _, sh2, rep2 = svc.execute_settlement(
            settlement_id=settlement_id,
            actor_user_id="system",
            fault_mode="SHORTAGE",
            actual_deliverable_units=shortage_units,
            idempotency_key=short_key,
        )
        assert rep1 is False and rep2 is True
        st_sh = _extract_settlement(svc, settlement_id)
        tr_sh = _extract_trade(svc, trade_id)
        assert st_sh["status"] == "FAILED" and tr_sh["status"] == "FAILED"
        branches["shortage_refund"] = {
            "clock_epoch_s": delivery_deadline_at_s,
            "clock_display": format_beijing_time(delivery_deadline_at_s),
            "actual_deliverable_units": shortage_units,
            "settlement_status": st_sh["status"],
            "failure_code": st_sh["failure_code"],
            "failure_reason": st_sh["failure_reason"],
            "trade_status": tr_sh["status"],
            "idempotency_verified": {
                "key": short_key,
                "first_replay": rep1,
                "second_replay": rep2,
                "same_result": sh1.get("status") == sh2.get("status"),
            },
            "wallets": _extract_wallets(svc, wallet_users),
            "lot": _extract_lot(svc, lot_id),
            "conservation_ok": bool(svc.get_system_state()["conservation"]["ok"]),
        }
        svc.close()

    # Branch 3: timeout_at_D_plus_1 (isolated from submit)
    with tempfile.TemporaryDirectory() as td:
        svc = rebuild_to_submit(Path(td) / "b3.db")
        cur_s = int(svc.get_system_state()["clock"]["epoch_s"])
        if delivery_deadline_at_s > cur_s:
            svc.advance_clock(target_time=delivery_deadline_at_s, actor_user_id="system")
        assert _extract_settlement(svc, settlement_id)["status"] == "PENDING"
        svc.advance_clock(target_time=delivery_deadline_at_s + 1, actor_user_id="system")
        st_to = _extract_settlement(svc, settlement_id)
        tr_to = _extract_trade(svc, trade_id)
        assert st_to["status"] == "TIMEOUT" and tr_to["status"] == "TIMEOUT"
        branches["timeout_at_D_plus_1"] = {
            "clock_epoch_s": delivery_deadline_at_s + 1,
            "clock_display": format_beijing_time(delivery_deadline_at_s + 1),
            "settlement_status": st_to["status"],
            "failure_code": st_to["failure_code"],
            "failure_reason": st_to["failure_reason"],
            "trade_status": tr_to["status"],
            "wallets": _extract_wallets(svc, wallet_users),
            "lot": _extract_lot(svc, lot_id),
            "conservation_ok": bool(svc.get_system_state()["conservation"]["ok"]),
        }
        svc.close()

    return branches


def build_weekly_taker_case(
    *,
    time_code: str,
    time_label: str,
    time_iso: str,
    tier2_4h_yuan: int,
    ord_a_ask_yuan: int,
    ord_b_ask_yuan: int,
) -> dict[str, Any]:
    case_id = f"WT_{time_code}_T{tier2_4h_yuan}_A{ord_a_ask_yuan}_B{ord_b_ask_yuan}"
    tiers = [
        {"min_remaining_s": 7200, "limit_fen": 1200},
        {"min_remaining_s": 14400, "limit_fen": tier2_4h_yuan * 100},
        {"min_remaining_s": 28800, "limit_fen": 2400},
    ]
    bid_exp = "2026-12-31T19:00:00+08:00"
    wallet_users = ["buyer_chen", "seller_alice", "seller_bob", "seller_charlie"]

    with tempfile.TemporaryDirectory() as td:
        svc, alias_map = _setup_weekly_taker_db(
            Path(td) / "main.db",
            target_iso=time_iso,
            ord_a_ask_yuan=ord_a_ask_yuan,
            ord_b_ask_yuan=ord_b_ask_yuan,
        )
        initial_wallets = _extract_wallets(svc, wallet_users)
        prev = svc.preview_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at=bid_exp,
            tiers=tiers,
        )
        submit_key = f"submit-{case_id}"
        _, sub1, rep1 = svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at=bid_exp,
            tiers=tiers,
            idempotency_key=submit_key,
        )
        wallets_after_1 = _extract_wallets(svc, wallet_users)
        _, sub2, rep2 = svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at=bid_exp,
            tiers=tiers,
            idempotency_key=submit_key,
        )
        wallets_after_2 = _extract_wallets(svc, wallet_users)
        assert rep1 is False and rep2 is True
        assert wallets_after_1 == wallets_after_2
        cons_submit = bool(svc.get_system_state()["conservation"]["ok"])
        assert cons_submit

        matched = bool(sub1["matched"])
        submit_block: dict[str, Any] = {
            "matched": matched,
            "buy_order_id": sub1["buy_order_id"],
            "status": sub1["status"],
            "reserved_max_fen": int(sub1["max_limit_fen"]),
            "unmatched_reason": sub1.get("unmatched_reason", ""),
            "idempotency_verified": {
                "key": submit_key,
                "first_replay": rep1,
                "second_replay": rep2,
                "wallets_identical": wallets_after_1 == wallets_after_2,
            },
            "wallets": wallets_after_1,
            "conservation_ok": cons_submit,
        }

        if matched:
            m = sub1["match"]
            lot_id = m["lot_id"]
            order_id = m["order_id"]
            seller_id = "seller_alice" if lot_id == "LOT-PRO-A" else ("seller_bob" if lot_id == "LOT-PRO-B" else "seller_charlie")
            submit_block["match"] = {
                "order_id": order_id,
                "alias": alias_map.get(order_id, order_id),
                "lot_id": lot_id,
                "seller_user_id": seller_id,
                "trade_id": m["trade_id"],
                "settlement_id": m["settlement_id"],
                "match_mode": m["match_mode"],
                "locked_price_fen": int(m["locked_price_fen"]),
                "effective_bid_fen": int(m["effective_bid_fen"]),
                "ask_price_fen": int(m["ask_price_fen"]),
                "limit_surplus_fen": int(m["savings_fen"]),
                "refunded_reserve_fen": int(m["refunded_reserve_fen"]),
                "matched_tier_index": int(m["matched_tier_index"]),
                "matched_tier_min_remaining_s": int(m["matched_tier_min_remaining_s"]),
                "delivery_deadline_at_s": int(m["delivery_deadline_at_s"]),
                "delivery_deadline_display": m["delivery_deadline_display"],
                "effective_remaining_s": int(m["effective_remaining_s"]),
                "quota_expires_at_s": int(m["quota_expires_at_s"]),
                "quota_expires_display": m["quota_expires_display"],
            }
            submit_block["lot"] = _extract_lot(svc, lot_id)
            svc.close()

            def _rebuild(p: Path) -> C2CExchangeService:
                s, _ = _setup_weekly_taker_db(
                    p,
                    target_iso=time_iso,
                    ord_a_ask_yuan=ord_a_ask_yuan,
                    ord_b_ask_yuan=ord_b_ask_yuan,
                )
                s.create_buy_order(
                    actor_user_id="buyer_chen",
                    plan_id="PLAN-PRO100-WEEKLY",
                    quantity_units=3000,
                    expires_at=bid_exp,
                    tiers=tiers,
                    idempotency_key=submit_key,
                )
                return s

            branches = _run_matched_branches(
                rebuild_to_submit=_rebuild,
                buyer_id="buyer_chen",
                seller_id=seller_id,
                lot_id=lot_id,
                settlement_id=m["settlement_id"],
                trade_id=m["trade_id"],
                delivery_deadline_at_s=int(m["delivery_deadline_at_s"]),
                quota_expires_at_s=int(m["quota_expires_at_s"]),
                consume_units=1200,
                shortage_units=2800,
                wallet_users=wallet_users,
                case_id=case_id,
            )
        else:
            cancel_key = f"cancel-{case_id}"
            _, c1, crep1 = svc.cancel_buy_order(
                actor_user_id="buyer_chen",
                buy_order_id=sub1["buy_order_id"],
                idempotency_key=cancel_key,
            )
            _, c2, crep2 = svc.cancel_buy_order(
                actor_user_id="buyer_chen",
                buy_order_id=sub1["buy_order_id"],
                idempotency_key=cancel_key,
            )
            assert crep1 is False and crep2 is True
            branches = {
                "cancel_resting": {
                    "buy_order_id": sub1["buy_order_id"],
                    "status": c1["status"],
                    "idempotency_verified": {
                        "key": cancel_key,
                        "first_replay": crep1,
                        "second_replay": crep2,
                        "same_result": c1.get("status") == c2.get("status"),
                    },
                    "wallets": _extract_wallets(svc, wallet_users),
                    "conservation_ok": bool(svc.get_system_state()["conservation"]["ok"]),
                }
            }
            svc.close()

    return {
        "case_id": case_id,
        "mode": "weekly_taker",
        "params": {
            "time_code": time_code,
            "time_label": time_label,
            "time_iso": time_iso,
            "tier2_4h_yuan": tier2_4h_yuan,
            "ord_a_ask_yuan": ord_a_ask_yuan,
            "ord_b_ask_yuan": ord_b_ask_yuan,
            "tiers": tiers,
        },
        "repro_cmd": f"PYTHONPATH=src python3 scripts/build_v05_demo_data.py --repro-case {case_id}",
        "clock_epoch_s": int(prev["clock_epoch_s"]),
        "clock_display": prev["clock_display"],
        "initial_wallets": initial_wallets,
        "preview": {
            "matched": bool(prev["matched"]),
            "selected": _compact_candidate(prev["selected"], alias_map) if prev.get("selected") else None,
            "candidates": [_compact_candidate(c, alias_map) for c in prev.get("candidates", [])],
        },
        "submit": submit_block,
        "branches": branches,
    }


def build_fixed_taker_case(*, bid_yuan: int) -> dict[str, Any]:
    case_id = f"FT_175000_B{bid_yuan}"
    tiers = [{"min_remaining_s": 7200, "limit_fen": bid_yuan * 100}]
    bid_exp = "2026-12-31T21:00:00+08:00"
    wallet_users = ["buyer_diana", "seller_alice", "seller_bob"]
    alias_map = {"ORD-E": "ORD-E", "ORD-E2": "ORD-E2"}

    with tempfile.TemporaryDirectory() as td:
        svc = C2CExchangeService(db_path=Path(td) / "fixed.db", deterministic_ids=True)
        initial_wallets = _extract_wallets(svc, wallet_users)
        prev = svc.preview_buy_order(
            actor_user_id="buyer_diana",
            plan_id="PLAN-API-FIXED-A",
            quantity_units=6000,
            expires_at=bid_exp,
            tiers=tiers,
        )
        submit_key = f"submit-{case_id}"
        _, sub1, rep1 = svc.create_buy_order(
            actor_user_id="buyer_diana",
            plan_id="PLAN-API-FIXED-A",
            quantity_units=6000,
            expires_at=bid_exp,
            tiers=tiers,
            idempotency_key=submit_key,
        )
        w1 = _extract_wallets(svc, wallet_users)
        _, sub2, rep2 = svc.create_buy_order(
            actor_user_id="buyer_diana",
            plan_id="PLAN-API-FIXED-A",
            quantity_units=6000,
            expires_at=bid_exp,
            tiers=tiers,
            idempotency_key=submit_key,
        )
        w2 = _extract_wallets(svc, wallet_users)
        assert rep1 is False and rep2 is True and w1 == w2
        cons_submit = bool(svc.get_system_state()["conservation"]["ok"])
        assert cons_submit

        matched = bool(sub1["matched"])
        submit_block: dict[str, Any] = {
            "matched": matched,
            "buy_order_id": sub1["buy_order_id"],
            "status": sub1["status"],
            "reserved_max_fen": int(sub1["max_limit_fen"]),
            "unmatched_reason": sub1.get("unmatched_reason", ""),
            "idempotency_verified": {
                "key": submit_key,
                "first_replay": rep1,
                "second_replay": rep2,
                "wallets_identical": w1 == w2,
            },
            "wallets": w1,
            "conservation_ok": cons_submit,
        }

        if matched:
            m = sub1["match"]
            lot_id = m["lot_id"]
            seller_id = "seller_alice" if lot_id == "LOT-FIX-E" else "seller_bob"
            submit_block["match"] = {
                "order_id": m["order_id"],
                "alias": alias_map.get(m["order_id"], m["order_id"]),
                "lot_id": lot_id,
                "seller_user_id": seller_id,
                "trade_id": m["trade_id"],
                "settlement_id": m["settlement_id"],
                "match_mode": m["match_mode"],
                "locked_price_fen": int(m["locked_price_fen"]),
                "effective_bid_fen": int(m["effective_bid_fen"]),
                "ask_price_fen": int(m["ask_price_fen"]),
                "limit_surplus_fen": int(m["savings_fen"]),
                "refunded_reserve_fen": int(m["refunded_reserve_fen"]),
                "matched_tier_index": int(m["matched_tier_index"]),
                "matched_tier_min_remaining_s": int(m["matched_tier_min_remaining_s"]),
                "delivery_deadline_at_s": int(m["delivery_deadline_at_s"]),
                "delivery_deadline_display": m["delivery_deadline_display"],
                "effective_remaining_s": int(m["effective_remaining_s"]),
                "quota_expires_at_s": int(m["quota_expires_at_s"]),
                "quota_expires_display": m["quota_expires_display"],
            }
            submit_block["lot"] = _extract_lot(svc, lot_id)
            svc.close()

            def _rebuild(p: Path) -> C2CExchangeService:
                s = C2CExchangeService(db_path=p, deterministic_ids=True)
                s.create_buy_order(
                    actor_user_id="buyer_diana",
                    plan_id="PLAN-API-FIXED-A",
                    quantity_units=6000,
                    expires_at=bid_exp,
                    tiers=tiers,
                    idempotency_key=submit_key,
                )
                return s

            branches = _run_matched_branches(
                rebuild_to_submit=_rebuild,
                buyer_id="buyer_diana",
                seller_id=seller_id,
                lot_id=lot_id,
                settlement_id=m["settlement_id"],
                trade_id=m["trade_id"],
                delivery_deadline_at_s=int(m["delivery_deadline_at_s"]),
                quota_expires_at_s=int(m["quota_expires_at_s"]),
                consume_units=4200,
                shortage_units=5500,
                wallet_users=wallet_users,
                case_id=case_id,
            )
        else:
            cancel_key = f"cancel-{case_id}"
            _, c1, crep1 = svc.cancel_buy_order(
                actor_user_id="buyer_diana",
                buy_order_id=sub1["buy_order_id"],
                idempotency_key=cancel_key,
            )
            _, c2, crep2 = svc.cancel_buy_order(
                actor_user_id="buyer_diana",
                buy_order_id=sub1["buy_order_id"],
                idempotency_key=cancel_key,
            )
            assert crep1 is False and crep2 is True
            branches = {
                "cancel_resting": {
                    "buy_order_id": sub1["buy_order_id"],
                    "status": c1["status"],
                    "idempotency_verified": {
                        "key": cancel_key,
                        "first_replay": crep1,
                        "second_replay": crep2,
                        "same_result": c1.get("status") == c2.get("status"),
                    },
                    "wallets": _extract_wallets(svc, wallet_users),
                    "conservation_ok": bool(svc.get_system_state()["conservation"]["ok"]),
                }
            }
            svc.close()

    return {
        "case_id": case_id,
        "mode": "fixed_taker",
        "params": {
            "bid_yuan": bid_yuan,
            "quantity_units": 6000,
            "unit_label": "点",
            "tiers": tiers,
        },
        "repro_cmd": f"PYTHONPATH=src python3 scripts/build_v05_demo_data.py --repro-case {case_id}",
        "clock_epoch_s": int(prev["clock_epoch_s"]),
        "clock_display": prev["clock_display"],
        "initial_wallets": initial_wallets,
        "preview": {
            "matched": bool(prev["matched"]),
            "selected": _compact_candidate(prev["selected"], alias_map) if prev.get("selected") else None,
            "candidates": [_compact_candidate(c, alias_map) for c in prev.get("candidates", [])],
        },
        "submit": submit_block,
        "branches": branches,
    }


def _setup_buyer_first_db(db_path: Path) -> tuple[C2CExchangeService, dict[str, str]]:
    svc = C2CExchangeService(db_path=db_path, deterministic_ids=True)
    # Clear existing PRO100 sell orders so buyers rest on an empty book (Scenario C)
    svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
    svc.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
    svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")
    _, b_chen, _ = svc.create_buy_order(
        actor_user_id="buyer_chen",
        plan_id="PLAN-PRO100-WEEKLY",
        quantity_units=3000,
        expires_at="2026-12-31T19:00:00+08:00",
        tiers=[
            {"min_remaining_s": 7200, "limit_fen": 1200},
            {"min_remaining_s": 14400, "limit_fen": 1700},
            {"min_remaining_s": 28800, "limit_fen": 2400},
        ],
    )
    _, b_diana, _ = svc.create_buy_order(
        actor_user_id="buyer_diana",
        plan_id="PLAN-PRO100-WEEKLY",
        quantity_units=3000,
        expires_at="2026-12-31T19:00:00+08:00",
        tiers=[{"min_remaining_s": 7200, "limit_fen": 1600}],
    )
    assert not b_chen["matched"] and not b_diana["matched"]
    alias_map = {
        b_chen["buy_order_id"]: "BID-苏沐晨 (2h/12 · 4h/17 · 8h/24)",
        b_diana["buy_order_id"]: "BID-顾清河 (2h/16)",
    }
    return svc, alias_map


def build_buyer_first_case(
    *,
    exp_code: str,
    lot_id: str,
    seller_id: str,
    exp_display: str,
    lot_desc: str,
    seller_ask_yuan: int,
) -> dict[str, Any]:
    case_id = f"BP_175000_{exp_code}_A{seller_ask_yuan}"
    list_exp = "2026-12-31T19:30:00+08:00" if exp_code == "2000" else "2026-12-31T21:00:00+08:00"
    wallet_users = ["buyer_chen", "buyer_diana", "seller_alice", "seller_bob"]

    with tempfile.TemporaryDirectory() as td:
        svc, alias_map = _setup_buyer_first_db(Path(td) / "bp.db")
        initial_wallets = _extract_wallets(svc, wallet_users)
        prev = svc.preview_sell_order(
            actor_user_id=seller_id,
            lot_id=lot_id,
            ask_price_fen=seller_ask_yuan * 100,
            listing_expires_at=list_exp,
        )
        submit_key = f"submit-{case_id}"
        _, sub1, rep1 = svc.create_sell_order(
            actor_user_id=seller_id,
            lot_id=lot_id,
            ask_price_fen=seller_ask_yuan * 100,
            listing_expires_at=list_exp,
            idempotency_key=submit_key,
        )
        w1 = _extract_wallets(svc, wallet_users)
        _, sub2, rep2 = svc.create_sell_order(
            actor_user_id=seller_id,
            lot_id=lot_id,
            ask_price_fen=seller_ask_yuan * 100,
            listing_expires_at=list_exp,
            idempotency_key=submit_key,
        )
        w2 = _extract_wallets(svc, wallet_users)
        assert rep1 is False and rep2 is True and w1 == w2
        cons_submit = bool(svc.get_system_state()["conservation"]["ok"])
        assert cons_submit

        matched = bool(sub1.get("matched", False))
        submit_block: dict[str, Any] = {
            "matched": matched,
            "order_id": sub1["order_id"],
            "status": sub1["status"],
            "ask_price_fen": seller_ask_yuan * 100,
            "idempotency_verified": {
                "key": submit_key,
                "first_replay": rep1,
                "second_replay": rep2,
                "wallets_identical": w1 == w2,
            },
            "wallets": w1,
            "lot": _extract_lot(svc, lot_id),
            "conservation_ok": cons_submit,
        }

        if matched:
            m = sub1["match"]
            buyer_id = m.get("buyer_user_id") or (
                "buyer_chen" if "苏沐晨" in alias_map.get(m["buy_order_id"], "") else "buyer_diana"
            )
            submit_block["match"] = {
                "order_id": m["order_id"],
                "buy_order_id": m["buy_order_id"],
                "alias": alias_map.get(m["buy_order_id"], m["buy_order_id"]),
                "lot_id": lot_id,
                "buyer_user_id": buyer_id,
                "seller_user_id": seller_id,
                "trade_id": m["trade_id"],
                "settlement_id": m["settlement_id"],
                "match_mode": m["match_mode"],
                "locked_price_fen": int(m["locked_price_fen"]),
                "effective_bid_fen": int(m["effective_bid_fen"]),
                "ask_price_fen": int(m["ask_price_fen"]),
                "limit_surplus_fen": int(m["savings_fen"]),
                "refunded_reserve_fen": int(m["refunded_reserve_fen"]),
                "matched_tier_index": int(m["matched_tier_index"]),
                "matched_tier_min_remaining_s": int(m["matched_tier_min_remaining_s"]),
                "delivery_deadline_at_s": int(m["delivery_deadline_at_s"]),
                "delivery_deadline_display": m["delivery_deadline_display"],
                "effective_remaining_s": int(m["effective_remaining_s"]),
                "quota_expires_at_s": int(m["quota_expires_at_s"]),
                "quota_expires_display": m["quota_expires_display"],
            }
            svc.close()

            def _rebuild(p: Path) -> C2CExchangeService:
                s, _ = _setup_buyer_first_db(p)
                s.create_sell_order(
                    actor_user_id=seller_id,
                    lot_id=lot_id,
                    ask_price_fen=seller_ask_yuan * 100,
                    listing_expires_at=list_exp,
                    idempotency_key=submit_key,
                )
                return s

            branches = _run_matched_branches(
                rebuild_to_submit=_rebuild,
                buyer_id=buyer_id,
                seller_id=seller_id,
                lot_id=lot_id,
                settlement_id=m["settlement_id"],
                trade_id=m["trade_id"],
                delivery_deadline_at_s=int(m["delivery_deadline_at_s"]),
                quota_expires_at_s=int(m["quota_expires_at_s"]),
                consume_units=1200,
                shortage_units=2800,
                wallet_users=wallet_users,
                case_id=case_id,
            )
        else:
            cancel_key = f"cancel-{case_id}"
            _, c1, crep1 = svc.cancel_sell_order(
                actor_user_id=seller_id,
                order_id=sub1["order_id"],
                idempotency_key=cancel_key,
            )
            _, c2, crep2 = svc.cancel_sell_order(
                actor_user_id=seller_id,
                order_id=sub1["order_id"],
                idempotency_key=cancel_key,
            )
            assert crep1 is False and crep2 is True
            branches = {
                "cancel_resting": {
                    "order_id": sub1["order_id"],
                    "status": c1["status"],
                    "idempotency_verified": {
                        "key": cancel_key,
                        "first_replay": crep1,
                        "second_replay": crep2,
                        "same_result": c1.get("status") == c2.get("status"),
                    },
                    "wallets": _extract_wallets(svc, wallet_users),
                    "lot": _extract_lot(svc, lot_id),
                    "conservation_ok": bool(svc.get_system_state()["conservation"]["ok"]),
                }
            }
            svc.close()

    return {
        "case_id": case_id,
        "mode": "buyer_first_passive",
        "params": {
            "exp_code": exp_code,
            "lot_id": lot_id,
            "seller_user_id": seller_id,
            "quota_expires_display": exp_display,
            "lot_desc": lot_desc,
            "seller_ask_yuan": seller_ask_yuan,
        },
        "repro_cmd": f"PYTHONPATH=src python3 scripts/build_v05_demo_data.py --repro-case {case_id}",
        "clock_epoch_s": int(prev["clock_epoch_s"]),
        "clock_display": prev["clock_display"],
        "initial_wallets": initial_wallets,
        "preview": {
            "matched": bool(prev["matched"]),
            "selected": _compact_candidate(prev["selected"], alias_map) if prev.get("selected") else None,
            "candidates": [_compact_candidate(c, alias_map) for c in prev.get("candidates", [])],
        },
        "submit": submit_block,
        "branches": branches,
    }


def build_all_cases() -> dict[str, Any]:
    t0 = time.perf_counter()
    cases: dict[str, dict[str, Any]] = {}

    for tcode, tlabel, tiso in TIME_SLOTS:
        for t4h in TIER2_4H_OPTIONS:
            for ask_a in ORD_A_ASK_OPTIONS:
                for ask_b in ORD_B_ASK_OPTIONS:
                    c = build_weekly_taker_case(
                        time_code=tcode,
                        time_label=tlabel,
                        time_iso=tiso,
                        tier2_4h_yuan=t4h,
                        ord_a_ask_yuan=ask_a,
                        ord_b_ask_yuan=ask_b,
                    )
                    cases[c["case_id"]] = c

    for bid_y in FIXED_BID_OPTIONS:
        c = build_fixed_taker_case(bid_yuan=bid_y)
        cases[c["case_id"]] = c

    for exp_code, lot_id, seller_id, exp_disp, lot_desc in BUYER_FIRST_LOTS:
        for ask_y in BUYER_FIRST_ASKS:
            c = build_buyer_first_case(
                exp_code=exp_code,
                lot_id=lot_id,
                seller_id=seller_id,
                exp_display=exp_disp,
                lot_desc=lot_desc,
                seller_ask_yuan=ask_y,
            )
            cases[c["case_id"]] = c

    # Sanity assertions against prompt-specified regression expectations
    hero_a = cases["WT_175000_T17_A15_B11"]
    assert hero_a["submit"]["matched"] is True
    assert hero_a["submit"]["match"]["alias"] == "ORD-A"
    assert hero_a["submit"]["match"]["locked_price_fen"] == 1500
    assert hero_a["submit"]["match"]["effective_remaining_s"] == 14400
    assert hero_a["submit"]["match"]["limit_surplus_fen"] == 200
    assert hero_a["submit"]["match"]["refunded_reserve_fen"] == 900
    assert hero_a["submit"]["wallets"]["buyer_chen"]["available_fen"] == 2500
    assert hero_a["submit"]["wallets"]["buyer_chen"]["pending_settlement_frozen_fen"] == 1500

    hero_b = cases["WT_175001_T17_A15_B11"]
    assert hero_b["submit"]["matched"] is True
    assert hero_b["submit"]["match"]["alias"] == "ORD-B"
    assert hero_b["submit"]["match"]["locked_price_fen"] == 1100
    assert hero_b["submit"]["match"]["effective_remaining_s"] == 7200
    assert hero_b["submit"]["match"]["refunded_reserve_fen"] == 1300
    assert hero_b["submit"]["wallets"]["buyer_chen"]["available_fen"] == 2900
    assert hero_b["submit"]["wallets"]["buyer_chen"]["pending_settlement_frozen_fen"] == 1100
    cand_a_late = [x for x in hero_b["preview"]["candidates"] if x["alias"] == "ORD-A"][0]
    assert cand_a_late["effective_remaining_s"] == 14399
    assert cand_a_late["effective_bid_fen"] == 1200
    assert cand_a_late["eligible"] is False

    passive_17 = cases["BP_175000_2200_A15"]
    assert passive_17["submit"]["matched"] is True
    assert passive_17["submit"]["match"]["locked_price_fen"] == 1700
    assert passive_17["submit"]["match"]["refunded_reserve_fen"] == 700
    assert passive_17["submit"]["wallets"]["buyer_chen"]["available_fen"] == 2300
    assert passive_17["submit"]["wallets"]["buyer_chen"]["pending_settlement_frozen_fen"] == 1700

    fixed_9 = cases["FT_175000_B9"]
    assert fixed_9["submit"]["matched"] is True
    assert fixed_9["submit"]["match"]["alias"] == "ORD-E"
    assert fixed_9["submit"]["match"]["locked_price_fen"] == 900
    assert fixed_9["branches"]["consume_and_expire"]["consumed_units"] == 4200
    assert fixed_9["branches"]["consume_and_expire"]["expired_units"] == 1800

    unmatched_case = cases["WT_180001_T17_A15_B11"]
    assert unmatched_case["submit"]["matched"] is False
    assert unmatched_case["submit"]["wallets"]["buyer_chen"]["open_bid_frozen_fen"] == 2400
    assert unmatched_case["branches"]["cancel_resting"]["wallets"]["buyer_chen"]["available_fen"] == 4000

    elapsed = time.perf_counter() - t0
    return {
        "schema_version": "v0.5-exchange-grid-1",
        "source_engine": "C++20 _tokenx_c2c_core + Python C2CExchangeService",
        "code_fingerprint": compute_code_fingerprint(),
        "timezone": "Asia/Shanghai (UTC+8)",
        "currency_notice": "所有金额均为课程离线模拟人民币，无真实资金或账户",
        "replay_mode_notice": "引擎预计算，浏览器交互回放（所有路径均由真实 C++20 撮合与 SQLite 账本在临时库逐条实跑生成）",
        "generation_elapsed_s": round(elapsed, 3),
        "case_count": len(cases),
        "axes": {
            "weekly_taker": {
                "time_slots": [{"code": c, "label": l, "iso": i} for c, l, i in TIME_SLOTS],
                "tier2_4h_yuan": TIER2_4H_OPTIONS,
                "ord_a_ask_yuan": ORD_A_ASK_OPTIONS,
                "ord_b_ask_yuan": ORD_B_ASK_OPTIONS,
                "default_case_id": "WT_175000_T17_A15_B11",
                "late_1s_case_id": "WT_175001_T17_A15_B11",
            },
            "fixed_taker": {
                "bid_yuan": FIXED_BID_OPTIONS,
                "default_case_id": "FT_175000_B9",
            },
            "buyer_first_passive": {
                "lots": [{"exp_code": e, "lot_id": l, "exp_display": d, "desc": desc} for e, l, _, d, desc in BUYER_FIRST_LOTS],
                "seller_ask_yuan": BUYER_FIRST_ASKS,
                "default_case_id": "BP_175000_2200_A15",
            },
        },
        "cases": cases,
    }


def _repro_single_case(case_id: str, grid_path: Path) -> int:
    parts = case_id.split("_")
    rebuilt: dict[str, Any]
    if case_id.startswith("WT_"):
        tcode = parts[1]
        t_entry = [x for x in TIME_SLOTS if x[0] == tcode][0]
        t4h = int(parts[2][1:])
        ask_a = int(parts[3][1:])
        ask_b = int(parts[4][1:])
        rebuilt = build_weekly_taker_case(
            time_code=t_entry[0],
            time_label=t_entry[1],
            time_iso=t_entry[2],
            tier2_4h_yuan=t4h,
            ord_a_ask_yuan=ask_a,
            ord_b_ask_yuan=ask_b,
        )
    elif case_id.startswith("FT_"):
        bid_y = int(parts[2][1:])
        rebuilt = build_fixed_taker_case(bid_yuan=bid_y)
    elif case_id.startswith("BP_"):
        exp_code = parts[1] if len(parts) == 3 else parts[2]
        ask_y = int(parts[-1][1:])
        l_entry = [x for x in BUYER_FIRST_LOTS if x[0] == exp_code][0]
        rebuilt = build_buyer_first_case(
            exp_code=l_entry[0],
            lot_id=l_entry[1],
            seller_id=l_entry[2],
            exp_display=l_entry[3],
            lot_desc=l_entry[4],
            seller_ask_yuan=ask_y,
        )
    else:
        raise ValueError(f"Unknown case_id format: {case_id}")

    if grid_path.exists():
        stored = json.loads(grid_path.read_text(encoding="utf-8"))["cases"][case_id]
        if stored != rebuilt:
            print(f"[MISMATCH] case {case_id} differs from {grid_path}", file=sys.stderr)
            return 1
        print(f"[REPRO OK] {case_id} bit-for-bit matched {grid_path}")
    else:
        print(f"[REPRO OK] {case_id} computed directly from C++20 engine")
    print(json.dumps({
        "case_id": rebuilt["case_id"],
        "clock": rebuilt["clock_display"],
        "matched": rebuilt["submit"]["matched"],
        "match": rebuilt["submit"].get("match"),
        "branches": list(rebuilt["branches"].keys()),
    }, ensure_ascii=False, indent=2))
    return 0


def _refresh_public_sha256(public_dir: Path) -> None:
    sums_path = public_dir / "SHA256SUMS.json"
    files: dict[str, dict[str, Any]] = {}
    for p in sorted(public_dir.iterdir()):
        if not p.is_file() or p.name == "SHA256SUMS.json":
            continue
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        files[p.name] = {"bytes": p.stat().st_size, "sha256": h.hexdigest()}
    sums_path.write_text(
        json.dumps({"algorithm": "sha256", "files": files}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or reproduce TokenX v0.5 authoritative exchange demo grid.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH)
    parser.add_argument("--repro-case", type=str, default=None, help="Recompute and verify a single case_id.")
    args = parser.parse_args()

    if args.repro_case:
        return _repro_single_case(args.repro_case, args.out)

    payload = build_all_cases()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    if (args.out.parent / "SHA256SUMS.json").exists():
        _refresh_public_sha256(args.out.parent)
    size_kb = args.out.stat().st_size / 1024.0
    print(
        f"[build_v05_demo_data] OK | cases={payload['case_count']} | "
        f"elapsed={payload['generation_elapsed_s']:.3f}s | size={size_kb:.1f}KB | out={args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
