#!/usr/bin/env python3
"""Independent strict verification & audit tool for TokenX v0.3.2 / v0.4.0 / v0.4.1 backtest suites.

Design & shared-boundary statement (Section 1.1):
  - Shared primitives ONLY: WorldBlueprint / generate_world_blueprint / apply_world_intervention (exogenous world
    generator), build_strategy / apply_discount_fen (strategy naming & exact fixed-point discount math), and
    canonical_sha256 / compute_code_fingerprint (generic hashing).
  - ZERO dependency on production job enumeration (build_experiment_jobs), production summary aggregators,
    production paired-diff/DiD/bootstrap constructors, or production Markdown renderers.
  - Independently expands expected batches, run keys, agents, lots, intraday 15m bins, shock windows, comparisons,
    primary copies, DiD, 95% & Bonferroni 99% Bootstrap CIs, report.md, and structured Markdown doc tables
    (by section, table headers, row key, and column name) directly from raw disk artifacts.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.rng import (
    ENGINE_VERSION,
    PROGRESS_SCHEMA_VERSION,
    canonical_sha256,
    compute_code_fingerprint,
)
from tokenx.c2c.sim.scenario import load_strategy_params
from tokenx.c2c.sim.strategies import apply_discount_fen, build_strategy
from tokenx.c2c.sim.web_api import SimManager
from tokenx.c2c.sim.workload import apply_world_intervention, generate_world_blueprint

ALL_SHOCKS: tuple[str, ...] = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")

# Read-only v0.3.1 historical BASE B2-B1 diff vector (seeds 1001..1030, fen) for historical comparison ONLY.
HISTORICAL_V031_BASE_B2_MINUS_B1: list[int] = [
    713, 876, 696, 904, -843, 398, 0, 0, 1122, 476,
    635, 1000, 1000, -502, 25, 0, 1297, 750, 600, 905,
    0, 1090, 1000, 312, 600, 1000, 250, -114, -300, 954,
]

# Read-only Appendix 7 independent reconciliation digests (ONLY used when --check-appendix-digests is passed).
APPENDIX_REFERENCE_DIGESTS: dict[str, str] = {
    "A_ALL": "d6489c626fc8b9555f4a6d533b8ab90d28dc9f7508ec9f18bccb6ae15200ce6e",
    "A_PRIMARY": "49bb082f47e5e2c5b01b294b54c258ef57b118f4b8c80ea2555ad45a74373f2e",
    "PRIOR_ONLY": "5e8fea390e0c8296f8104e004684c71ce75d6ee5a7d8ef47969b52c115463a46",
    "UNIFORM_START": "58d3aeb158b5d74699ccc365d69be354ba7277a026d25c6ce36206308497aba0",
    "HOLD_RATE": "e89cfa99da2618ed0d963ad8227b6c02d297aa29dad8c08781faf1961a4b6145",
    "NO_WAIT": "2f962bd7df39d09cba2f3b965089beb122443220921631fd7b8f4574da3e7c2c",
    "G2": "68bab3093426a31f7ebe614177896e8ece740c8d5af259d5577702b4dacf2f2f",
}

REQUIRED_BATCH_FILES: tuple[str, ...] = (
    "manifest.json",
    "config_snapshot.json",
    "progress.json",
    "runs.csv",
    "agents.csv",
    "lots.csv",
    "trades.csv",
    "markdown_events.csv",
    "paired_diffs.csv",
    "summary.json",
    "report.md",
)

# Exact arm mapping for ALL LEGACY, DYNAMIC, Group B, Group C paired comparisons
COMPARISON_ARM_MAP: dict[str, tuple[str, str, str]] = {
    "SB_B2_minus_B1": ("BUYER", "REF_B2_S2", "SB_B1"),
    "SB_B2_minus_B0": ("BUYER", "REF_B2_S2", "SB_B0"),
    "SB_B1_minus_B0": ("BUYER", "SB_B1", "SB_B0"),
    "SB_B2_minus_B1_4H": ("BUYER", "REF_B2_S2", "SB_B1_4H"),
    "SB_B3_minus_B2": ("BUYER", "SB_B3", "REF_B2_S2"),
    "SB_B3_minus_B1": ("BUYER", "SB_B3", "SB_B1"),
    "SB_B3_minus_B3_L0": ("BUYER", "SB_B3", "SB_B3_L0"),
    "SB_B3_SHORT_minus_B2": ("BUYER", "SB_B3_SHORT", "REF_B2_S2"),
    "SB_B4_minus_B2": ("BUYER", "SB_B4", "REF_B2_S2"),
    "SB_B4_minus_B1_4H": ("BUYER", "SB_B4", "SB_B1_4H"),
    "SB_B4_minus_B3": ("BUYER", "SB_B4", "SB_B3"),
    "SB_B4_minus_B3_SHORT": ("BUYER", "SB_B4", "SB_B3_SHORT"),
    "SB_B4_minus_B4_STATIC": ("BUYER", "SB_B4", "SB_B4_STATIC"),
    "SB_B4_minus_B4_HOLD_RATE": ("BUYER", "SB_B4", "SB_B4_HOLD_RATE"),
    "SB_B4_HOLD_RATE_minus_B4_STATIC": ("BUYER", "SB_B4_HOLD_RATE", "SB_B4_STATIC"),
    "SB_B4_minus_B4_2H": ("BUYER", "SB_B4", "SB_B4_2H"),
    "SS_S2_minus_S1": ("SELLER", "REF_B2_S2", "SS_S1"),
    "SS_S2_minus_S0": ("SELLER", "REF_B2_S2", "SS_S0"),
    "SS_S1_minus_S0": ("SELLER", "SS_S1", "SS_S0"),
    "SS_S3_minus_S2": ("SELLER", "SS_S3", "REF_B2_S2"),
    "SS_S3_minus_S0": ("SELLER", "SS_S3", "SS_S0"),
    "SS_S2_D60_minus_S2": ("SELLER", "SS_S2_D60", "REF_B2_S2"),
    "SS_S4_minus_S2": ("SELLER", "SS_S4", "REF_B2_S2"),
    "SS_S4_minus_S2_D60": ("SELLER", "SS_S4", "SS_S2_D60"),
    "SS_S4_minus_S3": ("SELLER", "SS_S4", "SS_S3"),
    "SS_S4_minus_S4_NOBOOK": ("SELLER", "SS_S4", "SS_S4_NOBOOK"),
    "MW_B2S2_minus_B0S0": ("MARKET", "REF_B2_S2", "MW_B0_S0"),
    "MW_B3S3_minus_B0S0": ("MARKET", "MW_B3_S3", "MW_B0_S0"),
    "MW_B2S1_minus_B1S1": ("MARKET", "MW_B2_S1", "MW_B1_S1"),
    "MW_B2S2_minus_B2S1": ("MARKET", "REF_B2_S2", "MW_B2_S1"),
    "MW_B3S2_minus_B2S2": ("MARKET", "MW_B3_S2", "REF_B2_S2"),
    "MW_B3S3_minus_B3S2": ("MARKET", "MW_B3_S3", "MW_B3_S2"),
    "MW_B4S4_minus_B0S0": ("MARKET", "MW_B4_S4", "MW_B0_S0"),
    "MW_B4S4_minus_B1S1": ("MARKET", "MW_B4_S4", "MW_B1_S1"),
    "MW_B4S4_minus_B2S2": ("MARKET", "MW_B4_S4", "REF_B2_S2"),
    "MW_B4S4_minus_B3S3": ("MARKET", "MW_B4_S4", "MW_B3_S3"),
    "MW_B4S2_minus_B2S2": ("MARKET", "MW_B4_S2", "REF_B2_S2"),
    "MW_B2S4_minus_B2S2": ("MARKET", "MW_B2_S4", "REF_B2_S2"),
    "MW_B4S4_interaction": ("INTERACTION", "MW_B4_S4", "REF_B2_S2"),
}

# Group D exact comparison endpoints: cid -> (scope, env_a, shock_a, arm_a, env_b, shock_b, arm_b, did_extra)
GROUP_D_COMPARISON_SPECS: dict[str, tuple[Any, ...]] = {
    "D1_B4_minus_HOLD_RATE": ("BUYER", "D1_WRONG_PRIOR", "BASE", "SB_B4", "D1_WRONG_PRIOR", "BASE", "SB_B4_HOLD_RATE"),
    "D1_B4_minus_D0_B4": ("BUYER", "D1_WRONG_PRIOR", "BASE", "SB_B4", "D0_BASE", "BASE", "SB_B4"),
    "D1_HOLD_RATE_minus_D0_HOLD_RATE": ("BUYER", "D1_WRONG_PRIOR", "BASE", "SB_B4_HOLD_RATE", "D0_BASE", "BASE", "SB_B4_HOLD_RATE"),
    "D1_B4_minus_D0_R": ("BUYER", "D1_WRONG_PRIOR", "BASE", "SB_B4", "D0_BASE", "BASE", "REF_B2_S2"),
    "D1_HOLD_RATE_minus_D0_R": ("BUYER", "D1_WRONG_PRIOR", "BASE", "SB_B4_HOLD_RATE", "D0_BASE", "BASE", "REF_B2_S2"),
    "D1_B4_minus_D0_UNIFORM_START": ("BUYER", "D1_WRONG_PRIOR", "BASE", "SB_B4", "D0_BASE", "BASE", "SB_B4_UNIFORM_START"),
    "D1_DiD_online_mitigation": (
        "BUYER_DID",
        ("D1_WRONG_PRIOR", "BASE", "SB_B4", "D0_BASE", "BASE", "SB_B4"),
        ("D1_WRONG_PRIOR", "BASE", "SB_B4_HOLD_RATE", "D0_BASE", "BASE", "SB_B4_HOLD_RATE"),
    ),
    "D2S_M_minus_R": ("MARKET", "D2_SUPPLY_HALF", "BASE", "MW_B4_S4", "D2_SUPPLY_HALF", "BASE", "REF_B2_S2"),
    "D2S_M_minus_N": ("MARKET", "D2_SUPPLY_HALF", "BASE", "MW_B4_S4", "D2_SUPPLY_HALF", "BASE", "MW_B0_S0"),
    "D2S_R_minus_N": ("MARKET", "D2_SUPPLY_HALF", "BASE", "REF_B2_S2", "D2_SUPPLY_HALF", "BASE", "MW_B0_S0"),
    "D2D_M_minus_R": ("MARKET", "D2_DEMAND_HALF", "BASE", "MW_B4_S4", "D2_DEMAND_HALF", "BASE", "REF_B2_S2"),
    "D2D_M_minus_N": ("MARKET", "D2_DEMAND_HALF", "BASE", "MW_B4_S4", "D2_DEMAND_HALF", "BASE", "MW_B0_S0"),
    "D2D_R_minus_N": ("MARKET", "D2_DEMAND_HALF", "BASE", "REF_B2_S2", "D2_DEMAND_HALF", "BASE", "MW_B0_S0"),
    "D0_SB_B4_minus_B4_2H": ("BUYER", "D0_BASE", "BASE", "SB_B4", "D0_BASE", "BASE", "SB_B4_2H"),
    "D3_SB_B4_minus_B4_2H": ("BUYER", "D3_ULTRASHORT", "BASE", "SB_B4", "D3_ULTRASHORT", "BASE", "SB_B4_2H"),
    "D3_vs_D0_SB_grid_DiD": (
        "BUYER_DID",
        ("D3_ULTRASHORT", "BASE", "SB_B4", "D3_ULTRASHORT", "BASE", "SB_B4_2H"),
        ("D0_BASE", "BASE", "SB_B4", "D0_BASE", "BASE", "SB_B4_2H"),
    ),
    "D0_M_minus_G2": ("MARKET", "D0_BASE", "BASE", "MW_B4_S4", "D0_BASE", "BASE", "MW_B4_2H_S4"),
    "D3_M_minus_G2": ("MARKET", "D3_ULTRASHORT", "BASE", "MW_B4_S4", "D3_ULTRASHORT", "BASE", "MW_B4_2H_S4"),
    "D3_vs_D0_MW_grid_DiD": (
        "MARKET_DID",
        ("D3_ULTRASHORT", "BASE", "MW_B4_S4", "D3_ULTRASHORT", "BASE", "MW_B4_2H_S4"),
        ("D0_BASE", "BASE", "MW_B4_S4", "D0_BASE", "BASE", "MW_B4_2H_S4"),
    ),
    "D3_M_minus_R": ("MARKET", "D3_ULTRASHORT", "BASE", "MW_B4_S4", "D3_ULTRASHORT", "BASE", "REF_B2_S2"),
    "D4_SR_S4_minus_S2": ("SELLER", "D4_SELLER_RETURN", "SELLER_RETURN", "SS_S4", "D4_SELLER_RETURN", "SELLER_RETURN", "REF_B2_S2"),
    "D4_DELAY_SR_S4_minus_S2": ("SELLER", "D4_DELAY_SELLER_RETURN", "SELLER_RETURN", "SS_S4", "D4_DELAY_SELLER_RETURN", "SELLER_RETURN", "REF_B2_S2"),
    "D4_DELAY_vs_NODELAY_SR_S4_minus_S2_DiD": (
        "SELLER_DID",
        ("D4_DELAY_SELLER_RETURN", "SELLER_RETURN", "SS_S4", "D4_DELAY_SELLER_RETURN", "SELLER_RETURN", "REF_B2_S2"),
        ("D4_SELLER_RETURN", "SELLER_RETURN", "SS_S4", "D4_SELLER_RETURN", "SELLER_RETURN", "REF_B2_S2"),
    ),
    "D4_DELAY_BASE_S4_minus_S2": ("SELLER", "D4_DELAY_BASE", "BASE", "SS_S4", "D4_DELAY_BASE", "BASE", "REF_B2_S2"),
    "D4_DELAY_SR_M_minus_R": ("MARKET", "D4_DELAY_SELLER_RETURN", "SELLER_RETURN", "MW_B4_S4", "D4_DELAY_SELLER_RETURN", "SELLER_RETURN", "REF_B2_S2"),
    "D4_SR_M_minus_R": ("MARKET", "D4_SELLER_RETURN", "SELLER_RETURN", "MW_B4_S4", "D4_SELLER_RETURN", "SELLER_RETURN", "REF_B2_S2"),
    "D4_DELAY_BASE_M_minus_R": ("MARKET", "D4_DELAY_BASE", "BASE", "MW_B4_S4", "D4_DELAY_BASE", "BASE", "REF_B2_S2"),
}

# Independent Group D environment/arm table (NOT imported from experiment.py!)
_IND_GROUP_D_ENVS: tuple[tuple[str, str, tuple[tuple[str, str, str, str, str | None, str | None], ...]], ...] = (
    (
        "D0_BASE",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SB_B4", "single_buyer", "B2", "S2", "B4", None),
            ("SB_B4_STATIC", "single_buyer", "B2", "S2", "B4_STATIC", None),
            ("SB_B4_PRIOR_ONLY", "single_buyer", "B2", "S2", "B4_PRIOR_ONLY", None),
            ("SB_B4_UNIFORM_START", "single_buyer", "B2", "S2", "B4_UNIFORM_START", None),
            ("SB_B4_HOLD_RATE", "single_buyer", "B2", "S2", "B4_HOLD_RATE", None),
            ("SB_B4_2H", "single_buyer", "B2", "S2", "B4_2H", None),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
            ("MW_B4_2H_S4", "market_wide", "B4_2H", "S4", None, None),
        ),
    ),
    (
        "D1_WRONG_PRIOR",
        "BASE",
        (
            ("SB_B4", "single_buyer", "B2", "S2", "B4", None),
            ("SB_B4_HOLD_RATE", "single_buyer", "B2", "S2", "B4_HOLD_RATE", None),
        ),
    ),
    (
        "D2_SUPPLY_HALF",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
    (
        "D2_DEMAND_HALF",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
    (
        "D3_ULTRASHORT",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SB_B4", "single_buyer", "B2", "S2", "B4", None),
            ("SB_B4_2H", "single_buyer", "B2", "S2", "B4_2H", None),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
            ("MW_B4_2H_S4", "market_wide", "B4_2H", "S4", None, None),
        ),
    ),
    (
        "D4_SELLER_RETURN",
        "SELLER_RETURN",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
    (
        "D4_DELAY_BASE",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
    (
        "D4_DELAY_SELLER_RETURN",
        "SELLER_RETURN",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
)


def _reject_nonfinite(tok: str) -> Any:
    raise ValueError(f"Non-finite JSON constant: {tok!r}")


def _strict_json_loads(raw_text: str) -> Any:
    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"Duplicate JSON key: {k!r}")
            out[k] = v
        return out

    return json.loads(raw_text, object_pairs_hook=_no_dups, parse_constant=_reject_nonfinite)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _ind_select_targets(preset: str, master_seed: int, scenarios_cfg: dict[str, Any]) -> tuple[str, str]:
    p_cfg = scenarios_cfg["presets"][preset]
    wb = int(p_cfg["weekly_buyers"])
    ws = int(p_cfg["weekly_sellers"])
    return f"wb_{(int(master_seed) % wb) + 1:02d}", f"ws_{(int(master_seed) % ws) + 1:02d}"


def _ind_expand_plan(
    *,
    preset: str,
    shocks: list[str],
    seeds: list[int],
    experiments: list[str],
    include_ablations: bool,
    scenarios_cfg: dict[str, Any],
    market_mode: str,
) -> dict[str, dict[str, Any]]:
    """Independently expand planned jobs directly from config/protocol (NEVER calls experiment.build_experiment_jobs!)."""
    plan: dict[str, dict[str, Any]] = {}

    def _put(
        rkey: str,
        *,
        env_name: str,
        shock: str,
        seed: int,
        arm_id: str,
        experiment: str,
        bg_b: str,
        bg_s: str,
        tb_id: str | None = None,
        tb_st: str | None = None,
        ts_id: str | None = None,
        ts_st: str | None = None,
    ) -> None:
        if rkey in plan:
            return
        plan[rkey] = {
            "run_key": rkey,
            "env_name": env_name,
            "shock_name": shock,
            "master_seed": int(seed),
            "preset": preset,
            "arm_id": arm_id,
            "experiment": experiment,
            "bg_buyer": bg_b,
            "bg_seller": bg_s,
            "target_buyer_id": tb_id,
            "target_buyer_strategy": tb_st,
            "target_seller_id": ts_id,
            "target_seller_strategy": ts_st,
            "market_mode": market_mode,
        }

    if "group_d_36job" in experiments:
        for sd in seeds:
            tb, ts = _ind_select_targets(preset, sd, scenarios_cfg)
            for env_name, env_shock, arm_specs in _IND_GROUP_D_ENVS:
                for arm_id, exp_kind, bg_b, bg_s, tb_st, ts_st in arm_specs:
                    _put(
                        f"{env_name}__{env_shock}__s{sd}__{arm_id}",
                        env_name=env_name,
                        shock=env_shock,
                        seed=sd,
                        arm_id=arm_id,
                        experiment=exp_kind,
                        bg_b=bg_b,
                        bg_s=bg_s,
                        tb_id=(tb if tb_st else None),
                        tb_st=tb_st,
                        ts_id=(ts if ts_st else None),
                        ts_st=ts_st,
                    )
        return plan

    for sh in shocks:
        for sd in seeds:
            tb, ts = _ind_select_targets(preset, sd, scenarios_cfg)
            if "b1_4h_only" in experiments:
                _put(f"{sh}__s{sd}__SB_B1_4H", env_name="", shock=sh, seed=sd, arm_id="SB_B1_4H", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st="B1_4H")
                continue
            if "legacy_4arm" in experiments:
                _put(f"{sh}__s{sd}__REF_B2_S2", env_name="", shock=sh, seed=sd, arm_id="REF_B2_S2", experiment="reference", bg_b="B2", bg_s="S2")
                _put(f"{sh}__s{sd}__SB_B1", env_name="", shock=sh, seed=sd, arm_id="SB_B1", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st="B1")
                _put(f"{sh}__s{sd}__SB_B1_4H", env_name="", shock=sh, seed=sd, arm_id="SB_B1_4H", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st="B1_4H")
                _put(f"{sh}__s{sd}__SB_B3", env_name="", shock=sh, seed=sd, arm_id="SB_B3", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st="B3")
                continue
            if "group_b_5arm" in experiments:
                for bc in ("B4_PRIOR_ONLY", "B4_UNIFORM_START", "B4_HOLD_RATE", "B4_NO_WAIT"):
                    _put(f"{sh}__s{sd}__SB_{bc}", env_name="", shock=sh, seed=sd, arm_id=f"SB_{bc}", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st=bc)
                _put(f"{sh}__s{sd}__MW_B4_2H_S4", env_name="", shock=sh, seed=sd, arm_id="MW_B4_2H_S4", experiment="market_wide", bg_b="B4_2H", bg_s="S4")
                continue
            if "group_c_10arm" in experiments:
                for arm_id, exp_kind, bg_b, bg_s, tb_st, ts_st in (
                    ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
                    ("REF_B2_S2", "reference", "B2", "S2", None, None),
                    ("SB_B4", "single_buyer", "B2", "S2", "B4", None),
                    ("SB_B4_STATIC", "single_buyer", "B2", "S2", "B4_STATIC", None),
                    ("SB_B4_HOLD_RATE", "single_buyer", "B2", "S2", "B4_HOLD_RATE", None),
                    ("SS_S3", "single_seller", "B2", "S2", None, "S3"),
                    ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
                    ("MW_B4_S2", "market_wide", "B4", "S2", None, None),
                    ("MW_B2_S4", "market_wide", "B2", "S4", None, None),
                    ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
                ):
                    _put(
                        f"{sh}__s{sd}__{arm_id}",
                        env_name="",
                        shock=sh,
                        seed=sd,
                        arm_id=arm_id,
                        experiment=exp_kind,
                        bg_b=bg_b,
                        bg_s=bg_s,
                        tb_id=(tb if tb_st else None),
                        tb_st=tb_st,
                        ts_id=(ts if ts_st else None),
                        ts_st=ts_st,
                    )
                continue
            if "dynamic_17" in experiments:
                _put(f"{sh}__s{sd}__REF_B2_S2", env_name="", shock=sh, seed=sd, arm_id="REF_B2_S2", experiment="reference", bg_b="B2", bg_s="S2")
                for mw_arm, mb, ms in (
                    ("MW_B0_S0", "B0", "S0"),
                    ("MW_B1_S1", "B1", "S1"),
                    ("MW_B3_S3", "B3", "S3"),
                    ("MW_B4_S2", "B4", "S2"),
                    ("MW_B2_S4", "B2", "S4"),
                    ("MW_B4_S4", "B4", "S4"),
                ):
                    _put(f"{sh}__s{sd}__{mw_arm}", env_name="", shock=sh, seed=sd, arm_id=mw_arm, experiment="market_wide", bg_b=mb, bg_s=ms)
                for bc in ("B1_4H", "B3", "B3_SHORT", "B4", "B4_STATIC", "B4_2H"):
                    _put(f"{sh}__s{sd}__SB_{bc}", env_name="", shock=sh, seed=sd, arm_id=f"SB_{bc}", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st=bc)
                for sc in ("S2_D60", "S3", "S4", "S4_NOBOOK"):
                    _put(f"{sh}__s{sd}__SS_{sc}", env_name="", shock=sh, seed=sd, arm_id=f"SS_{sc}", experiment="single_seller", bg_b="B2", bg_s="S2", ts_id=ts, ts_st=sc)
                continue

            _put(f"{sh}__s{sd}__REF_B2_S2", env_name="", shock=sh, seed=sd, arm_id="REF_B2_S2", experiment="reference", bg_b="B2", bg_s="S2")
            if "primary" in experiments:
                _put(f"{sh}__s{sd}__SB_B0", env_name="", shock=sh, seed=sd, arm_id="SB_B0", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st="B0")
                _put(f"{sh}__s{sd}__SB_B1", env_name="", shock=sh, seed=sd, arm_id="SB_B1", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st="B1")
            if "single_buyer" in experiments:
                for bc in ("B0", "B1", "B3"):
                    _put(f"{sh}__s{sd}__SB_{bc}", env_name="", shock=sh, seed=sd, arm_id=f"SB_{bc}", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st=bc)
                if include_ablations:
                    _put(f"{sh}__s{sd}__SB_B3_L0", env_name="", shock=sh, seed=sd, arm_id="SB_B3_L0", experiment="single_buyer", bg_b="B2", bg_s="S2", tb_id=tb, tb_st="B3_L0")
            if "single_seller" in experiments:
                for sc in ("S0", "S1", "S3"):
                    _put(f"{sh}__s{sd}__SS_{sc}", env_name="", shock=sh, seed=sd, arm_id=f"SS_{sc}", experiment="single_seller", bg_b="B2", bg_s="S2", ts_id=ts, ts_st=sc)
                if include_ablations:
                    _put(f"{sh}__s{sd}__SS_S2_D60", env_name="", shock=sh, seed=sd, arm_id="SS_S2_D60", experiment="single_seller", bg_b="B2", bg_s="S2", ts_id=ts, ts_st="S2_D60")
            if "market_wide" in experiments:
                for mw_arm, mb, ms in (
                    ("MW_B0_S0", "B0", "S0"),
                    ("MW_B1_S1", "B1", "S1"),
                    ("MW_B2_S1", "B2", "S1"),
                    ("MW_B3_S2", "B3", "S2"),
                    ("MW_B3_S3", "B3", "S3"),
                ):
                    _put(f"{sh}__s{sd}__{mw_arm}", env_name="", shock=sh, seed=sd, arm_id=mw_arm, experiment="market_wide", bg_b=mb, bg_s=ms)
    return plan


def _ind_expected_comparisons(experiments: list[str], shocks: list[str], include_ablations: bool) -> dict[str, set[str]]:
    """Independently compute the EXACT expected paired comparison IDs per shock (prevents silent deletion!)."""
    out: dict[str, set[str]] = {}
    if "group_d_36job" in experiments:
        out["GROUP_D"] = set(GROUP_D_COMPARISON_SPECS.keys())
        return out
    if "b1_4h_only" in experiments or "group_b_5arm" in experiments:
        return {sh: set() for sh in shocks}

    for sh in shocks:
        comps: set[str] = set()
        if "legacy_4arm" in experiments:
            comps.update({"SB_B2_minus_B1", "SB_B2_minus_B1_4H", "SB_B3_minus_B2", "SB_B3_minus_B1"})
        elif "group_c_10arm" in experiments:
            comps.update(
                {
                    "SB_B4_minus_B2",
                    "SB_B4_minus_B4_STATIC",
                    "SB_B4_minus_B4_HOLD_RATE",
                    "SB_B4_HOLD_RATE_minus_B4_STATIC",
                    "SS_S3_minus_S2",
                    "SS_S4_minus_S2",
                    "SS_S4_minus_S3",
                    "MW_B2S2_minus_B0S0",
                    "MW_B4S4_minus_B0S0",
                    "MW_B4S4_minus_B2S2",
                    "MW_B4S2_minus_B2S2",
                    "MW_B2S4_minus_B2S2",
                    "MW_B4S4_interaction",
                }
            )
        elif "dynamic_17" in experiments:
            comps.update(
                {
                    "SB_B2_minus_B1_4H",
                    "SB_B3_minus_B2",
                    "SB_B3_SHORT_minus_B2",
                    "SB_B4_minus_B2",
                    "SB_B4_minus_B1_4H",
                    "SB_B4_minus_B3",
                    "SB_B4_minus_B3_SHORT",
                    "SB_B4_minus_B4_STATIC",
                    "SB_B4_minus_B4_2H",
                    "SS_S2_D60_minus_S2",
                    "SS_S3_minus_S2",
                    "SS_S4_minus_S2",
                    "SS_S4_minus_S2_D60",
                    "SS_S4_minus_S3",
                    "SS_S4_minus_S4_NOBOOK",
                    "MW_B2S2_minus_B0S0",
                    "MW_B3S3_minus_B0S0",
                    "MW_B4S4_minus_B0S0",
                    "MW_B4S4_minus_B1S1",
                    "MW_B4S4_minus_B2S2",
                    "MW_B4S4_minus_B3S3",
                    "MW_B4S2_minus_B2S2",
                    "MW_B2S4_minus_B2S2",
                    "MW_B4S4_interaction",
                }
            )
        else:
            if "primary" in experiments:
                comps.update({"SB_B2_minus_B1", "SB_B2_minus_B0", "SB_B1_minus_B0"})
            if "single_buyer" in experiments:
                comps.update({"SB_B2_minus_B1", "SB_B2_minus_B0", "SB_B1_minus_B0", "SB_B3_minus_B2", "SB_B3_minus_B1"})
                if include_ablations:
                    comps.add("SB_B3_minus_B3_L0")
            if "single_seller" in experiments:
                comps.update({"SS_S2_minus_S1", "SS_S2_minus_S0", "SS_S1_minus_S0", "SS_S3_minus_S2", "SS_S3_minus_S0"})
                if include_ablations:
                    comps.add("SS_S2_D60_minus_S2")
            if "market_wide" in experiments:
                comps.update(
                    {
                        "MW_B2S2_minus_B0S0",
                        "MW_B3S3_minus_B0S0",
                        "MW_B2S1_minus_B1S1",
                        "MW_B2S2_minus_B2S1",
                        "MW_B3S2_minus_B2S2",
                        "MW_B3S3_minus_B3S2",
                    }
                )
        out[sh] = comps
    return out


def _recompute_digests_compat(prec: dict[str, Any], *, is_v041: bool) -> tuple[str, str]:
    """Independently recompute (result_digest, record_integrity_digest) across v0.3.2 / v0.4.0 / v0.4.1."""
    if is_v041:
        econ = {
            "engine_version": prec["engine_version"],
            "synthetic_data": True,
            "market_mode": prec["market_mode"],
            "scenario_version": prec["scenario_version"],
            "preset": prec["preset"],
            "shock_name": prec["shock_name"],
            "master_seed": int(prec["master_seed"]),
            "start_time_s": int(prec["start_time_s"]),
            "trade_end_s": int(prec["trade_end_s"]),
            "consumption_end_s": int(prec["consumption_end_s"]),
            "input_digest": prec["input_digest"],
            "strategy_map": dict(sorted(prec["strategy_map"].items())),
            "welfare_fen": int(prec["welfare_fen"]),
            "completed_task_value_fen": int(prec["completed_task_value_fen"]),
            "friction_fen": int(prec["friction_fen"]),
            "welfare_identity_ok": bool(prec["welfare_identity_ok"]),
            "conservation_ok": bool(prec["conservation_ok"]),
            "early_entry_violation_count": int(prec["early_entry_violation_count"]),
            "terminal_drain": prec["terminal_drain"],
            "by_side": prec["by_side"],
            "by_contract": prec["by_contract"],
            "consumption_window_split": prec["consumption_window_split"],
            "delivery_rates_4way": prec["delivery_rates_4way"],
            "retry_lot_outcomes": prec["retry_lot_outcomes"],
            "agents": prec["agents"],
            "lots": prec["lots"],
            "trades": prec["trades"],
        }
        rec_dig = {
            "progress_schema_version": PROGRESS_SCHEMA_VERSION,
            "engine_version": prec["engine_version"],
            "market_mode": prec["market_mode"],
            "scenario_version": prec["scenario_version"],
            "env_name": prec.get("env_name", ""),
            "run_key": prec["run_key"],
            "experiment": prec["experiment"],
            "shock_name": prec["shock_name"],
            "master_seed": int(prec["master_seed"]),
            "preset": prec["preset"],
            "arm_id": prec["arm_id"],
            "bg_buyer": prec["bg_buyer"],
            "bg_seller": prec["bg_seller"],
            "target_buyer_id": prec["target_buyer_id"],
            "target_buyer_strategy": prec["target_buyer_strategy"],
            "target_seller_id": prec["target_seller_id"],
            "target_seller_strategy": prec["target_seller_strategy"],
            "strategy_map": dict(sorted(prec["strategy_map"].items())),
            "input_digest": prec["input_digest"],
            "result_digest": prec["result_digest"],
            "welfare_fen": int(prec["welfare_fen"]),
            "completed_task_value_fen": int(prec["completed_task_value_fen"]),
            "friction_fen": int(prec["friction_fen"]),
            "early_entry_violation_count": int(prec["early_entry_violation_count"]),
            "terminal_drain": prec["terminal_drain"],
            "by_side": prec["by_side"],
            "market_metrics": prec["market_metrics"],
            "by_contract": prec["by_contract"],
            "consumption_window_split": prec["consumption_window_split"],
            "delivery_rates_4way": prec["delivery_rates_4way"],
            "retry_lot_outcomes": prec["retry_lot_outcomes"],
            "agents": prec["agents"],
            "lots": prec["lots"],
            "trades": prec["trades"],
            "markdown_events": prec["markdown_events"],
            "intraday_15m_bins": prec.get("intraday_15m_bins", []),
            "shock_window_activity": prec.get("shock_window_activity", {}),
            "opportunity_events": prec.get("opportunity_events", []),
            "order_intervals": prec.get("order_intervals", {}),
            "intervention_audit": prec.get("intervention_audit"),
        }
        return canonical_sha256(econ), canonical_sha256(rec_dig)

    if str(prec.get("engine_version", "")) >= "0.4.0" and "consumption_window_split" in prec:
        econ = {
            "engine_version": prec["engine_version"],
            "synthetic_data": True,
            "market_mode": prec.get("market_mode", "LEGACY"),
            "scenario_version": prec["scenario_version"],
            "preset": prec["preset"],
            "shock_name": prec["shock_name"],
            "master_seed": int(prec["master_seed"]),
            "start_time_s": int(prec["start_time_s"]),
            "trade_end_s": int(prec["trade_end_s"]),
            "consumption_end_s": int(prec["consumption_end_s"]),
            "input_digest": prec["input_digest"],
            "strategy_map": dict(sorted(prec["strategy_map"].items())),
            "welfare_fen": int(prec["welfare_fen"]),
            "completed_task_value_fen": int(prec["completed_task_value_fen"]),
            "friction_fen": int(prec["friction_fen"]),
            "welfare_identity_ok": bool(prec["welfare_identity_ok"]),
            "conservation_ok": bool(prec["conservation_ok"]),
            "early_entry_violation_count": int(prec["early_entry_violation_count"]),
            "terminal_drain": prec["terminal_drain"],
            "by_side": prec["by_side"],
            "by_contract": prec["by_contract"],
            "consumption_window_split": prec["consumption_window_split"],
            "delivery_rates_4way": prec["delivery_rates_4way"],
            "retry_lot_outcomes": prec["retry_lot_outcomes"],
            "agents": prec["agents"],
            "lots": prec["lots"],
            "trades": prec["trades"],
        }
        rec_dig = {
            "engine_version": prec["engine_version"],
            "market_mode": prec.get("market_mode", "LEGACY"),
            "scenario_version": prec["scenario_version"],
            "run_key": prec["run_key"],
            "experiment": prec["experiment"],
            "shock_name": prec["shock_name"],
            "master_seed": int(prec["master_seed"]),
            "preset": prec["preset"],
            "arm_id": prec["arm_id"],
            "bg_buyer": prec["bg_buyer"],
            "bg_seller": prec["bg_seller"],
            "target_buyer_id": prec["target_buyer_id"],
            "target_buyer_strategy": prec["target_buyer_strategy"],
            "target_seller_id": prec["target_seller_id"],
            "target_seller_strategy": prec["target_seller_strategy"],
            "strategy_map": dict(sorted(prec["strategy_map"].items())),
            "input_digest": prec["input_digest"],
            "result_digest": prec["result_digest"],
            "welfare_fen": int(prec["welfare_fen"]),
            "completed_task_value_fen": int(prec["completed_task_value_fen"]),
            "friction_fen": int(prec["friction_fen"]),
            "early_entry_violation_count": int(prec["early_entry_violation_count"]),
            "terminal_drain": prec["terminal_drain"],
            "by_side": prec["by_side"],
            "market_metrics": prec["market_metrics"],
            "by_contract": prec["by_contract"],
            "consumption_window_split": prec["consumption_window_split"],
            "delivery_rates_4way": prec["delivery_rates_4way"],
            "retry_lot_outcomes": prec["retry_lot_outcomes"],
            "agents": prec["agents"],
            "lots": prec["lots"],
            "trades": prec["trades"],
            "markdown_events": prec["markdown_events"],
        }
        return canonical_sha256(econ), canonical_sha256(rec_dig)

    # Legacy v0.3.2 schema (read-only compat)
    econ = {
        "engine_version": prec["engine_version"],
        "synthetic_data": True,
        "scenario_version": prec["scenario_version"],
        "preset": prec["preset"],
        "shock_name": prec["shock_name"],
        "master_seed": int(prec["master_seed"]),
        "input_digest": prec["input_digest"],
        "strategy_map": dict(sorted(prec["strategy_map"].items())),
        "welfare_fen": int(prec["welfare_fen"]),
        "completed_task_value_fen": int(prec["completed_task_value_fen"]),
        "friction_fen": int(prec["friction_fen"]),
        "welfare_identity_ok": bool(prec["welfare_identity_ok"]),
        "conservation_ok": bool(prec["conservation_ok"]),
        "early_entry_violation_count": int(prec["early_entry_violation_count"]),
        "terminal_drain": prec["terminal_drain"],
        "by_side": prec["by_side"],
        "by_contract": prec["by_contract"],
        "agents": prec["agents"],
        "lots": prec["lots"],
        "trades": prec["trades"],
    }
    rec_dig = {
        "engine_version": prec["engine_version"],
        "scenario_version": prec["scenario_version"],
        "run_key": prec["run_key"],
        "experiment": prec["experiment"],
        "shock_name": prec["shock_name"],
        "master_seed": int(prec["master_seed"]),
        "preset": prec["preset"],
        "arm_id": prec["arm_id"],
        "bg_buyer": prec["bg_buyer"],
        "bg_seller": prec["bg_seller"],
        "target_buyer_id": prec["target_buyer_id"],
        "target_buyer_strategy": prec["target_buyer_strategy"],
        "target_seller_id": prec["target_seller_id"],
        "target_seller_strategy": prec["target_seller_strategy"],
        "strategy_map": dict(sorted(prec["strategy_map"].items())),
        "input_digest": prec["input_digest"],
        "result_digest": prec["result_digest"],
        "welfare_fen": int(prec["welfare_fen"]),
        "completed_task_value_fen": int(prec["completed_task_value_fen"]),
        "friction_fen": int(prec["friction_fen"]),
        "early_entry_violation_count": int(prec["early_entry_violation_count"]),
        "terminal_drain": prec["terminal_drain"],
        "by_side": prec["by_side"],
        "market_metrics": prec["market_metrics"],
        "by_contract": prec["by_contract"],
        "agents": prec["agents"],
        "lots": prec["lots"],
        "trades": prec["trades"],
        "markdown_events": prec["markdown_events"],
    }
    return canonical_sha256(econ), canonical_sha256(rec_dig)


def _independent_bootstrap(
    vals: list[int], *, seed_parts: tuple[Any, ...], n_resamples: int = 2000
) -> dict[str, Any]:
    n = len(vals)
    seed1 = int.from_bytes(hashlib.sha256("|".join(str(x) for x in seed_parts).encode("utf-8")).digest()[:8], "big")
    seed2 = int.from_bytes(hashlib.sha256(f"{seed1}|paired_bootstrap|diff_fen|{n}".encode("utf-8")).digest()[:8], "big")
    rng = random.Random(seed2)
    boot_means = []
    for _ in range(n_resamples):
        s = 0
        for _ in range(n):
            s += vals[rng.randrange(n)]
        boot_means.append(s / n)
    boot_means.sort()
    sv = sorted(vals)
    mid = n // 2
    med = float(sv[mid]) if n % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0
    p10_idx = max(0, min(n - 1, int(math.floor(0.10 * (n - 1)))))
    return {
        "n": n,
        "mean": round(sum(vals) / n, 2),
        "median": round(med, 2),
        "p10": sv[p10_idx],
        "ci95_low": round(boot_means[int(0.025 * (n_resamples - 1))], 2),
        "ci95_high": round(boot_means[int(0.975 * (n_resamples - 1))], 2),
        "wins": sum(1 for v in vals if v > 0),
        "ties": sum(1 for v in vals if v == 0),
        "losses": sum(1 for v in vals if v < 0),
    }


def _independent_bootstrap_v04(
    vals: list[int],
    *,
    n_resamples: int = 10000,
    ci_lo_idx: int = 249,
    ci_hi_idx: int = 9749,
    divisor: float = 1.0,
) -> dict[str, Any]:
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": None, "median": None, "p10": None, "ci95_low": None, "ci95_high": None, "ci99_low": None, "ci99_high": None, "wins": 0, "ties": 0, "losses": 0}
    rng = random.Random(20261231)
    boot_means = []
    denom = float(n) * float(divisor)
    for _ in range(n_resamples):
        s = 0
        for _ in range(n):
            s += vals[rng.randrange(n)]
        boot_means.append(s / denom)
    boot_means.sort()
    sv = sorted(v / float(divisor) for v in vals)
    mid = n // 2
    med = float(sv[mid]) if n % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0
    p10_idx = max(0, min(n - 1, int(math.floor(0.10 * (n - 1)))))
    out: dict[str, Any] = {
        "n": n,
        "mean": round(sum(vals) / denom, 2),
        "median": round(med, 2),
        "p10": round(sv[p10_idx], 2) if divisor != 1.0 else int(sv[p10_idx]),
        "ci95_low": round(boot_means[ci_lo_idx], 2),
        "ci95_high": round(boot_means[ci_hi_idx], 2),
        "wins": sum(1 for v in vals if v > 0),
        "ties": sum(1 for v in vals if v == 0),
        "losses": sum(1 for v in vals if v < 0),
    }
    if n_resamples == 10000:
        out["ci99_low"] = round(boot_means[49], 2)
        out["ci99_high"] = round(boot_means[9949], 2)
    return out


def _expand_protocol_seeds(spec: Any) -> list[int]:
    if isinstance(spec, list):
        return [int(x) for x in spec]
    if isinstance(spec, dict):
        s0 = int(spec["start"])
        s1 = int(spec["end"])
        cnt = int(spec.get("count", s1 - s0 + 1))
        out = list(range(s0, s1 + 1))
        if len(out) != cnt:
            raise ValueError(f"Protocol seed range count mismatch: {s0}..{s1} != {cnt}")
        return out
    raise ValueError(f"Unsupported protocol seeds spec: {spec!r}")


def _reference_digest(rows: list[list[Any]]) -> str:
    body = json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def verify_batch_dir(
    batch_dir: Path,
    *,
    expected_min_runs: int | None = None,
    protocol_spec: dict[str, Any] | None = None,
    expected_code_fingerprint: str | None = None,
    expected_engine_version: str | None = None,
    world_cache: dict[tuple[Any, ...], Any] | None = None,
) -> dict[str, Any]:
    """Independently verify all batch files, dynamic CSVs, primary copies, DiD, report.md, and digests."""
    errors: list[str] = []
    compat_notes: list[str] = []
    w_cache = world_cache if world_cache is not None else {}

    for fname in REQUIRED_BATCH_FILES:
        if not (batch_dir / fname).exists():
            errors.append(f"Missing required artifact file: {fname}")
    if errors:
        return {
            "batch_dir": str(batch_dir),
            "batch_id": batch_dir.name,
            "engine_version": None,
            "code_fingerprint": None,
            "runs_verified": 0,
            "errors": errors,
            "compatibility_limitations": compat_notes,
            "ok": False,
        }

    try:
        manifest = _strict_json_loads((batch_dir / "manifest.json").read_text(encoding="utf-8"))
        config_snap = _strict_json_loads((batch_dir / "config_snapshot.json").read_text(encoding="utf-8"))
        progress = _strict_json_loads((batch_dir / "progress.json").read_text(encoding="utf-8"))
        summary = _strict_json_loads((batch_dir / "summary.json").read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"Corrupt JSON, duplicate keys, or non-finite values in {batch_dir.name}: {exc}")
        return {"batch_dir": str(batch_dir), "batch_id": batch_dir.name, "errors": errors, "ok": False}

    for declared_f in manifest.get("files") or []:
        if not (batch_dir / str(declared_f)).exists():
            errors.append(f"Declared manifest file missing on disk: {declared_f}")

    # Strict engine_version consistency across ALL metadata files & protocol!
    m_ver = str(manifest.get("engine_version", ""))
    c_ver = str(config_snap.get("engine_version", ""))
    p_ver = str(progress.get("engine_version", ""))
    s_ver = str(summary.get("engine_version", ""))
    if not m_ver or len({m_ver, c_ver, p_ver, s_ver}) != 1:
        errors.append(
            f"engine_version mismatch across batch files: manifest={m_ver!r} config={c_ver!r} progress={p_ver!r} summary={s_ver!r}"
        )
    if expected_engine_version is not None and m_ver != expected_engine_version:
        errors.append(f"engine_version mismatch vs expected: expected={expected_engine_version!r} actual={m_ver!r}")
    is_v041 = (m_ver >= "0.4.1")
    if is_v041:
        if progress.get("progress_schema_version") != PROGRESS_SCHEMA_VERSION:
            errors.append(
                f"v0.4.1 batch missing/wrong progress_schema_version: expected={PROGRESS_SCHEMA_VERSION!r} actual={progress.get('progress_schema_version')!r}"
            )
    else:
        compat_notes.append(f"Read-only legacy format (engine_version={m_ver}): opportunity_events/order_intervals unavailable in progress.json")

    # Strict code_fingerprint consistency
    m_fp = manifest.get("code_fingerprint")
    s_fp = summary.get("code_fingerprint")
    p_fp = progress.get("code_fingerprint")
    if not m_fp or m_fp != s_fp or m_fp != p_fp:
        errors.append(f"code_fingerprint mismatch across files: manifest={m_fp} summary={s_fp} progress={p_fp}")
    if expected_code_fingerprint is not None and m_fp != expected_code_fingerprint:
        errors.append(f"code_fingerprint mismatch vs expected: expected={expected_code_fingerprint} actual={m_fp}")

    report_md = (batch_dir / "report.md").read_text(encoding="utf-8")
    runs = _read_csv(batch_dir / "runs.csv")
    agents = _read_csv(batch_dir / "agents.csv")
    lots = _read_csv(batch_dir / "lots.csv")
    trades = _read_csv(batch_dir / "trades.csv")
    md_events = _read_csv(batch_dir / "markdown_events.csv")
    paired = _read_csv(batch_dir / "paired_diffs.csv")

    mode = str(config_snap["mode"])
    preset = str(config_snap["preset"])
    shocks = list(config_snap["shocks"])
    seeds = [int(s) for s in config_snap["seeds"]]
    experiments = list(config_snap["experiments"])
    include_ablations = bool(config_snap["include_ablations"])
    bootstrap_resamples = int(config_snap.get("bootstrap_resamples", 2000))
    scenarios_cfg = config_snap["scenarios_config"]
    market_mode = str(config_snap.get("market_mode", scenarios_cfg.get("market_mode", "LEGACY")))
    scenario_ver = str(config_snap.get("scenario_version", scenarios_cfg.get("config_version", "")))
    cfg_digest_for_cache = canonical_sha256(scenarios_cfg)

    if protocol_spec is not None:
        exp_mm = str(protocol_spec.get("market_mode", "LEGACY"))
        if market_mode != exp_mm:
            errors.append(f"Protocol market_mode mismatch: expected={exp_mm} actual={market_mode}")
        if protocol_spec.get("mode") and mode != str(protocol_spec["mode"]):
            errors.append(f"Protocol mode mismatch: expected={protocol_spec['mode']} actual={mode}")
        if protocol_spec.get("preset") and preset != str(protocol_spec["preset"]):
            errors.append(f"Protocol preset mismatch: expected={protocol_spec['preset']} actual={preset}")
        if protocol_spec.get("shocks") and shocks != list(protocol_spec["shocks"]):
            errors.append(f"Protocol shocks mismatch: expected={protocol_spec['shocks']} actual={shocks}")
        if "seeds" in protocol_spec:
            exp_seeds = _expand_protocol_seeds(protocol_spec["seeds"])
            if seeds != exp_seeds:
                errors.append(f"Protocol seeds mismatch: expected n={len(exp_seeds)} actual n={len(seeds)}")
        if protocol_spec.get("experiments") and experiments != list(protocol_spec["experiments"]):
            errors.append(f"Protocol experiments mismatch: expected={protocol_spec['experiments']} actual={experiments}")
        if "include_ablations" in protocol_spec and include_ablations != bool(protocol_spec["include_ablations"]):
            errors.append(f"Protocol include_ablations mismatch: expected={protocol_spec['include_ablations']} actual={include_ablations}")
        if protocol_spec.get("expected_runs") is not None:
            expected_min_runs = int(protocol_spec["expected_runs"])
        if protocol_spec.get("scenario_version") and scenario_ver != str(protocol_spec["scenario_version"]):
            errors.append(f"Protocol scenario_version mismatch: expected={protocol_spec['scenario_version']} actual={scenario_ver}")
        if protocol_spec.get("strategy_params_version") and config_snap.get("strategy_params_version") != str(protocol_spec["strategy_params_version"]):
            errors.append(
                f"Protocol strategy_params_version mismatch: expected={protocol_spec['strategy_params_version']} "
                f"actual={config_snap.get('strategy_params_version')}"
            )

    econ_cfg = {k: v for k, v in config_snap.items() if k != "batch_id"}
    expected_cfg_digest = canonical_sha256(econ_cfg)
    if manifest.get("config_digest") != expected_cfg_digest or summary.get("config_digest") != expected_cfg_digest or progress.get("config_digest") != expected_cfg_digest:
        errors.append(f"config_digest mismatch: expected={expected_cfg_digest} manifest={manifest.get('config_digest')}")

    # 1. Independently expand plan (NEVER calling experiment.build_experiment_jobs!)
    jobs_by_key = _ind_expand_plan(
        preset=preset,
        shocks=shocks,
        seeds=seeds,
        experiments=experiments,
        include_ablations=include_ablations,
        scenarios_cfg=scenarios_cfg,
        market_mode=market_mode,
    )
    expected_keys = set(jobs_by_key.keys())

    if protocol_spec is not None and protocol_spec.get("arms"):
        actual_arms = sorted({j["arm_id"] for j in jobs_by_key.values()})
        expected_arms = sorted(str(a) for a in protocol_spec["arms"])
        if actual_arms != expected_arms:
            errors.append(f"Protocol arms mismatch: expected={expected_arms} actual={actual_arms}")
    if expected_min_runs is not None and len(expected_keys) != expected_min_runs:
        errors.append(f"Expected plan size {expected_min_runs}, got {len(expected_keys)}")

    if int(manifest.get("total_jobs", -1)) != len(expected_keys) or int(manifest.get("completed_jobs", -1)) != len(expected_keys):
        errors.append(f"manifest job counts mismatch: total={manifest.get('total_jobs')} completed={manifest.get('completed_jobs')} expected={len(expected_keys)}")
    if int(manifest.get("failed_jobs", -1)) != 0 or int(manifest.get("missing_jobs", -1)) != 0:
        errors.append(f"manifest failed_jobs={manifest.get('failed_jobs')} missing_jobs={manifest.get('missing_jobs')}")
    if int(manifest.get("early_entry_violation_total", -1)) != 0:
        errors.append(f"manifest early_entry_violation_total={manifest.get('early_entry_violation_total')}")

    prog_completed = progress.get("completed_runs") or {}
    if int(progress.get("completed_count", -1)) != len(prog_completed) or int(progress.get("completed_count", -1)) != len(expected_keys):
        errors.append(
            f"progress.json completed_count mismatch: declared={progress.get('completed_count')} "
            f"actual_len={len(prog_completed)} expected={len(expected_keys)}"
        )
    if int(progress.get("failed_count", -1)) != 0 or len(progress.get("failed_runs") or {}) != 0:
        errors.append(f"progress.json failed_count={progress.get('failed_count')} failed_runs={len(progress.get('failed_runs') or {})}")

    actual_run_keys_list = [r["run_key"] for r in runs]
    actual_run_keys = set(actual_run_keys_list)
    if len(actual_run_keys_list) != len(actual_run_keys):
        dups = [k for k, c in Counter(actual_run_keys_list).items() if c > 1]
        errors.append(f"Duplicate run_key in runs.csv: {dups[:5]}")
    if actual_run_keys != expected_keys:
        errors.append(
            f"runs.csv key mismatch: missing={sorted(expected_keys - actual_run_keys)[:5]}, "
            f"extra={sorted(actual_run_keys - expected_keys)[:5]}"
        )
    if set(prog_completed.keys()) != expected_keys:
        errors.append("progress.json completed_runs key set does not match expected plan")

    # 2. Independently generate & cache every WorldBlueprint (+ Group D intervention)
    world_blueprints: dict[tuple[str, str, int, str], Any] = {}
    for job in jobs_by_key.values():
        env_n = job["env_name"]
        sh = job["shock_name"]
        sd = job["master_seed"]
        tb_k = job["target_buyer_id"] or "" if env_n == "D1_WRONG_PRIOR" else ""
        w_local = (env_n, sh, sd, tb_k)
        if w_local in world_blueprints:
            continue
        base_ckey = (market_mode, cfg_digest_for_cache, preset, sh, sd, "", "")
        if base_ckey not in w_cache:
            w_cache[base_ckey] = generate_world_blueprint(
                preset=preset, shock_name=sh, master_seed=sd, config=scenarios_cfg, market_mode=market_mode
            )
        if env_n in ("", "NONE", "D0_BASE", "D4_SELLER_RETURN"):
            world_blueprints[w_local] = w_cache[base_ckey]
        else:
            full_ckey = (market_mode, cfg_digest_for_cache, preset, sh, sd, env_n, tb_k)
            if full_ckey not in w_cache:
                w_cache[full_ckey] = apply_world_intervention(
                    w_cache[base_ckey], env_name=env_n, target_buyer_id=(job["target_buyer_id"] if env_n == "D1_WRONG_PRIOR" else None)
                )
            world_blueprints[w_local] = w_cache[full_ckey]

    def _job_bp(job: dict[str, Any]) -> Any:
        env_n = job["env_name"]
        tb_k = job["target_buyer_id"] or "" if env_n == "D1_WRONG_PRIOR" else ""
        return world_blueprints[(env_n, job["shock_name"], job["master_seed"], tb_k)]

    # 3. Verify runs.csv & progress.json records
    runs_by_key: dict[str, dict[str, str]] = {}
    for r in runs:
        rk = r["run_key"]
        runs_by_key[rk] = r
        job = jobs_by_key.get(rk)
        if job is None:
            continue
        bp = _job_bp(job)
        if r["input_digest"] != bp.input_digest:
            errors.append(f"runs.csv[{rk}].input_digest mismatch vs independent WorldBlueprint")
        if r["conservation_ok"] != "True" or r["welfare_identity_ok"] != "True":
            errors.append(f"runs.csv[{rk}] conservation/welfare flag False")
        if int(r["early_entry_violation_count"]) != 0:
            errors.append(f"runs.csv[{rk}] early_entry_violation_count={r['early_entry_violation_count']}")
        if (
            int(r["open_sell_orders_end"]) != 0
            or int(r["open_buy_orders_end"]) != 0
            or int(r["pending_settlements_end"]) != 0
            or int(r["total_frozen_fen_end"]) != 0
        ):
            errors.append(f"runs.csv[{rk}] failed terminal drain")
        if int(r["tasks_total"]) != len(bp.tasks):
            errors.append(f"runs.csv[{rk}].tasks_total={r['tasks_total']} != blueprint tasks={len(bp.tasks)}")
        # Verify in_trading + post_close == tasks_completed & task_value!
        if "in_trading_tasks_completed" in r and "post_close_tasks_completed" in r and r["in_trading_tasks_completed"] != "":
            in_tc = int(r["in_trading_tasks_completed"])
            post_tc = int(r["post_close_tasks_completed"])
            if in_tc < 0 or post_tc < 0 or (in_tc + post_tc) != int(r["tasks_completed"]):
                errors.append(
                    f"runs.csv[{rk}] in_trading({in_tc}) + post_close({post_tc}) != tasks_completed({r['tasks_completed']})"
                )
            in_tv = int(r["in_trading_task_value_fen"])
            post_tv = int(r["post_close_task_value_fen"])
            if in_tv < 0 or post_tv < 0 or (in_tv + post_tv) != int(r["completed_task_value_fen"]):
                errors.append(
                    f"runs.csv[{rk}] in_trading_val({in_tv}) + post_close_val({post_tv}) != completed_task_value_fen({r['completed_task_value_fen']})"
                )
        w_sum = (
            int(r["weekly_seller_self_bp"])
            + int(r["weekly_buyer_task_bp"])
            + int(r["weekly_shortage_loss_bp"])
            + int(r["weekly_expired_bp"])
        )
        if w_sum != int(r["weekly_initial_native_bp"]):
            errors.append(f"runs.csv[{rk}] WEEKLY physical mismatch: {w_sum} != {r['weekly_initial_native_bp']}")
        f_sum = (
            int(r["fixed_seller_self_pts"])
            + int(r["fixed_buyer_task_pts"])
            + int(r["fixed_shortage_loss_pts"])
            + int(r["fixed_expired_pts"])
        )
        if f_sum != int(r["fixed_initial_native_pts"]):
            errors.append(f"runs.csv[{rk}] FIXED physical mismatch: {f_sum} != {r['fixed_initial_native_pts']}")

        prec = prog_completed.get(rk)
        if prec is not None:
            if str(prec.get("engine_version", "")) != m_ver:
                errors.append(f"progress.json[{rk}].engine_version={prec.get('engine_version')!r} != {m_ver!r}")
            try:
                recomp_dig, recomp_rec_dig = _recompute_digests_compat(prec, is_v041=is_v041)
            except Exception as exc:
                errors.append(f"progress.json[{rk}] digest recomputation failed: {exc}")
            else:
                if recomp_dig != r["result_digest"] or recomp_dig != prec.get("result_digest"):
                    errors.append(f"result_digest mismatch on {rk}: recomp={recomp_dig[:12]} csv={r['result_digest'][:12]}")
                if prec.get("record_integrity_digest") != recomp_rec_dig:
                    errors.append(
                        f"record_integrity_digest mismatch on {rk}: recomp={recomp_rec_dig[:12]} "
                        f"saved={str(prec.get('record_integrity_digest'))[:12]}"
                    )

    # 4. Verify agents.csv PK, strategy map (incl. D2 forced overrides!), personal U_i, and two-sided sums == W
    expected_agent_keys: set[tuple[str, str]] = set()
    for rk, job in jobs_by_key.items():
        bp = _job_bp(job)
        for a in bp.agents:
            expected_agent_keys.add((rk, a.agent_id))

    agents_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    agent_map: dict[tuple[str, str], dict[str, str]] = {}
    dup_agent_keys: list[tuple[str, str]] = []
    for a in agents:
        ak = (a["run_key"], a["agent_id"])
        if ak in agent_map:
            dup_agent_keys.append(ak)
        agent_map[ak] = a
        agents_by_run[a["run_key"]].append(a)
    if dup_agent_keys:
        errors.append(f"Duplicate (run_key, agent_id) in agents.csv: {dup_agent_keys[:5]}")
    if set(agent_map.keys()) != expected_agent_keys:
        errors.append(
            f"agents.csv PK mismatch: missing={len(expected_agent_keys - set(agent_map.keys()))}, "
            f"extra={len(set(agent_map.keys()) - expected_agent_keys)}"
        )

    world_agent_task_counts: dict[int, Counter[str]] = {}
    for bp in world_blueprints.values():
        bid = id(bp)
        if bid not in world_agent_task_counts:
            cnts: Counter[str] = Counter()
            for tsk in bp.tasks:
                cnts[tsk.agent_id] += 1
            world_agent_task_counts[bid] = cnts

    for (rk, aid), a in agent_map.items():
        job = jobs_by_key.get(rk)
        if job is None:
            continue
        bp = _job_bp(job)
        bp_a = next((x for x in bp.agents if x.agent_id == aid), None)
        if bp_a is None:
            errors.append(f"Orphan agent {rk}/{aid}")
            continue
        interv = bp.metadata.get("intervention") if isinstance(bp.metadata, dict) else None
        forced = dict(interv.get("forced_strategy_overrides", {})) if isinstance(interv, dict) else {}
        exp_code = job["bg_buyer"] if bp_a.side == "BUYER" else job["bg_seller"]
        if job["target_buyer_id"] == aid and job["target_buyer_strategy"]:
            exp_code = job["target_buyer_strategy"]
        if job["target_seller_id"] == aid and job["target_seller_strategy"]:
            exp_code = job["target_seller_strategy"]
        if aid in forced:
            exp_code = str(forced[aid])
        exp_strat_name = build_strategy(exp_code).name
        if a["strategy"] != exp_strat_name:
            errors.append(f"agents.csv[{rk}/{aid}].strategy={a['strategy']} != expected {exp_strat_name}")

        exp_tasks_tot = int(world_agent_task_counts[id(bp)][aid])
        if int(a["tasks_total"]) != exp_tasks_tot:
            errors.append(f"agents.csv[{rk}/{aid}].tasks_total={a['tasks_total']} != blueprint {exp_tasks_tot}")
        if int(a["tasks_completed"]) < 0 or int(a["tasks_completed"]) > exp_tasks_tot:
            errors.append(f"agents.csv[{rk}/{aid}].tasks_completed out of range")
        if "in_trading_tasks_completed" in a and "post_close_tasks_completed" in a and a["in_trading_tasks_completed"] != "":
            if int(a["in_trading_tasks_completed"]) + int(a["post_close_tasks_completed"]) != int(a["tasks_completed"]):
                errors.append(f"agents.csv[{rk}/{aid}] in_trading + post_close != tasks_completed")
            if int(a["in_trading_task_value_fen"]) + int(a["post_close_task_value_fen"]) != int(a["completed_task_value_fen"]):
                errors.append(f"agents.csv[{rk}/{aid}] in_trading_val + post_close_val != completed_task_value_fen")

        init_c = int(a["initial_cash_fen"])
        fin_a = int(a["final_available_fen"])
        fin_f = int(a["final_frozen_fen"])
        comp_v = int(a["completed_task_value_fen"])
        fric = int(a["friction_fen"])
        u_calc = (fin_a + fin_f - init_c) + comp_v - fric
        if init_c != int(bp_a.initial_cash_fen):
            errors.append(f"agents.csv[{rk}/{aid}].initial_cash_fen mismatch")
        if fin_f != 0:
            errors.append(f"agents.csv[{rk}/{aid}] non-zero final_frozen_fen={fin_f}")
        if u_calc != int(a["net_utility_fen"]):
            errors.append(f"agents.csv[{rk}/{aid}] utility mismatch: calc={u_calc} csv={a['net_utility_fen']}")
        if int(a["early_action_violations"]) != 0:
            errors.append(f"agents.csv[{rk}/{aid}] early_action_violations={a['early_action_violations']}")
        if a["first_trade_action_s"] and int(a["first_trade_action_s"]) < int(bp_a.entry_time_s):
            errors.append(f"agents.csv[{rk}/{aid}] first_trade_action_s < entry_time_s")
        delay_s = int(interv.get("buyer_order_delay_s", 0)) if isinstance(interv, dict) else 0
        if delay_s > 0 and bp_a.side == "BUYER" and a["first_trade_action_s"]:
            if int(a["first_trade_action_s"]) < int(bp_a.entry_time_s) + delay_s:
                errors.append(f"agents.csv[{rk}/{aid}] violated buyer_order_delay_s={delay_s}")

    for rk, r in runs_by_key.items():
        alist = agents_by_run[rk]
        b_sum = sum(int(a["net_utility_fen"]) for a in alist if a["side"] == "BUYER")
        s_sum = sum(int(a["net_utility_fen"]) for a in alist if a["side"] == "SELLER")
        comp_sum = sum(int(a["completed_task_value_fen"]) for a in alist)
        fric_sum = sum(int(a["friction_fen"]) for a in alist)
        tasks_comp_sum = sum(int(a["tasks_completed"]) for a in alist)
        tasks_tot_sum = sum(int(a["tasks_total"]) for a in alist)
        w_run = int(r["welfare_fen"])
        if b_sum + s_sum != w_run or comp_sum - fric_sum != w_run:
            errors.append(f"runs.csv[{rk}] welfare mismatch: b+s={b_sum+s_sum} comp-fric={comp_sum-fric_sum} w={w_run}")
        if b_sum != int(r["buyer_utility_sum_fen"]) or s_sum != int(r["seller_utility_sum_fen"]):
            errors.append(f"runs.csv[{rk}] buyer/seller sum mismatch")
        if tasks_comp_sum != int(r["tasks_completed"]):
            errors.append(f"runs.csv[{rk}].tasks_completed={r['tasks_completed']} != sum(agents)={tasks_comp_sum}")
        if tasks_tot_sum != int(r["tasks_total"]):
            errors.append(f"runs.csv[{rk}].tasks_total={r['tasks_total']} != sum(agents)={tasks_tot_sum}")
        if "in_trading_tasks_completed" in r and r["in_trading_tasks_completed"] != "":
            ag_in = sum(int(a["in_trading_tasks_completed"]) for a in alist)
            ag_post = sum(int(a["post_close_tasks_completed"]) for a in alist)
            if ag_in != int(r["in_trading_tasks_completed"]) or ag_post != int(r["post_close_tasks_completed"]):
                errors.append(f"runs.csv[{rk}] in_trading/post_close tasks != sum(agents)")

    # 5. Verify lots.csv PK & physical conservation
    expected_lot_keys: set[tuple[str, str]] = set()
    for rk, job in jobs_by_key.items():
        bp = _job_bp(job)
        for a in bp.agents:
            for lot in a.initial_lots:
                expected_lot_keys.add((rk, lot.lot_id))

    lots_map: dict[tuple[str, str], dict[str, str]] = {}
    lots_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    dup_lot_keys: list[tuple[str, str]] = []
    for l in lots:
        lk = (l["run_key"], l["lot_id"])
        if lk in lots_map:
            dup_lot_keys.append(lk)
        lots_map[lk] = l
        lots_by_run[l["run_key"]].append(l)
    if dup_lot_keys:
        errors.append(f"Duplicate (run_key, lot_id) in lots.csv: {dup_lot_keys[:5]}")
    if set(lots_map.keys()) != expected_lot_keys:
        errors.append(
            f"lots.csv PK mismatch: missing={len(expected_lot_keys - set(lots_map.keys()))}, "
            f"extra={len(set(lots_map.keys()) - expected_lot_keys)}"
        )
    for (rk, lid), l in lots_map.items():
        init_u = int(l["initial_units"])
        parts = (
            int(l["seller_self_consumed_units"]),
            int(l["buyer_task_consumed_units"]),
            int(l["shortage_external_loss_units"]),
            int(l["expired_units"]),
        )
        if any(x < 0 for x in parts) or sum(parts) != init_u:
            errors.append(f"lots.csv[{rk}/{lid}] conservation failed: init={init_u} parts={parts}")

    for rk, r in runs_by_key.items():
        llist = lots_by_run[rk]
        for ctype, pref, unit_suf in (("WEEKLY", "weekly", "bp"), ("FIXED", "fixed", "pts")):
            cl = [l for l in llist if l["contract_type"] == ctype]
            if sum(int(l["initial_units"]) for l in cl) != int(r[f"{pref}_initial_native_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} initial_units != runs.csv")
            if sum(int(l["seller_self_consumed_units"]) for l in cl) != int(r[f"{pref}_seller_self_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} seller_self != runs.csv")
            if sum(int(l["buyer_task_consumed_units"]) for l in cl) != int(r[f"{pref}_buyer_task_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} buyer_task != runs.csv")
            if sum(int(l["shortage_external_loss_units"]) for l in cl) != int(r[f"{pref}_shortage_loss_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} shortage != runs.csv")
            if sum(int(l["expired_units"]) for l in cl) != int(r[f"{pref}_expired_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} expired != runs.csv")
        lot_tv = sum(int(l["seller_self_task_value_fen"]) + int(l["buyer_task_value_fen"]) for l in llist)
        if lot_tv != int(r["completed_task_value_fen"]):
            errors.append(f"lots.csv[{rk}] task value sum {lot_tv} != runs.csv {r['completed_task_value_fen']}")

    # 6. Verify trades.csv bi-directionally against progress.json, runs.csv, lots.csv, agents.csv
    expected_trade_keys: set[tuple[str, str]] = set()
    raw_trades_map: dict[tuple[str, str], dict[str, Any]] = {}
    for rk, prec in prog_completed.items():
        for t in prec.get("trades", []):
            tk = (rk, str(t["trade_id"]))
            expected_trade_keys.add(tk)
            raw_trades_map[tk] = t

    trades_map: dict[tuple[str, str], dict[str, str]] = {}
    trades_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    dup_trade_keys: list[tuple[str, str]] = []
    for t in trades:
        tk = (t["run_key"], t["trade_id"])
        if tk in trades_map:
            dup_trade_keys.append(tk)
        trades_map[tk] = t
        trades_by_run[t["run_key"]].append(t)

    if dup_trade_keys:
        errors.append(f"Duplicate (run_key, trade_id) in trades.csv: {dup_trade_keys[:5]}")
    if set(trades_map.keys()) != expected_trade_keys:
        errors.append(
            f"trades.csv PK mismatch vs raw run records: missing={len(expected_trade_keys - set(trades_map.keys()))}, "
            f"extra={len(set(trades_map.keys()) - expected_trade_keys)}"
        )

    for rk, r in runs_by_key.items():
        tlist = trades_by_run[rk]
        if len(tlist) != int(r["locked_count"]):
            errors.append(f"trades.csv[{rk}] row count {len(tlist)} != runs.csv locked_count {r['locked_count']}")
        settled_t = [t for t in tlist if t["status"] == "SETTLED"]
        if len(settled_t) != int(r["settled_count"]):
            errors.append(f"trades.csv[{rk}] settled count {len(settled_t)} != runs.csv {r['settled_count']}")
        vol = sum(int(t["actual_paid_fen"]) for t in settled_t)
        if vol != int(r["settled_volume_fen"]):
            errors.append(f"trades.csv[{rk}] settled volume {vol} != runs.csv {r['settled_volume_fen']}")

        if "unique_locked_lots_count" in r and r["unique_locked_lots_count"] != "":
            if len({t["lot_id"] for t in tlist}) != int(r["unique_locked_lots_count"]):
                errors.append(f"runs.csv[{rk}].unique_locked_lots_count mismatch vs trades.csv")
            if len({t["lot_id"] for t in settled_t}) != int(r["unique_settled_lots_count"]):
                errors.append(f"runs.csv[{rk}].unique_settled_lots_count mismatch vs trades.csv")
            if len({t["buyer_user_id"] for t in tlist}) != int(r["unique_locked_buyers_count"]):
                errors.append(f"runs.csv[{rk}].unique_locked_buyers_count mismatch vs trades.csv")
            if len({t["buyer_user_id"] for t in settled_t}) != int(r["unique_settled_buyers_count"]):
                errors.append(f"runs.csv[{rk}].unique_settled_buyers_count mismatch vs trades.csv")

        settled_lot_seen: set[str] = set()
        t_b_cnt: Counter[str] = Counter()
        t_s_cnt: Counter[str] = Counter()
        t_b_fric: Counter[str] = Counter()
        for t in tlist:
            tid = t["trade_id"]
            lid = t["lot_id"]
            lrow = lots_map.get((rk, lid))
            if lrow is None:
                errors.append(f"trades.csv[{rk}/{tid}] orphan lot_id={lid}")
                continue
            if t["seller_user_id"] != lrow["seller_user_id"]:
                errors.append(f"trades.csv[{rk}/{tid}] seller mismatch")
            rt = raw_trades_map.get((rk, tid))
            if rt is not None:
                if int(t["locked_at_s"]) != int(rt["locked_at_s"]):
                    errors.append(f"trades.csv[{rk}/{tid}].locked_at_s={t['locked_at_s']} != progress {rt['locked_at_s']}")
                if int(t["delivery_deadline_at_s"]) != int(rt["delivery_deadline_at_s"]):
                    errors.append(f"trades.csv[{rk}/{tid}].delivery_deadline_at_s mismatch")
                if int(t["price_fen"]) != int(rt["price_fen"]) or str(t["status"]) != str(rt["status"]):
                    errors.append(f"trades.csv[{rk}/{tid}] price/status mismatch")
            locked_s = int(t["locked_at_s"])
            dl_s = int(t["delivery_deadline_at_s"])
            b_ag = agent_map.get((rk, t["buyer_user_id"]))
            s_ag = agent_map.get((rk, t["seller_user_id"]))
            if locked_s > dl_s:
                errors.append(f"trades.csv[{rk}/{tid}] locked_at_s > delivery_deadline_at_s")
            if b_ag is not None and locked_s < int(b_ag["entry_time_s"]):
                errors.append(f"trades.csv[{rk}/{tid}] locked_at_s < buyer entry_time_s")
            if s_ag is not None and locked_s < int(s_ag["entry_time_s"]):
                errors.append(f"trades.csv[{rk}/{tid}] locked_at_s < seller entry_time_s")
            if t["status"] == "SETTLED":
                if lid in settled_lot_seen:
                    errors.append(f"trades.csv[{rk}/{tid}] lot {lid} has multiple SETTLED trades")
                settled_lot_seen.add(lid)
                if t["buyer_user_id"] != lrow["buyer_user_id"] or tid != lrow["settled_trade_id"]:
                    errors.append(f"trades.csv[{rk}/{tid}] settled buyer/trade mismatch vs lots.csv")
                if int(t["actual_paid_fen"]) != int(t["price_fen"]) or int(t["actual_paid_fen"]) != int(lrow["actual_paid_fen"]):
                    errors.append(f"trades.csv[{rk}/{tid}] actual_paid_fen mismatch")
                if (
                    int(t["buyer_task_consumed_units"]) != int(lrow["buyer_task_consumed_units"])
                    or int(t["buyer_task_value_fen"]) != int(lrow["buyer_task_value_fen"])
                    or int(t["buyer_expired_units"]) != int(lrow["expired_units"])
                    or int(t["expired_units"]) != int(lrow["expired_units"])
                ):
                    errors.append(f"trades.csv[{rk}/{tid}] settled consumption/expiry mismatch vs lots.csv")
                t_b_cnt[t["buyer_user_id"]] += 1
                t_s_cnt[t["seller_user_id"]] += 1
                t_b_fric[t["buyer_user_id"]] += int(t["buyer_friction_fen"])
            else:
                for zf in (
                    "actual_paid_fen", "actual_delivered_units", "buyer_friction_fen",
                    "buyer_task_consumed_units", "buyer_tasks_completed",
                    "buyer_task_value_fen", "buyer_expired_units", "expired_units",
                ):
                    if int(t[zf]) != 0:
                        errors.append(f"trades.csv[{rk}/{tid}] non-SETTLED ({t['status']}) has non-zero {zf}={t[zf]}")

        if tlist:
            max_off = max(int(t["locked_at_s"]) - int(t["market_start_s"]) for t in tlist)
            if r.get("latest_lock_offset_s", "") == "" or int(r["latest_lock_offset_s"]) != max_off:
                errors.append(f"runs.csv[{rk}].latest_lock_offset_s={r.get('latest_lock_offset_s')!r} != trades max={max_off}")
        elif r.get("latest_lock_offset_s", "") not in ("", "None"):
            errors.append(f"runs.csv[{rk}].latest_lock_offset_s non-empty when locked_count=0")

        for a in agents_by_run[rk]:
            aid = a["agent_id"]
            if int(a["settled_buys"]) != t_b_cnt[aid] or int(a["settled_sells"]) != t_s_cnt[aid]:
                errors.append(f"trades.csv vs agents.csv[{rk}/{aid}] settled counts mismatch")
            if a["side"] == "BUYER" and int(a["friction_fen"]) != t_b_fric[aid]:
                errors.append(f"trades.csv vs agents.csv[{rk}/{aid}] buyer friction mismatch")

    # 7. Verify markdown_events.csv
    expected_md_keys: set[tuple[str, str, int]] = set()
    for rk, prec in prog_completed.items():
        for m in prec.get("markdown_events", []):
            expected_md_keys.add((rk, str(m["order_id"]), int(m["triggered_at_s"])))

    md_map: dict[tuple[str, str, int], dict[str, str]] = {}
    md_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    dup_md_keys: list[tuple[str, str, int]] = []
    for m in md_events:
        mk = (m["run_key"], m["order_id"], int(m["triggered_at_s"]))
        if mk in md_map:
            dup_md_keys.append(mk)
        md_map[mk] = m
        md_by_run[m["run_key"]].append(m)
    if dup_md_keys:
        errors.append(f"Duplicate markdown_events.csv rows: {dup_md_keys[:5]}")
    if set(md_map.keys()) != expected_md_keys:
        errors.append("markdown_events.csv PK mismatch vs raw run records")

    for rk, r in runs_by_key.items():
        mlist = md_by_run[rk]
        if len(mlist) != int(r["markdown_triggered_count"]):
            errors.append(f"markdown_events.csv[{rk}] count {len(mlist)} != runs.csv {r['markdown_triggered_count']}")
        job = jobs_by_key.get(rk)
        for m in mlist:
            orig_p = int(m["original_ask_price_fen"])
            new_p = int(m["new_price_fen"])
            seller_row = agent_map.get((rk, m["seller_user_id"]))
            seller_strat = seller_row["strategy"] if seller_row else ""
            is_d60 = bool(job and job["target_seller_id"] == m["seller_user_id"] and job["target_seller_strategy"] == "S2_D60")
            exp_bps = 6000 if is_d60 else 7000
            exp_new = apply_discount_fen(orig_p, exp_bps)
            if seller_strat in ("S4_DYNAMIC", "S4_NOBOOK"):
                if not (exp_new <= new_p < orig_p):
                    errors.append(f"markdown_events.csv[{rk}/{m['order_id']}] S4 floor-clamped discount invalid")
            elif new_p != exp_new:
                errors.append(f"markdown_events.csv[{rk}/{m['order_id']}] fixed-point discount mismatch")

    # 8. INDEPENDENTLY VERIFY intraday_15m.csv AND shock_windows.csv FOR DYNAMIC BATCHES!
    intraday_rows_verified = 0
    shock_win_rows_verified = 0
    if market_mode == "DYNAMIC":
        intra_p = batch_dir / "intraday_15m.csv"
        sw_p = batch_dir / "shock_windows.csv"
        if not intra_p.exists():
            errors.append("DYNAMIC batch missing intraday_15m.csv")
        else:
            intra_rows = _read_csv(intra_p)
            intraday_rows_verified = len(intra_rows)
            expected_bin_keys: set[tuple[str, int]] = set()
            for rk, job in jobs_by_key.items():
                bp = _job_bp(job)
                nb = max(1, (max(900, int(bp.effective_trade_end_s) - int(bp.start_time_s)) + 899) // 900)
                if nb != 36:
                    errors.append(f"DYNAMIC run {rk} expected 36 15m bins, got {nb}")
                for bi in range(nb):
                    expected_bin_keys.add((rk, bi))
            intra_map: dict[tuple[str, int], dict[str, str]] = {}
            dup_intra: list[tuple[str, int]] = []
            for row in intra_rows:
                try:
                    bk = (row["run_key"], int(row["bin_index"]))
                except Exception as exc:
                    errors.append(f"intraday_15m.csv malformed bin_index: {row} ({exc})")
                    continue
                if bk in intra_map:
                    dup_intra.append(bk)
                intra_map[bk] = row
            if dup_intra:
                errors.append(f"Duplicate (run_key, bin_index) in intraday_15m.csv: {dup_intra[:5]}")
            if set(intra_map.keys()) != expected_bin_keys:
                errors.append(
                    f"intraday_15m.csv PK mismatch: missing={len(expected_bin_keys - set(intra_map.keys()))}, "
                    f"extra={len(set(intra_map.keys()) - expected_bin_keys)}"
                )

            # Recompute per-bin metrics independently from bp + trades.csv + opportunity_events + order_intervals!
            for rk, job in jobs_by_key.items():
                bp = _job_bp(job)
                r_meta = runs_by_key.get(rk)
                if r_meta is None:
                    continue
                tr_by_bi: dict[int, list[dict[str, str]]] = defaultdict(list)
                for t in trades_by_run[rk]:
                    bi_t = max(0, min(35, (int(t["locked_at_s"]) - int(bp.start_time_s)) // 900))
                    tr_by_bi[bi_t].append(t)

                prec = prog_completed.get(rk) or {}
                has_opps = "opportunity_events" in prec and isinstance(prec["opportunity_events"], list)
                has_ints = "order_intervals" in prec and isinstance(prec["order_intervals"], dict) and "sells" in prec["order_intervals"]
                if is_v041 and (not has_opps or not has_ints):
                    errors.append(f"v0.4.1 DYNAMIC run {rk} missing opportunity_events or order_intervals in progress.json")

                opps_by_bi: dict[int, list[list[Any]]] = defaultdict(list)
                if has_opps:
                    for ev in prec["opportunity_events"]:
                        bi_o = max(0, min(35, int(ev[1])))
                        opps_by_bi[bi_o].append(ev)

                sells_iv = prec["order_intervals"].get("sells", []) if has_ints else []
                buys_iv = prec["order_intervals"].get("buys", []) if has_ints else []
                first_cons = prec["order_intervals"].get("lot_seller_first_consume_s", {}) if has_ints else {}
                interv = bp.metadata.get("intervention") if isinstance(bp.metadata, dict) else None
                delay_s = int(interv.get("buyer_order_delay_s", 0)) if isinstance(interv, dict) else 0
                buyer_spends: dict[str, list[tuple[int, int]]] = defaultdict(list)
                for t in trades_by_run[rk]:
                    if t["status"] == "SETTLED" and t["executed_at_s"] not in ("", "None"):
                        buyer_spends[t["buyer_user_id"]].append((int(t["executed_at_s"]), int(t["actual_paid_fen"])))

                for bi in range(36):
                    row = intra_map.get((rk, bi))
                    if row is None:
                        continue
                    # World-swap check!
                    if (
                        row["shock_name"] != job["shock_name"]
                        or int(row["master_seed"]) != job["master_seed"]
                        or row["arm_id"] != job["arm_id"]
                    ):
                        errors.append(f"intraday_15m.csv[{rk}/bin={bi}] world metadata swap detected")
                        break
                    b_start = int(bp.start_time_s) + bi * 900
                    b_end = min(int(bp.effective_trade_end_s), b_start + 900)
                    exp_nb = sum(1 for a in bp.agents if a.side == "BUYER" and b_start <= a.entry_time_s < b_end)
                    exp_ns = sum(1 for a in bp.agents if a.side == "SELLER" and b_start <= a.entry_time_s < b_end)
                    exp_ab = sum(1 for a in bp.agents if a.side == "BUYER" and a.entry_time_s < b_end)
                    exp_as = sum(1 for a in bp.agents if a.side == "SELLER" and a.entry_time_s < b_end)
                    exp_lk = len(tr_by_bi[bi])
                    exp_st = sum(1 for x in tr_by_bi[bi] if x["status"] == "SETTLED")
                    exp_fr = dict(Counter(x["failure_code"] for x in tr_by_bi[bi] if x["status"] != "SETTLED"))
                    if (
                        int(row["new_buyers"]) != exp_nb
                        or int(row["new_sellers"]) != exp_ns
                        or int(row["new_entries"]) != (exp_nb + exp_ns)
                        or int(row["active_buyers"]) != exp_ab
                        or int(row["active_sellers"]) != exp_as
                    ):
                        errors.append(f"intraday_15m.csv[{rk}/bin={bi}] entry/active counts mismatch vs blueprint")
                    if (
                        int(row["locks"]) != exp_lk
                        or int(row["settled"]) != exp_st
                        or int(row["delivery_failed"]) != (exp_lk - exp_st)
                        or json.loads(row["failed_by_reason_json"]) != exp_fr
                    ):
                        errors.append(
                            f"intraday_15m.csv[{rk}/bin={bi}] lock/settled mismatch vs trades.csv: "
                            f"csv=({row['locks']},{row['settled']}) exp=({exp_lk},{exp_st})"
                        )
                    if has_opps:
                        bin_evs = opps_by_bi[bi]
                        cat_c = Counter(str(ev[7]) for ev in bin_evs)
                        for col_c, cname in (
                            ("opp_crossed_locked", "CROSSED_LOCKED"),
                            ("opp_price_not_crossing", "PRICE_NOT_CROSSING"),
                            ("opp_term_incompatible", "TERM_INCOMPATIBLE"),
                            ("opp_one_sided_only", "ONE_SIDED_ONLY"),
                            ("opp_contract_mismatch", "CONTRACT_MISMATCH"),
                            ("opp_cancel_or_reprice", "CANCEL_OR_REPRICE"),
                        ):
                            if int(row[col_c]) != int(cat_c.get(cname, 0)):
                                errors.append(f"intraday_15m.csv[{rk}/bin={bi}].{col_c} mismatch vs opportunity_events")
                        if int(row["cancels_reprices"]) != int(cat_c.get("CANCEL_OR_REPRICE", 0)):
                            errors.append(f"intraday_15m.csv[{rk}/bin={bi}].cancels_reprices mismatch")
                        if "acting_buyers_in_bin" in row and row["acting_buyers_in_bin"] != "":
                            act_b = len({str(ev[2]) for ev in bin_evs if str(ev[3]) == "BUYER"})
                            act_s = len({str(ev[2]) for ev in bin_evs if str(ev[3]) == "SELLER"})
                            if int(row["acting_buyers_in_bin"]) != act_b or int(row["acting_sellers_in_bin"]) != act_s:
                                errors.append(f"intraday_15m.csv[{rk}/bin={bi}] acting_buyers/sellers mismatch")
                            comp_sp = [int(ev[8]) for ev in bin_evs if ev[8] is not None]
                            uncr_sp = [int(ev[8]) for ev in bin_evs if str(ev[7]) == "PRICE_NOT_CROSSING" and ev[8] is not None]
                            if int(row["spread_samples_count"]) != len(comp_sp) or int(row["spread_zero_count"]) != sum(1 for x in comp_sp if x == 0):
                                errors.append(f"intraday_15m.csv[{rk}/bin={bi}] spread sample/zero count mismatch")
                            if int(row["uncrossed_spread_samples_count"]) != len(uncr_sp):
                                errors.append(f"intraday_15m.csv[{rk}/bin={bi}] uncrossed_spread_samples_count mismatch")
                    if has_ints:
                        exp_oa = sum(1 for _, s0, s1 in sells_iv if int(s0) < b_end and int(s1) >= b_start)
                        exp_ob = sum(1 for _, b0, b1 in buys_iv if int(b0) < b_end and int(b1) >= b_start)
                        if int(row["open_asks"]) != exp_oa or int(row["open_bids"]) != exp_ob:
                            errors.append(f"intraday_15m.csv[{rk}/bin={bi}] open_asks/open_bids mismatch vs order_intervals")
                        if "resting_order_buyers_in_bin" in row and row["resting_order_buyers_in_bin"] != "":
                            rb_u = len({str(bid) for bid, b0, b1 in buys_iv if int(b0) < b_end and int(b1) >= b_start})
                            rs_u = len({str(sid) for sid, s0, s1 in sells_iv if int(s0) < b_end and int(s1) >= b_start})
                            if int(row["resting_order_buyers_in_bin"]) != rb_u or int(row["resting_order_sellers_in_bin"]) != rs_u:
                                errors.append(f"intraday_15m.csv[{rk}/bin={bi}] resting_order buyers/sellers mismatch")
                            eb_u = sum(
                                1
                                for a in bp.agents
                                if a.side == "BUYER"
                                and int(a.entry_time_s) + delay_s < b_end
                                and (int(a.initial_cash_fen) - sum(p for te, p in buyer_spends.get(a.agent_id, []) if te < b_start)) > 0
                            )
                            if int(row["eligible_buyers_in_bin"]) != eb_u:
                                errors.append(f"intraday_15m.csv[{rk}/bin={bi}] eligible_buyers_in_bin mismatch")
                            sell_cnt = 0
                            es_set: set[str] = set()
                            for lr in lots_by_run[rk]:
                                if int(lr["available_at_s"]) >= b_end or int(lr["quota_expires_at_s"]) <= b_start:
                                    continue
                                if lr["settled_at_s"] not in ("", "None") and int(lr["settled_at_s"]) < b_start:
                                    continue
                                fc = first_cons.get(lr["lot_id"])
                                if fc is not None and int(fc) < b_start:
                                    continue
                                sell_cnt += 1
                                es_set.add(lr["seller_user_id"])
                            if int(row["sellable_lots"]) != sell_cnt or int(row["eligible_sellers_in_bin"]) != len(es_set):
                                errors.append(f"intraday_15m.csv[{rk}/bin={bi}] sellable_lots/eligible_sellers mismatch")

        if not sw_p.exists():
            errors.append("DYNAMIC batch missing shock_windows.csv")
        else:
            sw_rows = _read_csv(sw_p)
            shock_win_rows_verified = len(sw_rows)
            expected_sw_keys: set[tuple[str, str, str]] = set()
            for rk, job in jobs_by_key.items():
                bp = _job_bp(job)
                if bp.shocks:
                    for sc in ("market_wide", "affected_agents"):
                        for ph in ("PRE_SHOCK", "IN_SHOCK", "POST_SHOCK"):
                            expected_sw_keys.add((rk, sc, ph))
                else:
                    expected_sw_keys.add((rk, "market_wide", "NO_SHOCK"))
            sw_map: dict[tuple[str, str, str], dict[str, str]] = {}
            dup_sw: list[tuple[str, str, str]] = []
            for row in sw_rows:
                swk = (row["run_key"], row["scope"], row["phase"])
                if swk in sw_map:
                    dup_sw.append(swk)
                sw_map[swk] = row
            if dup_sw:
                errors.append(f"Duplicate (run_key, scope, phase) in shock_windows.csv: {dup_sw[:5]}")
            if set(sw_map.keys()) != expected_sw_keys:
                errors.append(
                    f"shock_windows.csv PK mismatch: missing={len(expected_sw_keys - set(sw_map.keys()))}, "
                    f"extra={len(set(sw_map.keys()) - expected_sw_keys)}"
                )

            for rk, job in jobs_by_key.items():
                bp = _job_bp(job)
                tlist = trades_by_run[rk]
                prec = prog_completed.get(rk) or {}
                has_opps = "opportunity_events" in prec and isinstance(prec["opportunity_events"], list)
                opps_ev = prec.get("opportunity_events", []) if has_opps else []

                if bp.shocks:
                    ms = min(int(s.trigger_at_s) for s in bp.shocks)
                    me = max(int(s.end_at_s) for s in bp.shocks)
                    m_bounds = {
                        "PRE_SHOCK": (int(bp.start_time_s), ms),
                        "IN_SHOCK": (ms, me),
                        "POST_SHOCK": (me, int(bp.effective_trade_end_s) + 1),
                    }
                    aff_win = {aid: (int(sh.trigger_at_s), int(sh.end_at_s)) for sh in bp.shocks for aid in sh.affected_agents}
                    aff_ids = set(aff_win.keys())

                    for ph in ("PRE_SHOCK", "IN_SHOCK", "POST_SHOCK"):
                        # market_wide
                        row_m = sw_map.get((rk, "market_wide", ph))
                        if row_m is not None:
                            if row_m["shock_name"] != job["shock_name"] or int(row_m["master_seed"]) != job["master_seed"] or row_m["arm_id"] != job["arm_id"]:
                                errors.append(f"shock_windows.csv[{rk}/market_wide/{ph}] world swap detected")
                            lo, hi = m_bounds[ph]
                            ph_tr = [t for t in tlist if lo <= int(t["locked_at_s"]) < hi]
                            exp_pres = sum(1 for a in bp.agents if a.entry_time_s < hi)
                            if int(row_m["present_agents"]) != exp_pres:
                                errors.append(f"shock_windows.csv[{rk}/market_wide/{ph}].present_agents mismatch")
                            if int(row_m["locks"]) != len(ph_tr) or int(row_m["settled"]) != sum(1 for x in ph_tr if x["status"] == "SETTLED"):
                                errors.append(f"shock_windows.csv[{rk}/market_wide/{ph}] locks/settled mismatch vs trades.csv")
                            if has_opps:
                                ph_opps = [ev for ev in opps_ev if str(ev[10]) == ph]
                                if json.loads(row_m["order_actions_json"]) != dict(Counter(str(ev[5]) for ev in ph_opps)):
                                    errors.append(f"shock_windows.csv[{rk}/market_wide/{ph}].order_actions_json mismatch")
                                if json.loads(row_m["opportunities_json"]) != dict(Counter(str(ev[7]) for ev in ph_opps)):
                                    errors.append(f"shock_windows.csv[{rk}/market_wide/{ph}].opportunities_json mismatch")

                        # affected_agents
                        row_a = sw_map.get((rk, "affected_agents", ph))
                        if row_a is not None:
                            if row_a["shock_name"] != job["shock_name"] or int(row_a["master_seed"]) != job["master_seed"] or row_a["arm_id"] != job["arm_id"]:
                                errors.append(f"shock_windows.csv[{rk}/affected_agents/{ph}] world swap detected")
                            if int(row_a["present_agents"]) != len(aff_ids):
                                errors.append(f"shock_windows.csv[{rk}/affected_agents/{ph}].present_agents mismatch")
                            ph_tr_a = []
                            for t in tlist:
                                if t["buyer_user_id"] not in aff_ids and t["seller_user_id"] not in aff_ids:
                                    continue
                                lt = int(t["locked_at_s"])
                                for chk_id in (t["buyer_user_id"], t["seller_user_id"]):
                                    if chk_id in aff_win:
                                        a0, a1 = aff_win[chk_id]
                                        tph = "PRE_SHOCK" if lt < a0 else ("IN_SHOCK" if lt < a1 else "POST_SHOCK")
                                        if tph == ph:
                                            ph_tr_a.append(t)
                                            break
                            if int(row_a["locks"]) != len(ph_tr_a) or int(row_a["settled"]) != sum(1 for x in ph_tr_a if x["status"] == "SETTLED"):
                                errors.append(f"shock_windows.csv[{rk}/affected_agents/{ph}] locks/settled mismatch vs trades.csv")
                            if has_opps:
                                ph_opps_a = [ev for ev in opps_ev if str(ev[11]) == ph and str(ev[2]) in aff_ids]
                                if json.loads(row_a["order_actions_json"]) != dict(Counter(str(ev[5]) for ev in ph_opps_a)):
                                    errors.append(f"shock_windows.csv[{rk}/affected_agents/{ph}].order_actions_json mismatch")
                                if json.loads(row_a["opportunities_json"]) != dict(Counter(str(ev[7]) for ev in ph_opps_a)):
                                    errors.append(f"shock_windows.csv[{rk}/affected_agents/{ph}].opportunities_json mismatch")
                else:
                    row_0 = sw_map.get((rk, "market_wide", "NO_SHOCK"))
                    if row_0 is not None:
                        if row_0["shock_name"] != job["shock_name"] or int(row_0["master_seed"]) != job["master_seed"] or row_0["arm_id"] != job["arm_id"]:
                            errors.append(f"shock_windows.csv[{rk}/market_wide/NO_SHOCK] world swap detected")
                        if int(row_0["present_agents"]) != len(bp.agents):
                            errors.append(f"shock_windows.csv[{rk}/market_wide/NO_SHOCK].present_agents mismatch")
                        if int(row_0["locks"]) != len(tlist) or int(row_0["settled"]) != sum(1 for x in tlist if x["status"] == "SETTLED"):
                            errors.append(f"shock_windows.csv[{rk}/market_wide/NO_SHOCK] locks/settled mismatch vs trades.csv")

    # 9. Verify EVERY row of paired_diffs.csv AND ALL EXPECTED COMPARISONS / PRIMARY COPIES / DiD / report.md!
    expected_comps_by_sh = _ind_expected_comparisons(experiments, shocks, include_ablations)
    by_sh_comp: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    seen_paired_keys: set[tuple[str, str, int]] = set()
    for p in paired:
        sh = p["shock_name"]
        sd = int(p["master_seed"])
        cid = p["comparison"]
        pk = (sh, cid, sd)
        if pk in seen_paired_keys:
            errors.append(f"Duplicate paired_diffs.csv key: {pk}")
        seen_paired_keys.add(pk)

        a_csv = int(p["a_utility_fen"])
        b_csv = int(p["b_utility_fen"])
        diff_csv = int(p["diff_fen"])
        if diff_csv != a_csv - b_csv:
            errors.append(f"paired_diffs arithmetic error: {sh}/{cid}/s{sd}")
        by_sh_comp[(sh, cid)].append((sd, diff_csv))

        tb, ts = _ind_select_targets(preset, sd, scenarios_cfg)
        if sh == "GROUP_D":
            dspec = GROUP_D_COMPARISON_SPECS.get(cid)
            if dspec is None:
                errors.append(f"Unknown Group D comparison in paired_diffs.csv: {cid}")
                continue
            dscope = dspec[0]
            if dscope in ("BUYER", "SELLER", "MARKET"):
                _, env_a, sh_a, arm_a, env_b, sh_b, arm_b = dspec
                rka = f"{env_a}__{sh_a}__s{sd}__{arm_a}"
                rkb = f"{env_b}__{sh_b}__s{sd}__{arm_b}"
                if dscope == "BUYER":
                    ra_v = int(agent_map[(rka, tb)]["net_utility_fen"])
                    rb_v = int(agent_map[(rkb, tb)]["net_utility_fen"])
                elif dscope == "SELLER":
                    ra_v = int(agent_map[(rka, ts)]["net_utility_fen"])
                    rb_v = int(agent_map[(rkb, ts)]["net_utility_fen"])
                else:
                    ra_v = int(runs_by_key[rka]["welfare_fen"])
                    rb_v = int(runs_by_key[rkb]["welfare_fen"])
                if ra_v != a_csv or rb_v != b_csv:
                    errors.append(f"paired_diffs Group D {cid}/s{sd} mismatch: csv=({a_csv},{b_csv}) raw=({ra_v},{rb_v})")
            else:
                _, (ea1, sa1, aa1, ea2, sa2, aa2), (eb1, sb1, ab1, eb2, sb2, ab2) = dspec
                k1a, k2a = f"{ea1}__{sa1}__s{sd}__{aa1}", f"{ea2}__{sa2}__s{sd}__{aa2}"
                k1b, k2b = f"{eb1}__{sb1}__s{sd}__{ab1}", f"{eb2}__{sb2}__s{sd}__{ab2}"
                if dscope == "BUYER_DID":
                    ra_v = int(agent_map[(k1a, tb)]["net_utility_fen"]) - int(agent_map[(k2a, tb)]["net_utility_fen"])
                    rb_v = int(agent_map[(k1b, tb)]["net_utility_fen"]) - int(agent_map[(k2b, tb)]["net_utility_fen"])
                elif dscope == "SELLER_DID":
                    ra_v = int(agent_map[(k1a, ts)]["net_utility_fen"]) - int(agent_map[(k2a, ts)]["net_utility_fen"])
                    rb_v = int(agent_map[(k1b, ts)]["net_utility_fen"]) - int(agent_map[(k2b, ts)]["net_utility_fen"])
                else:
                    ra_v = int(runs_by_key[k1a]["welfare_fen"]) - int(runs_by_key[k2a]["welfare_fen"])
                    rb_v = int(runs_by_key[k1b]["welfare_fen"]) - int(runs_by_key[k2b]["welfare_fen"])
                if ra_v != a_csv or rb_v != b_csv:
                    errors.append(f"paired_diffs Group D DiD {cid}/s{sd} mismatch: csv=({a_csv},{b_csv}) raw=({ra_v},{rb_v})")
            continue

        spec = COMPARISON_ARM_MAP.get(cid)
        if spec is None:
            errors.append(f"Unknown comparison in paired_diffs.csv: {cid}")
            continue
        scope, arm_a, arm_b = spec
        rk_a = f"{sh}__s{sd}__{arm_a}"
        rk_b = f"{sh}__s{sd}__{arm_b}"
        if scope == "BUYER":
            if p["agent_id"] != tb:
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] target buyer={p['agent_id']} != expected {tb}")
            raw_a = int(agent_map[(rk_a, tb)]["net_utility_fen"])
            raw_b = int(agent_map[(rk_b, tb)]["net_utility_fen"])
            if raw_a != a_csv or raw_b != b_csv:
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] raw agent mismatch")
            if cid in ("SB_B2_minus_B1", "SB_B4_minus_B2"):
                ag_a, ag_b = agent_map[(rk_a, tb)], agent_map[(rk_b, tb)]
                c_sav = int(ag_a["cash_delta_fen"]) - int(ag_b["cash_delta_fen"])
                f_sav = -(int(ag_a["friction_fen"]) - int(ag_b["friction_fen"]))
                t_del = int(ag_a["completed_task_value_fen"]) - int(ag_b["completed_task_value_fen"])
                if c_sav != int(p["cash_payment_saving_fen"]) or f_sav != int(p["friction_saving_fen"]) or t_del != int(p["task_value_delta_fen"]):
                    errors.append(f"{cid} decomposition CSV mismatch on {sh}/s{sd}")
                if c_sav + f_sav + t_del != diff_csv:
                    errors.append(f"{cid} decomposition sum failed on {sh}/s{sd}")
        elif scope == "SELLER":
            if p["agent_id"] != ts:
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] target seller mismatch")
            if int(agent_map[(rk_a, ts)]["net_utility_fen"]) != a_csv or int(agent_map[(rk_b, ts)]["net_utility_fen"]) != b_csv:
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] raw seller mismatch")
        elif scope == "INTERACTION":
            w44 = int(runs_by_key[f"{sh}__s{sd}__MW_B4_S4"]["welfare_fen"])
            w42 = int(runs_by_key[f"{sh}__s{sd}__MW_B4_S2"]["welfare_fen"])
            w24 = int(runs_by_key[f"{sh}__s{sd}__MW_B2_S4"]["welfare_fen"])
            w22 = int(runs_by_key[f"{sh}__s{sd}__REF_B2_S2"]["welfare_fen"])
            if (w44 - w42) != a_csv or (w24 - w22) != b_csv:
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] interaction mismatch")
        else:
            if int(runs_by_key[rk_a]["welfare_fen"]) != a_csv or int(runs_by_key[rk_b]["welfare_fen"]) != b_csv:
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] raw market W mismatch")

    # Enforce EXACT expected comparison presence in BOTH paired_diffs.csv AND summary.json!
    use_v04_boot = (summary.get("bootstrap_rule") == "v04_unified_rule")
    ind_comp_stats: dict[tuple[str, str], dict[str, Any]] = {}

    def _compare_boot_dict(label: str, ind: dict[str, Any], rep: Any, check_ci99: bool = False) -> None:
        if not isinstance(rep, dict):
            errors.append(f"{label} missing or not dict in summary.json")
            return
        fields_map = [
            ("n", "n_seeds"),
            ("mean", "mean"),
            ("median", "median"),
            ("p10", "p10"),
            ("ci95_low", "ci95_low"),
            ("ci95_high", "ci95_high"),
            ("wins", "win_count"),
            ("ties", "tie_count"),
            ("losses", "loss_count"),
        ]
        if check_ci99 and "ci99_low" in ind:
            fields_map.extend([("ci99_low", "ci99_low"), ("ci99_high", "ci99_high")])
        for k_ind, k_rep in fields_map:
            if k_rep not in rep or ind[k_ind] != rep[k_rep]:
                errors.append(f"Bootstrap mismatch {label}.{k_rep}: ind={ind[k_ind]} summary={rep.get(k_rep)}")

    for sh, exp_cids in expected_comps_by_sh.items():
        if sh == "GROUP_D":
            gd_comps = (summary.get("group_d_summary") or {}).get("comparisons")
            if not isinstance(gd_comps, dict):
                errors.append("summary.json missing group_d_summary.comparisons")
                continue
            missing_c = sorted(exp_cids - set(gd_comps.keys()))
            if missing_c:
                errors.append(f"summary.json missing Group D comparisons: {missing_c[:5]}")
            for cid in sorted(exp_cids):
                sd_vals = by_sh_comp.get(("GROUP_D", cid), [])
                if len(sd_vals) != len(seeds):
                    errors.append(f"paired_diffs.csv Group D {cid} count={len(sd_vals)} != {len(seeds)}")
                    continue
                vals = [v for _, v in sorted(sd_vals, key=lambda x: x[0])]
                ind = _independent_bootstrap_v04(vals, n_resamples=10000)
                ind_comp_stats[("GROUP_D", cid)] = ind
                _compare_boot_dict(f"GROUP_D/{cid}", ind, gd_comps.get(cid))
            continue

        s_comps = (summary.get("paired_comparisons_by_shock") or {}).get(sh)
        if not isinstance(s_comps, dict):
            if exp_cids:
                errors.append(f"summary.json missing paired_comparisons_by_shock[{sh}]")
            continue
        missing_c = sorted(exp_cids - set(s_comps.keys()))
        if missing_c:
            errors.append(f"summary.json missing expected comparisons in {sh}: {missing_c}")
        for cid in sorted(exp_cids):
            sd_vals = by_sh_comp.get((sh, cid), [])
            if len(sd_vals) != len(seeds):
                errors.append(f"paired_diffs.csv {sh}/{cid} count={len(sd_vals)} != {len(seeds)}")
                continue
            if use_v04_boot:
                vals = [v for _, v in sorted(sd_vals, key=lambda x: x[0])]
                ind = _independent_bootstrap_v04(vals, n_resamples=10000)
            else:
                vals = [v for _, v in sd_vals]
                ind = _independent_bootstrap(vals, seed_parts=(20261231, sh, cid), n_resamples=bootstrap_resamples)
            ind_comp_stats[(sh, cid)] = ind
            _compare_boot_dict(
                f"{sh}/{cid}",
                ind,
                s_comps.get(cid),
                check_ci99=(is_v041 and use_v04_boot and bootstrap_resamples == 10000),
            )

    # INDEPENDENTLY VERIFY PRIMARY COPIES IN summary.json AND report.md (defeats synchronized tampering!)
    if ("BASE", "SB_B2_minus_B1") in ind_comp_stats:
        _compare_boot_dict("primary_test_b2_vs_b1_base", ind_comp_stats[("BASE", "SB_B2_minus_B1")], summary.get("primary_test_b2_vs_b1_base"))
    if ("BASE", "SB_B4_minus_B2") in ind_comp_stats:
        _compare_boot_dict("primary_test_b4_vs_b2_base", ind_comp_stats[("BASE", "SB_B4_minus_B2")], summary.get("primary_test_b4_vs_b2_base"))

    # Group C confirmatory 5-shock equal-weight primary test
    ind_pt5: dict[str, Any] | None = None
    if "group_c_10arm" in experiments and set(shocks) == set(ALL_SHOCKS):
        sums_5: list[int] = []
        for sd in sorted(seeds):
            tb, _ = _ind_select_targets(preset, sd, scenarios_cfg)
            s_val = sum(
                int(agent_map[(f"{sh}__s{sd}__SB_B4", tb)]["net_utility_fen"])
                - int(agent_map[(f"{sh}__s{sd}__REF_B2_S2", tb)]["net_utility_fen"])
                for sh in ALL_SHOCKS
            )
            sums_5.append(s_val)
        ind_pt5 = _independent_bootstrap_v04(sums_5, n_resamples=10000, divisor=5.0)
        rep_pt5 = summary.get("primary_test_v041_5shock_b4_vs_b2")
        _compare_boot_dict("primary_test_v041_5shock_b4_vs_b2", ind_pt5, rep_pt5, check_ci99=True)
        if isinstance(rep_pt5, dict):
            bonf_map = rep_pt5.get("per_shock_bonferroni_99") or {}
            exp_all_pos = True
            for sh in ALL_SHOCKS:
                ind_s = ind_comp_stats.get((sh, "SB_B4_minus_B2"))
                rep_s = bonf_map.get(sh)
                if not ind_s or not isinstance(rep_s, dict):
                    errors.append(f"primary_test_v041_5shock_b4_vs_b2 missing per_shock_bonferroni_99[{sh}]")
                    exp_all_pos = False
                    continue
                pos99 = (ind_s["ci99_low"] > 0.0)
                if not pos99:
                    exp_all_pos = False
                if (
                    rep_s.get("mean") != ind_s["mean"]
                    or rep_s.get("ci99_low") != ind_s["ci99_low"]
                    or rep_s.get("ci99_high") != ind_s["ci99_high"]
                    or rep_s.get("bonferroni_99_strictly_positive") != pos99
                ):
                    errors.append(f"Bonferroni 99% mismatch on {sh}: ind={ind_s} rep={rep_s}")
            if rep_pt5.get("all_five_shocks_bonferroni_99_positive") != exp_all_pos:
                errors.append("all_five_shocks_bonferroni_99_positive flag mismatch")

    # INDEPENDENTLY VERIFY shock_vs_base_did (required whenever BASE + >=1 other shock exist, outside Group D!)
    did_map = summary.get("shock_vs_base_did")
    if "BASE" in shocks and len(shocks) > 1 and "group_d_36job" not in experiments:
        if not isinstance(did_map, dict) or not did_map:
            errors.append("summary.json missing required shock_vs_base_did for multi-shock batch")
        else:
            pair_val_by_key = {(sh, cid, sd): v for (sh, cid), arr in by_sh_comp.items() for sd, v in arr}
            did_target_cids = (
                "SB_B2_minus_B1", "SB_B3_minus_B2", "SB_B4_minus_B2", "SB_B4_minus_B1_4H",
                "SB_B4_minus_B4_STATIC", "SB_B4_minus_B4_HOLD_RATE",
                "SS_S2_minus_S1", "SS_S3_minus_S2", "SS_S2_minus_S0", "SS_S4_minus_S2", "SS_S4_minus_S3",
                "MW_B2S2_minus_B0S0", "MW_B4S4_minus_B0S0", "MW_B4S4_minus_B2S2",
            )
            for sh in shocks:
                if sh == "BASE":
                    continue
                dmap = did_map.get(sh)
                if not isinstance(dmap, dict):
                    errors.append(f"shock_vs_base_did missing shock {sh}")
                    continue
                exp_did_keys: set[str] = set()
                for cid in did_target_cids:
                    if cid in expected_comps_by_sh.get("BASE", set()) and cid in expected_comps_by_sh.get(sh, set()):
                        exp_did_keys.add(cid)
                has_r = f"BASE__s{seeds[0]}__REF_B2_S2" in runs_by_key and f"{sh}__s{seeds[0]}__REF_B2_S2" in runs_by_key
                has_m = f"BASE__s{seeds[0]}__MW_B4_S4" in runs_by_key and f"{sh}__s{seeds[0]}__MW_B4_S4" in runs_by_key
                has_n = f"BASE__s{seeds[0]}__MW_B0_S0" in runs_by_key and f"{sh}__s{seeds[0]}__MW_B0_S0" in runs_by_key
                if has_r and is_v041:
                    exp_did_keys.add("ABS_DELTA_W__REF_B2_S2")
                    if has_n:
                        exp_did_keys.add("ABS_DELTA_W0__NO_TRADE")
                        exp_did_keys.add("GAIN_DELTA_G__REF_B2_S2")
                if has_m and is_v041:
                    exp_did_keys.add("ABS_DELTA_W__MW_B4_S4")
                    if has_n:
                        exp_did_keys.add("GAIN_DELTA_G__MW_B4_S4")
                missing_did = sorted(exp_did_keys - set(dmap.keys()))
                if missing_did:
                    errors.append(f"shock_vs_base_did[{sh}] missing required keys: {missing_did}")
                for cid, rep in dmap.items():
                    if cid.startswith("ABS_DELTA_W__"):
                        arm_k = cid.split("__", 1)[1]
                        did_vals = [int(runs_by_key[f"{sh}__s{sd}__{arm_k}"]["welfare_fen"]) - int(runs_by_key[f"BASE__s{sd}__{arm_k}"]["welfare_fen"]) for sd in sorted(seeds)]
                        sparts: tuple[Any, ...] = (20261231, "dw", sh, arm_k)
                    elif cid == "ABS_DELTA_W0__NO_TRADE":
                        did_vals = [int(runs_by_key[f"{sh}__s{sd}__MW_B0_S0"]["welfare_fen"]) - int(runs_by_key[f"BASE__s{sd}__MW_B0_S0"]["welfare_fen"]) for sd in sorted(seeds)]
                        sparts = (20261231, "dw0", sh)
                    elif cid.startswith("GAIN_DELTA_G__"):
                        arm_k = cid.split("__", 1)[1]
                        did_vals = [
                            (int(runs_by_key[f"{sh}__s{sd}__{arm_k}"]["welfare_fen"]) - int(runs_by_key[f"{sh}__s{sd}__MW_B0_S0"]["welfare_fen"]))
                            - (int(runs_by_key[f"BASE__s{sd}__{arm_k}"]["welfare_fen"]) - int(runs_by_key[f"BASE__s{sd}__MW_B0_S0"]["welfare_fen"]))
                            for sd in sorted(seeds)
                        ]
                        sparts = (20261231, "dg", sh, arm_k)
                    else:
                        if any((sh, cid, sd) not in pair_val_by_key or ("BASE", cid, sd) not in pair_val_by_key for sd in sorted(seeds)):
                            errors.append(f"DiD {sh}/{cid} missing raw paired rows")
                            continue
                        did_vals = [pair_val_by_key[(sh, cid, sd)] - pair_val_by_key[("BASE", cid, sd)] for sd in sorted(seeds)]
                        sparts = (20261231, "did", sh, cid)
                    ind_d = _independent_bootstrap_v04(did_vals, n_resamples=10000) if use_v04_boot else _independent_bootstrap(did_vals, seed_parts=sparts, n_resamples=bootstrap_resamples)
                    _compare_boot_dict(f"DiD/{sh}/{cid}", ind_d, rep)

    # INDEPENDENTLY VERIFY report.md against independently recomputed primary stats (NOT summary.json!)
    if ind_pt5 is not None:
        exp_m = f"{ind_pt5['mean']:+.2f} 分"
        exp_ci = f"[{ind_pt5['ci95_low']}, {ind_pt5['ci95_high']}]"
        exp_wtl = f"{ind_pt5['wins']} / {ind_pt5['ties']} / {ind_pt5['losses']}"
        if exp_m not in report_md or exp_ci not in report_md or exp_wtl not in report_md:
            errors.append(f"report.md missing/mismatched 5-shock primary test: expected mean={exp_m} CI={exp_ci} W/T/L={exp_wtl}")
    else:
        ind_pt = ind_comp_stats.get(("BASE", "SB_B4_minus_B2")) if market_mode == "DYNAMIC" else ind_comp_stats.get(("BASE", "SB_B2_minus_B1"))
        if ind_pt is not None:
            exp_m = f"{ind_pt['mean']:+.2f} 分"
            exp_ci = f"[{ind_pt['ci95_low']}, {ind_pt['ci95_high']}]"
            exp_wtl = f"{ind_pt['wins']} / {ind_pt['ties']} / {ind_pt['losses']}"
            if exp_m not in report_md or exp_ci not in report_md or exp_wtl not in report_md:
                errors.append(f"report.md missing/mismatched primary stats: expected mean={exp_m} CI={exp_ci} W/T/L={exp_wtl}")

    # 10. Independently verify market-wide two-sided per-capita sums & pooled DSR
    mw_checked = 0
    if "market_wide_by_shock" in summary and "group_d_36job" not in experiments:
        arm_lookup = {
            "B0+S0": "MW_B0_S0", "B1+S1": "MW_B1_S1", "B2+S1": "MW_B2_S1",
            "B2+S2": "REF_B2_S2", "B3+S2": "MW_B3_S2", "B3+S3": "MW_B3_S3",
            "B4+S2": "MW_B4_S2", "B2+S4": "MW_B2_S4", "B4+S4": "MW_B4_S4",
            "B4_2H+S4": "MW_B4_2H_S4",
        }
        for sh, mmap in (summary.get("market_wide_by_shock") or {}).items():
            for combo, st in mmap.items():
                arm = arm_lookup.get(combo)
                if not arm:
                    continue
                b_vals = [int(a["net_utility_fen"]) for sd in seeds for a in agents_by_run[f"{sh}__s{sd}__{arm}"] if a["side"] == "BUYER"]
                s_vals = [int(a["net_utility_fen"]) for sd in seeds for a in agents_by_run[f"{sh}__s{sd}__{arm}"] if a["side"] == "SELLER"]
                if not b_vals or not s_vals:
                    continue
                b_mean = round(sum(b_vals) / len(b_vals), 2)
                s_mean = round(sum(s_vals) / len(s_vals), 2)
                b_neg = sum(1 for v in b_vals if v < 0)
                if b_mean != st.get("mean_buyer_utility_fen") or s_mean != st.get("mean_seller_utility_fen") or b_neg != st.get("buyer_negative_count"):
                    errors.append(f"Market-wide two-sided mismatch {sh}/{combo}: ind=({b_mean},{s_mean},{b_neg}) vs summary")
                tot_set = sum(int(runs_by_key[f"{sh}__s{sd}__{arm}"]["settled_count"]) for sd in seeds)
                tot_lck = sum(int(runs_by_key[f"{sh}__s{sd}__{arm}"]["locked_count"]) for sd in seeds)
                pooled = st.get("pooled_delivery_success_rate")
                if isinstance(pooled, dict) and (pooled.get("numerator") != tot_set or pooled.get("denominator") != tot_lck):
                    errors.append(f"Market-wide pooled DSR mismatch {sh}/{combo}: {pooled} vs {tot_set}/{tot_lck}")
                mw_checked += 1

    return {
        "batch_dir": str(batch_dir),
        "batch_id": manifest.get("batch_id"),
        "engine_version": m_ver,
        "code_fingerprint": m_fp,
        "runs_verified": len(runs),
        "agents_verified": len(agents),
        "lots_verified": len(lots),
        "trades_verified": len(trades),
        "markdown_events_verified": len(md_events),
        "intraday_rows_verified": intraday_rows_verified,
        "shock_window_rows_verified": shock_win_rows_verified,
        "paired_rows_verified": len(paired),
        "worlds_verified": len(world_blueprints),
        "market_wide_cells_verified": mw_checked,
        "compatibility_limitations": compat_notes,
        "errors": errors,
        "ok": len(errors) == 0,
        "runs_by_key": runs_by_key,
        "agents_by_run": agents_by_run,
        "lots_by_run": lots_by_run,
        "trades_by_run": trades_by_run,
        "md_by_run": md_by_run,
        "summary": summary,
    }


def _parse_markdown_tables_with_sections(text: str) -> list[tuple[str, list[str], list[dict[str, str]]]]:
    """Parse every GFM Markdown table alongside its enclosing nearest Markdown heading."""
    tables: list[tuple[str, list[str], list[dict[str, str]]]] = []
    lines = text.splitlines()
    cur_heading = ""
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if ln.startswith("#"):
            cur_heading = ln.lstrip("#").strip()
            i += 1
            continue
        if i + 1 < len(lines):
            nxt = lines[i + 1].strip()
            if ln.startswith("|") and nxt.startswith("|") and set(nxt.replace("|", "").replace(":", "").replace("-", "").replace(" ", "")) == set():
                headers = [c.strip() for c in ln.strip("|").split("|")]
                i += 2
                rows: list[dict[str, str]] = []
                while i < len(lines) and lines[i].strip().startswith("|"):
                    vals = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                    if len(vals) == len(headers):
                        rows.append(dict(zip(headers, vals)))
                    i += 1
                tables.append((cur_heading, headers, rows))
                continue
        i += 1
    return tables


def _strip_md(cell: str) -> str:
    return cell.strip().replace("**", "").replace("`", "").strip()


def _verify_b1_4h_artifacts(
    rob_dir: Path,
    *,
    ref_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    errs: list[str] = []
    if not rob_dir.exists():
        return {"ok": False, "dir": str(rob_dir), "errors": [f"B1_4H directory missing: {rob_dir}"]}

    if (rob_dir / "runs.csv").exists() and (rob_dir / "agents.csv").exists():
        bres = verify_batch_dir(rob_dir, expected_min_runs=30)
        if not bres["ok"]:
            return {"ok": False, "dir": str(rob_dir), "errors": bres["errors"]}
        if ref_res is None or not ref_res.get("ok"):
            return {"ok": True, "dir": str(rob_dir), "batch_id": bres.get("batch_id"), "runs_verified": bres["runs_verified"], "errors": []}
        diffs: list[int] = []
        for sd in range(1001, 1031):
            rk_b1 = f"BASE__s{sd}__SB_B1_4H"
            rk_b2 = f"BASE__s{sd}__REF_B2_S2"
            r1 = bres["runs_by_key"].get(rk_b1)
            r2 = ref_res["runs_by_key"].get(rk_b2)
            if r1 is None or r2 is None:
                errs.append(f"B1_4H missing pair for seed={sd}")
                continue
            if r1["input_digest"] != r2["input_digest"]:
                errs.append(f"B1_4H input_digest mismatch vs REF_B2_S2 on seed={sd}")
            tb = r1["target_buyer_id"]
            a1 = next(a for a in bres["agents_by_run"][rk_b1] if a["agent_id"] == tb)
            a2 = next(a for a in ref_res["agents_by_run"][rk_b2] if a["agent_id"] == tb)
            diffs.append(int(a2["net_utility_fen"]) - int(a1["net_utility_fen"]))
        bs2k = _independent_bootstrap(diffs, seed_parts=(20261231, "BASE", "SB_B2_minus_B1_4H"), n_resamples=2000)
        bs10k_v032 = _independent_bootstrap_v04(diffs, n_resamples=10000, ci_lo_idx=250, ci_hi_idx=9750)
        bs10k_v04 = _independent_bootstrap_v04(diffs, n_resamples=10000, ci_lo_idx=249, ci_hi_idx=9749)
        return {
            "ok": len(errs) == 0,
            "dir": str(rob_dir),
            "batch_id": bres.get("batch_id"),
            "runs_verified": len(diffs),
            "bootstrap_2000": bs2k,
            "bootstrap_10000_v032_idx250_9750": bs10k_v032,
            "bootstrap_10000_v04_idx249_9749": bs10k_v04,
            "errors": errs,
        }

    csv_p = rob_dir / "robustness_b1_4h_30.csv"
    sum_p = rob_dir / "summary.json"
    if not csv_p.exists() or not sum_p.exists():
        return {"ok": False, "dir": str(rob_dir), "errors": ["Missing robustness_b1_4h_30.csv or summary.json"]}
    rows = _read_csv(csv_p)
    summ = _strict_json_loads(sum_p.read_text(encoding="utf-8"))
    if len(rows) != 30:
        errs.append(f"B1_4H row count {len(rows)} != 30")
    diffs = []
    for r in sorted(rows, key=lambda x: int(x["master_seed"])):
        sd = int(r["master_seed"])
        u2, u1, df = int(r["b2_utility_fen"]), int(r["b1_4h_utility_fen"]), int(r["diff_fen"])
        if df != u2 - u1:
            errs.append(f"B1_4H arithmetic mismatch seed={sd}")
        if int(r["cash_payment_saving_fen"]) + int(r["friction_saving_fen"]) + int(r["task_value_delta_fen"]) != df:
            errs.append(f"B1_4H decomposition mismatch seed={sd}")
        if ref_res and ref_res.get("ok"):
            rk2 = f"BASE__s{sd}__REF_B2_S2"
            r2 = ref_res["runs_by_key"].get(rk2)
            if r2 and r["input_digest"] != r2["input_digest"]:
                errs.append(f"B1_4H input_digest mismatch seed={sd}")
            a2 = next((a for a in ref_res["agents_by_run"].get(rk2, []) if a["agent_id"] == r["agent_id"]), None)
            if a2 and int(a2["net_utility_fen"]) != u2:
                errs.append(f"B1_4H b2_utility mismatch seed={sd}")
        diffs.append(df)

    bs2k = _independent_bootstrap(diffs, seed_parts=(20261231, "BASE", "SB_B2_minus_B1_4H"), n_resamples=2000)
    bs10k_v032 = _independent_bootstrap_v04(diffs, n_resamples=10000, ci_lo_idx=250, ci_hi_idx=9750)
    bs10k_v04 = _independent_bootstrap_v04(diffs, n_resamples=10000, ci_lo_idx=249, ci_hi_idx=9749)
    rep2k = summ.get("bootstrap_2000") or {}
    if rep2k.get("mean") != bs2k["mean"] or rep2k.get("ci95_low") != bs2k["ci95_low"] or rep2k.get("ci95_high") != bs2k["ci95_high"]:
        errs.append(f"B1_4H summary bootstrap_2000 mismatch: rep={rep2k} ind={bs2k}")
    return {
        "ok": len(errs) == 0,
        "dir": str(rob_dir),
        "batch_id": rob_dir.name,
        "runs_verified": len(diffs),
        "bootstrap_2000": bs2k,
        "bootstrap_10000_v032_idx250_9750": bs10k_v032,
        "bootstrap_10000_v04_idx249_9749": bs10k_v04,
        "errors": errs,
    }


def _extract_markdown_sections(text: str) -> list[tuple[str, str]]:
    """Split a Markdown document into (heading_text, section_body) pairs strictly bounded by headings."""
    sections: list[tuple[str, str]] = []
    cur_h = ""
    cur_lines: list[str] = []
    for ln in text.splitlines():
        if ln.lstrip().startswith("#"):
            if cur_h or cur_lines:
                sections.append((cur_h, "\n".join(cur_lines)))
            cur_h = ln.lstrip().lstrip("#").strip()
            cur_lines = []
        else:
            cur_lines.append(ln)
    if cur_h or cur_lines:
        sections.append((cur_h, "\n".join(cur_lines)))
    return sections


def _verify_b1_4h_structured_table(
    tables: list[tuple[str, list[str], list[dict[str, str]]]],
    b1_4h_res: dict[str, Any],
    *,
    strict_tables: bool,
    full_text: str = "",
) -> list[str]:
    """Strictly verify the 4h robustness result INSIDE its structured table or dedicated 4h section (NEVER footnotes!)."""
    errs: list[str] = []
    b4 = b1_4h_res.get("bootstrap_2000")
    b4_10_old = b1_4h_res.get("bootstrap_10000_v032_idx250_9750")
    b4_10_new = b1_4h_res.get("bootstrap_10000_v04_idx249_9749")
    if not b4:
        return errs

    exp_mean = f"{b4['mean']:+.2f}"
    exp_wtl_variants = {f"{b4['wins']} / {b4['ties']} / {b4['losses']}", f"{b4['wins']}/{b4['ties']}/{b4['losses']}"}
    exp_ci_variants = {
        f"[+{b4_10_old['ci95_low']:.2f}, +{b4_10_old['ci95_high']:.2f}]",
        f"[{b4_10_old['ci95_low']:.2f}, {b4_10_old['ci95_high']:.2f}]",
        f"[+{b4_10_new['ci95_low']:.2f}, +{b4_10_new['ci95_high']:.2f}]",
        f"[{b4_10_new['ci95_low']:.2f}, {b4_10_new['ci95_high']:.2f}]",
    }

    matched_row: tuple[str, list[str], dict[str, str]] | None = None
    for sec, hdrs, rows in tables:
        has_mean_col = any("均值" in h for h in hdrs)
        has_ci_col = any("CI" in h or "区间" in h for h in hdrs)
        has_wtl_col = any("胜" in h and "负" in h for h in hdrs)
        if not (has_mean_col and (has_ci_col or has_wtl_col)):
            continue
        for r in rows:
            first_col_val = _strip_md(r[hdrs[0]])
            row_joined = " ".join(_strip_md(v) for v in r.values())
            if ("B1_4H" in first_col_val or "4h" in first_col_val.lower() or "legacy_b1_4h" in row_joined) and (
                "1001" in row_joined or "n=30" in row_joined or "30" in row_joined or "B2" in first_col_val or "B1_4H" in first_col_val
            ):
                if "2001" in row_joined or "120" in first_col_val:
                    continue
                matched_row = (sec, hdrs, r)
                break
        if matched_row is not None:
            break

    if matched_row is not None:
        sec, hdrs, rdoc = matched_row
        mean_col = next((h for h in hdrs if "均值" in h), None)
        wtl_col = next((h for h in hdrs if "胜" in h and "负" in h), None)
        ci_col = next((h for h in hdrs if ("10,000" in h or "10k" in h or "CI" in h or "区间" in h)), None)
        batch_col = next((h for h in hdrs if "批次" in h), None)

        if mean_col:
            got_m = _strip_md(rdoc[mean_col])
            if exp_mean not in got_m:
                errs.append(f"doc B1_4H mean mismatch in table [{sec}] col={mean_col}: expected {exp_mean!r} in {got_m!r}")
        if wtl_col:
            got_w = _strip_md(rdoc[wtl_col])
            if not any(v in got_w for v in exp_wtl_variants):
                errs.append(f"doc B1_4H W/T/L mismatch in table [{sec}] col={wtl_col}: expected one of {sorted(exp_wtl_variants)} in {got_w!r}")
        if ci_col:
            got_ci = _strip_md(rdoc[ci_col])
            if not any(v in got_ci for v in exp_ci_variants):
                errs.append(f"doc B1_4H 10k CI mismatch in table [{sec}] col={ci_col}: expected one of {sorted(exp_ci_variants)} in {got_ci!r}")
        if batch_col and b1_4h_res.get("batch_id"):
            got_b = _strip_md(rdoc[batch_col])
            exp_bid = str(b1_4h_res["batch_id"])
            if exp_bid not in got_b and "legacy_b1_4h" not in got_b:
                errs.append(f"doc B1_4H batch_id mismatch in table [{sec}] col={batch_col}: expected {exp_bid!r} in {got_b!r}")
        return errs

    # Fallback ONLY to a dedicated section heading explicitly about 4h / B1_4H (strictly scoped to THAT section, NEVER footnotes!)
    if full_text:
        for h_txt, body in _extract_markdown_sections(full_text):
            if ("4h" in h_txt.lower() or "b1_4h" in h_txt.lower()) and ("稳健" in h_txt or "锚点" in h_txt or "30" in h_txt):
                # Strip any footnote definitions/lines if someone appended them
                sec_lines = [ln for ln in body.splitlines() if not ln.lstrip().startswith("[^")]
                sec_body = "\n".join(sec_lines)
                if exp_mean not in sec_body:
                    errs.append(f"doc B1_4H mean mismatch in section [{h_txt}]: expected {exp_mean!r}")
                if not any(v in sec_body for v in exp_wtl_variants):
                    errs.append(f"doc B1_4H W/T/L mismatch in section [{h_txt}]: expected one of {sorted(exp_wtl_variants)}")
                if not any(v in sec_body for v in exp_ci_variants):
                    errs.append(f"doc B1_4H 10k CI mismatch in section [{h_txt}]: expected one of {sorted(exp_ci_variants)}")
                if b1_4h_res.get("batch_id"):
                    exp_bid = str(b1_4h_res["batch_id"])
                    if exp_bid not in sec_body and "legacy_b1_4h" not in sec_body:
                        errs.append(f"doc B1_4H batch_id mismatch in section [{h_txt}]: expected {exp_bid!r}")
                return errs

    if strict_tables:
        errs.append("doc missing required structured B1_4H (4h robustness, seeds 1001..1030) table or section")
    return errs


def _verify_doc_consistency(
    doc_path: Path,
    *,
    q_res: dict[str, Any],
    p_res: dict[str, Any],
    f_res: dict[str, Any],
    strict_tables: bool = False,
    b1_4h_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Structured section/header/row/column verification of Markdown docs against actual batch artifacts."""
    errs: list[str] = []
    text = doc_path.read_text(encoding="utf-8")
    tables = _parse_markdown_tables_with_sections(text)

    for label, res in (("quick", q_res), ("primary", p_res), ("full", f_res)):
        if str(res["batch_id"]) not in text:
            errs.append(f"doc missing {label} batch_id {res['batch_id']}")
        if str(res["code_fingerprint"]) not in text:
            errs.append(f"doc missing {label} code_fingerprint {res['code_fingerprint']}")
    if "file:///" in text:
        errs.append("doc contains forbidden absolute file:/// link (must use repo-relative links)")

    # 1. Primary per-seed detail table
    pair_table = None
    for sec, hdrs, rows in tables:
        if "种子" in hdrs and "目标买方" in hdrs and "货款节省" in hdrs and "任务价值变化" in hdrs:
            pair_table = (sec, hdrs, rows)
            break
    if pair_table is None:
        errs.append("doc missing required structured primary per-seed detail table")
    else:
        sec, hdrs, rows = pair_table
        b2_col = next((h for h in hdrs if "B2" in h and "净效用" in h), None)
        b1_col = next((h for h in hdrs if "B1" in h and "净效用" in h), None)
        diff_col = (
            next((h for h in hdrs if "差值" in h and ("v0.4" in h or "v0.3.2" in h)), None)
            or next((h for h in hdrs if "差值" in h), None)
        )
        if not (b2_col and b1_col and diff_col):
            errs.append(f"doc primary table [{sec}] missing expected columns: {hdrs}")
        else:
            row_by_seed = {_strip_md(r["种子"]): r for r in rows}
            p_pairs = sorted(p_res["summary"]["primary_pairs"], key=lambda x: int(x["master_seed"]))
            if len(rows) != len(p_pairs):
                errs.append(f"doc primary table [{sec}] row count {len(rows)} != expected {len(p_pairs)}")
            role_by_seed = {}
            for rk, alist in p_res["agents_by_run"].items():
                if rk.endswith("__REF_B2_S2"):
                    for a in alist:
                        role_by_seed[(int(a["master_seed"]), a["agent_id"])] = a["role"]

            def _fi(v: int) -> str:
                return f"+{v}" if v > 0 else str(v)

            for pr in p_pairs:
                sd = int(pr["master_seed"])
                rdoc = row_by_seed.get(str(sd))
                if rdoc is None:
                    errs.append(f"doc primary table [{sec}] missing row for seed={sd}")
                    continue
                exp_role = "REGULAR" if "REGULAR" in role_by_seed[(sd, pr["agent_id"])] else "RUSH"
                for col, exp_val in (
                    ("目标买方", pr["agent_id"]),
                    ("角色", exp_role),
                    (b2_col, _fi(int(pr["a_utility_fen"]))),
                    (b1_col, _fi(int(pr["b_utility_fen"]))),
                    (diff_col, _fi(int(pr["diff_fen"]))),
                    ("货款节省", _fi(int(pr["cash_payment_saving_fen"]))),
                    ("摩擦节省", _fi(int(pr["friction_saving_fen"]))),
                    ("任务价值变化", _fi(int(pr["task_value_delta_fen"]))),
                    ("多完成任务", _fi(int(pr["extra_tasks"]))),
                ):
                    if col in rdoc and _strip_md(rdoc[col]) != exp_val:
                        errs.append(f"doc primary table [{sec}] seed={sd} col={col}: expected={exp_val!r} got={_strip_md(rdoc[col])!r}")

    # 2. BASE single-buyer table
    sb_table = None
    for sec, hdrs, rows in tables:
        if any("策略" in h and "BASE" in h for h in hdrs) and any("均值净效用" in h for h in hdrs):
            sb_table = (sec, hdrs, rows)
            break
    if sb_table is None:
        if strict_tables:
            errs.append("doc missing required BASE single-buyer table")
    else:
        sec, hdrs, rows = sb_table
        strat_col = next(h for h in hdrs if "策略" in h)
        u_col = next(h for h in hdrs if "均值净效用" in h)
        cash_col = next((h for h in hdrs if "现金变化" in h), None)
        abs_col = next((h for h in hdrs if "绝对负效用率" in h), None)
        sb_map = f_res["summary"]["single_buyer_by_shock"]["BASE"]
        seen_sb: set[str] = set()
        for rdoc in rows:
            raw_s = _strip_md(rdoc[strat_col]).split()[0]
            if raw_s in sb_map:
                seen_sb.add(raw_s)
                st = sb_map[raw_s]
                if _strip_md(rdoc[u_col]) != f"{st['mean_net_utility_fen']:.2f}":
                    errs.append(f"doc single-buyer [{sec}] {raw_s} col={u_col} mismatch")
                if cash_col and _strip_md(rdoc[cash_col]) != f"{st['mean_cash_delta_fen']:+.2f}":
                    errs.append(f"doc single-buyer [{sec}] {raw_s} col={cash_col} mismatch")
                if abs_col:
                    ar = st["abs_negative_utility_rate"]
                    exp_ar = f"{ar['value']*100:.2f}% ({ar['numerator']}/{ar['denominator']})"
                    if _strip_md(rdoc[abs_col]) != exp_ar:
                        errs.append(f"doc single-buyer [{sec}] {raw_s} col={abs_col} mismatch")
        if strict_tables and not {"B0", "B1", "B2", "B3"}.issubset(seen_sb):
            errs.append(f"doc single-buyer table [{sec}] missing required strategies: seen={sorted(seen_sb)}")

    # 3. BASE market-wide table
    mw_table = None
    for sec, hdrs, rows in tables:
        if any("策略组合" in h for h in hdrs) and any("买方人均" in h for h in hdrs) and any("卖方人均" in h for h in hdrs):
            mw_table = (sec, hdrs, rows)
            break
    if mw_table is None:
        if strict_tables:
            errs.append("doc missing required BASE market-wide two-sided table")
    else:
        sec, hdrs, rows = mw_table
        combo_col = next(h for h in hdrs if "策略组合" in h)
        w_col = next(h for h in hdrs if "总福利" in h)
        bu_col = next(h for h in hdrs if "买方人均" in h)
        su_col = next(h for h in hdrs if "卖方人均" in h)
        mw_map = f_res["summary"]["market_wide_by_shock"]["BASE"]
        seen_mw: set[str] = set()
        for rdoc in rows:
            raw_c = _strip_md(rdoc[combo_col]).split()[0]
            if raw_c in mw_map:
                seen_mw.add(raw_c)
                st = mw_map[raw_c]
                if _strip_md(rdoc[w_col]) != f"{st['mean_welfare_fen']:.1f}":
                    errs.append(f"doc market-wide [{sec}] {raw_c} W mismatch")
                if _strip_md(rdoc[bu_col]) != f"{st['mean_buyer_utility_fen']:.2f}":
                    errs.append(f"doc market-wide [{sec}] {raw_c} buyer_mean mismatch")
                if _strip_md(rdoc[su_col]) != f"{st['mean_seller_utility_fen']:.2f}":
                    errs.append(f"doc market-wide [{sec}] {raw_c} seller_mean mismatch")
        if strict_tables and not {"B0+S0", "B1+S1", "B2+S2", "B3+S3"}.issubset(seen_mw):
            errs.append(f"doc market-wide table [{sec}] missing required combos")

    # 4. Stress timing table
    stress_table = None
    for sec, hdrs, rows in tables:
        if any("最晚锁单" in h for h in hdrs) and any("冲击情景" in h for h in hdrs):
            stress_table = (sec, hdrs, rows)
            break
    if stress_table is None:
        if strict_tables:
            errs.append("doc missing required stress timing & latest-lock table")
    else:
        sec, hdrs, rows = stress_table
        sh_col = next(h for h in hdrs if "冲击情景" in h)
        lk_col = next(h for h in hdrs if "最晚锁单" in h)
        for rdoc in rows:
            sh = _strip_md(rdoc[sh_col]).split()[0]
            if sh in ALL_SHOCKS:
                offs = [
                    int(r["latest_lock_offset_s"])
                    for rk, r in f_res["runs_by_key"].items()
                    if rk.startswith(f"{sh}__") and rk.endswith("__REF_B2_S2") and r.get("latest_lock_offset_s", "") != ""
                ]
                if offs:
                    exp_max = max(offs)
                    got_cell = _strip_md(rdoc[lk_col]).replace(",", "")
                    if f"{exp_max}s" not in got_cell:
                        errs.append(f"doc stress timing [{sec}] {sh} latest_lock_offset mismatch: expected {exp_max}s in {got_cell!r}")

    # 5. Strictly verify B1_4H inside its structured table (NEVER substring matching across footnotes!)
    if b1_4h_res is not None and b1_4h_res.get("ok"):
        errs.extend(_verify_b1_4h_structured_table(tables, b1_4h_res, strict_tables=strict_tables, full_text=text))

    return {"ok": len(errs) == 0, "doc_path": str(doc_path), "tables_parsed": len(tables), "errors": errs}


