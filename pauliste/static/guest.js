"use strict";

const MESSAGES = {
  no_tokens: (m) => tr("Plus de jeton pour l'instant. Le prochain arrive dans {m} min.", { m }),
  no_link: () => tr("Je ne reconnais pas ce lien. Partage un titre depuis Spotify, Deezer, YouTube ou Subsonic."),
  unknown_link: () => tr("Je ne reconnais pas ce lien. Partage un titre depuis Spotify, Deezer, YouTube ou Subsonic."),
  not_a_track: () => tr("Partage un seul titre, pas un album ou une playlist."),
  not_found: () => tr("Titre introuvable sur nos sources."),
  no_youtube: () => tr("Introuvable sur YouTube. Essaie une autre version du titre."),
  unsupported: () => tr("Titre introuvable sur nos sources."),
  duplicate: () => tr("Ce titre est déjà dans la file."),
  banned: () => tr("L'hôte a désactivé tes ajouts."),
  slow_down: () => tr("Doucement, réessaie dans une minute."),
  no_guest: () => tr("Choisis d'abord un pseudo."),
  bad_name: () => tr("Le pseudo doit faire entre 1 et 24 caractères."),
  closed: () => tr("La soirée est terminée. Merci d'être venu·e."),
  network: () => tr("Connexion perdue, réessaie."),
  unavailable: () => tr("Le lecteur redémarre, réessaie dans un instant."),
  not_likable: () => tr("Ce titre vient d'être passé, il ne peut plus être liké."),
  not_yours: () => tr("Ce titre n'est plus dans la file."),
  too_late: () => tr("Trop tard : ce titre est déjà prêt, il passe juste après."),
  source_down: () => tr("Cette source ne répond pas pour l'instant. Essaie Tout."),
};
const ADDED = tr("Ajouté. Il passera à ton tour.");
const TO_APPROVE = tr("Titre long : l'hôte doit l'accepter. S'il refuse, ton jeton est rendu.");
const SOURCES = { spotify: "Spotify", subsonic: tr("Bibliothèque"), youtube: "YouTube" };
const LINK_RE = /^\s*\S*(https?:\/\/|spotify:)/i;
const DISMISS_KEY = "pauliste.install.later";

const $ = (id) => document.getElementById(id);
const ICON = (name) => `<svg class="ico"><use href="#i-${name}"/></svg>`;
const ua = navigator.userAgent;
const isIOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const isAndroid = /Android/.test(ua);
const isFirefoxAndroid = isAndroid && /Firefox\//.test(ua); // no install prompt, no share target
const inAppBrowser = /FBAN|FBAV|Instagram|Messenger|Snapchat|TikTok|Line\/|; wv\)/.test(ua);
const isStandalone = () =>
  window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

let me = null;
let nextAt = null; // epoch ms of the next token
let installEvent = null;
let config = {};
let likes = new Set(); // ids of the tracks this guest liked

function minutes(seconds) {
  return Math.max(1, Math.ceil((seconds || 0) / 60));
}

function errorText(code, secondsToNext) {
  const f = MESSAGES[code] || MESSAGES.not_found;
  return f(minutes(secondsToNext));
}

function banner(text, ok) {
  const b = $("banner");
  b.textContent = text;
  b.className = "banner " + (ok ? "ok" : "err");
  clearTimeout(banner.t);
  banner.t = setTimeout(() => b.classList.add("hidden"), 6000);
}

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  const r = await fetch(path, { credentials: "same-origin", ...opts });
  let data = {};
  try { data = await r.json(); } catch (_) { /* not json */ }
  return { status: r.status, data };
}

// ---- identity ---------------------------------------------------------
function cleanUrl() {
  const u = new URL(location.href);
  ["added", "error", "join", "k"].forEach((p) => u.searchParams.delete(p));
  history.replaceState(null, "", u.pathname + u.search);
}

function putKeyInUrl() {
  // Only while the iPhone install guide is open: "Sur l'écran d'accueil" may use
  // the current URL, and the key makes the icon open as the same guest. Never
  // left in the address bar otherwise (a copied link would clone the guest).
  if (me && me.k) history.replaceState(null, "", "/?k=" + encodeURIComponent(me.k));
}

function refreshManifest() {
  // The manifest was fetched before joining (start_url "/"): fetch it again so
  // the installed app's start_url carries this guest's key.
  const link = document.querySelector('link[rel="manifest"]');
  if (link) link.href = "/manifest.webmanifest?v=" + Date.now();
}

