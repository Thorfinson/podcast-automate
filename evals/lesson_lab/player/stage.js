// What every lesson's picture needs and none should write again: events, moving values, and a pen that writes, marks a
// place to touch and keeps to the screen. The lesson "saalfeld" builds on it; "moon" is older and carries its own.
export const TURN = 2 * Math.PI;
export const INK = "#1d2b3a";
export const FAINT = "#5d7180";
export const RED = "#d8431f";
export const clamp = (value, low = 0, high = 1) => Math.min(high, Math.max(low, value));
export const smooth = (t) => t * t * (3 - 2 * t);
export const mixed = (a, b, t) => a + (b - a) * t;
/** Overshoots a little and settles, for what lands or pops up. */
export const spring = (t) => 1 - (1 - t) ** 3 * Math.cos(4.2 * t);
const part = (hex, i) => parseInt(hex.slice(1 + 2 * i, 3 + 2 * i), 16);
export const mix = (a, b, t) => `#${[0, 1, 2].map((i) => Math.round(mixed(part(a, i), part(b, i), clamp(t))).toString(16).padStart(2, "0")).join("")}`;
/** The same "random" numbers every time, so that the picture looks the same every time. */
export function dice(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function createEvents() {
  const listeners = new Map();
  return {
    on(name, fn) {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(fn);
      return () => listeners.get(name).delete(fn);
    },
    emit: (name, detail = {}) => [...(listeners.get(name) ?? [])].forEach((fn) => fn(detail)),
  };
}

export function createClock() {
  let tasks = [];
  return {
    after: (seconds, fn) => { tasks.push({ t: -seconds, fn }); },
    /** Moves values of an object; a later move of the same value replaces an earlier one. */
    to(target, values, seconds, ease = smooth) {
      for (const task of tasks) if (task.target === target) for (const key of Object.keys(values)) delete task.values[key];
      if (!seconds) return Object.assign(target, values);
      const from = Object.fromEntries(Object.keys(values).map((key) => [key, target[key]]));
      tasks.push({ t: 0, seconds, target, from, values: { ...values }, ease });
      return target;
    },
    pass(dt) {
      const now = tasks;
      tasks = [];
      for (const task of now) {
        task.t += dt;
        if (task.fn) { if (task.t >= 0) task.fn(); else tasks.push(task); continue; }
        const done = task.ease(Math.min(1, task.t / task.seconds));
        for (const key of Object.keys(task.values)) task.target[key] = mixed(task.from[key], task.values[key], done);
        if (task.t < task.seconds) tasks.push(task);
      }
    },
    clear() { tasks = []; },
  };
}

/** A pen in the pixels of the screen. */
export function createPen(canvas) {
  const pen = { g: canvas.getContext("2d"), width: 1, height: 1, small: false, ratio: 1 };
  const disc = (x, y, r) => { pen.g.beginPath(); pen.g.arc(x, y, Math.max(0, r), 0, TURN); };

  pen.disc = disc;
  pen.resize = (width, height, ratio) => {
    pen.ratio = Math.min(2.5, ratio || 1);
    Object.assign(canvas, { width: Math.round(width * pen.ratio), height: Math.round(height * pen.ratio) });
    pen.g.setTransform(pen.ratio, 0, 0, pen.ratio, 0, 0);
    Object.assign(pen, { width, height, small: Math.min(width, height) < 520 });
  };
  pen.shape = (points, colour, close = true) => {
    const { g } = pen;
    g.beginPath();
    points.forEach(([x, y], i) => g[i ? "lineTo" : "moveTo"](x, y));
    if (close) g.closePath();
    if (colour) { g.fillStyle = colour; g.fill(); }
  };
  pen.line = (points, colour, width = 3, { dash = null, clear = 1 } = {}) => {
    if (points.length < 2 || clear <= 0) return;
    const { g } = pen;
    g.save();
    g.globalAlpha *= clear;
    Object.assign(g, { lineCap: "round", lineJoin: "round", strokeStyle: colour, lineWidth: width });
    if (dash) g.setLineDash(dash);
    pen.shape(points, null, false);
    g.stroke();
    g.restore();
  };
  pen.size = (size) => (pen.small ? Math.max(15, size * 0.86) : size);
  /** Words around a point; `width` breaks them into lines. They never leave the screen. Returns the box they take. */
  pen.words = (px, py, text, { size = 17, colour = INK, align = "center", weight = 600, clear = 1, width = 0, halo = "rgba(248, 251, 244, .92)", above = false } = {}) => {
    if (clear <= 0 || !text) return null;
    const { g } = pen;
    g.save();
    g.globalAlpha *= clear;
    const high = pen.size(size);
    g.font = `${weight} ${high}px "IBM Plex Sans", system-ui, sans-serif`;
    g.textBaseline = "middle";
    const rows = [""];
    for (const word of text.split(" ")) {
      const more = rows.at(-1) ? `${rows.at(-1)} ${word}` : word;
      if (width && rows.at(-1) && g.measureText(more).width > width) rows.push(word);
      else rows[rows.length - 1] = more;
    }
    const step = high * 1.2;
    const wide = Math.max(...rows.map((row) => g.measureText(row).width));
    const [left, right] = align === "center" ? [wide / 2, wide / 2] : align === "left" ? [0, wide] : [wide, 0];
    const x = clamp(px, 10 + left, pen.width - 10 - right);
    const top = above ? py - step * (rows.length - 0.5) : py - ((rows.length - 1) / 2) * step;
    g.textAlign = align;
    rows.forEach((row, i) => {
      if (halo) { Object.assign(g, { lineJoin: "round", lineWidth: 6, strokeStyle: halo }); g.strokeText(row, x, top + i * step); }
      g.fillStyle = colour;
      g.fillText(row, x, top + i * step);
    });
    g.restore();
    return { wide, high: step * rows.length };
  };
  /** Where to touch: a ring that calls, and a finger's dot that shows the gesture until the learner has begun. */
  pen.handle = (px, py, time, { finger = null, size = 16, colour = RED } = {}) => {
    const { g } = pen;
    g.save();
    const beat = (time * 0.8) % 1;
    g.strokeStyle = colour;
    g.lineWidth = 4;
    g.globalAlpha = 1 - beat;
    disc(px, py, size + 22 * beat);
    g.stroke();
    g.globalAlpha = 1;
    if (finger) {
      disc(finger[0], finger[1], 15);
      Object.assign(g, { fillStyle: "rgba(29, 43, 58, .25)", lineWidth: 2.5, strokeStyle: INK });
      g.fill();
      g.stroke();
    }
    g.restore();
  };
  return pen;
}
