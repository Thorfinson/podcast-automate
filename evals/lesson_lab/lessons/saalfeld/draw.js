// What things look like in "Warum wechselte Saalfeld so oft den Besitzer?": flat shapes in few colours. A colour always
// means the same lord, on their cloak, their flag and in the band of years. What is uncertain is grey or dashed.
import { FAINT, INK, RED, TURN, clamp, dice, mix, mixed, spring } from "/player/stage.js";
import { LAND, RIVERS, place } from "./land.js";

export const PAPER = "#cbdfea";
export const GRASS = "#cfe2b4";
export const GOLD = "#e2a412";
export const LORDS = {
  king: { colour: GOLD, dark: "#b57c05" }, ezzo: { colour: "#1f9a8c", dark: "#14756a" }, cologne: { colour: "#7d5ba6", dark: "#5e4183" },
  unknown: { colour: "#b4c0c7", dark: "#7e8d97" }, counts: { colour: "#2b74bd", dark: "#1b5590" }, wettin: { colour: "#26303a", dark: "#0f161c" },
};
const [ROOF, ROOFS] = ["#d2603c", ["#d2603c", "#c4553a", "#df7a4c", "#b94d36"]];
const [WALL, STONE, WOOD, SLATE, SKIN] = ["#f8eed9", "#c3ccd2", "#a47148", "#5c6f82", "#f0c39c"];
const [WATER, SHORE, PARCHMENT, SILVER] = ["#79bce6", "#5aa3d2", "#fbf0cf", "#dfe6ea"];

/** Everything a figure can be. `hat`: crown, mitre, cap, veil or none; kings without `crown` wear it beside them. */
export const PEOPLE = {
  heinrich: { name: "König Heinrich", cloak: GOLD, hair: "#5b3a22", beard: "#5b3a22", hat: "crown", staff: "sceptre" },
  ezzo: { name: "Ezzo", cloak: LORDS.ezzo.colour, hair: "#a8652c", beard: "#a8652c", hat: "band" },
  richeza: { name: "Ezzos Tochter", cloak: "#49b6a8", hair: "#a8652c", hat: "veil" },
  arch: { name: "Erzbischof von Köln", cloak: LORDS.cologne.colour, hair: "#8b8f94", hat: "mitre", staff: "crook" },
  barbarossa: { name: "Kaiser Barbarossa", cloak: GOLD, hair: "#d4572a", beard: "#d4572a", hat: "crown", staff: "sceptre" },
  otto: { name: "Du: Otto", cloak: RED, hair: "#d9a441", beard: "#d9a441", hat: "crown", mine: true },
  philipp: { name: "Philipp", cloak: "#e8bb4a", hair: "#efd58a", hat: "crown" },
  albrecht: { name: "Erzbischof von Magdeburg", cloak: "#9a7cc0", hair: "#4a3b30", hat: "mitre", staff: "crook" },
  heinz: { name: "", cloak: LORDS.counts.colour, hair: "#3f2d20", beard: "#3f2d20", hat: "cap" },
  guenther: { name: "Grafen von Schwarzburg", cloak: "#3f8bd3", hair: "#7a4e2a", hat: "cap" },
  wettin: { name: "Die Wettiner", cloak: LORDS.wettin.colour, hair: "#6b4a2c", beard: "#6b4a2c", hat: "cap", stripes: true },
  karl: { name: "König Karl", cloak: GOLD, hair: "#33241a", beard: "#33241a", hat: "crown", staff: "sceptre" },
  bishop: { name: "Bischof von Würzburg", cloak: LORDS.cologne.colour, hair: "#a0522d", hat: "mitre", staff: "crook" },
  anna: { name: "", cloak: "#b5563f", hair: "#5b3a22", hat: "veil" },
  bert: { name: "Bürger von Rothenburg", cloak: "#8a9a4b", hair: "#7a4e2a", beard: "#7a4e2a", hat: "none" },
  carl: { name: "", cloak: "#c78a3a", hair: "#2d2019", hat: "band" },
};

