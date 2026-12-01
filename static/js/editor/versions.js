/*
 * Version history: the server keeps one previous version of the CV.
 */

import { flush } from "./autosave.js";
import { initial, urls } from "./state.js";
import { setBusy } from "./ui.js";

function setPreviousVersion(info) {
  const button = document.getElementById("version-btn");
  button.disabled = !info;
  button.title = info ? `Versión anterior del ${info.label}` : "Todavía no hay versión anterior";
  document.getElementById("version-info").textContent = info
    ? `Versión anterior guardada el ${info.label}.` : "Todavía no hay ninguna versión anterior.";
  document.getElementById("version-view").hidden = !info;
  document.getElementById("version-restore").disabled = !info;
}

/** Keep the current (saved) content as the previous version, before applying several changes at once. */
export async function checkpoint() {
  await flush();
  const res = await postJSON(urls.versionSave, {});
  setPreviousVersion(res.previous);
}

export function initVersions() {
  document.addEventListener("cv:saved", (event) => {
    if (event.detail.previous) setPreviousVersion(event.detail.previous);
  });
  document.getElementById("version-restore").addEventListener("click", async (event) => {
    if (!window.confirm("¿Restaurar la versión anterior? La versión actual pasará a ser la anterior.")) return;
    const button = event.currentTarget;
    setBusy(button, true, "Restaurando…");
    try {
      await flush();
      await postJSON(urls.versionRestore, {});
      window.location.reload();
    } catch (err) {
      setBusy(button, false);
      document.getElementById("version-info").textContent = err.message;
    }
  });
  setPreviousVersion(initial.previous || null);
}
