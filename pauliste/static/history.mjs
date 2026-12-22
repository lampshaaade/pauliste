import { mailto, messageText } from "/static/exports.mjs";

const $ = (id) => document.getElementById(id);
const TZ = -new Date().getTimezoneOffset(); // minutes ahead of UTC
// Windows cuts long mail addresses; phones take far more.
const MAIL_MAX = /Android|iPhone|iPad/.test(navigator.userAgent) ? 12000 : 1900;
const EMPTY = {
  soiree: tr("Aucun titre joué pour l'instant. Ils arrivent ici dès qu'ils se terminent."),
  likes: tr("Aucun like pour l'instant. Touche le cœur d'un titre joué pour le retrouver ici."),
};

let data = { tracks: [], likes: [], evening: null };
let what = "soiree";
let links = []; // YouTube links prepared for the list shown
let version;

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function banner(text, ok) {
  const b = $("banner");
  b.textContent = text;
  b.className = "banner " + (ok ? "ok" : "err");
  clearTimeout(banner.t);
  banner.t = setTimeout(() => b.classList.add("hidden"), 6000);
}

async function post(path, body) {
  try {
    const r = await fetch(path, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return { status: r.status, data: await r.json().catch(() => ({})) };
  } catch (_) {
    return { status: 0, data: {} };
  }
}

const shown = () => (what === "likes" ? data.likes : data.tracks);
const day = (at) => new Date(at * 1000).toLocaleDateString(LOCALE, { weekday: "long", day: "numeric", month: "long" });
const hour = (at) => new Date(at * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
const by = (t) => (t.guest_name ? tr("Ajouté par {name}", { name: t.guest_name }) : t.playlist ? tr("Playlist {name}", { name: t.playlist }) : tr("Playlist de secours"));

function row(t) {
  const when = what === "likes" ? new Date(t.played_at * 1000).toLocaleDateString(LOCALE, { day: "numeric", month: "short" }) + ", " + hour(t.played_at) : hour(t.played_at);
  return `<li>
    <div class="cover sm" style="${t.image ? `background-image:url('${esc(t.image)}')` : ""}"></div>
    <div class="item"><span class="t">${esc(t.title)}</span>
      <span class="a">${esc([t.artist, t.album].filter(Boolean).join(" · "))}</span>
      <span class="src">${esc(when)} · ${esc(by(t))}</span></div>
    ${data.guest ? `<button class="heart" type="button" data-like="${esc(t.id)}" aria-pressed="${t.liked}"
      aria-label="${esc(tr("J'aime {title}", { title: t.title }))}"><svg class="ico"><use href="#i-heart"/></svg><span>${t.likes || ""}</span></button>` : ""}
  </li>`;
}

function render() {
  const list = shown(), e = data.evening;
  $("evening").textContent = e ? tr("Soirée du {day}", { day: day(e.started_at) }) : "";
  $("tracks").innerHTML = list.map(row).join("");
  $("empty").textContent = EMPTY[what];
  $("empty").classList.toggle("hidden", list.length > 0);
  $("export").classList.toggle("hidden", !list.length);
  $("export-title").textContent = what === "likes" ? tr("Garder mes likes ({n})", { n: list.length }) : tr("Garder la liste de la soirée ({n})", { n: list.length });
  const saved = what === "soiree" && e && e.playlist_url;
  $("saved").classList.toggle("hidden", !saved);
  if (saved) $("saved").href = saved;
  const partial = saved && !e.playlist_current; // tracks were played since the host saved it
  $("saved-label").textContent = partial ? tr("Playlist YouTube, incomplète") : tr("Playlist YouTube de la soirée");
  $("youtube").classList.toggle("hidden", (!!saved && !partial) || links.length > 0);
  for (const f of ["csv", "txt"]) $(f).href = `/api/export/${what}.${f}?tz=${TZ}`;
}

function forgetLinks() {
  links = [];
  $("links").innerHTML = "";
  $("links").classList.add("hidden");
  $("yt-note").classList.add("hidden");
}

let loads = 0;
async function load() {
  const n = ++loads;
  try {
    const r = await fetch("/api/history", { credentials: "same-origin" });
    if (!r.ok) throw new Error();
    const fresh = await r.json();
    if (n !== loads) return; // a later answer is on its way
    const before = shown().map((t) => t.id).join();
    data = fresh;
    if (shown().map((t) => t.id).join() !== before) forgetLinks(); // made for the previous list
    render();
  } catch (_) {
    if (n === loads) banner(tr("Connexion perdue, réessaie."), false);
  }
}

async function like(btn) {
  const id = btn.dataset.like, liked = btn.getAttribute("aria-pressed") !== "true";
  btn.setAttribute("aria-pressed", String(liked)); // at once; load() tells the truth right after
  const { status } = await post("/api/like", { id, liked });
  if (status !== 200) banner(status === 429 ? tr("Doucement, réessaie dans une minute.") : tr("Ce titre ne peut pas être liké."), false);
  await load();
}

async function prepare() {
  const btn = $("youtube"), label = btn.querySelector("span"), list = what;
  btn.disabled = true;
  label.textContent = tr("Recherche des titres sur YouTube…");
  const { status, data: d } = await post("/api/playlist", { what });
  btn.disabled = false;
  label.textContent = tr("Préparer la playlist YouTube");
  if (list !== what) return; // the other tab was opened meanwhile
  if (status !== 200) { banner(status === 429 ? tr("Doucement, réessaie dans une minute.") : tr("Impossible pour l'instant, réessaie."), false); return; }
  links = d.pending ? [] : d.links; // not complete yet: the button stays, to go on
  $("links").innerHTML = d.links.map((l, i) => `<a href="${esc(l.url)}" target="_blank" rel="noopener"><button type="button" class="big">
    ${d.links.length > 1 ? tr("Ouvrir dans YouTube, partie {part}", { part: i + 1 }) : tr("Ouvrir dans YouTube")} (${trn(l.count, "{n} titre", "{n} titres")})</button></a>`).join("");
  $("links").classList.toggle("hidden", !d.links.length);
  const notes = [];
  if (d.pending) notes.push(trn(d.pending, "{n} titre encore à chercher : touche de nouveau Préparer.", "{n} titres encore à chercher : touche de nouveau Préparer."));
  if (d.missing.length) notes.push(tr("Introuvable sur YouTube : {list}.", { list: d.missing.map((m) => `${m.artist} – ${m.title}`).join(", ") }));
  $("yt-note").textContent = notes.join(" ");
  $("yt-note").classList.toggle("hidden", !notes.length);
  render();
}

function message(max) {
  const list = shown().slice().reverse();
  const saved = what === "soiree" && data.evening.playlist_url;
  const title = what === "likes" ? tr("Mes titres préférés, Pauliste") : tr("Pauliste, soirée du {day}", { day: day(data.evening.started_at) });
  return { title, text: messageText(title, list, links.length || !saved ? links : [{ url: saved }], max) };
}

document.querySelector(".tabs").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-what]");
  if (!btn || btn.dataset.what === what) return;
  what = btn.dataset.what;
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
  forgetLinks();
  render();
});
$("tracks").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-like]");
  if (btn) like(btn);
});
$("youtube").addEventListener("click", prepare);
$("mail").addEventListener("click", () => {
  const m = message(MAIL_MAX);
  location.href = mailto(m.title, m.text);
});
if (navigator.share) {
  $("share").classList.remove("hidden");
  $("share").addEventListener("click", () => navigator.share(message()).catch(() => {})); // closed by the guest: fine
} else {
  $("txt").classList.add("wide"); // three buttons: no hole in the grid
}

load();
const es = new EventSource("/api/events"); // refused once the party is closed: the page still works
es.onmessage = (e) => {
  const v = JSON.parse(e.data).history;
  if (version !== undefined && v !== version) load();
  version = v;
};
