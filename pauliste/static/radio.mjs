/* The party's radio on this page: the MP3 stream, with the bars of the sound being heard. */

import { LaptopPlayer } from "./player.mjs";

const KEEP_S = 20;     // sound already heard kept in memory
const LATE_S = 6;      // more sound waiting than this (a pause of the browser): jump ahead
const SHIFT_S = 5;      // later than this: no longer the live
const FPS = 48000 / 1152; // MP3 frames per second: the server numbers them
const STUCK_MS = 8000; // no sound progress for this long: start the stream again

/** How far the sound heard is behind the server: the stream starts leadS before the connection. */
export function radioDelay(sinceConnectS, leadS, heardS) {
  return Math.max(0, sinceConnectS + leadS - heardS);
}

/** Where to start: {start, leadS, url}. from: the frame where the listener was, null for the live. */
export function startAt(info, from) {
  if (from == null) return { start: info.live, leadS: info.burst_s, url: info.url };
  const start = Math.min(info.position, Math.max(info.oldest, Math.floor(from))); // too old: the oldest kept
  return { start, leadS: (info.position - start) / FPS, url: `${info.url}&from=${start}` };
}

/** iPhones only have their own volume buttons. */
export function volumeWorks() {
  const a = new Audio();
  a.volume = 0.5;
  return a.volume === 0.5;
}

export class RadioPlayer extends LaptopPlayer {
  radio = true;
  volume = 1;
  from = null; // frame where to go on, after a pause

  /** Must run inside a click, as for the laptop. */
  async start() {
    this._set("connecting");
    this.audio = new Audio();
    this.setVolume(this.volume);
    // Phones cut an audio graph when the screen locks, not a plain element: no bars of its own there.
    if (!matchMedia("(pointer: coarse)").matches) await this._graph();
    if (this.stopped) return;
    this.audio.onplaying = () => { this.tries = 0; this.moved = performance.now(); this._set("playing"); };
    this.audio.onerror = this.audio.onended = () => this._again();
    this.audio.onpause = () => { if (!this.audio.ended && this.status === "playing") this.pause(); }; // a call, headphones unplugged
    this.timer = setInterval(() => this._watch(), 1000);
    await this._connect();
  }

