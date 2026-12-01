/*
 * Tabs, the scaled preview of the CV and the page-count estimate.
 */

const frame = document.getElementById("preview-frame");
const viewport = document.getElementById("preview-viewport");
const PREVIEW_WIDTH = 900;  // > the CV's narrow-screen breakpoint (800px), like a printed page
let activeTab = "tips";
let previewTimer = null;
let measureFrame = null;

/** Reload the preview (debounced) and measure the page count. ``force``: now; "visible": also if hidden. */
export function refreshPreview(force) {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(() => {
    measureFrame.src = `${frame.dataset.src}?measure=1&t=${Date.now()}`;
    if (activeTab === "preview" || force === "visible") {
      const scrollY = frame.contentWindow ? frame.contentWindow.scrollY : 0;
      frame.addEventListener("load", () => frame.contentWindow.scrollTo(0, scrollY), { once: true });
      frame.src = `${frame.dataset.src}?t=${Date.now()}`;
    }
  }, force ? 0 : 1200);
}

function showPages(pages) {
  for (const id of ["pages-indicator", "pages-indicator-design"]) {
    const el = document.getElementById(id);
    el.hidden = false;
    el.dataset.state = pages > 2 ? "warn" : "ok";
    el.textContent = pages > 2
      ? `Extensión estimada: ≈ ${pages} páginas. Lo recomendable son 1-2: recorta lo menos relevante para el puesto.`
      : `Extensión estimada: ≈ ${pages} página${pages > 1 ? "s" : ""} ✓`;
  }
}

/** Scale the desktop-width preview to the width of the panel. */
function fitPreview() {
  const width = viewport.clientWidth;
  if (!width) return;  // panel hidden
  const scale = width / PREVIEW_WIDTH;
  frame.style.transform = `scale(${scale})`;
  frame.style.height = `${viewport.clientHeight / scale}px`;
}

export function initPreview() {
  document.addEventListener("cv:saved", () => refreshPreview());
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      activeTab = tab.dataset.tab;
      document.querySelectorAll(".tab").forEach((t) => {
        t.classList.toggle("active", t === tab);
        t.setAttribute("aria-selected", String(t === tab));
      });
      document.querySelectorAll(".tab-panel").forEach((p) => { p.hidden = p.dataset.panel !== activeTab; });
      if (activeTab === "preview") refreshPreview("visible");
    });
  });
  new ResizeObserver(fitPreview).observe(viewport);

  // A second, off-screen frame with a desktop width measures the page count after every save
  // (a hidden display:none iframe is not laid out, so the visible preview cannot be used for that).
  measureFrame = h("iframe", { title: "", "aria-hidden": "true", tabindex: "-1" });
  Object.assign(measureFrame.style, { position: "absolute", left: "-10000px", top: "0", width: "1100px",
    height: "800px", visibility: "hidden", border: "0" });
  document.body.append(measureFrame);
  measureFrame.addEventListener("load", () => {
    const doc = measureFrame.contentDocument;
    if (!doc) return;
    const read = () => doc.documentElement.dataset.pages && showPages(Number(doc.documentElement.dataset.pages));
    if (!read()) doc.addEventListener("cv:pages", (event) => showPages(event.detail), { once: true });
  });
}
