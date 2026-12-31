/* Shows what the orders say: the videos, each waiting on its shot, and the effects.
 * The leading page goes through here like the others: that is what keeps them together. */

const VIDEOS = 5, LAYERS = 20, W = 1280, H = 720, FPS = 30, WIDEST = 1600;
const DRIFT_S = 45; // the cover's colours come and go
const LATE_MS = 10000;

const VS = `#version 300 es
in vec2 p; out vec2 uv; void main() { uv = p * .5 + .5; gl_Position = vec4(p, 0, 1); }`;
const COPY = `#version 300 es
precision highp float; in vec2 uv; out vec4 o; uniform sampler2D src; uniform float ar, gain;
void main() { // to 16:9; heads are kept when the top and bottom are cut
  vec2 q = uv - .5; float a = (16. / 9.) / ar; if (a > 1.) { q.y /= a; q.y += .04 * (1. - 1. / a); } else q.x *= a;
  vec3 v = texture(src, vec2(q.x + .5, .5 - q.y)).rgb; o = vec4(1. - pow(1. - v, vec3(gain)), 1); }`;
const LUM = "float lum(vec3 c) { return dot(c, vec3(.2126, .7152, .0722)); }";
const MAIN = `#version 300 es
precision highp float; precision highp sampler2DArray;
in vec2 uv; out vec4 o; uniform sampler2DArray ring; uniform sampler2D prev; uniform vec2 res;
uniform float head, depth, t, bass, beat, kick, seed, back, subject, fade; uniform int style; uniform vec3 c1, c2, c3;
${LUM}
vec3 layer(vec2 u, float k) { return texture(ring, vec3(u, mod(head - k + ${LAYERS}., ${LAYERS}.))).rgb; }
vec3 pic(vec2 u, float late) { // \`late\` pictures ago; mirrored past the edges
  u = 1. - abs(1. - mod(u, 2.)); float r = clamp(late + back, 0., depth), a = floor(r); return mix(layer(u, a), layer(u, min(a + 1., depth)), r - a); }
vec2 fit(vec2 u, float z) { u -= .5; float a = (res.x / res.y) / (16. / 9.); if (a > 1.) u.y /= a; else u.x *= a; return u * z + .5; }
void main() {
  vec2 c = uv - .5; float trail = 0.; vec3 col;
  if (style == 0) { // shift: colours part on the beat, with an echo
    vec2 q = fit(uv, .96 - .05 * bass - .09 * kick), s = c * (.010 * bass + .05 * kick);
    col = vec3(pic(q + s, 0.).r, pic(q, 0.).g, pic(q - s, 0.).b) * 1.08;
    col = max(col, texture(prev, .5 + c * .970).rgb * .72 * kick);
  } else if (style == 1) { // ghosts: the film stays sharp, the light of the dancers lingers
    vec2 q = fit(uv, .955 - .02 * bass); vec3 v = pic(q, 0.); float l = lum(v), m = 0.; col = v;
    float w[3] = float[3](.30, .21, .13);
    for (int i = 0; i < 3; i++) { float d = max(0., lum(pic(q, 6. * float(i + 1))) - l - .05); m = max(m, d); col += mix(c2, c3, .55) * d * w[i]; }
    float p = texture(prev, .5 + c * .9970).a * .964 - .002; trail = max(min(1., m * .9), p); col += mix(c1, c2, .6) * max(0., p - m) * .16;
  } else if (style == 2) { // crowd: a mosaic, each tile later than its neighbour
    float n = seed < .4 ? 2. : 3.; vec2 g = uv * n, i = floor(g), f = fract(g); if (mod(i.x, 2.) > .5) f.x = 1. - f.x;
    vec3 v = pic((f - .5) * (.86 - .10 * kick) + .5, length(i - (n - 1.) * .5) * 4.5);
    float lit = 1. - min(1., abs(i.x + n * i.y - mod(floor(beat), n * n))); col = v * 1.1 * (.82 + .5 * lit * (1. - fract(beat)));
  } else if (style == 3) { // neon: a line of light on the outlines that move
    vec2 q = fit(uv, .955 - .02 * bass), d = vec2(2.2 / 640., 2.2 / 360.);
    float a = lum(pic(q + d * vec2(-1, -1), 0.)), b = lum(pic(q + d * vec2(1, -1), 0.)), e = lum(pic(q + d * vec2(-1, 1), 0.)), f = lum(pic(q + d * vec2(1, 1), 0.));
    vec3 v = pic(q, 0.); float l = lum(v), m = smoothstep(.05, .30, abs(lum(pic(q, 4.)) - l)), line = smoothstep(.12, .85, length(vec2(b + f - a - e, e + f - a - b))) * m;
    vec3 k = mix(c2, c3, smoothstep(.1, .9, uv.y + .2 * sin(t * .4 + uv.x * 3.))); col = v * .88 + k * line * (.34 + .16 * bass);
    float p = texture(prev, .5 + c * .9950).a * .960 - .002; trail = max(line, p); col += mix(c1, c2, .6) * max(0., p - line) * .20;
  } else if (style == 4) { // mirror: each half frames the dancers widely
    vec2 q = fit(uv, 1.) - .5; float w = .66 - .015 * bass - .02 * kick, x0 = clamp(subject - w * .5 + .03 * sin(t * .3), 0., 1. - w);
    float x = abs(q.x) * 2.; vec2 m = vec2(seed < .5 ? x0 + x * w : x0 + (1. - x) * w, .5 + q.y * w * 2.);
    float edge = smoothstep(.0, .16, max(-m.y, m.y - 1.)), s = .004 * bass + .014 * kick;
    col = vec3(pic(m + vec2(s, 0.), 0.).r, pic(m, 0.).g, pic(m - vec2(s, 0.), 0.).b) * 1.08 * (1. - .88 * edge);
  } else { // film: almost as it is, breathing with the bass
    vec3 v = pic(fit(uv, .965 - .018 * bass - .02 * kick), 0.); col = mix(v, v * v * (3. - 2. * v), .22) * 1.04;
  }
  col = mix(col, texture(prev, uv).rgb, fade);
  o = vec4(clamp(col, 0., 1.), clamp(trail, 0., 1.));
}`;
// The cover's colours, laid once at the very end: the same strength whatever the effect.
const LAST = `#version 300 es
precision highp float; in vec2 uv; out vec4 o; uniform sampler2D img; uniform float t, kick, tint; uniform vec3 c1, c2, c3;
${LUM}
float pale() { return smoothstep(.42, .72, lum(c2)); } // cyan, green and yellow colour without washing out
vec3 colours(float l) {
  l = min(l, 1.); vec3 p = l < .5 ? mix(c1 * .10, c2, smoothstep(.02, .5, l)) : mix(c2, c3, smoothstep(.5, .95, l));
  p = mix(p, vec3(1), pale() * .7 * smoothstep(.65, 1., l)); float y = mix(l, l * l * (3. - 2. * l), .6);
  return mix(p, p * min(1., y / max(lum(p), .001)), pale()); }
void main() {
  vec2 q = uv - .5; vec3 c = texture(img, uv).rgb; c = mix(c, colours(lum(c)), tint);
  float g = fract(sin(dot(uv * vec2(913., 517.) + fract(t) * 9., vec2(12.9898, 78.233))) * 43758.5453) - .5;
  o = vec4(c * (1. - .85 * dot(q, q)) + g * .055 + kick * .05, 1); }`;