function renderMe() {
  const joined = !!(me && me.guest);
  $("join").classList.toggle("hidden", joined);
  $("app").classList.toggle("hidden", !joined);
  if (!joined) return;
  $("me-name").textContent = me.guest.name;
  $("me-name").classList.remove("hidden");
  if (me.liked) { likes = new Set(me.liked); renderLike(); }
  renderMine();
  const n = me.balance;
  $("balance").textContent = n;
  $("balance-label").textContent = trn(n, "jeton", "jetons");
  nextAt = me.seconds_to_next == null ? null : Date.now() + me.seconds_to_next * 1000;
  tickNext();
  renderInstall();
}

function tickNext() {
  const el = $("next");
  if (!me || !me.guest) return;
  if (me.guest.banned) { el.textContent = MESSAGES.banned(); return; }
  if (nextAt == null) { el.textContent = tr("Maximum atteint"); return; }
  const s = Math.round((nextAt - Date.now()) / 1000);
  if (s <= 0) { refreshMe(); return; }
  el.textContent = tr("Prochain jeton dans {m} min", { m: minutes(s) });
}

let likeSeq = 0; // likes asked for: an answer from before a tap must not undo it
let meSeq = 0; // an older answer must not replace a newer one
function showMe(data) { meSeq++; me = data; renderMe(); }
async function refreshMe() {
  const seq = likeSeq, mine = ++meSeq;
  const { status, data } = await api("/api/me");
  if (mine !== meSeq) return;
  if (seq !== likeSeq) delete data.liked;
  if (status === 200) showMe(data);
}

// ---- my tracks: where they are in the queue, and taking one back -------
let failedSeen = null; // null until the first list: old news stays in the card, without a banner
function failedText(t) {
  return t.reason ? tr("Impossible à lire ({why}), jeton rendu", { why: t.reason }) : tr("Impossible à lire, jeton rendu");
}

function renderMine() {
  const mine = me.mine || [];
  const failed = mine.filter((t) => t.failed);
  const fresh = failedSeen && failed.find((t) => !failedSeen.has(t.id));
  failedSeen = new Set(failed.map((t) => t.id));
  if (fresh) banner(`${fresh.title} : ${failedText(fresh)}`, false);
  $("mine-card").classList.toggle("hidden", !mine.length);
  $("mine").innerHTML = mine.map((t) => {
    const where = t.failed ? esc(failedText(t)) : t.approval ? tr("En attente de l'hôte") : t.next ? tr("Prochain titre")
      : t.position === 1 ? tr("1er dans la file") : tr("{n}e dans la file", { n: t.position });
    return `<li><div class="item"><span class="t">${esc(t.title)}</span><span class="a">${esc(t.artist)}</span>
        <span class="src">${where}</span></div>
      ${t.next ? "" : `<button class="secondary icon" type="button" data-cancel="${esc(t.id)}"${t.failed ? " data-failed" : ""} title="${t.failed ? tr("Masquer") : tr("Retirer")}" aria-label="${esc(t.failed ? tr("Masquer {title}", { title: t.title }) : tr("Retirer {title}, jeton rendu", { title: t.title }))}">${ICON("x")}</button>`}</li>`;
  }).join("");
}

async function onMineClick(e) {
  const btn = e.target.closest("button[data-cancel]");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  try {
    const seq = likeSeq, { data } = await api("/api/cancel", { id: btn.dataset.cancel });
    if (seq !== likeSeq) delete data.liked;
    if (data.guest) { showMe(data); btn.disabled = false; } // the answer brings the page's new state
    if (!data.ok || !("failed" in btn.dataset)) banner(data.ok ? tr("Titre retiré, jeton rendu.") : errorText(data.error), !!data.ok);
  } catch (_) {
    banner(MESSAGES.network(), false);
    btn.disabled = false;
  }
}

// The shared state does not say whose tracks are whose: ask again when the queue has moved.
// Spread over a second, so that all the phones do not ask at once.
let queueSeen = null, mineTimer = null;
function watchQueue(s) {
  const seen = [s.now_playing && s.now_playing.id, s.approvals, s.removals, ...(s.failed || []), ...s.queue.map((t) => t.id)].join();
  if (seen === queueSeen) return;
  const first = queueSeen === null;
  queueSeen = seen;
  if (first || (me && !me.guest)) return;
  clearTimeout(mineTimer);
  mineTimer = setTimeout(() => refreshMe().catch(() => {}), 200 + Math.random() * 1000);
}

// ---- install ----------------------------------------------------------
function dismissed() {
  return Number(localStorage.getItem(DISMISS_KEY) || 0) > Date.now();
}

