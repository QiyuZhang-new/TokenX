import { TokenXApi } from "./api.js";
import { renderValuationCurveSvg } from "./chart.js";
import { createSimController } from "./sim_view.js";

const DEFAULT_WEEKLY_PARAMS = {
  tasks_per_hour: 5,
  value_per_task_cny: 1.0,
  fixed_cost_cny: 1.0,
  low_cost_bp: 50,
  low_prob_pct: 25,
  normal_cost_bp: 100,
  normal_prob_pct: 50,
  high_cost_bp: 200,
  high_prob_pct: 25,
};

const DEFAULT_FIXED_PARAMS = {
  value_per_1000_points_cny: 3.0,
  max_points_per_hour: 1000,
  fixed_cost_cny: 1.0,
};

const appState = {
  activeTab: "market",
  activeUserId: localStorage.getItem("tokenx_c2c_user") || "buyer_chen",
  system: null,
  market: {
    contractType: "",
    planId: "",
    sortBy: "priority",
    orders: [],
    selectedOrderId: null,
    selectedEvaluation: null,
    minRemainingHours: 0,
    weeklyParams: { ...DEFAULT_WEEKLY_PARAMS },
    fixedParams: { ...DEFAULT_FIXED_PARAMS },
    paramsOpen: false,
    book: {
      planId: "",
      quantityUnits: "",
      referenceExpiryAt: "",
      data: null,
    },
    bidForm: {
      mode: "stepped", // "stepped" | "single"
      planId: "PLAN-PRO100-WEEKLY",
      quantityInput: 30, // pp for WEEKLY, points for FIXED
      expiresAt: "2026-12-31 19:00:00",
      tiers: [
        { hours: 2, priceCny: 12 },
        { hours: 4, priceCny: 17 },
        { hours: 8, priceCny: 24 },
      ],
      preview: null,
      suggestion: null,
    },
  },
  positions: [],
  ordersCenter: {
    subTab: "pending",
    scope: "user",
    data: null,
  },
  ledger: {
    scope: "user",
    entryType: "",
    data: null,
  },
};

const api = new TokenXApi(() => appState.activeUserId);
const simController = createSimController({ api, toast });

function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtFen(fen) {
  const n = Number(fen || 0) / 100;
  return `¥${n.toFixed(2)}`;
}

function fmtSignedFen(fen) {
  const n = Number(fen || 0) / 100;
  const sign = n > 0 ? "+" : "";
  return `${sign}¥${n.toFixed(2)}`;
}

function fmtDurationSec(sec) {
  const s = Number(sec || 0);
  if (s <= 0) return "0秒";
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  const parts = [];
  if (h > 0) parts.push(`${h}小时`);
  if (m > 0) parts.push(`${m}分`);
  if (r > 0 || parts.length === 0) parts.push(`${r}秒`);
  return parts.join("");
}

function fmtStatusBadge(status) {
  const map = {
    OPEN: ["挂单中", "badge-weekly"],
    LOCKED: ["已匹配待交割", "badge-warn"],
    PENDING: ["待交割", "badge-warn"],
    PENDING_SETTLEMENT: ["待交割", "badge-warn"],
    SETTLED: ["已交割成交", "badge-pos"],
    CANCELLED: ["已撤销", "badge-muted"],
    EXPIRED: ["已过期", "badge-muted"],
    FAILED: ["交割失败取消", "badge-neg"],
    TIMEOUT: ["交割超时取消", "badge-neg"],
  };
  const [label, cls] = map[status] || [status, "badge-muted"];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

function fmtMatchMode(mode) {
  const map = {
    MANUAL_BUY: "手动直购",
    AUTO_BID_TAKER: "自动撮合(买方吃单 P=A)",
    AUTO_ASK_TAKER: "自动撮合(卖方吃单 P=B)",
    AUTO_MARKDOWN_TAKER: "临期降价触发撮合(P=B)",
  };
  return map[mode] || mode || "-";
}

function fmtRole(role) {
  if (role === "BUYER") return "买方";
  if (role === "SELLER") return "卖方";
  return role;
}

function toast(message, type = "ok") {
  const host = document.getElementById("toast-host");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  host.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 5200);
}

function openModal(title, html, onBind) {
  document.getElementById("modal-title").textContent = title;
  const body = document.getElementById("modal-body");
  body.innerHTML = html;
  document.getElementById("modal-backdrop").classList.remove("hidden");
  if (onBind) onBind(body);
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.add("hidden");
  document.getElementById("modal-body").innerHTML = "";
}

function buildValuationPayload(contractType) {
  if (contractType === "WEEKLY") {
    const p = appState.market.weeklyParams;
    return {
      tasks_per_hour: Number(p.tasks_per_hour),
      value_per_task_cny: Number(p.value_per_task_cny),
      fixed_cost_cny: Number(p.fixed_cost_cny),
      scenarios: [
        { name: "low", cost_bp: Number(p.low_cost_bp), prob_pct: Number(p.low_prob_pct) },
        { name: "normal", cost_bp: Number(p.normal_cost_bp), prob_pct: Number(p.normal_prob_pct) },
        { name: "high", cost_bp: Number(p.high_cost_bp), prob_pct: Number(p.high_prob_pct) },
      ],
    };
  }
  const p = appState.market.fixedParams;
  return {
    value_per_1000_points_cny: Number(p.value_per_1000_points_cny),
    max_points_per_hour: Number(p.max_points_per_hour),
    fixed_cost_cny: Number(p.fixed_cost_cny),
  };
}

function getPlanById(planId) {
  const plans = (appState.system && appState.system.plans) || [];
  return plans.find((p) => p.plan_id === planId) || plans[0] || null;
}

function buildBidSubmissionPayload() {
  const bf = appState.market.bidForm;
  const plan = getPlanById(bf.planId);
  if (!plan) throw new Error("未选择有效套餐产品");
  const isWeekly = plan.contract_type === "WEEKLY";
  const rawQty = Number(bf.quantityInput);
  const qtyUnits = isWeekly ? Math.round(rawQty * 100) : Math.round(rawQty);
  const activeTiers = bf.mode === "single" ? bf.tiers.slice(0, 1) : bf.tiers;
  const tiers = activeTiers.map((t) => ({
    min_remaining_s: Math.round(Number(t.hours) * 3600),
    limit_fen: Math.round(Number(t.priceCny) * 100),
  }));
  return {
    planId: plan.plan_id,
    quantityUnits: qtyUnits,
    expiresAt: bf.expiresAt.trim(),
    tiers,
  };
}

// ---------------------------------------------------------------------------
// Data Loading & Topbar Sync
// ---------------------------------------------------------------------------
async function refreshTopbar() {
  const state = await api.getState();
  appState.system = state;
  if (state.active_user && state.active_user.user_id !== appState.activeUserId) {
    appState.activeUserId = state.active_user.user_id;
    localStorage.setItem("tokenx_c2c_user", appState.activeUserId);
  }

  const sel = document.getElementById("topbar-user-select");
  sel.innerHTML = state.users
    .map(
      (u) =>
        `<option value="${esc(u.user_id)}" ${u.user_id === appState.activeUserId ? "selected" : ""}>${esc(
          u.display_name
        )}</option>`
    )
    .join("");

  const cur = state.active_user;
  document.getElementById("topbar-avail-cash").textContent = cur ? `¥${cur.available_cny}` : "¥0.00";
  const frozenEl = document.getElementById("topbar-frozen-cash");
  frozenEl.textContent = cur ? `¥${cur.frozen_cny}` : "¥0.00";
  if (cur) {
    frozenEl.title = `挂买单冻结 ¥${cur.open_bid_frozen_cny} + 待交割冻结 ¥${cur.pending_settlement_frozen_cny}`;
  }
  document.getElementById("topbar-clock").textContent = `${state.clock.display} CST`;

  const pill = document.getElementById("topbar-conservation");
  const ok = state.conservation && state.conservation.ok;
  pill.className = `env-pill ${ok ? "ok" : "err"}`;
  pill.innerHTML = `<span class="dot"></span><span>模拟环境 · ${ok ? "守恒正常" : "守恒异常"}</span>`;

  const pendingCnt = (state.stats && state.stats.pending_settlements) || 0;
  const simTab = document.querySelector('.nav-tab[data-tab="simulator"]');
  const ordTab = document.querySelector('.nav-tab[data-tab="orders"]');
  if (simTab) {
    simTab.innerHTML = pendingCnt > 0 ? `模拟控制台 <span class="badge badge-warn mono">${pendingCnt}</span>` : "模拟控制台";
  }
  if (ordTab) {
    ordTab.innerHTML = pendingCnt > 0 ? `订单中心 <span class="badge badge-warn mono">${pendingCnt}</span>` : "订单中心";
  }
}

async function refreshActiveTab() {
  try {
    await refreshTopbar();
    if (appState.activeTab === "market") {
      await loadMarketView();
    } else if (appState.activeTab === "positions") {
      await loadPositionsView();
    } else if (appState.activeTab === "orders") {
      await loadOrdersView();
    } else if (appState.activeTab === "ledger") {
      await loadLedgerView();
    } else if (appState.activeTab === "simulator") {
      await loadSimulatorView();
    } else if (appState.activeTab === "sim") {
      await simController.load();
    }
  } catch (err) {
    toast(err.message || "加载数据失败", "err");
  }
}

