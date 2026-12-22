import assert from "node:assert/strict";
import { test } from "node:test";
import { radioDelay } from "../../pauliste/static/radio.mjs";

test("the radio is behind by the burst, plus what the page waited before playing", () => {
  assert.equal(radioDelay(0, 2, 0), 2);
  assert.equal(radioDelay(10, 2, 9.5), 2.5);
  assert.equal(radioDelay(10, 2, 13), 0);
});
