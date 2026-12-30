"use strict";

/* SubGuard Mobile v1.2.5 — 100% offline cache-first service worker. */

const CACHE_NAME = "subguard-mobile-v1.2.5-r1-g1";
const PRECACHE_ASSETS = [
  "./",
  "./index.html",
  "./styles.css",
  "./guide.css",
  "./guide.js",
  "./theme.js",
  "./finance.js",
  "./store.js",
  "./app.js",
  "./release-update.js",
  "./manifest.webmanifest",
  "./icons/icon.svg",
  "./icons/icon-192.png",
  "./icons/icon-512.png",
  "./icons/icon-maskable.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(PRECACHE_ASSETS))

  );
});

self.addEventListener("message", (event) => {
  if (!event.data || event.data.type !== "ACTIVATE_UPDATE" || !event.source?.url) return;
  const source = new URL(event.source.url);
  if (source.origin === SCOPE_URL.origin && source.pathname.startsWith(SCOPE_URL.pathname)) self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key.startsWith("subguard-mobile-") && key !== CACHE_NAME)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

const SCOPE_URL = new URL(self.registration.scope);
const ALLOWED_ASSET_PATHS = new Set(PRECACHE_ASSETS.map(asset => new URL(asset, SCOPE_URL).pathname));

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  // Never cache other portfolio apps, private LAN API results or external URLs.
  if (url.origin !== SCOPE_URL.origin || !ALLOWED_ASSET_PATHS.has(url.pathname)) return;
  event.respondWith(caches.open(CACHE_NAME).then(async (cache) => {
    const cached = await cache.match(req, {ignoreSearch: true});
    if (cached) return cached;
    try {
      const response = await fetch(req);
      if (response && response.status === 200 && response.type === "basic") {
        await cache.put(req, response.clone()).catch(() => {});
      }
      return response;
    } catch (_err) {
      if (req.mode === "navigate") {
        const index = await cache.match(new URL("./index.html", SCOPE_URL).href);
        if (index) return index;
      }
      return new Response("Offline — resource not cached.", {status: 503});
    }
  }));
});
