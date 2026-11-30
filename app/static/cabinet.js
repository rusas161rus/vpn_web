// Живое обновление таблицы серверов: раз в 20 секунд, без перезагрузки.
// Файл внешний: CSP запрещает inline-скрипты.

(() => {
  const rows = document.querySelectorAll("[data-node]");
  if (!rows.length) {
    return;
  }

  const update = (node) => {
    const row = document.querySelector(`[data-node="${node.uuid}"]`);
    if (!row) {
      return;
    }

    const set = (field, value) => {
      const cell = row.querySelector(`[data-field="${field}"]`);
      if (cell) {
        cell.textContent = value;
      }
    };

    set("users", node.users);
    set("speed", node.speed);
    set("traffic", node.traffic);

    const status = row.querySelector('[data-field="status"]');
    if (status) {
      status.textContent = node.online ? "онлайн" : "офлайн";
      status.classList.toggle("badge--active", node.online);
      status.classList.toggle("badge--expired", !node.online);
    }
  };

  const tick = async () => {
    try {
      const response = await fetch("/cabinet/nodes.json", {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      if (!response.ok) {
        return;
      }
      const data = await response.json();
      (data.nodes || []).forEach(update);
    } catch (error) {
      // Панель недоступна — оставляем последние данные, без мигания ошибкой.
    }
  };

  setInterval(tick, 20000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      tick();
    }
  });

  // График трафика: раз в минуту подтягиваем свежие цифры, без перезагрузки.
  const trafficRows = document.querySelectorAll("[data-traffic-day]");
  if (trafficRows.length) {
    const totalNode = document.querySelector("[data-traffic-total]");
    let reloadedForNewDay = false;

    const refreshTraffic = async () => {
      try {
        const response = await fetch("/cabinet/traffic.json", {
          headers: { Accept: "application/json" },
          cache: "no-store",
        });
        if (!response.ok) {
          return;
        }
        const data = await response.json();

        // Наступили новые сутки — список дней надо перерисовать: строки
        // в HTML фиксированные, поэтому просто перезагружаем страницу.
        if (
          !reloadedForNewDay &&
          data.rows &&
          data.rows.length &&
          trafficRows[0] &&
          trafficRows[0].dataset.trafficDay !== data.rows[0].iso
        ) {
          reloadedForNewDay = true;
          location.reload();
          return;
        }

        (data.rows || []).forEach((row) => {
          const target = document.querySelector(
            `[data-traffic-day="${row.iso}"]`,
          );
          if (!target) {
            return;
          }
          const bar = target.querySelector("progress");
          if (bar) {
            bar.max = data.max;
            bar.value = row.bytes;
          }
          const value = target.querySelector("[data-traffic-value]");
          if (value) {
            value.textContent = row.human;
          }
        });
        if (totalNode) {
          totalNode.textContent = data.total;
        }
      } catch (error) {
        // Панель недоступна — оставляем последние данные.
      }
    };

    setInterval(refreshTraffic, 60000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        refreshTraffic();
      }
    });
  }
})();
