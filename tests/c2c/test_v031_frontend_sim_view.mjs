/**
 * Automated Node.js regression tests for TokenX v0.3.1 Bug D:
 * - Cross-run state isolation when switching seed 7 -> seed 11 with same agent_id (wb_02)
 * - Out-of-order async response rejection (stale response arriving late MUST NOT overwrite newer run)
 * - A -> B -> A run switching & batch switching
 * - Legacy v0.3 report missing v0.3.1 fields displays explicit unavailable label (never silently 0)
 */

import assert from "node:assert/strict";
import { createSimController } from "../../web/dist/assets/sim_view.js";

// Minimal DOM & localStorage shim for headless Node testing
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

function makeRunPayload(runId, seed, digest) {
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
      events_processed: 100,
      status: "COMPLETED",
      finished: true,
      engine_version: "0.3.1",
    },
    status: "COMPLETED",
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
  const compareDeferred7 = deferred();
  const compareDeferred11 = deferred();
  const run7 = makeRunPayload("RUN-S7", 7, "DIGEST-7");
  const run11 = makeRunPayload("RUN-S11", 11, "DIGEST-11");

  const runsList = [run7.meta];
  const runsById = { "RUN-S7": run7, "RUN-S11": run11 };

  const expLegacy = {
    batch_id: "legacy_v03_batch",
    status: "COMPLETED",
    manifest: { batch_id: "legacy_v03_batch", code_version: "105ba4b", mode: "primary" },
    summary: {
      batch_id: "legacy_v03_batch",
      mode: "primary",
      is_quick_mode: false,
      preset: "standard",
      shocks: ["BASE"],
      n_seeds: 30,
      completed_runs: 90,
      elapsed_total_s: 15.9,
      config_digest: "old-cfg",
      paired_comparisons_by_shock: {
        BASE: {
          SB_B2_minus_B1: {
            n_seeds: 30,
            mean: 417.17,
            median: 438.5,
            win_count: 20,
            tie_count: 6,
            loss_count: 4,
            loss_prob: 0.1333,
            ci95_low: 208.53,
            ci95_high: 617.3,
            evidence_note: "legacy note",
          },
        },
      },
      paired_rows: [{ shock_name: "BASE", comparison: "SB_B2_minus_B1", master_seed: 1001, agent_id: "wb_02", diff_fen: 713 }],
      single_buyer_by_shock: {
        BASE: {
          B2: {
            n_seeds: 30,
            mean_net_utility_fen: 380.47,
            mean_cash_delta_fen: -1269.17,
            mean_tasks_completed: 16.57,
            mean_tasks_total: 43.03,
            mean_expired_units: 161.7,
            settled_buy_rate: 0.6667,
            mean_time_weighted_frozen_fen: 1304.0,
            // Intentionally missing v0.3.1 abs_negative_rate & settled_negative_rate!
          },
        },
      },
      single_seller_by_shock: {},
      market_wide_by_shock: {},
    },
    report_md: "legacy report",
  };

  const expDeferredA = deferred();
  const expDeferredB = deferred();
  const expNew = {
    batch_id: "v031_batch",
    status: "COMPLETED",
    manifest: { batch_id: "v031_batch", engine_version: "0.3.1", mode: "primary" },
    summary: {
      ...expLegacy.summary,
      batch_id: "v031_batch",
      engine_version: "0.3.1",
      paired_comparisons_by_shock: {
        BASE: {
          SB_B2_minus_B1: {
            ...expLegacy.summary.paired_comparisons_by_shock.BASE.SB_B2_minus_B1,
            mean: 494.8,
            underperform_rate: 0.1333,
          },
        },
      },
    },
    report_md: "v0.3.1 report",
  };

  const fakeApi = {
    getSimOptions: async () => ({
      presets: [{ id: "demo", agent_count: 12 }],
      shocks: [{ id: "BASE" }],
      buyer_strategies: ["B0", "B1", "B2", "B3"],
      seller_strategies: ["S0", "S1", "S2", "S3"],
    }),
    listSimRuns: async () => ({ runs: runsList }),
    createSimRun: async ({ masterSeed }) => {
      if (masterSeed === 11) {
        if (!runsList.some((r) => r.run_id === "RUN-S11")) runsList.unshift(run11.meta);
        return run11;
      }
      return run7;
    },
    getSimRun: async (id) => runsById[id],
    getSimEvents: async (id) => ({ run_id: id, stream: "events", total: 0, offset: 0, limit: 30, items: [] }),
    getSimAgentDetail: async (runId, agentId) => ({
      run_id: runId,
      meta: runsById[runId].meta,
      agent: runsById[runId].summary.agents[0],
      decisions: [],
      tasks: [],
      trades: [],
    }),
    compareSimAgent: (runId, agentId) => {
      if (runId === "RUN-S7") return compareDeferred7.promise;
      return compareDeferred11.promise;
    },
    listSimExperiments: async () => ({
      experiments: [
        { batch_id: "legacy_v03_batch", mode: "primary", preset: "standard", status: "COMPLETED" },
        { batch_id: "v031_batch", mode: "primary", preset: "standard", status: "COMPLETED", engine_version: "0.3.1" },
      ],
    }),
    getSimExperiment: (batchId) => {
      if (batchId === "legacy_v03_batch") return expDeferredA.promise;
      return expDeferredB.promise;
    },
  };

  const ctrl = createSimController({ api: fakeApi, toast: () => {} });
  assert.equal(typeof ctrl._debugState, "function", "Controller should expose read-only _debugState() for test verification");

  // Resolve initial experiment fetch so initial load() finishes cleanly
  expDeferredA.resolve(expLegacy);
  await ctrl.load();

  // Switch to agent view on RUN-S7 (wb_02) and start compare on seed 7 (DO NOT RESOLVE YET!)
  await ctrl.selectSubView("agent");
  const pCmp7 = ctrl.runAgentCompare();

  // Now create seed 11 BEFORE seed 7's compare even resolves!
  await ctrl.createRun({ preset: "demo", shockName: "BASE", masterSeed: 11, buyerStrategy: "B2", sellerStrategy: "S2", autoRun: false });
  assert.equal(ctrl._debugState().activeRunId, "RUN-S11");
  assert.equal(ctrl._debugState().agentCompare, null, "Switching to seed 11 MUST immediately clear seed 7 compare state");

  // Now resolve seed 7's STALE compare response late!
  compareDeferred7.resolve({
    run_id: "RUN-S7",
    agent_id: "wb_02",
    master_seed: 7,
    input_digest: "DIGEST-7",
    comparisons: [{ strategy: "B2", agent: run7.summary.agents[0], diff_vs_first_fen: 0 }],
  });
  await pCmp7;

  // Stale seed 7 response MUST BE IGNORED even though agent_id ('wb_02') is identical!
  assert.equal(ctrl._debugState().activeRunId, "RUN-S11");
  assert.equal(ctrl._debugState().agentCompare, null, "Late seed 7 compare response MUST NOT leak into seed 11 view!");
  assert.ok(!viewSim.innerHTML.includes("DIGEST-7"), "Rendered HTML on seed 11 MUST NOT contain seed 7 digest!");

  // Now run compare on seed 11 and verify it DOES commit properly
  compareDeferred11.resolve({
    run_id: "RUN-S11",
    agent_id: "wb_02",
    master_seed: 11,
    input_digest: "DIGEST-11",
    comparisons: [{ strategy: "B2", agent: run11.summary.agents[0], diff_vs_first_fen: 0 }],
  });
  await ctrl.runAgentCompare();
  assert.equal(ctrl._debugState().agentCompare?.run_id, "RUN-S11");
  assert.ok(viewSim.innerHTML.includes("DIGEST-11"));

  // Switch back to RUN-S7 (A -> B -> A) -> MUST clear seed 11's compare!
  await ctrl.selectRun("RUN-S7");
  assert.equal(ctrl._debugState().activeRunId, "RUN-S7");
  assert.equal(ctrl._debugState().agentCompare, null, "Switching back RUN-S11 -> RUN-S7 MUST clear RUN-S11 compare!");

  // Test out-of-order experiment switching + legacy report labeling
  await ctrl.selectSubView("paired");
  const slowA = deferred();
  const fastB = deferred();
  fakeApi.getSimExperiment = (bid) => (bid === "legacy_v03_batch" ? slowA.promise : fastB.promise);
  const pExpA = ctrl.selectExperiment("legacy_v03_batch");
  const pExpB = ctrl.selectExperiment("v031_batch");
  fastB.resolve(expNew);
  await pExpB;
  assert.equal(ctrl._debugState().activeBatchId, "v031_batch");
  assert.equal(ctrl._debugState().activeExperiment?.batch_id, "v031_batch");

  // Resolve slowA AFTER fastB -> MUST NOT overwrite v031_batch!
  slowA.resolve(expLegacy);
  await pExpA;
  assert.equal(ctrl._debugState().activeBatchId, "v031_batch");
  assert.equal(ctrl._debugState().activeExperiment?.batch_id, "v031_batch");

  // Explicitly select legacy_v03_batch and verify it displays legacy version badge & unavailable label (not 0)
  fakeApi.getSimExperiment = async () => expLegacy;
  await ctrl.selectExperiment("legacy_v03_batch");
  assert.ok(viewSim.innerHTML.includes("旧版"), "Legacy v0.3 batch must clearly indicate legacy version");
  assert.ok(viewSim.innerHTML.includes("不可用"), "Missing v0.3.1 fields on legacy batch must show 不可用 rather than 0");
  assert.ok(!viewSim.innerHTML.includes("亏损概率"), "Ambiguous label 亏损概率 must be replaced with 相对跑输率");

  console.log("ALL FRONTEND BUG D REGRESSION TESTS PASSED!");
}

runTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
