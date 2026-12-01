/*
 * Proposed changes ("Solucionar con IA" and "Adaptar a la oferta"): the server proposes, the user decides
 * change by change. A change is only applied if the text it refers to has not changed meanwhile.
 *
 * When a proposal changes, a "cv:proposals" event is sent on ``document`` (the recommendations list
 * listens to it and shows the proposals of each recommendation).
 */

import { flush } from "./autosave.js";
import { addSkill, rerender } from "./form.js";
import { emptyItem, ensureSection, findItem, isEmptyItem, sectionById, state, urls } from "./state.js";
import { setBusy } from "./ui.js";
import { checkpoint } from "./versions.js";

export const aiEnabled = Boolean(document.getElementById("ai-btn"));
export const proposals = new Map();  // finding id (or "tailor") -> {title, note, ai_used, changes}
const OP_LABEL = { add: "Añadir", remove: "Quitar", modify: "Modificar" };
const foldText = (t) => (t || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();
const cleanLine = (l) => l.replace(/^[\s\-•*·–—]+/, "").trim();

/** Apply one proposed change to the editor state. Returns false if the CV changed meanwhile. */
function applyChange(change, after) {
  const t = change.target;
  switch (t.kind) {
    case "personal":
      // Do not overwrite a value the user changed after the proposal was made.
      if ((state.data.personal[t.field] || "") !== (change.before || "")) return false;
      state.data.personal[t.field] = after;
      return true;
    case "title": {
      const section = sectionById(t.section);
      if (!section) return false;
      section.title = after;
      return true;
    }
    case "text": {
      const section = t.section ? sectionById(t.section) : ensureSection(t.create || "summary");
      if (!section) return false;
      const text = section.text || "";
      if (change.op === "add") {
        section.text = text.trim() ? `${text.trim()} ${after}` : after;
        return true;
      }
      const at = text.indexOf(change.before);
      if (at < 0) return false;
      const replacement = change.op === "remove" ? "" : after;
      section.text = (text.slice(0, at) + replacement + text.slice(at + change.before.length))
        .replace(/[ \t]{2,}/g, " ").replace(/ +\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
      return true;
    }
    case "bullet": {
      const item = findItem(t.item);
      if (!item) return false;
      const rows = (item.bullets || "").split("\n");
      const at = rows.findIndex((l) => cleanLine(l) === change.before);
      if (at < 0) return false;
      const replacement = change.op === "remove" ? [] : after.split("\n").map((l) => l.trim()).filter(Boolean);
      rows.splice(at, 1, ...replacement);
      item.bullets = rows.join("\n");
      return true;
    }
    case "item": {
      const item = findItem(t.item);
      if (!item) return false;
      if (t.expect && Object.entries(t.expect).some(([key, value]) => (item[key] ?? "") !== value)) return false;
      Object.assign(item, t.fields);
      return true;
    }
    case "order": {
      const section = sectionById(t.section);
      if (!section) return false;
      const position = new Map(t.order.map((id, i) => [id, i]));
      section.items.sort((a, b) => (position.get(a.id) ?? 999) - (position.get(b.id) ?? 999));
      return true;
    }
    case "skill": {
      if (change.op === "add") {
        addSkill(after);
        return true;
      }
      const item = findItem(t.item);
      if (!item) return false;
      const keywords = (item.keywords || "").split(/[,;\n·|]/).map((k) => k.trim()).filter(Boolean);
      const at = keywords.map(foldText).lastIndexOf(foldText(change.before));
      if (at < 0) return false;
      keywords.splice(at, 1);
      item.keywords = keywords.join(", ");
      return true;
    }
    case "new_item": {
      const section = ensureSection(t.section_type);
      section.items = (section.items || []).filter((item) => !isEmptyItem(item));
      section.items.push(Object.assign(emptyItem(t.section_type), t.fields));
      return true;
    }
    default:
      return false;
  }
}

function applyAndRefresh(change, after) {
  const ok = applyChange(change, after);
  change.status = ok ? "applied" : "stale";
  if (ok && !(change.target.kind === "skill" && change.op === "add")) rerender();  // addSkill already re-renders
  refreshProposals();
}

function changeCard(change, locked) {
  const editable = change.editable && change.op !== "remove";
  const afterBox = change.op === "remove" ? null : editable
    ? h("textarea", { class: "change-after", rows: Math.min(6, Math.max(2, Math.ceil(change.after.length / 60))) })
    : h("div", { class: "change-after readonly" }, change.after);
  if (afterBox && editable) afterBox.value = change.edited ?? change.after;
  if (afterBox && editable) afterBox.addEventListener("input", () => { change.edited = afterBox.value; });
  const status = {
    applied: h("span", { class: "applied small" }, "✓ Aplicado"),
    discarded: h("span", { class: "muted small" }, "Descartado"),
    stale: h("span", { class: "form-error small" }, "Ese texto ya ha cambiado; revisa la sección a mano."),
  }[change.status];
  return h("div", { class: `change change-${change.op} ${change.status || ""}` },
    h("div", { class: "change-head" },
      h("span", { class: `badge badge-op-${change.op}` }, OP_LABEL[change.op]),
      h("span", { class: "muted small" }, change.where)),
    change.before ? h("div", { class: "change-before" }, change.before) : null,
    afterBox,
    h("div", { class: "change-actions" }, status || [
      h("button", { type: "button", class: "btn btn-sm btn-primary", disabled: Boolean(locked), onclick: () =>
        applyAndRefresh(change, editable ? afterBox.value.trim() : change.after) }, "Aplicar"),
      h("button", { type: "button", class: "btn btn-sm btn-ghost", disabled: Boolean(locked), onclick: () => {
        change.status = "discarded";
        refreshProposals();
      } }, "Descartar"),
    ]));
}

export function proposalBox(findingId) {
  const proposal = proposals.get(findingId);
  if (!proposal) return null;
  const pending = proposal.changes.filter((c) => !c.status);
  return h("div", { class: "proposal" },
    h("div", { class: "proposal-head" },
      h("strong", { class: "small" }, proposal.changes.length
        ? `Propuesta${proposal.ai_used ? " (con IA)" : ""}: ${proposal.changes.length} cambio${proposal.changes.length === 1 ? "" : "s"}`
        : "Sin cambios que proponer"),
      h("button", { type: "button", class: "link-btn", onclick: () => {
        proposals.delete(findingId);
        refreshProposals();
      } }, "Cerrar")),
    proposal.note ? h("p", { class: "proposal-note" }, proposal.note) : null,
    proposal.changes.map((change) => changeCard(change, proposal.applying)),
    pending.length > 1 && !proposal.applying ? h("button", { type: "button", class: "btn btn-sm", onclick: async (event) => {
      // Same as pressing "Aplicar" on each pending change, with the text as currently edited.
      // The current version is kept first, so the whole batch can be undone from "Versión anterior".
      if (proposal.applying) return;
      proposal.applying = true;  // also disables the individual buttons while the checkpoint is saved
      setBusy(event.currentTarget, true, "Aplicando…");
      try {
        await checkpoint();
      } catch (err) {
        proposal.applying = false;
        setBusy(event.currentTarget, false);
        window.alert(err.message);
        return;
      }
      proposal.applying = false;
      // Re-read the pending list: the boxes may have been re-rendered while waiting.
      for (const change of proposal.changes.filter((c) => !c.status)) {
        const ok = applyChange(change, change.editable && change.op !== "remove"
          ? (change.edited ?? change.after).trim() : change.after);
        change.status = ok ? "applied" : "stale";
      }
      rerender();
      refreshProposals();
    } }, `Aplicar los ${pending.length} pendientes`) : null);
}

/** Proposals live in the recommendations list and in the job offer panel ("tailor"). */
export function refreshProposals() {
  document.dispatchEvent(new Event("cv:proposals"));
  renderTailor();
}

export function renderTailor() {
  const box = document.getElementById("tailor-result");
  if (box) box.replaceChildren(...[proposalBox("tailor")].filter(Boolean));
}

/** Ask the server for the changes that solve one recommendation. */
export async function requestFix(finding, button) {
  setBusy(button, true, aiEnabled ? "Pensando…" : "Preparando…");
  try {
    await flush();
    const res = await postJSON(urls.aiFix, { finding: finding.id });
    proposals.set(finding.id, { title: finding.title, note: res.note, ai_used: res.ai_used,
      changes: res.changes.map((c) => Object.assign({}, c)) });
  } catch (err) {
    proposals.set(finding.id, { title: finding.title, note: err.message, ai_used: false, changes: [] });
  } finally {
    setBusy(button, false);
  }
  refreshProposals();
}
