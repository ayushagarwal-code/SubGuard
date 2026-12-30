"use strict";
(function () {
  const native = Boolean(window.Capacitor && typeof window.Capacitor.isNativePlatform === "function"
    && window.Capacitor.isNativePlatform());
  const link = document.getElementById("official-update-link");
  // Capacitor's normal external navigation delegate opens unallowlisted HTTPS
  // origins in the system browser. Do not open or load remote sites in WebView.
  if (native && link) link.removeAttribute("target");
  const button = document.getElementById("apply-pwa-update");
  let observed = null;
  let requested = false;
  window.observeReleaseUpdate = function (reg) {
    if (native || !button || !("serviceWorker" in navigator) || !reg || observed === reg) return;
    observed = reg;
    const show = () => { button.hidden = !(reg.waiting && navigator.serviceWorker.controller); };
    const observeWorker = (worker) => {
      if (!worker) return;
      worker.addEventListener("statechange", show);
      show();
    };
    show();
    observeWorker(reg.installing);
    reg.addEventListener("updatefound", () => observeWorker(reg.installing));
    button.addEventListener("click", () => {
      if (!reg.waiting) { show(); return; }
      if (!window.confirm("Save or finish any work first. Apply the available update and reload this app now?")) return;
      requested = true;
      button.disabled = true;
      reg.waiting.postMessage({ type: "ACTIVATE_UPDATE" });
    });
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      // A background update or another tab must never force-reload this tab.
      if (requested) { requested = false; window.location.reload(); }
    });
  };
})();
