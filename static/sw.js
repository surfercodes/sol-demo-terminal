const CACHE = 'sol-demo-shell-v53';
const SHELL = ['/static/css/styles.css','/static/css/v2.css','/static/css/v3.css','/static/css/v4.css','/static/css/v5.css','/static/js/common.js','/static/js/pnl-card.js','/static/js/motion.js','/static/icons/icon-192.png'];
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Dynamic pages and API responses always go to the network; never cache balances or quotes.
  if (url.pathname.startsWith('/api/') || url.pathname === '/sw.js' || req.mode === 'navigate') return;
  if (!url.pathname.startsWith('/static/')) return;
  // Audio is fetched as an ArrayBuffer / with byte-range requests; the worker must not answer those
  // with a full cached 200 (iOS Safari rejects it). The browser's HTTP cache handles these files.
  if (url.pathname.startsWith('/static/sounds/') || req.headers.has('range')) return;
  event.respondWith(caches.match(req).then(hit => hit || fetch(req).then(res => {
    if (res.ok) { const copy = res.clone(); caches.open(CACHE).then(cache => cache.put(req, copy)); }
    return res;
  })));
});
