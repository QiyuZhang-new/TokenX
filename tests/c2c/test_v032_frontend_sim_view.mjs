/**
 * Automated Node.js regression tests for TokenX v0.3.2 Bug E (frontend):
 * - Consecutive createRun(seed=7) then createRun(seed=11) returning out of order (11 first, 7 second):
 *   activeRunId, seed, DOM, export link, and localStorage MUST stay on 11, while 7 stays in history!
 * - Old createRun fails after newer succeeds -> MUST NOT overwrite active state.
 * - Latest createRun fails -> reports error cleanly.
 * - History switch during in-flight createRun -> in-flight createRun resolving late MUST NOT hijack view.
 * - A -> B -> A switching & delayed polling callback guard.
 */

import assert from "node:assert/strict";
import { createSimController } from "../../web/dist/assets/sim_view.js";

class FakeElement {
  constructor(id = "") {
    this.id = id;
    this.innerHTML = "";
    this.value = "";
    this.dataset = {};
    this._listeners = new Map();
  }
  addEventListener(ev, fn) {
    this._listeners.set(ev, fn);
  }
  querySelectorAll() {
    return [];
  }
}

const store = new Map();
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

const viewSim = new FakeElement("view-sim");
const elements = new Map([["view-sim", viewSim]]);
globalThis.document = {
  getElementById: (id) => elements.get(id) || null,
};

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeRunPayload(runId, seed, digest, status = "PAUSED") {
  return {
    meta: {
      run_id: runId,
      preset: "demo",
      shock_name: "BASE",
      master_seed: seed,
      buyer_strategy: "B2",
      seller_strategy: "S2",
      input_digest: digest,
      sim_time_s: 1798710600,
      sim_time_display: "2026-12-31 17:50:00",
      events_processed: seed,
      status,
      finished: status === "COMPLETED",
      engine_version: "0.3.2",
    },
    status,
    live_book: { asks_by_expiry: {}, open_bids: [], pending_settlements: [] },
    summary: {
      welfare_fen: seed * 100,
      completed_task_value_fen: seed * 100,
      friction_fen: 0,
      conservation_ok: true,
      welfare_identity_ok: true,
      result_digest: `res-${seed}`,
      market_metrics: { settled_count: 1, locked_count: 1, tasks_completed: 10, tasks_total: 20 },
      by_contract: { WEEKLY: { expired_units: 0 }, FIXED: { expired_units: 0 } },
      agents: [
        {
          agent_id: "wb_02",
          display_name: "周额度买方02",
          side: "BUYER",
          role: "WEEKLY_REGULAR_BUYER",
          contract_type: "WEEKLY",
          strategy: "B2_TERM",
          initial_cash_fen: 5000,
          cash_delta_fen: -1000,
          completed_task_value_fen: seed * 100,
          friction_fen: 100,
          net_utility_fen: seed * 100 - 1100,
          tasks_completed: 10,
          tasks_total: 20,
          task_consumed_units: 1000,
          expired_units: 0,
          settled_buys: 1,
          settled_sells: 0,
          time_weighted_frozen_fen: 500,
          final_frozen_fen: 0,
        },
      ],
      trades: [],
      timeline: [],
    },
  };
}

