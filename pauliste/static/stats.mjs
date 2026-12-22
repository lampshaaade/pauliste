// Panels side by side: all evenings first, then the latest evening, then older and older ones.

const $ = (id) => document.getElementById(id);
const REFRESH_MS = 60000; // the latest evening may be going on
let panels = []; // {id: "all" or an evening, el, asked}
let shown = -1;

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function banner(text) {
  const b = $("banner");
  b.textContent = text;
  b.className = "banner err";
  clearTimeout(banner.t);
  banner.t = setTimeout(() => b.classList.add("hidden"), 5000);
}

async function get(path) {
  const r = await fetch(path, { credentials: "same-origin" });
  if (r.status === 401) { $("login").classList.remove("hidden"); $("stats").classList.add("hidden"); }
  if (!r.ok) throw new Error(r.status);
  return r.json();
}

const date = (at, how) => new Date(at * 1000).toLocaleDateString(LOCALE, how);
const hour = (at) => new Date(at * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
const DAY = { weekday: "short", day: "numeric", month: "short", year: "numeric" }; // fits a phone
const tracks = (n) => trn(n, "{n} titre", "{n} titres");
const likes = (n) => trn(n, "{n} like", "{n} likes");
function lasting(s) {
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
}

function tile(value, label) { return `<div class="tile"><b>${esc(value)}</b><span>${esc(label)}</span></div>`; }

function section(title, body) { return body ? `<section class="section"><h2>${esc(title)}</h2>${body}</section>` : ""; }

function ranking(rows, count) {
  return rows.length ? `<ol class="queue rank">${rows.map((r) => `<li class="numbered"><span class="item"><span class="t">${esc(r.title ?? r.name)}</span>
    ${r.title ? `<span class="a">${esc(r.artist)}</span>` : ""}</span><span class="small muted num">${esc(count(r.count))}</span></li>`).join("")}</ol>` : "";
}

// Two small charts on the same time axis, never two scales on one. Touching a column tells its figures.
function timeline(t) {
  const { slots, size_s } = t;
  if (slots.length < 2) return "";
  const label = (s) => (size_s ? hour(s.at) : date(s.at, { day: "numeric", month: "short" }));
  const most = { tracks: Math.max(...slots.map((s) => s.tracks)), likes: Math.max(...slots.map((s) => s.likes)) };
  const tell = (s) => `${label(s)} : ${tracks(s.tracks)}, ${likes(s.likes)}`;
  const peak = most.likes ? slots.find((s) => s.likes === most.likes) : null;
  const bar = (s, what) => `<i class="${what}" style="height:${s[what] ? Math.max(4, Math.round((56 * s[what]) / most[what])) : 0}px"></i>`;
  const start = peak ? tr("Le plus fort : {slot}", { slot: tell(peak) }) : tr("Touche une barre pour ses chiffres");
  const middle = Math.floor((slots.length - 1) / 2);
  return `<p class="readout num" role="status">${esc(start)}</p>
    <div class="chart" style="--n:${slots.length}">
      <span class="axis">${esc(tr("Titres"))}</span><span class="axis likes${most.likes ? "" : " hidden"}">${esc(tr("Likes"))}</span>
      <div class="cols">${slots.map((s) => `<button type="button" class="col${s === peak ? " on" : ""}" data-tell="${esc(tell(s))}" aria-label="${esc(tell(s))}">
        <span>${bar(s, "tracks")}</span>${most.likes ? `<span>${bar(s, "likes")}</span>` : ""}</button>`).join("")}</div>
      <div class="times small muted num"><span>${esc(label(slots[0]))}</span>${slots.length > 4 ? `<span>${esc(label(slots[middle]))}</span>` : ""}<span>${esc(label(slots.at(-1)))}</span></div>
    </div>`;
}

function people(d) {
  if (!d.people.length) return "";
  const best = [d.favourite && [tr("Chouchou"), d.favourite, tr("le plus de likes reçus par titre")],
    d.generous && [tr("Le plus généreux"), d.generous, tr("le plus de likes donnés")]].filter(Boolean);
  return `${best.map(([what, who, why]) => `<p class="award"><span>${esc(what)} <span class="small muted">${esc(why)}</span></span><b>${esc(who)}</b></p>`).join("")}
    <table>${d.people.map((p) => `<tr><td class="who">${esc(p.name)}</td><td class="end small muted num">${esc(tracks(p.tracks))} · ${esc(likes(p.likes))}</td></tr>`).join("")}</table>
    <p class="hint">${esc(tr("Likes reçus des autres invités."))}</p>`;
}

function render(d, all) {
  const share = Math.round((100 * d.chosen) / d.tracks);
  return `<p class="muted">${all ? esc(trn(d.evenings, "{n} soirée", "{n} soirées"))
    : esc(tr("De {start} à {end}", { start: hour(d.started_at), end: hour(d.ended_at) }))}</p>
    <div class="tiles">${tile(d.tracks, trn(d.tracks, "titre", "titres"))}${tile(lasting(d.seconds), tr("de musique"))}
      ${tile(d.guests, trn(d.guests, "invité", "invités"))}${tile(d.likes, trn(d.likes, "like", "likes"))}</div>
    <div class="share"><div class="label"><span>${esc(tr("Choisis par les invités"))}</span><b class="num">${share} %</b></div>
      <div class="meter"><i style="width:${share}%"></i></div></div>
    ${section(all ? tr("D'une soirée à l'autre") : tr("Le déroulé"), timeline(d.timeline))}
    ${section(tr("Titres les plus likés"), ranking(d.liked, likes))}
    ${section(tr("Titres qui reviennent"), ranking(d.returning, (n) => trn(n, "{n} soirée", "{n} soirées")))}
    ${section(tr("Artistes les plus joués"), ranking(d.artists, tracks))}
    ${section(tr("Invités"), people(d))}`;
}

async function load(i, again = false) {
  const p = panels[i];
  if (!p || (p.asked && !again)) return;
  p.asked = true;
  try {
    const html = render(await get(`/api/host/stats/${p.id}`), p.id === "all");
    if (html !== p.html) p.el.innerHTML = p.html = html;
  } catch {
    if (!p.html) p.asked = false;
    banner(tr("Connexion perdue, réessaie."));
  }
  fit();
}

/** The page is as tall as the panel shown, not as the tallest one. */
function fit() { if (panels[shown]) $("deck").style.height = `${panels[shown].el.offsetHeight}px`; }

function arrive(i) {
  if (i === shown || !panels[i]) return;
  shown = i;
  $("which").value = panels[i].id;
  $("newer").disabled = i === 0;
  $("older").disabled = i === panels.length - 1;
  panels.forEach((p, n) => { p.el.inert = n !== i; });
  history.replaceState(null, "", `#${panels[i].id}`);
  fit();
  load(i);
  load(i - 1); // ready for the next swipe
  load(i + 1);
}

function go(i, smooth = true) {
  if (!panels[i]) return;
  const calm = !smooth || matchMedia("(prefers-reduced-motion: reduce)").matches;
  $("deck").scrollTo({ left: panels[i].el.offsetLeft, behavior: calm ? "instant" : "smooth" });
  arrive(i);
}

async function start() {
  const { evenings } = await get("/api/host/stats");
  $("login").classList.add("hidden");
  $("banner").classList.add("hidden");
  $("none").classList.toggle("hidden", evenings.length > 0);
  $("stats").classList.toggle("hidden", !evenings.length);
  if (!evenings.length) return;
  const ids = ["all", ...evenings.map((e) => String(e.id))];
  $("which").innerHTML = `<option value="all">${esc(tr("Toutes les soirées"))}</option>` + evenings.map((e) => `<option value="${e.id}">${esc(date(e.started_at, DAY))}</option>`).join("");
  $("deck").innerHTML = ids.map(() => `<article class="panel"><p class="muted">${esc(tr("Chargement…"))}</p></article>`).join("");
  panels = ids.map((id, n) => ({ id, el: $("deck").children[n], asked: false }));
  shown = -1;
  const wanted = ids.indexOf(location.hash.slice(1));
  go(wanted < 0 ? 1 : wanted, false);
}

let settling;
$("deck").addEventListener("scroll", () => {
  clearTimeout(settling);
  settling = setTimeout(() => arrive(Math.round($("deck").scrollLeft / $("deck").clientWidth)), 90);
}, { passive: true });
$("deck").addEventListener("click", (e) => {
  const col = e.target.closest(".col");
  if (!col) return;
  col.parentElement.querySelectorAll(".on").forEach((c) => c.classList.remove("on"));
  col.classList.add("on");
  col.closest(".section").querySelector(".readout").textContent = col.dataset.tell;
});
$("deck").addEventListener("mouseover", (e) => { if (matchMedia("(hover: hover)").matches && e.target.closest(".col")) e.target.closest(".col").click(); });
$("which").addEventListener("change", (e) => go(panels.findIndex((p) => p.id === e.target.value), false));
$("newer").addEventListener("click", () => go(shown - 1));
$("older").addEventListener("click", () => go(shown + 1));
document.addEventListener("keydown", (e) => {
  if (e.target.matches("select, input")) return;
  if (e.key === "ArrowLeft") go(shown - 1);
  if (e.key === "ArrowRight") go(shown + 1);
});
let width = innerWidth;
window.addEventListener("resize", () => { // not when a phone only folds its address bar
  if (innerWidth !== width) { width = innerWidth; go(shown, false); }
});
$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await fetch("/api/host/login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pin: $("pin").value }) }).catch(() => null);
  $("pin").value = "";
  if (r?.ok) begin();
  else banner(!r ? tr("Le serveur ne répond pas.") : r.status === 429 ? tr("Trop d'essais, attends une minute.") : tr("Mauvais PIN."));
});
setInterval(() => { if (!document.hidden && shown === 1) load(1, true); }, REFRESH_MS);

function begin() { start().catch((e) => { if (e.message !== "401") banner(tr("Connexion perdue, réessaie.")); }); }
begin();
