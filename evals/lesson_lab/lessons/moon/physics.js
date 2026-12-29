// The lesson's physics. physics.test.mjs holds it against established results and against every number the lesson says.
//
// Units: the Earth's radius is 1 and its pull is 1 at that distance, so a circle just above the ground is run at the
// speed 1, which is 7.9 km/s. Everything turns counter-clockwise.

export const KM = 6371; // One Earth radius.
export const MOON = { radius: 0.2727, mass: 0.0123, born: 4, today: 384400 / KM, perYear: 3.8 }; // perYear in centimetres.
export const THEIA = 0.53; // As big as Mars.
export const AGE = 4.5; // Thousand million years since the impact.
export const CENTRE = (MOON.mass / (1 + MOON.mass)) * MOON.today; // From the Earth's middle to the point both go around.

const TICK = Math.sqrt((KM * 1000) ** 3 / 3.986004418e14); // Seconds in one unit of time.
const INERTIA = 0.3307; // How hard the Earth is to turn.
const SIDEREAL = 86164;

/** One Runge-Kutta step of [x, y, vx, vy], pulled toward the centre, a quarter as strongly at twice the distance. */
export function advance(state, dt) {
  const f = ([x, y, vx, vy]) => {
    const k = -1 / Math.hypot(x, y) ** 3;
    return [vx, vy, k * x, k * y];
  };
  const add = (k, h) => state.map((value, i) => value + k[i] * h);
  const k1 = f(state);
  const k2 = f(add(k1, dt / 2));
  const k3 = f(add(k2, dt / 2));
  const k4 = f(add(k3, dt));
  return state.map((value, i) => value + ((k1[i] + 2 * k2[i] + 2 * k3[i] + k4[i]) * dt) / 6);
}
export const speedAround = (r) => Math.sqrt(1 / r);
export const speedAway = (r) => Math.sqrt(2 / r);

/** What becomes of a piece: it falls back, it stays up there, or it is gone for good. */
export function fate([x, y, vx, vy]) {
  const r = Math.hypot(x, y);
  const energy = (vx * vx + vy * vy) / 2 - 1 / r;
  const spin = x * vy - y * vx;
  const shape = Math.sqrt(Math.max(0, 1 + 2 * energy * spin * spin));
  const nearest = (spin * spin) / (1 + shape);
  const outward = x * vx + y * vy > 0;
  if (energy >= 0) return { kind: !outward && nearest < 1 ? "falls" : "leaves", nearest, farthest: Infinity };
  const size = -1 / (2 * energy);
  return { kind: nearest < 1 ? "falls" : "stays", nearest, farthest: size * (1 + shape), round: 2 * Math.PI * size ** 1.5 };
}

/** The way of a piece as points, until it falls, has gone around once or is farther than `far`. */
export function way(state, far = 40, most = 4000) {
  const points = [state];
  const { kind, round } = fate(state);
  let t = 0;
  while (points.length < most) {
    const dt = 0.03 * Math.hypot(state[0], state[1]) ** 1.5;
    state = advance(state, dt);
    t += dt;
    points.push(state);
    const r = Math.hypot(state[0], state[1]);
    if (r < 1 || (kind === "leaves" && r > far) || (kind === "stays" && t > round)) break;
  }
  return points;
}

/**
 * The other body comes from (x, y) and flies to the right, a little faster than falling alone would make it. How they
 * meet: `slant` is 0 for a hit in the middle and 1 when they only just touch; without a meeting it is null.
 */
export const APPROACH = 0.35;
export function meet(x, y) {
  let state = [x, y, Math.sqrt(2 / Math.hypot(x, y) + APPROACH ** 2), 0];
  const points = [state];
  while (points.length < 4000) {
    state = advance(state, 0.02);
    points.push(state);
    const [px, py, vx, vy] = state;
    const r = Math.hypot(px, py);
    if (r <= 1 + THEIA) return { points, slant: Math.abs(px * vy - py * vx) / (r * Math.hypot(vx, vy)) };
    if (r > 14 && px * vx + py * vy > 0) return { points, slant: null };
  }
  return { points, slant: null };
}
/** A hit in the middle leaves almost everything in the Earth; a slanted one throws enough into orbit for a moon. */
export const outcome = (slant) => (slant === null ? "miss" : slant < 0.35 ? "middle" : "graze");

/**
 * The Moon's way out. The Earth's turning and the Moon's way around share one amount of turning: what the Earth loses,
 * the Moon gains. So its distance alone says how long a day was.
 */
const share = (r) => (MOON.mass / (1 + MOON.mass)) * Math.sqrt((1 + MOON.mass) * r);
const TOTAL = INERTIA * ((2 * Math.PI) / (SIDEREAL / TICK)) + share(MOON.today);
export const earthTurn = (r) => (TOTAL - share(r)) / INERTIA;
export const moonTurn = (r) => Math.sqrt((1 + MOON.mass) / r ** 3);
/** Hours from noon to noon would need the Sun; for the picture the turn is enough, set to 24 today. */
export const dayHours = (r) => ((2 * Math.PI) / earthTurn(r)) * TICK / 3600 * (24 / (SIDEREAL / 3600));
/** The tide pushes less the farther away the Moon is, which gives its distance to the power 6.5 a steady growth. */
const START = MOON.born ** 6.5;
export const yearsAgo = (r) => AGE * (1 - (r ** 6.5 - START) / (MOON.today ** 6.5 - START));
/**
 * The learner turns the Earth from 0, just after the impact, to 1, today. In years alone nothing would seem to happen
 * after the first moment, in distance alone nothing would until the last; so each turn moves both, half and half.
 */
export function distanceAt(turned) {
  if (turned <= 0) return MOON.born;
  if (turned >= 1) return MOON.today;
  let [low, high] = [MOON.born, MOON.today];
  for (let i = 0; i < 40; i += 1) {
    const r = (low + high) / 2;
    const done = ((r - MOON.born) / (MOON.today - MOON.born) + (1 - yearsAgo(r) / AGE)) / 2;
    if (done < turned) low = r;
    else high = r;
  }
  return (low + high) / 2;
}

// Phobos goes around Mars faster than Mars turns; in radii of Mars and hours.
export const PHOBOS = { distance: 9376 / 3389.5, round: 7.65, marsDay: 24.62, breaksAt: 1.6 };

/** A repeatable stream of numbers between 0 and 1, so that the same cloud appears each time. */
export function dice(seed) {
  let a = seed;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
/** The pieces after the impact: scattered near the Earth, all more or less the same way around, each at its own speed. */
export function debris(count, seed = 11) {
  const roll = dice(seed);
  return Array.from({ length: count }, () => {
    const r = 1.3 + 2.9 * roll() ** 1.9;
    const at = roll() * 2 * Math.PI;
    const speed = speedAway(r) * (0.3 + 0.95 * roll());
    const tilt = (roll() - 0.35) * 0.9; // Mostly sideways, a little outward.
    const [out, along] = [speed * Math.sin(tilt), speed * Math.cos(tilt)];
    const state = [r * Math.cos(at), r * Math.sin(at), out * Math.cos(at) - along * Math.sin(at), out * Math.sin(at) + along * Math.cos(at)];
    return { state, size: 0.3 + 0.7 * roll() ** 3, tint: roll(), ...fate(state) };
  });
}
