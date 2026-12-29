// Plays a lesson in a real, headless browser as a learner would, with real pointer events, and takes pictures.
//   node evals/lesson_lab/check.mjs [--lesson moon] [--size 1180x820] [--out folder] [--fast 6] [--step id] [--until id] [--shots every seconds] [--live question]
// Without --step and --until the lesson is played in four parts side by side, about half a minute.
// What the learner does, right and wrong, is in the lesson's learner.mjs. It starts its own browser with an empty profile
// and its own server, and ends both. Only --live asks the live agent: that one question, in the step the learner names.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const options = Object.fromEntries(process.argv.slice(2).join(" ").split("--").filter(Boolean).map((part) => {
  const [key, ...value] = part.trim().split(" ");
  return [key, value.join(" ")];
}));
const [width, height] = (options.size ?? "1180x820").split("x").map(Number);
const fast = Number(options.fast ?? 6);
const name = options.lesson ?? "moon";
const { parts, liveIn, createLearner } = await import(`./lessons/${name}/learner.mjs`);
const out = resolve(options.out ?? join(tmpdir(), "lesson_lab_shots"));
mkdirSync(out, { recursive: true });
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const freePort = () => new Promise((done) => {
  const server = createServer();
  server.listen(0, "127.0.0.1", () => { const { port } = server.address(); server.close(() => done(port)); });
});

