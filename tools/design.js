// The theme of the design pages, in the address: #light, #dark, or none for the device's. The app never serves it.
function theme() {
  const chosen = ["light", "dark"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "";
  document.documentElement.style.colorScheme = chosen;
  for (const frame of document.querySelectorAll("iframe[data-src]"))
    frame.src = frame.dataset.src + (chosen && "#" + chosen);
  for (const link of document.querySelectorAll("a[data-page]"))
    link.href = link.dataset.page + (chosen && "#" + chosen);
}
addEventListener("hashchange", theme);
addEventListener("DOMContentLoaded", theme);
