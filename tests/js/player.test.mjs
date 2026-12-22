import assert from "node:assert/strict";
import { test } from "node:test";
import { PcmBuffer } from "../../pauliste/static/pcm-worklet.mjs";
import { bandsFromDb } from "../../pauliste/static/player.mjs";

const RATE = 48000;

function pcm(seconds, left, right) {
  const s = new Int16Array(Math.round(seconds * RATE) * 2);
  for (let i = 0; i < s.length; i += 2) { s[i] = left; s[i + 1] = right; }
  return s.buffer;
}
function pull(buffer, seconds) {
  const l = new Float32Array(Math.round(seconds * RATE)).fill(9), r = l.slice();
  buffer.pull(l, r);
  return [l, r];
}

test("silent until target reached", () => {
  const b = new PcmBuffer(RATE, 1.5);
  b.push(pcm(1.4, 32767, -16384));
  let [l, r] = pull(b, 0.01);
  assert.ok(l.every((v) => v === 0) && r.every((v) => v === 0));
  b.push(pcm(0.2, 32767, -16384));
  [l, r] = pull(b, 0.01);
  assert.ok(l.every((v) => Math.abs(v - 1) < 0.001), "left");
  assert.ok(r.every((v) => Math.abs(v + 0.5) < 0.001), "right");
});

test("samples come out in order, across the end of the ring", () => {
  const b = new PcmBuffer(RATE, 0.1);
  let next = 0, expected = 0;
  for (let round = 0; round < 40; round++) {
    const s = new Int16Array(4800 * 2);
    for (let i = 0; i < 4800; i++) { s[2 * i] = next % 30000; s[2 * i + 1] = -(next % 30000); next++; }
    b.push(s.buffer);
    const [l, r] = pull(b, 0.1);
    for (let i = 0; i < l.length; i++, expected++) {
      assert.equal(Math.round(l[i] * 32768), expected % 30000);
      assert.equal(Math.round(r[i] * 32768) + 0, -(expected % 30000) + 0);
    }
  }
  assert.equal(b.underruns, 0);
});

test("running dry refills to target and counts one underrun", () => {
  const b = new PcmBuffer(RATE, 1.5);
  b.push(pcm(1.5, 1000, 1000));
  pull(b, 1.6);
  pull(b, 0.5);
  assert.equal(b.underruns, 1);
  b.push(pcm(1, 1000, 1000));
  assert.equal(pull(b, 0.01)[0][0], 0);
  b.push(pcm(0.6, 1000, 1000));
  assert.ok(pull(b, 0.01)[0][0] > 0);
  assert.equal(b.underruns, 1);
});

test("flush empties without counting an underrun", () => {
  const b = new PcmBuffer(RATE, 1.5);
  b.push(pcm(2, 1000, 1000));
  pull(b, 0.1);
  b.flush();
  assert.equal(b.seconds, 0);
  assert.equal(pull(b, 0.1)[0][0], 0);
  assert.equal(b.underruns, 0);
});

test("overfull buffer trims to target, keeping the newest", () => {
  const b = new PcmBuffer(RATE, 1.5);
  b.push(pcm(2.9, 1000, 1000));
  assert.ok(Math.abs(b.seconds - 2.9) < 0.001);
  b.push(pcm(1.5, 2000, 2000));
  assert.ok(Math.abs(b.seconds - 1.5) < 0.001);
  assert.equal(Math.round(pull(b, 0.01)[0][0] * 32768), 2000);
});

test("bandsFromDb", () => {
  const db = new Float32Array(2048).fill(-Infinity);
  assert.deepEqual(bandsFromDb(db, RATE), new Array(48).fill(0));
  db[Math.round(1000 / (RATE / 4096))] = 0;
  const bands = bandsFromDb(db, RATE);
  const k = Math.floor(48 * Math.log(1000 / 40) / Math.log(11000 / 40));
  assert.equal(bands[k], 1);
  assert.equal(bands[0], 0);
  assert.equal(bandsFromDb(new Float32Array(2048).fill(-30), RATE)[20], 0.5);
});

test("clock drift is absorbed when tracks follow each other without a gap", () => {
  const rate = RATE / 10; // ten times less to compute, same clocks
  for (const ppm of [300, -300]) {
    const b = new PcmBuffer(rate, 1.5);
    b.push(pcm(0.15, 8000, -8000));
    let owed = 0;
    const chunk = 480, l = new Float32Array(chunk), r = l.slice();
    for (let i = 0; i < 10 * 3600; i++) { // one hour, by tenths of a second
      owed += chunk * (1 + ppm / 1e6);
      const n = Math.floor(owed);
      owed -= n;
      b.push(pcm(n / RATE, 8000, -8000));
      b.pull(l, r);
    }
    assert.equal(b.underruns, 0, `${ppm} ppm`);
    assert.ok(Math.abs(b.seconds - 1.5) < 0.3, `${ppm} ppm: ${b.seconds} s waiting`);
    assert.ok(l.every((v) => Math.abs(v - 8000 / 32768) < 1e-4) && r.every((v) => Math.abs(v + 8000 / 32768) < 1e-4));
  }
});

test("the drift correction leaves the sound clean", () => {
  const b = new PcmBuffer(RATE, 1.5), chunk = 4800, l = new Float32Array(chunk), r = l.slice();
  let t = 0, last = null, worst = 0;
  const tone = (n) => {
    const s = new Int16Array(n * 2);
    for (let i = 0; i < n; i++, t++) s[2 * i] = s[2 * i + 1] = Math.round(16000 * Math.sin(2 * Math.PI * 440 * t / RATE));
    return s.buffer;
  };
  b.push(tone(1.9 * RATE)); // 0.4 s late: corrected at full strength
  for (let i = 0; i < 200; i++) {
    b.push(tone(chunk));
    b.pull(l, r);
    for (const v of l) { if (last !== null) worst = Math.max(worst, Math.abs(v - last)); last = v; }
  }
  assert.ok(b.seconds < 1.9, "moves towards the target");
  assert.ok(worst < 1.02 * (16000 / 32768) * 2 * Math.PI * 440 / RATE, `jump of ${worst}`);
});

test("bandsFromDb: narrow low bands follow the curve instead of repeating one bin", () => {
  // 128 bands: below ~200 Hz several bands share one FFT bin. They used to copy it, which
  // drew the bass as flat steps; between two bins they now take the value in between.
  const hz = RATE / 2 / 2048, db = new Float32Array(2048);
  for (let i = 0; i < db.length; i++) db[i] = -60 + Math.min(60, (i * hz) / 4); // rises 1 dB every 4 Hz
  const bands = bandsFromDb(db, RATE, 128);
  const low = bands.slice(0, 20);
  for (let i = 1; i < low.length; i++) assert.ok(low[i] > low[i - 1], `band ${i} repeats band ${i - 1}`);
});

test("bandsFromDb: the band count is the caller's", () => {
  assert.equal(bandsFromDb(new Float32Array(2048).fill(-30), RATE, 120).length, 120);
});
