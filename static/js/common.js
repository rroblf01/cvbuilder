"use strict";

(function () {
  // Confirmation for destructive forms (no inline JS: CSP friendly).
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
      event.preventDefault();
      return;
    }
    // Long running forms (PDF import): show progress and avoid double submits.
    if (form.dataset.busyLabel) {
      const submit = form.querySelector("[type=submit]");
      if (submit) {
        submit.disabled = true;
        submit.textContent = form.dataset.busyLabel;
      }
      const note = form.querySelector(".busy-note");
      if (note) {
        note.hidden = false;
        note.classList.add("loading");
      }
    }
  });

  // <dialog> openers / closers.
  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-open-dialog]");
    if (opener) {
      const dialog = document.getElementById(opener.dataset.openDialog);
      if (dialog) dialog.showModal();
    }
    const closer = event.target.closest("[data-close-dialog]");
    if (closer) closer.closest("dialog").close();
  });

  // Flash messages: click to close; they fade out after a time that depends on their length
  // and are then removed, so they never keep covering the page.
  function dismiss(el) {
    if (el.classList.contains("flash-hide")) return;
    el.classList.add("flash-hide");
    setTimeout(() => {
      const container = el.parentElement;
      el.remove();
      if (container && !container.children.length) container.remove();
    }, 500);
  }
  document.querySelectorAll(".flash").forEach((el) => {
    el.title = "Cerrar";
    el.addEventListener("click", () => dismiss(el));
    const delay = Math.min(12000, 4000 + el.textContent.length * 50);
    setTimeout(() => dismiss(el), delay);
  });
})();

/** CSRF token rendered by Django in any form of the page. */
function csrfToken() {
  const input = document.querySelector("input[name=csrfmiddlewaretoken]");
  return input ? input.value : "";
}

/** POST JSON and parse the JSON answer. Throws an Error with `status`. */
async function postJSON(url, payload, options = {}) {
  const requestBody = JSON.stringify(payload || {});
  const response = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": csrfToken(),
      "Accept": "application/json",
    },
    body: requestBody,
    // Browsers reject keepalive requests above 64 KiB: big CVs fall back to a normal request (the
    // "leave page?" prompt still protects unsaved changes).
    keepalive: Boolean(options.keepalive) && requestBody.length < 60000,
    signal: options.signal,
  });
  let body = null;
  const type = response.headers.get("Content-Type") || "";
  if (type.includes("application/json")) body = await response.json();
  if (!response.ok || body === null) {
    const error = new Error((body && (body.detail || body.error)) ||
      (response.redirected ? "Tu sesión ha caducado. Vuelve a entrar." : `Error ${response.status}`));
    error.status = response.redirected ? 401 : response.status;
    error.body = body;
    throw error;
  }
  return body;
}

/** Small DOM builder: h("div", {class: "x", onclick: fn}, child1, "text"). */
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on") && typeof value === "function") {
      el.addEventListener(key.slice(2), value);
    } else if (key === "class") {
      el.className = value;
    } else if (key === "dataset") {
      Object.assign(el.dataset, value);
    } else if (key in el && typeof value !== "string") {
      el[key] = value;
    } else {
      el.setAttribute(key, value === true ? "" : value);
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}
