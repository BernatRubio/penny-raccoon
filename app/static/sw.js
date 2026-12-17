// Keeps the app's own files (font, styles, scripts, icons) cached so it opens fast.
// Pages and product data always come from the network: prices must be live.
const CACHE = "penny-static-v1";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || !url.pathname.startsWith("/static/")) return;
  e.respondWith(
    caches.open(CACHE).then(async (cache) => {
      const hit = await cache.match(e.request);
      const fresh = fetch(e.request).then((res) => (res.ok && cache.put(e.request, res.clone()), res));
      return hit || fresh; // stale-while-revalidate
    }),
  );
});
