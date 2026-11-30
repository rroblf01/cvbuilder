"use strict";

/*
 * CV editor.
 *
 * The form is generated from the section catalogue sent by Django. Every
 * change updates the in-memory state and schedules an autosave (debounced),
 * the server answers with the refreshed recommendations.
 */
(function () {
  const catalog = JSON.parse(document.getElementById("catalog-data").textContent);
  const initial = JSON.parse(document.getElementById("cv-data").textContent);
  const urls = document.getElementById("urls").dataset;

  const state = {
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
  state.data.design = Object.assign({ theme: "modern", accent: "blue" }, state.data.design || {});

  const editorEl = document.getElementById("editor");
  const statusEl = document.getElementById("save-status");
  let lastReview = initial.review;
  let photoUrl = initial.photo_url || "";
  const logoUrls = Object.assign({}, initial.logos || {});  // item id -> logo URL
  const LOGO_TYPES = ["experience", "education", "projects", "certifications"];
  let previousVersion = initial.previous || null;

  const uid = () => Math.random().toString(16).slice(2, 14);

  // ---------------------------------------------------------------- autosave
  const SAVE_DELAY = 900;      // ms after the last keystroke
  const SAVE_MAX_WAIT = 8000;  // never wait longer than this while typing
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

  function changed() {
    if (conflict) return;
    dirty = true;
    setStatus("Cambios sin guardar…", "pending");
    const now = Date.now();
    if (firstChangeAt === null) firstChangeAt = now;
    clearTimeout(saveTimer);
    const wait = now - firstChangeAt >= SAVE_MAX_WAIT ? 0 : SAVE_DELAY;
    saveTimer = setTimeout(save, wait);
  }

  async function save(options = {}) {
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
        if (res.previous) setPreviousVersion(res.previous);
        setStatus(dirty ? "Cambios sin guardar…" : `Guardado ${res.saved_at}`, dirty ? "pending" : "ok");
        renderReview(res.review);
        refreshPreview();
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
  async function flush() {
    while (saving) await saving;
    if (dirty) await save();
    if (conflict) throw new Error(document.getElementById("conflict-text").textContent);
  }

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

  // ---------------------------------------------------------------- fields
  function autoGrow(textarea) {
    textarea.style.height = "auto";
    textarea.style.height = `${textarea.scrollHeight + 2}px`;
  }

  function wordCount(text) {
    return (text.trim().match(/\S+/g) || []).length;
  }

  /** Build a labelled input bound to obj[key]. */
  function field(obj, def, onChange) {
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

  function iconButton(label, title, onclick, extraClass) {
    return h("button", { type: "button", class: `icon-btn ${extraClass || ""}`, title, "aria-label": title, onclick },
      label);
  }

  function move(list, index, delta) {
    const target = index + delta;
    if (target < 0 || target >= list.length) return false;
    [list[index], list[target]] = [list[target], list[index]];
    return true;
  }

  // ---------------------------------------------------------------- personal data
  const PERSONAL_FIELDS = [
    { key: "full_name", label: "Nombre y apellidos", placeholder: "Ej. Laura Martín Gómez", autocomplete: "name" },
    { key: "headline", label: "Titular / puesto objetivo",
      placeholder: "Ej. Desarrolladora backend Python | APIs y datos" },
    { key: "email", label: "Email", kind: "email", placeholder: "nombre@email.com", autocomplete: "email" },
    { key: "phone", label: "Teléfono", kind: "tel", placeholder: "+34 600 000 000", autocomplete: "tel" },
    { key: "location", label: "Ubicación", placeholder: "Ej. Valencia, España · Abierta a remoto" },
  ];

  /** Resize in the browser (no imaging library on the server) and return a JPEG blob. */
  async function resizeImage(file, maxSide = 600, type = "image/jpeg") {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    const ctx = canvas.getContext("2d");
    if (type === "image/jpeg") {  // JPEG has no transparency: paint a white background (PNG keeps it)
      ctx.fillStyle = "#fff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
    }
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    return new Promise((resolve, reject) => canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error("No se ha podido procesar la imagen."))), type, 0.88));
  }

  async function sendPhoto(url, blob, field = "photo") {
    const body = new FormData();
    if (blob) body.append(field, blob, field === "logo" ? "logo.png" : "foto.jpg");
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

  function emptyItem(type) {
    const item = { id: uid() };
    for (const def of catalog.sections[type].fields) item[def.key] = def.kind === "checkbox" ? false : "";
    return item;
  }

  /** Same rule as the server (cvs/render.py): both months included, current jobs until today. */
  function durationText(item) {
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

  /** Logo of the company / school of an entry (stored apart from the CV data). */
  function logoBox(item) {
    const box = h("div", { class: "logo-box span-2" });
    const message = h("small", { class: "muted" });
    const url = (name) => urls[name].replace("ITEMID", item.id);
    const render = () => {
      const current = logoUrls[item.id];
      const fileInput = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", hidden: true });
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
        h("small", { class: "muted" }, "Opcional: logo de la empresa o del centro (PNG con fondo transparente)."),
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

  function renderEditor() {
    editorEl.replaceChildren(personalCard(), ...state.data.sections.map(sectionCard));
  }

  /** Re-render after a structural change, keeping the scroll position. */
  function rerender() {
    const y = window.scrollY;
    const paneY = editorEl.parentElement.scrollTop;
    renderEditor();
    window.scrollTo(0, y);
    editorEl.parentElement.scrollTop = paneY;
    changed();
  }

  // Add section control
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

  // Title & language
  const titleEl = document.getElementById("cv-title");
  titleEl.value = state.title;
  titleEl.addEventListener("input", () => { state.title = titleEl.value; document.title = `${titleEl.value} · CV Builder`; changed(); });
  const langEl = document.getElementById("cv-language");
  langEl.value = state.language;
  langEl.addEventListener("change", () => { state.language = langEl.value; changed(); });

  // ---------------------------------------------------------------- navigation helpers
  function goTo(sectionId, itemId) {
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

  // ---------------------------------------------------------------- recommendations
  const LEVEL_LABEL = { high: "Importante", medium: "Recomendado", low: "Sugerencia", tip: "Guía" };
  const showDismissedEl = document.getElementById("show-dismissed");
  showDismissedEl.addEventListener("change", () => renderReview(lastReview));

  function toggleDismiss(id) {
    const list = state.data.dismissed;
    const pos = list.indexOf(id);
    if (pos >= 0) list.splice(pos, 1); else list.push(id);
    // Optimistic update while the save is in flight.
    for (const f of [...lastReview.findings, ...lastReview.guide]) if (f.id === id) f.dismissed = pos < 0;
    renderReview(lastReview);
    changed();
  }

  // ---------------------------------------------------------------- AI fixes for recommendations
  const aiEnabled = Boolean(document.getElementById("ai-btn"));
  const proposals = new Map();  // finding id -> {title, note, ai_used, changes}
  const OP_LABEL = { add: "Añadir", remove: "Quitar", modify: "Modificar" };
  const foldText = (t) => (t || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim();
  const cleanLine = (l) => l.replace(/^[\s\-•*·–—]+/, "").trim();

  function sectionById(id) {
    return state.data.sections.find((s) => s.id === id);
  }

  function ensureSection(type) {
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

  const isEmptyItem = (item) => Object.entries(item).every(([k, v]) => k === "id" || !v);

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

  function proposalBox(findingId) {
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
  function refreshProposals() {
    renderReview(lastReview);
    renderTailor();
  }

  function renderTailor() {
    const box = document.getElementById("tailor-result");
    if (box) box.replaceChildren(...[proposalBox("tailor")].filter(Boolean));
  }

  async function requestFix(finding, button) {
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

  // ---------------------------------------------------------------- tabs & preview
  const frame = document.getElementById("preview-frame");
  let activeTab = "tips";
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      activeTab = tab.dataset.tab;
      document.querySelectorAll(".tab").forEach((t) => {
        t.classList.toggle("active", t === tab);
        t.setAttribute("aria-selected", String(t === tab));
      });
      document.querySelectorAll(".tab-panel").forEach((p) => { p.hidden = p.dataset.panel !== activeTab; });
      if (activeTab === "preview") refreshPreview("visible");
    });
  });

  // Scale the desktop-width preview to the width of the panel.
  const PREVIEW_WIDTH = 900;  // > the CV's narrow-screen breakpoint (800px), like a printed page
  const viewport = document.getElementById("preview-viewport");
  function fitPreview() {
    const width = viewport.clientWidth;
    if (!width) return;  // panel hidden
    const scale = width / PREVIEW_WIDTH;
    frame.style.transform = `scale(${scale})`;
    frame.style.height = `${viewport.clientHeight / scale}px`;
  }
  new ResizeObserver(fitPreview).observe(viewport);

  // A second, off-screen frame with a desktop width measures the page count after every save
  // (a hidden display:none iframe is not laid out, so the visible preview cannot be used for that).
  const measureFrame = h("iframe", { title: "", "aria-hidden": "true", tabindex: "-1" });
  Object.assign(measureFrame.style, { position: "absolute", left: "-10000px", top: "0", width: "1100px",
    height: "800px", visibility: "hidden", border: "0" });
  document.body.append(measureFrame);

  let previewTimer = null;
  function refreshPreview(force) {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => {
      measureFrame.src = `${frame.dataset.src}?measure=1&t=${Date.now()}`;
      if (activeTab === "preview" || force === "visible") {
        const scrollY = frame.contentWindow ? frame.contentWindow.scrollY : 0;
        frame.addEventListener("load", () => frame.contentWindow.scrollTo(0, scrollY), { once: true });
        frame.src = `${frame.dataset.src}?t=${Date.now()}`;
      }
    }, force ? 0 : 1200);
  }

  function showPages(pages) {
    for (const id of ["pages-indicator", "pages-indicator-design"]) {
      const el = document.getElementById(id);
      el.hidden = false;
      el.dataset.state = pages > 2 ? "warn" : "ok";
      el.textContent = pages > 2
        ? `Extensión estimada: ≈ ${pages} páginas. Lo recomendable son 1-2: recorta lo menos relevante para el puesto.`
        : `Extensión estimada: ≈ ${pages} página${pages > 1 ? "s" : ""} ✓`;
    }
  }

  measureFrame.addEventListener("load", () => {
    const doc = measureFrame.contentDocument;
    if (!doc) return;
    const read = () => doc.documentElement.dataset.pages && showPages(Number(doc.documentElement.dataset.pages));
    if (!read()) doc.addEventListener("cv:pages", (event) => showPages(event.detail), { once: true });
  });

  // ---------------------------------------------------------------- design
  function renderDesign() {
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

  // ---------------------------------------------------------------- public link
  (function shareLink() {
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
      const clean = slugEl.value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase()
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
  })();

  // ---------------------------------------------------------------- job offer
  const offerEl = document.getElementById("offer-text");
  const offerResult = document.getElementById("offer-result");
  offerEl.value = state.data.target.offer || "";
  offerEl.addEventListener("input", () => { state.data.target.offer = offerEl.value; changed(); });

  function addSkill(keyword) {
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

  function setBusy(button, busy, label) {
    button.disabled = busy;
    if (busy) {
      button.dataset.label = button.textContent;
      button.textContent = label;
    } else if (button.dataset.label) {
      button.textContent = button.dataset.label;
    }
  }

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

  // ---------------------------------------------------------------- tailor CV & cover letter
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

  // ---------------------------------------------------------------- AI review
  const aiBtn = document.getElementById("ai-btn");
  const aiResult = document.getElementById("ai-result");

  function findItem(itemId) {
    for (const section of state.data.sections) {
      for (const item of section.items || []) if (item.id === itemId) return item;
    }
    return null;
  }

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

  if (aiBtn) {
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

  // ---------------------------------------------------------------- version history (1 previous version)
  function setPreviousVersion(info) {
    previousVersion = info;
    const button = document.getElementById("version-btn");
    button.disabled = !info;
    button.title = info ? `Versión anterior del ${info.label}` : "Todavía no hay versión anterior";
    document.getElementById("version-info").textContent = info
      ? `Versión anterior guardada el ${info.label}.` : "Todavía no hay ninguna versión anterior.";
    document.getElementById("version-view").hidden = !info;
    document.getElementById("version-restore").disabled = !info;
  }

  /** Keep the current (saved) content as the previous version, before applying several changes at once. */
  async function checkpoint() {
    await flush();
    const res = await postJSON(urls.versionSave, {});
    setPreviousVersion(res.previous);
  }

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

  // ---------------------------------------------------------------- start
  renderEditor();
  renderReview(lastReview);
  renderDesign();
  setPreviousVersion(previousVersion);
  refreshPreview(true);  // loads the preview in the background to measure the page count
})();
