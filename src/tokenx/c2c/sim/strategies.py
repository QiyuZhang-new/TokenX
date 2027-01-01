"""Interpretable quantitative buyer (B0-B4) and seller (S0-S4) strategies and fair ablations."""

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

        # Guardrail 3: forbid new trading at/after trade_end_s; check remaining CONSUMPTION window for minimum grid tier
        if obs.now_s >= obs.effective_trade_end_s:
            return [Intent("NOOP", reason="交易窗口已收盘，不再新增挂单")], {"reason": "TRADING_CLOSED"}
        grid = self._get_grid(obs)
        rem_window = obs.effective_consumption_end_s - obs.now_s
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
        lb_s = int(self.overrides["fixed_expires_at_s"]) if "fixed_expires_at_s" in self.overrides else min(obs.effective_trade_end_s, obs.now_s + ttl)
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
        cons_end = obs.effective_consumption_end_s
        future_tasks = _build_expected_future_tasks(
            obs,
            start_s=t_deliv,
            horizon_end_s=cons_end,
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
            # Tasks beyond consumption_end_s already excluded from future_tasks (valued at 0!)
            if cons_end <= t_deliv:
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
        ls_s = min(lot.quota_expires_at_s, obs.effective_trade_end_s)
        if ls_s <= obs.now_s:
            return [Intent("NOOP", reason="批次已到期或交易已收盘")], {"reason": "EXPIRED"}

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
        ls_s = min(e_s, obs.effective_trade_end_s)
        if ls_s <= obs.now_s:
            return [Intent("NOOP", reason="批次已到期或交易已收盘")], {"reason": "EXPIRED"}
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
        horizon_end = min(lot_expiry_s, obs.effective_consumption_end_s)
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
            lot_start_s = obs.effective_entry_time_s if obs.market_mode == "DYNAMIC" else obs.start_time_s
            rem_ratio = max(0.0, min(1.0, float(e_s - obs.now_s) / float(max(1, e_s - lot_start_s))))
            target = max(
                floor_c,
                int(math.floor(ref_price * (float(s3_cfg["base_discount_weight"]) + float(s3_cfg["time_decay_weight"]) * rem_ratio))),
            )
            desired_ask = floor_c if (best_bid >= floor_c and best_bid < int(ask["ask_price_fen"])) else target
            pred["ref_price_fen"] = ref_price
            pred["ref_source"] = ref_src
            pred["desired_ask_fen"] = desired_ask

            ls_s = min(e_s, obs.effective_trade_end_s)
            if (
                ls_s > obs.now_s
                and desired_ask < int(ask["ask_price_fen"])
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
                            "listing_expires_at_s": ls_s,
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
        ls_s = min(e_s, obs.effective_trade_end_s)
        if ls_s <= obs.now_s:
            return [Intent("NOOP", reason="批次已到期或交易已收盘")], {"reason": "EXPIRED"}
        v_keep, floor_c, pred = self._predict_v_keep_and_floor(obs, e_s)
        imminent_own_task = any(0 <= (nt.use_at - obs.now_s) <= 1800 for nt in obs.notified_tasks)
        bids_at_e = [b for b in obs.public_bids_by_expiry.get(e_s, ()) if not b.is_own]
        best_bid = bids_at_e[0].effective_bid_fen if bids_at_e else 0
        approx_r = max(0, e_s - (obs.now_s + 600))
        ref_price, ref_src = self._comparable_ref_price(obs, approx_r)
        lot_start_s = lot.available_at_s if (obs.market_mode == "DYNAMIC" and lot.available_at_s > 0) else obs.start_time_s
        rem_ratio = max(0.0, min(1.0, float(e_s - obs.now_s) / float(max(1, e_s - lot_start_s))))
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
                    "listing_expires_at_s": ls_s,
                },
                reason=(
                    f"S3 在簿买价 ¥{best_bid / 100:.2f} 覆盖底价 C=¥{floor_c / 100:.2f}，按底价入场成交"
                    if best_bid >= floor_c
                    else f"S3 按参考价与余期比例挂牌 ¥{ask_price / 100:.2f}（底价 C=¥{floor_c / 100:.2f}）"
                ),
            )
        ], {"prediction": pred}