const smooth = (x) => { x = Math.min(1, Math.max(0, x)); return x * x * (3 - 2 * x); };

class Painter {
  constructor(canvas) {
    const gl = this.gl = canvas.getContext("webgl2", { alpha: false, antialias: false });
    if (!gl) throw new Error("no webgl2");
    this.canvas = canvas;
    [this.copy, this.main, this.last] = [COPY, MAIN, LAST].map((s) => this._program(s));
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    this.src = this._texture(gl.TEXTURE_2D);
    this.ring = this._texture(gl.TEXTURE_2D_ARRAY);
    gl.texStorage3D(gl.TEXTURE_2D_ARRAY, 1, gl.RGBA8, W, H, LAYERS);
    this.ringFb = gl.createFramebuffer();
    this.buffers = [0, 1].map(() => ({ tex: this._texture(gl.TEXTURE_2D), fb: gl.createFramebuffer() }));
    this.turn = this.head = this.depth = 0;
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
  _texture(kind) {
    const gl = this.gl, tex = gl.createTexture();
    gl.bindTexture(kind, tex);
    for (const k of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(kind, k, gl.CLAMP_TO_EDGE);
    for (const k of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(kind, k, gl.LINEAR);
    return tex;
  }
  resize() {
    const gl = this.gl, s = Math.min(1, WIDEST / Math.max(innerWidth, 1));
    this.canvas.width = Math.max(1, Math.round(innerWidth * s));
    this.canvas.height = Math.max(1, Math.round(innerHeight * s));
    gl.activeTexture(gl.TEXTURE0);
    for (const b of this.buffers) {
      gl.bindTexture(gl.TEXTURE_2D, b.tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, this.canvas.width, this.canvas.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.bindFramebuffer(gl.FRAMEBUFFER, b.fb);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, b.tex, 0);
    }
  }
  /** One more picture of the video; the latest ones are kept for the echoes. */
  picture(video, gain, first) {
    const gl = this.gl;
    this.head = (this.head + 1) % LAYERS;
    this.depth = first ? 0 : Math.min(LAYERS - 2, this.depth + 1);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, this.src);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, video);
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.ringFb);
    gl.framebufferTextureLayer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, this.ring, 0, this.head);
    gl.viewport(0, 0, W, H);
    gl.useProgram(this.copy.p);
    gl.uniform1i(this.copy.u("src"), 0);
    gl.uniform1f(this.copy.u("gain"), gain);
    gl.uniform1f(this.copy.u("ar"), video.videoWidth / video.videoHeight);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
  draw(style, colours, tint, values) {
    const gl = this.gl, { width, height } = this.canvas, from = this.buffers[this.turn], to = this.buffers[this.turn = 1 - this.turn];
    const paint = (prog) => ["c1", "c2", "c3"].forEach((n, i) => gl.uniform3f(prog.u(n), ...colours[i]));
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D_ARRAY, this.ring);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, from.tex);
    gl.useProgram(this.main.p);
    gl.bindFramebuffer(gl.FRAMEBUFFER, to.fb);
    gl.viewport(0, 0, width, height);
    gl.uniform1i(this.main.u("ring"), 0);
    gl.uniform1i(this.main.u("prev"), 1);
    gl.uniform1i(this.main.u("style"), style);
    gl.uniform2f(this.main.u("res"), width, height);
    paint(this.main);
    for (const [k, v] of Object.entries({ ...values, head: this.head, depth: this.depth })) gl.uniform1f(this.main.u(k), v);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    gl.useProgram(this.last.p);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.bindTexture(gl.TEXTURE_2D, to.tex);
    gl.uniform1i(this.last.u("img"), 1);
    gl.uniform1f(this.last.u("t"), values.t % 100);
    gl.uniform1f(this.last.u("kick"), values.kick);
    gl.uniform1f(this.last.u("tint"), tint);
    paint(this.last);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
}

