// После отправки формы страница перезагружается — возвращаем прежнюю
// прокрутку, чтобы «Добавить» не подбрасывало в начало страницы.
// Файл внешний: CSP запрещает inline-скрипты.

(() => {
  const key = `scroll:${location.pathname}`;

  document.querySelectorAll("form").forEach((form) => {
    form.addEventListener("submit", () => {
      sessionStorage.setItem(key, String(window.scrollY));
    });
  });

  const saved = sessionStorage.getItem(key);
  if (saved === null) {
    return;
  }

  sessionStorage.removeItem(key);
  const top = Number(saved);
  if (!Number.isFinite(top)) {
    return;
  }

  window.scrollTo(0, top);
  // Шрифты и картинки могут сдвинуть разметку — повторим после загрузки.
  window.addEventListener("load", () => window.scrollTo(0, top));
})();