def _verify_v041_suite_doc(
    doc_path: Path,
    *,
    results: dict[str, dict[str, Any]],
    b1_4h_res: dict[str, Any] | None = None,
    strict_tables: bool = True,
) -> dict[str, Any]:
    """Structured section/header/row/column verification for v0.4.1 suite reports (e.g. docs/V0.4.1_RESULTS_ZH.md)."""
    errs: list[str] = []
    if not doc_path.exists():
        return {"ok": False, "doc_path": str(doc_path), "tables_parsed": 0, "errors": [f"Doc missing: {doc_path}"]}
    text = doc_path.read_text(encoding="utf-8")
    if "file:///" in text:
        errs.append("doc contains forbidden absolute file:/// link")
    tables = _parse_markdown_tables_with_sections(text)

    # Check code_fingerprint present
    any_fp = next((str(r["code_fingerprint"]) for r in results.values() if r.get("code_fingerprint")), None)
    if any_fp and any_fp not in text:
        errs.append(f"doc missing suite code_fingerprint {any_fp}")

    # 1. Verify Group A B1_4H 4h table if present/strict
    if b1_4h_res is not None and b1_4h_res.get("ok"):
        errs.extend(_verify_b1_4h_structured_table(tables, b1_4h_res, strict_tables=strict_tables, full_text=text))

    # 2. Verify Group A dynamic_val_3001_3120 BASE B4 - B2 inside a structured table
    val_res = results.get("dynamic_val_3001_3120")
    if val_res and val_res.get("ok"):
        val_diffs = [
            int(next(a["net_utility_fen"] for a in val_res["agents_by_run"][f"BASE__s{sd}__SB_B4"] if a["agent_id"] == val_res["runs_by_key"][f"BASE__s{sd}__SB_B4"]["target_buyer_id"]))
            - int(next(a["net_utility_fen"] for a in val_res["agents_by_run"][f"BASE__s{sd}__REF_B2_S2"] if a["agent_id"] == val_res["runs_by_key"][f"BASE__s{sd}__SB_B4"]["target_buyer_id"]))
            for sd in range(3001, 3121)
        ]
        ind_val = _independent_bootstrap_v04(val_diffs, n_resamples=10000)
        exp_m = f"{ind_val['mean']:+.2f}"
        exp_wtl = f"{ind_val['wins']}/{ind_val['ties']}/{ind_val['losses']}"
        exp_ci = f"[{ind_val['ci95_low']:+.2f}, {ind_val['ci95_high']:+.2f}]"
        exp_ci_plain = f"[{ind_val['ci95_low']:.2f}, {ind_val['ci95_high']:.2f}]"
        found_val_row = False
        for sec, hdrs, rows in tables:
            m_col = next((h for h in hdrs if "均值" in h), None)
            ci_col = next((h for h in hdrs if "95%" in h or "CI" in h or "区间" in h), None)
            wtl_col = next((h for h in hdrs if "胜" in h and "负" in h), None)
            if not (m_col and ci_col):
                continue
            for r in rows:
                row_txt = " ".join(_strip_md(v) for v in r.values())
                if ("3001" in row_txt or "A 组" in row_txt or "旧验证集" in row_txt) and ("B4" in row_txt and "B2" in row_txt):
                    found_val_row = True
                    if exp_m not in _strip_md(r[m_col]):
                        errs.append(f"doc Group A val table [{sec}] mean mismatch: expected {exp_m} in {r[m_col]!r}")
                    got_ci = _strip_md(r[ci_col])
                    if exp_ci not in got_ci and exp_ci_plain not in got_ci:
                        errs.append(f"doc Group A val table [{sec}] CI mismatch: expected {exp_ci} in {got_ci!r}")
                    if wtl_col and exp_wtl not in _strip_md(r[wtl_col]).replace(" ", ""):
                        errs.append(f"doc Group A val table [{sec}] W/T/L mismatch: expected {exp_wtl} in {r[wtl_col]!r}")
                    break
            if found_val_row:
                break
        if strict_tables and not found_val_row:
            errs.append("doc missing required structured Group A (3001-3120 B4-B2) summary table row")

    # 3. Verify Group C confirmatory 5-shock primary test + 5-shock per-shock Bonferroni 99% table!
    c_res = results.get("group_c_oos")
    if c_res and c_res.get("ok"):
        c_seeds = sorted({int(r["master_seed"]) for r in c_res["runs_by_key"].values()})
        sums_5 = []
        by_sh_diffs: dict[str, list[int]] = {sh: [] for sh in ALL_SHOCKS}
        for sd in c_seeds:
            tb = c_res["runs_by_key"][f"BASE__s{sd}__SB_B4"]["target_buyer_id"]
            s_tot = 0
            for sh in ALL_SHOCKS:
                u4 = int(next(a["net_utility_fen"] for a in c_res["agents_by_run"][f"{sh}__s{sd}__SB_B4"] if a["agent_id"] == tb))
                u2 = int(next(a["net_utility_fen"] for a in c_res["agents_by_run"][f"{sh}__s{sd}__REF_B2_S2"] if a["agent_id"] == tb))
                d_sh = u4 - u2
                by_sh_diffs[sh].append(d_sh)
                s_tot += d_sh
            sums_5.append(s_tot)
        ind_c5 = _independent_bootstrap_v04(sums_5, n_resamples=10000, divisor=5.0)

        # Find Group C 5-shock Bonferroni table
        c_tbl = None
        for sec, hdrs, rows in tables:
            if any("99%" in h or "Bonferroni" in h for h in hdrs) and any("均值" in h for h in hdrs):
                c_tbl = (sec, hdrs, rows)
                break
        if c_tbl is None:
            if strict_tables:
                errs.append("doc missing required Group C 5-shock Bonferroni 99% table")
        else:
            sec, hdrs, rows = c_tbl
            m_col = next(h for h in hdrs if "均值" in h)
            c95_col = next((h for h in hdrs if "95%" in h), None)
            c99_col = next(h for h in hdrs if "99%" in h or "Bonferroni" in h)
            wtl_col = next((h for h in hdrs if "胜" in h and "负" in h), None)
            seen_sh: set[str] = set()
            seen_main = False
            for r in rows:
                k0 = _strip_md(r[hdrs[0]])
                if k0 in ALL_SHOCKS:
                    seen_sh.add(k0)
                    ind_s = _independent_bootstrap_v04(by_sh_diffs[k0], n_resamples=10000)
                    exp_m = f"{ind_s['mean']:+.2f}"
                    if exp_m not in _strip_md(r[m_col]):
                        errs.append(f"doc Group C [{sec}] {k0} mean mismatch: expected {exp_m} in {r[m_col]!r}")
                    if c95_col:
                        g95 = _strip_md(r[c95_col])
                        if f"{ind_s['ci95_low']:.2f}" not in g95 or f"{ind_s['ci95_high']:.2f}" not in g95:
                            errs.append(f"doc Group C [{sec}] {k0} CI95 mismatch: expected [{ind_s['ci95_low']:.2f}, {ind_s['ci95_high']:.2f}] in {g95!r}")
                    g99 = _strip_md(r[c99_col])
                    if f"{ind_s['ci99_low']:.2f}" not in g99 or f"{ind_s['ci99_high']:.2f}" not in g99:
                        errs.append(f"doc Group C [{sec}] {k0} CI99 mismatch: expected [{ind_s['ci99_low']:.2f}, {ind_s['ci99_high']:.2f}] in {g99!r}")
                    if wtl_col:
                        exp_wtl = f"{ind_s['wins']}/{ind_s['ties']}/{ind_s['losses']}"
                        if exp_wtl not in _strip_md(r[wtl_col]).replace(" ", ""):
                            errs.append(f"doc Group C [{sec}] {k0} W/T/L mismatch: expected {exp_wtl} in {r[wtl_col]!r}")
                elif "五情景等权" in k0 or "主检验" in k0 or "EQUAL_WEIGHT" in k0:
                    seen_main = True
                    exp_m = f"{ind_c5['mean']:+.2f}"
                    if exp_m not in _strip_md(r[m_col]):
                        errs.append(f"doc Group C [{sec}] 5-shock primary mean mismatch: expected {exp_m} in {r[m_col]!r}")
                    if c95_col:
                        g95 = _strip_md(r[c95_col])
                        if f"{ind_c5['ci95_low']:.2f}" not in g95 or f"{ind_c5['ci95_high']:.2f}" not in g95:
                            errs.append(f"doc Group C [{sec}] 5-shock primary CI95 mismatch")
            if strict_tables and seen_sh != set(ALL_SHOCKS):
                errs.append(f"doc Group C table [{sec}] missing shocks: {sorted(set(ALL_SHOCKS) - seen_sh)}")
            if strict_tables and not seen_main:
                errs.append(f"doc Group C table [{sec}] missing 5-shock equal-weight primary row")

    return {"ok": len(errs) == 0, "doc_path": str(doc_path), "tables_parsed": len(tables), "errors": errs}


