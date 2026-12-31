"""Preset classroom demonstration seed data (Beijing 2026-12-31 17:50:00)."""

from __future__ import annotations

import json
import sqlite3

from tokenx.c2c.clock import INITIAL_DEMO_EPOCH_S, parse_beijing_time


def seed_demo_data(conn: sqlite3.Connection, reset_count: int = 0) -> None:
    """Populate initial simulated users, plans, lots, orders, and ledger records."""
    now_s = INITIAL_DEMO_EPOCH_S  # 2026-12-31 17:50:00+08:00

    users = [
        ("seller_alice", "林知秋（卖家 A）", "SELLER", "持有 ChatGPT Pro 100 主力余量与 API 点数包", 1000),
        ("seller_bob", "陈墨白（卖家 B）", "SELLER", "持有临期 Pro 100 余量、Coding Plan 与 API 点数包", 2000),
        ("seller_charlie", "周延安（卖家 C）", "SELLER", "持有同规格 Pro 100 对照单与未挂牌额度", 1500),
        ("buyer_chen", "苏沐晨（买家 A）", "BUYER", "课程演示主买方（初始余额 40.00 元，对应场景 A/C/D）", 4000),
        ("buyer_diana", "顾清河（买家 B）", "BUYER", "高频开发者买方（初始余额 50.00 元，对应场景 E/抢单）", 5000),
    ]
    initial_total_cash_fen = sum(u[4] for u in users)  # 13500 fen = 135.00 CNY

    conn.execute(
        """
        INSERT INTO market_state (
            id, current_time_epoch_s, initial_total_cash_fen, timezone, env_label, reset_count, seq_counter, updated_at_epoch_s
        ) VALUES (1, ?, ?, 'Asia/Shanghai', 'SIMULATED', ?, 0, ?)
        """,
        (now_s, initial_total_cash_fen, reset_count, now_s),
    )

    seq = 0
    for user_id, display_name, role, bio, init_fen in users:
        conn.execute(
            "INSERT INTO users (user_id, display_name, role, bio, created_at_epoch_s) VALUES (?, ?, ?, ?, ?)",
            (user_id, display_name, role, bio, now_s),
        )
        conn.execute(
            "INSERT INTO wallets (user_id, initial_fen, available_fen, frozen_fen, updated_at_epoch_s) VALUES (?, ?, ?, 0, ?)",
            (user_id, init_fen, init_fen, now_s),
        )
        seq += 1
        conn.execute(
            """
            INSERT INTO ledger_entries (
                entry_type, action, user_id, delta_available, delta_frozen,
                balance_available_after, balance_frozen_after, unit_label, note, sim_time_epoch_s, created_seq
            ) VALUES ('CASH', 'INIT_BALANCE', ?, ?, 0, ?, 0, '分', ?, ?, ?)
            """,
            (user_id, init_fen, init_fen, f"模拟账户初始资金 {init_fen / 100:.2f} 元", now_s, seq),
        )

    plans = [
        (
            "PLAN-PRO100-WEEKLY",
            "ChatGPT Pro 100（模拟）",
            "OpenAI-Sim",
            "WEEKLY",
            "Pro 100",
            "openai_pro100_chatgpt_codex",
            "GPT-5.4 / o3 / Codex 共享周额度池",
            10000,
            "bp",
            500,
            "v2026.12",
        ),
        (
            "PLAN-CODEX100-WEEKLY",
            "Codex Pro 100（共享池模拟）",
            "OpenAI-Sim",
            "WEEKLY",
            "Pro 100",
            "openai_pro100_chatgpt_codex",
            "Codex CLI / ChatGPT 同一共享周额度池（仅可登记一次）",
            10000,
            "bp",
            500,
            "v2026.12",
        ),
        (
            "PLAN-CODING-WEEKLY",
            "Coding Plan Max（模拟）",
            "CodeAI-Sim",
            "WEEKLY",
            "Coding Max",
            "coding_plan_max_pool",
            "Agent-IDE / Code-Reasoning 周订阅池",
            10000,
            "bp",
            400,
            "v2026.12",
        ),
        (
            "PLAN-API-FIXED-A",
            "模拟 API Plan A",
            "ModelAPI-Sim",
            "FIXED",
            "API Standard",
            "",
            "通用推理 API 明确点数包",
            10000,
            "点",
            1000,
            "v2026.12",
        ),
    ]
    for p in plans:
        conn.execute(
            """
            INSERT INTO token_plans (
                plan_id, name, vendor_label, contract_type, plan_tier, shared_pool_key,
                model_scope, cycle_total_units, unit_label, token_equiv_per_unit, rule_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            p,
        )

    plan_map = {p[0]: p for p in plans}

    exp_2200 = parse_beijing_time("2026-12-31T22:00:00+08:00")
    exp_2000 = parse_beijing_time("2026-12-31T20:00:00+08:00")
    exp_2300 = parse_beijing_time("2026-12-31T23:00:00+08:00")
    exp_2400 = parse_beijing_time("2027-01-01T00:00:00+08:00")
    exp_0100 = parse_beijing_time("2027-01-01T01:00:00+08:00")

    lots = [
        # Scenario A / C / D primary lot: 30 pp (3000 bp) Pro 100 expiring 22:00
        ("LOT-PRO-A", "PLAN-PRO100-WEEKLY", "seller_alice", "2026-W53", exp_2200, 3000),
        # Same-spec time-priority comparison lot (later listing at same 15 CNY)
        ("LOT-PRO-A2", "PLAN-PRO100-WEEKLY", "seller_charlie", "2026-W53", exp_2200, 3000),
        # Scenario B lot: 30 pp (3000 bp) Pro 100 expiring 20:00 (2h left after 18:00 -> valuation 9.00 CNY)
        ("LOT-PRO-B", "PLAN-PRO100-WEEKLY", "seller_bob", "2026-W53", exp_2000, 3000),
        # Scenario E lot: 6000 points FIXED expiring 2027-01-01 00:00
        ("LOT-FIX-E", "PLAN-API-FIXED-A", "seller_alice", "API-202612-A", exp_2400, 6000),
        # Same-spec price-priority comparison lot (earlier listing, higher 10.50 CNY -> ranks AFTER ORD-E)
        ("LOT-FIX-E2", "PLAN-API-FIXED-A", "seller_bob", "API-202612-B", exp_2400, 6000),
        # Unlisted weekly Coding Plan lot for live seller listing demonstration
        ("LOT-CODE-FREE", "PLAN-CODING-WEEKLY", "seller_bob", "2026-W53", exp_2300, 4000),
        # Unlisted FIXED lot for live seller listing / consumption demonstration
        ("LOT-FIX-FREE", "PLAN-API-FIXED-A", "seller_charlie", "API-202612-C", exp_0100, 3000),
    ]

    for lot_id, plan_id, seller_id, cycle_id, expires_s, units in lots:
        p = plan_map[plan_id]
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
                plan_id,
                p[3],  # contract_type
                seller_id,
                p[4],  # plan_tier
                p[5],  # shared_pool_key
                p[6],  # model_scope
                cycle_id,
                p[10],  # rule_version
                expires_s,
                units,
                units,
                now_s,
                now_s,
            ),
        )
        seq += 1
        conn.execute(
            """
            INSERT INTO ledger_entries (
                entry_type, action, user_id, lot_id, delta_available, delta_frozen,
                balance_available_after, balance_frozen_after, unit_label, note, sim_time_epoch_s, created_seq
            ) VALUES ('QUOTA', 'REGISTER_LOT', ?, ?, ?, 0, ?, 0, ?, ?, ?, ?)
            """,
            (
                seller_id,
                lot_id,
                units,
                units,
                p[8],
                f"登记模拟额度批次 {p[1]}（周期 {cycle_id}）",
                now_s,
                seq,
            ),
        )

    # Preset open sell orders with deterministic timestamps (in ms) demonstrating price-time priority.
    orders = [
        (
            "ORD-A",
            "LOT-PRO-A",
            "seller_alice",
            "PLAN-PRO100-WEEKLY",
            "WEEKLY",
            3000,
            1500,  # 15.00 CNY
            parse_beijing_time("2026-12-31T21:00:00+08:00"),
            exp_2200,
            "场景A/C/D 主单",
            parse_beijing_time("2026-12-31T17:40:00+08:00") * 1000,
        ),
        (
            "ORD-A2",
            "LOT-PRO-A2",
            "seller_charlie",
            "PLAN-PRO100-WEEKLY",
            "WEEKLY",
            3000,
            1500,  # Same 15.00 CNY, created 5 min later -> ranks #2 by time priority
            parse_beijing_time("2026-12-31T21:00:00+08:00"),
            exp_2200,
            "同规格时间优先对照",
            parse_beijing_time("2026-12-31T17:45:00+08:00") * 1000,
        ),
        (
            "ORD-B",
            "LOT-PRO-B",
            "seller_bob",
            "PLAN-PRO100-WEEKLY",
            "WEEKLY",
            3000,
            1100,  # 11.00 CNY; 2h left after 18:00 -> valuation 9.00 CNY (expected profit -2.00)
            parse_beijing_time("2026-12-31T19:30:00+08:00"),
            exp_2000,
            "场景B 临期2小时对照",
            parse_beijing_time("2026-12-31T17:42:00+08:00") * 1000,
        ),
        (
            "ORD-E",
            "LOT-FIX-E",
            "seller_alice",
            "PLAN-API-FIXED-A",
            "FIXED",
            6000,
            900,  # 9.00 CNY -> beats ORD-E2 by price priority despite later listing
            parse_beijing_time("2026-12-31T23:00:00+08:00"),
            exp_2400,
            "场景E 明确额度主单",
            parse_beijing_time("2026-12-31T17:38:00+08:00") * 1000,
        ),
        (
            "ORD-E2",
            "LOT-FIX-E2",
            "seller_bob",
            "PLAN-API-FIXED-A",
            "FIXED",
            6000,
            1050,  # 10.50 CNY, listed earlier at 17:35 -> ranks #2 after ORD-E (price priority)
            parse_beijing_time("2026-12-31T23:00:00+08:00"),
            exp_2400,
            "同规格价格优先对照",
            parse_beijing_time("2026-12-31T17:35:00+08:00") * 1000,
        ),
    ]

    # Sort deterministically by (created_at_ms ASC, order_id ASC) to assign monotonic priority_seq.
    orders_sorted = sorted(orders, key=lambda item: (item[10], item[0]))
    for (
        order_id,
        lot_id,
        seller_id,
        plan_id,
        ctype,
        qty,
        price_fen,
        list_exp_s,
        quota_exp_s,
        tag,
        created_ms,
    ) in orders_sorted:
        seq += 1
        conn.execute(
            """
            INSERT INTO sell_orders (
                order_id, lot_id, seller_user_id, plan_id, contract_type,
                quantity_units, ask_price_fen, listing_expires_at_s, quota_expires_at_s,
                status, cancel_reason, scenario_tag, created_at_ms, updated_at_s,
                priority_seq, original_ask_price_fen, markdown_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', '', ?, ?, ?, ?, ?, 0)
            """,
            (
                order_id,
                lot_id,
                seller_id,
                plan_id,
                ctype,
                qty,
                price_fen,
                list_exp_s,
                quota_exp_s,
                tag,
                created_ms,
                now_s,
                seq,
                price_fen,
            ),
        )

    conn.execute("UPDATE market_state SET seq_counter = ? WHERE id = 1", (seq,))
    conn.execute(
        """
        INSERT INTO market_events (event_type, summary, payload_json, sim_time_epoch_s)
        VALUES ('MARKET_INITIALIZED', ?, ?, ?)
        """,
        (
            "TokenX v0.2 模拟市场初始化完成（北京时间 2026-12-31 17:50:00），已载入课堂演示数据（支持跨期限双向报价与自动撮合）。",
            json.dumps(
                {
                    "users": len(users),
                    "plans": len(plans),
                    "lots": len(lots),
                    "open_orders": len(orders),
                    "initial_total_cash_fen": initial_total_cash_fen,
                    "reset_count": reset_count,
                },
                ensure_ascii=False,
            ),
            now_s,
        ),
    )