  async _graph() {
    this.ctx = new AudioContext({ sampleRate: 48000 }); // what levels() expects
    this.analyser = new AnalyserNode(this.ctx, { fftSize: 4096, smoothingTimeConstant: 0 });
    this.gain = new GainNode(this.ctx); // after the analyser: the bars do not shrink with the volume
    this.db = new Float32Array(this.analyser.frequencyBinCount);
    this.ctx.createMediaElementSource(this.audio).connect(this.analyser).connect(this.gain).connect(this.ctx.destination);
    this.setVolume(this.volume);
    this.ctx.onstatechange = () => { if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {}); };
    await this.ctx.resume();
  }

  /** 0 to 1, as on a slider. */
  setVolume(v) {
    this.volume = v;
    if (!this.audio) return;
    this.audio.volume = this.gain ? 1 : v * v; // squared: closer to what the ear hears
    if (this.gain) this.gain.gain.value = v * v;
  }

  /** The number of the frame being heard. */
  _heard() { return this.startFrame + this.audio.currentTime * FPS; }

  /** Behind the live, after a pause. */
  get shifted() { return this.status === "playing" && this.delayS() > SHIFT_S; }

  /** What the page shows must wait: the sound it goes with is not being heard. */
  get frozen() { return this.status === "paused" || (this.status !== "playing" && this.from != null); }

  /** Leaves the stream but keeps the element, so that the lock screen can start it again.
   *  The server keeps the sound meanwhile: nothing to store here, even with the phone asleep. */
  pause() {
    if (this.status === "playing") this.from = this._heard();
    this.paused = true;
    clearTimeout(this.retry);
    this.abort?.abort();
    this.moved = Infinity;
    this._set("paused");
    this.audio.pause();
    if (!this.fed) { this.audio.removeAttribute("src"); this.audio.load(); } // or the browser keeps the connection
  }

  /** Back to what the others hear. */
  async live() {
    this.from = null;
    this.status = null; // the page shows the change even if it was connecting
    await this.resume();
  }

  async resume() {
    this.paused = false;
    this._set("connecting");
    await this.ctx?.resume();
    await this._connect();
  }

  stop() {
    this.stopped = true;
    clearInterval(this.timer);
    clearTimeout(this.retry);
    this.abort?.abort();
    if (!this.audio) return;
    this.audio.onpause = this.audio.onplaying = this.audio.onerror = this.audio.onended = null;
    this.audio.pause();
    this.audio.removeAttribute("src"); // or the browser keeps the connection, and counts as listening
    this.audio.load();
    if (!this.ctx) return;
    this.ctx.onstatechange = null;
    this.ctx.close();
  }

  async _connect() {
    let info = null;
    try {
      const r = await fetch("/api/radio");
      if (r.ok) info = await r.json();
      else if (r.status === 403) info = { on: false }; // party closed, or a new code
    } catch { /* server away: again later */ }
    if (this.stopped || this.paused) return;
    if (!info) { this._again(); return; }
    if (!info.on) { this._set("off"); return; }
    this.burst = info.burst_s;
    const { start, leadS, url: path } = startAt(info, this.from);
    [this.startFrame, this.leadS] = [start, leadS];
    this.abort?.abort();
    this.abort = new AbortController();
    const url = `${path}&t=${Date.now()}`;
    // Chromium's <audio> waits for the end of a live MP3 before it plays: the page feeds it instead.
    this.fed = !!globalThis.MediaSource?.isTypeSupported("audio/mpeg");
    if (this.fed) this._feed(url, this.abort.signal);
    else this.audio.src = url;
    this.connected = this.moved = performance.now();
    this.position = 0;
    this.audio.play().catch((e) => { if (e.name === "NotAllowedError") this._set("off"); }); // others: onerror
  }

  _feed(url, signal) {
    const media = new MediaSource(), blob = URL.createObjectURL(media);
    this.audio.src = blob;
    media.onsourceopen = async () => {
      URL.revokeObjectURL(blob);
      try {
        const buffer = media.addSourceBuffer("audio/mpeg");
        const done = () => new Promise((ok) => { buffer.onupdateend = ok; });
        const r = await fetch(url, { signal });
        if (!r.ok) throw new Error(`radio ${r.status}`);
        const reader = r.body.getReader();
        for (;;) {
          const { done: over, value } = await reader.read();
          if (over) break;
          buffer.appendBuffer(value);
          await done();
          const at = this.audio.currentTime, ranges = buffer.buffered;
          if (ranges.length && ranges.end(ranges.length - 1) - at > LATE_S) this.audio.currentTime = ranges.end(ranges.length - 1) - this.burst;
          if (at - (ranges.length ? ranges.start(0) : 0) > 2 * KEEP_S) { buffer.remove(0, at - KEEP_S); await done(); }
        }
      } catch (e) {
        if (signal.aborted) return;
        console.warn(e);
      }
      if (!signal.aborted) this._again(); // server restarted, or radio turned off
    };
  }

  _again() {
    if (this.stopped || this.paused) return;
    if (this.status === "playing") this.from = this.shifted ? this._heard() : null; // the live stays the live
    this._set("offline");
    this.abort?.abort();
    clearTimeout(this.retry);
    this.retry = setTimeout(() => this._connect(), [1000, 2000, 5000][Math.min(this.tries++, 2)]);
    this.moved = Infinity; // not before the next connection
  }

  _watch() {
    if (this.audio.currentTime !== this.position) { this.position = this.audio.currentTime; this.moved = performance.now(); }
    else if (performance.now() - this.moved > STUCK_MS) this._again();
  }

  delayS() { return radioDelay((performance.now() - this.connected) / 1000, this.leadS, this.audio.currentTime) + (this.ctx?.outputLatency || 0); }
}
