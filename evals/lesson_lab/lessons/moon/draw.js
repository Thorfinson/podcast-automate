// What things look like: flat shapes, few colours, nothing that pretends to be a photograph. A colour always means the
// same: blue is the Earth and its pull, yellow the Moon and its pull, red what flies by its own speed.
import { NORTH, SOUTH } from "./land.js";
import { dice } from "./physics.js";

export const INK = "#1d2b3a";
export const FAINT = "#6b7f8e";
export const PAPER = "#cbdfea";
export const BLUE = "#2b7cc0";
export const YELLOW = "#c98500";
export const RED = "#e2502b";
export const FATES = { falls: "#e2502b", stays: "#e5a417", leaves: "#7f9bb0" };
const [OCEAN, LAND, BARE, ICE] = ["#4a9ddb", "#7cc27a", "#b9a07a", "#f4f8fa"];
const [LAVA, EMBER, CRUST] = ["#ee6a3a", "#ffb04a", "#bf3f28"];
const [SAND, CRATER] = ["#f4cf72", "#ddb04f"];
const [WATER, SHORE, STONE] = ["#8dcbf2", "#4c9fd8", "#8073b5"];

const part = (hex, i) => parseInt(hex.slice(1 + 2 * i, 3 + 2 * i), 16);
export const mix = (a, b, t) => `rgb(${[0, 1, 2].map((i) => Math.round(part(a, i) + (part(b, i) - part(a, i)) * Math.min(1, Math.max(0, t)))).join(",")})`;
const outline = (rows) => {
  const path = new Path2D();
  for (const row of rows) {
    row.forEach((_, i) => { if (i % 2 === 0) path[i ? "lineTo" : "moveTo"](row[i], row[i + 1]); });
    path.closePath();
  }
  return path;
};
const HALVES = { 1: outline(NORTH), "-1": outline(SOUTH.slice(1)) };
const ANTARCTICA = outline(SOUTH.slice(0, 1)); // All ice, and so not green.
/** Soft blobs scattered over a disc of radius 1; for lava, bare islands and the spots of Mars. */
function blobs(seed, count, least, most) {
  const roll = dice(seed);
  const path = new Path2D();
  for (let i = 0; i < count; i += 1) {
    const [r, at, size, turn] = [0.96 * Math.sqrt(roll()), roll() * 6.283, least + (most - least) * roll(), roll() * 3];
    const [x, y] = [r * Math.cos(at), r * Math.sin(at)];
    path.moveTo(x + size * Math.cos(turn), y + size * Math.sin(turn));
    path.ellipse(x, y, size, size * (0.45 + 0.4 * roll()), turn, 0, 6.2832);
  }
  return path;
}
const [HOT, COLD, BARREN, SPOTS] = [blobs(3, 26, 0.05, 0.2), blobs(8, 15, 0.08, 0.26), blobs(21, 9, 0.1, 0.27), blobs(5, 11, 0.06, 0.24)];
const CRATERS = [[-0.34, 0.28, 0.24], [0.3, 0.42, 0.13], [0.38, -0.18, 0.2], [-0.12, -0.46, 0.16], [-0.62, -0.2, 0.1], [0.04, 0.04, 0.09], [0.7, 0.16, 0.08]];
const CHIPS = Array.from({ length: 8 }, (_, i) => {
  const roll = dice(40 + i);
  return Array.from({ length: 6 }, (__, k) => { const [a, r] = [(k + 0.6 * roll()) * 1.047, 0.7 + 0.45 * roll()]; return [r * Math.cos(a), r * Math.sin(a)]; });
});

