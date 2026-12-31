/* The visualizer on several screens: scenes for the tracks without a clip, one page deciding for all.
 * Loaded the first time the visualizer is turned on, on a screen that gave the PIN. */

import { Director, readFilms } from "./director.mjs";
import { Films } from "./films.mjs";
import { Link } from "./link.mjs";
import { Stage, coverColours } from "./stage.mjs";

const ALONE_S = 10;    // without orders for that long, a screen decides for itself
const CLIP_WAIT_S = 5; // a clip that comes later than that waits for the next time
const FFT = 2048, F_MIN = 40, F_MAX = 11000;

const load = (k, or) => { try { return JSON.parse(localStorage.getItem(k)) ?? or; } catch { return or; } };
const save = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private window */ } };

/** Bars from the sound itself, quick enough to find the beats. */
class Ear {
  constructor(sound) {
    this.sound = sound;
    const ctx = this.ctx = sound.ctx, from = sound.node || sound.analyser;
    this.analyser = new AnalyserNode(ctx, { fftSize: FFT, smoothingTimeConstant: 0, minDecibels: -100 });
    from.connect(this.analyser);
    this.from = from;
    this.db = new Float32Array(FFT / 2);
    this.edges = Array.from({ length: 49 }, (_, i) => F_MIN * (F_MAX / F_MIN) ** (i / 48) * FFT / ctx.sampleRate);
  }
  bars() {
    this.analyser.getFloatFrequencyData(this.db);
    return Array.from({ length: 48 }, (_, j) => {
      let top = -120;
      const a = Math.max(1, Math.floor(this.edges[j])), b = Math.max(a + 1, Math.ceil(this.edges[j + 1]));
      for (let i = a; i < b; i++) top = Math.max(top, this.db[i]);
      return Math.max(0, Math.min(1, (top + 66) / 60));
    });
  }
  close() { try { this.from.disconnect(this.analyser); } catch { /* already gone */ } }
}

export class Show {
  /** copy: this screen never decides. page: {visu, sound(), delay(), guess(), refused(), changed()} */
  constructor(box, { copy, page }) {
    this.box = box;
    this.copy = copy;
    this.page = page;
    this.offset = load("visu-offset", 0); // s; the picture earlier (+) or later (-)
    this.mode = "clip"; // what this track shows: "clip" (or its cover), or "scenes"
    this.hidden = false; // the visualizer is in its own window
    this.films = null;
    this.heard = -Infinity; // when the last order came
    this.delay = 0;       // of the sound of the leading page
    this.link = new Link({
      guess: () => page.guess(),
      onLead: () => this._roles(),
      onOrder: (o) => this._obey(o),
      onRefused: () => page.refused(),
    });
    page.visu.tell = (o) => { if (this.deciding && this.mode === "clip") this._send(o); };
    this.ready = this._films();
    this.started = performance.now() / 1000;
  }

  async _films() {
    const r = await fetch("/api/scenes").catch(() => null);
    const plans = r && r.ok ? await r.json() : [];
    if (this.closed) return;
    if (plans.length) {
      this.films = new Films(plans, { onChange: () => this.page.changed() });
      this.director = new Director(readFilms(plans), { rested: load("scenes-rested", []), remember: (x) => save("scenes-rested", x) });
      this.director.listener = (o) => { this._apply(o); this._send(o); };
      this.titles = new Map(plans.map((p) => [p.id, p.title]));
    }
    this.track = undefined;
    if (this.state) this.update(this.state);
    if (this.pending) this._obey(this.pending);
    this.page.changed();
  }

  // ---- who decides -------------------------------------------------------
  get alone() { return !this.link.leading && performance.now() / 1000 - Math.max(this.heard, this.started) > ALONE_S; }
  get deciding() { return this.link.leading || (this.alone && !!this.state); }
  get now() { return this.link.now(); }
  _send(o) { this.link.order({ ...o, delay: Math.round(this.page.delay() * 1000) / 1000 }); }
  _roles() {
    const deciding = this.deciding;
    if (deciding === this.was) return;
    this.was = deciding;
    this.page.visu.obey(deciding ? null : this.visuOrder || null);
    if (deciding) { this.track = undefined; if (this.state) this.update(this.state); }
  }
  _obey(o) {
    this.pending = o;
    if (!this.films && o.mode === "scenes") return; // the list is on its way
    this.heard = performance.now() / 1000;
    this.delay = o.delay || 0;
    this._roles();
    if (o.mode === "scenes") { this._mode("scenes"); this._apply(o); }
    else { this._mode("clip"); this.visuOrder = o; this.page.visu.obey(o); }
  }
  _apply(o) {
    if (this.hidden || this.mode !== "scenes") return;
    this._open();
    this.films.want([...o.films, ...o.ahead]);
    this.stage?.apply(o);
  }

