#!/usr/bin/env python3
"""Independent strict verification & audit tool for TokenX v0.3.2 / v0.4.0 / v0.4.1 / v0.4.2 backtest suites.

Design & shared-boundary statement (Section 1.4):
  - Shared primitives ONLY: WorldBlueprint / generate_world_blueprint / apply_world_intervention (exogenous world
    generator), build_strategy / apply_discount_fen (strategy naming & exact fixed-point discount math), and
    canonical_sha256 / compute_code_fingerprint (generic hashing).
  - ZERO dependency on production job enumeration (build_experiment_jobs), production summary aggregators,
    production paired-diff/DiD/bootstrap constructors, or production Markdown renderers.
  - Independently expands expected batches, run keys, agents, lots, intraday 15m bins, shock windows
    (including per-agent & aggregate affected_agent_exposure and true_repricing_testable), comparisons,
    primary copies, DiD, market_wide_by_shock, group_e_summary, 95% & Bonferroni 99% Bootstrap CIs,
    report.md structured tables (stripping footnotes/comments), research JSON, 74+128 trajectories,
    suite_manifest.json, protocol_freeze_snapshot.json, Appendix A/B digests, Reference-576 diff,
    and structured Markdown doc tables (by section, table headers, row key, and column name).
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
    SUITE_SCHEMA_VERSION,
    canonical_sha256,
    compute_analysis_script_checksums,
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

# Read-only legacy v0.4.1 Appendix 7 independent reconciliation digests (ONLY used when --check-appendix-digests is passed).
APPENDIX_REFERENCE_DIGESTS: dict[str, str] = {
    "A_ALL": "d6489c626fc8b9555f4a6d533b8ab90d28dc9f7508ec9f18bccb6ae15200ce6e",
    "A_PRIMARY": "49bb082f47e5e2c5b01b294b54c258ef57b118f4b8c80ea2555ad45a74373f2e",
    "PRIOR_ONLY": "5e8fea390e0c8296f8104e004684c71ce75d6ee5a7d8ef47969b52c115463a46",
    "UNIFORM_START": "58d3aeb158b5d74699ccc365d69be354ba7277a026d25c6ce36206308497aba0",
    "HOLD_RATE": "e89cfa99da2618ed0d963ad8227b6c02d297aa29dad8c08781faf1961a4b6145",
    "NO_WAIT": "2f962bd7df39d09cba2f3b965089beb122443220921631fd7b8f4574da3e7c2c",
    "G2": "68bab3093426a31f7ebe614177896e8ece740c8d5af259d5577702b4dacf2f2f",
}

# Read-only v0.4.2 Appendix A per-batch & merged 16,368 reference digests (strictly post-run reconciliation ONLY).
APPENDIX_A_BATCH_DIGESTS: dict[str, tuple[int, str]] = {
    "legacy_quick": (72, "4be6a74165664265ec5319ab08e7827253494e7e9eb9da323c39e7d79d7d7c30"),
    "legacy_primary": (90, "5d70e03e15de43e752918513a39560782c0bbdea5a77c27eb2073959dbde395b"),
    "legacy_full": (2100, "91616ccfadaeb7ccfa9bbc0a6e67d615de2e7562741940443a279abafad2f005"),
    "legacy_b1_4h": (30, "5d7f6a397e31e04c6c3c1ff875cb1feebac869dff7e7eb5cfdea1f59e6989122"),
    "legacy_base_2001_2120": (480, "d73fc4f1eaba2d45e5fc56c31a864115c815a6ddc95386bc57191b0569405467"),
    "dynamic_quick": (102, "349e666c1a101db1393b06ad4497bb3c071c4f704e13e4839576ec7f0ec34eb1"),
    "dynamic_full_1001_1030": (2550, "7c98e40f92f6d566328db4cf241bc3e0f35264bf313117ae00d224cbe7a63222"),
    "dynamic_val_3001_3120": (2040, "a9cc76520e86076742e384384e28efa2fb69e1f2128357c3be9970c0bc73a8d9"),
    "group_b_ablation": (600, "bd1037304ffbf76a08284867c30125771736c73d291907e67f2292457e433313"),
    "group_c_oos": (6000, "8b75b788a58a6e29392f0b9f4123fd2fc88585df1a40d5e7799495c759cd183f"),
    "group_d_shift": (2304, "bd8edf58668e8d9415379f9c5757d40265220b2c57e6e23d76dbf7e1bb3e5a8a"),
}
APPENDIX_A_MERGED_16368_DIGEST = "2c66b2409bcad037b2d322e1e5a1ca19062982a53cfad6f5af8f98c17259c0af"

# Read-only v0.4.2 Appendix B per-arm & merged 576 reference digests (strictly post-run reconciliation ONLY).
APPENDIX_B_ARM_DIGESTS: dict[tuple[str, str], tuple[int, int, int, str]] = {
    ("D0_BASE", "MW_B4_1H_S4"): (1450969, 715, 0, "274658d42b3edaffe65cf26a927ca18f837f064aa45fc3490e3d0273eece8a45"),
    ("D0_BASE", "SS_S4"): (1092151, 512, 0, "cdd2b4a5e92e185f13e4cd67b260f41f6c5be836adc2279c9009608b24595b87"),
    ("D3_ULTRASHORT", "MW_B4_1H_S4"): (1173528, 555, 65, "d617fbee43a8d5e543efa480163df9de8398c6f198cd9a1ac21b46dba16275f5"),
    ("D3_ULTRASHORT", "MW_B4_2H_S2"): (1113797, 476, 0, "19d732fc7ad9a05b4ff8a1e52a8365efc10d379f2336ad1b699e06252b44f9c2"),
    ("D3_ULTRASHORT", "MW_B4_2H_S3"): (1072032, 464, 0, "6d7c19253d941090056f60e23051a826dbd3b1c01ad3800b1f7a84012a210d24"),
    ("D3_ULTRASHORT", "MW_B4_S2"): (1109745, 473, 0, "a7a29087c770b08fada456bb32a5eb96bd239afd5a240ca655b95bca1e34d2e1"),
    ("D3_ULTRASHORT", "MW_B4_S3"): (1117939, 522, 58, "d98e12f164c04f2ae57fe9b6690cef0d10cabf7b5552a38ce20284812b33bbb5"),
    ("D3_ULTRASHORT", "SB_B4_2H_S4"): (1069070, 490, 0, "28df1fa415840eadaefbe33569ac9ac44e4e8b5858d1cb6202b2cca4ee73bb01"),
    ("D3_ULTRASHORT", "SB_B4_S4"): (1079760, 505, 15, "1e6be803b0edd43c5ac7e7ab34e915d410707e383f97b832b1d56699f916b89b"),
}
APPENDIX_B_MERGED_576_DIGEST = "2c58414fcff340b837011160c6796f61379e527884a5c65a30dd960703bd11f6"
APPENDIX_B_REF_CSV_SHA256 = "83453e76a70683b4271078a6805a3a77384a518b51c75584fd572b967a4c11dc"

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

# Group E within-batch comparison endpoints: cid -> (scope, env_a, shock_a, arm_a, env_b, shock_b, arm_b)
GROUP_E_COMPARISON_SPECS: dict[str, tuple[Any, ...]] = {
    "D3_S2_MW_B4_minus_B4_2H_W": ("MARKET", "D3_ULTRASHORT", "BASE", "MW_B4_S2", "D3_ULTRASHORT", "BASE", "MW_B4_2H_S2"),
    "D3_S3_MW_B4_minus_B4_2H_W": ("MARKET", "D3_ULTRASHORT", "BASE", "MW_B4_S3", "D3_ULTRASHORT", "BASE", "MW_B4_2H_S3"),
    "D3_SB_B4_S4_minus_B4_2H_S4_U": ("BUYER", "D3_ULTRASHORT", "BASE", "SB_B4_S4", "D3_ULTRASHORT", "BASE", "SB_B4_2H_S4"),
    "D3_SB_B4_S4_minus_B4_2H_S4_W": ("MARKET", "D3_ULTRASHORT", "BASE", "SB_B4_S4", "D3_ULTRASHORT", "BASE", "SB_B4_2H_S4"),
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

# Independent Group E environment/arm table (NOT imported from experiment.py!)
_IND_GROUP_E_ENVS: tuple[tuple[str, str, tuple[tuple[str, str, str, str, str | None, str | None], ...]], ...] = (
    (
        "D0_BASE",
        "BASE",
        (
            ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
            ("MW_B4_1H_S4", "market_wide", "B4_1H", "S4", None, None),
        ),
    ),
    (
        "D3_ULTRASHORT",
        "BASE",
        (
            ("MW_B4_S2", "market_wide", "B4", "S2", None, None),
            ("MW_B4_2H_S2", "market_wide", "B4_2H", "S2", None, None),
            ("MW_B4_S3", "market_wide", "B4", "S3", None, None),
            ("MW_B4_2H_S3", "market_wide", "B4_2H", "S3", None, None),
            ("SB_B4_S4", "single_buyer", "B2", "S4", "B4", None),
            ("SB_B4_2H_S4", "single_buyer", "B2", "S4", "B4_2H", None),
            ("MW_B4_1H_S4", "market_wide", "B4_1H", "S4", None, None),
        ),
    ),
)


def _strip_footnotes_and_comments(text: str) -> str:
    """Strip Markdown footnote definition lines and HTML comments so footnote value-stuffing NEVER fools checks."""
    no_comments = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    kept_lines = [ln for ln in no_comments.splitlines() if not re.match(r"^\s*\[\^[^\]]+\]:", ln)]
    return "\n".join(kept_lines)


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

    if "group_d_36job" in experiments or "group_e_9job" in experiments:
        env_table = _IND_GROUP_E_ENVS if "group_e_9job" in experiments else _IND_GROUP_D_ENVS
        for sd in seeds:
            tb, ts = _ind_select_targets(preset, sd, scenarios_cfg)
            for env_name, env_shock, arm_specs in env_table:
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
    if "group_e_9job" in experiments:
        out["GROUP_E"] = set(GROUP_E_COMPARISON_SPECS.keys())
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


def _recompute_digests_compat(prec: dict[str, Any], *, is_v041: bool, expected_prog_schema: str | None = None) -> tuple[str, str]:
    """Independently recompute (result_digest, record_integrity_digest) across v0.3.2 / v0.4.0 / v0.4.1 / v0.4.2."""
    if is_v041:
        prog_ver = expected_prog_schema or str(prec.get("progress_schema_version") or PROGRESS_SCHEMA_VERSION)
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
            "progress_schema_version": prog_ver,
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
    body = json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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
    is_v042 = (m_ver >= "0.4.2")
    expected_prog_schema = PROGRESS_SCHEMA_VERSION if is_v042 else ("v0.4.1-prog-1" if is_v041 else None)
    if is_v041:
        if progress.get("progress_schema_version") != expected_prog_schema:
            errors.append(
                f"v{m_ver} batch missing/wrong progress_schema_version: expected={expected_prog_schema!r} actual={progress.get('progress_schema_version')!r}"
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
                recomp_dig, recomp_rec_dig = _recompute_digests_compat(
                    prec, is_v041=is_v041, expected_prog_schema=expected_prog_schema
                )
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
                has_ints = "order_intervals" in prec and isinstance(prec["order_intervals"], dict) and "sells" in prec["order_intervals"]
                opps_ev = prec.get("opportunity_events", []) if has_opps else []
                oi_raw = prec.get("order_intervals", {}) if has_ints else {}

                # On v0.4.2, verify completed_task_indices -> in_trading/post_close task counts & values!
                if is_v042:
                    if not has_ints or "completed_task_indices" not in oi_raw or "affected_decision_quotes" not in oi_raw or "affected_completed_tasks_in_window" not in oi_raw:
                        errors.append(f"v0.4.2 DYNAMIC run {rk} missing required raw evidence fields in order_intervals")
                    else:
                        ct_idx = oi_raw["completed_task_indices"]
                        if not isinstance(ct_idx, list) or len(ct_idx) != len(set(ct_idx)):
                            errors.append(f"order_intervals[{rk}].completed_task_indices invalid or duplicate")
                        else:
                            t_end_s = int(bp.effective_trade_end_s)
                            exp_in_c = exp_post_c = exp_in_v = exp_post_v = 0
                            for tidx in ct_idx:
                                if not isinstance(tidx, int) or isinstance(tidx, bool) or tidx < 0 or tidx >= len(bp.tasks):
                                    errors.append(f"order_intervals[{rk}].completed_task_indices out-of-range: {tidx}")
                                    break
                                tsk = bp.tasks[tidx]
                                if int(tsk.use_at) < t_end_s:
                                    exp_in_c += 1
                                    exp_in_v += int(tsk.value_fen)
                                else:
                                    exp_post_c += 1
                                    exp_post_v += int(tsk.value_fen)
                            rm_r = runs_by_key[rk]
                            if (
                                int(rm_r["in_trading_tasks_completed"]) != exp_in_c
                                or int(rm_r["post_close_tasks_completed"]) != exp_post_c
                                or int(rm_r["in_trading_task_value_fen"]) != exp_in_v
                                or int(rm_r["post_close_task_value_fen"]) != exp_post_v
                            ):
                                errors.append(
                                    f"runs.csv[{rk}] in_trading/post_close mismatch vs completed_task_indices: "
                                    f"csv=({rm_r['in_trading_tasks_completed']},{rm_r['post_close_tasks_completed']},"
                                    f"{rm_r['in_trading_task_value_fen']},{rm_r['post_close_task_value_fen']}) "
                                    f"exp=({exp_in_c},{exp_post_c},{exp_in_v},{exp_post_v})"
                                )
                elif is_v041:
                    if not compat_notes or "repriced_in_window" not in compat_notes[-1]:
                        compat_notes.append(
                            "v0.4.1 read-only compatibility: order_intervals lacks v0.4.2 completed_task_indices / affected_decision_quotes / affected_completed_tasks_in_window (UNAVAILABLE for quote-hash repricing & in-window self-use recomputation; all other shock_windows & affected_exposure_json fields ARE independently verified)"
                        )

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

                    # Independently reconstruct affected_agent_exposure & true_repricing_testable from raw records!
                    exp_aae: dict[str, Any] | None = None
                    if has_opps and has_ints:
                        sells_by_s: dict[str, list[tuple[int, int]]] = defaultdict(list)
                        for sid_u, s0, s1 in oi_raw.get("sells", []):
                            sells_by_s[str(sid_u)].append((int(s0), int(s1)))
                        buys_by_b: dict[str, list[tuple[int, int]]] = defaultdict(list)
                        for bid_u, b0, b1 in oi_raw.get("buys", []):
                            buys_by_b[str(bid_u)].append((int(b0), int(b1)))
                        first_cons_sw = oi_raw.get("lot_seller_first_consume_s") or {}
                        lot_by_seller_sw = {str(lr["seller_user_id"]): lr for lr in lots_by_run[rk]}
                        atts_by_lot_sw: dict[str, list[dict[str, str]]] = defaultdict(list)
                        for tr_x in tlist:
                            atts_by_lot_sw[str(tr_x["lot_id"])].append(tr_x)
                        bp_ag_by_id = {a.agent_id: a for a in bp.agents}
                        t_end_sw = int(bp.effective_trade_end_s)
                        has_v042_sw_raw = ("affected_decision_quotes" in oi_raw and "affected_completed_tasks_in_window" in oi_raw)
                        aff_dec_q = oi_raw.get("affected_decision_quotes") or {}
                        aff_comp_t = oi_raw.get("affected_completed_tasks_in_window") or {}

                        per_ag_exp: list[dict[str, Any]] = []
                        for aid in sorted(aff_ids):
                            a0, a1 = aff_win[aid]
                            side_a = bp_ag_by_id[aid].side
                            starts_after_close = a0 >= t_end_sw
                            already_settled = False
                            already_self_consumed = False
                            already_expired = False
                            locked_pending = False
                            open_listed = False
                            unsold_unlisted = False
                            if side_a == "SELLER" and aid in lot_by_seller_sw:
                                lr = lot_by_seller_sw[aid]
                                lid = str(lr["lot_id"])
                                if lr["settled_at_s"] not in ("", "None") and int(lr["settled_at_s"]) <= a0:
                                    already_settled = True
                                elif int(lr["quota_expires_at_s"]) <= a0:
                                    already_expired = True
                                elif first_cons_sw.get(lid) is not None and int(first_cons_sw[lid]) <= a0:
                                    already_self_consumed = True
                                else:
                                    for tr_r in atts_by_lot_sw.get(lid, []):
                                        lt_s = int(tr_r["locked_at_s"])
                                        ex_s = int(tr_r["executed_at_s"]) if tr_r["executed_at_s"] not in ("", "None") else (int(tr_r["delivery_deadline_at_s"]) + 1)
                                        if lt_s <= a0 < ex_s:
                                            locked_pending = True
                                            break
                                    if not locked_pending:
                                        for s0, s1 in sells_by_s.get(aid, []):
                                            if s0 <= a0 < s1:
                                                open_listed = True
                                                break
                                        if not open_listed and int(lr["available_at_s"]) <= a0:
                                            unsold_unlisted = True
                            has_unsold_listable = (not starts_after_close) and (unsold_unlisted or open_listed)
                            win_end_t = min(a1, t_end_sw)
                            if side_a == "SELLER":
                                had_open_win = (not starts_after_close) and any(s0 < win_end_t and s1 > a0 for s0, s1 in sells_by_s.get(aid, []))
                            else:
                                had_open_win = (not starts_after_close) and any(b0 < win_end_t and b1 > a0 for b0, b1 in buys_by_b.get(aid, []))
                            own_opps = [ev for ev in opps_ev if str(ev[2]) == aid and a0 <= int(ev[0]) < a1]
                            two_sided = any(str(ev[7]) in ("CROSSED_LOCKED", "PRICE_NOT_CROSSING") for ev in own_opps)
                            cancelled_w = any(str(ev[5]) in ("CANCEL_BUY", "CANCEL_SELL") and int(ev[6]) == 1 for ev in own_opps)
                            placed_w = any(str(ev[5]) in ("PLACE_BUY", "PLACE_SELL") and int(ev[6]) == 1 for ev in own_opps)
                            relisted_w = cancelled_w and placed_w
                            seen_c = False
                            seq_relisted_w = False
                            for ev in own_opps:
                                if str(ev[5]) in ("CANCEL_BUY", "CANCEL_SELL") and int(ev[6]) == 1:
                                    seen_c = True
                                elif seen_c and str(ev[5]) in ("PLACE_BUY", "PLACE_SELL") and int(ev[6]) == 1:
                                    seq_relisted_w = True
                                    break
                            w_tr = [tr_r for tr_r in tlist if (tr_r["buyer_user_id"] == aid or tr_r["seller_user_id"] == aid) and a0 <= int(tr_r["locked_at_s"]) < a1]
                            locked_w = len(w_tr) > 0
                            settled_w = any(tr_r["status"] == "SETTLED" for tr_r in w_tr)
                            true_rep_a = (not starts_after_close) and (has_unsold_listable or had_open_win or side_a == "BUYER") and two_sided
                            rec_a: dict[str, Any] = {
                                "shock_starts_at_or_after_close": starts_after_close,
                                "already_settled_before_shock": already_settled,
                                "already_self_consumed_before_shock": already_self_consumed,
                                "already_expired_before_shock": already_expired,
                                "locked_pending_delivery_at_shock": locked_pending,
                                "open_order_listed_at_shock": open_listed,
                                "unsold_full_unlisted_lot_at_shock": unsold_unlisted,
                                "has_unsold_listable_lot_at_shock": has_unsold_listable,
                                "had_open_order_in_window": had_open_win,
                                "encountered_two_sided_compatible_quote": two_sided,
                                "cancelled_in_window": cancelled_w,
                                "relisted_in_window": relisted_w,
                                "sequential_relisted_in_window": seq_relisted_w,
                                "locked_in_window": locked_w,
                                "settled_in_window": settled_w,
                                "true_repricing_testable": true_rep_a,
                            }
                            if has_v042_sw_raw:
                                repriced_w = any(str(ev[5]) == "AUTO_MARKDOWN" for ev in own_opps)
                                if not repriced_w and relisted_w:
                                    dq_info = aff_dec_q.get(aid) or {}
                                    prev_h = dq_info.get("pre_last_quote_hash")
                                    for wq in dq_info.get("window_place_quotes", []):
                                        if prev_h is None or wq[2] != prev_h:
                                            repriced_w = True
                                            break
                                rec_a["repriced_in_window"] = repriced_w
                                rec_a["self_used_in_window"] = len(aff_comp_t.get(aid) or []) > 0
                            per_ag_exp.append(rec_a)

                        exp_aae = {
                            "affected_count": len(per_ag_exp),
                            "shock_starts_at_or_after_close_count": sum(1 for x in per_ag_exp if x["shock_starts_at_or_after_close"]),
                            "already_settled_before_shock_count": sum(1 for x in per_ag_exp if x["already_settled_before_shock"]),
                            "already_self_consumed_before_shock_count": sum(1 for x in per_ag_exp if x["already_self_consumed_before_shock"]),
                            "already_expired_before_shock_count": sum(1 for x in per_ag_exp if x["already_expired_before_shock"]),
                            "locked_pending_delivery_at_shock_count": sum(1 for x in per_ag_exp if x["locked_pending_delivery_at_shock"]),
                            "open_order_listed_at_shock_count": sum(1 for x in per_ag_exp if x["open_order_listed_at_shock"]),
                            "unsold_full_unlisted_lot_at_shock_count": sum(1 for x in per_ag_exp if x["unsold_full_unlisted_lot_at_shock"]),
                            "has_unsold_listable_lot_at_shock_count": sum(1 for x in per_ag_exp if x["has_unsold_listable_lot_at_shock"]),
                            "had_open_order_in_window_count": sum(1 for x in per_ag_exp if x["had_open_order_in_window"]),
                            "encountered_two_sided_compatible_quote_count": sum(1 for x in per_ag_exp if x["encountered_two_sided_compatible_quote"]),
                            "cancelled_in_window_count": sum(1 for x in per_ag_exp if x["cancelled_in_window"]),
                            "relisted_in_window_count": sum(1 for x in per_ag_exp if x["relisted_in_window"]),
                            "locked_in_window_count": sum(1 for x in per_ag_exp if x["locked_in_window"]),
                            "settled_in_window_count": sum(1 for x in per_ag_exp if x["settled_in_window"]),
                            "true_repricing_testable_agents_count": sum(1 for x in per_ag_exp if x["true_repricing_testable"]),
                            "true_repricing_testable": sum(1 for x in per_ag_exp if x["true_repricing_testable"]) > 0,
                        }
                        if has_v042_sw_raw:
                            exp_aae["sequential_relisted_in_window_count"] = sum(1 for x in per_ag_exp if x["sequential_relisted_in_window"])
                            exp_aae["repriced_in_window_count"] = sum(1 for x in per_ag_exp if x["repriced_in_window"])
                            exp_aae["self_used_in_window_count"] = sum(1 for x in per_ag_exp if x["self_used_in_window"])

                    for ph in ("PRE_SHOCK", "IN_SHOCK", "POST_SHOCK"):
                        # market_wide
                        row_m = sw_map.get((rk, "market_wide", ph))
                        if row_m is not None:
                            if row_m["shock_name"] != job["shock_name"] or int(row_m["master_seed"]) != job["master_seed"] or row_m["arm_id"] != job["arm_id"]:
                                errors.append(f"shock_windows.csv[{rk}/market_wide/{ph}] world swap detected")
                            lo, hi = m_bounds[ph]
                            ph_tr = [t for t in tlist if lo <= int(t["locked_at_s"]) < hi]
                            exp_pres = sum(1 for a in bp.agents if a.entry_time_s < hi)
                            exp_lk_m = len(ph_tr)
                            exp_st_m = sum(1 for x in ph_tr if x["status"] == "SETTLED")
                            if int(row_m["present_agents"]) != exp_pres:
                                errors.append(f"shock_windows.csv[{rk}/market_wide/{ph}].present_agents mismatch")
                            if int(row_m["locks"]) != exp_lk_m or int(row_m["settled"]) != exp_st_m or int(row_m["delivery_failed"]) != (exp_lk_m - exp_st_m):
                                errors.append(
                                    f"shock_windows.csv[{rk}/market_wide/{ph}] locks/settled/delivery_failed mismatch vs trades.csv: "
                                    f"csv=({row_m['locks']},{row_m['settled']},{row_m['delivery_failed']}) exp=({exp_lk_m},{exp_st_m},{exp_lk_m - exp_st_m})"
                                )
                            if exp_aae is not None and "true_repricing_testable" in row_m and row_m["true_repricing_testable"] != "":
                                got_tr_m = (str(row_m["true_repricing_testable"]).strip().lower() == "true")
                                if got_tr_m != bool(exp_aae["true_repricing_testable"]):
                                    errors.append(
                                        f"shock_windows.csv[{rk}/market_wide/{ph}].true_repricing_testable mismatch: "
                                        f"expected={exp_aae['true_repricing_testable']} actual={row_m['true_repricing_testable']}"
                                    )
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
                            exp_lk_a = len(ph_tr_a)
                            exp_st_a = sum(1 for x in ph_tr_a if x["status"] == "SETTLED")
                            if int(row_a["locks"]) != exp_lk_a or int(row_a["settled"]) != exp_st_a or int(row_a["delivery_failed"]) != (exp_lk_a - exp_st_a):
                                errors.append(
                                    f"shock_windows.csv[{rk}/affected_agents/{ph}] locks/settled/delivery_failed mismatch vs trades.csv: "
                                    f"csv=({row_a['locks']},{row_a['settled']},{row_a['delivery_failed']}) exp=({exp_lk_a},{exp_st_a},{exp_lk_a - exp_st_a})"
                                )
                            if exp_aae is not None:
                                if "true_repricing_testable" in row_a and row_a["true_repricing_testable"] != "":
                                    got_tr_a = (str(row_a["true_repricing_testable"]).strip().lower() == "true")
                                    if got_tr_a != bool(exp_aae["true_repricing_testable"]):
                                        errors.append(
                                            f"shock_windows.csv[{rk}/affected_agents/{ph}].true_repricing_testable mismatch: "
                                            f"expected={exp_aae['true_repricing_testable']} actual={row_a['true_repricing_testable']}"
                                        )
                                if "affected_exposure_json" in row_a and row_a["affected_exposure_json"] not in ("", "{}"):
                                    try:
                                        got_aae = _strict_json_loads(row_a["affected_exposure_json"])
                                    except Exception as exc:
                                        errors.append(f"shock_windows.csv[{rk}/affected_agents/{ph}].affected_exposure_json corrupt: {exc}")
                                    else:
                                        for ek, ev_exp in exp_aae.items():
                                            if ek not in got_aae:
                                                if is_v042 or ek != "sequential_relisted_in_window_count":
                                                    errors.append(f"shock_windows.csv[{rk}/affected_agents/{ph}].affected_exposure_json missing {ek}")
                                            elif got_aae[ek] != ev_exp:
                                                errors.append(
                                                    f"shock_windows.csv[{rk}/affected_agents/{ph}].affected_exposure_json.{ek} mismatch: "
                                                    f"expected={ev_exp} actual={got_aae[ek]}"
                                                )
                                elif is_v041:
                                    errors.append(f"shock_windows.csv[{rk}/affected_agents/{ph}] missing affected_exposure_json")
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
                        exp_lk_0 = len(tlist)
                        exp_st_0 = sum(1 for x in tlist if x["status"] == "SETTLED")
                        if int(row_0["locks"]) != exp_lk_0 or int(row_0["settled"]) != exp_st_0 or int(row_0["delivery_failed"]) != (exp_lk_0 - exp_st_0):
                            errors.append(
                                f"shock_windows.csv[{rk}/market_wide/NO_SHOCK] locks/settled/delivery_failed mismatch vs trades.csv: "
                                f"csv=({row_0['locks']},{row_0['settled']},{row_0['delivery_failed']}) exp=({exp_lk_0},{exp_st_0},{exp_lk_0 - exp_st_0})"
                            )
                        if "true_repricing_testable" in row_0 and str(row_0["true_repricing_testable"]).strip().lower() == "true":
                            errors.append(f"shock_windows.csv[{rk}/market_wide/NO_SHOCK].true_repricing_testable must be False")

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
        if sh == "GROUP_E":
            espec = GROUP_E_COMPARISON_SPECS.get(cid)
            if espec is None:
                errors.append(f"Unknown Group E comparison in paired_diffs.csv: {cid}")
                continue
            escope, env_a, sh_a, arm_a, env_b, sh_b, arm_b = espec
            rka = f"{env_a}__{sh_a}__s{sd}__{arm_a}"
            rkb = f"{env_b}__{sh_b}__s{sd}__{arm_b}"
            if escope == "BUYER":
                ra_v = int(agent_map[(rka, tb)]["net_utility_fen"])
                rb_v = int(agent_map[(rkb, tb)]["net_utility_fen"])
            else:
                ra_v = int(runs_by_key[rka]["welfare_fen"])
                rb_v = int(runs_by_key[rkb]["welfare_fen"])
            if ra_v != a_csv or rb_v != b_csv:
                errors.append(f"paired_diffs Group E {cid}/s{sd} mismatch: csv=({a_csv},{b_csv}) raw=({ra_v},{rb_v})")
            continue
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
        if sh == "GROUP_E":
            ge_comps = (summary.get("group_e_summary") or {}).get("within_batch_comparisons")
            if not isinstance(ge_comps, dict):
                errors.append("summary.json missing group_e_summary.within_batch_comparisons")
                continue
            missing_c = sorted(exp_cids - set(ge_comps.keys()))
            if missing_c:
                errors.append(f"summary.json missing Group E within_batch_comparisons: {missing_c[:5]}")
            for cid in sorted(exp_cids):
                sd_vals = by_sh_comp.get(("GROUP_E", cid), [])
                if len(sd_vals) != len(seeds):
                    errors.append(f"paired_diffs.csv Group E {cid} count={len(sd_vals)} != {len(seeds)}")
                    continue
                vals = [v for _, v in sorted(sd_vals, key=lambda x: x[0])]
                ind = _independent_bootstrap_v04(vals, n_resamples=10000)
                ind_comp_stats[("GROUP_E", cid)] = ind
                _compare_boot_dict(f"GROUP_E/{cid}", ind, ge_comps.get(cid))
            continue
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

    # 10. Independently REQUIRE & verify market_wide_by_shock (defeats deleting market_wide_by_shock!) & group_e_summary
    mw_checked = 0
    arm_lookup = {
        "B0+S0": "MW_B0_S0", "B1+S1": "MW_B1_S1", "B2+S1": "MW_B2_S1",
        "B2+S2": "REF_B2_S2", "B3+S2": "MW_B3_S2", "B3+S3": "MW_B3_S3",
        "B4+S2": "MW_B4_S2", "B2+S4": "MW_B2_S4", "B4+S4": "MW_B4_S4",
        "B4_2H+S4": "MW_B4_2H_S4",
    }
    expected_mw_combos: dict[str, set[str]] = defaultdict(set)
    if "group_d_36job" not in experiments and "group_e_9job" not in experiments:
        has_any_mw = any(j["experiment"] == "market_wide" for j in jobs_by_key.values())
        if has_any_mw:
            present_arms_by_sh: dict[str, set[str]] = defaultdict(set)
            for j in jobs_by_key.values():
                present_arms_by_sh[j["shock_name"]].add(j["arm_id"])
            for sh in shocks:
                for combo, arm_id in arm_lookup.items():
                    if arm_id in present_arms_by_sh[sh]:
                        expected_mw_combos[sh].add(combo)

    ind_mw_stats: dict[tuple[str, str], dict[str, Any]] = {}
    if expected_mw_combos:
        mw_by_shock = summary.get("market_wide_by_shock")
        if not isinstance(mw_by_shock, dict) or not mw_by_shock:
            errors.append("summary.json missing required market_wide_by_shock (deletion detected)")
        else:
            for sh, exp_combos in expected_mw_combos.items():
                mmap = mw_by_shock.get(sh)
                if not isinstance(mmap, dict):
                    errors.append(f"summary.json market_wide_by_shock missing shock {sh}")
                    continue
                missing_combos = sorted(exp_combos - set(mmap.keys()))
                if missing_combos:
                    errors.append(f"summary.json market_wide_by_shock[{sh}] missing combos: {missing_combos}")
                w0_mean = None
                if "B0+S0" in exp_combos:
                    w0_mean = sum(int(runs_by_key[f"{sh}__s{sd}__MW_B0_S0"]["welfare_fen"]) for sd in seeds) / float(len(seeds))
                for combo in sorted(exp_combos):
                    st = mmap.get(combo)
                    if not isinstance(st, dict):
                        continue
                    arm = arm_lookup[combo]
                    w_vals = [int(runs_by_key[f"{sh}__s{sd}__{arm}"]["welfare_fen"]) for sd in seeds]
                    b_vals = [int(a["net_utility_fen"]) for sd in seeds for a in agents_by_run[f"{sh}__s{sd}__{arm}"] if a["side"] == "BUYER"]
                    s_vals = [int(a["net_utility_fen"]) for sd in seeds for a in agents_by_run[f"{sh}__s{sd}__{arm}"] if a["side"] == "SELLER"]
                    if not w_vals or not b_vals or not s_vals:
                        continue
                    w_mean = round(sum(w_vals) / float(len(w_vals)), 2)
                    b_mean = round(sum(b_vals) / float(len(b_vals)), 2)
                    s_mean = round(sum(s_vals) / float(len(s_vals)), 2)
                    b_neg = sum(1 for v in b_vals if v < 0)
                    tot_set = sum(int(runs_by_key[f"{sh}__s{sd}__{arm}"]["settled_count"]) for sd in seeds)
                    tot_lck = sum(int(runs_by_key[f"{sh}__s{sd}__{arm}"]["locked_count"]) for sd in seeds)
                    ind_mw_stats[(sh, combo)] = {
                        "mean_welfare_fen": w_mean,
                        "mean_buyer_utility_fen": b_mean,
                        "mean_seller_utility_fen": s_mean,
                        "buyer_negative_count": b_neg,
                        "delta_welfare_vs_no_trade_fen": round((sum(w_vals) / float(len(w_vals))) - w0_mean, 2) if w0_mean is not None else None,
                    }
                    if abs(float(st.get("mean_welfare_fen", -1e18)) - w_mean) > 0.015:
                        errors.append(f"Market-wide W mismatch {sh}/{combo}: ind={w_mean} summary={st.get('mean_welfare_fen')}")
                    if b_mean != st.get("mean_buyer_utility_fen") or s_mean != st.get("mean_seller_utility_fen") or b_neg != st.get("buyer_negative_count"):
                        errors.append(f"Market-wide two-sided mismatch {sh}/{combo}: ind=({b_mean},{s_mean},{b_neg}) vs summary")
                    if w0_mean is not None and st.get("delta_welfare_vs_no_trade_fen") is not None:
                        exp_dw = round((sum(w_vals) / float(len(w_vals))) - w0_mean, 2)
                        if abs(float(st["delta_welfare_vs_no_trade_fen"]) - exp_dw) > 0.015:
                            errors.append(f"Market-wide ΔW mismatch {sh}/{combo}: ind={exp_dw} summary={st.get('delta_welfare_vs_no_trade_fen')}")
                    pooled = st.get("pooled_delivery_success_rate")
                    if isinstance(pooled, dict) and (pooled.get("numerator") != tot_set or pooled.get("denominator") != tot_lck):
                        errors.append(f"Market-wide pooled DSR mismatch {sh}/{combo}: {pooled} vs {tot_set}/{tot_lck}")
                    mw_checked += 1

    ind_ge_stats: dict[tuple[str, str], dict[str, Any]] = {}
    if "group_e_9job" in experiments:
        ge_sum = summary.get("group_e_summary")
        if not isinstance(ge_sum, dict) or not isinstance(ge_sum.get("env_arm_stats"), dict):
            errors.append("summary.json missing required group_e_summary.env_arm_stats")
        else:
            for env_name, env_shock, arm_specs in _IND_GROUP_E_ENVS:
                emap = ge_sum["env_arm_stats"].get(env_name)
                if not isinstance(emap, dict):
                    errors.append(f"group_e_summary.env_arm_stats missing {env_name}")
                    continue
                for arm_id, *_ in arm_specs:
                    st = emap.get(arm_id)
                    if not isinstance(st, dict):
                        errors.append(f"group_e_summary.env_arm_stats[{env_name}] missing {arm_id}")
                        continue
                    w_tot = b_tot = set_tot = s3600 = s5400 = 0
                    for sd in seeds:
                        rk = f"{env_name}__{env_shock}__s{sd}__{arm_id}"
                        rr = runs_by_key[rk]
                        w_tot += int(rr["welfare_fen"])
                        b_tot += int(rr["buyer_utility_sum_fen"])
                        set_tot += int(rr["settled_count"])
                        for tr in trades_by_run[rk]:
                            if tr["status"] == "SETTLED":
                                et = int(tr["entry_term_s"])
                                if et == 3600:
                                    s3600 += 1
                                elif et == 5400:
                                    s5400 += 1
                    ind_ge_stats[(env_name, arm_id)] = {
                        "n_seeds": len(seeds),
                        "sum_welfare_fen": w_tot,
                        "mean_welfare_fen": round(w_tot / float(len(seeds)), 2),
                        "sum_buyer_utility_fen": b_tot,
                        "sum_settled_count": set_tot,
                        "settled_entry_3600_count": s3600,
                        "settled_entry_5400_count": s5400,
                    }
                    for gf, gexp in ind_ge_stats[(env_name, arm_id)].items():
                        if st.get(gf) != gexp:
                            errors.append(f"group_e_summary[{env_name}/{arm_id}].{gf} mismatch: ind={gexp} summary={st.get(gf)}")

    # 11. INDEPENDENTLY VERIFY report.md (strip footnotes & HTML comments; check structured tables + primary section!)
    clean_report_md = _strip_footnotes_and_comments(report_md)
    report_tables = _parse_markdown_tables_with_sections(clean_report_md)
    if ind_pt5 is not None:
        exp_m = f"{ind_pt5['mean']:+.2f} 分"
        exp_ci = f"[{ind_pt5['ci95_low']}, {ind_pt5['ci95_high']}]"
        exp_ci99 = f"[{ind_pt5['ci99_low']}, {ind_pt5['ci99_high']}]"
        exp_wtl = f"{ind_pt5['wins']} / {ind_pt5['ties']} / {ind_pt5['losses']}"
        if exp_m not in clean_report_md or exp_ci not in clean_report_md or exp_ci99 not in clean_report_md or exp_wtl not in clean_report_md:
            errors.append(f"report.md (non-footnote body) missing/mismatched 5-shock primary test: expected mean={exp_m} CI95={exp_ci} CI99={exp_ci99} W/T/L={exp_wtl}")
    else:
        ind_pt = ind_comp_stats.get(("BASE", "SB_B4_minus_B2")) if market_mode == "DYNAMIC" else ind_comp_stats.get(("BASE", "SB_B2_minus_B1"))
        if ind_pt is not None:
            exp_m = f"{ind_pt['mean']:+.2f} 分"
            exp_ci = f"[{ind_pt['ci95_low']}, {ind_pt['ci95_high']}]"
            exp_wtl = f"{ind_pt['wins']} / {ind_pt['ties']} / {ind_pt['losses']}"
            if exp_m not in clean_report_md or exp_ci not in clean_report_md or exp_wtl not in clean_report_md:
                errors.append(f"report.md (non-footnote body) missing/mismatched primary stats: expected mean={exp_m} CI={exp_ci} W/T/L={exp_wtl}")

    # Verify EVERY structured table row in report.md against independently recomputed values (catches +400.00 -> +99999.75 + footnote!)
    seen_rep_comps: set[tuple[str, str]] = set()
    seen_rep_mw: set[tuple[str, str]] = set()
    seen_rep_ge: set[tuple[str, str]] = set()
    for sec, hdrs, rrows in report_tables:
        # Section 7 paired comparisons table
        if "冲击情景" in hdrs and "对比项" in hdrs and any("均值差" in h for h in hdrs) and any("95% CI" in h for h in hdrs):
            m_col = next(h for h in hdrs if "均值差" in h)
            med_col = next((h for h in hdrs if "中位数" in h), None)
            ci_col = next(h for h in hdrs if "95% CI" in h)
            wtl_col = next((h for h in hdrs if "胜/平/负" in h), None)
            for rr in rrows:
                sh_r = _strip_md(rr["冲击情景"])
                cid_r = _strip_md(rr["对比项"])
                if (sh_r, cid_r) in ind_comp_stats:
                    seen_rep_comps.add((sh_r, cid_r))
                    ind_s = ind_comp_stats[(sh_r, cid_r)]
                    if f"{ind_s['mean']:+.2f} 分" != _strip_md(rr[m_col]):
                        errors.append(f"report.md table [{sec}] {sh_r}/{cid_r} mean mismatch: expected={ind_s['mean']:+.2f} 分 actual={rr[m_col]!r}")
                    if med_col and f"{ind_s['median']:+.2f} 分" != _strip_md(rr[med_col]):
                        errors.append(f"report.md table [{sec}] {sh_r}/{cid_r} median mismatch: expected={ind_s['median']:+.2f} 分 actual={rr[med_col]!r}")
                    if f"[{ind_s['ci95_low']}, {ind_s['ci95_high']}]" != _strip_md(rr[ci_col]):
                        errors.append(f"report.md table [{sec}] {sh_r}/{cid_r} CI95 mismatch: expected=[{ind_s['ci95_low']}, {ind_s['ci95_high']}] actual={rr[ci_col]!r}")
                    if wtl_col and f"{ind_s['wins']}/{ind_s['ties']}/{ind_s['losses']}" != _strip_md(rr[wtl_col]):
                        errors.append(f"report.md table [{sec}] {sh_r}/{cid_r} W/T/L mismatch")
        # Section 8.1 Group D / 8.2.1 Group E within-batch table
        elif "对比项" in hdrs and "冲击情景" not in hdrs and any("均值差" in h for h in hdrs) and any("95% CI" in h for h in hdrs):
            m_col = next(h for h in hdrs if "均值差" in h)
            med_col = next((h for h in hdrs if "中位数" in h), None)
            ci_col = next(h for h in hdrs if "95% CI" in h)
            wtl_col = next((h for h in hdrs if "胜/平/负" in h), None)
            for rr in rrows:
                cid_r = _strip_md(rr["对比项"])
                grp_k = "GROUP_D" if ("GROUP_D", cid_r) in ind_comp_stats else ("GROUP_E" if ("GROUP_E", cid_r) in ind_comp_stats else None)
                if grp_k is not None:
                    seen_rep_comps.add((grp_k, cid_r))
                    ind_s = ind_comp_stats[(grp_k, cid_r)]
                    if f"{ind_s['mean']:+.2f} 分" != _strip_md(rr[m_col]):
                        errors.append(f"report.md {grp_k} table [{sec}] {cid_r} mean mismatch: expected={ind_s['mean']:+.2f} 分 actual={rr[m_col]!r}")
                    if med_col and f"{ind_s['median']:+.2f} 分" != _strip_md(rr[med_col]):
                        errors.append(f"report.md {grp_k} table [{sec}] {cid_r} median mismatch")
                    if f"[{ind_s['ci95_low']}, {ind_s['ci95_high']}]" != _strip_md(rr[ci_col]):
                        errors.append(f"report.md {grp_k} table [{sec}] {cid_r} CI95 mismatch")
                    if wtl_col and f"{ind_s['wins']}/{ind_s['ties']}/{ind_s['losses']}" != _strip_md(rr[wtl_col]):
                        errors.append(f"report.md {grp_k} table [{sec}] {cid_r} W/T/L mismatch")
        # Section 6 Market-wide table
        elif "冲击情景" in hdrs and "策略组合" in hdrs and any("总福利" in h for h in hdrs):
            w_col = next(h for h in hdrs if "总福利" in h)
            bu_col = next((h for h in hdrs if "买方人均" in h), None)
            su_col = next((h for h in hdrs if "卖方人均" in h), None)
            for rr in rrows:
                sh_r = _strip_md(rr["冲击情景"])
                cb_r = _strip_md(rr["策略组合"])
                if (sh_r, cb_r) in ind_mw_stats:
                    seen_rep_mw.add((sh_r, cb_r))
                    st_i = ind_mw_stats[(sh_r, cb_r)]
                    if f"{st_i['mean_welfare_fen']:.1f}" != _strip_md(rr[w_col]):
                        errors.append(f"report.md market-wide [{sh_r}/{cb_r}] W mismatch: expected={st_i['mean_welfare_fen']:.1f} actual={rr[w_col]!r}")
                    if bu_col and f"{st_i['mean_buyer_utility_fen']:.2f}" != _strip_md(rr[bu_col]):
                        errors.append(f"report.md market-wide [{sh_r}/{cb_r}] buyer_mean mismatch")
                    if su_col and f"{st_i['mean_seller_utility_fen']:.2f}" != _strip_md(rr[su_col]):
                        errors.append(f"report.md market-wide [{sh_r}/{cb_r}] seller_mean mismatch")
        # Section 8.2 Group E table
        elif "环境" in hdrs and "策略臂" in hdrs and any("总福利合计" in h for h in hdrs):
            wsum_col = next(h for h in hdrs if "总福利合计" in h)
            set_col = next((h for h in hdrs if "成功总笔数" in h), None)
            s54_col = next((h for h in hdrs if "5400s" in h), None)
            for rr in rrows:
                ek = (_strip_md(rr["环境"]), _strip_md(rr["策略臂"]))
                if ek in ind_ge_stats:
                    seen_rep_ge.add(ek)
                    st_e = ind_ge_stats[ek]
                    if str(st_e["sum_welfare_fen"]) != _strip_md(rr[wsum_col]):
                        errors.append(f"report.md Group E {ek} sum_welfare mismatch")
                    if set_col and str(st_e["sum_settled_count"]) != _strip_md(rr[set_col]):
                        errors.append(f"report.md Group E {ek} settled_count mismatch")
                    if s54_col and str(st_e["settled_entry_5400_count"]) != _strip_md(rr[s54_col]):
                        errors.append(f"report.md Group E {ek} settled_5400 mismatch")

    if ind_comp_stats:
        missing_rep_c = sorted(set(ind_comp_stats.keys()) - seen_rep_comps)
        if missing_rep_c:
            errors.append(f"report.md missing expected paired comparison table rows: {missing_rep_c[:5]}")
    if ind_mw_stats:
        missing_rep_mw = sorted(set(ind_mw_stats.keys()) - seen_rep_mw)
        if missing_rep_mw:
            errors.append(f"report.md missing expected market-wide table rows: {missing_rep_mw[:5]}")
    if ind_ge_stats:
        missing_rep_ge = sorted(set(ind_ge_stats.keys()) - seen_rep_ge)
        if missing_rep_ge:
            errors.append(f"report.md missing expected Group E table rows: {missing_rep_ge[:5]}")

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
    """Split a Markdown document into (heading_text, section_body) pairs strictly bounded by headings (ignoring fenced code blocks)."""
    sections: list[tuple[str, str]] = []
    cur_h = ""
    cur_lines: list[str] = []
    in_fence = False
    fence_char = ""
    for ln in text.splitlines():
        s = ln.lstrip()
        if s.startswith("```") or s.startswith("~~~"):
            ch = s[:3]
            if not in_fence:
                in_fence = True
                fence_char = ch
            elif ch == fence_char:
                in_fence = False
                fence_char = ""
            cur_lines.append(ln)
            continue
        if not in_fence and s.startswith("#"):
            if cur_h or cur_lines:
                sections.append((cur_h, "\n".join(cur_lines)))
            cur_h = s.lstrip("#").strip()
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
        ci_col = (
            next((h for h in hdrs if ("10,000" in h or "10k" in h)), None)
            or next((h for h in hdrs if ("CI" in h or "区间" in h)), None)
        )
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
        # Also verify non-table prose inside the dedicated 4h section does not contradict the table!
        if full_text:
            clean_txt = _strip_footnotes_and_comments(full_text)
            for h_txt, body in _extract_markdown_sections(clean_txt):
                if ("4h" in h_txt.lower() or "b1_4h" in h_txt.lower()) and ("稳健" in h_txt or "锚点" in h_txt or "30" in h_txt):
                    prose_lines = [ln for ln in body.splitlines() if not ln.lstrip().startswith("|")]
                    prose_body = "\n".join(prose_lines)
                    if "B2 − B1_4H" in prose_body or "B2 - B1_4H" in prose_body:
                        m_eq = re.search(r"B2\s*[−-]\s*B1_4H\s*=\s*([+-]?\d+\.\d+)", prose_body)
                        if m_eq is not None and abs(float(m_eq.group(1)) - float(b4["mean"])) > 1e-6:
                            errs.append(f"doc B1_4H mean mismatch in section prose [{h_txt}]: expected {exp_mean!r} got {m_eq.group(1)!r}")
                        elif exp_mean not in prose_body:
                            errs.append(f"doc B1_4H mean mismatch in section prose [{h_txt}]: expected {exp_mean!r}")
                        if not any(v in prose_body for v in exp_wtl_variants):
                            errs.append(f"doc B1_4H W/T/L mismatch in section prose [{h_txt}]: expected one of {sorted(exp_wtl_variants)}")
                        if not any(v in prose_body for v in exp_ci_variants):
                            errs.append(f"doc B1_4H 10k CI mismatch in section prose [{h_txt}]: expected one of {sorted(exp_ci_variants)}")
                        break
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


def _fmt_sign_norm(s: str) -> str:
    """Normalize unicode minus (−) to ASCII - and strip markdown/spaces/thousands-separators (preserving CI commas)."""
    raw = _strip_md(s).replace("−", "-").replace("–", "-").replace(" ", "")
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", raw)


def _check_ci_in_cell(cell: str, lo: float, hi: float) -> bool:
    """Strictly verify BOTH CI endpoints (including sign & 2-decimal rounding) appear inside the bracketed CI cell."""
    norm = _fmt_sign_norm(cell)
    m = re.search(r"\[([+-]?\d+\.\d+),([+-]?\d+\.\d+)\]", norm)
    if not m:
        return False
    try:
        g_lo = float(m.group(1))
        g_hi = float(m.group(2))
    except ValueError:
        return False
    return abs(g_lo - float(lo)) < 1e-6 and abs(g_hi - float(hi)) < 1e-6


def _check_signed_num_in_cell(cell: str, expected: float, *, tol: float = 1e-6) -> bool:
    """Strictly parse the first signed decimal number in a table cell and match expected with exact sign."""
    norm = _fmt_sign_norm(cell)
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", norm)
    if not m:
        return False
    try:
        got = float(m.group(1))
    except ValueError:
        return False
    return abs(got - float(expected)) <= tol


def _ind_compute_group_b_cross_batch(val_res: dict[str, Any], b_res: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Independently compute Group B cross-batch 11 comparisons (3001..3120 BASE) from raw CSVs."""
    u_by: dict[str, list[int]] = defaultdict(list)
    w_by: dict[str, list[int]] = defaultdict(list)
    for sd in range(3001, 3121):
        tb = val_res["runs_by_key"][f"BASE__s{sd}__SB_B4"]["target_buyer_id"]
        for lbl, src, arm in (
            ("B", val_res, "SB_B4"),
            ("T", val_res, "SB_B4_STATIC"),
            ("Y", val_res, "SB_B4_2H"),
            ("P", b_res, "SB_B4_PRIOR_ONLY"),
            ("F", b_res, "SB_B4_UNIFORM_START"),
            ("H", b_res, "SB_B4_HOLD_RATE"),
            ("Q", b_res, "SB_B4_NO_WAIT"),
        ):
            rk = f"BASE__s{sd}__{arm}"
            ag = next(a for a in src["agents_by_run"][rk] if a["agent_id"] == tb)
            u_by[lbl].append(int(ag["net_utility_fen"]))
            w_by[lbl].append(int(src["runs_by_key"][rk]["welfare_fen"]))
        w_by["M"].append(int(val_res["runs_by_key"][f"BASE__s{sd}__MW_B4_S4"]["welfare_fen"]))
        w_by["G2"].append(int(b_res["runs_by_key"][f"BASE__s{sd}__MW_B4_2H_S4"]["welfare_fen"]))

    def _sub(x: list[int], y: list[int]) -> list[int]:
        return [a - b for a, b in zip(x, y)]

    return {
        "U_P_minus_T": _independent_bootstrap_v04(_sub(u_by["P"], u_by["T"]), n_resamples=10000),
        "U_B_minus_P": _independent_bootstrap_v04(_sub(u_by["B"], u_by["P"]), n_resamples=10000),
        "U_F_minus_T": _independent_bootstrap_v04(_sub(u_by["F"], u_by["T"]), n_resamples=10000),
        "U_B_minus_F": _independent_bootstrap_v04(_sub(u_by["B"], u_by["F"]), n_resamples=10000),
        "U_B_minus_P_minus_F_plus_T": _independent_bootstrap_v04(
            [b - p - f + t for b, p, f, t in zip(u_by["B"], u_by["P"], u_by["F"], u_by["T"])], n_resamples=10000
        ),
        "U_H_minus_P": _independent_bootstrap_v04(_sub(u_by["H"], u_by["P"]), n_resamples=10000),
        "U_B_minus_H": _independent_bootstrap_v04(_sub(u_by["B"], u_by["H"]), n_resamples=10000),
        "U_B_minus_Q": _independent_bootstrap_v04(_sub(u_by["B"], u_by["Q"]), n_resamples=10000),
        "U_B_minus_Y": _independent_bootstrap_v04(_sub(u_by["B"], u_by["Y"]), n_resamples=10000),
        "W_B_minus_Y": _independent_bootstrap_v04(_sub(w_by["B"], w_by["Y"]), n_resamples=10000),
        "W_M_minus_G2": _independent_bootstrap_v04(_sub(w_by["M"], w_by["G2"]), n_resamples=10000),
    }


