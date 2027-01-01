import { Sync, lastOnly } from "./host-sync.mjs";

const $ = (id) => document.getElementById(id);
let state = null; // what is shown: the server's state with the taps not answered yet (see host-sync.mjs)
const sync = new Sync(render);
const SRC = { spotify: "Spotify", youtube: "YouTube", subidy: "Subsonic", navidrome: "Navidrome", subsonic: "Subsonic", bandcamp: "Bandcamp", gerbeur: "Gerbeur", m3u: "M3U" };
const sourceOf = (uri) => SRC[uri.split(":")[0]] || uri.split(":")[0];
// The track the laptop plays now: it plays a few seconds after the server.
let heard;
let heardTimer = null;
let heardNext;
let es = null; // the stream of states

const ICON = (name) => `<svg class="ico"><use href="#i-${name}"/></svg>`;

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/** Only when it has changed: a button redrawn under the finger loses the tap. */
function html(el, markup) {
  if (el.markup === markup) return;
  el.markup = markup;
  el.innerHTML = markup;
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
  let r, data = {};
  try { r = await fetch(path, { credentials: "same-origin", ...opts }); }
  catch (_) { return { status: 0, data: { error: tr("Connexion perdue, réessaie.") } }; }
  try { data = await r.json(); } catch (_) { /* empty */ }
  if (r.status === 401) showLogin();
  if (r.status === 503 && data.error === "asleep") location.reload(); // the standby page
  return { status: r.status, data };
}

function showLogin() {
  $("login").classList.remove("hidden");
  $("panel").classList.add("hidden");
  if (es) { es.close(); es = null; }
}

// Two decks: is the next track loaded, so that "Passer" fades into it?
function renderNextReady(s) {
  const el = $("next-ready"), n = s.next_ready;
  el.classList.toggle("hidden", !s.decks || !s.now_playing);
  if (!s.decks || !s.now_playing) return;
  let state, text;
  if (s.skipping) { state = "wait"; text = n && !n.ready && !s.loading ? tr("Passage à {title} dès que le titre est chargé", { title: n.title }) : tr("Passage au titre suivant…"); }
  else if (s.loading) { state = "wait"; text = tr("Chargement de {title}…", { title: s.now_playing.title }); }
  else if (!n) { state = "none"; text = tr("Aucun titre suivant pour l'instant : Passer coupera"); }
  else if (n.fading) { state = "wait"; text = tr("Fondu en cours"); }
  else if (n.ready) { state = "ok"; text = tr("Suivant prêt : {title}, Passer fera un fondu", { title: n.title }); }
  else { state = "wait"; text = tr("Suivant en chargement : {title}, Passer couperait", { title: n.title }); }
  el.dataset.state = state;
  el.textContent = text;
}

