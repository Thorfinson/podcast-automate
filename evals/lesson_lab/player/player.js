// The lab's player: performs a lesson. Each step is one passage, spoken in one go; the picture changes when the voice
// reaches a {cue} in it. Where the learner has something to do, the lesson waits for them. Questions go to the live
// agent. Nothing a learner does or says is kept: it lives in this page and goes when the page closes.
const query = new URLSearchParams(location.search);
const name = (query.get("lesson") ?? "moon").replace(/[^a-z0-9_-]/g, "");
const fast = Number(query.get("fast")) || 1; // The checks play faster and without sound.
const silent = query.has("silent");
const $ = (id) => document.getElementById(id);
const base = `/lessons/${name}`;
const loadJson = (path, fallback) => fetch(path).then((r) => (r.ok ? r.json() : fallback)).catch(() => fallback);

const lesson = await loadJson(`${base}/lesson.json`, null);
$("question").textContent = lesson.question;
$("idea").textContent = lesson.idea;
document.title = lesson.question;
const clips = await loadJson(`${base}/clips/index.json`, {}); // {voice: {text: {file, words: [[position, seconds]]}}}
const scene = await import(`${base}/scene.js`).then(({ createScene }) => createScene($("stage"), { base }));
if (scene.ground) document.documentElement.style.setProperty("--ground", scene.ground); // What the picture ends in at the bottom.
await document.fonts?.load?.('600 20px "IBM Plex Sans"');
await document.fonts?.ready;

class Stop extends Error {}
const state = { index: 0, token: 0, paused: false, still: false, moved: false, subs: false, take: null, asked: null, idle: 0, log: [], cues: [] };
const talk = { mode: null, history: [], finish: null, busy: false, turn: 0, take: null };

// --- frame ----------------------------------------------------------------------------------------------------------
let before = performance.now();
function frame(now) {
  const dt = Math.min(0.5, (now - before) / 1000) * fast; // After a slow frame the picture catches up with the voice.
  before = now;
  if (!state.paused) state.take?.tick(dt);
  talk.take?.tick(dt);
  if (!state.paused || !state.still) for (let left = dt; left > 0; left -= 0.04) scene.step(Math.min(0.04, left));
  scene.draw();
  state.idle += dt;
  const { asked } = state; // What to do stands there until the learner does it, and comes back when they stop.
  $("prompt").classList.toggle("on", !!(asked && scene.mode && !state.paused && (!asked.begun || state.idle > 5)));
  requestAnimationFrame(frame);
}
/** What of the screen is free for the picture. */
function makeRoom() {
  const wide = innerWidth > innerHeight;
  const sides = { left: 0, top: 0, right: 0, bottom: $("bar").hidden ? 0 : 76 };
  if (!$("start").hidden || !$("end").hidden) Object.assign(sides, wide ? { left: innerWidth * 0.47 } : { top: innerHeight * 0.5 });
  else if (!$("panel").hidden) {
    const box = $("panel").getBoundingClientRect();
    if (wide) sides.right = box.width + 26;
    else sides.bottom = innerHeight - box.top + 10;
  }
  scene.cover(sides);
}
const fit = () => { makeRoom(); scene.resize(innerWidth, innerHeight, devicePixelRatio); };
addEventListener("resize", fit);
fit();
requestAnimationFrame(frame);