function switchTab(tabName) {
  appState.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${tabName}`);
  });
  refreshActiveTab();
}

// ---------------------------------------------------------------------------
// View 1: Trading Market (Cross-Expiry Two-Sided Book + Stepped Bid + Valuation)
// ---------------------------------------------------------------------------
async function loadMarketView() {
  const m = appState.market;
  const [ordersResp, bookResp] = await Promise.all([
    api.getMarketOrders({
      contractType: m.contractType,
      planId: m.planId,
      sortBy: m.sortBy,
    }),
    api.getMarketBook({
      planId: m.book.planId,
      quantityUnits: m.book.quantityUnits,
      referenceExpiryAt: m.book.referenceExpiryAt,
    }),
  ]);
  m.orders = ordersResp.orders;
  m.book.data = bookResp;
  if (!m.book.planId && bookResp.instrument) {
    m.book.planId = bookResp.instrument.plan_id;
    m.book.quantityUnits = String(bookResp.instrument.quantity_units);
  }
  if (!m.book.referenceExpiryAt && bookResp.reference_expiry_iso) {
    m.book.referenceExpiryAt = bookResp.reference_expiry_iso;
  }

  if (!m.selectedOrderId || !m.orders.some((o) => o.order_id === m.selectedOrderId)) {
    m.selectedOrderId = m.orders.length ? m.orders[0].order_id : null;
  }

  if (m.selectedOrderId) {
    const selOrd = m.orders.find((o) => o.order_id === m.selectedOrderId);
    m.selectedEvaluation = await api.evaluateOrder(m.selectedOrderId, {
      minRemainingMinutes: Math.max(0, Math.round(Number(m.minRemainingHours || 0) * 60)),
      params: buildValuationPayload(selOrd.contract_type),
    });
  } else {
    m.selectedEvaluation = null;
  }

  renderMarketView();
}

async function refreshSelectedEvaluation() {
  const m = appState.market;
  if (!m.selectedOrderId) return;
  const selOrd = m.orders.find((o) => o.order_id === m.selectedOrderId);
  if (!selOrd) return;
  try {
    m.selectedEvaluation = await api.evaluateOrder(m.selectedOrderId, {
      minRemainingMinutes: Math.max(0, Math.round(Number(m.minRemainingHours || 0) * 60)),
      params: buildValuationPayload(selOrd.contract_type),
    });
    renderMarketInspector();
  } catch (err) {
    toast(err.message, "err");
  }
}

function renderCrossExpiryBookPanel() {
  const bd = appState.market.book.data;
  if (!bd) return "";
  const inst = bd.instrument;
  const curKey = `${inst.plan_id}|${inst.quantity_units}`;

  const askRows = bd.asks.length
    ? bd.asks
        .map((a) => {
          const isOwn = a.seller_user_id === appState.activeUserId;
          const mdBadge = a.auto_markdown
            ? `<div class="text-warn" style="font-size:10px">临期降价: ${esc(a.auto_markdown.trigger_display.slice(5, 16))} → ¥${esc(a.auto_markdown.target_price_cny)} ${a.auto_markdown.triggered ? "(已触发)" : ""}</div>`
            : "";
          return `
            <tr>
              <td class="mono"><strong>${esc(a.order_id)}</strong> <span class="badge badge-muted">#${a.priority_seq}</span><div class="text-muted" style="font-size:10px">${esc(a.seller_name)}</div></td>
              <td class="mono"><div>E: ${esc(a.quota_expires_display.slice(5, 16))}</div><div class="text-muted" style="font-size:10px">剩 ${esc(a.remaining_display)} · 周期 ${esc(a.cycle_id)}</div></td>
              <td class="num-col mono"><strong>¥${esc(a.ask_price_cny)}</strong>${mdBadge}</td>
              <td class="num-col">
                ${
                  isOwn
                    ? `<span class="badge badge-muted">本人挂单</span>`
                    : `<button class="btn btn-sm" data-book-inspect="${esc(a.order_id)}">估值/直购</button>`
                }
              </td>
            </tr>
          `;
        })
        .join("")
    : `<tr><td colspan="4" class="empty-state">该品种当前无在售卖单（支持先挂主动买单等待）</td></tr>`;

  const bidRows = bd.bids_for_reference_expiry.length
    ? bd.bids_for_reference_expiry
        .map((b) => {
          const tiersText = (b.tiers || [])
            .map((t, i) => {
              const hit = b.eligible && b.matched_tier_index === i;
              return `<span class="badge ${hit ? "badge-pos" : "badge-muted"}" style="margin-right:3px">≥${esc(t.min_remaining_display)}:¥${esc(t.limit_cny)}</span>`;
            })
            .join("");
          return `
            <tr>
              <td class="mono">
                <strong>${esc(b.buy_order_id)}</strong> <span class="badge badge-muted">#${b.priority_seq}</span>
                <div class="text-muted" style="font-size:10px">${esc(b.buyer_name)} · Lb ${esc(b.expires_display.slice(11, 16))}</div>
              </td>
              <td class="num-col mono">
                ${
                  b.eligible
                    ? `<strong class="text-pos">¥${esc(b.effective_bid_cny)}</strong><div class="text-muted" style="font-size:10px">预留上限 M=¥${esc(b.max_limit_cny)}</div>`
                    : `<span class="text-neg">不满足</span><div class="text-muted" style="font-size:10px">${esc(b.reject_reason)}</div>`
                }
              </td>
              <td class="mono" style="font-size:11px">
                <div>D: ${esc(b.delivery_deadline_display.slice(11, 19))} · R: ${fmtDurationSec(b.effective_remaining_s)}</div>
                <div style="margin-top:2px">${tiersText}</div>
              </td>
            </tr>
          `;
        })
        .join("")
    : `<tr><td colspan="3" class="empty-state">该品种当前无在簿买单</td></tr>`;

  return `
    <div class="panel" style="margin-bottom:12px">
      <div class="panel-header">
        <div class="panel-title">
          <span>跨期限双向盘口</span>
          <span class="badge ${inst.contract_type === "WEEKLY" ? "badge-weekly" : "badge-fixed"}">${esc(inst.plan_name)} · ${esc(inst.quantity_display)} · 规则 ${esc(inst.rule_version)}</span>
        </div>
        <div class="toolbar">
          <select id="book-inst-select" class="ctrl" title="选择跨期限品种与精确数量">
            ${bd.available_instruments
              .map((it) => {
                const k = `${it.plan_id}|${it.quantity_units}`;
                return `<option value="${esc(k)}" ${k === curKey ? "selected" : ""}>${esc(it.plan_name)} · ${esc(it.quantity_display)}</option>`;
              })
              .join("")}
          </select>
          <select id="book-ref-exp-select" class="ctrl mono" title="选择参考到期时刻 E 计算有效买盘">
            ${bd.reference_expiries
              .map(
                (re) =>
                  `<option value="${esc(re.iso)}" ${re.epoch_s === bd.reference_expiry_at_s ? "selected" : ""}>参考到期 E: ${esc(re.display)}</option>`
              )
              .join("")}
          </select>
          <input id="book-ref-exp-custom" class="ctrl mono" style="width:168px" value="${esc(bd.reference_expiry_display)}" title="也可自定义参考到期时刻(北京时间)" />
          <button id="book-ref-apply" class="btn btn-sm btn-primary">按此 E 投影买盘</button>
        </div>
      </div>
      <div class="panel-body">
        <div class="book-split">
          <div style="border:1px solid var(--border);border-radius:5px;overflow:hidden">
            <div class="panel-header" style="padding:6px 10px">
              <div class="panel-title" style="font-size:12px">真实卖盘 OPEN ASKs（保留原到期 E 与原批次条款）</div>
              <span class="badge badge-muted mono">${bd.asks.length} 笔</span>
            </div>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>卖单 / 序号</th><th>原到期 E / 周期</th><th class="num-col">当前要价 A</th><th class="num-col">操作</th></tr></thead>
                <tbody>${askRows}</tbody>
              </table>
            </div>
          </div>

          <div style="border:1px solid var(--border);border-radius:5px;overflow:hidden">
            <div class="panel-header" style="padding:6px 10px">
              <div class="panel-title" style="font-size:12px">参考到期 <span class="mono text-accent">${esc(bd.reference_expiry_display.slice(5, 16))}</span> 下的有效买盘</div>
              <span class="badge badge-pos mono">合格 ${bd.eligible_bid_count_for_reference_expiry} / 在簿 ${bd.total_open_bid_count} 张</span>
            </div>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>买单 / 序号</th><th class="num-col">有效买价 B</th><th>D / R / 授权限价档位</th></tr></thead>
                <tbody>${bidRows}</tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
      <div class="inline-note">说明：${esc(bd.disclaimer)}</div>
    </div>
  `;
}

function renderBidComposerPanel() {
  const bf = appState.market.bidForm;
  const plans = (appState.system && appState.system.plans) || [];
  const plan = getPlanById(bf.planId) || plans[0];
  const isWeekly = !plan || plan.contract_type === "WEEKLY";
  const activeTiers = bf.mode === "single" ? bf.tiers.slice(0, 1) : bf.tiers;
  const maxPriceCny = activeTiers.reduce((acc, t) => Math.max(acc, Number(t.priceCny || 0)), 0);
  const qtyUnits = isWeekly ? Math.round(Number(bf.quantityInput || 0) * 100) : Math.round(Number(bf.quantityInput || 0));
  const tokenRef = plan ? qtyUnits * Number(plan.token_equiv_per_unit || 0) : 0;

  const tierRowsHtml = activeTiers
    .map(
      (t, idx) => `
      <div class="tier-row" data-tier-idx="${idx}">
        <span class="badge badge-muted mono">档 ${idx + 1}${idx === 0 ? " (H)" : ""}</span>
        <div style="display:flex;align-items:center;gap:4px">
          <input class="ctrl mono" style="width:100%" type="number" step="0.5" min="0.01" data-tier-hours="${idx}" value="${t.hours}" />
          <span class="text-muted" style="font-size:11px;white-space:nowrap">小时 (${Math.round(Number(t.hours || 0) * 3600)}s)</span>
        </div>
        <div style="display:flex;align-items:center;gap:4px">
          <input class="ctrl mono" style="width:100%" type="number" step="0.5" min="0.01" data-tier-price="${idx}" value="${t.priceCny}" />
          <span class="text-muted" style="font-size:11px;white-space:nowrap">元</span>
        </div>
        <div style="text-align:right">
          ${
            bf.mode === "stepped" && bf.tiers.length > 1
              ? `<button type="button" class="btn btn-danger btn-sm" data-tier-del="${idx}">删</button>`
              : `<span class="text-muted" style="font-size:10px">${idx === 0 ? "最低门槛" : ""}</span>`
          }
        </div>
      </div>
    `
    )
    .join("");

  let suggestionHtml = "";
  if (bf.suggestion) {
    const s = bf.suggestion;
    suggestionHtml = `
      <div class="alert alert-info" style="margin-top:8px">
        <div><strong>模型估值建议（仅供参考，须确认后才作为授权限价）：</strong>${esc(s.notice)}</div>
        <div class="mono" style="margin-top:4px;font-size:11px">
          ${s.tiers
            .map((t) => `≥${fmtDurationSec(t.min_remaining_s)}: 模型max_bid ¥${(t.model_max_bid_fen / 100).toFixed(2)}（保守 ¥${(t.model_conservative_fen / 100).toFixed(2)}）`)
            .join(" ｜ ")}
        </div>
      </div>
    `;
  }

  let previewHtml = "";
  if (bf.preview) {
    const pv = bf.preview;
    const candRows = (pv.candidates || [])
      .map(
        (c) => `
        <tr class="${c.eligible && pv.selected && pv.selected.order_id === c.order_id ? "selected" : ""}">
          <td class="mono">#${c.rank} ${esc(c.order_id)}</td>
          <td class="mono">${esc(c.quota_expires_display.slice(5, 16))}</td>
          <td class="mono">${esc(c.delivery_deadline_display.slice(11, 19))}</td>
          <td class="mono">${fmtDurationSec(c.effective_remaining_s)}</td>
          <td class="mono">${c.matched_tier_index >= 0 ? `档${c.matched_tier_index + 1} (≥${fmtDurationSec(c.matched_tier_min_remaining_s)})` : "-"}</td>
          <td class="num-col mono">¥${esc(c.effective_bid_cny)}</td>
          <td class="num-col mono">¥${esc(c.ask_price_cny)}</td>
          <td class="num-col mono ${c.savings_fen >= 0 ? "text-pos" : "text-neg"}">${fmtSignedFen(c.savings_fen)}</td>
          <td>${
            c.eligible
              ? `<span class="badge badge-pos">可成交 P=¥${esc(c.locked_price_cny)}</span>`
              : `<span class="badge badge-muted">${esc(c.reject_reason)}</span>`
          }</td>
        </tr>
      `
      )
      .join("");
    previewHtml = `
      <div style="margin-top:10px;border:1px solid var(--border);border-radius:5px;overflow:hidden">
        <div class="panel-header" style="padding:6px 10px">
          <div class="panel-title" style="font-size:12px">
            买单撮合预览（只读，不冻结不写库）
            ${
              pv.matched
                ? `<span class="badge badge-pos">预计成交 ${esc(pv.selected.order_id)} · 锁定价 P=¥${esc(pv.selected.locked_price_cny)} · 相对限价节省 ¥${esc(pv.selected.savings_cny)}</span>`
                : `<span class="badge badge-warn">预计留簿挂单：${esc(pv.unmatched_reason)}</span>`
            }
          </div>
          <span class="mono text-muted" style="font-size:11px">需预留最高价 M=¥${esc(pv.max_limit_cny)}（可用 ¥${esc(pv.buyer_available_cny)}）</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>排序/卖单</th>
                <th>到期 E</th>
                <th>截止 D</th>
                <th>有效 R</th>
                <th>命中档</th>
                <th class="num-col">有效买价 B</th>
                <th class="num-col">卖价 A</th>
                <th class="num-col">相对限价节省(B−A)</th>
                <th>状态 / 未成交原因</th>
              </tr>
            </thead>
            <tbody>${candRows || `<tr><td colspan="9" class="empty-state">盘口无同规格卖单，提交后将以 OPEN 挂单入簿等待</td></tr>`}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  return `
    <div class="panel" style="margin-bottom:12px">
      <div class="panel-header">
        <div class="panel-title">
          <span>主动买单委托（按剩余可用时间阶梯限价 / 自动撮合）</span>
        </div>
        <div class="pill-group" id="bid-mode-pills">
          <button type="button" class="pill-btn ${bf.mode === "stepped" ? "active" : ""}" data-bid-mode="stepped">阶梯限价 (1–8 档)</button>
          <button type="button" class="pill-btn ${bf.mode === "single" ? "active" : ""}" data-bid-mode="single">普通限价 (单档)</button>
        </div>
      </div>
      <div class="panel-body">
        <div class="form-grid" style="margin-bottom:8px">
          <div class="field">
            <label>标的套餐产品</label>
            <select id="bid-plan-id" class="ctrl">
              ${plans
                .map(
                  (p) =>
                    `<option value="${esc(p.plan_id)}" ${bf.planId === p.plan_id ? "selected" : ""}>${esc(p.name)} (${p.contract_type})</option>`
                )
                .join("")}
            </select>
          </div>
          <div class="field">
            <label>精确数量 (${isWeekly ? `pp，底层 ${qtyUnits} bp` : "整数点"})</label>
            <input id="bid-qty" class="ctrl mono" type="number" step="${isWeekly ? "1" : "100"}" min="1" value="${bf.quantityInput}" />
          </div>
          <div class="field">
            <label>买单失效时刻 Lb (北京时间)</label>
            <input id="bid-expires" class="ctrl mono" value="${esc(bf.expiresAt)}" />
          </div>
          <div class="field">
            <label>辅助参考 Token（非交割/非授权限价）</label>
            <div class="ctrl mono text-muted" style="line-height:1.5">${tokenRef > 0 ? `≈ ${(tokenRef / 1e6).toFixed(2)}M 参考Token` : "-"}</div>
          </div>
        </div>

        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;flex-wrap:wrap;gap:6px">
          <span style="font-size:12px;font-weight:600;color:var(--text-secondary)">买方主动授权限价曲线（时间门槛严格递增，价格不下降；只买一包，按最高档预留冻结）</span>
          <div style="display:flex;gap:6px">
            <button type="button" id="btn-suggest-tiers" class="btn btn-sm">从估值模型生成建议</button>
            ${
              bf.mode === "stepped" && bf.tiers.length < 8
                ? `<button type="button" id="btn-add-tier" class="btn btn-sm">+ 添加档位</button>`
                : ""
            }
          </div>
        </div>

        <div id="bid-tiers-container">${tierRowsHtml}</div>
        ${suggestionHtml}

        <div class="form-row" style="margin-top:10px;margin-bottom:0;justify-content:space-between">
          <span class="mono text-sec" style="font-size:12px">最高限价预留冻结 M = <strong class="text-warn">¥${maxPriceCny.toFixed(2)}</strong>（成交后按 P 锁定并即时退回 M−P）</span>
          <div style="display:flex;gap:8px">
            <button type="button" id="btn-preview-bid" class="btn">预览撮合</button>
            <button type="button" id="btn-submit-bid" class="btn btn-buy">提交买单（预留 ¥${maxPriceCny.toFixed(2)}）</button>
          </div>
        </div>
        ${previewHtml}
      </div>
    </div>
  `;
}

