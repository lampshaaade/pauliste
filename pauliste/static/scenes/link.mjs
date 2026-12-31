/* The line between the screens: the server's clock, who leads, and the orders of the one that does. */

const RETRY_MS = [1000, 2000, 5000], PINGS = 8, PING_MS = 10000, DEAD_MS = 25000;

/** The clock difference of the quickest answers: the others waited somewhere on the way. */
export function bestOffset(samples) {
  return samples.reduce((a, b) => (b.trip < a.trip ? b : a)).offset;
}

export class Link {
  constructor({ guess, onOrder, onLead, onRefused, onWord }) {
    this.guess = guess; // the clock difference known without the line (s)
    Object.assign(this, { onOrder, onLead, onRefused, onWord });
    this.samples = [];
    this.role = { lead: false, sound: false, showing: false };
    this.cue = null; // the last order, for a visualizer turned on later
    this.leading = false;
    this.open = false;
    this.tries = 0;
    this._connect();
    this.timer = setInterval(() => {
      if (this.open && performance.now() - this.heard > DEAD_MS) this.ws.close();
      else this._ping();
    }, PING_MS);
  }

  /** The server's clock, in seconds. */
  now() { return this.samples.length ? performance.now() / 1000 + this.offset : Date.now() / 1000 + this.guess(); }

  role_(lead, sound, showing) {
    if (lead === this.role.lead && sound === this.role.sound && showing === this.role.showing) return;
    this.role = { lead, sound, showing };
    this._send({ type: "hello", ...this.role });
  }
  /** To the others ("sound") or to the one leading ("ask"). */
  say(type, m) { this._send({ type, ...m }); }
  order(o) { if (this.leading) this._send({ type: "cue", ...o }); }

  close() {
    this.closed = true;
    clearInterval(this.timer);
    clearTimeout(this.retry);
    this.ws.onclose = this.ws.onmessage = null;
    this.ws.close();
  }

  _send(m) { if (this.open) this.ws.send(JSON.stringify(m)); }
  _ping() { this._send({ type: "ping", t: performance.now() / 1000 }); }
  _connect() {
    const ws = this.ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/screens`);
    ws.onopen = () => {
      this.open = this.anew = true;
      this.tries = 0;
      this.heard = performance.now();
      this.onWord({ type: "watching", n: 0 }); // the server says it again if there are any
      this._send({ type: "hello", ...this.role });
      for (let i = 0; i < 5; i++) setTimeout(() => this._ping(), i * 150);
    };
    ws.onmessage = ({ data }) => {
      const m = JSON.parse(data), here = performance.now() / 1000;
      this.heard = performance.now();
      if (m.type === "pong") {
        if (this.anew) { this.anew = false; this.samples = []; } // a computer back from sleep: its clock had stopped
        this.samples.push({ trip: here - m.t, offset: m.server - (here + m.t) / 2 });
        if (this.samples.length > PINGS) this.samples.shift();
        this.offset = bestOffset(this.samples);
      } else if (m.type === "lead") { this.leading = m.you; this.cue = null; this.onLead(m.you); }
      else if (m.type === "cue") { if (!this.leading) { this.cue = { at: this.heard, order: m }; this.onOrder(m); } }
      else this.onWord(m);
    };
    ws.onclose = ({ code }) => {
      this.open = false;
      if (code === 4401) { this.onRefused(); return; }
      if (!this.closed) this.retry = setTimeout(() => this._connect(), RETRY_MS[Math.min(this.tries++, RETRY_MS.length - 1)]);
    };
  }
}
