/* Zwiesprache — reader front end */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const URL_TOKEN = new URLSearchParams(location.search).get("t");
const TOKEN = URL_TOKEN || localStorage.getItem("zwt") || sessionStorage.getItem("zwt") || "dev";
try { localStorage.setItem("zwt", TOKEN); } catch {}
const IS_TOUCH = matchMedia("(pointer: coarse)").matches;          // iPhone / iPad
const DEVICE_KEYS = ["theme", "layout", "fontSize", "showTranslation"];   // kept per device on phones
document.documentElement.classList.toggle("touch", IS_TOUCH);
const withT = (u) => u + (u.includes("?") ? "&" : "?") + "t=" + TOKEN;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const titleCase = (t) => (/\p{Lu}/u.test(t) && t === t.toUpperCase())
  ? t.toLowerCase().replace(/(^|[\s\-–—(»„"'])(\p{L})/gu, (m, a, b) => a + b.toUpperCase()) : t;
const delay = (ms) => new Promise((r) => setTimeout(r, ms));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

function roman(n) {
  const m = [[1000, "M"], [900, "CM"], [500, "D"], [400, "CD"], [100, "C"], [90, "XC"], [50, "L"], [40, "XL"], [10, "X"], [9, "IX"], [5, "V"], [4, "IV"], [1, "I"]];
  let r = ""; for (const [v, s] of m) while (n >= v) { r += s; n -= v; } return r;
}

async function api(path, opts = {}) {
  const o = { ...opts, headers: { "X-ZW-Token": TOKEN, ...(opts.headers || {}) } };
  if (opts.json !== undefined) {
    o.method = o.method || "POST"; o.body = JSON.stringify(opts.json);
    o.headers["Content-Type"] = "application/json"; delete o.json;
  }
  const r = await fetch(path, o);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) { const e = new Error((data && data.error) || String(r.status)); e.status = r.status; e.data = data; throw e; }
  return data;
}

/* ------------------------------------------------------------------ state */
const S = {
  settings: {}, book: null, ch: 0, chap: null, chapCache: new Map(),
  pages: [[0, 0]], page: 0, cursor: 0, firstP: -1, jobs: new Map(), voices: [],
  bookmarks: [], marks: new Map(), ai: { state: "idle", message: "" },
};
const P = {   // player
  active: false, paused: false, token: 0, ch: 0, idx: -1, lang: null, cur: null,
  audio: new Audio(), clips: new Map(), gateWaiters: [], raf: 0, stopCur: null, lastWord: null,
  spare: new Audio(), spareSrc: null, ahead: 0,     // the next clip waits, loaded, in the spare player
};
P.audio.preload = "auto"; P.spare.preload = "auto";

const inner = () => $("#pageInner");

/* ------------------------------------------------------------------ toast / modal */
let toastT;
function toast(msg, ms = 3200, action = null) {       // action: { label, run }
  const t = $("#toast"); t.textContent = msg; t.classList.add("on"); t.classList.toggle("act", !!action);
  const hide = () => t.classList.remove("on", "act");
  if (action) {
    const b = document.createElement("button"); b.textContent = action.label;
    b.onclick = () => { hide(); action.run(); }; t.append(b);
  }
  clearTimeout(toastT); toastT = setTimeout(hide, ms);
}
// Asks before something that can't be undone. Cancel is chosen until the reader picks the other button.
function confirmBox(text, okLabel = "OK", { notice = false } = {}) {
  return new Promise((res) => {
    const m = $("#modal"), ok = $("#modalOk"), cancel = $("#modalCancel"), before = document.activeElement;
    $("#modalText").textContent = text; ok.textContent = okLabel;
    cancel.classList.toggle("hidden", notice); m.classList.remove("hidden");
    (notice ? ok : cancel).focus();
    const done = (v) => { m.classList.add("hidden"); ok.onclick = cancel.onclick = null; before?.focus?.(); res(v); };
    ok.onclick = () => done(true); cancel.onclick = () => done(false);
  });
}
const noticeBox = (text) => confirmBox(text, "OK", { notice: true });
function modalKey(e) {
  const ok = $("#modalOk"), cancel = $("#modalCancel"), notice = cancel.classList.contains("hidden");
  const onOk = notice || document.activeElement === ok;
  if (e.key === "Escape") { e.preventDefault(); (notice ? ok : cancel).click(); }
  else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (!e.repeat) (onOk ? ok : cancel).click(); }
  else if (e.key === "Tab" || e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); (notice || !onOk ? ok : cancel).focus(); }
}

/* ------------------------------------------------------------------ settings */
let setT, pendingSet = {};
function saveSettings(changes) {
  Object.assign(S.settings, changes);
  if (IS_TOUCH) {
    changes = { ...changes };
    const dev = JSON.parse(localStorage.getItem("zw-device") || "{}");
    for (const k of DEVICE_KEYS) if (k in changes) { dev[k] = changes[k]; delete changes[k]; }
    localStorage.setItem("zw-device", JSON.stringify(dev));
    if (!Object.keys(changes).length) return;
  }
  Object.assign(pendingSet, changes);
  clearTimeout(setT);
  setT = setTimeout(sendSettings, 250);
}
async function sendSettings() {
  clearTimeout(setT); const body = pendingSet; pendingSet = {};
  if (Object.keys(body).length) await api("/api/settings", { json: body }).catch(() => {});
}
const rateLabel = (v) => (1 + v / 100).toFixed(2) + "×";

function applySettings({ repaginate = false } = {}) {
  const s = S.settings, root = document.documentElement;
  root.dataset.theme = s.theme; root.dataset.layout = innerWidth < 700 ? "interleaved" : s.layout;
  root.style.setProperty("--fs", s.fontSize + "px");
  for (const el of [inner(), $("#measure")]) el.classList.toggle("hide-tr", !s.showTranslation);
  $$("#layoutSeg button").forEach((b) => b.classList.toggle("on", b.dataset.layout === s.layout));
  $$("#layoutSeg2 button").forEach((b) => b.classList.toggle("on", b.dataset.v === s.layout));
  $$("#themeSeg button").forEach((b) => b.classList.toggle("on", b.dataset.v === s.theme));
  $("#themeBtn use").setAttribute("href", s.theme === "dark" ? "#i-sun" : "#i-moon");
  $("#trBtn").classList.toggle("on", !!s.showTranslation);
  for (const l of ["de", "en"]) {
    const v = s[l + "Rate"];
    $(`#${l}Rate`).value = v; $(`#${l}RateOut`).textContent = rateLabel(v);
    $(`#${l}Rate2`).value = v; $(`#${l}Rate2Out`).textContent = rateLabel(v);
  }
  $("#fontSize").value = s.fontSize; $("#fontSizeOut").textContent = s.fontSize + "px";
  $("#showTr").checked = !!s.showTranslation;
  $("#order").value = s.order;
  $("#pauseLang").value = s.pauseLang; $("#pauseLangOut").textContent = (s.pauseLang / 1000).toFixed(2) + "s";
  $("#pausePara").value = s.pausePara; $("#pauseParaOut").textContent = (s.pausePara / 1000).toFixed(2) + "s";
  $("#readHeadings").checked = !!s.readHeadings; $("#wordHighlight").checked = !!s.wordHighlight;
  $("#highlightWords").checked = !!s.highlightWords; $("#markRare").checked = !!s.markRare;
  $("#knownLevel").value = String(s.knownLevel ?? 3000);
  $("#resumeOnLaunch").checked = !!s.resumeOnLaunch;
  if ($("#deVoice").options.length) { $("#deVoice").value = s.deVoice; $("#enVoice").value = s.enVoice; }
  if (repaginate && S.chap && !$("#reader").classList.contains("hidden")) reflow();
}

/* ------------------------------------------------------------------ library */
function showView(v) {
  for (const id of ["library", "reader", "words"]) $("#" + id).classList.toggle("hidden", v !== id);
}

async function showLibrary() {
  stopPlayback();
  closeDrawers();
  showView("library");
  document.title = "Zwiesprache";
  await renderShelf();
}

async function renderShelf() {
  let data;
  try { data = await api("/api/library"); } catch { return; }
  // the engine knows what became of each import, also when its last message never arrived
  const jobs = new Map(data.jobs.map((j) => [j.id, j]));
  for (const [id, j] of S.jobs) if (j.state === "running") { const now = jobs.get(id); if (!now || now.state === "done") S.jobs.delete(id); else S.jobs.set(id, now); }
  for (const j of data.jobs) if (j.state === "running") S.jobs.set(j.id, j);
  window.setWordStats?.(data.words);
  const shelf = $("#shelf");
  let html = "";
  for (const j of S.jobs.values()) {
    html += `<div class="tome job ${j.state === "error" ? "error" : ""}" data-job="${j.id}">
      <div class="cover"><div class="jobbox"><div class="spin">${j.state === "error" ? "✠" : "✺"}</div>
      <div class="msg">${esc(j.msg)}${j.state === "running" ? ` · ${Math.round(j.pct * 100)}%` : ""}</div></div></div>
      <div class="meta"><div class="title">${esc(j.name)}</div><div class="author">${j.state === "error" ? "Could not import" : "Importing…"}</div></div></div>`;
  }
  data.books.forEach((b, k) => {
    const pct = b.percent || 0;
    const cover = b.cover ? `<img src="${withT("/cover/" + b.id)}" alt="" loading="lazy">`
      : `<div class="blank"><div class="t">${esc(b.title)}</div><div class="orn">❦</div><div class="a">${esc(b.author || "")}</div></div>`;
    html += `<div class="tome" data-id="${b.id}" data-author="${esc(b.author || "")}" style="animation-delay:${k * 40}ms">
      ${b.id === data.last ? '<div class="ribbon" title="Last read"></div>' : ""}
      <div class="cover">${cover}<button class="del" title="Remove from library"><svg><use href="#i-x"/></svg></button><button class="ren" title="Rename">✎</button></div>
      <div class="meta"><div class="title">${esc(b.title)}</div><div class="author">${esc(b.author || (b.format || "").toUpperCase())}</div>
      <div class="bar"><i style="width:${pct}%"></i></div>
      <div class="pct">${pct > 0 ? Math.round(pct) + "% read" : "Unread"} · ${b.chapters} chapters</div></div></div>`;
  });
  if (!data.books.length && !S.jobs.size) {
    html = `<div class="empty"><span class="orn">❦</span>Your shelves stand empty.<br>Add a German book — EPUB or PDF — and it will be read to you<br>paragraph by paragraph, in both tongues.</div>`;
  }
  shelf.innerHTML = html;
}

$("#shelf").addEventListener("click", async (e) => {
  const job = e.target.closest(".tome.job");
  if (job) { const j = S.jobs.get(job.dataset.job); if (j && j.state === "error") { S.jobs.delete(j.id); renderShelf(); } return; }
  const tome = e.target.closest(".tome"); if (!tome) return;
  if (e.target.closest(".ren")) { editBookDetails(tome.dataset.id, $(".title", tome).textContent, tome.dataset.author || ""); return; }
  if (e.target.closest(".del")) {
    const title = $(".title", tome).textContent;
    if (await confirmBox(`Remove “${title}” from your library? Its saved translations will be deleted too.`, "Remove")) {
      await api("/api/books/" + tome.dataset.id, { method: "DELETE" }); renderShelf();
    }
    return;
  }
  openBook(tome.dataset.id);
});

$("#addBook").addEventListener("click", () => $("#fileInput").click());
$("#fileInput").addEventListener("change", (e) => { importFiles([...e.target.files]); e.target.value = ""; });

async function importFiles(files) {
  for (const f of files) {
    if (!/\.(epub|pdf)$/i.test(f.name)) { toast(`“${f.name}” is not an EPUB or PDF.`); continue; }
    const fd = new FormData(); fd.append("file", f, f.name);
    try {
      const r = await fetch("/api/import", { method: "POST", headers: { "X-ZW-Token": TOKEN }, body: fd }).then((r) => r.json());
      if (r.exists) toast("That book is already on your shelf.");
      else if (r.job) { S.jobs.set(r.job.id, r.job); if (!$("#library").classList.contains("hidden")) renderShelf(); else toast(`Importing “${f.name}”…`); }
      else if (r.error) toast(r.error);
    } catch { toast("Upload failed."); }
  }
}

// drag & drop anywhere
let dragDepth = 0;
window.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types?.includes("Files")) { dragDepth++; $("#dropzone").classList.add("on"); e.preventDefault(); } });
window.addEventListener("dragleave", () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) $("#dropzone").classList.remove("on"); });
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => {
  e.preventDefault(); dragDepth = 0; $("#dropzone").classList.remove("on");
  const files = [...(e.dataTransfer?.files || [])]; if (files.length) importFiles(files);
});