function renderInstall() {
  const show = !isStandalone() && !dismissed() && (isIOS || isAndroid || installEvent);
  $("install").classList.toggle("hidden", !show);
  $("shortcut").classList.toggle("hidden", !(isIOS && config.ios_shortcut_url && (isStandalone() || dismissed() || !show)));
  if (config.ios_shortcut_url) $("shortcut-link").href = config.ios_shortcut_url;
  $("share-hint").textContent = isStandalone() && isAndroid && !isFirefoxAndroid
    ? tr("Tu peux aussi partager un titre depuis Spotify, Deezer ou YouTube → Pauliste.")
    : tr("Tu peux aussi coller un lien Spotify, Deezer ou YouTube dans le champ.");
}

function personalLink() {
  // Same guest in another browser of this phone. Only for an explicit tap (see putKeyInUrl).
  return location.origin + "/" + (me && me.k ? "?k=" + encodeURIComponent(me.k) : "");
}

async function copyLink() {
  try {
    await navigator.clipboard.writeText(personalLink());
    banner(tr("Lien copié. Il est personnel : garde-le pour toi."), true);
  } catch (_) {
    banner(tr("Copie impossible : ouvre le QR code de la soirée avec Chrome."), false);
  }
}

async function onInstall() {
  ["install-android-hint", "install-android-manual", "install-firefox", "install-ios", "install-inapp"].forEach((id) =>
    $(id).classList.add("hidden"));
  if (inAppBrowser) { $("install-inapp").classList.remove("hidden"); return; }
  if (installEvent) {
    installEvent.prompt();
    const choice = await installEvent.userChoice;
    installEvent = null;
    if (choice.outcome === "accepted") $("install-android-hint").classList.remove("hidden");
    return;
  }
  if (isIOS) {
    $("install-ios").classList.remove("hidden");
    putKeyInUrl();
    setTimeout(cleanUrl, 120000);
    return;
  }
  if (isFirefoxAndroid) {
    $("open-chrome").href = personalLink().replace(/^https?:/, "intent:") +
      `#Intent;scheme=${location.protocol.slice(0, -1)};package=com.android.chrome;end`;
    $("install-firefox").classList.remove("hidden");
    return;
  }
  $("install-android-manual").classList.remove("hidden");
  $("install-android-hint").classList.remove("hidden");
}

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  installEvent = e;
  renderInstall();
});
window.addEventListener("appinstalled", () => {
  $("install").classList.add("hidden");
  banner(tr("Pauliste est installée. Partage tes titres depuis Spotify, Deezer ou YouTube → Pauliste."), true);
});

