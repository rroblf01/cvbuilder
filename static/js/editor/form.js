/*
 * The form: personal data, sections and their entries, generated from the section catalogue.
 */

import { changed, flush } from "./autosave.js";
import { refreshPreview } from "./preview.js";
import { catalog, emptyItem, initial, state, uid, urls } from "./state.js";
import { durationText, field, goTo, iconButton, move, resizeImage, sendPhoto, wordCount } from "./ui.js";

const editorEl = document.getElementById("editor");
const LOGO_TYPES = ["experience", "education", "projects", "certifications"];
let photoUrl = initial.photo_url || "";
const logoUrls = Object.assign({}, initial.logos || {});  // item id -> logo URL

// ---------------------------------------------------------------- personal data
const PERSONAL_FIELDS = [
  { key: "full_name", label: "Nombre y apellidos", placeholder: "Ej. Laura Martín Gómez", autocomplete: "name" },
  { key: "headline", label: "Titular / puesto objetivo",
    placeholder: "Ej. Desarrolladora backend Python | APIs y datos" },
  { key: "email", label: "Email", kind: "email", placeholder: "nombre@email.com", autocomplete: "email" },
  { key: "phone", label: "Teléfono", kind: "tel", placeholder: "+34 600 000 000", autocomplete: "tel" },
  { key: "location", label: "Ubicación", placeholder: "Ej. Valencia, España · Abierta a remoto" },
];

function photoBox(p) {
  const box = h("div", { class: "photo-box" });
  const message = h("small", { class: "muted" });
  const render = () => {
    const fileInput = h("input", { type: "file", accept: "image/jpeg,image/png,image/webp", hidden: true });
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      if (!file) return;
      message.textContent = "Subiendo…";
      try {
        photoUrl = await sendPhoto(urls.photoUpload, await resizeImage(file));
        message.textContent = "";
        render();
        refreshPreview();
      } catch (err) {
        message.textContent = err.message;
      }
    });
    const show = h("input", { type: "checkbox", checked: p.show_photo !== false });
    show.addEventListener("change", () => { p.show_photo = show.checked; changed(); });
    box.replaceChildren(
      photoUrl ? h("img", { class: "photo-thumb", src: photoUrl, alt: "Tu foto" })
        : h("div", { class: "photo-thumb empty", "aria-hidden": "true" }, "Sin foto"),
      h("div", { class: "photo-actions" },
        h("strong", {}, "Foto"),
        h("div", { class: "photo-buttons" },
          h("button", { type: "button", class: "btn btn-sm", onclick: () => fileInput.click() },
            photoUrl ? "Cambiar foto" : "Subir foto"),
          photoUrl ? h("button", { type: "button", class: "btn btn-sm btn-danger-ghost", onclick: async () => {
            if (!window.confirm("¿Quitar la foto de este CV?")) return;
            try {
              photoUrl = await sendPhoto(urls.photoDelete, null);
              render();
              refreshPreview();
            } catch (err) {
              message.textContent = err.message;
            }
          } }, "Quitar") : null),
        photoUrl ? h("label", { class: "toggle small" }, show, " Mostrar en el CV") : null,
        h("small", { class: "muted" }, "Opcional. Habitual en España; desaconsejada en EE. UU. y Reino Unido."),
        message),
      fileInput);
  };
  render();
  return box;
}

function personalCard() {
  const p = state.data.personal;
  const linksBox = h("div", { class: "links" });
  const renderLinks = () => {
    linksBox.replaceChildren(
      ...p.links.map((link, i) => h("div", { class: "link-row" },
        field(link, { key: "label", label: "Texto", placeholder: "LinkedIn" }),
        field(link, { key: "url", label: "Enlace", kind: "url", placeholder: "https://linkedin.com/in/…" }),
        iconButton("✕", "Quitar enlace", () => { p.links.splice(i, 1); renderLinks(); changed(); }, "danger"))),
      p.links.length < 8 ? h("button", {
        type: "button", class: "btn btn-sm btn-ghost",
        onclick: () => { p.links.push({ label: "", url: "" }); renderLinks(); },
      }, "+ Añadir enlace (LinkedIn, portfolio, GitHub…)") : null,
    );
  };
  renderLinks();
  return h("section", { class: "card", id: "sec-personal", dataset: { section: "personal" } },
    h("div", { class: "card-head" }, h("h2", {}, "Datos personales")),
    h("p", { class: "help" }, "Solo lo necesario para contactarte. No incluyas edad, DNI ni estado civil."),
    photoBox(p),
    h("div", { class: "grid-2" }, PERSONAL_FIELDS.map((def) => field(p, def))),
    linksBox);
}

