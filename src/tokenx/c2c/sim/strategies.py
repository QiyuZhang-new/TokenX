"""Interpretable quantitative buyer (B0-B3) and seller (S0-S3) strategies."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
from typing import Any

from tokenx.c2c.sim.adapter import Intent, Observation
from tokenx.c2c.valuation import ValuationInput, evaluate_quota


def parse_ratio_bps(value: Any, *, allow_one: bool = False) -> int:
    """Convert a decimal ratio (e.g. 0.70, '0.60', Decimal('0.85')) into exact integer basis points (1..9999 or 10000)."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"非法比例配置（不可为布尔或空）: {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"非法比例配置（非有限数值）: {value!r}")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"无法将比例解析为精确十进制数: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"非法比例配置（非有限十进制数）: {value!r}")
    scaled = dec * Decimal("10000")
    if scaled != scaled.to_integral_value():
        raise ValueError(f"比例配置超过 1 bp (0.0001) 精度上限: {value!r}")
    bps = int(scaled)
    upper = 10000 if allow_one else 9999
    if bps < 1 or bps > upper:
        raise ValueError(f"比例基点超出合法范围 [1, {upper}]: {value!r} -> {bps} bps")
    return bps


def parse_discount_bps(value: Any) -> int:
    """Parse a markdown discount ratio strictly into integer basis points in [1, 9999]."""
    return parse_ratio_bps(value, allow_one=False)