// --- sounds ---------------------------------------------------------------------------------------------------------
// Few and soft, like touching wood: they answer the hand and never cover the voice.
let audio = null;
function tone(from, to, seconds, volume, { type = "sine", late = 0 } = {}) {
  if (!audio || silent) return;
  const [source, gain, t] = [audio.createOscillator(), audio.createGain(), audio.currentTime + late];
  source.type = type;
  source.frequency.setValueAtTime(from, t);
  source.frequency.exponentialRampToValueAtTime(to, t + seconds);
  gain.gain.setValueAtTime(0.0001, t);
  gain.gain.exponentialRampToValueAtTime(volume, t + 0.008);
  gain.gain.exponentialRampToValueAtTime(0.0001, t + seconds);
  source.connect(gain).connect(audio.destination);
  source.start(t);
  source.stop(t + seconds);
}
const chime = (...notes) => notes.forEach((note, i) => tone(note, note, 0.7, 0.07, { late: i * 0.11 }));
scene.on("grab", () => { tone(520, 430, 0.09, 0.07); if (state.asked) state.asked.begun = true; state.idle = 0; });
scene.on("launched", () => tone(300, 520, 0.35, 0.05));
scene.on("threw", () => tone(330, 700, 0.22, 0.06));
scene.on("crash", () => { tone(120, 38, 0.8, 0.4); tone(210, 60, 0.4, 0.16, { type: "triangle" }); });
scene.on("plop", ({ soft }) => tone(210, 95, 0.18, soft ? 0.012 : 0.09));
scene.on("thrown", ({ kind, first }) => { if (kind === "all") chime(523, 659, 784, 1047); else if (first) chime(587, 784); });
scene.on("impact", ({ kind }) => { if (kind === "graze") chime(440, 587); });
scene.on("dragged", () => chime(587, 784));
scene.on("turned", () => chime(523, 659, 784));
scene.on("coin", ({ late = 0 }) => { tone(1240, 1180, 0.12, 0.05, { late }); tone(1860, 1790, 0.2, 0.035, { late: late + 0.03 }); });
scene.on("sealed", () => { tone(190, 90, 0.16, 0.16); tone(420, 300, 0.1, 0.04); });
scene.on("planted", () => { tone(260, 200, 0.12, 0.1); chime(494, 659); });
scene.on("crowned", () => chime(523, 659, 784));
scene.on("chosen", () => tone(520, 640, 0.12, 0.07));
scene.on("king", () => tone(330, 290, 0.14, 0.05));
scene.on("broken", () => { for (let i = 0; i < 9; i += 1) tone(260 - i * 14, 120, 0.12, 0.04, { late: i * 0.05 }); });

// --- voice ----------------------------------------------------------------------------------------------------------
// Recorded voices first. The browser's own voices are what is left when nothing was recorded; a live answer, which
// nobody can record beforehand, is read aloud only by a browser voice that sounds like a person.
const voices = { recorded: Object.keys(clips), list: [], chosen: null, reader: null };
const natural = (voice) => /natural/i.test(voice?.name ?? "");
function readVoices() {
  const rank = (v) => (natural(v) ? 0 : 2) + (/seraphina|florian/i.test(v.name) ? 0 : 1);
  voices.list = (window.speechSynthesis?.getVoices() ?? []).filter((v) => v.lang?.toLowerCase().startsWith(lesson.language.slice(0, 2)))
    .sort((a, b) => rank(a) - rank(b));
  voices.chosen ??= voices.recorded[0] ?? null;
  voices.reader ??= voices.list[0] ?? null;
  const names = voices.recorded.length ? voices.recorded.map((v) => new Option(v, v)) : voices.list.map((v) => new Option(v.name.replace(/^(Microsoft|Google) | ?(Multilingual|Mehrsprachig)| Online| \(Natural\)| - .*$/g, "").trim(), v.name));
  $("voice").replaceChildren(...names);
  $("voice").value = voices.chosen ?? voices.reader?.name ?? "";
  $("voice-row").hidden = names.length < 2;
}
readVoices();
window.speechSynthesis?.addEventListener?.("voiceschanged", readVoices);

