/**
 * TokenX v0.1 C2C HTTP API Client (zero external dependencies).
 */

function makeIdemKey(prefix) {
  const rand = Math.random().toString(16).slice(2, 10);
  return `${prefix}-${Date.now()}-${rand}`;
}

export class TokenXApi {
  constructor(getUserId) {
    this.getUserId = getUserId;
  }

  async request(method, path, { body = null, idempotentPrefix = null } = {}) {
    const headers = { Accept: "application/json" };
    const userId = this.getUserId();
    if (userId) {
      headers["X-User-Id"] = userId;
    }
    if (idempotentPrefix) {
      headers["Idempotency-Key"] = makeIdemKey(idempotentPrefix);
    }
    const opts = { method, headers };
    if (body !== null) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const errObj = data && data.error ? data.error : {};
      const msg = errObj.message || `请求失败 (HTTP ${resp.status})`;
      const err = new Error(msg);
      err.code = errObj.code || `HTTP_${resp.status}`;
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  getState() {
    return this.request("GET", "/api/c2c/state");
  }

  getMarketOrders({ contractType = "", planId = "", sortBy = "priority", minRemainingMinutes = 0 } = {}) {
    const q = new URLSearchParams();
    if (contractType) q.set("contract_type", contractType);
    if (planId) q.set("plan_id", planId);
    if (sortBy) q.set("sort_by", sortBy);
    if (minRemainingMinutes) q.set("min_remaining_minutes", String(minRemainingMinutes));
    const qs = q.toString();
    return this.request("GET", `/api/c2c/market/orders${qs ? "?" + qs : ""}`);
  }

  evaluateOrder(orderId, { minRemainingMinutes = 0, params = null, curveStepMinutes = 15 } = {}) {
    return this.request("POST", `/api/c2c/valuation/order/${encodeURIComponent(orderId)}`, {
      body: {
        min_remaining_minutes: minRemainingMinutes,
        params,
        curve_step_minutes: curveStepMinutes,
      },
    });
  }

  buyOrder(orderId, { minRemainingMinutes = 0 } = {}) {
    return this.request("POST", `/api/c2c/orders/${encodeURIComponent(orderId)}/buy`, {
      body: { min_remaining_minutes: minRemainingMinutes },
      idempotentPrefix: `buy-${orderId}`,
    });
  }

  createOrder({ lotId, askPriceFen, listingExpiresAt = null }) {
    return this.request("POST", "/api/c2c/orders", {
      body: {
        lot_id: lotId,
        ask_price_fen: askPriceFen,
        listing_expires_at: listingExpiresAt,
      },
      idempotentPrefix: `list-${lotId}`,
    });
  }

  cancelOrder(orderId) {
    return this.request("POST", `/api/c2c/orders/${encodeURIComponent(orderId)}/cancel`, {
      body: {},
      idempotentPrefix: `cancel-${orderId}`,
    });
  }

  getPositions() {
    return this.request("GET", "/api/c2c/positions");
  }

  registerLot({ planId, cycleId, quotaExpiresAt, initialUnits }) {
    return this.request("POST", "/api/c2c/lots", {
      body: {
        plan_id: planId,
        cycle_id: cycleId,
        quota_expires_at: quotaExpiresAt,
        initial_units: initialUnits,
      },
      idempotentPrefix: "reg-lot",
    });
  }

  consumeLot(lotId, { amountUnits, note = "" }) {
    return this.request("POST", `/api/c2c/lots/${encodeURIComponent(lotId)}/consume`, {
      body: { amount_units: amountUnits, note },
      idempotentPrefix: `consume-${lotId}`,
    });
  }

  getOrdersCenter({ scope = "user" } = {}) {
    return this.request("GET", `/api/c2c/orders/center?scope=${encodeURIComponent(scope)}`);
  }

  executeSettlement(settlementId, { faultMode = "NONE", actualDeliverableUnits = null, simulatedCycleId = null, simulatedRuleVersion = null } = {}) {
    const body = { fault_mode: faultMode };
    if (actualDeliverableUnits !== null && actualDeliverableUnits !== undefined) {
      body.actual_deliverable_units = actualDeliverableUnits;
    }
    if (simulatedCycleId) body.simulated_cycle_id = simulatedCycleId;
    if (simulatedRuleVersion) body.simulated_rule_version = simulatedRuleVersion;
    return this.request("POST", `/api/c2c/settlements/${encodeURIComponent(settlementId)}/execute`, {
      body,
      idempotentPrefix: `settle-${settlementId}-${faultMode}`,
    });
  }

  getLedger({ scope = "user", entryType = "" } = {}) {
    const q = new URLSearchParams({ scope });
    if (entryType) q.set("entry_type", entryType);
    return this.request("GET", `/api/c2c/ledger?${q.toString()}`);
  }

  advanceClock({ deltaMinutes = null, targetTime = null }) {
    const body = {};
    if (deltaMinutes !== null && deltaMinutes !== undefined) body.delta_minutes = deltaMinutes;
    if (targetTime) body.target_time = targetTime;
    return this.request("POST", "/api/c2c/simulator/advance-clock", {
      body,
      idempotentPrefix: "clock",
    });
  }

  resetMarket() {
    return this.request("POST", "/api/c2c/simulator/reset", {
      body: {},
      idempotentPrefix: "reset",
    });
  }
}