// ---- now playing ------------------------------------------------------
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ---- now playing: the cover dissolves once loaded, the words come in softly, a progress bar
let nowState = null, shownId, coverLayer = 0, coverSeq = 0, clockOffset = 0;
function cssUrl(u) { return `url('${String(u).replace(/['\\\n]/g, encodeURIComponent)}')`; }
function mmss(s) { s = Math.max(0, Math.floor(s)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }

function showCover(url) {
  const box = document.querySelector("#now .cover"), [a, b] = box.querySelectorAll("i");
  coverLayer ^= 1;
  const next = coverLayer ? b : a, prev = coverLayer ? a : b;
  next.style.backgroundImage = url ? cssUrl(url) : "none";
  next.classList.toggle("on", !!url);
  prev.classList.remove("on");
  box.classList.toggle("has-image", !!url);
}

function renderNow(s) {
  nowState = s;
  if (s.server_time) clockOffset = s.server_time - Date.now() / 1000;
  const t = s.now_playing, now = $("now");
  now.classList.toggle("idle", !t);
  const id = t ? t.id : null;
  if (id !== shownId) {
    shownId = id;
    if (t) {
      now.querySelector(".title").textContent = t.title;
      now.querySelector(".artist").textContent = t.artist;
      now.querySelector(".who").textContent = t.guest_name ? tr("Ajouté par {name}", { name: t.guest_name }) : tr("Playlist de la soirée");
      now.querySelectorAll(".meta > div").forEach((el) => { el.classList.remove("swap-in"); void el.offsetWidth; el.classList.add("swap-in"); });
    }
    const seq = ++coverSeq, url = t && t.image;
    if (!url) showCover(null);
    else { const pic = new Image(); pic.onload = () => seq === coverSeq && showCover(url); pic.onerror = () => seq === coverSeq && showCover(null); pic.src = url; }
  }
  renderLike();
  renderProgress();
}

function renderLike() {
  const t = nowState && nowState.now_playing, btn = $("like");
  btn.classList.toggle("hidden", !t || !!(me && me.guest && me.guest.banned));
  btn.setAttribute("aria-pressed", String(!!t && likes.has(t.id)));
}

async function toggleLike() {
  const t = nowState && nowState.now_playing;
  if (!t) return;
  const liked = !likes.has(t.id);
  const mark = (on) => { if (on) likes.add(t.id); else likes.delete(t.id); renderLike(); };
  likeSeq++;
  mark(liked);
  try {
    const { status, data } = await api("/api/like", { id: t.id, liked });
    if (status !== 200) { mark(!liked); banner(errorText(data.error), false); }
  } catch (_) {
    mark(!liked);
    banner(MESSAGES.network(), false);
  }
}

function renderProgress() {
  const s = nowState, t = s && s.now_playing, dur = t && t.duration_ms ? t.duration_ms / 1000 : 0;
  const show = !!(t && dur && s.now_playing_since != null);
  $("progress").classList.toggle("hidden", !show);
  if (!show) return;
  const end = s.paused_at != null ? s.paused_at : Date.now() / 1000 + clockOffset;
  const pos = Math.min(dur, Math.max(0, end - s.now_playing_since));
  document.querySelector("#progress .fill").style.transform = `scaleX(${(pos / dur).toFixed(4)})`;
  $("p-pos").textContent = mmss(pos);
  $("p-dur").textContent = mmss(dur);
}
setInterval(renderProgress, 1000);

function renderState(s) {
  renderNow(s);
  watchQueue(s);
  $("queue").innerHTML = s.queue.map((t) =>
    `<li class="numbered"><span class="item"><span class="t">${esc(t.title)}</span><span class="a">${esc(t.artist)}</span></span>
     <span class="by">${esc(t.guest_name || "")}</span></li>`).join("");
  $("queue-empty").classList.toggle("hidden", s.queue.length > 0);
}

function listen() {
  const es = new EventSource("/api/events");
  es.onmessage = (e) => renderState(JSON.parse(e.data));
  // EventSource reconnects by itself
}

// ---- actions ----------------------------------------------------------
async function join(e) {
  e.preventDefault();
  const btn = e.submitter;
  btn?.setAttribute("aria-busy", "true");
  const { status, data } = await api("/api/join", { name: $("name").value }).catch(() => ({ status: 0, data: { error: "network" } }));
  btn?.removeAttribute("aria-busy");
  if (status !== 200) { banner(errorText(data.error), false); return; }
  showMe(data);
  refreshManifest();
  const r = data.add_result;
  if (r) banner(r.ok ? addedText(r) : errorText(r.error, r.seconds_to_next), r.ok);
}

// ---- add: search results or a pasted link ------------------------------
function addedText(r) { return r.approval ? TO_APPROVE : ADDED; }

let adding = false;
async function sendAdd(body, btn) {
  if (adding) return;
  adding = true;
  if (btn) btn.disabled = true;
  searchStatus(tr("Ajout en cours…")); // finding it on YouTube takes seconds
  try {
    const seq = likeSeq, { data } = await api("/api/add", body);
    searchStatus("");
    if (data.me && data.me.guest) { if (seq !== likeSeq) delete data.me.liked; showMe(data.me); }
    banner(data.ok ? addedText(data) : errorText(data.error, data.seconds_to_next), !!data.ok);
    if (data.ok) clearSearch();
    else if (btn) btn.disabled = false;
  } catch (_) {
    searchStatus("");
    banner(MESSAGES.network(), false);
    if (btn) btn.disabled = false;
  } finally {
    adding = false;
  }
}

function clearSearch() {
  $("link").value = "";
  $("results").innerHTML = "";
  searchStatus("");
  $("link").blur();
}

function searchStatus(text) {
  $("search-status").textContent = text;
  $("search-status").classList.toggle("hidden", !text);
}

let searchTimer = null;
let searchCtl = null;
let searchSource = ""; // "" = every source, as before

function onSearchInput() {
  clearTimeout(searchTimer);
  if (searchCtl) searchCtl.abort();
  const q = $("link").value.trim();
  if (LINK_RE.test(q)) { // a pasted link: one row to add it as is
    searchStatus("");
    $("results").innerHTML = `<li><div class="cover sm"></div>
      <div class="item"><span class="t">${tr("Ajouter ce lien")}</span><span class="a">${esc(q)}</span></div>
      <button class="plus" type="button" data-link="1" aria-label="${tr("Ajouter, 1 jeton")}">${ICON("plus")}</button></li>`;
    return;
  }
  if (q.length < 2) { $("results").innerHTML = ""; searchStatus(""); return; }
  searchStatus(tr("Recherche"));
  searchTimer = setTimeout(() => search(q), 350);
}

async function search(q) {
  if (searchCtl) searchCtl.abort();
  const ctl = searchCtl = new AbortController();
  searchStatus(tr("Recherche"));
  try {
    const src = searchSource ? "&source=" + searchSource : "";
    const r = await fetch("/api/search?q=" + encodeURIComponent(q) + src, { credentials: "same-origin", signal: ctl.signal });
    const data = await r.json().catch(() => ({}));
    if (ctl.signal.aborted || q !== $("link").value.trim()) return; // typed on, or another source, meanwhile
    if (!r.ok) { $("results").innerHTML = ""; searchStatus(errorText(data.error)); return; }
    searchStatus(data.length ? "" : tr("Aucun résultat. Essaie avec l'artiste et le titre."));
    $("results").innerHTML = data.map((t) => `<li>
      <div class="cover sm" style="${t.image ? `background-image:url('${esc(t.image)}')` : ""}"></div>
      <div class="item"><span class="t">${esc(t.title)}</span><span class="a">${esc(t.artist)}</span>
        <span class="src">${esc(SOURCES[t.source] || t.source)}${t.duration_ms ? " · " + duration(t.duration_ms) : ""}${t.long ? " · " + tr("l'hôte devra accepter") : ""}</span></div>
      ${t.queued ? `<button class="plus" type="button" disabled aria-label="${tr("Déjà dans la file")}">${ICON("check")}</button>`
                 : `<button class="plus" type="button" data-uri="${esc(t.uri)}" aria-label="${esc(tr("Ajouter {title}, 1 jeton", { title: t.title }))}">${ICON("plus")}</button>`}
    </li>`).join("");
  } catch (e) {
    if (e.name !== "AbortError") searchStatus(MESSAGES.network());
  }
}

function duration(ms) {
  const s = Math.round(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function onResultClick(e) {
  const btn = e.target.closest("button.plus");
  if (!btn || btn.disabled) return;
  if (btn.dataset.uri) sendAdd({ uri: btn.dataset.uri }, btn);
  else if (btn.dataset.link) sendAdd({ text: $("link").value }, btn);
}

function add(e) {
  e.preventDefault();
  const q = $("link").value.trim();
  if (LINK_RE.test(q)) { sendAdd({ text: q }); return; }
  clearTimeout(searchTimer);
  if (q.length >= 2) search(q);
  $("link").blur(); // close the keyboard to show results
}

async function paste() {
  try {
    $("link").value = await navigator.clipboard.readText();
    onSearchInput();
  } catch (_) { /* permission refused */ }
}

function handleQuery() {
  const q = new URLSearchParams(location.search);
  if (q.has("added")) banner(q.get("added") === "approval" ? TO_APPROVE : ADDED, true);
  if (q.has("error")) banner(errorText(q.get("error"), me && me.seconds_to_next), false);
  if (q.has("join")) {
    $("join-pending").classList.remove("hidden");
    setTimeout(() => $("name").focus(), 100);
  }
}

async function start() {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  $("like").addEventListener("click", toggleLike);
  $("join-form").addEventListener("submit", join);
  $("add-form").addEventListener("submit", add);
  $("link").addEventListener("input", onSearchInput);
  $("sources").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-source]");
    if (!btn) return;
    searchSource = btn.dataset.source;
    $("sources").querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
    onSearchInput(); // same text, new source
  });
  $("results").addEventListener("click", onResultClick);
  $("mine").addEventListener("click", onMineClick);
  $("install-btn").addEventListener("click", onInstall);
  $("install-later").addEventListener("click", () => {
    cleanUrl();
    localStorage.setItem(DISMISS_KEY, String(Date.now() + 3600 * 1000));
    renderInstall();
  });
  $("copy-link").addEventListener("click", copyLink);
  $("copy-link-firefox").addEventListener("click", copyLink);
  if (navigator.clipboard && navigator.clipboard.readText) {
    $("paste").classList.remove("hidden");
    $("paste").addEventListener("click", paste);
  }
  listen();
  const told = api("/api/config").catch(() => ({}));
  me = (await api("/api/me")).data;
  renderMe();
  handleQuery();
  cleanUrl();
  config = (await told).data || {};
  renderInstall();
  setInterval(tickNext, 15000);
  setInterval(refreshMe, 60000);
}

start();