function renderMarketView() {
  const m = appState.market;
  const plans = (appState.system && appState.system.plans) || [];
  const container = document.getElementById("view-market");

  const rowsHtml = m.orders.length
    ? m.orders
        .map((o) => {
          const isSelected = o.order_id === m.selectedOrderId;
          const isOwn = o.seller_user_id === appState.activeUserId;
          const profitFen = o.valuation.expected_profit_fen;
          const profitCls = profitFen >= 0 ? "text-pos" : "text-neg";
          const expiryWarn = o.remaining_s <= 2.5 * 3600 ? "text-warn" : "";
          const cBadge =
            o.contract_type === "WEEKLY"
              ? `<span class="badge badge-weekly">WEEKLY</span>`
              : `<span class="badge badge-fixed">FIXED</span>`;
          const mdTag = o.auto_markdown
            ? `<div class="text-warn" style="font-size:10px">临期降价: ${esc(o.auto_markdown.trigger_display.slice(11, 16))} → ¥${esc(o.auto_markdown.target_price_cny)}</div>`
            : "";
          return `
            <tr class="clickable ${isSelected ? "selected" : ""}" data-order-row="${esc(o.order_id)}">
              <td>
                <div class="mono" style="font-weight:700">${esc(o.order_id)} <span class="badge badge-muted">#${o.spec_rank}</span></div>
                <div class="text-muted" style="font-size:11px">${esc(o.seller_name)} · seq ${o.priority_seq}</div>
              </td>
              <td>
                <div style="display:flex;align-items:center;gap:5px">${cBadge}<strong>${esc(o.plan_name)}</strong></div>
                <div class="text-muted" style="font-size:11px">周期 ${esc(o.cycle_id)} · ${esc(o.plan_tier)}</div>
                ${mdTag}
              </td>
              <td class="num-col mono"><div style="font-weight:700">${esc(o.quantity_display)}</div></td>
              <td class="num-col mono">
                <div class="${expiryWarn}" style="font-weight:600">${esc(o.remaining_display)}</div>
                <div class="text-muted" style="font-size:10px">E: ${esc(o.quota_expires_short)}</div>
              </td>
              <td class="num-col mono" style="font-weight:700;font-size:13px">¥${esc(o.ask_price_cny)}</td>
              <td class="num-col mono text-sec">${esc(o.unit_price_display)}</td>
              <td class="num-col mono">
                <div>¥${esc(o.valuation.max_bid_cny)}</div>
                <div class="${profitCls}" style="font-size:11px">${fmtSignedFen(profitFen)}</div>
              </td>
              <td class="num-col">
                ${
                  isOwn
                    ? `<button class="btn btn-sm" disabled title="禁止自成交">本人挂单</button>`
                    : `<button class="btn btn-buy btn-sm" data-quick-buy="${esc(o.order_id)}">直购</button>`
                }
              </td>
            </tr>
          `;
        })
        .join("")
    : `<tr><td colspan="8" class="empty-state">当前筛选条件下暂无在售卖单</td></tr>`;

  container.innerHTML = `
    ${renderCrossExpiryBookPanel()}
    <div class="market-grid">
      <div>
        ${renderBidComposerPanel()}
        <div class="panel">
          <div class="panel-header">
            <div class="panel-title">
              <span>全部在售卖单（v0.1 估值比较与指定直购）</span>
              <span class="badge badge-muted mono">${m.orders.length} 笔在售</span>
            </div>
            <div class="toolbar">
              <div class="pill-group" id="mkt-type-pills">
                <button class="pill-btn ${m.contractType === "" ? "active" : ""}" data-ctype="">全部</button>
                <button class="pill-btn ${m.contractType === "WEEKLY" ? "active" : ""}" data-ctype="WEEKLY">WEEKLY</button>
                <button class="pill-btn ${m.contractType === "FIXED" ? "active" : ""}" data-ctype="FIXED">FIXED</button>
              </div>
              <select id="mkt-plan-filter" class="ctrl">
                <option value="">全部套餐</option>
                ${plans
                  .map(
                    (p) =>
                      `<option value="${esc(p.plan_id)}" ${m.planId === p.plan_id ? "selected" : ""}>${esc(p.name)}</option>`
                  )
                  .join("")}
              </select>
              <select id="mkt-sort-select" class="ctrl">
                <option value="priority" ${m.sortBy === "priority" ? "selected" : ""}>价格时间优先</option>
                <option value="price_asc" ${m.sortBy === "price_asc" ? "selected" : ""}>整包价格升序</option>
                <option value="profit_desc" ${m.sortBy === "profit_desc" ? "selected" : ""}>模型估值净值降序</option>
                <option value="expiry_asc" ${m.sortBy === "expiry_asc" ? "selected" : ""}>到期时间升序</option>
              </select>
              <button id="mkt-refresh-btn" class="btn btn-sm">刷新</button>
            </div>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>卖单 / 排序</th>
                  <th>套餐与合约规格</th>
                  <th class="num-col">剩余额度</th>
                  <th class="num-col">到期倒计时</th>
                  <th class="num-col">整包价格</th>
                  <th class="num-col">单位价格</th>
                  <th class="num-col">模型估值</th>
                  <th class="num-col">操作</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
        </div>
      </div>

      <div id="market-inspector" class="panel"></div>
    </div>
  `;

  bindMarketEvents(container);
  renderMarketInspector();
}

function syncBidFormFromDom() {
  const bf = appState.market.bidForm;
  const planSel = document.getElementById("bid-plan-id");
  const qtyInp = document.getElementById("bid-qty");
  const expInp = document.getElementById("bid-expires");
  if (planSel) bf.planId = planSel.value;
  if (qtyInp) bf.quantityInput = Number(qtyInp.value || 0);
  if (expInp) bf.expiresAt = expInp.value;
  document.querySelectorAll("[data-tier-hours]").forEach((inp) => {
    const idx = Number(inp.dataset.tierHours);
    if (bf.tiers[idx]) bf.tiers[idx].hours = Number(inp.value || 0);
  });
  document.querySelectorAll("[data-tier-price]").forEach((inp) => {
    const idx = Number(inp.dataset.tierPrice);
    if (bf.tiers[idx]) bf.tiers[idx].priceCny = Number(inp.value || 0);
  });
}

