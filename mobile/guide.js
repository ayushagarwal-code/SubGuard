/* Same-origin in-app How to Use Guide (pure DOM, zero inline HTML/styles). */
(function () {
  "use strict";
  var GUIDE = {
  "app": "SubGuard",
  "subtitle": "Spot forgotten subscriptions, renewals, and price hikes early.",
  "steps": [
    "Import a bank statement CSV to detect recurring payments. Desktop also supports PDF.",
    "Choose a currency filter to view only transactions in that currency; no conversion occurs.",
    "Review upcoming renewals and overlap warnings once a month."
  ],
  "tips": [
    "Use a separate reminder for trials not yet charged; this app detects renewals from imported statements.",
    "Watch for overlapping apps doing the same job.",
    "Export CSV and report JSON for your records; they are not a full-state backup."
  ],
  "safety": "100% offline — your spending records stay strictly on your own device."
};

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function helpIcon() {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.75");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "ag-icon");
    var c = document.createElementNS(ns, "circle");
    c.setAttribute("cx", "12");
    c.setAttribute("cy", "12");
    c.setAttribute("r", "10");
    var p = document.createElementNS(ns, "path");
    p.setAttribute("d", "M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3");
    var dot = document.createElementNS(ns, "path");
    dot.setAttribute("d", "M12 17h.01");
    svg.appendChild(c);
    svg.appendChild(p);
    svg.appendChild(dot);
    return svg;
  }

  function mount() {
    if (document.getElementById("ag-guide-trigger")) return;

    var btn = el("button", "ag-trigger");
    btn.id = "ag-guide-trigger";
    btn.type = "button";
    btn.setAttribute("aria-label", "How to use " + GUIDE.app);
    btn.setAttribute("title", "How to use " + GUIDE.app);
    btn.appendChild(helpIcon());
    btn.appendChild(el("span", "ag-trigger-label", "Guide"));

    var dlg = el("dialog", "ag-dialog");
    dlg.id = "ag-guide-dialog";
    dlg.setAttribute("aria-labelledby", "ag-guide-title");

    var head = el("div", "ag-head");
    var hWrap = el("div");
    var title = el("h2", "ag-title", "How to Use " + GUIDE.app);
    title.id = "ag-guide-title";
    hWrap.appendChild(title);
    hWrap.appendChild(el("p", "ag-sub", GUIDE.subtitle));
    var xBtn = el("button", "ag-close", "\u00d7");
    xBtn.type = "button";
    xBtn.setAttribute("aria-label", "Close guide");
    head.appendChild(hWrap);
    head.appendChild(xBtn);

    var body = el("div", "ag-body");
    body.appendChild(el("h3", "ag-sec-title", "3 Easy Steps"));
    var ol = el("ol", "ag-steps");
    GUIDE.steps.forEach(function (step, idx) {
      var li = el("li", "ag-step");
      li.appendChild(el("span", "ag-num", String(idx + 1)));
      li.appendChild(el("span", "", step));
      ol.appendChild(li);
    });
    body.appendChild(ol);

    body.appendChild(el("h3", "ag-sec-title", "Best Tips"));
    var ul = el("ul", "ag-tips");
    GUIDE.tips.forEach(function (tip) {
      ul.appendChild(el("li", "", tip));
    });
    body.appendChild(ul);

    body.appendChild(el("div", "ag-note", GUIDE.safety));

    var foot = el("div", "ag-foot");
    var done = el("button", "ag-done", "Got it");
    done.type = "button";
    foot.appendChild(done);

    dlg.appendChild(head);
    dlg.appendChild(body);
    dlg.appendChild(foot);

    function openDlg() {
      if (typeof dlg.showModal === "function") {
        if (!dlg.open) dlg.showModal();
      } else {
        dlg.setAttribute("open", "");
      }
      done.focus();
    }
    function closeDlg() {
      if (typeof dlg.close === "function" && dlg.open) {
        dlg.close();
      } else {
        dlg.removeAttribute("open");
      }
      btn.focus();
    }

    btn.addEventListener("click", openDlg);
    xBtn.addEventListener("click", closeDlg);
    done.addEventListener("click", closeDlg);
    dlg.addEventListener("click", function (ev) {
      if (ev.target === dlg) closeDlg();
    });
    dlg.addEventListener("cancel", function (ev) {
      ev.preventDefault();
      closeDlg();
    });

    document.body.appendChild(btn);
    document.body.appendChild(dlg);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount);
  } else {
    mount();
  }
})();
