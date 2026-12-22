"use strict";

const $ = (id) => document.getElementById(id);
let state = null;
const SRC = { spotify: "Spotify", youtube: "YouTube", subidy: "Subsonic", subsonic: "Subsonic" };
let volumeTimer = null;
let fadeTimer = null;
// The track the laptop plays now: it plays a few seconds after the server.
let heard;
let heardTimer = null;
let heardNext;

const ICON = (name) => `<svg class="ico"><use href="#i-${name}"/></svg>`;

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function banner(text, ok) {
  const b = $("banner");
  b.textContent = text;
  b.className = "banner " + (ok ? "ok" : "err");
  clearTimeout(banner.t);
  banner.t = setTimeout(() => b.classList.add("hidden"), 5000);
}

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const r = await fetch(path, { credentials: "same-origin", ...opts });
  let data = {};
  try { data = await r.json(); } catch (_) { /* empty */ }
  if (r.status === 401) showLogin();
  return { status: r.status, data };
}

function showLogin() {
  $("login").classList.remove("hidden");
  $("panel").classList.add("hidden");
}

// Two decks: is the next track loaded, so that "Passer" fades into it?
function renderNextReady(s) {
  const el = $("next-ready"), n = s.next_ready;
  el.classList.toggle("hidden", !s.decks || !s.now_playing);
  if (!s.decks || !s.now_playing) return;
  let state, text;
  if (!n) { state = "none"; text = "Aucun titre suivant pour l'instant : Passer coupera"; }
  else if (n.fading) { state = "wait"; text = "Fondu en cours"; }
  else if (n.ready) { state = "ok"; text = `Suivant prêt : ${n.title}, Passer fera un fondu`; }
  else { state = "wait"; text = `Suivant en chargement : ${n.title}, Passer couperait`; }
  el.dataset.state = state;
  el.textContent = text;
}

// The latest alerts only; "Voir plus" shows ten more at a time.
const ALERTS_SHOWN = 5;
let alertsShown = ALERTS_SHOWN, lastAlerts = [];
function renderAlerts(alerts) {
  lastAlerts = alerts;
  const all = alerts.slice().reverse(), rest = all.length - alertsShown;
  $("alerts").innerHTML = all.slice(0, alertsShown).map((a) => `<li>${esc(a)}</li>`).join("");
  $("alerts-empty").classList.toggle("hidden", all.length > 0);
  const more = $("alerts-more");
  more.classList.toggle("hidden", rest <= 0 && alertsShown <= ALERTS_SHOWN);
  more.textContent = rest > 0 ? `Voir plus (${rest})` : "Voir moins";
}
$("alerts-more").addEventListener("click", () => {
  alertsShown = alertsShown < lastAlerts.length ? alertsShown + 10 : ALERTS_SHOWN;
  renderAlerts(lastAlerts);
});

