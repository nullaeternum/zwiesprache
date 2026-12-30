/* Zwiesprache — press a word to save it (or to have it explained); the word hoard; revision cards */
"use strict";

const W = { stats: { total: 0, due: 0 }, backTo: "library", list: [], review: null, card: null, resume: false, closedAt: 0 };
const sayAudio = new Audio();

/* ------------------------------------------------------------------ finding the clicked word */
const WORDCH = /[\p{L}\p{M}\p{N}'’\-]/u;
window.wordAt = function (x, y) {
  let node, off;
  if (document.caretRangeFromPoint) {
    const r = document.caretRangeFromPoint(x, y); if (!r) return null;
    node = r.startContainer; off = r.startOffset;
  } else if (document.caretPositionFromPoint) {
    const p = document.caretPositionFromPoint(x, y); if (!p) return null;
    node = p.offsetNode; off = p.offset;
  }
  if (!node || node.nodeType !== 3) return null;
  const el = node.parentElement && node.parentElement.closest(".de, .en");
  if (!el || el.classList.contains("pending") || !inner().contains(el)) return null;
  // work on the whole sentence span / paragraph: its text can sit in several nodes (the drop cap is split off)
  const box = node.parentElement.classList.contains("s") ? node.parentElement : el;
  const nodes = textNodesOf(box);
  const base = (nodes.find(([n]) => n === node) || [node, 0])[1];
  const t = box.textContent;
  off += base;
  let a = off, b = off;
  if (!(a < t.length && WORDCH.test(t[a]))) { if (a > 0 && WORDCH.test(t[a - 1])) { a--; b = a; } else return null; }
  while (a > 0 && WORDCH.test(t[a - 1])) a--;
  while (b < t.length && WORDCH.test(t[b])) b++;
  while (a < b && /['’\-]/.test(t[a])) a++;
  while (b > a && /['’\-]/.test(t[b - 1])) b--;
  const word = t.slice(a, b);
  if (!/\p{L}/u.test(word)) return null;
  const range = rangeIn(nodes, a, b); if (!range) return null;
  const hitRect = [...range.getClientRects()].some((q) => x >= q.left - 3 && x <= q.right + 3 && y >= q.top - 3 && y <= q.bottom + 3);
  if (!hitRect) return null;
  let sentence;
  if (node.parentElement.classList.contains("s")) sentence = t.trim();     // already one sentence
  else { const sr = sentenceRanges(t).find(([s, e]) => a >= s && a < e) || [0, t.length]; sentence = t.slice(sr[0], sr[1]).trim(); }
  return { word, a, b, node, range, lang: el.classList.contains("en") ? "en" : "de", sentence };
};

/* ------------------------------------------------------------------ pressing a word saves it */
// the same sentence in the other language: the matching one when both split alike, else the whole paragraph
function otherSide(ch, i, sentence, lang) {
  const c = S.chapCache.get(ch), de = c?.paras[i]?.t, en = c?.tr[i];
  const [mine, other] = lang === "en" ? [en, de] : [de, en];
  if (!mine || !other) return "";
  const a = sentenceRanges(mine), b = sentenceRanges(other);
  const k = a.findIndex(([s, e]) => mine.slice(s, e).trim() === sentence);
  return k >= 0 && a.length === b.length ? other.slice(...b[k]).trim() : other;
}
const storeWord = (hit, ch, para) => api("/api/words", { json: {
  word: hit.word, lang: hit.lang, sentence: hit.sentence, sentence_tr: otherSide(ch, para, hit.sentence, hit.lang),
  book_id: S.book.id, book_title: S.book.title, chapter: ch, para,
} }).then((r) => { setWordStats(r.stats); return r; });
let pickT;
window.saveWord = async function (hit, para) {
  setHL("pick", hit.range, 3); clearTimeout(pickT); pickT = setTimeout(() => setHL("pick", null), 1200);
  try {
    const r = await storeWord(hit, S.ch, para);
    if (r.existed) toast(`“${hit.word}” is already in your word hoard.`);
    else toast(`“${hit.word}” saved to your word hoard ★`, 5000, { label: "Undo", run: async () => { if (await removeWord(r.id) && !$("#words").classList.contains("hidden")) renderWords(); } });
  } catch { toast("Could not save the word."); }
};
async function removeWord(id) {
  try { setWordStats((await api("/api/words/" + id, { method: "DELETE" })).stats); return true; }
  catch { toast("Could not remove the word."); return false; }
}
async function sayWord(lang, text) {
  try {
    const r = await api(`/api/voice-preview?lang=${lang}&voice=${encodeURIComponent(voiceFor(lang))}&rate=${Math.min(0, rateFor(lang))}&text=${encodeURIComponent(text)}`);
    sayAudio.src = withT(r.url); sayAudio.play();
  } catch { toast("The voice service can't be reached."); }
}

/* ------------------------------------------------------------------ the card that explains a pressed word */
// Only when it is switched on in Settings ▸ Translation, and for German words. Otherwise a press just saves the word.
window.pressWord = (hit, para) =>
  (hit.lang === "de" && (S.settings.aiProvider || "off") !== "off" && S.settings.aiWords ? openCard : saveWord)(hit, para);

function noteHTML(n) {
  const sec = (title, body) => (body ? `<div class="wc-sec"><h4>${title}</h4>${body}</div>` : "");
  const p = (t) => (t ? `<p>${esc(t)}</p>` : "");
  const pairs = (l) => (l.length ? `<ul class="wc-list">${l.map((x) => `<li><span lang="de">${esc(x.de)}</span>${x.en ? `<em>${esc(x.en)}</em>` : ""}</li>`).join("")}</ul>` : "");
  return sec("In this sentence", p(n.here)) + sec("Grammar", p(n.grammar)) + sec("Forms", p(n.forms))
    + sec("Common phrases", pairs(n.phrases)) + sec("Examples", pairs(n.examples)) + sec("Good to know", p(n.tip));
}
const lemmaHTML = (n) => `${n.article ? `<span class="art-${n.article}">${n.article}</span> ` : ""}${esc(n.lemma)}`;

function openCard(hit, para) {
  closeCard();
  clearTimeout(W.resumeT);
  if (P.active && !P.paused) { pause(); W.resume = true; }        // the voice waits while the card is open
  clearTimeout(pickT); setHL("pick", hit.range, 3);
  W.card = { hit, para, ch: S.ch, rect: hit.range.getBoundingClientRect(), saved: 0, note: null, error: "" };
  askAbout(W.card);
}
async function askAbout(c) {
  c.error = ""; renderCard(c);
  try {
    const r = await api("/api/explain", { json: { word: c.hit.word, sentence: c.hit.sentence, english: otherSide(c.ch, c.para, c.hit.sentence, "de") } });
    if (r.ok) Object.assign(c, r); else c.error = r.message;
  } catch (e) { c.error = e.status === 409 ? "Explaining words is switched off on the Mac." : "Zwiesprache's engine did not answer."; }
  renderCard(c);
}
function renderCard(c) {
  if (W.card !== c) return;                                         // closed, or another word was pressed meanwhile
  let el = $("#wordcard");
  if (!el) {
    el = document.createElement("div"); el.id = "wordcard"; el.className = "wordcard";
    el.setAttribute("role", "dialog"); el.setAttribute("aria-label", "Word"); document.body.append(el);
  }
  const n = c.note, w = c.hit.word, other = n && n.lemma && n.lemma !== w;
  el.innerHTML = `
    <div class="wc-head">
      <div class="wc-word" lang="de">${other || !n ? esc(w) : lemmaHTML({ ...n, lemma: w })}${other ? `<span class="wc-lemma">${lemmaHTML(n)}</span>` : ""}</div>
      <button class="icon wc-say" title="Pronounce" aria-label="Pronounce"><svg><use href="#i-speaker"/></svg></button>
      <button class="icon wc-close" title="Close (Esc)" aria-label="Close"><svg><use href="#i-x"/></svg></button>
    </div>
    <div aria-live="polite">${n ? `<div class="wc-meta">${n.kind ? `<span class="chip">${esc(n.kind)}</span>` : ""}${pipsHTML(c.freq)}</div>
      ${n.translation ? `<div class="wc-tr">${esc(n.translation)}</div>` : ""}${noteHTML(n)}`
      : c.error ? `<div class="wc-error">${esc(c.error)} <button class="wc-again">Try again</button></div>`
      : `<div class="wc-wait">Looking it up…</div>`}</div>
    <div class="wc-foot"><button class="btn small wc-save ${c.saved ? "on" : ""}" aria-pressed="${!!c.saved}">${c.saved ? "Saved" : "Save"}</button>
      <span>${n ? `By ${esc(c.model)}. It can make mistakes.` : ""}</span></div>`;
  placeCard(el, c.rect);
  $(".wc-close", el).onclick = () => closeCard();
  $(".wc-say", el).onclick = () => sayWord("de", w);
  $(".wc-save", el).onclick = () => toggleSaved(c);
  const again = $(".wc-again", el); if (again) again.onclick = () => askAbout(c);
}
function placeCard(el, r) {                                          // beside the word; a narrow screen shows it as a sheet (CSS)
  const w = Math.min(420, innerWidth - 24), below = innerHeight - r.bottom - 26, above = r.top - 26, under = below >= 330 || below >= above;
  Object.assign(el.style, { width: w + "px", left: clamp(r.left + r.width / 2 - w / 2, 12, innerWidth - w - 12) + "px",
    top: under ? r.bottom + 10 + "px" : "auto", bottom: under ? "auto" : innerHeight - r.top + 10 + "px", maxHeight: Math.max(200, under ? below : above) + "px" });
}
async function toggleSaved(c) {
  if (c.saved) { if (c.existed) toast(`“${c.hit.word}” was in your word hoard before. Remove it there.`); else if (await removeWord(c.saved)) c.saved = 0; }
  else {
    try { const r = await storeWord(c.hit, c.ch, c.para); c.saved = r.id; c.existed = r.existed; } catch { toast("Could not save the word."); }
  }
  renderCard(c);
}
window.closeCard = function () {
  if (!W.card) return;
  W.card = null; W.closedAt = performance.now();
  $("#wordcard").remove(); setHL("pick", null);
  if (W.resume) W.resumeT = setTimeout(() => {                       // a moment later, in case another word is pressed
    if (W.card) return;
    W.resume = false;
    if (P.active && P.paused && !$("#reader").classList.contains("hidden")) resume();
  }, 350);
};
window.cardJustClosed = () => performance.now() - W.closedAt < 500;
document.addEventListener("pointerdown", (e) => { if (W.card && !e.target.closest?.("#wordcard")) closeCard(); }, true);
inner().addEventListener("scroll", () => closeCard(), { passive: true });
window.addEventListener("resize", () => closeCard());

/* ------------------------------------------------------------------ word hoard view */
window.setWordStats = function (st) {
  if (!st) return;
  W.stats = st;
  const due = st.due || 0;
  for (const id of ["libDue", "readerDue"]) { const b = $("#" + id); if (b) { b.textContent = due ? String(due) : ""; b.classList.toggle("on", due > 0); } }
  $("#dueCount").textContent = due ? `· ${due} due` : "· nothing due";
  $("#reviseBtn").disabled = !due;
  $("#wordTotals").textContent = st.total ? `${st.total} word${st.total === 1 ? "" : "s"}` : "empty for now";
};

async function showWords() {
  W.backTo = $("#reader").classList.contains("hidden") ? "library" : "reader";
  closeCard(); W.resume = false;
  if (P.active && !P.paused) pause();
  closeDrawers();
  showView("words");
  document.title = "Wortschatz";
  await renderWords();
}
async function leaveWords() {
  if (W.backTo === "reader" && S.book) { showView("reader"); document.title = S.book.title; requestAnimationFrame(() => S.chap && reflow()); }
  else await showLibrary();
}
$("#openWords").addEventListener("click", showWords);
$("#wordsBtn").addEventListener("click", showWords);
$("#wordsBack").addEventListener("click", leaveWords);

function markIn(sentence, word) {
  const s = esc(sentence || ""); if (!word) return s;
  const re = new RegExp(`(^|[^\\p{L}])(${word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")})(?=[^\\p{L}]|$)`, "iu");
  return s.replace(re, (m, a, b) => `${a}<mark>${b}</mark>`);
}

function pipsHTML(f) {
  if (!f) return "";
  const pips = Array.from({ length: 5 }, (_, i) => `<i class="${i < f.pips ? "on" : ""}"></i>`).join("");
  return `<span class="freq" title="How often the word appears in everyday language (OpenSubtitles frequency list)">${pips}<em>${esc(f.label)}${f.rank ? ` · #${f.rank.toLocaleString("en")}` : ""}</em></span>`;
}

async function renderWords() {
  const q = $("#wordSearch").value.trim();
  let r; try { r = await api("/api/words" + (q ? `?q=${encodeURIComponent(q)}` : "")); } catch { return; }
  W.list = r.words; setWordStats(r.stats);
  const list = $("#wordList");
  if (!r.words.length) {
    list.innerHTML = `<div class="empty"><span class="orn">❦</span>${q ? "No word matches your search." :
      "No words yet.<br>While reading, press any word to save it here for revision."}</div>`;
    return;
  }
  list.innerHTML = r.words.map((w, k) => {
    const due = w.due <= Date.now() / 1000;
    return `<div class="wrow" data-id="${w.id}" style="animation-delay:${Math.min(k, 20) * 25}ms">
      <div class="wl-head">
        <div class="wl-word" lang="${w.lang}"><b>${esc(w.word)}</b></div>
        <div class="wl-meta">${pipsHTML(w.freq)}${due ? `<span class="chip due">due</span>` : ""}</div>
        <div class="wl-actions">
          <button class="icon ${w.known ? "on" : ""}" data-known title="${w.known ? "You know this word: it is not underlined. Press to change" : "I know this word now"}"><svg><use href="#i-check"/></svg></button>
          <button class="icon" data-say title="Pronounce"><svg><use href="#i-speaker"/></svg></button>
          <button class="icon" data-del title="Remove"><svg><use href="#i-x"/></svg></button></div>
      </div>
      ${w.sentence ? `<div class="wl-src">“${markIn(w.sentence, w.word)}”${w.book_title ? ` <span class="wl-book">— ${esc(w.book_title)}</span>` : ""}</div>` : ""}
      ${w.sentence_tr ? `<div class="wl-tr">${esc(w.sentence_tr)}</div>` : ""}
      ${w.note ? `<details class="wl-note"><summary>${lemmaHTML(w.note)}${w.note.translation ? ` · <em>${esc(w.note.translation)}</em>` : ""}</summary>${noteHTML(w.note)}</details>` : ""}
    </div>`;
  }).join("");
}

$("#wordList").addEventListener("click", async (e) => {
  const row = e.target.closest(".wrow"); if (!row) return;
  const w = W.list.find((x) => x.id === +row.dataset.id); if (!w) return;
  if (e.target.closest("[data-known]")) {
    try { await setKnown(w.word, w.lang, !w.known); } catch { toast("Could not change it."); return; }
    toast(w.known ? `“${w.word}” is no longer marked as known` : `“${w.word}” marked as known ✓`); renderWords(); return;
  }
  if (e.target.closest("[data-say]")) { sayWord(w.lang, w.word); return; }
  if (e.target.closest("[data-del]")) {
    if (await confirmBox(`Remove “${w.word}” from your word hoard?`, "Remove") && await removeWord(w.id)) renderWords();
  }
});
let searchT;
$("#wordSearch").addEventListener("input", () => { clearTimeout(searchT); searchT = setTimeout(renderWords, 220); });

/* ------------------------------------------------------------------ revision */
$("#reviseBtn").addEventListener("click", startReview);
async function startReview() {
  let r; try { r = await api("/api/words?due=1"); } catch { return; }
  if (!r.words.length) { toast("Nothing is due — come back later. ❦"); return; }
  W.review = { cards: r.words.sort(() => Math.random() - 0.5), i: 0, shown: false, done: 0 };
  $("#review").classList.remove("hidden");
  showReviewCard();
}
function endReview(msg) {
  W.review = null; $("#review").classList.add("hidden"); renderWords();
  if (msg) toast(msg);
}
function showReviewCard() {
  const R = W.review; if (!R) return;
  if (R.i >= R.cards.length) { endReview(`Revision done — ${R.done} card${R.done === 1 ? "" : "s"}. Gut gemacht! ❦`); return; }
  const w = R.cards[R.i];
  R.shown = false;
  $("#rvProgress").textContent = `${R.i + 1} of ${R.cards.length}`;
  $("#rvBody").innerHTML = `
    <div class="rv-front">
      <div class="rv-word" lang="${w.lang}">${esc(w.word)}</div>
      <button class="icon rv-say" title="Pronounce"><svg><use href="#i-speaker"/></svg></button>
      ${w.sentence ? `<p class="rv-sent">“${markIn(w.sentence, w.word)}”</p>` : ""}
    </div>
    <div class="rv-back hidden">
      ${w.note ? `<p class="rv-note"><b lang="de">${lemmaHTML(w.note)}</b> ${esc(w.note.translation)}</p>` : ""}
      <p class="rv-tr">${w.sentence_tr ? esc(w.sentence_tr) : "This sentence had no English yet when you saved the word."}</p>
    </div>`;
  $(".rv-say").onclick = () => sayWord(w.lang, w.word);
  $$("#rvGrades button").forEach((b, g) => { $("small", b).textContent = (w.intervals || [])[g] || ""; });
  $("#rvShow").classList.remove("hidden"); $("#rvGrades").classList.add("hidden");
}
function revealReview() {
  const R = W.review; if (!R || R.shown) return;
  R.shown = true;
  $(".rv-back").classList.remove("hidden");
  $("#rvShow").classList.add("hidden"); $("#rvGrades").classList.remove("hidden");
  const w = R.cards[R.i];
  sayWord(w.lang, w.word);
}
async function gradeReview(g) {
  const R = W.review; if (!R || !R.shown || R.busy) return;
  R.busy = true;
  const w = R.cards[R.i];
  let r = null;
  try { r = await api(`/api/words/${w.id}/review`, { json: { grade: g } }); } catch (e) {
    if (e.status !== 404) {                                      // (404: the word was removed meanwhile)
      R.busy = false; toast("Your answer could not be saved. Please press it again."); return;
    }
  }
  if (r) {
    setWordStats(r.stats); R.done++;
    if (g === 0) R.cards.push({ ...w, intervals: r.intervals });   // see it again in this session
  }
  R.i++; R.busy = false;
  showReviewCard();
}
$("#rvShow").addEventListener("click", revealReview);
$$("#rvGrades button").forEach((b) => b.addEventListener("click", () => gradeReview(+b.dataset.g)));
$(".rv-close").addEventListener("click", () => endReview());

/* ------------------------------------------------------------------ keys (run before the reader's) */
document.addEventListener("keydown", (e) => {
  if (!$("#modal").classList.contains("hidden")) return;          // the confirm dialog handles its own keys
  if (e.metaKey || e.ctrlKey || e.altKey) return;                 // menu shortcuts
  if (W.card && e.key === "Escape") { closeCard(); e.preventDefault(); e.stopImmediatePropagation(); return; }
  if (W.review) {
    if (e.repeat) { e.preventDefault(); e.stopImmediatePropagation(); return; }
    if (e.key === " " || e.key === "Enter") { e.preventDefault(); W.review.shown ? gradeReview(2) : revealReview(); }
    else if (/^[1-4]$/.test(e.key) && W.review.shown) gradeReview(+e.key - 1);
    else if (e.key === "Escape") endReview();
    e.stopImmediatePropagation(); return;
  }
  if ($(".drawer.open")) return;                                  // Settings over the word hoard
  if (!$("#words").classList.contains("hidden")) {
    if (e.target.matches("input[type=text]")) { if (e.key === "Escape") e.target.blur(); return; }
    if (e.key === "Escape") { e.preventDefault(); leaveWords(); }
    e.stopImmediatePropagation();
  }
}, true);

// initial badge
api("/api/words?q=__none__").then((r) => setWordStats(r.stats)).catch(() => {});
