"use strict";

// ------------------------------------------------------------------ Hilfsfunktionen

const app = document.getElementById("app");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch { /* keine JSON-Antwort */ }
  if (!res.ok) {
    const d = data && data.detail;
    throw new Error(typeof d === "string" ? d : d ? JSON.stringify(d) : `${res.status} ${res.statusText}`);
  }
  return data;
}

/** action: {label, run} zeigt einen Knopf in der Meldung und lässt sie länger stehen. */
function toast(msg, kind = "info", action = null) {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  if (action) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = action.label;
    btn.onclick = () => { el.remove(); action.run(); };
    el.append(btn);
  }
  document.getElementById("toasts").append(el);
  setTimeout(() => el.remove(), kind === "error" || action ? 8000 : 3500);
}

async function guarded(fn) {
  try { return await fn(); } catch (e) { toast(e.message, "error"); return undefined; }
}

const fmtDate = (iso) => {
  if (!iso) return "";
  const [y, m, d] = iso.slice(0, 10).split("-");
  return `${d}.${m}.${y}`;
};

const STATUS_LABEL = {
  neu: "wartet", analyse: "wird analysiert …", bereit: "zu prüfen",
  abgelegt: "abgelegt", verworfen: "verworfen", fehler: "Fehler",
};

// ------------------------------------------------------------------ Zustand & Routing

const state = {
  view: null, status: null, settings: null, senders: {}, batch: null, showDone: false, showDiscarded: false,
  pending: {}, lightbox: null, zoom: {}, finished: null,
};

window.addEventListener("hashchange", route);
window.addEventListener("DOMContentLoaded", async () => {
  await refreshStatus();
  state.settings = await api("GET", "/api/settings");
  // Erster Start: gleich zu den Ordnern
  if (!location.hash && state.status && !state.status.configured) location.replace("#/einstellungen");
  route();
  setInterval(tick, 3000);
});

