/* The films kept on this device: those of the track, those of the next one, or all of them if asked.
 * Until a film is there, it is played straight from the server. */

const ROOM = 1.5e9; // bytes; beyond, the films seen the longest ago leave
const STORE = "pauliste-scenes";
const address = (id) => "/api/scenes/" + id;

export class Films {
  constructor(plans, { onChange = () => {} } = {}) {
    this.sizes = new Map(plans.map((p) => [p.id, p.size]));
    this.local = new Map(); // id -> address on this device
    this.failed = new Set();
    this.wanted = [];
    this.inUse = () => false;
    this.onChange = onChange;
    this.keepAll = localStorage.getItem("scenes-all") === "1";
    try { this.kept = JSON.parse(localStorage.getItem("scenes-kept")) || {}; } catch { this.kept = {}; } // id -> [bytes, seen]
  }
  get total() { return [...this.sizes.values()].reduce((a, b) => a + b, 0); }
  get here() { return Object.entries(this.kept).filter(([id, k]) => this.sizes.get(id) === k[0]).reduce((a, [, k]) => a + k[0], 0); }
  get possible() { return "caches" in globalThis; } // https or localhost only

  url(id) { return this.local.get(id) || address(id); }

  want(ids) {
    if (ids.join() === this.wanted.join()) return; // told with every order
    this.wanted = ids;
    this.failed.clear();
    this._release();
    clearTimeout(this.later);
    this.later = setTimeout(() => this._work(), 3000); // the shots on screen first
  }

  /** Keep every film here. False when there is no room. */
  async all(on) {
    this.keepAll = on;
    localStorage.setItem("scenes-all", on ? "1" : "0");
    if (on) {
      const { quota = 0, usage = 0 } = await navigator.storage?.estimate?.().catch(() => ({})) ?? {};
      if (quota && quota - usage < this.total - this.here) { this.keepAll = false; localStorage.setItem("scenes-all", "0"); return false; }
      navigator.storage?.persist?.().catch(() => {});
      this.failed.clear();
      this._work();
    } else if (this.now && !this.wanted.includes(this.now.id)) this.now.stop.abort();
    this.onChange();
    return true;
  }

  async erase() {
    await this.all(false);
    this.now?.stop.abort();
    this.kept = {};
    this._note();
    if (this.possible) await caches.delete(STORE);
    this.onChange();
  }

  close() {
    this.closed = true;
    clearTimeout(this.later);
    this.now?.stop.abort();
    for (const url of this.local.values()) URL.revokeObjectURL(url);
    this.local.clear();
  }

  _note() { try { localStorage.setItem("scenes-kept", JSON.stringify(this.kept)); } catch { /* private window */ } }
  _release() {
    for (const [id, url] of this.local) if (!this.wanted.includes(id) && !this.inUse(id)) { URL.revokeObjectURL(url); this.local.delete(id); }
  }
  _next() {
    const near = this.wanted.find((id) => this.sizes.has(id) && !this.local.has(id) && !this.failed.has(id));
    if (near || !this.keepAll) return near;
    return [...this.sizes.keys()].find((id) => this.kept[id]?.[0] !== this.sizes.get(id) && !this.failed.has(id));
  }

  async _work() {
    if (!this.possible || this.closed) return;
    if (this.now && !this.keepAll && !this.wanted.includes(this.now.id)) this.now.stop.abort();
    if (this.busy) return;
    this.busy = true;
    try {
      const store = await caches.open(STORE);
      for (const r of await store.keys()) if (!this.kept[r.url.split("/").pop()]) await store.delete(r);
      let id;
      while (!this.closed && (id = this._next())) {
        this.now = { id, stop: new AbortController() };
        try { await this._fetch(store, id, this.now.stop.signal); }
        catch { if (!this.now.stop.signal.aborted) this.failed.add(id); else if (this.closed) break; }
        this.onChange();
      }
    } catch { /* no storage here: straight from the server */ } finally { this.busy = false; this.now = null; }
  }

  async _fetch(store, id, signal) {
    const size = this.sizes.get(id), wanted = () => this.wanted.includes(id);
    let r = this.kept[id]?.[0] === size ? await store.match(address(id)) : null;
    if (!r) {
      await store.delete(address(id));
      delete this.kept[id];
      let used = Object.values(this.kept).reduce((a, k) => a + k[0], 0);
      if (!this.keepAll) {
        for (const [old, k] of Object.entries(this.kept).sort((a, b) => a[1][1] - b[1][1]))
          if (used + size > ROOM && !this.wanted.includes(old)) { await store.delete(address(old)); delete this.kept[old]; used -= k[0]; }
      }
      this._note();
      const got = await fetch(address(id), { signal, priority: "low" });
      if (!got.ok) throw new Error("film " + got.status);
      this.kept[id] = [size, Date.now()];
      try {
        await store.put(address(id), got);
        r = await store.match(address(id));
        if ((await r.clone().blob()).size !== size) throw new Error("cut short");
      } catch (e) {
        delete this.kept[id];
        await store.delete(address(id));
        throw e;
      }
    }
    this.kept[id] = [size, Date.now()];
    this._note();
    if (wanted() && !this.closed) this.local.set(id, URL.createObjectURL(await r.blob()));
  }
}
