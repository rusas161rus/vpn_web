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
})();