function route() {
  const h = location.hash || "#/";
  let m;
  closeLightbox();
  // Stapel prüfen: ein Dokument je Bildschirmhöhe, leichtes Einrasten beim Scrollen
  document.documentElement.classList.toggle("review-mode", /^#\/stapel\/\d+/.test(h));
  if ((m = h.match(/^#\/stapel\/(\d+)/))) showBatch(Number(m[1]));
  else if (h.startsWith("#/einstellungen")) showSettings();
  else if (h.startsWith("#/statistik")) showStats();
  else showQueue();
  if (state.view !== "queue") state.finished = null;  // Erfolgsmeldung nur, bis man weitergeht
  const nav = h.startsWith("#/einstellungen") ? "settings" : h.startsWith("#/statistik") ? "stats" : "queue";
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === nav));
}

async function refreshStatus() {
  try { state.status = await api("GET", "/api/status"); } catch { return; }
  const s = state.status;
  const ws = document.getElementById("worker-status");
  if (s.worker.current) ws.innerHTML = `<span class="spinner"></span> ${esc(s.worker.current)}`;
  else if (s.worker.last_error) ws.innerHTML = `<span class="warn">⚠ ${esc(s.worker.last_error)}</span>`;
  else if (s.configured && !s.inbox_ok) ws.innerHTML = `<span class="warn">⚠ Eingangsordner nicht erreichbar</span>`;
  else ws.textContent = s.configured ? "Überwacht den Eingangsordner" : "";
  const c = document.getElementById("open-count");
  c.hidden = !s.open_count;
  c.textContent = s.open_count;
  showUpdateResult(s.update && s.update.result);
}

async function tick() {
  await refreshStatus();
  if (state.view === "queue") renderQueue();
  const cur = state.batch;
  if (state.view !== "batch" || !cur) return;
  const busy = ["neu", "analyse"].includes(cur.status) || cur.ki_pending > 0;
  if (!busy) return;
  const b = await api("GET", `/api/batches/${cur.id}`).catch(() => null);
  if (!b || state.batch !== cur) return;
  if (b.status !== cur.status) { state.batch = b; renderBatch(); return; }
  const shape = (x) => JSON.stringify(x.layout.map((l) => [l.blank, l.split_before, l.unsure, l.ki]));
  const editing = app.querySelector("form.fields[data-dirty]") ||
    (document.activeElement && app.contains(document.activeElement) && document.activeElement.closest("form.fields"));
  if (shape(b) !== shape(cur)) {
    // Die KI hat eine Trennstelle entschieden: komplett neu zeichnen, aber nicht mitten in einer Eingabe
    if (!editing) { state.batch = b; renderBatch(); }
    return;
  }
  // Nur Dokumente neu zeichnen, deren KI-Ergebnis neu ist und die gerade niemand bearbeitet
  const oldDocs = Object.fromEntries(cur.docs.map((d) => [d.key, JSON.stringify(d)]));
  state.batch = b;
  const { docs, shown } = displayGroups(b);
  docs.forEach((d, di) => {
    if (oldDocs[d.key] === JSON.stringify(d)) return;
    const sec = app.querySelector(`section.doc[data-key="${d.key}"]`);
    const form = sec && sec.querySelector("form.fields");
    if (!sec) return;
    if (form && !form.elements.date.disabled && !d.filed && (form.dataset.dirty || form.contains(document.activeElement))) {
      syncForm(form, d);  // wird gerade bearbeitet: nur unberührte Felder angleichen
      return;
    }
    sec.outerHTML = docSection(b, d, di, shown[di], docs[di - 1]);
  });
  updateHead();
}

function updateHead() {
  const el = app.querySelector(".rh-ki");
  if (!el || !state.batch) return;
  const n = state.batch.ki_pending;
  el.innerHTML = n ? `<span class="spinner"></span> KI prüft noch ${n} Punkt${n === 1 ? "" : "e"}` : "";
  updateStickyHeight();
}

// ------------------------------------------------------------------ Warteschlange

function setupBanner(onSettings = false) {
  if (state.status && state.status.configured) return "";
  if (onSettings) return `<div class="banner">Willkommen bei Bob! Wähle zuerst, wo der Scanner speichert
    (Eingangsordner) und wohin abgelegt wird (Archivordner), und klicke unten auf <b>Speichern</b>.</div>`;
  return `<div class="banner">Willkommen! Lege zuerst in den
    <a href="#/einstellungen">Einstellungen</a> fest, wo der Scanner speichert (Eingangsordner) und wohin
    abgelegt wird (Archivordner).</div>`;
}

async function showQueue() {
  state.view = "queue";
  state.batch = null;
  await renderQueue();
}

async function renderQueue() {
  const [all, discarded] = await Promise.all([
    api("GET", `/api/batches?all=${state.showDone}`).catch((e) => { toast(e.message, "error"); return []; }),
    api("GET", "/api/batches?status=verworfen").catch(() => []),
  ]);
  if (state.view !== "queue") return;
  const list = all.filter((b) => b.status !== "verworfen");
  const items = list.map((b) => {
    const meta = [];
    if (b.page_count) meta.push(`${b.page_count} Seiten`);
    if (b.doc_count) meta.push(`${b.doc_count} Dokumente`);
    if (b.filed_count) meta.push(`${b.filed_count} abgelegt`);
    return `<li><a class="batch-item st-${b.status}" href="#/stapel/${b.id}">
      <span class="bi-name">${esc(b.filename)}</span>
      <span class="bi-meta">${esc(meta.join(" · "))}${b.error ? ` · <span class="warn">${esc(b.error)}</span>` : ""}</span>
      <span class="bi-date">${esc(fmtDate(b.created_at))}</span>
      <span class="badge st-${b.status}">${STATUS_LABEL[b.status] || b.status}</span></a></li>`;
  }).join("");
  const open = list.filter((b) => b.status === "fehler" || (b.status === "bereit" && (!b.doc_count || b.filed_count < b.doc_count)));
  app.innerHTML = `${setupBanner()}${finishedCard(list)}
    <div class="page-head">
      <h1>Warteschlange</h1>
      <div class="ph-actions">
        <label class="check"><input type="checkbox" id="show-done" ${state.showDone ? "checked" : ""}> Erledigte anzeigen</label>
        ${open.length ? `<button data-act="reanalyze-all" title="Offene Dokumente in allen Stapeln neu analysieren. Abgelegte bleiben unverändert.">Alles neu analysieren</button>` : ""}
      </div>
    </div>
    ${list.length ? `<ul class="batch-list">${items}</ul>`
      : `<p class="empty">Keine offenen Stapel. Neue Scans im Eingangsordner erscheinen hier automatisch.</p>`}
    ${discardedSection(discarded)}`;
  document.getElementById("show-done").onchange = (e) => { state.showDone = e.target.checked; renderQueue(); };
  const det = app.querySelector("details.discarded");
  if (det) det.ontoggle = () => { state.showDiscarded = det.open; };
}

// ---- Stapel fertig: schließen und feiern

const FINISHED_LINES = [
  "Können wir das ablegen? Jo, wir haben das abgelegt!",
  "Der Papierstapel hat den Kampf verloren. Nach Punkten und nach Seiten.",
  "Irgendwo weint gerade ein leerer Aktenordner.",
  "Selbst der Locher ist beeindruckt, und der hat schon viel durchgemacht.",
  "Ordnung ist das halbe Leben. Die andere Hälfte hast du jetzt frei.",
  "Der Schreibtisch darunter war also doch aus Holz.",
  "Die Büroklammern können sich jetzt entspannen.",
  "Sauberer als ein frisch geleerter Papierkorb.",
  "Das Finanzamt wäre stolz. Es sagt es nur nicht.",
  "Schneller weg als Kekse in der Kaffeeküche.",
];

/** Vergleichslängen in Metern, aufsteigend. */
const LENGTHS = [
  [2, "ein Bett"], [2.74, "eine Tischtennisplatte"], [4, "ein Kleinwagen"], [7.32, "ein Fußballtor"],
  [8.95, "der Weltrekord im Weitsprung"], [12, "ein Linienbus"], [18, "ein Gelenkbus"], [33, "ein Blauwal"],
  [50, "ein olympisches Schwimmbecken"], [105, "ein Fußballfeld"],
];

/** Spruch oder Vergleich zum fertigen Stapel, nie zweimal hintereinander derselbe. */
function finishedLine(pages) {
  const lines = [...FINISHED_LINES];
  const meters = pages * 0.297;  // A4 hochkant aneinandergelegt
  const than = LENGTHS.filter(([m]) => m < meters).pop();
  if (than) {
    const text = `Aneinandergelegt sind das ${num(meters, 1)} Meter Papier. Das ist länger als ${than[1]}.`;
    lines.push(text, text, text);  // passt genau zu diesem Stapel, darf also öfter kommen
  }
  const fresh = lines.filter((l) => l !== state.lastLine);
  state.lastLine = fresh[Math.floor(Math.random() * fresh.length)];
  return state.lastLine;
}

/** Ist alles abgelegt, den Stapel schließen. undoKeys: was „Rückgängig“ in der Erfolgsmeldung zurücknimmt. */
function closeIfFinished(b, undoKeys) {
  if (b.status !== "abgelegt") return false;
  // Inzwischen woanders hingegangen: dort nicht stören
  if (location.hash !== `#/stapel/${b.id}`) { toast(`${b.filename}: alles abgelegt`, "ok", undoAction(b.id, undoKeys)); return true; }
  state.finished = {
    id: b.id, filename: b.filename, docs: b.docs.length, undoKeys,
    line: finishedLine(b.layout.filter((l) => !l.blank).length),
  };
  location.hash = "#/";
  window.scrollTo(0, 0);
  return true;
}

function finishedCard(list) {
  const f = state.finished;
  if (!f) return "";
  const next = list.filter((b) => b.id !== f.id && b.status === "bereit" && b.filed_count < b.doc_count)[0];
  return `<div class="finished">
      ${icon("check")}
      <div class="fin-text">
        <h2>${f.docs === 1 ? "Geschafft! Das Dokument ist abgelegt." : `Geschafft! ${f.docs === 2 ? "Beide" : `Alle ${f.docs}`} Dokumente sind abgelegt.`}</h2>
        <p>${esc(f.line)}</p>
        <div class="fin-actions">
          ${next ? `<a class="button primary" href="#/stapel/${next.id}" title="${esc(next.filename)}">Nächster Stapel</a>` : ""}
          <button data-act="undo-finished">${icon("undo")}${f.undoKeys.length === 1 && f.docs > 1 ? "Letztes rückgängig" : "Rückgängig"}</button>
          <a href="#/stapel/${f.id}" title="${esc(f.filename)}">Stapel ansehen</a>
        </div>
      </div>
      <button class="fin-close" data-act="close-finished" title="Meldung schließen" aria-label="Meldung schließen">${icon("close")}</button>
    </div>`;
}

function discardedSection(list) {
  if (!list.length) return "";
  const items = list.map((b) => `<li class="discarded-item">
      <a class="batch-item st-verworfen" href="#/stapel/${b.id}">
        <span class="bi-name">${esc(b.filename)}</span>
        <span class="bi-meta">${esc([b.page_count ? `${b.page_count} Seiten` : "", b.doc_count ? `${b.doc_count} Dokumente` : ""]
          .filter(Boolean).join(" · "))}</span>
        <span class="bi-date">verworfen am ${esc(fmtDate(b.updated_at))}</span>
        <span class="badge st-verworfen">verworfen</span></a>
      <button data-act="restore" data-id="${b.id}" title="Scan-Datei zurück in den Eingang holen und weiter prüfen">${icon("undo")}Zurückholen</button>
    </li>`).join("");
  return `<details class="discarded" ${state.showDiscarded ? "open" : ""}>
      <summary>Verworfen (${list.length})</summary>
      <ul class="batch-list">${items}</ul>
    </details>`;
}

// ------------------------------------------------------------------ Stapel prüfen

async function showBatch(id) {
  state.view = "batch";
  app.innerHTML = `<p class="empty">Lade …</p>`;
  const b = await guarded(() => api("GET", `/api/batches/${id}`));
  if (!b) { location.hash = "#/"; return; }
  state.batch = b;
  state.senders = await api("GET", "/api/senders").catch(() => ({}));
  renderBatch();
  const first = [...app.querySelectorAll("form.fields")].find((f) => !f.elements.date.disabled);
  if (first) focusForm(first, false);
}

/** Seiten je Dokument für die Anzeige: Inhaltsseiten + nachfolgende Leerseiten. */
function displayGroups(b) {
  const docs = [...b.docs].sort((x, y) => x.pages[0] - y.pages[0]);
  const owner = new Array(b.layout.length).fill(null);
  docs.forEach((d, di) => d.pages.forEach((p) => { owner[p] = di; }));
  const shown = docs.map(() => []);
  let cur = docs.length ? 0 : null;
  const orphans = [];
  for (let i = 0; i < b.layout.length; i++) {
    if (owner[i] !== null) { cur = owner[i]; shown[cur].push(i); }
    else if (cur !== null) shown[cur].push(i);
    else orphans.push(i);
  }
  return { docs, shown, orphans };
}

function renderBatch() {
  const b = state.batch;
  if (!b || state.view !== "batch") return;
  const scroll = window.scrollY;
  rememberStrips();
  const head = `<div class="review-head">
      <a href="#/" class="back" title="Zurück zur Warteschlange">${icon("back")}<span>Warteschlange</span></a>
      <div class="rh-title"><h1 title="${esc(b.filename)}">${esc(b.filename)}</h1>
        <span class="rh-meta">${b.page_count ? `${b.page_count} Seiten · ` : ""}${b.docs.length} Dokumente ·
        ${b.docs.filter((d) => d.filed).length} abgelegt</span>
        <span class="badge st-${b.status}">${STATUS_LABEL[b.status]}</span>
        <span class="rh-ki"></span></div>
      <div class="rh-actions">
        ${b.status === "bereit" || b.status === "fehler" ? `<button data-act="reanalyze" title="Offene Dokumente neu analysieren (Korrekturen daran gehen verloren). Abgelegte bleiben unverändert.">Neu analysieren</button>` : ""}
        ${["bereit", "fehler", "neu"].includes(b.status) ? `<button data-act="discard" class="danger">Stapel verwerfen</button>` : ""}
        ${b.status === "verworfen" ? `<button data-act="restore" class="primary" title="Scan-Datei zurück in den Eingang holen und weiter prüfen">${icon("undo")}Zurückholen</button>` : ""}
        ${b.status === "bereit" ? `<button data-act="file-all" class="primary">Alle ablegen</button>` : ""}
      </div></div>`;

  if (b.status === "neu" || b.status === "analyse") {
    app.innerHTML = head + `<p class="empty"><span class="spinner"></span> Der Stapel wird gerade analysiert …</p>`;
    return;
  }
  if (b.status === "fehler") {
    app.innerHTML = head + `<div class="banner error">${esc(b.error)}</div>`;
    return;
  }

  const dup = b.duplicates.length
    ? `<div class="banner warn">⚠ Diese Datei wurde schon einmal eingelesen:
       ${b.duplicates.map((d) => `<a href="#/stapel/${d.id}">${esc(d.filename)}</a> (${STATUS_LABEL[d.status]})`).join(", ")}</div>`
    : "";
  const discardedNote = b.status === "verworfen"
    ? `<div class="banner warn">Dieser Stapel wurde verworfen. Die Scan-Datei liegt unter
       <code>${esc(b.source_path)}</code>. Mit <b>Zurückholen</b> kommt er wieder in die Warteschlange.</div>` : "";
  const archiveWarn = state.status && !state.status.archive_ok
    ? `<div class="banner warn">⚠ Archivordner ist nicht eingerichtet oder nicht erreichbar. <a href="#/einstellungen">Einstellungen</a></div>` : "";

  const { docs, shown, orphans } = displayGroups(b);
  const sections = docs.map((d, di) => docSection(b, d, di, shown[di], docs[di - 1])).join("");
  const orphanHtml = orphans.length
    ? `<section class="doc"><div class="doc-body"><div class="strip">${orphans.map((i) => tile(b, i, b.status !== "bereit")).join("")}</div>
       <p class="empty">Keine Inhaltsseiten erkannt. Hole eine Seite mit ${icon("undo")} zurück, falls sie nicht leer ist.</p></div></section>` : "";
  app.innerHTML = head + discardedNote + dup + archiveWarn + `<div class="docs">${sections}${orphanHtml}</div>`;
  updateHead();
  restoreStrips();
  window.scrollTo(0, scroll);
}

// ---- Zoomen mit der Touchpad-Geste: nur die Seiten, nicht die ganze Oberfläche

const MAX_ZOOM = 5;

/** Neuer Zoom nach einem Schritt. Der Browser meldet die Zwei-Finger-Geste als Mausrad mit Strg. */
function zoomStep(z, e) {
  const delta = e.deltaMode ? e.deltaY * 16 : e.deltaY; // Firefox zählt beim Mausrad in Zeilen
  const next = z * Math.exp(-Math.max(-25, Math.min(25, delta)) * 0.01);
  return next < 1.02 ? 1 : Math.min(MAX_ZOOM, next);
}

/** Lädt das Seitenbild feiner nach; bis es da ist, bleibt das bisherige stehen. */
function sharpen(img) {
  const src = img.getAttribute("src");
  const fine = src.replace("?w=1100", "?w=1600");
  if (fine === src || img.dataset.fine === fine) return;
  img.dataset.fine = fine;
  const pre = new Image();
  pre.onload = () => { if (img.getAttribute("src") === src) img.src = fine; };
  pre.src = fine;
}

const stripKey = (strip) => `${state.batch.id}:${strip.closest("section.doc").dataset.key || ""}`;

function setStripZoom(strip, z) {
  strip.classList.toggle("zoomed", z > 1);
  strip.style.setProperty("--zoom", z);
}

/** Zoom und Ausschnitt überstehen das Neuzeichnen, z. B. wenn ein Vorschlag der KI eintrifft. */
function rememberStrips() {
  app.querySelectorAll(".strip.zoomed").forEach((s) => {
    const kept = state.zoom[s.dataset.zoomKey];
    if (kept) Object.assign(kept, { left: s.scrollLeft, top: s.scrollTop });
  });
}

function restoreStrips() {
  app.querySelectorAll(".strip").forEach((s) => {
    const kept = state.zoom[s.dataset.zoomKey = stripKey(s)];
    if (!kept) return;
    setStripZoom(s, kept.z);
    s.scrollLeft = kept.left;
    s.scrollTop = kept.top;
  });
}

app.addEventListener("wheel", (e) => {
  const strip = e.ctrlKey && e.target.closest(".strip");
  if (!strip) return;
  e.preventDefault();
  const old = state.zoom[strip.dataset.zoomKey]?.z || 1;
  const z = zoomStep(old, e);
  if (z === old) return;
  // Die Stelle unter dem Mauszeiger bleibt, wo sie ist
  const away = (t) => { const r = t.getBoundingClientRect(); return Math.max(r.left - e.clientX, e.clientX - r.right, 0); };
  const thumb = [...strip.querySelectorAll(".thumb")].reduce((a, t) => (away(t) < away(a) ? t : a));
  const r = thumb.getBoundingClientRect();
  const fx = (e.clientX - r.left) / r.width;
  const fy = (e.clientY - r.top) / r.height;
  setStripZoom(strip, z);
  const n = thumb.getBoundingClientRect();
  strip.scrollLeft += n.left + fx * n.width - e.clientX;
  strip.scrollTop += n.top + fy * n.height - e.clientY;
  if (z > 1) {
    state.zoom[strip.dataset.zoomKey] = { z, left: strip.scrollLeft, top: strip.scrollTop };
    sharpen(thumb.querySelector("img"));
  } else delete state.zoom[strip.dataset.zoomKey];
}, { passive: false });

/** Einfache Strichsymbole (24er Raster), Farbe folgt dem Text. */
const ICONS = {
  up: '<path d="m5 12 7-7 7 7"/><path d="M12 19V5"/>',
  folder: '<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-8l-2-3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
  folderPlus: '<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-8l-2-3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/><path d="M12 10v6"/><path d="M9 13h6"/>',
  drive: '<rect x="2" y="13" width="20" height="7" rx="2"/><path d="m5 13 2.5-8h9L19 13"/><path d="M6 16.5h.01"/>',
  back: '<path d="M19 12H5"/><path d="m12 19-7-7 7-7"/>',
  prev: '<path d="m15 18-6-6 6-6"/>',
  next: '<path d="m9 18 6-6-6-6"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  close: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  undo: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
  rotate: '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>',
  merge: '<path d="M5 3h14"/><path d="m18 13-6-6-6 6"/><path d="M12 7v14"/>',
  flag: '<path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><path d="M4 22v-7"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5"/><path d="M12 3v12"/>',
  inbox: '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
};
function icon(name) {
  return `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;
}

/** Höhe von Kopfzeile + Stapelkopf, damit ein Dokument genau die restliche Fensterhöhe füllt. */
function updateStickyHeight() {
  const rh = app.querySelector(".review-head");
  if (!rh) return;
  const top = document.querySelector(".topbar").offsetHeight;
  document.documentElement.style.setProperty("--sticky-h", `${top + rh.offsetHeight}px`);
}
window.addEventListener("resize", updateStickyHeight);

function docSection(b, d, di, pages, prev) {
  const first = d.pages[0];
  const lay = b.layout[first];
  const filed = !!d.filed;
  const locked = filed || b.status !== "bereit";
  const reasons = di > 0 ? (lay.reasons || []).map(esc).join("<br>") : "";
  const range = d.pages.length > 1 ? `Seiten ${d.pages[0] + 1}–${d.pages[d.pages.length - 1] + 1}` : `Seite ${first + 1}`;
  const sep = `<div class="doc-sep ${di > 0 && lay.unsure ? "unsure" : ""}">
      <strong>Dokument ${di + 1}</strong><span>${range}</span>
      ${di > 0 && lay.unsure ? `<span>⚠ Unsichere Trennung${lay.ki === "ja" ? " (KI: neues Dokument)" : ""}, bitte prüfen</span>` : ""}
      ${d.ki === "wartet" && !filed ? `<span class="ki-badge"><span class="spinner"></span> KI prüft</span>` : ""}
      ${reasons ? `<details><summary>Warum getrennt?</summary><div class="reasons">${reasons}</div></details>` : ""}
      ${filed ? `<span class="ok">✓ abgelegt</span>` : ""}
      ${!filed && (d.duplicates || []).length ? `<span class="dup" title="${esc(d.duplicates.map((x) => `${x.path} (${Math.round(x.similarity * 100)} %)`).join("\n"))}">⚠ Wohl schon im Archiv: ${esc(d.duplicates[0].path.split(/[\\/]/).slice(-3).join(" › "))}</span>` : ""}
      ${di > 0 && !locked && !(prev && prev.filed) ? `<button data-act="merge" data-page="${first}">${icon("merge")}Mit vorherigem zusammenführen</button>` : ""}
    </div>`;
  const strip = [];
  pages.forEach((i, n) => {
    if (n > 0 && !b.layout[i].blank && !locked) {
      const l = b.layout[i];
      const why = (l.reasons || []).join("\n");
      strip.push(`<button class="cut ${l.unsure ? "unsure" : ""} ${l.ki === "wartet" ? "ki" : ""}" data-act="split" data-page="${i}"
        title="Hier trennen${why ? `\n\nBewertung:\n${esc(why)}` : ""}">✂</button>`);
    }
    strip.push(tile(b, i, locked));
  });
  return `<section class="doc ${filed ? "filed" : ""}" data-key="${d.key}">
    ${sep}
    <div class="doc-body">
      <div class="strip">${strip.join("")}</div>
      ${fieldsForm(d, filed, filed || b.status === "verworfen")}
    </div></section>`;
}

function tile(b, i, locked) {
  const l = b.layout[i];
  const rot = l.rotate || 0;
  const tf = `transform: rotate(${rot}deg)${rot % 180 ? " scale(0.7)" : ""}`;
  return `<figure class="page ${l.blank ? "blank" : ""}" data-page="${i}">
    <div class="thumb" data-act="zoom" data-page="${i}">
      <img loading="lazy" src="/api/batches/${b.id}/pages/${i}.png?w=1100" alt="Seite ${i + 1}" style="${tf}"></div>
    <figcaption>S. ${i + 1}${l.blank ? " · leer" : ""}</figcaption>
    ${locked ? "" : `<div class="page-actions">
      <button data-act="rotate" data-page="${i}" title="Um 90° drehen">${icon("rotate")}</button>
      <button data-act="blank" data-page="${i}" title="${l.blank ? "Wiederherstellen" : "Als Leerseite entfernen"}">${icon(l.blank ? "undo" : "close")}</button>
    </div>`}
  </figure>`;
}

const HINT_LABEL = {
  "Rücksendezeile": "aus der Rücksendezeile", "Briefkopf": "aus dem Briefkopf",
  "bekannter Absender": "bekannter Absender", "KI": "Vorschlag der KI", "von dir": "",
  "Stichwörter": "aus Stichwörtern", "Überschrift": "aus der Überschrift", "Betreffzeile": "aus der Betreffzeile", "teuerster Artikel": "teuerster Artikel",
  "Kassenbon": "Kassenbon", "gelernter Absender": "gelernter Absender", "gelernt": "gelernt",
  "deine Korrektur": "aus deiner Korrektur", "gelernte Vorlage": "gelernte Betreff-Vorlage",
};

function hintFor(d, field, filed) {
  if (filed) return "";
  let h = (d.hints || {})[field] || "";
  const confirmed = h.endsWith(" + KI");
  if (confirmed) h = h.slice(0, -5);
  const unsure = (d.unsure || []).includes(field) && d[field];
  let text = h ? (HINT_LABEL[h] ?? h.replace(/^Dokumenttyp /, "Dokumenttyp: ").replace(/^Merkmal /, "erkannt an ")) : "";
  if (confirmed) text = `${text} · KI bestätigt`;
  if (unsure) text = `${text ? text + " · " : ""}bitte prüfen`;
  return text ? `<small class="hint ${unsure ? "warn" : ""}">${esc(text)}</small>` : "";
}

function fieldsForm(d, filed, readonly = filed) {
  const cats = state.settings.categories.includes(d.category) || !d.category
    ? state.settings.categories : [...state.settings.categories, d.category];
  const allSenders = [...new Set(Object.values(state.senders).flat())].sort((a, b) => a.localeCompare(b, "de"));
  const catSenders = state.senders[d.category] || [];
  const senderOpts = [...new Set([...catSenders, ...allSenders])];
  const dis = readonly ? "disabled" : "";
  const err = d.errors || {};
  return `<form class="fields" data-key="${d.key}" autocomplete="off">
    <div class="date-field"><label class="${dateUnsure(d, filed) ? "unsure" : ""}">Datum
      <input data-date="text" value="${esc(dateText(d.date))}" placeholder="TT.MM.JJJJ, MM.JJJJ oder JJJJ" ${dis}></label>
      <input name="date" value="${esc(d.date)}" hidden ${dis}>
      ${readonly ? "" : `<div class="date-tools">
        <button type="button" data-date="day" title="Tag im Kalender wählen">Kalender</button>
        <button type="button" data-date="month" title="Tag weglassen">nur Monat</button>
        <button type="button" data-date="year" title="Tag und Monat weglassen">nur Jahr</button>
        <button type="button" data-date="mark" title="Zeig Bob, wo das Datum im Scan steht. Er merkt sich das beim Ablegen.">Im Scan markieren</button>
        <input type="date" data-date="picker" tabindex="-1" aria-hidden="true">
      </div>`}
    </div>
    <label class="${unsureCls(d, "category", filed)}">Kategorie
      <select name="category" ${dis}>
        <option value="">– wählen –</option>
        ${cats.map((c) => `<option ${c === d.category ? "selected" : ""}>${esc(c)}</option>`).join("")}
        <option value="__new__">＋ Neue Kategorie …</option>
      </select>
      ${hintFor(d, "category", filed)}
    </label>
    ${dateHint(d, filed)}
    <label class="span2 ${unsureCls(d, "subject", filed)}">Betreff
      <input name="subject" value="${esc(d.subject)}" maxlength="80" placeholder="2–5 Wörter, z. B. Stromabrechnung 2026" ${dis}>
      ${hintFor(d, "subject", filed)}
    </label>
    <label class="span2 ${unsureCls(d, "sender", filed)}">Absender
      <input name="sender" value="${esc(d.sender)}" list="senders-${d.key}" placeholder="z. B. Sparkasse" ${dis}>
      <datalist id="senders-${d.key}">${senderOpts.map((s) => `<option value="${esc(s)}">`).join("")}</datalist>
      ${hintFor(d, "sender", filed)}
    </label>
    <div class="form-foot span2">
      <div class="target ${d.target ? "" : "missing"}">${d.target ? esc(d.target) : `Noch offen: ${esc(Object.values(err).join(", "))}`}</div>
      ${filed ? `<button type="button" data-act="unfile" data-key="${d.key}" title="Aus dem Archiv zurückholen und wieder bearbeiten">${icon("undo")}Rückgängig</button>` : ""}
      ${readonly ? "" : `<button type="submit" class="primary" title="Ablegen (Enter)">Ablegen</button>`}
    </div>
  </form>`;
}

/** Herkunft des Datums, bei der es zu prüfen ist: das Feld wird dann wie die anderen unsicheren markiert. */
const DATE_UNSURE = {
  scan: "Kein Datum im Dokument gefunden, Scan-Datum eingesetzt · bitte prüfen",
  unsicher: "Datum nicht eindeutig erkannt · bitte prüfen",
  jahr: "Im Dokument steht nur eine Jahreszahl · bitte prüfen",
  stelle: "Datum an der gelernten Stelle gefunden · bitte prüfen",
};

const dateUnsure = (d, filed) => !filed && d.date_source in DATE_UNSURE;

/** Hinweis unter dem Datum: warum es zu prüfen ist oder woher es kommt. */
function dateHint(d, filed) {
  if (filed) return "";
  const where = (d.hints || {}).date;
  let text = DATE_UNSURE[d.date_source] || "";
  let warn = !!text;
  if (d.date_source === "monat") text = "Im Dokument stehen nur Monat und Jahr.";
  if (d.date_source === "regel") text = `Gelernt: Datum ${where}.`;
  if (d.date_source === "markiert") {
    warn = !d.date_mark;
    text = warn ? "Im Scan markiert. Bob kann sich diese Stelle aber nicht merken."
      : `Im Scan markiert. Beim Ablegen merkt sich Bob: Datum ${where}.`;
  }
  return text ? `<small class="hint date-hint span2 ${warn ? "warn" : ""}">${esc(text)}</small>` : "";
}

function unsureCls(d, field, filed) {
  return !filed && (d.unsure || []).includes(field) ? "unsure" : "";
}

// ---- Datum: volles Datum, Monat und Jahr oder nur Jahr (gespeichert als 2026-03-14, 2026-03 oder 2026)

const dateText = (iso) => (iso || "").split("-").reverse().join(".");

/** Eingabe wie 14.3.26, 3/2026 oder 2026 lesen; "" = (noch) kein gültiges Datum. */
function parseDate(text) {
  const m = text.trim().match(/^(?:(?:(\d{1,2})[./]\s*)?(\d{1,2})[./]\s*)?(\d{4}|\d{2})$/);
  if (!m || (m[3].length === 2 && !m[1])) return ""; // "03.26" wäre mehrdeutig
  const year = m[3].length === 2 ? (Number(m[3]) <= 69 ? "20" : "19") + m[3] : m[3];
  const iso = [year, m[2], m[1]].filter(Boolean).map((x) => x.padStart(2, "0")).join("-");
  const full = new Date(`${(iso + "-01-01").slice(0, 10)}T00:00:00Z`);
  return !Number.isNaN(full.getTime()) && full.toISOString().startsWith(iso) ? iso : "";
}

function setDate(form, iso) {
  form.elements.date.value = iso;
  form.querySelector('[data-date="text"]').value = dateText(iso);
  form.querySelector('[data-date="text"]').dispatchEvent(new Event("change", { bubbles: true }));
}

app.addEventListener("click", (e) => {
  const what = e.target.closest("button[data-date]")?.dataset.date;
  if (!what) return;
  const form = e.target.closest("form.fields");
  if (what === "mark") { openLightbox(Number(form.dataset.key), true); return; }
  const iso = form.elements.date.value;
  if (what === "month" && iso.length > 7) setDate(form, iso.slice(0, 7));
  if (what === "year" && iso.length > 4) setDate(form, iso.slice(0, 4));
  if (what === "day") {
    const picker = form.querySelector('[data-date="picker"]');
    picker.value = iso ? (iso + "-01-01").slice(0, 10) : "";
    picker.showPicker();
  }
});

/** Sichtbares Feld oder Kalender in das gespeicherte Feld übernehmen. */
function readDate(el, form, done) {
  if (el.dataset.date === "picker") {
    if (el.value) {
      form.elements.date.value = el.value;
      form.querySelector('[data-date="text"]').value = dateText(el.value);
    }
  } else if (el.dataset.date === "text") {
    const iso = parseDate(el.value);
    form.elements.date.value = iso;
    if (done && iso) el.value = dateText(iso);
  }
}

// ---- Felder speichern

function formValues(form) {
  return {
    date: form.elements.date.value,
    subject: form.elements.subject.value,
    category: form.elements.category.value === "__new__" ? "" : form.elements.category.value,
    sender: form.elements.sender.value,
  };
}

const LEARN_FIELDS = ["sender", "category", "subject"];

/** Zuletzt mit dem Server abgeglichener Wert: nur Abweichungen davon sind Eingaben des Nutzers. */
function syncedValue(el) {
  if (el.dataset.synced !== undefined) return el.dataset.synced;
  if (el.tagName !== "SELECT") return el.defaultValue;
  const opt = [...el.options].find((o) => o.defaultSelected);
  return opt ? opt.value : "";
}

/** Formular an den Stand des Servers angleichen, ohne eine laufende Eingabe zu überschreiben. */
function syncForm(form, d) {
  for (const f of ["date", ...LEARN_FIELDS]) {
    const el = form.elements[f];
    const value = d[f] || "";
    if (el.value !== syncedValue(el)) continue;
    if (el.value.trim() !== value) {
      if (f === "category" && value && ![...el.options].some((o) => o.value === value)) {
        el.insertBefore(new Option(value, value), el.querySelector('option[value="__new__"]'));
      }
      el.value = value;
      el.dataset.synced = value;
      if (f === "date") form.querySelector('[data-date="text"]').value = dateText(value);
    }
    if (f === "date") {
      form.querySelector(".date-field label").classList.toggle("unsure", dateUnsure(d, false));
      form.querySelector(".date-hint")?.remove();
      form.elements.category.closest("label").insertAdjacentHTML("afterend", dateHint(d, false));
      continue;
    }
    const label = el.closest("label");
    label.classList.toggle("unsure", (d.unsure || []).includes(f));
    label.querySelector("small.hint")?.remove();
    label.insertAdjacentHTML("beforeend", hintFor(d, f, false));
  }
  const target = form.querySelector(".target");
  target.classList.toggle("missing", !d.target);
  target.textContent = d.target || `Noch offen: ${Object.values(d.errors).join(", ")}`;
}

function saveFields(form) {
  const key = form.dataset.key;
  const b = state.batch;
  const p = (state.pending[key] || Promise.resolve()).then(async () => {
    const now = formValues(form);
    const body = {};
    for (const [f, v] of Object.entries(now)) if (v !== syncedValue(form.elements[f])) body[f] = v;
    const res = await api("PUT", `/api/batches/${b.id}/docs/${key}`, body);
    for (const f of Object.keys(now)) if (f in body) form.elements[f].dataset.synced = now[f];
    if (!state.batch || state.batch.id !== b.id) return;
    state.batch = res;
    const d = res.docs.find((x) => x.key === key);
    if (d) syncForm(form, d);
  });
  state.pending[key] = p.catch((e) => toast(e.message, "error"));
  return p;
}

async function flushAll() {
  const forms = [...app.querySelectorAll("form.fields")].filter((f) => !f.elements.date.disabled);
  await Promise.all(forms.map((f) => {
    if (!f.dataset.dirty) return state.pending[f.dataset.key];
    clearTimeout(f._t);
    delete f.dataset.dirty;
    return saveFields(f);
  }));
}

app.addEventListener("input", (e) => {
  const form = e.target.closest("form.fields");
  if (!form) return;
  readDate(e.target, form, false);
  form.dataset.dirty = "1";
  clearTimeout(form._t);
  form._t = setTimeout(() => { delete form.dataset.dirty; saveFields(form); }, 600);
});

app.addEventListener("change", async (e) => {
  const form = e.target.closest("form.fields");
  if (!form) return;
  readDate(e.target, form, true);
  if (e.target.name === "category" && e.target.value === "__new__") {
    const name = (prompt("Name der neuen Kategorie:") || "").trim();
    if (!name) { e.target.value = ""; return; }
    const s = state.settings;
    const saved = await guarded(() => api("PUT", "/api/settings", {
      inbox_dir: s.inbox_dir, archive_dir: s.archive_dir, categories: [...s.categories, name],
    }));
    if (!saved) { e.target.value = ""; return; }
    state.settings = saved;
    const opt = new Option(name, name, true, true);
    e.target.insertBefore(opt, e.target.querySelector('option[value="__new__"]'));
  }
  clearTimeout(form._t);
  delete form.dataset.dirty;
  saveFields(form);
});

app.addEventListener("submit", async (e) => {
  const form = e.target.closest("form.fields");
  if (!form) return;
  e.preventDefault();
  clearTimeout(form._t);
  const key = form.dataset.key;
  await guarded(async () => {
    await saveFields(form);
    const old = Object.fromEntries(state.batch.docs.map((d) => [d.key, d]));
    state.batch = await api("POST", `/api/batches/${state.batch.id}/docs/${key}/file`);
    refreshStatus();
    if (closeIfFinished(state.batch, [key])) return;
    const n = state.batch.docs.filter((d) => d.key !== key && !d.filed && old[d.key] &&
      ["date", ...LEARN_FIELDS].some((f) => d[f] !== old[d.key][f])).length;
    toast(n ? `Abgelegt. ${n} weitere${n === 1 ? "s Dokument" : " Dokumente"} angepasst.` : "Abgelegt", "ok", undoAction(state.batch.id, [key]));
    renderBatch();
    focusNextOpen(key);
  });
});

function focusForm(form, scroll = true) {
  if (scroll) form.closest("section").scrollIntoView({ behavior: "smooth", block: "start" });
  const unsure = form.querySelector("label.unsure input, label.unsure select");
  const empty = ["subject", "category", "sender"].map((n) => form.elements[n]).find((el) => !el.value);
  (unsure || empty || form.elements.subject).focus({ preventScroll: true });
}

function focusNextOpen(afterKey) {
  const open = [...app.querySelectorAll("form.fields")].filter((f) => !f.elements.date.disabled);
  const next = open.find((f) => Number(f.dataset.key) > Number(afterKey)) || open[0];
  if (!next) return;
  next.closest("section").scrollIntoView({ behavior: "smooth", block: "start" });
  const empty = ["subject", "category", "sender"].map((n) => next.elements[n]).find((el) => !el.value);
  (empty || next.elements.subject).focus({ preventScroll: true });
}

// ---- Ablegen rückgängig machen

const undoAction = (batchId, keys) => ({ label: "Rückgängig", run: () => unfile(batchId, keys) });

async function unfile(batchId, keys) {
  if (state.view === "batch") await flushAll();
  const notes = new Set();
  let done = 0;
  await guarded(async () => {
    for (const key of [...keys].reverse()) {  // zuletzt Abgelegtes zuerst
      const res = await api("POST", `/api/batches/${batchId}/docs/${key}/unfile`);
      done += 1;
      res.notes.forEach((n) => notes.add(n));
      if (state.batch && state.batch.id === batchId) state.batch = res.batch;
    }
  });
  if (!done) return;
  toast(done === 1 ? "Ablegen rückgängig gemacht" : `Ablegen von ${done} Dokumenten rückgängig gemacht`, "ok");
  notes.forEach((n) => toast(n, "error"));
  refreshStatus();
  if (!state.batch || state.batch.id !== batchId) { location.hash = `#/stapel/${batchId}`; return; }
  state.senders = await api("GET", "/api/senders").catch(() => state.senders);
  renderBatch();
  const form = app.querySelector(`form.fields[data-key="${keys[0]}"]`);
  if (form && !form.elements.date.disabled) focusForm(form);
}

// ---- Layout ändern (Trennen, Zusammenführen, Drehen, Leerseiten)

async function changeLayout(mutate) {
  await flushAll();
  const b = state.batch;
  const layout = b.layout.map((l) => ({ blank: l.blank, rotate: l.rotate, split_before: l.split_before }));
  mutate(layout);
  const res = await guarded(() => api("PUT", `/api/batches/${b.id}/layout`, { layout }));
  if (!res) return;
  state.batch = res;
  renderBatch();
  const auto = res.auto_joined;
  if (auto.length) {
    toast(auto.length === 1 ? "Eine ähnliche Stelle dahinter ebenfalls zusammengeführt"
      : `${auto.length} ähnliche Stellen dahinter ebenfalls zusammengeführt`, "ok", {
      label: "Rückgängig",
      run: () => state.view === "batch" && state.batch.id === b.id
        && changeLayout((l) => auto.forEach((i) => { if (!l[i].blank) l[i].split_before = true; })),
    });
  }
}

app.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-act]");
  if (!btn || !app.contains(btn)) return;
  const act = btn.dataset.act;
  const page = Number(btn.dataset.page);
  const b = state.batch;
  if (act === "zoom") return openLightbox(page);
  if (act === "split") return changeLayout((l) => { l[page].split_before = true; });
  if (act === "merge") return changeLayout((l) => { l[page].split_before = false; });
  if (act === "rotate") return changeLayout((l) => { l[page].rotate = ((l[page].rotate || 0) + 90) % 360; });
  if (act === "blank") {
    return changeLayout((l) => {
      const becomesBlank = !l[page].blank;
      if (becomesBlank && l[page].split_before) {
        // Dokumentanfang wird entfernt: die nächste Inhaltsseite übernimmt den Anfang
        const next = l.findIndex((x, i) => i > page && !x.blank);
        if (next >= 0) l[next].split_before = true;
      }
      l[page].blank = becomesBlank;
    });
  }
  if (act === "undo-finished") { const f = state.finished; return f && unfile(f.id, f.undoKeys); }
  if (act === "close-finished") { state.finished = null; return renderQueue(); }
  if (act === "unfile") return unfile(b.id, [btn.dataset.key]);
  if (act === "file-all") {
    await flushAll();
    const res = await guarded(() => api("POST", `/api/batches/${b.id}/file-all`));
    if (!res) return;
    const before = new Set(b.docs.filter((d) => d.filed).map((d) => d.key));
    const now = res.batch.docs.filter((d) => d.filed && !before.has(d.key)).map((d) => d.key);
    refreshStatus();
    if (closeIfFinished(res.batch, now)) return;
    const undo = now.length ? undoAction(b.id, now) : null;
    state.batch = res.batch;
    const failed = Object.keys(res.errors).length;
    if (failed) toast(`${failed} Dokument(e) nicht abgelegt: ${[...new Set(Object.values(res.errors))].join("; ")}`, "error", undo);
    renderBatch();
  }
  if (act === "discard") {
    if (!confirm("Stapel verwerfen? Die Scan-Datei wird in den Unterordner 'Verworfen' verschoben. " +
      "Du kannst ihn in der Warteschlange unter 'Verworfen' wieder zurückholen.")) return;
    const res = await guarded(() => api("POST", `/api/batches/${b.id}/discard`));
    if (res) { toast("Stapel verworfen"); location.hash = "#/"; refreshStatus(); }
  }
  if (act === "restore") {
    const id = Number(btn.dataset.id) || b.id;
    const res = await guarded(() => api("POST", `/api/batches/${id}/restore`));
    if (!res) return;
    toast(res.status === "neu" ? "Stapel zurückgeholt, wird neu analysiert" : "Stapel zurückgeholt", "ok");
    refreshStatus();
    if (state.view === "batch") { state.batch = res; renderBatch(); } else renderQueue();
  }
  if (act === "reanalyze-all") {
    if (!confirm("Alle offenen Dokumente neu analysieren? Deine Korrekturen daran gehen verloren. "
      + "Bereits abgelegte Dokumente bleiben unverändert. Bei vielen Seiten kann das eine Weile dauern.")) return;
    const res = await guarded(() => api("POST", "/api/reanalyze"));
    if (!res) return;
    toast(res.batches === 1 ? "Ein Stapel wird neu analysiert" : `${res.batches} Stapel werden neu analysiert`, "ok");
    refreshStatus();
    if (state.view === "queue") renderQueue();
  }
  if (act === "reanalyze") {
    const question = b.docs.some((d) => d.filed)
      ? "Offene Dokumente neu analysieren? Deine Korrekturen daran gehen verloren. Bereits abgelegte Dokumente bleiben unverändert."
      : "Stapel neu analysieren? Deine Korrekturen in diesem Stapel gehen verloren.";
    if (!confirm(question)) return;
    const ok = await guarded(() => api("POST", `/api/batches/${b.id}/reanalyze`));
    if (ok) { state.batch.status = "neu"; renderBatch(); }
  }
});

