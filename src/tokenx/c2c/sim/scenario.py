"""Scenario and strategy configuration loaders + immutable data definitions (LEGACY v1.0 & DYNAMIC v2.0)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(__file__).resolve().parent / "configs"

DEFAULT_PLANS_META: list[dict[str, Any]] = [
    {
        "plan_id": "PLAN-PRO100-WEEKLY",
        "name": "ChatGPT Pro 100（模拟）",
        "vendor_label": "OpenAI-Sim",
        "contract_type": "WEEKLY",
        "plan_tier": "Pro 100",
        "shared_pool_key": "openai_pro100_chatgpt_codex",
        "model_scope": "GPT-5.4 / o3 / Codex 共享周额度池",
        "cycle_total_units": 10000,
        "unit_label": "bp",
        "token_equiv_per_unit": 500,
        "rule_version": "v2026.12",
    },
    {
        "plan_id": "PLAN-CODEX100-WEEKLY",
        "name": "Codex Pro 100（共享池模拟）",
        "vendor_label": "OpenAI-Sim",
        "contract_type": "WEEKLY",
        "plan_tier": "Pro 100",
        "shared_pool_key": "openai_pro100_chatgpt_codex",
        "model_scope": "Codex CLI / GPT-5.4 共享周额度池",
        "cycle_total_units": 10000,
        "unit_label": "bp",
        "token_equiv_per_unit": 500,
        "rule_version": "v2026.12",
    },
    {
        "plan_id": "PLAN-CODING-WEEKLY",
        "name": "Coding Plan Max（模拟）",
        "vendor_label": "CodeAI-Sim",
        "contract_type": "WEEKLY",
        "plan_tier": "Coding Max",
        "shared_pool_key": "coding_plan_max_pool",
        "model_scope": "Agent-IDE / Code-Reasoning 周订阅池",
        "cycle_total_units": 10000,
        "unit_label": "bp",
        "token_equiv_per_unit": 400,
        "rule_version": "v2026.12",
    },
    {
        "plan_id": "PLAN-API-FIXED-A",
        "name": "模拟 API Plan A",
        "vendor_label": "ModelAPI-Sim",
        "contract_type": "FIXED",
        "plan_tier": "API Standard",
        "shared_pool_key": "",
        "model_scope": "通用推理 API 明确点数包",
        "cycle_total_units": 10000,
        "unit_label": "点",
        "token_equiv_per_unit": 1000,
        "rule_version": "v2026.12",
    },
]


def load_scenarios_config(market_mode: str = "LEGACY") -> dict[str, Any]:
    mm = str(market_mode or "LEGACY").strip().upper()
    if mm == "DYNAMIC":
        return json.loads((CONFIG_DIR / "scenarios_v2_dynamic.json").read_text(encoding="utf-8"))
    if mm == "LEGACY":
        return json.loads((CONFIG_DIR / "scenarios_v1.json").read_text(encoding="utf-8"))
    raise ValueError(f"Unknown market_mode: {market_mode}")


def load_strategy_params(market_mode: str = "LEGACY") -> dict[str, Any]:
    mm = str(market_mode or "LEGACY").strip().upper()
    if mm in ("DYNAMIC", "V2"):
        return json.loads((CONFIG_DIR / "strategy_params_v2.json").read_text(encoding="utf-8"))
    if mm in ("LEGACY", "V1"):
        return json.loads((CONFIG_DIR / "strategy_params_v1.json").read_text(encoding="utf-8"))
    raise ValueError(f"Unknown strategy_params mode: {market_mode}")


def load_experiment_protocol() -> dict[str, Any]:
    return json.loads((CONFIG_DIR / "experiment_protocol_v04.json").read_text(encoding="utf-8"))


def load_experiment_protocol_v041() -> dict[str, Any]:
    return json.loads((CONFIG_DIR / "experiment_protocol_v041.json").read_text(encoding="utf-8"))


def load_experiment_protocol_v042() -> dict[str, Any]:
    return json.loads((CONFIG_DIR / "experiment_protocol_v042.json").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class InitialLotSpec:
    lot_id: str
    plan_id: str
    contract_type: str
    seller_user_id: str
    cycle_id: str
    quota_expires_at_s: int
    initial_units: int
    rule_version: str = "v2026.12"
    available_at_s: int | None = None


@dataclass(frozen=True)
class AgentProfile:
    agent_id: str
    display_name: str
    side: str  # "BUYER" | "SELLER"
    role: str
    contract_type: str  # "WEEKLY" | "FIXED"
    plan_id: str
    package_units: int
    initial_cash_fen: int
    entry_time_s: int
    decision_phase_s: int
    prior_rate_per_hour: float
    ask_offset_fen: int = 0
    initial_lots: tuple[InitialLotSpec, ...] = ()
    entry_wave: int | None = None


@dataclass(frozen=True)
class TaskOpportunity:
    task_id: str
    agent_id: str
    plan_id: str
    contract_type: str
    notice_at: int
    use_at: int
    required_units: int
    value_fen: int
    category: str = "normal"
    from_shock: bool = False


@dataclass(frozen=True)
class ShockEventSpec:
    shock_id: str
    shock_name: str
    trigger_at_s: int
    end_at_s: int
    affected_agents: tuple[str, ...]
    summary: str


@dataclass(frozen=True)
class DeliveryQuality:
    delay_s: int
    fault_mode: str = "NONE"  # "NONE" | "SHORTAGE" | "WRONG_CYCLE" | "RULE_CHANGE"
    actual_deliverable_units: int | None = None
    simulated_cycle_id: str | None = None


@dataclass(frozen=True)
class WorldBlueprint:
    scenario_version: str
    preset: str
    shock_name: str
    master_seed: int
    start_time_s: int
    end_time_s: int
    decision_interval_s: int
    buyer_friction_fen: int
    seller_friction_fen: int
    agents: tuple[AgentProfile, ...]
    tasks: tuple[TaskOpportunity, ...]
    shocks: tuple[ShockEventSpec, ...]
    delivery_config: dict[str, Any]
    input_digest: str
    metadata: dict[str, Any] = field(default_factory=dict)
    market_mode: str = "LEGACY"
    trade_end_s: int | None = None

    @property
    def effective_trade_end_s(self) -> int:
        return int(self.trade_end_s) if self.trade_end_s is not None else int(self.end_time_s)

    @property
    def effective_consumption_end_s(self) -> int:
        return int(self.end_time_s)

    def to_manifest_summary(self) -> dict[str, Any]:
        return {
            "market_mode": self.market_mode,
            "scenario_version": self.scenario_version,
            "preset": self.preset,
            "shock_name": self.shock_name,
            "master_seed": self.master_seed,
            "start_time_s": self.start_time_s,
            "trade_end_s": self.effective_trade_end_s,
            "end_time_s": self.end_time_s,
            "agent_count": len(self.agents),
            "buyer_count": sum(1 for a in self.agents if a.side == "BUYER"),
            "seller_count": sum(1 for a in self.agents if a.side == "SELLER"),
            "task_count": len(self.tasks),
            "shock_count": len(self.shocks),
            "input_digest": self.input_digest,
            "synthetic_data": True,
        }
