// The picture of "Warum wechselte Saalfeld so oft den Besitzer?": big figures stand in front, behind them lies the map or,
// close up, the town. Three things are kept apart throughout: the flag on the town says who really has it, a parchment in
// a hand who was promised it, the thread who may redeem it. A view says how a step begins; a cue, named in lesson.json,
// changes the picture while the voice speaks.
import { INK, RED, clamp, createClock, createEvents, createPen, dice, mixed, smooth, spring } from "/player/stage.js";
import { GRASS, LORDS, PEOPLE, createArt } from "./draw.js";
import { KINGS, OWNERS, PLEDGED as FROM, SOLD as TO } from "./history.js";
import { place } from "./land.js";

const PLACES = { cologne: place(6.96, 50.94), aachen: place(6.08, 50.78), herford: place(8.67, 52.11), vreden: place(6.83, 52.04), magdeburg: place(11.63, 52.13), schwarzburg: place(11.19, 50.64),
  rothenburg: place(10.18, 49.38), wuerzburg: place(9.93, 49.79) };
export function createScene(canvas) {
  const pen = createPen(canvas);
  const art = createArt(pen);
  const { on, emit } = createEvents();
  const { after, to, pass, clear } = createClock();
  let [time, mode, touched, hold] = [0, null, false, null];
  const learner = { bet: null, guess: null }; // Only for this visit; the live agent hears of it.
  const room = { left: 0, top: 0, right: 0, bottom: 0 };
  const eye = { x: -1.4, y: 0.4, zoom: Math.log(150), town: 1 };
  const fresh = () => ({
    view: null, frame: "reich", town: 1, year: 1200, cast: new Map(), deeds: [], gone: [],
    flag: { who: "king", sure: 1, show: 1, grown: 1 }, flying: null, work: { road: 0, toll: 0, court: 0, mint: 0, mill: 0 },
    earn: null, coins: [], chest: { show: 0, full: 0, words: "", seat: 0.5 }, thread: { show: 0, from: null, dashed: 0 },
    band: { show: 0, year: 1000, known: true }, places: {}, names: 0, note: { text: "", show: 0 },
    crowning: null, bet: null, time: null, cards: null, fields: null, silver: null, oath: null, roads: 0,
  });
  let w = fresh();

  // --- where things are on the screen -----------------------------------------------------------------------------------
  const free = () => ({ x: room.left, y: room.top, w: pen.width - room.left - room.right, h: pen.height - room.top - room.bottom });
  const tall = () => { const f = free(); return f.h > f.w; };
  /** How high a figure is, and the line their feet stand on. */
  const stand = () => { const f = free(); const h = clamp(Math.min(f.h * 0.27, f.w * 0.235), 70, 205); return { h, y: f.y + f.h - (pen.small ? 62 : 70) }; };
  const seatX = (seat) => { const f = free(); const edge = Math.min(stand().h * 0.44, f.w * 0.13); return f.x + edge + seat * (f.w - 2 * edge); };
  const townFrame = () => {
    const [f, s] = [free(), stand()];
    const sx = clamp(f.w / (f.h * 1.35), 0.5, 1);
    const base = s.y - s.h * 0.66;
    return { cx: f.x + f.w / 2, base, s: Math.min(f.w / (9.5 * sx), (base - f.y - 74) / 4.3), sx };
  };
  /** A frame of the map: its middle, width and height in degrees of latitude. */
  const frames = { reich: [-1.38, 0.62, 4.5, 2.3], east: [-0.95, 0.72, 3.1, 1.95], bet: [0.08, 0.5, 2.9, 1.6], roads: [-0.15, -0.05, 3.4, 2.4], franconia: [-0.75, -1.02, 2.2, 0.95], all: [-0.7, 0.35, 7.4, 5.6] };
  function goal() {
    const f = free();
    const [x, y, wide, high] = frames[w.frame];
    const top = f.y + 116;
    const bottom = w.frame === "all" || w.frame === "roads" ? f.y + f.h - 20 : stand().y - stand().h * 1.42;
    return { x, y, zoom: Math.log(Math.max(40, Math.min((f.w - 40) / wide, (bottom - top) / high))), px: f.x + f.w / 2, py: (top + bottom) / 2 };
  }
  const middle = { px: 0, py: 0 };
  function look(dt, jump) {
    const g = goal();
    const k = jump ? 1 : 1 - Math.exp(-dt * 2.6);
    for (const key of ["x", "y", "zoom"]) eye[key] += (g[key] - eye[key]) * k;
    for (const key of ["px", "py"]) middle[key] += (g[key] - middle[key]) * (jump ? 1 : 1 - Math.exp(-dt * 5));
  }
  const near = () => smooth(clamp(w.town)); // 0 the map, 1 the town close up.
  const scale = () => Math.exp(eye.zoom + 0.9 * near());
  /** On the way to the town the map runs towards Saalfeld. */
  const at = (x, y) => { const [k, n] = [scale(), near()]; const [ex, ey] = [eye.x * (1 - n), eye.y * (1 - n)]; return [middle.px + (x - ex) * k, middle.py - (y - ey) * k]; };
  const miniSize = () => clamp(Math.min(free().w, free().h) * 0.105, 46, 84);
  const mapPole = () => { const [px, py] = at(0, 0); const size = miniSize(); return [px + size * 0.36, py - size * (w.band.year > 1300 ? 0.68 : 0.6), size * 0.95]; };
  const townPole = () => { const t = townFrame(); const [x, y] = art.poleOf(w.year); return [t.cx + x * t.s * t.sx, t.base - y * t.s, t.s * 0.95]; };
  /** The foot of the flagpole and its height, wherever the town is just now. */
  const pole = () => { const [a, b] = [mapPole(), townPole()]; return a.map((value, i) => mixed(value, b[i], near())); };

  // --- the figures ------------------------------------------------------------------------------------------------------
  /** Brings a figure to a seat, 0 to 1 across the screen; whoever is new walks in from the nearer side. */
  function seat(id, x, { jump = false, who = id, late = 0, ...more } = {}) {
    let actor = w.cast.get(id);
    if (!actor) {
      actor = { id, who, x: jump ? x : x < 0.5 ? -0.35 : 1.35, look: 0, raise: 0, raiseLeft: 0, crowned: 1, pale: 0, clear: 1, back: 0, name: 1, small: 1, hop: 0 };
      w.cast.set(id, actor);
    }
    Object.assign(actor, more);
    const far = Math.abs(actor.x - x);
    if (jump || far < 0.004) Object.assign(actor, { x });
    else after(late, () => to(actor, { x }, clamp(0.5 + far * 0.9, 0.5, 1.4)));
    return actor;
  }
  function leave(id, side = null) {
    const actor = w.cast.get(id);
    if (!actor || actor.leaving) return;
    actor.leaving = true;
    to(actor, { x: side ?? (actor.x < 0.5 ? -0.4 : 1.4), name: 0 }, 1);
    after(1.05, () => { if (w.cast.get(id) === actor) w.cast.delete(id); });
  }
  /** Exactly these figures are there; everybody else leaves. */
  function people(rows, jump) {
    for (const id of [...w.cast.keys()]) if (!(id in rows)) { if (jump) w.cast.delete(id); else leave(id); }
    for (const [id, row] of Object.entries(rows)) { const actor = w.cast.get(id); if (actor?.leaving) w.cast.delete(id); const { x, ...more } = Array.isArray(row) ? { x: row[0], ...row[1] } : { x: row }; seat(id, x, { jump, ...more }); }
  }
  const body = (actor) => { const s = stand(); return { px: seatX(actor.x), py: s.y, h: s.h * actor.small, ...pick(actor, ["look", "raise", "raiseLeft", "crowned", "pale", "clear", "back"]) }; };
  const pick = (from, keys) => Object.fromEntries(keys.map((key) => [key, from[key]]));
  const handAt = (id, side = 1) => { const actor = w.cast.get(id); return actor ? art.handOf(body(actor), side) : [middle.px, middle.py]; };
  const lift = (id, side = "raise", seconds = 0.4, stay = 1) => { const actor = w.cast.get(id); if (!actor) return; to(actor, { [side]: 1 }, seconds); if (stay < 60) after(seconds + stay, () => to(actor, { [side]: 0 }, 0.5)); };

  // --- flag, deeds, crown -------------------------------------------------------------------------------------------------
  /** A lord's flag flies over to the town and is planted there. */
  function plant(who, from, seconds = 1.1) {
    const start = from ? handAt(from, 1) : [pole()[0], -40];
    w.flying = { who, start, k: 0 };
    to(w.flying, { k: 1 }, seconds);
    after(seconds, () => { w.flying = null; Object.assign(w.flag, { who, sure: who === "unknown" ? 0 : 1, show: 1, grown: 0.4 }); to(w.flag, { grown: 1 }, 0.5, spring); emit("planted"); });
  }
  const deedSize = () => stand().h * (pen.small ? 0.5 : 0.6);
  /** Where a deed rests: in the hand of whoever has it; a second one lies beside the first. */
  function deedPlace(deed) {
    if (deed.big) { const [x, y, size] = bigPlace(deed); return { x, y, size, turn: 0 }; }
    const holder = w.cast.get(deed.by);
    if (!holder) return { x: middle.px, y: middle.py, size: deedSize(), turn: 0 };
    const [x, y] = handAt(deed.by, deed.side);
    const size = deedSize();
    const rows = w.deeds.filter((row) => row.by === deed.by && row.side === deed.side && !row.big);
    const index = rows.indexOf(deed);
    return { x: x + deed.side * size * (0.32 + 0.08 * index), y: y - size * (0.16 + 0.66 * index), size, turn: deed.side * (0.07 - 0.12 * index) };
  }
  function bigPlace(deed) {
    const f = free();
    const upright = tall();
    const size = Math.min(upright ? f.w * 0.44 : f.w * 0.27, f.h * 0.34, 300);
    const x = f.x + f.w * (deed.big === "left" ? (upright ? 0.265 : 0.3) : (upright ? 0.735 : 0.7));
    return [x, f.y + (w.view === "bet" ? 122 : 172) + size * 0.36, size];
  }
  const settle = (deed, seconds = 0.7) => { deed.from = deed.now ?? deedPlace(deed); deed.k = 0; to(deed, { k: 1 }, seconds); };
  function newDeed(id, by, words, { side = 1, from = "", pop = true } = {}) {
    const deed = { id, by, side, words, title: from, k: 1, show: pop ? 0 : 1, hollow: 0, lit: 0, big: null };
    w.deeds.push(deed);
    if (pop) to(deed, { show: 1 }, 0.45, spring);
    return deed;
  }
  const deedOf = (id) => w.deeds.find((deed) => deed.id === id);
  function moveDeed(deed, by, side = 1, seconds = 0.8) { Object.assign(deed, { by, side }); settle(deed, seconds); }
  /** The archbishop sets the crown on a head. */
  function crownBy(priest, king) {
    const actor = w.cast.get(king);
    if (!actor) return;
    lift(priest, w.cast.get(priest)?.x < actor.x ? "raise" : "raiseLeft", 0.4, 1.1);
    actor.crowned = 0.001;
    after(0.3, () => to(actor, { crowned: 1 }, 0.9));
    after(1.15, () => { emit("crowned"); to(actor, { raiseLeft: 0.7, raise: 0.7 }, 0.25); after(0.7, () => to(actor, { raise: 0, raiseLeft: 0 }, 0.4)); });
  }
  function note(text, seconds = 3) {
    w.note.text = text;
    to(w.note, { show: 1 }, 0.3);
    const mine = (w.note.turn = (w.note.turn ?? 0) + 1);
    if (seconds) after(seconds, () => { if (w.note.turn === mine) to(w.note, { show: 0 }, 0.4); });
  }
  const year = (value, seconds = 1) => to(w.band, { year: value }, seconds);
  const spots = (rows) => { for (const key of Object.keys(w.places)) if (!rows.includes(key)) to(w.places[key], { show: 0 }, 0.4); for (const key of rows) { w.places[key] ??= { show: 0 }; to(w.places[key], { show: 1 }, 0.6); } };
  const take = (what) => { mode = what; touched = false; };

  // --- the views ----------------------------------------------------------------------------------------------------------
  /** Each view says how the world stands when it begins; `jump` is set when the learner came from elsewhere. */
  const base = (jump, { town, frame = "reich", band = 1, at: when, flag, sure = 1, show = 1, built }) => {
    if (jump) w = fresh();
    Object.assign(w, { earn: null, crowning: null, bet: null, time: null, cards: null, silver: null, oath: null });
    w.frame = frame;
    to(w, { town }, jump ? 0 : 1.5);
    if (built) { if (jump || w.town < 0.02) w.year = built; else to(w, { year: built }, 1.5); }
    to(w.band, { show: band, ...(when ? { year: when } : {}) }, jump ? 0 : 0.8);
    if (flag) Object.assign(w.flag, { who: flag, sure, grown: 1 });
    to(w.flag, { show }, jump ? 0 : 0.4);
    to(w, { roads: 0 }, 0.5);
    to(w.chest, { show: 0 }, 0.4);
    to(w.note, { show: 0 }, 0.3);
    Object.assign(w.band, { known: true, blank: false, preview: false });
    if (w.fields) { to(w.fields, { show: 0 }, 0.4); }
  };
  const views = {
    town(jump) {
      base(jump, { town: 1, band: 0, flag: "king", built: 1200 });
      people({}, jump);
      w.deeds = [];
      w.thread.show = 0;
    },
    chain(jump) {
      base(jump, { town: 0, band: 0, flag: "king", at: 1000 });
      people({}, jump);
      spots([]);
      w.deeds = [];
      w.thread.show = 0;
    },
    crown(jump) {
      base(jump, { town: 0, at: 1198, flag: "king", show: 0 });
      w.band.known = false;
      people({}, jump);
      w.deeds = [];
      spots(["cologne", "aachen"]);
      Object.assign(w.places, { herford: { show: 1, who: "cologne" }, vreden: { show: 1, who: "cologne" } });
    },
    twice(jump) { // Otto has just given the first deed.
      if (jump) { views.crown(true); people({ otto: 0.13, arch: 0.45, philipp: [0.87, { crowned: 0 }] }, true); newDeed("otto", "arch", "für immer", { pop: false, from: "Otto, 1198" }); }
      w.band.known = false;
    },
    empty(jump) {
      base(jump, { town: 1, at: 1205, flag: "unknown", sure: 0, built: 1205 });
      people({ arch: 0.46 }, jump);
      if (jump || w.deeds.length < 2) { w.deeds = []; newDeed("otto", "arch", "für immer", { pop: false, from: "Otto, 1198" }); newDeed("philipp", "arch", "für immer", { pop: false, from: "Philipp, 1205" }); }
      spots([]);
    },
    pledge(jump) {
      base(jump, { town: 0, frame: "east", at: 1208, flag: "king", show: 0 });
      w.deeds = [];
      people({ otto: 0.13, philipp: [0.87, { crowned: 1 }] }, jump);
      if (!jump) to(w.band, { year: 1208 }, 0.8);
      spots([]);
    },
    bet(jump) {
      base(jump, { town: 0, frame: "bet", at: 1208, flag: "counts" });
      people({ arch: 0.13, otto: 0.5, heinz: 0.8, guenther: 0.95 }, jump);
      w.deeds = [];
      spots([]);
      Object.assign(w.thread, { from: "otto", dashed: 0 });
      to(w.thread, { show: 1 }, 0.4);
    },
    time(jump) {
      base(jump, { town: 1, at: 1208, flag: "counts", built: 1208 });
      w.deeds = [];
      people({ king: [0.13, { who: "otto", reign: 0 }], heinz: 0.83, guenther: 0.96 }, jump);
      w.cast.delete("otto");
      Object.assign(w.thread, { from: "king", dashed: 0 });
      to(w.thread, { show: 1 }, 0.5);
      Object.assign(w.chest, { full: 0, words: "1000 Mark", seat: 0.5 });
      after(jump ? 0 : 0.8, () => to(w.chest, { show: 1 }, 0.5));
      spots([]);
    },
    stays(jump) {
      if (jump) { base(true, { town: 1, at: TO, flag: "counts", built: TO }); w.thread.from = "king"; w.thread.show = 1; Object.assign(w.chest, { full: 0, words: "1000 Mark", seat: 0.5, show: 1 }); people({ king: [0.13, { reign: KINGS.length - 1 }], heinz: 0.83 }, true); }
      w.time = null;
    },
    rothenburg(jump) {
      base(jump, { town: 0, frame: "franconia", band: 0, show: 0 });
      people({}, jump);
      w.deeds = [];
      to(w.thread, { show: 0 }, 0.3);
      spots(["rothenburg"]);
      w.places.rothenburg.who = "king";
    },
    free(jump) {
      if (jump) { views.rothenburg(true); people({ karl: 0.12, bishop: 0.88, anna: 0.4, bert: 0.5, carl: 0.6 }, true); w.places.rothenburg.who = "cologne"; spots(["rothenburg", "wuerzburg"]); newDeed("karl", "bishop", "bis ich zahle", { pop: false, side: -1 }); Object.assign(w.thread, { from: "karl", show: 1 }); }
      if (w.cards) to(w.cards, { show: 0 }, 0.4);
    },
    tower(jump) {
      base(jump, { town: 1, band: 0, flag: "wettin", built: 1395 });
      people({}, jump);
      w.deeds = [];
      to(w.thread, { show: 0 }, 0.3);
      spots([]);
    },
    silver(jump) { base(jump, { town: 1, band: 0, flag: "counts", built: 1300 }); people({}, true); w.deeds = []; w.silver = { t: 0 }; },
    oath(jump) { base(jump, { town: 1, band: 0, flag: "wettin", built: 1389 }); people({ wettin: 0.88, anna: 0.14, bert: [0.3, { name: 0 }], carl: 0.46, heinrichB: [0.6, { who: "ezzo", name: 0 }] }, true); },
    roads(jump) { base(jump, { town: 0, frame: "roads", band: 0, flag: "king" }); people({}, true); },
  };
  const veil = { show: 0 }; // Between two pictures that do not flow into each other the sheet goes blank for a moment.
  function view(name, jump) {
    mode = null;
    hold = null;
    if (jump) clear();
    views[name](jump);
    w.view = name;
    if (!jump) return;
    look(0, true);
    veil.show = 1;
    to(veil, { show: 0 }, 0.4);
  }

  // --- the cues -----------------------------------------------------------------------------------------------------------
  const cues = {
    road() { w.work.road = 1; to(w.work, { road: 0 }, 2.6, (t) => t * t); },
    tap() {
      w.earn = { done: {}, show: 0 };
      to(w.earn, { show: 1 }, 0.4);
      Object.assign(w.chest, { full: 0, words: "", seat: 0.5 });
      to(w.chest, { show: 1 }, 0.4);
      take("tap");
    },
    map() { // The four hundred years fly past once, with five new flags; how long each lord stays is not given away.
      to(w.band, { show: 1 }, 0.6);
      to(w.chest, { show: 0 }, 0.3);
      Object.assign(w.band, { blank: true, preview: true });
      after(0.6, () => year(1400, 4));
      for (const [i, who] of ["ezzo", "cologne", "king", "counts", "wettin"].entries()) after(1.3 + i * 0.75, () => {
        if (!w.band.preview) return;
        Object.assign(w.flag, { who, grown: 0.4 });
        to(w.flag, { grown: 1 }, 0.45, spring);
        emit("planted");
      });
    },
    king() {
      w.band.preview = false;
      Object.assign(w.flag, { who: "king", grown: 1 });
      year(1005, 1.3);
      after(1.3, () => { w.band.blank = false; });
      seat("heinrich", 0.1);
      after(0.7, () => lift("heinrich", "raise", 0.4, 1.4));
    },
    ezzo() { year(1012, 1.2); seat("ezzo", 0.3); after(1.6, () => { lift("ezzo", "raise", 0.4, 1); plant("ezzo", "ezzo"); }); },
    richeza() { year(1056, 1.4); if (pen.small) leave("heinrich", -0.4); seat("richeza", 0.5); seat("arch", 0.71, { late: 0.5 }); spots(["cologne"]); after(2.3, () => { lift("richeza", "raise", 0.4, 1); plant("cologne", "arch"); }); },
    barbarossa() { year(1188, 1.6); if (pen.small) leave("ezzo", -0.4); seat("barbarossa", 0.92); },
    abbeys() {
      Object.assign(w.places, { herford: { show: 0, who: "king" }, vreden: { show: 0, who: "king" } });
      spots(["cologne", "herford", "vreden"]);
      after(0.9, () => { w.places.herford.who = "cologne"; w.places.vreden.who = "cologne"; emit("planted"); });
      after(1.9, () => plant("king", "barbarossa"));
    },
    uses() {
      const rows = [["ezzo", "Freunde gewinnen"], ["richeza", "verschenken"], ["barbarossa", "tauschen"]];
      if (pen.small) { leave("arch", 1.4); seat("ezzo", 0.16); seat("richeza", 0.5); seat("barbarossa", 0.84); }
      for (const [i, [id, tag]] of rows.entries()) after(0.9 + i * 1.4, () => { const actor = seat(id, w.cast.get(id)?.x ?? 0.16 + 0.34 * i); actor.tag = tag; lift(id, "raise", 0.3, 0.7); emit("chosen"); });
    },

    two() { year(1198, 0.4); seat("philipp", 0.87, { crowned: 0 }); seat("otto", 0.13, { crowned: 0, late: 1.6 }); },
    crown() { seat("arch", 0.36); after(0.9, () => crownBy("arch", "otto")); after(2.9, () => seat("arch", 0.45)); },
    deed() { newDeed("otto", "otto", "für immer", { from: "Otto, 1198" }); emit("sealed"); },
    give() {
      seat("otto", 0.13); seat("philipp", 0.87); seat("arch", 0.45);
      if (!deedOf("otto")) newDeed("otto", "otto", "für immer", { from: "Otto, 1198" });
      take("give");
    },
    back() { for (const key of ["herford", "vreden"]) w.places[key] = { show: 1, who: "king", called: 1 }; for (const key of ["herford", "vreden"]) to(w.places[key], { called: 0 }, 1.6); emit("planted"); },
    side() { year(1205, 1.4); seat("arch", 0.6); const arch = w.cast.get("arch"); after(0.8, () => to(arch, { look: 1 }, 0.3)); after(0.6, () => { const otto = w.cast.get("otto"); if (otto) { to(otto, { look: 1 }, 0.2); lift("otto", "raise", 0.3, 0.8); } }); },
    crown2() { crownBy("arch", "philipp"); },
    again() { newDeed("philipp", "philipp", "für immer", { side: -1, from: "Philipp, 1205" }); emit("sealed"); after(1.5, () => { moveDeed(deedOf("philipp"), "arch", 1); after(0.8, () => emit("sealed")); }); },
    look() {
      seat("arch", 0.6);
      if (!deedOf("philipp")) newDeed("philipp", "arch", "für immer", { pop: false, from: "Philipp, 1205" });
      else if (deedOf("philipp").by !== "arch") moveDeed(deedOf("philipp"), "arch", 1);
      take("look");
    },
    empty() { w.flag.called = 1; to(w.flag, { called: 0 }, 2); to(w.cast.get("arch"), { look: 1 }, 0.4); },
    paper() { lift("arch", "raise", 0.5, 99); to(w.cast.get("arch"), { name: 0 }, 0.4); for (const deed of w.deeds) to(deed, { hollow: 1 }, 1.6); },
    title() { to(w.band, { show: 0 }, 0.3); }, // The next view brings the band back.

    dead() {
      const philipp = w.cast.get("philipp");
      if (philipp) { to(philipp, { pale: 1 }, 1.2); w.gone.push({ x: philipp.x, y: 0, show: 0 }); const fallen = w.gone.at(-1); after(0.5, () => { fallen.show = 1; to(fallen, { y: 1 }, 0.6, (t) => t * t); emit("king"); }); after(1.6, () => { to(philipp, { clear: 0 }, 0.8); to(fallen, { show: 0 }, 1.6); }); after(3.3, () => { w.cast.delete("philipp"); w.gone = []; }); }
    },
    peace() { w.cast.delete("philipp"); seat("albrecht", 0.5); spots(["magdeburg"]); after(0.8, () => { lift("otto", "raise", 0.4, 0.9); lift("albrecht", "raiseLeft", 0.4, 0.9); }); },
    brothers() { seat("heinz", 0.8); seat("guenther", 0.95, { late: 0.2 }); spots(["magdeburg", "schwarzburg"]); },
    pledge() { to(w.flag, { show: 1 }, 0.4); newDeed("counts", "otto", "bis ich zahle", { from: "Otto, 1208" }); emit("sealed"); },
    thread() { Object.assign(w.thread, { from: "otto", side: -1, dashed: 0 }); lift("otto", "raiseLeft", 0.4, 2.4); to(w.thread, { show: 1 }, 0.8); after(2.6, () => { Object.assign(w.chest, { words: "1000 Mark", full: 0.99, seat: 0.35 }); to(w.chest, { show: 1 }, 0.5); }); },
    hand() {
      seat("otto", 0.13); seat("albrecht", 0.5); seat("heinz", 0.8); seat("guenther", 0.95);
      to(w.flag, { show: 1 }, 0.3); to(w.chest, { show: 0 }, 0.4);
      Object.assign(w.thread, { from: "otto", side: -1, show: Math.max(w.thread.show, 0.01) });
      to(w.thread, { show: 1 }, 0.4);
      if (!deedOf("counts")) newDeed("counts", "otto", "bis ich zahle", { from: "Otto, 1208" });
      take("hand");
    },

    forever() { offer("left", "für immer", "Köln, 1198", "arch"); },
    until() { offer("right", "bis ich zahle", "Grafen, 1208", "heinz"); },
    bet() { if (!deedOf("left")) cues.forever(); if (!deedOf("right")) cues.until(); w.bet = { chosen: null }; take("bet"); },

    switch() {
      for (const id of ["heinz", "guenther"]) { const count = w.cast.get(id); if (count) { to(count, { look: 1 }, 0.3); lift(id, "raise", 0.4, 0.8); } }
      after(2.6, () => { const king = w.cast.get("king"); if (king) to(king, { crowned: 0 }, 0.7); });
    },
    time() { w.time = { year: FROM, goal: FROM }; w.year = FROM; w.band.year = FROM; take("time"); },
    nobody() { w.chest.called = 1; to(w.chest, { called: 0 }, 2.2); },
    held() {
      to(w.band, { show: 0 }, 0.3);
      to(w.chest, { show: 0 }, 0.4);
      const [left, right] = [offer("left", "für immer", "Köln, 1198", null), offer("right", "bis ich zahle", "Grafen, 1208", "heinz")];
      after(0.9, () => to(left, { hollow: 1 }, 1));
      after(1.6, () => to(right, { lit: 1 }, 0.5));
    },
    years() { const right = deedOf("right"); if (right) { right.words = "181 Jahre"; right.title = "bis ich zahle"; emit("sealed"); } },
    sale() {
      for (const id of ["left", "right"]) { const deed = deedOf(id); if (deed) to(deed, { show: 0 }, 0.4); }
      after(0.45, () => { w.deeds = []; to(w.band, { show: 1 }, 0.5); });
      leave("king", -0.4);
      to(w.thread, { show: 0 }, 1.2);
      const count = w.cast.get("heinz");
      Object.assign(w.chest, { words: "", full: 0, seat: 0.64 });
      after(0.5, () => to(w.chest, { show: 1 }, 0.4));
      if (count) after(0.6, () => { to(count, { look: -1 }, 0.3); lift("heinz", "raiseLeft", 0.4, 1); });
    },
    wettin() {
      seat("wettin", 0.38);
      after(0.8, () => { lift("wettin", "raise", 0.3, 1.2); for (let i = 0; i < 8; i += 1) after(i * 0.09, () => pay("wettin", "chest")); });
      after(1.7, () => { plant("wettin", "wettin", 0.8); year(1400, 0.8); leave("heinz", 1.4); });
    },
    many() { after(1.3, openFields); },

    town() { w.places.rothenburg ??= { show: 1, who: "king" }; w.places.rothenburg.called = 1; to(w.places.rothenburg, { called: 0 }, 1.6); },
    karl() {
      seat("karl", 0.12); seat("bishop", 0.88, { late: 0.6 }); spots(["rothenburg", "wuerzburg"]);
      after(1.6, () => { newDeed("karl", "karl", "bis ich zahle", { from: "Karl, 1349" }); emit("sealed"); });
      after(3, () => { moveDeed(deedOf("karl"), "bishop", -1); Object.assign(w.thread, { from: "karl", side: -1, dashed: 0 }); to(w.thread, { show: 1 }, 0.7); });
      after(3.8, () => { w.places.rothenburg.who = "cologne"; emit("planted"); });
    },
    oath() { for (const [i, id] of ["anna", "bert", "carl"].entries()) { seat(id, 0.4 + 0.1 * i, { late: 0.15 * i }); after(1.5 + 0.15 * i, () => lift(id, "raise", 0.35, 1.8)); } },
    options() {
      seat("karl", 0.12); seat("bishop", 0.88); seat("anna", 0.4); seat("bert", 0.5); seat("carl", 0.6);
      w.cards = { show: 0, chosen: null, rows: [["king", "Der König zahlt"], ["town", "Die Stadt zahlt selbst"], ["nobody", "Niemand zahlt"]] };
      to(w.cards, { show: 1 }, 0.4);
      take("options");
    },
    paid() { for (let i = 0; i < 14; i += 1) after(1.4 + i * 0.12, () => pay(["anna", "bert", "carl"][i % 3], "bishop")); },
    free() {
      const deed = deedOf("karl");
      if (deed) { to(deed, { show: 0 }, 0.5); }
      after(0.3, () => { to(w.thread, { show: 0 }, 0.6); w.places.rothenburg.who = "king"; w.places.rothenburg.called = 1; to(w.places.rothenburg, { called: 0 }, 1.8); emit("planted"); });
      for (const id of ["anna", "bert", "carl"]) after(0.5, () => { lift(id, "raise", 0.3, 1.6); lift(id, "raiseLeft", 0.3, 1.6); });
    },
  };
  function offer(side, words, from, by) {
    const deed = deedOf(side) ?? newDeed(side, by ?? "", words, { from });
    Object.assign(deed, { big: side, words, title: from, tip: learner.bet === side });
    if (by && w.cast.get(by)) { const [x, y] = handAt(by); deed.now = { x, y, size: deedSize() * 0.6, turn: 0 }; settle(deed, 0.9); }
    emit("sealed");
    return deed;
  }
  /** One coin flies from a hand to a chest or another hand. */
  function pay(from, target, start = null) {
    const coin = { from: start ?? handAt(from, 1), target, k: 0 };
    w.coins.push(coin);
    to(coin, { k: 1 }, 0.75);
    after(0.75, () => { w.coins = w.coins.filter((row) => row !== coin); emit("coin"); if (target === "chest") w.chest.full = Math.min(1, w.chest.full + 0.125); });
  }
  const chestAt = () => { const s = stand(); const f = free(); return [seatX(w.chest.seat), s.y, Math.min(s.h * 0.72, f.w * 0.25)]; };
  const coinGoal = (target) => { if (target !== "chest") return handAt(target, -1); const [x, y, size] = chestAt(); return [x, y - size * 0.5]; };
  /** The king's land all over the realm, drawn as dots that stand for no certain place, passes to others. */
  function openFields() {
    const roll = dice(8);
    to(w, { town: 0 }, 1.6);
    w.frame = "all";
    to(w.band, { show: 0 }, 0.5);
    to(w.chest, { show: 0 }, 0.4);
    people({}, false);
    const rows = [];
    while (rows.length < 34) {
      const [x, y] = [-3.6 + 6.2 * roll(), -2.1 + 4.1 * roll()];
      if (Math.hypot(x / 3.4 + 0.12, (y - 0.05) / 2.2) > 1 || rows.some((row) => Math.hypot(row.x - x, row.y - y) < 0.42) || Math.hypot(x, y) < 0.5) continue;
      rows.push({ x, y, colour: [LORDS.counts.colour, LORDS.cologne.colour, LORDS.wettin.colour, "#8a7a3a", "#b0566e"][Math.floor(roll() * 5)], turned: 0, stays: roll() < 0.18 });
    }
    w.fields = { rows, show: 0 };
    to(w.fields, { show: 1 }, 1.2);
    rows.forEach((row, i) => { if (!row.stays) after(3.4 + i * 0.13, () => to(row, { turned: 1 }, 0.5)); });
  }

  // --- the years pass -------------------------------------------------------------------------------------------------------
  const reignAt = (value) => KINGS.findLastIndex(([from]) => from <= value);
  function passYears(dt) {
    const { time: t } = w;
    if (!t) return;
    if (t.auto) t.goal = Math.min(TO, t.goal + dt * t.auto);
    t.year += (t.goal - t.year) * (1 - Math.exp(-dt * 9));
    if (Math.abs(t.goal - t.year) < 0.2) t.year = t.goal;
    w.year = t.year;
    w.band.year = t.year;
    const reign = reignAt(t.year);
    const king = w.cast.get("king");
    if (king && king.reign !== reign) {
      // The old king goes, the next one takes up the thread.
      w.cast.delete("king");
      if (!king.none) { w.cast.set(`old${time}`, Object.assign(king, { id: `old${time}`, name: 0 })); const key = `old${time}`; to(king, { x: -0.4, clear: 0.4 }, 0.8); after(0.85, () => w.cast.delete(key)); }
      const none = KINGS[reign][1] === null;
      const next = seat("king", 0.13, { reign, none, clear: none ? 0 : 1, jump: none });
      if (!none) { next.x = -0.16; to(next, { x: 0.13 }, 0.45); }
      emit("king");
    }
    // Counts grow old and are followed by their heirs; from outside it is always the same cloak.
    if (!t.done && t.year >= TO - 0.5) { t.done = true; mode = null; hold = null; t.goal = TO; after(0.9, () => emit("passed", { kind: "1389" })); }
  }

  // --- one step of time -------------------------------------------------------------------------------------------------------
  function step(dt) {
    time += dt;
    pass(dt);
    look(dt, false);
    passYears(dt);
    if (w.silver) w.silver.t += dt;
    for (const actor of w.cast.values()) { // Whoever moves walks.
      const moved = Math.abs(actor.x - (actor.last ?? actor.x));
      actor.last = actor.x;
      actor.hop = moved > 0.0004 ? actor.hop + dt * 11 : 0;
    }
  }

  // --- drawing ------------------------------------------------------------------------------------------------------------------
  function draw() {
    const n = near();
    if (n < 1) { drawMap(); drawFront(); }
    if (n > 0) drawTown(n);
    drawPicture();
    if (w.note.show > 0) { const f = free(); pen.words(f.x + f.w / 2, stand().y + 32, w.note.text, { size: 21, clear: w.note.show, width: Math.min(620, f.w - 40) }); }
    if (veil.show > 0) { const { g } = pen; g.save(); g.globalAlpha = veil.show; g.fillStyle = GRASS; g.fillRect(0, 0, pen.width, pen.height); g.restore(); }
  }
  /** The town opens in a circle that grows out of its place on the map. */
  function drawTown(n) {
    const { g } = pen;
    g.save();
    if (n < 1) {
      const [x, y] = at(0, 0);
      const reach = Math.hypot(Math.max(x, pen.width - x), Math.max(y, pen.height - y));
      pen.disc(x, y - miniSize() * 0.3 * (1 - n), miniSize() * 0.5 * Math.min(1, n * 8) + reach * n ** 1.6);
      g.strokeStyle = "#fff";
      g.lineWidth = 14;
      g.stroke();
      g.clip();
    }
    art.town(townFrame(), w.year, time, { work: w.work });
    // Words that stand over the picture, at the start and at the end, get a quiet ground.
    if (room.left > pen.width * 0.3) {
      const mist = g.createLinearGradient(0, 0, room.left * 1.12, 0);
      mist.addColorStop(0, "rgba(232, 242, 238, .94)");
      mist.addColorStop(0.72, "rgba(232, 242, 238, .8)");
      mist.addColorStop(1, "rgba(232, 242, 238, 0)");
      g.fillStyle = mist;
      g.fillRect(0, 0, pen.width, pen.height);
    }
    drawFlag(townPole());
    g.restore();
  }
  function drawFlag([x, y, h]) {
    const { flag } = w;
    if (flag.called > 0) { const { g } = pen; g.save(); g.globalAlpha = flag.called; g.strokeStyle = RED; g.lineWidth = 4; pen.disc(x + h * 0.3, y - h * 0.8, h * (0.5 + 0.8 * (1 - flag.called))); g.stroke(); g.restore(); }
    art.flag(x, y, h * mixed(0.5, 1, flag.grown), flag.who, time, { sure: flag.sure, clear: flag.show });
  }
  function drawMap() {
    const k = scale();
    art.map(at, k, { labels: w.roads });
    if (w.fields) drawFields();
    if (w.roads > 0) drawRoads(k);
    const size = clamp(miniSize() * 0.6, 28, 50);
    const shown = 1 - near();
    const kinds = { cologne: ["cathedral", "Köln"], aachen: ["church", "Aachen"], herford: ["church", ""], vreden: ["church", ""], magdeburg: ["cathedral", "Magdeburg"], schwarzburg: ["castle", "Schwarzburg"], wuerzburg: ["cathedral", "Würzburg"], rothenburg: ["town", "Rothenburg"] };
    for (const [key, row] of Object.entries(w.places)) {
      if (row.show <= 0) continue;
      const [kind, name] = kinds[key];
      const [px, py] = at(...PLACES[key]);
      const big = key === "rothenburg" ? 1.8 : 1;
      // The castle stands so near to Saalfeld that it needs a little room.
      const off = key === "schwarzburg" ? -miniSize() * 1.35 : 0;
      if (row.called > 0) called(px, py - size * 0.5 * big, row.called);
      art.spot(px + off, py, size * big, kind, { name: key === "herford" && !pen.small ? "Kloster Herford" : key === "vreden" && !pen.small ? "Kloster Vreden" : name, clear: row.show * shown });
      if (row.who) art.flag(px + size * 0.5 * big, py - size * 0.35 * big, size * 1.05 * (big > 1 ? 1.5 : 1), row.who, time, { clear: row.show * shown });
    }
    const [px, py] = at(0, 0);
    if (w.frame !== "franconia") {
      art.mini(px, py, miniSize(), w.band.year);
      drawFlag(mapPole());
      pen.words(px, py + 19, "Saalfeld", { size: 20, weight: 700, clear: shown, halo: "rgba(227, 237, 205, .95)" });
    }
  }
  function called(px, py, left) { const { g } = pen; g.save(); g.globalAlpha = left; g.strokeStyle = RED; g.lineWidth = 4; pen.disc(px, py, 24 + 46 * (1 - left)); g.stroke(); g.restore(); }
  function drawFields() {
    const { g } = pen;
    const [cx, cy] = [middle.px, free().y + (pen.small ? 74 : 62)];
    for (const row of w.fields.rows) {
      const [px, py] = at(row.x, row.y);
      pen.line([[cx, cy + 12], [px, py]], RED, 2, { clear: w.fields.show * mixed(0.5, 0.22, row.turned), dash: row.turned > 0.5 ? [2, 8] : null });
      g.save();
      g.globalAlpha = w.fields.show;
      const r = (pen.small ? 9 : 13) * (1 + 0.35 * Math.sin(Math.PI * row.turned));
      pen.disc(px, py, r);
      g.fillStyle = row.turned > 0.5 ? row.colour : LORDS.king.colour;
      g.fill();
      g.strokeStyle = "#fff";
      g.lineWidth = 3;
      g.stroke();
      g.restore();
    }
    g.save();
    g.globalAlpha = w.fields.show;
    art.crown(cx, cy + 14, pen.small ? 130 : 170);
    g.restore();
  }
  function drawRoads(k) {
    const roads = [[[0.35, -2.1], [0.1, -1.2], [-0.12, -0.5], [0, 0]], [[-1.7, 0.3], [-0.9, 0.28], [-0.4, 0.05], [0, 0], [0.5, 0.12], [1.3, 0.35]]];
    for (const [i, points] of roads.entries()) {
      const row = points.map(([x, y]) => at(x, y));
      const shown = clamp(w.roads * 2 - i);
      pen.line(row, "#fff", 13, { clear: shown });
      pen.line(row, "#c98a3f", 7, { clear: shown });
      const t = ((time * 0.14 + i * 0.4) % 1) * (row.length - 1);
      const [a, b] = [row[Math.floor(t)], row[Math.min(row.length - 1, Math.floor(t) + 1)]];
      const { g } = pen;
      g.save(); g.globalAlpha = shown; pen.disc(mixed(a[0], b[0], t % 1), mixed(a[1], b[1], t % 1), clamp(k * 0.04, 7, 11)); g.fillStyle = INK; g.fill(); g.restore();
    }
    pen.words(...at(0.62, -1.5), "aus dem Süden", { size: 17, clear: w.roads });
    pen.words(...at(-1.35, 0.52), "von Westen", { size: 17, clear: w.roads });
    pen.words(...at(1.15, 0.58), "nach Osten", { size: 17, clear: w.roads });
  }
  /** The ground in front of the map, on which the figures stand. */
  function drawFront() {
    if (!w.cast.size && (w.frame === "all" || w.frame === "roads")) return;
    const s = stand();
    const { g } = pen;
    const top = s.y - s.h * 0.3;
    g.beginPath();
    g.moveTo(0, pen.height);
    g.lineTo(0, top + 16);
    g.quadraticCurveTo(pen.width / 2, top - 26, pen.width, top + 16);
    g.lineTo(pen.width, pen.height);
    g.closePath();
    g.strokeStyle = "rgba(90, 120, 60, .3)";
    g.lineWidth = 7;
    g.stroke();
    g.fillStyle = GRASS;
    g.fill();
  }
  function drawPicture() {
    const f = free();
    const s = stand();
    // The band of years stands above everything.
    const wide = Math.min(f.w * 0.84, 760);
    art.band(f.x + (f.w - wide) / 2, f.y + 42, wide, 16, w.band.year, w.band.blank ? [] : OWNERS, { clear: w.band.show, known: w.band.known, crowns: ["time", "stays"].includes(w.view) ? KINGS.slice(1).filter((row) => row[1]).map((row) => row[0]) : [] });
    if (w.thread.show > 0 && w.thread.from) {
      const rothenburg = w.thread.from === "karl";
      let end = pole();
      if (rothenburg) { const [x, y] = at(...PLACES.rothenburg); end = [x + clamp(miniSize() * 0.6, 28, 50) * 0.9, y - clamp(miniSize() * 0.6, 28, 50) * 0.63]; }
      const king = w.cast.get(w.thread.from);
      const start = king?.none || !king ? [seatX(0.13), s.y - 12] : handAt(w.thread.from, w.thread.side ?? 1);
      art.thread(start, [end[0], end[1] - 4], time, { clear: w.thread.show, dashed: !!w.thread.dashed || !!king?.none });
    }
    if (w.chest.show > 0) { const [x, y, size] = chestAt(); if (w.chest.called > 0) called(x, y - size * 0.4, w.chest.called); art.chest(x, y, size, w.chest.full, { words: w.chest.words, clear: w.chest.show }); }
    drawPeople();
    for (const fallen of w.gone) { pen.g.save(); pen.g.globalAlpha = Math.max(0, fallen.show); art.crown(seatX(fallen.x) + s.h * 0.34 * fallen.y, s.y - s.h * 0.9 * (1 - fallen.y), s.h, { turn: 0.4 * fallen.y }); pen.g.restore(); }
    drawDeeds();
    if (w.flying) {
      const { who, start, k } = w.flying;
      const [x, y, h] = pole();
      const t = smooth(k);
      art.flag(mixed(start[0], x, t), mixed(start[1], y, t) - Math.sin(Math.PI * t) * 90, h * mixed(0.8, 1, t), who, time, { sure: 1 });
    }
    for (const coin of w.coins) { const [x, y] = coinGoal(coin.target); art.coin(mixed(coin.from[0], x, coin.k), mixed(coin.from[1], y, coin.k) - Math.sin(Math.PI * coin.k) * s.h * 0.7, clamp(s.h * 0.075, 8, 14)); }
    if (w.earn) drawEarning();
    if (w.silver) drawSilver();
    if (w.cards) drawCards();
    drawHints();
  }
  const face = { king: (actor) => { const [, name, cloak, hair, beard] = KINGS[actor.reign ?? 0]; return { ...PEOPLE.heinrich, name, cloak, hair, beard: beard ? hair : null, staff: null }; } };
  function drawPeople() {
    const [s, f] = [stand(), free()];
    for (const actor of [...w.cast.values()].sort((a, b) => (a.x < b.x ? -1 : 1))) {
      if (actor.none) { art.crown(seatX(actor.x) - s.h * 0.1, s.y - 4, s.h, { turn: 0.3 }); pen.words(seatX(actor.x), s.y - s.h * 0.62, "Streit um die Krone", { size: 17, width: s.h * 1.1, above: true }); continue; }
      const where = body(actor);
      if (actor.reign !== undefined && actor.who !== "otto") PEOPLE[actor.id] = face.king(actor);
      const who = actor.reign !== undefined && actor.who !== "otto" ? actor.id : actor.who;
      const blink = (time * 0.31 + actor.x * 3) % 1 < 0.035;
      art.figure(who, { ...where, step: actor.hop, blink });
      const { name, mine, hat } = PEOPLE[who];
      if (name && actor.name) {
        const high = { crown: 1.13, mitre: 1.24, cap: 1.06 }[hat] ?? 1.02;
        // Of the two brothers one carries the name for both.
        const x = who === "guenther" && w.cast.get("heinz") ? (where.px + seatX(w.cast.get("heinz").x)) / 2 : where.px;
        pen.words(x, where.py - where.h * high - 4, name, { size: 17, colour: mine ? RED : INK, weight: mine ? 700 : 600, clear: actor.name * actor.clear, width: pen.small ? 92 : f.w < 900 ? 130 : 230, above: true });
      }
      if (actor.tag) pen.words(where.px, where.py + 24, actor.tag, { size: 20, colour: RED, weight: 700, clear: actor.clear, width: pen.small ? 96 : 0 });
    }
  }
  function drawDeeds() {
    for (const deed of w.deeds) {
      if (deed.show <= 0) continue;
      const goalAt = deedPlace(deed);
      const now = hold?.deed === deed ? { x: hold.x, y: hold.y, size: goalAt.size * 1.25, turn: 0 }
        : deed.k < 1 ? { x: mixed(deed.from.x, goalAt.x, deed.k), y: mixed(deed.from.y, goalAt.y, deed.k) - Math.sin(Math.PI * deed.k) * 40, size: mixed(deed.from.size, goalAt.size, deed.k), turn: mixed(deed.from.turn, goalAt.turn, deed.k) } : goalAt;
      deed.now = now;
      const chosen = w.bet?.chosen === deed.id ? 1 : deed.lit;
      art.deed(now.x, now.y, now.size * Math.max(0.05, deed.show), { words: deed.words, from: deed.title, turn: now.turn, hollow: deed.hollow, clear: Math.min(1, deed.show), lit: chosen });
      if (deed.big && (deed.tip || w.bet?.chosen === deed.id)) pen.words(now.x, now.y - now.size * 0.36 - 22, "Dein Tipp", { size: 18, colour: RED, weight: 700, clear: deed.show });
    }
  }

  const JOBS = { toll: "Zoll", court: "Gericht", mint: "Münze", mill: "Mühle" };
  const TOPS = { toll: 0.72, court: 1.32, mint: 0.98, mill: 0.84 }; // How high each building is, for its name.
  const jobAt = (key) => { const t = townFrame(); const [x, y] = art.SPOTS[key]; return [t.cx + x * t.s * t.sx, t.base - (y + 0.22) * t.s]; };
  function drawEarning() {
    for (const [key, name] of Object.entries(JOBS)) {
      const [x, y] = jobAt(key);
      if (w.earn.done[key]) pen.words(x, y - townFrame().s * (TOPS[key] - 0.22) - 12, name, { size: 21, weight: 700 });
      else if (mode === "tap") pen.handle(x, y, time + x * 0.01, { size: 20 });
    }
  }
  function drawSilver() {
    const f = free();
    const s = stand();
    const { t } = w.silver;
    const size = Math.min(f.w * 0.55, f.h * 0.62, 460);
    const [cx, foot] = [f.x + f.w / 2, s.y + 14];
    const full = clamp((t - 0.4) / 2.2);
    // Three men against two buckets: at first the men are heavier, at last both sides are even.
    const tip = -0.9 * (1 - full) * (1 - 0.1 * Math.cos(t * 3)) + (full >= 1 ? 0.08 * Math.sin(t * 2) * Math.exp(-(t - 2.6)) : 0);
    const { g } = pen;
    g.save(); g.globalAlpha = 0.86; g.fillStyle = "#eef5e6"; g.beginPath(); g.roundRect(f.x + f.w / 2 - size * 0.86, foot - size * 1.32, size * 1.72, size * 1.4, 26); g.fill(); g.restore();
    const [left, right] = art.scales(cx, foot, size, size * 0.92, tip);
    ["bert", "carl", "heinz"].forEach((who, i) => art.figure(who, { px: left[0] + (i - 1) * size * 0.155, py: left[1], h: size * 0.44, look: 1 }));
    for (const side of [-1, 1]) art.bucket(right[0] + side * size * 0.125, right[1], size * 0.27, full);
    pen.words(cx, foot - size * 1.18, "1000 Mark Silber", { size: 26, weight: 700, halo: null });
    pen.words(right[0], right[1] + 24, "gut 200 kg", { size: 18, clear: full, halo: null });
  }
  function cardBoxes() {
    const f = free();
    const column = tall();
    const [cw, ch, gap] = column ? [Math.min(f.w - 60, 300), 54, 12] : [Math.min(250, (f.w - 100) / 3), 62, 20];
    const top = f.y + (pen.small ? 16 : 22);
    return w.cards.rows.map(([kind, words], i) => ({ kind, words, w: cw, h: ch, x: column ? f.x + (f.w - cw) / 2 : f.x + f.w / 2 + (i - 1) * (cw + gap) - cw / 2, y: column ? top + i * (ch + gap) : top + 12 }));
  }
  function drawCards() {
    const { g } = pen;
    for (const card of cardBoxes()) {
      const mine = w.cards.chosen === card.kind;
      g.save();
      g.globalAlpha = w.cards.show;
      g.beginPath(); g.roundRect(card.x, card.y, card.w, card.h, card.h / 2);
      g.fillStyle = mine ? RED : "#fff";
      g.fill();
      g.strokeStyle = mine ? RED : INK;
      g.lineWidth = 2.5;
      g.stroke();
      g.restore();
      pen.words(card.x + card.w / 2, card.y + card.h / 2 + 1, card.words, { size: 19, colour: mine ? "#fff" : INK, clear: w.cards.show, halo: null });
    }
  }
  /** What the learner can take hold of calls; until they have done so once, a finger shows how. */
  function drawHints() {
    const swing = smooth(clamp(((time * 0.42) % 1) * 1.35));
    if ((mode === "give" || mode === "hand") && !hold) {
      const deed = deedOf(mode === "give" ? "otto" : "counts");
      const [x, y] = [deed.now?.x ?? 0, deed.now?.y ?? 0];
      const [gx, gy] = goalOf(mode);
      pen.handle(x, y, time, { size: deedSize() * 0.55, finger: touched ? null : [mixed(x, gx, swing), mixed(y, gy, swing)] });
    }
    if (hold?.deed) { const [gx, gy] = goalOf(mode); pen.handle(gx, gy, time, { size: 34 }); }
    if (mode === "look") { const [x, y] = at(0, 0); pen.handle(x, y - miniSize() * 0.3, time, { size: miniSize() * 0.72 }); }
    if (mode === "bet") for (const deed of w.deeds) if (deed.big && deed.now) pen.handle(deed.now.x, deed.now.y + deed.now.size * 0.17, time + (deed.big === "left" ? 0 : 0.6), { size: 17 });
    if (mode === "time") { const [x, y] = knob(); pen.handle(x, y, time, { size: 15, finger: touched ? null : [x + swing * free().w * 0.3, y] }); }
  }
  const goalOf = (what) => (what === "give" ? handAt("arch", -1) : handAt("heinz", -1));
  const knob = () => { const f = free(); const wide = Math.min(f.w * 0.84, 760); return [f.x + (f.w - wide) / 2 + ((w.band.year - 1000) / 400) * wide, f.y + 42]; };

  // --- the learner's hand -----------------------------------------------------------------------------------------------------------
  const point = (event) => { const box = canvas.getBoundingClientRect(); return [event.clientX - box.left, event.clientY - box.top]; };
  const touch = () => { touched = true; emit("grab"); };
  canvas.addEventListener("pointerdown", (event) => {
    if (!mode || hold) return;
    const [x, y] = point(event);
    if (mode === "tap") {
      const [key, far] = Object.keys(JOBS).filter((name) => !w.earn.done[name]).map((name) => { const [px, py] = jobAt(name); return [name, Math.hypot(px - x, py - y)]; }).sort((a, b) => a[1] - b[1])[0];
      if (far < Math.max(58, townFrame().s * 0.55)) { touch(); earn(key); }
    } else if (mode === "look") {
      const [px, py] = at(0, 0);
      if (Math.hypot(px - x, py - miniSize() * 0.3 - y) > miniSize() * 1.35) return;
      touch();
      mode = null;
      emit("looked", { kind: "town" });
    } else if (mode === "bet") {
      const deed = w.deeds.filter((row) => row.big && row.now).map((row) => [row, Math.hypot(row.now.x - x, row.now.y - y) / row.now.size]).sort((a, b) => a[1] - b[1])[0];
      if (!deed || deed[1] > 0.68) return;
      touch();
      mode = null;
      w.bet.chosen = deed[0].id;
      learner.bet = deed[0].id;
      emit("chosen");
      after(1, () => emit("betted", { kind: deed[0].id }));
    } else if (mode === "options") {
      const card = cardBoxes().find((row) => x > row.x - 6 && x < row.x + row.w + 6 && y > row.y - 6 && y < row.y + row.h + 6);
      if (!card) return;
      touch();
      mode = null;
      w.cards.chosen = card.kind;
      learner.guess = card.words;
      emit("chosen");
      after(1.1, () => emit("guessed", { kind: card.kind }));
    } else {
      hold = { id: event.pointerId, x, y, x0: x, y0: y };
      try { canvas.setPointerCapture(event.pointerId); } catch { /* a pointer made by a script */ }
      if (mode === "time") { hold.year = w.time.goal; return touch(); }
      const deed = deedOf(mode === "give" ? "otto" : "counts");
      if (deed.now && Math.hypot(deed.now.x - x, deed.now.y - y) < Math.max(56, deedSize() * 0.9)) { hold.deed = deed; touch(); }
    }
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!hold || event.pointerId !== hold.id) return;
    const [x, y] = point(event);
    Object.assign(hold, { x, y });
    // From the knob's place to the right edge is enough for all the years, wherever the finger began.
    if (mode === "time" && w.time) w.time.goal = clamp(hold.year + ((x - hold.x0) / (free().w * 0.5)) * (TO - FROM), FROM, TO);
  });
  function letGo(event) {
    if (!hold || event.pointerId !== hold.id) return;
    const { deed, x, y, x0, y0 } = hold;
    hold = null;
    if (mode !== "give" && mode !== "hand") return;
    const s = stand();
    const who = mode === "give" ? ["arch"] : ["heinz", "guenther"];
    const over = event.type !== "pointercancel" && who.some((id) => { const actor = w.cast.get(id); return actor && Math.abs(seatX(actor.x) - x) < s.h * 0.46 && y > s.y - s.h * 1.5; });
    const tapped = Math.hypot(x - x0, y - y0) < 8; // A tap on who shall have it does as well.
    if (deed ? over : tapped && over) hand(deed ?? deedOf(mode === "give" ? "otto" : "counts"));
    else if (deed) {
      deed.now = { ...deed.now };
      settle(deed, 0.5);
      if (!tapped) note(mode === "give" ? "Zum Erzbischof von Köln, dort steht er" : "Zu den Grafen, dort stehen sie", 2.4);
    }
  }
  canvas.addEventListener("pointerup", letGo);
  canvas.addEventListener("pointercancel", letGo);
  function hand(deed) {
    const what = mode;
    mode = null;
    moveDeed(deed, what === "give" ? "arch" : "heinz", what === "give" ? 1 : -1, 0.4);
    after(0.4, () => { emit("sealed"); lift(deed.by, what === "give" ? "raise" : "raiseLeft", 0.3, 0.8); });
    if (what === "hand") after(0.9, () => plant("counts", "heinz"));
    after(what === "give" ? 1.4 : 2.4, () => emit("given", { kind: what === "give" ? "cologne" : "counts" }));
  }
  function earn(key) {
    w.earn.done[key] = true;
    w.work[key] = 1;
    to(w.work, { [key]: 0 }, 1.8, (t) => t);
    const from = jobAt(key);
    for (let i = 0; i < 2; i += 1) after(0.25 + i * 0.22, () => pay(null, "chest", from));
    if (Object.keys(JOBS).every((name) => w.earn.done[name])) { mode = null; after(1.7, () => emit("earned", { kind: "all" })); }
  }

  // --- what an answer may show ----------------------------------------------------------------------------------------------------------
  const shows = {
    chain() {
      view("chain", true);
      cues.map();
      const steps = [[0.3, 1000, "king", "heinrich", 0.08], [1.8, 1012, "ezzo", "ezzo", 0.24], [4, 1056, "cologne", "arch", 0.4], [6.4, 1188, "king", "barbarossa", 0.57], [8.8, 1208, "counts", "heinz", 0.75], [11.6, 1389, "wettin", "wettin", 0.92]];
      for (const [i, [late, value, who, id, x]] of steps.entries()) after(late, () => { year(value, 1); if (pen.small && i > 2) leave(steps[i - 3][3], -0.4); seat(id, x, id === "heinz" ? { who: "guenther" } : {}); if (i) after(0.8, () => plant(who, id, 0.9)); });
    },
    paper() { view("empty", true); after(0.8, cues.empty); after(2, cues.paper); },
    thread() { view("time", true); after(1.4, cues.nobody); after(3.6, cues.nobody); },
    centuries() { view("time", true); after(0.6, () => { w.time = { year: FROM, goal: FROM, auto: 20 }; }); },
    silver() { view("silver", true); },
    oath() { view("oath", true); ["anna", "bert", "carl", "heinrichB"].forEach((id, i) => after(1 + i * 0.18, () => lift(id, "raise", 0.4, 99))); },
    roads() { view("roads", true); after(0.4, () => to(w, { roads: 1 }, 1.6)); },
  };

  /** What can be seen right now, in words, for the live agent. */
  function describe() {
    const what = {
      town: "Saalfeld around 1200, seen from across the river; the learner taps on what earns its lord money.", chain: "The map; one lord after the other plants their flag on Saalfeld.",
      crown: "Otto, played by the learner, Philipp and the archbishop of Cologne in front of the map; Otto hands over a deed.", twice: "The archbishop has changed to Philipp's side and holds two deeds.",
      empty: "Saalfeld close up; an unknown flag flies there, the archbishop of Cologne stands in front with two deeds.", pledge: "Otto gives Saalfeld to the counts as a pledge; a thread stays in his hand.",
      bet: "Two deeds, one says for ever, one says until I pay; the learner bets which holds longer.", time: "The years 1208 to 1389 pass: kings come and go at the left, the counts stay, the town grows.",
      stays: "The year 1389: the counts still have the town, then sell it to the Wettins.", rothenburg: "Rothenburg, pledged by King Charles IV to the bishop of Würzburg.", free: "The people of Rothenburg pay off the pledge themselves.",
      tower: "Saalfeld after 1389 with its tower.", silver: "Scales: three men against two buckets of silver.", oath: "Townspeople raise their fingers for a new lord.", roads: "The map with the two roads that meet at Saalfeld.",
    };
    return { picture: what[w.view] ?? w.view, year: Math.round(w.band.year), bet: { left: "for ever", right: "until I pay" }[learner.bet] ?? null, guess_about_rothenburg: learner.guess };
  }

  pen.resize(1, 1, 1);
  view("town", true);
  return {
    on, step, draw, describe, ground: GRASS,
    /** False when the picture knows no such cue. */
    run(cue) { if (!cues[cue]) return false; cues[cue](); return true; },
    set(name) { view(name, true); },
    go(name) { if (w.view !== name) view(name, false); },
    show(name) { shows[name]?.(); },
    shows: Object.keys(shows),
    resize(width, height, ratio) { pen.resize(width, height, ratio); look(0, true); },
    get mode() { return mode; },
    cover(sides) { Object.assign(room, sides); },
    probe() {
      const deed = deedOf(mode === "give" ? "otto" : "counts");
      return { view: w.view, mode, time, year: w.band.year, flag: w.flag.who, jobs: w.earn && Object.keys(JOBS).filter((key) => !w.earn.done[key]).map(jobAt), deed: deed?.now && [deed.now.x, deed.now.y],
        goal: mode === "give" || mode === "hand" ? goalOf(mode) : null, town: at(0, 0), bets: w.deeds.filter((row) => row.big && row.now).map((row) => [row.id, row.now.x, row.now.y]), knob: knob(),
        cards: w.cards && cardBoxes().map((row) => [row.kind, row.x + row.w / 2, row.y + row.h / 2]), people: [...w.cast.keys()] };
    },
  };
}
