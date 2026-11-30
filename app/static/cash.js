// Продление хостинга на выбранный срок и правка карточки хостинга.
// Файл внешний: CSP запрещает inline-скрипты.

(() => {
  const extendDialog = document.getElementById("extend-dialog");
  const editDialog = document.getElementById("hosting-dialog");

  const formatMoney = (value) =>
    new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(value) + " ₽";

  if (extendDialog) {
    const form = extendDialog.querySelector("form");
    const name = extendDialog.querySelector("[data-extend-name]");
    const months = extendDialog.querySelector("[data-extend-months]");
    const amount = extendDialog.querySelector("[data-extend-amount]");
    let price = 0;

    const refresh = () => {
      amount.textContent = formatMoney(price * Number(months.value || 1));
    };

    document.querySelectorAll("[data-extend]").forEach((button) => {
      button.addEventListener("click", () => {
        price = Number(button.dataset.price || 0);
        form.action = `/admin/cash/hostings/${button.dataset.id}/pay`;
        name.textContent = button.dataset.name || "";
        months.value = "1";
        refresh();
        extendDialog.showModal();
      });
    });

    months.addEventListener("change", refresh);
  }

  if (editDialog) {
    const form = editDialog.querySelector("form");
    const fields = {
      name: editDialog.querySelector("[data-edit-name]"),
      location: editDialog.querySelector("[data-edit-location]"),
      price: editDialog.querySelector("[data-edit-price]"),
      paidUntil: editDialog.querySelector("[data-edit-paid-until]"),
    };

    document.querySelectorAll("[data-edit-host]").forEach((button) => {
      button.addEventListener("click", () => {
        form.action = `/admin/cash/hostings/${button.dataset.id}/edit`;
        fields.name.value = button.dataset.name || "";
        fields.location.value = button.dataset.location || "";
        fields.price.value = button.dataset.price || "";
        fields.paidUntil.value = button.dataset.paidUntil || "";
        editDialog.showModal();
      });
    });
  }

  document.querySelectorAll("[data-close]").forEach((button) => {
    button.addEventListener("click", () => {
      const dialog = button.closest("dialog");
      if (dialog) {
        dialog.close();
      }
    });
  });
})();