// The latest alerts only; "Voir plus" shows ten more at a time.
const ALERTS_SHOWN = 5;
let alertsShown = ALERTS_SHOWN, lastAlerts = [];
function renderAlerts(alerts) {
  lastAlerts = alerts;
  const all = alerts.slice().reverse(), rest = all.length - alertsShown;
  html($("alerts"), all.slice(0, alertsShown).map((a) => `<li>${esc(a)}</li>`).join(""));
  $("alerts-empty").classList.toggle("hidden", all.length > 0);
  const more = $("alerts-more");
  more.classList.toggle("hidden", rest <= 0 && alertsShown <= ALERTS_SHOWN);
  more.textContent = rest > 0 ? tr("Voir plus ({n})", { n: rest }) : tr("Voir moins");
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
const serverNow = () => Date.now() / 1000 + clockOffset;
function heardElapsed() {
  const s = state, t = s && s.now_playing;
  if (!t || !heard || heard.id !== t.id || s.now_playing_since == null) return null;
  if (s.paused_at != null) return s.paused_at - s.now_playing_since;
  const delay = s.player && s.player.connected ? s.player.delay_s : 0;
  return serverNow() - s.now_playing_since - delay;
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
  $("pause").querySelector("span").textContent = paused ? tr("Reprendre") : tr("Pause");
  $("pause").disabled = !(state && (state.now_playing || paused)); // back from standby with nothing playing
}

function minutes(s) { return `${Math.max(1, Math.ceil(s / 60))} min`; }

function renderNow() {
  const t = heard;
  html($("now"), t
    ? `<div class="cover" style="${t.image ? `background-image:url('${esc(t.image)}')` : ""}"></div>
       <div class="meta"><div class="title">${esc(t.title)}</div><div class="artist">${esc(t.artist)}</div>
       <div class="who">${t.guest_name ? esc(tr("Ajouté par {name}", { name: t.guest_name })) : tr("Playlist de secours")} · ${esc(SRC[t.source] || t.source)}</div></div>`
    : `<div class="cover"></div><div class="empty">${tr("Rien ne joue")}</div>`);
}

function render(s) {
  state = s;
  $("login").classList.add("hidden");
  $("panel").classList.remove("hidden");
  $("mopidy").className = "dot" + (s.mopidy_ok ? "" : " off");
  $("mopidy").title = s.mopidy_ok ? "Mopidy OK" : tr("Mopidy injoignable");
  $("mopidy-label").textContent = s.mopidy_ok ? tr("Lecteur") : tr("Lecteur injoignable");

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
  $("laptop-off").textContent = s.radio && s.radio.listeners
    ? tr("Laptop déconnecté : la musique continue pour la radio.")
    : tr("Aucun lecteur connecté : la musique est en pause. Ouvre l'écran sur le laptop et lance le son.");
  $("laptop-on").classList.toggle("hidden", !p || !p.connected);
  if (p && p.connected) {
    const buffer = p.buffer_s.toLocaleString(LOCALE, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    $("laptop-on").innerHTML = `${ICON("speaker")}<span>${trn(p.underruns, "Laptop connecté · tampon {buffer} s · {n} coupure", "Laptop connecté · tampon {buffer} s · {n} coupures", { buffer })}</span>`;
  }

  if (s.volume != null) {
    $("volume").value = s.volume;
    $("vol-val").textContent = s.volume;
  }
  $("fade-row").classList.toggle("hidden", !s.decks);
  $("fade").value = s.settings.fade_s;
  $("fade-val").textContent = s.settings.fade_s;

  $("tight-row").classList.toggle("hidden", !s.decks);
  $("tight").textContent = s.settings.tight ? tr("Désactiver") : tr("Activer");
  $("normalize-row").classList.toggle("hidden", !s.decks);
  $("normalize").textContent = s.settings.normalize ? tr("Désactiver") : tr("Activer");
  if (document.activeElement !== $("max-minutes")) $("max-minutes").value = s.settings.max_minutes;

  const waiting = s.approvals || [];
  $("approvals-section").classList.toggle("hidden", !waiting.length);
  html($("approvals"), waiting.map((q) => `<tr>
      <td><span class="item"><span class="t">${esc(q.title)}</span><span class="a">${mmss((q.duration_ms || 0) / 1000)} · ${esc(q.guest_name || "")}</span></span></td>
      <td class="end"><button class="secondary sm" data-approve="${esc(q.id)}" aria-label="${esc(tr("Accepter {title}", { title: q.title }))}">${tr("Accepter")}</button>
        <button class="link" data-refuse="${esc(q.id)}" aria-label="${esc(tr("Refuser {title} et rembourser", { title: q.title }))}">${tr("Refuser")}</button></td>
    </tr>`).join(""));

  html($("queue"), s.queue.map((q) => `<tr>
      <td><span class="item"><span class="t">${esc(q.title)}</span><span class="a">${esc(q.artist)} · ${esc(q.guest_name || "")}</span></span></td>
      <td class="end">${q.auto ? "" : `<button class="secondary icon" data-remove="${esc(q.id)}" title="${tr("Retirer et rembourser")}" aria-label="${esc(tr("Retirer {title} et rembourser", { title: q.title }))}">${ICON("x")}</button>`}</td>
    </tr>`).join(""));
  $("queue-empty").classList.toggle("hidden", s.queue.length > 0);

  html($("guests"), s.guests.map((g) => `<tr>
      <td><span class="item"><span class="t">${esc(g.name)}${g.banned ? `<span class="tag">${tr("Bloqué")}</span>` : ""}</span>
        <span class="a">${g.seconds_to_next == null ? tr("Au maximum") : tr("+1 dans {when}", { when: minutes(g.seconds_to_next) })}</span></span></td>
      <td><span class="balance"><span class="token sm"></span>${g.balance}</span></td>
      <td class="end">
        <span class="seg"><button data-grant="${esc(g.id)}" data-n="-1" aria-label="${esc(tr("Retirer un jeton à {name}", { name: g.name }))}">−1</button><button data-grant="${esc(g.id)}" data-n="1" aria-label="${esc(tr("Donner un jeton à {name}", { name: g.name }))}">+1</button></span>
        <button class="link" data-ban="${esc(g.id)}" data-banned="${!g.banned}">${g.banned ? tr("Débloquer") : tr("Bloquer")}</button>
        <button class="secondary icon" data-guest-remove="${esc(g.id)}" title="${tr("Supprimer")}" aria-label="${esc(tr("Supprimer {name}", { name: g.name }))}">${ICON("x")}</button>
      </td></tr>`).join("") || `<tr><td class="muted small">${tr("Personne pour l'instant")}</td></tr>`);

  $("guests-clear-row").classList.toggle("hidden", !s.guests.some((g) => !g.banned));

  if (!$("settings").contains(document.activeElement)) {
    $("s-initial").value = s.settings.initial;
    $("s-refill").value = s.settings.refill_minutes;
    $("s-cap").value = s.settings.cap;
  }

  const fb = s.fallback || [];
  html($("fallback"), fb.map((f) => `<tr>
      <td class="cov"><div class="cover sm" style="${f.image ? `background-image:url('${esc(f.image)}')` : ""}"></div></td>
      <td><span class="item"><span class="t">${esc(f.name)}</span><span class="a">${esc(sourceOf(f.uri))} · ${trn(f.count, "{n} titre", "{n} titres")}</span></span></td>
      <td class="end"><button class="secondary icon" data-fallback-remove="${esc(f.uri)}" title="${tr("Retirer")}" aria-label="${esc(tr("Retirer {title}", { title: f.name }))}">${ICON("x")}</button></td>
    </tr>`).join(""));
  $("fallback-empty").classList.toggle("hidden", fb.length > 0);

  renderAlerts(s.alerts);
  renderNextReady(s);
  if (skipped && !s.skipping) { // asked, answered later
    const done = (t && t.id) !== skipped.id;
    skipped = null;
    banner(done ? tr("Titre passé") : tr("Ce titre n'a pas pu être passé, réessaie."), done);
  }
  if (s.history !== historyVersion) { historyVersion = s.history; loadHistory(); }
  // Sources in trouble (gonic down, YouTube cookies expired): shown while it lasts.
  html($("health"), (s.health || []).map((w) =>
    `<p class="banner err inline"><span>${esc(w.text)}<span class="since">${esc(tr("depuis {time}", { time: new Date(w.since * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" }) }))}</span></span></p>`).join(""));

  const sel = $("theme");
  if (sel.options.length !== s.themes.length) {
    sel.innerHTML = s.themes.map((t) => `<option value="${esc(t.id)}">${esc(t.name)}</option>`).join("");
  }
  if (document.activeElement !== sel) sel.value = s.theme;

  $("visu").textContent = s.visualizer.on ? tr("Désactiver") : tr("Activer");
  const vs = $("visu-style");
  if (vs.options.length !== s.visual_styles.length) vs.innerHTML = s.visual_styles.map((v) => `<option value="${esc(v.id)}">${esc(v.name)}</option>`).join("");
  if (document.activeElement !== vs) vs.value = s.visualizer.style;
  vs.classList.toggle("hidden", !s.visualizer.on);

  const radio = s.radio; // null: Mopidy plays on its own sound card
  $("f-radio").classList.toggle("hidden", !radio);
  if (radio) {
    $("radio-state").textContent = radio.on ? trn(radio.listeners, "Allumée · {n} auditeur", "Allumée · {n} auditeurs") : tr("Éteinte");
    $("radio").textContent = radio.on ? tr("Éteindre") : tr("Allumer");
    $("radio-link").classList.toggle("hidden", !radio.on);
    $("radio-url").textContent = radio.url;
    $("radio-page").textContent = radio.page;
  }

  $("party-url").textContent = s.party_url;
  $("party-url").href = s.party_url;
  const screen = new URL(s.party_url);
  screen.pathname = "/screen";
  $("screen-url").textContent = screen.href;
  const { code, pin } = s.blocked || {};
  $("blocked").classList.toggle("hidden", !code && !pin);
  $("blocked-text").textContent = pin ? tr("Trop de PIN faux : la connexion hôte est bloquée pour l'instant.")
    : tr("Trop de codes faux : des invités ne peuvent pas entrer pour l'instant.");
  $("closed").textContent = s.closed ? tr("Rouvrir") : tr("Fermer la soirée");
  $("closed").classList.toggle("danger", !s.closed);
  $("closed-state").textContent = s.closed ? tr("fermé : plus personne n'ajoute") : tr("ouvert");
  renderPublish();
  renderFolds(s);
}

// The settings are folded: each line says what is inside, and stays open or closed on this device.
function renderFolds(s) {
  const st = s.settings, blocked = s.guests.filter((g) => g.banned).length, fb = (s.fallback || []).length;
  const sum = (id, text, warn) => { $(id + "-sum").textContent = text; $(id + "-sum").classList.toggle("warn", !!warn); };
  sum("f-guests", s.guests.length + (blocked ? ` · ${trn(blocked, "{n} bloqué", "{n} bloqués")}` : ""));
  sum("f-access", s.closed ? tr("Soirée fermée") : tr("Soirée ouverte"), s.closed);
  sum("f-rules", trn(st.initial, "{n} jeton", "{n} jetons") + (st.max_minutes ? ` · ${tr("{n} min max", { n: st.max_minutes })}` : ""));
  sum("f-fallback", fb ? trn(fb, "{n} playlist", "{n} playlists") : tr("Aucune"), !fb);
  $("f-sound").classList.toggle("hidden", !s.decks);
  sum("f-sound", st.fade_s ? tr("Fondu de {n} s", { n: st.fade_s }) : tr("Sans fondu"));
  sum("f-screen", s.visualizer.on ? tr("Visualizer") : (s.themes.find((t) => t.id === s.theme) || {}).name || "");
  sum("f-radio", s.radio ? $("radio-state").textContent : "");
  sum("f-alerts", s.alerts.length ? String(s.alerts.length) : tr("Rien à signaler"));
}
for (const d of document.querySelectorAll(".fold")) {
  const key = "host-" + d.id;
  try { d.open = localStorage.getItem(key) === "1"; } catch (_) { /* private browsing */ }
  d.addEventListener("toggle", () => { try { localStorage.setItem(key, d.open ? "1" : "0"); } catch (_) { /* same */ } });
}

async function refresh() {
  const { status, data } = await api("/api/host/state");
  if (status === 200) got(data);
}

let gotAt = -Infinity; // when the last state came
function got(s) {
  gotAt = performance.now();
  clockOffset = s.server_time - Date.now() / 1000;
  sync.take(s);
}

/** A command, its button marked while it works. The answer brings the page's new state. */
async function command(path, body, change, { btn, key = path + Object.keys(body) } = {}) {
  btn?.setAttribute("aria-busy", "true");
  try { return await sync.ask(key, change, () => api(path + "?state=1", body)); }
  finally { btn?.removeAttribute("aria-busy"); }
}
const working = (btn) => btn.getAttribute("aria-busy") === "true";

/** change(state): what it does to the page, shown at once and taken back if the server refuses. */
async function act(path, body, okText, change, opts) {
  const { status, data } = await command(path, body, change, opts);
  if (status === 200 && data.ok === false) banner(tr("Trop tard : c'était déjà fait, ou ce n'est plus là."), false);
  else if (status === 200) { if (okText) banner(okText, true); }
  else if (status !== 401) banner(data.error || tr("Erreur"), false);
}

// A finger on a button or a slider: nothing is redrawn until its tap is over.
document.addEventListener("pointerdown", (e) => { if (e.target.closest("button, input[type=range]")) sync.hold(); });
for (const end of ["pointerup", "pointercancel"]) addEventListener(end, () => setTimeout(() => sync.release(), 50));
for (const end of ["click", "blur"]) addEventListener(end, () => sync.release());
document.addEventListener("touchstart", () => {}, { passive: true }); // iPhone: shows buttons as pressed

$("visu").addEventListener("click", (e) => {
  const on = !state.visualizer.on;
  act("/api/host/visualizer", { on }, on ? tr("Visualizer affiché sur l'écran") : tr("L'écran revient à son thème"),
    (s) => { s.visualizer.on = on; }, { btn: e.currentTarget });
});
$("unblock").addEventListener("click", (e) => act("/api/host/unblock", {}, tr("Débloqué : les codes peuvent être retapés"), null, { btn: e.currentTarget }));
$("visu-style").addEventListener("change", (e) => {
  const style = e.target.value;
  act("/api/host/visualizer", { style }, tr("Style du visualizer changé"), (s) => { s.visualizer.style = style; });
  e.target.blur();
});
$("theme").addEventListener("change", (e) => {
  const theme = e.target.value;
  act("/api/host/theme", { theme }, tr("Thème de l'écran changé"), (s) => { s.theme = theme; });
  e.target.blur();
});

document.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const without = (list, id, field = "id") => (s) => { s[list] = s[list].filter((x) => x[field] !== id); };
  const guest = (id, change) => (s) => { const g = s.guests.find((x) => x.id === id); if (g) change(g); };
  const { remove, approve, refuse, grant, fallbackRemove, ban } = b.dataset;
  if (remove) act("/api/host/remove", { item_id: remove }, tr("Retiré (jeton rendu)"), without("queue", remove), { key: "remove " + remove });
  if (approve) act("/api/host/approve", { item_id: approve, ok: true }, tr("Titre accepté"), without("approvals", approve), { key: "approve " + approve });
  if (refuse) act("/api/host/approve", { item_id: refuse, ok: false }, tr("Titre refusé (jeton rendu)"), without("approvals", refuse), { key: "approve " + refuse });
  if (grant) {
    const n = Number(b.dataset.n), balance = Math.max(0, state.guests.find((g) => g.id === grant).balance + n);
    act("/api/host/grant", { guest_id: grant, n }, null, guest(grant, (g) => { g.balance = balance; }), { key: "grant " + grant });
  }
  if (fallbackRemove) act("/api/host/fallback/remove", { uri: fallbackRemove }, tr("Playlist retirée"), without("fallback", fallbackRemove, "uri"), { key: "fallback " + fallbackRemove });
  if (ban) {
    const banned = b.dataset.banned === "true";
    act("/api/host/ban", { guest_id: ban, banned }, null, guest(ban, (g) => { g.banned = banned; }), { key: "ban " + ban });
  }
  if (b.dataset.guestRemove) {
    const g = state.guests.find((x) => x.id === b.dataset.guestRemove);
    if (g && confirm(tr("Supprimer {name} ? Ses titres en attente seront retirés. Pour l'empêcher de revenir, bloque-le plutôt.", { name: g.name })))
      act("/api/host/guests/remove", { guest_id: g.id }, tr("{name} supprimé", { name: g.name }), without("guests", g.id), { key: "guest " + g.id });
  }
});

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  e.submitter?.setAttribute("aria-busy", "true");
  const { status, data } = await api("/api/host/login", { pin: $("pin").value });
  e.submitter?.removeAttribute("aria-busy");
  if (status === 0) banner(data.error, false);
  else if (status === 200) { $("pin").value = ""; refresh(); listen(); loadPlaylists(); }
  else banner(status === 429 ? tr("Trop d'essais, attends une minute.") : tr("Mauvais code."), false);
});
async function copyUrl(el) {
  try {
    await navigator.clipboard.writeText(el.textContent);
    banner(tr("Adresse copiée"), true);
  } catch (_) {
    getSelection().selectAllChildren(el); // no clipboard access: select it for a manual copy
    banner(tr("Copie impossible : l'adresse est sélectionnée."), false);
  }
}
$("copy-party").addEventListener("click", () => copyUrl($("party-url")));
$("copy-screen").addEventListener("click", () => copyUrl($("screen-url")));
$("copy-radio-page").addEventListener("click", () => copyUrl($("radio-page")));
$("copy-radio").addEventListener("click", () => copyUrl($("radio-url")));
$("radio").addEventListener("click", (e) => {
  const on = !state.radio.on;
  act("/api/host/radio", { on }, on ? tr("Radio allumée") : tr("Radio éteinte"), (s) => { s.radio.on = on; }, { btn: e.currentTarget });
});
let skipped = null; // the track whose skip was accepted but not done yet
$("skip").addEventListener("click", async () => {
  const btn = $("skip");
  if (working(btn)) return;
  btn.setAttribute("aria-busy", "true");
  const was = { id: state.now_playing && state.now_playing.id };
  const { status, data } = await sync.ask("skip", (s) => { s.skipping = true; }, async () => {
    const r = await api("/api/host/skip?state=1", heard ? { item_id: heard.id } : {});
    if (r.status === 200 && r.data.pending) skipped = was; // said once it is done
    return r;
  });
  btn.removeAttribute("aria-busy");
  if (status === 200 && data.skipped === false) banner(tr("Ce titre se terminait déjà : rien n'a été passé."), false);
  else if (status === 200 && !data.pending) banner(tr("Titre passé"), true);
  else if (status !== 200 && status !== 401) banner(data.error || tr("Erreur"), false);
});
$("pause").addEventListener("click", async () => {
  if (working($("pause"))) return;
  const pausing = state.paused_at == null, now = serverNow(), from = state.paused_at, since = state.now_playing_since;
  const { status, data } = await command("/api/host/pause", { paused: pausing }, (s) => {
    s.paused_at = pausing ? now : null;
    if (!pausing && since != null) s.now_playing_since = since + now - from;
  }, { btn: $("pause") });
  if (status === 200 && !data.ok) banner(pausing ? tr("Rien à mettre en pause") : tr("Reprise impossible"), false);
  else if (status !== 200 && status !== 401) banner(data.error || tr("Erreur"), false);
});
$("seek").addEventListener("input", () => { seeking = true; renderProgress(); });
$("seek").addEventListener("change", async (e) => {
  const t = heard;
  if (!t || !t.duration_ms) { seeking = false; return; }
  const position_ms = Math.round((Number(e.target.value) / 1000) * t.duration_ms);
  const since = (state.paused_at ?? serverNow()) - position_ms / 1000;
  const sent = command("/api/host/seek", { item_id: t.id, position_ms }, (s) => { if (s.now_playing && s.now_playing.id === t.id) s.now_playing_since = since; });
  seeking = false;
  renderProgress();
  const { status, data } = await sent;
  if (status === 200 && !data.ok) banner(tr("Impossible maintenant : le titre charge ou change, ou un fondu est en cours."), false);
  else if (status !== 200 && status !== 401) banner(data.error || tr("Erreur"), false);
});
$("closed").addEventListener("click", (e) => {
  const closing = !state.closed;
  if (closing && !confirm(tr("Fermer la soirée ? Les invités ne pourront plus rien ajouter."))) return;
  act("/api/host/closed", { closed: closing }, closing ? tr("Soirée fermée") : tr("Soirée rouverte"),
    (s) => { s.closed = closing; }, { btn: e.currentTarget });
});
$("guests-clear").addEventListener("click", (e) => {
  if (confirm(tr("Vider la liste des invités ? Leurs titres en attente seront retirés, et chacun devra choisir un pseudo pour revenir.")))
    act("/api/host/guests/clear", {}, tr("Liste des invités vidée"),
      (s) => { s.guests = s.guests.filter((g) => g.banned); }, { btn: e.currentTarget });
});
async function restart(what, question, okText) {
  const btn = $("restart-" + what);
  if (working(btn) || !confirm(question)) return;
  btn.setAttribute("aria-busy", "true");
  const { status, data } = await api("/api/host/restart", { what });
  btn.removeAttribute("aria-busy");
  if (status === 200) banner(okText, true);
  else if (status !== 401) banner(data.error || tr("Erreur"), false);
}
$("restart-players").addEventListener("click", () => restart("players",
  tr("Redémarrer les lecteurs ? La musique s'arrête le temps qu'ils reviennent."), tr("Les lecteurs redémarrent")));