// ------------------------------------------------------------------ Großansicht

const lb = document.getElementById("lightbox");
const lbView = { z: 1, x: 0, y: 0 }; // Zoom und Verschiebung der gezeigten Seite

function resetLightboxZoom() {
  Object.assign(lbView, { z: 1, x: 0, y: 0 });
}

function applyLightboxView() {
  const rot = state.batch.layout[state.lightbox].rotate || 0;
  lb.querySelector("img").style.transform =
    `translate(${lbView.x}px, ${lbView.y}px) scale(${lbView.z}) rotate(${rot}deg)${rot % 180 ? " scale(0.72)" : ""}`;
  lb.classList.toggle("zoomed", lbView.z > 1);
}

// Touchpad-Geste zoomt die Seite, Wischen mit zwei Fingern (oder das Mausrad) verschiebt sie
lb.addEventListener("wheel", (e) => {
  e.preventDefault();
  if (!lb.querySelector(".lb-box").hidden) return; // gerade wird ein Rahmen gezogen
  const img = lb.querySelector("img");
  const r = img.getBoundingClientRect();
  const old = lbView.z;
  if (e.ctrlKey) {
    const z = zoomStep(old, e);
    const px = e.clientX - (r.left + r.width / 2 - lbView.x);
    const py = e.clientY - (r.top + r.height / 2 - lbView.y);
    lbView.x = px - (px - lbView.x) * z / old;
    lbView.y = py - (py - lbView.y) * z / old;
    lbView.z = z;
    if (z > 1) sharpen(img);
  } else {
    const unit = e.deltaMode ? 16 : 1;
    lbView.x -= e.deltaX * unit;
    lbView.y -= e.deltaY * unit;
  }
  // Nicht weiter als bis kurz hinter den Seitenrand schieben
  const limit = (v, size, room) => { const m = lbView.z > 1 ? Math.max(0, (size - room) / 2 + 80) : 0; return Math.max(-m, Math.min(m, v)); };
  lbView.x = limit(lbView.x, r.width * lbView.z / old, innerWidth);
  lbView.y = limit(lbView.y, r.height * lbView.z / old, innerHeight);
  applyLightboxView();
}, { passive: false });

