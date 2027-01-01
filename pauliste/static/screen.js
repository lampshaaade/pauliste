"use strict";
/* TV screen: theme engine.
 *
 * A theme registers with registerTheme(id, {html, css, draw, item, onState, pixel, bands}).
 *  - bands: how many frequency bands draw() wants in viz.levels (48 by default).
 *  - html: markup; fields are filled by data-f attributes:
 *      title, artist, by, cover (background image), bg (background image), queue (list),
 *      empty, time (elapsed m:ss), duration, progress (width %), marquee
 *    An element with data-viz receives the canvas; otherwise it covers the screen.
 *  - draw(ctx, w, h, viz, t): called every frame. viz = {levels, bass, energy, elapsed, duration, playing, dpr}
 *  - item(q, i): markup of one queue entry (default: title — artist, guest).
 *  - portrait: styles added on a screen taller than wide (phones).
 *  - pixel: draw at 1/pixel resolution, scaled up without smoothing (retro look).
 *  - overlay: draw the canvas above the page instead of behind it.
 */

const $ = (id) => document.getElementById(id);
const THEMES = {};
function registerTheme(id, theme) { THEMES[id] = theme; }

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function cssUrl(u) { return `url('${String(u).replace(/['\\\n]/g, encodeURIComponent)}')`; }
function mmss(s) {
  if (s == null || !isFinite(s) || s < 0) return "0:00";
  s = Math.floor(s);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

const RADIO = "radio" in document.body.dataset; // the radio page: listening only
const forcedTheme = new URLSearchParams(location.search).get("theme");
let current = null;   // theme id
let theme = null;
let state = null;
let clockOffset = 0;  // server clock - local clock (s)
let sound = null;     // LaptopPlayer, or RadioPlayer, once this page plays the sound
const frozen = () => onRadio() && sound.frozen; // paused: the page waits with the sound
const soundDelay = () => (sound && sound.status === "playing" ? sound.delayS() : typeof SCREENS === "object" ? SCREENS.delay : 0); // or the one of the page we copy
const shownDelay = () => Math.max(0, soundDelay() - SCREENS.offset); // this screen may be slow to show: earlier then

// ---- spectrum data shared by all themes ------------------------------
const viz = { levels: new Array(48).fill(0), target: new Array(48).fill(0), bass: 0, energy: 0,
              elapsed: 0, duration: 0, playing: false, dpr: 1 };

const canvas = $("viz");
const ctx = canvas.getContext("2d");

function resize() {
  viz.dpr = Math.min(window.devicePixelRatio || 1, 2);
  const scale = theme && theme.pixel ? 1 / theme.pixel : viz.dpr;
  canvas.width = Math.max(1, Math.round(canvas.clientWidth * scale));
  canvas.height = Math.max(1, Math.round(canvas.clientHeight * scale));
  canvas.style.imageRendering = theme && theme.pixel ? "pixelated" : "auto";
}
window.addEventListener("resize", resize);

function frame(t) {
  requestAnimationFrame(frame); // first: an error costs a picture, not the screen
  const heard = sound && sound.levels(theme && theme.bands);
  if (heard && !SCREENS.offset) viz.target = heard;
  showDue();
  if (frozen()) viz.target = viz.target.map(() => 0);
  const n = viz.target.length;
  if (viz.levels.length !== n) viz.levels = new Array(n).fill(0);
  for (let i = 0; i < n; i++) viz.levels[i] += (viz.target[i] - viz.levels[i]) * 0.35;
  const bass = (viz.levels[0] + viz.levels[1] + viz.levels[2] + viz.levels[3] + viz.levels[4] + viz.levels[5]) / 6;
  viz.bass += (bass - viz.bass) * 0.25;
  viz.energy = viz.levels.reduce((a, b) => a + b, 0) / n;
  document.documentElement.style.setProperty("--pulse", viz.bass.toFixed(3));

  if (frozen()) {
    viz.playing = false; // the time stays where it was
  } else if (state && state.now_playing && state.now_playing_since != null) {
    viz.playing = true;
    viz.elapsed = state.paused_at != null // paused by the host: the laptop ends its buffer on that point
      ? Math.max(0, state.paused_at - state.now_playing_since)
      : Math.max(0, Date.now() / 1000 + clockOffset - state.now_playing_since - shownDelay());
    viz.duration = (state.now_playing.duration_ms || 0) / 1000;
    if (viz.duration) viz.elapsed = Math.min(viz.elapsed, viz.duration);
  } else {
    viz.playing = false; viz.elapsed = 0; viz.duration = 0;
  }
  if (frame.lastTimer !== Math.floor(viz.elapsed)) { // timers: once a second is enough
    frame.lastTimer = Math.floor(viz.elapsed);
    document.querySelectorAll('[data-f="time"]').forEach((el) => { el.textContent = mmss(viz.elapsed); });
    const pct = viz.duration ? (100 * viz.elapsed / viz.duration).toFixed(2) + "%" : "0%";
    document.querySelectorAll('[data-f="progress"]').forEach((el) => { el.style.width = pct; });
  }
  if (SCREENS.frame(viz, t)) { /* the scenes, drawn there */ }
  else if (VISU.on && !SCREENS.behind) VISU.draw(viz, t);
  else if (theme && theme.draw) {
    ctx.save();
    theme.draw(ctx, canvas.width, canvas.height, viz, t);
    ctx.restore();
  }
}

// ---- theme switching ---------------------------------------------------
function applyTheme(id) {
  if (!THEMES[id]) id = "neon";
  if (id === current) return;
  current = id;
  theme = THEMES[id];
  $("theme-style").textContent = (theme.css || "") + (theme.portrait ? `\n@media (max-aspect-ratio: 1/1) {${theme.portrait}}` : "");
  document.body.className = "theme-" + id;
  const html = trHtml(theme.html);
  $("root").innerHTML = RADIO ? html.replace(/<img src="\/qr\.svg"[^>]*>/, "") : html;
  const slot = document.querySelector("[data-viz]");
  (slot || document.body).appendChild(canvas);
  canvas.style.zIndex = theme.overlay ? "2" : "";
  if (theme.init) theme.init();
  resize();
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (state) render(state);
}

function fill(field, fn) { document.querySelectorAll(`[data-f="${field}"]`).forEach(fn); }

function defaultItem(q) {
  return `<li><span class="t"><b>${esc(q.title)}</b> — ${esc(q.artist)}</span><span class="who">${esc(q.guest_name || "")}</span></li>`;
}

function render(s) {
  state = s;
  applyTheme(forcedTheme || s.theme);
  const t = s.now_playing;
  const img = t && t.image ? cssUrl(t.image) : "";
  fill("cover", (el) => { el.style.backgroundImage = img; el.classList.toggle("no-image", !img); });
  fill("bg", (el) => { el.style.backgroundImage = img || "none"; });
  fill("title", (el) => { el.textContent = t ? t.title : "Pauliste"; });
  fill("artist", (el) => { el.textContent = t ? t.artist : ""; });
  fill("by", (el) => { el.textContent = t ? (t.guest_name ? tr("ajouté par {name}", { name: t.guest_name }) : tr("playlist de la soirée")) : ""; });
  fill("duration", (el) => { el.textContent = t && t.duration_ms ? mmss(t.duration_ms / 1000) : "0:00"; });
  const max = theme.queueLength || 5;
  const next = s.queue.slice(0, max);
  fill("queue", (el) => { el.innerHTML = next.map((q, i) => (theme.item || defaultItem)(q, i)).join(""); });
  fill("empty", (el) => { el.style.display = next.length ? "none" : ""; });
  document.body.classList.toggle("playing", !!t);
  $("radio").hidden = !s.radio;
  frame.lastTimer = null;
  if (theme.onState) theme.onState(s);
  if (!RADIO) renderVisu(s);
  if (RADIO) {
    if (!t) fill("artist", (el) => { el.textContent = ""; }); // some themes invite to scan the code
    renderTuner();
    lockScreen(t);
  }
}

function startScreen() {
  applyTheme(forcedTheme || "neon");
  listenEvents();
  listenSpectrum(true);
  requestAnimationFrame(frame);
  setInterval(() => { showDue(); if (RADIO) renderLive(); }, 500); // hidden page: no frames, but the lock screen follows
  if (RADIO) offerRadio(); else { if (SCREENS.copy) SCREENS.offerCopy(); else offerSound(); offerVisu(); }
}

// ---- visualizer, in place of the theme: a click here, the V key, or the host's page ----------
let visuHere = null; // chosen on this screen alone, when it may not change it for the party
let visuServer = null;
function renderVisu(s) {
  const told = s.visualizer.on + " " + s.visualizer.copies;
  if (told !== visuServer) { visuServer = told; visuHere = null; } // the host's page has the last word
  const { on, shown } = SCREENS.wants(visuHere ?? s.visualizer);
  SCREENS.set(on, shown, s);
  VISU.set(on);
  document.body.classList.toggle("visu", VISU.on && shown); // a change of theme clears the classes
  VISU.update(s);
  $("visu-go").hidden = VISU.broken;
  $("visu-go").textContent = VISU.on && shown ? tr("Page classique (V)") : tr("Visualizer (V)");
}
function toggleVisu() {
  if (!state || VISU.broken) return;
  const choice = SCREENS.choose(!(VISU.on && !SCREENS.behind), state.visualizer);
  if (choice) setVisu(choice); else renderVisu(state);
}
async function setVisu({ on, copies }) { // copies: on the other screens only
  const before = visuHere;
  renderVisu(state);
  visuHere = { on, copies }; // at once, without waiting for the server
  renderVisu(state);
  const r = await fetch("/api/player/visualizer", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ on, copies }) }).catch(() => null);
  if (r && r.ok) { for (const s of [state, ...coming.states.map((c) => c.value)]) Object.assign(s.visualizer, { on, copies }); visuHere = null; }
  else if (!r) { visuHere = before; renderVisu(state); }
}
function offerVisu() {
  SCREENS.offer();
  const button = $("visu-go");
  let t;
  const near = () => { button.classList.remove("away"); clearTimeout(t); t = setTimeout(() => button.classList.add("away"), 3000); };
  document.addEventListener("mousemove", near);
  document.addEventListener("touchstart", near, { passive: true });
  button.addEventListener("click", () => { toggleVisu(); button.blur(); });
  document.addEventListener("keydown", (e) => {
    if (e.key.toLowerCase() === "v" && !e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey && e.target.tagName !== "INPUT") toggleVisu();
  });
}

