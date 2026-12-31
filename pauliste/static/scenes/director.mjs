/* Decides what the scenes show, on the beat, for every screen: which shot, which effect, and when.
 *
 * No page and no video here: it hears bars and gives orders. An order is a complete picture of what is on
 * and what comes in the next second, so a screen may miss some of them or arrive in the middle.
 * Every time is the server's clock, in seconds, when the thing is to be seen. */

import { Tempo } from "./tempo.mjs";

export const EFFECTS = ["shift", "ghosts", "crowd", "neon", "mirror", "film"];
const FILM = 5, CROWD = 2, MIRROR = 4;
const LASTS = [16, 8, 6, 8, 8, 20]; // beats of each effect
const PER_TRACK = 3, REST = 10, ENOUGH = 60; // films of a track, tracks they rest for, shots wanted among them
const GENTLE = [10, 22, 32]; // a track starts softly: calm, then medium, then everything is allowed (s)
const AHEAD_S = .9, SOON_S = .4, SHORT_S = .8, SPARES = 3;
const WANTED = [.1, .55, .95]; // movement looked for at each level

/** Two scenes of a same film never go together: "name-2" or "name-other" given by `family`, else the id. */
export const family = (f) => f.family || f.id;

/** Shots as objects; calm ones joined when they follow each other; liveliness ranked among all the films. */
export function readFilms(plans) {
  const all = plans.flatMap((f) => f.vif || []).sort((a, b) => a - b);
  const rank = (v) => (all.length ? all.findIndex((x) => x >= v) / all.length : .5);
  return plans.filter((f) => f.shots && f.shots.length).map((f) => {
    const shots = f.shots.map((s, i) => ({ film: f.id, from: s[0], to: s[1], move: s[2] ?? .5, gain: s[3] ?? 1, subject: s[4] ?? .5, live: rank((f.vif || [])[i] ?? .5) }));
    const long = [];
    for (const s of shots) {
      const q = long.at(-1);
      if (q && Math.abs(q.to - s.from) < .03 && q.move === s.move && q.gain === s.gain) q.to = s.to;
      else long.push({ ...s });
    }
    const calm = long.filter((s) => s.live < .45 && s.to - s.from >= 4).reduce((a, s) => a + s.to - s.from, 0);
    return { id: f.id, family: f.family, shots, long, calm };
  });
}

export class Director {
  constructor(films, { random = Math.random, rested = [], remember = () => {} } = {}) {
    this.films = films;
    this.random = random;
    this.rested = rested; // families of the latest tracks
    this.remember = remember;
    this.bad = new Set(); // films that could not be read
    this.ahead = null;    // films of the track after this one
    this.track = null;
    this.version = 0;
    this.keys = 0;
    this.listener = () => {};
  }

  // ---- films of a track -------------------------------------------------
  _pickFilms(calm) {
    const tired = new Set(this.rested.slice(-REST).flat());
    const good = this.films.filter((f) => !this.bad.has(f.id));
    let free = good.filter((f) => !tired.has(family(f)));
    if (new Set(free.map(family)).size < PER_TRACK) free = good; // a small collection does not rest
    let best = [], top = -Infinity;
    for (let k = 0; k < 40 && top < ENOUGH; k++) {
      const set = [];
      for (const f of free.map((f) => [this.random(), f]).sort((a, b) => a[0] - b[0]).map((x) => x[1]))
        if (set.length < PER_TRACK && !set.some((g) => family(g) === family(f))) set.push(f);
      const score = set.reduce((a, f) => a + f.shots.length, 0) - (set.reduce((a, f) => a + f.calm, 0) < calm ? 1000 : 0);
      if (score > top) { best = set; top = score; }
    }
    return best;
  }

