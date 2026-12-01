/*
 * Autosave: every change schedules a save (debounced); the server answers with the new version and the
 * refreshed recommendations. One request at a time, so versions stay sequential.
 *
 * After every save a "cv:saved" event is sent on ``document`` with the server answer (review, previous
 * version...), so this module does not depend on the parts of the page that show it.
 */

import { state, urls } from "./state.js";

const SAVE_DELAY = 900;      // ms after the last keystroke
const SAVE_MAX_WAIT = 8000;  // never wait longer than this while typing
const statusEl = document.getElementById("save-status");
let saveTimer = null;
let firstChangeAt = null;
let dirty = false;
let saving = null;           // Promise of the in-flight save
let conflict = false;
let retryDelay = 2000;

function setStatus(text, kind) {
  statusEl.textContent = text;
  statusEl.dataset.kind = kind || "";
}

/** Call after every edit of ``state``. */
export function changed() {
  if (conflict) return;
  dirty = true;
  setStatus("Cambios sin guardar…", "pending");
  const now = Date.now();
  if (firstChangeAt === null) firstChangeAt = now;
  clearTimeout(saveTimer);
  const wait = now - firstChangeAt >= SAVE_MAX_WAIT ? 0 : SAVE_DELAY;
  saveTimer = setTimeout(save, wait);
}

export async function save(options = {}) {
  clearTimeout(saveTimer);
  if (conflict) return;
  while (saving) await saving;  // one request at a time: versions must be sequential
  if (!dirty || conflict) return;
  dirty = false;
  firstChangeAt = null;
  setStatus("Guardando…", "pending");
  const payload = { version: state.version, title: state.title, language: state.language, data: state.data };
  saving = postJSON(urls.save, payload, { keepalive: options.keepalive })
    .then((res) => {
      state.version = res.version;
      retryDelay = 2000;
      setStatus(dirty ? "Cambios sin guardar…" : `Guardado ${res.saved_at}`, dirty ? "pending" : "ok");
      document.dispatchEvent(new CustomEvent("cv:saved", { detail: res }));
    })
    .catch((err) => {
      if (err.status === 409 || err.status === 404) {
        // Stop autosaving: the CV changed elsewhere or no longer exists.
        conflict = true;
        setStatus(err.status === 404 ? "CV eliminado" : "Conflicto", "error");
        if (err.status === 404) {
          document.getElementById("conflict-text").textContent = err.message;
          document.getElementById("reload-btn").textContent = "Ir a mis CVs";
          document.getElementById("reload-btn").dataset.href = "/";
        }
        document.getElementById("conflict-banner").hidden = false;
        return;
      }
      dirty = true;
      // Too large / invalid: retrying the same content would fail again; wait for the next edit.
      if (err.status === 413 || err.status === 400) {
        setStatus(err.message, "error");
        return;
      }
      setStatus(err.status === 401 ? err.message : "Error al guardar, reintentando…", "error");
      if (err.status !== 401) {
        saveTimer = setTimeout(save, retryDelay);
        retryDelay = Math.min(retryDelay * 2, 30000);
      }
    })
    .finally(() => {
      saving = null;
    });
  return saving;
}

/** Save immediately (used before running analyses on the server). */
export async function flush() {
  while (saving) await saving;
  if (dirty) await save();
  if (conflict) throw new Error(document.getElementById("conflict-text").textContent);
}

export function initAutosave() {
  window.addEventListener("beforeunload", (event) => {
    if (dirty || saving) {
      save({ keepalive: true });
      event.preventDefault();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden" && dirty) save({ keepalive: true });
  });
  document.getElementById("reload-btn").addEventListener("click", (event) => {
    const href = event.currentTarget.dataset.href;
    if (href) window.location.href = href; else window.location.reload();
  });
}