$("restart-app").addEventListener("click", () => restart("app",
  tr("Redémarrer Pauliste ? Les pages sont coupées quelques secondes."), tr("Pauliste redémarre")));
$("sleep").addEventListener("click", async () => {
  if (!confirm(tr("Mettre Pauliste en veille ? La musique s'arrête et plus personne n'a accès, jusqu'à ce que tu le rallumes ici."))) return;
  $("sleep").disabled = true;
  const { status, data } = await api("/api/host/sleep", {});
  $("sleep").disabled = false;
  if (status === 200) banner(tr("Pauliste se met en veille"), true);
  else if (status !== 401) banner(data.error || tr("Erreur"), false);
});
/** A slider: heard while it moves, one request at a time. said(answer) once the last value is there. */
function slider(id, label, path, body, change, said) {
  let last = null;
  const send = lastOnly(async (value) => {
    const r = await command(path, body(value), last.change, { key: path });
    if (last.value !== value) return;
    if (r.status === 200) said(r.data);
    else if (r.status !== 401) banner(r.data.error || tr("Erreur"), false);
  });
  $(id).addEventListener("input", (e) => {
    const value = Number(e.target.value);
    $(label).textContent = value;
    last = { value, change: (s) => change(s, value) };
    sync.put(path, last.change); // a state arriving now must not move it back
    send(value);
  });
}
slider("volume", "vol-val", "/api/host/volume", (level) => ({ level }), (s, v) => { s.volume = v; },
  (d) => { if (!d.ok) banner(tr("Le lecteur est occupé : le volume changera dès qu'il répond."), false); });
