/*
 * Recommendations (refreshed by the server after every save) and the on-demand AI review.
 */

import { changed, flush } from "./autosave.js";
import { addSkill, rerender } from "./form.js";
import { aiEnabled, proposalBox, proposals, requestFix } from "./proposals.js";
import { findItem, initial, state, urls } from "./state.js";
import { goTo, setBusy } from "./ui.js";

const LEVEL_LABEL = { high: "Importante", medium: "Recomendado", low: "Sugerencia", tip: "Guía" };
const showDismissedEl = document.getElementById("show-dismissed");
let lastReview = initial.review;

function toggleDismiss(id) {
  const list = state.data.dismissed;
  const pos = list.indexOf(id);
  if (pos >= 0) list.splice(pos, 1); else list.push(id);
  // Optimistic update while the save is in flight.
  for (const f of [...lastReview.findings, ...lastReview.guide]) if (f.id === id) f.dismissed = pos < 0;
  renderReview(lastReview);
  changed();
}

function findingItem(f, isGuide) {
  const fixButton = !isGuide && f.fixable && !f.dismissed && !proposals.has(f.id)
    ? h("button", { type: "button", class: "btn btn-sm btn-ai", onclick: (e) => requestFix(f, e.currentTarget) },
      aiEnabled ? "✨ Solucionar con IA" : "Proponer solución")
    : null;
  return h("li", { class: `finding level-${f.level} ${f.dismissed ? "dismissed" : ""}` },
    h("div", { class: "finding-head" },
      h("span", { class: `badge badge-${f.level}` }, LEVEL_LABEL[f.level] || f.level),
      h("strong", {}, f.title)),
    h("p", {}, f.detail),
    h("div", { class: "finding-actions" },
      !isGuide && f.section ? h("button", { type: "button", class: "link-btn", onclick: () => goTo(f.section) },
        "Ir a la sección") : null,
      h("button", { type: "button", class: "link-btn", onclick: () => toggleDismiss(f.id) },
        f.dismissed ? "Restaurar" : (isGuide ? "Ya lo tengo en cuenta" : "Ignorar")),
      fixButton),
    isGuide ? null : proposalBox(f.id));
}

function renderReview(review) {
  if (!review) return;
  lastReview = review;
  const showDismissed = showDismissedEl.checked;
  const scoreEl = document.getElementById("score-value");
  const ring = document.getElementById("score-ring");
  scoreEl.textContent = review.score;
  ring.dataset.level = review.score >= 80 ? "good" : review.score >= 55 ? "ok" : "bad";
  ring.style.setProperty("--score", review.score);

  const order = { high: 0, medium: 1, low: 2 };
  const findings = [...review.findings].sort((a, b) => order[a.level] - order[b.level])
    .filter((f) => showDismissed || !f.dismissed);
  const list = document.getElementById("findings");
  list.replaceChildren(...findings.map((f) => findingItem(f, false)));
  // Proposals whose recommendation is already solved but still have pending changes stay visible.
  const current = new Set(review.findings.map((f) => f.id));
  for (const [id, proposal] of proposals) {
    if (current.has(id) || id === "tailor") continue;
    if (!proposal.changes.some((c) => !c.status)) {
      proposals.delete(id);
      continue;
    }
    list.prepend(h("li", { class: "finding level-tip" },
      h("div", { class: "finding-head" }, h("span", { class: "badge badge-tip" }, "Resuelto"),
        h("strong", {}, proposal.title)),
      h("p", {}, "Esta recomendación ya está resuelta. Quedan cambios propuestos por si quieres aplicarlos."),
      proposalBox(id)));
  }
  if (!findings.length) {
    list.append(h("li", { class: "finding empty" }, "¡Nada pendiente! Revisa la guía y adapta el CV a cada oferta."));
  }
  const guide = review.guide.filter((f) => showDismissed || !f.dismissed);
  document.getElementById("guide").replaceChildren(...guide.map((f) => findingItem(f, true)));
}

/** Re-render the last review received (after a local change such as a proposal being applied). */
export function refreshReview() {
  renderReview(lastReview);
}

// ---------------------------------------------------------------- AI review
function applySuggestion(finding, button) {
  const item = findItem(finding.item);
  if (!item) return;
  const lines = (item.bullets || "").split("\n");
  const idx = lines.findIndex((l) => l.replace(/^[\s\-•*·–—]+/, "").trim() === finding.original);
  if (idx < 0) {
    button.replaceWith(h("span", { class: "muted small" }, "La línea original ya ha cambiado."));
    return;
  }
  lines[idx] = finding.suggestion;
  item.bullets = lines.join("\n");
  rerender();
  button.replaceWith(h("span", { class: "applied small" },
    finding.suggestion.includes("[X]") ? "✓ Aplicada. Sustituye los [X] por tus cifras reales." : "✓ Aplicada."));
}

function initAiReview() {
  const aiBtn = document.getElementById("ai-btn");
  const aiResult = document.getElementById("ai-result");
  if (!aiBtn) return;  // AI disabled on the server
  aiBtn.addEventListener("click", async () => {
    setBusy(aiBtn, true, "Revisando…");
    aiResult.replaceChildren(h("p", { class: "muted small loading" },
      "Consultando al modelo. Puede tardar unos segundos…"));
    try {
      await flush();
      const res = await postJSON(urls.aiReview, {});
      if (res.error) {
        aiResult.replaceChildren(h("p", { class: "note" }, res.error));
        return;
      }
      if (!res.findings.length) {
        aiResult.replaceChildren(h("p", { class: "note ok" },
          `La IA ha revisado ${res.checked} elementos y no ha encontrado problemas claros.`));
        return;
      }
      aiResult.replaceChildren(
        h("p", { class: "muted small" }, `${res.findings.length} observaciones sobre ${res.checked} elementos revisados.`),
        h("ul", { class: "findings" }, res.findings.map((f) => h("li", { class: "finding level-medium" },
          h("div", { class: "finding-head" }, h("span", { class: "badge badge-ai" }, "IA"), h("strong", {}, f.title)),
          h("p", {}, f.detail),
          f.original ? h("blockquote", {}, f.original) : null,
          f.skills && f.skills.length ? h("div", { class: "chips" }, f.skills.map((k) =>
            h("button", { type: "button", class: "chip chip-missing", title: "Añadir a habilidades",
              onclick: (e) => { addSkill(k); e.currentTarget.replaceWith(h("span", { class: "chip chip-ok" }, k)); } },
            `+ ${k}`))) : null,
          f.suggestion ? h("div", { class: "suggestion" },
            h("span", { class: "muted small" }, "Sugerencia:"),
            h("p", {}, f.suggestion),
            h("button", { type: "button", class: "btn btn-sm",
              onclick: (e) => applySuggestion(f, e.currentTarget) }, "Aplicar")) : null,
          h("div", { class: "finding-actions" },
            f.section ? h("button", { type: "button", class: "link-btn", onclick: () => goTo(f.section, f.item) },
              "Ir") : null)))));
    } catch (err) {
      aiResult.replaceChildren(h("p", { class: "form-error" }, err.message));
    } finally {
      setBusy(aiBtn, false);
    }
  });
}

export function initReview() {
  showDismissedEl.addEventListener("change", () => renderReview(lastReview));
  document.addEventListener("cv:saved", (event) => renderReview(event.detail.review));
  document.addEventListener("cv:proposals", () => renderReview(lastReview));
  initAiReview();
}