/* ------------------------------------------------------------------ reader: open / chapters */
async function openBook(id) {
  let b;
  try { b = await api("/api/books/" + id); } catch { toast("Could not open that book."); return showLibrary(); }
  stopPlayback(); sendProgress();
  S.book = b; S.chapCache.clear(); P.clips.clear(); S.bookmarks = [];
  loadBookmarks();
  S.total = b.toc.reduce((a, c) => a + c.n, 0) || 1;
  $("#bookTitle").textContent = b.title; document.title = b.title;
  renderToc();
  showView("reader");
  await fontsReady;
  const p = b.progress || { chapter: 0, para: 0 };
  await gotoChapter(p.chapter || 0, p.para || 0, { anim: null });
}

async function loadChapter(n) {
  if (S.chapCache.has(n)) return S.chapCache.get(n);
  const book = S.book, c = await api(`/api/books/${book.id}/ch/${n}`);
  if (S.book !== book) return c;                    // another book was opened meanwhile: its chapters are other ones
  S.chapCache.set(n, c);
  if (S.chapCache.size > 6) { for (const k of S.chapCache.keys()) { if (k !== n && k !== S.ch && !(P.active && k === P.ch)) { S.chapCache.delete(k); break; } } }
  return c;
}

async function gotoChapter(n, para = 0, { anim = "next", atEnd = false } = {}) {
  n = clamp(n, 0, S.book.toc.length - 1);
  const book = S.book, c = await loadChapter(n);
  if (S.book !== book) return;
  S.ch = n; S.chap = c;
  S.firstP = c.paras.findIndex((p) => p.k === "p" && !p.f);   // f: "verse" | "sign" never take the drop cap
  paginate();
  const pg = atEnd ? S.pages.length - 1 : pageOf(clamp(para, 0, c.paras.length - 1));
  S.cursor = atEnd ? S.pages[pg][0] : clamp(para, 0, c.paras.length - 1);
  updateMediaSession();
  showPage(pg, anim);
}

function renderToc() {
  $("#tocList").innerHTML = S.book.toc.map((c, i) =>
    `<li class="ch" data-n="${i}" data-p="0"><span class="n">${roman(i + 1)}</span><span class="t">${esc(titleCase(c.title))}</span><span class="c">${c.n}</span></li>` +
    (c.sections || []).map((x) => `<li class="sec" data-n="${i}" data-p="${x.para}"><span class="t">${esc(x.title)}</span></li>`).join("")).join("");
}
function sectionAt(ch, idx) {
  const secs = (S.book?.toc[ch] || {}).sections || [];
  let cur = null;
  for (const x of secs) { if (x.para <= idx) cur = x; else break; }
  return cur;
}
function markToc() {
  const idx = P.active && P.ch === S.ch ? P.idx : S.cursor;
  const sec = sectionAt(S.ch, idx);
  $$("#tocList li").forEach((li) => {
    const n = +li.dataset.n;
    if (li.classList.contains("ch")) li.classList.toggle("on", n === S.ch);
    else li.classList.toggle("on", n === S.ch && !!sec && +li.dataset.p === sec.para);
  });
  const t = S.chap ? titleCase(S.chap.title) : "";
  $("#chapterTitle").textContent = sec ? `${t} · ${sec.title}` : t;
}
$("#tocList").addEventListener("click", (e) => {
  const li = e.target.closest("li"); if (!li) return;
  closeDrawers();
  const n = +li.dataset.n, para = +li.dataset.p || 0;
  if (P.active) startPlayback(n, para); else gotoChapter(n, para).then(() => saveProgress(n, para));
});

/* ------------------------------------------------------------------ rendering & pagination */
function trOf(ch, i) { const c = S.chapCache.get(ch); return c ? c.tr[i] : undefined; }

function openerHTML() {
  const c = S.chap, p0 = c.paras[0];
  if (p0 && p0.k === "h") return "";
  return `<div class="ch-open"><h2>${esc(titleCase(c.title))}</h2><div class="orn">✠</div></div>`;
}

function paraHTML(i, measure) {
  const p = S.chap.paras[i], tr = S.chap.tr[i];
  if (p.k === "s") return `<div class="sep" data-i="${i}">❦</div>`;
  if (i === 0 && p.k === "h") {
    const same = tr != null && tr.trim().toLowerCase() === p.t.trim().toLowerCase();
    const en = tr != null && !same ? esc(tr) : "";
    return `<div class="pair ch-open" data-i="0">` +
      `<h2 class="de" lang="de">${esc(titleCase(p.t))}</h2><p class="en en-title" lang="en">${en}</p><div class="orn">✠</div></div>`;
  }
  const cls = ["pair"]; if (p.k === "h") cls.push("head"); if (i === S.firstP) cls.push("dropcap"); if (p.c) cls.push("cont"); if (p.f) cls.push(p.f);
  // no translation in the library yet: a hidden slot. While pages are measured, the German keeps the place of English that is on its way.
  const en = tr != null ? `<p class="en" lang="en">${esc(tr)}</p>`
    : measure && aiOn() ? `<p class="en" lang="en">${esc(p.t)}</p>` : `<p class="en pending none" lang="en"></p>`;
  return `<div class="${cls.join(" ")}" data-i="${i}"><p class="de" lang="de">${esc(p.t)}</p>${en}</div>`;
}

function paginate() {
  const el = inner(), m = $("#measure");
  const cs = getComputedStyle(el);
  const H = el.clientHeight - 6, W = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  m.style.width = W + "px";
  m.innerHTML = openerHTML() + S.chap.paras.map((_, i) => paraHTML(i, true)).join("");
  const nodes = $$("[data-i]", m);
  const n = nodes.length, total = m.scrollHeight;
  const top = (j) => (j === 0 ? 0 : nodes[j].offsetTop);
  const bottom = (j) => (j + 1 < n ? nodes[j + 1].offsetTop : total);
  const paras = S.chap.paras;
  const pages = []; let start = 0, startTop = 0, hasText = false;
  for (let j = 0; j < n; j++) {
    // a section title starts a fresh page (like a printed book); a full page also breaks.
    // Never leave a page with only a title on it: the first text paragraph always joins.
    const section = paras[j] && paras[j].k === "h" && j > 0;
    if (j > start && hasText && (section || bottom(j) - startTop > H)) { pages.push([start, j]); start = j; startTop = top(j); hasText = false; }
    if (paras[j] && paras[j].k === "p") hasText = true;
  }
  pages.push([start, n]);
  S.pages = pages;
  m.innerHTML = "";
}

function pageOf(idx) { const k = S.pages.findIndex(([a, b]) => idx >= a && idx < b); return k < 0 ? 0 : k; }

function showPage(pg, anim) {
  S.page = clamp(pg, 0, S.pages.length - 1);
  const [a, b] = S.pages[S.page];
  const el = inner();
  let html = a === 0 ? openerHTML() : "";
  for (let i = a; i < b; i++) html += paraHTML(i, false);
  el.innerHTML = html; el.scrollTop = 0;
  if (anim) { el.classList.remove("turn-next", "turn-prev"); void el.offsetWidth; el.classList.add("turn-" + anim); }
  if (!P.active && (S.cursor < a || S.cursor >= b)) S.cursor = a;
  markMarks();
  $$(".dropcap .de", el).forEach(splitDropcap);
  window.closeCard?.();
  updateWhereabouts();
  renderStatus();
  wantEnglish();
  requestAnimationFrame(updateMore);
  refreshMarks();
}

function reflow() {
  const keep = P.active && P.ch === S.ch ? P.idx : S.cursor;
  paginate(); showPage(pageOf(keep), null);
}