function bindMarketEvents(container) {
  // Cross-expiry book controls
  const instSel = document.getElementById("book-inst-select");
  if (instSel) {
    instSel.addEventListener("change", () => {
      const [pid, qty] = instSel.value.split("|");
      appState.market.book.planId = pid;
      appState.market.book.quantityUnits = qty;
      appState.market.book.referenceExpiryAt = "";
      loadMarketView();
    });
  }
  const refSel = document.getElementById("book-ref-exp-select");
  if (refSel) {
    refSel.addEventListener("change", () => {
      appState.market.book.referenceExpiryAt = refSel.value;
      loadMarketView();
    });
  }
  const refApply = document.getElementById("book-ref-apply");
  if (refApply) {
    refApply.addEventListener("click", () => {
      const customVal = document.getElementById("book-ref-exp-custom").value.trim();
      if (customVal) {
        appState.market.book.referenceExpiryAt = customVal;
        loadMarketView();
      }
    });
  }
  container.querySelectorAll("[data-book-inspect]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      appState.market.selectedOrderId = btn.dataset.bookInspect;
      await refreshSelectedEvaluation();
      const inspector = document.getElementById("market-inspector");
      if (inspector) inspector.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  // Bid Composer controls
  container.querySelectorAll("#bid-mode-pills .pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      syncBidFormFromDom();
      appState.market.bidForm.mode = btn.dataset.bidMode;
      appState.market.bidForm.preview = null;
      renderMarketView();
    });
  });

  const bidPlanSel = document.getElementById("bid-plan-id");
  if (bidPlanSel) {
    bidPlanSel.addEventListener("change", () => {
      syncBidFormFromDom();
      const plan = getPlanById(bidPlanSel.value);
      if (plan && plan.contract_type === "FIXED") {
        appState.market.bidForm.quantityInput = 6000;
        appState.market.bidForm.tiers = [{ hours: 6, priceCny: 10 }];
        appState.market.bidForm.mode = "single";
      } else {
        appState.market.bidForm.quantityInput = 30;
        appState.market.bidForm.tiers = [
          { hours: 2, priceCny: 12 },
          { hours: 4, priceCny: 17 },
          { hours: 8, priceCny: 24 },
        ];
        appState.market.bidForm.mode = "stepped";
      }
      appState.market.bidForm.preview = null;
      appState.market.bidForm.suggestion = null;
      renderMarketView();
    });
  }

  const btnAddTier = document.getElementById("btn-add-tier");
  if (btnAddTier) {
    btnAddTier.addEventListener("click", () => {
      syncBidFormFromDom();
      const tiers = appState.market.bidForm.tiers;
      if (tiers.length < 8) {
        const last = tiers[tiers.length - 1] || { hours: 1, priceCny: 10 };
        tiers.push({ hours: Number(last.hours) + 2, priceCny: Number(last.priceCny) + 4 });
        appState.market.bidForm.preview = null;
        renderMarketView();
      }
    });
  }

  container.querySelectorAll("[data-tier-del]").forEach((btn) => {
    btn.addEventListener("click", () => {
      syncBidFormFromDom();
      const idx = Number(btn.dataset.tierDel);
      if (appState.market.bidForm.tiers.length > 1) {
        appState.market.bidForm.tiers.splice(idx, 1);
        appState.market.bidForm.preview = null;
        renderMarketView();
      }
    });
  });

  const btnSuggest = document.getElementById("btn-suggest-tiers");
  if (btnSuggest) {
    btnSuggest.addEventListener("click", async () => {
      try {
        syncBidFormFromDom();
        const payload = buildBidSubmissionPayload();
        const durs = payload.tiers.map((t) => t.min_remaining_s);
        const sug = await api.suggestBidTiers({
          planId: payload.planId,
          quantityUnits: payload.quantityUnits,
          durationsS: durs,
        });
        appState.market.bidForm.suggestion = sug;
        appState.market.bidForm.tiers = sug.tiers.map((t) => ({
          hours: Number((t.min_remaining_s / 3600).toFixed(2)),
          priceCny: Number((t.limit_fen / 100).toFixed(2)),
        }));
        toast("已根据估值模型生成参考建议档位，请确认或调整后再提交", "ok");
        renderMarketView();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  const btnPreviewBid = document.getElementById("btn-preview-bid");
  if (btnPreviewBid) {
    btnPreviewBid.addEventListener("click", async () => {
      try {
        syncBidFormFromDom();
        const payload = buildBidSubmissionPayload();
        appState.market.bidForm.preview = await api.previewBuyOrder(payload);
        renderMarketView();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  const btnSubmitBid = document.getElementById("btn-submit-bid");
  if (btnSubmitBid) {
    btnSubmitBid.addEventListener("click", async () => {
      try {
        syncBidFormFromDom();
        const payload = buildBidSubmissionPayload();
        const res = await api.createBuyOrder(payload);
        appState.market.bidForm.preview = null;
        if (res.matched && res.match) {
          toast(
            `买单 ${res.buy_order_id} 自动撮合成功！匹配 ${res.match.order_id}，锁定价 P=¥${(
              res.match.locked_price_fen / 100
            ).toFixed(2)}，退回预留 ¥${(res.match.refunded_reserve_fen / 100).toFixed(2)}，交割单 ${
              res.match.settlement_id
            }（D=${res.match.delivery_deadline_display.slice(11, 19)}）`,
            "ok"
          );
        } else {
          toast(
            `买单 ${res.buy_order_id} 已入簿挂单（预留 ¥${(res.reserved_fen / 100).toFixed(2)}）：${res.unmatched_reason}`,
            "warn"
          );
        }
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  // Legacy market list filters
  container.querySelectorAll("#mkt-type-pills .pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.market.contractType = btn.dataset.ctype;
      loadMarketView();
    });
  });
  document.getElementById("mkt-plan-filter").addEventListener("change", (e) => {
    appState.market.planId = e.target.value;
    loadMarketView();
  });
  document.getElementById("mkt-sort-select").addEventListener("change", (e) => {
    appState.market.sortBy = e.target.value;
    loadMarketView();
  });
  document.getElementById("mkt-refresh-btn").addEventListener("click", () => loadMarketView());

  container.querySelectorAll("[data-order-row]").forEach((row) => {
    row.addEventListener("click", async (e) => {
      if (e.target.closest("[data-quick-buy]")) return;
      const oid = row.dataset.orderRow;
      appState.market.selectedOrderId = oid;
      container.querySelectorAll("[data-order-row]").forEach((r) => r.classList.toggle("selected", r.dataset.orderRow === oid));
      await refreshSelectedEvaluation();
    });
  });

  container.querySelectorAll("[data-quick-buy]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const oid = btn.dataset.quickBuy;
      appState.market.selectedOrderId = oid;
      container.querySelectorAll("[data-order-row]").forEach((r) => r.classList.toggle("selected", r.dataset.orderRow === oid));
      await refreshSelectedEvaluation();
      const inspector = document.getElementById("market-inspector");
      if (inspector) inspector.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });
}

function renderMarketInspector() {
  const box = document.getElementById("market-inspector");
  if (!box) return;
  const ev = appState.market.selectedEvaluation;
  if (!ev) {
    box.innerHTML = `<div class="panel-header"><div class="panel-title">指定卖单估值与手动直购</div></div><div class="empty-state">请从左侧选择一笔卖单查看模型估值曲线与交割条件，或直接使用上方「主动买单委托」跨期限自动撮合</div>`;
    return;
  }

  const v = ev.valuation;
  const dl = v.deadline;
  const isOwn = ev.seller_user_id === appState.activeUserId;
  const curUser = appState.system && appState.system.active_user;
  const insufficientCash = curUser && curUser.available_fen < ev.ask_price_fen;
  const profitCls = v.expected_profit_fen >= 0 ? "text-pos" : "text-neg";
  const canBuy = !isOwn && dl.accepted && !insufficientCash && ev.status === "OPEN";

  const curveSvg = renderValuationCurveSvg({
    curve: v.curve || [],
    askPriceFen: ev.ask_price_fen,
    effectiveMinutes: v.effective_remaining_minutes,
    currentMaxBidFen: v.max_bid_fen,
  });

  const scenarioRows = (v.scenarios || [])
    .map(
      (sc) => `
      <tr>
        <td>${esc(sc.label)}</td>
        <td class="num-col mono">${sc.cost_bp} ${ev.contract_type === "WEEKLY" ? "bp" : "点"}</td>
        <td class="num-col mono">${sc.prob_pct}%</td>
        <td class="num-col mono">${sc.tasks} 组</td>
        <td class="num-col mono">${esc(sc.usable_display)}</td>
        <td class="num-col mono">¥${esc(sc.gross_value_cny)}</td>
      </tr>
    `
    )
    .join("");

  const paramsHtml =
    ev.contract_type === "WEEKLY"
      ? `
        <div class="form-grid">
          <div class="field"><label>任务速率 (组/小时)</label><input id="vp-speed" class="ctrl mono" type="number" step="0.5" min="0" value="${appState.market.weeklyParams.tasks_per_hour}" /></div>
          <div class="field"><label>每组任务价值 (元)</label><input id="vp-val" class="ctrl mono" type="number" step="0.1" min="0" value="${appState.market.weeklyParams.value_per_task_cny}" /></div>
          <div class="field"><label>固定交易成本 (元)</label><input id="vp-cost" class="ctrl mono" type="number" step="0.1" min="0" value="${appState.market.weeklyParams.fixed_cost_cny}" /></div>
          <div class="field"><label>低消耗 (bp / %)</label><div style="display:flex;gap:4px"><input id="vp-l-bp" class="ctrl mono" style="width:55%" type="number" value="${appState.market.weeklyParams.low_cost_bp}" /><input id="vp-l-p" class="ctrl mono" style="width:45%" type="number" value="${appState.market.weeklyParams.low_prob_pct}" /></div></div>
          <div class="field"><label>常规 (bp / %)</label><div style="display:flex;gap:4px"><input id="vp-n-bp" class="ctrl mono" style="width:55%" type="number" value="${appState.market.weeklyParams.normal_cost_bp}" /><input id="vp-n-p" class="ctrl mono" style="width:45%" type="number" value="${appState.market.weeklyParams.normal_prob_pct}" /></div></div>
          <div class="field"><label>高消耗 (bp / %)</label><div style="display:flex;gap:4px"><input id="vp-h-bp" class="ctrl mono" style="width:55%" type="number" value="${appState.market.weeklyParams.high_cost_bp}" /><input id="vp-h-p" class="ctrl mono" style="width:45%" type="number" value="${appState.market.weeklyParams.high_prob_pct}" /></div></div>
        </div>
      `
      : `
        <div class="form-grid">
          <div class="field"><label>每千点价值 (元)</label><input id="fp-val" class="ctrl mono" type="number" step="0.5" min="0" value="${appState.market.fixedParams.value_per_1000_points_cny}" /></div>
          <div class="field"><label>每小时使用上限 (点)</label><input id="fp-cap" class="ctrl mono" type="number" step="100" min="0" value="${appState.market.fixedParams.max_points_per_hour}" /></div>
          <div class="field"><label>固定交易成本 (元)</label><input id="fp-cost" class="ctrl mono" type="number" step="0.1" min="0" value="${appState.market.fixedParams.fixed_cost_cny}" /></div>
        </div>
      `;

  box.innerHTML = `
    <div class="panel-header">
      <div class="panel-title">
        <span class="mono">${esc(ev.order_id)}</span>
        <span>模型估值与手动直购</span>
      </div>
      <span class="badge ${ev.contract_type === "WEEKLY" ? "badge-weekly" : "badge-fixed"}">${esc(ev.quantity_display)} · ¥${esc(ev.ask_price_cny)}</span>
    </div>
    <div class="panel-body">
      <div style="font-size:11px;color:var(--text-secondary);display:flex;gap:10px;flex-wrap:wrap;margin-bottom:6px">
        <span>档位: <strong>${esc(ev.plan_tier)}</strong></span>
        <span>周期: <strong class="mono">${esc(ev.cycle_id)}</strong></span>
        <span>规则: <strong class="mono">${esc(ev.rule_version)}</strong></span>
      </div>

      <div class="time-triad">
        <div class="time-box"><div class="tag">Ls 报价失效</div><div class="val mono">${esc(ev.times.listing_expires_display.slice(5, 16))}</div></div>
        <div class="time-box"><div class="tag">D 最迟交割</div><div class="val mono ${dl.accepted ? "text-pos" : "text-neg"}">${esc(ev.times.delivery_deadline_display.slice(5, 19))}</div></div>
        <div class="time-box"><div class="tag">E 原套餐到期</div><div class="val mono">${esc(ev.times.quota_expires_display.slice(5, 16))}</div></div>
      </div>

      <div class="form-row" style="justify-content:space-between;background:#0d1422;padding:7px 9px;border-radius:5px;border:1px solid var(--border)">
        <div style="display:flex;align-items:center;gap:6px">
          <label for="buy-min-h" style="font-size:12px;color:var(--text-secondary)">直购最低可用 H (小时)</label>
          <input id="buy-min-h" class="ctrl mono" type="number" step="0.5" min="0" max="24" style="width:68px" value="${appState.market.minRemainingHours}" />
        </div>
        <div style="display:flex;gap:4px">
          ${[0, 2, 4, 6]
            .map(
              (h) =>
                `<button class="btn btn-sm ${Number(appState.market.minRemainingHours) === h ? "btn-primary" : ""}" data-preset-h="${h}">${h}h</button>`
            )
            .join("")}
        </div>
      </div>

      ${!dl.accepted ? `<div class="alert alert-err">拒单预警：${esc(dl.error_message)}</div>` : ""}
      ${isOwn ? `<div class="alert alert-err">当前模拟用户为该单卖方，系统禁止自成交。</div>` : ""}
      ${!isOwn && insufficientCash ? `<div class="alert alert-err">可用资金不足（需要 ¥${esc(ev.ask_price_cny)}，当前可用 ¥${esc(curUser.available_cny)}）。</div>` : ""}

      <div class="kpi-grid-2" style="margin-top:8px">
        <div class="kpi-box">
          <div class="kpi-label">模型建议最高价（非授权限价）</div>
          <div class="kpi-value mono text-accent">¥${esc(v.max_bid_cny)}</div>
          <div class="kpi-sub mono">毛价值 ¥${esc(v.gross_expected_value_cny)} − 成本</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">模型预期净收益</div>
          <div class="kpi-value mono ${profitCls}">${fmtSignedFen(v.expected_profit_fen)}</div>
          <div class="kpi-sub">仅作模型估值参考</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">保守估值（最差情景）</div>
          <div class="kpi-value mono text-warn">¥${esc(v.conservative_max_bid_cny)}</div>
          <div class="kpi-sub mono">最差毛价值 ¥${esc(v.conservative_gross_value_cny)}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">预计可使用量</div>
          <div class="kpi-value mono">${esc(v.expected_usable_display)}</div>
          <div class="kpi-sub mono">≈ ${(Number(v.token_equiv_reference || 0) / 1e6).toFixed(2)}M 参考Token</div>
        </div>
      </div>

      <div class="chart-box">${curveSvg}</div>

      <div class="table-wrap" style="border:1px solid var(--border);border-radius:4px;margin-bottom:8px">
        <table class="data-table">
          <thead><tr><th>情景</th><th class="num-col">消耗</th><th class="num-col">概率</th><th class="num-col">任务</th><th class="num-col">用量</th><th class="num-col">毛价值</th></tr></thead>
          <tbody>${scenarioRows}</tbody>
        </table>
      </div>

      <details class="collapsible" id="val-params-details" ${appState.market.paramsOpen ? "open" : ""}>
        <summary>调整估值模型参数</summary>
        <div class="collapsible-body">
          ${paramsHtml}
          <div class="form-row" style="margin-top:8px;margin-bottom:0;justify-content:flex-end">
            <button id="btn-reset-vparams" class="btn btn-sm">恢复默认</button>
            <button id="btn-apply-vparams" class="btn btn-primary btn-sm">应用重算</button>
          </div>
        </div>
      </details>

      <button id="btn-confirm-buy" class="btn btn-buy btn-block" ${canBuy ? "" : "disabled"}>
        手动直购该卖单（冻结 ¥${esc(ev.ask_price_cny)}，D=${esc(ev.times.delivery_deadline_display.slice(11, 16))}）
      </button>
    </div>
  `;

  document.getElementById("buy-min-h").addEventListener("change", (e) => {
    appState.market.minRemainingHours = Math.max(0, Number(e.target.value || 0));
    refreshSelectedEvaluation();
  });
  box.querySelectorAll("[data-preset-h]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.market.minRemainingHours = Number(btn.dataset.presetH);
      refreshSelectedEvaluation();
    });
  });

  const det = document.getElementById("val-params-details");
  det.addEventListener("toggle", () => {
    appState.market.paramsOpen = det.open;
  });

  document.getElementById("btn-reset-vparams").addEventListener("click", () => {
    appState.market.weeklyParams = { ...DEFAULT_WEEKLY_PARAMS };
    appState.market.fixedParams = { ...DEFAULT_FIXED_PARAMS };
    refreshSelectedEvaluation();
  });

  document.getElementById("btn-apply-vparams").addEventListener("click", () => {
    if (ev.contract_type === "WEEKLY") {
      appState.market.weeklyParams = {
        tasks_per_hour: Number(document.getElementById("vp-speed").value),
        value_per_task_cny: Number(document.getElementById("vp-val").value),
        fixed_cost_cny: Number(document.getElementById("vp-cost").value),
        low_cost_bp: Number(document.getElementById("vp-l-bp").value),
        low_prob_pct: Number(document.getElementById("vp-l-p").value),
        normal_cost_bp: Number(document.getElementById("vp-n-bp").value),
        normal_prob_pct: Number(document.getElementById("vp-n-p").value),
        high_cost_bp: Number(document.getElementById("vp-h-bp").value),
        high_prob_pct: Number(document.getElementById("vp-h-p").value),
      };
    } else {
      appState.market.fixedParams = {
        value_per_1000_points_cny: Number(document.getElementById("fp-val").value),
        max_points_per_hour: Number(document.getElementById("fp-cap").value),
        fixed_cost_cny: Number(document.getElementById("fp-cost").value),
      };
    }
    refreshSelectedEvaluation();
  });

  document.getElementById("btn-confirm-buy").addEventListener("click", async () => {
    try {
      const minRemMinutes = Math.max(0, Math.round(Number(appState.market.minRemainingHours || 0) * 60));
      const res = await api.buyOrder(ev.order_id, { minRemainingMinutes: minRemMinutes });
      toast(
        `手动直购锁定卖单 ${res.order_id}，冻结 ¥${(res.price_fen / 100).toFixed(2)}，交割单 ${res.settlement_id}`,
        "ok"
      );
      await refreshActiveTab();
    } catch (err) {
      toast(err.message, "err");
    }
  });
}

// ---------------------------------------------------------------------------
// View 2: My Positions (我的持仓 + 临期自动降价卖单预览与挂牌)
// ---------------------------------------------------------------------------
async function loadPositionsView() {
  const resp = await api.getPositions();
  appState.positions = resp.positions;
  renderPositionsView();
}

function renderPositionsView() {
  const pos = appState.positions;
  const plans = (appState.system && appState.system.plans) || [];
  const container = document.getElementById("view-positions");

  const sellableCount = pos.filter((p) => p.can_list).length;
  const frozenCount = pos.filter((p) => p.frozen_units > 0).length;
  const purchasedCount = pos.filter((p) => p.holding_role === "PURCHASED").length;

  const rowsHtml = pos.length
    ? pos
        .map((p) => {
          const roleBadge =
            p.holding_role === "PURCHASED"
              ? `<span class="badge badge-pos">已购入（仅自用）</span>`
              : `<span class="badge badge-weekly">原始持有</span>`;
          const orderInfo = p.active_order_id
            ? `<div class="mono text-warn" style="font-size:11px">卖单 ${esc(p.active_order_id)} (${esc(p.active_order_status)} · ¥${esc(p.active_ask_price_cny)})</div>`
            : "";
          return `
            <tr>
              <td>
                <div class="mono" style="font-weight:700">${esc(p.lot_id)}</div>
                <div style="margin-top:2px">${roleBadge}</div>
              </td>
              <td>
                <div><strong>${esc(p.plan_name)}</strong> <span class="badge ${p.contract_type === "WEEKLY" ? "badge-weekly" : "badge-fixed"}">${p.contract_type}</span></div>
                <div class="text-muted" style="font-size:11px">周期 ${esc(p.cycle_id)} · 档位 ${esc(p.plan_tier)} ${
                  p.shared_pool_key ? `· 共享池 ${esc(p.shared_pool_key)}` : ""
                }</div>
                ${orderInfo}
              </td>
              <td class="num-col mono">${esc(p.seller_available_display)}</td>
              <td class="num-col mono text-warn">${esc(p.frozen_display)}</td>
              <td class="num-col mono text-pos">${esc(p.buyer_available_display)}</td>
              <td class="num-col mono text-sec">${esc(p.consumed_display)} / ${esc(p.expired_display)}</td>
              <td class="num-col mono">
                <div class="${p.is_expired ? "text-neg" : ""}">${esc(p.remaining_display)}</div>
                <div class="text-muted" style="font-size:10px">${esc(p.quota_expires_display.slice(5, 16))}</div>
              </td>
              <td class="num-col">
                <div style="display:flex;gap:5px;justify-content:flex-end;flex-wrap:wrap">
                  ${
                    p.can_list
                      ? `<button class="btn btn-primary btn-sm" data-list-lot="${esc(p.lot_id)}">发布卖单</button>`
                      : p.holding_role === "PURCHASED"
                      ? `<button class="btn btn-sm" disabled title="暂不支持二次转售">不可转售</button>`
                      : ""
                  }
                  ${
                    p.can_consume
                      ? `<button class="btn btn-buy btn-sm" data-consume-lot="${esc(p.lot_id)}">模拟消费</button>`
                      : ""
                  }
                  ${
                    p.active_order_id && p.active_order_status === "OPEN" && p.seller_user_id === appState.activeUserId
                      ? `<button class="btn btn-danger btn-sm" data-cancel-ord="${esc(p.active_order_id)}">撤销挂牌</button>`
                      : ""
                  }
                </div>
              </td>
            </tr>
          `;
        })
        .join("")
    : `<tr><td colspan="8" class="empty-state">当前模拟用户暂无持仓批次。</td></tr>`;

  container.innerHTML = `
    <div class="kpi-grid" style="margin-bottom:12px">
      <div class="kpi-box"><div class="kpi-label">当前持仓批次</div><div class="kpi-value mono">${pos.length}</div></div>
      <div class="kpi-box"><div class="kpi-label">可挂牌出售批次</div><div class="kpi-value mono text-accent">${sellableCount}</div></div>
      <div class="kpi-box"><div class="kpi-label">待交割冻结批次</div><div class="kpi-value mono text-warn">${frozenCount}</div></div>
      <div class="kpi-box"><div class="kpi-label">已购入自用批次</div><div class="kpi-value mono text-pos">${purchasedCount}</div></div>
    </div>

    <div class="panel">
      <div class="panel-header">
        <div class="panel-title">个人套餐持仓明细（整包交易 · 支持自动撮合与一次临期降价）</div>
        <button id="pos-refresh" class="btn btn-sm">刷新持仓</button>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>批次 / 来源</th>
              <th>套餐与周期</th>
              <th class="num-col">可出售余量</th>
              <th class="num-col">已冻结余量</th>
              <th class="num-col">已购买余量</th>
              <th class="num-col">已消耗 / 已失效</th>
              <th class="num-col">到期倒计时</th>
              <th class="num-col">操作</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header">
        <div class="panel-title">登记新模拟套餐批次（验证 ChatGPT / Codex 共享额度池防重复登记）</div>
      </div>
      <div class="panel-body">
        <form id="reg-lot-form" class="form-grid" style="align-items:end">
          <div class="field">
            <label>选择套餐产品</label>
            <select id="reg-plan-id" class="ctrl">
              ${plans
                .map(
                  (p) =>
                    `<option value="${esc(p.plan_id)}" data-ctype="${esc(p.contract_type)}">${esc(p.name)} (${p.contract_type})</option>`
                )
                .join("")}
            </select>
          </div>
          <div class="field">
            <label>周期编号 (Cycle ID)</label>
            <input id="reg-cycle-id" class="ctrl mono" value="2026-W53" required />
          </div>
          <div class="field">
            <label>剩余额度 (WEEKLY 填 pp / FIXED 填点数)</label>
            <input id="reg-units" class="ctrl mono" type="number" step="1" min="1" value="30" required />
          </div>
          <div class="field">
            <label>原套餐到期时间 E (北京时间)</label>
            <input id="reg-expiry" class="ctrl mono" value="2026-12-31 22:10:00" required />
          </div>
          <div class="field">
            <button type="submit" class="btn btn-primary">登记批次</button>
          </div>
        </form>
      </div>
    </div>
  `;

  document.getElementById("pos-refresh").addEventListener("click", () => loadPositionsView());

  container.querySelectorAll("[data-list-lot]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const lot = pos.find((p) => p.lot_id === btn.dataset.listLot);
      if (!lot) return;
      openModal(
        `发布卖单 — ${lot.plan_name}`,
        `
          <div class="alert alert-info">整包数量：<strong class="mono">${esc(lot.seller_available_display)}</strong> · 原到期 E=<strong class="mono">${esc(lot.quota_expires_display)}</strong> · 挂牌后将立即尝试与在簿买单自动撮合</div>
          <form id="list-order-form">
            <div class="form-grid" style="margin-bottom:10px">
              <div class="field">
                <label>整包最低售价 A（元）</label>
                <input id="modal-ask-cny" class="ctrl mono" type="number" step="0.5" min="0.01" value="${lot.contract_type === "WEEKLY" ? "15.00" : "9.00"}" required />
              </div>
              <div class="field">
                <label>报价失效时间 Ls（≤ E）</label>
                <input id="modal-list-exp" class="ctrl mono" value="${esc(lot.quota_expires_display)}" required />
              </div>
            </div>

            <div style="border:1px solid var(--border);border-radius:5px;padding:9px;margin-bottom:10px;background:#0d1422">
              <label style="display:flex;align-items:center;gap:6px;cursor:pointer;font-weight:600">
                <input id="modal-md-enable" type="checkbox" />
                <span>启用一次临期自动降价（可选，到达触发时刻 T 按新价重排并立即撮合）</span>
              </label>
              <div id="modal-md-fields" style="display:none;margin-top:8px" class="form-grid">
                <div class="field">
                  <label>距 E 剩余分钟数（T = E − 分钟数）</label>
                  <input id="modal-md-lead-min" class="ctrl mono" type="number" step="1" min="1" value="250" />
                </div>
                <div class="field">
                  <label>降价后新整包价（元，0 &lt; 新价 &lt; 原价）</label>
                  <input id="modal-md-price-cny" class="ctrl mono" type="number" step="0.5" min="0.01" value="15.00" />
                </div>
              </div>
            </div>

            <div id="modal-sell-preview" style="margin-bottom:10px"></div>

            <div style="display:flex;gap:8px;justify-content:flex-end">
              <button type="button" class="btn" id="modal-cancel-btn">取消</button>
              <button type="button" class="btn" id="modal-preview-sell-btn">预览撮合</button>
              <button type="submit" class="btn btn-primary">确认挂牌</button>
            </div>
          </form>
        `,
        (body) => {
          const mdCheck = body.querySelector("#modal-md-enable");
          const mdFields = body.querySelector("#modal-md-fields");
          mdCheck.addEventListener("change", () => {
            mdFields.style.display = mdCheck.checked ? "grid" : "none";
          });
          body.querySelector("#modal-cancel-btn").addEventListener("click", closeModal);

          const collectSellPayload = () => {
            const askFen = Math.round(Number(body.querySelector("#modal-ask-cny").value) * 100);
            const listExp = body.querySelector("#modal-list-exp").value.trim();
            const out = { lotId: lot.lot_id, askPriceFen: askFen, listingExpiresAt: listExp };
            if (mdCheck.checked) {
              out.autoMarkdownLeadS = Math.round(Number(body.querySelector("#modal-md-lead-min").value)) * 60;
              out.autoMarkdownPriceFen = Math.round(Number(body.querySelector("#modal-md-price-cny").value) * 100);
            }
            return out;
          };

          body.querySelector("#modal-preview-sell-btn").addEventListener("click", async () => {
            try {
              const pv = await api.previewSellOrder(collectSellPayload());
              const box = body.querySelector("#modal-sell-preview");
              const cRows = (pv.candidates || [])
                .map(
                  (c) => `
                  <tr>
                    <td class="mono">#${c.rank} ${esc(c.buy_order_id)}</td>
                    <td class="mono">${esc(c.delivery_deadline_display.slice(11, 19))} / ${fmtDurationSec(c.effective_remaining_s)}</td>
                    <td class="num-col mono">¥${esc(c.effective_bid_cny)}</td>
                    <td>${
                      c.eligible
                        ? `<span class="badge badge-pos">可成交 P=¥${esc(c.locked_price_cny)}</span>`
                        : `<span class="badge badge-muted">${esc(c.reject_reason)}</span>`
                    }</td>
                  </tr>
                `
                )
                .join("");
              const mdSummary = pv.auto_markdown
                ? `<div class="text-warn mono" style="font-size:11px;margin-top:4px">已配置临期降价：T = ${esc(pv.auto_markdown.trigger_display)} 降至 ¥${esc(pv.auto_markdown.target_price_cny)}</div>`
                : "";
              box.innerHTML = `
                <div class="alert ${pv.matched ? "alert-ok" : "alert-info"}">
                  ${
                    pv.matched
                      ? `预计立即匹配买单 <strong class="mono">${esc(pv.selected.buy_order_id)}</strong>，按在簿有效买价锁定 <strong class="mono">P=¥${esc(pv.selected.locked_price_cny)}</strong>（D=${esc(pv.selected.delivery_deadline_display.slice(11, 19))}）`
                      : `当前无交叉买单，挂牌后将留簿等待：${esc(pv.unmatched_reason)}`
                  }
                  ${mdSummary}
                </div>
                ${
                  cRows
                    ? `<table class="data-table"><thead><tr><th>候选买单</th><th>D / R</th><th class="num-col">有效买价 B</th><th>结论</th></tr></thead><tbody>${cRows}</tbody></table>`
                    : ""
                }
              `;
            } catch (err) {
              toast(err.message, "err");
            }
          });

          body.querySelector("#list-order-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            try {
              const res = await api.createOrder(collectSellPayload());
              closeModal();
              if (res.matched && res.match) {
                toast(
                  `卖单 ${res.order_id} 挂牌并立即自动撮合！匹配 ${res.match.buy_order_id}，锁定价 P=¥${(
                    res.match.locked_price_fen / 100
                  ).toFixed(2)}，交割单 ${res.match.settlement_id}`,
                  "ok"
                );
              } else {
                toast(
                  `卖单 ${res.order_id} 已入簿挂牌（¥${(res.ask_price_fen / 100).toFixed(2)}，seq #${res.priority_seq}）`,
                  "ok"
                );
              }
              await refreshActiveTab();
            } catch (err) {
              toast(err.message, "err");
            }
          });
        }
      );
    });
  });

  container.querySelectorAll("[data-consume-lot]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const lot = pos.find((p) => p.lot_id === btn.dataset.consumeLot);
      if (!lot) return;
      const isWeekly = lot.contract_type === "WEEKLY";
      const defaultVal = isWeekly ? Math.min(12, lot.consumable_units / 100) : Math.min(4200, lot.consumable_units);
      openModal(
        `模拟额度消费 — ${lot.plan_name}`,
        `
          <div class="alert alert-info">当前可用余量：<strong class="mono">${esc(lot.consumable_display)}</strong>（严禁超额消费）</div>
          <form id="consume-form">
            <div class="field" style="margin-bottom:10px">
              <label>本次消费数量（${isWeekly ? "单位：pp，底层换算为整数 bp" : "单位：点"}）</label>
              <input id="modal-consume-amt" class="ctrl mono" type="number" step="${isWeekly ? "0.5" : "100"}" min="${isWeekly ? "0.01" : "1"}" value="${defaultVal}" required />
            </div>
            <div class="field" style="margin-bottom:12px">
              <label>用途备注</label>
              <input id="modal-consume-note" class="ctrl" value="课堂模拟任务推理消费" />
            </div>
            <div style="display:flex;gap:8px;justify-content:flex-end">
              <button type="button" class="btn" id="modal-cancel-btn">取消</button>
              <button type="submit" class="btn btn-buy">确认消费</button>
            </div>
          </form>
        `,
        (body) => {
          body.querySelector("#modal-cancel-btn").addEventListener("click", closeModal);
          body.querySelector("#consume-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            try {
              const rawVal = Number(body.querySelector("#modal-consume-amt").value);
              const units = isWeekly ? Math.round(rawVal * 100) : Math.round(rawVal);
              const note = body.querySelector("#modal-consume-note").value.trim();
              const res = await api.consumeLot(lot.lot_id, { amountUnits: units, note });
              closeModal();
              toast(
                `消费成功！剩余可用 ${
                  isWeekly ? (res.remaining_available_units / 100).toFixed(2) + " pp" : res.remaining_available_units + " 点"
                }`,
                "ok"
              );
              await refreshActiveTab();
            } catch (err) {
              toast(err.message, "err");
            }
          });
        }
      );
    });
  });

  container.querySelectorAll("[data-cancel-ord]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.cancelOrder(btn.dataset.cancelOrd);
        toast(`已撤销未锁定卖单 ${btn.dataset.cancelOrd}`, "ok");
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  const regPlanSel = document.getElementById("reg-plan-id");
  regPlanSel.addEventListener("change", () => {
    const ctype = regPlanSel.selectedOptions[0].dataset.ctype;
    const cycleInp = document.getElementById("reg-cycle-id");
    const unitsInp = document.getElementById("reg-units");
    const expInp = document.getElementById("reg-expiry");
    if (ctype === "FIXED") {
      cycleInp.value = "API-202612-NEW";
      unitsInp.value = "6000";
      expInp.value = "2027-01-01 00:00:00";
    } else {
      cycleInp.value = "2026-W53";
      unitsInp.value = "30";
      expInp.value = "2026-12-31 22:10:00";
    }
  });

  document.getElementById("reg-lot-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const sel = document.getElementById("reg-plan-id");
      const planId = sel.value;
      const ctype = sel.selectedOptions[0].dataset.ctype;
      const cycleId = document.getElementById("reg-cycle-id").value.trim();
      const rawUnits = Number(document.getElementById("reg-units").value);
      const units = ctype === "WEEKLY" ? Math.round(rawUnits * 100) : Math.round(rawUnits);
      const expiry = document.getElementById("reg-expiry").value.trim();
      const res = await api.registerLot({ planId, cycleId, quotaExpiresAt: expiry, initialUnits: units });
      toast(`成功登记模拟批次 ${res.lot_id}`, "ok");
      await refreshActiveTab();
    } catch (err) {
      toast(err.message, "err");
    }
  });
}