let spectrum = null;
function chooseBars() { // those of the sound itself, unless the picture is not in time with it: the server's come seconds ahead
  if (sound && sound.status === "playing" && sound.analyser) listenSpectrum(!!SCREENS.offset);
}
function listenSpectrum(on) { // the server's bars, when this page does not play the sound
  if (!on) { clearTimeout(listenSpectrum.retry); spectrum?.close(); spectrum = null; }
  if (!on || spectrum) return;
  const es = spectrum = new EventSource("/api/spectrum");
  es.onerror = () => { // the proxy answered while the server restarted: EventSource gives up for good
    if (es.readyState !== EventSource.CLOSED || spectrum !== es) return;
    viz.target = viz.target.map(() => 0);
    spectrum = null;
    clearTimeout(listenSpectrum.retry);
    listenSpectrum.retry = setTimeout(() => listenSpectrum(true), 5000);
  };
  spectrum.onmessage = (e) => { // a phone plays the radio late, without bars of its own
    coming.bars.push({ at: performance.now(), value: Uint8Array.from(JSON.parse(e.data)) });
    if (coming.bars.length > BARS_KEPT) coming.bars.shift();
  };
}

// What the server says is shown when its sound is heard: seconds later, or minutes after a pause.
const BARS_KEPT = 30 * 60 * 25;
const coming = { states: [], heard: [], bars: [] };
function due(list, delay) { // the latest one whose time has come; those before it are dropped
  const now = performance.now() - delay * 1000 + 5;
  let n = 0;
  while (n < list.length && list[n].at <= now) n++;
  return n ? list.splice(0, n)[n - 1].value : null;
}
function showDue() {
  if (frozen()) return;
  const s = due(coming.states, shownDelay()), heard = due(coming.heard, soundDelay()), bars = due(coming.bars, shownDelay());
  if (s) render(s);
  if (heard) SCREENS.decide(heard);
  if (bars && spectrum) viz.target = Array.from(bars, (v) => v / 100);
}