/** A passage: its words, and where in them the picture changes and the sentences begin. */
function passage(text) {
  const cues = [];
  let words = "";
  for (const part of text.split(/(\{\w+\})/)) {
    if (/^\{\w+\}$/.test(part)) cues.push({ name: part.slice(1, -1), at: words.length });
    else words += part;
  }
  const sentences = [...words.matchAll(/\S[^.!?]*[.!?]*/g)].map((match) => ({ at: match.index, text: match[0].trim() }));
  return { words, cues, sentences };
}
const plain = (text) => passage(text).words;
const elements = new Map(); // Each clip is fetched a step ahead, so that no passage begins late.
function sound(file) {
  if (!elements.has(file)) elements.set(file, Object.assign(new Audio(`${base}/clips/${file}`), { preload: "auto" }));
  return elements.get(file);
}
const clipOf = (words) => clips[voices.chosen]?.[words] ?? null;

/**
 * Speaks one passage in one go and calls `fire` as the voice reaches each cue. `done` becomes true at its end, false
 * when it was stopped. Halted and set going again, it goes back to the beginning of the sentence.
 */
function speak(text, { fire = () => {}, show = () => {}, end = Infinity } = {}) {
  const { words, cues, sentences } = passage(text);
  const clip = clipOf(words);
  let finish;
  const done = new Promise((resolve) => { finish = resolve; });
  const over = (whole) => { if (!take.over) { take.over = true; if (whole) pending.splice(0).forEach((cue) => fire(cue.name)); show(""); finish(whole); } };
  const pending = [...cues];
  const take = { done, over: false, tick() {}, halt() {}, go() {}, stop() { take.halt(); over(false); } };
  const element = clip && !silent ? sound(clip.file) : null;
  if (element || silent || !voices.reader) {
    const starts = clip?.words;
    const when = (position) => (starts ? (starts.findLast(([from]) => from <= position) ?? starts[0])[1] : 0.15 + position / 14.5);
    const length = 0.5 + words.length / 14.5;
    let [t, spoken] = [0, null];
    take.tick = (dt) => {
      if (take.over) return;
      t = element ? element.currentTime : t + dt;
      while (pending.length && when(pending[0].at) - 0.12 <= t) fire(pending.shift().name); // A picture a moment ahead feels right on time.
      const sentence = sentences.findLast((row) => when(row.at) <= t + 0.05);
      if (sentence && sentence !== spoken) { spoken = sentence; show(sentence.text); }
      if (element ? element.ended || element.error || t >= end : t >= length || t >= end) { element?.pause(); over(true); }
    };
    take.halt = () => element?.pause();
    take.go = () => {
      if (!element) return;
      if (spoken) element.currentTime = Math.max(0, when(spoken.at) - 0.08);
      element.play().catch(() => {});
    };
    if (element) { element.currentTime = 0; element.play().catch(() => {}); }
    return take;
  }
  // The browser's voice has no clock one can trust, so it speaks from cue to cue.
  const cuts = [...new Set([0, ...sentences.map((row) => row.at), ...cues.map((cue) => cue.at)])].sort((a, b) => a - b);
  let [i, run] = [0, 0];
  const next = () => {
    if (take.over) return;
    if (i >= cuts.length) return over(true);
    while (pending.length && pending[0].at <= cuts[i]) fire(pending.shift().name);
    show(sentences.findLast((row) => row.at <= cuts[i])?.text ?? "");
    const part = new SpeechSynthesisUtterance(words.slice(cuts[i], cuts[i + 1]));
    Object.assign(part, { voice: voices.reader, lang: voices.reader.lang, rate: 0.98 });
    const mine = (run += 1);
    part.onend = part.onerror = () => { if (run === mine) { i += 1; next(); } };
    window.speechSynthesis.speak(part);
  };
  take.halt = () => { run += 1; window.speechSynthesis.cancel(); };
  take.go = next;
  next();
  return take;
}
$("voice").addEventListener("change", ({ target }) => { // The first sentences as a sample to choose by.
  if (voices.recorded.length) voices.chosen = target.value;
  else voices.reader = voices.list.find((v) => v.name === target.value) ?? voices.reader;
  talk.take?.stop();
  const first = lesson.steps.find((step) => step.tell).tell;
  const { words, sentences } = passage(first);
  const row = clipOf(words)?.words;
  talk.take = speak(first, { end: row && sentences[2] ? row.findLast(([from]) => from <= sentences[2].at)[1] - 0.1 : Infinity });
});
function caption(text) {
  $("sub").textContent = text;
  $("sub").hidden = !text || !state.subs;
}