function markMarks() {
  $$(".pair", inner()).forEach((el) => {
    const i = +el.dataset.i;
    el.classList.toggle("active", P.active && P.ch === S.ch && i === P.idx);
    el.classList.toggle("cursor", !P.active && i === S.cursor);
    el.classList.toggle("bm", S.bookmarks.some((b) => b.chapter === S.ch && b.para === i));
    $$(".de,.en", el).forEach((x) => x.classList.toggle("speaking", P.active && P.ch === S.ch && i === P.idx && x.classList.contains(P.lang)));
  });
}

function updateWhereabouts() {
  markToc();
  const nPages = S.pages.length;
  $("#pageNum").textContent = `Chapter ${S.ch + 1} of ${S.book.toc.length} · Page ${S.page + 1} of ${nPages}`;
  $("#folio").textContent = `— ${S.page + 1} —`;
  $("#leftInfo").textContent = pagesLeftText();
  const bmHere = bookmarkOnPage();
  $("#bmBtn use").setAttribute("href", bmHere ? "#i-ribbon-fill" : "#i-ribbon");
  $("#bmBtn").classList.toggle("on", !!bmHere);
  const before = S.book.toc.slice(0, S.ch).reduce((a, c) => a + c.n, 0);
  const pos = P.active && P.ch === S.ch ? P.idx : S.pages[S.page][0];
  $("#progBar").style.width = (100 * (before + pos) / S.total).toFixed(2) + "%";
  $("#prevPage").disabled = S.ch === 0 && S.page === 0;
  $("#nextPage").disabled = S.ch === S.book.toc.length - 1 && S.page === nPages - 1;
}

function scrollable(dir) {
  const el = inner();
  if (dir > 0 && el.scrollTop + el.clientHeight < el.scrollHeight - 4) { el.scrollBy({ top: el.clientHeight * 0.85, behavior: "smooth" }); return true; }
  if (dir < 0 && el.scrollTop > 4) { el.scrollBy({ top: -el.clientHeight * 0.85, behavior: "smooth" }); return true; }
  return false;
}
function updateMore() {
  const el = inner();
  const more = el.scrollTop + el.clientHeight < el.scrollHeight - 4;
  $("#page").classList.toggle("more", more);
  $("#folio").textContent = more ? "⌄" : `— ${S.page + 1} —`;
}
inner().addEventListener("scroll", updateMore, { passive: true });
new ResizeObserver(updateMore).observe(inner());

// A page turn by the reader moves the reading position too: the voice continues from the
// top of the new page (or, when paused, will start there). Turns made by the voice itself
// go through showPage directly and are not affected.
function followPageTurn() {
  const a = S.pages[S.page][0];
  if (!P.active) { S.cursor = a; markMarks(); saveProgress(S.ch, a); return; }
  if (P.paused) { stopPlayback(); S.cursor = a; markMarks(); saveProgress(S.ch, a); }
  else startPlayback(S.ch, a);
}
async function nextPage(how) {
  if (how !== "swipe" && scrollable(1)) return;
  if (S.page + 1 < S.pages.length) showPage(S.page + 1, "next");
  else if (S.ch + 1 < S.book.toc.length) await gotoChapter(S.ch + 1, 0, { anim: "next" });
  else return;
  followPageTurn();
}
async function prevPage(how) {
  if (how !== "swipe" && scrollable(-1)) return;
  if (S.page > 0) showPage(S.page - 1, "prev");
  else if (S.ch > 0) await gotoChapter(S.ch - 1, 0, { anim: "prev", atEnd: true });
  else return;
  followPageTurn();
}
$("#nextPage").addEventListener("click", nextPage);
$("#prevPage").addEventListener("click", prevPage);

// click a word: save it, or have it explained (words.js). Click elsewhere in a paragraph: bookmark it (or move the voice there).
// Double-click: read aloud from that paragraph.
let clickT;
inner().addEventListener("click", (e) => {
  const pair = e.target.closest(".pair"); if (!pair) return;
  if (e.detail > 1) return;
  const hit = window.wordAt ? wordAt(e.clientX, e.clientY) : null;
  clearTimeout(clickT);
  if (!hit && window.cardJustClosed?.()) return;      // that click only closed the word's card
  clickT = setTimeout(() => {
    if (hit) { pressWord(hit, +pair.dataset.i); return; }
    const i = +pair.dataset.i;
    if (P.active) { startPlayback(S.ch, i); return; }
    S.cursor = i; markMarks(); saveProgress(S.ch, i);
  }, hit ? 240 : 0);
});
inner().addEventListener("dblclick", (e) => {
  const pair = e.target.closest(".pair"); if (!pair) return;
  clearTimeout(clickT);
  window.getSelection()?.removeAllRanges();
  startPlayback(S.ch, +pair.dataset.i);
});
// trackpad swipe to turn pages
let wheelAcc = 0, wheelT;
$("#stage").addEventListener("wheel", (e) => {
  if (Math.abs(e.deltaX) < Math.abs(e.deltaY) * 1.5) return;
  wheelAcc += e.deltaX; clearTimeout(wheelT); wheelT = setTimeout(() => (wheelAcc = 0), 220);
  if (wheelAcc > 90) { wheelAcc = -400; nextPage(); } else if (wheelAcc < -90) { wheelAcc = 400; prevPage(); }
}, { passive: true });

/* ------------------------------------------------------------------ progress */
// Saved only when the reader (or the voice) moves in the book. Showing a page again, resizing or
// quitting is not a move: it must not overwrite a newer place saved from another device.
let progT, unsaved = null;
function saveProgress(ch, para) {
  if (!S.book) return;
  S.book.progress = { chapter: ch, para };
  unsaved = { book: S.book.id, ch, para };
  clearTimeout(progT); progT = setTimeout(sendProgress, 350);
}
async function sendProgress() {
  clearTimeout(progT); const p = unsaved; if (!p) return;
  try { await api("/api/progress", { json: p }); if (unsaved === p) unsaved = null; } catch {}
}
window.addEventListener("pagehide", () => {
  if (unsaved) navigator.sendBeacon(withT("/api/progress"), new Blob([JSON.stringify(unsaved)], { type: "application/json" }));
  unsaved = null;
});

/* ------------------------------------------------------------------ news from the engine */
const handlers = {
  import(m) {
    S.jobs.set(m.id, m);
    if (m.state === "done") {
      S.jobs.delete(m.id);
      if (m.skipped?.length) noticeBox(`“${m.title}” is in your library, but most of the text on ${m.skipped.length === 1 ? "page" : "pages"} ` +
        `${m.skipped.join(", ")} was left out: it looked like pictures, lists or notes, or could not be read.`);
      else toast("Added to your library ❦");
    }
    if (m.state === "error") toast(m.msg, 6000);
    if (!$("#library").classList.contains("hidden")) {
      if (m.state !== "running") renderShelf();
      else { const el = $(`.tome.job[data-job="${m.id}"] .msg`); if (el) el.textContent = `${m.msg} · ${Math.round(m.pct * 100)}%`; else renderShelf(); }
    }
  },
};

/* ------------------------------------------------------------------ English for this page */
const aiOn = () => (S.settings.aiProvider || "off") !== "off" && (S.settings.showTranslation || order().includes("en"));

// ask for the English that this page and the next one lack (after a moment, so leafing through a book costs nothing)
let wantT;
function wantEnglish({ retry = false, wait = 500 } = {}) {
  clearTimeout(wantT);
  if (!aiOn()) return;
  wantT = setTimeout(async () => {
    if (!S.chap || !S.pages[S.page] || $("#reader").classList.contains("hidden")) return;
    const book = S.book.id, ch = S.ch, end = (S.pages[S.page + 1] || S.pages[S.page])[1], items = [];
    for (let i = S.pages[S.page][0]; i < end; i++) if (S.chap.paras[i].k !== "s" && S.chap.tr[i] == null) items.push([ch, i]);
    if (!items.length) return;
    try { handlers.ai(await api("/api/translate", { json: { book, items, retry } })); } catch {}
  }, wait);
}

handlers.ai = (m) => { S.ai = { state: m.state, message: m.message }; renderStatus(); };
handlers.tr = (m) => {
  if (S.book?.id !== m.book) return;
  const c = S.chapCache.get(m.ch); if (!c) return;
  c.tr[m.idx] = m.text;
  const old = c === S.chap && $(`.pair[data-i="${m.idx}"]`, inner());
  if (old) {                                         // in place: the page being read never jumps to another
    old.insertAdjacentHTML("afterend", paraHTML(m.idx, false)); old.remove();
    markMarks(); $$(`.pair[data-i="${m.idx}"].dropcap .de`, inner()).forEach(splitDropcap);
    refreshMarks(); updateMore();
  }
  renderStatus();
};

// reading aloud: is there English for this paragraph? If it is being translated, wait a little for it.
async function englishFor(ch, idx, tok) {
  for (let n = 0; alive(tok) && trOf(ch, idx) == null && aiOn() && S.ai.state !== "error" && n < 60; n++) {
    if (n > 8 && S.ai.state !== "working") break;
    await delay(250);
  }
  return trOf(ch, idx) != null;
}

function connectEvents() {
  const es = new EventSource(withT("/api/events"));
  es.onmessage = (e) => { try { const m = JSON.parse(e.data); handlers[m.type]?.(m); } catch {} };
}

// under the page: say so when paragraphs here have no English yet
function renderStatus() {
  const el = $("#tstatus"); if (!el) return;
  el.className = "tstatus"; let text = "", again = false;
  if (S.chap && S.pages[S.page] && S.settings.showTranslation) {
    const [a, b] = S.pages[S.page]; let n = 0, miss = 0;
    for (let i = a; i < b; i++) { const p = S.chap.paras[i]; if (!p || p.k === "s") continue; n++; if (S.chap.tr[i] == null) miss++; }
    if (miss) text = miss === n ? "No English for this page yet" : `No English yet for ${miss} paragraph${miss > 1 ? "s" : ""} here`;
    if (miss && aiOn()) {
      if (S.ai.state === "working") { text = "Translating…"; el.classList.add("busy"); }
      else if (S.ai.message) { text = S.ai.message; again = true; el.classList.toggle("err", S.ai.state === "error"); }
    }
  }
  el.textContent = text;
  if (again) {
    const b = document.createElement("button"); b.textContent = "Try again";
    b.onclick = () => wantEnglish({ retry: true, wait: 0 }); el.append(" ", b);
  }
}