function openLightbox(page, marking = false) {
  state.lightbox = page;
  resetLightboxZoom();
  lb.hidden = false;
  setMarking(marking);
}

/** Offenes Dokument, zu dem die gezeigte Seite gehört: nur dort lässt sich das Datum markieren. */
function markableDoc() {
  const b = state.batch;
  return b.status === "bereit" ? b.docs.find((d) => !d.filed && d.pages.includes(state.lightbox)) : undefined;
}

function setMarking(on) {
  lb.classList.toggle("marking", on);
  lb.querySelector(".lb-mark").textContent = on ? "Markieren abbrechen" : "Datum markieren";
  lb.querySelector(".lb-box").hidden = true;
  showLightboxPage();
}

function showLightboxPage() {
  const b = state.batch;
  const i = state.lightbox;
  const img = lb.querySelector("img");
  delete img.dataset.fine;
  img.src = `/api/batches/${b.id}/pages/${i}.png?w=1100`;
  applyLightboxView();
  if (lbView.z > 1) sharpen(img);
  const doc = markableDoc();
  lb.querySelector(".lb-mark").hidden = !doc;
  if (!doc) lb.classList.remove("marking");
  lb.querySelector("figcaption").textContent = lb.classList.contains("marking")
    ? "Zieh mit der Maus einen Rahmen um das richtige Datum" : `Seite ${i + 1} von ${b.layout.length}${b.layout[i].blank ? " · als leer erkannt" : ""}`;
}