const root = resolve(here, "../..");
const python = [join(root, ".venv/Scripts/python.exe"), join(root, ".venv/bin/python")].find(existsSync) ?? "python3";
if (!options.step && !options.until) {
  const lesson = JSON.parse(readFileSync(join(here, "lessons", name, "lesson.json"), "utf8"));
  const order = (step) => lesson.steps.findIndex((row) => row.id === step);
  const codes = await Promise.all(parts.map(([step, until], i) => new Promise((done) => {
    const more = ["--lesson", name, "--size", `${width}x${height}`, "--fast", String(fast), "--out", join(out, String(i + 1))];
    if (step) more.push("--step", step);
    if (until) more.push("--until", until);
    if (options.shots) more.push("--shots", options.shots);
    if (options.live && i === parts.findIndex((_, k) => k + 1 === parts.length || order(parts[k + 1][0]) > order(liveIn))) more.push("--live", options.live);
    const part = spawn(process.execPath, [fileURLToPath(import.meta.url), ...more], { stdio: ["ignore", "pipe", "inherit"] });
    let words = "";
    part.stdout.on("data", (data) => { words += data; });
    part.on("exit", (code) => { console.log(`--- part ${i + 1}\n${words.trim()}`); done(code); });
  })));
  process.exit(codes.some(Boolean) ? 1 : 0);
}
const browser = [process.env.LAB_BROWSER, "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Google/Chrome/Application/chrome.exe", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome", "/usr/bin/chromium"].find((path) => path && existsSync(path));
if (!browser) throw new Error("No Chrome or Edge found; name one in LAB_BROWSER.");

const [port, debug] = [await freePort(), await freePort()];
const profile = mkdtempSync(join(tmpdir(), "lesson_lab_"));
const server = spawn(python, [join(here, "serve.py"), "--port", String(port)], { stdio: ["ignore", "pipe", "inherit"] });
const edge = spawn(browser, ["--headless=new", `--remote-debugging-port=${debug}`, `--user-data-dir=${profile}`,
  "--no-first-run", "--mute-audio", "--hide-scrollbars", "--enable-gpu", "--ignore-gpu-blocklist", "about:blank"], { stdio: "ignore" });
const problems = [];
let socket;
try {
  let target = null;
  for (let i = 0; i < 80 && !target; i += 1) {
    await sleep(150);
    target = await fetch(`http://127.0.0.1:${debug}/json`).then((r) => r.json()).then((all) => all.find((t) => t.type === "page")).catch(() => null);
  }
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((done) => { socket.onopen = done; });
  let id = 0;
  const open = new Map();
  socket.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) { open.get(message.id)?.(message); open.delete(message.id); }
    if (message.method === "Runtime.exceptionThrown") problems.push(message.params.exceptionDetails.exception?.description ?? "exception");
    if (message.method === "Runtime.consoleAPICalled" && message.params.type === "error") problems.push(message.params.args.map((a) => a.value ?? a.description).join(" "));
    if (message.method === "Log.entryAdded" && message.params.entry.level === "error") problems.push(message.params.entry.text + " " + (message.params.entry.url ?? ""));
    if (message.method === "Network.requestWillBeSent" && !message.params.request.url.startsWith(`http://127.0.0.1:${port}/`) && !message.params.request.url.startsWith("data:")) problems.push(`request to ${message.params.request.url}`);
  };
  const send = (method, params = {}) => new Promise((done) => { id += 1; open.set(id, done); socket.send(JSON.stringify({ id, method, params })); });
  const value = async (expression) => {
    const { result } = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? "evaluate failed");
    return result.result.value;
  };
  for (const domain of ["Runtime", "Log", "Network", "Page"]) await send(`${domain}.enable`);
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
  let shots = 0;
  const shot = async (label) => {
    const { result } = await send("Page.captureScreenshot", { format: "jpeg", quality: 82 });
    shots += 1;
    writeFileSync(join(out, `${String(shots).padStart(2, "0")}_${label}.jpg`), Buffer.from(result.data, "base64"));
  };
  const mouse = (type, x, y) => send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1 });
  const click = async (selector) => {
    const box = await value(`(() => { const b = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()`);
    await mouse("mousePressed", ...box);
    await mouse("mouseReleased", ...box);
  };

  await send("Page.navigate", { url: `http://127.0.0.1:${port}/?lesson=${name}&silent&fast=${fast}${options.step ? `&step=${options.step}` : ""}` });
  for (let i = 0; i < 250 && !(await value("!!window.lab")); i += 1) await sleep(100);
  if (!(await value("!!window.lab"))) {
    await shot("nicht_geladen");
    throw new Error(`the page did not load: ${problems.join("; ") || "nothing reported within 25 s"}`);
  }
  await sleep(300);
  if (!options.step) await shot("start");
  await click("#go");

  const drag = async (points) => {
    await mouse("mousePressed", ...points[0]);
    for (const point of points.slice(1)) await mouse("mouseMoved", ...point);
    await mouse("mouseReleased", ...points.at(-1));
  };
  // Interruptions: a pause, a question that moves the scene, a panel closed again. The lesson must go on after each.
  const talkState = () => value("({ mode: window.lab.talk.mode, busy: window.lab.talk.busy, paused: window.lab.state.paused, last: document.querySelector('#talk .guide:not(.wait):last-child')?.textContent ?? '' })");
  const over = async (what) => {
    await sleep(150);
    const { mode, paused } = await talkState();
    if (mode || paused) problems.push(`${what}: the lesson did not go on`);
  };
  const { learner, interruptions } = createLearner({ width, height, sleep, shot, click, drag, value, problems, talkState, over });
  if (options.live) interruptions[liveIn] = async () => {
    await sleep(300);
    await click("#why");
    await value(`document.querySelector("#input").value = ${JSON.stringify(options.live)}`);
    const asked = Date.now();
    await click("#send");
    await sleep(200);
    while ((await talkState()).busy) await sleep(100);
    console.log(`live after ${((Date.now() - asked) / 1000).toFixed(1)} s: ${(await talkState()).last}`);
    await sleep(700);
    await shot("live");
    await click("#panel-close");
    await over(`${liveIn}, live question`);
  };
  const began = Date.now();
  let [seen, lastShot, frames] = [null, 0, 0];
  const every = Number(options.shots ?? 1.1) * 1000;
  let since = Date.now();
  while (Date.now() - began < 60000) {
    const now = await value(`(() => { const { state, scene, lesson, talk } = window.lab; return { step: lesson.steps[state.index]?.id ?? "fertig", failed: state.failed, panel: talk.mode, done: talk.done, ...scene.probe() }; })()`);
    if (now.failed) { problems.push(now.failed); break; }
    if (now.step !== seen) { console.log(`${((Date.now() - began) / 1000).toFixed(1)} s  ${now.step}`); seen = now.step; lastShot = 0; since = Date.now(); }
    if (options.until === now.step) break;
    if (Date.now() - since > 24000) { problems.push(`stuck in ${now.step}`); await shot("stuck"); break; }
    if (interruptions[now.step]) {
      const interrupt = interruptions[now.step];
      delete interruptions[now.step];
      await interrupt();
      since = Date.now();
      continue;
    }
    if (now.step === "fertig") { await sleep(400); await shot("ende"); break; }
    if (Date.now() - lastShot > every) { await shot(now.step); lastShot = Date.now(); }
    frames += 1;
    if (now.mode && !now.panel) {
      await learner[now.mode](now);
    } else if (now.panel === "explain") {
      await sleep(400);
      await shot("erklaeren");
      await click("#other");
      if (!now.done) await sleep(900);
    } else if (now.panel === "open") {
      await sleep(300);
      await shot("fragen");
      await click("#chips button");
      await sleep(900);
      await shot("antwort");
      await click("#other");
    }
    await sleep(60);
  }
  if (seen !== "fertig" && seen !== options.until && !problems.some((p) => p.startsWith("stuck"))) problems.push(`stuck in ${seen}: out of time`);
  const steps = await value("window.lab.state.log.join(' ')");
  // Every cue of every step that was played to its end must have come.
  const missing = await value(`(() => { const { lesson, state } = window.lab; return lesson.steps.filter((step, i) => state.log.includes(step.id) && i < state.index)
    .flatMap((step) => [...(step.tell ?? "").matchAll(/\\{(\\w+)\\}/g)].map((m) => m[1])).filter((cue) => !state.cues.includes(cue)); })()`);
  if (missing.length) problems.push(`cues that never came: ${missing.join(", ")}`);
  console.log(`steps: ${steps}\npictures: ${shots} in ${out}\nlooks at the page: ${frames}`);
} finally {
  socket?.close();
  edge.kill();
  server.kill();
  await sleep(600);
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch { /* the browser may still hold it */ }
}
console.log(problems.length ? `PROBLEMS\n${[...new Set(problems)].join("\n")}` : "no errors, no foreign requests");
process.exit(problems.length ? 1 : 0);
