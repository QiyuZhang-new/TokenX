#include <cassert>
#include <iostream>
#include <vector>

#include "tokenx_c2c/matching_engine.hpp"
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

  // Per-wallet frozen reconciliation check
  lots[0].buyer_available_units = 1800;
  wallets[0].check_expected_frozen = true;
  wallets[0].expected_frozen_fen = 1500;
  wallets[1].check_expected_frozen = true;
  wallets[1].expected_frozen_fen = 0;
  assert(verify_conservation(12000, wallets, lots).ok);
  wallets[0].expected_frozen_fen = 1400;
  assert(!verify_conservation(12000, wallets, lots).ok);
}

void test_v02_tier_validation_and_matching_scenarios() {
  // Tier validation: valid stepped curve
  std::vector<BidTier> example_tiers = {{7200, 1200}, {14400, 1700}, {28800, 2400}};
  auto tv_ok = validate_bid_tiers(example_tiers);
  assert(tv_ok.valid);
  assert(tv_ok.min_remaining_s == 7200);
  assert(tv_ok.max_limit_fen == 2400);

  // Invalid cases: empty, >8, duplicate threshold, reversed duration, decreasing price, non-positive
  assert(!validate_bid_tiers({}).valid);
  assert(!validate_bid_tiers({{7200, 1200}, {7200, 1700}}).valid);
  assert(!validate_bid_tiers({{14400, 1700}, {7200, 1200}}).valid);
  assert(!validate_bid_tiers({{7200, 1700}, {14400, 1200}}).valid);
  assert(!validate_bid_tiers({{0, 1200}}).valid);
  assert(!validate_bid_tiers({{7200, 0}}).valid);

  const EpochSec t_1750 = 1798710600;
  const EpochSec t_1750_01 = t_1750 + 1;
  const EpochSec t_1800 = t_1750 + 600;
  const EpochSec t_1800_01 = t_1800 + 1;
  const EpochSec t_1900 = t_1750 + 4200;
  const EpochSec t_2000 = t_1750 + 7800;
  const EpochSec t_2100 = t_1750 + 11400;
  const EpochSec t_2200 = t_1750 + 15000;

  auto make_ask = [&](const std::string& oid, const std::string& seller, EpochSec exp_s, MoneyFen price, std::int64_t seq) {
    MatchAskCandidate a;
    a.order_id = oid;
    a.lot_id = "LOT-" + oid;
    a.seller_user_id = seller;
    a.plan_id = "PLAN-PRO100-WEEKLY";
    a.contract_type = ContractType::WEEKLY;
    a.quantity_units = 3000;
    a.plan_tier = "Pro 100";
    a.model_scope = "GPT-5.4 / o3 / Codex 共享周额度池";
    a.shared_pool_key = "openai_pro100_chatgpt_codex";
    a.rule_version = "v2026.12";
    a.status = "OPEN";
    a.ask_price_fen = price;
    a.listing_expires_at_s = t_2100;
    a.quota_expires_at_s = exp_s;
    a.seller_available_units = 3000;
    a.frozen_units = 0;
    a.has_buyer = false;
    a.priority_seq = seq;
    return a;
  };

  MatchBidCandidate bid_chen;
  bid_chen.buy_order_id = "BID-CHEN";
  bid_chen.buyer_user_id = "buyer_chen";
  bid_chen.plan_id = "PLAN-PRO100-WEEKLY";
  bid_chen.contract_type = ContractType::WEEKLY;
  bid_chen.quantity_units = 3000;
  bid_chen.plan_tier = "Pro 100";
  bid_chen.model_scope = "GPT-5.4 / o3 / Codex 共享周额度池";
  bid_chen.shared_pool_key = "openai_pro100_chatgpt_codex";
  bid_chen.rule_version = "v2026.12";
  bid_chen.status = "OPEN";
  bid_chen.expires_at_s = t_1900;
  bid_chen.max_limit_fen = 2400;
  bid_chen.reserved_fen = 2400;
  bid_chen.priority_seq = 10;
  bid_chen.tiers = example_tiers;

  std::vector<MatchAskCandidate> asks = {
      make_ask("ORD-B", "seller_bob", t_2000, 1100, 2),
      make_ask("ORD-A2", "seller_charlie", t_2200, 1500, 3),
      make_ask("ORD-A", "seller_alice", t_2200, 1500, 1),
  };

  // Scenario A at 17:50:00 -> selects ORD-A (savings 200 > 100, seq 1 < 3), P = A = 1500
  auto dec_a = match_incoming_bid(t_1750, bid_chen, asks);
  assert(dec_a.matched);
  assert(dec_a.selected.order_id == "ORD-A");
  assert(dec_a.selected.effective_bid_fen == 1700);
  assert(dec_a.selected.ask_price_fen == 1500);
  assert(dec_a.selected.savings_fen == 200);
  assert(dec_a.selected.locked_price_fen == 1500);
  assert(dec_a.selected.delivery_deadline_at_s == t_1800);
  assert(dec_a.selected.effective_remaining_s == 14400);

  // Scenario B at 17:50:01 -> ORD-A/A2 drop to R=14399 -> B=1200 < 1500; ORD-B has D=18:00, R=7200 -> B=1200 >= 1100!
  auto dec_b1 = match_incoming_bid(t_1750_01, bid_chen, asks);
  assert(dec_b1.matched);
  assert(dec_b1.selected.order_id == "ORD-B");
  assert(dec_b1.selected.delivery_deadline_at_s == t_1800);
  assert(dec_b1.selected.effective_remaining_s == 7200);
  assert(dec_b1.selected.locked_price_fen == 1100);

  // Scenario B at 18:00:00 -> D == t == 18:00:00 still matches ORD-B
  auto dec_b2 = match_incoming_bid(t_1800, bid_chen, asks);
  assert(dec_b2.matched);
  assert(dec_b2.selected.order_id == "ORD-B");
  assert(dec_b2.selected.delivery_deadline_at_s == t_1800);

  // Scenario B at 18:00:01 -> ORD-B D=18:00 < t rejected, ORD-A/A2 too expensive -> unmatched!
  auto dec_b3 = match_incoming_bid(t_1800_01, bid_chen, asks);
  assert(!dec_b3.matched);

  // Scenario C: incoming ASK against resting BIDs (Chen vs Diana)
  MatchBidCandidate bid_diana = bid_chen;
  bid_diana.buy_order_id = "BID-DIANA";
  bid_diana.buyer_user_id = "buyer_diana";
  bid_diana.max_limit_fen = 1600;
  bid_diana.reserved_fen = 1600;
  bid_diana.priority_seq = 11;
  bid_diana.tiers = {{7200, 1600}};

  auto ask_a = make_ask("ORD-A-NEW", "seller_alice", t_2200, 1500, 12);
  auto dec_c1 = match_incoming_ask(t_1750, ask_a, {bid_chen, bid_diana});
  assert(dec_c1.matched);
  assert(dec_c1.selected.buy_order_id == "BID-CHEN");
  assert(dec_c1.selected.locked_price_fen == 1700);  // Resting B = 1700, NOT M = 2400!

  auto dec_c2 = match_incoming_ask(t_1750 + 60, ask_a, {bid_chen, bid_diana});
  assert(dec_c2.matched);
  assert(dec_c2.selected.buy_order_id == "BID-DIANA");
  assert(dec_c2.selected.locked_price_fen == 1600);

  // Projection counts each multi-tier bid ONCE for reference expiry
  auto proj_2200 = project_bids_for_expiry(t_1750, t_2200, {bid_chen, bid_diana});
  assert(proj_2200.size() == 2);
  assert(proj_2200[0].buy_order_id == "BID-CHEN" && proj_2200[0].effective_bid_fen == 1700);
  assert(proj_2200[1].buy_order_id == "BID-DIANA" && proj_2200[1].effective_bid_fen == 1600);

  auto proj_2000 = project_bids_for_expiry(t_1750, t_2000, {bid_chen, bid_diana});
  assert(proj_2000.size() == 2);
  assert(proj_2000[0].buy_order_id == "BID-DIANA" && proj_2000[0].effective_bid_fen == 1600);
  assert(proj_2000[1].buy_order_id == "BID-CHEN" && proj_2000[1].effective_bid_fen == 1200);
}

}  // namespace

int main() {
  test_weekly_scenario_a_and_b();
  test_fixed_scenario_e();
  test_order_book_price_time_priority();
  test_deadline_and_settlement();
  test_conservation();
  test_v02_tier_validation_and_matching_scenarios();
  std::cout << "All TokenX C++20 core tests passed!\n";
  return 0;
}
