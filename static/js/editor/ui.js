/*
 * Small building blocks of the editor: bound form fields, buttons, image upload helpers, navigation.
 */

import { changed } from "./autosave.js";
import { state, uid } from "./state.js";

export function autoGrow(textarea) {
  textarea.style.height = "auto";
  textarea.style.height = `${textarea.scrollHeight + 2}px`;
}

export function wordCount(text) {
  return (text.trim().match(/\S+/g) || []).length;
}

/** Build a labelled input bound to obj[key]. */
export function field(obj, def, onChange) {
  const id = `f-${uid()}`;
  let input;
  if (def.kind === "checkbox") {
    input = h("input", { type: "checkbox", id, checked: Boolean(obj[def.key]) });
    input.addEventListener("change", () => {
      obj[def.key] = input.checked;
      onChange && onChange(def.key, input);
      changed();
    });
    return h("label", { class: "field field-check", for: id }, input, h("span", {}, def.label));
  }
  if (def.kind === "lines" || def.kind === "textarea") {
    input = h("textarea", { id, rows: def.kind === "lines" ? 4 : 5, placeholder: def.placeholder || "" });
    input.value = obj[def.key] || "";
    requestAnimationFrame(() => autoGrow(input));
  } else {
    const type = { month: "month", url: "url", email: "email", tel: "tel" }[def.kind] || "text";
    input = h("input", { type, id, placeholder: def.placeholder || "", maxlength: def.maxlength || 200 });
    input.value = obj[def.key] || "";
    if (def.autocomplete) input.setAttribute("autocomplete", def.autocomplete);
  }
  input.addEventListener("input", () => {
    obj[def.key] = input.value;
    if (input.tagName === "TEXTAREA") autoGrow(input);
    onChange && onChange(def.key, input);
    changed();
  });
  const wrapper = h("label", { class: `field field-${def.kind || "text"}`, for: id },
    h("span", {}, def.label), input);
  if (def.hint) wrapper.append(h("small", { class: "muted" }, def.hint));
  return wrapper;
}

export function iconButton(label, title, onclick, extraClass) {
  return h("button", { type: "button", class: `icon-btn ${extraClass || ""}`, title, "aria-label": title, onclick },
    label);
}

/** Swap list[index] with its neighbour; false when it is already at the edge. */
export function move(list, index, delta) {
  const target = index + delta;
  if (target < 0 || target >= list.length) return false;
  [list[index], list[target]] = [list[target], list[index]];
  return true;
}

export function setBusy(button, busy, label) {
  button.disabled = busy;
  if (busy) {
    button.dataset.label = button.textContent;
    button.textContent = label;
  } else if (button.dataset.label) {
    button.textContent = button.dataset.label;
  }
}

const isSvg = (file) => file.type === "image/svg+xml" || /\.svg$/i.test(file.name || "");

/** An SVG drawn by the browser. Loaded as a data: URL (allowed by the CSP) into an <img>, where its
 *  scripts never run; only the rasterised result is uploaded, so the server never stores SVG. */
async function loadSvg(file) {
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("No se ha podido leer el SVG."));
    reader.readAsDataURL(new Blob([file], { type: "image/svg+xml" }));
  });
  const img = new Image();
  img.src = dataUrl;
  try {
    await img.decode();
  } catch {
    throw new Error("No se ha podido leer el SVG.");
  }
  // An SVG without width/height has no intrinsic size: draw it as a square.
  return { image: img, width: img.naturalWidth || 512, height: img.naturalHeight || 512 };
}

/** Resize in the browser (no imaging library on the server) and return a JPEG (or PNG) blob.
 *  SVG files are rasterised at ``maxSide`` (a vector image can grow without losing quality). */
export async function resizeImage(file, maxSide = 600, type = "image/jpeg") {
  const svg = isSvg(file);
  const source = svg ? await loadSvg(file) : await createImageBitmap(file);
  const bitmap = svg ? source.image : source;
  const size = svg ? source : bitmap;
  const scale = svg ? maxSide / Math.max(size.width, size.height) : Math.min(1, maxSide / Math.max(size.width, size.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(size.width * scale));
  canvas.height = Math.max(1, Math.round(size.height * scale));
  const ctx = canvas.getContext("2d");
  if (type === "image/jpeg") {  // JPEG has no transparency: paint a white background (PNG keeps it)
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  }
  ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  if (!svg) bitmap.close();
  return new Promise((resolve, reject) => canvas.toBlob(
    (blob) => (blob ? resolve(blob) : reject(new Error("No se ha podido procesar la imagen."))), type, 0.88));
}

/** Upload (or, without a blob, delete) a photo or logo. Returns the new image URL. */
export async function sendPhoto(url, blob, fieldName = "photo") {
  const body = new FormData();
  if (blob) body.append(fieldName, blob, fieldName === "logo" ? "logo.png" : "foto.jpg");
  const response = await fetch(url, {
    method: "POST", body, credentials: "same-origin",
    headers: { "X-CSRFToken": csrfToken(), "Accept": "application/json" },
  });
  const data = (response.headers.get("Content-Type") || "").includes("application/json") ? await response.json() : null;
  if (!response.ok || !data) {
    throw new Error((data && (data.detail || data.error)) || "No se ha podido guardar la foto.");
  }
  return data.url;
}

/** Same rule as the server (cvs/render.py): both months included, current jobs until today. */
export function durationText(item) {
  if (!item.start) return "";
  const now = new Date();
  const end = item.current ? `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}` : item.end;
  if (!end || end < item.start) return "";
  const [y1, m1] = item.start.split("-").map(Number);
  const [y2, m2] = end.split("-").map(Number);
  const months = (y2 - y1) * 12 + (m2 - m1) + 1;
  const years = Math.floor(months / 12);
  const rest = months % 12;
  if (state.language === "en") {
    return [years ? `${years} yr${years !== 1 ? "s" : ""}` : "", rest ? `${rest} mo${rest !== 1 ? "s" : ""}` : ""]
      .filter(Boolean).join(" ");
  }
  return [years ? `${years} año${years !== 1 ? "s" : ""}` : "", rest ? `${rest} mes${rest !== 1 ? "es" : ""}` : ""]
    .filter(Boolean).join(" y ");
}

/** Scroll to a section (and entry) of the form and highlight it. */
export function goTo(sectionId, itemId) {
  const card = document.querySelector(`[data-section="${CSS.escape(sectionId || "personal")}"]`);
  if (!card) return;
  let target = card;
  if (itemId) {
    const item = card.querySelector(`[data-item="${CSS.escape(itemId)}"]`);
    if (item) { item.open = true; target = item; }
  }
  target.scrollIntoView({ behavior: "smooth", block: "start" });
  target.classList.add("flash-highlight");
  setTimeout(() => target.classList.remove("flash-highlight"), 1600);
  const focusable = target.querySelector("input, textarea");
  if (focusable) setTimeout(() => focusable.focus({ preventScroll: true }), 400);
}
