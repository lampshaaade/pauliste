// Minimal service worker: required for installability and the share target.
// No caching: the party only makes sense online.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