/* ------------------------------------------------------------------ player */
const order = () => ({ "de-en": ["de", "en"], "en-de": ["en", "de"], de: ["de"], en: ["en"] }[S.settings.order] || ["de", "en"]);
const alive = (tok) => tok === P.token;

function gate() { return P.paused ? new Promise((r) => P.gateWaiters.push(r)) : Promise.resolve(); }
async function pausableSleep(ms) { await delay(ms); await gate(); }

// Reading aloud keeps the iPhone's screen on. Safari gives a wake lock only to https pages, not over plain Wi-Fi.
// But it leaves the screen on while a film with sound plays (not looped, not muted), so a silent one plays unseen.
let wakeLock = null, filmAt = -1e9;
const film = document.createElement("video");
film.setAttribute("playsinline", ""); film.setAttribute("x-webkit-airplay", "deny"); film.disableRemotePlayback = true;
film.preload = "none"; film.src = "/static/img/awake.mp4"; film.id = "film"; film.setAttribute("aria-hidden", "true");
document.body.append(film);
film.addEventListener("timeupdate", () => { if (film.currentTime > 580) film.currentTime = 1; });
function rollFilm(on) {
  if (!on) film.pause();
  else if (film.paused) { filmAt = performance.now(); film.play().catch(() => {}); }
}
// iOS stops the voice when the film starts: the voice goes on at once
for (const a of [P.audio, P.spare]) a.addEventListener("pause", () => {
  if (a === P.audio && P.active && !P.paused && !a.ended && performance.now() - filmAt < 2000) a.play().catch(() => {});
});
async function keepAwake(on) {
  if (!("wakeLock" in navigator)) { if (IS_TOUCH) rollFilm(on); return; }
  try {
    if (on && !wakeLock && document.visibilityState === "visible") {
      wakeLock = await navigator.wakeLock.request("screen");
      wakeLock.addEventListener("release", () => { wakeLock = null; });
    } else if (!on && wakeLock) { const w = wakeLock; wakeLock = null; await w.release(); }
  } catch {}
}
function updatePlayBtn() {
  keepAwake(P.active && !P.paused);
  const b = $("#playBtn");
  $("use", b).setAttribute("href", P.active && !P.paused ? "#i-pause" : "#i-play");
  b.classList.toggle("playing", P.active && !P.paused);
}
function setWaiting(on) { $("#playBtn").classList.toggle("waiting", on); }

function togglePlay() {
  if (!S.book) return;
  if (!P.active) startPlayback(S.ch, S.cursor);
  else if (P.paused) resume();
  else pause();
}
function startPlayback(ch, idx) {
  stopPlayback(true);
  P.active = true; P.paused = false; P.failures = 0;
  const tok = ++P.token;
  updatePlayBtn(); idleKick();
  runLoop(tok, ch, idx);
}
function stopPlayback(silent) {
  P.token++;
  const wasActive = P.active;
  P.active = false; P.paused = false; P.cur = null;
  try { P.audio.pause(); } catch {}
  if (P.stopCur) P.stopCur();
  P.gateWaiters.splice(0).forEach((r) => r());
  P.spareSrc = null;
  clearWord(); clearAllHL(); setWaiting(false); updatePlayBtn();
  if (wasActive && S.chap) { S.cursor = P.ch === S.ch && P.idx >= 0 ? P.idx : S.cursor; markMarks(); }
  document.body.classList.remove("idle");
}
function pause() { P.paused = true; P.audio.pause(); updatePlayBtn(); document.body.classList.remove("idle"); }
function resume() {
  P.paused = false;
  if (P.cur && P.audio.src && !P.audio.ended) P.audio.play().catch(() => {});
  P.gateWaiters.splice(0).forEach((r) => r());
  updatePlayBtn(); idleKick();
}

async function runLoop(tok, ch, idx) {
  try {
    while (alive(tok)) {
      const chap = await loadChapter(ch);
      if (!alive(tok)) return;
      if (idx >= chap.paras.length) {
        if (ch + 1 < S.book.toc.length) { ch++; idx = 0; continue; }
        stopPlayback(); toast("Finis. ❦ You have reached the end of the book."); return;
      }
      const p = chap.paras[idx];
      if (silentPara(p)) { idx++; continue; }
      P.ch = ch; P.idx = idx; P.lang = null;
      if (S.ch !== ch) await gotoChapter(ch, idx, { anim: "next" });
      else if (idx < S.pages[S.page][0] || idx >= S.pages[S.page][1]) showPage(pageOf(idx), pageOf(idx) > S.page ? "next" : "prev");
      S.cursor = idx; markMarks(); updateWhereabouts(); saveProgress(ch, idx);
      $(`.pair[data-i="${idx}"]`, inner())?.scrollIntoView({ block: "nearest", behavior: "smooth" });
      renderStatus();
      lookAhead(tok, ch, idx);
      let langs = order().filter((l) => l !== "en" || trOf(ch, idx) != null || aiOn());   // no English: read the German only
      if (!langs.length) langs = ["de"];
      for (let li = 0; li < langs.length; li++) {
        await gate(); if (!alive(tok)) return;
        let lang = langs[li];
        if (lang === "en" && !(await englishFor(ch, idx, tok))) {
          if (!alive(tok)) return;
          if (langs.length > 1) continue;
          lang = "de";
        }
        try {
          await speak(ch, idx, lang, tok);
          P.failures = 0;
        } catch (err) {
          if (!alive(tok)) return;
          if (++P.failures >= 3) throw err;
          toast(`Skipped a paragraph: ${err.message}`);
          break;
        }
        if (!alive(tok)) return;
        if (li < langs.length - 1) await pausableSleep(+S.settings.pauseLang);
      }
      await pausableSleep(+S.settings.pausePara);
      idx++;
    }
  } catch (e) {
    if (alive(tok)) { console.error(e); stopPlayback(); toast(e.message || "Reading stopped.", 6000); }
  }
}

function voiceFor(lang) { return lang === "de" ? S.settings.deVoice : S.settings.enVoice; }
function rateFor(lang) { return +(lang === "de" ? S.settings.deRate : S.settings.enRate); }

function getClip(ch, idx, lang, seg) {
  const voice = voiceFor(lang), rate = rateFor(lang);
  const key = [S.book.id, ch, idx, lang, seg, voice, rate].join("|");
  if (P.clips.has(key)) return P.clips.get(key);
  const book = S.book.id;
  const pr = (async () => {
    for (let attempt = 0; ; attempt++) {
      try {
        const c = await api(`/api/speech?book=${book}&ch=${ch}&idx=${idx}&lang=${lang}&seg=${seg}&voice=${encodeURIComponent(voice)}&rate=${rate}`);
        if (c.url) {                                 // keep the audio in memory: it starts at once, also over Wi-Fi
          try { const r = await fetch(withT(c.url)); if (r.ok) c.blobUrl = URL.createObjectURL(await r.blob()); } catch {}
        }
        return c;
      } catch (e) {
        if (e.status === 409) return { skip: true, nseg: 1, seg };   // no English for this paragraph
        if (attempt < 2) { await delay(1200); continue; }
        throw new Error(e.status === 502 ? "The voice service can't be reached — the Edge voices need an internet connection." : "Speech failed.");
      }
    }
  })();
  P.clips.set(key, pr);
  pr.catch(() => P.clips.delete(key));
  if (P.clips.size > 80) {
    const [k0, old] = P.clips.entries().next().value; P.clips.delete(k0);
    old.then((c) => { if (c.blobUrl && c.blobUrl !== P.audio.src && c.blobUrl !== P.spareSrc) URL.revokeObjectURL(c.blobUrl); }, () => {});
  }
  return pr;
}

const silentPara = (p) => !p || p.k === "s" || (p.k === "h" && !S.settings.readHeadings);

// Prepare the audio of this paragraph and the next two, both languages, in reading order, one clip at a time.
// (The engine starts a paragraph's later chunks as soon as its first one is asked for.)
async function lookAhead(tok, ch, idx) {
  const run = ++P.ahead;
  const live = () => alive(tok) && P.ahead === run;
  const langs = order();
  for (let n = 0; n < 3 && live();) {
    const chap = await loadChapter(ch).catch(() => null);
    if (!chap || !live()) return;
    if (idx >= chap.paras.length) { if (ch + 1 < S.book.toc.length) { ch++; idx = 0; continue; } return; }
    if (!silentPara(chap.paras[idx])) {
      for (const lang of langs) {
        if (lang === "en" && trOf(ch, idx) == null) continue;      // no English for this paragraph
        try {
          const first = await getClip(ch, idx, lang, 0);
          for (let s = 1; s < (first.nseg || 1) && live(); s++) await getClip(ch, idx, lang, s);
        } catch {}
        if (!live()) return;
      }
      n++;
    }
    idx++;
  }
}

// what plays after this clip: the next chunk, the other language, or the next paragraph
function nextItem(ch, idx, lang, seg, nseg) {
  if (seg + 1 < nseg) return [ch, idx, lang, seg + 1];
  const langs = order(), li = langs.indexOf(lang);
  if (li >= 0 && li + 1 < langs.length) {
    const nl = langs[li + 1];
    return nl === "en" && trOf(ch, idx) == null ? null : [ch, idx, nl, 0];
  }
  const c = S.chapCache.get(ch); if (!c) return null;
  let j = idx + 1; while (j < c.paras.length && silentPara(c.paras[j])) j++;
  if (j >= c.paras.length) return null;
  return langs[0] === "en" && trOf(ch, j) == null ? null : [ch, j, langs[0], 0];
}

// load the next clip into the spare player while this one plays, so it starts without a gap
function preloadNext(ch, idx, lang, seg, nseg, tok) {
  const n = nextItem(ch, idx, lang, seg, nseg); if (!n) return;
  getClip(...n).then((c) => {
    if (!alive(tok) || !c || c.skip) return;
    const src = c.blobUrl || new URL(withT(c.url), location.href).href;
    if (P.spareSrc === src || P.audio.src === src) return;
    P.spareSrc = src; P.spare.src = src; P.spare.load();
  }).catch(() => {});
}