// --- steps ----------------------------------------------------------------------------------------------------------
async function until(met, check) {
  while (!met()) {
    await new Promise((resolve) => setTimeout(resolve, 60 / fast));
    check();
  }
}
/** Seconds that stand still while the lesson is paused. */
async function rest(seconds, check) {
  let left = seconds;
  await until(() => { if (!state.paused) left -= 0.06; return left <= 0; }, check);
}
function pause(value, still = value) {
  if (state.paused !== value) state.take?.[value ? "halt" : "go"]();
  Object.assign(state, { paused: value, still });
  document.body.classList.toggle("still", value);
  $("toggle").classList.toggle("paused", value);
  $("toggle").setAttribute("aria-label", value ? "Weiter" : "Pause");
}
document.addEventListener("visibilitychange", () => { if (document.hidden && !$("bar").hidden && !state.paused && !talk.mode) pause(true); });

async function perform(step, check, jump) {
  scene[jump ? "set" : "go"](step.view);
  let met = !step.do;
  const off = step.do ? scene.on(step.do.for, ({ kind }) => { if (step.do.until === "any" || kind === step.do.until) { met = true; state.asked = null; } }) : () => {};
  let begun = false;
  const fire = (cue) => {
    state.cues.push(cue);
    if (!scene.run(cue)) console.error(`the picture knows no cue "${cue}"`);
    if (step.titles && cue in step.titles) { $("big").textContent = step.titles[cue] || $("big").textContent; $("big").classList.toggle("on", !!step.titles[cue]); }
    if (step.do?.run === cue) { begun = true; $("prompt").textContent = step.do.prompt; state.asked = { begun: false }; }
  };
  try {
    if (step.tell) {
      state.take = speak(step.tell, { fire, show: caption });
      await state.take.done;
      check();
    }
    if (step.do && !begun) fire(step.do.run);
    await until(() => met, check);
    if (step.explain) await stay("explain", step.explain, check);
    if (step.questions) await stay("open", step.questions, check);
    if (step.tell) await rest(step.titles ? 2.4 : 0.6, check);
    $("big").classList.remove("on");
  } finally {
    off();
    state.asked = null;
  }
}

async function play(index, { restore = false } = {}) {
  state.token += 1;
  const token = state.token;
  const check = () => { if (token !== state.token) throw new Stop(); };
  state.take?.stop();
  state.take = null;
  closePanel(false);
  $("big").classList.remove("on");
  $("end").hidden = true;
  pause(false);
  makeRoom();
  try {
    for (let i = index; i < lesson.steps.length; i += 1) {
      const step = lesson.steps[i];
      state.index = i;
      state.log.push(step.id);
      progress();
      const next = lesson.steps[i + 1]?.tell;
      if (next && !silent && clipOf(plain(next))) sound(clipOf(plain(next)).file);
      await perform(step, check, restore);
      restore = false;
    }
    state.index = lesson.steps.length;
    progress();
    scene.set(lesson.home);
    $("end").hidden = false;
    makeRoom();
  } catch (error) {
    if (!(error instanceof Stop)) { console.error(error); state.failed = String(error.stack ?? error); }
  }
}