def _verify_invariances() -> dict[str, Any]:
    """Verify serial vs parallel, PYTHONHASHSEED, cross-restart recovery, and small checkpoint resume."""
    from tokenx.c2c.sim.experiment import run_backtest_batch

    errs: list[str] = []
    with tempfile.TemporaryDirectory(prefix="tokenx_ver_inv_") as td:
        root = Path(td)
        s1 = run_backtest_batch(batch_id="ser", mode="primary", out_dir=root / "ser", preset="demo", shocks=["BASE"], seeds=[7, 11], experiments=["primary"], max_workers=1, bootstrap_resamples=200)
        s2 = run_backtest_batch(batch_id="par", mode="primary", out_dir=root / "par", preset="demo", shocks=["BASE"], seeds=[7, 11], experiments=["primary"], max_workers=2, bootstrap_resamples=200)
        if s1["primary_test_b2_vs_b1_base"] != s2["primary_test_b2_vs_b1_base"]:
            errs.append("Serial vs parallel mismatch")

        code = (
            "import tempfile; from pathlib import Path; "
            "from tokenx.c2c.sim.workload import generate_world_blueprint; "
            "from tokenx.c2c.sim.scenario import load_strategy_params; "
            "from tokenx.c2c.sim.strategies import build_strategy; "
            "from tokenx.c2c.sim.engine import SimulationEngine; "
            "bp = generate_world_blueprint(preset='demo', shock_name='BASE', master_seed=7); "
            "strats = {a.agent_id: build_strategy('B2' if a.side=='BUYER' else 'S2') for a in bp.agents}; "
            "td = tempfile.TemporaryDirectory(); "
            "eng = SimulationEngine(db_path=Path(td.name)/'s.db', blueprint=bp, strategies=strats, strategy_params=load_strategy_params()); "
            "s = eng.run_to_end(); eng.close(); print(s['result_digest'])"
        )
        env1 = {**dict(os.environ), "PYTHONPATH": "src", "PYTHONHASHSEED": "111"}
        env2 = {**dict(os.environ), "PYTHONPATH": "src", "PYTHONHASHSEED": "99999"}
        d1 = subprocess.check_output([sys.executable, "-c", code], env=env1, text=True).strip()
        d2 = subprocess.check_output([sys.executable, "-c", code], env=env2, text=True).strip()
        if d1 != d2:
            errs.append(f"PYTHONHASHSEED mismatch: {d1} != {d2}")

        m1 = SimManager(root / "sr1", root / "sb1")
        cr = m1.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2")
        rid = cr["meta"]["run_id"]
        st23 = m1.advance_run(rid, delta_minutes=33)
        m1.close_all()
        m2 = SimManager(root / "sr1", root / "sb1")
        st23_after = m2.get_run_state(rid)
        st53_after = m2.advance_run(rid, delta_minutes=30)
        m2.close_all()
        if st23["live_book"] != st23_after["live_book"] or st53_after["meta"]["sim_time_display"] != "2026-12-31 18:53:00":
            errs.append(f"Restart recovery mismatch: {st53_after['meta']['sim_time_display']}")

        s_res = run_backtest_batch(batch_id="ser", mode="primary", out_dir=root / "ser", preset="demo", shocks=["BASE"], seeds=[7, 11], experiments=["primary"], max_workers=1, resume=True, bootstrap_resamples=200)
        if s_res["primary_test_b2_vs_b1_base"] != s1["primary_test_b2_vs_b1_base"]:
            errs.append("Checkpoint resume mismatch")

    return {"ok": len(errs) == 0, "errors": errs}


