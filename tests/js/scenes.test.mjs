import assert from "node:assert/strict";
import { test } from "node:test";
import { Director, family, readFilms } from "../../pauliste/static/scenes/director.mjs";
import { Tempo } from "../../pauliste/static/scenes/tempo.mjs";

const T0 = 1.7e9; // the server's clock is a big number

function dice(seed = 1) { return () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; }; }

/** Bars of a drum machine: kick and snare in turn, hats between the beats if asked. */
function drum(t, bpm, { loud = 1, hats = false } = {}) {
  const p = 60 / bpm, beat = Math.floor(t / p), hit = Math.exp(-((t / p) % 1) * p * 14), half = Math.exp(-((t / p * 2) % 1) * p / 2 * 25);
  return Array.from({ length: 48 }, (_, i) => loud * Math.min(1, .3 + (i < 10 && beat % 2 === 0 ? .6 * hit : 0) + (i >= 18 && i < 34 && beat % 2 ? .5 * hit : 0) + (i >= 38 && hats ? .45 * half : 0)));
}

function plans(n = 14) {
  const r = dice(5);
  return Array.from({ length: n }, (_, f) => {
    let t = 0;
    const shots = Array.from({ length: 24 }, (_, i) => { const from = t, to = t + (i % 4 ? 3 : 9); t = to + .1; return [from, to, r(), 1, .5]; });
    return { id: "film-" + f, shots, vif: shots.map((s) => s[2]) };
  });
}

/** Plays `seconds` of music and returns every order. */
function play(d, seconds, bars, { from = T0, fps = 60 } = {}) {
  const orders = [];
  d.listener = (o) => orders.push({ now: play.now, order: structuredClone(o) });
  play.now = from;
  d.begin({ id: "t", start: from, end: from + 300 }, from);
  for (let i = 1; i < seconds * fps; i++) { play.now = from + i / fps; d.hear(bars(i / fps), play.now, play.now); }
  return orders;
}
const shotsOf = (orders) => { const m = new Map(); for (const { order } of orders) for (const e of order.events) m.set(e.shot.key, e.shot); return [...m.values()].sort((a, b) => a.at - b.at); };

for (const [name, bpm, hats, want] of [["house", 124, true, 124], ["slow, counted twice", 82, false, 82]]) {
  test(`tempo: ${name}`, () => {
    const tempo = new Tempo();
    for (let i = 0; i < 40 * 60; i++) tempo.feed(drum(i / 60, bpm, { hats }), T0 + i / 60);
    assert.ok(Math.abs(tempo.bpm / want - 1) < .03, `${tempo.bpm} bpm`);
  });
}

test("tempo: a very fast track is followed, or taken at half its tempo", () => {
  const tempo = new Tempo(), p = 60 / 160;
  for (let i = 0; i < 40 * 60; i++) {
    const t = i / 60, half = Math.floor(t / p * 2) % 2, hit = Math.exp(-((t / p * 2) % 1) * 4);
    tempo.feed(Array.from({ length: 48 }, () => .3 + (half ? .4 : .6) * hit), T0 + t);
  }
  assert.ok([160, 80].some((bpm) => Math.abs(tempo.bpm / bpm - 1) < .03), `${tempo.bpm} bpm`);
});

test("beats fall on the drum", () => {
  const tempo = new Tempo(), off = [];
  for (let i = 0; i < 40 * 60; i++) {
    const t = i / 60;
    if (tempo.feed(drum(t, 120, { hats: true }), T0 + t) && t > 15) { const f = (t / .5) % 1; off.push(Math.min(f, 1 - f) * .5); }
  }
  assert.ok(off.length > 45);
  assert.ok(off.reduce((a, b) => a + b, 0) / off.length < .06, `${off.reduce((a, b) => a + b, 0) / off.length} s`);
});

test("cuts are told well ahead", () => {
  const orders = play(new Director(readFilms(plans()), { random: dice() }), 90, (t) => drum(t, 120, { hats: true }));
  const first = new Map();
  for (const { now, order } of orders) for (const e of order.events) if (!first.has(e.shot.key)) first.set(e.shot.key, { now, at: e.shot.at });
  const ahead = [...first.values()].slice(1).map((x) => x.at - x.now).sort((a, b) => a - b);
  assert.ok(ahead.length > 20, `${ahead.length} cuts`);
  assert.ok(ahead[Math.floor(ahead.length / 2)] > .6, `half of them ${ahead[Math.floor(ahead.length / 2)]} s ahead`);
  assert.ok(ahead[0] > .05);
});

test("a shot is always announced before its cut, and never runs past its end", () => {
  const orders = play(new Director(readFilms(plans()), { random: dice(3) }), 120, (t) => drum(t, 128, { hats: true }));
  const known = new Set();
  for (const { order } of orders) {
    for (const e of order.events) if (known.size) assert.ok(known.has(e.shot.key), "unknown shot " + e.shot.key);
    for (const s of [...order.spares, ...order.events.map((e) => e.shot)]) known.add(s.key);
    assert.ok(new Set([...order.spares, ...order.events.map((e) => e.shot)].map((s) => s.key)).size <= 5);
  }
  const shots = shotsOf(orders);
  for (let i = 0; i + 1 < shots.length; i++) {
    const over = shots[i].pos + (shots[i + 1].at - shots[i].at) * shots[i].rate - shots[i].to;
    assert.ok(over < 1, `${over} s past the end`);
  }
});

