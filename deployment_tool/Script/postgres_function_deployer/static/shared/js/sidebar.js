document.querySelectorAll("[data-sidebar-group]").forEach((group) => {
  const button = group.querySelector("[data-sidebar-toggle]");
  const submenu = button
    ? document.getElementById(button.getAttribute("aria-controls"))
    : null;
  if (!button || !submenu) return;

  const storageKey = `dba-platform-sidebar:${group.dataset.sidebarGroup}`;
  const expanded = sessionStorage.getItem(storageKey) === "true";
  group.classList.toggle("is-collapsed", !expanded);
  submenu.hidden = !expanded;
  button.setAttribute("aria-expanded", String(expanded));

  button.addEventListener("click", () => {
    const nextExpanded = button.getAttribute("aria-expanded") !== "true";
    group.classList.toggle("is-collapsed", !nextExpanded);
    submenu.hidden = !nextExpanded;
    button.setAttribute("aria-expanded", String(nextExpanded));
    sessionStorage.setItem(storageKey, String(nextExpanded));
  });
});
