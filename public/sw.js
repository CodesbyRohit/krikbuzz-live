const version = "score-v1";
self.oninstall = (e) =>
  e.waitUntil(
    caches
      .open(version)
      .then((c) => c.addAll(["/", "/ground.svg", "/app.js", "/manifest.json"])),
  );
self.onfetch = (e) => {
  if (!new URL(e.request.url).pathname.startsWith("/api/"))
    e.respondWith(caches.match(e.request).then((r) => r || fetch(e.request)));
};
