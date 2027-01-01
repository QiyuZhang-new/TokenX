/* TokenX v0.5 Independent Zero-Anchoring Anonymous Demand Survey (No Auto-Upload) */
(function () {
  "use strict";

  const HORIZONS_META = {
    "2h": { code: "2h", label: "保证交割后至少可用 2 小时" },
    "4h": { code: "4h", label: "保证交割后至少可用 4 小时" },
    "8h": { code: "8h", label: "保证交割后至少可用 8 小时" },
  };

  function shuffle(arr) {
    const a = arr.slice();
    for (let i = a.length - 1; i > 0; i -= 1) {
      const j = Math.floor(Math.random() * (i + 1));
      const tmp = a[i];
      a[i] = a[j];
      a[j] = tmp;
    }
    return a;
  }

  function genCode() {
    const chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
    let s = "P-";
    for (let i = 0; i < 6; i += 1) {
      s += chars[Math.floor(Math.random() * chars.length)];
    }
    return s;
  }

  const state = {
    participant_code: genCode(),
    horizon_order: shuffle(["2h", "4h", "8h"]),
    exportedOnce: false,
  };

  function renderPriceInputs(prefix, sideLabel) {
    return state.horizon_order
      .map((h) => {
        const meta = HORIZONS_META[h];
        const idMode = `${prefix}_${h}_mode`;
        const idAmt = `${prefix}_${h}_amt`;
        return `
          <div class="card" style="padding:10px 12px;margin-bottom:8px;background:var(--surface-alt);">
            <div style="font-weight:700;margin-bottom:6px;">${meta.label}（${sideLabel}）</div>
            <div class="controls-grid" style="margin-bottom:0;">
              <div class="field">
                <label for="${idMode}">作答方式（0 元 / 拒绝 / 不了解严格分码）</label>
                <select id="${idMode}" data-price-mode="${prefix}_${h}">
                  <option value="UNSURE">不了解 / 无法判断（UNSURE）</option>
                  <option value="REFUSE">明确拒绝交易（REFUSE）</option>
                  <option value="AMOUNT">填写具体金额（人民币整数元，允许填 0）</option>
                </select>
              </div>
              <div class="field">
                <label for="${idAmt}">金额（仅选「填写具体金额」时有效）</label>
                <input id="${idAmt}" type="number" min="0" max="10000" step="1" disabled placeholder="例如填 0 或任意整数" />
              </div>
            </div>
          </div>`;
      })
      .join("");
  }

  function getPriceValue(prefix, h) {
    const mode = document.getElementById(`${prefix}_${h}_mode`).value;
    if (mode === "REFUSE" || mode === "UNSURE") return mode;
    const raw = document.getElementById(`${prefix}_${h}_amt`).value.trim();
    if (raw === "") return "UNSURE";
    const n = parseInt(raw, 10);
    return Number.isFinite(n) && n >= 0 ? String(n) : "UNSURE";
  }

  function collectRow() {
    const consent = document.getElementById("q-consent").value;
    const uses = document.getElementById("q-uses").value;
    const reasons = Array.from(document.querySelectorAll("input[name='refuse_reason']:checked"))
      .map((el) => el.value)
      .join("|");

    return {
      schema_version: "v0.5-survey-1",
      data_source: "WEB_LOCAL_EXPORT",
      participant_code: document.getElementById("q-code").value.trim() || state.participant_code,
      consent,
      submitted_utc: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
      uses_capped_plan: consent === "1" ? uses : "DECLINE",
      plan_type: consent === "1" && uses === "YES" ? document.getElementById("q-plan-type").value : "OTHER",
      last_cycle_unused_band: consent === "1" && uses === "YES" ? document.getElementById("q-unused").value : "DECLINE",
      hit_cap_count_4cycles: consent === "1" && uses === "YES" ? document.getElementById("q-hit-cap").value : "DECLINE",
      mismatch_experience: consent === "1" && uses === "YES" ? document.getElementById("q-mismatch").value : "UNSURE_OR_DECLINE",
      blocked_task: consent === "1" && uses === "YES" ? document.getElementById("q-blocked").value : "NONE",
      wait_duration: consent === "1" && uses === "YES" ? document.getElementById("q-wait").value : "DID_NOT_WAIT",
      alt_action: consent === "1" && uses === "YES" ? document.getElementById("q-alt").value : "WAIT_RESET",
      extra_spend_band: consent === "1" && uses === "YES" ? document.getElementById("q-spend").value : "0_CNY",
      horizon_order: state.horizon_order.join("|"),
      buyer_wtp_2h: consent === "1" && uses === "YES" ? getPriceValue("buyer", "2h") : "UNSURE",
      buyer_wtp_4h: consent === "1" && uses === "YES" ? getPriceValue("buyer", "4h") : "UNSURE",
      buyer_wtp_8h: consent === "1" && uses === "YES" ? getPriceValue("buyer", "8h") : "UNSURE",
      seller_wta_2h: consent === "1" && uses === "YES" ? getPriceValue("seller", "2h") : "UNSURE",
      seller_wta_4h: consent === "1" && uses === "YES" ? getPriceValue("seller", "4h") : "UNSURE",
      seller_wta_8h: consent === "1" && uses === "YES" ? getPriceValue("seller", "8h") : "UNSURE",
      prefer_alt: consent === "1" && uses === "YES" ? document.getElementById("q-prefer-alt").value : "UNSURE",
      counterparty_pref: consent === "1" && uses === "YES" ? document.getElementById("q-cp").value : "NEITHER",
      refuse_reasons: consent === "1" && uses === "YES" ? reasons : "",
      blind_choice_4h_14cny: consent === "1" && uses === "YES" ? document.getElementById("q-blind").value : "UNSURE",
      friction_sensitivity: consent === "1" && uses === "YES" ? document.getElementById("q-friction").value : "ALREADY_NO_TRADE",
      top_condition: consent === "1" && uses === "YES" ? document.getElementById("q-top-cond").value : "ZERO_ACCOUNT_SHARE",
    };
  }

  function toCsv(row) {
    const cols = Object.keys(row);
    const escCsv = (v) => {
      const s = String(v == null ? "" : v);
      return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    return cols.join(",") + "\n" + cols.map((c) => escCsv(row[c])).join(",") + "\n";
  }

  function downloadFile(filename, content, mime) {
    const blob = new Blob([content], { type: mime });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function syncVisibility() {
    const consent = document.getElementById("q-consent").value;
    const uses = document.getElementById("q-uses").value;
    for (const id of ["btn-export-json", "btn-export-csv", "btn-preview-row"]) {
      document.getElementById(id).disabled = !consent;
    }
    document.getElementById("preview-json-box").style.display = "none";
    document.getElementById("export-status").textContent = "";
    document.getElementById("sec-screen").style.display = consent === "1" ? "block" : "none";
    document.getElementById("sec-main").style.display = consent === "1" && uses === "YES" ? "block" : "none";
    document.getElementById("msg-no-consent").style.display = consent === "0" ? "block" : "none";
  }

  function mount() {
    const root = document.getElementById("survey-root");
    root.innerHTML = `
      <div class="section-header">
        <div>
          <h1>AI 订阅套餐额度使用与假设转让匿名小调查（2–3 分钟）</h1>
          <p class="section-sub">
            本页面与交易演示完全分离、无演示报价锚定。无论你从未触限、完全不想交易或反对转让，你的回答都作为宝贵分母完整保留。
          </p>
        </div>
      </div>

      <div class="alert alert-amber">
        <strong>隐私与导出声明：</strong>不收集姓名、账号、联系方式、支付截图或设备指纹。
        点击底部导出仅将匿名 CSV/JSON 保存到你的本地电脑，<strong>绝不自动上传，导出不代表已经提交</strong>，需由你自愿发给研究者。
      </div>

      <div class="card">
        <div class="card-title"><span>0. 知情同意与匿名参与码</span></div>
        <div class="controls-grid">
          <div class="field">
            <label for="q-consent">知情同意（必选）</label>
            <select id="q-consent">
              <option value="" selected disabled>请选择是否参与</option>
              <option value="1">我同意匿名参与本次课程研究聚合统计</option>
              <option value="0">不同意（直接结束，不收集后续内容）</option>
            </select>
          </div>
          <div class="field">
            <label for="q-code">随机匿名参与码（仅用于去重）</label>
            <input id="q-code" type="text" value="${state.participant_code}" />
          </div>
        </div>
        <div class="alert alert-warn" id="msg-no-consent" style="display:none;">
          你选择了不同意参与。你可以直接关闭页面，或导出一条仅含 <code>consent=0</code> 的记录用于统计拒答率。
        </div>
      </div>

      <div class="card" id="sec-screen">
        <div class="card-title"><span>1. 套餐使用筛选</span></div>
        <div class="field" style="max-width:480px;">
          <label for="q-uses">过去 3 个月内，你是否个人付费使用过带周期用量上限的 AI 套餐？</label>
          <select id="q-uses">
            <option value="YES">是（继续填写最近 4 个完整正常周期的经历）</option>
            <option value="NO">否（跳至导出，保留作总样本筛选计数）</option>
          </select>
        </div>
      </div>

      <div id="sec-main">
        <div class="card">
          <div class="card-title"><span>2. 最近四个完整正常周期的实际经历</span></div>
          <div class="controls-grid">
            <div class="field">
              <label for="q-plan-type">最主要使用的受限套餐类型</label>
              <select id="q-plan-type">
                <option value="WEEKLY_SUB">周重置订阅（如 Pro / Max / Coding Plan）</option>
                <option value="MONTHLY_SUB">月重置订阅</option>
                <option value="ROLLING_WINDOW">数小时滚动窗口</option>
                <option value="FIXED_CREDITS">固定点数/额度包</option>
                <option value="OTHER">其他</option>
              </select>
            </div>
            <div class="field">
              <label for="q-unused">最近一次正常重置前的剩余未用比例</label>
              <select id="q-unused">
                <option value="CANNOT_SEE">界面看不到 / 没注意</option>
                <option value="0_10PCT">0% – 10%</option>
                <option value="10_30PCT">10% – 30%</option>
                <option value="30_60PCT">30% – 60%</option>
                <option value="60_100PCT">60% 以上</option>
                <option value="DECLINE">拒答</option>
              </select>
            </div>
            <div class="field">
              <label for="q-hit-cap">最近 4 个完整周期内中途触限次数</label>
              <select id="q-hit-cap">
                <option value="0">0 次（从未触限）</option>
                <option value="1">1 次</option>
                <option value="2">2 次</option>
                <option value="3_PLUS">3 次及以上</option>
                <option value="UNSURE">记不清</option>
                <option value="DECLINE">拒答</option>
              </select>
            </div>
            <div class="field">
              <label for="q-mismatch">综合经历类型</label>
              <select id="q-mismatch">
                <option value="NEITHER">余量浪费与触限均未明显遇到</option>
                <option value="SURPLUS_ONLY">只剩过明显未用余量</option>
                <option value="SHORTAGE_ONLY">只遇到过中途触限</option>
                <option value="BOTH">两端都经历过（有时剩很多、有时不够用）</option>
                <option value="UNSURE_OR_DECLINE">不确定 / 拒答</option>
              </select>
            </div>
            <div class="field">
              <label for="q-blocked">若曾触限，最主要受阻任务</label>
              <select id="q-blocked">
                <option value="NONE">未受阻 / 未触限</option>
                <option value="CODING">写代码与调试</option>
                <option value="WRITING_RESEARCH">写作 / 科研分析</option>
                <option value="EXAM_DEADLINE">临近截止期作业/项目</option>
                <option value="DAILY_CHAT">日常问答</option>
              </select>
            </div>
            <div class="field">
              <label for="q-wait">若曾触限，当时实际等待时长</label>
              <select id="q-wait">
                <option value="DID_NOT_WAIT">未等待 / 未触限</option>
                <option value="LT_2H">2 小时以内</option>
                <option value="2H_TO_8H">2 – 8 小时</option>
                <option value="8H_TO_24H">8 – 24 小时</option>
                <option value="GT_24H">超过 24 小时</option>
              </select>
            </div>
            <div class="field">
              <label for="q-alt">触限时实际采取的替代方式</label>
              <select id="q-alt">
                <option value="WAIT_RESET">等待周期重置</option>
                <option value="SWITCH_OTHER_TOOL">换其他免费或已有工具</option>
                <option value="OFFICIAL_TOPUP">官方加购 credits 或升级套餐</option>
                <option value="BORROW_FRIEND">借用熟人额度</option>
                <option value="POSTPONE_TASK">推迟任务</option>
              </select>
            </div>
            <div class="field">
              <label for="q-spend">因此产生的额外现金支出区间</label>
              <select id="q-spend">
                <option value="0_CNY">0 元</option>
                <option value="1_20_CNY">1 – 20 元</option>
                <option value="21_50_CNY">21 – 50 元</option>
                <option value="GT_50_CNY">50 元以上</option>
                <option value="DECLINE">拒答</option>
              </select>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-title">
            <span>3. 标准化假设情景（随机期限顺序：<code id="lbl-order">${state.horizon_order.join(" → ")}</code>）</span>
          </div>
          <p style="font-size:13px;color:var(--text-sec);margin-top:0;">
            纯研究假设（现实中暂无官方过户接口）：设同规则下 <strong>30% 周剩余额度</strong>可完全独立安全交割、不共享账号、交割失败全额退款、交割后未用由买方自担。
            请如实选择「不了解」「拒绝交易」或「填写具体金额（允许 0 元）」，不预设你愿意交易，非单调报价亦原样保留。
          </p>
          <div class="grid-2">
            <div>
              <h3 style="margin:0 0 8px;font-size:14px;">买方角色：最高愿付总价（元）</h3>
              ${renderPriceInputs("buyer", "买方最高愿付")}
            </div>
            <div>
              <h3 style="margin:0 0 8px;font-size:14px;">卖方角色：最低愿收净到账价（元）</h3>
              ${renderPriceInputs("seller", "卖方最低净收")}
            </div>
          </div>

          <div class="controls-grid" style="margin-top:10px;">
            <div class="field">
              <label for="q-prefer-alt">相对假设个人转让，你更倾向哪种方式？</label>
              <select id="q-prefer-alt">
                <option value="PREFER_WAIT">更愿意直接等待重置</option>
                <option value="PREFER_OFFICIAL">更愿意官方加购/升级</option>
                <option value="DEPENDS_ON_PRICE">取决于价格与紧急程度</option>
                <option value="UNSURE">不确定</option>
              </select>
            </div>
            <div class="field">
              <label for="q-cp">交易对象接受底线</label>
              <select id="q-cp">
                <option value="NEITHER">均不接受</option>
                <option value="ACQUAINTANCE_ONLY">只接受熟人/同学</option>
                <option value="STRANGERS_OK">隔离托管前提下可接受陌生人</option>
              </select>
            </div>
            <div class="field">
              <label for="q-blind">交叉核对（盲选）：4h 保证期 30% 周额度假设报价 14 元，你会？</label>
              <select id="q-blind">
                <option value="NO_TRADE">不交易</option>
                <option value="BUY_AT_14">假设按 14 元买入</option>
                <option value="SELL_AT_14">假设按 14 元卖出</option>
                <option value="UNSURE">不确定</option>
              </select>
            </div>
            <div class="field">
              <label for="q-friction">若收 3%–5% 手续费或最长等待 10 分钟交割</label>
              <select id="q-friction">
                <option value="ALREADY_NO_TRADE">本来就不交易</option>
                <option value="WOULD_QUIT">会直接放弃交易</option>
                <option value="NEED_BETTER_PRICE">需要更划算的价格才考虑</option>
                <option value="NO_CHANGE">不影响决定</option>
              </select>
            </div>
            <div class="field">
              <label for="q-top-cond">最看重的前置保障条件</label>
              <select id="q-top-cond">
                <option value="ZERO_ACCOUNT_SHARE">绝对不共享账号密码与数据</option>
                <option value="AUTO_TIMEOUT_REFUND">超时或短缺自动全额退款</option>
                <option value="OFFICIAL_ENDORSEMENT">厂商官方正式许可</option>
                <option value="INSTANT_DELIVERY">秒级交割</option>
              </select>
            </div>
          </div>

          <div style="margin-top:8px;font-size:13px;">
            <div style="font-weight:600;margin-bottom:4px;">若在任一情景拒绝交易，主要原因是？（可多选）</div>
            <div class="btn-group">
              <label><input type="checkbox" name="refuse_reason" value="PRIVACY_ACCOUNT" /> 担心账号与隐私</label>
              <label><input type="checkbox" name="refuse_reason" value="TOS_COMPLIANCE" /> 担心违反厂商条款</label>
              <label><input type="checkbox" name="refuse_reason" value="WAIT_IS_FINE" /> 等重置就行</label>
              <label><input type="checkbox" name="refuse_reason" value="DELIVERY_HASSLE" /> 嫌交割麻烦</label>
              <label><input type="checkbox" name="refuse_reason" value="LOW_VALUE" /> 金额太小不值得</label>
              <label><input type="checkbox" name="refuse_reason" value="NO_NEED" /> 无此需求</label>
            </div>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-title"><span>4. 自愿本地导出匿名答卷（绝不自动上传）</span></div>
        <div class="btn-group">
          <button type="button" class="btn btn-primary" id="btn-export-csv">导出匿名 CSV（本地下载）</button>
          <button type="button" class="btn" id="btn-export-json">导出匿名 JSON（本地下载）</button>
          <button type="button" class="btn" id="btn-preview-row">预览将导出的匿名字段</button>
        </div>
        <div id="export-status" style="margin-top:8px;font-size:13px;"></div>
        <pre class="code-box" id="preview-json-box" style="display:none;"></pre>
      </div>
    `;

    document.getElementById("q-consent").addEventListener("change", syncVisibility);
    document.getElementById("q-uses").addEventListener("change", syncVisibility);
    document.querySelectorAll("[data-price-mode]").forEach((sel) => {
      sel.addEventListener("change", () => {
        const key = sel.dataset.priceMode;
        const inp = document.getElementById(`${key}_amt`);
        const on = sel.value === "AMOUNT";
        inp.disabled = !on;
        if (!on) inp.value = "";
      });
    });

    document.getElementById("btn-preview-row").addEventListener("click", () => {
      const box = document.getElementById("preview-json-box");
      box.style.display = "block";
      box.textContent = JSON.stringify(collectRow(), null, 2);
    });
    document.getElementById("btn-export-csv").addEventListener("click", () => {
      const row = collectRow();
      downloadFile(`tokenx_v05_survey_${row.participant_code}.csv`, toCsv(row), "text/csv;charset=utf-8");
      document.getElementById("export-status").innerHTML =
        `<div class="alert alert-ok">已下载匿名 CSV（参与码 <code>${row.participant_code}</code>）。提示：文件仅保存在本地，<strong>并未自动上传</strong>；如需提交给研究者，请自行发送该文件。</div>`;
    });
    document.getElementById("btn-export-json").addEventListener("click", () => {
      const row = collectRow();
      downloadFile(`tokenx_v05_survey_${row.participant_code}.json`, JSON.stringify({ responses: [row] }, null, 2), "application/json;charset=utf-8");
      document.getElementById("export-status").innerHTML =
        `<div class="alert alert-ok">已下载匿名 JSON（参与码 <code>${row.participant_code}</code>）。提示：文件仅保存在本地，<strong>并未自动上传</strong>。</div>`;
    });

    syncVisibility();
  }

  mount();
  if (window !== window.parent && window.location.href === "about:srcdoc") {
    document.querySelector(".nav-link").hidden = true;
  }
})();
