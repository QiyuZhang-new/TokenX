#pragma once

#include <algorithm>
#include <map>
#include <string>
#include <tuple>
#include <vector>

#include "tokenx_c2c/types.hpp"

namespace tokenx::c2c {

inline std::string make_spec_key(const OrderBookEntry& entry) {
  return entry.plan_id + "|" +
         (entry.contract_type == ContractType::WEEKLY ? "WEEKLY" : "FIXED") + "|" +
         std::to_string(entry.quantity_units) + "|" +
         std::to_string(entry.quota_expires_at_s);
}

// Cross-expiry compatibility key: groups instruments sharing identical contract terms
// (plan, contract type, native quantity, tier, model scope, shared pool, rule version)
// while intentionally excluding E, lot_id, seller source, and actual cycle_id.
inline std::string make_cross_expiry_key(
    const std::string& plan_id,
    ContractType contract_type,
    QuotaUnit quantity_units,
    const std::string& plan_tier,
    const std::string& model_scope,
    const std::string& shared_pool_key,
    const std::string& rule_version) {
  return plan_id + "|" +
         (contract_type == ContractType::WEEKLY ? "WEEKLY" : "FIXED") + "|" +
         std::to_string(quantity_units) + "|" +
         plan_tier + "|" +
         model_scope + "|" +
         shared_pool_key + "|" +
         rule_version;
}

// Ranks open sell orders using strict price-time priority within identical
// (plan_id, contract_type, quantity_units, quota_expires_at) specifications:
//   1. ask_price_fen ASC (price priority)
//   2. created_at_ms ASC (time priority)
//   3. order_id ASC      (deterministic tie-breaker)
// Across different specifications, orders are deterministically ordered by
// (plan_id ASC, quota_expires_at_s ASC, quantity_units DESC, ask_price_fen ASC, created_at_ms ASC).
inline std::vector<RankedOrder> rank_sell_orders(std::vector<OrderBookEntry> entries) {
  std::sort(entries.begin(), entries.end(), [](const OrderBookEntry& a, const OrderBookEntry& b) {
    const std::int64_t time_key_a = (a.priority_seq > 0 && b.priority_seq > 0) ? a.priority_seq : a.created_at_ms;
    const std::int64_t time_key_b = (a.priority_seq > 0 && b.priority_seq > 0) ? b.priority_seq : b.created_at_ms;
    const auto key_a = std::make_tuple(
        a.plan_id,
        static_cast<int>(a.contract_type),
        a.quota_expires_at_s,
        -a.quantity_units,
        a.ask_price_fen,
        time_key_a,
        a.order_id);
    const auto key_b = std::make_tuple(
        b.plan_id,
        static_cast<int>(b.contract_type),
        b.quota_expires_at_s,
        -b.quantity_units,
        b.ask_price_fen,
        time_key_b,
        b.order_id);
    return key_a < key_b;
  });

  std::map<std::string, int> spec_counts;
  std::vector<RankedOrder> ranked;
  ranked.reserve(entries.size());
  for (const auto& entry : entries) {
    const std::string spec_key = make_spec_key(entry);
    int rank = ++spec_counts[spec_key];
    ranked.push_back(RankedOrder{entry.order_id, spec_key, rank});
  }
  return ranked;
}

}  // namespace tokenx::c2c
