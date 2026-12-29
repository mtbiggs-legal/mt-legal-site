"use strict";
document.getElementById("filter")?.addEventListener("input", e => {
  const query = e.target.value.toLowerCase().trim();
  document.querySelectorAll("[data-row]").forEach(row => {
    row.hidden = !row.textContent.toLowerCase().includes(query);
  });
});
document.getElementById("print")?.addEventListener("click", () => window.print());

const conceal = document.getElementById("conceal");
if (conceal) {
  const closeSettings = () => {
    document.querySelectorAll(".hearing[open]").forEach(item => { item.open = false; });
  };
  conceal.addEventListener("click", closeSettings);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) closeSettings();
  });
  window.addEventListener("pagehide", closeSettings);
  document.querySelectorAll(".hearing").forEach(item => {
    item.addEventListener("toggle", () => {
      if (item.open) document.querySelectorAll(".hearing[open]").forEach(other => {
        if (item !== other) other.open = false;
      });
    });
  });
}
