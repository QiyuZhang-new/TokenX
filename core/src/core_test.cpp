#include <cassert>
#include <iostream>
#include <vector>

#include "tokenx_c2c/order_book.hpp"
#include "tokenx_c2c/settlement_engine.hpp"
#include "tokenx_c2c/types.hpp"
#include "tokenx_c2c/valuation.hpp"

using namespace tokenx::c2c;

namespace {

void test_weekly_scenario_a_and_b() {
  WeeklyValuationParams params;

  // Scenario A: 30 pp (3000 bp), 4h (240 min), ask = 15 CNY (1500 fen)
  auto res_a = evaluate_weekly(3000, 240, 1500, params);
  assert(res_a.gross_expected_value_fen == 1875);
  assert(res_a.max_bid_fen == 1775);               // 17.75 CNY
  assert(res_a.conservative_max_bid_fen == 1400);  // 14.00 CNY
  assert(res_a.expected_profit_fen == 275);        // +2.75 CNY
  assert(res_a.scenarios.size() == 3);
  assert(res_a.scenarios[0].tasks == 20);
  assert(res_a.scenarios[1].tasks == 20);
  assert(res_a.scenarios[2].tasks == 15);

  // Scenario B: 30 pp (3000 bp), 2h (120 min), ask = 15 CNY
  auto res_b = evaluate_weekly(3000, 120, 1500, params);
  assert(res_b.gross_expected_value_fen == 1000);
  assert(res_b.max_bid_fen == 900);               // 9.00 CNY
  assert(res_b.conservative_max_bid_fen == 900);  // 9.00 CNY
  assert(res_b.expected_profit_fen == -600);

  // Curve monotonicity
  auto curve = build_weekly_curve(3000, 240, 30, 120, 1500, params);
  assert(!curve.empty());
  for (std::size_t i = 1; i < curve.size(); ++i) {
    assert(curve[i].minutes > curve[i - 1].minutes);
    assert(curve[i].max_bid_fen >= curve[i - 1].max_bid_fen);
    assert(curve[i].conservative_max_bid_fen >= curve[i - 1].conservative_max_bid_fen);
  }
}

void test_fixed_scenario_e() {
  FixedValuationParams params;
  // Scenario E: 6000 points, 6h (360 min), ask = 9 CNY (900 fen)
  auto res = evaluate_fixed(6000, 360, 900, params);
  assert(res.gross_expected_value_fen == 1800);
  assert(res.max_bid_fen == 1700);
  assert(res.expected_profit_fen == 800);

  // Time-limited: 6000 points, 2h (120 min) -> max 2000 points -> gross 6 CNY -> max_bid 5 CNY
  auto res_short = evaluate_fixed(6000, 120, 900, params);
  assert(res_short.gross_expected_value_fen == 600);
  assert(res_short.max_bid_fen == 500);
}

void test_order_book_price_time_priority() {
  std::vector<OrderBookEntry> entries = {
      {"ORD-LATE", "PLAN-PRO100", ContractType::WEEKLY, 3000, 20000, 1500, 2000},
      {"ORD-HIGH", "PLAN-PRO100", ContractType::WEEKLY, 3000, 20000, 1600, 1000},
      {"ORD-EARLY", "PLAN-PRO100", ContractType::WEEKLY, 3000, 20000, 1500, 1500},
      {"ORD-CHEAP", "PLAN-PRO100", ContractType::WEEKLY, 3000, 20000, 1400, 3000},
  };
  auto ranked = rank_sell_orders(entries);
  assert(ranked.size() == 4);
  assert(ranked[0].order_id == "ORD-CHEAP" && ranked[0].spec_rank == 1);
  assert(ranked[1].order_id == "ORD-EARLY" && ranked[1].spec_rank == 2);
  assert(ranked[2].order_id == "ORD-LATE" && ranked[2].spec_rank == 3);
  assert(ranked[3].order_id == "ORD-HIGH" && ranked[3].spec_rank == 4);
}

void test_deadline_and_settlement() {
  // 17:50 -> E = 22:00 (4h10m = 15000s), H = 4h (14400s) -> D = 18:00 (now + 600s)
  const EpochSec t_1750 = 1798710600;
  const EpochSec t_1800 = t_1750 + 600;
  const EpochSec t_1801 = t_1800 + 60;
  const EpochSec t_2200 = t_1750 + 15000;

  auto d_ok = compute_delivery_deadline(t_1750, t_2200, 14400, 600);
  assert(d_ok.accepted);
  assert(d_ok.delivery_deadline_at_s == t_1800);
  assert(d_ok.effective_remaining_s == 14400);

  // H = 4h20m (15600s) -> E - H = 17:40 < 17:50 -> rejected!
  auto d_bad = compute_delivery_deadline(t_1750, t_2200, 15600, 600);
  assert(!d_bad.accepted);
  assert(d_bad.error_code == "DEADLINE_BEFORE_NOW");

  SettlementCheckInput in;
  in.now_s = t_1800;
  in.delivery_deadline_at_s = t_1800;
  in.expected_original_units = 3000;
  in.actual_original_units = 3000;
  in.expected_quantity_units = 3000;
  in.actual_deliverable_units = 3000;
  in.expected_plan_tier = "Pro 100";
  in.actual_plan_tier = "Pro 100";
  in.expected_shared_pool_key = "openai_pro100_chatgpt_codex";
  in.actual_shared_pool_key = "openai_pro100_chatgpt_codex";
  in.expected_cycle_id = "2026-W53";
  in.actual_cycle_id = "2026-W53";
  in.expected_rule_version = "v2026.12";
  in.actual_rule_version = "v2026.12";
  in.expected_quota_expires_at_s = t_2200;
  in.actual_quota_expires_at_s = t_2200;

  // Exact deadline 18:00 passes
  auto s_ok = verify_settlement(in);
  assert(s_ok.passed);
  assert(s_ok.checks.size() == 7);

  // 18:01 fails timeout
  auto in_timeout = in;
  in_timeout.now_s = t_1801;
  auto s_timeout = verify_settlement(in_timeout);
  assert(!s_timeout.passed);
  assert(s_timeout.failure_code == "DELIVERY_TIMEOUT");

  // 28 pp fails shortage
  auto in_short = in;
  in_short.actual_deliverable_units = 2800;
  auto s_short = verify_settlement(in_short);
  assert(!s_short.passed);
  assert(s_short.failure_code == "QUOTA_SHORTAGE");

  // Wrong cycle fails
  auto in_cycle = in;
  in_cycle.actual_cycle_id = "2027-W01";
  auto s_cycle = verify_settlement(in_cycle);
  assert(!s_cycle.passed);
  assert(s_cycle.failure_code == "WRONG_CYCLE");
}

void test_conservation() {
  std::vector<WalletSnapshot> wallets = {
      {"u1", 2500, 1500},
      {"u2", 8000, 0},
  };
  std::vector<LotSnapshot> lots = {
      {"LOT-1", 3000, 0, 0, 1800, 1200, 0},
  };
  auto ok = verify_conservation(12000, wallets, lots);
  assert(ok.ok);

  lots[0].buyer_available_units = 1700;  // mismatch sum 2900 != 3000
  auto bad = verify_conservation(12000, wallets, lots);
  assert(!bad.ok);
  assert(!bad.violations.empty());
}

}  // namespace

int main() {
  test_weekly_scenario_a_and_b();
  test_fixed_scenario_e();
  test_order_book_price_time_priority();
  test_deadline_and_settlement();
  test_conservation();
  std::cout << "All TokenX C++20 core tests passed!\n";
  return 0;
}