def _check_historical_diffs(
    *,
    f_res: dict[str, Any] | None,
    suite_results: dict[str, dict[str, Any]] | None,
    v031_full: str,
    v032_full: str,
    v040_suite: str,
) -> tuple[dict[str, Any], list[str]]:
    """Explicit historical cross-version reconciliation (missing dirs, incomplete keys, or unexpected diffs FAIL exit code!)."""
    out: dict[str, Any] = {}
    errs: list[str] = []

    for h_label, h_arg, expect_zero_diffs in (("v031", v031_full, False), ("v032", v032_full, True)):
        if not h_arg:
            out[h_label] = {"status": "SKIPPED", "available": False}
            continue
        h_dir = Path(h_arg)
        if not (h_dir / "runs.csv").exists():
            msg = f"Explicitly requested historical {h_label} runs.csv missing: {h_dir}"
            out[h_label] = {"status": "FAILED", "available": False, "error": msg}
            errs.append(msg)
            continue
        if f_res is None or not f_res.get("ok"):
            msg = f"Cannot diff {h_label}: legacy_full batch verification failed"
            out[h_label] = {"status": "FAILED", "available": False, "error": msg}
            errs.append(msg)
            continue
        h_runs = {r["run_key"]: r for r in _read_csv(h_dir / "runs.csv")}
        new_keys = set(f_res["runs_by_key"].keys())
        old_keys = set(h_runs.keys())
        missing_k = sorted(new_keys - old_keys)
        extra_k = sorted(old_keys - new_keys)
        in_matches = 0
        w_diffs = 0
        vol_diffs = 0
        for rk in sorted(new_keys & old_keys):
            nr, hr = f_res["runs_by_key"][rk], h_runs[rk]
            if nr["input_digest"] == hr["input_digest"]:
                in_matches += 1
            if int(nr["welfare_fen"]) != int(hr["welfare_fen"]):
                w_diffs += 1
            if int(nr["settled_volume_fen"]) != int(hr["settled_volume_fen"]):
                vol_diffs += 1
        h_ok = (len(missing_k) == 0 and len(extra_k) == 0 and in_matches == len(new_keys))
        if expect_zero_diffs and (w_diffs > 0 or vol_diffs > 0):
            h_ok = False
        if not h_ok:
            errs.append(
                f"Historical {h_label} diff check failed: missing={len(missing_k)} extra={len(extra_k)} "
                f"input_matches={in_matches}/{len(new_keys)} w_diffs={w_diffs} vol_diffs={vol_diffs}"
            )
        out[h_label] = {
            "status": "PASSED" if h_ok else "FAILED",
            "available": True,
            "path": str(h_dir),
            "compared_runs": len(new_keys & old_keys),
            "missing_keys": len(missing_k),
            "extra_keys": len(extra_k),
            "input_digest_matches": in_matches,
            "welfare_diff_runs": w_diffs,
            "settled_volume_diff_runs": vol_diffs,
        }

    if not v040_suite:
        out["v040_suite"] = {"status": "SKIPPED", "available": False}
    else:
        h_root = Path(v040_suite)
        slots = [
            "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
            "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
        ]
        if not h_root.exists() or suite_results is None:
            msg = f"Explicitly requested historical v040_suite missing: {h_root}"
            out["v040_suite"] = {"status": "FAILED", "available": False, "error": msg}
            errs.append(msg)
        else:
            econ_cols = (
                "input_digest", "welfare_fen", "buyer_utility_sum_fen", "seller_utility_sum_fen",
                "tasks_completed", "locked_count", "settled_count", "settled_volume_fen", "markdown_triggered_count",
            )
            slot_stats: dict[str, Any] = {}
            total_cmp = 0
            total_econ_diffs = 0
            first_diff: dict[str, Any] | None = None
            for sl in slots:
                hp = h_root / sl / "runs.csv"
                if not hp.exists():
                    msg = f"Historical v040_suite missing {sl}/runs.csv"
                    errs.append(msg)
                    slot_stats[sl] = {"ok": False, "error": msg}
                    continue
                n_res = suite_results.get(sl)
                if not n_res or not n_res.get("ok"):
                    msg = f"New suite batch {sl} failed verification"
                    errs.append(msg)
                    slot_stats[sl] = {"ok": False, "error": msg}
                    continue
                h_runs = {r["run_key"]: r for r in _read_csv(hp)}
                n_runs = n_res["runs_by_key"]
                if set(h_runs.keys()) != set(n_runs.keys()):
                    msg = f"v040_suite/{sl} key set mismatch: old={len(h_runs)} new={len(n_runs)}"
                    errs.append(msg)
                    slot_stats[sl] = {"ok": False, "error": msg}
                    continue
                sl_diffs = 0
                for rk in sorted(n_runs.keys()):
                    total_cmp += 1
                    nr, hr = n_runs[rk], h_runs[rk]
                    for col in econ_cols:
                        if str(nr[col]) != str(hr[col]):
                            sl_diffs += 1
                            total_econ_diffs += 1
                            if first_diff is None:
                                first_diff = {"slot": sl, "run_key": rk, "field": col, "v040": hr[col], "v041": nr[col]}
                            break
                if sl_diffs > 0:
                    errs.append(f"v040_suite/{sl} has {sl_diffs} economic diffs vs v0.4.1 Group A")
                slot_stats[sl] = {"ok": sl_diffs == 0, "compared_runs": len(n_runs), "econ_diff_runs": sl_diffs}
            out["v040_suite"] = {
                "status": "PASSED" if (total_econ_diffs == 0 and total_cmp == 7464 and all(v.get("ok") for v in slot_stats.values())) else "FAILED",
                "available": True,
                "path": str(h_root),
                "total_compared_runs": total_cmp,
                "total_econ_diff_runs": total_econ_diffs,
                "first_diff": first_diff,
                "by_slot": slot_stats,
            }

    return out, errs