slider("fade", "fade-val", "/api/host/fade", (seconds) => ({ seconds }), (s, v) => { s.settings.fade_s = v; },
  () => banner(tr("Fondu enregistré"), true));
$("settings").addEventListener("submit", (e) => {
  e.preventDefault();
  const rules = { initial: Number($("s-initial").value), refill_minutes: Number($("s-refill").value), cap: Number($("s-cap").value) };
  act("/api/host/settings", rules, tr("Réglages enregistrés"), (s) => { Object.assign(s.settings, rules); }, { btn: e.submitter });
});

$("length").addEventListener("submit", (e) => {
  e.preventDefault();
  const minutes = Number($("max-minutes").value);
  act("/api/host/max-minutes", { minutes }, tr("Durée maximale enregistrée"), (s) => { s.settings.max_minutes = minutes; }, { btn: e.submitter });
  $("max-minutes").blur();
});
$("tight").addEventListener("click", (e) => {
  const on = !state.settings.tight;
  act("/api/host/tight", { on }, on ? tr("Silences coupés dès le prochain fondu") : tr("Titres joués en entier"),
    (s) => { s.settings.tight = on; }, { btn: e.currentTarget });
});
$("normalize").addEventListener("click", (e) => {
  const on = !state.settings.normalize;
  act("/api/host/normalize", { on }, on ? tr("Volume égalisé dès le titre suivant") : tr("Volume d'origine dès le titre suivant"),
    (s) => { s.settings.normalize = on; }, { btn: e.currentTarget });
});