function closeLightbox() {
  lb.hidden = true;
  state.lightbox = null;
}

lb.addEventListener("click", (e) => {
  const a = e.target.closest("[data-lb]")?.dataset.lb;
  if (a === "mark") return setMarking(!lb.classList.contains("marking"));
  if (a === "close" || (e.target === lb && !lb.classList.contains("marking"))) closeLightbox();
  if (a === "prev") stepLightbox(-1);
  if (a === "next") stepLightbox(1);
});

function stepLightbox(delta) {
  const n = state.batch.layout.length;
  state.lightbox = Math.max(0, Math.min(n - 1, state.lightbox + delta));
  resetLightboxZoom();
  setMarking(lb.classList.contains("marking") && !!markableDoc());
}

// ---- Datum markieren: Rahmen auf der gezeigten Seite ziehen

const MIN_BOX = 6; // Pixel; kleiner ist ein versehentlicher Klick

lb.querySelector("img").addEventListener("pointerdown", (e) => {
  if (!lb.classList.contains("marking") || e.button !== 0) return;
  e.preventDefault();
  const img = e.currentTarget;
  const area = img.getBoundingClientRect(); // so, wie die Seite gedreht zu sehen ist
  const box = lb.querySelector(".lb-box");
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const start = [e.clientX, e.clientY];
  let r = null;
  const move = (ev) => {
    const x = clamp(ev.clientX, area.left, area.right);
    const y = clamp(ev.clientY, area.top, area.bottom);
    r = [Math.min(start[0], x), Math.min(start[1], y), Math.max(start[0], x), Math.max(start[1], y)];
    box.hidden = false;
    Object.assign(box.style, { left: `${r[0]}px`, top: `${r[1]}px`, width: `${r[2] - r[0]}px`, height: `${r[3] - r[1]}px` });
  };
  const stop = (ev) => {
    img.removeEventListener("pointermove", move);
    img.removeEventListener("pointerup", stop);
    img.removeEventListener("pointercancel", stop);
    if (ev.type === "pointercancel" || !r || r[2] - r[0] < MIN_BOX || r[3] - r[1] < MIN_BOX) { box.hidden = true; return; }
    const u = [(r[0] - area.left) / area.width, (r[2] - area.left) / area.width];
    const v = [(r[1] - area.top) / area.height, (r[3] - area.top) / area.height];
    saveMark(u, v);
  };
  img.setPointerCapture(e.pointerId);
  img.addEventListener("pointermove", move);
  img.addEventListener("pointerup", stop);
  img.addEventListener("pointercancel", stop);
});

/** u, v: Rahmen als Anteil der gezeigten Seite, waagerecht und senkrecht. */
async function saveMark(u, v) {
  const page = state.lightbox;
  const doc = markableDoc();
  if (!doc) return;
  // Drehung der Anzeige zurückrechnen: der Server kennt das ungedrehte Seitenbild
  const flip = ([a, b]) => [1 - b, 1 - a];
  const [x, y] = { 0: [u, v], 90: [v, flip(u)], 180: [flip(u), flip(v)], 270: [flip(v), u] }[state.batch.layout[page].rotate || 0];
  await flushAll();
  const res = await guarded(() => api("POST", `/api/batches/${state.batch.id}/docs/${doc.key}/mark-date`,
    { page, box: [x[0], y[0], x[1], y[1]] }));
  lb.querySelector(".lb-box").hidden = true;
  if (!res || !state.batch || state.batch.id !== res.id) return;
  state.batch = res;
  closeLightbox();
  renderBatch();
  const d = res.docs.find((k) => k.key === doc.key);
  toast(`Datum ${dateText(d.date)} übernommen`, "ok");
  const form = app.querySelector(`form.fields[data-key="${doc.key}"]`);
  if (form) focusForm(form);
}

document.addEventListener("keydown", (e) => {
  if (!lb.hidden || state.view !== "batch" || !state.batch || !e.altKey) return;
  const sections = [...app.querySelectorAll("section.doc[data-key]")];
  if (!sections.length) return;
  const active = document.activeElement && document.activeElement.closest("section.doc[data-key]");
  const idx = Math.max(0, sections.indexOf(active || sections[0]));
  const go = (i) => {
    const sec = sections[Math.max(0, Math.min(sections.length - 1, i))];
    const form = sec.querySelector("form.fields");
    if (form && !form.elements.date.disabled) focusForm(form);
    else { sec.scrollIntoView({ behavior: "smooth", block: "start" }); sec.querySelector("input")?.focus({ preventScroll: true }); }
  };
  const key = e.key.toLowerCase();
  if (e.key === "ArrowDown") { e.preventDefault(); go(idx + 1); }
  else if (e.key === "ArrowUp") { e.preventDefault(); go(idx - 1); }
  else if (key === "m") { e.preventDefault(); sections[idx].querySelector('[data-act="merge"]')?.click(); }
  else if (key === "a") { e.preventDefault(); app.querySelector('[data-act="file-all"]')?.click(); }
  else if (key === "v") { e.preventDefault(); sections[idx].querySelector('[data-act="zoom"]')?.click(); }
});

document.addEventListener("keydown", (e) => {
  if (lb.hidden) return;
  if (e.key === "Escape") closeLightbox();
  if (e.key === "ArrowLeft") stepLightbox(-1);
  if (e.key === "ArrowRight") stepLightbox(1);
});

// ------------------------------------------------------------------ Einstellungen