def _ind_compute_group_e_joint(d_res: dict[str, Any], e_res: dict[str, Any]) -> dict[str, Any]:
    """Independently compute Group E x D Q1, Q2, Q3 joint comparisons directly from raw D and E CSVs."""
    seeds = list(range(5001, 5065))

    def _run(src: dict[str, Any], env: str, sh: str, sd: int, arm: str) -> dict[str, str]:
        return src["runs_by_key"][f"{env}__{sh}__s{sd}__{arm}"]

    def _ag(src: dict[str, Any], env: str, sh: str, sd: int, arm: str, aid: str) -> dict[str, str]:
        rk = f"{env}__{sh}__s{sd}__{arm}"
        return next(a for a in src["agents_by_run"][rk] if a["agent_id"] == aid)

    def _set5400(src: dict[str, Any], env: str, sh: str, sd: int, arm: str, buyer_id: str | None = None) -> int:
        rk = f"{env}__{sh}__s{sd}__{arm}"
        return sum(
            1
            for t in src["trades_by_run"][rk]
            if t["status"] == "SETTLED"
            and int(t["entry_term_s"]) == 5400
            and (buyer_id is None or t["buyer_user_id"] == buyer_id)
        )

    # Q1: D3 grid effect under S2, S3, S4 + S4-S3 + SB S2 & S4
    q1_s2, q1_s3, q1_s4, q1_s4_s3, q1_s4_s2 = [], [], [], [], []
    q1_sb_s2, q1_sb_s4 = [], []
    sb_s4_ultra = 0
    for sd in seeds:
        tb = f"wb_{(sd % 8) + 1:02d}"
        d_s2 = int(_run(e_res, "D3_ULTRASHORT", "BASE", sd, "MW_B4_S2")["welfare_fen"]) - int(_run(e_res, "D3_ULTRASHORT", "BASE", sd, "MW_B4_2H_S2")["welfare_fen"])
        d_s3 = int(_run(e_res, "D3_ULTRASHORT", "BASE", sd, "MW_B4_S3")["welfare_fen"]) - int(_run(e_res, "D3_ULTRASHORT", "BASE", sd, "MW_B4_2H_S3")["welfare_fen"])
        d_s4 = int(_run(d_res, "D3_ULTRASHORT", "BASE", sd, "MW_B4_S4")["welfare_fen"]) - int(_run(d_res, "D3_ULTRASHORT", "BASE", sd, "MW_B4_2H_S4")["welfare_fen"])
        q1_s2.append(d_s2)
        q1_s3.append(d_s3)
        q1_s4.append(d_s4)
        q1_s4_s3.append(d_s4 - d_s3)
        q1_s4_s2.append(d_s4 - d_s2)
        q1_sb_s2.append(
            int(_ag(d_res, "D3_ULTRASHORT", "BASE", sd, "SB_B4", tb)["net_utility_fen"])
            - int(_ag(d_res, "D3_ULTRASHORT", "BASE", sd, "SB_B4_2H", tb)["net_utility_fen"])
        )
        q1_sb_s4.append(
            int(_ag(e_res, "D3_ULTRASHORT", "BASE", sd, "SB_B4_S4", tb)["net_utility_fen"])
            - int(_ag(e_res, "D3_ULTRASHORT", "BASE", sd, "SB_B4_2H_S4", tb)["net_utility_fen"])
        )
        sb_s4_ultra += _set5400(e_res, "D3_ULTRASHORT", "BASE", sd, "SB_B4_S4", buyer_id=tb)

    # Q2: D3 & D0 G1-G2, M-G1, M-G2
    q2: dict[str, dict[str, Any]] = {}
    for env in ("D0_BASE", "D3_ULTRASHORT"):
        v_g1_g2, v_m_g1, v_m_g2 = [], [], []
        for sd in seeds:
            wm = int(_run(d_res, env, "BASE", sd, "MW_B4_S4")["welfare_fen"])
            wg1 = int(_run(e_res, env, "BASE", sd, "MW_B4_1H_S4")["welfare_fen"])
            wg2 = int(_run(d_res, env, "BASE", sd, "MW_B4_2H_S4")["welfare_fen"])
            v_g1_g2.append(wg1 - wg2)
            v_m_g1.append(wm - wg1)
            v_m_g2.append(wm - wg2)
        q2[env] = {
            "G1_minus_G2": _independent_bootstrap_v04(v_g1_g2, n_resamples=10000),
            "M_minus_G1": _independent_bootstrap_v04(v_m_g1, n_resamples=10000),
            "M_minus_G2": _independent_bootstrap_v04(v_m_g2, n_resamples=10000),
        }

    # Q3: D4 4-cell & triple difference (U, self_use, cash)
    cells_u: dict[str, list[int]] = defaultdict(list)
    cells_self: dict[str, list[int]] = defaultdict(list)
    cells_cash: dict[str, list[int]] = defaultdict(list)
    for sd in seeds:
        ts = f"ws_{(sd % 8) + 1:02d}"
        for ck, s_src, r_src, env, sh in (
            ("c00", e_res, d_res, "D0_BASE", "BASE"),
            ("c10", d_res, d_res, "D4_DELAY_BASE", "BASE"),
            ("c01", d_res, d_res, "D4_SELLER_RETURN", "SELLER_RETURN"),
            ("c11", d_res, d_res, "D4_DELAY_SELLER_RETURN", "SELLER_RETURN"),
        ):
            a_s4 = _ag(s_src, env, sh, sd, "SS_S4", ts)
            a_r = _ag(r_src, env, sh, sd, "REF_B2_S2", ts)
            cells_u[ck].append(int(a_s4["net_utility_fen"]) - int(a_r["net_utility_fen"]))
            cells_self[ck].append(int(a_s4["completed_task_value_fen"]) - int(a_r["completed_task_value_fen"]))
            cells_cash[ck].append(int(a_s4["cash_delta_fen"]) - int(a_r["cash_delta_fen"]))

    def _triple(m: dict[str, list[int]]) -> dict[str, Any]:
        d_sr = [a - b for a, b in zip(m["c11"], m["c01"])]
        d_no = [a - b for a, b in zip(m["c10"], m["c00"])]
        tri = [a - b for a, b in zip(d_sr, d_no)]
        return {
            "c00": _independent_bootstrap_v04(m["c00"], n_resamples=10000),
            "c10": _independent_bootstrap_v04(m["c10"], n_resamples=10000),
            "c01": _independent_bootstrap_v04(m["c01"], n_resamples=10000),
            "c11": _independent_bootstrap_v04(m["c11"], n_resamples=10000),
            "delay_with_sr": _independent_bootstrap_v04(d_sr, n_resamples=10000),
            "delay_without_sr": _independent_bootstrap_v04(d_no, n_resamples=10000),
            "triple_diff": _independent_bootstrap_v04(tri, n_resamples=10000),
            "triple_diff_vals": tri,
        }

    return {
        "q1": {
            "D3_MW_S2": _independent_bootstrap_v04(q1_s2, n_resamples=10000),
            "D3_MW_S3": _independent_bootstrap_v04(q1_s3, n_resamples=10000),
            "D3_MW_S4": _independent_bootstrap_v04(q1_s4, n_resamples=10000),
            "D3_MW_S4_minus_S3": _independent_bootstrap_v04(q1_s4_s3, n_resamples=10000),
            "D3_MW_S4_minus_S2": _independent_bootstrap_v04(q1_s4_s2, n_resamples=10000),
            "D3_SB_S2": _independent_bootstrap_v04(q1_sb_s2, n_resamples=10000),
            "D3_SB_S4": _independent_bootstrap_v04(q1_sb_s4, n_resamples=10000),
            "D3_SB_S4_target_ultra_settled": sb_s4_ultra,
        },
        "q2": q2,
        "q3": {
            "net_utility": _triple(cells_u),
            "self_use_task_value": _triple(cells_self),
            "cash_delta": _triple(cells_cash),
        },
    }