export function createPen(canvas) {
  const g = canvas.getContext("2d");
  /** x, y: what stands in the middle of the free part of the screen, y upward; flip -1 looks from the south. */
  const cam = { x: 0, y: 0, scale: 60, flip: 1, middle: [0, 0], width: 1, height: 1, small: false };
  const X = (x) => cam.middle[0] + (x - cam.x) * cam.scale;
  const Y = (y) => cam.middle[1] - (y * cam.flip - cam.y) * cam.scale;
  const at = (r, a) => [r * Math.cos(a), r * Math.sin(a)];
  const back = (px, py) => [(px - cam.middle[0]) / cam.scale + cam.x, ((cam.middle[1] - py) / cam.scale + cam.y) * cam.flip];
  /** Bodies keep a size one can see, however far the picture opens. */
  const seen = (r, least) => ((r * cam.scale) ** 4 + least ** 4) ** 0.25;
  const disc = (px, py, r) => { g.beginPath(); g.arc(px, py, Math.max(0, r), 0, 6.2832); };

  const marks = Array.from({ length: 90 }, ((roll) => () => [roll(), roll(), 1 + 1.4 * roll()])(dice(77)));
  function ground(x = 0, y = 0) {
    g.fillStyle = PAPER;
    g.fillRect(0, 0, cam.width, cam.height);
    g.fillStyle = "#b3cbd8";
    for (const [u, v, r] of marks) { disc(u * cam.width, v * cam.height, r); g.fill(); }
    // Rings of distance: near ones in steps of the Earth's radius, far ones every 100,000 km.
    const far = Math.min(1, Math.max(0, (22 - cam.scale) / 12));
    const near = 1 - Math.min(1, Math.max(0, (16 - cam.scale) / 8));
    if (near) {
      g.fillStyle = `rgba(255, 255, 255, ${0.2 * near})`;
      for (let r = 2; r <= 11; r += 1.5) { disc(X(x), Y(y), r * cam.scale); g.fill(); }
    }
    if (far) for (let k = 5; k >= 1; k -= 1) {
      const r = ((k * 100000) / 6371) * cam.scale;
      g.fillStyle = `rgba(255, 255, 255, ${0.24 * far})`;
      disc(X(x), Y(y), r);
      g.fill();
    }
    return far;
  }

  function shade(px, py, r, dark) { // A flat shadow on the lower right gives the ball its roundness.
    g.save();
    disc(px, py, r);
    g.clip();
    g.beginPath();
    g.rect(px - r - 2, py - r - 2, 2 * r + 4, 2 * r + 4);
    g.arc(px - 0.2 * r, py - 0.22 * r, r, 0, 6.2832, true);
    g.fillStyle = dark;
    g.fill();
    g.restore();
  }
  /** Runs `paint` in the ball's own coordinates: radius 1, turned with it. */
  function onto(px, py, r, turn, paint) {
    g.save();
    disc(px, py, r);
    g.clip();
    g.translate(px, py);
    g.scale(r, -r * cam.flip);
    g.rotate(turn);
    paint();
    g.restore();
  }
  function bulged(px, py, long, short, angle, colour) {
    g.beginPath();
    g.ellipse(px, py, long, short, -angle * cam.flip, 0, 6.2832);
    g.fillStyle = colour;
    g.fill();
  }

  function earth({ x, y, spin, glow, land, bare, water, tide, bulge, jolt }, least = 22) {
    const [px, py, r] = [X(x), Y(y), seen(1, least) * (1 + 0.05 * jolt)];
    if (glow > 0) for (const [size, clear] of [[1.34, 0.1], [1.17, 0.16]]) { disc(px, py, r * size); g.fillStyle = `rgba(240, 106, 50, ${clear * glow})`; g.fill(); }
    if (water > 0) {
      g.globalAlpha = water;
      bulged(px, py, r * (1.07 + tide), r * (1.07 - 0.25 * tide), bulge, WATER);
      g.lineWidth = Math.min(2.5, r * 0.05);
      g.strokeStyle = SHORE;
      g.stroke();
      g.globalAlpha = 1;
    }
    disc(px, py, r);
    g.fillStyle = mix(OCEAN, LAVA, glow);
    g.fill();
    onto(px, py, r, spin, () => {
      if (glow > 0) { g.globalAlpha = glow; g.fillStyle = CRUST; g.fill(COLD); g.fillStyle = EMBER; g.fill(HOT); }
      if (bare > 0) { g.globalAlpha = bare; g.fillStyle = BARE; g.fill(BARREN); }
      if (land > 0) {
        g.globalAlpha = land;
        g.fillStyle = LAND;
        g.fill(HALVES[cam.flip]);
        g.fillStyle = ICE;
        if (cam.flip < 0) g.fill(ANTARCTICA);
        g.beginPath();
        g.arc(0, 0, cam.flip > 0 ? 0.13 : 0.2, 0, 6.2832);
        g.fill();
      }
    });
    shade(px, py, r, glow > 0.5 ? "rgba(120, 20, 10, .16)" : "rgba(15, 45, 90, .15)");
    return r;
  }
  function moon(x, y, size, turn = 0, hot = 0, least = 9) {
    const [px, py, r] = [X(x), Y(y), seen(size, least)];
    disc(px, py, r);
    g.fillStyle = mix(SAND, LAVA, hot);
    g.fill();
    onto(px, py, r, turn, () => { g.fillStyle = mix(CRATER, CRUST, hot); for (const [cx, cy, cr] of CRATERS) { g.beginPath(); g.arc(cx, cy, cr, 0, 6.2832); g.fill(); } });
    shade(px, py, r, "rgba(110, 70, 0, .2)");
    disc(px, py, r);
    g.strokeStyle = mix("#b98a2c", CRUST, hot);
    g.lineWidth = Math.min(2, r * 0.12);
    g.stroke();
    return r;
  }
  function stranger(x, y, size, turn) { // The other body, as big as Mars.
    const [px, py, r] = [X(x), Y(y), size * cam.scale];
    disc(px, py, r);
    g.fillStyle = STONE;
    g.fill();
    onto(px, py, r, turn, () => { g.fillStyle = "#695b9f"; g.fill(SPOTS); });
    shade(px, py, r, "rgba(40, 20, 80, .22)");
  }
  function mars({ spin, tide, bulge }) {
    const [px, py, r] = [X(0), Y(0), cam.scale];
    bulged(px, py, r * (1 + tide), r * (1 - 0.2 * tide), bulge, "#dc7f52");
    onto(px, py, r * 1.01, spin, () => { g.fillStyle = "#c4643b"; g.fill(SPOTS); g.fillStyle = ICE; g.beginPath(); g.arc(0, 0, 0.12, 0, 6.2832); g.fill(); });
    shade(px, py, r, "rgba(90, 20, 0, .16)");
  }
  function chip(x, y, size, turn, colour, shape = 0) {
    const [px, py, c, s] = [X(x), Y(y), Math.cos(turn) * size, Math.sin(turn) * size];
    g.beginPath();
    CHIPS[shape % CHIPS.length].forEach(([u, v], i) => g[i ? "lineTo" : "moveTo"](px + u * c - v * s, py + u * s + v * c));
    g.closePath();
    g.fillStyle = colour;
    g.fill();
  }

  /** Paints in the coordinates of something that stands on the ground: up is away from the centre, `size` is 1. */
  function standing(x, y, angle, size, paint) {
    g.save();
    g.translate(X(x), Y(y));
    g.rotate(Math.PI / 2 - angle * cam.flip);
    g.scale(size * cam.scale, -size * cam.scale);
    g.lineCap = "round";
    g.lineJoin = "round";
    paint();
    g.restore();
  }
  const stroke = (colour, width, ...points) => {
    g.strokeStyle = colour;
    g.lineWidth = width;
    g.beginPath();
    points.forEach(([x, y], i) => g[i ? "lineTo" : "moveTo"](x, y));
    g.stroke();
  };
  function person(x, y, angle, size, { shirt = RED, step = 0, points = false } = {}) {
    standing(x, y, angle, size, () => {
      const swing = 0.13 * Math.sin(step);
      stroke(INK, 0.12, [0, 0.44], [0.06 + swing, 0.05]);
      stroke(INK, 0.12, [0, 0.44], [-0.06 - swing, 0.05]);
      stroke(shirt, 0.085, [-0.1, 0.68], [-0.2 - swing, 0.45]);
      stroke(shirt, 0.085, [0.1, 0.68], points ? [0.27, 0.93] : [0.2 + swing, 0.45]);
      stroke(shirt, 0.25, [0, 0.5], [0, 0.65]);
      g.fillStyle = "#f2c49b";
      g.beginPath(); g.arc(0, 0.92, 0.13, 0, 6.2832); g.fill();
      g.fillStyle = INK;
      g.beginPath(); g.arc(0, 0.945, 0.135, 0.1, 3.04); g.fill();
    });
  }
  function boat(x, y, angle, size) {
    standing(x, y, angle, size, () => {
      g.fillStyle = RED;
      g.beginPath(); g.moveTo(-0.5, 0.2); g.lineTo(0.5, 0.2); g.quadraticCurveTo(0.35, -0.12, 0, -0.12); g.quadraticCurveTo(-0.35, -0.12, -0.5, 0.2); g.fill();
      stroke(INK, 0.06, [0, 0.2], [0, 1.05]);
      g.fillStyle = "#fff";
      g.strokeStyle = INK;
      g.lineWidth = 0.05;
      g.beginPath(); g.moveTo(0.07, 0.98); g.lineTo(0.52, 0.34); g.lineTo(0.07, 0.34); g.closePath(); g.fill(); g.stroke();
    });
  }
  function cloudlet(angle, height, size, wet) {
    standing(...at(height, angle), angle, size, () => {
      if (wet > 0) for (const [x, off] of [[-0.42, 0], [0, 0.45], [0.42, 0.2]]) {
        const fall = (wet + off) % 1;
        stroke(BLUE, 0.07, [x, -0.3 - 0.75 * fall], [x, -0.5 - 0.75 * fall]);
      }
      g.fillStyle = "#fff";
      for (const [x, y, r] of [[-0.42, 0, 0.26], [0, 0.16, 0.36], [0.42, 0.02, 0.28], [0, -0.06, 0.24]]) { g.beginPath(); g.arc(x, y, r, 0, 6.2832); g.fill(); }
    });
  }

  /** An arrow from a point, `length` in world units along `angle`; `grown` 0 to 1. */
  function arrow(x, y, angle, length, colour, grown = 1, width = 9) {
    if (grown <= 0.02) return;
    const w = cam.small ? width * 0.8 : width;
    const long = Math.max(length * cam.scale * grown, w * 1.2);
    g.save();
    g.translate(X(x), Y(y));
    g.rotate(-angle * cam.flip);
    const head = Math.min(long, w * 2.5);
    g.beginPath();
    g.moveTo(0, -w / 2);
    g.lineTo(long - head, -w / 2);
    g.lineTo(long - head, -w * 1.25);
    g.lineTo(long, 0);
    g.lineTo(long - head, w * 1.25);
    g.lineTo(long - head, w / 2);
    g.lineTo(0, w / 2);
    g.closePath();
    g.lineJoin = "round";
    g.strokeStyle = "rgba(255, 255, 255, .9)";
    g.lineWidth = 5;
    g.stroke();
    g.fillStyle = colour;
    g.strokeStyle = colour;
    g.lineWidth = 1.5;
    g.fill();
    g.stroke();
    g.restore();
  }
  function line(points, colour, width = 3, dash = null, clear = 1) {
    if (points.length < 2 || clear <= 0) return;
    g.save();
    g.globalAlpha = clear;
    g.lineCap = "round";
    g.lineJoin = "round";
    if (dash) g.setLineDash(dash);
    g.strokeStyle = colour;
    g.lineWidth = width;
    g.beginPath();
    points.forEach(([x, y], i) => g[i ? "lineTo" : "moveTo"](X(x), Y(y)));
    g.stroke();
    g.restore();
  }
  function ring(x, y, r, colour, width = 2, dash = null, clear = 1) {
    if (clear <= 0) return;
    g.save();
    g.globalAlpha = clear;
    if (dash) g.setLineDash(dash);
    g.lineCap = "round";
    g.strokeStyle = colour;
    g.lineWidth = width;
    disc(X(x), Y(y), r * cam.scale);
    g.stroke();
    g.restore();
  }
  /** A turning arrow around a centre, from angle `from` over `sweep`; its radius in pixels. */
  function turning(px, py, r, from, sweep, colour, width = 5, clear = 1) {
    g.save();
    g.globalAlpha = clear;
    g.strokeStyle = colour;
    g.fillStyle = colour;
    g.lineWidth = width;
    g.lineCap = "round";
    const f = -cam.flip;
    const end = from + sweep;
    g.beginPath();
    g.arc(px, py, r, f * from, f * end, f * sweep < 0);
    g.stroke();
    const way = Math.sign(sweep) * f;
    g.translate(px + r * Math.cos(f * end), py + r * Math.sin(f * end));
    g.rotate(f * end + way * Math.PI / 2);
    g.beginPath();
    g.moveTo(width * 2.6, 0); g.lineTo(-width * 0.6, -width * 1.7); g.lineTo(-width * 0.6, width * 1.7);
    g.closePath();
    g.fill();
    g.restore();
  }

  const font = (size, weight = 600) => `${weight} ${size}px "IBM Plex Sans", system-ui, sans-serif`;
  /** Words at a point of the screen; `width` breaks them into lines. Returns the box they take. */
  function words(px, py, text, { size = 17, colour = INK, align = "center", weight = 600, clear = 1, width = 0, halo = true } = {}) {
    if (clear <= 0 || !text) return null;
    g.save();
    g.globalAlpha = clear;
    g.font = font(cam.small ? Math.max(15, size * 0.86) : size, weight);
    g.textBaseline = "middle";
    const rows = [""];
    for (const word of text.split(" ")) {
      const more = rows.at(-1) ? `${rows.at(-1)} ${word}` : word;
      if (width && rows.at(-1) && g.measureText(more).width > width) rows.push(word);
      else rows[rows.length - 1] = more;
    }
    const high = (cam.small ? Math.max(15, size * 0.86) : size) * 1.25;
    const wide = Math.max(...rows.map((row) => g.measureText(row).width));
    const x = Math.min(cam.width - 12 - (align === "center" ? wide / 2 : align === "left" ? wide : 0), Math.max(12 + (align === "center" ? wide / 2 : align === "right" ? wide : 0), px));
    g.textAlign = align;
    rows.forEach((row, i) => {
      const y = py + (i - (rows.length - 1) / 2) * high;
      if (halo) { g.lineJoin = "round"; g.lineWidth = 6; g.strokeStyle = "rgba(242, 248, 251, .9)"; g.strokeText(row, x, y); }
      g.fillStyle = colour;
      g.fillText(row, x, y);
    });
    g.restore();
    return { wide, high: high * rows.length };
  }
  /** Where to take hold: a ring that calls, and a finger's dot that shows the gesture until the learner has begun. */
  function handle(px, py, time, finger = null, colour = RED) {
    g.save();
    g.strokeStyle = colour;
    const beat = (time * 0.8) % 1;
    g.globalAlpha = 1 - beat;
    g.lineWidth = 3;
    disc(px, py, 16 + 22 * beat);
    g.stroke();
    g.globalAlpha = 1;
    if (finger) {
      disc(finger[0], finger[1], 15);
      g.fillStyle = "rgba(29, 43, 58, .2)";
      g.fill();
      g.lineWidth = 2.5;
      g.strokeStyle = INK;
      g.stroke();
    }
    g.restore();
  }
  function resize(width, height, ratio) {
    const dpr = Math.min(2.5, ratio || 1);
    Object.assign(canvas, { width: Math.round(width * dpr), height: Math.round(height * dpr) });
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    Object.assign(cam, { width, height, small: Math.min(width, height) < 520 });
  }
  return { g, cam, X, Y, at, back, seen, disc, ground, earth, moon, stranger, mars, chip, person, boat, cloudlet, arrow, line, ring, turning, words, handle, resize, shade, onto };
}
