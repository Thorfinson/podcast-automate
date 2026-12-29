// The picture of "Warum fällt der Mond nicht herunter?". It knows views and cues, and tells the player what the learner
// did; it has no clock, sound or network of its own. What moves by gravity is computed in physics.js; what things look
// like is in draw.js. A view is set up once; a cue, named in lesson.json, changes it while the voice speaks.
import * as p from "./physics.js";
import { BLUE, FAINT, FATES, INK, PAPER, RED, YELLOW, createPen, mix } from "./draw.js";

const TURN = 2 * Math.PI;
const { MOON, THEIA, PHOBOS } = p;
const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const smooth = (t) => t * t * (3 - 2 * t);
const wrap = (angle) => ((((angle + Math.PI) % TURN) + TURN) % TURN) - Math.PI;
const number = (value) => Math.round(value).toString().replace(/\B(?=(\d{3})+$)/g, ".");
const NAMES = { falls: "fällt zurück", stays: "bleibt oben", leaves: "ist weg" };
const ROCK = ["#c9573a", "#8073b5", "#e08a4b", "#a0503c"];

export function createScene(canvas) {
  const pen = createPen(canvas);
  const { g, cam, X, Y, at } = pen;
  const listeners = new Map();
  const on = (name, fn) => {
    if (!listeners.has(name)) listeners.set(name, new Set());
    listeners.get(name).add(fn);
    return () => listeners.get(name).delete(fn);
  };
  const emit = (name, detail = {}) => [...(listeners.get(name) ?? [])].forEach((fn) => fn(detail));

  // --- time ---------------------------------------------------------------------------------------------------------
  let [time, tasks] = [0, []];
  const after = (seconds, fn) => tasks.push({ t: -seconds, fn });
  /** Moves values of an object; a later move of the same value replaces an earlier one. */
  function to(target, values, seconds, ease = smooth) {
    for (const task of tasks) if (task.target === target) for (const key of Object.keys(values)) delete task.values[key];
    if (!seconds) return Object.assign(target, values);
    const from = Object.fromEntries(Object.keys(values).map((key) => [key, target[key]]));
    tasks.push({ t: 0, seconds, target, from, values: { ...values }, ease });
    return target;
  }
  function pass(dt) {
    const now = tasks;
    tasks = [];
    for (const task of now) {
      task.t += dt;
      if (task.fn) { if (task.t >= 0) task.fn(); else tasks.push(task); continue; }
      const done = task.ease(Math.min(1, task.t / task.seconds));
      for (const key of Object.keys(task.values)) task.target[key] = task.from[key] + (task.values[key] - task.from[key]) * done;
      if (task.t < task.seconds) tasks.push(task);
    }
  }

  // --- what there is ------------------------------------------------------------------------------------------------
  let w; // The world of the current view.
  const learner = { impacts: [], throws: [], guess: null }; // Only for this visit; the live agent hears of it.
  const fresh = () => ({
    earth: { x: 0, y: 0, spin: 0.4, turn: 0, glow: 0, land: 1, bare: 0, water: 0, tide: 0, bulge: 0, jolt: 0, show: 1 },
    moon: { r: 3.1, at: Math.PI / 2, turn: 0, size: MOON.radius, hot: 0, show: 0 },
    person: { show: 0 }, boat: { show: 0 }, clouds: { show: 0, rain: 0 },
    arrows: { earthPull: 0, moonPull: 0, run: 0, you: 0, forward: 0 },
    names: { earthPull: 0, moonPull: 0, run: 0, equal: 0, forward: 0 },
    ago: { value: 0, show: 0 }, sky: { show: 0 }, note: { text: "", show: 0, until: 0 },
    trail: { show: 0, r: 3.1 }, label: { text: "", show: 0 }, day: { show: 0 }, measure: { show: 0 },
    theia: null, cloud: null, throwing: null, mars: null, guess: null, dial: null, dragging: null, walkers: null, bent: null, dance: null, pulls: null, light: null, impact: null,
    frame: null, view: null,
  });
  w = fresh();
  let mode = null;
  let touched = false; // Whether the learner has taken hold in this turn; until then a finger shows how.

  // --- the camera ---------------------------------------------------------------------------------------------------
  const room = { left: 0, top: 0, right: 0, bottom: 0 };
  const eye = { x: 0, y: 0, zoom: Math.log(60), vx: 0, vy: 0, vz: 0 };
  let pace = 2.6;
  const tall = () => cam.height - room.top - room.bottom > cam.width - room.left - room.right;
  /** A frame says which part of the world must be seen: middle, width and height, and pixels to keep free. */
  const frames = {
    today: () => ({ x: 0, y: 1.72, w: 4.4, h: 4.5 }),
    young: () => (tall() ? { x: -1.7, y: 0, w: 8.6, h: 8.4, top: 90 } : { x: -1.3, y: 0, w: 12.6, h: 7.9, top: 24 }),
    debris: () => (tall() ? { x: 0.7, y: 0, w: 8, h: 8.8, top: 130 } : { x: 0.5, y: 0, w: 11, h: 7.7, top: 74 }),
    cloud: () => ({ x: 0, y: 0, w: tall() ? 9.2 : 13, h: tall() ? 11 : 9.4, top: 30 }),
    near: () => ({ x: 0, y: 0, w: 9.9, h: 9.9, top: 16 }),
    dial: () => { const r = Math.max(4.95, w.moon.r * 1.1); return { x: 0, y: 0, w: 2 * r, h: 2 * r, top: 16 }; },
    far: () => ({ x: 0, y: 0, w: 134, h: 134, top: 16 }),
    mars: () => ({ x: 0, y: 0, w: tall() ? 8.4 : 9, h: tall() ? 9.4 : 8.2, top: 20 }),
    globe: () => ({ x: 0, y: 0.2, w: 3.1, h: 3.6 }),
    bent: () => ({ x: 0, y: 0, w: 8.4, h: 8.4 }),
    dance: () => ({ x: 0, y: 0, w: 9.8, h: 9.8 }),
    pulls: () => ({ x: 1.1, y: 0, w: 7.8, h: 5 }),
  };
  function aimAt() {
    const f = frames[w.frame]();
    const [left, top, right, bottom] = [room.left, room.top + (f.top ?? 0), cam.width - room.right, cam.height - room.bottom];
    const zoom = Math.log(Math.max(1, Math.min((right - left) / f.w, (bottom - top) / f.h)));
    // The middle of the free part is where the frame's middle belongs; the camera itself always looks at the screen's.
    return { x: f.x, y: f.y, zoom, px: (left + right) / 2, py: (top + bottom) / 2 };
  }
  const middle = { px: 0, py: 0 };
  function look(dt, jump) {
    const goal = aimAt();
    if (jump) {
      Object.assign(eye, { x: goal.x, y: goal.y, zoom: goal.zoom, vx: 0, vy: 0, vz: 0 });
      Object.assign(middle, { px: goal.px, py: goal.py });
    }
    for (const [key, speed] of [["x", "vx"], ["y", "vy"], ["zoom", "vz"]]) {
      eye[speed] += (pace * pace * (goal[key] - eye[key]) - 2 * pace * eye[speed]) * dt;
      eye[key] += eye[speed] * dt;
    }
    const close = 1 - Math.exp(-dt * 4);
    middle.px += (goal.px - middle.px) * close;
    middle.py += (goal.py - middle.py) * close;
    Object.assign(cam, { x: eye.x, y: eye.y, scale: Math.exp(eye.zoom), middle: [middle.px, middle.py] });
  }
  const up = () => (Math.PI / 2) * cam.flip;

  // --- helpers of the views -----------------------------------------------------------------------------------------
  function note(text, seconds = 3) {
    w.note.text = text;
    to(w.note, { show: 1 }, 0.3);
    const mine = (w.note.turn = (w.note.turn ?? 0) + 1);
    if (seconds) after(seconds, () => { if (w.note.turn === mine) to(w.note, { show: 0 }, 0.4); });
  }
  const quiet = (seconds = 0.4) => { for (const part of [w.arrows, w.names]) to(part, Object.fromEntries(Object.keys(part).map((key) => [key, 0])), seconds); };
  const grow = (key, seconds = 0.7) => to(w.arrows, { [key]: 1 }, seconds, (t) => 1 - (1 - t) ** 3 * Math.cos(4 * t));
  function take(what) { mode = what; touched = false; }
  const moonAt = () => at(w.moon.r, w.moon.at);

  // --- the views ----------------------------------------------------------------------------------------------------
  /** Each view says how the world stands when it begins; `jump` is set when the learner came from elsewhere. */
  const views = {
    today(jump) {
      if (jump) { cam.flip = 1; w = fresh(); }
      w.frame = "today";
      quiet();
      Object.assign(w, { mars: null, cloud: null, throwing: null, theia: null, guess: null, dial: null, dragging: null });
      to(w.earth, { land: 1, glow: 0, water: 0, tide: 0, bare: 0, turn: 0 }, jump ? 0 : 1);
      w.moon.size = MOON.radius;
      if (jump || w.view !== "far") Object.assign(w.moon, { r: 3.1, at: up() - 0.42, turn: 0.055, hot: 0, show: 1 });
      to(w.person, { show: 1 }, jump ? 0 : 0.8);
      to(w.trail, { show: 0 }, 0);
    },
    young(jump) {
      if (jump) { cam.flip = 1; w = fresh(); w.moon.show = 0; }
      w.frame = "young";
      quiet(0.3);
      to(w.person, { show: 0 }, 0.4);
      to(w.moon, { show: 0 }, 0.4);
      to(w.earth, { land: 0, glow: 1, water: 0, turn: 0.12 }, jump ? 0 : 0.8);
      to(w.ago, { value: p.AGE, show: 1 }, jump ? 0 : 0.6);
    },
    debris(jump) {
      if (jump || !w.cloud) { w = fresh(); scatter(); }
      w.frame = "debris";
      Object.assign(w.earth, { glow: 1, land: 0, bare: 0, water: 0 });
      Object.assign(w.moon, { show: 0 });
      to(w.earth, { turn: 0.5 }, 1);
      to(w.ago, { value: p.AGE, show: 0 }, 0.5);
      w.theia = null;
    },
    cloud(jump) {
      if (jump || !w.cloud || w.cloud.phase !== "wait") { w = fresh(); scatter(); }
      w.frame = "cloud";
      Object.assign(w.earth, { glow: 1, land: 0, water: 0, turn: 0.5 });
      Object.assign(w.moon, { show: 0 });
      if (w.throwing) { w.throwing.open = false; to(w.throwing, { show: 0 }, 1.2); }
      to(w.cloud, { faint: 0 }, 1);
    },
    tide(jump) {
      if (jump || !w.moon.show) w = Object.assign(fresh(), {});
      w.frame = "near";
      w.cloud = null;
      quiet();
      to(w.label, { show: 0 }, 0.5);
      Object.assign(w.earth, jump ? { glow: 1, land: 0 } : { land: 0 });
      Object.assign(w.moon, jump ? { r: MOON.born, at: 0.9 * cam.flip, size: MOON.radius, show: 1, hot: 0 } : { size: MOON.radius });
      to(w.moon, { r: MOON.born, turn: 0.3, hot: 0 }, jump ? 0 : 1);
      to(w.trail, { show: 0.7, r: MOON.born }, 0.8);
      after(0.5, () => to(w.sky, { show: 1 }, 0.8));
    },
    spin(jump) {
      if (jump || !w.earth.water) { w = fresh(); Object.assign(w.earth, { land: 0, bare: 1, glow: 0, water: 1, tide: 0.16, bulge: 0.6 }); Object.assign(w.moon, { r: MOON.born, at: 0.6, show: 1 }); }
      w.frame = "near";
      quiet();
      w.dragging = null;
      to(w.moon, { r: MOON.born, turn: 0.26 }, 1.2);
      to(w.trail, { show: 0.7, r: MOON.born }, 0.5);
      w.earth.lead = 0;
    },
    far(jump) {
      if (jump || !w.earth.land) { w = fresh(); }
      Object.assign(w.earth, { land: 1, bare: 0, glow: 0, water: 0, tide: 0, turn: 0.4 });
      Object.assign(w.moon, { r: MOON.today, show: 1, turn: 0.03, at: jump ? 0.5 * cam.flip : w.moon.at });
      if (jump) to(w.trail, { show: 0.7, r: MOON.today }, 0);
      w.frame = "far";
      pace = 2.6;
      w.marks = w.moon.at + 2.4;
      w.dial = null;
      to(w.day, { show: 0 }, 0.6);
      to(w.ago, { value: 0, show: 0 }, 0.6);
      after(0.4, () => to(w.measure, { show: 1 }, 0.8));
    },
    mars(jump) {
      if (jump || !w.mars) {
        w = fresh();
        w.earth.show = 0;
        w.mars = { spin: 0, bulge: 0.4, lag: 0, tide: 0.09, r: PHOBOS.distance, at: 0.4, rate: 1, show: 1, lines: 0, broken: null, from: null, called: 1 };
        cam.flip = 1;
      }
      w.frame = "mars";
    },
    throw() { w = fresh(); scatter(); views.debris(false); w.cloud.pieces = w.cloud.pieces.filter((_, i) => i % 6 === 0); },
    globe() { cam.flip = 1; w = fresh(); Object.assign(w, { frame: "globe", walkers: { t: 0 } }); w.earth.show = 0; },
    bent() { cam.flip = 1; w = fresh(); Object.assign(w, { frame: "bent", bent: { show: 1 } }); Object.assign(w.moon, { r: 3, at: 2.4, turn: 0.42, show: 1 }); },
    dance() { cam.flip = 1; w = fresh(); Object.assign(w, { frame: "dance", dance: { at: 0.2 } }); },
    pulls() { cam.flip = 1; w = fresh(); Object.assign(w, { frame: "pulls", pulls: { t: 0 } }); Object.assign(w.earth, { water: 1, tide: 0.2, bulge: 0 }); Object.assign(w.moon, { r: 4, at: 0, show: 1 }); },
  };
  function scatter() {
    w.cloud = { phase: "wait", drift: 0, tint: 0, pulls: 0, lit: { falls: 0, stays: 0, leaves: 0 }, pieces: p.debris(cam.small ? 320 : 460), t: 0 };
    for (const piece of w.cloud.pieces) Object.assign(piece, { clear: 1, angle: 6 * piece.tint });
    w.cloud.faint = 0;
  }
  const veil = { show: 0 }; // Between two pictures that do not flow into each other the paper goes blank for a moment.
  function view(name, jump) {
    const other = w.view !== name;
    mode = null;
    if (jump) tasks = [];
    if (other && !jump && (name === "mars" || w.mars)) {
      to(veil, { show: 1 }, 0.4);
      return after(0.45, () => view(name, true));
    }
    if (jump || other) {
      views[name](jump);
      w.view = name;
    }
    if (jump) {
      look(0, true);
      veil.show = 1;
      to(veil, { show: 0 }, 0.35);
    }
  }

  // --- the cues -----------------------------------------------------------------------------------------------------
  const cues = {
    pull() { grow("earthPull"); to(w.names, { earthPull: 1 }, 0.6); },
    you() { grow("you"); },
    back() {
      quiet(0.4);
      to(w.person, { show: 0 }, 1);
      to(w.ago, { show: 1 }, 0.5);
      to(w.ago, { value: p.AGE }, 5.2);
      to(w.earth, { turn: -3.4 }, 1.2);
      to(w.moon, { turn: -2.6, r: 1.75 }, 4.2);
      w.frame = "young";
      pace = 1.1;
      after(3, () => { to(w.earth, { land: 0, glow: 1 }, 2); to(w.moon, { show: 0 }, 0.9); });
      after(4.6, () => { to(w.earth, { turn: -0.12 }, 1); pace = 2.6; });
    },
    theia() { approach(4); },
    aim() { if (!w.theia) approach(1.2); w.theia.aiming = true; to(w.theia, { path: 1 }, 0.6); take("aim"); },
    throw() {
      w.throwing = { show: 1, open: true, chunk: [2.1, 0], pull: [0.12, 0.42], ready: 0, thrown: [], found: {}, last: null, count: 0 };
      to(w.throwing, { ready: 1 }, 0.5);
      to(w.cloud, { faint: 1 }, 0.8);
      take("throw");
    },
    all() {
      const { cloud } = w;
      cloud.phase = "fly";
      const [c, s] = [Math.cos(cloud.drift), Math.sin(cloud.drift)];
      for (const piece of cloud.pieces) { const [x, y, vx, vy] = piece.state; piece.state = [x * c - y * s, x * s + y * c, vx * c - vy * s, vx * s + vy * c]; }
      cloud.drift = 0;
      to(cloud, { pulls: 1 }, 0.4);
      after(2.6, () => to(cloud, { pulls: 0 }, 0.5));
    },
    slow() { light("falls"); },
    gone() { light("leaves"); },
    stay() { light("stays"); },
    clump() { gather(); },
    moon() { w.label.text = "Unser Mond"; to(w.label, { show: 1 }, 0.5); to(w.moon, { hot: 0 }, 2.4); w.moon.called = 1; to(w.moon, { called: 0 }, 1.6); },
    title() {},
    cool() {
      to(w.sky, { show: 0 }, 0.6);
      to(w.clouds, { show: 1 }, 0.8);
      after(0.6, () => { w.clouds.rain = 1; });
      to(w.earth, { glow: 0, bare: 1 }, 3.2);
      after(1.8, () => to(w.earth, { water: 1 }, 1.6));
      after(3.8, () => { w.clouds.rain = 0; to(w.clouds, { show: 0 }, 0.9); });
      to(w.moon, { turn: 0.12 }, 3);
    },
    earthpull() { grow("earthPull"); to(w.names, { earthPull: 1 }, 0.6); },
    moonpull() { grow("moonPull"); to(w.names, { moonPull: 1 }, 0.6); after(1.7, () => to(w.names, { equal: 1 }, 0.6)); },
    water() { w.earth.bulge = w.moon.at; to(w.earth, { tide: 0.24 }, 1.6); },
    drag() { quiet(); if (!w.earth.water) Object.assign(w.earth, { water: 1, glow: 0, bare: 1 }); if (w.earth.tide < 0.2) to(w.earth, { tide: 0.24 }, 0.6); to(w.sky, { show: 0 }, 0.3); to(w.moon, { turn: 0 }, 0.5); w.dragging = { swept: 0, from: null, done: false }; take("drag"); },
    spin() { to(w.earth, { turn: 0.57 }, 1.2); to(w.boat, { show: 1 }, 0.6); },
    lead() { to(w.earth, { lead: 0.5, tide: 0.28 }, 3); },
    forward() { grow("moonPull"); after(1.6, () => { grow("forward"); to(w.names, { forward: 1 }, 0.6); }); after(3.4, () => to(w.moon, { r: 4.45 }, 7)); },
    dial() { startDial(); take("dial"); },
    home() {
      to(w.measure, { show: 0 }, 0.4);
      to(w.moon, { show: 0 }, 0.5);
      to(w.trail, { show: 0 }, 0.4);
      after(0.5, () => { views.today(false); w.view = "today"; Object.assign(w.moon, { show: 0, r: 3.1, at: up() - (tall() ? 0.62 : 1), turn: tall() ? 0.045 : 0.065 }); });
      after(1.5, () => { to(w.moon, { show: 1 }, 0.6); to(w.trail, { show: 0.8, r: 3.1 }, 0.6); });
      after(2.4, () => { grow("run"); to(w.names, { run: 1 }, 0.5); });
    },
    both() { to(w.arrows, { run: 0 }, 0.4); to(w.names, { run: 0 }, 0.4); grow("earthPull"); to(w.names, { earthPull: 1 }, 0.5); after(1.3, () => { grow("moonPull"); to(w.names, { moonPull: 1 }, 0.5); }); },
    away() { quiet(); w.trail.r = w.moon.r; to(w.trail, { show: 0.8 }, 0.2); to(w.moon, { r: 3.62 }, 6); },
    fast() { to(w.mars, { called: 0 }, 0.6); },
    lag() { to(w.mars, { lag: 0.55, lines: 1 }, 1.6); },
    guess() {
      const { mars } = w;
      if (!mars.lag) to(mars, { lag: 0.55 }, 0.8);
      // It comes to rest at the lower left, where the three ways have room.
      const goal = mars.at + ((((3.9 - mars.at) % TURN) + TURN) % TURN);
      to(mars, { rate: 0, lines: 0.35 }, 0.1);
      to(mars, { at: goal < mars.at + 0.5 ? goal + TURN : goal }, 1.6);
      after(1.7, () => { w.guess = { from: mars.at, show: 0, chosen: null }; to(w.guess, { show: 1 }, 0.7); take("guess"); });
    },
    phobos() {
      const { mars } = w;
      if (w.guess) to(w.guess, { show: 0.25 }, 0.6);
      Object.assign(mars, { lag: 0.55, lines: 0, from: mars.at, trail: [] });
      to(mars, { rate: 1 }, 0.8);
      to(mars, { r: 1.72 }, 8.5, (t) => t * t * 0.6 + t * 0.4);
    },
    break() {
      const { mars } = w;
      if (w.guess) to(w.guess, { show: 0 }, 0.5);
      const roll = p.dice(9);
      const { r, at: angle } = mars;
      mars.broken = Array.from({ length: 170 }, () => ({ r: r + (roll() - 0.6) * 0.34, at: angle + (roll() - 0.5) * 0.14, size: 0.02 + 0.045 * roll() ** 2, tint: roll(), own: (roll() - 0.5) * 0.5, sink: roll() < 0.3 ? 0.05 + 0.1 * roll() : 0 }));
      emit("broken");
    },
    curve() { view("bent", true); },
  };
  /** Which way the mountain of water points that lies nearer to this angle; the other one lies opposite. */
  const nearBulge = (angle) => w.earth.bulge - Math.round((w.earth.bulge - angle) / Math.PI) * Math.PI;
  const light = (kind) => { const { cloud } = w; to(cloud, { tint: 1 }, 0.8); to(cloud.lit, Object.fromEntries(Object.keys(cloud.lit).map((key) => [key, key === kind ? 1 : 0])), 0.5); };

  // The other body, and how it meets the Earth.
  function approach(seconds) {
    const left = pen.back(0, cam.middle[1])[0];
    const rest = Math.max(-6.4, left + 1.15);
    w.theia = { x: left - 2, y: 0.25, rest, path: 0, aiming: false, flying: null, spin: 0, name: 1, show: 1 };
    to(w.theia, { x: rest }, seconds, (t) => 1 - (1 - t) ** 3);
  }
  function release() {
    const { theia } = w;
    mode = null;
    Object.assign(theia, { aiming: false, name: 0 });
    const { points, slant } = p.meet(theia.x, theia.y);
    theia.flying = { points, slant, i: 0, kind: p.outcome(slant) };
    to(theia, { path: 0.4 }, 0.3);
    learner.impacts.push(theia.flying.kind);
    emit("launched");
  }
  function hit() {
    const { theia } = w;
    const { kind } = theia.flying;
    const [x, y] = [theia.x, theia.y];
    theia.flying = null;
    const angle = Math.atan2(y, x);
    w.impact = { x: x * 0.72, y: y * 0.72, t: 0 };
    w.earth.jolt = 1;
    to(w.earth, { jolt: 0 }, 1.6, (t) => 1 - (1 - t) ** 2 * Math.cos(16 * t));
    emit("crash", { kind });
    if (kind === "middle") {
      theia.path = 0;
      to(theia, { x: x * 0.3, y: y * 0.3, r: 0.2, show: 0 }, 0.5);
      note("Volltreffer. Fast alles bleibt in der Erde stecken, kein Mond.", 3);
      after(2.7, () => { emit("impact", { kind }); approach(1); after(1, () => cues.aim()); });
      return;
    }
    // Whether it came from above or below decides which way everything turns afterwards. The picture always turns with
    // the numbers; coming from above simply means that we look at it from the south.
    if (y > 0) { cam.flip *= -1; w.impact.y *= -1; }
    w.theia = null;
    scatter();
    const [fx, fy] = [Math.cos(angle) * 1.05, Math.sin(angle) * 1.05 * (y > 0 ? -1 : 1)];
    for (const piece of w.cloud.pieces) piece.born = [fx, fy];
    w.cloud.spread = 0;
    to(w.cloud, { spread: 1 }, 2.1, (t) => 1 - (1 - t) ** 3);
    to(w.earth, { turn: 0.9 }, 0.8);
    note("Gestreift! Überall Trümmer.", 2.6);
    after(2.5, () => emit("impact", { kind: "graze" }));
  }

  // The learner's own throws.
  const speedOf = ([x, y]) => [x / 2.2, y / 2.2]; // An arrow of 2.2 Earth radii means the speed 1.
  function launch() {
    const { throwing } = w;
    const [vx, vy] = speedOf(throwing.pull);
    const state = [...throwing.chunk, vx, vy];
    const { kind, round } = p.fate(state);
    throwing.thrown.push({ state, kind, trail: [[...throwing.chunk]], t: 0, round, over: false, rest: null, clear: 1 });
    throwing.count += 1;
    learner.throws.push(kind);
    Object.assign(throwing, { ready: 0, pull: [0.12, 0.42] });
    to(w.note, { show: 0 }, 0.2);
    emit("threw");
    after(0.7, () => { if (Object.keys(throwing.found).length < 3 && throwing.open) to(throwing, { ready: 1 }, 0.3); });
  }
  const ADVICE = { // What to try when the learner's last piece did one thing and another is still missing.
    stays: { falls: "Zieh etwas länger, und zur Seite", leaves: "Zieh etwas kürzer, und zur Seite", stays: "" },
    leaves: { falls: "Zieh den Pfeil ganz lang", stays: "Zieh den Pfeil ganz lang", leaves: "" },
    falls: { stays: "Zieh ihn ganz kurz", leaves: "Zieh ihn ganz kurz", falls: "" },
  };
  function found(piece) {
    const { throwing } = w;
    piece.over = true;
    const first = !throwing.found[piece.kind];
    throwing.found[piece.kind] ??= { t: time };
    if (!throwing.open) return;
    emit("thrown", { kind: piece.kind, first });
    const missing = ["stays", "leaves", "falls"].find((kind) => !throwing.found[kind]);
    if (!missing) { mode = null; to(throwing, { ready: 0 }, 0.3); after(1.5, () => emit("thrown", { kind: "all" })); }
    else if (!first) note(ADVICE[missing][piece.kind], 6);
  }
  function flyThrown(dt) {
    for (const piece of w.throwing.thrown) {
      if (piece.gone) continue;
      let left = dt * 4.6;
      while (left > 0) {
        const h = Math.min(left, 0.03 * Math.hypot(piece.state[0], piece.state[1]) ** 1.5);
        piece.state = p.advance(piece.state, h);
        left -= h;
        piece.t += h;
        if (Math.hypot(piece.state[0], piece.state[1]) < 1) break;
      }
      const [x, y] = piece.state;
      const r = Math.hypot(x, y);
      if (!piece.over || piece.kind !== "stays") { const [lx, ly] = piece.trail.at(-1); if (Math.hypot(x - lx, y - ly) > 0.06) piece.trail.push([x, y]); }
      if (r < 1) { piece.gone = true; w.impact = { x, y, t: 0.25, small: true }; emit("plop"); found(piece); }
      else if (piece.kind === "leaves" && !piece.over && (r > 5.4 || piece.t > 12)) found(piece);
      else if (piece.kind === "leaves" && r > 30) piece.gone = true;
      else if (piece.kind === "stays" && !piece.over && piece.t > Math.min(piece.round, 16)) { piece.rest = p.way(piece.state).map(([a, b]) => [a, b]); found(piece); }
    }
  }

  // The cloud, and how the Moon grows from what stayed.
  function gather() {
    const { cloud } = w;
    if (cloud.phase === "wait") cues.all();
    to(cloud, { tint: 1, pulls: 0 }, 0.4);
    to(cloud.lit, { falls: 0, stays: 0, leaves: 0 }, 0.6);
    cloud.phase = "clump";
    cloud.t = 0;
    cloud.mass = 0;
    Object.assign(w.moon, { r: MOON.born, at: -0.6, turn: 0.62, size: 0.05, hot: 1, show: 0 });
    to(w.moon, { show: 1 }, 1.2);
    const stay = cloud.pieces.filter((piece) => piece.kind === "stays");
    cloud.total = stay.length;
    stay.forEach((piece, i) => {
      const [x, y] = piece.state;
      piece.polar = { r: Math.hypot(x, y), off: wrap(Math.atan2(y, x) - w.moon.at), when: 1.6 + 3.9 * ((i * 0.618) % 1) };
    });
  }
  function flyCloud(dt) {
    const { cloud } = w;
    if (cloud.phase === "wait") { cloud.drift += dt * 0.07; return; }
    cloud.t += dt;
    for (const piece of cloud.pieces) {
      if (piece.gone) continue;
      if (cloud.phase === "clump" && piece.polar) {
        const { r, off, when } = piece.polar;
        const done = smooth(Math.min(1, cloud.t / when));
        piece.state = [...at(r + (w.moon.r - r) * done, w.moon.at + off * (1 - done)), 0, 0];
        if (done >= 1) { piece.gone = true; cloud.mass += 1; w.moon.size = Math.max(0.05, MOON.radius * Math.cbrt(cloud.mass / cloud.total)); }
        continue;
      }
      if (cloud.phase === "clump") piece.clear = Math.max(0, piece.clear - dt * 0.9);
      let left = dt * 2.3;
      while (left > 0) {
        const h = Math.min(left, 0.06 * Math.hypot(piece.state[0], piece.state[1]) ** 1.5);
        piece.state = p.advance(piece.state, h);
        left -= h;
        if (Math.hypot(piece.state[0], piece.state[1]) < 1) break;
      }
      const r = Math.hypot(piece.state[0], piece.state[1]);
      if (r < 1.01 && piece.kind === "falls") { piece.gone = true; if (piece.size > 0.6) emit("plop", { soft: true }); }
      if (r > 16 || piece.clear <= 0) piece.gone = true;
    }
  }

  // Turning the Earth through the ages.
  const TURNS = 5; // So many times around lead from the impact to today.
  function startDial() {
    quiet();
    to(w.boat, { show: 0 }, 0.4);
    to(w.earth, { turn: 0, lead: 0.5 }, 0.4);
    to(w.moon, { turn: 0, r: MOON.born }, 0.5);
    w.dial = { u: 0, speed: 0, from: null, last: 0, open: false, auto: false };
    after(0.5, () => { w.dial.open = true; });
    w.frame = "dial";
    pace = 5;
    to(w.ago, { value: p.AGE, show: 1 }, 0);
    to(w.day, { show: 1 }, 0.5);
  }
  function turnDial(dt) {
    const { dial } = w;
    if (dial.auto) dial.speed = 4.6;
    let step = dial.speed * dt;
    if (dial.from === null && !dial.auto) dial.speed *= Math.exp(-dt * 1.5);
    if (dial.held) { step = dial.held; dial.speed = dial.speed * 0.7 + (dial.held / Math.max(dt, 0.004)) * 0.3; dial.held = 0; }
    const u = clamp(dial.u + step / (TURN * TURNS), 0, 1);
    step = (u - dial.u) * TURN * TURNS;
    dial.u = u;
    if (u === 0 || u === 1) dial.speed = 0;
    if (!dial.open) return;
    const r = p.distanceAt(u);
    w.earth.spin += step;
    w.moon.at += (step * p.moonTurn(r)) / p.earthTurn(r);
    w.moon.r = r;
    w.trail.r = r;
    w.ago.value = p.yearsAgo(r);
    Object.assign(w.earth, { land: smooth(clamp((u - 0.55) / 0.4, 0, 1)), bare: 1 - smooth(clamp((u - 0.55) / 0.4, 0, 1)), tide: Math.max(0.05, 0.24 * (4 / r) ** 0.7) });
    if (u === 1 && !dial.done) { dial.done = true; mode = null; after(0.6, () => emit("turned", { kind: "today" })); }
  }

  // --- the clock ----------------------------------------------------------------------------------------------------
  function step(dt) {
    time += dt;
    pass(dt);
    const { earth, moon, theia, mars } = w;
    earth.spin += earth.turn * dt;
    if (!w.dial?.open) moon.at += moon.turn * dt;
    if (earth.water) { // The water follows the Moon, a moment late, and further round when the turning Earth takes it along.
      const goal = moon.at + (earth.lead ?? 0);
      earth.bulge += (goal + Math.round((earth.bulge - goal) / Math.PI) * Math.PI - earth.bulge) * (1 - Math.exp(-dt * 5));
    }
    if (theia) {
      theia.spin += dt * 0.25;
      if (theia.flying) {
        const { points } = theia.flying;
        theia.flying.i = Math.min(points.length - 1, theia.flying.i + dt * 4.4 / 0.02);
        const [x, y] = points[Math.floor(theia.flying.i)];
        Object.assign(theia, { x, y });
        if (theia.flying.kind !== "miss" && theia.flying.i >= points.length - 1) hit();
        else if (theia.flying.kind === "miss" && !theia.flying.told && x > 1.6) {
          theia.flying.told = true;
          note("Vorbei. Kein Einschlag, kein Mond.", 2.8);
          after(2.6, () => { emit("impact", { kind: "miss" }); approach(1); after(1, () => cues.aim()); });
        }
      }
    }
    if (w.impact) { w.impact.t += dt; if (w.impact.t > 1.3) w.impact = null; }
    if (w.cloud) flyCloud(dt);
    if (w.throwing) flyThrown(dt);
    if (w.dial) turnDial(dt);
    if (mars) {
      const rate = 0.62 * mars.rate;
      mars.spin += dt * rate * (PHOBOS.round / PHOBOS.marsDay);
      if (!mars.broken) mars.at += dt * rate * (PHOBOS.distance / mars.r) ** 1.5;
      mars.bulge = mars.at - mars.lag;
      if (mars.trail) mars.trail.push(at(mars.r, mars.at));
      if (mars.broken) for (const grain of mars.broken) {
        grain.at += dt * 0.62 * (PHOBOS.distance / grain.r) ** 1.5 * (1 + grain.own * 0.4);
        grain.r = Math.max(0.98, grain.r - grain.sink * dt);
      }
    }
    if (w.walkers) w.walkers.t += dt;
    if (w.dance) w.dance.at += dt * 0.7;
    if (w.pulls) w.pulls.t += dt;
    if (w.light) w.light.t += dt;
    look(dt);
  }

  // --- drawing ------------------------------------------------------------------------------------------------------
  function drawArrows() {
    const { arrows, names, moon, earth } = w;
    const [mx, my] = moonAt();
    const inward = moon.at + Math.PI;
    const long = Math.min(1.05, (moon.r - 1.3) * 0.42);
    const side = (px, py, angle, far) => [px + Math.cos(angle) * far, py - Math.sin(angle) * far * cam.flip];
    const edge = moon.size + 0.06;
    const inwardAt = [mx + Math.cos(inward) * edge, my + Math.sin(inward) * edge];
    pen.arrow(...inwardAt, inward, long, BLUE, arrows.earthPull);
    const tag = (point, angle, text, colour, clear) => { // Beside the middle of an arrow, on its right as seen from outside.
      let [px, py] = side(X(point[0]), Y(point[1]), angle, 20);
      let sideways = Math.cos(angle);
      const wide = text.length * 9;
      if (sideways > 0.35 ? px + wide > cam.width : sideways < -0.35 && px < wide) { [px, py] = side(X(point[0]), Y(point[1]), angle + Math.PI, 20); sideways *= -1; }
      pen.words(px, py, text, { colour, clear, align: sideways > 0.35 ? "left" : sideways < -0.35 ? "right" : "center" });
    };
    const halfway = (point, angle, part) => [point[0] + Math.cos(angle) * long * part, point[1] + Math.sin(angle) * long * part];
    tag(halfway(inwardAt, inward, 0.5), moon.at - Math.PI / 2, "Die Erde zieht", "#1f62a0", names.earthPull);
    if (w.view === "spin") { // From the Moon toward the nearer mountain of water, and what it does to the Moon.
      const near = nearBulge(moon.at);
      const [bx, by] = at(1.2, near);
      const angle = Math.atan2(by - my, bx - mx);
      pen.arrow(mx + Math.cos(angle) * edge, my + Math.sin(angle) * edge, angle, 0.95, BLUE, arrows.moonPull);
    } else {
      const outward = [Math.cos(moon.at) * (1.14 + earth.tide), Math.sin(moon.at) * (1.14 + earth.tide)];
      pen.arrow(...outward, moon.at, long, YELLOW, arrows.moonPull);
      tag(halfway(outward, moon.at, 0.5), moon.at - Math.PI / 2, "Der Mond zieht", "#8a5c00", names.moonPull);
      pen.words(...side(...[X, Y].map((f, i) => f(at((moon.r + 1.1) / 2, moon.at)[i])), moon.at + Math.PI / 2, 26), "gleich stark", { clear: names.equal, size: 17, align: Math.cos(moon.at + Math.PI / 2) < -0.35 ? "right" : Math.cos(moon.at + Math.PI / 2) > 0.35 ? "left" : "center" });
    }
    const ahead = moon.at + Math.PI / 2;
    const front = [mx + Math.cos(ahead) * edge, my + Math.sin(ahead) * edge];
    pen.arrow(...front, ahead, arrows.forward ? 0.62 : 1, RED, Math.max(arrows.run, arrows.forward));
    const tip = [front[0] + Math.cos(ahead) * 0.5, front[1] + Math.sin(ahead) * 0.5];
    tag(tip, moon.at, w.arrows.forward ? "nach vorn" : "Schwung zur Seite", "#b23413", Math.max(names.run, names.forward));
  }

  function drawToday() {
    const { person, arrows } = w;
    if (person.show <= 0) return;
    g.save();
    g.globalAlpha = person.show;
    const [x, y] = at(0.985, up());
    pen.person(x, y, up(), 0.5, { points: arrows.you < 0.1 });
    g.restore();
    const beside = at(1.5, up() - 0.3 * cam.flip);
    pen.arrow(...beside, up() + Math.PI, 0.42, BLUE, arrows.you);
  }

  function drawCloud() {
    const { cloud } = w;
    const [c, s] = [Math.cos(cloud.drift), Math.sin(cloud.drift)];
    const lit = Object.values(cloud.lit).some((value) => value > 0.05);
    const spread = cloud.spread ?? 1;
    cloud.pieces.forEach((piece, i) => {
      if (piece.gone) return;
      let [x, y] = piece.state;
      if (cloud.phase === "wait") [x, y] = [x * c - y * s, x * s + y * c];
      if (spread < 1) { const [bx, by] = piece.born; const own = clamp(spread * (1.25 - 0.4 * piece.tint) + 0.02, 0, 1); [x, y] = [bx + (x - bx) * own, by + (y - by) * own]; }
      const colour = cloud.tint ? mix(ROCK[i % 4], FATES[piece.kind], cloud.tint) : ROCK[i % 4];
      const mine = cloud.lit[piece.kind];
      g.globalAlpha = piece.clear * (lit ? 0.25 + 0.75 * mine : 1 - 0.72 * cloud.faint);
      const size = (cam.small ? 2.6 : 3) + piece.size * 0.085 * cam.scale * (piece.size > 0.8 ? 1.25 : 1);
      pen.chip(x, y, size * (1 + 0.25 * mine), piece.angle + time * (piece.tint - 0.5) * 2, colour, i);
      if (cloud.pulls > 0 && i % 13 === 0 && Math.hypot(x, y) > 1.5) { g.globalAlpha = 1; pen.arrow(x * 0.95, y * 0.95, Math.atan2(-y, -x), 0.42, BLUE, cloud.pulls, 5); }
    });
    g.globalAlpha = 1;
    for (const [kind, angle, r] of [["falls", 2.5, 1.75], ["leaves", 0.75, 4.1], ["stays", -0.7, 3]]) {
      const [x, y] = at(r, angle);
      pen.words(X(x), Y(y), NAMES[kind], { size: 22, clear: cloud.lit[kind], colour: { falls: "#b23413", stays: "#8a5c00", leaves: "#4c6779" }[kind] });
    }
  }

  function drawThrowing() {
    const { throwing } = w;
    g.save();
    g.globalAlpha = throwing.show;
    for (const piece of throwing.thrown) {
      pen.line(piece.trail, FATES[piece.kind], 3.5, null, 0.9 * throwing.show);
      if (piece.rest) pen.line(piece.rest, FATES[piece.kind], 3, [2, 9], 0.8 * throwing.show);
      if (!piece.gone) pen.chip(piece.state[0], piece.state[1], cam.small ? 9 : 12, time * 1.4, FATES[piece.kind], 2);
    }
    g.restore();
    if (throwing.ready > 0.02) {
      const { chunk: [x, y], pull } = throwing;
      const [length, angle] = [Math.hypot(...pull), Math.atan2(pull[1], pull[0])];
      pen.chip(x, y, (cam.small ? 11 : 15) * throwing.ready, 0.4, ROCK[0], 2);
      const shown = !touched && mode === "throw" ? length + 0.55 * (0.5 - 0.5 * Math.cos(time * 2.4)) : length;
      pen.arrow(x + Math.cos(angle) * 0.2, y + Math.sin(angle) * 0.2, angle, shown, RED, throwing.ready, 10);
      const tip = [X(x + Math.cos(angle) * (shown + 0.2)), Y(y + Math.sin(angle) * (shown + 0.2))];
      if (mode === "throw" && !touched) pen.handle(X(x), Y(y), time, tip);
    }
    // The three places to fill: what a piece can do.
    const kinds = ["falls", "stays", "leaves"];
    const [size, gap] = [cam.small ? 21 : 25, cam.small ? Math.min(118, (cam.width - room.left - room.right) / 3) : 190];
    const [mx, y] = [(room.left + cam.width - room.right) / 2, room.top + (cam.small ? 42 : 50)];
    kinds.forEach((kind, i) => {
      const got = throwing.found[kind];
      const px = mx + (i - 1) * gap - (cam.small ? 0 : 62);
      const pop = got ? 1 + 0.35 * Math.exp(-5 * (time - got.t)) * Math.cos(12 * (time - got.t)) : 1;
      g.save();
      g.globalAlpha = throwing.show;
      pen.disc(px, y, size * pop);
      g.fillStyle = got ? "#fff" : "rgba(255, 255, 255, .55)";
      g.fill();
      g.lineWidth = 3;
      g.strokeStyle = got ? FATES[kind] : "#b5c6d0";
      if (!got) g.setLineDash([5, 6]);
      g.stroke();
      g.setLineDash([]);
      if (got) picture(kind, px, y, size * pop);
      g.restore();
      const text = got ? NAMES[kind] : "?";
      if (got) pen.words(cam.small ? px : px + size + 10, cam.small ? y + size + 14 : y, text, { size: 17, align: cam.small ? "center" : "left", clear: throwing.show });
      else pen.words(px, y + 1, text, { size: 20, colour: "#93a7b4", clear: throwing.show, halo: false });
    });
  }
  function picture(kind, px, py, r) { // A tiny sign for what became of a piece.
    g.strokeStyle = FATES[kind];
    g.lineWidth = 3;
    g.lineCap = "round";
    pen.disc(px, py + r * 0.12, r * 0.24);
    g.fillStyle = "#ee6a3a";
    g.fill();
    g.beginPath();
    if (kind === "stays") g.ellipse(px, py + r * 0.05, r * 0.66, r * 0.55, 0, 0, TURN);
    if (kind === "falls") g.arc(px + r * 0.36, py + r * 0.02, r * 0.38, -0.1, Math.PI * 1.02, true);
    if (kind === "leaves") { g.moveTo(px - r * 0.5, py + r * 0.4); g.quadraticCurveTo(px - r * 0.42, py - r * 0.4, px + r * 0.6, py - r * 0.52); }
    g.stroke();
  }

  function drawTheia() {
    const { theia } = w;
    if (theia.path > 0) {
      const { points, slant } = theia.flying ?? p.meet(theia.x, theia.y);
      const rows = points.filter((_, i) => i % 6 === 0);
      pen.line(rows, RED, 3, [3, 10], 0.75 * theia.path);
      if (slant !== null) { const [x, y] = points.at(-1); pen.ring(x, y, THEIA, "#8073b5", 2.5, [5, 7], theia.path); }
    }
    g.save();
    g.globalAlpha = theia.show;
    pen.stranger(theia.x, theia.y, theia.r ?? THEIA, theia.spin);
    g.restore();
    if (theia.name > 0 && theia.x > theia.rest - 0.6) pen.words(X(theia.x), Y(theia.y) + (THEIA * cam.scale + 20), "so groß wie der Mars", { clear: theia.name, colour: "#584b8d", size: 16 });
    if (mode === "aim") {
      pen.arrow(theia.x + THEIA + 0.1, theia.y, 0, 0.75, RED);
      if (!touched) { const [px, py] = [X(theia.x), Y(theia.y)]; pen.handle(px, py, time, [px, py - 52 * Math.sin(time * 1.7)]); }
    }
  }

  function drawTide() {
    const { earth, moon, sky, clouds, dragging, boat, arrows } = w;
    if (clouds.show > 0) {
      g.save();
      g.globalAlpha = clouds.show;
      for (let i = 0; i < 7; i += 1) pen.cloudlet(i * 0.9 + time * 0.06, 1.52 + 0.06 * (i % 2), 0.34, clouds.rain ? (time * 1.3 + i * 0.3) % 1 || 0.01 : 0);
      g.restore();
    }
    if (dragging) {
      const [from, swept] = [dragging.start ?? moon.at, dragging.swept];
      const rows = Array.from({ length: 60 }, (_, i) => at(moon.r, from + (swept * i) / 59));
      if (Math.abs(swept) > 0.02) pen.line(rows, "#e5a417", 7, null, 0.85);
      if (mode === "drag" && !touched) { const [px, py] = [X(moonAt()[0]), Y(moonAt()[1])]; const [fx, fy] = at(moon.r, moon.at + 0.22 + 0.22 * Math.sin(time * 1.8 - 1.5)); pen.handle(px, py, time, [X(fx), Y(fy)]); }
    }
    if (sky.show > 0) { // How big it stood in the sky then, beside today; both circles to one scale.
      const wide = tall();
      const big = Math.min(wide ? 62 : 88, cam.width * 0.13);
      const [px, py] = wide ? [cam.width / 2 - 60, cam.height - room.bottom - big - 34] : [room.left + big + 46, room.top + big + 62];
      g.save();
      g.globalAlpha = sky.show;
      const times = MOON.today / MOON.born;
      const small = big / times;
      for (const [x, r] of [[px, big], [px + big + 62, small]]) { pen.disc(x, py, r); g.fillStyle = "#f4cf72"; g.fill(); g.lineWidth = 1.5; g.strokeStyle = "#b98a2c"; g.stroke(); }
      g.restore();
      pen.words(px, py + big + 18, "damals", { clear: sky.show, size: 16 });
      pen.words(px + big + 62, py + big + 18, "heute", { clear: sky.show, size: 16 });
      pen.words(px + 30, py - big - 20, "So groß am Himmel", { clear: sky.show, size: 16, colour: FAINT });
    }
    if (boat.show > 0) {
      const angle = earth.spin + 0.3;
      const high = Math.cos(2 * (angle - earth.bulge));
      const [long, short] = [1.07 + earth.tide, 1.07 - 0.25 * earth.tide];
      const level = (long * short) / Math.hypot(short * Math.cos(angle - earth.bulge), long * Math.sin(angle - earth.bulge));
      g.save();
      g.globalAlpha = boat.show;
      pen.boat(...at(level, angle), angle, 0.55);
      g.restore();
      const [x, y] = at(level + 1.02, angle);
      pen.words(X(x), Y(y), high > 0 ? "Flut" : "Ebbe", { clear: boat.show * smooth(clamp(Math.abs(high) * 2.6 - 0.5, 0, 1)), colour: high > 0 ? "#1f62a0" : FAINT, size: 19 });
    }
    if (w.view === "spin" && (earth.lead ?? 0) > 0.05 && !w.dial) {
      const near = nearBulge(moon.at);
      const clear = clamp(earth.lead * 3, 0, 1);
      const crest = 1.07 + earth.tide;
      pen.line([at(crest + 0.1, moon.at), at(moon.r - 0.4, moon.at)], FAINT, 2.5, [1, 8], clear * (1 - arrows.moonPull));
      pen.line([at(crest + 0.1, near), at(2.5, near)], BLUE, 3.5, null, clear);
      pen.line(Array.from({ length: 20 }, (_, i) => at(2.2, moon.at + ((near - moon.at) * i) / 19)), BLUE, 3.5, null, clear);
    }
  }

  function drawDial() {
    const { dial, earth, ago, day, moon } = w;
    const [px, py] = [X(0), Y(0)];
    const r = pen.seen(1, 22) + (cam.small ? 26 : 34);
    if (dial && !dial.done) {
      const spun = earth.spin % TURN;
      pen.turning(px, py, r, spun, 1.7, RED, 5);
      pen.turning(px, py, r, spun + Math.PI, 1.7, RED, 5);
      if (mode === "dial" && !touched) { const a = time * 1.6; pen.handle(px, py, time, [px + r * Math.cos(a), py - r * Math.sin(a) * cam.flip]); }
      if (dial.from !== null || dial.auto || dial.u > 0) {
        const [x, y] = at(moon.r * 0.52, moon.at);
        if (moon.r > 9) { pen.line([at(24 / cam.scale + 0.3, moon.at), at(moon.r - 16 / cam.scale, moon.at)], FAINT, 2, [2, 8], 0.9); pen.words(X(x), Y(y), `${number(Math.round((moon.r * p.KM) / 1000) * 1000)} km`, { size: 18 }); }
      }
    }
    if (day.show > 0) { // A clock of today's 24 hours, filled as far as one day reached.
      const hours = p.dayHours(moon.r);
      const [cx, cy, size] = [room.left + (cam.small ? 38 : 52), room.top + (cam.small ? 98 : 118), cam.small ? 20 : 25];
      g.save();
      g.globalAlpha = day.show;
      pen.disc(cx, cy, size);
      g.fillStyle = "#fff";
      g.fill();
      g.beginPath(); g.moveTo(cx, cy); g.arc(cx, cy, size, -Math.PI / 2, -Math.PI / 2 + (TURN * Math.min(24, hours)) / 24); g.closePath();
      g.fillStyle = "#4a9ddb";
      g.fill();
      pen.disc(cx, cy, size);
      g.lineWidth = 2.5;
      g.strokeStyle = INK;
      g.stroke();
      g.restore();
      pen.words(cx + size + 12, cy, `Ein Tag: ${Math.round(hours)} Stunden`, { align: "left", clear: day.show, size: 18 });
    }
    if (ago.show > 0) {
      const { value } = ago;
      const text = value < 0.02 ? "heute" : value >= 0.95 ? `vor ${value.toFixed(1).replace(".", ",")} Milliarden Jahren` : `vor ${Math.round(value * 100) * 10} Millionen Jahren`;
      pen.words(room.left + (cam.small ? 18 : 28), room.top + (cam.small ? 48 : 52), text, { align: "left", size: cam.small ? 24 : 28, weight: 700, clear: ago.show });
    }
  }

  function drawFar(far) {
    const { moon, measure, light: beam } = w;
    if (far > 0.4 && w.frame === "far" && !cam.small) for (const k of [1, 2, 3]) {
      const [x, y] = at((k * 100000) / p.KM, w.marks);
      pen.words(X(x), Y(y), `${k}00.000 km`, { size: 15, colour: FAINT, weight: 400, clear: (far - 0.4) * 1.6 });
    }
    if (measure.show > 0) {
      const [from, till] = [32 / cam.scale, moon.r - 18 / cam.scale];
      pen.line([at(from, moon.at), at(till, moon.at)], INK, 2.5, null, measure.show * (beam ? 0.15 : 0.75));
      const [x, y] = at((from + till) / 2, moon.at);
      pen.words(X(x), Y(y), "384.400 km", { size: 22, weight: 700, clear: measure.show });
      const [ox, oy] = at(moon.r, moon.at);
      pen.arrow(ox + Math.cos(moon.at) * 14 / cam.scale, oy + Math.sin(moon.at) * 14 / cam.scale, moon.at, 34 / cam.scale, RED, measure.show, 7);
      pen.words(X(ox) + 26, Y(oy) + (Math.sin(moon.at) * cam.flip > 0 ? 1 : -1) * (cam.small || X(ox) + 190 > cam.width ? 30 : 14), "+ 3,8 cm im Jahr", { size: 18, align: "left", colour: "#b23413", clear: measure.show });
    }
    if (beam) { // A flash of light there and back: 1.28 seconds each way, as in reality.
      const part = (beam.t % 3.2) / 1.28;
      const where = part < 1 ? part : part < 2 ? 2 - part : null;
      if (where !== null) {
        const [from, till] = [26 / cam.scale, moon.r - 11 / cam.scale];
        const spot = from + (till - from) * where;
        const tail = clamp(spot + (part < 1 ? -7 : 7), from, till);
        pen.line([at(tail, moon.at), at(spot, moon.at)], RED, 6);
      }
    }
  }

  // Three ways Phobos could go on.
  const WAYS = [
    { kind: "away", text: "weiter weg", colour: "#4c6779", sweep: 1.75, end: 4.05 },
    { kind: "same", text: "bleibt so", colour: "#8a5c00", sweep: 2.95, end: PHOBOS.distance },
    { kind: "nearer", text: "immer näher", colour: "#b23413", sweep: 4.1, end: 1.12 },
  ];
  const wayPoints = ({ sweep, end }, from) => Array.from({ length: 60 }, (_, i) => { const t = i / 59; return at(PHOBOS.distance + (end - PHOBOS.distance) * t ** 1.25, from + 0.12 + sweep * t); });
  const tagOf = (way, from) => { const rows = wayPoints(way, from); return rows[way.kind === "nearer" ? 59 : 57]; };
  function drawMars() {
    const { mars, guess } = w;
    pen.ring(0, 0, PHOBOS.distance, "#b9a58f", 2.5, [2, 9], 0.9);
    pen.mars(mars);
    if (mars.trail) pen.line(mars.trail, "#a08063", 3, null, 0.7);
    if (guess) for (const way of WAYS) {
      const chosen = guess.chosen === way.kind;
      const rows = wayPoints(way, guess.from);
      const clear = guess.show * (guess.chosen && !chosen ? 0.3 : 1);
      pen.line(rows, way.colour, chosen ? 7 : 4.5, [1, 11], clear);
      const [[ax, ay], [bx, by]] = [rows.at(-3), rows.at(-1)];
      g.save();
      g.globalAlpha = clear;
      pen.arrow(ax, ay, Math.atan2(by - ay, bx - ax), 0.24, way.colour, 1, 8);
      g.restore();
      const [x, y] = tagOf(way, guess.from);
      const [px, py] = [X(x), Y(y) - 30];
      g.save();
      g.globalAlpha = clear;
      g.font = `600 ${cam.small ? 15 : 18}px "IBM Plex Sans", sans-serif`;
      const wide = g.measureText(way.text).width + 30;
      g.beginPath();
      g.roundRect(clamp(px, wide / 2 + 8, cam.width - wide / 2 - 8) - wide / 2, py - 19, wide, 38, 19);
      g.fillStyle = chosen ? way.colour : "#fff";
      g.fill();
      g.lineWidth = 2;
      g.strokeStyle = way.colour;
      g.stroke();
      g.restore();
      pen.words(clamp(px, wide / 2 + 8, cam.width - wide / 2 - 8), py + 1, way.text, { size: 18, colour: chosen ? "#fff" : way.colour, clear, halo: false });
    }
    if (mars.lines > 0) {
      pen.line([at(1.2, mars.at), at(mars.r - 0.25, mars.at)], FAINT, 2, [2, 8], mars.lines);
      pen.line([at(1.15, mars.bulge), at(1.9, mars.bulge)], "#b4552f", 3, [2, 8], mars.lines);
      const [x, y] = at(2.1, mars.bulge - 0.12);
      pen.words(X(x), Y(y), "Beule", { colour: "#9c4726", size: 17, clear: mars.lines });
    }
    if (mars.broken) for (const [i, grain] of mars.broken.entries()) pen.chip(...at(grain.r, grain.at), Math.max(2, grain.size * cam.scale), grain.tint * 6 + time, mix("#8f7a68", "#c9b299", grain.tint), i);
    else {
      const [x, y] = at(mars.r, mars.at);
      g.save();
      g.translate(X(x), Y(y));
      g.rotate(-mars.at);
      g.scale(1.25, 1);
      g.translate(-X(x), -Y(y));
      pen.chip(x, y, 0.17 * cam.scale, 0.4, "#8f7a68", 5);
      g.restore();
      pen.words(X(x), Y(y) - 0.2 * cam.scale - 16, "Phobos", { size: 18, clear: mars.called });
    }
    pen.words(X(0), Y(0) + 1.3 * cam.scale, "Mars", { size: 20, clear: mars.called });
  }

  // Two walkers on a ball: nobody turns, and still they meet.
  function drawWalkers() {
    const t = clamp((w.walkers.t - 1.6) / 9, 0, 1);
    const [px, py, r] = [X(0), Y(0), 1.36 * cam.scale];
    const lift = 0.36; // Seen a little from above, so that the pole is in the picture.
    const spot = (lat, lon) => { const [x, y, z] = [Math.cos(lat) * Math.sin(lon), Math.sin(lat), Math.cos(lat) * Math.cos(lon)]; return [1.36 * x, 1.36 * (y * Math.cos(lift) - z * Math.sin(lift)), y * Math.sin(lift) + z * Math.cos(lift)]; };
    pen.disc(px, py, r);
    g.fillStyle = "#bfe0f2";
    g.fill();
    pen.shade(px, py, r, "rgba(15, 45, 90, .1)");
    const row = (fn) => { let part = []; for (let i = 0; i <= 60; i += 1) { const [x, y, z] = fn(i / 60); if (z > 0) part.push([x, y]); else { pen.line(part, "#fff", 2); part = []; } } pen.line(part, "#fff", 2); };
    for (let k = -5; k <= 6; k += 1) row((s) => spot((s - 0.5) * Math.PI, (k * Math.PI) / 6));
    for (const lat of [-0.52, 0.52, 1.05]) row((s) => spot(lat, (s - 0.5) * TURN));
    let part = [];
    for (let i = 0; i <= 80; i += 1) { const [x, y, z] = spot(0, (i / 80 - 0.5) * TURN); if (z > 0) part.push([x, y]); }
    pen.line(part, INK, 3);
    pen.words(...[X, Y].map((f, i) => f(spot(0, 0)[i])).map((v, i) => v + (i ? 20 : 0)), "Äquator", { size: 16 });
    const pole = spot(Math.PI / 2, 0);
    for (const [side, colour] of [[-1, RED], [1, BLUE]]) {
      const lon = side * 0.5;
      const lat = (t * Math.PI) / 2 * 0.97;
      const rows = Array.from({ length: 40 }, (_, i) => spot((lat * i) / 39, lon).slice(0, 2));
      pen.line(rows, colour, 5);
      const [x, y] = rows.at(-1);
      const [ax, ay] = spot(Math.min(1.55, lat + 0.05), lon);
      pen.person(x, y, t < 1 ? Math.atan2(ay - y, ax - x) * 0.4 + 0.6 * Math.PI / 2 : Math.PI / 2, 0.34, { shirt: colour, step: t > 0 && t < 1 ? time * 9 : 0 });
      if (t < 0.12) { pen.arrow(...spot(0.3, lon).slice(0, 2), Math.PI / 2, 0.3, colour, 1 - t * 8, 7); }
    }
    if (t === 1) pen.words(X(pole[0]), Y(pole[1]) - 0.36 * cam.scale - 14, "Nordpol", { size: 18 });
  }
  function drawBent() { // A net that the Earth pulls together: the Moon goes straight on in it.
    const shift = ([x, y]) => { const r = Math.hypot(x, y); const k = 1 - 0.95 / (0.75 + r * r * 0.55); return [x * Math.max(0.12, k), y * Math.max(0.12, k)]; };
    for (let k = -9; k <= 9; k += 1) for (const turned of [false, true]) {
      const rows = Array.from({ length: 121 }, (_, i) => { const [a, b] = [(i / 120 - 0.5) * 15, k * 0.72]; return shift(turned ? [b, a] : [a, b]); });
      pen.line(rows, "#9db6c5", 1.6, null, 0.9);
    }
    const rows = Array.from({ length: 50 }, (_, i) => at(w.moon.r, w.moon.at - 2.6 + (2.6 * i) / 49));
    pen.line(rows, "#e5a417", 5);
  }
  function drawDance() {
    const { dance, earth } = w;
    const [far, c] = [4.4, p.CENTRE];
    const [ex, ey] = at(-c, dance.at);
    Object.assign(earth, { x: ex, y: ey, spin: 0.4 });
    pen.ring(0, 0, far, "#e5a417", 2.5, [2, 9]);
    pen.earth(earth);
    pen.ring(0, 0, c, "#fff", 3, [3, 7]);
    const [mx, my] = at(far, dance.at);
    pen.moon(mx, my, MOON.radius, 0.3);
    pen.arrow(...at(1.02 - c + 0.1, dance.at), dance.at, 1, YELLOW);
    pen.arrow(...at(far - MOON.radius - 0.07, dance.at), dance.at + Math.PI, 1, BLUE);
    pen.disc(X(0), Y(0), 6);
    g.fillStyle = RED;
    g.fill();
    g.lineWidth = 2;
    g.strokeStyle = "#fff";
    g.stroke();
    pen.disc(X(ex), Y(ey), 4);
    g.fillStyle = "#fff";
    g.fill();
    pen.words(X(0), Y(-1.95), "Um den roten Punkt drehen sich beide", { size: 17, colour: "#b23413", width: cam.width - room.left - room.right - 40 });
  }
  function drawPulls() {
    const grown = smooth(clamp((w.pulls.t - 0.6) / 1, 0, 1));
    for (const [x, y, length, text] of [[1, 0, 1.25, "stark"], [0, 0, 0.85, "mittel"], [-1, 0, 0.45, "schwach"]]) {
      pen.arrow(x, y, 0, length, YELLOW, grown, 10);
      pen.words(X(x + 0.2), Y(y) + (x ? 26 : -26), text, { size: 16, colour: "#6d4800", clear: grown });
    }
  }

  function draw() {
    paint();
    if (veil.show <= 0) return;
    g.save();
    g.globalAlpha = veil.show;
    g.fillStyle = PAPER;
    g.fillRect(0, 0, cam.width, cam.height);
    g.restore();
  }
  function paint() {
    const far = pen.ground();
    const { earth, moon, trail, impact } = w;
    if (w.walkers) return drawWalkers();
    if (w.dance) return drawDance();
    if (w.bent) drawBent();
    if (trail.show > 0) pen.ring(0, 0, trail.r, "#8ea4b1", 2, [2, 9], trail.show);
    if (w.mars) drawMars();
    if (earth.show) pen.earth(earth);
    if (w.cloud) drawCloud();
    if (w.throwing) drawThrowing();
    if (w.theia) drawTheia();
    if (w.pulls) drawPulls();
    drawTide();
    if (moon.show > 0) {
      const [x, y] = moonAt();
      if (moon.called > 0) pen.ring(x, y, moon.size + 1.2 * (1 - moon.called), "#e5a417", 4, null, moon.called);
      g.save();
      g.globalAlpha = moon.show;
      pen.moon(x, y, moon.size, moon.at, moon.hot);
      g.restore();
      pen.words(X(x), Y(y) - (pen.seen(moon.size, 9) + 20), w.label.text, { clear: w.label.show, size: 22 });
      drawArrows();
    }
    drawToday();
    drawFar(far);
    drawDial();
    if (impact) {
      const t = impact.t / 1.3;
      const [px, py] = [X(impact.x), Y(impact.y)];
      const size = (impact.small ? 0.5 : 3.4) * cam.scale;
      g.save();
      const s = clamp(t * 1.7, 0, 1);
      const out = size * (1 - (1 - s) ** 3);
      g.lineCap = "round";
      if (!impact.small && t < 0.22) { g.globalAlpha = 1 - t / 0.22; g.fillStyle = "#fffbe9"; pen.disc(px, py, 1.15 * cam.scale); g.fill(); }
      g.globalAlpha = 1 - s;
      g.lineWidth = (impact.small ? 5 : 11) * (1 - s) + 1;
      g.strokeStyle = "#fff";
      pen.disc(px, py, out);
      g.stroke();
      const rays = impact.small ? 7 : 18;
      for (let i = 0; i < rays; i += 1) {
        const [a, long] = [(i / rays) * TURN + 0.2, 0.75 + 0.25 * Math.sin(i * 5)];
        g.strokeStyle = i % 2 ? "#ffb04a" : "#ee6a3a";
        g.beginPath();
        g.moveTo(px + Math.cos(a) * out * 0.45 * long, py + Math.sin(a) * out * 0.45 * long);
        g.lineTo(px + Math.cos(a) * out * 0.9 * long, py + Math.sin(a) * out * 0.9 * long);
        g.stroke();
      }
      g.restore();
    }
    if (w.note.show > 0) pen.words((room.left + cam.width - room.right) / 2, room.top + (cam.small ? 112 : 104), w.note.text, { size: 22, clear: w.note.show, width: Math.min(620, cam.width - room.left - room.right - 40) });
  }

  // --- the learner's hand -------------------------------------------------------------------------------------------
  let hold = null; // {x, y, id} of the pointer that has taken hold.
  const point = (event) => { const box = canvas.getBoundingClientRect(); return [event.clientX - box.left, event.clientY - box.top]; };
  const angleOf = ([px, py]) => { const [x, y] = pen.back(px, py); return Math.atan2(y, x); };
  canvas.addEventListener("pointerdown", (event) => {
    if (!mode || hold) return;
    const [px, py] = point(event);
    hold = { id: event.pointerId, px, py, moved: false };
    try { canvas.setPointerCapture(event.pointerId); } catch { /* a pointer made by a script */ }
    if (mode === "aim") hold.y = w.theia.y;
    else if (mode === "throw") { if (w.throwing.ready < 0.6) { hold = null; return; } bend(px, py); }
    else if (mode === "drag") { hold.angle = angleOf([px, py]); w.dragging.start ??= w.moon.at; }
    else if (mode === "dial") { hold.angle = angleOf([px, py]); w.dial.from = hold.angle; }
    else if (mode === "guess") return choose(px, py);
    touched = true;
    emit("grab");
  });
  /** The arrow of a throw reaches to the finger; its length says how fast. */
  function bend(px, py) {
    const [x, y] = pen.back(px, py);
    const [dx, dy] = [x - w.throwing.chunk[0], y - w.throwing.chunk[1]];
    const length = Math.max(0.001, Math.hypot(dx, dy));
    const limited = clamp(length - 0.2, 0.05, 3.3);
    w.throwing.pull = [(dx / length) * limited, (dy / length) * limited];
  }
  canvas.addEventListener("pointermove", (event) => {
    if (!hold || event.pointerId !== hold.id) return;
    const [px, py] = point(event);
    if (Math.hypot(px - hold.px, py - hold.py) > 6) hold.moved = true;
    if (mode === "aim") w.theia.y = clamp(hold.y + ((hold.py - py) / cam.scale) * cam.flip, -3.4, 3.4);
    else if (mode === "throw") bend(px, py);
    else if (mode === "drag" || mode === "dial") {
      const angle = angleOf([px, py]);
      const by = wrap(angle - hold.angle);
      hold.angle = angle;
      if (mode === "dial") { if (Math.abs(by) < 1.6) w.dial.held = (w.dial.held ?? 0) + by; return; }
      w.moon.at += by;
      w.dragging.swept += by;
      if (!w.dragging.done && Math.abs(w.dragging.swept) > TURN * 0.96) { w.dragging.done = true; emit("dragged", { kind: "round" }); }
    }
  });
  function letGo(event) {
    if (!hold || event.pointerId !== hold.id) return;
    const { moved } = hold;
    hold = null;
    if (w.dial) w.dial.from = null;
    if (event.type === "pointercancel") return;
    if (mode === "aim" && moved) release();
    else if (mode === "throw" && moved) launch();
  }
  canvas.addEventListener("pointerup", letGo);
  canvas.addEventListener("pointercancel", letGo);
  function choose(px, py) {
    hold = null;
    const from = w.guess.from;
    const far = (way) => Math.min(...wayPoints(way, from).map(([x, y]) => Math.hypot(X(x) - px, Y(y) - py)), ...[tagOf(way, from)].map(([x, y]) => Math.hypot((X(x) - px) * 0.5, Y(y) - 30 - py) - 14));
    const nearest = WAYS.map((way) => [far(way), way]).sort((a, b) => a[0] - b[0])[0];
    if (nearest[0] > 60) return;
    w.guess.chosen = nearest[1].kind;
    learner.guess = nearest[1].text;
    mode = null;
    emit("grab");
    after(1.1, () => emit("guessed", { kind: nearest[1].kind }));
  }

  // --- what an answer may show --------------------------------------------------------------------------------------
  const shows = {
    hikers() { view("globe", true); after(18, () => { if (w.view === "globe") view("bent", true); }); },
    dance() { view("dance", true); },
    tides() { view("pulls", true); },
    leaving() { view("spin", true); startDial(); w.dial.auto = true; },
    laser() { view("far", true); w.light = { t: 0 }; },
    cloud() { view("cloud", true); after(0.8, cues.all); after(3.2, () => light("falls")); after(5.2, () => light("leaves")); after(7.4, () => light("stays")); after(11, cues.clump); after(17, cues.moon); },
    throw() {
      view("throw", true);
      cues.throw();
      mode = null;
      const { throwing } = w;
      [[0.35, 0.8], [0.1, 1.72], [0.4, 2.7]].forEach((pull, i) => {
        after(0.6 + i * 3.4, () => { throwing.open = true; to(throwing, { ready: 1 }, 0.3); to(throwing.pull, { 0: pull[0], 1: pull[1] }, 0.9); });
        after(1.9 + i * 3.4, () => { launch(); });
      });
    },
  };

  /** What can be seen right now, in words, for the live agent. */
  function describe() {
    const what = {
      today: "A little person stands on the Earth, the Moon circles above.", young: "The young, glowing Earth; a body as big as Mars comes from the left and the learner aims it.",
      debris: "The Earth among debris; the learner throws a piece with an arrow.", cloud: "All the debris flies at once; what neither falls back nor leaves gathers into the Moon.",
      tide: "The young Earth with its first ocean and the near Moon; the learner drags the Moon around, and the mountain of water follows.",
      spin: "The Earth turns under two mountains of water that run a little ahead of the Moon; the learner turns the Earth through 4.5 thousand million years.",
      far: "The Earth and the Moon at today's true distance.", mars: "Mars and its moon Phobos, circling faster than Mars turns; the bulge of Mars lags behind.",
    };
    return { picture: what[w.view] ?? w.view, impacts_tried: learner.impacts.slice(-6), throws_so_far: learner.throws.slice(-9), guess_about_phobos: learner.guess };
  }

  views.today(true);
  w.view = "today";
  return {
    on, step, draw, describe,
    /** False when the picture knows no such cue. */
    run(cue) { if (!cues[cue]) return false; cues[cue](); return true; },
    set(name) { view(name, true); },
    go(name) { view(name, false); },
    show(name) { shows[name]?.(); },
    shows: Object.keys(shows),
    resize(width, height, ratio) { pen.resize(width, height, ratio); look(0, true); },
    get mode() { return mode; },
    cover(sides) { Object.assign(room, sides); },
    probe() {
      const spot = (x, y) => [X(x), Y(y)];
      return { view: w.view, mode, scale: cam.scale, earth: spot(0, 0), moon: spot(...moonAt()), moonR: w.moon.r, theia: w.theia && spot(w.theia.x, w.theia.y), chunk: w.throwing && spot(...w.throwing.chunk),
        ready: w.throwing?.ready, found: w.throwing && Object.keys(w.throwing.found), swept: w.dragging?.swept, turned: w.dial?.u, flip: cam.flip,
        tags: w.guess && WAYS.map((way) => { const [x, y] = tagOf(way, w.guess.from); return [way.kind, X(x), Y(y) - 30]; }), time };
    },
  };
}