def _verify_v041_suite_doc(
    doc_path: Path,
    *,
    results: dict[str, dict[str, Any]],
    b1_4h_res: dict[str, Any] | None = None,
    strict_tables: bool = True,
    require_group_e: bool = False,
) -> dict[str, Any]:
    """Structured section/header/row/column verification for v0.4.1 / v0.4.2 suite reports (strips footnotes/comments!)."""
    errs: list[str] = []
    if not doc_path.exists():
        return {"ok": False, "doc_path": str(doc_path), "tables_parsed": 0, "errors": [f"Doc missing: {doc_path}"]}
    raw_text = doc_path.read_text(encoding="utf-8")
    if "file:///" in raw_text:
        errs.append("doc contains forbidden absolute file:/// link")
    text = _strip_footnotes_and_comments(raw_text)
    tables = _parse_markdown_tables_with_sections(text)

    # Check code_fingerprint present (outside footnotes/comments)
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
        exp_wtl = f"{ind_val['wins']}/{ind_val['ties']}/{ind_val['losses']}"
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
                    if not _check_signed_num_in_cell(r[m_col], ind_val["mean"]):
                        errs.append(f"doc Group A val table [{sec}] mean mismatch: expected {ind_val['mean']:+.2f} in {r[m_col]!r}")
                    if not _check_ci_in_cell(r[ci_col], ind_val["ci95_low"], ind_val["ci95_high"]):
                        errs.append(f"doc Group A val table [{sec}] CI mismatch: expected [{ind_val['ci95_low']:+.2f}, {ind_val['ci95_high']:+.2f}] in {r[ci_col]!r}")
                    if wtl_col and exp_wtl not in _fmt_sign_norm(r[wtl_col]):
                        errs.append(f"doc Group A val table [{sec}] W/T/L mismatch: expected {exp_wtl} in {r[wtl_col]!r}")
                    break
            if found_val_row:
                break
        if strict_tables and not found_val_row:
            errs.append("doc missing required structured Group A (3001-3120 B4-B2) summary table row")

    # 3. Verify Group B cross-batch ablation table (INCLUDING interaction B - P - F + T = -161.30!)
    b_res = results.get("group_b_ablation")
    if val_res and val_res.get("ok") and b_res and b_res.get("ok"):
        ind_b = _ind_compute_group_b_cross_batch(val_res, b_res)
        b_match_patterns: list[tuple[str, tuple[str, ...]]] = [
            ("U_B_minus_P_minus_F_plus_T", ("B-P-F+T", "交互")),
            ("U_P_minus_T", ("P-T", "PRIOR_ONLY-STATIC", "PRIOR_ONLY-T")),
            ("U_B_minus_P", ("B-P", "B4-PRIOR_ONLY")),
            ("U_F_minus_T", ("F-T", "UNIFORM_START-STATIC", "UNIFORM_START-T")),
            ("U_B_minus_F", ("B-F", "B4-UNIFORM_START")),
            ("U_H_minus_P", ("H-P", "HOLD_RATE-PRIOR_ONLY")),
            ("U_B_minus_H", ("B-H", "B4-HOLD_RATE")),
            ("U_B_minus_Q", ("B-Q", "B4-NO_WAIT")),
            ("U_B_minus_Y", ("B-Y", "SB_B4-SB_B4_2H", "B4-B4_2H")),
            ("W_B_minus_Y", ("SB_B4-SB_B4_2H", "W_B_minus_Y")),
            ("W_M_minus_G2", ("M-G2", "MW_B4_S4-MW_B4_2H_S4")),
        ]
        found_b_inter = False
        seen_b_keys: set[str] = set()
        for sec, hdrs, rows in tables:
            m_col = next((h for h in hdrs if "均值" in h), None)
            ci_col = next((h for h in hdrs if "95%" in h or "CI" in h or "区间" in h), None)
            wtl_col = next((h for h in hdrs if "胜" in h and "负" in h), None)
            if not (m_col and ci_col):
                continue
            sec_norm = _fmt_sign_norm(sec)
            table_text_norm = _fmt_sign_norm(" ".join(" ".join(r.values()) for r in rows))
            if "B-P-F+T" not in table_text_norm and "PRIOR_ONLY" not in table_text_norm and "消融" not in sec_norm:
                continue
            for r in rows:
                k0_norm = _fmt_sign_norm(r[hdrs[0]])
                row_norm = _fmt_sign_norm(" ".join(r.values()))
                matched_bk = None
                for bk, pats in b_match_patterns:
                    if bk == "U_B_minus_P_minus_F_plus_T":
                        if "B-P-F+T" in k0_norm or ("交互" in k0_norm and ("B" in row_norm or "P" in row_norm or "消融" in sec_norm)):
                            matched_bk = bk
                            break
                    elif bk == "W_M_minus_G2":
                        if ("M-G2" in k0_norm or "MW_B4_S4-MW_B4_2H_S4" in k0_norm) and "D3" not in row_norm and "D0" not in row_norm:
                            matched_bk = bk
                            break
                    elif bk == "U_B_minus_Y":
                        if ("B-Y" in k0_norm or "B4-B4_2H" in k0_norm or "SB_B4-SB_B4_2H" in k0_norm) and "总福利" not in k0_norm and "全市场" not in k0_norm and "ΔW" not in k0_norm and "W(" not in k0_norm and "市场W" not in row_norm and "D3" not in row_norm and "D0" not in row_norm:
                            matched_bk = bk
                            break
                    elif bk == "W_B_minus_Y":
                        if ("SB_B4-SB_B4_2H" in k0_norm or "W_B_minus_Y" in k0_norm) and ("全市场" in k0_norm or "总福利" in k0_norm or "ΔW" in k0_norm) and "D3" not in row_norm and "D0" not in row_norm:
                            matched_bk = bk
                            break
                    else:
                        if any(p == k0_norm or f"({p})" in k0_norm or k0_norm.startswith(p) or f"`{p}`" in _fmt_sign_norm(r[hdrs[0]]) for p in pats):
                            if "D1" not in row_norm and "D3" not in row_norm and "C组" not in row_norm and "4001" not in row_norm:
                                matched_bk = bk
                                break
                if matched_bk is None:
                    continue
                if matched_bk == "U_B_minus_P_minus_F_plus_T":
                    found_b_inter = True
                seen_b_keys.add(matched_bk)
                st_b = ind_b[matched_bk]
                if not _check_signed_num_in_cell(r[m_col], st_b["mean"]):
                    errs.append(f"doc Group B table [{sec}] {matched_bk} mean mismatch: expected {st_b['mean']:+.2f} in {r[m_col]!r}")
                if not _check_ci_in_cell(r[ci_col], st_b["ci95_low"], st_b["ci95_high"]):
                    errs.append(f"doc Group B table [{sec}] {matched_bk} CI95 mismatch: expected [{st_b['ci95_low']:+.2f}, {st_b['ci95_high']:+.2f}] in {r[ci_col]!r}")
                if wtl_col:
                    exp_w = f"{st_b['wins']}/{st_b['ties']}/{st_b['losses']}"
                    if exp_w not in _fmt_sign_norm(r[wtl_col]):
                        errs.append(f"doc Group B table [{sec}] {matched_bk} W/T/L mismatch: expected {exp_w} in {r[wtl_col]!r}")
        if strict_tables and not found_b_inter:
            errs.append("doc missing required Group B interaction (B - P - F + T) structured table row")

    # 4. Verify Group C confirmatory 5-shock primary test (mean, median, P10, W/T/L, 95% CI, 99% CI!) + 5-shock Bonferroni 99% table!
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

        c_tbl = None
        for sec, hdrs, rows in tables:
            if any("99%" in h or "Bonferroni" in h for h in hdrs) and any("均值" in h for h in hdrs) and (
                any("Bonferroni" in h for h in hdrs) or any(_strip_md(r[hdrs[0]]) == "BASE" for r in rows)
            ):
                c_tbl = (sec, hdrs, rows)
                break
        if c_tbl is None:
            if strict_tables:
                errs.append("doc missing required Group C 5-shock Bonferroni 99% table")
        else:
            sec, hdrs, rows = c_tbl
            m_col = next(h for h in hdrs if "均值" in h)
            med_col = next((h for h in hdrs if "中位" in h), None)
            p10_col = next((h for h in hdrs if "P10" in h), None)
            c95_col = next((h for h in hdrs if "95%" in h), None)
            c99_col = next(h for h in hdrs if "99%" in h or "Bonferroni" in h)
            wtl_col = next((h for h in hdrs if "胜" in h and "负" in h), None)
            seen_sh: set[str] = set()
            seen_main = False
            for r in rows:
                k0 = _strip_md(r[hdrs[0]])
                if k0 in ALL_SHOCKS:
                    if k0 in seen_sh:
                        errs.append(f"doc Group C [{sec}] duplicate shock row {k0}")
                    seen_sh.add(k0)
                    ind_s = _independent_bootstrap_v04(by_sh_diffs[k0], n_resamples=10000)
                    if not _check_signed_num_in_cell(r[m_col], ind_s["mean"]):
                        errs.append(f"doc Group C [{sec}] {k0} mean mismatch: expected {ind_s['mean']:+.2f} in {r[m_col]!r}")
                    if med_col and not _check_signed_num_in_cell(r[med_col], ind_s["median"]):
                        errs.append(f"doc Group C [{sec}] {k0} median mismatch: expected {ind_s['median']:+.2f} in {r[med_col]!r}")
                    if c95_col and not _check_ci_in_cell(r[c95_col], ind_s["ci95_low"], ind_s["ci95_high"]):
                        errs.append(f"doc Group C [{sec}] {k0} CI95 mismatch: expected [{ind_s['ci95_low']:+.2f}, {ind_s['ci95_high']:+.2f}] in {r[c95_col]!r}")
                    if not _check_ci_in_cell(r[c99_col], ind_s["ci99_low"], ind_s["ci99_high"]):
                        errs.append(f"doc Group C [{sec}] {k0} CI99 mismatch: expected [{ind_s['ci99_low']:+.2f}, {ind_s['ci99_high']:+.2f}] in {r[c99_col]!r}")
                    if wtl_col:
                        exp_wtl = f"{ind_s['wins']}/{ind_s['ties']}/{ind_s['losses']}"
                        if exp_wtl not in _fmt_sign_norm(r[wtl_col]):
                            errs.append(f"doc Group C [{sec}] {k0} W/T/L mismatch: expected {exp_wtl} in {r[wtl_col]!r}")
                elif "五情景等权" in k0 or "主检验" in k0 or "EQUAL_WEIGHT" in k0:
                    if seen_main:
                        errs.append(f"doc Group C [{sec}] duplicate 5-shock primary row")
                    seen_main = True
                    if not _check_signed_num_in_cell(r[m_col], ind_c5["mean"]):
                        errs.append(f"doc Group C [{sec}] 5-shock primary mean mismatch: expected {ind_c5['mean']:+.2f} in {r[m_col]!r}")
                    if med_col and not _check_signed_num_in_cell(r[med_col].split("/")[0] if (p10_col == med_col and "/" in r[med_col]) else r[med_col], ind_c5["median"]):
                        errs.append(f"doc Group C [{sec}] 5-shock primary median mismatch: expected {ind_c5['median']:+.2f} in {r[med_col]!r}")
                    if p10_col:
                        p10_cell = r[p10_col].split("/", 1)[1] if (p10_col == med_col and "/" in r[p10_col]) else r[p10_col]
                        if not _check_signed_num_in_cell(p10_cell, ind_c5["p10"]):
                            errs.append(f"doc Group C [{sec}] 5-shock primary P10 mismatch: expected {ind_c5['p10']:+.2f} in {r[p10_col]!r}")
                    if c95_col and not _check_ci_in_cell(r[c95_col], ind_c5["ci95_low"], ind_c5["ci95_high"]):
                        errs.append(f"doc Group C [{sec}] 5-shock primary CI95 mismatch: expected [{ind_c5['ci95_low']:+.2f}, {ind_c5['ci95_high']:+.2f}] in {r[c95_col]!r}")
                    if not _check_ci_in_cell(r[c99_col], ind_c5["ci99_low"], ind_c5["ci99_high"]):
                        errs.append(f"doc Group C [{sec}] 5-shock primary CI99 mismatch: expected [{ind_c5['ci99_low']:+.2f}, {ind_c5['ci99_high']:+.2f}] in {r[c99_col]!r}")
                    if wtl_col:
                        exp_wtl_5 = f"{ind_c5['wins']}/{ind_c5['ties']}/{ind_c5['losses']}"
                        if exp_wtl_5 not in _fmt_sign_norm(r[wtl_col]):
                            errs.append(f"doc Group C [{sec}] 5-shock primary W/T/L mismatch: expected {exp_wtl_5} in {r[wtl_col]!r}")
            if strict_tables and seen_sh != set(ALL_SHOCKS):
                errs.append(f"doc Group C table [{sec}] missing shocks: {sorted(set(ALL_SHOCKS) - seen_sh)}")
            if strict_tables and not seen_main:
                errs.append(f"doc Group C table [{sec}] missing 5-shock equal-weight primary row")
            # If median/W/T/L weren't dedicated columns in the Group C table, ALSO verify them in the Group C primary section!
            if not med_col:
                c_sec_found = False
                for h_txt, body in _extract_markdown_sections(text):
                    if ("C 组" in h_txt or "主检验" in h_txt or "4001" in h_txt) and ("五情景" in body or "中位" in body):
                        c_sec_found = True
                        b_norm = _fmt_sign_norm(body)
                        exp_med_str = f"{ind_c5['median']:+.2f}"
                        exp_med_plain = f"{ind_c5['median']:.2f}"
                        if exp_med_str not in b_norm and exp_med_plain not in b_norm:
                            errs.append(f"doc Group C section [{h_txt}] missing/wrong 5-shock primary median: expected {exp_med_str}")
                        exp_wtl_5 = f"{ind_c5['wins']}/{ind_c5['ties']}/{ind_c5['losses']}"
                        if exp_wtl_5 not in b_norm:
                            errs.append(f"doc Group C section [{h_txt}] missing/wrong 5-shock primary W/T/L: expected {exp_wtl_5}")
                        break
                if strict_tables and not c_sec_found:
                    errs.append("doc missing Group C primary section median & W/T/L check")

    # 5. Verify Group D key table (INCLUDING D3_M_minus_G2 = +644.25!)
    d_res = results.get("group_d_shift")
    if d_res and d_res.get("ok"):
        d_seeds = list(range(5001, 5065))
        ind_d_key: dict[str, dict[str, Any]] = {}
        for cid in ("D1_DiD_online_mitigation", "D2S_M_minus_R", "D2D_M_minus_R", "D3_M_minus_G2", "D3_M_minus_R", "D3_vs_D0_MW_grid_DiD", "D4_DELAY_SR_S4_minus_S2", "D4_DELAY_vs_NODELAY_SR_S4_minus_S2_DiD"):
            dspec = GROUP_D_COMPARISON_SPECS[cid]
            dscope = dspec[0]
            vals_d: list[int] = []
            for sd in d_seeds:
                tb = f"wb_{(sd % 8) + 1:02d}"
                ts = f"ws_{(sd % 8) + 1:02d}"
                if dscope in ("BUYER", "SELLER", "MARKET"):
                    _, ea, sa, aa, eb, sb, ab = dspec
                    rka, rkb = f"{ea}__{sa}__s{sd}__{aa}", f"{eb}__{sb}__s{sd}__{ab}"
                    if dscope == "BUYER":
                        va = int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][rka] if a["agent_id"] == tb))
                        vb = int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][rkb] if a["agent_id"] == tb))
                    elif dscope == "SELLER":
                        va = int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][rka] if a["agent_id"] == ts))
                        vb = int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][rkb] if a["agent_id"] == ts))
                    else:
                        va = int(d_res["runs_by_key"][rka]["welfare_fen"])
                        vb = int(d_res["runs_by_key"][rkb]["welfare_fen"])
                    vals_d.append(va - vb)
                else:
                    _, (ea1, sa1, aa1, ea2, sa2, aa2), (eb1, sb1, ab1, eb2, sb2, ab2) = dspec
                    k1a, k2a = f"{ea1}__{sa1}__s{sd}__{aa1}", f"{ea2}__{sa2}__s{sd}__{aa2}"
                    k1b, k2b = f"{eb1}__{sb1}__s{sd}__{ab1}", f"{eb2}__{sb2}__s{sd}__{ab2}"
                    if dscope == "BUYER_DID":
                        va = int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][k1a] if a["agent_id"] == tb)) - int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][k2a] if a["agent_id"] == tb))
                        vb = int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][k1b] if a["agent_id"] == tb)) - int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][k2b] if a["agent_id"] == tb))
                    elif dscope == "SELLER_DID":
                        va = int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][k1a] if a["agent_id"] == ts)) - int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][k2a] if a["agent_id"] == ts))
                        vb = int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][k1b] if a["agent_id"] == ts)) - int(next(a["net_utility_fen"] for a in d_res["agents_by_run"][k2b] if a["agent_id"] == ts))
                    else:
                        va = int(d_res["runs_by_key"][k1a]["welfare_fen"]) - int(d_res["runs_by_key"][k2a]["welfare_fen"])
                        vb = int(d_res["runs_by_key"][k1b]["welfare_fen"]) - int(d_res["runs_by_key"][k2b]["welfare_fen"])
                    vals_d.append(va - vb)
            ind_d_key[cid] = _independent_bootstrap_v04(vals_d, n_resamples=10000)

        found_d3_m_g2 = False
        for sec, hdrs, rows in tables:
            m_col = next((h for h in hdrs if "均值" in h or "ΔW" in h), None)
            ci_col = next((h for h in hdrs if "95%" in h or "CI" in h or "区间" in h), None)
            wtl_col = next((h for h in hdrs if "胜" in h and "负" in h), None)
            if not m_col:
                continue
            for r in rows:
                k0_norm = _fmt_sign_norm(r[hdrs[0]])
                row_norm = _fmt_sign_norm(" ".join(r.values()))
                for cid, st_d in ind_d_key.items():
                    hit = bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(cid)}(?![A-Za-z0-9_])", k0_norm))
                    if not hit and cid == "D3_M_minus_G2":
                        hit = ("D3" in row_norm and ("M-G2" in row_norm or ("MW_B4_S4" in row_norm and "MW_B4_2H_S4" in row_norm) or ("S4" in k0_norm and "网格" in _fmt_sign_norm(sec))) and "DiD" not in row_norm and "G1" not in row_norm and "S3" not in k0_norm and "S2" not in k0_norm)
                    if hit:
                        if cid == "D3_M_minus_G2":
                            found_d3_m_g2 = True
                        if not _check_signed_num_in_cell(r[m_col], st_d["mean"]):
                            errs.append(f"doc Group D table [{sec}] {cid} mean mismatch: expected {st_d['mean']:+.2f} in {r[m_col]!r}")
                        if ci_col and not _check_ci_in_cell(r[ci_col], st_d["ci95_low"], st_d["ci95_high"]):
                            errs.append(f"doc Group D table [{sec}] {cid} CI95 mismatch: expected [{st_d['ci95_low']:+.2f}, {st_d['ci95_high']:+.2f}] in {r[ci_col]!r}")
                        if wtl_col:
                            exp_w = f"{st_d['wins']}/{st_d['ties']}/{st_d['losses']}"
                            if exp_w not in _fmt_sign_norm(r[wtl_col]):
                                errs.append(f"doc Group D table [{sec}] {cid} W/T/L mismatch: expected {exp_w} in {r[wtl_col]!r}")
        if strict_tables and not found_d3_m_g2:
            errs.append("doc missing required Group D D3_M_minus_G2 (+644.25) structured table row")

    # 6. Verify Group E 9-arm + Q1/Q2/Q3 tables when required (v0.4.2)!
    e_res = results.get("group_e_supplement")
    if require_group_e and e_res and e_res.get("ok") and d_res and d_res.get("ok"):
        ind_e = _ind_compute_group_e_joint(d_res, e_res)
        # 6a. 9-arm table
        seen_e9: set[tuple[str, str]] = set()
        for sec, hdrs, rows in tables:
            if "环境" in hdrs and any("臂" in h for h in hdrs) and any("W" in h for h in hdrs):
                arm_c = next(h for h in hdrs if "臂" in h)
                w_c = next(h for h in hdrs if "W" in h and "合计" in h) if any("W" in h and "合计" in h for h in hdrs) else next(h for h in hdrs if "W" in h)
                s_c = next((h for h in hdrs if "成功总笔数" in h or "总成交" in h or "成功笔数" in h), None)
                s54_c = next((h for h in hdrs if "5400" in h or "1.5h" in h), None)
                for r in rows:
                    env_v = _strip_md(r["环境"])
                    arm_v = _strip_md(r[arm_c])
                    if (env_v, arm_v) in APPENDIX_B_ARM_DIGESTS:
                        seen_e9.add((env_v, arm_v))
                        w_sum = sum(int(e_res["runs_by_key"][f"{env_v}__BASE__s{sd}__{arm_v}"]["welfare_fen"]) for sd in range(5001, 5065))
                        set_sum = sum(int(e_res["runs_by_key"][f"{env_v}__BASE__s{sd}__{arm_v}"]["settled_count"]) for sd in range(5001, 5065))
                        s54_sum = sum(
                            1
                            for sd in range(5001, 5065)
                            for tr in e_res["trades_by_run"][f"{env_v}__BASE__s{sd}__{arm_v}"]
                            if tr["status"] == "SETTLED" and int(tr["entry_term_s"]) == 5400
                        )
                        if not _check_signed_num_in_cell(r[w_c], float(w_sum)):
                            errs.append(f"doc Group E 9-arm [{sec}] {env_v}/{arm_v} W sum mismatch: expected {w_sum} in {r[w_c]!r}")
                        if s_c and not _check_signed_num_in_cell(r[s_c], float(set_sum)):
                            errs.append(f"doc Group E 9-arm [{sec}] {env_v}/{arm_v} settled mismatch: expected {set_sum} in {r[s_c]!r}")
                        if s54_c and not _check_signed_num_in_cell(r[s54_c], float(s54_sum)):
                            errs.append(f"doc Group E 9-arm [{sec}] {env_v}/{arm_v} 5400s settled mismatch: expected {s54_sum} in {r[s54_c]!r}")
        if strict_tables and seen_e9 != set(APPENDIX_B_ARM_DIGESTS.keys()):
            errs.append(f"doc Group E 9-arm table missing arms: {sorted(set(APPENDIX_B_ARM_DIGESTS.keys()) - seen_e9)}")

        # 6b. Verify Q1 (S2/S3/S4 grid), Q2 (D3 G1-G2 & M-G1), Q3 (D4 triple diff U, self_use, cash) structured rows!
        e_targets: dict[str, dict[str, Any]] = {
            "E_Q1_D3_S2": ind_e["q1"]["D3_MW_S2"],
            "E_Q1_D3_S3": ind_e["q1"]["D3_MW_S3"],
            "E_Q1_D3_S4": ind_e["q1"]["D3_MW_S4"],
            "E_Q1_D3_S4_minus_S3": ind_e["q1"]["D3_MW_S4_minus_S3"],
            "E_Q1_D3_SB_S4": ind_e["q1"]["D3_SB_S4"],
            "E_Q2_D3_G1_minus_G2": ind_e["q2"]["D3_ULTRASHORT"]["G1_minus_G2"],
            "E_Q2_D3_M_minus_G1": ind_e["q2"]["D3_ULTRASHORT"]["M_minus_G1"],
            "E_Q2_D0_G1_minus_G2": ind_e["q2"]["D0_BASE"]["G1_minus_G2"],
            "E_Q2_D0_M_minus_G1": ind_e["q2"]["D0_BASE"]["M_minus_G1"],
            "E_Q3_TRIPLE_U": ind_e["q3"]["net_utility"]["triple_diff"],
            "E_Q3_TRIPLE_SELF": ind_e["q3"]["self_use_task_value"]["triple_diff"],
            "E_Q3_TRIPLE_CASH": ind_e["q3"]["cash_delta"]["triple_diff"],
        }
        seen_eq: set[str] = set()
        for sec, hdrs, rows in tables:
            m_col = next((h for h in hdrs if "均值" in h or "Δ" in h or "三重差分" in h), None)
            ci_col = next((h for h in hdrs if "95%" in h or "CI" in h or "区间" in h), None)
            wtl_col = next((h for h in hdrs if "胜" in h and "负" in h), None)
            if not m_col:
                continue
            for r in rows:
                row_norm = "|".join(_fmt_sign_norm(v) for v in r.values())
                for ek, st_eq in e_targets.items():
                    if re.search(rf"(?<![A-Za-z0-9_]){re.escape(ek)}(?![A-Za-z0-9_])", row_norm):
                        seen_eq.add(ek)
                        if not _check_signed_num_in_cell(r[m_col], st_eq["mean"], tol=0.02):
                            errs.append(f"doc Group E [{sec}] {ek} mean mismatch: expected {st_eq['mean']:+.2f} in {r[m_col]!r}")
                        if ci_col and not _check_ci_in_cell(r[ci_col], st_eq["ci95_low"], st_eq["ci95_high"]):
                            errs.append(f"doc Group E [{sec}] {ek} CI95 mismatch: expected [{st_eq['ci95_low']:+.2f}, {st_eq['ci95_high']:+.2f}] in {r[ci_col]!r}")
                        if wtl_col:
                            exp_w = f"{st_eq['wins']}/{st_eq['ties']}/{st_eq['losses']}"
                            if exp_w not in _fmt_sign_norm(r[wtl_col]):
                                errs.append(f"doc Group E [{sec}] {ek} W/T/L mismatch: expected {exp_w} in {r[wtl_col]!r}")
        if strict_tables:
            missing_eq = sorted(set(e_targets.keys()) - seen_eq)
            if missing_eq:
                errs.append(f"doc missing required Group E Q1/Q2/Q3 structured table rows: {missing_eq}")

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
    v041_suite: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """Explicit historical cross-version reconciliation (missing explicit dirs or unexpected diffs FAIL exit code; omitted -> UNAVAILABLE!)."""
    out: dict[str, Any] = {}
    errs: list[str] = []

    for h_label, h_arg, expect_zero_diffs in (("v031", v031_full, False), ("v032", v032_full, True)):
        if not h_arg:
            out[h_label] = {"status": "UNAVAILABLE", "available": False}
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

    econ_cols_suite = (
        "input_digest", "welfare_fen", "buyer_utility_sum_fen", "seller_utility_sum_fen",
        "tasks_completed", "locked_count", "settled_count", "settled_volume_fen", "markdown_triggered_count",
    )

    for s_key, s_arg, s_slots, exp_tot in (
        (
            "v040_suite",
            v040_suite,
            [
                "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
                "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
            ],
            7464,
        ),
        (
            "v041_suite",
            v041_suite,
            [
                "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
                "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
                "group_b_ablation", "group_c_oos", "group_d_shift",
            ],
            16368,
        ),
    ):
        if not s_arg:
            out[s_key] = {"status": "UNAVAILABLE", "available": False}
            continue
        h_root = Path(s_arg)
        if not h_root.exists() or suite_results is None:
            msg = f"Explicitly requested historical {s_key} missing: {h_root}"
            out[s_key] = {"status": "FAILED", "available": False, "error": msg}
            errs.append(msg)
            continue
        slot_stats: dict[str, Any] = {}
        total_cmp = 0
        total_econ_diffs = 0
        first_diff: dict[str, Any] | None = None
        for sl in s_slots:
            hp = h_root / sl / "runs.csv"
            if not hp.exists():
                msg = f"Historical {s_key} missing {sl}/runs.csv"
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
                msg = f"{s_key}/{sl} key set mismatch: old={len(h_runs)} new={len(n_runs)}"
                errs.append(msg)
                slot_stats[sl] = {"ok": False, "error": msg}
                continue
            sl_diffs = 0
            for rk in sorted(n_runs.keys()):
                total_cmp += 1
                nr, hr = n_runs[rk], h_runs[rk]
                for col in econ_cols_suite:
                    if str(nr[col]) != str(hr[col]):
                        sl_diffs += 1
                        total_econ_diffs += 1
                        if first_diff is None:
                            first_diff = {"slot": sl, "run_key": rk, "field": col, "historical": hr[col], "current": nr[col]}
                        break
            if sl_diffs > 0:
                errs.append(f"{s_key}/{sl} has {sl_diffs} economic diffs vs current suite")
            slot_stats[sl] = {"ok": sl_diffs == 0, "compared_runs": len(n_runs), "econ_diff_runs": sl_diffs}
        out[s_key] = {
            "status": "PASSED" if (total_econ_diffs == 0 and total_cmp == exp_tot and all(v.get("ok") for v in slot_stats.values())) else "FAILED",
            "available": True,
            "path": str(h_root),
            "total_compared_runs": total_cmp,
            "total_econ_diff_runs": total_econ_diffs,
            "first_diff": first_diff,
            "by_slot": slot_stats,
        }

    return out, errs


