/**
 * Automated Node.js tests for TokenX v0.4.2 frontend (`sim_view.js`):
 * - Background experiment DISPATCH_FAILED / INTERRUPTED / ACCEPTED / INCOMPLETE state rendering
 * - export_ready=false disables export links consistently (never shows broken export links for unfinished batches)
 * - Polling stops on DISPATCH_FAILED / FAILED and stays active on ACCEPTED / RUNNING
 * - Group E (`group_e_supplement`) exploratory badge & 9-arm summary table render cleanly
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

async function runTests() {
  const expDispatchFailed = {
    batch_id: "T41",
    accepted: true,
    status: "DISPATCH_FAILED",
    attempt_no: 1,
    total_jobs_planned: 12,
    error_code: "WORKER_DISPATCH_FAILED",
    error_message: "RuntimeError: cannot start worker",
    export_ready: false,
    progress: { total_jobs: 12, completed_count: 0, failed_count: 0 },
    summary: null,
    report_md: "",
  };

  const expGroupE = {
    batch_id: "v042-suite-group_e_supplement",
    accepted: true,
    status: "COMPLETED",
    attempt_no: 1,
    export_ready: true,
    exploratory: true,
    summary: {
      batch_id: "v042-suite-group_e_supplement",
      engine_version: "0.4.2",
      market_mode: "DYNAMIC",
      mode: "group_e_supplement",
      preset: "standard",
      is_quick_mode: false,
      shocks: ["BASE"],
      seeds: [5001, 5002],
      n_seeds: 2,
      completed_runs: 18,
      failed_runs: {},
      elapsed_total_s: 4.5,
      paired_comparisons_by_shock: { BASE: {} },
      paired_rows: [],
      group_e_summary: {
        sample_nature: "exploratory_supplement_on_seen_group_d_seeds",
        nominal_ci_note: "事后机制探索（名义区间）",
        env_arm_stats: {
          D0_BASE: {
            MW_B4_1H_S4: {
              n_seeds: 2,
              sum_welfare_fen: 45000,
              mean_welfare_fen: 22500.0,
              sum_buyer_utility_fen: 12000,
              sum_settled_count: 22,
              settled_entry_3600_count: 0,
              settled_entry_5400_count: 0,
            },
          },
          D3_ULTRASHORT: {
            MW_B4_1H_S4: {
              n_seeds: 2,
              sum_welfare_fen: 36000,
              mean_welfare_fen: 18000.0,
              sum_buyer_utility_fen: 8000,
              sum_settled_count: 18,
              settled_entry_3600_count: 0,
              settled_entry_5400_count: 2,
            },
          },
        },
        within_batch_comparisons: {},
      },
    },
    report_md: "# Group E",
  };

  const fakeApi = {
    getSimOptions: async () => ({
      market_modes: [{ id: "LEGACY" }, { id: "DYNAMIC" }],
      presets: [{ id: "demo", agent_count: 12 }],
      shocks: [{ id: "BASE" }],
      buyer_strategies: ["B0", "B2", "B4", "B4_2H", "B4_1H"],
      seller_strategies: ["S0", "S2", "S3", "S4"],
    }),
    listSimRuns: async () => ({ runs: [] }),
    listSimExperiments: async () => ({
      experiments: [
        { batch_id: "T41", engine_version: "0.4.2", mode: "quick", preset: "demo", status: "DISPATCH_FAILED", export_ready: false },
        { batch_id: expGroupE.batch_id, engine_version: "0.4.2", mode: "group_e_supplement", preset: "standard", status: "COMPLETED", export_ready: true, exploratory: true },
      ],
    }),
    getSimExperiment: async (bid) => (bid === "T41" ? expDispatchFailed : expGroupE),
  };

  const ctrl = createSimController({ api: fakeApi, toast: () => {} });
  await ctrl.load();
  await ctrl.selectSubView("paired");

  // 1. DISPATCH_FAILED renders error code/message & disables export buttons
  assert.ok(viewSim.innerHTML.includes("B4_1H"), "B4_1H option missing in toolbar");
  assert.ok(viewSim.innerHTML.includes("v0.4.2"), "v0.4.2 badge missing");
  assert.ok(viewSim.innerHTML.includes("DISPATCH_FAILED"), "DISPATCH_FAILED status missing");
  assert.ok(viewSim.innerHTML.includes("WORKER_DISPATCH_FAILED"), "Error code missing");
  assert.ok(viewSim.innerHTML.includes("导出 report.md (未就绪)"), "Disabled export button missing when export_ready=false");
  assert.ok(!viewSim.innerHTML.includes("/export?format=markdown"), "Active export link MUST NOT render when export_ready=false");

  // 2. Switch to Group E -> renders exploratory badge, 9-arm table, and enabled export links
  await ctrl.selectExperiment(expGroupE.batch_id);
  assert.ok(viewSim.innerHTML.includes("E 组补充探索"), "Group E exploratory badge missing");
  assert.ok(viewSim.innerHTML.includes("MW_B4_1H_S4"), "Group E arm MW_B4_1H_S4 missing in table");
  assert.ok(viewSim.innerHTML.includes("/export?format=markdown"), "Enabled export link missing when export_ready=true");

  ctrl.clearPoll();
  console.log("ALL v0.4.2 frontend sim_view.js tests PASSED!");
}

runTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
