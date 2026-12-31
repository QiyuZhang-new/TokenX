#pragma once

#include <algorithm>
#include <string>
#include <vector>

#include "tokenx_c2c/types.hpp"

namespace tokenx::c2c {

inline DeadlineResult compute_delivery_deadline(
    EpochSec accepted_at_s,
    EpochSec quota_expires_at_s,
    EpochSec min_remaining_s,
    EpochSec max_wait_s = kMaxDeliveryWaitSeconds) {
  DeadlineResult out;
  if (min_remaining_s < 0) {
    out.accepted = false;
    out.error_code = "INVALID_MIN_REMAINING";
    out.error_message = "最低剩余可用时间不能为负数";
    return out;
  }
  if (max_wait_s <= 0) {
    out.accepted = false;
    out.error_code = "INVALID_MAX_WAIT";
    out.error_message = "最大交割等待时间必须大于 0";
    return out;
  }
  if (accepted_at_s >= quota_expires_at_s) {
    out.accepted = false;
    out.error_code = "QUOTA_ALREADY_EXPIRED";
    out.error_message = "原套餐额度已到期，拒绝下单";
    return out;
  }

  const EpochSec deadline_s = std::min(accepted_at_s + max_wait_s, quota_expires_at_s - min_remaining_s);
  if (deadline_s < accepted_at_s) {
    out.accepted = false;
    out.error_code = "DEADLINE_BEFORE_NOW";
    out.error_message = "最迟交割时间 D 早于当前时刻，无法满足最低剩余可用时间要求，订单被拒绝";
    out.delivery_deadline_at_s = deadline_s;
    out.effective_remaining_s = std::max<EpochSec>(0, quota_expires_at_s - deadline_s);
    return out;
  }

  out.accepted = true;
  out.delivery_deadline_at_s = deadline_s;
  out.effective_remaining_s = std::max<EpochSec>(0, quota_expires_at_s - deadline_s);
  return out;
}

inline SettlementCheckResult verify_settlement(const SettlementCheckInput& in) {
  SettlementCheckResult res;
  res.passed = true;

  auto add_check = [&](const std::string& code,
                       const std::string& label,
                       bool ok,
                       const std::string& expected,
                       const std::string& actual,
                       const std::string& fail_code,
                       const std::string& fail_msg) {
    res.checks.push_back(SettlementCheckItem{code, label, ok, expected, actual});
    if (!ok && res.passed) {
      res.passed = false;
      res.failure_code = fail_code;
      res.failure_reason = fail_msg;
    }
  };

  // 1. Delivery deadline (inclusive: now <= D passes; now > D fails timeout)
  add_check(
      "DELIVERY_DEADLINE",
      "交割截止时间",
      in.now_s <= in.delivery_deadline_at_s,
      "<= " + std::to_string(in.delivery_deadline_at_s),
      std::to_string(in.now_s),
      "DELIVERY_TIMEOUT",
      "交割已超过最迟交割时间 D，交易自动取消并解除冻结");

  // 2. Original quota expiry time
  const bool expiry_match =
      (in.actual_quota_expires_at_s == in.expected_quota_expires_at_s) &&
      (in.now_s < in.actual_quota_expires_at_s);
  add_check(
      "QUOTA_EXPIRY",
      "原始到期时间",
      expiry_match,
      std::to_string(in.expected_quota_expires_at_s),
      std::to_string(in.actual_quota_expires_at_s),
      (in.now_s >= in.actual_quota_expires_at_s) ? "QUOTA_EXPIRED" : "EXPIRY_MISMATCH",
      (in.now_s >= in.actual_quota_expires_at_s)
          ? "原套餐额度已到期，无法完成交割"
          : "原套餐到期时间与约定不一致");

  // 3. Original balance and actual deliverable quantity
  const bool qty_ok =
      (in.expected_quantity_units > 0) &&
      (in.actual_original_units == in.expected_original_units) &&
      (in.actual_deliverable_units == in.expected_quantity_units);
  add_check(
      "QUOTA_QUANTITY",
      "原始余额与实际可交割数量",
      qty_ok,
      "原始=" + std::to_string(in.expected_original_units) + ", 交割=" + std::to_string(in.expected_quantity_units),
      "原始=" + std::to_string(in.actual_original_units) + ", 可交割=" + std::to_string(in.actual_deliverable_units),
      "QUOTA_SHORTAGE",
      "实际可交割额度不足（约定 " + std::to_string(in.expected_quantity_units) +
          "，实际可交割 " + std::to_string(in.actual_deliverable_units) + "），交易取消并解冻资金");

  // 4. Plan tier
  add_check(
      "PLAN_TIER",
      "套餐档位",
      in.actual_plan_tier == in.expected_plan_tier,
      in.expected_plan_tier,
      in.actual_plan_tier,
      "PLAN_TIER_MISMATCH",
      "套餐档位与约定不一致（约定 " + in.expected_plan_tier + "，实际 " + in.actual_plan_tier + "）");

  // 5. Shared quota pool
  add_check(
      "SHARED_POOL",
      "共享额度池",
      in.actual_shared_pool_key == in.expected_shared_pool_key,
      in.expected_shared_pool_key,
      in.actual_shared_pool_key,
      "SHARED_POOL_MISMATCH",
      "共享额度池标识不一致");

  // 6. Cycle ID
  add_check(
      "CYCLE_ID",
      "周期编号",
      in.actual_cycle_id == in.expected_cycle_id,
      in.expected_cycle_id,
      in.actual_cycle_id,
      "WRONG_CYCLE",
      "套餐周期编号不匹配（约定 " + in.expected_cycle_id + "，实际 " + in.actual_cycle_id + "），交易取消并解冻");

  // 7. Rule version
  add_check(
      "RULE_VERSION",
      "规则版本",
      in.actual_rule_version == in.expected_rule_version,
      in.expected_rule_version,
      in.actual_rule_version,
      "RULE_VERSION_MISMATCH",
      "套餐规则版本已变化（约定 " + in.expected_rule_version + "，实际 " + in.actual_rule_version + "），交易取消并解冻");

  return res;
}

inline ConservationResult verify_conservation(
    MoneyFen initial_total_cash_fen,
    const std::vector<WalletSnapshot>& wallets,
    const std::vector<LotSnapshot>& lots) {
  ConservationResult res;
  res.initial_total_cash_fen = initial_total_cash_fen;

  for (const auto& w : wallets) {
    if (w.available_fen < 0) {
      res.violations.push_back("Wallet negative available_fen for user " + w.user_id);
    }
    if (w.frozen_fen < 0) {
      res.violations.push_back("Wallet negative frozen_fen for user " + w.user_id);
    }
    if (w.check_expected_frozen && w.frozen_fen != w.expected_frozen_fen) {
      res.violations.push_back(
          "Wallet frozen mismatch for user " + w.user_id +
          ": wallet_frozen=" + std::to_string(w.frozen_fen) +
          ", expected_open_bids_plus_pending_settlements=" + std::to_string(w.expected_frozen_fen));
    }
    res.total_available_cash_fen += w.available_fen;
    res.total_frozen_cash_fen += w.frozen_fen;
  }

  if (res.total_available_cash_fen + res.total_frozen_cash_fen != initial_total_cash_fen) {
    res.violations.push_back(
        "Cash conservation violated: initial=" + std::to_string(initial_total_cash_fen) +
        ", available+frozen=" + std::to_string(res.total_available_cash_fen + res.total_frozen_cash_fen));
  }

  for (const auto& lot : lots) {
    if (lot.initial_units <= 0 ||
        lot.seller_available_units < 0 ||
        lot.frozen_units < 0 ||
        lot.buyer_available_units < 0 ||
        lot.consumed_units < 0 ||
        lot.expired_units < 0) {
      res.violations.push_back("Negative quota bucket in lot " + lot.lot_id);
    }
    const QuotaUnit total =
        lot.seller_available_units +
        lot.frozen_units +
        lot.buyer_available_units +
        lot.consumed_units +
        lot.expired_units;
    if (total != lot.initial_units) {
      res.violations.push_back(
          "Quota conservation violated in lot " + lot.lot_id +
          ": initial=" + std::to_string(lot.initial_units) +
          ", sum=" + std::to_string(total));
    }
  }

  res.ok = res.violations.empty();
  return res;
}

}  // namespace tokenx::c2c