const FALLBACK_ERRORS = {
  bad_playlist: tr("Ce n'est pas un lien de playlist (Spotify, YouTube) ni une playlist connue."),
  empty_playlist: tr("Playlist vide ou introuvable."),
  site_unavailable: tr("Le site de playlists ne répond pas, réessaie dans une minute."),
  unavailable: tr("Le lecteur ne répond pas, réessaie."),
};

async function addFallback(text, btn) {
  if (!text || working(btn)) return;
  const { status, data } = await command("/api/host/fallback", { text }, null, { btn });
  if (status === 200) banner(trn(data.count, "« {name} » ajoutée ({n} titre)", "« {name} » ajoutée ({n} titres)", { name: data.name }), true);
  else if (status !== 401) banner(FALLBACK_ERRORS[data.error] || (status ? tr("Erreur") : data.error), false);
}

async function loadPlaylists() {
  const { status, data } = await api("/api/host/playlists");
  if (status !== 200) return;
  playlists = data;
  showPlaylists();
}

let playlists = [];
let playlistSource = ""; // "" = all of them
function showPlaylists() {
  const sources = [...new Set(playlists.map((p) => sourceOf(p.uri)))].sort();
  if (!sources.includes(playlistSource)) playlistSource = "";
  const bar = $("fallback-sources");
  bar.classList.toggle("hidden", sources.length < 2);
  bar.innerHTML = ["", ...sources].map((s) => `<button type="button" data-source="${esc(s)}" aria-pressed="${s === playlistSource}">${s ? esc(s) : tr("Tout")}</button>`).join("");
  const shown = playlists.filter((p) => !playlistSource || sourceOf(p.uri) === playlistSource);
  const sel = $("fallback-select"), chosen = sel.value;
  sel.innerHTML = `<option value="">${playlists.length ? tr("Mes playlists") : tr("Aucune playlist trouvée dans Mopidy")}${shown.length ? ` (${shown.length})` : ""}</option>` +
    shown.map((p) => `<option value="${esc(p.uri)}">${esc(p.name)}${playlistSource ? "" : ` (${esc(sourceOf(p.uri))})`}</option>`).join("");
  if (shown.some((p) => p.uri === chosen)) sel.value = chosen;
}

