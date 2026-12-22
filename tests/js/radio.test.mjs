import assert from "node:assert/strict";
import { test } from "node:test";
import { radioDelay, startAt } from "../../pauliste/static/radio.mjs";

test("the radio is behind by the burst, plus what the page waited before playing", () => {
  assert.equal(radioDelay(0, 2, 0), 2);
  assert.equal(radioDelay(10, 2, 9.5), 2.5);
  assert.equal(radioDelay(10, 2, 13), 0);
});

test("the live starts at the burst, a pause goes on where it was", () => {
  const info = { position: 10000, live: 9917, oldest: 5000, burst_s: 2, url: "/radio.mp3?key=k" };
  assert.deepEqual(startAt(info, null), { start: 9917, leadS: 2, url: "/radio.mp3?key=k" });
  assert.deepEqual(startAt(info, 7500.7), { start: 7500, leadS: 60, url: "/radio.mp3?key=k&from=7500" });
  assert.equal(startAt(info, 12).start, 5000);     // paused for too long
  assert.equal(startAt(info, 99999).start, 10000); // never in the future
});