# ---------------------------------------------------------------------------
# v0.4 New Strategies & Fair Ablations:
#   Buyers:  B1_4H, B3_SHORT, B4 (B4_DYNAMIC), B4_STATIC, B4_2H
#   Sellers: S4 (S4_DYNAMIC), S4_NOBOOK
# ---------------------------------------------------------------------------
def _build_segmented_future_tasks(
    *,
    notified_tasks: tuple[Any, ...] | list[Any],
    start_s: int,
    horizon_end_s: int,
    near_end_s: int,
    near_rate_per_hour: float,
    far_rate_per_hour: float,
    est_val_fen: int,
) -> list[tuple[int, int]]:
    """Build time-segmented future task stream deduplicating notified tasks by task_id (zero double-counting)."""
    if horizon_end_s <= start_s:
        return []
    bucket_s = 900
    tasks: list[tuple[int, int]] = []
    notified_by_bucket: dict[int, int] = {}
    seen_ids: set[str] = set()

    for nt in notified_tasks:
        tid = str(nt.task_id)
        if tid in seen_ids:
            continue
        seen_ids.add(tid)
        if start_s <= int(nt.use_at) < horizon_end_s:
            tasks.append((int(nt.use_at), int(nt.value_fen)))
            b_idx = (int(nt.use_at) - start_s) // bucket_s
            notified_by_bucket[b_idx] = notified_by_bucket.get(b_idx, 0) + 1

    t = start_s
    b_idx = 0
    carry = 0.0
    while t < horizon_end_s:
        b_end = min(horizon_end_s, t + bucket_s)
        frac_hours = float(b_end - t) / 3600.0
        rate = near_rate_per_hour if t < near_end_s else far_rate_per_hour
        exp_total = rate * frac_hours
        already_notified = float(notified_by_bucket.get(b_idx, 0))
        extra = max(0.0, exp_total - already_notified)
        carry += extra
        n_emit = int(math.floor(carry + 1e-9))
        if n_emit > 0:
            carry -= n_emit
            step = max(1, (b_end - t) // (n_emit + 1))
            for k in range(n_emit):
                tasks.append((min(b_end - 1, t + step * (k + 1)), int(est_val_fen)))
        t = b_end
        b_idx += 1

    tasks.sort(key=lambda x: x[0])
    return tasks


def _get_b4_cfg(obs: Observation) -> dict[str, Any]:
    default_cfg = {
        "long_prior_weight_hours": 1.5,
        "short_window_seconds": 1800,
        "short_prior_weight_hours": 0.75,
        "near_horizon_seconds": 7200,
        "short_blend_weight": 0.55,
        "expected_delivery_wait_s": 120,
        "risk_lambda": 0.45,
        "pseudo_counts": [1.0, 2.0, 1.0],
        "wait_option_step_seconds": 900,
        "wait_option_base_ratio": 0.14,
        "wait_option_supply_bonus_ratio": 0.06,
        "wait_option_max_ratio": 0.25,
        "static_uniform_prior_rate": {"WEEKLY": 5.0, "FIXED": 2.0},
        "static_uniform_task_value_fen": {"WEEKLY": 100, "FIXED": 150},
        "max_cancels": 3,
    }
    raw = obs.strategy_params.get("b4_dynamic")
    if isinstance(raw, dict):
        merged = dict(default_cfg)
        merged.update(raw)
        return merged
    return default_cfg


def _get_s4_cfg(obs: Observation) -> dict[str, Any]:
    default_cfg = {
        "ewma_alpha": 0.30,
        "risk_buffer_ratio": 0.15,
        "min_floor_fen": 400,
        "comparable_r_tolerance_s": 5400,
        "wait_horizon_seconds": 3600,
        "fill_prob_prior_base": 0.55,
        "fill_prob_price_elasticity": 2.2,
        "fill_prob_depth_bonus_per_bid": 0.10,
        "fill_prob_depth_bonus_cap": 0.25,
        "fill_prob_time_min_factor": 0.20,
        "take_margin_fen": 0,
        "imminent_task_window_seconds": 1800,
        "markdown_lead_seconds": 9000,
        "markdown_discount_ratio": 0.70,
        "max_cancels": 3,
    }
    raw = obs.strategy_params.get("s4_dynamic")
    if isinstance(raw, dict):
        merged = dict(default_cfg)
        merged.update(raw)
        return merged
    return default_cfg


class BuyerFlat4hStrategy(BuyerFlatStrategy):
    """B1_4H: Flat limit bid restricted to [2h, 4h] (max_h=4h, H=2h) for fair legacy & dynamic comparison."""

    name = "B1_4H"

    def _get_grid(self, obs: Observation) -> list[int]:
        if "grid_seconds" in self.overrides:
            return [int(x) for x in self.overrides["grid_seconds"]]
        return [int(x) for x in obs.strategy_params.get("b1_4h_grid_seconds", [7200, 14400])]


class BuyerAdaptiveShortGridStrategy(BuyerAdaptiveStrategy):
    """B3_SHORT: Identical to B3_ADAPTIVE except using expanded short-horizon grid [0.5h, 1h, 2h, 4h, 8h/6h]."""

    name = "B3_SHORT"

    def _get_grid(self, obs: Observation) -> list[int]:
        if "grid_seconds" in self.overrides:
            return [int(x) for x in self.overrides["grid_seconds"]]
        p = obs.strategy_params
        if obs.contract_type == "WEEKLY":
            return [int(x) for x in p.get("weekly_short_grid_seconds", [1800, 3600, 7200, 14400, 28800])]
        return [int(x) for x in p.get("fixed_short_grid_seconds", [1800, 3600, 7200, 14400, 21600])]


class BuyerDynamicTaskStrategy(_BuyerStaticGridBase):
    """B4: Personalized task-deadline & shrinkage demand + single-lot incremental ΔV + non-negative wait option.

    Ablations controlled via flags (keep decision clock, grid, risk, inventory, budget, and rest invariant):
      - static_demand=True  -> B4_STATIC (uniform contract prior, disables personal rate shifts & notified urgency)
      - prior_only=True     -> B4_PRIOR_ONLY (starts from B4_STATIC, swaps ONLY the 5 rates to personal visible prior)
      - uniform_start=True  -> B4_UNIFORM_START (full B4, sets ONLY initial prior_rate to uniform contract value 5/h or 2/h)
      - hold_rate=True      -> B4_HOLD_RATE (full B4, freezes long/short/near/far rates at personal prior; keeps notices, value, cost probs)
      - no_wait=True        -> B4_NO_WAIT (full B4, sets ONLY wait_option_max_ratio=0 so wait deduction=0)
      - short_grid=False    -> B4_2H (restores original [2h, 4h, 8h/6h] grid)
    """

    name = "B4_DYNAMIC"

    def __init__(
        self,
        *,
        static_demand: bool = False,
        short_grid: bool = True,
        grid_1h: bool = False,
        prior_only: bool = False,
        uniform_start: bool = False,
        hold_rate: bool = False,
        no_wait: bool = False,
        overrides: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(overrides=overrides)
        self._static_demand = bool(static_demand)
        self._short_grid = bool(short_grid)
        self._grid_1h = bool(grid_1h)
        self._prior_only = bool(prior_only)
        self._uniform_start = bool(uniform_start)
        self._hold_rate = bool(hold_rate)
        self._no_wait = bool(no_wait)
        if self._static_demand:
            self.name = "B4_STATIC"
        elif self._prior_only:
            self.name = "B4_PRIOR_ONLY"
        elif self._uniform_start:
            self.name = "B4_UNIFORM_START"
        elif self._hold_rate:
            self.name = "B4_HOLD_RATE"
        elif self._no_wait:
            self.name = "B4_NO_WAIT"
        elif self._grid_1h:
            self.name = "B4_1H"
        elif not self._short_grid:
            self.name = "B4_2H"
        else:
            self.name = "B4_DYNAMIC"

    def _has_sufficient_inventory(self, obs: Observation) -> bool:
        # B4 evaluates existing inventory directly inside single-lot incremental capacity ΔV_s(h)!
        return False

    def _get_grid(self, obs: Observation) -> list[int]:
        if "grid_seconds" in self.overrides:
            return [int(x) for x in self.overrides["grid_seconds"]]
        p = obs.strategy_params
        if self._grid_1h:
            if obs.contract_type == "WEEKLY":
                g = [int(x) for x in p.get("weekly_short_grid_seconds", [1800, 3600, 7200, 14400, 28800])]
            else:
                g = [int(x) for x in p.get("fixed_short_grid_seconds", [1800, 3600, 7200, 14400, 21600])]
            return g[1:] if (g and g[0] == 1800) else g
        if self._short_grid:
            if obs.contract_type == "WEEKLY":
                return [int(x) for x in p.get("weekly_short_grid_seconds", [1800, 3600, 7200, 14400, 28800])]
            return [int(x) for x in p.get("fixed_short_grid_seconds", [1800, 3600, 7200, 14400, 21600])]
        key = "weekly_grid_seconds" if obs.contract_type == "WEEKLY" else "fixed_grid_seconds"
        return [int(x) for x in p[key]]

    def _estimate_demand(self, obs: Observation, cfg: dict[str, Any]) -> dict[str, Any]:
        """Compute time-segmented arrival rates, task value, scenario probs, and notified task set."""
        uniform_rates = cfg.get("static_uniform_prior_rate", {"WEEKLY": 5.0, "FIXED": 2.0})
        uniform_vals = cfg.get("static_uniform_task_value_fen", {"WEEKLY": 100, "FIXED": 150})
        if self._static_demand or self._prior_only:
            # B4_STATIC: uniform contract prior ONLY; B4_PRIOR_ONLY: ONLY swap the 5 rates to personal visible prior!
            if self._prior_only:
                rate = max(0.05, float(obs.prior_rate_per_hour))
                dmode = "PRIOR_ONLY_STATIC"
            else:
                rate = float(uniform_rates.get(obs.contract_type, 5.0 if obs.contract_type == "WEEKLY" else 2.0))
                dmode = "STATIC_UNIFORM_PRIOR"
            val_fen = int(uniform_vals.get(obs.contract_type, 100 if obs.contract_type == "WEEKLY" else 150))
            scenarios = [(50, 0.25), (100, 0.50), (200, 0.25)] if obs.contract_type == "WEEKLY" else [(500, 1.0)]
            return {
                "mode": dmode,
                "prior_rate_per_hour": round(rate, 4),
                "long_rate_per_hour": round(rate, 4),
                "short_rate_per_hour": round(rate, 4),
                "near_rate_per_hour": round(rate, 4),
                "far_rate_per_hour": round(rate, 4),
                "est_task_value_fen": val_fen,
                "scenarios": scenarios,
                "notified_tasks_used": (),
                "realized_total": 0,
                "realized_missed": 0,
                "realized_short_window": 0,
            }

        entry_s = obs.effective_entry_time_s
        t_obs_h = max(0.0, float(obs.now_s - entry_s) / 3600.0)
        w_long = float(cfg["long_prior_weight_hours"])
        short_win_s = int(cfg["short_window_seconds"])
        w_short = float(cfg["short_prior_weight_hours"])
        beta_short = float(cfg["short_blend_weight"])

        if self._uniform_start:
            prior_rate = max(0.05, float(uniform_rates.get(obs.contract_type, 5.0 if obs.contract_type == "WEEKLY" else 2.0)))
        else:
            prior_rate = max(0.05, float(obs.prior_rate_per_hour))
        realized_since_entry = [tr for tr in obs.realized_tasks if int(tr.use_at) >= entry_s]
        n_long = len(realized_since_entry)
        n_missed = sum(1 for tr in realized_since_entry if not tr.completed)
        t_short_h = min(float(short_win_s), max(0.0, float(obs.now_s - entry_s))) / 3600.0
        n_short = sum(1 for tr in realized_since_entry if (obs.now_s - short_win_s) <= int(tr.use_at) <= obs.now_s)

        if self._hold_rate:
            # Freeze long/short/near/far rates at personal visible prior; keep notices, realized value, cost probs!
            long_rate = prior_rate
            short_rate = prior_rate
            near_rate = prior_rate
            far_rate = prior_rate
            dmode = "HOLD_RATE_DYNAMIC"
        else:
            long_rate = max(0.05, (prior_rate * w_long + float(n_long)) / max(1e-6, w_long + t_obs_h))
            short_rate = max(0.05, (long_rate * w_short + float(n_short)) / max(1e-6, w_short + t_short_h))
            near_rate = max(0.05, beta_short * short_rate + (1.0 - beta_short) * long_rate)
            far_rate = long_rate
            dmode = "UNIFORM_START_DYNAMIC" if self._uniform_start else "PERSONAL_SHRINKAGE_DYNAMIC"

        est_val_fen = _estimate_task_value_fen(obs)
        if obs.contract_type == "WEEKLY":
            scenarios = _estimate_weekly_scenario_probs(obs, list(cfg["pseudo_counts"]))
        else:
            scenarios = [(500, 1.0)]

        return {
            "mode": dmode,
            "prior_rate_per_hour": round(prior_rate, 4),
            "long_rate_per_hour": round(long_rate, 4),
            "short_rate_per_hour": round(short_rate, 4),
            "near_rate_per_hour": round(near_rate, 4),
            "far_rate_per_hour": round(far_rate, 4),
            "est_task_value_fen": int(est_val_fen),
            "scenarios": scenarios,
            "notified_tasks_used": tuple(obs.notified_tasks),
            "realized_total": n_long,
            "realized_missed": n_missed,
            "realized_short_window": n_short,
        }

    def _build_tiers(self, obs: Observation, budget_cap: int) -> tuple[list[dict[str, int]], dict[str, Any]]:
        cfg = _get_b4_cfg(obs)
        dem = self._estimate_demand(obs, cfg)
        grid = self._get_grid(obs)
        existing_lots = _active_usable_lots_for_buyer(obs)

        tau_deliv = max(0, int(self.overrides.get("expected_delivery_wait_s", cfg["expected_delivery_wait_s"])))
        risk_lambda = float(self.overrides.get("risk_lambda", cfg["risk_lambda"]))
        wait_step_s = max(60, int(cfg["wait_option_step_seconds"]))
        wait_base_ratio = float(cfg["wait_option_base_ratio"])
        wait_supply_bonus = float(cfg["wait_option_supply_bonus_ratio"])
        wait_max_ratio = 0.0 if self._no_wait else float(cfg["wait_option_max_ratio"])
        near_horizon_s = int(cfg["near_horizon_seconds"])

        t_avail = obs.now_s + tau_deliv
        cons_end = obs.effective_consumption_end_s
        trade_end = obs.effective_trade_end_s
        rem_trade_s = max(0, trade_end - obs.now_s)
        total_trade_s = max(1, trade_end - obs.start_time_s)
        rem_trade_frac = max(0.0, min(1.0, float(rem_trade_s) / float(total_trade_s)))

        future_tasks = _build_segmented_future_tasks(
            notified_tasks=dem["notified_tasks_used"],
            start_s=t_avail,
            horizon_end_s=cons_end,
            near_end_s=t_avail + near_horizon_s,
            near_rate_per_hour=float(dem["near_rate_per_hour"]),
            far_rate_per_hour=float(dem["far_rate_per_hour"]),
            est_val_fen=int(dem["est_task_value_fen"]),
        )
        wait_window_end_s = min(cons_end, t_avail + wait_step_s)
        imminent_tasks = [t for t in future_tasks if t[0] < wait_window_end_s]

        scenarios = dem["scenarios"]
        base_val_by_s = {cost: _simulate_capacity_value(existing_lots, future_tasks, cost) for cost, _ in scenarios}
        base_imm_by_s = {cost: _simulate_capacity_value(existing_lots, imminent_tasks, cost) for cost, _ in scenarios}

        # Public supply & recent settled reference info for wait option value
        public_asks = [a for a in obs.public_asks if not a.is_own]
        raw_pairs: list[tuple[int, int]] = []
        diag_by_h: dict[str, Any] = {}

        for h_s in grid:
            if cons_end <= t_avail or (cons_end - obs.now_s) < h_s and not self.overrides.get("ignore_window_end", False):
                diag_by_h[str(h_s)] = {
                    "e_delta_v_fen": 0.0,
                    "delta_v_min_fen": 0.0,
                    "risk_penalty_fen": 0.0,
                    "o_base_fen": 0.0,
                    "v_miss_fen": 0.0,
                    "w_wait_fen": 0.0,
                    "raw_bid_fen": 0,
                }
                continue

            pkg_exp = min(cons_end, t_avail + h_s)
            lots_with = existing_lots + [(pkg_exp, obs.package_units)]
            gains: list[tuple[float, float]] = []
            imm_gains: list[tuple[float, float]] = []
            for cost, prob in scenarios:
                v_with = _simulate_capacity_value(lots_with, future_tasks, cost)
                g_s = float(max(0, v_with - base_val_by_s[cost]))
                gains.append((prob, g_s))

                v_with_imm = _simulate_capacity_value(lots_with, imminent_tasks, cost)
                g_imm = float(max(0, v_with_imm - base_imm_by_s[cost]))
                imm_gains.append((prob, g_imm))

            e_dv = sum(p * g for p, g in gains)
            dv_min = min((g for p, g in gains if p > 0.0), default=0.0)
            risk_pen = risk_lambda * max(0.0, e_dv - dv_min)
            net_surplus = max(0.0, e_dv - risk_pen - float(obs.buyer_friction_fen))

            # Wait option value W_wait(h) = max(0, O_base(h) - V_miss(Δt, h)) >= 0 (strictly non-negative, zero double-counting!)
            v_miss = sum(p * g for p, g in imm_gains)
            if net_surplus <= 0.0 or rem_trade_s <= wait_step_s:
                o_base = 0.0
                comp_ask_cnt = 0
            else:
                comp_asks = [a for a in public_asks if (a.quota_expires_at_s - (obs.now_s + 600)) >= h_s]
                comp_ask_cnt = len(comp_asks)
                ratio = min(wait_max_ratio, (wait_base_ratio + wait_supply_bonus * min(2, comp_ask_cnt)) * rem_trade_frac)
                # If an ask is already strictly cheaper than net_surplus, waiting gives less extra room to improve
                if comp_asks:
                    cheapest_ask = min(a.ask_price_fen for a in comp_asks)
                    if cheapest_ask < net_surplus:
                        ratio *= 0.65
                o_base = net_surplus * max(0.0, ratio)

            w_wait = max(0.0, o_base - v_miss)
            raw_bid = int(math.floor(e_dv - risk_pen - float(obs.buyer_friction_fen) - w_wait))
            diag_by_h[str(h_s)] = {
                "e_delta_v_fen": round(e_dv, 2),
                "delta_v_min_fen": round(dv_min, 2),
                "risk_penalty_fen": round(risk_pen, 2),
                "o_base_fen": round(o_base, 2),
                "v_miss_fen": round(v_miss, 2),
                "w_wait_fen": round(w_wait, 2),
                "compatible_asks_count": comp_ask_cnt,
                "raw_bid_fen": raw_bid,
            }
            if raw_bid > 0:
                raw_pairs.append((h_s, raw_bid))

        mono_pairs = _suffix_min_monotonic(raw_pairs)
        tiers = _merge_and_clean_tiers(mono_pairs, max_cap_fen=budget_cap)

        # Post-filter H-shift & budget re-check (Section 3.1.4): if dropping <=0 tiers raised H, re-verify window & cap!
        h_final = tiers[0]["min_remaining_s"] if tiers else None
        h_shift_rejected = False
        if tiers and h_final is not None:
            rem_cons_s = cons_end - obs.now_s
            if rem_cons_s < h_final and not self.overrides.get("ignore_window_end", False):
                tiers = []
                h_shift_rejected = True
            elif tiers[-1]["limit_fen"] > budget_cap:
                tiers = _merge_and_clean_tiers([(t["min_remaining_s"], t["limit_fen"]) for t in tiers], max_cap_fen=budget_cap)
                h_final = tiers[0]["min_remaining_s"] if tiers else None

        pred = {
            "demand_mode": dem["mode"],
            "prior_rate_per_hour": dem["prior_rate_per_hour"],
            "long_rate_per_hour": dem["long_rate_per_hour"],
            "short_rate_per_hour": dem["short_rate_per_hour"],
            "near_rate_per_hour": dem["near_rate_per_hour"],
            "far_rate_per_hour": dem["far_rate_per_hour"],
            "est_task_value_fen": dem["est_task_value_fen"],
            "realized_total": dem["realized_total"],
            "realized_missed": dem["realized_missed"],
            "realized_short_window": dem["realized_short_window"],
            "notified_tasks_count": len(dem["notified_tasks_used"]),
            "expected_future_tasks": len(future_tasks),
            "imminent_wait_tasks": len(imminent_tasks),
            "expected_delivery_wait_s": tau_deliv,
            "scenario_probs": {str(c): round(p, 4) for c, p in scenarios},
            "risk_lambda": risk_lambda,
            "h_final_s": h_final,
            "h_shift_rejected": h_shift_rejected,
            "by_horizon": diag_by_h,
        }
        return tiers, pred


class SellerDynamicBookStrategy(BaseStrategy):
    """S4: Compares V_keep (hold/cancel), V_take (immediate hit at exact-E resting bid), and V_wait(p) (patient ask).

    Ablation: use_orderbook=False -> S4_NOBOOK (disables all real-time orderbook & indirect book features).
    Fill probability model is explicitly heuristic (fill_prob_model='heuristic_exponential_gap_v1').
    """

    name = "S4_DYNAMIC"

    def __init__(self, *, use_orderbook: bool = True, overrides: dict[str, Any] | None = None) -> None:
        super().__init__(overrides=overrides)
        self._use_orderbook = bool(use_orderbook)
        self.name = "S4_DYNAMIC" if self._use_orderbook else "S4_NOBOOK"

    def _predict_self_use_values(
        self,
        obs: Observation,
        lot_expiry_s: int,
        cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """Compute V_keep, reserve hard floor C, V_block (missed during wait), and V_rem (residual after wait)."""
        alpha = float(cfg["ewma_alpha"])
        risk_buf = float(cfg["risk_buffer_ratio"])
        min_floor = int(cfg["min_floor_fen"])
        wait_h_s = int(cfg["wait_horizon_seconds"])

        est_rate = _compute_ewma_rate_per_hour(obs, alpha)
        est_val_fen = _estimate_task_value_fen(obs)
        horizon_end = min(lot_expiry_s, obs.effective_consumption_end_s)
        wait_end = min(horizon_end, obs.effective_trade_end_s, obs.now_s + wait_h_s)

        future_all = _build_expected_future_tasks(
            obs,
            start_s=obs.now_s,
            horizon_end_s=horizon_end,
            est_rate_per_hour=est_rate,
            est_val_fen=est_val_fen,
        )
        future_during_wait = [t for t in future_all if t[0] < wait_end]
        future_after_wait = [t for t in future_all if t[0] >= wait_end]

        if obs.contract_type == "WEEKLY":
            scenarios = _estimate_weekly_scenario_probs(obs, [1.0, 2.0, 1.0])
            exp_keep = sum(p * _simulate_capacity_value([(lot_expiry_s, obs.package_units)], future_all, c) for c, p in scenarios)
            exp_rem = sum(p * _simulate_capacity_value([(lot_expiry_s, obs.package_units)], future_after_wait, c) for c, p in scenarios)
            exp_block = sum(p * _simulate_capacity_value([(lot_expiry_s, obs.package_units)], future_during_wait, c) for c, p in scenarios)
            high_tasks = _build_expected_future_tasks(
                obs,
                start_s=obs.now_s,
                horizon_end_s=horizon_end,
                est_rate_per_hour=est_rate * 1.35,
                est_val_fen=est_val_fen,
            )
            high_v = _simulate_capacity_value([(lot_expiry_s, obs.package_units)], high_tasks, 100)
        else:
            exp_keep = float(_simulate_capacity_value([(lot_expiry_s, obs.package_units)], future_all, 500))
            exp_rem = float(_simulate_capacity_value([(lot_expiry_s, obs.package_units)], future_after_wait, 500))
            exp_block = float(_simulate_capacity_value([(lot_expiry_s, obs.package_units)], future_during_wait, 500))
            high_v = int(math.ceil(exp_keep * (1.0 + risk_buf)))

        v_keep = int(round(exp_keep))
        v_rem = min(v_keep, int(round(exp_rem)))
        v_block = max(0, int(round(exp_block)))
        floor_c = max(min_floor, int(math.ceil(v_keep + risk_buf * max(0, high_v - v_keep))))
        return {
            "est_rate_per_hour": round(est_rate, 3),
            "expected_own_tasks": len(future_all),
            "expected_wait_window_tasks": len(future_during_wait),
            "v_keep_fen": v_keep,
            "v_rem_fen": v_rem,
            "v_block_fen": v_block,
            "high_v_fen": high_v,
            "reserve_floor_c_fen": floor_c,
        }

    def _comparable_ref_price(self, obs: Observation, approx_r_s: int, cfg: dict[str, Any]) -> tuple[int, str, int]:
        tol = int(cfg["comparable_r_tolerance_s"])
        comps = [
            tr.price_fen
            for tr in obs.public_settled_trades
            if abs(tr.effective_remaining_s - approx_r_s) <= tol
        ]
        if comps:
            comps.sort()
            mid = len(comps) // 2
            med = comps[mid] if len(comps) % 2 == 1 else (comps[mid - 1] + comps[mid]) // 2
            return int(med), "comparable_settled_median", len(comps)
        return _seller_anchor_price(obs), "frozen_prior_anchor", 0

    def _heuristic_fill_prob(
        self,
        *,
        price_fen: int,
        p_eff_ref: float,
        rem_sell_s: int,
        wait_h_s: int,
        comp_bid_depth: int,
        lower_competing_asks: int,
        cfg: dict[str, Any],
    ) -> float:
        """Explicitly heuristic short-horizon fill probability (NOT calibrated to real market data)."""
        q0 = float(cfg["fill_prob_prior_base"])
        eta = float(cfg["fill_prob_price_elasticity"])
        depth_step = float(cfg["fill_prob_depth_bonus_per_bid"])
        depth_cap = float(cfg["fill_prob_depth_bonus_cap"])
        t_min = float(cfg["fill_prob_time_min_factor"])

        if rem_sell_s <= 600:
            return 0.02
        time_factor = min(1.0, max(t_min, float(rem_sell_s) / float(max(600, wait_h_s * 2))))
        if rem_sell_s < 1800:
            time_factor = min(time_factor, float(rem_sell_s) / 3600.0)

        depth_bonus = min(depth_cap, depth_step * float(comp_bid_depth)) if self._use_orderbook else 0.0
        comp_pen = (0.15 * float(min(3, lower_competing_asks))) if self._use_orderbook else 0.0
        rel_gap = max(0.0, (float(price_fen) - p_eff_ref) / max(100.0, p_eff_ref))
        raw_q = max(0.02, q0 + depth_bonus - comp_pen) * math.exp(-eta * rel_gap) * time_factor
        return max(0.02, min(0.95, raw_q))

    def _evaluate_candidates(
        self,
        *,
        obs: Observation,
        e_s: int,
        lot_start_s: int,
        self_use: dict[str, Any],
        cfg: dict[str, Any],
        current_ask_fen: int | None = None,
    ) -> dict[str, Any]:
        floor_c = int(self_use["reserve_floor_c_fen"])
        v_keep = int(self_use["v_keep_fen"])
        v_rem = int(self_use["v_rem_fen"])
        ls_s = min(e_s, obs.effective_trade_end_s)
        rem_sell_s = max(0, ls_s - obs.now_s)
        approx_r = max(0, e_s - (obs.now_s + 600))
        wait_h_s = int(cfg["wait_horizon_seconds"])

        ref_hist, ref_src, comp_cnt = self._comparable_ref_price(obs, approx_r, cfg)
        anchor = _seller_anchor_price(obs)
        # Scale fallback reference by ABSOLUTE remaining usable term (not fraction of 3h!), so a 3h lot is never priced like a 9h lot!
        full_term_ref_s = 28800.0 if obs.contract_type == "WEEKLY" else 21600.0
        abs_term_ratio = max(0.0, min(1.0, float(approx_r) / full_term_ref_s))
        if ref_src == "comparable_settled_median":
            # Comparable trades already match approx_r within tolerance; apply only light expiry decay
            rem_ratio = max(0.0, min(1.0, float(e_s - obs.now_s) / float(max(1, e_s - lot_start_s))))
            time_decayed_ref = int(round(ref_hist * (0.85 + 0.15 * rem_ratio)))
        else:
            # Frozen prior fallback: concave term-value schedule (2h ~ 0.65x, 4h ~ 0.85x, 8h ~ 1.00x)
            term_factor = 0.35 + 0.65 * math.sqrt(abs_term_ratio)
            time_decayed_ref = int(round(anchor * term_factor))
        md_bps = parse_discount_bps(cfg.get("markdown_discount_ratio", 0.70))
        disc_anchor = apply_discount_fen(anchor, md_bps)

        if self._use_orderbook:
            bids_at_e = [b for b in obs.public_bids_by_expiry.get(e_s, ()) if not b.is_own and b.effective_bid_fen > 0]
            best_bid = int(bids_at_e[0].effective_bid_fen) if bids_at_e else 0
            comp_bid_depth = len(bids_at_e)
            tol = int(cfg["comparable_r_tolerance_s"])
            competing_asks = [
                a for a in obs.public_asks
                if not a.is_own and abs(a.quota_expires_at_s - e_s) <= tol
            ]
            best_comp_ask = min((int(a.ask_price_fen) for a in competing_asks), default=0)
            p_eff_ref = (
                max(float(best_bid), 0.35 * float(best_bid) + 0.65 * float(time_decayed_ref))
                if best_bid > 0
                else float(time_decayed_ref)
            )
        else:
            # Strict S4_NOBOOK: ZERO real-time orderbook features or indirect book derivatives!
            bids_at_e = []
            best_bid = 0
            comp_bid_depth = 0
            competing_asks = []
            best_comp_ask = 0
            p_eff_ref = float(time_decayed_ref)

        # Continuation value if resting ask does not fill within wait_horizon_s:
        #   - Scaled by ABSOLUTE remaining sellable time after wait (against full_term_ref_s), with steep cliff below 2h!
        #   - Self-use tasks during [now, now+wait_horizon_s) are ALREADY blocked (OPEN_SELL_BLOCKED) and excluded from v_rem!
        #   - Uses only non-book fallback reference so S4_NOBOOK stays strictly book-free.
        rem_after_wait_s = max(0, rem_sell_s - wait_h_s)
        if rem_after_wait_s < 1800:
            cont_time_weight = 0.0
        elif rem_after_wait_s < 7200:
            cont_time_weight = 0.25 * (float(rem_after_wait_s) / 7200.0)
        else:
            cont_time_weight = min(0.75, float(rem_after_wait_s) / full_term_ref_s)
        cont_sale_value = cont_time_weight * float(min(time_decayed_ref, disc_anchor))
        v_cont = max(float(v_rem), cont_sale_value)

        # V_take: immediate execution against resting bid >= C (maker pricing -> fills at best_bid!)
        can_take = bool(self._use_orderbook and best_bid >= floor_c and best_bid > 0)
        u_take = float(best_bid) if can_take else None

        # Candidate resting prices (all >= C, and strictly > best_bid so they represent true resting asks)
        cand_set: set[int] = {
            floor_c,
            max(floor_c, anchor),
            max(floor_c, ref_hist),
            max(floor_c, time_decayed_ref),
            max(floor_c, disc_anchor),
            max(floor_c, (floor_c + max(floor_c, time_decayed_ref)) // 2),
        }
        if current_ask_fen is not None and current_ask_fen >= floor_c:
            cand_set.add(int(current_ask_fen))
        if self._use_orderbook and best_bid > 0:
            for bump in (1, 50, 150, 300):
                p_b = max(floor_c, best_bid + bump)
                cand_set.add(p_b)
        if self._use_orderbook and best_comp_ask > floor_c:
            cand_set.add(max(floor_c, best_comp_ask - 1))
            cand_set.add(best_comp_ask)

        resting_cands = sorted(p for p in cand_set if p >= floor_c and (not can_take or p > best_bid))
        eval_rows: list[dict[str, Any]] = []
        best_wait_p: int | None = None
        best_wait_u = -1e18
        current_wait_u: float | None = None

        for p in resting_cands:
            lower_asks = sum(1 for a in competing_asks if int(a.ask_price_fen) < p) if self._use_orderbook else 0
            q_p = self._heuristic_fill_prob(
                price_fen=p,
                p_eff_ref=p_eff_ref,
                rem_sell_s=rem_sell_s,
                wait_h_s=wait_h_s,
                comp_bid_depth=comp_bid_depth,
                lower_competing_asks=lower_asks,
                cfg=cfg,
            )
            u_p = q_p * float(p) + (1.0 - q_p) * v_cont
            eval_rows.append({"price_fen": p, "fill_prob": round(q_p, 4), "u_wait_fen": round(u_p, 2)})
            if current_ask_fen is not None and p == int(current_ask_fen):
                current_wait_u = u_p
            if u_p > best_wait_u or (abs(u_p - best_wait_u) < 1e-9 and (best_wait_p is None or p < best_wait_p)):
                best_wait_u = u_p
                best_wait_p = p

        return {
            "use_orderbook": self._use_orderbook,
            "fill_prob_model": "heuristic_exponential_gap_v1",
            "public_best_bid_at_e_fen": best_bid,
            "compatible_bid_depth": comp_bid_depth,
            "best_competing_ask_fen": best_comp_ask if best_comp_ask > 0 else None,
            "ref_price_fen": ref_hist,
            "ref_source": ref_src,
            "comparable_trades_count": comp_cnt,
            "time_decayed_ref_fen": time_decayed_ref,
            "p_eff_ref_fen": round(p_eff_ref, 2),
            "v_cont_fen": round(v_cont, 2),
            "u_keep_fen": float(v_keep),
            "u_take_fen": u_take,
            "can_take": can_take,
            "best_wait_price_fen": best_wait_p,
            "best_wait_u_fen": round(best_wait_u, 2) if best_wait_p is not None else None,
            "current_wait_u_fen": round(current_wait_u, 2) if current_wait_u is not None else None,
            "candidates": eval_rows,
        }

    def _build_sell_payload(self, *, lot_id: str, ask_price: int, e_s: int, ls_s: int, floor_c: int, now_s: int, cfg: dict[str, Any], is_take: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "lot_id": lot_id,
            "ask_price_fen": int(ask_price),
            "listing_expires_at_s": int(ls_s),
        }
        if not is_take:
            lead_s = int(cfg.get("markdown_lead_seconds", 9000))
            disc_bps = parse_discount_bps(cfg.get("markdown_discount_ratio", 0.70))
            md_price = max(int(floor_c), apply_discount_fen(int(ask_price), disc_bps))
            trigger_t = e_s - lead_s
            if now_s < trigger_t < ls_s <= e_s and floor_c <= md_price < ask_price:
                payload["auto_markdown_lead_s"] = lead_s
                payload["auto_markdown_price_fen"] = md_price
        return payload

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        if obs.pending_settlements:
            return [Intent("NOOP", reason="已有在途待交割单")], {"reason": "PENDING_SETTLEMENT"}
        if obs.now_s >= obs.effective_trade_end_s:
            return [Intent("NOOP", reason="交易窗口已收盘")], {"reason": "TRADING_CLOSED"}

        cfg = _get_s4_cfg(obs)
        max_cancels = int(self.overrides.get("max_cancels", cfg.get("max_cancels", 3)))
        cooldown = int(obs.strategy_params.get("cooldown_seconds", 900))
        min_delta = int(obs.strategy_params.get("min_reprice_delta_fen", 50))
        take_margin = float(cfg.get("take_margin_fen", 0))
        imm_win = int(cfg.get("imminent_task_window_seconds", 1800))

        # Branch A: Seller already has an OPEN sell order
        if obs.open_sell_orders:
            ask = obs.open_sell_orders[0]
            e_s = int(ask["quota_expires_at_s"])
            cur_ask = int(ask["ask_price_fen"])
            ls_s = min(e_s, obs.effective_trade_end_s)
            lot_start_s = obs.effective_entry_time_s if obs.market_mode == "DYNAMIC" else obs.start_time_s

            self_use = self._predict_self_use_values(obs, e_s, cfg)
            floor_c = int(self_use["reserve_floor_c_fen"])
            u_keep = float(self_use["v_keep_fen"])
            ev = self._evaluate_candidates(
                obs=obs,
                e_s=e_s,
                lot_start_s=lot_start_s,
                self_use=self_use,
                cfg=cfg,
                current_ask_fen=cur_ask,
            )
            pred = {**self_use, **ev, "current_ask_fen": cur_ask}

            u_take = ev["u_take_fen"]
            best_wait_p = ev["best_wait_price_fen"]
            best_wait_u = ev["best_wait_u_fen"]
            cur_wait_u = ev["current_wait_u_fen"] if ev["current_wait_u_fen"] is not None else -1e18
            imminent_own_task = any(0 <= (nt.use_at - obs.now_s) <= imm_win for nt in obs.notified_tasks)

            can_cancel = self._cancel_count < max_cancels
            can_reprice = can_cancel and ((obs.now_s - self._last_action_s) >= cooldown) and (ls_s > obs.now_s)

            # 1. Cancel to KEEP if floor breaches current ask, or imminent own task & keep beats waiting/taking
            best_market_u = max(
                [x for x in (u_take, best_wait_u, cur_wait_u) if x is not None],
                default=-1e18,
            )
            if can_cancel and (floor_c > cur_ask or (imminent_own_task and u_keep >= best_market_u) or (u_keep > best_market_u + min_delta)):
                self._cancel_count += 1
                self._last_action_s = obs.now_s
                pred["chosen_action"] = "CANCEL_KEEP"
                return [
                    Intent("CANCEL_SELL", {"order_id": ask["order_id"]}, reason=f"{self.name} 自持效用 ¥{u_keep / 100:.2f} 占优，撤单保留自用")
                ], {"prediction": pred}

            # 2. Actively TAKE resting bid >= C if U_take beats keeping and waiting (respecting cooldown & cancel budget!)
            if (
                can_reprice
                and u_take is not None
                and u_take >= u_keep
                and u_take >= (cur_wait_u + take_margin)
                and (best_wait_u is None or u_take >= (best_wait_u + take_margin))
            ):
                best_bid = int(ev["public_best_bid_at_e_fen"])
                self._cancel_count += 1
                self._last_action_s = obs.now_s
                pred["chosen_action"] = "REPRICE_TAKE"
                return [
                    Intent("CANCEL_SELL", {"order_id": ask["order_id"]}, reason=f"{self.name} 撤旧挂单以主动触达在簿买价 ¥{best_bid / 100:.2f}"),
                    Intent(
                        "PLACE_SELL",
                        self._build_sell_payload(
                            lot_id=ask["lot_id"],
                            ask_price=best_bid,
                            e_s=e_s,
                            ls_s=ls_s,
                            floor_c=floor_c,
                            now_s=obs.now_s,
                            cfg=cfg,
                            is_take=True,
                        ),
                        reason=f"{self.name} 主动触达在簿买价 ¥{best_bid / 100:.2f}（底价 C=¥{floor_c / 100:.2f}）",
                    ),
                ], {"prediction": pred}

            # 3. Reprice resting ask ONLY if new price materially improves U_wait and beats min_reprice_delta
            if (
                can_reprice
                and best_wait_p is not None
                and best_wait_u is not None
                and best_wait_p != cur_ask
                and abs(best_wait_p - cur_ask) >= min_delta
                and best_wait_u > (cur_wait_u + float(min_delta))
            ):
                self._cancel_count += 1
                self._last_action_s = obs.now_s
                pred["chosen_action"] = "REPRICE_WAIT"
                return [
                    Intent("CANCEL_SELL", {"order_id": ask["order_id"]}, reason=f"{self.name} 重估挂单撤旧换新"),
                    Intent(
                        "PLACE_SELL",
                        self._build_sell_payload(
                            lot_id=ask["lot_id"],
                            ask_price=best_wait_p,
                            e_s=e_s,
                            ls_s=ls_s,
                            floor_c=floor_c,
                            now_s=obs.now_s,
                            cfg=cfg,
                            is_take=False,
                        ),
                        reason=f"{self.name} 调整挂牌至 ¥{best_wait_p / 100:.2f}（U_wait=¥{best_wait_u / 100:.2f}）",
                    ),
                ], {"prediction": pred}

            pred["chosen_action"] = "KEEP_WAITING"
            return [Intent("NOOP", reason=f"{self.name} 维持现有挂牌 ¥{cur_ask / 100:.2f}（保护排队优先权）")], {"prediction": pred}

        # Branch B: No open sell order -> choose between HOLD, TAKE, or POST_WAIT
        lot, reason = _find_eligible_seller_lot(obs)
        if lot is None:
            return [Intent("NOOP", reason=reason)], {"reason": reason}

        e_s = lot.quota_expires_at_s
        ls_s = min(e_s, obs.effective_trade_end_s)
        if ls_s <= obs.now_s:
            return [Intent("NOOP", reason="批次已到期或交易已收盘")], {"reason": "EXPIRED"}

        lot_start_s = lot.available_at_s if (obs.market_mode == "DYNAMIC" and lot.available_at_s > 0) else obs.start_time_s
        self_use = self._predict_self_use_values(obs, e_s, cfg)
        floor_c = int(self_use["reserve_floor_c_fen"])
        u_keep = float(self_use["v_keep_fen"])
        ev = self._evaluate_candidates(
            obs=obs,
            e_s=e_s,
            lot_start_s=lot_start_s,
            self_use=self_use,
            cfg=cfg,
            current_ask_fen=None,
        )
        pred = {**self_use, **ev}

        u_take = ev["u_take_fen"]
        best_wait_p = ev["best_wait_price_fen"]
        best_wait_u = ev["best_wait_u_fen"]
        imminent_own_task = any(0 <= (nt.use_at - obs.now_s) <= imm_win for nt in obs.notified_tasks)

        # Pick highest-utility feasible action among KEEP, TAKE, and POST_WAIT
        best_action = "HOLD_KEEP"
        best_u = u_keep
        if not imminent_own_task:
            if u_take is not None and u_take > best_u:
                best_action = "TAKE_BID"
                best_u = u_take
            if best_wait_p is not None and best_wait_u is not None and best_wait_u > best_u + (take_margin if best_action == "TAKE_BID" else 0.0):
                best_action = "POST_WAIT"
                best_u = best_wait_u
        elif u_take is not None and u_take > u_keep + min_delta:
            # Even with an imminent task, an immediate bid strictly exceeding full V_keep + margin is strictly better than keeping!
            best_action = "TAKE_BID"
            best_u = u_take

        pred["chosen_action"] = best_action
        pred["chosen_utility_fen"] = round(best_u, 2)

        if best_action == "HOLD_KEEP":
            return [
                Intent("NOOP", reason=f"{self.name} 自持效用 ¥{u_keep / 100:.2f} 占优或任务临近，保留自用")
            ], {"prediction": pred}

        if best_action == "TAKE_BID":
            best_bid = int(ev["public_best_bid_at_e_fen"])
            self._last_action_s = obs.now_s
            return [
                Intent(
                    "PLACE_SELL",
                    self._build_sell_payload(
                        lot_id=lot.lot_id,
                        ask_price=best_bid,
                        e_s=e_s,
                        ls_s=ls_s,
                        floor_c=floor_c,
                        now_s=obs.now_s,
                        cfg=cfg,
                        is_take=True,
                    ),
                    reason=f"{self.name} 主动触达在簿买价 ¥{best_bid / 100:.2f}（U_take≥U_wait/U_keep，底价 C=¥{floor_c / 100:.2f}）",
                )
            ], {"prediction": pred}

        assert best_wait_p is not None
        self._last_action_s = obs.now_s
        return [
            Intent(
                "PLACE_SELL",
                self._build_sell_payload(
                    lot_id=lot.lot_id,
                    ask_price=best_wait_p,
                    e_s=e_s,
                    ls_s=ls_s,
                    floor_c=floor_c,
                    now_s=obs.now_s,
                    cfg=cfg,
                    is_take=False,
                ),
                reason=f"{self.name} 耐心挂牌 ¥{best_wait_p / 100:.2f}（U_wait=¥{best_u / 100:.2f}，底价 C=¥{floor_c / 100:.2f}）",
            )
        ], {"prediction": pred}


STRATEGY_REGISTRY: dict[str, Any] = {
    "B0": BuyerPassStrategy,
    "B0_PASS": BuyerPassStrategy,
    "B1": BuyerFlatStrategy,
    "B1_FLAT": BuyerFlatStrategy,
    "B1_4H": BuyerFlat4hStrategy,
    "B2": BuyerTermStrategy,
    "B2_TERM": BuyerTermStrategy,
    "B3": BuyerAdaptiveStrategy,
    "B3_ADAPTIVE": BuyerAdaptiveStrategy,
    "B3_L0": lambda overrides=None: BuyerAdaptiveStrategy(risk_lambda=0.0, overrides=overrides),
    "B3_ADAPTIVE_L0": lambda overrides=None: BuyerAdaptiveStrategy(risk_lambda=0.0, overrides=overrides),
    "B3_SHORT": BuyerAdaptiveShortGridStrategy,
    "B4": BuyerDynamicTaskStrategy,
    "B4_DYNAMIC": BuyerDynamicTaskStrategy,
    "B4_STATIC": lambda overrides=None: BuyerDynamicTaskStrategy(static_demand=True, short_grid=True, overrides=overrides),
    "B4_PRIOR_ONLY": lambda overrides=None: BuyerDynamicTaskStrategy(prior_only=True, short_grid=True, overrides=overrides),
    "B4_UNIFORM_START": lambda overrides=None: BuyerDynamicTaskStrategy(uniform_start=True, short_grid=True, overrides=overrides),
    "B4_HOLD_RATE": lambda overrides=None: BuyerDynamicTaskStrategy(hold_rate=True, short_grid=True, overrides=overrides),
    "B4_NO_WAIT": lambda overrides=None: BuyerDynamicTaskStrategy(no_wait=True, short_grid=True, overrides=overrides),
    "B4_1H": lambda overrides=None: BuyerDynamicTaskStrategy(grid_1h=True, short_grid=True, overrides=overrides),
    "B4_2H": lambda overrides=None: BuyerDynamicTaskStrategy(static_demand=False, short_grid=False, overrides=overrides),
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
    "S4": SellerDynamicBookStrategy,
    "S4_DYNAMIC": SellerDynamicBookStrategy,
    "S4_NOBOOK": lambda overrides=None: SellerDynamicBookStrategy(use_orderbook=False, overrides=overrides),
}


BUYER_STRATEGIES: tuple[str, ...] = (
    "B0", "B1", "B1_4H", "B2", "B3", "B3_L0", "B3_SHORT",
    "B4", "B4_STATIC", "B4_PRIOR_ONLY", "B4_UNIFORM_START", "B4_HOLD_RATE", "B4_NO_WAIT", "B4_1H", "B4_2H",
)
SELLER_STRATEGIES: tuple[str, ...] = ("S0", "S1", "S2", "S2_D60", "S3", "S4", "S4_NOBOOK")


def build_strategy(code: str, *, overrides: dict[str, Any] | None = None) -> BaseStrategy:
    key = code.strip().upper()
    if key not in STRATEGY_REGISTRY:
        raise ValueError(f"Unknown strategy code: {code}")
    factory = STRATEGY_REGISTRY[key]
    return factory(overrides=overrides)