export class Stage {
  /** films: where a film is read. onBad(film): it could not be. */
  constructor(canvas, films, { onBad = () => {} } = {}) {
    this.canvas = canvas;
    this.films = films;
    this.onBad = onBad;
    this.painter = new Painter(canvas);
    this.videos = Array.from({ length: VIDEOS }, () => {
      const v = Object.assign(document.createElement("video"), { muted: true, playsInline: true, preload: "auto" });
      return { v, film: "", shot: null, ready: false, turn: 0 };
    });
    films.inUse = (id) => this.videos.some((x) => x.film === id);
    this.order = null;
    this.shown = null;    // the video on screen
    this.kick = this.bass = this.opacity = 0;
    this.colours = [[.1, .1, .5], [1, .25, .35], [1, .9, .6]];
    this.goal = this.colours.map((c) => [...c]);
    this.drawn = this.checked = 0;
    this.fade = null;
    this.cuts = []; // when the latest cuts were seen: {key, at, seen}
    this._resize = () => this.painter.resize();
    addEventListener("resize", this._resize);
  }

  apply(order) {
    if (!this.order || order.track !== this.order.track) this.since = null;
    // An order only tells what is to come and the last cut made: a screen that shows late still has older ones to do.
    const late = (this.order?.events || []).filter((e) => e.at < order.events[0].at && e.at > (this.event?.at ?? -Infinity)).slice(-6);
    this.order = order = { ...order, events: [...late, ...order.events] };
    const needed = new Map([...order.events.map((e) => e.shot), ...order.spares].map((s) => [s.key, s]));
    for (const x of this.videos) if (x.shot && needed.has(x.shot.key)) { x.shot = needed.get(x.shot.key); needed.delete(x.shot.key); x.keep = true; } else x.keep = x === this.shown;
    for (const shot of needed.values()) {
      const free = this.videos.filter((x) => !x.keep), x = free.find((y) => y.film === shot.film) || free[0];
      if (!x) break; // the next order will ask again
      x.keep = true;
      this._load(x, shot);
    }
  }

