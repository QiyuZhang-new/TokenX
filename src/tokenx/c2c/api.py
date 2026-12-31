"""Starlette HTTP API and static offline frontend server for TokenX v0.1 C2C Market."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from tokenx.c2c.errors import TokenXError, ValidationError
from tokenx.c2c.service import C2CExchangeService
from tokenx.c2c.valuation import ValuationInput, evaluate_quota


async def _parse_json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValidationError("INVALID_JSON", "请求体不是合法的 JSON 格式") from exc
    if not isinstance(parsed, dict):
        raise ValidationError("INVALID_JSON", "请求体必须为 JSON 对象")
    return parsed


def _resolve_actor(request: Request, body: dict[str, Any] | None = None, required: bool = True) -> str:
    header_user = (request.headers.get("X-User-Id") or "").strip()
    query_user = (request.query_params.get("user_id") or "").strip()
    body_user = str((body or {}).get("actor_user_id") or "").strip()
    user_id = header_user or body_user or query_user
    if required and not user_id:
        raise ValidationError("MISSING_USER", "缺少当前模拟用户标识（X-User-Id）")
    return user_id


def _resolve_idempotency_key(request: Request, body: dict[str, Any] | None = None) -> str | None:
    header_key = (request.headers.get("Idempotency-Key") or "").strip()
    body_key = str((body or {}).get("idempotency_key") or "").strip()
    return header_key or body_key or None


def _json_response(status_code: int, payload: dict[str, Any], replay: bool = False) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if replay:
        headers["X-Idempotent-Replay"] = "true"
    return JSONResponse(payload, status_code=status_code, headers=headers)


def create_app(
    db_path: str | Path = "data/c2c/tokenx_c2c.db",
    web_dist_dir: str | Path | None = None,
) -> Starlette:
    service = C2CExchangeService(db_path)
    repo_root = Path(__file__).resolve().parents[3]
    dist_dir = Path(web_dist_dir) if web_dist_dir else (repo_root / "web" / "dist")

    async def handle_tokenx_error(_request: Request, exc: TokenXError) -> JSONResponse:
        return JSONResponse(exc.to_dict(), status_code=exc.status_code, headers={"Cache-Control": "no-store"})

    async def health(_request: Request) -> JSONResponse:
        return _json_response(200, {"ok": True, "service": "tokenx-c2c", "version": "0.1.0"})

    async def get_state(request: Request) -> JSONResponse:
        user_id = _resolve_actor(request, required=False) or None
        return _json_response(200, service.get_system_state(active_user_id=user_id))

    async def list_market_orders(request: Request) -> JSONResponse:
        contract_type = request.query_params.get("contract_type")
        plan_id = request.query_params.get("plan_id")
        sort_by = request.query_params.get("sort_by", "priority")
        min_rem_raw = request.query_params.get("min_remaining_minutes", "0")
        try:
            min_rem = int(min_rem_raw)
        except ValueError as exc:
            raise ValidationError("INVALID_PARAM", "min_remaining_minutes 必须为整数") from exc
        data = service.list_market_orders(
            contract_type=contract_type,
            plan_id=plan_id,
            sort_by=sort_by,
            min_remaining_minutes=min_rem,
        )
        return _json_response(200, data)

    async def evaluate_order(request: Request) -> JSONResponse:
        order_id = request.path_params["order_id"]
        body = await _parse_json_body(request)
        min_rem = int(body.get("min_remaining_minutes", 0))
        step = int(body.get("curve_step_minutes", 15))
        params = body.get("params")
        data = service.evaluate_order(
            order_id,
            min_remaining_minutes=min_rem,
            valuation_params=params,
            curve_step_minutes=step,
        )
        return _json_response(200, data)

    async def simulate_valuation(request: Request) -> JSONResponse:
        body = await _parse_json_body(request)
        required_fields = ("contract_type", "available_units", "available_minutes", "ask_price_fen")
        for f in required_fields:
            if f not in body:
                raise ValidationError("MISSING_FIELD", f"缺少必填字段: {f}")
        res = evaluate_quota(
            ValuationInput(
                contract_type=str(body["contract_type"]),
                available_units=int(body["available_units"]),
                available_minutes=int(body["available_minutes"]),
                ask_price_fen=int(body["ask_price_fen"]),
                params=body.get("params") or {},
                include_curve=bool(body.get("include_curve", True)),
                curve_max_minutes=int(body["curve_max_minutes"]) if body.get("curve_max_minutes") is not None else None,
                curve_step_minutes=int(body.get("curve_step_minutes", 15)),
            )
        )
        return _json_response(200, res)

    async def list_positions(request: Request) -> JSONResponse:
        user_id = _resolve_actor(request, required=True)
        return _json_response(200, service.list_positions(user_id))

    async def register_lot(request: Request) -> JSONResponse:
        body = await _parse_json_body(request)
        actor = _resolve_actor(request, body, required=True)
        idem = _resolve_idempotency_key(request, body)
        for f in ("plan_id", "cycle_id", "quota_expires_at", "initial_units"):
            if f not in body:
                raise ValidationError("MISSING_FIELD", f"缺少必填字段: {f}")
        code, data, replay = service.register_lot(
            actor_user_id=actor,
            plan_id=str(body["plan_id"]),
            cycle_id=str(body["cycle_id"]),
            quota_expires_at=body["quota_expires_at"],
            initial_units=int(body["initial_units"]),
            idempotency_key=idem,
        )
        return _json_response(code, data, replay=replay)

    async def create_order(request: Request) -> JSONResponse:
        body = await _parse_json_body(request)
        actor = _resolve_actor(request, body, required=True)
        idem = _resolve_idempotency_key(request, body)
        if "lot_id" not in body:
            raise ValidationError("MISSING_FIELD", "缺少必填字段: lot_id")
        if "ask_price_fen" in body:
            ask_fen = int(body["ask_price_fen"])
        elif "ask_price_cny" in body:
            ask_fen = int(round(float(body["ask_price_cny"]) * 100))
        else:
            raise ValidationError("MISSING_FIELD", "缺少挂牌售价 ask_price_fen 或 ask_price_cny")
        code, data, replay = service.create_sell_order(
            actor_user_id=actor,
            lot_id=str(body["lot_id"]),
            ask_price_fen=ask_fen,
            listing_expires_at=body.get("listing_expires_at"),
            idempotency_key=idem,
        )
        return _json_response(code, data, replay=replay)

    async def cancel_order(request: Request) -> JSONResponse:
        order_id = request.path_params["order_id"]
        body = await _parse_json_body(request)
        actor = _resolve_actor(request, body, required=True)
        idem = _resolve_idempotency_key(request, body)
        code, data, replay = service.cancel_sell_order(
            actor_user_id=actor,
            order_id=order_id,
            idempotency_key=idem,
        )
        return _json_response(code, data, replay=replay)

    async def buy_order(request: Request) -> JSONResponse:
        order_id = request.path_params["order_id"]
        body = await _parse_json_body(request)
        actor = _resolve_actor(request, body, required=True)
        idem = _resolve_idempotency_key(request, body)
        min_rem = int(body.get("min_remaining_minutes", 0))
        code, data, replay = service.buy_sell_order(
            actor_user_id=actor,
            order_id=order_id,
            min_remaining_minutes=min_rem,
            idempotency_key=idem,
        )
        return _json_response(code, data, replay=replay)

    async def orders_center(request: Request) -> JSONResponse:
        scope = request.query_params.get("scope", "user")
        user_id = None if scope == "all" else (_resolve_actor(request, required=False) or None)
        return _json_response(200, service.list_orders_center(user_id=user_id))

    async def execute_settlement(request: Request) -> JSONResponse:
        settlement_id = request.path_params["settlement_id"]
        body = await _parse_json_body(request)
        actor = _resolve_actor(request, body, required=False) or "system"
        idem = _resolve_idempotency_key(request, body)
        actual_units = body.get("actual_deliverable_units")
        code, data, replay = service.execute_settlement(
            settlement_id=settlement_id,
            actor_user_id=actor,
            fault_mode=str(body.get("fault_mode", "NONE")),
            actual_deliverable_units=int(actual_units) if actual_units is not None else None,
            simulated_cycle_id=body.get("simulated_cycle_id"),
            simulated_rule_version=body.get("simulated_rule_version"),
            idempotency_key=idem,
        )
        return _json_response(code, data, replay=replay)

    async def consume_lot(request: Request) -> JSONResponse:
        lot_id = request.path_params["lot_id"]
        body = await _parse_json_body(request)
        actor = _resolve_actor(request, body, required=True)
        idem = _resolve_idempotency_key(request, body)
        if "amount_units" not in body:
            raise ValidationError("MISSING_FIELD", "缺少必填字段: amount_units")
        code, data, replay = service.consume_quota(
            actor_user_id=actor,
            lot_id=lot_id,
            amount_units=int(body["amount_units"]),
            note=str(body.get("note", "")),
            idempotency_key=idem,
        )
        return _json_response(code, data, replay=replay)

    async def get_ledger(request: Request) -> JSONResponse:
        scope = request.query_params.get("scope", "user")
        user_id = None if scope == "all" else (_resolve_actor(request, required=False) or None)
        entry_type = request.query_params.get("entry_type")
        limit = int(request.query_params.get("limit", "200"))
        return _json_response(
            200,
            service.get_ledger_and_assets(user_id=user_id, entry_type=entry_type, limit=limit),
        )

    async def advance_clock(request: Request) -> JSONResponse:
        body = await _parse_json_body(request)
        actor = _resolve_actor(request, body, required=False) or "system"
        idem = _resolve_idempotency_key(request, body)
        delta = body.get("delta_minutes")
        code, data, replay = service.advance_clock(
            delta_minutes=int(delta) if delta is not None else None,
            target_time=body.get("target_time"),
            actor_user_id=actor,
            idempotency_key=idem,
        )
        return _json_response(code, data, replay=replay)

    async def reset_market(request: Request) -> JSONResponse:
        body = await _parse_json_body(request)
        actor = _resolve_actor(request, body, required=False) or "system"
        idem = _resolve_idempotency_key(request, body)
        code, data, replay = service.reset_market(actor_user_id=actor, idempotency_key=idem)
        return _json_response(code, data, replay=replay)

    async def index_page(_request: Request) -> Response:
        index_file = dist_dir / "index.html"
        if not index_file.exists():
            return JSONResponse({"error": {"code": "FRONTEND_MISSING", "message": "未找到前端构建目录 web/dist"}}, status_code=404)
        return FileResponse(str(index_file), headers={"Cache-Control": "no-store"})

    routes: list[Any] = [
        Route("/api/c2c/health", health, methods=["GET"]),
        Route("/api/c2c/state", get_state, methods=["GET"]),
        Route("/api/c2c/market/orders", list_market_orders, methods=["GET"]),
        Route("/api/c2c/valuation/order/{order_id}", evaluate_order, methods=["POST"]),
        Route("/api/c2c/valuation/simulate", simulate_valuation, methods=["POST"]),
        Route("/api/c2c/positions", list_positions, methods=["GET"]),
        Route("/api/c2c/lots", register_lot, methods=["POST"]),
        Route("/api/c2c/lots/{lot_id}/consume", consume_lot, methods=["POST"]),
        Route("/api/c2c/orders", create_order, methods=["POST"]),
        Route("/api/c2c/orders/center", orders_center, methods=["GET"]),
        Route("/api/c2c/orders/{order_id}/cancel", cancel_order, methods=["POST"]),
        Route("/api/c2c/orders/{order_id}/buy", buy_order, methods=["POST"]),
        Route("/api/c2c/settlements/{settlement_id}/execute", execute_settlement, methods=["POST"]),
        Route("/api/c2c/ledger", get_ledger, methods=["GET"]),
        Route("/api/c2c/simulator/advance-clock", advance_clock, methods=["POST"]),
        Route("/api/c2c/simulator/reset", reset_market, methods=["POST"]),
        Route("/", index_page, methods=["GET"]),
    ]

    assets_dir = dist_dir / "assets"
    if assets_dir.exists():
        routes.append(Mount("/assets", app=StaticFiles(directory=str(assets_dir)), name="assets"))

    app = Starlette(
        routes=routes,
        exception_handlers={TokenXError: handle_tokenx_error},
    )
    app.state.service = service
    return app
