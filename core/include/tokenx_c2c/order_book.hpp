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

// Ranks open sell orders using strict price-time priority within identical
// (plan_id, contract_type, quantity_units, quota_expires_at) specifications:
//   1. ask_price_fen ASC (price priority)
//   2. created_at_ms ASC (time priority)
//   3. order_id ASC      (deterministic tie-breaker)
// Across different specifications, orders are deterministically ordered by
// (plan_id ASC, quota_expires_at_s ASC, quantity_units DESC, ask_price_fen ASC, created_at_ms ASC).
inline std::vector<RankedOrder> rank_sell_orders(std::vector<OrderBookEntry> entries) {
  std::sort(entries.begin(), entries.end(), [](const OrderBookEntry& a, const OrderBookEntry& b) {
    const auto key_a = std::make_tuple(
        a.plan_id,
        static_cast<int>(a.contract_type),
        a.quota_expires_at_s,
        -a.quantity_units,
        a.ask_price_fen,
        a.created_at_ms,
        a.order_id);
    const auto key_b = std::make_tuple(
        b.plan_id,
        static_cast<int>(b.contract_type),
        b.quota_expires_at_s,
        -b.quantity_units,
        b.ask_price_fen,
        b.created_at_ms,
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