  async _load(x, shot) {
    const turn = ++x.turn, { v } = x, wait = (name) => new Promise((ok, no) => {
      const end = (f) => () => { clearTimeout(late); v.removeEventListener(name, yes); v.removeEventListener("error", bad); f(); };
      const yes = end(ok), bad = end(() => no(new Error("unreadable"))), late = setTimeout(bad, LATE_MS);
      v.addEventListener(name, yes);
      v.addEventListener("error", bad);
    });
    x.shot = shot;
    x.ready = false;
    v.pause();
    try {
      if (x.film !== shot.film) { x.film = shot.film; const loaded = wait("loadeddata"); v.src = this.films.url(shot.film); await loaded; }
      if (turn !== x.turn) return;
      const there = wait("seeked");
      v.currentTime = this._place(x.shot, this.clock?.() ?? 0); // already on, for a screen that arrives late
      await there;
      if (turn === x.turn) x.ready = true;
    } catch {
      if (turn !== x.turn) return;
      x.film = "";
      x.shot = null;
      this.onBad(shot.film);
    }
  }

  /** Where the video of a shot should be. */
  _place(s, now) { return Math.min(s.to - .04, s.pos + (s.at ? Math.max(0, now - s.at) * s.rate : 0)); }

  _follow(event, now) {
    const paused = this.order.paused !== null, t = paused ? this.order.paused : now;
    let x = this.videos.find((y) => y.shot && y.shot.key === event.shot.key);
    if (x !== this.shown) {
      if (!x || !x.ready) { // not there yet: another one waiting, rather than a frozen picture
        const other = !this.shown || now - event.at > .4 ? this.videos.find((y) => y.ready && y !== this.shown && y.shot && y !== x) : null;
        if (!other || this.standIn === event) return false;
        this.standIn = event;
        x = other;
        x.shot = { ...x.shot, at: now, rate: event.shot.rate };
      }
      if (this.shown) this.shown.v.pause();
      this.shown = x;
      this.fresh = true;
      if (Math.abs(x.v.currentTime - this._place(x.shot, t)) > .12) x.v.currentTime = this._place(x.shot, t);
      x.v.playbackRate = x.shot.rate;
      if (event.fade && this.since !== null) this.fade = { from: now, last: event.fade, rest: 1 };
      this.cuts.push({ key: event.shot.key, at: event.at, seen: now });
      if (this.cuts.length > 200) this.cuts.shift();
      this.since ??= now;
    }
    const { v, shot } = this.shown, over = v.currentTime >= shot.to - .06;
    if (paused || over) { if (!v.paused) v.pause(); }
    else {
      if (v.paused) v.play().catch(() => {});
      if (now - this.checked > .5 && !v.seeking) { // small gaps are caught up unseen, big ones at once
        this.checked = now;
        const gap = this._place(shot, now) - v.currentTime;
        if (Math.abs(gap) > .4) v.currentTime = this._place(shot, now);
        else v.playbackRate = shot.rate * (Math.abs(gap) > .02 ? 1 + Math.max(-.12, Math.min(.12, gap * .8)) : 1);
      }
    }
    return true;
  }