function mmss(s) {
  s = Math.max(0, Math.floor(s));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

// Where the heard track is, in seconds: the server's clock, minus what the laptop still holds.
let clockOffset = 0, seeking = false;
function heardElapsed() {
  const s = state, t = s && s.now_playing;
  if (!t || !heard || heard.id !== t.id || s.now_playing_since == null) return null;
  if (s.paused_at != null) return s.paused_at - s.now_playing_since;
  const delay = s.player && s.player.connected ? s.player.delay_s : 0;
  return Date.now() / 1000 + clockOffset - s.now_playing_since - delay;
}

function renderProgress() {
  const t = heard, pos = heardElapsed(), dur = t && t.duration_ms ? t.duration_ms / 1000 : 0;
  $("seek-row").classList.toggle("hidden", pos == null || !dur);
  if (pos == null || !dur) return;
  const p = Math.min(pos, dur);
  if (!seeking) $("seek").value = Math.round((1000 * p) / dur);
  $("t-pos").textContent = mmss(seeking ? (Number($("seek").value) / 1000) * dur : p);
  $("t-dur").textContent = mmss(dur);
}

function renderPause() {
  const paused = state && state.paused_at != null;
  $("pause").querySelector("use").setAttribute("href", paused ? "#i-play" : "#i-pause");
  $("pause").querySelector("span").textContent = paused ? "Reprendre" : "Pause";
  $("pause").disabled = !(state && state.now_playing);
}

function minutes(s) { return s == null ? "max" : `${Math.max(1, Math.ceil(s / 60))} min`; }

function renderNow() {
  const t = heard;
  $("now").innerHTML = t
    ? `<div class="cover" style="${t.image ? `background-image:url('${esc(t.image)}')` : ""}"></div>
       <div class="meta"><div class="title">${esc(t.title)}</div><div class="artist">${esc(t.artist)}</div>
       <div class="who">${t.guest_name ? "Ajouté par " + esc(t.guest_name) : "Playlist de secours"} · ${esc(SRC[t.source] || t.source)}</div></div>`
    : `<div class="cover"></div><div class="empty">Rien ne joue</div>`;
}

function render(s) {
  state = s;
  if (s.server_time) clockOffset = s.server_time - Date.now() / 1000;
  $("login").classList.add("hidden");
  $("panel").classList.remove("hidden");
  $("mopidy").className = "dot" + (s.mopidy_ok ? "" : " off");
  $("mopidy").title = s.mopidy_ok ? "Mopidy OK" : "Mopidy injoignable";
  $("mopidy-label").textContent = s.mopidy_ok ? "Lecteur" : "Lecteur injoignable";

  const t = s.now_playing;
  if (heard === undefined) heard = t;
  if ((t && t.id) !== (heard && heard.id) && (t && t.id) !== (heardNext && heardNext.id)) {
    heardNext = t;
    clearTimeout(heardTimer);
    const delay = s.player && s.player.connected ? s.player.delay_s : 0;
    heardTimer = setTimeout(() => { heard = heardNext; heardNext = undefined; renderNow(); }, delay * 1000);
  } else if ((t && t.id) === (heard && heard.id)) {
    heard = t; // the same track again (a skip refused): nothing to wait for
    clearTimeout(heardTimer);
    heardNext = undefined;
  }
  renderNow();
  renderProgress();
  renderPause();

  const p = s.player; // null: Mopidy plays on its own sound card
  $("laptop-off").classList.toggle("hidden", !p || p.connected);
  $("laptop-on").classList.toggle("hidden", !p || !p.connected);
  if (p && p.connected) {
    const buffer = p.buffer_s.toLocaleString("fr", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    $("laptop-on").innerHTML = `${ICON("speaker")}<span>Laptop connecté · tampon ${buffer} s · ${p.underruns} coupure${p.underruns > 1 ? "s" : ""}</span>`;
  }

  if (s.volume != null && document.activeElement !== $("volume")) {
    $("volume").value = s.volume;
    $("vol-val").textContent = s.volume;
  }
  $("fade-row").classList.toggle("hidden", !s.decks);
  if (document.activeElement !== $("fade")) {
    $("fade").value = s.settings.fade_s;
    $("fade-val").textContent = s.settings.fade_s;
  }

  $("queue").innerHTML = s.queue.map((q) => `<tr>
      <td><span class="item"><span class="t">${esc(q.title)}</span><span class="a">${esc(q.artist)} · ${esc(q.guest_name || "")}</span></span></td>
      <td class="end"><button class="secondary icon" data-remove="${esc(q.id)}" title="Retirer et rembourser" aria-label="Retirer ${esc(q.title)} et rembourser">${ICON("x")}</button></td>
    </tr>`).join("");
  $("queue-empty").classList.toggle("hidden", s.queue.length > 0);

  $("guests").innerHTML = s.guests.map((g) => `<tr>
      <td><span class="item"><span class="t">${esc(g.name)}${g.banned ? `<span class="tag">Bloqué</span>` : ""}</span>
        <span class="a">Prochain jeton : ${minutes(g.seconds_to_next)}</span></span></td>
      <td><span class="balance"><span class="token sm"></span>${g.balance}</span></td>
      <td class="end">
        <span class="seg"><button data-grant="${esc(g.id)}" data-n="-1" aria-label="Retirer un jeton à ${esc(g.name)}">−1</button><button data-grant="${esc(g.id)}" data-n="1" aria-label="Donner un jeton à ${esc(g.name)}">+1</button></span>
        <button class="link" data-ban="${esc(g.id)}" data-banned="${!g.banned}">${g.banned ? "Débloquer" : "Bloquer"}</button>
      </td></tr>`).join("") || `<tr><td class="muted small">Personne pour l'instant</td></tr>`;

  if (!$("settings").contains(document.activeElement)) {
    $("s-initial").value = s.settings.initial;
    $("s-refill").value = s.settings.refill_minutes;
    $("s-cap").value = s.settings.cap;
  }

  const fb = s.fallback || [];
  $("fallback").innerHTML = fb.map((f) => `<tr>
      <td class="cov"><div class="cover sm" style="${f.image ? `background-image:url('${esc(f.image)}')` : ""}"></div></td>
      <td><span class="item"><span class="t">${esc(f.name)}</span><span class="a">${esc(SRC[f.uri.split(":")[0]] || f.uri.split(":")[0])} · ${f.count} titres</span></span></td>
      <td class="end"><button class="secondary icon" data-fallback-remove="${esc(f.uri)}" title="Retirer" aria-label="Retirer ${esc(f.name)}">${ICON("x")}</button></td>
    </tr>`).join("");
  $("fallback-empty").classList.toggle("hidden", fb.length > 0);

  renderAlerts(s.alerts);
  renderNextReady(s);
  if (s.history !== historyVersion) { historyVersion = s.history; loadHistory(); }
  // Sources in trouble (gonic down, YouTube cookies expired): shown while it lasts.
  $("health").innerHTML = (s.health || []).map((w) =>
    `<p class="banner err inline"><span>${esc(w.text)}<span class="since">depuis ${esc(new Date(w.since * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }))}</span></span></p>`).join("");

  const sel = $("theme");
  if (sel.options.length !== s.themes.length) {
    sel.innerHTML = s.themes.map((t) => `<option value="${esc(t.id)}">${esc(t.name)}</option>`).join("");
  }
  if (document.activeElement !== sel) sel.value = s.theme;

  $("party-url").textContent = s.party_url;
  $("party-url").href = s.party_url;
  const screen = new URL(s.party_url);
  screen.pathname = "/screen";
  $("screen-url").textContent = screen.href;
  $("closed").textContent = s.closed ? "Rouvrir" : "Fermer la soirée";
  $("closed").classList.toggle("danger", !s.closed);
  $("closed-state").textContent = s.closed ? "fermé : plus personne n'ajoute" : "ouvert";
}

async function refresh() {
  const { status, data } = await api("/api/host/state");
  if (status === 200) render(data);
}

async function act(path, body, okText) {
  const { status, data } = await api(path, body || {});
  if (status === 200) { if (okText) banner(okText, true); }
  else if (status !== 401) banner(data.error || "Erreur", false);
  refresh();
}

$("theme").addEventListener("change", (e) => act("/api/host/theme", { theme: e.target.value }, "Thème de l'écran changé"));

document.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.remove) act("/api/host/remove", { item_id: b.dataset.remove }, "Retiré (jeton rendu)");
  if (b.dataset.grant) act("/api/host/grant", { guest_id: b.dataset.grant, n: Number(b.dataset.n) });
  if (b.dataset.fallbackRemove) act("/api/host/fallback/remove", { uri: b.dataset.fallbackRemove }, "Playlist retirée");
  if (b.dataset.ban) act("/api/host/ban", { guest_id: b.dataset.ban, banned: b.dataset.banned === "true" });
});

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const { status } = await api("/api/host/login", { pin: $("pin").value });
  if (status === 200) { $("pin").value = ""; refresh(); listen(); loadPlaylists(); }
  else banner(status === 429 ? "Trop d'essais, attends une minute." : "Mauvais code.", false);
});
$("copy-screen").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("screen-url").textContent);
    banner("Adresse copiée", true);
  } catch (_) {
    getSelection().selectAllChildren($("screen-url")); // no clipboard access: select it for a manual copy
    banner("Copie impossible : l'adresse est sélectionnée.", false);
  }
});
$("skip").addEventListener("click", async () => {
  const { status, data } = await api("/api/host/skip", heard ? { item_id: heard.id } : {});
  if (status === 200) banner(data.skipped === false ? "Ce titre se terminait déjà : rien n'a été passé." : "Titre passé", data.skipped !== false);
  else if (status !== 401) banner(data.error || "Erreur", false);
});
$("pause").addEventListener("click", async () => {
  const pausing = state.paused_at == null;
  const { status, data } = await api("/api/host/pause", { paused: pausing });
  if (status === 200 && !data.ok) banner(pausing ? "Rien à mettre en pause" : "Reprise impossible", false);
  else if (status !== 200 && status !== 401) banner(data.error || "Erreur", false);
});
$("seek").addEventListener("input", () => { seeking = true; renderProgress(); });
$("seek").addEventListener("change", async (e) => {
  const t = heard;
  seeking = false;
  if (!t || !t.duration_ms) return;
  const position_ms = Math.round((Number(e.target.value) / 1000) * t.duration_ms);
  const { status, data } = await api("/api/host/seek", { item_id: t.id, position_ms });
  if (status === 200 && !data.ok) banner("Impossible maintenant : un fondu est en cours ou le titre a changé.", false);
  refresh();
});
$("closed").addEventListener("click", () => {
  const closing = !state.closed;
  if (closing && !confirm("Fermer la soirée ? Les invités ne pourront plus rien ajouter.")) return;
  act("/api/host/closed", { closed: closing }, closing ? "Soirée fermée" : "Soirée rouverte");
});
$("volume").addEventListener("input", (e) => {
  $("vol-val").textContent = e.target.value;
  clearTimeout(volumeTimer);
  volumeTimer = setTimeout(() => api("/api/host/volume", { level: Number(e.target.value) }), 150);
});
$("fade").addEventListener("input", (e) => {
  $("fade-val").textContent = e.target.value;
  clearTimeout(fadeTimer);
  fadeTimer = setTimeout(() => act("/api/host/fade", { seconds: Number(e.target.value) }, "Fondu enregistré"), 150);
});
$("settings").addEventListener("submit", (e) => {
  e.preventDefault();
  act("/api/host/settings", {
    initial: Number($("s-initial").value),
    refill_minutes: Number($("s-refill").value),
    cap: Number($("s-cap").value),
  }, "Réglages enregistrés");
});

