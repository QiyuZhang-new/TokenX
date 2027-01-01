"""Starlette HTTP API endpoints (/api/c2c/sim/*) for non-blocking replay, exact checkpoint recovery, and backtests."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from tokenx.c2c.clock import format_beijing_display
from tokenx.c2c.errors import ConflictError, NotFoundError, ValidationError
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import (
    ALL_SHOCKS,
    _strict_json_loads,
    build_experiment_jobs,
    run_backtest_batch,
    validate_batch_resume_readonly,
)
from tokenx.c2c.sim.rng import (
    ENGINE_VERSION,
    atomic_write_text,
    canonical_sha256,
    compute_code_fingerprint,
    get_git_status_info,
)
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import BUYER_STRATEGIES, SELLER_STRATEGIES, build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint

CHECKPOINT_VERSION = "v0.4.2-ckpt-1"
EXPERIMENT_REGISTRY_VERSION = "v0.4.2-expjob-1"
IDEM_RECEIPT_RETENTION_LIMIT = 256
VALID_BUYERS = tuple(BUYER_STRATEGIES)
VALID_SELLERS = tuple(SELLER_STRATEGIES)
VALID_EXPERIMENT_MODES = (
    "quick",
    "primary",
    "full",
    "legacy_b1_4h",
    "legacy_base_2001_2120",
    "dynamic_quick",
    "dynamic_full",
    "dynamic_val",
    "group_b_ablation",
    "group_c_oos",
    "group_d_shift",
    "group_e_supplement",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_batch_id(batch_id: str) -> str:
    bid = str(batch_id).strip()
    if not bid or bid.startswith(".") or "/" in bid or "\\" in bid or ".." in bid:
        raise ValidationError("INVALID_BATCH_ID", f"非法的 batch_id：{batch_id!r}")
    return bid


def _compute_checkpoint_integrity_digest(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 over all checkpoint fields (excluding checkpoint_integrity_digest)."""
    cleaned = {k: v for k, v in payload.items() if k != "checkpoint_integrity_digest"}
    return canonical_sha256(cleaned)


def _sha256_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _serialize_jsonl(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


def _parse_jsonl_strict(raw_text: str, filename: str) -> list[dict[str, Any]]:
    """Parse JSONL strictly: rejects truncated/malformed JSON lines and duplicate JSON keys."""
    if not raw_text:
        return []
    out: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            raise ConflictError("CORRUPT_CHECKPOINT", f"快照文件 {filename} 第 {line_no} 行为空行或截断")
        try:
            obj = _strict_json_loads(line)
        except Exception as exc:
            raise ConflictError("CORRUPT_CHECKPOINT", f"快照文件 {filename} 第 {line_no} 行 JSON 损坏：{exc}") from exc
        if not isinstance(obj, dict):
            raise ConflictError("CORRUPT_CHECKPOINT", f"快照文件 {filename} 第 {line_no} 行不是 JSON 对象")
        out.append(obj)
    return out


@dataclass
class ManagedRun:
    run_id: str
    run_dir: Path
    # Single active mutator lock (held by worker loop or synchronous step/advance; NEVER by GET!)
    write_lock: threading.Lock = field(default_factory=threading.Lock)
    # Microsecond read/publish lock protecting immutable snapshot views only
    state_lock: threading.Lock = field(default_factory=threading.Lock)
    pause_event: threading.Event = field(default_factory=threading.Event)
    stopped_event: threading.Event = field(default_factory=threading.Event)
    engine: SimulationEngine | None = None
    worker_thread: threading.Thread | None = None

    # Snapshot-published immutable views (read/written ONLY under state_lock)
    status: str = "PAUSED"  # PAUSED | RUNNING | COMPLETED | FAILED | LEGACY_READONLY
    error_message: str = ""
    generation: int = 0
    meta: dict[str, Any] = field(default_factory=dict)
    live_book: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] | None = None
    snapshot_is_live_interim: bool = False
    has_v031_checkpoint: bool = True
    events_snapshot: list[dict[str, Any]] = field(default_factory=list)
    decisions_snapshot: list[dict[str, Any]] = field(default_factory=list)
    tasks_snapshot: list[dict[str, Any]] = field(default_factory=list)
    receipts_snapshot: list[dict[str, Any]] = field(default_factory=list)
    # Retained committed idempotency receipts persisted atomically inside current generation
    idem_receipts_snapshot: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.stopped_event.set()


@dataclass
class _InFlightIdem:
    request_hash: str
    done_event: threading.Event = field(default_factory=threading.Event)
    response: dict[str, Any] | None = None
    error: BaseException | None = None


@dataclass
class ManagedExperiment:
    batch_id: str
    batch_dir: Path
    scope_key: str | None = None
    idempotency_key: str | None = None
    request_hash: str = ""
    plan_digest: str = ""
    total_jobs_planned: int = 0
    accepted: bool = True
    status: str = "ACCEPTED"  # ACCEPTED | DISPATCH_FAILED | RUNNING | INTERRUPTED | COMPLETED | FAILED
    attempt_no: int = 0
    worker_token: str = ""
    error_code: str = ""
    error_message: str = ""
    created_at_utc: str = ""
    updated_at_utc: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)
    worker_thread: threading.Thread | None = None


