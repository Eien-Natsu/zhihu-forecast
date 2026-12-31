const PAGE_SIZE = 10;

for (const panel of document.querySelectorAll(".panel")) {
  const pager = panel.querySelector(".pager");
  const list = panel.querySelector(".entries");
  if (!pager || !list) continue;

  const items = Array.from(list.children);
  const pages = Math.ceil(items.length / PAGE_SIZE);
  const previous = pager.querySelector('[data-action="prev"]');
  const next = pager.querySelector('[data-action="next"]');
  const current = pager.querySelector("[data-current]");
  let page = 0;

  const render = () => {
    items.forEach((item, index) => {
      item.hidden = Math.floor(index / PAGE_SIZE) !== page;
    });
    current.textContent = String(page + 1);
    previous.disabled = page === 0;
    next.disabled = page === pages - 1;
  };

  previous.addEventListener("click", () => {
    if (page > 0) {
      page -= 1;
      render();
    }
  });
  next.addEventListener("click", () => {
    if (page < pages - 1) {
      page += 1;
      render();
    }
  });
  render();
}
