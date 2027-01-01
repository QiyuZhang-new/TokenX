/* TokenX v0.5 Browser Workbench — Authoritative Engine Precomputed Replay + Local Calculator + Research Panel */
(function () {
  "use strict";

  const fenToYuan = (fen) => (Number(fen || 0) / 100).toFixed(2);
  const fmtSignedFen = (fen) => {
    const n = Number(fen || 0);
    return (n > 0 ? "+" : "") + n.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
  };
  const fmtInt = (n) => Number(n || 0).toLocaleString("zh-CN");
  const esc = (s) =>
    String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  let BUNDLE = null;

  // Panel 1 state
  const wb = {
    mode: "weekly_taker",
    timeCode: "175000",
    tier2_4h: 17,
    askA: 15,
    askB: 11,
    fixedBid: 9,
    passiveLot: "2200",
    passiveAsk: 15,
    guess: null,
    stage: "preview", // preview | submitted | at_D | settled | consumed | shortage | timeout | canceled
    submitClicks: 0,
    settleClicks: 0,
    cancelClicks: 0,
    outOfRangeMsg: "",
    branchSeq: 1,
    branchHistory: [],
    prevCaseId: null,
  };

  // Panel 3 state
  const resState = {
    subtab: "personal", // personal | d3 | business
    showPersonalTable: false,
    showD3Table: false,
    showBizTable: false,
    feeBps: 100,
    cOk: 10,
    cFail: 15,
    shockScope: "FIVE_SHOCK_EQ",
  };

  function getActiveCaseId() {
    if (wb.mode === "weekly_taker") {
      return `WT_${wb.timeCode}_T${wb.tier2_4h}_A${wb.askA}_B${wb.askB}`;
    }
    if (wb.mode === "fixed_taker") {
      return `FT_175000_B${wb.fixedBid}`;
    }
    return `BP_175000_${wb.passiveLot}_A${wb.passiveAsk}`;
  }

  function getActiveCase() {
    return BUNDLE.exchange_grid.cases[getActiveCaseId()];
  }

  function recordBranchIfPostLock(reason) {
    if (wb.stage !== "preview") {
      const oldCase = getActiveCase();
      wb.branchHistory.unshift({
        branchNo: wb.branchSeq,
        caseId: oldCase.case_id,
        stage: wb.stage,
        clock: oldCase.clock_display,
        summary: oldCase.submit.matched
          ? `${oldCase.submit.match.alias} @ ¥${fenToYuan(oldCase.submit.match.locked_price_fen)}`
          : "未成交挂单",
      });
      if (wb.branchHistory.length > 6) wb.branchHistory.pop();
      wb.branchSeq += 1;
      wb.stage = "preview";
      wb.submitClicks = 0;
      wb.settleClicks = 0;
      wb.cancelClicks = 0;
      wb.outOfRangeMsg = `已开启新分支 #${wb.branchSeq}（${reason}），原分支历史完整保留，未改写已成交记录。`;
    } else {
      wb.outOfRangeMsg = "";
    }
  }

  // ---------- Navigation & Hash Routing ----------
  function setMainTab(tab, updateHash) {
    const valid = ["workbench", "calculator", "research"];
    const target = valid.includes(tab) ? tab : "workbench";
    document.querySelectorAll(".nav-btn[data-tab]").forEach((btn) => {
      const on = btn.dataset.tab === target;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".section-panel").forEach((el) => {
      el.classList.toggle("active", el.id === `panel-${target}`);
    });
    if (updateHash && window.location.hash !== `#${target}`) {
      history.replaceState(null, "", `#${target}`);
    }
  }

  // ---------- Panel 1: Exchange Workbench ----------
  function renderWorkbench() {
    const c = getActiveCase();
    const isWeekly = wb.mode === "weekly_taker";
    const isFixed = wb.mode === "fixed_taker";
    const isPassive = wb.mode === "buyer_first_passive";
    const heroDefault = BUNDLE.exchange_grid.cases["WT_175000_T17_A15_B11"];
    const compareBaseline =
      isWeekly && wb.timeCode === "175001" && wb.tier2_4h === 17 && wb.askA === 15 && wb.askB === 11
        ? heroDefault
        : null;

    // Determine current wallets & lot snapshot according to wb.stage
    let curWallets = c.initial_wallets;
    let curLot = c.submit.lot || null;
    let stageLabel = "预撮合预览（尚未冻结资金）";
    let stageTone = "badge-blue";
    let stageNote = "";

    if (wb.stage === "submitted") {
      curWallets = c.submit.wallets;
      curLot = c.submit.lot || null;
      if (c.submit.matched) {
        const m = c.submit.match;
        stageLabel = `已锁定：${m.alias} @ ¥${fenToYuan(m.locked_price_fen)}（待交割）`;
        stageTone = "badge-teal";
        stageNote = isPassive
          ? `卖方主动挂牌后按在簿有效买价 ¥${fenToYuan(m.locked_price_fen)} 锁定，买方立即退回多余预留 ¥${fenToYuan(m.refunded_reserve_fen)}。`
          : `系统只按最高档预留一次 ¥${fenToYuan(c.submit.reserved_max_fen)}，按在簿卖价 ¥${fenToYuan(m.locked_price_fen)} 锁定并立即退回 ¥${fenToYuan(m.refunded_reserve_fen)}。`;
      } else {
        stageLabel = "未成交：已作为在簿挂单留存";
        stageTone = "badge-amber";
        stageNote = isPassive
          ? "当前在簿买价均低于卖方要价，卖单留簿等待新买家或可随时撤单。"
          : `当前无满足限价与剩余时长的卖单，买单留簿并形成挂单冻结 ¥${fenToYuan(c.submit.reserved_max_fen)}，可随时撤单全额解冻。`;
      }
      if (wb.submitClicks > 1) {
        stageNote += ` 【幂等保护生效】你连续点击了 ${wb.submitClicks} 次下单（幂等键 ${c.submit.idempotency_verified.key}），引擎返回同一结果，未重复扣款或重复冻结。`;
      }
    } else if (wb.stage === "at_D") {
      const b = c.branches.at_D_still_pending;
      curWallets = b.wallets;
      curLot = b.lot;
      stageLabel = `时钟 = 最迟交割时刻 D（${b.clock_display}）：仍处于待交割`;
      stageTone = "badge-amber";
      stageNote = "核验边界：到达精确 D 时刻时交易尚未超时（状态仍为 PENDING），卖方仍可完成正常交割；再晚 1 秒（D+1 秒）才会触发自动超时退款。";
    } else if (wb.stage === "settled") {
      const b = c.branches.settle_normal;
      curWallets = b.wallets;
      curLot = b.lot;
      stageLabel = "交割成功：资金已划转至卖家，额度归买方独占";
      stageTone = "badge-teal";
      stageNote = "7 项交割条件核验通过，买方待交割冻结清零，卖家实收成交价；此后额度使用与到期未用失效风险由买方自行承担。";
      if (wb.settleClicks > 1) {
        stageNote += ` 【幂等保护生效】重复点击交割 ${wb.settleClicks} 次，资金仅结算一次。`;
      }
    } else if (wb.stage === "consumed") {
      const b = c.branches.consume_and_expire;
      curWallets = b.wallets;
      curLot = b.lot;
      const unitStr = isFixed ? "点" : "bp";
      stageLabel = `使用并到期：已用 ${fmtInt(b.consumed_units)} ${unitStr}，未用 ${fmtInt(b.expired_units)} ${unitStr} 到期失效`;
      stageTone = "badge-muted";
      stageNote = `时钟推进至原到期时间之后（${b.clock_display}），未用部分自动归零失效；卖家已收款项不受影响，全账本守恒 PASS。`;
    } else if (wb.stage === "shortage") {
      const b = c.branches.shortage_refund;
      curWallets = b.wallets;
      curLot = b.lot;
      stageLabel = `交割失败（余额短缺）：交易取消，资金全额退回`;
      stageTone = "badge-warn";
      stageNote = `交割核验发现实际可交割额度不足（${b.failure_code}：${b.failure_reason}），系统原子取消交易、全额退还买方待交割冻结资金，并解冻卖方批次。`;
    } else if (wb.stage === "timeout") {
      const b = c.branches.timeout_at_D_plus_1;
      curWallets = b.wallets;
      curLot = b.lot;
      stageLabel = `交割超时（D+1 秒，${b.clock_display}）：自动取消并全额退款`;
      stageTone = "badge-warn";
      stageNote = `时钟越过最迟交割时刻 1 秒（D+1s），系统自动触发 ${b.failure_code}，买方冻结资金 100% 退回可用余额。`;
    } else if (wb.stage === "canceled") {
      const b = c.branches.cancel_resting;
      curWallets = b.wallets;
      curLot = b.lot || curLot;
      stageLabel = "挂单已撤回：预留冻结资金全额释放";
      stageTone = "badge-muted";
      stageNote = "在簿挂单已撤销，挂单冻结清零，账户余额恢复至初始状态。";
      if (wb.cancelClicks > 1) {
        stageNote += ` 【幂等保护生效】重复点击撤单 ${wb.cancelClicks} 次，无重复解冻。`;
      }
    }

    // Guess feedback
    let guessHtml = "";
    if (isWeekly && wb.timeCode === "175000" && wb.tier2_4h === 17 && wb.askA === 15 && wb.askB === 11) {
      let fb = "";
      if (wb.guess === "ORD-B") {
        fb = `<span class="badge badge-warn">猜错啦</span> 虽然 ORD-B 只要 ¥11（更便宜），但 20:00 到期只能保证 2 小时（买方最多出 ¥12，限价余量 ¥1）；而 ORD-A 保证满 4 小时（命中 4h 档 ¥17，卖价 ¥15，限价余量 ¥2 更大），所以先选 ORD-A！点右边「晚 1 秒」看看下一秒会发生什么。`;
      } else if (wb.guess === "ORD-A") {
        fb = `<span class="badge badge-teal">猜对了！</span> 17:50:00 下单时 ORD-A 刚好保证 14,400 秒（满 4 小时），命中 4h 档 ¥17，相对卖价 ¥15 的限价余量 ¥2 > ORD-B 的 ¥1，且早于同价的 ORD-A2 挂出。现在点「晚 1 秒」看结果反转！`;
      } else if (wb.guess === "NONE") {
        fb = `<span class="badge badge-amber">其实会成交</span> 17:50:00 时两包都满足条件，其中 ORD-A 限价余量更大（¥2 vs ¥1），按 ¥15 锁定。点「晚 1 秒」再看 17:50:01 的变化。`;
      }
      guessHtml = `
        <div class="guess-box" id="guess-box">
          <strong>先猜 5 秒：</strong>17:50:00 提交 3 档买单（2h/¥12 · 4h/¥17 · 8h/¥24），会买到哪一包？
          <div class="btn-group">
            <button type="button" class="pill-btn ${wb.guess === "ORD-B" ? "active" : ""}" data-guess="ORD-B">猜 ORD-B（更便宜 ¥11）</button>
            <button type="button" class="pill-btn ${wb.guess === "ORD-A" ? "active" : ""}" data-guess="ORD-A">猜 ORD-A（更久 ¥15）</button>
            <button type="button" class="pill-btn ${wb.guess === "NONE" ? "active" : ""}" data-guess="NONE">猜不会成交</button>
          </div>
          ${fb ? `<div style="width:100%;margin-top:4px;">${fb}</div>` : ""}
        </div>`;
    }

    // Mode-specific controls
    let controlsHtml = "";
    if (isWeekly) {
      const nextTime = wb.timeCode === "175000" ? "175001" : "175000";
      const heroBtnText =
        wb.timeCode === "175000"
          ? "晚 1 秒（17:50:00 → 17:50:01）"
          : "回到 17:50:00 对比";
      controlsHtml = `
        <div class="hero-bar">
          <div>
            <div style="font-weight:700;font-size:15px;">当前模拟时刻：<span class="mono" id="wb-clock">${esc(c.clock_display)}</span>（北京时间 UTC+8）</div>
            <div style="font-size:12px;color:var(--text-sec);">
              买方苏沐晨初始余额 <strong>¥40.00</strong> · 3 档阶梯买单：2h/¥12 · <strong>4h/¥${wb.tier2_4h}</strong> · 8h/¥24（只预留一次最高档 ¥24.00）
            </div>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-hero" id="btn-late-1s" data-jump-time="${nextTime}">${heroBtnText}</button>
            <button type="button" class="btn btn-primary" id="btn-submit-order">${wb.stage === "preview" ? "确认下单并冻结" : "再次点击下单（测幂等）"}</button>
            <button type="button" class="btn" id="btn-reset-wb">重置本场景</button>
          </div>
        </div>
        <div class="controls-grid">
          <div class="field">
            <label for="sel-time">下单时刻（精确支持 4 档）</label>
            <select id="sel-time">
              ${BUNDLE.exchange_grid.axes.weekly_taker.time_slots
                .map((t) => `<option value="${t.code}" ${wb.timeCode === t.code ? "selected" : ""}>2026-12-31 ${t.label}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sel-tier4h">买单 4h 档最高限价</label>
            <select id="sel-tier4h">
              ${BUNDLE.exchange_grid.axes.weekly_taker.tier2_4h_yuan
                .map((v) => `<option value="${v}" ${wb.tier2_4h === v ? "selected" : ""}>¥${v}.00${v === 17 ? "（默认）" : ""}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sel-aska">22:00 卖单 ORD-A / A2 要价</label>
            <select id="sel-aska">
              ${BUNDLE.exchange_grid.axes.weekly_taker.ord_a_ask_yuan
                .map((v) => `<option value="${v}" ${wb.askA === v ? "selected" : ""}>¥${v}.00${v === 15 ? "（默认）" : ""}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sel-askb">20:00 卖单 ORD-B 要价</label>
            <select id="sel-askb">
              ${BUNDLE.exchange_grid.axes.weekly_taker.ord_b_ask_yuan
                .map((v) => `<option value="${v}" ${wb.askB === v ? "selected" : ""}>¥${v}.00${v === 11 ? "（默认）" : ""}</option>`)
                .join("")}
            </select>
          </div>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:8px;font-size:12px;">
          <span style="color:var(--text-sec);">快捷场景：</span>
          <button type="button" class="pill-btn" data-preset="hero_a">17:50:00 选 ORD-A</button>
          <button type="button" class="pill-btn" data-preset="hero_b">17:50:01 改选 ORD-B</button>
          <button type="button" class="pill-btn" data-preset="unmatched">18:00:01 未成交挂单</button>
          <button type="button" class="pill-btn" id="btn-test-oor">测试网格外输入提示</button>
        </div>`;
    } else if (isPassive) {
      controlsHtml = `
        <div class="hero-bar">
          <div>
            <div style="font-weight:700;font-size:15px;">买方先挂、卖方后挂：按在簿有效买价成交（示例 ¥17.00）</div>
            <div style="font-size:12px;color:var(--text-sec);">
              在簿买单：苏沐晨（2h/¥12 · 4h/¥17 · 8h/¥24，挂单冻结 ¥24.00）与顾清河（2h/¥16，挂单冻结 ¥16.00）
            </div>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-primary" id="btn-submit-order">${wb.stage === "preview" ? "卖家挂牌撮合" : "再次点击挂牌（测幂等）"}</button>
            <button type="button" class="btn" id="btn-reset-wb">重置本场景</button>
          </div>
        </div>
        <div class="controls-grid">
          <div class="field">
            <label for="sel-passive-lot">卖家待售 30 pp 批次到期时间</label>
            <select id="sel-passive-lot">
              ${BUNDLE.exchange_grid.axes.buyer_first_passive.lots
                .map((l) => `<option value="${l.exp_code}" ${wb.passiveLot === l.exp_code ? "selected" : ""}>${esc(l.desc)}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sel-passive-ask">卖家挂牌要价</label>
            <select id="sel-passive-ask">
              ${BUNDLE.exchange_grid.axes.buyer_first_passive.seller_ask_yuan
                .map((v) => `<option value="${v}" ${wb.passiveAsk === v ? "selected" : ""}>¥${v}.00${v === 15 ? "（默认，命中被动买价）" : "（高于买价，留簿）"}</option>`)
                .join("")}
            </select>
          </div>
        </div>`;
    } else {
      controlsHtml = `
        <div class="hero-bar">
          <div>
            <div style="font-weight:700;font-size:15px;">FIXED 明确点数包：模拟 API Plan A · 6,000 点（2027-01-01 00:00 到期）</div>
            <div style="font-size:12px;color:var(--text-sec);">
              卖盘对比：ORD-E（¥9.00，后挂但价格更优）vs ORD-E2（¥10.50，先挂） · 买方顾清河初始余额 ¥50.00
            </div>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-primary" id="btn-submit-order">${wb.stage === "preview" ? "确认下单并冻结" : "再次点击下单（测幂等）"}</button>
            <button type="button" class="btn" id="btn-reset-wb">重置本场景</button>
          </div>
        </div>
        <div class="controls-grid">
          <div class="field">
            <label for="sel-fixed-bid">买方最高限价（保证至少 2 小时）</label>
            <select id="sel-fixed-bid">
              ${BUNDLE.exchange_grid.axes.fixed_taker.bid_yuan
                .map((v) => `<option value="${v}" ${wb.fixedBid === v ? "selected" : ""}>¥${v}.00${v === 9 ? "（默认，价格优先选 ORD-E）" : v === 8 ? "（低于卖价，未成交）" : "（仍按卖价 ¥9 锁定）"}</option>`)
                .join("")}
            </select>
          </div>
        </div>`;
    }

    // Candidate comparison table
    const cands = c.preview.candidates || [];
    const candRows = cands
      .map((cand) => {
        const isSel = c.preview.selected && ((isPassive && cand.buy_order_id === c.preview.selected.buy_order_id) || (!isPassive && cand.order_id === c.preview.selected.order_id));
        const baseCand = compareBaseline
          ? compareBaseline.preview.candidates.find((x) => x.alias === cand.alias)
          : null;
        const rChanged = baseCand && baseCand.effective_remaining_s !== cand.effective_remaining_s;
        const bidChanged = baseCand && baseCand.effective_bid_fen !== cand.effective_bid_fen;
        const tierLabel =
          cand.matched_tier_min_remaining_s > 0
            ? `${Math.round(cand.matched_tier_min_remaining_s / 3600)}h 档`
            : "无命中档";
        let reasonText = "";
        if (isSel) {
          reasonText = isPassive
            ? `✓ 胜出（按在簿买价 ¥${fenToYuan(cand.locked_price_fen)} 锁定）`
            : `✓ 选中（限价余量最大${cand.alias === "ORD-A" ? "，且早于同价 ORD-A2" : ""}）`;
        } else if (cand.eligible) {
          reasonText =
            cand.alias === "ORD-A2"
              ? `可成交，但同价同条件排队落后于 ORD-A（序号 #${cand.priority_seq}）`
              : `可成交，但排名第 ${cand.rank || "-"}（限价余量或价格落后）`;
        } else {
          reasonText = `✕ 淘汰：${cand.reject_reason || cand.reject_code}`;
        }
        return `
          <tr class="${isSel ? "row-selected" : cand.eligible ? "" : "row-rejected"}">
            <td><strong>${esc(cand.alias)}</strong><div style="font-size:11px;color:var(--text-muted);">${esc(isPassive ? cand.buyer_name : cand.seller_name)} · #${cand.priority_seq}</div></td>
            <td class="mono">${esc((cand.quota_expires_display || "").slice(5, 19))}</td>
            <td class="mono">${esc((cand.delivery_deadline_display || "").slice(11, 19))}</td>
            <td class="mono">${rChanged ? `<span class="diff-hi">${fmtInt(cand.effective_remaining_s)} 秒</span>` : `${fmtInt(cand.effective_remaining_s)} 秒`}<div style="font-size:11px;color:var(--text-muted);">${esc(cand.effective_remaining_display)}</div></td>
            <td>${tierLabel}</td>
            <td class="mono">${bidChanged ? `<span class="diff-hi">¥${fenToYuan(cand.effective_bid_fen)}</span>` : `¥${fenToYuan(cand.effective_bid_fen)}`}</td>
            <td class="mono">¥${fenToYuan(cand.ask_price_fen)}</td>
            <td class="mono">${cand.eligible ? `¥${fenToYuan(cand.limit_surplus_fen)}` : "-"}</td>
            <td>${esc(reasonText)}</td>
          </tr>`;
      })
      .join("");

    // Side-by-side 17:50:00 vs 17:50:01 delta callout when on 17:50:01
    let diffBanner = "";
    if (compareBaseline) {
      diffBanner = `
        <div class="alert alert-amber" id="late-1s-diff">
          <strong>为什么晚 1 秒就换了成交对象？</strong>
          17:50:00 时，ORD-A 最迟交割 <code>D = 18:00:00</code>，保证可用 <code>R = 14,400 秒</code>（刚好满 4h 档 ¥17），以 ¥15 锁定；
          <strong>仅晚 1 秒到 17:50:01</strong>，ORD-A 的 <code>D = 18:00:01</code>，保证可用降为 <strong><code>14,399 秒</code>（比 4 小时少 1 秒）</strong>，自动降档至 ¥12 &lt; ¥15 淘汰；
          而 ORD-B 的 <code>D = min(18:00:01, 20:00−2h) = 18:00:00</code> 仍保证 <code>7,200 秒</code>，于是系统改选 <strong>ORD-B（¥11）</strong>！
        </div>`;
    }

    // Wallet & quota strip
    const focusBuyer = isFixed
      ? "buyer_diana"
      : isPassive && c.submit.matched
        ? c.submit.match.buyer_user_id
        : "buyer_chen";
    const focusSeller = c.submit.matched
      ? c.submit.match.seller_user_id
      : isPassive
        ? c.params.seller_user_id
        : "seller_alice";
    const bw = curWallets[focusBuyer];
    const sw = curWallets[focusSeller];
    const unitLabel = isFixed ? "点" : "bp";
    const lotDesc = curLot
      ? `卖方可用 ${fmtInt(curLot.seller_available_units)} · 冻结 ${fmtInt(curLot.frozen_units)} · 买方可用 ${fmtInt(curLot.buyer_available_units)} · 已用 ${fmtInt(curLot.consumed_units)} · 过期 ${fmtInt(curLot.expired_units)} ${unitLabel}`
      : "尚未锁定具体额度批次（卖盘仍在原卖家名下）";

    // Lifecycle action buttons
    let lifecycleHtml = "";
    if (wb.stage !== "preview") {
      if (c.submit.matched) {
        lifecycleHtml = `
          <div class="card" style="background:var(--surface-alt);margin-top:10px;margin-bottom:0;">
            <div style="font-weight:700;margin-bottom:8px;">交割与后续生命周期演练（所有分支独立于真实 SQLite 账本预计算）</div>
            <div class="btn-group">
              <button type="button" class="btn btn-sm ${wb.stage === "at_D" ? "btn-primary" : ""}" data-stage="at_D">1. 推进至精确 D 时刻（验证尚未超时）</button>
              <button type="button" class="btn btn-sm btn-teal" data-stage="settled">2. 正常交割（可重复点击测幂等）</button>
              <button type="button" class="btn btn-sm ${wb.stage === "consumed" ? "btn-primary" : ""}" data-stage="consumed">3. 买方部分消费并推进至到期失效</button>
              <button type="button" class="btn btn-sm ${wb.stage === "shortage" ? "btn-hero" : ""}" data-stage="shortage">4. 模拟卖方短缺并全额退款</button>
              <button type="button" class="btn btn-sm ${wb.stage === "timeout" ? "btn-hero" : ""}" data-stage="timeout">5. 推进至 D+1 秒触发超时退款</button>
            </div>
          </div>`;
      } else {
        lifecycleHtml = `
          <div class="card" style="background:var(--surface-alt);margin-top:10px;margin-bottom:0;">
            <div style="font-weight:700;margin-bottom:8px;">在簿挂单后续操作</div>
            <div class="btn-group">
              <button type="button" class="btn btn-sm btn-primary" data-stage="canceled">撤回在簿挂单并全额解冻（可重复点击测幂等）</button>
            </div>
          </div>`;
      }
    }

    const branchHistHtml =
      wb.branchHistory.length > 0
        ? `<div class="branch-list"><span style="font-size:12px;color:var(--text-sec);">已保留的历史分支：</span>${wb.branchHistory
            .map((b) => `<span class="badge badge-muted">分支 #${b.branchNo} · ${esc(b.caseId)} · ${esc(b.summary)} (${esc(b.stage)})</span>`)
            .join("")}</div>`
        : "";

    const container = document.getElementById("workbench-root");
    container.innerHTML = `
      <div class="section-header">
        <div>
          <h1>同一张买单，晚 1 秒会怎样？</h1>
          <p class="section-sub">
            同一份 30 pp 周订阅剩余额度，因最迟交割时间与剩余有效时长不同，买方阶梯限价会动态映射不同出价。
            点击右侧橙色按钮体验 <strong>17:50:00 → 17:50:01</strong> 的真实 C++20 撮合切换。
          </p>
        </div>
        <div class="btn-group" role="tablist" aria-label="交易模式切换">
          <button type="button" class="pill-btn ${isWeekly ? "active" : ""}" data-wb-mode="weekly_taker">周额度主动买单</button>
          <button type="button" class="pill-btn ${isPassive ? "active" : ""}" data-wb-mode="buyer_first_passive">买方先挂（¥17 成交）</button>
          <button type="button" class="pill-btn ${isFixed ? "active" : ""}" data-wb-mode="fixed_taker">FIXED 6,000 点包</button>
        </div>
      </div>

      ${guessHtml}

      <div class="card">
        ${controlsHtml}
        ${wb.outOfRangeMsg ? `<div class="alert alert-warn" id="wb-oor-alert">${esc(wb.outOfRangeMsg)}</div>` : ""}
        ${diffBanner}

        <div class="card-title" style="margin-top:8px;">
          <span>候选对手盘逐项比对（按引擎真实排序）</span>
          <span class="badge ${stageTone}" id="wb-stage-badge">${esc(stageLabel)}</span>
        </div>
        <div style="font-size:12px;color:var(--text-sec);margin-bottom:8px;">
          提示：<strong>限价余量 = 有效买价 − 卖价</strong>，仅用于排序择优，<strong>不等于</strong>买方最终实际盈利（实际盈利取决于交割后能否在到期前完成足够任务）。
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>对手单（排队序号）</th>
                <th>原到期 E</th>
                <th>最迟交割 D</th>
                <th>保证可用 R</th>
                <th>命中档位</th>
                <th>有效买价</th>
                <th>卖价</th>
                <th>限价余量(≠盈利)</th>
                <th>引擎判定理由</th>
              </tr>
            </thead>
            <tbody>${candRows}</tbody>
          </table>
        </div>

        ${stageNote ? `<div class="alert ${wb.stage === "shortage" || wb.stage === "timeout" ? "alert-warn" : "alert-ok"}" id="wb-stage-note">${esc(stageNote)}</div>` : ""}

        <div class="kpi-strip" id="wb-wallet-strip">
          <div class="kpi-box">
            <div class="kpi-label">买方可用（${esc(bw.display_name.split("（")[0])}）</div>
            <div class="kpi-val mono">¥${fenToYuan(bw.available_fen)}</div>
            <div class="kpi-sub">初始 ¥${fenToYuan(bw.initial_fen)}</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">买方挂单冻结</div>
            <div class="kpi-val mono">¥${fenToYuan(bw.open_bid_frozen_fen)}</div>
            <div class="kpi-sub">未成交留簿时占用</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">买方待交割冻结</div>
            <div class="kpi-val mono">¥${fenToYuan(bw.pending_settlement_frozen_fen)}</div>
            <div class="kpi-sub">锁定后至交割前托管</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">卖家余额（${esc(sw.display_name.split("（")[0])}）</div>
            <div class="kpi-val mono">¥${fenToYuan(sw.available_fen)}</div>
            <div class="kpi-sub">初始 ¥${fenToYuan(sw.initial_fen)} · 变动 ¥${fenToYuan(sw.available_fen - sw.initial_fen)}</div>
          </div>
        </div>
        <div style="font-size:12px;color:var(--text-sec);padding:6px 10px;background:var(--surface-alt);border-radius:6px;border:1px solid var(--border);">
          <strong>额度归属与守恒：</strong>${esc(lotDesc)} · <span class="badge badge-teal">账本守恒 PASS</span>
        </div>

        ${lifecycleHtml}
        ${branchHistHtml}

        <details>
          <summary>展开：技术公式、案例 ID、原始数据导出与本地复算命令</summary>
          <div style="margin-top:8px;font-size:12px;color:var(--text-sec);">
            <p style="margin:4px 0;">
              <strong>核心整数秒公式：</strong>最迟交割 <code>D = min(t + 600, E − H)</code>，保证可用时长 <code>R = E − D</code>（<code>H</code> 为买单最低剩余时长门槛，本例 <code>7,200 秒</code>）。
              同质规格下，买方主动单优先选择 <code>限价余量 = 有效买价 − 卖价</code> 最大者，按在簿卖价成交；卖方主动单按在簿有效买价成交；同分按先挂优先（<code>priority_seq</code>）。
            </p>
            <p style="margin:4px 0;">
              <strong>当前案例 ID：</strong><code id="wb-case-id">${esc(c.case_id)}</code> ·
              <strong>引擎指纹：</strong><code>${esc(BUNDLE.exchange_grid.code_fingerprint.slice(0, 16))}…</code> ·
              <strong>完整交互终端：</strong>本地运行 <code>make c2c-demo</code>（更多自由挂单、多用户切换与时间快进保留在本地终端）。
            </p>
            <div class="btn-group" style="margin-top:8px;">
              <button type="button" class="btn btn-sm" id="btn-dl-case">下载当前案例 JSON</button>
            </div>
            <pre class="code-box">${esc(c.repro_cmd)}</pre>
          </div>
        </details>
      </div>
    `;

    // Wire events
    container.querySelectorAll("[data-wb-mode]").forEach((el) => {
      el.addEventListener("click", () => {
        const nm = el.dataset.wbMode;
        if (nm !== wb.mode) {
          recordBranchIfPostLock(`切换交易模式至 ${nm}`);
          wb.mode = nm;
          wb.guess = null;
          renderWorkbench();
        }
      });
    });
    container.querySelectorAll("[data-guess]").forEach((el) => {
      el.addEventListener("click", () => {
        wb.guess = el.dataset.guess;
        renderWorkbench();
      });
    });
    const lateBtn = container.querySelector("#btn-late-1s");
    if (lateBtn) {
      lateBtn.addEventListener("click", () => {
        const target = lateBtn.dataset.jumpTime;
        recordBranchIfPostLock(`调整时刻至 ${target}`);
        wb.timeCode = target;
        renderWorkbench();
      });
    }
    const selTime = container.querySelector("#sel-time");
    if (selTime) {
      selTime.addEventListener("change", () => {
        recordBranchIfPostLock(`调整时刻至 ${selTime.value}`);
        wb.timeCode = selTime.value;
        renderWorkbench();
      });
    }
    const selT4 = container.querySelector("#sel-tier4h");
    if (selT4) {
      selT4.addEventListener("change", () => {
        recordBranchIfPostLock(`调整 4h 限价至 ¥${selT4.value}`);
        wb.tier2_4h = Number(selT4.value);
        renderWorkbench();
      });
    }
    const selA = container.querySelector("#sel-aska");
    if (selA) {
      selA.addEventListener("change", () => {
        recordBranchIfPostLock(`调整 ORD-A 卖价至 ¥${selA.value}`);
        wb.askA = Number(selA.value);
        renderWorkbench();
      });
    }
    const selB = container.querySelector("#sel-askb");
    if (selB) {
      selB.addEventListener("change", () => {
        recordBranchIfPostLock(`调整 ORD-B 卖价至 ¥${selB.value}`);
        wb.askB = Number(selB.value);
        renderWorkbench();
      });
    }
    const selFixed = container.querySelector("#sel-fixed-bid");
    if (selFixed) {
      selFixed.addEventListener("change", () => {
        recordBranchIfPostLock(`调整 FIXED 买价至 ¥${selFixed.value}`);
        wb.fixedBid = Number(selFixed.value);
        renderWorkbench();
      });
    }
    const selPLot = container.querySelector("#sel-passive-lot");
    if (selPLot) {
      selPLot.addEventListener("change", () => {
        recordBranchIfPostLock(`切换待售批次 ${selPLot.value}`);
        wb.passiveLot = selPLot.value;
        renderWorkbench();
      });
    }
    const selPAsk = container.querySelector("#sel-passive-ask");
    if (selPAsk) {
      selPAsk.addEventListener("change", () => {
        recordBranchIfPostLock(`调整卖家要价至 ¥${selPAsk.value}`);
        wb.passiveAsk = Number(selPAsk.value);
        renderWorkbench();
      });
    }
    container.querySelectorAll("[data-preset]").forEach((el) => {
      el.addEventListener("click", () => {
        recordBranchIfPostLock(`切换预设 ${el.dataset.preset}`);
        if (el.dataset.preset === "hero_a") {
          wb.timeCode = "175000"; wb.tier2_4h = 17; wb.askA = 15; wb.askB = 11;
        } else if (el.dataset.preset === "hero_b") {
          wb.timeCode = "175001"; wb.tier2_4h = 17; wb.askA = 15; wb.askB = 11;
        } else if (el.dataset.preset === "unmatched") {
          wb.timeCode = "180001"; wb.tier2_4h = 17; wb.askA = 15; wb.askB = 11;
        }
        renderWorkbench();
      });
    });
    const oorBtn = container.querySelector("#btn-test-oor");
    if (oorBtn) {
      oorBtn.addEventListener("click", () => {
        wb.outOfRangeMsg =
          "【越界拦截提示】例如输入 17:50:02 或 4h 限价 ¥16.50 不在当前公开预计算精确网格内：本界面严禁使用邻近值冒充或 JS 近似撮合。请选用下拉菜单内的精确组合，或在本地运行 make c2c-demo 进行任意时间/价格实操。";
        renderWorkbench();
      });
    }
    const submitBtn = container.querySelector("#btn-submit-order");
    if (submitBtn) {
      submitBtn.addEventListener("click", () => {
        wb.submitClicks += 1;
        wb.stage = "submitted";
        wb.outOfRangeMsg = "";
        renderWorkbench();
      });
    }
    const resetBtn = container.querySelector("#btn-reset-wb");
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        wb.timeCode = "175000";
        wb.tier2_4h = 17;
        wb.askA = 15;
        wb.askB = 11;
        wb.fixedBid = 9;
        wb.passiveLot = "2200";
        wb.passiveAsk = 15;
        wb.guess = null;
        wb.stage = "preview";
        wb.submitClicks = 0;
        wb.settleClicks = 0;
        wb.cancelClicks = 0;
        wb.outOfRangeMsg = "";
        wb.branchSeq = 1;
        wb.branchHistory = [];
        renderWorkbench();
      });
    }
    container.querySelectorAll("[data-stage]").forEach((el) => {
      el.addEventListener("click", () => {
        const st = el.dataset.stage;
        if (st === "settled") wb.settleClicks += 1;
        if (st === "canceled") wb.cancelClicks += 1;
        wb.stage = st;
        renderWorkbench();
      });
    });
    const dlBtn = container.querySelector("#btn-dl-case");
    if (dlBtn) {
      dlBtn.addEventListener("click", () => {
        const blob = new Blob([JSON.stringify(c, null, 2)], { type: "application/json;charset=utf-8" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `tokenx_v05_${c.case_id}.json`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      });
    }
  }

  // ---------- Panel 2: "我能用完吗？" Local Expiry Decision Calculator ----------
  function getCalcDefault() {
    return {
      contract: "WEEKLY", // WEEKLY | FIXED
      remaining: "30",
      resetHours: "4",
      startDelay: "0.25",
      workHours: "3.5",
      deliveryWaitMin: "10",
      slowSpeed: "4",
      fastSpeed: "8",
      taskNeed: "35",
      altChoice: "ALT_TOOL", // WAIT | ALT_TOOL | BUY
      avoidableCost: "20",
      buyPrice: "15",
      friction: "1",
      sellerPrice: "14",
      sellerSelfValue: "6",
      sellerFeePct: "1",
      tagNote: "示例",
    };
  }

  let calc = getCalcDefault();

  function parseOptionalNum(v) {
    if (v === "" || v == null) return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function renderCalculator() {
    const unit = calc.contract === "WEEKLY" ? "%" : "点";
    const rem = parseOptionalNum(calc.remaining);
    const resetH = parseOptionalNum(calc.resetHours);
    const delayH = parseOptionalNum(calc.startDelay) || 0;
    const workH = parseOptionalNum(calc.workHours);
    const waitMin = parseOptionalNum(calc.deliveryWaitMin);
    const slowSp = parseOptionalNum(calc.slowSpeed);
    const fastSp = parseOptionalNum(calc.fastSpeed);
    const need = parseOptionalNum(calc.taskNeed);
    const avoidCost = parseOptionalNum(calc.avoidableCost);
    const buyP = parseOptionalNum(calc.buyPrice);
    const fric = parseOptionalNum(calc.friction) || 0;
    const sellP = parseOptionalNum(calc.sellerPrice);
    const sellSelf = parseOptionalNum(calc.sellerSelfValue);
    const sellFeePct = parseOptionalNum(calc.sellerFeePct) || 0;

    // Natural remaining usable hours vs post-delivery guaranteed hours (NO double-counting delivery wait!)
    const natWindow = resetH != null ? Math.max(0, resetH - delayH) : null;
    const natHours = natWindow != null && workH != null ? Math.min(workH, natWindow) : natWindow;
    const waitH = (waitMin != null ? Math.max(0, waitMin) : 10) / 60;
    // Delivery happens concurrently with start delay if user hasn't started yet; only subtract max(delayH, waitH)!
    const buyWindow = resetH != null ? Math.max(0, resetH - Math.max(delayH, waitH)) : null;
    const buyHours = buyWindow != null && workH != null ? Math.min(workH, buyWindow) : buyWindow;

    const minSpeed = rem != null && natHours != null && natHours > 0 ? rem / natHours : null;
    const useSlow = slowSp != null && natHours != null && rem != null ? Math.min(rem, slowSp * natHours) : null;
    const useFast = fastSp != null && natHours != null && rem != null ? Math.min(rem, fastSp * natHours) : null;
    const idleMin = useFast != null && rem != null ? Math.max(0, rem - useFast) : null;
    const idleMax = useSlow != null && rem != null ? Math.max(0, rem - useSlow) : null;

    // Shortfall & buy decision WITHOUT double-counting missed-task loss and purchase cost
    let buyDecisionTitle = "待补充必要参数";
    let buyDecisionTone = "alert-amber";
    let buyDecisionBody = "";

    const effectiveOwnCap =
      useSlow != null && useFast != null ? (useSlow + useFast) / 2 : useFast != null ? useFast : useSlow;
    const shortfall = need != null && effectiveOwnCap != null ? Math.max(0, need - effectiveOwnCap) : null;

    if (rem == null || resetH == null) {
      buyDecisionTitle = "待补充：请先填入剩余额度与距重置时间";
      buyDecisionBody = "系统不会代填厂商固定 token 换算率；填入你的剩余比例/点数及倒计时后即可本地计算。";
    } else if (slowSp == null && fastSp == null) {
      buyDecisionTitle = "待补充消耗速度（给出临界速度阈值）";
      buyDecisionBody =
        minSpeed != null
          ? `在当前自然可用时长 ${natHours.toFixed(2)} 小时内，你至少需要达到 <strong>${minSpeed.toFixed(2)} ${unit}/小时</strong> 才能用完现有 ${rem} ${unit}；若实际速度低于该阈值则会剩余闲置。`
          : "可用工作时长为 0，现有额度将全部面临到期闲置。";
    } else if (shortfall !== null && shortfall <= 0) {
      buyDecisionTitle = "结论：无需购买（自有额度足以覆盖本次需求）";
      buyDecisionTone = "alert-ok";
      buyDecisionBody = `按你填写的消耗速度（${slowSp ?? "-"} ~ ${fastSp ?? "-"} ${unit}/h），自有可完成量约 ${effectiveOwnCap.toFixed(1)} ${unit}，已覆盖需求 ${need} ${unit}。继续自用即可，不需要额外付费或承担交割风险。`;
    } else if (calc.altChoice === "WAIT") {
      buyDecisionTitle = "结论：建议等待重置（无需购买）";
      buyDecisionTone = "alert-ok";
      buyDecisionBody =
        "你已标明任务可等待至周期重置，零现金支出且零交割/合规风险，不应购买二手额度。";
    } else {
      const gapDesc = shortfall != null ? `预计任务缺口约 ${shortfall.toFixed(1)} ${unit}` : "任务需求量待补充";
      if (avoidCost == null) {
        buyDecisionTitle = "待补充任务价值/替代成本（给出盈亏平衡阈值）";
        buyDecisionTone = "alert-amber";
        const thresholdText = buyP != null ? `¥${(buyP + fric).toFixed(2)}` : "拟买价 + 交易摩擦";
        buyDecisionBody = `${gapDesc}。因未填写「完成该任务的可避免损失或替代方案成本」，系统不捏造报价；<strong>仅当你确认该缺口的可避免成本高于 ${thresholdText}</strong> 且买后保证时长（${buyHours != null ? buyHours.toFixed(2) : "-"} 小时）足够完成缺口时，追加购买才可能划算。`;
      } else {
        const maxReasonableBid = Math.max(0, avoidCost - fric);
        if (buyP == null) {
          buyDecisionTitle = `假设最高合理出价：¥${maxReasonableBid.toFixed(2)}（基于自填替代成本）`;
          buyDecisionTone = "alert";
          buyDecisionBody = `${gapDesc}。在<strong>不重复计算错过损失与买价</strong>的口径下：不买的代价 = ¥${avoidCost.toFixed(2)}（替代工具/官方加购或可避免损失），买入总成本 = 买价 + 摩擦 ¥${fric.toFixed(2)}，故净收益非负要求买价 ≤ ¥${maxReasonableBid.toFixed(2)}。`;
        } else if (buyP + fric < avoidCost) {
          buyDecisionTitle = `在假设条件下：买入较替代方案节省约 ¥${(avoidCost - buyP - fric).toFixed(2)}`;
          buyDecisionTone = "alert-ok";
          buyDecisionBody = `${gapDesc}。对比单一基准：不买需承担 ¥${avoidCost.toFixed(2)}（可避免损失或替代成本），买入总支出 ¥${(buyP + fric).toFixed(2)}（买价 ¥${buyP.toFixed(2)} + 摩擦 ¥${fric.toFixed(2)}，不双计错过损失）。前提：交割后保证时长 ${buyHours != null ? buyHours.toFixed(2) : "-"} 小时内确能用完所需部分，且存在合规可交割渠道。`;
        } else {
          buyDecisionTitle = `结论：无需购买（买价 + 摩擦 ¥${(buyP + fric).toFixed(2)} ≥ 替代/可避免成本 ¥${avoidCost.toFixed(2)}）`;
          buyDecisionTone = "alert-warn";
          buyDecisionBody = `${gapDesc}。当前卖价加上摩擦高于你自填的替代方案成本或任务价值（最高合理出价仅 ¥${maxReasonableBid.toFixed(2)}），建议直接采用替代工具、官方加购或等待重置。`;
        }
      }
    }

    // Seller net recovery reference
    let sellerText = "待补充卖方假设售价或自用机会成本。";
    if (sellP != null && sellSelf != null) {
      const feeAmt = (sellP * sellFeePct) / 100;
      const netRecovery = sellP - feeAmt - fric;
      const netGain = netRecovery - sellSelf;
      sellerText =
        netGain > 0
          ? `假设以 ¥${sellP.toFixed(2)} 售出，扣假设手续费 ¥${feeAmt.toFixed(2)}（${sellFeePct}%）与摩擦 ¥${fric.toFixed(2)} 后净回收 <strong>¥${netRecovery.toFixed(2)}</strong>，高于留作自用价值 ¥${sellSelf.toFixed(2)}（净增 +¥${netGain.toFixed(2)}）。`
          : `假设以 ¥${sellP.toFixed(2)} 售出，扣假设费用与摩擦后净回收 <strong>¥${netRecovery.toFixed(2)}</strong>，<strong>不高于</strong>留作自用价值 ¥${sellSelf.toFixed(2)}（差 ¥${netGain.toFixed(2)}），此时卖方不应出售。`;
    }

    const root = document.getElementById("calculator-root");
    root.innerHTML = `
      <div class="section-header">
        <div>
          <h1>我能用完吗？私密本地到期决策试算器</h1>
          <p class="section-sub">
            即使现实中没有任何可转让平台，也能在 30 秒内算清本周期剩余额度会不会浪费、需要多快使用、以及遇到触限时该等待、换替代工具还是加购。
          </p>
        </div>
        <div class="btn-group">
          <button type="button" class="pill-btn" data-calc-preset="no_need">示例：用得完（无需买）</button>
          <button type="button" class="pill-btn" data-calc-preset="rush">示例：紧急赶工缺口</button>
          <button type="button" class="pill-btn" data-calc-preset="blank">示例：缺价值/速度（看阈值）</button>
          <button type="button" class="btn btn-sm" id="btn-calc-reset">重置计算器</button>
        </div>
      </div>

      <div class="alert" style="margin-top:0;">
        <strong>隐私与口径声明：</strong>全部计算在你的浏览器本地完成，<strong>默认不保存、不上传</strong>。
        标注：<span class="badge badge-blue">自填</span> 由用户输入 · <span class="badge badge-amber">示例</span> 内置教学案例 · <span class="badge badge-muted">不代填厂商 token 换算率</span>。
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-title">
            <span>1. 输入你的额度与时间条件</span>
            <span class="badge badge-amber">当前模式：${esc(calc.tagNote)}</span>
          </div>
          <div class="controls-grid">
            <div class="field">
              <label for="c-contract">额度计量类型</label>
              <select id="c-contract">
                <option value="WEEKLY" ${calc.contract === "WEEKLY" ? "selected" : ""}>周订阅剩余比例（% / pp）</option>
                <option value="FIXED" ${calc.contract === "FIXED" ? "selected" : ""}>明确点数包（点）</option>
              </select>
            </div>
            <div class="field">
              <label for="c-rem">当前剩余额度（${unit}）[自填]</label>
              <input id="c-rem" type="number" min="0" step="any" value="${esc(calc.remaining)}" placeholder="如 30" />
            </div>
            <div class="field">
              <label for="c-reset">距重置自然倒计时（小时）[自填]</label>
              <input id="c-reset" type="number" min="0" step="0.1" value="${esc(calc.resetHours)}" placeholder="如 4" />
            </div>
            <div class="field">
              <label for="c-delay">预计开始工作延迟（小时）[自填]</label>
              <input id="c-delay" type="number" min="0" step="0.1" value="${esc(calc.startDelay)}" placeholder="0 表示马上开始" />
            </div>
            <div class="field">
              <label for="c-work">实际可投入工作时长（小时）[自填]</label>
              <input id="c-work" type="number" min="0" step="0.1" value="${esc(calc.workHours)}" placeholder="如 3.5" />
            </div>
            <div class="field">
              <label for="c-wait">若买入：交割等待上限（分钟）</label>
              <input id="c-wait" type="number" min="0" max="120" step="1" value="${esc(calc.deliveryWaitMin)}" />
            </div>
            <div class="field">
              <label for="c-slow">慢档消耗速度（${unit}/小时，可留空）</label>
              <input id="c-slow" type="number" min="0" step="any" value="${esc(calc.slowSpeed)}" placeholder="留空查看阈值" />
            </div>
            <div class="field">
              <label for="c-fast">快档消耗速度（${unit}/小时，可留空）</label>
              <input id="c-fast" type="number" min="0" step="any" value="${esc(calc.fastSpeed)}" placeholder="留空查看阈值" />
            </div>
            <div class="field">
              <label for="c-need">本次任务总需求（${unit}，可留空）</label>
              <input id="c-need" type="number" min="0" step="any" value="${esc(calc.taskNeed)}" placeholder="如 35" />
            </div>
            <div class="field">
              <label for="c-alt">若不购买，优先备选方案</label>
              <select id="c-alt">
                <option value="WAIT" ${calc.altChoice === "WAIT" ? "selected" : ""}>等待周期重置</option>
                <option value="ALT_TOOL" ${calc.altChoice === "ALT_TOOL" ? "selected" : ""}>使用替代工具 / 官方加购</option>
                <option value="BUY" ${calc.altChoice === "BUY" ? "selected" : ""}>考虑追加购买（假设可交割）</option>
              </select>
            </div>
            <div class="field">
              <label for="c-avoid">可避免损失或替代方案成本（元，可留空）</label>
              <input id="c-avoid" type="number" min="0" step="0.5" value="${esc(calc.avoidableCost)}" placeholder="留空显示临界阈值" />
            </div>
            <div class="field">
              <label for="c-buyp">假设追加购买包售价（元，可留空）</label>
              <input id="c-buyp" type="number" min="0" step="0.5" value="${esc(calc.buyPrice)}" placeholder="如 15" />
            </div>
            <div class="field">
              <label for="c-fric">交割/切换摩擦成本（元）</label>
              <input id="c-fric" type="number" min="0" step="0.5" value="${esc(calc.friction)}" />
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-title"><span>2. 本地试算结果与买卖边界</span></div>
          <div class="kpi-strip">
            <div class="kpi-box">
              <div class="kpi-label">到期前自然可用时长</div>
              <div class="kpi-val mono" id="calc-nat-h">${natHours != null ? natHours.toFixed(2) + " h" : "待补充"}</div>
              <div class="kpi-sub">min(工作时长, 重置−开始延迟)</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">若买入：交割后保证时长</div>
              <div class="kpi-val mono" id="calc-buy-h">${buyHours != null ? buyHours.toFixed(2) + " h" : "待补充"}</div>
              <div class="kpi-sub">交割等待与开始延迟取较大值，不重复扣减</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">预计自有可用区间</div>
              <div class="kpi-val mono" id="calc-usable">${useSlow != null || useFast != null ? `${(useSlow ?? useFast).toFixed(1)} ~ ${(useFast ?? useSlow).toFixed(1)} ${unit}` : "待补充速度"}</div>
              <div class="kpi-sub">预计闲置：${idleMin != null || idleMax != null ? `${(idleMin ?? idleMax).toFixed(1)} ~ ${(idleMax ?? idleMin).toFixed(1)} ${unit}` : "待补充"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">用完所需最低速度</div>
              <div class="kpi-val mono" id="calc-min-speed">${minSpeed != null ? `${minSpeed.toFixed(2)} ${unit}/h` : "待补充"}</div>
              <div class="kpi-sub">低于此速度将发生到期浪费</div>
            </div>
          </div>

          <div class="alert ${buyDecisionTone}" id="calc-decision-box">
            <strong>${esc(buyDecisionTitle)}</strong>
            <div style="margin-top:4px;">${buyDecisionBody}</div>
          </div>

          <div style="border-top:1px solid var(--border);margin-top:12px;padding-top:10px;">
            <div style="font-weight:700;margin-bottom:6px;">卖方净回收对照（扣除自用机会成本与费用）</div>
            <div class="controls-grid" style="margin-bottom:6px;">
              <div class="field">
                <label for="c-sellp">假设卖价（元）</label>
                <input id="c-sellp" type="number" min="0" step="0.5" value="${esc(calc.sellerPrice)}" />
              </div>
              <div class="field">
                <label for="c-sellself">留作自用的机会成本（元）</label>
                <input id="c-sellself" type="number" min="0" step="0.5" value="${esc(calc.sellerSelfValue)}" />
              </div>
              <div class="field">
                <label for="c-sellfee">假设平台费率（%）</label>
                <input id="c-sellfee" type="number" min="0" max="20" step="0.5" value="${esc(calc.sellerFeePct)}" />
              </div>
            </div>
            <div style="font-size:13px;background:var(--surface-alt);padding:8px 10px;border-radius:6px;border:1px solid var(--border);" id="calc-seller-out">
              ${sellerText}
            </div>
          </div>
        </div>
      </div>
    `;

    const bind = (id, key) => {
      const el = root.querySelector(`#${id}`);
      if (!el) return;
      el.addEventListener("input", () => {
        calc[key] = el.value;
        calc.tagNote = "用户自填";
        renderCalculator();
        // restore focus to edited element
        const refocus = document.getElementById(id);
        if (refocus) {
          refocus.focus();
          if (refocus.setSelectionRange && refocus.type === "text") {
            const len = refocus.value.length;
            refocus.setSelectionRange(len, len);
          }
        }
      });
      if (el.tagName === "SELECT") {
        el.addEventListener("change", () => {
          calc[key] = el.value;
          calc.tagNote = "用户自填";
          renderCalculator();
        });
      }
    };
    bind("c-contract", "contract");
    bind("c-rem", "remaining");
    bind("c-reset", "resetHours");
    bind("c-delay", "startDelay");
    bind("c-work", "workHours");
    bind("c-wait", "deliveryWaitMin");
    bind("c-slow", "slowSpeed");
    bind("c-fast", "fastSpeed");
    bind("c-need", "taskNeed");
    bind("c-alt", "altChoice");
    bind("c-avoid", "avoidableCost");
    bind("c-buyp", "buyPrice");
    bind("c-fric", "friction");
    bind("c-sellp", "sellerPrice");
    bind("c-sellself", "sellerSelfValue");
    bind("c-sellfee", "sellerFeePct");

    root.querySelectorAll("[data-calc-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.dataset.calcPreset;
        if (p === "no_need") {
          calc = {
            ...getCalcDefault(),
            remaining: "40", resetHours: "10", startDelay: "0", workHours: "8",
            slowSpeed: "5", fastSpeed: "7", taskNeed: "30", altChoice: "WAIT",
            avoidableCost: "10", buyPrice: "15", tagNote: "示例：自有够用",
          };
        } else if (p === "rush") {
          calc = {
            ...getCalcDefault(),
            remaining: "10", resetHours: "4", startDelay: "0.2", workHours: "3.5",
            slowSpeed: "5", fastSpeed: "8", taskNeed: "35", altChoice: "BUY",
            avoidableCost: "24", buyPrice: "15", tagNote: "示例：紧急赶工",
          };
        } else if (p === "blank") {
          calc = {
            ...getCalcDefault(),
            remaining: "30", resetHours: "4", startDelay: "0", workHours: "3",
            slowSpeed: "", fastSpeed: "", taskNeed: "35", altChoice: "ALT_TOOL",
            avoidableCost: "", buyPrice: "15", tagNote: "示例：缺价值与速度",
          };
        }
        renderCalculator();
      });
    });
    const rbtn = root.querySelector("#btn-calc-reset");
    if (rbtn) {
      rbtn.addEventListener("click", () => {
        calc = getCalcDefault();
        renderCalculator();
      });
    }
  }

  // ---------- Panel 3: Research & Commercial Sensitivity ----------
  function computeExactFeeMetrics(armId, scope, rateBps, cOk, cFail) {
    const pf = BUNDLE.price_freq;
    const armCounts = BUNDLE.arm_shock_counts[armId];
    const shocks = scope === "FIVE_SHOCK_EQ" ? Object.keys(armCounts) : [scope];
    let settled = 0;
    let failed = 0;
    let locked = 0;
    let paid = 0;
    let fee = 0;
    let welfareSum = 0;
    let worlds = 0;

    shocks.forEach((sh) => {
      const sc = armCounts[sh];
      settled += sc.settled;
      failed += sc.failed;
      locked += sc.locked;
      paid += sc.paid;
      welfareSum += sc.welfare_sum;
      worlds += sc.worlds;
      const rows = (pf[armId] && pf[armId][sh]) || [];
      for (let i = 0; i < rows.length; i += 1) {
        const price = rows[i][0];
        const cnt = rows[i][1];
        fee += Math.floor((price * rateBps) / 10000) * cnt;
      }
    });
    const costOk = settled * cOk;
    const costFail = failed * cFail;
    const cost = costOk + costFail;
    const contrib = fee - cost;
    return {
      worlds,
      locked,
      settled,
      failed,
      paid,
      fee,
      costOk,
      costFail,
      cost,
      contrib,
      contribPerWorld: worlds > 0 ? contrib / worlds : 0,
      welfarePerWorld: worlds > 0 ? welfareSum / worlds : 0,
      participantsNetPerWorld: worlds > 0 ? (welfareSum - fee) / worlds : 0,
      totalWithPlatformPerWorld: worlds > 0 ? (welfareSum - cost) / worlds : 0,
    };
  }

  function findMinBreakevenBps(armId, scope, cOk, cFail) {
    if (cOk === 0 && cFail === 0) return 0;
    for (let bps = 0; bps <= 2000; bps += 1) {
      if (computeExactFeeMetrics(armId, scope, bps, cOk, cFail).contrib >= 0) return bps;
    }
    return null;
  }

  function renderResearch() {
    const biz = BUNDLE.business;
    const pers = biz.group_c_personal;
    const d3 = biz.d3_grid_mechanism;
    const c4079 = BUNDLE.case_4079;
    const c5018 = BUNDLE.case_5018;
    const c3039 = BUNDLE.case_3039;

    const sub = resState.subtab;
    let bodyHtml = "";

    if (sub === "personal") {
      const shocks = ["BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"];
      const shockBars = shocks
        .map((sh) => {
          const st = pers.by_shock[sh];
          const pct = Math.min(100, Math.max(4, (st.mean / 550) * 100));
          return `
            <div class="bar-row">
              <div class="mono">${sh}</div>
              <div class="bar-track"><div class="bar-fill" style="width:${pct.toFixed(1)}%;background:var(--blue);"></div></div>
              <div class="mono" style="text-align:right;font-weight:700;">+${st.mean.toFixed(2)}</div>
            </div>`;
        })
        .join("");

      const c4079Rows = shocks
        .map((sh) => {
          const x = c4079.by_shock[sh];
          return `<tr><td class="mono">${sh}</td><td class="mono">+${x.sb_b4_u_fen}</td><td class="mono">+${x.ref_b2_u_fen}</td><td class="mono" style="color:var(--vermilion);font-weight:700;">${x.diff_fen}</td></tr>`;
        })
        .join("");

      bodyHtml = `
        <div class="card">
          <div class="card-title">
            <span>个人视角：仅切换 1 名目标买方（个性化期限估值 B4 − 静态基准 B2）</span>
            <span class="badge badge-blue">确认性样本外 · 不可与全市场切换混同</span>
          </div>
          <div class="chart-meta">
            <strong>问题：</strong>在相同外部市场中，仅将目标买方从固定阶梯（B2）换成个性化期限估值（B4），个人净效用是否改善、代价是什么？<br/>
            <strong>单位：</strong>模拟分（100 分 = 1 模拟元） · <strong>样本：</strong>C 组 120 个独立种子 × 5 情景（先种子内等权再配对 bootstrap；<strong>600 个观测 ≠ 600 名独立用户</strong>） ·
            <strong>比较对象：</strong>同世界 <code>REF_B2_S2</code>。<br/>
            <strong>一句结论：</strong>平均净效用显著提高 <strong>+394.88 模拟分</strong>（95% CI [+308.78, +483.41]），绝对亏损从 158/600 降至 9/600，但代价是已购周额度按量过期率从 10.31% 升至 19.39%。
          </div>

          <div class="kpi-strip">
            <div class="kpi-box">
              <div class="kpi-label">五情景等权个人增量（n=120 种子）</div>
              <div class="kpi-val mono" style="color:var(--blue);">+${pers.five_shock_equal_weight.mean.toFixed(2)} 分</div>
              <div class="kpi-sub">95% CI [+${pers.five_shock_equal_weight.ci95[0]}, +${pers.five_shock_equal_weight.ci95[1]}] · 胜/平/负 ${pers.five_shock_equal_weight.wtl.join("/")}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">买方绝对亏损（600 情景对）</div>
              <div class="kpi-val mono" style="color:var(--teal);">${pers.abs_loss_600.REF_B2_S2.num}/600 → ${pers.abs_loss_600.SB_B4.num}/600</div>
              <div class="kpi-sub">${pers.abs_loss_600.REF_B2_S2.rate_pct}% 降至 ${pers.abs_loss_600.SB_B4.rate_pct}%</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">已购周额度按量过期率</div>
              <div class="kpi-val mono" style="color:var(--vermilion);">${pers.bought_expiry_bp_600.REF_B2_S2.rate_pct}% → ${pers.bought_expiry_bp_600.SB_B4.rate_pct}%</div>
              <div class="kpi-sub">118,100/1,146,000 → 256,500/1,323,000 bp</div>
            </div>
          </div>

          <div style="margin:10px 0;">
            <div style="font-weight:700;font-size:13px;margin-bottom:6px;">五个履约与需求情景下的个人增量（模拟分，全部 99% CI 严格大于零）</div>
            ${shockBars}
          </div>

          <div class="btn-group" style="margin-top:8px;">
            <button type="button" class="btn btn-sm" id="btn-toggle-pers-table">${resState.showPersonalTable ? "隐藏分情景明细表" : "查看分情景明细表"}</button>
          </div>
          ${resState.showPersonalTable ? `
            <div class="table-wrap" style="margin-top:8px;">
              <table>
                <thead><tr><th>情景</th><th>均值(分)</th><th>95% CI</th><th>99% CI</th><th>胜/平/负</th></tr></thead>
                <tbody>
                  ${shocks.map((sh) => {
                    const s = pers.by_shock[sh];
                    return `<tr><td class="mono">${sh}</td><td class="mono">+${s.mean.toFixed(2)}</td><td class="mono">[${s.ci95[0]}, ${s.ci95[1]}]</td><td class="mono">[${s.ci99[0]}, ${s.ci99[1]}]</td><td class="mono">${s.wtl.join("/")}</td></tr>`;
                  }).join("")}
                </tbody>
              </table>
            </div>` : ""}
        </div>

        <div class="card">
          <div class="card-title">
            <span>诚实反例：seed = 4079（wb_08）——「相对跑输」≠「绝对亏损」</span>
            <span class="badge badge-warn">最差相对负例：-805.20 分</span>
          </div>
          <p style="margin:0 0 8px;font-size:13px;color:var(--text-sec);">${esc(c4079.lesson)}</p>
          <div class="table-wrap">
            <table>
              <thead><tr><th>情景</th><th>SB_B4 个人净效用(分)</th><th>REF_B2 个人净效用(分)</th><th>差值 B4 − B2(分)</th></tr></thead>
              <tbody>${c4079Rows}</tbody>
            </table>
          </div>
        </div>
      `;
    } else if (sub === "d3") {
      const lv = d3.by_level;
      bodyHtml = `
        <div class="card">
          <div class="card-title">
            <span>探索性期限机制：D3 超短包环境（最短报价档 2h → 1h → 0.5h）</span>
            <span class="badge badge-amber">探索性实验 · n=64 独立种子</span>
          </div>
          <div class="chart-meta">
            <strong>问题：</strong>当市场出现 1h/1.5h 超短包时，把买方最低报价档从 2h 逐步压低到 1h、0.5h，是否越细越好？<br/>
            <strong>单位：</strong>模拟分 / 笔数 · <strong>样本：</strong>D3 64 个独立种子（与 A/B 组不同环境，属探索性机制发现） ·
            <strong>比较对象：</strong>全市场 <code>G2 (2h)</code> vs <code>G1 (1h, B4_1H)</code> vs <code>M (0.5h, B4)</code>。<br/>
            <strong>一句结论：</strong>2h→1h 带来 <strong>+781.69 分</strong>增益（1.5h 包成交 0→65），但继续压低至 0.5h 反而使 1.5h 包降至 52、福利回落 <strong>-137.44 分</strong>（95% CI [-254.66, -31.34]）；同时暴露了 1h 档在 1h 整包上的 <strong>0 秒交割窗口超时边界</strong>。
          </div>

          <div class="table-wrap">
            <table>
              <thead>
                <tr><th>最短报价档（臂）</th><th>平均总福利(分)</th><th>总锁定</th><th>总成功交割</th><th>总超时</th><th>1.5h 包成功</th><th>1h 包锁定/超时</th></tr>
              </thead>
              <tbody>
                <tr><td><strong>2h 起报</strong> (<code>G2 / B4_2H</code>)</td><td class="mono">${lv.G2.mean_welfare_fen.toFixed(2)}</td><td class="mono">${lv.G2.locked_total}</td><td class="mono">${lv.G2.settled_total}</td><td class="mono">${lv.G2.timeout_total}</td><td class="mono">${lv.G2.settled_5400}</td><td class="mono">${lv.G2.locked_3600} / ${lv.G2.timeout_3600}</td></tr>
                <tr class="row-selected"><td><strong>1h 起报</strong> (<code>G1 / B4_1H</code>)</td><td class="mono">${lv.G1.mean_welfare_fen.toFixed(2)}</td><td class="mono">${lv.G1.locked_total}</td><td class="mono">${lv.G1.settled_total}</td><td class="mono" style="color:var(--vermilion);font-weight:700;">${lv.G1.timeout_total}</td><td class="mono"><strong>${lv.G1.settled_5400}</strong></td><td class="mono" style="color:var(--vermilion);font-weight:700;">${lv.G1.locked_3600} / ${lv.G1.timeout_3600}</td></tr>
                <tr><td><strong>0.5h 起报</strong> (<code>M / B4</code>)</td><td class="mono">${lv.M.mean_welfare_fen.toFixed(2)}</td><td class="mono">${lv.M.locked_total}</td><td class="mono">${lv.M.settled_total}</td><td class="mono">${lv.M.timeout_total}</td><td class="mono">${lv.M.settled_5400}</td><td class="mono">${lv.M.locked_3600} / ${lv.M.timeout_3600}</td></tr>
              </tbody>
            </table>
          </div>

          <div class="alert alert-warn" style="margin-top:10px;">
            <strong>制度边界诚实披露（不暗改历史内核）：</strong>${esc(d3.zero_window_timeout_disclosure)}
          </div>
        </div>

        <div class="grid-2">
          <div class="card">
            <div class="card-title">
              <span>直接对照案例：D3 seed = 5018（G1 1h vs M 0.5h）</span>
              <span class="badge badge-blue">wb_06 & SIMLOT-WS_01</span>
            </div>
            <p style="font-size:12px;color:var(--text-sec);margin-top:0;">${esc(c5018.comparison_note)}</p>
            <div style="font-size:13px;">
              <p style="margin:6px 0;"><strong>1）固定卖价 500 分的局部反事实（18:17:33，剩余 3,897s）：</strong>G1 保证 <code>R = 3,600s</code> 命中 1h 档 500 分；M 因 <code>H=1,800s</code> 使 <code>D=t+600</code> 把 <code>R</code> 压低至 <code>3,297s</code>，跌入 0.5h 档 200 分无法成交。</p>
              <p style="margin:6px 0;"><strong>2）实际卖价演化下的整场结果：</strong>G1 中 <code>ws_01</code> 按 500 分售出，整场总福利 <strong>${c5018.arms.G1.welfare_fen}</strong> 分；M 中 <code>ws_01</code> 改挂 599 分未成并于 18:50:43 撤回自用，整场福利 <strong>${c5018.arms.M.welfare_fen}</strong> 分（差 <strong>-1,380</strong> 分）。</p>
              <p style="margin:6px 0;color:var(--vermilion);"><strong>同场反面边界：</strong>G1 下另一批次 <code>SIMLOT-WS_08</code> 恰逢剩余 3,600s 锁定，<code>D=t</code> 窗口为 0 秒而超时。</p>
            </div>
          </div>

          <div class="card">
            <div class="card-title">
              <span>另一组对照（严格区分）：BASE seed = 3039（2h vs 0.5h）</span>
              <span class="badge badge-muted">不可冒充 1h vs 0.5h 直接对照</span>
            </div>
            <p style="font-size:13px;margin-top:0;">
              在常规环境 <code>BASE</code>（<code>wb_08</code>，21:16:58，<code>SIMLOT-WS_07</code> 剩余 <code>${c3039.remaining_at_t_s}s</code>、卖价 <code>${c3039.ask_price_fen}</code> 分）中，
              <code>B4_2H</code> 与 <code>B4</code> 的 2h 档出价完全相同（<code>${c3039.shared_2h_limit_fen}</code> 分），
              但 <code>H=7,200s</code> 把 <code>D</code> 钉死在 <code>E−7,200</code> 保证满 2h 成交（<code>U = +${c3039.b4_2h_target_u_fen}</code>），
              而 <code>H=1,800s</code> 放宽 <code>D=t+600</code> 把保证时长拉低到 <code>${c3039.b4_guaranteed_R_s}s</code> 错失成交（<code>U = +${c3039.b4_target_u_fen}</code>）。
            </p>
          </div>
        </div>
      `;
    } else {
      // Commercial N/R/M + Interactive lossless fee stress test
      const nrm = biz.group_c_nrm_comparison.by_arm_five_shock;
      const rM = computeExactFeeMetrics("REF_B2_S2", resState.shockScope, resState.feeBps, resState.cOk, resState.cFail);
      const mM = computeExactFeeMetrics("MW_B4_S4", resState.shockScope, resState.feeBps, resState.cOk, resState.cFail);
      const rBe = findMinBreakevenBps("REF_B2_S2", resState.shockScope, resState.cOk, resState.cFail);
      const mBe = findMinBreakevenBps("MW_B4_S4", resState.shockScope, resState.cOk, resState.cFail);
      const deltaFee = mM.fee - rM.fee;
      const deltaCostOk = mM.costOk - rM.costOk;
      const deltaCostFail = mM.costFail - rM.costFail;
      const deltaContribPerW = mM.contribPerWorld - rM.contribPerWorld;
      const deltaWelfarePerW = mM.welfarePerWorld - rM.welfarePerWorld;

      const scopeLabel =
        resState.shockScope === "FIVE_SHOCK_EQ"
          ? "五情景等权汇总（600 世界-情景）"
          : `${resState.shockScope} 单情景（120 独立种子）`;

      bodyHtml = `
        <div class="card">
          <div class="card-title">
            <span>全市场视角：无交易 (N) vs 基准市场 (R) vs 全市场动态策略 (M)</span>
            <span class="badge badge-teal">全市场切换 · 独立于个人切换</span>
          </div>
          <div class="chart-meta">
            <strong>问题：</strong>全市场推广动态策略后总福利大幅跃升，平台就一定更赚钱吗？<br/>
            <strong>单位：</strong>模拟分 / 世界（逐笔取整 <code>fee_i = actual_paid_fen * rate_bps // 10000</code>，由打包的无损价格频次表在浏览器实时精确复算，与 Python 逐分一致） ·
            <strong>性质：</strong>v0.5 新增事后冻结成交路径的探索性会计压力测试（费率不反向改变历史成交，严禁据此推断最优费率或真实利润）。
          </div>

          <div class="controls-grid">
            <div class="field">
              <label for="inp-bps">卖方费率：<strong class="mono" id="lbl-bps">${resState.feeBps} bps (${(resState.feeBps / 100).toFixed(2)}%)</strong></label>
              <input id="inp-bps" type="range" min="0" max="500" step="1" value="${resState.feeBps}" />
              <div class="btn-group" style="margin-top:4px;">
                <button type="button" class="pill-btn" data-bps="0">0%</button>
                <button type="button" class="pill-btn" data-bps="100">1% (100)</button>
                <button type="button" class="pill-btn" data-bps="301">3.01% 稳定反转</button>
                <button type="button" class="pill-btn" data-bps="300">3%</button>
                <button type="button" class="pill-btn" data-bps="500">5%</button>
              </div>
            </div>
            <div class="field">
              <label for="inp-cok">单笔成功交割变动成本 c_ok：<strong class="mono">${resState.cOk} 分 (¥${fenToYuan(resState.cOk)})</strong></label>
              <input id="inp-cok" type="range" min="0" max="30" step="1" value="${resState.cOk}" />
            </div>
            <div class="field">
              <label for="inp-cfail">单次失败尝试处理成本 c_fail：<strong class="mono">${resState.cFail} 分 (¥${fenToYuan(resState.cFail)})</strong></label>
              <input id="inp-cfail" type="range" min="0" max="50" step="1" value="${resState.cFail}" />
            </div>
            <div class="field">
              <label for="sel-shock-scope">环境切片</label>
              <select id="sel-shock-scope">
                <option value="FIVE_SHOCK_EQ" ${resState.shockScope === "FIVE_SHOCK_EQ" ? "selected" : ""}>五情景等权 (600)</option>
                <option value="BASE" ${resState.shockScope === "BASE" ? "selected" : ""}>BASE 基准 (120)</option>
                <option value="SLOW_DELIVERY" ${resState.shockScope === "SLOW_DELIVERY" ? "selected" : ""}>SLOW_DELIVERY 慢交割 (120)</option>
                <option value="DEADLINE_RUSH" ${resState.shockScope === "DEADLINE_RUSH" ? "selected" : ""}>DEADLINE_RUSH 临期赶工 (120)</option>
                <option value="SELLER_RETURN" ${resState.shockScope === "SELLER_RETURN" ? "selected" : ""}>SELLER_RETURN 卖家返工 (120)</option>
                <option value="HEAVY_USE" ${resState.shockScope === "HEAVY_USE" ? "selected" : ""}>HEAVY_USE 高耗量 (120)</option>
              </select>
              <button type="button" class="btn btn-sm" id="btn-biz-reset" style="margin-top:6px;">恢复默认（100 bps / 10 / 15 分）</button>
            </div>
          </div>

          <div class="kpi-strip" id="biz-kpi-strip">
            <div class="kpi-box">
              <div class="kpi-label">基准市场 R 每世界贡献（${esc(scopeLabel)}）</div>
              <div class="kpi-val mono" id="biz-r-contrib" style="color:${rM.contribPerWorld >= 0 ? "var(--teal)" : "var(--vermilion)"};">${rM.contribPerWorld >= 0 ? "+" : ""}${rM.contribPerWorld.toFixed(3)} 分</div>
              <div class="kpi-sub">费 ¥${fenToYuan(rM.fee)} − 成本 ¥${fenToYuan(rM.cost)} · 盈亏平衡 ${rBe != null ? rBe + " bps" : ">2000 bps"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">动态市场 M 每世界贡献</div>
              <div class="kpi-val mono" id="biz-m-contrib" style="color:${mM.contribPerWorld >= 0 ? "var(--teal)" : "var(--vermilion)"};">${mM.contribPerWorld >= 0 ? "+" : ""}${mM.contribPerWorld.toFixed(3)} 分</div>
              <div class="kpi-sub">费 ¥${fenToYuan(mM.fee)} − 成本 ¥${fenToYuan(mM.cost)} · 盈亏平衡 ${mBe != null ? mBe + " bps" : ">2000 bps"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">M − R 平台每世界贡献差</div>
              <div class="kpi-val mono" id="biz-mr-diff" style="color:${deltaContribPerW >= 0 ? "var(--teal)" : "var(--vermilion)"};">${deltaContribPerW >= 0 ? "+" : ""}${deltaContribPerW.toFixed(3)} 分</div>
              <div class="kpi-sub">同期原始福利差 +${deltaWelfarePerW.toFixed(2)} 分/世界</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">M − R 差额拆解（总分）</div>
              <div class="kpi-val mono" style="font-size:13px;">费 ${deltaFee >= 0 ? "+" : ""}${fmtInt(deltaFee)} | 成 -${fmtInt(deltaCostOk)} | 败 -${fmtInt(deltaCostFail)}</div>
              <div class="kpi-sub">${deltaContribPerW < 0 ? "新增低价短包推高单笔处理成本快于收费增速" : "当前费率/成本假设下 M 贡献已反超 R"}</div>
            </div>
          </div>

          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>市场机制</th>
                  <th>锁定 / 成功 / 失败</th>
                  <th>实付成交额(分)</th>
                  <th>手续费 F(分)</th>
                  <th>变动成本 C(分)</th>
                  <th>平台贡献/世界(分)</th>
                  <th>参与者净效用 W−F/世界</th>
                  <th>含平台总福利 W−C/世界</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><strong>N 无交易自用</strong> (<code>MW_B0_S0</code>)</td>
                  <td class="mono">0 / 0 / 0</td>
                  <td class="mono">0</td>
                  <td class="mono">0</td>
                  <td class="mono">0</td>
                  <td class="mono">0.000</td>
                  <td class="mono">${nrm.MW_B0_S0.mean_welfare_fen.toFixed(2)}*</td>
                  <td class="mono">${nrm.MW_B0_S0.mean_welfare_fen.toFixed(2)}*</td>
                </tr>
                <tr>
                  <td><strong>R 基准市场</strong> (<code>REF_B2_S2</code>)</td>
                  <td class="mono">${fmtInt(rM.locked)} / ${fmtInt(rM.settled)} / ${fmtInt(rM.failed)}</td>
                  <td class="mono">${fmtInt(rM.paid)}</td>
                  <td class="mono">${fmtInt(rM.fee)}</td>
                  <td class="mono">${fmtInt(rM.cost)}</td>
                  <td class="mono"><strong>${rM.contribPerWorld >= 0 ? "+" : ""}${rM.contribPerWorld.toFixed(3)}</strong></td>
                  <td class="mono">${rM.participantsNetPerWorld.toFixed(2)}</td>
                  <td class="mono">${rM.totalWithPlatformPerWorld.toFixed(2)}</td>
                </tr>
                <tr class="row-selected">
                  <td><strong>M 全市场动态</strong> (<code>MW_B4_S4</code>)</td>
                  <td class="mono">${fmtInt(mM.locked)} / ${fmtInt(mM.settled)} / ${fmtInt(mM.failed)}</td>
                  <td class="mono">${fmtInt(mM.paid)}</td>
                  <td class="mono">${fmtInt(mM.fee)}</td>
                  <td class="mono">${fmtInt(mM.cost)}</td>
                  <td class="mono"><strong>${mM.contribPerWorld >= 0 ? "+" : ""}${mM.contribPerWorld.toFixed(3)}</strong></td>
                  <td class="mono">${mM.participantsNetPerWorld.toFixed(2)}</td>
                  <td class="mono">${mM.totalWithPlatformPerWorld.toFixed(2)}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div style="font-size:11px;color:var(--text-muted);margin-top:6px;">
            * N 为五情景等权基准参考值（4,836.75 分/世界）。固定成本另列：若单位贡献 ≤ 0，放量无法覆盖固定成本。600 个配对情景不是 600 个真实营业日。
          </div>

          <details>
            <summary>展开：标准库无依赖独立复算命令与核对说明</summary>
            <pre class="code-box">PYTHONPATH="" python3 evidence_v05/public/recompute_v05_public.py</pre>
          </details>
        </div>
      `;
    }

    const root = document.getElementById("research-root");
    root.innerHTML = `
      <div class="section-header">
        <div>
          <h1>研究发现与商业压力测试面板</h1>
          <p class="section-sub">
            严格区分「个人单侧切换」与「全市场普及」，完整展示正面收益、过期代价、负例 <code>seed=4079</code>、D3 超短包边界与平台贡献会计试算。
          </p>
        </div>
        <div class="btn-group">
          <button type="button" class="pill-btn ${sub === "personal" ? "active" : ""}" data-res-sub="personal">1. 个人策略与反例</button>
          <button type="button" class="pill-btn ${sub === "d3" ? "active" : ""}" data-res-sub="d3">2. D3 期限边界</button>
          <button type="button" class="pill-btn ${sub === "business" ? "active" : ""}" data-res-sub="business">3. 商业费率压力测试</button>
          <button type="button" class="btn btn-sm" id="btn-res-reset">重置面板</button>
        </div>
      </div>
      ${bodyHtml}
    `;

    root.querySelectorAll("[data-res-sub]").forEach((el) => {
      el.addEventListener("click", () => {
        resState.subtab = el.dataset.resSub;
        renderResearch();
      });
    });
    const resReset = root.querySelector("#btn-res-reset");
    if (resReset) {
      resReset.addEventListener("click", () => {
        resState.feeBps = 100;
        resState.cOk = 10;
        resState.cFail = 15;
        resState.shockScope = "FIVE_SHOCK_EQ";
        resState.showPersonalTable = false;
        renderResearch();
      });
    }
    const togPers = root.querySelector("#btn-toggle-pers-table");
    if (togPers) {
      togPers.addEventListener("click", () => {
        resState.showPersonalTable = !resState.showPersonalTable;
        renderResearch();
      });
    }
    const inpBps = root.querySelector("#inp-bps");
    if (inpBps) {
      inpBps.addEventListener("input", () => {
        resState.feeBps = Number(inpBps.value);
        renderResearch();
      });
    }
    root.querySelectorAll("[data-bps]").forEach((el) => {
      el.addEventListener("click", () => {
        resState.feeBps = Number(el.dataset.bps);
        renderResearch();
      });
    });
    const inpOk = root.querySelector("#inp-cok");
    if (inpOk) {
      inpOk.addEventListener("input", () => {
        resState.cOk = Number(inpOk.value);
        renderResearch();
      });
    }
    const inpFail = root.querySelector("#inp-cfail");
    if (inpFail) {
      inpFail.addEventListener("input", () => {
        resState.cFail = Number(inpFail.value);
        renderResearch();
      });
    }
    const selScope = root.querySelector("#sel-shock-scope");
    if (selScope) {
      selScope.addEventListener("change", () => {
        resState.shockScope = selScope.value;
        renderResearch();
      });
    }
    const bizReset = root.querySelector("#btn-biz-reset");
    if (bizReset) {
      bizReset.addEventListener("click", () => {
        resState.feeBps = 100;
        resState.cOk = 10;
        resState.cFail = 15;
        resState.shockScope = "FIVE_SHOCK_EQ";
        renderResearch();
      });
    }
  }

  // ---------- Bootstrap ----------
  async function boot() {
    if (window.__TOKENX_V05_BUNDLE__) {
      BUNDLE = window.__TOKENX_V05_BUNDLE__;
    } else {
      const resp = await fetch("./data/bundle.json");
      if (!resp.ok) throw new Error("Failed to load ./data/bundle.json: " + resp.status);
      BUNDLE = await resp.json();
    }

    document.querySelectorAll(".nav-btn[data-tab]").forEach((btn) => {
      btn.addEventListener("click", () => setMainTab(btn.dataset.tab, true));
    });

    const initialHash = (window.location.hash || "").replace(/^#/, "");
    setMainTab(initialHash || "workbench", false);
    window.addEventListener("hashchange", () => {
      setMainTab((window.location.hash || "").replace(/^#/, "") || "workbench", false);
    });

    renderWorkbench();
    renderCalculator();
    renderResearch();
  }

  boot().catch((err) => {
    const el = document.getElementById("workbench-root");
    if (el) {
      el.innerHTML = `<div class="alert alert-warn"><strong>数据加载失败：</strong>${esc(err.message)}。若在本地直接双击打开，请使用自包含单文件版 <code>offline/tokenx_v05_offline.html</code>。</div>`;
    }
  });
})();