def apply_discount_fen(init_price_fen: int, discount_bps: int) -> int:
    """Compute exact fixed-point floor-discounted price in integer fen (minimum 1 fen)."""
    if isinstance(init_price_fen, bool) or not isinstance(init_price_fen, int) or init_price_fen < 1:
        raise ValueError(f"初始价格必须为正整数分: {init_price_fen!r}")
    if isinstance(discount_bps, bool) or not isinstance(discount_bps, int) or not (1 <= discount_bps <= 9999):
        raise ValueError(f"折扣基点必须为 [1, 9999] 整数: {discount_bps!r}")
    return max(1, (init_price_fen * discount_bps) // 10000)


def _merge_and_clean_tiers(raw_tiers: list[tuple[int, int]], *, max_cap_fen: int) -> list[dict[str, int]]:
    """Drop <=0 tiers, cap by max_cap_fen, enforce non-decreasing price, merge redundant tiers, max 8."""
    cleaned: list[dict[str, int]] = []
    for min_s, lim_fen in sorted(raw_tiers, key=lambda x: x[0]):
        capped = min(int(lim_fen), int(max_cap_fen))
        if min_s <= 0 or capped <= 0:
            continue
        if cleaned:
            if min_s == cleaned[-1]["min_remaining_s"]:
                cleaned[-1]["limit_fen"] = max(cleaned[-1]["limit_fen"], capped)
                continue
            if capped < cleaned[-1]["limit_fen"]:
                # Never inflate a lower tier above willingness; enforce monotonicity via suffix-min before calling
                continue
            if capped == cleaned[-1]["limit_fen"]:
                # Merge redundant tier keeping the shorter min_remaining_s threshold
                continue
        cleaned.append({"min_remaining_s": int(min_s), "limit_fen": int(capped)})
    return cleaned[:8]


def _suffix_min_monotonic(raw_pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Enforce non-decreasing willingness from longest to shortest via suffix minimum (never exceeds original)."""
    if not raw_pairs:
        return []
    ordered = sorted(raw_pairs, key=lambda x: x[0])
    out = [0] * len(ordered)
    running_min = ordered[-1][1]
    for i in range(len(ordered) - 1, -1, -1):
        running_min = min(running_min, ordered[i][1])
        out[i] = running_min
    return [(ordered[i][0], out[i]) for i in range(len(ordered))]


def _compute_ewma_rate_per_hour(obs: Observation, alpha: float) -> float:
    """Compute online EWMA task arrival rate (tasks/hour) over completed 15-min buckets of ALL realized demand."""
    bucket_s = 900
    ewma_per_bucket = obs.prior_rate_per_hour / 4.0
    elapsed = max(0, obs.now_s - obs.start_time_s)
    num_completed = elapsed // bucket_s
    if num_completed <= 0:
        return obs.prior_rate_per_hour

    counts = [0] * num_completed
    for tr in obs.realized_tasks:
        idx = (tr.use_at - obs.start_time_s) // bucket_s
        if 0 <= idx < num_completed:
            counts[idx] += 1

    for c in counts:
        ewma_per_bucket = alpha * float(c) + (1.0 - alpha) * ewma_per_bucket
    return max(0.05, ewma_per_bucket * 4.0)


def _estimate_weekly_scenario_probs(obs: Observation, pseudo_counts: list[float]) -> list[tuple[int, float]]:
    """Online Bayesian Dirichlet update of (50, 100, 200) bp scenario probabilities from realized tasks."""
    costs = [50, 100, 200]
    counts = [float(pseudo_counts[0]), float(pseudo_counts[1]), float(pseudo_counts[2])]
    for tr in obs.realized_tasks:
        if tr.required_units <= 60:
            counts[0] += 1.0
        elif tr.required_units <= 140:
            counts[1] += 1.0
        else:
            counts[2] += 1.0
    total = sum(counts)
    return [(costs[i], counts[i] / total) for i in range(3)]


def _estimate_task_value_fen(obs: Observation) -> int:
    vals = [t.value_fen for t in obs.realized_tasks] + [t.value_fen for t in obs.notified_tasks]
    if vals:
        return max(1, int(round(sum(vals) / len(vals))))
    return 100 if obs.contract_type == "WEEKLY" else 150


def _active_usable_lots_for_buyer(obs: Observation) -> list[tuple[int, int]]:
    """Return list of (quota_expires_at_s, available_units) currently usable by buyer."""
    out = []
    for lot in obs.lots:
        if lot.quota_expires_at_s <= obs.now_s:
            continue
        if lot.holding_role == "PURCHASED" and lot.buyer_available_units > 0:
            out.append((lot.quota_expires_at_s, lot.buyer_available_units))
        elif lot.holding_role == "PRIMARY_SELLER" and lot.active_order_id is None and lot.seller_available_units > 0:
            out.append((lot.quota_expires_at_s, lot.seller_available_units))
    out.sort(key=lambda x: x[0])
    return out


def _simulate_capacity_value(
    lots: list[tuple[int, int]],
    tasks_stream: list[tuple[int, int]],
    cost_units: int,
) -> int:
    """Read-only earliest-expiry single-lot capacity simulation returning total achievable task value (fen)."""
    if not lots or not tasks_stream or cost_units <= 0:
        return 0
    rem = [[exp_s, units] for exp_s, units in sorted(lots, key=lambda x: x[0])]
    total_val = 0
    for use_at, val_fen in sorted(tasks_stream, key=lambda x: x[0]):
        for entry in rem:
            if use_at < entry[0] and entry[1] >= cost_units:
                entry[1] -= cost_units
                total_val += val_fen
                break
    return total_val


def _build_expected_future_tasks(
    obs: Observation,
    *,
    start_s: int,
    horizon_end_s: int,
    est_rate_per_hour: float,
    est_val_fen: int,
) -> list[tuple[int, int]]:
    """Combine notified upcoming tasks with expected unnotified arrivals without double-counting."""
    if horizon_end_s <= start_s:
        return []
    bucket_s = 900
    tasks: list[tuple[int, int]] = []
    notified_by_bucket: dict[int, int] = {}

    for nt in obs.notified_tasks:
        if start_s <= nt.use_at < horizon_end_s:
            tasks.append((nt.use_at, nt.value_fen))
            b_idx = (nt.use_at - start_s) // bucket_s
            notified_by_bucket[b_idx] = notified_by_bucket.get(b_idx, 0) + 1

    t = start_s
    b_idx = 0
    carry = 0.0
    while t < horizon_end_s:
        b_end = min(horizon_end_s, t + bucket_s)
        frac_hours = float(b_end - t) / 3600.0
        exp_total = est_rate_per_hour * frac_hours
        already_notified = float(notified_by_bucket.get(b_idx, 0))
        extra = max(0.0, exp_total - already_notified)
        carry += extra
        n_emit = int(math.floor(carry + 1e-9))
        if n_emit > 0:
            carry -= n_emit
            step = max(1, (b_end - t) // (n_emit + 1))
            for k in range(n_emit):
                tasks.append((min(b_end - 1, t + step * (k + 1)), est_val_fen))
        t = b_end
        b_idx += 1

    tasks.sort(key=lambda x: x[0])
    return tasks


def _tiers_equal(existing_tiers: list[dict[str, Any]], new_tiers: list[dict[str, int]], min_delta: int) -> bool:
    if len(existing_tiers) != len(new_tiers):
        return False
    for a, b in zip(existing_tiers, new_tiers):
        if int(a["min_remaining_s"]) != int(b["min_remaining_s"]):
            return False
        if abs(int(a["limit_fen"]) - int(b["limit_fen"])) >= min_delta:
            return False
    return True


class BaseStrategy:
    name: str = "BASE"

    def __init__(self, *, overrides: dict[str, Any] | None = None) -> None:
        self.overrides = overrides or {}
        self._last_action_s: int = -10**9
        self._cancel_count: int = 0

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Buyer Strategies: B0 (PASS), B1 (FLAT), B2 (TERM), B3 (ADAPTIVE)
# ---------------------------------------------------------------------------
class BuyerPassStrategy(BaseStrategy):
    name = "B0_PASS"

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        return [Intent("NOOP", reason="B0_PASS: 不参与市场采购")], {"reason": "B0_PASS"}


class _BuyerStaticGridBase(BaseStrategy):
    """Shared base for B1 (FLAT) and B2 (TERM) ensuring identical budget, valuation params, grid, and caps."""

    def _get_grid(self, obs: Observation) -> list[int]:
        if "grid_seconds" in self.overrides:
            return [int(x) for x in self.overrides["grid_seconds"]]
        p = obs.strategy_params
        key = "weekly_grid_seconds" if obs.contract_type == "WEEKLY" else "fixed_grid_seconds"
        return [int(x) for x in p[key]]

    def _budget_cap(self, obs: Observation, available_plus_own_bid: int) -> int:
        if "disable_budget_ratio" in self.overrides and self.overrides["disable_budget_ratio"]:
            return available_plus_own_bid
        ratio_bps = parse_ratio_bps(obs.strategy_params.get("buyer_budget_ratio", 0.85), allow_one=True)
        return (int(available_plus_own_bid) * ratio_bps) // 10000

    def _raw_model_max_bid(self, obs: Observation, duration_s: int) -> int:
        p = obs.strategy_params
        val_params = (
            self.overrides.get("valuation_params")
            or (p["weekly_prior_valuation"] if obs.contract_type == "WEEKLY" else p["fixed_prior_valuation"])
        )
        res = evaluate_quota(
            ValuationInput(
                contract_type=obs.contract_type,
                available_units=obs.package_units,
                available_minutes=int(duration_s // 60),
                ask_price_fen=0,
                params=val_params,
                include_curve=False,
            )
        )
        return int(res["max_bid_fen"])

    def _has_sufficient_inventory(self, obs: Observation) -> bool:
        usable = _active_usable_lots_for_buyer(obs)
        min_units = 1000 if obs.contract_type == "WEEKLY" else 2000
        for exp_s, units in usable:
            if units >= min_units and (exp_s - obs.now_s) >= 3600:
                return True
        return False

    def _build_tiers(self, obs: Observation, budget_cap: int) -> tuple[list[dict[str, int]], dict[str, Any]]:
        raise NotImplementedError

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        # Guardrail 1: max 1 pending settlement per instrument
        if obs.pending_settlements:
            return [Intent("NOOP", reason="已有在途待交割单，不重复采购")], {"reason": "PENDING_SETTLEMENT"}

        # Guardrail 2: sufficient active inventory
        if self._has_sufficient_inventory(obs):
            if obs.open_buy_orders:
                bid = obs.open_buy_orders[0]
                return [Intent("CANCEL_BUY", {"buy_order_id": bid["buy_order_id"]}, reason="现有库存充足，撤销挂单")], {"reason": "INVENTORY_SUFFICIENT"}
            return [Intent("NOOP", reason="现有可用库存充足，暂不采购")], {"reason": "INVENTORY_SUFFICIENT"}

        # Guardrail 3: remaining market window too short for minimum grid tier
        grid = self._get_grid(obs)
        rem_window = obs.end_time_s - obs.now_s
        if rem_window < min(grid) and not self.overrides.get("ignore_window_end", False):
            if obs.open_buy_orders:
                bid = obs.open_buy_orders[0]
                return [Intent("CANCEL_BUY", {"buy_order_id": bid["buy_order_id"]}, reason="剩余窗口不足最低档时长，撤单")], {"reason": "WINDOW_TOO_SHORT"}
            return [Intent("NOOP", reason="剩余窗口不足最低档时长")], {"reason": "WINDOW_TOO_SHORT"}

        existing_bid = obs.open_buy_orders[0] if obs.open_buy_orders else None
        effective_cash = obs.available_fen + (int(existing_bid["reserved_fen"]) if existing_bid else 0)
        budget_cap = self._budget_cap(obs, effective_cash)

        tiers, pred = self._build_tiers(obs, budget_cap)
        constraints = {"effective_cash_fen": effective_cash, "budget_cap_fen": budget_cap, "grid_s": grid}

        if not tiers:
            if existing_bid:
                return [Intent("CANCEL_BUY", {"buy_order_id": existing_bid["buy_order_id"]}, reason="原始估值为零或资金不足，撤单")], {
                    "prediction": pred,
                    "constraints": constraints,
                    "reason": "ZERO_VALUATION_OR_BUDGET",
                }
            return [Intent("NOOP", reason="原始估值为零或预算不足，跳过报价")], {
                "prediction": pred,
                "constraints": constraints,
                "reason": "ZERO_VALUATION_OR_BUDGET",
            }

        ttl = int(self.overrides.get("order_ttl_s", obs.strategy_params.get("max_order_ttl_seconds", 5400)))
        lb_s = int(self.overrides["fixed_expires_at_s"]) if "fixed_expires_at_s" in self.overrides else min(obs.end_time_s, obs.now_s + ttl)
        if lb_s <= obs.now_s:
            return [Intent("NOOP", reason="挂单有效期不足")], {"prediction": pred, "constraints": constraints}

        if existing_bid:
            min_delta = int(obs.strategy_params.get("min_reprice_delta_fen", 50))
            cooldown = int(obs.strategy_params.get("cooldown_seconds", 900))
            max_cancels = int(obs.strategy_params.get("max_cancels_per_agent", 3))
            if _tiers_equal(existing_bid["tiers"], tiers, min_delta):
                return [Intent("NOOP", reason="现有挂单价格仍在容差内，保持排队优先权")], {"prediction": pred, "constraints": constraints}
            if (obs.now_s - self._last_action_s) < cooldown or self._cancel_count >= max_cancels:
                return [Intent("NOOP", reason="冷却期或撤单上限内，保持现有挂单")], {"prediction": pred, "constraints": constraints}
            self._cancel_count += 1
            self._last_action_s = obs.now_s
            return [
                Intent("CANCEL_BUY", {"buy_order_id": existing_bid["buy_order_id"]}, reason="撤旧换新买单"),
                Intent(
                    "PLACE_BUY",
                    {
                        "plan_id": obs.plan_id,
                        "quantity_units": obs.package_units,
                        "expires_at_s": lb_s,
                        "tiers": tiers,
                    },
                    reason=f"{self.name} 重新挂牌 ({len(tiers)} 档)",
                ),
            ], {"prediction": pred, "constraints": constraints}

        self._last_action_s = obs.now_s
        return [
            Intent(
                "PLACE_BUY",
                {
                    "plan_id": obs.plan_id,
                    "quantity_units": obs.package_units,
                    "expires_at_s": lb_s,
                    "tiers": tiers,
                },
                reason=f"{self.name} 提交买单 ({len(tiers)} 档, M={tiers[-1]['limit_fen']}分)",
            )
        ], {"prediction": pred, "constraints": constraints}


class BuyerFlatStrategy(_BuyerStaticGridBase):
    """B1: Single flat limit price from longest grid duration, with H = shortest grid duration."""

    name = "B1_FLAT"

    def _build_tiers(self, obs: Observation, budget_cap: int) -> tuple[list[dict[str, int]], dict[str, Any]]:
        grid = self._get_grid(obs)
        min_h = min(grid)
        max_h = max(grid)
        raw_val = self._raw_model_max_bid(obs, max_h)
        tiers = _merge_and_clean_tiers([(min_h, raw_val)], max_cap_fen=budget_cap)
        return tiers, {"model_max_bid_at_max_h_fen": raw_val, "min_h_s": min_h, "max_h_s": max_h}


class BuyerTermStrategy(_BuyerStaticGridBase):
    """B2: Stepped limit curve from raw evaluate_quota at each grid duration (zero skipped, never floored to 100)."""

    name = "B2_TERM"

    def _build_tiers(self, obs: Observation, budget_cap: int) -> tuple[list[dict[str, int]], dict[str, Any]]:
        grid = self._get_grid(obs)
        raw_by_h: dict[int, int] = {}
        pairs: list[tuple[int, int]] = []
        for h_s in grid:
            raw_val = self._raw_model_max_bid(obs, h_s)
            raw_by_h[h_s] = raw_val
            if raw_val > 0:
                pairs.append((h_s, raw_val))
        mono = _suffix_min_monotonic(pairs)
        tiers = _merge_and_clean_tiers(mono, max_cap_fen=budget_cap)
        return tiers, {"raw_model_max_bid_by_h_fen": raw_by_h}


class BuyerAdaptiveStrategy(_BuyerStaticGridBase):
    """B3: Online EWMA demand + Bayesian scenario weights + incremental capacity valuation + risk aversion lambda."""

    name = "B3_ADAPTIVE"

    def __init__(self, *, risk_lambda: float | None = None, overrides: dict[str, Any] | None = None) -> None:
        super().__init__(overrides=overrides)
        self._risk_lambda_override = risk_lambda
        if risk_lambda is not None and abs(risk_lambda) < 1e-9:
            self.name = "B3_ADAPTIVE_L0"

    def _has_sufficient_inventory(self, obs: Observation) -> bool:
        # B3 evaluates existing inventory directly inside incremental capacity G_s(h)!
        return False

    def _build_tiers(self, obs: Observation, budget_cap: int) -> tuple[list[dict[str, int]], dict[str, Any]]:
        b3_cfg = obs.strategy_params["b3_adaptive"]
        alpha = float(b3_cfg["ewma_alpha"])
        risk_lambda = float(b3_cfg["risk_lambda"] if self._risk_lambda_override is None else self._risk_lambda_override)
        pseudo = list(b3_cfg["pseudo_counts"])

        est_rate = _compute_ewma_rate_per_hour(obs, alpha)
        est_val_fen = _estimate_task_value_fen(obs)
        grid = self._get_grid(obs)
        existing_lots = _active_usable_lots_for_buyer(obs)

        if obs.contract_type == "WEEKLY":
            scenarios = _estimate_weekly_scenario_probs(obs, pseudo)
        else:
            scenarios = [(500, 1.0)]

        t_deliv = obs.now_s + 600
        future_tasks = _build_expected_future_tasks(
            obs,
            start_s=t_deliv,
            horizon_end_s=obs.end_time_s,
            est_rate_per_hour=est_rate,
            est_val_fen=est_val_fen,
        )

        # Baseline achievable value using existing inventory only
        base_val_by_s = {
            cost: _simulate_capacity_value(existing_lots, future_tasks, cost)
            for cost, _ in scenarios
        }

        raw_pairs: list[tuple[int, int]] = []
        diag_by_h: dict[str, Any] = {}
        for h_s in grid:
            pkg_exp = t_deliv + h_s
            # Tasks beyond agent's own task cutoff (obs.end_time_s) already excluded from future_tasks (valued at 0!)
            if obs.end_time_s <= t_deliv:
                raw_bid = 0
                diag_by_h[str(h_s)] = {"mu": 0.0, "g_low": 0.0, "raw_bid_fen": 0}
                continue

            lots_with = existing_lots + [(pkg_exp, obs.package_units)]
            gains: list[tuple[float, float]] = []
            for cost, prob in scenarios:
                v_with = _simulate_capacity_value(lots_with, future_tasks, cost)
                g_s = float(max(0, v_with - base_val_by_s[cost]))
                gains.append((prob, g_s))

            mu = sum(p * g for p, g in gains)
            g_low = min((g for p, g in gains if p > 0.0), default=0.0)
            raw_bid = int(math.floor(mu - risk_lambda * (mu - g_low) - obs.buyer_friction_fen))
            diag_by_h[str(h_s)] = {
                "mu": round(mu, 2),
                "g_low": round(g_low, 2),
                "raw_bid_fen": raw_bid,
            }
            raw_pairs.append((h_s, max(0, raw_bid)))

        # Suffix minimum from longest to shortest so curve is non-decreasing & never exceeds raw willingness
        mono_pairs = _suffix_min_monotonic(raw_pairs)
        tiers = _merge_and_clean_tiers(mono_pairs, max_cap_fen=budget_cap)

        pred = {
            "est_rate_per_hour": round(est_rate, 3),
            "est_task_value_fen": est_val_fen,
            "expected_future_tasks": len(future_tasks),
            "scenario_probs": {str(c): round(p, 4) for c, p in scenarios},
            "risk_lambda": risk_lambda,
            "by_horizon": diag_by_h,
        }
        return tiers, pred


# ---------------------------------------------------------------------------
# Seller Strategies: S0 (HOLD), S1 (FIXED_ASK), S2 (MARKDOWN), S3 (RESERVE)
# ---------------------------------------------------------------------------
class SellerHoldStrategy(BaseStrategy):
    name = "S0_HOLD"

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        return [Intent("NOOP", reason="S0_HOLD: 保留个人余量自用，不挂牌")], {"reason": "S0_HOLD"}


def _seller_anchor_price(obs: Observation) -> int:
    anchors = obs.strategy_params["seller_anchors"]
    base = int(anchors["WEEKLY_3000"] if obs.contract_type == "WEEKLY" else anchors["FIXED_6000"])
    return max(100, base + obs.ask_offset_fen)


def _find_eligible_seller_lot(obs: Observation) -> tuple[Any | None, str]:
    partial_blocked = False
    for lot in obs.lots:
        if lot.holding_role != "PRIMARY_SELLER":
            continue
        if lot.quota_expires_at_s <= obs.now_s:
            continue
        if lot.active_order_id is not None or lot.frozen_units > 0:
            return None, "LOT_ALREADY_LISTED_OR_LOCKED"
        if lot.seller_available_units == obs.package_units and lot.can_list:
            return lot, "OK"
        if 0 < lot.seller_available_units < obs.package_units:
            partial_blocked = True
    if partial_blocked:
        return None, "PARTIAL_LOT_UNLISTABLE_WHOLE_PACKAGE_RULE"
    return None, "NO_SELLABLE_LOT"


class SellerFixedAskStrategy(BaseStrategy):
    """S1: Fixed whole-package ask price with fixed seller-specific offset invariant across experiments."""

    name = "S1_FIXED_ASK"

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        if obs.open_sell_orders or obs.pending_settlements:
            return [Intent("NOOP", reason="已有生效卖单或待交割单")], {"reason": "ALREADY_ACTIVE"}
        lot, reason = _find_eligible_seller_lot(obs)
        if lot is None:
            return [Intent("NOOP", reason=reason)], {"reason": reason}

        ask_price = int(self.overrides.get("ask_price_fen", _seller_anchor_price(obs)))
        ls_s = lot.quota_expires_at_s
        if ls_s <= obs.now_s:
            return [Intent("NOOP", reason="批次已到期")], {"reason": "EXPIRED"}

        return [
            Intent(
                "PLACE_SELL",
                {
                    "lot_id": lot.lot_id,
                    "ask_price_fen": ask_price,
                    "listing_expires_at_s": ls_s,
                },
                reason=f"S1 固定价挂牌 ¥{ask_price / 100:.2f}",
            )
        ], {"prediction": {"anchor_price_fen": ask_price}}


class SellerMarkdownStrategy(BaseStrategy):
    """S2: Identical initial price & entry time to S1, scheduling native v0.2 single auto-markdown."""

    name = "S2_MARKDOWN"

    def __init__(self, *, discount_ratio: float | str | None = None, overrides: dict[str, Any] | None = None) -> None:
        super().__init__(overrides=overrides)
        self._discount_bps_override: int | None = None
        if discount_ratio is not None:
            self._discount_bps_override = parse_discount_bps(discount_ratio)
            if self._discount_bps_override == 6000:
                self.name = "S2_MARKDOWN_D60"
        if "discount_ratio" in self.overrides:
            # Eagerly validate override precision & range
            parse_discount_bps(self.overrides["discount_ratio"])

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        if obs.open_sell_orders or obs.pending_settlements:
            return [Intent("NOOP", reason="已有生效卖单或待交割单")], {"reason": "ALREADY_ACTIVE"}
        lot, reason = _find_eligible_seller_lot(obs)
        if lot is None:
            return [Intent("NOOP", reason=reason)], {"reason": reason}

        md_cfg = obs.strategy_params["s2_markdown"]
        lead_s = int(self.overrides.get("lead_seconds", md_cfg["lead_seconds"]))
        if "discount_ratio" in self.overrides:
            disc_bps = parse_discount_bps(self.overrides["discount_ratio"])
        elif self._discount_bps_override is not None:
            disc_bps = self._discount_bps_override
        else:
            disc_bps = parse_discount_bps(md_cfg["discount_ratio"])

        init_price = int(self.overrides.get("ask_price_fen", _seller_anchor_price(obs)))
        md_price = apply_discount_fen(init_price, disc_bps)
        e_s = lot.quota_expires_at_s
        ls_s = e_s
        trigger_t = e_s - lead_s

        # Record public best effective bid projected at this lot's exact E
        bids_at_e = [b for b in obs.public_bids_by_expiry.get(e_s, ()) if not b.is_own]
        best_bid = bids_at_e[0].effective_bid_fen if bids_at_e else 0
        pred = {
            "init_price_fen": init_price,
            "markdown_price_fen": md_price,
            "discount_bps": disc_bps,
            "discount_ratio": round(disc_bps / 10000.0, 4),
            "trigger_at_s": trigger_t,
            "public_best_bid_at_e_fen": best_bid,
            "spread_vs_init_fen": init_price - best_bid if best_bid > 0 else None,
        }

        if obs.now_s >= trigger_t:
            # Already within markdown threshold -> list directly at lowered price
            return [
                Intent(
                    "PLACE_SELL",
                    {
                        "lot_id": lot.lot_id,
                        "ask_price_fen": md_price,
                        "listing_expires_at_s": ls_s,
                    },
                    reason=f"S2 已进入临期阈值，直接按降后价 ¥{md_price / 100:.2f} 挂牌",
                )
            ], {"prediction": pred}

        payload: dict[str, Any] = {
            "lot_id": lot.lot_id,
            "ask_price_fen": init_price,
            "listing_expires_at_s": ls_s,
        }
        # Strict v0.2 rule: now < T < Ls <= E and 0 < md_price < init_price
        if obs.now_s < trigger_t < ls_s <= e_s and 0 < md_price < init_price:
            payload["auto_markdown_lead_s"] = lead_s
            payload["auto_markdown_price_fen"] = md_price

        return [
            Intent(
                "PLACE_SELL",
                payload,
                reason=f"S2 挂牌 ¥{init_price / 100:.2f}（余 {lead_s // 60} 分钟预约降至 ¥{md_price / 100:.2f}）",
            )
        ], {"prediction": pred}


class SellerReserveStrategy(BaseStrategy):
    """S3: Reservation-floor pricing from predicted personal V_keep + comparable settled prices + resting bid check."""

    name = "S3_RESERVE"

    def _predict_v_keep_and_floor(self, obs: Observation, lot_expiry_s: int) -> tuple[int, int, dict[str, Any]]:
        s3_cfg = obs.strategy_params["s3_reserve"]
        alpha = float(s3_cfg["ewma_alpha"])
        risk_buf = float(s3_cfg["risk_buffer_ratio"])
        min_floor = int(s3_cfg["min_floor_fen"])

        est_rate = _compute_ewma_rate_per_hour(obs, alpha)
        est_val_fen = _estimate_task_value_fen(obs)
        horizon_end = min(lot_expiry_s, obs.end_time_s)
        future_tasks = _build_expected_future_tasks(
            obs,
            start_s=obs.now_s,
            horizon_end_s=horizon_end,
            est_rate_per_hour=est_rate,
            est_val_fen=est_val_fen,
        )

        # Evaluate expected self-use value if keeping this package
        if obs.contract_type == "WEEKLY":
            scenarios = _estimate_weekly_scenario_probs(obs, [1.0, 2.0, 1.0])
            expected_v = sum(
                p * _simulate_capacity_value([(lot_expiry_s, obs.package_units)], future_tasks, cost)
                for cost, p in scenarios
            )
            # High-demand scenario risk buffer (1.35x arrival sensitivity)
            high_tasks = _build_expected_future_tasks(
                obs,
                start_s=obs.now_s,
                horizon_end_s=horizon_end,
                est_rate_per_hour=est_rate * 1.35,
                est_val_fen=est_val_fen,
            )
            high_v = _simulate_capacity_value([(lot_expiry_s, obs.package_units)], high_tasks, 100)
        else:
            expected_v = float(_simulate_capacity_value([(lot_expiry_s, obs.package_units)], future_tasks, 500))
            high_v = int(math.ceil(expected_v * (1.0 + risk_buf)))

        v_keep = int(round(expected_v))
        floor_c = max(min_floor, int(math.ceil(v_keep + risk_buf * max(0, high_v - v_keep))))
        return v_keep, floor_c, {
            "est_rate_per_hour": round(est_rate, 3),
            "expected_own_tasks": len(future_tasks),
            "v_keep_fen": v_keep,
            "high_v_fen": high_v,
            "reserve_floor_c_fen": floor_c,
        }

    def _comparable_ref_price(self, obs: Observation, approx_r_s: int) -> tuple[int, str]:
        tol = int(obs.strategy_params["s3_reserve"]["comparable_r_tolerance_s"])
        comps = [
            tr.price_fen
            for tr in obs.public_settled_trades
            if abs(tr.effective_remaining_s - approx_r_s) <= tol
        ]
        if comps:
            comps.sort()
            mid = len(comps) // 2
            med = comps[mid] if len(comps) % 2 == 1 else (comps[mid - 1] + comps[mid]) // 2
            return int(med), f"comparable_median({len(comps)})"
        return _seller_anchor_price(obs), "s1_anchor_fallback"

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        if obs.pending_settlements:
            return [Intent("NOOP", reason="已有在途待交割单")], {"reason": "PENDING_SETTLEMENT"}

        s3_cfg = obs.strategy_params["s3_reserve"]
        max_cancels = int(s3_cfg.get("max_cancels", 2))
        cooldown = int(obs.strategy_params.get("cooldown_seconds", 900))
        min_delta = int(obs.strategy_params.get("min_reprice_delta_fen", 50))

        # Check if seller has an OPEN ask currently
        if obs.open_sell_orders:
            ask = obs.open_sell_orders[0]
            e_s = int(ask["quota_expires_at_s"])
            v_keep, floor_c, pred = self._predict_v_keep_and_floor(obs, e_s)
            imminent_own_task = any(0 <= (nt.use_at - obs.now_s) <= 1800 for nt in obs.notified_tasks)
            bids_at_e = [b for b in obs.public_bids_by_expiry.get(e_s, ()) if not b.is_own]
            best_bid = bids_at_e[0].effective_bid_fen if bids_at_e else 0
            pred["public_best_bid_at_e_fen"] = best_bid

            # Cancel if own returning demand makes keeping more valuable or imminent notified task needs quota
            if (imminent_own_task or floor_c > int(ask["ask_price_fen"])) and self._cancel_count < max_cancels:
                self._cancel_count += 1
                self._last_action_s = obs.now_s
                return [
                    Intent("CANCEL_SELL", {"order_id": ask["order_id"]}, reason="S3 自用需求上升/任务临近，撤单保留自用")
                ], {"prediction": pred}

            # Reprice to take a resting bid >= C via maker pricing, or adjust downward with time decay
            approx_r = max(0, e_s - (obs.now_s + 600))
            ref_price, ref_src = self._comparable_ref_price(obs, approx_r)
            rem_ratio = max(0.0, min(1.0, float(e_s - obs.now_s) / float(max(1, e_s - obs.start_time_s))))
            target = max(
                floor_c,
                int(math.floor(ref_price * (float(s3_cfg["base_discount_weight"]) + float(s3_cfg["time_decay_weight"]) * rem_ratio))),
            )
            desired_ask = floor_c if (best_bid >= floor_c and best_bid < int(ask["ask_price_fen"])) else target
            pred["ref_price_fen"] = ref_price
            pred["ref_source"] = ref_src
            pred["desired_ask_fen"] = desired_ask

            if (
                desired_ask < int(ask["ask_price_fen"])
                and (int(ask["ask_price_fen"]) - desired_ask) >= min_delta
                and (obs.now_s - self._last_action_s) >= cooldown
                and self._cancel_count < max_cancels
            ):
                self._cancel_count += 1
                self._last_action_s = obs.now_s
                return [
                    Intent("CANCEL_SELL", {"order_id": ask["order_id"]}, reason="S3 随期限/买盘重估撤旧挂新"),
                    Intent(
                        "PLACE_SELL",
                        {
                            "lot_id": ask["lot_id"],
                            "ask_price_fen": desired_ask,
                            "listing_expires_at_s": e_s,
                        },
                        reason=f"S3 重估挂牌 ¥{desired_ask / 100:.2f}（底价 C=¥{floor_c / 100:.2f}）",
                    ),
                ], {"prediction": pred}

            return [Intent("NOOP", reason="S3 维持现有卖单挂牌")], {"prediction": pred}

        # No open sell order -> evaluate whether to list or hold
        lot, reason = _find_eligible_seller_lot(obs)
        if lot is None:
            return [Intent("NOOP", reason=reason)], {"reason": reason}

        e_s = lot.quota_expires_at_s
        v_keep, floor_c, pred = self._predict_v_keep_and_floor(obs, e_s)
        imminent_own_task = any(0 <= (nt.use_at - obs.now_s) <= 1800 for nt in obs.notified_tasks)
        bids_at_e = [b for b in obs.public_bids_by_expiry.get(e_s, ()) if not b.is_own]
        best_bid = bids_at_e[0].effective_bid_fen if bids_at_e else 0
        approx_r = max(0, e_s - (obs.now_s + 600))
        ref_price, ref_src = self._comparable_ref_price(obs, approx_r)
        rem_ratio = max(0.0, min(1.0, float(e_s - obs.now_s) / float(max(1, e_s - obs.start_time_s))))
        target = max(
            floor_c,
            int(math.floor(ref_price * (float(s3_cfg["base_discount_weight"]) + float(s3_cfg["time_decay_weight"]) * rem_ratio))),
        )
        pred.update(
            {
                "public_best_bid_at_e_fen": best_bid,
                "ref_price_fen": ref_price,
                "ref_source": ref_src,
                "target_ask_fen": target,
            }
        )

        # Hold if imminent own task or reservation floor exceeds market reference & best bid
        if imminent_own_task or (v_keep >= max(ref_price, best_bid) and v_keep > 0):
            return [Intent("NOOP", reason="S3 自用保留价值高或任务临近，暂保留不挂牌")], {"prediction": pred}

        # If best resting bid already covers reserve floor C, enter at C to execute via maker pricing (P = best_bid)!
        ask_price = floor_c if best_bid >= floor_c else target
        self._last_action_s = obs.now_s
        return [
            Intent(
                "PLACE_SELL",
                {
                    "lot_id": lot.lot_id,
                    "ask_price_fen": ask_price,
                    "listing_expires_at_s": e_s,
                },
                reason=(
                    f"S3 在簿买价 ¥{best_bid / 100:.2f} 覆盖底价 C=¥{floor_c / 100:.2f}，按底价入场成交"
                    if best_bid >= floor_c
                    else f"S3 按参考价与余期比例挂牌 ¥{ask_price / 100:.2f}（底价 C=¥{floor_c / 100:.2f}）"
                ),
            )
        ], {"prediction": pred}


STRATEGY_REGISTRY: dict[str, Any] = {
    "B0": BuyerPassStrategy,
    "B0_PASS": BuyerPassStrategy,
    "B1": BuyerFlatStrategy,
    "B1_FLAT": BuyerFlatStrategy,
    "B2": BuyerTermStrategy,
    "B2_TERM": BuyerTermStrategy,
    "B3": BuyerAdaptiveStrategy,
    "B3_ADAPTIVE": BuyerAdaptiveStrategy,
    "B3_L0": lambda overrides=None: BuyerAdaptiveStrategy(risk_lambda=0.0, overrides=overrides),
    "B3_ADAPTIVE_L0": lambda overrides=None: BuyerAdaptiveStrategy(risk_lambda=0.0, overrides=overrides),
    "S0": SellerHoldStrategy,
    "S0_HOLD": SellerHoldStrategy,
    "S1": SellerFixedAskStrategy,
    "S1_FIXED_ASK": SellerFixedAskStrategy,
    "S2": SellerMarkdownStrategy,
    "S2_MARKDOWN": SellerMarkdownStrategy,
    "S2_D60": lambda overrides=None: SellerMarkdownStrategy(discount_ratio=0.60, overrides=overrides),
    "S2_MARKDOWN_D60": lambda overrides=None: SellerMarkdownStrategy(discount_ratio=0.60, overrides=overrides),
    "S3": SellerReserveStrategy,
    "S3_RESERVE": SellerReserveStrategy,
}


BUYER_STRATEGIES: tuple[str, ...] = ("B0", "B1", "B2", "B3", "B3_L0")
SELLER_STRATEGIES: tuple[str, ...] = ("S0", "S1", "S2", "S3", "S2_D60")


def build_strategy(code: str, *, overrides: dict[str, Any] | None = None) -> BaseStrategy:
    key = code.strip().upper()
    if key not in STRATEGY_REGISTRY:
        raise ValueError(f"Unknown strategy code: {code}")
    factory = STRATEGY_REGISTRY[key]
    return factory(overrides=overrides)
