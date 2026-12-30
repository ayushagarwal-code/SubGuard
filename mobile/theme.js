"use strict";

/* SubGuard Mobile v1.2.3 — Same-origin CSP-strict theme loader (zero FOUC, zero inline JS). */

(function () {
  var STORAGE_KEY = "subguard-theme";
  var DEFAULT_THEME = "light";
  var LIGHT_BG = "#fafaf8";
  var DARK_BG = "#101114";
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

  function syncMetaThemeColor(theme) {
    var meta = document.getElementById("meta-theme-color");
    if (meta) {
      meta.setAttribute("content", theme === "dark" ? DARK_BG : LIGHT_BG);
    }
  }

  function syncToggleButtons(theme) {
    var isDark = theme === "dark";
    var topBtn = document.getElementById("btn-theme-toggle");
    if (topBtn) {
      topBtn.setAttribute("aria-pressed", isDark ? "true" : "false");
      topBtn.setAttribute("aria-label", isDark ? "Switch to light theme" : "Switch to dark theme");
    }
    var importBtn = document.getElementById("btn-import-theme");
    if (importBtn) {
      importBtn.setAttribute("aria-pressed", isDark ? "true" : "false");
      importBtn.textContent = isDark ? "Dark (True Charcoal)" : "Light (Warm Ivory)";
    }
  }

  function applyTheme(theme, persist, animate) {
    var next = theme === "dark" ? "dark" : "light";
    if (animate) {
      root.classList.add("theme-transitioning");
      if (transitionTimer) window.clearTimeout(transitionTimer);
      transitionTimer = window.setTimeout(function () {
        root.classList.remove("theme-transitioning");
        transitionTimer = null;
      }, 260);
    }
    root.setAttribute("data-theme", next);
    if (persist) {
      try {
        window.localStorage.setItem(STORAGE_KEY, next);
      } catch (_err) {
        /* Ignore quota or restricted storage errors. */
      }
    }
    syncMetaThemeColor(next);
    syncToggleButtons(next);
    return next;
  }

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
    var cur = window.SubGuardTheme.get();
    syncMetaThemeColor(cur);
    syncToggleButtons(cur);

    var topBtn = document.getElementById("btn-theme-toggle");
    if (topBtn) {
      topBtn.addEventListener("click", function () {
        window.SubGuardTheme.toggle();
      });
    }
    var importBtn = document.getElementById("btn-import-theme");
    if (importBtn) {
      importBtn.addEventListener("click", function () {
        window.SubGuardTheme.toggle();
      });
    }
  });
})();