export function createArt(pen) {
  const ink = (colour, width) => { Object.assign(pen.g, { strokeStyle: colour, lineWidth: width, lineCap: "round", lineJoin: "round" }); };
  /** Runs `paint` around a point, with y upward and `size` pixels to one. */
  function around(px, py, size, paint, turn = 0) {
    const { g } = pen;
    g.save();
    g.translate(px, py);
    g.rotate(turn);
    g.scale(size, -size);
    paint(g);
    g.restore();
  }
  const fill = (g, colour, path) => { g.beginPath(); path(g); g.fillStyle = colour; g.fill(); };
  const poly = (...points) => (g) => { points.forEach(([x, y], i) => g[i ? "lineTo" : "moveTo"](x, y)); g.closePath(); };
  const box = (x, y, w, h) => (g) => g.rect(x, y, w, h);
  const ball = (x, y, r) => (g) => { g.moveTo(x + r, y); g.arc(x, y, r, 0, TURN); };

  // --- people -------------------------------------------------------------------------------------------------------
  function crown(px, py, size, { turn = 0, colour = GOLD } = {}) {
    around(px, py, size, (g) => {
      fill(g, colour, poly([-0.14, 0], [-0.17, 0.17], [-0.075, 0.09], [0, 0.2], [0.075, 0.09], [0.17, 0.17], [0.14, 0]));
      ink("#9a6a06", 0.014);
      g.stroke();
      fill(g, "#c33a22", ball(0, 0.045, 0.024));
      for (const [x, y] of [[-0.17, 0.17], [0, 0.2], [0.17, 0.17]]) fill(g, "#fff3c9", ball(x, y, 0.022));
    }, turn);
  }
  /** Where a figure's hand is, in pixels; side -1 is the one on the left of the screen. */
  const handOf = ({ px, py, h, raise = 0, raiseLeft = 0 }, side = 1) => {
    const up = side > 0 ? raise : raiseLeft;
    return [px + side * h * mixed(0.3, 0.36, up), py - h * mixed(0.4, 0.86, up)];
  };
  /**
   * A figure of height `h` in pixels, standing at px, py. `crowned`: how far the crown has come down on the head.
   * `pale` turns it grey and lets it go, `look` is where the eyes go, -1 to 1.
   */
  function figure(who, { px, py, h, look = 0, raise = 0, raiseLeft = 0, step = 0, crowned = 1, pale = 0, clear = 1, back = 0, blink = false }) {
    if (clear <= 0) return;
    const me = PEOPLE[who];
    const tone = (colour) => mix(colour, "#b9c4ca", pale);
    const bounce = Math.abs(Math.sin(step)) * 0.05;
    const { g: page } = pen;
    page.save();
    page.globalAlpha *= clear;
    fill(page, "rgba(40, 60, 30, .18)", (g) => g.ellipse(px, py, h * 0.33, h * 0.045, 0, 0, TURN));
    around(px, py - bounce * h, h, (g) => {
      const cloak = (b) => { b.moveTo(-0.15, 0.63); b.bezierCurveTo(-0.29, 0.5, -0.29, 0.16, -0.3, 0.01); b.quadraticCurveTo(0, -0.045, 0.3, 0.01); b.bezierCurveTo(0.29, 0.16, 0.29, 0.5, 0.15, 0.63); b.quadraticCurveTo(0, 0.7, -0.15, 0.63); };
      if (me.staff) {
        const x = mixed(-0.3, -0.36, raiseLeft) - 0.03;
        ink(tone(me.staff === "crook" ? "#c79a3a" : "#c08a20"), 0.028);
        g.beginPath();
        g.moveTo(x, me.staff === "crook" ? 0 : 0.3);
        g.lineTo(x, me.staff === "crook" ? 0.98 : 0.66);
        if (me.staff === "crook") g.arc(x + 0.065, 0.98, 0.065, Math.PI, -0.6, true);
        g.stroke();
        if (me.staff !== "crook") fill(g, tone(GOLD), ball(x, 0.69, 0.04));
      }
      fill(g, tone(me.cloak), cloak);
      g.save();
      g.beginPath();
      cloak(g);
      g.clip();
      if (me.stripes) for (let y = 0.02; y < 0.7; y += 0.14) fill(g, tone("#d8a520"), box(-0.4, y, 0.8, 0.055));
      if (!back) {
        fill(g, tone(mix(me.cloak, "#ffffff", 0.72)), poly([-0.035, 0.66], [-0.1, -0.05], [0.1, -0.05], [0.035, 0.66]));
        if (me.hat === "mitre") fill(g, tone("#e8c65a"), poly([-0.02, 0.66], [-0.03, -0.05], [0.03, -0.05], [0.02, 0.66]));
      }
      fill(g, "rgba(20, 20, 50, .13)", (b) => { b.moveTo(0.1, 0.7); b.bezierCurveTo(0.2, 0.5, 0.17, 0.2, 0.14, -0.05); b.lineTo(0.4, -0.05); b.lineTo(0.4, 0.7); b.closePath(); });
      if (me.hat === "crown" || me.hat === "mitre") fill(g, tone("#fff8e6"), (b) => b.ellipse(0, 0.64, 0.17, 0.05, 0, 0, TURN));
      g.restore();
      for (const [side, up] of [[-1, raiseLeft], [1, raise]]) {
        const hand = [side * mixed(0.3, 0.36, up), mixed(0.4, 0.86, up)];
        ink(tone(mix(me.cloak, "#000000", 0.14)), 0.1);
        g.beginPath();
        g.moveTo(side * 0.17, 0.55);
        g.quadraticCurveTo(side * 0.27, mixed(0.46, 0.56, up), hand[0] - side * 0.02, hand[1] - 0.03);
        g.stroke();
        fill(g, tone(SKIN), ball(...hand, 0.046));
      }
      const veil = me.hat === "veil";
      fill(g, tone(veil ? "#ffffff" : me.hair), (b) => { b.arc(0, 0.8, 0.145, -0.5, Math.PI + 0.5); b.lineTo(-0.11, 0.68); b.lineTo(0.11, 0.68); b.closePath(); });
      if (!back) {
        fill(g, tone(SKIN), ball(0, 0.785, 0.115));
        if (me.beard) fill(g, tone(me.beard), (b) => { b.moveTo(-0.115, 0.79); b.quadraticCurveTo(-0.1, 0.62, 0, 0.61); b.quadraticCurveTo(0.1, 0.62, 0.115, 0.79); b.quadraticCurveTo(0, 0.71, -0.115, 0.79); });
        fill(g, tone(veil ? "#ffffff" : me.hair), (b) => { b.arc(0, 0.79, 0.122, 0.35, Math.PI - 0.35); b.quadraticCurveTo(0, 0.86, 0.115, 0.832); });
        const eye = look * 0.03;
        if (blink || pale > 0.6) { ink(INK, 0.014); for (const x of [-0.042, 0.042]) { g.beginPath(); g.moveTo(x + eye - 0.018, 0.79); g.lineTo(x + eye + 0.018, 0.79); g.stroke(); } }
        else fill(g, INK, (b) => { ball(-0.042 + eye, 0.792, 0.0165)(b); ball(0.042 + eye, 0.792, 0.0165)(b); });
      }
      if (me.hat === "mitre") {
        fill(g, tone("#ffffff"), poly([-0.12, 0.87], [-0.14, 1], [0, 1.17], [0.14, 1], [0.12, 0.87]));
        ink(tone("#d9b84a"), 0.022);
        g.beginPath(); g.moveTo(0, 0.88); g.lineTo(0, 1.14); g.moveTo(-0.12, 0.885); g.lineTo(0.12, 0.885); g.stroke();
      }
      if (me.hat === "cap") {
        fill(g, tone(mix(me.cloak, "#000000", 0.25)), (b) => { b.moveTo(-0.14, 0.87); b.bezierCurveTo(-0.16, 1.03, 0.16, 1.03, 0.14, 0.87); b.closePath(); });
        fill(g, tone(GOLD), box(-0.14, 0.855, 0.28, 0.035));
      }
      if (me.hat === "band") fill(g, tone(GOLD), box(-0.128, 0.85, 0.256, 0.028));
    });
    page.restore();
    if (me.hat === "crown" && crowned > 0) {
      const down = clamp(crowned);
      page.save();
      page.globalAlpha *= clear * (1 - pale) * Math.min(1, down * 4);
      crown(px, py - h * (0.885 + bounce + 0.35 * (1 - down)), h);
      page.restore();
    }
  }

  // --- things that are handed over ------------------------------------------------------------------------------------
  /** A deed `w` pixels wide around a point, with a red seal; dashed when it is worth no more than its parchment. */
  function deed(px, py, w, { words = "", from = "", turn = 0, clear = 1, hollow = 0, lit = 0 } = {}) {
    if (clear <= 0) return;
    const { g } = pen;
    const h = w * 0.72;
    g.save();
    g.globalAlpha *= clear;
    g.translate(px, py);
    g.rotate(turn);
    if (lit) { g.beginPath(); g.roundRect(-w / 2 - 7, -h / 2 - 7, w + 14, h + 14, 10); g.fillStyle = RED; g.globalAlpha *= lit; g.fill(); g.globalAlpha = clear; }
    g.beginPath();
    g.moveTo(-w / 2, -h / 2);
    g.quadraticCurveTo(0, -h / 2 - w * 0.03, w / 2, -h / 2);
    g.quadraticCurveTo(w / 2 + w * 0.025, 0, w / 2, h / 2);
    g.quadraticCurveTo(0, h / 2 + w * 0.03, -w / 2, h / 2);
    g.quadraticCurveTo(-w / 2 + w * 0.025, 0, -w / 2, -h / 2);
    g.closePath();
    g.fillStyle = mix(PARCHMENT, "#eef2f0", hollow);
    g.fill();
    ink(mix("#b99a55", "#93a2ab", hollow), Math.max(1.5, w * 0.014));
    if (hollow > 0.5) g.setLineDash([7, 7]);
    g.stroke();
    g.setLineDash([]);
    ink(mix("#cdb67c", "#c3ccd1", hollow), Math.max(1.5, w * 0.02));
    const big = w > 88 && words;
    for (const y of big ? [-0.33, 0.24] : [-0.24, -0.08, 0.08, 0.24]) { g.beginPath(); g.moveTo(-w * 0.38, y * h); g.lineTo(w * (y > 0.2 ? 0.12 : 0.38), y * h); g.stroke(); }
    if (big) {
      g.font = '700 20px "IBM Plex Sans", system-ui, sans-serif';
      const size = Math.min(w * 0.17, 40, (20 * w * 0.86) / g.measureText(words).width);
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.fillStyle = mix(INK, "#74848e", hollow);
      g.font = `700 ${size}px "IBM Plex Sans", system-ui, sans-serif`;
      g.fillText(words, 0, -h * 0.05);
      if (from) { g.font = `600 ${Math.max(13, size * 0.5)}px "IBM Plex Sans", system-ui, sans-serif`; g.fillText(from, 0, -h * 0.05 - size * 0.95); }
    }
    pen.line([[w * 0.28, h / 2 - 2], [w * 0.28, h / 2 + w * 0.05]], mix("#b99a55", "#93a2ab", hollow), Math.max(2, w * 0.025));
    pen.disc(w * 0.28, h / 2 + w * 0.1, w * 0.085);
    g.fillStyle = mix("#c33a22", "#9fadb5", hollow);
    g.fill();
    pen.disc(w * 0.28, h / 2 + w * 0.1, w * 0.045);
    ink(mix("#8f2612", "#83929b", hollow), Math.max(1, w * 0.012));
    g.stroke();
    g.restore();
  }
  /** A flag on its pole; px, py is the pole's foot, `h` its height. `sure` below a half: nobody knows whose it is. */
  function flag(px, py, h, who, time, { sure = 1, clear = 1, pole = 1 } = {}) {
    if (clear <= 0) return;
    const { g } = pen;
    const lord = LORDS[who] ?? LORDS.unknown;
    g.save();
    g.globalAlpha *= clear;
    if (pole) pen.line([[px, py], [px, py - h]], "#6d533c", Math.max(2, h * 0.045));
    const [w, high, top] = [h * 0.62, h * 0.42, py - h + 1];
    const wave = (u) => Math.sin(time * 3.2 - u * 4) * h * 0.035 * u;
    const edge = (v) => Array.from({ length: 9 }, (_, i) => [px + (w * i) / 8, top + v * high + wave(i / 8)]);
    const cloth = [...edge(0), ...edge(1).reverse()];
    pen.shape(cloth, sure > 0.5 ? lord.colour : "#e6ecef");
    g.save();
    pen.shape(cloth, null);
    g.clip();
    const [mx, my] = [px + w / 2, top + high / 2 + wave(0.5)];
    if (who === "king") crown(mx, my + high * 0.3, high * 3.1, { colour: "#4a3208" });
    if (who === "cologne") { pen.line([[mx, my - high], [mx, my + high]], "#fff", high * 0.2); pen.line([[mx - w, my], [mx + w, my]], "#fff", high * 0.2); }
    if (who === "counts") { pen.disc(mx, my, high * 0.27); g.fillStyle = "#f3c744"; g.fill(); }
    if (who === "ezzo") pen.line([[px, my], [px + w, my]], "#fff", high * 0.2);
    if (who === "wettin") for (let i = 0; i < 3; i += 1) pen.line([[px, top + high * (0.2 + i * 0.36) + wave(0)], [px + w, top + high * (0.2 + i * 0.36) + wave(1)]], "#e0ab22", high * 0.16);
    g.restore();
    pen.shape(cloth, null);
    ink(sure > 0.5 ? lord.dark : "#7e8d97", Math.max(1.5, h * 0.022));
    if (sure <= 0.5) g.setLineDash([5, 5]);
    g.stroke();
    g.setLineDash([]);
    if (who === "unknown") pen.words(mx, my + 1, "?", { size: Math.max(15, high * 0.8), colour: "#5d7180", weight: 700, halo: null });
    g.restore();
  }
  function coin(px, py, r, { colour = SILVER, clear = 1 } = {}) {
    if (clear <= 0) return;
    const { g } = pen;
    g.save();
    g.globalAlpha *= clear;
    pen.disc(px, py, r);
    g.fillStyle = colour;
    g.fill();
    ink("#8b9aa3", Math.max(1.5, r * 0.18));
    g.stroke();
    pen.disc(px, py, r * 0.5);
    g.stroke();
    g.restore();
  }
  /** A chest; `full` 0 to 1 shows how much lies in it. An empty one can carry what should be in it. */
  function chest(px, py, w, full, { words = "", clear = 1 } = {}) {
    if (clear <= 0) return;
    const { g } = pen;
    const h = w * 0.5;
    g.save();
    g.globalAlpha *= clear;
    g.beginPath(); g.ellipse(px, py, w * 0.56, w * 0.07, 0, 0, TURN); g.fillStyle = "rgba(40, 60, 30, .18)"; g.fill();
    pen.shape([[px - w * 0.46, py - h], [px - w * 0.5, py - h * 1.75], [px + w * 0.5, py - h * 1.75], [px + w * 0.46, py - h]], "#8c5e3a");
    pen.shape([[px - w * 0.41, py - h * 1.05], [px - w * 0.44, py - h * 1.62], [px + w * 0.44, py - h * 1.62], [px + w * 0.41, py - h * 1.05]], "#6b4527");
    const rows = Math.round(full * 14);
    for (let i = 0; i < rows; i += 1) coin(px - w * 0.34 + (i % 7) * w * 0.113, py - h * (1.02 + 0.2 * Math.floor(i / 7)), w * 0.075);
    pen.shape([[px - w * 0.46, py - h], [px + w * 0.46, py - h], [px + w * 0.43, py], [px - w * 0.43, py]], WOOD);
    ink("#6b4527", Math.max(2, w * 0.03));
    g.beginPath(); g.moveTo(px - w * 0.46, py - h); g.lineTo(px + w * 0.46, py - h); g.stroke();
    if (words) pen.words(px, py - h * 0.48, words, { size: Math.max(15, w * 0.15), colour: "#fff6e2", halo: null, weight: 700 });
    g.restore();
  }
  /** A thread that hangs from one point to another; `loose` when nobody holds it any more. */
  function thread(from, to, time, { clear = 1, dashed = false, sag = 0.16 } = {}) {
    if (clear <= 0) return;
    const [dx, dy] = [to[0] - from[0], to[1] - from[1]];
    const low = Math.hypot(dx, dy) * sag * (1 + 0.05 * Math.sin(time * 1.4));
    const points = Array.from({ length: 25 }, (_, i) => { const t = i / 24; return [from[0] + dx * t, from[1] + dy * t + 4 * low * t * (1 - t)]; });
    pen.line(points, "#fff", 7, { clear: clear * 0.75 });
    pen.line(points, RED, 3.5, { clear, dash: dashed ? [3, 9] : null });
    for (const [x, y] of [from, to]) { pen.g.save(); pen.g.globalAlpha *= clear; pen.disc(x, y, 5); pen.g.fillStyle = RED; pen.g.fill(); pen.g.restore(); }
  }

  // --- the map --------------------------------------------------------------------------------------------------------
  const roll = dice(12);
  const range = (rows) => rows.flatMap(([lon, lat, size, count, spread]) => Array.from({ length: count }, () => {
    const [x, y] = place(lon + (roll() - 0.5) * spread, lat + (roll() - 0.5) * spread * 0.45);
    return [x, y, size * (0.75 + 0.5 * roll())];
  })).sort((a, b) => b[1] - a[1]);
  // The Thuringian Forest and the Slate Mountains in a chain, then Harz, Rhön, Ore Mountains, Sauerland, Black Forest, Bohemian Forest.
  const HILLS = range([[10.3, 50.93, 0.09, 2, 0.15], [10.5, 50.8, 0.11, 3, 0.2], [10.75, 50.65, 0.12, 3, 0.2], [11, 50.5, 0.11, 3, 0.24], [11.3, 50.38, 0.1, 3, 0.26], [11.7, 50.25, 0.1, 3, 0.3],
    [10.6, 51.76, 0.13, 6, 0.6], [9.95, 50.45, 0.1, 5, 0.4], [12.9, 50.5, 0.12, 7, 0.9], [8.2, 51.15, 0.1, 6, 0.9], [8.2, 48.4, 0.12, 6, 0.4], [13, 49, 0.13, 7, 0.9], [6.7, 50.3, 0.09, 5, 0.7], [9.3, 51.3, 0.08, 4, 0.6]]);
  /** The land under the figures. `at` turns a place into pixels, `scale` is the pixels of one degree. */
  function map(at, scale, { labels = 0 } = {}) {
    const { g } = pen;
    g.fillStyle = PAPER;
    g.fillRect(0, 0, pen.width, pen.height);
    const outline = (rows, close) => { g.beginPath(); for (const row of rows) { for (let i = 0; i < row.length; i += 2) g[i ? "lineTo" : "moveTo"](...at(row[i], row[i + 1])); if (close) g.closePath(); } };
    outline(LAND, true);
    ink("rgba(255, 255, 255, .6)", 16);
    g.stroke();
    g.fillStyle = "#e3edcd";
    g.fill();
    ink("#a3bd8c", 2);
    g.stroke();
    const alps = at(0, -4.8)[1]; // The outlines end south of the Alps, the land does not.
    if (alps < pen.height) g.fillRect(0, alps, pen.width, pen.height - alps);
    const north = at(0, 6)[1]; // And in the north Denmark is cut off: it fades away.
    if (north > 0) {
      const haze = g.createLinearGradient(0, north, 0, north + scale * 1.6);
      haze.addColorStop(0, PAPER);
      haze.addColorStop(1, `${PAPER}00`);
      g.fillStyle = haze;
      g.fillRect(0, 0, pen.width, north + scale * 1.6);
    }
    const thick = clamp(scale / 110, 0.55, 2);
    for (const [name, rows] of Object.entries(RIVERS)) {
      outline(rows, false);
      ink(WATER, (name === "Rhein" || name === "Donau" ? 5 : name === "Elbe" ? 4.4 : 3.2) * thick);
      g.stroke();
    }
    for (const [x, y, size] of HILLS) {
      const [px, py] = at(x, y);
      const r = size * scale;
      if (px < -r || px > pen.width + r || py < -r || py > pen.height + r) continue;
      const hill = (from) => { g.beginPath(); g.moveTo(px + from * r, py); g.quadraticCurveTo(px + from * r * 0.45, py - r * 1.15, px, py - r * 1.15); };
      hill(-1); g.quadraticCurveTo(px + r * 0.45, py - r * 1.15, px + r, py); g.closePath(); g.fillStyle = "#b7d099"; g.fill();
      hill(1); g.quadraticCurveTo(px + r * 0.2, py - r * 0.5, px + r * 0.1, py); g.closePath(); g.fillStyle = "#9fbd80"; g.fill();
    }
    if (labels) pen.words(...at(-0.95, -0.12), "Thüringer Wald", { size: 17, colour: "#55703a", clear: labels, halo: "rgba(227, 237, 205, .9)" });
  }
  /** A place on the map: a church, a town or a castle, `size` pixels high. */
  function spot(px, py, size, kind, { name = "", clear = 1 } = {}) {
    if (clear <= 0) return;
    pen.g.save();
    pen.g.globalAlpha *= clear;
    around(px, py, size, (g) => {
      fill(g, "rgba(90, 130, 60, .35)", (b) => b.ellipse(0.02, 0.02, 0.78, 0.2, 0, 0, TURN));
      if (kind === "castle") {
        fill(g, STONE, box(-0.38, 0, 0.76, 0.42));
        for (const x of [-0.46, 0.22]) fill(g, "#aab6be", box(x, 0, 0.24, 0.72));
        for (const x of [-0.46, -0.3, 0.22, 0.38]) fill(g, "#aab6be", box(x, 0.7, 0.08, 0.1));
        fill(g, "#56636c", box(-0.09, 0, 0.18, 0.24));
      } else if (kind === "town") {
        for (const [x, h, w] of [[-0.42, 0.34, 0.3], [0.14, 0.4, 0.32], [-0.14, 0.52, 0.3]]) { fill(g, WALL, box(x, 0, w, h)); fill(g, ROOF, poly([x - 0.04, h], [x + w / 2, h + 0.26], [x + w + 0.04, h])); }
      } else {
        fill(g, "#f3e2bf", box(-0.18, 0, 0.62, 0.4));
        for (const x of [0, 0.2]) fill(g, "#7c8fa0", box(x, 0.12, 0.08, 0.16));
        fill(g, SLATE, poly([-0.2, 0.4], [-0.1, 0.62], [0.36, 0.62], [0.46, 0.4]));
        for (const x of kind === "cathedral" ? [-0.42, -0.2] : [-0.36]) { fill(g, "#e9d6b0", box(x, 0, 0.2, 0.7)); fill(g, SLATE, poly([x - 0.03, 0.7], [x + 0.1, 1.06], [x + 0.23, 0.7])); }
      }
    });
    pen.g.restore();
    if (name) pen.words(px, py + 15, name, { size: 16, clear, halo: "rgba(227, 237, 205, .95)" });
  }
  /** Saalfeld as it stands on the map: a court with a few huts at first, a town from Barbarossa's time, then its tower. */
  function mini(px, py, size, year) {
    around(px, py, size, (g) => {
      fill(g, "rgba(90, 130, 60, .35)", (b) => b.ellipse(0, 0.02, 0.86, 0.2, 0, 0, TURN));
      for (const [x, y, w, h, roof] of [[-0.62, 0.1, 0.24, 0.2, 0], [-0.32, 0.14, 0.24, 0.24, 2], [0.02, 0.13, 0.22, 0.22, 1], [0.5, 0.08, 0.22, 0.2, 2], [-0.5, -0.06, 0.28, 0.22, 1], [-0.12, -0.08, 0.3, 0.24, 0], [0.26, -0.04, 0.24, 0.2, 3]].filter((_, i) => year > 1150 || i === 2 || i === 6)) {
        fill(g, WALL, box(x, y, w, h));
        fill(g, ROOFS[roof], poly([x - 0.03, y + h], [x + w / 2, y + h + 0.17], [x + w + 0.03, y + h]));
      }
      const high = year > 1300 ? 0.5 : 0.3;
      fill(g, STONE, box(0.2, 0.16, 0.32, high));
      fill(g, "#aab6be", box(0.4, 0.16, 0.12, high));
      if (year > 1300) for (const x of [0.2, 0.33, 0.46]) fill(g, "#aab6be", box(x, 0.65, 0.06, 0.07));
      else fill(g, SLATE, poly([0.16, 0.46], [0.24, 0.62], [0.48, 0.62], [0.56, 0.46]));
    });
  }

  // --- the town, seen from across the Saale ---------------------------------------------------------------------------
  // x runs from -5 to 5, y upward from the river's bank. Nobody knows what it looked like; only what stood there.
  const HOMES = (() => {
    const pick = dice(5);
    const homes = [];
    const free = (x, y) => ![[-2.75, 1.0, 0.62], [0.95, 0.92, 0.7], [-0.25, 1.35, 0.55]].some(([a, b, r]) => Math.abs(x - a) < r && y - b > -0.55 && y - b < 0.35);
    [[2.5, 11, 0.62], [2.05, 11, 0.7], [1.55, 11, 0.8], [1.02, 10, 0.88], [0.5, 9, 0.96]].forEach(([y, count, size], row) => {
      for (let i = 0; i < count; i += 1) {
        const x = -4 + (8 * (i + 0.5 * (row % 2) + 0.18 * pick())) / count;
        const road = Math.abs(x + 1.55 - (y - 0.4) * 0.42) < 0.34;
        if (road || !free(x, y) || (x > 2.15 && y > 0.9) || (x < -2.1 && y > 1.6)) { pick(); pick(); continue; }
        // The houses nearest the market are there first; the town fills up under the counts.
        const far = Math.abs(x - 0.1) / 4 + Math.abs(y - 1.3) / 2.4;
        homes.push({ x, y: y + 0.07 * pick(), size, wide: 0.42 + 0.14 * pick(), tall: 0.3 + 0.12 * pick(), roof: Math.floor(pick() * 4), since: far < 0.62 ? 1100 : 1215 + 165 * clamp((far - 0.62) / 0.5) * (0.8 + 0.25 * pick()) });
      }
    });
    return homes.sort((a, b) => b.y - a.y);
  })();
  const TREES = (() => { const pick = dice(31); return Array.from({ length: 46 }, () => ({ x: -7 + 14 * pick(), up: pick(), size: 0.26 + 0.2 * pick(), tint: pick() })); })();
  /** Where in the town things are. The four that earn money are the lesson's first touch. */
  const SPOTS = { toll: [-1.62, 0.3], court: [-2.75, 1.12], mint: [0.95, 0.95], mill: [2.55, 0.22] };
  const KEEP = [3.25, 1.55];

  /**
   * `frame` {cx, base, s, sx} puts the town on the screen. `year` decides what has been built. `work` {toll, court,
   * mint, mill}: how lively each is just now, 0 to 1.
   */
  function town({ cx, base, s, sx }, year, time, { work = {} } = {}) {
    const { g } = pen;
    const [X, Y] = [(x) => cx + x * s * sx, (y) => base - y * s];
    const [w, h] = [pen.width, pen.height];
    const sky = g.createLinearGradient(0, Y(5.6), 0, Y(2.4));
    sky.addColorStop(0, PAPER);
    sky.addColorStop(1, "#eef5ee");
    g.fillStyle = sky;
    g.fillRect(0, 0, w, h);
    for (const [x, y, size, speed] of [[-3.4, 4.75, 0.5, 0.02], [0.6, 5.15, 0.4, 0.028], [3.6, 4.6, 0.45, 0.016]]) {
      const px = X(((x + time * speed + 7) % 14) - 7);
      around(px, Y(y), size * s, (b) => fill(b, "rgba(255, 255, 255, .85)", (c) => { ball(-0.5, 0, 0.27)(c); ball(-0.08, 0.14, 0.38)(c); ball(0.42, 0.02, 0.3)(c); c.rect(-0.5, -0.27, 0.92, 0.3); }));
    }
    // Hills: the Slate Mountains and the Thuringian Forest behind them.
    const ridge = (y, waves, colour) => {
      g.beginPath();
      g.moveTo(0, h);
      for (let px = 0; px <= w + 12; px += 12) { const x = (px - cx) / (s * Math.max(sx, 0.7)); g.lineTo(px, Y(y + waves.reduce((sum, [a, f, p]) => sum + a * Math.sin(x * f + p), 0))); }
      g.lineTo(w, h);
      g.closePath();
      g.fillStyle = colour;
      g.fill();
    };
    ridge(3.95, [[0.22, 0.7, 1], [0.1, 1.7, 0]], "#b9d3bd");
    ridge(3.4, [[0.24, 0.55, 3.6], [0.09, 1.5, 2]], "#9cc296");
    for (const tree of TREES) {
      const y = 3.12 + 0.42 * tree.up;
      if (Math.abs(tree.x + 0.1) < 0.55) continue;
      around(X(tree.x), Y(y), tree.size * s, (b) => { fill(b, tree.tint > 0.5 ? "#6fa36b" : "#7fb077", poly([-0.42, 0], [0, 1.15], [0.42, 0])); fill(b, "rgba(20, 70, 40, .13)", poly([0, 0], [0, 1.15], [0.42, 0])); });
    }
    ridge(2.92, [[0.14, 0.6, 2.4], [0.05, 1.9, 1]], "#b8d69b");
    // The road over the forest, through the town and to the river.
    const road = [[0.5, 3.62, 0.03], [-0.1, 3.3, 0.05], [0.15, 2.95, 0.07], [-0.35, 2.5, 0.1], [-0.72, 2, 0.13], [-0.95, 1.5, 0.16], [-1.3, 0.9, 0.2], [-1.62, 0.02, 0.24]];
    const side = (sign) => road.map(([x, y, r]) => [X(x) + sign * r * s * Math.max(sx, 0.75), Y(y)]);
    const curve = (points) => { points.forEach(([x, y], i) => { if (!i) g.lineTo(x, y); else { const [a, b] = points[i - 1]; g.quadraticCurveTo(a, (b + y) / 2, (a + x) / 2, (b + y) / 2); g.lineTo(x, y); } }); };
    g.beginPath();
    g.moveTo(...side(-1)[0]);
    curve(side(-1));
    curve(side(1).reverse());
    g.closePath();
    g.fillStyle = "#ecdcb4";
    g.fill();
    if (work.road > 0) { g.save(); g.globalAlpha = Math.min(1, work.road * 2); ink(RED, 4); g.stroke(); g.restore(); }
    // Two mounds: the abbey's and the lord's.
    fill(g, "#a9cb8a", (b) => b.ellipse(X(-3.7), Y(1.55), 1.35 * s * Math.max(sx, 0.62), 0.55 * s, 0, Math.PI, 0));
    fill(g, "#a9cb8a", (b) => b.ellipse(X(KEEP[0]), Y(1.02), 1.15 * s * Math.max(sx, 0.62), 0.62 * s, 0, Math.PI, 0));
    around(X(-3.75), Y(1.98), s, abbey);

    const things = HOMES.filter((home) => home.since < year).map((home) => [home.y, () => house(X(home.x), Y(home.y), home, s * spring(clamp((year - home.since) / 5)), home.x < 0 ? 1 : -1)]);
    things.push([KEEP[1] - 0.45, () => keep(X(KEEP[0]), Y(KEEP[1] - 0.05), s, year)]);
    things.push([SPOTS.court[1], () => court(X(SPOTS.court[0]), Y(SPOTS.court[1]), s, work.court ?? 0)]);
    things.push([SPOTS.mint[1], () => mint(X(SPOTS.mint[0]), Y(SPOTS.mint[1]), s, time, work.mint ?? 0)]);
    things.push([0.24, () => wall(X, Y, s, year)]);
    // Carts come down from the forest and grow as they come nearer.
    for (const off of [0, 0.5]) {
      const way = ((time * 0.035 + off) % 1) * (road.length - 1);
      const [a, b, t] = [road[Math.floor(way)], road[Math.floor(way) + 1], way % 1];
      const y = mixed(a[1], b[1], t);
      things.push([y, () => cart(X(mixed(a[0], b[0], t)), Y(y), s * mixed(0.44, 0.12, clamp(y / 3.6)), time)]);
    }
    for (const [, paint] of things.sort((a, b) => b[0] - a[0])) paint();

    // The river, and what stands at it.
    g.beginPath();
    g.moveTo(0, h);
    for (let px = 0; px <= w + 12; px += 12) g.lineTo(px, Y(0.05 * Math.sin((px - cx) / s * 0.8)));
    g.lineTo(w, h);
    g.closePath();
    g.fillStyle = WATER;
    g.fill();
    ink("rgba(255, 255, 255, .55)", 2.5);
    for (let i = 0; i < 16; i += 1) {
      const x = ((i * 0.93 + time * 0.12) % 15) - 7.5;
      const y = -0.16 - 0.42 * ((i * 0.37) % 1);
      g.beginPath(); g.moveTo(X(x), Y(y)); g.quadraticCurveTo(X(x + 0.15), Y(y + 0.045), X(x + 0.3), Y(y)); g.stroke();
    }
    g.beginPath();
    g.moveTo(0, h);
    for (let px = 0; px <= w + 12; px += 12) g.lineTo(px, Y(-0.68 + 0.06 * Math.sin((px - cx) / s * 0.6 + 2)));
    g.lineTo(w, h);
    g.closePath();
    g.fillStyle = GRASS;
    g.fill();
    bridge(X, Y, s, sx, year);
    toll(X(SPOTS.toll[0]), Y(SPOTS.toll[1] - 0.22), s, time, work.toll ?? 0);
    mill(X(SPOTS.mill[0]), Y(SPOTS.mill[1] - 0.2), s, time, work.mill ?? 0);
  }
  function house(px, py, { wide, tall, roof, size }, s, lean) {
    if (s <= 0.5) return;
    around(px, py, s * size, (g) => {
      fill(g, WALL, box(-wide / 2, 0, wide, tall));
      fill(g, "rgba(110, 80, 40, .16)", box(lean > 0 ? wide * 0.18 : -wide / 2, 0, wide * 0.32, tall));
      fill(g, ROOFS[roof], poly([-wide / 2 - 0.05, tall], [0, tall + wide * 0.62], [wide / 2 + 0.05, tall]));
      fill(g, "rgba(60, 10, 0, .13)", poly([0, tall], [0, tall + wide * 0.62], [lean * (wide / 2 + 0.05), tall]));
      fill(g, "#7a5636", box(-0.05, 0, 0.1, 0.17));
      fill(g, "#8fa3b0", box(-wide * 0.36, tall * 0.5, 0.08, 0.09));
      fill(g, "#8fa3b0", box(wide * 0.36 - 0.08, tall * 0.5, 0.08, 0.09));
    });
  }
  function abbey(g) {
    fill(g, "#f3e6cb", box(-0.2, 0, 0.98, 0.46));
    fill(g, SLATE, poly([-0.24, 0.46], [-0.12, 0.74], [0.7, 0.74], [0.82, 0.46]));
    for (const x of [-0.1, 0.1, 0.3, 0.5]) fill(g, "#7c8fa0", (b) => { b.rect(x, 0.13, 0.08, 0.14); b.moveTo(x + 0.08, 0.27); b.arc(x + 0.04, 0.27, 0.04, 0, Math.PI); });
    for (const x of [-0.62, -0.32]) {
      fill(g, "#efe0c0", box(x, 0, 0.26, 0.92));
      fill(g, "rgba(110, 80, 40, .14)", box(x + 0.16, 0, 0.1, 0.92));
      fill(g, SLATE, poly([x - 0.03, 0.92], [x + 0.13, 1.4], [x + 0.29, 0.92]));
      fill(g, "#7c8fa0", box(x + 0.09, 0.64, 0.08, 0.15));
    }
  }
  /** The lord's seat: a stone house, and from about 1300 the tower they call the Hoher Schwarm. */
  function keep(px, py, s, year) {
    const up = clamp((year - 1288) / 22);
    around(px, py, s, (g) => {
      if (up < 1) {
        fill(g, STONE, box(-0.46, 0, 0.92, 0.62));
        fill(g, "#a9b5bd", box(0.18, 0, 0.28, 0.62));
        fill(g, SLATE, poly([-0.52, 0.62], [-0.36, 0.9], [0.36, 0.9], [0.52, 0.62]));
        for (const x of [-0.3, 0]) fill(g, "#5c6b75", box(x, 0.3, 0.09, 0.15));
        ink("#8b6a45", 0.05);
        g.beginPath();
        for (let x = -0.82; x <= 0.83; x += 0.13) { g.moveTo(x, -0.12); g.lineTo(x, 0.1); }
        g.stroke();
      }
      if (up > 0) {
        const high = 1.5 * up;
        fill(g, "#cdd5da", box(-0.42, 0, 0.84, high));
        fill(g, "#b3bec5", box(0.14, 0, 0.28, high));
        for (let y = 0.3; y < high - 0.15; y += 0.42) for (const x of [-0.24, 0.02]) fill(g, "#5c6b75", box(x, y, 0.08, 0.17));
        for (const x of [-0.5, 0.5]) {
          fill(g, x < 0 ? "#dbe1e5" : "#b9c4ca", box(x - 0.13, 0, 0.26, high * 1.1));
          if (up > 0.9) fill(g, ROOF, poly([x - 0.18, high * 1.1], [x, high * 1.1 + 0.44 * (up - 0.9) * 10], [x + 0.18, high * 1.1]));
        }
        if (up > 0.6) for (let x = -0.36; x < 0.36; x += 0.17) fill(g, "#cdd5da", box(x, high, 0.09, 0.1));
      }
    });
  }
  /** Where the flag of the town's lord stands, in the town's own measure. */
  const poleOf = (year) => { const up = clamp((year - 1288) / 22); return [KEEP[0], KEEP[1] - 0.05 + mixed(0.86, 1.5, up)]; };
  function wall(X, Y, s, year) {
    const done = clamp((year - 1255) / 95);
    if (done <= 0) return;
    const { g } = pen;
    const [from, to, high] = [-3.55, 1.95, 0.3 * s];
    const end = mixed(from, to, done);
    g.fillStyle = "#c6ced3";
    for (const [a, b] of [[from, Math.min(end, -1.98)], [-1.26, end]]) if (b > a) {
      g.fillRect(X(a), Y(0.1) - high, X(b) - X(a), high);
      for (let px = X(a); px < X(b) - 4; px += s * 0.16) g.fillRect(px, Y(0.1) - high - s * 0.07, s * 0.09, s * 0.08);
    }
    for (const x of [-3.55, -1.98, -1.26, 0.35, 1.95]) if (x <= end + 0.01) around(X(x), Y(0.06), s, (b) => {
      fill(b, "#d5dce0", box(-0.13, 0, 0.26, 0.56));
      fill(b, "rgba(60, 80, 95, .16)", box(0.03, 0, 0.1, 0.56));
      fill(b, ROOF, poly([-0.17, 0.56], [0, 0.86], [0.17, 0.56]));
    });
  }
  function bridge(X, Y, s, sx, year) {
    const { g } = pen;
    const stone = year > 1350;
    const [x, wide] = [X(SPOTS.toll[0]), s * Math.max(sx, 0.75)];
    const foot = [x - 0.52 * wide, Y(-0.78)];
    pen.shape([[x - 0.24 * wide, Y(0.03)], [x + 0.24 * wide, Y(0.03)], [x + 0.2 * wide, foot[1]], [foot[0] - 0.24 * wide, foot[1]]], stone ? "#c9d1d6" : "#b98c5e");
    ink(stone ? "#93a1aa" : "#7a5636", 3);
    for (const [a, b] of [[-0.24, -0.76], [0.24, 0.2]]) { g.beginPath(); g.moveTo(x + a * wide, Y(0.03)); g.lineTo(x + b * wide, foot[1]); g.stroke(); }
    if (!stone) for (let i = 1; i < 8; i += 1) { const t = i / 8; pen.line([[x + mixed(-0.24, -0.76, t) * wide, mixed(Y(0.03), foot[1], t)], [x + mixed(0.24, 0.2, t) * wide, mixed(Y(0.03), foot[1], t)]], "rgba(90, 60, 35, .35)", 1.5); }
    // The road goes on, out of the picture.
    pen.shape([[foot[0] - 0.24 * wide, foot[1]], [x + 0.2 * wide, foot[1]], [x - 0.1 * wide, pen.height], [foot[0] - 1.5 * wide, pen.height]], "#ecdcb4");
  }
  function toll(px, py, s, time, live) {
    around(px, py, s, (g) => {
      fill(g, WALL, box(0.3, 0, 0.26, 0.34));
      fill(g, ROOF, poly([0.26, 0.34], [0.43, 0.56], [0.6, 0.34]));
      fill(g, "#7a5636", box(0.39, 0, 0.09, 0.2));
      ink("#6d533c", 0.055);
      g.beginPath(); g.moveTo(-0.28, 0); g.lineTo(-0.28, 0.25); g.stroke();
      const lift = live > 0 ? Math.sin(Math.min(1, live) * Math.PI) * 1.1 : 0;
      g.save();
      g.translate(-0.28, 0.2);
      g.rotate(lift);
      ink("#6d533c", 0.085); g.beginPath(); g.moveTo(-0.08, 0); g.lineTo(0.56, 0); g.stroke();
      ink("#d9ae74", 0.05); g.beginPath(); g.moveTo(-0.08, 0); g.lineTo(0.56, 0); g.stroke();
      g.restore();
    });
    // A cart comes over the bridge while somebody watches.
    const way = live > 0 ? 1 - live : (time * 0.05) % 1;
    cart(px + mixed(-0.42, 0.02, way) * s, py + mixed(0.86, 0.1, way) * s, s * mixed(0.62, 0.42, way), time);
  }
  function cart(px, py, size, time) {
    around(px, py, size, (g) => {
      fill(g, "#a9793f", box(-0.36, 0.14, 0.6, 0.2));
      fill(g, "#e9d9b0", (b) => b.ellipse(-0.06, 0.34, 0.27, 0.2, 0, 0, Math.PI));
      ink("#5a3d22", 0.045);
      for (const x0 of [-0.24, 0.12]) { g.beginPath(); g.arc(x0, 0.12, 0.11, 0, TURN); g.stroke(); }
      fill(g, "#8a5a35", (b) => b.ellipse(0.52, 0.3, 0.2, 0.11, 0, 0, TURN));
      fill(g, "#8a5a35", poly([0.62, 0.34], [0.74, 0.54], [0.84, 0.48], [0.7, 0.28]));
      ink("#6e4526", 0.05);
      for (const x0 of [0.4, 0.62]) { g.beginPath(); g.moveTo(x0, 0.24); g.lineTo(x0 + 0.04 * Math.sin(time * 9 + x0 * 9), 0.02); g.stroke(); }
    });
  }
  function mill(px, py, s, time, live) {
    around(px, py, s, (g) => {
      fill(g, WALL, box(-0.36, 0, 0.72, 0.46));
      ink("#a47148", 0.035);
      g.beginPath(); g.moveTo(-0.36, 0.24); g.lineTo(0.36, 0.24); g.moveTo(-0.12, 0); g.lineTo(-0.12, 0.46); g.moveTo(0.12, 0); g.lineTo(0.12, 0.46); g.stroke();
      fill(g, ROOFS[2], poly([-0.43, 0.46], [0, 0.86], [0.43, 0.46]));
      g.translate(-0.48, 0.04);
      g.rotate(-time * 1.1 - live * 9);
      ink("#7a5233", 0.05);
      g.beginPath(); g.arc(0, 0, 0.27, 0, TURN); g.stroke();
      for (let i = 0; i < 8; i += 1) { g.rotate(TURN / 8); g.beginPath(); g.moveTo(0, 0); g.lineTo(0.34, 0); g.stroke(); }
    });
  }
  function mint(px, py, s, time, live) {
    around(px, py, s, (g) => {
      fill(g, "#efe0c0", box(-0.38, 0, 0.76, 0.5));
      fill(g, "rgba(110, 80, 40, .14)", box(0.16, 0, 0.22, 0.5));
      fill(g, ROOFS[1], poly([-0.44, 0.5], [-0.3, 0.8], [0.3, 0.8], [0.44, 0.5]));
      fill(g, "#4a3524", (b) => { b.rect(-0.16, 0, 0.32, 0.24); b.moveTo(0.16, 0.24); b.arc(0, 0.24, 0.16, 0, Math.PI); });
      fill(g, `rgba(255, 170, 60, ${0.5 + 0.35 * Math.sin(time * 7)})`, ball(0, 0.1, 0.075));
      // A hammer strikes the coins.
      g.translate(0.13, 0.12);
      g.rotate(live > 0 ? 0.9 * Math.abs(Math.sin(live * 9)) : 0.25);
      ink("#7a5636", 0.04); g.beginPath(); g.moveTo(0, 0); g.lineTo(-0.02, 0.22); g.stroke();
      fill(g, "#66757f", box(-0.12, 0.2, 0.2, 0.09));
    });
    coin(px + s * 0.38, py - s * 0.62, s * 0.13, { colour: "#f0c64c" });
  }
  function court(px, py, s, live) {
    around(px, py, s, (g) => {
      // Courts sat in the open; a lime tree stands for it here.
      ink("#7a5636", 0.11);
      g.beginPath(); g.moveTo(0, 0); g.lineTo(0, 0.5); g.stroke();
      const sway = 0.03 * Math.sin(live * 14);
      fill(g, "#6aa457", (b) => { ball(-0.26 + sway, 0.62, 0.26)(b); ball(0.26 + sway, 0.62, 0.26)(b); ball(sway, 0.86, 0.31)(b); ball(sway, 0.6, 0.27)(b); });
      fill(g, "rgba(20, 70, 30, .14)", (b) => { ball(0.27 + sway, 0.6, 0.25)(b); ball(0.12 + sway, 0.82, 0.24)(b); });
      fill(g, "#a47148", box(-0.44, 0.1, 0.88, 0.06));
      for (const x of [-0.36, 0.32]) fill(g, "#7a5636", box(x, -0.04, 0.05, 0.14));
      for (const [x, colour] of [[-0.24, "#8c3b2e"], [0.24, "#41657f"]]) { fill(g, colour, poly([x - 0.1, 0.12], [x - 0.05, 0.36], [x + 0.05, 0.36], [x + 0.1, 0.12])); fill(g, SKIN, ball(x, 0.42, 0.065)); }
    });
  }

  // --- how much, how long ---------------------------------------------------------------------------------------------
  /** The years 1000 to 1400 as a band; each lord's years in their colour. `year` is how far it has come. */
  function band(x, y, w, h, year, pieces, { clear = 1, known = true, crowns = [] } = {}) {
    if (clear <= 0) return;
    const { g } = pen;
    const at = (value) => x + ((value - 1000) / 400) * w;
    g.save();
    g.globalAlpha *= clear;
    g.beginPath(); g.roundRect(x, y - h / 2, w, h, h / 2); g.fillStyle = "rgba(255, 255, 255, .85)"; g.fill();
    g.save();
    g.beginPath(); g.roundRect(x, y - h / 2, w, h, h / 2); g.clip();
    for (const [from, to, who] of pieces) {
      if (from >= year || (who === "unknown" && !known)) continue;
      g.fillStyle = LORDS[who].colour;
      g.fillRect(at(from), y - h / 2, at(Math.min(to, year)) - at(from) + 0.5, h);
      if (who === "wettin") { g.fillStyle = "#e0ab22"; for (const v of [0.25, 0.65]) g.fillRect(at(from), y - h / 2 + v * h, at(Math.min(to, year)) - at(from), h * 0.14); }
    }
    g.restore();
    g.beginPath(); g.roundRect(x, y - h / 2, w, h, h / 2);
    ink("rgba(29, 43, 58, .55)", 1.5);
    g.stroke();
    for (const from of crowns) if (from <= year) crown(at(from), y - h * 0.5 - 2, 84);
    pen.disc(at(year), y, h * 0.72);
    g.fillStyle = "#fff";
    g.fill();
    ink(INK, 3);
    g.stroke();
    pen.words(at(year), y + h * 0.5 + 21, String(Math.round(year)), { size: 24, weight: 700, halo: "rgba(240, 246, 248, .9)" });
    g.restore();
  }
  /** A bucket of silver, `full` 0 to 1; px, py is its foot. */
  function bucket(px, py, h, full) {
    const { g } = pen;
    const [top, foot] = [h * 0.42, h * 0.32];
    const rim = py - h * 0.86;
    fill(g, "rgba(40, 60, 30, .18)", (b) => b.ellipse(px, py, foot * 1.3, h * 0.05, 0, 0, TURN));
    pen.shape([[px - top, rim], [px + top, rim], [px + foot, py], [px - foot, py]], WOOD);
    ink("#7a5233", h * 0.035);
    for (const u of [-0.5, 0, 0.5]) { g.beginPath(); g.moveTo(px + top * u, rim); g.lineTo(px + foot * u, py); g.stroke(); }
    ink("#66757f", h * 0.05);
    for (const v of [0.18, 0.8]) { const r = mixed(top, foot, v); g.beginPath(); g.moveTo(px - r, mixed(rim, py, v)); g.lineTo(px + r, mixed(rim, py, v)); g.stroke(); }
    fill(g, "#7a5233", (b) => b.ellipse(px, rim, top, h * 0.09, 0, 0, TURN));
    if (full > 0) { g.save(); g.globalAlpha *= clamp(full * 3); fill(g, SILVER, (b) => b.ellipse(px, rim + h * 0.05 * (1 - full), top * 0.92, h * 0.075, 0, 0, TURN)); fill(g, "#fff", (b) => b.ellipse(px - top * 0.3, rim - h * 0.01, top * 0.3, h * 0.022, 0, 0, TURN)); g.restore(); }
  }
  /** Scales: `tip` -1 to 1, 0 is even. Returns where the two pans are. */
  function scales(px, py, w, h, tip) {
    const dy = tip * h * 0.16;
    const top = py - h;
    pen.line([[px, py], [px, top]], "#6d533c", 9);
    pen.line([[px - w * 0.12, py], [px + w * 0.12, py]], "#6d533c", 12);
    pen.line([[px - w / 2, top - dy], [px + w / 2, top + dy]], "#8c5e3a", 9);
    return [[-1, -dy], [1, dy]].map(([side, off]) => {
      const [x, y] = [px + (side * w) / 2, top + off + h * 0.72];
      for (const u of [-0.24, 0.24]) pen.line([[x, top + off], [x + u * w, y]], FAINT, 2);
      pen.line([[x - w * 0.26, y], [x + w * 0.26, y]], "#8c5e3a", 9);
      return [x, y - 4];
    });
  }
  return { figure, handOf, crown, deed, flag, coin, chest, thread, map, spot, mini, town, SPOTS, poleOf, band, bucket, scales };
}
