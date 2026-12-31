#pragma once

#include <algorithm>
#include <cstdint>
#include <limits>
#include <string>
#include <tuple>
#include <vector>

#include "tokenx_c2c/settlement_engine.hpp"
#include "tokenx_c2c/types.hpp"

namespace tokenx::c2c {

constexpr std::size_t kMinBidTiers = 1;
constexpr std::size_t kMaxBidTiers = 8;
constexpr EpochSec kMaxTierRemainingSeconds = 365LL * 86400LL;
constexpr MoneyFen kMaxOrderPriceFen = 100000000LL;  // 1,000,000.00 CNY

struct BidTier {
  EpochSec min_remaining_s = 0;
  MoneyFen limit_fen = 0;
};

struct TierValidationResult {
  bool valid = false;
  std::string error_code;
  std::string error_message;
  EpochSec min_remaining_s = 0;  // H = first tier
  MoneyFen max_limit_fen = 0;    // M = highest tier
};

struct MatchBidCandidate {
  std::string buy_order_id;
  std::string buyer_user_id;
  std::string plan_id;
  ContractType contract_type = ContractType::WEEKLY;
  QuotaUnit quantity_units = 0;
  std::string plan_tier;
  std::string model_scope;
  std::string shared_pool_key;
  std::string rule_version;
  std::string status = "OPEN";
  EpochSec expires_at_s = 0;  // Lb
  MoneyFen max_limit_fen = 0;
  MoneyFen reserved_fen = 0;
  std::int64_t priority_seq = 0;
  std::vector<BidTier> tiers;
};

struct MatchAskCandidate {
  std::string order_id;
  std::string lot_id;
  std::string seller_user_id;
  std::string plan_id;
  ContractType contract_type = ContractType::WEEKLY;
  QuotaUnit quantity_units = 0;
  std::string plan_tier;
  std::string model_scope;
  std::string shared_pool_key;
  std::string rule_version;
  std::string status = "OPEN";
  MoneyFen ask_price_fen = 0;          // A
  EpochSec listing_expires_at_s = 0;   // Ls
  EpochSec quota_expires_at_s = 0;     // E
  QuotaUnit seller_available_units = 0;
  QuotaUnit frozen_units = 0;
  bool has_buyer = false;
  std::int64_t priority_seq = 0;
};

struct PairEvaluation {
  bool eligible = false;
  std::string reject_code;
  std::string reject_reason;
  std::string buy_order_id;
  std::string order_id;
  EpochSec delivery_deadline_at_s = 0;   // D
  EpochSec effective_remaining_s = 0;    // R = E - D
  EpochSec quota_expires_at_s = 0;       // E
  int matched_tier_index = -1;
  EpochSec matched_tier_min_remaining_s = 0;
  MoneyFen effective_bid_fen = 0;        // B
  MoneyFen ask_price_fen = 0;            // A
  MoneyFen savings_fen = 0;              // B - A (relative to buyer limit)
  MoneyFen locked_price_fen = 0;         // P (A for incoming BID, B for incoming ASK)
  std::int64_t counterparty_priority_seq = 0;
};

struct MatchDecision {
  bool matched = false;
  std::string taker_side;  // "BID" or "ASK"
  PairEvaluation selected;
  std::vector<PairEvaluation> candidates;
  std::string unmatched_reason;
};

struct ProjectedBidEntry {
  std::string buy_order_id;
  std::string buyer_user_id;
  bool eligible = false;
  std::string reject_code;
  std::string reject_reason;
  EpochSec delivery_deadline_at_s = 0;
  EpochSec effective_remaining_s = 0;
  int matched_tier_index = -1;
  EpochSec matched_tier_min_remaining_s = 0;
  MoneyFen effective_bid_fen = 0;  // B at reference E
  MoneyFen max_limit_fen = 0;      // M
  EpochSec expires_at_s = 0;       // Lb
  std::int64_t priority_seq = 0;
};

inline std::string make_compat_key(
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

inline TierValidationResult validate_bid_tiers(const std::vector<BidTier>& tiers) {
  TierValidationResult res;
  if (tiers.size() < kMinBidTiers || tiers.size() > kMaxBidTiers) {
    res.error_code = "INVALID_TIER_COUNT";
    res.error_message = "买单阶梯限价档位数量必须为 1 至 8 档";
    return res;
  }

  for (std::size_t i = 0; i < tiers.size(); ++i) {
    const auto& t = tiers[i];
    if (t.min_remaining_s <= 0 || t.min_remaining_s > kMaxTierRemainingSeconds) {
      res.error_code = "INVALID_TIER_DURATION";
      res.error_message = "档位最低可用时长必须为正整数秒且在合法范围内";
      return res;
    }
    if (t.limit_fen <= 0 || t.limit_fen > kMaxOrderPriceFen) {
      res.error_code = "INVALID_TIER_PRICE";
      res.error_message = "档位限价必须为正整数分且在合法范围内";
      return res;
    }
    if (i > 0) {
      if (t.min_remaining_s <= tiers[i - 1].min_remaining_s) {
        res.error_code = "NON_INCREASING_TIER_DURATION";
        res.error_message = "阶梯时间门槛必须严格递增且不可重复";
        return res;
      }
      if (t.limit_fen < tiers[i - 1].limit_fen) {
        res.error_code = "DECREASING_TIER_PRICE";
        res.error_message = "更长剩余有效期的阶梯限价不得低于更短期限的限价";
        return res;
      }
    }
  }

  res.valid = true;
  res.min_remaining_s = tiers.front().min_remaining_s;
  res.max_limit_fen = tiers.back().limit_fen;
  return res;
}

// Evaluate effective bid price B and hit tier for a given guaranteed effective remaining time R.
inline bool select_bid_tier(
    const std::vector<BidTier>& tiers,
    EpochSec effective_remaining_s,
    int& out_tier_index,
    EpochSec& out_min_remaining_s,
    MoneyFen& out_limit_fen) {
  out_tier_index = -1;
  out_min_remaining_s = 0;
  out_limit_fen = 0;
  for (std::size_t i = 0; i < tiers.size(); ++i) {
    if (tiers[i].min_remaining_s <= effective_remaining_s) {
      if (out_tier_index < 0 || tiers[i].limit_fen >= out_limit_fen) {
        out_tier_index = static_cast<int>(i);
        out_min_remaining_s = tiers[i].min_remaining_s;
        out_limit_fen = tiers[i].limit_fen;
      }
    }
  }
  return out_tier_index >= 0;
}

// Canonical pairwise matchability evaluator shared by preview, live matching, and order book.
inline PairEvaluation evaluate_pair(
    EpochSec now_s,
    const MatchBidCandidate& bid,
    const MatchAskCandidate& ask) {
  PairEvaluation ev;
  ev.buy_order_id = bid.buy_order_id;
  ev.order_id = ask.order_id;
  ev.quota_expires_at_s = ask.quota_expires_at_s;
  ev.ask_price_fen = ask.ask_price_fen;

  auto reject = [&](const std::string& code, const std::string& reason) -> PairEvaluation {
    ev.eligible = false;
    ev.reject_code = code;
    ev.reject_reason = reason;
    return ev;
  };

  if (bid.status != "OPEN") {
    return reject("BID_NOT_OPEN", "买单非挂单状态");
  }
  if (ask.status != "OPEN") {
    return reject("ASK_NOT_OPEN", "卖单非挂单状态");
  }
  if (bid.buyer_user_id == ask.seller_user_id) {
    return reject("SELF_TRADE_SKIPPED", "同一用户自成交跳过");
  }
  if (now_s >= bid.expires_at_s) {
    return reject("BID_EXPIRED", "买单已超过失效时间 Lb");
  }
  if (now_s >= ask.listing_expires_at_s) {
    return reject("ASK_LISTING_EXPIRED", "卖单已超过失效时间 Ls");
  }
  if (now_s >= ask.quota_expires_at_s) {
    return reject("QUOTA_EXPIRED", "原套餐额度已到期 E");
  }

  // Validate actual lot/plan compatibility attributes (excluding E, lot_id, seller, cycle_id)
  if (bid.plan_id != ask.plan_id ||
      bid.contract_type != ask.contract_type ||
      bid.quantity_units != ask.quantity_units ||
      bid.plan_tier != ask.plan_tier ||
      bid.model_scope != ask.model_scope ||
      bid.shared_pool_key != ask.shared_pool_key ||
      bid.rule_version != ask.rule_version) {
    return reject("TERMS_INCOMPATIBLE", "产品、档位、数量、模型范围、共享池或规则版本不一致");
  }

  if (ask.has_buyer || ask.frozen_units != 0 || ask.seller_available_units != ask.quantity_units || ask.quantity_units <= 0) {
    return reject("LOT_UNAVAILABLE", "卖方批次不可用或已被锁定/售出");
  }
  if (ask.ask_price_fen <= 0) {
    return reject("INVALID_ASK_PRICE", "卖单价格非法");
  }

  const auto tier_val = validate_bid_tiers(bid.tiers);
  if (!tier_val.valid) {
    return reject(tier_val.error_code, tier_val.error_message);
  }
  if (bid.reserved_fen < tier_val.max_limit_fen) {
    return reject("INSUFFICIENT_RESERVE", "买单预留资金不足");
  }

  // H is strictly fixed to the first tier's min_remaining_s.
  const EpochSec H = tier_val.min_remaining_s;
  const auto dl = compute_delivery_deadline(now_s, ask.quota_expires_at_s, H, kMaxDeliveryWaitSeconds);
  ev.delivery_deadline_at_s = dl.delivery_deadline_at_s;
  ev.effective_remaining_s = dl.effective_remaining_s;
  if (!dl.accepted) {
    return reject(dl.error_code, dl.error_message);
  }

  const EpochSec R = ask.quota_expires_at_s - dl.delivery_deadline_at_s;
  ev.effective_remaining_s = R;

  int hit_idx = -1;
  EpochSec hit_min_s = 0;
  MoneyFen B = 0;
  if (!select_bid_tier(bid.tiers, R, hit_idx, hit_min_s, B)) {
    return reject("NO_QUALIFYING_TIER", "有效剩余时长 R 未达到买方最低可用时长门槛 H");
  }

  ev.matched_tier_index = hit_idx;
  ev.matched_tier_min_remaining_s = hit_min_s;
  ev.effective_bid_fen = B;
  ev.savings_fen = B - ask.ask_price_fen;

  if (B < ask.ask_price_fen) {
    return reject(
        "PRICE_NOT_CROSSING",
        "买方有效限价 B 低于卖方报价 A");
  }

  ev.eligible = true;
  return ev;
}

// Continuous matching for an incoming BID against all resting OPEN ASKs.
// Priority: (B - A) DESC, A ASC, E ASC, ask.priority_seq ASC, ask.order_id ASC.
// Trade locks at resting ASK price: P = A.
inline MatchDecision match_incoming_bid(
    EpochSec now_s,
    const MatchBidCandidate& incoming_bid,
    const std::vector<MatchAskCandidate>& candidate_asks) {
  MatchDecision out;
  out.taker_side = "BID";
  out.candidates.reserve(candidate_asks.size());

  for (const auto& ask : candidate_asks) {
    auto ev = evaluate_pair(now_s, incoming_bid, ask);
    ev.counterparty_priority_seq = ask.priority_seq;
    if (ev.eligible) {
      ev.locked_price_fen = ask.ask_price_fen;  // P = A (resting side)
    }
    out.candidates.push_back(std::move(ev));
  }

  std::sort(out.candidates.begin(), out.candidates.end(), [](const PairEvaluation& x, const PairEvaluation& y) {
    if (x.eligible != y.eligible) {
      return x.eligible > y.eligible;
    }
    if (x.eligible) {
      return std::make_tuple(
                 -x.savings_fen,
                 x.ask_price_fen,
                 x.quota_expires_at_s,
                 x.counterparty_priority_seq,
                 x.order_id) <
             std::make_tuple(
                 -y.savings_fen,
                 y.ask_price_fen,
                 y.quota_expires_at_s,
                 y.counterparty_priority_seq,
                 y.order_id);
    }
    return std::make_tuple(x.quota_expires_at_s, x.ask_price_fen, x.counterparty_priority_seq, x.order_id) <
           std::make_tuple(y.quota_expires_at_s, y.ask_price_fen, y.counterparty_priority_seq, y.order_id);
  });

  if (!out.candidates.empty() && out.candidates.front().eligible) {
    out.matched = true;
    out.selected = out.candidates.front();
  } else {
    out.matched = false;
    if (out.candidates.empty()) {
      out.unmatched_reason = "当前盘口无同规格在售卖单，买单已入簿等待";
    } else {
      out.unmatched_reason = "无满足期限与价格交叉条件的可成交卖单，买单已入簿等待";
    }
  }
  return out;
}

// Continuous matching for an incoming ASK (or newly markdown-triggered ASK) against all resting OPEN BIDs.
// Priority: B DESC, bid.priority_seq ASC, bid.buy_order_id ASC.
// Trade locks at resting BID effective price: P = B (NEVER max_limit_fen M).
inline MatchDecision match_incoming_ask(
    EpochSec now_s,
    const MatchAskCandidate& incoming_ask,
    const std::vector<MatchBidCandidate>& candidate_bids) {
  MatchDecision out;
  out.taker_side = "ASK";
  out.candidates.reserve(candidate_bids.size());

  for (const auto& bid : candidate_bids) {
    auto ev = evaluate_pair(now_s, bid, incoming_ask);
    ev.counterparty_priority_seq = bid.priority_seq;
    if (ev.eligible) {
      ev.locked_price_fen = ev.effective_bid_fen;  // P = B (resting side)
    }
    out.candidates.push_back(std::move(ev));
  }

  std::sort(out.candidates.begin(), out.candidates.end(), [](const PairEvaluation& x, const PairEvaluation& y) {
    if (x.eligible != y.eligible) {
      return x.eligible > y.eligible;
    }
    if (x.eligible) {
      return std::make_tuple(-x.effective_bid_fen, x.counterparty_priority_seq, x.buy_order_id) <
             std::make_tuple(-y.effective_bid_fen, y.counterparty_priority_seq, y.buy_order_id);
    }
    return std::make_tuple(-x.effective_bid_fen, x.counterparty_priority_seq, x.buy_order_id) <
           std::make_tuple(-y.effective_bid_fen, y.counterparty_priority_seq, y.buy_order_id);
  });

  if (!out.candidates.empty() && out.candidates.front().eligible) {
    out.matched = true;
    out.selected = out.candidates.front();
  } else {
    out.matched = false;
    if (out.candidates.empty()) {
      out.unmatched_reason = "当前盘口无同规格在簿买单，卖单已挂牌等待";
    } else {
      out.unmatched_reason = "当前在簿买单对该到期时间有效出价不足或不满足最低时长，卖单已挂牌等待";
    }
  }
  return out;
}

// Project resting OPEN bids onto a specific reference expiry timestamp E (each multi-tier bid counted ONCE).
inline std::vector<ProjectedBidEntry> project_bids_for_expiry(
    EpochSec now_s,
    EpochSec reference_expiry_s,
    const std::vector<MatchBidCandidate>& bids) {
  std::vector<ProjectedBidEntry> out;
  out.reserve(bids.size());

  for (const auto& bid : bids) {
    ProjectedBidEntry entry;
    entry.buy_order_id = bid.buy_order_id;
    entry.buyer_user_id = bid.buyer_user_id;
    entry.max_limit_fen = bid.max_limit_fen;
    entry.expires_at_s = bid.expires_at_s;
    entry.priority_seq = bid.priority_seq;

    if (bid.status != "OPEN") {
      entry.reject_code = "BID_NOT_OPEN";
      entry.reject_reason = "买单非挂单状态";
      out.push_back(std::move(entry));
      continue;
    }
    if (now_s >= bid.expires_at_s) {
      entry.reject_code = "BID_EXPIRED";
      entry.reject_reason = "买单已过期";
      out.push_back(std::move(entry));
      continue;
    }
    const auto tv = validate_bid_tiers(bid.tiers);
    if (!tv.valid) {
      entry.reject_code = tv.error_code;
      entry.reject_reason = tv.error_message;
      out.push_back(std::move(entry));
      continue;
    }
    const auto dl = compute_delivery_deadline(now_s, reference_expiry_s, tv.min_remaining_s, kMaxDeliveryWaitSeconds);
    entry.delivery_deadline_at_s = dl.delivery_deadline_at_s;
    entry.effective_remaining_s = dl.effective_remaining_s;
    if (!dl.accepted) {
      entry.reject_code = dl.error_code;
      entry.reject_reason = dl.error_message;
      out.push_back(std::move(entry));
      continue;
    }
    const EpochSec R = reference_expiry_s - dl.delivery_deadline_at_s;
    entry.effective_remaining_s = R;
    int hit_idx = -1;
    EpochSec hit_min_s = 0;
    MoneyFen B = 0;
    if (!select_bid_tier(bid.tiers, R, hit_idx, hit_min_s, B)) {
      entry.reject_code = "NO_QUALIFYING_TIER";
      entry.reject_reason = "有效时长未达最低门槛 H";
      out.push_back(std::move(entry));
      continue;
    }
    entry.eligible = true;
    entry.matched_tier_index = hit_idx;
    entry.matched_tier_min_remaining_s = hit_min_s;
    entry.effective_bid_fen = B;
    out.push_back(std::move(entry));
  }

  std::sort(out.begin(), out.end(), [](const ProjectedBidEntry& a, const ProjectedBidEntry& b) {
    if (a.eligible != b.eligible) {
      return a.eligible > b.eligible;
    }
    return std::make_tuple(-a.effective_bid_fen, a.priority_seq, a.buy_order_id) <
           std::make_tuple(-b.effective_bid_fen, b.priority_seq, b.buy_order_id);
  });
  return out;
}

}  // namespace tokenx::c2c