async function speak(ch, idx, lang, tok) {
  let seg = 0, n = 1;
  while (seg < n) {
    const clip = await getClip(ch, idx, lang, seg);
    if (!alive(tok)) return;
    n = clip.nseg;
    if (clip.skip) { seg++; continue; }            // nothing speakable (e.g. only numbers or symbols)
    if (seg + 1 < n) getClip(ch, idx, lang, seg + 1).catch(() => {});
    await playClip(clip, ch, idx, lang, tok);
    seg++;
  }
}

function playClip(clip, ch, idx, lang, tok) {
  return new Promise((resolve, reject) => {
    if (!alive(tok)) return resolve();
    const src = clip.blobUrl || new URL(withT(clip.url), location.href).href;
    if (P.spareSrc === src && P.spare.src === src) {           // already loaded in the spare player: swap
      const old = P.audio; P.audio = P.spare; P.spare = old; P.spareSrc = null;
      try { old.pause(); } catch {}
    } else P.audio.src = src;
    const a = P.audio;
    P.lang = lang; P.cur = { clip, ch, idx, lang };
    markMarks();
    a.preservesPitch = true; a.webkitPreservesPitch = true;
    a.playbackRate = (1 + rateFor(lang) / 100) / (1 + clip.rate / 100);
    const cleanup = () => {
      a.removeEventListener("ended", done); a.removeEventListener("error", fail);
      cancelAnimationFrame(P.raf); clearWord(); P.stopCur = null;
    };
    const done = () => { cleanup(); resolve(); };
    const fail = () => { cleanup(); alive(tok) ? reject(new Error("Could not play the audio.")) : resolve(); };
    P.stopCur = () => { cleanup(); resolve(); };
    a.addEventListener("ended", done); a.addEventListener("error", fail);
    $(`.pair[data-i="${idx}"] .${lang}`, inner())?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    if (!P.paused) a.play().catch((err) => { if (alive(tok) && err.name !== "AbortError") { cleanup(); reject(new Error("Audio was blocked: " + err.message)); } });
    startWordHighlight(clip, idx, lang);
    preloadNext(ch, idx, lang, clip.seg || 0, clip.nseg || 1, tok);
  });
}

/* Highlighting what is being read. The paragraph being spoken is split into sentence <span>s
   (plain DOM, works in every WebKit); the sentence being spoken is lit and the rest of the
   paragraph dims. The matching sentence in the other language is marked too when both
   versions have the same number of sentences. Word timings from the voice only decide
   which sentence is current. */