const FALLBACK_ERRORS = {
  bad_playlist: "Ce n'est pas un lien de playlist (Spotify, YouTube) ni une playlist connue.",
  empty_playlist: "Playlist vide ou introuvable.",
  unavailable: "Le lecteur ne répond pas, réessaie.",
};

async function addFallback(text) {
  if (!text) return;
  const { status, data } = await api("/api/host/fallback", { text });
  if (status === 200) banner(`« ${data.name} » ajoutée (${data.count} titres)`, true);
  else if (status !== 401) banner(FALLBACK_ERRORS[data.error] || "Erreur", false);
  refresh();
}

async function loadPlaylists() {
  const { status, data } = await api("/api/host/playlists");
  if (status !== 200) return;
  const sel = $("fallback-select");
  sel.innerHTML = `<option value="">${data.length ? "Mes playlists" : "Aucune playlist trouvée dans Mopidy"}</option>` +
    data.map((p) => `<option value="${esc(p.uri)}">${esc(p.name)} (${esc(p.uri.split(":")[0])})</option>`).join("");
}

$("fallback-pick").addEventListener("submit", (e) => {
  e.preventDefault();
  addFallback($("fallback-select").value);
});
$("fallback-paste").addEventListener("submit", async (e) => {
  e.preventDefault();
  await addFallback($("fallback-link").value.trim());
  $("fallback-link").value = "";
});

