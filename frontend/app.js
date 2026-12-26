(() => {
  const PLACEHOLDER_ICON = "/static/icons/default_placeholder.svg";
  const SOURCE_LABELS = {
    official: "官方材質包",
    skull: "3D 頭顱",
    vanilla: "原版材質",
    placeholder: "預設圖示",
  };

  let chatHistory = [];
  let isSending = false;
  let isShutDown = false;
  let lastUpdatedMs = null;
  let statusPollTimer = null;
  let clockTickTimer = null;
  let fastPollTimer = null;
  let isPollingStatus = false;

  const els = {
    modelName: document.getElementById("model-name"),
    statusDot: document.getElementById("status-dot"),
    cacheStateText: document.getElementById("cache-state-text"),
    bzCount: document.getElementById("bz-count"),
    ahCount: document.getElementById("ah-count"),
    lastUpdatedText: document.getElementById("last-updated-text"),
    shutdownBtn: document.getElementById("shutdown-btn"),
    chatFeed: document.getElementById("chat-feed"),
    chatForm: document.getElementById("chat-form"),
    chatInput: document.getElementById("chat-input"),
    sendBtn: document.getElementById("send-btn"),
    clearBtn: document.getElementById("clear-btn"),
    cardsContainer: document.getElementById("cards-container"),
    cardCount: document.getElementById("card-count"),
  };

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtNum(val, decimals = 2) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
    const n = Number(val);
    return n.toLocaleString("en-US", {
      minimumFractionDigits: Number.isInteger(n) ? 0 : Math.min(decimals, 2),
      maximumFractionDigits: decimals,
    });
  }

  function fmtSignedCoins(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
    const n = Number(val);
    const sign = n > 0 ? "+" : "";
    return `${sign}${fmtNum(n, 2)}`;
  }

  // Safe lightweight Markdown renderer (HTML-escapes first to prevent XSS)
  function renderInline(escaped) {
    return escaped
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  }

  function renderMarkdown(mdText) {
    const lines = String(mdText ?? "").replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();

      if (!trimmed) {
        i++;
        continue;
      }

      // Table block
      if (trimmed.startsWith("|") && i + 1 < lines.length && lines[i + 1].trim().includes("---")) {
        const tableLines = [];
        while (i < lines.length && lines[i].trim().startsWith("|")) {
          tableLines.push(lines[i].trim());
          i++;
        }
        if (tableLines.length >= 2) {
          const parseRow = (rowStr) =>
            rowStr
              .replace(/^\|/, "")
              .replace(/\|$/, "")
              .split("|")
              .map((c) => renderInline(escapeHtml(c.trim())));
          const headers = parseRow(tableLines[0]);
          const bodyRows = tableLines.slice(2).map(parseRow);
          let html = '<div class="table-wrap"><table><thead><tr>';
          headers.forEach((h) => (html += `<th>${h}</th>`));
          html += "</tr></thead><tbody>";
          bodyRows.forEach((r) => {
            html += "<tr>";
            r.forEach((c) => (html += `<td>${c}</td>`));
            html += "</tr>";
          });
          html += "</tbody></table></div>";
          out.push(html);
          continue;
        }
      }

      // Headings
      const hMatch = trimmed.match(/^(#{1,4})\s+(.*)$/);
      if (hMatch) {
        const level = hMatch[1].length <= 2 ? "h3" : "h4";
        out.push(`<${level}>${renderInline(escapeHtml(hMatch[2]))}</${level}>`);
        i++;
        continue;
      }

      // Blockquote
      if (trimmed.startsWith(">")) {
        const qLines = [];
        while (i < lines.length && lines[i].trim().startsWith(">")) {
          qLines.push(renderInline(escapeHtml(lines[i].trim().replace(/^>\s?/, ""))));
          i++;
        }
        out.push(`<blockquote>${qLines.join("<br />")}</blockquote>`);
        continue;
      }

      // Unordered list
      if (/^[-*•]\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
          items.push(
            `<li>${renderInline(escapeHtml(lines[i].trim().replace(/^[-*•]\s+/, "")))}</li>`
          );
          i++;
        }
        out.push(`<ul>${items.join("")}</ul>`);
        continue;
      }

      // Ordered list
      if (/^\d+\.\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
          items.push(
            `<li>${renderInline(escapeHtml(lines[i].trim().replace(/^\d+\.\s+/, "")))}</li>`
          );
          i++;
        }
        out.push(`<ol>${items.join("")}</ol>`);
        continue;
      }

      // Paragraph
      const pLines = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !lines[i].trim().startsWith("|") &&
        !lines[i].trim().startsWith("#") &&
        !lines[i].trim().startsWith(">") &&
        !/^[-*•]\s+/.test(lines[i].trim()) &&
        !/^\d+\.\s+/.test(lines[i].trim())
      ) {
        pLines.push(renderInline(escapeHtml(lines[i].trim())));
        i++;
      }
      out.push(`<p>${pLines.join("<br />")}</p>`);
    }

    return out.join("");
  }

  function updateStatusUI(st) {
    if (!st) return;
    els.modelName.textContent = `Groq / ${st.model_display || "unknown"}`;
    els.bzCount.textContent = fmtNum(st.bazaar_items || 0, 0);
    els.ahCount.textContent = fmtNum(st.ah_valid_bin_items || 0, 0);

    if (st.status === "ready") {
      els.statusDot.className = "status-dot ready";
      els.cacheStateText.textContent = st.is_refreshing ? "快取就緒（背景更新中）" : "快取就緒";
    } else {
      els.statusDot.className = "status-dot warming";
      els.cacheStateText.textContent = "快取暖機中…";
    }

    const latestIso = st.bazaar_last_updated || st.ah_last_updated;
    if (latestIso) {
      const parsed = Date.parse(latestIso);
      if (!Number.isNaN(parsed)) lastUpdatedMs = parsed;
    }
    tickUpdatedClock();
  }

  function clearFastPollTimer() {
    if (fastPollTimer !== null) {
      clearTimeout(fastPollTimer);
      fastPollTimer = null;
    }
  }

  function tickUpdatedClock() {
    if (isShutDown) return;
    if (!lastUpdatedMs) {
      els.lastUpdatedText.textContent = "等待首次更新";
      return;
    }
    const sec = Math.max(0, Math.floor((Date.now() - lastUpdatedMs) / 1000));
    if (sec >= 60) {
      els.lastUpdatedText.textContent = "資料同步中...";
    } else {
      els.lastUpdatedText.textContent = `上次更新於 ${sec} 秒前`;
    }

    if (sec >= 59) {
      if (!isPollingStatus && fastPollTimer === null) {
        fastPollTimer = setTimeout(() => {
          fastPollTimer = null;
          if (!isShutDown) pollStatus();
        }, 1500);
      }
    } else {
      clearFastPollTimer();
    }
  }

  async function pollStatus() {
    if (isShutDown || isPollingStatus) return;
    isPollingStatus = true;
    try {
      const resp = await fetch("/api/status");
      if (!resp.ok || isShutDown) return;
      const st = await resp.json();
      updateStatusUI(st);
    } catch (_err) {
      // Keep UI responsive on transient polling failures
    } finally {
      isPollingStatus = false;
    }
  }

  function setBusy(busy) {
    isSending = busy;
    els.sendBtn.disabled = busy;
    els.sendBtn.textContent = busy ? "分析中…" : "送出";
    document.querySelectorAll(".quick-btn").forEach((b) => (b.disabled = busy));
  }

  function buildIconWrap(iconObj, altText) {
    const srcType = (iconObj && iconObj.source_type) || "placeholder";
    const primary = (iconObj && iconObj.url) || PLACEHOLDER_ICON;
    const fb1 = (iconObj && iconObj.fallback_url) || PLACEHOLDER_ICON;
    const fb2 = (iconObj && iconObj.fallback_url_2) || (iconObj && iconObj.placeholder_url) || PLACEHOLDER_ICON;
    const fb3 = (iconObj && iconObj.placeholder_url) || PLACEHOLDER_ICON;
    const pixClass = srcType === "official" || srcType === "vanilla" ? "icon-pixelated" : "";
    const hasGlint = Boolean(iconObj && iconObj.glint === true && srcType !== "skull" && srcType !== "placeholder");

    const wrap = document.createElement("div");
    wrap.className = hasGlint ? "icon-wrap has-glint" : "icon-wrap";
    if (hasGlint) {
      // Same-origin URL guarantees CSS mask-image works without CORS errors.
      wrap.style.setProperty("--icon-url", `url("${primary}")`);
    }

    const img = document.createElement("img");
    img.src = primary;
    img.alt = altText || "Item icon";
    if (pixClass) img.className = pixClass;
    let step = 0;
    img.addEventListener("error", () => {
      step += 1;
      // Remove glint mask whenever falling back off the primary same-origin icon
      wrap.classList.remove("has-glint");
      if (step === 1 && fb1 && fb1 !== img.src) {
        img.src = fb1;
      } else if (step === 2 && fb2 && fb2 !== img.src) {
        img.src = fb2;
      } else if (step <= 3 && fb3 && fb3 !== img.src) {
        img.src = fb3;
      } else {
        img.src = PLACEHOLDER_ICON;
      }
    });
    wrap.appendChild(img);
    return wrap;
  }

  function renderFeaturedCards(items) {
    els.cardsContainer.innerHTML = "";
    const list = Array.isArray(items) ? items : [];
    els.cardCount.textContent = `${list.length} 項`;

    if (list.length === 0) {
      els.cardsContainer.innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">▣</div>
          <p>本次查詢無對應的單一官方物品卡片（例如查無物品或為共用 ID 類別）。</p>
        </div>
      `;
      return;
    }

    list.forEach((item) => {
      const card = document.createElement("article");
      card.className = "item-card card-fresh";

      const iconObj = item.icon || { source_type: "placeholder", url: PLACEHOLDER_ICON };
      const srcType = iconObj.source_type || "placeholder";
      const srcLabel = SOURCE_LABELS[srcType] || srcType;
      const m = item.metrics || {};

      // Top header
      const top = document.createElement("div");
      top.className = "card-top";
      const frame = document.createElement("div");
      frame.className = "icon-frame";
      frame.appendChild(buildIconWrap(iconObj, item.clean_name || item.item_id));
      top.appendChild(frame);

      const titleGroup = document.createElement("div");
      titleGroup.className = "card-title-group";
      const glintTagHtml =
        iconObj.glint === true && srcType !== "skull"
          ? `<span class="glint-tag">✦ 附魔流光</span>`
          : "";
      const marketBadgeHtml =
        item.card_type === "crafting_profit"
          ? `<span class="market-badge">${escapeHtml(m.sell_market || "")} · ${escapeHtml((m.recipe_type || "").toUpperCase())}</span>`
          : item.card_type === "minion_profit"
          ? `<span class="market-badge">${escapeHtml(m.winning_channel || "")}</span>`
          : item.card_type === "price"
          ? `<span class="market-badge">LIVE PRICE</span>`
          : "";

      titleGroup.innerHTML = `
        <div class="card-title">${escapeHtml(item.clean_name || item.item_id)}</div>
        <div class="card-id">${escapeHtml(item.item_id)}</div>
        <div class="badge-row">
          <span class="src-badge src-${escapeHtml(srcType)}">${escapeHtml(srcLabel)}</span>
          ${glintTagHtml}
          ${marketBadgeHtml}
        </div>
      `;
      top.appendChild(titleGroup);
      card.appendChild(top);

      // Metrics body by card type
      const body = document.createElement("div");
      if (item.card_type === "crafting_profit") {
        const profitClass = Number(m.net_profit) >= 0 ? "pos" : "neg";
        body.className = "metric-grid";
        body.innerHTML = `
          <div class="metric-box">
            <div class="metric-label">總製作成本</div>
            <div class="metric-value neutral">${fmtNum(m.cost_per_unit)}</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">預期毛售價</div>
            <div class="metric-value neutral">${fmtNum(m.sell_price_gross)}</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">手續費 / 稅金</div>
            <div class="metric-value neutral">${fmtNum(m.fee_amount)}</div>
          </div>
          <div class="metric-box">
            <div class="metric-label">投資報酬率 (ROI)</div>
            <div class="metric-value ${profitClass}">${fmtNum(m.roi_pct)}%</div>
          </div>
          <div class="metric-box full">
            <div class="metric-label">預期淨利潤</div>
            <div class="metric-value ${profitClass}" style="font-size:18px;">${fmtSignedCoins(m.net_profit)} coins</div>
          </div>
        `;
      } else if (item.card_type === "minion_profit") {
        const planA = Number(m.bazaar_net_daily || 0);
        const planB = Number(m.npc_net_daily || 0);
        const maxVal = Math.max(Math.abs(planA), Math.abs(planB), 1);
        const pctA = Math.max(2, Math.round((Math.max(0, planA) / maxVal) * 100));
        const pctB = Math.max(2, Math.round((Math.max(0, planB) / maxVal) * 100));
        const upgradesTxt = Array.isArray(m.upgrades) ? m.upgrades.join(" + ") : "-";
        const hrPct = Math.round(Number(m.hopper_rate || 0.7) * 100);
        const paybackTxt =
          m.payback_days !== null && m.payback_days !== undefined ? `${fmtNum(m.payback_days, 1)} 天` : "無法回本";

        const modsHtml = Array.isArray(m.active_modifiers) && m.active_modifiers.length > 0
          ? `<div class="mod-badges">${m.active_modifiers
              .map(
                (mod) =>
                  `<span class="mod-badge">${escapeHtml(mod.name)} +${fmtNum(mod.speed_bonus_pct, 1)}%</span>`
              )
              .join("")}</div>`
          : "";

        const fwBudgetNote =
          m.free_will_budget_exceeded && m.free_will_min_budget
            ? `<br />含 Free Will 最低門檻：約 <strong>${fmtNum(m.free_will_min_budget, 0)}</strong> Coins（超出本次預算，上方配置未計入）。`
            : "";
        const riskHtml = m.free_will_risk
          ? `<div class="risk-box">⚠ <strong>Free Will 風險提醒</strong>：留存成功率 <strong>${escapeHtml(m.free_will_risk.loyalty_chance_pct)}%</strong>，失敗機率 <strong>${escapeHtml(m.free_will_risk.leave_risk_pct)}%</strong>（失敗將永久離開並寄 Postcard 給 Jerry）。${fwBudgetNote}</div>`
          : "";

        let budgetHtml = "";
        if (m.budget_analysis) {
          const ba = m.budget_analysis;
          const util = Math.min(100, Math.max(0, Number(ba.budget_utilization_pct || 0)));
          const hintHtml = ba.next_upgrade_hint
            ? `下一階升級：再加 <strong>${fmtNum(ba.next_upgrade_hint.extra_budget_needed, 0)}</strong> 可換 ${escapeHtml(ba.next_upgrade_hint.target_fuel)} + ${escapeHtml((ba.next_upgrade_hint.target_upgrades || []).join(" / "))}（日增 +${fmtNum(ba.next_upgrade_hint.daily_gain, 0)}）`
            : "已達目前最佳收益配置";
          budgetHtml = `
            <div class="budget-box">
              <div>預算上限 <strong>${fmtNum(ba.max_budget, 0)}</strong>｜已用 <strong>${fmtNum(ba.budget_used, 0)}</strong>（${fmtNum(util, 1)}%）｜剩餘 <strong>${fmtNum(ba.budget_remaining, 0)}</strong></div>
              <div class="budget-track"><div class="budget-fill" style="width:${util}%"></div></div>
              <div style="color:var(--muted);font-size:11.8px;">${hintHtml}</div>
            </div>
          `;
        }

        const sharedHtml =
          Array.isArray(m.island_shared_costs) && m.island_shared_costs.length > 0
            ? `<div class="shared-box">全島共享設備參考價（不計入單隻成本）：${m.island_shared_costs
                .map((sc) => `<strong>${escapeHtml(sc.item_id)}</strong> ${fmtNum(sc.unit_price, 0)}`)
                .join("、")}</div>`
            : "";

        body.innerHTML = `
          <div class="setup-line">
            燃料：<strong>${escapeHtml(m.fuel || "-")}</strong>（每日燃料成本 ${fmtNum(m.daily_fuel_cost)}）<br />
            升級：<strong>${escapeHtml(upgradesTxt)}</strong>${m.total_speed_bonus_pct !== undefined ? `（總加速 +${fmtNum(m.total_speed_bonus_pct, 1)}%）` : ""}
          </div>
          ${modsHtml}
          ${riskHtml}
          <div class="bar-group" style="margin-top:8px;">
            <div class="bar-row">
              <div class="bar-label-line">
                <span>方案 A：混合最佳通路</span>
                <strong class="${planA >= 0 ? "pos" : "neg"}">${fmtNum(planA)} / 日</strong>
              </div>
              <div class="bar-track"><div class="bar-fill plan-a" style="width:${pctA}%"></div></div>
            </div>
            <div class="bar-row">
              <div class="bar-label-line">
                <span>方案 B：全自動 NPC (${hrPct}%)</span>
                <strong>${fmtNum(planB)} / 日</strong>
              </div>
              <div class="bar-track"><div class="bar-fill plan-b" style="width:${pctB}%"></div></div>
            </div>
          </div>
          <div class="metric-grid" style="margin-top:8px;">
            <div class="metric-box">
              <div class="metric-label">最佳每日淨利</div>
              <div class="metric-value pos">${fmtNum(m.best_net_daily)}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">最佳每小時淨利</div>
              <div class="metric-value neutral">${fmtNum(m.best_net_hourly)}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">單隻建置成本</div>
              <div class="metric-value neutral">${fmtNum(m.setup_cost, 0)}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">預計回本天數</div>
              <div class="metric-value neutral">${paybackTxt}</div>
            </div>
          </div>
          ${budgetHtml}
          ${sharedHtml}
        `;
      } else if (item.card_type === "price") {
        body.className = "metric-grid";
        let cells = "";
        if (m.bazaar_insta_buy !== undefined) {
          cells += `
            <div class="metric-box">
              <div class="metric-label">BZ 瞬買 (Insta-Buy)</div>
              <div class="metric-value neutral">${fmtNum(m.bazaar_insta_buy, 4)}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">BZ 瞬賣 (Insta-Sell)</div>
              <div class="metric-value neutral">${fmtNum(m.bazaar_insta_sell, 4)}</div>
            </div>
            <div class="metric-box full">
              <div class="metric-label">買賣價差 (Spread %)</div>
              <div class="metric-value pos">${fmtNum(m.bazaar_spread_pct, 2)}%</div>
            </div>
          `;
        }
        if (m.ah_lowest_bin !== undefined) {
          cells += `
            <div class="metric-box">
              <div class="metric-label">AH Lowest BIN</div>
              <div class="metric-value neutral">${fmtNum(m.ah_lowest_bin)}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">在售件數</div>
              <div class="metric-value neutral">${fmtNum(m.ah_listing_count, 0)}</div>
            </div>
          `;
        }
        body.innerHTML = cells;
      }

      if (body.innerHTML) card.appendChild(body);
      els.cardsContainer.appendChild(card);
    });

    // Smoothly focus back to the top where the latest turn's cards appear
    if (typeof els.cardsContainer.scrollTo === "function") {
      els.cardsContainer.scrollTo({ top: 0, behavior: "smooth" });
    } else {
      els.cardsContainer.scrollTop = 0;
    }
  }

  function buildTraceAccordion(traces) {
    if (!Array.isArray(traces) || traces.length === 0) return null;
    const details = document.createElement("details");
    details.className = "trace-panel";

    const summary = document.createElement("summary");
    const totalMs = traces.reduce((acc, t) => acc + Number(t.duration_ms || 0), 0);
    summary.innerHTML = `
      <span>▸ AI Tool-Use 執行紀錄（共 ${traces.length} 次呼叫 · 驗證零幻覺）</span>
      <span class="mini-badge time">${fmtNum(totalMs, 2)} ms</span>
    `;
    details.appendChild(summary);

    const list = document.createElement("div");
    list.className = "trace-list";

    traces.forEach((t) => {
      const item = document.createElement("div");
      item.className = "trace-item";
      let okClass = "fail";
      let okText = "NOT FOUND / ERR";
      if (t.success) {
        okClass = "ok";
        okText = "OK";
      } else if (t.result_summary && t.result_summary.budget_exceeded === true) {
        okClass = "warn";
        okText = "BUDGET EXCEEDED";
      }
      item.innerHTML = `
        <div class="trace-head">
          <span class="trace-name">[Turn ${escapeHtml(t.turn)}] ${escapeHtml(t.tool_name)}()</span>
          <span class="trace-badges">
            <span class="mini-badge ${okClass}">${okText}</span>
            <span class="mini-badge time">${fmtNum(t.duration_ms, 2)} ms</span>
          </span>
        </div>
        <div class="trace-sublabel">參數 (Arguments)：</div>
        <pre class="trace-pre">${escapeHtml(JSON.stringify(t.arguments || {}, null, 2))}</pre>
        <div class="trace-sublabel">Python 工具回傳摘要 (Result Summary)：</div>
        <pre class="trace-pre">${escapeHtml(JSON.stringify(t.result_summary || {}, null, 2))}</pre>
      `;
      list.appendChild(item);
    });

    details.appendChild(list);
    return details;
  }

  function appendMessage(role, content, metaLabel, traces = null) {
    const msgEl = document.createElement("div");
    msgEl.className = `msg ${role}`;
    const meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.textContent = metaLabel;
    msgEl.appendChild(meta);

    const body = document.createElement("div");
    body.className = "msg-body";
    if (role === "user") {
      body.textContent = content;
    } else {
      body.innerHTML = renderMarkdown(content);
    }
    msgEl.appendChild(body);

    const accordion = role === "assistant" ? buildTraceAccordion(traces) : null;
    if (accordion) msgEl.appendChild(accordion);

    els.chatFeed.appendChild(msgEl);
    els.chatFeed.scrollTop = els.chatFeed.scrollHeight;
    return msgEl;
  }

  function appendLoading() {
    const msgEl = document.createElement("div");
    msgEl.className = "msg assistant";
    msgEl.innerHTML = `
      <div class="msg-meta">AI 顧問 · 運算中</div>
      <div class="loading-bubble">
        <span class="spinner"></span>
        <span>正在辨識意圖、呼叫 Python 工具查詢即時 Hypixel API 快取…</span>
      </div>
    `;
    els.chatFeed.appendChild(msgEl);
    els.chatFeed.scrollTop = els.chatFeed.scrollHeight;
    return msgEl;
  }

  async function sendMessage(rawText) {
    const text = String(rawText ?? "").trim();
    if (!text || isSending || isShutDown) return;

    setBusy(true);
    els.chatInput.value = "";
    appendMessage("user", text, "玩家提問");
    const loadingEl = appendLoading();

    try {
      const resp = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: text,
          history: chatHistory.slice(-8),
        }),
      });
      const data = await resp.json();
      loadingEl.remove();

      if (data.cache_status) updateStatusUI(data.cache_status);

      const replyText = data.reply || data.detail || "未收到有效回覆。";
      const modelShort = (data.model || "").split(":").pop() || "AI";
      const traceCount = Array.isArray(data.tool_traces) ? data.tool_traces.length : 0;
      const meta = `AI 顧問（${modelShort}）· 呼叫 ${traceCount} 個工具`;

      appendMessage("assistant", replyText, meta, data.tool_traces || []);
      renderFeaturedCards(data.featured_items || []);

      if (!data.warming_up && !data.error) {
        chatHistory.push({ role: "user", content: text });
        chatHistory.push({ role: "assistant", content: replyText });
      }
    } catch (err) {
      loadingEl.remove();
      appendMessage("assistant", `連線後端伺服器失敗：${err.message}`, "系統訊息");
    } finally {
      setBusy(false);
      els.chatInput.focus();
    }
  }

  // Event listeners
  els.chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage(els.chatInput.value);
  });

  els.chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage(els.chatInput.value);
    }
  });

  els.clearBtn.addEventListener("click", () => {
    if (isSending || isShutDown) return;
    chatHistory = [];
    els.chatFeed.innerHTML = `
      <div class="msg assistant">
        <div class="msg-meta">AI 顧問 · 對話已重置</div>
        <div class="msg-body"><p>已清除對話紀錄，請輸入新問題或點選上方推薦提問按鈕。</p></div>
      </div>
    `;
    renderFeaturedCards([]);
    els.cardCount.textContent = "0 項";
    els.cardsContainer.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">▣</div>
        <p>查詢後將自動在此顯示官方材質圖示、3D 頭顱、套利損益與 Minion 通路收益對比卡片。</p>
      </div>
    `;
  });

  document.querySelectorAll(".quick-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const prompt = btn.getAttribute("data-prompt");
      if (prompt) sendMessage(prompt);
    });
  });

  function applyShutdownUI() {
    isShutDown = true;
    clearFastPollTimer();
    if (statusPollTimer !== null) {
      clearInterval(statusPollTimer);
      statusPollTimer = null;
    }
    if (clockTickTimer !== null) {
      clearInterval(clockTickTimer);
      clockTickTimer = null;
    }
    els.chatInput.disabled = true;
    els.sendBtn.disabled = true;
    els.clearBtn.disabled = true;
    els.shutdownBtn.disabled = true;
    els.shutdownBtn.textContent = "已關閉";
    document.querySelectorAll(".quick-btn").forEach((b) => (b.disabled = true));
    els.statusDot.className = "status-dot stopped";
    els.cacheStateText.textContent = "伺服器已關閉";
    els.lastUpdatedText.textContent = "已離線";

    const msgEl = document.createElement("div");
    msgEl.className = "msg system-shutdown";
    msgEl.innerHTML = `
      <div class="msg-meta">系統狀態 · 離線</div>
      <div class="msg-body"><p><strong>伺服器已安全關閉</strong>，您可以直接關閉此瀏覽器分頁。若需再次使用，請重新雙擊 <code>start_app.bat</code>。</p></div>
    `;
    els.chatFeed.appendChild(msgEl);
    els.chatFeed.scrollTop = els.chatFeed.scrollHeight;

    try {
      window.close();
    } catch (_e) {
      // Browser may block closing tabs not opened via script; UI notice stays visible.
    }
  }

  els.shutdownBtn.addEventListener("click", async () => {
    if (isShutDown) return;
    const confirmed = window.confirm(
      "確定要關閉本機伺服器嗎？關閉後需重新執行 start_app.bat 才能再次啟動。"
    );
    if (!confirmed) return;

    els.shutdownBtn.disabled = true;
    els.shutdownBtn.textContent = "關閉中…";
    try {
      const resp = await fetch("/api/shutdown", { method: "POST" });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      applyShutdownUI();
    } catch (err) {
      els.shutdownBtn.disabled = false;
      els.shutdownBtn.textContent = "關閉伺服器";
      appendMessage("assistant", `關閉伺服器失敗：${err.message}`, "系統訊息");
    }
  });

  // Start status polling & live clock
  pollStatus();
  statusPollTimer = setInterval(pollStatus, 10000);
  clockTickTimer = setInterval(tickUpdatedClock, 1000);
})();