$("fallback-sources").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-source]");
  if (!b) return;
  playlistSource = b.dataset.source;
  showPlaylists();
  $("fallback-sources").querySelector('[aria-pressed="true"]').focus(); // the buttons were redrawn
});

$("fallback-pick").addEventListener("submit", (e) => {
  e.preventDefault();
  addFallback($("fallback-select").value, e.submitter);
});
$("fallback-paste").addEventListener("submit", async (e) => {
  e.preventDefault();
  await addFallback($("fallback-link").value.trim(), e.submitter);
  $("fallback-link").value = "";
});

// ---- history: one evening at a time, exports --------------------------------
const TZ = -new Date().getTimezoneOffset(); // minutes ahead of UTC
const H_SHOWN = 5;
let hist = null, historyVersion, hShown = H_SHOWN;
const PLAYLIST_ERRORS = {
  signed_out: tr("Le compte YouTube est déconnecté : refais l'export des cookies. Les liens ci-dessous marchent sans compte."),
  refused: tr("YouTube a refusé de créer la playlist. Les liens ci-dessous marchent sans compte."),
  network: tr("YouTube ne répond pas. Les liens ci-dessous marchent sans compte."),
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
  $("f-history-sum").textContent = any ? trn(h.evenings.length, "{n} soirée", "{n} soirées") : "";
  if (!any) return;
  if (document.activeElement !== $("evenings")) {
    $("evenings").innerHTML = h.evenings.map((e) => `<option value="${e.id}">${esc(new Date(e.started_at * 1000).toLocaleDateString(LOCALE,
      { weekday: "long", day: "numeric", month: "long", year: "numeric" }))} (${trn(e.count, "{n} titre", "{n} titres")})</option>`).join("");
    $("evenings").value = h.evening;
  }
  $("h-stats").href = `/stats#${h.evening}`;
  $("h-csv").href = `/api/host/export/${h.evening}.csv?tz=${TZ}`;
  $("h-txt").href = `/api/host/export/${h.evening}.txt?tz=${TZ}`;
  $("h-playlist").textContent = h.account ? tr("Créer la playlist sur mon compte YouTube") : tr("Préparer la playlist YouTube");
  $("h-tracks").innerHTML = h.tracks.slice(0, hShown).map((t) => `<tr>
      <td><span class="item"><span class="t">${esc(t.title)}</span><span class="a">${esc(t.artist)} · ${esc(t.guest_name || t.playlist || tr("Playlist de secours"))}</span></span></td>
      <td class="end small muted num">${t.likes ? `${trn(t.likes, "{n} like", "{n} likes")} · ` : ""}${esc(new Date(t.played_at * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" }))}</td>
    </tr>`).join("");
  renderPublish();
  const rest = h.tracks.length - hShown;
  $("h-more").classList.toggle("hidden", rest <= 0 && hShown <= H_SHOWN);
  $("h-more").textContent = rest > 0 ? tr("Voir plus ({n})", { n: rest }) : tr("Voir moins");
}
$("evenings").addEventListener("change", (e) => { const id = Number(e.target.value); e.target.blur(); loadHistory(id); });
$("h-more").addEventListener("click", () => { hShown = hShown < hist.tracks.length ? hShown + 20 : H_SHOWN; renderHistory(); });
$("h-playlist").addEventListener("click", async () => {
  const btn = $("h-playlist"), evening = hist.evening;
  btn.disabled = true;
  btn.textContent = tr("Recherche des titres sur YouTube…");
  // Everything must be found before a playlist is saved: ask for the links first.
  let r = await api("/api/host/playlist", { evening, tz: TZ }).catch(() => ({ status: 0, data: {} }));
  if (r.status === 200 && hist.account && !r.data.pending && r.data.links.length)
    r = await api("/api/host/playlist", { evening, tz: TZ, save: true }).catch(() => ({ status: 0, data: {} }));
  btn.disabled = false;
  renderHistory();
  if (evening !== hist.evening) return;
  const d = r.data;
  if (!d.links) { banner(tr("Impossible pour l'instant, réessaie."), false); return; }
  if (d.error) banner(PLAYLIST_ERRORS[d.error] || tr("Erreur"), false);
  const all = d.saved ? [{ url: d.saved, text: tr("Ouvrir la playlist de mon compte") }]
    : d.links.map((l, i) => ({ url: l.url, text: (d.links.length > 1 ? tr("Ouvrir dans YouTube, partie {part}", { part: i + 1 }) : tr("Ouvrir dans YouTube")) + ` (${l.count})` }));
  $("h-links").innerHTML = all.map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener"><button type="button" class="big">${esc(l.text)}</button></a>`).join("");
  const notes = [];
  if (d.saved) notes.push(tr("Non répertoriée : seules les personnes qui ont le lien la voient. Les invités la trouvent dans leur historique."));
  if (d.pending) notes.push(trn(d.pending, "{n} titre encore à chercher : touche de nouveau le bouton.", "{n} titres encore à chercher : touche de nouveau le bouton."));
  if (d.missing.length) notes.push(tr("Introuvable sur YouTube : {list}.", { list: d.missing.map((m) => `${m.artist} – ${m.title}`).join(", ") }));
  $("h-note").textContent = notes.join(" ");
  $("h-note").classList.toggle("hidden", !notes.length);
});

