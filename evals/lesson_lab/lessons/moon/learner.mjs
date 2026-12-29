// How check.mjs plays this lesson: the parts it is played in side by side, what the learner does in each turn, and where
// they interrupt. `liveIn` is the step in which --live asks its question.
export const parts = [[null, "wurf"], ["wurf", "ziehen"], ["ziehen", "heute"], ["heute", null]];
export const liveIn = "alle";

export function createLearner({ width, height, sleep, shot, click, drag, value, problems, talkState, over }) {
  // The learner. They take wrong turns before the right one: a hit in the middle and a miss, the same throw twice, a
  // turn backwards, a wrong guess.
  const side = height > width ? -1 : 1; // From above on a wide screen, from below on a tall one.
  const tries = { aim: [0.2, 3.35, 1.8 * side], throw: [[0.3, 0.8], [0.2, 0.9], [0.05, 1.85], [0.5, 3]] };
  const turn = { aim: 0, throw: 0 };
  const circle = ([x, y], r, from, sweep) => {
    const count = Math.ceil(Math.abs(sweep) / 0.35);
    return Array.from({ length: count + 1 }, (_, i) => [x + r * Math.cos(from + (sweep * i) / count), y + r * Math.sin(from + (sweep * i) / count)]);
  };
  const learner = {
    async aim({ theia: [x, y], scale, earth }) {
      const goal = earth[1] - tries.aim[Math.min(turn.aim, 2)] * scale;
      turn.aim += 1;
      await drag([[x, y], [x, (y + goal) / 2], [x, goal]]);
      await shot(`einschlag_${turn.aim}`);
    },
    async throw({ chunk: [x, y], ready, scale, flip }) {
      if (ready < 0.7) return;
      const [dx, dy] = tries.throw[Math.min(turn.throw, 3)];
      turn.throw += 1;
      const tip = [x + (dx + 0.1) * scale, y - (dy + 0.19) * scale * flip];
      await drag([[x + 4, y], [(x + tip[0]) / 2, (y + tip[1]) / 2], tip]);
      await sleep(250);
      await shot(`wurf_${turn.throw}`);
    },
    async drag({ earth, moon }) {
      const [dx, dy] = [moon[0] - earth[0], moon[1] - earth[1]];
      await drag(circle(earth, Math.hypot(dx, dy), Math.atan2(dy, dx), 3.4));
      await shot("ziehen_halb");
    },
    async dial({ earth, flip, turned }) {
      if (!turn.dial) { turn.dial = 1; return drag(circle(earth, 110, 0, 2.5 * flip)); } // Backwards: nothing before the impact.
      await drag(circle(earth, 110, 0, -9 * flip));
      await shot(`drehen_${Math.round(turned * 100)}`);
    },
    async guess({ tags }) {
      await sleep(250);
      await shot("raetsel_drei_wege");
      const [, x, y] = tags[0];
      await drag([[x, y], [x, y]]);
    },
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
    async einschlag() { // The view for the answer runs for a while; closing the panel must end it.
      await sleep(300);
      await click("#why");
      await sleep(500);
      await shot("warum");
      await click("#chips button");
      await sleep(900);
      await shot("warum_antwort");
      if (!(await talkState()).last) problems.push("einschlag: no answer in the panel");
      await click("#panel-close");
      await over("einschlag, question");
      if ((await value("window.lab.scene.probe().view")) !== "young") problems.push("einschlag: the picture did not come back after the question");
    },
    async drehen() {
      await sleep(300);
      await click("#why");
      await sleep(400);
      await click("#panel-close");
      await over("drehen, panel");
    },
  };
  return { learner, interruptions };
}