def _compute_appendix_digests(
    results: dict[str, dict[str, Any]],
    *,
    include_v042_ab: bool = False,
    ref_576_path: str = "",
) -> dict[str, Any]:
    """Independently compute legacy 7 digests + v0.4.2 Appendix A (11+1) & Appendix B (9+1 + optional Ref-576 diff)."""
    a_slots = [
        "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
        "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
    ]
    ad_slots = a_slots + ["group_b_ablation", "group_c_oos", "group_d_shift"]
    computed: dict[str, Any] = {}
    errors: list[str] = []

    def _ad_row(sl: str, r: dict[str, str]) -> list[Any]:
        return [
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

    # 1. Legacy A_ALL (7,464 rows)
    a_rows: list[list[Any]] = []
    if all(results.get(sl) and results[sl].get("ok") for sl in a_slots):
        for sl in a_slots:
            for r in results[sl]["runs_by_key"].values():
                a_rows.append(_ad_row(sl, r))
        dig = _reference_digest(a_rows)
        ok = (len(a_rows) == 7464 and dig == APPENDIX_REFERENCE_DIGESTS["A_ALL"])
        computed["A_ALL"] = {"rows": len(a_rows), "actual": dig, "expected": APPENDIX_REFERENCE_DIGESTS["A_ALL"], "match": ok}
        if not ok:
            errors.append(f"Appendix digest A_ALL mismatch: actual={dig} expected={APPENDIX_REFERENCE_DIGESTS['A_ALL']}")

    # 2. Legacy A_PRIMARY (120 rows)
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

    # 3. Legacy B 4 single-buyer variants + G2 (120 rows each)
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

    # 4. v0.4.2 Appendix A: ALL 11 A-D batches + merged 16,368 SHA-256
    appendix_a: dict[str, Any] = {}
    if include_v042_ab and all(results.get(sl) and results[sl].get("ok") for sl in ad_slots):
        merged_ad: list[list[Any]] = []
        for sl in ad_slots:
            sl_rows = [_ad_row(sl, r) for r in results[sl]["runs_by_key"].values()]
            merged_ad.extend(sl_rows)
            exp_cnt, exp_dig = APPENDIX_A_BATCH_DIGESTS[sl]
            act_dig = _reference_digest(sl_rows)
            ok_sl = (len(sl_rows) == exp_cnt and act_dig == exp_dig)
            appendix_a[sl] = {"rows": len(sl_rows), "expected_rows": exp_cnt, "actual": act_dig, "expected": exp_dig, "match": ok_sl}
            if not ok_sl:
                errors.append(f"Appendix A [{sl}] mismatch: rows={len(sl_rows)}/{exp_cnt} actual={act_dig} expected={exp_dig}")
        act_m = _reference_digest(merged_ad)
        ok_m = (len(merged_ad) == 16368 and act_m == APPENDIX_A_MERGED_16368_DIGEST)
        appendix_a["MERGED_16368"] = {"rows": len(merged_ad), "actual": act_m, "expected": APPENDIX_A_MERGED_16368_DIGEST, "match": ok_m}
        if not ok_m:
            errors.append(f"Appendix A MERGED_16368 mismatch: actual={act_m} expected={APPENDIX_A_MERGED_16368_DIGEST}")

    # 5. v0.4.2 Appendix B: ALL 9 Group E arms + merged 576 SHA-256 + optional TokenX-v0.4.2-Reference-576.csv diff
    appendix_b: dict[str, Any] = {}
    ref_576_diff: dict[str, Any] = {"status": "UNAVAILABLE", "available": False}
    e_res = results.get("group_e_supplement")
    if include_v042_ab and e_res and e_res.get("ok"):
        proj_by_arm: dict[tuple[str, str], list[list[Any]]] = defaultdict(list)
        proj_by_key: dict[tuple[str, str, int], list[Any]] = {}
        all_e_rows: list[list[Any]] = []
        tot_w = tot_bu = tot_set = tot_3600 = tot_5400 = 0
        for env_name, env_shock, arm_specs in _IND_GROUP_E_ENVS:
            for arm_id, *_ in arm_specs:
                for sd in range(5001, 5065):
                    rk = f"{env_name}__{env_shock}__s{sd}__{arm_id}"
                    rr = e_res["runs_by_key"][rk]
                    tb = f"wb_{(sd % 8) + 1:02d}"
                    ts = f"ws_{(sd % 8) + 1:02d}"
                    trs = [t for t in e_res["trades_by_run"][rk] if t["status"] == "SETTLED"]
                    c36 = sum(1 for t in trs if int(t["entry_term_s"]) == 3600)
                    c54 = sum(1 for t in trs if int(t["entry_term_s"]) == 5400)
                    tot_w += int(rr["welfare_fen"])
                    tot_bu += int(rr["buyer_utility_sum_fen"])
                    tot_set += int(rr["settled_count"])
                    tot_3600 += c36
                    tot_5400 += c54
                    if arm_id == "MW_B4_1H_S4":
                        tail = [None, None, None, None, None, None, None]
                    else:
                        ag_s = next(a for a in e_res["agents_by_run"][rk] if a["agent_id"] == ts)
                        ag_b = next(a for a in e_res["agents_by_run"][rk] if a["agent_id"] == tb)
                        wb_le54 = sum(1 for t in trs if t["buyer_user_id"] == tb and int(t["entry_term_s"]) <= 5400)
                        tail = [
                            int(ag_s["net_utility_fen"]),
                            int(ag_s["completed_task_value_fen"]),
                            int(ag_s["cash_delta_fen"]),
                            int(ag_b["net_utility_fen"]),
                            int(ag_b["completed_task_value_fen"]),
                            int(ag_b["cash_delta_fen"]),
                            int(wb_le54),
                        ]
                    row16 = [
                        env_name,
                        arm_id,
                        int(sd),
                        str(rr["input_digest"]),
                        int(rr["welfare_fen"]),
                        int(rr["buyer_utility_sum_fen"]),
                        int(rr["settled_count"]),
                        int(c36),
                        int(c54),
                        *tail,
                    ]
                    proj_by_arm[(env_name, arm_id)].append(row16)
                    proj_by_key[(env_name, arm_id, int(sd))] = row16
                    all_e_rows.append(row16)

        for (env_name, arm_id), (exp_w, exp_set, exp_54, exp_dig) in sorted(APPENDIX_B_ARM_DIGESTS.items()):
            arows = proj_by_arm[(env_name, arm_id)]
            act_dig = _reference_digest(arows)
            act_w = sum(int(x[4]) for x in arows)
            act_set = sum(int(x[6]) for x in arows)
            act_36 = sum(int(x[7]) for x in arows)
            act_54 = sum(int(x[8]) for x in arows)
            ok_a = (len(arows) == 64 and act_w == exp_w and act_set == exp_set and act_36 == 0 and act_54 == exp_54 and act_dig == exp_dig)
            appendix_b[f"{env_name}__{arm_id}"] = {
                "rows": len(arows),
                "sum_welfare_fen": act_w,
                "sum_settled": act_set,
                "settled_3600": act_36,
                "settled_5400": act_54,
                "actual": act_dig,
                "expected": exp_dig,
                "match": ok_a,
            }
            if not ok_a:
                errors.append(
                    f"Appendix B [{env_name}/{arm_id}] mismatch: W={act_w}/{exp_w} set={act_set}/{exp_set} "
                    f"5400s={act_54}/{exp_54} dig={act_dig}/{exp_dig}"
                )
        act_e_all = _reference_digest(all_e_rows)
        ok_e_all = (
            len(all_e_rows) == 576
            and tot_w == 10278991
            and tot_bu == 2319790
            and tot_set == 4712
            and tot_3600 == 0
            and tot_5400 == 138
            and act_e_all == APPENDIX_B_MERGED_576_DIGEST
        )
        appendix_b["MERGED_576"] = {
            "rows": len(all_e_rows),
            "sum_welfare_fen": tot_w,
            "sum_buyer_utility_fen": tot_bu,
            "sum_settled": tot_set,
            "settled_3600": tot_3600,
            "settled_5400": tot_5400,
            "actual": act_e_all,
            "expected": APPENDIX_B_MERGED_576_DIGEST,
            "match": ok_e_all,
        }
        if not ok_e_all:
            errors.append(f"Appendix B MERGED_576 mismatch: actual={act_e_all} expected={APPENDIX_B_MERGED_576_DIGEST}")

        if ref_576_path:
            rp = Path(ref_576_path)
            if not rp.exists():
                msg = f"Explicitly requested --ref-576 CSV missing: {rp}"
                errors.append(msg)
                ref_576_diff = {"status": "FAILED", "available": False, "error": msg}
            else:
                file_sha = _sha256_file(rp)
                ref_rows = _read_csv(rp)
                cols16 = [
                    "env_name", "arm_id", "master_seed", "input_digest", "welfare_fen", "buyer_utility_sum_fen",
                    "settled_count", "settled_entry_3600_count", "settled_entry_5400_count",
                    "ws_net_utility_fen", "ws_completed_task_value_fen", "ws_cash_delta_fen",
                    "wb_net_utility_fen", "wb_completed_task_value_fen", "wb_cash_delta_fen",
                    "wb_settled_entry_le5400_count",
                ]
                ref_by_key: dict[tuple[str, str, int], list[Any]] = {}
                for rr in ref_rows:
                    k3 = (rr["env_name"], rr["arm_id"], int(rr["master_seed"]))
                    parsed = [
                        rr["env_name"],
                        rr["arm_id"],
                        int(rr["master_seed"]),
                        rr["input_digest"],
                        int(rr["welfare_fen"]),
                        int(rr["buyer_utility_sum_fen"]),
                        int(rr["settled_count"]),
                        int(rr["settled_entry_3600_count"]),
                        int(rr["settled_entry_5400_count"]),
                        *[None if rr[c] == "" else int(rr[c]) for c in cols16[9:]],
                    ]
                    ref_by_key[k3] = parsed
                missing_k = sorted(set(ref_by_key.keys()) - set(proj_by_key.keys()))
                extra_k = sorted(set(proj_by_key.keys()) - set(ref_by_key.keys()))
                mismatched_rows: list[dict[str, Any]] = []
                matched_cnt = 0
                for k3 in sorted(set(ref_by_key.keys()) & set(proj_by_key.keys())):
                    if ref_by_key[k3] == proj_by_key[k3]:
                        matched_cnt += 1
                    else:
                        for ci, coln in enumerate(cols16):
                            if ref_by_key[k3][ci] != proj_by_key[k3][ci]:
                                mismatched_rows.append({"key": list(k3), "field": coln, "ref": ref_by_key[k3][ci], "actual": proj_by_key[k3][ci]})
                                break
                ok_ref = (len(missing_k) == 0 and len(extra_k) == 0 and len(mismatched_rows) == 0 and matched_cnt == 576)
                if not ok_ref:
                    errors.append(
                        f"Reference-576 CSV diff failed: matched={matched_cnt} missing={len(missing_k)} "
                        f"extra={len(extra_k)} mismatched={len(mismatched_rows)} first={mismatched_rows[:3]}"
                    )
                ref_576_diff = {
                    "status": "PASSED" if ok_ref else "FAILED",
                    "available": True,
                    "path": str(rp),
                    "file_sha256": file_sha,
                    "expected_file_sha256": APPENDIX_B_REF_CSV_SHA256,
                    "file_sha256_match": (file_sha == APPENDIX_B_REF_CSV_SHA256),
                    "matched": matched_cnt,
                    "missing": len(missing_k),
                    "extra": len(extra_k),
                    "mismatched": len(mismatched_rows),
                    "diffs_sample": mismatched_rows[:10],
                }

    return {
        "ok": len(errors) == 0 and len(computed) >= 2,
        "legacy_7_digests": computed,
        "digests": computed,
        "appendix_a": appendix_a,
        "appendix_b": appendix_b,
        "reference_576_diff": ref_576_diff,
        "errors": errors,
    }


def _verify_suite_manifest_and_freeze(
    suite_root: Path,
    *,
    protocol_path: Path,
    protocol_cfg: dict[str, Any],
    batch_slots: list[str],
    expected_fp: str,
    strict_v042: bool,
) -> tuple[dict[str, Any], list[str]]:
    """Verify suite_manifest.json (v0.4.2-suite-1) and protocol_freeze_snapshot.json integrity."""
    errs: list[str] = []
    info: dict[str, Any] = {"suite_manifest_ok": False, "freeze_snapshot_ok": None}

    sm_path = suite_root / "suite_manifest.json"
    if not sm_path.exists():
        if strict_v042:
            errs.append(f"Missing required suite_manifest.json in {suite_root}")
        return info, errs
    try:
        sm = _strict_json_loads(sm_path.read_text(encoding="utf-8"))
    except Exception as exc:
        errs.append(f"Corrupt suite_manifest.json: {exc}")
        return info, errs

    if strict_v042:
        if sm.get("suite_schema_version") != SUITE_SCHEMA_VERSION:
            errs.append(f"suite_manifest.json schema mismatch: expected={SUITE_SCHEMA_VERSION!r} actual={sm.get('suite_schema_version')!r}")
        if sm.get("status") != "COMPLETED":
            errs.append(f"suite_manifest.json status must be COMPLETED, got {sm.get('status')!r}")
        if sm.get("protocol_version") != protocol_cfg.get("protocol_version"):
            errs.append(f"suite_manifest.json protocol_version mismatch: {sm.get('protocol_version')} != {protocol_cfg.get('protocol_version')}")
        if sm.get("code_fingerprint") != expected_fp:
            errs.append(f"suite_manifest.json code_fingerprint mismatch: {sm.get('code_fingerprint')} != {expected_fp}")
        if int(sm.get("total_planned_runs", -1)) != int(protocol_cfg["total_planned_runs"]):
            errs.append(f"suite_manifest.json total_planned_runs mismatch")
        if int(sm.get("completed_runs", -1)) != int(protocol_cfg["total_planned_runs"]):
            errs.append(f"suite_manifest.json completed_runs={sm.get('completed_runs')} != {protocol_cfg['total_planned_runs']}")
        bstates = sm.get("batch_states") or {}
        if set(bstates.keys()) != set(batch_slots):
            errs.append(f"suite_manifest.json batch_states keys mismatch: {sorted(bstates.keys())}")
        for sl in batch_slots:
            st = bstates.get(sl)
            if not isinstance(st, dict) or st.get("status") != "COMPLETED":
                errs.append(f"suite_manifest.json batch_states[{sl}] not COMPLETED: {st}")
                continue
            bdir = suite_root / sl
            for fn, hkey in (("manifest.json", "manifest_sha256"), ("runs.csv", "runs_csv_sha256"), ("summary.json", "summary_sha256")):
                if st.get(hkey) and (bdir / fn).exists():
                    actual_h = _sha256_file(bdir / fn)
                    if actual_h != st[hkey]:
                        errs.append(f"suite_manifest.json[{sl}].{hkey} mismatch vs disk {fn}: {actual_h[:12]} != {str(st[hkey])[:12]}")
        if isinstance(sm.get("plan"), dict) and sm.get("plan_digest"):
            recomp_pd = canonical_sha256(sm["plan"])
            if recomp_pd != sm["plan_digest"]:
                errs.append(f"suite_manifest.json plan_digest mismatch: recomp={recomp_pd[:12]} saved={str(sm['plan_digest'])[:12]}")
        info["suite_manifest_ok"] = (len(errs) == 0)

    # Check protocol_freeze_snapshot.json (either inside suite_root or sibling <name>-freeze-snapshot.json)
    fz_path = suite_root / "protocol_freeze_snapshot.json"
    if not fz_path.exists():
        alt_fz = suite_root.parent / f"{suite_root.name}-freeze-snapshot.json"
        if alt_fz.exists():
            fz_path = alt_fz
    if fz_path.exists():
        fz_errs_before = len(errs)
        try:
            fz = _strict_json_loads(fz_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errs.append(f"Corrupt protocol_freeze_snapshot.json: {exc}")
        else:
            if fz.get("protocol_version") != protocol_cfg.get("protocol_version"):
                errs.append(f"protocol_freeze_snapshot protocol_version mismatch")
            if fz.get("protocol_sha256") and _sha256_file(protocol_path) != fz["protocol_sha256"]:
                errs.append(f"protocol_freeze_snapshot protocol_sha256 mismatch vs {protocol_path.name}")
            if fz.get("code_fingerprint") != expected_fp:
                errs.append(f"protocol_freeze_snapshot code_fingerprint mismatch: {fz.get('code_fingerprint')} != {expected_fp}")
            if int(fz.get("total_planned_runs", -1)) != int(protocol_cfg["total_planned_runs"]):
                errs.append("protocol_freeze_snapshot total_planned_runs mismatch")
            if isinstance(fz.get("config_digests"), dict):
                cfg_root = Path(__file__).resolve().parents[1] / "src" / "tokenx" / "c2c" / "sim" / "configs"
                for cname, csha in fz["config_digests"].items():
                    cp = cfg_root / cname
                    if not cp.exists() or _sha256_file(cp) != csha:
                        errs.append(f"protocol_freeze_snapshot config_digests[{cname}] mismatch vs disk")
        info["freeze_snapshot_ok"] = (len(errs) == fz_errs_before)
        info["freeze_snapshot_path"] = str(fz_path)
    elif strict_v042:
        errs.append(f"Missing required protocol_freeze_snapshot.json in {suite_root}")
        info["freeze_snapshot_ok"] = False

    return info, errs


def _verify_v042_research_and_trajectories(
    analysis_dir: Path,
    *,
    results: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    """Independently verify research JSON, Group B 1,320 cross-batch CSV, Group E joint CSV, and 74 + 128 trajectories."""
    errs: list[str] = []
    out: dict[str, Any] = {"analysis_dir": str(analysis_dir)}

    req_files = (
        "v042_research_summary.json",
        "group_b_cross_batch_1320.csv",
        "group_c_primary_5shock_per_seed.csv",
        "group_e_joint_comparisons_per_seed.csv",
        "group_e_ref_576.csv",
        "v042_trajectories_74.json",
        "v042_d4_trajectories_128.json",
    )
    for fn in req_files:
        if not (analysis_dir / fn).exists():
            errs.append(f"Analysis artifact missing: {fn}")
    if errs:
        out["ok"] = False
        return out, errs

    try:
        rs = _strict_json_loads((analysis_dir / "v042_research_summary.json").read_text(encoding="utf-8"))
        t74 = _strict_json_loads((analysis_dir / "v042_trajectories_74.json").read_text(encoding="utf-8"))
        t128 = _strict_json_loads((analysis_dir / "v042_d4_trajectories_128.json").read_text(encoding="utf-8"))
    except Exception as exc:
        errs.append(f"Analysis JSON parse error: {exc}")
        out["ok"] = False
        return out, errs

    for req_k in ("group_a", "group_b", "group_c", "group_d", "group_e_joint", "appendix_a", "appendix_b", "trajectories_74_summary", "d4_trajectories_128_summary"):
        if req_k not in rs:
            errs.append(f"v042_research_summary.json missing top-level key: {req_k}")

    # 1. Verify Group B cross-batch 1,320 rows against raw dynamic_val + group_b_ablation!
    val_res = results.get("dynamic_val_3001_3120")
    b_res = results.get("group_b_ablation")
    if val_res and val_res.get("ok") and b_res and b_res.get("ok"):
        ind_b = _ind_compute_group_b_cross_batch(val_res, b_res)
        b_csv_rows = _read_csv(analysis_dir / "group_b_cross_batch_1320.csv")
        req_b_cols = {"comparison", "master_seed", "metric", "target_id", "value_fen", "source_a", "source_b"}
        if not b_csv_rows or not req_b_cols.issubset(set(b_csv_rows[0].keys())):
            errs.append(f"group_b_cross_batch_1320.csv missing required columns: {sorted(req_b_cols)}")
        else:
            if len(b_csv_rows) != 1320:
                errs.append(f"group_b_cross_batch_1320.csv row count {len(b_csv_rows)} != 1320")
            seen_b_pk: set[tuple[str, int]] = set()
            by_b_comp: dict[str, dict[int, int]] = defaultdict(dict)
            for row in b_csv_rows:
                pk = (row["comparison"], int(row["master_seed"]))
                if pk in seen_b_pk:
                    errs.append(f"Duplicate key in group_b_cross_batch_1320.csv: {pk}")
                    break
                seen_b_pk.add(pk)
                by_b_comp[row["comparison"]][int(row["master_seed"])] = int(row["value_fen"])
            # Cross-check EVERY seed of interaction B - P - F + T and all 11 comps!
            for sd in range(3001, 3121):
                tb = f"wb_{(sd % 8) + 1:02d}"
                u_b = int(next(a["net_utility_fen"] for a in val_res["agents_by_run"][f"BASE__s{sd}__SB_B4"] if a["agent_id"] == tb))
                u_t = int(next(a["net_utility_fen"] for a in val_res["agents_by_run"][f"BASE__s{sd}__SB_B4_STATIC"] if a["agent_id"] == tb))
                u_y = int(next(a["net_utility_fen"] for a in val_res["agents_by_run"][f"BASE__s{sd}__SB_B4_2H"] if a["agent_id"] == tb))
                u_p = int(next(a["net_utility_fen"] for a in b_res["agents_by_run"][f"BASE__s{sd}__SB_B4_PRIOR_ONLY"] if a["agent_id"] == tb))
                u_f = int(next(a["net_utility_fen"] for a in b_res["agents_by_run"][f"BASE__s{sd}__SB_B4_UNIFORM_START"] if a["agent_id"] == tb))
                u_h = int(next(a["net_utility_fen"] for a in b_res["agents_by_run"][f"BASE__s{sd}__SB_B4_HOLD_RATE"] if a["agent_id"] == tb))
                u_q = int(next(a["net_utility_fen"] for a in b_res["agents_by_run"][f"BASE__s{sd}__SB_B4_NO_WAIT"] if a["agent_id"] == tb))
                w_b = int(val_res["runs_by_key"][f"BASE__s{sd}__SB_B4"]["welfare_fen"])
                w_y = int(val_res["runs_by_key"][f"BASE__s{sd}__SB_B4_2H"]["welfare_fen"])
                w_m = int(val_res["runs_by_key"][f"BASE__s{sd}__MW_B4_S4"]["welfare_fen"])
                w_g2 = int(b_res["runs_by_key"][f"BASE__s{sd}__MW_B4_2H_S4"]["welfare_fen"])
                exp_row_vals = {
                    "U_P_minus_T": u_p - u_t,
                    "U_B_minus_P": u_b - u_p,
                    "U_F_minus_T": u_f - u_t,
                    "U_B_minus_F": u_b - u_f,
                    "U_B_minus_P_minus_F_plus_T": u_b - u_p - u_f + u_t,
                    "U_H_minus_P": u_h - u_p,
                    "U_B_minus_H": u_b - u_h,
                    "U_B_minus_Q": u_b - u_q,
                    "U_B_minus_Y": u_b - u_y,
                    "W_B_minus_Y": w_b - w_y,
                    "W_M_minus_G2": w_m - w_g2,
                }
                for ck, cv in exp_row_vals.items():
                    if by_b_comp.get(ck, {}).get(sd) != cv:
                        errs.append(f"group_b_cross_batch_1320.csv[{ck}/s{sd}] mismatch: expected={cv} actual={by_b_comp.get(ck, {}).get(sd)}")
                        break
        # Check research JSON group_b interaction matches independently recomputed value
        gb_inter = ((rs.get("group_b") or {}).get("cross_batch_11") or {}).get("U_B_minus_P_minus_F_plus_T") or {}
        if gb_inter.get("mean") != ind_b["U_B_minus_P_minus_F_plus_T"]["mean"]:
            errs.append(f"v042_research_summary group_b interaction mismatch: ind={ind_b['U_B_minus_P_minus_F_plus_T']['mean']} json={gb_inter.get('mean')}")

    # 2. Verify Group E x D Q1, Q2, Q3 joint statistics & per-seed CSV (catches forged E grid or D4 triple diff!)
    d_res = results.get("group_d_shift")
    e_res = results.get("group_e_supplement")
    if d_res and d_res.get("ok") and e_res and e_res.get("ok"):
        ind_e = _ind_compute_group_e_joint(d_res, e_res)
        ge_json = rs.get("group_e_joint") or {}
        # Q1 checks
        q1_j = ge_json.get("q1_seller_grid_effect") or {}
        for kq, st_exp in (
            ("D3_MW_S2", ind_e["q1"]["D3_MW_S2"]),
            ("D3_MW_S3", ind_e["q1"]["D3_MW_S3"]),
            ("D3_MW_S4", ind_e["q1"]["D3_MW_S4"]),
            ("D3_MW_S4_minus_S3", ind_e["q1"]["D3_MW_S4_minus_S3"]),
            ("D3_SB_S4", ind_e["q1"]["D3_SB_S4"]),
        ):
            got = q1_j.get(kq) or {}
            if got.get("mean") != st_exp["mean"] or got.get("ci95") != [st_exp["ci95_low"], st_exp["ci95_high"]]:
                errs.append(f"v042_research_summary group_e_joint.q1.{kq} mismatch: ind={st_exp['mean']}/{[st_exp['ci95_low'], st_exp['ci95_high']]} json={got.get('mean')}/{got.get('ci95')}")
        # Q2 checks
        q2_j = ge_json.get("q2_grid_step_2h_1h_05h") or {}
        for env_q in ("D0_BASE", "D3_ULTRASHORT"):
            for k2 in ("G1_minus_G2", "M_minus_G1", "M_minus_G2"):
                st_exp = ind_e["q2"][env_q][k2]
                got = (q2_j.get(env_q) or {}).get(k2) or {}
                if got.get("mean") != st_exp["mean"] or got.get("ci95") != [st_exp["ci95_low"], st_exp["ci95_high"]]:
                    errs.append(f"v042_research_summary group_e_joint.q2.{env_q}.{k2} mismatch: ind={st_exp['mean']} json={got.get('mean')}")
        # Q3 D4 triple diff checks (U = self_use + cash!)
        q3_j = ge_json.get("q3_d4_delay_rework_triple_diff") or {}
        for mk in ("net_utility", "self_use_task_value", "cash_delta"):
            st_exp = ind_e["q3"][mk]["triple_diff"]
            got = (q3_j.get(mk) or {}).get("triple_diff") or {}
            if got.get("mean") != st_exp["mean"] or got.get("ci95") != [st_exp["ci95_low"], st_exp["ci95_high"]] or got.get("wtl") != [st_exp["wins"], st_exp["ties"], st_exp["losses"]]:
                errs.append(f"v042_research_summary group_e_joint.q3.{mk}.triple_diff mismatch: ind={st_exp} json={got}")
        # Check per-seed CSV for exact Q3 triple diff identity
        ge_csv = _read_csv(analysis_dir / "group_e_joint_comparisons_per_seed.csv")
        req_e_cols = {"comparison", "master_seed", "value_fen"}
        if not ge_csv or not req_e_cols.issubset(set(ge_csv[0].keys())):
            errs.append("group_e_joint_comparisons_per_seed.csv missing required columns")
        else:
            e_csv_map = {(r["comparison"], int(r["master_seed"])): int(r["value_fen"]) for r in ge_csv}
            for idx, sd in enumerate(range(5001, 5065)):
                tu = e_csv_map.get(("E_Q3_TRIPLE_U", sd))
                ts = e_csv_map.get(("E_Q3_TRIPLE_SELF", sd))
                tc = e_csv_map.get(("E_Q3_TRIPLE_CASH", sd))
                if tu != ind_e["q3"]["net_utility"]["triple_diff_vals"][idx] or ts != ind_e["q3"]["self_use_task_value"]["triple_diff_vals"][idx] or tc != ind_e["q3"]["cash_delta"]["triple_diff_vals"][idx]:
                    errs.append(f"group_e_joint_comparisons_per_seed.csv Q3 triple diff mismatch on seed={sd}")
                    break
                if tu is not None and ts is not None and tc is not None and tu != ts + tc:
                    errs.append(f"group_e_joint_comparisons_per_seed.csv Q3 identity U != self + cash on seed={sd}")
                    break

    # 3. Verify ALL 74 trajectories (exact count, keys, input/W/U/result_digest, monotonic timestamps, ordered quote tiers!)
    trajs_74 = t74.get("trajectories") if isinstance(t74, dict) else None
    if not isinstance(trajs_74, list) or len(trajs_74) != 74:
        errs.append(f"v042_trajectories_74.json expected 74 trajectories, got {len(trajs_74) if isinstance(trajs_74, list) else type(trajs_74).__name__}")
    else:
        exp_74_keys: set[tuple[str, str]] = set()
        for sd in range(1001, 1031):
            exp_74_keys.add(("dynamic_full_1001_1030", f"BASE__s{sd}__SB_B4"))
            exp_74_keys.add(("dynamic_full_1001_1030", f"DEADLINE_RUSH__s{sd}__SB_B4"))
        for sd in (3005, 3039, 3093, 3108):
            exp_74_keys.add(("dynamic_val_3001_3120", f"BASE__s{sd}__SB_B4"))
            exp_74_keys.add(("dynamic_val_3001_3120", f"BASE__s{sd}__SB_B4_2H"))
        for sd in (3028, 3029, 3111):
            exp_74_keys.add(("dynamic_val_3001_3120", f"BASE__s{sd}__SB_B4"))
            exp_74_keys.add(("dynamic_val_3001_3120", f"BASE__s{sd}__REF_B2_S2"))
        seen_74: set[tuple[str, str]] = set()
        for trj in trajs_74:
            tk = (str(trj.get("source_slot")), str(trj.get("run_key")))
            if tk in seen_74:
                errs.append(f"Duplicate trajectory in v042_trajectories_74.json: {tk}")
                continue
            seen_74.add(tk)
            src_r = results.get(tk[0])
            if src_r and src_r.get("ok"):
                rf = src_r["runs_by_key"].get(tk[1])
                if rf is None:
                    errs.append(f"Trajectory {tk} not found in formal batch {tk[0]}")
                else:
                    if trj.get("input_digest") != rf["input_digest"]:
                        errs.append(f"Trajectory {tk} input_digest mismatch vs formal run")
                    if int(trj.get("welfare_fen", -1e18)) != int(rf["welfare_fen"]):
                        errs.append(f"Trajectory {tk} welfare_fen mismatch vs formal run")
                    if trj.get("result_digest") != rf["result_digest"]:
                        errs.append(f"Trajectory {tk} result_digest mismatch vs formal run")
                    tb = str(trj.get("target_agent_id"))
                    ag_f = next((a for a in src_r["agents_by_run"][tk[1]] if a["agent_id"] == tb), None)
                    if ag_f is None or int(trj.get("target_utility_fen", -1e18)) != int(ag_f["net_utility_fen"]):
                        errs.append(f"Trajectory {tk} target_utility_fen mismatch vs formal run")
            # Check monotonic action timestamps AND strictly ordered quote tiers!
            q_series = trj.get("quote_series")
            if not isinstance(q_series, list):
                errs.append(f"Trajectory {tk} missing quote_series list")
                continue
            prev_t = -1
            mono_err_logged = False
            tier_err_logged = False
            for q_ev in q_series:
                cur_t = int(q_ev.get("sim_time_s", -1))
                if not mono_err_logged and cur_t < prev_t:
                    errs.append(f"Trajectory {tk} non-monotonic action order: {cur_t} < {prev_t}")
                    mono_err_logged = True
                prev_t = cur_t
                tiers = q_ev.get("tiers")
                if not tier_err_logged and isinstance(tiers, list) and len(tiers) >= 2:
                    mins = [int(ti["min_remaining_s"]) for ti in tiers]
                    if not (all(mins[i] < mins[i + 1] for i in range(len(mins) - 1)) or all(mins[i] > mins[i + 1] for i in range(len(mins) - 1))):
                        errs.append(f"Trajectory {tk} swapped/unsorted quote tiers at t={cur_t}: min_remaining_s={mins}")
                        tier_err_logged = True
                        continue
                    sorted_by_min = sorted(tiers, key=lambda ti: int(ti["min_remaining_s"]))
                    lims = [int(ti["limit_fen"] if "limit_fen" in ti else ti["max_limit_fen"]) for ti in sorted_by_min]
                    if any(lims[i] > lims[i + 1] for i in range(len(lims) - 1)):
                        errs.append(f"Trajectory {tk} non-monotonic quote tier prices at t={cur_t}: {sorted_by_min}")
                        tier_err_logged = True
                        continue
                    expected_dir = str(trj.get("tier_order_direction", "ASC"))
                    if expected_dir == "ASC" and not all(mins[i] < mins[i + 1] for i in range(len(mins) - 1)):
                        errs.append(f"Trajectory {tk} quote tier direction swapped at t={cur_t}: expected ASC got {mins}")
                        tier_err_logged = True
                        continue
                    if expected_dir == "DESC" and not all(mins[i] > mins[i + 1] for i in range(len(mins) - 1)):
                        errs.append(f"Trajectory {tk} quote tier direction swapped at t={cur_t}: expected DESC got {mins}")
                        tier_err_logged = True
                        continue
        if seen_74 != exp_74_keys:
            errs.append(f"v042_trajectories_74.json key set mismatch: missing={sorted(exp_74_keys - seen_74)[:5]} extra={sorted(seen_74 - exp_74_keys)[:5]}")

    # 4. Verify ALL 128 D4 trajectories (64 D4_SELLER_RETURN + 64 D4_DELAY_SELLER_RETURN MW_B4_S4)!
    trajs_128 = t128.get("trajectories") if isinstance(t128, dict) else None
    if not isinstance(trajs_128, list) or len(trajs_128) != 128:
        errs.append(f"v042_d4_trajectories_128.json expected 128 trajectories, got {len(trajs_128) if isinstance(trajs_128, list) else type(trajs_128).__name__}")
    else:
        exp_128_keys = {
            f"{env}__SELLER_RETURN__s{sd}__MW_B4_S4"
            for env in ("D4_SELLER_RETURN", "D4_DELAY_SELLER_RETURN")
            for sd in range(5001, 5065)
        }
        seen_128: set[str] = set()
        for trj in trajs_128:
            rk = str(trj.get("run_key"))
            if rk in seen_128:
                errs.append(f"Duplicate key in v042_d4_trajectories_128.json: {rk}")
                continue
            seen_128.add(rk)
            if d_res and d_res.get("ok"):
                rf = d_res["runs_by_key"].get(rk)
                if rf is None:
                    errs.append(f"D4 trajectory {rk} missing from group_d_shift")
                else:
                    if trj.get("input_digest") != rf["input_digest"] or int(trj.get("welfare_fen", -1e18)) != int(rf["welfare_fen"]) or trj.get("result_digest") != rf["result_digest"]:
                        errs.append(f"D4 trajectory {rk} mismatch vs formal group_d_shift run")
            for ag_tr in trj.get("affected_sellers", []):
                evs = ag_tr.get("window_events") or []
                prev_et = -1
                seen_cancel = False
                recomp_seq_relist = False
                for ev in evs:
                    et = int(ev.get("sim_time_s", -1))
                    if et < prev_et:
                        errs.append(f"D4 trajectory {rk}/{ag_tr.get('agent_id')} non-monotonic window_events: {et} < {prev_et}")
                        break
                    prev_et = et
                    if ev.get("action") == "CANCEL_SELL" and ev.get("ok"):
                        seen_cancel = True
                    elif seen_cancel and ev.get("action") == "PLACE_SELL" and ev.get("ok"):
                        recomp_seq_relist = True
                if bool(ag_tr.get("sequential_relisted_in_window")) != recomp_seq_relist:
                    errs.append(f"D4 trajectory {rk}/{ag_tr.get('agent_id')} sequential_relisted_in_window mismatch vs window_events")
        if seen_128 != exp_128_keys:
            errs.append(f"v042_d4_trajectories_128.json key set mismatch: missing={len(exp_128_keys - seen_128)} extra={len(seen_128 - exp_128_keys)}")

    out["ok"] = (len(errs) == 0)
    out["trajectories_74_count"] = len(trajs_74) if isinstance(trajs_74, list) else 0
    out["trajectories_128_count"] = len(trajs_128) if isinstance(trajs_128, list) else 0
    out["errors"] = errs
    return out, errs


def _run_suite_verification(args: argparse.Namespace, *, suite_version: str) -> int:
    is_v042_suite = (suite_version == "0.4.2")
    is_v041_suite = (suite_version == "0.4.1")
    suite_root = Path(
        args.v042_suite_root if is_v042_suite else (args.v041_suite_root if is_v041_suite else args.v04_suite_root)
    )
    proto_fname = (
        "experiment_protocol_v042.json"
        if is_v042_suite
        else ("experiment_protocol_v041.json" if is_v041_suite else "experiment_protocol_v04.json")
    )
    default_proto = Path(__file__).resolve().parents[1] / "src" / "tokenx" / "c2c" / "sim" / "configs" / proto_fname
    proto_path = Path(args.strict_protocol) if args.strict_protocol else default_proto
    protocol_cfg = _strict_json_loads(proto_path.read_text(encoding="utf-8"))
    expected_fp = args.allow_historical_fingerprint or compute_code_fingerprint()
    expected_ver = None if args.allow_historical_fingerprint else str(protocol_cfg.get("engine_version", ENGINE_VERSION))

    batch_slots = [
        "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
        "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
    ]
    if is_v041_suite or is_v042_suite:
        batch_slots.extend(["group_b_ablation", "group_c_oos", "group_d_shift"])
    if is_v042_suite:
        batch_slots.append("group_e_supplement")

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

    manifest_info, mf_errors = _verify_suite_manifest_and_freeze(
        suite_root,
        protocol_path=proto_path,
        protocol_cfg=protocol_cfg,
        batch_slots=batch_slots,
        expected_fp=expected_fp,
        strict_v042=bool(is_v042_suite and args.strict_protocol),
    )
    protocol_errors.extend(mf_errors)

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
        *( [("group_c_oos", 4001, 4121, 15)] if (is_v041_suite or is_v042_suite) else [] ),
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
    if (is_v041_suite or is_v042_suite) and results["group_b_ablation"]["ok"] and results["dynamic_val_3001_3120"]["ok"]:
        b_res = results["group_b_ablation"]
        v_res = results["dynamic_val_3001_3120"]
        for sd in range(3001, 3121):
            ref_dig = v_res["runs_by_key"][f"BASE__s{sd}__REF_B2_S2"]["input_digest"]
            for arm_b in ("SB_B4_PRIOR_ONLY", "SB_B4_UNIFORM_START", "SB_B4_HOLD_RATE", "SB_B4_NO_WAIT", "MW_B4_2H_S4"):
                got_dig = b_res["runs_by_key"][f"BASE__s{sd}__{arm_b}"]["input_digest"]
                if got_dig != ref_dig:
                    cross_errors.append(f"Group B vs Group A input_digest mismatch on seed={sd} arm={arm_b}")

    # Group D cross-env checks: D2 N == D0 N economically on all 64 seeds; D3 exact 130 1h + 129 1.5h lots, 0 3h lots!
    if (is_v041_suite or is_v042_suite) and results["group_d_shift"]["ok"]:
        d_res = results["group_d_shift"]
        d3_term_cnts: Counter[int] = Counter()
        for sd in range(5001, 5065):
            r_d0_n = d_res["runs_by_key"][f"D0_BASE__BASE__s{sd}__MW_B0_S0"]
            for env_d2 in ("D2_SUPPLY_HALF", "D2_DEMAND_HALF"):
                r_d2_n = d_res["runs_by_key"][f"{env_d2}__BASE__s{sd}__MW_B0_S0"]
                for col in ("welfare_fen", "buyer_utility_sum_fen", "seller_utility_sum_fen", "tasks_completed", "weekly_expired_bp", "fixed_expired_pts"):
                    if str(r_d2_n[col]) != str(r_d0_n[col]):
                        cross_errors.append(f"Group D {env_d2} N != D0 N on seed={sd}.{col}: {r_d2_n[col]} != {r_d0_n[col]}")
            for lr in d_res["lots_by_run"][f"D3_ULTRASHORT__BASE__s{sd}__MW_B0_S0"]:
                d3_term_cnts[int(lr["entry_term_s"])] += 1
        if d3_term_cnts[3600] != 130 or d3_term_cnts[5400] != 129 or d3_term_cnts[10800] != 0:
            cross_errors.append(f"Group D D3_ULTRASHORT entry_term_s counts invalid (expected 3600:130, 5400:129, 10800:0): {dict(d3_term_cnts)}")

    # Group E vs Group D cross-env input_digest equality & zero run_key overlap!
    if is_v042_suite and results["group_e_supplement"]["ok"] and results["group_d_shift"]["ok"]:
        d_res = results["group_d_shift"]
        e_res = results["group_e_supplement"]
        overlap_de = sorted(set(d_res["runs_by_key"].keys()) & set(e_res["runs_by_key"].keys()))
        if overlap_de:
            cross_errors.append(f"Group D and Group E have overlapping run_keys (forbidden): {overlap_de[:5]}")
        for sd in range(5001, 5065):
            d0_ref = d_res["runs_by_key"][f"D0_BASE__BASE__s{sd}__REF_B2_S2"]["input_digest"]
            d3_ref = d_res["runs_by_key"][f"D3_ULTRASHORT__BASE__s{sd}__REF_B2_S2"]["input_digest"]
            for arm_d0 in ("SS_S4", "MW_B4_1H_S4"):
                if e_res["runs_by_key"][f"D0_BASE__BASE__s{sd}__{arm_d0}"]["input_digest"] != d0_ref:
                    cross_errors.append(f"Group E D0_BASE/{arm_d0} s{sd} input_digest != Group D D0_BASE R")
            for arm_d3 in ("MW_B4_S2", "MW_B4_2H_S2", "MW_B4_S3", "MW_B4_2H_S3", "SB_B4_S4", "SB_B4_2H_S4", "MW_B4_1H_S4"):
                if e_res["runs_by_key"][f"D3_ULTRASHORT__BASE__s{sd}__{arm_d3}"]["input_digest"] != d3_ref:
                    cross_errors.append(f"Group E D3_ULTRASHORT/{arm_d3} s{sd} input_digest != Group D D3_ULTRASHORT R")

    historical_diffs, hist_errors = _check_historical_diffs(
        f_res=f_res,
        suite_results=results,
        v031_full=args.v031_full,
        v032_full=args.v032_full,
        v040_suite=args.v040_suite,
        v041_suite=args.v041_suite,
    )

    appendix_res: dict[str, Any]
    if args.check_appendix_digests:
        appendix_res = _compute_appendix_digests(results, include_v042_ab=is_v042_suite, ref_576_path=args.ref_576)
    else:
        appendix_res = {"status": "SKIPPED", "ok": None, "errors": []}

    # Research JSON + cross-batch CSV + 74/128 trajectories verification (v0.4.2)
    analysis_res: dict[str, Any] | None = None
    analysis_errors: list[str] = []
    target_analysis_dir = Path(args.check_analysis) if args.check_analysis else (suite_root / "analysis" if is_v042_suite and (suite_root / "analysis").exists() else None)
    if target_analysis_dir is not None:
        analysis_res, analysis_errors = _verify_v042_research_and_trajectories(target_analysis_dir, results=results)
    elif is_v042_suite and args.strict_doc:
        analysis_errors.append(f"v0.4.2 strict verification requires analysis directory at {suite_root / 'analysis'} (or --check-analysis)")
        analysis_res = {"ok": False, "errors": list(analysis_errors)}

    if args.skip_invariances:
        invariance_res: dict[str, Any] = {"status": "SKIPPED", "ok": None, "skipped": True, "errors": []}
        inv_ok = True
    else:
        raw_inv = _verify_invariances()
        invariance_res = {"status": "PASSED" if raw_inv["ok"] else "FAILED", "skipped": False, **raw_inv}
        inv_ok = bool(raw_inv["ok"])

    # NEVER bypass --check-doc / --strict-doc in suite branch!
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
                require_group_e=is_v042_suite,
            )

    all_ok = (
        len(protocol_errors) == 0
        and len(cross_errors) == 0
        and len(hist_errors) == 0
        and len(analysis_errors) == 0
        and all(r["ok"] for r in results.values())
        and inv_ok
        and (appendix_res["ok"] if args.check_appendix_digests else True)
        and (doc_res["ok"] if doc_res is not None else True)
    )
    strip_keys = ("runs_by_key", "agents_by_run", "lots_by_run", "trades_by_run", "md_by_run", "summary")
    report = {
        "ok": all_ok,
        "suite_mode": (
            "v0.4.2-5group-12batch"
            if is_v042_suite
            else ("v0.4.1-4group-11batch" if is_v041_suite else "v0.4.0-8batch")
        ),
        "verification_scope": "PARTIAL_SKIPPED_INVARIANCES" if args.skip_invariances else "FULL",
        "suite_root": str(suite_root),
        "protocol_version": protocol_cfg["protocol_version"],
        "expected_code_fingerprint": expected_fp,
        "analysis_script_checksums": compute_analysis_script_checksums(),
        "manifest_and_freeze": manifest_info,
        "total_runs_verified": total_runs_verified,
        "total_planned_runs": int(protocol_cfg["total_planned_runs"]),
        "protocol_errors": protocol_errors,
        "cross_errors": cross_errors,
        "historical_diff_errors": hist_errors,
        "analysis_errors": analysis_errors,
        "b1_4h_paired_check": b1_4h_paired_check,
        "rotation_balance": rotation_checks,
        "historical_diffs": historical_diffs,
        "appendix_reconciliation": appendix_res,
        "analysis_and_trajectories": analysis_res,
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
    ana_tag = f" | analysis={analysis_res['ok']}" if analysis_res is not None else ""
    print(
        f"[verify_backtests v{suite_version} suite] ok={all_ok} | "
        f"total={total_runs_verified}/{protocol_cfg['total_planned_runs']} | {summary_line} | inv={invariance_res['status']}{app_tag}{ana_tag}{doc_tag}"
    )
    if not all_ok:
        err_dump = {
            "protocol_errors": protocol_errors,
            "cross_errors": cross_errors,
            "historical_diff_errors": hist_errors,
            "analysis_errors": analysis_errors[:15],
            "appendix_errors": appendix_res.get("errors", [])[:15],
            "doc_errors": doc_res.get("errors", [])[:15] if doc_res else [],
            "batch_errors": {s: results[s].get("errors", [])[:10] for s in batch_slots if not results[s]["ok"]},
            "inv_errors": invariance_res.get("errors", []),
        }
        print(json.dumps(err_dump, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent strict verifier for TokenX v0.4.2 / v0.4.1 / v0.4.0 backtest suites")
    parser.add_argument("--v042-suite-root", default="", help="Path to root directory containing all 12 formal v0.4.2 batches (A/B/C/D/E)")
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
    parser.add_argument("--v041-suite", default="", help="Optional read-only path to v0.4.1 11-batch suite for A-D 16,368-run regression diff")
    parser.add_argument("--ref-576", default="", help="Optional read-only path to TokenX-v0.4.2-Reference-576.csv for 576-row Group E diff")
    parser.add_argument("--check-analysis", default="", help="Optional path to analysis directory (v042_research_summary.json, CSVs, 74+128 trajectories)")
    parser.add_argument("--check-appendix-digests", action="store_true", help="Reconcile generated CSVs against Appendix A/B & legacy SHA-256 reference digests")
    parser.add_argument("--check-doc", default="", help="Optional markdown report path (e.g. docs/BACKTEST_ZH.md or docs/V0.4.2_RESULTS_ZH.md)")
    parser.add_argument("--strict-doc", action="store_true", help="Enforce all required structured doc tables/metrics")
    parser.add_argument("--out", default="", help="Optional path to save JSON verification report")
    parser.add_argument("--skip-invariances", action="store_true", help="Skip slow invariance sub-runs (reported explicitly as SKIPPED)")
    args = parser.parse_args()

    if args.v042_suite_root:
        return _run_suite_verification(args, suite_version="0.4.2")
    if args.v041_suite_root:
        return _run_suite_verification(args, suite_version="0.4.1")
    if args.v04_suite_root:
        return _run_suite_verification(args, suite_version="0.4.0")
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
        parser.error("Must provide --v042-suite-root, --v041-suite-root, --v04-suite-root, --single-batch, OR all three of --quick, --primary, --full")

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
