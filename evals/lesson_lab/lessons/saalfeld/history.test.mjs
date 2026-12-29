// The years and amounts of the lesson: node --test evals/lesson_lab/lessons/saalfeld/history.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { KINGS, MAN, MARK, OWNERS, PLEDGED, SILVER, SOLD } from "./history.js";
import { LAND, RIVERS, place } from "./land.js";

const lesson = JSON.parse(readFileSync(new URL("lesson.json", import.meta.url), "utf8"));
const said = lesson.steps.map((step) => step.tell ?? "").join(" ").replace(/\{\w+\}/g, "");

test("the band of years has no gap and no overlap", () => {
  OWNERS.forEach(([from, to], i) => { assert.ok(from < to); if (i) assert.equal(from, OWNERS[i - 1][1]); });
  assert.deepEqual([OWNERS[0][0], OWNERS.at(-1)[1]], [1000, 1400]);
});

test("at least five new lords, as the lesson says, without the years nobody knows about", () => {
  assert.match(said, /mindestens fünfmal einen neuen Herrn/);
  assert.equal(OWNERS.slice(1).filter(([, , who]) => who !== "unknown").length, 5);
});

test("the counts have the town for 181 years, longer than anybody else", () => {
  assert.equal(SOLD - PLEDGED, 181);
  assert.match(said, /hunderteinundachtzig Jahre/);
  const years = Object.groupBy(OWNERS, ([, , who]) => who);
  const longest = Object.entries(years).map(([who, rows]) => [rows.reduce((sum, [from, to]) => sum + to - from, 0), who]).sort((a, b) => b[0] - a[0])[0];
  assert.deepEqual(longest, [181, "counts"]);
});

test("the spoken distances in time fit the years", () => {
  assert.match(said, /Gut vierzig Jahre später schenkt Ezzos Tochter/);
  assert.equal(1056 - 1012, 44);
  assert.match(said, /sechs Jahre später steht der Erzbischof auf einmal bei Philipp/);
  assert.equal(Math.floor(1204 + 11 / 12 - (1198 + 6 / 12)), 6); // July 1198 to November 1204
  assert.match(said, /gut hundertvierzig Jahre nach deinem Pfand/);
  assert.equal(1349 - PLEDGED, 141);
  assert.match(said, /nach knapp drei Jahren ist das Pfand ausgelöst/);
});

test("the kings follow one another, and the thread has a holder or a gap for every year", () => {
  assert.equal(KINGS[0][0], PLEDGED);
  KINGS.forEach(([from], i) => { if (i) assert.ok(from > KINGS[i - 1][0]); });
  assert.ok(KINGS.at(-1)[0] < SOLD);
  // Elections and deaths from the usual tables, independent of the picture's own list.
  const reigns = { "Friedrich II.": [1212, 1250], Rudolf: [1273, 1291], Adolf: [1292, 1298], Albrecht: [1298, 1308], "Heinrich VII.": [1308, 1313], Ludwig: [1314, 1347], "Karl IV.": [1346, 1378], Wenzel: [1376, 1400] };
  for (const [from, name] of KINGS.slice(1)) if (name) assert.ok(from >= reigns[name][0] && from < reigns[name][1], name);
});

test("a thousand marks: a good 200 kg, two buckets, as heavy as three men", () => {
  const weight = (1000 * MARK) / 1000;
  assert.ok(weight > 200 && weight < 250);
  assert.ok(weight / SILVER > 20 && weight / SILVER < 24, "about 22 litres, two large buckets");
  assert.ok(Math.abs(weight / MAN - 3) < 0.2);
});

test("the map: places lie where they belong", () => {
  const [cologne, magdeburg, rothenburg] = [place(6.96, 50.94), place(11.63, 52.13), place(10.18, 49.38)];
  assert.ok(cologne[0] < -2.5 && magdeburg[1] > 1.3 && rothenburg[1] < -1.1);
  const near = (rows, [x, y]) => Math.min(...rows.flatMap((row) => row.map((_, i) => (i % 2 ? 9 : Math.hypot(row[i] - x, row[i + 1] - y)))));
  assert.ok(near(RIVERS.Rhein, cologne) < 0.12, "Cologne on the Rhine");
  assert.ok(near(RIVERS.Elbe, magdeburg) < 0.12, "Magdeburg on the Elbe");
  assert.ok(near(RIVERS.Saale, [0, 0]) < 0.12, "Saalfeld on the Saale");
  assert.ok(LAND.length > 10);
});