// --- the bar --------------------------------------------------------------------------------------------------------
const chapters = [];
lesson.steps.forEach((step, i) => {
  if (step.chapter) chapters.push({ title: step.chapter, first: i, steps: 0 });
  chapters.at(-1).steps += 1;
});
$("track").replaceChildren(...chapters.map((chapter) => {
  const button = document.createElement("button");
  button.type = "button";
  button.setAttribute("aria-label", chapter.title);
  const label = document.createElement("span");
  label.textContent = chapter.title;
  button.append(label);
  button.addEventListener("click", () => play(chapter.first, { restore: true }));
  chapter.button = button;
  return button;
}));
function progress() {
  for (const chapter of chapters) {
    const done = Math.min(1, Math.max(0, (state.index - chapter.first) / chapter.steps));
    chapter.button.style.setProperty("--done", done);
    chapter.button.classList.toggle("now", state.index >= chapter.first && state.index < chapter.first + chapter.steps);
  }
}
$("toggle").addEventListener("click", () => { if (talk.mode === "why") closePanel(); else pause(!state.paused); });
$("subs").addEventListener("click", () => {
  state.subs = !state.subs;
  $("subs").setAttribute("aria-pressed", state.subs);
  $("sub").hidden = !state.subs || !$("sub").textContent;
});
function begin() {
  if (!audio && !silent) { audio = new (window.AudioContext ?? window.webkitAudioContext)(); audio.resume?.(); }
  talk.take?.stop();
  $("start").hidden = true;
  $("bar").hidden = false;
  const first = Math.max(0, lesson.steps.findIndex((step) => step.id === query.get("step")));
  play(first, { restore: first > 0 });
}
$("go").addEventListener("click", begin);
$("again").addEventListener("click", () => play(0, { restore: true }));
$("about").addEventListener("click", () => { $("notes").hidden = !$("notes").hidden; });
$("notes").replaceChildren(...[...lesson.simplified, ...lesson.sources.map((source) => source.title)].map((words) => {
  const item = document.createElement("li");
  item.textContent = words;
  return item;
}));

// --- questions and explaining ---------------------------------------------------------------------------------------
const Recognition = window.isSecureContext && (window.SpeechRecognition ?? window.webkitSpeechRecognition);
$("mic").hidden = !Recognition;

function bubble(who, text) {
  const p = document.createElement("p");
  p.className = who;
  p.textContent = text;
  $("talk").append(p);
  $("talk").scrollTop = $("talk").scrollHeight;
  return p;
}
new ResizeObserver(makeRoom).observe($("panel"));
function openPanel(mode, title) {
  Object.assign(talk, { mode, history: [], busy: false, turn: talk.turn + 1 });
  $("panel").hidden = false;
  $("panel-title").textContent = title;
  $("talk").replaceChildren();
  $("input").value = "";
  $("input").placeholder = mode === "explain" ? "Erklär es hier" : "Frag selbst …";
  $("panel-close").hidden = mode !== "why";
  $("chips").replaceChildren(...(mode === "explain" ? [] : lesson.answers.map((answer) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = answer.q;
    button.addEventListener("click", () => prepared(answer));
    return button;
  })));
  $("other").hidden = mode === "why";
  $("other").textContent = mode === "explain" ? "Zeig mir eine Erklärung" : "Nein, alles klar";
}
function closePanel(resume = true) {
  const open = !$("panel").hidden;
  $("panel").hidden = true;
  makeRoom();
  talk.turn += 1;
  talk.mode = null;
  talk.take?.stop();
  talk.take = null;
  if (!open || !resume) return;
  // A question that moved the scene starts the step again; one that did not lets it go on where it stopped.
  if (state.moved) play(state.index, { restore: true });
  else pause(false);
}
$("panel-close").addEventListener("click", () => closePanel());
$("why").addEventListener("click", () => {
  if (talk.mode === "why") return closePanel();
  if (talk.mode) return $("input").focus();
  if (state.index >= lesson.steps.length) return play(lesson.steps.length - 1, { restore: true });
  state.moved = false;
  pause(true);
  openPanel("why", "Was möchtest du wissen?");
});