// ---- the evening as a playlist on a Gerbeur site ------------------------------
const P_LABELS = { guests: tr("Titres ajoutés par les invités"), all: tr("Toute la soirée"), likes: tr("Titres likés") };
const P_ERRORS = {
  signed_out: tr("Le site refuse l'accès : vérifie GERBEUR_MCP_URL."),
  network: tr("Le site ne répond pas. Relance : la publication reprend où elle en était."),
  refused: tr("Le site a refusé la publication. Relance plus tard : elle reprend où elle en était."),
};
let pTimer = null, pDrawn = "";
function renderPublish() {
  const p = hist && hist.publish;
  $("publish").classList.toggle("hidden", !p);
  if (!p || !state) return;
  const open = p.last && !state.closed, job = p.job;
  if (p.busy && !pTimer) pTimer = setTimeout(pollPublish, 1500);
  const drawn = JSON.stringify([p, open, hist.evening]);
  if (drawn === pDrawn) return; // the page refreshes often: keep the buttons under the finger
  pDrawn = drawn;
  $("p-title").textContent = tr("Publier sur {site}", { site: p.site });
  $("p-open").classList.toggle("hidden", !open);
  $("p-choices").innerHTML = p.choices.map((c) => {
    const mine = job && job.running && job.what === c.what;
    const label = !mine ? (c.url ? tr("Compléter") : tr("Publier"))
      : job.total ? `${job.done} / ${job.total}` : tr("Recherche…");
    return `<div class="switch">
      <span>${esc(P_LABELS[c.what])} <span class="small muted">${trn(c.count, "{n} titre", "{n} titres")}</span>
        ${c.url ? `<br><a class="small" href="${esc(c.url)}" target="_blank" rel="noopener">${esc(tr("Voir la collection"))}</a>` : ""}</span>
      ${c.current && !mine ? `<span class="small muted">${esc(tr("Publiée"))}</span>`
        : `<button class="secondary sm" type="button" data-publish="${c.what}" ${open || p.busy || !c.count ? "disabled" : ""}>${esc(label)}</button>`}
    </div>`;
  }).join("");
  const notes = [];
  if (job && !job.running) {
    if (job.error) notes.push(P_ERRORS[job.error]);
    if (job.missing.length) notes.push(tr("Pas publiés, introuvables ou refusés : {list}.", { list: job.missing.map((m) => [m.artist, m.title].filter(Boolean).join(" – ")).join(", ") }));
  }
  $("p-note").textContent = notes.join(" ");
  $("p-note").classList.toggle("hidden", !notes.length);
}
async function pollPublish() {
  const evening = hist.evening;
  const { status, data } = await api("/api/host/publish?evening=" + evening).catch(() => ({ status: 0 }));
  pTimer = null;
  if (status === 200 && evening === hist.evening) hist.publish = data;
  renderPublish(); // asks again while the work goes on
}
$("p-choices").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-publish]");
  if (!btn) return;
  const what = btn.dataset.publish, evening = hist.evening, p = hist.publish;
  const n = p.choices.find((c) => c.what === what).count;
  if (!confirm(`${P_LABELS[what]} (${trn(n, "{n} titre", "{n} titres")})\n${tr("Publier sur {site}, à ton nom et visible de tous ?", { site: p.site })}`)) return;
  btn.disabled = true;
  const { status, data } = await api("/api/host/publish", { evening, what, tz: TZ }).catch(() => ({ status: 0, data: {} }));
  if (status === 200) { if (evening === hist.evening) hist.publish = data; }
  else {
    btn.disabled = false;
    banner(data.error === "party_open" ? tr("Ferme la soirée pour pouvoir la publier.")
      : data.error === "busy" ? tr("Une publication est déjà en cours.") : tr("Impossible pour l'instant, réessaie."), false);
  }
  renderPublish();
});