  /** now: the server's clock for this screen, its own offset included. bars: the sound of this instant. */
  frame(now, bars, dt) {
    const o = this.order;
    if (!o) return;
    this._listen(bars, dt);
    this.kick *= Math.exp(-dt * 6);
    const clock = o.paused !== null ? Math.min(now, o.paused) : now; // nothing planned happens during a pause
    const event = o.events.filter((e) => e.at <= clock).at(-1) || (this.shown && this.event) || o.events[0];
    if (event !== this.event && (!this.event || event.at !== this.event.at || event.effect !== this.event.effect)) { if (event.kick) this.kick = event.kick; }
    this.event = event;
    this._follow(event, now);
    if (!this.shown || now - this.drawn < 1 / FPS - .004) return;
    const gap = Math.min(.2, now - this.drawn);
    this.drawn = now;
    const period = o.beat.period || .5, beat = o.beat.n + (now - o.beat.at) / period, phase = beat - Math.floor(beat);
    const loop = now >= event.loop[0] && now < event.loop[1] && this.painter.depth > 6;
    const { v, shot } = this.shown;
    if (!loop && v.readyState >= 2) { this.painter.picture(v, shot.gain, this.fresh); this.fresh = false; }
    this.goal.forEach((c, i) => c.forEach((x, k) => { this.colours[i][k] += (x - this.colours[i][k]) * (1 - Math.exp(-gap / 1.5)); }));
    const [r, g, b] = this.colours[1], bright = .2126 * r + .7152 * g + .0722 * b;
    const tint = (.12 + .36 * (.5 + .5 * Math.cos(2 * Math.PI * now / DRIFT_S))) * (1 - .25 * Math.min(1, Math.max(0, (bright - .42) / .3)));
    let fade = o.level ? 0 : .45;
    if (this.fade) { // what is left of the picture before
      const rest = 1 - smooth((now - this.fade.from) / this.fade.last);
      fade = Math.max(fade, rest / this.fade.rest);
      this.fade.rest = rest;
      if (rest <= .001) this.fade = null;
    }
    this.painter.draw(event.effect, this.colours, tint, { t: now % 3600, bass: this.bass * (o.level ? 1 : .3), beat, kick: this.kick, seed: event.seed,
      back: loop ? (1 - Math.abs(1 - 2 * phase)) * Math.min(this.painter.depth - 1, period * .5 * FPS) : 0, subject: shot.subject, fade });
    this._veil(now, gap);
  }

  _veil(now, gap) { // from black, and back to it at the end of the track
    const { end } = this.order, goal = Math.min(smooth((now - this.since) / 2.5), end ? smooth((end - now) / 3) : 1);
    this.opacity = Math.max(goal, this.opacity - gap / .4);
    if (this.canvas.style.opacity !== String(this.opacity)) this.canvas.style.opacity = this.opacity;
  }
  _listen(bars, dt) {
    let low = 0;
    const k = Math.max(1, Math.round(bars.length / 8));
    for (let i = 0; i < k; i++) low += bars[i] / k;
    this.slow = (this.slow ?? low) + (low - (this.slow ?? low)) * Math.min(1, dt * 3);
    this.bass += (Math.min(1, Math.max(0, (low - this.slow) * 5)) - this.bass) * Math.min(1, dt * 18);
  }

  close() {
    removeEventListener("resize", this._resize);
    for (const x of this.videos) { x.turn++; x.v.pause(); x.v.removeAttribute("src"); x.v.load(); }
    this.painter.gl.getExtension("WEBGL_lose_context")?.loseContext();
  }
}

/** Three colours of a cover: its second one for the shadows, its first, and a pale neighbour for the light. */
export function coverColours(image) {
  const k = Object.assign(document.createElement("canvas"), { width: 40, height: 40 }).getContext("2d");
  k.drawImage(image, 0, 0, 40, 40);
  const d = k.getImageData(0, 0, 40, 40).data, hues = Array.from({ length: 12 }, () => [0, 0]);
  for (let i = 0; i < d.length; i += 4) {
    const [r, g, b] = [d[i] / 255, d[i + 1] / 255, d[i + 2] / 255], hi = Math.max(r, g, b), s = hi - Math.min(r, g, b);
    if (s < .12) continue;
    const h = hi === r ? ((g - b) / s + 6) % 6 : hi === g ? (b - r) / s + 2 : (r - g) / s + 4, q = hues[Math.floor(h * 2) % 12];
    q[0] += h * s * hi;
    q[1] += s * hi;
  }
  const far = (a, b) => Math.min(Math.abs(a - b), 6 - Math.abs(a - b));
  const best = hues.map(([h, w]) => ({ h: w ? h / w : 0, w })).sort((a, b) => b.w - a.w), h1 = best[0].w > 4 ? best[0].h : .2;
  const other = best.find((x) => x.w > best[0].w * .12 && far(x.h, h1) > .9), h2 = other ? other.h : (h1 + 2.6) % 6;
  const rgb = (h, s, v) => [5, 3, 1].map((n) => { const q = (n + h) % 6; return v - v * s * Math.max(0, Math.min(q, 4 - q, 1)); });
  return [rgb(h2, .9, .85), rgb(h1, .88, 1), rgb((h1 + .75) % 6, .42, 1)];
}
