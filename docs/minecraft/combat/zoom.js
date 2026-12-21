// Each frame links to the original JPEG even when a dialog is unavailable.
const viewer = document.querySelector("dialog");
if (typeof viewer.showModal === "function") {
  const frame = viewer.querySelector("img");
  const original = viewer.querySelector("a");
  const caption = viewer.querySelector("p");

  for (const link of document.querySelectorAll("figure > a")) {
    link.setAttribute("aria-haspopup", "dialog");
    link.addEventListener("click", event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      original.href = frame.src = link.href;
      frame.alt = link.querySelector("img").alt;
      caption.textContent = link.closest("figure").querySelector("figcaption").textContent;
      viewer.showModal();
    });
  }

  viewer.addEventListener("click", event => {
    if (event.target === viewer || event.target === frame) viewer.close();
  });
}
