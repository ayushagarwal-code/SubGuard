"use strict";

/* SubGuard v1.0.0 — Zero inline styles, no raw HTML injection, CSRF-protected offline UI. */

(function () {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const state = {
    report: null,
    activeTab: "overview",
    overviewMonth: "",
    searchTimer: null,
    toastTimer: null,
  };

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function svgEl(tag, attrs) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        node.setAttribute(k, String(attrs[k]));
      });
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function showToast(message, kind) {
    const toast = document.getElementById("toast");
    toast.textContent = message;
    toast.classList.remove("is-hidden", "is-ok", "is-error");
    toast.classList.add(kind === "error" ? "is-error" : "is-ok");
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(function () {
      toast.classList.add("is-hidden");
    }, 3600);
  }

  async function apiFetch(url, options) {
    const opts = Object.assign({ credentials: "same-origin" }, options || {});
    const headers = new Headers(opts.headers || {});
    const method = (opts.method || "GET").toUpperCase();
    if (method !== "GET" && method !== "HEAD") {
      headers.set("X-CSRF-Token", getCsrfToken());
    }
    opts.headers = headers;
    const response = await fetch(url, opts);
    let data = {};
    try {
      data = await response.json();
    } catch (_err) {
      data = { ok: false, error: "Unexpected server response." };
    }
    if (!response.ok || data.ok === false) {
      throw new Error(data.error || "Request failed (" + response.status + ")");
    }
    return data;
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".tab-btn").forEach(function (btn) {
      const active = btn.getAttribute("data-tab") === tabName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach(function (panel) {
      const active = panel.id === "panel-" + tabName;
      panel.classList.toggle("is-hidden", !active);
    });
    if (tabName === "transactions") {
      loadTransactions();
    }
  }

  function formatCompactAxisLabel(minorInt, symbol) {
    const absMinor = minorInt < 0 ? -minorInt : minorInt;
    const whole = Math.floor(absMinor / 100);
    if (whole >= 100000) {
      return symbol + Math.round(whole / 1000) + "k";
    }
    if (whole >= 1000) {
      return symbol + (Math.round(whole / 100) / 10) + "k";
    }
    return symbol + whole;
  }

  function populateMonthSelects(months) {
    const overviewSel = document.getElementById("overview-month-filter");
    const txnSel = document.getElementById("txn-month");
    const prevOverview = state.overviewMonth;
    const prevTxn = txnSel.value;

    [
      { node: overviewSel, prev: prevOverview },
      { node: txnSel, prev: prevTxn },
    ].forEach(function (pair) {
      clearNode(pair.node);
      const allOpt = el("option", "", "All Months");
      allOpt.value = "";
      pair.node.appendChild(allOpt);
      months.forEach(function (m) {
        const opt = el("option", "", m);
        opt.value = m;
        if (m === pair.prev) opt.selected = true;
        pair.node.appendChild(opt);
      });
    });
  }

  function updateExportLinks() {
    const csvLink = document.getElementById("link-export-csv");
    const jsonLink = document.getElementById("link-export-json");
    const monthParam = state.overviewMonth ? "?month=" + encodeURIComponent(state.overviewMonth) : "";
    csvLink.setAttribute("href", "/api/export/csv" + monthParam);
    jsonLink.setAttribute("href", "/api/export/json" + monthParam);
  }

  function renderCashflowSvg(series, symbol) {
    const svg = document.getElementById("cashflow-chart");
    clearNode(svg);

    const W = 620;
    const H = 260;
    const padL = 58;
    const padR = 16;
    const padT = 20;
    const padB = 42;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    if (!series || series.length === 0) {
      const txt = svgEl("text", {
        x: W / 2,
        y: H / 2,
        "text-anchor": "middle",
        class: "svg-empty-text",
      });
      txt.textContent = "Import a statement to visualize monthly income & spend";
      svg.appendChild(txt);
      return;
    }

    let maxMinor = 100;
    series.forEach(function (m) {
      if (m.income_minor > maxMinor) maxMinor = m.income_minor;
      if (m.spend_minor > maxMinor) maxMinor = m.spend_minor;
    });
    const rawMax = Math.ceil((maxMinor * 112) / 100);
    const ticks = 4;
    const rawStep = rawMax / ticks;
    const mag = Math.pow(10, Math.floor(Math.log10(Math.max(100, rawStep))));
    const norm = rawStep / mag;
    const niceMult = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
    const niceStep = Math.ceil(niceMult * mag);
    const chartMax = niceStep * ticks;
    for (let i = 0; i <= ticks; i++) {
      const y = padT + plotH - (plotH * i) / ticks;
      svg.appendChild(svgEl("line", { x1: padL, y1: y, x2: W - padR, y2: y, class: "svg-grid" }));
      const tickVal = niceStep * i;
      const label = svgEl("text", {
        x: padL - 8,
        y: y + 4,
        "text-anchor": "end",
        class: "svg-axis-label",
      });
      label.textContent = formatCompactAxisLabel(tickVal, symbol);
      svg.appendChild(label);
    }

    const groupW = plotW / series.length;
    const barW = Math.min(34, Math.max(10, Math.floor((groupW - 18) / 2)));

    series.forEach(function (pt, idx) {
      const centerX = padL + groupW * idx + groupW / 2;
      const incH = Math.max(pt.income_minor > 0 ? 2 : 0, Math.round((pt.income_minor * plotH) / chartMax));
      const spdH = Math.max(pt.spend_minor > 0 ? 2 : 0, Math.round((pt.spend_minor * plotH) / chartMax));

      const incRect = svgEl("rect", {
        x: centerX - barW - 2,
        y: padT + plotH - incH,
        width: barW,
        height: incH,
        rx: 4,
        class: "svg-bar-income",
      });
      const incTitle = svgEl("title");
      incTitle.textContent = pt.month + " Income: " + pt.income_fmt;
      incRect.appendChild(incTitle);
      svg.appendChild(incRect);

      const spdRect = svgEl("rect", {
        x: centerX + 2,
        y: padT + plotH - spdH,
        width: barW,
        height: spdH,
        rx: 4,
        class: "svg-bar-spend",
      });
      const spdTitle = svgEl("title");
      spdTitle.textContent = pt.month + " Spend: " + pt.spend_fmt;
      spdRect.appendChild(spdTitle);
      svg.appendChild(spdRect);

      const mLabel = svgEl("text", {
        x: centerX,
        y: H - 16,
        "text-anchor": "middle",
        class: "svg-axis-label",
      });
      mLabel.textContent = pt.month;
      svg.appendChild(mLabel);
    });
  }

  function renderCategoryBreakdown(summary) {
    const list = document.getElementById("category-list");
    const sumNote = document.getElementById("category-sum-note");
    clearNode(list);
    sumNote.textContent = "Shares sum to " + summary.category_share_sum_pct + "%";

    if (!summary.categories || summary.categories.length === 0) {
      list.appendChild(el("p", "muted-copy", "No debit transactions in this period."));
      return;
    }

    summary.categories.forEach(function (cat) {
      const row = el("div", "progress-row");
      const meta = el("div", "progress-meta");
      const title = el("span", "progress-title", cat.category);

      if (cat.budget_status === "over") {
        title.appendChild(el("span", "pill pill-rose", "Over Budget"));
      } else if (cat.budget_status === "warning") {
        title.appendChild(el("span", "pill pill-amber", "Near Limit"));
      }

      const vals = el("span", "progress-values", cat.amount_fmt + " · " + cat.share_pct + "%");
      meta.appendChild(title);
      meta.appendChild(vals);

      const bar = document.createElement("progress");
      bar.className = "bar";
      if (cat.budget_status === "over") bar.classList.add("bar-over");
      else if (cat.budget_status === "warning") bar.classList.add("bar-warning");
      else if (cat.budget_status === "ok") bar.classList.add("bar-ok");
      bar.setAttribute("max", "100");
      bar.setAttribute("value", cat.share_pct);

      const sub = el("div", "progress-sub");
      sub.appendChild(el("span", "", cat.count + (cat.count === 1 ? " transaction" : " transactions")));
      if (cat.budget_limit_fmt) {
        sub.appendChild(
          el(
            "span",
            "",
            cat.budget_month + " budget: " + cat.budget_spend_fmt + " / " + cat.budget_limit_fmt + " (" + cat.budget_pct_used + "%)"
          )
        );
      }

      row.appendChild(meta);
      row.appendChild(bar);
      row.appendChild(sub);
      list.appendChild(row);
    });
  }

  function renderTopMerchants(merchants) {
    const tbody = document.getElementById("top-merchants-body");
    clearNode(tbody);
    if (!merchants || merchants.length === 0) {
      const tr = el("tr");
      const td = el("td", "muted-note", "No debit merchants yet.");
      td.colSpan = 4;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    merchants.forEach(function (m) {
      const tr = el("tr");
      tr.appendChild(el("td", "cell-primary", m.merchant));
      const catTd = el("td");
      catTd.appendChild(el("span", "pill pill-muted", m.category));
      tr.appendChild(catTd);
      tr.appendChild(el("td", "text-right mono-num", m.count));
      tr.appendChild(el("td", "text-right mono-num cell-primary", m.amount_fmt));
      tbody.appendChild(tr);
    });
  }

  function renderOverview(report) {
    const s = report.summary;
    const subs = report.subscriptions;
    const hasData = s.available_months && s.available_months.length > 0;

    document.getElementById("kpi-spend").textContent = s.total_spend_fmt;
    document.getElementById("kpi-spend-meta").textContent = s.debit_count + " debit transactions";
    document.getElementById("kpi-income").textContent = s.total_income_fmt;
    document.getElementById("kpi-income-meta").textContent = s.credit_count + " credit transactions";

    const netEl = document.getElementById("kpi-net");
    netEl.textContent = s.net_savings_fmt;
    netEl.classList.remove("text-emerald", "text-rose", "text-indigo");
    netEl.classList.add(s.net_savings_minor > 0 ? "text-emerald" : s.net_savings_minor < 0 ? "text-rose" : "text-indigo");
    document.getElementById("kpi-net-meta").textContent =
      s.savings_rate_pct !== null ? "Savings rate: " + s.savings_rate_pct + "%" : "Savings rate: —";

    document.getElementById("kpi-subs").textContent = subs.total_monthly_fmt;
    document.getElementById("kpi-subs-meta").textContent =
      subs.active_count + " active · " + subs.price_hike_count + " price hikes";

    document.getElementById("empty-state").classList.toggle("is-hidden", hasData);
    document.getElementById("overview-charts").classList.toggle("is-hidden", !hasData);
    document.getElementById("top-merchants-card").classList.toggle("is-hidden", !hasData);

    const alertStrip = document.getElementById("overview-alert-strip");
    if (report.alert_count > 0) {
      const parts = [];
      if (report.duplicates.count > 0) {
        parts.push(report.duplicates.count + " possible double-charge(s)");
      }
      if (report.price_hikes.length > 0) {
        parts.push(report.price_hikes.length + " subscription price hike(s)");
      }
      if (s.budget_alerts.length > 0) {
        parts.push(s.budget_alerts.length + " budget warning(s)");
      }
      document.getElementById("overview-alert-text").textContent = "Attention needed: " + parts.join(" · ") + ".";
      alertStrip.classList.remove("is-hidden");
    } else {
      alertStrip.classList.add("is-hidden");
    }

    const subBadge = document.getElementById("badge-subs");
    subBadge.textContent = String(subs.active_count);
    subBadge.classList.toggle("is-hidden", subs.active_count === 0);

    const alertBadge = document.getElementById("badge-alerts");
    alertBadge.textContent = String(report.alert_count);
    alertBadge.classList.toggle("is-hidden", report.alert_count === 0);

    populateMonthSelects(s.available_months || []);
    updateExportLinks();
    renderCashflowSvg(s.monthly_series || [], report.currency_symbol);
    renderCategoryBreakdown(s);
    renderTopMerchants(s.top_merchants || []);
  }

  async function updateSubscriptionStatus(merchant, status) {
    try {
      await apiFetch("/api/subscriptions/state", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ merchant: merchant, status: status }),
      });
      showToast(merchant + " marked as " + status + ".", "ok");
      await loadDashboard();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function renderSubscriptions(subs) {
    document.getElementById("sub-kpi-active").textContent = String(subs.active_count);
    document.getElementById("sub-kpi-ignored").textContent =
      subs.ignored_count + " ignored · " + subs.cancelled_count + " cancelled";
    document.getElementById("sub-kpi-monthly").textContent = subs.total_monthly_fmt;
    document.getElementById("sub-kpi-annual").textContent = subs.total_annual_fmt;
    document.getElementById("sub-kpi-hikes").textContent = String(subs.price_hike_count);

    const container = document.getElementById("subscriptions-list");
    clearNode(container);
    if (!subs.subscriptions || subs.subscriptions.length === 0) {
      container.appendChild(
        el("p", "muted-copy", "No recurring subscriptions detected yet (need at least 2 charges with consistent cadence).")
      );
      return;
    }

    subs.subscriptions.forEach(function (sub) {
      const card = el("div", "sub-card");
      if (sub.price_hike && sub.status === "active") card.classList.add("sub-card-hike");
      if (sub.status !== "active") card.classList.add("sub-card-muted");

      const head = el("div", "sub-head");
      const titleBox = el("div");
      titleBox.appendChild(el("div", "sub-title", sub.merchant));
      const pills = el("div", "sub-pills");
      pills.appendChild(el("span", "pill pill-indigo", sub.cadence_label));
      pills.appendChild(el("span", "pill pill-muted", sub.category));
      if (sub.status === "ignored") {
        pills.appendChild(el("span", "pill pill-muted", "Ignored"));
      } else if (sub.status === "cancelled") {
        pills.appendChild(el("span", "pill pill-emerald", "Cancelled"));
      }
      if (sub.price_hike) {
        pills.appendChild(el("span", "pill pill-rose", "Price Hike +" + sub.price_hike_pct + "%"));
      }
      titleBox.appendChild(pills);

      const amtBox = el("div", "sub-amount");
      amtBox.appendChild(el("div", "", sub.latest_amount_fmt));
      amtBox.appendChild(el("div", "muted-note", sub.occurrences + " charges"));
      head.appendChild(titleBox);
      head.appendChild(amtBox);

      const details = el("div", "sub-details");
      const d1 = el("div");
      d1.appendChild(el("span", "", "Monthly / Annual"));
      d1.appendChild(el("strong", "", sub.monthly_fmt + " / " + sub.annual_fmt));
      const d2 = el("div");
      d2.appendChild(el("span", "", "Prior Cycle Avg"));
      d2.appendChild(el("strong", "", sub.previous_avg_fmt));
      const d3 = el("div");
      d3.appendChild(el("span", "", "Next Expected"));
      d3.appendChild(el("strong", "", sub.next_expected_date));
      details.appendChild(d1);
      details.appendChild(d2);
      details.appendChild(d3);

      const actions = el("div", "sub-actions");
      if (sub.status !== "active") {
        const restoreBtn = el("button", "btn btn-secondary btn-sm", "Restore Active");
        restoreBtn.type = "button";
        restoreBtn.addEventListener("click", function () {
          updateSubscriptionStatus(sub.merchant, "active");
        });
        actions.appendChild(restoreBtn);
      } else {
        const cancelBtn = el("button", "btn btn-secondary btn-sm", "Mark Cancelled");
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", function () {
          updateSubscriptionStatus(sub.merchant, "cancelled");
        });
        const ignoreBtn = el("button", "btn btn-secondary btn-sm", "Ignore");
        ignoreBtn.type = "button";
        ignoreBtn.addEventListener("click", function () {
          updateSubscriptionStatus(sub.merchant, "ignored");
        });
        actions.appendChild(cancelBtn);
        actions.appendChild(ignoreBtn);
      }

      card.appendChild(head);
      card.appendChild(details);
      card.appendChild(actions);
      container.appendChild(card);
    });
  }

  function renderAlerts(report) {
    const dups = report.duplicates;
    const hikes = report.price_hikes;
    const bAlerts = report.summary.budget_alerts;

    document.getElementById("alert-kpi-dups").textContent = String(dups.count);
    document.getElementById("alert-kpi-recovery").textContent =
      "Potential recovery: " + dups.potential_recovery_fmt;
    document.getElementById("alert-kpi-hikes").textContent = String(hikes.length);
    document.getElementById("alert-kpi-budgets").textContent = String(bAlerts.length);

    const tbody = document.getElementById("duplicates-body");
    clearNode(tbody);
    if (!dups.alerts || dups.alerts.length === 0) {
      const tr = el("tr");
      const td = el("td", "muted-note", "No accidental double-charges detected within 48 hours.");
      td.colSpan = 6;
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      dups.alerts.forEach(function (a) {
        const tr = el("tr");
        tr.appendChild(el("td", "cell-primary", a.merchant));
        const rTd = el("td");
        rTd.appendChild(
          el("span", a.risk_level === "high" ? "pill pill-rose" : "pill pill-amber", a.risk_label)
        );
        tr.appendChild(rTd);
        tr.appendChild(el("td", "mono-num", a.date_first));
        tr.appendChild(el("td", "mono-num", a.date_second));
        tr.appendChild(el("td", "cell-sub", (a.descriptions && a.descriptions[1]) || ""));
        tr.appendChild(el("td", "text-right mono-num text-rose cell-primary", a.amount_fmt));
        tbody.appendChild(tr);
      });
    }

    const hikesList = document.getElementById("price-hikes-list");
    clearNode(hikesList);
    if (!hikes || hikes.length === 0) {
      hikesList.appendChild(el("p", "muted-copy", "No subscription price hikes above 2%."));
    } else {
      hikes.forEach(function (h) {
        const item = el("div", "alert-item alert-item-danger");
        const left = el("div");
        left.appendChild(el("strong", "", h.merchant));
        left.appendChild(
          el(
            "div",
            "muted-note",
            "Prior avg " + h.previous_avg_fmt + " → Latest " + h.latest_amount_fmt + " (" + h.price_hike_delta_fmt + ")"
          )
        );
        item.appendChild(left);
        item.appendChild(el("span", "pill pill-rose", "+" + h.price_hike_pct + "%"));
        hikesList.appendChild(item);
      });
    }

    const budgetAlertsList = document.getElementById("budget-alerts-list");
    clearNode(budgetAlertsList);
    if (!bAlerts || bAlerts.length === 0) {
      budgetAlertsList.appendChild(el("p", "muted-copy", "No budget threshold warnings right now."));
    } else {
      bAlerts.forEach(function (b) {
        const item = el(
          "div",
          b.status === "over" ? "alert-item alert-item-danger" : "alert-item alert-item-warn"
        );
        const left = el("div");
        left.appendChild(el("strong", "", b.category));
        left.appendChild(
          el(
            "div",
            "muted-note",
            b.budget_month + ": " + b.spend_fmt + " of " + b.limit_fmt + " used"
          )
        );
        item.appendChild(left);
        item.appendChild(
          el("span", b.status === "over" ? "pill pill-rose" : "pill pill-amber", b.pct_used + "%")
        );
        budgetAlertsList.appendChild(item);
      });
    }
  }

  function renderBudgetsAndRules(report) {
    const budgetMonthNote = document.getElementById("budget-month-note");
    budgetMonthNote.textContent = report.summary.budget_month
      ? "Measured against " + report.summary.budget_month
      : "Measured against latest month";

    const bList = document.getElementById("budgets-list");
    clearNode(bList);
    if (!report.summary.budgets || report.summary.budgets.length === 0) {
      bList.appendChild(el("p", "muted-copy", "Add a monthly category budget above to get ≥80% warnings."));
    } else {
      report.summary.budgets.forEach(function (b) {
        const row = el("div", "progress-row");
        const meta = el("div", "progress-meta");
        const title = el("span", "progress-title", b.category);
        if (b.status === "over") title.appendChild(el("span", "pill pill-rose", "Over"));
        else if (b.status === "warning") title.appendChild(el("span", "pill pill-amber", "Warning"));
        else title.appendChild(el("span", "pill pill-emerald", "On Track"));

        const right = el("div", "toolbar-right");
        right.appendChild(el("span", "progress-values", b.spend_fmt + " / " + b.limit_fmt));
        const delBtn = el("button", "btn btn-danger-outline btn-sm", "Remove");
        delBtn.type = "button";
        delBtn.addEventListener("click", async function () {
          try {
            await apiFetch("/api/budgets/" + encodeURIComponent(b.category), { method: "DELETE" });
            showToast("Budget removed for " + b.category + ".", "ok");
            await loadDashboard();
          } catch (err) {
            showToast(err.message, "error");
          }
        });
        right.appendChild(delBtn);
        meta.appendChild(title);
        meta.appendChild(right);

        const bar = document.createElement("progress");
        bar.className = "bar bar-" + b.status;
        bar.setAttribute("max", "100");
        const clamped = Math.min(100, Math.max(0, Number(b.pct_used) || 0));
        bar.setAttribute("value", String(clamped));

        const sub = el("div", "progress-sub");
        sub.appendChild(el("span", "", b.pct_used + "% used"));
        sub.appendChild(el("span", "", "Remaining: " + b.remaining_fmt));

        row.appendChild(meta);
        row.appendChild(bar);
        row.appendChild(sub);
        bList.appendChild(row);
      });
    }

    const rBody = document.getElementById("rules-body");
    clearNode(rBody);
    if (!report.rules || report.rules.length === 0) {
      const tr = el("tr");
      const td = el("td", "muted-note", "No custom rules saved yet.");
      td.colSpan = 4;
      tr.appendChild(td);
      rBody.appendChild(tr);
    } else {
      report.rules.forEach(function (r) {
        const tr = el("tr");
        tr.appendChild(el("td", "cell-primary", r.display_pattern));
        const mTd = el("td");
        mTd.appendChild(el("span", "pill pill-muted", r.match_type));
        tr.appendChild(mTd);
        const cTd = el("td");
        cTd.appendChild(el("span", "pill pill-indigo", r.category));
        tr.appendChild(cTd);
        const actTd = el("td", "text-right");
        const del = el("button", "btn btn-danger-outline btn-sm", "Delete");
        del.type = "button";
        del.addEventListener("click", async function () {
          try {
            await apiFetch("/api/rules/" + r.id, { method: "DELETE" });
            showToast("Rule deleted and unlocked transactions updated.", "ok");
            await loadDashboard();
          } catch (err) {
            showToast(err.message, "error");
          }
        });
        actTd.appendChild(del);
        tr.appendChild(actTd);
        rBody.appendChild(tr);
      });
    }
  }

  function renderImportHistory(imports) {
    const tbody = document.getElementById("imports-body");
    clearNode(tbody);
    if (!imports || imports.length === 0) {
      const tr = el("tr");
      const td = el("td", "muted-note", "No statements imported yet.");
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    imports.forEach(function (imp) {
      const tr = el("tr");
      tr.appendChild(el("td", "cell-primary", imp.filename));
      const tTd = el("td");
      tTd.appendChild(el("span", "pill pill-muted", String(imp.file_type).toUpperCase()));
      tr.appendChild(tTd);
      tr.appendChild(el("td", "", imp.currency));
      tr.appendChild(el("td", "text-right mono-num text-emerald", imp.inserted_rows));
      tr.appendChild(el("td", "text-right mono-num text-amber", imp.duplicate_rows));
      tr.appendChild(el("td", "text-right mono-num", imp.skipped_rows));
      tr.appendChild(el("td", "muted-note mono-num", imp.imported_at));
      tbody.appendChild(tr);
    });
  }

  function buildTxnQueryParams() {
    const params = new URLSearchParams();
    const s = document.getElementById("txn-search").value.trim();
    const c = document.getElementById("txn-category").value;
    const d = document.getElementById("txn-direction").value;
    const m = document.getElementById("txn-month").value;
    const sort = document.getElementById("txn-sort").value;
    if (s) params.set("search", s);
    if (c) params.set("category", c);
    if (d) params.set("direction", d);
    if (m) params.set("month", m);
    if (sort) params.set("sort", sort);
    return params;
  }

  async function loadTransactions() {
    const params = buildTxnQueryParams();
    try {
      const data = await apiFetch("/api/transactions?" + params.toString());
      const tbody = document.getElementById("transactions-body");
      clearNode(tbody);
      document.getElementById("txn-count-meta").textContent =
        "Showing " + data.count + (data.count === 1 ? " transaction" : " transactions");

      const categories = (state.report && state.report.categories_catalog) || [];
      if (!data.transactions || data.transactions.length === 0) {
        const tr = el("tr");
        const td = el("td", "muted-note", "No matching transactions found.");
        td.colSpan = 6;
        tr.appendChild(td);
        tbody.appendChild(tr);
        return;
      }

      data.transactions.forEach(function (txn) {
        const tr = el("tr");
        tr.appendChild(el("td", "mono-num", txn.txn_date));

        const descTd = el("td");
        descTd.appendChild(el("div", "cell-primary", txn.merchant));
        const subLine = el("div", "cell-sub", txn.description);
        subLine.title = txn.description;
        descTd.appendChild(subLine);
        tr.appendChild(descTd);

        const catTd = el("td");
        const catSel = el("select", "select-inline");
        catSel.setAttribute("aria-label", "Category for " + txn.merchant);
        categories.forEach(function (cat) {
          const opt = el("option", "", cat);
          opt.value = cat;
          if (cat === txn.category) opt.selected = true;
          catSel.appendChild(opt);
        });
        catSel.addEventListener("change", async function () {
          try {
            await apiFetch("/api/transactions/" + txn.id, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ category: catSel.value, create_rule: true }),
            });
            showToast("Updated " + txn.merchant + " → " + catSel.value + " (saved rule).", "ok");
            await loadDashboard();
            await loadTransactions();
          } catch (err) {
            showToast(err.message, "error");
          }
        });
        catTd.appendChild(catSel);
        tr.appendChild(catTd);

        const dirTd = el("td");
        dirTd.appendChild(
          el(
            "span",
            txn.direction === "credit" ? "pill pill-emerald" : "pill pill-rose",
            txn.direction === "credit" ? "Credit" : "Debit"
          )
        );
        tr.appendChild(dirTd);

        const sym = (state.report && state.report.currency_symbol) || "";
        const prefix = txn.direction === "credit" ? "+" : "-";
        const amtTd = el(
          "td",
          "text-right mono-num cell-primary " + (txn.direction === "credit" ? "text-emerald" : "text-rose"),
          prefix + sym + txn.amount
        );
        tr.appendChild(amtTd);

        const actTd = el("td", "text-right");
        const delBtn = el("button", "btn btn-danger-outline btn-sm", "Delete");
        delBtn.type = "button";
        delBtn.addEventListener("click", async function () {
          try {
            await apiFetch("/api/transactions/" + txn.id, { method: "DELETE" });
            showToast("Deleted transaction.", "ok");
            await loadDashboard();
            await loadTransactions();
          } catch (err) {
            showToast(err.message, "error");
          }
        });
        actTd.appendChild(delBtn);
        tr.appendChild(actTd);

        tbody.appendChild(tr);
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function loadDashboard() {
    try {
      const qs = state.overviewMonth ? "?month=" + encodeURIComponent(state.overviewMonth) : "";
      const report = await apiFetch("/api/dashboard" + qs);
      state.report = report;
      document.getElementById("currency-select").value = report.currency;
      renderOverview(report);
      renderSubscriptions(report.subscriptions);
      renderAlerts(report);
      renderBudgetsAndRules(report);
      renderImportHistory(report.imports);
      if (state.activeTab === "transactions") {
        await loadTransactions();
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleDemoLoad() {
    try {
      const curr = document.getElementById("currency-select").value;
      const res = await apiFetch("/api/demo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ currency: curr }),
      });
      const imp = res.import;
      showToast(
        "Demo loaded: " + imp.inserted_rows + " added, " + imp.duplicate_rows + " duplicate rows skipped.",
        "ok"
      );
      await loadDashboard();
      switchTab("overview");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleFileUpload(file) {
    if (!file) return;
    const feedback = document.getElementById("import-feedback");
    feedback.classList.remove("is-hidden", "is-ok", "is-error");
    feedback.textContent = "Parsing " + file.name + " locally…";
    try {
      const formData = new FormData();
      formData.append("file", file);
      formData.append("currency", document.getElementById("currency-select").value);
      const res = await apiFetch("/api/import", {
        method: "POST",
        body: formData,
      });
      const imp = res.import;
      let msg =
        "Imported " + imp.filename + " (" + imp.currency + "): " +
        imp.inserted_rows + " added, " + imp.duplicate_rows + " duplicate(s) skipped, " +
        imp.skipped_rows + " ignored.";
      if (res.warnings && res.warnings.length > 0) {
        msg += " Note: " + res.warnings.join(" ");
      }
      feedback.textContent = msg;
      feedback.classList.add("is-ok");
      showToast("Statement imported locally (" + imp.inserted_rows + " new rows).", "ok");
      await loadDashboard();
    } catch (err) {
      feedback.textContent = err.message;
      feedback.classList.add("is-error");
      showToast(err.message, "error");
    }
  }

  function wireEvents() {
    document.querySelectorAll(".tab-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchTab(btn.getAttribute("data-tab"));
      });
    });

    document.getElementById("currency-select").addEventListener("change", async function (evt) {
      try {
        await apiFetch("/api/settings/currency", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ currency: evt.target.value }),
        });
        await loadDashboard();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("overview-month-filter").addEventListener("change", function (evt) {
      state.overviewMonth = evt.target.value;
      loadDashboard();
    });

    document.getElementById("btn-load-demo").addEventListener("click", handleDemoLoad);
    document.getElementById("btn-empty-demo").addEventListener("click", handleDemoLoad);
    document.getElementById("btn-import-demo").addEventListener("click", handleDemoLoad);
    document.getElementById("btn-empty-import").addEventListener("click", function () {
      switchTab("import");
    });
    document.getElementById("btn-jump-alerts").addEventListener("click", function () {
      switchTab("alerts");
    });

    const modal = document.getElementById("clear-modal");
    document.getElementById("btn-open-clear").addEventListener("click", function () {
      modal.classList.remove("is-hidden");
    });
    document.getElementById("btn-cancel-clear").addEventListener("click", function () {
      modal.classList.add("is-hidden");
    });
    modal.addEventListener("click", function (evt) {
      if (evt.target === modal) modal.classList.add("is-hidden");
    });
    document.getElementById("btn-confirm-clear").addEventListener("click", async function () {
      try {
        await apiFetch("/api/clear", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirm: true }),
        });
        modal.classList.add("is-hidden");
        state.overviewMonth = "";
        showToast("All local SubGuard data cleared.", "ok");
        await loadDashboard();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("txn-search").addEventListener("input", function () {
      if (state.searchTimer) clearTimeout(state.searchTimer);
      state.searchTimer = setTimeout(loadTransactions, 180);
    });
    ["txn-category", "txn-direction", "txn-month", "txn-sort"].forEach(function (id) {
      document.getElementById(id).addEventListener("change", loadTransactions);
    });
    document.getElementById("btn-export-filtered-csv").addEventListener("click", function () {
      const params = buildTxnQueryParams();
      window.location.href = "/api/export/csv?" + params.toString();
    });

    document.getElementById("budget-form").addEventListener("submit", async function (evt) {
      evt.preventDefault();
      const category = document.getElementById("budget-category").value;
      const limit = document.getElementById("budget-limit").value.trim();
      try {
        await apiFetch("/api/budgets", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ category: category, limit: limit }),
        });
        document.getElementById("budget-limit").value = "";
        showToast("Saved monthly budget for " + category + ".", "ok");
        await loadDashboard();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("rule-form").addEventListener("submit", async function (evt) {
      evt.preventDefault();
      const pattern = document.getElementById("rule-pattern").value.trim();
      const matchType = document.getElementById("rule-match-type").value;
      const category = document.getElementById("rule-category").value;
      try {
        await apiFetch("/api/rules", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pattern: pattern, category: category, match_type: matchType }),
        });
        document.getElementById("rule-pattern").value = "";
        showToast("Added rule: " + pattern + " → " + category, "ok");
        await loadDashboard();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    const dropzone = document.getElementById("dropzone");
    const fileInput = document.getElementById("file-input");
    document.getElementById("btn-browse-file").addEventListener("click", function (evt) {
      evt.stopPropagation();
      fileInput.click();
    });
    dropzone.addEventListener("click", function () {
      fileInput.click();
    });
    dropzone.addEventListener("keydown", function (evt) {
      if (evt.key === "Enter" || evt.key === " ") {
        evt.preventDefault();
        fileInput.click();
      }
    });
    fileInput.addEventListener("change", function () {
      if (fileInput.files && fileInput.files[0]) {
        handleFileUpload(fileInput.files[0]);
        fileInput.value = "";
      }
    });
    dropzone.addEventListener("dragover", function (evt) {
      evt.preventDefault();
      dropzone.classList.add("is-dragover");
    });
    dropzone.addEventListener("dragleave", function () {
      dropzone.classList.remove("is-dragover");
    });
    dropzone.addEventListener("drop", function (evt) {
      evt.preventDefault();
      dropzone.classList.remove("is-dragover");
      if (evt.dataTransfer && evt.dataTransfer.files && evt.dataTransfer.files[0]) {
        handleFileUpload(evt.dataTransfer.files[0]);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    wireEvents();
    loadDashboard();
  });
})();
