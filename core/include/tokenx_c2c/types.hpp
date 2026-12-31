#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace tokenx::c2c {

// Fixed-point integer money in CNY fen (1 CNY = 100 fen).
using MoneyFen = std::int64_t;

// Fixed-point integer quota units:
// - WEEKLY: basis points (bp), where 1 pp = 100 bp, 100 pp = 10000 bp.
// - FIXED: native integer quota points.
using QuotaUnit = std::int64_t;

using EpochSec = std::int64_t;
using EpochMs = std::int64_t;

constexpr EpochSec kMaxDeliveryWaitSeconds = 600;  // 10 minutes
constexpr QuotaUnit kWeeklyCycleTotalBp = 10000;   // 100 pp = 10000 bp
constexpr QuotaUnit kBpPerPp = 100;

enum class ContractType : int {
  FIXED = 1,
  WEEKLY = 2,
};

struct WeeklyScenario {
  std::string name;
  QuotaUnit cost_bp = 100;
  std::int64_t prob_bps = 5000;  // 10000 bps = 100%
};

struct WeeklyValuationParams {
  double tasks_per_hour = 5.0;
  MoneyFen value_per_task_fen = 100;  // 1.00 CNY
  MoneyFen fixed_cost_fen = 100;      // 1.00 CNY
  std::vector<WeeklyScenario> scenarios = {
      {"low", 50, 2500},
      {"normal", 100, 5000},
      {"high", 200, 2500},
  };
};

struct FixedValuationParams {
  MoneyFen value_per_1000_points_fen = 300;  // 3.00 CNY per 1000 points
  QuotaUnit max_points_per_hour = 1000;
  MoneyFen fixed_cost_fen = 100;  // 1.00 CNY
};

struct ScenarioOutcome {
  std::string name;
  QuotaUnit cost_bp = 0;
  std::int64_t prob_bps = 0;
  std::int64_t tasks = 0;
  QuotaUnit usable_units = 0;
  MoneyFen gross_value_fen = 0;
};

struct ValuationResult {
  ContractType contract_type = ContractType::WEEKLY;
  QuotaUnit available_units = 0;
  std::int64_t available_minutes = 0;
  MoneyFen ask_price_fen = 0;
  MoneyFen gross_expected_value_fen = 0;
  MoneyFen max_bid_fen = 0;
  MoneyFen conservative_gross_value_fen = 0;
  MoneyFen conservative_max_bid_fen = 0;
  MoneyFen expected_profit_fen = 0;
  double expected_usable_units = 0.0;
  double expected_tasks = 0.0;
  std::vector<ScenarioOutcome> scenarios;
};

struct CurvePoint {
  std::int64_t minutes = 0;
  MoneyFen max_bid_fen = 0;
  MoneyFen conservative_max_bid_fen = 0;
  MoneyFen expected_profit_fen = 0;
  double expected_usable_units = 0.0;
};

struct OrderBookEntry {
  std::string order_id;
  std::string plan_id;
  ContractType contract_type = ContractType::WEEKLY;
  QuotaUnit quantity_units = 0;
  EpochSec quota_expires_at_s = 0;
  MoneyFen ask_price_fen = 0;
  EpochMs created_at_ms = 0;
  std::int64_t priority_seq = 0;
};

struct RankedOrder {
  std::string order_id;
  std::string spec_key;
  int spec_rank = 1;
};

struct DeadlineResult {
  bool accepted = false;
  std::string error_code;
  std::string error_message;
  EpochSec delivery_deadline_at_s = 0;
  EpochSec effective_remaining_s = 0;
};

struct SettlementCheckItem {
  std::string code;
  std::string label;
  bool passed = false;
  std::string expected;
  std::string actual;
};

struct SettlementCheckInput {
  EpochSec now_s = 0;
  EpochSec delivery_deadline_at_s = 0;
  QuotaUnit expected_original_units = 0;
  QuotaUnit actual_original_units = 0;
  QuotaUnit expected_quantity_units = 0;
  QuotaUnit actual_deliverable_units = 0;
  std::string expected_plan_tier;
  std::string actual_plan_tier;
  std::string expected_shared_pool_key;
  std::string actual_shared_pool_key;
  std::string expected_cycle_id;
  std::string actual_cycle_id;
  std::string expected_rule_version;
  std::string actual_rule_version;
  EpochSec expected_quota_expires_at_s = 0;
  EpochSec actual_quota_expires_at_s = 0;
};

struct SettlementCheckResult {
  bool passed = false;
  std::string failure_code;
  std::string failure_reason;
  std::vector<SettlementCheckItem> checks;
};

struct WalletSnapshot {
  std::string user_id;
  MoneyFen available_fen = 0;
  MoneyFen frozen_fen = 0;
  bool check_expected_frozen = false;
  MoneyFen expected_frozen_fen = 0;
};

struct LotSnapshot {
  std::string lot_id;
  QuotaUnit initial_units = 0;
  QuotaUnit seller_available_units = 0;
  QuotaUnit frozen_units = 0;
  QuotaUnit buyer_available_units = 0;
  QuotaUnit consumed_units = 0;
  QuotaUnit expired_units = 0;
};

struct ConservationResult {
  bool ok = false;
  MoneyFen initial_total_cash_fen = 0;
  MoneyFen total_available_cash_fen = 0;
  MoneyFen total_frozen_cash_fen = 0;
  std::vector<std::string> violations;
};

}  // namespace tokenx::c2c
