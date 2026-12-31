"use strict";
/* Visualizer of the TV screen: the clip of the track, or its cover, turned into moving pictures.
 *
 * Shown over the theme, which stays as it is underneath. The clip is not in time with the music and does
 * not try to be: its shots change on the beat, so nobody can tell. One video plays while the other waits
 * on the next shot, which makes the cuts immediate. */
const VISU = (() => {
  const STYLES = ["cuts", "kaleido", "leds"];
  const TURNS = 2; // the first ones take turns; the LED wall only shows when the host picks it
  const MIN_CUT_S = 1.4, MAX_CUT_S = 7; // never a strobe, never a frozen shot
  const LIGHT = 0.4, MAX_GAIN = 2.2; // how bright a shot should be, and how far a dark one is lifted
  const KICK = 0.07, WIDE = 1920, NARROW = 1280, FPS = 30, BIG_TITLE_MS = 8000;

  const VS = `#version 300 es
in vec2 p; out vec2 uv; void main() { uv = p * .5 + .5; gl_Position = vec4(p, 0, 1); }`;
  const FS = `#version 300 es
precision highp float;
in vec2 uv; out vec4 o;
uniform sampler2D src, prev, spec;
uniform vec2 res, size; uniform vec3 view; // view: centre and width of the part of the picture shown
uniform float bars, gain, t, bass, energy, hit, seed; uniform int style;
#define PI 3.14159265
vec2 cover(vec2 u) { float a = (res.x / res.y) / (size.x / size.y); u -= .5; if (a > 1.) u.y /= a; else u.x *= a; return u; }
vec3 pic(vec2 u) {
  u = cover(u) * view.z + view.xy; u = 1. - abs(1. - mod(u, 2.)); // mirrored past its edges
  return 1. - pow(1. - texture(src, vec2(u.x, bars + (1. - u.y) * (1. - 2. * bars))).rgb, vec3(gain)); // dark shots lifted, whites kept
}
float lum(vec3 c) { return dot(c, vec3(.2126, .7152, .0722)); }
vec3 hue(float h) { return .5 + .5 * cos(2. * PI * (h + vec3(0., .33, .67))); }
float band(float x) { return texture(spec, vec2(clamp(x, 0., 1.), .5)).r; }
void main() {
  float ar = res.x / res.y; vec2 c = uv - .5; vec3 col;
  if (style == 0) { // cuts: the shots, recoloured; zoom and split colours on the bass
    float a = .02 * sin(t * .4 + seed * 6.);
    vec2 q = mat2(cos(a), -sin(a), sin(a), cos(a)) * (c * vec2(ar, 1.)) / vec2(ar, 1.);
    q = q * (1. - .05 * bass - .10 * hit) * .94 + .5; vec2 s = c * (.012 * bass + .05 * hit);
    col = vec3(pic(q + s).r, pic(q).g, pic(q - s).b);
    vec3 tint = mix(hue(seed + .55), hue(seed + .05), smoothstep(.1, .9, lum(col)));
    float l = lum(col); col = mix(col, l * tint * 1.7, .45); col *= clamp(l / max(lum(col), .01), 1., 1.7) * 1.08; // the tint takes no light away
    col = max(col, texture(prev, .5 + c * .970).rgb * (.61 * hit * hit));
  } else if (style == 1) { // kaleidoscope, with trails
    vec2 q = c * vec2(ar, 1.); float r = length(q), a = atan(q.y, q.x) + t * .05, w = 2. * PI / (6. + 2. * floor(seed * 3.));
    a = abs(mod(a, w) - w * .5); float k = r * (.9 - .15 * bass);
    col = pic(vec2(cos(a), sin(a)) * k + vec2(.5 + .12 * sin(t * .11), .5 + .12 * cos(t * .13)));
    float l = lum(col); col = mix(vec3(l), col, 1.6) * mix(1.2, .88, smoothstep(.35, .9, l)); // white clips do not dazzle
    col += hue(k * 1.2 - t * .06 + seed) * band(k * 1.1) * .45 * smoothstep(.05, .5, k);
    col = mix(max(col, texture(prev, .5 + c * .964).rgb * .865), col, .35);
  } else { // LED wall: the spectrum lights its columns
    vec2 g = vec2(64., floor(64. / ar)), f = fract(uv * g) - .5, m = (floor(uv * g) + .5) / g;
    vec3 v = pic((m - .5) * (1. - .06 * bass) + .5); float l = lum(v), b = band(abs(m.x - .5) * 2.);
    v = pow(max(mix(vec3(l), v, 1.5), 0.), vec3(.85)) * (.75 + .35 * energy);
    v += smoothstep(b * 1.05 + .04, b * 1.05 - .04, m.y) * hue(seed + m.y * .35 + .6) * (.12 + .55 * l);
    float rad = .20 + .27 * sqrt(clamp(lum(v), 0., 1.)) + .05 * hit;
    col = v * smoothstep(rad + .06, rad - .06, length(f)) * 1.35 + v * .10;
    col = max(col, texture(prev, uv).rgb * .30);
  }
  o = vec4(clamp(col, 0., 1.), 1);
}`;
  const FINISH = `#version 300 es
precision highp float; in vec2 uv; out vec4 o; uniform sampler2D img;
void main() { vec2 q = uv - .5; o = vec4(texture(img, uv).rgb * (1. - .35 * dot(q, q)) * (1. - .25 * smoothstep(.35, 0., uv.y)), 1); }`;

  // ---- drawing ----------------------------------------------------------
  class Painter {
    constructor(canvas) {
      const gl = this.gl = canvas.getContext("webgl2", { antialias: false, alpha: false });
      if (!gl) throw new Error("no webgl2");
      this.canvas = canvas;
      this.main = this._program(FS);
      this.finish = this._program(FINISH);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      this.src = this._texture();
      this.spec = this._texture();
      this.buffers = [0, 1].map(() => ({ tex: this._texture(), fb: gl.createFramebuffer() }));
      this.turn = 0;
      this.resize();
    }
    _program(source) {
      const gl = this.gl, p = gl.createProgram();
      for (const [type, text] of [[gl.VERTEX_SHADER, VS], [gl.FRAGMENT_SHADER, source]]) {
        const s = gl.createShader(type);
        gl.shaderSource(s, text);
        gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || "shader");
        gl.attachShader(p, s);
      }
      gl.bindAttribLocation(p, 0, "p");
      gl.linkProgram(p);
      const known = {};
      return { p, u: (name) => (known[name] ??= gl.getUniformLocation(p, name)) };
    }
    _texture() {
      const gl = this.gl, tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      for (const k of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, k, gl.CLAMP_TO_EDGE);
      for (const k of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, k, gl.LINEAR);
      return tex;
    }
    /** A computer that cannot follow (under 24 pictures a second for 3 s) draws smaller ones from then on. */
    pace(dt) {
      if (this.wide === NARROW || dt <= 0 || dt >= .1) return; // .1: hidden, or just back
      this.slow = Math.max(0, (this.slow || 0) + (dt > 1 / 24 ? dt : -dt));
      if (this.slow > 3) { this.wide = NARROW; this.resize(); }
    }
    resize() { // 1080p at most
      const gl = this.gl, s = Math.min(1, (this.wide || WIDE) / Math.max(innerWidth, innerHeight, 1));
      this.canvas.width = Math.max(1, Math.round(innerWidth * s));
      this.canvas.height = Math.max(1, Math.round(innerHeight * s));
      for (const b of this.buffers) {
        gl.bindTexture(gl.TEXTURE_2D, b.tex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, this.canvas.width, this.canvas.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
        gl.bindFramebuffer(gl.FRAMEBUFFER, b.fb);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, b.tex, 0);
      }
    }
    picture(source) {
      const gl = this.gl;
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, this.src);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, source);
    }
    draw({ style, size, view, spectrum, ...values }) {
      const gl = this.gl, { width, height } = this.canvas, from = this.buffers[this.turn], to = this.buffers[this.turn = 1 - this.turn];
      gl.activeTexture(gl.TEXTURE2);
      gl.bindTexture(gl.TEXTURE_2D, this.spec);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, 64, 1, 0, gl.RED, gl.UNSIGNED_BYTE, spectrum);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, this.src);
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, from.tex);
      gl.viewport(0, 0, width, height);
      gl.useProgram(this.main.p);
      gl.bindFramebuffer(gl.FRAMEBUFFER, to.fb);
      ["src", "prev", "spec"].forEach((name, i) => gl.uniform1i(this.main.u(name), i));
      gl.uniform1i(this.main.u("style"), style);
      gl.uniform2f(this.main.u("res"), width, height);
      gl.uniform2f(this.main.u("size"), ...size);
      gl.uniform3f(this.main.u("view"), ...view);
      for (const name in values) gl.uniform1f(this.main.u(name), values[name]);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      gl.useProgram(this.finish.p);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.bindTexture(gl.TEXTURE_2D, to.tex);
      gl.uniform1i(this.finish.u("img"), 1);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }
  }

  // ---- the clip: two videos on the same file, one shown, one waiting ---------
  const small = (w, h) => Object.assign(document.createElement("canvas"), { width: w, height: h }).getContext("2d", { willReadFrequently: true });
  class Reel {
    constructor(url, guide = null) {
      this.guide = guide; // where the shots are, told by another screen
      this.live = 0;
      this.ready = false;
      this.bars = 1; // black bars of the picture, as a part of its height
      this.gains = [1, 1]; // of the shot in each video
      this.closed = false;
      this.probe = small(16, 90);
      this.videos = [0, 1].map(() => Object.assign(document.createElement("video"), { muted: true, playsInline: true, loop: true, preload: "auto", src: url }));
    }
    async open() {
      await Promise.all(this.videos.map((v) => new Promise((ok, no) => {
        if (v.readyState >= 2) ok();
        v.addEventListener("loadeddata", ok, { once: true });
        v.addEventListener("error", () => no(new Error("clip unreadable")), { once: true });
      })));
      await this.prepare();
      this.cut();
      return this;
    }
    get video() { return this.videos[this.live]; }
    async prepare() {
      this.ready = false;
      const v = this.videos[1 - this.live], told = this.guide?.();
      for (let tries = 0; tries < (told != null ? 1 : 6); tries++) { // a dark shot: look for another one
        const seeked = new Promise((ok) => v.addEventListener("seeked", ok, { once: true }));
        v.currentTime = told ?? Math.min(8, v.duration / 4) + Math.random() * Math.max(1, v.duration - 24); // no opening title, no credits
        await seeked;
        if (this.closed) return;
        if (!this._dark(v)) break;
      }
      this.gains[1 - this.live] = this.gain;
      this.next = v.currentTime;
      this.ready = true;
      this.onReady?.();
    }
    _dark(v) {
      this.probe.drawImage(v, 0, 0, 16, 90);
      const d = this.probe.getImageData(0, 0, 16, 90).data;
      let sum = 0;
      for (let i = 0; i < d.length; i += 4) sum += d[i] + d[i + 1] + d[i + 2];
      const black = (y) => { for (let i = y * 64; i < y * 64 + 64; i += 4) if (d[i] + d[i + 1] + d[i + 2] > 60) return false; return true; };
      let n = 0;
      while (n < 30 && black(n) && black(89 - n)) n++;
      if (n < 30) this.bars = Math.min(this.bars, n ? (n + 1) / 90 : 0);
      const light = sum / ((90 - 2 * n) / 90 * d.length / 4 * 765); // without the black bars
      this.gain = Math.max(1, Math.min(MAX_GAIN, Math.log(1 - LIGHT) / Math.log(1 - Math.min(.9, Math.max(.01, light)))));
      return sum / (d.length / 4 * 765) < 0.08;
    }
    cut() {
      if (!this.ready) return false;
      const old = this.video;
      this.live = 1 - this.live;
      this.video.play().catch(() => {});
      old.pause();
      if (!this.guide) this.prepare(); // else, when the next shot is told
      return true;
    }
    play(on) {
      if (on && this.video.paused) this.video.play().catch(() => {});
      else if (!on && !this.video.paused) this.video.pause();
    }
    close() {
      this.closed = true;
      for (const v of this.videos) { v.pause(); v.removeAttribute("src"); v.load(); }
    }
  }

  // ---- what is shown ------------------------------------------------------
  let on = false, painter = null, broken = false, box, canvas;
  let shown = null;  // {key, reel} or {key, image, size}
  let track, wantedKey = null, style = 0, turn = Math.floor(Math.random() * TURNS);
  let bass = 0, calm = 0, slow = 0, hit = 0, seed = Math.random(), lastCut = 0, last = 0, drawn = 0, view = [.5, .5, 1], bigTimer;
  let cuts = 0, guide = null, plans = [], current = null, hidden = false; // cuts made; the last order followed; the cuts to come and the last one done
  let clock = null; // the time shown here, on the clock of all the screens; without it the cuts are made as the kicks come
  let tell = () => {}; // gives this screen's choices to the others
  const spectrum = new Uint8Array(64);
  const files = new Map(); // clip id -> Promise of a local address: free to move in, without the network

  function clipFile(id) {
    if (!files.has(id)) {
      const got = fetch("/api/clip/" + id).then((r) => { if (!r.ok) throw new Error("clip " + r.status); return r.blob(); }).then((b) => URL.createObjectURL(b));
      got.catch(() => files.delete(id));
      files.set(id, got);
    }
    return files.get(id);
  }
  function forget(keep) {
    for (const [id, got] of files) if (!keep.includes(id)) { files.delete(id); got.then((url) => URL.revokeObjectURL(url), () => {}); }
  }

  function loadImage(url) {
    return new Promise((ok, no) => {
      const img = new Image();
      img.crossOrigin = "anonymous"; // without it WebGL may not read the picture
      img.onload = () => ok(img);
      img.onerror = () => no(new Error("cover unreadable"));
      img.src = url;
    });
  }

  function show(next) {
    if (shown && shown.reel) shown.reel.close();
    shown = next;
    drawn = 0;
    box.classList.toggle("clip", !!next.reel); // its title leaves after the start, as over the films
    if (next.image) painter.picture(next.image);
    if (next.reel) next.reel.onReady = announce;
    lastCut = 0; // a new shot at once
    current = null;
    plans = plans.filter((p) => p.track === track);
    if (guide) { if (guide.track === track && !plans.some((p) => p.cut === guide.cut)) plans.push(guide); }
    else {
      plans = [];
      current = { track, cut: ++cuts, at: clock ? clock() : 0, pos: next.reel ? next.reel.video.currentTime : null, seed, view };
      announce();
    }
  }

  async function want(key, load) {
    if (wantedKey === key) return;
    wantedKey = key;
    try {
      const next = await load();
      if (wantedKey === key && on && painter) show({ key, ...next });
      else if (next.reel) next.reel.close();
    } catch (e) {
      console.warn(e);
      if (wantedKey === key) wantedKey = null; // tried again with the next state
    }
  }
  const cover = (t) => want("cover " + (t ? t.id : ""), async () => {
    const image = await (t && t.image ? loadImage(t.image) : Promise.reject()).catch(() => loadImage("/static/icon-512.png"));
    return { image, size: [image.naturalWidth || 512, image.naturalHeight || 512] };
  });

  function update(s) {
    if (!on || !painter) return;
    const t = s.now_playing, id = t ? t.id : null;
    if (id !== track) {
      track = id;
      turn = (turn + 1) % TURNS;
      box.classList.add("big");
      clearTimeout(bigTimer);
      bigTimer = setTimeout(() => box.classList.remove("big"), BIG_TITLE_MS);
    }
    box.querySelector(".title").textContent = t ? t.title : "Pauliste";
    box.querySelector(".artist").textContent = t ? t.artist : tr("Scanne le code pour ajouter le premier titre");
    const fixed = STYLES.indexOf(s.visualizer.style);
    style = fixed >= 0 ? fixed : turn;
    (s.clips || []).forEach((clip) => clipFile(clip).catch(() => {})); // the next one too: ready when its turn comes
    if (s.clip) {
      if (!shown || !String(shown.key).endsWith(" " + id)) if (wantedKey !== "clip " + id) cover(t); // while the clip loads
      clipFile(s.clip).then((url) => { if (track === id) want("clip " + id, async () => ({ reel: await new Reel(url, guide && wanted).open() })); }, () => {});
    } else if (wantedKey !== "clip " + id) cover(t);
    forget(s.clips || []);
  }

  function listen(viz, dt) { // the same bars as the themes; a kick is the bass well above its usual level
    let low = 0;
    const n = viz.target.length, k = Math.max(1, Math.round(n / 8));
    for (let i = 0; i < k; i++) low += viz.target[i] / k;
    const kick = low - slow;
    slow += kick * Math.min(1, dt * 3);
    bass += (Math.min(1, Math.max(0, kick * 5)) - bass) * Math.min(1, dt * 18);
    calm += (bass - calm) * Math.min(1, dt * (bass > calm ? 4 : 1.5)); // breathes, where bass strikes
    const wide = bands(viz.levels, 64);
    for (let i = 0; i < 64; i++) spectrum[i] = Math.max(0, Math.min(255, wide[i] * 255));
    return kick > KICK;
  }

  function draw(viz, ms) {
    if (!painter || !shown) return;
    const now = ms / 1000, dt = Math.min(.1, now - last);
    last = now;
    if (shown.reel && !document.hidden) painter.pace(dt);
    const kick = listen(viz, dt), reel = shown.reel, since = now - lastCut;
    const moving = viz.playing && !(state && state.paused_at != null);
    hit *= Math.exp(-dt * 5);
    if (guide) wait();
    if (clock) { if (moving) follow(); }
    else if (moving && (since > MAX_CUT_S || (kick && since > MIN_CUT_S * (style === 1 ? 2.5 : 1)))) {
      if (!reel || reel.cut()) {
        seed = Math.random();
        hit = lastCut ? 1 : 0;
        lastCut = now;
        const z = .45 + Math.random() * .45; // a cover: another part of it
        view = reel ? [.5, .5, 1] : [z / 2 + Math.random() * (1 - z), z / 2 + Math.random() * (1 - z), z];
      }
    }
    const due = now - drawn >= 1 / FPS - .004; // as many pictures as the films; the cuts stay on time
    if (due) drawn = now;
    let size = shown.size, bars = 0;
    if (reel) {
      reel.play(moving);
      const v = reel.video;
      if (due && v.readyState >= 2) painter.picture(v);
      bars = reel.bars > .3 ? 0 : reel.bars;
      size = [v.videoWidth || 16, (v.videoHeight || 9) * (1 - 2 * bars)];
    } else if (moving) view[2] *= 1 - .02 * dt; // slowly closer
    if (due && !hidden) painter.draw({ style, size, view, spectrum, bars, gain: reel ? reel.gains[reel.live] : 1, t: now % 3600, bass: style === 1 ? calm : bass, energy: viz.energy, hit, seed });
  }

  // ---- cuts planned ahead, on the clock of all the screens: one decides, each does them at its own time ----
  /** The next shot, at that time of the shared clock. False when it cannot be now. */
  function plan(at) {
    if (!shown || guide || plans.length) return false;
    const { reel } = shown, z = .45 + Math.random() * .45; // a cover: another part of it
    if (reel && !reel.ready) return false;
    plans.push({ track, cut: ++cuts, at, pos: reel ? reel.next : null, seed: Math.random(),
                 view: reel ? [.5, .5, 1] : [z / 2 + Math.random() * (1 - z), z / 2 + Math.random() * (1 - z), z] });
    announce();
    return true;
  }
  function perform(p, late) {
    const { reel } = shown;
    if (reel && p.pos != null) {
      if (reel.ready && Math.abs(reel.next - p.pos) < .5) {
        reel.cut();
        if (late >= .5) reel.video.currentTime = (p.pos + late) % (reel.video.duration || 1e9);
      }
      else { // arrived in the middle
        const side = reel.live, v = reel.video;
        v.addEventListener("seeked", () => { if (!reel.closed) { reel._dark(v); reel.gains[side] = reel.gain; } }, { once: true });
        v.currentTime = (p.pos + late) % (v.duration || 1e9);
      }
    }
    hit = current && late < .5 ? 1 : 0;
    ({ seed } = current = p);
    view = [...p.view];
  }
  function follow() { // the cuts whose time has come here
    const now = clock(), due = plans.filter((p) => p.track === track && p.at <= now);
    if (due.length) { plans = plans.filter((p) => !due.includes(p)); perform(due.at(-1), now - due.at(-1).at); }
  }
  /** Where the waiting video of a screen that follows must be. */
  function wanted() { return plans.find((p) => p.track === track)?.pos ?? (guide && guide.track === track ? guide.next : null); }
  function wait() {
    const { reel } = shown, pos = wanted();
    style = guide.style;
    if (reel && pos != null && reel.asked !== pos) { reel.asked = pos; reel.prepare(); }
  }
  function announce() {
    if (guide || !shown || !current) return;
    const { reel } = shown;
    tell({ mode: "clip", style, ...(plans.at(-1) || current), next: reel && reel.ready ? reel.next : null });
  }

  function build() {
    canvas = box.querySelector("canvas");
    const fresh = canvas.cloneNode(); // a lost context never comes back on the same canvas
    canvas.replaceWith(fresh);
    canvas = fresh;
    painter = new Painter(canvas);
    canvas.addEventListener("webglcontextlost", () => {
      close();
      setTimeout(() => { if (on) start(); }, 2000);
    });
  }
  function start() {
    try { build(); } catch (e) {
      console.error(e);
      broken = true;
      set(false);
      return;
    }
    if (state) update(state);
  }
  function close() {
    if (shown && shown.reel) shown.reel.close();
    painter = shown = wantedKey = null;
    track = undefined;
    forget([]);
  }

  function set(wanted) {
    wanted = wanted && !broken;
    if (wanted === on) return;
    on = wanted;
    box = document.getElementById("visu");
    box.hidden = !on;
    document.body.classList.toggle("visu", on);
    if (on) start(); else close();
  }

  function obey(order) { // null: this screen decides again
    const changed = !guide !== !order;
    if (order) {
      order = { ...order, at: order.at ?? (clock ? clock() : 0) }; // a page from before the cuts were planned
      cuts = Math.max(cuts, order.cut);
      if (order.cut !== current?.cut && !plans.some((p) => p.cut === order.cut)) plans = [...plans, order].slice(-8);
    } else plans = [];
    guide = order;
    if (changed && shown && shown.reel) shown.reel.guide = order ? wanted : null;
    if (changed && !order && shown && shown.reel && !shown.reel.ready) shown.reel.prepare();
    if (changed && !order) announce();
  }

  addEventListener("resize", () => { if (painter) painter.resize(); });
  return { set, update, draw, obey, announce, plan, set clock(f) { clock = f; }, get pace() { return [MIN_CUT_S * (style === 1 ? 2.5 : 1), MAX_CUT_S]; }, set tell(f) { tell = f; }, set hidden(h) { hidden = h; }, get on() { return on; }, get broken() { return broken; },
           get info() { return { style: STYLES[style], source: shown && shown.key, bars: shown && shown.reel && shown.reel.bars }; } };
})();