class SimManager:
    """Thread-safe controller (single-process multi-threaded model) for isolated simulation runs and background paired backtests."""

    PROCESS_MODEL = "single_process_multithreaded"

    def __init__(self, sim_runs_dir: str | Path, backtests_dir: str | Path) -> None:
        self.sim_runs_dir = Path(sim_runs_dir)
        self.backtests_dir = Path(backtests_dir)
        self.sim_runs_dir.mkdir(parents=True, exist_ok=True)
        self.backtests_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._runs: dict[str, ManagedRun] = {}
        self._run_load_locks: dict[str, threading.Lock] = {}
        self._experiments: dict[str, ManagedExperiment] = {}
        self._exp_jobs_by_scope: dict[str, str] = {}
        self._exp_inflight: dict[str, _InFlightIdem] = {}
        self._legacy_exp_idem: dict[str, dict[str, Any]] = {}
        self._step_hook: Callable[[str, int], None] | None = None
        self._persist_hook: Callable[[str, str, int], None] | None = None
        self._export_hook: Callable[[str, int], None] | None = None
        self._idem_hook: Callable[[str, str], None] | None = None
        self._exp_hook: Callable[[str, str, int, str], None] | None = None
        self._inflight_idem: dict[str, _InFlightIdem] = {}
        self._idem_receipts_dir = self.sim_runs_dir / ".idem_receipts"
        self._idem_receipts_dir.mkdir(parents=True, exist_ok=True)
        self._exp_jobs_dir = self.backtests_dir / ".experiment_jobs"
        self._exp_jobs_dir.mkdir(parents=True, exist_ok=True)
        self._idem_path = self.sim_runs_dir / "_idempotency.json"
        self._idem_cache: dict[str, dict[str, Any]] = self._load_and_rebuild_idem()
        self._load_and_reconcile_experiment_jobs()

    def set_step_hook(self, hook: Callable[[str, int], None] | None) -> None:
        """Register an optional deterministic test hook invoked on each background worker step."""
        with self._lock:
            self._step_hook = hook

    def set_persist_hook(self, hook: Callable[[str, str, int], None] | None) -> None:
        """Register an optional deterministic fault-injection hook: hook(stage, run_id, next_generation)."""
        with self._lock:
            self._persist_hook = hook

    def set_export_hook(self, hook: Callable[[str, int], None] | None) -> None:
        """Register an optional deterministic test hook invoked inside export_run_bundle after atomic capture."""
        with self._lock:
            self._export_hook = hook

    def set_idem_hook(self, hook: Callable[[str, str], None] | None) -> None:
        """Register an optional deterministic barrier/fault hook for idempotency transitions: hook(stage, scope_key)."""
        with self._lock:
            self._idem_hook = hook

    def set_experiment_hook(self, hook: Callable[[str, str, int, str], None] | None) -> None:
        """Register an optional deterministic barrier/fault hook for background experiments: hook(stage, batch_id, attempt_no, worker_token)."""
        with self._lock:
            self._exp_hook = hook

    def close_all(self) -> None:
        """Stop background workers cleanly and close all open SQLite engine handles."""
        with self._lock:
            runs = list(self._runs.values())
            exps = list(self._experiments.values())
        for mrun in runs:
            mrun.pause_event.set()
            if mrun.worker_thread is not None and mrun.worker_thread.is_alive():
                mrun.worker_thread.join(timeout=5.0)
            with mrun.write_lock:
                if mrun.engine is not None:
                    mrun.engine.close()
                    mrun.engine = None
        for mex in exps:
            th = mex.worker_thread
            if th is not None and th.is_alive():
                th.join(timeout=10.0)

    def _idem_scope_key(self, op: str, key: str, scope_id: str | None = None) -> str:
        return f"{op}::{scope_id or '*'}::{key}"

    def _durable_idem_file(self, scope_key: str) -> Path:
        return self._idem_receipts_dir / f"{_sha256_text(scope_key)}.json"

    def _load_and_rebuild_idem(self) -> dict[str, dict[str, Any]]:
        """Rebuild idempotency index from durable per-run generation commits + durable create_run receipts.

        _idempotency.json is treated strictly as a best-effort secondary cache, NEVER as the sole source of truth!
        Legacy create_experiment receipts are quarantined into _legacy_exp_idem so orphaned v0.4.1 receipts
        can NEVER replay fake RUNNING; v0.4.2 create_experiment jobs are governed exclusively by .experiment_jobs/.
        """
        cache: dict[str, dict[str, Any]] = {}
        self._legacy_exp_idem = {}

        def _ingest(sk: str, obj: dict[str, Any]) -> None:
            if str(obj.get("op") or "") == "create_experiment" or sk.startswith("create_experiment::"):
                self._legacy_exp_idem[sk] = obj
            else:
                cache[sk] = obj

        if self._idem_path.exists():
            try:
                raw = _strict_json_loads(self._idem_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for sk, obj in raw.items():
                        if isinstance(obj, dict) and obj.get("request_hash"):
                            _ingest(str(sk), obj)
            except Exception:
                pass
        # 1. Recover durable standalone receipts (create_run; quarantine legacy create_experiment)
        if self._idem_receipts_dir.exists():
            for fp in sorted(self._idem_receipts_dir.glob("*.json")):
                try:
                    obj = _strict_json_loads(fp.read_text(encoding="utf-8"))
                    if isinstance(obj, dict) and obj.get("scope_key") and obj.get("request_hash"):
                        _ingest(str(obj["scope_key"]), obj)
                except Exception:
                    continue
        # 2. Recover authoritative receipts embedded inside each run's confirmed generation!
        if self.sim_runs_dir.exists():
            for run_dir in sorted(self.sim_runs_dir.iterdir()):
                if not run_dir.is_dir() or run_dir.name.startswith("."):
                    continue
                if not (run_dir / "current.json").exists():
                    continue
                try:
                    _, _, _, _, _, _, run_receipts = self._read_active_generation_checkpoint(
                        run_dir, expected_run_id=run_dir.name
                    )
                    for sk, rec in run_receipts.items():
                        if isinstance(rec, dict) and rec.get("request_hash"):
                            cache[sk] = rec
                except Exception:
                    continue
        return cache

    def _save_idem(self) -> None:
        atomic_write_text(self._idem_path, json.dumps(self._idem_cache, ensure_ascii=False, indent=2))

    def _save_idem_best_effort(self, mrun: ManagedRun | None = None) -> None:
        try:
            with self._lock:
                ihook = self._idem_hook
                if ihook is not None:
                    ihook("before_cache_save", mrun.run_id if mrun else "*")
                self._save_idem()
        except Exception as exc:
            if mrun is not None:
                with mrun.state_lock:
                    mrun.meta["idem_cache_warning"] = f"{type(exc).__name__}: {exc}"

    def _lookup_committed_idem(
        self,
        scope_key: str,
        req_hash: str,
        mrun: ManagedRun | None = None,
    ) -> dict[str, Any] | None:
        """Check authoritative committed receipts (run generation first, then durable index)."""
        existing: dict[str, Any] | None = None
        if mrun is not None:
            with mrun.state_lock:
                existing = mrun.idem_receipts_snapshot.get(scope_key)
        if existing is None:
            with self._lock:
                existing = self._idem_cache.get(scope_key)
        if existing is None:
            df = self._durable_idem_file(scope_key)
            if df.exists():
                try:
                    obj = _strict_json_loads(df.read_text(encoding="utf-8"))
                    if isinstance(obj, dict) and obj.get("request_hash"):
                        existing = obj
                        with self._lock:
                            self._idem_cache[scope_key] = obj
                except Exception:
                    pass
        if existing is None:
            return None
        if existing.get("request_hash") != req_hash:
            raise ConflictError("IDEMPOTENCY_CONFLICT", "相同 Idempotency-Key 携带了不同的仿真请求参数")
        return deepcopy(existing["response"])

    def _acquire_idem_slot(
        self,
        scope_key: str,
        req_hash: str,
        mrun: ManagedRun | None = None,
    ) -> tuple[dict[str, Any] | None, _InFlightIdem | None]:
        """Atomically check committed receipt OR claim/join an in-flight reservation for (scope_key, req_hash)."""
        while True:
            hit = self._lookup_committed_idem(scope_key, req_hash, mrun=mrun)
            if hit is not None:
                return hit, None
            with self._lock:
                # Re-check committed cache under lock
                existing = self._idem_cache.get(scope_key)
                if existing is not None:
                    if existing.get("request_hash") != req_hash:
                        raise ConflictError("IDEMPOTENCY_CONFLICT", "相同 Idempotency-Key 携带了不同的仿真请求参数")
                    return deepcopy(existing["response"]), None
                inflight = self._inflight_idem.get(scope_key)
                if inflight is None:
                    slot = _InFlightIdem(request_hash=req_hash)
                    self._inflight_idem[scope_key] = slot
                    return None, slot
                if inflight.request_hash != req_hash:
                    raise ConflictError("IDEMPOTENCY_CONFLICT", "相同 Idempotency-Key 正在以不同请求参数执行")
            # Another thread is executing the exact same (scope_key, req_hash): wait cleanly for its outcome!
            finished = inflight.done_event.wait(timeout=30.0)
            if not finished:
                raise ConflictError("IDEMPOTENCY_IN_PROGRESS", "相同 Idempotency-Key 的仿真写操作仍在进行中，请稍后重试")
            if inflight.response is not None:
                return deepcopy(inflight.response), None
            # Previous attempt failed pre-commit -> loop and either observe committed receipt or retry cleanly
            if inflight.error is not None:
                hit_after = self._lookup_committed_idem(scope_key, req_hash, mrun=mrun)
                if hit_after is not None:
                    return hit_after, None
                raise inflight.error

    def _finish_idem_slot(
        self,
        scope_key: str,
        slot: _InFlightIdem | None,
        *,
        response: dict[str, Any] | None = None,
        error: BaseException | None = None,
    ) -> None:
        if slot is None:
            return
        with self._lock:
            slot.response = deepcopy(response) if response is not None else None
            slot.error = error
            if self._inflight_idem.get(scope_key) is slot:
                self._inflight_idem.pop(scope_key, None)
            slot.done_event.set()

    def _store_durable_standalone_idem(
        self,
        scope_key: str,
        *,
        op: str,
        key: str,
        req_hash: str,
        response: dict[str, Any],
    ) -> None:
        rec = {
            "scope_key": scope_key,
            "op": op,
            "key": key,
            "request_hash": req_hash,
            "committed_generation": 1,
            "response": deepcopy(response),
        }
        atomic_write_text(self._durable_idem_file(scope_key), json.dumps(rec, ensure_ascii=False))
        with self._lock:
            self._idem_cache[scope_key] = rec
        self._save_idem_best_effort()

    def _check_idem(self, key: str | None, op: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not key:
            return None
        scope_key = self._idem_scope_key(op, key, payload.get("run_id"))
        return self._lookup_committed_idem(scope_key, canonical_sha256(payload))

    def _store_idem(self, key: str | None, op: str, payload: dict[str, Any], response: dict[str, Any]) -> None:
        if not key:
            return
        scope_key = self._idem_scope_key(op, key, payload.get("run_id"))
        self._store_durable_standalone_idem(
            scope_key, op=op, key=key, req_hash=canonical_sha256(payload), response=response
        )

    def get_options(self) -> dict[str, Any]:
        cfg = load_scenarios_config("LEGACY")
        cfg_dyn = load_scenarios_config("DYNAMIC")
        params = load_strategy_params("LEGACY")
        params_dyn = load_strategy_params("DYNAMIC")
        eval_start = int(params.get("eval_seeds_start", 1001))
        eval_count = int(params.get("eval_seeds_count", 30))
        val_start = int(params_dyn.get("validation_seeds_start", 3001))
        val_count = int(params_dyn.get("validation_seeds_count", 120))
        return {
            "synthetic_data": True,
            "engine_version": ENGINE_VERSION,
            "process_model": self.PROCESS_MODEL,
            "experiment_protocol_version": "v0.4.2-protocol-1",
            "scenario_version": cfg.get("config_version", "sim-scenarios-v1.0"),
            "dynamic_scenario_version": cfg_dyn.get("config_version", "sim-scenarios-v2.0-dynamic"),
            "strategy_params_version": params.get("params_version", "strategy-params-v1.0-frozen"),
            "dynamic_strategy_params_version": params_dyn.get("params_version", "strategy-params-v2.0-frozen"),
            "market_modes": [
                {"id": "LEGACY", "label": "LEGACY（9h 初始全入场）"},
                {"id": "DYNAMIC", "label": "DYNAMIC（9h 持续交易 + 9h 消费尾窗）"},
            ],
            "presets": [
                {
                    "id": k,
                    "label": v["label"],
                    "agent_count": v["weekly_buyers"] + v["weekly_sellers"] + v["fixed_buyers"] + v["fixed_sellers"],
                }
                for k, v in cfg["presets"].items()
            ],
            "shocks": [{"id": k, "description": v.get("description", k)} for k, v in cfg["shocks"].items()],
            "buyer_strategies": list(VALID_BUYERS),
            "seller_strategies": list(VALID_SELLERS),
            "dev_seeds": params.get("dev_seeds", [7, 11, 23]),
            "eval_seeds": list(range(eval_start, eval_start + eval_count)),
            "validation_seeds": list(range(val_start, val_start + val_count)),
        }

    def _validate_run_params(
        self,
        *,
        market_mode: str = "LEGACY",
        preset: str,
        shock_name: str,
        master_seed: int,
        buyer_strategy: str,
        seller_strategy: str,
        target_agent_id: str | None,
        target_strategy: str | None,
    ) -> None:
        mm = str(market_mode or "LEGACY").strip().upper()
        if mm not in ("LEGACY", "DYNAMIC"):
            raise ValidationError("INVALID_MARKET_MODE", f"未知市场模式: {market_mode}")
        cfg = load_scenarios_config(mm)
        if preset not in cfg["presets"]:
            raise ValidationError("INVALID_PRESET", f"未知市场规模配置: {preset}")
        if shock_name not in cfg["shocks"]:
            raise ValidationError("INVALID_SHOCK", f"未知冲击场景: {shock_name}")
        if buyer_strategy not in BUYER_STRATEGIES:
            raise ValidationError("INVALID_STRATEGY", f"未知买方策略: {buyer_strategy}")
        if seller_strategy not in SELLER_STRATEGIES:
            raise ValidationError("INVALID_STRATEGY", f"未知卖方策略: {seller_strategy}")
        if target_strategy and target_strategy not in BUYER_STRATEGIES and target_strategy not in SELLER_STRATEGIES:
            raise ValidationError("INVALID_STRATEGY", f"未知目标主体策略: {target_strategy}")
        if isinstance(master_seed, bool) or not isinstance(master_seed, int):
            raise ValidationError("INVALID_SEED", "master_seed 必须为整数")

    def _build_live_book_view(self, eng: SimulationEngine) -> dict[str, Any]:
        now_s = int(eng._current_s)
        with eng.service.db.read_tx() as conn:
            asks = conn.execute(
                """
                SELECT order_id, plan_id, contract_type, quantity_units, ask_price_fen, original_ask_price_fen,
                       quota_expires_at_s, listing_expires_at_s, markdown_count, priority_seq
                FROM sell_orders
                WHERE status = 'OPEN'
                ORDER BY quota_expires_at_s ASC, ask_price_fen ASC, priority_seq ASC
                """
            ).fetchall()
            bids = conn.execute(
                """
                SELECT buy_order_id, plan_id, contract_type, quantity_units, max_limit_fen,
                       min_remaining_s, expires_at_s, priority_seq
                FROM buy_orders
                WHERE status = 'OPEN'
                ORDER BY max_limit_fen DESC, priority_seq ASC
                """
            ).fetchall()
            pend = conn.execute(
                """
                SELECT settlement_id, trade_id, order_id, lot_id, seller_user_id, buyer_user_id,
                       price_fen, delivery_deadline_at_s, expected_quota_expires_at_s
                FROM settlements
                WHERE status = 'PENDING'
                ORDER BY delivery_deadline_at_s ASC, settlement_id ASC
                """
            ).fetchall()
            buyers_cnt = int(conn.execute("SELECT COUNT(*) FROM users WHERE role = 'BUYER'").fetchone()[0])
            sellers_cnt = int(conn.execute("SELECT COUNT(*) FROM users WHERE role = 'SELLER'").fetchone()[0])
            total_frozen = int(conn.execute("SELECT COALESCE(SUM(frozen_fen), 0) FROM wallets").fetchone()[0])

        grouped_asks: dict[str, list[dict[str, Any]]] = {}
        for a in asks:
            exp_key = f"{a['contract_type']} · {format_beijing_display(int(a['quota_expires_at_s']))[5:16]}"
            grouped_asks.setdefault(exp_key, []).append(
                {
                    "order_id": a["order_id"],
                    "plan_id": a["plan_id"],
                    "contract_type": a["contract_type"],
                    "quantity_units": int(a["quantity_units"]),
                    "ask_price_fen": int(a["ask_price_fen"]),
                    "original_ask_price_fen": int(a["original_ask_price_fen"]),
                    "quota_expires_at_s": int(a["quota_expires_at_s"]),
                    "markdown_triggered": int(a["markdown_count"]) > 0,
                    "priority_seq": int(a["priority_seq"]),
                }
            )
        return {
            "sim_time_s": now_s,
            "sim_time_display": format_beijing_display(now_s),
            "buyers_count": buyers_cnt,
            "sellers_count": sellers_cnt,
            "total_frozen_fen": total_frozen,
            "open_asks_count": len(asks),
            "open_bids_count": len(bids),
            "pending_settlements_count": len(pend),
            "asks_by_expiry": grouped_asks,
            "open_bids": [dict(b) for b in bids],
            "pending_settlements": [dict(p) for p in pend],
        }

    def _publish_live_snapshot(
        self,
        mrun: ManagedRun,
        *,
        status: str,
        include_full_summary: bool,
        is_interim: bool,
        error_message: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
        """Called ONLY by the single active writer holding write_lock; publishes read-only snapshot under short state_lock."""
        eng = mrun.engine
        assert eng is not None
        live_book = self._build_live_book_view(eng)
        summary = eng.summarize(expect_drained=eng._finished) if include_full_summary else mrun.summary

        with mrun.state_lock:
            meta = dict(mrun.meta)
            meta["status"] = status
            meta["sim_time_s"] = int(eng._current_s)
            meta["sim_time_display"] = format_beijing_display(int(eng._current_s))
            meta["events_processed"] = int(eng._events_processed)
            meta["finished"] = bool(eng._finished)
            meta["error_message"] = error_message
            if summary is not None:
                meta["welfare_fen"] = summary["welfare_fen"]
                meta["settled_count"] = summary["market_metrics"]["settled_count"]
                meta["result_digest"] = summary["result_digest"]

            mrun.status = status
            mrun.error_message = error_message
            mrun.meta = meta
            mrun.live_book = live_book
            if summary is not None:
                mrun.summary = summary
            mrun.snapshot_is_live_interim = is_interim
            mrun.events_snapshot = list(eng.sim_events)
            mrun.decisions_snapshot = list(eng.decision_records)
            mrun.tasks_snapshot = list(eng.task_records)
            mrun.receipts_snapshot = list(eng.receipt_records)
            return dict(meta), deepcopy(live_book), deepcopy(summary) if summary is not None else None

    def _read_active_generation_checkpoint(
        self,
        run_dir: Path,
        *,
        expected_run_id: str | None = None,
    ) -> tuple[
        Path | None,
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, list[dict[str, Any]]],
        dict[str, dict[str, Any]],
    ]:
        """Resolve and strictly verify ALL files of the confirmed generation pointed to by current.json.

        Validates run_id, generation number, cross-file consistency, required file presence, SHA-256 digests,
        idempotency receipts (for v0.4.1+), and JSONL record counts (never silently returns empty summary or zero events!).
        """
        cur_ptr_file = run_dir / "current.json"
        if not cur_ptr_file.exists():
            return None, None, None, None, None, {}, {}
        try:
            ptr = _strict_json_loads(cur_ptr_file.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ConflictError("CORRUPT_CHECKPOINT", f"原子快照清单 current.json 损坏：{exc}") from exc
        if not isinstance(ptr, dict) or not ptr.get("dir"):
            raise ConflictError("CORRUPT_CHECKPOINT", "原子快照清单 current.json 缺少有效 dir 指针")

        ptr_run_id = ptr.get("run_id")
        if expected_run_id is not None and ptr_run_id != expected_run_id:
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", f"current.json run_id 不匹配：{ptr_run_id} != {expected_run_id}")
        ptr_gen = ptr.get("generation")
        if isinstance(ptr_gen, bool) or not isinstance(ptr_gen, int) or ptr_gen < 1:
            raise ConflictError("CORRUPT_CHECKPOINT", f"current.json generation 非法：{ptr_gen!r}")

        gen_dir = run_dir / str(ptr["dir"])
        if not gen_dir.exists() or not gen_dir.is_dir():
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", f"当前快照代目录缺失：{ptr.get('dir')}")

        files_manifest = ptr.get("files")
        idem_receipts: dict[str, dict[str, Any]] = {}
        # Support strict verification for v0.4.2/v0.4.1/v0.4.0 manifests with full files dict, AND legacy v0.3.2 manifests
        if isinstance(files_manifest, dict):
            is_v041_ckpt = str(ptr.get("checkpoint_version", "")) in ("v0.4.1-ckpt-1", CHECKPOINT_VERSION)
            required_core: tuple[str, ...] = (
                "meta.json",
                "checkpoint.json",
                "summary.json",
                "sim_events.jsonl",
                "decisions.jsonl",
                "tasks.jsonl",
                "receipts.jsonl",
                *(("idempotency_receipts.json",) if is_v041_ckpt else ()),
            )
            for req_name in required_core:
                if req_name not in files_manifest:
                    raise ConflictError("CORRUPT_CHECKPOINT", f"current.json 清单缺少必需文件声明：{req_name}")
            raw_by_name: dict[str, str] = {}
            parsed_logs: dict[str, list[dict[str, Any]]] = {}
            for fname, fspec in files_manifest.items():
                if not isinstance(fspec, dict):
                    raise ConflictError("CORRUPT_CHECKPOINT", f"current.json 文件项格式非法：{fname}")
                fpath = gen_dir / fname
                req_flag = bool(fspec.get("required", True))
                exp_sha = fspec.get("sha256")
                exp_cnt = fspec.get("record_count")
                if not fpath.exists():
                    if req_flag or exp_sha is not None:
                        raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", f"快照代 {ptr['dir']} 缺少已声明文件：{fname}")
                    continue
                raw = fpath.read_text(encoding="utf-8")
                if exp_sha is None:
                    raise ConflictError("CORRUPT_CHECKPOINT", f"current.json 文件 {fname} 缺少 sha256 摘要")
                if _sha256_text(raw) != exp_sha:
                    raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", f"快照代 {ptr['dir']} 文件 {fname} 校验和不匹配（已保留原数据）")
                raw_by_name[fname] = raw
                if fname.endswith(".jsonl"):
                    rows = _parse_jsonl_strict(raw, fname)
                    if exp_cnt is not None and len(rows) != int(exp_cnt):
                        raise ConflictError(
                            "CHECKPOINT_VERIFICATION_FAILED",
                            f"快照代 {ptr['dir']} 文件 {fname} 记录数不匹配：expected={exp_cnt}, actual={len(rows)}",
                        )
                    parsed_logs[fname] = rows
            try:
                meta = _strict_json_loads(raw_by_name["meta.json"])
                ckpt = _strict_json_loads(raw_by_name["checkpoint.json"])
                summary = _strict_json_loads(raw_by_name["summary.json"]) if "summary.json" in raw_by_name else None
                if "idempotency_receipts.json" in raw_by_name:
                    raw_idem = _strict_json_loads(raw_by_name["idempotency_receipts.json"])
                    if not isinstance(raw_idem, dict):
                        raise ValueError("idempotency_receipts.json 必须为 JSON 对象")
                    exp_idem_cnt = files_manifest["idempotency_receipts.json"].get("record_count")
                    if exp_idem_cnt is not None and len(raw_idem) != int(exp_idem_cnt):
                        raise ConflictError(
                            "CHECKPOINT_VERIFICATION_FAILED",
                            f"快照代 {ptr['dir']} idempotency_receipts.json 条数不匹配：expected={exp_idem_cnt}, actual={len(raw_idem)}",
                        )
                    idem_receipts = raw_idem
            except ConflictError:
                raise
            except Exception as exc:
                raise ConflictError("CORRUPT_CHECKPOINT", f"快照代 {ptr['dir']} JSON 文件解析失败：{exc}") from exc
        else:
            ckpt_file = gen_dir / "checkpoint.json"
            meta_file = gen_dir / "meta.json"
            summ_file = gen_dir / "summary.json"
            if not ckpt_file.exists() or not meta_file.exists():
                raise ConflictError("CORRUPT_CHECKPOINT", f"当前快照代 {ptr.get('dir')} 缺少必要文件")
            ckpt_raw = ckpt_file.read_text(encoding="utf-8")
            meta_raw = meta_file.read_text(encoding="utf-8")
            if ptr.get("checkpoint_sha256") and _sha256_text(ckpt_raw) != ptr["checkpoint_sha256"]:
                raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "检查点文件校验和与 current.json 不一致（已保留原数据）")
            if ptr.get("meta_sha256") and _sha256_text(meta_raw) != ptr["meta_sha256"]:
                raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "元数据文件校验和与 current.json 不一致（已保留原数据）")
            if ptr.get("summary_sha256"):
                if not summ_file.exists():
                    raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "摘要文件 summary.json 缺失（已声明摘要）")
                summ_raw = summ_file.read_text(encoding="utf-8")
                if _sha256_text(summ_raw) != ptr["summary_sha256"]:
                    raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "摘要文件校验和与 current.json 不一致（已保留原数据）")
                summary = _strict_json_loads(summ_raw)
            else:
                summary = _strict_json_loads(summ_file.read_text(encoding="utf-8")) if summ_file.exists() else None
            meta = _strict_json_loads(meta_raw)
            ckpt = _strict_json_loads(ckpt_raw)
            parsed_logs = {
                "sim_events.jsonl": _parse_jsonl_strict((gen_dir / "sim_events.jsonl").read_text(encoding="utf-8"), "sim_events.jsonl") if (gen_dir / "sim_events.jsonl").exists() else [],
                "decisions.jsonl": _parse_jsonl_strict((gen_dir / "decisions.jsonl").read_text(encoding="utf-8"), "decisions.jsonl") if (gen_dir / "decisions.jsonl").exists() else [],
                "tasks.jsonl": _parse_jsonl_strict((gen_dir / "tasks.jsonl").read_text(encoding="utf-8"), "tasks.jsonl") if (gen_dir / "tasks.jsonl").exists() else [],
                "receipts.jsonl": _parse_jsonl_strict((gen_dir / "receipts.jsonl").read_text(encoding="utf-8"), "receipts.jsonl") if (gen_dir / "receipts.jsonl").exists() else [],
            }

        # Cross-file integrity & anti-mixed-generation assertions
        if ckpt.get("checkpoint_integrity_digest") != _compute_checkpoint_integrity_digest(ckpt):
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "检查点内部完整性摘要不匹配（已保留原数据）")
        if ckpt.get("run_id") != ptr_run_id or meta.get("run_id") != ptr_run_id:
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "快照代内 run_id 跨文件不一致（疑似混代）")
        if int(ckpt.get("snapshot_generation", -1)) != ptr_gen or int(meta.get("snapshot_generation", -1)) != ptr_gen:
            raise ConflictError(
                "CHECKPOINT_VERIFICATION_FAILED",
                f"快照代号跨文件不一致（混代）：ptr={ptr_gen}, meta={meta.get('snapshot_generation')}, ckpt={ckpt.get('snapshot_generation')}",
            )
        if ptr.get("state_digest") and (ckpt.get("state_digest") != ptr["state_digest"] or meta.get("state_digest") != ptr["state_digest"]):
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "快照代内 state_digest 跨文件不一致")
        if summary is None:
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "已提交快照代缺少有效 summary.json，禁止静默返回空摘要")
        if ckpt.get("result_digest") and summary.get("result_digest") != ckpt["result_digest"]:
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "summary.json 与 checkpoint.json 的 result_digest 不一致")
        return gen_dir, ptr, ckpt, meta, summary, parsed_logs, idem_receipts

    def _reload_confirmed_generation_into_mrun(self, mrun: ManagedRun) -> None:
        """Discard any uncommitted in-memory state/engine and restore strictly from last confirmed disk generation."""
        if mrun.engine is not None:
            try:
                mrun.engine.close()
            except Exception:
                pass
            mrun.engine = None
        if (mrun.run_dir / "current.json").exists():
            reloaded = self._load_run_from_disk(mrun.run_id)
            with mrun.state_lock:
                mrun.generation = reloaded.generation
                mrun.status = reloaded.status
                mrun.error_message = ""
                mrun.meta = dict(reloaded.meta)
                mrun.live_book = deepcopy(reloaded.live_book)
                mrun.summary = deepcopy(reloaded.summary)
                mrun.snapshot_is_live_interim = False
                mrun.events_snapshot = list(reloaded.events_snapshot)
                mrun.decisions_snapshot = list(reloaded.decisions_snapshot)
                mrun.tasks_snapshot = list(reloaded.tasks_snapshot)
                mrun.receipts_snapshot = list(reloaded.receipts_snapshot)
                mrun.idem_receipts_snapshot = deepcopy(reloaded.idem_receipts_snapshot)

    def _persist_run_checkpoint(
        self,
        mrun: ManagedRun,
        *,
        status: str,
        scenarios_cfg: dict[str, Any] | None = None,
        strategy_params: dict[str, Any] | None = None,
        strategy_codes: dict[str, str] | None = None,
        error_message: str = "",
        idem_commit: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Commit-first generational atomic v0.4.1 checkpoint (called ONLY while holding write_lock).

        Order strictly enforced:
          1. Prepare & validate full generation + retained idempotency_receipts.json in staging directory
             (ZERO mutation of mrun confirmed views!).
          2. Atomically publish current.json (THE single commit point binding state + idempotency receipt!).
          3. Publish confirmed views + committed idempotency receipt to mrun under state_lock.
          4. Best-effort post-commit compatibility copies & secondary _idempotency.json cache
             (failures NEVER fail or roll back the committed op!).
        Returns the exact captured state response for this committed generation.
        """
        mrun.run_dir.mkdir(parents=True, exist_ok=True)
        eng = mrun.engine
        assert eng is not None

        # Phase 1: Prepare full generation in local variables WITHOUT mutating mrun confirmed views!
        live_book = self._build_live_book_view(eng)
        summary = eng.summarize(expect_drained=eng._finished)
        state_digest = eng.compute_state_digest()
        next_gen = mrun.generation + 1

        with mrun.state_lock:
            base_meta = dict(mrun.meta)
            prior_idem_receipts = deepcopy(mrun.idem_receipts_snapshot)

        new_meta = dict(base_meta)
        new_meta["status"] = status
        new_meta["sim_time_s"] = int(eng._current_s)
        new_meta["sim_time_display"] = format_beijing_display(int(eng._current_s))
        new_meta["events_processed"] = int(eng._events_processed)
        new_meta["finished"] = bool(eng._finished)
        new_meta["error_message"] = error_message
        new_meta["welfare_fen"] = summary["welfare_fen"]
        new_meta["settled_count"] = summary["market_metrics"]["settled_count"]
        new_meta["result_digest"] = summary["result_digest"]
        new_meta["state_digest"] = state_digest
        new_meta["snapshot_generation"] = next_gen
        new_meta.pop("compat_copy_warning", None)
        new_meta.pop("idem_cache_warning", None)

        existing_ckpt: dict[str, Any] = {}
        if (mrun.run_dir / "current.json").exists():
            _, _, prev_ck, _, _, _, disk_receipts = self._read_active_generation_checkpoint(
                mrun.run_dir, expected_run_id=mrun.run_id
            )
            if prev_ck:
                existing_ckpt = prev_ck
            if disk_receipts:
                merged_prev = deepcopy(disk_receipts)
                merged_prev.update(prior_idem_receipts)
                prior_idem_receipts = merged_prev

        frozen_sc = scenarios_cfg or existing_ckpt.get("scenarios_config") or load_scenarios_config()
        frozen_sp = strategy_params or existing_ckpt.get("strategy_params") or load_strategy_params()
        frozen_codes = strategy_codes or existing_ckpt.get("strategy_codes") or {}
        code_fp = existing_ckpt.get("code_fingerprint") or compute_code_fingerprint()

        captured_response = {
            "meta": dict(new_meta),
            "status": status,
            "error_message": error_message,
            "snapshot_generation": next_gen,
            "snapshot_is_live_interim": False,
            "has_v031_checkpoint": True,
            "live_book": deepcopy(live_book),
            "summary": deepcopy(summary),
        }

        new_idem_receipts = deepcopy(prior_idem_receipts)
        committed_idem_record: dict[str, Any] | None = None
        if idem_commit is not None:
            sk = str(idem_commit["scope_key"])
            committed_idem_record = {
                "scope_key": sk,
                "op": str(idem_commit["op"]),
                "key": str(idem_commit["key"]),
                "run_id": mrun.run_id,
                "request_hash": str(idem_commit["request_hash"]),
                "committed_generation": next_gen,
                "response": deepcopy(captured_response),
            }
            new_idem_receipts[sk] = committed_idem_record
            # Retain bounded most-recent receipts while preserving insertion/generation order
            if len(new_idem_receipts) > IDEM_RECEIPT_RETENTION_LIMIT:
                ordered_keys = sorted(
                    new_idem_receipts.keys(),
                    key=lambda k: int(new_idem_receipts[k].get("committed_generation", 0)),
                )
                for drop_k in ordered_keys[: len(new_idem_receipts) - IDEM_RECEIPT_RETENTION_LIMIT]:
                    if drop_k != sk:
                        new_idem_receipts.pop(drop_k, None)

        checkpoint_payload: dict[str, Any] = {
            "checkpoint_version": CHECKPOINT_VERSION,
            "snapshot_generation": next_gen,
            "engine_version": ENGINE_VERSION,
            "code_fingerprint": code_fp,
            "run_id": mrun.run_id,
            "status": status,
            "market_mode": str(new_meta.get("market_mode", "LEGACY")),
            "preset": new_meta["preset"],
            "shock_name": new_meta["shock_name"],
            "master_seed": int(new_meta["master_seed"]),
            "input_digest": new_meta["input_digest"],
            "scenarios_config_digest": canonical_sha256(frozen_sc),
            "strategy_params_digest": canonical_sha256(frozen_sp),
            "confirmed_sim_time_s": int(eng._current_s),
            "confirmed_exchange_s": int(eng._exchange_s),
            "events_processed": int(eng._events_processed),
            "finished": bool(eng._finished),
            "draining": bool(eng._draining),
            "state_digest": state_digest,
            "result_digest": summary["result_digest"],
            "strategy_codes": frozen_codes,
            "scenarios_config": frozen_sc,
            "strategy_params": frozen_sp,
            "live_book": live_book,
        }
        checkpoint_payload["checkpoint_integrity_digest"] = _compute_checkpoint_integrity_digest(checkpoint_payload)

        # Serialize EVERY file of this generation deterministically
        events_copy = list(eng.sim_events)
        decisions_copy = list(eng.decision_records)
        tasks_copy = list(eng.task_records)
        receipts_copy = list(eng.receipt_records)

        summary_text = json.dumps(summary, ensure_ascii=False)
        meta_text = json.dumps(new_meta, ensure_ascii=False, indent=2)
        ckpt_text = json.dumps(checkpoint_payload, ensure_ascii=False)
        idem_text = json.dumps(new_idem_receipts, ensure_ascii=False)
        events_text = _serialize_jsonl(events_copy)
        decisions_text = _serialize_jsonl(decisions_copy)
        tasks_text = _serialize_jsonl(tasks_copy)
        receipts_text = _serialize_jsonl(receipts_copy)

        file_blobs: list[tuple[str, str, int | None]] = [
            ("meta.json", meta_text, None),
            ("checkpoint.json", ckpt_text, None),
            ("summary.json", summary_text, None),
            ("idempotency_receipts.json", idem_text, len(new_idem_receipts)),
            ("sim_events.jsonl", events_text, len(events_copy)),
            ("decisions.jsonl", decisions_text, len(decisions_copy)),
            ("tasks.jsonl", tasks_text, len(tasks_copy)),
            ("receipts.jsonl", receipts_text, len(receipts_copy)),
        ]

        # Stage complete generation in a temporary directory FIRST, verify all hashes, then move into place
        gens_root = mrun.run_dir / "generations"
        gens_root.mkdir(parents=True, exist_ok=True)
        staging_dir = gens_root / f".staging_g{next_gen:06d}_{uuid.uuid4().hex[:8]}"
        staging_dir.mkdir(parents=True, exist_ok=False)
        files_manifest: dict[str, dict[str, Any]] = {}
        try:
            for fname, blob, rec_cnt in file_blobs:
                atomic_write_text(staging_dir / fname, blob)
                actual_sha = _sha256_text((staging_dir / fname).read_text(encoding="utf-8"))
                files_manifest[fname] = {
                    "required": True,
                    "sha256": actual_sha,
                    "record_count": rec_cnt,
                }
            gen_rel = f"generations/g{next_gen:06d}"
            gen_dir = mrun.run_dir / gen_rel
            if gen_dir.exists():
                shutil.rmtree(gen_dir, ignore_errors=True)
            os.replace(str(staging_dir), str(gen_dir))
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        current_manifest = {
            "checkpoint_version": CHECKPOINT_VERSION,
            "generation": next_gen,
            "dir": gen_rel,
            "run_id": mrun.run_id,
            "status": status,
            "sim_time_s": int(eng._current_s),
            "events_processed": int(eng._events_processed),
            "state_digest": state_digest,
            "checkpoint_integrity_digest": checkpoint_payload["checkpoint_integrity_digest"],
            "meta_sha256": files_manifest["meta.json"]["sha256"],
            "summary_sha256": files_manifest["summary.json"]["sha256"],
            "checkpoint_sha256": files_manifest["checkpoint.json"]["sha256"],
            "idempotency_receipts_sha256": files_manifest["idempotency_receipts.json"]["sha256"],
            "committed_idem_scope_key": committed_idem_record["scope_key"] if committed_idem_record else None,
            "files": files_manifest,
        }

        # Phase 2: ATOMIC COMMIT POINT (current.json pointer swap — binds state + idempotency receipt!)
        with self._lock:
            phook = self._persist_hook
        if phook is not None:
            phook("before_current_commit", mrun.run_id, next_gen)
        atomic_write_text(mrun.run_dir / "current.json", json.dumps(current_manifest, ensure_ascii=False, indent=2))

        # Phase 3: Commit succeeded! Now publish confirmed in-memory snapshot + receipt atomically under state_lock!
        with mrun.state_lock:
            mrun.generation = next_gen
            mrun.status = status
            mrun.error_message = error_message
            mrun.meta = dict(new_meta)
            mrun.live_book = deepcopy(live_book)
            mrun.summary = deepcopy(summary)
            mrun.snapshot_is_live_interim = False
            mrun.events_snapshot = events_copy
            mrun.decisions_snapshot = decisions_copy
            mrun.tasks_snapshot = tasks_copy
            mrun.receipts_snapshot = receipts_copy
            mrun.idem_receipts_snapshot = deepcopy(new_idem_receipts)

        if committed_idem_record is not None:
            with self._lock:
                self._idem_cache[committed_idem_record["scope_key"]] = deepcopy(committed_idem_record)

        # Phase 4: Best-effort post-commit compatibility copies & secondary cache (failures NEVER roll back!)
        try:
            if phook is not None:
                phook("after_current_commit_compat", mrun.run_id, next_gen)
            for fname, blob, _ in file_blobs:
                atomic_write_text(mrun.run_dir / fname, blob)
        except Exception as compat_exc:
            with mrun.state_lock:
                mrun.meta["compat_copy_warning"] = f"{type(compat_exc).__name__}: {compat_exc}"

        if committed_idem_record is not None:
            self._save_idem_best_effort(mrun)
            if phook is not None:
                phook("after_idem_commit", mrun.run_id, next_gen)

        ret = deepcopy(captured_response)
        with mrun.state_lock:
            if "compat_copy_warning" in mrun.meta:
                ret["meta"]["compat_copy_warning"] = mrun.meta["compat_copy_warning"]
        return ret

    def create_run(
        self,
        *,
        market_mode: str = "LEGACY",
        preset: str = "demo",
        shock_name: str = "BASE",
        master_seed: int = 7,
        buyer_strategy: str = "B2",
        seller_strategy: str = "S2",
        target_agent_id: str | None = None,
        target_strategy: str | None = None,
        auto_run: bool = False,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        mmode = str(market_mode or "LEGACY").strip().upper()
        payload = {
            "market_mode": mmode,
            "preset": preset,
            "shock_name": shock_name,
            "master_seed": master_seed,
            "buyer_strategy": buyer_strategy,
            "seller_strategy": seller_strategy,
            "target_agent_id": target_agent_id,
            "target_strategy": target_strategy,
            "auto_run": bool(auto_run),
        }
        scope_key = self._idem_scope_key("create_run", idempotency_key) if idempotency_key else None
        req_hash = canonical_sha256(payload)
        slot: _InFlightIdem | None = None
        if scope_key is not None:
            replay, slot = self._acquire_idem_slot(scope_key, req_hash)
            if replay is not None:
                return replay

        try:
            self._validate_run_params(
                market_mode=mmode,
                preset=preset,
                shock_name=shock_name,
                master_seed=master_seed,
                buyer_strategy=buyer_strategy,
                seller_strategy=seller_strategy,
                target_agent_id=target_agent_id,
                target_strategy=target_strategy,
            )

            cfg = load_scenarios_config(mmode)
            params = load_strategy_params(mmode)
            bp = generate_world_blueprint(
                preset=preset,
                shock_name=shock_name,
                master_seed=master_seed,
                config=cfg,
                market_mode=mmode,
            )

            strategy_codes: dict[str, str] = {}
            strategies: dict[str, Any] = {}
            for a in bp.agents:
                code = buyer_strategy if a.side == "BUYER" else seller_strategy
                if target_agent_id and a.agent_id == target_agent_id and target_strategy:
                    code = target_strategy
                strategy_codes[a.agent_id] = code
                strategies[a.agent_id] = build_strategy(code)

            # Globally collision-free run_id (safe across same-second restarts!)
            while True:
                uid = uuid.uuid4().hex[:8]
                mode_tag = "dyn" if mmode == "DYNAMIC" else "leg"
                run_id = f"SIM-{int(time.time())}-{uid}-{mode_tag}-{preset}-{shock_name}-s{master_seed}"
                run_dir = self.sim_runs_dir / run_id
                if not run_dir.exists():
                    run_dir.mkdir(parents=True, exist_ok=False)
                    break

            eng = SimulationEngine(
                db_path=run_dir / "sim.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=params,
                record_snapshots=True,
                snapshot_interval_s=1800,
            )
            git_info = get_git_status_info()
            meta = {
                "synthetic_data": True,
                "run_id": run_id,
                "engine_version": ENGINE_VERSION,
                "market_mode": mmode,
                "code_version": git_info["git_head"],
                "git_dirty": git_info["git_dirty"],
                "code_fingerprint": compute_code_fingerprint(),
                "scenario_version": bp.scenario_version,
                "strategy_params_version": params.get("params_version", "strategy-params-v1.0-frozen"),
                "preset": preset,
                "shock_name": shock_name,
                "master_seed": master_seed,
                "buyer_strategy": buyer_strategy,
                "seller_strategy": seller_strategy,
                "target_agent_id": target_agent_id,
                "target_strategy": target_strategy,
                "strategy_codes": strategy_codes,
                "input_digest": bp.input_digest,
                "start_time_s": bp.start_time_s,
                "trade_end_s": bp.effective_trade_end_s,
                "end_time_s": bp.end_time_s,
                "start_time_display": format_beijing_display(bp.start_time_s),
                "trade_end_display": format_beijing_display(bp.effective_trade_end_s),
                "end_time_display": format_beijing_display(bp.end_time_s),
                "entry_waves_seconds": cfg.get("entry_waves_seconds", []),
                "shocks": [
                    {
                        "shock_id": s.shock_id,
                        "shock_name": s.shock_name,
                        "trigger_at_s": int(s.trigger_at_s),
                        "end_at_s": int(s.end_at_s),
                        "summary": s.summary,
                    }
                    for s in bp.shocks
                ],
                "agent_count": len(bp.agents),
                "task_count": len(bp.tasks),
                "status": "PAUSED",
                "finished": False,
            }
            mrun = ManagedRun(run_id=run_id, run_dir=run_dir, meta=meta, engine=eng, status="PAUSED")
            idem_commit = (
                {"scope_key": scope_key, "op": "create_run", "key": idempotency_key, "request_hash": req_hash}
                if scope_key is not None
                else None
            )
            with mrun.write_lock:
                resp = self._persist_run_checkpoint(
                    mrun,
                    status="PAUSED",
                    scenarios_cfg=cfg,
                    strategy_params=params,
                    strategy_codes=strategy_codes,
                    idem_commit=idem_commit,
                )

            with self._lock:
                self._runs[run_id] = mrun

            if auto_run:
                self.start_run_background(run_id)
                resp = self.get_run_state(run_id)
            if scope_key is not None:
                # Best-effort standalone copy in .idem_receipts for fast lookup; authoritative receipt is already in g000001!
                try:
                    self._store_durable_standalone_idem(
                        scope_key, op="create_run", key=idempotency_key or "", req_hash=req_hash, response=resp
                    )
                except Exception:
                    pass
                self._finish_idem_slot(scope_key, slot, response=resp)
            return resp
        except BaseException as exc:
            if scope_key is not None:
                self._finish_idem_slot(scope_key, slot, error=exc)
            raise

    def _read_jsonl(self, path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        out = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def _load_run_from_disk(self, run_id: str) -> ManagedRun:
        run_dir = self.sim_runs_dir / run_id
        cur_ptr_file = run_dir / "current.json"
        if cur_ptr_file.exists():
            # Verified generational load: meta, summary, live_book, receipts, and ALL JSONL logs strictly from ONE confirmed generation!
            gen_dir, ptr, ckpt, meta, cached, parsed_logs, idem_receipts = self._read_active_generation_checkpoint(
                run_dir, expected_run_id=run_id
            )
            assert gen_dir is not None and ptr is not None and ckpt is not None and meta is not None
            raw_status = ckpt.get("status") or meta.get("status") or ("COMPLETED" if meta.get("finished") else "PAUSED")
            if raw_status == "RUNNING":
                raw_status = "COMPLETED" if meta.get("finished") else "PAUSED"
            # Older checkpoint versions (e.g. v0.3.2 / v0.4.0) stay readable in LEGACY_READONLY
            is_current_ckpt_ver = (ckpt.get("checkpoint_version") == CHECKPOINT_VERSION) and (ckpt.get("engine_version") == ENGINE_VERSION)
            if not is_current_ckpt_ver and raw_status != "COMPLETED":
                raw_status = "LEGACY_READONLY"
            meta["status"] = raw_status
            saved_book = ckpt.get("live_book") or {}
            return ManagedRun(
                run_id=run_id,
                run_dir=run_dir,
                generation=int(ptr.get("generation", 1)),
                meta=meta,
                engine=None,
                status=raw_status,
                live_book=saved_book,
                summary=cached,
                has_v031_checkpoint=is_current_ckpt_ver,
                events_snapshot=parsed_logs.get("sim_events.jsonl", []),
                decisions_snapshot=parsed_logs.get("decisions.jsonl", []),
                tasks_snapshot=parsed_logs.get("tasks.jsonl", []),
                receipts_snapshot=parsed_logs.get("receipts.jsonl", []),
                idem_receipts_snapshot=deepcopy(idem_receipts),
            )

        # Legacy read-only path (v0.3 / v0.3.1 runs without generational current.json)
        meta_file = run_dir / "meta.json"
        if not meta_file.exists():
            raise NotFoundError("SIM_RUN_NOT_FOUND", f"未找到仿真运行记录: {run_id}")

        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        summary_file = run_dir / "summary.json"
        cached = json.loads(summary_file.read_text(encoding="utf-8")) if summary_file.exists() else None

        ckpt_file = run_dir / "checkpoint.json"
        ckpt: dict[str, Any] = {}
        if ckpt_file.exists():
            try:
                ckpt = json.loads(ckpt_file.read_text(encoding="utf-8"))
            except Exception:
                ckpt = {}

        raw_status = ckpt.get("status") or meta.get("status") or ("COMPLETED" if meta.get("finished") else "PAUSED")
        if raw_status == "RUNNING":
            raw_status = "COMPLETED" if meta.get("finished") else "PAUSED"
        if raw_status != "COMPLETED":
            raw_status = "LEGACY_READONLY"

        meta["status"] = raw_status
        saved_book = ckpt.get("live_book") or {
            "sim_time_s": meta.get("sim_time_s", meta.get("end_time_s")),
            "sim_time_display": meta.get("sim_time_display", ""),
            "buyers_count": 0,
            "sellers_count": 0,
            "total_frozen_fen": 0,
            "open_asks_count": 0,
            "open_bids_count": 0,
            "pending_settlements_count": 0,
            "asks_by_expiry": {},
            "open_bids": [],
            "pending_settlements": [],
        }

        return ManagedRun(
            run_id=run_id,
            run_dir=run_dir,
            generation=0,
            meta=meta,
            engine=None,
            status=raw_status,
            live_book=saved_book,
            summary=cached,
            has_v031_checkpoint=False,
            events_snapshot=self._read_jsonl(run_dir / "sim_events.jsonl"),
            decisions_snapshot=self._read_jsonl(run_dir / "decisions.jsonl"),
            tasks_snapshot=self._read_jsonl(run_dir / "tasks.jsonl"),
            receipts_snapshot=self._read_jsonl(run_dir / "receipts.jsonl"),
        )

    def _get_or_load_run(self, run_id: str) -> ManagedRun:
        """Single-flight per-run_id loader: concurrent cache misses build strictly ONE authoritative ManagedRun."""
        with self._lock:
            existing = self._runs.get(run_id)
            if existing is not None:
                return existing
            load_lock = self._run_load_locks.setdefault(run_id, threading.Lock())

        with load_lock:
            with self._lock:
                existing = self._runs.get(run_id)
                if existing is not None:
                    return existing
            mrun = self._load_run_from_disk(run_id)
            with self._lock:
                self._runs[run_id] = mrun
            return mrun

    def _ensure_engine_for_resume(self, mrun: ManagedRun) -> SimulationEngine:
        """Reconstruct deterministic engine in an ISOLATED temp DB, verify ALL config/state digests, THEN swap safely."""
        if mrun.engine is not None:
            return mrun.engine

        if not (mrun.run_dir / "current.json").exists():
            raise ConflictError(
                "LEGACY_READONLY_RUN",
                "该历史仿真缺少 v0.4.0 可验证分代检查点（current.json），仅支持只读查看，禁止静默续算",
            )

        _, ptr, ckpt, _, _, _, _ = self._read_active_generation_checkpoint(mrun.run_dir, expected_run_id=mrun.run_id)
        assert ptr is not None and ckpt is not None

        if ckpt.get("checkpoint_version") != CHECKPOINT_VERSION:
            raise ConflictError(
                "CHECKPOINT_VERSION_MISMATCH",
                f"检查点版本不兼容：saved={ckpt.get('checkpoint_version')} current={CHECKPOINT_VERSION}",
            )
        if ckpt.get("engine_version") != ENGINE_VERSION:
            raise ConflictError(
                "ENGINE_VERSION_MISMATCH",
                f"引擎版本不兼容：saved={ckpt.get('engine_version')} current={ENGINE_VERSION}",
            )
        if ckpt.get("run_id") != mrun.run_id:
            raise ConflictError("RUN_ID_MISMATCH", f"检查点 run_id 不一致：{ckpt.get('run_id')} != {mrun.run_id}")

        cur_fp = compute_code_fingerprint()
        if ckpt.get("code_fingerprint") != cur_fp:
            raise ConflictError(
                "CODE_FINGERPRINT_MISMATCH",
                "仿真内核或策略代码指纹已变化，拒绝续跑旧检查点（原数据已保留，请新建运行）",
            )

        cfg = ckpt.get("scenarios_config")
        params = ckpt.get("strategy_params")
        if not isinstance(cfg, dict) or not isinstance(params, dict):
            raise ConflictError("CORRUPT_CHECKPOINT", "检查点缺少冻结的 scenarios_config 或 strategy_params")
        if canonical_sha256(cfg) != ckpt.get("scenarios_config_digest"):
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "检查点 scenarios_config 摘要不匹配（已保留原数据）")
        if canonical_sha256(params) != ckpt.get("strategy_params_digest"):
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "检查点 strategy_params 摘要不匹配（已保留原数据）")

        bp = generate_world_blueprint(
            preset=ckpt["preset"],
            shock_name=ckpt["shock_name"],
            master_seed=int(ckpt["master_seed"]),
            config=cfg,
            market_mode=str(cfg.get("market_mode") or mrun.meta.get("market_mode") or "LEGACY"),
        )
        if bp.input_digest != ckpt.get("input_digest"):
            raise ConflictError(
                "INPUT_DIGEST_MISMATCH",
                f"恢复输入摘要不一致：expected={ckpt.get('input_digest')} actual={bp.input_digest}",
            )

        strategy_codes = ckpt.get("strategy_codes") or {}
        strategies: dict[str, Any] = {}
        for a in bp.agents:
            code = strategy_codes.get(a.agent_id)
            if not code:
                raise ConflictError("MISSING_STRATEGY_MAP", f"检查点缺少主体 {a.agent_id} 的策略映射")
            strategies[a.agent_id] = build_strategy(code)

        # Build & verify in isolated temp directory FIRST — NEVER touch existing sim.db/WAL before verification passes!
        tmp_dir = mrun.run_dir / f".resume_tmp_{uuid.uuid4().hex[:8]}"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_db = tmp_dir / "sim.db"
        eng: SimulationEngine | None = None
        try:
            eng = SimulationEngine(
                db_path=tmp_db,
                blueprint=bp,
                strategies=strategies,
                strategy_params=params,
                record_snapshots=True,
                snapshot_interval_s=1800,
            )
            target_events = int(ckpt["events_processed"])
            while not eng._finished and eng._events_processed < target_events:
                step = eng.step_next_event()
                if step["finished"]:
                    break

            target_sim_s = int(ckpt["confirmed_sim_time_s"])
            if eng._current_s < target_sim_s:
                eng.advance_empty_gap_to(target_sim_s)

            # Strict verification of exact clock, event cursor, state_digest (covering strategy_params!), and result_digest!
            actual_state_digest = eng.compute_state_digest()
            actual_summary = eng.summarize(expect_drained=eng._finished)
            diffs: list[str] = []
            if eng._events_processed != target_events:
                diffs.append(f"events_processed={eng._events_processed}!={target_events}")
            if eng._current_s != target_sim_s:
                diffs.append(f"sim_time_s={eng._current_s}!={target_sim_s}")
            if actual_state_digest != ckpt.get("state_digest"):
                diffs.append(f"state_digest={actual_state_digest[:12]}!={str(ckpt.get('state_digest'))[:12]}")
            if actual_state_digest != ptr.get("state_digest"):
                diffs.append(f"ptr.state_digest={actual_state_digest[:12]}!={str(ptr.get('state_digest'))[:12]}")
            if ckpt.get("result_digest") and actual_summary["result_digest"] != ckpt["result_digest"]:
                diffs.append(f"result_digest={actual_summary['result_digest'][:12]}!={str(ckpt['result_digest'])[:12]}")
            if diffs:
                raise ConflictError(
                    "CHECKPOINT_VERIFICATION_FAILED",
                    f"检查点恢复核验失败，已保留原数据：{'; '.join(diffs)}",
                )

            # Verification passed! Atomically promote verified DB to run_dir/sim.db and rebind handle cleanly.
            eng.close()
            final_db = mrun.run_dir / "sim.db"
            for sidecar in (Path(f"{final_db}-wal"), Path(f"{final_db}-shm")):
                if sidecar.exists():
                    sidecar.unlink()
            os.replace(str(tmp_db), str(final_db))
            shutil.rmtree(tmp_dir, ignore_errors=True)

            eng.db_path = final_db
            eng.service.db.db_path = final_db
            eng.service.db._persistent_conn = eng.service.db.connect()
            mrun.engine = eng
            return eng
        except Exception:
            if eng is not None:
                try:
                    eng.close()
                except Exception:
                    pass
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise

    def list_runs(self) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        with self._lock:
            for rid, mrun in self._runs.items():
                with mrun.state_lock:
                    seen[rid] = dict(mrun.meta)
        for p in sorted(self.sim_runs_dir.iterdir(), reverse=True):
            if not p.is_dir() or p.name.startswith("."):
                continue
            if p.name in seen:
                continue
            cur_f = p / "current.json"
            mf = p / "meta.json"
            if cur_f.exists():
                try:
                    _, _, _, m, _, _, _ = self._read_active_generation_checkpoint(p, expected_run_id=p.name)
                    if m is not None:
                        if m.get("status") == "RUNNING":
                            m["status"] = "COMPLETED" if m.get("finished") else "PAUSED"
                        seen[p.name] = dict(m)
                except Exception as exc:
                    seen[p.name] = {
                        "run_id": p.name,
                        "status": "CORRUPT",
                        "error_message": str(exc),
                    }
                continue
            if mf.exists():
                try:
                    m = json.loads(mf.read_text(encoding="utf-8"))
                    if m.get("status") == "RUNNING":
                        m["status"] = "COMPLETED" if m.get("finished") else "PAUSED"
                    seen[p.name] = m
                except Exception:
                    continue
        return sorted(seen.values(), key=lambda x: x.get("run_id", ""), reverse=True)[:50]

    def get_run_state(self, run_id: str) -> dict[str, Any]:
        """Non-blocking consistent read-only state snapshot (NEVER contends with worker write_lock or SQLite!)."""
        mrun = self._get_or_load_run(run_id)
        with mrun.state_lock:
            return {
                "meta": dict(mrun.meta),
                "status": mrun.status,
                "error_message": mrun.error_message,
                "snapshot_generation": int(mrun.generation),
                "snapshot_is_live_interim": bool(mrun.snapshot_is_live_interim),
                "has_v031_checkpoint": bool(mrun.has_v031_checkpoint),
                "live_book": deepcopy(mrun.live_book),
                "summary": deepcopy(mrun.summary),
            }

    def step_run(self, run_id: str, steps: int = 1, *, idempotency_key: str | None = None) -> dict[str, Any]:
        payload = {"run_id": run_id, "steps": int(steps)}
        mrun = self._get_or_load_run(run_id)
        steps = max(1, min(200, int(steps)))
        scope_key = self._idem_scope_key("step_run", idempotency_key, run_id) if idempotency_key else None
        req_hash = canonical_sha256(payload)
        slot: _InFlightIdem | None = None
        if scope_key is not None:
            replay, slot = self._acquire_idem_slot(scope_key, req_hash, mrun=mrun)
            if replay is not None:
                return replay

        try:
            with mrun.state_lock:
                if mrun.status == "RUNNING":
                    raise ConflictError("RUN_IN_PROGRESS", "仿真正在后台运行，请先暂停后再单步执行")
                if mrun.status == "LEGACY_READONLY":
                    raise ConflictError("LEGACY_READONLY_RUN", "旧版仿真仅支持只读查看")

            if not mrun.write_lock.acquire(blocking=False):
                raise ConflictError("RUN_IN_PROGRESS", "仿真当前有并发写操作正在执行，请稍后再试")
            try:
                if scope_key is not None:
                    replay_locked = self._lookup_committed_idem(scope_key, req_hash, mrun=mrun)
                    if replay_locked is not None:
                        self._finish_idem_slot(scope_key, slot, response=replay_locked)
                        return replay_locked
                eng = self._ensure_engine_for_resume(mrun)
                for _ in range(steps):
                    last_res = eng.step_next_event()
                    if last_res.get("finished"):
                        break
                new_status = "COMPLETED" if eng._finished else "PAUSED"
                idem_commit = (
                    {"scope_key": scope_key, "op": "step_run", "key": idempotency_key, "request_hash": req_hash}
                    if scope_key is not None
                    else None
                )
                resp = self._persist_run_checkpoint(mrun, status=new_status, idem_commit=idem_commit)
                if eng._finished:
                    eng.close()
                    mrun.engine = None
            except Exception:
                self._reload_confirmed_generation_into_mrun(mrun)
                raise
            finally:
                mrun.write_lock.release()
            if scope_key is not None:
                self._finish_idem_slot(scope_key, slot, response=resp)
            return resp
        except BaseException as exc:
            if scope_key is not None:
                self._finish_idem_slot(scope_key, slot, error=exc)
            raise

    def advance_run(
        self,
        run_id: str,
        *,
        delta_minutes: int | None = None,
        target_s: int | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = {"run_id": run_id, "delta_minutes": delta_minutes, "target_s": target_s}
        mrun = self._get_or_load_run(run_id)
        scope_key = self._idem_scope_key("advance_run", idempotency_key, run_id) if idempotency_key else None
        req_hash = canonical_sha256(payload)
        slot: _InFlightIdem | None = None
        if scope_key is not None:
            replay, slot = self._acquire_idem_slot(scope_key, req_hash, mrun=mrun)
            if replay is not None:
                return replay

        try:
            with mrun.state_lock:
                if mrun.status == "RUNNING":
                    raise ConflictError("RUN_IN_PROGRESS", "仿真正在后台运行，请先暂停后再快进")
                if mrun.status == "LEGACY_READONLY":
                    raise ConflictError("LEGACY_READONLY_RUN", "旧版仿真仅支持只读查看")

            if not mrun.write_lock.acquire(blocking=False):
                raise ConflictError("RUN_IN_PROGRESS", "仿真当前有并发写操作正在执行，请稍后再试")
            try:
                if scope_key is not None:
                    replay_locked = self._lookup_committed_idem(scope_key, req_hash, mrun=mrun)
                    if replay_locked is not None:
                        self._finish_idem_slot(scope_key, slot, response=replay_locked)
                        return replay_locked
                eng = self._ensure_engine_for_resume(mrun)
                if target_s is None:
                    dm = int(delta_minutes or 30)
                    if dm <= 0:
                        raise ValidationError("INVALID_DELTA", "快进分钟数必须为正整数")
                    target_s = eng._current_s + dm * 60
                eng.advance_to(int(target_s))
                if eng._next_event_timestamp(None)[0] is None:
                    eng._ensure_exchange_clock(eng._current_s)
                    eng._finished = True
                new_status = "COMPLETED" if eng._finished else "PAUSED"
                idem_commit = (
                    {"scope_key": scope_key, "op": "advance_run", "key": idempotency_key, "request_hash": req_hash}
                    if scope_key is not None
                    else None
                )
                resp = self._persist_run_checkpoint(mrun, status=new_status, idem_commit=idem_commit)
                if eng._finished:
                    eng.close()
                    mrun.engine = None
            except Exception:
                self._reload_confirmed_generation_into_mrun(mrun)
                raise
            finally:
                mrun.write_lock.release()
            if scope_key is not None:
                self._finish_idem_slot(scope_key, slot, response=resp)
            return resp
        except BaseException as exc:
            if scope_key is not None:
                self._finish_idem_slot(scope_key, slot, error=exc)
            raise

    def start_run_background(self, run_id: str) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        with mrun.state_lock:
            if mrun.status == "COMPLETED":
                return self.get_run_state(run_id)
            if mrun.status == "RUNNING":
                return {"run_id": run_id, "status": "RUNNING", "meta": dict(mrun.meta)}
            if mrun.status == "LEGACY_READONLY":
                raise ConflictError("LEGACY_READONLY_RUN", "旧版仿真仅支持只读查看")

        if not mrun.write_lock.acquire(blocking=False):
            with mrun.state_lock:
                if mrun.status == "RUNNING":
                    return {"run_id": run_id, "status": "RUNNING", "meta": dict(mrun.meta)}
                raise ConflictError("RUN_IN_PROGRESS", "仿真当前正有并发写操作执行，不能虚报 RUNNING，请稍后重试")

        try:
            eng = self._ensure_engine_for_resume(mrun)
            mrun.pause_event.clear()
            mrun.stopped_event.clear()
            with mrun.state_lock:
                mrun.status = "RUNNING"
                mrun.meta["status"] = "RUNNING"
                mrun.snapshot_is_live_interim = True
        except Exception:
            mrun.stopped_event.set()
            mrun.write_lock.release()
            raise

        def _worker() -> None:
            last_pub = time.monotonic()
            steps_since_pub = 0

            def _on_step(e: SimulationEngine) -> None:
                nonlocal last_pub, steps_since_pub
                steps_since_pub += 1
                now_m = time.monotonic()
                with self._lock:
                    hook = self._step_hook
                if steps_since_pub >= 12 or (now_m - last_pub) >= 0.06 or hook is not None:
                    self._publish_live_snapshot(
                        mrun,
                        status="RUNNING",
                        include_full_summary=False,
                        is_interim=True,
                    )
                    steps_since_pub = 0
                    last_pub = now_m
                if hook is not None:
                    hook(run_id, int(e._events_processed))

            try:
                res = eng.run_to_end(should_pause=mrun.pause_event.is_set, on_step=_on_step)
                final_status = "PAUSED" if res.get("paused") else "COMPLETED"
                self._persist_run_checkpoint(mrun, status=final_status)
                if eng._finished:
                    eng.close()
                    mrun.engine = None
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                # Pre-commit failure in background worker: roll back uncommitted engine & restore last confirmed generation!
                self._reload_confirmed_generation_into_mrun(mrun)
                with mrun.state_lock:
                    mrun.error_message = err_msg
                    mrun.meta["last_error"] = err_msg
                    mrun.snapshot_is_live_interim = False
            finally:
                mrun.stopped_event.set()
                mrun.write_lock.release()

        th = threading.Thread(target=_worker, name=f"sim-{run_id[:16]}", daemon=True)
        mrun.worker_thread = th
        th.start()
        with mrun.state_lock:
            return {"run_id": run_id, "status": "RUNNING", "meta": dict(mrun.meta)}

    def pause_run(self, run_id: str) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        mrun.pause_event.set()
        stopped = mrun.stopped_event.wait(timeout=10.0)
        if not stopped:
            raise ConflictError("PAUSE_TIMEOUT", "等待后台仿真在事件边界安全停稳超时")
        state = self.get_run_state(run_id)
        if state["status"] == "RUNNING":
            raise ConflictError("PAUSE_FAILED", "暂停请求未能使后台运行退出 RUNNING 状态")
        return state

    def get_run_events(
        self,
        run_id: str,
        *,
        stream: str = "events",
        agent_id: str = "",
        kind: str = "",
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Non-blocking paginated event read from published snapshots (NEVER contends with worker write_lock)."""
        mrun = self._get_or_load_run(run_id)
        offset = max(0, int(offset))
        limit = max(1, min(200, int(limit)))

        with mrun.state_lock:
            if stream == "decisions":
                rows = list(mrun.decisions_snapshot)
            elif stream == "tasks":
                rows = list(mrun.tasks_snapshot)
            elif stream == "receipts":
                rows = list(mrun.receipts_snapshot)
            elif stream == "trades":
                rows = list((mrun.summary or {}).get("trades", []))
            else:
                rows = list(mrun.events_snapshot)

        if agent_id:
            rows = [
                r
                for r in rows
                if r.get("agent_id") == agent_id
                or r.get("buyer_user_id") == agent_id
                or r.get("seller_user_id") == agent_id
            ]
        if kind:
            rows = [r for r in rows if r.get("kind") == kind or r.get("action") == kind or r.get("status") == kind]

        total = len(rows)
        page = rows[offset : offset + limit]
        return {
            "run_id": run_id,
            "stream": stream,
            "total": total,
            "offset": offset,
            "limit": limit,
            "items": page,
        }

    def get_agent_detail(self, run_id: str, agent_id: str) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        with mrun.state_lock:
            gen = int(mrun.generation)
            meta = dict(mrun.meta)
            summary = deepcopy(mrun.summary) or {}
            decisions_all = list(mrun.decisions_snapshot)
            tasks_all = list(mrun.tasks_snapshot)
        agent_row = next((a for a in summary.get("agents", []) if a["agent_id"] == agent_id), None)
        if agent_row is None:
            raise NotFoundError("AGENT_NOT_FOUND", f"仿真运行 {run_id} 中未找到主体 {agent_id}")

        decisions = [r for r in decisions_all if r.get("agent_id") == agent_id][:200]
        tasks = [r for r in tasks_all if r.get("agent_id") == agent_id][:200]
        trades = [
            r
            for r in summary.get("trades", [])
            if r.get("buyer_user_id") == agent_id or r.get("seller_user_id") == agent_id
        ][:200]
        return {
            "run_id": run_id,
            "snapshot_generation": gen,
            "input_digest": meta.get("input_digest"),
            "meta": meta,
            "agent": agent_row,
            "decisions": decisions,
            "tasks": tasks,
            "trades": trades,
        }

    def compare_agent_strategies(
        self, run_id: str, agent_id: str, strategies_to_compare: list[str] | None = None
    ) -> dict[str, Any]:
        """Re-run the run's EXACT frozen world & strategy_map replacing ONLY agent_id (zero state carry-over)."""
        mrun = self._get_or_load_run(run_id)
        with mrun.state_lock:
            meta = dict(mrun.meta)

        ckpt: dict[str, Any] | None = None
        if (mrun.run_dir / "current.json").exists():
            _, _, ckpt, _, _, _, _ = self._read_active_generation_checkpoint(mrun.run_dir, expected_run_id=mrun.run_id)
        elif (mrun.run_dir / "checkpoint.json").exists():
            ckpt = json.loads((mrun.run_dir / "checkpoint.json").read_text(encoding="utf-8"))
        if ckpt:
            cfg = ckpt["scenarios_config"]
            params = ckpt["strategy_params"]
            base_codes = dict(ckpt.get("strategy_codes") or {})
        else:
            cfg = load_scenarios_config()
            params = load_strategy_params()
            base_codes = dict(meta.get("strategy_codes") or {})

        mmode = str((cfg.get("market_mode") if isinstance(cfg, dict) else None) or meta.get("market_mode") or "LEGACY").upper()
        bp = generate_world_blueprint(
            preset=meta["preset"],
            shock_name=meta["shock_name"],
            master_seed=int(meta["master_seed"]),
            config=cfg,
            market_mode=mmode,
        )
        target_agent = next((a for a in bp.agents if a.agent_id == agent_id), None)
        if target_agent is None:
            raise NotFoundError("AGENT_NOT_FOUND", f"未找到主体 {agent_id}")

        if not strategies_to_compare:
            if mmode == "DYNAMIC":
                strategies_to_compare = (
                    ["B0", "B1_4H", "B2", "B3", "B3_SHORT", "B4", "B4_STATIC", "B4_2H", "B4_1H"]
                    if target_agent.side == "BUYER"
                    else ["S0", "S2", "S2_D60", "S3", "S4", "S4_NOBOOK"]
                )
            else:
                strategies_to_compare = ["B0", "B1", "B2", "B3"] if target_agent.side == "BUYER" else ["S0", "S1", "S2", "S3"]

        # Reconstruct full baseline strategy codes preserving any custom strategy on OTHER agents!
        full_base_codes: dict[str, str] = {}
        for a in bp.agents:
            if a.agent_id in base_codes:
                full_base_codes[a.agent_id] = base_codes[a.agent_id]
            elif meta.get("target_agent_id") == a.agent_id and meta.get("target_strategy"):
                full_base_codes[a.agent_id] = str(meta["target_strategy"])
            else:
                full_base_codes[a.agent_id] = str(meta["buyer_strategy"] if a.side == "BUYER" else meta["seller_strategy"])

        rows: list[dict[str, Any]] = []
        for code in strategies_to_compare:
            arm_codes = dict(full_base_codes)
            arm_codes[agent_id] = code
            strats = {aid: build_strategy(sc) for aid, sc in arm_codes.items()}
            with tempfile.TemporaryDirectory(prefix="tokenx_cmp_") as td:
                eng = SimulationEngine(
                    db_path=Path(td) / "cmp.db",
                    blueprint=bp,
                    strategies=strats,
                    strategy_params=params,
                    record_snapshots=False,
                )
                try:
                    summ = eng.run_to_end()
                    arow = next(a for a in summ["agents"] if a["agent_id"] == agent_id)
                    rows.append(
                        {
                            "strategy": code,
                            "strategy_map": arm_codes,
                            "agent": arow,
                            "market_welfare_fen": summ["welfare_fen"],
                            "result_digest": summ["result_digest"],
                            "decisions_sample": [
                                d for d in eng.decision_records if d["agent_id"] == agent_id and d["action"] != "NOOP"
                            ][:20],
                        }
                    )
                finally:
                    eng.close()

        baseline = rows[0]["agent"]["net_utility_fen"] if rows else 0
        for r in rows:
            r["diff_vs_first_fen"] = int(r["agent"]["net_utility_fen"]) - int(baseline)

        return {
            "synthetic_data": True,
            "engine_version": ENGINE_VERSION,
            "run_id": run_id,
            "agent_id": agent_id,
            "side": target_agent.side,
            "preset": meta["preset"],
            "shock_name": meta["shock_name"],
            "master_seed": int(meta["master_seed"]),
            "input_digest": bp.input_digest,
            "comparisons": rows,
        }

    def export_run_bundle(self, run_id: str, *, preview_limit: int = 200) -> dict[str, Any]:
        """Atomically capture ONE immutable confirmed/live snapshot of meta, book, summary, and ALL event lists."""
        mrun = self._get_or_load_run(run_id)
        lim = max(1, min(10000, int(preview_limit)))
        with mrun.state_lock:
            gen = int(mrun.generation)
            status = str(mrun.status)
            is_interim = bool(mrun.snapshot_is_live_interim)
            meta = dict(mrun.meta)
            live_book = deepcopy(mrun.live_book)
            summary = deepcopy(mrun.summary)
            decisions_all = deepcopy(mrun.decisions_snapshot)
            tasks_all = deepcopy(mrun.tasks_snapshot)
            events_all = deepcopy(mrun.events_snapshot)
            receipts_all = deepcopy(mrun.receipts_snapshot)

        with self._lock:
            ehook = self._export_hook
        if ehook is not None:
            # Invoked AFTER atomic snapshot capture so concurrent advances cannot tear this bundle!
            ehook(run_id, gen)

        dec_prev = decisions_all[:lim]
        tsk_prev = tasks_all[:lim]
        evt_prev = events_all[:lim]
        rcp_prev = receipts_all[:lim]
        return {
            "synthetic_data": True,
            "engine_version": meta.get("engine_version", ENGINE_VERSION),
            "snapshot_generation": gen,
            "status": status,
            "snapshot_is_live_interim": is_interim,
            "persisted_state_confirmed": not is_interim,
            "preview_limit": lim,
            "preview_truncation": {
                "decisions_total": len(decisions_all),
                "decisions_returned": len(dec_prev),
                "decisions_truncated": len(decisions_all) > len(dec_prev),
                "tasks_total": len(tasks_all),
                "tasks_returned": len(tsk_prev),
                "tasks_truncated": len(tasks_all) > len(tsk_prev),
                "events_total": len(events_all),
                "events_returned": len(evt_prev),
                "events_truncated": len(events_all) > len(evt_prev),
                "receipts_total": len(receipts_all),
                "receipts_returned": len(rcp_prev),
                "receipts_truncated": len(receipts_all) > len(rcp_prev),
            },
            "meta": meta,
            "live_book": live_book,
            "summary": summary,
            "decisions_preview": dec_prev,
            "tasks_preview": tsk_prev,
            "events_preview": evt_prev,
            "receipts_preview": rcp_prev,
        }

    # ------------------------------------------------------------------
    # Paired Experiments (Backtests) — Atomic Job Registry & Commit-Bound Idempotency (v0.4.2)
    # ------------------------------------------------------------------
    def _exp_job_file(self, batch_id: str) -> Path:
        return self._exp_jobs_dir / f"job_{_sha256_text(batch_id)[:24]}.json"

    def _serialize_experiment_job(self, mex: ManagedExperiment) -> dict[str, Any]:
        try:
            rel_dir = str(mex.batch_dir.relative_to(self.backtests_dir))
        except ValueError:
            rel_dir = mex.batch_id
        return {
            "registry_version": EXPERIMENT_REGISTRY_VERSION,
            "engine_version": ENGINE_VERSION,
            "process_model": self.PROCESS_MODEL,
            "scope_key": mex.scope_key,
            "op": "create_experiment",
            "idempotency_key": mex.idempotency_key,
            "request_hash": mex.request_hash,
            "batch_id": mex.batch_id,
            "batch_dir": rel_dir,
            "plan_digest": mex.plan_digest,
            "total_jobs_planned": int(mex.total_jobs_planned),
            "accepted": bool(mex.accepted),
            "status": mex.status,
            "attempt_no": int(mex.attempt_no),
            "worker_token": mex.worker_token,
            "error_code": mex.error_code,
            "error_message": mex.error_message,
            "created_at_utc": mex.created_at_utc,
            "updated_at_utc": mex.updated_at_utc,
            "params": deepcopy(mex.params),
            "meta": deepcopy(mex.meta),
        }

    def _persist_experiment_job(self, mex: ManagedExperiment) -> None:
        mex.updated_at_utc = _utc_now_iso()
        self._exp_jobs_dir.mkdir(parents=True, exist_ok=True)
        payload = self._serialize_experiment_job(mex)
        atomic_write_text(self._exp_job_file(mex.batch_id), json.dumps(payload, ensure_ascii=False, indent=2))

    def _is_disk_batch_complete(
        self, batch_dir: Path, *, expected_batch_id: str | None = None
    ) -> tuple[bool, dict[str, Any] | None, dict[str, Any] | None]:
        """Strictly verify whether a batch directory has published complete manifest + summary + declared files."""
        mf_path = batch_dir / "manifest.json"
        sf_path = batch_dir / "summary.json"
        rf_path = batch_dir / "runs.csv"
        if not mf_path.exists() or not sf_path.exists() or not rf_path.exists():
            return False, None, None
        try:
            manifest = _strict_json_loads(mf_path.read_text(encoding="utf-8"))
            summary = _strict_json_loads(sf_path.read_text(encoding="utf-8"))
        except Exception:
            return False, None, None
        if not isinstance(manifest, dict) or not isinstance(summary, dict):
            return False, None, None
        if expected_batch_id is not None and manifest.get("batch_id") not in (None, expected_batch_id):
            return False, manifest, summary
        if manifest.get("validation_ok") is False:
            return False, manifest, summary
        if "completed_jobs" in manifest and "total_jobs" in manifest:
            if int(manifest["completed_jobs"]) != int(manifest["total_jobs"]):
                return False, manifest, summary
        if int(manifest.get("failed_jobs", 0)) != 0:
            return False, manifest, summary
        declared_files = manifest.get("files")
        if isinstance(declared_files, list):
            for fname in declared_files:
                if not (batch_dir / str(fname)).exists():
                    return False, manifest, summary
        return True, manifest, summary

    def _read_batch_progress_summary(self, batch_dir: Path, total_jobs_planned: int = 0) -> dict[str, Any] | None:
        progress_f = batch_dir / "progress.json"
        if progress_f.exists():
            try:
                raw_p = _strict_json_loads(progress_f.read_text(encoding="utf-8"))
                if isinstance(raw_p, dict):
                    return {
                        "total_jobs": int(raw_p.get("total_jobs", total_jobs_planned)),
                        "completed_count": int(raw_p.get("completed_count", 0)),
                        "failed_count": int(raw_p.get("failed_count", 0)),
                        "has_checkpoint": True,
                    }
            except Exception:
                return {
                    "total_jobs": int(total_jobs_planned),
                    "completed_count": 0,
                    "failed_count": 0,
                    "has_checkpoint": True,
                    "checkpoint_corrupt": True,
                }
        if total_jobs_planned > 0:
            return {
                "total_jobs": int(total_jobs_planned),
                "completed_count": 0,
                "failed_count": 0,
                "has_checkpoint": False,
            }
        return None

    def _reconcile_experiment_on_cold_load(self, mex: ManagedExperiment) -> bool:
        """Reconcile a persisted experiment job against disk state after process restart. Returns True if mutated."""
        complete, _, _ = self._is_disk_batch_complete(mex.batch_dir, expected_batch_id=mex.batch_id)
        if mex.status in ("ACCEPTED", "RUNNING"):
            if complete:
                mex.status = "COMPLETED"
                mex.error_code = ""
                mex.error_message = ""
                return True
            has_prog = (mex.batch_dir / "progress.json").exists()
            mex.status = "INTERRUPTED"
            if mex.status and has_prog:
                mex.error_code = "PROCESS_RESTARTED_MID_BATCH"
                mex.error_message = "服务重启时回测尚未完成（已落盘断点，可按同一幂等键核验后安全续跑）"
            else:
                mex.error_code = "PROCESS_RESTARTED_BEFORE_FIRST_CHECKPOINT"
                mex.error_message = "服务重启时任务尚未写入首个断点（可按同一幂等键安全重新派发同一批次）"
            return True
        if mex.status == "DISPATCH_FAILED":
            if complete:
                mex.status = "COMPLETED"
                mex.error_code = ""
                mex.error_message = ""
                return True
            return False
        if mex.status == "COMPLETED" and not complete:
            mex.status = "FAILED"
            mex.error_code = "MISSING_COMPLETED_ARTIFACTS"
            mex.error_message = "已标记完成的批次缺少完整的 manifest.json / summary.json / 产物文件"
            return True
        return False

    def _load_and_reconcile_experiment_jobs(self) -> None:
        if not self._exp_jobs_dir.exists():
            return
        for fp in sorted(self._exp_jobs_dir.glob("job_*.json")):
            try:
                raw = _strict_json_loads(fp.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or not raw.get("batch_id"):
                    continue
                bid = str(raw["batch_id"])
                rel_dir = str(raw.get("batch_dir") or bid)
                bdir = self.backtests_dir / rel_dir
                mex = ManagedExperiment(
                    batch_id=bid,
                    batch_dir=bdir,
                    scope_key=raw.get("scope_key"),
                    idempotency_key=raw.get("idempotency_key"),
                    request_hash=str(raw.get("request_hash") or ""),
                    plan_digest=str(raw.get("plan_digest") or ""),
                    total_jobs_planned=int(raw.get("total_jobs_planned", 0)),
                    accepted=bool(raw.get("accepted", True)),
                    status=str(raw.get("status") or "INTERRUPTED"),
                    attempt_no=int(raw.get("attempt_no", 1)),
                    worker_token=str(raw.get("worker_token") or ""),
                    error_code=str(raw.get("error_code") or ""),
                    error_message=str(raw.get("error_message") or ""),
                    created_at_utc=str(raw.get("created_at_utc") or ""),
                    updated_at_utc=str(raw.get("updated_at_utc") or ""),
                    params=dict(raw.get("params") or {}),
                    meta=dict(raw.get("meta") or {}),
                    worker_thread=None,
                )
                if self._reconcile_experiment_on_cold_load(mex):
                    self._persist_experiment_job(mex)
                self._experiments[bid] = mex
                if mex.scope_key:
                    self._exp_jobs_by_scope[mex.scope_key] = bid
            except Exception:
                continue

    def _resolve_experiment_plan(
        self,
        *,
        mode: str,
        market_mode: str | None,
        preset: str,
        shocks: list[str] | None,
        seeds: list[int] | None,
        experiments: list[str] | None,
        batch_id: str,
    ) -> dict[str, Any]:
        if mode not in VALID_EXPERIMENT_MODES:
            raise ValidationError("INVALID_MODE", f"未知回测模式: {mode}")
        eff_mmode = str(
            market_mode or ("DYNAMIC" if (mode.startswith("dynamic") or mode.startswith("group_")) else "LEGACY")
        ).strip().upper()
        if eff_mmode not in ("LEGACY", "DYNAMIC"):
            raise ValidationError("INVALID_MARKET_MODE", f"未知市场模式: {eff_mmode}")
        cfg = load_scenarios_config(eff_mmode)
        sp_cfg = load_strategy_params(eff_mmode)
        if preset not in cfg["presets"]:
            raise ValidationError("INVALID_PRESET", f"未知市场规模: {preset}")

        if shocks is None:
            if mode in ("primary", "legacy_b1_4h", "legacy_base_2001_2120", "dynamic_val", "group_b_ablation", "group_e_supplement"):
                resolved_shocks = ["BASE"]
            elif mode in ("group_d_shift", "quick", "dynamic_quick"):
                resolved_shocks = ["BASE", "SELLER_RETURN"]
            else:
                resolved_shocks = list(ALL_SHOCKS)
        else:
            resolved_shocks = [str(s) for s in shocks]
        if not resolved_shocks or len(set(resolved_shocks)) != len(resolved_shocks):
            raise ValidationError("INVALID_SHOCK", f"冲击场景列表为空或存在重复: {resolved_shocks}")
        for sh in resolved_shocks:
            if sh not in cfg["shocks"]:
                raise ValidationError("INVALID_SHOCK", f"未知冲击: {sh}")

        if seeds is None:
            if mode in ("quick", "dynamic_quick"):
                resolved_seeds = [int(s) for s in sp_cfg.get("dev_seeds", [7, 11, 23])]
            elif mode == "legacy_base_2001_2120":
                resolved_seeds = list(range(2001, 2121))
            elif mode in ("dynamic_val", "group_b_ablation"):
                s0 = int(sp_cfg.get("validation_seeds_start", 3001))
                cnt = int(sp_cfg.get("validation_seeds_count", 120))
                resolved_seeds = list(range(s0, s0 + cnt))
            elif mode == "group_c_oos":
                resolved_seeds = list(range(4001, 4121))
            elif mode in ("group_d_shift", "group_e_supplement"):
                resolved_seeds = list(range(5001, 5065))
            else:
                s0 = int(sp_cfg.get("eval_seeds_start", 1001))
                cnt = int(sp_cfg.get("eval_seeds_count", 30))
                resolved_seeds = list(range(s0, s0 + cnt))
        else:
            resolved_seeds = [int(s) for s in seeds]
        if not resolved_seeds or len(set(resolved_seeds)) != len(resolved_seeds):
            raise ValidationError("INVALID_SEEDS", f"种子列表为空或存在重复: {resolved_seeds}")

        if experiments is None:
            if mode == "primary":
                resolved_exps = ["primary"]
            elif mode == "legacy_b1_4h":
                resolved_exps = ["b1_4h_only"]
            elif mode == "legacy_base_2001_2120":
                resolved_exps = ["legacy_4arm"]
            elif mode == "group_b_ablation":
                resolved_exps = ["group_b_5arm"]
            elif mode == "group_c_oos":
                resolved_exps = ["group_c_10arm"]
            elif mode == "group_d_shift":
                resolved_exps = ["group_d_36job"]
            elif mode == "group_e_supplement":
                resolved_exps = ["group_e_9job"]
            elif mode in ("dynamic_quick", "dynamic_full", "dynamic_val") or eff_mmode == "DYNAMIC":
                resolved_exps = ["dynamic_17"]
            else:
                resolved_exps = ["single_buyer", "single_seller", "market_wide"]
        else:
            resolved_exps = [str(e) for e in experiments]
        if not resolved_exps or len(set(resolved_exps)) != len(resolved_exps):
            raise ValidationError("INVALID_EXPERIMENTS", f"实验列表为空或存在重复: {resolved_exps}")

        include_ablations = mode in ("full", "dynamic_quick", "dynamic_full", "dynamic_val")
        batch_dir = self.backtests_dir / batch_id
        jobs, _ = build_experiment_jobs(
            mode=mode,
            preset=preset,
            shocks=resolved_shocks,
            seeds=resolved_seeds,
            experiments=resolved_exps,
            include_ablations=include_ablations,
            out_dir=batch_dir,
            scenarios_cfg=cfg,
            market_mode=eff_mmode,
        )
        if not jobs:
            raise ValidationError("EMPTY_PLAN", "该回测配置生成了 0 个计划作业，拒绝受理")
        planned_keys = sorted(j.run_key for j in jobs)
        plan_digest = canonical_sha256(
            {
                "engine_version": ENGINE_VERSION,
                "mode": mode,
                "market_mode": eff_mmode,
                "preset": preset,
                "shocks": resolved_shocks,
                "seeds": resolved_seeds,
                "experiments": resolved_exps,
                "include_ablations": include_ablations,
                "scenarios_config_digest": canonical_sha256(cfg),
                "strategy_params_digest": canonical_sha256(sp_cfg),
                "planned_run_keys": planned_keys,
            }
        )
        return {
            "mode": mode,
            "market_mode": eff_mmode,
            "preset": preset,
            "shocks": resolved_shocks,
            "seeds": resolved_seeds,
            "experiments": resolved_exps,
            "include_ablations": include_ablations,
            "max_workers": 1,
            "total_jobs_planned": len(planned_keys),
            "plan_digest": plan_digest,
        }

    def _discover_disk_batches(self) -> dict[str, tuple[Path, dict[str, Any], bool]]:
        """Discover top-level and 1-level nested suite batch dirs (read-only).

        Returns bid -> (path, meta, is_complete). NEVER labels an incomplete directory as COMPLETED!
        """
        found: dict[str, tuple[Path, dict[str, Any], bool]] = {}
        if not self.backtests_dir.exists():
            return found
        for p in sorted(self.backtests_dir.iterdir(), reverse=True):
            if not p.is_dir() or p.name.startswith("."):
                continue
            mf = p / "manifest.json"
            pf = p / "progress.json"
            if mf.exists() or pf.exists():
                complete, m_obj, _ = self._is_disk_batch_complete(p)
                m = dict(m_obj) if isinstance(m_obj, dict) else {"batch_id": p.name}
                bid = str(m.get("batch_id") or p.name)
                found[p.name] = (p, m, complete)
                if bid != p.name and bid not in found:
                    found[bid] = (p, m, complete)
                continue
            # Also scan 1-level nested suite directories (e.g. v040/v041/v042 suite sub-batches)
            suite_meta: dict[str, Any] = {}
            smf = p / "suite_manifest.json"
            if smf.exists():
                try:
                    suite_meta = _strict_json_loads(smf.read_text(encoding="utf-8"))
                except Exception:
                    suite_meta = {}
            suite_batches_meta = suite_meta.get("batches") if isinstance(suite_meta.get("batches"), dict) else {}
            suite_states = suite_meta.get("batch_states") if isinstance(suite_meta.get("batch_states"), dict) else {}
            for sub in sorted(p.iterdir()):
                if not sub.is_dir() or sub.name.startswith(".") or sub.name in ("analysis", "samples"):
                    continue
                sub_mf = sub / "manifest.json"
                sub_pf = sub / "progress.json"
                if not sub_mf.exists() and not sub_pf.exists():
                    continue
                complete, m_obj, _ = self._is_disk_batch_complete(sub)
                m = dict(m_obj) if isinstance(m_obj, dict) else {"batch_id": f"{p.name}-{sub.name}"}
                b_info = suite_batches_meta.get(sub.name) if isinstance(suite_batches_meta, dict) else None
                b_state = suite_states.get(sub.name) if isinstance(suite_states, dict) else None
                if isinstance(b_info, dict) and b_info.get("group"):
                    m["suite_group"] = b_info["group"]
                elif isinstance(b_state, dict) and b_state.get("group"):
                    m["suite_group"] = b_state["group"]
                m["suite_root"] = p.name
                m["suite_slot"] = sub.name
                if m.get("suite_group") == "E" or sub.name == "group_e_supplement":
                    m["exploratory"] = True
                bid = str(m.get("batch_id") or f"{p.name}-{sub.name}")
                found[bid] = (sub, m, complete)
        return found

    def _build_experiment_summary_item(self, mex: ManagedExperiment) -> dict[str, Any]:
        complete, manifest_disk, _ = self._is_disk_batch_complete(mex.batch_dir, expected_batch_id=mex.batch_id)
        eff_status = mex.status
        if eff_status == "COMPLETED" and not complete:
            eff_status = "FAILED"
        export_ready = bool(eff_status == "COMPLETED" and complete)
        base_meta = dict(manifest_disk) if (complete and isinstance(manifest_disk, dict)) else dict(mex.meta)
        prog = self._read_batch_progress_summary(mex.batch_dir, mex.total_jobs_planned)
        return {
            **base_meta,
            "batch_id": mex.batch_id,
            "accepted": bool(mex.accepted),
            "status": eff_status,
            "attempt_no": int(mex.attempt_no),
            "plan_digest": mex.plan_digest,
            "total_jobs_planned": int(mex.total_jobs_planned),
            "error_code": mex.error_code,
            "error_message": mex.error_message,
            "export_ready": export_ready,
            "progress": prog,
            "exploratory": bool(base_meta.get("exploratory") or mex.params.get("mode") == "group_e_supplement"),
        }

    def list_experiments(self) -> list[dict[str, Any]]:
        items: dict[str, dict[str, Any]] = {}
        seen_paths: set[Path] = set()
        with self._lock:
            exps = list(self._experiments.values())
        for mex in exps:
            items[mex.batch_id] = self._build_experiment_summary_item(mex)
            try:
                seen_paths.add(mex.batch_dir.resolve())
            except Exception:
                pass
        for bid, (bpath, m, is_complete) in self._discover_disk_batches().items():
            rp = bpath.resolve()
            if rp in seen_paths:
                continue
            seen_paths.add(rp)
            key = str(m.get("batch_id") or bid)
            if key not in items:
                prog = self._read_batch_progress_summary(bpath, int(m.get("total_jobs", 0) or 0))
                items[key] = {
                    **m,
                    "batch_id": key,
                    "accepted": True,
                    "status": "COMPLETED" if is_complete else "INCOMPLETE",
                    "attempt_no": 1,
                    "error_code": "" if is_complete else "INCOMPLETE_DIRECTORY",
                    "error_message": "" if is_complete else "批次目录未发布完整 manifest.json / summary.json，不可视为成功",
                    "export_ready": bool(is_complete),
                    "progress": prog,
                    "read_only": True,
                }
        return sorted(items.values(), key=lambda x: x.get("batch_id", ""), reverse=True)

    def get_experiment(self, batch_id: str) -> dict[str, Any]:
        with self._lock:
            mex = self._experiments.get(batch_id)

        if mex is not None:
            complete, manifest_disk, summary_disk = self._is_disk_batch_complete(
                mex.batch_dir, expected_batch_id=mex.batch_id
            )
            with self._lock:
                status = mex.status
                err_code = mex.error_code
                err_msg = mex.error_message
                attempt_no = int(mex.attempt_no)
                accepted = bool(mex.accepted)
                plan_digest = mex.plan_digest
                total_planned = int(mex.total_jobs_planned)
                meta_copy = dict(mex.meta)
                batch_dir = mex.batch_dir
                is_exploratory = bool(meta_copy.get("exploratory") or mex.params.get("mode") == "group_e_supplement")
            if status == "COMPLETED" and not complete:
                status = "FAILED"
                err_code = "MISSING_COMPLETED_ARTIFACTS"
                err_msg = "批次已标记完成但缺少完整的 manifest.json / summary.json"
            export_ready = bool(status == "COMPLETED" and complete)
            progress = self._read_batch_progress_summary(batch_dir, total_planned)
            report_f = batch_dir / "report.md"
            report_md = report_f.read_text(encoding="utf-8") if (complete and report_f.exists()) else ""
            manifest = manifest_disk if (complete and manifest_disk is not None) else meta_copy
            summary = summary_disk if complete else None
            return {
                "synthetic_data": True,
                "batch_id": batch_id,
                "accepted": accepted,
                "status": status,
                "attempt_no": attempt_no,
                "plan_digest": plan_digest,
                "total_jobs_planned": total_planned,
                "error_code": err_code,
                "error_message": err_msg,
                "export_ready": export_ready,
                "exploratory": is_exploratory,
                "progress": progress,
                "manifest": manifest,
                "summary": summary,
                "report_md": report_md,
            }

        # Disk-only historical/read-only batch lookup
        discovered = self._discover_disk_batches()
        if batch_id in discovered:
            batch_dir, disk_meta, is_complete = discovered[batch_id]
        else:
            cand = self.backtests_dir / batch_id
            if not cand.exists() or not cand.is_dir():
                raise NotFoundError("EXPERIMENT_NOT_FOUND", f"未找到配对回测批次: {batch_id}")
            is_complete, m_obj, _ = self._is_disk_batch_complete(cand)
            disk_meta = dict(m_obj) if isinstance(m_obj, dict) else {"batch_id": batch_id}
            batch_dir = cand

        _, manifest_disk, summary_disk = self._is_disk_batch_complete(batch_dir)
        status = "COMPLETED" if is_complete else "INCOMPLETE"
        err_code = "" if is_complete else "INCOMPLETE_DIRECTORY"
        err_msg = "" if is_complete else "批次目录未发布完整 manifest.json / summary.json，不可视为成功"
        progress = self._read_batch_progress_summary(batch_dir, int(disk_meta.get("total_jobs", 0) or 0))
        report_f = batch_dir / "report.md"
        report_md = report_f.read_text(encoding="utf-8") if (is_complete and report_f.exists()) else ""
        return {
            "synthetic_data": True,
            "batch_id": batch_id,
            "accepted": True,
            "status": status,
            "attempt_no": 1,
            "plan_digest": str((manifest_disk or {}).get("config_digest") or ""),
            "total_jobs_planned": int((manifest_disk or disk_meta).get("total_jobs", 0) or 0),
            "error_code": err_code,
            "error_message": err_msg,
            "export_ready": bool(is_complete),
            "exploratory": bool(disk_meta.get("exploratory") or disk_meta.get("suite_group") == "E"),
            "progress": progress,
            "manifest": manifest_disk if manifest_disk is not None else disk_meta,
            "summary": summary_disk if is_complete else None,
            "report_md": report_md,
            "read_only": True,
        }

    def _build_experiment_action_response(self, mex: ManagedExperiment, *, replayed: bool = False) -> dict[str, Any]:
        complete, _, _ = self._is_disk_batch_complete(mex.batch_dir, expected_batch_id=mex.batch_id)
        eff_status = mex.status
        if eff_status == "COMPLETED" and not complete:
            eff_status = "FAILED"
        return {
            "batch_id": mex.batch_id,
            "accepted": bool(mex.accepted),
            "status": eff_status,
            "attempt_no": int(mex.attempt_no),
            "plan_digest": mex.plan_digest,
            "total_jobs_planned": int(mex.total_jobs_planned),
            "mode": mex.params.get("mode", ""),
            "market_mode": mex.params.get("market_mode", ""),
            "preset": mex.params.get("preset", ""),
            "engine_version": ENGINE_VERSION,
            "error_code": mex.error_code,
            "error_message": mex.error_message,
            "export_ready": bool(eff_status == "COMPLETED" and complete),
            "replayed": bool(replayed),
        }

    def _prepare_experiment_recovery_mode(self, mex: ManagedExperiment) -> tuple[bool, bool]:
        """Inspect batch_dir strictly read-only to decide (already_complete, use_resume).

        - Complete on disk -> (True, False)
        - progress.json exists -> validate_batch_resume_readonly(); valid -> (False, True), corrupt -> mark FAILED & raise!
        - No progress.json and dir absent/empty -> (False, False) (fresh start, NEVER via resume=True!)
        - No progress.json but dir has stray/corrupt files -> mark FAILED & raise!
        """
        complete, _, _ = self._is_disk_batch_complete(mex.batch_dir, expected_batch_id=mex.batch_id)
        if complete:
            return True, False
        prog_file = mex.batch_dir / "progress.json"
        if prog_file.exists():
            try:
                validate_batch_resume_readonly(
                    mode=str(mex.params["mode"]),
                    out_dir=mex.batch_dir,
                    preset=str(mex.params["preset"]),
                    shocks=list(mex.params["shocks"]),
                    seeds=[int(s) for s in mex.params["seeds"]],
                    experiments=list(mex.params["experiments"]),
                    include_ablations=bool(mex.params.get("include_ablations", False)),
                    market_mode=str(mex.params["market_mode"]),
                    require_completed=False,
                )
            except Exception as exc:
                with self._lock:
                    mex.status = "FAILED"
                    mex.error_code = "CORRUPT_CHECKPOINT"
                    mex.error_message = str(exc)
                    self._persist_experiment_job(mex)
                raise ConflictError("CORRUPT_CHECKPOINT", f"批次 {mex.batch_id} 已有断点损坏，拒绝恢复或覆盖：{exc}") from exc
            return False, True

        if mex.batch_dir.exists():
            stray = [p.name for p in mex.batch_dir.iterdir() if not p.name.startswith(".")]
            if stray:
                msg = f"批次 {mex.batch_id} 目录缺少 progress.json 但存在残留文件 {stray[:5]}，拒绝覆盖或静默新跑"
                with self._lock:
                    mex.status = "FAILED"
                    mex.error_code = "CORRUPT_PARTIAL_DIR"
                    mex.error_message = msg
                    self._persist_experiment_job(mex)
                raise ConflictError("CORRUPT_PARTIAL_DIR", msg)
        return False, False

    def _cleanup_legacy_exp_idem(self, scope_key: str) -> None:
        self._legacy_exp_idem.pop(scope_key, None)
        df = self._durable_idem_file(scope_key)
        if df.exists():
            try:
                df.unlink()
            except Exception:
                pass
        self._save_idem_best_effort()

    def start_experiment_background(
        self,
        *,
        mode: str = "quick",
        market_mode: str | None = None,
        preset: str = "demo",
        shocks: list[str] | None = None,
        seeds: list[int] | None = None,
        experiments: list[str] | None = None,
        batch_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        req_bid = _validate_batch_id(batch_id) if batch_id is not None else None
        eff_mmode = str(
            market_mode or ("DYNAMIC" if (mode.startswith("dynamic") or mode.startswith("group_")) else "LEGACY")
        ).strip().upper()
        payload = {
            "mode": mode,
            "market_mode": eff_mmode,
            "preset": preset,
            "shocks": list(shocks) if shocks is not None else None,
            "seeds": [int(s) for s in seeds] if seeds is not None else None,
            "experiments": list(experiments) if experiments is not None else None,
            "batch_id": req_bid,
        }
        req_hash = canonical_sha256(payload)
        scope_key = self._idem_scope_key("create_experiment", idempotency_key) if idempotency_key else None

        # Pre-validate parameters & build immutable plan digest BEFORE acquiring/writing anything
        provisional_bid = req_bid or f"BT-{int(time.time())}-{uuid.uuid4().hex[:6]}-{mode}-{preset}"
        plan = self._resolve_experiment_plan(
            mode=mode,
            market_mode=eff_mmode,
            preset=preset,
            shocks=shocks,
            seeds=seeds,
            experiments=experiments,
            batch_id=provisional_bid,
        )

        # Single-flight per-scope serialization so concurrent same-key requests spawn AT MOST ONE worker!
        slot: _InFlightIdem | None = None
        if scope_key is not None:
            while True:
                with self._lock:
                    inflight = self._exp_inflight.get(scope_key)
                    if inflight is None:
                        slot = _InFlightIdem(request_hash=req_hash)
                        self._exp_inflight[scope_key] = slot
                        break
                    if inflight.request_hash != req_hash:
                        raise ConflictError("IDEMPOTENCY_CONFLICT", "相同 Idempotency-Key 正在以不同回测参数执行")
                finished = inflight.done_event.wait(timeout=30.0)
                if not finished:
                    raise ConflictError("IDEMPOTENCY_IN_PROGRESS", "相同 Idempotency-Key 的回测派发正在进行中，请稍后重试")
                if inflight.response is not None:
                    return deepcopy(inflight.response)
                if inflight.error is not None:
                    raise inflight.error

        def _finish_slot(*, response: dict[str, Any] | None = None, error: BaseException | None = None) -> None:
            if scope_key is None or slot is None:
                return
            with self._lock:
                slot.response = deepcopy(response) if response is not None else None
                slot.error = error
                if self._exp_inflight.get(scope_key) is slot:
                    self._exp_inflight.pop(scope_key, None)
                slot.done_event.set()

        try:
            mex: ManagedExperiment | None = None
            use_resume = False
            need_dispatch = False
            my_token = ""

            with self._lock:
                existing_bid = self._exp_jobs_by_scope.get(scope_key) if scope_key is not None else None
                if existing_bid is not None and existing_bid in self._experiments:
                    mex = self._experiments[existing_bid]
                    if mex.request_hash != req_hash:
                        raise ConflictError("IDEMPOTENCY_CONFLICT", "相同 Idempotency-Key 携带了不同的回测请求参数")
                    # Live worker already active -> reuse without launching 2nd worker!
                    if mex.status in ("ACCEPTED", "RUNNING") and mex.worker_thread is not None and mex.worker_thread.is_alive():
                        resp = self._build_experiment_action_response(mex, replayed=True)
                        _finish_slot(response=resp)
                        return resp
                    # Check if already completed on disk
                    if mex.status == "COMPLETED":
                        complete, _, _ = self._is_disk_batch_complete(mex.batch_dir, expected_batch_id=mex.batch_id)
                        if complete:
                            resp = self._build_experiment_action_response(mex, replayed=True)
                            _finish_slot(response=resp)
                            return resp
                        mex.status = "FAILED"
                        mex.error_code = "MISSING_COMPLETED_ARTIFACTS"
                        mex.error_message = "已标记完成的批次缺少完整的 manifest.json / summary.json"
                        self._persist_experiment_job(mex)
                        raise ConflictError("MISSING_COMPLETED_ARTIFACTS", mex.error_message)
                    if mex.status == "FAILED":
                        if mex.error_code in ("CORRUPT_CHECKPOINT", "CORRUPT_PARTIAL_DIR", "MISSING_COMPLETED_ARTIFACTS"):
                            raise ConflictError(mex.error_code, mex.error_message)
                        resp = self._build_experiment_action_response(mex, replayed=True)
                        _finish_slot(response=resp)
                        return resp
                    # Recoverable: DISPATCH_FAILED | INTERRUPTED | dead-worker RUNNING/ACCEPTED
                    need_dispatch = True

                elif scope_key is not None and scope_key in self._legacy_exp_idem:
                    # Migrate legacy v0.4.1 orphaned/stale create_experiment receipt into atomic .experiment_jobs registry!
                    leg = self._legacy_exp_idem[scope_key]
                    if leg.get("request_hash") != req_hash:
                        raise ConflictError("IDEMPOTENCY_CONFLICT", "相同 Idempotency-Key 与历史回测凭据参数冲突")
                    leg_bid = str((leg.get("response") or {}).get("batch_id") or req_bid or provisional_bid)
                    leg_bid = _validate_batch_id(leg_bid)
                    if leg_bid in self._experiments and self._experiments[leg_bid].scope_key != scope_key:
                        raise ConflictError("BATCH_ID_CONFLICT", f"批次 {leg_bid} 已被其他幂等键占用")
                    now_utc = _utc_now_iso()
                    mex = ManagedExperiment(
                        batch_id=leg_bid,
                        batch_dir=self.backtests_dir / leg_bid,
                        scope_key=scope_key,
                        idempotency_key=idempotency_key,
                        request_hash=req_hash,
                        plan_digest=plan["plan_digest"],
                        total_jobs_planned=int(plan["total_jobs_planned"]),
                        accepted=True,
                        status="INTERRUPTED",
                        attempt_no=1,
                        worker_token="",
                        error_code="LEGACY_ORPHANED_RECEIPT",
                        error_message="已从旧版孤立回执迁移至原子任务登记表并核验恢复",
                        created_at_utc=now_utc,
                        updated_at_utc=now_utc,
                        params={k: plan[k] for k in ("mode", "market_mode", "preset", "shocks", "seeds", "experiments", "include_ablations", "max_workers")},
                        meta={
                            "batch_id": leg_bid,
                            "engine_version": ENGINE_VERSION,
                            "market_mode": plan["market_mode"],
                            "mode": plan["mode"],
                            "preset": plan["preset"],
                            "shocks": list(plan["shocks"]),
                            "seeds": list(plan["seeds"]),
                            "exploratory": plan["mode"] == "group_e_supplement",
                        },
                    )
                    self._experiments[leg_bid] = mex
                    self._exp_jobs_by_scope[scope_key] = leg_bid
                    self._persist_experiment_job(mex)
                    self._cleanup_legacy_exp_idem(scope_key)
                    need_dispatch = True

                else:
                    # Brand-new logical batch: enforce strict batch_id & directory collision guard!
                    bid = req_bid or provisional_bid
                    if bid in self._experiments:
                        raise ConflictError("BATCH_ID_CONFLICT", f"批次 {bid} 已被其他请求占用，拒绝覆盖")
                    batch_dir = self.backtests_dir / bid
                    if batch_dir.exists():
                        existing_entries = [p.name for p in batch_dir.iterdir() if not p.name.startswith(".")]
                        if existing_entries:
                            raise ConflictError("BATCH_ID_CONFLICT", f"批次目录 {bid} 已存在非空产物，拒绝覆盖已有结果")
                    if bid in self._discover_disk_batches():
                        raise ConflictError("BATCH_ID_CONFLICT", f"批次 {bid} 已存在于历史产物目录中，拒绝覆盖")

                    now_utc = _utc_now_iso()
                    my_token = uuid.uuid4().hex
                    mex = ManagedExperiment(
                        batch_id=bid,
                        batch_dir=batch_dir,
                        scope_key=scope_key,
                        idempotency_key=idempotency_key,
                        request_hash=req_hash,
                        plan_digest=plan["plan_digest"],
                        total_jobs_planned=int(plan["total_jobs_planned"]),
                        accepted=True,
                        status="ACCEPTED",
                        attempt_no=1,
                        worker_token=my_token,
                        error_code="",
                        error_message="",
                        created_at_utc=now_utc,
                        updated_at_utc=now_utc,
                        params={k: plan[k] for k in ("mode", "market_mode", "preset", "shocks", "seeds", "experiments", "include_ablations", "max_workers")},
                        meta={
                            "batch_id": bid,
                            "engine_version": ENGINE_VERSION,
                            "market_mode": plan["market_mode"],
                            "mode": plan["mode"],
                            "preset": plan["preset"],
                            "shocks": list(plan["shocks"]),
                            "seeds": list(plan["seeds"]),
                            "exploratory": plan["mode"] == "group_e_supplement",
                        },
                    )
                    # SINGLE ATOMIC COMMIT POINT: binds job recovery record + idempotency key in one atomic file!
                    self._persist_experiment_job(mex)
                    self._experiments[bid] = mex
                    if scope_key is not None:
                        self._exp_jobs_by_scope[scope_key] = bid
                    use_resume = False
                    need_dispatch = True

            assert mex is not None
            if need_dispatch and not my_token:
                # Recovery path: strictly inspect disk read-only BEFORE bumping attempt_no or touching batch_dir!
                already_done, use_resume = self._prepare_experiment_recovery_mode(mex)
                if already_done:
                    with self._lock:
                        mex.status = "COMPLETED"
                        mex.error_code = ""
                        mex.error_message = ""
                        self._persist_experiment_job(mex)
                        resp = self._build_experiment_action_response(mex, replayed=True)
                    _finish_slot(response=resp)
                    return resp
                with self._lock:
                    mex.attempt_no += 1
                    my_token = uuid.uuid4().hex
                    mex.worker_token = my_token
                    mex.status = "ACCEPTED"
                    mex.error_code = ""
                    mex.error_message = ""
                    self._persist_experiment_job(mex)

            attempt_no = int(mex.attempt_no)
            bid = mex.batch_id
            batch_dir = mex.batch_dir
            run_params = deepcopy(mex.params)
            started_event = threading.Event()

            with self._lock:
                ehook_pre = self._exp_hook
            if ehook_pre is not None:
                ehook_pre("before_dispatch", bid, attempt_no, my_token)

            def _worker(expected_token: str = my_token, expected_attempt: int = attempt_no, resume_flag: bool = use_resume) -> None:
                with self._lock:
                    ehook = self._exp_hook
                if ehook is not None:
                    ehook("before_worker_running", bid, expected_attempt, expected_token)
                with self._lock:
                    if mex.worker_token != expected_token:
                        started_event.set()
                        return
                    mex.status = "RUNNING"
                    mex.error_code = ""
                    mex.error_message = ""
                    self._persist_experiment_job(mex)
                started_event.set()
                try:
                    with self._lock:
                        ehook2 = self._exp_hook
                    if ehook2 is not None:
                        ehook2("after_worker_running", bid, expected_attempt, expected_token)
                    run_backtest_batch(
                        batch_id=bid,
                        mode=str(run_params["mode"]),
                        market_mode=str(run_params["market_mode"]),
                        out_dir=batch_dir,
                        preset=str(run_params["preset"]),
                        shocks=list(run_params["shocks"]),
                        seeds=[int(s) for s in run_params["seeds"]],
                        experiments=list(run_params["experiments"]),
                        include_ablations=bool(run_params.get("include_ablations", False)),
                        max_workers=int(run_params.get("max_workers", 1)),
                        resume=resume_flag,
                        allow_overwrite=False,
                    )
                    with self._lock:
                        ehook3 = self._exp_hook
                    if ehook3 is not None:
                        ehook3("before_terminal_commit", bid, expected_attempt, expected_token)
                    with self._lock:
                        # Stale worker guard: ignore delayed write-backs from superseded attempts!
                        if mex.worker_token != expected_token:
                            return
                        mex.status = "COMPLETED"
                        mex.error_code = ""
                        mex.error_message = ""
                        self._persist_experiment_job(mex)
                except Exception as exc:
                    with self._lock:
                        ehook4 = self._exp_hook
                    if ehook4 is not None:
                        try:
                            ehook4("before_failed_commit", bid, expected_attempt, expected_token)
                        except Exception:
                            pass
                    with self._lock:
                        if mex.worker_token != expected_token:
                            return
                        mex.status = "FAILED"
                        mex.error_code = type(exc).__name__
                        mex.error_message = f"{type(exc).__name__}: {exc}"
                        self._persist_experiment_job(mex)

            th = threading.Thread(target=_worker, name=f"bt-{bid[:16]}-a{attempt_no}", daemon=True)
            with self._lock:
                mex.worker_thread = th
            try:
                th.start()
            except BaseException as start_exc:
                with self._lock:
                    if mex.worker_token == my_token:
                        mex.status = "DISPATCH_FAILED"
                        mex.error_code = "WORKER_DISPATCH_FAILED"
                        mex.error_message = f"{type(start_exc).__name__}: {start_exc}"
                        mex.worker_thread = None
                        self._persist_experiment_job(mex)
                _finish_slot(error=start_exc)
                raise

            # Wait briefly for worker takeover so returned status reflects true RUNNING (or fast terminal) state!
            started_event.wait(timeout=10.0)
            with self._lock:
                resp = self._build_experiment_action_response(mex, replayed=False)
            _finish_slot(response=resp)
            return resp
        except BaseException as exc:
            _finish_slot(error=exc)
            raise


def build_sim_routes(
    sim_manager: SimManager,
    parse_json_body: Any,
    resolve_idempotency_key: Any,
    json_response: Any,
) -> list[Route]:
    """Build non-blocking Starlette routes under /api/c2c/sim/*."""

    async def get_options(_request: Request) -> JSONResponse:
        return json_response(200, await run_in_threadpool(sim_manager.get_options))

    async def list_runs(_request: Request) -> JSONResponse:
        return json_response(200, {"runs": await run_in_threadpool(sim_manager.list_runs)})

    async def create_run(request: Request) -> JSONResponse:
        body = await parse_json_body(request)
        idem = resolve_idempotency_key(request, body)
        res = await run_in_threadpool(
            lambda: sim_manager.create_run(
                market_mode=str(body.get("market_mode", "LEGACY")),
                preset=str(body.get("preset", "demo")),
                shock_name=str(body.get("shock_name", "BASE")),
                master_seed=int(body.get("master_seed", 7)),
                buyer_strategy=str(body.get("buyer_strategy", "B2")),
                seller_strategy=str(body.get("seller_strategy", "S2")),
                target_agent_id=body.get("target_agent_id") or None,
                target_strategy=body.get("target_strategy") or None,
                auto_run=bool(body.get("auto_run", False)),
                idempotency_key=idem,
            )
        )
        return json_response(201, res)

    async def get_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        return json_response(200, await run_in_threadpool(sim_manager.get_run_state, run_id))

    async def step_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        body = await parse_json_body(request)
        idem = resolve_idempotency_key(request, body)
        steps = int(body.get("steps", 1))
        return json_response(
            200,
            await run_in_threadpool(lambda: sim_manager.step_run(run_id, steps=steps, idempotency_key=idem)),
        )

    async def advance_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        body = await parse_json_body(request)
        idem = resolve_idempotency_key(request, body)
        dm = body.get("delta_minutes")
        ts = body.get("target_s")
        return json_response(
            200,
            await run_in_threadpool(
                lambda: sim_manager.advance_run(
                    run_id,
                    delta_minutes=int(dm) if dm is not None else None,
                    target_s=int(ts) if ts is not None else None,
                    idempotency_key=idem,
                )
            ),
        )

    async def run_all(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        return json_response(202, await run_in_threadpool(sim_manager.start_run_background, run_id))

    async def pause_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        return json_response(200, await run_in_threadpool(sim_manager.pause_run, run_id))

    async def run_events(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        stream = request.query_params.get("stream", "events")
        agent_id = request.query_params.get("agent_id", "")
        kind = request.query_params.get("kind", "")
        offset = int(request.query_params.get("offset", "0"))
        limit = int(request.query_params.get("limit", "50"))
        return json_response(
            200,
            await run_in_threadpool(
                lambda: sim_manager.get_run_events(
                    run_id, stream=stream, agent_id=agent_id, kind=kind, offset=offset, limit=limit
                )
            ),
        )

    async def agent_detail(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        agent_id = request.path_params["agent_id"]
        return json_response(200, await run_in_threadpool(sim_manager.get_agent_detail, run_id, agent_id))

    async def compare_agent(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        agent_id = request.path_params["agent_id"]
        body = await parse_json_body(request)
        strats = body.get("strategies")
        return json_response(
            200,
            await run_in_threadpool(sim_manager.compare_agent_strategies, run_id, agent_id, strats),
        )

    async def export_run(request: Request) -> Response:
        run_id = request.path_params["run_id"]
        bundle = await run_in_threadpool(sim_manager.export_run_bundle, run_id)
        return JSONResponse(
            bundle,
            status_code=200,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{run_id}.json"',
            },
        )

    async def list_experiments(_request: Request) -> JSONResponse:
        return json_response(200, {"experiments": await run_in_threadpool(sim_manager.list_experiments)})

    async def create_experiment(request: Request) -> JSONResponse:
        body = await parse_json_body(request)
        idem = resolve_idempotency_key(request, body)
        res = await run_in_threadpool(
            lambda: sim_manager.start_experiment_background(
                mode=str(body.get("mode", "quick")),
                market_mode=body.get("market_mode") or None,
                preset=str(body.get("preset", "demo")),
                shocks=body.get("shocks"),
                seeds=[int(s) for s in body["seeds"]] if body.get("seeds") else None,
                experiments=body.get("experiments"),
                batch_id=body.get("batch_id") or None,
                idempotency_key=idem,
            )
        )
        return json_response(202, res)

    async def get_experiment(request: Request) -> JSONResponse:
        batch_id = request.path_params["batch_id"]
        return json_response(200, await run_in_threadpool(sim_manager.get_experiment, batch_id))

    async def export_experiment(request: Request) -> Response:
        batch_id = request.path_params["batch_id"]
        fmt = request.query_params.get("format", "markdown")
        exp = await run_in_threadpool(sim_manager.get_experiment, batch_id)
        if not exp.get("export_ready"):
            raise ConflictError(
                "EXPERIMENT_NOT_READY",
                f"回测批次 {batch_id} 当前状态为 {exp.get('status')}，尚未完成，暂不可导出",
            )
        if fmt == "json":
            return JSONResponse(
                exp,
                status_code=200,
                headers={
                    "Cache-Control": "no-store",
                    "Content-Disposition": f'attachment; filename="{batch_id}_summary.json"',
                },
            )
        return PlainTextResponse(
            exp.get("report_md", ""),
            status_code=200,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{batch_id}_report.md"',
            },
        )

    return [
        Route("/api/c2c/sim/options", get_options, methods=["GET"]),
        Route("/api/c2c/sim/runs", list_runs, methods=["GET"]),
        Route("/api/c2c/sim/runs", create_run, methods=["POST"]),
        Route("/api/c2c/sim/runs/{run_id}", get_run, methods=["GET"]),
        Route("/api/c2c/sim/runs/{run_id}/step", step_run, methods=["POST"]),
        Route("/api/c2c/sim/runs/{run_id}/advance", advance_run, methods=["POST"]),
        Route("/api/c2c/sim/runs/{run_id}/run", run_all, methods=["POST"]),
        Route("/api/c2c/sim/runs/{run_id}/pause", pause_run, methods=["POST"]),
        Route("/api/c2c/sim/runs/{run_id}/events", run_events, methods=["GET"]),
        Route("/api/c2c/sim/runs/{run_id}/agents/{agent_id}", agent_detail, methods=["GET"]),
        Route("/api/c2c/sim/runs/{run_id}/agents/{agent_id}/compare", compare_agent, methods=["POST"]),
        Route("/api/c2c/sim/runs/{run_id}/export", export_run, methods=["GET"]),
        Route("/api/c2c/sim/experiments", list_experiments, methods=["GET"]),
        Route("/api/c2c/sim/experiments", create_experiment, methods=["POST"]),
        Route("/api/c2c/sim/experiments/{batch_id}", get_experiment, methods=["GET"]),
        Route("/api/c2c/sim/experiments/{batch_id}/export", export_experiment, methods=["GET"]),
    ]