// ---------------------------------------------------------------- sections
function itemSummary(type, item) {
  const pick = {
    experience: [item.role, item.organization],
    education: [item.degree, item.institution],
    skills: [item.name, item.keywords],
    languages: [item.language, item.level],
    projects: [item.name],
    certifications: [item.name, item.issuer],
    custom: [item.title, item.subtitle],
  }[type] || [];
  return pick.filter(Boolean).join(" · ") || "Nueva entrada";
}

/** Logo of the company / school of an entry (stored apart from the CV data). */
function logoBox(item) {
  const box = h("div", { class: "logo-box span-2" });
  const message = h("small", { class: "muted" });
  const url = (name) => urls[name].replace("ITEMID", item.id);
  const render = () => {
    const current = logoUrls[item.id];
    const fileInput = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp,image/svg+xml,.svg", hidden: true });
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      if (!file) return;
      message.textContent = "Subiendo…";
      try {
        await flush();  // the entry must exist on the server
        logoUrls[item.id] = await sendPhoto(url("logoUpload"), await resizeImage(file, 256, "image/png"), "logo");
        message.textContent = "";
        render();
        refreshPreview();
      } catch (err) {
        message.textContent = err.message;
      }
    });
    box.replaceChildren(
      current ? h("img", { class: "logo-thumb", src: current, alt: "Logo" })
        : h("div", { class: "logo-thumb empty", "aria-hidden": "true" }, "Logo"),
      h("div", { class: "photo-buttons" },
        h("button", { type: "button", class: "btn btn-sm", onclick: () => fileInput.click() },
          current ? "Cambiar logo" : "Subir logo"),
        current ? h("button", { type: "button", class: "btn btn-sm btn-danger-ghost", onclick: async () => {
          try {
            await sendPhoto(url("logoDelete"), null, "logo");
            delete logoUrls[item.id];
            render();
            refreshPreview();
          } catch (err) {
            message.textContent = err.message;
          }
        } }, "Quitar") : null),
      h("small", { class: "muted" }, "Opcional: logo de la empresa o del centro (SVG o PNG con fondo transparente)."),
      message,
      fileInput);
  };
  render();
  return box;
}

function itemCard(section, item, index) {
  const meta = catalog.sections[section.type];
  const summaryText = h("span", { class: "item-title" }, itemSummary(section.type, item));
  const durationEl = h("span", { class: "item-duration" });
  const updateDuration = () => {
    durationEl.textContent = ["experience", "education", "projects"].includes(section.type) ? durationText(item) : "";
  };
  updateDuration();
  const fieldsBox = h("div", { class: "grid-2" });
  if (LOGO_TYPES.includes(section.type)) fieldsBox.append(logoBox(item));
  let endInput = null;
  for (const def of meta.fields) {
    const el = field(item, def, (key, input) => {
      summaryText.textContent = itemSummary(section.type, item);
      if (["start", "end", "current"].includes(key)) updateDuration();
      if (key === "current" && endInput) endInput.disabled = input.checked;
    });
    if (def.kind === "lines" || def.kind === "textarea" || def.wide) el.classList.add("span-2");
    if (def.key === "end") endInput = el.querySelector("input");
    fieldsBox.append(el);
  }
  if (endInput) endInput.disabled = Boolean(item.current);

  const compact = section.type === "skills" || section.type === "languages";
  const details = h("details", { class: "item", open: compact || !item.role && !item.degree && !item.name,
    dataset: { item: item.id } },
    h("summary", {},
      summaryText,
      durationEl,
      h("span", { class: "item-actions" },
        iconButton("↑", "Subir", (e) => { e.preventDefault(); if (move(section.items, index, -1)) rerender(); }),
        iconButton("↓", "Bajar", (e) => { e.preventDefault(); if (move(section.items, index, 1)) rerender(); }),
        iconButton("✕", "Eliminar entrada", (e) => {
          e.preventDefault();
          const hasContent = Object.entries(item).some(([k, v]) => k !== "id" && typeof v === "string" && v.trim());
          if (hasContent && !window.confirm("¿Eliminar esta entrada?")) return;
          section.items.splice(index, 1);
          rerender();
        }, "danger"))),
    fieldsBox);
  return details;
}