// ---- history: one evening at a time, exports --------------------------------
const TZ = -new Date().getTimezoneOffset(); // minutes ahead of UTC
const H_SHOWN = 5;
let hist = null, historyVersion, hShown = H_SHOWN;
const PLAYLIST_ERRORS = {
  signed_out: "Le compte YouTube est déconnecté : refais l'export des cookies. Les liens ci-dessous marchent sans compte.",
  refused: "YouTube a refusé de créer la playlist. Les liens ci-dessous marchent sans compte.",
  network: "YouTube ne répond pas. Les liens ci-dessous marchent sans compte.",
};

let histLoads = 0;
async function loadHistory(evening) {
  const n = ++histLoads;
  if (evening != null && hist) hist = { ...hist, picked: true, evening }; // a refresh meanwhile keeps this choice
  const id = evening ?? (hist && hist.picked ? hist.evening : null);
  const { status, data } = await api("/api/host/history" + (id == null ? "" : "?evening=" + id));
  if (status !== 200 || n !== histLoads) return;
  if (!hist || hist.shown !== data.evening) { hShown = H_SHOWN; clearLinks(); }
  hist = { ...data, picked: id != null, shown: data.evening };
  renderHistory();
}

function clearLinks() { $("h-links").innerHTML = ""; $("h-note").classList.add("hidden"); }

