"use strict";

/* SubGuard v1.2.5 — Same-origin CSP-strict theme loader (zero FOUC, zero inline JS). */

(function () {
  var STORAGE_KEY = "subguard-theme";
  var DEFAULT_THEME = "light";
  var root = document.documentElement;
  var transitionTimer = null;

  function readStoredTheme() {
    try {
      var val = window.localStorage.getItem(STORAGE_KEY);
      if (val === "light" || val === "dark") {
        return val;
      }
    } catch (_err) {
      /* Storage may be unavailable in restricted contexts. */
    }
    return DEFAULT_THEME;
  }

  function applyTheme(theme, persist, animate) {
    var next = theme === "dark" ? "dark" : "light";
    if (animate) {
      root.classList.add("theme-transitioning");
      if (transitionTimer) window.clearTimeout(transitionTimer);
      transitionTimer = window.setTimeout(function () {
        root.classList.remove("theme-transitioning");
        transitionTimer = null;
      }, 280);
    }
    root.setAttribute("data-theme", next);
    if (persist) {
      try {
        window.localStorage.setItem(STORAGE_KEY, next);
      } catch (_err) {
        /* Ignore storage quota or sandbox restrictions. */
      }
    }
    syncToggleButton(next);
    return next;
  }

  function syncToggleButton(theme) {
    var btn = document.getElementById("btn-theme-toggle");
    if (!btn) return;
    var isDark = theme === "dark";
    btn.setAttribute("aria-pressed", isDark ? "true" : "false");
    btn.setAttribute("aria-label", isDark ? "Switch to light theme" : "Switch to dark theme");
    btn.setAttribute("title", isDark ? "Switch to Warm Ivory Light" : "Switch to True Charcoal Dark");
  }

  /* Apply immediately before body paints to prevent FOUC. */
  applyTheme(readStoredTheme(), false, false);

  window.SubGuardTheme = {
    get: function () {
      return root.getAttribute("data-theme") === "dark" ? "dark" : "light";
    },
    set: function (theme) {
      return applyTheme(theme, true, true);
    },
    toggle: function () {
      var current = root.getAttribute("data-theme") === "dark" ? "dark" : "light";
      return applyTheme(current === "dark" ? "light" : "dark", true, true);
    },
  };

  document.addEventListener("DOMContentLoaded", function () {
    syncToggleButton(window.SubGuardTheme.get());
    var btn = document.getElementById("btn-theme-toggle");
    if (btn) {
      btn.addEventListener("click", function () {
        window.SubGuardTheme.toggle();
      });
    }
  });
})();
