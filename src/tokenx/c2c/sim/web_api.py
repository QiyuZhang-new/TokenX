"""Starlette HTTP API endpoints (/api/c2c/sim/*) for interactive replay, agent inspection, and paired backtests."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from tokenx.c2c.clock import format_beijing_display
from tokenx.c2c.errors import ConflictError, NotFoundError, ValidationError
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import ALL_SHOCKS, get_code_version, run_backtest_batch
from tokenx.c2c.sim.rng import canonical_sha256
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import (
    BUYER_STRATEGIES,
    SELLER_STRATEGIES,
    build_strategy,
)
from tokenx.c2c.sim.workload import generate_world_blueprint

VALID_BUYERS = tuple(BUYER_STRATEGIES)
VALID_SELLERS = tuple(SELLER_STRATEGIES)


@dataclass
class ManagedRun:
    run_id: str
    run_dir: Path
    meta: dict[str, Any]
    engine: SimulationEngine | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    status: str = "PAUSED"  # PAUSED | RUNNING | COMPLETED | FAILED
    pause_requested: bool = False
    error_message: str = ""
    worker_thread: threading.Thread | None = None
    cached_summary: dict[str, Any] | None = None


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
        self._experiments: dict[str, ManagedExperiment] = {}
        self._seq = 0
        self._idem_path = self.sim_runs_dir / "_idempotency.json"
        self._idem_cache: dict[str, dict[str, Any]] = self._load_idem()

    def _load_idem(self) -> dict[str, dict[str, Any]]:
        if self._idem_path.exists():
            try:
                return json.loads(self._idem_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save_idem(self) -> None:
        self._idem_path.write_text(json.dumps(self._idem_cache, ensure_ascii=False, indent=2), encoding="utf-8")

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
            return existing["response"]

    def _store_idem(self, key: str | None, op: str, payload: dict[str, Any], response: dict[str, Any]) -> None:
        if not key:
            return
        full_key = f"{op}::{key}"
        req_hash = canonical_sha256(payload)
        with self._lock:
            self._idem_cache[full_key] = {"request_hash": req_hash, "response": response}
            self._save_idem()

    def get_options(self) -> dict[str, Any]:
        cfg = load_scenarios_config()
        params = load_strategy_params()
        eval_start = int(params.get("eval_seeds_start", 1001))
        eval_count = int(params.get("eval_seeds_count", 30))
        return {
            "synthetic_data": True,
            "scenario_version": cfg.get("config_version", "sim-scenarios-v1.0"),
            "strategy_params_version": params.get("params_version", "strategy-params-v1.0-frozen"),
            "presets": [
                {"id": k, "label": v["label"], "agent_count": v["weekly_buyers"] + v["weekly_sellers"] + v["fixed_buyers"] + v["fixed_sellers"]}
                for k, v in cfg["presets"].items()
            ],
            "shocks": [
                {"id": k, "description": v.get("description", k)}
                for k, v in cfg["shocks"].items()
            ],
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

    def _persist_run_snapshot(self, mrun: ManagedRun) -> None:
        mrun.run_dir.mkdir(parents=True, exist_ok=True)
        if mrun.engine is not None:
            summary = mrun.engine.summarize(expect_drained=mrun.engine._finished)
            mrun.cached_summary = summary
            mrun.meta["status"] = mrun.status
            mrun.meta["sim_time_s"] = mrun.engine._current_s
            mrun.meta["sim_time_display"] = format_beijing_display(mrun.engine._current_s)
            mrun.meta["events_processed"] = mrun.engine._events_processed
            mrun.meta["finished"] = bool(mrun.engine._finished)
            mrun.meta["welfare_fen"] = summary["welfare_fen"]
            mrun.meta["settled_count"] = summary["market_metrics"]["settled_count"]
            mrun.meta["result_digest"] = summary["result_digest"]
            mrun.meta["error_message"] = mrun.error_message
            mrun.engine.export_jsonl_logs(mrun.run_dir)
            (mrun.run_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False), encoding="utf-8"
            )
        (mrun.run_dir / "meta.json").write_text(
            json.dumps(mrun.meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _build_live_book_view(self, eng: SimulationEngine) -> dict[str, Any]:
        now_s = eng._current_s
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
            "open_asks_count": len(asks),
            "open_bids_count": len(bids),
            "pending_settlements_count": len(pend),
            "asks_by_expiry": grouped_asks,
            "open_bids": [dict(b) for b in bids],
            "pending_settlements": [dict(p) for p in pend],
        }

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
        strategies: dict[str, Any] = {}
        for a in bp.agents:
            code = buyer_strategy if a.side == "BUYER" else seller_strategy
            if target_agent_id and a.agent_id == target_agent_id and target_strategy:
                code = target_strategy
            strategies[a.agent_id] = build_strategy(code)

        with self._lock:
            self._seq += 1
            run_id = f"SIM-{int(time.time())}-{self._seq:04d}-{preset}-{shock_name}-s{master_seed}"

        run_dir = self.sim_runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        eng = SimulationEngine(
            db_path=run_dir / "sim.db",
            blueprint=bp,
            strategies=strategies,
            strategy_params=params,
            record_snapshots=True,
            snapshot_interval_s=1800,
        )

        meta = {
            "synthetic_data": True,
            "run_id": run_id,
            "code_version": get_code_version(),
            "scenario_version": bp.scenario_version,
            "strategy_params_version": params.get("params_version", "strategy-params-v1.0-frozen"),
            "preset": preset,
            "shock_name": shock_name,
            "master_seed": master_seed,
            "buyer_strategy": buyer_strategy,
            "seller_strategy": seller_strategy,
            "target_agent_id": target_agent_id,
            "target_strategy": target_strategy,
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
        self._persist_run_snapshot(mrun)

        with self._lock:
            self._runs[run_id] = mrun

        if auto_run:
            self.start_run_background(run_id)

        resp = self.get_run_state(run_id)
        self._store_idem(idempotency_key, "create_run", payload, resp)
        return resp

    def _get_or_load_run(self, run_id: str) -> ManagedRun:
        with self._lock:
            if run_id in self._runs:
                return self._runs[run_id]
        run_dir = self.sim_runs_dir / run_id
        meta_file = run_dir / "meta.json"
        if not meta_file.exists():
            raise NotFoundError("SIM_RUN_NOT_FOUND", f"未找到仿真运行记录: {run_id}")
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        summary_file = run_dir / "summary.json"
        cached = json.loads(summary_file.read_text(encoding="utf-8")) if summary_file.exists() else None
        mrun = ManagedRun(
            run_id=run_id,
            run_dir=run_dir,
            meta=meta,
            engine=None,
            status=meta.get("status", "COMPLETED" if meta.get("finished") else "PAUSED"),
            cached_summary=cached,
        )
        with self._lock:
            self._runs[run_id] = mrun
        return mrun

    def _ensure_engine_for_resume(self, mrun: ManagedRun) -> SimulationEngine:
        """Reconstruct deterministic engine up to last confirmed event boundary if reloaded from disk."""
        if mrun.engine is not None:
            return mrun.engine
        meta = mrun.meta
        cfg = load_scenarios_config()
        params = load_strategy_params()
        bp = generate_world_blueprint(
            preset=meta["preset"],
            shock_name=meta["shock_name"],
            master_seed=int(meta["master_seed"]),
            config=cfg,
        )
        strategies: dict[str, Any] = {}
        for a in bp.agents:
            code = meta["buyer_strategy"] if a.side == "BUYER" else meta["seller_strategy"]
            if meta.get("target_agent_id") and a.agent_id == meta["target_agent_id"] and meta.get("target_strategy"):
                code = meta["target_strategy"]
            strategies[a.agent_id] = build_strategy(code)

        db_path = mrun.run_dir / "sim.db"
        if db_path.exists():
            db_path.unlink()
        eng = SimulationEngine(
            db_path=db_path,
            blueprint=bp,
            strategies=strategies,
            strategy_params=params,
            record_snapshots=True,
            snapshot_interval_s=1800,
        )
        target_events = int(meta.get("events_processed", 0))
        while not eng._finished and eng._events_processed < target_events:
            eng.step_next_event()
        if meta.get("result_digest") and eng.summarize(expect_drained=eng._finished)["result_digest"] != meta["result_digest"]:
            # Fallback: replay to exact finished state if already finished
            if meta.get("finished"):
                eng.run_to_end()
        mrun.engine = eng
        return eng

    def list_runs(self) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        with self._lock:
            for rid, mrun in self._runs.items():
                seen[rid] = dict(mrun.meta)
        for p in sorted(self.sim_runs_dir.iterdir(), reverse=True):
            if not p.is_dir():
                continue
            mf = p / "meta.json"
            if mf.exists() and p.name not in seen:
                try:
                    seen[p.name] = json.loads(mf.read_text(encoding="utf-8"))
                except Exception:
                    continue
        return sorted(seen.values(), key=lambda x: x.get("run_id", ""), reverse=True)[:50]

    def get_run_state(self, run_id: str) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        with mrun.lock:
            live_book = self._build_live_book_view(mrun.engine) if mrun.engine is not None else {
                "sim_time_s": mrun.meta.get("sim_time_s", mrun.meta.get("end_time_s")),
                "sim_time_display": mrun.meta.get("sim_time_display", ""),
                "buyers_count": 0,
                "sellers_count": 0,
                "open_asks_count": 0,
                "open_bids_count": 0,
                "pending_settlements_count": 0,
                "asks_by_expiry": {},
                "open_bids": [],
                "pending_settlements": [],
            }
            summary = mrun.cached_summary
            if summary is None and mrun.engine is not None:
                summary = mrun.engine.summarize(expect_drained=mrun.engine._finished)
                mrun.cached_summary = summary
            return {
                "meta": dict(mrun.meta),
                "status": mrun.status,
                "error_message": mrun.error_message,
                "live_book": live_book,
                "summary": summary,
            }

    def step_run(self, run_id: str, steps: int = 1) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        steps = max(1, min(200, int(steps)))
        with mrun.lock:
            if mrun.status == "RUNNING":
                raise ConflictError("RUN_IN_PROGRESS", "仿真正在后台运行，请先暂停后再单步执行")
            eng = self._ensure_engine_for_resume(mrun)
            last_res: dict[str, Any] = {}
            for _ in range(steps):
                last_res = eng.step_next_event()
                if last_res.get("finished"):
                    break
            mrun.status = "COMPLETED" if eng._finished else "PAUSED"
            self._persist_run_snapshot(mrun)
            if eng._finished:
                eng.close()
        return self.get_run_state(run_id)

    def advance_run(self, run_id: str, *, delta_minutes: int | None = None, target_s: int | None = None) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        with mrun.lock:
            if mrun.status == "RUNNING":
                raise ConflictError("RUN_IN_PROGRESS", "仿真正在后台运行，请先暂停后再快进")
            eng = self._ensure_engine_for_resume(mrun)
            if target_s is None:
                dm = int(delta_minutes or 30)
                if dm <= 0:
                    raise ValidationError("INVALID_DELTA", "快进分钟数必须为正整数")
                target_s = eng._current_s + dm * 60
            eng.advance_to(int(target_s))
            if eng._next_event_timestamp(None)[0] is None:
                eng._finished = True
            mrun.status = "COMPLETED" if eng._finished else "PAUSED"
            self._persist_run_snapshot(mrun)
            if eng._finished:
                eng.close()
        return self.get_run_state(run_id)

    def start_run_background(self, run_id: str) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        with mrun.lock:
            if mrun.status == "COMPLETED":
                return self.get_run_state(run_id)
            if mrun.status == "RUNNING":
                return self.get_run_state(run_id)
            eng = self._ensure_engine_for_resume(mrun)
            mrun.pause_requested = False
            mrun.status = "RUNNING"
            mrun.meta["status"] = "RUNNING"

            def _worker() -> None:
                try:
                    with mrun.lock:
                        res = eng.run_to_end(should_pause=lambda: mrun.pause_requested)
                        if res.get("paused"):
                            mrun.status = "PAUSED"
                        else:
                            mrun.status = "COMPLETED"
                        self._persist_run_snapshot(mrun)
                        if eng._finished:
                            eng.close()
                except Exception as exc:
                    with mrun.lock:
                        mrun.status = "FAILED"
                        mrun.error_message = f"{type(exc).__name__}: {exc}"
                        self._persist_run_snapshot(mrun)

            th = threading.Thread(target=_worker, name=f"sim-{run_id}", daemon=True)
            mrun.worker_thread = th
            th.start()
        return {"run_id": run_id, "status": "RUNNING", "meta": dict(mrun.meta)}

    def pause_run(self, run_id: str) -> dict[str, Any]:
        mrun = self._get_or_load_run(run_id)
        mrun.pause_requested = True
        th = mrun.worker_thread
        if th is not None and th.is_alive():
            th.join(timeout=3.0)
        return self.get_run_state(run_id)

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
        mrun = self._get_or_load_run(run_id)
        offset = max(0, int(offset))
        limit = max(1, min(200, int(limit)))

        with mrun.lock:
            if stream == "decisions":
                rows = list(mrun.engine.decision_records) if mrun.engine is not None else self._read_jsonl(mrun.run_dir / "decisions.jsonl")
            elif stream == "tasks":
                rows = list(mrun.engine.task_records) if mrun.engine is not None else self._read_jsonl(mrun.run_dir / "tasks.jsonl")
            elif stream == "receipts":
                rows = list(mrun.engine.receipt_records) if mrun.engine is not None else self._read_jsonl(mrun.run_dir / "receipts.jsonl")
            elif stream == "trades":
                summary = mrun.cached_summary or (mrun.engine.summarize(expect_drained=mrun.engine._finished) if mrun.engine else {})
                rows = list(summary.get("trades", []))
            else:
                rows = list(mrun.engine.sim_events) if mrun.engine is not None else self._read_jsonl(mrun.run_dir / "sim_events.jsonl")

        if agent_id:
            rows = [
                r for r in rows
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
            "meta": state["meta"],
            "agent": agent_row,
            "decisions": decisions,
            "tasks": tasks,
            "trades": trades,
        }

    def compare_agent_strategies(self, run_id: str, agent_id: str, strategies_to_compare: list[str] | None = None) -> dict[str, Any]:
        """Re-run the exact same initial world from scratch replacing ONLY agent_id's strategy (zero state carry-over)."""
        mrun = self._get_or_load_run(run_id)
        meta = mrun.meta
        cfg = load_scenarios_config()
        params = load_strategy_params()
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

        import tempfile

        rows: list[dict[str, Any]] = []
        for code in strategies_to_compare:
            strats = {
                a.agent_id: build_strategy(
                    code if a.agent_id == agent_id else (meta["buyer_strategy"] if a.side == "BUYER" else meta["seller_strategy"])
                )
                for a in bp.agents
            }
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
                            "agent": arow,
                            "market_welfare_fen": summ["welfare_fen"],
                            "result_digest": summ["result_digest"],
                            "decisions_sample": [d for d in eng.decision_records if d["agent_id"] == agent_id and d["action"] != "NOOP"][:20],
                        }
                    )
                finally:
                    eng.close()

        baseline = rows[0]["agent"]["net_utility_fen"] if rows else 0
        for r in rows:
            r["diff_vs_first_fen"] = int(r["agent"]["net_utility_fen"]) - int(baseline)

        return {
            "synthetic_data": True,
            "run_id": run_id,
            "agent_id": agent_id,
            "side": target_agent.side,
            "preset": meta["preset"],
            "shock_name": meta["shock_name"],
            "master_seed": meta["master_seed"],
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
            "meta": state["meta"],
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
            if not p.is_dir():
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

        with self._lock:
            self._seq += 1
            bid = batch_id or f"BT-{int(time.time())}-{self._seq:03d}-{mode}-{preset}"
        batch_dir = self.backtests_dir / bid
        mex = ManagedExperiment(
            batch_id=bid,
            batch_dir=batch_dir,
            status="RUNNING",
            meta={"batch_id": bid, "mode": mode, "preset": preset, "shocks": shocks or [], "seeds": seeds or []},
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
                    max_workers=1,  # Safe inside web server process without fork deadlock!
                    resume=False,
                )
                with self._lock:
                    mex.status = "COMPLETED"
            except Exception as exc:
                with self._lock:
                    mex.status = "FAILED"
                    mex.error_message = f"{type(exc).__name__}: {exc}"

        th = threading.Thread(target=_worker, name=f"bt-{bid}", daemon=True)
        mex.worker_thread = th
        th.start()

        resp = {"batch_id": bid, "status": "RUNNING", "mode": mode, "preset": preset}
        self._store_idem(idempotency_key, "create_experiment", payload, resp)
        return resp


def build_sim_routes(
    sim_manager: SimManager,
    parse_json_body: Any,
    resolve_idempotency_key: Any,
    json_response: Any,
) -> list[Route]:
    """Build Starlette routes under /api/c2c/sim/*."""

    async def get_options(_request: Request) -> JSONResponse:
        return json_response(200, sim_manager.get_options())

    async def list_runs(_request: Request) -> JSONResponse:
        return json_response(200, {"runs": sim_manager.list_runs()})

    async def create_run(request: Request) -> JSONResponse:
        body = await parse_json_body(request)
        idem = resolve_idempotency_key(request, body)
        res = sim_manager.create_run(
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
        return json_response(201, res)

    async def get_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        return json_response(200, sim_manager.get_run_state(run_id))

    async def step_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        body = await parse_json_body(request)
        steps = int(body.get("steps", 1))
        return json_response(200, sim_manager.step_run(run_id, steps=steps))

    async def advance_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        body = await parse_json_body(request)
        dm = body.get("delta_minutes")
        ts = body.get("target_s")
        return json_response(
            200,
            sim_manager.advance_run(
                run_id,
                delta_minutes=int(dm) if dm is not None else None,
                target_s=int(ts) if ts is not None else None,
            ),
        )

    async def run_all(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        return json_response(202, sim_manager.start_run_background(run_id))

    async def pause_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        return json_response(200, sim_manager.pause_run(run_id))

    async def run_events(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        stream = request.query_params.get("stream", "events")
        agent_id = request.query_params.get("agent_id", "")
        kind = request.query_params.get("kind", "")
        offset = int(request.query_params.get("offset", "0"))
        limit = int(request.query_params.get("limit", "50"))
        return json_response(
            200,
            sim_manager.get_run_events(run_id, stream=stream, agent_id=agent_id, kind=kind, offset=offset, limit=limit),
        )

    async def agent_detail(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        agent_id = request.path_params["agent_id"]
        return json_response(200, sim_manager.get_agent_detail(run_id, agent_id))

    async def compare_agent(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        agent_id = request.path_params["agent_id"]
        body = await parse_json_body(request)
        strats = body.get("strategies")
        return json_response(200, sim_manager.compare_agent_strategies(run_id, agent_id, strats))

    async def export_run(request: Request) -> Response:
        run_id = request.path_params["run_id"]
        bundle = sim_manager.export_run_bundle(run_id)
        return JSONResponse(
            bundle,
            status_code=200,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{run_id}.json"',
            },
        )

    async def list_experiments(_request: Request) -> JSONResponse:
        return json_response(200, {"experiments": sim_manager.list_experiments()})

    async def create_experiment(request: Request) -> JSONResponse:
        body = await parse_json_body(request)
        idem = resolve_idempotency_key(request, body)
        res = sim_manager.start_experiment_background(
            mode=str(body.get("mode", "quick")),
            preset=str(body.get("preset", "demo")),
            shocks=body.get("shocks"),
            seeds=[int(s) for s in body["seeds"]] if body.get("seeds") else None,
            experiments=body.get("experiments"),
            batch_id=body.get("batch_id") or None,
            idempotency_key=idem,
        )
        return json_response(202, res)

    async def get_experiment(request: Request) -> JSONResponse:
        batch_id = request.path_params["batch_id"]
        return json_response(200, sim_manager.get_experiment(batch_id))

    async def export_experiment(request: Request) -> Response:
        batch_id = request.path_params["batch_id"]
        fmt = request.query_params.get("format", "markdown")
        exp = sim_manager.get_experiment(batch_id)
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