  /** A new track. start: when it began; end: when it ends, or null. */
  begin({ id, start, end = null }, now) {
    this.track = id;
    this.start = start;
    this.end = end;
    this.trio = this.ahead && !this.ahead.some((f) => this.bad.has(f.id)) ? this.ahead : this._pickFilms(45);
    this.rested = [...this.rested, this.trio.map(family)].slice(-REST);
    this.remember(this.rested);
    this.ahead = this._pickFilms(45);
    this.tempo = new Tempo();
    this.beat = this.planned = 0;
    this.beatAt = now;
    this.level = 0;
    this.loud = .5; this.max = .3; this.slow = this.bass = this.peak = 0;
    this.heard = now;
    this.seen = [];
    this.accents = [0, 0, 0, 0]; this.strong = 0;
    this.sum = new Array(48).fill(0); this.sums = 0; this.before = null;
    this.effect = FILM; this.effectBeat = 0; this.turns = []; this.seed = this.random();
    this.loop = [0, 0];
    this.pausedAt = null;
    this.spares = [];
    this.events = [];
    this._refill();
    this._cut(now, now, { fade: 0, kick: 0 });
    this._tell();
  }

  // ---- shots --------------------------------------------------------------
  _weighted(list, weight) {
    const w = list.map(weight);
    let r = this.random() * w.reduce((a, b) => a + b, 0), i = 0;
    while (i < list.length - 1 && (r -= w[i]) > 0) i++;
    return list[i];
  }
  _choose() {
    const pool = this.trio.filter((f) => !this.bad.has(f.id)), last = this.seen.at(-1), calm = !this.level;
    if (!pool.length) return null;
    let shot;
    if (calm) { // among all the shots of the films, the quietest and the longest
      const all = pool.flatMap((f) => f.long), fresh = all.filter((s) => !this.seen.some((v) => v.film === s.film && v.from >= s.from - .1 && v.from < s.to));
      shot = this._weighted(fresh.length > 2 ? fresh : all, (s) => (.0005 + (1 - s.live) ** 6) * Math.min(1, (s.to - s.from) / 6) ** 3 * (last && s.film === last.film ? .3 : 1));
    } else {
      const others = pool.filter((f) => !last || f.id !== last.film), from = others.length ? others : pool;
      const film = from[Math.floor(this.random() * from.length)];
      const fresh = film.shots.filter((s) => !this.seen.some((v) => v.film === s.film && v.from === s.from));
      const lasting = (list) => list.filter((s) => s.to - s.from >= 2 * this._unit * this._period + .12); // two beats at least
      const list = [lasting(fresh), lasting(film.shots), fresh, film.shots].find((x) => x.length);
      shot = this._weighted(list, (s) => .01 + (1 - Math.abs(s.move - WANTED[this.level])) ** 3);
    }
    this.seen.push({ film: shot.film, from: shot.from });
    if (this.seen.length > 40) this.seen.shift();
    const pos = shot.from + .04 + this.random() * Math.max(0, shot.to - shot.from - (calm ? 14 : Math.max(2.2, 4 * this._unit * this._period + .3)));
    return { ...shot, key: ++this.keys, pos };
  }
  _refill() {
    const waiting = this.events.filter((e) => !e.done && e.fresh).length;
    while (this.spares.length + waiting < SPARES) {
      const s = this._choose();
      if (!s) return;
      this.spares.push(s);
    }
  }
  get last() { return this.events.at(-1); } // the latest one decided, seen or not
  _left(t) { const s = this.last.shot; return (s.to - s.pos) / s.rate - (t - s.at); } // seconds of picture left at t

  // ---- decisions --------------------------------------------------------
  get _unit() { return this.tempo.bpm > 145 ? 2 : 1; }
  get _period() { return this.tempo.period || .5; }
  get _calmBeats() { return Math.max(8, Math.round((this.heard - this.start < 30 ? 11 : 8) / this._period / 4) * 4); }

  _event(at, more) {
    this.events.push({ effect: this.effect, seed: this.seed, loop: this.loop, kick: 0, fade: 0, shot: this.last?.shot, ...more, at });
    if (this.events.length > 8) this.events.shift();
  }
  _cut(at, now, { fade, kick }) {
    if (!this.spares.length) return false;
    const unfit = (s) => (this.level ? Math.abs(s.move - WANTED[this.level]) : s.live + Math.max(0, 6 - s.to + s.pos) / 6);
    const lasts = [0, 4, 2][this.level] * this._unit * this._period + .06; // a shot too short for its beats would only flash by
    const short = (s) => (this.level ? 3 * Math.max(0, 1 - (s.to - s.pos) / lasts) : 0);
    this.spares.sort((a, b) => unfit(a) + short(a) - unfit(b) - short(b));
    const s = this.spares.shift();
    const rate = this.level ? 1 : Math.min(.6, Math.max(.4, (s.to - s.pos) / (this._calmBeats * this._period + .5)));
    this.seed = this.random();
    this._event(at, { shot: { ...s, at, rate }, seed: this.seed, fade, kick, fresh: true, effect: this.effect });
    this.cutBeat = this.planned;
    return true;
  }
  _raw() { return this.loud > .48 ? 2 : this.loud > .25 ? 1 : 0; }
  _levelAt(t) { const s = t - this.start; return Math.min(this._raw(), s < GENTLE[0] ? 0 : s < GENTLE[1] ? 1 : 2); }

