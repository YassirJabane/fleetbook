const CACHE_NAME = "scu-logbook-static-v1";
const STATIC_ASSETS = [
  "/",
  "/manifest.json",
  "/static/css/app.css",
  "/static/js/vendor/alpine.min.js",
  "/static/js/vendor/chart.umd.min.js",
  "/static/js/icons.js",
  "/static/js/media.js",
  "/static/js/db.js",
  "/static/js/api.js",
  "/static/js/sync.js",
  "/static/js/app.js",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/icons/favicon.svg"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);

  // Non cachare mai le API o i media privati autenticati nel Service Worker HTTP cache
  if (url.pathname.startsWith("/api/") || url.pathname === "/health") {
    return;
  }

  // Asset statici: cache-first con aggiornamento in background
  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.json") {
    event.respondWith(
      caches.match(req).then((cached) => {
        const networkFetch = fetch(req).then((resp) => {
          if (resp && resp.ok) {
            const copy = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return resp;
        }).catch(() => cached);
        return cached || networkFetch;
      })
    );
    return;
  }

  // Navigazione shell HTML: network-first con fallback alla shell cachata
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req).catch(() => caches.match("/"))
    );
  }
});
