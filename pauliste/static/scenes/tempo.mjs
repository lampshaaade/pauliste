/* Finds the tempo and the beats of a sound from its bars alone (48 bands, 0 to 1). */

const RATE = 60, KEPT = 480; // steps per second, steps remembered (8 s)
const LOW = 8; // bands of the bass and the kick
const SLOWEST = 50, FASTEST = 180, USUAL = 100, SPREAD = .7; // beats per minute, and octaves around the usual tempo
const TURNS = [[1, 1], [2, .6], [4, 1.4]]; // a tempo is also heard two and four beats later: [beats, weight]
const SMOOTH = .05; // of each new look at the last seconds in what is known of the track (one every half second)

export class Tempo {
  constructor() {
    this.steps = new Float32Array(KEPT);
    this.lows = new Float32Array(KEPT);
    this.n = 0;
    this.before = null;
    this.t0 = null;
    this.period = 0; // seconds, 0 until known
    this.next = 0;   // time of the next beat
    this.fitted = 0;
    this.alike = new Float64Array(KEPT); // likeness of the sound with itself, by steps of delay, over the last 10 s or so
    this.looks = 0;
  }
  get bpm() { return this.period ? 60 / this.period : 0; }

  /** Bars heard at time t (s). True on a beat. */
  feed(bars, t) {
    let rise = 0, low = 0;
    if (this.before && this.before.length !== bars.length) this.before = null; // other bars: nothing to compare
    if (this.before) for (let i = 0; i < bars.length; i++) {
      const up = Math.max(0, bars[i] - this.before[i]);
      rise += up * (i < 10 ? 2.5 : 1);
      if (i < LOW) low += up;
    }
    this.before = Float32Array.from(bars);
    if (this.t0 === null) { this.t0 = t; this.fitted = t; }
    const step = Math.floor((t - this.t0) * RATE);
    if (step - this.n > KEPT) { this.steps.fill(0); this.lows.fill(0); this.n = step; }
    while (this.n < step) { this.n++; this.steps[this.n % KEPT] = this.lows[this.n % KEPT] = 0; }
    this.steps[this.n % KEPT] = Math.max(this.steps[this.n % KEPT], rise);
    this.lows[this.n % KEPT] = Math.max(this.lows[this.n % KEPT], low);
    if (t - this.fitted > .5 && this.n > RATE * 5) { this.fitted = t; this._fit(t); }
    if (!this.period || t < this.next) return false;
    if (t - this.next > this.period * 4) this.next = t; // a jump in the track
    this.next += this.period;
    return true;
  }

  /** The last seconds of a line, smoothed, above their mean. */
  _line(steps) {
    const len = Math.min(this.n, KEPT), x = new Float32Array(len);
    let mean = 0;
    for (let i = 0; i < len; i++) { x[i] = steps[(this.n - len + 1 + i + KEPT * 4) % KEPT]; mean += x[i] / len; }
    return x.map((_, i) => {
      let s = 0, w = 0;
      for (let k = -2; k <= 2; k++) if (x[i + k] !== undefined) { const g = 3 - Math.abs(k); s += x[i + k] * g; w += g; }
      return Math.max(0, s / w - mean);
    });
  }

  /** Remembers how much a line is like itself at each delay. */
  _listen(line, share) {
    const len = line.length, at = (lag) => { let s = 0; for (let i = lag; i < len; i++) s += line[i] * line[i - lag]; return s / (len - lag); };
    const whole = at(0) + 1e-9;
    for (let lag = 1; lag < KEPT; lag++) {
      const v = lag < len - RATE ? at(lag) / whole : 0;
      this.alike[lag] += v * share;
    }
  }

  _fit(t) {
    const y = this._line(this.steps), len = y.length, share = Math.max(SMOOTH, 1 / ++this.looks);
    for (let i = 0; i < KEPT; i++) this.alike[i] *= 1 - share;
    this._listen(y, share);
    this._listen(this._line(this.lows), share);
    const at = (lag) => { const a = Math.floor(lag), f = lag - a; return this.alike[a] * (1 - f) + this.alike[a + 1] * f; };
    // Between a tempo and its double, the slower: pictures too calm are better than pictures too quick.
    let best = 0, lag = 0;
    for (let bpm = SLOWEST; bpm <= FASTEST; bpm += .5) {
      const l = RATE * 60 / bpm, near = this.period && Math.abs(l / RATE / this.period - 1) < .04 ? 1.15 : 1;
      const v = TURNS.reduce((sum, [beats, weight]) => sum + weight * at(beats * l), 0) * Math.exp(-.5 * (Math.log2(bpm / USUAL) / SPREAD) ** 2) * near;
      if (v > best) { best = v; lag = l; }
    }
    if (!lag) return;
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
      let d = next - this.next;
      d -= Math.round(d / this.period) * this.period;
      this.next += d * .35;
    } else { this.period = period; this.next = next; }
  }
}