// ---------------------------------------------------------------------------
// View 3: Orders Center (订单中心 — 挂单中 / 已匹配待交割 / 交割成功 / 失败与撤销)
// ---------------------------------------------------------------------------
async function loadOrdersView() {
  const oc = appState.ordersCenter;
  oc.data = await api.getOrdersCenter({ scope: oc.scope });
  renderOrdersView();
}

function renderChecks(checks) {
  if (!checks || !checks.length) return "";
  return `<div class="check-list">${checks
    .map(
      (c) =>
        `<span class="check-pill ${c.passed ? "pass" : "fail"}" title="预期: ${esc(c.expected)} | 实际: ${esc(c.actual)}">${
          c.passed ? "✓" : "✗"
        } ${esc(c.label)}</span>`
    )
    .join("")}</div>`;
}

function renderOrdersView() {
  const oc = appState.ordersCenter;
  const d = oc.data;
  const container = document.getElementById("view-orders");
  if (!d) return;

  const bids = d.my_buy_bids || [];
  const cancelTotal =
    (d.cancelled_failed_orders || []).length +
    (d.cancelled_failed_bids || []).length +
    (d.cancelled_failed_trades || []).length;

  const tabs = [
    ["pending", `已匹配待交割 (${d.pending_settlements.length})`],
    ["my_bids", `主动买单 BID (${bids.length})`],
    ["my_sells", `卖单 ASK (${d.my_sell_orders.length})`],
    ["settled", `交割成功 (${d.settled_trades.length})`],
    ["cancelled", `撤销及失败 (${cancelTotal})`],
  ];

  let bodyHtml = "";
  if (oc.subTab === "my_bids") {
    const rows = bids
      .map((b) => {
        const tierPills = (b.tiers || [])
          .map(
            (t, idx) =>
              `<span class="badge ${b.match && b.match.matched_tier_index === idx ? "badge-pos" : "badge-muted"}" style="margin-right:3px">≥${esc(t.min_remaining_display)}:¥${esc(t.limit_cny)}</span>`
          )
          .join("");
        const matchHtml = b.match
          ? `<div class="mono text-pos" style="font-size:11px">匹配 ${esc(b.match.sell_order_id)} · P=¥${esc(b.match.locked_price_cny)} · D=${esc(b.match.delivery_deadline_display.slice(11, 19))} · ${esc(b.match.settlement_id)}</div>`
          : "";
        return `
          <tr>
            <td class="mono"><strong>${esc(b.buy_order_id)}</strong> <span class="badge badge-muted">#${b.priority_seq}</span><div class="text-muted" style="font-size:10px">${esc(b.buyer_name)}</div></td>
            <td>
              <div><strong>${esc(b.plan_name)}</strong> (${esc(b.quantity_display)})</div>
              <div style="margin-top:2px">${tierPills}</div>
              ${matchHtml}
            </td>
            <td class="num-col mono">
              <div>M=¥${esc(b.max_limit_cny)}</div>
              <div class="text-warn" style="font-size:10px">挂单冻结 ¥${esc(b.reserved_cny)}</div>
            </td>
            <td class="mono text-sec">Lb: ${esc(b.expires_display.slice(5, 16))}<br/>H: ${esc(b.min_remaining_display)}</td>
            <td>${fmtStatusBadge(b.status)} ${b.cancel_reason ? `<div class="text-muted" style="font-size:10px">${esc(b.cancel_reason)}</div>` : ""}</td>
            <td class="num-col">
              ${
                b.can_cancel
                  ? `<button class="btn btn-danger btn-sm" data-oc-cancel-bid="${esc(b.buy_order_id)}">撤销买单</button>`
                  : `<span class="text-muted">-</span>`
              }
            </td>
          </tr>
        `;
      })
      .join("");
    bodyHtml = `
      <table class="data-table">
        <thead><tr><th>买单 / 序号</th><th>标的、阶梯档位与匹配结果</th><th class="num-col">上限 M / 挂单冻结</th><th>Lb / 最低 H</th><th>状态</th><th class="num-col">操作</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="6" class="empty-state">暂无主动买单委托</td></tr>`}</tbody>
      </table>
    `;
  } else if (oc.subTab === "my_sells") {
    const rows = d.my_sell_orders
      .map((o) => {
        const mdHtml = o.auto_markdown
          ? `<div class="text-warn mono" style="font-size:10px">降价: ${esc(o.auto_markdown.trigger_display.slice(5, 16))} ¥${esc(o.auto_markdown.original_price_cny)}→¥${esc(o.auto_markdown.target_price_cny)} ${o.auto_markdown.triggered ? "(已触发)" : "(待触发)"}</div>`
          : "";
        return `
          <tr>
            <td class="mono"><strong>${esc(o.order_id)}</strong> <span class="badge badge-muted">#${o.priority_seq}</span><div class="text-muted" style="font-size:10px">${esc(o.lot_id)}</div></td>
            <td>${esc(o.plan_name)} <span class="badge ${o.contract_type === "WEEKLY" ? "badge-weekly" : "badge-fixed"}">${o.contract_type}</span>${mdHtml}</td>
            <td class="num-col mono">${esc(o.quantity_display)}</td>
            <td class="num-col mono">¥${esc(o.ask_price_cny)}${o.original_ask_price_fen !== o.ask_price_fen ? `<div class="text-muted" style="font-size:10px">原 ¥${esc(o.original_ask_price_cny)}</div>` : ""}</td>
            <td class="mono text-sec">Ls: ${esc(o.listing_expires_display.slice(5, 16))}<br/>E: ${esc(o.quota_expires_display.slice(5, 16))}</td>
            <td>${fmtStatusBadge(o.status)} ${o.cancel_reason ? `<div class="text-muted" style="font-size:10px">${esc(o.cancel_reason)}</div>` : ""}</td>
            <td class="num-col">
              ${
                o.can_cancel
                  ? `<button class="btn btn-danger btn-sm" data-oc-cancel="${esc(o.order_id)}">撤销卖单</button>`
                  : `<span class="text-muted">-</span>`
              }
            </td>
          </tr>
        `;
      })
      .join("");
    bodyHtml = `
      <table class="data-table">
        <thead><tr><th>卖单 / 序号</th><th>套餐与临期降价</th><th class="num-col">额度</th><th class="num-col">现价 / 原价</th><th>Ls / E 时间</th><th>状态</th><th class="num-col">操作</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="7" class="empty-state">暂无卖单记录</td></tr>`}</tbody>
      </table>
    `;
  } else if (oc.subTab === "pending" || oc.subTab === "settled") {
    const list = oc.subTab === "pending" ? d.pending_settlements : d.settled_trades;
    const rows = list
      .map(
        (t) => `
        <tr>
          <td class="mono">
            <strong>${esc(t.trade_id)}</strong>
            <div class="text-muted" style="font-size:10px">${esc(t.settlement_id)} · ${esc(t.order_id)}${t.buy_order_id ? ` × ${esc(t.buy_order_id)}` : ""}</div>
            <div class="text-accent" style="font-size:10px">${esc(fmtMatchMode(t.match_mode))}</div>
          </td>
          <td>
            <div><strong>${esc(t.plan_name)}</strong> (${esc(t.quantity_display)})</div>
            <div class="text-muted" style="font-size:11px">卖方: ${esc(t.seller_name)} → 买方: ${esc(t.buyer_name)} ｜ R=${fmtDurationSec(t.effective_remaining_s)}${t.matched_tier_index !== null && t.matched_tier_index !== undefined ? ` · 命中档${t.matched_tier_index + 1}` : ""}</div>
            ${renderChecks(t.verification_checks)}
          </td>
          <td class="num-col mono">
            <strong>¥${esc(t.price_cny)}</strong>
            ${t.effective_bid_at_match_fen ? `<div class="text-muted" style="font-size:10px">A=¥${(t.ask_price_at_match_fen / 100).toFixed(2)} / B=¥${(t.effective_bid_at_match_fen / 100).toFixed(2)}</div>` : ""}
          </td>
          <td class="mono">
            <div>D: ${esc(t.delivery_deadline_display.slice(5, 19))}</div>
            <div class="text-muted" style="font-size:10px">E: ${esc(t.quota_expires_display.slice(5, 16))}</div>
          </td>
          <td>
            ${fmtStatusBadge(t.settlement_status)}
            ${t.failure_reason ? `<div class="text-neg" style="font-size:11px;margin-top:2px">${esc(t.failure_reason)}</div>` : ""}
          </td>
          <td class="num-col">
            ${
              t.settlement_status === "PENDING"
                ? `<div style="display:flex;gap:5px;justify-content:flex-end">
                     <button class="btn btn-buy btn-sm" data-oc-settle="${esc(t.settlement_id)}">正常交割</button>
                     <button class="btn btn-sm" data-go-sim="1">去控制台</button>
                   </div>`
                : `<span class="mono text-muted" style="font-size:11px">${esc(t.executed_display)}</span>`
            }
          </td>
        </tr>
      `
      )
      .join("");
    bodyHtml = `
      <table class="data-table">
        <thead><tr><th>成交 / 匹配模式</th><th>标的与交割核验</th><th class="num-col">锁定价 P</th><th>D / E 时间</th><th>状态</th><th class="num-col">操作 / 交割时间</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="6" class="empty-state">暂无相关交易记录</td></tr>`}</tbody>
      </table>
    `;
  } else {
    const ordRows = d.cancelled_failed_orders
      .map(
        (o) => `
        <tr>
          <td class="mono">${esc(o.order_id)} <span class="badge badge-muted">卖单</span></td>
          <td>${esc(o.plan_name)} (${esc(o.quantity_display)})</td>
          <td class="num-col mono">¥${esc(o.ask_price_cny)}</td>
          <td>${fmtStatusBadge(o.status)}</td>
          <td class="text-sec">${esc(o.cancel_reason || "-")}</td>
        </tr>
      `
      )
      .join("");
    const bidRows = (d.cancelled_failed_bids || [])
      .map(
        (b) => `
        <tr>
          <td class="mono">${esc(b.buy_order_id)} <span class="badge badge-weekly">买单</span></td>
          <td>${esc(b.plan_name)} (${esc(b.quantity_display)})</td>
          <td class="num-col mono">上限 ¥${esc(b.max_limit_cny)}</td>
          <td>${fmtStatusBadge(b.status)}</td>
          <td class="text-sec">${esc(b.cancel_reason || "-")}</td>
        </tr>
      `
      )
      .join("");
    const trdRows = d.cancelled_failed_trades
      .map(
        (t) => `
        <tr>
          <td class="mono">${esc(t.settlement_id)} <span class="badge badge-neg">交割单</span></td>
          <td>${esc(t.plan_name)} (${esc(t.quantity_display)}) ${renderChecks(t.verification_checks)}</td>
          <td class="num-col mono">¥${esc(t.price_cny)}</td>
          <td>${fmtStatusBadge(t.settlement_status)}</td>
          <td class="text-neg">${esc(t.failure_reason || t.failure_code)}</td>
        </tr>
      `
      )
      .join("");
    bodyHtml = `
      <table class="data-table">
        <thead><tr><th>单号</th><th>标的与核验明细</th><th class="num-col">金额</th><th>状态</th><th>撤销 / 失败原因</th></tr></thead>
        <tbody>${ordRows + bidRows + trdRows || `<tr><td colspan="5" class="empty-state">暂无撤销或失败记录</td></tr>`}</tbody>
      </table>
    `;
  }

  container.innerHTML = `
    <div class="panel">
      <div class="panel-header">
        <div class="sub-tabs" id="oc-subtabs">
          ${tabs
            .map(
              ([id, label]) =>
                `<button class="btn btn-sm ${oc.subTab === id ? "btn-primary" : ""}" data-oc-tab="${id}">${esc(label)}</button>`
            )
            .join("")}
        </div>
        <div class="toolbar">
          <div class="pill-group">
            <button class="pill-btn ${oc.scope === "user" ? "active" : ""}" data-oc-scope="user">仅当前用户</button>
            <button class="pill-btn ${oc.scope === "all" ? "active" : ""}" data-oc-scope="all">全市场视图</button>
          </div>
          <button id="oc-refresh" class="btn btn-sm">刷新</button>
        </div>
      </div>
      <div class="table-wrap">${bodyHtml}</div>
    </div>
  `;

  container.querySelectorAll("[data-oc-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.ordersCenter.subTab = btn.dataset.ocTab;
      renderOrdersView();
    });
  });
  container.querySelectorAll("[data-oc-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.ordersCenter.scope = btn.dataset.ocScope;
      loadOrdersView();
    });
  });
  document.getElementById("oc-refresh").addEventListener("click", () => loadOrdersView());

  container.querySelectorAll("[data-oc-cancel]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.cancelOrder(btn.dataset.ocCancel);
        toast(`卖单 ${btn.dataset.ocCancel} 已撤销`, "ok");
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  container.querySelectorAll("[data-oc-cancel-bid]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api.cancelBuyOrder(btn.dataset.ocCancelBid);
        toast(`买单 ${res.buy_order_id} 已撤销，释放预留 ¥${(res.released_fen / 100).toFixed(2)}`, "ok");
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  container.querySelectorAll("[data-oc-settle]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api.executeSettlement(btn.dataset.ocSettle, { faultMode: "NONE" });
        if (res.passed) {
          toast(`交割单 ${res.settlement_id} 核验通过并完成原子交割！`, "ok");
        } else {
          toast(`交割单 ${res.settlement_id} 核验失败：${res.failure_reason}`, "warn");
        }
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  container.querySelectorAll("[data-go-sim]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab("simulator"));
  });
}

// ---------------------------------------------------------------------------
// View 4: Assets & Ledger (资产与流水 — 拆分挂买单冻结与待交割冻结)
// ---------------------------------------------------------------------------
async function loadLedgerView() {
  const lg = appState.ledger;
  lg.data = await api.getLedger({ scope: lg.scope, entryType: lg.entryType });
  renderLedgerView();
}

function renderLedgerView() {
  const lg = appState.ledger;
  const d = lg.data;
  const container = document.getElementById("view-ledger");
  if (!d) return;

  const c = d.conservation;
  const w = d.wallet_summary;

  const ledgerRows = d.ledger
    .map((e) => {
      const isCash = e.entry_type === "CASH";
      const fmtVal = (v) => (isCash ? fmtSignedFen(v) : `${v > 0 ? "+" : ""}${v} ${e.unit_label}`);
      const fmtBal = (v) => (isCash ? fmtFen(v) : `${v} ${e.unit_label}`);
      return `
        <tr>
          <td class="mono text-muted">#${e.entry_id}</td>
          <td class="mono">${esc(e.sim_time_display.slice(5))}</td>
          <td><span class="badge ${isCash ? "badge-pos" : "badge-weekly"}">${isCash ? "资金" : "额度"}</span> <span class="mono">${esc(e.action)}</span></td>
          <td>${esc(e.user_name)}</td>
          <td class="num-col mono ${e.delta_available > 0 ? "text-pos" : e.delta_available < 0 ? "text-neg" : "text-muted"}">${e.delta_available ? fmtVal(e.delta_available) : "-"}</td>
          <td class="num-col mono ${e.delta_frozen ? "text-warn" : "text-muted"}">${e.delta_frozen ? fmtVal(e.delta_frozen) : "-"}</td>
          <td class="num-col mono">${fmtBal(e.balance_available_after)} / ${fmtBal(e.balance_frozen_after)}</td>
          <td class="text-sec">${esc(e.note)}</td>
        </tr>
      `;
    })
    .join("");

  const lotAuditRows = d.lot_audit
    .map((l) => {
      const sum =
        l.seller_available_units +
        l.frozen_units +
        l.buyer_available_units +
        l.consumed_units +
        l.expired_units;
      const ok = sum === l.initial_units;
      return `
        <tr>
          <td class="mono">${esc(l.lot_id)}</td>
          <td>${esc(l.plan_name)}</td>
          <td class="num-col mono">${l.initial_units}</td>
          <td class="num-col mono">${l.seller_available_units}</td>
          <td class="num-col mono text-warn">${l.frozen_units}</td>
          <td class="num-col mono text-pos">${l.buyer_available_units}</td>
          <td class="num-col mono">${l.consumed_units}</td>
          <td class="num-col mono text-muted">${l.expired_units}</td>
          <td class="num-col"><span class="badge ${ok ? "badge-pos" : "badge-neg"}">${ok ? "守恒 PASS" : "异常"}</span></td>
        </tr>
      `;
    })
    .join("");

  const settlementRows = (d.settlements || [])
    .map(
      (s) => `
      <tr>
        <td class="mono"><strong>${esc(s.settlement_id)}</strong><div class="text-muted" style="font-size:10px">${esc(s.trade_id)}${s.buy_order_id ? ` · ${esc(s.buy_order_id)}` : ""}</div></td>
        <td>
          <div><strong>${esc(s.plan_name)}</strong> (${esc(s.expected_quantity_display)}) <span class="badge badge-muted">${esc(fmtMatchMode(s.match_mode))}</span></div>
          <div class="text-muted" style="font-size:11px">${esc(s.seller_name)} → ${esc(s.buyer_name)}</div>
          ${renderChecks(s.verification_checks)}
        </td>
        <td class="num-col mono">¥${esc(s.price_cny)}</td>
        <td class="mono text-sec">D: ${esc(s.delivery_deadline_display.slice(5, 19))}<br/>执行: ${esc(s.executed_display)}</td>
        <td>
          ${fmtStatusBadge(s.status)}
          ${s.failure_reason ? `<div class="text-neg" style="font-size:11px;margin-top:2px">${esc(s.failure_reason)}</div>` : ""}
        </td>
      </tr>
    `
    )
    .join("");

  const eventRows = d.events
    .slice(0, 30)
    .map(
      (ev) => `
      <tr>
        <td class="mono text-muted">#${ev.event_id}</td>
        <td class="mono">${esc(ev.sim_time_display.slice(5))}</td>
        <td class="mono text-accent">${esc(ev.event_type)}</td>
        <td>${esc(ev.summary)}</td>
      </tr>
    `
    )
    .join("");

  container.innerHTML = `
    <div class="alert ${c.ok ? "alert-ok" : "alert-err"}" style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px">
      <div>
        <strong>全市场与逐户冻结守恒核验 ${c.ok ? "PASS" : "FAILED"}：</strong>
        初始总资金 <span class="mono">¥${esc(c.initial_total_cash_cny)}</span> =
        全部可用 <span class="mono">¥${esc(c.total_available_cash_cny)}</span> +
        全部冻结 <span class="mono">¥${esc(c.total_frozen_cash_cny)}</span>
        （挂买单冻结 <span class="mono">¥${esc(c.total_open_bid_frozen_cny)}</span> + 待交割冻结 <span class="mono">¥${esc(c.total_pending_settlement_frozen_cny)}</span>）
        ｜ 已核验 <span class="mono">${c.lots_checked}</span> 个批次守恒
      </div>
      <div class="mono">${c.violations.length ? esc(c.violations.join("; ")) : "0 异常"}</div>
    </div>

    ${
      w
        ? `
        <div class="kpi-grid-5" style="margin-bottom:12px">
          <div class="kpi-box"><div class="kpi-label">可用资金（初始 ¥${esc(w.initial_cny)}）</div><div class="kpi-value mono text-pos">¥${esc(w.available_cny)}</div></div>
          <div class="kpi-box"><div class="kpi-label">挂买单冻结 (OPEN BID)</div><div class="kpi-value mono text-accent">¥${esc(w.open_bid_frozen_cny)}</div><div class="kpi-sub">未匹配按最高限价预留</div></div>
          <div class="kpi-box"><div class="kpi-label">待交割冻结 (PENDING)</div><div class="kpi-value mono text-warn">¥${esc(w.pending_settlement_frozen_cny)}</div><div class="kpi-sub">锁定成交价 P 总额</div></div>
          <div class="kpi-box"><div class="kpi-label">累计交割卖出收入</div><div class="kpi-value mono text-pos">+¥${esc(w.income_cny)}</div></div>
          <div class="kpi-box"><div class="kpi-label">累计交割买入支出</div><div class="kpi-value mono text-neg">-¥${esc(w.expense_cny)}</div></div>
        </div>
      `
        : ""
    }

    <div class="panel">
      <div class="panel-header">
        <div class="panel-title">账本流水（LedgerEntry）</div>
        <div class="toolbar">
          <div class="pill-group">
            <button class="pill-btn ${lg.scope === "user" ? "active" : ""}" data-lg-scope="user">当前用户</button>
            <button class="pill-btn ${lg.scope === "all" ? "active" : ""}" data-lg-scope="all">全市场</button>
          </div>
          <div class="pill-group">
            <button class="pill-btn ${lg.entryType === "" ? "active" : ""}" data-lg-type="">全部</button>
            <button class="pill-btn ${lg.entryType === "CASH" ? "active" : ""}" data-lg-type="CASH">资金流水</button>
            <button class="pill-btn ${lg.entryType === "QUOTA" ? "active" : ""}" data-lg-type="QUOTA">额度流水</button>
          </div>
          <button id="lg-refresh" class="btn btn-sm">刷新</button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>模拟时间</th>
              <th>类型 / 动作</th>
              <th>账户</th>
              <th class="num-col">可用变动</th>
              <th class="num-col">冻结变动</th>
              <th class="num-col">变动后(可用/冻结)</th>
              <th>摘要</th>
            </tr>
          </thead>
          <tbody>${ledgerRows || `<tr><td colspan="8" class="empty-state">暂无账本流水</td></tr>`}</tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header"><div class="panel-title">历史交割记录（Settlement · 7 项交割核验审计）</div></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>交割 / 成交单</th>
              <th>标的、撮合方式与核验明细</th>
              <th class="num-col">锁定金额 P</th>
              <th>截止 / 执行时间</th>
              <th>状态与原因</th>
            </tr>
          </thead>
          <tbody>${settlementRows || `<tr><td colspan="5" class="empty-state">暂无交割记录</td></tr>`}</tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header"><div class="panel-title">批次额度守恒核验明细（初始 = 卖方可用 + 冻结 + 买方可用 + 已消耗 + 已失效）</div></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>批次</th>
              <th>套餐</th>
              <th class="num-col">初始额度</th>
              <th class="num-col">卖方可用</th>
              <th class="num-col">冻结</th>
              <th class="num-col">买方可用</th>
              <th class="num-col">已消耗</th>
              <th class="num-col">已失效</th>
              <th class="num-col">守恒状态</th>
            </tr>
          </thead>
          <tbody>${lotAuditRows}</tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header"><div class="panel-title">市场事件审计日志（MarketEvent）</div></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>ID</th><th>模拟时间</th><th>事件类型</th><th>说明</th></tr></thead>
          <tbody>${eventRows || `<tr><td colspan="4" class="empty-state">暂无事件</td></tr>`}</tbody>
        </table>
      </div>
    </div>
  `;

  container.querySelectorAll("[data-lg-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.ledger.scope = btn.dataset.lgScope;
      loadLedgerView();
    });
  });
  container.querySelectorAll("[data-lg-type]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.ledger.entryType = btn.dataset.lgType;
      loadLedgerView();
    });
  });
  document.getElementById("lg-refresh").addEventListener("click", () => loadLedgerView());
}

// ---------------------------------------------------------------------------
// View 5: Simulator Console (模拟控制台 — 精确秒级推进、事件队列与演示引导)
// ---------------------------------------------------------------------------
async function loadSimulatorView() {
  const oc = await api.getOrdersCenter({ scope: "all" });
  renderSimulatorView(oc.all_pending_settlements || []);
}

function renderSimulatorView(pendingSettlements) {
  const sys = appState.system;
  if (!sys) return;
  const container = document.getElementById("view-simulator");

  const userCardsHtml = sys.users
    .map(
      (u) => `
      <button class="user-card ${u.user_id === appState.activeUserId ? "active" : ""}" data-sim-user="${esc(u.user_id)}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
          <strong>${esc(u.display_name)}</strong>
          <span class="badge ${u.role === "BUYER" ? "badge-pos" : "badge-weekly"}">${fmtRole(u.role)}</span>
        </div>
        <div class="mono" style="margin-top:6px;font-size:12px">
          可用 <span class="text-pos">¥${esc(u.available_cny)}</span> · 冻结 <span class="text-warn">¥${esc(u.frozen_cny)}</span>
        </div>
        <div class="mono text-muted" style="font-size:10px;margin-top:2px">
          挂买单 ¥${esc(u.open_bid_frozen_cny)} ｜ 待交割 ¥${esc(u.pending_settlement_frozen_cny)}
        </div>
      </button>
    `
    )
    .join("");

  const pendingHtml = pendingSettlements.length
    ? pendingSettlements
        .map((s) => {
          const isWeekly = s.contract_type === "WEEKLY";
          const defaultShortage = isWeekly ? 28 : Math.max(0, s.quantity_units - 500);
          return `
            <div class="kpi-box" style="margin-bottom:8px">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px">
                <div>
                  <strong class="mono">${esc(s.settlement_id)}</strong>
                  <span>${esc(s.plan_name)} (${esc(s.quantity_display)} · P=¥${esc(s.price_cny)})</span>
                  <span class="badge badge-muted">${esc(fmtMatchMode(s.match_mode))}</span>
                </div>
                <span class="badge badge-warn">最迟交割 D: ${esc(s.delivery_deadline_display.slice(5))}</span>
              </div>
              <div class="text-sec" style="font-size:11px;margin:4px 0 8px">
                卖方 ${esc(s.seller_name)} → 买方 ${esc(s.buyer_name)} ｜ 预期周期 <span class="mono">${esc(s.expected_cycle_id)}</span> ｜ 规则 <span class="mono">${esc(s.expected_rule_version)}</span>
              </div>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <button class="btn btn-buy btn-sm" data-sim-settle="${esc(s.settlement_id)}" data-fault="NONE">正常交割</button>
                <div style="display:inline-flex;align-items:center;gap:4px">
                  <input class="ctrl mono" style="width:68px;padding:3px 6px" type="number" step="${isWeekly ? "1" : "100"}" min="0"
                         data-shortage-input="${esc(s.settlement_id)}" data-ctype="${s.contract_type}" value="${defaultShortage}" />
                  <button class="btn btn-danger btn-sm" data-sim-settle="${esc(s.settlement_id)}" data-fault="SHORTAGE">
                    模拟余额短缺 (${isWeekly ? "pp" : "点"})
                  </button>
                </div>
                <button class="btn btn-warn btn-sm" data-sim-settle="${esc(s.settlement_id)}" data-fault="WRONG_CYCLE">模拟错误周期</button>
                <button class="btn btn-warn btn-sm" data-sim-settle="${esc(s.settlement_id)}" data-fault="RULE_CHANGE">模拟规则变更</button>
              </div>
            </div>
          `;
        })
        .join("")
    : `<div class="empty-state">当前没有待交割订单。可在「交易市场」提交阶梯买单或手动直购触发撮合。</div>`;

  container.innerHTML = `
    <div class="sim-grid">
      <div>
        <div class="panel">
          <div class="panel-header">
            <div class="panel-title">切换模拟用户视角</div>
            <span class="badge badge-muted">实时权限隔离</span>
          </div>
          <div class="panel-body">
            <div class="user-cards">${userCardsHtml}</div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-header">
            <div class="panel-title">事件驱动模拟时钟（按时间顺序消费降价、撮合、超时与到期）</div>
            <span class="mono text-accent" style="font-weight:700">${esc(sys.clock.display)} CST</span>
          </div>
          <div class="panel-body">
            <div class="clock-btns">
              <button class="btn btn-warn btn-sm" data-clock-sec="1">+1 秒 (17:50:01)</button>
              <button class="btn btn-sm" data-clock-delta="1">+1 分钟</button>
              <button class="btn btn-sm" data-clock-delta="5">+5 分钟</button>
              <button class="btn btn-primary btn-sm" data-clock-delta="10">+10 分钟</button>
              <button class="btn btn-sm" data-clock-delta="11">+11 分钟</button>
              <button class="btn btn-sm" data-clock-target="2026-12-31T18:00:00+08:00">跳至 18:00:00</button>
              <button class="btn btn-warn btn-sm" data-clock-target="2026-12-31T18:00:01+08:00">跳至 18:00:01</button>
              <button class="btn btn-warn btn-sm" data-clock-target="2026-12-31T18:11:00+08:00">跳至 18:11:00</button>
              <button class="btn btn-sm" data-clock-target="2026-12-31T22:00:00+08:00">跳至 22:00:00</button>
              <button class="btn btn-sm" data-clock-target="2027-01-01T00:00:00+08:00">跳至 次日00:00</button>
            </div>
            <div class="form-row" style="margin-top:10px;margin-bottom:0">
              <input id="sim-custom-min" class="ctrl mono" type="number" min="1" value="15" style="width:80px" />
              <button id="sim-custom-min-btn" class="btn btn-sm">推进分钟</button>
              <input id="sim-custom-sec" class="ctrl mono" type="number" min="1" value="1" style="width:70px" />
              <button id="sim-custom-sec-btn" class="btn btn-sm">推进秒</button>
              <div style="flex:1"></div>
              <button id="sim-reset-btn" class="btn btn-danger">重置模拟市场（回到 17:50）</button>
            </div>
          </div>
        </div>
      </div>

      <div>
        <div class="panel">
          <div class="panel-header">
            <div class="panel-title">待交割订单核验与故障演练台</div>
            <span class="badge badge-warn mono">${pendingSettlements.length} 笔待交割</span>
          </div>
          <div class="panel-body">${pendingHtml}</div>
        </div>

        <div class="panel">
          <div class="panel-header"><div class="panel-title">v0.2 跨期限双向撮合两分钟课堂演示参考</div></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>场景</th><th>操作路径</th><th>核心结果</th></tr></thead>
              <tbody>
                <tr>
                  <td><strong>v0.2-A</strong></td>
                  <td>17:50:00 苏沐晨挂阶梯买单 (2h/12, 4h/17, 8h/24)</td>
                  <td class="mono">ORD-A 节省 ¥2 &gt; ORD-B ¥1 → 按 P=¥15 锁定 ORD-A，可用 ¥25/冻结 ¥15</td>
                </tr>
                <tr>
                  <td><strong>v0.2-B</strong></td>
                  <td>重置 → 点「+1 秒」到 17:50:01 → 提交相同买单</td>
                  <td class="mono">ORD-A 的 R=14399s 降档至 ¥12(&lt;¥15) → 改选 ORD-B 按 P=¥11 锁定</td>
                </tr>
                <tr>
                  <td><strong>v0.2-C</strong></td>
                  <td>撤三张 Pro 卖单 → 买方先挂阶梯/单档买单 → 卖家后挂 ¥15</td>
                  <td class="mono">17:50 Chen(¥17) 胜出按 P=¥17 锁并退 ¥7；17:51 Diana(¥16) 胜出</td>
                </tr>
                <tr>
                  <td><strong>v0.2-D</strong></td>
                  <td>卖家挂 ¥18 且距 E 250m 降 ¥15 → 买方先挂 → 跳至 18:11</td>
                  <td class="mono">18:00 自动降价并按 P=¥17 锁定(D=18:10)，18:10:01 自动超时解冻</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  `;

  container.querySelectorAll("[data-sim-user]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.activeUserId = btn.dataset.simUser;
      localStorage.setItem("tokenx_c2c_user", appState.activeUserId);
      toast(`已切换当前模拟用户为 ${btn.dataset.simUser}`, "ok");
      refreshActiveTab();
    });
  });

  const handleClockResp = async (res) => {
    const tr = res.triggered || {};
    const mdCnt = (tr.triggered_markdowns || []).length;
    const matchCnt = (tr.auto_matched_trades || []).length;
    const toCnt = (tr.timed_out_settlements || []).length;
    const expBid = (tr.expired_buy_orders || []).length;
    const expAsk = (tr.expired_orders || []).length;
    const expLot = (tr.expired_lots || []).length;
    toast(
      `时钟推进至 ${res.current_display}（降价 ${mdCnt} / 撮合 ${matchCnt} / 超时 ${toCnt} / 买单过期 ${expBid} / 卖单过期 ${expAsk} / 到期批次 ${expLot}）`,
      toCnt || mdCnt ? "warn" : "ok"
    );
    await refreshActiveTab();
  };

  container.querySelectorAll("[data-clock-sec]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await handleClockResp(await api.advanceClock({ deltaSeconds: Number(btn.dataset.clockSec) }));
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  container.querySelectorAll("[data-clock-delta]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await handleClockResp(await api.advanceClock({ deltaMinutes: Number(btn.dataset.clockDelta) }));
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  container.querySelectorAll("[data-clock-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await handleClockResp(await api.advanceClock({ targetTime: btn.dataset.clockTarget }));
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  document.getElementById("sim-custom-min-btn").addEventListener("click", async () => {
    try {
      const mins = Math.round(Number(document.getElementById("sim-custom-min").value));
      await handleClockResp(await api.advanceClock({ deltaMinutes: mins }));
    } catch (err) {
      toast(err.message, "err");
    }
  });

  document.getElementById("sim-custom-sec-btn").addEventListener("click", async () => {
    try {
      const secs = Math.round(Number(document.getElementById("sim-custom-sec").value));
      await handleClockResp(await api.advanceClock({ deltaSeconds: secs }));
    } catch (err) {
      toast(err.message, "err");
    }
  });

  document.getElementById("sim-reset-btn").addEventListener("click", async () => {
    try {
      const res = await api.resetMarket();
      appState.market.bidForm.preview = null;
      appState.market.bidForm.suggestion = null;
      appState.market.book.referenceExpiryAt = "";
      toast(`模拟市场已重置至 ${res.current_display}（第 ${res.reset_count} 次重置）`, "ok");
      await refreshActiveTab();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  container.querySelectorAll("[data-sim-settle]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const stId = btn.dataset.simSettle;
        const fault = btn.dataset.fault;
        let actualDeliverableUnits = null;
        if (fault === "SHORTAGE") {
          const inp = container.querySelector(`[data-shortage-input="${stId}"]`);
          const raw = Number(inp.value);
          actualDeliverableUnits = inp.dataset.ctype === "WEEKLY" ? Math.round(raw * 100) : Math.round(raw);
        }
        const res = await api.executeSettlement(stId, {
          faultMode: fault,
          actualDeliverableUnits,
        });
        if (res.passed) {
          toast(`交割单 ${stId} 核验通过！原子交割完成。`, "ok");
        } else {
          toast(`交割单 ${stId} 核验未通过（${res.failure_code}）：${res.failure_reason}`, "warn");
        }
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });
}

// ---------------------------------------------------------------------------
// Global Wiring & Bootstrap
// ---------------------------------------------------------------------------
function init() {
  document.querySelectorAll("#main-nav .nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("topbar-user-select").addEventListener("change", (e) => {
    appState.activeUserId = e.target.value;
    localStorage.setItem("tokenx_c2c_user", appState.activeUserId);
    appState.market.bidForm.preview = null;
    toast(`当前模拟用户已切换`, "ok");
    refreshActiveTab();
  });

  document.getElementById("topbar-conservation").addEventListener("click", () => switchTab("ledger"));
  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("modal-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  });

  refreshActiveTab();
}

init();