function sentenceRanges(text) {
  const out = []; let start = 0, m;
  const re = /[.!?…]+[»«“”"'’)\]]*(?=\s|$)/g;
  while ((m = re.exec(text))) {
    const end = m.index + m[0].length;
    if (end - start > 1) out.push([start, end]);
    start = end; while (start < text.length && /\s/.test(text[start])) start++;
  }
  if (start < text.length && text.slice(start).trim()) out.push([start, text.length]);
  return out.length ? out : [[0, text.length]];
}
// text nodes of an element with their start offsets, and a Range from character offsets across them
function textNodesOf(el) {
  const out = []; let pos = 0;
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { out.push([n, pos]); pos += n.data.length; }
  return out;
}
function rangeIn(nodes, a, b) {
  let st = null, en = null;
  for (let i = nodes.length - 1; i >= 0 && !(st && en); i--) {
    const [n, p] = nodes[i];
    if (!st && a >= p) st = [n, Math.min(a - p, n.data.length)];
    if (!en && b > p) en = [n, Math.min(b - p, n.data.length)];
  }
  if (!st || !en) return null;
  const r = new Range(); r.setStart(st[0], st[1]); r.setEnd(en[0], en[1]); return r;
}
// WebKit misplaces highlights by the drop cap's width in text that has a ::first-letter:
// give the initial letter a text node of its own
function splitDropcap(el) {
  const t = el && el.firstChild;
  if (!t || t.nodeType !== 3) return;
  const m = t.data.match(/^[\s\p{P}]*\p{L}/u);
  if (m && t.data.length > m[0].length) t.splitText(m[0].length);
}

function splitSentences(el) {
  if (!el || el.classList.contains("pending")) return null;
  if (el.dataset.split === "1") return { spans: [...el.querySelectorAll(".s")], ranges: JSON.parse(el.dataset.ranges) };
  const text = el.textContent, ranges = sentenceRanges(text);
  el.textContent = "";
  let pos = 0;
  for (const [a, b] of ranges) {
    if (a > pos) el.append(text.slice(pos, a));
    const sp = document.createElement("span"); sp.className = "s"; sp.textContent = text.slice(a, b);
    el.append(sp); pos = b;
  }
  if (pos < text.length) el.append(text.slice(pos));
  if (el.classList.contains("de") && el.closest(".dropcap")) splitDropcap(el.firstChild?.nodeType === 1 ? el.firstChild : el);
  el.dataset.split = "1"; el.dataset.ranges = JSON.stringify(ranges);
  applyRare();
  return { spans: [...el.querySelectorAll(".s")], ranges };
}
function setHL(name, range, priority) {          // the saved word, the spoken word, rare words (range or list of ranges)
  if (!window.CSS?.highlights || !window.Highlight) return;
  CSS.highlights.get(name)?.clear();             // iOS repaints a removed or replaced highlight only if it is emptied first
  const ranges = [].concat(range || []);
  if (!ranges.length) { CSS.highlights.delete(name); return; }
  const h = new Highlight(...ranges); h.priority = priority; CSS.highlights.set(name, h);
}
function clearAllHL() {
  setHL("word", null);
  $$(".s.on, .s.echo", inner()).forEach((x) => x.classList.remove("on", "echo"));
  $$(".reading", inner()).forEach((x) => x.classList.remove("reading"));
  P.hlKey = null;
}

function startWordHighlight(clip, idx, lang) {
  if (!S.settings.wordHighlight) return;
  const key = idx + ":" + lang;
  if (P.hlKey !== key) { clearAllHL(); P.hlKey = key; }
  const other = lang === "de" ? "en" : "de";
  const el = $(`.pair[data-i="${idx}"] .${lang}`, inner());
  const me = splitSentences(el);
  if (!me) return;
  const oEl = $(`.pair[data-i="${idx}"] .${other}`, inner());
  const them = oEl && oEl.offsetParent ? splitSentences(oEl) : null;   // only if visible
  const aligned = them && them.spans.length === me.spans.length && me.spans.length > 1;
  el.classList.add("reading");
  const words = clip.words || [];
  let cur = -1;
  const show = (pos) => {
    const k = me.ranges.findIndex(([a, b]) => pos >= a && pos < b);
    if (k < 0 || k === cur || !el.isConnected) return;
    if (cur >= 0) { me.spans[cur]?.classList.remove("on"); if (aligned) them.spans[cur]?.classList.remove("echo"); }
    cur = k;
    me.spans[k].classList.add("on");
    if (aligned) them.spans[k].classList.add("echo");
    const rr = me.spans[k].getBoundingClientRect(), box = inner().getBoundingClientRect();
    if (rr.height && (rr.bottom > box.bottom - 24 || rr.top < box.top)) inner().scrollBy({ top: rr.top - box.top - box.height * 0.25, behavior: "smooth" });
  };
  show(clip.start || 0);                           // the sentence this audio segment starts with
  if (!words.length) return;
  let lastK = -2;
  const tick = () => {
    if (P.paused) { P.raf = requestAnimationFrame(() => setTimeout(tick, 250)); return; }
    const t = P.audio.currentTime;
    let lo = 0, hi = words.length - 1, k = -1;
    while (lo <= hi) { const mid = (lo + hi) >> 1; if (words[mid][2] <= t + 0.06) { k = mid; lo = mid + 1; } else hi = mid - 1; }
    if (k !== lastK) {
      lastK = k;
      if (k >= 0) {
        show(words[k][0]);
        if (S.settings.highlightWords && cur >= 0 && me.spans[cur]) {
          const off = me.ranges[cur][0], a = words[k][0] - off, b = words[k][1] - off;
          const r = a >= 0 ? rangeIn(textNodesOf(me.spans[cur]), a, b) : null;
          if (r) setHL("word", r, 3);
        }
      }
    }
    P.raf = requestAnimationFrame(tick);
  };
  P.raf = requestAnimationFrame(tick);
}
function clearWord() { cancelAnimationFrame(P.raf); setHL("word", null); }

function stepPara(d) {
  if (!S.chap) return;
  const ch = P.active ? P.ch : S.ch;
  const c = (P.active && S.chapCache.get(P.ch)) || S.chap;
  let i = (P.active ? P.idx : S.cursor) + d;
  while (i >= 0 && i < c.paras.length && c.paras[i].k === "s") i += d;
  if (i < 0) return; if (i >= c.paras.length) { if (ch + 1 < S.book.toc.length) { P.active ? startPlayback(ch + 1, 0) : gotoChapter(ch + 1, 0).then(() => saveProgress(ch + 1, 0)); } return; }
  if (P.active) startPlayback(ch, i);
  else { S.cursor = i; if (i < S.pages[S.page][0] || i >= S.pages[S.page][1]) showPage(pageOf(i), d > 0 ? "next" : "prev"); else markMarks(); saveProgress(S.ch, i); }
}

$("#playBtn").addEventListener("click", togglePlay);
$("#prevPara").addEventListener("click", () => stepPara(-1));
$("#nextPara").addEventListener("click", () => stepPara(1));

/* ------------------------------------------------------------------ speed controls */
function setRate(lang, v, commit) {
  v = +v;
  S.settings[lang + "Rate"] = v;
  for (const id of [lang + "Rate", lang + "Rate2"]) { $("#" + id).value = v; $("#" + id + "Out").textContent = rateLabel(v); }
  if (P.cur && P.cur.lang === lang) P.audio.playbackRate = (1 + v / 100) / (1 + P.cur.clip.rate / 100);
  if (commit) saveSettings({ [lang + "Rate"]: v });
}
for (const l of ["de", "en"]) for (const id of [l + "Rate", l + "Rate2"]) {
  $("#" + id).addEventListener("input", (e) => setRate(l, e.target.value, false));
  $("#" + id).addEventListener("change", (e) => setRate(l, e.target.value, true));
}

/* ------------------------------------------------------------------ top bar & settings */
function setLayout(v) { if (v === S.settings.layout) return; saveSettings({ layout: v }); applySettings({ repaginate: true }); }
function setTheme(v) { saveSettings({ theme: v }); applySettings(); native({ theme: v }); }
function native(msg) { try { window.webkit?.messageHandlers?.zw?.postMessage(msg); } catch {} }

// called by the Mac app (File ▸ Add Book…, or opening a book from Finder)
window.importPaths = async (paths) => {
  for (const path of paths) {
    try {
      const r = await api("/api/import", { json: { path } });
      if (r.exists) toast("That book is already on your shelf.");
      else if (r.job) { S.jobs.set(r.job.id, r.job); toast(`Importing “${r.job.name.replace(/^[0-9A-F]{8}-/i, "")}”…`); }
    } catch (e) { toast(e.message || "Import failed."); }
  }
  if (!$("#library").classList.contains("hidden")) renderShelf();
  else if (paths.length) { await showLibrary(); }
};

// media keys / Control Centre
if ("mediaSession" in navigator) {
  const ms = navigator.mediaSession;
  try {
    ms.setActionHandler("play", () => { if (!P.active || P.paused) togglePlay(); });
    ms.setActionHandler("pause", () => { if (P.active && !P.paused) togglePlay(); });
    ms.setActionHandler("nexttrack", () => stepPara(1));
    ms.setActionHandler("previoustrack", () => stepPara(-1));
  } catch {}
}
function updateMediaSession() {
  if (!("mediaSession" in navigator) || !S.book || typeof MediaMetadata === "undefined") return;
  navigator.mediaSession.metadata = new MediaMetadata({ title: S.chap ? S.chap.title : S.book.title, artist: S.book.author || "", album: S.book.title });
}
$$("#layoutSeg button").forEach((b) => b.addEventListener("click", () => setLayout(b.dataset.layout)));
$$("#layoutSeg2 button").forEach((b) => b.addEventListener("click", () => setLayout(b.dataset.v)));
$$("#themeSeg button").forEach((b) => b.addEventListener("click", () => setTheme(b.dataset.v)));
$("#themeBtn").addEventListener("click", () => setTheme(S.settings.theme === "dark" ? "light" : "dark"));
$("#trBtn").addEventListener("click", () => { saveSettings({ showTranslation: !S.settings.showTranslation }); applySettings({ repaginate: true }); });
$("#backBtn").addEventListener("click", showLibrary);

function openDrawer(id) { closeDrawers(); $("#" + id).classList.add("open"); $("#scrim").classList.add("on"); document.body.classList.remove("idle"); }
function closeDrawers() { $$(".drawer").forEach((d) => d.classList.remove("open")); $("#scrim").classList.remove("on"); }
$("#tocBtn").addEventListener("click", () => {
  openDrawer("toc"); markToc(); showTocTab("toc"); loadCoverage();
  ($("#tocList li.sec.on") || $(`#tocList li.ch[data-n="${S.ch}"]`))?.scrollIntoView({ block: "center" });
});
function openSettings() { openDrawer("settings"); loadTranslated(); loadPhone(); loadAi(); }     // also called by the Mac menu
$("#setBtn").addEventListener("click", openSettings);
$("#libSettings").addEventListener("click", openSettings);
$("#scrim").addEventListener("click", closeDrawers);
$$(".drawer .close").forEach((b) => b.addEventListener("click", closeDrawers));

let fsT;
$("#fontSize").addEventListener("input", (e) => {
  const v = +e.target.value; S.settings.fontSize = v; $("#fontSizeOut").textContent = v + "px";
  document.documentElement.style.setProperty("--fs", v + "px");
  clearTimeout(fsT); fsT = setTimeout(() => { saveSettings({ fontSize: v }); applySettings({ repaginate: true }); }, 200);
});
$("#showTr").addEventListener("change", (e) => { saveSettings({ showTranslation: e.target.checked }); applySettings({ repaginate: true }); });
$("#order").addEventListener("change", (e) => saveSettings({ order: e.target.value }));
for (const id of ["pauseLang", "pausePara"]) {
  $("#" + id).addEventListener("input", (e) => { $("#" + id + "Out").textContent = (e.target.value / 1000).toFixed(2) + "s"; });
  $("#" + id).addEventListener("change", (e) => saveSettings({ [id]: +e.target.value }));
}
for (const id of ["readHeadings", "wordHighlight", "resumeOnLaunch", "highlightWords"]) $("#" + id).addEventListener("change", (e) => saveSettings({ [id]: e.target.checked }));
$("#markRare").addEventListener("change", (e) => { saveSettings({ markRare: e.target.checked }); applyRare(); });
$("#knownLevel").addEventListener("change", (e) => { saveSettings({ knownLevel: +e.target.value }); sendSettings().then(() => { S.marks.clear(); refreshMarks(); }); });
$("#deVoice").addEventListener("change", (e) => saveSettings({ deVoice: e.target.value }));
$("#enVoice").addEventListener("change", (e) => saveSettings({ enVoice: e.target.value }));

const previewAudio = new Audio();
$$("[data-preview]").forEach((b) => b.addEventListener("click", async () => {
  const lang = b.dataset.preview;
  try {
    const r = await api(`/api/voice-preview?lang=${lang}&voice=${encodeURIComponent(voiceFor(lang))}&rate=${rateFor(lang)}`);
    previewAudio.src = withT(r.url); previewAudio.play();
  } catch { toast("Could not reach the voice service."); }
}));

function voiceLabel(v) {
  const [lang, region, ...rest] = v.id.split("-");
  const name = rest.join("-").replace("Neural", "").replace("Multilingual", " · multilingual").replace("Expressive", " · expressive");
  return `${name} (${lang}-${region}, ${v.gender === "Female" ? "female" : "male"})`;
}
async function loadVoices() {
  try { S.voices = (await api("/api/voices")).voices; } catch { return; }
  const groups = (filter) => {
    const by = {};
    for (const v of S.voices.filter(filter)) (by[v.locale] = by[v.locale] || []).push(v);
    return Object.entries(by).map(([loc, vs]) => `<optgroup label="${esc(loc)}">${vs.map((v) => `<option value="${esc(v.id)}">${esc(voiceLabel(v))}</option>`).join("")}</optgroup>`).join("");
  };
  $("#deVoice").innerHTML = groups((v) => v.locale.startsWith("de")) +
    `<optgroup label="Multilingual (can read German)">${S.voices.filter((v) => !v.locale.startsWith("de") && v.id.includes("Multilingual")).map((v) => `<option value="${esc(v.id)}">${esc(voiceLabel(v))}</option>`).join("")}</optgroup>`;
  $("#enVoice").innerHTML = groups((v) => v.locale.startsWith("en"));
  for (const [sel, val] of [["#deVoice", S.settings.deVoice], ["#enVoice", S.settings.enVoice]]) {
    if (![...$(sel).options].some((o) => o.value === val)) $(sel).insertAdjacentHTML("afterbegin", `<option value="${esc(val)}">${esc(val)}</option>`);
    $(sel).value = val;
  }
}

// Settings ▸ Translation: how much of this book has English
async function loadTranslated() {
  const el = $("#trInfo"); if (!el) return;
  if (!S.book) { el.textContent = "Open a book to see how much of it is translated."; return; }
  let r; try { r = await api(`/api/books/${S.book.id}/translated`); } catch { return; }
  const pct = r.total ? Math.floor((r.translated / r.total) * 100) : 0;
  const by = Object.entries(r.by || {}).sort((x, y) => y[1] - x[1])
    .map(([m, n]) => `${n.toLocaleString("en")} by ${m.startsWith("claude") ? "Claude" : m}`).join(", ");
  el.innerHTML = `<b>${esc(S.book.title || "This book")}</b>: ${r.translated.toLocaleString("en")} of ${r.total.toLocaleString("en")} paragraphs have English (${pct}&nbsp;%)` +
    (by ? `<br>${esc(by)}` : "") + ".";
}

// Settings ▸ Translation, on the Mac only: who translates. A saved key is never sent back to the page.
let ai = null;
async function loadAi() {
  if (IS_TOUCH) { $("#aiSet").classList.add("hidden"); return; }
  try { renderAi(await api("/api/ai")); } catch { $("#aiSet").classList.add("hidden"); }
}
function renderAi(r) {
  ai = r; const p = r.provider, name = { claude: "Anthropic", openai: "OpenAI" }[p];
  $("#aiProvider").value = p; $("#aiBox").classList.toggle("hidden", p === "off");
  if (p === "off") return;
  $("#aiModel").value = r.models[p];
  $("#aiModels").innerHTML = r.suggested[p].map((m) => `<option value="${esc(m)}">`).join("");
  $("#aiWords").checked = r.words; $("#aiWordModelRow").classList.toggle("hidden", p !== "ollama" || !r.words);
  $("#aiWordModel").value = r.models.ollamaWords;
  $("#aiWordModels").innerHTML = r.suggested.ollamaWords.map((m) => `<option value="${esc(m)}">`).join("");
  $("#aiUrl").value = r.ollamaUrl; $("#aiUrlRow").classList.toggle("hidden", p !== "ollama");
  $("#aiKeyRow").classList.toggle("hidden", !name);
  $("#aiKey").value = ""; $("#aiKey").placeholder = r.keys[p] ? "Saved. Type a new one to replace it." : "Paste your key";
  $("#aiKeySave").textContent = r.keys[p] ? "Remove" : "Save";
  const here = /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:|\/|$)/i.test(r.ollamaUrl);
  $("#aiNote").textContent = name
    ? `The pages you read, and the words you ask about, are sent to ${name}, which charges your account for them. The key is kept on this Mac, in a file only you can read.`
    : (here ? "Nothing leaves this Mac." : "The pages you read, and the words you ask about, are sent to the computer at Ollama's address.")
      + " Install Ollama and a model first: the guide in the project's README says how.";
}
async function saveAi(change) {
  try { renderAi(await api("/api/ai", { json: change })); } catch { toast("Could not save that."); return; }
  $("#aiResult").textContent = ""; S.settings.aiProvider = ai.provider; S.settings.aiWords = ai.words;
  if (S.chap && !$("#reader").classList.contains("hidden")) reflow();
}
$("#aiProvider").addEventListener("change", (e) => saveAi({ provider: e.target.value }));
$("#aiModel").addEventListener("change", (e) => saveAi({ models: { [ai.provider]: e.target.value } }));
$("#aiWords").addEventListener("change", (e) => saveAi({ words: e.target.checked }));
$("#aiWordModel").addEventListener("change", (e) => saveAi({ models: { ollamaWords: e.target.value } }));
$("#aiUrl").addEventListener("change", (e) => saveAi({ ollamaUrl: e.target.value.trim() }));
$("#aiKey").addEventListener("input", (e) => { $("#aiKeySave").textContent = ai.keys[ai.provider] && !e.target.value ? "Remove" : "Save"; });
$("#aiKey").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#aiKeySave").click(); });
$("#aiKeySave").addEventListener("click", async () => {
  const key = $("#aiKey").value.trim(), had = ai.keys[ai.provider];
  if (!key && (!had || !(await confirmBox("Remove the saved API key from this Mac?", "Remove")))) return;
  await saveAi({ keys: { [ai.provider]: key } });
});
$("#aiTest").addEventListener("click", async () => {
  const out = $("#aiResult"), b = $("#aiTest"); b.disabled = true; out.textContent = "Translating one sentence…";
  try { const r = await api("/api/ai/test", { json: {} }); out.textContent = r.ok ? `${r.de} → ${r.en}` : r.message; }
  catch { out.textContent = "Zwiesprache's engine did not answer."; }
  b.disabled = false;
});

