/**
 * TokenX v0.2 C2C HTTP API Client (zero external dependencies, reusable Idempotency-Key on retry).
 */

function makeIdemKey(prefix) {
  const rand = Math.random().toString(16).slice(2, 10);
  return `${prefix}-${Date.now()}-${rand}`;
}

export class TokenXApi {
  constructor(getUserId) {
    this.getUserId = getUserId;
    this._pendingKeys = new Map();
  }

  /**
   * Reuse the exact same Idempotency-Key when retrying an identical mutating payload;
   * clear it once the server returns a definitive response or when payload changes.
   */
  _getOrCreateRetryKey(slot, fingerprint, prefix) {
    const cur = this._pendingKeys.get(slot);
    if (cur && cur.fingerprint === fingerprint) {
      return cur.key;
    }
    const key = makeIdemKey(prefix);
    this._pendingKeys.set(slot, { fingerprint, key });
    return key;
  }

  _clearRetryKey(slot) {
    this._pendingKeys.delete(slot);
  }

  async request(method, path, { body = null, idempotentPrefix = null, idempotencyKey = null, retrySlot = null } = {}) {
    const headers = { Accept: "application/json" };
    const userId = this.getUserId();
    if (userId) {
      headers["X-User-Id"] = userId;
    }
    if (idempotencyKey) {
      headers["Idempotency-Key"] = idempotencyKey;
    } else if (retrySlot && idempotentPrefix) {
      const fp = JSON.stringify({ userId, path, body });
      headers["Idempotency-Key"] = this._getOrCreateRetryKey(retrySlot, fp, idempotentPrefix);
    } else if (idempotentPrefix) {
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
      if (retrySlot && resp.status >= 400 && resp.status < 500) {
        // Definitive client validation/conflict error: next edit/submission starts fresh
        this._clearRetryKey(retrySlot);
      }
      const errObj = data && data.error ? data.error : {};
      const msg = errObj.message || `请求失败 (HTTP ${resp.status})`;
      const err = new Error(msg);
      err.code = errObj.code || `HTTP_${resp.status}`;
      err.status = resp.status;
      throw err;
    }
    if (retrySlot) {
      this._clearRetryKey(retrySlot);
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

  getMarketBook({ planId = "", quantityUnits = "", referenceExpiryAt = "" } = {}) {
    const q = new URLSearchParams();
    if (planId) q.set("plan_id", planId);
    if (quantityUnits !== "" && quantityUnits !== null && quantityUnits !== undefined) {
      q.set("quantity_units", String(quantityUnits));
    }
    if (referenceExpiryAt) q.set("reference_expiry_at", String(referenceExpiryAt));
    const qs = q.toString();
    return this.request("GET", `/api/c2c/market/book${qs ? "?" + qs : ""}`);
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

  suggestBidTiers({ planId, quantityUnits, durationsS = null, params = null }) {
    const body = { plan_id: planId, quantity_units: quantityUnits };
    if (durationsS) body.durations_s = durationsS;
    if (params) body.params = params;
    return this.request("POST", "/api/c2c/valuation/suggest-tiers", { body });
  }

  previewBuyOrder({ planId, quantityUnits, expiresAt, tiers }) {
    return this.request("POST", "/api/c2c/buy-orders/preview", {
      body: {
        plan_id: planId,
        quantity_units: quantityUnits,
        expires_at: expiresAt,
        tiers,
      },
    });
  }

  createBuyOrder({ planId, quantityUnits, expiresAt, tiers }) {
    return this.request("POST", "/api/c2c/buy-orders", {
      body: {
        plan_id: planId,
        quantity_units: quantityUnits,
        expires_at: expiresAt,
        tiers,
      },
      idempotentPrefix: "bid-create",
      retrySlot: "create_buy_order",
    });
  }

  cancelBuyOrder(buyOrderId) {
    return this.request("POST", `/api/c2c/buy-orders/${encodeURIComponent(buyOrderId)}/cancel`, {
      body: {},
      idempotentPrefix: `bid-cancel-${buyOrderId}`,
      retrySlot: `cancel_buy_${buyOrderId}`,
    });
  }

  buyOrder(orderId, { minRemainingMinutes = 0 } = {}) {
    return this.request("POST", `/api/c2c/orders/${encodeURIComponent(orderId)}/buy`, {
      body: { min_remaining_minutes: minRemainingMinutes },
      idempotentPrefix: `buy-${orderId}`,
      retrySlot: `manual_buy_${orderId}`,
    });
  }

  previewSellOrder({
    lotId,
    askPriceFen,
    listingExpiresAt = null,
    autoMarkdownLeadS = null,
    autoMarkdownPriceFen = null,
  }) {
    const body = {
      lot_id: lotId,
      ask_price_fen: askPriceFen,
      listing_expires_at: listingExpiresAt,
    };
    if (autoMarkdownLeadS !== null && autoMarkdownPriceFen !== null) {
      body.auto_markdown_lead_s = autoMarkdownLeadS;
      body.auto_markdown_price_fen = autoMarkdownPriceFen;
    }
    return this.request("POST", "/api/c2c/orders/preview", { body });
  }

  createOrder({
    lotId,
    askPriceFen,
    listingExpiresAt = null,
    autoMarkdownLeadS = null,
    autoMarkdownPriceFen = null,
  }) {
    const body = {
      lot_id: lotId,
      ask_price_fen: askPriceFen,
      listing_expires_at: listingExpiresAt,
    };
    if (autoMarkdownLeadS !== null && autoMarkdownPriceFen !== null) {
      body.auto_markdown_lead_s = autoMarkdownLeadS;
      body.auto_markdown_price_fen = autoMarkdownPriceFen;
    }
    return this.request("POST", "/api/c2c/orders", {
      body,
      idempotentPrefix: `list-${lotId}`,
      retrySlot: `create_sell_${lotId}`,
    });
  }

  cancelOrder(orderId) {
    return this.request("POST", `/api/c2c/orders/${encodeURIComponent(orderId)}/cancel`, {
      body: {},
      idempotentPrefix: `cancel-${orderId}`,
      retrySlot: `cancel_sell_${orderId}`,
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
      retrySlot: "register_lot",
    });
  }

  consumeLot(lotId, { amountUnits, note = "" }) {
    return this.request("POST", `/api/c2c/lots/${encodeURIComponent(lotId)}/consume`, {
      body: { amount_units: amountUnits, note },
      idempotentPrefix: `consume-${lotId}`,
      retrySlot: `consume_${lotId}`,
    });
  }

  getOrdersCenter({ scope = "user" } = {}) {
    return this.request("GET", `/api/c2c/orders/center?scope=${encodeURIComponent(scope)}`);
  }

  executeSettlement(
    settlementId,
    { faultMode = "NONE", actualDeliverableUnits = null, simulatedCycleId = null, simulatedRuleVersion = null } = {}
  ) {
    const body = { fault_mode: faultMode };
    if (actualDeliverableUnits !== null && actualDeliverableUnits !== undefined) {
      body.actual_deliverable_units = actualDeliverableUnits;
    }
    if (simulatedCycleId) body.simulated_cycle_id = simulatedCycleId;
    if (simulatedRuleVersion) body.simulated_rule_version = simulatedRuleVersion;
    return this.request("POST", `/api/c2c/settlements/${encodeURIComponent(settlementId)}/execute`, {
      body,
      idempotentPrefix: `settle-${settlementId}-${faultMode}`,
      retrySlot: `settle_${settlementId}_${faultMode}`,
    });
  }

  getLedger({ scope = "user", entryType = "" } = {}) {
    const q = new URLSearchParams({ scope });
    if (entryType) q.set("entry_type", entryType);
    return this.request("GET", `/api/c2c/ledger?${q.toString()}`);
  }

  advanceClock({ deltaSeconds = null, deltaMinutes = null, targetTime = null }) {
    const body = {};
    if (deltaSeconds !== null && deltaSeconds !== undefined) body.delta_seconds = deltaSeconds;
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

  // --- v0.3 Simulation & Backtest API ---
  getSimOptions() {
    return this.request("GET", "/api/c2c/sim/options");
  }

  listSimRuns() {
    return this.request("GET", "/api/c2c/sim/runs");
  }

  createSimRun({
    marketMode = "LEGACY",
    preset = "demo",
    shockName = "BASE",
    masterSeed = 7,
    buyerStrategy = "B2",
    sellerStrategy = "S2",
    autoRun = false,
  }) {
    return this.request("POST", "/api/c2c/sim/runs", {
      body: {
        market_mode: marketMode,
        preset,
        shock_name: shockName,
        master_seed: Number(masterSeed),
        buyer_strategy: buyerStrategy,
        seller_strategy: sellerStrategy,
        auto_run: Boolean(autoRun),
      },
      idempotentPrefix: "sim-create",
    });
  }

  getSimRun(runId) {
    return this.request("GET", `/api/c2c/sim/runs/${encodeURIComponent(runId)}`);
  }

  stepSimRun(runId, steps = 1) {
    return this.request("POST", `/api/c2c/sim/runs/${encodeURIComponent(runId)}/step`, {
      body: { steps },
    });
  }

  advanceSimRun(runId, deltaMinutes = 30) {
    return this.request("POST", `/api/c2c/sim/runs/${encodeURIComponent(runId)}/advance`, {
      body: { delta_minutes: deltaMinutes },
    });
  }

  runSimAll(runId) {
    return this.request("POST", `/api/c2c/sim/runs/${encodeURIComponent(runId)}/run`, {
      body: {},
    });
  }

  pauseSimRun(runId) {
    return this.request("POST", `/api/c2c/sim/runs/${encodeURIComponent(runId)}/pause`, {
      body: {},
    });
  }

  getSimEvents(runId, { stream = "events", agentId = "", kind = "", offset = 0, limit = 50 } = {}) {
    const q = new URLSearchParams({ stream, offset: String(offset), limit: String(limit) });
    if (agentId) q.set("agent_id", agentId);
    if (kind) q.set("kind", kind);
    return this.request("GET", `/api/c2c/sim/runs/${encodeURIComponent(runId)}/events?${q.toString()}`);
  }

  getSimAgentDetail(runId, agentId) {
    return this.request("GET", `/api/c2c/sim/runs/${encodeURIComponent(runId)}/agents/${encodeURIComponent(agentId)}`);
  }

  compareSimAgent(runId, agentId, strategies = null) {
    const body = strategies ? { strategies } : {};
    return this.request("POST", `/api/c2c/sim/runs/${encodeURIComponent(runId)}/agents/${encodeURIComponent(agentId)}/compare`, {
      body,
    });
  }

  listSimExperiments() {
    return this.request("GET", "/api/c2c/sim/experiments");
  }

  createSimExperiment({ mode = "quick", marketMode = null, preset = "demo", shocks = null, seeds = null } = {}) {
    const body = { mode, preset };
    if (marketMode) body.market_mode = marketMode;
    if (shocks) body.shocks = shocks;
    if (seeds) body.seeds = seeds;
    return this.request("POST", "/api/c2c/sim/experiments", {
      body,
      idempotentPrefix: "sim-exp",
    });
  }

  getSimExperiment(batchId) {
    return this.request("GET", `/api/c2c/sim/experiments/${encodeURIComponent(batchId)}`);
  }
}
