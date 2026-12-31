#pragma once

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <vector>

#include "tokenx_c2c/types.hpp"

namespace tokenx::c2c {

inline MoneyFen round_div_nearest(std::int64_t numerator, std::int64_t denominator) {
  if (denominator <= 0) {
    throw std::invalid_argument("denominator must be positive");
  }
  if (numerator >= 0) {
    return (numerator + denominator / 2) / denominator;
  }
  return -(((-numerator) + denominator / 2) / denominator);
}

inline ValuationResult evaluate_weekly(
    QuotaUnit available_bp,
    std::int64_t available_minutes,
    MoneyFen ask_price_fen,
    const WeeklyValuationParams& params) {
  if (params.tasks_per_hour < 0.0) {
    throw std::invalid_argument("tasks_per_hour must be non-negative");
  }
  if (params.value_per_task_fen < 0) {
    throw std::invalid_argument("value_per_task_fen must be non-negative");
  }
  if (params.fixed_cost_fen < 0) {
    throw std::invalid_argument("fixed_cost_fen must be non-negative");
  }
  if (params.scenarios.empty()) {
    throw std::invalid_argument("weekly valuation requires at least one scenario");
  }

  std::int64_t total_prob_bps = 0;
  for (const auto& sc : params.scenarios) {
    if (sc.cost_bp <= 0) {
      throw std::invalid_argument("scenario cost_bp must be positive");
    }
    if (sc.prob_bps < 0) {
      throw std::invalid_argument("scenario prob_bps must be non-negative");
    }
    total_prob_bps += sc.prob_bps;
  }
  if (total_prob_bps <= 0) {
    throw std::invalid_argument("sum of scenario probabilities must be positive");
  }

  ValuationResult res;
  res.contract_type = ContractType::WEEKLY;
  res.available_units = std::max<QuotaUnit>(0, available_bp);
  res.available_minutes = std::max<std::int64_t>(0, available_minutes);
  res.ask_price_fen = ask_price_fen;

  const std::int64_t max_tasks_by_time =
      res.available_minutes <= 0
          ? 0
          : static_cast<std::int64_t>(std::floor(
                (params.tasks_per_hour * static_cast<double>(res.available_minutes)) / 60.0 + 1e-12));

  std::int64_t weighted_gross_fen_x_bps = 0;
  double weighted_usable_bp = 0.0;
  double weighted_tasks = 0.0;
  MoneyFen worst_gross_fen = std::numeric_limits<MoneyFen>::max();

  res.scenarios.reserve(params.scenarios.size());
  for (const auto& sc : params.scenarios) {
    const std::int64_t max_tasks_by_quota = res.available_units / sc.cost_bp;
    const std::int64_t n_s = std::max<std::int64_t>(0, std::min(max_tasks_by_quota, max_tasks_by_time));
    const QuotaUnit usable_bp = n_s * sc.cost_bp;
    const MoneyFen gross_s_fen = n_s * params.value_per_task_fen;

    weighted_gross_fen_x_bps += sc.prob_bps * gross_s_fen;
    const double weight = static_cast<double>(sc.prob_bps) / static_cast<double>(total_prob_bps);
    weighted_usable_bp += weight * static_cast<double>(usable_bp);
    weighted_tasks += weight * static_cast<double>(n_s);
    if (sc.prob_bps > 0) {
      worst_gross_fen = std::min(worst_gross_fen, gross_s_fen);
    }

    res.scenarios.push_back(ScenarioOutcome{
        sc.name,
        sc.cost_bp,
        sc.prob_bps,
        n_s,
        usable_bp,
        gross_s_fen,
    });
  }

  if (worst_gross_fen == std::numeric_limits<MoneyFen>::max()) {
    worst_gross_fen = 0;
  }

  res.gross_expected_value_fen = round_div_nearest(weighted_gross_fen_x_bps, total_prob_bps);
  res.max_bid_fen = std::max<MoneyFen>(0, res.gross_expected_value_fen - params.fixed_cost_fen);
  res.conservative_gross_value_fen = worst_gross_fen;
  res.conservative_max_bid_fen = std::max<MoneyFen>(0, worst_gross_fen - params.fixed_cost_fen);
  res.expected_profit_fen = res.gross_expected_value_fen - params.fixed_cost_fen - ask_price_fen;
  res.expected_usable_units = weighted_usable_bp;
  res.expected_tasks = weighted_tasks;
  return res;
}

inline ValuationResult evaluate_fixed(
    QuotaUnit available_points,
    std::int64_t available_minutes,
    MoneyFen ask_price_fen,
    const FixedValuationParams& params) {
  if (params.value_per_1000_points_fen < 0) {
    throw std::invalid_argument("value_per_1000_points_fen must be non-negative");
  }
  if (params.max_points_per_hour < 0) {
    throw std::invalid_argument("max_points_per_hour must be non-negative");
  }
  if (params.fixed_cost_fen < 0) {
    throw std::invalid_argument("fixed_cost_fen must be non-negative");
  }

  ValuationResult res;
  res.contract_type = ContractType::FIXED;
  res.available_units = std::max<QuotaUnit>(0, available_points);
  res.available_minutes = std::max<std::int64_t>(0, available_minutes);
  res.ask_price_fen = ask_price_fen;

  const QuotaUnit max_points_by_time =
      res.available_minutes <= 0
          ? 0
          : (params.max_points_per_hour * res.available_minutes) / 60;
  const QuotaUnit usable_points = std::min(res.available_units, max_points_by_time);
  const MoneyFen gross_fen = round_div_nearest(usable_points * params.value_per_1000_points_fen, 1000);

  res.gross_expected_value_fen = gross_fen;
  res.max_bid_fen = std::max<MoneyFen>(0, gross_fen - params.fixed_cost_fen);
  res.conservative_gross_value_fen = gross_fen;
  res.conservative_max_bid_fen = res.max_bid_fen;
  res.expected_profit_fen = gross_fen - params.fixed_cost_fen - ask_price_fen;
  res.expected_usable_units = static_cast<double>(usable_points);
  res.expected_tasks = static_cast<double>(usable_points) / 1000.0;
  res.scenarios.push_back(ScenarioOutcome{
      "deterministic",
      1000,
      10000,
      usable_points / 1000,
      usable_points,
      gross_fen,
  });
  return res;
}

inline std::vector<std::int64_t> build_time_grid(
    std::int64_t max_minutes,
    std::int64_t step_minutes,
    std::int64_t highlight_minutes) {
  std::int64_t cap = std::max<std::int64_t>({60, max_minutes, highlight_minutes});
  std::int64_t step = std::max<std::int64_t>(5, step_minutes);
  std::vector<std::int64_t> pts;
  for (std::int64_t m = 0; m <= cap; m += step) {
    pts.push_back(m);
  }
  if (pts.empty() || pts.back() != cap) {
    pts.push_back(cap);
  }
  if (highlight_minutes >= 0 && highlight_minutes <= cap) {
    pts.push_back(highlight_minutes);
  }
  std::sort(pts.begin(), pts.end());
  pts.erase(std::unique(pts.begin(), pts.end()), pts.end());
  return pts;
}

inline std::vector<CurvePoint> build_weekly_curve(
    QuotaUnit available_bp,
    std::int64_t max_minutes,
    std::int64_t step_minutes,
    std::int64_t highlight_minutes,
    MoneyFen ask_price_fen,
    const WeeklyValuationParams& params) {
  const auto grid = build_time_grid(max_minutes, step_minutes, highlight_minutes);
  std::vector<CurvePoint> curve;
  curve.reserve(grid.size());
  for (std::int64_t m : grid) {
    const auto v = evaluate_weekly(available_bp, m, ask_price_fen, params);
    curve.push_back(CurvePoint{
        m,
        v.max_bid_fen,
        v.conservative_max_bid_fen,
        v.expected_profit_fen,
        v.expected_usable_units,
    });
  }
  return curve;
}

inline std::vector<CurvePoint> build_fixed_curve(
    QuotaUnit available_points,
    std::int64_t max_minutes,
    std::int64_t step_minutes,
    std::int64_t highlight_minutes,
    MoneyFen ask_price_fen,
    const FixedValuationParams& params) {
  const auto grid = build_time_grid(max_minutes, step_minutes, highlight_minutes);
  std::vector<CurvePoint> curve;
  curve.reserve(grid.size());
  for (std::int64_t m : grid) {
    const auto v = evaluate_fixed(available_points, m, ask_price_fen, params);
    curve.push_back(CurvePoint{
        m,
        v.max_bid_fen,
        v.conservative_max_bid_fen,
        v.expected_profit_fen,
        v.expected_usable_units,
    });
  }
  return curve;
}

}  // namespace tokenx::c2c
