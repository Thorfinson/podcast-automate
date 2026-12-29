// How check.mjs plays this lesson; see the moon's learner.mjs. This learner taps beside the circles, drops the deed in
// the middle of nowhere before handing it over, and drags the years back again before reaching 1389.
export const parts = [[null, "otto"], ["otto", "pfand"], ["pfand", "bleibt"], ["bleibt", null]];
export const liveIn = "wette";

export function createLearner({ sleep, shot, click, drag, value, problems, talkState, over }) {
  const turn = { tap: 0, give: 0, hand: 0, time: 0 };
  const tap = ([x, y]) => drag([[x, y], [x, y]]);
  const half = ([x, y], [u, v], t) => [x + (u - x) * t, y + (v - y) * t];
  const giving = (mode, dropped) => async ({ deed, goal }) => {
    await sleep(250);
    turn[mode] += 1;
    if (turn[mode] === 1) { await shot(`${mode}_bereit`); await drag([deed, half(deed, dropped(goal), 0.5), dropped(goal)]); await sleep(300); return shot(`${mode}_daneben`); }
    await drag([deed, half(deed, goal, 0.6), goal]);
    await sleep(120);
    await shot(`${mode}_uebergeben`);
  };
  const learner = {
    async tap({ jobs }) {
      turn.tap += 1;
      if (turn.tap === 1) { await shot("tippen_bereit"); return tap([jobs[0][0], jobs[0][1] - 220]); }
      await tap(jobs.at(-1));
      await sleep(120);
      await shot(`verdient_${4 - jobs.length + 1}`);
    },
    give: giving("give", ([x, y]) => [x, y - 330]),
    hand: giving("hand", ([x, y]) => [x - 60, y - 330]),
    async look({ town }) { await sleep(250); await shot("nachsehen"); await tap(town); },
    async bet({ bets }) { await sleep(350); await shot("wette_bereit"); await tap(bets[0].slice(1)); await sleep(100); await shot("wette_getippt"); },
    async time({ knob, year }) {
      turn.time += 1;
      const wide = await value("innerWidth");
      const by = { 1: 0.12, 2: 0.1, 3: -0.08, 4: 0.18, 5: 0.12 }[turn.time] ?? 0.16;
      await drag([knob, [knob[0] + (wide * by) / 2, knob[1] + 40], [knob[0] + wide * by, knob[1] + 60]]);
      await sleep(260);
      await shot(`zeit_${Math.round(year)}`);
    },
    async options({ cards }) { await sleep(300); await shot("raetsel_antworten"); await tap(cards[2].slice(1)); },
  };
  const interruptions = {
    async anfang() {
      await sleep(250);
      await click("#toggle");
      await sleep(120);
      const look = "JSON.stringify([window.lab.scene.probe(), window.lab.state.cues])";
      const [first, , second] = [await value(look), await sleep(500), await value(look)];
      if (first !== second) problems.push("anfang: the scene moves while the lesson is paused");
      await click("#toggle");
      await over("anfang, pause");
    },
    async philipp() { // The view for the answer runs for a while; closing the panel must bring the deed back.
      await sleep(300);
      await click("#why");
      await sleep(500);
      await shot("warum");
      await click("#chips button");
      await sleep(900);
      await shot("warum_antwort");
      if (!(await talkState()).last) problems.push("philipp: no answer in the panel");
      await click("#panel-close");
      await over("philipp, question");
      if ((await value("window.lab.scene.probe().view")) !== "twice") problems.push("philipp: the picture did not come back after the question");
    },
    async zeit() {
      await sleep(300);
      await click("#why");
      await sleep(400);
      await click("#panel-close");
      await over("zeit, panel");
    },
  };
  return { learner, interruptions };
}