function show(action) {
  if (!scene.shows.includes(action)) return;
  state.moved = true;
  state.still = false; // The scene moves while the lesson itself stays paused.
  scene.show(action);
}
function tell(text, turn) {
  talk.take?.stop();
  if (talk.turn !== turn) return;
  if (!clipOf(plain(text)) && !silent && voices.chosen && !natural(voices.reader)) return; // It stands in the panel; a robot voice between recorded ones helps nobody.
  talk.take = speak(text, { fire: (cue) => scene.run(cue) });
}
function prepared(answer) {
  if (talk.busy) return;
  const words = plain(answer.say);
  bubble("me", answer.q);
  bubble("guide", words);
  $("chips").replaceChildren(...[...$("chips").children].filter((button) => button.textContent !== answer.q));
  talk.history.push({ who: "learner", text: answer.q }, { who: "guide", text: words });
  show(answer.show);
  tell(answer.say, talk.turn);
}
async function live(text) {
  if (talk.busy || !text.trim()) return;
  talk.busy = true;
  const [mode, turn] = [talk.mode, talk.turn];
  talk.take?.stop();
  bubble("me", text);
  const waiting = bubble("guide wait", "Moment …");
  const step = lesson.steps[Math.min(state.index, lesson.steps.length - 1)];
  let answer = null;
  try {
    const response = await fetch("/ask", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lesson: name, mode: mode === "explain" ? "explain" : "why", text, step: step.id, scene: scene.describe(), history: talk.history.slice(-12) }) });
    answer = response.ok ? await response.json() : null;
  } catch { answer = null; }
  if (talk.turn !== turn) return;
  talk.busy = false;
  waiting.remove();
  if (!answer) {
    bubble("guide", mode === "explain" ? `Ich kann gerade nicht zuhören. Vergleich selbst: ${lesson.explanation.model}` : "Ich kann gerade nicht antworten. Diese Fragen hier gehen aber immer.");
    if (mode === "explain") offerDone();
    return;
  }
  talk.history.push({ who: "learner", text }, { who: "guide", text: answer.say });
  bubble("guide", answer.say);
  if (answer.show[0]) show(answer.show[0].action);
  if (mode === "explain" && answer.understood) offerDone();
  tell(answer.say, turn);
}
function offerDone() {
  $("other").textContent = "Weiter";
  $("other").hidden = false;
  talk.done = true;
}
$("form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = $("input").value;
  $("input").value = "";
  live(text);
});
$("other").addEventListener("click", () => {
  if (talk.mode === "explain" && !talk.done) {
    const { model } = lesson.explanation;
    bubble("guide", model);
    show(lesson.explanation.show);
    offerDone();
    return tell(model, talk.turn);
  }
  talk.finish?.();
});
let listening = null;
$("mic").addEventListener("click", () => {
  if (listening) return listening.stop();
  talk.take?.stop();
  listening = new Recognition();
  Object.assign(listening, { lang: lesson.language, interimResults: true, continuous: false });
  $("mic").classList.add("on");
  listening.onresult = (event) => { $("input").value = [...event.results].map((result) => result[0].transcript).join(" "); };
  listening.onend = () => {
    listening = null;
    $("mic").classList.remove("on");
    if ($("input").value.trim()) $("form").requestSubmit();
  };
  listening.onerror = () => {};
  listening.start();
});

/** A panel that belongs to the lesson: it stays until the learner is done. */
async function stay(mode, words, check) {
  state.moved = false;
  talk.done = false;
  openPanel(mode, words);
  let finished = false;
  talk.finish = () => { finished = true; };
  tell(words, talk.turn);
  await until(() => finished, check);
  talk.finish = null;
  closePanel(false);
  pause(false);
  if (state.moved) scene.set(lesson.home);
}

for (const other of (await loadJson("/lessons/index.json", [])).filter((row) => row.id !== name)) {
  $("more").append("Andere Lektion: ", Object.assign(document.createElement("a"), { href: `/?lesson=${other.id}`, textContent: other.question }));
}

$("go").disabled = false;
window.lab = { lesson, scene, state, talk, voices, clips, play, live, begin };