function showLook({ theme, visualizer }) { // what the host chose for the screen owes nothing to the sound: shown at once
  if (!state || frozen()) return;
  const changed = theme !== state.theme || JSON.stringify(visualizer) !== JSON.stringify(state.visualizer);
  for (const s of [state, ...coming.states.map((c) => c.value), ...coming.heard.map((c) => c.value)]) Object.assign(s, { theme, visualizer: { ...visualizer } });
  if (changed) render(state);
}

function listenEvents() {
  const es = new EventSource("/api/events");
  es.onmessage = (e) => {
    const s = JSON.parse(e.data);
    if (s.server_time) clockOffset = s.server_time - Date.now() / 1000;
    showLook(s);
    coming.states.push({ at: performance.now(), value: s });
    if (!RADIO) coming.heard.push({ at: performance.now(), value: s });
    showDue();
  };
  es.onerror = () => {
    // Server restarts: EventSource retries on its own; start again if it gave up.
    // Never reload while playing: the sound would need a new click.
    if (es.readyState === EventSource.CLOSED) setTimeout(() => (sound ? listenEvents() : location.reload()), 5000);
  };
}

// ---- sound of the party on this laptop ----------------------------------
const SOUND_TEXT = {
  idle: [tr("Cet ordinateur joue la musique de la soirée ?"), tr("🔊 Lancer le son")],
  busy: [tr("Un autre appareil joue déjà le son."), tr("Prendre la main")],
  replaced: [tr("Le son est passé sur un autre appareil."), tr("Reprendre le son")],
  failed: [tr("Le son n'a pas pu démarrer."), tr("Réessayer")],
};
let soundMode = "idle";
let pinKnown = false; // this browser may play as the laptop
const onRadio = () => !!sound && sound.radio === true;