function sectionCard(section, index) {
  const meta = catalog.sections[section.type];
  const titleInput = h("input", { class: "section-title-input", type: "text", maxlength: 200,
    "aria-label": "Título de la sección" });
  titleInput.value = section.title;
  titleInput.addEventListener("input", () => { section.title = titleInput.value; changed(); });

  const body = h("div", { class: "card-body" });
  if (meta.kind === "text") {
    const counter = h("small", { class: "muted counter" });
    const updateCounter = () => {
      const n = wordCount(section.text || "");
      counter.textContent = `${n} palabras · recomendado 40-90`;
      counter.dataset.state = n === 0 ? "" : (n < 25 || n > 130 ? "warn" : "ok");
    };
    const f = field(section, { key: "text", label: "Texto", kind: "textarea",
      placeholder: "Ej. Desarrolladora backend con 6 años de experiencia en Python y Django en el sector fintech. " +
        "Especializada en APIs de alto tráfico; reduje la latencia un 40% en mi último proyecto. " +
        "Busco un rol de liderazgo técnico." }, updateCounter);
    updateCounter();
    body.append(f, counter);
  } else {
    section.items = section.items || [];
    body.append(...section.items.map((item, i) => itemCard(section, item, i)));
    body.append(h("button", { type: "button", class: "btn btn-sm btn-ghost add-item",
      onclick: () => { section.items.push(emptyItem(section.type)); rerender(); changed(); } },
    `+ Añadir ${meta.label.toLowerCase()}`));
  }

  return h("section", { class: `card ${section.hidden ? "is-hidden" : ""}`, id: `sec-${section.id}`,
    dataset: { section: section.id } },
    h("div", { class: "card-head" },
      titleInput,
      h("span", { class: "tag" }, meta.label),
      h("span", { class: "card-actions" },
        iconButton("↑", "Subir sección", () => { if (move(state.data.sections, index, -1)) rerender(); }),
        iconButton("↓", "Bajar sección", () => { if (move(state.data.sections, index, 1)) rerender(); }),
        iconButton(section.hidden ? "Mostrar" : "Ocultar",
          section.hidden ? "Mostrar en el CV" : "Ocultar del CV sin borrarla",
          () => { section.hidden = !section.hidden; rerender(); }, "text-btn"),
        iconButton("✕", "Eliminar sección", () => {
          if (!window.confirm(`¿Eliminar la sección «${section.title}» y su contenido?`)) return;
          state.data.sections.splice(index, 1);
          rerender();
        }, "danger"))),
    h("p", { class: "help" }, meta.help),
    body);
}

export function renderEditor() {
  editorEl.replaceChildren(personalCard(), ...state.data.sections.map(sectionCard));
}

/** Re-render after a structural change, keeping the scroll position. */
export function rerender() {
  const y = window.scrollY;
  const paneY = editorEl.parentElement.scrollTop;
  renderEditor();
  window.scrollTo(0, y);
  editorEl.parentElement.scrollTop = paneY;
  changed();
}

/** Add a keyword to the first skills entry (creating the section if needed). */
export function addSkill(keyword) {
  let skills = state.data.sections.find((s) => s.type === "skills");
  if (!skills) {
    skills = { id: uid(), type: "skills", title: catalog.sections.skills.default_title, hidden: false,
      items: [emptyItem("skills")] };
    state.data.sections.push(skills);
  }
  if (!skills.items.length) skills.items.push(emptyItem("skills"));
  const item = skills.items[0];
  item.keywords = item.keywords ? `${item.keywords.replace(/[,\s]+$/, "")}, ${keyword}` : keyword;
  rerender();
}

/** The controls above the form: add a section, CV title and language. */
export function initForm() {
  const addSelect = document.getElementById("add-section-type");
  for (const [type, meta] of Object.entries(catalog.sections)) {
    addSelect.append(h("option", { value: type }, meta.label));
  }
  document.getElementById("add-section-btn").addEventListener("click", () => {
    const type = addSelect.value;
    const meta = catalog.sections[type];
    const section = { id: uid(), type, title: meta.default_title, hidden: false };
    if (meta.kind === "text") section.text = "";
    else section.items = [emptyItem(type)];
    state.data.sections.push(section);
    rerender();
    goTo(section.id);
  });

  const titleEl = document.getElementById("cv-title");
  titleEl.value = state.title;
  titleEl.addEventListener("input", () => {
    state.title = titleEl.value;
    document.title = `${titleEl.value} · CV Builder`;
    changed();
  });
  const langEl = document.getElementById("cv-language");
  langEl.value = state.language;
  langEl.addEventListener("change", () => { state.language = langEl.value; changed(); });
}