function renderHistory() {
  const h = hist, any = h.evenings.length > 0;
  $("history").classList.toggle("hidden", !any);
  $("history-empty").classList.toggle("hidden", any);
  if (!any) return;
  if (document.activeElement !== $("evenings")) {
    $("evenings").innerHTML = h.evenings.map((e) => `<option value="${e.id}">${esc(new Date(e.started_at * 1000).toLocaleDateString("fr-FR",
      { weekday: "long", day: "numeric", month: "long", year: "numeric" }))} (${e.count} titre${e.count > 1 ? "s" : ""})</option>`).join("");
    $("evenings").value = h.evening;
  }
  $("h-csv").href = `/api/host/export/${h.evening}.csv?tz=${TZ}`;
  $("h-txt").href = `/api/host/export/${h.evening}.txt?tz=${TZ}`;
  $("h-playlist").textContent = h.account ? "Créer la playlist sur mon compte YouTube" : "Préparer la playlist YouTube";
  $("h-tracks").innerHTML = h.tracks.slice(0, hShown).map((t) => `<tr>
      <td><span class="item"><span class="t">${esc(t.title)}</span><span class="a">${esc(t.artist)} · ${esc(t.guest_name || t.playlist || "Playlist de secours")}</span></span></td>
      <td class="end small muted num">${t.likes ? `${t.likes} like${t.likes > 1 ? "s" : ""} · ` : ""}${esc(new Date(t.played_at * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }))}</td>
    </tr>`).join("");
  const rest = h.tracks.length - hShown;
  $("h-more").classList.toggle("hidden", rest <= 0 && hShown <= H_SHOWN);
  $("h-more").textContent = rest > 0 ? `Voir plus (${rest})` : "Voir moins";
}
$("evenings").addEventListener("change", (e) => { const id = Number(e.target.value); e.target.blur(); loadHistory(id); });
$("h-more").addEventListener("click", () => { hShown = hShown < hist.tracks.length ? hShown + 20 : H_SHOWN; renderHistory(); });
$("h-playlist").addEventListener("click", async () => {
  const btn = $("h-playlist"), evening = hist.evening;
  btn.disabled = true;
  btn.textContent = "Recherche des titres sur YouTube…";
  // Everything must be found before a playlist is saved: ask for the links first.
  let r = await api("/api/host/playlist", { evening, tz: TZ }).catch(() => ({ status: 0, data: {} }));
  if (r.status === 200 && hist.account && !r.data.pending && r.data.links.length)
    r = await api("/api/host/playlist", { evening, tz: TZ, save: true }).catch(() => ({ status: 0, data: {} }));
  btn.disabled = false;
  renderHistory();
  if (evening !== hist.evening) return;
  const d = r.data;
  if (!d.links) { banner("Impossible pour l'instant, réessaie.", false); return; }
  if (d.error) banner(PLAYLIST_ERRORS[d.error] || "Erreur", false);
  const all = d.saved ? [{ url: d.saved, text: "Ouvrir la playlist de mon compte" }]
    : d.links.map((l, i) => ({ url: l.url, text: `Ouvrir dans YouTube${d.links.length > 1 ? `, partie ${i + 1}` : ""} (${l.count})` }));
  $("h-links").innerHTML = all.map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener"><button type="button" class="big">${esc(l.text)}</button></a>`).join("");
  const notes = [];
  if (d.saved) notes.push("Non répertoriée : seules les personnes qui ont le lien la voient. Les invités la trouvent dans leur historique.");
  if (d.pending) notes.push(`${d.pending} titre${d.pending > 1 ? "s" : ""} encore à chercher : touche de nouveau le bouton.`);
  if (d.missing.length) notes.push("Introuvable sur YouTube : " + d.missing.map((m) => `${m.artist} – ${m.title}`).join(", ") + ".");
  $("h-note").textContent = notes.join(" ");
  $("h-note").classList.toggle("hidden", !notes.length);
});

let es = null;
function listen() {
  if (es) return;
  es = new EventSource("/api/events");
  es.onmessage = () => refresh();
}

refresh().then(() => { if (state) { listen(); loadPlaylists(); } });
setInterval(refresh, 4000); // also shows when the next track is ready
setInterval(renderProgress, 500);