test("a track starts softly, then cuts faster", () => {
  const shots = shotsOf(play(new Director(readFilms(plans()), { random: dice(2) }), 90, (t) => drum(t, 120, { hats: true })));
  const between = (a, b) => shots.filter((s) => s.at - T0 >= a && s.at - T0 < b).length;
  assert.ok(between(0, 9) <= 3, `${between(0, 9)} shots in the first 9 s`);
  assert.ok(between(50, 80) >= 12, `${between(50, 80)} shots in 30 s`);
});

test("an order fits in a message", () => {
  const long = plans().map((f) => ({ ...f, id: f.id + "-with-a-rather-long-name-for-a-film" }));
  for (const { order } of play(new Director(readFilms(long), { random: dice(4) }), 90, (t) => drum(t, 170, { hats: true })))
    assert.ok(JSON.stringify({ type: "cue", ...order }).length < 4096, JSON.stringify(order).length + " characters");
});

test("films rest for ten tracks, and the next ones are known", () => {
  const d = new Director(readFilms(plans(60)), { random: dice(9) }), last = new Map();
  let ahead = null;
  for (let n = 0; n < 300; n++) {
    d.begin({ id: "t" + n, start: T0 + n * 200 }, T0 + n * 200);
    const { films } = d.order;
    if (ahead) assert.deepEqual(films, ahead);
    ({ ahead } = d.order);
    assert.equal(new Set(films).size, 3);
    for (const f of films) { if (last.has(f)) assert.ok(n - last.get(f) > 10); last.set(f, n); }
  }
});

test("two scenes of one film never go together; a small collection still plays", () => {
  const some = plans(5).map((f, i) => ({ ...f, family: i < 3 ? "same" : undefined })), films = readFilms(some);
  const d = new Director(films, { random: dice(9) });
  for (let n = 0; n < 40; n++) {
    d.begin({ id: "t" + n, start: T0 }, T0);
    const names = d.trio.map(family);
    assert.equal(new Set(names).size, names.length);
    assert.equal(names.length, 3);
  }
  const one = new Director(readFilms(plans(1)), { random: dice(1) });
  one.begin({ id: "x", start: T0 }, T0);
  assert.equal(one.order.films.length, 1);
});

test("a pause moves everything that was planned", () => {
  const d = new Director(readFilms(plans()), { random: dice(6) });
  play(d, 40, (t) => drum(t, 120, { hats: true }));
  const before = structuredClone(d.order), now = T0 + 40;
  d.pause(true, now);
  assert.equal(d.order.paused, now);
  d.hear(drum(1, 120), now + 5, now + 5);
  d.pause(false, now + 60);
  assert.equal(d.order.paused, null);
  assert.ok(Math.abs(d.order.events.at(-1).at - before.events.at(-1).at - 60) < 1e-3);
  assert.ok(Math.abs(d.order.start - before.start - 60) < 1e-3);
  assert.equal(d.order.events.at(-1).shot.key, before.events.at(-1).shot.key);
});

test("an unreadable film is not asked again", () => {
  const d = new Director(readFilms(plans()), { random: dice(7) });
  play(d, 10, (t) => drum(t, 120));
  const [bad] = d.order.films;
  d.refuse(bad);
  assert.ok(d.order.spares.every((s) => s.film !== bad));
  for (let i = 0; i < 40 * 60; i++) d.hear(drum(i / 60, 120, { hats: true }), T0 + 10 + i / 60);
  assert.ok(d.order.spares.every((s) => s.film !== bad));
});

test("silence does not stop the shots, nor hurry them", () => {
  const shots = shotsOf(play(new Director(readFilms(plans()), { random: dice(8) }), 60, () => new Array(48).fill(0)));
  assert.ok(shots.length >= 3 && shots.length < 30, `${shots.length} shots`);
});

test("tempo: another number of bars does not lose it", () => {
  const tempo = new Tempo();
  for (let i = 0; i < 20 * 60; i++) tempo.feed(new Array(i < 600 ? 48 : 120).fill(Math.exp(-((i / 30) % 1) * 5)), T0 + i / 60);
  assert.ok([120, 60].some((bpm) => Math.abs(tempo.bpm / bpm - 1) < .03), `${tempo.bpm} bpm`);
});

test("no shot only flashes by, even with many short ones and a changing sound", () => {
  const films = ["a", "b", "c", "d"].map((id) => ({ id, vif: Array(24).fill(1), shots: Array.from({ length: 24 }, (_, i) => [i * 5, i * 5 + (i % 2 ? 1.1 : 3), (i % 5) / 4]) }));
  for (const bpm of [84, 120, 140]) {
    const d = new Director(readFilms(films), { random: dice(bpm) }), at = new Map();
    d.begin({ id: "t", start: T0, end: T0 + 200 }, T0);
    for (let i = 0; i < 180 * 60; i++) {
      const t = i / 60, loud = .55 + .45 * Math.sin(t / 11);
      d.hear(drum(t, bpm, { hats: true }).map((x) => x * loud), T0 + t);
      for (const e of d.events) if (e.done) at.set(e.shot.key, e.shot.at);
    }
    const times = [...at.values()].sort((a, b) => a - b), short = times.slice(1).map((x, i) => x - times[i]).filter((x) => x < .78);
    assert.ok(times.length > 40 && !short.length, `${bpm} bpm, ${times.length} shots, too short: ${short.map((x) => x.toFixed(2))}`);
  }
});