  _turnEffect(m, due) {
    const v = this._unit, lively = this.heard - this.start >= GENTLE[2];
    if (m - this.effectBeat < LASTS[this.effect] * v || !(this.level || due)) return false;
    const fits = (x) => (this.level && lively) || (x !== CROWD && x !== MIRROR);
    this.effectBeat = m;
    if (this.effect !== FILM) this.effect = FILM; // every other time, the plain film
    else {
      if (!this.turns.some(fits)) this.turns.push(...[0, 0, 1, 2, 3, 4].map((x) => [this.random(), x]).sort((a, b) => a[0] - b[0]).map((x) => x[1]));
      this.effect = this.turns.splice(this.turns.findIndex(fits), 1)[0];
    }
    this.seed = this.random();
    return true;
  }

  /** Beat m, expected at time t, about a second from now. */
  _plan(m, t, now) {
    const v = this._unit, p = this._period, since = m - this.cutBeat, left = this._left(t), lively = this.heard - this.start >= GENTLE[2];
    const strong = (m + v) % 4 === this.strong; // a fade that starts here has its middle on a strong beat
    const due = this.level ? since >= [0, 4, 2][this.level] * v || left < p + .05
      : left <= 0 || (strong && since > 2 && (since >= this._calmBeats - 2 || left < (4 + v) * p + .1));
    const turned = this._turnEffect(m, due);
    if (due) {
      const fade = this.level ? 0 : Math.min(.6, v * p), at = this.level || left <= 0 ? t : t + v * p - fade / 2;
      this.loop = [0, 0];
      if (this._cut(at, now, { fade, kick: [0, .6, .9][this.level] })) return true;
    } else if (this.level === 2 && lively && since >= 1 && t > this.loop[1] && this.random() < .2) {
      this.loop = [t, t + v * p]; // the gesture goes back and forth
      this._event(t, {});
      return true;
    }
    if (turned) this._event(t, {});
    return turned;
  }

  _onBeat(t, now) {
    if (this.sums) { // the first beat of the bar: where the chord changes and the bass strikes
      const mean = this.sum.map((x) => x / this.sums);
      const change = this.before ? mean.reduce((a, x, k) => a + Math.abs(x - this.before[k]) / 48, 0) : 0, q = this.beat % 4;
      this.before = mean;
      this.accents[q] = this.accents[q] * .93 + change * 8 + this.peak * .3;
    }
    this.sum.fill(0); this.sums = 0; this.peak = 0;
    const best = this.accents.indexOf(Math.max(...this.accents));
    if (this.accents[best] > this.accents[this.strong] * 1.08) this.strong = best;
    this.beat++;
    this.beatAt = t;
    const level = this._levelAt(t), up = level > this.level;
    if (level !== this.level) { // the music changes: on the next beat every screen can still make, whatever was planned
      const p = this._period, least = Math.max(now + SOON_S, ...this.events.filter((e) => e.fresh && e.at <= now + SOON_S).map((e) => e.at + SHORT_S));
      const beats = Math.max(1, Math.ceil((least - t) / p - .05)), at = t + beats * p;
      this.level = level;
      const undone = this.events.filter((e) => e.at > at - p / 2);
      this.events = this.events.filter((e) => e.at <= at - p / 2);
      this.spares.push(...undone.filter((e) => e.fresh).map((e) => e.shot));
      this.planned = this.beat + beats;
      this.loop = [0, 0];
      if (!level && (this.effect === CROWD || this.effect === MIRROR)) { this.effect = FILM; this.effectBeat = this.beat; }
      this._cut(at, now, { fade: level ? 0 : .5, kick: up && t - this.start >= GENTLE[2] ? 1 : [0, .6, .9][level] });
    }
    const p = this._period, target = this.beat + Math.max(1, Math.ceil(AHEAD_S / p));
    this.planned = Math.max(this.planned, this.beat);
    while (this.planned < target) {
      this.planned++;
      this._plan(this.planned, t + (this.planned - this.beat) * p, now);
    }
  }

