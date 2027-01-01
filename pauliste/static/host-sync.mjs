/* What the host's page shows: the server's latest state and, on top of it, what was just asked. */

export class Sync {
  constructor(draw) {
    this.draw = draw;
    this.state = null;
    this.asked = new Map(); // key -> change made to the state shown, until the server has answered
    this.held = this.due = false;
  }

  /** A state from the server. False if a later one is already shown. */
  take(s) {
    const old = this.state && this.state.at;
    if (old && old[0] === s.at[0] && s.at[1] <= old[1]) return false;
    this.state = s;
    this.show();
    return true;
  }

  show() {
    if (!this.state) return;
    if (this.held) { this.due = true; return; }
    const s = structuredClone(this.state);
    for (const change of this.asked.values()) change(s);
    this.draw(s);
  }

  /** change: must give the same result when applied to a state that already has it. */
  put(key, change) { this.asked.set(key, change); this.show(); }

  /** Shows the change at once, then the state of the answer: the real one, whatever was hoped. */
  async ask(key, change, send) {
    if (change) this.put(key, change);
    let r = null;
    try { return (r = await send()); } finally {
      if (this.asked.get(key) === change) this.asked.delete(key); // else asked again since
      const s = r && r.data && r.data.state;
      if (!s || !this.take(s)) this.show();
    }
  }

  /** A finger is on a button: redrawn now, the tap would be lost. */
  hold() { this.held = true; }
  release() {
    this.held = false;
    if (this.due) { this.due = false; this.show(); }
  }
}

/** For a slider: one request at a time, the last value always sent, so that two never cross. */
export function lastOnly(send, gapMs = 150) {
  let next = null, busy = false;
  return async (value) => {
    next = { value };
    if (busy) return;
    busy = true;
    try {
      while (next) {
        const { value: v } = next;
        next = null;
        await send(v);
        await new Promise((r) => setTimeout(r, gapMs));
      }
    } finally { busy = false; }
  };
}
