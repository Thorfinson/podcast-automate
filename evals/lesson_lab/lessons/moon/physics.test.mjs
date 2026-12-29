// node --test evals/lesson_lab/lessons/moon/physics.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import * as p from "./physics.js";

const near = (value, wanted, part = 0.01) => assert.ok(Math.abs(value - wanted) <= Math.abs(wanted) * part, `${value} is not ${wanted} within ${part * 100} %`);
const KMS = 7.905; // One unit of speed in km/s.
const lesson = JSON.parse(readFileSync(new URL("./lesson.json", import.meta.url), "utf8"));
const words = JSON.stringify(lesson);
const says = (text) => assert.ok(words.includes(text), `the lesson no longer says "${text}"`);

test("a piece on a circle stays on it, and energy is kept on an egg-shaped way", () => {
  let state = [2, 0, 0, p.speedAround(2)];
  for (let i = 0; i < 2000; i += 1) { state = p.advance(state, 0.05); near(Math.hypot(state[0], state[1]), 2, 1e-4); }
  const energy = ([x, y, vx, vy]) => (vx * vx + vy * vy) / 2 - 1 / Math.hypot(x, y);
  const first = [2, 0, 0, 0.85];
  near(energy(p.way(first).at(-1)), energy(first), 1e-3);
});

test("slow pieces fall back, the fastest are gone, what is between stays: said beforehand and then flown", () => {
  for (const [speed, kind] of [[0, "falls"], [0.3, "falls"], [0.56, "falls"], [0.6, "stays"], [0.707, "stays"], [0.98, "stays"], [1.01, "leaves"], [1.3, "leaves"]]) {
    const start = [2, 0, 0, speed];
    assert.equal(p.fate(start).kind, kind, `speed ${speed}`);
    const last = p.way(start).at(-1);
    const r = Math.hypot(last[0], last[1]);
    if (kind === "falls") assert.ok(r < 1);
    if (kind === "leaves") assert.ok(r > 40);
    if (kind === "stays") near(Math.hypot(last[0] - 2, last[1]) + 1, 1, 0.12);
  }
});

test("a throw straight up falls back or is gone, but never stays", () => {
  for (let speed = 0.1; speed < 1.6; speed += 0.1) assert.notEqual(p.fate([2, 0, speed, 0]).kind, "stays");
});

test("the way seen beforehand agrees with the fate for the whole cloud, and each fate is there", () => {
  const all = p.debris(400);
  const count = { falls: 0, stays: 0, leaves: 0 };
  for (const piece of all) {
    count[piece.kind] += 1;
    const lowest = Math.min(...p.way(piece.state).map(([x, y]) => Math.hypot(x, y)));
    assert.equal(lowest < 1.005, piece.kind === "falls" || piece.nearest < 1.005, JSON.stringify(piece));
  }
  for (const [kind, number] of Object.entries(count)) assert.ok(number > 50, `${kind}: ${number}`);
});

test("a hit in the middle, a slanted one and a miss, and both sides alike", () => {
  assert.equal(p.outcome(p.meet(-6, 0).slant), "middle");
  assert.equal(p.outcome(p.meet(-6, 1.9).slant), "graze");
  assert.equal(p.outcome(p.meet(-6, 3.2).slant), "miss");
  near(p.meet(-6, 1.7).slant, p.meet(-6, -1.7).slant, 1e-9);
  // The best known models have about 45 degrees and little more than the speed of falling, 9 to 10 km/s.
  const { points, slant } = p.meet(-6, 1.9);
  near(slant, Math.SQRT1_2, 0.06);
  const [, , vx, vy] = points.at(-1);
  assert.ok(Math.hypot(vx, vy) * KMS > 9 && Math.hypot(vx, vy) * KMS < 10);
});

test("the day grows from about five hours to twenty-four while the Moon moves out", () => {
  says("ungefähr fünf Stunden");
  near(p.dayHours(p.MOON.born), 5, 0.06);
  near(p.dayHours(p.MOON.today), 24, 1e-6);
  let before = 0;
  for (let r = 4; r < 60; r += 1) { assert.ok(p.dayHours(r) > before); before = p.dayHours(r); }
});

test("the Earth turns faster than the Moon goes around, from the start until today", () => {
  says("Sie dreht sich sogar schneller, als der Mond um sie kreist.");
  for (let u = 0; u <= 1; u += 0.05) assert.ok(p.earthTurn(p.distanceAt(u)) > p.moonTurn(p.distanceAt(u)));
});

test("turning the Earth leads from the impact to today, always forward", () => {
  near(p.yearsAgo(p.distanceAt(0)), 4.5);
  assert.ok(Math.abs(p.yearsAgo(p.distanceAt(1))) < 1e-9);
  let before = 0;
  for (let u = 0; u <= 1; u += 0.01) { assert.ok(p.distanceAt(u) > before); before = p.distanceAt(u); }
  // About 2.5 thousand million years ago it was 320,000 km away, from the layers of old rock (Lantink 2022).
  const then = [...Array(1000).keys()].map((i) => p.distanceAt(i / 1000)).find((r) => p.yearsAgo(r) < 2.46);
  near(then * p.KM, 321800, 0.1);
});

test("the numbers the lesson says", () => {
  says("fast dreieinhalbtausend Kilometer dick");
  near(p.MOON.radius * 2 * p.KM, 3475);
  says("fast vierhunderttausend Kilometer weit weg");
  near(p.MOON.today * p.KM, 384400);
  says("jedes Jahr um knapp vier Zentimeter");
  assert.equal(p.MOON.perYear, 3.8);
  says("ungefähr tausendsiebenhundert Kilometer unter der Erdoberfläche");
  near((1 - p.CENTRE) * p.KM, 1700, 0.02);
  says("fast acht Kilometer in jeder Sekunde");
  near(p.speedAround(1) * KMS, 7.9);
  says("schneller, als der Mars sich dreht");
  assert.ok(p.PHOBOS.round < p.PHOBOS.marsDay);
});
