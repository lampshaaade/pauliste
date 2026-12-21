/* Sound buffer of the laptop, run by the browser's audio thread. */

// The laptop's clock and the server's never run at quite the same speed. Playing a
// touch faster or slower (0.1 % at most) keeps the waiting time at its target, even
// when tracks follow each other for hours without a gap.
const PULL = 0.002;      // speed change per second away from the target
const MAX_PULL = 0.001;
const SMOOTH_S = 5;      // look at the average level, not at each packet

// Reading between two samples: 16-point windowed sinc, 256 positions.
const TAPS = 16, PHASES = 256;
const KERNEL = new Float32Array((PHASES + 1) * TAPS);
for (let p = 0; p <= PHASES; p++) {
  let sum = 0;
  for (let k = 0; k < TAPS; k++) {
    const x = k - (TAPS / 2 - 1) - p / PHASES;
    const w = Math.abs(x) < TAPS / 2 ? Math.cos((Math.PI * x) / TAPS) ** 2 : 0;
    const v = w * (Math.abs(x) < 1e-9 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x));
    KERNEL[p * TAPS + k] = v;
    sum += v;
  }
  for (let k = 0; k < TAPS; k++) KERNEL[p * TAPS + k] /= sum;
}

export class PcmBuffer {
  constructor(rate, targetS) {
    this.rate = rate;
    this.target = Math.round(rate * targetS);
    this.cap = this.target * 4;
    this.data = new Float32Array(this.cap * 2);
    this.read = 0;
    this.count = 0;       // frames waiting
    this.frac = 0;        // position between two frames
    this.level = 0;       // average of count
    this.filling = true;  // silent until the target is reached
    this.underruns = 0;   // times it ran dry after having played
  }

  get seconds() { return this.count / this.rate; }

  /** Interleaved 16-bit stereo. */
  push(arrayBuffer) {
    const s = new Int16Array(arrayBuffer);
    for (let i = 0; i + 1 < s.length; i += 2) {
      const w = ((this.read + this.count) % this.cap) * 2;
      this.data[w] = s[i] / 32768;
      this.data[w + 1] = s[i + 1] / 32768;
      if (this.count < this.cap) this.count++;
      else this.read = (this.read + 1) % this.cap;
    }
    if (this.count > this.target * 2) { // too late behind the music: catch up
      this.read = (this.read + this.count - this.target) % this.cap;
      this.count = this.level = this.target;
    }
  }

  pull(left, right) {
    if (this.filling && this.count >= this.target) {
      this.filling = false;
      this.frac = 0;
      this.level = this.count;
    }
    this.level += (this.count - this.level) * Math.min(1, left.length / (this.rate * SMOOTH_S));
    const away = (this.level - this.target) / this.rate;
    const step = 1 + Math.max(-MAX_PULL, Math.min(MAX_PULL, away * PULL));
    for (let i = 0; i < left.length; i++) {
      if (!this.filling && this.count === 0) { this.filling = true; this.underruns++; }
      if (this.filling) { left[i] = right[i] = 0; continue; }
      this.sample(left, right, i);
      this.frac += step;
      const n = Math.min(Math.floor(this.frac), this.count);
      this.frac -= Math.floor(this.frac);
      this.read = (this.read + n) % this.cap;
      this.count -= n;
    }
  }

  sample(left, right, i) {
    const phase = Math.round(this.frac * PHASES) * TAPS;
    if (phase === 0) {
      left[i] = this.data[this.read * 2];
      right[i] = this.data[this.read * 2 + 1];
      return;
    }
    let l = 0, r = 0;
    for (let k = 0; k < TAPS; k++) {
      const ahead = Math.min(k - (TAPS / 2 - 1), this.count - 1);
      const at = ((this.read + ahead + this.cap) % this.cap) * 2;
      l += this.data[at] * KERNEL[phase + k];
      r += this.data[at + 1] * KERNEL[phase + k];
    }
    left[i] = l;
    right[i] = r;
  }

  flush() { this.count = 0; this.filling = true; }
}

if (typeof registerProcessor === "function") {
  registerProcessor("pcm-player", class extends AudioWorkletProcessor {
    constructor({ processorOptions }) {
      super();
      this.buffer = new PcmBuffer(sampleRate, processorOptions.bufferS);
      this.blocks = 0;
      this.port.onmessage = ({ data }) => { if (data === "flush") this.buffer.flush(); else this.buffer.push(data); };
    }

    process(_, [[left, right]]) {
      this.buffer.pull(left, right);
      if (++this.blocks % 94 === 0) { // about four times a second
        const { seconds, underruns, filling } = this.buffer;
        this.port.postMessage({ seconds, underruns, filling });
      }
      return true;
    }
  });
}
