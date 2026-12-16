(() => {
  const filterContainer = document.querySelector(".instrument-filter");
  const table = document.querySelector(".table-container table");
  if (!filterContainer || !table) return;

  const buttons = Array.from(filterContainer.querySelectorAll("[data-filter]"));
  const rows = Array.from(table.querySelectorAll("tbody tr[data-security-type]"));
  const caption = document.querySelector("#instrument-table-caption");
  const status = document.querySelector(".filter-status");
  const labels = {
    all: "Alle bekannten Instrumente",
    STK: "Nur Aktien",
    OPT: "Nur Optionen",
  };

  const applyFilter = (filter) => {
    let visibleCount = 0;
    for (const row of rows) {
      const visible = filter === "all" || row.dataset.securityType === filter;
      row.hidden = !visible;
      if (visible) visibleCount += 1;
    }

    for (const button of buttons) {
      button.setAttribute("aria-pressed", String(button.dataset.filter === filter));
    }

    if (caption) caption.textContent = labels[filter];
    if (status) {
      status.textContent = visibleCount === 0
        ? "Keine Instrumente für diesen Filter vorhanden."
        : `${visibleCount} von ${rows.length} Instrumenten angezeigt.`;
    }
  };

  for (const button of buttons) {
    button.addEventListener("click", () => applyFilter(button.dataset.filter));
  }

  applyFilter("all");
})();
