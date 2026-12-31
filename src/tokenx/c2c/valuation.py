"""Independent, extensible quota valuation module backed by the C++20 kernel."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from tokenx.c2c import _tokenx_c2c_core as core
from tokenx.c2c.errors import ValidationError

MAX_DELIVERY_WAIT_SECONDS = 600  # 10 minutes

DEFAULT_WEEKLY_PARAMS: dict[str, Any] = {
    "tasks_per_hour": 5.0,
    "value_per_task_fen": 100,  # 1.00 CNY
    "fixed_cost_fen": 100,  # 1.00 CNY
    "scenarios": [
        {"name": "low", "label": "低消耗情景", "cost_bp": 50, "prob_bps": 2500},
        {"name": "normal", "label": "常规情景", "cost_bp": 100, "prob_bps": 5000},
        {"name": "high", "label": "高消耗情景", "cost_bp": 200, "prob_bps": 2500},
    ],
}

DEFAULT_FIXED_PARAMS: dict[str, Any] = {
    "value_per_1000_points_fen": 300,  # 3.00 CNY / 1000 pts
    "max_points_per_hour": 1000,
    "fixed_cost_fen": 100,  # 1.00 CNY
}

SCENARIO_LABELS_ZH = {
    "low": "低消耗情景",
    "normal": "常规情景",
    "high": "高消耗情景",
    "deterministic": "确定点数消耗",
}


def format_fen_cny(fen: int) -> str:
    return f"{fen / 100:.2f}"


def format_quota_units(contract_type: str, units: int | float) -> str:
    if contract_type == "WEEKLY":
        return f"{units / 100:.2f} pp"
    if isinstance(units, float) and not units.is_integer():
        return f"{units:,.1f} 点"
    return f"{int(round(units)):,} 点"


def format_unit_price(contract_type: str, ask_price_fen: int, quantity_units: int) -> dict[str, Any]:
    if quantity_units <= 0:
        return {"value_cny": 0.0, "display": "-"}
    if contract_type == "WEEKLY":
        # Price per 1 pp (100 bp)
        per_pp_cny = (ask_price_fen / 100.0) / (quantity_units / 100.0)
        return {"value_cny": round(per_pp_cny, 4), "display": f"¥{per_pp_cny:.2f} / pp"}
    # FIXED: Price per 1000 points
    per_1k_cny = (ask_price_fen / 100.0) / (quantity_units / 1000.0)
    return {"value_cny": round(per_1k_cny, 4), "display": f"¥{per_1k_cny:.2f} / 千点"}


@dataclass(frozen=True)
class ValuationInput:
    contract_type: str
    available_units: int
    available_minutes: int
    ask_price_fen: int
    token_equiv_per_unit: int = 0
    params: dict[str, Any] = field(default_factory=dict)
    include_curve: bool = False
    curve_max_minutes: int | None = None
    curve_step_minutes: int = 15


ValuationStrategy = Callable[[ValuationInput], dict[str, Any]]
_VALUATION_STRATEGIES: dict[str, ValuationStrategy] = {}


def register_valuation_strategy(contract_type: str, strategy: ValuationStrategy) -> None:
    """Extension hook for registering custom or future pricing models."""
    _VALUATION_STRATEGIES[contract_type.upper()] = strategy


def _normalize_weekly_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    merged = {
        "tasks_per_hour": DEFAULT_WEEKLY_PARAMS["tasks_per_hour"],
        "value_per_task_fen": DEFAULT_WEEKLY_PARAMS["value_per_task_fen"],
        "fixed_cost_fen": DEFAULT_WEEKLY_PARAMS["fixed_cost_fen"],
        "scenarios": [dict(s) for s in DEFAULT_WEEKLY_PARAMS["scenarios"]],
    }
    if not raw:
        return merged

    if "tasks_per_hour" in raw and raw["tasks_per_hour"] is not None:
        merged["tasks_per_hour"] = float(raw["tasks_per_hour"])
    if "value_per_task_fen" in raw and raw["value_per_task_fen"] is not None:
        merged["value_per_task_fen"] = int(raw["value_per_task_fen"])
    elif "value_per_task_cny" in raw and raw["value_per_task_cny"] is not None:
        merged["value_per_task_fen"] = int(round(float(raw["value_per_task_cny"]) * 100))
    if "fixed_cost_fen" in raw and raw["fixed_cost_fen"] is not None:
        merged["fixed_cost_fen"] = int(raw["fixed_cost_fen"])
    elif "fixed_cost_cny" in raw and raw["fixed_cost_cny"] is not None:
        merged["fixed_cost_fen"] = int(round(float(raw["fixed_cost_cny"]) * 100))

    if "scenarios" in raw and raw["scenarios"] is not None:
        cleaned = []
        for idx, sc in enumerate(raw["scenarios"]):
            name = str(sc.get("name") or f"s{idx + 1}")
            cost_bp = int(sc["cost_bp"])
            if "prob_bps" in sc and sc["prob_bps"] is not None:
                prob_bps = int(sc["prob_bps"])
            elif "prob_pct" in sc and sc["prob_pct"] is not None:
                prob_bps = int(round(float(sc["prob_pct"]) * 100))
            else:
                raise ValidationError("INVALID_VALUATION_PARAMS", "每个消耗情景必须提供概率")
            cleaned.append(
                {
                    "name": name,
                    "label": str(sc.get("label") or SCENARIO_LABELS_ZH.get(name, name)),
                    "cost_bp": cost_bp,
                    "prob_bps": prob_bps,
                }
            )
        merged["scenarios"] = cleaned

    if merged["tasks_per_hour"] < 0 or merged["value_per_task_fen"] < 0 or merged["fixed_cost_fen"] < 0:
        raise ValidationError("INVALID_VALUATION_PARAMS", "估值参数不能为负数")
    if not merged["scenarios"]:
        raise ValidationError("INVALID_VALUATION_PARAMS", "至少需要配置一个消耗情景")
    total_prob = sum(s["prob_bps"] for s in merged["scenarios"])
    if total_prob <= 0:
        raise ValidationError("INVALID_VALUATION_PARAMS", "情景概率之和必须大于 0")
    for s in merged["scenarios"]:
        if s["cost_bp"] <= 0 or s["prob_bps"] < 0:
            raise ValidationError("INVALID_VALUATION_PARAMS", "单组消耗必须大于 0 且概率不能为负")
    return merged


def _normalize_fixed_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(DEFAULT_FIXED_PARAMS)
    if not raw:
        return merged

    if "value_per_1000_points_fen" in raw and raw["value_per_1000_points_fen"] is not None:
        merged["value_per_1000_points_fen"] = int(raw["value_per_1000_points_fen"])
    elif "value_per_1000_points_cny" in raw and raw["value_per_1000_points_cny"] is not None:
        merged["value_per_1000_points_fen"] = int(round(float(raw["value_per_1000_points_cny"]) * 100))
    if "max_points_per_hour" in raw and raw["max_points_per_hour"] is not None:
        merged["max_points_per_hour"] = int(raw["max_points_per_hour"])
    if "fixed_cost_fen" in raw and raw["fixed_cost_fen"] is not None:
        merged["fixed_cost_fen"] = int(raw["fixed_cost_fen"])
    elif "fixed_cost_cny" in raw and raw["fixed_cost_cny"] is not None:
        merged["fixed_cost_fen"] = int(round(float(raw["fixed_cost_cny"]) * 100))

    if (
        merged["value_per_1000_points_fen"] < 0
        or merged["max_points_per_hour"] < 0
        or merged["fixed_cost_fen"] < 0
    ):
        raise ValidationError("INVALID_VALUATION_PARAMS", "FIXED 估值参数不能为负数")
    return merged


def _enrich_result(
    raw_res: dict[str, Any],
    contract_type: str,
    params_used: dict[str, Any],
    token_equiv_per_unit: int,
    curve: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    scenarios = []
    for sc in raw_res["scenarios"]:
        scenarios.append(
            {
                **sc,
                "label": SCENARIO_LABELS_ZH.get(sc["name"], sc["name"]),
                "prob_pct": round(sc["prob_bps"] / 100.0, 2),
                "gross_value_cny": format_fen_cny(sc["gross_value_fen"]),
                "usable_display": format_quota_units(contract_type, sc["usable_units"]),
            }
        )

    out: dict[str, Any] = {
        **raw_res,
        "advisory_only": True,
        "advisory_notice": "估值结果仅用于买方定价决策参考，不改变实际交割数量。",
        "gross_expected_value_cny": format_fen_cny(raw_res["gross_expected_value_fen"]),
        "max_bid_cny": format_fen_cny(raw_res["max_bid_fen"]),
        "conservative_gross_value_cny": format_fen_cny(raw_res["conservative_gross_value_fen"]),
        "conservative_max_bid_cny": format_fen_cny(raw_res["conservative_max_bid_fen"]),
        "expected_profit_cny": format_fen_cny(raw_res["expected_profit_fen"]),
        "ask_price_cny": format_fen_cny(raw_res["ask_price_fen"]),
        "expected_usable_display": format_quota_units(contract_type, raw_res["expected_usable_units"]),
        "available_display": format_quota_units(contract_type, raw_res["available_units"]),
        "token_equiv_reference": (
            raw_res["available_units"] * token_equiv_per_unit if token_equiv_per_unit > 0 else 0
        ),
        "scenarios": scenarios,
        "params": params_used,
    }
    if curve is not None:
        out["curve"] = [
            {
                **pt,
                "hours": round(pt["minutes"] / 60.0, 2),
                "max_bid_cny": float(format_fen_cny(pt["max_bid_fen"])),
                "conservative_max_bid_cny": float(format_fen_cny(pt["conservative_max_bid_fen"])),
                "expected_profit_cny": float(format_fen_cny(pt["expected_profit_fen"])),
            }
            for pt in curve
        ]
    return out


def _evaluate_weekly_strategy(inp: ValuationInput) -> dict[str, Any]:
    params = _normalize_weekly_params(inp.params)
    try:
        raw = core.value_weekly(
            int(inp.available_units),
            int(inp.available_minutes),
            int(inp.ask_price_fen),
            params,
        )
        curve = None
        if inp.include_curve:
            max_m = inp.curve_max_minutes if inp.curve_max_minutes is not None else max(360, inp.available_minutes)
            curve = core.value_weekly_curve(
                int(inp.available_units),
                int(max_m),
                int(inp.curve_step_minutes),
                int(max(0, inp.available_minutes)),
                int(inp.ask_price_fen),
                params,
            )
    except ValueError as exc:
        raise ValidationError("INVALID_VALUATION_PARAMS", str(exc)) from exc
    return _enrich_result(raw, "WEEKLY", params, inp.token_equiv_per_unit, curve)


def _evaluate_fixed_strategy(inp: ValuationInput) -> dict[str, Any]:
    params = _normalize_fixed_params(inp.params)
    try:
        raw = core.value_fixed(
            int(inp.available_units),
            int(inp.available_minutes),
            int(inp.ask_price_fen),
            params,
        )
        curve = None
        if inp.include_curve:
            max_m = inp.curve_max_minutes if inp.curve_max_minutes is not None else max(480, inp.available_minutes)
            curve = core.value_fixed_curve(
                int(inp.available_units),
                int(max_m),
                int(inp.curve_step_minutes),
                int(max(0, inp.available_minutes)),
                int(inp.ask_price_fen),
                params,
            )
    except ValueError as exc:
        raise ValidationError("INVALID_VALUATION_PARAMS", str(exc)) from exc
    return _enrich_result(raw, "FIXED", params, inp.token_equiv_per_unit, curve)


register_valuation_strategy("WEEKLY", _evaluate_weekly_strategy)
register_valuation_strategy("FIXED", _evaluate_fixed_strategy)


def evaluate_quota(inp: ValuationInput) -> dict[str, Any]:
    """Evaluate a WEEKLY or FIXED quota package using the registered strategy."""
    ctype = inp.contract_type.upper()
    strategy = _VALUATION_STRATEGIES.get(ctype)
    if strategy is None:
        raise ValidationError("UNSUPPORTED_CONTRACT_TYPE", f"不支持的合约类型: {inp.contract_type}")
    return strategy(inp)


def evaluate_for_order_at_time(
    *,
    contract_type: str,
    quantity_units: int,
    ask_price_fen: int,
    now_s: int,
    quota_expires_at_s: int,
    min_remaining_minutes: int = 0,
    token_equiv_per_unit: int = 0,
    params: dict[str, Any] | None = None,
    include_curve: bool = False,
    curve_step_minutes: int = 15,
) -> dict[str, Any]:
    """Compute deadline D = min(now + 10m, E - H) and evaluate using effective time E - D."""
    min_remaining_s = int(min_remaining_minutes) * 60
    deadline = core.compute_delivery_deadline(
        int(now_s),
        int(quota_expires_at_s),
        min_remaining_s,
        MAX_DELIVERY_WAIT_SECONDS,
    )
    effective_minutes = int(deadline["effective_remaining_s"] // 60) if deadline["accepted"] else 0
    max_curve_minutes = max(240, int(max(0, quota_expires_at_s - now_s) // 60))
    if contract_type.upper() == "FIXED":
        max_curve_minutes = max(360, max_curve_minutes)

    valuation = evaluate_quota(
        ValuationInput(
            contract_type=contract_type,
            available_units=quantity_units,
            available_minutes=effective_minutes,
            ask_price_fen=ask_price_fen,
            token_equiv_per_unit=token_equiv_per_unit,
            params=params or {},
            include_curve=include_curve,
            curve_max_minutes=max_curve_minutes,
            curve_step_minutes=curve_step_minutes,
        )
    )
    valuation["deadline"] = deadline
    valuation["effective_remaining_seconds"] = int(deadline["effective_remaining_s"]) if deadline["accepted"] else 0
    valuation["effective_remaining_minutes"] = effective_minutes
    valuation["min_remaining_minutes"] = int(min_remaining_minutes)
    return valuation


def suggest_bid_tiers(
    *,
    contract_type: str,
    quantity_units: int,
    durations_s: list[int] | None = None,
    token_equiv_per_unit: int = 0,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate advisory stepped bid tiers from valuation.py for user confirmation."""
    ctype = contract_type.upper()
    if durations_s is None:
        durations_s = [7200, 14400, 28800] if ctype == "WEEKLY" else [7200, 14400, 21600]
    cleaned_durs = sorted({int(d) for d in durations_s if int(d) > 0})[:8]
    if not cleaned_durs:
        raise ValidationError("INVALID_DURATIONS", "建议档位时长必须包含至少一个正整数秒")

    suggested = []
    prev_limit = 100
    for d_s in cleaned_durs:
        val = evaluate_quota(
            ValuationInput(
                contract_type=ctype,
                available_units=int(quantity_units),
                available_minutes=int(d_s // 60),
                ask_price_fen=0,
                token_equiv_per_unit=token_equiv_per_unit,
                params=params or {},
                include_curve=False,
            )
        )
        raw_bid = max(100, int(val["max_bid_fen"]))
        limit_fen = max(prev_limit, raw_bid)
        prev_limit = limit_fen
        suggested.append(
            {
                "min_remaining_s": d_s,
                "limit_fen": limit_fen,
                "limit_cny": format_fen_cny(limit_fen),
                "model_max_bid_fen": int(val["max_bid_fen"]),
                "model_conservative_fen": int(val["conservative_max_bid_fen"]),
                "expected_usable_display": val["expected_usable_display"],
            }
        )

    return {
        "suggestion_only": True,
        "notice": "以下为基于估值模型生成的参考档位，须由买方确认或修改后方成为主动授权限价。",
        "contract_type": ctype,
        "quantity_units": int(quantity_units),
        "token_equiv_reference": int(quantity_units) * int(token_equiv_per_unit),
        "tiers": suggested,
    }
