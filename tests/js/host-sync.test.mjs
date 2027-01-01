import assert from "node:assert/strict";
import { test } from "node:test";
import { Sync, lastOnly } from "../../pauliste/static/host-sync.mjs";

const S = (n, more = {}) => ({ at: ["a", n], volume: 50, queue: [1, 2], ...more });
function later() { let done; const p = new Promise((r) => { done = r; }); return { p, done }; }
function make() { const shown = [], sync = new Sync((s) => shown.push(s)); return { sync, shown, last: () => shown.at(-1) }; }

test("an older answer is not painted over a newer state", () => {
  const { sync, last } = make();
  sync.take(S(2, { volume: 70 }));
  assert.equal(sync.take(S(1)), false);
  assert.equal(last().volume, 70);
  sync.take({ ...S(1), at: ["b", 1] }); // the server has restarted: its numbers start again
  assert.equal(last().volume, 50);
});

test("what was asked shows at once and holds against states from before", async () => {
  const { sync, last } = make(), answer = later();
  sync.take(S(1));
  const asked = sync.ask("rm", (s) => { s.queue = s.queue.filter((q) => q !== 1); }, () => answer.p);
  assert.deepEqual(last().queue, [2]);
  sync.take(S(2)); // on its way before the command arrived
  assert.deepEqual(last().queue, [2]);
  answer.done({ status: 200, data: { state: S(3, { queue: [2, 3] }) } });
  await asked;
  assert.deepEqual(last().queue, [2, 3]);
});

test("a refusal, or a lost connection, puts the page back", async () => {
  const { sync, last } = make();
  sync.take(S(1));
  await sync.ask("v", (s) => { s.volume = 9; }, async () => ({ status: 400, data: {} }));
  assert.equal(last().volume, 50);
  await assert.rejects(sync.ask("v", (s) => { s.volume = 9; }, async () => { throw new Error("x"); }));
  assert.equal(last().volume, 50);
});

test("the first answer does not undo the second tap on the same thing", async () => {
  const { sync, last } = make(), one = later(), two = later();
  sync.take(S(1));
  const a = sync.ask("v", (s) => { s.volume = 60; }, () => one.p), b = sync.ask("v", (s) => { s.volume = 80; }, () => two.p);
  one.done({ status: 200, data: { state: S(2, { volume: 60 }) } });
  await a;
  assert.equal(last().volume, 80);
  two.done({ status: 200, data: { state: S(3, { volume: 80 }) } });
  await b;
  assert.equal(last().volume, 80);
});

test("nothing is redrawn under the finger", () => {
  const { sync, shown } = make();
  sync.take(S(1));
  sync.hold();
  sync.take(S(2)), sync.take(S(3));
  assert.equal(shown.length, 1);
  sync.release();
  assert.equal(shown.length, 2);
  assert.equal(shown[1].at[1], 3);
  sync.release();
  assert.equal(shown.length, 2);
});

test("a slider sends one value at a time and ends with the last", async () => {
  const sent = [], gates = [];
  const send = lastOnly((v) => { sent.push(v); const g = later(); gates.push(g); return g.p; }, 0);
  const all = send(1);
  send(2), send(3);
  assert.deepEqual(sent, [1]); // at once
  gates[0].done();
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(sent, [1, 3]);
  gates[1].done();
  await all; // and the next one goes at once too
  send(4);
  assert.deepEqual(sent, [1, 3, 4]);
});