async function showSettings() {
  state.view = "settings";
  state.batch = null;
  const s = await guarded(() => api("GET", "/api/settings"));
  if (!s) return;
  state.settings = s;
  const ocr = state.status && state.status.ocr_available;
  const ki = (state.status && state.status.ki) || {};
  // Regeln sind beim Öffnen der Seite eingeklappt; nur beim Neuzeichnen nach dem Speichern bleibt der Zustand
  const rulesOpen = document.getElementById("rules-box")?.open;
  app.innerHTML = `${setupBanner(true)}
    <div class="page-head"><h1>Einstellungen</h1></div>
    <form id="settings-form" class="settings">
      <fieldset><legend>Ordner</legend>
        <label>Eingangsordner <small>Hier speichert der Scanner. Neue Dateien werden automatisch eingelesen.</small>
          <div class="row"><input name="inbox_dir" value="${esc(s.inbox_dir)}" placeholder="z. B. D:\\Scans\\Eingang">
          <button type="button" data-pick="inbox_dir">Durchsuchen …</button></div></label>
        <label>Archivordner <small>Hierhin wird abgelegt: Archiv\\Kategorie\\Absender\\YYMMDD Betreff.pdf</small>
          <div class="row"><input name="archive_dir" value="${esc(s.archive_dir)}" placeholder="z. B. D:\\Archiv">
          <button type="button" data-pick="archive_dir">Durchsuchen …</button></div></label>
      </fieldset>
      <fieldset><legend>Kategorien</legend>
        <label>Eine Kategorie pro Zeile <textarea name="categories" rows="9">${esc(s.categories.join("\n"))}</textarea></label>
      </fieldset>
      <fieldset><legend>Leerseiten</legend>
        <label>Schwelle <small>Anteil dunkler Pixel, unter dem eine Seite als leer gilt (Standard 0,003).
          Gilt für neu eingelesene Stapel.</small>
          <input type="number" name="blank_ink_ratio" step="0.001" min="0" max="0.1" value="${s.blank_ink_ratio}"></label>
      </fieldset>
      <fieldset><legend>Lokale KI</legend>
        <p>${ki.available ? `Installiert: <code>${esc(ki.model)}</code>. Läuft komplett auf diesem PC, es werden keine Daten verschickt.`
          : "Nicht installiert. Bob arbeitet dann nur mit festen Regeln."}</p>
        <label class="check"><input type="checkbox" name="llm_enabled" ${s.llm_enabled ? "checked" : ""} ${ki.available ? "" : "disabled"}>
          KI für unsichere Felder und Trennstellen nutzen</label>
        <label class="check"><input type="checkbox" name="llm_gpu" ${s.llm_gpu ? "checked" : ""} ${ki.available ? "" : "disabled"}>
          Integrierte Grafik mitnutzen (schneller; bei Problemen ausschalten)</label>
      </fieldset>
      <fieldset><legend>Texterkennung</legend>
        <p>${ocr ? "Bereit. Seiten ohne Textebene (Bilder, andere Scanner) werden selbst erkannt, auch wenn sie gedreht eingelegt sind. Die abgelegten PDFs sind durchsuchbar. Scans mit Textebene vom Scanner werden direkt genutzt."
          : "Das Sprachpaket Deutsch fehlt (vendor\\tesseract). Scans mit Textebene vom Scanner funktionieren trotzdem; Bilder und PDFs ohne Text bleiben ohne Vorschläge."}</p>
      </fieldset>
      <div class="actions"><button class="primary" type="submit">Speichern</button></div>
    </form>
    <section class="settings rules-section">
      <details id="rules-box" class="rules-box" ${rulesOpen ? "open" : ""}>
        <summary>Gelernte Regeln <span id="rules-count" class="muted"></span></summary>
        <p class="muted">Bob lernt beim Ablegen: Schreibweisen und Merkmale (Webadresse, IBAN, USt-IdNr.) eines
          Absenders, seine Kategorie, Betreff-Vorlagen, wo das Datum steht (wenn du es im Scan markierst) und die übliche Seitenzahl je Dokumenttyp (hilft beim Trennen). Hier kannst du alles prüfen, ändern und löschen.
          Archiv-Index für die Dubletten-Suche: ${state.status ? state.status.archive_indexed : 0} Dokumente.</p>
        <div class="row">
          <input type="search" id="rules-filter" placeholder="Absender suchen …">
          <a class="button" href="/api/rules/export" download>Exportieren</a>
          <label class="button">Importieren <input type="file" id="rules-import" accept=".yaml,.yml" hidden></label>
        </div>
        <div id="rules-list" class="rules-list"><p class="muted">Lade …</p></div>
      </details>
    </section>
    <section class="settings program-section" id="program"></section>`;
  renderRules();
  renderProgram();
  refreshStatus().then(renderProgram);
  const form = document.getElementById("settings-form");
  form.addEventListener("click", async (e) => {
    const name = e.target.dataset.pick;
    if (!name) return;
    const title = name === "inbox_dir" ? "Eingangsordner wählen" : "Archivordner wählen";
    const path = await pickFolder(title, form.elements[name].value);
    if (path) form.elements[name].value = path;
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const saved = await guarded(() => api("PUT", "/api/settings", {
      inbox_dir: form.elements.inbox_dir.value,
      archive_dir: form.elements.archive_dir.value,
      categories: form.elements.categories.value.split("\n").map((x) => x.trim()).filter(Boolean),
      blank_ink_ratio: Number(form.elements.blank_ink_ratio.value),
      llm_enabled: form.elements.llm_enabled.checked,
      llm_gpu: form.elements.llm_gpu.checked,
    }));
    if (!saved) return;
    state.settings = saved;
    toast("Einstellungen gespeichert", "ok");
    await refreshStatus();
    showSettings();
  });
}

// ------------------------------------------------------------------ Ordnerauswahl

// Eigenes Fenster in der Seite: ein Windows-Dialog aus dem Hintergrunddienst landet hinter dem Browser.
// Liefert den gewählten Pfad oder null bei Abbruch.
function pickFolder(title, start) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.className = "picker";
    dlg.setAttribute("aria-label", title);
    dlg.innerHTML = `
      <div class="pk-head"><h2>${esc(title)}</h2>
        <button type="button" data-pk="cancel" class="pk-icon" title="Schließen (Esc)" aria-label="Schließen">${icon("close")}</button></div>
      <form class="pk-path">
        <button type="button" data-pk="up" class="pk-icon" title="Eine Ebene höher" aria-label="Eine Ebene höher">${icon("up")}</button>
        <input name="path" aria-label="Pfad" spellcheck="false" autocomplete="off">
        <button type="submit">Öffnen</button>
      </form>
      <p class="pk-error" role="alert" hidden></p>
      <div class="pk-body"><nav class="pk-places" aria-label="Schnellzugriff"></nav><div class="pk-list"></div></div>
      <form class="pk-new" hidden>
        <input name="name" placeholder="Name des neuen Ordners" aria-label="Name des neuen Ordners" autocomplete="off">
        <button type="submit">Anlegen</button><button type="button" data-pk="new-cancel">Abbrechen</button>
      </form>
      <div class="pk-foot">
        <button type="button" data-pk="new">${icon("folderPlus")} Neuer Ordner</button>
        <span class="pk-spacer"></span>
        <button type="button" data-pk="cancel">Abbrechen</button>
        <button type="button" data-pk="ok" class="primary">Diesen Ordner wählen</button>
      </div>`;
    document.body.append(dlg);

    const $ = (sel) => dlg.querySelector(sel);
    const [pathForm, newForm, list, placesEl, error] =
      [".pk-path", ".pk-new", ".pk-list", ".pk-places", ".pk-error"].map($);
    const okBtn = $('[data-pk="ok"]');
    let current = null;
    let places = [];
    let result = null;
    let request = 0;

    const showError = (msg) => { error.textContent = msg || ""; error.hidden = !msg; };
    const showNew = (on) => {
      newForm.hidden = !on;
      newForm.elements.name.value = "";
      if (on) newForm.elements.name.focus();
    };
    const drawPlaces = () => {
      placesEl.innerHTML = places.map((p) =>
        `<button type="button" data-path="${esc(p.path)}" ${current && p.path === current.path ? 'aria-current="true"' : ""}>
          ${icon(p.kind === "drive" ? "drive" : "folder")}<span>${esc(p.name)}</span></button>`).join("");
    };
    const draw = () => {
      pathForm.elements.path.value = current.path;
      $('[data-pk="up"]').disabled = !current.parent;
      const sorted = current.folders.sort((a, b) => a.name.localeCompare(b.name, "de", { numeric: true }));
      list.innerHTML = sorted.map((f) =>
        `<button type="button" data-path="${esc(f.path)}">${icon("folder")}<span>${esc(f.name)}</span></button>`).join("")
        || `<p class="muted">Keine Unterordner</p>`;
      list.scrollTop = 0;
      drawPlaces();
    };
    // Nur die neueste Anfrage zählt: ein langsames Netzlaufwerk darf spätere Klicks nicht überschreiben
    const load = async (fetcher) => {
      const id = ++request;
      okBtn.disabled = true;
      dlg.classList.add("busy");
      try {
        const data = await fetcher();
        if (id !== request) return false;
        current = data;
        showError();
        showNew(false);
        draw();
        return true;
      } catch (e) {
        if (id === request) showError(e.message);
        return false;
      } finally {
        if (id === request) { okBtn.disabled = !current; dlg.classList.remove("busy"); }
      }
    };
    const open = (path, nearest = false) =>
      load(() => api("GET", `/api/folders?${new URLSearchParams({ path, nearest })}`));

    dlg.addEventListener("click", async (e) => {
      const target = e.target.closest("[data-path]");
      if (target) {
        if (await open(target.dataset.path)) (list.querySelector("button") || okBtn).focus();
        return;
      }
      const act = e.target.closest("[data-pk]")?.dataset.pk;
      if (act === "cancel") dlg.close();
      if (act === "up") open(current.parent);
      if (act === "new") showNew(true);
      if (act === "new-cancel") showNew(false);
      if (act === "ok") {
        // Ein getippter, noch nicht geöffneter Pfad gilt auch, muss aber existieren
        const typed = pathForm.elements.path.value.trim();
        if (typed !== current.path && !(await open(typed))) return;
        result = current.path;
        dlg.close();
      }
    });
    pathForm.addEventListener("submit", (e) => { e.preventDefault(); open(pathForm.elements.path.value); });
    newForm.addEventListener("submit", (e) => {
      e.preventDefault();
      if (current) load(() => api("POST", "/api/folders", { parent: current.path, name: newForm.elements.name.value }));
    });
    const onRoute = () => dlg.close();
    window.addEventListener("hashchange", onRoute);
    dlg.addEventListener("close", () => {
      window.removeEventListener("hashchange", onRoute);
      dlg.remove();
      resolve(result);
    });

    okBtn.disabled = true;
    $('[data-pk="up"]').disabled = true;
    dlg.showModal();
    open(start, true);
    api("GET", "/api/folders/places").then((p) => { places = p; drawPlaces(); }).catch((e) => showError(e.message));
  });
}

// ------------------------------------------------------------------ Regel-Editor