function askSound(mode, needPin) {
  if (RADIO) { renderTuner(mode === "failed" ? tr("Le son n'a pas pu démarrer.") : ""); return; }
  soundMode = mode;
  [$("sound-text").textContent, $("sound-go").textContent] = SOUND_TEXT[mode];
  $("sound-pin").hidden = !needPin;
  $("sound-error").hidden = true;
  $("radio-go").textContent = tr("📻 Écouter la radio");
  $("sound").hidden = false;
  $("sound-open").hidden = true;
  document.body.classList.remove("quiet");
}

function onSoundStatus(status) {
  $("offline").hidden = status !== "offline";
  if ("mediaSession" in navigator && onRadio()) navigator.mediaSession.playbackState = status === "paused" ? "paused" : "playing";
  if (status === "playing") chooseBars();
  if (RADIO) { renderTuner(); hideCursor(); }
  if (status === "busy" || status === "replaced") { listenSpectrum(true); askSound(status, false); }
  if (status === "off") { stopRadio(); askSound("idle", !pinKnown); } // the host turned the radio off
  if (status === "unauthorized") askSound("idle", true); // the cookie is gone or the PIN has changed
}

function stopRadio() {
  if (!onRadio()) return;
  sound.stop();
  sound = null;
  $("offline").hidden = true;
  listenSpectrum(true);
}

