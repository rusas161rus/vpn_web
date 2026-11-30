/* Вход через Telegram: создаём сессию, открываем бота в НОВОЙ вкладке
   и ждём подтверждения, не уходя со страницы входа.

   Почему в новой вкладке: если увести текущую вкладку на t.me, страница
   входа размонтируется и опрос статуса прекращается — вход «зависает».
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

  var STORAGE_KEY = "vpn_login";
  var POLL_INTERVAL_MS = 2000;
  var LOGIN_TTL_MS = 5 * 60 * 1000;

  var timer = null;

  function say(text, kind) {
    status.textContent = text;
    status.hidden = false;
    status.classList.toggle("login__status--error", kind === "error");
  }

  function release() {
    button.disabled = false;
  }

  function stopPolling() {
    if (timer !== null) {
      window.clearTimeout(timer);
      timer = null;
    }
  }

  function remember(token, deadline) {
    try {
      window.sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ token: token, deadline: deadline })
      );
    } catch (error) {
      /* приватный режим — просто не сможем продолжить после перезагрузки */
    }
  }

  function forget() {
    try {
      window.sessionStorage.removeItem(STORAGE_KEY);
    } catch (error) {
      /* ничего страшного */
    }
  }

  function restore() {
    var raw = null;
    try {
      raw = window.sessionStorage.getItem(STORAGE_KEY);
    } catch (error) {
      return null;
    }
    if (!raw) {
      return null;
    }
    try {
      var saved = JSON.parse(raw);
      if (!saved || !saved.token || Date.now() > saved.deadline) {
        forget();
        return null;
      }
      return saved;
    } catch (error) {
      forget();
      return null;
    }
  }

  function fail(message) {
    stopPolling();
    forget();
    say(message, "error");
    release();
  }

  function poll(token, deadline) {
    stopPolling();

    if (Date.now() > deadline) {
      fail("Время входа истекло. Нажмите кнопку ещё раз.");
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
          // Сессия в cookie уже стоит — уходим в кабинет.
          forget();
          window.location.href = "/cabinet";
          return;
        }
        if (result.code === 200 && result.data.status === "expired") {
          fail("Время входа истекло. Нажмите кнопку ещё раз.");
          return;
        }
        if (result.code === 403 || result.code === 404) {
          fail(
            (result.data.error && result.data.error.message) ||
              "Не удалось проверить вход. Попробуйте ещё раз."
          );
          return;
        }
        timer = window.setTimeout(function () {
          poll(token, deadline);
        }, POLL_INTERVAL_MS);
      })
      .catch(function () {
        // Сеть моргнула — пробуем снова, пока не вышло время.
        timer = window.setTimeout(function () {
          poll(token, deadline);
        }, POLL_INTERVAL_MS);
      });
  }

  // Вернулись на страницу (обновили вкладку, вышли из Telegram) — продолжаем вход.
  var saved = restore();
  if (saved !== null) {
    button.disabled = true;
    say("Ждём подтверждения в Telegram…");
    poll(saved.token, saved.deadline);
  }

  button.addEventListener("click", function () {
    button.disabled = true;
    say("Открываем Telegram…");

    // Вкладку открываем сразу в обработчике клика: после await/fetch браузер
    // считает window.open всплывающим окном и блокирует его.
    var popup = null;
    try {
      popup = window.open("", "_blank");
      if (popup) {
        popup.opener = null;
      }
    } catch (error) {
      popup = null;
    }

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
          if (popup) {
            popup.close();
          }
          fail(
            (result.data.error && result.data.error.message) ||
              "Не удалось начать вход. Попробуйте позже."
          );
          return;
        }

        var deadline = Date.now() + LOGIN_TTL_MS;
        remember(result.data.token, deadline);

        if (link) {
          link.href = result.data.deep_link;
          link.hidden = false;
        }

        if (popup) {
          popup.location.href = result.data.deep_link;
          say("Нажмите «Запустить» в Telegram — вход подтвердится автоматически.");
        } else {
          say("Откройте Telegram по кнопке ниже и нажмите «Запустить».");
        }

        poll(result.data.token, deadline);
      })
      .catch(function () {
        if (popup) {
          popup.close();
        }
        fail("Нет связи с сервером. Проверьте интернет и повторите.");
      });
  });
})();