async function renderRules(data) {
  const list = document.getElementById("rules-list");
  if (!list) return;
  const r = data || await guarded(() => api("GET", "/api/rules"));
  if (!r) return;
  state.rules = r;
  document.getElementById("rules-count").textContent = `(${num(r.senders.length)} Absender)`;
  const filter = (document.getElementById("rules-filter").value || "").toLowerCase();
  const cats = state.settings.categories;
  const chips = (items, kind, name) => items.map((x, i) =>
    `<span class="chip">${esc(x)}<button data-rule-del="${kind}" data-i="${i}" data-name="${esc(name)}" title="Entfernen">×</button></span>`).join("");
  const rows = r.senders
    .filter((x) => !filter || [x.name, ...x.aliases].join(" ").toLowerCase().includes(filter))
    .sort((a, b) => a.name.localeCompare(b.name, "de"))
    .map((x) => {
      const subjects = Object.entries(x.subjects).map(([k, v], i) =>
        `<span class="chip"><b>${esc(k === "*" ? "sonstige" : k)}</b> → ${esc(v.template)}${v.count > 1 ? ` (${v.count}×)` : ""}
         <button data-rule-del="subject" data-key="${esc(k)}" data-name="${esc(x.name)}" title="Entfernen">×</button></span>`).join("");
      const pages = Object.entries(x.pages || {}).map(([k, v]) => {
        const counts = {};
        v.forEach((n) => { counts[n] = (counts[n] || 0) + 1; });
        const seen = Object.entries(counts).sort((p, q) => q[1] - p[1])
          .map(([n, c]) => `${n} S.${c > 1 ? ` (${c}×)` : ""}`).join(", ");
        return `<span class="chip" title="Seitenzahlen der letzten Ablagen; ab 3 gleichen hilft das beim Trennen">
          <b>${esc(k === "*" ? "sonstige" : k)}</b> ${esc(seen)}
          <button data-rule-del="pages" data-key="${esc(k)}" data-name="${esc(x.name)}" title="Entfernen">×</button></span>`;
      }).join("");
      const dates = Object.entries(x.dates || {}).map(([k, v]) =>
        `<span class="chip"><b>${esc(k === "*" ? "sonstige" : k)}</b> ${v.label
          ? `${v.where === "oben" ? "unter" : "nach"} „${esc(v.label)}“` : "an der markierten Stelle"}
          <button data-rule-del="date" data-key="${esc(k)}" data-name="${esc(x.name)}" title="Entfernen">×</button></span>`).join("");
      return `<div class="rule" data-name="${esc(x.name)}">
        <div class="rule-head">
          <input name="rule-name" value="${esc(x.name)}" title="Name = Ordnername im Archiv">
          <select name="rule-category"><option value="">– keine –</option>
            ${cats.map((c) => `<option ${c === x.category ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>
          <span class="muted">${x.count}× abgelegt</span>
          <button data-rule-del="rule" data-name="${esc(x.name)}" class="danger">Löschen</button>
        </div>
        ${x.aliases.length ? `<div class="chips"><span class="muted">Schreibweisen:</span> ${chips(x.aliases, "alias", x.name)}</div>` : ""}
        ${x.identifiers.length ? `<div class="chips"><span class="muted">Merkmale:</span> ${chips(x.identifiers, "identifier", x.name)}</div>` : ""}
        ${subjects ? `<div class="chips"><span class="muted">Betreff-Vorlagen:</span> ${subjects}</div>` : ""}
        ${dates ? `<div class="chips"><span class="muted">Datum steht:</span> ${dates}</div>` : ""}
        ${pages ? `<div class="chips"><span class="muted">Seitenzahl:</span> ${pages}</div>` : ""}
      </div>`;
    }).join("");
  list.innerHTML = rows || `<p class="muted">${r.senders.length ? "Kein Treffer." : "Noch nichts gelernt. Regeln entstehen beim Ablegen."}</p>`;
}

async function saveRule(name, mutate) {
  const rule = state.rules.senders.find((x) => x.name === name);
  if (!rule) return;
  const copy = JSON.parse(JSON.stringify(rule));
  mutate(copy);
  const res = await guarded(() => api("PUT", `/api/rules/senders/${encodeURIComponent(name)}`, copy));
  renderRules(res || undefined);
}

app.addEventListener("click", async (e) => {
  const del = e.target.closest("[data-rule-del]");
  if (!del) return;
  const { ruleDel: kind, name } = del.dataset;
  if (kind === "rule") {
    if (!confirm(`Alle gelernten Regeln für „${name}“ löschen?`)) return;
    const res = await guarded(() => api("DELETE", `/api/rules/senders/${encodeURIComponent(name)}`));
    if (res) renderRules(res);
    return;
  }
  await saveRule(name, (r) => {
    const i = Number(del.dataset.i);
    if (kind === "alias") r.aliases.splice(i, 1);
    if (kind === "identifier") r.identifiers.splice(i, 1);
    if (kind === "subject") delete r.subjects[del.dataset.key];
    if (kind === "pages") delete r.pages[del.dataset.key];
    if (kind === "date") delete r.dates[del.dataset.key];
  });
});

app.addEventListener("change", async (e) => {
  const ruleEl = e.target.closest(".rule");
  if (ruleEl) {
    const name = ruleEl.dataset.name;
    if (e.target.name === "rule-name") await saveRule(name, (r) => { r.name = e.target.value.trim(); });
    if (e.target.name === "rule-category") await saveRule(name, (r) => { r.category = e.target.value; });
    return;
  }
  if (e.target.id === "rules-import" && e.target.files.length) {
    const text = await e.target.files[0].text();
    const res = await guarded(() => api("POST", "/api/rules/import", { yaml: text, mode: "merge" }));
    if (res) { toast("Regeln importiert und zusammengeführt", "ok"); renderRules(res); }
    e.target.value = "";
  }
});

app.addEventListener("input", (e) => {
  if (e.target.id === "rules-filter") renderRules(state.rules);
});

// ------------------------------------------------------------------ Statistik

const FIELD_LABEL = { date: "Datum", subject: "Betreff", category: "Kategorie", sender: "Absender" };
const num = (x, digits = 0) => Number(x).toLocaleString("de-DE", { maximumFractionDigits: digits });
const pct = (part, total) => (total ? Math.round((part / total) * 100) : 0);
const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const plural = (n, one, many) => `${num(n)} ${n === 1 ? one : many}`;

async function showStats() {
  state.view = "stats";
  state.batch = null;
  app.innerHTML = `<p class="empty">Lade …</p>`;
  const s = await guarded(() => api("GET", "/api/stats"));
  if (!s || state.view !== "stats") return;
  app.innerHTML = `<div class="stats">
    <div class="page-head"><h1>Statistik</h1></div>
    ${statsIntro(s)}
    <div class="tiles">${statTiles(s)}</div>
    <div class="cards2">${milestoneCard(s)}${queueCard(s)}</div>
    ${activityCard(s)}
    <div class="cards2">${learningCard(s)}${categoriesCard(s)}</div>
  </div>`;
}

function statsIntro(s) {
  if (!s.filed_docs) {
    return `<p class="stats-intro">Los geht's: Leg dein erstes Dokument ab, dann füllt sich diese Seite.
      Jedes abgelegte Dokument liegt danach durchsuchbar im Archiv statt im Regal.</p>`;
  }
  return `<p class="stats-intro">Seit dem <b>${esc(fmtDate(s.first_filed))}</b> habt ihr, Bob und du,
    <b>${plural(s.filed_docs, "Dokument", "Dokumente")}</b> mit <b>${plural(s.filed_pages, "Seite", "Seiten")}</b> abgelegt.</p>`;
}

function statTiles(s) {
  const e = s.estimate;
  const work = e.minutes_saved < 60 ? `${num(e.minutes_saved)} Min.` : `${num(e.minutes_saved / 60, 1)} Std.`;
  const delta = s.week.this - s.week.last;
  const week = `diese Woche ${num(s.week.this)}${s.week.last || s.week.this
    ? ` <span class="${delta > 0 ? "up" : ""}">(${delta > 0 ? "+" : delta < 0 ? "−" : "±"}${num(Math.abs(delta))} zur Vorwoche)</span>` : ""}`;
  const binder = e.binders >= 1 ? `≈ ${num(e.binders, 1)} Aktenordner`
    : `${num(Math.round(e.binders * 100))} % eines Aktenordners`;
  const tile = (label, value, sub, tip = "") =>
    `<div class="tile" ${tip ? `title="${esc(tip)}"` : ""}><span class="t-label">${label}</span>
      <span class="t-value">${value}</span><span class="t-sub">${sub}</span></div>`;
  return tile("Dokumente abgelegt", num(s.filed_docs), week)
    + tile("Seiten digitalisiert", num(s.filed_pages), `${plural(s.blank_removed, "Leerseite", "Leerseiten")} aussortiert`)
    + tile("Papier aus dem Regal", `${num(e.stack_cm, 1)} cm`, binder,
      `Schätzung: 1 Seite = 1 Blatt (0,1 mm), ${num(e.sheets_per_binder)} Blatt je Ordner`)
    + tile("Ablage-Arbeit erledigt", `≈ ${work}`, `Schätzung: ${num(e.minutes_per_doc)} Min. je Dokument von Hand`);
}

function milestoneCard(s) {
  const m = s.milestone;
  if (!m.next) {
    return `<div class="card"><span class="c-label">${icon("flag")} Meilenstein</span>
      <span class="c-value">${num(m.reached)} geschafft</span><span class="c-sub">Alle Meilensteine erreicht. Respekt!</span></div>`;
  }
  const share = pct(s.filed_docs - m.reached, m.next - m.reached);
  const chips = m.all.filter((x) => x <= m.next).slice(-5).map((x) =>
    `<span class="ms ${x <= s.filed_docs ? "done" : ""}">${x <= s.filed_docs ? icon("check") : ""}${num(x)}</span>`).join("");
  return `<div class="card">
    <span class="c-label">${icon("flag")} Nächstes Ziel</span>
    <span class="c-value">${m.next === 1 ? "Das erste Dokument" : plural(m.next, "Dokument", "Dokumente")}</span>
    <div class="meter" role="meter" aria-valuemin="${m.reached}" aria-valuemax="${m.next}" aria-valuenow="${s.filed_docs}"
      title="${num(s.filed_docs)} von ${num(m.next)}"><span style="width:${share}%"></span></div>
    <span class="c-sub">noch ${num(m.next - s.filed_docs)} bis zum Ziel</span>
    <div class="ms-row">${chips}</div>
  </div>`;
}

function queueCard(s) {
  if (!s.open_docs) {
    return `<div class="card done"><span class="c-label">${icon("inbox")} Warteschlange</span>
      <span class="c-value">${icon("check")} Alles erledigt</span>
      <span class="c-sub">Kein Dokument wartet. Neue Scans erscheinen automatisch.</span></div>`;
  }
  return `<div class="card"><span class="c-label">${icon("inbox")} Warteschlange</span>
    <span class="c-value">${plural(s.open_docs, "Dokument wartet", "Dokumente warten")}</span>
    <span class="c-sub">in ${plural(s.open_batches, "Stapel", "Stapeln")}, ≈ ${num(s.open_docs * s.estimate.minutes_per_doc)} Min. Arbeit, die Bob dir abnimmt</span>
    <a class="button primary go" href="#/">Jetzt ablegen</a></div>`;
}

/** Kalender der letzten 53 Wochen (Spalte = Woche ab Montag), Farbe = abgelegte Dokumente am Tag. */
function activityCard(s) {
  const today = new Date();
  today.setHours(12, 0, 0, 0);
  const start = new Date(today);
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7) - 52 * 7);
  const max = Math.max(1, ...Object.values(s.days));
  const cells = [];
  const months = [];
  let total = 0;
  for (let d = new Date(start), i = 0; d <= today; d.setDate(d.getDate() + 1), i++) {
    const key = isoDay(d);
    const n = s.days[key] || 0;
    total += n;
    const level = n ? Math.min(4, Math.ceil((n / max) * 4)) : 0;
    const label = d.toLocaleDateString("de-DE", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
    cells.push(`<span class="hm-cell l${level} ${key === isoDay(today) ? "today" : ""}"
      data-tip="${esc(`${label}: ${n ? plural(n, "Dokument", "Dokumente") : "nichts abgelegt"}`)}"></span>`);
    if (i % 7 === 0) {
      const prev = months.length ? months[months.length - 1].m : null;
      const m = d.getMonth();
      months.push({ m, label: m !== prev && d.getDate() <= 7 ? d.toLocaleDateString("de-DE", { month: "short" }) : "" });
    }
  }
  const legend = [0, 1, 2, 3, 4].map((l) => `<span class="hm-cell l${l}"></span>`).join("");
  const days = Object.keys(s.days).length;
  // Kurz-Kennzahlen neben dem Kalender
  const entries = Object.entries(s.days);
  const facts = [];
  if (entries.length) {
    const [bestDay, bestN] = entries.reduce((a, b) => (b[1] > a[1] ? b : a));
    const perWeekday = [0, 0, 0, 0, 0, 0, 0];
    entries.forEach(([k, n]) => { perWeekday[(new Date(`${k}T12:00:00`).getDay() + 6) % 7] += n; });
    const wd = perWeekday.indexOf(Math.max(...perWeekday));
    const WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"];
    facts.push(["Bester Tag", `${plural(bestN, "Dokument", "Dokumente")}`, `am ${fmtDate(bestDay)}`]);
    facts.push(["Aktivster Wochentag", WEEKDAYS[wd], `${pct(perWeekday[wd], total)} % aller Ablagen`]);
    facts.push(["Im Schnitt", `${num(total / days, 1)} Dokumente`, "je aktivem Tag"]);
  }
  const factHtml = facts.map(([l, v, sub]) =>
    `<div class="hm-fact"><span class="t-sub">${l}</span><b>${esc(v)}</b><span class="t-sub">${esc(sub)}</span></div>`).join("");
  return `<div class="card wide">
    <div class="c-head"><span class="c-label">Aktivität</span>
      <span class="c-sub">${total ? `${plural(total, "Dokument", "Dokumente")} an ${plural(days, "Tag", "Tagen")} in den letzten 12 Monaten` : "In den letzten 12 Monaten noch nichts abgelegt"}</span></div>
    <div class="heatmap" style="--weeks:${months.length}">
      <div class="hm-months">${months.map((x) => `<span>${esc(x.label)}</span>`).join("")}</div>
      <div class="hm-days"><span></span><span>Mo</span><span></span><span>Mi</span><span></span><span>Fr</span><span></span></div>
      <div class="hm-grid">${cells.join("")}</div>
    </div>
    <div class="hm-foot">
      <div class="hm-facts">${factHtml}</div>
      <div class="hm-legend">weniger ${legend} mehr</div>
    </div>
  </div>`;
}

function learningCard(s) {
  const a = s.accuracy;
  if (!a.total) {
    return `<div class="card"><span class="c-label">Bob lernt dazu</span>
      <p class="c-sub">Sobald Dokumente abgelegt sind, siehst du hier, wie oft Bobs Vorschläge ohne Korrektur gepasst haben.
      Jede Korrektur bringt Bob etwas bei.</p></div>`;
  }
  const overall = pct(a.untouched, a.total);
  const recent = pct(a.recent_untouched, a.recent_total);
  const trend = a.total > a.recent_total
    ? `<span class="${recent > overall ? "up" : ""}">Letzte ${num(a.recent_total)} Dokumente: ${recent} %${recent > overall ? " ↑" : ""}</span>` : "";
  const row = (label, part, total) => `<div class="acc-row" data-tip="${esc(`${label}: ${num(part)} von ${num(total)} unverändert übernommen`)}">
      <span>${label}</span><div class="meter"><span style="width:${pct(part, total)}%"></span></div><b>${total ? `${pct(part, total)} %` : "–"}</b></div>`;
  const rows = Object.entries(FIELD_LABEL).map(([f, l]) => row(l, a.fields[f], a.total)).join("")
    + (a.splits.total ? row("Trennstellen", a.splits.kept, a.splits.total) : "");
  return `<div class="card">
    <span class="c-label">Bob lernt dazu</span>
    <span class="c-value">${overall} % <small>ohne jede Korrektur abgelegt</small></span>
    <span class="c-sub">${trend}</span>
    <div class="acc">${rows}</div>
    <span class="c-foot">Anteil der Vorschläge, die du unverändert übernommen hast${a.ki_fields ? ` · ${plural(a.ki_fields, "Feld", "Felder")} davon von der KI` : ""}</span>
  </div>`;
}

function categoriesCard(s) {
  if (!s.categories.length) {
    return `<div class="card"><span class="c-label">Kategorien</span>
      <p class="c-sub">Hier siehst du bald, was am häufigsten in deinem Archiv landet.</p></div>`;
  }
  const top = s.categories.slice(0, 7);
  const rest = s.categories.slice(7).reduce((n, [, c]) => n + c, 0);
  if (rest) top.push(["Weitere", rest]);
  const max = Math.max(...top.map(([, c]) => c));
  const bars = top.map(([name, c]) => `<div class="bar-row" data-tip="${esc(`${name}: ${plural(c, "Dokument", "Dokumente")} (${pct(c, s.filed_docs)} %)`)}">
      <span class="bar-name">${esc(name)}</span>
      <div class="bar-track"><span class="bar" style="width:calc((100% - 44px) * ${c / max})"></span><b>${num(c)}</b></div></div>`).join("");
  const senders = s.senders.map(([name, c]) => `<li><span>${esc(name)}</span><b>${num(c)}</b></li>`).join("");
  return `<div class="card">
    <span class="c-label">Kategorien</span>
    <div class="bars">${bars}</div>
    ${senders ? `<span class="c-label sub">Häufigste Absender</span><ol class="senders">${senders}</ol>` : ""}
  </div>`;
}

// Ein gemeinsamer Tooltip für Kalenderzellen und Balken
const tip = document.createElement("div");
tip.className = "tip";
tip.hidden = true;
document.body.append(tip);
app.addEventListener("pointerover", (e) => {
  const el = e.target.closest("[data-tip]");
  if (!el) { tip.hidden = true; return; }
  tip.textContent = el.dataset.tip;
  tip.hidden = false;
  const r = el.getBoundingClientRect();
  const w = tip.offsetWidth;
  tip.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, r.left + r.width / 2 - w / 2))}px`;
  tip.style.top = `${r.top - tip.offsetHeight - 8}px`;
});
app.addEventListener("pointerleave", () => { tip.hidden = true; });
window.addEventListener("scroll", () => { tip.hidden = true; }, { passive: true });

// ------------------------------------------------------------------ Programm: Version, Updates, Protokoll

function renderProgram() {
  const el = document.getElementById("program");
  if (!el || state.view !== "settings") return;
  const st = state.status || {};
  const u = st.update || {};
  const blocked = !u.installed ? "In der Entwicklungsumgebung lassen sich keine Updates einspielen."
    : !u.key ? "Diese Installation hat keinen Update-Schlüssel und nimmt deshalb keine Updates an." : "";
  const staged = u.staged;
  const update = staged
    ? `<div class="update-ready">
        <p><b>Update auf Version ${esc(staged.version)} ist bereit.</b></p>
        ${staged.notes ? `<p class="notes">${esc(staged.notes)}</p>` : ""}
        <p class="muted">Bob beendet sich kurz und startet mit der neuen Version neu. Einstellungen, Regeln und
          Dokumente bleiben erhalten. Startet die neue Version nicht, kehrt Bob von selbst zur bisherigen zurück.</p>
        <div class="row"><button type="button" class="primary" data-update="apply">Jetzt installieren</button>
          <button type="button" data-update="discard">Verwerfen</button></div>
      </div>`
    : `<div class="field">Update einspielen
        <small>Eine Update-Datei (.bobupdate), zum Beispiel aus einer Mail. Bob prüft vorher, ob sie echt ist.</small>
        <div class="row"><label class="button ${blocked ? "disabled" : ""}">${icon("upload")}Update-Datei wählen …
          <input type="file" id="update-file" accept=".bobupdate" hidden ${blocked ? "disabled" : ""}></label></div>
        ${blocked ? `<small>${esc(blocked)}</small>` : ""}
      </div>`;
  el.innerHTML = `<fieldset><legend>Programm</legend>
    <p>Version <b>${esc(st.version || "?")}</b></p>
    ${update}
    <div class="field">Hilfe aus der Ferne
      <small>Speichert eine Datei mit Protokoll und Einstellungen, die du per Mail schicken kannst. Sie enthält keine
        Dokumente, aber die Dateinamen und Ordner abgelegter Dokumente.</small>
      <div class="row"><a class="button" href="/api/support" download>${icon("download")}Protokoll speichern</a></div>
    </div>
  </fieldset>`;
}

app.addEventListener("change", async (e) => {
  if (e.target.id !== "update-file" || !e.target.files.length) return;
  const file = e.target.files[0];
  e.target.value = "";
  const res = await guarded(async () => {
    const r = await fetch("/api/update", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file });
    const data = await r.json().catch(() => null);
    if (!r.ok) throw new Error((data && data.detail) || `${r.status} ${r.statusText}`);
    return data;
  });
  if (!res) return;
  await refreshStatus();
  renderProgram();
});

app.addEventListener("click", async (e) => {
  const act = e.target.closest("[data-update]")?.dataset.update;
  if (!act) return;
  if (act === "discard") {
    await guarded(() => api("DELETE", "/api/update"));
    await refreshStatus();
    renderProgram();
    return;
  }
  const target = state.status.update.staged.version;
  const res = await guarded(() => api("POST", "/api/update/apply"));
  if (res) waitForRestart(target);
});

/** Während des Updates: Hinweis zeigen und neu laden, sobald Bob wieder antwortet. */
function waitForRestart(target) {
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.innerHTML = `<div class="overlay-box"><span class="spinner"></span>
    <p><b>Bob wird auf Version ${esc(target)} aktualisiert …</b></p>
    <p class="muted">Das dauert etwa eine halbe Minute. Dieses Fenster lädt danach von selbst neu.</p></div>`;
  document.body.append(ov);
  const started = Date.now();
  const poll = async () => {
    try {
      const r = await fetch("/api/status", { cache: "no-store" });
      const s = await r.json();
      if (s.version === target || (s.update && s.update.result && s.update.result.to === target)) {
        location.reload();
        return;
      }
    } catch { /* Bob startet gerade neu */ }
    if (Date.now() - started > 180000) {
      ov.querySelector(".overlay-box").innerHTML = `<p><b>Bob antwortet nicht mehr.</b></p>
        <p class="muted">Bitte Bob über das Startmenü neu starten. Klappt das nicht, das vollständige Setup erneut installieren.</p>`;
      return;
    }
    setTimeout(poll, 1500);
  };
  setTimeout(poll, 3000);
}

let updateResultShown = false;
function showUpdateResult(r) {
  if (!r || updateResultShown) return;
  updateResultShown = true;
  if (r.ok) toast(`Update auf Version ${r.to} installiert`, "ok");
  else toast(`Update auf ${r.to} fehlgeschlagen: ${r.error}`, "error");
  api("POST", "/api/update/dismiss").catch(() => {});
}