// ---- radio page -------------------------------------------------------
function renderTuner(problem = "") {
  const on = !!state && state.radio && !state.closed;
  $("tuner").hidden = !state;
  $("tuner-go").hidden = $("tuner-m3u").hidden = !on;
  $("tuner-add").hidden = !state || state.closed || !$("tuner-add").href; // tracks can wait for the radio
  const playing = onRadio() && sound.status !== "paused";
  $("tuner-go").textContent = playing ? tr("Pause") : onRadio() ? tr("Reprendre") : tr("Écouter");
  $("tuner-stop").hidden = !onRadio();
  $("tuner").classList.toggle("listening", onRadio());
  const volume = onRadio() && volumeWorks;
  $("tuner-volume").hidden = !volume;
  if ("volume" in document.body.dataset !== volume) { // on a phone, one more row: the picture above gets smaller
    document.body.toggleAttribute("data-volume", volume);
    resize();
  }
  renderLive();
  $("tuner-go").classList.toggle("on", playing);
  $("tuner-text").textContent = on ? problem : tr("La radio est éteinte pour l'instant");
  $("tuner-text").hidden = on && !problem;
}

function renderLive() { // the way back to the live, after a pause
  const paused = onRadio() && sound.status === "paused" && sound.from != null;
  $("tuner-live").hidden = !paused && !(onRadio() && sound.shifted);
  $("tuner").classList.toggle("late", !$("tuner-live").hidden);
  $("tuner-back").textContent = matchMedia("(max-aspect-ratio: 1/1)").matches ? tr("Direct") : tr("Revenir au direct");
  $("tuner-live").setAttribute("aria-label", tr("Revenir au direct"));
  $("tuner-late").textContent = paused || $("tuner-live").hidden ? "" : `−${mmss(sound.delayS())}`;
}

let volumeWorks = false;
function savedVolume() {
  const v = parseFloat(localStorage.getItem("radio-volume"));
  return v >= 0 && v <= 1 ? v : 1;
}

function lockScreen(t) { // title, cover and stop button on a phone's lock screen
  if (!("mediaSession" in navigator) || !onRadio()) return;
  navigator.mediaSession.metadata = new MediaMetadata({ title: t ? t.title : "Pauliste", artist: t ? t.artist : "",
    artwork: t && t.image ? [{ src: new URL(t.image, location.href).href }] : [] });
}

function offerRadio() {
  document.title = "Pauliste — radio";
  const play = async () => {
    if (!onRadio()) await toggleRadio();
    else if (sound.status === "paused") await sound.resume();
    if (state) lockScreen(state.now_playing);
  };
  // Paused, not stopped: a phone's lock screen keeps its play button.
  const pause = () => { if (onRadio()) { sound.pause(); hideCursor(); } };
  $("tuner-go").addEventListener("click", () => (onRadio() && sound.status !== "paused" ? pause() : play()));
  // Unlike a pause, nothing is kept: silence at once, and the next start is the live.
  $("tuner-stop").addEventListener("click", () => {
    stopRadio();
    if ("mediaSession" in navigator) navigator.mediaSession.playbackState = "none";
    renderTuner();
    hideCursor();
  });
  $("tuner-live").addEventListener("click", () => { if (onRadio()) sound.live(); });
  $("tuner-level").value = savedVolume();
  $("tuner-level").addEventListener("input", (e) => {
    localStorage.setItem("radio-volume", e.target.value);
    if (onRadio()) sound.setVolume(Number(e.target.value));
  });
  fetch("/api/radio").then((r) => r.json()).then((r) => { $("tuner-m3u").href = r.m3u; $("tuner-add").href = r.add; renderTuner(); }).catch(() => {});
  document.addEventListener("mousemove", hideCursor);
  if ("mediaSession" in navigator) {
    for (const name of ["pause", "stop"]) navigator.mediaSession.setActionHandler(name, pause);
    navigator.mediaSession.setActionHandler("play", play);
  }
}

async function toggleRadio() {
  if (onRadio()) { stopRadio(); askSound("idle", !pinKnown); return; }
  let player;
  try {
    const radio = await import("/static/radio.mjs");
    player = new radio.RadioPlayer({ onStatus: onSoundStatus });
    if (RADIO) { volumeWorks = radio.volumeWorks(); player.setVolume(savedVolume()); }
    if (sound) sound.onStatus = () => {}; // the laptop's player, replaced by another device
    sound = player;
    $("sound").hidden = true;
    await player.start();
    hideCursor();
  } catch (e) {
    if (player?.stopped) return; // stopped while it was starting
    console.error(e);
    stopRadio();
    askSound("failed", !pinKnown);
  }
}

