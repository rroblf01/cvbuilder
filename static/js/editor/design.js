/*
 * "Diseño" tab (theme and accent colour) and the public link of the CV.
 */

import { changed, save } from "./autosave.js";
import { catalog, initial, state, urls } from "./state.js";

export function renderDesign() {
  const design = state.data.design;
  const themeBox = document.getElementById("theme-options");
  themeBox.replaceChildren(...Object.entries(catalog.themes).map(([key, theme]) => h("button", {
    type: "button", role: "radio", class: `theme-option ${design.theme === key ? "selected" : ""}`,
    "aria-checked": String(design.theme === key), title: theme.description,
    onclick: () => setDesign({ theme: key }),
  },
  h("span", { class: `theme-thumb thumb-${key}`, "aria-hidden": "true" },
    h("span", { class: "tt-head" }), h("span", { class: "tt-line" }), h("span", { class: "tt-line short" }),
    h("span", { class: "tt-title" }), h("span", { class: "tt-line" }), h("span", { class: "tt-line short" })),
  h("span", { class: "theme-name" }, theme.label))));

  const accentBox = document.getElementById("accent-options");
  accentBox.replaceChildren(...Object.entries(catalog.accents).map(([key, accent]) => {
    const swatch = h("button", {
      type: "button", role: "radio", class: `swatch ${design.accent === key ? "selected" : ""}`,
      "aria-checked": String(design.accent === key), title: accent.label, "aria-label": accent.label,
      onclick: () => setDesign({ accent: key }),
    });
    swatch.style.setProperty("--swatch", accent.hex);
    return swatch;
  }));
  const current = catalog.accents[design.accent];
  document.querySelector(".design-picker").style.setProperty("--picked", current ? current.hex : "#2f5bea");
}

function setDesign(change) {
  Object.assign(state.data.design, change);
  renderDesign();
  changed();
  save();  // apply right away: the preview reloads after the save
}

/** Public link /preview/<name>/: publish, rename, copy. */
export function initShareLink() {
  const share = Object.assign({ public: false, slug: "", url: "", base: "/preview/" }, initial.share || {});
  const publicEl = document.getElementById("share-public");
  const slugEl = document.getElementById("share-slug");
  const statusEl = document.getElementById("share-status");
  const copyBtn = document.getElementById("share-copy");
  const openLink = document.getElementById("share-open");
  const saveBtn = document.getElementById("share-save");
  document.getElementById("share-prefix").textContent = new URL(share.base, window.location.href).pathname;
  publicEl.checked = share.public;
  slugEl.value = share.slug;

  const render = () => {
    copyBtn.hidden = openLink.hidden = !share.url;
    if (share.url) openLink.href = share.url;
    statusEl.className = "small";
    statusEl.textContent = share.url ? `Publicado en ${share.url}` : "No publicado.";
  };
  // Suggest a valid name while typing (lowercase, no accents, hyphens).
  slugEl.addEventListener("input", () => {
    const clean = slugEl.value.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase()
      .replace(/[^a-z0-9-]+/g, "-").replace(/-{2,}/g, "-");
    if (clean !== slugEl.value) slugEl.value = clean;
  });
  const submit = async () => {
    saveBtn.disabled = true;
    try {
      const res = await postJSON(urls.share, { public: publicEl.checked, slug: slugEl.value.replace(/^-+|-+$/g, "") });
      Object.assign(share, res);
      slugEl.value = res.slug || slugEl.value;
      render();
    } catch (err) {
      statusEl.className = "small form-error";
      statusEl.textContent = err.message;
      if (err.status === 409 || err.status === 400) publicEl.checked = share.public;
    } finally {
      saveBtn.disabled = false;
    }
  };
  saveBtn.addEventListener("click", submit);
  publicEl.addEventListener("change", submit);
  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(share.url);
      copyBtn.textContent = "¡Copiado!";
    } catch {
      slugEl.select();
      copyBtn.textContent = "Cópialo a mano";
    }
    setTimeout(() => { copyBtn.textContent = "Copiar enlace"; }, 1800);
  });
  render();
}