/* ------------------------------------------------------------------ keyboard & idle */
// a control reached with Tab keeps its own keys: Space and Enter press it, arrows move a slider
function controlUses(el, k) {
  if (!el.matches(":focus-visible")) return false;
  if (el.matches("input[type=range]")) return /^(Arrow|Page|Home|End)/.test(k);
  return el.matches("button, a, input[type=checkbox]") && (k === " " || k === "Enter");
}
document.addEventListener("keydown", (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (!$("#modal").classList.contains("hidden")) { modalKey(e); return; }
  const k = e.key;
  if (k === "Escape" && $(".drawer.open")) { closeDrawers(); return; }
  if (e.target.matches("input[type=text], input[type=password], select") || controlUses(e.target, k)) return;
  if ($("#reader").classList.contains("hidden")) return;
  if (k === " ") { e.preventDefault(); togglePlay(); }
  else if (k === "ArrowRight" || k === "PageDown") { e.preventDefault(); nextPage(); }
  else if (k === "ArrowLeft" || k === "PageUp") { e.preventDefault(); prevPage(); }
  else if (k === "ArrowDown") { e.preventDefault(); stepPara(1); }
  else if (k === "ArrowUp") { e.preventDefault(); stepPara(-1); }
  else if (k === "Escape") showLibrary();
  else if (k === "l" || k === "L") setLayout(S.settings.layout === "side" ? "interleaved" : "side");
  else if (k === "t" || k === "T") $("#trBtn").click();
  else if (k === "c" || k === "C") $("#tocBtn").click();
  else if (k === "w" || k === "W") $("#wordsBtn").click();
  else if (k === "b" || k === "B") $("#bmBtn").click();
  else if (k === "+" || k === "=") { $("#fontSize").value = +S.settings.fontSize + 1; $("#fontSize").dispatchEvent(new Event("input")); }
  else if (k === "-") { $("#fontSize").value = +S.settings.fontSize - 1; $("#fontSize").dispatchEvent(new Event("input")); }
});

let idleT;
function idleKick() {
  document.body.classList.remove("idle"); clearTimeout(idleT);
  idleT = setTimeout(() => { if (P.active && !P.paused && !$(".drawer.open")) document.body.classList.add("idle"); }, 3200);
}
document.addEventListener("mousemove", idleKick);

let resizeT;
window.addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => { if (S.chap && !$("#reader").classList.contains("hidden")) reflow(); }, 160); });

/* ------------------------------------------------------------------ boot */
const fontsReady = Promise.race([document.fonts.ready, delay(2500)]);

(async function init() {
  try { S.settings = await api("/api/settings"); } catch (e) {
    document.body.innerHTML = `<p style='padding:40px;color:#c9a45c;font-family:Georgia,serif;font-size:18px;line-height:1.5'>Could not reach Zwiesprache on the Mac.<br><br>` +
      `Make sure the Mac is awake with Zwiesprache open, phone access is on in its Settings, and this device is on the same Wi-Fi (or Tailscale is on, if you use it).</p>`;
    return;
  }
  if (IS_TOUCH) Object.assign(S.settings, { fontSize: 18, layout: "interleaved" }, JSON.parse(localStorage.getItem("zw-device") || "{}"));
  applySettings();
  native({ theme: S.settings.theme });
  connectEvents();
  loadVoices();
  let lib = null;
  try { lib = await api("/api/library"); } catch {}
  if (S.settings.resumeOnLaunch && lib && lib.last && lib.books.some((b) => b.id === lib.last)) await openBook(lib.last);
  else await showLibrary();
})();


/* ------------------------------------------------------------------ iPhone and iPad */
// iOS only lets audio play after a tap: unlock every player on the first touch.
function silentWavURL(seconds = .1) {
  const n = Math.round(8000 * seconds), buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  const w = (o, t) => [...t].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt "); v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, 8000, true); v.setUint32(28, 16000, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data"); v.setUint32(40, n * 2, true);
  return URL.createObjectURL(new Blob([buf], { type: "audio/wav" }));
}
let audioUnlocked = false;
function unlockAudio() {
  if (audioUnlocked || !IS_TOUCH) return;
  audioUnlocked = true;
  const silent = silentWavURL();
  const players = [P.audio, P.spare, previewAudio];
  if (typeof sayAudio !== "undefined") players.push(sayAudio);
  for (const a of players) {
    if (a === P.audio && P.active) continue;
    if (a === P.spare) P.spareSrc = null;
    try { a.src = silent; const pr = a.play(); if (pr) pr.then(() => a.pause()).catch(() => {}); } catch {}
  }
}
document.addEventListener("touchend", unlockAudio, true);

// swipe left / right on the page to turn it
let touch0 = null;
$("#stage").addEventListener("touchstart", (e) => {
  touch0 = e.touches.length === 1 ? { x: e.touches[0].clientX, y: e.touches[0].clientY, t: Date.now() } : null;
}, { passive: true });
$("#stage").addEventListener("touchend", (e) => {
  if (!touch0) return;
  const t = e.changedTouches[0], dx = t.clientX - touch0.x, dy = t.clientY - touch0.y, quick = Date.now() - touch0.t < 800;
  touch0 = null;
  if (quick && Math.abs(dx) > 55 && Math.abs(dy) < Math.abs(dx) * 0.6) { dx < 0 ? nextPage("swipe") : prevPage("swipe"); }
}, { passive: true });

// coming back to the app (or switching device): continue where the other device stopped
document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState !== "visible") return;
  if (P.active && !P.paused) keepAwake(true);
  if (!$("#library").classList.contains("hidden")) { renderShelf(); return; }
  if (!S.book || P.active || $("#reader").classList.contains("hidden") || !S.pages.length) return;
  try {
    const b = await api("/api/books/" + S.book.id);
    const p = b.progress || {};
    const [a, z] = S.pages[S.page];
    if ((p.chapter || 0) !== S.ch || (p.para || 0) < a || (p.para || 0) >= z) {
      await gotoChapter(p.chapter || 0, p.para || 0, { anim: null });
      toast("Continuing where you stopped on the other device.");
    }
  } catch {}
});

// Mac only: let a paired iPhone or iPad in, over the same Wi-Fi or through Tailscale
async function loadPhone() {
  if (IS_TOUCH) { $("#phoneSet").classList.add("hidden"); return; }
  try { renderPhone(await api("/api/phone")); } catch { $("#phoneSet").classList.add("hidden"); }
}
function renderPhone(r) {
  $("#phoneAccess").checked = !!r.enabled;
  $("#phoneBox").classList.toggle("hidden", !r.enabled);
  $("#phonePair").classList.toggle("hidden", !r.urls.length);
  $("#phoneState").textContent = r.urls.length ? ""
    : !r.portOk ? "Phone access is unavailable right now: another program uses its port. Restart Zwiesprache."
    : r.open ? "This Mac is not on a network. Connect it to your Wi-Fi, then open Settings again."
    : "Phone access could not be opened. Restart Zwiesprache.";
  $("#phoneAway").checked = !!r.away;
  $("#phoneStep1").textContent = r.tailscale ? "Install Tailscale on the iPhone or iPad, sign in with the same account as on this Mac, and leave it on."
    : "Connect the iPhone or iPad to the same Wi-Fi as this Mac.";
  $("#awayNote").textContent = !r.away ? ""
    : r.tailscale ? "This code works at home and away. Devices added before you switched this on need to scan it once more."
    : "Tailscale is not connected on this Mac. Open the Tailscale app and sign in, then open Settings again. Until then this works at home only.";
  $("#phoneQr").innerHTML = r.qr || "";                         // SVG made by our own engine
  $("#phoneUrl").innerHTML = r.urls.map((u, i) => `${i ? "If that does not open, try" : "Or type this address in Safari"}:<br><code>${esc(u)}</code>`).join("<br>");
}
$("#phoneAccess").addEventListener("change", async (e) => {
  try { renderPhone(await api("/api/phone", { json: { enabled: e.target.checked } })); } catch { toast("Could not change phone access."); }
});
$("#phoneAway").addEventListener("change", async (e) => {
  try { renderPhone(await api("/api/phone", { json: { away: e.target.checked } })); } catch { toast("Could not change phone access."); }
});
$("#phoneNew").addEventListener("click", async () => {
  if (await confirmBox("Make a new pairing code? Devices paired with the old code stop working until they scan the new one.", "New code")) {
    renderPhone(await api("/api/phone", { json: { newToken: true } }));
  }
});


