/* Вход из Telegram Mini App: initData проверяется на сервере,
   согласие с документами спрашиваем до выдачи сессии. */
(function () {
  "use strict";

  var app = window.Telegram && window.Telegram.WebApp;
  if (!app || !app.initData) {
    window.location.replace("/login");
    return;
  }

  var splash = document.getElementById("splash");
  var consent = document.getElementById("consent");
  var dataBox = document.getElementById("consent-data");
  var termsBox = document.getElementById("consent-terms");
  var submit = document.getElementById("consent-submit");
  var error = document.getElementById("consent-error");

  app.ready();
  app.expand();

  function login(consentGiven) {
    return fetch("/api/v1/auth/miniapp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ init_data: app.initData, consent: consentGiven })
    });
  }

  function showConsent() {
    splash.hidden = true;
    consent.hidden = false;
  }

  function update() {
    var both = dataBox.checked && termsBox.checked;
    submit.disabled = !both;
    submit.textContent = both ? "Продолжить" : "Отметьте оба пункта";
  }

  dataBox.addEventListener("change", update);
  termsBox.addEventListener("change", update);
  update();

  submit.addEventListener("click", function () {
    error.hidden = true;
    submit.disabled = true;
    login(true)
      .then(function (response) {
        if (response.ok) {
          window.location.replace("/cabinet");
          return;
        }
        throw new Error("consent failed: " + response.status);
      })
      .catch(function () {
        error.hidden = false;
        update();
      });
  });

  login(false)
    .then(function (response) {
      if (response.ok) {
        window.location.replace("/cabinet");
        return;
      }
      if (response.status === 403) {
        showConsent();
        return;
      }
      window.location.replace("/login");
    })
    .catch(function () {
      window.location.replace("/login");
    });
})();