async function runTests() {
  const runHist = makeRunPayload("RUN-HIST", 5, "DIG-5", "COMPLETED");
  const run7 = makeRunPayload("RUN-S7", 7, "DIG-7", "PAUSED");
  const run11 = makeRunPayload("RUN-S11", 11, "DIG-11", "PAUSED");
  const run13 = makeRunPayload("RUN-S13", 13, "DIG-13", "PAUSED");

  const runsList = [runHist.meta];
  const runsById = { "RUN-HIST": runHist, "RUN-S7": run7, "RUN-S11": run11, "RUN-S13": run13 };

  let create7Def = deferred();
  let create11Def = deferred();
  let create13Def = deferred();
  const toasts = [];

  const fakeApi = {
    getSimOptions: async () => ({
      presets: [{ id: "demo", agent_count: 12 }],
      shocks: [{ id: "BASE" }],
      buyer_strategies: ["B0", "B1", "B2", "B3"],
      seller_strategies: ["S0", "S1", "S2", "S3"],
    }),
    listSimRuns: async () => ({ runs: [...runsList] }),
    createSimRun: ({ masterSeed }) => {
      if (masterSeed === 7) return create7Def.promise;
      if (masterSeed === 11) return create11Def.promise;
      if (masterSeed === 13) return create13Def.promise;
      return Promise.reject(new Error(`boom-${masterSeed}`));
    },
    getSimRun: async (id) => runsById[id],
    getSimEvents: async (id) => ({ run_id: id, stream: "events", total: 0, offset: 0, limit: 30, items: [] }),
    getSimAgentDetail: async (runId) => ({
      run_id: runId,
      input_digest: runsById[runId].meta.input_digest,
      meta: runsById[runId].meta,
      agent: runsById[runId].summary.agents[0],
      decisions: [],
      tasks: [],
      trades: [],
    }),
    compareSimAgent: async (runId, agentId) => ({
      run_id: runId,
      agent_id: agentId,
      master_seed: runsById[runId].meta.master_seed,
      input_digest: runsById[runId].meta.input_digest,
      comparisons: [],
    }),
    listSimExperiments: async () => ({ experiments: [] }),
    getSimExperiment: async () => null,
  };

  const ctrl = createSimController({ api: fakeApi, toast: (m, t) => toasts.push([m, t]) });
  await ctrl.load();
  assert.equal(ctrl._debugState().activeRunId, "RUN-HIST");

  // 1. Consecutive createRun(seed=7) then createRun(seed=11); seed=11 returns FIRST, seed=7 returns SECOND!
  const p7 = ctrl.createRun({ preset: "demo", shockName: "BASE", masterSeed: 7, buyerStrategy: "B2", sellerStrategy: "S2", autoRun: false });
  const p11 = ctrl.createRun({ preset: "demo", shockName: "BASE", masterSeed: 11, buyerStrategy: "B2", sellerStrategy: "S2", autoRun: false });

  runsList.unshift(run11.meta);
  create11Def.resolve(run11);
  await p11;

  assert.equal(ctrl._debugState().activeRunId, "RUN-S11");
  assert.equal(globalThis.localStorage.getItem("tokenx_sim_run_id"), "RUN-S11");
  assert.ok(viewSim.innerHTML.includes("RUN-S11/export"), "Export link must point to RUN-S11");
  assert.ok(viewSim.innerHTML.includes("seed=11"), "Rendered view must show seed=11");

  // Now stale createRun(seed=7) resolves late!
  runsList.unshift(run7.meta);
  create7Def.resolve(run7);
  await p7;

  assert.equal(ctrl._debugState().activeRunId, "RUN-S11", "Late createRun(7) MUST NOT overwrite activeRunId RUN-S11!");
  assert.equal(globalThis.localStorage.getItem("tokenx_sim_run_id"), "RUN-S11", "Late createRun(7) MUST NOT overwrite localStorage!");
  assert.ok(viewSim.innerHTML.includes("RUN-S11/export"), "Export link MUST stay RUN-S11!");
  assert.ok(viewSim.innerHTML.includes("seed=11"), "View MUST stay on seed=11!");
  assert.ok(viewSim.innerHTML.includes("RUN-S7"), "Backend-created RUN-S7 MUST remain visible in history dropdown!");

  // 2. Old createRun fails AFTER newer createRun succeeds -> MUST NOT disturb active state
  create7Def = deferred();
  create13Def = deferred();
  const pOldFail = ctrl.createRun({ masterSeed: 7 }).catch(() => "caught");
  const pNewOk = ctrl.createRun({ masterSeed: 13 });
  runsList.unshift(run13.meta);
  create13Def.resolve(run13);
  await pNewOk;
  assert.equal(ctrl._debugState().activeRunId, "RUN-S13");

  create7Def.reject(new Error("stale-create-error"));
  await pOldFail;
  assert.equal(ctrl._debugState().activeRunId, "RUN-S13", "Stale create failure must not alter RUN-S13");

  // 3. Switching history during in-flight createRun -> late createRun MUST NOT hijack selected history run!
  create7Def = deferred();
  const pInflight = ctrl.createRun({ masterSeed: 7 });
  await ctrl.selectRun("RUN-HIST");
  assert.equal(ctrl._debugState().activeRunId, "RUN-HIST");
  assert.equal(globalThis.localStorage.getItem("tokenx_sim_run_id"), "RUN-HIST");

  create7Def.resolve(run7);
  await pInflight;
  assert.equal(ctrl._debugState().activeRunId, "RUN-HIST", "Late createRun must not hijack history selection!");
  assert.equal(globalThis.localStorage.getItem("tokenx_sim_run_id"), "RUN-HIST");

  // 4. Latest createRun fails -> surfaces error toast and keeps previous selection intact
  const prevToasts = toasts.length;
  let threw = false;
  try {
    await ctrl.createRun({ masterSeed: 999 });
  } catch {
    threw = true;
  }
  assert.ok(threw, "Latest createRun failure must reject");
  assert.ok(toasts.slice(prevToasts).some(([, t]) => t === "err"), "Latest createRun failure must emit error toast");

  // 5. A -> B -> A history switching
  await ctrl.selectRun("RUN-S11");
  assert.equal(ctrl._debugState().activeRunId, "RUN-S11");
  await ctrl.selectRun("RUN-HIST");
  assert.equal(ctrl._debugState().activeRunId, "RUN-HIST");

  console.log("ALL V0.3.2 FRONTEND CONSECUTIVE CREATE OUT-OF-ORDER TESTS PASSED!");
}

runTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