  // ---- what is on --------------------------------------------------------
  _mode(mode) {
    if (mode === this.mode) return;
    this.mode = mode;
    if (mode !== "scenes") this._shut();
    this.page.changed();
  }
  _open() {
    if (this.stage || this.broken) return;
    const canvas = document.createElement("canvas");
    canvas.className = "scenes";
    canvas.style.opacity = 0;
    this.box.prepend(canvas);
    try { this.stage = new Stage(canvas, this.films, { onBad: (film) => { if (this.deciding) this.director.refuse(film); } }); }
    catch (e) { console.error(e); canvas.remove(); this.broken = true; this._mode("clip"); return; }
    this.stage.clock = () => this.now + this.offset;
    canvas.addEventListener("webglcontextlost", () => { if (this.stage?.canvas === canvas && !this.closed) { this._shut(); this.track = undefined; } });
    this._colours();
  }
  _shut() {
    const { stage } = this;
    this.stage = null;
    if (stage) { stage.close(); stage.canvas.remove(); }
    this.card = null;
    this.box.querySelector(".card")?.remove();
  }
  async _colours() {
    const url = this.state?.now_playing?.image, { stage } = this;
    if (!url || !stage) return;
    const image = Object.assign(new Image(), { crossOrigin: "anonymous", src: url });
    try { await image.decode(); stage.goal = coverColours(image); } catch { /* the colours before stay */ }
  }

  /** The party, when its sound is heard here. */
  update(s) {
    this.state = s;
    const t = s.now_playing, id = t ? t.id : "", now = this.now, lag = this.page.delay();
    const start = s.now_playing_since != null ? s.now_playing_since + lag : now, end = t?.duration_ms ? start + t.duration_ms / 1000 : null;
    if (id !== this.shown) { this.shown = id; this._colours(); this._card(t, start); }
    if (!this.deciding) return;
    const fresh = id !== this.track;
    if (fresh || (s.clip && this.mode === "scenes" && now - this.begun < CLIP_WAIT_S)) {
      const scenes = !s.clip && !!t && !!this.director && !this.broken;
      if (fresh) this.begun = now;
      this.track = id;
      this._mode(scenes ? "scenes" : "clip");
      if (scenes) this.director.begin({ id, start: Math.min(start, now), end }, now);
      else if (!fresh || !scenes) this.page.visu.announce();
    } else if (this.mode === "scenes") this.director.moved(start, end);
    if (this.mode === "scenes") this.director.pause(s.paused_at != null, now);
  }

  _card(t, start) { // title and artist, a word on each beat, at the start of a track
    this.box.querySelector(".card")?.remove();
    this.card = null;
    if (!t || this.now - start > 12) return;
    const card = document.createElement("div"), title = document.createElement("div"), artist = document.createElement("div");
    card.className = "card"; title.className = "name"; artist.className = "by"; artist.textContent = t.artist;
    const words = t.title.split(/\s+/).map((w) => Object.assign(document.createElement("span"), { textContent: w }));
    words.forEach((w) => title.append(w, " "));
    card.append(title, artist);
    this.box.append(card);
    this.card = { card, parts: [...words, artist], start, beat: null, on: 0 };
  }
  _drawCard(now) {
    const c = this.card, o = this.stage?.order;
    if (!c || !o) return;
    const s = now - c.start, beat = Math.floor(o.beat.n + (now - o.beat.at) / (o.beat.period || .5));
    if (s > 1.5 && beat !== c.beat && c.on < c.parts.length) {
      c.beat = beat;
      if (c.parts.length > 9) while (c.on < c.parts.length) c.parts[c.on++].classList.add("on"); // a long title: at once
      else c.parts[c.on++].classList.add("on");
      c.card.classList.add("on");
      c.until = now + 5.5;
      c.card.style.setProperty("--c", `rgb(${this.stage.colours[1].map((x) => Math.round(255 * (.35 + .65 * x))).join(" ")})`);
    }
    if (c.until && now > c.until) { c.card.classList.remove("on"); c.parts.forEach((p) => p.classList.remove("on")); this.card = null; setTimeout(() => c.card.remove(), 1000); }
  }

  /** Every frame. bars: what the themes draw. */
  frame(bars, ms) {
    const dt = Math.min(.1, (ms - (this.last ?? ms)) / 1000), now = this.now, sound = this.page.sound();
    this.last = ms;
    this.link.role_(!this.copy, !!sound);
    this._roles();
    if (sound?.ctx && (sound.node || sound.analyser)) { if (this.ear?.sound !== sound || this.ear.ctx !== sound.ctx) { this.ear?.close(); this.ear = new Ear(sound); } }
    else if (this.ear) { this.ear.close(); this.ear = null; }
    if (this.mode !== "scenes") return false;
    const heard = this.ear ? this.ear.bars() : bars;
    if (this.deciding) this.director.hear(heard, now + (this.ear?.ctx.outputLatency || 0), now);
    if (this.stage) { this.stage.frame(now + this.offset, heard, dt); this._drawCard(now + this.offset); }
    return true;
  }

  // ---- its own window, the options -----------------------------------------
  hide(on) {
    this.hidden = on;
    this.page.visu.hidden = on;
    if (on) this._shut();
    else if (this.mode === "scenes" && this.deciding && this.director.track !== null) this._apply(this.director.order);
  }
  setOffset(s) { this.offset = Math.max(-3, Math.min(3, Math.round(s * 1000) / 1000)); save("visu-offset", this.offset); }

  close() {
    this.closed = true;
    this._shut();
    this.ear?.close();
    this.films?.close();
    this.link.close();
    this.page.visu.tell = () => {};
    this.page.visu.hidden = false;
    this.page.visu.obey(null);
  }
}
