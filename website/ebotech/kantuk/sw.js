// Offline cache for the drowsiness test page. Video never leaves the phone.
const C = "kantuk-v1";
const FILES = ["./", "./index.html", "./vision_bundle.mjs", "./face_landmarker.task", "./wasm/vision_wasm_internal.js", "./wasm/vision_wasm_internal.wasm", "./manifest.webmanifest", "./icon.svg"];
self.addEventListener("install", e => { e.waitUntil(caches.open(C).then(c => c.addAll(FILES)).then(() => self.skipWaiting())); });
self.addEventListener("activate", e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== C).map(k => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener("fetch", e => {
  if (e.request.method !== "GET") return;
  e.respondWith(caches.match(e.request, { ignoreSearch: true }).then(r => r || fetch(e.request)));
});
