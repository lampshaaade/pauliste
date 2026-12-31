/* Finds the tempo and the beats of a sound from its bars alone (48 bands, 0 to 1). */

const RATE = 60, KEPT = 480; // steps per second, steps remembered (8 s)
const FAST = 145; // beats per minute; faster, the tempo may be twice the real one

export class Tempo {
  constructor() {
    this.steps = new Float32Array(KEPT);
    this.n = 0;
    this.before = null;
    this.t0 = null;
    this.period = 0; // seconds, 0 until known
    this.next = 0;   // time of the next beat
    this.fitted = 0;
    this.raw = 0;    // the lag found before halving, to stay on the same one
    this.between = .7; // strength of what sounds between the beats of a fast tempo
    this.halved = false;
  }
  get bpm() { return this.period ? 60 / this.period : 0; }

  /** Bars heard at time t (s). True on a beat. */
  feed(bars, t) {
    let rise = 0;
    if (this.before) for (let i = 0; i < bars.length; i++) rise += Math.max(0, bars[i] - this.before[i]) * (i < 10 ? 2.5 : 1);
    this.before = Float32Array.from(bars);
    if (this.t0 === null) { this.t0 = t; this.fitted = t; }
    const step = Math.floor((t - this.t0) * RATE);
    if (step - this.n > KEPT) { this.steps.fill(0); this.n = step; }
    while (this.n < step) { this.n++; this.steps[this.n % KEPT] = 0; }
    this.steps[this.n % KEPT] = Math.max(this.steps[this.n % KEPT], rise);
    if (t - this.fitted > .5 && this.n > RATE * 3) { this.fitted = t; this._fit(t); }
    if (!this.period || t < this.next) return false;
    if (t - this.next > this.period * 4) this.next = t; // a jump in the track
    this.next += this.period;
    return true;
  }

  _fit(t) {
    const len = Math.min(this.n, KEPT), x = new Float32Array(len);
    let mean = 0;
    for (let i = 0; i < len; i++) { x[i] = this.steps[(this.n - len + 1 + i + KEPT * 4) % KEPT]; mean += x[i] / len; }
    const y = x.map((_, i) => {
      let s = 0, w = 0;
      for (let k = -2; k <= 2; k++) if (x[i + k] !== undefined) { const g = 3 - Math.abs(k); s += x[i + k] * g; w += g; }
      return Math.max(0, s / w - mean);
    });
    const at = (lag) => { // likeness of the sound with itself, `lag` steps later
      const a = Math.floor(lag), f = lag - a, m = len - a - 1;
      let s = 0;
      for (let i = 0; i < m; i++) s += y[i] * (y[i + a] * (1 - f) + y[i + a + 1] * f);
      return s / m;
    };
    let best = 0, lag = 0;
    for (let bpm = 70; bpm <= 180; bpm += .5) {
      const l = RATE * 60 / bpm, near = this.raw && Math.abs(l / this.raw - 1) < .04 ? 1.25 : 1;
      const v = (at(l) + .6 * at(2 * l) + .4 * at(4 * l)) * Math.exp(-.5 * (Math.log2(bpm / 122) / .55) ** 2) * near;
      if (v > best) { best = v; lag = l; }
    }
    if (!lag) return;
    this.raw = lag;
    // A really fast track still has something between its beats; without it, a slow one was counted twice.
    if (RATE * 60 / lag > FAST) {
      this.between += (Math.max(0, Math.min(1, at(lag / 2) / (at(lag) || 1e-9))) - this.between) * .12;
      if (this.between < .6) this.halved = true; else if (this.between > .75) this.halved = false;
      if (this.halved) lag *= 2;
    }
    let top = -1, off = 0; // where the beats fall, from the latest
    for (let o = 0; o < lag; o += .5) {
      let s = 0;
      for (let p = len - 1 - o, w = 1; p >= 0; p -= lag, w *= .93) s += (y[Math.round(p)] || 0) * w;
      if (s > top) { top = s; off = o; }
    }
    const period = lag / RATE;
    let next = this.t0 + (this.n - off) / RATE;
    while (next <= t) next += period;
    if (this.period && Math.abs(period / this.period - 1) < .04) { // already on it: corrected gently
      this.period += (period - this.period) * .3;
      const unit = this.halved ? this.period / 2 : this.period;
      let d = next - this.next;
      d -= Math.round(d / unit) * unit;
      this.next += d * .35;
    } else { this.period = period; this.next = next; }
  }
}