/* ------------------------------------------------------------------ rename a book */
function editBookDetails(id, title, author) {
  const m = $("#editBook");
  $("#editTitle").value = title; $("#editAuthor").value = author;
  m.classList.remove("hidden"); $("#editTitle").focus(); $("#editTitle").select();
  const close = () => { m.classList.add("hidden"); $("#editSave").onclick = $("#editCancel").onclick = null; };
  $("#editCancel").onclick = close;
  $("#editSave").onclick = async () => {
    const t = $("#editTitle").value.trim(); if (!t) return;
    try {
      await api(`/api/books/${id}/meta`, { json: { title: t, author: $("#editAuthor").value.trim() } });
      if (S.book && S.book.id === id) { S.book.title = t; $("#bookTitle").textContent = t; }
      close(); renderShelf();
    } catch { toast("Could not rename the book."); }
  };
}
$("#editBook").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target !== $("#editCancel")) { e.preventDefault(); $("#editSave").click(); }
  if (e.key === "Escape") { e.preventDefault(); $("#editCancel").click(); }
  e.stopPropagation();
});


/* ------------------------------------------------------------------ pages left */
function pagesLeftText() {
  if (!S.chap || !S.pages.length) return "";
  const secs = (S.book.toc[S.ch] || {}).sections || [];
  const start = S.pages[S.page][0];
  const next = secs.find((x) => x.para > start);
  const end = next ? next.para : S.chap.paras.length;
  const inSection = secs.length && sectionAt(S.ch, start);
  const leftSec = inSection ? Math.max(0, pageOf(Math.max(start, end - 1)) - S.page) : null;
  const leftCh = S.pages.length - 1 - S.page;
  let chars = 0, paras = 0;
  for (let i = start; i < (inSection ? end : S.chap.paras.length); i++) { const p = S.chap.paras[i]; if (p.k !== "s") { chars += p.t.length; paras++; } }
  const langs = order();
  const deR = 1 + (+S.settings.deRate || 0) / 100, enR = 1 + (+S.settings.enRate || 0) / 100;
  let secsAudio = 0;
  if (langs.includes("de")) secsAudio += chars / 14 / deR;
  if (langs.includes("en")) secsAudio += chars * 0.92 / 15 / enR;
  secsAudio += paras * ((+S.settings.pausePara || 0) + (langs.length > 1 ? +S.settings.pauseLang || 0 : 0)) / 1000;
  const mins = Math.max(1, Math.round(secsAudio / 60));
  const time = mins >= 60 ? `${Math.floor(mins / 60)} h ${mins % 60} min` : `${mins} min`;
  const pg = (n) => `${n} more page${n === 1 ? "" : "s"}`;
  if (inSection) {
    const sec = leftSec === 0 ? "last page of this section" : `${pg(leftSec)} in this section`;
    return `${sec} · ${leftCh === 0 ? "last page of the chapter" : `${leftCh} in the chapter`} · ~${time} to listen`;
  }
  return `${leftCh === 0 ? "last page of the chapter" : `${pg(leftCh)} in this chapter`} · ~${time} to listen`;
}

/* ------------------------------------------------------------------ bookmarks */
async function loadBookmarks() {
  if (!S.book) return;
  try { S.bookmarks = (await api(`/api/books/${S.book.id}/bookmarks`)).bookmarks; } catch { S.bookmarks = []; }
  renderBookmarks(); markMarks(); updateWhereabouts();
}
function bookmarkOnPage() {
  if (!S.pages.length) return null;
  const [a, b] = S.pages[S.page];
  return S.bookmarks.find((x) => x.chapter === S.ch && x.para >= a && x.para < b) || null;
}
function renderBookmarks() {
  $("#bmCount").textContent = S.bookmarks.length ? `(${S.bookmarks.length})` : "";
  $("#bmList").innerHTML = S.bookmarks.length ? S.bookmarks.map((b) => {
    const ch = S.book.toc[b.chapter] || {}, sec = sectionAt(b.chapter, b.para);
    return `<li class="bm-item" data-id="${b.id}" data-n="${b.chapter}" data-p="${b.para}">
      <div class="bm-where">${esc(titleCase(ch.title || ""))}${sec ? ` · ${esc(sec.title)}` : ""}</div>
      <div class="bm-text" lang="de">${esc(b.snippet)}…</div>
      ${b.note ? `<div class="bm-note">${esc(b.note)}</div>` : ""}
      <div class="bm-acts"><button class="icon" data-edit title="Edit note"><span>✎</span></button><button class="icon" data-del title="Remove"><svg><use href="#i-x"/></svg></button></div>
    </li>`;
  }).join("") : `<li class="bm-empty">No bookmarks yet. Press the ribbon at the top (or B) to mark a page.</li>`;
}
function editBookmark({ snippet, note }) {
  return new Promise((res) => {
    const m = $("#bmEdit");
    $("#bmSnip").textContent = snippet ? `“${snippet.slice(0, 140)}…”` : "";
    $("#bmNote").value = note || "";
    m.classList.remove("hidden"); setTimeout(() => $("#bmNote").focus(), 50);
    const done = (v) => { m.classList.add("hidden"); $("#bmSave").onclick = $("#bmCancel").onclick = null; res(v); };
    $("#bmSave").onclick = () => done($("#bmNote").value.trim());
    $("#bmCancel").onclick = () => done(null);
  });
}
$("#bmEdit").addEventListener("keydown", (e) => {
  if (e.key === "Escape") { e.preventDefault(); $("#bmCancel").click(); }
  if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); $("#bmSave").click(); }
  e.stopPropagation();
});
$("#bmBtn").addEventListener("click", async () => {
  if (!S.book) return;
  const here = bookmarkOnPage();
  if (here) {
    if (!(await confirmBox("Remove the bookmark on this page?", "Remove"))) return;
    await api(`/api/bookmarks/${here.id}`, { method: "DELETE" }).catch(() => {});
    S.bookmarks = S.bookmarks.filter((x) => x.id !== here.id);
    renderBookmarks(); markMarks(); updateWhereabouts(); toast("Bookmark removed.");
    return;
  }
  const para = P.active && P.ch === S.ch ? P.idx : S.cursor;
  const p = S.chap.paras[para] || {};
  const note = await editBookmark({ snippet: p.t, note: "" });
  if (note === null) return;
  try {
    const r = await api(`/api/books/${S.book.id}/bookmarks`, { json: { ch: S.ch, para, note } });
    S.bookmarks = r.bookmarks; renderBookmarks(); markMarks(); updateWhereabouts(); toast("Bookmarked ❦");
  } catch { toast("Could not save the bookmark."); }
});
$("#bmList").addEventListener("click", async (e) => {
  const li = e.target.closest(".bm-item"); if (!li) return;
  const b = S.bookmarks.find((x) => x.id === +li.dataset.id); if (!b) return;
  if (e.target.closest("[data-del]")) {
    await api(`/api/bookmarks/${b.id}`, { method: "DELETE" }).catch(() => {});
    S.bookmarks = S.bookmarks.filter((x) => x.id !== b.id); renderBookmarks(); markMarks(); updateWhereabouts(); return;
  }
  if (e.target.closest("[data-edit]")) {
    const note = await editBookmark(b); if (note === null) return;
    await api(`/api/bookmarks/${b.id}`, { json: { note } }).catch(() => {});
    b.note = note; renderBookmarks(); return;
  }
  closeDrawers();
  if (P.active) startPlayback(b.chapter, b.para); else gotoChapter(b.chapter, b.para).then(() => saveProgress(b.chapter, b.para));
});
function showTocTab(tab) {
  $$(".toc-tabs button").forEach((x) => x.classList.toggle("on", x.dataset.tab === tab));
  $("#tocList").classList.toggle("hidden", tab !== "toc");
  $("#bmList").classList.toggle("hidden", tab !== "bm");
  $("#coverage").classList.toggle("hidden", tab !== "toc");
  $("#tocHead").textContent = tab === "toc" ? "Chapters" : "Bookmarks";
}
$$(".toc-tabs button").forEach((x) => x.addEventListener("click", () => showTocTab(x.dataset.tab)));

// the reading text is selectable only so WebKit paints highlights on it: keep clicks and swipes from selecting
inner().addEventListener("selectstart", (e) => e.preventDefault());

/* ------------------------------------------------------------------ words I may not know */
const WORD_RE = /[\p{L}][\p{L}\p{M}'’-]*/gu;
async function refreshMarks() {
  if (!S.settings.markRare || !S.chap) { applyRare(); return; }
  const want = new Set();
  for (const el of $$(".pair .de", inner())) for (const m of el.textContent.matchAll(WORD_RE)) if (m[0].length >= 3 && !S.marks.has(m[0])) want.add(m[0]);
  if (want.size) {
    try {
      const r = await api("/api/marks", { json: { words: [...want], lang: "de" } });
      for (const [w, v] of Object.entries(r.marks)) S.marks.set(w, v);
      for (const w of want) if (!S.marks.has(w)) S.marks.set(w, { rare: false });
    } catch { return; }
  }
  applyRare();
}
function applyRare() {
  if (!window.CSS?.highlights || !window.Highlight) return;
  if (!S.settings.markRare) { setHL("rare", null); return; }
  const ranges = [];
  for (const el of $$(".pair .de", inner())) {
    let nodes = null;
    for (const m of el.textContent.matchAll(WORD_RE)) {
      const mk = S.marks.get(m[0]);
      if (!mk || !mk.rare) continue;
      nodes = nodes || textNodesOf(el);
      const r = rangeIn(nodes, m.index, m.index + m[0].length);
      if (r) ranges.push(r);
    }
  }
  setHL("rare", ranges, 0);
}
window.setKnown = async function (word, lang, on) {
  await api("/api/known", { json: { word, lang, known: on } });
  S.marks.clear();          // forms of this word can be spelled many ways: ask again for the whole page
  refreshMarks();
};
async function loadCoverage() {
  if (!S.book) return;
  const el = $("#coverage"); el.textContent = "";
  try {
    const r = await api(`/api/books/${S.book.id}/coverage`);
    el.innerHTML = `You know about <b>${r.known}%</b> of the words in this book <span>(your level + words you marked)</span>`;
  } catch {}
}