async function startSound() {
  const pin = $("sound-pin");
  const fail = (text) => { $("sound-error").textContent = text; $("sound-error").hidden = false; };
  const fullscreen = document.documentElement.requestFullscreen?.().catch(() => {}); // needs the click, so first
  if (!pin.hidden) {
    const r = await fetch("/api/player/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pin: pin.value }) }).catch(() => null);
    if (!r || !r.ok) return fail(!r ? tr("Le serveur ne répond pas.") : r.status === 429 ? tr("Trop d'essais, attends une minute.") : tr("Mauvais PIN."));
    pin.value = "";
    pin.hidden = true;
    pinKnown = true;
    SCREENS.known();
  }
  stopRadio();
  try {
    if (!sound) {
      const { LaptopPlayer } = await import("/static/player.mjs");
      sound = new LaptopPlayer({ onStatus: onSoundStatus });
    }
    $("sound").hidden = true;
    await sound.start({ force: soundMode === "busy" || soundMode === "replaced" });
    await fullscreen;
    hideCursor();
  } catch (e) {
    console.error(e);
    askSound("failed", false);
  }
}

function hideCursor() {
  document.body.classList.remove("quiet");
  clearTimeout(hideCursor.t);
  if (!$("sound").hidden) return;
  if (RADIO) { if (onRadio() && sound.status === "playing") hideCursor.t = setTimeout(() => document.body.classList.add("quiet"), 3000); return; }
  // Screen only: moving the mouse shows a way back to the sound.
  $("sound-open").hidden = !!sound && !onRadio() && !["busy", "replaced", "unauthorized"].includes(sound.status);
  hideCursor.t = setTimeout(() => { document.body.classList.add("quiet"); $("sound-open").hidden = true; }, 3000);
}

async function offerSound() {
  const r = await fetch("/api/player/status").catch(() => null);
  const status = r && r.ok ? await r.json() : { enabled: false };
  if (!status.enabled) return;
  $("sound").querySelector("form").addEventListener("submit", (e) => { e.preventDefault(); startSound(); });
  $("sound-no").addEventListener("click", () => { if (!sound) sessionStorage.setItem("screen-only", "1"); $("sound").hidden = true; hideCursor(); });
  $("sound-open").addEventListener("click", () => {
    sessionStorage.removeItem("screen-only");
    $("radio-go").textContent = onRadio() ? tr("Arrêter la radio") : tr("📻 Écouter la radio");
    $("sound").hidden = false;
    $("sound-open").hidden = true;
  });
  $("radio-go").addEventListener("click", toggleRadio);
  fetch("/api/radio").then((x) => x.json()).then((x) => { $("radio-m3u").href = x.m3u; }).catch(() => {});
  document.addEventListener("mousemove", hideCursor);
  pinKnown = status.authorized;
  if (pinKnown) SCREENS.known();
  askSound("idle", !pinKnown);
  if (sessionStorage.getItem("screen-only")) { $("sound").hidden = true; hideCursor(); }
}

// Helpers for themes
function mirrored(values) { return values.slice().reverse().concat(values.slice(1)); }
function bands(values, count) { // average neighbouring bands down to `count`, or spread them up to it
  if (count > values.length) { // more bars than bands: in between two bands, not empty bars
    const last = values.length - 1;
    return Array.from({ length: count }, (_, i) => {
      const f = (i * last) / Math.max(1, count - 1), j = Math.min(Math.floor(f), last - 1), t = f - j;
      return values[j] * (1 - t) + values[j + 1] * t;
    });
  }
  const out = [], step = values.length / count;
  for (let i = 0; i < count; i++) {
    let s = 0, k = 0;
    for (let j = Math.floor(i * step); j < Math.floor((i + 1) * step); j++) { s += values[j]; k++; }
    out.push(k ? s / k : 0);
  }
  return out;
}