// The server sends the state at each change, and every 4 s.
const QUIET_MS = 10000;
function listen() {
  if (es) return;
  es = new EventSource("/api/host/events");
  es.onmessage = (e) => got(JSON.parse(e.data));
  es.onerror = () => refresh(); // the PIN, the standby? It connects again by itself
}
function catchUp(quietMs) { // the phone was asleep, or changed network: the stream may be dead without a word
  if (!state || performance.now() - gotAt < quietMs) return;
  refresh(); // also finds out about the PIN and the standby
  if (es) es.close();
  es = null;
  if ($("login").classList.contains("hidden")) listen();
}

refresh().then(() => { if (state) { listen(); loadPlaylists(); } });
setInterval(() => catchUp(QUIET_MS), 4000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) catchUp(5000); });
setInterval(renderProgress, 500);

// ---- this page on the home screen of the phone, beside the guest's ----------
(() => {
  const ua = navigator.userAgent, android = /Android/.test(ua), firefox = /Firefox\//.test(ua);
  const ios = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  let ask = null; // the browser's own question, where there is one
  const render = () => {
    $("f-install").classList.toggle("hidden", installed || !(android || ios || ask));
    $("install-btn").classList.toggle("hidden", !ask);
    $("install-firefox").classList.toggle("hidden", !!ask || !(android && firefox));
    $("install-chrome").classList.toggle("hidden", !!ask || !(android && !firefox));
    $("install-ios").classList.toggle("hidden", !!ask || !ios);
  };
  addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); ask = e; render(); });
  $("install-btn").addEventListener("click", async () => { await ask.prompt(); ask = null; render(); });
  navigator.serviceWorker?.register("/sw.js").catch(() => {}); // some browsers want one to install
  render();
})();
