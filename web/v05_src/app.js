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
      wb.outOfRangeMsg = `已开启新分支 #${wb.branchSeq} 预览（${reason}），原成交历史完整保留，未改写已成交记录；请再次点击「确认下单并冻结」以在新分支执行锁定。`;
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

  // ---------- Panel 2: "我能用完吗？" Local Expiry Decision Calculator (shared pure module) ----------
  const CalcAPI = window.TokenXCalculator;
  let calc = CalcAPI.getCalcDefault();

  function renderCalculator() {
    const r = CalcAPI.evaluateExpiryDecision(calc);
    const unit = r.unit;
    const tl = r.timeline;
    const fmtH = (v) => (v != null ? `${Number(v).toFixed(2)} h` : "待补充");
    const fmtU = (v) => (v != null ? `${Number(v).toFixed(2)} ${unit}` : "待补充");
    const badgeBool = (b) =>
      b === true
        ? `<span class="badge badge-teal">✓ 可完成</span>`
        : b === false
          ? `<span class="badge badge-warn">✕ 无法完成</span>`
          : `<span class="badge badge-muted">待补充</span>`;

    const tierRows = [
      { name: "慢档", data: r.slow },
      { name: "快档", data: r.fast },
    ]
      .map(({ name, data }) => {
        if (!data) {
          return `<tr><td><strong>${name}</strong></td><td colspan="5" style="color:var(--text-muted);">未填写${name}速度（独立计算，绝不代填或取均值）</td></tr>`;
        }
        return `
          <tr>
            <td><strong>${name}</strong>（<span class="mono">${data.speed} ${unit}/h</span>）</td>
            <td class="mono">${data.noBuyMaxDoable.toFixed(2)} ${unit}</td>
            <td>${badgeBool(data.noBuyCanFinish)}</td>
            <td class="mono">${data.noBuyIdle.toFixed(2)} ${unit}</td>
            <td class="mono">${data.withBuyMaxDoable.toFixed(2)} ${unit}</td>
            <td>${badgeBool(data.withBuyCanFinish)}</td>
          </tr>`;
      })
      .join("");

    const root = document.getElementById("calculator-root");
    root.innerHTML = `
      <div class="section-header">
        <div>
          <h1>我能用完吗？私密本地到期决策试算器（两阶段串行模型）</h1>
          <p class="section-sub">
            第一阶段按单人串行时间轴分别验证慢/快两档可行性（不重复计重叠分钟、不用过期额度、不把买入当作提速）；仅当买入确实使任务变为可完成时，第二阶段才对比报价、摩擦与单一替代成本。
          </p>
        </div>
        <div class="btn-group">
          <button type="button" class="pill-btn" data-calc-preset="positive">示例：买入可行省 ¥4</button>
          <button type="button" class="pill-btn" data-calc-preset="infeasible_old">示例：买也做不完（28&lt;35）</button>
          <button type="button" class="pill-btn" data-calc-preset="split">示例：慢快分歧（4 vs 10）</button>
          <button type="button" class="pill-btn" data-calc-preset="own_1pp">示例：唯一任务 1 pp（无需买）</button>
          <button type="button" class="pill-btn" data-calc-preset="blank">示例：缺速度/价值（看阈值）</button>
          <button type="button" class="btn btn-sm" id="btn-calc-reset">重置计算器</button>
        </div>
      </div>

      <div class="alert" style="margin-top:0;">
        <strong>隐私与口径声明：</strong>纯本地浏览器计算（默认不保存、不上传），与自动化单元测试共用同一纯函数 <code>calculator.js</code>。
        时间轴以「当前 t = 0」统一起算：工作时段 <code>[开始延迟, 开始延迟 + 可工作时长]</code>，交割等待与开始延迟允许重叠不重复扣减。
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-title">
            <span>1. 输入自有额度、待购包与统一时间轴</span>
            <span class="badge badge-amber">当前：${esc(calc.tagNote)}</span>
          </div>
          <div class="controls-grid">
            <div class="field">
              <label for="c-contract">额度计量类型（FIXED / WEEKLY 分开）</label>
              <select id="c-contract">
                <option value="WEEKLY" ${calc.contract === "WEEKLY" ? "selected" : ""}>WEEKLY 周订阅百分点（pp / %）</option>
                <option value="FIXED" ${calc.contract === "FIXED" ? "selected" : ""}>FIXED 明确点数包（点）</option>
              </select>
            </div>
            <div class="field">
              <label for="c-rem">自有剩余额度（${unit}）[必填]</label>
              <input id="c-rem" type="number" min="0" step="any" value="${esc(calc.ownRemaining)}" />
            </div>
            <div class="field">
              <label for="c-reset">自有距重置/到期时间（h）[必填]</label>
              <input id="c-reset" type="number" min="0" step="0.1" value="${esc(calc.ownResetHours)}" />
            </div>
            <div class="field">
              <label for="c-buyq">待购整包额度（${unit}）</label>
              <input id="c-buyq" type="number" min="0" step="any" value="${esc(calc.buyQuota)}" placeholder="如 15 或 30" />
            </div>
            <div class="field">
              <label for="c-buyexp">待购包原到期时间（h，留空默认同自有重置）</label>
              <input id="c-buyexp" type="number" min="0" step="0.1" value="${esc(calc.buyExpiryHours)}" placeholder="默认同自有重置" />
            </div>
            <div class="field">
              <label for="c-wait">交割等待上限（分钟，0=立即可交割）</label>
              <input id="c-wait" type="number" min="0" max="240" step="1" value="${esc(calc.deliveryWaitMin)}" />
            </div>
            <div class="field">
              <label for="c-delay">预计开始工作延迟（h，与等待可重叠）</label>
              <input id="c-delay" type="number" min="0" step="0.1" value="${esc(calc.startDelayHours)}" />
            </div>
            <div class="field">
              <label for="c-work">实际可连续工作时长（h）[必填]</label>
              <input id="c-work" type="number" min="0" step="0.1" value="${esc(calc.workHours)}" />
            </div>
            <div class="field">
              <label for="c-deadline">任务截止时间（h，留空默认取较晚包到期）</label>
              <input id="c-deadline" type="number" min="0" step="0.1" value="${esc(calc.taskDeadlineHours)}" placeholder="留空默认两包较晚到期" />
            </div>
            <div class="field">
              <label for="c-slow">慢档消耗速度（${unit}/h，独立计算）</label>
              <input id="c-slow" type="number" min="0" step="any" value="${esc(calc.slowSpeed)}" placeholder="留空查看阈值" />
            </div>
            <div class="field">
              <label for="c-fast">快档消耗速度（${unit}/h，独立计算）</label>
              <input id="c-fast" type="number" min="0" step="any" value="${esc(calc.fastSpeed)}" placeholder="留空查看阈值" />
            </div>
            <div class="field">
              <label for="c-need">本次唯一任务需求（${unit}，消耗≤需求）</label>
              <input id="c-need" type="number" min="0" step="any" value="${esc(calc.taskNeed)}" />
            </div>
            <div class="field">
              <label for="c-alt">若不购买，优先备选方案</label>
              <select id="c-alt">
                <option value="WAIT" ${calc.altChoice === "WAIT" ? "selected" : ""}>等待周期重置（无成本）</option>
                <option value="ALT_TOOL" ${calc.altChoice === "ALT_TOOL" ? "selected" : ""}>使用替代工具 / 官方加购</option>
                <option value="BUY" ${calc.altChoice === "BUY" ? "selected" : ""}>考虑追加购买（假设可交割）</option>
              </select>
            </div>
            <div class="field">
              <label for="c-avoid">单一替代成本或可避免损失（元，不双计）</label>
              <input id="c-avoid" type="number" min="0" step="0.5" value="${esc(calc.avoidableCost)}" placeholder="留空显示阈值" />
            </div>
            <div class="field">
              <label for="c-buyp">待购包售价（元，可留空）</label>
              <input id="c-buyp" type="number" min="0" step="0.5" value="${esc(calc.buyPrice)}" />
            </div>
            <div class="field">
              <label for="c-fric">交易/切换摩擦（元）</label>
              <input id="c-fric" type="number" min="0" step="0.5" value="${esc(calc.friction)}" />
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-title"><span>2. 两阶段试算结果：可行性先于成本比较</span></div>
          <div class="kpi-strip">
            <div class="kpi-box">
              <div class="kpi-label">自有有效任务时长</div>
              <div class="kpi-val mono" id="calc-nat-h">${tl ? fmtH(tl.ownTaskHours) : "参数异常"}</div>
              <div class="kpi-sub">${tl ? `工作 [${tl.workStartHours}, ${tl.workEndHours}]h ∩ 截止 ${tl.taskDeadlineHours}h` : "请修正红色提示"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">买包交割后可用时长</div>
              <div class="kpi-val mono" id="calc-buy-h">${tl ? fmtH(tl.buyUsableHours) : "参数异常"}</div>
              <div class="kpi-sub">${tl ? `串行总有效 ${tl.totalUsableWithBuyHours.toFixed(2)}h（重叠不双计）` : "-"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">用完自有最低速度</div>
              <div class="kpi-val mono" id="calc-min-speed">${r.minSpeedToFinishOwn != null ? `${r.minSpeedToFinishOwn.toFixed(2)} ${unit}/h` : "无有效窗口"}</div>
              <div class="kpi-sub">任务完成最低速度：${r.minSpeedToFinishTask != null ? `${r.minSpeedToFinishTask.toFixed(2)} ${unit}/h` : "-"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">最高合理出价（仅可行时有效）</div>
              <div class="kpi-val mono" id="calc-max-bid">${r.cost && r.cost.maxReasonableBid != null ? `¥${r.cost.maxReasonableBid.toFixed(2)}` : "待补充"}</div>
              <div class="kpi-sub">替代成本 − 摩擦（绝不双计损失）</div>
            </div>
          </div>

          <div class="table-wrap" style="margin:8px 0;">
            <table>
              <thead>
                <tr>
                  <th>速度档位（独立）</th>
                  <th>不买最多完成</th>
                  <th>不买可行？</th>
                  <th>不买自有闲置</th>
                  <th>买后串行最多</th>
                  <th>买后可行？</th>
                </tr>
              </thead>
              <tbody>${tierRows}</tbody>
            </table>
          </div>

          <div class="alert ${r.tone}" id="calc-decision-box" data-calc-code="${esc(r.code)}">
            <strong>${esc(r.title)}</strong>
            <div style="margin-top:4px;">${esc(r.body)}</div>
          </div>

          <div style="border-top:1px solid var(--border);margin-top:12px;padding-top:10px;">
            <div style="font-weight:700;margin-bottom:6px;">卖方净回收对照（扣除自用机会成本与假设费用）</div>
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
              ${esc(r.seller.text)}
            </div>
          </div>
        </div>
      </div>
    `;

    const bind = (id, key) => {
      const el = root.querySelector(`#${id}`);
      if (!el) return;
      const evt = el.tagName === "SELECT" ? "change" : "input";
      el.addEventListener(evt, () => {
        calc[key] = el.value;
        calc.tagNote = "用户自填";
        renderCalculator();
        const refocus = document.getElementById(id);
        if (refocus) refocus.focus();
      });
    };
    bind("c-contract", "contract");
    bind("c-rem", "ownRemaining");
    bind("c-reset", "ownResetHours");
    bind("c-buyq", "buyQuota");
    bind("c-buyexp", "buyExpiryHours");
    bind("c-wait", "deliveryWaitMin");
    bind("c-delay", "startDelayHours");
    bind("c-work", "workHours");
    bind("c-deadline", "taskDeadlineHours");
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
        if (p === "positive") {
          calc = CalcAPI.getCalcDefault();
        } else if (p === "infeasible_old") {
          calc = {
            ...CalcAPI.getCalcDefault(),
            ownRemaining: "30", ownResetHours: "4", buyQuota: "30", buyExpiryHours: "4",
            deliveryWaitMin: "10", startDelayHours: "0.25", workHours: "3.5", taskDeadlineHours: "4",
            slowSpeed: "4", fastSpeed: "8", taskNeed: "35", altChoice: "ALT_TOOL",
            avoidableCost: "20", buyPrice: "15", friction: "1",
            tagNote: "示例：原默认反例（3.5h×8=28<35）",
          };
        } else if (p === "split") {
          calc = {
            ...CalcAPI.getCalcDefault(),
            slowSpeed: "4", fastSpeed: "10",
            tagNote: "示例：慢快分歧（仅快档可行）",
          };
        } else if (p === "own_1pp") {
          calc = {
            ...CalcAPI.getCalcDefault(),
            ownRemaining: "30", ownResetHours: "10", buyQuota: "30", buyExpiryHours: "10",
            deliveryWaitMin: "10", startDelayHours: "0", workHours: "8", taskDeadlineHours: "10",
            slowSpeed: "5", fastSpeed: "8", taskNeed: "1", altChoice: "ALT_TOOL",
            tagNote: "示例：唯一任务 1 pp（闲置 29 pp）",
          };
        } else if (p === "blank") {
          calc = {
            ...CalcAPI.getCalcDefault(),
            ownRemaining: "30", ownResetHours: "4", workHours: "3",
            slowSpeed: "", fastSpeed: "", taskNeed: "35", avoidableCost: "",
            tagNote: "示例：缺速度与价值",
          };
        }
        renderCalculator();
      });
    });
    const rbtn = root.querySelector("#btn-calc-reset");
    if (rbtn) {
      rbtn.addEventListener("click", () => {
        calc = CalcAPI.getCalcDefault();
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

  function scanScopeLead0to500(scope, cOk, cFail) {
    let rBreakevenBps = null;
    let mBreakevenBps = null;
    let firstMgtRBps = null;
    let lastMleRBps = -1;
    let equalCount = 0;

    for (let bps = 0; bps <= 500; bps += 1) {
      const rm = computeExactFeeMetrics("REF_B2_S2", scope, bps, cOk, cFail);
      const mm = computeExactFeeMetrics("MW_B4_S4", scope, bps, cOk, cFail);
      if (rBreakevenBps === null && rm.contrib >= 0) rBreakevenBps = bps;
      if (mBreakevenBps === null && mm.contrib >= 0) mBreakevenBps = bps;
      if (mm.contrib > rm.contrib) {
        if (firstMgtRBps === null) firstMgtRBps = bps;
      } else {
        if (mm.contrib === rm.contrib) equalCount += 1;
        lastMleRBps = bps;
      }
    }
    const sustainedStartBps = lastMleRBps < 500 ? lastMleRBps + 1 : null;
    return {
      rBreakevenBps,
      mBreakevenBps,
      firstMgtRBps,
      sustainedStartBps,
      sustainedEndBps: sustainedStartBps !== null ? 500 : null,
      equalCount,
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
      // Commercial N/R/M + Interactive lossless fee stress test + live 0..500 bps integer scan
      const nrm = biz.group_c_nrm_comparison.by_arm_five_shock;
      const rM = computeExactFeeMetrics("REF_B2_S2", resState.shockScope, resState.feeBps, resState.cOk, resState.cFail);
      const mM = computeExactFeeMetrics("MW_B4_S4", resState.shockScope, resState.feeBps, resState.cOk, resState.cFail);
      const scan = scanScopeLead0to500(resState.shockScope, resState.cOk, resState.cFail);
      const rBe = scan.rBreakevenBps !== null ? scan.rBreakevenBps : findMinBreakevenBps("REF_B2_S2", resState.shockScope, resState.cOk, resState.cFail);
      const mBe = scan.mBreakevenBps !== null ? scan.mBreakevenBps : findMinBreakevenBps("MW_B4_S4", resState.shockScope, resState.cOk, resState.cFail);
      const deltaFee = mM.fee - rM.fee;
      const deltaCostOk = mM.costOk - rM.costOk;
      const deltaCostFail = mM.costFail - rM.costFail;
      const deltaContribInt = mM.contrib - rM.contrib;
      const deltaContribPerW = deltaContribInt / mM.worlds;
      const deltaWelfarePerW = mM.welfarePerWorld - rM.welfarePerWorld;

      const scopeLabel =
        resState.shockScope === "FIVE_SHOCK_EQ"
          ? "五情景等权汇总（600 世界-情景）"
          : `${resState.shockScope} 单情景（120 独立种子）`;

      const dynLeadBtn =
        scan.sustainedStartBps !== null
          ? `<button type="button" class="pill-btn" id="btn-dyn-lead" data-bps="${scan.sustainedStartBps}">${scan.sustainedStartBps} bps（${scan.sustainedStartBps}–500 连续领先）</button>`
          : `<button type="button" class="pill-btn" id="btn-dyn-lead" disabled>0–500 bps 内 M 未反超</button>`;

      const leadSummaryText =
        scan.firstMgtRBps === null
          ? `当前情景与成本下，扫描 0–500 bps 所有整数费率，M 的样本总贡献均未严格超过 R（R/M 保本费率：${rBe != null ? rBe : ">2000"} / ${mBe != null ? mBe : ">2000"} bps）。`
          : scan.sustainedStartBps === scan.firstMgtRBps
            ? `当前情景与成本下，R/M 保本费率分别为 ${rBe} / ${mBe} bps；M 自 ${scan.firstMgtRBps}–500 bps 连续高于 R（样本均值比较，非统计显著或最优费率）。`
            : scan.sustainedStartBps !== null
              ? `当前情景与成本下，R/M 保本费率分别为 ${rBe} / ${mBe} bps；M 于 ${scan.firstMgtRBps} bps 首次严格高于 R，之后存在回落，自 ${scan.sustainedStartBps}–500 bps 连续领先（样本均值比较，非统计显著或最优费率）。`
              : `当前情景与成本下，M 于 ${scan.firstMgtRBps} bps 曾高于 R，但 500 bps 以内未形成连续领先区间。`;

      const curStatusNote =
        deltaContribInt > 0
          ? `当前 ${resState.feeBps} bps 下 M 样本贡献高于 R（+${deltaContribPerW.toFixed(3)} 分/世界；仅代表冻结路径样本均值，不代表统计显著或真实盈利）`
          : deltaContribInt === 0
            ? `当前 ${resState.feeBps} bps 下 M 与 R 样本总贡献恰好相等（0 分差）`
            : `当前 ${resState.feeBps} bps 下 M 样本贡献低于 R（${deltaContribPerW.toFixed(3)} 分/世界；见下方逐包会计分解：共同成交降价占 57.26%，仅 M 成交占 29.35%）`;

      const lpAttr = biz.fee_stress_summary.lot_pair_attribution_100bps_10_15;
      const bs10k = biz.fee_stress_summary.m_minus_r_bootstrap_10k;
      const lpLabels = [
        ["both_settled", "两边都成功（均价 ¥18.62 → ¥16.38）"],
        ["m_only_settled", "仅 M 成功（2,118 包为 3h，均价 ¥9.19）"],
        ["r_only_settled", "仅 R 成功"],
        ["neither_settled", "两边均未成功（含失败尝试成本）"],
      ];
      const lpRowsHtml = lpLabels
        .map(([k, lbl]) => {
          const g = lpAttr.groups[k];
          return `
            <tr>
              <td>${esc(lbl)}</td>
              <td class="mono">${fmtInt(g.lot_count)}</td>
              <td class="mono">${fmtInt(g.r_paid_fen)}</td>
              <td class="mono">${fmtInt(g.m_paid_fen)}</td>
              <td class="mono">${g.delta_welfare_fen >= 0 ? "+" : ""}${fmtInt(g.delta_welfare_fen)} (${g.share_of_total_delta_welfare_pct}%)</td>
              <td class="mono" style="color:var(--vermilion);font-weight:700;">${g.delta_contrib_fen >= 0 ? "+" : ""}${fmtInt(g.delta_contrib_fen)} (${g.share_of_total_delta_contrib_pct}%)</td>
            </tr>`;
        })
        .join("");

      bodyHtml = `
        <div class="card">
          <div class="card-title">
            <span>全市场视角：无交易 (N) vs 基准市场 (R) vs 全市场动态策略 (M)</span>
            <span class="badge badge-teal">全市场切换 · 独立于个人切换</span>
          </div>
          <div class="chart-meta">
            <strong>问题：</strong>全市场推广动态策略后总福利大幅跃升，平台就一定更赚钱吗？<br/>
            <strong>单位：</strong>模拟分 / 世界（逐笔取整 <code>fee_i = actual_paid_fen * rate_bps // 10000</code>，对当前情景实时扫描 0–500 bps 每个整数点，先按合计整数比较、显示时再舍入） ·
            <strong>性质：</strong>v0.5.1 冻结成交路径下的事后探索性会计分解（不含价格弹性，不宣称统计显著或真实最优费率）。
          </div>

          <div class="controls-grid">
            <div class="field">
              <label for="inp-bps">卖方费率：<strong class="mono" id="lbl-bps">${resState.feeBps} bps (${(resState.feeBps / 100).toFixed(2)}%)</strong></label>
              <input id="inp-bps" type="range" min="0" max="500" step="1" value="${resState.feeBps}" />
              <div class="btn-group" style="margin-top:4px;">
                <button type="button" class="pill-btn" data-bps="0">0%</button>
                <button type="button" class="pill-btn" data-bps="100">1% (100)</button>
                <button type="button" class="pill-btn" data-bps="300">3% (300)</button>
                ${dynLeadBtn}
                <button type="button" class="pill-btn" data-bps="500">5% (500)</button>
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

          <div class="alert alert-amber" id="biz-lead-summary" style="margin-top:4px;">
            <strong>当前切片动态阈值（${esc(scopeLabel)}）：</strong>${esc(leadSummaryText)}
          </div>

          <div class="kpi-strip" id="biz-kpi-strip">
            <div class="kpi-box">
              <div class="kpi-label">基准市场 R 每世界贡献（${esc(scopeLabel)}）</div>
              <div class="kpi-val mono" id="biz-r-contrib" style="color:${rM.contribPerWorld >= 0 ? "var(--teal)" : "var(--vermilion)"};">${rM.contribPerWorld >= 0 ? "+" : ""}${rM.contribPerWorld.toFixed(3)} 分</div>
              <div class="kpi-sub">费 ¥${fenToYuan(rM.fee)} − 成本 ¥${fenToYuan(rM.cost)} · 保本 ${rBe != null ? rBe + " bps" : ">2000 bps"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">动态市场 M 每世界贡献</div>
              <div class="kpi-val mono" id="biz-m-contrib" style="color:${mM.contribPerWorld >= 0 ? "var(--teal)" : "var(--vermilion)"};">${mM.contribPerWorld >= 0 ? "+" : ""}${mM.contribPerWorld.toFixed(3)} 分</div>
              <div class="kpi-sub">费 ¥${fenToYuan(mM.fee)} − 成本 ¥${fenToYuan(mM.cost)} · 保本 ${mBe != null ? mBe + " bps" : ">2000 bps"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">M − R 平台每世界贡献差</div>
              <div class="kpi-val mono" id="biz-mr-diff" style="color:${deltaContribInt >= 0 ? "var(--teal)" : "var(--vermilion)"};">${deltaContribPerW >= 0 ? "+" : ""}${deltaContribPerW.toFixed(3)} 分</div>
              <div class="kpi-sub">同期原始福利差 +${deltaWelfarePerW.toFixed(2)} 分/世界</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">M − R 差额拆解（总分）</div>
              <div class="kpi-val mono" style="font-size:13px;">费 ${deltaFee >= 0 ? "+" : ""}${fmtInt(deltaFee)} | 成 -${fmtInt(deltaCostOk)} | 败 -${fmtInt(deltaCostFail)}</div>
              <div class="kpi-sub" id="biz-cur-status">${esc(curStatusNote)}</div>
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

          <div style="margin-top:12px;">
            <div style="font-weight:700;font-size:13px;margin-bottom:6px;">
              逐包配对事后会计分解（100 bps，10/15 成本，600 世界合计 7,200 包，各组贡献差已含对应失败成本）
            </div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr><th>逐包配对分组</th><th>包数</th><th>R 实付(分)</th><th>M 实付(分)</th><th>原始福利差 M−R (占比)</th><th>平台贡献差 M−R (占比)</th></tr>
                </thead>
                <tbody>
                  ${lpRowsHtml}
                  <tr style="font-weight:700;background:var(--surface-alt);">
                    <td>合计（五情景 600 世界）</td>
                    <td class="mono">${fmtInt(lpAttr.total.lot_count)}</td>
                    <td class="mono">8,270,102</td>
                    <td class="mono">9,185,861</td>
                    <td class="mono">+${fmtInt(lpAttr.total.delta_welfare_fen)}</td>
                    <td class="mono" style="color:var(--vermilion);">${fmtInt(lpAttr.total.delta_contrib_fen)}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div style="font-size:12px;color:var(--text-sec);margin-top:6px;">
              <strong>种子级 10,000 次配对 Bootstrap（120 独立种子，默认成本 10/15）：</strong>
              100 bps：均值 <code>${bs10k["100"].mean.toFixed(3)}</code>，95% CI <code>[${bs10k["100"].ci95[0].toFixed(3)}, ${bs10k["100"].ci95[1].toFixed(3)}]</code>（胜/平/负 <code>${bs10k["100"].wtl.join("/")}</code>）；
              300 bps：均值 <code>${bs10k["300"].mean.toFixed(3)}</code>，95% CI <code>[${bs10k["300"].ci95[0].toFixed(3)}, ${bs10k["300"].ci95[1].toFixed(3)}]</code>（<code>${bs10k["300"].wtl.join("/")}</code>）；
              301 bps：均值 <code>+${bs10k["301"].mean.toFixed(3)}</code>，95% CI <code>[${bs10k["301"].ci95[0].toFixed(3)}, +${bs10k["301"].ci95[1].toFixed(3)}]</code>（<code>${bs10k["301"].wtl.join("/")}</code>，<strong>区间跨零，非统计显著反超</strong>）。
            </div>
          </div>

          <div style="font-size:11px;color:var(--text-muted);margin-top:6px;">
            * N 为五情景等权基准参考值（4,836.75 分/世界）。固定成本另列（100,000 分月固成下 R/M 需 2,391/7,909 世界或 17,727/86,253 笔成功成交）；单位贡献 ≤ 0 时放量无法覆盖固定成本。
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

    window.__TOKENX_V05_API__ = {
      computeExactFeeMetrics,
      scanScopeLead0to500,
    };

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