def _compute_appendix_digests(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Independently compute the 7 Appendix reference SHA-256 digests strictly from actual CSV outputs."""
    a_slots = [
        "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
        "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
    ]
    computed: dict[str, Any] = {}
    errors: list[str] = []

    # 1. A_ALL (7,464 rows)
    a_rows: list[list[Any]] = []
    if all(results.get(sl) and results[sl].get("ok") for sl in a_slots):
        for sl in a_slots:
            for r in results[sl]["runs_by_key"].values():
                a_rows.append(
                    [
                        sl,
                        str(r["run_key"]),
                        str(r["input_digest"]),
                        int(r["welfare_fen"]),
                        int(r["buyer_utility_sum_fen"]),
                        int(r["seller_utility_sum_fen"]),
                        int(r["tasks_completed"]),
                        int(r["locked_count"]),
                        int(r["settled_count"]),
                        int(r["settled_volume_fen"]),
                        int(r["markdown_triggered_count"]),
                    ]
                )
        dig = _reference_digest(a_rows)
        ok = (len(a_rows) == 7464 and dig == APPENDIX_REFERENCE_DIGESTS["A_ALL"])
        computed["A_ALL"] = {"rows": len(a_rows), "actual": dig, "expected": APPENDIX_REFERENCE_DIGESTS["A_ALL"], "match": ok}
        if not ok:
            errors.append(f"Appendix digest A_ALL mismatch: actual={dig} expected={APPENDIX_REFERENCE_DIGESTS['A_ALL']}")

    # 2. A_PRIMARY (120 rows)
    val_res = results.get("dynamic_val_3001_3120")
    if val_res and val_res.get("ok"):
        p_rows: list[list[Any]] = []
        for sd in range(3001, 3121):
            rk4, rk2 = f"BASE__s{sd}__SB_B4", f"BASE__s{sd}__REF_B2_S2"
            tb = val_res["runs_by_key"][rk4]["target_buyer_id"]
            u4 = int(next(a["net_utility_fen"] for a in val_res["agents_by_run"][rk4] if a["agent_id"] == tb))
            u2 = int(next(a["net_utility_fen"] for a in val_res["agents_by_run"][rk2] if a["agent_id"] == tb))
            p_rows.append([sd, u4 - u2])
        dig = _reference_digest(p_rows)
        ok = (len(p_rows) == 120 and sum(x[1] for x in p_rows) == 33216 and dig == APPENDIX_REFERENCE_DIGESTS["A_PRIMARY"])
        computed["A_PRIMARY"] = {"rows": len(p_rows), "sum": sum(x[1] for x in p_rows), "actual": dig, "expected": APPENDIX_REFERENCE_DIGESTS["A_PRIMARY"], "match": ok}
        if not ok:
            errors.append(f"Appendix digest A_PRIMARY mismatch: actual={dig} expected={APPENDIX_REFERENCE_DIGESTS['A_PRIMARY']}")

    # 3. B 4 single-buyer variants + G2 (120 rows each)
    b_res = results.get("group_b_ablation")
    if b_res and b_res.get("ok"):
        for lbl, arm_id in (
            ("PRIOR_ONLY", "SB_B4_PRIOR_ONLY"),
            ("UNIFORM_START", "SB_B4_UNIFORM_START"),
            ("HOLD_RATE", "SB_B4_HOLD_RATE"),
            ("NO_WAIT", "SB_B4_NO_WAIT"),
        ):
            b_rows: list[list[Any]] = []
            for sd in range(3001, 3121):
                rk = f"BASE__s{sd}__{arm_id}"
                r = b_res["runs_by_key"][rk]
                tb = r["target_buyer_id"]
                ag = next(a for a in b_res["agents_by_run"][rk] if a["agent_id"] == tb)
                spent = -int(ag["cash_delta_fen"])
                b_rows.append(
                    [
                        sd,
                        int(ag["net_utility_fen"]),
                        int(r["welfare_fen"]),
                        int(ag["completed_task_value_fen"]),
                        int(ag["tasks_completed"]),
                        int(spent),
                        int(ag["settled_buys"]),
                    ]
                )
            dig = _reference_digest(b_rows)
            ok = (len(b_rows) == 120 and dig == APPENDIX_REFERENCE_DIGESTS[lbl])
            computed[lbl] = {"rows": len(b_rows), "actual": dig, "expected": APPENDIX_REFERENCE_DIGESTS[lbl], "match": ok}
            if not ok:
                errors.append(f"Appendix digest {lbl} mismatch: actual={dig} expected={APPENDIX_REFERENCE_DIGESTS[lbl]}")

        g2_rows: list[list[Any]] = []
        for sd in range(3001, 3121):
            rk = f"BASE__s{sd}__MW_B4_2H_S4"
            r = b_res["runs_by_key"][rk]
            trs = [t for t in b_res["trades_by_run"][rk] if t["status"] == "SETTLED"]
            n_3h = sum(1 for t in trs if int(t["entry_term_s"]) == 10800)
            n_lt2h = sum(1 for t in trs if int(t["lock_remaining_s"]) < 7200)
            g2_rows.append(
                [
                    sd,
                    int(r["welfare_fen"]),
                    int(r["buyer_utility_sum_fen"]),
                    int(r["seller_utility_sum_fen"]),
                    int(r["tasks_completed"]),
                    int(r["settled_count"]),
                    int(n_3h),
                    int(n_lt2h),
                ]
            )
        dig = _reference_digest(g2_rows)
        ok = (len(g2_rows) == 120 and dig == APPENDIX_REFERENCE_DIGESTS["G2"])
        computed["G2"] = {"rows": len(g2_rows), "actual": dig, "expected": APPENDIX_REFERENCE_DIGESTS["G2"], "match": ok}
        if not ok:
            errors.append(f"Appendix digest G2 mismatch: actual={dig} expected={APPENDIX_REFERENCE_DIGESTS['G2']}")

    return {"ok": len(errors) == 0 and len(computed) >= 2, "digests": computed, "errors": errors}


def _run_suite_verification(args: argparse.Namespace, *, is_v041_suite: bool) -> int:
    suite_root = Path(args.v041_suite_root if is_v041_suite else args.v04_suite_root)
    default_proto = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "tokenx"
        / "c2c"
        / "sim"
        / "configs"
        / ("experiment_protocol_v041.json" if is_v041_suite else "experiment_protocol_v04.json")
    )
    proto_path = Path(args.strict_protocol) if args.strict_protocol else default_proto
    protocol_cfg = _strict_json_loads(proto_path.read_text(encoding="utf-8"))
    expected_fp = args.allow_historical_fingerprint or compute_code_fingerprint()
    expected_ver = None if args.allow_historical_fingerprint else str(protocol_cfg.get("engine_version", ENGINE_VERSION))

    batch_slots = [
        "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
        "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
    ]
    if is_v041_suite:
        batch_slots.extend(["group_b_ablation", "group_c_oos", "group_d_shift"])

    protocol_errors: list[str] = []
    seen_paths: dict[Path, str] = {}
    batch_dirs: dict[str, Path] = {}
    for slot in batch_slots:
        bdir = suite_root / slot
        rp = bdir.resolve()
        if rp in seen_paths:
            protocol_errors.append(f"Duplicate batch dir for {slot} and {seen_paths[rp]}: {rp}")
        seen_paths[rp] = slot
        batch_dirs[slot] = bdir

    w_cache: dict[tuple[Any, ...], Any] = {}
    results: dict[str, dict[str, Any]] = {}
    seen_bids: dict[str, str] = {}
    fps: set[str] = set()
    total_runs_verified = 0

    for slot in batch_slots:
        spec = dict(protocol_cfg["batches"][slot])
        mm = spec.get("market_mode", "LEGACY")
        if mm == "LEGACY":
            spec["scenario_version"] = protocol_cfg["legacy_scenario_version"]
            spec["strategy_params_version"] = protocol_cfg["legacy_strategy_params_version"]
        else:
            spec["scenario_version"] = protocol_cfg["dynamic_scenario_version"]
            spec["strategy_params_version"] = protocol_cfg["dynamic_strategy_params_version"]
        res = verify_batch_dir(
            batch_dirs[slot],
            protocol_spec=spec,
            expected_code_fingerprint=expected_fp,
            expected_engine_version=expected_ver,
            world_cache=w_cache,
        )
        results[slot] = res
        total_runs_verified += int(res.get("runs_verified", 0))
        bid = res.get("batch_id")
        if bid:
            if bid in seen_bids:
                protocol_errors.append(f"Duplicate batch_id across {slot} & {seen_bids[bid]}: {bid}")
            seen_bids[bid] = slot
        if res.get("code_fingerprint"):
            fps.add(str(res["code_fingerprint"]))

    if len(fps) > 1:
        protocol_errors.append(f"Inconsistent code_fingerprint across batches: {sorted(fps)}")
    if total_runs_verified != int(protocol_cfg["total_planned_runs"]):
        protocol_errors.append(f"Total verified runs {total_runs_verified} != planned {protocol_cfg['total_planned_runs']}")

    cross_errors: list[str] = []
    p_res = results["legacy_primary"]
    f_res = results["legacy_full"]
    if p_res["ok"] and f_res["ok"]:
        for rk, pr in p_res["runs_by_key"].items():
            fr = f_res["runs_by_key"].get(rk)
            if fr is None:
                cross_errors.append(f"legacy_primary key missing in legacy_full: {rk}")
                continue
            for fld in ("input_digest", "result_digest", "welfare_fen", "settled_count", "locked_count", "tasks_completed", "markdown_triggered_count"):
                if pr[fld] != fr[fld]:
                    cross_errors.append(f"legacy_primary vs legacy_full {rk}.{fld}: {pr[fld]} != {fr[fld]}")
            if p_res["agents_by_run"][rk] != f_res["agents_by_run"][rk]:
                cross_errors.append(f"legacy_primary vs legacy_full agents mismatch: {rk}")
    b1_4h_paired_check = _verify_b1_4h_artifacts(batch_dirs["legacy_b1_4h"], ref_res=f_res if f_res["ok"] else None)
    if not b1_4h_paired_check["ok"]:
        cross_errors.extend(b1_4h_paired_check["errors"])

    # Rotation balance for Group A val (3001..3120) & Group C (4001..4120)
    rotation_checks: dict[str, Any] = {}
    for chk_slot, sd_start, sd_end, req_count in (
        ("dynamic_val_3001_3120", 3001, 3121, 15),
        *( [("group_c_oos", 4001, 4121, 15)] if is_v041_suite else [] ),
    ):
        vres = results.get(chk_slot)
        if vres and vres["ok"]:
            b_cnt: Counter[str] = Counter()
            r_cnt: Counter[str] = Counter()
            for sd in range(sd_start, sd_end):
                rk = f"BASE__s{sd}__SB_B4"
                tb = vres["runs_by_key"][rk]["target_buyer_id"]
                b_cnt[tb] += 1
                ag = next(a for a in vres["agents_by_run"][rk] if a["agent_id"] == tb)
                r_cnt[ag["role"]] += 1
            rotation_checks[chk_slot] = {"by_buyer": dict(sorted(b_cnt.items())), "by_role": dict(sorted(r_cnt.items()))}
            if len(b_cnt) != 8 or any(c != req_count for c in b_cnt.values()):
                protocol_errors.append(f"{chk_slot} target buyer rotation unbalanced: {dict(b_cnt)}")
            if r_cnt.get("WEEKLY_REGULAR_BUYER") != 60 or r_cnt.get("WEEKLY_RUSH_BUYER") != 60:
                protocol_errors.append(f"{chk_slot} role balance failed: {dict(r_cnt)}")

    # Group B vs Group A dynamic_val_3001_3120 per-seed input_digest cross-check
    if is_v041_suite and results["group_b_ablation"]["ok"] and results["dynamic_val_3001_3120"]["ok"]:
        b_res = results["group_b_ablation"]
        v_res = results["dynamic_val_3001_3120"]
        for sd in range(3001, 3121):
            ref_dig = v_res["runs_by_key"][f"BASE__s{sd}__REF_B2_S2"]["input_digest"]
            for arm_b in ("SB_B4_PRIOR_ONLY", "SB_B4_UNIFORM_START", "SB_B4_HOLD_RATE", "SB_B4_NO_WAIT", "MW_B4_2H_S4"):
                got_dig = b_res["runs_by_key"][f"BASE__s{sd}__{arm_b}"]["input_digest"]
                if got_dig != ref_dig:
                    cross_errors.append(f"Group B vs Group A input_digest mismatch on seed={sd} arm={arm_b}")

    # Group D cross-env checks: D2 N == D0 N economically on all 64 seeds; D3 exact 1h/1.5h terms present
    if is_v041_suite and results["group_d_shift"]["ok"]:
        d_res = results["group_d_shift"]
        d3_terms_seen: set[int] = set()
        for sd in range(5001, 5065):
            r_d0_n = d_res["runs_by_key"][f"D0_BASE__BASE__s{sd}__MW_B0_S0"]
            for env_d2 in ("D2_SUPPLY_HALF", "D2_DEMAND_HALF"):
                r_d2_n = d_res["runs_by_key"][f"{env_d2}__BASE__s{sd}__MW_B0_S0"]
                for col in ("welfare_fen", "buyer_utility_sum_fen", "seller_utility_sum_fen", "tasks_completed", "weekly_expired_bp", "fixed_expired_pts"):
                    if str(r_d2_n[col]) != str(r_d0_n[col]):
                        cross_errors.append(f"Group D {env_d2} N != D0 N on seed={sd}.{col}: {r_d2_n[col]} != {r_d0_n[col]}")
            for lr in d_res["lots_by_run"][f"D3_ULTRASHORT__BASE__s{sd}__MW_B0_S0"]:
                d3_terms_seen.add(int(lr["entry_term_s"]))
        if 3600 not in d3_terms_seen or 5400 not in d3_terms_seen or 10800 in d3_terms_seen:
            cross_errors.append(f"Group D D3_ULTRASHORT entry_term_s set invalid: {sorted(d3_terms_seen)}")

    historical_diffs, hist_errors = _check_historical_diffs(
        f_res=f_res,
        suite_results=results,
        v031_full=args.v031_full,
        v032_full=args.v032_full,
        v040_suite=args.v040_suite,
    )

    appendix_res: dict[str, Any]
    if args.check_appendix_digests:
        appendix_res = _compute_appendix_digests(results)
    else:
        appendix_res = {"status": "SKIPPED", "ok": None, "errors": []}

    if args.skip_invariances:
        invariance_res: dict[str, Any] = {"status": "SKIPPED", "ok": None, "skipped": True, "errors": []}
        inv_ok = True
    else:
        raw_inv = _verify_invariances()
        invariance_res = {"status": "PASSED" if raw_inv["ok"] else "FAILED", "skipped": False, **raw_inv}
        inv_ok = bool(raw_inv["ok"])

    # NEVER bypass --check-doc / --strict-doc in suite branch (fixes v0.4.0 bug!)
    strict_doc = bool(args.strict_doc or args.strict_protocol)
    doc_res: dict[str, Any] | None = None
    if args.check_doc:
        doc_p = Path(args.check_doc)
        if doc_p.name == "BACKTEST_ZH.md":
            doc_res = _verify_doc_consistency(
                doc_p,
                q_res=results["legacy_quick"],
                p_res=results["legacy_primary"],
                f_res=results["legacy_full"],
                strict_tables=strict_doc,
                b1_4h_res=b1_4h_paired_check,
            )
        else:
            doc_res = _verify_v041_suite_doc(
                doc_p,
                results=results,
                b1_4h_res=b1_4h_paired_check,
                strict_tables=strict_doc,
            )

    all_ok = (
        len(protocol_errors) == 0
        and len(cross_errors) == 0
        and len(hist_errors) == 0
        and all(r["ok"] for r in results.values())
        and inv_ok
        and (appendix_res["ok"] if args.check_appendix_digests else True)
        and (doc_res["ok"] if doc_res is not None else True)
    )
    strip_keys = ("runs_by_key", "agents_by_run", "lots_by_run", "trades_by_run", "md_by_run", "summary")
    report = {
        "ok": all_ok,
        "suite_mode": "v0.4.1-4group-11batch" if is_v041_suite else "v0.4.0-8batch",
        "verification_scope": "PARTIAL_SKIPPED_INVARIANCES" if args.skip_invariances else "FULL",
        "suite_root": str(suite_root),
        "protocol_version": protocol_cfg["protocol_version"],
        "expected_code_fingerprint": expected_fp,
        "total_runs_verified": total_runs_verified,
        "total_planned_runs": int(protocol_cfg["total_planned_runs"]),
        "protocol_errors": protocol_errors,
        "cross_errors": cross_errors,
        "historical_diff_errors": hist_errors,
        "b1_4h_paired_check": b1_4h_paired_check,
        "rotation_balance": rotation_checks,
        "historical_diffs": historical_diffs,
        "appendix_reconciliation": appendix_res,
        "invariances": invariance_res,
        "doc_consistency": doc_res,
        "batches": {slot: {k: v for k, v in r.items() if k not in strip_keys} for slot, r in results.items()},
    }
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    summary_line = " | ".join(f"{s}={results[s].get('runs_verified', 0)}({results[s]['ok']})" for s in batch_slots)
    doc_tag = f" | doc={doc_res['ok']}" if doc_res is not None else ""
    app_tag = f" | appendix={appendix_res['ok']}" if args.check_appendix_digests else ""
    print(
        f"[verify_backtests {'v0.4.1' if is_v041_suite else 'v0.4'} suite] ok={all_ok} | "
        f"total={total_runs_verified}/{protocol_cfg['total_planned_runs']} | {summary_line} | inv={invariance_res['status']}{doc_tag}{app_tag}"
    )
    if not all_ok:
        err_dump = {
            "protocol_errors": protocol_errors,
            "cross_errors": cross_errors,
            "historical_diff_errors": hist_errors,
            "appendix_errors": appendix_res.get("errors", []),
            "doc_errors": doc_res.get("errors", []) if doc_res else [],
            "batch_errors": {s: results[s].get("errors", [])[:10] for s in batch_slots if not results[s]["ok"]},
            "inv_errors": invariance_res.get("errors", []),
        }
        print(json.dumps(err_dump, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent strict verifier for TokenX v0.4.1 backtest suites")
    parser.add_argument("--v041-suite-root", default="", help="Path to root directory containing all 11 formal v0.4.1 batches (A/B/C/D)")
    parser.add_argument("--v04-suite-root", default="", help="Path to root directory containing all 8 formal v0.4.0 batches")
    parser.add_argument("--single-batch", default="", help="Optional single batch directory to verify standalone")
    parser.add_argument("--quick", default="", help="Path to quick batch directory")
    parser.add_argument("--primary", default="", help="Path to primary batch directory")
    parser.add_argument("--full", default="", help="Path to full batch directory")
    parser.add_argument("--b1-4h", default="", help="Optional path to B1_4H 30-run robustness directory")
    parser.add_argument("--strict-protocol", default="", help="Path to frozen independent experiment protocol JSON")
    parser.add_argument("--allow-historical-fingerprint", default="", help="Explicitly allow verifying historical read-only batches with this exact fingerprint")
    parser.add_argument("--v031-full", default="", help="Optional read-only path to v0.3.1 full batch for explicit historical diff")
    parser.add_argument("--v032-full", default="", help="Optional read-only path to v0.3.2 full batch for explicit historical diff")
    parser.add_argument("--v040-suite", default="", help="Optional read-only path to v0.4.0 8-batch suite for Group A regression diff")
    parser.add_argument("--check-appendix-digests", action="store_true", help="Reconcile generated CSVs against Appendix 7 SHA-256 reference digests")
    parser.add_argument("--check-doc", default="", help="Optional markdown report path (e.g. docs/BACKTEST_ZH.md or docs/V0.4.1_RESULTS_ZH.md)")
    parser.add_argument("--strict-doc", action="store_true", help="Enforce all required structured doc tables/metrics")
    parser.add_argument("--out", default="", help="Optional path to save JSON verification report")
    parser.add_argument("--skip-invariances", action="store_true", help="Skip slow invariance sub-runs (reported explicitly as SKIPPED)")
    args = parser.parse_args()

    if args.v041_suite_root:
        return _run_suite_verification(args, is_v041_suite=True)
    if args.v04_suite_root:
        return _run_suite_verification(args, is_v041_suite=False)
    if args.single_batch:
        expected_fp = args.allow_historical_fingerprint or (compute_code_fingerprint() if args.strict_protocol else None)
        res = verify_batch_dir(Path(args.single_batch), expected_code_fingerprint=expected_fp)
        strip_keys = ("runs_by_key", "agents_by_run", "lots_by_run", "trades_by_run", "md_by_run", "summary")
        rep = {k: v for k, v in res.items() if k not in strip_keys}
        if args.out:
            Path(args.out).write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[verify_backtests single] ok={res['ok']} | runs={res.get('runs_verified', 0)} | batch={res.get('batch_id')}")
        if not res["ok"]:
            print(json.dumps(res.get("errors", [])[:20], ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        return 0

    if not (args.quick and args.primary and args.full):
        parser.error("Must provide --v041-suite-root, --v04-suite-root, --single-batch, OR all three of --quick, --primary, --full")

    q_path = Path(args.quick)
    p_path = Path(args.primary)
    f_path = Path(args.full)

    protocol_errors: list[str] = []
    protocol_cfg: dict[str, Any] | None = None
    expected_fp: str | None = None
    if args.strict_protocol:
        protocol_cfg = _strict_json_loads(Path(args.strict_protocol).read_text(encoding="utf-8"))
        expected_fp = args.allow_historical_fingerprint or compute_code_fingerprint()
        resolved_pairs = [("quick", q_path.resolve()), ("primary", p_path.resolve()), ("full", f_path.resolve())]
        if args.b1_4h:
            resolved_pairs.append(("b1_4h", Path(args.b1_4h).resolve()))
        seen_paths: dict[Path, str] = {}
        for lbl, rp in resolved_pairs:
            if rp in seen_paths:
                protocol_errors.append(
                    f"Duplicate/masqueraded batch directory in formal mode: {lbl} and {seen_paths[rp]} both point to {rp}"
                )
            seen_paths[rp] = lbl

    def _slot_spec(slot_name: str) -> dict[str, Any] | None:
        if protocol_cfg is None:
            return None
        spec = dict(protocol_cfg.get("batches", {}).get(slot_name) or {})
        if not spec:
            return None
        mm = spec.get("market_mode", "LEGACY")
        if mm == "LEGACY":
            spec.setdefault("scenario_version", protocol_cfg.get("legacy_scenario_version"))
            spec.setdefault("strategy_params_version", protocol_cfg.get("legacy_strategy_params_version"))
        else:
            spec.setdefault("scenario_version", protocol_cfg.get("dynamic_scenario_version"))
            spec.setdefault("strategy_params_version", protocol_cfg.get("dynamic_strategy_params_version"))
        return spec

    w_cache: dict[tuple[Any, ...], Any] = {}
    q_res = verify_batch_dir(q_path, protocol_spec=_slot_spec("legacy_quick"), expected_code_fingerprint=expected_fp, world_cache=w_cache)
    p_res = verify_batch_dir(p_path, protocol_spec=_slot_spec("legacy_primary"), expected_code_fingerprint=expected_fp, world_cache=w_cache)
    f_res = verify_batch_dir(f_path, protocol_spec=_slot_spec("legacy_full"), expected_code_fingerprint=expected_fp, world_cache=w_cache)

    if protocol_cfg is not None:
        seen_bids: dict[str, str] = {}
        for lbl, bid in (("quick", q_res.get("batch_id")), ("primary", p_res.get("batch_id")), ("full", f_res.get("batch_id"))):
            if bid and bid in seen_bids:
                protocol_errors.append(f"Duplicate batch_id across formal batches: {lbl} and {seen_bids[bid]} share {bid!r}")
            if bid:
                seen_bids[bid] = lbl
        fps = {res.get("code_fingerprint") for res in (q_res, p_res, f_res) if res.get("code_fingerprint")}
        if len(fps) > 1:
            protocol_errors.append(f"Inconsistent code_fingerprint across formal batches: {sorted(fps)}")

    b1_4h_res: dict[str, Any] | None = None
    if args.b1_4h:
        b1_4h_res = _verify_b1_4h_artifacts(Path(args.b1_4h), ref_res=f_res if f_res["ok"] else None)

    cross_errors: list[str] = []
    if p_res["ok"] and f_res["ok"]:
        for rk, pr in p_res["runs_by_key"].items():
            fr = f_res["runs_by_key"].get(rk)
            if fr is None:
                cross_errors.append(f"Primary key missing in full: {rk}")
                continue
            for fld in ("input_digest", "result_digest", "welfare_fen", "settled_count", "locked_count", "tasks_completed", "markdown_triggered_count"):
                if pr[fld] != fr[fld]:
                    cross_errors.append(f"Primary vs Full mismatch {rk}.{fld}: {pr[fld]} != {fr[fld]}")
            if p_res["agents_by_run"][rk] != f_res["agents_by_run"][rk]:
                cross_errors.append(f"Primary vs Full agents mismatch on {rk}")
            if p_res["lots_by_run"][rk] != f_res["lots_by_run"][rk]:
                cross_errors.append(f"Primary vs Full lots mismatch on {rk}")
            if p_res["trades_by_run"][rk] != f_res["trades_by_run"][rk]:
                cross_errors.append(f"Primary vs Full trades mismatch on {rk}")
            if p_res["md_by_run"][rk] != f_res["md_by_run"][rk]:
                cross_errors.append(f"Primary vs Full markdown_events mismatch on {rk}")

    historical_diffs, hist_errors = _check_historical_diffs(
        f_res=f_res,
        suite_results=None,
        v031_full=args.v031_full,
        v032_full=args.v032_full,
        v040_suite=args.v040_suite,
    )

    if args.skip_invariances:
        invariance_res: dict[str, Any] = {"status": "SKIPPED", "ok": None, "skipped": True, "errors": []}
        inv_ok = True
    else:
        raw_inv = _verify_invariances()
        invariance_res = {"status": "PASSED" if raw_inv["ok"] else "FAILED", "skipped": False, **raw_inv}
        inv_ok = bool(raw_inv["ok"])

    strict_doc = bool(args.strict_doc or args.strict_protocol)
    doc_res = None
    if args.check_doc:
        if q_res["ok"] and p_res["ok"] and f_res["ok"]:
            doc_res = _verify_doc_consistency(
                Path(args.check_doc),
                q_res=q_res,
                p_res=p_res,
                f_res=f_res,
                strict_tables=strict_doc,
                b1_4h_res=b1_4h_res,
            )
        else:
            doc_res = {"ok": False, "doc_path": args.check_doc, "errors": ["Skipped doc check due to batch verification failures"]}

    all_ok = (
        len(protocol_errors) == 0
        and q_res["ok"]
        and p_res["ok"]
        and f_res["ok"]
        and (b1_4h_res["ok"] if b1_4h_res is not None else True)
        and len(cross_errors) == 0
        and len(hist_errors) == 0
        and inv_ok
        and (doc_res["ok"] if doc_res is not None else True)
    )
    strip_keys = ("runs_by_key", "agents_by_run", "lots_by_run", "trades_by_run", "md_by_run", "summary")
    report = {
        "ok": all_ok,
        "verification_scope": "PARTIAL_SKIPPED_INVARIANCES" if args.skip_invariances else "FULL",
        "strict_protocol": args.strict_protocol or None,
        "protocol_errors": protocol_errors,
        "quick": {k: v for k, v in q_res.items() if k not in strip_keys},
        "primary": {k: v for k, v in p_res.items() if k not in strip_keys},
        "full": {k: v for k, v in f_res.items() if k not in strip_keys},
        "b1_4h": b1_4h_res,
        "primary_vs_full_match_ok": len(cross_errors) == 0,
        "primary_vs_full_errors": cross_errors,
        "historical_diffs": historical_diffs,
        "historical_diff_errors": hist_errors,
        "invariances": invariance_res,
        "doc_consistency": doc_res,
    }
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    doc_tag = f" | doc={doc_res['ok']}" if doc_res is not None else ""
    print(
        f"[verify_backtests] ok={all_ok} | quick={q_res.get('runs_verified', 0)} ({q_res['ok']}) | "
        f"primary={p_res.get('runs_verified', 0)} ({p_res['ok']}) | full={f_res.get('runs_verified', 0)} ({f_res['ok']}) | "
        f"cross={len(cross_errors)==0} | inv={invariance_res['status']}{doc_tag}"
    )
    if not all_ok:
        print(
            json.dumps(
                {
                    "protocol_err": protocol_errors,
                    "quick_err": q_res.get("errors", [])[:10],
                    "primary_err": p_res.get("errors", [])[:10],
                    "full_err": f_res.get("errors", [])[:10],
                    "b1_4h_err": b1_4h_res.get("errors", [])[:10] if b1_4h_res else [],
                    "cross_err": cross_errors[:10],
                    "hist_err": hist_errors[:10],
                    "inv_err": invariance_res.get("errors", []),
                    "doc_err": doc_res.get("errors", [])[:10] if doc_res else [],
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
