self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", (event) => {
  const payload = event.data ? event.data.json() : { title: "AlphaLynx 实时告警", body: "点击查看详情", url: "/dashboard" };
  event.waitUntil(
    self.registration.showNotification(payload.title || "AlphaLynx · 灵犀", {
      body: payload.body || "",
      icon: "/icon.svg",
      data: { url: payload.url || "/dashboard" },
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const targetUrl = (event.notification.data && event.notification.data.url) || "/dashboard";
  event.waitUntil(self.clients.openWindow(targetUrl));
});
