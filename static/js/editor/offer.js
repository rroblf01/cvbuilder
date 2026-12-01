/*
 * "Oferta" tab: keyword coverage of a job offer, CV tailored to it and cover letter draft.
 */

import { changed, flush } from "./autosave.js";
import { addSkill } from "./form.js";
import { proposals, renderTailor } from "./proposals.js";
import { state, urls } from "./state.js";
import { setBusy } from "./ui.js";

function initOfferAnalysis() {
  const offerEl = document.getElementById("offer-text");
  const offerResult = document.getElementById("offer-result");
  offerEl.value = state.data.target.offer || "";
  offerEl.addEventListener("input", () => { state.data.target.offer = offerEl.value; changed(); });

  document.getElementById("offer-btn").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    setBusy(button, true, "Analizando…");
    offerResult.replaceChildren(h("p", { class: "muted small loading" }, "Extrayendo requisitos de la oferta…"));
    try {
      await flush();
      const res = await postJSON(urls.aiOffer, {});
      const chip = (k, present) => present
        ? h("span", { class: "chip chip-ok" }, k)
        : h("button", { type: "button", class: "chip chip-missing", title: "Añadir a habilidades (solo si la tienes)",
          onclick: (e) => { addSkill(k); e.currentTarget.replaceWith(h("span", { class: "chip chip-ok" }, k)); } },
        `+ ${k}`);
      offerResult.replaceChildren(
        h("div", { class: "coverage" },
          h("div", { class: "coverage-bar" }, h("span", { class: "coverage-fill", dataset: { value: res.coverage } })),
          h("strong", {}, `${res.coverage}% de las palabras clave de la oferta aparecen en tu CV`)),
        res.missing.length ? h("div", {},
          h("h3", {}, "No aparecen en tu CV"),
          h("p", { class: "muted small" }, "Si tienes esa experiencia, menciónala con el mismo término " +
            "(en habilidades y, mejor aún, en un logro). Pulsa una para añadirla a habilidades."),
          h("div", { class: "chips" }, res.missing.map((k) => chip(k, false)))) : null,
        res.present.length ? h("div", {},
          h("h3", {}, "Ya aparecen"),
          h("div", { class: "chips" }, res.present.map((k) => chip(k, true)))) : null,
        !res.headline_in_offer ? h("p", { class: "note" },
          "Tu titular no usa términos de la oferta. Ajusta el titular al nombre del puesto para esta candidatura.") : null,
        h("p", { class: "muted small" }, res.ai_used
          ? "Requisitos extraídos con IA y verificados contra el texto de la oferta."
          : "Requisitos detectados automáticamente (sin IA)."),
      );
      const fill = offerResult.querySelector(".coverage-fill");
      if (fill) fill.style.width = `${res.coverage}%`;
    } catch (err) {
      offerResult.replaceChildren(h("p", { class: "form-error" }, err.message));
    } finally {
      setBusy(button, false);
    }
  });
}

function initTailor() {
  document.getElementById("tailor-btn").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    setBusy(button, true, "Analizando la oferta…");
    try {
      await flush();
      const res = await postJSON(urls.aiTailor, {});
      proposals.set("tailor", { title: "Adaptar a la oferta", note: res.note, ai_used: res.ai_used,
        changes: res.changes.map((c) => Object.assign({}, c)) });
    } catch (err) {
      proposals.set("tailor", { title: "Adaptar a la oferta", note: err.message, ai_used: false, changes: [] });
    } finally {
      setBusy(button, false);
    }
    renderTailor();
  });
}

function initLetter() {
  const letterBox = document.getElementById("letter-box");
  const letterText = document.getElementById("letter-text");
  letterText.value = state.data.target.letter || "";
  letterBox.hidden = !letterText.value;
  letterText.addEventListener("input", () => { state.data.target.letter = letterText.value; changed(); });

  document.getElementById("letter-btn").addEventListener("click", async (event) => {
    if (letterText.value.trim() && !window.confirm("¿Sustituir la carta actual por un borrador nuevo?")) return;
    const button = event.currentTarget;
    setBusy(button, true, "Redactando…");
    try {
      await flush();
      const res = await postJSON(urls.aiLetter, {});
      letterText.value = res.letter;
      state.data.target.letter = res.letter;
      document.getElementById("letter-notes").replaceChildren(...res.notes.map((n) => h("li", {}, n)));
      letterBox.hidden = false;
      changed();
      letterText.focus();
    } catch (err) {
      document.getElementById("letter-notes").replaceChildren(h("li", { class: "form-error" }, err.message));
      letterBox.hidden = false;
    } finally {
      setBusy(button, false);
    }
  });

  document.getElementById("letter-copy").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    try {
      await navigator.clipboard.writeText(letterText.value);
      button.textContent = "¡Copiada!";
    } catch {
      letterText.select();
      button.textContent = "Cópiala a mano";
    }
    setTimeout(() => { button.textContent = "Copiar"; }, 1800);
  });

  document.getElementById("letter-download").addEventListener("click", () => {
    const blob = new Blob([letterText.value], { type: "text/plain;charset=utf-8" });
    const link = h("a", { href: URL.createObjectURL(blob), download: `carta-${(state.title || "cv").replace(/[^\w-]+/g, "-")}.txt` });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });
}

export function initOffer() {
  initOfferAnalysis();
  initTailor();
  initLetter();
}
