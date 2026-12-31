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
from pathlib import Path
from typing import Any, Callable

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from tokenx.c2c.clock import format_beijing_display
from tokenx.c2c.errors import ConflictError, NotFoundError, ValidationError
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import run_backtest_batch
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

CHECKPOINT_VERSION = "v0.3.2-ckpt-1"
VALID_BUYERS = tuple(BUYER_STRATEGIES)
VALID_SELLERS = tuple(SELLER_STRATEGIES)


def _compute_checkpoint_integrity_digest(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 over all checkpoint fields (excluding checkpoint_integrity_digest)."""
    cleaned = {k: v for k, v in payload.items() if k != "checkpoint_integrity_digest"}
    return canonical_sha256(cleaned)


def _sha256_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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

    def __post_init__(self) -> None:
        self.stopped_event.set()


@dataclass
class ManagedExperiment:
    batch_id: str
    batch_dir: Path
    status: str = "RUNNING"  # RUNNING | COMPLETED | FAILED
    error_message: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    worker_thread: threading.Thread | None = None


class SimManager:
    """Thread-safe controller for isolated simulation runs and background paired backtests."""

    def __init__(self, sim_runs_dir: str | Path, backtests_dir: str | Path) -> None:
        self.sim_runs_dir = Path(sim_runs_dir)
        self.backtests_dir = Path(backtests_dir)
        self.sim_runs_dir.mkdir(parents=True, exist_ok=True)
        self.backtests_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._runs: dict[str, ManagedRun] = {}
        self._run_load_locks: dict[str, threading.Lock] = {}
        self._experiments: dict[str, ManagedExperiment] = {}
        self._step_hook: Callable[[str, int], None] | None = None
        self._idem_path = self.sim_runs_dir / "_idempotency.json"
        self._idem_cache: dict[str, dict[str, Any]] = self._load_idem()

    def set_step_hook(self, hook: Callable[[str, int], None] | None) -> None:
        """Register an optional deterministic test hook invoked on each background worker step."""
        with self._lock:
            self._step_hook = hook

    def close_all(self) -> None:
        """Stop background workers cleanly and close all open SQLite engine handles."""
        with self._lock:
            runs = list(self._runs.values())
        for mrun in runs:
            mrun.pause_event.set()
            if mrun.worker_thread is not None and mrun.worker_thread.is_alive():
                mrun.worker_thread.join(timeout=5.0)
            with mrun.write_lock:
                if mrun.engine is not None:
                    mrun.engine.close()
                    mrun.engine = None

    def _load_idem(self) -> dict[str, dict[str, Any]]:
        if self._idem_path.exists():
            try:
                return json.loads(self._idem_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save_idem(self) -> None:
        atomic_write_text(self._idem_path, json.dumps(self._idem_cache, ensure_ascii=False, indent=2))

    def _check_idem(self, key: str | None, op: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not key:
            return None
        full_key = f"{op}::{key}"
        req_hash = canonical_sha256(payload)
        with self._lock:
            existing = self._idem_cache.get(full_key)
            if existing is None:
                return None
            if existing["request_hash"] != req_hash:
                raise ConflictError("IDEMPOTENCY_CONFLICT", "相同 Idempotency-Key 携带了不同的仿真请求参数")
            return deepcopy(existing["response"])

    def _store_idem(self, key: str | None, op: str, payload: dict[str, Any], response: dict[str, Any]) -> None:
        if not key:
            return
        full_key = f"{op}::{key}"
        req_hash = canonical_sha256(payload)
        with self._lock:
            self._idem_cache[full_key] = {"request_hash": req_hash, "response": deepcopy(response)}
            self._save_idem()

    def get_options(self) -> dict[str, Any]:
        cfg = load_scenarios_config()
        params = load_strategy_params()
        eval_start = int(params.get("eval_seeds_start", 1001))
        eval_count = int(params.get("eval_seeds_count", 30))
        return {
            "synthetic_data": True,
            "engine_version": ENGINE_VERSION,
            "scenario_version": cfg.get("config_version", "sim-scenarios-v1.0"),
            "strategy_params_version": params.get("params_version", "strategy-params-v1.0-frozen"),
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
        }

    def _validate_run_params(
        self,
        *,
        preset: str,
        shock_name: str,
        master_seed: int,
        buyer_strategy: str,
        seller_strategy: str,
        target_agent_id: str | None,
        target_strategy: str | None,
    ) -> None:
        cfg = load_scenarios_config()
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

    def _read_active_generation_checkpoint(self, run_dir: Path) -> tuple[Path | None, dict[str, Any] | None, dict[str, Any] | None]:
        """Resolve verified generational snapshot via atomic current.json pointer (never mixes generations)."""
        cur_ptr_file = run_dir / "current.json"
        if not cur_ptr_file.exists():
            return None, None, None
        try:
            ptr = json.loads(cur_ptr_file.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ConflictError("CORRUPT_CHECKPOINT", f"原子快照清单 current.json 损坏：{exc}") from exc
        if not isinstance(ptr, dict) or not ptr.get("dir"):
            raise ConflictError("CORRUPT_CHECKPOINT", "原子快照清单 current.json 缺少有效 dir 指针")
        gen_dir = run_dir / str(ptr["dir"])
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
        if summ_file.exists() and ptr.get("summary_sha256"):
            summ_raw = summ_file.read_text(encoding="utf-8")
            if _sha256_text(summ_raw) != ptr["summary_sha256"]:
                raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "摘要文件校验和与 current.json 不一致（已保留原数据）")
        try:
            ckpt = json.loads(ckpt_raw)
        except Exception as exc:
            raise ConflictError("CORRUPT_CHECKPOINT", f"检查点 JSON 损坏：{exc}") from exc
        if ckpt.get("checkpoint_integrity_digest") != _compute_checkpoint_integrity_digest(ckpt):
            raise ConflictError("CHECKPOINT_VERIFICATION_FAILED", "检查点内部完整性摘要不匹配（已保留原数据）")
        return gen_dir, ptr, ckpt

    def _persist_run_checkpoint(
        self,
        mrun: ManagedRun,
        *,
        status: str,
        scenarios_cfg: dict[str, Any] | None = None,
        strategy_params: dict[str, Any] | None = None,
        strategy_codes: dict[str, str] | None = None,
        error_message: str = "",
    ) -> None:
        """Persist generational atomic v0.3.2 checkpoint (called ONLY while holding write_lock)."""
        mrun.run_dir.mkdir(parents=True, exist_ok=True)
        meta, live_book, summary = self._publish_live_snapshot(
            mrun,
            status=status,
            include_full_summary=True,
            is_interim=False,
            error_message=error_message,
        )
        eng = mrun.engine
        assert eng is not None
        state_digest = eng.compute_state_digest()
        next_gen = mrun.generation + 1
        meta["state_digest"] = state_digest
        meta["snapshot_generation"] = next_gen
        with mrun.state_lock:
            mrun.meta["state_digest"] = state_digest
            mrun.meta["snapshot_generation"] = next_gen

        # Preserve frozen config & strategy codes from previous confirmed generation if already saved
        existing_ckpt: dict[str, Any] = {}
        try:
            _, _, prev_ck = self._read_active_generation_checkpoint(mrun.run_dir)
            if prev_ck:
                existing_ckpt = prev_ck
        except Exception:
            existing_ckpt = {}

        frozen_sc = scenarios_cfg or existing_ckpt.get("scenarios_config") or load_scenarios_config()
        frozen_sp = strategy_params or existing_ckpt.get("strategy_params") or load_strategy_params()
        frozen_codes = strategy_codes or existing_ckpt.get("strategy_codes") or {}
        code_fp = existing_ckpt.get("code_fingerprint") or compute_code_fingerprint()

        checkpoint_payload: dict[str, Any] = {
            "checkpoint_version": CHECKPOINT_VERSION,
            "snapshot_generation": next_gen,
            "engine_version": ENGINE_VERSION,
            "code_fingerprint": code_fp,
            "run_id": mrun.run_id,
            "status": status,
            "preset": meta["preset"],
            "shock_name": meta["shock_name"],
            "master_seed": int(meta["master_seed"]),
            "input_digest": meta["input_digest"],
            "scenarios_config_digest": canonical_sha256(frozen_sc),
            "strategy_params_digest": canonical_sha256(frozen_sp),
            "confirmed_sim_time_s": int(eng._current_s),
            "confirmed_exchange_s": int(eng._exchange_s),
            "events_processed": int(eng._events_processed),
            "finished": bool(eng._finished),
            "draining": bool(eng._draining),
            "state_digest": state_digest,
            "result_digest": summary["result_digest"] if summary else None,
            "strategy_codes": frozen_codes,
            "scenarios_config": frozen_sc,
            "strategy_params": frozen_sp,
            "live_book": live_book,
        }
        checkpoint_payload["checkpoint_integrity_digest"] = _compute_checkpoint_integrity_digest(checkpoint_payload)

        # Stage complete generation in generations/gXXXXXX/ FIRST; readers NEVER observe partial files!
        gen_rel = f"generations/g{next_gen:06d}"
        gen_dir = mrun.run_dir / gen_rel
        gen_dir.mkdir(parents=True, exist_ok=True)
        eng.export_jsonl_logs(gen_dir)

        summary_text = json.dumps(summary, ensure_ascii=False) if summary is not None else ""
        meta_text = json.dumps(meta, ensure_ascii=False, indent=2)
        ckpt_text = json.dumps(checkpoint_payload, ensure_ascii=False)

        if summary is not None:
            atomic_write_text(gen_dir / "summary.json", summary_text)
        atomic_write_text(gen_dir / "meta.json", meta_text)
        atomic_write_text(gen_dir / "checkpoint.json", ckpt_text)

        # Atomic commit point: publish current.json pointing strictly to the complete generation!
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
            "meta_sha256": _sha256_text(meta_text),
            "summary_sha256": _sha256_text(summary_text) if summary is not None else None,
            "checkpoint_sha256": _sha256_text(ckpt_text),
        }
        atomic_write_text(mrun.run_dir / "current.json", json.dumps(current_manifest, ensure_ascii=False, indent=2))
        mrun.generation = next_gen

        # Update top-level compatibility copies AFTER atomic current.json publish
        eng.export_jsonl_logs(mrun.run_dir)
        if summary is not None:
            atomic_write_text(mrun.run_dir / "summary.json", summary_text)
        atomic_write_text(mrun.run_dir / "meta.json", meta_text)
        atomic_write_text(mrun.run_dir / "checkpoint.json", ckpt_text)

    def create_run(
        self,
        *,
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
        payload = {
            "preset": preset,
            "shock_name": shock_name,
            "master_seed": master_seed,
            "buyer_strategy": buyer_strategy,
            "seller_strategy": seller_strategy,
            "target_agent_id": target_agent_id,
            "target_strategy": target_strategy,
            "auto_run": bool(auto_run),
        }
        replay = self._check_idem(idempotency_key, "create_run", payload)
        if replay is not None:
            return replay

        self._validate_run_params(
            preset=preset,
            shock_name=shock_name,
            master_seed=master_seed,
            buyer_strategy=buyer_strategy,
            seller_strategy=seller_strategy,
            target_agent_id=target_agent_id,
            target_strategy=target_strategy,
        )

        cfg = load_scenarios_config()
        params = load_strategy_params()
        bp = generate_world_blueprint(preset=preset, shock_name=shock_name, master_seed=master_seed, config=cfg)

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
            run_id = f"SIM-{int(time.time())}-{uid}-{preset}-{shock_name}-s{master_seed}"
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
            "end_time_s": bp.end_time_s,
            "start_time_display": format_beijing_display(bp.start_time_s),
            "end_time_display": format_beijing_display(bp.end_time_s),
            "agent_count": len(bp.agents),
            "task_count": len(bp.tasks),
            "status": "PAUSED",
            "finished": False,
        }
        mrun = ManagedRun(run_id=run_id, run_dir=run_dir, meta=meta, engine=eng, status="PAUSED")
        with mrun.write_lock:
            self._persist_run_checkpoint(
                mrun,
                status="PAUSED",
                scenarios_cfg=cfg,
                strategy_params=params,
                strategy_codes=strategy_codes,
            )

        with self._lock:
            self._runs[run_id] = mrun

        if auto_run:
            self.start_run_background(run_id)

        resp = self.get_run_state(run_id)
        self._store_idem(idempotency_key, "create_run", payload, resp)
        return resp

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
            # Verified generational load: meta, summary, live_book, and logs strictly from ONE confirmed generation!
            gen_dir, ptr, ckpt = self._read_active_generation_checkpoint(run_dir)
            assert gen_dir is not None and ptr is not None and ckpt is not None
            meta = json.loads((gen_dir / "meta.json").read_text(encoding="utf-8"))
            summary_file = gen_dir / "summary.json"
            cached = json.loads(summary_file.read_text(encoding="utf-8")) if summary_file.exists() else None
            raw_status = ckpt.get("status") or meta.get("status") or ("COMPLETED" if meta.get("finished") else "PAUSED")
            if raw_status == "RUNNING":
                raw_status = "COMPLETED" if meta.get("finished") else "PAUSED"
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
                has_v031_checkpoint=True,
                events_snapshot=self._read_jsonl(gen_dir / "sim_events.jsonl"),
                decisions_snapshot=self._read_jsonl(gen_dir / "decisions.jsonl"),
                tasks_snapshot=self._read_jsonl(gen_dir / "tasks.jsonl"),
                receipts_snapshot=self._read_jsonl(gen_dir / "receipts.jsonl"),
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
                "该历史仿真缺少 v0.3.2 可验证分代检查点（current.json），仅支持只读查看，禁止静默续算",
            )

        _, ptr, ckpt = self._read_active_generation_checkpoint(mrun.run_dir)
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
                    ptr = json.loads(cur_f.read_text(encoding="utf-8"))
                    g_mf = p / str(ptr["dir"]) / "meta.json"
                    if g_mf.exists():
                        mf = g_mf
                except Exception:
                    pass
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
                "snapshot_is_live_interim": bool(mrun.snapshot_is_live_interim),
                "has_v031_checkpoint": bool(mrun.has_v031_checkpoint),
                "live_book": deepcopy(mrun.live_book),
                "summary": deepcopy(mrun.summary),
            }

    def step_run(self, run_id: str, steps: int = 1) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        steps = max(1, min(200, int(steps)))
        with mrun.state_lock:
            if mrun.status == "RUNNING":
                raise ConflictError("RUN_IN_PROGRESS", "仿真正在后台运行，请先暂停后再单步执行")
            if mrun.status == "LEGACY_READONLY":
                raise ConflictError("LEGACY_READONLY_RUN", "旧版仿真仅支持只读查看")

        if not mrun.write_lock.acquire(blocking=False):
            raise ConflictError("RUN_IN_PROGRESS", "仿真当前有并发写操作正在执行，请稍后再试")
        try:
            eng = self._ensure_engine_for_resume(mrun)
            for _ in range(steps):
                last_res = eng.step_next_event()
                if last_res.get("finished"):
                    break
            new_status = "COMPLETED" if eng._finished else "PAUSED"
            self._persist_run_checkpoint(mrun, status=new_status)
            if eng._finished:
                eng.close()
                mrun.engine = None
        finally:
            mrun.write_lock.release()
        return self.get_run_state(run_id)

    def advance_run(self, run_id: str, *, delta_minutes: int | None = None, target_s: int | None = None) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        with mrun.state_lock:
            if mrun.status == "RUNNING":
                raise ConflictError("RUN_IN_PROGRESS", "仿真正在后台运行，请先暂停后再快进")
            if mrun.status == "LEGACY_READONLY":
                raise ConflictError("LEGACY_READONLY_RUN", "旧版仿真仅支持只读查看")

        if not mrun.write_lock.acquire(blocking=False):
            raise ConflictError("RUN_IN_PROGRESS", "仿真当前有并发写操作正在执行，请稍后再试")
        try:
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
            self._persist_run_checkpoint(mrun, status=new_status)
            if eng._finished:
                eng.close()
                mrun.engine = None
        finally:
            mrun.write_lock.release()
        return self.get_run_state(run_id)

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
                try:
                    self._persist_run_checkpoint(mrun, status="FAILED", error_message=err_msg)
                except Exception:
                    with mrun.state_lock:
                        mrun.status = "FAILED"
                        mrun.error_message = err_msg
                        mrun.meta["status"] = "FAILED"
                        mrun.meta["error_message"] = err_msg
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
        state = self.get_run_state(run_id)
        summary = state["summary"] or {}
        agent_row = next((a for a in summary.get("agents", []) if a["agent_id"] == agent_id), None)
        if agent_row is None:
            raise NotFoundError("AGENT_NOT_FOUND", f"仿真运行 {run_id} 中未找到主体 {agent_id}")

        decisions = self.get_run_events(run_id, stream="decisions", agent_id=agent_id, offset=0, limit=200)["items"]
        tasks = self.get_run_events(run_id, stream="tasks", agent_id=agent_id, offset=0, limit=200)["items"]
        trades = self.get_run_events(run_id, stream="trades", agent_id=agent_id, offset=0, limit=200)["items"]
        return {
            "run_id": run_id,
            "input_digest": state["meta"].get("input_digest"),
            "meta": state["meta"],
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
            _, _, ckpt = self._read_active_generation_checkpoint(mrun.run_dir)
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

        bp = generate_world_blueprint(
            preset=meta["preset"],
            shock_name=meta["shock_name"],
            master_seed=int(meta["master_seed"]),
            config=cfg,
        )
        target_agent = next((a for a in bp.agents if a.agent_id == agent_id), None)
        if target_agent is None:
            raise NotFoundError("AGENT_NOT_FOUND", f"未找到主体 {agent_id}")

        if not strategies_to_compare:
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

    def export_run_bundle(self, run_id: str) -> dict[str, Any]:
        state = self.get_run_state(run_id)
        decisions = self.get_run_events(run_id, stream="decisions", offset=0, limit=200)["items"]
        tasks = self.get_run_events(run_id, stream="tasks", offset=0, limit=200)["items"]
        events = self.get_run_events(run_id, stream="events", offset=0, limit=200)["items"]
        return {
            "synthetic_data": True,
            "engine_version": state["meta"].get("engine_version", "0.3.0"),
            "meta": state["meta"],
            "live_book": state["live_book"],
            "summary": state["summary"],
            "decisions_preview": decisions,
            "tasks_preview": tasks,
            "events_preview": events,
        }

    # ------------------------------------------------------------------
    # Paired Experiments (Backtests)
    # ------------------------------------------------------------------
    def list_experiments(self) -> list[dict[str, Any]]:
        items: dict[str, dict[str, Any]] = {}
        with self._lock:
            for bid, mex in self._experiments.items():
                items[bid] = {
                    "batch_id": bid,
                    "status": mex.status,
                    "error_message": mex.error_message,
                    **mex.meta,
                }
        for p in sorted(self.backtests_dir.iterdir(), reverse=True):
            if not p.is_dir() or p.name.startswith("."):
                continue
            mf = p / "manifest.json"
            if mf.exists() and p.name not in items:
                try:
                    m = json.loads(mf.read_text(encoding="utf-8"))
                    items[p.name] = {"status": "COMPLETED", "error_message": "", **m}
                except Exception:
                    continue
        return sorted(items.values(), key=lambda x: x.get("batch_id", ""), reverse=True)

    def get_experiment(self, batch_id: str) -> dict[str, Any]:
        batch_dir = self.backtests_dir / batch_id
        with self._lock:
            mex = self._experiments.get(batch_id)
        if mex is None and not batch_dir.exists():
            raise NotFoundError("EXPERIMENT_NOT_FOUND", f"未找到配对回测批次: {batch_id}")

        status = mex.status if mex else "COMPLETED"
        err = mex.error_message if mex else ""
        manifest_f = batch_dir / "manifest.json"
        summary_f = batch_dir / "summary.json"
        progress_f = batch_dir / "progress.json"
        report_f = batch_dir / "report.md"

        manifest = json.loads(manifest_f.read_text(encoding="utf-8")) if manifest_f.exists() else (mex.meta if mex else {})
        summary = json.loads(summary_f.read_text(encoding="utf-8")) if summary_f.exists() else None
        progress = None
        if progress_f.exists():
            try:
                raw_p = json.loads(progress_f.read_text(encoding="utf-8"))
                progress = {
                    "total_jobs": raw_p.get("total_jobs", 0),
                    "completed_count": raw_p.get("completed_count", 0),
                    "failed_count": raw_p.get("failed_count", 0),
                }
            except Exception:
                progress = None
        report_md = report_f.read_text(encoding="utf-8") if report_f.exists() else ""

        return {
            "synthetic_data": True,
            "batch_id": batch_id,
            "status": status,
            "error_message": err,
            "progress": progress,
            "manifest": manifest,
            "summary": summary,
            "report_md": report_md,
        }

    def start_experiment_background(
        self,
        *,
        mode: str = "quick",
        preset: str = "demo",
        shocks: list[str] | None = None,
        seeds: list[int] | None = None,
        experiments: list[str] | None = None,
        batch_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "mode": mode,
            "preset": preset,
            "shocks": shocks,
            "seeds": seeds,
            "experiments": experiments,
            "batch_id": batch_id,
        }
        replay = self._check_idem(idempotency_key, "create_experiment", payload)
        if replay is not None:
            return replay

        cfg = load_scenarios_config()
        if preset not in cfg["presets"]:
            raise ValidationError("INVALID_PRESET", f"未知市场规模: {preset}")
        if shocks:
            for sh in shocks:
                if sh not in cfg["shocks"]:
                    raise ValidationError("INVALID_SHOCK", f"未知冲击: {sh}")

        bid = batch_id or f"BT-{int(time.time())}-{uuid.uuid4().hex[:6]}-{mode}-{preset}"
        batch_dir = self.backtests_dir / bid
        mex = ManagedExperiment(
            batch_id=bid,
            batch_dir=batch_dir,
            status="RUNNING",
            meta={
                "batch_id": bid,
                "engine_version": ENGINE_VERSION,
                "mode": mode,
                "preset": preset,
                "shocks": shocks or [],
                "seeds": seeds or [],
            },
        )
        with self._lock:
            self._experiments[bid] = mex

        def _worker() -> None:
            try:
                run_backtest_batch(
                    batch_id=bid,
                    mode=mode,
                    out_dir=batch_dir,
                    preset=preset,
                    shocks=shocks,
                    seeds=seeds,
                    experiments=experiments,
                    include_ablations=(mode == "full"),
                    max_workers=1,
                    resume=False,
                )
                with self._lock:
                    mex.status = "COMPLETED"
            except Exception as exc:
                with self._lock:
                    mex.status = "FAILED"
                    mex.error_message = f"{type(exc).__name__}: {exc}"

        th = threading.Thread(target=_worker, name=f"bt-{bid[:16]}", daemon=True)
        mex.worker_thread = th
        th.start()

        resp = {"batch_id": bid, "status": "RUNNING", "mode": mode, "preset": preset, "engine_version": ENGINE_VERSION}
        self._store_idem(idempotency_key, "create_experiment", payload, resp)
        return resp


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
        steps = int(body.get("steps", 1))
        return json_response(200, await run_in_threadpool(lambda: sim_manager.step_run(run_id, steps=steps)))

    async def advance_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        body = await parse_json_body(request)
        dm = body.get("delta_minutes")
        ts = body.get("target_s")
        return json_response(
            200,
            await run_in_threadpool(
                lambda: sim_manager.advance_run(
                    run_id,
                    delta_minutes=int(dm) if dm is not None else None,
                    target_s=int(ts) if ts is not None else None,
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