  /** Bars of the sound, and when it is heard. now: the same clock, at this instant. */
  hear(bars, t, now = t) {
    if (!this.track || this.pausedAt !== null) return;
    const dt = Math.min(.1, Math.max(0, t - this.heard)), n = bars.length;
    this.heard = t;
    let low = 0, all = 0;
    const k = Math.max(1, Math.round(n / 8));
    for (let i = 0; i < k; i++) low += bars[i] / k;
    for (let i = 0; i < n; i++) all += bars[i] / n;
    this.slow += (low - this.slow) * Math.min(1, dt * 3);
    this.bass += (Math.min(1, Math.max(0, (low - this.slow) * 5)) - this.bass) * Math.min(1, dt * 18);
    this.peak = Math.max(this.peak, this.bass);
    this.max = Math.max(this.max * (1 - dt * .02), all);
    this.loud += (Math.min(1, all / (this.max || 1)) ** 2 - this.loud) * Math.min(1, dt * .8);
    for (let i = 0; i < 48; i++) this.sum[i] += bars[Math.floor(i * n / 48)];
    this.sums++;
    const hit = this.tempo.feed(bars, t) || (!this.tempo.period && t - this.beatAt > 2);
    let news = false;
    for (const e of this.events) if (!e.done && e.at <= now) { e.done = news = true; }
    if (news) this._refill();
    if (hit) this._onBeat(t, now);
    if (news || hit) this._tell();
  }

  pause(on, now) {
    if (!this.track || on === (this.pausedAt !== null)) return;
    if (on) this.pausedAt = now;
    else { // everything that was planned moves by the length of the pause
      const d = now - this.pausedAt;
      this.pausedAt = null;
      const shots = new Map();
      const later = (s) => { if (!shots.has(s.key)) shots.set(s.key, { ...s, at: s.at + d }); return shots.get(s.key); };
      this.events = this.events.map((e) => ({ ...e, at: e.at + d, shot: later(e.shot), loop: e.loop.map((x) => x + d) }));
      this.start += d;
      if (this.end) this.end += d;
      this.heard = this.beatAt = now;
      this.tempo = new Tempo();
      this.beatAt = now;
    }
    this._tell();
  }

  /** The track began, or ends, at another time than thought (the host moved in it). */
  moved(start, end) { this.start = start; this.end = end; }

  /** A film that cannot be read: never asked again. */
  refuse(film) {
    if (this.bad.has(film) || this.films.length - this.bad.size <= 1) return;
    this.bad.add(film);
    if (!this.track) return;
    if (this.trio && this.trio.every((f) => this.bad.has(f.id))) this.trio = this._pickFilms(0);
    this.spares = this.spares.filter((s) => s.film !== film);
    this._refill();
    this._tell();
  }

  get order() {
    const done = this.events.filter((e) => e.done).slice(-1), shot = ({ key, film, pos, to, gain, subject, at, rate }) => ({ key, film, pos: r3(pos), to: r3(to), gain, subject, at, rate });
    return {
      mode: "scenes", version: this.version, track: this.track, start: this.start, end: this.end, paused: this.pausedAt,
      films: this.trio.map((f) => f.id), ahead: this.ahead.map((f) => f.id), level: this.level,
      beat: { n: this.beat, at: this.beatAt, period: this._period },
      events: [...done, ...this.events.filter((e) => !e.done)].map((e) => ({ at: e.at, effect: e.effect, seed: r3(e.seed), loop: e.loop, stutter: [0, 0], kick: e.kick, fade: e.fade, shot: shot(e.shot) })),
      spares: this.spares.map(shot),
    };
  }
  _tell() { if (this.events.length) { this.version++; this.listener(this.order); } }
}
const r3 = (x) => Math.round(x * 1000) / 1000;
