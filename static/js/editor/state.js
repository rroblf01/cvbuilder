/*
 * Editor state: the CV being edited and small helpers to find and create its parts.
 *
 * The data comes from the JSON blocks rendered by Django in editor.html.
 */

export const catalog = JSON.parse(document.getElementById("catalog-data").textContent);
export const initial = JSON.parse(document.getElementById("cv-data").textContent);
export const urls = document.getElementById("urls").dataset;

export const state = {
  title: initial.title,
  language: initial.language,
  version: initial.version,
  data: initial.data,
};
state.data.personal = state.data.personal || {};
state.data.personal.links = state.data.personal.links || [];
state.data.sections = state.data.sections || [];
state.data.target = state.data.target || { offer: "" };
state.data.dismissed = state.data.dismissed || [];
// Same defaults as the server (cvs/structures.py DEFAULT_DESIGN).
state.data.design = Object.assign({ theme: "sidebar", accent: "blue" }, state.data.design || {});

export const uid = () => Math.random().toString(16).slice(2, 14);

export function emptyItem(type) {
  const item = { id: uid() };
  for (const def of catalog.sections[type].fields) item[def.key] = def.kind === "checkbox" ? false : "";
  return item;
}

export const isEmptyItem = (item) => Object.entries(item).every(([k, v]) => k === "id" || !v);

export function findItem(itemId) {
  for (const section of state.data.sections) {
    for (const item of section.items || []) if (item.id === itemId) return item;
  }
  return null;
}

export function sectionById(id) {
  return state.data.sections.find((s) => s.id === id);
}

/** The first section of a type, created (and shown) if needed. */
export function ensureSection(type) {
  let section = state.data.sections.find((s) => s.type === type);
  if (!section) {
    const meta = catalog.sections[type];
    section = { id: uid(), type, title: meta.default_title, hidden: false };
    if (meta.kind === "text") section.text = ""; else section.items = [];
    if (type === "summary") state.data.sections.unshift(section); else state.data.sections.push(section);
  }
  section.hidden = false;
  return section;
}
