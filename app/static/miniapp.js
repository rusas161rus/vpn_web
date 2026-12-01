/* Вход из Telegram Mini App: initData проверяется на сервере. */
(function () {
  "use strict";

  var app = window.Telegram && window.Telegram.WebApp;
  if (!app || !app.initData) {
    window.location.replace("/login");
    return;
  }

  app.ready();
  app.expand();

  fetch("/api/v1/auth/miniapp", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify({ init_data: app.initData })
  })
    .then(function (response) {
      if (!response.ok) {
        throw new Error("login failed: " + response.status);
      }
      window.location.replace("/cabinet");
    })
    .catch(function () {
      window.location.replace("/login");
    });
})();
