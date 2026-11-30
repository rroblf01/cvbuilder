"use strict";

document.getElementById("print-btn")?.addEventListener("click", () => window.print());

/*
 * Estimate how many A4 pages the CV takes when printed.
 * The screen layout uses the same width as the printed page (A4 minus the
 * @page margins in cv.css), so the content height divided by the printable
 * height of an A4 page is a good approximation.
 */
(async function estimatePages() {
  const MM = 96 / 25.4;                  // CSS pixels per millimetre
  const PRINTABLE_HEIGHT = (297 - 14 - 16) * MM;  // A4 minus @page top/bottom margins
  const article = document.querySelector(".cv");
  if (!article) return;
  if (document.fonts && document.fonts.ready) await document.fonts.ready;
  const style = getComputedStyle(article);
  const content = article.scrollHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
  const pages = Math.max(1, Math.ceil(content / PRINTABLE_HEIGHT - 0.03));  // small tolerance for rounding
  document.documentElement.dataset.pages = String(pages);
  const bar = document.querySelector(".print-bar span");
  if (bar && !document.querySelector(".print-bar.public")) {
    const note = document.createElement("strong");
    note.className = pages > 2 ? "pages-warn" : "pages-ok";
    note.textContent = pages > 2 ? ` · ≈ ${pages} páginas: recórtalo a 1-2` : ` · ≈ ${pages} página${pages > 1 ? "s" : ""}`;
    bar.append(note);
  }
  document.dispatchEvent(new CustomEvent("cv:pages", { detail: pages }));
})();
