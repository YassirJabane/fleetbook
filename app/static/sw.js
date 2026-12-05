const CACHE_NAME = "fleetbook-static-v10";
const STATIC_ASSETS = [
  "/",
  "/manifest.json",
  "/static/css/app.css?v=10",
  "/static/js/vendor/alpine.min.js",
  "/static/js/vendor/chart.umd.min.js",
  "/static/js/icons.js?v=10",
  "/static/js/media.js?v=10",
  "/static/js/db.js?v=10",
  "/static/js/api.js?v=10",
  "/static/js/sync.js?v=10",
  "/static/js/app.js?v=10",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/icons/fleetbook-banner.png?v=6",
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

  // File applicativi CSS/JS (non vendor): network-first per ricevere subito gli aggiornamenti
  const isAppCode =
    url.pathname.startsWith("/static/css/") ||
    (url.pathname.startsWith("/static/js/") && !url.pathname.startsWith("/static/js/vendor/"));

  if (isAppCode) {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp && resp.ok) {
            const copy = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return resp;
        })
        .catch(() => caches.match(req))
    );
    return;
  }

  // Vendor e icone: cache-first con aggiornamento in background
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
