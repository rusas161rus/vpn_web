/* Вход через Telegram: создаём сессию, открываем бота и ждём подтверждения.
   Скрипт внешний, потому что CSP из app/main.py запрещает inline-скрипты. */
(function () {
  "use strict";

  var root = document.querySelector("[data-login]");
  if (!root) {
    return;
  }

  var button = root.querySelector("[data-login-button]");
  var link = root.querySelector("[data-login-link]");
  var status = root.querySelector("[data-login-status]");
  if (!button || !status) {
    return;
  }

  var POLL_INTERVAL_MS = 2000;

  function say(text, kind) {
    status.textContent = text;
    status.hidden = false;
    status.classList.toggle("login__status--error", kind === "error");
  }

  function release() {
    button.disabled = false;
  }

  function poll(token, deadline) {
    if (Date.now() > deadline) {
      say("Время входа истекло. Попробуйте ещё раз.", "error");
      release();
      return;
    }

    fetch("/api/v1/auth/telegram/status?token=" + encodeURIComponent(token), {
      credentials: "same-origin",
      cache: "no-store",
    })
      .then(function (response) {
        return response.json().then(function (data) {
          return { code: response.status, data: data };
        });
      })
      .then(function (result) {
        if (result.code === 200 && result.data.status === "confirmed") {
          window.location.href = "/cabinet";
          return;
        }
        if (result.code === 200 && result.data.status === "expired") {
          say("Время входа истекло. Попробуйте ещё раз.", "error");
          release();
          return;
        }
        if (result.code === 403 || result.code === 404) {
          var message =
            (result.data.error && result.data.error.message) ||
            "Не удалось проверить вход.";
          say(message, "error");
          release();
          return;
        }
        window.setTimeout(function () {
          poll(token, deadline);
        }, POLL_INTERVAL_MS);
      })
      .catch(function () {
        // Сеть моргнула — просто пробуем снова, пока не вышло время.
        window.setTimeout(function () {
          poll(token, deadline);
        }, POLL_INTERVAL_MS);
      });
  }

  button.addEventListener("click", function () {
    button.disabled = true;
    say("Открываем Telegram…");

    fetch("/api/v1/auth/telegram/start", {
      method: "POST",
      credentials: "same-origin",
    })
      .then(function (response) {
        return response.json().then(function (data) {
          return { ok: response.ok, data: data };
        });
      })
      .then(function (result) {
        if (!result.ok) {
          var message =
            (result.data.error && result.data.error.message) ||
            "Не удалось начать вход. Попробуйте позже.";
          say(message, "error");
          release();
          return;
        }

        if (link) {
          link.href = result.data.deep_link;
          link.hidden = false;
        }
        say("Нажмите Start в боте — вход подтвердится автоматически.");
        window.location.href = result.data.deep_link;
        poll(result.data.token, Date.now() + 5 * 60 * 1000);
      })
      .catch(function () {
        say("Нет связи с сервером. Проверьте интернет и повторите.", "error");
        release();
      });
  });
})();
