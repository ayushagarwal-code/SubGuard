"use strict";

/* SubGuard Mobile v1.2.5 — Strict-CSP offline UI controller.
 * ZERO innerHTML, ZERO inline style=, ZERO .style., ZERO external requests.
 */

(function () {
  var F = window.SubGuardFinance;
  var Store = window.SubGuardStore;
  var SVG_NS = "http://www.w3.org/2000/svg";

  var state = {
    activeTab: "overview",
    currency: "INR",
    engine: "IndexedDB",
    transactions: [],
    imports: [],
    subscriptionStates: {},
    monthFilter: "",
    accountFilter: "",
    includeReimbursable: false,
    txnSearch: "",
    txnFlagFilter: "all",
    report: null,
    deferredInstallPrompt: null,
    toastTimer: null,
    lastWipeTrigger: null,
  };

  /* ------------------------------------------------------------------------
   * Safe DOM & SVG Builders (Zero innerHTML, Zero .style.)
   * ------------------------------------------------------------------------ */

  function clearEl(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var val = attrs[key];
        if (val === null || val === undefined || val === false) return;
        if (key === "class") node.className = val;
        else if (key === "text") node.textContent = String(val);
        else if (val === true) node.setAttribute(key, "");
        else node.setAttribute(key, String(val));
      });
    }
    if (children) {
      children.forEach(function (child) {
        if (child === null || child === undefined || child === false) return;
        node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
      });
    }
    return node;
  }

  function svgEl(tag, attrs, children) {
    var node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var val = attrs[key];
        if (val === null || val === undefined) return;
        node.setAttribute(key, String(val));
      });
    }
    if (children) {
      children.forEach(function (child) {
        if (child) node.appendChild(child);
      });
    }
    return node;
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function setHidden(node, hidden) {
    if (!node) return;
    if (hidden) node.classList.add("is-hidden");
    else node.classList.remove("is-hidden");
  }

  function showToast(message) {
    var toast = byId("toast");
    if (!toast) return;
    toast.textContent = message;
    setHidden(toast, false);
    if (state.toastTimer) window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(function () {
      setHidden(toast, true);
      state.toastTimer = null;
    }, 2600);
  }

  function buildProgressBarSvg(numeratorBig, denominatorBig, slug) {
    var trackW = 300;
    var fillW = 0;
    if (denominatorBig > 0n && numeratorBig > 0n) {
      var raw = Number((numeratorBig * BigInt(trackW)) / denominatorBig);
      fillW = Math.min(trackW, Math.max(raw > 0 ? 5 : 0, raw));
    }
    return svgEl(
      "svg",
      { class: "bar-svg", viewBox: "0 0 300 7", "aria-hidden": "true" },
      [
        svgEl("rect", { class: "bar-svg-track", x: 0, y: 0, width: trackW, height: 7, rx: 3.5 }),
        fillW > 0
          ? svgEl("rect", {
              class: "bar-svg-fill bar-fill-" + (slug || "other"),
              x: 0,
              y: 0,
              width: fillW,
              height: 7,
              rx: 3.5,
            })
          : null,
      ]
    );
  }

  /* ------------------------------------------------------------------------
   * Navigation & Modal Controls
   * ------------------------------------------------------------------------ */

  function switchTab(tabName) {
    var valid = ["overview", "renewals", "alerts", "import"];
    if (valid.indexOf(tabName) === -1) return;
    state.activeTab = tabName;

    var buttons = document.querySelectorAll(".nav-tab");
    buttons.forEach(function (btn) {
      var active = btn.getAttribute("data-tab") === tabName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });

    valid.forEach(function (name) {
      var panel = byId("panel-" + name);
      setHidden(panel, name !== tabName);
    });

    window.scrollTo({ top: 0, behavior: "auto" });
  }

  function openWipeModal(trigger) {
    state.lastWipeTrigger = trigger || null;
    setHidden(byId("wipe-modal"), false);
    var cancelBtn = byId("btn-cancel-wipe");
    if (cancelBtn) cancelBtn.focus();
  }

  function closeWipeModal() {
    setHidden(byId("wipe-modal"), true);
    if (state.lastWipeTrigger && typeof state.lastWipeTrigger.focus === "function") {
      state.lastWipeTrigger.focus();
    }
  }

  /* ------------------------------------------------------------------------
   * Render Pipeline
   * ------------------------------------------------------------------------ */

  function computeAndRender() {
    state.report = F.buildFullReport(state.transactions, {
      currency: state.currency,
      month: state.monthFilter,
      account: state.accountFilter,
      includeReimbursable: state.includeReimbursable,
      subscriptionStates: state.subscriptionStates,
    });

    syncCurrencySelects();
    syncOverviewFilters();
    syncBadges();
    renderOverview();
    renderRenewals();
    renderAlertsAndTxns();
    syncStorageEnginePill();
  }

  function syncCurrencySelects() {
    var topSel = byId("currency-select");
    var impSel = byId("import-currency-select");
    if (topSel) topSel.value = state.currency;
    if (impSel) impSel.value = state.currency;
  }

  function syncStorageEnginePill() {
    var pill = byId("storage-engine-pill");
    if (pill) pill.textContent = state.engine;
  }

  function syncBadges() {
    var rep = state.report;
    var renBadge = byId("badge-renewals");
    if (renBadge) {
      var renCount = rep.renewals.count_14d;
      renBadge.textContent = String(renCount);
      setHidden(renBadge, renCount <= 0);
    }
    var alertBadge = byId("badge-alerts");
    if (alertBadge) {
      var ac = rep.alert_count;
      alertBadge.textContent = String(ac);
      setHidden(alertBadge, ac <= 0);
    }
  }

  function syncOverviewFilters() {
    var rep = state.report;
    var mSel = byId("overview-month");
    if (mSel) {
      var curMonth = rep.active_month;
      clearEl(mSel);
      mSel.appendChild(el("option", { value: "", text: "All Months" }));
      rep.available_months.forEach(function (m) {
        mSel.appendChild(el("option", { value: m, text: m }));
      });
      mSel.value = curMonth;
      state.monthFilter = curMonth;
    }
    var aSel = byId("overview-account");
    if (aSel) {
      var curAcct = state.accountFilter;
      clearEl(aSel);
      aSel.appendChild(el("option", { value: "", text: "All Accounts" }));
      rep.accounts.forEach(function (acct) {
        aSel.appendChild(el("option", { value: acct, text: acct }));
      });
      if (curAcct && rep.accounts.indexOf(curAcct) !== -1) aSel.value = curAcct;
      else {
        aSel.value = "";
        state.accountFilter = "";
      }
    }
    var chk = byId("toggle-reimbursable");
    if (chk) chk.checked = state.includeReimbursable;
  }

  function plural(n, one, many) {
    return String(n) + " " + (n === 1 ? one : many);
  }

  function niceAxisMax(maxMinor) {
    if (maxMinor <= 0n) return 10000n;
    var rough = F.roundDivBigInt(maxMinor * 112n, 100n);
    var steps = [
      100n, 200n, 500n, 1000n, 2000n, 5000n, 10000n, 20000n, 25000n, 50000n,
      100000n, 200000n, 250000n, 500000n, 1000000n, 2000000n, 2500000n, 5000000n,
    ];
    var unit = 10000000n;
    for (var i = 0; i < steps.length; i += 1) {
      if (rough <= steps[i] * 4n) {
        unit = steps[i];
        break;
      }
    }
    var step4 = unit * 4n;
    var mult = (rough + step4 - 1n) / step4;
    return mult * step4;
  }

  function renderCashflowChart(series, currency) {
    var svg = byId("cashflow-chart");
    if (!svg) return;
    clearEl(svg);

    var W = 340;
    var H = 160;
    svg.setAttribute("viewBox", "0 0 340 160");
    var padL = 44;
    var padR = 8;
    var padT = 16;
    var padB = 22;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;
    var baseY = padT + plotH;

    if (!series || series.length === 0) {
      svg.appendChild(
        svgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle", class: "chart-axis-text" }, [
          document.createTextNode("No cashflow data yet"),
        ])
      );
      return;
    }

    var shown = series.slice(-5);
    var maxMinor = 100n;
    shown.forEach(function (d) {
      if (d.income_minor > maxMinor) maxMinor = d.income_minor;
      if (d.spend_minor > maxMinor) maxMinor = d.spend_minor;
    });
    var niceMax = niceAxisMax(maxMinor);

    /* 4 horizontal gridlines */
    for (var step = 0; step <= 4; step += 1) {
      var val = F.roundDivBigInt(niceMax * BigInt(step), 4n);
      var y = baseY - Math.round((plotH * step) / 4);
      svg.appendChild(svgEl("line", { x1: padL, y1: y, x2: W - padR, y2: y, class: "chart-grid-line" }));
      svg.appendChild(
        svgEl("text", { x: padL - 5, y: y + 3, "text-anchor": "end", class: "chart-axis-text" }, [
          document.createTextNode(F.formatCompactMinor(val, currency)),
        ])
      );
    }

    var groupW = plotW / shown.length;
    var barW = Math.min(19, Math.max(8, Math.floor((groupW - 14) / 2)));
    var gap = 4;

    shown.forEach(function (d, idx) {
      var cx = padL + groupW * idx + groupW / 2;
      var incH = d.income_minor > 0n ? Math.max(2, Number((d.income_minor * BigInt(plotH)) / niceMax)) : 0;
      var spdH = d.spend_minor > 0n ? Math.max(2, Number((d.spend_minor * BigInt(plotH)) / niceMax)) : 0;
      var incX = Math.round(cx - barW - gap / 2);
      var spdX = Math.round(cx + gap / 2);

      if (incH > 0) {
        svg.appendChild(
          svgEl("rect", {
            x: incX,
            y: baseY - incH,
            width: barW,
            height: incH,
            rx: 3,
            class: "chart-bar-income",
          })
        );
        svg.appendChild(
          svgEl("text", { x: incX + barW / 2, y: baseY - incH - 4, "text-anchor": "middle", class: "chart-val-text" }, [
            document.createTextNode(F.formatCompactMinor(d.income_minor, currency)),
          ])
        );
      }

      if (spdH > 0) {
        svg.appendChild(
          svgEl("rect", {
            x: spdX,
            y: baseY - spdH,
            width: barW,
            height: spdH,
            rx: 3,
            class: "chart-bar-spend",
          })
        );
        svg.appendChild(
          svgEl("text", { x: spdX + barW / 2, y: baseY - spdH - 4, "text-anchor": "middle", class: "chart-val-text" }, [
            document.createTextNode(F.formatCompactMinor(d.spend_minor, currency)),
          ])
        );
      }

      var shortMonth = d.month.length >= 7 ? d.month.slice(2, 7) : d.month;
      svg.appendChild(
        svgEl("text", { x: Math.round(cx), y: H - 7, "text-anchor": "middle", class: "chart-axis-text" }, [
          document.createTextNode(shortMonth),
        ])
      );
    });
  }

  function renderOverview() {
    var rep = state.report;
    var sum = rep.summary;
    var subs = rep.subscriptions;
    var hasTxns = state.transactions.some(function(t) { return F.normalizeCurrencyCode(t.currency || state.currency) === state.currency; });

    setHidden(byId("empty-state"), hasTxns);
    setHidden(byId("overview-kpi-grid"), !hasTxns);
    setHidden(byId("overview-content"), !hasTxns);

    if (!hasTxns) {
      var empty = byId("empty-state");
      empty.querySelector("h2").textContent = state.transactions.length ? "No transactions in " + state.currency : "Your offline ledger is empty";
      empty.querySelector("p").textContent = state.transactions.length ? "Choose another currency filter to view existing transactions. No conversion occurs." : "Import a bank statement CSV or load fictional demo data.";
      byId("btn-empty-demo").hidden = Boolean(state.transactions.length);
      setHidden(byId("exclusion-strip"), true);
      setHidden(byId("alert-strip"), true);
      return;
    }

    byId("kpi-spend").textContent = sum.total_spend_fmt;
    byId("kpi-spend-meta").textContent = String(sum.debit_count) + " personal debits";
    byId("kpi-income").textContent = sum.total_income_fmt;
    byId("kpi-income-meta").textContent = String(sum.credit_count) + " credits";

    var netEl = byId("kpi-net");
    netEl.textContent = sum.net_savings_fmt;
    netEl.className = "kpi-value mono-num " + (sum.net_savings_minor < 0n ? "text-crimson" : "text-emerald");
    byId("kpi-net-meta").textContent =
      sum.savings_rate_pct !== null ? "Savings rate: " + sum.savings_rate_pct + "%" : "No income recorded";

    byId("kpi-subs").textContent = subs.total_monthly_fmt;
    byId("kpi-subs-meta").textContent =
      String(subs.active_count) + " active · " + String(subs.price_hike_count) + " hikes";

    /* Exclusion note strip */
    var exclParts = [];
    if (sum.excluded_transfers_count > 0) {
      exclParts.push(
        plural(sum.excluded_transfers_count, "self-transfer row", "self-transfer rows") +
          " excluded (" +
          sum.excluded_transfers_fmt +
          ")"
      );
    }
    if (sum.excluded_reimbursable_count > 0 && !state.includeReimbursable) {
      exclParts.push(
        plural(sum.excluded_reimbursable_count, "reimbursable expense", "reimbursable expenses") +
          " excluded (" +
          sum.excluded_reimbursable_fmt +
          ")"
      );
    }
    setHidden(byId("exclusion-strip"), exclParts.length === 0);
    if (exclParts.length > 0) {
      byId("exclusion-text").textContent = exclParts.join(" · ");
    }

    /* Alert strip */
    var alertParts = [];
    if (rep.duplicates.count > 0) alertParts.push(plural(rep.duplicates.count, "duplicate", "duplicates"));
    if (rep.anomalies.count > 0) alertParts.push(plural(rep.anomalies.count, "anomaly", "anomalies"));
    if (rep.price_hikes.length > 0) alertParts.push(plural(rep.price_hikes.length, "price hike", "price hikes"));
    setHidden(byId("alert-strip"), alertParts.length === 0);
    if (alertParts.length > 0) {
      byId("alert-text").textContent = "Attention needed: " + alertParts.join(" · ") + ".";
    }

    /* Monthly Cashflow Chart */
    renderCashflowChart(sum.monthly_series, rep.currency);

    /* Category Breakdown */
    var catList = byId("category-list");
    clearEl(catList);
    if (sum.categories.length === 0) {
      byId("category-sum-pill").textContent = "0.0%";
      catList.appendChild(el("p", { class: "muted-copy", text: "No debit expenses in this view." }));
    } else {
      byId("category-sum-pill").textContent = "Sums to 100.0%";
      sum.categories.forEach(function (cat) {
        catList.appendChild(
          el("div", { class: "progress-item" }, [
            el("div", { class: "progress-top" }, [
              el("span", { class: "progress-name" }, [
                el("span", { class: "status-dot dot-cat-" + cat.slug, "aria-hidden": "true" }),
                document.createTextNode(cat.category),
              ]),
              el("span", { class: "mono-num text-secondary", text: cat.amount_fmt + " · " + cat.share_pct + "%" }),
            ]),
            buildProgressBarSvg(cat.amount_minor, sum.total_spend_minor, cat.slug),
            el("div", { class: "progress-meta" }, [
              el("span", { text: String(cat.count) + (cat.count === 1 ? " transaction" : " transactions") }),
            ]),
          ])
        );
      });
    }

    /* Month-over-Month */
    var mom = sum.mom;
    var momPill = byId("mom-period-pill");
    var momSummary = byId("mom-summary");
    var momList = byId("mom-list");
    clearEl(momList);
    if (!mom.has_comparison) {
      momPill.textContent = mom.current_month || "—";
      setHidden(momSummary, true);
      momList.appendChild(el("p", { class: "muted-copy", text: "Need at least 2 months of data for MoM deltas." }));
    } else {
      momPill.textContent = mom.previous_month + " → " + mom.current_month;
      setHidden(momSummary, false);
      clearEl(momSummary);
      momSummary.appendChild(el("span", { text: "Total spend change" }));
      var deltaCls = mom.total_status === "up" ? "text-crimson" : mom.total_status === "down" ? "text-emerald" : "text-secondary";
      var deltaLabel = mom.total_delta_fmt + (mom.total_delta_pct !== null ? " (" + mom.total_delta_pct + "%)" : "");
      momSummary.appendChild(el("span", { class: "mono-num " + deltaCls, text: deltaLabel }));

      mom.categories.forEach(function (c) {
        var badgeCls =
          c.status === "up" || c.status === "new"
            ? "pill-crimson"
            : c.status === "down" || c.status === "stopped"
              ? "pill-emerald"
              : "pill-muted";
        var amtCls = c.status === "up" ? "text-crimson" : c.status === "down" ? "text-emerald" : "text-secondary";
        momList.appendChild(
          el("div", { class: "ledger-row" }, [
            el("div", { class: "ledger-left" }, [
              el("span", { class: "ledger-title", text: c.category }),
              el("span", { class: "ledger-sub mono-num", text: c.prev_fmt + " → " + c.current_fmt }),
            ]),
            el("div", { class: "ledger-right" }, [
              el("span", { class: "pill " + badgeCls + " mono-num", text: c.arrow + (c.delta_pct ? " " + c.delta_pct + "%" : "") }),
              el("span", { class: "ledger-amount mono-num " + amtCls, text: c.delta_fmt }),
            ]),
          ])
        );
      });
    }

    /* Top Merchants Leaderboard */
    var mList = byId("top-merchants-list");
    clearEl(mList);
    if (sum.top_merchants.length === 0) {
      mList.appendChild(el("p", { class: "muted-copy", text: "No merchants yet." }));
    } else {
      sum.top_merchants.forEach(function (m, idx) {
        mList.appendChild(
          el("div", { class: "merchant-row" }, [
            el("div", { class: "merchant-top" }, [
              el("div", { class: "merchant-id" }, [
                el("span", { class: "merchant-rank mono-num", text: String(idx + 1) }),
                el("div", { class: "ledger-left" }, [
                  el("span", { class: "ledger-title", text: m.merchant }),
                  el("span", { class: "ledger-sub", text: m.category + " · " + String(m.count) + " txns" }),
                ]),
              ]),
              el("div", { class: "ledger-right" }, [
                el("span", { class: "ledger-amount mono-num", text: m.amount_fmt }),
                el("span", { class: "ledger-sub mono-num", text: m.share_pct + "%" }),
              ]),
            ]),
            buildProgressBarSvg(m.amount_minor, sum.total_spend_minor, m.slug),
          ])
        );
      });
    }
  }

  function renderRenewals() {
    var rep = state.report;
    var ren = rep.renewals;
    var subs = rep.subscriptions;

    byId("ren-14d").textContent = ren.total_14d_fmt;
    byId("ren-14d-meta").textContent = String(ren.count_14d) + " due soon";
    byId("ren-30d").textContent = ren.total_30d_fmt;
    byId("ren-30d-meta").textContent = String(ren.count_30d) + " charges";
    byId("ren-60d").textContent = ren.total_60d_fmt;
    byId("ren-60d-meta").textContent = String(ren.count_60d) + " cumulative";
    byId("ren-90d").textContent = ren.total_90d_fmt;
    byId("ren-90d-meta").textContent = String(ren.count_90d) + " cumulative";
    byId("ren-asof-pill").textContent = "As of " + ren.as_of;
    byId("annual-hints-total").textContent = "Save ~" + ren.total_est_annual_savings_fmt + "/yr";
    byId("subs-burn-pill").textContent = subs.total_monthly_fmt + "/mo";

    var tContainer = byId("timeline-container");
    clearEl(tContainer);
    var lanes = [
      { label: "Days 0–30", dot: "dot-amber", items: ren.window_30 },
      { label: "Days 31–60", dot: "dot-teal", items: ren.window_60 },
      { label: "Days 61–90", dot: "dot-indigo", items: ren.window_90 },
    ];
    lanes.forEach(function (lane) {
      var laneEl = el("div", { class: "timeline-lane" }, [
        el("div", { class: "timeline-head" }, [
          el("span", { class: "timeline-head-left" }, [
            el("span", { class: "status-dot " + lane.dot, "aria-hidden": "true" }),
            document.createTextNode(lane.label),
          ]),
          el("span", { class: "mono-num", text: String(lane.items.length) }),
        ]),
      ]);
      if (lane.items.length === 0) {
        laneEl.appendChild(el("p", { class: "muted-copy", text: "No renewals in this window." }));
      } else {
        lane.items.forEach(function (ev) {
          var itemCls = "renewal-item" + (ev.price_hike ? " is-hike" : ev.due_soon ? " is-soon" : "");
          var badgeCls = ev.due_soon ? "pill-amber" : "pill-muted";
          laneEl.appendChild(
            el("div", { class: itemCls }, [
              el("div", { class: "ledger-left" }, [
                el("span", { class: "ledger-title", text: ev.merchant }),
                el("span", { class: "ledger-sub mono-num", text: ev.due_date + " · " + ev.cadence_label }),
              ]),
              el("div", { class: "ledger-right" }, [
                el("span", { class: "ledger-amount mono-num", text: ev.amount_fmt }),
                el("span", { class: "pill " + badgeCls + " mono-num", text: ev.due_soon ? "≤14d · " + ev.due_label : ev.due_label }),
              ]),
            ])
          );
        });
      }
      tContainer.appendChild(laneEl);
    });

    /* Annual-Plan Hints */
    var hintsList = byId("annual-hints-list");
    clearEl(hintsList);
    if (ren.annual_hints.length === 0) {
      hintsList.appendChild(el("p", { class: "muted-copy", text: "No monthly subscriptions eligible for annual estimates." }));
    } else {
      ren.annual_hints.forEach(function (h) {
        hintsList.appendChild(
          el("div", { class: "ledger-row" }, [
            el("div", { class: "ledger-left" }, [
              el("span", { class: "ledger-title", text: h.merchant }),
              el("span", { class: "ledger-sub mono-num", text: h.current_annual_fmt + "/yr → ~" + h.est_annual_plan_fmt + "/yr" }),
            ]),
            el("div", { class: "ledger-right" }, [
              el("span", { class: "pill pill-emerald mono-num", text: "Save " + h.est_savings_fmt }),
            ]),
          ])
        );
      });
    }

    /* Active Subscriptions List */
    var subsList = byId("subs-list");
    clearEl(subsList);
    if (subs.subscriptions.length === 0) {
      subsList.appendChild(el("p", { class: "muted-copy", text: "Load demo data or import 2+ months of statements to detect recurring charges." }));
      return;
    }

    subs.subscriptions.forEach(function (sub) {
      var cardCls = "sub-card" + (sub.price_hike ? " is-hike" : "") + (sub.status !== "active" ? " is-muted" : "");
      var badges = [
        el("span", { class: "pill pill-cat-" + (F.CATEGORY_SLUGS[sub.category] || "other"), text: sub.category }),
        el("span", { class: "pill pill-muted", text: sub.cadence_label }),
      ];
      if (sub.price_hike) {
        badges.push(el("span", { class: "pill pill-crimson mono-num", text: "Hike +" + sub.price_hike_pct + "%" }));
      }
      var statusBtns = ["active", "ignored", "cancelled"].map(function (st) {
        var btn = el("button", {
          type: "button",
          class: "sub-status-btn" + (sub.status === st ? " is-selected" : ""),
          "aria-pressed": sub.status === st ? "true" : "false",
          text: st.charAt(0).toUpperCase() + st.slice(1),
        });
        btn.addEventListener("click", function () {
          handleSubStatusChange(sub.merchant_key, st);
        });
        return btn;
      });

      subsList.appendChild(
        el("article", { class: cardCls }, [
          el("div", { class: "sub-card-head" }, [
            el("div", { class: "ledger-left" }, [
              el("span", { class: "ledger-title", text: sub.merchant }),
              el("span", { class: "ledger-sub mono-num", text: "Next: " + sub.next_expected_date + " · " + String(sub.occurrences) + " cycles" }),
            ]),
            el("div", { class: "ledger-right" }, [
              el("span", { class: "ledger-amount mono-num", text: sub.latest_amount_fmt }),
              el("span", { class: "ledger-sub mono-num", text: sub.annual_fmt + "/yr" }),
            ]),
          ]),
          el("div", { class: "sub-card-meta" }, badges),
          sub.price_hike
            ? el("p", {
                class: "alert-card-desc text-crimson mono-num",
                text: "Increased from avg " + sub.previous_avg_fmt + " (" + sub.price_hike_delta_fmt + ").",
              })
            : null,
          el("div", { class: "sub-status-row" }, statusBtns),
        ])
      );
    });
  }

  function renderAlertsAndTxns() {
    var rep = state.report;
    byId("al-dup-count").textContent = String(rep.duplicates.count);
    byId("al-dup-recovery").textContent =
      rep.duplicates.count > 0 ? "Suspected (review): " + rep.duplicates.potential_recovery_fmt : "No duplicates found";
    byId("al-anom-count").textContent = String(rep.anomalies.count);

    /* Duplicates */
    var dupList = byId("duplicates-list");
    clearEl(dupList);
    if (rep.duplicates.alerts.length === 0) {
      dupList.appendChild(el("p", { class: "muted-copy", text: "No suspected duplicates within 2 calendar days." }));
    } else {
      rep.duplicates.alerts.forEach(function (d) {
        dupList.appendChild(
          el("div", { class: "alert-card " + (d.risk_level === "high" ? "alert-card-crimson" : "alert-card-amber") }, [
            el("div", { class: "alert-card-top" }, [
              el("strong", { class: "ledger-title", text: d.merchant }),
              el("span", { class: "pill " + (d.risk_level === "high" ? "pill-crimson" : "pill-amber"), text: d.risk_label }),
            ]),
            el("div", { class: "alert-card-top" }, [
              el("span", { class: "ledger-sub mono-num", text: d.date_first + " → " + d.date_second }),
              el("span", { class: "ledger-amount mono-num text-crimson", text: d.amount_fmt }),
            ]),
            el("p", { class: "alert-card-desc", text: d.description }),
          ])
        );
      });
    }

    /* Anomalies */
    var anomList = byId("anomalies-list");
    clearEl(anomList);
    if (rep.anomalies.alerts.length === 0) {
      anomList.appendChild(el("p", { class: "muted-copy", text: "No unusual-spend spikes above 2.5× category median." }));
    } else {
      rep.anomalies.alerts.forEach(function (a) {
        anomList.appendChild(
          el("div", { class: "alert-card alert-card-amber" }, [
            el("div", { class: "alert-card-top" }, [
              el("strong", { class: "ledger-title", text: a.merchant }),
              el("span", { class: "pill pill-amber mono-num", text: a.multiplier + "×" }),
            ]),
            el("div", { class: "alert-card-top" }, [
              el("span", { class: "ledger-sub mono-num", text: a.txn_date + " · " + a.account_label }),
              el("span", { class: "ledger-amount mono-num", text: a.amount_fmt }),
            ]),
            el("p", { class: "alert-card-desc", text: a.explanation }),
          ])
        );
      });
    }

    /* Price Hikes */
    var hikeList = byId("hikes-list");
    clearEl(hikeList);
    if (rep.price_hikes.length === 0) {
      hikeList.appendChild(el("p", { class: "muted-copy", text: "No subscription price hikes (>2%) detected." }));
    } else {
      rep.price_hikes.forEach(function (h) {
        hikeList.appendChild(
          el("div", { class: "alert-card alert-card-crimson" }, [
            el("div", { class: "alert-card-top" }, [
              el("strong", { class: "ledger-title", text: h.merchant }),
              el("span", { class: "pill pill-crimson mono-num", text: "+" + h.price_hike_pct + "%" }),
            ]),
            el("p", {
              class: "alert-card-desc mono-num",
              text: h.previous_avg_fmt + " → " + h.latest_amount_fmt + " (" + h.price_hike_delta_fmt + "/cycle)",
            }),
          ])
        );
      });
    }

    renderTransactionLedger();
  }

  function renderTransactionLedger() {
    var rep = state.report;
    var query = state.txnSearch.trim().toLowerCase();
    var flag = state.txnFlagFilter;
    var list = byId("txn-list");
    clearEl(list);

    var filtered = rep.annotated_transactions.filter(function (t) {
      if (flag === "personal" && (t.is_transfer || t.is_reimbursable)) return false;
      if (flag === "reimbursable" && !t.is_reimbursable) return false;
      if (flag === "transfer" && !t.is_transfer) return false;
      if (query) {
        var hay = (
          String(t.merchant || "") +
          " " +
          String(t.description || "") +
          " " +
          String(t.account_label || "") +
          " " +
          String(t.category || "")
        ).toLowerCase();
        if (hay.indexOf(query) === -1) return false;
      }
      return true;
    });

    byId("txn-count-sub").textContent =
      "Showing " + String(filtered.length) + " of " + String(rep.annotated_transactions.length) + " transactions";

    if (filtered.length === 0) {
      list.appendChild(el("p", { class: "muted-copy", text: "No matching transactions." }));
      return;
    }

    var accountOptions = Array.from(
      new Set(
        rep.accounts.concat(["Main Checking", "Rewards Credit Card", "Savings Vault", "Cash Wallet", "Main Account"])
      )
    ).sort();

    var cap = filtered.slice(0, 120);
    cap.forEach(function (t) {
      var amtStr = F.formatMinor(t.amount_minor, rep.currency);
      var isCredit = t.direction === "credit";
      var amtCls = isCredit ? "text-emerald" : "text-crimson";
      var signedDisplay = (isCredit ? "+" : "−") + amtStr;

      var acctSel = el("select", {
        class: "inline-acct-select",
        "aria-label": "Account for " + t.merchant,
      });
      accountOptions.forEach(function (ac) {
        acctSel.appendChild(el("option", { value: ac, text: ac }));
      });
      acctSel.value = t.account_label;
      acctSel.addEventListener("change", function () {
        handleTxnPatch(t.id, { account_label: acctSel.value }, "Account updated to " + acctSel.value);
      });

      var rmbBtn = el("button", {
        type: "button",
        class: "inline-pill-btn" + (t.is_reimbursable ? " is-on-amber" : ""),
        "aria-pressed": t.is_reimbursable ? "true" : "false",
        text: t.is_reimbursable ? "Reimbursable ✓" : "Reimbursable",
      });
      rmbBtn.addEventListener("click", function () {
        handleTxnPatch(
          t.id,
          { is_reimbursable: !t.is_reimbursable },
          !t.is_reimbursable ? "Marked reimbursable" : "Included in personal spend"
        );
      });

      var trfBtn = el("button", {
        type: "button",
        class: "inline-pill-btn" + (t.is_transfer ? " is-on-teal" : ""),
        "aria-pressed": t.is_transfer ? "true" : "false",
        text: t.is_transfer ? "Transfer ✓" : "Transfer",
      });
      trfBtn.addEventListener("click", function () {
        handleTxnPatch(
          t.id,
          { is_transfer: !t.is_transfer },
          !t.is_transfer ? "Marked self-transfer" : "Unmarked self-transfer"
        );
      });

      list.appendChild(
        el("article", { class: "txn-card" }, [
          el("div", { class: "txn-head" }, [
            el("div", { class: "txn-info" }, [
              el("div", { class: "txn-merchant", text: t.merchant }),
              el("div", { class: "txn-narration", text: t.description }),
            ]),
            el("div", { class: "txn-amt-col" }, [
              el("div", { class: "txn-amount mono-num " + amtCls, text: signedDisplay }),
              el("div", { class: "txn-date mono-num", text: t.txn_date }),
            ]),
          ]),
          el("div", { class: "txn-controls" }, [
            el("span", { class: "pill pill-cat-" + (F.CATEGORY_SLUGS[t.category] || "other"), text: t.category }),
            acctSel,
            rmbBtn,
            trfBtn,
          ]),
        ])
      );
    });

    if (filtered.length > cap.length) {
      list.appendChild(
        el("p", {
          class: "muted-copy mt-8",
          text: "Showing first " + String(cap.length) + " rows. Narrow your search to inspect more.",
        })
      );
    }
  }

  /* ------------------------------------------------------------------------
   * State Actions & Persistence
   * ------------------------------------------------------------------------ */

  async function reloadFromStore() {
    var data = await Store.loadAllData();
    state.engine = data.engine;
    state.currency = data.currency;
    state.transactions = data.transactions;
    state.imports = data.imports;
    state.subscriptionStates = data.subscriptionStates;
    computeAndRender();
  }

  async function handleCurrencyChange(nextCode) {
    try {
      state.currency = await Store.setCurrency(nextCode);
      computeAndRender();
      showToast("Currency filter: " + state.currency + " (no conversion)");
    } catch (_err) {
      showToast("Could not save currency setting");
    }
  }

  async function handleLoadDemo() {
    if (state.transactions.length && !window.confirm("Demo data is fictional. Loading it will mix it with existing records. Continue?")) return;
    try {
      var bundle = F.generateDemoBundle(state.currency);
      var totalInserted = 0;
      var totalDups = 0;
      for (var i = 0; i < bundle.length; i += 1) {
        var item = bundle[i];
        var res = await Store.importDrafts(item.drafts, {
          filename: item.filename,
          file_type: "demo",
          currency: state.currency,
          account_label: item.account,
          skipped_rows: 0,
        });
        totalInserted += res.inserted_rows;
        totalDups += res.duplicate_rows;
      }
      await reloadFromStore();
      var msg =
        totalInserted > 0
          ? "Loaded " + String(totalInserted) + " demo transactions" + (totalDups ? " (" + String(totalDups) + " dup skipped)" : "")
          : "Demo data already loaded (" + String(totalDups) + " duplicates skipped)";
      showImportFeedback(msg, "strip-success");
      showToast(msg);
      switchTab("overview");
    } catch (_err) {
      showToast("Failed to load demo data");
    }
  }

  function showImportFeedback(message, toneClass) {
    var box = byId("import-feedback");
    if (!box) return;
    box.className = "strip mt-12 " + (toneClass || "strip-success");
    box.textContent = message;
    setHidden(box, false);
  }

  async function handleCsvFile(file) {
    if (!file) return;
    try {
      var acctInput = byId("import-account-input");
      var acctLabel = F.sanitizeAccountLabel(acctInput ? acctInput.value : "Main Checking");
      var text = await file.text();
      var parsed = F.parseCsvText(text, state.currency, acctLabel);
      if (parsed.transactions.length === 0) {
        var warn = parsed.warnings[0] || "No valid transactions detected in file.";
        showImportFeedback(warn, "strip-error");
        showToast("Import skipped — check CSV headers");
        return;
      }
      var res = await Store.importDrafts(parsed.transactions, {
        filename: file.name,
        file_type: "csv",
        currency: parsed.detected_currency,
        account_label: acctLabel,
        skipped_rows: parsed.skipped_rows,
      });
      await reloadFromStore();
      var msg =
        "Imported " +
        String(res.inserted_rows) +
        " row(s) into " +
        acctLabel +
        " · " +
        String(res.duplicate_rows) +
        " duplicate(s) skipped · " +
        String(res.skipped_rows) +
        " ignored.";
      if (res.unreferenced_duplicates) {
        msg += " Review " + res.unreferenced_duplicates + " matches without bank IDs against the statement.";
      }
      showImportFeedback(msg, "strip-success");
      showToast("Imported " + String(res.inserted_rows) + " row(s)");
    } catch (_err) {
      showImportFeedback("Could not read CSV file. Please export a plain UTF-8 CSV.", "strip-error");
      showToast("CSV import error");
    }
  }

  async function handleTxnPatch(txnId, patch, toastMsg) {
    try {
      await Store.updateTransaction(txnId, patch);
      await reloadFromStore();
      showToast(toastMsg);
    } catch (_err) {
      showToast("Could not update transaction");
    }
  }

  async function handleSubStatusChange(merchantKey, status) {
    try {
      await Store.setSubscriptionState(state.currency.toLowerCase() + "|" + merchantKey, status, "");
      await reloadFromStore();
      showToast("Subscription marked " + status);
    } catch (_err) {
      showToast("Could not update subscription");
    }
  }

  async function handleWipeAll() {
    try {
      await Store.clearAllData();
      state.monthFilter = "";
      state.accountFilter = "";
      await reloadFromStore();
      closeWipeModal();
      showImportFeedback("All local device data wiped cleanly.", "strip-info");
      showToast("Local data wiped");
    } catch (_err) {
      showToast("Failed to wipe data");
    }
  }

  function triggerDownload(content, filename, mimeType) {
    var blob = new Blob([content], { type: mimeType });
    var url = URL.createObjectURL(blob);
    var link = el("a", { href: url, download: filename, class: "sr-only" });
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 1000);
  }

  function registerServiceWorker() {
    // APK assets are bundled. Do not register a browser SW in Capacitor:
    // it can serve stale code after updates or interfere with offline launch.
    // Unregister the legacy worker only; preserve IndexedDB/localStorage and records.
    var native = Boolean(window.Capacitor &&
      typeof window.Capacitor.isNativePlatform === "function" &&
      window.Capacitor.isNativePlatform());
    if (native) {
      if ("serviceWorker" in navigator) {
        navigator.serviceWorker.getRegistrations()
          .then(registrations => Promise.all(registrations.map(reg => reg.unregister())))
          .catch(() => {});
      }
      return;
    }

    if ("serviceWorker" in navigator) {
      try {
        navigator.serviceWorker.register("./sw.js", { scope: "./" }).then(window.observeReleaseUpdate).catch(function () {});
      } catch (_err) {
        /* Ignore SW registration errors on restricted hosts */
      }
    }
  }

  /* ------------------------------------------------------------------------
   * Event Wiring & Init
   * ------------------------------------------------------------------------ */

  function bindEvents() {
    document.querySelectorAll(".nav-tab").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchTab(btn.getAttribute("data-tab"));
      });
    });

    byId("currency-select").addEventListener("change", function (e) {
      handleCurrencyChange(e.target.value);
    });
    byId("import-currency-select").addEventListener("change", function (e) {
      handleCurrencyChange(e.target.value);
    });

    byId("overview-month").addEventListener("change", function (e) {
      state.monthFilter = e.target.value;
      computeAndRender();
    });
    byId("overview-account").addEventListener("change", function (e) {
      state.accountFilter = e.target.value;
      computeAndRender();
    });
    byId("toggle-reimbursable").addEventListener("change", function (e) {
      state.includeReimbursable = Boolean(e.target.checked);
      computeAndRender();
    });

    byId("btn-empty-demo").addEventListener("click", handleLoadDemo);
    byId("btn-load-demo").addEventListener("click", handleLoadDemo);
    byId("btn-empty-import").addEventListener("click", function () { switchTab("import"); });
    byId("btn-jump-alerts").addEventListener("click", function () { switchTab("alerts"); });

    /* Search & flag filter chips */
    byId("txn-search").addEventListener("input", function (e) {
      state.txnSearch = e.target.value || "";
      renderTransactionLedger();
    });
    document.querySelectorAll(".chip-btn[data-flag]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        state.txnFlagFilter = chip.getAttribute("data-flag") || "all";
        document.querySelectorAll(".chip-btn[data-flag]").forEach(function (other) {
          other.classList.toggle("is-active", other === chip);
        });
        renderTransactionLedger();
      });
    });

    /* CSV picker & drag-drop */
    var fileInput = byId("csv-file-input");
    byId("btn-pick-csv").addEventListener("click", function (e) {
      e.stopPropagation();
      fileInput.click();
    });
    var dropzone = byId("dropzone");
    dropzone.addEventListener("click", function () { fileInput.click(); });
    dropzone.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    });
    ["dragenter", "dragover"].forEach(function (evName) {
      dropzone.addEventListener(evName, function (e) {
        e.preventDefault();
        dropzone.classList.add("is-dragover");
      });
    });
    ["dragleave", "drop"].forEach(function (evName) {
      dropzone.addEventListener(evName, function (e) {
        e.preventDefault();
        dropzone.classList.remove("is-dragover");
      });
    });
    dropzone.addEventListener("drop", function (e) {
      var files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length > 0) handleCsvFile(files[0]);
    });
    fileInput.addEventListener("change", function () {
      if (fileInput.files && fileInput.files.length > 0) {
        handleCsvFile(fileInput.files[0]);
        fileInput.value = "";
      }
    });

    /* Formula-safe CSV & JSON exports */
    byId("btn-export-csv").addEventListener("click", function () {
      var csv = F.exportTransactionsCsv(state.transactions);
      triggerDownload(csv, "subguard-transactions.csv", "text/csv;charset=utf-8");
      showToast("Exported formula-safe CSV");
    });
    byId("btn-export-json").addEventListener("click", function () {
      var json = F.exportReportJson(state.report);
      triggerDownload(json, "subguard-report.json", "application/json;charset=utf-8");
      showToast("Exported exact-decimal JSON");
    });

    /* Recovery snapshots are distinct from analysis exports. */
    function backupFeedback(message, tone) {
      var box = byId("backup-feedback");
      box.className = "strip mt-12 " + tone;
      box.textContent = message;
      setHidden(box, false);
    }
    byId("btn-export-backup").addEventListener("click", async function () {
      if (!window.confirm("This recovery backup is unencrypted and contains financial records. Store privately. Export now?")) return;
      this.disabled = true;
      try {
        var backup = await Store.exportBackup();
        triggerDownload(backup, "subguard-recovery.json", "application/json;charset=utf-8");
        backupFeedback("Recovery backup exported. Keep it safe for an empty device.", "strip-success");
      } catch (err) {
        backupFeedback(err.message || "Could not export recovery backup.", "strip-error");
      } finally { this.disabled = false; }
    });
    byId("btn-pick-backup").addEventListener("click", function () { byId("backup-file-input").click(); });
    byId("backup-file-input").addEventListener("change", async function () {
      var file = this.files[0];
      this.value = "";
      if (!file) return;
      var btn = byId("btn-pick-backup"); btn.disabled = true;
      try {
        if (file.size > Store.MAX_BACKUP_BYTES) throw new Error("Recovery file exceeds 16 MiB.");
        var text = await file.text();
        var preview = await Store.inspectBackup(text);
        if (!window.confirm("Verified recovery file: " + preview.transactions.length + " transactions, " + preview.imports.length + " imports. Restore only into an empty ledger? Existing data will never be overwritten.")) return;
        var count = await Store.restoreBackup(text);
        await reloadFromStore();
        backupFeedback("Restored " + count + " transactions, including import history and subscription choices.", "strip-success");
      } catch (err) {
        backupFeedback(err.message || "Recovery failed; existing data was not changed.", "strip-error");
      } finally { btn.disabled = false; }
    });

    /* Wipe Data modal */
    byId("btn-open-wipe").addEventListener("click", function (e) { openWipeModal(e.currentTarget); });
    byId("btn-cancel-wipe").addEventListener("click", closeWipeModal);
    byId("btn-confirm-wipe").addEventListener("click", handleWipeAll);
    byId("wipe-modal").addEventListener("click", function (e) {
      if (e.target === byId("wipe-modal")) closeWipeModal();
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !byId("wipe-modal").classList.contains("is-hidden")) {
        closeWipeModal();
      }
    });

    /* PWA Install Prompt */
    window.addEventListener("beforeinstallprompt", function (e) {
      e.preventDefault();
      state.deferredInstallPrompt = e;
      setHidden(byId("btn-install-pwa"), false);
    });
    window.addEventListener("appinstalled", function () {
      state.deferredInstallPrompt = null;
      setHidden(byId("btn-install-pwa"), true);
      showToast("SubGuard installed");
    });
    byId("btn-install-pwa").addEventListener("click", async function () {
      if (!state.deferredInstallPrompt) return;
      state.deferredInstallPrompt.prompt();
      try { await state.deferredInstallPrompt.userChoice; } catch (_e) {}
      state.deferredInstallPrompt = null;
      setHidden(byId("btn-install-pwa"), true);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindEvents();
    registerServiceWorker();
    reloadFromStore().catch(function () {
      showToast("Local storage could not be read; existing data preserved. Do not clear app data.");
    });
  });
})();
