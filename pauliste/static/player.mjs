/* Plays the party's sound on the laptop: WebSocket -> audio thread -> speakers. */

const RATE = 48000;
const F_MIN = 40, F_MAX = 11000, DB_FLOOR = -60;
const ANALYSER_GAIN_DB = 13.5; // AnalyserNode shows a full-scale tone at about -13.5 dB
const DEAD_MS = 4000;          // the server always sends something, silence included
const RETRY_MS = [1000, 2000, 5000];
const FINAL = { 4401: "unauthorized", 4409: "busy", 4410: "replaced" };

/** Bar heights 0..1, same scale as the server's analyzer (spectrum.py). */
export function bandsFromDb(db, sampleRate, nBands = 48) {
  const hz = sampleRate / 2 / db.length, ratio = F_MAX / F_MIN, out = [];
  for (let b = 0; b < nBands; b++) {
    const lo = F_MIN * ratio ** (b / nBands), hi = F_MIN * ratio ** ((b + 1) / nBands);
    let level = -Infinity;
    for (let i = Math.ceil(lo / hz); i * hz < hi && i < db.length; i++) level = Math.max(level, db[i]);
    if (Math.ceil(lo / hz) * hz >= hi) { // band narrower than a bin: the value between the two nearest
      const f = Math.sqrt(lo * hi) / hz, i = Math.min(Math.floor(f), db.length - 2), t = f - i;
      level = db[i] * (1 - t) + db[i + 1] * t;
    }
    out.push(Math.min(1, Math.max(0, (level - DB_FLOOR) / -DB_FLOOR)));
  }
  return out;
}

function clientId() { // same laptop after a reload or a Wi-Fi drop
  let id = sessionStorage.getItem("player");
  if (!id) sessionStorage.setItem("player", id = Array.from(crypto.getRandomValues(new Uint8Array(12)), (x) => x.toString(16)).join(""));
  return id;
}

export class LaptopPlayer {
  constructor({ onStatus }) {
    this.onStatus = onStatus;
    this.status = null;
    this.targetS = 1.5;
    this.delay = null;
    this.tries = 0;
    this.bars = null;
  }

  /** Must run inside a click: browsers forbid sound otherwise. */
  async start({ force = false } = {}) {
    this._set("connecting");
    if (!this.ctx) {
      this.ctx = new AudioContext({ sampleRate: RATE });
      this.ctx.onstatechange = () => { if (this.ctx.state !== "running") this.ctx.resume().catch(() => {}); };
      document.addEventListener("visibilitychange", () => this._stayAwake());
      setInterval(() => this._watch(), 1000);
    }
    await this.ctx.resume();
    this.ready ||= this.ctx.audioWorklet.addModule("/static/pcm-worklet.mjs");
    try { await this.ready; } catch (e) { this.ready = null; throw e; } // so that a new click tries again
    this._stayAwake();
    this._connect(force);
  }

  _set(status) { if (status !== this.status) { this.status = status; this.onStatus(status); } }

  _stayAwake() {
    if (document.visibilityState === "visible") navigator.wakeLock?.request("screen").catch(() => {});
  }

  _connect(force = false) {
    clearTimeout(this.retry);
    this._forget();
    const ws = this.ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/audio?client=${clientId()}&force=${force ? 1 : 0}`);
    ws.binaryType = "arraybuffer";
    this.heard = performance.now();
    ws.onmessage = ({ data }) => {
      this.heard = performance.now();
      if (typeof data !== "string") { this.node?.port.postMessage(data, [data]); return; }
      const message = JSON.parse(data);
      if (message.type === "hello") { this.tries = 0; this._node(message.buffer_s); this._set("playing"); }
      if (message.type === "flush") this.node?.port.postMessage("flush");
    };
    ws.onclose = ({ code }) => {
      this.ws = null;
      if (FINAL[code]) { this.node?.port.postMessage("flush"); this._set(FINAL[code]); } else this._retry();
    };
  }

  _forget() {
    if (!this.ws) return;
    this.ws.onmessage = this.ws.onclose = null;
    this.ws.close();
    this.ws = null;
  }

  _retry() {
    this._set("offline");
    clearTimeout(this.retry);
    this.retry = setTimeout(() => this._connect(), RETRY_MS[Math.min(this.tries++, RETRY_MS.length - 1)]);
  }

  _watch() { // Wi-Fi gone: the browser may take minutes to notice
    if (this.ws && performance.now() - this.heard > DEAD_MS) { this._forget(); this._retry(); }
  }

  _node(bufferS) {
    if (this.node) return;
    this.targetS = bufferS;
    this.node = new AudioWorkletNode(this.ctx, "pcm-player", { numberOfInputs: 0, outputChannelCount: [2], processorOptions: { bufferS } });
    this.analyser = new AnalyserNode(this.ctx, { fftSize: 4096, smoothingTimeConstant: 0 });
    this.db = new Float32Array(this.analyser.frequencyBinCount);
    this.node.connect(this.analyser).connect(this.ctx.destination);
    // Sent by the audio thread: no message when the sound is not really running,
    // and no slowdown when the page is in the background.
    this.node.port.onmessage = ({ data }) => {
      const now = data.filling ? this.targetS : data.seconds;
      this.delay = this.delay == null ? now : this.delay + (now - this.delay) * 0.1;
      if (this.ws?.readyState !== WebSocket.OPEN || performance.now() - (this.reported || 0) < 900) return;
      this.reported = performance.now();
      this.ws.send(JSON.stringify({ type: "stats", buffer_s: +data.seconds.toFixed(2), underruns: data.underruns }));
    };
  }

  /** Bars of the sound being heard (48, or as many as the theme draws), or null when not playing. */
  levels(nBands = 48) {
    if (this.status !== "playing" || !this.analyser) return null;
    this.analyser.getFloatFrequencyData(this.db);
    const now = bandsFromDb(this.db.map((v) => v + ANALYSER_GAIN_DB), RATE, nBands);
    const before = this.bars && this.bars.length === nBands ? this.bars : null;
    this.bars = now.map((v, i) => Math.max(v, (before ? before[i] : 0) * 0.93));
    return this.bars;
  }

  /** How far the sound is behind the server. */
  delayS() { return (this.delay ?? this.targetS) + (this.ctx?.outputLatency || 0); }
}
